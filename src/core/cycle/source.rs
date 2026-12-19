//! Source-level RSI for the Factory scheduler. Only scores can escape the
//! compiled module. The immutable controller owns budgets, grants and Git.
use super::*;
use std::collections::BTreeMap;

// Even a reviewed and exported revision stays data in the host binary.
// Only the import-free Wasm worker may execute the embedded source.
const BASE: &str = include_str!("../../../swarm/policy.rs");
const SLOT: &str = "swarm/policy.rs";
type Input = [i32; 5];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Settings {
    worker: PathBuf,
    rustc: PathBuf,
    node: PathBuf,
    proposal: Option<PathBuf>,
    model: Option<Model>,
}

impl Settings {
    pub(super) fn resolve(&mut self, base: &Path) -> Result<()> {
        ensure!(
            self.model.is_none() || self.proposal.is_none(),
            "choose only one Factory source proposer"
        );
        self.worker = base.join(&self.worker);
        self.rustc = base.join(&self.rustc);
        self.node = base.join(&self.node);
        if let Some(p) = &mut self.proposal {
            *p = base.join(&*p);
        }
        if let Some(m) = &mut self.model {
            m.worker = base.join(&m.worker);
            m.config = base.join(&m.config);
        }
        Ok(())
    }
    fn run(&self, source: &str, cases: &[Input]) -> Result<Output> {
        ensure!(
            source.is_ascii()
                && (1..=4096).contains(&source.len())
                && (1..=512).contains(&cases.len()),
            "bad policy size"
        );
        let result: Output = Worker::new(&self.worker)?.scoring(
            &json!({"source":source,"cases":cases}),
            &self.rustc,
            &self.node,
        )?;
        ensure!(
            result.scores.len() == cases.len()
                && result.wasm_sha256.len() == 64
                && result.wasm_sha256.bytes().all(|b| b.is_ascii_hexdigit()),
            "invalid policy result"
        );
        Ok(result)
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Output {
    scores: Vec<i32>,
    wasm_sha256: String,
}

#[derive(Default)]
pub(super) struct Ranks {
    people: BTreeMap<(String, String, usize), i32>,
    probes: BTreeMap<String, i32>,
    issues: BTreeMap<String, i32>,
}

impl Config {
    pub(super) fn rank(&self, key: &str, personas: &mut [String]) -> Result<()> {
        self.rank_with(&self.ranks, key, personas)
    }
    pub(super) fn rank_with(
        &self,
        ranks: &Ranks,
        key: &str,
        personas: &mut [String],
    ) -> Result<()> {
        let mut order: Vec<_> = personas
            .iter()
            .enumerate()
            .map(|(i, p)| {
                let score = ranks
                    .people
                    .get(&(key.into(), p.clone(), i))
                    .copied()
                    .unwrap_or(i as i32);
                (score, i, p.clone())
            })
            .collect();
        order.sort();
        for (p, (_, _, id)) in personas.iter_mut().zip(order) {
            *p = id;
        }
        Ok(())
    }

    pub(super) fn issue_rank(&self, key: &str) -> Result<i64> {
        Ok(i64::from(*self.ranks.issues.get(key).unwrap_or(&0)))
    }

    pub(super) fn probe_rank(&self, key: &str, _seq: i64, _seen: bool) -> Result<i64> {
        Ok(i64::from(*self.ranks.probes.get(key).unwrap_or(&0)))
    }
}

// Acquire one score vector before opening board transactions.
pub(super) fn prepare(c: &Connection, cfg: &Config) -> Result<Ranks> {
    prepare_for(c, cfg, &cfg.team)
}
pub(super) fn prepare_for(c: &Connection, cfg: &Config, team: &topology::Team) -> Result<Ranks> {
    let source = learn::active(c, "factory", SLOT, BASE)?;
    let Some(settings) = cfg.factory_source.as_ref() else {
        ensure!(
            source == BASE,
            "active source requires compiler or rollback"
        );
        return Ok(Ranks::default());
    };
    let approved = if source != BASE {
        let digest = learn::current(c, "factory", SLOT)?;
        let (wasm,expected):(String,String)=c.query_row("SELECT json_extract(assessment,'$.wasm_sha256'),json_extract(assessment,'$.source_sha256') FROM cycle_changes WHERE digest=? AND reason='operator-approved'",[digest],|r|Ok((r.get(0)?,r.get(1)?)))?;
        ensure!(sha(source.as_bytes()) == expected, "source digest mismatch");
        Some(wasm)
    } else {
        None
    };
    let Live {
        cases,
        slots,
        issues,
        split,
    } = features(c, cfg, team)?;
    let mut result = Ranks::default();
    let run = settings.run(&source, &cases)?;
    ensure!(
        approved.is_none_or(|wasm| run.wasm_sha256 == wasm),
        "different compiled policy; roll back before changing toolchains"
    );
    for (i, key) in slots {
        result.people.insert(key, run.scores[i]);
    }
    for (i, key) in issues {
        result.issues.insert(key, run.scores[i]);
    }
    for (p, score) in cfg.probes.iter().zip(&run.scores[split..]) {
        result.probes.insert(p.id.clone(), *score);
    }
    Ok(result)
}

struct Live {
    cases: Vec<Input>,
    slots: Vec<(usize, (String, String, usize))>,
    issues: Vec<(usize, String)>,
    split: usize,
}
fn features(c: &Connection, cfg: &Config, team: &topology::Team) -> Result<Live> {
    let mut cases = Vec::new();
    let mut slots = vec![];
    let mut issues = vec![];
    for (n, r) in cfg.routes.iter().enumerate() {
        let key = r.key();
        let team = team.members("engineering", &key, &r.personas);
        let mut totals = [0i32; 2];
        for (i, p) in team.iter().enumerate() {
            let (passed,failed):(i32,i32)=c.query_row("SELECT COALESCE(SUM(a.outcome='merged'),0),
                COALESCE(SUM(a.outcome IN ('review-rejected','test-failed','adapter-error','interrupted')),0)
                FROM cycle_attempts a JOIN cycle_jobs j ON j.job=a.job WHERE j.area=? AND j.code=? AND a.persona=?",
                params![r.area,r.code,p],|row|Ok((row.get(0)?,row.get(1)?)))?;
            totals[0] = totals[0].saturating_add(passed);
            totals[1] = totals[1].saturating_add(failed);
            slots.push((cases.len(), (key.clone(), p.clone(), i)));
            cases.push([0, i as i32, 0, passed, failed]);
        }
        let age:i32=c.query_row("SELECT MIN(86400,MAX(0,?1-COALESCE(MIN(created_at),?1))) FROM cycle_board WHERE area=?2 AND code=?3 AND state='open'",
            params![now(),r.area,r.code],|row|row.get(0))?;
        issues.push((cases.len(), key));
        cases.push([2, n as i32, age, totals[0], totals[1]]);
    }
    let max: i64 = c.query_row("SELECT COALESCE(MAX(seq),0) FROM cycle_sensors", [], |r| {
        r.get(0)
    })?;
    let split = cases.len();
    for (i, p) in cfg.probes.iter().enumerate() {
        let (seq, failed): (i64, i32) = c
            .query_row(
                "SELECT seq,failed FROM cycle_sensors WHERE probe=?",
                [&p.id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?
            .unwrap_or_default();
        cases.push([
            1,
            i as i32,
            (max - seq).clamp(0, 1000000) as i32,
            i32::from(seq != 0 && failed == 0),
            failed,
        ]);
    }
    Ok(Live {
        cases,
        slots,
        issues,
        split,
    })
}

// A previously unseen input can trap even after successful replays. Recover
// only if the known baseline works under this toolchain and the lease is valid.
pub(super) fn start(c: &mut Connection, cfg: &Config, reverted: &mut Value) -> Result<Ranks> {
    match prepare(c, cfg) {
        Ok(r) => Ok(r),
        Err(e) => {
            let Some(settings) = &cfg.factory_source else {
                return Err(e);
            };
            let Ok(digest) = learn::current(c, "factory", SLOT) else {
                return Err(e);
            };
            ensure!(cfg.permitted()?, "policy recovery paused");
            settings.run(BASE, &features(c, cfg, &cfg.team)?.cases)?;
            ensure!(cfg.permitted()?, "policy recovery paused");
            *reverted = learn::rollback(c, cfg, &digest, true)?;
            eprintln!("isolated invalid scoring revision {digest}: {e:#}");
            prepare(c, cfg)
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pair {
    left: Input,
    right: Input,
    prefer: usize,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    source: String,
}

fn file(path: &Path, limit: u64) -> Result<String> {
    ensure!(
        path.symlink_metadata()?.is_file() && path.metadata()?.len() <= limit,
        "invalid policy file"
    );
    let data = fs::read_to_string(path)?;
    ensure!(data.len() <= limit as usize, "oversize policy file");
    Ok(data)
}

fn propose(
    c: &Connection,
    cfg: &Config,
    s: &Settings,
    previous: &str,
) -> Result<Option<(String, String)>> {
    let pending: Option<(String, String, String)> = c
        .query_row(
            "SELECT digest,evidence,proposed FROM cycle_changes
        WHERE target='factory' AND status='needs-approval' ORDER BY rowid DESC LIMIT 1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    if let Some((id, evidence, source)) = pending {
        if let Some(path) = &s.proposal
            && file(path, 4096)? != source
        {
            c.execute(
                "UPDATE cycle_changes SET status='superseded' WHERE digest=?",
                [id],
            )?;
        } else {
            return Ok(learn::approval(cfg, &id)?.then_some((evidence, source)));
        }
    }
    let signal:Option<(String,String)>=c.query_row(
        "SELECT e.evidence,e.source FROM cycle_evidence e LEFT JOIN cycle_sources s ON e.evidence=s.evidence
        WHERE e.id > COALESCE((SELECT seq FROM cycle_source_cutoff WHERE id=1),0) AND e.source IN ('review','test','probe') AND (? OR s.tries IS NULL OR (s.source IS NULL AND s.tries<2))
        ORDER BY e.id DESC LIMIT 1",[s.proposal.is_some()],|r|Ok((r.get(0)?,r.get(1)?))).optional()?;
    let Some((id, kind)) = signal else {
        return Ok(None);
    };
    if let Some(path) = &s.proposal {
        let proposal = file(path, 4096)?;
        let used:bool=c.query_row("SELECT EXISTS(SELECT 1 FROM cycle_changes WHERE target='factory' AND proposed=? AND previous=? AND evidence=?)",
            params![proposal,previous,id],|r|r.get(0))?;
        return Ok((!used && proposal != previous).then_some((id, proposal)));
    }
    let Some(m) = &s.model else { return Ok(None) };
    ensure!(cfg.permitted()?, "factory design paused");
    c.execute("INSERT INTO cycle_sources VALUES(?,1,NULL,?) ON CONFLICT(evidence) DO UPDATE SET tries=tries+1,at=excluded.at",params![id,now()])?;
    let request =
        json!({"role":"factory-source","current":previous,"trigger":kind,"stats":stats(c)?});
    let p: Proposal = Worker::new(&m.worker)?
        .with_model_config(Some(&m.config))?
        .propose_source(&request)?;
    ensure!(
        p.source.len() <= 4096 && p.source.is_ascii() && p.source != previous,
        "invalid or unchanged design"
    );
    c.execute(
        "UPDATE cycle_sources SET source=? WHERE evidence=?",
        params![p.source, id],
    )?;
    Ok(Some((id, p.source)))
}

fn compare(pairs: &[Pair], before: &[i32], after: &[i32]) -> (u32, u32) {
    let (mut fixed, mut regressions) = (0, 0);
    for (i, p) in pairs.iter().enumerate() {
        // A tie cannot establish an improvement. The board may break ties by age.
        let correct = |scores: &[i32]| scores[i * 2 + p.prefer] < scores[i * 2 + 1 - p.prefer];
        match (correct(before), correct(after)) {
            (false, true) => fixed += 1,
            (true, false) => regressions += 1,
            _ => {}
        }
    }
    (fixed, regressions)
}

pub(super) fn evolve(c: &mut Connection, cfg: &Config) -> Result<Value> {
    let Some(s) = &cfg.factory_source else {
        return Ok(Value::Null);
    };
    if s.proposal.is_none() && s.model.is_none() {
        return Ok(Value::Null);
    }
    let path = cfg.control.join("source-eval.json");
    let data = file(&path, 65536)?;
    let suite = sha(data.as_bytes());
    let pairs: Vec<Pair> = serde_json::from_str(&data)?;
    ensure!(
        (2..=192).contains(&pairs.len())
            && pairs.iter().all(|p| p.left != p.right
                && p.prefer <= 1
                && (0..=2).contains(&p.left[0])
                && p.left[0] == p.right[0]),
        "invalid ranking controls"
    );
    let previous = learn::active(c, "factory", SLOT, BASE)?;
    let (evidence, source) = match propose(c, cfg, s, &previous) {
        Ok(Some(pair)) => pair,
        Ok(None) => return Ok(Value::Null),
        Err(e) => {
            eprintln!("source proposal rejected: {e:#}");
            return Ok(
                json!({"target":"factory","status":"blocked","reason":"invalid-source-proposal"}),
            );
        }
    };
    ensure!(cfg.permitted()?, "compiler paused");
    let mut inputs: Vec<_> = pairs.iter().flat_map(|p| [p.left, p.right]).collect();
    for kind in 0..=2 {
        for n in [0, 1, 2, 31, 86400, 1000000] {
            inputs.extend([[kind, 0, n, 0, n], [kind, 1, 0, n, 0]]);
        }
    }
    let old = s.run(&previous, &inputs)?;
    let live = features(c, cfg, &cfg.team)?;
    let validate = || -> Result<Output> {
        let out = s.run(&source, &inputs)?;
        ensure!(cfg.permitted()?, "live replay paused");
        let check = s.run(&source, &live.cases)?;
        ensure!(
            check.wasm_sha256 == out.wasm_sha256,
            "non-reproducible policy"
        );
        Ok(out)
    };
    let (fixed, regressions, wasm) = match validate() {
        Ok(out) => {
            let (f, r) = compare(&pairs, &old.scores, &out.scores);
            (f, r, out.wasm_sha256)
        }
        Err(_) => (0, 1, String::new()),
    };
    let context:i64=c.query_row("SELECT COALESCE(MAX(version),0) FROM cycle_revisions WHERE target IN ('factory','topology')",[],|r|r.get(0))?;
    let contract = sha(&serde_json::to_vec(&(&cfg.routes, &cfg.probes))?);
    let digest = sha(&serde_json::to_vec(&(
        "source-v1",
        &contract,
        &cfg.product,
        context,
        &previous,
        &source,
        &evidence,
        &suite,
        &wasm,
        &old.wasm_sha256,
    ))?);
    let mut receipt = json!({"target":"factory","digest":digest,"fixed":fixed,"regressions":regressions,"attempts":1,"paths":[SLOT]});
    let decision = cfg.gate(&receipt)?;
    receipt["contract"] = json!(contract);
    receipt["product"] = json!(cfg.product);
    receipt["wasm_sha256"] = json!(wasm);
    receipt["source_sha256"] = json!(sha(source.as_bytes()));
    receipt["suite"] = json!(suite);
    receipt["parent"] = json!(context);
    receipt["base_wasm_sha256"] = json!(old.wasm_sha256);
    ensure!(
        file(&path, 65536)? == data,
        "evaluation changed during review"
    );
    if decision.status == "allow" {
        ensure!(
            fixed > 0
                && regressions == 0
                && !wasm.is_empty()
                && decision.reason == "operator-approved"
                && learn::approval(cfg, &digest)?,
            "unsafe factory adoption"
        );
    }
    let tx = c.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    ensure!(
        cfg.permitted()? && learn::active(&tx, "factory", SLOT, BASE)? == previous,
        "source parent changed or permit revoked"
    );
    tx.execute("UPDATE cycle_changes SET status='superseded' WHERE target='factory' AND status='needs-approval' AND digest<>?",[&digest])?;
    tx.execute(
        "INSERT OR REPLACE INTO cycle_changes VALUES(?,?,'factory',?,?,?,?,?,?,?)",
        params![
            digest,
            now(),
            SLOT,
            previous,
            source,
            evidence,
            receipt.to_string(),
            decision.status,
            decision.reason
        ],
    )?;
    if decision.status == "allow" {
        tx.execute("INSERT INTO cycle_revisions(target,slot,value,digest,action,at) VALUES('factory',?,?,?,'promote',?)",params![SLOT,source,digest,now()])?;
        tx.execute("INSERT OR REPLACE INTO cycle_source_cutoff VALUES(1,(SELECT COALESCE(MAX(id),0) FROM cycle_evidence))",[])?;
    }
    cfg.refresh(&tx)?;
    tx.commit()?;
    Ok(
        json!({"target":"factory","status":decision.status,"reason":decision.reason,"slot":SLOT,"digest":digest,"fixed":fixed,"regressions":regressions,"wasm_sha256":wasm}),
    )
}
