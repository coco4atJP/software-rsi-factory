//! Rebuild the local issue projection atomically from append-only events.
use super::{
    Baseline, DecisionModel, Policy, clock, sha,
    triage::{Kind, analyze},
};
use anyhow::{Result, ensure};
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde_json::{Value, json};
use std::collections::BTreeSet;

fn issue_id(kind: &str, area: &str, code: &str) -> String {
    // Existing IDs include Python's default JSON separators. Tokens are validated at intake.
    sha(format!(r#"["{kind}", "{area}", "{code}"]"#).as_bytes())
}

pub(super) fn ensure_cursor_classifier(c: &Connection) -> Result<()> {
    let (table_exists, has_classifier) = {
        let mut q = c.prepare("PRAGMA table_info(inbox_cursor)")?;
        let mut rows = q.query([])?;
        let mut table_exists = false;
        let mut has_classifier = false;
        while let Some(row) = rows.next()? {
            table_exists = true;
            if row.get::<_, String>(1)? == "classifier" {
                has_classifier = true;
            }
        }
        (table_exists, has_classifier)
    };
    if table_exists && !has_classifier {
        c.execute(
            "ALTER TABLE inbox_cursor ADD COLUMN classifier TEXT NOT NULL DEFAULT 'abstaining-baseline-v1'",
            [],
        )?;
    }
    Ok(())
}

pub fn sync(c: &mut Connection) -> Result<usize> {
    sync_with_model(c, &Baseline)
}

type Cursor = (i64, String, String);

fn cursor(c: &Connection) -> Result<Option<Cursor>> {
    Ok(c.query_row(
        "SELECT event_count,policy,classifier FROM inbox_cursor WHERE id=1",
        [],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )
    .optional()?)
}

struct PendingIssue {
    id: String,
    kind: &'static str,
    area: String,
    code: String,
    state: &'static str,
    evidence_ids: String,
}

pub fn sync_with_model(c: &mut Connection, model: &dyn DecisionModel) -> Result<usize> {
    ensure_cursor_classifier(c)?;
    // A partial projection can feed the cycle, but must not make the next
    // inbox sync skip a failed classification. Also supports existing DBs.
    c.execute_batch(
        "CREATE TABLE IF NOT EXISTS inbox_partial_cursor (
            id INTEGER PRIMARY KEY CHECK(id=1), event_count INTEGER NOT NULL,
            policy TEXT NOT NULL, classifier TEXT NOT NULL
        );",
    )?;
    // Classifying can call an external worker for seconds. Read a snapshot
    // without a write transaction, classify outside SQLite, then re-check the
    // snapshot in a short write transaction before persisting the results.
    for _ in 0..4 {
        let (policy, count, before, analysis) = {
            let t = c.transaction()?;
            let policy = Policy::load(&t)?;
            let count: i64 = t.query_row("SELECT COUNT(*) FROM events", [], |r| r.get(0))?;
            let before = cursor(&t)?;
            if before.as_ref().is_some_and(|(seen, id, classifier)| {
                *seen == count && id == policy.id() && classifier == model.classifier_id()
            }) {
                return Ok(0);
            }
            let analysis = analyze(&t, policy)?;
            (policy, count, before, analysis)
        };

        let mut pending = Vec::new();
        let mut active = BTreeSet::new();
        let mut complete = true;
        for (key, evidence) in analysis.groups {
            // Unlike the recurrence report, an explicit report warrants immediate triage.
            if !evidence.human && !evidence.recurring() && key.kind != Kind::AgentTester {
                continue;
            }
            let kind = match key.kind {
                Kind::Friction => "friction",
                Kind::Product => "product",
                Kind::AgentTester => "agent-tester",
            };
            let decision = key.decision(model, evidence.ids.len());
            let state = match decision {
                None => "investigate",
                Some(d) if model.classification_complete(&d) => d.queue(),
                Some(_) => {
                    // Fail closed even if an incomplete adapter supplied a
                    // superficially actionable classification.
                    complete = false;
                    "needs-triage"
                }
            };
            let id = issue_id(kind, &key.area, &key.code);
            active.insert(id.clone());
            pending.push(PendingIssue {
                id,
                kind,
                area: key.area,
                code: key.code,
                state,
                evidence_ids: serde_json::to_string(&evidence.ids)?,
            });
        }

        let t = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let current_policy = Policy::load(&t)?;
        let current_count: i64 = t.query_row("SELECT COUNT(*) FROM events", [], |r| r.get(0))?;
        if current_policy.id() != policy.id() || current_count != count || cursor(&t)? != before {
            // Another writer changed the inputs while the model ran. Drop this
            // transaction and classify from a fresh snapshot.
            t.rollback()?;
            continue;
        }

        let mut changed = 0;
        for issue in pending {
            changed += t.execute(
                "INSERT INTO factory_issues(id,kind,area,code,state,evidence_ids,updated_at)
                 VALUES (?,?,?,?,?,?,?)
                 ON CONFLICT(id) DO UPDATE SET state=excluded.state,
                     evidence_ids=excluded.evidence_ids,updated_at=excluded.updated_at
                 WHERE factory_issues.state!=excluded.state
                    OR factory_issues.evidence_ids!=excluded.evidence_ids",
                params![
                    issue.id,
                    issue.kind,
                    issue.area,
                    issue.code,
                    issue.state,
                    issue.evidence_ids,
                    clock()
                ],
            )?;
        }
        let current = {
            let mut q = t.prepare("SELECT id FROM factory_issues WHERE state!='inactive'")?;
            q.query_map([], |r| r.get::<_, String>(0))?
                .collect::<rusqlite::Result<Vec<_>>>()?
        };
        for id in current {
            if !active.contains(&id) {
                changed += t.execute(
                    "UPDATE factory_issues SET state='inactive',updated_at=? WHERE id=?",
                    params![clock(), id],
                )?;
            }
        }
        if complete {
            t.execute("DELETE FROM inbox_partial_cursor", [])?;
            t.execute(
                "INSERT OR REPLACE INTO inbox_cursor (id,event_count,policy,classifier) VALUES (1,?,?,?)",
                params![count, policy.id(), model.classifier_id()],
            )?;
        } else {
            // Never retain a complete cursor for a projection we replaced,
            // even when the only change was switching classifiers.
            t.execute("DELETE FROM inbox_cursor", [])?;
            t.execute(
                "INSERT OR REPLACE INTO inbox_partial_cursor VALUES (1,?,?,?)",
                params![count, policy.id(), model.classifier_id()],
            )?;
        }
        t.commit()?;
        return Ok(changed);
    }
    // Under constant concurrent changes, leave the state for the next poll; the
    // caller can retry against a fresh snapshot without blocking writers.
    Ok(0)
}

pub fn issues(c: &Connection, after: &str, limit: usize) -> Result<Vec<Value>> {
    ensure!((1..=200).contains(&limit), "invalid issue page size");
    let mut q = c.prepare(
        "SELECT id,kind,area,code,state,evidence_ids FROM factory_issues \
        WHERE state!='inactive' AND id > ? ORDER BY id LIMIT ?",
    )?;
    let mut rows = q.query(params![after, limit])?;
    let mut items = Vec::new();
    while let Some(r) = rows.next()? {
        let raw: String = r.get(5)?;
        let evidence: Vec<String> = serde_json::from_str(&raw)?;
        items.push(json!({"id":r.get::<_,String>(0)?,"kind":r.get::<_,String>(1)?,"area":r.get::<_,String>(2)?,
            "code":r.get::<_,String>(3)?,"state":r.get::<_,String>(4)?,"evidence":evidence.len(),"evidence_ids":evidence}));
    }
    Ok(items)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::core;
    use std::path::Path;
    use std::{
        sync::{
            Mutex,
            atomic::{AtomicBool, Ordering},
            mpsc,
        },
        time::Duration,
    };

    #[test]
    fn single_human_report_reaches_inbox_but_is_not_a_recurrence() -> Result<()> {
        let mut db = core::db(Path::new(":memory:"))?;
        let event =
            br#"{"event_id":"one","source":"human","area":"checkout","code":"request-timeout"}"#;
        core::collect(&mut db, &event[..])?;
        assert_eq!(core::report(&db)?["product_candidates"], json!([]));
        assert_eq!(sync(&mut db)?, 1);
        let page = issues(&db, "", 1)?;
        assert_eq!(
            page[0]["id"],
            "d102ac530430f65cb1676b1042f541a61f3528389b3d5bf4e974843e8eca8048"
        );
        assert_eq!(page[0]["state"], "needs-triage");
        Ok(())
    }

    #[test]
    fn policy_changes_refresh_issues_without_new_events_and_restore_original_ids() -> Result<()> {
        let mut db = core::db(Path::new(":memory:"))?;
        core::collect(&mut db, core::EXAMPLE)?;
        assert_eq!(sync(&mut db)?, 2);
        let original = issues(&db, "", 100)?;
        core::transition(&mut db, true, true)?;
        assert_eq!(sync(&mut db)?, 2);
        let merged = issues(&db, "", 100)?;
        assert_eq!(merged.len(), 2);
        let timeout = merged.iter().find(|x| x["kind"] == "product").unwrap();
        assert_eq!(timeout["code"], "network-timeout");
        assert_eq!(
            timeout["evidence_ids"],
            json!(["demo-01", "demo-02", "demo-03"])
        );
        assert_eq!(sync(&mut db)?, 0);
        core::transition(&mut db, false, false)?;
        assert_eq!(sync(&mut db)?, 2);
        assert_eq!(issues(&db, "", 100)?, original);
        Ok(())
    }

    #[test]
    fn existing_cursor_without_classifier_is_migrated() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("old.sqlite3");
        {
            let db = core::db(&path)?;
            db.execute_batch(
                "DROP TABLE inbox_cursor;
                 CREATE TABLE inbox_cursor (id INTEGER PRIMARY KEY CHECK(id=1),event_count INTEGER NOT NULL,policy TEXT NOT NULL);
                 INSERT INTO inbox_cursor VALUES (1,0,'exact-v1');",
            )?;
        }
        let db = core::db(&path)?;
        let has_classifier: i64 = db.query_row(
            "SELECT COUNT(*) FROM pragma_table_info('inbox_cursor') WHERE name='classifier'",
            [],
            |r| r.get(0),
        )?;
        assert_eq!(has_classifier, 1);
        let classifier: String =
            db.query_row("SELECT classifier FROM inbox_cursor WHERE id=1", [], |r| {
                r.get(0)
            })?;
        assert_eq!(classifier, "abstaining-baseline-v1");
        Ok(())
    }

    #[cfg(unix)]
    struct FakeModel {
        _dir: tempfile::TempDir,
        config: std::path::PathBuf,
        worker: std::path::PathBuf,
        signals: std::path::PathBuf,
        calls: std::path::PathBuf,
    }

    #[cfg(unix)]
    impl FakeModel {
        fn new(reply: &str) -> Result<Self> {
            use std::os::unix::fs::PermissionsExt;
            let dir = tempfile::tempdir()?;
            let calls = dir.path().join("calls.log");
            let worker = dir.path().join("worker.py");
            let reply = serde_json::to_string(reply)?;
            let calls_path = serde_json::to_string(&calls.to_string_lossy())?;
            let script = format!(
                "#!/usr/bin/python3\nimport sys\nsys.stdin.read()\nwith open({calls_path}, 'a', encoding='utf-8') as f:\n    f.write('call\\n')\nprint({reply})\n"
            );
            std::fs::write(&worker, script)?;
            std::fs::set_permissions(&worker, std::fs::Permissions::from_mode(0o700))?;
            let config = dir.path().join("model.json");
            std::fs::write(
                &config,
                r#"{"url":"http://127.0.0.1:1/systemone","model":"fake"}"#,
            )?;
            let signals = dir.path().join("signals.toml");
            std::fs::write(
                &signals,
                r#"[[signal]]
area = "checkout"
code = "request-timeout"
symptom = "request-timeout"
detail = "Checkout request times out before payment confirmation."
"#,
            )?;
            Ok(Self {
                _dir: dir,
                config,
                worker,
                signals,
                calls,
            })
        }

        fn flaky(reply: &str) -> Result<Self> {
            let fake = Self::new(reply)?;
            let calls = serde_json::to_string(&fake.calls.to_string_lossy())?;
            let marker =
                serde_json::to_string(&fake._dir.path().join("fail-once").to_string_lossy())?;
            let reply = serde_json::to_string(reply)?;
            let script = format!(
                "#!/usr/bin/python3\nimport pathlib, sys\nsys.stdin.read()\nwith pathlib.Path({calls}).open('a', encoding='utf-8') as f:\n    f.write('call\\n')\nmarker = pathlib.Path({marker})\nif not marker.exists():\n    marker.write_text('failed')\n    sys.exit(21)\nprint({reply})\n"
            );
            std::fs::write(&fake.worker, script)?;
            Ok(fake)
        }

        fn remote(&self) -> Result<core::RemoteTriage> {
            core::RemoteTriage::new(&self.worker, &self.config, &self.signals)
        }

        fn calls(&self) -> usize {
            std::fs::read_to_string(&self.calls)
                .map(|s| s.lines().count())
                .unwrap_or(0)
        }
    }

    #[cfg(unix)]
    const HUMAN_CHECKOUT: &str =
        r#"{"event_id":"one","source":"human","area":"checkout","code":"request-timeout"}"#;

    #[cfg(unix)]
    #[test]
    fn remote_triage_moves_issue_queue_to_prioritized_backlog() -> Result<()> {
        let fake = FakeModel::new(
            r#"{"source":"model","difficulty":"small","threat":"low","importance":"high"}"#,
        )?;
        let model = fake.remote()?;
        let mut db = core::db(Path::new(":memory:"))?;
        core::collect(&mut db, HUMAN_CHECKOUT.as_bytes())?;
        assert_eq!(sync_with_model(&mut db, &model)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "prioritized-backlog");
        assert_eq!(fake.calls(), 1);
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn classifier_switch_resyncs_without_new_events() -> Result<()> {
        let fake = FakeModel::new(
            r#"{"source":"model","difficulty":"small","threat":"low","importance":"high"}"#,
        )?;
        let model = fake.remote()?;
        let mut db = core::db(Path::new(":memory:"))?;
        core::collect(&mut db, HUMAN_CHECKOUT.as_bytes())?;
        assert_eq!(sync(&mut db)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "needs-triage");
        assert_eq!(sync_with_model(&mut db, &model)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "prioritized-backlog");
        assert_eq!(sync_with_model(&mut db, &model)?, 0);
        let classifier: String =
            db.query_row("SELECT classifier FROM inbox_cursor WHERE id=1", [], |r| {
                r.get(0)
            })?;
        assert_eq!(classifier, model.classifier_id());
        assert!(classifier.starts_with("issue-triage-systemone-v1:"));
        assert_eq!(fake.calls(), 1);
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn unknown_model_reply_keeps_issue_in_triage() -> Result<()> {
        let fake = FakeModel::new(
            r#"{"source":"model","difficulty":"unknown","threat":"unknown","importance":"unknown"}"#,
        )?;
        let model = fake.remote()?;
        let mut db = core::db(Path::new(":memory:"))?;
        core::collect(&mut db, HUMAN_CHECKOUT.as_bytes())?;
        assert_eq!(sync_with_model(&mut db, &model)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "needs-triage");
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn successful_remote_decisions_are_cached_within_a_recurrence_bucket() -> Result<()> {
        let fake = FakeModel::new(
            r#"{"source":"model","difficulty":"small","threat":"low","importance":"high"}"#,
        )?;
        let model = fake.remote()?;
        let mut db = core::db(Path::new(":memory:"))?;
        let two = concat!(
            r#"{"event_id":"a","source":"human","area":"checkout","code":"request-timeout"}"#,
            "\n",
            r#"{"event_id":"b","source":"human","area":"checkout","code":"request-timeout"}"#
        );
        core::collect(&mut db, two.as_bytes())?;
        assert_eq!(sync_with_model(&mut db, &model)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "prioritized-backlog");
        assert_eq!(fake.calls(), 1);
        // A third event stays in the `several` bucket and reuses the cached decision.
        core::collect(
            &mut db,
            br#"{"event_id":"c","source":"human","area":"checkout","code":"request-timeout"}"#
                .as_slice(),
        )?;
        assert_eq!(sync_with_model(&mut db, &model)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "prioritized-backlog");
        assert_eq!(issues(&db, "", 1)?[0]["evidence"], 3);
        assert_eq!(fake.calls(), 1);
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn failed_remote_classification_does_not_advance_cursor_and_retries() -> Result<()> {
        let fake = FakeModel::flaky(
            r#"{"source":"model","difficulty":"small","threat":"low","importance":"high"}"#,
        )?;
        let model = fake.remote()?;
        let mut db = core::db(Path::new(":memory:"))?;
        core::collect(&mut db, HUMAN_CHECKOUT.as_bytes())?;
        assert_eq!(sync_with_model(&mut db, &model)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "needs-triage");
        assert_eq!(fake.calls(), 1);
        let cursors: i64 =
            db.query_row("SELECT COUNT(*) FROM inbox_cursor WHERE id=1", [], |r| {
                r.get(0)
            })?;
        assert_eq!(cursors, 0);

        // The same event is retried on the next sync and the model result is kept.
        assert_eq!(sync_with_model(&mut db, &model)?, 1);
        assert_eq!(issues(&db, "", 1)?[0]["state"], "prioritized-backlog");
        assert_eq!(fake.calls(), 2);
        let cursor: String =
            db.query_row("SELECT classifier FROM inbox_cursor WHERE id=1", [], |r| {
                r.get(0)
            })?;
        assert_eq!(cursor, model.classifier_id());
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn classifier_identity_tracks_config_and_signal_map_changes() -> Result<()> {
        let fake = FakeModel::new(
            r#"{"source":"model","difficulty":"small","threat":"low","importance":"high"}"#,
        )?;
        let first = fake.remote()?;
        assert!(
            first
                .classifier_id()
                .starts_with("issue-triage-systemone-v1:")
        );
        let mut db = core::db(Path::new(":memory:"))?;
        core::collect(&mut db, HUMAN_CHECKOUT.as_bytes())?;
        assert_eq!(sync_with_model(&mut db, &first)?, 1);
        assert_eq!(fake.calls(), 1);

        let same = fake.remote()?;
        assert_eq!(same.classifier_id(), first.classifier_id());
        assert_eq!(sync_with_model(&mut db, &same)?, 0);
        assert_eq!(fake.calls(), 1);

        std::fs::write(
            &fake.config,
            r#"{"url":"http://127.0.0.1:1/systemone","model":"fake-2"}"#,
        )?;
        let config_changed = fake.remote()?;
        assert_ne!(config_changed.classifier_id(), first.classifier_id());
        assert_eq!(sync_with_model(&mut db, &config_changed)?, 0);
        assert_eq!(fake.calls(), 2);

        std::fs::write(
            &fake.signals,
            r#"[[signal]]
area = "checkout"
code = "request-timeout"
symptom = "request-timeout"
detail = "Updated operator-written detail."
"#,
        )?;
        let signal_changed = fake.remote()?;
        assert_ne!(
            signal_changed.classifier_id(),
            config_changed.classifier_id()
        );
        assert_eq!(sync_with_model(&mut db, &signal_changed)?, 0);
        assert_eq!(fake.calls(), 3);
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn signal_detail_must_fit_the_worker_request() -> Result<()> {
        let fake = FakeModel::new(
            r#"{"source":"model","difficulty":"small","threat":"low","importance":"high"}"#,
        )?;
        let oversized = "😀".repeat(1024);
        std::fs::write(
            &fake.signals,
            format!(
                "[[signal]]\narea = \"checkout\"\ncode = \"request-timeout\"\nsymptom = \"request-timeout\"\ndetail = \"{oversized}\"\n"
            ),
        )?;
        let error = fake
            .remote()
            .err()
            .expect("detail that cannot fit the worker request must be rejected");
        assert!(error.to_string().contains("request too large"), "{error}");

        let allowed = "x".repeat(1024);
        std::fs::write(
            &fake.signals,
            format!(
                "[[signal]]\narea = \"checkout\"\ncode = \"request-timeout\"\nsymptom = \"request-timeout\"\ndetail = \"{allowed}\"\n"
            ),
        )?;
        assert!(fake.remote().is_ok());
        Ok(())
    }

    struct BlockingModel {
        first: AtomicBool,
        started: Mutex<mpsc::Sender<()>>,
        resume: Mutex<mpsc::Receiver<()>>,
    }

    impl BlockingModel {
        fn new() -> (Self, mpsc::Receiver<()>, mpsc::Sender<()>) {
            let (started_tx, started_rx) = mpsc::channel();
            let (resume_tx, resume_rx) = mpsc::channel();
            (
                Self {
                    first: AtomicBool::new(true),
                    started: Mutex::new(started_tx),
                    resume: Mutex::new(resume_rx),
                },
                started_rx,
                resume_tx,
            )
        }
    }

    impl DecisionModel for BlockingModel {
        fn classify(&self, _: &str, _: &str, _: usize) -> core::Decision {
            if self.first.swap(false, Ordering::SeqCst) {
                self.started.lock().unwrap().send(()).unwrap();
                self.resume
                    .lock()
                    .unwrap()
                    .recv_timeout(Duration::from_secs(3))
                    .expect("concurrent write did not finish while the model was running");
            }
            core::Decision {
                difficulty: core::Difficulty::Small,
                threat: core::Level::Low,
                importance: core::Level::High,
                rationale: "test".into(),
                classifier: "test-model".into(),
            }
        }

        fn classifier_id(&self) -> &str {
            "test-model-v1"
        }
    }

    #[test]
    fn model_calls_do_not_hold_the_sqlite_write_lock() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("factory.sqlite3");
        let mut db = core::db(&path)?;
        core::collect(&mut db, HUMAN_CHECKOUT.as_bytes())?;
        let (model, started, resume) = BlockingModel::new();
        std::thread::scope(|scope| -> Result<()> {
            let syncing = scope.spawn(|| sync_with_model(&mut db, &model));
            started
                .recv_timeout(Duration::from_secs(3))
                .expect("model call did not start");
            let write = (|| -> Result<()> {
                let mut other = core::db(&path)?;
                other.busy_timeout(Duration::from_millis(500))?;
                core::collect(
                    &mut other,
                    br#"{"event_id":"two","source":"human","area":"checkout","code":"request-timeout"}"#
                        .as_slice(),
                )?;
                Ok(())
            })();
            resume.send(()).ok();
            let synced = syncing.join().expect("sync thread panicked");
            write?;
            synced?;
            Ok(())
        })?;
        let page = issues(&db, "", 1)?;
        assert_eq!(page[0]["evidence"], 2);
        let cursor: String =
            db.query_row("SELECT classifier FROM inbox_cursor WHERE id=1", [], |r| {
                r.get(0)
            })?;
        assert_eq!(cursor, "test-model-v1");
        Ok(())
    }
}
