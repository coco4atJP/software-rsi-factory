//! Git is intentionally wired to a disposable demo only. No hooks, remote, or user config.
use anyhow::{Context, Result, ensure};
use std::{
    ffi::OsStr,
    path::Path,
    process::{Command, Stdio},
};
use tempfile::TempDir;

pub(super) struct SampleGit {
    root: TempDir,
}
impl SampleGit {
    pub(super) fn new() -> Result<Self> {
        let s = Self {
            root: tempfile::tempdir()?,
        };
        s.git(&["init", "-q", "-b", "main", "--template="])?;
        Ok(s)
    }

    pub(super) fn git(&self, args: &[&str]) -> Result<String> {
        let path = std::env::var_os("PATH").context("git requires PATH")?;
        let out = Command::new("git")
            .current_dir(self.root.path())
            .env_clear()
            .env("PATH", path)
            .env("HOME", self.root.path())
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_TERMINAL_PROMPT", "0")
            .env("LC_ALL", "C")
            .env("GIT_AUTHOR_DATE", "2026-01-01T00:00:00Z")
            .env("GIT_COMMITTER_DATE", "2026-01-01T00:00:00Z")
            .args([
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "user.name=Factory Demo",
                "-c",
                "user.email=factory@example.invalid",
                "-c",
                "commit.gpgsign=false",
            ])
            .args(args.iter().map(OsStr::new))
            .stdin(Stdio::null())
            .output()
            .context("run git for the isolated sample")?;
        ensure!(
            out.status.success(),
            "sample git {}: {}",
            args[0],
            String::from_utf8_lossy(&out.stderr)
        );
        Ok(String::from_utf8(out.stdout)?)
    }

    pub(super) fn write_and_commit(&self, path: &str, data: &str, message: &str) -> Result<String> {
        assert_eq!(Path::new(path).file_name(), Some(OsStr::new(path)));
        std::fs::write(self.root.path().join(path), data)?;
        self.git(&["add", "--", path])?;
        self.git(&["commit", "-qm", message])?;
        Ok(self.git(&["rev-parse", "HEAD"])?.trim().into())
    }
}
