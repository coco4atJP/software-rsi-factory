//! Change the partitions and membership of the Swarm, not the authority of
//! any participant. Delivery, review, monitor and probe executables stay fixed.
use super::*;
use std::collections::BTreeMap;

const TARGET: &str = "topology";
const SLOT: &str = "departments";
const CAPABILITIES: &[(&str, &[&str])] = &[
    (
        "engineering",
        &[
            "frontend",
            "backend",
            "data",
            "storage",
            "integration",
            "performance",
            "reliability",
            "docs",
        ],
    ),
    (
        "testing",
        &[
            "tester",
            "regression",
            "reproducer",
            "accessibility",
            "compatibility",
        ],
    ),
    (
        "feedback",
        &["triage", "observability", "dreaming", "ux-reviewer"],
    ),
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Settings {
    proposal: Option<PathBuf>,
    model: Option<Model>,
}

impl Settings {
    pub(super) fn resolve(&mut self, base: &Path) -> Result<()> {
        match (&mut self.proposal, &mut self.model) {
            (Some(p), None) => *p = base.join(&*p),
            (None, Some(m)) => {
                m.worker = base.join(&m.worker);
                m.config = base.join(&m.config);
            }
            _ => anyhow::bail!("choose one topology proposal file or model"),
        }
        Ok(())
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Unit {
    id: String,
    department: String,
    keys: Vec<String>,
    members: Vec<String>,
}

#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Team {
    teams: Vec<Unit>,
}

fn known_key(cfg: &Config, department: &str, key: &str) -> bool {
    match department {
        "engineering" => cfg.routes.iter().any(|r| r.key() == key),
        "testing" => cfg.probes.iter().any(|p| p.id == key),
        "feedback" => key == "*",
        _ => false,
    }
}

impl Team {
    fn valid(&self, cfg: &Config) -> bool {
        let mut ids = BTreeSet::new();
        let mut slots = BTreeSet::new();
        self.teams.len() <= 32
            && self.teams.iter().all(|u| {
                token(&u.id)
                    && ids.insert(&u.id)
                    && !u.keys.is_empty()
                    && u.keys.iter().all(|key| {
                        known_key(cfg, &u.department, key) && slots.insert((&u.department, key))
                    })
                    && (1..=3).contains(&u.members.len())
                    && (u.department == "engineering" || u.members.len() == 1)
                    && u.members.iter().collect::<BTreeSet<_>>().len() == u.members.len()
                    && CAPABILITIES.iter().any(|(d, allowed)| {
                        *d == u.department
                            && u.members.iter().all(|m| {
                                allowed.contains(&m.as_str())
                                    && personas::ROSTER.iter().any(|p| p.id == m)
                            })
                    })
            })
    }

    fn assignment(&self, department: &str, key: &str) -> Option<&Unit> {
        self.teams
            .iter()
            .find(|u| u.department == department && u.keys.iter().any(|k| k == key))
    }

    pub(super) fn unit(&self, department: &str, key: &str) -> Option<&str> {
        self.assignment(department, key).map(|u| u.id.as_str())
    }

    pub(super) fn members(&self, department: &str, key: &str, fallback: &[String]) -> Vec<String> {
        self.assignment(department, key)
            .map_or(fallback, |u| &u.members)
            .to_vec()
    }

    // Shared by the board and replay. A learned preference can prioritize
    // only people still eligible under this particular organization.
    pub(super) fn ranked(&self, c: &Connection, cfg: &Config, r: &Route) -> Result<Vec<String>> {
        self.ranked_with(c, cfg, r, None)
    }

    fn ranked_with(
        &self,
        c: &Connection,
        cfg: &Config,
        r: &Route,
        ranks: Option<&source::Ranks>,
    ) -> Result<Vec<String>> {
        let key = r.key();
        let mut members = self.members("engineering", &key, &r.personas);
        match ranks {
            Some(scores) => cfg.rank_with(scores, &key, &mut members)?,
            None => cfg.rank(&key, &mut members)?,
        }
        let first = learn::active(c, "swarm", &key, &members[0])?;
        if let Some(i) = members.iter().position(|m| m == &first) {
            members.swap(0, i);
        }
        Ok(members)
    }
}

pub(super) fn load(c: &Connection, cfg: &Config) -> Result<Team> {
    if cfg.topology.is_none() {
        return Ok(Team::default());
    }
    let raw = learn::active(c, TARGET, SLOT, r#"{"teams":[]}"#)?;
    let current: Team = serde_json::from_str(&raw)?;
    ensure!(
        current.valid(cfg),
        "active teams incompatible with configured routes"
    );
    Ok(current)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Suite {
    #[serde(default)]
    cases: Vec<Case>,
    #[serde(default)]
    checks: Vec<Check>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Check {
    probe: String,
    case: String,
    finding: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Case {
    department: String,
    key: String,
    passing: Vec<String>,
}

fn controls(path: &Path) -> Result<Vec<u8>> {
    let md = path.symlink_metadata()?;
    ensure!(
        md.is_file() && md.len() <= 65536,
        "invalid topology control file"
    );
    Ok(fs::read(path)?)
}

type Assignments = BTreeMap<(String, String), (Vec<String>, Vec<String>)>;

// Score changes to every binding, including keys omitted from a replacement
// (they return to defaults). An untested binding cannot ride another's win.
fn assignments(c: &Connection, cfg: &Config, next: &Team) -> Result<Assignments> {
    // Both schedules must see the same history, including the just-finished
    // delivery. The compiled source may score the proposed positions differently.
    let before_scores = source::prepare_for(c, cfg, &cfg.team)?;
    let after_scores = source::prepare_for(c, cfg, next)?;
    let mut changed = BTreeMap::new();
    let mut compare = |d: &str, k: &str, before: Vec<String>, after: Vec<String>| {
        if before != after || cfg.team.unit(d, k) != next.unit(d, k) {
            changed.insert((d.to_owned(), k.to_owned()), (before, after));
        }
    };
    for r in &cfg.routes {
        compare(
            "engineering",
            &r.key(),
            cfg.team.ranked_with(c, cfg, r, Some(&before_scores))?,
            next.ranked_with(c, cfg, r, Some(&after_scores))?,
        );
    }
    for (kind, key, persona) in cfg
        .probes
        .iter()
        .map(|p| ("testing", p.id.as_str(), "tester"))
        .chain([("feedback", "*", "triage")])
    {
        let initial = [persona.to_string()];
        compare(
            kind,
            key,
            cfg.team.members(kind, key, &initial),
            next.members(kind, key, &initial),
        );
    }
    Ok(changed)
}

fn assess(suite: &Suite, changed: &Assignments, budget: usize) -> (usize, usize) {
    let (mut fixed, mut regressions) = (0, 0);
    for ((department, key), (before, after)) in changed {
        let mut covered = department == "testing" && suite.checks.iter().any(|x| x.probe == *key);
        for case in suite
            .cases
            .iter()
            .filter(|x| x.department == *department && x.key == *key)
        {
            covered = true;
            // The automatic board takes the first eligible owner. Only
            // delivery has retries, limited by the active monitor policy.
            let limit = if department == "engineering" {
                budget
            } else {
                1
            };
            let cost = |members: &[String]| {
                members
                    .iter()
                    .take(limit)
                    .position(|p| case.passing.contains(p))
                    .unwrap_or(usize::MAX)
            };
            match cost(before).cmp(&cost(after)) {
                std::cmp::Ordering::Greater => fixed += 1,
                std::cmp::Ordering::Less => regressions += 1,
                std::cmp::Ordering::Equal => {}
            }
        }
        if !covered {
            regressions += 1;
        }
    }
    (fixed, regressions)
}

// Paired hidden controls run through the very same adapter used by the
// testing department. Neither the labels nor case IDs reach the designer.
fn check_contract(c: &Connection, cfg: &Config, suite: &Suite) -> Result<String> {
    let mut contract = Vec::new();
    for p in &cfg.probes {
        if suite.checks.iter().any(|x| x.probe == p.id) {
            contract.push((&p.id, p.current(c)?, sha(&fs::read(&p.worker)?)));
        }
    }
    Ok(sha(&serde_json::to_vec(&contract)?))
}

fn replay(
    c: &Connection,
    cfg: &Config,
    next: &Team,
    suite: &Suite,
    changed: &Assignments,
) -> Result<(usize, usize)> {
    let mut fixed = 0;
    let mut regressions = 0;
    for check in &suite.checks {
        if !changed.contains_key(&("testing".to_string(), check.probe.clone())) {
            continue;
        }
        let p = cfg
            .probes
            .iter()
            .find(|p| p.id == check.probe)
            .context("unknown test probe")?;
        let steps = p.current(c)?;
        ensure!(cfg.permitted()?, "test replay paused");
        let before = learn::probe(&cfg.team, p, Some(&check.case), &steps);
        ensure!(cfg.permitted()?, "test replay paused");
        let after = learn::probe(next, p, Some(&check.case), &steps);
        match (before, after) {
            (Ok(old), Ok(new)) if new == check.finding => fixed += usize::from(old != new),
            _ => regressions += 1,
        }
    }
    Ok((fixed, regressions))
}

#[derive(Serialize)]
struct Observation {
    #[serde(skip)]
    id: String,
    source: String,
    route: String,
    persona: Option<String>,
    signal: Option<String>,
}

fn observation(c: &Connection) -> Result<Option<Observation>> {
    // Freeze the supporting observation while a proposal awaits a human.
    // A rollback retires all evidence available at that instant.
    Ok(c.query_row("SELECT evidence,source,area||'/'||code,json_extract(detail,'$.persona'),
        json_extract(detail,'$.feedback.code') FROM cycle_evidence
        WHERE source IN ('test','review','probe')
        AND at>COALESCE((SELECT MAX(at) FROM cycle_revisions WHERE target='topology' AND action='rollback'),-1)
        ORDER BY evidence=(SELECT evidence FROM cycle_changes WHERE target='topology'
            AND status='needs-approval' ORDER BY rowid DESC LIMIT 1) DESC,id DESC LIMIT 1",[],
        |r|Ok(Observation{id:r.get(0)?,source:r.get(1)?,route:r.get(2)?,persona:r.get(3)?,signal:r.get(4)?})).optional()?)
}

// cycle_designs also records bounded retries of feedback strategies. A slash
// in this reserved slot cannot collide with any operator's probe ID.
fn propose(
    c: &Connection,
    cfg: &Config,
    model: &Model,
    obs: &Observation,
    previous: &str,
) -> Result<Option<Team>> {
    let id = sha(&serde_json::to_vec(&("topology/departments", &obs.id))?);
    let prior: Option<(String, Option<String>, u32)> = c
        .query_row(
            "SELECT prior,proposed,tries FROM cycle_designs WHERE id=?",
            [&id],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    if let Some((base, result, tries)) = prior {
        if base != previous {
            return Ok(None);
        }
        if let Some(raw) = result {
            return Ok(Some(serde_json::from_str(&raw)?));
        }
        if tries >= 2 {
            return Ok(None);
        }
    }
    ensure!(cfg.permitted()?, "topology evolution paused");
    c.execute("INSERT INTO cycle_designs(id,probe,evidence,prior,at) VALUES(?,'topology/departments',?,?,?)
        ON CONFLICT(id) DO UPDATE SET tries=tries+1,at=excluded.at",params![id,obs.id,previous,now()])?;
    let allowed = CAPABILITIES.iter().copied().collect::<BTreeMap<_, _>>();
    let routes = cfg
        .routes
        .iter()
        .map(|r| Ok((r.key(), cfg.team.ranked(c, cfg, r)?)))
        .collect::<Result<BTreeMap<_, _>>>()?;
    let request = json!({"role":"design-topology","current":cfg.team,"observation":obs,
        "allowed":allowed,"routes":routes,
        "probes":cfg.probes.iter().map(|p|&p.id).collect::<Vec<_>>()});
    let team: Team = Worker::new(&model.worker)?
        .with_model_config(Some(&model.config))?
        .call_bounded(&request, Duration::from_secs(52))?;
    ensure!(team.valid(cfg), "invalid topology from model");
    c.execute(
        "UPDATE cycle_designs SET proposed=? WHERE id=?",
        params![serde_json::to_string(&team)?, id],
    )?;
    Ok(Some(team))
}

// A source rollback to byte-identical code still constitutes a different
// parent revision and must not resurrect an earlier operator authorization.
fn parent(c: &Connection) -> Result<(i64, String)> {
    let version = c.query_row(
        "SELECT COALESCE(MAX(version),0) FROM cycle_revisions
        WHERE target IN ('factory','topology','swarm')",
        [],
        |r| r.get(0),
    )?;
    let policy = learn::active(
        c,
        "factory",
        "swarm/policy.rs",
        include_str!("../../../swarm/policy.rs"),
    )?;
    Ok((version, sha(policy.as_bytes())))
}

fn supersede(c: &Connection) -> Result<()> {
    c.execute("UPDATE cycle_changes SET status='superseded' WHERE target='topology' AND status='needs-approval'",[])?;
    Ok(())
}

fn read_proposal(path: &Path) -> Result<Team> {
    read_json(controls(path)?.as_slice(), 16384)
}

pub(super) fn evolve(c: &mut Connection, cfg: &Config) -> Result<Value> {
    let Some(settings) = &cfg.topology else {
        return Ok(Value::Null);
    };
    let Some(obs) = observation(c)? else {
        return Ok(Value::Null);
    };
    let path = cfg.control.join("topology-eval.json");
    if !path.try_exists()? || cfg.control.join("rollback").try_exists()? {
        return Ok(Value::Null);
    }
    let data = controls(&path)?;
    let suite: Suite = serde_json::from_slice(&data)?;
    let mut labels = BTreeSet::new();
    ensure!(
        (!suite.cases.is_empty() || !suite.checks.is_empty())
            && suite.cases.len() <= 256
            && suite.checks.len() <= 16
            && suite
                .checks
                .iter()
                .all(|x| known_key(cfg, "testing", &x.probe)
                    && token(&x.case)
                    && labels.insert((&x.probe, &x.case))
                    && suite
                        .checks
                        .iter()
                        .any(|y| y.probe == x.probe && y.finding != x.finding))
            && suite
                .cases
                .iter()
                .all(|case| known_key(cfg, &case.department, &case.key)
                    && !case.passing.is_empty()
                    && case
                        .passing
                        .iter()
                        .all(|m| personas::ROSTER.iter().any(|p| p.id == m))),
        "invalid topology suite"
    );
    let previous = serde_json::to_string(&cfg.team)?;
    let proposal = if let Some(file) = &settings.proposal {
        if !file.try_exists()? {
            supersede(c)?;
            return Ok(Value::Null);
        }
        read_proposal(file).map(Some)
    } else {
        propose(
            c,
            cfg,
            settings.model.as_ref().context("missing topology model")?,
            &obs,
            &previous,
        )
    };
    let next = match proposal {
        Ok(Some(t)) if t.valid(cfg) => t,
        Ok(None) => return Ok(Value::Null),
        _ => {
            if settings.proposal.is_some() {
                supersede(c)?;
            }
            return Ok(
                json!({"target":TARGET,"status":"blocked","reason":"invalid-topology-proposal"}),
            );
        }
    };
    let proposed = serde_json::to_string(&next)?;
    if previous == proposed {
        if settings.proposal.is_some() {
            supersede(c)?;
        }
        return Ok(Value::Null);
    }
    let anchor = parent(c)?;
    let Ok(changed) = assignments(c, cfg, &next) else {
        return Ok(json!({"target":TARGET,"status":"blocked","reason":"topology-ranking-failed"}));
    };
    for (d, k) in changed.keys() {
        if d == "engineering"
            && c.query_row(
                "SELECT EXISTS(SELECT 1 FROM cycle_jobs WHERE area||'/'||code=?
            AND state IN ('running','waiting','committing','queued','retrying','suspended'))",
                [k],
                |r| r.get::<_, bool>(0),
            )?
        {
            // Do not shorten a queued retry chain or invalidate an in-flight approval.
            return Ok(Value::Null);
        }
    }
    let budget = cfg.budget()?;
    let contract = check_contract(c, cfg, &suite)?;
    let plan = sha(&serde_json::to_vec(&(
        "topology-v1",
        &anchor,
        cfg.manual_claims,
        &cfg.board_worker,
        &cfg.product,
        &cfg.routes,
        &cfg.probes,
        &previous,
        &proposed,
        &obs.id,
        sha(&data),
        &contract,
        changed.iter().collect::<Vec<_>>(),
        budget,
    ))?);
    let prior: Option<(String, String)> = c
        .query_row(
            "SELECT status,digest FROM cycle_changes WHERE target='topology'
                AND json_extract(assessment,'$.plan')=? ORDER BY rowid DESC LIMIT 1",
            [&plan],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    if let Some((state, digest)) = prior
        && (state != "needs-approval" || !learn::approval(cfg, &digest)?)
    {
        return Ok(Value::Null);
    }
    let (matches, losses) = assess(&suite, &changed, budget);
    let (gains, failures) = replay(c, cfg, &next, &suite, &changed)?;
    let (fixed, regressions) = (matches + gains, losses + failures);
    let digest = sha(&serde_json::to_vec(&(&plan, fixed, regressions))?);
    let mut receipt = json!({"target":TARGET,"paths":["topology.json"],"digest":digest,"fixed":fixed,
        "regressions":regressions,"attempts":1});
    let verdict = cfg.gate(&receipt)?;
    receipt["plan"] = json!(plan);
    receipt["parent"] = json!(anchor.0);
    receipt["source_sha256"] = json!(anchor.1);
    receipt["suite"] = json!(sha(&data));
    receipt["replay_gains"] = json!(gains);
    receipt["replay_failures"] = json!(failures);
    ensure!(
        verdict.status != "allow" || (fixed > 0 && regressions == 0),
        "unsafe topology verdict"
    );
    ensure!(
        controls(&path)? == data
            && cfg.budget()? == budget
            && cfg.permitted()?
            && check_contract(c, cfg, &suite)? == contract,
        "topology controls changed during evaluation"
    );
    if let Some(file) = &settings.proposal {
        ensure!(
            serde_json::to_string(&read_proposal(file)?)? == proposed,
            "topology proposal changed during evaluation"
        );
    }
    let t = c.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    ensure!(
        cfg.permitted()?
            && parent(&t)? == anchor
            && serde_json::to_string(&load(&t, cfg)?)? == previous,
        "topology parent changed or permit revoked"
    );
    supersede(&t)?;
    t.execute(
        "INSERT OR REPLACE INTO cycle_changes VALUES(?,?,?,?,?,?,?,?,?,?)",
        params![
            digest,
            now(),
            TARGET,
            SLOT,
            previous,
            proposed,
            obs.id,
            receipt.to_string(),
            verdict.status,
            verdict.reason
        ],
    )?;
    if verdict.status == "allow" {
        t.execute(
            "INSERT INTO cycle_revisions(target,slot,value,digest,action,at)
            VALUES(?,?,?,?,'promote',?)",
            params![TARGET, SLOT, proposed, digest, now()],
        )?;
    }
    cfg.refresh(&t)?;
    t.commit()?;
    Ok(
        json!({"target":TARGET,"slot":SLOT,"digest":digest,"status":verdict.status,
        "reason":verdict.reason,"fixed":fixed,"regressions":regressions}),
    )
}
