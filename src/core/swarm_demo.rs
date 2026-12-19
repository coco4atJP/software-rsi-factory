//! Network-free vertical slice. Workers are deterministic fixtures, not model calls.
use super::{
    Event, db,
    governance::{Audit, Change, Grade, Policy, Release},
    issues,
    personas::ROSTER,
    put, release_ledger,
    sample_git::SampleGit,
    sha, sync, work_orders as wo,
};
use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::path::Path;

const PATH: &str = "basket.rule";
// Used by the separate verifier, never loaded from the candidate tree.
const CASES: [(u32, u32, u32); 4] = [(3, 2, 1), (0, 0, 0), (2, 0, 2), (1, 2, 0)];
const RULES: [(&str, &str); 2] = [
    ("try-one", "subtract-one\n"),
    ("try-two", "subtract-removed\n"),
];

fn verify(rule: &str) -> Result<bool> {
    let apply: fn(u32, u32) -> u32 = match rule.trim() {
        "show-original" => |total, _| total,
        "subtract-one" => |total, _| total.saturating_sub(1),
        "subtract-removed" => u32::saturating_sub,
        _ => anyhow::bail!("unknown sample rule"),
    };
    Ok(CASES
        .iter()
        .all(|&(total, removed, expected)| apply(total, removed) == expected))
}

pub fn run(policy: Policy) -> Result<Value> {
    let mut c = db(Path::new(":memory:"))?;
    let g = SampleGit::new()?;
    let base = g.write_and_commit(PATH, "show-original\n", "Sample baseline")?;
    let baseline = g.git(&["show", "HEAD:basket.rule"])?;
    ensure!(!verify(&baseline)?, "baseline unexpectedly passes");
    let receipt = Event {
        event_id: "basket-demo-01".into(),
        source: "human".into(),
        area: "basket".into(),
        code: "stale-count".into(),
    };
    put(&c, &receipt)?;
    sync(&mut c)?;
    let issue = issues(&c, "", 1)?;
    let issue_id = issue[0]["id"].as_str().context("sample issue missing")?;
    let id = wo::enqueue(
        &mut c,
        issue_id,
        &base,
        "Basket shows the number of remaining items",
        &[PATH],
        2,
    )?;
    let suite = sha(&serde_json::to_vec(&CASES)?);
    let mut attempts = Vec::new();
    let mut accepted = None;
    for (branch, rule) in RULES {
        let n = wo::start(&mut c, &id)?;
        wo::claim(&mut c, &id, n, "reproducer", "reproduce")?;
        wo::claim(&mut c, &id, n, "backend", "patch")?;
        wo::claim(&mut c, &id, n, "tester", "verify")?;
        wo::handoff(
            &mut c,
            &id,
            n,
            "reproducer",
            "backend",
            "3 items minus 2 should leave 1",
        )?;
        g.git(&["switch", "-qc", branch, &base])?;
        let head = g.write_and_commit(PATH, rule, "Candidate basket rule change")?;
        let patch = g.git(&["diff", "--no-ext-diff", &base, &head, "--"])?;
        let artifact = sha(patch.as_bytes());
        wo::submit(&mut c, &id, n, "backend", &artifact)?;
        let content = g.git(&["show", "HEAD:basket.rule"])?;
        let passed = verify(&content)?;
        wo::finish(
            &mut c,
            &id,
            n,
            wo::Receipt {
                verifier: "tester",
                artifact: &artifact,
                suite: &suite,
                outcome: if passed {
                    wo::Outcome::Passed
                } else {
                    wo::Outcome::Failed
                },
            },
        )?;
        attempts.push(json!({"attempt":n,"head":head,"patch_sha256":artifact,"passed":passed}));
        if passed {
            accepted = Some((branch, head, patch));
            break;
        }
    }
    let (branch, head, patch) = accepted.context("sample work order exhausted")?;
    let paths = g.git(&["diff", "--name-only", &base, &head, "--"])?;
    let changed = paths.lines().map(str::to_owned).collect::<Vec<_>>();
    // The verifier reads the exact candidate commit. The audit reads actual Git paths,
    // independently of the patch worker. Its fixed rubric only knows the demo contract.
    let in_scope = changed.as_slice() == [PATH];
    let change = Change {
        product: "basket-demo".into(),
        base: base.clone(),
        head: head.clone(),
        paths: changed,
        tested_head: head.clone(),
        checks_passed: true,
        audit: Audit {
            head: head.clone(),
            grade: if in_scope { Grade::Low } else { Grade::Unknown },
            rationale: "Only the sample count rule changed; all independent cases passed".into(),
            in_scope,
        },
    };
    let merge = policy.merge_gate(&change, None);
    if !merge.allowed() {
        return Ok(json!({
            "mode":"offline-fixture",
            "order":wo::status(&c, &id)?,
            "patch":patch,
            "merge":merge,
            "merged_revision":null,
            "local_release_tag":null,
            "external_writes":0,
        }));
    }
    g.git(&["switch", "-q", "main"])?;
    ensure!(
        g.git(&["rev-parse", "HEAD"])?.trim() == base,
        "base changed"
    );
    g.git(&["merge", "-q", "--ff-only", branch])?;
    let merged_revision = g.git(&["rev-parse", "HEAD"])?.trim().to_owned();
    ensure!(merged_revision == head, "verified head changed");
    // Stage the actual committed content. Production is represented by a tag only
    // inside the disposable Git repo, and uses the same exact artifact as staging.
    let staged = g.git(&["show", "HEAD:basket.rule"])?;
    const NOW: u64 = 1_800_000_000;
    let cutoff = policy.cutoff(NOW, None).context("demo cutoff missing")?;
    let manifest = Release {
        product: change.product.clone(),
        cutoff,
        revisions: vec![merged_revision.clone()],
        artifact_revision: merged_revision.clone(),
        artifact_sha256: sha(staged.as_bytes()),
        smoke_passed: verify(&staged)?,
        rollback_ref: base,
    };
    let ready = policy.release_gate(&manifest, None);
    if ready.status == super::governance::Status::Blocked {
        return Ok(json!({
            "mode":"offline-fixture",
            "order":wo::status(&c, &id)?,
            "merge":merge,
            "merged_revision":merged_revision,
            "staging_passed":true,
            "production_gate":ready,
            "local_release_tag":null,
            "external_writes":0,
        }));
    }
    let staged_release = release_ledger::stage(&mut c, &policy, NOW, &manifest)?;
    let candidate = staged_release["id"]
        .as_str()
        .context("missing candidate ID")?;
    let release = release_ledger::claim(&mut c, candidate, &policy)?;
    if release.allowed() {
        g.git(&["tag", "demo-v0.1.0", &merged_revision])?;
        release_ledger::confirm_published(&mut c, candidate, "demo-v0.1.0")?;
    }
    Ok(json!({
        "mode":"offline-fixture",
        "reported":receipt,
        "personas_available":ROSTER.len(),
        "baseline_passed": false,
        "suite":suite,
        "attempts": attempts,
        "order": wo::status(&c, &id)?,
        "patch":patch,
        "merge": merge,
        "merged_revision": merged_revision,
        "staging_passed": true,
        "local_release_tag": release.allowed().then_some("demo-v0.1.0"),
        "production_gate": release,
        "release_candidate":release_ledger::inspect(&c, candidate)?,
        "external_writes":0,
    }))
}
