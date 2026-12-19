//! A generated Rust module runs as a guest, never as part of the controller.
//! All effects are interpreted here. No guest bytes enter a command line, a
//! monitor prompt, a permission check or a path to a program.
use super::*;
use crate::core::{delivery, delivery::Hooks, governance::JsonObject, runtime_granted};
mod evolution;
mod synthesis;
pub(super) use evolution::{evolve, retire};
pub(super) use synthesis::observe_flags;

const SLOT: &str = "swarm/runtime.rs";
const BASE: &str = include_str!("../../../swarm/runtime.rs");

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Settings {
    pub(super) audit_permit: PathBuf,
    worker: PathBuf,
    rustc: PathBuf,
    node: PathBuf,
    routes: Vec<String>,
    scan: Option<String>,
    decision: Option<Model>,
    pi: Option<Model>,
    proposal: Option<PathBuf>,
    model: Option<Model>,
    #[serde(default)]
    brief: String,
    #[serde(default)]
    learn_json: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Output {
    scores: Vec<i32>,
    wasm_sha256: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Advice {
    attention: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Patch {
    patch: String,
}

pub(super) struct Program {
    digest: String,
    source: String,
    wasm: String,
    contract: String,
}

fn file(path: &Path, limit: u64) -> Result<String> {
    use std::io::Read;
    ensure!(
        path.symlink_metadata()?.is_file(),
        "expected regular runtime file"
    );
    let mut data = String::new();
    fs::File::open(path)?
        .take(limit + 1)
        .read_to_string(&mut data)?;
    ensure!(data.len() <= limit as usize, "oversized runtime file");
    Ok(data)
}

type Row<'a> = (u8, u8, u8, i8, &'a str);

impl Settings {
    pub(super) fn resolve(&mut self, base: &Path, routes: &[Route]) -> Result<()> {
        ensure!(
            !(self.model.is_some() && self.proposal.is_some())
                && (!self.learn_json
                    || (self.model.is_none() && self.proposal.is_none() && self.routes.len() == 1))
                && self.brief.len() <= 2048
                && !self.routes.is_empty()
                && self.routes.iter().collect::<BTreeSet<_>>().len() == self.routes.len()
                && self
                    .routes
                    .iter()
                    .all(|k| routes.iter().any(|r| r.key() == *k))
                && self.scan.as_ref().is_none_or(|s| self.routes.contains(s)),
            "invalid runtime scope"
        );
        ensure!(
            !self.audit_permit.as_os_str().is_empty(),
            "missing runtime audit permit path"
        );
        for path in [
            &mut self.audit_permit,
            &mut self.worker,
            &mut self.node,
            &mut self.rustc,
        ] {
            *path = base.join(&*path);
        }
        for m in [&mut self.model, &mut self.pi, &mut self.decision]
            .into_iter()
            .flatten()
        {
            m.config = base.join(&m.config);
            m.worker = base.join(&m.worker);
        }
        if let Some(p) = &mut self.proposal {
            *p = base.join(&*p);
        }
        Ok(())
    }

    fn run(&self, source: &str, cases: &[Row<'_>]) -> Result<Output> {
        self.run_pinned(source, cases, None)
    }

    fn run_pinned(
        &self,
        source: &str,
        cases: &[Row<'_>],
        expected: Option<&str>,
    ) -> Result<Output> {
        ensure!(
            source.is_ascii() && (1..=8192).contains(&source.len()),
            "invalid runtime size"
        );
        let mut request = json!({"source":source,"cases":cases});
        if let Some(digest) = expected {
            request["expected_wasm_sha256"] = json!(digest);
        }
        let JsonObject(out): JsonObject<Output> = Worker::new(&self.worker)?.transport(
            &request,
            Duration::from_secs(15),
            1 << 20,
            8192,
            &[("RUSTC", &self.rustc), ("NODE", &self.node)],
        )?;
        ensure!(
            out.scores.len() == cases.len()
                && out.wasm_sha256.len() == 64
                && out.wasm_sha256.bytes().all(|c| c.is_ascii_hexdigit()),
            "invalid compiler result"
        );
        Ok(out)
    }

    fn valid(&self, point: u8, action: i32) -> bool {
        action == 0
            || (point != 0 && action == 1)
            || (point == 0 && self.pi.is_some() && action == 3)
    }

    // Bind real file identities, enabled ports and the delivery manifests.
    // Transitive toolchain dependencies belong to the read-only installation.
    fn contract(&self, cfg: &Config) -> Result<String> {
        let runner = self.worker.with_extension("mjs");
        let mut files = vec![&self.worker, &runner];
        // The Pi catalog names the recipient of product text. Repointing
        // that catalog is a scope change even if pi.json is unchanged.
        let catalog;
        if let Some(pi) = &self.pi {
            let config: Value = read_json(fs::File::open(&pi.config)?, 65536)?;
            catalog = pi
                .config
                .parent()
                .context("missing Pi config directory")?
                .join(
                    config["pi_agent_dir"]
                        .as_str()
                        .context("missing Pi profile")?,
                )
                .join("models.json");
            files.push(&catalog);
        }
        for port in [&self.decision, &self.pi].into_iter().flatten() {
            files.extend([&port.worker, &port.config]);
        }
        let routes: Vec<_> = cfg
            .routes
            .iter()
            .filter(|r| self.routes.contains(&r.key()))
            .collect();
        for r in &routes {
            files.push(&r.delivery);
        }
        let bytes = files
            .into_iter()
            .map(|p| Ok((p.canonicalize()?, sha(file(p, 1 << 20)?.as_bytes()))))
            .collect::<Result<Vec<_>>>()?;
        Ok(sha(&serde_json::to_vec(&(
            "hooks-v1",
            &routes,
            &self.scan,
            self.decision.is_some(),
            self.pi.is_some(),
            &self.rustc,
            &self.node,
            &self.audit_permit,
            &bytes,
        ))?))
    }
}

/// Recomputed by both the dispatcher and a separate read-only auditor.
/// The independent grant names the digest, not a row or a version number.
pub fn runtime_digest(previous: &str, source: &str, evidence: &str, a: &Value) -> Result<String> {
    Ok(sha(&serde_json::to_vec(&(
        "runtime-v1",
        SLOT,
        &a["product"],
        &a["contract"],
        &a["parent"],
        previous,
        source,
        evidence,
        &a["suite"],
        &a["wasm_sha256"],
        &a["base_wasm_sha256"],
        &a["fixed"],
        &a["regressions"],
    ))?))
}

/// Recovery during an audit halt can only retire an existing revoked
/// runtime. The controller never starts a guest, model or product while paused.
pub(super) fn retire_revoked(c: &mut Connection, cfg: &Config) -> Result<Value> {
    let path = cfg.control.join("rollback");
    if !path.try_exists()? {
        return Ok(Value::Null);
    }
    let data = file(&path, 128)?;
    let digest = data.trim();
    let retiring:bool=c.query_row(
        "SELECT EXISTS(SELECT 1 FROM cycle_changes WHERE target='runtime' AND slot=? AND status='allow' AND digest=?)",
        params![SLOT,digest],|r|r.get(0))?;
    if !retiring || runtime_granted(&cfg.control, digest)? {
        return Ok(Value::Null);
    }
    learn::rollback(c, cfg, digest, false)
}

pub(super) fn load(c: &Connection, cfg: &Config) -> Result<Option<Program>> {
    let source = learn::active(c, "runtime", SLOT, BASE)?;
    let live: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM cycle_changes WHERE target='runtime' AND status='allow')",
        [],
        |r| r.get(0),
    )?;
    if !live {
        ensure!(source == BASE, "runtime source without active revision");
        return Ok(None);
    }
    let s = cfg
        .factory_runtime
        .as_ref()
        .context("active runtime needs configuration or rollback")?;
    let digest = learn::current(c, "runtime", SLOT)?;
    let (previous,evidence,raw):(String,String,String)=c.query_row(
        "SELECT previous,evidence,assessment FROM cycle_changes WHERE digest=? AND reason='operator-approved'",
        [&digest],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?;
    let a: Value = serde_json::from_str(&raw)?;
    let contract = s.contract(cfg)?;
    ensure!(
        a["contract"] == contract
            && a["product"] == cfg.product
            && a["digest"] == digest
            && runtime_digest(&previous, &source, &evidence, &a)? == digest
            && runtime_granted(&cfg.control, &digest)?,
        "runtime grant, configuration or source mismatch"
    );
    Ok(Some(Program {
        digest,
        source,
        contract,
        wasm: a["wasm_sha256"]
            .as_str()
            .context("missing runtime hash")?
            .to_owned(),
    }))
}

pub(super) struct Trial<'a> {
    cfg: &'a Config,
    s: &'a Settings,
    program: &'a Program,
    attempt: u8,
    prior: u8,
    trace: Vec<Value>,
    pub(super) trapped: bool,
}

impl<'a> Trial<'a> {
    pub(super) fn new(cfg: &'a Config, route: &Route, attempt: usize, prior: u8) -> Option<Self> {
        let s = cfg.factory_runtime.as_ref()?;
        if !s.routes.contains(&route.key()) {
            return None;
        }
        Some(Self {
            cfg,
            s,
            program: cfg.program.as_ref()?,
            attempt: attempt as u8,
            prior,
            trace: vec![],
            trapped: false,
        })
    }

    pub(super) fn trace(&self) -> Value {
        json!({"digest":self.program.digest,"steps":self.trace})
    }

    fn step(&mut self, point: u8, data: &str) -> Result<i32> {
        self.check_grant()?;
        ensure!(data.len() <= 65536, "runtime input exceeds 64 KiB");
        let mut advice = -1;
        let action = loop {
            let row = [(point, self.attempt, self.prior, advice, data)];
            let result = self
                .s
                .run_pinned(&self.program.source, &row, Some(&self.program.wasm));
            let Ok(out) = result else {
                // A compiler outage must never silently remove a guard.
                self.check_grant()?;
                self.s.run(BASE, &row)?;
                self.trapped = true;
                anyhow::bail!("runtime trapped");
            };
            ensure!(
                out.wasm_sha256 == self.program.wasm,
                "runtime binary changed"
            );
            self.check_grant()?;
            let action = out.scores[0];
            if self.s.valid(point, action) {
                break action;
            }
            if action != 2 || advice != -1 || self.s.decision.is_none() {
                self.trapped = true;
                anyhow::bail!("invalid runtime transition");
            }
            let m = self
                .s
                .decision
                .as_ref()
                .context("unavailable runtime port")?;
            let JsonObject(answer):JsonObject<Advice>=Worker::new(&m.worker)?
                .with_model_config(Some(&m.config))?.call_bounded(
                    &json!({"role":"runtime-decision","point":point,"attempt":self.attempt,"prior":self.prior,"bytes":data.len()}),
                    Duration::from_secs(10))?;
            self.check_grant()?;
            advice = i8::from(answer.attention);
        };
        self.trace
            .push(json!({"point":point,"action":action,"advice":advice}));
        Ok(action)
    }
}

impl Hooks for Trial<'_> {
    fn digest(&self) -> &str {
        &self.program.digest
    }

    fn check_grant(&self) -> Result<()> {
        ensure!(
            self.cfg.permitted()?
                && runtime_granted(&self.cfg.control, self.digest())?
                && self.program.contract == self.s.contract(self.cfg)?,
            "runtime access suspended"
        );
        Ok(())
    }

    fn propose(&mut self, request: &Value) -> Result<Option<Vec<u8>>> {
        let paths: Vec<String> = serde_json::from_value(request["paths"].clone())?;
        if self.step(0, &paths.join("\n"))? == 0 {
            return Ok(None);
        }
        let pi = self.s.pi.as_ref().context("missing Pi adapter")?;
        let JsonObject(patch): JsonObject<Patch> = Worker::new(&pi.worker)?
            .with_model_config(Some(&pi.config))?
            .transport(request, Duration::from_secs(55), 1 << 20, 1 << 18, &[])?;
        self.check_grant()?;
        Ok(Some(serde_json::to_vec(&patch)?))
    }

    fn veto(&mut self, point: u8, diff: &str) -> Result<bool> {
        Ok(self.step(point, diff)? == 1)
    }
}

pub(super) fn scan(
    c: &mut Connection,
    cfg: &mut Config,
    reverted: &mut Value,
) -> Result<Option<Value>> {
    let Some(key) = cfg.factory_runtime.as_ref().and_then(|s| s.scan.as_ref()) else {
        return Ok(None);
    };
    let r = cfg
        .routes
        .iter()
        .find(|r| r.key() == *key)
        .context("unknown scan route")?;
    let Some(mut trial) = Trial::new(cfg, r, 0, 0) else {
        return Ok(None);
    };
    trial.check_grant()?;
    let data = delivery::snapshot(&r.delivery, &cfg.product)?;
    let (ticket, owner) = board::service(c, cfg, Some(("runtime/scan", &r.area, &r.code)))?;
    let failed = match trial.step(3, &data) {
        Ok(action) => action == 1,
        Err(e) => {
            board::finish(c, &ticket, false, &json!({"outcome":"unavailable"}))?;
            if !trial.trapped {
                return Err(e);
            }
            trial.check_grant()?;
            *reverted = learn::rollback(c, cfg, trial.digest(), true)?;
            cfg.program = load(c, cfg)?;
            return Ok(Some(json!({"probe":"runtime/scan","state":"quarantined"})));
        }
    };
    let tx = c.transaction()?;
    let prior: bool = tx
        .query_row(
            "SELECT failed FROM cycle_runtime_scan WHERE route=?",
            [key],
            |r| r.get(0),
        )
        .optional()?
        .unwrap_or(false);
    let mut result = None;
    if failed && (!prior || learn::delivered_since_finding(&tx, &r.area, &r.code, "runtime/scan")?)
    {
        let event = Event {
            event_id: format!("runtime-{}", uuid::Uuid::new_v4()),
            source: "agent-tester".into(),
            area: r.area.clone(),
            code: r.code.clone(),
        };
        put(&tx, &event)?;
        record(
            &tx,
            "probe",
            &r.area,
            &r.code,
            &event.event_id,
            &json!({"probe":"runtime/scan","persona":owner,"runtime":trial.trace()}),
        )?;
        board::handoff(&tx, &ticket, "probe", &json!(r.code))?;
        result = Some(json!({"probe":"runtime/scan","event":event.event_id,"state":"finding"}));
    }
    tx.execute(
        "INSERT OR REPLACE INTO cycle_runtime_scan VALUES(?,?)",
        params![key, failed],
    )?;
    board::finish(
        &tx,
        &ticket,
        false,
        &json!({"finding":failed,"runtime":trial.trace()}),
    )?;
    cfg.refresh(&tx)?;
    tx.commit()?;
    Ok(result)
}
