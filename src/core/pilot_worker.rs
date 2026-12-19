//! Tool-free worker protocol for the basket pilot only. The operator, never a
//! report, chooses the executable. Only typed JSON crosses the boundary.
pub(crate) use super::model_worker::Worker;
use anyhow::{Result, ensure};
use serde::{Deserialize, Serialize};
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Rule {
    ShowOriginal,
    SubtractOne,
    SubtractTwo,
    SubtractRemoved,
}

impl Rule {
    pub(crate) const fn source(self) -> &'static str {
        match self {
            Self::ShowOriginal => "show-original\n",
            Self::SubtractOne => "subtract-one\n",
            Self::SubtractTwo => "subtract-two\n",
            Self::SubtractRemoved => "subtract-removed\n",
        }
    }

    pub(crate) fn apply(self, total: u32, removed: u32) -> u32 {
        match self {
            Self::ShowOriginal => total,
            Self::SubtractOne => total.saturating_sub(1),
            Self::SubtractTwo => total.saturating_sub(2),
            Self::SubtractRemoved => total.saturating_sub(removed),
        }
    }
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Witness {
    pub total: u32,
    pub removed: u32,
    pub expected: u32,
}

impl Witness {
    pub(crate) fn passes(self, r: Rule) -> bool {
        r.apply(self.total, self.removed) == self.expected
    }
}

#[derive(Serialize)]
#[serde(tag = "role", rename_all = "kebab-case")]
pub(crate) enum Request<'a> {
    Prompt {
        prompt: &'a str,
    },
    Reproducer {
        report: Witness,
    },
    Proposer {
        reproduction: Witness,
        failed: &'a [Witness],
        attempted: &'a [Rule],
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Reproduction {
    pub confirmed: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Candidate {
    pub rule: Rule,
    source: Option<String>,
}

impl Worker {
    pub(crate) fn propose(&self, request: &Request<'_>) -> Result<Rule> {
        let reply: Candidate = self.call(request)?;
        let expected = self.model_config.as_ref().map(|_| "model");
        ensure!(
            reply.source.as_deref() == expected,
            "worker did not confirm model inference"
        );
        Ok(reply.rule)
    }

    pub(crate) fn call<T: serde::de::DeserializeOwned>(&self, request: &Request<'_>) -> Result<T> {
        let deadline = Duration::from_secs(if self.model_config.is_some() { 165 } else { 45 });
        self.call_bounded(request, deadline)
    }
}
