"""Drive both product wrappers through a loopback fixture and apply the generated diff."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading

worker = Path(__file__).resolve().parents[1] / "workers/delivery_model.py"
calls = []
reply = {}


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        request = json.loads(body)
        assert self.path == "/v1/chat/completions"
        assert self.headers["Authorization"] == "Bearer sample-" + request["model"]
        assert b"private-id" not in body
        assert request["stream"] is False and "tools" not in request
        system, user = request["messages"]
        assert system["role"] == "system" and "convert hours to minutes" in system["content"]
        assert user["role"] == "user"
        calls.append((request["model"], json.loads(user["content"])))
        response = json.dumps({"choices": [{"finish_reason": "stop", "message": reply}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def run(role, data, answer, expected=0, **extra):
    reply.clear()
    reply.update(content=json.dumps(answer), **extra)
    ret = subprocess.run([operator / role], cwd=work, env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
                         input=json.dumps(data).encode(), capture_output=True, timeout=10)
    assert ret.returncode == expected, ret
    assert not ret.stderr, ret
    if expected:
        assert not ret.stdout, ret
        return
    return json.loads(ret.stdout)


with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server, tempfile.TemporaryDirectory() as tmp:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    operator = Path(tmp) / "operator files"
    work = Path(tmp) / "product"
    operator.mkdir()
    work.mkdir()
    cfg = operator / "adapter.json"
    cfg.write_text(json.dumps({"propose": "propose.json", "review": "review.json",
                               "expectations": {"clock/unit": "convert hours to minutes"}}))
    for role in ("propose", "review"):
        key = operator / (role + ".key")
        key.touch(mode=0o600)
        key.write_text("sample-" + role)
        (operator / (role + ".json")).write_text(json.dumps({
            "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
            "model": role, "key_file": key.name,
        }))
        wrapper = operator / role
        wrapper.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(str(arg)) for arg in
                           [sys.executable, "-B", worker, "--config", cfg, "--role", role]) + "\n")
        wrapper.chmod(0o700)

    files = {"src/time.py": "def minutes(h):\n    return h * 100\n", "label.txt": "時間\r\n時間"}
    for path, content in files.items():
        (work / path).parent.mkdir(exist_ok=True)
        (work / path).write_bytes(content.encode())
    subprocess.run(["git", "init", "-q", "--template="], cwd=work, check=True)
    subprocess.run(["git", "-c", "core.autocrlf=false", "add", "--", *files], cwd=work, check=True)
    issue = {"area": "clock", "code": "unit", "id": "private-id", "persona": "backend",
             "previous": {"code": "wrong-result", "detail": "private-id"}}
    task = {"base": "a" * 40, "issue": issue, "paths": list(files)}
    propose = {**task, "files": files}
    edit = {"path": "src/time.py", "before": "100", "after": "60"}
    label = {"path": "label.txt", "before": "時間\r\n時間", "after": "表示\r\n分"}
    patch = run("propose", propose, {"edits": [label, edit]})["patch"]
    assert calls[-1] == ("propose", {"area": "clock", "code": "unit", "files": files,
                                     "persona": "backend", "previous": "wrong-result"})
    subprocess.run(["git", "apply", "--cached", "--whitespace=error-all", "-"],
                   cwd=work, input=patch.encode(), check=True)
    assert subprocess.check_output(["git", "show", ":src/time.py"], cwd=work).endswith(b"return h * 60\n")
    assert subprocess.check_output(["git", "show", ":label.txt"], cwd=work) == label["after"].encode()

    review = {**task, "head": "b" * 40, "patch": patch}
    for verdict in ({"approved": True}, {"approved": False, "reason": "missing-context"}):
        assert run("review", review, verdict) == verdict
        assert calls[-1] == ("review", {"area": "clock", "code": "unit",
                                        "paths": list(files), "patch": patch})
    for bad in ({"approved": 1}, {"approved": True, "reason": "extra"},
                {"approved": False, "reason": "unbounded sentence"}):
        run("review", review, bad, expected=22)
    for edits in ([], [edit, edit], [{**edit, "path": "../monitor"}], [{**label, "before": "時間"}]):
        run("propose", propose, {"edits": edits}, expected=22)
    run("propose", propose, {"edits": [edit]}, expected=22, tool_calls=[{"id": "fake"}])
    count = len(calls)
    run("propose", {**propose, "issue": {"area": "clock", "code": "unknown"}}, {}, expected=20)
    run("propose", {**propose, "paths": ["src/time.py"]}, {}, expected=20)
    assert len(calls) == count
    server.shutdown()
print("delivery models: loopback proposal, Git apply, independent review and rejection passed")
