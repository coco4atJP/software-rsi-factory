"""Exercise the onboarding CLI, fresh DB, real Git and opt-in local model wiring."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import socket
import time
import sqlite3
import subprocess
import sys
import tempfile
import threading
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SETUP = [sys.executable, ROOT / "scripts/setup-factory.py"]
CALLS = []
DUMMY = "fixture-credential-only"
EDIT = {"edits": [{"path": "src/time.py", "before": "100", "after": "60"}]}


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert "uncommitted-marker" not in str(request)
        model = request["model"]
        if model == "other":
            assert "Check boundary values" in request["messages"][0]["content"]
        auth = self.headers.get("Authorization")
        assert auth == ("Bearer " + DUMMY if model in ("coder", "other") else None)
        stream = request.get("stream")
        if model == "judge":
            assert self.path == "/systemone"
            assert "src/time.py" not in str(request)
            if "grade" in request["questions"]:
                stage = "grade"
                reply = {"answers": {"grade": {"choice": self.server.grade}}}
            else:
                stage = "triage"
                reply = {"answers": {k: {"choice": v} for k, v in
                         dict(threat="low", importance="high", difficulty="small").items()}}
        else:
            assert self.path == "/v1/chat/completions"
            if model == "auditor":
                assert "src/time.py" not in str(request)
                stage, value = "fallback", {"grade": "low"}
            elif stream:
                stage, value = "pi", EDIT
            elif "patch" in json.loads(request["messages"][-1]["content"]):
                stage, value = "review", {"approved": True}
            else:
                stage, value = "propose", EDIT
            reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]}
        CALLS.append((model, stage))
        if stream:
            chunks = [{"id": "fixture", "object": "chat.completion.chunk", "created": 1,
                       "model": model, "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                      for delta, reason in [({"role": "assistant", "content": json.dumps(EDIT)}, None),
                                            ({}, "stop")]]
            body = ("".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n").encode()
        else:
            body = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def run(*args, fail=False, stdin=None):
    result = subprocess.run(args, cwd=tmp, input=stdin, text=True, capture_output=True, timeout=40)
    assert DUMMY not in result.stdout + result.stderr
    assert bool(result.returncode) == fail, result
    return result.stdout


def init(out, *extras, fail=False):
    return run(*SETUP, "init", "--example", "clock", "--out", out, "--model", "coder",
               "--url", chat, "--key-file", key, *extras, fail=fail)


def check_clock(out):
    with sqlite3.connect(out / "factory.sqlite3") as db:
        assert db.execute("SELECT name FROM feedback_product").fetchone() == ("clock",)
    assert json.loads(run(out / "run", "report"))["added"] == 1
    result = json.loads(run(out / "run", "once"))
    assert result["delivery"]["state"] == "merged", result
    assert json.loads(run(out / "run", "status"))["summary"]["merges"] == 1
    for branch, expected in [("main", "100"), ("factory/integration", "60")]:
        content = run("git", "-C", out / "clock", "show", branch + ":src/time.py")
        assert "return h * " + expected in content
    return result["delivery"]



def supervision(out, fail_child):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([out / "run", "supervised", "--port", str(port)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    state = out / "supervisor"
    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise AssertionError(process.communicate())
            if (state / "permit.json").is_file():
                status = json.loads(run(out / "run", "status"))["summary"]
                if status["merges"] == 1 and status["permitted"]:
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("supervised cycle did not merge")
        assert json.loads((state / "audit.json").read_text())["status"] == "allow"
        pids = {}
        for _ in range(4):
            name, pid = process.stdout.readline().strip().split(" pid=")
            pids[name] = int(pid)
        assert set(pids) == {"auditor", "cycle", "dashboard", "monitor"}
        if fail_child:
            os.kill(pids["monitor"], signal.SIGTERM)
        else:
            process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=10)
        assert DUMMY not in stdout + stderr
        assert process.returncode == (1 if fail_child else 0), (process.returncode, stderr[-1200:])
        assert not (state / "permit.json").exists()
        for pid in pids.values():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            raise AssertionError("child survived shutdown")
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=6)


def cleanup_race():
    stop = runpy.run_path(str(SETUP[1]))["stop_children"]
    for status in (0, None):
        permit = Mock()
        child = Mock(pid=123)
        child.poll.return_value = status
        other = Mock(pid=124)
        def terminate(pid, sig):
            if pid == child.pid:
                raise PermissionError("group cannot be signalled")
        with patch("os.killpg", side_effect=terminate) as sent, patch("time.sleep"):
            try:
                stop({"monitor": other, "cycle": child}, permit)
            except PermissionError:
                assert status is None, "already exited group prevented cleanup"
            else:
                assert status == 0, "ignored a live process permission error"
            sent.assert_any_call(other.pid, signal.SIGTERM)
            child.wait.assert_called_once()
            other.wait.assert_called_once()
            permit.unlink.assert_called_once_with(missing_ok=True)


cleanup_race()
with tempfile.TemporaryDirectory() as d, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
    tmp = Path(d).resolve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    chat = base + "/v1/chat/completions"
    key = tmp / "private-key"
    key.write_text(DUMMY + "\n")
    key.chmod(0o644)
    out = tmp / "factory with ' spaces"
    init(out, fail=True)
    assert not out.exists()
    key.chmod(0o600)
    grading = ["--decision-url", base + "/systemone", "--decision-model", "judge",
               "--audit-url", chat, "--audit-model", "auditor"]
    init(out, *grading, "--symptom", "save-failed")
    assert not out.stat().st_mode & 0o077
    for f in out.glob("*.json"):
        assert DUMMY not in f.read_text()
    before = (out / "delivery.json").read_bytes()
    init(out, fail=True)
    assert (out / "delivery.json").read_bytes() == before
    run(*SETUP, "doctor", out)
    key.chmod(0o644)
    run(*SETUP, "doctor", out, fail=True)
    key.chmod(0o600)
    assert not CALLS
    server.grade = "unknown"
    assert check_clock(out)["receipt"]["grade_source"] == "fallback"
    assert CALLS == [("judge", "triage"), ("coder", "propose"), ("coder", "review"),
                     ("judge", "grade"), ("auditor", "fallback")], CALLS

    CALLS.clear()
    peers = tmp / "peers"
    init(peers, *grading, "--peer-model", "other")
    server.grade = "low"
    assert check_clock(peers)["receipt"]["grade_source"] == "decision"
    assert sorted(CALLS[:2]) == [("coder", "propose"), ("other", "propose")]
    assert CALLS[2:] == [("coder", "review"), ("judge", "grade")], CALLS
    CALLS.clear()

    # Existing checkout: no checkout, reset, verification or provider access at setup time.
    repo = out / "clock"
    head = run("git", "-C", repo, "rev-parse", "factory/integration")
    check = tmp / "verify"
    check.write_text('#!/bin/sh\ntouch "' + str(tmp / "unexpected") + '"\n')
    check.chmod(0o700)
    args = [*SETUP, "init", "--repo", repo, "--check", check, "--expected", "Convert minutes",
            "--model", "coder", "--url", chat]
    for path in ["src/main.rs", "absent.py", "../x", ".git/config"]:
        run(*args, "--path", path, "--out", tmp / "bad", fail=True)
        assert not (tmp / "bad").exists()
    run(*args, "--path", "src/time.py", "--out", repo / "state", fail=True)
    run(*args, "--path", "src/time.py", "--out", tmp / "existing")
    run(*SETUP, "doctor", tmp / "existing")
    assert not (tmp / "unexpected").exists()
    assert run("git", "-C", repo, "rev-parse", "factory/integration") == head
    assert not run("git", "-C", repo, "status", "--porcelain")
    wizard = tmp / "wizard"
    run(*SETUP, "init", stdin="\n".join(["", str(wizard), chat, "coder", str(key), "", "", "", ""]))
    run(*SETUP, "doctor", wizard)
    assert not CALLS

    # Attach a separate existing Git checkout without an integration branch.
    # Only committed bytes are available to the proposer. Local work is untouched.
    external = tmp / "outside-product"
    run("git", "clone", "--quiet", "--no-local", "--single-branch", "--branch", "main", repo, external)
    (external / "src/time.py").write_text("uncommitted-marker")
    ops = tmp / "operator"
    run(*SETUP, "init", "--repo", external, "--product", "clock", "--area", "clock", "--code", "unit",
        "--check", out / "check", "--expected", "Convert hours to minutes", "--model", "coder",
        "--url", chat, "--key-file", key, "--path", "src/time.py", "--out", ops)
    assert not CALLS
    run(ROOT / "target/debug/factory", "--db", ops / "factory.sqlite3", "collect",
        stdin=(out / "clock.jsonl").read_text())
    assert json.loads(run(ops / "run", "once"))["delivery"]["state"] == "merged"
    assert CALLS == [("coder", "propose"), ("coder", "review")]
    assert (external / "src/time.py").read_text() == "uncommitted-marker"
    assert run("git", "-C", external, "branch", "--show-current").strip() == "main"
    assert "h * 60" in run("git", "-C", external, "show", "factory/integration:src/time.py")
    CALLS.clear()

    # No npm access. An operator can additionally use a real, locally installed Pi CLI.
    if shutil.which("node") and tuple(map(int, run("node", "--version").strip()[1:].split("."))) >= (22, 19, 0):
        pi = os.getenv("FACTORY_TEST_PI")
        if not pi:
            fake = tmp / "pi"
            fake.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
catalog = json.loads((Path(os.environ["PI_CODING_AGENT_DIR"]) / "models.json").read_text())
assert catalog['providers']['local']['apiKey'] == %r
assert '--no-tools' in sys.argv and '--no-mcp' in sys.argv and '--no-session' in sys.argv
assert json.load(sys.stdin)['task']['files']['src/time.py'].endswith('return h * 100\\n')
print(%r)
""" % (DUMMY, json.dumps(EDIT)))
            fake.chmod(0o700)
        pi_out = tmp / "pi-factory"
        init(pi_out, "--pi", pi or fake)
        run(*SETUP, "doctor", pi_out)
        assert not CALLS and DUMMY not in (pi_out / "pi-agent/models.json").read_text()
        check_clock(pi_out)
        assert CALLS == ([("coder", "pi")] if pi else []) + [("coder", "review")]
    CALLS.clear()
    run(wizard / "run", "report")
    supervision(wizard, fail_child=False)
    supervision(wizard, fail_child=True)
    assert CALLS == [("coder", "propose"), ("coder", "review")]
    server.shutdown()
print("Setup: wizard, offline checks, Git isolation, peer proposals, grade escalation, model wiring and supervised shutdown passed")
