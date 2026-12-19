//! Durable work orders, independent of the replaceable inbox projection.
//!
//! The trusted orchestrator records observations here. Neither a role claim
//! nor a passing local test grants merge authority. Worker processes must
//! never have write access to this database.
use super::{clock, policy, sha, sync, token};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS work_orders (
    id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS work_log (
    order_id TEXT NOT NULL REFERENCES work_orders(id), seq INTEGER NOT NULL,
    at TEXT NOT NULL, entry TEXT NOT NULL, PRIMARY KEY(order_id, seq)
);";

fn hex(s: &str, len: usize) -> bool {
    s.len() == len
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn bounded(s: &str) -> bool {
    !s.trim().is_empty() && s.len() <= 512 && !s.chars().any(char::is_control)
}

// Exact repository paths, not shell patterns, symlinks or target selectors.
// The checkout owner still has to verify the actual changed files and types.
fn relative(path: &str) -> bool {
    path.len() <= 256
        && path.split('/').all(|part| {
            !matches!(part, "" | "." | "..")
                && !part.eq_ignore_ascii_case(".git")
                && part
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
        })
}

/// A trusted selection, not a conversion of arbitrary feedback to instructions.
/// Repeating an identical selection is idempotent; retry using the order ID.
pub fn enqueue(
    c: &mut Connection,
    issue_id: &str,
    base: &str,
    expected: &str,
    paths: &[&str],
    max_attempts: u8,
) -> Result<String> {
    enqueue_with_binding(c, issue_id, base, expected, paths, max_attempts, |_, _| {
        Ok(())
    })
}

/// Persist the controller's trusted routing record in the same transaction as
/// the work order. No worker starts until both writes are durable.
pub(super) fn enqueue_with_binding(
    c: &mut Connection,
    issue_id: &str,
    base: &str,
    expected: &str,
    paths: &[&str],
    max_attempts: u8,
    bind: impl FnOnce(&Connection, &str) -> Result<()>,
) -> Result<String> {
    ensure!(hex(base, 40) || hex(base, 64), "invalid base revision");
    ensure!(
        bounded(expected) && (1..=8).contains(&max_attempts),
        "invalid work contract"
    );
    ensure!(
        (1..=64).contains(&paths.len()) && paths.iter().all(|p| relative(p)),
        "invalid scope"
    );
    let mut paths = paths.to_vec();
    paths.sort_unstable();
    paths.dedup();

    sync(c)?;
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    t.execute_batch(SCHEMA)?;
    let policy_id = policy(&t)?;
    // Refuse a stale selection if intake or policy changed after sync.
    let (kind, area, code, ids): (String,String,String,String) = t.query_row(
        "SELECT kind,area,code,evidence_ids FROM factory_issues
         WHERE id=? AND state!='inactive' AND EXISTS
         (SELECT 1 FROM inbox_cursor WHERE id=1 AND policy=? AND event_count=(SELECT COUNT(*) FROM events))",
        params![issue_id, policy_id],
        |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)),
    ).context("candidate unavailable or stale; refresh the inbox")?;
    let evidence_ids: Vec<String> = serde_json::from_str(&ids)?;
    let product: Option<String> = t
        .query_row("SELECT name FROM feedback_product WHERE id=1", [], |r| {
            r.get(0)
        })
        .optional()?;
    let snapshot = json!({
        "product":product, "issue_id":issue_id, "kind":kind, "area":area, "code":code,
        "evidence_ids":evidence_ids, "policy":policy_id, "base":base,
        "expected":expected, "paths":paths, "max_attempts":max_attempts,
    })
    .to_string();
    let id = sha(snapshot.as_bytes());
    t.execute(
        "INSERT INTO work_orders(id,snapshot,created_at) VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",
        params![id, snapshot, clock()],
    )?;
    bind(&t, &id)?;
    t.commit()?;
    Ok(id)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Passed,
    Failed,
    TimedOut,
    NotRun,
}

pub struct Receipt<'a> {
    pub verifier: &'a str,
    pub artifact: &'a str,
    pub suite: &'a str,
    pub outcome: Outcome,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
enum Action {
    Started,
    Claimed {
        persona: String,
        role: String,
    },
    HandedOff {
        from: String,
        to: String,
        note: String,
    },
    Submitted {
        author: String,
        artifact: String,
    },
    Tested {
        verifier: String,
        artifact: String,
        suite: String,
        outcome: Outcome,
    },
    Abandoned {
        reason: String,
    },
}

#[derive(Serialize, Deserialize)]
struct Entry {
    attempt: u32,
    #[serde(flatten)]
    action: Action,
}

#[derive(Default)]
struct History {
    attempt: u32,
    claims: BTreeMap<String, String>,
    handoffs: usize,
    submitted: Option<(String, String)>,
    outcome: Option<Outcome>,
    limit: u32,
    seq: usize,
}

impl History {
    fn state(&self) -> &'static str {
        match self.outcome {
            Some(Outcome::Passed) => "verified",
            Some(_) if self.attempt >= self.limit => "exhausted",
            Some(_) => "queued",
            None if self.attempt == 0 => "queued",
            None if self.submitted.is_some() => "verifying",
            None => "running",
        }
    }

    fn apply(&mut self, entry: &Entry) -> Result<()> {
        let n = entry.attempt;
        if matches!(entry.action, Action::Started) {
            ensure!(
                self.state() == "queued" && n == self.attempt + 1,
                "order not queued"
            );
            self.attempt = n;
            self.claims.clear();
            self.handoffs = 0;
            self.submitted = None;
            self.outcome = None;
        } else {
            ensure!(
                n != 0 && self.attempt == n && self.outcome.is_none(),
                "attempt not active"
            );
            self.record(&entry.action)?;
        }
        self.seq += 1;
        Ok(())
    }

    fn record(&mut self, action: &Action) -> Result<()> {
        match action {
            Action::Started => unreachable!(),
            Action::Claimed { persona, role } => {
                ensure!(
                    token(persona) && token(role) && self.claims.len() < 64,
                    "invalid claim"
                );
                ensure!(
                    !self.claims.contains_key(persona),
                    "persona already claimed"
                );
                self.claims.insert(persona.clone(), role.clone());
            }
            Action::HandedOff { from, to, note } => {
                ensure!(
                    from != to && self.claims.contains_key(from) && self.claims.contains_key(to),
                    "unclaimed handoff"
                );
                ensure!(bounded(note) && self.handoffs < 128, "invalid handoff");
                self.handoffs += 1;
            }
            Action::Submitted { author, artifact } => {
                ensure!(
                    self.submitted.is_none()
                        && self.claims.contains_key(author)
                        && hex(artifact, 64),
                    "invalid submission"
                );
                self.submitted = Some((author.clone(), artifact.clone()));
            }
            Action::Tested {
                verifier,
                artifact,
                suite,
                outcome,
            } => {
                let (author, digest) = self.submitted.as_ref().context("no artifact submitted")?;
                ensure!(
                    author != verifier && self.claims.contains_key(verifier),
                    "independent verifier required"
                );
                ensure!(
                    artifact == digest && hex(suite, 64),
                    "test evidence mismatch"
                );
                self.outcome = Some(*outcome);
            }
            Action::Abandoned { reason } => {
                ensure!(bounded(reason), "missing interruption reason");
                self.outcome = Some(Outcome::NotRun);
            }
        }
        Ok(())
    }
}

// Replay is bounded by the order's attempt, claim and handoff budgets. The
// same transition checks run on replay as on append. A single SQLite write
// transaction serializes competing coordinators, including after restart.
fn replay(
    c: &Connection,
    id: &str,
    mut visit: impl FnMut(String, &Entry),
) -> Result<(History, Value)> {
    let raw: String = c.query_row("SELECT snapshot FROM work_orders WHERE id=?", [id], |r| {
        r.get(0)
    })?;
    ensure!(sha(raw.as_bytes()) == id, "work contract changed");
    let snapshot: Value = serde_json::from_str(&raw)?;
    let mut history = History {
        limit: serde_json::from_value(snapshot["max_attempts"].clone())?,
        ..Default::default()
    };
    let mut q = c.prepare("SELECT seq,at,entry FROM work_log WHERE order_id=? ORDER BY seq")?;
    let mut rows = q.query([id])?;
    while let Some(row) = rows.next()? {
        ensure!(
            row.get::<_, usize>(0)? == history.seq + 1,
            "work log sequence gap"
        );
        let entry: Entry = serde_json::from_str(&row.get::<_, String>(2)?)?;
        history.apply(&entry)?;
        visit(row.get(1)?, &entry);
    }
    Ok((history, snapshot))
}

fn append(c: &mut Connection, id: &str, n: Option<u32>, action: Action) -> Result<u32> {
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let (mut history, _) = replay(&t, id, |_, _| {})?;
    let attempt = n.unwrap_or(history.attempt + 1);
    let entry = Entry { attempt, action };
    history.apply(&entry)?;
    t.execute(
        "INSERT INTO work_log(order_id,seq,at,entry) VALUES (?,?,?,?)",
        params![id, history.seq, clock(), serde_json::to_string(&entry)?],
    )?;
    t.commit()?;
    Ok(attempt)
}

pub fn start(c: &mut Connection, id: &str) -> Result<u32> {
    append(c, id, None, Action::Started)
}

pub fn claim(c: &mut Connection, id: &str, n: u32, persona: &str, role: &str) -> Result<()> {
    append(
        c,
        id,
        Some(n),
        Action::Claimed {
            persona: persona.into(),
            role: role.into(),
        },
    )?;
    Ok(())
}

pub fn handoff(
    c: &mut Connection,
    id: &str,
    n: u32,
    from: &str,
    to: &str,
    note: &str,
) -> Result<()> {
    append(
        c,
        id,
        Some(n),
        Action::HandedOff {
            from: from.into(),
            to: to.into(),
            note: note.into(),
        },
    )?;
    Ok(())
}

pub fn submit(c: &mut Connection, id: &str, n: u32, author: &str, artifact: &str) -> Result<()> {
    append(
        c,
        id,
        Some(n),
        Action::Submitted {
            author: author.into(),
            artifact: artifact.into(),
        },
    )?;
    Ok(())
}

pub fn finish(c: &mut Connection, id: &str, n: u32, r: Receipt<'_>) -> Result<()> {
    append(
        c,
        id,
        Some(n),
        Action::Tested {
            verifier: r.verifier.into(),
            artifact: r.artifact.into(),
            suite: r.suite.into(),
            outcome: r.outcome,
        },
    )?;
    Ok(())
}

/// A crash or missing test runner is not evidence of a passing or failing test.
pub fn abandon(c: &mut Connection, id: &str, n: u32, reason: &str) -> Result<()> {
    append(
        c,
        id,
        Some(n),
        Action::Abandoned {
            reason: reason.into(),
        },
    )?;
    Ok(())
}

pub fn status(c: &Connection, id: &str) -> Result<Value> {
    let mut log = Vec::new();
    let (history, snapshot) = replay(c, id, |at, e| log.push(json!({"at":at,"entry":e})))?;
    Ok(
        json!({"id":id, "state":history.state(), "snapshot":snapshot,
        "attempts":history.attempt, "log":log}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core;
    use std::path::Path;

    fn select(c: &mut Connection) -> Result<String> {
        core::collect(c, core::EXAMPLE)?;
        core::sync(c)?;
        let candidate: String = c.query_row(
            "SELECT id FROM factory_issues WHERE code='request-timeout'",
            [],
            |r| r.get(0),
        )?;
        let paths = ["src/ui.rs", "src/error.rs"];
        let id = enqueue(c, &candidate, &"f".repeat(40), "show retry", &paths, 2)?;
        assert_eq!(
            id,
            enqueue(
                c,
                &candidate,
                &"f".repeat(40),
                "show retry",
                &["src/error.rs", "src/ui.rs"],
                2
            )?
        );
        Ok(id)
    }

    #[test]
    fn frozen_order_survives_issue_retirement_and_database_reopen() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("factory.db");
        let mut c = core::db(&path)?;
        let id = select(&mut c)?;
        let snap = status(&c, &id)?["snapshot"].clone();
        assert_eq!(snap["evidence_ids"], json!(["demo-01", "demo-03"]));
        let attempt = start(&mut c, &id)?;
        core::transition(&mut c, true, true)?;
        core::sync(&mut c)?;
        assert!(
            core::issues(&c, "", 100)?
                .iter()
                .all(|v| v["id"] != snap["issue_id"])
        );
        let mut second = core::db(&path)?;
        assert!(start(&mut second, &id).is_err());
        drop(c);
        assert_eq!(status(&second, &id)?["snapshot"], snap);
        abandon(&mut second, &id, attempt, "worker interrupted")?;
        let n = start(&mut second, &id)?;
        assert_eq!(n, 2);
        assert!(abandon(&mut second, &id, attempt, "stale retry").is_err());
        abandon(&mut second, &id, n, "no runner")?;
        assert_eq!(status(&second, &id)?["state"], "exhausted");
        assert!(start(&mut second, &id).is_err());
        Ok(())
    }

    #[test]
    fn receipt_bound_to_attempt_digest_and_independent_claim() -> Result<()> {
        let mut c = core::db(Path::new(":memory:"))?;
        let id = select(&mut c)?;
        let suite = sha(b"held-out");
        for (n, outcome) in [(1, Outcome::Failed), (2, Outcome::Passed)] {
            let artifact = sha(&[n as u8]);
            assert_eq!(start(&mut c, &id)?, n);
            claim(&mut c, &id, n, "builder", "implementation")?;
            assert!(handoff(&mut c, &id, n, "builder", "test", "review").is_err());
            claim(&mut c, &id, n, "test", "verification")?;
            handoff(&mut c, &id, n, "builder", "test", "review")?;
            submit(&mut c, &id, n, "builder", &artifact)?;
            assert!(submit(&mut c, &id, n, "builder", &artifact).is_err());
            assert_eq!(status(&c, &id)?["state"], "verifying");
            let receipt = || Receipt {
                verifier: "test",
                artifact: &artifact,
                suite: &suite,
                outcome,
            };
            assert!(
                finish(
                    &mut c,
                    &id,
                    n,
                    Receipt {
                        verifier: "builder",
                        ..receipt()
                    }
                )
                .is_err()
            );
            assert!(
                finish(
                    &mut c,
                    &id,
                    n,
                    Receipt {
                        artifact: &sha(b"other"),
                        ..receipt()
                    }
                )
                .is_err()
            );
            assert!(finish(&mut c, &id, n - 1, receipt()).is_err());
            finish(&mut c, &id, n, receipt())?;
            assert!(finish(&mut c, &id, n, receipt()).is_err());
        }
        let state = status(&c, &id)?;
        assert_eq!(state["state"], "verified");
        assert_eq!(state["attempts"], 2);
        assert_eq!(state["log"][5]["entry"]["outcome"], "failed");
        assert_eq!(state["log"][11]["entry"]["outcome"], "passed");
        assert!(start(&mut c, &id).is_err());
        Ok(())
    }

    #[test]
    fn rejects_invalid_scope_and_never_treats_missing_or_late_checks_as_passed() -> Result<()> {
        let mut c = core::db(Path::new(":memory:"))?;
        let id = select(&mut c)?;
        let snap = status(&c, &id)?["snapshot"].clone();
        for p in [
            "../foo",
            "src/*",
            "/root",
            ".git/config",
            "a\\b",
            "a//b",
            "",
        ] {
            assert!(
                enqueue(
                    &mut c,
                    snap["issue_id"].as_str().unwrap(),
                    &"f".repeat(40),
                    "retry",
                    &[p],
                    2
                )
                .is_err()
            );
        }
        let hash = sha(b"artifact");
        for outcome in [Outcome::TimedOut, Outcome::NotRun] {
            let n = start(&mut c, &id)?;
            claim(&mut c, &id, n, "maker", "fix")?;
            claim(&mut c, &id, n, "checker", "test")?;
            submit(&mut c, &id, n, "maker", &hash)?;
            finish(
                &mut c,
                &id,
                n,
                Receipt {
                    verifier: "checker",
                    artifact: &hash,
                    suite: &sha(b"suite"),
                    outcome,
                },
            )?;
        }
        let state = status(&c, &id)?;
        assert_eq!(state["state"], "exhausted");
        assert_eq!(state["log"][4]["entry"]["outcome"], "timed_out");
        assert_eq!(state["log"][9]["entry"]["outcome"], "not_run");
        Ok(())
    }
}
