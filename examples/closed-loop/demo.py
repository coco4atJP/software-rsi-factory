"""Run an offline, real Git + SQLite Factory cycle in an isolated directory."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
BRANCH = "factory/integration"


def git(repo, *args):
    env = {
        "PATH": os.environ["PATH"], "HOME": str(repo.parent),
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Notes demo",
         "-c", "user.email=demo@example.invalid", *args],
        cwd=repo, env=env, timeout=10, text=True,
    ).strip()


def write_json(path, data):
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")


def setup(root):
    repo = root / "product"
    repo.mkdir()
    settings = {"persist": False, "per_note": False}
    write_json(repo / "storage.json", settings)
    shutil.copyfile(HERE / "notes.py", repo / "notes.py")
    git(repo, "init", "-q", "--template=", "-b", "main")
    git(repo, "add", "storage.json", "notes.py")
    git(repo, "commit", "-qm", "Sample notes editor")
    git(repo, "branch", BRANCH)

    # The product patch can modify storage.json only. Scripts, holdout cases
    # and monitor policy live outside the repository.
    shutil.copyfile(HERE / "notes.py", root / "notes.py")
    for role in ("probe", "propose", "check", "review"):
        path = root / (role + ".py")
        shutil.copyfile(HERE / path.name, path)
        path.chmod(0o700)
    write_json(root / "delivery.json", {
        "product": "notes", "repo": "product", "branch": BRANCH, "paths": ["storage.json"],
        "worker": "propose.py", "check": "check.py", "reviewer": "review.py", "timeout_secs": 10,
    })

    control = root / "control"
    control.mkdir()
    (control / "policy.toml").write_text("auto_swarm = true\n")
    issue = {"area": "editor", "code": "draft-lost"}
    write_json(root / "cases.json", {
        "unpersisted": {"persist": False, "per_note": True},
        "persisted": {"persist": True, "per_note": True},
    })
    write_json(control / "eval.json", {
        "feedback": [
            {"probe": "reload", "case": "unpersisted", "finding": True},
            {"probe": "reload", "case": "persisted", "finding": False},
        ],
        "swarm": [{**issue, "passing": ["storage"]}],
    })
    write_json(root / "loop.json", {
        "product": "notes", "control": str(control),
        # One shadow slot rotates among three checks. Promotion keeps reload
        # active on every tick even while the other two continue rotating.
        "probes": [
            {"area": "editor", "code": code, "id": probe, "worker": str(root / "probe.py")}
            for probe, code in [
                ("reload", "draft-lost"), ("read", "draft-hidden"), ("new", "draft-not-empty"),
            ]
        ],
        "routes": [{**issue, "delivery": str(root / "delivery.json"),
                    "personas": ["frontend", "storage"]}],
    })
    return repo


def check_product(repo, ref):
    # Execute the actual committed sample app, including both saved notes.
    with tempfile.TemporaryDirectory() as d:
        for name in ("notes.py", "storage.json"):
            (Path(d) / name).write_text(git(repo, "show", f"{ref}:{name}") + "\n")
        return json.loads(subprocess.check_output(
            [sys.executable, "-I", "notes.py"], cwd=d, timeout=5,
        ))


def run(factory, root):
    repo = setup(root)
    base = git(repo, "rev-parse", "main")
    before = check_product(repo, BRANCH)
    assert before == {"a": None, "b": None}
    db = root / "factory.sqlite3"

    def tick():
        args = [factory, "--db", db, "cycle", "--config", root / "loop.json", "--once"]
        result = json.loads(subprocess.check_output(args, cwd=root, timeout=45))
        return result

    # Restart the controller between ticks so the retry and new strategy
    # must come from persistent storage.
    outcome = tick()
    assert outcome["delivery"]["state"] == "review-rejected", outcome
    assert outcome["delivery"]["feedback"]["code"] == "draft-overwrite", outcome
    assert outcome["delivery"]["persona"] == "frontend", outcome
    first = outcome["summary"]
    assert first["attempts"] == 1 and first["merges"] == 0, first
    assert git(repo, "rev-parse", BRANCH) == base
    assert first["feedback_version"] > 0, first
    print("1. 下書き消失を検出。単一ノートのテストを通った修正を、レビューで差し戻しました。", file=sys.stderr)
    outcome = tick()
    assert outcome["delivery"]["persona"] == "storage", outcome
    second = outcome["summary"]
    assert second["attempts"] == 2 and second["merges"] == 1, second
    after = check_product(repo, BRANCH)
    assert after == {"a": "tea", "b": "coffee"}, after
    print("2. 保存担当の修正を統合。開き直した両方のノートに元の内容が残っています。", file=sys.stderr)

    head = git(repo, "rev-parse", BRANCH)
    assert git(repo, "rev-parse", BRANCH + "^") == base
    for _ in range(3):
        last = tick()["summary"]
        assert last["attempts"] == 2 and last["merges"] == 1, last
        assert git(repo, "rev-parse", BRANCH) == head
    assert last["feedback_version"] == first["feedback_version"], last
    assert last["swarm_version"] > first["swarm_version"], last
    print("3. 探索と担当選択を更新。さらに3回巡回しても、同じ修正は発生しませんでした。", file=sys.stderr)

    # Introduce a *new* faulty commit without rewinding history. This branch
    # lives only in our newly created toy repo. Simulate an operator pause.
    regression = git(repo, "commit-tree", "main^{tree}", "-p", head, "-m", "Inject draft regression")
    git(repo, "update-ref", f"refs/heads/{BRANCH}", regression, head)
    pause = root / "control" / "pause"
    pause.touch()
    paused = tick()["summary"]
    assert paused["state"] == "paused" and paused["attempts"] == 2, paused
    assert git(repo, "rev-parse", BRANCH) == regression
    pause.unlink()
    outcome = tick()
    assert outcome["delivery"]["persona"] == "storage", outcome
    resumed = outcome["summary"]
    assert resumed["attempts"] == 3 and resumed["merges"] == 2, resumed
    assert resumed["swarm_version"] == last["swarm_version"], resumed
    assert git(repo, "rev-parse", BRANCH + "^") == regression
    assert check_product(repo, BRANCH) == after
    assert git(repo, "rev-parse", "main") == base and not git(repo, "status", "--porcelain")
    final = tick()["summary"]
    assert final["state"] == "idle" and final["pending"] == 0 and final["attempts"] == 3, final
    assert final["findings"] == 3 and final["merges"] == 2, final
    status = json.loads(subprocess.check_output([factory, "--db", db, "cycle-status"], timeout=10))
    assert status["summary"] == final
    print("4. 同じ不具合を再投入。管理者による一時停止中は変更なし。再開後は1試行で修正しました。", file=sys.stderr)
    print(json.dumps({
        "mode": "offline", "before": before, "after": after, "branch": BRANCH,
        "base": base, "head": git(repo, "rev-parse", BRANCH),
        "initial_attempts": second["attempts"],
        "recurrence_attempts": resumed["attempts"] - last["attempts"],
        "summary": final,
    }, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", type=Path, help="create and retain this new directory")
    parser.add_argument("--factory", type=Path, default=HERE.parents[1] / "target/debug/factory")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Python assertions must be enabled for this demo.")
    factory = args.factory.resolve()
    if not factory.is_file() or not factory.with_name("factory-monitor").is_file():
        parser.error("Run cargo build --locked to build factory and factory-monitor.")
    if args.keep:
        root = args.keep.resolve()
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        run(factory, root)
    else:
        with tempfile.TemporaryDirectory(prefix="factory-notes-") as temp:
            run(factory, Path(temp).resolve())


if __name__ == "__main__":
    main()
