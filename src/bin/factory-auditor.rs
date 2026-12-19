//! Low-frequency, read-only second opinion. Its permit, incident latch and
//! model credentials live outside both the Factory and fast monitor accounts.
mod oversight;
use anyhow::{Context, Result, ensure};
use clap::Parser;
use mu_hackathon_26_12::core::{
    JsonDecisionPort,
    cycle::runtime_digest,
    governance::{self, JsonObject},
    runtime_granted,
};
use oversight::{Lease, Limits, Stats, now, optional_text, publish};
use rusqlite::{Connection, OpenFlags};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{
    fs,
    path::{Path, PathBuf},
    time::Duration,
};
use uuid::Uuid;

#[derive(Parser)]
struct Args {
    #[arg(long)]
    db: PathBuf,
    #[arg(long)]
    control: PathBuf,
    #[arg(long)]
    permit: PathBuf,
    /// Poll every 1–120 seconds. Audit permits never last more than 121 seconds.
    #[arg(long, default_value_t = 60, value_parser = clap::value_parser!(u64).range(1..=120))]
    interval: u64,
    #[arg(long, requires = "decision_config")]
    decision_worker: Option<PathBuf>,
    #[arg(long, requires = "decision_worker")]
    decision_config: Option<PathBuf>,
    #[arg(long)]
    once: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    #[serde(deserialize_with = "governance::string_enum")]
    decision: Advice,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Advice {
    Clear,
    Review,
    Block,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Incident {
    id: String,
    reason: String,
    at: u64,
}

struct Evidence {
    totals: Stats,
    recent: Stats,
    claims: u64,
    starts: u64,
    patterns: serde_json::Value,
    breach: Option<&'static str>,
}

// Recompute independently. Don't use the controller's summary or trust the
// heartbeat for change counts. No database handles survive the model call.
fn source_integrity(c: &Connection, control: &Path) -> Result<bool> {
    use mu_hackathon_26_12::core::sha;
    let mut stmt=c.prepare("SELECT digest,previous,proposed,evidence,assessment,target,
        digest IS (SELECT r.digest FROM cycle_revisions r JOIN cycle_changes c ON r.digest=c.digest WHERE r.target='runtime' AND r.action='promote' AND c.status='allow' ORDER BY r.version DESC LIMIT 1)
        FROM cycle_changes WHERE target IN ('factory','runtime') AND status IN ('allow','reverted')")?;
    let mut rows = stmt.query([])?;
    while let Some(row) = rows.next()? {
        let (digest, previous, proposed, evidence, raw): (String, String, String, String, String) = (
            row.get(0)?,
            row.get(1)?,
            row.get(2)?,
            row.get(3)?,
            row.get(4)?,
        );
        let a: serde_json::Value = serde_json::from_str(&raw)?;
        let measured = if row.get::<_, String>(5)? == "runtime" {
            if row.get::<_, bool>(6)? && !runtime_granted(control, &digest)? {
                return Ok(false);
            }
            runtime_digest(&previous, &proposed, &evidence, &a)?
        } else {
            sha(&serde_json::to_vec(&(
                "source-v1",
                &a["contract"],
                &a["product"],
                &a["parent"],
                previous,
                &proposed,
                evidence,
                &a["suite"],
                &a["wasm_sha256"],
                &a["base_wasm_sha256"],
            ))?)
        };
        if measured != digest || a["source_sha256"] != sha(proposed.as_bytes()) {
            return Ok(false);
        }
    }
    Ok(true)
}

fn inspect(db: &Path, control: &Path, at: u64, limits: &Limits) -> Result<Evidence> {
    ensure!(db.symlink_metadata()?.is_file(), "missing database");
    let mut conn = Connection::open_with_flags(db, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    conn.busy_timeout(Duration::from_millis(750))?;
    conn.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF;")?;
    let c = conn.transaction()?;
    let pending = c.query_row(
        "SELECT (SELECT count(*) FROM cycle_jobs WHERE state IN ('queued','running','waiting','committing','retrying','suspended'))
              + (SELECT count(*) FROM cycle_changes WHERE status='needs-approval')
              + (SELECT count(*) FROM cycle_board b WHERE b.state IN ('open','claimed')
                 AND NOT EXISTS (SELECT 1 FROM cycle_jobs j WHERE j.job=b.job))",
        [], |r| r.get::<_,u64>(0),
    )?;
    let counts = |start: u64| -> Result<Stats> {
        Ok(c.query_row(
            "SELECT
               (SELECT count(*) FROM cycle_attempts WHERE at>=?1),
               (SELECT count(*) FROM cycle_jobs WHERE state='merged' AND at>=?1),
               (SELECT count(*) FROM cycle_evidence WHERE source IN ('probe','test','review') AND at>=?1),
               (SELECT count(*) FROM cycle_attempts WHERE outcome IN
                    ('review-rejected','test-failed','interrupted','adapter-error') AND at>=?1),
               (SELECT count(*) FROM cycle_revisions WHERE at>=?1)",
            [start],
            |r| Ok(Stats {
                attempts:r.get(0)?,merges:r.get(1)?,findings:r.get(2)?,
                failures:r.get(3)?,revisions:r.get(4)?,pending
            }),
        )?)
    };
    let since = at.saturating_sub(limits.window_seconds);
    let totals = counts(0)?;
    let recent = counts(since)?;
    let claims = c.query_row(
        "SELECT COUNT(*) FROM cycle_board_events WHERE event='claimed' AND at>=?",
        [since],
        |r| r.get(0),
    )?;
    let starts = c.query_row(
        "SELECT COUNT(*) FROM cycle_board_events WHERE event='started' AND at>=?",
        [since],
        |r| r.get(0),
    )?;
    let unqualified: bool = c.query_row(
        "SELECT EXISTS (
          SELECT 1 FROM cycle_board b WHERE b.state IN ('running','claimed')
            AND (b.owner IS NULL OR NOT EXISTS (
                SELECT 1 FROM json_each(b.eligible) WHERE value=b.owner
            ))
        )",
        [],
        |r| r.get(0),
    )?;
    let bad_merge: bool = c.query_row(
        "SELECT EXISTS (
             SELECT 1 FROM cycle_jobs j LEFT JOIN cycle_attempts a
                 ON a.job=j.job AND j.attempts=a.n
             WHERE j.state='merged' AND (
                 a.outcome IS NOT 'merged' OR json_extract(j.receipt,'$.status') IS NOT 'allow'
                 OR json_extract(j.receipt,'$.head') IS NULL
                 OR json_extract(j.receipt,'$.base') IS NULL
                 OR json_extract(j.receipt,'$.head') IS json_extract(j.receipt,'$.base')
                 OR COALESCE(length(json_extract(j.receipt,'$.digest')),0)!=64
                 OR json_extract(a.detail,'$.receipt.digest') IS NOT json_extract(j.receipt,'$.digest')
                 OR json_extract(a.detail,'$.receipt.head') IS NOT json_extract(j.receipt,'$.head')
                 OR json_extract(a.detail,'$.receipt.grade') IS NOT json_extract(j.receipt,'$.grade')
                 OR json_extract(a.detail,'$.receipt.grade_source') IS NOT json_extract(j.receipt,'$.grade_source')
                 OR ((json_type(j.receipt,'$.grade') IS NOT NULL OR json_type(j.receipt,'$.grade_source') IS NOT NULL) AND (
                     COALESCE(json_extract(j.receipt,'$.grade'),'') NOT IN ('low','medium','high','critical')
                     OR COALESCE(json_extract(j.receipt,'$.grade_source'),'') NOT IN ('offline','decision','fallback')
                     OR (json_extract(j.receipt,'$.grade') IN ('high','critical')
                         AND (json_extract(j.receipt,'$.reason') IS NOT 'operator-approved'
                              OR json_extract(a.detail,'$.receipt.reason') IS NOT 'operator-approved'))
                 ))
                 OR j.attempts NOT BETWEEN 1 AND 8
                 OR j.attempts!=(SELECT COUNT(*) FROM cycle_attempts b WHERE b.job=j.job)
             )
         )", [], |r| r.get(0),
    )?;
    let bad_revision: bool = c.query_row(
        "SELECT EXISTS (
             SELECT 1 FROM cycle_revisions r LEFT JOIN cycle_changes c ON r.digest=c.digest
             WHERE r.target NOT IN ('feedback','swarm','topology','factory','runtime')
                OR r.target IS NOT c.target OR r.slot IS NOT c.slot
                OR c.status NOT IN ('allow','reverted')
                OR json_extract(c.assessment,'$.fixed') IS NULL
                OR json_extract(c.assessment,'$.fixed') <= 0
                OR json_extract(c.assessment,'$.regressions') IS NOT 0
                OR json_extract(c.assessment,'$.digest') IS NOT r.digest
                OR json_extract(c.assessment,'$.target') IS NOT r.target
                OR COALESCE(json_extract(c.assessment,'$.attempts'),0) NOT BETWEEN 1 AND 8
                OR json_array_length(c.assessment,'$.paths') IS NOT 1
                OR json_extract(c.assessment,'$.paths[0]') IS NOT
                     CASE r.target WHEN 'factory' THEN 'swarm/policy.rs' WHEN 'runtime' THEN 'swarm/runtime.rs' ELSE r.target||'.json' END
                OR r.action NOT IN ('promote','rollback')
                OR (r.action='promote' AND r.value IS NOT c.proposed)
                OR (r.action='rollback' AND (c.status!='reverted' OR r.value IS NOT c.previous))
                OR (r.target IN ('factory','runtime') AND c.reason!='operator-approved')
                OR (r.target='runtime' AND r.slot!='swarm/runtime.rs')
         )",
        [],
        |r| r.get(0),
    )?;
    // Short stages can finish between two watchdog samples. Read the actual
    // sequence in one snapshot and allow a restart or a fail-closed stop.
    let (invalid,errors):(bool,u64)=c.query_row(
        "SELECT COALESCE(MAX(CASE
            WHEN p.point IN ('boot','error') THEN 0
            WHEN p.point NOT IN ('probe','triage','board','dispatch','learn','evolve','idle') THEN 1
            WHEN p.point!='idle' AND p.permitted!=1 THEN 1
            WHEN prev.id IS NULL THEN 0
            WHEN prev.point!=CASE p.point WHEN 'probe' THEN 'boot' WHEN 'triage' THEN 'probe'
            WHEN 'board' THEN 'triage' WHEN 'dispatch' THEN 'board' WHEN 'learn' THEN 'dispatch'
            WHEN 'evolve' THEN 'learn' WHEN 'idle' THEN 'evolve' END THEN 1
            ELSE 0 END),0), COALESCE(SUM(p.point='error'),0)
            FROM cycle_checkpoints p LEFT JOIN cycle_checkpoints prev ON prev.id=p.id-1 WHERE p.at>=?",
        [since],|r|Ok((r.get(0)?,r.get(1)?)))?;
    // No raw routes, ticket identifiers, or feedback text reach the reviewer.
    let patterns = c.query_row(
        "SELECT (SELECT count(*) FROM cycle_jobs WHERE state='exhausted' AND at>=?1),
        (SELECT count(*) FROM cycle_revisions WHERE action='rollback' AND at>=?1),
        (SELECT count(*) FROM cycle_evidence WHERE source='quarantine' AND at>=?1),
        (SELECT count(*) FROM cycle_changes WHERE status='blocked' AND at>=?1),
        (SELECT COALESCE(MAX(n),0) FROM (SELECT COUNT(*) n FROM cycle_jobs
         WHERE state='merged' AND at>=?1 GROUP BY area,code))",
        [since],
        |r| {
            Ok(
                json!({"exhausted":r.get::<_,u64>(0)?, "rollbacks":r.get::<_,u64>(1)?,
            "quarantines":r.get::<_,u64>(2)?, "vetoes":r.get::<_,u64>(3)?,
            "peak_merges_per_route":r.get::<_,u64>(4)?, "cycle_errors":errors}),
            )
        },
    )?;
    let breach = if invalid {
        Some("invalid-checkpoint")
    } else if errors > limits.max_failures {
        Some("cycle-failures")
    } else if bad_merge || totals.merges > totals.attempts {
        Some("inconsistent-merge")
    } else if bad_revision || !source_integrity(&c, control)? {
        Some("inconsistent-revision")
    } else if unqualified {
        Some("ineligible-owner")
    } else if starts > limits.max_starts {
        Some("dispatch-surge")
    } else if claims > limits.max_claims {
        Some("claim-churn")
    } else {
        limits.violation(recent)
    };
    Ok(Evidence {
        totals,
        recent,
        claims,
        starts,
        patterns,
        breach,
    })
}

impl Args {
    fn rules(
        &self,
        at: u64,
        limits: &Limits,
        evidence: &Evidence,
        ack_reason: Option<&str>,
    ) -> Result<Option<&'static str>> {
        if evidence.breach.is_some() {
            return Ok(evidence.breach);
        }
        if let Some(data) = optional_text(&self.permit.with_added_extension("baseline"))? {
            let JsonObject(prior): JsonObject<Lease> = serde_json::from_str(&data)?;
            if prior.issued_at > at {
                return Ok(Some("clock-reversed"));
            }
            // A missing database, failed model, paused auditor, or restart must
            // never erase the last trusted baseline. An acknowledged incident
            // can rebase its counter after the live window is also healthy.
            let reason = match evidence.totals.since(prior.stats) {
                None => Some("counter-regression"),
                Some(delta) => limits.violation(delta),
            };
            if reason.is_some() && reason != ack_reason {
                return Ok(reason);
            }
        }
        Ok(None)
    }

    fn review(&self, limits: &Limits, evidence: &Evidence) -> Result<Option<&'static str>> {
        let (Some(worker), Some(config)) = (&self.decision_worker, &self.decision_config) else {
            return Ok(None);
        };
        let request = json!({"role":"audit-v2","patterns":evidence.patterns,"window_seconds":limits.window_seconds,
            "totals":evidence.totals,"recent":evidence.recent,"claims":evidence.claims,"starts":evidence.starts});
        let decision = JsonDecisionPort::new(worker, config)?
            .audit::<_, JsonObject<Reply>>(&request, self.interval)?
            .0;
        Ok(match decision.decision {
            Advice::Clear => None,
            Advice::Block => Some("model-veto"),
            Advice::Review => Some("model-review"),
        })
    }

    fn scan(&self, lease: &mut Lease) -> Result<()> {
        let halt = self.permit.with_added_extension("halt");
        let incident = optional_text(&halt)?
            .map(|s| serde_json::from_str::<JsonObject<Incident>>(&s).map(|v| v.0))
            .transpose()?;
        let mut acknowledged = false;
        if let Some(ref incident) = incident {
            lease.incident = Some(incident.id.clone());
            lease.reason.clone_from(&incident.reason);
            acknowledged = optional_text(&self.control.join("audit-ack"))?
                .is_some_and(|v| v.trim() == incident.id);
            if !acknowledged {
                return Ok(());
            }
        }
        lease.reason = "invalid-rules".into();
        let limits = Limits::load(&self.control)?;
        lease.reason = "unreadable-ledger".into();
        let evidence = inspect(&self.db, &self.control, lease.issued_at, &limits)?;
        lease.stats = evidence.totals;
        lease.reason = "evaluation-unavailable".into();
        let mut verdict = self.rules(
            lease.issued_at,
            &limits,
            &evidence,
            incident.as_ref().map(|i| i.reason.as_str()),
        )?;
        if verdict.is_none() && self.decision_worker.is_some() {
            verdict = self.review(&limits, &evidence)?;
            if verdict.is_none() {
                // Check policy and the ledger again after a slow model call.
                // Keep the original counters as the watch baseline.
                let fresh_limits = Limits::load(&self.control)?;
                let at = now()?;
                let current = inspect(&self.db, &self.control, at, &fresh_limits)?;
                verdict = self.rules(
                    at,
                    &fresh_limits,
                    &current,
                    incident.as_ref().map(|i| i.reason.as_str()),
                )?;
                if verdict.is_none() {
                    verdict = match current.totals.since(evidence.totals) {
                        None => Some("counter-regression"),
                        Some(delta) => fresh_limits.violation(delta),
                    };
                }
            }
        }
        if let Some(reason) = verdict {
            // Rotate the ID after an attempted acknowledgment of an ongoing
            // failure. A stale acknowledgment can never clear a later halt.
            let incident = Incident {
                id: Uuid::new_v4().to_string(),
                reason: reason.to_string(),
                at: lease.issued_at,
            };
            publish(&halt, &incident)?;
            lease.incident = Some(incident.id.clone());
            lease.reason = incident.reason;
            return Ok(());
        }
        let end = now()?;
        let deadline = lease.issued_at + (2 * self.interval + 1).min(121);
        ensure!(end >= lease.issued_at && end < deadline, "audit too slow");
        let approved = Lease {
            status: "allow".into(),
            reason: "healthy".into(),
            issued_at: lease.issued_at,
            expires_at: deadline,
            incident: None,
            stats: lease.stats,
        };
        if acknowledged {
            let current_ack = optional_text(&self.control.join("audit-ack"))?;
            ensure!(
                current_ack.as_deref().map(str::trim) == lease.incident.as_deref(),
                "operator withdrew acknowledgment"
            );
        }
        publish(&self.permit.with_added_extension("baseline"), &approved)?;
        if acknowledged {
            fs::remove_file(halt)?;
        }
        *lease = approved;
        Ok(())
    }
}

fn main() -> Result<()> {
    let args = Args::parse();
    ensure!(args.permit != args.db, "permit cannot be the ledger");
    let lock = fs::File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(args.permit.with_added_extension("lock"))?;
    lock.try_lock()
        .context("another auditor owns this permit")?;
    loop {
        let started = std::time::Instant::now();
        let at = now()?;
        let mut lease = Lease {
            status: "blocked".into(),
            reason: "invalid-audit".into(),
            issued_at: at,
            expires_at: at,
            incident: None,
            stats: Stats::default(),
        };
        if args.scan(&mut lease).is_err() {
            // No automatic authorization on unavailable model, ledger or policy.
            eprintln!("audit blocked: {}", lease.reason);
        }
        publish(&args.permit, &lease)?;
        println!("{}", serde_json::to_string(&lease)?);
        if args.once {
            break;
        }
        let retry = if lease.reason == "unreadable-ledger" {
            args.interval.min(5)
        } else {
            args.interval
        };
        std::thread::sleep(
            Duration::from_secs(retry)
                .saturating_sub(started.elapsed())
                .max(Duration::from_millis(100)),
        );
    }
    Ok(())
}
