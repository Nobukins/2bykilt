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
from bykilt.ui import make_handler

ECHO = (
    "actions:\n"
    "  - name: echo\n"
    "    type: script\n"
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
    "    command: python -c \"import time; time.sleep(3); open('count.txt', 'a').write('x')\"\n"
    "  - name: other\n"
    "    type: script\n"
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
