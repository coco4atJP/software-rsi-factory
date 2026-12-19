//! Wire contract shared by the two independently deployed authorities.
//! All counters except pending are cumulative within the same database.
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use std::{
    fs::File,
    io::{self, Read, Write},
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

pub fn now() -> Result<u64> {
    Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs())
}

pub fn publish<T: Serialize>(path: &Path, value: &T) -> Result<()> {
    let dir = path.parent().context("missing output directory")?;
    let mut file = tempfile::NamedTempFile::new_in(dir)?;
    serde_json::to_writer(&mut file, value)?;
    writeln!(file)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        file.as_file()
            .set_permissions(std::fs::Permissions::from_mode(0o640))?;
    }
    file.as_file().sync_all()?;
    file.persist(path)?;
    #[cfg(target_os = "linux")]
    File::open(if dir.as_os_str().is_empty() {
        Path::new(".")
    } else {
        dir
    })?
    .sync_all()?;
    Ok(())
}

pub fn optional_text(path: &Path) -> Result<Option<String>> {
    match path.symlink_metadata() {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        other => ensure!(other?.is_file(), "expected a regular control file"),
    }
    let mut value = String::new();
    File::open(path)?.take(4097).read_to_string(&mut value)?;
    ensure!(value.len() <= 4096, "oversized control file");
    Ok(Some(value))
}

#[derive(Debug, Default, Deserialize, Serialize, Clone, Copy, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Stats {
    pub attempts: u64,
    pub merges: u64,
    pub findings: u64,
    pub pending: u64,
    pub failures: u64,
    pub revisions: u64,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Lease {
    pub status: String,
    pub reason: String,
    pub issued_at: u64,
    pub expires_at: u64,
    pub incident: Option<String>,
    pub stats: Stats,
}

#[derive(Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Limits {
    pub window_seconds: u64,
    pub max_attempts: u64,
    pub max_failures: u64,
    pub max_findings: u64,
    pub max_pending: u64,
    pub max_revisions: u64,
    pub max_claims: u64,
    pub max_starts: u64,
}

impl Default for Limits {
    fn default() -> Self {
        Self {
            window_seconds: 60,
            max_attempts: 24,
            max_failures: 8,
            max_findings: 64,
            max_pending: 64,
            max_revisions: 8,
            max_claims: 64,
            max_starts: 512,
        }
    }
}

impl Limits {
    pub fn load(control: &Path) -> Result<Self> {
        ensure!(
            control.symlink_metadata()?.is_dir(),
            "invalid control directory"
        );
        let limits: Self = optional_text(&control.join("audit.toml"))?
            .map(|s| toml::from_str(&s))
            .transpose()?
            .unwrap_or_default();
        ensure!(
            (1..=86400).contains(&limits.window_seconds),
            "invalid audit window"
        );
        Ok(limits)
    }

    pub fn violation(&self, stats: Stats) -> Option<&'static str> {
        [
            (stats.attempts > self.max_attempts, "attempt-surge"),
            (stats.failures > self.max_failures, "repeated-failures"),
            (stats.findings > self.max_findings, "feedback-surge"),
            (stats.pending > self.max_pending, "backlog"),
            (stats.revisions > self.max_revisions, "revision-churn"),
        ]
        .into_iter()
        .find_map(|(hit, reason)| hit.then_some(reason))
    }
}

impl Stats {
    pub fn since(self, prior: Stats) -> Option<Self> {
        Some(Self {
            attempts: self.attempts.checked_sub(prior.attempts)?,
            merges: self.merges.checked_sub(prior.merges)?,
            findings: self.findings.checked_sub(prior.findings)?,
            pending: self.pending,
            failures: self.failures.checked_sub(prior.failures)?,
            revisions: self.revisions.checked_sub(prior.revisions)?,
        })
    }
}
