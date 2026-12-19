//! Public Factory API. Keep the CLI, adapters and daemon independent of module layout.
pub mod cycle;
mod decision;
mod decision_remote;
pub mod delivery;
mod events;
pub mod governance;
mod inbox;
mod model_worker;
pub mod personas;
pub mod pilot;
pub mod pilot_ops;
mod pilot_worker;
pub mod release_ledger;
mod rsi;
mod sample_git;
pub mod swarm_demo;
mod triage;
pub mod work_orders;

pub use decision::{
    Baseline, Decision, DecisionModel, Difficulty, Level, MergeCheck, ReleaseCheck,
};
pub use decision_remote::{AdvisoryTriage, JsonDecisionPort, RemoteTriage};
pub use events::{Event, bounded_line, collect, put, read_json};
pub use inbox::{issues, sync, sync_with_model};
pub use rsi::{dream, evaluate, transition};
pub use triage::{report, report_with_model};

use anyhow::{Result, bail, ensure};
use rusqlite::{Connection, TransactionBehavior};
use sha2::{Digest, Sha256};
use std::{path::Path, time::Duration};

pub const DATABASE_VERSION: i64 = 1;
pub const BASE: &str = "exact-v1";
pub const NEXT: &str = "timeout-alias-v2";
pub const EVAL: &[u8] = include_bytes!("../fixtures/eval.json");
pub const EXAMPLE: &[u8] = include_bytes!("../fixtures/example.jsonl");

pub fn db(path: &Path) -> Result<Connection> {
    let mut c = Connection::open(path)?;
    c.busy_timeout(Duration::from_secs(5))?;
    if !expected_database(&c)? {
        let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if !expected_database(&t)? {
            let has_tables: bool = t.query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%')",
                [],
                |r| r.get(0),
            )?;
            ensure!(
                !has_tables,
                "existing database is not the Rust Factory schema; use a new --db"
            );
            t.execute_batch(include_str!("schema.sql"))?;
            t.pragma_update(None, "user_version", DATABASE_VERSION)?;
        }
        t.commit()?;
    }
    inbox::ensure_cursor_classifier(&c)?;
    Ok(c)
}

pub fn expected_database(c: &Connection) -> Result<bool> {
    let version: i64 = c.pragma_query_value(None, "user_version", |r| r.get(0))?;
    ensure!(
        matches!(version, 0 | DATABASE_VERSION),
        "unsupported database schema version"
    );
    Ok(version == DATABASE_VERSION)
}

pub fn token(s: &str) -> bool {
    (1..=64).contains(&s.len())
        && (s.as_bytes()[0].is_ascii_lowercase() || s.as_bytes()[0].is_ascii_digit())
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-' || b == b'_')
}

pub fn clock() -> String {
    chrono::Utc::now().to_rfc3339()
}

pub fn sha(input: &[u8]) -> String {
    format!("{:x}", Sha256::digest(input))
}

/// A single source of matching semantics for triage, evaluation and shadow probes.
#[derive(Clone, Copy, Eq, PartialEq)]
enum Policy {
    Exact,
    TimeoutAlias,
}

impl Policy {
    fn load(c: &Connection) -> Result<Self> {
        let name: String =
            c.query_row("SELECT policy FROM config WHERE slot=1", [], |r| r.get(0))?;
        match name.as_str() {
            BASE => Ok(Self::Exact),
            NEXT => Ok(Self::TimeoutAlias),
            _ => bail!("unknown policy"),
        }
    }

    fn id(self) -> &'static str {
        match self {
            Self::Exact => BASE,
            Self::TimeoutAlias => NEXT,
        }
    }

    fn normalize(self, code: &str) -> &str {
        match (self, code) {
            (Self::TimeoutAlias, "request-timeout") => "network-timeout",
            _ => code,
        }
    }

    fn same(self, left: (&str, &str), right: (&str, &str)) -> bool {
        left.0 == right.0 && self.normalize(left.1) == self.normalize(right.1)
    }
}

pub fn policy(c: &Connection) -> Result<String> {
    Ok(Policy::load(c)?.id().into())
}

/// Runs the fixed replay on a fresh database, never against operational data.
pub fn demo() -> Result<serde_json::Value> {
    let mut c = db(std::path::Path::new(":memory:"))?;
    let collection = collect(&mut c, EXAMPLE)?;
    let before = report(&c)?;
    let evaluation = evaluate(&c)?;
    let promotion = transition(&mut c, true, true)?;
    let after = report(&c)?;
    let rollback = transition(&mut c, false, false)?;
    Ok(
        serde_json::json!({"collection":collection,"before":before,"evaluation":evaluation,"promotion":promotion,
        "after":after,"rollback":rollback,"restored":report(&c)?}),
    )
}

/// Runtime grants survive restarts outside the controller's writable ledger.
/// A matching row or a product approval in SQLite is never sufficient.
pub fn runtime_granted(control: &Path, digest: &str) -> Result<bool> {
    use std::{
        fs::File,
        io::{ErrorKind, Read},
    };
    ensure!(
        digest.len() == 64
            && digest
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)),
        "invalid runtime digest"
    );
    ensure!(
        control.symlink_metadata()?.is_dir(),
        "invalid control directory"
    );
    let dir = control.join("runtime-grants");
    let grant = dir.join(digest);
    for (path, directory) in [(&dir, true), (&grant, false)] {
        match path.symlink_metadata() {
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok(false),
            info => {
                let info = info?;
                ensure!(
                    if directory {
                        info.is_dir()
                    } else {
                        info.is_file() && info.len() <= 128
                    },
                    "invalid runtime grant"
                );
            }
        }
    }
    let mut value = String::new();
    File::open(grant)?.take(129).read_to_string(&mut value)?;
    Ok(value.len() <= 128 && value.trim() == digest)
}
