"""Operator-side admission policy and bounded health signals for Pi architectures."""
import fcntl
import hashlib
import os
from pathlib import Path
import stat

import pi_harness as harness
from model_http import decode, read_bounded

ROOT = Path(__file__).resolve().parents[1]
SUITES = [ROOT / "runtime/pi" / name for name in ("harness-eval.json", "architecture-eval.json")]
POLICY_FILES = [
    ROOT / "workers" / name for name in (
        "pi_architecture.py", "pi_harness.py", "pi_evolution.py", "runtime_pi.py",
        "delivery_model.py", "model_http.py",
    )
] + [ROOT / "scripts/harness-rsi.py", *SUITES]
FAILURE_LIMIT = 3


def scope(cfg):
    # Version and observation epoch change after a promotion. Every operator
    # choice, including route, model, profile and state directory, remains bound.
    return harness.digest({**cfg, "harness": {"state": cfg["harness"]["state"]}})


def controls():
    return harness.digest([hashlib.sha256(p.read_bytes()).hexdigest() for p in POLICY_FILES])


def read_grant(path, binding, contract):
    # Do not follow links or block on an unexpected device/FIFO.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        mode = os.fstat(f.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o222:
            raise ValueError("expected a read-only operator grant")
        grant = decode(read_bounded(f, 4096))
    if (not isinstance(grant, dict)
            or set(grant) != {"kind", "controls", "scope", "contract", "extra_turns", "designer", "id"}
            or grant["kind"] != "pi-architecture-v1" or grant["contract"] != contract
            or grant["scope"] != binding or grant["controls"] != controls()
            or type(grant["extra_turns"]) is not int or grant["extra_turns"] not in range(3)):
        raise ValueError("invalid or expired architecture grant")
    if grant["designer"] is not None:
        harness.check_id(grant["designer"])
    if not isinstance(grant["id"], str) or len(grant["id"]) != 32:
        raise ValueError("invalid grant id")
    return grant


def blocked(state, graph, contract):
    # Retire a whole topology, even if later observations produce a different
    # receipt for the very same program. Scope this to the specific provider.
    # A designer can rename nodes. Walk from the entry in edge order so that
    # changing only node names or JSON field order cannot undo quarantine.
    order = [graph["entry"]]
    program = []
    for name in order:
        node = graph["nodes"][name].copy()
        for edge in ("next", "yes", "no"):
            if edge in node:
                if node[edge] not in order:
                    order.append(node[edge])
                node[edge] = order.index(node[edge])
        if node["op"] == "replan":
            node.setdefault("strategy", "replan")
        if node["op"] == "unwrap":
            node["formats"] = sorted(node["formats"])
        program.append(node)
    return state / ("retired-" + harness.digest([program, contract]))


def authorized(config, row, contract):
    import pi_architecture as arch
    grant = read_grant(config["grant"], config["_scope"], contract)
    graph = row["rules"]
    if (row["grant"] != harness.digest(grant) or row["controls"] != grant["controls"]
            or arch.extra_turns(graph) > grant["extra_turns"]
            or blocked(Path(config["state"]), graph, contract).exists()):
        raise ValueError("architecture not authorized")


def streak(setting):
    return sum((Path(setting["state"]) / "observed" / (setting["epoch"] + f".bad-{i}")).is_file()
               for i in range(FAILURE_LIMIT))


def outcome(setting, success):
    """Store no page data, source, patch, prompts or identifiers. Limit disk use."""
    if not setting or "grant" not in setting:
        return
    folder = Path(setting["state"]) / "observed"
    epoch = setting["epoch"]
    try:
        with os.fdopen(os.open(folder / (epoch + ".lock"),
                              os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR | os.O_NONBLOCK, 0o600), "r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if success:
                for index in range(FAILURE_LIMIT):
                    (folder / (epoch + f".bad-{index}")).unlink(missing_ok=True)
            else:
                count = streak(setting)
                if count < FAILURE_LIMIT:
                    harness.mark(setting, f"bad-{count}")
                if count + 1 >= FAILURE_LIMIT:
                    harness.mark(setting, "trip")
    except OSError:
        pass  # Missing telemetry never grants an architecture permission.


def tripped(setting):
    return (Path(setting["state"]) / "observed" / (setting["epoch"] + ".trip")).is_file()
