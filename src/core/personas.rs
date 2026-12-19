//! Roles available to an orchestrator. A role is a capability hint, not a grant.
use serde::Serialize;

#[derive(Clone, Copy, Debug, Serialize)]
pub struct Persona {
    pub id: &'static str,
    pub focus: &'static str,
}

pub const ROSTER: [Persona; 20] = [
    Persona {
        id: "triage",
        focus: "interpret reports and identify the user impact",
    },
    Persona {
        id: "reproducer",
        focus: "turn the report into a repeatable product scenario",
    },
    Persona {
        id: "ux-reviewer",
        focus: "review flow, copy and visual behavior",
    },
    Persona {
        id: "accessibility",
        focus: "review keyboard, contrast and labels",
    },
    Persona {
        id: "frontend",
        focus: "propose interface changes",
    },
    Persona {
        id: "backend",
        focus: "propose service logic changes",
    },
    Persona {
        id: "data",
        focus: "review data semantics and invariants",
    },
    Persona {
        id: "storage",
        focus: "review persistence and migration compatibility",
    },
    Persona {
        id: "integration",
        focus: "review interfaces and adapter contracts",
    },
    Persona {
        id: "performance",
        focus: "measure regressions in resource use",
    },
    Persona {
        id: "reliability",
        focus: "review resilience and recovery behavior",
    },
    Persona {
        id: "privacy",
        focus: "review scope, retention and data minimization",
    },
    Persona {
        id: "tester",
        focus: "run independent acceptance checks",
    },
    Persona {
        id: "regression",
        focus: "compare behavior against the baseline",
    },
    Persona {
        id: "reviewer",
        focus: "critique maintainability and correctness",
    },
    Persona {
        id: "docs",
        focus: "check operator and user documentation",
    },
    Persona {
        id: "compatibility",
        focus: "review compatibility across versions",
    },
    Persona {
        id: "observability",
        focus: "improve feedback and diagnostics",
    },
    Persona {
        id: "release-readiness",
        focus: "check handover and recovery documentation",
    },
    Persona {
        id: "dreaming",
        focus: "propose offline improvements to the factory process",
    },
];
