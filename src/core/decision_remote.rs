//! Advisory decisions over a bounded, operator-selected model port.
use super::{
    Baseline, Decision, DecisionModel, Difficulty, Level,
    model_worker::{MAX_REQUEST_BYTES, Worker},
    sha, token,
};
use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{collections::BTreeMap, fs::File, io::Read, path::Path, sync::Mutex, time::Duration};

const CLASSIFIER: &str = "issue-triage-systemone-v1";
const ABSTAINED_CLASSIFIER: &str = "issue-triage-abstained-v1";

/// Reusable transport for typed decisions. This port grants no action capability.
pub struct JsonDecisionPort(Worker);

impl JsonDecisionPort {
    pub fn new(worker: &Path, model_config: &Path) -> Result<Self> {
        Ok(Self(
            Worker::new(worker)?.with_model_config(Some(model_config))?,
        ))
    }

    pub fn decide<I: Serialize, O: DeserializeOwned>(&self, input: &I) -> Result<O> {
        self.0.call_bounded(input, Duration::from_secs(6))
    }

    /// Slow review runs independently without extending the active lease.
    pub fn audit<I: Serialize, O: DeserializeOwned>(&self, input: &I, interval: u64) -> Result<O> {
        self.0
            .call_bounded(input, Duration::from_secs(interval.clamp(1, 45)))
    }
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
enum Symptom {
    RequestTimeout,
    SaveFailed,
    NavigationFailed,
    VisualMismatch,
    SlowResponse,
}

#[derive(Clone, Copy, Eq, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(rename_all = "kebab-case")]
enum Recurrence {
    Single,
    Several,
    Many,
}

impl From<usize> for Recurrence {
    fn from(count: usize) -> Self {
        match count {
            0..=1 => Self::Single,
            2..=9 => Self::Several,
            _ => Self::Many,
        }
    }
}

#[derive(Serialize)]
struct TriageRequest<'a> {
    role: &'static str,
    area: &'a str,
    code: &'a str,
    symptom: Symptom,
    detail: &'a str,
    recurrence: Recurrence,
    count: usize,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct TriageReply {
    source: Source,
    difficulty: Difficulty,
    threat: Level,
    importance: Level,
}

#[derive(Deserialize)]
#[serde(rename_all = "kebab-case")]
enum Source {
    Model,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct MapEntry {
    area: String,
    code: String,
    symptom: Symptom,
    #[serde(default)]
    detail: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct MapFile {
    signal: Vec<MapEntry>,
}

struct Signal {
    symptom: Symptom,
    detail: String,
}

pub struct RemoteTriage {
    port: JsonDecisionPort,
    signals: BTreeMap<(String, String), Signal>,
    cache: Mutex<BTreeMap<(String, String, Recurrence), Decision>>,
    classifier_id: String,
}

/// Compatibility name for callers that used the single-purpose advisory type.
pub type AdvisoryTriage = RemoteTriage;

impl RemoteTriage {
    pub fn new(worker: &Path, model_config: &Path, signal_map: &Path) -> Result<Self> {
        ensure!(signal_map.is_file(), "signal map must be a regular file");
        let mut contents = String::new();
        File::open(signal_map)?
            .take(65537)
            .read_to_string(&mut contents)?;
        ensure!(contents.len() <= 65536, "signal map exceeds the size limit");
        let catalog: MapFile = toml::from_str(&contents)?;
        ensure!(
            (1..=64).contains(&catalog.signal.len()),
            "invalid signal map size"
        );
        let mut signals = BTreeMap::new();
        for entry in catalog.signal {
            ensure!(
                token(&entry.area) && token(&entry.code),
                "invalid signal map key"
            );
            ensure!(
                entry.detail.chars().count() <= 1024,
                "invalid signal map detail"
            );
            ensure!(
                request_fits(&entry.area, &entry.code, entry.symptom, &entry.detail)?,
                "signal map detail makes the worker request too large"
            );
            ensure!(
                signals
                    .insert(
                        (entry.area, entry.code),
                        Signal {
                            symptom: entry.symptom,
                            detail: entry.detail,
                        }
                    )
                    .is_none(),
                "duplicate signal mapping"
            );
        }
        let mut identity = Vec::new();
        identity.extend_from_slice(CLASSIFIER.as_bytes());
        identity.push(0);
        identity.extend_from_slice(&std::fs::read(worker)?);
        identity.push(0);
        identity.extend_from_slice(&std::fs::read(model_config)?);
        identity.push(0);
        identity.extend_from_slice(contents.as_bytes());
        let classifier_id = format!("{CLASSIFIER}:{}", sha(&identity));
        Ok(Self {
            port: JsonDecisionPort::new(worker, model_config)?,
            signals,
            cache: Mutex::new(BTreeMap::new()),
            classifier_id,
        })
    }

    /// Add recommendations to a local snapshot. No database or queue mutations.
    /// Unmapped codes and interaction signals never cross the model boundary.
    pub fn annotate_issues(&self, issues: &mut [Value], limit: usize) -> Result<()> {
        ensure!((1..=4).contains(&limit), "model decision limit must be 1–4");
        let mut remaining = limit;
        for issue in issues {
            if remaining == 0 || issue["kind"] != "product" {
                continue;
            }
            let (Some(area), Some(code), Some(count)) = (
                issue["area"].as_str(),
                issue["code"].as_str(),
                issue["evidence"].as_u64(),
            ) else {
                continue;
            };
            if !self
                .signals
                .contains_key(&(area.to_owned(), code.to_owned()))
            {
                continue;
            }
            remaining -= 1;
            let result = self.classify(area, code, count.min(100_000) as usize);
            issue["advisory"] = json!({
                "suggested_queue": result.queue(),
                "decision": result,
            });
        }
        Ok(())
    }

    fn cached(&self, key: &(String, String, Recurrence)) -> Option<Decision> {
        self.cache
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(key)
            .cloned()
    }

    fn remember(&self, key: (String, String, Recurrence), decision: &Decision) {
        self.cache
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(key, decision.clone());
    }
}

impl DecisionModel for RemoteTriage {
    fn classify(&self, area: &str, code: &str, count: usize) -> Decision {
        let count = count.min(100_000);
        let fallback = || Baseline.classify(area, code, count);
        let Some(signal) = self.signals.get(&(area.to_owned(), code.to_owned())) else {
            return fallback();
        };
        let recurrence = Recurrence::from(count);
        let key = (area.to_owned(), code.to_owned(), recurrence);
        if let Some(decision) = self.cached(&key) {
            return decision;
        }
        let request = TriageRequest {
            role: "issue-triage-v1",
            area,
            code,
            symptom: signal.symptom,
            detail: &signal.detail,
            recurrence,
            count,
        };
        match self.port.decide::<_, TriageReply>(&request) {
            Ok(TriageReply {
                source: Source::Model,
                difficulty,
                threat,
                importance,
            }) => {
                let decision = Decision {
                    difficulty,
                    threat,
                    importance,
                    rationale:
                        "Advisory estimate from symptom class, operator-written detail and recurrence only; not verified impact."
                            .into(),
                    classifier: CLASSIFIER.into(),
                };
                self.remember(key, &decision);
                decision
            }
            Err(_) => Decision {
                rationale: "The configured decision model did not return a valid classification."
                    .into(),
                classifier: ABSTAINED_CLASSIFIER.into(),
                ..fallback()
            },
        }
    }

    fn classifier_id(&self) -> &str {
        &self.classifier_id
    }

    fn classification_complete(&self, decision: &Decision) -> bool {
        decision.classifier != ABSTAINED_CLASSIFIER
    }
}

fn request_fits(area: &str, code: &str, symptom: Symptom, detail: &str) -> Result<bool> {
    let request = TriageRequest {
        role: "issue-triage-v1",
        area,
        code,
        symptom,
        detail,
        recurrence: Recurrence::Several,
        count: 100_000,
    };
    // Worker::call_bounded appends one newline and requires the total to fit.
    Ok(serde_json::to_vec(&request)?.len() < MAX_REQUEST_BYTES)
}
