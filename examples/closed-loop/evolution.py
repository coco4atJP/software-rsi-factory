"""Offline case study. Approval files below exist ONLY in the disposable demo."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import demo

ROOT = Path(__file__).resolve().parents[2]
SOURCE = """pub fn score(kind: i32, slot: i32, age: i32, successes: i32, failures: i32) -> i32 {
    if kind == 0 { failures.saturating_sub(successes) } else { 0 - age }
}
"""
SUITE = [
    {"left": [0, 0, 0, 0, 1], "right": [0, 1, 0, 1, 0], "prefer": 1},
    {"left": [0, 0, 0, 4, 0], "right": [0, 1, 0, 0, 4], "prefer": 0},
    {"left": [1, 0, 1, 1, 0], "right": [1, 1, 5, 1, 0], "prefer": 1},
    {"left": [2, 0, 6, 0, 0], "right": [2, 1, 2, 0, 0], "prefer": 0},
]


def settings():
    return {
        "worker": str(ROOT / "workers/policy_wasm.py"),
        "rustc": subprocess.check_output(["rustup", "which", "rustc"], text=True).strip(),
        "node": shutil.which("node"), "proposal": "candidate.rs",
    }


def setup(root):
    repo = demo.setup(root)
    control = root / "control"
    loop = root / "loop.json"
    # Disable the original winner shortcut. Any reassignment now depends on Rust code.
    demo.write_json(control / "eval.json", {"feedback": json.loads(
        (control / "eval.json").read_text())["feedback"]})
    demo.write_json(control / "source-eval.json", SUITE)
    (root / "candidate.rs").write_text(SOURCE)
    demo.write_json(loop, {**json.loads(loop.read_text()), "factory_source": settings()})
    return repo


def regress(repo):
    head = demo.git(repo, "rev-parse", demo.BRANCH)
    changed = demo.git(repo, "commit-tree", "main^{tree}", "-p", head, "-m", "Bring back draft loss")
    demo.git(repo, "update-ref", "refs/heads/" + demo.BRANCH, changed, head)


def run(root, factory):
    repo = setup(root)
    control = root / "control"
    loop = root / "loop.json"
    db = root / "factory.sqlite3"
    permit, heartbeat, audit = [root / name for name in ("permit.json", "heartbeat.json", "audit.json")]
    demo.write_json(loop, {**json.loads(loop.read_text()),
                           "watch": {"permit": str(permit), "heartbeat": str(heartbeat)},
                           "topology": {"proposal": "team.json"}})
    demo.write_json(root / "team.json", {"teams": [
        {"id": "regression-team", "department": "testing", "keys": ["reload"], "members": ["regression"]},
        {"id": "observations", "department": "feedback", "keys": ["*"], "members": ["observability"]},
    ]})
    demo.write_json(control / "topology-eval.json", {"cases": [
        {"department": "testing", "key": "reload", "passing": ["regression"]},
        {"department": "feedback", "key": "*", "passing": ["observability"]},
    ], "checks": [
        {"probe": "reload", "case": "persisted", "finding": False},
        {"probe": "reload", "case": "unpersisted", "finding": True},
    ]})
    (control / "policy.toml").write_text("auto_topology = true\n")

    def invoke(*args):
        return json.loads(subprocess.check_output(args, timeout=50, cwd=root))

    cycle = [factory, "--db", db, "cycle", "--config", loop, "--once", "--require-watch"]
    slow = [factory.with_name("factory-auditor"), "--db", db, "--control", control,
            "--permit", audit, "--once"]
    fast = [factory.with_name("factory-monitor"), "watch", "--control", control, "--permit", permit,
            "--heartbeat", heartbeat, "--audit-permit", audit, "--once", "--poll", "15"]

    def tick():
        authority = invoke(*slow)
        assert authority["status"] == "allow", authority
        assert invoke(*fast)["status"] == "allow"
        return invoke(*cycle)

    assert invoke(*cycle)["summary"]["state"] == "paused"
    first = tick()
    assert first["delivery"]["state"] == "review-rejected" and first["summary"]["topology_version"] == 1, first
    print("1. テスト部署が下書き消失を発見。修正案を差し戻し、テストとフィードバックの担当を再編。", file=sys.stderr)
    second = tick()
    assert second["delivery"]["state"] == "merged", second
    design, = [v for v in second["changes"] if v["target"] == "factory"]
    assert design["status"] == "needs-approval" and design["fixed"] > 0 and not design["regressions"]
    board = invoke(factory, "--db", db, "board", "--config", loop, "list")
    assert {"regression-team", "observations"} <= {t["unit"] for t in board["tickets"]}
    print("2. 保存担当が修正。新しいRustコードをWebAssemblyで比較し、承認待ち。", file=sys.stderr)
    (control / "approval").write_text(design["digest"])
    adopted = tick()
    assert adopted["summary"]["factory_version"] == 1, adopted
    (control / "approval").unlink()
    regress(repo)
    result = tick()
    assert result["delivery"]["state"] == "merged" and result["delivery"]["persona"] == "storage", result
    assert result["summary"]["swarm_version"] == 0 and result["summary"]["attempts"] == 3
    assert demo.check_product(repo, demo.BRANCH) == {"a": "tea", "b": "coffee"}
    print("3. デモ用の承認後、再発時は新コードが保存担当を最初に選択。1試行で修正。", file=sys.stderr)
    (control / "audit.toml").write_text("max_revisions = 1\n")
    halt = invoke(*slow)
    assert halt["reason"] == "revision-churn" and invoke(*fast)["status"] == "blocked"
    assert invoke(*cycle)["summary"]["state"] == "paused"
    (control / "audit.toml").unlink()
    assert invoke(*slow)["status"] == "blocked"
    (control / "audit-ack").write_text(halt["incident"])
    (control / "rollback").write_text(design["digest"])
    reverted = tick()
    assert reverted["reverted"]["digest"] == design["digest"], reverted
    assert invoke(*slow)["status"] == "allow"
    (control / "audit-ack").unlink()
    (control / "rollback").unlink()
    print("4. 監査の上限超過で停止。管理者の確認を模擬し、直前のコードに復帰。", file=sys.stderr)
    return {"mode": "offline", "source": design, "before_rollback": result["summary"],
            "halt": halt["reason"], "reverted": reverted["reverted"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--factory", type=Path, default=ROOT / "target/debug/factory")
    parser.add_argument("--keep", type=Path)
    args = parser.parse_args()
    if args.keep:
        args.keep.mkdir(parents=True, exist_ok=False)
        output = run(args.keep.resolve(), args.factory.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="evolution-") as path:
            output = run(Path(path).resolve(), args.factory.resolve())
    print(json.dumps(output, indent=2))
