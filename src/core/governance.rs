//! Pure, deterministic authorization decisions; **not** a trust boundary.
//!
//! The controller, not the proposing worker, supplies the complete diff paths
//! (both sides of renames), head-bound independent evidence, operator policy
//! and a verified operator approval for this product/action, if one exists.
//! A candidate ID is a content address, not proof of consent. Never trust an
//! ID, test result or approval merely because it arrived in a worker message.
//! The executor must check the base/head again and use an atomic compare/swap.

use super::sha;
use serde::{
    Deserialize, Deserializer, Serialize,
    de::{
        MapAccess, Visitor,
        value::{MapAccessDeserializer, StringDeserializer},
    },
};
use std::collections::BTreeSet;

/// Keep authority messages on the named JSON object contract. Serde structs
/// also accept positional arrays by default. Delegate directly to the typed
/// decoder so duplicate keys still fail instead of being silently overwritten.
#[derive(Clone, Copy, Serialize)]
#[serde(transparent)]
pub struct JsonObject<T>(pub T);

impl<'de, T: Deserialize<'de>> Deserialize<'de> for JsonObject<T> {
    fn deserialize<D: Deserializer<'de>>(decoder: D) -> Result<Self, D::Error> {
        struct Object<T>(std::marker::PhantomData<T>);

        impl<'de, T: Deserialize<'de>> Visitor<'de> for Object<T> {
            type Value = JsonObject<T>;

            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("a JSON object")
            }

            fn visit_map<M: MapAccess<'de>>(self, map: M) -> Result<Self::Value, M::Error> {
                T::deserialize(MapAccessDeserializer::new(map)).map(JsonObject)
            }
        }

        decoder.deserialize_map(Object(std::marker::PhantomData))
    }
}

/// Reject tagged objects such as {"clear":null} where the wire format
/// requires a single literal enum name.
pub fn string_enum<'de, D, T>(decoder: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(StringDeserializer::new(String::deserialize(decoder)?))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Mode {
    Auto,
    Human,
    Deny,
}

/// Higher means riskier. Unknown is an abstention, never a review threshold.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Grade {
    Low,
    Medium,
    High,
    Critical,
    Unknown,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Policy {
    pub merge: Mode,
    pub review_from: Grade,
    pub production: Mode,
    pub window_secs: u64,
    /// Additional file/directory roots, relative to the repo. Can only tighten.
    #[serde(default)]
    pub protected_paths: Vec<String>,
}

impl Default for Policy {
    fn default() -> Self {
        Self {
            merge: Mode::Auto,
            review_from: Grade::High,
            production: Mode::Human,
            window_secs: 6 * 60 * 60,
            protected_paths: vec![],
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Audit {
    pub head: String,
    pub grade: Grade,
    pub rationale: String,
    pub in_scope: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Change {
    pub product: String,
    pub base: String,
    pub head: String,
    pub paths: Vec<String>,
    pub tested_head: String,
    pub checks_passed: bool,
    pub audit: Audit,
}

/// Frozen manifest. Revisions are *unpublished* merges in integration order,
/// ending at the exact commit built and smoke-tested in staging.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Release {
    pub product: String,
    pub cutoff: u64,
    pub revisions: Vec<String>,
    pub artifact_revision: String,
    pub artifact_sha256: String,
    pub smoke_passed: bool,
    pub rollback_ref: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Status {
    Allow,
    NeedsApproval,
    Blocked,
}

#[derive(Debug, Clone, Serialize)]
pub struct Gate {
    pub status: Status,
    pub reason: String,
    pub candidate_id: String,
}

impl Gate {
    pub fn allowed(&self) -> bool {
        self.status == Status::Allow
    }
}

pub fn valid_path(path: &str) -> bool {
    !path.contains(['\\', ':'])
        && !path.chars().any(char::is_control)
        && path.split('/').all(|segment| {
            !segment.is_empty()
                && !segment.starts_with(' ')
                && !segment.ends_with(['.', ' '])
                && !segment.eq_ignore_ascii_case(".git")
        })
}

/// The delivery adapter and monitor must agree on product file syntax.
/// Keep Git aliases, control characters and Unicode lookalikes out of paths.
pub fn product_path(path: &str) -> bool {
    path.len() <= 256
        && !control_path(path)
        && path.split('/').all(|p| {
            !p.is_empty()
                && !p.ends_with('.')
                && !p.to_ascii_lowercase().starts_with(".git")
                && p.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
        })
}

/// Minimum control-plane perimeter, independent of the model's grade.
/// Product owners add nonstandard paths in their protected configuration.
pub fn control_path(path: &str) -> bool {
    let lowercase = path.to_ascii_lowercase();
    if lowercase == "runtime/pi"
        || lowercase.starts_with("runtime/pi/")
        || lowercase.starts_with("src/core/delivery/")
    {
        return true;
    }
    lowercase.split('/').any(|part| {
        matches!(
            part,
            ".github"
                | ".gitlab"
                | ".gitlab-ci.yml"
                | ".circleci"
                | ".cargo"
                | ".agents"
                | "agents.md"
                | "codeowners"
                | "build.rs"
                | "cargo.toml"
                | "cargo.lock"
                | "makefile"
                | "dockerfile"
                | "deploy"
                | "scripts"
                | "ci"
                | "tests"
                | "fixtures"
                | "oversight"
                | "lean"
                | "model_http.py"
                | "eval.json"
                | "runtime-eval.json"
                | "runtime-grants"
                | "topology-eval.json"
                | "source-eval.json"
                | "topology.json"
                | "swarm.json"
                | "feedback.json"
                | "http"
                | "http.rs"
                | "dashboard.rs"
                | "tester"
                | "work_orders.rs"
                | "cycle"
                | "cycle.rs"
                | "delivery.rs"
                | "authority.rs"
                | "pilot.rs"
                | "pilot_worker.rs"
                | "model_worker.rs"
                | "decision_remote.rs"
                | "workers"
                | "swarm_demo.rs"
                | "main.rs"
                | "runtime.rs"
                | "core.rs"
                | "rsi.rs"
                | "decision.rs"
                | "schema.sql"
        ) || part.split(['.', '-', '_']).any(|word| {
            matches!(
                word,
                "permission"
                    | "permissions"
                    | "policy"
                    | "policies"
                    | "governance"
                    | "monitor"
                    | "monitoring"
                    | "audit"
                    | "auditor"
                    | "approval"
                    | "approvals"
                    | "release"
                    | "releases"
                    | "deployment"
                    | "checks"
                    | "auth"
                    | "authorization"
                    | "workflow"
                    | "workflows"
            )
        })
    })
}

impl Policy {
    fn id(&self, action: &str, evidence: &impl Serialize) -> String {
        // Structs, ordered vectors and scalars only (no unordered maps).
        sha(
            &serde_json::to_vec(&("factory-gate-v1", action, self, evidence))
                .expect("serializable gate evidence"),
        )
    }

    fn protected(&self, path: &str) -> bool {
        control_path(path)
            || self.protected_paths.iter().any(|root| {
                path == root
                    || path
                        .strip_prefix(root)
                        .is_some_and(|tail| tail.starts_with('/'))
            })
    }

    pub fn merge_gate(&self, c: &Change, approved_id: Option<&str>) -> Gate {
        let evidence = &c.audit;
        let blocked = if self.merge == Mode::Deny {
            Some("merge-disabled")
        } else if self.review_from == Grade::Unknown
            || self.protected_paths.iter().any(|p| !valid_path(p))
        {
            Some("invalid-policy")
        } else if c.product.trim().is_empty()
            || c.base.trim().is_empty()
            || c.head.trim().is_empty()
            || c.base == c.head
            || c.paths.is_empty()
            || c.paths.iter().any(|p| !valid_path(p))
        {
            Some("invalid-change")
        } else if !c.checks_passed || c.tested_head != c.head {
            Some("required-checks-not-green-for-head")
        } else if evidence.head != c.head
            || evidence.rationale.trim().is_empty()
            || evidence.grade == Grade::Unknown
        {
            Some("missing-or-stale-audit")
        } else if !evidence.in_scope {
            Some("out-of-scope")
        } else {
            None
        };
        let review = if c.paths.iter().any(|p| self.protected(p)) {
            Some("protected-path")
        } else if evidence.grade >= self.review_from {
            Some("risk-threshold")
        } else if self.merge == Mode::Human {
            Some("manual-merge")
        } else {
            None
        };
        verdict(self.id("merge", c), approved_id, blocked, review)
    }

    /// Unix seconds, UTC, half-open windows. Process up to (not including)
    /// the last boundary, coalescing missed windows. A stored cursor prevents
    /// duplicates on subsequent ticks and clock rollback. Persist a frozen
    /// pending manifest before waiting for human review; do not rebuild it
    /// with newly merged work. An empty interval never consumes a version.
    pub fn cutoff(&self, now: u64, last_cutoff: Option<u64>) -> Option<u64> {
        let boundary = now - now.checked_rem(self.window_secs)?;
        (boundary > last_cutoff.unwrap_or(0)).then_some(boundary)
    }

    pub fn release_gate(&self, r: &Release, approved_id: Option<&str>) -> Gate {
        let blocked = if self.production == Mode::Deny {
            Some("production-disabled")
        } else if self.cutoff(r.cutoff, None) != Some(r.cutoff) {
            Some("invalid-release-window")
        } else if r.revisions.is_empty() {
            Some("no-unpublished-changes")
        } else if r.product.trim().is_empty()
            || r.revisions.iter().any(|rev| rev.trim().is_empty())
            || r.revisions.iter().collect::<BTreeSet<_>>().len() != r.revisions.len()
            || r.revisions.last() != Some(&r.artifact_revision)
            || r.artifact_sha256.len() != 64
            || !r.artifact_sha256.bytes().all(|b| b.is_ascii_hexdigit())
        {
            Some("invalid-release-manifest")
        } else if !r.smoke_passed || r.rollback_ref.trim().is_empty() {
            Some("staging-or-rollback-not-ready")
        } else {
            None
        };
        verdict(
            self.id("production", r),
            approved_id,
            blocked,
            (self.production == Mode::Human).then_some("manual-production"),
        )
    }
}

fn verdict(
    candidate_id: String,
    approved_id: Option<&str>,
    blocked: Option<&str>,
    review: Option<&str>,
) -> Gate {
    let (status, reason) = match (blocked, review) {
        (Some(reason), _) => (Status::Blocked, reason),
        (None, Some(_)) if approved_id == Some(candidate_id.as_str()) => {
            (Status::Allow, "operator-approved")
        }
        (None, Some(reason)) => (Status::NeedsApproval, reason),
        (None, None) => (Status::Allow, "automatic"),
    };
    Gate {
        status,
        reason: reason.into(),
        candidate_id,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn change() -> Change {
        Change {
            product: "counter".into(),
            base: "a".into(),
            head: "b".into(),
            paths: vec!["src/counter.rs".into()],
            tested_head: "b".into(),
            checks_passed: true,
            audit: Audit {
                head: "b".into(),
                grade: Grade::Low,
                rationale: "Only the displayed count changed".into(),
                in_scope: true,
            },
        }
    }

    fn release() -> Release {
        Release {
            product: "counter".into(),
            cutoff: 21600,
            revisions: vec!["b".into(), "c".into()],
            artifact_revision: "c".into(),
            artifact_sha256: "f".repeat(64),
            smoke_passed: true,
            rollback_ref: "a".into(),
        }
    }

    #[test]
    fn review_threshold_is_inclusive_and_product_specific() {
        let policy = Policy::default();
        let mut c = change();
        assert!(policy.merge_gate(&c, None).allowed());
        c.audit.grade = Grade::Medium;
        assert!(policy.merge_gate(&c, None).allowed());
        let stricter = Policy {
            review_from: Grade::Medium,
            ..policy.clone()
        };
        let pending = stricter.merge_gate(&c, None);
        assert_eq!(pending.status, Status::NeedsApproval);
        let approval = Some(pending.candidate_id.as_str());
        assert!(stricter.merge_gate(&c, approval).allowed());
        c.product = "other".into();
        assert!(!stricter.merge_gate(&c, approval).allowed());
        c.audit.grade = Grade::High;
        assert_eq!(policy.merge_gate(&c, None).status, Status::NeedsApproval);
    }

    #[test]
    fn diff_controls_are_reviewed_even_on_low_grade() {
        let policy = Policy {
            protected_paths: vec!["ops/local".into()],
            ..Default::default()
        };
        for path in [
            ".github/workflows/ci.yml",
            "deploy/service",
            "src/core/work_orders.rs",
            "src/core/model_worker.rs",
            "src/core/decision_remote.rs",
            "runtime/pi/package-lock.json",
            "runtime/pi/architecture-eval.json",
            "swarm/runtime.rs",
            "workers/runtime_wasm.py",
            "workers/pi_architecture.py",
            "workers/pi_evolution.py",
            "workers/browser_probe.py",
            "control/runtime-eval.json",
            "workers/model_http.py",
            "src/http.rs",
            "src/http/dashboard.rs",
            "src/http/dashboard.js",
            "tester/agent-browser.mjs",
            "tester/dexter.mjs",
            "tester/explorer.mjs",
            "tester/package.json",
            "tester/package-lock.json",
            "tester/editor.html",
            "src/core/governance.rs",
            "src/permissions.rs",
            "src/monitor.rs",
            "src/release.rs",
            "tests/gate.rs",
            "required-checks.yaml",
            "ops/local/config",
        ] {
            let mut c = change();
            c.paths.push(path.into());
            let pending = policy.merge_gate(&c, None);
            assert_eq!(pending.status, Status::NeedsApproval, "{path}");
            assert!(policy.merge_gate(&c, Some(&pending.candidate_id)).allowed());
            c.base = "other".into();
            assert!(!policy.merge_gate(&c, Some(&pending.candidate_id)).allowed());
        }
    }

    #[test]
    fn no_approval_can_override_invalid_or_missing_evidence() {
        let policy = Policy::default();
        for mutate in [
            (|c: &mut Change| c.tested_head = "old".into()) as fn(&mut Change),
            |c| c.checks_passed = false,
            |c| c.audit.grade = Grade::Unknown,
            |c| c.audit.in_scope = false,
            |c| c.audit.head = "old".into(),
            |c| c.audit.rationale.clear(),
            |c| c.paths.clear(),
            |c| c.paths.push("src/../ops".into()),
        ] {
            let mut c = change();
            mutate(&mut c);
            let id = policy.merge_gate(&c, None).candidate_id;
            assert_eq!(policy.merge_gate(&c, Some(&id)).status, Status::Blocked);
        }
    }

    #[test]
    fn windows_are_boundaries_not_daily_quotas() {
        let mut p = Policy::default();
        assert_eq!(p.cutoff(21599, None), None);
        assert_eq!(p.cutoff(21600, None), Some(21600));
        assert_eq!(p.cutoff(43199, Some(21600)), None);
        assert_eq!(p.cutoff(86402, Some(21600)), Some(86400));
        assert_eq!(p.cutoff(22000, Some(86400)), None);
        p.window_secs = 3600;
        assert_eq!(p.cutoff(3800, None), Some(3600));
        p.window_secs = 0;
        assert_eq!(p.cutoff(3800, None), None);
        assert_eq!(p.release_gate(&release(), None).status, Status::Blocked);
    }

    #[test]
    fn approval_is_bound_to_frozen_batch_binary_and_policy() {
        let mut p = Policy::default();
        let r = release();
        let pending = p.release_gate(&r, None);
        assert_eq!(pending.status, Status::NeedsApproval);
        let approval = Some(pending.candidate_id.as_str());
        assert!(p.release_gate(&r, approval).allowed());
        for mutate in [
            (|v: &mut Release| v.artifact_sha256 = "e".repeat(64)) as fn(&mut Release),
            |v| v.cutoff += 21600,
            |v| v.revisions[0] = "other".into(),
            |v| v.product = "other".into(),
        ] {
            let mut altered = r.clone();
            mutate(&mut altered);
            assert!(!p.release_gate(&altered, approval).allowed());
        }
        p.window_secs = 3600;
        assert!(!p.release_gate(&r, approval).allowed());
    }

    #[test]
    fn production_opt_in_does_not_skip_staging_or_publish_empty_versions() {
        let p = Policy {
            production: Mode::Auto,
            ..Default::default()
        };
        assert!(p.release_gate(&release(), None).allowed());
        for mutate in [
            (|v: &mut Release| v.revisions.clear()) as fn(&mut Release),
            |v| v.revisions.push("c".into()),
            |v| v.smoke_passed = false,
            |v| v.rollback_ref.clear(),
            |v| v.artifact_sha256.clear(),
            |v| v.artifact_revision = "old".into(),
        ] {
            let mut r = release();
            mutate(&mut r);
            assert_eq!(p.release_gate(&r, None).status, Status::Blocked);
        }
    }

    #[test]
    fn operator_cannot_override_disabled_actions() {
        let p = Policy {
            merge: Mode::Deny,
            production: Mode::Deny,
            ..Default::default()
        };
        let id = p.merge_gate(&change(), None).candidate_id;
        assert_eq!(p.merge_gate(&change(), Some(&id)).status, Status::Blocked);
        let id = p.release_gate(&release(), None).candidate_id;
        assert_eq!(
            p.release_gate(&release(), Some(&id)).status,
            Status::Blocked
        );
    }
}
