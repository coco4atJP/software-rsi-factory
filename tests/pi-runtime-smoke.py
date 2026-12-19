"""Offline install/update gate, with a fake package manager and model receipt."""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runtime", root / "scripts/pi-runtime.py")
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)

with tempfile.TemporaryDirectory() as d:
    # macOS temp directories can be reached through /var or /private/var.
    base = Path(d).resolve()
    harness = base / "swarm-run.mjs"
    node = base / "node"
    factory = base / "factory"
    for p in (harness, node, factory):
        p.touch()
    output = base / "private" / "model.json"
    data = dict(harness=harness, agent_dir=base, model="fixture/local", storage=base / "store")
    allow_model = False

    def fake_call(command, *, timeout=300):
        if command[0] == str(node) and command[1] == "--version":
            return "v24.0.0"
        if command[0] == "npm" and command[1] == "view":
            return '"1.10.0"'
        if command[0] == "npm":
            stage = command[2]
            assert "--ignore-scripts" in command
            if "--package-lock-only" in command:
                lock = stage / "package-lock.json"
                value = json.loads(lock.read_text())
                version = json.loads((stage / "package.json").read_text())["dependencies"][runtime.PKG]
                value["packages"][""]["dependencies"][runtime.PKG] = version
                value["packages"][f"node_modules/{runtime.PKG}"]["version"] = version
                lock.write_text(json.dumps(value))
            else:
                (stage / "node_modules/.bin").mkdir(parents=True)
                (stage / "node_modules/.bin/pi").touch()
            return ""
        if command[0] == node:
            return json.loads((command[1].parents[2] / "package.json").read_text())["dependencies"][runtime.PKG]
        assert command[0] == factory and command[1] == "model-check"
        if not allow_model:
            raise subprocess.CalledProcessError(2, command)
        return '{"state":"model-connected"}'

    with patch.object(runtime.shutil, "which", side_effect=lambda name: str(node) if name == "node" else "npm"), patch.object(runtime, "command", side_effect=fake_call):
        installed = runtime.run(argparse.Namespace(**data, mode="install", out=output))
        assert installed["status"] == "installed" and output.stat().st_mode & 0o777 == 0o600
        config = output.read_bytes()
        assert runtime.run(argparse.Namespace(**data, mode="prepare-update", version=None, factory=factory))["status"] == "up-to-date"
        install_dirs = set(data["storage"].iterdir())
        update = argparse.Namespace(**data, mode="prepare-update", version="1.10.1", factory=factory)
        try:
            runtime.run(update)
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("a failed model probe must reject the update")
        assert set(data["storage"].iterdir()) == install_dirs and output.read_bytes() == config
        allow_model = True
        candidate = runtime.run(update)
        assert candidate["status"] == "candidate-tested" and candidate["activated"] is False
        assert len(set(data["storage"].iterdir()) - install_dirs) == 1 and output.read_bytes() == config
        assert not (Path(candidate["candidate"]) / "check.json").exists()
        assert json.loads((Path(candidate["candidate"]) / "review.json").read_text())["version"] == "1.10.1"

print("pinned Pi, failed candidate, verified candidate, unchanged active config")
