//! Work is published here before dispatch. A reservation chooses a worker,
//! never the verifier, the attempt budget, the patch, or its authorization.
use super::*;
use rusqlite::TransactionBehavior::Immediate;

const LEASE: i64 = 120;

pub(super) fn init(c: &Connection) -> Result<()> {
    c.execute_batch(
        "CREATE TABLE IF NOT EXISTS cycle_board(
            ticket TEXT PRIMARY KEY,department TEXT NOT NULL,unit TEXT NOT NULL,
            area TEXT NOT NULL,code TEXT NOT NULL,job TEXT NOT NULL,
            attempt INTEGER NOT NULL,priority INTEGER NOT NULL,eligible TEXT NOT NULL,
            state TEXT NOT NULL,owner TEXT,expires_at INTEGER,
            created_at INTEGER NOT NULL,updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS cycle_board_state ON cycle_board(state,department);
        CREATE TABLE IF NOT EXISTS cycle_board_events(
            id INTEGER PRIMARY KEY,ticket TEXT NOT NULL,department TEXT NOT NULL,
            at INTEGER NOT NULL,event TEXT NOT NULL,owner TEXT,
            area TEXT NOT NULL,code TEXT NOT NULL,detail TEXT NOT NULL
        );",
    )?;
    Ok(())
}

fn log(c: &Connection, ticket: &str, event: &str, detail: &Value) -> Result<()> {
    c.execute(
        "INSERT INTO cycle_board_events(ticket,department,at,event,owner,area,code,detail)
         SELECT ticket,department,?,?,owner,area,code,? FROM cycle_board WHERE ticket=?",
        params![now(), event, detail.to_string(), ticket],
    )?;
    // The board is a bounded operational feed. cycle_attempts and cycle_evidence
    // remain the durable history. Periodic passing tests must not fill the disk.
    if c.last_insert_rowid() % 128 == 0 {
        c.execute("DELETE FROM cycle_board_events WHERE id <= (SELECT MAX(id)-2048 FROM cycle_board_events)", [])?;
    }
    Ok(())
}

pub(super) fn status(c: &Connection) -> Result<Value> {
    let mut view = json!({"tickets":[],"events":[],"open":0,"claimed":0,"running":0,"waiting":0,"retrying":0,"suspended":0});
    if !c.table_exists(None, "cycle_board")? {
        return Ok(view);
    }
    let time = now();
    let mut tickets = c.prepare(
        "SELECT json_object('ticket',ticket,'department',department,'unit',unit,
         'area',area,'code',code,'job',job,'attempt',attempt,'priority',priority,
         'eligible',json(eligible),'state',state,'owner',owner,'expires_at',expires_at,
         'created_at',created_at,'updated_at',updated_at)
         FROM cycle_board ORDER BY state IN ('open','claimed','running','waiting','retrying','suspended') DESC,
         updated_at DESC,rowid DESC LIMIT 128",
    )?;
    let mut current = vec![];
    for row in tickets.query_map([], |r| r.get::<_, String>(0))? {
        let mut item: Value = serde_json::from_str(&row?)?;
        if item["state"] == "claimed" && item["expires_at"].as_i64().is_none_or(|v| v <= time) {
            item["state"] = json!("open");
            item["owner"] = Value::Null;
            item["expires_at"] = Value::Null;
        }
        let state = item["state"].as_str().context("missing ticket state")?;
        if let Some(n) = view[state].as_u64() {
            view[state] = json!(n + 1);
        }
        current.push(item);
    }
    view["tickets"] = Value::Array(current);
    let mut events = c.prepare(
        "SELECT json_object('id',id,'ticket',ticket,'department',department,'at',at,
         'event',event,'owner',owner,'area',area,'code',code,'detail',json(detail))
         FROM cycle_board_events ORDER BY id DESC LIMIT 64",
    )?;
    let history = events
        .query_map([], |r| r.get::<_, String>(0))?
        .map(|row| Ok(serde_json::from_str::<Value>(&row?)?))
        .collect::<Result<Vec<_>>>()?;
    view["events"] = Value::Array(history);
    Ok(view)
}

pub(super) fn expire(c: &Connection) -> Result<()> {
    let ids = c
        .prepare("SELECT ticket FROM cycle_board WHERE state='claimed' AND expires_at<=?")?
        .query_map([now()], |r| r.get::<_, String>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    for id in ids {
        reopen(c, &id, "expired")?;
    }
    Ok(())
}

fn reopen(c: &Connection, id: &str, event: &str) -> Result<()> {
    log(c, id, event, &json!({}))?;
    c.execute("UPDATE cycle_board SET state='open',owner=NULL,expires_at=NULL,updated_at=? WHERE ticket=?",
        params![now(), id])?;
    Ok(())
}

pub(super) fn action(
    c: &mut Connection,
    cfg: &Config,
    action: &str,
    persona: Option<&str>,
    ticket: Option<&str>,
) -> Result<Value> {
    if action == "list" {
        let tx = c.transaction()?;
        return status(&tx);
    }
    let id = ticket
        .filter(|s| token(s))
        .context("missing or invalid ticket")?;
    let who = persona
        .filter(|s| token(s))
        .context("missing or invalid persona")?;
    let tx = c.transaction_with_behavior(Immediate)?;
    expire(&tx)?;
    match action {
        "claim" => {
            ensure!(cfg.permitted()?, "claims paused");
            let (area,code):(String,String)=tx.query_row(
                "SELECT area,code FROM cycle_board WHERE ticket=? AND state='open' AND department='engineering'",
                [id], |r|Ok((r.get(0)?,r.get(1)?))).context("ticket unavailable")?;
            let route = cfg
                .routes
                .iter()
                .find(|r| r.area == area && r.code == code)
                .context("route no longer active")?;
            ensure!(
                cfg.team
                    .members("engineering", &route.key(), &route.personas)
                    .iter()
                    .any(|id| id == who),
                "persona outside active team"
            );
            let time = now();
            ensure!(
                tx.execute(
                    "UPDATE cycle_board SET state='claimed',owner=?1,expires_at=?2,updated_at=?3
                     WHERE ticket=?4 AND state='open' AND department='engineering'
                     AND ?1 IN (SELECT value FROM json_each(eligible))",
                    params![who, time + LEASE, time, id],
                )? == 1,
                "ticket unavailable or persona not eligible"
            );
            log(&tx, id, "claimed", &json!({"lease_seconds":LEASE}))?;
        }
        "release" => {
            ensure!(tx.query_row("SELECT EXISTS(SELECT 1 FROM cycle_board WHERE ticket=? AND state='claimed' AND owner=?)",
                [id,who], |r| r.get::<_,bool>(0))?, "no active claim for that persona");
            reopen(&tx, id, "released")?;
        }
        _ => anyhow::bail!("unknown board action"),
    }
    let result = status(&tx)?;
    tx.commit()?;
    Ok(result)
}

pub(super) fn ticket(job: &str, attempt: usize) -> String {
    sha(format!("{job}/{attempt}").as_bytes())
}

/// Called by the single controller at the start of dispatch. Active leases
/// are revoked when the next issue snapshot no longer offers that work.
pub(super) fn sweep(c: &Connection, live: &BTreeSet<String>) -> Result<()> {
    let active = c.prepare("SELECT ticket FROM cycle_board WHERE department='engineering' AND state IN ('open','claimed')")?
        .query_map([], |r| r.get::<_, String>(0))?.collect::<rusqlite::Result<Vec<_>>>()?;
    for id in active {
        if !live.contains(&id) {
            log(c, &id, "withdrawn", &json!({}))?;
            c.execute(
                "UPDATE cycle_board SET state='stale',expires_at=NULL,updated_at=? WHERE ticket=?",
                params![now(), id],
            )?;
        }
    }
    Ok(())
}

pub(super) struct Offer<'a> {
    pub route: &'a Route,
    pub job: &'a str,
    pub attempt: usize,
    pub eligible: &'a [String],
    pub priority: i64,
}

pub(super) struct Slot {
    pub owner: Option<String>,
    pub created: i64,
    pub seq: i64,
}

pub(super) fn post(c: &Connection, cfg: &Config, offer: Offer<'_>) -> Result<Slot> {
    let r = offer.route;
    let id = ticket(offer.job, offer.attempt);
    let time = now();
    let members = serde_json::to_string(&offer.eligible)?;
    let unit = cfg
        .team
        .unit("engineering", &r.key())
        .unwrap_or("engineering");
    let inserted = c.execute(
        "INSERT INTO cycle_board(ticket,department,unit,area,code,job,attempt,priority,eligible,state,created_at,updated_at)
         VALUES(?,'engineering',?,?,?,?,?,?,?,'open',?,?)
         ON CONFLICT(ticket) DO UPDATE SET state='open',owner=NULL,expires_at=NULL,
         unit=excluded.unit,eligible=excluded.eligible,priority=excluded.priority,updated_at=excluded.updated_at
         WHERE state='stale'",
        params![id,unit,r.area,r.code,offer.job,offer.attempt,offer.priority,members,time,time],
    )?;
    if inserted == 1 {
        log(c, &id, "posted", &json!({"attempt":offer.attempt}))?;
    }
    let mut slot = c.query_row("SELECT owner,created_at,rowid FROM cycle_board WHERE ticket=? AND state IN ('open','claimed')",
        [&id], |r| Ok(Slot{owner:r.get(0)?,created:r.get(1)?,seq:r.get(2)?}))?;
    if slot
        .owner
        .as_ref()
        .is_some_and(|p| !offer.eligible.contains(p))
    {
        reopen(c, &id, "ineligible")?;
        slot.owner = None;
    }
    c.execute(
        "UPDATE cycle_board SET eligible=?1,priority=?2,unit=?3,updated_at=?4 WHERE ticket=?5
         AND (eligible!=?1 OR priority!=?2 OR unit!=?3)",
        params![members, offer.priority, unit, time, id],
    )?;
    Ok(slot)
}

/// Revalidate the reservation and consume it in the SAME short transaction
/// as the attempt. While a selector thinks, another agent may claim/release.
pub(super) fn start(
    c: &Connection,
    id: &str,
    who: &str,
    reserved: bool,
    job_state: &str,
) -> Result<bool> {
    let expected = match job_state {
        "waiting" | "retrying" | "suspended" => job_state,
        _ if reserved => "claimed",
        _ => "open",
    };
    let n = c.execute(
        "UPDATE cycle_board SET state='running',owner=?1,updated_at=?2,expires_at=NULL
         WHERE ticket=?3 AND state=?4 AND (state='open' OR owner=?1)
         AND (state!='claimed' OR expires_at>?2)
         AND ?1 IN (SELECT value FROM json_each(eligible))",
        params![who, now(), id, expected],
    )?;
    if n == 1 {
        log(
            c,
            id,
            "started",
            &json!({"reserved":reserved,"approval":expected == "waiting"}),
        )?;
    }
    Ok(n == 1)
}

pub(super) fn finish(c: &Connection, id: &str, waiting: bool, detail: &Value) -> Result<()> {
    settle(c, id, if waiting { "waiting" } else { "done" }, detail)
}

pub(super) fn settle(c: &Connection, id: &str, state: &str, detail: &Value) -> Result<()> {
    let (state, event) = match state {
        "waiting" | "retrying" | "suspended" => (state, state),
        _ => ("done", "finished"),
    };
    c.execute(
        "UPDATE cycle_board SET state=?,expires_at=NULL,updated_at=? WHERE ticket=?",
        params![state, now(), id],
    )?;
    log(c, id, event, detail)
}

/// A recurring department task occupies one slot. A new sweep can recover
/// a crashed test/feedback worker because the controller lock is exclusive.
pub(super) fn service(
    c: &mut Connection,
    cfg: &Config,
    probe: Option<(&str, &str, &str)>,
) -> Result<(String, String)> {
    let (department, key, area, code, default) = match probe {
        Some((key, area, code)) => ("testing", key, area, code, "tester"),
        None => ("feedback", "*", "factory", "feedback", "triage"),
    };
    let id = sha(format!("{department}/{key}").as_bytes());
    let members = cfg.team.members(department, key, &[default.to_string()]);
    ensure!(!members.is_empty(), "empty department");
    let unit = cfg.team.unit(department, key).unwrap_or(department);
    let tx = c.transaction_with_behavior(Immediate)?;
    let turn: usize = tx.query_row(
        "SELECT COALESCE((SELECT attempt FROM cycle_board WHERE ticket=?),0)",
        [&id],
        |r| r.get(0),
    )?;
    let owner = members[0].clone();
    let time = now();
    tx.execute("INSERT INTO cycle_board(ticket,department,unit,area,code,job,attempt,priority,eligible,state,owner,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,0,?,'running',?,?,?)
        ON CONFLICT(ticket) DO UPDATE SET unit=excluded.unit,area=excluded.area,code=excluded.code,
        eligible=excluded.eligible,state='running',owner=excluded.owner,attempt=excluded.attempt,updated_at=excluded.updated_at",
        params![id,department,unit,area,code,key,turn+1,serde_json::to_string(&members)?,owner,time,time])?;
    log(
        &tx,
        &id,
        "started",
        &json!({"turn":turn+1,"unit":unit,"task":key}),
    )?;
    tx.commit()?;
    Ok((id, owner))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pick {
    ticket: String,
    persona: String,
}

/// Only bounded, de-identified job metadata crosses the picker boundary.
/// The worker may abstain by returning null. It cannot manufacture an issue.
pub(super) fn pick(
    cfg: &Config,
    worker: &Path,
    offers: &[Value],
) -> Result<Option<(String, String)>> {
    ensure!(cfg.permitted()?, "board selection paused");
    let mut batch = offers;
    let req = loop {
        ensure!(!batch.is_empty(), "no offer fits board request");
        let req = json!({"role":"pick-ticket","offers":batch});
        if serde_json::to_vec(&req)?.len() < crate::core::model_worker::MAX_REQUEST_BYTES {
            break req;
        }
        batch = &batch[..batch.len() - 1];
    };
    let pick: Option<Pick> = Worker::new(worker)?
        .with_model_config(cfg.board_config.as_deref())?
        .call_bounded(&req, Duration::from_secs(12))?;
    let Some(pick) = pick else { return Ok(None) };
    ensure!(
        batch.iter().any(|o| o["ticket"] == pick.ticket
            && o["eligible"]
                .as_array()
                .is_some_and(|ids| ids.iter().any(|id| id == &pick.persona))),
        "board picker returned an unoffered ticket or persona"
    );
    Ok(Some((pick.ticket, pick.persona)))
}

/// One-way evidence handoff. Independent verification still runs within the
/// trusted delivery adapter, outside the proposer and board's authority.
pub(super) fn handoff(c: &Connection, id: &str, source: &str, signal: &Value) -> Result<()> {
    log(
        c,
        id,
        "handoff",
        &json!({"to":"feedback","source":source,"signal":signal}),
    )
}

// Before cycle_board existed there could already be an operator approval
// in flight. Preserve the original persona and digest for its recheck.
pub(super) fn pending(
    c: &Connection,
    cfg: &Config,
    r: &Route,
    job: &str,
    n: usize,
    who: &str,
) -> Result<()> {
    let id = ticket(job, n);
    let unit = cfg
        .team
        .unit("engineering", &r.key())
        .unwrap_or("engineering");
    c.execute("INSERT OR IGNORE INTO cycle_board(ticket,department,unit,area,code,job,attempt,priority,eligible,state,owner,created_at,updated_at)
        VALUES(?,'engineering',?,?,?,?,?,1,?,'waiting',?,?,?)",
        params![id,unit,r.area,r.code,job,n,json!([who]).to_string(),who,now(),now()])?;
    Ok(())
}
