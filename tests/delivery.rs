#![cfg(unix)]
use anyhow::Result;
use mu_hackathon_26_12::core::delivery;
use serde_json::{Value, json};
use std::{
    fs,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Command,
};
use tempfile::TempDir;

fn git(repo: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .current_dir(repo)
        .args([
            "-c",
            "user.name=Test",
            "-c",
            "user.email=factory@example.invalid",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
        ])
        .args(args)
        .output()
        .unwrap();
    assert!(out.status.success(), "{:?}", out);
    String::from_utf8(out.stdout).unwrap().trim().to_owned()
}

struct Product {
    root: TempDir,
    repo: PathBuf,
    config: PathBuf,
    issue: Value,
}

impl Product {
    fn new() -> Result<Self> {
        let root = tempfile::tempdir()?;
        let repo = root.path().join("site");
        fs::create_dir(&repo)?;
        git(&repo, &["init", "-qb", "main", "--template="]);
        fs::write(repo.join("counter"), "bad\n")?;
        fs::write(repo.join("unrelated"), "bad\n")?;
        git(&repo, &["add", "."]);
        git(&repo, &["commit", "-qm", "initial"]);
        git(&repo, &["branch", "factory/candidate"]);
        let config = root.path().join("delivery.json");
        fs::write(
            &config,
            json!({"product":"site","repo":"site","branch":"factory/candidate",
             "paths":["counter"],"worker":"propose","check":"verify","reviewer":"review",
             "timeout_secs":10})
            .to_string(),
        )?;
        let p = Self {
            root,
            repo,
            config,
            issue: json!({"id":"123","area":"cart","code":"count",
            "persona":"backend","previous":[]}),
        };
        p.patch("counter", "good")?;
        p.adapter(
            "verify",
            r#"
from pathlib import Path
assert not Path(".git").exists()
if Path("counter").read_text() != "good\n":
    print('{"code":"counter-wrong"}')
    sys.exit(1)
"#,
        )?;
        p.adapter(
            "review",
            r#"
assert data["paths"] == ["counter"] and data["head"] != data["base"]
assert "+good" in data["patch"]
print('{"approved":true}')
"#,
        )?;
        Ok(p)
    }
    fn adapter(&self, name: &str, body: &str) -> Result<()> {
        let path = self.root.path().join(name);
        fs::write(
            &path,
            format!(
                r#"#!/usr/bin/python3
import sys,json
data=json.load(sys.stdin)
assert data["issue"]["persona"] == "backend"
{body}
"#
            ),
        )?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
        Ok(())
    }
    fn patch(&self, path: &str, after: &str) -> Result<()> {
        let patch =
            json!({"patch":format!("--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-bad\n+{after}\n")});
        self.adapter(
            "propose",
            &format!(
                r#"
assert list(data["files"]) == ["counter"] and data["files"]["counter"] == "bad\n"
print(r'{patch}')
"#
            ),
        )
    }
}

#[test]
fn verified_change_advances_only_the_designated_branch() -> Result<()> {
    let p = Product::new()?;
    let base = delivery::head(&p.config)?;
    fs::write(p.repo.join("counter"), "uncommitted\n")?;
    let blocked = delivery::run(&p.config, &p.issue, |change| {
        assert_eq!(change.base, base);
        assert_eq!(change.paths, ["counter"]);
        Ok(false)
    })?;
    assert_eq!(blocked["state"], "blocked");
    assert_eq!(delivery::head(&p.config)?, base);
    let result = delivery::run(&p.config, &p.issue, |change| {
        assert_eq!(change.tested_head, blocked["head"]);
        Ok(true)
    })?;
    assert_eq!(result["state"], "merged");
    assert_eq!(delivery::head(&p.config)?, result["head"]);
    assert_eq!(git(&p.repo, &["show", "factory/candidate:counter"]), "good");
    assert_eq!(git(&p.repo, &["rev-parse", "HEAD"]), base);
    assert_eq!(fs::read_to_string(p.repo.join("counter"))?, "uncommitted\n");
    let replay = delivery::run(&p.config, &p.issue, |_| panic!("must reproduce first"))?;
    assert_eq!(replay["state"], "unreproduced");
    Ok(())
}

#[test]
fn verification_failures_and_out_of_scope_patches_never_reach_authorization() -> Result<()> {
    let p = Product::new()?;
    let base = delivery::head(&p.config)?;
    let attempt = || {
        delivery::run(&p.config, &p.issue, |_| {
            panic!("must not reach authorization")
        })
    };
    p.patch("unrelated", "good")?;
    assert!(attempt().unwrap_err().to_string().contains("out-of-scope"));
    p.patch("counter", "wrong")?;
    let failure = attempt()?;
    assert_eq!(failure["state"], "test-failed");
    assert_eq!(failure["feedback"]["code"], "counter-wrong");
    p.patch("counter", "good")?;
    p.adapter(
        "review",
        r#"print('{"approved":false,"reason":"needs-review"}')"#,
    )?;
    assert_eq!(attempt()?["state"], "review-rejected");
    p.adapter("verify", "sys.exit(2)")?;
    assert!(attempt().is_err());
    assert_eq!(delivery::head(&p.config)?, base);
    Ok(())
}

#[test]
fn refuses_checkout_or_intervening_commit_even_after_approval() -> Result<()> {
    let p = Product::new()?;
    let base = delivery::head(&p.config)?;
    git(&p.repo, &["switch", "-q", "factory/candidate"]);
    assert!(delivery::run(&p.config, &p.issue, |_| panic!()).is_err());
    git(&p.repo, &["switch", "-q", "main"]);
    git(&p.repo, &["commit", "-qm", "other", "--allow-empty"]);
    let other = git(&p.repo, &["rev-parse", "HEAD"]);
    let result = delivery::run(&p.config, &p.issue, |_| {
        git(
            &p.repo,
            &["update-ref", "refs/heads/factory/candidate", &other, &base],
        );
        Ok(true)
    });
    assert!(result.is_err());
    assert_eq!(delivery::head(&p.config)?, other);
    Ok(())
}

#[test]
fn refuses_verifier_replacement_and_protected_scope() -> Result<()> {
    let p = Product::new()?;
    assert_eq!(delivery::product(&p.config)?, "site");
    let base = delivery::head(&p.config)?;
    let denied = delivery::run(&p.config, &p.issue, |_| {
        p.adapter("verify", "sys.exit(0)")?;
        Ok(true)
    });
    assert!(denied.unwrap_err().to_string().contains("contract changed"));
    assert_eq!(delivery::head(&p.config)?, base);
    let mut cfg: Value = serde_json::from_slice(&fs::read(&p.config)?)?;
    for path in [
        "../counter",
        ".git/config",
        "src/bin/factory-monitor.rs",
        "tests/assert.py",
    ] {
        cfg["paths"] = json!([path]);
        fs::write(&p.config, cfg.to_string())?;
        let result = delivery::run(&p.config, &p.issue, |_| panic!("not allowed"));
        assert!(
            result
                .unwrap_err()
                .to_string()
                .contains("invalid delivery scope")
        );
    }
    Ok(())
}

#[test]
fn cached_proposal_is_retested_and_reviewed_without_another_model_call() -> Result<()> {
    let p = Product::new()?;
    let cache = p.root.path().join("pending");
    let program = p.root.path().join("propose");
    let mut code = fs::read_to_string(&program)?;
    code.push_str(
        "\nfrom pathlib import Path\nPath(__file__).with_name('called').touch(exist_ok=False)\n",
    );
    fs::write(program, code)?;
    p.adapter(
        "review",
        r#"
from pathlib import Path
print(json.dumps({"approved": not Path(__file__).with_name("decline").exists()}))
"#,
    )?;
    p.adapter(
        "verify",
        r#"
from pathlib import Path
sys.exit(int(Path("counter").read_text() != "good\n" or Path(__file__).with_name("fail").exists()))
"#,
    )?;
    let pending = delivery::run_cached(&p.config, &p.issue, &cache, |_| Ok(false))?;
    let candidate = cache.join(pending["candidate"].as_str().unwrap());
    assert!(candidate.is_file());
    for (marker, state) in [("fail", "test-failed"), ("decline", "review-rejected")] {
        let flag = p.root.path().join(marker);
        fs::write(&flag, "1")?;
        let rejected = delivery::run_cached(&p.config, &p.issue, &cache, |_| panic!())?;
        assert_eq!(rejected["state"], state);
        fs::remove_file(flag)?;
    }
    let accepted = delivery::run_cached(&p.config, &p.issue, &cache, |change| {
        assert_eq!(change.head, pending["head"]);
        Ok(true)
    })?;
    assert_eq!(accepted["state"], "merged");
    assert!(!candidate.exists());
    Ok(())
}
