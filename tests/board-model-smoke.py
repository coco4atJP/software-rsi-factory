"""Real board and worker, disposable Git and SQLite, synthetic loopback chat API."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

FACTORY = ROOT / "target/debug/factory"
PICKER = ROOT / "workers/board_model.py"
requests = []
message = {}


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        assert self.path == "/v1/chat/completions"
        assert self.headers["Authorization"] == "Bearer fixture-only"
        body = json.loads(raw)
        assert set(body) == {"model", "stream", "max_tokens", "messages"}
        assert body["model"] == "picker" and body["stream"] is False
        instruction, prompt = body["messages"]
        assert instruction["role"] == "system" and prompt["role"] == "user"
        assert b"fixture-only" not in raw and b"private-id" not in raw
        assert b"storage.json" not in raw and str(root).encode() not in raw
        requests.append(json.loads(prompt["content"]))
        out = json.dumps({"choices": [{"finish_reason": "stop", "message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *_args):
        pass


def cli(*args, data=None, ok=True):
    result = subprocess.run([FACTORY, "--db", root / "factory.sqlite3", *args], cwd=root,
                            input=data, capture_output=True, timeout=30, text=True)
    assert "fixture-only" not in result.stdout + result.stderr
    assert (result.returncode == 0) == ok, (args, result.stderr)
    if ok:
        return json.loads(result.stdout)
    assert "private-response" not in result.stderr


def pick(content, ok=True, **extra):
    message.clear()
    message.update(content=content, **extra)
    count = len(requests)
    result = cli("cycle", "--config", "loop.json", "--once", ok=ok)
    assert len(requests) == count + 1
    assert requests[-1] == {"offers": [
        {"ticket": "t1", "area": "editor", "code": "display", "attempt": 1,
         "priority": 4, "eligible": ["frontend"]},
        {"ticket": "t2", "area": "editor", "code": "draft-lost", "attempt": 1,
         "priority": 4, "eligible": ["frontend", "storage"]},
    ]}
    return result


with tempfile.TemporaryDirectory(prefix="board-model-") as tmp, ThreadingHTTPServer(
        ("127.0.0.1", 0), Endpoint) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = Path(tmp).resolve()
    repo = demo.setup(root)
    base = demo.git(repo, "rev-parse", demo.BRANCH)
    cfg = json.loads((root / "loop.json").read_text())
    cfg["probes"] = []
    cfg["routes"].insert(0, dict(cfg["routes"][0], code="display", personas=["frontend"]))
    key = root / "key"
    key.touch(mode=0o600)
    key.write_text("fixture-only")
    config = root / "picker.json"
    demo.write_json(config, {"url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                             "model": "picker", "key_file": key.name})
    cfg["board_config"] = config.name
    demo.write_json(root / "loop.json", cfg)
    cli("cycle", "--config", "loop.json", "--once", ok=False)
    cfg["board_worker"] = str(PICKER)
    demo.write_json(root / "loop.json", cfg)
    for route in cfg["routes"]:
        event = {"event_id": "private-id-" + route["code"], "source": "human",
                 "area": "editor", "code": route["code"]}
        cli("collect", data=json.dumps(event) + "\n")

    card = {"ticket": "a" * 64, "area": "editor", "code": "draft-lost",
            "attempt": 1, "priority": 4, "eligible": ["storage"]}
    for bad in ([card, card], [dict(card, extra="secret")], [dict(card, attempt=True)],
                [dict(card, eligible=["storage", "storage"])], [dict(card, ticket="private-id")]):
        request = {"role": "pick-ticket", "offers": bad}
        result = subprocess.run([PICKER], input=json.dumps(request), text=True, capture_output=True,
                                cwd=root, env={"FACTORY_MODEL_CONFIG": str(config)}, timeout=10)
        assert result.returncode == 20 and not result.stdout and not result.stderr
    assert not requests

    skipped = pick("null")
    assert skipped["delivery"] is None and skipped["summary"]["pending"] == 2
    choice = '{"ticket":"t2","persona":"storage"}'
    for bad in ("private-response", '{"ticket":"t3","persona":"storage"}',
                '{"ticket":"t1","persona":"storage"}', '{"ticket":"t2","persona":"reviewer"}',
                '{"ticket":"t1","ticket":"t2","persona":"storage"}',
                '{"ticket":"t2","persona":"storage","approval":true}'):
        pick(bad, ok=False)
    pick(choice, ok=False, tool_calls=[{"id": "forbidden"}])
    state = cli("cycle-status")
    assert state["summary"]["attempts"] == 0 and state["board"]["open"] == 2
    assert demo.git(repo, "rev-parse", demo.BRANCH) == base

    chosen = pick(choice)
    assert chosen["delivery"]["persona"] == "storage"
    assert chosen["delivery"]["state"] == "merged"
    assert chosen["summary"]["attempts"] == 1 and chosen["summary"]["pending"] == 1
    state = cli("cycle-status")
    assert state["jobs"][0]["code"] == "draft-lost"
    assert [t["code"] for t in state["board"]["tickets"] if t["state"] == "open"] == ["display"]
    assert demo.check_product(repo, demo.BRANCH) == {"a": "tea", "b": "coffee"}
    server.shutdown()
print("board model: private aliases, abstention, rejected replies and non-default issue+owner passed")
