"""Two autonomous structural rewrites in a real Pi process, then a live rollback."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import selectors
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/harness-rsi.py"
WORKER = ROOT / "workers/runtime_pi.py"
api = runpy.run_path(str(SCRIPT))
harness = api["harness"]
pi = Path(os.environ.get("FACTORY_TEST_PI", ROOT / "runtime/pi/node_modules/.bin/pi")).resolve(strict=True)
original = harness.stock(pi)[1]
FILE = "app.ts"
TASK = {"issue": {"area": "clock", "code": "unit", "persona": "backend"},
        "base": "f" * 40, "paths": [FILE], "files": {FILE: "let m = 25; const n = 25;\n"}}


def edits(before):
    return json.dumps({"edits": [{"path": FILE, "before": before, "after": "m = 24"}]})


GOOD, STALE, AMBIGUOUS = edits("m = 25"), edits("m = 26"), edits("25")


def admin(*args, fail=False):
    result = subprocess.run([sys.executable, SCRIPT, "--config", cfg, *args],
                            capture_output=True, timeout=300)
    assert (result.returncode != 0) == fail, (args, result.stderr)
    if fail:
        assert not result.stdout
    else:
        return json.loads(result.stdout)


def dispatch(reply, expected, calls=1, repair=None, retry=False):
    server.reply, server.repair, server.turns = reply, repair, 0
    req = {**TASK, "issue": dict(TASK["issue"])}
    if retry:
        req["issue"]["previous"] = {"code": "review-rejected"}
    result = subprocess.run([WORKER, "--config", cfg], input=json.dumps(req).encode(),
                            capture_output=True, timeout=20)
    assert result.returncode == expected and server.turns == calls, (result, server.turns)
    if expected == 0:
        assert "+let m = 24;" in json.loads(result.stdout)["patch"]
    else:
        assert not result.stdout and not result.stderr


with tempfile.TemporaryDirectory() as temp, ThreadingHTTPServer(("127.0.0.1", 0), api["Replay"]) as server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = Path(temp).resolve()
    cfg, state, grant = base / "pi.json", base / "history", base / "admin.json"
    (base / "models.json").write_text(json.dumps({"providers": {"local": {
        "baseUrl": f"http://127.0.0.1:{server.server_port}/v1", "api": "openai-completions",
        "apiKey": "test", "models": [{"id": "probe", "contextWindow": 8192, "maxTokens": 1024}]}}}))
    cfg.write_text(json.dumps({"node": shutil.which("node"), "pi": str(pi), "model": "local/probe",
        "pi_agent_dir": ".", "routes": {"clock/unit": {"paths": [FILE], "expected": "One day lasts 24 hours"}}}))
    admin("init", "--state", state)
    assert admin("evolve")["status"] == "idle"
    dispatch(STALE, 22)
    assert admin("status")["signals"] == ["stale-context"]
    admin("evolve", "--grant", grant, fail=True)
    admin("grant", "--out", state / "observed/unsafe", "--max-extra-turns", "1", fail=True)
    zero = base / "zero"
    admin("grant", "--out", zero, "--max-extra-turns", "0")
    assert admin("evolve", "--grant", zero)["status"] == "unchanged"
    assert admin("status")["active"] == "stock"
    profile = base / "designer.json"
    profile.write_text(json.dumps({"model": "probe", "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions"}))
    admin("evolve", "--designer-config", profile, fail=True)
    admin("grant", "--out", grant, "--max-extra-turns", "2")
    admin("evolve", "--grant", grant, "--designer-config", profile, fail=True)
    assert server.turns == 1
    dry = admin("evolve")
    assert dry["status"] == "evaluated" and dry["active"] == "stock"
    admin("activate", dry["digest"], "--allow-extra-turn", fail=True)

    # Revoke after replay and before publication, reusing the real scores.
    def revoke(*_):
        grant.rename(base / "revoked")
        return {k: dry[k] for k in ("fixed", "regressions", "before", "after")}

    with patch.dict(api["run"].__globals__, assess=revoke):
        try:
            api["run"](SimpleNamespace(config=cfg, action="evolve", grant=grant, watch=False,
                                       designer_config=None))
        except FileNotFoundError:
            assert not grant.exists()
        else:
            raise AssertionError("revocation during evaluation must prevent adoption")
    assert admin("status")["active"] == "stock"
    (base / "revoked").rename(grant)
    with subprocess.Popen([sys.executable, SCRIPT, "--config", cfg, "evolve", "--grant", grant,
                           "--watch", "--poll-seconds", "1"],
                          stdout=subprocess.PIPE) as watcher, selectors.DefaultSelector() as ready:
        try:
            ready.register(watcher.stdout, selectors.EVENT_READ)
            assert ready.select(240), "resident evolution timeout"
            first = json.loads(watcher.stdout.readline())
        finally:
            watcher.terminate()
            watcher.wait(timeout=5)
    assert first["status"] == "adopted" and first["generation"] == first["fixed"] == 1, first
    assert first["regressions"] == 0 and len(first["before"]) == 21
    assert first["extra_turns"] == 1
    assert first["graph"] == dry["graph"] and first["after"] == dry["after"]
    # A third turn allows a genuinely different critic → replan program.
    arch = api["arch"]
    deep = arch.candidates(first["graph"], ["stale-context"])[0]
    assert arch.extra_turns(deep) == 2 and any(n["op"] == "critic" for n in deep["nodes"].values())
    suite = api["read"](api["evo"].SUITES[1])
    suite["cases"] = [c for c in suite["cases"] if "third" in c]
    staged = harness.stage(pi, base, deep)
    assert api["replay"](staged, Path(shutil.which("node")), suite, max_turns=3) == [True]
    print("First graph", first["graph"], flush=True)
    dispatch(GOOD, 0)
    dispatch(STALE, 0, calls=2, repair=GOOD)
    dispatch(AMBIGUOUS, 22, retry=True)
    second = admin("evolve", "--grant", grant)
    assert second["status"] == "adopted" and second["generation"] == 2
    assert second["previous"] == first["active"] and second["regressions"] == 0 and second["fixed"] >= 1
    assert second["extra_turns"] == 2 and second["graph"] != first["graph"]
    print("Second graph", second["graph"], flush=True)
    assert any(n["op"] == "plan" for n in second["graph"]["nodes"].values())
    status = admin("status")
    assert status["effective"] == second["active"] and status["graph"] == second["graph"]
    dispatch(STALE, 0, calls=2, repair=GOOD)
    dispatch(AMBIGUOUS, 0, calls=2, repair=GOOD)
    dispatch("plan", 0, calls=2, repair=GOOD, retry=True)
    dispatch("bad", 22)
    dispatch(GOOD, 0)
    assert admin("status")["failures"] == 0
    for _ in range(3):
        dispatch("bad", 22)
    assert admin("status")["tripped"]
    dispatch(STALE, 22)  # stock fallback even before the next supervisor poll
    reverted = admin("evolve", "--grant", grant)
    assert reverted["status"] == "reverted" and reverted["active"] == first["active"]
    # Quarantine survives superficial node renames.
    renamed = json.loads(json.dumps(second["graph"]).replace('"initial"', '"renamed"'))
    assert api["evo"].blocked(state, renamed, api["read"](Path(second["receipt"]))["model_contract"]).exists()
    dispatch(STALE, 0, calls=2, repair=GOOD)
    grant.rename(base / "revoked")
    assert admin("status")["effective"] == "stock"
    dispatch(STALE, 22)
    admin("evolve", "--grant", grant, fail=True)
    (base / "revoked").rename(grant)
    receipt = Path(first["receipt"])
    row = json.loads(receipt.read_text())
    assert "app.ts" not in receipt.read_text()
    row["source"] += "throw Error('untrusted');"
    receipt.chmod(0o600)
    receipt.write_text(json.dumps(row))
    dispatch(STALE, 22)
    assert admin("evolve", "--grant", grant)["active"] == "stock"
    with patch.object(harness, "stock", side_effect=ValueError("changed Pi")):
        try:
            harness.active_cli({"active": "stock"}, pi, base, "unused")
        except ValueError as error:
            assert str(error) == "changed Pi"
        else:
            raise AssertionError("bypassed the stock pin after rollback")
    assert harness.stock(pi)[1] == original
    server.shutdown()
    print(json.dumps({"graph_generations": 2, "cases": len(second["before"]),
                      "before": sum(first["before"]), "first": sum(first["after"]), "second": sum(second["after"]),
                      "regressions": 0, "recovered": True, "model": "fixture"}))
