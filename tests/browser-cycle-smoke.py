"""Exercise real Chromium, Git and the cycle. Only the coding endpoint is simulated."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
SETUP = [sys.executable, ROOT / "scripts/setup-factory.py"]
CHROME = ["--chrome", os.environ["FACTORY_TEST_CHROME"]] if "FACTORY_TEST_CHROME" in os.environ else []
BRANCH = "factory/integration"
EDITS = {
    "draft-lost": dict(path="notes.js", before="'drfat'", after="'draft'"),
    "small-target": dict(path="style.css", before="width: 20px; height: 20px;", after="width: 44px; height: 44px;"),
}
CALLS = []


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/chat/completions" and request["model"] == "fixture"
        assert "uncommitted-marker" not in str(request)
        task = json.loads(request["messages"][-1]["content"])
        code = task["code"]
        observation = task["browser"]
        assert observation["actions"] == ["fill", "click", "reload"] and "trace" not in observation
        if code == "small-target":
            assert observation["observed"] == 20 and observation["limit"] == 44
        review = "patch" in task
        CALLS.append((code, review))
        answer = {"approved": True} if review else {"edits": [EDITS[code]]}
        body = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def run(*args, cwd=None, data=None, status=0):
    result = subprocess.run(args, cwd=cwd or tmp, capture_output=True, text=True, timeout=90,
                            input=json.dumps(data) if data is not None else "")
    assert result.returncode == status, result
    return result.stdout.strip()


def init(out, *args, status=0):
    run(*SETUP, "init", "--out", out, "--model", "fixture", "--url", chat, *CHROME, *args, status=status)


def git(repo, *args):
    return run("git", "-C", repo, "-c", "user.name=Browser", "-c", "user.email=test@example.invalid",
               "-c", "core.hooksPath=/dev/null", *args)


def exercise(example, code):
    out = tmp / example
    CALLS.clear()
    init(out, "--example", example)
    run(*SETUP, "doctor", out)
    repo = out / "notes"
    launcher = out / "run"
    traces = out / "browser-traces"
    edit = EDITS[code]
    head = git(repo, "rev-parse", "HEAD")
    assert git(repo, "rev-parse", BRANCH) == head
    # Break the live copy on purpose. Both discovery and delivery must read Git.
    path = repo / edit["path"]
    path.write_text("uncommitted-marker")
    preview = json.loads(run(launcher, "browse"))
    assert preview["finding"] and not CALLS and not list(traces.iterdir())
    info = preview["browser"]
    assert info["steps"] == 3 and info["actions"] == ["fill", "click", "reload"]
    assert len(info["trace"]) == 64 and info["states"] >= 1
    if example == "usability":
        assert info["reason"] == code and info["improvement"] and info["observed"] == 20 and info["limit"] == 44
    else:
        assert info["reason"] == "invariant" and "improvement" not in info
    result = json.loads(run(launcher, "once"))
    assert result.get("delivery", {}).get("state") == "merged", result
    assert CALLS == [(code, False), (code, True)]
    assert path.read_text() == "uncommitted-marker" and git(repo, "rev-parse", "HEAD") == head
    assert edit["before"] in git(repo, "show", "main:" + edit["path"])
    assert edit["after"] in git(repo, "show", BRANCH + ":" + edit["path"])
    fixed = git(repo, "rev-parse", BRANCH)
    evidence = traces / (info["trace"] + ".json")
    assert evidence.is_file() and not evidence.stat().st_mode & 0o077
    assert "Factory QA" not in evidence.read_text() and "#save" not in evidence.read_text()
    snapshot = {f: f.read_bytes() for f in traces.iterdir()}
    assert not json.loads(run(launcher, "browse"))["finding"]
    assert snapshot == {f: f.read_bytes() for f in traces.iterdir()}
    run(launcher, "once")
    assert json.loads(run(launcher, "status"))["summary"]["merges"] == 1 and len(CALLS) == 2
    with sqlite3.connect(out / "factory.sqlite3") as db:
        initial, checked = db.execute("SELECT state,detail FROM cycle_browser_runs ORDER BY id")
    assert initial[0] == ("improvement" if example == "usability" else "finding")
    assert json.loads(initial[1]) == info
    assert checked[0] == "verified" and json.loads(checked[1])["trace"] == info["trace"]
    probe = dict(probe="browser", area="editor", code=code)
    verified = json.loads(run(out / "browser-probe", data=probe))
    assert verified.get("replayed") and not verified["finding"]
    assert verified["browser"]["trace"] == info["trace"]
    if example == "usability":
        assert verified["browser"]["observed"] == 44
        # Without the original control a candidate cannot establish improvement.
        candidate = tmp / "candidate"
        shutil.copytree(repo, candidate, ignore=shutil.ignore_patterns(".git"))
        (candidate / "style.css").write_text("#save {display:none}")
        issue = dict(area="editor", code=code, browser=info)
        job = dict(base=fixed, issue=issue, phase="candidate")
        run(out / "browser-check", cwd=candidate, data=job, status=1)
        # A fresh branch tip already repaired by another job passes a stale baseline.
        (candidate / "style.css").write_text(git(repo, "show", BRANCH + ":style.css"))
        run(out / "browser-check", cwd=candidate, data={**job, "phase": "baseline"})
        # Digest mismatch is infrastructure failure. It must never count as a bug.
        evidence.write_text("{}")
        run(out / "browser-check", cwd=candidate, data=job, status=21)
        run(out / "browser-probe", data=probe, status=21)
        evidence.write_bytes(snapshot[evidence])
    else:
        # Re-introduce the exact same failure in a later commit.
        regressed = git(repo, "commit-tree", "main^{tree}", "-p", fixed, "-m", "Regression")
        git(repo, "update-ref", "refs/heads/" + BRANCH, regressed, fixed)
        result = json.loads(run(launcher, "once"))
        assert result.get("delivery", {}).get("state") == "merged", result
        assert len(CALLS) == 4 and json.loads(run(launcher, "status"))["summary"]["merges"] == 2
    return repo


with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
    tmp = Path(folder).resolve()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    chat = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    exercise("browser", "draft-lost")
    repo = exercise("usability", "small-target")
    rules = tmp / "goal.json"
    rules.write_text(json.dumps(dict(invariant=dict(after="#save", selector="#draft", value="Factory QA"),
                                     reload=True, usability=dict(minTarget=44))))
    args = ["--repo", repo, "--expected", "Keep drafts", "--path", "style.css", "--browser-config", rules]
    init(tmp / "bad-entry", *args, "--browser-entry", "../index.html", status=1)
    init(tmp / "bad-ws", *args, "--browser-entry", "index.html", "--dexter", "ws://example.org:1234/ws", status=1)
    init(tmp / "dexter", *args, "--browser-entry", "index.html", "--dexter", "ws://127.0.0.1:8765/ws")
    options = json.loads((tmp / "dexter/browser.json").read_text())["options"]
    assert options["dexter"] == "ws://127.0.0.1:8765/ws"
    init(tmp / "existing", *args, "--browser-entry", "index.html")
    assert not json.loads(run(tmp / "existing/run", "browse"))["finding"]
    server.shutdown()

print("browser cycle: real Chromium discovery, independent replay, UX measurement and regression passed")
