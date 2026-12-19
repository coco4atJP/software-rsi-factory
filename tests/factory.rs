use mu_hackathon_26_12::{board, core, feedback, http};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::io::Cursor;
use std::path::Path;

fn db() -> Connection {
    core::db(Path::new(":memory:")).unwrap()
}
fn ingest(c: &mut Connection, s: &str) -> anyhow::Result<Value> {
    core::collect(c, Cursor::new(s))
}
const EVENTS: &str = include_str!("../fixtures/example.jsonl");
const MANIFEST: &str = include_str!("../fixtures/feedback.toml");
fn feedback_for(reason: &str) -> feedback::Feedback {
    serde_json::from_value(
        json!({"id":"12345678-1234-1234-1234-123456789abc","port":"save","reason":reason}),
    )
    .unwrap()
}

#[test]
fn collects_idempotently_and_rejects_reused_ids() {
    let mut c = db();
    assert_eq!(ingest(&mut c, EVENTS).unwrap()["added"], 6);
    assert_eq!(ingest(&mut c, EVENTS).unwrap()["duplicates"], 6);
    let first: Value = serde_json::from_str(EVENTS.lines().next().unwrap()).unwrap();
    let mut different = first;
    different["code"] = json!("different");
    assert!(
        ingest(&mut c, &different.to_string())
            .unwrap_err()
            .to_string()
            .contains("line 1")
    );
    assert_eq!(
        c.query_row("SELECT COUNT(*) FROM events", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        6
    );
}
#[test]
fn rejects_unknown_fields_without_echoing_values_and_rejects_long_lines() {
    let mut c = db();
    let err=ingest(&mut c,r#"{"event_id":"a","source":"human","area":"save","code":"failed","client_prompt":"private-dummy"}"#).unwrap_err();
    assert!(!format!("{err:#}").contains("private-dummy"));
    assert!(ingest(&mut c, &"x".repeat(1026)).is_err());
    assert!(
        ingest(
            &mut c,
            r#"{"event_id":"a","source":"interaction","area":"save","code":"bad"}"#
        )
        .is_err()
    );
}
#[test]
fn explicit_feedback_is_triaged_once_and_never_claimed_as_proof() {
    let mut c = db();
    let manifest = feedback::parse(MANIFEST).unwrap();
    assert_eq!(
        feedback::accept(&mut c, &manifest, feedback_for("draft-lost")).unwrap()["duplicate"],
        false
    );
    assert_eq!(core::sync(&mut c).unwrap(), 1);
    assert_eq!(
        feedback::accept(&mut c, &manifest, feedback_for("draft-lost")).unwrap()["duplicate"],
        true
    );
    assert!(feedback::accept(&mut c, &manifest, feedback_for("save-failed")).is_err());
    let another = feedback::parse(&MANIFEST.replace("example-editor", "another-editor")).unwrap();
    assert!(feedback::accept(&mut c, &another, feedback_for("draft-lost")).is_err());
    assert_eq!(core::sync(&mut c).unwrap(), 0);
    let issues = core::issues(&c, "", 100).unwrap();
    assert_eq!(issues.len(), 1);
    assert_eq!(issues[0]["state"], "needs-triage");
    assert_eq!(
        issues[0]["evidence_ids"][0],
        "feedback-12345678-1234-1234-1234-123456789abc"
    );
}
#[test]
fn repeated_interaction_is_investigation_only() {
    let mut c = db();
    ingest(
        &mut c,
        r#"{"event_id":"a","source":"interaction","area":"save","code":"repeated-press"}
{"event_id":"b","source":"interaction","area":"save","code":"repeated-press"}"#,
    )
    .unwrap();
    let r = core::report(&c).unwrap();
    assert_eq!(r["product_candidates"], json!([]));
    assert_eq!(r["factory_proposals"], json!([]));
    assert_eq!(r["interaction_signals"][0]["count"], 2);
    core::sync(&mut c).unwrap();
    assert_eq!(
        core::issues(&c, "", 100).unwrap()[0]["state"],
        "investigate"
    );
}
#[test]
fn rsi_requires_evidence_and_operator_and_is_reversible() {
    let mut c = db();
    assert!(core::transition(&mut c, true, true).is_err());
    ingest(&mut c, EVENTS).unwrap();
    assert!(core::transition(&mut c, true, false).is_err());
    let eval = core::evaluate(&c).unwrap();
    assert_eq!(eval["eligible"], true);
    assert_eq!(eval["regressions"], json!([]));
    assert_eq!(
        core::transition(&mut c, true, true).unwrap()["to"],
        core::NEXT
    );
    assert!(core::transition(&mut c, true, true).is_err());
    assert_eq!(
        core::transition(&mut c, false, false).unwrap()["to"],
        core::BASE
    );
    assert_eq!(
        core::report(&c).unwrap()["decisions"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}
#[test]
fn dreams_stay_synthetic_and_are_deduplicated() {
    let mut c = db();
    assert_eq!(core::dream(&mut c, 3).unwrap()["new_local_candidates"], 1);
    assert_eq!(core::dream(&mut c, 1).unwrap()["new_local_candidates"], 0);
    assert!(core::dream(&mut c, 4).is_err());
    assert_eq!(core::policy(&c).unwrap(), core::BASE);
    assert_eq!(core::sync(&mut c).unwrap(), 0);
    assert!(core::issues(&c, "", 100).unwrap().is_empty());
    ingest(&mut c, EVENTS).unwrap();
    core::transition(&mut c, true, true).unwrap();
    assert!(
        core::dream(&mut c, 3).unwrap()["results"]
            .as_array()
            .unwrap()
            .iter()
            .all(|x| x["passed"] == true)
    );
}
#[test]
fn reads_complete_board_prefix_without_prompt_or_replays() {
    let mut c = db();
    let tmp = tempfile::tempdir().unwrap();
    let log = tmp.path().join("board.jsonl");
    let first = r#"{"ts":"2026-12-10T00:00:00Z","event":"lane_start","lane":"one","prompt":"do not copy me"}"#;
    let second = r#"{"ts":"2026-12-10T00:01:00Z","event":"verdict","verdict":"passed"}"#;
    std::fs::write(&log, format!("{first}\n{second}")).unwrap();
    assert_eq!(
        board::import(&mut c, &log, Some("run-a")).unwrap()["imported"],
        1
    );
    assert_eq!(
        board::import(&mut c, &log, Some("run-a")).unwrap()["imported"],
        0
    );
    std::fs::write(&log, format!("{first}\n{second}\n")).unwrap();
    assert_eq!(
        board::import(&mut c, &log, Some("run-a")).unwrap()["imported"],
        1
    );
    let items = board::read(&c, Some("run-a"), 0, 50, false).unwrap();
    assert_eq!(items.len(), 2);
    assert!(items.iter().all(|x| x.get("prompt").is_none()));
    std::fs::write(&log, format!("{}\n{second}\n", first.replace("one", "two"))).unwrap();
    assert!(board::import(&mut c, &log, Some("run-a")).is_err());
    assert_eq!(
        board::read(&c, None, 0, 50, false).unwrap()[0]["lane"],
        "one"
    );
}
#[test]
fn board_import_enforces_allowlist_and_ignores_unknown_events() {
    let mut c = db();
    let tmp = tempfile::tempdir().unwrap();
    let log = tmp.path().join("board.jsonl");
    let lines = [
        json!({
            "ts": "2026-12-10T00:00:00Z",
            "event": "verdict",
            "lane": "worker-1",
            "verdict": "passed",
            "elapsed_s": 1.5,
            "ok": true,
            "lanes": ["alpha", "bad lane", "beta"],
            "role": "has space",
            "learned_rule": "private-rule",
            "learned_rules": ["private-rule-1", "private-rule-2"],
        })
        .to_string(),
        json!({
            "ts": "2026-12-10T00:01:00Z",
            "event": "unknown_event",
            "lane": "worker-1",
        })
        .to_string(),
    ];
    std::fs::write(&log, format!("{}\n", lines.join("\n"))).unwrap();
    assert_eq!(
        board::import(&mut c, &log, Some("run-allow")).unwrap()["imported"],
        1
    );
    let items = board::read(&c, Some("run-allow"), 0, 10, false).unwrap();
    assert_eq!(items.len(), 1);
    let item = &items[0];
    assert_eq!(item["lane"], "worker-1");
    assert_eq!(item["verdict"], "passed");
    assert_eq!(item["elapsed_s"], 1.5);
    assert_eq!(item["ok"], true);
    assert_eq!(item["lanes"], json!(["alpha", "beta"]));
    assert!(item.get("role").is_none());
    assert!(item.get("learned_rule").is_none());
    assert!(item.get("learned_rules").is_none());
}
#[test]
fn merge_and_release_are_separate_same_revision_checks() {
    let mut merge = json!({"queue":"backlog","reviewed_head":"old","checked_head":"new","required_checks_green":true,"authorized":true});
    assert!(
        !serde_json::from_value::<core::MergeCheck>(merge.clone())
            .unwrap()
            .ready()
    );
    merge["checked_head"] = json!("old");
    assert!(
        serde_json::from_value::<core::MergeCheck>(merge)
            .unwrap()
            .ready()
    );
    let mut release = json!({"source_revision":"old","artifact_revision":"old","merged":true,"smoke_passed":true,"rollback_ref":"","authorized":true});
    assert!(
        !serde_json::from_value::<core::ReleaseCheck>(release.clone())
            .unwrap()
            .ready()
    );
    release["rollback_ref"] = json!("previous");
    assert!(
        serde_json::from_value::<core::ReleaseCheck>(release)
            .unwrap()
            .ready()
    );
}
#[test]
fn dashboard_pages_without_hiding_the_total_or_writing() {
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("db.sqlite3");
    assert_eq!(http::snapshot(&path, "").unwrap()["heartbeat"], Value::Null);
    assert!(!path.exists());
    let mut c = core::db(&path).unwrap();
    for i in 0..103 {
        let e = json!({"event_id":format!("human-{i}"),"source":"human","area":"editor","code":format!("symptom-{i}")});
        ingest(&mut c, &e.to_string()).unwrap();
    }
    core::sync(&mut c).unwrap();
    let a = http::snapshot(&path, "").unwrap();
    let b = http::snapshot(&path, a["next"].as_str().unwrap()).unwrap();
    let c = http::snapshot(&path, b["next"].as_str().unwrap()).unwrap();
    assert_eq!(a["issues"]["needs-triage"], 103);
    assert_eq!(a["issue_items"].as_array().unwrap().len(), 50);
    assert_eq!(b["issue_items"].as_array().unwrap().len(), 50);
    assert_eq!(c["issue_items"].as_array().unwrap().len(), 3);
    assert_eq!(c["next"], Value::Null);
}

#[test]
fn swarm_plan_passes_only_dry_run_flags_and_never_records_task_text() {
    if !std::process::Command::new("node")
        .arg("--version")
        .output()
        .is_ok_and(|x| x.status.success())
    {
        eprintln!("SKIP: Node.js not installed");
        return;
    }
    let mut c = db();
    let tmp = tempfile::tempdir().unwrap();
    let js = tmp.path().join("swarm-run.mjs");
    std::fs::write(&js,r#"
const args = process.argv.slice(2);
if (!args.includes("--dry-run") || args[args.indexOf("--permissions")+1] !== "readonly" ||
    !args.includes("--json") || args[args.indexOf("--task")+1] !== "dummy task text") process.exit(1);
console.log(JSON.stringify({dry_run:true,permissions:"readonly",preflight:[{role:"builder",ok:true,stdout:"ignore"}]}));"#).unwrap();
    let result = board::plan(&mut c, &js, tmp.path(), "dummy task text").unwrap();
    assert_eq!(result["seats_ready"], true);
    let items = board::read(&c, None, 0, 200, false).unwrap();
    assert_eq!(items.len(), 4);
    assert!(!json!(items).to_string().contains("dummy task text"));
    assert!(!json!(items).to_string().contains("stdout"));
    std::fs::write(&js, "process.exit(3);").unwrap();
    assert!(board::plan(&mut c, &js, tmp.path(), "dummy task text").is_err());
    assert_eq!(
        board::read(&c, None, 0, 200, true).unwrap()[0]["status"],
        "failed"
    );
}

#[test]
fn refuses_to_change_legacy_database() {
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("legacy.sqlite3");
    let legacy = Connection::open(&path).unwrap();
    legacy
        .execute("CREATE TABLE events (event_id TEXT)", [])
        .unwrap();
    assert!(core::db(&path).is_err());
    assert_eq!(
        legacy
            .query_row(
                "SELECT COUNT(*) FROM sqlite_schema WHERE name='config'",
                [],
                |r| r.get::<_, i64>(0)
            )
            .unwrap(),
        0
    );
}

#[test]
fn decision_model_can_be_replaced_without_changing_evidence() {
    struct Scoped;
    impl core::DecisionModel for Scoped {
        fn classify(&self, _: &str, _: &str, _: usize) -> core::Decision {
            core::Decision {
                difficulty: core::Difficulty::Small,
                threat: core::Level::Low,
                importance: core::Level::High,
                rationale: "fixture decision".into(),
                classifier: "test-v1".into(),
            }
        }
    }
    let mut c = db();
    ingest(&mut c, EVENTS).unwrap();
    let normal = core::report(&c).unwrap();
    let scoped = core::report_with_model(&c, &Scoped).unwrap();
    assert_eq!(normal["product_candidates"][0]["queue"], "needs-triage");
    assert_eq!(
        scoped["product_candidates"][0]["queue"],
        "prioritized-backlog"
    );
    assert_eq!(
        normal["product_candidates"][0]["evidence_ids"],
        scoped["product_candidates"][0]["evidence_ids"]
    );
}

#[test]
fn dashboard_work_order_view_is_read_only_and_aggregate() {
    let dir = tempfile::tempdir().unwrap();
    let db = dir.path().join("orders.sqlite");
    let mut c = core::db(&db).unwrap();
    core::collect(&mut c, core::EXAMPLE).unwrap();
    core::sync(&mut c).unwrap();
    let issue = core::issues(&c, "", 1).unwrap();
    let id = core::work_orders::enqueue(
        &mut c,
        issue[0]["id"].as_str().unwrap(),
        &"1".repeat(40),
        "A private expected behavior",
        &["product.rs"],
        2,
    )
    .unwrap();
    let view = http::snapshot(&db, "").unwrap();
    assert_eq!(view["work_orders"]["total"], 1);
    assert_eq!(view["work_orders"]["verified"], 0);
    assert!(!view.to_string().contains(&id));
    assert!(!view.to_string().contains("A private expected behavior"));
}
