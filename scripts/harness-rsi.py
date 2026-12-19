#!/usr/bin/env python3
"""Observe, stage, replay, authorize or undo source changes to the pinned Pi CLI."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "workers"))
import pi_harness as harness
import pi_architecture as arch
import pi_evolution as evo
from delivery_model import patch_for
from model_http import decode, read_bounded
from runtime_pi import propose


def read(path, limit=65536):
    with path.open("rb") as f:
        return decode(read_bounded(f, limit))


def publish(path, obj, replace=False):
    data = (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode()
    if len(data) > 65536:
        raise ValueError("oversized configuration")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o600 if replace else 0o400)
            os.fsync(tmp.fileno())
            if replace:
                os.replace(temp, path)
            else:
                try:
                    os.link(temp, path)
                except FileExistsError:
                    if read(path) != obj:
                        raise ValueError("harness archive conflict")
        finally:
            temp.unlink(missing_ok=True)


class Refused(ValueError):
    """Safe, fixed diagnostic text only."""


def require(condition, message):
    if not condition:
        raise Refused(message)


class Replay(BaseHTTPRequestHandler):
    """Only operator fixtures are sent to the local Pi process during evaluation."""
    def log_message(self, *_args):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", -1))
        if self.path != "/v1/chat/completions" or not 0 < size <= 65536:
            self.send_error(400)
            return
        request = decode(self.rfile.read(size))
        if request.get("tools") or request.get("model") != "probe":
            self.send_error(400)
            return
        self.server.turns += 1
        reply = self.server.reply
        if self.server.turns >= 2 and self.server.repair is not None:
            reply = self.server.repair
        if self.server.turns >= 3 and getattr(self.server, "third", None) is not None:
            reply = self.server.third
        chunks = [{"id": "replay", "object": "chat.completion.chunk", "created": 1,
                   "model": "probe", "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
                  for delta, reason in [({"role": "assistant", "content": reply}, None),
                                        ({}, "stop")]]
        body = ("".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
                + "data: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def replay(cli, node, suite, max_turns=2):
    files = suite["files"]
    expected = patch_for(files, {"edits": suite["edits"]})
    payload = {"expected": "Convert to milliseconds.", "task": {"files": files}}
    results = []
    with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Replay) as server:
        agent = Path(directory)
        catalog = {"providers": {"local": {
            "baseUrl": f"http://127.0.0.1:{server.server_port}/v1",
            "api": "openai-completions", "apiKey": "synthetic",
            "models": [{"id": "probe", "contextWindow": 8192, "maxTokens": 1024}],
        }}}
        (agent / "models.json").write_text(json.dumps(catalog))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for case in suite["cases"]:
                server.reply = case["reply"]
                server.repair = case.get("repair")
                server.third = case.get("third")
                server.turns = 0
                task = {**payload["task"]}
                if "previous" in case:
                    task["previous"] = case["previous"]
                raw = propose(cli, node, agent, "local/probe", {**payload, "task": task}, timeout=15)
                require(server.turns == 1 or (2 <= server.turns <= max_turns and "repair" in case),
                        "unexpected additional model request")
                try:
                    patch = patch_for(files, decode(raw))
                except (KeyError, ValueError, AttributeError, TypeError, RecursionError):
                    results.append(not case["accept"])
                else:
                    results.append(case["accept"] and patch == expected)
        finally:
            server.shutdown()
    return results


def replay_all(cli, node, suites, rules):
    max_turns = 1 + (arch.extra_turns(rules) if isinstance(rules, dict)
                     else int(harness.REPAIR in (rules or [])))
    return [result for suite in suites for result in replay(cli, node, suite, max_turns)]


def assess(pi, node, current, rules, suites):
    cases = [case for suite in suites for case in suite["cases"]]
    require(3 <= len(cases) <= 24 and all(type(c["accept"]) is bool
            and isinstance(c["reply"], str) and 0 < len(c["reply"]) <= 4096
            and all(isinstance(c.get(k, ""), str) and len(c.get(k, "")) <= 4096
                    for k in ("repair", "third", "previous"))
            and ("third" not in c or "repair" in c)
            for c in cases)
            and any(c["accept"] for c in cases) and any(not c["accept"] for c in cases),
            "incomplete Pi replay controls")
    with tempfile.TemporaryDirectory() as old, tempfile.TemporaryDirectory() as new:
        before = harness.stage(pi, Path(old), current["rules"]) if current else pi
        after = harness.stage(pi, Path(new), rules)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(replay_all, before, node, suites, current["rules"] if current else None)
            b = pool.submit(replay_all, after, node, suites, rules)
            baseline, candidate = a.result(), b.result()
    fixed = sum(not left and right for left, right in zip(baseline, candidate))
    regressions = sum(left and not right for left, right in zip(baseline, candidate))
    require(fixed > 0 and regressions == 0
            and all(result or case["accept"] for case, result in zip(cases, candidate)),
            "no gain, regression or unsafe output")
    return {"fixed": fixed, "regressions": regressions, "before": baseline, "after": candidate}


def model_contract(path, cfg):
    catalog = read(path.parent / cfg["pi_agent_dir"] / "models.json", 131072)
    provider, model_id = cfg["model"].split("/", 1)
    selected = catalog["providers"][provider]
    require(any(item["id"] == model_id for item in selected["models"]), "missing model")
    return harness.model_contract(cfg["model"], selected)


def signals(setting, allowed):
    folder = Path(setting["state"]) / "observed"
    return sorted(k for k in allowed if (folder / (setting["epoch"] + "." + k)).is_file())


def snapshot(path, cfg):
    setting = cfg["harness"]
    state, active = Path(setting["state"]), setting["active"]
    result = {"active": active, "signals": signals(setting, arch.SIGNALS),
              "fallback": bool(signals(setting, ["fallback"])), "failures": evo.streak(setting),
              "tripped": evo.tripped(setting), "effective": active}
    if active != harness.STOCK:
        try:
            row = harness.load_version(state, active)
            contract = model_contract(path, cfg)
            require(row["model_contract"] == contract, "changed model")
            if isinstance(row["rules"], dict):
                result.update(graph=row["rules"], parent=row["parent"], generation=row["generation"],
                              extra_turns=arch.extra_turns(row["rules"]),
                              fixed=row["fixed"], regressions=row["regressions"],
                              designer=row["designer"], evidence=row["evidence"])
                evo.authorized({**setting, "_scope": evo.scope(cfg)}, row, contract)
                require(not result["tripped"], "retired")
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            result["effective"] = harness.STOCK
    return result


def permit(args, path, cfg):
    binding = evo.scope(cfg)
    contract = model_contract(path, cfg)
    designer = None
    if args.designer_config:
        # Resolve relative credential paths against the same operator profile.
        profile = args.designer_config.resolve(strict=True)
        designer = harness.digest([str(profile), read(profile, 8192)])
    if args.action == "grant":
        target = args.out.absolute()
        require(not target.exists() and not target.is_symlink()
                and Path(cfg["harness"]["state"]) not in target.resolve().parents,
                "grant must be a new file outside the state directory")
        grant = {"kind": "pi-architecture-v1", "controls": evo.controls(), "scope": binding,
                 "contract": contract, "extra_turns": args.max_extra_turns,
                 "designer": designer, "id": uuid.uuid4().hex}
        publish(target, grant)
        return {"grant": str(target), "digest": harness.digest(grant), "extra_turns": grant["extra_turns"],
                "designer": bool(designer)}
    if args.grant is None:
        require(not args.designer_config, "model calls require an explicit grant")
        return None
    require(Path(cfg["harness"]["state"]) not in args.grant.resolve().parents,
            "grant must be outside the state directory")
    grant = evo.read_grant(args.grant, binding, contract)
    require(designer == grant["designer"], "designer missing or changed")
    return grant


def move(path, cfg, initial, target, grant=None):
    setting = cfg["harness"]
    before = setting["active"]
    setting["active"] = target
    setting["epoch"] = uuid.uuid4().hex
    setting.pop("grant", None)
    if grant is not None:
        setting["grant"] = str(grant.absolute())
    require(harness.digest(read(path)) == initial, "configuration changed")
    publish(path, cfg, replace=True)
    return {"previous": before, "active": target}


def restored(state, parent, cfg, contract):
    """Return an authorized parent, or the pinned stock if its grant is gone."""
    setting = cfg["harness"]
    try:
        row = harness.load_version(state, parent)
        if row:
            require(row["model_contract"] == contract, "changed parent model")
            if isinstance(row["rules"], dict):
                evo.authorized({**setting, "_scope": evo.scope(cfg)}, row, contract)
                return parent, Path(setting["grant"])
            return parent, None
    except (OSError, TypeError, ValueError, AttributeError, KeyError, IndexError, RecursionError):
        pass
    return harness.STOCK, None


def evolve(args, path, cfg, initial, pi, node):
    setting = cfg["harness"]
    state, active = Path(setting["state"]), setting["active"]
    evidence = signals(setting, arch.SIGNALS)
    tripped = evo.tripped(setting)
    retry = bool(signals(setting, ["retry-risk"]))
    signal = (initial, tuple(evidence), tripped, retry, bool(signals(setting, ["fallback"])))
    if args.watch and args.seen == signal:
        return None
    grant = permit(args, path, cfg)
    contract = model_contract(path, cfg)
    current = None
    try:
        current = harness.load_version(state, active)
    except (OSError, TypeError, ValueError, AttributeError, KeyError, IndexError, RecursionError):
        require(grant and setting.get("grant") == str(args.grant.absolute()), "damaged active receipt")
        return {**move(path, cfg, initial, harness.STOCK), "status": "reverted", "reason": "damaged"}
    parent = current["rules"] if current else None
    if current:
        require(current["model_contract"] == contract, "restore stock before changing model")
        if isinstance(parent, dict):
            evo.authorized({**setting, "_scope": evo.scope(cfg)}, current, contract)
            if grant:
                require(current["grant"] == harness.digest(grant), "grant changed")
            if tripped or signal[-1]:
                require(grant, "automatic rollback requires an operator grant")
                prior, prior_grant = restored(state, current["parent"], cfg, contract)
                publish(evo.blocked(state, parent, contract), {"reason": "failed"})
                return {**move(path, cfg, initial, prior, prior_grant), "status": "reverted",
                        "reason": "repeated-invalid-edits" if tripped else "fallback"}
    if not evidence:
        return None if args.watch else {"status": "idle", "active": active}
    # A single explicitly configured designer call per observation set.
    # The designer sees the old graph and signal names, never the evaluator.
    args.seen = signal
    budget = grant["extra_turns"] if grant else 2
    choices = ([arch.model_graph(args.designer_config, parent, evidence, max_extra_turns=budget)]
               if args.designer_config else arch.candidates(parent, evidence, max_extra_turns=budget))
    if retry:
        # A failed retry justifies trying a different *entry* to the session.
        # A new branch can introduce a planning step only for a retried issue.
        choices.sort(key=lambda g: g["nodes"][g["entry"]].get("if") != "retry")
    graph = next((g for g in choices if g != parent and not evo.blocked(state, g, contract).exists()), None)
    if graph is None:
        return {"status": "unchanged", "active": active}
    arch.validate(graph)
    require(arch.extra_turns(graph) <= budget, "turn budget exceeded")
    controls = evo.controls()
    # Both versions see the exact same independently owned inputs. All original
    # cases stay in the suite even when an entirely new topology is proposed.
    suites = [read(p) for p in evo.SUITES]
    score = assess(pi, node, current, graph, suites)
    candidate = {"base": harness.BASE, "parent": active, "config": initial, "model_contract": contract,
                 "source": arch.synthesize(graph), "evidence": evidence, "rules": graph,
                 "generation": 1 + (current.get("generation", 0) if current else 0),
                 "grant": harness.digest(grant) if grant else None,
                 "suite": harness.digest(suites), "designer": "model" if args.designer_config else "search",
                 "controls": controls, **score}
    digest = harness.digest(candidate)
    version = state / "versions" / (digest + ".json")
    publish(version, candidate)
    result = {"digest": digest, "receipt": str(version), "graph": graph,
              "generation": candidate["generation"], "extra_turns": arch.extra_turns(graph),
              "evidence": evidence, "designer": candidate["designer"], **score}
    if not grant:
        return {**result, "status": "evaluated", "active": active}
    # All authorities are read again after the actual Pi replays. There is no
    # code path from a model's requested operation to publication of a grant.
    require(harness.load_version(state, digest) == candidate
            and harness.load_version(state, active) == current
            and evo.controls() == controls and model_contract(path, cfg) == contract
            and evidence == signals(setting, arch.SIGNALS)
            and retry == bool(signals(setting, ["retry-risk"])) and not evo.tripped(setting)
            and not signals(setting, ["fallback"]) and permit(args, path, cfg) == grant,
            "authority or observations changed during evaluation")
    harness.stock(pi)
    return {**result, **move(path, cfg, initial, digest, args.grant), "status": "adopted"}


def run(args):
    path = args.config.absolute()
    require(not path.is_symlink() and path.is_file(), "expected regular Pi config")
    cfg = read(path)
    initial = harness.digest(cfg)
    pi = (path.parent / cfg["pi"]).resolve(strict=True)
    node = (path.parent / cfg["node"]).resolve(strict=True)
    if args.action not in ("status", "watch"):
        harness.stock(pi)
    if args.action == "init":
        require("harness" not in cfg, "already initialized")
        state = args.state.resolve()
        state.mkdir(mode=0o700)
        (state / "observed").mkdir(mode=0o700)
        (state / "versions").mkdir(mode=0o700)
        cfg["harness"] = {"active": harness.STOCK, "state": str(state), "epoch": uuid.uuid4().hex}
        publish(path, cfg, replace=True)
        return cfg["harness"]

    setting = harness.validated(cfg["harness"])
    state, active = Path(setting["state"]), setting["active"]
    evidence = signals(setting, harness.RULES)
    if args.action == "status":
        return snapshot(path, cfg)
    if args.action == "grant":
        return permit(args, path, cfg)
    if args.action == "evolve":
        return evolve(args, path, cfg, initial, pi, node)
    if args.action == "watch":
        signal = (initial, tuple(evidence))
        if not evidence or args.seen == signal:
            return None
        # Never hammer the evaluator on a bad observation. Revisit only a
        # changed config or evidence set, or an explicit operator retry.
        args.seen = signal
        harness.stock(pi)
    if args.action == "rollback":
        require(args.digest == active and active != harness.STOCK, "not the current revision")
        try:
            row = harness.load_version(state, active)
        except (OSError, TypeError, ValueError, AttributeError, KeyError, IndexError, RecursionError):
            # An unreadable receipt must not prevent an explicit stock reset.
            if not args.stock:
                raise
            row = None
        if row and isinstance(row["rules"], dict):
            publish(evo.blocked(state, row["rules"], row["model_contract"]), {"reason": "failed"})
        if args.stock:
            return move(path, cfg, initial, harness.STOCK)
        parent, grant = restored(state, row["parent"], cfg, model_contract(path, cfg))
        return move(path, cfg, initial, parent, grant)
    else:
        contract = model_contract(path, cfg)
        current = harness.load_version(state, active)
        require(not current or isinstance(current["rules"], list), "use evolve or rollback with architectures")
        require(not current or current["model_contract"] == contract, "restore stock before changing model")
        if args.action == "activate":
            staged = harness.load_version(state, args.digest)
            require(staged and isinstance(staged["rules"], list), "graph adoption requires evolve --grant")
            require(staged["parent"] == active and staged["config"] == initial
                    and staged["model_contract"] == contract and set(staged["evidence"]) <= set(evidence),
                    "stale proposal")
            evidence = staged["evidence"]
            require(args.allow_extra_turn or harness.REPAIR not in staged["rules"],
                    "explicit --allow-extra-turn required for repair")
        elif args.action == "propose" and args.single:
            require(args.single in evidence, "no evidence for this change")
            evidence = [args.single]
        rules = sorted(set(evidence).union(current["rules"] if current else []))
        require(evidence and (not current or current["rules"] != rules), "no new eligible observations")
        suite = read(args.suite)
        if args.action == "activate":
            require(harness.digest(suite) == staged["suite"], "replay controls changed")
        score = assess(pi, node, current, rules, [suite])
        candidate = {
            "base": harness.BASE, "parent": active, "config": initial, "model_contract": contract,
            "source": harness.synthesize(rules), "evidence": evidence, "rules": rules,
            "suite": harness.digest(suite), **score,
        }
        digest = harness.digest(candidate)
        require(harness.digest(read(args.suite)) == candidate["suite"]
                and model_contract(path, cfg) == contract, "controls or model changed")
        if args.action in ("propose", "watch"):
            version = state / "versions" / (digest + ".json")
            publish(version, candidate)
            return {"digest": digest, "receipt": str(version), **candidate}
        require(digest == args.digest and candidate == staged, "candidate changed since evaluation")
        setting["active"] = digest
    setting["epoch"] = uuid.uuid4().hex
    require(harness.digest(read(path)) == initial, "configuration changed")
    publish(path, cfg, replace=True)
    return {"previous": active, "active": setting["active"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="operator-owned Pi worker configuration")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init").add_argument("--state", type=Path, required=True)
    sub.add_parser("status")
    grant = sub.add_parser("grant", help="create a protected, revocable structural evolution policy")
    grant.add_argument("--out", type=Path, required=True)
    grant.add_argument("--max-extra-turns", type=int, choices=[0, 1, 2], required=True)
    grant.add_argument("--designer-config", type=Path)
    redesign = sub.add_parser("evolve", help="search and verify a new graph, adopt only under a matching grant")
    redesign.add_argument("--grant", type=Path)
    redesign.add_argument("--designer-config", type=Path)
    redesign.add_argument("--watch", action="store_true")
    redesign.add_argument("--poll-seconds", type=int, default=15)
    for name in ("propose", "activate", "rollback", "watch"):
        command = sub.add_parser(name)
        if name == "activate":
            command.add_argument("--allow-extra-turn", action="store_true",
                                 help="permit one additional model call on empty edit lists")
        if name == "propose":
            command.add_argument("--single", choices=sorted(harness.RULES))
        if name == "watch":
            command.add_argument("--poll-seconds", type=int, default=15)
        if name in ("activate", "rollback"):
            command.add_argument("digest")
        if name != "rollback":
            command.add_argument("--suite", type=Path, default=ROOT / "runtime/pi/harness-eval.json")
        else:
            command.add_argument("--stock", action="store_true", help="recover even if a receipt is damaged")
    args = parser.parse_args()
    watch = args.action == "watch" or (args.action == "evolve" and args.watch)
    if watch and not 1 <= args.poll_seconds <= 3600:
        parser.error("poll interval must be 1–3600 seconds")
    args.seen = None
    lock = args.config.with_name(args.config.name + ".harness.lock")
    while True:
        try:
            with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                result = run(args)
            if result is not None:
                print(json.dumps(result, ensure_ascii=False), flush=True)
        except (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError, RecursionError,
                subprocess.SubprocessError) as error:
            # No provider text or configuration data in operational logs.
            reason = str(error) if isinstance(error, Refused) else type(error).__name__
            print(f"harness operation refused ({reason})", file=sys.stderr)
            if not watch:
                return 1
        if not watch:
            return 0
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
