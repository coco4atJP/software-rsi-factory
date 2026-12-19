"""Optional Linux check. Requires bubblewrap with unprivileged user namespaces."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/closed-loop"))
import demo

BIN = Path(sys.argv[1]).resolve() if sys.argv[1:] else ROOT / "target/debug"
ROLES = ["state", "monitor", "audit"]
MARKER = """
import os, sys
try:
    fd = os.open(sys.argv[1], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    os.unlink(sys.argv[1])
    print('true')
except OSError:
    print('false')
"""


def run(root, role, *args):
    # All mounts are temporary. Only the designated state directories are
    # writable. No credentials, host home or other project trees are mounted.
    cmd = [
        "bwrap", "--die-with-parent", "--unshare-pid", "--clearenv",
        "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/tmp",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64", "--symlink", "usr/bin", "/bin",
        "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
        "--ro-bind", root / "bin", "/opt/f", "--ro-bind", root, root,
        "--chdir", "/opt/f",
    ]
    for directory in [role] + (["product"] if role == "state" else []):
        cmd.extend(["--bind", root / directory, root / directory])
    return json.loads(subprocess.check_output([*cmd, "--", *args], timeout=25, text=True))


with tempfile.TemporaryDirectory(prefix="isolated-") as temp:
    root = Path(temp).resolve()
    repo = demo.setup(root)
    for role in [*ROLES, "bin"]:
        (root / role).mkdir()
    for name in ("factory", "factory-monitor", "factory-auditor"):
        binary = root / "bin" / name
        binary.write_bytes((BIN / name).read_bytes())
        binary.chmod(0o755)

    cfg, db, ctl = root / "loop.json", root / "state/db.sqlite", root / "control"
    pulse, permit, audit = root / "state/pulse", root / "monitor/permit", root / "audit/permit"
    demo.write_json(cfg, {**json.loads(cfg.read_text()), "monitor": "/opt/f/factory-monitor",
                          "watch": {"permit": str(permit), "heartbeat": str(pulse)}})
    for role in ROLES:
        for directory in [*ROLES, "control", "product", "/opt/f"]:
            marker = root / directory / "isolation-probe"
            ok = run(root, role, "/usr/bin/python3", "-c", MARKER, marker)
            assert ok == (directory == role or role == "state" and directory == "product"), (role, directory)

    cycle = ["/opt/f/factory", "--db", db, "cycle", "--config", cfg, "--require-watch", "--once"]
    slow = ["/opt/f/factory-auditor", "--db", db, "--control", ctl, "--permit", audit, "--once"]
    fast = ["/opt/f/factory-monitor", "watch", "--control", ctl, "--permit", permit,
            "--audit-permit", audit, "--heartbeat", pulse, "--once"]
    assert run(root, "state", *cycle)["summary"]["state"] == "paused"
    for expected in ("review-rejected", "merged", None):
        assert run(root, "audit", *slow)["status"] == "allow"
        assert run(root, "monitor", *fast)["status"] == "allow"
        answer = run(root, "state", *cycle)
        assert (answer["delivery"] or {}).get("state") == expected, answer
    (ctl / "audit.toml").write_text("max_revisions = 0\n")
    assert run(root, "audit", *slow)["reason"] == "revision-churn"
    assert run(root, "monitor", *fast)["status"] == "blocked"
    assert run(root, "state", *cycle)["summary"]["state"] == "paused"
    assert demo.check_product(repo, demo.BRANCH) == {"a": "tea", "b": "coffee"}
    print("Three isolated mounts: 18 write checks, real handoff, Git integration and audit stop passed")
