//! Only the controller constructs receipts. Neither an agent nor a product
//! selects the monitor, its control files, its evaluation set or its budget.
use super::*;
use crate::core::governance::JsonObject;
use std::{
    fs::File,
    io::{Seek, Write},
    process::{Command, Stdio},
};
use wait_timeout::ChildExt;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Watch {
    pub heartbeat: PathBuf,
    pub permit: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Permit {
    reason: String,
    point: Option<String>,
    status: String,
    issued_at: i64,
    expires_at: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AuditPermit {
    status: String,
    reason: String,
    issued_at: i64,
    expires_at: i64,
    incident: Value,
    stats: Value,
}

fn audit_permitted(path: &Path, at: i64) -> bool {
    if !path.symlink_metadata().is_ok_and(|m| m.is_file()) {
        return false;
    }
    let permit = File::open(path)
        .map_err(anyhow::Error::from)
        .and_then(|f| read_json::<JsonObject<AuditPermit>>(f, 1024));
    permit.is_ok_and(|JsonObject(p)| {
        p.status == "allow"
            && p.reason == "healthy"
            && p.incident.is_null()
            && p.stats.is_object()
            && (0..=at).contains(&p.issued_at)
            && at < p.expires_at
            && p.expires_at - p.issued_at <= 121
    })
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Verdict {
    pub status: String,
    pub reason: String,
    pub digest: String,
}

impl Config {
    pub(super) fn checkpoint(
        &self,
        c: &Connection,
        progress: u64,
        point: &'static str,
    ) -> Result<()> {
        self.heartbeat(c, progress, true, point)?;
        ensure!(self.permitted()?, "checkpoint {point}: permission revoked");
        summary(c, "running", point, true)?;
        Ok(())
    }

    // Make new counters visible before the auditor can observe a committed
    // write. Reusing the progress number does not reset the stall watchdog.
    pub(super) fn refresh(&self, c: &Connection) -> Result<()> {
        let (progress, busy, point) = self.pulse.get();
        self.heartbeat(c, progress, busy, point)
    }

    pub(super) fn heartbeat(
        &self,
        c: &Connection,
        progress: u64,
        busy: bool,
        point: &'static str,
    ) -> Result<()> {
        self.pulse.set((progress, busy, point));
        if let Some(w) = &self.watch {
            let mut file =
                tempfile::NamedTempFile::new_in(w.heartbeat.parent().context("heartbeat parent")?)?;
            writeln!(
                file,
                "{}",
                json!({"at":now(),"progress":progress,"busy":busy,"point":point,"stats":stats(c)?})
            )?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                file.as_file()
                    .set_permissions(fs::Permissions::from_mode(0o640))?;
            }
            file.persist(&w.heartbeat)?;
        }
        Ok(())
    }

    pub(super) fn permitted(&self) -> Result<bool> {
        ensure!(
            self.control.symlink_metadata()?.is_dir(),
            "missing monitor control directory"
        );
        match self.control.join("pause").symlink_metadata() {
            Ok(_) => return Ok(false),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(e.into()),
        }
        if self
            .factory_runtime
            .as_ref()
            .is_some_and(|r| !audit_permitted(&r.audit_permit, now()))
        {
            return Ok(false);
        }
        let Some(w) = &self.watch else {
            return Ok(true);
        };
        let Ok(info) = w.permit.symlink_metadata() else {
            return Ok(false);
        };
        if !info.is_file() {
            return Ok(false);
        }
        let JsonObject(p): JsonObject<Permit> = read_json(File::open(&w.permit)?, 1024)?;
        let t = now();
        Ok(p.status == "allow"
            && p.reason == "healthy"
            && p.point.as_deref().is_none_or(|p| {
                matches!(
                    p,
                    "boot"
                        | "probe"
                        | "triage"
                        | "board"
                        | "dispatch"
                        | "learn"
                        | "evolve"
                        | "idle"
                )
            })
            && (0..=t).contains(&p.issued_at)
            && t < p.expires_at
            && p.expires_at - p.issued_at <= 121)
    }

    pub(super) fn budget(&self) -> Result<usize> {
        let result: Value = self.ask("budget", None)?;
        let n = result["max_attempts"].as_u64().context("invalid budget")?;
        ensure!((1..=8).contains(&n), "monitor paused or invalid budget");
        Ok(n as usize)
    }

    fn ask<T: serde::de::DeserializeOwned>(
        &self,
        action: &str,
        receipt: Option<&Value>,
    ) -> Result<T> {
        ensure!(self.permitted()?, "controller paused or permit expired");
        let mut cmd = Command::new(&self.monitor);
        cmd.arg(action).arg("--control").arg(&self.control);
        if receipt.is_some()
            && let Some(m) = &self.monitor_model
        {
            cmd.arg("--decision-worker")
                .arg(&m.worker)
                .arg("--decision-config")
                .arg(&m.config);
        }
        let mut input = tempfile::tempfile()?;
        serde_json::to_writer(&mut input, &receipt)?;
        input.rewind()?;
        let mut output = tempfile::tempfile()?;
        let mut child = cmd
            .env_clear()
            .env("PATH", "/usr/local/bin:/usr/bin:/bin")
            .stdin(Stdio::from(input))
            .stdout(output.try_clone()?)
            .spawn()
            .context("start independent factory-monitor")?;
        let Some(status) = child.wait_timeout(Duration::from_secs(12))? else {
            let _ = child.kill();
            let _ = child.wait();
            anyhow::bail!("monitor timeout")
        };
        ensure!(status.success(), "monitor refused receipt");
        output.rewind()?;
        read_json(output, 2048)
    }

    pub(super) fn gate(&self, receipt: &Value) -> Result<Verdict> {
        let JsonObject(result): JsonObject<Verdict> = self.ask("check", Some(receipt))?;
        ensure!(
            receipt["digest"] == result.digest
                && matches!(
                    result.status.as_str(),
                    "allow" | "blocked" | "needs-approval"
                )
                && token(&result.reason),
            "invalid monitor receipt"
        );
        ensure!(self.permitted()?, "permit revoked during check");
        Ok(result)
    }
}
