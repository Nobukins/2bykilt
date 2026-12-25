"""browser-control の flow を素の Playwright（Chromium）で動かす。"""

from __future__ import annotations

import base64
import csv
import http.client
import json
import math
import os
import re
import socket
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from bykilt.actions import Action, ActionError, fill

DEFAULT_TIMEOUT = 30.0  # 秒。手順に timeout がないときの待ち時間
ALLOW_ENV = "BYKILT_ALLOW_DOMAINS"


def launch_options(headless: bool, slowmo: int = 0) -> dict[str, Any]:
    opts: dict[str, Any] = {"headless": headless, "slow_mo": slowmo}
    exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if exe:
        opts["executable_path"] = exe
    return opts


def run_flow(action: Action, params: dict[str, str], run_dir: Path, headless: bool, record_video: bool) -> list[str]:
    from playwright.sync_api import sync_playwright

    from bykilt import profile
    from bykilt.session import for_action

    steps = fill(action.flow, params)
    if not steps:
        raise ActionError(f"{action.name}: flow が空です")
    timeouts = [_timeout_ms(action.name, i, step) for i, step in enumerate(steps, 1)]
    rules = domain_rules(action)
    login = for_action(action, [str(s.get("url")) for s in steps if s.get("action") == "command"])
    clean = login.clean if login else str
    own = login if login and login.profile else None  # 普段のブラウザを使うとき
    refused = profile.problem(own, rules, steps) if own else None
    if refused:
        raise ActionError(f"{action.name}: {refused}")
    for i, step in enumerate(steps, 1):  # 画面に触る前に分かる間違いは、先に知らせる
        problem = None
        if step.get("action") == "command":
            problem = url_problem(str(step.get("url")), rules)
        elif step.get("action") == "upload":
            missing = [f for f in upload_files(step) if not Path(f).is_file()]
            problem = f"添付するファイルがありません: {', '.join(missing)}" if missing else None
        if problem:
            raise ActionError(f"{action.name}: 手順 {i}: {problem}")
    outputs: list[str] = []
    slowmo = int(action.raw.get("slowmo") or 0)
    with sync_playwright() as p, site_gate(rules) as gate:
        if own:
            outputs.append(_note(run_dir, "browser-profile.log", f"普段お使いの {profile.label(own.profile)}で実行しました。録画はしていません。\n"))
            opened = profile.connect(p, own, slowmo)
        else:
            opened = _new_browser(p, gate, headless, slowmo, run_dir, record_video, login, outputs)
        try:
            with opened as (context, page):
                if own:
                    clean = profile.cleaner(context, page, own)
                target = profile.OnSite(page, own) if own else page
                for i, step in enumerate(steps, 1):
                    target.set_default_timeout(timeouts[i - 1])
                    opens = step.get("action") == "command"
                    try:
                        if own and not opens:
                            profile.wait_for_site(page, own, timeouts[i - 1])
                        out = _step(target, step, i, run_dir, timeouts[i - 1], clean)
                        if own and opens:
                            profile.wait_for_site(page, own, timeouts[i - 1])
                        if own and out and profile.off_site(page, own):  # 読んでいる間に移った
                            Path(out).unlink(missing_ok=True)
                            raise ActionError("読み取っている間にほかのサイトへ移ったので、結果を捨てました")
                        if gate and page.url.startswith("chrome-error:"):
                            raise ActionError("移動先のページを開けませんでした")
                    except Exception as e:
                        # ログイン基盤の画面の HTML には、受け渡し用の鍵が入っていることがある
                        keep_html = not (own and profile.off_site(page, own))
                        message = _failure(page, action.name, step, i, run_dir, e, clean, keep_html)
                        if own:
                            message += f"\n{profile.label(own.profile)}で、サイトのログインが切れていないか確かめてください"
                        elif login:
                            message += f"\nログイン「{login.name}」がサイト側で切れたのかもしれません。bykilt login {login.name} でやり直せます"
                        if gate and gate.blocked:
                            message += f"\n許していないので止めた宛先: {', '.join(gate.blocked)}"
                        raise ActionError(message) from e
                    if out:
                        outputs.append(out)
        finally:
            if gate and gate.blocked:
                outputs.append(_note(run_dir, "blocked-domains.log", "".join(f"{host}\n" for host in gate.blocked)))
    return outputs


@contextmanager
def _new_browser(
    p: Any, gate: _Gate | None, headless: bool, slowmo: int, run_dir: Path, record_video: bool, login: Any, outputs: list[str]
) -> Iterator[tuple[Any, Any]]:
    """実行のたびに新しく開き、終わったら閉じるブラウザ。"""
    browser = p.chromium.launch(**launch_options(headless, slowmo), **(gate.launch_options() if gate else {}))
    context, page, skipped = _open_page(browser, run_dir, record_video, login.state if login else None)
    if skipped:
        outputs.append(skipped)
    try:
        yield context, page
    finally:
        video = page.video
        context.close()
        browser.close()
        if video:
            recorded = Path(video.path())
            if recorded.exists():
                outputs.append(str(recorded.replace(run_dir / "recording.webm")))
            else:
                outputs.append(_skipped(run_dir, "録画のファイルが作られませんでした。操作は実行しています。\n"))


def _timeout_ms(name: str, index: int, step: dict[str, Any]) -> float:
    """手順の timeout（秒）をミリ秒にする。書き間違いはブラウザを開く前に知らせる。"""
    value = step.get("timeout")
    if value is None:
        return DEFAULT_TIMEOUT * 1000
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = 0.0
    if not (math.isfinite(seconds) and seconds > 0):
        raise ActionError(f"{name}: 手順 {index} の timeout は0より大きい秒数で書いてください（{value!r}）")
    return seconds * 1000


def _open_page(browser: Any, run_dir: Path, record_video: bool, state: Any = None) -> tuple[Any, Any, str | None]:
    """ページを開く。ffmpeg がなければ録画をやめ、その旨を書いたファイルのパスも返す。"""
    from playwright.sync_api import Error

    skipped = None
    if record_video:
        context = browser.new_context(record_video_dir=str(run_dir), storage_state=state)
        try:
            return context, context.new_page(), None
        except Error as e:
            if "ffmpeg" not in str(e):
                raise
            context.close()
        skipped = _skipped(
            run_dir,
            "ffmpeg がないため、録画なしで実行しました。\n"
            "録画するには python -m playwright install ffmpeg を実行してください。\n",
        )
    context = browser.new_context(storage_state=state)
    return context, context.new_page(), skipped


def _skipped(run_dir: Path, reason: str) -> str:
    return _note(run_dir, "recording-skipped.log", reason)


def _note(run_dir: Path, name: str, text: str) -> str:
    path = run_dir / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def _failure(
    page: Any, name: str, step: dict[str, Any], index: int, run_dir: Path, error: Exception, clean: Callable[[str], str],
    keep_html: bool = True,
) -> str:
    """止まったときの画面を保存し、どの手順がなぜ止まったかを文にする。"""
    lines = [f"{name}: 手順 {index}（{step.get('action')}）で止まりました"]
    for key, label in (("selector", "セレクタ"), ("selectors", "セレクタ"), ("wait_for", "待った要素"), ("url", "URL"), ("path", "ファイル")):
        if step.get(key):
            lines.append(clean(f"{label}: {step[key]}"))
    # Playwright のログには入力した値が出るので伏せる
    reason = re.sub(r'fill\(".*"\)', 'fill("***")', clean(str(error))).strip()
    lines.append(f"原因: {type(error).__name__}: {reason[:1000]}")
    lines += _save_screen(page, run_dir / f"failure-{index:02d}", clean, keep_html)
    return "\n".join(lines)


def _save_screen(page: Any, base: Path, clean: Callable[[str], str], keep_html: bool) -> list[str]:
    from playwright.sync_api import Error, TimeoutError

    png, source = base.with_suffix(".png"), base.with_suffix(".html")
    lines = []
    try:
        page.screenshot(path=str(png), timeout=5000)
        lines.append(f"画面の写真: {png}")
    except (Error, OSError) as e:
        lines.append(f"画面の写真は保存できませんでした: {str(e).splitlines()[0]}")
        if isinstance(e, TimeoutError):  # 応答しないページでは content() が戻ってこない
            return lines
    if not keep_html:
        return lines
    try:
        source.write_text(clean(page.content()), encoding="utf-8")
        lines.append(f"HTML: {source}")
    except (Error, OSError) as e:
        lines.append(f"HTML は保存できませんでした: {str(e).splitlines()[0]}")
    return lines


def _step(
    page: Any, step: dict[str, Any], index: int, run_dir: Path, timeout_ms: float, clean: Callable[[str], str]
) -> str | None:
    kind = step.get("action")
    selector = step.get("selector")
    if kind == "command":
        page.goto(step["url"], wait_until=step.get("wait_until", "load"))
        if step.get("wait_for"):
            page.wait_for_selector(step["wait_for"])
    elif kind == "click":
        page.click(selector)
        if step.get("wait_for_navigation"):
            page.wait_for_load_state()
    elif kind == "fill_form":
        page.fill(selector, str(step.get("value", "")))
    elif kind == "select":
        value = step.get("value")
        page.select_option(selector, [str(v) for v in value] if isinstance(value, list) else str(value))
    elif kind == "upload":
        page.set_input_files(selector, upload_files(step))
    elif kind == "download":
        return _download(page, selector, index, run_dir, timeout_ms)
    elif kind == "extract_table":
        return _extract_table(page, selector, index, run_dir)
    elif kind == "keyboard_press":
        key = step.get("key") or selector
        page.keyboard.press(key)
    elif kind == "wait_for":
        page.wait_for_selector(selector)
    elif kind == "wait_for_navigation":
        page.wait_for_load_state()
    elif kind == "scroll_to_bottom":
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    elif kind == "screenshot":
        name = f"{step.get('prefix') or 'screenshot'}-{index:02d}.png"
        path = run_dir / name
        page.screenshot(path=str(path), full_page=bool(step.get("full_page", False)))
        return str(path)
    elif kind in ("extract_content", "extract_text"):
        return _extract(page, step, index, run_dir, clean)
    else:
        raise ActionError(f"知らない flow の action です: {kind!r}")
    return None


def _extract(page: Any, step: dict[str, Any], index: int, run_dir: Path, clean: Callable[[str], str]) -> str:
    specs = step.get("selectors") or [step.get("selector")]
    results = []
    for spec in specs:
        if isinstance(spec, str):
            spec = {"selector": spec}
        fields = spec.get("fields") or ["text"]
        items = []
        for el in page.query_selector_all(spec["selector"]):
            item = {}
            if "text" in fields:
                item["text"] = el.inner_text().strip()
            if "html" in fields:
                item["html"] = clean(el.inner_html())
            items.append(item)
        results.append({"selector": spec["selector"], "label": spec.get("label"), "items": items})
    path = run_dir / f"extract-{index:02d}.json"
    path.write_text(json.dumps({"url": clean(page.url), "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def upload_files(step: dict[str, Any]) -> list[str]:
    path = step.get("path")
    return [str(p) for p in path] if isinstance(path, list) else [str(path)]


def _download(page: Any, selector: str, index: int, run_dir: Path, timeout_ms: float) -> str:
    """押して始まったダウンロードを保存する。別タブで始まるものも受け取る。"""
    started: list[Any] = []

    def watch(p: Any) -> None:
        p.on("download", started.append)

    watch(page)
    page.context.on("page", watch)
    deadline = time.monotonic() + timeout_ms / 1000
    try:
        page.click(selector)
        while not started:
            if time.monotonic() > deadline:
                raise ActionError(f"押しましたが、{timeout_ms / 1000:g}秒のうちにダウンロードが始まりませんでした")
            page.wait_for_timeout(50)
    finally:
        page.remove_listener("download", started.append)
        page.context.remove_listener("page", watch)
    name = re.sub(r"[^\w.() -]", "_", started[0].suggested_filename)[-100:]
    path = run_dir / f"download-{index:02d}-{name}"
    started[0].save_as(str(path))
    return str(path)


# 結合されたセルは左上にだけ文字を入れ、残りを空にして列をそろえる
_TABLE_ROWS = """table => {
  if (table.tagName !== 'TABLE') return null;
  const grid = [...table.rows].map(() => []);
  [...table.rows].forEach((row, y) => {
    let x = 0;
    for (const cell of row.cells) {
      while (grid[y][x] !== undefined) x++;
      const bottom = cell.rowSpan === 0 ? grid.length : Math.min(y + cell.rowSpan, grid.length);
      for (let j = y; j < bottom; j++)
        for (let i = x; i < x + cell.colSpan; i++) grid[j][i] = '';
      grid[y][x] = cell.innerText.trim();
    }
  });
  const width = Math.max(0, ...grid.map(row => row.length));
  return grid.map(row => Array.from({length: width}, (_, i) => row[i] ?? ''));
}"""


def _extract_table(page: Any, selector: str, index: int, run_dir: Path) -> str:
    rows = page.wait_for_selector(selector, state="attached").evaluate(_TABLE_ROWS)
    if rows is None:
        raise ActionError(f"表（table 要素）ではありません: {selector}")
    path = run_dir / f"table-{index:02d}.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:  # BOM がないと Excel で日本語が化ける
        csv.writer(f).writerows(rows)
    return str(path)


# ここから下は、開けるサイトの制限（allow_domains）。
# ページ内の通信、リダイレクト、別タブ、WebSocket、Service Worker をまとめて止めるため、
# Playwright の route ではなく、手元に立てた中継（プロキシ）を必ず通らせて宛先を見る。

_DOMAIN = re.compile(r"(\*\.)?[a-z0-9_-]+(\.[a-z0-9_-]+)*|[0-9a-f:]*:[0-9a-f:.]*")


def parse_domains(value: Any, where: str) -> list[str]:
    """宛先の一覧を読む。空や書き間違いを「制限なし」と取り違えないよう、必ず断る。"""
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    if not isinstance(value, list) or not value:
        raise ActionError(f"{where} に、許すサイトの名前を1つ以上書いてください")
    domains = []
    for item in value:
        name = str(item).strip().lower().rstrip(".")
        try:
            name = name if name.isascii() else name.encode("idna").decode()
        except UnicodeError:
            name = ""
        if not _DOMAIN.fullmatch(name):
            raise ActionError(f"{where} は example.com か *.example.com の形で書きます: {item}")
        domains.append(name)
    return domains


def domain_rules(action: Action) -> list[list[str]]:
    """かかっている制限の一覧。空なら制限なし。操作の側から全体の制限は広げられない。"""
    rules = []
    if "allow_domains" in action.raw:  # パラメータは埋め込まない。呼ぶ側が制限を広げられてしまう
        rules.append(parse_domains(action.raw["allow_domains"], f"{action.name}: allow_domains"))
    if ALLOW_ENV in os.environ:
        rules.append(parse_domains(os.environ[ALLOW_ENV], f"環境変数 {ALLOW_ENV}"))
    return rules


def _allowed(host: str, rules: list[list[str]]) -> bool:
    host = host.lower().rstrip(".")
    return all(any(host.endswith(d[1:]) if d.startswith("*.") else host == d for d in rule) for rule in rules)


def url_problem(url: str, rules: list[list[str]]) -> str | None:
    if not rules or url.startswith(("data:", "about:")):
        return None
    try:
        # Chromium は \ を / と同じに扱うので、そろえてから読む
        parts = urlsplit(url.replace("\\", "/"))
        host = parts.hostname or ""
        host = host if host.isascii() else host.encode("idna").decode()
    except ValueError:
        return f"URL を読めません: {url}"
    # file: は中継を通らず、Windows では別のPCの共有フォルダも開ける
    if parts.scheme not in ("http", "https"):
        return f"URL は、サイトを制限しているときは http(s) だけ使えます: {url}"
    return None if _allowed(host, rules) else f"URL は、許したサイトにありません: {host}"


class _Gate(ThreadingHTTPServer):
    """許した宛先にだけつなぐ中継。止めた宛先を blocked に残す。"""

    daemon_threads = True

    def __init__(self, rules: list[list[str]]) -> None:
        super().__init__(("127.0.0.1", 0), _GateHandler)
        self.rules = rules
        self.blocked: dict[str, None] = {}  # 順番を保って重複を除く
        self.upstreams = urllib.request.getproxies()

    def launch_options(self) -> dict[str, Any]:
        return {
            "proxy": {"server": f"http://127.0.0.1:{self.server_address[1]}", "bypass": "<-loopback>"},
            "args": [
                # 中継を通らない通信（DNS の先読み、WebRTC の UDP）もふさぐ
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        }

    def check(self, host: str, port: int) -> bool:
        if _allowed(host, self.rules):
            return True
        self.blocked[f"[{host}]:{port}" if ":" in host else f"{host}:{port}"] = None
        return False

    def upstream(self, scheme: str, host: str) -> tuple[str, int, dict[str, str]] | None:
        """社内プロキシがあれば、その場所と認証の見出し。"""
        url = self.upstreams.get(scheme)
        if not url or urllib.request.proxy_bypass(host):
            return None
        parts = urlsplit(url if "://" in url else f"http://{url}")
        if parts.scheme != "http" or not parts.hostname:
            raise OSError(f"この形のプロキシは使えません: {parts.scheme}")
        headers = {}
        if parts.username is not None:
            user = f"{unquote(parts.username)}:{unquote(parts.password or '')}"
            headers["Proxy-Authorization"] = "Basic " + base64.b64encode(user.encode()).decode()
        return parts.hostname, parts.port or 80, headers

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # 途中で切れた通信はブラウザ側のエラーになる


class _GateHandler(BaseHTTPRequestHandler):
    server: _Gate
    protocol_version = "HTTP/1.1"
    HOP = {"connection", "proxy-connection", "proxy-authorization", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade"}

    def log_message(self, *args: Any) -> None:
        pass

    def do_CONNECT(self) -> None:
        self.close_connection = True
        target = urlsplit(f"//{self.path}")
        host, port = target.hostname or "", target.port or 443
        if not self.server.check(host, port):
            self._refuse(403)
            return
        try:
            remote = self._tunnel(host, port)
        except OSError:
            self._refuse(502)
            return
        with remote:
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            back = threading.Thread(target=_pipe, args=(remote, self.connection), daemon=True)
            back.start()
            _pipe(self.connection, remote)
            back.join()

    def _refuse(self, status: int) -> None:
        self.send_response_only(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _tunnel(self, host: str, port: int) -> socket.socket:
        via = self.server.upstream("https", host)
        remote = socket.create_connection(via[:2] if via else (host, port), timeout=DEFAULT_TIMEOUT)
        try:
            if via:
                name = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                lines = [f"CONNECT {name} HTTP/1.1", f"Host: {name}", *(f"{k}: {v}" for k, v in via[2].items())]
                remote.sendall("\r\n".join([*lines, "", ""]).encode("latin-1"))
                head = b""
                while not head.endswith(b"\r\n\r\n"):
                    byte = remote.recv(1)
                    if not byte or len(head) > 65536:
                        raise OSError("プロキシの返事を読めません")
                    head += byte
                if head.split(None, 2)[1] != b"200":
                    raise OSError("プロキシに断られました")
            remote.settimeout(None)
        except BaseException:
            remote.close()
            raise
        return remote

    def _forward(self) -> None:
        """http:// の1往復。次の要求を確かめずに流さないよう、毎回つなぎ直す。"""
        self.close_connection = True
        url = urlsplit(self.path)
        host, port = url.hostname or "", url.port or 80
        if url.scheme != "http" or not self.server.check(host, port):
            return  # 返事をせずに切る。403 のページを返すと、開けたように見えてしまう
        if "transfer-encoding" in self.headers:
            self._refuse(411)
            return
        via = self.server.upstream("http", host)
        path = self.path if via else (url.path or "/") + (f"?{url.query}" if url.query else "")
        remote = http.client.HTTPConnection(*(via[:2] if via else (host, port)), timeout=DEFAULT_TIMEOUT)
        try:
            remote.putrequest(self.command, path, skip_host=True, skip_accept_encoding=True)
            for key, value in self.headers.items():
                if key.lower() not in self.HOP:
                    remote.putheader(key, value)
            for key, value in (via[2] if via else {}).items():
                remote.putheader(key, value)
            remote.putheader("Connection", "close")
            remote.endheaders()
            left = int(self.headers.get("Content-Length") or 0)
            while left and (data := self.rfile.read(min(left, 65536))):
                remote.send(data)
                left -= len(data)
            if remote.sock:
                remote.sock.settimeout(None)  # 返事の遅さは手順の timeout で見る
            self._reply(remote.getresponse())
        finally:
            remote.close()

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _forward

    def _reply(self, response: http.client.HTTPResponse) -> None:
        self.send_response_only(response.status, response.reason)
        for key, value in response.getheaders():
            if key.lower() not in self.HOP:
                self.send_header(key, value)
        self.send_header("Connection", "close")
        chunked = bool(response.chunked)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        while data := response.read1(65536):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
        if chunked and self.command != "HEAD":
            self.wfile.write(b"0\r\n\r\n")


def _pipe(source: socket.socket, target: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            target.sendall(data)
    except OSError:
        pass
    try:
        target.shutdown(socket.SHUT_WR)
    except OSError:
        pass


@contextmanager
def site_gate(rules: list[list[str]]) -> Iterator[_Gate | None]:
    """制限があるあいだだけ中継を動かす。制限がなければ None。"""
    if not rules:
        yield None
        return
    with _Gate(rules) as gate:
        threading.Thread(target=gate.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            yield gate
        finally:
            gate.shutdown()
