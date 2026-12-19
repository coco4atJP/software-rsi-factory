//! One bounded attempt per tick. Record the authorized candidate before the
//! Git CAS; recovery reconciles that receipt instead of blindly rerunning it.
use super::*;
use crate::core::delivery;

struct Job<'a> {
    id: String,
    route: &'a Route,
    kind: String,
    state: String,
    attempts: usize,
    limit: usize,
    eligible: Vec<String>,
    owner: Option<String>,
    priority: i64,
    order: (i64, i64, i64, i64),
    input: (String, i64),
    evidence: BTreeSet<String>,
    previous: Value,
    receipt: Value,
}

fn synchronized(c: &Connection, classifier: &str) -> Result<bool> {
    // Both projections cover the same atomic snapshot. In a partial one,
    // failed product classifications are explicitly held at needs-triage.
    Ok(c.query_row(
        "SELECT EXISTS(SELECT 1 FROM (
            SELECT event_count,policy,classifier FROM inbox_cursor
            UNION ALL SELECT event_count,policy,classifier FROM inbox_partial_cursor
         ) WHERE classifier=? AND event_count=(SELECT COUNT(*) FROM events)
           AND policy=(SELECT policy FROM config WHERE slot=1))",
        [classifier],
        |row| row.get(0),
    )?)
}

// The producer is append-only. Unrelated signals may arrive while tests
// run. Count only evidence that the active triage policy binds to this job.
fn inputs(c: &Connection, r: &Route) -> Result<(String, i64)> {
    let policy = crate::core::Policy::load(c)?;
    let mut stmt = c.prepare(
        "SELECT code,COUNT(*) FROM events WHERE area=? AND source!='interaction' GROUP BY code",
    )?;
    let mut rows = stmt.query([&r.area])?;
    let mut count = 0;
    while let Some(row) = rows.next()? {
        if policy.normalize(&row.get::<_, String>(0)?) == r.code {
            count += row.get::<_, i64>(1)?;
        }
    }
    Ok((policy.id().into(), count))
}

// A transport error reserves the current attempt and its owner. Keeping the
// attempt row (rather than deleting and recreating it across polls) also keeps
// the counters seen by the auditor monotonic.
fn reserved(state: &str) -> bool {
    matches!(state, "waiting" | "retrying" | "suspended")
}

fn resume_allowed(cfg: &Config, receipt: &Value) -> Result<bool> {
    let path = cfg.control.join("retry");
    if !path.try_exists()? {
        return Ok(false);
    }
    let meta = path.symlink_metadata()?;
    if !meta.is_file() || meta.len() > 128 {
        return Ok(false);
    }
    let value = fs::read_to_string(path)?;
    Ok(value.trim().len() == 64 && receipt["retry_token"] == value.trim())
}

// Persist delays in controller polls. The CLI runs one poll per --once;
// service mode sleeps for its poll interval. A retry token never grants a merge.
fn retry_due(c: &Connection, id: &str, receipt: &Value) -> Result<bool> {
    let left = receipt["retry_after_polls"]
        .as_u64()
        .context("missing retry delay")?;
    if left == 0 {
        return Ok(true);
    }
    c.execute(
        "UPDATE cycle_jobs SET receipt=json_set(receipt,'$.retry_after_polls',?) WHERE job=?",
        params![left - 1, id],
    )?;
    Ok(false)
}

// A failed pre-authorization replay has no new assessment. Preserve the last
// verified candidate and its attribution, never its authority to merge.
fn unavailable(j: &Job<'_>, reason: &str) -> Value {
    let mut receipt = j.receipt.clone();
    receipt["status"] = json!("blocked");
    receipt["reason"] = json!(reason);
    receipt
}

fn defer(j: &Job<'_>, result: &mut Value, receipt: &mut Value) {
    // A manual resume starts a new window. A controller crash mid-retry
    // counts against the same window as the original adapter outage.
    let count = j.receipt["retry_count"]
        .as_u64()
        .filter(|&n| n < 5)
        .unwrap_or(0)
        + 1;
    if let Some(obj) = receipt.as_object_mut() {
        obj.remove("retry_token");
        obj.remove("retry_after_polls");
    }
    if receipt["input"].is_null() {
        receipt["input"] = json!(j.input);
    }
    receipt["retry_count"] = json!(count);
    if j.state == "waiting"
        || j.receipt["status"] == "needs-approval"
        || j.receipt["approval_required"] == true
    {
        receipt["approval_required"] = json!(true);
    }
    result["feedback"] = json!({"code":receipt["reason"]});
    if count >= 5 {
        result["state"] = json!("suspended");
        // Unique per suspension. A stale operator marker cannot reset the
        // circuit breaker a second time.
        receipt["retry_token"] = json!(sha(uuid::Uuid::new_v4().as_bytes()));
    } else {
        result["state"] = json!("retrying");
        receipt["retry_after_polls"] = json!((1u64 << (count - 1)) - 1);
    }
}

fn publish<'a>(
    c: &Connection,
    cfg: &'a Config,
    classifier: &str,
    budget: usize,
) -> Result<Vec<Job<'a>>> {
    let fresh = synchronized(c, classifier)?;
    let mut offers = Vec::new();
    let mut live = BTreeSet::new();
    let latest: i64 = c.query_row(
        "SELECT COALESCE(MAX(rowid),0) FROM cycle_board",
        [],
        |row| row.get(0),
    )?;
    board::expire(c)?;
    for r in &cfg.routes {
        let mut stmt=c.prepare("SELECT kind,state,evidence_ids FROM factory_issues WHERE area=? AND code=? AND state!='inactive' ORDER BY kind")?;
        let mut rows = stmt.query([&r.area, &r.code])?;
        let mut ids = BTreeSet::<String>::new();
        let mut kinds = BTreeSet::new();
        let mut urgent = false;
        let mut held = false;
        while let Some(row) = rows.next()? {
            let kind: String = row.get(0)?;
            let state: String = row.get(1)?;
            if kind == "friction" {
                continue;
            }
            if cfg.triage.is_some()
                && kind == "product"
                && !matches!(state.as_str(), "backlog" | "prioritized-backlog")
            {
                held = true;
            }
            urgent |= state == "prioritized-backlog";
            kinds.insert(kind);
            ids.extend(serde_json::from_str::<Vec<String>>(
                &row.get::<_, String>(2)?,
            )?);
        }

        let kind = if kinds.contains("product") {
            "product"
        } else {
            "agent-tester"
        }
        .to_owned();
        // A policy-only update can retire an approval without changing the
        // evidence set. Chain the next identity to the retired job, including
        // when the policy switches back. Preserve all pre-board IDs otherwise.
        let retired:Option<String>=c.query_row(
            "SELECT job FROM cycle_jobs WHERE area=? AND code=? AND state='superseded' ORDER BY rowid DESC LIMIT 1",
            params![r.area,r.code],|row|row.get(0)).optional()?;
        let key = if let Some(retired) = retired {
            sha(&serde_json::to_vec(&(
                &cfg.product,
                r.key(),
                &ids,
                inputs(c, r)?,
                retired,
            ))?)
        } else {
            sha(&serde_json::to_vec(&(&cfg.product, r.key(), &ids))?)
        };
        // Preserve the existing budget even when observations arrive during a retry.
        let active:Option<String>=c.query_row("SELECT job FROM cycle_jobs WHERE area=? AND code=? AND state IN ('running','committing','queued','waiting','retrying','suspended') ORDER BY rowid LIMIT 1",
            [&r.area,&r.code],|row|row.get(0)).optional()?;
        let id = active.unwrap_or(key);
        let (state, attempts, previous, receipt): (String, usize, String, Option<String>) = c
            .query_row(
                "SELECT state,attempts,previous,receipt FROM cycle_jobs WHERE job=?",
                [&id],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?)),
            )
            .optional()?
            .unwrap_or_else(|| ("new".into(), 0, "null".into(), None));
        let receipt: Value = serde_json::from_str(receipt.as_deref().unwrap_or("null"))?;
        // A pending candidate was reviewed against a specific snapshot.
        // A later report can keep the same issue kind and route. Retire the
        // prior approval instead of consuming it for the newly grouped job.
        if fresh
            && reserved(&state)
            && let Some(original) = receipt.get("input")
            && original != &json!(inputs(c, r)?)
        {
            c.execute(
                "UPDATE cycle_jobs SET state='superseded',at=? WHERE job=?",
                params![now(), id],
            )?;
            board::finish(
                c,
                &board::ticket(&id, attempts),
                false,
                &json!({"outcome":"inbox-changed"}),
            )?;
            continue;
        }
        let rank = match state.as_str() {
            "committing" | "running" => 0,
            _ if !fresh || held || kinds.is_empty() => continue,
            "waiting"
                if learn::approval(
                    cfg,
                    receipt["digest"]
                        .as_str()
                        .context("missing approval digest")?,
                )? =>
            {
                1
            }
            "retrying" if retry_due(c, &id, &receipt)? => 1,
            "suspended" if resume_allowed(cfg, &receipt)? => 1,
            "queued" => 2,
            "new" if urgent => 3,
            "new" => 4,
            _ => continue,
        };
        let input = inputs(c, r)?;
        // A retry retains its original job ID even if another report changes
        // the ID derived from the grouped issue. Its verified receipt consumes
        // all evidence in that route's snapshot. A recurrence adds an event.
        if state == "new"
            && c.query_row(
                "SELECT EXISTS(SELECT 1 FROM cycle_jobs WHERE area=? AND code=? AND state='merged'
             AND json_extract(receipt,'$.input[0]')=? AND json_extract(receipt,'$.input[1]')=?)",
                params![r.area, r.code, input.0, input.1],
                |row| row.get::<_, bool>(0),
            )?
        {
            continue;
        }
        let mut eligible = cfg.team.ranked(c, cfg, r)?;
        let mut owner = None;
        let mut order = (rank, 0, 0, 0);
        if rank == 1 {
            let original: String = c.query_row(
                "SELECT persona FROM cycle_attempts WHERE job=? AND n=?",
                params![id, attempts],
                |row| row.get(0),
            )?;
            if !eligible.contains(&original) {
                // A changed team may not claim an in-flight approval.
                continue;
            }
            if state == "waiting" {
                board::pending(c, cfg, r, &id, attempts, &original)?;
            }
            owner = Some(original);
        }
        let used = c
            .prepare("SELECT persona FROM cycle_attempts WHERE job=?")?
            .query_map([&id], |row| row.get::<_, String>(0))?
            .collect::<rusqlite::Result<BTreeSet<_>>>()?;
        eligible.retain(|p| !used.contains(p));
        let limit = budget.min(attempts + eligible.len());
        if rank >= 2 {
            let n = attempts + 1;
            if n > limit {
                c.execute(
                    "UPDATE cycle_jobs SET state='exhausted',at=? WHERE job=?",
                    params![now(), id],
                )?;
                continue;
            }
            let slot = board::post(
                c,
                cfg,
                board::Offer {
                    route: r,
                    job: &id,
                    attempt: n,
                    eligible: &eligible,
                    priority: rank,
                },
            )?;
            live.insert(board::ticket(&id, n));
            if cfg.manual_claims && slot.owner.is_none() {
                continue;
            }
            owner = slot.owner;
            // Reconciliation and approvals always win. Explicit claims are
            // short-lived, then retries, urgent work, and ordinary work.
            // After 90s or two board rotations it wins, even when a
            // customized policy indefinitely prefers a different route.
            let age = now().saturating_sub(slot.created);
            order = if owner.is_some() {
                (2, 0, 0, slot.seq)
            } else if age >= 90 || latest.saturating_sub(slot.seq) >= 2 * cfg.routes.len() as i64 {
                (3, 0, 0, slot.seq)
            } else {
                (4, rank, cfg.issue_rank(&r.key())?, slot.seq)
            };
        }
        offers.push(Job {
            id,
            route: r,
            kind,
            state,
            attempts,
            limit,
            eligible,
            owner,
            priority: rank,
            order,
            input,
            evidence: ids,
            previous: serde_json::from_str(&previous)?,
            receipt,
        });
    }
    if fresh {
        board::sweep(c, &live)?;
    }
    offers.sort_by_key(|j| j.order);
    Ok(offers)
}

fn select<'a>(mut offers: Vec<Job<'a>>, cfg: &Config) -> Result<Option<Job<'a>>> {
    let Some(first) = offers.first() else {
        return Ok(None);
    };
    if first.order.0 < 3 || cfg.board_worker.is_none() {
        return Ok(Some(offers.remove(0)));
    }
    let worker = cfg
        .board_worker
        .as_deref()
        .context("missing board worker")?;
    let choices = offers
        .iter()
        .take_while(|j| (j.order.0, j.order.1) == (first.order.0, first.order.1))
        .take(if first.order.0 == 3 { 1 } else { 8 })
        .map(|j| {
            json!({"ticket":board::ticket(&j.id,j.attempts+1),"area":j.route.area,
                "code":j.route.code,"attempt":j.attempts+1,"priority":j.priority,
                "eligible":j.eligible})
        })
        .collect::<Vec<_>>();
    let Some((ticket, who)) = board::pick(cfg, worker, &choices)? else {
        return Ok(None);
    };
    let mut picked = offers
        .into_iter()
        .find(|j| ticket == board::ticket(&j.id, j.attempts + 1))
        .context("offer disappeared")?;
    // A picker does not own a lease. A concurrent CLI claim still wins.
    picked.eligible.sort_by_key(|p| p != &who);
    Ok(Some(picked))
}

fn finish(
    c: &mut Connection,
    cfg: &Config,
    j: &Job<'_>,
    n: usize,
    persona: &str,
    result: &Value,
) -> Result<()> {
    let outcome = result["state"].as_str().context("missing outcome")?;
    let source = match outcome {
        "review-rejected" => "review",
        "test-failed" => "test",
        "merged" => "delivery",
        _ => "controller",
    };
    let state = match outcome {
        "blocked" if result["receipt"]["status"] == "needs-approval" => "waiting",
        // An arrival during review invalidates this candidate, not the
        // operator directions. Rebind them to the next evidence snapshot.
        "blocked" if result["receipt"]["reason"] == "inbox-changed" => "superseded",
        "review-rejected" | "test-failed" | "interrupted" | "adapter-error" if n < j.limit => {
            "queued"
        }
        "review-rejected" | "test-failed" | "interrupted" | "adapter-error" => "exhausted",
        _ => outcome,
    };
    let t = c.transaction()?;
    let previous = if reserved(state) {
        &j.previous
    } else {
        &result["feedback"]
    };
    t.execute(
        "UPDATE cycle_jobs SET state=?,previous=?,receipt=?,at=? WHERE job=?",
        params![
            state,
            previous.to_string(),
            result.get("receipt").map(Value::to_string),
            now(),
            j.id
        ],
    )?;
    t.execute(
        "UPDATE cycle_attempts SET outcome=?,detail=?,at=? WHERE job=? AND n=?",
        params![outcome, result.to_string(), now(), j.id, n],
    )?;
    record(
        &t,
        source,
        &j.route.area,
        &j.route.code,
        &format!("{}-{n}-{outcome}", j.id),
        &json!({"persona":persona,"outcome":outcome,"feedback":result["feedback"]}),
    )?;
    let ticket = board::ticket(&j.id, n);
    board::settle(&t, &ticket, state, &json!({"outcome":outcome,"attempt":n}))?;
    if matches!(source, "test" | "review" | "delivery") {
        board::handoff(&t, &ticket, source, &result["feedback"]["code"])?;
    }
    if state == "queued" {
        let next: Vec<_> = j
            .eligible
            .iter()
            .filter(|p| *p != persona)
            .cloned()
            .collect();
        if !next.is_empty() {
            board::post(
                &t,
                cfg,
                board::Offer {
                    route: j.route,
                    job: &j.id,
                    attempt: n + 1,
                    eligible: &next,
                    priority: 2,
                },
            )?;
        }
    }
    cfg.refresh(&t)?;
    t.commit()?;
    Ok(())
}

pub(super) fn dispatch(
    c: &mut Connection,
    cfg: &Config,
    classifier: &str,
    progress: u64,
    reverted: &mut Value,
) -> Result<Value> {
    let budget = cfg.budget()?;
    let snapshot = c.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    let offers = publish(&snapshot, cfg, classifier, budget)?;
    snapshot.commit()?;
    cfg.checkpoint(c, progress, "dispatch")?;
    let Some(j) = select(offers, cfg)? else {
        return Ok(Value::Null);
    };
    let r = j.route;
    ensure!(
        delivery::product(&r.delivery)? == cfg.product,
        "wrong product for delivery route"
    );
    if matches!(j.state.as_str(), "committing" | "running") {
        let persona: String = c.query_row(
            "SELECT persona FROM cycle_attempts WHERE job=? AND n=?",
            params![j.id, j.attempts],
            |row| row.get(0),
        )?;
        let result = if j.state == "committing" && j.receipt["head"] == delivery::head(&r.delivery)?
        {
            json!({"state":"merged","feedback":{"code":"accepted"},"receipt":j.receipt,"recovered":true})
        } else if j.state == "running" && j.receipt.is_object() {
            // Only reserved rechecks enter running with a receipt. Reuse
            // the original input so publish can retire stale evidence.
            let mut receipt = unavailable(&j, "recheck-interrupted");
            let mut result =
                json!({"job":j.id,"persona":persona,"recovered":true,"swarm":receipt["swarm"]});
            defer(&j, &mut result, &mut receipt);
            result["receipt"] = receipt;
            result
        } else {
            json!({"state":"interrupted","feedback":{"code":"interrupted"}})
        };
        finish(c, cfg, &j, j.attempts, &persona, &result)?;
        return Ok(result);
    }
    let n = if reserved(&j.state) {
        j.attempts
    } else {
        j.attempts + 1
    };
    if n > j.limit {
        let tx = c.transaction()?;
        tx.execute(
            "UPDATE cycle_jobs SET state='exhausted',at=? WHERE job=?",
            params![now(), j.id],
        )?;
        board::finish(
            &tx,
            &board::ticket(&j.id, n),
            false,
            &json!({"outcome":"attempt-budget"}),
        )?;
        tx.commit()?;
        return Ok(json!({"state":"blocked","reason":"attempt-budget","job":j.id}));
    }
    let persona = j
        .owner
        .as_ref()
        .or_else(|| j.eligible.first())
        .context("changed route budget")?;
    if cfg.board_worker.is_some() {
        ensure!(n <= cfg.budget()?, "budget changed during selection");
    }
    let prior = c.query_row(
        "SELECT CASE outcome WHEN 'review-rejected' THEN 1 WHEN 'test-failed' THEN 2 ELSE 3 END FROM cycle_attempts WHERE job=? AND n=?",
        params![j.id,n-1],|r|r.get(0)).optional()?.unwrap_or(0);
    let mut runtime = runtime::Trial::new(cfg, r, n, prior);
    let mut issue = json!({"id":j.id,"area":r.area,"code":r.code,"kind":j.kind,"attempt":n,"persona":persona,"previous":j.previous});
    ensure!(cfg.permitted()?, "delivery paused");
    let tx = c.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    if !synchronized(&tx, classifier)? || inputs(&tx, r)? != j.input
        || (j.state == "suspended" && !resume_allowed(cfg, &j.receipt)?)
        || (cfg.triage.is_some() && tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM factory_issues WHERE area=? AND code=? AND kind='product'
             AND state NOT IN ('inactive','backlog','prioritized-backlog'))",
            params![r.area, r.code], |row| row.get::<_, bool>(0),
        )?)
    {
        return Ok(Value::Null);
    }
    if !board::start(
        &tx,
        &board::ticket(&j.id, n),
        persona,
        j.owner.is_some(),
        &j.state,
    )? {
        return Ok(Value::Null);
    }
    let saved = reserved(&j.state).then(|| j.receipt.to_string());
    tx.execute("INSERT INTO cycle_jobs VALUES(?,?,?,'running',?,'null',?,?)
        ON CONFLICT(job) DO UPDATE SET state='running',attempts=excluded.attempts,receipt=excluded.receipt,at=excluded.at",
        params![j.id,r.area,r.code,n,saved,now()])?;
    intake::attach_job(&tx, &j.id, &j.evidence)?;
    intake::direct(&tx, &j.id, &j.evidence, &mut issue)?;
    // Bind replay to this issue's evidence, never to the most recent unrelated probe.
    let observation: Option<String> = tx
        .query_row(
            "SELECT json_extract(detail,'$.browser') FROM cycle_evidence
         WHERE source='probe' AND area=? AND code=? AND evidence IN (SELECT value FROM json_each(?))
           AND json_type(detail,'$.browser')='object'
         ORDER BY id DESC LIMIT 1",
            params![r.area, r.code, serde_json::to_string(&j.evidence)?],
            |row| row.get(0),
        )
        .optional()?;
    if let Some(data) = observation {
        issue["browser"] = serde_json::from_str(&data)?;
    }
    tx.execute(
        "INSERT OR REPLACE INTO cycle_attempts VALUES(?,?,?,'running','{}',?)",
        params![j.id, n, persona, now()],
    )?;
    cfg.refresh(&tx)?;
    tx.commit()?;
    let mut receipt = Value::Null;
    let hooks = runtime.as_mut().map(|h| h as &mut dyn delivery::Hooks);
    let mut flags = None;
    let outcome = delivery::run_extended(
        &cfg.agents,
        &r.delivery,
        &issue,
        &cfg.cache,
        hooks,
        |files| flags = runtime::observe_flags(cfg, r, files),
        |change| {
            ensure!(change.product == cfg.product, "wrong product in receipt");
            let digest = sha(&serde_json::to_vec(&(&issue, change, &j.input))?);
            let mut decision = cfg.gate(&json!({"target":"product","digest":digest,"paths":change.paths,"attempts":n,"fixed":1,"regressions":0}))?;
            if decision.status == "allow"
                && (delivery::needs_human(change)
                    || j.state == "waiting"
                    || j.receipt["approval_required"] == true)
            {
                if learn::approval(cfg, &digest)? {
                    decision.reason = "operator-approved".into();
                } else {
                    decision.status = "needs-approval".into();
                    decision.reason = "risk-threshold".into();
                }
            }
            receipt = json!({"digest":digest,"input":j.input,"status":decision.status,
                "reason":decision.reason,"base":change.base,"head":change.head,"paths":change.paths,
                "grade":change.audit.grade,"grade_source":delivery::grade_source(change)});
            if delivery::needs_human(change) {
                receipt["approval_required"] = json!(true);
            }
            if decision.status != "allow" {
                return Ok(false);
            }
            let commit = c.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
            if inputs(&commit, r)? != j.input {
                receipt["status"] = json!("blocked");
                receipt["reason"] = json!("inbox-changed");
                return Ok(false);
            }
            commit.execute(
                "UPDATE cycle_jobs SET state='committing',receipt=? WHERE job=?",
                params![receipt.to_string(), j.id],
            )?;
            commit.commit()?;
            Ok(true)
        },
    );
    let mut result = match outcome {
        Ok(result) => result,
        Err(_) if runtime.as_ref().is_some_and(|h| h.trapped) => {
            use delivery::Hooks;
            let trial = runtime.as_ref().context("missing failed runtime")?;
            trial.check_grant()?;
            *reverted = learn::rollback(c, cfg, trial.digest(), true)?;
            json!({"state":"adapter-error","feedback":{"code":"runtime-trap"}})
        }
        Err(e)
            if matches!(
                e.downcast_ref::<delivery::AdapterError>(),
                Some(delivery::AdapterError::Unavailable)
            ) && receipt.is_null() =>
        {
            receipt = unavailable(&j, "adapter-unavailable");
            json!({})
        }
        Err(e) => {
            // After an authorized Git write, leave the receipt for reconciliation.
            if receipt["status"] != "allow" {
                finish(
                    c,
                    cfg,
                    &j,
                    n,
                    persona,
                    &json!({"state":"adapter-error","feedback":{"code":"adapter-error"}}),
                )?;
            }
            return Err(e.context("product delivery failed"));
        }
    };
    if let Some(h) = runtime {
        result["runtime"] = h.trace();
    }
    if let Some(flags) = flags {
        result["flags"] = flags;
    }
    result["job"] = json!(j.id);
    result["persona"] = json!(persona);
    // A replay verifies the same cached bytes without dispatching proposers.
    // Keep the original attribution only for that exact base and verified head.
    if result["swarm"].is_null()
        && !j.receipt["swarm"].is_null()
        && !j.receipt["head"].is_null()
        && receipt["head"] == j.receipt["head"]
        && receipt["base"] == j.receipt["base"]
    {
        result["swarm"] = j.receipt["swarm"].clone();
    }
    if !result["swarm"].is_null() && !receipt.is_null() {
        receipt["swarm"] = result["swarm"].clone();
    }
    if let Some(key) = result.get("candidate") {
        receipt["candidate"] = key.clone();
    }
    if receipt["status"] == "blocked"
        && matches!(
            receipt["reason"].as_str(),
            Some("model-unavailable" | "adapter-unavailable")
        )
    {
        defer(&j, &mut result, &mut receipt);
    }
    if !receipt.is_null() {
        result["receipt"] = receipt;
    }
    finish(c, cfg, &j, n, persona, &result)?;
    Ok(result)
}
