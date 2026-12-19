#!/usr/bin/python3
"""Run one original Swarm Harness model seat for the typed basket pilot."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile

from basket_chat_model import decode, payload, read_bounded
from basket_solver import RULES, witness


def settings():
    config = Path(os.environ["FACTORY_MODEL_CONFIG"])
    with config.open("rb") as f:
        obj = decode(read_bounded(f, 8192))
    if set(obj) != {"harness", "node", "pi", "pi_agent_dir", "model"}:
        raise ValueError("invalid Harness config")

    def local(key, directory=False):
        path = (config.parent / obj[key]).resolve(strict=True)
        if not (path.is_dir() if directory else path.is_file()):
            raise ValueError("missing operator-owned path")
        return path

    harness, node, pi = (local(key) for key in ("harness", "node", "pi"))
    if harness.name != "swarm-run.mjs" or not all(os.access(p, os.X_OK) for p in (node, pi)):
        raise ValueError("expected upstream runner and executable Node/Pi")
    model = obj["model"]
    if not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,160}", model):
        raise ValueError("invalid Pi model ID")
    return harness, node, pi, local("pi_agent_dir", directory=True), model


def checked_answer(raw, model, choices):
    result = decode(raw)
    if (result.get("status") != "success" or result.get("git") is not False
            or result.get("merged") or result.get("verification") is not None):
        raise ValueError("unexpected run state")
    (lane,) = result["lane_results"]
    if (lane["lane"] != "basket-proposal" or lane["status"] != "success"
            or lane["error"] is not None or lane["files"] or lane["branch"] is not None
            or lane["seat"] != {"harness": "pi", "model": model}):
        raise ValueError("unexpected seat result")
    count = lane["usage"]["output_tokens"]
    if type(count) is not int or count <= 0:
        raise ValueError("missing model generation evidence")
    # A seat may wrap the rule in a sentence. Accept only one unambiguous
    # known identifier from the single summary; never execute the prose.
    (summary,) = re.findall(r"^SUMMARY:[ \t]*([^\r\n]+)", lane["report"], re.MULTILINE)
    names = "|".join(map(re.escape, (*RULES, "show-original")))
    (rule,) = re.findall(rf"(?<![a-z0-9-])(?:{names})(?![a-z0-9-])", summary)
    if rule not in choices:
        raise ValueError("invalid rule")
    return {"source": "model", "rule": rule}


def run(cfg, data):
    harness, node, pi, agent_dir, model = cfg
    _, choices = payload(data, model)
    visible_cases = [witness(data["reproduction"]), *map(witness, data["failed"])]
    # Remove candidates already contradicted by visible observations. This
    # deliberately does not use the independent verifier's unseen cases.
    choices = [rule for rule in choices
               if all(RULES[rule](total, removed) == expected
                      for total, removed, expected in visible_cases)]
    if not choices:
        raise ValueError("no candidates fit the observed cases")
    seat = {"harness": "pi", "model": model}
    with tempfile.TemporaryDirectory(prefix="factory-swarm-") as path:
        base = Path(path)
        home = base / "home"
        workspace = base / "sample"
        bins = base / "bin"
        for directory in (home, workspace, bins):
            directory.mkdir(mode=0o700)
        (bins / "node").symlink_to(node)
        shim = bins / "pi"
        # Keep the upstream Pi adapter, but narrow its read-only tool list to
        # no tools. The upstream runner leaves child stdin open; Pi's
        # non-interactive reader needs EOF before it will send its prompt.
        shim.write_text(
            "#!/usr/bin/python3\nimport os, sys\n"
            f"bin_path = {str(pi)!r}\n"
            "args = sys.argv[1:]\n"
            "if '--tools' in args:\n"
            "    pos = args.index('--tools')\n"
            "    del args[pos:pos+2]\n"
            "if args != ['--version']:\n"
            "    args += ['--no-tools', '--no-extensions', '--no-mcp', "
            "'--no-skills', '--no-prompt-templates', '--no-context-files', '--system-prompt', 'Answer the synthetic task exactly in the requested format. Do not use tools.']\n"
            "fd = os.open(os.devnull, os.O_RDONLY)\n"
            "os.dup2(fd, 0)\n"
            "os.close(fd)\n"
            "os.execv(bin_path, [bin_path, *args])\n",
            encoding="utf-8",
        )
        shim.chmod(0o700)
        # Only allow the fixed typed request to cross this boundary.
        facts = json.dumps({
            "witness": data["reproduction"], "failed": data["failed"],
            "allowed_rules": choices,
        }, separators=(",", ":"))
        spec = {
            "task": "Select a rule for a synthetic basket counter; no tools or file changes.",
            "dir": str(workspace), "permissions": "readonly", "merge": False,
            "timeout": 2, "concurrency": 1, "fix_rounds": 0, "verify": [],
            "team": {"coordinator": seat, "workers": [seat], "verifier": seat},
            "lanes": [{
                "name": "basket-proposal", "scope": "No files. Answer from the numbers.",
                "brief": (
                    "Select the most general allowed rule consistent with the evidence. "
                    "subtract-one removes 1; subtract-two removes 2; subtract-removed removes "
                    "the requested amount. All clamp at zero. Use STATUS: success, "
                    "SUMMARY: followed by exactly the chosen rule name (no quotes or period), "
                    "and none for FILES, TESTS and OPEN. Evidence: " + facts
                ),
            }],
        }
        spec_file = base / "spec.json"
        spec_file.write_text(json.dumps(spec), encoding="utf-8")
        env = {
            "HOME": str(home), "PATH": f"{bins}:/usr/local/bin:/usr/bin:/bin",
            "SWARM_RUNS_DIR": str(base / "runs"),
            "GIT_CEILING_DIRECTORIES": str(base),
            "PI_CODING_AGENT_DIR": str(agent_dir),
            "PI_SKIP_VERSION_CHECK": "1",
        }
        with tempfile.TemporaryFile() as output:
            with subprocess.Popen(
                [node, harness, "--spec", spec_file, "--json"], cwd=workspace, env=env,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                start_new_session=True,
            ) as child:
                try:
                    status = child.wait(timeout=150)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
                    raise
                if status != 0:
                    raise OSError("Harness failed")
            output.seek(0)
            return checked_answer(read_bounded(output, 65536), model, choices)


def main():
    try:
        cfg = settings()
    except (ValueError, OSError, KeyError, TypeError):
        return 20
    try:
        answer = run(cfg, decode(read_bounded(sys.stdin.buffer, 4096)))
    except (OSError, subprocess.TimeoutExpired):
        return 21
    except (ValueError, KeyError, TypeError, AttributeError):
        return 22
    print(json.dumps(answer, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
