//! Untrusted input boundaries and idempotent event storage.
use super::token;
use anyhow::{Context, Result, bail, ensure};
use rusqlite::{Connection, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::io::{BufRead, Read};

#[derive(Debug, Clone, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Event {
    pub event_id: String,
    pub source: String,
    pub area: String,
    pub code: String,
}

impl Event {
    fn validate(&self) -> Result<()> {
        ensure!(
            [&self.event_id, &self.source, &self.area, &self.code]
                .into_iter()
                .all(|s| token(s))
                && matches!(
                    self.source.as_str(),
                    "runtime" | "human" | "interaction" | "review" | "tester" | "agent-tester"
                )
                && (self.source != "interaction"
                    || matches!(self.code.as_str(), "repeated-press" | "blocked-action")),
            "invalid event schema"
        );
        Ok(())
    }
}

pub fn put(c: &Connection, e: &Event) -> Result<bool> {
    e.validate()?;
    let n = c.execute(
        "INSERT OR IGNORE INTO events VALUES (?,?,?,?)",
        params![e.event_id, e.source, e.area, e.code],
    )?;
    if n == 0 {
        let old = c.query_row(
            "SELECT source,area,code FROM events WHERE event_id=?",
            [&e.event_id],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            },
        )?;
        ensure!(
            (&old.0, &old.1, &old.2) == (&e.source, &e.area, &e.code),
            "event ID reused with different data"
        );
    }
    Ok(n != 0)
}

pub fn bounded_line<R: BufRead>(input: &mut R, max: u64) -> Result<Vec<u8>> {
    let mut line = Vec::new();
    input.take(max + 2).read_until(b'\n', &mut line)?;
    ensure!(
        line.len() <= max as usize + usize::from(line.ends_with(b"\n")),
        "line exceeds size limit"
    );
    Ok(line)
}

pub fn collect(c: &mut Connection, mut input: impl BufRead) -> Result<Value> {
    let mut added = 0;
    let mut duplicates = 0;
    for i in 1.. {
        let raw = bounded_line(&mut input, 1024).with_context(|| format!("line {i}"))?;
        if raw.is_empty() {
            break;
        }
        if raw.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        let e: Event = serde_json::from_slice(&raw)
            .map_err(|_| anyhow::anyhow!("line {i}: invalid event schema"))?;
        let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if put(&t, &e).with_context(|| format!("line {i}"))? {
            added += 1;
        } else {
            duplicates += 1;
        }
        t.commit()?;
    }
    Ok(json!({"added":added,"duplicates":duplicates}))
}

pub fn read_json<T: serde::de::DeserializeOwned>(
    mut r: impl std::io::Read,
    limit: u64,
) -> Result<T> {
    let mut bytes = Vec::new();
    std::io::Read::by_ref(&mut r)
        .take(limit + 1)
        .read_to_end(&mut bytes)?;
    ensure!((bytes.len() as u64) <= limit, "input exceeds size limit");
    match serde_json::from_slice(&bytes) {
        Ok(data) => Ok(data),
        Err(_) => bail!("invalid JSON input"),
    }
}
