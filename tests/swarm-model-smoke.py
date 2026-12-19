"""Offline contract: exercise the Factory CLI against a fixture runner, not a model."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
factory = Path(sys.argv[1]).resolve()
worker = root / "workers/basket_swarm_model.py"
solver = root / "workers/basket_solver.py"

runner = r"""
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, realpathSync } from 'node:fs';
import { basename } from 'node:path';
import { spawn } from 'node:child_process';
assert.deepEqual(process.argv.slice(2).filter((_, i) => i !== 1), ['--spec', '--json']);
const s = JSON.parse(readFileSync(process.argv[3], 'utf8'));
assert.equal(s.permissions, 'readonly');
assert.equal(s.merge, false);
assert.deepEqual(s.verify, []);
assert.equal(s.fix_rounds, 0);
assert.equal(basename(realpathSync(s.dir)), 'sample');
assert.deepEqual(readdirSync(s.dir), []);
assert.equal(s.lanes.length, 1);
assert.equal(s.lanes[0].name, 'basket-proposal');
assert.notEqual(process.env.HOME, process.env.PI_CODING_AGENT_DIR);
assert.equal(process.env.FACTORY_MODEL_CONFIG, undefined);
const pi = spawn('pi', ['--version']);
const timer = setTimeout(() => pi.kill('SIGKILL'), 2500);
const code = await new Promise(resolve => pi.on('close', resolve));
clearTimeout(timer);
assert.equal(code, 0, 'Pi must see EOF even when Harness leaves the stdin pipe open');
const seat = s.team.workers[0];
if (seat.model === 'exit') process.exit(4);
const lane = {
  lane: 'basket-proposal', seat, branch: null, status: 'success', error: null, files: [],
  report: 'STATUS: success\nSUMMARY: Selected the rule "subtract-removed" for the synthetic basket counter.\nFILES: none\nTESTS: none\nOPEN: none',
  usage: {output_tokens: seat.model === 'no-usage' ? 0 : 8},
};
if (seat.model === 'lane-error') lane.error = 'provider failure';
if (seat.model === 'ambiguous') lane.report = 'STATUS: success\nSUMMARY: subtract-two or subtract-removed';
if (seat.model === 'wrong-rule') lane.report = 'STATUS: success\nSUMMARY: show-original';
console.log(JSON.stringify({status: 'success', git: false, lane_results: [lane]}));
"""


def cli(*args, fail=None):
    run = subprocess.run([factory, *args], text=True, capture_output=True, timeout=50)
    if fail:
        assert run.returncode and fail in run.stderr, run
        return
    assert run.returncode == 0, run
    return json.loads(run.stdout) if run.stdout else None


with tempfile.TemporaryDirectory() as temp:
    base = Path(temp)
    model = base / "swarm.json"
    (base / "swarm-run.mjs").write_text(runner)
    (base / "pi-config").mkdir()
    fake_pi = base / "pi-fixture"
    fake_pi.write_text("#!/usr/bin/python3\nimport sys\nassert sys.stdin.read() == ''\n")
    fake_pi.chmod(0o700)
    node = shutil.which("node")
    assert node

    def config(id):
        model.write_text(json.dumps({
            "model": id, "harness": "swarm-run.mjs", "node": node,
            "pi": str(fake_pi), "pi_agent_dir": "pi-config",
        }))

    probe = ("model-check", "--worker", worker, "--model-config", model)
    for bad_id in ("no-usage", "lane-error", "wrong-rule", "ambiguous", "exit"):
        config(bad_id)
        cli(*probe, fail="model request failed" if bad_id == "exit" else "invalid proposal")
    config("fixture")
    assert cli(*probe)["state"] == "model-connected"
    db = base / "factory.sqlite"
    stage = base / "stage"
    cli("--db", db, "pilot-report")
    config("exit")
    serve = ("--db", db, "pilot-serve", "--reproducer", solver, "--proposer", worker,
             "--model-config", model, "--staging-dir", stage, "--window-seconds", "1", "--once")
    cli(*serve, fail="model request failed")
    assert not list(stage.iterdir())
    config("fixture")
    cli(*serve)
    for _ in range(20):
        cli(*serve)
        files = list(stage.glob("*.json"))
        if files:
            break
        time.sleep(0.1)
    (artifact,) = files
    assert json.loads(artifact.read_text())["rule"].strip() == "subtract-removed"
    print("external Harness contract: failure handling, model evidence and independent staging passed")
