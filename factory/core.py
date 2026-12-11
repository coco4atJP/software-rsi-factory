import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from .lanes import BaselineDecisionModel, triage

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
BASELINE = "exact-v1"
CANDIDATE = "timeout-alias-v2"
ALIASES = {"network-timeout": "network-timeout", "request-timeout": "network-timeout"}
TOKEN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
FIELDS = ("event_id", "source", "area", "code")


def connect(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY, source TEXT NOT NULL,
            area TEXT NOT NULL, code TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS config (
            slot INTEGER PRIMARY KEY CHECK(slot = 1), policy TEXT NOT NULL
        );
        INSERT OR IGNORE INTO config VALUES (1, 'exact-v1');
        CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            action TEXT NOT NULL, previous TEXT NOT NULL, next TEXT NOT NULL,
            evidence TEXT NOT NULL
        );
    """)
    return db


def collect(db, stream):
    added = repeated = 0
    for i, raw in enumerate(stream, 1):
        if len(raw) > 1024:
            raise ValueError(f"line {i}: event exceeds size limit")
        if not raw.strip():
            continue
        try:
            event = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError(f"line {i}: invalid JSON") from None
        if (
            not isinstance(event, dict)
            or set(event) != set(FIELDS)
            or any(not isinstance(event[k], str) or not TOKEN.fullmatch(event[k]) for k in FIELDS)
            or event["source"] not in ("runtime", "human", "interaction", "review")
            or (event["source"] == "interaction" and event["code"] not in ("repeated-press", "blocked-action"))
        ):
            raise ValueError(f"line {i}: invalid event schema")
        row = tuple(event[k] for k in FIELDS)
        with db:
            if db.execute("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?)", row).rowcount:
                added += 1
            elif db.execute("SELECT * FROM events WHERE event_id = ?", row[:1]).fetchone() == row:
                repeated += 1
            else:
                raise ValueError(f"line {i}: event ID reused with different data")
    return {"added": added, "duplicates": repeated}


def key(policy, area, code):
    if policy == BASELINE:
        return area, code
    if policy == CANDIDATE:
        return area, ALIASES.get(code, code)
    raise ValueError("unknown policy")


def current(db):
    return db.execute("SELECT policy FROM config WHERE slot = 1").fetchone()[0]


def report(db, model=None):
    if model is None:
        model = BaselineDecisionModel()
    policy = current(db)
    groups = defaultdict(list)
    alias_groups = defaultdict(dict)
    for event_id, source, area, code in db.execute("SELECT * FROM events ORDER BY event_id"):
        groups[(source == "interaction", *key(policy, area, code))].append((event_id, source))
        if source != "interaction" and code in ALIASES:
            alias_groups[area].setdefault(code, event_id)
    candidates, signals = [], []
    for (interaction, area, code), events in sorted(groups.items()):
        if len(events) < 2:
            continue
        record = {"area": area, "code": code, "count": len(events),
                  "evidence_ids": [event_id for event_id, _ in events]}
        if interaction:
            signals.append(record)
        else:
            candidates.append(triage(record, model))
    proposals = [
        {"area": area, "policy": CANDIDATE, "evidence_ids": sorted(codes.values())}
        for area, codes in sorted(alias_groups.items())
        if len(codes) > 1 and policy == BASELINE
    ]
    decisions = [
        {"at": at, "action": action, "from": previous, "to": next_policy, "evidence": json.loads(evidence)}
        for at, action, previous, next_policy, evidence in db.execute(
            "SELECT at, action, previous, next, evidence FROM decisions ORDER BY id"
        )
    ]
    return {"policy": policy, "product_candidates": candidates, "interaction_signals": signals,
            "factory_proposals": proposals, "decisions": decisions}


def errors(policy, cases):
    result = {}
    for case in cases:
        equal = key(policy, *case["left"]) == key(policy, *case["right"])
        result[case["name"]] = None if equal == case["same"] else (
            "false_merge" if equal else "missed_merge"
        )
    return result


def comparison(baseline, candidate, raw):
    cases = json.loads(raw)
    before, after = errors(baseline, cases), errors(candidate, cases)
    fixes = sorted(name for name in before if before[name] and not after[name])
    regressions = sorted(name for name in before if not before[name] and after[name])
    return {"baseline": baseline, "candidate": candidate, "dataset_sha256": hashlib.sha256(raw).hexdigest(),
            "cases": len(cases), "fixed": fixes, "regressions": regressions,
            "before": before, "after": after, "eligible": bool(fixes) and not regressions}


def evaluate(db):
    return comparison(current(db), CANDIDATE, (FIXTURES / "eval.json").read_bytes())


def transition(db, action, *, approved=False):
    if action == "promote" and not approved:
        raise ValueError("promotion requires --approve")
    with db:
        db.execute("BEGIN IMMEDIATE")
        before = current(db)
        if action == "promote":
            proposals = report(db)["factory_proposals"]
            results = evaluate(db)
            if not proposals or not results["eligible"]:
                raise ValueError("no observed proposal with a passing evaluation")
            after = CANDIDATE
            evidence = {"evaluation": results, "proposals": proposals}
        elif action == "rollback":
            if before == BASELINE:
                raise ValueError("already on baseline")
            after = BASELINE
            evidence = {"reason": "operator requested rollback"}
        else:
            raise ValueError("unknown transition")
        db.execute("UPDATE config SET policy = ? WHERE slot = 1", (after,))
        db.execute("INSERT INTO decisions(action, previous, next, evidence) VALUES (?, ?, ?, ?)",
                   (action, before, after, json.dumps(evidence)))
    return {"action": action, "from": before, "to": after}
