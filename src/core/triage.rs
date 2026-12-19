//! Evidence grouping shared by the recurring-signal report and operator inbox.
use super::{Baseline, Decision, DecisionModel, NEXT, Policy};
use anyhow::Result;
use rusqlite::Connection;
use serde_json::{Value, json};
use std::collections::BTreeMap;

#[derive(Clone, Copy, Eq, PartialEq, Ord, PartialOrd)]
pub(super) enum Kind {
    Product,
    Friction,
    AgentTester,
}

#[derive(Eq, PartialEq, Ord, PartialOrd)]
pub(super) struct GroupKey {
    pub kind: Kind,
    pub area: String,
    pub code: String,
}

impl GroupKey {
    /// Interaction counts are not evidence of a product bug.
    pub fn decision(&self, model: &dyn DecisionModel, count: usize) -> Option<Decision> {
        match self.kind {
            Kind::Product => Some(model.classify(&self.area, &self.code, count)),
            Kind::Friction | Kind::AgentTester => None,
        }
    }
}

#[derive(Default)]
pub(super) struct Evidence {
    pub ids: Vec<String>,
    pub human: bool,
}

impl Evidence {
    pub fn recurring(&self) -> bool {
        self.ids.len() >= 2
    }
}

pub(super) struct Analysis {
    pub groups: BTreeMap<GroupKey, Evidence>,
    pub proposals: Vec<Value>,
}

pub(super) fn analyze(c: &Connection, policy: Policy) -> Result<Analysis> {
    let mut groups = BTreeMap::<GroupKey, Evidence>::new();
    let mut aliases = BTreeMap::<String, BTreeMap<String, String>>::new();
    // Keep evidence and the first example per raw alias stable across replays.
    let mut q = c.prepare("SELECT event_id,source,area,code FROM events ORDER BY event_id")?;
    let mut rows = q.query([])?;
    while let Some(row) = rows.next()? {
        let id: String = row.get(0)?;
        let source: String = row.get(1)?;
        let area: String = row.get(2)?;
        let code: String = row.get(3)?;
        let kind = match source.as_str() {
            "interaction" => Kind::Friction,
            "agent-tester" => Kind::AgentTester,
            _ => Kind::Product,
        };
        if policy == Policy::Exact
            && kind == Kind::Product
            && matches!(code.as_str(), "request-timeout" | "network-timeout")
        {
            aliases
                .entry(area.clone())
                .or_default()
                .entry(code.clone())
                .or_insert_with(|| id.clone());
        }
        let key = GroupKey {
            kind,
            area,
            code: policy.normalize(&code).to_owned(),
        };
        let evidence = groups.entry(key).or_default();
        evidence.human |= matches!(source.as_str(), "human" | "tester");
        evidence.ids.push(id);
    }
    let proposals = aliases
        .into_iter()
        .filter(|(_, aliases)| aliases.len() > 1)
        .map(|(area, aliases)| {
            let mut ids: Vec<_> = aliases.into_values().collect();
            ids.sort();
            json!({"area":area,"policy":NEXT,"evidence_ids":ids})
        })
        .collect();
    Ok(Analysis { groups, proposals })
}

pub fn report(c: &Connection) -> Result<Value> {
    report_with_model(c, &Baseline)
}

pub fn report_with_model(c: &Connection, model: &dyn DecisionModel) -> Result<Value> {
    let policy = Policy::load(c)?;
    let Analysis { groups, proposals } = analyze(c, policy)?;
    let mut products = Vec::new();
    let mut signals = Vec::new();
    let mut testers = Vec::new();
    for (key, evidence) in groups {
        if !evidence.recurring() && key.kind != Kind::AgentTester {
            continue;
        }
        let count = evidence.ids.len();
        let mut record = json!({
            "area": key.area, "code": key.code, "count": count, "evidence_ids": evidence.ids
        });
        if let Some(decision) = key.decision(model, count) {
            record["queue"] = json!(decision.queue());
            record["decision"] = json!(decision);
            products.push(record);
        } else if key.kind == Kind::AgentTester {
            testers.push(record);
        } else {
            signals.push(record);
        }
    }
    Ok(json!({
        "policy": policy.id(),
        "product_candidates": products,
        "interaction_signals": signals,
        "agent_tester_findings": testers,
        "factory_proposals": proposals,
        "decisions": history(c)?
    }))
}

fn history(c: &Connection) -> Result<Vec<Value>> {
    let mut q = c.prepare("SELECT at,action,previous,next,evidence FROM decisions ORDER BY id")?;
    let mut rows = q.query([])?;
    let mut decisions = Vec::new();
    while let Some(row) = rows.next()? {
        let raw: String = row.get(4)?;
        decisions.push(json!({
            "at": row.get::<_,String>(0)?,
            "action": row.get::<_,String>(1)?,
            "from": row.get::<_,String>(2)?,
            "to": row.get::<_,String>(3)?,
            "evidence": serde_json::from_str::<Value>(&raw)?
        }));
    }
    Ok(decisions)
}
