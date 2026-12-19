#!/usr/bin/env python3
"""既存製品またはサンプル 1 件をローカルの Factory に接続。設定・診断では推論しません。"""
import argparse
import fcntl
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
WORKERS = ROOT / "workers"
BIN = ROOT if (ROOT / "factory").is_file() else ROOT / "target/debug"
BRANCH = "factory/integration"
LOCAL = "http://127.0.0.1:18091/v1/chat/completions"
SYMPTOMS = ("request-timeout", "save-failed", "navigation-failed", "visual-mismatch", "slow-response")
sys.dont_write_bytecode = True
sys.path.insert(0, str(WORKERS))
import model_http  # noqa: E402


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    require(path.is_file(), f"設定ファイルが見つかりません　{path}")
    with path.open("rb") as f:
        return model_http.decode(model_http.read_bounded(f, 65536))


def write(path, data, executable=False):
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    with path.open("x", encoding="utf-8") as f:
        f.write(data)
    if executable:
        path.chmod(0o700)


def executable(path):
    require(path.is_file() and os.access(path, os.X_OK), f"実行ファイルを確認してください　{path}")


def git(repo, *args):
    env = dict(PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.allow=never",
         "-c", "user.name=Clock", "-c", "user.email=clock@example.invalid", *args],
        cwd=repo, env=env, timeout=15, stderr=subprocess.DEVNULL).decode().rstrip("\n")


def verify_scope(repo, paths, create):
    require(Path(git(repo, "rev-parse", "--show-toplevel")) == repo, "製品の Git ルートを指定してください")
    ref = "refs/heads/" + BRANCH
    info = git(repo, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)%00%(worktreepath)", ref)
    if info:
        fields = info.split("\0")
        require(len(fields) == 4 and fields[0] == ref and fields[2:] == ["", ""],
                f"{BRANCH} は別の作業ツリーでチェックアウトしないでください")
        revision = fields[1]
    else:
        require(create, f"統合ブランチ {BRANCH} がありません")
        revision = git(repo, "rev-parse", "--verify", "HEAD^{commit}")

    # Ask the built-in monitor about protected names. Do not touch the live control,
    # run a product check, contact a provider or issue a real authorization.
    with tempfile.TemporaryDirectory() as temp:
        query = dict(target="product", digest="0"*64, paths=paths, attempts=1, fixed=1, regressions=0)
        result = subprocess.run([BIN / "factory-monitor", "check", "--control", temp],
                                input=json.dumps(query).encode(), capture_output=True, timeout=10)
        require(result.returncode == 0 and json.loads(result.stdout)["status"] == "allow",
                "対象は重複のない製品ファイル 1〜64 件です。保護対象は docs/delivery.md を参照してください")
    total = 0
    for path in paths:
        require(not re.search(r"(^|/)(\.env($|\.)|id_rsa$|[^/]*\.(pem|key|p12)$)", path, re.I),
                "認証用ファイルは対象から外してください")
        spec = revision + ":" + path
        entry = git(repo, "ls-tree", revision, "--", path)
        require(entry.startswith(("100644 blob ", "100755 blob ")), f"コミット済みの通常ファイルが必要です　{path}")
        require(int(git(repo, "cat-file", "-s", spec)) <= 1 << 20, "対象ファイルが大きすぎます")
        data = git(repo, "cat-file", "blob", spec)
        require("\0" not in data, "UTF-8 テキストファイルを指定してください")
        total += len(json.dumps(data, ensure_ascii=False).encode()) + len(path)
    require(total < (1 << 20) - 8192, "対象の合計を 1 MiB 未満に絞ってください")
    return None if info else revision


def endpoint(url, model, key, repo, decision=False):
    require(url and model and model.strip(), "接続先 URL とモデル名を両方指定してください")
    parsed = urlsplit(url)
    if parsed.scheme == "http":
        try:
            local = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            local = False
        require(local, "HTTP には 127.0.0.1 などのループバック IP を使ってください")
    require(parsed.hostname and not parsed.username and not parsed.password and "@" not in parsed.netloc
            and not parsed.query and not parsed.fragment and not any(c.isspace() for c in url)
            and parsed.scheme in ("http", "https"),
            "HTTPS またはループバック IP の HTTP を指定してください。認証情報は URL に含められません")
    result = dict(url=url, model=model)
    if decision:
        require(parsed.path.endswith(("/systemone", "/decisions")), "Decision URL の末尾は /systemone または /decisions")
        result.update(dict(provider="gemini", auth="x-goog-api-key")
                      if parsed.path.endswith("/decisions") else dict(provider="liquid"))
    else:
        require(parsed.path.endswith("/chat/completions"), "チャット URL の末尾は /chat/completions")
    if key:
        path = Path(key).expanduser().absolute()
        require(not path.is_symlink() and path.is_file() and repo not in path.resolve().parents
                and not path.stat().st_mode & 0o077, "鍵は製品の外の通常ファイルに置き、chmod 600 を実行してください")
        result["key_file"] = str(path)
    return result


def wrapper(out, name, script, cfg, role=None, focus=None):
    command = [sys.executable, "-I" if script in ("grade_model.py", "browser_probe.py") else "-B", str(WORKERS / script), "--config", str(out / cfg)]
    if role:
        command += ["--role", role]
    if focus:
        command += ["--focus", focus]
    write(out / name, "#!/bin/sh\nexec " + shlex.join(command) + "\n", True)
    return name


def pi_setup(out, args, chat, route):
    node = shutil.which("node")
    require(node, "Pi には Node.js 22.19.0 以上が必要です")
    version = subprocess.check_output([node, "--version"], text=True, timeout=5).strip()
    require(tuple(map(int, version.lstrip("v").split("."))) >= (22, 19, 0), "Node.js 22.19.0 以上が必要です")
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}", args.model), "Pi のモデル名を確認してください")
    if args.install_pi:
        # Never run npm ci against an existing node_modules.
        install = out / "runtime"
        install.mkdir()
        for filename in ("package.json", "package-lock.json"):
            shutil.copyfile(ROOT / "runtime/pi" / filename, install / filename)
        subprocess.run(["npm", "--prefix", install, "ci", "--omit=dev", "--ignore-scripts",
                        "--no-audit", "--no-fund"], check=True, timeout=300)
        pi = install / "node_modules/.bin/pi"
    else:
        pi = Path(args.pi).expanduser().resolve(strict=True)
    executable(pi)
    provider = dict(baseUrl=chat["url"].removesuffix("/chat/completions"), api="openai-completions",
                    models=[dict(id=args.model, contextWindow=8192, maxTokens=1024)])
    cfg = dict(node=node, pi=str(pi), pi_agent_dir="pi-agent", model="local/" + args.model,
               routes={route: dict(paths=args.path, expected=args.expected)})
    if "key_file" in chat:
        cfg["key_file"] = chat["key_file"]
    else:
        provider["apiKey"] = "local"
    (out / "pi-agent").mkdir()
    write(out / "pi-agent/models.json", dict(providers=dict(local=provider)))
    write(out / "pi.json", cfg)
    return wrapper(out, "propose", "runtime_pi.py", "pi.json")


def connect(out, args, delivery, loop):
    repo = Path(delivery["repo"])
    route = f"{args.area}/{args.code}"
    chat = endpoint(args.url, args.model, args.key_file, repo)
    write(out / "chat.json", chat)
    adapter = dict(propose="chat.json", review="chat.json", expectations={route: args.expected})
    write(out / "adapter.json", adapter)
    delivery["reviewer"] = wrapper(out, "review", "delivery_model.py", "adapter.json", "review")
    if args.pi or args.install_pi:
        delivery["worker"] = pi_setup(out, args, chat, route)
    else:
        delivery["worker"] = wrapper(out, "propose", "delivery_model.py", "adapter.json", "propose")
    require(len(args.peer_model) <= 3, "追加の並列提案者は最大 3 件です")
    for i, peer in enumerate(args.peer_model, 1):
        name = f"peer{i}"
        write(out / f"{name}.json", endpoint(args.url, peer, args.key_file, repo))
        config = f"adapter-{name}.json"
        write(out / config, {**adapter, "propose": f"{name}.json"})
        focus = ("boundary", "compatibility", "invariant")[i - 1]
        worker = wrapper(out, f"propose-{name}", "resident_model.py", config, focus=focus)
        delivery.setdefault("swarm", []).append(dict(id=name, worker=worker, resident=True))

    if args.decision_url:
        decision = endpoint(args.decision_url, args.decision_model, args.decision_key_file, repo, True)
        write(out / "decision.json", decision)
        # A separate provider never inherits the primary provider's credentials.
        if args.audit_url:
            audit = endpoint(args.audit_url, args.audit_model, args.audit_key_file, repo)
        else:
            require(not args.audit_key_file, "--audit-key-file には --audit-url が必要です")
            audit = endpoint(args.url, args.audit_model or args.model, args.key_file, repo)
        write(out / "audit.json", audit)
        delivery["grading"] = {
            "decision": wrapper(out, "grade-decision", "grade_model.py", "decision.json", "decision"),
            "fallback": wrapper(out, "grade-fallback", "grade_model.py", "audit.json", "fallback"),
        }
        if args.symptom:
            write(out / "signals.toml", f'[[signal]]\narea="{args.area}"\ncode="{args.code}"\nsymptom="{args.symptom}"\n')
            loop["triage"] = dict(worker=str(WORKERS / "issue_decision_model.py"), config="decision.json",
                                  signal_map="signals.toml")
    else:
        require(not any((args.decision_model, args.decision_key_file, args.audit_url, args.audit_model,
                         args.audit_key_file, args.symptom)), "等級判定には --decision-url と --decision-model が必要です")


def example(out, args):
    require(not any((args.check, args.expected, args.path)), "サンプルには専用の検証と対象があります")
    repo = out / "clock"
    (repo / "src").mkdir(parents=True)
    write(repo / "src/time.py", "def minutes(h):\n    return h * 100\n")
    git(repo, "init", "--quiet", "-b", "main", "--template=")
    git(repo, "add", "src/time.py")
    git(repo, "commit", "-q", "-m", "Clock example")
    args.repo, args.path, args.check = repo, ["src/time.py"], out / "check"
    args.product, args.area, args.code = "clock", "clock", "unit"
    args.expected = ("In src/time.py, the minutes(h) function must convert hours to minutes. "
                     "Support fractional hours. Use the exact path src/time.py and the exact source including indentation.")
    # Compare ASTs without executing generated source on the operator's machine.
    write(args.check, """#!/usr/bin/env python3
import ast, json, sys
from pathlib import Path
json.load(sys.stdin)
try:
    tree = ast.dump(ast.parse(Path("src/time.py").read_text()))
except SyntaxError:
    sys.exit(1)
allowed = [ast.dump(ast.parse("def minutes(h): return " + expr))
           for expr in ("h * 60", "60 * h", "h * 60.0", "60.0 * h")]
sys.exit(0 if tree in allowed else 1)
""", True)
    write(out / "clock.jsonl", '{"event_id":"clock-1","source":"human","area":"clock","code":"unit"}\n')


def browser_example(out, args):
    require(not any((args.check, args.path, args.expected, args.browser_entry, args.browser_config)),
            "画面サンプルの対象と検証条件は指定済みです")
    ux = args.example == "usability"
    repo = out / "notes"
    repo.mkdir()
    write(repo / "index.html", """<!doctype html>
<html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Desk notes</title>
<link rel="stylesheet" href="base.css">
<link rel="stylesheet" href="style.css">
<main><h1>Desk notes</h1>
<label for="draft">下書き</label>
<textarea id="draft" rows="5" placeholder="メモをここに入力"></textarea>
<button id="save">保存</button> <output id="notice"></output>
</main>
<script src="notes.js"></script>
<script src="app.js"></script></html>
""")
    write(repo / "notes.js", "const saveKey = 'draft';\n" if ux else "const saveKey = 'drfat';\n")
    write(repo / "app.js", """const draft = document.querySelector('#draft');
draft.value = localStorage.getItem('draft') || '';
document.querySelector('#save').onclick = () => {
  localStorage.setItem(saveKey, draft.value);
  document.querySelector('#notice').textContent = '保存しました';
};
""")
    write(repo / "base.css", """body { background: #faf8f3; color: #242944; font: 16px system-ui; }
main { max-width: 36rem; margin: 9vh auto; padding: 2rem; }
textarea { display: block; width: 100%; font: inherit; padding: 1rem; margin: 1rem 0; box-sizing: border-box; }
button { background: #2c467f; color: white; padding: 0; border: 0; border-radius: 4px; }
""")
    size = 20 if ux else 56
    write(repo / "style.css", f"#save {{ width: {size}px; height: {size}px; }}\n")
    git(repo, "init", "--quiet", "-b", "main", "--template=")
    git(repo, "add", "index.html", "notes.js", "app.js", "base.css", "style.css")
    git(repo, "commit", "-q", "-m", "Desk notes")
    args.repo, args.area, args.product = repo, "editor", "notes"
    args.code, args.path = ("small-target", ["style.css"]) if ux else ("draft-lost", ["notes.js"])
    args.expected = ("In style.css make the #save button at least 44px wide and 44px high. "
                     "Keep the element, its styling and the draft save behavior." if ux else
                     "In notes.js persist the draft using the same localStorage key 'draft' for both "
                     "saving and reading. After saving and reloading, the exact original text must remain.")
    args.browser_entry = "index.html"
    options = dict(invariant=dict(after="#save", selector="#draft", value="Factory QA"), reload=True, maxSteps=6)
    if ux:
        options["usability"] = dict(minTarget=44)
    return options


def browser_binary(node, requested):
    if requested:
        return Path(requested).expanduser().resolve(strict=True)
    # Workers run with an empty HOME. Resolve Playwright's actual installation
    # once, including CI installations that only contain the headless shell.
    location = subprocess.check_output([node, "-p", "require('playwright').chromium.executablePath()"],
                                       cwd=ROOT / "tester", text=True, timeout=8).strip()
    chrome = Path(location)
    if chrome.is_file():
        return chrome.resolve()
    for ancestor in chrome.parents:
        version = re.fullmatch("chromium-([0-9]+)", ancestor.name)
        if version:
            shell = ancestor.parent / ("chromium_headless_shell-" + version[1])
            for name in ("chrome-headless-shell", "headless_shell"):
                for path in shell.glob("*/" + name):
                    if path.is_file():
                        return path.resolve()
    raise ValueError("Chromium を --chrome で指定するか tester/node_modules/.bin/playwright install chromium を実行してください")


def dexter_endpoint(url):
    target = urlsplit(url)
    require(bool(re.fullmatch(r"ws://(?:[0-9.]+|\[::1\]):[1-9][0-9]{0,4}/ws", url))
            and target.hostname and ipaddress.ip_address(target.hostname).is_loopback
            and target.port, "Dexter にはループバック IP の ws://127.0.0.1:8765/ws 形式を使ってください")
    return url


def browser_setup(out, args, options):
    require(not args.check, "ブラウザ検証と --check は併用できません")
    node = shutil.which("node")
    require(node and (ROOT / "tester/node_modules/playwright/index.mjs").is_file(),
            "Node.js と npm ci --prefix tester --ignore-scripts が必要です")
    require(isinstance(options, dict) and "chrome" not in options and "dexter" not in options,
            "実行ファイルと Dexter の接続先は --chrome と --dexter でのみ指定できます")
    require(options.get("entry", args.browser_entry) == args.browser_entry, "ブラウザの入口が一致しません")
    chrome = browser_binary(node, args.chrome)
    options.update(entry=args.browser_entry, chrome=str(chrome))
    if args.dexter:
        options["dexter"] = dexter_endpoint(args.dexter)
    write(out / "browser.json", dict(node=str(Path(node).resolve()), options=options,
                                      repo=str(args.repo), area=args.area, code=args.code))
    (out / "browser-traces").mkdir(mode=0o700)
    for role in ("probe", "check", "inspect"):
        wrapper(out, "browser-" + role, "browser_probe.py", "browser.json", role)
    args.check = out / "browser-check"


def browser_doctor(out, repo, route, loop, revision):
    spec = load(out / "browser.json")
    probe, = loop["probes"]
    require(spec["repo"] == str(repo) and probe["browser"] and probe["worker"] == "browser-probe"
            and probe["id"] == "browser" and all(spec[k] == route[k] == probe[k] for k in ("area", "code")),
            "ブラウザの作業ルートと製品が一致しません")
    options = spec["options"]
    traces = out / "browser-traces"
    require(traces.is_dir() and not traces.is_symlink() and not traces.stat().st_mode & 0o077,
            "browser-traces の権限は 700 にしてください")
    for path in (Path(spec["node"]), Path(options["chrome"])):
        executable(path)
        require(path.is_absolute() and repo not in path.resolve().parents,
                "製品の外の Node.js と Chromium を指定してください")
    for role in ("probe", "check", "inspect"):
        executable(out / ("browser-" + role))
    if "dexter" in options:
        dexter_endpoint(options["dexter"])
        require((ROOT / "tester/dexter.mjs").is_file(), "Dexter アダプターが必要です")
    with tempfile.TemporaryDirectory() as temp:
        config = Path(temp).resolve() / "options.json"
        write(config, options)
        result = subprocess.run([spec["node"], ROOT / "tester/explorer.mjs", "--validate", "--config", config],
                                cwd=temp, env={"PATH": os.environ["PATH"], "HOME": temp},
                                capture_output=True, timeout=10)
        require(result.returncode == 0, "ブラウザ探索の設定と tester の Playwright を確認してください")
    entry = options["entry"]
    tracked = git(repo, "ls-tree", revision or BRANCH, "--", entry)
    require(tracked.startswith(("100644 blob ", "100755 blob ")),
            "ブラウザの入口にはコミット済みの HTML が必要です")
    print(f"  Chromium で {entry} を探索　{shlex.quote(str(out / 'run'))} browse")
    if "dexter" in options:
        print("  Dexter に画面と対象名を送りクリック位置を推定　" + options["dexter"])


def commands(out):
    cmd = shlex.join([str(BIN / "factory"), "--db", str(out / "factory.sqlite3")])
    cfg = shlex.quote(str(out / "loop.json"))
    actions = dict(dashboard="dashboard --cycle-config " + cfg, once="cycle --once --config " + cfg,
                   cycle="cycle --config " + cfg, status="cycle-status")
    if (out / "clock.jsonl").is_file():
        actions["report"] = "collect < " + shlex.quote(str(out / "clock.jsonl"))
    choices = "".join(f"  {name}) exec {cmd} {opts} ;;\n" for name, opts in actions.items())
    if (out / "browser.json").is_file():
        choices += f'  browse) exec {shlex.quote(str(out / "browser-inspect"))} ;;\n'
        actions["browse"] = None
    launcher = shlex.join([sys.executable, str(Path(__file__).resolve()), "supervised", str(out)])
    choices += f'  supervised) shift; exec {launcher} "$@" ;;\n'
    write(out / "run", '#!/bin/sh\nset -eu\numask 077\ncase "${1:-}" in\n' + choices +
          '  *) echo "run supervised|' + "|".join(actions) + '" >&2; exit 2 ;;\nesac\n', True)



def stop_children(children, permit):
    """Stop every supervisor-owned session, even if another already exited."""
    failures = []
    try:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for child in reversed(list(children.values())):
                # Reap an exited leader before escalation. On macOS killpg
                # can report EPERM for a group with only a zombie left.
                child.poll()
                try:
                    os.killpg(child.pid, sig)
                except ProcessLookupError:
                    pass
                except PermissionError as error:
                    if child.poll() is None:
                        failures.append(error)
                except OSError as error:
                    failures.append(error)
            if sig == signal.SIGTERM:
                time.sleep(0.5)
        for child in children.values():
            try:
                child.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired) as error:
                failures.append(error)
    finally:
        # Remove the lease after the monitor has stopped writing it.
        permit.unlink(missing_ok=True)
    if failures:
        raise failures[0]


def supervised(out, port):
    """Run all four local processes. Never reuse a lease across starts."""
    require(0 < port <= 65535, "ポートは 1〜65535 です")
    for name in ("factory", "factory-monitor", "factory-auditor"):
        executable(BIN / name)
    db = out / "factory.sqlite3"
    cfg = load(out / "loop.json")
    require(db.is_file() and "watch" not in cfg, "初期化済みのローカル設定を指定してください")
    control = out / cfg["control"]
    state = out / "supervisor"
    state.mkdir(exist_ok=True)
    require(not state.is_symlink() and state.is_dir(), "監視用の通常ディレクトリが必要です")
    beat, permit, audit = (state / name for name in ("heartbeat.json", "permit.json", "audit.json"))
    cli = [BIN / "factory", "--db", db]
    children = {}
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    def launch(name, args):
        children[name] = subprocess.Popen(args, start_new_session=True, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL)
        print(f"{name} pid={children[name].pid}", flush=True)

    def alive():
        if stopping:
            raise KeyboardInterrupt
        for name, process in children.items():
            require(process.poll() is None, f"{name} が停止したため全プロセスを終了します")

    def wait_for(test, stage):
        deadline = time.monotonic() + 10
        while True:
            alive()
            if test():
                return
            require(time.monotonic() < deadline, stage + " の起動を確認できません")
            time.sleep(0.1)

    def ready():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.4)
        try:
            conn.request("GET", "/api/operator-requests")
            reply = conn.getresponse()
            return reply.status == 200 and json.loads(reply.read()).get("ready")
        except (OSError, http.client.HTTPException):
            return False
        finally:
            conn.close()

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    with (state / "supervised.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise ValueError("この設定の監視付き運転はすでに起動しています") from e
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", port))
        # Keep audit.json.halt and audit.json.baseline across every restart.
        for path in (beat, permit, audit):
            path.unlink(missing_ok=True)
        cfg["watch"] = dict(heartbeat=str(beat), permit=str(permit))
        # Keep relative paths anchored beside the original loop.json.
        with tempfile.NamedTemporaryFile(dir=out, prefix=".supervised-", mode="w") as loop:
            json.dump(cfg, loop)
            loop.flush()
            try:
                launch("dashboard", [*cli, "dashboard", "--cycle-config", loop.name, "--port", str(port)])
                wait_for(ready, "ダッシュボード")
                launch("cycle", [*cli, "cycle", "--config", loop.name, "--require-watch", "--poll-seconds", "2"])
                wait_for(lambda: beat.is_file() and load(beat)["point"] == "idle", "巡回")
                launch("auditor", [BIN / "factory-auditor", "--db", db, "--control", control,
                                   "--permit", audit, "--interval", "15"])
                wait_for(audit.is_file, "監査")
                launch("monitor", [BIN / "factory-monitor", "watch", "--control", control, "--heartbeat", beat,
                                   "--permit", permit, "--audit-permit", audit, "--poll", "1", "--max-age", "300"])
                wait_for(permit.is_file, "監視")
                print(f"http://127.0.0.1:{port}/  監視 {load(permit)['status']}  Ctrl+C で終了", flush=True)
                while True:
                    alive()
                    time.sleep(0.2)
            except KeyboardInterrupt:
                pass
            finally:
                stop_children(children, permit)


def doctor(out, create=False):
    for name in ("factory", "factory-monitor", "factory-auditor"):
        require(os.access(BIN / name, os.X_OK), "先に cargo build --locked を実行してください")
    loop, delivery = load(out / "loop.json"), load(out / "delivery.json")
    route, = loop["routes"]
    repo = Path(delivery["repo"]).resolve(strict=True)
    check = Path(delivery["check"]).resolve(strict=True)
    require(repo != out and repo not in out.parents and repo not in check.parents,
            "検証プログラムと設定先は製品リポジトリの外に置いてください")
    require(loop["product"] == delivery["product"] and route["delivery"] == "delivery.json"
            and delivery["branch"] == BRANCH and (out / loop["control"]).is_dir(), "製品・統合先・制御設定を確認してください")
    executable(check)
    for name in ["run", delivery["worker"], delivery["reviewer"], *delivery.get("grading", {}).values(),
                 *(peer["worker"] for peer in delivery.get("swarm", []))]:
        executable(out / name)
    required = ["delivery_model.py", "model_http.py"]
    if "grading" in delivery:
        required.extend(["grade_model.py", "issue_decision_model.py"])
    if "swarm" in delivery:
        required.append("resident_model.py")
    if delivery.get("browser"):
        required.append("browser_probe.py")
    uses_pi = (out / "pi-agent").exists() or (out / "pi.json").exists()
    if uses_pi:
        required.extend(["runtime_pi.py", "pi_harness.py", "pi_architecture.py", "pi_evolution.py"])
    for name in required:
        require((WORKERS / name).is_file(), f"{name} が見つかりません")
    models = ["chat"] + [peer["id"] for peer in delivery.get("swarm", [])]
    if "grading" in delivery:
        models.extend(["decision", "audit"])
    for name in models:
        config = out / f"{name}.json"
        try:
            item = load(config)
            key = config.parent / item["key_file"] if "key_file" in item else None
            spec = endpoint(item["url"], item["model"], key, repo, name == "decision")
            os.environ["FACTORY_MODEL_CONFIG"] = str(config)
            url, _, model, provider = model_http.config()
            require(provider == spec.get("provider"), "provider")
        except (OSError, TypeError, ValueError, KeyError) as e:
            raise ValueError(f"{name}.json の URL、モデル名、鍵ファイル（chmod 600）を確認してください") from e
        print(f"  {name}  {model} @ {urlsplit(url).hostname}")
    if uses_pi:
        pi = load(out / "pi.json")
        for key in ("node", "pi"):
            executable(Path(pi[key]))
        catalog = load(out / pi["pi_agent_dir"] / "models.json")["providers"]["local"]
        chat = load(out / "chat.json")
        require(catalog["api"] == "openai-completions"
                and not (out / pi["pi_agent_dir"] / "models.json").is_symlink()
                and repo not in Path(pi["pi"]).resolve().parents
                and pi["model"] == "local/" + catalog["models"][0]["id"] == "local/" + chat["model"]
                and chat["url"] == catalog["baseUrl"] + "/chat/completions"
                and pi["routes"][route["area"] + "/" + route["code"]]["paths"] == delivery["paths"]
                and pi.get("key_file") == chat.get("key_file"), "Pi のモデル、接続先、対象ファイルを確認してください")
        print("  Pi 経由で提案、Chat Completions でレビュー")
        if "harness" in pi:
            print("  Pi ハーネスの現在の版　" + pi["harness"]["active"])
    for name in ["adapter"] + ["adapter-" + p["id"] for p in delivery.get("swarm", [])]:
        adapter = load(out / f"{name}.json")
        require(adapter["expectations"][route["area"] + "/" + route["code"]].strip()
                and (out / adapter["propose"]).is_file() and (out / adapter["review"]).is_file(),
                "作業仕様・モデル設定が見つかりません")
    if "triage" in loop:
        executable(Path(loop["triage"]["worker"]))
        require((out / loop["triage"]["signal_map"]).is_file(), "分類設定がありません")
    revision = verify_scope(repo, delivery["paths"], create)
    if delivery.get("browser"):
        require(check == out / "browser-check", "ブラウザの独立検証設定を確認してください")
        browser_doctor(out, repo, route, loop, revision)
    if create:
        # Bind the empty DB to its product before the first dashboard request.
        # Board listing never dispatches a job or calls a model.
        subprocess.run([BIN / "factory", "--db", out / "factory.sqlite3", "board",
                        "--config", out / "loop.json", "list"], check=True,
                       stdout=subprocess.DEVNULL, timeout=10)
    if revision:
        # Atomic create only. Never reset an existing branch or change HEAD.
        git(repo, "update-ref", "--no-deref", "refs/heads/" + BRANCH, revision, "0" * len(revision))
    if "grading" in delivery:
        chat, audit = load(out / "chat.json"), load(out / "audit.json")
        if audit == chat:
            print("  判定不能時の監査は開発モデル・接続先・認証設定を再利用します")
        elif chat.get("key_file") and audit.get("key_file") == chat["key_file"]:
            print("  判定不能時の監査は開発用の鍵ファイルを共有します")
    print(f"設定 OK　{loop['product']} / {route['area']} / {route['code']} → {repo} ({BRANCH})")
    print("オフライン診断です。モデル通信、製品テスト、常駐監視の稼働は未確認です。")
    run = shlex.quote(str(out / "run"))
    print(f"監査・監視・巡回・画面をまとめて起動（推論あり）　{run} supervised")
    print(f"操作画面　{run} dashboard    http://127.0.0.1:8787/")
    if (out / "clock.jsonl").is_file():
        print(f"サンプル報告を登録　{run} report")
    print(f"1 回巡回（推論あり）　{run} once\n状態確認　{run} status")
    if uses_pi:
        harness = shlex.join([sys.executable, str(ROOT / "scripts/harness-rsi.py"), "--config", str(out / "pi.json")])
        if "harness" not in pi:
            print(f"固定版 Pi の観測を開始（任意・初回のみ）　{harness} init --state {shlex.quote(str(out / 'harness'))}")
        print(f"Pi の改善状況　{harness} status")
        grant = out / "graph-grant"
        if not grant.exists():
            print(f"構造変更の自動採用を許可（任意・提案ごとに追加推論最大 2 回）　"
                  f"{harness} grant --out {shlex.quote(str(grant))} --max-extra-turns 2")
        print(f"許可後に別端末で再設計を常駐　{harness} evolve --grant {shlex.quote(str(grant))} --watch")


def wizard(args):
    def ask(label, default=""):
        return input(label + (f" [{default}]" if default else "") + " > ").strip() or default

    print("製品ファイルと差分は実行時にモデルに送ります。鍵は値を貼らずファイルの場所を指定してください。")
    print("設定時に製品の factory/integration を作成または再利用します。作業ツリーは切り替えません。")
    args.repo = ask("既存製品の Git ルート（空欄は時計、browser は画面探索、usability は使いやすさの改善）")
    if args.repo in ("browser", "usability"):
        args.example, args.repo = args.repo, None
    elif not args.repo:
        args.example = "clock"
    else:
        args.product = ask("製品 ID", args.product)
        args.area = ask("対象領域 ID", args.area)
        args.code = ask("症状 ID", args.code)
        args.path = ask("対象ファイル（製品ルートから、複数は空白区切り）").split()
        args.expected = ask("期待する動作")
        args.check = ask("製品の外にある検証プログラムのパス（静的 Web 画面の自動探索は browser）")
        if args.check == "browser":
            args.check = None
            args.browser_entry = ask("入口 HTML", "index.html")
            args.browser_config = ask("画面の検証条件ファイル（任意）")
    if args.browser_entry or args.example in ("browser", "usability"):
        args.chrome = ask("Chromium のパス（空欄なら Playwright から検出）")
        args.dexter = ask("Dexter のローカル WebSocket URL（任意）")
    args.out = ask("新しい設定ディレクトリ", "../" + (args.example or "product") + "-factory")
    args.url = ask("Chat Completions URL", args.url)
    args.model = ask("モデル名", "local-coder")
    args.key_file = ask("鍵ファイル（認証不要なら空欄）")
    args.peer_model = ask("同じ接続先の並列提案モデル名（任意、最大 3 件、空白区切り）").split()
    args.pi = ask("Pi 実行ファイル（空欄なら通常 API、install で固定版を npm から取得）")
    if args.pi == "install":
        args.pi, args.install_pi = None, True
    args.decision_url = ask("等級用 Decision URL（空欄ならモデルによる等級判定なし）")
    if args.decision_url:
        args.decision_model = ask("Decision モデル名")
        args.decision_key_file = ask("Decision 鍵ファイル（任意）")
        args.audit_url = ask("判定不能時の監査 Chat URL（空欄なら開発用 URL・鍵を共有）")
        args.audit_model = ask("監査モデル名", args.model)
        if args.audit_url:
            args.audit_key_file = ask("監査用鍵ファイル（任意）")
        args.symptom = ask("受付の分類にも使う場合のみ " + "/".join(SYMPTOMS))
        require(not args.symptom or args.symptom in SYMPTOMS, "症状の分類が不正です")


def init(args):
    require(args.out and (args.example or args.repo), "--out と、--repo または --example が必要です")
    path = Path(args.out).expanduser()
    require(not path.exists() and not path.is_symlink(), "設定先は未作成のディレクトリを指定してください")
    out = path.resolve()
    if args.repo:
        args.repo = Path(args.repo).expanduser().resolve(strict=True)
        require(args.repo not in out.parents and args.repo != out, "設定先は製品リポジトリの外に置いてください")
    out.mkdir(mode=0o700, parents=True)
    try:
        if args.example in ("browser", "usability"):
            options = browser_example(out, args)
        elif args.example:
            require(not args.browser_entry, "時計サンプルはブラウザ探索に対応していません")
            example(out, args)
        elif args.browser_entry:
            options = load(Path(args.browser_config).expanduser()) if args.browser_config else {}
        if args.browser_entry:
            browser_setup(out, args, options)
        else:
            require(not any((args.chrome, args.browser_config, args.dexter)),
                    "ブラウザの設定には --browser-entry が必要です")
        require(args.path and args.expected and args.expected.strip() and len(args.expected) <= 4096 and args.check,
                "--path、--expected と、--check または --browser-entry を指定してください")
        require(all(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", s) for s in (args.product, args.area, args.code)),
                "ID は英小文字・数字で始まる 1〜64 文字（- と _ も可）です")
        (out / "control").mkdir()
        route = dict(area=args.area, code=args.code, delivery="delivery.json", personas=["backend", "storage"])
        loop = dict(product=args.product, control="control", routes=[route])
        delivery = dict(product=args.product, repo=str(args.repo), branch=BRANCH, paths=args.path,
                        check=str(Path(args.check).expanduser().resolve(strict=True)), timeout_secs=60)
        if args.browser_entry:
            route["personas"] = ["frontend", "accessibility" if "usability" in options else "storage"]
            delivery.update(browser=True, timeout_secs=240 if args.dexter else 120)
            loop["probes"] = [dict(id="browser", area=args.area, code=args.code, browser=True, worker="browser-probe")]
        connect(out, args, delivery, loop)
        write(out / "delivery.json", delivery)
        write(out / "loop.json", loop)
        commands(out)
        doctor(out, create=True)
    except BaseException:
        # Only a newly created private directory belongs to this invocation.
        shutil.rmtree(out)
        raise


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="設定と統合先をオフラインで点検").add_argument("directory")
    group = sub.add_parser("supervised", help="監査・監視・巡回・画面をローカルで起動")
    group.add_argument("directory")
    group.add_argument("--port", type=int, default=8787)
    new = sub.add_parser("init", help="引数なしで対話式、フラグで一括生成", allow_abbrev=False,
                         description="引数を省くと対話式です。初期化時に推論は行いません。",
                         epilog="例　python3 scripts/setup-factory.py init --example clock --out ../clock-factory --model local-coder")
    source = new.add_mutually_exclusive_group()
    source.add_argument("--example", choices=["clock", "browser", "usability"], help="時計・ノート保存・小さな操作対象のサンプル製品を作成")
    source.add_argument("--repo", help="既存製品の Git ルート")
    new.add_argument("--out", help="新しい設定ディレクトリ")
    new.add_argument("--product", default="product", help="製品 ID（既定 product）")
    new.add_argument("--area", default="app", help="作業領域 ID（既定 app）")
    new.add_argument("--code", default="bug", help="症状 ID（既定 bug）")
    new.add_argument("--path", action="append", help="編集を許す既存ファイル。複数回指定可能")
    new.add_argument("--expected", help="期待する動作")
    checks = new.add_mutually_exclusive_group()
    checks.add_argument("--check", help="独立した検証プログラムへのパス")
    checks.add_argument("--browser-entry", help="画面を操作して探索・再検証する入口 HTML（製品ルートから）")
    new.add_argument("--browser-config", help="ブラウザ検証条件の JSON ファイル")
    new.add_argument("--chrome", help="Chromium 実行ファイルのパス")
    new.add_argument("--dexter", help="Dexter の WebSocket URL（ループバック IP のみ）")
    new.add_argument("--url", default=LOCAL, help="Chat Completions URL（既定 %(default)s）")
    new.add_argument("--model", help="開発モデル名（必須）")
    new.add_argument("--key-file", help="開発用の鍵ファイル（任意）")
    new.add_argument("--peer-model", action="append", default=[], help="同じ接続先の並列提案モデル。最大 3 回指定可能")
    pi = new.add_mutually_exclusive_group()
    pi.add_argument("--pi", help="Pi 実行ファイル")
    pi.add_argument("--install-pi", action="store_true", help="固定版 Pi を新しい設定先へ npm で導入")
    new.add_argument("--decision-url", help="等級判定用 /systemone または /decisions の URL")
    new.add_argument("--decision-model", help="等級判定のモデル名")
    new.add_argument("--decision-key-file", help="等級判定用の鍵ファイル")
    new.add_argument("--audit-url", help="判定不能時の監査用 Chat URL（既定は開発用 URL と鍵を共有）")
    new.add_argument("--audit-model", help="判定不能時の監査モデル名")
    new.add_argument("--audit-key-file", help="監査先を別途指定した場合の鍵ファイル")
    new.add_argument("--symptom", choices=SYMPTOMS, help="受付でも Decision モデルを使用")
    args = p.parse_args()
    try:
        if args.command == "supervised":
            supervised(Path(args.directory).expanduser().resolve(strict=True), args.port)
        elif args.command == "doctor":
            doctor(Path(args.directory).expanduser().resolve(strict=True))
        else:
            if len(sys.argv) == 2:
                wizard(args)
            init(args)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, EOFError) as e:
        p.exit(1, f"設定を確認してください　{e}\n")
    except subprocess.SubprocessError as e:
        p.exit(1, f"実行エラー　{e.cmd[0]}。Git のコミット・対象パス、ビルドやインストール状態を確認してください。\n")


if __name__ == "__main__":
    main()
