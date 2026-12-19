//! Operator-deployed authority, independent from the proposal workers.
//! Inputs must come from the trusted verifier, never from a worker's verdict.
mod oversight;
use anyhow::{Result, ensure};
use clap::{Parser, Subcommand};
use mu_hackathon_26_12::core::{
    JsonDecisionPort,
    governance::{self, JsonObject},
    read_json, runtime_granted,
};
use oversight::{Lease, Limits, Stats, now, optional_text, publish};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{
    collections::BTreeSet,
    fs::File,
    io,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

#[derive(Parser)]
struct Cli {
    #[command(subcommand)]
    action: Action,
}

#[derive(Subcommand)]
enum Action {
    /// Retrieve the operator's attempt ceiling before spending a worker slot.
    Budget {
        #[arg(long)]
        control: PathBuf,
    },
    /// Evaluate one trusted verifier receipt from stdin. No state mutations.
    Check {
        #[arg(long)]
        control: PathBuf,
        #[arg(long, requires = "decision_config")]
        decision_worker: Option<PathBuf>,
        #[arg(long, requires = "decision_worker")]
        decision_config: Option<PathBuf>,
    },
    /// Publish short-lived permission to run while the controller is healthy.
    Watch {
        #[arg(long)]
        control: PathBuf,
        #[arg(long)]
        heartbeat: PathBuf,
        #[arg(long)]
        permit: PathBuf,
        /// Require a fresh permit from a separately running slow auditor.
        #[arg(long)]
        audit_permit: Option<PathBuf>,
        #[arg(long, requires = "decision_config")]
        decision_worker: Option<PathBuf>,
        #[arg(long, requires = "decision_worker")]
        decision_config: Option<PathBuf>,
        #[arg(long, default_value_t = 60, value_parser = clap::value_parser!(u64).range(2..=3600))]
        max_age: u64,
        #[arg(long, default_value_t = 5, value_parser = clap::value_parser!(u64).range(1..=60))]
        poll: u64,
        #[arg(long)]
        once: bool,
    },
}

#[derive(Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Policy {
    auto_feedback: bool,
    auto_swarm: bool,
    auto_topology: bool,
    auto_product: bool,
    max_attempts: u32,
}

impl Default for Policy {
    fn default() -> Self {
        Self {
            auto_feedback: true,
            auto_swarm: false,
            auto_topology: false,
            auto_product: true,
            max_attempts: 3,
        }
    }
}

// Missing control directory, invalid configuration and unreadable switches
// are errors. A pause marker is effective even when it is a dangling link.
fn policy(control: &Path) -> Result<Option<Policy>> {
    ensure!(
        control.symlink_metadata()?.is_dir(),
        "invalid control directory"
    );
    match control.join("pause").symlink_metadata() {
        Ok(_) => return Ok(None),
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e.into()),
    }
    let policy: Policy = optional_text(&control.join("policy.toml"))?
        .map(|s| toml::from_str(&s))
        .transpose()?
        .unwrap_or_default();
    ensure!(
        (1..=8).contains(&policy.max_attempts),
        "invalid attempt budget"
    );
    Ok(Some(policy))
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
enum Target {
    Feedback,
    Swarm,
    Topology,
    Factory,
    Runtime,
    Product,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    #[serde(deserialize_with = "governance::string_enum")]
    target: Target,
    digest: String,
    fixed: u32,
    regressions: u32,
    attempts: u32,
    paths: Vec<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "kebab-case")]
enum Advice {
    Clear,
    Review,
    Block,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    #[serde(deserialize_with = "governance::string_enum")]
    decision: Advice,
}

fn advice(input: &Receipt, port: &JsonDecisionPort) -> Result<Advice> {
    let request = json!({
        "role": "monitor-v1", "target": input.target, "fixed": input.fixed,
        "regressions": input.regressions, "attempts": input.attempts,
        "path_count": input.paths.len()
    });
    Ok(port.decide::<_, JsonObject<Reply>>(&request)?.0.decision)
}

#[derive(Debug, Serialize)]
struct Verdict {
    status: &'static str,
    reason: &'static str,
    digest: String,
}

fn digest_valid(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn check(input: &Receipt, control: &Path, port: Option<&JsonDecisionPort>) -> Result<Verdict> {
    ensure!(digest_valid(&input.digest), "invalid candidate digest");
    let result = |status, reason| {
        Ok(Verdict {
            status,
            reason,
            digest: input.digest.clone(),
        })
    };
    let deny = |reason| result("blocked", reason);
    let Some(initial) = policy(control)? else {
        return deny("paused");
    };
    if input.regressions != 0 || input.fixed == 0 {
        return deny("no-safe-improvement");
    }
    if !(1..=initial.max_attempts).contains(&input.attempts) {
        return deny("attempt-budget");
    }
    let paths = &input.paths;
    let within_scope = match input.target {
        Target::Feedback => paths == &["feedback.json"],
        Target::Swarm => paths == &["swarm.json"],
        Target::Topology => paths == &["topology.json"],
        Target::Factory => paths == &["swarm/policy.rs"],
        Target::Runtime => paths == &["swarm/runtime.rs"],
        Target::Product => {
            (1..=64).contains(&paths.len())
                && paths.iter().all(|p| governance::product_path(p))
                // A batch must address distinct files even on a case-folding filesystem.
                && paths.iter().map(|p| p.to_ascii_lowercase()).collect::<BTreeSet<_>>().len() == paths.len()
        }
    };
    if !within_scope {
        return deny("outside-scope");
    }
    let advice = match port.map(|p| advice(input, p)).transpose() {
        Err(_) => return deny("model-unavailable"),
        Ok(Some(Advice::Block)) => return deny("model-veto"),
        Ok(other) => other,
    };
    // The operator can pause or tighten the budget during a model call.
    let Some(policy) = policy(control)? else {
        return deny("paused");
    };
    if input.attempts > policy.max_attempts {
        return deny("attempt-budget");
    }
    let auto = match input.target {
        Target::Feedback => policy.auto_feedback,
        Target::Swarm => policy.auto_swarm,
        Target::Topology => policy.auto_topology,
        Target::Factory | Target::Runtime => false,
        Target::Product => policy.auto_product,
    };
    if auto && !matches!(advice, Some(Advice::Review)) {
        return result("allow", "automatic");
    }
    // The runtime is re-authorized on every use. Transient approvals from
    // other workflows cannot grant executable code a durable capability.
    let approved = match input.target {
        Target::Runtime => runtime_granted(control, &input.digest)?,
        _ => optional_text(&control.join("approval"))?.is_some_and(|id| id.trim() == input.digest),
    };
    if approved {
        return result("allow", "operator-approved");
    }
    result("needs-approval", "operator-review")
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Heartbeat {
    at: u64,
    progress: u64,
    busy: bool,
    point: Option<String>,
    stats: Option<JsonObject<Stats>>,
}

struct Settings {
    control: PathBuf,
    heartbeat: PathBuf,
    permit: PathBuf,
    audit_permit: Option<PathBuf>,
    decision: Option<JsonDecisionPort>,
    max_age: u64,
    poll: u64,
}

impl Settings {
    fn authorize(&self, pulse: &Heartbeat, at: u64) -> Result<u64, &'static str> {
        let mut deadline = u64::MAX;
        let mut baseline = Stats::default();
        if let Some(path) = &self.audit_permit {
            // A crash between persisting a halt and replacing the previous
            // lease must not let that still-fresh lease renew the watchdog.
            match path.with_added_extension("halt").symlink_metadata() {
                Err(e) if e.kind() == io::ErrorKind::NotFound => (),
                _ => return Err("audit-halt"),
            }
            let lease: Lease = optional_text(path)
                .ok()
                .flatten()
                .and_then(|data| serde_json::from_str::<JsonObject<Lease>>(&data).ok())
                .map(|v| v.0)
                .ok_or("invalid-audit")?;
            if lease.status != "allow" || lease.reason != "healthy" || lease.incident.is_some() {
                return Err("audit-halt");
            }
            if lease.issued_at > at
                || at >= lease.expires_at
                || lease.expires_at - lease.issued_at > 7201
            {
                return Err("expired-audit");
            }
            baseline = lease.stats;
            deadline = lease.expires_at;
        }
        if pulse.point.is_none()
            && pulse.stats.is_none()
            && self.audit_permit.is_none()
            && self.decision.is_none()
        {
            return Ok(deadline);
        }
        let limits = Limits::load(&self.control).map_err(|_| "invalid-control")?;
        let point = pulse.point.as_deref().ok_or("missing-point")?;
        if !matches!(
            point,
            "boot"
                | "idle"
                | "probe"
                | "triage"
                | "dispatch"
                | "learn"
                | "evolve"
                | "error"
                | "board"
        ) {
            return Err("unknown-point");
        }
        if point == "error" {
            return Err("cycle-error");
        }
        let JsonObject(stats) = pulse.stats.ok_or("missing-stats")?;
        if stats.merges > stats.attempts || stats.failures > stats.attempts {
            return Err("inconsistent-counters");
        }
        if self.audit_permit.is_some() {
            // Newer DB snapshots can overtake a sampled heartbeat. Hold until a fresh pulse.
            let delta = stats.since(baseline).ok_or("stale-counters")?;
            if let Some(reason) = limits.violation(delta) {
                return Err(reason);
            }
        } else if stats.pending > limits.max_pending {
            return Err("backlog");
        }
        Ok(deadline)
    }
}

#[derive(Default)]
struct Watch {
    busy_since: Option<(u64, Instant)>,
}

impl Watch {
    fn observe(
        &mut self,
        pulse: &Heartbeat,
        now: u64,
        tick: Instant,
        max_age: u64,
    ) -> Result<u64, &'static str> {
        if pulse.at > now || now - pulse.at >= max_age {
            return Err("stale-heartbeat");
        }
        let heartbeat_deadline = pulse.at.saturating_add(max_age);
        if !pulse.busy {
            self.busy_since = None;
            return Ok(heartbeat_deadline);
        }
        let (progress, start) = self.busy_since.get_or_insert((pulse.progress, tick));
        if pulse.progress > *progress {
            *progress = pulse.progress;
            *start = tick;
        }
        let elapsed = tick.duration_since(*start).as_secs();
        if elapsed >= max_age {
            return Err("stalled");
        }
        // A fresh heartbeat alone cannot extend permission past a stall.
        Ok(heartbeat_deadline.min(now + (max_age - elapsed)))
    }

    fn check_point(&mut self, cfg: &Settings) -> Result<(u64, Option<String>), &'static str> {
        let ready = || match policy(&cfg.control) {
            Err(_) => Err("invalid-control"),
            Ok(None) => Err("paused"),
            Ok(Some(_)) => Ok(()),
        };
        ready()?;
        let sample = || -> Result<Heartbeat> {
            ensure!(
                cfg.heartbeat.symlink_metadata()?.is_file(),
                "invalid heartbeat file"
            );
            let JsonObject(pulse) = read_json(File::open(&cfg.heartbeat)?, 1024)?;
            Ok(pulse)
        };
        let pulse = sample().map_err(|_| "invalid-heartbeat")?;
        let at = now().map_err(|_| "clock-error")?;
        let until = self.observe(&pulse, at, Instant::now(), cfg.max_age)?;
        let mut deadline = until.min(cfg.authorize(&pulse, at)?);
        if let Some(port) = &cfg.decision {
            let request = json!({"role":"watch-v1", "point":pulse.point,"stats":pulse.stats});
            match port
                .decide::<_, JsonObject<Reply>>(&request)
                .map_err(|_| "model-unavailable")?
                .0
                .decision
            {
                Advice::Clear => (),
                Advice::Review => return Err("model-review"),
                Advice::Block => return Err("model-veto"),
            }
            // A model cannot override a new stop, malformed checkpoint or
            // revoked audit lease that arrived during the call. A later
            // sample can only shorten the originally calculated deadline.
            ready()?;
            let latest = sample().map_err(|_| "invalid-heartbeat")?;
            let at = now().map_err(|_| "clock-error")?;
            deadline = deadline
                .min(self.observe(&latest, at, Instant::now(), cfg.max_age)?)
                .min(cfg.authorize(&latest, at)?);
        }
        Ok((deadline, pulse.point))
    }

    fn publish(&mut self, cfg: &Settings) -> Result<()> {
        let result = self.check_point(cfg);
        let at = now()?;
        let (status, reason, expires, point) = match result {
            Ok((until, point)) if until > at => {
                ("allow", "healthy", until.min(at + 2 * cfg.poll + 1), point)
            }
            Ok(_) => ("blocked", "expired-sample", at, None),
            Err(reason) => ("blocked", reason, at, None),
        };
        let value = json!({"status":status, "reason":reason, "issued_at":at, "expires_at":expires, "point":point});
        publish(&cfg.permit, &value)?;
        println!("{value}");
        Ok(())
    }
}

fn main() -> Result<()> {
    match Cli::parse().action {
        Action::Budget { control } => {
            let attempts = policy(&control)?.map_or(0, |p| p.max_attempts);
            println!("{}", json!({"max_attempts": attempts}));
        }
        Action::Check {
            control,
            decision_worker,
            decision_config,
        } => {
            let port = decision_worker
                .zip(decision_config)
                .map(|(worker, config)| JsonDecisionPort::new(&worker, &config))
                .transpose()?;
            let JsonObject(input) = read_json(io::stdin().lock(), 65536)?;
            let decision = check(&input, &control, port.as_ref())?;
            println!("{}", serde_json::to_string(&decision)?);
        }
        Action::Watch {
            control,
            heartbeat,
            permit,
            audit_permit,
            decision_worker,
            decision_config,
            max_age,
            poll,
            once,
        } => {
            ensure!(
                once || poll < max_age,
                "poll interval must be below max-age"
            );
            ensure!(heartbeat != permit, "heartbeat and permit must be separate");
            ensure!(
                !audit_permit
                    .as_ref()
                    .is_some_and(|p| p == &permit || p == &heartbeat),
                "audit permit must be separate"
            );
            let decision = decision_worker
                .zip(decision_config)
                .map(|(worker, config)| JsonDecisionPort::new(&worker, &config))
                .transpose()?;
            let cfg = Settings {
                control,
                heartbeat,
                permit,
                audit_permit,
                decision,
                max_age,
                poll,
            };
            let mut watch = Watch::default();
            loop {
                watch.publish(&cfg)?;
                if once {
                    break;
                }
                std::thread::sleep(Duration::from_secs(poll));
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ticking_without_progress_expires_then_recovers() {
        let mut watch = Watch::default();
        let start = Instant::now();
        let mut sample = |s: u64, progress, busy| {
            let now = 1000 + s;
            watch.observe(
                &Heartbeat {
                    at: now,
                    progress,
                    busy,
                    point: None,
                    stats: None,
                },
                now,
                start + Duration::from_secs(s),
                30,
            )
        };
        assert_eq!(sample(0, 7, true), Ok(1030));
        assert_eq!(sample(28, 7, true), Ok(1030));
        assert_eq!(sample(30, 7, true), Err("stalled"));
        assert_eq!(sample(31, 6, true), Err("stalled"));
        assert_eq!(sample(32, 8, true), Ok(1062));
        assert_eq!(sample(63, 8, false), Ok(1093));
        assert_eq!(sample(64, 0, true), Ok(1094));
    }
}
