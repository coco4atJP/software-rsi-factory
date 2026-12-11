"""Adapter for an operator-supplied checkout of Swarm Harness.

Planning only: no model work, merge, or execution of a harness task.
"""
import json
import os
import subprocess
import uuid
from datetime import datetime, timezone
from tempfile import TemporaryDirectory

from .board import atom, publish, setup


def plan(db, *, harness, workspace, task):
    if not harness.is_file() or harness.name != "swarm-run.mjs":
        raise ValueError("pass the trusted swarm-harness checkout's swarm-run.mjs")
    if not workspace.is_dir() or not task.strip() or len(task) > 2000:
        raise ValueError("provide an existing workspace and a task of at most 2000 characters")
    setup(db)
    run = "plan-" + uuid.uuid4().hex
    pos = 0

    def record(event, **details):
        nonlocal pos
        pos += 1
        with db:
            db.execute("BEGIN IMMEDIATE")
            publish(db, run, "factory", pos,
                    {"event": event, "ts": datetime.now(timezone.utc).isoformat(), **details})

    record("run_start")
    try:
        with TemporaryDirectory(prefix="factory-swarm-") as tmp:
            env = {k: os.environ[k] for k in ("HOME", "PATH", "SYSTEMROOT") if k in os.environ}
            env["SWARM_RUNS_DIR"] = tmp
            proc = subprocess.run(
                ["node", str(harness.resolve()), "--dir", str(workspace.resolve()), "--task", task,
                 "--permissions", "readonly", "--dry-run", "--json"],
                env=env, cwd=tmp, capture_output=True, timeout=30, check=False,
            )
            if proc.returncode or len(proc.stdout) > 1024 * 1024:
                raise ValueError("swarm-harness planning failed")
            result = json.loads(proc.stdout)
            if not isinstance(result, dict) or result.get("dry_run") is not True or result.get("permissions") != "readonly":
                raise ValueError("swarm-harness did not confirm a read-only dry run")
            seats = result.get("preflight")
            if not isinstance(seats, list) or not 1 <= len(seats) <= 16 or any(
                not isinstance(seat, dict) or not atom(seat.get("role")) or type(seat.get("ok")) is not bool
                for seat in seats
            ):
                raise ValueError("invalid preflight result")
        record("plan", source="harness-dry-run")
        for seat in seats:
            record("preflight", role=seat["role"], harness=seat.get("harness"),
                   model=seat.get("model"), ok=seat["ok"])
    except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
        record("run_end", status="failed")
        raise ValueError(f"swarm-harness dry run failed (board run: {run})") from None
    ready = all(s["ok"] for s in seats)
    record("run_end", status="planned" if ready else "missing-seats")
    return {"run": run, "dry_run": True, "seats_ready": ready}
