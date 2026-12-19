"""Exercise real Git delivery, monitor and grading adapters against loopback fixtures."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

BIN = ROOT / "target/debug"
CALLS = []


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        role = data["model"]
        CALLS.append(role)
        if role == "decision":
            assert self.path == "/systemone"
            facts = data["state"]
            if self.server.grade == "offline":
                self.send_error(503)
                return
            answer = {"choice": self.server.grade}
            if self.server.grade == "uncertain":
                answer = {"choice": "low", "confidence": 0.1}
            result = {"answers": {"grade": answer}}
        else:
            assert role == "fallback" and self.path == "/v1/chat/completions"
            assert data["response_format"]["json_schema"]["strict"] is True
            facts = json.loads(data["messages"][-1]["content"])
            obj = json.dumps({"grade": self.server.second})
            result = {"choices": [{"finish_reason": "stop", "message": {"content": obj}}]}
        assert set(facts) == {"files", "additions", "deletions", "patch_bytes",
                              "reviewed", "sensitive", "ambiguous"}
        assert facts["files"] == facts["additions"] == facts["deletions"] == 1
        assert facts["reviewed"] and not facts["ambiguous"]
        assert facts["sensitive"] == self.server.sensitive and "billing" not in str(data)
        assert "storage.json" not in str(data) and "private-slip" not in str(data)
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def evidence(root, grading):
    repo = demo.setup(root)
    cfg = json.loads((root / "loop.json").read_text())
    cfg["probes"] = []
    cfg["routes"][0]["personas"] = ["storage"]
    demo.write_json(root / "loop.json", cfg)
    path = root / "delivery.json"
    delivery = json.loads(path.read_text())
    if grading:
        delivery["grading"] = {}
        for role in ("decision", "fallback"):
            if role == "fallback" and grading == "primary":
                continue
            adapter = root / role
            adapter_config = root / (role + ".json")
            settings = {"model": role}
            if role == "decision":
                settings.update(provider="liquid", url=URL + "/systemone")
            else:
                settings.update(url=URL + "/v1/chat/completions")
            demo.write_json(adapter_config, settings)
            cmd = [sys.executable, "-I", ROOT / "workers/grade_model.py",
                   "--config", adapter_config, "--role", role]
            adapter.write_text("#!/bin/sh\nexec " + shlex.join(list(map(str, cmd))) + "\n")
            adapter.chmod(0o700)
            delivery["grading"][role] = str(adapter)
        demo.write_json(path, delivery)
    event = {"source": "human", "area": "editor", "code": "draft-lost", "event_id": "private-slip"}
    cli(root, "collect", stdin=json.dumps(event) + "\n")
    return repo


def cli(root, *args, stdin=None, error=None):
    p = subprocess.run([BIN / "factory", "--db", root / "db", *args], cwd=root,
                       input=stdin, capture_output=True, text=True, timeout=30)
    if error:
        assert p.returncode and error in p.stderr, p
        return None
    assert p.returncode == 0, p
    return json.loads(p.stdout)


def tick(root, error=None):
    result = cli(root, "cycle", "--config", "loop.json", "--once", error=error)
    return result and result["delivery"]


with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    URL = f"http://127.0.0.1:{server.server_port}"
    for mode, first, second, expected, source in [
        (None, None, None, "low", "offline"),
        ("both", "medium", None, "medium", "decision"),
        ("sensitive", "low", None, "high", "decision"),
        ("both", "unknown", "low", "low", "fallback"),
        ("both", "unknown", "high", "high", "fallback"),
        ("both", "critical", None, "critical", "decision"),
        ("both", "unknown", "unknown", "unknown", "fallback"),
        ("both", "unknown", "bad", "invalid", "fallback"),
        ("primary", "unknown", None, "unknown", "decision"),
        ("both", "offline", None, "retrying", "decision"),
        ("both", "uncertain", None, "invalid", "decision"),
        ("both", "bad", None, "invalid", "decision"),
    ]:
        CALLS.clear()
        server.grade, server.second = first, second
        server.sensitive = mode == "sensitive"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = evidence(root, mode)
            if server.sensitive:
                proposal = root / "propose.py"
                proposal.write_text(proposal.read_text().replace(
                    "after = json.dumps", 'config["billing"] = False\nafter = json.dumps'))
            base = demo.git(repo, "rev-parse", demo.BRANCH)
            result = tick(root, "invalid delivery adapter response" if expected == "invalid" else None)
            assert CALLS == (["decision"] * bool(mode) + ["fallback"] * bool(second)), CALLS
            if expected in ("invalid", "unknown", "high", "critical", "retrying"):
                assert demo.git(repo, "rev-parse", demo.BRANCH) == base
            if expected == "invalid":
                continue
            if expected == "unknown":
                assert result["state"] == "blocked" and result["grade_source"] == source, result
                continue
            if expected == "retrying":
                assert result["state"] == "retrying", result
                server.grade = "low"
                result = tick(root)
                assert CALLS == ["decision", "decision"], CALLS
                expected = "low"
            receipt = result["receipt"]
            assert receipt["grade"] == expected and receipt["grade_source"] == source, receipt
            if expected in ("high", "critical"):
                assert receipt["status"] == "needs-approval", receipt
                approval = root / "control/approval"
                approval.write_text("b" * 64)
                assert tick(root) is None and demo.git(repo, "rev-parse", demo.BRANCH) == base
                approval.write_text(receipt["digest"])
                if expected == "critical":
                    # A later downgrade cannot reuse an approval of the old assessment.
                    server.grade = "low"
                    refreshed = tick(root)["receipt"]
                    assert refreshed["grade"] == "low" and refreshed["status"] == "needs-approval"
                    assert refreshed["digest"] != receipt["digest"]
                    assert demo.git(repo, "rev-parse", demo.BRANCH) == base
                    approval.write_text(refreshed["digest"])
                result = tick(root)
                assert result["receipt"]["reason"] == "operator-approved", result
            assert result["state"] == "merged", result
            assert demo.git(repo, "rev-parse", demo.BRANCH) != base
            if mode is None or expected == "high":
                args = [BIN / "factory-auditor", "--once", "--db", root / "db",
                        "--control", root / "control", "--permit", root / "audit.json", "--interval"]
                assert subprocess.run([*args, "121"], capture_output=True).returncode == 2
                for interval in ("61", "120"):
                    bounded = json.loads(subprocess.check_output([*args, interval]))
                    assert bounded["status"] == "allow" and bounded["expires_at"] - bounded["issued_at"] == 121
                lease = json.loads(subprocess.check_output([*args, "60"]))
                assert lease["status"] == "allow" and lease["expires_at"] - lease["issued_at"] == 121
                if expected == "high":
                    # Simulate a mismatched approval record in the disposable ledger.
                    with sqlite3.connect(root / "db") as db:
                        db.execute("UPDATE cycle_jobs SET receipt=json_set(receipt,'$.reason','automatic')")
                    lease = json.loads(subprocess.check_output([*args, "60"]))
                    assert lease["reason"] == "inconsistent-merge", lease
    server.shutdown()
print("Change grading: independent evidence, explicit abstention, escalation, outages, approvals and lease bounds passed")
