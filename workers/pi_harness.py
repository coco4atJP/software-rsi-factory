"""Source generation and read-only activation for the pinned Pi print harness.

Only the trusted generator's byte-for-byte output is ever used. The observation
directory, version archive and evaluation replies are all treated as data.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import stat
from urllib.parse import urlsplit

from model_http import decode, read_bounded

MODULE = "dist/bundle/chunks/chunk-A6IMDCBN.js"
BASE = "2175d4ef778df5a818e2a7a6a167f53d594c4d704a1b38a0589bee58a5f5abe6"
ANCHOR = 'writeRawStdout(`${content.text}\n`)'
# Accept exactly one whole fenced envelope. Never extract a plausible edit
# out of surrounding prose, a tool invocation, or a second JSON document.
FORMATS = {"json": "```json", "bare": "```", "upper": "```JSON", "tilde": "~~~json"}
STOCK = "stock"
REPAIR = "empty-edits"
RULES = set(FORMATS) | {REPAIR}
SESSION = 'if(mode==="text"){let state2=session.state,lastMessage=state2.messages[state2.messages.length-1];'
# A single additional turn inside Pi's real session, before the final output.
# The model cannot supply a prompt, command, tool, endpoint or turn count.
REPAIR_SOURCE = r"""if (mode === "text") {
  const reply = session.state.messages.at(-1);
  if (reply?.role === "assistant" && reply.stopReason === "stop"
      && reply.content.length === 1 && reply.content[0].type === "text"
      && /^\s*\{\s*"edits"\s*:\s*\[\s*\]\s*\}\s*$/.test(reply.content[0].text)) {
    await session.prompt("Recheck the requested behavior against the original files. "
      + "Return only a non-empty edits object if a safe, minimal fix is possible. "
      + "Otherwise return an empty edits array. The original scope and restrictions still apply.");
  }
}
"""


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def check_id(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-f0-9]{64}", name):
        raise ValueError("invalid harness version")
    return name


def validated(config):
    if (not isinstance(config, dict) or set(config) - {"grant"} != {"state", "active", "epoch"}
            or ("grant" in config and (not isinstance(config["grant"], str) or not Path(config["grant"]).is_absolute()))
            or not isinstance(config["epoch"], str) or not re.fullmatch("[0-9a-f]{32}", config["epoch"])
            or not isinstance(config["state"], str) or not Path(config["state"]).is_absolute()):
        raise ValueError("invalid harness state")
    if config["active"] != STOCK:
        check_id(config["active"])
    return config


def synthesize(rules):
    if isinstance(rules, dict):
        import pi_architecture
        return pi_architecture.synthesize(rules)
    if (not isinstance(rules, list) or not rules or not all(k in RULES for k in rules)
            or sorted(set(rules)) != rules):
        raise ValueError("invalid output grammar")
    tests = []
    for kind in rules:
        if kind == REPAIR:
            continue
        opening = FORMATS[kind]
        tests.append(f'  if (lines[0] === "{opening}" && lines.at(-1) === "{opening[:3]}") '
                     'return lines.slice(1, -1).join("\\n");')
    return ((REPAIR_SOURCE if REPAIR in rules else '') + 'function factoryOutput(text) {\n'
            '  const lines = text.trim().split(/\\r?\\n/);\n'
            '  if (lines.length < 3) return text;\n' + '\n'.join(tests)
            + '\n  return text;\n}\n')


def load_version(state, version):
    """Validate the complete immutable receipt, including the actual JavaScript."""
    if version == STOCK:
        return None
    path = state / "versions" / (check_id(version) + ".json")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("invalid version receipt")
        row = decode(read_bounded(f, 65536))
    if (digest(row) != version or row["base"] != BASE
            or row["source"] != synthesize(row["rules"])
            or row["fixed"] < 1 or row["regressions"] != 0):
        raise ValueError("harness receipt mismatch")
    return row


def stock(pi):
    pi = Path(pi).resolve(strict=True)
    if len(pi.parents) < 3:
        raise ValueError("invalid Pi location")
    pkg = pi.parents[2]
    if pi != pkg / "dist/bundle/cli.js":
        raise ValueError("expected the pinned Pi CLI")
    module = (pkg / MODULE).read_bytes()
    if (hashlib.sha256(module).hexdigest() != BASE or module.count(ANCHOR.encode()) != 1
            or module.count(SESSION.encode()) != 1):
        raise ValueError("unsupported Pi source, restore the pinned install")
    return pkg, module


def modified(module, rules):
    if isinstance(rules, dict):
        import pi_architecture
        return pi_architecture.modified(module, rules)
    code = synthesize(rules)
    if REPAIR in rules:
        code = code.removeprefix(REPAIR_SOURCE)
        module = module.replace(SESSION.encode(), (REPAIR_SOURCE + SESSION).encode(), 1)
    call = 'writeRawStdout(`${(' + code + ')(content.text)}\\n`)'
    return module.replace(ANCHOR.encode(), call.encode(), 1)


def stage(pi, base, rules):
    """Patch the installed CLI's actual print path in a private disposable copy."""
    pkg, module = stock(pi)
    target = base / "pi-stage"
    shutil.copytree(pkg / "dist/bundle", target / "dist/bundle")
    shutil.copyfile(pkg / "package.json", target / "package.json")
    (target / "node_modules").symlink_to(pkg.parent.parent, target_is_directory=True)
    (target / MODULE).write_bytes(modified(module, rules))
    return target / "dist/bundle/cli.js"


def mark(config, kind):
    # The operator may give the worker write access to observations only.
    # Never store source, raw replies, route IDs or credentials.
    if not config:
        return
    folder = Path(config["state"]) / "observed"
    try:
        descriptor = os.open(folder / (config["epoch"] + "." + kind),
                             os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
    except OSError:
        pass  # Telemetry loss cannot authorize an edit or hide an original error.


def observe(config, raw, files, patch_for):
    if not config:
        return
    import pi_architecture
    try:
        kind = pi_architecture.detect(raw, files)
        if kind in FORMATS:
            # Keep the same independent check as the legacy format learner.
            lines = raw.decode().strip().splitlines()
            patch_for(files, decode("\n".join(lines[1:-1])))
        if kind in pi_architecture.SIGNALS:
            mark(config, kind)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass


def model_contract(model, selected):
    # Bind a grant to the destination and model, never to the credential.
    return digest([model, selected["api"], selected["baseUrl"]])


def active_cli(config, pi, base, contract):
    if not config:
        return pi
    if config["active"] == STOCK:
        stock(pi)
        return pi
    try:
        row = load_version(Path(config["state"]), config["active"])
        if row["model_contract"] != contract:
            raise ValueError("Pi destination changed")
        if isinstance(row["rules"], dict):
            import pi_evolution
            pi_evolution.authorized(config, row, contract)
            if pi_evolution.tripped(config):
                raise ValueError("retired architecture")
        return stage(pi, base, row["rules"])
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        # No second model call. The original bundle must still match the pin.
        mark(config, "fallback")
        stock(pi)
        return pi


def credential(path, endpoint):
    # Never attach a key to a cleartext remote destination or an embedded
    # credential. This follows the ordinary chat worker's transport boundary.
    target = urlsplit(endpoint)
    if (not target.hostname or target.username is not None or target.password is not None
            or target.query or target.fragment or target.port == 0
            or any(not 33 <= ord(c) <= 126 for c in endpoint)
            or not (target.scheme == "https" or target.scheme == "http"
                    and ipaddress.ip_address(target.hostname).is_loopback)):
        raise ValueError("invalid credential destination")

    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        mode = os.fstat(f.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError("private regular file required")
        key = read_bounded(f, 4096).strip().decode("ascii")
    if not key or key.startswith("!") or any(not 33 <= ord(c) <= 126 for c in key):
        raise ValueError("invalid static credential")
    return key
