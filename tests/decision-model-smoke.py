"""Exercise System One triage from the real inbox CLI and serve loop with synthetic signals."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
FACTORY = Path(sys.argv[1]).resolve()
WORKER = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else ROOT / "workers" / "issue_decision_model.py"
CALLS = []
MODE = "normal"
DETAIL = "Editor write requests time out before confirmation."
sys.path.insert(0, str(ROOT / "workers"))
from issue_decision_model import QUESTION_SPECS as QUESTION_SPEC  # noqa: E402


def answers(confidence=0.9):
    return {
        "difficulty": {
            "type": "choice", "choice": "small", "confidence": confidence,
            "probabilities": {"small": 0.9, "medium": 0.05, "large": 0.01, "unknown": 0.04},
        },
        "threat": {
            "type": "choice", "choice": "low", "confidence": confidence,
            "probabilities": {"low": 0.9, "medium": 0.05, "high": 0.01, "unknown": 0.04},
        },
        "importance": {
            "type": "choice", "choice": "high", "confidence": confidence,
            "probabilities": {"low": 0.01, "medium": 0.04, "high": 0.9, "unknown": 0.05},
        },
    }


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        CALLS.append({
            "path": self.path,
            "api_key": self.headers.get("x-goog-api-key"),
            "authorization": self.headers.get("Authorization"),
            "request": request,
        })
        if MODE == "failure":
            self.send_error(503)
            return
        if MODE == "timeout":
            time.sleep(6)
            return
        if MODE == "duplicate":
            body = (b'{"answers":{"difficulty":{"choice":"small"},'
                    b'"threat":{"choice":"low"},"threat":{"choice":"high"},'
                    b'"importance":{"choice":"high"}}}')
        elif MODE == "authority":
            body = json.dumps({"answers": answers(), "authorize": True}).encode()
        elif MODE == "top_level":
            body = json.dumps({
                "difficulty": {"choice": "small"},
                "threat": {"choice": "low", "confidence": 0.5},
                "importance": {"choice": "high", "confidence": 1.0},
            }).encode()
        else:
            payload = answers(confidence=0.4 if MODE == "confidence" else 0.9)
            if MODE == "bad":
                payload["difficulty"]["choice"] = "extra"
            elif MODE == "shape":
                payload["importance"]["confidence"] = 1.5
            body = json.dumps({"model": "decision-test", "answers": payload, "usage": {"input_tokens": 10}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def invoke(db, *args, data=None):
    result = subprocess.run([FACTORY, "--db", db, *args], input=data, text=True,
                            capture_output=True, timeout=30, check=True)
    return json.loads(result.stdout)


def named(issues, code):
    return next(i for i in issues if i["code"] == code)


with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server, tempfile.TemporaryDirectory() as directory:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    temp = Path(directory)
    db = temp / "factory.sqlite3"
    key = temp / "api-key"
    key.touch(mode=0o600)
    key.write_text("fixture-key\n")
    cfg = temp / "model.json"
    cfg.write_text(json.dumps({
        "provider": "gemini", "url": f"http://127.0.0.1:{server.server_port}/v1beta/decisions",
        "model": "decision-test", "auth": "x-goog-api-key", "key_file": "api-key",
    }))
    catalog = temp / "signals.toml"
    catalog.write_text(
        '[[signal]]\narea="internal-editor"\ncode="write-timeout"\n'
        f'symptom="request-timeout"\ndetail="{DETAIL}"\n')
    events = [
        {"event_id": "private-receipt-a", "source": "human", "area": "internal-editor", "code": "write-timeout"},
        {"event_id": "private-receipt-b", "source": "human", "area": "internal-editor", "code": "write-timeout"},
        {"event_id": "private-receipt-c", "source": "human", "area": "internal-editor", "code": "unknown-code"},
    ]
    invoke(db, "collect", data="\n".join(map(json.dumps, events)) + "\n")
    runs = temp / "runs"
    runs.mkdir()
    with subprocess.Popen([FACTORY, "--db", db, "serve", "--runs", runs], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as service:
        try:
            for _ in range(100):
                baseline = invoke(db, "issues")
                if len(baseline) == 2:
                    break
                time.sleep(0.05)
            assert len(baseline) == 2
        finally:
            service.terminate()
            service.wait(timeout=5)
    assert not CALLS
    assert all("advisory" not in i for i in baseline)
    assert named(baseline, "write-timeout")["state"] == "needs-triage"
    opt_in = ("issues", "--decision-config", cfg, "--decision-worker", WORKER,
              "--decision-signal-map", catalog)
    actual = invoke(db, *opt_in)
    advised = named(actual, "write-timeout")
    assert advised["state"] == "needs-triage"
    assert advised["advisory"]["suggested_queue"] == "prioritized-backlog"
    assert advised["advisory"]["decision"]["classifier"] == "issue-triage-systemone-v1"
    assert "advisory" not in named(actual, "unknown-code")
    call, = CALLS
    upstream = call["request"]
    assert call["path"] == "/v1beta/decisions"
    assert call["api_key"] == "fixture-key" and call["authorization"] is None
    assert upstream["model"] == "decision-test"
    assert upstream["questions"] == QUESTION_SPEC
    assert "state" not in upstream
    assert upstream["input"] == (
        "area: internal-editor\ncode: write-timeout\nsymptom: request-timeout\n"
        f"detail: {DETAIL}\nrecurrence: several\ncount: 2"
    )
    assert "private-receipt" not in repr(upstream)
    assert "unknown-code" not in repr(upstream)
    # Hold a SQLite write lock while a slow decision runs. The explicit CLI never
    # acquires its own writable transaction or updates issue/authorization state.
    with sqlite3.connect(db) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        for MODE in ("bad", "shape", "duplicate", "authority", "failure", "timeout"):
            fallback = named(invoke(db, *opt_in), "write-timeout")["advisory"]
            assert fallback["suggested_queue"] == "needs-triage", MODE
            assert fallback["decision"]["classifier"] == "issue-triage-abstained-v1", MODE
            assert all(fallback["decision"][k] == "unknown" for k in ("difficulty", "threat", "importance")), MODE
        blocker.rollback()
    MODE = "confidence"
    low = named(invoke(db, *opt_in), "write-timeout")["advisory"]
    assert low["suggested_queue"] == "needs-triage"
    assert low["decision"]["classifier"] == "issue-triage-systemone-v1"
    assert all(low["decision"][k] == "unknown" for k in ("difficulty", "threat", "importance"))
    MODE = "top_level"
    top = named(invoke(db, *opt_in), "write-timeout")["advisory"]
    assert top["suggested_queue"] == "needs-triage"
    assert top["decision"]["classifier"] == "issue-triage-abstained-v1"
    # Liquid shape: state JSON + bearer auth, same questions.
    MODE = "normal"
    liquid_cfg = temp / "liquid.json"
    liquid_cfg.write_text(json.dumps({
        "provider": "liquid", "url": f"http://127.0.0.1:{server.server_port}/v1/decisions",
        "model": "d1-test", "auth": "bearer", "key_file": "api-key",
    }))
    liquid = invoke(db, "issues", "--decision-config", liquid_cfg,
                    "--decision-worker", WORKER, "--decision-signal-map", catalog)
    assert named(liquid, "write-timeout")["advisory"]["suggested_queue"] == "prioritized-backlog"
    liquid_call = CALLS[-1]
    assert liquid_call["authorization"] == "Bearer fixture-key" and liquid_call["api_key"] is None
    assert liquid_call["request"]["model"] == "d1-test"
    assert liquid_call["request"]["questions"] == QUESTION_SPEC
    assert liquid_call["request"]["state"] == {
        "area": "internal-editor", "code": "write-timeout", "symptom": "request-timeout",
        "detail": DETAIL, "recurrence": "several", "count": 2,
    }
    assert "input" not in liquid_call["request"]
    MODE = "normal"
    assert invoke(db, "issues") == baseline
    # serve constructs RemoteTriage once and persists the System One queue.
    before_serve = len(CALLS)
    with subprocess.Popen([
        FACTORY, "--db", db, "serve", "--runs", runs, "--poll-seconds", "1",
        "--decision-config", cfg, "--decision-worker", WORKER, "--decision-signal-map", catalog,
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as service:
        try:
            for _ in range(200):
                page = invoke(db, "issues")
                if named(page, "write-timeout")["state"] == "prioritized-backlog":
                    break
                time.sleep(0.05)
            assert named(page, "write-timeout")["state"] == "prioritized-backlog"
            assert named(page, "unknown-code")["state"] == "needs-triage"
        finally:
            service.terminate()
            service.wait(timeout=5)
    assert len(CALLS) == before_serve + 1
    assert named(invoke(db, "issues"), "write-timeout")["state"] == "prioritized-backlog"
    print("System One advisory inbox, serve wiring, closed payload, confidence fallback passed")
    server.shutdown()
