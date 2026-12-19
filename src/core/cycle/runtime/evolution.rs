//! Proposals are data. Evaluate against operator-owned examples without calling
//! a live model or executing a returned action. Spend at most one proposal per
//! new incident; a pending grant always refers to an immutable proposal.
use super::*;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Case {
    point: u8,
    attempt: u8,
    prior: u8,
    data: String,
    attention: bool,
    expected: i32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    source: String,
}

fn validate(s: &Settings, cases: &[Case]) -> Result<()> {
    ensure!(
        (2..=64).contains(&cases.len())
            && cases.iter().all(|c| c.data.len() <= 65536
                && c.point <= 3
                && c.prior <= 3
                && (if c.point == 3 {
                    s.scan.is_some() && c.attempt == 0 && c.prior == 0
                } else {
                    (1..=8).contains(&c.attempt)
                })
                && s.valid(c.point, c.expected)),
        "invalid runtime test"
    );
    for p in 0..=if s.scan.is_some() { 3 } else { 2 } {
        ensure!(
            cases.iter().any(|c| c.point == p && c.expected == 0),
            "each enabled hook needs a normal control"
        );
    }
    ensure!(
        cases.iter().any(|c| c.expected != 0),
        "missing positive control"
    );
    Ok(())
}

struct Replay {
    wasm: String,
    correct: Vec<bool>,
}

fn replay(
    s: &Settings,
    source: &str,
    cases: &[Case],
    expected_wasm: Option<&str>,
) -> Result<Replay> {
    let rows: Vec<_> = cases
        .iter()
        .flat_map(|c| [-1, 0, 1].map(|a| (c.point, c.attempt, c.prior, a, c.data.as_str())))
        .collect();
    let output = s.run_pinned(source, &rows, expected_wasm)?;
    let mut correct = vec![];
    for (c, result) in cases.iter().zip(output.scores.as_chunks::<3>().0) {
        let action = if result[0] == 2 {
            ensure!(
                s.decision.is_some() && result[1..].iter().all(|&x| s.valid(c.point, x)),
                "invalid advice transition"
            );
            result[1 + usize::from(c.attention)]
        } else {
            result[0]
        };
        ensure!(s.valid(c.point, action), "invalid runtime action");
        correct.push(action == c.expected);
    }
    Ok(Replay {
        wasm: output.wasm_sha256,
        correct,
    })
}

pub(in crate::core::cycle) fn retire(c: &Connection) -> Result<()> {
    c.execute("UPDATE cycle_changes SET status='superseded' WHERE target='runtime' AND status='needs-approval'",[])?;
    c.execute("INSERT OR REPLACE INTO cycle_runtime_cutoff VALUES(1,(SELECT COALESCE(MAX(id),0) FROM cycle_evidence))",[])?;
    Ok(())
}

fn propose(
    c: &Connection,
    cfg: &Config,
    s: &Settings,
    previous: &str,
) -> Result<Option<(String, String)>> {
    let local = s.proposal.as_ref().map(|p| file(p, 8192)).transpose()?;
    let pending:Option<(String,String,String)>=c.query_row(
        "SELECT digest,evidence,proposed FROM cycle_changes WHERE target='runtime' AND status='needs-approval' ORDER BY rowid DESC LIMIT 1",
        [],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?;
    if let Some((id, evidence, source)) = pending {
        if local.as_ref().is_none_or(|v| v == &source) {
            return Ok(runtime_granted(&cfg.control, &id)?.then_some((evidence, source)));
        }
        c.execute(
            "UPDATE cycle_changes SET status='superseded' WHERE digest=?",
            [id],
        )?;
    }
    if s.learn_json {
        return synthesis::derive_guard(c, &s.routes[0], previous);
    }
    let design = local
        .as_ref()
        .map_or_else(|| "model".to_owned(), |v| sha(v.as_bytes()));
    let signal:Option<(String,String)>=c.query_row(
        "SELECT e.evidence,e.source FROM cycle_evidence e
        WHERE e.id > COALESCE((SELECT seq FROM cycle_runtime_cutoff WHERE id=1),0)
        AND e.source IN ('test','review','probe')
        AND e.area||'/'||e.code IN (SELECT value FROM json_each(?))
        AND NOT EXISTS(SELECT 1 FROM cycle_runtime_trials t WHERE t.evidence=e.evidence AND t.design=?)
        ORDER BY e.id DESC LIMIT 1",
        params![serde_json::to_string(&s.routes)?,design],|r|Ok((r.get(0)?,r.get(1)?))).optional()?;
    let Some((id, trigger)) = signal else {
        return Ok(None);
    };
    ensure!(cfg.permitted()?, "runtime design paused");
    c.execute(
        "INSERT INTO cycle_runtime_trials VALUES(?,?,?)",
        params![id, design, now()],
    )?;
    if let Some(source) = local {
        return Ok(Some((id, source)));
    }
    let model = s.model.as_ref().context("missing runtime proposer")?;
    // Use a bounded history of outcomes on this route. Do not expose diffs,
    // approval files, private controls or worker-supplied instructions.
    let history=c.prepare("SELECT a.n, CASE a.outcome WHEN 'merged' THEN 1 WHEN 'review-rejected' THEN 2
        WHEN 'test-failed' THEN 3 ELSE 0 END, COALESCE(json_array_length(a.detail,'$.runtime.steps'),0)
        FROM cycle_attempts a JOIN cycle_jobs j ON j.job=a.job JOIN cycle_evidence e ON j.area=e.area AND j.code=e.code
        WHERE e.evidence=? ORDER BY a.rowid DESC LIMIT 16")?
        .query_map([&id],|r|Ok([r.get::<_,u32>(0)?,r.get(1)?,r.get(2)?]))?.collect::<rusqlite::Result<Vec<_>>>()?;
    let request = json!({"role":"design-runtime","trigger":trigger,"current":previous,"brief":s.brief,
        "history":history,"stats":stats(c)?,"pi":s.pi.is_some(),"decision":s.decision.is_some(),"scan":s.scan.is_some()});
    let JsonObject(output): JsonObject<Proposal> = Worker::new(&model.worker)?
        .with_model_config(Some(&model.config))?
        .transport(&request, Duration::from_secs(55), 32768, 32768, &[])?;
    ensure!(
        output.source.len() <= 8192 && output.source.is_ascii(),
        "invalid design"
    );
    Ok(Some((id, output.source)))
}

pub(in crate::core::cycle) fn evolve(c: &mut Connection, cfg: &Config) -> Result<Value> {
    let Some(s) = cfg.factory_runtime.as_ref() else {
        return Ok(Value::Null);
    };
    if s.proposal.is_none() && s.model.is_none() && !s.learn_json {
        return Ok(Value::Null);
    }
    let path = cfg.control.join("runtime-eval.json");
    let suite = file(&path, 196608)?;
    let cases: Vec<Case> = serde_json::from_str(&suite)?;
    validate(s, &cases)?;
    let previous = learn::active(c, "runtime", SLOT, BASE)?;
    let (evidence, source) = match propose(c, cfg, s, &previous) {
        Ok(Some(pair)) => pair,
        Ok(None) => return Ok(Value::Null),
        Err(_) => {
            return Ok(
                json!({"target":"runtime","status":"blocked","reason":"invalid-runtime-proposal"}),
            );
        }
    };
    let contract = s.contract(cfg)?;
    ensure!(cfg.permitted()?, "runtime replay paused");
    let old = replay(
        s,
        &previous,
        &cases,
        cfg.program.as_ref().map(|p| p.wasm.as_str()),
    )?;
    if let Some(p) = &cfg.program {
        ensure!(
            p.wasm == old.wasm
                && p.contract == contract
                && runtime_granted(&cfg.control, &p.digest)?,
            "runtime parent changed"
        );
    }
    ensure!(cfg.permitted()?, "runtime replay paused");
    let (fixed, regressions, wasm) = match replay(s, &source, &cases, None) {
        Ok(new) => {
            let mut fixed = 0u32;
            let mut regressions = 0u32;
            for (before, after) in old.correct.iter().zip(&new.correct) {
                match (before, after) {
                    (false, true) => fixed += 1,
                    (true, false) => regressions += 1,
                    _ => (),
                }
            }
            (fixed, regressions, new.wasm)
        }
        Err(_) => (0, 1, String::new()),
    };
    let parent: i64 = c.query_row(
        "SELECT COALESCE(MAX(version),0) FROM cycle_revisions WHERE target='runtime'",
        [],
        |r| r.get(0),
    )?;
    let mut a = json!({"contract":contract,"product":cfg.product,"parent":parent,"suite":sha(suite.as_bytes()),
        "wasm_sha256":wasm,"base_wasm_sha256":old.wasm,"source_sha256":sha(source.as_bytes()),"fixed":fixed,"regressions":regressions});
    let digest = runtime_digest(&previous, &source, &evidence, &a)?;
    let receipt = json!({"target":"runtime","paths":[SLOT],"attempts":1,"fixed":fixed,"regressions":regressions,"digest":digest});
    // Only the canonical receipt crosses the monitoring boundary.
    let verdict = cfg.gate(&receipt)?;
    a.as_object_mut()
        .unwrap()
        .extend(receipt.as_object().unwrap().clone());
    let tx = c.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    ensure!(
        cfg.permitted()?
            && learn::active(&tx, "runtime", SLOT, BASE)? == previous
            && file(&path, 196608)? == suite
            && s.contract(cfg)? == contract,
        "runtime inputs changed during review"
    );
    tx.execute("UPDATE cycle_changes SET status='superseded' WHERE target='runtime' AND status='needs-approval' AND digest<>?",[&digest])?;
    let updated=tx.execute("INSERT INTO cycle_changes VALUES(?,?,'runtime',?,?,?,?,?,?,?)
        ON CONFLICT(digest) DO UPDATE SET at=excluded.at,status=excluded.status,reason=excluded.reason,assessment=excluded.assessment
        WHERE cycle_changes.status IN ('needs-approval','superseded','blocked')",
        params![digest,now(),SLOT,previous,source,evidence,a.to_string(),verdict.status,verdict.reason])?;
    ensure!(updated == 1, "retired runtime proposal");
    if verdict.status == "allow" {
        ensure!(
            fixed > 0
                && regressions == 0
                && !wasm.is_empty()
                && verdict.reason == "operator-approved"
                && runtime_granted(&cfg.control, &digest)?,
            "unsafe runtime adoption"
        );
        retire(&tx)?;
        tx.execute("INSERT INTO cycle_revisions(target,slot,value,digest,action,at) VALUES('runtime',?,?,?,'promote',?)",
            params![SLOT,source,digest,now()])?;
    }
    cfg.refresh(&tx)?;
    tx.commit()?;
    Ok(
        json!({"target":"runtime","slot":SLOT,"digest":digest,"fixed":fixed,"regressions":regressions,
        "status":verdict.status,"reason":verdict.reason,"wasm_sha256":wasm}),
    )
}
