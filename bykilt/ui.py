"""ブラウザで使う小さな画面。標準ライブラリだけで動く。

bykilt ui で起動し、アクションを選んでパラメータを入れて実行する。
"""

from __future__ import annotations

import html
import mimetypes
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from bykilt.actions import ActionError, find, load

_LOCK = threading.Lock()  # 同時に1つだけ実行する

STYLE = """
:root{--bg:#fafafa;--fg:#1d1d1f;--muted:#6e6e73;--card:#fff;--line:#d2d2d7;--accent:#0a66c2;--ok:#1a7f37;--ng:#c62828}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#f2f2f7;--muted:#a1a1a6;--card:#232326;--line:#3a3a3c;--accent:#5aa2ff;--ok:#4ac26b;--ng:#ff6b6b}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 system-ui,sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 16px}
h1{font-size:22px;margin:0 0 4px}p.sub{color:var(--muted);margin:0 0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:0 0 12px}
.card h2{font-size:16px;margin:0}.meta{color:var(--muted);font-size:13px}
form{display:flex;flex-wrap:wrap;gap:8px;align-items:end;margin-top:10px}
label{display:flex;flex-direction:column;font-size:13px;color:var(--muted)}
input[type=text]{padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);min-width:180px}
button{padding:7px 14px;border:0;border-radius:6px;background:var(--accent);color:#fff;font-weight:600;cursor:pointer}
.ok{color:var(--ok)}.ng{color:var(--ng)}pre{white-space:pre-wrap;overflow-x:auto;font-size:13px}
a{color:var(--accent)}img{max-width:100%;border:1px solid var(--line);border-radius:6px}
"""


def _page(title: str, body: str) -> bytes:
    return (
        f"<!doctype html><html lang=ja><head><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{html.escape(title)}</title>"
        f"<style>{STYLE}</style></head><body><main>{body}</main></body></html>"
    ).encode("utf-8")


def make_handler(llms: Path, artifacts: Path, headed: bool):
    root = llms.resolve().parent

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # 端末を静かに保つ
            pass

        def _send(self, body: bytes, status: int = 200, ctype: str = "text/html; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                return self._send(self._index())
            if url.path.startswith("/files/"):
                return self._file(unquote(url.path[len("/files/"):]))
            self._send(_page("Not found", "<p>見つかりません</p>"), 404)

        def do_POST(self):
            url = urlparse(self.path)
            if not url.path.startswith("/run/"):
                return self._send(_page("Not found", "<p>見つかりません</p>"), 404)
            name = unquote(url.path[len("/run/"):])
            length = int(self.headers.get("Content-Length") or 0)
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode("utf-8")).items() if v and v[0] != ""}
            from bykilt.runner import run

            try:
                action = find(load(llms), name)
            except ActionError as e:
                return self._send(_page("エラー", f"<p class=ng>{html.escape(str(e))}</p><p><a href='/'>戻る</a></p>"), 400)
            with _LOCK:
                result = run(action, form, root=root, artifacts=artifacts, headless=not headed)
            self._send(self._result(result))

        def _index(self) -> bytes:
            try:
                actions = load(llms)
            except (ActionError, OSError) as e:
                return _page("2bykilt", f"<h1>2bykilt</h1><p class=ng>{html.escape(str(e))}</p>")
            cards = []
            for a in actions:
                fields = "".join(
                    f"<label>{html.escape(p.name)}{' *' if p.required else ''}"
                    f"<input type=text name='{html.escape(p.name)}' placeholder='{html.escape(p.default or p.description)}'"
                    f"{' required' if p.required else ''}></label>"
                    for p in a.params
                )
                cards.append(
                    f"<div class=card><h2>{html.escape(a.name)}</h2>"
                    f"<div class=meta>{html.escape(a.type)}{' · ' + html.escape(a.description) if a.description else ''}</div>"
                    f"<form method=post action='/run/{quote(a.name)}'>{fields}<button>実行</button></form></div>"
                )
            return _page(
                "2bykilt",
                f"<h1>2bykilt</h1><p class=sub>{html.escape(str(llms))} のアクション {len(actions)} 件。"
                f"実行すると Chromium が動き、結果は {html.escape(str(artifacts))}/runs に残ります。</p>" + "".join(cards),
            )

        def _result(self, result: dict) -> bytes:
            status = "<span class=ok>成功</span>" if result["ok"] else "<span class=ng>失敗</span>"
            parts = [f"<h1>{html.escape(result['action'])}: {status}</h1><p class=sub>{result['seconds']} 秒</p>"]
            if not result["ok"]:
                parts.append(f"<div class=card><pre>{html.escape(result.get('error', ''))}</pre></div>")
            for out in result.get("outputs", []):
                link = "/files/" + quote(out)
                parts.append(f"<div class=card><a href='{link}'>{html.escape(Path(out).name)}</a>")
                if out.endswith(".png"):
                    parts.append(f"<p><img src='{link}' alt=''></p>")
                elif out.endswith((".json", ".log")):
                    text = Path(out).read_text(encoding="utf-8", errors="replace")[:5000]
                    parts.append(f"<pre>{html.escape(text)}</pre>")
                parts.append("</div>")
            parts.append("<p><a href='/'>一覧に戻る</a></p>")
            return _page(result["action"], "".join(parts))

        def _file(self, path: str) -> None:
            target = Path(path).resolve()
            base = artifacts.resolve()
            if not target.is_relative_to(base) or not target.is_file():
                return self._send(_page("Not found", "<p>見つかりません</p>"), 404)
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or target.suffix in (".json", ".log"):
                ctype = "text/plain; charset=utf-8"
            self._send(target.read_bytes(), ctype=ctype)

    return Handler


def serve(llms: Path, artifacts: Path, host: str = "127.0.0.1", port: int = 7788, headed: bool = False, open_browser: bool = True) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(llms, artifacts, headed))
    url = f"http://{host}:{server.server_address[1]}/"
    print(f"2bykilt UI: {url}  (Ctrl+C で終了)")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


__all__ = ["serve", "make_handler"]
