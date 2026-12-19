//! Offline induction from *real* rejected and accepted edits to the same
//! JSON file. No evaluation examples, model responses or patch text are used
//! as training data. A contrast is a hypothesis, not an approval.
use super::*;

pub(in crate::core::cycle) fn observe_flags(
    cfg: &Config,
    r: &Route,
    files: &Value,
) -> Option<Value> {
    let s = cfg.factory_runtime.as_ref()?;
    if !s.learn_json || s.routes[0] != r.key() || files.as_object()?.len() != 1 {
        return None;
    }
    let (path, raw) = files.as_object()?.iter().next()?;
    if !path.ends_with(".json") {
        return None;
    }
    let parsed: Value = serde_json::from_str(raw.as_str()?).ok()?;
    let flags = parsed
        .as_object()?
        .iter()
        .filter(|(k, v)| token(k) && v.is_boolean())
        .take(32)
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect::<serde_json::Map<_, _>>();
    (!flags.is_empty()).then(|| json!(flags))
}

pub(super) fn derive_guard(
    c: &Connection,
    route: &str,
    previous: &str,
) -> Result<Option<(String, String)>> {
    // Only compare the same job, integration base and exact one-file scope.
    let pair:Option<(String,String,String)>=c.query_row(
        "SELECT e.evidence, json_extract(bad.detail,'$.flags'), json_extract(good.detail,'$.flags')
        FROM cycle_attempts good JOIN cycle_attempts bad ON bad.job=good.job AND bad.n<good.n
        JOIN cycle_jobs j ON good.job=j.job
        JOIN cycle_evidence e ON e.evidence=bad.job||'-'||bad.n||'-'||bad.outcome
        WHERE j.area||'/'||j.code=? AND good.outcome='merged' AND bad.outcome IN ('test-failed','review-rejected')
        AND json_extract(bad.detail,'$.feedback.code') NOT IN ('runtime-precheck','runtime-postcheck')
        AND json_extract(good.detail,'$.base')=json_extract(bad.detail,'$.base')
        AND json_extract(good.detail,'$.paths')=json_extract(bad.detail,'$.paths')
        AND json_type(good.detail,'$.flags')='object' AND json_type(bad.detail,'$.flags')='object'
        AND e.id>COALESCE((SELECT seq FROM cycle_runtime_cutoff WHERE id=1),0)
        AND NOT EXISTS(SELECT 1 FROM cycle_runtime_trials t WHERE t.evidence=e.evidence AND t.design='contrast')
        ORDER BY e.id DESC LIMIT 1",[route],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?))).optional()?;
    let Some((id, bad, good)) = pair else {
        return Ok(None);
    };
    c.execute(
        "INSERT INTO cycle_runtime_trials VALUES(?,'contrast',?)",
        params![id, now()],
    )?;
    let rejected: Value = serde_json::from_str(&bad)?;
    let accepted: Value = serde_json::from_str(&good)?;
    let changes: Vec<_> = rejected
        .as_object()
        .context("invalid flags")?
        .iter()
        .filter(|(k, v)| {
            token(k) && v.is_boolean() && accepted[k].is_boolean() && accepted[k] != **v
        })
        .collect();
    let [(key, value)] = changes.as_slice() else {
        return Ok(None);
    };
    // The sole interpolation from product data is a token plus a bool.
    let pattern = format!(r#""{key}": {value}"#);
    let literal = serde_json::to_string(&pattern)?;
    let name = format!("reject_{}", &sha(pattern.as_bytes())[..12]);
    if previous.contains(&name) {
        return Ok(None);
    }
    let tool = format!(
        r#"fn {name}(data: &[u8]) -> bool {{
    data.split(|c| *c == b'\n').any(|line|
        line.starts_with(b"+") && line.windows({}).any(|w| w == b{literal}))
}}

"#,
        pattern.len()
    );
    let Some((_, start)) = previous.split_once("pub fn step(") else {
        return Ok(None);
    };
    let Some((_, body)) = start.split_once('{') else {
        return Ok(None);
    };
    let offset = previous.len() - body.len();
    let guard = format!("\n    if point == 1 && {name}(data) {{ return 1; }}");
    let source = format!("{tool}{}{guard}{body}", &previous[..offset]);
    Ok(Some((id, source)))
}
