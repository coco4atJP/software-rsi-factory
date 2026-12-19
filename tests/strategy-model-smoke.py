"""Exercise the probe designer against a local, tool-free model fixture."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
import threading

worker = Path(__file__).resolve().parents[1] / "workers/strategy_model.py"
task = {"role": "design-probe", "probe": "reload", "area": "editor", "code": "draft-lost",
        "allowed": ["save", "edit", "reload"], "current": ["edit", "save"],
        "signal": "draft-overwrite", "source": "review"}
candidate = {"steps": ["edit", "save", "edit", "reload"]}
requests = []
reply = {}


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        assert self.headers["Authorization"] == "Bearer fixture"
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert "tools" not in payload and payload["model"] == "probe-test"
        system, user = payload["messages"]
        assert system["role"] == "system" and user["role"] == "user"
        requests.append(json.loads(user["content"]))
        response = json.dumps({"choices": [{"finish_reason": "stop", "message": reply}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def run(answer, status=0, data=task, **extra):
    reply.clear()
    reply.update(content=json.dumps(answer), **extra)
    result = subprocess.run([worker], input=json.dumps(data).encode(), cwd=tmp,
                            env={"FACTORY_MODEL_CONFIG": str(cfg)}, capture_output=True, timeout=10)
    assert result.returncode == status and not result.stderr, result
    if status:
        assert not result.stdout
    else:
        assert json.loads(result.stdout) == answer and requests[-1] == data


with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server, tempfile.TemporaryDirectory() as tmp:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    key = Path(tmp) / "key"
    key.touch(mode=0o600)
    key.write_text("fixture")
    cfg = Path(tmp) / "model.json"
    cfg.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                               "model": "probe-test", "key_file": key.name}))
    run(candidate)
    run({"steps": ["reload"] * 12}, data={**task, "source": "agent-tester"})
    for steps in ([], ["save"] * 13, task["current"], ["exec"], "save", [["edit"]]):
        run({"steps": steps}, 22)
    run({**candidate, "approve": True}, 22)
    run(candidate, 22, tool_calls=[{"id": "tool"}])
    count = len(requests)
    for change in ({"suite": ["private-case"]}, {"current": ["unknown"]}, {"allowed": ["bad id"]},
                   {"current": []}, {"allowed": list(map(str, range(33)))}, {"signal": "free form text"}, {"role": "review"}):
        run(candidate, 20, {**task, **change})
    assert len(requests) == count, "invalid input crossed the model boundary"
    server.shutdown()
print("probe designer: bounded steps, private-suite exclusion and invalid proposals passed")
