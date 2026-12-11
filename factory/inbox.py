"""Local feedback queue; job identity is independent of last seen evidence."""
import hashlib
import json
import time

from .core import current, key as symptom_key, report
from .lanes import BaselineDecisionModel, triage


def setup(db):
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS factory_issues (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, area TEXT NOT NULL,
            code TEXT NOT NULL, state TEXT NOT NULL, evidence INTEGER NOT NULL,
            updated_at REAL NOT NULL, UNIQUE(kind, area, code)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS inbox_cursor (
            id INTEGER PRIMARY KEY CHECK(id=1), event_count INTEGER NOT NULL,
            last_row INTEGER NOT NULL, policy TEXT NOT NULL
        )""")


def sync_issues(db, now=None):
    now = time.time() if now is None else now
    with db:
        db.execute("BEGIN IMMEDIATE")
        count, newest = db.execute("SELECT COUNT(*), COALESCE(MAX(rowid),0) FROM events").fetchone()
        cursor = (count, newest, current(db))
        if db.execute("SELECT event_count,last_row,policy FROM inbox_cursor WHERE id=1").fetchone() == cursor:
            return 0
        records = report(db)
        # A single explicit report becomes a triageable issue, without treating it as a proven defect.
        known = {(row["area"], row["code"]) for row in records["product_candidates"]}
        counts = {}
        explicit = set()
        for area, code, source, count in db.execute(
                "SELECT area,code,source,COUNT(*) FROM events WHERE source!='interaction' GROUP BY area,code,source"):
            signature = symptom_key(cursor[2], area, code)
            counts[signature] = counts.get(signature, 0) + count
            if source == "human":
                explicit.add(signature)
        for area, code in sorted(explicit - known):
            records["product_candidates"].append(
                triage({"area": area, "code": code, "count": counts[(area, code)]}, BaselineDecisionModel())
            )
        changes = 0
        active = set()
        for kind, rows in (
            ("product", records["product_candidates"]),
            ("friction", records["interaction_signals"]),
        ):
            for row in rows:
                area, code, evidence = row["area"], row["code"], row["count"]
                key = hashlib.sha256(json.dumps([kind, area, code]).encode()).hexdigest()
                # Friction enters investigation, never a confirmed defect or fix.
                state = "investigate" if kind == "friction" else row["queue"]
                active.add(key)
                changes += db.execute(
                    """INSERT INTO factory_issues VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(id) DO UPDATE SET
                       state=excluded.state, evidence=excluded.evidence, updated_at=excluded.updated_at
                       WHERE factory_issues.evidence != excluded.evidence
                          OR factory_issues.state != excluded.state""",
                    (key, kind, area, code, state, evidence, now),
                ).rowcount
        for (key,) in db.execute("SELECT id FROM factory_issues WHERE state != 'inactive'").fetchall():
            if key not in active:
                changes += db.execute(
                    "UPDATE factory_issues SET state='inactive', updated_at=? WHERE id=?",
                    (now, key),
                ).rowcount
        db.execute("INSERT OR REPLACE INTO inbox_cursor VALUES (1, ?, ?, ?)", cursor)
    return changes
