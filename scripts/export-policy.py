#!/usr/bin/env python3
"""Export one live, explicitly approved Factory scheduler for local Git review."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

SLOT = "swarm/policy.rs"
WORKER = Path(__file__).resolve().parents[1] / "workers/policy_wasm.py"


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def compact(data):
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()


def regular(path, limit):
    check(not path.is_symlink() and path.is_file(), "expected regular " + path.name)
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    check(len(data) <= limit, "oversize " + path.name)
    return data


def authorize(control, digest):
    check(not control.is_symlink() and control.is_dir(), "invalid control directory")
    for name in ("pause", "rollback"):
        try:
            (control / name).lstat()
        except FileNotFoundError:
            continue
        raise ValueError(name + " is set")
    check(regular(control / "approval", 128).strip() == digest.encode(), "approval required")


def snapshot(db, digest):
    # A rollback's digest identifies the retired version. Verify both the
    # surviving promotion and the latest effective bytes, as in learn::current.
    row = db.execute("""
        SELECT r.digest,r.version,r.value,ch.previous,ch.proposed,ch.evidence,ch.assessment,
               (SELECT value FROM cycle_revisions WHERE target='factory' AND slot=?
                  ORDER BY version DESC LIMIT 1),
               (SELECT name FROM feedback_product WHERE id=1),
               (SELECT COALESCE(MAX(version),0) FROM cycle_revisions
                  WHERE target IN ('factory','topology') AND version<r.version)
        FROM cycle_revisions r JOIN cycle_changes ch
          ON ch.digest=r.digest AND ch.target=r.target AND ch.slot=r.slot
        WHERE r.target='factory' AND r.slot=? AND r.action='promote' AND ch.status='allow'
          AND ch.reason='operator-approved'
        ORDER BY r.version DESC LIMIT 1""", (SLOT, SLOT)).fetchone()
    check(row and row[0] == digest and row[2] == row[4] == row[7] and row[3] != row[4],
          "not the current Factory promotion")
    check(not db.execute("SELECT 1 FROM cycle_revisions WHERE digest=? AND action='rollback'",
                         (digest,)).fetchone(), "reverted promotion")
    return row


def replay(source, cases, tools):
    out = subprocess.check_output(
        [WORKER], env=tools, input=compact({"source": source, "cases": cases}), timeout=12
    )
    return json.loads(out)


def unique(pairs):
    check(len(dict(pairs)) == len(pairs), "duplicate key")
    return dict(pairs)


def verify(row, controls):
    digest, _, _, previous, proposed, evidence, assessment, _, product, parent = row
    a = json.loads(assessment, object_pairs_hook=unique)
    check(all(type(a[k]) is int for k in ("attempts", "fixed", "regressions", "parent")),
          "invalid receipt counts")
    check(a["digest"] == digest and a["target"] == "factory" and a["paths"] == [SLOT]
          and a["attempts"] == 1 and a["product"] == product and a["parent"] == parent
          and a["source_sha256"] == sha(proposed.encode()) and a["suite"] == sha(controls)
          and re.fullmatch("[0-9a-f]{64}", a["contract"]), "receipt mismatch")
    check(sha(compact(["source-v1", a["contract"], product, parent, previous, proposed,
                       evidence, a["suite"], a["wasm_sha256"], a["base_wasm_sha256"]])) == digest,
          "invalid approval digest")

    pairs = json.loads(controls, object_pairs_hook=unique)
    check(2 <= len(pairs) <= 192, "invalid comparison count")
    cases = [pair[key] for pair in pairs for key in ("left", "right")]
    for kind in range(3):
        for n in (0, 1, 2, 31, 86400, 1000000):
            cases.extend([[kind, 0, n, 0, n], [kind, 1, 0, n, 0]])
    tools = {"RUSTC": os.getenv("RUSTC") or subprocess.check_output(
                 ["rustup", "which", "rustc"], text=True, timeout=5).strip(),
             "NODE": os.getenv("NODE") or shutil.which("node") or ""}
    before, after = [replay(s, cases, tools) for s in (previous, proposed)]
    check(a["base_wasm_sha256"] == before["wasm_sha256"]
          and a["wasm_sha256"] == after["wasm_sha256"], "compiled bytes changed")
    fixed = 0
    for i, pair in enumerate(pairs):
        prefer = pair["prefer"]
        check(type(prefer) is int and prefer in (0, 1), "invalid preference")
        better, other = 2 * i + prefer, 2 * i + 1 - prefer
        was = before["scores"][better] < before["scores"][other]
        now = after["scores"][better] < after["scores"][other]
        check(not was or now, "regression")
        fixed += int(now and not was)
    check(fixed > 0 and fixed == a["fixed"] and a["regressions"] == 0, "invalid evaluation")


def export(args):
    repo, digest, base = args.repo.resolve(strict=True), args.digest, args.base
    check(re.fullmatch("[0-9a-f]{64}", digest), "invalid digest")
    authorize(args.control, digest)
    ref = "refs/heads/factory/source/" + digest
    env = {
        "PATH": os.environ["PATH"], "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "",
        "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C",
    }

    def git(*cmd, data=b""):
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "core.splitIndex=false", "-c", "core.sparseCheckout=false",
             "-c", "commit.gpgSign=false", "-c", "user.name=Factory Review",
             "-c", "user.email=review@factory.invalid", *cmd],
            cwd=repo, env=env, input=data, timeout=10,
        )

    check(Path(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\n"))) == repo,
          "expected repository root")
    n = {"sha1": 40, "sha256": 64}[git("rev-parse", "--show-object-format").decode().strip()]
    check(len(base) == n and re.fullmatch("[0-9a-f]+", base) and git("cat-file", "-t", base) == b"commit\n",
          "expected full base commit ID")
    check(git("ls-tree", "-z", base, "--", SLOT).startswith(b"100644 blob ")
          and int(git("cat-file", "-s", base + ":" + SLOT)) <= 4096,
          "expected tracked regular swarm/policy.rs")

    # Never use the real index, a checkout or an executable from the target repo.
    uri = args.db.resolve(strict=True).as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db, tempfile.TemporaryDirectory() as tmp:
        db.execute("PRAGMA trusted_schema=OFF")
        env["GIT_INDEX_FILE"] = str(Path(tmp) / "index")
        row = snapshot(db, digest)
        check(git("cat-file", "blob", base + ":" + SLOT) == row[3].encode(),
              "base policy does not match approval")
        suite = regular(args.control / "source-eval.json", 65536)
        verify(row, suite)
        blob = git("hash-object", "-w", "--stdin", "--no-filters", data=row[4].encode()).decode().strip()
        git("read-tree", base)
        git("update-index", "--cacheinfo", "100644", blob, SLOT)
        tree = git("write-tree").decode().strip()
        head = git("commit-tree", tree, "-p", base, "-m", "Review Factory policy " + digest).decode().strip()
        check(git("diff-tree", "-r", "--no-commit-id", "--no-renames", "--name-only", "-z",
                  base, head) == SLOT.encode() + b"\0", "unexpected diff")
        check(git("cat-file", "blob", head + ":" + SLOT) == row[4].encode(), "candidate mismatch")
        check(b"branch " + ref.encode() not in git("worktree", "list", "--porcelain", "-z").split(b"\0"),
              "candidate branch already checked out")

        # Serialize the final current-version check with a controller rollback.
        # No database rows are changed. An all-zero expected OID forbids overwrites.
        db.execute("BEGIN IMMEDIATE")
        check(snapshot(db, digest) == row and regular(args.control / "source-eval.json", 65536) == suite,
              "approval changed during export")
        authorize(args.control, digest)
        git("update-ref", "--no-deref", ref, head, "0" * n)
    return {"base": base, "head": head, "ref": ref, "digest": digest}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("db", "repo", "control"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--digest", required=True)
    try:
        print(json.dumps(export(parser.parse_args())))
    except (ValueError, TypeError, KeyError, IndexError, OSError, RecursionError,
            subprocess.SubprocessError, sqlite3.Error) as err:
        sys.exit("Policy export refused: " + str(err))
