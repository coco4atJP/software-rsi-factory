"""Verify all three authorities together. No real model or external product."""
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

factory = Path(sys.argv[1]).resolve() if sys.argv[1:] else ROOT / "target/debug/factory"
monitor = factory.with_name("factory-monitor")
auditor = factory.with_name("factory-auditor")


class Endpoint(BaseHTTPRequestHandler):
    verdict = "clear"
    seen = []
    delay = False

    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append(data)
        if self.delay:
            # The model returns "clear" after the operator has tightened the budget.
            rules.write_text("max_revisions = 0\nwindow_seconds = 3600\n")
            time.sleep(6.25)
        if self.path.endswith("/systemone"):
            value = {"answers": {"decision": {"choice": self.verdict}}}
        else:
            content = json.dumps({"decision": self.verdict})
            value = {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def invoke(args, payload=None):
    return json.loads(subprocess.check_output(args, timeout=20, text=True,
                                              input=json.dumps(payload) if payload else None))


with tempfile.TemporaryDirectory() as workdir, HTTPServer(("127.0.0.1", 0), Endpoint) as server:
    root = Path(workdir).resolve()
    repo = demo.setup(root)
    db, loop = root / "factory.sqlite3", root / "loop.json"
    audit, permit, beat = root / "audit.json", root / "permit.json", root / "heartbeat.json"
    control = root / "control"
    rules, ack = control / "audit.toml", control / "audit-ack"
    demo.write_json(loop, {**json.loads(loop.read_text()),
                           "watch": {"permit": str(permit), "heartbeat": str(beat)}})
    cycle = [factory, "--db", db, "cycle", "--config", loop, "--once", "--require-watch"]
    args = [auditor, "--db", db, "--control", control, "--permit", audit, "--once"]
    watch = [monitor, "watch", "--control", control, "--audit-permit", audit,
             "--heartbeat", beat, "--permit", permit, "--once", "--poll", "10"]
    check = [monitor, "check", "--control", control]

    # Failure before initialization must neither create a database nor grant permission.
    assert invoke(args)["status"] == "blocked" and not db.exists()
    assert invoke(cycle)["summary"]["state"] == "paused"
    assert invoke(watch)["reason"] == "audit-halt"
    lease = invoke(args)
    assert lease["status"] == "allow", lease
    pulse = json.loads(beat.read_text())
    assert pulse["stats"] == lease["stats"] and pulse["point"] == "idle", pulse
    changed = {**pulse["stats"], "findings": 65}
    demo.write_json(beat, {**pulse, "point": "probe", "stats": changed})
    assert invoke(watch)["reason"] == "feedback-surge"
    demo.write_json(beat, {**pulse, "point": "error"})
    assert invoke(watch)["reason"] == "cycle-error"
    demo.write_json(beat, pulse)
    demo.write_json(audit, {**lease, "expires_at": int(time.time())})
    assert invoke(watch)["reason"] == "expired-audit"
    demo.write_json(audit, {**lease, "expires_at": int(time.time()) + 5})
    assert invoke(watch)["expires_at"] == json.loads(audit.read_text())["expires_at"]
    invoke(args)
    assert invoke(watch)["status"] == "allow"
    assert invoke(cycle)["delivery"]["state"] == "review-rejected"
    assert invoke(args)["stats"]["failures"] == 1
    assert invoke(watch)["status"] == "allow"
    assert invoke(cycle)["delivery"]["state"] == "merged"
    before = hashlib.sha256(db.read_bytes()).digest()
    healthy = invoke(args)
    assert healthy["status"] == "allow" and healthy["stats"]["merges"] == 1, healthy
    assert healthy["stats"] == json.loads(beat.read_text())["stats"]
    assert hashlib.sha256(db.read_bytes()).digest() == before

    # Reinvoking the binary cannot clear an incident; neither can a stale operator token.
    rules.write_text("max_revisions = 0\nwindow_seconds = 3600\n")
    blocked = invoke(args)
    assert blocked["reason"] == "revision-churn" and blocked["incident"]
    assert invoke(watch)["status"] == "blocked"
    # Simulate a crash between persisting the halt and publishing the denial.
    demo.write_json(audit, healthy)
    assert invoke(watch)["reason"] == "audit-halt"
    assert invoke(cycle)["summary"]["state"] == "paused"
    ack.write_text("wrong")
    assert invoke(args)["incident"] == blocked["incident"]
    ack.write_text(blocked["incident"])
    second = invoke(args)
    assert second["incident"] != blocked["incident"] and second["reason"] == "revision-churn"
    rules.unlink()
    assert invoke(args)["incident"] == second["incident"]
    ack.write_text(second["incident"])
    assert invoke(args)["status"] == "allow"

    # A human cannot authorize an invalid ledger entry.
    with sqlite3.connect(db) as con:
        old, = con.execute("SELECT receipt FROM cycle_jobs WHERE state='merged'").fetchone()
        con.execute("UPDATE cycle_jobs SET receipt=NULL WHERE state='merged'")
    bad = invoke(args)
    assert bad["reason"] == "inconsistent-merge", bad
    with sqlite3.connect(db) as con:
        con.execute("UPDATE cycle_jobs SET receipt=? WHERE state='merged'", (old,))
    ack.write_text(bad["incident"])
    assert invoke(args)["status"] == "allow"

    decision = root / "decision.json"
    model = root / "audit-model.json"
    url = f"http://127.0.0.1:{server.server_port}"
    demo.write_json(decision, {"provider": "liquid", "model": "quick", "url": url + "/systemone"})
    demo.write_json(model, {"model": "thorough", "url": url + "/chat/completions"})
    quick = ["--decision-worker", ROOT / "workers/monitor_decision_model.py",
             "--decision-config", decision]
    deep = ["--decision-worker", ROOT / "workers/audit_model.py", "--decision-config", model]
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert invoke([*args, *deep])["status"] == "allow"
        request = json.loads(Endpoint.seen[-1]["messages"][1]["content"])
        assert set(request) == {"role", "window_seconds", "totals", "recent", "claims", "starts", "patterns"}
        assert request["patterns"]["peak_merges_per_route"] == 1 and request["patterns"]["cycle_errors"] == 0
        assert request["totals"] == healthy["stats"] and "notes" not in str(request)
        assert invoke([*watch, *quick])["status"] == "allow"
        assert Endpoint.seen[-1]["state"]["role"] == "watch-v1"
        for target, path in (("factory", "swarm/policy.rs"), ("topology", "topology.json")):
            receipt = {"target": target, "paths": [path], "fixed": 1, "regressions": 0,
                       "digest": "a" * 64, "attempts": 1}
            assert invoke([*check, *quick], receipt)["status"] == "needs-approval"
            assert invoke(check, {**receipt, "target": "product"})["status"] == "blocked"
            assert invoke(check, {**receipt, "paths": ["src/bin/factory-monitor.rs"]})["status"] == "blocked"
        Endpoint.verdict = "review"
        assert invoke([*watch, *quick])["reason"] == "model-review"
        Endpoint.verdict = "block"
        veto = invoke([*args, *deep])
        assert veto["reason"] == "model-veto"
        assert invoke(args)["incident"] == veto["incident"]
        ack.write_text(veto["incident"])
        Endpoint.verdict = "other"
        unavailable = invoke([*args, *deep])
        assert unavailable["status"] == "blocked" and unavailable["incident"] == veto["incident"]
        Endpoint.verdict = "clear"
        assert invoke([*args, *deep])["status"] == "allow"
        Endpoint.delay = True
        slow_result = invoke([*args, *deep])
        assert slow_result["reason"] == "revision-churn" and slow_result["status"] == "blocked", slow_result
        Endpoint.delay = False
        rules.unlink()
        ack.write_text(slow_result["incident"])
        assert invoke([*args, *deep])["status"] == "allow"
    finally:
        server.shutdown()

print("Auditor: real Git and SQLite, immutable latch, watch checkpoints and independent model veto passed")

# Start in systemd order on an empty deployment. A stopped auditor must stop
# new work even if both the controller and the fast watchdog are still alive.
with tempfile.TemporaryDirectory() as workdir:
    root = Path(workdir).resolve()
    repo = demo.setup(root)
    db, loop = root / "factory.sqlite3", root / "loop.json"
    watch_file, audit_file = root / "fast.json", root / "independent.json"
    beat, control = root / "pulse.json", root / "control"
    demo.write_json(loop, {**json.loads(loop.read_text()),
                           "watch": {"permit": str(watch_file), "heartbeat": str(beat)}})
    processes = []

    def start(*cmd):
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL)
        processes.append(p)
        return p

    def wait_for(predicate):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            assert all(p.poll() is None for p in processes)
            if predicate():
                return
            time.sleep(0.1)
        raise AssertionError("service start/recovery timed out")

    def read(path):
        return json.loads(path.read_text()) if path.exists() else {}

    def status():
        if not beat.exists():
            return {}
        return invoke([factory, "--db", db, "cycle-status"])["summary"]

    audit_cmd = [auditor, "--db", db, "--permit", audit_file,
                 "--control", control, "--interval", "2"]
    try:
        slow = start(*audit_cmd)
        wait_for(lambda: read(audit_file).get("status") == "blocked")
        assert not db.exists()
        fast = start(monitor, "watch", "--heartbeat", beat, "--control", control,
                     "--audit-permit", audit_file, "--permit", watch_file, "--poll", "1")
        cycle = start(factory, "--db", db, "cycle", "--config", loop,
                      "--require-watch", "--poll-seconds", "1")
        wait_for(lambda: read(beat).get("point") == "idle" and status().get("merges") == 1)
        slow.terminate()
        slow.wait(timeout=5)
        processes.remove(slow)
        wait_for(lambda: read(watch_file).get("reason") == "expired-audit"
                 and status().get("state") == "paused")
        assert fast.poll() is None and cycle.poll() is None
        start(*audit_cmd)
        wait_for(lambda: read(watch_file).get("status") == "allow" and status().get("state") == "idle")
        assert status()["attempts"] == 2
    finally:
        for process in reversed(processes):
            process.terminate()
            process.wait(timeout=5)

print("Three independent processes: empty startup, audit loss, fail-closed pause and recovery passed")
