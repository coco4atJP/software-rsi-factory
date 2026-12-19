//! Only facts derived by the controller from the verified Git diff cross the
//! model boundary. A model can raise the local risk floor, never lower it.
use super::*;
use crate::core::governance::string_enum;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Settings {
    pub decision: PathBuf,
    pub fallback: Option<PathBuf>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    #[serde(deserialize_with = "string_enum")]
    grade: Grade,
}

#[derive(serde::Serialize)]
struct Facts {
    files: usize,
    additions: usize,
    deletions: usize,
    patch_bytes: usize,
    sensitive: bool,
    ambiguous: bool,
    reviewed: bool,
}

fn sensitive(text: &str) -> bool {
    text.split(|ch: char| !ch.is_ascii_alphanumeric())
        .any(|word| {
            matches!(
                word.to_ascii_lowercase().as_str(),
                "authorization"
                    | "auth"
                    | "password"
                    | "passwords"
                    | "secret"
                    | "secrets"
                    | "credential"
                    | "credentials"
                    | "permission"
                    | "permissions"
                    | "token"
                    | "tokens"
                    | "payment"
                    | "payments"
                    | "billing"
                    | "migration"
                    | "migrations"
                    | "sudo"
                    | "delete"
                    | "drop"
                    | "truncate"
                    | "unlink"
                    | "chmod"
                    | "exec"
                    | "eval"
            )
        })
}

impl Facts {
    fn new(paths: &[String], patch: &str, reviewed: bool) -> Self {
        let mut facts = Self {
            files: paths.len(),
            additions: 0,
            deletions: 0,
            patch_bytes: patch.len(),
            sensitive: paths.iter().any(|p| sensitive(p)),
            ambiguous: false,
            reviewed,
        };
        let mut in_hunk = false;
        let mut hunks = 0;
        for line in patch.lines() {
            if line.starts_with("diff --git ") {
                in_hunk = false;
            } else if line.starts_with("@@ ") {
                if !in_hunk {
                    hunks += 1;
                }
                in_hunk = true;
            } else if in_hunk && line.starts_with(['+', '-']) {
                facts.additions += usize::from(line.starts_with('+'));
                facts.deletions += usize::from(line.starts_with('-'));
                facts.sensitive |= sensitive(line);
            }
        }
        // A binary or otherwise opaque diff is never a small textual change.
        facts.ambiguous = hunks != facts.files || facts.additions + facts.deletions == 0;
        facts
    }

    fn floor(&self) -> Grade {
        let lines = self.additions + self.deletions;
        if self.sensitive
            || self.ambiguous
            || self.files >= 4
            || lines >= 128
            || self.patch_bytes >= 16384
        {
            Grade::High
        } else if self.reviewed && self.files == 1 && lines <= 8 {
            Grade::Low
        } else {
            Grade::Medium
        }
    }
}

fn ask(exe: &Path, facts: &Facts, limit: Duration) -> Result<Grade> {
    let (ok, bytes) = invoke(exe, tempfile::tempdir()?.path(), json!(facts), limit)?;
    if !ok || bytes.len() > 1024 {
        return Err(AdapterError::InvalidOutput.into());
    }
    let JsonObject(reply): JsonObject<Reply> =
        serde_json::from_slice(&bytes).map_err(|_| AdapterError::InvalidOutput)?;
    Ok(reply.grade)
}

pub(super) fn assess(
    ports: Option<&Settings>,
    paths: &[String],
    patch: &str,
    reviewed: bool,
    head: &str,
    scope: &str,
    limit: Duration,
) -> Result<Audit> {
    let facts = Facts::new(paths, patch, reviewed);
    let floor = facts.floor();
    let (source, reported) = match ports {
        None => ("offline", floor),
        Some(ports) => match (ask(&ports.decision, &facts, limit)?, &ports.fallback) {
            (Grade::Unknown, Some(exe)) => ("fallback", ask(exe, &facts, limit)?),
            (grade, _) => ("decision", grade),
        },
    };
    // Unknown is the greatest Grade and is blocked by Policy::merge_gate.
    Ok(Audit {
        head: head.into(),
        grade: floor.max(reported),
        in_scope: true, // actual changed paths already checked against the operator allowlist
        rationale: format!(
            "{source} {}",
            json!({
                "facts":facts,"floor":floor,"reported":reported,"contract":scope
            })
        ),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn risk_floor_uses_verified_changes_not_unchanged_context() {
        let path = vec!["src/cart.py".to_string()];
        let small = "@@ -1,2 +1,2 @@\n password\n-a\n+b\n";
        assert_eq!(Facts::new(&path, small, true).floor(), Grade::Low);
        assert_eq!(Facts::new(&path, small, false).floor(), Grade::Medium);
        for diff in [
            "Binary files differ",
            "@@ -1 +1 @@\n-x\n+DROP TABLE t",
            "@@ -1 +1 @@\n-secret\n+hello",
        ] {
            assert_eq!(Facts::new(&path, diff, true).floor(), Grade::High);
        }
        assert_eq!(
            Facts::new(&["payments/data".to_string()], small, true).floor(),
            Grade::High
        );
        assert_eq!(
            Facts::new(&path, &format!("@@ -1 +1 @@\n{}", "+a\n".repeat(128)), true).floor(),
            Grade::High
        );
    }
}
