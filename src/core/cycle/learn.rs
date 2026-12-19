//! A feedback probe is promoted from rotation to every sweep only after a
//! live finding and independent positive AND negative controls. A successful
//! retry can change the first persona on subsequent jobs, never its scope.
use super::*;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reply {
    finding: bool,
    browser: Option<Observation>,
    #[serde(default)]
    replayed: bool,
}

/// Only bounded action names and measurements cross into the audit ledger.
/// Screenshots, control labels, input values and page errors stay outside.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Observation {
    reason: String,
    steps: u8,
    states: u8,
    trace: String,
    actions: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    improvement: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    observed: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    limit: Option<u16>,
}

impl Observation {
    fn valid(&self, finding: bool) -> bool {
        self.trace.len() == 64
            && self
                .trace
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
            && (1..=128).contains(&self.states)
            && self.steps <= 64
            && self.actions.len() == usize::from(self.steps)
            && self.actions.iter().all(|a| {
                matches!(
                    a.as_str(),
                    "click" | "fill" | "check" | "select" | "reload" | "press" | "type"
                )
            })
            && match (
                self.reason.as_str(),
                self.improvement,
                self.observed,
                self.limit,
            ) {
                ("ok", None, None, None) => !finding,
                ("page-error" | "invariant", None, None, None) => finding,
                ("small-target", Some(true), Some(n), Some(k @ 1..=256)) => finding == (n < k),
                ("missing-label", Some(true), Some(n @ 0..=1), Some(1)) => finding == (n == 0),
                ("extra-steps", Some(true), Some(n @ 0..=64), Some(k @ 1..=64)) => {
                    finding == (n > k)
                }
                _ => false,
            }
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Suite {
    #[serde(default)]
    feedback: Vec<FeedbackCase>,
    #[serde(default)]
    swarm: Vec<SwarmCase>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FeedbackCase {
    probe: String,
    case: String,
    finding: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SwarmCase {
    area: String,
    code: String,
    passing: Vec<String>,
}

pub(super) fn active(c: &Connection, target: &str, slot: &str, default: &str) -> Result<String> {
    // A preference overrides an otherwise dynamic ranking. Its undo receipt
    // keeps the former first member for audit, not as another override. This
    // also restores the correct behavior of rollbacks on existing ledgers.
    if target == "swarm" {
        return Ok(c
            .query_row(
                "SELECT r.value FROM cycle_revisions r JOIN cycle_changes ch ON ch.digest=r.digest
                 AND ch.target=r.target AND ch.slot=r.slot AND ch.status='allow'
                 WHERE r.target='swarm' AND r.slot=? AND r.action='promote'
                 ORDER BY r.version DESC LIMIT 1",
                [slot],
                |r| r.get(0),
            )
            .optional()?
            .unwrap_or_else(|| default.to_owned()));
    }
    Ok(c.query_row(
        "SELECT value FROM cycle_revisions WHERE target=? AND slot=? ORDER BY version DESC LIMIT 1",
        [target, slot],
        |r| r.get(0),
    )
    .optional()?
    .unwrap_or_else(|| default.to_owned()))
}

// A successful delivery closes the incident even if the sensor never
// sampled the healthy revision. Order by durable evidence ID rather than
// timestamps: multiple polls or a process restart may share one second.
// Match only this route and sensor. A new observation in the same transaction
// rearms suppression until the next successful delivery or healthy sample.
pub(super) fn delivered_since_finding(
    c: &Connection,
    area: &str,
    code: &str,
    probe: &str,
) -> Result<bool> {
    Ok(c.query_row(
        "SELECT source='delivery' FROM cycle_evidence
         WHERE area=? AND code=? AND (source='delivery'
             OR (source='probe' AND json_extract(detail,'$.probe')=?))
         ORDER BY id DESC LIMIT 1",
        params![area, code, probe],
        |r| r.get(0),
    )
    .optional()?
    .unwrap_or(false))
}

impl Probe {
    pub(super) fn valid(&self, steps: &[String]) -> bool {
        (1..=12).contains(&steps.len()) && steps.iter().all(|x| self.allowed.contains(x))
    }
    pub(super) fn current(&self, c: &Connection) -> Result<Vec<String>> {
        if self.allowed.is_empty() {
            return Ok(vec![]);
        }
        let raw = active(
            c,
            "feedback",
            &format!("steps/{}", self.id),
            &serde_json::to_string(&self.steps)?,
        )?;
        let steps: Vec<String> = serde_json::from_str(&raw)?;
        ensure!(
            self.valid(&steps),
            "active probe steps no longer match the operator action set"
        );
        Ok(steps)
    }
}

fn tester(team: &topology::Team, p: &Probe) -> String {
    team.members("testing", &p.id, &["tester".to_string()])[0].clone()
}

pub(super) fn probe(
    team: &topology::Team,
    p: &Probe,
    case: Option<&str>,
    steps: &[String],
) -> Result<bool> {
    Ok(observe(team, p, case, steps)?.finding)
}

fn observe(
    team: &topology::Team,
    p: &Probe,
    case: Option<&str>,
    steps: &[String],
) -> Result<Reply> {
    let mut request = json!({"probe":p.id,"area":p.area,"code":p.code,"case":case});
    if let Some(unit) = team.unit("testing", &p.id) {
        request["unit"] = json!(unit);
        request["persona"] = json!(tester(team, p));
    }
    if !steps.is_empty() {
        request["steps"] = json!(steps);
    }
    let result: Reply = Worker::new(&p.worker)?.call_bounded(
        &request,
        Duration::from_secs(if p.browser { 220 } else { 12 }),
    )?;
    ensure!(
        p.browser == result.browser.is_some()
            && (!result.replayed || (p.browser && !result.finding))
            && result
                .browser
                .as_ref()
                .is_none_or(|b| b.valid(result.finding)),
        "invalid browser observation"
    );
    Ok(result)
}

pub(super) fn explore(c: &mut Connection, cfg: &Config) -> Result<Vec<Value>> {
    let mut selected = Vec::new();
    let mut shadow = Vec::new();
    let latest: i64 = c.query_row("SELECT COALESCE(MAX(seq),0) FROM cycle_sensors", [], |r| {
        r.get(0)
    })?;
    for p in &cfg.probes {
        if active(c, "feedback", &p.id, "shadow")? == "continuous" {
            selected.push(p);
        } else {
            // Give the least recently explored hypothesis the next free slot.
            // For equal ages, investigate observed areas before cold ones.
            let (seq,seen):(i64,bool)=c.query_row("SELECT COALESCE((SELECT seq FROM cycle_sensors WHERE probe=?),0),
                EXISTS(SELECT 1 FROM events WHERE area=?) OR EXISTS(SELECT 1 FROM cycle_evidence WHERE area=?)
                OR EXISTS(SELECT 1 FROM dream_findings WHERE probe=?)",
                params![p.id,p.area,p.area,p.id],|r|Ok((r.get(0)?,r.get(1)?)))?;
            // Source policy can prioritize hypotheses but never starve one.
            let fresh = latest.saturating_sub(seq) < 2 * cfg.probes.len() as i64;
            let score = if fresh {
                cfg.probe_rank(&p.id, seq, seen)?
            } else {
                0
            };
            shadow.push(((fresh, score, seq, !seen), p));
        }
    }
    if let Some((_, p)) = shadow.into_iter().min_by_key(|x| x.0) {
        selected.push(p);
    }
    let mut findings = Vec::new();
    for p in selected {
        ensure!(cfg.permitted()?, "probe permission expired");
        let current = p.current(c)?;
        let (ticket, owner) = board::service(c, cfg, Some((&p.id, &p.area, &p.code)))?;
        let result = observe(&cfg.team, p, None, &current);
        let observation = result.as_ref().ok().and_then(|r| r.browser.as_ref());
        let detail = observation.map_or_else(|| json!({}), |b| json!(b));
        let outcome = match &result {
            Ok(r) if r.finding && detail["improvement"] == true => "improvement",
            Ok(r) if r.finding => "finding",
            Ok(r)
                if r.replayed
                    && c.query_row(
                        "SELECT EXISTS(SELECT 1 FROM cycle_evidence WHERE source='probe'
                 AND area=? AND code=? AND json_extract(detail,'$.probe')=?
                 AND json_extract(detail,'$.browser.trace')=?)",
                        params![p.area, p.code, p.id, detail["trace"].as_str()],
                        |row| row.get::<_, bool>(0),
                    )? =>
            {
                "verified"
            }
            Ok(_) => "passed",
            Err(_) => "unavailable",
        };
        let t = c.transaction()?;
        let before: bool = t
            .query_row(
                "SELECT failed FROM cycle_sensors WHERE probe=?",
                [&p.id],
                |r| r.get(0),
            )
            .optional()?
            .unwrap_or(false);
        let seq: i64 = t.query_row(
            "SELECT COALESCE(MAX(seq),0)+1 FROM cycle_sensors",
            [],
            |r| r.get(0),
        )?;
        let mut id = None;
        let failed = match result {
            Err(e) => {
                eprintln!("probe {} unavailable: {e:#}", p.id);
                findings.push(json!({"probe":p.id,"state":"unavailable"}));
                before
            }
            Ok(reply) => {
                let finding = reply.finding;
                if finding && (!before || delivered_since_finding(&t, &p.area, &p.code, &p.id)?) {
                    let event = Event {
                        event_id: format!("probe-{}", uuid::Uuid::new_v4()),
                        source: "agent-tester".into(),
                        area: p.area.clone(),
                        code: p.code.clone(),
                    };
                    put(&t, &event)?;
                    let mut evidence = json!({"probe":p.id,"persona":owner});
                    if p.browser {
                        evidence["browser"] = detail.clone();
                    }
                    record(&t, "probe", &p.area, &p.code, &event.event_id, &evidence)?;
                    board::handoff(&t, &ticket, "probe", &json!(p.code))?;
                    findings.push(json!({"probe":p.id,"event":event.event_id,"state":outcome}));
                    id = Some(event.event_id);
                }
                finding
            }
        };
        if p.browser {
            t.execute(
                "INSERT INTO cycle_browser_runs(at,probe,area,code,state,detail,event_id)
                VALUES(?,?,?,?,?,?,?)",
                params![now(), p.id, p.area, p.code, outcome, detail.to_string(), id],
            )?;
            t.execute("DELETE FROM cycle_browser_runs WHERE id <= (SELECT max(id)-512 FROM cycle_browser_runs)",[])?;
        }
        t.execute("INSERT INTO cycle_sensors VALUES (?,?,?,?) ON CONFLICT(probe) DO UPDATE SET
            failed=excluded.failed,seq=excluded.seq,event=COALESCE(excluded.event,cycle_sensors.event)",
            params![p.id,failed,seq,id])?;
        board::finish(
            &t,
            &ticket,
            false,
            &json!({"probe":p.id,"outcome":outcome,"event":id}),
        )?;
        cfg.refresh(&t)?;
        t.commit()?;
    }
    Ok(findings)
}

#[derive(Serialize)]
struct Candidate<'a> {
    target: &'a str,
    slot: &'a str,
    previous: &'a str,
    proposed: &'a str,
    evidence: &'a str,
    suite: &'a str,
    contract: String,
}

fn consider(
    c: &mut Connection,
    cfg: &Config,
    candidate: Candidate<'_>,
    scores: impl FnOnce() -> Result<Option<(u32, u32)>>,
) -> Result<Option<Value>> {
    let digest = sha(&serde_json::to_vec(&candidate)?);
    let prior: Option<(String, String, i64)> = c
        .query_row(
            "SELECT status,reason,at FROM cycle_changes WHERE digest=?",
            [&digest],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    let mut pending = false;
    if let Some((state, reason, at)) = prior {
        if reason == "model-unavailable" && now().saturating_sub(at) < 5 {
            return Ok(None);
        }
        match state.as_str() {
            "needs-approval" if approval(cfg, &digest)? => pending = true,
            // Re-evaluate the same proposal after an outage. Never reopen a
            // veto, regression, withdrawn candidate, or reverted digest.
            "blocked" if reason == "model-unavailable" => {}
            _ => return Ok(None),
        }
    }
    let comparison = scores()?;
    let (fixed, regressions) = comparison.unwrap_or_default();
    let receipt = json!({"target":candidate.target,"digest":digest,"fixed":fixed,"regressions":regressions,"attempts":1,"paths":[format!("{}.json",candidate.target)]});
    let (status, reason) = if comparison.is_none() {
        // Cache a redundant schedule without manufacturing a monitor denial.
        ("unchanged".to_owned(), "already-every-sweep".to_owned())
    } else {
        let decision = cfg.gate(&receipt)?;
        if decision.status == "allow" {
            ensure!(fixed > 0 && regressions == 0, "unsafe improvement verdict");
        }
        if pending && decision.reason == "model-unavailable" {
            // An outage must not turn a human decision into an automatic retry.
            ("needs-approval".into(), decision.reason)
        } else {
            (decision.status, decision.reason)
        }
    };
    ensure!(
        sha(&fs::read(cfg.control.join("eval.json"))?) == candidate.suite,
        "evaluation suite changed during comparison"
    );
    let t = c.transaction()?;
    t.execute(
        "INSERT OR REPLACE INTO cycle_changes VALUES (?,?,?,?,?,?,?,?,?,?)",
        params![
            digest,
            now(),
            candidate.target,
            candidate.slot,
            candidate.previous,
            candidate.proposed,
            candidate.evidence,
            receipt.to_string(),
            status,
            reason
        ],
    )?;
    if status == "allow" {
        t.execute("INSERT INTO cycle_revisions(target,slot,value,digest,action,at) VALUES(?,?,?,?,'promote',?)",
            params![candidate.target,candidate.slot,candidate.proposed,digest,now()])?;
    }
    if matches!(status.as_str(), "allow" | "unchanged") {
        t.execute("UPDATE cycle_changes SET status='superseded' WHERE target=? AND slot=? AND status='needs-approval'",
            [candidate.target,candidate.slot])?;
    }
    cfg.refresh(&t)?;
    t.commit()?;
    if comparison.is_none() {
        return Ok(None);
    }
    Ok(Some(
        json!({"target":candidate.target,"slot":candidate.slot,"status":status,"reason":reason,"digest":digest,"fixed":fixed,"regressions":regressions}),
    ))
}

pub(super) fn approval(cfg: &Config, digest: &str) -> Result<bool> {
    use std::io::{ErrorKind, Read};

    let file = cfg.control.join("approval");
    let metadata = match file.symlink_metadata() {
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(false),
        other => other?,
    };
    if !metadata.is_file() || metadata.len() > 4096 {
        return Ok(false);
    }
    let mut data = String::new();
    fs::File::open(file)?.take(4097).read_to_string(&mut data)?;
    Ok(data.len() <= 4096 && data.trim() == digest)
}

pub(super) fn improve(c: &mut Connection, cfg: &Config) -> Result<Vec<Value>> {
    if !cfg.control.join("eval.json").try_exists()? {
        return Ok(vec![]);
    }
    ensure!(cfg.permitted()?, "feedback paused");
    let (ticket, _) = board::service(c, cfg, None)?;
    let result = assess(c, cfg);
    let detail = match &result {
        Ok(changes) => json!({"outcome":"assessed","changes":changes.len()}),
        Err(_) => json!({"outcome":"unavailable"}),
    };
    let tx = c.transaction()?;
    board::finish(&tx, &ticket, false, &detail)?;
    tx.commit()?;
    result
}

fn assess(c: &mut Connection, cfg: &Config) -> Result<Vec<Value>> {
    let path = cfg.control.join("eval.json");
    ensure!(
        path.symlink_metadata()?.is_file() && path.metadata()?.len() <= 65536,
        "invalid control suite"
    );
    let data = fs::read(path)?;
    let suite: Suite = serde_json::from_slice(&data)?;
    ensure!(
        suite.feedback.len() <= 128 && suite.swarm.len() <= 256,
        "oversized assessment"
    );
    let hash = sha(&data);
    let mut updates = vec![];
    let mut rotation = Vec::new();
    for p in &cfg.probes {
        if active(c, "feedback", &p.id, "shadow")? == "shadow" {
            rotation.push(p);
        }
    }
    let mut rotating = rotation.len();
    for p in rotation {
        // The last rotating probe already runs on every sweep. Still replay
        // its negative controls so an always-positive detector remains visible.
        let adds_coverage = rotating > 1;
        let event: Option<String> = c
            .query_row(
                "SELECT event FROM cycle_sensors WHERE probe=? AND event IS NOT NULL",
                [&p.id],
                |r| r.get(0),
            )
            .optional()?;
        let Some(evidence) = event else { continue };
        let tests: Vec<_> = suite.feedback.iter().filter(|x| x.probe == p.id).collect();
        if !tests.iter().any(|x| x.finding) || !tests.iter().any(|x| !x.finding) {
            continue;
        }
        ensure!(
            tests.iter().all(|x| token(&x.case))
                && tests.iter().map(|x| &x.case).collect::<BTreeSet<_>>().len() == tests.len(),
            "invalid feedback controls"
        );
        let current = p.current(c)?;
        let mut candidate = Candidate {
            target: "feedback",
            slot: &p.id,
            previous: "shadow",
            proposed: "continuous",
            evidence: &evidence,
            suite: &hash,
            contract: sha(&serde_json::to_vec(&(
                p,
                &current,
                tester(&cfg.team, p),
                cfg.team.unit("testing", &p.id),
                sha(&fs::read(&p.worker)?),
            ))?),
        };
        if !adds_coverage {
            // Keep digests of actionable proposals stable across upgrades.
            candidate.contract = format!("every-sweep/{}", candidate.contract);
        }
        if let Some(result) = consider(c, cfg, candidate, || {
            let (mut fixed, mut regressions) = (0, 0);
            for case in tests {
                ensure!(cfg.permitted()?, "evaluation paused");
                // Outside the occasional shadow slot this check was absent.
                // Only newly caught positives count; every false alarm vetoes.
                if probe(&cfg.team, p, Some(&case.case), &current)? {
                    if case.finding {
                        fixed += 1
                    } else {
                        regressions += 1
                    }
                }
            }
            // A failed control is still a real rejection, even when the
            // requested schedule itself would have no effect.
            if !adds_coverage && fixed > 0 && regressions == 0 {
                return Ok(None);
            }
            Ok(Some((fixed, regressions)))
        })? {
            if result["status"] == "allow" {
                rotating -= 1;
            }
            updates.push(result);
        }
    }
    if let Some(model) = &cfg.strategy_model
        && let Some(result) = design(c, cfg, &suite, &hash, model)?
    {
        updates.push(result);
    }
    for route in &cfg.routes {
        let key = route.key();
        let members = cfg.team.ranked(c, cfg, route)?;
        let previous = members[0].clone();
        let success:Option<(String,String)>=c.query_row(
            "SELECT j.job,a.persona FROM cycle_jobs j JOIN cycle_attempts a ON a.job=j.job
             WHERE j.area=? AND j.code=? AND j.state='merged' AND a.outcome='merged' AND a.n>1
             AND EXISTS(SELECT 1 FROM cycle_attempts b WHERE b.job=j.job AND b.persona=? AND b.outcome IN ('test-failed','review-rejected'))
             AND NOT EXISTS(SELECT 1 FROM cycle_changes ch WHERE ch.target='swarm'
                 AND ch.evidence=j.job AND ch.status='reverted')
             ORDER BY j.rowid DESC LIMIT 1",params![route.area,route.code,previous],|r|Ok((r.get(0)?,r.get(1)?))).optional()?;
        let Some((job, persona)) = success else {
            continue;
        };
        if !members.contains(&persona) || persona == previous {
            continue;
        }
        let cases: Vec<_> = suite
            .swarm
            .iter()
            .filter(|x| x.area == route.area && x.code == route.code)
            .collect();
        if cases.is_empty() {
            continue;
        }
        let candidate = Candidate {
            target: "swarm",
            slot: &key,
            previous: &previous,
            proposed: &persona,
            evidence: &job,
            suite: &hash,
            contract: sha(&serde_json::to_vec(&(
                route,
                &members,
                sha(&fs::read(&route.delivery)?),
            ))?),
        };
        if let Some(result) = consider(c, cfg, candidate, || {
            let (mut fixed, mut regressions) = (0, 0);
            for case in cases {
                match (
                    case.passing.contains(&previous),
                    case.passing.contains(&persona),
                ) {
                    (true, false) => regressions += 1,
                    (false, true) => fixed += 1,
                    _ => {}
                }
            }
            Ok(Some((fixed, regressions)))
        })? {
            updates.push(result);
        }
    }
    Ok(updates)
}

// The operator can revert only the current revision of its own slot. The
// evidence digest remains retired, so the next sweep cannot reapply it.
pub(super) fn revert(c: &mut Connection, cfg: &Config) -> Result<Value> {
    let path = cfg.control.join("rollback");
    if !path.try_exists()? {
        return Ok(Value::Null);
    }
    ensure!(
        path.symlink_metadata()?.is_file() && path.metadata()?.len() <= 128,
        "invalid rollback ticket"
    );
    let data = fs::read_to_string(path)?;
    rollback(c, cfg, data.trim(), false)
}

// A rollback appends a receipt of the undone revision, not the identity of
// the revision that has become active again. Resolve the surviving stack.
pub(super) fn current(c: &Connection, target: &str, slot: &str) -> Result<String> {
    let (digest,expected):(String,String)=c.query_row(
        "SELECT r.digest,ch.proposed FROM cycle_revisions r JOIN cycle_changes ch ON ch.digest=r.digest
         AND ch.target=r.target AND ch.slot=r.slot AND ch.status='allow'
         WHERE r.target=? AND r.slot=? AND r.action='promote' ORDER BY r.version DESC LIMIT 1",
        params![target,slot],|r| Ok((r.get(0)?,r.get(1)?)))?;
    ensure!(
        active(c, target, slot, "")? == expected,
        "inconsistent active revision"
    );
    Ok(digest)
}

pub(super) fn rollback(
    c: &mut Connection,
    cfg: &Config,
    digest: &str,
    quarantine: bool,
) -> Result<Value> {
    let t = c.transaction()?;
    let (target, key, value, state): (String, String, String, String) = t
        .query_row(
            "SELECT target,slot,previous,status FROM cycle_changes WHERE digest=?",
            [digest],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
        )
        .context("unknown rollback digest")?;
    if state == "reverted" {
        return Ok(Value::Null);
    }
    let latest = current(&t, &target, &key)?;
    ensure!(
        latest == digest && state == "allow",
        "only the current revision can be reverted"
    );
    t.execute(
        "UPDATE cycle_changes SET status='reverted' WHERE digest=?",
        [digest],
    )?;
    t.execute("INSERT INTO cycle_revisions(target,slot,value,digest,action,at) VALUES(?,?,?,?,'rollback',?)",params![target,key,value,digest,now()])?;
    if target == "factory" {
        t.execute("UPDATE cycle_changes SET status='superseded' WHERE target='factory' AND status='needs-approval'",[])?;
        t.execute("INSERT OR REPLACE INTO cycle_source_cutoff VALUES(1,(SELECT COALESCE(MAX(id),0) FROM cycle_evidence))",[])?;
    }
    if target == "runtime" {
        runtime::retire(&t)?;
    }
    if quarantine {
        record(
            &t,
            "quarantine",
            "factory",
            if target == "runtime" {
                "runtime-trap"
            } else {
                "source-runtime"
            },
            &format!("trap-{digest}"),
            &json!({"digest":digest}),
        )?;
    }
    cfg.refresh(&t)?;
    t.commit()?;
    Ok(json!({"target":target,"slot":key,"digest":digest,"quarantined":quarantine}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Design {
    steps: Vec<String>,
}

// One new model call at most per sweep. Only a typed action sequence is
// mutable. Never send test fixtures, expected labels or product text.
fn design(
    c: &mut Connection,
    cfg: &Config,
    suite: &Suite,
    hash: &str,
    model: &Model,
) -> Result<Option<Value>> {
    for p in cfg.probes.iter().filter(|p| !p.allowed.is_empty()) {
        let tests: Vec<_> = suite.feedback.iter().filter(|x| x.probe == p.id).collect();
        if !tests.iter().any(|x| x.finding) || !tests.iter().any(|x| !x.finding) {
            continue;
        }
        ensure!(
            tests.iter().all(|x| token(&x.case))
                && tests.iter().map(|x| &x.case).collect::<BTreeSet<_>>().len() == tests.len(),
            "invalid control cases"
        );
        let signal:Option<(String,String,String)>=c.query_row(
            "SELECT evidence,source,signal FROM (
               SELECT evidence,source,json_extract(detail,'$.feedback.code') AS signal, id AS seq, 0 AS priority
               FROM cycle_evidence WHERE area=?1 AND code=?2 AND source IN ('test','review')
               UNION ALL SELECT event_id,source,code,rowid,1 FROM events WHERE area=?1
                 AND source IN ('human','tester','review','runtime','agent-tester') AND code=?2
             ) AS observations WHERE NOT EXISTS(SELECT 1 FROM cycle_designs d WHERE d.probe=?3 AND d.evidence=observations.evidence AND (d.proposed IS NOT NULL OR d.tries>=2))
             ORDER BY priority,seq DESC LIMIT 1",
            params![p.area,p.code,p.id],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?;
        let current = p.current(c)?;
        let previous = serde_json::to_string(&current)?;
        let slot = format!("steps/{}", p.id);
        let mut fresh = false;
        let awaiting:bool=c.query_row("SELECT EXISTS(SELECT 1 FROM cycle_changes WHERE slot=? AND target='feedback' AND status='needs-approval')",[&slot],|r|r.get(0))?;
        if !awaiting && let Some((evidence, source, signal)) = signal {
            ensure!(
                cfg.permitted()? && token(&signal),
                "probe design paused or invalid signal"
            );
            let id = sha(&serde_json::to_vec(&(&p.id, &evidence))?);
            c.execute(
                "INSERT INTO cycle_designs(id,probe,evidence,prior,at) VALUES(?,?,?,?,?)
                 ON CONFLICT(id) DO UPDATE SET prior=excluded.prior,at=excluded.at,tries=cycle_designs.tries+1",
                params![id, p.id, evidence, previous, now()],
            )?;
            let mut req = json!({"role":"design-probe","probe":p.id,"area":p.area,"code":p.code,"allowed":p.allowed,
                "current":current,"source":source,"signal":signal});
            if cfg.team.unit("feedback", "*").is_some() {
                req["persona"] =
                    json!(cfg.team.members("feedback", "*", &["triage".to_string()])[0]);
            }
            let result: Result<Design> = Worker::new(&model.worker)?
                .with_model_config(Some(&model.config))?
                .call_bounded(&req, Duration::from_secs(60));
            match result {
                Ok(proposal) if p.valid(&proposal.steps) && current != proposal.steps => {
                    c.execute(
                        "UPDATE cycle_designs SET proposed=? WHERE id=?",
                        params![serde_json::to_string(&proposal.steps)?, id],
                    )?;
                    fresh = true;
                }
                _ => {
                    return Ok(Some(
                        json!({"target":"feedback","slot":slot,"status":"blocked","reason":"invalid-design"}),
                    ));
                }
            }
        }
        // Keep the exact proposed sequence on a pending human decision.
        let proposals=c.prepare("SELECT evidence,proposed FROM cycle_designs WHERE probe=? AND prior=? AND proposed IS NOT NULL ORDER BY rowid DESC LIMIT 32")?
            .query_map(params![p.id,previous],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?)))?.collect::<rusqlite::Result<Vec<_>>>()?;
        for (evidence, proposed) in proposals {
            let next: Vec<String> = serde_json::from_str(&proposed)?;
            if !p.valid(&next) {
                continue;
            }
            let candidate = Candidate {
                target: "feedback",
                slot: &slot,
                previous: &previous,
                proposed: &proposed,
                evidence: &evidence,
                suite: hash,
                contract: sha(&serde_json::to_vec(&(
                    p,
                    tester(&cfg.team, p),
                    cfg.team.unit("testing", &p.id),
                    sha(&fs::read(&p.worker)?),
                ))?),
            };
            if let Some(decision) = consider(c, cfg, candidate, || {
                let (mut fixed, mut regressions) = (0, 0);
                for case in &tests {
                    ensure!(cfg.permitted()?, "evaluation paused");
                    let before = probe(&cfg.team, p, Some(&case.case), &current)? == case.finding;
                    let after = probe(&cfg.team, p, Some(&case.case), &next)? == case.finding;
                    if !before && after {
                        fixed += 1
                    }
                    if before && !after {
                        regressions += 1
                    }
                }
                Ok(Some((fixed, regressions)))
            })? {
                return Ok(Some(decision));
            }
        }
        if fresh {
            return Ok(None);
        }
    }
    Ok(None)
}
