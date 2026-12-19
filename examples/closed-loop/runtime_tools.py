"""A disposable tool-building experiment with synthetic model responses. No external API."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Thread

import demo
import evolution

ROOT = Path(__file__).resolve().parents[2]
ROUTE = "editor/draft-lost"
SOURCE = r'''fn contains(data: &[u8], word: &[u8]) -> bool {
    data.windows(word.len()).any(|w| w == word)
}

fn unsafe_save(data: &[u8]) -> bool {
    data.split(|c| *c == b'\n').any(|line|
        line.starts_with(b"+{") && contains(line, b"\"per_note\": false"))
}

pub fn step(point: i32, attempt: i32, prior: i32, advice: i32, data: &[u8]) -> i32 {
    if point == 3 && contains(data, b"\"persist\": false") { return 1; }
    if point == 1 && unsafe_save(data) { return 1; }
    if point == 0 && prior == 1 {
        if advice < 0 { return 2; }
        if advice == 1 { return 3; }
    }
    if point == 2 && attempt > 1 {
        if advice < 0 { return 2; }
        if advice == 1 { return 1; }
    }
    0
}
'''
EDIT = {"edits": [{"path": "storage.json", "before": '{"persist": false, "per_note": false}',
                  "after": '{"persist": true, "per_note": true}'}]}


def case(point, data, expected=0, retry=False, attention=False):
    return {"point": point, "attempt": 0 if point == 3 else 2 if retry else 1,
            "prior": int(retry), "data": data, "attention": attention, "expected": expected}


SUITE = [
    case(0, "storage.json"), case(0, "draft.json", 3, True, True),
    case(0, "draft.json", 0, True, False),
    case(1, '-{"per_note": false}\n+{"per_note": true}'),
    case(1, '+{"per_note": false, "persist": true}', 1),
    case(2, "verified"), case(2, "verified", 1, True, True), case(2, "verified", 0, True),
    case(3, '{"persist": true}'), case(3, '{"v": 2, "persist": false}', 1),
]


class Models(BaseHTTPRequestHandler):
    """Fake proposals, decisions and optional Pi streaming API, loopback only."""
    def log_message(self, *_):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(request)
        mime = "application/json"
        if self.path == "/v1/systemone":
            choice = "yes" if request["state"]["point"] == 0 else "no"
            data = {"answers": {"attention": {"type": "choice", "choice": choice}}}
        elif request.get("stream"):
            mime = "text/event-stream"
            response = [{"id": "local", "object": "chat.completion.chunk", "created": 1,
                         "model": "fixture", "choices": [{"index": 0, "delta": delta,
                                                        "finish_reason": reason}]}
                        for delta, reason in [({"role": "assistant", "content": json.dumps(EDIT)}, None),
                                              ({}, "stop")]]
            body = ("".join("data: " + json.dumps(c) + "\n\n" for c in response)
                    + "data: [DONE]\n\n").encode()
        else:
            data = {"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(self.server.design)}}]}
        if mime == "application/json":
            body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def setup(root, url, real_pi=None):
    repo = demo.setup(root)
    control = root / "control"
    (control / "eval.json").unlink()  # isolate runtime evolution from conventional learning
    (control / "runtime-grants").mkdir()
    demo.write_json(control / "runtime-eval.json", SUITE)
    agent = root / "pi-agent"
    agent.mkdir()
    pi = root / "pi"
    demo.write_json(agent / "models.json", {"providers": {"local": {
        "baseUrl": url, "api": "openai-completions", "apiKey": "fixture",
        "models": [{"id": "fixture", "contextWindow": 8192, "maxTokens": 768}],
    }}})
    if real_pi:
        pi = Path(real_pi).resolve(strict=True)
    else:
        pi.write_text("#!/usr/bin/python3\nimport sys,json\n"
                      "assert '--no-tools' in sys.argv and '--no-extensions' in sys.argv\n"
                      "assert list(json.load(sys.stdin)['task']['files']) == ['storage.json']\n"
                      f"print({json.dumps(EDIT)!r})\n")
        pi.chmod(0o700)
    demo.write_json(root / "pi.json", {"node": shutil.which("node"), "pi": str(pi),
        "pi_agent_dir": "pi-agent", "model": "local/fixture",
        "routes": {ROUTE: {"paths": ["storage.json"], "expected": "Persist each note separately."}}})
    demo.write_json(root / "decision.json", {"provider": "liquid", "model": "local",
                                            "url": url + "/systemone"})
    demo.write_json(root / "model.json", {"model": "fixture", "url": url + "/chat/completions"})
    settings = evolution.settings()
    settings.pop("proposal")
    workers = ROOT / "workers"
    settings.update({"worker": str(workers / "runtime_wasm.py"), "routes": [ROUTE], "scan": ROUTE,
        "audit_permit": "audit.json",
        "brief": "Detect lost persistence, catch unsafe shared saves and seek help on retries.",
        **{name: {"worker": str(workers / f"runtime_{name}.py"), "config": name + ".json"}
           for name in ("pi", "decision", "model")}})
    loop = root / "loop.json"
    demo.write_json(loop, {**json.loads(loop.read_text()), "factory_runtime": settings})
    return repo


def run(root, factory, server):
    real_pi = os.environ.get("FACTORY_TEST_PI")
    repo = setup(root, f"http://127.0.0.1:{server.server_port}/v1", real_pi)
    control, loop, db = root / "control", root / "loop.json", root / "factory.sqlite3"

    def tick():
        return json.loads(subprocess.check_output(
            [factory, "--db", db, "cycle", "--config", loop, "--once"], cwd=root, timeout=80))

    def audit():
        report = json.loads(subprocess.check_output([factory.with_name("factory-auditor"),
            "--db", db, "--control", control, "--permit", root / "audit.json", "--once"]))
        assert report["status"] == "allow", report

    assert tick()["summary"]["state"] == "paused"  # Initialize the ledger, without running work.
    audit()
    first = tick()
    assert first["delivery"]["state"] == "review-rejected", first
    proposal, = first["changes"]
    assert (proposal["status"], proposal["fixed"], proposal["regressions"]) == ("needs-approval", 4, 0), first
    assert len(server.calls) == 1
    prompt = json.loads(server.calls[0]["messages"][1]["content"])
    assert prompt["trigger"] == "review" and prompt["history"] == [[1, 2, 0]]
    assert "data" not in prompt and "storage.json" not in json.dumps(prompt)
    print("1. 初案がレビューで却下。模擬モデルのRust案が10件中4件を改善、回帰なし。", file=sys.stderr)
    # End the first job under the old code. Authorize only in this disposable directory.
    assert tick()["delivery"]["state"] == "merged"
    digest = proposal["digest"]
    (control / "runtime-grants" / digest).write_text(digest)
    deployed = tick()
    assert deployed["changes"][0]["status"] == "allow" and len(server.calls) == 1, deployed
    audit()
    # Remove the original sensor and stop the designer; leave the runtime active.
    cfg = json.loads(loop.read_text())
    cfg["probes"] = []
    cfg["factory_runtime"].pop("model")
    demo.write_json(loop, cfg)
    assert tick()["delivery"] is None
    evolution.regress(repo)
    scanned = tick()
    assert scanned["probes"][0]["probe"] == "runtime/scan", scanned
    assert scanned["delivery"]["feedback"]["code"] == "runtime-precheck", scanned
    print("2. 元の検出器を外して再発。新ツールが発見し、上書きを招く修正をテスト前に差し戻し。", file=sys.stderr)
    again = tick()
    assert again["delivery"]["state"] == "merged", again
    trace = again["delivery"]["runtime"]
    assert [s["action"] for s in trace["steps"]] == [3, 0, 0], trace
    assert [s["advice"] for s in trace["steps"]] == [1, -1, 0], trace
    assert len(server.calls) == 3 + int(bool(real_pi)), server.calls
    assert demo.check_product(repo, demo.BRANCH) == {"a": "tea", "b": "coffee"}
    audit()
    print("3. Decision Modelに再試行時とレビュー後の2回照会。Piの提案を検証して統合。", file=sys.stderr)
    (control / "rollback").write_text(digest)
    assert tick()["reverted"]["digest"] == digest
    (control / "rollback").unlink()
    (control / "runtime-grants" / digest).unlink()
    audit()
    return {"models": "loopback fixtures", "pi_cli": "installed" if real_pi else "fixture",
            "design": proposal, "execution": trace, "rolled_back": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--factory", type=Path, default=ROOT / "target/debug/factory")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="runtime-") as directory, ThreadingHTTPServer(("127.0.0.1", 0), Models) as api:
        api.design = {"source": SOURCE}
        api.calls = []
        Thread(target=api.serve_forever, daemon=True).start()
        print(json.dumps(run(Path(directory).resolve(), args.factory.resolve(), api), indent=2))
