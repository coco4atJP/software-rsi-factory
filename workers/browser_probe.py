#!/usr/bin/env python3
"""Playwright discovery, exact replay and independent checkout verification."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_http import decode, read_bounded

EXPLORER = Path(__file__).resolve().parents[1] / "tester/explorer.mjs"
SHA = re.compile(r"[0-9a-f]{64}")
MAX_FILES = 8192
MAX_BYTES = 64 << 20


def require(value):
    if not value:
        raise ValueError("invalid browser evidence")


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(obj):
    return hashlib.sha256(encode(obj)).hexdigest()


def load(path):
    require(path.is_file() and not path.is_symlink())
    with path.open("rb") as f:
        return decode(read_bounded(f, 65536))


def publish(path, obj):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(encode(obj))
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def git(repo, *args, stdin=None):
    # Neither the working copy nor any remote is a source of page content.
    env = dict(PATH="/usr/local/bin:/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
                                    *args], cwd=repo, input=stdin, env=env, timeout=6, stderr=subprocess.DEVNULL)


def tip(repo):
    rev = git(repo, "rev-parse", "--verify", "refs/heads/factory/integration^{commit}").decode().strip()
    require(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", rev))
    return rev


def export(repo, revision, root):
    # Use actual blobs, not a working tree, archive attributes or symlink targets.
    records = git(repo, "ls-tree", "-rlz", "--full-tree", revision).split(b"\0")
    require(0 < len(records) - 1 <= MAX_FILES)
    entries, size = [], 0
    for item in records[:-1]:
        fields, name = item.split(b"\t", 1)
        mode, kind, oid, length = fields.split()
        require(mode in (b"100644", b"100755") and kind == b"blob")
        name = name.decode()
        require("\\" not in name and all(part not in ("", ".", "..", ".git") for part in name.split("/")))
        size += int(length)
        require(size <= MAX_BYTES)
        entries.append((name, oid, int(length)))
    raw = git(repo, "cat-file", "--batch", stdin=b"".join(oid + b"\n" for _, oid, _ in entries))
    cursor = 0
    for name, oid, length in entries:
        end = raw.index(b"\n", cursor)
        require(raw[cursor:end].split() == [oid, b"blob", str(length).encode()])
        cursor = end + 1
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(raw[cursor:cursor + length])
        cursor += length + 1
    require(cursor == len(raw))


def explore(config, root, replay=None, candidate=False):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        options = work / "options.json"
        options.write_bytes(encode(config["options"]))
        cmd = [config["node"], EXPLORER, "--config", options, "--root", root]
        if replay is not None:
            record = work / "trace.json"
            record.write_bytes(encode(replay))
            cmd += ["--replay", record]
        # No product directory in the module search path or the user's browser
        # profile. The explorer uses its own temporary, offline browser context.
        env = dict(PATH="/usr/local/bin:/usr/bin:/bin", HOME=str(work), TMPDIR=str(work))
        with subprocess.Popen(cmd, cwd=work, env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                raw, _ = process.communicate(timeout=95 if "dexter" in config["options"] else 25)
            finally:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=3)
        require(len(raw) <= 32768)
        result = decode(raw)
        if candidate and process.returncode == 2 and result.get("reason") in (
                "missing-target", "scope-changed", "no-controls", "no-coverage", "unsafe-page",
                "blocked-request", "instability"):
            raise Rejected()
        require(process.returncode == 0 and result["state"] in ("finding", "passed", "improvement"))
        require(0 < len(result["actions"]) <= 64 and 0 < result["coverage"]["states"] <= 128)
        return result


class Rejected(Exception):
    pass


def summary(result, trace):
    actions = [item["kind"] for item in result["actions"]]
    require(all(item in ("click", "fill", "check", "select", "reload", "press", "type") for item in actions))
    require(re.fullmatch("[a-z0-9-]{1,64}", result["reason"]))
    info = dict(reason=result["reason"], trace=trace, actions=actions,
                steps=len(actions), states=result["coverage"]["states"])
    if result.get("improvement"):
        require(all(type(result[k]) is int and 0 <= result[k] <= 1000000 for k in ("observed", "limit")))
        info.update(improvement=True, observed=result["observed"], limit=result["limit"])
    return info


def evidence(folder, config, trace):
    require(SHA.fullmatch(trace))
    record = load(folder / (trace + ".json"))
    require(digest(record) == trace and record["contract"] == digest(config))
    return record


def verify_resolution(original, replay):
    require(replay["state"] == "passed" and replay["policy"] == original["policy"])
    if original.get("improvement"):
        require(replay.get("improvement") and replay["reason"] == original["reason"]
                and replay["limit"] == original["limit"])
        if original["reason"] == "extra-steps":
            # Shortening the path is the objective. The explorer still verifies
            # the same trigger and end condition, including a configured reload.
            require(replay["observed"] <= replay["limit"] < original["observed"]
                    and len(replay["actions"]) < len(original["actions"]))
            return
        require(original["observed"] < replay["limit"] <= replay["observed"])
    require(replay["actions"] == original["actions"])


def probe(config, folder, inspect):
    repo = Path(config["repo"])
    base = tip(repo)
    pending = folder / "pending.json"
    with tempfile.TemporaryDirectory() as checkout:
        root = Path(checkout)
        export(repo, base, root)
        previous = None
        if not inspect and pending.is_file():
            trace = load(pending)["trace"]
            previous = evidence(folder, config, trace)
            replay = explore(config, root, previous["result"])
            if replay["state"] != "passed" and previous["base"] == base:
                require(replay["proof"] == previous["result"]["proof"])
                require(tip(repo) == base)
                return dict(finding=True, browser=summary(previous["result"], trace))
        result = explore(config, root)
        require(tip(repo) == base)
        if previous and replay["state"] == "passed" and result["state"] == "passed":
            verify_resolution(previous["result"], replay)
            return dict(finding=False, browser=summary(replay, trace), replayed=True)
        if previous and replay["state"] != "passed":
            result = replay
        finding = result["state"] != "passed"
        record = dict(base=base, contract=digest(config), result=result)
        trace = digest(record)
        answer = dict(finding=finding, browser=summary(result, trace))
        if finding and not inspect:
            publish(folder / (trace + ".json"), record)
            publish(pending, {"trace": trace})
        return answer


def check(config, folder, request):
    base = request["base"]
    require(request["phase"] in ("baseline", "candidate") and tip(config["repo"]) == base)
    candidate = request["phase"] == "candidate"
    original = request["issue"].get("browser")
    root = Path.cwd()
    if original:
        trace = original["trace"]
        record = evidence(folder, config, trace)
        require(original == summary(record["result"], trace))
        # The check always sees the controller's exact exported index. Even if
        # the integration tip changed, only a reproduced failure permits work.
        replay = explore(config, root, record["result"], candidate)
        if replay["state"] != "passed":
            if not candidate:
                require(replay["reason"] == original["reason"])
                if base == record["base"]:
                    require(replay["proof"] == record["result"]["proof"])
            raise Rejected()
        verify_resolution(record["result"], replay)
    if explore(config, root, candidate=candidate)["state"] != "passed":
        raise Rejected()
    require(tip(config["repo"]) == base)


def run():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", required=True, choices=("probe", "check", "inspect"))
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    folder = args.config.parent / "browser-traces"
    require(folder.is_dir() and not folder.is_symlink() and not folder.stat().st_mode & 0o077)
    config = load(args.config)
    if args.role != "inspect":
        request = decode(read_bounded(sys.stdin.buffer, 1 << 20))
        route = request if args.role == "probe" else request["issue"]
        require(route["area"] == config["area"] and route["code"] == config["code"])
        if args.role == "check":
            check(config, folder, request)
            return
        require(request["probe"] == "browser" and request.get("case") is None and not request.get("steps"))
    print(json.dumps(probe(config, folder, args.role == "inspect")))


if __name__ == "__main__":
    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    try:
        run()
    except Rejected:
        print('{"code":"browser-reproduction"}')
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
        # Infrastructure failure must not count as a verified product finding.
        print("Browser unavailable. Check browser.json, trace files, Chromium and Playwright.", file=sys.stderr)
        sys.exit(21)
