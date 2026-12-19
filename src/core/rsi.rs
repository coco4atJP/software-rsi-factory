//! Shadow probes do not supply production evidence. Promotion requires all
//! three: observed aliases, no evaluation regressions, and explicit approval.
use super::{BASE, EVAL, NEXT, Policy, clock, sha, triage::analyze};
use anyhow::{Result, ensure};
use rusqlite::{Connection, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

#[derive(Deserialize)]
struct Case {
    name: String,
    left: (String, String),
    right: (String, String),
    same: bool,
}

type Outcomes = BTreeMap<String, Option<&'static str>>;

#[derive(Serialize)]
struct Evaluation {
    baseline: &'static str,
    candidate: &'static str,
    dataset_sha256: String,
    cases: usize,
    fixed: Vec<String>,
    regressions: Vec<String>,
    before: Outcomes,
    after: Outcomes,
    eligible: bool,
}

fn errors(policy: Policy, cases: &[Case]) -> Outcomes {
    cases
        .iter()
        .map(|x| {
            let equal = policy.same((&x.left.0, &x.left.1), (&x.right.0, &x.right.1));
            (
                x.name.clone(),
                if equal == x.same {
                    None
                } else if equal {
                    Some("false_merge")
                } else {
                    Some("missed_merge")
                },
            )
        })
        .collect()
}

fn compare(policy: Policy, data: &[u8]) -> Result<Evaluation> {
    let cases: Vec<Case> = serde_json::from_slice(data)?;
    let before = errors(policy, &cases);
    let after = errors(Policy::TimeoutAlias, &cases);
    let mut fixed = Vec::new();
    let mut regressions = Vec::new();
    for (name, prior) in &before {
        match (prior, after[name]) {
            (Some(_), None) => fixed.push(name.clone()),
            (None, Some(_)) => regressions.push(name.clone()),
            _ => {}
        }
    }
    Ok(Evaluation {
        baseline: policy.id(),
        candidate: NEXT,
        dataset_sha256: sha(data),
        cases: cases.len(),
        eligible: !fixed.is_empty() && regressions.is_empty(),
        fixed,
        regressions,
        before,
        after,
    })
}

pub fn evaluate(c: &Connection) -> Result<Value> {
    Ok(serde_json::to_value(compare(Policy::load(c)?, EVAL)?)?)
}

pub fn transition(c: &mut Connection, promote: bool, approved: bool) -> Result<Value> {
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let policy = Policy::load(&t)?;
    let previous = policy.id();
    let (action, next, evidence) = if promote {
        ensure!(approved, "promotion requires --approve");
        let proposals = analyze(&t, policy)?.proposals;
        let evaluation = compare(policy, EVAL)?;
        ensure!(
            !proposals.is_empty() && evaluation.eligible,
            "no observed proposal with a passing evaluation"
        );
        (
            "promote",
            NEXT,
            json!({"evaluation":evaluation,"proposals":proposals}),
        )
    } else {
        ensure!(previous != BASE, "already on baseline");
        (
            "rollback",
            BASE,
            json!({"reason":"operator requested rollback"}),
        )
    };
    t.execute("UPDATE config SET policy=? WHERE slot=1", [next])?;
    t.execute(
        "INSERT INTO decisions(at,action,previous,next,evidence) VALUES (?,?,?,?,?)",
        params![clock(), action, previous, next, evidence.to_string()],
    )?;
    t.commit()?;
    Ok(json!({"action":action,"from":previous,"to":next}))
}

pub fn dream(c: &mut Connection, limit: usize) -> Result<Value> {
    const SUITE: &str = "triage-probes-v1";
    let probes = [
        (
            "aliases",
            ("sandbox-import", "request-timeout"),
            ("sandbox-import", "network-timeout"),
            true,
        ),
        (
            "different-area",
            ("sandbox-import", "request-timeout"),
            ("sandbox-export", "network-timeout"),
            false,
        ),
        (
            "different-symptom",
            ("sandbox-import", "request-timeout"),
            ("sandbox-import", "decode-failed"),
            false,
        ),
    ];
    ensure!(
        (1..=probes.len()).contains(&limit),
        "dream probe limit must be between 1 and 3"
    );
    let started = std::time::Instant::now();
    let stamp = clock();
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let policy = Policy::load(&t)?;
    let mut results = Vec::new();
    let mut added = 0;
    for (probe, left, right, expected) in probes.into_iter().take(limit) {
        let observed = policy.same(left, right);
        let item = json!({"probe":probe,"source":"synthetic","left":left,"right":right,"expected_same":expected,
            "observed_same":observed,"passed":expected == observed});
        if expected != observed {
            added += t.execute(
                "INSERT OR IGNORE INTO dream_findings VALUES (?,?,?,?,?)",
                params![SUITE, policy.id(), probe, stamp, item.to_string()],
            )?;
        }
        results.push(item);
    }
    t.commit()?;
    Ok(
        json!({"mode":"shadow","suite":SUITE,"policy":policy.id(),"started_at":stamp,
        "duration_ms":started.elapsed().as_secs_f64()*1000.0,"results":results,"new_local_candidates":added}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn improvement_cannot_hide_a_false_merge() -> Result<()> {
        let cases = br#"[
          {"name":"fix","left":["save","request-timeout"],"right":["save","network-timeout"],"same":true},
          {"name":"regression","left":["sync","request-timeout"],"right":["sync","network-timeout"],"same":false}
        ]"#;
        let result = compare(Policy::Exact, cases)?;
        assert_eq!(result.fixed, ["fix"]);
        assert_eq!(result.regressions, ["regression"]);
        assert_eq!(result.after["regression"], Some("false_merge"));
        assert!(!result.eligible);
        Ok(())
    }
}
