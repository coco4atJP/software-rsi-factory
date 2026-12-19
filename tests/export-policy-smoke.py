"""Run the real cycle, then inspect a private review branch in a disposable Factory clone."""
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import evolution
from demo import git

FACTORY = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else ROOT / "target/debug/factory"
SCRIPT = ROOT / "scripts/export-policy.py"
SLOT = "swarm/policy.rs"


def run(root):
    evolution.setup(root)
    db, control = root / "factory.sqlite3", root / "control"
    approval = control / "approval"
    repo = root / "factory-git"
    (repo / "swarm").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main", "--template=")
    policy = repo / SLOT
    policy.write_text("wrong parent\n")
    git(repo, "add", SLOT)
    git(repo, "commit", "-qm", "Different parent")
    wrong = git(repo, "rev-parse", "HEAD")
    shutil.copyfile(ROOT / SLOT, policy)
    git(repo, "add", SLOT)
    git(repo, "commit", "-qm", "Factory baseline")
    base = git(repo, "rev-parse", "HEAD")
    policy.write_text("staged change\n")
    git(repo, "add", SLOT)
    policy.write_text("operator change\n")
    index = (repo / ".git/index").read_bytes()
    hook = repo / ".git/hooks/reference-transaction"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\ntouch hook-fired\nexit 1\n")
    hook.chmod(0o755)

    def tick():
        return json.loads(subprocess.check_output([
            FACTORY, "--db", db, "cycle", "--config", root / "loop.json", "--once"
        ], timeout=40))

    design, = [v for v in tick()["changes"] if v["target"] == "factory"]
    assert design["status"] == "needs-approval", design
    digest = design["digest"]
    ref = "refs/heads/factory/source/" + digest

    def export(ok=False, parent=base):
        result = subprocess.run([
            sys.executable, SCRIPT, "--db", db, "--repo", repo, "--control", control,
            "--digest", digest, "--base", parent
        ], capture_output=True, timeout=35, text=True)
        if ok:
            result.check_returncode()
            return json.loads(result.stdout)
        assert result.returncode != 0 and not result.stdout, result

    approval.write_text(digest)
    export()  # Only the controller can turn pending into adopted.
    assert tick()["summary"]["factory_version"] == 1
    approval.unlink()
    export()
    approval.write_text("0" * 64)
    export()
    approval.write_text(digest)
    (control / "pause").touch()
    export()
    (control / "pause").unlink()
    export(parent=wrong)
    export(parent=base[:12])
    with sqlite3.connect(db) as connection:
        assessment, = connection.execute(
            "SELECT assessment FROM cycle_changes WHERE digest=?", (digest,)
        ).fetchone()
        for key, bad in [("contract", "0" * 64), ("fixed", 999), ("base_wasm_sha256", "f" * 64)]:
            connection.execute("UPDATE cycle_changes SET assessment=? WHERE digest=?",
                               (json.dumps({**json.loads(assessment), key: bad}), digest))
            connection.commit()
            export()
        connection.execute("UPDATE cycle_changes SET assessment=? WHERE digest=?", (assessment, digest))
        connection.execute("UPDATE cycle_revisions SET value='forged' WHERE digest=?", (digest,))
        connection.commit()
        export()
        connection.execute("UPDATE cycle_revisions SET value=? WHERE digest=?", (evolution.SOURCE, digest))
    connection.close()

    assert git(repo, "for-each-ref", "--format=%(refname)") == "refs/heads/main"
    review = export(ok=True)
    assert review["ref"] == ref and review["base"] == base and review["digest"] == digest
    assert git(repo, "rev-parse", ref + "^") == base
    assert git(repo, "diff", "--name-only", base, ref) == SLOT
    assert git(repo, "show", ref + ":" + SLOT) == evolution.SOURCE.rstrip()
    export()  # Never replace an existing review branch.
    assert git(repo, "rev-parse", ref) == review["head"]

    # Remove the temporary review ref to prove a subsequent rollback blocks a fresh export.
    git(repo, "update-ref", "-d", ref, review["head"])
    (control / "rollback").write_text(digest)
    assert tick()["reverted"]["digest"] == digest
    (control / "rollback").unlink()
    export()
    assert git(repo, "for-each-ref", "--format=%(refname)") == "refs/heads/main"
    assert git(repo, "rev-parse", "HEAD") == base
    assert policy.read_text() == "operator change\n"
    assert (repo / ".git/index").read_bytes() == index
    assert not (repo / ".git/hook-fired").exists() and not (repo / "hook-fired").exists()


with tempfile.TemporaryDirectory() as tmp:
    run(Path(tmp).resolve())
print("policy export: exact local commit, untouched index and worktree, invalid and retired receipts blocked")
