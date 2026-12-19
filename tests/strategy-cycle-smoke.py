"""Model-designed scenarios, held-out scoring and later live exploration across restarts."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
FACTORY = Path(sys.argv[1]).resolve() if sys.argv[1:] else ROOT / "target/debug/factory"
calls = []


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        assert b"broken" not in raw and b"healthy" not in raw
        task = json.loads(json.loads(raw)["messages"][1]["content"])
        assert set(task) == {"role", "area", "code", "current", "allowed", "signal", "source", "probe"}
        calls.append(task)
        if task["probe"] == "reload" and self.path.startswith("/failure/"):
            self.send_error(503)
            return
        reply = {"content": json.dumps({"steps": ["save", "reload"]})}
        body = json.dumps({"choices": [{"finish_reason": "stop", "message": reply}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def scenario(base, false_positive, manual=False, failure=False):
    def cli(*args, data=None):
        command = [FACTORY, "--db", base / "db.sqlite", *args]
        return json.loads(subprocess.check_output(command, cwd=base, input=data, timeout=30))

    def tick():
        return cli("cycle", "--config", "loop.json", "--once")

    calls.clear()
    control = base / "control"
    control.mkdir(parents=True)
    (control / "eval.json").write_text(json.dumps({"feedback": [
        {"probe": "reload", "case": "broken", "finding": True},
        {"probe": "reload", "case": "healthy", "finding": False},
    ]}))
    (base / "model.json").write_text(json.dumps({
        "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
        "model": "local-fixture",
    }))
    probe = base / "probe.py"
    probe.write_text(
        "#!/usr/bin/env python3\nimport json, sys\nfrom pathlib import Path\n"
        "d = json.load(sys.stdin)\n"
        "scenario = d['case'] or Path(__file__).with_suffix('.live').read_text()\n"
        f"broken = scenario == 'broken' or {false_positive}\n"
        "print(json.dumps({'finding': broken and d['steps'] == ['save', 'reload']}))\n"
    )
    probe.chmod(0o700)
    probe.with_suffix(".live").write_text("healthy")
    (base / "loop.json").write_text(json.dumps({
        "product": "notes", "control": "control",
        "strategy_model": {"worker": str(ROOT / "workers/strategy_model.py"), "config": "model.json"},
        "probes": [{"id": "reload", "area": "editor", "code": "draft-lost", "worker": "probe.py",
                    "allowed": ["save", "reload"], "steps": ["save"]}],
    }))
    observation = {"event_id": "obs", "source": "human", "area": "editor", "code": "draft-lost"}
    cli("collect", data=json.dumps(observation).encode() + b"\n")
    if failure:
        model = base / "model.json"
        settings = json.loads(model.read_text())
        settings["url"] = settings["url"].replace("/v1/", "/failure/v1/")
        model.write_text(json.dumps(settings))
        for _ in range(3):
            assert tick()["summary"]["feedback_version"] == 0
        assert len(calls) == 2, "failed design requests must be retried only once"
        return
    if manual:
        (control / "policy.toml").write_text("auto_feedback = false\n")
        tick()
        pending, = cli("cycle-status")["changes"]
        assert pending["status"] == "needs-approval"
        (control / "approval").write_text("0" * 64)
        assert tick()["summary"]["feedback_version"] == 0
        (control / "approval").write_text(pending["digest"])
    tick()
    state = cli("cycle-status")
    change, = [c for c in state["changes"] if c["slot"] == "steps/reload"]
    assert change["target"] == "feedback" and change["status"] == ("blocked" if false_positive else "allow"), state
    assert change["assessment"]["fixed"] == 1 and change["assessment"]["regressions"] == int(false_positive)
    assert state["summary"]["feedback_version"] == int(not false_positive)
    assert len(calls) == 1 and calls[0]["source"] == "human" and calls[0]["current"] == ["save"], calls
    tick()
    assert len(calls) == 1, "same evidence triggered another paid call"
    assert not any(i["kind"] == "agent-tester" for i in cli("issues"))
    probe.with_suffix(".live").write_text("broken")
    tick()
    found = [i for i in cli("issues") if i["kind"] == "agent-tester"]
    assert len(found) == int(not false_positive), found
    if found:
        assert found[0]["state"] == "investigate" and found[0]["code"] == "draft-lost"


with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server, tempfile.TemporaryDirectory() as tmp:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    scenario(Path(tmp) / "passing", False)
    scenario(Path(tmp) / "manual", False, manual=True)
    scenario(Path(tmp) / "regression", True)
    scenario(Path(tmp) / "failure", False, failure=True)
    server.shutdown()
print("strategy cycle: independent evaluation, deduplication, live detection and veto passed")
