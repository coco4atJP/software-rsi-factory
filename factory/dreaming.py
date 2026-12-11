"""Bounded local shadow probes, independent of the production work queue."""
import json
import time
from datetime import datetime, timezone

from .core import current, key

SUITE_VERSION = "triage-probes-v1"
# These are expectations for synthetic cases, not observations of any users.
PROBES = (
    ("aliases", ("sandbox-import", "request-timeout"),
     ("sandbox-import", "network-timeout"), True),
    ("different-area", ("sandbox-import", "request-timeout"),
     ("sandbox-export", "network-timeout"), False),
    ("different-symptom", ("sandbox-import", "request-timeout"),
     ("sandbox-import", "decode-failed"), False),
)


def run_dream(db, *, limit=3):
    if type(limit) is not int or not 1 <= limit <= len(PROBES):
        raise ValueError("dream probe limit must be between 1 and 3")
    started = time.monotonic_ns()
    started_at = datetime.now(timezone.utc).isoformat()
    policy = current(db)
    findings = []
    for name, left, right, expected in PROBES[:limit]:
        same = key(policy, *left) == key(policy, *right)
        findings.append({
            "probe": name, "source": "synthetic", "left": left, "right": right,
            "expected_same": expected, "observed_same": same, "passed": same == expected,
        })
    db.execute("""
        CREATE TABLE IF NOT EXISTS dream_findings (
            suite TEXT NOT NULL, policy TEXT NOT NULL, probe TEXT NOT NULL,
            first_observed_at TEXT NOT NULL, finding TEXT NOT NULL,
            PRIMARY KEY (suite, policy, probe)
        )
    """)
    new_candidates = 0
    with db:
        for finding in findings:
            if not finding["passed"]:
                new_candidates += db.execute(
                    "INSERT OR IGNORE INTO dream_findings VALUES (?, ?, ?, ?, ?)",
                    (SUITE_VERSION, policy, finding["probe"], started_at, json.dumps(finding)),
                ).rowcount
    return {"mode": "shadow", "suite": SUITE_VERSION, "policy": policy,
            "started_at": started_at, "duration_ms": (time.monotonic_ns() - started) / 1_000_000,
            "results": findings, "new_local_candidates": new_candidates}
