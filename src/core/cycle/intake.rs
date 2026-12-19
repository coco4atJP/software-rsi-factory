//! Local operator intake. A request contributes ordinary evidence, never a grant.
use super::*;
use rusqlite::TransactionBehavior;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS cycle_operator_requests(
    event_id TEXT PRIMARY KEY REFERENCES events(event_id),
    note TEXT NOT NULL,
    submitted_at INTEGER NOT NULL,
    job TEXT REFERENCES cycle_jobs(job)
);
CREATE TABLE IF NOT EXISTS cycle_operator_directions(
    event_id TEXT PRIMARY KEY REFERENCES cycle_operator_requests(event_id),
    desired_behavior TEXT NOT NULL,
    acceptance_criteria TEXT NOT NULL
)";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    id: String,
    area: String,
    code: String,
    #[serde(default)]
    note: String,
    #[serde(default)]
    desired_behavior: String,
    #[serde(default)]
    acceptance_criteria: String,
    #[serde(default)]
    share_with_workers: bool,
}

impl Request {
    fn valid(&self) -> bool {
        self.id.len() == 32
            && self
                .id
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            && token(&self.area)
            && token(&self.code)
            && [
                &self.note,
                &self.desired_behavior,
                &self.acceptance_criteria,
            ]
            .iter()
            .all(|text| {
                text.chars().count() <= 500
                    && text
                        .chars()
                        .all(|ch| !ch.is_control() || matches!(ch, '\n' | '\r' | '\t'))
            })
            && if self.share_with_workers {
                !self.desired_behavior.trim().is_empty()
            } else {
                self.desired_behavior.trim().is_empty()
                    && self.acceptance_criteria.trim().is_empty()
            }
    }
}

pub struct Intake {
    product: String,
    routes: BTreeSet<(String, String)>,
    triage: bool,
    manual: bool,
}

fn product_matches(c: &Connection, product: &str) -> Result<bool> {
    Ok(c.query_row(
        "SELECT EXISTS(SELECT 1 FROM feedback_product WHERE id=1 AND name=?1)",
        [product],
        |row| row.get(0),
    )?)
}

impl Intake {
    pub fn open(path: &Path, config: &Path) -> Result<Self> {
        let cfg = Config::load(config)?;
        let c = db(path)?;
        c.execute_batch(include_str!("schema.sql"))?;
        c.execute_batch(SCHEMA)?;
        Ok(Self {
            product: cfg.product,
            triage: cfg.triage.is_some(),
            manual: cfg.manual_claims,
            routes: cfg.routes.into_iter().map(|r| (r.area, r.code)).collect(),
        })
    }

    /// None means the input is invalid or reused with different content.
    pub fn submit(&self, path: &Path, input: Request) -> Result<Option<String>> {
        if !input.valid()
            || !self
                .routes
                .contains(&(input.area.clone(), input.code.clone()))
        {
            return Ok(None);
        }
        let mut c = db(path)?;
        let tx = c.transaction_with_behavior(TransactionBehavior::Immediate)?;
        ensure!(
            product_matches(&tx, &self.product)?,
            "cycle product not bound"
        );
        let event_id = format!("op-{}", input.id);
        let note = input.note.trim();
        let goal = input.desired_behavior.trim();
        let criteria = input.acceptance_criteria.trim();
        let stored = tx
            .query_row(
                "SELECT r.note=?2 AND e.area=?3 AND e.code=?4
                        AND COALESCE(d.desired_behavior,'')=?5 AND COALESCE(d.acceptance_criteria,'')=?6
                 FROM cycle_operator_requests r JOIN events e ON e.event_id=r.event_id
                 LEFT JOIN cycle_operator_directions d ON d.event_id=r.event_id WHERE r.event_id=?1",
                params![event_id,note,input.area,input.code,goal,criteria],
                |row| row.get::<_,bool>(0),
            )
            .optional()?;
        if let Some(same) = stored {
            return Ok(same.then_some(event_id));
        }
        // Use the exact configured route, not a different route redirected by a policy alias.
        if crate::core::Policy::load(&tx)?.normalize(&input.code) != input.code {
            return Ok(None);
        }
        // Bound the batch at admission, never silently drop an accepted request.
        if input.share_with_workers
            && tx.query_row(
                "SELECT COUNT(*) FROM cycle_operator_directions d
               JOIN events e ON e.event_id=d.event_id
               JOIN cycle_operator_requests r ON r.event_id=e.event_id
               LEFT JOIN cycle_jobs j ON j.job=r.job
             WHERE e.area=? AND e.code=? AND (r.job IS NULL OR j.state IN
             ('running','committing','queued','waiting','superseded','retrying','suspended'))",
                params![input.area, input.code],
                |row| row.get::<_, usize>(0),
            )? >= 5
        {
            return Ok(None);
        }
        let inserted = put(
            &tx,
            &Event {
                event_id: event_id.clone(),
                source: "human".into(),
                area: input.area,
                code: input.code,
            },
        )?;
        if !inserted {
            // An independently collected event is not an operator receipt.
            return Ok(None);
        }
        tx.execute(
            "INSERT INTO cycle_operator_requests(event_id,note,submitted_at) VALUES (?1,?2,?3)",
            params![event_id, note, now()],
        )?;
        if input.share_with_workers {
            tx.execute(
                "INSERT INTO cycle_operator_directions VALUES (?1,?2,?3)",
                params![event_id, goal, criteria],
            )?;
        }
        tx.commit()?;
        Ok(Some(event_id))
    }

    pub fn status(&self, path: &Path) -> Result<Value> {
        let c = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        c.busy_timeout(Duration::from_secs(2))?;
        let bound = product_matches(&c, &self.product)?;
        let mut items = Vec::new();
        if bound {
            let mut stmt = c.prepare(
                "SELECT r.event_id,e.area,e.code,r.note,r.submitted_at,j.state,j.attempts,
                  j.job,
                  (SELECT i.state FROM factory_issues i
                   WHERE i.area=e.area AND i.code=e.code AND i.kind='product'
                    AND i.state!='inactive'
                    AND EXISTS(SELECT 1 FROM json_each(i.evidence_ids) WHERE value=e.event_id)),
                  d.desired_behavior,d.acceptance_criteria,json_extract(j.receipt,'$.retry_after_polls'),
                  json_array_length(a.detail,'$.swarm.seats'),json_extract(a.detail,'$.swarm.winner'),
                  COALESCE(json_extract(j.receipt,'$.grade'),json_extract(a.detail,'$.grade')),
                  COALESCE(json_extract(j.receipt,'$.grade_source'),json_extract(a.detail,'$.grade_source'))
                 FROM cycle_operator_requests r JOIN events e ON e.event_id=r.event_id
                   LEFT JOIN cycle_jobs j ON j.job=r.job
                   LEFT JOIN cycle_operator_directions d ON d.event_id=r.event_id
                   LEFT JOIN cycle_attempts a ON a.job=j.job AND a.n=j.attempts
                 ORDER BY r.rowid DESC LIMIT 20",
            )?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let state = row.get::<_, Option<String>>(5)?;
                let triage = row.get::<_, Option<String>>(8)?;
                items.push(json!({
                    "id":row.get::<_,String>(0)?, "area":row.get::<_,String>(1)?,
                    "code":row.get::<_,String>(2)?, "note":row.get::<_,String>(3)?,
                    "submitted_at":row.get::<_,i64>(4)?,
                    "desired_behavior":row.get::<_,Option<String>>(9)?,
                    "acceptance_criteria":row.get::<_,Option<String>>(10)?,
                    "retry_after_polls":row.get::<_,Option<u64>>(11)?,
                    "seat_count":row.get::<_,Option<u64>>(12)?,
                    "selected_seat":row.get::<_,Option<String>>(13)?.filter(|id|token(id)),
                    "grade":row.get::<_,Option<String>>(14)?.filter(|s| matches!(s.as_str(),"low"|"medium"|"high"|"critical"|"unknown")),
                    "grade_source":row.get::<_,Option<String>>(15)?.filter(|s| matches!(s.as_str(),"fallback"|"decision"|"offline")),
                    "state":state.unwrap_or_else(|| if self.triage && triage.as_deref().is_some_and(|x| x!="backlog" && x!="prioritized-backlog") {
                        "triage".into()
                    } else if self.manual && triage.is_some() {
                        "manual".into()
                    } else { "received".into() }),
                    "attempts":row.get::<_,Option<i64>>(6)?.unwrap_or(0),
                    "job":row.get::<_,Option<String>>(7)?,
                }));
            }
        }
        let last_cycle = if bound {
            c.query_row(
                "SELECT json_extract(summary,'$.at') FROM cycle_status WHERE id=1",
                [],
                |row| row.get::<_, Option<i64>>(0),
            )
            .optional()?
            .flatten()
        } else {
            None
        };
        Ok(
            json!({"ready":bound,"last_cycle":last_cycle,"routes":self.routes,"items":items,"product":self.product,
            "triage_configured":self.triage,"manual_claims":self.manual}),
        )
    }
}

// Bind evidence from the snapshot that passed the dispatch recheck.
// Do not attribute new reports to a terminal job by route alone.
pub(super) fn attach_job(c: &Connection, job: &str, evidence: &BTreeSet<String>) -> Result<()> {
    c.execute_batch(SCHEMA)?;
    c.execute(
        "UPDATE cycle_operator_requests SET job=?1
         WHERE (job IS NULL OR job IN (SELECT job FROM cycle_jobs WHERE state='superseded'))
         AND event_id IN (SELECT value FROM json_each(?2))",
        params![job, serde_json::to_string(evidence)?],
    )?;
    Ok(())
}

/// Only explicitly shared fields from this job's current, rechecked evidence
/// may enter the delivery contract. Keep the receipt, note and grants out.
pub(super) fn direct(
    c: &Connection,
    job: &str,
    evidence: &BTreeSet<String>,
    issue: &mut Value,
) -> Result<()> {
    let mut stmt = c.prepare(
        "SELECT d.desired_behavior,d.acceptance_criteria
         FROM cycle_operator_directions d JOIN cycle_operator_requests r ON r.event_id=d.event_id
         JOIN events e ON e.event_id=r.event_id
         WHERE r.job=?1 AND e.area=?2 AND e.code=?3
           AND r.event_id IN (SELECT value FROM json_each(?4)) ORDER BY r.rowid",
    )?;
    let data = stmt
        .query_map(
            params![
                job,
                issue["area"].as_str(),
                issue["code"].as_str(),
                serde_json::to_string(evidence)?
            ],
            |row| {
                Ok(json!({"desired_behavior":row.get::<_,String>(0)?,
            "acceptance_criteria":row.get::<_,String>(1)?}))
            },
        )?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    ensure!(data.len() <= 5, "too many active directions");
    if !data.is_empty() {
        issue["directions"] = Value::Array(data);
    }
    Ok(())
}
