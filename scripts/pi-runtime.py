#!/usr/bin/env python3
"""Install a pinned Pi runtime or prepare a separately verified update candidate."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ROOT / "runtime/pi"
PKG = "@earendil-works/pi-coding-agent"
SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def version_tuple(s):
    if not isinstance(s, str) or len(s) > 24 or not SEMVER.fullmatch(s):
        raise ValueError("expected a stable MAJOR.MINOR.PATCH version")
    return tuple(map(int, s.split(".")))


def command(args, *, timeout=300):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=True, text=True, timeout=timeout)
    return result.stdout.strip()


def save_json_exclusive(path, obj):
    payload = json.dumps(obj, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
        # Atomic publication without overwriting an existing config.
        os.link(f.name, path)


def ensure_pin(directory, version):
    manifest = json.loads((directory / "package.json").read_text())
    lock = json.loads((directory / "package-lock.json").read_text())
    if (manifest.get("dependencies") != {PKG: version}
            or lock["packages"][""]["dependencies"] != {PKG: version}
            or lock["packages"][f"node_modules/{PKG}"]["version"] != version):
        raise ValueError("manifest and lockfile differ from the requested Pi version")


def launch_config(args, directory):
    return {
        "harness": str(args.harness),
        "node": str(args.node),
        "pi": str(directory / "node_modules/.bin/pi"),
        "pi_agent_dir": str(args.agent_dir),
        "model": args.model,
    }


def run(args):
    args.harness = args.harness.resolve(strict=True)
    args.agent_dir = args.agent_dir.resolve(strict=True)
    if args.harness.name != "swarm-run.mjs" or not args.harness.is_file() or not args.agent_dir.is_dir():
        raise ValueError("provide a trusted swarm-run.mjs and a dedicated Pi settings directory")
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise ValueError("Node.js and npm are required")
    args.node = Path(node).resolve(strict=True)
    v = command([node, "--version"], timeout=10).removeprefix("v")
    if version_tuple(v) < (22, 19, 0):
        raise ValueError("Node.js 22.19.0 or newer is required")

    current = json.loads((LOCKS / "package.json").read_text())["dependencies"][PKG]
    version = current
    if args.mode == "prepare-update":
        version = args.version or json.loads(command([npm, "view", PKG, "version", "--json"], timeout=30))
        if version_tuple(version) <= version_tuple(current):
            if not args.version:
                return {"status": "up-to-date", "version": current, "registry_version": version}
            raise ValueError("update must be newer than the checked-in pin")
    version_tuple(version)
    args.storage.mkdir(parents=True, exist_ok=True, mode=0o700)
    storage = args.storage.resolve(strict=True)
    npm_args = ["--ignore-scripts", "--no-audit", "--no-fund"]
    with tempfile.TemporaryDirectory(prefix=".pi-stage-", dir=storage) as stage:
        stage = Path(stage)
        if args.mode == "prepare-update":
            manifest = json.loads((LOCKS / "package.json").read_text())
            manifest["dependencies"][PKG] = version
            (stage / "package.json").write_text(json.dumps(manifest, indent=2) + "\n")
            shutil.copyfile(LOCKS / "package-lock.json", stage / "package-lock.json")
            command([npm, "--prefix", stage, "install", "--package-lock-only", *npm_args])
        else:
            for f in ("package.json", "package-lock.json"):
                shutil.copyfile(LOCKS / f, stage / f)
        ensure_pin(stage, version)
        digest = hashlib.sha256((stage / "package-lock.json").read_bytes()).hexdigest()
        destination = storage / f"pi-{version}-{digest[:12]}"
        # Installation and validation happen in a separate directory. The
        # active model config is never edited in place by this tool.
        command([npm, "--prefix", stage, "ci", "--omit=dev", *npm_args])
        ensure_pin(stage, version)
        executable = stage / "node_modules/.bin/pi"
        if command([args.node, executable, "--version"], timeout=20) != version:
            raise ValueError("installed Pi version did not match its pin")
        if args.mode == "prepare-update":
            candidate_config = stage / "check.json"
            save_json_exclusive(candidate_config, launch_config(args, stage))
            factory = args.factory.resolve(strict=True)
            result = json.loads(command([
                factory, "model-check", "--worker", ROOT / "workers/basket_swarm_model.py",
                "--model-config", candidate_config,
            ], timeout=180))
            if result.get("state") != "model-connected":
                raise ValueError("the model-backed candidate did not pass")
            candidate_config.unlink()
            receipt = {"status": "candidate-tested", "version": version, "previous_pin": current,
                       "lock_sha256": digest, "probe": "model-connected", "activated": False}
            save_json_exclusive(stage / "review.json", receipt)
        if destination.exists():
            # Don't replace or claim an old install was reverified by a test
            # executed against a fresh directory.
            raise FileExistsError(f"that immutable install already exists: {destination}")
        stage.rename(destination)
    if args.mode == "install":
        out = args.out.absolute()
        try:
            out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            save_json_exclusive(out, launch_config(args, destination))
        except Exception:
            with contextlib.suppress(OSError):
                shutil.rmtree(destination)
            raise
        return {"status": "installed", "version": version, "model_config": str(out)}
    return {**receipt, "candidate": str(destination)}


def main():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--storage", type=Path, required=True)
    common.add_argument("--harness", type=Path, required=True)
    common.add_argument("--agent-dir", type=Path, required=True)
    common.add_argument("--model", required=True)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    install = commands.add_parser("install", parents=[common])
    install.add_argument("--out", type=Path, required=True)
    update = commands.add_parser("prepare-update", parents=[common])
    update.add_argument("--version", help="stable candidate version (default: registry latest)")
    update.add_argument("--factory", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,160}", args.model):
        parser.error("invalid Pi model ID")
    if args.mode == "install" and (args.out.exists() or args.out.is_symlink()):
        parser.error("model config already exists; it will not be overwritten")
    try:
        print(json.dumps(run(args), ensure_ascii=False))
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"runtime step failed (exit {exc.returncode}); no activation\n")
    except subprocess.TimeoutExpired:
        parser.exit(1, "runtime step timed out; no activation\n")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"runtime not activated: {exc}\n")


if __name__ == "__main__":
    main()
