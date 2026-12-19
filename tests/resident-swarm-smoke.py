"""Exercise parallel proposals, per-route process reuse and rejection of stale replies."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

factory = ROOT / "target/debug/factory"

# Both processes must reach the barrier before either produces a proposal.
worker = r'''#!/usr/bin/env python3
import difflib, json, os, sys, time
from pathlib import Path
base = Path(__file__).parent
peer = Path(__file__).stem == "peer"
for line in (sys.stdin if peer else [sys.stdin.read()]):
    value = json.loads(line)
    req = value["request"] if peer else value
    tag = req["base"]
    (base/(tag+str(peer))).touch()
    deadline = time.monotonic()+4
    while not (base/(tag+str(not peer))).exists():
        if time.monotonic() > deadline:
            sys.exit(21)
        time.sleep(0.02)
    before = req["files"]["storage.json"]
    review = (base/"review-failure").exists() and not peer
    after = json.dumps({"persist":peer or review,"per_note":not review})+"\n"
    patch = "".join(difflib.unified_diff(before.splitlines(True),after.splitlines(True),
                    fromfile="a/storage.json",tofile="b/storage.json"))
    reply = {"patch":patch}
    if peer:
        with (base/"pids").open("a") as log:
            print(os.getpid(),value["nonce"],file=log)
        reply.update(nonce="old" if (base/"stale").exists() else value["nonce"], status=0)
    print(json.dumps(reply),flush=True)
'''


def setup(root):
    repo = demo.setup(root)
    for role in ("propose", "peer"):
        exe = root / (role + ".py")
        exe.write_text(worker)
        exe.chmod(0o700)
    path = root / "delivery.json"
    config = json.loads(path.read_text())
    config["swarm"] = [{"id": "backup", "worker": "peer.py", "resident": True}]
    demo.write_json(path, config)
    return repo, [factory, "--db", root / "factory.sqlite3"]


with tempfile.TemporaryDirectory() as temp:
    home = Path(temp).resolve()
    repo, cli = setup(home)
    loop = subprocess.Popen([*cli, "cycle", "--config", home / "loop.json", "--poll-seconds", "1"],
                            stdout=subprocess.DEVNULL)
    try:
        for count in (1, 2):
            deadline = time.monotonic() + 28
            while True:
                assert loop.poll() is None
                time.sleep(0.2)
                response = subprocess.run([*cli, "cycle-status"], capture_output=True, timeout=5)
                status = {} if response.returncode else json.loads(response.stdout)
                summary = status.get("summary", {})
                if summary.get("merges") == count and summary["state"] == "idle":
                    break
                assert time.monotonic() < deadline, status
            assert summary["attempts"] == count, summary
            assert status["jobs"][0]["swarm"] == {
                "winner": "backup", "seats": [{"id": "primary", "outcome": "test-failed" if count == 1 else "review-rejected"},
                                              {"id": "backup", "outcome": "passed"}]}, status["jobs"]
            assert demo.check_product(repo, demo.BRANCH) == {"a": "tea", "b": "coffee"}
            if count == 1:
                (home / "review-failure").touch()
                head = demo.git(repo, "rev-parse", demo.BRANCH)
                broken = demo.git(repo, "commit-tree", "main^{tree}", "-p", head, "-m", "regression")
                demo.git(repo, "update-ref", "refs/heads/" + demo.BRANCH, broken, head)
        first, second = [row.split() for row in (home / "pids").read_text().splitlines()]
        assert first[0] == second[0] and first[1] != second[1]
    finally:
        loop.terminate()
        loop.wait(timeout=5)

with tempfile.TemporaryDirectory() as temp:
    home = Path(temp).resolve()
    repo, cli = setup(home)
    (home / "stale").touch()
    result = json.loads(subprocess.check_output(
        [*cli, "cycle", "--config", home / "loop.json", "--once"], timeout=25))
    assert result["delivery"]["swarm"]["winner"] is None, result
    assert result["delivery"]["swarm"]["seats"][1]["outcome"] == "adapter-error"
    assert demo.git(repo, "rev-parse", demo.BRANCH) == demo.git(repo, "rev-parse", "main")
print("swarm: concurrent proposals, verified fallback, resident reuse and stale rejection passed")
