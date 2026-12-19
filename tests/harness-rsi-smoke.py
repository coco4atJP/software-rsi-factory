"""Use the real Pi binary, temporary copies and a synthetic loopback model."""
import json
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import runpy
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/harness-rsi.py"
WORKER = ROOT / "workers/runtime_pi.py"
ops = runpy.run_path(str(SCRIPT))
h = ops["harness"]
pi = Path(os.environ.get("FACTORY_TEST_PI", ROOT / "runtime/pi/node_modules/.bin/pi")).resolve(strict=True)
_, original = h.stock(pi)
EDIT = json.dumps({"edits": [{"path": "time.ts", "before": "25", "after": "24"}]})
TASK = {"issue": {"area": "time", "code": "midnight", "persona": "backend"},
        "base": "a" * 40, "paths": ["time.ts"], "files": {"time.ts": "return 25;\n"}}
FENCED = "```json\n" + EDIT + "\n```"
EMPTY = '{"edits": []}'


class Model(ops["Replay"]):
    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer dummy-test-key":
            self.send_error(403)
            return
        super().do_POST()


def admin(*args, success=True):
    result = subprocess.run([sys.executable, SCRIPT, "--config", cfg, *args],
                            capture_output=True, timeout=240, cwd=root)
    assert (result.returncode == 0) == success, (args, result.stderr)
    if success:
        return json.loads(result.stdout)
    assert not result.stdout


def job(reply, status, followup=None, turns=1):
    server.reply, server.repair, server.turns = reply, followup, 0
    process = subprocess.run([WORKER, "--config", cfg], input=json.dumps(TASK).encode(),
                             capture_output=True, timeout=25, cwd=root)
    assert process.returncode == status and not process.stderr, (process.returncode, process.stderr)
    assert server.turns == turns, server.turns
    if status:
        assert not process.stdout
    else:
        assert "+return 24;" in json.loads(process.stdout)["patch"]


with tempfile.TemporaryDirectory() as temp, ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(temp).resolve()
    cfg, state, key = root / "pi.json", root / "state", root / "key"
    key.write_text("dummy-test-key\n")
    key.chmod(0o600)
    (root / "models.json").write_text(json.dumps({"providers": {"local": {
        "baseUrl": f"http://127.0.0.1:{server.server_port}/v1", "api": "openai-completions",
        "models": [{"id": "probe", "contextWindow": 8192, "maxTokens": 1024}],
    }}}))
    cfg.write_text(json.dumps({"node": shutil.which("node"), "pi": str(pi), "model": "local/probe",
        "key_file": key.name, "pi_agent_dir": ".", "routes": {
            "time/midnight": {"paths": TASK["paths"], "expected": "Use 24 hours per day."}}}))
    assert admin("init", "--state", state)["active"] == h.STOCK
    admin("propose", success=False)
    key.chmod(0o644)
    job(EDIT, 21, turns=0)
    key.chmod(0o600)
    job(EDIT, 0)
    job("comment\n" + FENCED, 22)
    job(FENCED.replace("time.ts", "other.ts"), 22)
    assert admin("status")["signals"] == []
    job(FENCED, 22)
    job(EMPTY, 22)
    assert admin("status")["signals"] == ["empty-edits", "json"]
    # The resident proposer publishes a candidate, never an authorization.
    with subprocess.Popen([sys.executable, SCRIPT, "--config", cfg, "watch", "--poll-seconds", "1"],
                          cwd=root, stdout=subprocess.PIPE) as watcher, selectors.DefaultSelector() as ready:
        try:
            ready.register(watcher.stdout, selectors.EVENT_READ)
            assert ready.select(180), "resident proposal timeout"
            proposal = json.loads(watcher.stdout.readline())
        finally:
            watcher.terminate()
            watcher.wait(timeout=5)
    digest, receipt = proposal["digest"], Path(proposal["receipt"])
    assert proposal["fixed"] == 2 and proposal["regressions"] == 0
    assert all(t not in receipt.read_text() for t in ["time.ts", "dummy-test-key", "midnight"])
    assert "session.prompt" in proposal["source"] and "factoryOutput" in proposal["source"]
    assert admin("status")["active"] == h.STOCK
    admin("activate", "e" * 64, success=False)
    admin("activate", digest, success=False)  # extra turn is a separate decision
    catalog = root / "models.json"
    original_catalog = catalog.read_text()
    catalog.write_text(original_catalog.replace("127.0.0.1", "192.0.2.1"))
    admin("activate", digest, "--allow-extra-turn", success=False)
    job(EDIT, 21, turns=0)
    catalog.write_text(original_catalog)
    controls = root / "controls.json"
    controls.write_text("{}")
    admin("activate", digest, "--allow-extra-turn", "--suite", controls, success=False)
    assert admin("activate", digest, "--allow-extra-turn")["active"] == digest
    job(FENCED, 0)
    job(EMPTY, 0, FENCED, 2)
    job(EMPTY, 22, EMPTY, 2)
    job(FENCED.replace("time.ts", "other.ts"), 22)
    job(FENCED + "\n" + FENCED, 22)
    job(EDIT, 0)
    admin("rollback", "e" * 64, success=False)
    assert admin("rollback", digest)["active"] == h.STOCK
    assert admin("status")["signals"] == []
    admin("activate", digest, "--allow-extra-turn", success=False)
    job(FENCED, 22)
    job(EMPTY, 22)
    # Damaged receipts never become executable code. Recover without a
    # second model request and allow an explicit reset to the pinned stock.
    data = json.loads(cfg.read_text())
    data["harness"]["active"] = digest
    cfg.write_text(json.dumps(data))
    receipt.chmod(0o600)
    receipt.write_text("{}")
    job(EDIT, 0)
    job(FENCED, 22)
    assert admin("status")["fallback"]
    assert admin("rollback", digest, "--stock")["active"] == h.STOCK
    # The supervising cycle can be stopped while Pi has its own session.
    fake = root / "slow-cli"
    pid = root / "child.pid"
    fake.write_text("#!/usr/bin/python3\nimport os,time\nfrom pathlib import Path\n"
                    f"Path({str(pid)!r}).write_text(str(os.getpid()))\ntime.sleep(20)\n")
    fake.chmod(0o700)
    data = json.loads(cfg.read_text())
    data.pop("harness")
    cfg.write_text(json.dumps({**data, "pi": str(fake)}))
    with subprocess.Popen([WORKER, "--config", cfg], stdin=subprocess.PIPE, cwd=root) as child:
        child.stdin.write(json.dumps(TASK).encode())
        child.stdin.close()
        try:
            for _ in range(200):
                if pid.is_file() and pid.read_text():
                    break
                time.sleep(0.01)
            pi_pid = int(pid.read_text())
        finally:
            child.terminate()
            assert child.wait(timeout=5) == 128 + signal.SIGTERM
        try:
            os.kill(pi_pid, 0)
        except ProcessLookupError:
            pass
        else:
            raise AssertionError("Pi outlived the supervisor")
    assert original == h.stock(pi)[1]
    assert all(item.stat().st_size == 0 for item in (state / "observed").iterdir())
    server.shutdown()
    print(json.dumps({"pi": "1.10.0", "cases": len(proposal["before"]), "before": sum(proposal["before"]),
                      "after": sum(proposal["after"]), "regressions": proposal["regressions"],
                      "max_turns": 2, "rollback": True, "fallback": True, "model": "fixture"}))
