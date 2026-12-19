use serde_json::Value;
use std::{
    io::Write,
    path::Path,
    process::{Command, Output, Stdio},
};

fn factory(dir: &Path, args: &[&str], input: Option<&[u8]>) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_factory"))
        .current_dir(dir)
        .args(args)
        .stdin(if input.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    if let Some(input) = input {
        child.stdin.take().unwrap().write_all(input).unwrap();
    }
    child.wait_with_output().unwrap()
}

fn success(result: Output) -> Value {
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    serde_json::from_slice(&result.stdout).unwrap()
}

#[test]
fn first_clone_demo_is_offline_and_leaves_no_database() {
    let dir = tempfile::tempdir().unwrap();
    let result = success(factory(dir.path(), &["demo"], None));
    assert_eq!(result["collection"]["added"], 6);
    assert_eq!(result["before"]["policy"], "exact-v1");
    assert_eq!(result["evaluation"]["eligible"], true);
    assert_eq!(result["evaluation"]["regressions"], serde_json::json!([]));
    assert_eq!(result["after"]["policy"], "timeout-alias-v2");
    assert_eq!(result["restored"]["policy"], "exact-v1");
    assert_eq!(dir.path().read_dir().unwrap().count(), 0);
}

#[test]
fn approval_and_rollback_work_across_cli_invocations() {
    let dir = tempfile::tempdir().unwrap();
    let again = |args: &[&str]| factory(dir.path(), args, None);
    let receipt = success(factory(
        dir.path(),
        &["collect"],
        Some(include_bytes!("../fixtures/example.jsonl")),
    ));
    assert_eq!(receipt["added"], 6);
    let denied = again(&["promote"]);
    assert_eq!(denied.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&denied.stderr).contains("--approve"));
    assert_eq!(success(again(&["report"]))["policy"], "exact-v1");
    assert_eq!(
        success(again(&["promote", "--approve"]))["to"],
        "timeout-alias-v2"
    );
    assert_eq!(success(again(&["report"]))["policy"], "timeout-alias-v2");
    assert_eq!(success(again(&["rollback"]))["to"], "exact-v1");
    assert_eq!(
        success(again(&["report"]))["decisions"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}

#[test]
fn swarm_demo_requeues_and_merges_without_external_writes() {
    let dir = tempfile::tempdir().unwrap();
    let output = success(factory(dir.path(), &["swarm-demo"], None));
    assert_eq!(output["mode"], "offline-fixture");
    assert_eq!(output["personas_available"], 20);
    assert_eq!(output["baseline_passed"], false);
    assert_eq!(output["attempts"][0]["passed"], false);
    assert_eq!(output["attempts"][1]["passed"], true);
    assert_eq!(output["merged_revision"], output["attempts"][1]["head"]);
    assert_eq!(output["order"]["state"], "verified");
    assert_eq!(output["staging_passed"], true);
    assert_eq!(output["local_release_tag"], Value::Null);
    assert_eq!(output["external_writes"], 0);
    assert_eq!(dir.path().read_dir().unwrap().count(), 0);

    let auto = success(factory(dir.path(), &["swarm-demo", "--auto-release"], None));
    assert_eq!(auto["local_release_tag"], "demo-v0.1.0");
    assert_eq!(auto["external_writes"], 0);
    assert_eq!(dir.path().read_dir().unwrap().count(), 0);
}

#[test]
fn local_policy_requires_human_review_even_after_successful_verification() {
    let dir = tempfile::tempdir().unwrap();
    let bytes = include_bytes!("../fixtures/delivery-policy.toml");
    std::fs::write(dir.path().join("policy.toml"), bytes).unwrap();
    let output = success(factory(
        dir.path(),
        &["swarm-demo", "--policy", "policy.toml"],
        None,
    ));
    assert_eq!(output["order"]["state"], "verified");
    assert_eq!(output["merge"]["status"], "needs-approval");
    assert_eq!(output["merged_revision"], Value::Null);
    assert_eq!(dir.path().read_dir().unwrap().count(), 1);
}

#[cfg(unix)]
#[test]
fn pilot_runs_separate_workers_retries_and_recovers_a_verified_receipt() {
    let dir = tempfile::tempdir().unwrap();
    let worker = format!("{}/workers/basket_solver.py", env!("CARGO_MANIFEST_DIR"));
    let r = success(factory(dir.path(), &["pilot-report"], None));
    assert_eq!(r["added"], true);
    assert_eq!(
        success(factory(dir.path(), &["pilot-report"], None))["added"],
        false
    );
    let r = success(factory(
        dir.path(),
        &["pilot-run", "--worker", &worker],
        None,
    ));
    assert_eq!(r["attempts"][0]["rule"], "subtract-two");
    assert_eq!(r["attempts"][0]["failed_case"]["removed"], 0);
    assert_eq!(r["attempts"][1]["rule"], "subtract-removed");
    assert_eq!(r["order"]["state"], "verified");
    assert_eq!(r["production"], "disabled");
    assert_eq!(r["external_writes"], 0);
    let cached = success(factory(
        dir.path(),
        &["pilot-run", "--worker", "/missing"],
        None,
    ));
    assert_eq!(cached["already_processed"], true);
    assert_eq!(r["local_merge"], cached["local_merge"]);
    let db = rusqlite::Connection::open(dir.path().join("factory-rust.sqlite3")).unwrap();
    db.execute("DELETE FROM pilot_outcomes", []).unwrap();
    let recovered = success(factory(
        dir.path(),
        &["pilot-run", "--worker", "/missing"],
        None,
    ));
    assert_eq!(r["local_merge"], recovered["local_merge"]);
    assert_eq!(r["order"], recovered["order"]);
}
