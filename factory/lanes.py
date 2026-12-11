"""Typed handoffs between collection, triage, delivery and release.

These are local workflow descriptions, not GitHub or deployment authority.
"""
from dataclasses import asdict, dataclass
from typing import Literal, Protocol

Difficulty = Literal["small", "medium", "large", "unknown"]
Threat = Literal["low", "medium", "high", "unknown"]
Importance = Literal["low", "medium", "high", "unknown"]


@dataclass(frozen=True)
class Decision:
    difficulty: Difficulty
    threat: Threat
    importance: Importance
    rationale: str
    classifier: str


class DecisionModel(Protocol):
    def classify(self, *, area: str, code: str, count: int) -> Decision: ...


class BaselineDecisionModel:
    def classify(self, *, area: str, code: str, count: int) -> Decision:
        # Recurrence alone says nothing about reach, implementation or security.
        return Decision("unknown", "unknown", "unknown",
                        "Recurrence observed; impact and implementation evidence missing.",
                        "abstaining-baseline-v1")


def route(decision: Decision) -> str:
    if decision.threat in ("high", "unknown") or decision.importance == "unknown":
        return "needs-triage"
    if decision.difficulty == "unknown":
        return "needs-scoping"
    return "prioritized-backlog" if decision.importance == "high" else "backlog"


def triage(candidate: dict, model: DecisionModel) -> dict:
    decision = model.classify(area=candidate["area"], code=candidate["code"], count=candidate["count"])
    if (
        decision.difficulty not in {"small", "medium", "large", "unknown"}
        or decision.threat not in {"low", "medium", "high", "unknown"}
        or decision.importance not in {"low", "medium", "high", "unknown"}
    ):
        raise ValueError("invalid triage decision")
    return {**candidate, "decision": asdict(decision), "queue": route(decision)}


def merge_ready(*, queue: str, reviewed_head: str, checked_head: str,
                required_checks_green: bool, authorized: bool) -> bool:
    return bool(queue in ("backlog", "prioritized-backlog") and reviewed_head
                and reviewed_head == checked_head and required_checks_green and authorized)


def release_ready(*, source_revision: str, artifact_revision: str, merged: bool,
                  smoke_passed: bool, rollback_ref: str, authorized: bool) -> bool:
    return bool(merged and source_revision and source_revision == artifact_revision
                and smoke_passed and rollback_ref and authorized)
