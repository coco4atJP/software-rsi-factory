"""A synthetic human report through the CLI, four real adapters and one loopback fixture."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

calls = []


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        assert b"private-receipt" not in raw
        data = json.loads(raw)
        role = data["model"]
        calls.append(role)
        if role == "triage":
            assert data["state"]["code"] == "draft-lost"
            if len(calls) == 1:
                self.send_error(503)
                return
            threat = "unknown" if data["state"]["count"] == 1 else "low"
            reply = {"answers": {"difficulty": {"choice": "small"}, "threat": {"choice": threat},
                                 "importance": {"choice": "high"}}}
        elif role == "monitor":
            assert data["state"]["target"] == "product" and data["state"]["path_count"] == 1
            assert b"storage.json" not in raw
            assert demo.git(repo, "rev-parse", demo.BRANCH) == base
            reply = {"answers": {"decision": {"choice": "clear"}}}
        else:
            task = json.loads(data["messages"][-1]["content"])
            if role == "propose":
                answer = {"edits": [{"path": "storage.json", "before": task["files"]["storage.json"],
                                     "after": json.dumps({"persist": True, "per_note": True}) + "\n"}]}
            else:
                assert role == "review" and '"per_note": true' in task["patch"]
                answer = {"approved": True}
            reply = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}
        body = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tmp).resolve()
    repo = demo.setup(root)
    base = demo.git(repo, "rev-parse", demo.BRANCH)
    url = f"http://127.0.0.1:{server.server_port}"
    cfg = json.loads((root / "loop.json").read_text())
    cfg["probes"] = []
    for name, role, script in (("triage", "triage", "issue"), ("monitor_model", "monitor", "monitor")):
        cfg[name] = {"worker": str(ROOT / f"workers/{script}_decision_model.py"), "config": role + ".json"}
        demo.write_json(root / cfg[name]["config"], {"model": role, "provider": "liquid", "url": url + "/systemone"})
    cfg["triage"]["signal_map"] = "signals.toml"
    (root / "signals.toml").write_text('[[signal]]\narea="editor"\ncode="draft-lost"\nsymptom="save-failed"\n')
    demo.write_json(root / "loop.json", cfg)
    adapter = root / "adapter.json"
    demo.write_json(adapter, {"propose": "propose.json", "review": "review.json",
                              "expectations": {"editor/draft-lost": "Persist notes independently."}})
    for role in ("propose", "review"):
        demo.write_json(root / (role + ".json"), {"model": role, "url": url + "/v1/chat/completions"})
        cmd = [sys.executable, "-B", ROOT / "workers/delivery_model.py", "--role", role, "--config", adapter]
        (root / (role + ".py")).write_text("#!/bin/sh\nexec " + shlex.join(list(map(str, cmd))) + "\n")

    def cli(*args, data=None):
        cmd = [ROOT / "target/debug/factory", "--db", root / "db.sqlite", *args]
        return json.loads(subprocess.check_output(cmd, cwd=root, input=data, timeout=30))

    def report(n):
        event = {"source": "human", "area": "editor", "code": "draft-lost", "event_id": f"private-receipt-{n}"}
        cli("collect", data=json.dumps(event).encode() + b"\n")

    cycle = ("cycle", "--config", "loop.json", "--once")
    report(1)
    for n in (1, 2):  # Transport failure, then an explicit abstention.
        assert cli(*cycle)["summary"]["attempts"] == 0
        assert cli("issues")[0]["state"] == "needs-triage"
        assert calls == ["triage"] * n and demo.git(repo, "rev-parse", demo.BRANCH) == base
    report(2)
    delivery = cli(*cycle)["delivery"]
    assert calls == ["triage"] * 3 + ["propose", "review", "monitor"], calls
    assert delivery["state"] == "merged" and delivery["receipt"]["status"] == "allow", delivery
    assert delivery["receipt"]["head"] == demo.git(repo, "rev-parse", demo.BRANCH)
    assert demo.check_product(repo, "main") == {"a": None, "b": None}
    assert demo.check_product(repo, demo.BRANCH) == {"a": "tea", "b": "coffee"}
    server.shutdown()
print("cycle models: failure, abstention, new evidence, proposal, review, monitor and Git integration passed")
