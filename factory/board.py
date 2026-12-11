"""Local shared board: structured events, no prompts or raw tool output."""
import json
import re
from datetime import datetime, timezone

ATOM = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}")
EVENTS = {
    "run_start", "plan", "preflight", "lane_start", "lane_retry", "lane_handoff",
    "lane_done", "verify_start", "verdict", "fix_round", "merged", "run_end",
}


def atom(value):
    return isinstance(value, str) and bool(ATOM.fullmatch(value))


def setup(db):
    with db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS swarm_board (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, run TEXT NOT NULL,
                origin TEXT NOT NULL, position INTEGER NOT NULL, at TEXT NOT NULL,
                event TEXT NOT NULL, details TEXT NOT NULL,
                UNIQUE (run, origin, position)
            )
        """)


def publish(db, run, origin, pos, raw):
    """Publish a sequenced, replayable event; callers manage the transaction."""
    if not atom(run) or origin not in ("harness", "factory") or type(pos) is not int or pos < 0:
        raise ValueError("invalid board event identity")
    if not isinstance(raw, dict) or not isinstance(raw.get("event"), str):
        raise ValueError("invalid board event")
    event = raw["event"]
    if event not in EVENTS:
        return False
    at = raw.get("ts")
    if not isinstance(at, str) or len(at) > 40:
        raise ValueError("invalid board timestamp")
    try:
        parsed = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        raise ValueError("invalid board timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError("board timestamp must have a timezone")
    at = parsed.astimezone(timezone.utc).isoformat()
    details = {}
    for name in ("lane", "harness", "model", "from", "to", "source", "status", "seat", "verdict", "role"):
        if atom(raw.get(name)):
            details[name] = raw[name]
    for name in ("chars", "elapsed_s", "files", "round"):
        value = raw.get(name)
        if type(value) in (int, float) and 0 <= value <= 10**12:
            details[name] = value
    for name in ("ok", "merged"):
        if type(raw.get(name)) is bool:
            details[name] = raw[name]
    if isinstance(raw.get("lanes"), list):
        details["lanes"] = [lane for lane in raw["lanes"][:30] if atom(lane)]
    body = (at, event, json.dumps(details, sort_keys=True))
    old = db.execute(
        "SELECT at,event,details FROM swarm_board WHERE run=? AND origin=? AND position=?",
        (run, origin, pos),
    ).fetchone()
    if old is not None:
        if old != body:
            raise ValueError("board source changed at a previously imported position")
        return False
    db.execute("INSERT INTO swarm_board(run,origin,position,at,event,details) VALUES (?,?,?,?,?,?)",
               (run, origin, pos, *body))
    return True


def read_board(db, *, run=None, after=0, limit=200):
    setup(db)
    if run is not None and not atom(run):
        raise ValueError("invalid run id")
    if after < 0 or not 1 <= limit <= 1000:
        raise ValueError("invalid board cursor or limit")
    return [
        {"seq": seq, "run": run_id, "origin": origin, "at": at, "event": event, **json.loads(details)}
        for seq, run_id, origin, at, event, details in db.execute(
            "SELECT seq,run,origin,at,event,details FROM swarm_board "
            "WHERE seq > ? AND (? IS NULL OR run = ?) ORDER BY seq LIMIT ?",
            (after, run, run, limit),
        )
    ]


def import_harness(db, path, *, run=None):
    """Import the complete prefix of a growing Swarm Harness JSONL board."""
    run = run if run is not None else path.parent.name
    if not atom(run):
        raise ValueError("invalid run id")
    setup(db)
    added = 0
    with path.open("rb") as log, db:
        db.execute("BEGIN IMMEDIATE")
        for pos in range(1, 20002):
            line = log.readline(65537)
            if not line:
                break
            if len(line) > 65536 or pos == 20001:
                raise ValueError("board import exceeds size limit")
            if not line.endswith(b"\n"):
                break  # The producer may still be writing the last line.
            try:
                raw = json.loads(line)
                added += publish(db, run, "harness", pos, raw)
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"invalid board event at line {pos}: source changed" if
                                 str(exc) == "board source changed at a previously imported position"
                                 else f"invalid board event at line {pos}") from None
    return {"run": run, "imported": added}
