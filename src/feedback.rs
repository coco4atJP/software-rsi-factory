use crate::core::{Event, put, token};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{collections::BTreeMap, io::Read, path::Path};

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Manifest {
    pub product: String,
    pub ports: BTreeMap<String, Port>,
    #[serde(default)]
    pub runtime: BTreeMap<String, Vec<String>>,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Port {
    pub area: String,
    pub label: String,
    pub reasons: BTreeMap<String, String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Feedback {
    pub id: String,
    pub port: String,
    pub reason: String,
}
fn label(s: &str) -> bool {
    (1..=64).contains(&s.chars().count())
        && !s.trim().is_empty()
        && !s.chars().any(char::is_control)
}
pub fn parse(raw: &str) -> Result<Manifest> {
    let m: Manifest = toml::from_str(raw).map_err(|_| anyhow::anyhow!("invalid manifest TOML"))?;
    ensure!(
        token(&m.product) && (1..=24).contains(&m.ports.len()),
        "invalid product manifest"
    );
    for (name, p) in &m.ports {
        ensure!(
            token(name)
                && token(&p.area)
                && label(&p.label)
                && (1..=12).contains(&p.reasons.len())
                && p.reasons.iter().all(|(k, v)| token(k) && label(v)),
            "invalid feedback port"
        );
    }
    for (port, codes) in &m.runtime {
        ensure!(
            m.ports.contains_key(port)
                && (1..=16).contains(&codes.len())
                && codes.iter().all(|code| token(code))
                && codes
                    .iter()
                    .collect::<std::collections::BTreeSet<_>>()
                    .len()
                    == codes.len(),
            "invalid runtime observation allowlist"
        );
    }
    Ok(m)
}
pub fn load(path: &Path) -> Result<Manifest> {
    let mut raw = String::new();
    std::fs::File::open(path)?
        .take(65_537)
        .read_to_string(&mut raw)?;
    ensure!(raw.len() <= 65_536, "feedback manifest exceeds size limit");
    parse(&raw)
}
pub fn accept(c: &mut Connection, m: &Manifest, f: Feedback) -> Result<Value> {
    validate_id(&f.id)?;
    let p = m
        .ports
        .get(&f.port)
        .filter(|p| p.reasons.contains_key(&f.reason))
        .context("feedback port or reason is not allowed")?;
    let id = format!("feedback-{}", f.id);
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    bind_product(&t, &m.product)?;
    let added = put(
        &t,
        &Event {
            event_id: id.clone(),
            source: "human".into(),
            area: p.area.clone(),
            code: f.reason,
        },
    )?;
    if added {
        t.execute(
            "INSERT INTO feedback_receipts(event_id,port) VALUES (?,?)",
            params![id, f.port],
        )?;
    } else {
        let old: Option<String> = t
            .query_row(
                "SELECT port FROM feedback_receipts WHERE event_id=?",
                [&id],
                |r| r.get(0),
            )
            .optional()?;
        ensure!(
            old.as_deref() == Some(f.port.as_str()),
            "feedback ID is already in use"
        );
    }
    t.commit()?;
    Ok(json!({"accepted":true,"duplicate":!added}))
}

fn validate_id(id: &str) -> Result<()> {
    ensure!(
        uuid::Uuid::parse_str(id).is_ok_and(|u| u.hyphenated().to_string() == id),
        "invalid observation id"
    );
    Ok(())
}

pub(crate) fn bind_product(t: &Connection, name: &str) -> Result<()> {
    t.execute("INSERT OR IGNORE INTO feedback_product VALUES(1,?)", [name])?;
    let product: String = t.query_row("SELECT name FROM feedback_product WHERE id=1", [], |r| {
        r.get(0)
    })?;
    ensure!(product == name, "database belongs to another product");
    Ok(())
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Observation {
    Feedback {
        id: String,
        port: String,
        reason: String,
    },
    Interaction {
        id: String,
        port: String,
        code: String,
    },
}

pub fn observe(c: &mut Connection, m: &Manifest, input: Observation) -> Result<Value> {
    match input {
        Observation::Feedback { id, port, reason } => accept(c, m, Feedback { id, port, reason }),
        Observation::Interaction { id, port, code } => {
            validate_id(&id)?;
            ensure!(
                matches!(code.as_str(), "repeated-press" | "blocked-action"),
                "unknown interaction code"
            );
            let p = m.ports.get(&port).context("unknown interaction port")?;
            let event = Event {
                event_id: format!("interaction-{id}"),
                source: "interaction".into(),
                area: p.area.clone(),
                code,
            };
            let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
            bind_product(&t, &m.product)?;
            let added = put(&t, &event)?;
            t.commit()?;
            Ok(json!({"accepted":true,"duplicate":!added}))
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RuntimeObservation {
    pub id: String,
    pub port: String,
    pub code: String,
}

/// For trusted product-server instrumentation only; the browser route cannot assign this source.
pub fn observe_runtime(
    c: &mut Connection,
    m: &Manifest,
    input: RuntimeObservation,
) -> Result<Value> {
    validate_id(&input.id)?;
    let port = m.ports.get(&input.port).context("unknown runtime port")?;
    ensure!(
        m.runtime
            .get(&input.port)
            .is_some_and(|codes| codes.contains(&input.code)),
        "runtime code not allowed for port"
    );
    let event = Event {
        event_id: format!("runtime-{}", input.id),
        source: "runtime".into(),
        area: port.area.clone(),
        code: input.code,
    };
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    bind_product(&t, &m.product)?;
    let added = put(&t, &event)?;
    t.commit()?;
    Ok(json!({"accepted":true,"duplicate":!added}))
}

/// Receives the structured result of server-side review, never the recording.
pub fn observe_tester(c: &mut Connection, m: &Manifest, f: Feedback) -> Result<Value> {
    validate_id(&f.id)?;
    let p = m
        .ports
        .get(&f.port)
        .filter(|p| p.reasons.contains_key(&f.reason))
        .context("tester finding not allowed")?;
    let id = format!("tester-{}", f.id);
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    bind_product(&t, &m.product)?;
    let added = put(
        &t,
        &Event {
            event_id: id.clone(),
            source: "tester".into(),
            area: p.area.clone(),
            code: f.reason,
        },
    )?;
    t.commit()?;
    // A crash before projection does not yield a receipt; resubmitting the same ID is safe.
    crate::core::sync(c)?;
    let issue_id: String = c.query_row(
        "SELECT f.id FROM factory_issues f, json_each(f.evidence_ids) e WHERE e.value=? AND f.state!='inactive'",
        [&id], |row| row.get(0),
    )?;
    Ok(json!({"accepted": true, "duplicate": !added, "issue_id": issue_id}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AgentTesterFinding {
    pub id: String,
    pub scenario: AgentTesterScenario,
    pub outcome: AgentTesterOutcome,
}

#[derive(Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum AgentTesterScenario {
    SaveAndReopen,
}

#[derive(Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum AgentTesterOutcome {
    DraftLost,
}

/// Dedicated local operator intake. Browser feedback cannot claim agent provenance.
pub fn observe_agent_tester(c: &mut Connection, f: AgentTesterFinding) -> Result<Value> {
    validate_id(&f.id)?;
    let (area, code) = match (f.scenario, f.outcome) {
        (AgentTesterScenario::SaveAndReopen, AgentTesterOutcome::DraftLost) => {
            ("editor", "draft-lost")
        }
    };
    let id = format!("agent-tester-{}", f.id);
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    bind_product(&t, "example-editor")?;
    let added = put(
        &t,
        &Event {
            event_id: id.clone(),
            source: "agent-tester".into(),
            area: area.into(),
            code: code.into(),
        },
    )?;
    t.commit()?;
    crate::core::sync(c)?;
    let issue_id: String = c.query_row(
        "SELECT f.id FROM factory_issues f, json_each(f.evidence_ids) e WHERE e.value=? AND f.kind='agent-tester' AND f.state='investigate'",
        [&id],
        |row| row.get(0),
    )?;
    Ok(json!({"accepted": true, "duplicate": !added, "issue_id": issue_id}))
}
