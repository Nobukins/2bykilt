"""ブラウザで使う小さな画面。標準ライブラリだけで動く。

bykilt ui で起動し、アクションを選んでパラメータを入れて実行する。
読むだけ（effect: read）の操作はそのまま動かし、それ以外は操作名と値を見せて、人が確かめたときだけ動かす。
"""

from __future__ import annotations

import html
import ipaddress
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from bykilt.actions import Action, ActionError, Param, find, load
from bykilt.approve import effect_label, is_read_only
from bykilt.mcp_server import MAX_WAITING, _visible, secret_names

_LOCK = threading.Lock()  # 同時に1つだけ実行する

# 画面の中で開いてよいファイル。ほかは、外のサイトから保存したもの（SVG や HTML など）が
# この画面の一部として動かないように、必ずダウンロードにする
_SHOWN = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webm": "video/webm"}
_SHOWN |= dict.fromkeys((".json", ".log", ".txt", ".csv", ".html"), "text/plain; charset=utf-8")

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
input{padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--fg);min-width:180px}
button{padding:7px 14px;border:0;border-radius:6px;background:var(--accent);color:#fff;font-weight:600;cursor:pointer}
button:disabled{opacity:.5;cursor:default}.running{color:var(--accent);font-weight:600}.running[hidden]{display:none}
label b{color:var(--fg);font-weight:600}
.ok{color:var(--ok)}.ng{color:var(--ng)}pre{white-space:pre-wrap;overflow-x:auto;font-size:13px}
.value{white-space:pre-wrap;overflow-wrap:anywhere}
a{color:var(--accent)}img{max-width:100%;border:1px solid var(--line);border-radius:6px}
"""

# 実行は1つずつなので、押したらすべての実行ボタンを止め、結果の画面に変わるまで経過秒を出す
SCRIPT = """
const buttons = document.querySelectorAll("form button");
let timer = null;
function reset() {
  clearInterval(timer);
  timer = null;
  buttons.forEach(b => { b.disabled = false; });
  document.querySelectorAll(".running").forEach(r => { r.hidden = true; });
}
document.addEventListener("submit", e => {
  if (timer !== null) { e.preventDefault(); return; }
  const running = e.target.querySelector(".running");
  if (!running) return;  // 確認の画面へ進むだけで、まだ実行しない
  const started = Date.now();
  const seconds = running.querySelector(".seconds");
  seconds.textContent = "0";
  running.hidden = false;
  buttons.forEach(b => { b.disabled = true; });
  timer = setInterval(() => { seconds.textContent = Math.floor((Date.now() - started) / 1000); }, 250);
});
// 「戻る」で開き直したときに、止めたボタンが残らないようにする
window.addEventListener("pageshow", e => { if (e.persisted) reset(); });
"""


def _page(title: str, body: str) -> bytes:
    return (
        f"<!doctype html><html lang=ja><head><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{html.escape(title)}</title>"
        f"<style>{STYLE}</style></head><body><main>{body}</main></body></html>"
    ).encode("utf-8")


BUSY = "ほかの操作を実行中です。終わってからもう一度押してください。"
RUNNING = "<span class=running role=status hidden>実行中… <span class=seconds aria-hidden=true>0</span> 秒</span>"


def _confirm_page(action: Action, params: dict[str, str], token: str, note: str = "") -> bytes:
    """実行する前に人に見せる画面。省略された値も既定値で見せる。過不足や未承認は、聞く前に ActionError にする。"""
    hidden = secret_names(action)
    values = action.resolve_params(params)
    shown = {**{p.name: "" for p in action.params}, **values}
    rows = "".join(
        f"<p>{html.escape(_visible(k))}: <b class=value>{html.escape(('***' if k in hidden else _visible(v)) if v else '（空欄）')}</b></p>"
        for k, v in shown.items()
    )
    description = f"<p>説明: {html.escape(_visible(action.description))}</p>" if action.description else ""
    return _page(
        f"確認: {_visible(action.name)}",
        f"{f'<p class=ng>{html.escape(note)}</p>' if note else ''}"
        f"<h1>操作「{html.escape(_visible(action.name))}」を実行しようとしています</h1>"
        f"<p class=sub>{effect_label(action)}です。まだ実行していません。</p>"
        f"<div class=card>{description}{rows or '<p>渡す値はありません。</p>'}</div>"
        "<p>この内容で実行してよければ「実行する」を押してください。</p>"
        f"<form method=post action='/confirm/{token}'><button>実行する</button>{RUNNING}</form>"
        f"<p><a href='/'>実行しないで一覧に戻る</a></p><script>{SCRIPT}</script>",
    )


def _field(action: Action, p: Param) -> str:
    name = html.escape(p.name)
    note = p.description
    if p.name in secret_names(action):
        # 既定値はページのソースに出さず、空欄のまま送れば使われることだけを伝える
        kind, value, required = "password", "", p.required and p.default is None
        if p.default:
            note += "（空欄なら既定値を使います）"
    else:
        kind, value, required = "text", p.default or "", p.required
    return (
        f"<label><b>{name}{' *' if required else ''}</b>"
        f"{f'<span>{html.escape(note)}</span>' if note else ''}"
        f"<input type={kind} name='{name}' value='{html.escape(value)}' autocomplete=off"
        f"{' required' if required else ''}></label>"
    )


def _given(action: Action, form: dict[str, str]) -> dict[str, str]:
    """空欄は未入力として扱う。ただし、見えていた既定値を消したときは空のまま渡す。"""
    cleared = {p.name for p in action.params if p.default and p.name not in secret_names(action)}
    return {k: v for k, v in form.items() if v != "" or k in cleared}


def _cookie(header: str, name: str) -> str:
    """Cookie の見出しから name の値を取り出す。"""
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return ""


def _own_host(header: str, host: str) -> bool:
    """Host がこの画面の宛先か。IP か localhost か --host の名前だけを認める。

    別サイトが自分のドメインを 127.0.0.1 に向け直しても、Host にはそのドメイン名が残る。
    """
    try:
        name = urlparse(f"//{header}").hostname or ""
    except ValueError:
        return False
    if name in ("localhost", host.lower()):
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def make_handler(llms: Path, artifacts: Path, headed: bool, host: str = "127.0.0.1", key: str | None = None):
    """key があれば、それを知っているブラウザだけに画面を使わせる。serve() は必ず渡す。"""
    root = llms.resolve().parent
    # 確認の画面を出して返事を待っている実行。合言葉 → (操作, 人に見せた値)
    waiting: dict[str, tuple[Action, dict[str, str]]] = {}
    waiting_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # 端末を静かに保つ
            pass

        def _send(self, body: bytes, status: int = 200, ctype: str = "text/html; charset=utf-8", **headers: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Frame-Options", "DENY")  # 別サイトに埋め込んで押させる手口を防ぐ
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")  # 別サイトに画像などを読み込ませない
            self.send_header("Referrer-Policy", "same-origin")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

        def _refuse(self) -> None:
            self._send(
                _page("実行できません", "<p class=ng>この画面以外からの要求か、前に起動したときの画面なので断りました。</p>"
                      "<p>bykilt ui が表示したアドレス（?key= から後ろも含む）を開いて操作してください。</p>"),
                403,
            )

        def _cookie_name(self) -> str:
            # Cookie はポートを区別しないので、並べて起動した画面どうしで上書きしないように名前を分ける
            return f"bykilt_{self.server.server_address[1]}"

        def _knows_key(self) -> bool:
            """同じPCのほかの利用者や、同じネットワークの人の要求ではないか。"""
            if key is None:
                return True
            return secrets.compare_digest(_cookie(self.headers.get("Cookie", ""), self._cookie_name()).encode(), key.encode())

        def do_GET(self):
            if not _own_host(self.headers.get("Host", ""), host):
                return self._refuse()
            url = urlparse(self.path)
            given = parse_qs(url.query).get("key", [""])[0]
            if key is not None and url.path == "/" and secrets.compare_digest(given.encode(), key.encode()):
                # 鍵をアドレス欄や履歴に残さないように、Cookie に移して開き直す
                cookie = f"{self._cookie_name()}={key}; Path=/; HttpOnly; SameSite=Lax"
                return self._send(b"", 303, Location="/", Set_Cookie=cookie)
            if not self._knows_key():
                return self._refuse()
            if url.path == "/":
                return self._send(self._index())
            if url.path.startswith("/files/"):
                return self._file(unquote(url.path[len("/files/"):]))
            self._send(_page("Not found", "<p>見つかりません</p>"), 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            sent_to = self.headers.get("Host", "")
            # ブラウザは POST に必ず Origin を付けるので、ない要求も画面からではない
            if not _own_host(sent_to, host) or self.headers.get("Origin") != f"http://{sent_to}" or not self._knows_key():
                return self._refuse()
            path = urlparse(self.path).path
            if path.startswith("/confirm/"):
                return self._confirmed(path[len("/confirm/"):])
            if not path.startswith("/run/"):
                return self._send(_page("Not found", "<p>見つかりません</p>"), 404)
            form = {k: v[0] for k, v in parse_qs(body.decode("utf-8"), keep_blank_values=True).items()}
            try:
                action = find(load(llms), unquote(path[len("/run/"):]))
                params = _given(action, form)
                if not is_read_only(action):
                    return self._ask(action, params)
            except ActionError as e:
                return self._send(_page("エラー", f"<p class=ng>{html.escape(str(e))}</p><p><a href='/'>戻る</a></p>"), 400)
            if not _LOCK.acquire(blocking=False):
                return self._send(_page("実行中", f"<p class=ng>{BUSY}</p><p><a href='/'>戻る</a></p>"), 409)
            try:
                result = self._run(action, params)
            finally:
                _LOCK.release()
            self._send(self._result(result))

        def _run(self, action: Action, params: dict[str, str]) -> dict:
            from bykilt.runner import run

            return run(action, params, root=root, artifacts=artifacts, headless=not headed)

        def _ask(self, action: Action, params: dict[str, str]) -> None:
            """実行せずに確認の画面を返す。値は画面に埋め込まず、こちらで持っておく。"""
            token = secrets.token_urlsafe(32)
            page = _confirm_page(action, params, token)
            with waiting_lock:
                if len(waiting) >= MAX_WAITING:
                    del waiting[next(iter(waiting))]
                waiting[token] = (action, params)
            self._send(page)

        def _confirmed(self, token: str) -> None:
            """人に見せた操作と値をそのまま動かす。合言葉は1回だけ有効なので、再読み込みで二重に動かない。"""
            if not _LOCK.acquire(blocking=False):
                asked = waiting.get(token)
                if asked is None:
                    return self._send(_page("実行中", f"<p class=ng>{BUSY}</p><p><a href='/'>戻る</a></p>"), 409)
                try:
                    page = _confirm_page(*asked, token, note=BUSY)
                except ActionError as e:
                    page = _page("エラー", f"<p class=ng>{html.escape(str(e))}</p><p><a href='/'>戻る</a></p>")
                return self._send(page, 409)
            try:
                with waiting_lock:
                    asked = waiting.pop(token, None)
                result = self._run(*asked) if asked else None
            finally:
                _LOCK.release()
            if result is None:
                return self._send(
                    _page("実行していません", "<p class=ng>この確認は使用済みか無効なので、実行していません。</p>"
                          "<p>もう一度実行するときは、一覧から選び直してください。</p><p><a href='/'>一覧に戻る</a></p>"),
                    409,
                )
            self._send(self._result(result))

        def _index(self) -> bytes:
            try:
                actions = load(llms)
            except (ActionError, OSError) as e:
                return _page("2bykilt", f"<h1>2bykilt</h1><p class=ng>{html.escape(str(e))}</p>")
            cards = []
            for a in actions:
                fields = "".join(_field(a, p) for p in a.params)
                cards.append(
                    f"<div class=card><h2>{html.escape(a.name)}</h2>"
                    f"<div class=meta>{html.escape(a.type)}{' · ' + html.escape(a.description) if a.description else ''}</div>"
                    f"<form method=post action='/run/{quote(a.name)}'>{fields}"
                    f"{f'<button>実行</button>{RUNNING}' if is_read_only(a) else '<button>確認へ</button>'}</form></div>"
                )
            return _page(
                "2bykilt",
                f"<h1>2bykilt</h1><p class=sub>{html.escape(str(llms))} のアクション {len(actions)} 件。"
                f"「確認へ」の操作は、内容を確かめてから実行します。"
                f"実行すると Chromium が動き、結果は {html.escape(str(artifacts))}/runs に残ります。</p>" + "".join(cards) + f"<script>{SCRIPT}</script>",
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
            ctype = _SHOWN.get(target.suffix.lower())
            if ctype:
                return self._send(target.read_bytes(), ctype=ctype)
            name = f"attachment; filename*=UTF-8''{quote(target.name, safe='')}"
            self._send(target.read_bytes(), ctype="application/octet-stream", Content_Disposition=name)

    return Handler


def serve(llms: Path, artifacts: Path, host: str = "127.0.0.1", port: int = 7788, headed: bool = False, open_browser: bool = True) -> None:
    key = secrets.token_urlsafe(32)  # 起動するたびに変わる
    server = ThreadingHTTPServer((host, port), make_handler(llms, artifacts, headed, host, key))
    url = f"http://{host}:{server.server_address[1]}/?key={key}"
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
