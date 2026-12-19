//! Pure queue selection and independent merge/release checks. No execution authority.
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Difficulty {
    Small,
    Medium,
    Large,
    Unknown,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum Level {
    Low,
    Medium,
    High,
    Unknown,
}

#[derive(Clone, Serialize)]
pub struct Decision {
    pub difficulty: Difficulty,
    pub threat: Level,
    pub importance: Level,
    pub rationale: String,
    pub classifier: String,
}

pub trait DecisionModel {
    fn classify(&self, area: &str, code: &str, count: usize) -> Decision;
    fn classifier_id(&self) -> &str {
        "abstaining-baseline-v1"
    }
    /// Whether a decision came from a completed classification. A model that
    /// could not obtain a valid answer returns false; the inbox then keeps
    /// its previous cursor so the next sync retries instead of treating the
    /// attempt as synchronized.
    fn classification_complete(&self, _decision: &Decision) -> bool {
        true
    }
}

pub struct Baseline;

impl DecisionModel for Baseline {
    fn classify(&self, _: &str, _: &str, _: usize) -> Decision {
        Decision {
            difficulty: Difficulty::Unknown,
            threat: Level::Unknown,
            importance: Level::Unknown,
            rationale: "Recurrence observed; impact and implementation evidence missing.".into(),
            classifier: "abstaining-baseline-v1".into(),
        }
    }
}

impl Decision {
    pub fn queue(&self) -> &'static str {
        if matches!(self.threat, Level::High | Level::Unknown)
            || matches!(self.importance, Level::Unknown)
        {
            "needs-triage"
        } else if matches!(self.difficulty, Difficulty::Unknown) {
            "needs-scoping"
        } else if matches!(self.importance, Level::High) {
            "prioritized-backlog"
        } else {
            "backlog"
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MergeCheck {
    queue: String,
    reviewed_head: String,
    checked_head: String,
    required_checks_green: bool,
    authorized: bool,
}

impl MergeCheck {
    pub fn ready(&self) -> bool {
        matches!(self.queue.as_str(), "backlog" | "prioritized-backlog")
            && !self.reviewed_head.is_empty()
            && self.reviewed_head == self.checked_head
            && self.required_checks_green
            && self.authorized
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReleaseCheck {
    source_revision: String,
    artifact_revision: String,
    merged: bool,
    smoke_passed: bool,
    rollback_ref: String,
    authorized: bool,
}

impl ReleaseCheck {
    pub fn ready(&self) -> bool {
        self.merged
            && !self.source_revision.is_empty()
            && self.source_revision == self.artifact_revision
            && self.smoke_passed
            && !self.rollback_ref.is_empty()
            && self.authorized
    }
}
