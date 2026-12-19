//! Operator-started pilot for one fixed sample product, with an external worker
//! and a verifier that never takes tests or authority from the worker.
use super::{
    Event, db,
    governance::{Audit, Change, Grade, Policy},
    pilot_worker::{Reproduction, Request, Rule, Witness, Worker},
    put,
    sample_git::SampleGit,
    sha, sync, work_orders as wo,
};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior};
use serde_json::{Value, json};
use std::path::Path;

pub(super) const FILE: &str = "basket.rule";
pub(super) const REPORT: Witness = Witness {
    total: 3,
    removed: 2,
    expected: 1,
};
pub(super) const CONTROLS: [Witness; 4] = [
    Witness {
        total: 2,
        removed: 0,
        expected: 2,
    },
    Witness {
        total: 1,
        removed: 2,
        expected: 0,
    },
    Witness {
        total: 0,
        removed: 0,
        expected: 0,
    },
    Witness {
        total: 8,
        removed: 3,
        expected: 5,
    },
];

pub fn report(path: &Path) -> Result<Value> {
    let mut c = db(path)?;
    let added = put(
        &c,
        &Event {
            event_id: "pilot-basket-01".into(),
            source: "human".into(),
            area: "pilot-basket".into(),
            code: "stale-count".into(),
        },
    )?;
    sync(&mut c)?;
    Ok(json!({"added":added,"report":REPORT,"product":"basket-pilot"}))
}

pub fn run(path: &Path, program: &Path) -> Result<Value> {
    run_with_workers(path, program, (program, None))
}

/// Check the same proposal path with synthetic data and no database or staging writes.
pub fn model_check(program: &Path, config: &Path) -> Result<Value> {
    let worker = Worker::new(program)?.with_model_config(Some(config))?;
    let rule = worker.propose(&Request::Proposer {
        reproduction: REPORT,
        failed: &[],
        attempted: &[Rule::ShowOriginal, Rule::SubtractOne, Rule::SubtractTwo],
    })?;
    ensure!(rule == Rule::SubtractRemoved, "invalid model probe choice");
    Ok(json!({"state":"model-connected","probe":"synthetic-basket"}))
}

/// Run one explicitly supplied prompt; neither read from nor write to Factory storage.
pub fn model_prompt(program: &Path, config: &Path, prompt: &str) -> Result<Value> {
    #[derive(serde::Deserialize)]
    #[serde(deny_unknown_fields)]
    struct Reply {
        source: String,
        text: String,
    }

    ensure!(
        !prompt.trim().is_empty() && prompt.len() <= 512,
        "provide a nonempty prompt of at most 512 UTF-8 bytes on stdin"
    );
    let worker = Worker::new(program)?.with_model_config(Some(config))?;
    let reply: Reply = worker.call(&Request::Prompt { prompt })?;
    ensure!(
        reply.source == "model" && !reply.text.trim().is_empty() && reply.text.len() <= 512,
        "invalid model text response"
    );
    Ok(json!({"state":"model-responded","text":reply.text}))
}

pub(super) fn queued(path: &Path) -> Result<bool> {
    let c = db(path)?;
    Ok(c.query_row(
        "SELECT EXISTS(SELECT 1 FROM events WHERE event_id='pilot-basket-01'
            AND source='human' AND area='pilot-basket' AND code='stale-count')",
        [],
        |r| r.get(0),
    )?)
}

pub(super) fn run_with_workers(
    path: &Path,
    reproduction_program: &Path,
    proposal: (&Path, Option<&Path>),
) -> Result<Value> {
    let mut c = db(path)?;
    let canonical = path.canonicalize().context("resolve pilot database")?;
    let mut lock_path = canonical.as_os_str().to_os_string();
    lock_path.push(".pilot-lock");
    let mut guard = Connection::open(lock_path)?;
    guard.busy_timeout(std::time::Duration::ZERO)?;
    let _lock = guard
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .context("another pilot owns this database")?;
    // Bind the fixed report before the first worker starts. Later inbox
    // reclassification must never change an active order's identity or budget.
    c.execute_batch(
        "CREATE TABLE IF NOT EXISTS pilot_outcomes (id TEXT PRIMARY KEY, result TEXT NOT NULL);
         CREATE TABLE IF NOT EXISTS pilot_dispatch (slot INTEGER PRIMARY KEY CHECK(slot=1), order_id TEXT NOT NULL);",
    )?;
    let prior: Option<String> = c
        .query_row(
            "SELECT order_id FROM pilot_dispatch WHERE slot=1",
            [],
            |r| r.get(0),
        )
        .optional()?;
    let g = SampleGit::new()?;
    let base = g.write_and_commit(FILE, Rule::ShowOriginal.source(), "Sample baseline")?;
    ensure!(
        !REPORT.passes(Rule::ShowOriginal),
        "baseline unexpectedly passes"
    );
    let id = if let Some(prior) = prior {
        prior
    } else {
        // Recover intake that stopped after the event but before the projection.
        sync(&mut c)?;
        let issue: String = c
            .query_row(
                "SELECT id FROM factory_issues WHERE area='pilot-basket' AND code='stale-count'
         AND state!='inactive' AND EXISTS (SELECT 1 FROM events WHERE event_id='pilot-basket-01'
           AND source='human' AND area='pilot-basket' AND code='stale-count')",
                [],
                |r| r.get(0),
            )
            .context("no pilot report: use pilot-report first")?;
        wo::enqueue_with_binding(
            &mut c,
            &issue,
            &base,
            "Show remaining basket items",
            &[FILE],
            3,
            |t, id| {
                t.execute("INSERT INTO pilot_dispatch VALUES (1,?)", [id])?;
                Ok(())
            },
        )?
    };
    let mut old = wo::status(&c, &id)?;
    let frozen = &old["snapshot"];
    ensure!(
        frozen["base"] == base
            && frozen["area"] == "pilot-basket"
            && frozen["code"] == "stale-count"
            && frozen["expected"] == "Show remaining basket items"
            && frozen["paths"] == json!([FILE])
            && frozen["max_attempts"] == 3,
        "stored sample dispatch does not match its fixed work contract"
    );
    if let Some(receipt) = c
        .query_row("SELECT result FROM pilot_outcomes WHERE id=?", [&id], |r| {
            r.get::<_, String>(0)
        })
        .optional()?
    {
        let mut previous: Value = serde_json::from_str(&receipt)?;
        previous["already_processed"] = json!(true);
        return Ok(previous);
    }
    if old["state"] == "exhausted" {
        return Ok(
            json!({"mode":"pilot","already_processed":true,"order":old,"external_writes":0}),
        );
    }
    let suite = sha(&serde_json::to_vec(&(REPORT, CONTROLS))?);
    if old["state"] == "verified" {
        // The verifier may have committed its receipt just before a crash.
        // Rebuild solely from the trusted receipt, and never re-call the worker.
        let log = old["log"].as_array().context("missing pilot log")?;
        let tested = &log.last().context("missing verify entry")?["entry"];
        ensure!(
            tested["suite"] == suite && tested["outcome"] == "passed",
            "pilot suite changed"
        );
        for rule in [Rule::SubtractOne, Rule::SubtractTwo, Rule::SubtractRemoved] {
            if first_failure(rule).is_some() {
                continue;
            }
            let (head, patch) = candidate_commit(&g, &base, rule)?;
            if tested["artifact"] == sha(patch.as_bytes()) {
                return finish(&c, &id, &g, &base, &head, &patch, vec![]);
            }
        }
        anyhow::bail!("verified pilot artifact could not be reconstructed");
    }
    if matches!(old["state"].as_str(), Some("running" | "verifying")) {
        let n = old["attempts"]
            .as_u64()
            .and_then(|n| u32::try_from(n).ok())
            .context("missing active attempt")?;
        wo::abandon(
            &mut c,
            &id,
            n,
            "controller restarted; active attempt had no final receipt",
        )?;
        old = wo::status(&c, &id)?;
    }
    if old["state"] == "exhausted" {
        return Ok(json!({"mode":"pilot","order":old,"external_writes":0}));
    }
    ensure!(old["state"] == "queued", "unexpected pilot state");
    let log = old["log"].as_array().context("missing pilot log")?;
    let mut attempted = Vec::new();
    for item in log {
        let entry = &item["entry"];
        if entry["event"] != "handed_off"
            || !log.iter().any(|x| {
                x["entry"]["attempt"] == entry["attempt"]
                    && x["entry"]["event"] == "tested"
                    && x["entry"]["outcome"] == "failed"
            })
        {
            continue;
        }
        let note = entry["note"].as_str().unwrap_or("");
        if let Some(label) = note.strip_prefix("candidate: ")
            && let Ok(rule) = serde_json::from_value::<Rule>(json!(label))
        {
            attempted.push(rule);
        }
    }
    let mut failed: Vec<_> = attempted
        .iter()
        .copied()
        .filter_map(first_failure)
        .collect();
    let mut results = Vec::new();
    let reproducer = Worker::new(reproduction_program)?;
    let proposer = Worker::new(proposal.0)?.with_model_config(proposal.1)?;
    loop {
        let n = wo::start(&mut c, &id)?;
        let result = (|| -> Result<(String, String, Rule, Option<Witness>)> {
            wo::claim(&mut c, &id, n, "reproducer", "reproduce")?;
            wo::claim(&mut c, &id, n, "backend", "patch")?;
            wo::claim(&mut c, &id, n, "tester", "verify")?;
            let evidence: Reproduction =
                reproducer.call(&Request::Reproducer { report: REPORT })?;
            ensure!(evidence.confirmed, "worker did not reproduce report");
            wo::handoff(
                &mut c,
                &id,
                n,
                "reproducer",
                "backend",
                "confirmed sample mismatch",
            )?;
            let rule = proposer.propose(&Request::Proposer {
                reproduction: REPORT,
                failed: &failed,
                attempted: &attempted,
            })?;
            ensure!(
                !attempted.contains(&rule),
                "worker repeated a tested candidate"
            );
            let label = rule.source().trim();
            wo::handoff(
                &mut c,
                &id,
                n,
                "backend",
                "tester",
                &format!("candidate: {label}"),
            )?;
            let (head, diff) = candidate_commit(&g, &base, rule)?;
            let artifact = sha(diff.as_bytes());
            wo::submit(&mut c, &id, n, "backend", &artifact)?;
            let checked = g.git(&["show", "HEAD:basket.rule"])?;
            ensure!(checked == rule.source(), "candidate bytes changed");
            let failing = first_failure(rule);
            wo::finish(
                &mut c,
                &id,
                n,
                wo::Receipt {
                    verifier: "tester",
                    artifact: &artifact,
                    suite: &suite,
                    outcome: if failing.is_some() {
                        wo::Outcome::Failed
                    } else {
                        wo::Outcome::Passed
                    },
                },
            )?;
            Ok((head, diff, rule, failing))
        })();
        let (head, patch, rule, failure) = match result {
            Ok(ok) => ok,
            Err(e) => {
                wo::abandon(&mut c, &id, n, "worker failed or returned invalid evidence")?;
                return Err(e);
            }
        };
        attempted.push(rule);
        results.push(json!({"attempt":n,"rule":rule,"failed_case":failure}));
        if let Some(failure) = failure {
            failed.push(failure);
            if wo::status(&c, &id)?["state"] == "exhausted" {
                return Ok(
                    json!({"mode":"pilot","attempts":results,"order":wo::status(&c,&id)?,"external_writes":0}),
                );
            }
            continue;
        }
        return finish(&c, &id, &g, &base, &head, &patch, results);
    }
}
fn candidate_commit(g: &SampleGit, base: &str, rule: Rule) -> Result<(String, String)> {
    g.git(&["switch", "-q", "--detach", base])?;
    let head = g.write_and_commit(FILE, rule.source(), "Pilot candidate")?;
    let diff = g.git(&["diff", "--no-ext-diff", base, &head, "--"])?;
    Ok((head, diff))
}
fn first_failure(rule: Rule) -> Option<Witness> {
    [REPORT]
        .into_iter()
        .chain(CONTROLS)
        .find(|w| !w.passes(rule))
}
fn finish(
    c: &Connection,
    id: &str,
    g: &SampleGit,
    base: &str,
    head: &str,
    patch: &str,
    results: Vec<Value>,
) -> Result<Value> {
    let order = wo::status(c, id)?;
    let suite = sha(&serde_json::to_vec(&(REPORT, CONTROLS))?);
    let digest = sha(patch.as_bytes());
    let tested = &order["log"]
        .as_array()
        .context("missing pilot log")?
        .last()
        .context("missing verification receipt")?["entry"];
    ensure!(
        order["state"] == "verified"
            && tested["event"] == "tested"
            && tested["artifact"] == digest
            && tested["suite"] == suite
            && tested["outcome"] == "passed",
        "merge requires a passing receipt for this exact patch and suite"
    );
    let paths = g.git(&["diff", "--name-only", base, head, "--"])?;
    let scope = paths.trim() == FILE;
    let gate = Policy::default().merge_gate(
        &Change {
            product: "basket-pilot".into(),
            base: base.to_owned(),
            head: head.to_owned(),
            paths: paths.lines().map(str::to_string).collect(),
            tested_head: head.to_owned(),
            checks_passed: true,
            audit: Audit {
                head: head.to_owned(),
                grade: if scope { Grade::Low } else { Grade::Unknown },
                rationale: "Fixed-scope basket data rule and independent checks".into(),
                in_scope: scope,
            },
        },
        None,
    );
    ensure!(gate.allowed(), "pilot merge denied");
    g.git(&["switch", "-q", "main"])?;
    ensure!(
        g.git(&["rev-parse", "HEAD"])?.trim() == base,
        "pilot base changed"
    );
    g.git(&["merge", "-q", "--ff-only", head])?;
    let merged = g.git(&["rev-parse", "HEAD"])?;
    ensure!(merged.trim() == head, "pilot head changed");
    let result = json!({"mode":"pilot","attempts":results,"patch":patch,"order":wo::status(c,id)?,
            "local_merge":head,"base":base,"verified_patch_sha256":digest,"production":"disabled","external_writes":0});
    c.execute(
        "INSERT INTO pilot_outcomes VALUES (?,?)",
        rusqlite::params![id, result.to_string()],
    )?;
    Ok(result)
}

/// Re-materialize only a prior independently verified sample merge, never a
/// path, command, test output, or artifact supplied by a worker.
pub(super) fn verified_artifact(
    c: &Connection,
    order_id: &str,
) -> Result<(String, String, String)> {
    let raw: String = c.query_row(
        "SELECT result FROM pilot_outcomes WHERE id=?",
        [order_id],
        |r| r.get(0),
    )?;
    let result: Value = serde_json::from_str(&raw)?;
    let git = SampleGit::new()?;
    let base = git.write_and_commit(FILE, Rule::ShowOriginal.source(), "Sample baseline")?;
    let rule = Rule::SubtractRemoved;
    ensure!(first_failure(rule).is_none() && !REPORT.passes(Rule::ShowOriginal));
    let (head, patch) = candidate_commit(&git, &base, rule)?;
    let order = wo::status(c, order_id)?;
    let suite = sha(&serde_json::to_vec(&(REPORT, CONTROLS))?);
    let receipt = &order["log"]
        .as_array()
        .context("missing pilot log")?
        .last()
        .context("missing verification receipt")?["entry"];
    ensure!(
        result["local_merge"] == head
            && result["patch"] == patch
            && order["state"] == "verified"
            && receipt["event"] == "tested"
            && receipt["outcome"] == "passed"
            && receipt["suite"] == suite
            && receipt["artifact"] == sha(patch.as_bytes()),
        "stored pilot merge does not match independent evidence"
    );
    let bytes = git.git(&["show", "HEAD:basket.rule"])?;
    ensure!(
        bytes == rule.source(),
        "artifact is not the verified Git blob"
    );
    Ok((base, head, bytes))
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn stale_running_attempt_is_abandoned_on_restart_not_counted_as_failed_test() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("factory.db");
        report(&path)?;
        let mut c = db(&path)?;
        let issue = super::super::issues(&c, "", 1)?;
        let issue_id = issue[0]["id"].as_str().context("missing work order")?;
        let git = SampleGit::new()?;
        let base = git.write_and_commit(FILE, Rule::ShowOriginal.source(), "Sample baseline")?;
        let id = wo::enqueue(
            &mut c,
            issue_id,
            &base,
            "Show remaining basket items",
            &[FILE],
            3,
        )?;
        assert_eq!(wo::start(&mut c, &id)?, 1);
        drop(c);
        let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("workers/basket_solver.py");
        let result = run(&path, &script)?;
        assert_eq!(result["order"]["id"], id);
        assert_eq!(result["attempts"][0]["attempt"], 2);
        assert_eq!(result["attempts"][1]["attempt"], 3);
        assert!(
            result["order"]["log"]
                .as_array()
                .unwrap()
                .iter()
                .any(|x| x["entry"]["event"] == "abandoned" && x["entry"]["attempt"] == 1)
        );
        assert_eq!(result["order"]["state"], "verified");
        Ok(())
    }
}
