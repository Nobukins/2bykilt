import ast
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

import pytest

from bykilt.browser import launch_options
from bykilt.ui import _LOCK, make_handler

ECHO = (
    "actions:\n"
    "  - name: echo\n"
    "    type: script\n"
    "    effect: read\n"
    "    description: あいさつ\n"
    "    params:\n"
    "      - name: who\n"
    "        required: true\n"
    "    command: python -c \"import sys; print('hello', sys.argv[1])\" ${params.who}\n"
)

FIELDS = (
    "actions:\n"
    "  - name: login\n"
    "    type: script\n"
    "    effect: read\n"
    "    params:\n"
    "      - name: user\n"
    "        default: 太郎\n"
    "        description: 社員の名前\n"
    "      - name: password\n"
    "        required: true\n"
    "        secret: true\n"
    "        default: himitsu-default\n"
    "    command: python -c \"import sys; print(sys.argv[1:])\" ${params.user} ${params.password}\n"
)

SLOW = (
    "actions:\n"
    "  - name: slow\n"
    "    type: script\n"
    "    effect: read\n"
    "    command: python -c \"import time; time.sleep(3); open('count.txt', 'a').write('x')\"\n"
    "  - name: other\n"
    "    type: script\n"
    "    effect: read\n"
    "    command: python -c \"print('other')\"\n"
)


@contextmanager
def ui(tmp_path, text, **kwargs):
    llms = tmp_path / "llms.txt"
    llms.write_text(text, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(llms, tmp_path / "a", headed=False, **kwargs))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def request(url, form=None, **headers):
    """(status, 本文) を返す。form があれば POST。"""
    data = None if form is None else urllib.parse.urlencode(form).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers)) as res:
            return res.status, res.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def runs(tmp_path):
    return list((tmp_path / "a").glob("runs/*"))


def test_ui_lists_and_runs_actions(tmp_path):
    with ui(tmp_path, ECHO) as base:
        _, index = request(base + "/")
        assert "echo" in index and "あいさつ" in index and "name='who'" in index

        status, page = request(base + "/run/echo", {"who": "bykilt 太郎"}, Origin=base)
        assert status == 200 and "成功" in page and "hello bykilt 太郎" in page

        link = page.split("href='/files/")[1].split("'")[0]
        assert "hello bykilt 太郎" in request(base + "/files/" + link)[1]

        outside = urllib.parse.quote(str(tmp_path / "llms.txt"))
        assert request(base + "/files/" + outside)[0] == 404, "artifacts の外のファイルが読めてしまった"


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:1"},  # 同じPCの別のポート
        {},  # Origin がない
        {"Origin": "http://evil.example", "Host": "evil.example"},  # 自分のドメインを 127.0.0.1 に向けた別サイト
        {"Origin": "http://[", "Host": "["},
    ],
)
def test_run_from_elsewhere_is_refused(tmp_path, headers):
    with ui(tmp_path, ECHO) as base:
        status, _ = request(base + "/run/echo", {"who": "x"}, **headers)
        assert status == 403
        assert runs(tmp_path) == []


def test_pages_are_only_served_to_own_host(tmp_path):
    with ui(tmp_path, ECHO, host="my-pc") as base:
        assert request(base + "/", Host="evil.example")[0] == 403
        for own in ("localhost:7788", "my-pc:7788", "192.168.1.5:7788", "[::1]:7788"):
            assert request(base + "/", Host=own)[0] == 200
            assert request(base + "/run/echo", {"who": "x"}, Host=own, Origin=f"http://{own}")[0] == 200


def test_defaults_are_values_and_secrets_are_masked(tmp_path):
    with ui(tmp_path, FIELDS) as base:
        _, index = request(base + "/")
        assert "<input type=text name='user' value='太郎'" in index
        assert "<span>社員の名前</span>" in index and "placeholder" not in index
        assert "<input type=password name='password' value=''" in index
        assert "himitsu-default" not in index

        def params(form):
            _, page = request(base + "/run/login", form, Origin=base)
            assert "成功" in page
            newest = max(runs(tmp_path), key=lambda d: d.stat().st_mtime_ns)
            assert json.loads((newest / "result.json").read_text(encoding="utf-8"))["params"]["password"] == "***"
            return ast.literal_eval((newest / "output.log").read_text(encoding="utf-8"))  # 実際に渡った引数

        # 見えていた既定値を消したら空のまま、伏せ字の欄は空なら既定値
        assert params({"user": "", "password": ""}) == ["", "himitsu-default"]


def ask(base, name, form=None):
    """「確認へ」を押し、(確認の画面, 「実行する」の宛先) を返す。"""
    status, page = request(f"{base}/run/{name}", form or {}, Origin=base)
    assert status == 200 and "まだ実行していません" in page
    return page, base + page.split("action='")[1].split("'")[0]


@pytest.mark.parametrize("effect, kind", [("write", "書き込む操作です"), (None, "effect の印がなく"), ("Read", "effect の印がなく")])
def test_write_runs_only_after_confirmation(tmp_path, effect, kind):
    text = FIELDS.replace("    effect: read\n", f"    effect: {effect}\n" if effect else "")
    with ui(tmp_path, text) as base:
        _, index = request(base + "/")
        assert "<button>確認へ</button>" in index and "<button>実行</button>" not in index

        page, confirm = ask(base, "login", {"user": "<b>花子\u202e", "password": "himitsu-typed"})
        assert kind in page and "操作「login」" in page
        assert "&lt;b&gt;花子\\u202e" in page, "見えない文字は記号に直して見せる"
        assert "***" in page and "himitsu" not in page
        assert runs(tmp_path) == []

        # 別サイトからと、でたらめな合言葉では動かない
        assert request(confirm, {}, Origin="https://evil.example")[0] == 403
        assert request(base + "/confirm/x", {}, Origin=base)[0] == 409
        assert runs(tmp_path) == []

        # 見せた値のまま動く。後から送った値は使わない
        status, page = request(confirm, {"user": "別人"}, Origin=base)
        assert status == 200 and "成功" in page
        [run_dir] = runs(tmp_path)
        assert "himitsu-typed" in (run_dir / "output.log").read_text(encoding="utf-8")
        assert "別人" not in (run_dir / "output.log").read_text(encoding="utf-8")

        # 再読み込みしても、もう一度は動かない
        status, page = request(confirm, {}, Origin=base)
        assert status == 409 and "使用済み" in page
        assert len(runs(tmp_path)) == 1


def test_confirmation_shows_defaults_and_blanks(tmp_path):
    with ui(tmp_path, FIELDS.replace("effect: read", "effect: write")) as base:
        page, _ = ask(base, "login")
        assert "<b class=value>太郎</b>" in page and "himitsu" not in page
        page, _ = ask(base, "login", {"user": ""})
        assert "user: <b class=value>（空欄）</b>" in page


def test_missing_value_is_refused_before_asking(tmp_path):
    with ui(tmp_path, ECHO.replace("effect: read", "effect: write")) as base:
        status, page = request(base + "/run/echo", {"who": ""}, Origin=base)
        assert status == 400 and "who" in page and "/confirm/" not in page


def test_confirmation_survives_while_another_action_runs(tmp_path):
    with ui(tmp_path, ECHO.replace("effect: read", "effect: write")) as base:
        _, confirm = ask(base, "echo", {"who": "x"})
        with _LOCK:
            status, page = request(confirm, {}, Origin=base)
            assert status == 409 and "実行中" in page and confirm[len(base):] in page
        assert runs(tmp_path) == []
        assert request(confirm, {}, Origin=base)[0] == 200
        assert len(runs(tmp_path)) == 1


def test_confirm_in_browser(tmp_path):
    from playwright.sync_api import sync_playwright

    with ui(tmp_path, ECHO.replace("effect: read", "effect: write")) as base, sync_playwright() as p:
        browser = p.chromium.launch(**launch_options(headless=True))
        page = browser.new_page()
        page.goto(base + "/")
        page.fill("[name=who]", "花子")
        page.click("button:text-is('確認へ')")
        page.click("text=実行しないで一覧に戻る")
        assert runs(tmp_path) == []

        page.fill("[name=who]", "花子")
        page.click("button:text-is('確認へ')")
        assert page.locator(".value").inner_text() == "花子"
        page.locator("form button").evaluate("b => { b.click(); b.click(); }")
        page.wait_for_selector("h1 .ok")
        assert "hello 花子" in page.inner_text("pre")
        assert len(runs(tmp_path)) == 1
        browser.close()


def test_running_state_and_no_double_press(tmp_path):
    from playwright.sync_api import sync_playwright

    with ui(tmp_path, SLOW) as base, sync_playwright() as p:
        browser = p.chromium.launch(**launch_options(headless=True))
        page = browser.new_page()
        page.goto(base + "/")
        running = page.locator("form[action='/run/slow'] .running")
        assert running.is_hidden()

        # 画面の切り替え待ちの間は Playwright から要素を調べられないので、画面の側から様子を送らせる
        page.evaluate(
            """() => setInterval(() => {
                const running = document.querySelector("form[action='/run/slow'] .running");
                const enabled = document.querySelectorAll("form button:enabled").length;
                console.log(`state: ${running.innerText} / 押せるボタン ${enabled}`);
            }, 100)"""
        )
        with page.expect_console_message(lambda m: m.text == "state: 実行中… 1 秒 / 押せるボタン 0"):
            page.locator("form[action='/run/slow'] button").evaluate("b => { b.click(); b.click(); }")

        # 別のタブから押しても、実行中は動かない
        status, body = request(base + "/run/other", {}, Origin=base)
        assert status == 409 and "実行中" in body

        page.wait_for_selector("h1 .ok")
        assert (tmp_path / "count.txt").read_text() == "x"

        page.go_back()
        assert page.locator("form button:enabled").count() == 2 and running.is_hidden()
        browser.close()


def test_confirm_shows_the_value_written_in_the_steps(tmp_path):
    text = (
        "actions:\n  - name: pay\n    type: script\n    params: [{name: amount}]\n"
        "    command: python -c \"import sys; print(sys.argv[1])\" ${params.amount|9999}\n"
    )
    with ui(tmp_path, text) as base:
        page = request(base + "/run/pay", {"amount": ""}, Origin=base)[1]
        assert "手順に書かれた値を使います: 9999" in page


def test_saved_files_never_run_inside_the_screen(tmp_path):
    folder = tmp_path / "a" / "runs"
    folder.mkdir(parents=True)
    active = "<svg xmlns='http://www.w3.org/2000/svg'><script>fetch('/')</script></svg>"
    with ui(tmp_path, ECHO) as base:
        for name in ("明細.svg", "a.xhtml", "a.xml", "a.XHT", "a.mht", "a.pdf", "a.htm", "a.js", "a"):
            (folder / name).write_text(active, encoding="utf-8")
            with urllib.request.urlopen(f"{base}/files/{urllib.parse.quote(str(folder / name))}") as res:
                assert res.headers["Content-Type"] == "application/octet-stream", name
                assert res.headers["Content-Disposition"].startswith("attachment;"), name
                assert res.headers["X-Content-Type-Options"] == "nosniff"
        for name, kind in (("a.html", "text/plain"), ("a.csv", "text/plain"), ("a.png", "image/png"), ("a.webm", "video/webm")):
            (folder / name).write_text(active, encoding="utf-8")
            with urllib.request.urlopen(f"{base}/files/{urllib.parse.quote(str(folder / name))}") as res:
                assert res.headers["Content-Type"].startswith(kind) and res.headers["Content-Disposition"] is None


def test_saved_svg_cannot_operate_the_screen(tmp_path):
    """本物のブラウザで開いても、保存したファイルの中のスクリプトは動かない。"""
    playwright = pytest.importorskip("playwright.sync_api")
    folder = tmp_path / "a" / "runs"
    folder.mkdir(parents=True)
    svg = folder / "x.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg'><script>fetch('/run/echo', {method: 'POST', body: 'who=evil'})</script></svg>",
        encoding="utf-8",
    )
    with ui(tmp_path, ECHO) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(**launch_options(True))
        page = browser.new_page()
        with page.expect_download():
            page.evaluate("url => { location.href = url }", f"{base}/files/{urllib.parse.quote(str(svg))}")
        page.wait_for_timeout(500)
        browser.close()
    assert not list(folder.glob("*/result.json"))


def test_only_the_browser_with_the_key_can_use_the_screen(tmp_path):
    key = "kagi-no-atai"
    with ui(tmp_path, ECHO, key=key) as base:
        port = base.rsplit(":", 1)[1]
        good, bad = f"other=1; bykilt_{port}={key}", f"bykilt_{port}=chigau"
        for headers in ({}, {"Cookie": bad}, {"Cookie": f"bykilt_1={key}"}):
            assert request(base + "/", **headers)[0] == 403
            assert request(base + "/?key=chigau", **headers)[0] == 403
            assert request(base + "/files/x", **headers)[0] == 403
            assert request(base + "/run/echo", {"who": "x"}, Origin=base, **headers)[0] == 403
        assert not (tmp_path / "a").exists()
        assert request(base + "/", Cookie=good)[0] == 200
        assert "成功" in request(base + "/run/echo", {"who": "x"}, Origin=base, Cookie=good)[1]
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(f"{base}/?key={key}") as res:
            assert res.url == base + "/", "鍵がアドレスに残った"
            assert "echo" in res.read().decode("utf-8")


def test_started_screen_always_has_a_key(tmp_path, monkeypatch, capsys):
    from bykilt import ui as module

    keys = []
    real = module.make_handler
    monkeypatch.setattr(module, "make_handler", lambda *a: keys.append(a[4]) or real(*a))
    monkeypatch.setattr(module.ThreadingHTTPServer, "serve_forever", lambda self: None)
    for _ in range(2):
        module.serve(tmp_path / "llms.txt", tmp_path / "a", port=0, open_browser=False)
    shown = capsys.readouterr().out
    assert keys[0] != keys[1] and all(len(k) >= 32 and f"/?key={k}" in shown for k in keys)
