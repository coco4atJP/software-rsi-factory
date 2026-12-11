"""Human-only read view. Private loopback HTTP, no write endpoints."""
import html
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def snapshot(path):
    try:
        db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    except sqlite3.OperationalError:
        return {"heartbeat": None, "last_dream": None, "import_errors": 0, "issues": {}, "feedback_ports": {}, "events": []}
    with closing(db):
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        state = (db.execute("SELECT heartbeat,last_dream,import_errors FROM runtime_state WHERE id=1")
                 .fetchone() if "runtime_state" in tables else None)
        rows = db.execute(
            "SELECT at,run,event,details FROM swarm_board ORDER BY seq DESC LIMIT 25"
        ).fetchall() if "swarm_board" in tables else []
        issues = (dict(db.execute("SELECT state,COUNT(*) FROM factory_issues GROUP BY state"))
                  if "factory_issues" in tables else {})
        ports = (dict(db.execute("SELECT port,COUNT(*) FROM feedback_receipts "
                                 "GROUP BY port ORDER BY COUNT(*) DESC,port LIMIT 24"))
                 if "feedback_receipts" in tables else {})
        beat, dream, errors = state or (None, None, 0)
        return {"heartbeat": beat, "last_dream": dream, "import_errors": errors, "issues": issues, "feedback_ports": ports,
                "events": [{"at": at, "run": run, "event": event, "details": json.loads(details)}
                           for at, run, event, details in rows]}


def render(state, now):
    def clock(value):
        return datetime.fromtimestamp(value, timezone.utc).strftime("%m/%d %H:%M:%S UTC") if value else "未記録"
    beat = state["heartbeat"]
    status = "未起動" if beat is None else f"最終更新から {max(0, int(now - beat))} 秒"
    rows = "".join(
        "<tr>" + "".join("<td>" + html.escape(x) + "</td>" for x in (
            event["at"], event["run"], event["event"],
            " / ".join(str(event["details"][k]) for k in ("lane", "status", "verdict")
                       if k in event["details"]),
        )) + "</tr>" for event in state["events"]
    ) or '<tr><td colspan="4">イベントはまだありません</td></tr>'
    ports = " · ".join(f"{html.escape(name)} {count}" for name, count in state["feedback_ports"].items())
    return f"""<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="5">
<title>Software RSI Factory</title>
<style>:root{{color-scheme:dark;background:#111719;color:#e2efed;font:16px system-ui}}
main{{max-width:66rem;margin:8vh auto;padding:0 5vw}}h1{{font-size:clamp(1.8rem,5vw,3rem)}}
small{{color:#90d9c5;letter-spacing:.18em}}section{{display:flex;gap:1rem;flex-wrap:wrap}}
article{{background:#1b2629;padding:1rem 1.5rem;border-radius:1rem;flex:1;min-width:9rem}}
strong{{display:block;margin-top:.4rem}}.table{{overflow:auto}}table{{width:100%;border-collapse:collapse}}
td,th{{text-align:left;padding:.8rem;border-bottom:1px solid #314345}}td{{font: .85rem ui-monospace,monospace}}</style>
<main><small>FACTORY / OBSERVATORY</small><h1>Software RSI Factory</h1>
<section><article>常駐プロセス<strong>{status}</strong></article>
<article>Dreaming · 合成プローブ<strong>{clock(state["last_dream"])}</strong></article>
<article>ローカル Issue<strong>分類待ち {state["issues"].get("needs-triage", 0)} · 要調査 {state["issues"].get("investigate", 0)}</strong></article>
<article>読めなかったボード<strong>{state["import_errors"]}</strong></article></section>
<h2>窓口別の報告</h2><p>{ports or "報告はまだありません"}</p>
<h2>最近の実行イベント</h2><div class="table"><table><thead><tr>
<th>時刻 (UTC)</th><th>Run</th><th>イベント</th><th>詳細</th></tr></thead><tbody>{rows}</tbody></table></div></main></html>"""


def serve(path, port):
    if not 1 <= port <= 65535:
        raise ValueError("invalid dashboard port")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{port}":
                self.send_error(403)
                return
            if self.path not in ("/", "/api/status"):
                self.send_error(404)
                return
            try:
                state = snapshot(path)
            except sqlite3.Error:
                self.send_error(503, "Status temporarily unavailable")
                return
            if self.path == "/":
                kind, body = "text/html", render(state, time.time())
            else:
                kind, body = "application/json", json.dumps(state)
            raw = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        server.serve_forever()
