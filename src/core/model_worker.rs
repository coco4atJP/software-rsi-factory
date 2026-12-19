//! Bounded typed JSON transport for trusted operator-selected subprocess adapters.
use super::read_json;
use anyhow::{Context, Result, ensure};
use serde::Serialize;
use std::{
    io::{Read, Seek, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    time::Duration,
};
use wait_timeout::ChildExt;

pub(crate) const MAX_REQUEST_BYTES: usize = 4096;

pub(crate) struct Worker {
    path: PathBuf,
    pub(crate) model_config: Option<PathBuf>,
}

impl Worker {
    pub(crate) fn new(path: &Path) -> Result<Self> {
        let path = path
            .canonicalize()
            .context("resolve operator worker executable")?;
        ensure!(path.is_file(), "worker is not an executable file");
        Ok(Self {
            path,
            model_config: None,
        })
    }

    pub(crate) fn with_model_config(mut self, path: Option<&Path>) -> Result<Self> {
        if let Some(path) = path {
            let path = path.canonicalize().context("locate model configuration")?;
            ensure!(path.is_file(), "model configuration must be a regular file");
            self.model_config = Some(path);
        }
        Ok(self)
    }

    pub(crate) fn call_bounded<I: Serialize, O: serde::de::DeserializeOwned>(
        &self,
        request: &I,
        deadline: Duration,
    ) -> Result<O> {
        self.transport(request, deadline, MAX_REQUEST_BYTES, 4096, &[])
    }

    // Local code transformation has a larger typed payload than the model adapters.
    pub(crate) fn scoring<I: Serialize, O: serde::de::DeserializeOwned>(
        &self,
        request: &I,
        rustc: &Path,
        node: &Path,
    ) -> Result<O> {
        self.transport(
            request,
            Duration::from_secs(15),
            65536,
            8192,
            &[("RUSTC", rustc), ("NODE", node)],
        )
    }

    pub(crate) fn propose_source<I: Serialize, O: serde::de::DeserializeOwned>(
        &self,
        request: &I,
    ) -> Result<O> {
        self.transport(request, Duration::from_secs(55), 16384, 8192, &[])
    }

    pub(crate) fn transport<I: Serialize, O: serde::de::DeserializeOwned>(
        &self,
        request: &I,
        deadline: Duration,
        input_limit: usize,
        output_limit: u64,
        environment: &[(&str, &Path)],
    ) -> Result<O> {
        let mut payload = serde_json::to_vec(request)?;
        payload.push(b'\n');
        ensure!(
            payload.len() <= input_limit,
            "worker request exceeds size limit"
        );
        let mut input = tempfile::tempfile()?;
        input.write_all(&payload)?;
        input.rewind()?;
        let cwd = tempfile::tempdir()?;
        let mut out = tempfile::tempfile()?;
        let mut cmd = Command::new(&self.path);
        cmd.current_dir(cwd.path())
            .env_clear()
            .env("PATH", "/usr/local/bin:/usr/bin:/bin")
            .env("HOME", cwd.path())
            .stdin(Stdio::from(input))
            .stdout(out.try_clone()?)
            .stderr(Stdio::null());
        cmd.envs(environment.iter().copied());
        if let Some(path) = &self.model_config {
            cmd.env("FACTORY_MODEL_CONFIG", path);
        }
        let mut child = cmd.spawn().context("start operator worker")?;
        let result = (|| -> Result<()> {
            let Some(status) = child.wait_timeout(deadline)? else {
                anyhow::bail!("worker timed out");
            };
            if !status.success() && self.model_config.is_some() {
                anyhow::bail!(
                    "{}",
                    match status.code() {
                        Some(20) => "invalid model configuration or credential file",
                        Some(21) =>
                            "model request failed (endpoint, credentials, quota, or timeout)",
                        Some(22) => "model returned an invalid proposal",
                        _ => "configured model worker exited unsuccessfully",
                    }
                );
            }
            ensure!(status.success(), "worker exited unsuccessfully");
            Ok(())
        })();
        if result.is_err() {
            let _ = child.kill();
            let _ = child.wait();
        }
        result?;
        out.rewind()?;
        read_json(out.take(output_limit + 1), output_limit).context("invalid worker reply")
    }
}
