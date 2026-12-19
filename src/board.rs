use crate::core::{bounded_line, clock};
use anyhow::{Context, Result, bail, ensure};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde_json::{Map, Value, json};
use std::{
    fs::{File, Metadata},
    io::{BufReader, Read},
    path::Path,
    process::{Command, Stdio},
    time::{Duration, SystemTime},
};
use wait_timeout::ChildExt;

pub fn atom(s: &str) -> bool {
    (1..=96).contains(&s.len())
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}
pub fn run_id(path: &Path) -> Result<&str> {
    path.parent()
        .and_then(Path::file_name)
        .and_then(|s| s.to_str())
        .context("provide --run or a named parent directory")
}
fn publish(c: &Connection, run: &str, origin: &str, pos: usize, raw: &Value) -> Result<bool> {
    let event = raw["event"].as_str().context("invalid board event")?;
    if !matches!(
        event,
        "run_start"
            | "plan"
            | "preflight"
            | "lane_start"
            | "lane_retry"
            | "lane_handoff"
            | "lane_done"
            | "verify_start"
            | "verdict"
            | "fix_round"
            | "merged"
            | "run_end"
    ) {
        return Ok(false);
    }
    let ts = raw["ts"]
        .as_str()
        .filter(|s| s.len() <= 40)
        .context("invalid board timestamp")?;
    let at = chrono::DateTime::parse_from_rfc3339(ts)
        .context("invalid board timestamp")?
        .with_timezone(&chrono::Utc)
        .to_rfc3339();
    let mut data = Map::new();
    for k in [
        "lane", "harness", "model", "from", "to", "source", "status", "seat", "verdict", "role",
    ] {
        if raw[k].as_str().is_some_and(atom) {
            data.insert(k.into(), raw[k].clone());
        }
    }
    for k in ["chars", "elapsed_s", "files", "round"] {
        if raw[k].as_f64().is_some_and(|v| (0.0..=1e12).contains(&v)) {
            data.insert(k.into(), raw[k].clone());
        }
    }
    for k in ["ok", "merged"] {
        if raw[k].is_boolean() {
            data.insert(k.into(), raw[k].clone());
        }
    }
    if let Some(lanes) = raw["lanes"].as_array() {
        data.insert(
            "lanes".into(),
            json!(
                lanes
                    .iter()
                    .take(30)
                    .filter(|x| x.as_str().is_some_and(atom))
                    .collect::<Vec<_>>()
            ),
        );
    }
    let detail = Value::Object(data).to_string();
    let prior = c
        .query_row(
            "SELECT at,event,details FROM swarm_board WHERE run=? AND origin=? AND position=?",
            params![run, origin, pos],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                ))
            },
        )
        .optional()?;
    if let Some(old) = prior {
        ensure!(
            (old.0.as_str(), old.1.as_str(), old.2.as_str())
                == (at.as_str(), event, detail.as_str()),
            "board source changed at a previously imported position"
        );
        return Ok(false);
    }
    c.execute(
        "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
        params![run, origin, pos, at, event, detail],
    )?;
    Ok(true)
}
pub fn import(c: &mut Connection, path: &Path, run: Option<&str>) -> Result<Value> {
    let run = match run {
        Some(s) => s,
        None => run_id(path)?,
    };
    ensure!(atom(run), "invalid run id");
    let mut feed = BufReader::new(File::open(path)?);
    let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let mut added = 0;
    for pos in 1..=20_001 {
        let raw = bounded_line(&mut feed, 65_535)?;
        if raw.is_empty() {
            break;
        }
        ensure!(pos <= 20_000, "board import exceeds size limit");
        if !raw.ends_with(b"\n") {
            break;
        }
        let event: Value = serde_json::from_slice(&raw)
            .map_err(|_| anyhow::anyhow!("invalid board event at line {pos}"))?;
        if publish(&t, run, "harness", pos, &event).with_context(|| format!("board line {pos}"))? {
            added += 1;
        }
    }
    t.commit()?;
    Ok(json!({"run":run,"imported":added}))
}
pub fn read(
    c: &Connection,
    run: Option<&str>,
    after: u64,
    limit: usize,
    recent: bool,
) -> Result<Vec<Value>> {
    ensure!(
        run.is_none_or(atom) && (1..=1000).contains(&limit),
        "invalid board query"
    );
    let order = if recent { "DESC" } else { "ASC" };
    let mut q=c.prepare(&format!("SELECT seq,run,origin,at,event,details FROM swarm_board WHERE seq > ? AND (? IS NULL OR run=?) ORDER BY seq {order} LIMIT ?"))?;
    let mut rows = q.query(params![after, run, run, limit])?;
    let mut out = Vec::new();
    while let Some(r) = rows.next()? {
        let raw: String = r.get(5)?;
        let details: Map<String, Value> = serde_json::from_str(&raw)?;
        let mut item = json!({"seq":r.get::<_,u64>(0)?,"run":r.get::<_,String>(1)?,"origin":r.get::<_,String>(2)?,
            "at":r.get::<_,String>(3)?,"event":r.get::<_,String>(4)?});
        item.as_object_mut().unwrap().extend(details);
        out.push(item);
    }
    Ok(out)
}

#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct ProcessingReport {
    pub run: String,
    pub started_at: String,
    pub event_total: usize,
    pub event_counts: Vec<(String, usize)>,
    pub last_event: String,
    pub last_at: String,
}

pub(crate) fn last_imported_run_report(c: &Connection) -> Result<Option<ProcessingReport>> {
    let Some((run, last_event, last_at)) = c
        .query_row(
            "SELECT run,event,at FROM swarm_board ORDER BY seq DESC LIMIT 1",
            [],
            |r| Ok((r.get::<_, String>(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?
    else {
        return Ok(None);
    };
    let (started_at, event_total) = c.query_row(
        "SELECT COALESCE(
            (SELECT at FROM swarm_board WHERE run=?1 AND event='run_start' ORDER BY seq LIMIT 1),
            (SELECT at FROM swarm_board WHERE run=?1 ORDER BY seq LIMIT 1)
         ), COUNT(*) FROM swarm_board WHERE run=?1",
        [&run],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?;
    let mut q = c.prepare(
        "SELECT event, COUNT(*) FROM swarm_board WHERE run=?1
         GROUP BY event ORDER BY MIN(seq) LIMIT 12",
    )?;
    let event_counts = q
        .query_map([&run], |r| Ok((r.get(0)?, r.get(1)?)))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(Some(ProcessingReport {
        run,
        started_at,
        event_total,
        event_counts,
        last_event,
        last_at,
    }))
}

pub fn plan(c: &mut Connection, harness: &Path, workspace: &Path, task: &str) -> Result<Value> {
    ensure!(
        harness.is_file() && harness.file_name().is_some_and(|n| n == "swarm-run.mjs"),
        "pass a trusted local swarm-run.mjs"
    );
    ensure!(
        workspace.is_dir() && !task.trim().is_empty() && task.chars().count() <= 2000,
        "invalid workspace or task"
    );
    let run = format!("plan-{}", uuid::Uuid::new_v4().simple());
    let mut pos = 0;
    let mut record = |mut data: Value| -> Result<()> {
        pos += 1;
        data["ts"] = json!(clock());
        let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
        publish(&t, &run, "factory", pos, &data)?;
        t.commit()?;
        Ok(())
    };
    record(json!({"event":"run_start"}))?;
    let result = (|| -> Result<Value> {
        let tmp = tempfile::tempdir()?;
        let mut cmd = Command::new("node");
        cmd.arg(harness.canonicalize()?)
            .arg("--dir")
            .arg(workspace.canonicalize()?)
            .args([
                "--task",
                task,
                "--permissions",
                "readonly",
                "--dry-run",
                "--json",
            ])
            .env_clear()
            .env("SWARM_RUNS_DIR", tmp.path())
            .current_dir(tmp.path())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .stdin(Stdio::null());
        for key in ["HOME", "PATH", "SYSTEMROOT"] {
            if let Some(v) = std::env::var_os(key) {
                cmd.env(key, v);
            }
        }
        let mut child = cmd.spawn()?;
        let pipe = child.stdout.take().context("no stdout")?;
        let reader = std::thread::spawn(move || {
            let mut bytes = Vec::new();
            pipe.take(1_048_577).read_to_end(&mut bytes)?;
            Ok::<_, std::io::Error>(bytes)
        });
        let Some(status) = child.wait_timeout(Duration::from_secs(30))? else {
            let _ = child.kill();
            let _ = child.wait();
            bail!("dry run timed out");
        };
        ensure!(status.success(), "planning failed");
        let deadline = std::time::Instant::now() + Duration::from_secs(1);
        while !reader.is_finished() && std::time::Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(10));
        }
        ensure!(reader.is_finished(), "planning output did not close");
        let bytes = reader
            .join()
            .map_err(|_| anyhow::anyhow!("planning output unavailable"))??;
        ensure!(bytes.len() <= 1_048_576, "planning output too large");
        let data: Value = serde_json::from_slice(&bytes)?;
        ensure!(
            data["dry_run"] == true && data["permissions"] == "readonly",
            "not a confirmed read-only dry run"
        );
        Ok(data)
    })();
    let validated = result.and_then(|data| {
        let seats = data["preflight"]
            .as_array()
            .context("invalid preflight result")?;
        ensure!(
            (1..=16).contains(&seats.len())
                && seats
                    .iter()
                    .all(|x| x["role"].as_str().is_some_and(atom) && x["ok"].is_boolean()),
            "invalid preflight result"
        );
        Ok(seats.clone())
    });
    match validated {
        Ok(seats) => {
            record(json!({"event":"plan","source":"harness-dry-run"}))?;
            for s in &seats {
                record(
                    json!({"event":"preflight","role":s["role"],"harness":s["harness"],"model":s["model"],"ok":s["ok"]}),
                )?;
            }
            let ready = seats.iter().all(|s| s["ok"] == true);
            record(json!({"event":"run_end","status":if ready{"planned"}else{"missing-seats"}}))?;
            Ok(json!({"run":run,"dry_run":true,"seats_ready":ready}))
        }
        Err(_) => {
            record(json!({"event":"run_end","status":"failed"}))?;
            bail!("swarm-harness dry run failed (board run: {run})");
        }
    }
}
pub fn stamp(meta: &Metadata) -> (u64, Option<SystemTime>, u64) {
    #[cfg(unix)]
    let identity = {
        use std::os::unix::fs::MetadataExt;
        meta.ino()
    };
    #[cfg(not(unix))]
    let identity = 0;
    (meta.len(), meta.modified().ok(), identity)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core;

    #[test]
    fn last_imported_run_report_tolerates_empty_and_non_json_details() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let c = core::db(&dir.path().join("factory.sqlite"))?;
        c.execute(
            "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
            params![
                "run-raw",
                "harness",
                1,
                "2026-12-10T09:00:00Z",
                "run_start",
                ""
            ],
        )?;
        c.execute(
            "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
            params![
                "run-raw",
                "harness",
                2,
                "2026-12-10T09:00:05Z",
                "lane_done",
                "not-json"
            ],
        )?;
        let report = last_imported_run_report(&c)?.expect("report for run with non-json details");
        assert_eq!(report.run, "run-raw");
        assert_eq!(report.started_at, "2026-12-10T09:00:00Z");
        assert_eq!(report.event_total, 2);
        assert_eq!(report.last_event, "lane_done");
        assert_eq!(report.last_at, "2026-12-10T09:00:05Z");
        assert_eq!(
            report.event_counts,
            vec![("run_start".into(), 1), ("lane_done".into(), 1)]
        );
        Ok(())
    }

    #[test]
    fn last_imported_run_report_falls_back_started_at_and_keeps_event_order() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let c = core::db(&dir.path().join("factory.sqlite"))?;
        for (pos, at, event) in [
            (1, "2026-12-11T10:00:00Z", "verdict"),
            (2, "2026-12-11T10:00:02Z", "lane_done"),
            (3, "2026-12-11T10:00:04Z", "verdict"),
            (4, "2026-12-11T10:00:06Z", "plan"),
        ] {
            c.execute(
                "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
                params!["run-no-start", "harness", pos, at, event, "{}"],
            )?;
        }
        let report = last_imported_run_report(&c)?.expect("report without run_start");
        assert_eq!(report.run, "run-no-start");
        assert_eq!(report.started_at, "2026-12-11T10:00:00Z");
        assert_eq!(report.event_total, 4);
        assert_eq!(report.last_event, "plan");
        assert_eq!(report.last_at, "2026-12-11T10:00:06Z");
        assert_eq!(
            report.event_counts,
            vec![
                ("verdict".into(), 2),
                ("lane_done".into(), 1),
                ("plan".into(), 1),
            ]
        );
        Ok(())
    }

    #[test]
    fn last_imported_run_report_prefers_first_run_start_over_earlier_events() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let c = core::db(&dir.path().join("factory.sqlite"))?;
        for (pos, at, event) in [
            (1, "2026-12-11T09:59:00Z", "plan"),
            (2, "2026-12-11T10:00:00Z", "run_start"),
            (3, "2026-12-11T10:01:00Z", "run_start"),
            (4, "2026-12-11T10:02:00Z", "run_end"),
        ] {
            c.execute(
                "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
                params!["run-with-starts", "harness", pos, at, event, "{}"],
            )?;
        }
        let report = last_imported_run_report(&c)?.expect("report with multiple run_start events");
        assert_eq!(report.run, "run-with-starts");
        assert_eq!(report.started_at, "2026-12-11T10:00:00Z");
        assert_eq!(report.event_total, 4);
        assert_eq!(report.last_event, "run_end");
        assert_eq!(report.last_at, "2026-12-11T10:02:00Z");
        Ok(())
    }

    #[test]
    fn last_imported_run_report_caps_event_counts_at_twelve_while_keeping_total() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let c = core::db(&dir.path().join("factory.sqlite"))?;
        for idx in 1..=14usize {
            let event = format!("ev_{idx:02}");
            let at = format!("2026-12-11T11:00:{idx:02}Z");
            c.execute(
                "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
                params!["run-many-events", "harness", idx, at, event, "{}"],
            )?;
        }
        let report = last_imported_run_report(&c)?.expect("report with 14 distinct events");
        assert_eq!(report.run, "run-many-events");
        assert_eq!(report.event_total, 14);
        assert_eq!(report.last_event, "ev_14");
        assert_eq!(report.last_at, "2026-12-11T11:00:14Z");
        assert_eq!(report.event_counts.len(), 12);
        assert_eq!(report.event_counts[0], ("ev_01".into(), 1));
        assert_eq!(report.event_counts[11], ("ev_12".into(), 1));
        Ok(())
    }

    #[test]
    fn last_imported_run_report_uses_last_row_of_latest_run_across_multiple_runs() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let c = core::db(&dir.path().join("factory.sqlite"))?;
        for (run, pos, at, event) in [
            ("run-alpha", 1, "2026-12-10T09:00:00Z", "run_start"),
            ("run-alpha", 2, "2026-12-10T09:01:00Z", "lane_done"),
            ("run-beta", 1, "2026-12-12T12:00:00Z", "run_start"),
            ("run-beta", 2, "2026-12-12T12:01:00Z", "verdict"),
            ("run-beta", 3, "2026-12-12T12:02:00Z", "run_end"),
        ] {
            c.execute(
                "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
                params![run, "harness", pos, at, event, "{}"],
            )?;
        }
        let report = last_imported_run_report(&c)?.expect("latest run report");
        assert_eq!(report.run, "run-beta");
        assert_eq!(report.event_total, 3);
        assert_eq!(report.last_event, "run_end");
        assert_eq!(report.last_at, "2026-12-12T12:02:00Z");

        c.execute(
            "INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
            params![
                "run-alpha",
                "harness",
                3,
                "2026-12-10T09:02:00Z",
                "merged",
                "{}"
            ],
        )?;
        let report = last_imported_run_report(&c)?.expect("updated latest run report");
        assert_eq!(report.run, "run-alpha");
        assert_eq!(report.event_total, 3);
        assert_eq!(report.last_event, "merged");
        assert_eq!(report.last_at, "2026-12-10T09:02:00Z");
        Ok(())
    }
}
