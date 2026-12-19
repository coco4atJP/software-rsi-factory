//! Durable release outbox on the trusted controller, not a worker API.
use super::governance::{Gate, Policy, Release, Status};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS release_candidates (
  id TEXT PRIMARY KEY, product TEXT NOT NULL, cutoff INTEGER NOT NULL,
  manifest TEXT NOT NULL, state TEXT NOT NULL
    CHECK(state IN ('pending','approved','ready','published','superseded')),
  approval_actor TEXT, publication_ref TEXT,
  UNIQUE(product,cutoff)
);
";

/// Persist one immutable staged candidate per product and closed release window.
/// Caller supplies the active policy and trusted staging evidence.
pub fn stage(c: &mut Connection, policy: &Policy, now: u64, release: &Release) -> Result<Value> {
    let gate = policy.release_gate(release, None);
    ensure!(
        gate.status != Status::Blocked,
        "release cannot be staged: {}",
        gate.reason
    );
    let manifest = serde_json::to_string(release)?;
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    t.execute_batch(SCHEMA)?;

    let existing = t
        .query_row(
            "SELECT id,manifest FROM release_candidates WHERE product=? AND cutoff=?",
            params![release.product, release.cutoff],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?;
    if let Some((id, old)) = existing {
        ensure!(
            id == gate.candidate_id && old == manifest,
            "release window already frozen"
        );
    } else {
        let last: Option<u64> = t.query_row(
            "SELECT MAX(cutoff) FROM release_candidates WHERE product=?",
            [&release.product],
            |r| r.get(0),
        )?;
        ensure!(
            policy.cutoff(now, last) == Some(release.cutoff),
            "release is not in the active closed window"
        );
        // A new staged artifact replaces older unpublished candidates. A previous
        // outbox claim cannot be replaced until the publisher reconciles it.
        let unresolved: bool = t.query_row(
            "SELECT EXISTS(SELECT 1 FROM release_candidates WHERE product=? AND state='ready')",
            [&release.product],
            |r| r.get(0),
        )?;
        ensure!(!unresolved, "previous publication needs reconciliation");
        let prior = t
            .query_row(
                "SELECT manifest FROM release_candidates
             WHERE product=? AND state IN ('pending','approved')
             ORDER BY cutoff DESC LIMIT 1",
                [&release.product],
                |r| r.get::<_, String>(0),
            )
            .optional()?;
        if let Some(prior) = prior {
            let prior: Release = serde_json::from_str(&prior)?;
            ensure!(
                release.revisions.starts_with(&prior.revisions)
                    && release.revisions.len() > prior.revisions.len(),
                "a new candidate must extend the unpublished release batch"
            );
        }
        {
            let mut q = t.prepare(
                "SELECT manifest FROM release_candidates WHERE product=? AND state='published'",
            )?;
            for published in q.query_map([&release.product], |r| r.get::<_, String>(0))? {
                let published: Release = serde_json::from_str(&published?)?;
                ensure!(
                    !release
                        .revisions
                        .iter()
                        .any(|r| published.revisions.contains(r)),
                    "release contains an already published revision"
                );
            }
        }
        t.execute(
            "UPDATE release_candidates SET state='superseded'
             WHERE product=? AND state IN ('pending','approved')",
            [&release.product],
        )?;
        t.execute(
            "INSERT INTO release_candidates(id,product,cutoff,manifest,state) VALUES(?,?,?,?,'pending')",
            params![gate.candidate_id, release.product, release.cutoff, manifest],
        )?;
    }
    let out = inspect(&t, &gate.candidate_id)?;
    t.commit()?;
    Ok(out)
}

/// Record approval by an already authenticated human principal (operator boundary).
pub fn approve(c: &Connection, id: &str, actor: &str) -> Result<()> {
    ensure!(
        !actor.trim().is_empty() && actor.len() <= 128,
        "invalid approval actor"
    );
    ensure!(
        c.execute(
            "UPDATE release_candidates SET state='approved',approval_actor=?
             WHERE id=? AND state='pending'",
            params![actor, id],
        )? == 1,
        "candidate not pending"
    );
    Ok(())
}

/// Claim the outbox once and recheck the currently effective policy. The candidate
/// ID must be used as the idempotency key by any external publisher.
pub fn claim(c: &mut Connection, id: &str, policy: &Policy) -> Result<Gate> {
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let (state, manifest): (String, String) = t.query_row(
        "SELECT state,manifest FROM release_candidates WHERE id=?",
        [id],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    ensure!(
        matches!(state.as_str(), "pending" | "approved"),
        "candidate already dispatched or inactive"
    );
    let release: Release = serde_json::from_str(&manifest)?;
    let gate = policy.release_gate(&release, (state == "approved").then_some(id));
    ensure!(
        gate.candidate_id == id,
        "policy changed; candidate must be reconsidered"
    );
    if gate.allowed() {
        t.execute(
            "UPDATE release_candidates SET state='ready' WHERE id=?",
            [id],
        )?;
    }
    t.commit()?;
    Ok(gate)
}

/// Record the confirmed publication. Retry with the same receipt is idempotent.
pub fn confirm_published(c: &mut Connection, id: &str, publication_ref: &str) -> Result<()> {
    ensure!(
        !publication_ref.trim().is_empty() && publication_ref.len() <= 256,
        "invalid publication ref"
    );
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let (state, prior): (String, Option<String>) = t.query_row(
        "SELECT state,publication_ref FROM release_candidates WHERE id=?",
        [id],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    if state == "published" {
        ensure!(
            prior.as_deref() == Some(publication_ref),
            "publication receipt changed"
        );
    } else {
        ensure!(state == "ready", "candidate has not been dispatched");
        t.execute(
            "UPDATE release_candidates SET state='published',publication_ref=? WHERE id=?",
            params![publication_ref, id],
        )?;
    }
    t.commit()?;
    Ok(())
}

pub fn inspect(c: &Connection, id: &str) -> Result<Value> {
    let (p,cutoff,s,a,r): (String,u64,String,Option<String>,Option<String>) = c.query_row(
        "SELECT product,cutoff,state,approval_actor,publication_ref FROM release_candidates WHERE id=?",[id],
        |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?,r.get(4)?)),
    ).optional()?.context("release candidate does not exist")?;
    Ok(
        json!({"id":id,"product":p,"cutoff":cutoff,"state":s,"approval_actor":a,"publication_ref":r}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn candidate(cutoff: u64, revisions: Vec<String>) -> Release {
        Release {
            product: "sample".into(),
            cutoff,
            artifact_revision: revisions.last().unwrap().clone(),
            revisions,
            artifact_sha256: "a".repeat(64),
            smoke_passed: true,
            rollback_ref: "0".repeat(40),
        }
    }

    #[test]
    fn later_candidate_cannot_reuse_an_approval_or_drop_unreleased_changes() -> Result<()> {
        let mut c = Connection::open_in_memory()?;
        let policy = Policy::default();
        let a = "1".repeat(40);
        let b = "2".repeat(40);
        let start = 12 * policy.window_secs;
        let later = start + policy.window_secs;
        let first = candidate(start, vec![a.clone()]);
        let v = stage(&mut c, &policy, start, &first)?;
        let old = v["id"].as_str().unwrap();
        approve(&c, old, "demo-operator")?;
        assert!(stage(&mut c, &policy, later, &candidate(later, vec![b.clone()])).is_err());
        let replacement = candidate(later, vec![a, b]);
        let v = stage(&mut c, &policy, later, &replacement)?;
        let new = v["id"].as_str().unwrap();
        assert_ne!(old, new);
        assert!(claim(&mut c, old, &policy).is_err());
        assert!(!claim(&mut c, new, &policy)?.allowed());
        approve(&c, new, "demo-operator")?;
        assert!(claim(&mut c, new, &policy)?.allowed());
        confirm_published(&mut c, new, "demo-v1")?;
        confirm_published(&mut c, new, "demo-v1")?;
        assert!(confirm_published(&mut c, new, "demo-v2").is_err());
        assert!(claim(&mut c, new, &policy).is_err());
        Ok(())
    }
}
