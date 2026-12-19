"""Exercise the real Factory CLI with a deterministic compatibility endpoint."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

root = Path(__file__).resolve().parents[1]
factory = Path(sys.argv[1]).resolve()
worker = root / "workers/basket_chat_model.py"
solver = root / "workers/basket_solver.py"
calls = []
mode = "normal"


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        assert self.headers.get("Authorization") == "Bearer fixture-key"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert request["model"] == "fixture"
        assert request["stream"] is False and "tools" not in request
        if len(request["messages"]) == 1:
            assert request["messages"] == [{"role": "user", "content": "Say harbor."}]
            answer = {"content": "harbor"}
            if mode == "tool":
                answer["tool_calls"] = [{"id": "fixture-tool"}]
            body = json.dumps({"choices": [{"finish_reason": "stop", "message": answer}]})
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.encode())
            return
        task = json.loads(request["messages"][-1]["content"])
        assert set(task) == {"witness", "allowed_rules", "independent_failures_so_far"}
        calls.append(task)
        if mode == "unavailable":
            self.send_error(503, "do-not-echo-provider-detail")
            return
        if mode == "redirect":
            self.send_response(307)
            self.send_header("Location", "/not-allowed")
            self.end_headers()
            return
        rule = "subtract-two" if "subtract-two" in task["allowed_rules"] else "subtract-removed"
        content = json.dumps({"rule": rule}) if mode != "bad" else '{"rule":"show-original"}'
        body = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": content}}]})
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_args):
        pass


def cli(*args, fail=None, input_text=None):
    run = subprocess.run([factory, *args], input=input_text, text=True, capture_output=True, timeout=50)
    if fail:
        assert run.returncode != 0 and fail in run.stderr, run
        assert "fixture-key" not in run.stderr and "do-not-echo" not in run.stderr
        return
    assert run.returncode == 0, run
    return json.loads(run.stdout) if run.stdout else None


with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server, tempfile.TemporaryDirectory() as d:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    temp = Path(d)
    key = temp / "api-key"
    key.touch(mode=0o600)
    key.write_text("fixture-key\n")
    cfg = temp / "model.json"
    cfg.write_text(json.dumps({
        "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
        "model": "fixture", "key_file": "api-key",
    }))
    probe = ("model-check", "--worker", worker, "--model-config", cfg)
    assert cli(*probe)["state"] == "model-connected"
    cli("model-check", "--worker", solver, "--model-config", cfg, fail="did not confirm model inference")
    prompt_db = temp / "must-remain-absent.sqlite3"
    prompt = ("--db", prompt_db, "model-prompt", "--worker", worker, "--model-config", cfg)
    assert cli(*prompt, input_text="Say harbor.") == {"state": "model-responded", "text": "harbor"}
    assert not prompt_db.exists()
    cli(*prompt, input_text="x" * 513, fail="at most 512 UTF-8 bytes")
    mode = "tool"
    cli(*prompt, input_text="Say harbor.", fail="invalid proposal")
    mode = "normal"
    key.chmod(0o644)
    cli(*probe, fail="invalid model configuration")
    key.chmod(0o600)
    mode = "bad"
    cli(*probe, fail="invalid proposal")
    mode = "redirect"
    cli(*probe, fail="model request failed")

    db = temp / "pilot.sqlite3"
    stage = temp / "staging"
    cli("--db", db, "pilot-report")
    run = ("--db", db, "pilot-serve", "--reproducer", solver, "--proposer", worker,
           "--model-config", cfg, "--staging-dir", stage, "--window-seconds", "2", "--once")
    mode = "unavailable"
    cli(*run, fail="model request failed")
    assert not list(stage.iterdir()), "no staging on failed inference"
    mode = "normal"
    cli(*run)
    assert calls[-2]["independent_failures_so_far"] == []
    assert len(calls[-1]["independent_failures_so_far"]) == 1
    for _ in range(15):
        cli(*run)
        files = list(stage.glob("*.json"))
        if files:
            break
        time.sleep(0.25)
    (artifact,) = files
    assert json.loads(artifact.read_text())["rule"].strip() == "subtract-removed"
    print("model probe, rejection, retry, independent verification and staging passed")
    server.shutdown()
