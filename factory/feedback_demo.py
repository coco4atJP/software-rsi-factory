"""Loopback-only demo showing the integration contract; not a production HTTP gateway."""
import html
import json
import re
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .core import FIXTURES, connect
from .feedback import accept, load_manifest


def serve(path, port):
    if not 1 <= port <= 65535:
        raise ValueError("invalid demo port")
    origin = f"http://127.0.0.1:{port}"
    manifest = load_manifest(FIXTURES / "feedback.toml")
    script = (Path(__file__).resolve().parents[1] / "adapters" / "user-feedback.mjs").read_bytes()
    app = """import {mountFeedback} from '/feedback.mjs';
const {ports} = await (await fetch('/ports')).json();
for (const [port, spec] of Object.entries(ports)) {
  mountFeedback(document.getElementById(port), {
    port, reasons: spec.reasons, labels: {
      title: spec.label, reason: 'どこで困りましたか？', send: '送る',
      done: '報告を受け付けました。', retry: '届きませんでした。もう一度送れます。'
    },
    async submit(report) {
      const response = await fetch('/api/feedback', {method:'POST',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify(report)});
      if (!response.ok) throw new Error('feedback not accepted');
    }
  });
}
"""
    sections = "".join(
        f'<section><h2>{html.escape(spec["label"])}</h2><div id="{html.escape(name)}"></div></section>'
        for name, spec in manifest["ports"].items()
    )
    page = f"""<!doctype html><html lang="ja"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SoftwareFactory · サンプル製品</title>
<style>body{{max-width:40rem;margin:4rem auto;padding:0 1.2rem;background:#11191c;color:#ecf3ee;font:16px system-ui}}
section{{background:#202d31;border-radius:1rem;padding:.8rem 1.3rem;margin:1rem 0}}
select,button{{font:inherit;padding:.55rem;border-radius:.5rem}}button{{margin-left:.4rem}}</style>
<main><small>SOFTWAREFACTORY / EXAMPLE PRODUCT</small><h1>報告窓口のデモ</h1>
<p>選んだ項目だけを送ります。氏名・入力テキスト・操作履歴は送信しません。</p>
{sections}</main><script type="module" src="/app.mjs"></script></html>"""

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(4)

        def reply(self, code, kind, data):
            raw = data if isinstance(data, bytes) else data.encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; connect-src 'self'; "
                             "style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{port}":
                self.send_error(403)
                return
            routes = {"/": ("text/html", page), "/app.mjs": ("text/javascript", app),
                      "/feedback.mjs": ("text/javascript", script),
                      "/ports": ("application/json", json.dumps(manifest))}
            resource = routes.get(self.path)
            if resource is None:
                self.send_error(404)
            else:
                self.reply(200, *resource)

        def do_POST(self):
            if self.path != "/api/feedback":
                self.send_error(404)
                return
            if self.headers.get("Host") != f"127.0.0.1:{port}" or self.headers.get("Origin") != origin:
                self.send_error(403)
                return
            length = self.headers.get("Content-Length", "")
            if not re.fullmatch(r"[0-9]{1,4}", length) or not 1 <= int(length) <= 1024:
                self.send_error(413)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            try:
                payload = json.loads(self.rfile.read(int(length)))
                with closing(connect(path)) as db:
                    result = accept(db, manifest, payload)
            except (ValueError, RecursionError):
                self.reply(422, "application/json", '{"accepted":false}')
            except sqlite3.Error:
                self.reply(503, "application/json", '{"accepted":false}')
            else:
                self.reply(200, "application/json", json.dumps(result))

        def log_message(self, format, *args):
            pass

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        server.serve_forever()
