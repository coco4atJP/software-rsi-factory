"""Exercise a long-running controller, real lease expiry and watchdog restart."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

factory = Path(sys.argv[1]).resolve() if sys.argv[1:] else ROOT / "target/debug/factory"
monitor = factory.with_name("factory-monitor")


def wait_until(test):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        assert controller.poll() is None
        if test():
            return
        time.sleep(0.1)
    raise AssertionError("cycle did not reach expected state")


def stop(process):
    if process is not None:
        process.terminate()
        process.wait(timeout=5)


with tempfile.TemporaryDirectory(prefix="supervised-") as temp:
    base = Path(temp).resolve()
    repo = demo.setup(base)
    db = base / "factory.sqlite3"
    loop = base / "loop.json"
    config = json.loads(loop.read_text())
    config["watch"] = {"permit": "permit.json", "heartbeat": "heartbeat.json"}
    demo.write_json(loop, config)
    cli = [factory, "--db", db]
    args = [monitor, "watch", "--control", base / "control", "--permit", base / "permit.json",
            "--heartbeat", base / "heartbeat.json", "--poll", "1", "--max-age", "20"]

    def summary():
        return json.loads(subprocess.check_output([*cli, "cycle-status"], timeout=5))["summary"]

    def head():
        return demo.git(repo, "rev-parse", demo.BRANCH)

    initial = head()
    watcher = None
    controller = subprocess.Popen([*cli, "cycle", "--config", loop, "--poll-seconds", "1",
                                   "--require-watch"], stdout=subprocess.DEVNULL)
    try:
        wait_until(lambda: (base / "heartbeat.json").exists() and json.loads((base / "heartbeat.json").read_text())["progress"] >= 10 and summary()["state"] == "paused")
        assert head() == initial
        watcher = subprocess.Popen(args, stdout=subprocess.DEVNULL)
        wait_until(lambda: summary()["merges"] == 1 and summary()["state"] == "idle")
        assert watcher.poll() is None
        stop(watcher)
        watcher = None
        wait_until(lambda: summary()["state"] == "paused")
        fixed = head()
        regressed = demo.git(repo, "commit-tree", "main^{tree}", "-p", fixed, "-m", "Regression")
        demo.git(repo, "update-ref", "refs/heads/" + demo.BRANCH, regressed, fixed)
        last = summary()["at"]
        wait_until(lambda: summary()["at"] > last)
        assert head() == regressed and summary()["attempts"] == 2
        watcher = subprocess.Popen(args, stdout=subprocess.DEVNULL)
        wait_until(lambda: summary()["merges"] == 2 and summary()["state"] == "idle")
        assert summary()["attempts"] == 3
        assert demo.check_product(repo, demo.BRANCH) == {"a": "tea", "b": "coffee"}
    finally:
        stop(controller)
        stop(watcher)
print("cycle/watch: startup, lease expiry, unattended recovery, recurrence passed")
