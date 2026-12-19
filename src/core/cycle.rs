//! Persistent control loop. Observations, learning and delivery share evidence,
//! but never an authority to change the evaluator or write to a deployed product.
mod authority;
mod board;
pub mod intake;
mod jobs;
mod learn;
mod runtime;
pub use runtime::runtime_digest;
mod source;
mod topology;

use super::{
    Baseline, DecisionModel, Event, RemoteTriage, db, model_worker::Worker, personas, put,
    read_json, sha, sync_with_model, token,
};
use anyhow::{Context, Result, ensure};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::BTreeSet,
    fs,
    path::{Path, PathBuf},
    time::Duration,
};

fn now() -> i64 {
    chrono::Utc::now().timestamp()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Model {
    worker: PathBuf,
    config: PathBuf,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Triage {
    worker: PathBuf,
    config: PathBuf,
    signal_map: PathBuf,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Probe {
    id: String,
    area: String,
    code: String,
    worker: PathBuf,
    #[serde(default)]
    allowed: Vec<String>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    browser: bool,
    #[serde(default)]
    steps: Vec<String>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Route {
    area: String,
    code: String,
    delivery: PathBuf,
    personas: Vec<String>,
}
impl Route {
    fn key(&self) -> String {
        format!("{}/{}", self.area, self.code)
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    product: String,
    control: PathBuf,
    #[serde(default)]
    monitor: PathBuf,
    watch: Option<authority::Watch>,
    #[serde(skip)]
    pulse: std::cell::Cell<(u64, bool, &'static str)>,
    monitor_model: Option<Model>,
    strategy_model: Option<Model>,
    #[serde(default)]
    manual_claims: bool,
    board_worker: Option<PathBuf>,
    board_config: Option<PathBuf>,
    topology: Option<topology::Settings>,
    factory_source: Option<source::Settings>,
    factory_runtime: Option<runtime::Settings>,
    #[serde(skip)]
    program: Option<runtime::Program>,
    #[serde(skip)]
    team: topology::Team,
    #[serde(skip)]
    ranks: source::Ranks,
    #[serde(skip)]
    cache: PathBuf,
    #[serde(skip)]
    agents: super::delivery::AgentPool,
    triage: Option<Triage>,
    #[serde(default)]
    probes: Vec<Probe>,
    #[serde(default)]
    routes: Vec<Route>,
}

impl Config {
    fn load(path: &Path) -> Result<Self> {
        let path = path.canonicalize()?;
        let base = path.parent().context("cycle config directory")?;
        let mut cfg: Self = read_json(fs::File::open(&path)?, 65536)?;
        ensure!(
            token(&cfg.product)
                && cfg.routes.len() <= 64
                && cfg.probes.len() <= 32
                && !(cfg.probes.is_empty() && cfg.routes.is_empty()),
            "invalid product or cycle size"
        );
        cfg.control = base.join(cfg.control);
        if let Some(path) = &mut cfg.board_config {
            ensure!(
                cfg.board_worker.is_some(),
                "board_config requires board_worker"
            );
            *path = base.join(&*path);
        }
        if let Some(worker) = &mut cfg.board_worker {
            ensure!(!cfg.manual_claims, "select manual claims or a board worker");
            *worker = base.join(&*worker);
        }
        if let Some(s) = &mut cfg.topology {
            s.resolve(base)?;
        }
        if let Some(s) = &mut cfg.factory_source {
            s.resolve(base)?;
        }
        if let Some(s) = &mut cfg.factory_runtime {
            s.resolve(base, &cfg.routes)?;
        }
        cfg.monitor = if cfg.monitor.as_os_str().is_empty() {
            std::env::current_exe()?.with_file_name("factory-monitor")
        } else {
            base.join(cfg.monitor)
        };
        ensure!(
            cfg.monitor.is_file(),
            "build and install factory-monitor next to factory"
        );
        if let Some(w) = &mut cfg.watch {
            w.permit = base.join(&w.permit);
            w.heartbeat = base.join(&w.heartbeat);
            ensure!(
                w.permit != w.heartbeat && !w.heartbeat.starts_with(&cfg.control),
                "heartbeat must be separate from control and permit"
            );
        }
        if let (Some(runtime), Some(watch)) = (&cfg.factory_runtime, &cfg.watch) {
            ensure!(
                runtime.audit_permit != watch.permit && runtime.audit_permit != watch.heartbeat,
                "runtime audit permit must be independent of the watchdog"
            );
        }
        for m in [&mut cfg.monitor_model, &mut cfg.strategy_model]
            .into_iter()
            .flatten()
        {
            m.worker = base.join(&m.worker);
            m.config = base.join(&m.config);
        }
        if let Some(m) = &mut cfg.triage {
            m.worker = base.join(&m.worker);
            m.config = base.join(&m.config);
            m.signal_map = base.join(&m.signal_map);
        }
        let mut ids = BTreeSet::new();
        for p in &mut cfg.probes {
            ensure!(
                token(&p.id) && token(&p.area) && token(&p.code) && ids.insert(p.id.clone()),
                "invalid or duplicate probe"
            );
            p.worker = base.join(&p.worker);
            ensure!(
                (p.allowed.is_empty() && p.steps.is_empty())
                    || (!p.browser
                        && (1..=32).contains(&p.allowed.len())
                        && p.allowed.iter().all(|a| token(a))
                        && p.allowed.iter().collect::<BTreeSet<_>>().len() == p.allowed.len()
                        && p.valid(&p.steps)),
                "invalid probe actions"
            );
        }
        let mut keys = BTreeSet::new();
        for r in &mut cfg.routes {
            ensure!(
                token(&r.area)
                    && token(&r.code)
                    && keys.insert(r.key())
                    && (1..=3).contains(&r.personas.len())
                    && r.personas.iter().collect::<BTreeSet<_>>().len() == r.personas.len()
                    && r.personas
                        .iter()
                        .all(|id| personas::ROSTER.iter().any(|p| p.id == id)),
                "invalid or duplicate route/persona"
            );
            r.delivery = base.join(&r.delivery);
        }
        for p in cfg.probes.iter().filter(|p| p.browser) {
            let route = cfg
                .routes
                .iter()
                .find(|r| r.area == p.area && r.code == p.code)
                .context("missing browser delivery route")?;
            let delivery: Value = read_json(fs::File::open(&route.delivery)?, 1024 * 1024)?;
            ensure!(
                delivery["browser"] == true,
                "browser probe requires replay check"
            );
        }
        Ok(cfg)
    }
}

fn record(
    c: &Connection,
    source: &str,
    area: &str,
    code: &str,
    evidence: &str,
    detail: &Value,
) -> Result<()> {
    c.execute("INSERT OR IGNORE INTO cycle_evidence(at,source,area,code,evidence,detail) VALUES (?,?,?,?,?,?)",
        params![now(),source,area,code,evidence,detail.to_string()])?;
    Ok(())
}

// One SQLite snapshot. The independent auditor also reads its own totals from disk.
fn stats(c: &Connection) -> Result<Value> {
    c.query_row("SELECT
        (SELECT COUNT(*) FROM cycle_attempts),
        (SELECT COUNT(*) FROM cycle_jobs WHERE state='merged'),
        (SELECT COUNT(*) FROM cycle_evidence WHERE source IN ('probe','test','review')),
        (SELECT COUNT(*) FROM cycle_jobs WHERE state IN ('queued','running','waiting','committing','retrying','suspended'))
        + (SELECT COUNT(*) FROM cycle_changes WHERE status='needs-approval')
        + (SELECT COUNT(*) FROM cycle_board b WHERE b.state IN ('open','claimed')
           AND NOT EXISTS (SELECT 1 FROM cycle_jobs j WHERE j.job=b.job)),
        (SELECT COUNT(*) FROM cycle_attempts WHERE outcome IN ('review-rejected','test-failed','interrupted','adapter-error')),
        (SELECT COUNT(*) FROM cycle_revisions)",[],|r|Ok(json!({
          "attempts":r.get::<_,u64>(0)?,"merges":r.get::<_,u64>(1)?,"findings":r.get::<_,u64>(2)?,
          "pending":r.get::<_,u64>(3)?,"failures":r.get::<_,u64>(4)?,"revisions":r.get::<_,u64>(5)?
        }))).map_err(Into::into)
}

fn summary(c: &Connection, state: &str, point: &str, permitted: bool) -> Result<Value> {
    let tx = c.unchecked_transaction()?;
    let c = &tx;
    let mut summary = stats(c)?;
    // These are operations-facing gauges, not new fields in the watchdog
    // contract. Only the latest job on a route requires operator attention.
    let (retrying, suspended, exhausted, blocked_jobs) = c.query_row(
        "SELECT COUNT(*) FILTER(WHERE state='retrying'),COUNT(*) FILTER(WHERE state='suspended'),
         COUNT(*) FILTER(WHERE state='exhausted'),COUNT(*) FILTER(WHERE state='blocked')
         FROM cycle_jobs WHERE rowid IN (SELECT MAX(rowid) FROM cycle_jobs GROUP BY area,code)",
        [],
        |r| {
            Ok((
                r.get::<_, u64>(0)?,
                r.get::<_, u64>(1)?,
                r.get::<_, u64>(2)?,
                r.get::<_, u64>(3)?,
            ))
        },
    )?;
    let incomplete = c.table_exists(None, "inbox_partial_cursor")?
        && c.query_row(
            "SELECT EXISTS(SELECT 1 FROM inbox_partial_cursor)",
            [],
            |r| r.get::<_, bool>(0),
        )?;
    let triage_pending = if incomplete {
        c.query_row(
            "SELECT COUNT(*) FROM factory_issues WHERE state='needs-triage' AND kind='product'",
            [],
            |r| r.get::<_, u64>(0),
        )?
    } else {
        0
    };
    summary["retrying"] = json!(retrying);
    summary["suspended"] = json!(suspended);
    summary["blocked_jobs"] = json!(blocked_jobs);
    summary["exhausted"] = json!(exhausted);
    summary["triage_pending"] = json!(triage_pending);
    summary["state"] = json!(match state {
        "idle" if suspended + blocked_jobs + exhausted > 0 => "attention",
        "idle" if retrying > 0 || incomplete => "recovering",
        _ => state,
    });
    summary["at"] = json!(now());
    summary["point"] = json!(point);
    summary["permitted"] = json!(permitted);
    for target in ["feedback", "swarm", "topology", "factory", "runtime"] {
        summary[format!("{target}_version")] = json!(c.query_row(
            "SELECT COUNT(*) FROM cycle_revisions WHERE target=?",
            [target],
            |r| r.get::<_, i64>(0)
        )?);
    }
    c.execute(
        "INSERT OR REPLACE INTO cycle_status VALUES(1,?)",
        [summary.to_string()],
    )?;
    c.execute("INSERT INTO runtime_state VALUES(1,?,NULL,0) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat",[now()])?;
    c.execute(
        "INSERT INTO cycle_checkpoints(at,point,permitted,snapshot) VALUES(?,?,?,?)",
        params![
            summary["at"].as_i64(),
            point,
            permitted,
            summary.to_string()
        ],
    )?;
    if c.last_insert_rowid() % 64 == 0 {
        c.execute(
            "DELETE FROM cycle_checkpoints WHERE id<=(SELECT MAX(id)-4096 FROM cycle_checkpoints)",
            [],
        )?;
    }
    tx.commit()?;
    Ok(summary)
}

pub fn status(path: &Path) -> Result<Value> {
    let mut c = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let tx = c.transaction()?;
    let raw: String = tx
        .query_row("SELECT summary FROM cycle_status WHERE id=1", [], |r| {
            r.get(0)
        })
        .context("no cycle recorded")?;
    let mut result = json!({"summary":serde_json::from_str::<Value>(&raw)?});
    for (k, query) in [
        (
            "changes",
            "SELECT json_object('target',target,'slot',slot,'digest',digest,'status',status,'reason',reason,'previous',previous,'proposed',proposed,'assessment',json(assessment),'evidence',evidence) FROM cycle_changes ORDER BY status='needs-approval' DESC, rowid DESC LIMIT 64",
        ),
        (
            "jobs",
            "SELECT json_object('job',job,'area',area,'code',code,'state',state,'attempts',attempts,'previous',json(previous),'receipt',json(receipt),
             'swarm',json_extract((SELECT detail FROM cycle_attempts a WHERE a.job=j.job AND a.n=j.attempts),'$.swarm'))
             FROM cycle_jobs j ORDER BY state IN ('waiting','retrying','suspended') DESC, rowid DESC LIMIT 64",
        ),
        (
            "evidence",
            "SELECT json_object('at',at,'source',source,'area',area,'code',code,'evidence',evidence,'detail',json(detail)) FROM cycle_evidence ORDER BY id DESC LIMIT 32",
        ),
    ] {
        let mut stmt = tx.prepare(query)?;
        let mut rows = stmt.query([])?;
        let mut items = Vec::new();
        while let Some(r) = rows.next()? {
            items.push(serde_json::from_str::<Value>(&r.get::<_, String>(0)?)?);
        }
        result[k] = Value::Array(items);
    }
    result["board"] = board::status(&tx)?;
    if tx.table_exists(None, "cycle_checkpoints")? {
        let mut query =
            tx.prepare("SELECT snapshot FROM cycle_checkpoints ORDER BY id DESC LIMIT 18")?;
        let checkpoints = query
            .query_map([], |r| r.get::<_, String>(0))?
            .map(|item| Ok(serde_json::from_str::<Value>(&item?)?))
            .collect::<Result<Vec<_>>>()?;
        result["checkpoints"] = json!(checkpoints);
    }
    Ok(result)
}

pub fn board_action(
    path: &Path,
    config: &Path,
    action: &str,
    persona: Option<&str>,
    ticket: Option<&str>,
) -> Result<Value> {
    let mut cfg = Config::load(config)?;
    let mut c = db(path)?;
    c.execute_batch(include_str!("cycle/schema.sql"))?;
    board::init(&c)?;
    crate::feedback::bind_product(&c, &cfg.product)?;
    if action != "list" {
        ensure!(cfg.permitted()?, "board is paused");
        cfg.team = topology::load(&c, &cfg)?;
    }
    board::action(&mut c, &cfg, action, persona, ticket)
}

fn tick(
    c: &mut Connection,
    cfg: &mut Config,
    model: &dyn DecisionModel,
    tick: u64,
) -> Result<Value> {
    let progress = tick * 10;
    cfg.heartbeat(c, progress, false, "boot")?;
    if !cfg.permitted()? {
        cfg.agents.clear();
        let retired = runtime::retire_revoked(c, cfg)?;
        return Ok(json!({"summary":summary(c,"paused","boot",false)?,"reverted":retired}));
    }
    summary(c, "running", "boot", true)?;
    // Restore the last known-good source before running any candidate code.
    let mut reverted = learn::revert(c, cfg)?;
    cfg.program = runtime::load(c, cfg)?;
    cfg.team = topology::load(c, cfg)?;
    cfg.ranks = source::start(c, cfg, &mut reverted)?;
    cfg.checkpoint(c, progress + 1, "probe")?;
    let mut probes = learn::explore(c, cfg)?;
    if let Some(finding) = runtime::scan(c, cfg, &mut reverted)? {
        probes.push(finding);
    }
    cfg.checkpoint(c, progress + 2, "triage")?;
    sync_with_model(c, model)?;
    cfg.checkpoint(c, progress + 3, "board")?;
    let delivery = jobs::dispatch(c, cfg, model.classifier_id(), progress + 4, &mut reverted)?;
    cfg.checkpoint(c, progress + 5, "learn")?;
    let mut changes = learn::improve(c, cfg)?;
    cfg.checkpoint(c, progress + 6, "evolve")?;
    // Preserve a rollback through the current sweep.
    if reverted.is_null() {
        let topology = topology::evolve(c, cfg)?;
        let changed = topology["status"] == "allow";
        if !topology.is_null() {
            changes.push(topology);
        }
        let source = if changed {
            Value::Null
        } else {
            source::evolve(c, cfg)?
        };
        if !changed && source["status"] != "allow" {
            let runtime = runtime::evolve(c, cfg)?;
            if !runtime.is_null() {
                changes.push(runtime);
            }
        }
        if !source.is_null() {
            changes.push(source);
        }
    }
    let blocked =
        delivery["state"] == "blocked" || changes.iter().any(|v| v["status"] == "blocked");
    let state = if blocked {
        "blocked"
    } else if delivery.is_null() && changes.is_empty() && probes.is_empty() {
        "idle"
    } else {
        "running"
    };
    Ok(
        json!({"summary":summary(c,state,"idle",cfg.permitted()?)?,"probes":probes,"delivery":delivery,"changes":changes,"reverted":reverted}),
    )
}

pub fn run(
    path: &Path,
    config: &Path,
    once: bool,
    poll: u64,
    require_watch: bool,
) -> Result<Option<Value>> {
    let mut cfg = Config::load(config)?;
    ensure!(
        !require_watch || cfg.watch.is_some(),
        "this service requires a live independent monitor"
    );
    let model = cfg
        .triage
        .as_ref()
        .map(|t| RemoteTriage::new(&t.worker, &t.config, &t.signal_map))
        .transpose()?;
    let model: &dyn DecisionModel = model
        .as_ref()
        .map_or(&Baseline as &dyn DecisionModel, |m| m);
    let mut c = db(path)?;
    let mut name = path.canonicalize()?.into_os_string();
    let mut cache = name.clone();
    cache.push(".candidates");
    cfg.cache = cache.into();
    name.push(".cycle-lock");
    let lock = fs::File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(name)?;
    lock.try_lock()
        .context("a controller is already running for this DB")?;
    c.execute_batch(include_str!("cycle/schema.sql"))?;
    board::init(&c)?;
    crate::feedback::bind_product(&c, &cfg.product)?;
    let mut n = 0;
    loop {
        n += 1;
        let outcome = tick(&mut c, &mut cfg, model, n);
        cfg.heartbeat(
            &c,
            n * 10 + 9,
            false,
            if outcome.is_ok() { "idle" } else { "error" },
        )?;
        match outcome {
            Ok(value) if once => return Ok(Some(value)),
            Ok(value) => println!("{value}"),
            Err(error) => {
                cfg.agents.clear();
                summary(&c, "error", "error", false)?;
                if once {
                    return Err(error);
                }
                eprintln!("cycle failed: {error:#}");
            }
        }
        std::thread::sleep(Duration::from_secs(poll));
    }
}
