"""普段のブラウザのプロファイルを使うログイン（bykilt login --profile）。

本物の Playwright Extension を入れた Chromium を「本人のブラウザ」として立ち上げ、別サイトのログイン基盤（SSO）に
ログインしておく。その状態で、保護された画面を bykilt から操作できることを確かめる。
拡張機能は python tests/extension/build.py 出力先 で作り、BYKILT_TEST_EXTENSION に出力先を書く。
"""

import csv
import json
import os
import queue
import secrets
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest

from bykilt import profile, session
from bykilt.actions import ActionError, load
from bykilt.browser import launch_options, run_flow
from bykilt.check import check_text
from bykilt.cli import main
from tests.test_mcp_server import _call, _server
from tests.test_ui import request, ui

EXTENSION = os.environ.get("BYKILT_TEST_EXTENSION")
needs_browser = pytest.mark.skipif(
    not EXTENSION and not os.environ.get("CI"), reason="BYKILT_TEST_EXTENSION に拡張機能のフォルダを指定すると動く"
)
TOKEN = "dummy-extension-token-0123456789"


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "folder", lambda: tmp_path / "home" / "logins")
    monkeypatch.setattr(profile, "_data_folder", lambda browser: tmp_path / browser)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.delenv("BYKILT_ALLOW_DOMAINS", raising=False)
    monkeypatch.delenv("BYKILT_APPROVED", raising=False)


def _profiles(tmp_path, browser="chrome", **names):
    (tmp_path / browser).mkdir()
    state = {"profile": {"info_cache": {key.replace("_", " "): {"name": name} for key, name in names.items()}}}
    (tmp_path / browser / "Local State").write_text(json.dumps(state), encoding="utf-8")


def _saved(url="https://app.example.com/", token=TOKEN):
    host = urlsplit(url).hostname
    state = {"cookies": [], "origins": [], "token": token}
    session.save(session.Login("portal", url, [host], 8, time.time() + 3600, state, "chrome/Default"))


# プロファイルの選び方


def test_only_the_named_profile_is_used(tmp_path):
    _profiles(tmp_path, Default="個人", Profile_1="仕事")
    with pytest.raises(ActionError, match="(?s)選んで.*chrome/Default.*個人.*chrome/Profile 1.*仕事"):
        profile.choose("chrome")
    assert profile.choose("chrome/Profile 1") == "chrome/Profile 1"
    assert profile.label("chrome/Profile 1") == "Chrome の「仕事」（Profile 1）"
    with pytest.raises(ActionError, match="選んで"):
        profile.choose("chrome/../Default")


def test_single_profile_needs_no_choice(tmp_path):
    _profiles(tmp_path, "msedge", Default="仕事")
    assert profile.choose("msedge") == "msedge/Default"


@pytest.mark.parametrize(("value", "message"), [("firefox", "chrome か msedge"), ("chrome", "見つかりません")])
def test_unknown_browser_is_explained(value, message):
    with pytest.raises(ActionError, match=message):
        profile.choose(value)


def test_endpoint_names_the_browser_and_the_profile():
    assert profile._endpoint("msedge/Profile 1") == "extension://msedge/Profile%201"


# できないことは、ブラウザにつなぐ前に断る


def _run(tmp_path, *steps, name="demo", **raw):
    """使う人と同じ bykilt run で動かし、終了コードと結果を返す。"""
    llms = tmp_path / "llms.txt"
    action = {"name": name, "type": "browser-control", "login": "portal", "flow": list(steps), **raw}
    llms.write_text(json.dumps({"actions": [action]}, ensure_ascii=False), encoding="utf-8")
    code = main(["--llms", str(llms), "--artifacts", str(tmp_path / "a"), "run", name])
    latest = max((tmp_path / "a" / "runs").iterdir(), key=lambda p: p.stat().st_mtime_ns)
    return code, json.loads((latest / "result.json").read_text(encoding="utf-8"))


OPEN = {"action": "command", "url": "https://app.example.com/"}


@pytest.mark.parametrize(
    ("steps", "raw", "env", "message"),
    [
        ([OPEN], {"allow_domains": ["app.example.com"]}, None, "allow_domains"),
        ([OPEN], {}, "app.example.com", "BYKILT_ALLOW_DOMAINS"),
        ([OPEN, {"action": "download", "selector": "#csv"}], {}, None, "download"),
        ([{"action": "command", "url": "https://other.example.com/"}], {}, None, "専用です"),
    ],
)
def test_what_cannot_be_kept_is_refused_first(tmp_path, monkeypatch, steps, raw, env, message):
    _saved()
    monkeypatch.setattr(profile, "connect", lambda *a: pytest.fail("つないではいけない"))
    if env:
        monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", env)
    code, result = _run(tmp_path, *steps, **raw)
    assert code == 1 and message in result["error"]
    if message != "専用です":
        assert any(message in f.message for f in check_text((tmp_path / "llms.txt").read_text(encoding="utf-8"))[1])


def test_scripts_cannot_use_it(tmp_path):
    _saved()
    code, result = _run(tmp_path, type="script", command="python -c pass")
    assert code == 1 and "browser-control の操作に書き換えて" in result["error"]


def test_token_is_never_shown(capsys):
    _saved()
    assert main(["login"]) == 0
    shown = capsys.readouterr().out
    assert "許可を省く" in shown and TOKEN not in shown
    assert TOKEN not in repr(session.find("portal")) and session.find("portal").clean(f"x {TOKEN}") == "x ***"
    assert main(["logout", "portal"]) == 0
    assert "Rotate token" in capsys.readouterr().out and session.find("portal") is None


@pytest.mark.parametrize("answers", [["n"], [""], ["y", "short"]])
def test_nothing_is_saved_without_a_yes(tmp_path, monkeypatch, answers, capsys):
    _profiles(tmp_path, Default="仕事")
    monkeypatch.setattr("builtins.input", lambda *a: answers[0])
    monkeypatch.setattr("getpass.getpass", lambda *a: answers[1])
    monkeypatch.setattr(profile, "connect", lambda *a: pytest.fail("つないではいけない"))
    assert main(["login", "portal", "--url", "https://app.example.com/", "--profile", "chrome", "--no-ask"]) == 2
    shown = capsys.readouterr()
    assert "Chrome の「仕事」" in shown.out and "app.example.com だけ" in shown.out
    assert session.find("portal") is None


# 本人のブラウザと SSO


class _Sso(BaseHTTPRequestHandler):
    """app.localhost（業務画面）と sso.localhost（ログイン基盤）。ブラウザからは別のサイトに見える。"""

    def log_message(self, *args):
        pass

    def _send(self, body="", status=200, **headers):
        data = body.encode()
        self.send_response(status)
        for key, value in {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(data)), **headers}.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        s, url = self.server, urlsplit(self.path)
        length = int(self.headers["Content-Length"] or 0)
        query = {k: v[0] for k, v in parse_qs(url.query or self.rfile.read(length).decode()).items()}
        cookies = self.headers["Cookie"] or ""
        if self.headers["Host"].startswith("sso."):
            if url.path == "/signin" and query.get("password") == "dummy-password":
                return self._send("<p id=done>ログインしました</p>", Set_Cookie=f"sso={s.sso}; HttpOnly; SameSite=Lax")
            if url.path == "/stay":
                return self._send("<p id=who>SSO</p>")
            if s.sso not in cookies:
                return self._send("<form action=/signin><input name=password type=password><button>ログイン</button></form><p id=who>SSO</p>")
            code = secrets.token_hex(16)
            s.codes.add(code)
            if s.by_post:  # SAML でよくある、画面を開いてから自動で送る形
                form = f"<form method=post action='{s.app}/callback'><input type=hidden name=code value={code}></form>"
                return self._send(f"<p id=who>SSO</p>{form}<script>setTimeout(() => document.forms[0].submit(), 300)</script>")
            return self._send(status=302, Location=f"{s.app}/callback?{urlencode({'code': code})}")
        if url.path == "/callback" and query.get("code") in s.codes:
            s.codes.remove(query["code"])
            return self._send(status=302, Location="/", Set_Cookie=f"app={s.session}; HttpOnly; SameSite=Lax")
        if s.session not in cookies:
            return self._send(status=302, Location=f"{s.idp}/authorize")
        if url.path == "/save":
            s.memos.append(query["memo"])
        self._send(
            f"<!doctype html><title>残高</title><p id=who>山田さん</p><input type=hidden value={s.session}><i id=memo>{query.get('memo', '')}</i>"
            f"<form action=/save><input id=text name=memo><button id=save>登録</button></form><a id=out href='{s.idp}/stay'>外へ</a>"
            f"<script>localStorage.setItem('key', '{s.key}'); document.body.append(localStorage.getItem('key'))</script>"
        )

    do_POST = do_GET


@pytest.fixture
def sso():
    with ThreadingHTTPServer(("127.0.0.1", 0), _Sso) as server:
        server.daemon_threads = True
        server.app, server.idp = (f"http://{name}.localhost:{server.server_address[1]}" for name in ("app", "sso"))
        server.sso, server.session, server.key = (f"dummy-{name}-0123456789abcdef" for name in ("sso", "session", "storage"))
        server.codes, server.memos, server.by_post = set(), [], True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


class _Person(threading.Thread):
    """普段のブラウザを開いている本人。bykilt と同時に動くので、別のスレッドで動かす。"""

    def __init__(self, folder):
        super().__init__(daemon=True)
        self.folder, self.allow, self.asked, self.todo = folder, True, 0, queue.Queue()
        self.exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")

    def run(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            self.exe = self.exe or p.chromium.executable_path
            if sys.platform == "linux":  # Playwright の Chromium は、Ubuntu 24.04 では保護（sandbox）つきで起動できない
                start = Path(self.folder) / "chromium.sh"
                start.write_text(f'#!/bin/sh\nexec "{self.exe}" --no-sandbox "$@"\n', encoding="utf-8")
                start.chmod(0o755)
                self.exe = str(start)
            args = [f"--load-extension={EXTENSION}", f"--disable-extensions-except={EXTENSION}"]
            context = p.chromium.launch_persistent_context(
                self.folder, executable_path=self.exe, headless=False, args=args, ignore_default_args=["--disable-extensions"]
            )
            while True:
                try:
                    work, answer = self.todo.get_nowait()
                except queue.Empty:
                    context.pages[0].wait_for_timeout(50)
                    self._answer(context)
                    continue
                if work is None:
                    context.close()
                    answer.put(None)
                    return
                try:
                    answer.put(work(context))
                except Exception as e:
                    answer.put(e)

    def _answer(self, context):
        for page in context.pages:
            button = page.get_by_role("button", name="Allow")
            if "/connect.html" in page.url and self.allow and button.count():
                self.asked += 1
                button.click()
                context.pages[0].wait_for_timeout(300)

    def do(self, work):
        answer = queue.Queue()
        self.todo.put((work, answer))
        result = answer.get(timeout=60)
        if isinstance(result, Exception):
            raise result
        return result

    def sign_in(self, idp):
        def work(context):
            page = context.pages[0]
            page.goto(idp)
            page.fill("[name=password]", "dummy-password")
            page.click("button")
            page.wait_for_selector("#done")

        self.do(work)

    def token(self):
        def work(context):
            page = context.new_page()
            page.goto("chrome-extension://mmlmfjhmonkocbjadbfplnigmagldckm/manage.html")
            text = page.inner_text(".auth-token-code")
            page.close()
            return text

        return self.do(work)

    def tabs(self):
        return self.do(lambda context: [page.url for page in context.pages])


@pytest.fixture
def person(monkeypatch):
    assert EXTENSION, "BYKILT_TEST_EXTENSION に、作った拡張機能のフォルダを指定してください"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        me = _Person(folder)
        me.start()
        me.tabs()  # 開き終わるまで待つ
        # 使うのは本物の経路。ブラウザの実行ファイルとプロファイルの場所だけを、テスト用のものに変える
        where = urlencode({"executablePath": me.exe, "userDataDir": folder}, quote_via=quote)
        monkeypatch.setattr(profile, "_endpoint", lambda name: f"extension://chromium/{name.split('/')[1]}?{where}")
        monkeypatch.setattr(profile, "_data_folder", lambda browser: Path(folder))
        monkeypatch.setattr(profile, "ASK_SECONDS", 30)
        monkeypatch.setattr("builtins.input", lambda *a: "y" if a else time.sleep(2) or "")
        yield me
        me.do(None)


def _login(sso, *more):
    return main(["login", "portal", "--url", sso.app + "/", "--profile", "chrome/Default", *more])


SEE = {"action": "extract_content", "selectors": [{"selector": "#who"}, {"selector": "#memo"}, {"selector": "body", "fields": ["html"]}]}


def _seen(result):
    (path,) = [o for o in result["outputs"] if "extract" in o]
    return [r["items"][0] for r in json.loads(Path(path).read_text(encoding="utf-8"))["results"]]


def _everything(tmp_path, *shown):
    return repr(shown).encode() + b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and "logins" not in p.parts)


@needs_browser
@pytest.mark.parametrize("by_post", [True, False])
def test_signed_in_profile_opens_the_protected_page(sso, person, tmp_path, capsys, by_post):
    sso.by_post = by_post
    person.sign_in(sso.idp)
    before = person.tabs()
    assert _login(sso) == 0, capsys.readouterr()
    write = [{"action": "fill_form", "selector": "#text", "value": "承認"}, {"action": "click", "selector": "#save"}]
    code, result = _run(tmp_path, {"action": "command", "url": sso.app + "/"}, *write, SEE, {"action": "screenshot"})
    assert code == 0, result
    who, memo, html = _seen(result)
    assert (who["text"], memo["text"], sso.memos) == ("山田さん", "承認", ["承認"])
    assert person.asked == 2  # ログインの登録と実行で、1回ずつ本人が許可した
    assert "***" in html["html"]
    assert any(o.endswith("browser-profile.log") for o in result["outputs"])
    saved = session.find("portal")
    assert saved.state == {"cookies": [], "origins": [], "token": ""}
    everything = _everything(tmp_path, capsys.readouterr(), result, saved)
    for value in (sso.sso, sso.session, sso.key):
        assert value.encode() not in everything
    assert person.tabs() == before  # 本人のタブはそのまま。開いたタブは閉じる


@needs_browser
def test_without_the_profile_the_page_is_closed(sso, person, tmp_path):
    person.sign_in(sso.idp)
    page = [{"action": "command", "url": sso.app + "/"}, SEE]
    llms = tmp_path / "llms.txt"
    llms.write_text(json.dumps({"actions": [{"name": "demo", "type": "browser-control", "flow": page}]}), encoding="utf-8")
    outputs = run_flow(load(llms)[0], {}, tmp_path, True, False)
    assert "山田さん" not in Path(outputs[0]).read_text(encoding="utf-8")


@needs_browser
def test_unattended_batch_needs_no_click(sso, person, tmp_path, monkeypatch, capsys):
    person.sign_in(sso.idp)
    key = person.token()
    monkeypatch.setattr("getpass.getpass", lambda *a: key)
    assert _login(sso, "--no-ask") == 0, capsys.readouterr()
    person.allow = False
    flow = [
        {"action": "command", "url": sso.app + "/"},
        {"action": "fill_form", "selector": "#text", "value": "${params.memo}"},
        {"action": "click", "selector": "#save"},
        {"action": "wait_for", "selector": "#memo:text('${params.memo}')"},
    ]
    action = {"name": "demo", "type": "browser-control", "login": "portal", "params": [{"name": "memo", "required": True}], "flow": flow}
    (tmp_path / "llms.txt").write_text(json.dumps({"actions": [action]}), encoding="utf-8")
    with (tmp_path / "rows.csv").open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([["memo"], ["a1"], ["a2"]])
    where = ["--llms", str(tmp_path / "llms.txt"), "--artifacts", str(tmp_path / "a")]
    assert main([*where, "batch", "demo", "--csv", str(tmp_path / "rows.csv"), "--yes"]) == 0, capsys.readouterr()
    assert sso.memos == ["a1", "a2"] and person.asked == 0
    assert key.split("=")[1].encode() not in _everything(tmp_path, capsys.readouterr())

    # 画面からも、AI アプリからも、同じように動く
    look = [{"action": "command", "url": sso.app + "/"}, SEE]
    text = json.dumps({"actions": [{"name": "look", "type": "browser-control", "login": "portal", "effect": "read", "flow": look}]})
    with ui(tmp_path, text) as url:
        status, body = request(url + "/run/look", {}, Origin=url)
    assert status == 200 and "extract-02.json" in body, body
    if sys.version_info >= (3, 11):  # 公式 SDK は 3.11 以上
        called = _call(_server(tmp_path / "llms.txt"), "look")
        assert not called.is_error and called.structured_content["ok"], called
    assert person.asked == 0

    # 拡張機能の鍵が変わったら、つながらない
    saved = session.find("portal")
    saved.state["token"] = "x" * 43
    session.save(saved)
    monkeypatch.setattr(profile, "TOKEN_SECONDS", 3)
    code, result = _run(tmp_path, {"action": "command", "url": sso.app + "/"})
    assert code == 1 and "--no-ask でやり直して" in result["error"]


@needs_browser
def test_run_stops_when_the_person_does_not_allow(sso, person, tmp_path, monkeypatch):
    person.sign_in(sso.idp)
    _saved(sso.app + "/", token="")
    person.allow = False
    monkeypatch.setattr(profile, "ASK_SECONDS", 3)
    code, result = _run(tmp_path, {"action": "command", "url": sso.app + "/"}, SEE)
    assert code == 1 and "許可されなかった" in result["error"]


@needs_browser
def test_other_sites_are_neither_read_nor_operated(sso, person, tmp_path, capsys):
    # SSO のログインが切れている。ログイン画面にも同じ #who があるが、読まない
    _saved(sso.app + "/", token="")
    code, result = _run(tmp_path, {"action": "command", "url": sso.app + "/", "timeout": 2}, SEE)
    assert code == 1 and "いまの画面は sso.localhost" in result["error"], result
    assert not list(Path(result["run_dir"]).glob("*.html"))

    # 途中でほかのサイトへ移っても同じ
    person.sign_in(sso.idp)
    leave = [{"action": "click", "selector": "#out"}, {**SEE, "timeout": 2}]
    code, result = _run(tmp_path, {"action": "command", "url": sso.app + "/"}, *leave)
    assert code == 1 and "手順 3" in result["error"] and "いまの画面は sso.localhost" in result["error"], result
    assert sso.sso.encode() not in _everything(tmp_path, capsys.readouterr(), result)


# 操作する直前に、画面がほかのサイトへ移ったとき（拡張機能がなくても確かめられる）


@pytest.fixture
def moving():
    """押すと少し後にほかのサイトへ移る画面。移った先にも、同じ名前の欄がある。"""
    typed = []

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/typed"):
                typed.append(self.path)
            there = f"http://localhost:{self.server.server_address[1]}/there"
            here = f"<button id=go onclick=\"setTimeout(() => location.href = '{there}', 300)\">go</button>"
            redraw = "<div id=box><input id=again></div>"
            other = "<input id=memo oninput=\"fetch('/typed')\"><button id=ok onclick=\"fetch('/typed')\">ok</button><select id=s onchange=\"fetch('/typed')\"><option>a<option>b</select>"
            body = (other if self.path == "/there" else here + redraw).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    playwright = pytest.importorskip("playwright.sync_api")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(**launch_options(True))
        page = browser.new_page()
        page.goto(url)
        only = profile.OnSite(page, session.Login("portal", url, ["127.0.0.1"], 8))
        only.set_default_timeout(2000)
        yield only, page, typed
        browser.close()
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("step", [("fill", "#memo", "秘密"), ("click", "#ok"), ("select_option", "#s", "b")])
def test_nothing_is_typed_after_moving_to_another_site(moving, step):
    only, page, typed = moving
    only.click("#go")
    with pytest.raises(ActionError, match="いまの画面は localhost"):
        getattr(only, step[0])(*step[1:])  # 呼んだときは、まだ元のサイトにいる
    page.wait_for_timeout(200)
    assert page.url.endswith("/there") and typed == []


def test_redrawn_element_is_found_again(moving, monkeypatch):
    only, page, _ = moving
    checks = []

    def redraw_once(*args):
        """要素をつかんだ直後に、画面が描き直されて要素が入れ替わる。"""
        checks.append(args)
        if len(checks) == 1:
            page.evaluate("box.innerHTML = '<input id=again>'")
        return False

    monkeypatch.setattr(profile, "off_site", redraw_once)
    only.fill("#again", "x")
    assert page.input_value("#again") == "x"
    assert len(checks) == 2, "つかみ直していない"
