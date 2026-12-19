//! Operator-controlled unattended service for the sample product only.
//! The publish target is a private local directory, never GitHub or production.
use super::{
    db,
    governance::{Policy, Release, Status},
    pilot,
    pilot_worker::Rule,
    read_json, release_ledger, sha,
};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    fs::{self, File},
    io::Write,
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

const PRODUCT: &str = "basket-pilot";
const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS pilot_service (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  destination TEXT NOT NULL, window_secs INTEGER NOT NULL,
  order_id TEXT, ready_at INTEGER, staged TEXT, production_id TEXT
);
";

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Artifact {
    order: String,
    cutoff: u64,
    revision: String,
    rollback: String,
    rule: String,
    sha256: String,
}

struct Service {
    db_path: PathBuf,
    stage_dir: PathBuf,
    policy: Policy,
}
impl Service {
    fn new(path: &Path, destination: &Path, window_secs: u64) -> Result<Self> {
        ensure!(
            (1..=86_400).contains(&window_secs),
            "invalid sample release interval"
        );
        fs::create_dir_all(destination)?;
        let stage_dir = destination.canonicalize()?;
        let dest = stage_dir.to_str().context("staging path is not UTF-8")?;
        let c = db(path)?;
        c.execute_batch(SCHEMA)?;
        c.execute(
            "INSERT OR IGNORE INTO pilot_service(singleton,destination,window_secs) VALUES (1,?,?)",
            params![dest, window_secs],
        )?;
        let stored: (String, u64) = c.query_row(
            "SELECT destination,window_secs FROM pilot_service WHERE singleton=1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?;
        ensure!(
            stored == (dest.to_owned(), window_secs),
            "pilot database is already bound to a different staging configuration"
        );
        Ok(Self {
            db_path: path.canonicalize()?,
            stage_dir,
            policy: Policy {
                window_secs,
                ..Policy::default()
            },
        })
    }

    fn tick(&self, reproducer: &Path, proposer: (&Path, Option<&Path>)) -> Result<Value> {
        let c = db(&self.db_path)?;
        let known: (Option<String>, Option<u64>) = c.query_row(
            "SELECT order_id,ready_at FROM pilot_service WHERE singleton=1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?;
        let now = || -> Result<u64> { Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs()) };
        if let (Some(id), ready) = known {
            return if ready.is_some() {
                self.stage(&id, now()?)
            } else {
                Ok(json!({"state":"no-verified-change","order":id}))
            };
        }
        if !pilot::queued(&self.db_path)? {
            return Ok(json!({"state":"waiting-for-report"}));
        }
        let result = pilot::run_with_workers(&self.db_path, reproducer, proposer)?;
        let order = result["order"]["id"]
            .as_str()
            .context("pilot outcome has no order")?;
        if result["local_merge"].is_null() {
            ensure!(
                result["order"]["state"] == "exhausted",
                "pilot did not finish"
            );
            c.execute(
                "UPDATE pilot_service SET order_id=? WHERE singleton=1 AND order_id IS NULL",
                [order],
            )?;
            return Ok(json!({"state":"no-verified-change","order":order}));
        }
        let observed = now()?;
        self.remember_merge(order, observed)?;
        self.stage(order, observed)
    }

    fn remember_merge(&self, order: &str, now: u64) -> Result<()> {
        let c = db(&self.db_path)?;
        // The durable outbox records when this controller first observed the
        // verified merge. A missed tick may delay but never backdate a release.
        c.execute(
            "UPDATE pilot_service SET order_id=?,ready_at=? WHERE singleton=1 AND order_id IS NULL",
            params![order, now],
        )?;
        Ok(())
    }

    fn stage(&self, id: &str, now: u64) -> Result<Value> {
        let mut c = db(&self.db_path)?;
        let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let (stored, ready, encoded, production): (String, u64, Option<String>, Option<String>) =
            t.query_row("SELECT order_id,ready_at,staged,production_id FROM pilot_service WHERE singleton=1",
            [], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)))?;
        ensure!(stored == id, "pilot merge changed");
        let (artifact, wrote_new) = if let Some(encoded) = encoded {
            let artifact: Artifact = serde_json::from_str(&encoded)?;
            self.check(&artifact)?;
            (artifact, false)
        } else {
            let next = (ready / self.policy.window_secs + 1) * self.policy.window_secs;
            let Some(cutoff) = self.policy.cutoff(now, None).filter(|n| *n >= next) else {
                return Ok(json!({"state":"waiting-for-window","order":id,"next_cutoff":next}));
            };
            let (rollback, revision, rule) = pilot::verified_artifact(&t, id)?;
            let mut artifact = Artifact {
                order: id.to_owned(),
                cutoff,
                revision,
                rollback,
                sha256: sha(rule.as_bytes()),
                rule,
            };
            let path = self.artifact_path(&artifact.revision);
            let mut wrote_new = false;
            // Use the revision as the filesystem idempotency key. If the process
            // died after persisting the file but before committing SQLite, recover
            // the original cutoff rather than creating another release.
            if let Some(prior) = read_artifact(&path)? {
                ensure!(
                    prior.cutoff >= next
                        && prior.cutoff <= cutoff
                        && self.policy.cutoff(prior.cutoff, None) == Some(prior.cutoff),
                    "existing staging receipt is outside a valid window"
                );
                artifact.cutoff = prior.cutoff;
                ensure!(prior == artifact, "conflicting staging receipt");
            } else {
                let mut file = tempfile::NamedTempFile::new_in(&self.stage_dir)?;
                serde_json::to_writer(&mut file, &artifact)?;
                file.write_all(b"\n")?;
                file.as_file().sync_all()?;
                file.persist_noclobber(path)
                    .context("publish staging artifact without overwrite")?;
                wrote_new = true;
            }
            self.check(&artifact)?;
            #[cfg(unix)]
            File::open(&self.stage_dir)?.sync_all()?;
            t.execute(
                "UPDATE pilot_service SET staged=? WHERE singleton=1",
                [serde_json::to_string(&artifact)?],
            )?;
            (artifact, wrote_new)
        };
        t.commit()?;

        // A production manifest may be prepared, but this service never calls
        // approve, claim, or a production publisher.
        let release = Release {
            product: PRODUCT.into(),
            cutoff: artifact.cutoff,
            revisions: vec![artifact.revision.clone()],
            artifact_revision: artifact.revision.clone(),
            artifact_sha256: artifact.sha256.clone(),
            smoke_passed: true,
            rollback_ref: artifact.rollback.clone(),
        };
        let gate = self.policy.release_gate(&release, None);
        ensure!(
            gate.status == Status::NeedsApproval,
            "pilot must stop before production"
        );
        let candidate = if let Some(production) = production {
            ensure!(
                production == gate.candidate_id,
                "staging and production manifest differ"
            );
            release_ledger::inspect(&c, &production)?
        } else {
            // The manifest uses the original boundary, including after restart.
            let candidate = release_ledger::stage(&mut c, &self.policy, artifact.cutoff, &release)?;
            c.execute(
                "UPDATE pilot_service SET production_id=? WHERE singleton=1",
                [&gate.candidate_id],
            )?;
            candidate
        };
        let state = candidate["state"].as_str();
        ensure!(
            state == Some("pending"),
            "pilot production state is not pending"
        );
        Ok(
            json!({"state":"staged","order":id,"revision":artifact.revision,
            "sha256":artifact.sha256,"cutoff":artifact.cutoff,"new_staging_file":wrote_new,
            "production":{"state":"awaiting-human","candidate":gate.candidate_id}}),
        )
    }

    fn artifact_path(&self, revision: &str) -> PathBuf {
        // Only called with an exact commit from the trusted sample or checked
        // below for rows loaded from disk.
        self.stage_dir.join(format!("{revision}.json"))
    }

    fn check(&self, artifact: &Artifact) -> Result<()> {
        ensure!(
            artifact.revision.len() == 40
                && artifact.revision.bytes().all(|b| b.is_ascii_hexdigit()),
            "invalid staging revision"
        );
        let served = read_artifact(&self.artifact_path(&artifact.revision))?
            .context("staged artifact is missing")?;
        ensure!(
            *artifact == served && sha(served.rule.as_bytes()) == served.sha256,
            "staged artifact differs from the verified bytes"
        );
        // Exercise the actual published bytes, not a flag from the proposer.
        let rule: Rule = serde_json::from_value(json!(served.rule.trim()))?;
        for (total, removed, expected) in [(27, 10, 17), (11, 0, 11), (5, 7, 0)] {
            ensure!(
                rule.apply(total, removed) == expected,
                "staging smoke test failed"
            );
        }
        Ok(())
    }
}

fn read_artifact(path: &Path) -> Result<Option<Artifact>> {
    match File::open(path) {
        Ok(file) => Ok(Some(read_json(file, 4096)?)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.into()),
    }
}

pub fn serve(
    path: &Path,
    stage: &Path,
    reproducer: &Path,
    proposer: (&Path, Option<&Path>),
    window: u64,
    poll: u64,
    once: bool,
) -> Result<Option<Value>> {
    ensure!((1..=3600).contains(&poll), "invalid pilot poll interval");
    let reproducer = reproducer.canonicalize().context("locate reproducer")?;
    let proposer_path = proposer.0.canonicalize().context("locate proposer")?;
    let model_config = proposer
        .1
        .map(Path::canonicalize)
        .transpose()
        .context("locate model configuration")?;
    let proposer = (proposer_path.as_path(), model_config.as_deref());
    let service = Service::new(path, stage, window)?;
    let mut lock_path = service.db_path.as_os_str().to_os_string();
    lock_path.push(".pilot-service.lock.sqlite3");
    let lease = Connection::open(lock_path)?;
    lease.busy_timeout(Duration::ZERO)?;
    let mut lease = lease;
    let _guard = lease
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .context("another process already owns this pilot service")?;
    let mut previous: Option<String> = None;
    loop {
        let status = service.tick(&reproducer, proposer)?;
        if once {
            return Ok(Some(status));
        }
        let state = status["state"]
            .as_str()
            .context("pilot service state missing")?;
        if previous.as_deref() != Some(state) {
            println!("{status}");
            std::io::stdout().flush()?;
            previous = Some(state.to_owned());
        }
        std::thread::sleep(Duration::from_secs(poll));
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn closed_window_and_filesystem_receipt_survive_restart() -> Result<()> {
        let root = tempfile::tempdir()?;
        let db_path = root.path().join("pilot.db");
        let staging = root.path().join("staging");
        let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("workers/basket_solver.py");
        let s = Service::new(&db_path, &staging, 10)?;
        assert_eq!(
            s.tick(&script, (&script, None))?["state"],
            "waiting-for-report"
        );
        super::super::put(
            &db(&db_path)?,
            &super::super::Event {
                event_id: "pilot-basket-01".into(),
                source: "human".into(),
                area: "pilot-basket".into(),
                code: "stale-count".into(),
            },
        )?;
        let result = pilot::run(&db_path, &script)?;
        let order = result["order"]["id"].as_str().unwrap();
        s.remember_merge(order, 25)?;
        assert_eq!(s.stage(order, 29)?["state"], "waiting-for-window");
        assert_eq!(staging.read_dir()?.count(), 0);

        // Persist the exact external bytes, simulating termination before the
        // service could record SQLite's staging receipt.
        let (rollback, revision, rule) = pilot::verified_artifact(&db(&db_path)?, order)?;
        let artifact = Artifact {
            order: order.into(),
            cutoff: 30,
            revision,
            rollback,
            sha256: sha(rule.as_bytes()),
            rule,
        };
        let staged_path = s.artifact_path(&artifact.revision);
        fs::write(&staged_path, serde_json::to_vec(&artifact)?)?;
        drop(s);

        let s = Service::new(&db_path, &staging, 10)?;
        let staged = s.stage(order, 52)?;
        assert_eq!(staged["cutoff"], 30);
        assert_eq!(staged["new_staging_file"], false);
        assert_eq!(staged["production"]["state"], "awaiting-human");
        assert_eq!(s.stage(order, 65)?, staged);
        assert_eq!(staging.read_dir()?.count(), 1);
        assert!(Service::new(&db_path, &staging, 20).is_err());

        fs::write(staged_path, "{}")?;
        assert!(s.stage(order, 75).is_err());
        Ok(())
    }

    #[test]
    fn exhausted_pilot_stays_terminal_without_restarting_workers() -> Result<()> {
        let root = tempfile::tempdir()?;
        let db_path = root.path().join("pilot.db");
        let staging = root.path().join("staging");
        let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("workers/basket_solver.py");
        let failed = [Path::new("/usr/bin/false"), Path::new("/bin/false")]
            .into_iter()
            .find(|path| path.is_file())
            .expect("the test requires an executable false command");
        let s = Service::new(&db_path, &staging, 10)?;
        pilot::report(&db_path)?;
        assert!(s.tick(&script, (failed, None)).is_err());
        let mut c = db(&db_path)?;
        super::super::put(
            &c,
            &super::super::Event {
                event_id: "later-evidence".into(),
                source: "human".into(),
                area: "pilot-basket".into(),
                code: "stale-count".into(),
            },
        )?;
        super::super::sync(&mut c)?;
        for _ in 0..2 {
            assert!(s.tick(&script, (failed, None)).is_err());
        }
        let terminal = s.tick(&script, (failed, None))?;
        assert_eq!(terminal["state"], "no-verified-change");
        let s = Service::new(&db_path, &staging, 10)?;
        assert_eq!(s.tick(failed, (failed, None))?, terminal);
        assert_eq!(staging.read_dir()?.count(), 0);
        Ok(())
    }
}
