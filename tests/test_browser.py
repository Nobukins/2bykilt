import base64
import csv
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bykilt.actions import Action, ActionError
from bykilt.browser import domain_rules, run_flow, url_problem

pytest.importorskip("playwright")

PAGE = "<!doctype html><meta charset=utf-8><h1>受付</h1><input id=q disabled><button id=go>go</button>"


@pytest.fixture
def url(tmp_path):
    page = tmp_path / "page.html"
    page.write_text(PAGE, encoding="utf-8")
    return page.as_uri()


@pytest.fixture
def run_dir(tmp_path):
    path = tmp_path / "run"
    path.mkdir()
    return path


@pytest.fixture(autouse=True)
def no_global_limit(monkeypatch):
    monkeypatch.delenv("BYKILT_ALLOW_DOMAINS", raising=False)


def _run(steps, run_dir, record_video=False, **raw):
    action = Action("demo", "browser-control", raw={"flow": steps, **raw})
    return run_flow(action, {}, run_dir, True, record_video)


def test_failure_keeps_screen_and_names_the_step(url, run_dir):
    started = time.monotonic()
    with pytest.raises(ActionError) as e:
        _run([{"action": "command", "url": url}, {"action": "click", "selector": "#nope", "timeout": 0.5}], run_dir)
    assert time.monotonic() - started < 20  # 既定の30秒を待たない
    png, source = run_dir / "failure-02.png", run_dir / "failure-02.html"
    for part in ("手順 2", "click", "#nope", "500ms", str(png), str(source)):
        assert part in str(e.value)
    assert png.read_bytes().startswith(b"\x89PNG")
    assert "受付" in source.read_text(encoding="utf-8")


def test_timeout_applies_to_its_own_step_only(url, run_dir):
    late = "data:text/html,<script>setTimeout(()=>document.body.append(document.createElement('p')),1500)</script><b>x</b>"
    steps = [
        {"action": "command", "url": url},
        {"action": "wait_for", "selector": "#go", "timeout": "1"},
        {"action": "command", "url": late},
        {"action": "wait_for", "selector": "body:has(p)"},
    ]
    assert _run(steps, run_dir) == []


def test_command_wait_for_uses_timeout(url, run_dir):
    with pytest.raises(ActionError, match="待った要素: #nope"):
        _run([{"action": "command", "url": url, "wait_for": "#nope", "timeout": 0.5}], run_dir)


def test_failure_does_not_show_typed_value(url, run_dir):
    with pytest.raises(ActionError) as e:
        _run(
            [
                {"action": "command", "url": url},
                {"action": "fill_form", "selector": "#q", "value": 'himitsu"1', "timeout": 0.5},
            ],
            run_dir,
        )
    assert "手順 2" in str(e.value)
    assert "himitsu" not in str(e.value)


@pytest.mark.parametrize("value", [0, -1, "abc", "nan", [1]])
def test_bad_timeout_is_rejected(run_dir, value):
    with pytest.raises(ActionError, match="手順 1 の timeout"):
        _run([{"action": "scroll_to_bottom", "timeout": value}], run_dir)


def test_without_ffmpeg_runs_without_video(url, run_dir, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    from bykilt.browser import launch_options

    with sync_playwright() as p:
        exe = launch_options(True).get("executable_path") or p.chromium.executable_path
    # Chromium はそのまま、ffmpeg だけが見つからない状態にする
    monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", exe)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty"))
    note, shot = _run([{"action": "command", "url": url}, {"action": "screenshot"}], run_dir, record_video=True)
    assert note == str(run_dir / "recording-skipped.log")
    assert "ffmpeg" in (run_dir / "recording-skipped.log").read_text(encoding="utf-8")
    assert shot.endswith("screenshot-02.png")
    assert not list(run_dir.glob("*.webm"))


def test_recording_has_short_name(url, run_dir):
    outputs = _run([{"action": "command", "url": url}], run_dir, record_video=True)
    if outputs == [str(run_dir / "recording-skipped.log")]:
        pytest.skip("録画できない環境")
    assert outputs == [str(run_dir / "recording.webm")]
    assert [p.name for p in run_dir.iterdir()] == ["recording.webm"]


# 業務画面の手順

BUSINESS = """<!doctype html><meta charset=utf-8>
<select id=branch><option value="">-</option><option value=001>本店</option><option value=002>大阪支店</option></select>
<select id=many multiple><option>a</option><option>b</option><option>c</option></select>
<input type=file id=file multiple hidden>
<a id=save download="残高 一覧.csv" href="data:text/csv,1">保存</a><button id=none>何も起きない</button>
<table id=t><tr><th>支店</th><th colspan=2>残高</th></tr>
<tr><td rowspan=2>本店</td><td>1,000</td><td>円</td></tr><tr><td>"-5"</td><td>改行<br>あり</td></tr></table>
<p id=out></p>
<script>
const show = () => out.textContent = [branch.value, [...many.selectedOptions].map(o => o.value), [...file.files].map(f => f.name)].join('|');
for (const e of [branch, many, file]) e.onchange = show;
</script>"""


@pytest.fixture
def business(tmp_path):
    page = tmp_path / "business.html"
    page.write_text(BUSINESS, encoding="utf-8")
    return {"action": "command", "url": page.as_uri()}


@pytest.mark.parametrize("value", ["002", "大阪支店"])
def test_select_and_upload(business, run_dir, tmp_path, value):
    files = [tmp_path / "a.txt", tmp_path / "b.txt"]
    for f in files:
        f.write_text("x", encoding="utf-8")
    steps = [
        business,
        {"action": "select", "selector": "#branch", "value": value},
        {"action": "select", "selector": "#many", "value": ["a", "c"]},
        {"action": "upload", "selector": "#file", "path": [str(f) for f in files]},
        {"action": "extract_text", "selector": "#out"},
    ]
    (out,) = _run(steps, run_dir)
    assert "002|a,c|a.txt,b.txt" in open(out, encoding="utf-8").read()


def test_upload_missing_file_stops_before_opening(run_dir):
    with pytest.raises(ActionError, match="手順 1: 添付するファイルがありません: none.txt"):
        _run([{"action": "upload", "selector": "#file", "path": "none.txt"}], run_dir)
    assert not list(run_dir.iterdir())


def test_download_is_saved(business, run_dir):
    (path,) = _run([business, {"action": "download", "selector": "#save"}], run_dir)
    assert path == str(run_dir / "download-02-残高 一覧.csv")
    assert open(path, encoding="utf-8").read() == "1"


def test_download_that_does_not_start(business, run_dir):
    with pytest.raises(ActionError, match="ダウンロードが始まりません"):
        _run([business, {"action": "download", "selector": "#none", "timeout": 0.5}], run_dir)


def test_extract_table_keeps_columns_aligned(business, run_dir):
    (path,) = _run([business, {"action": "extract_table", "selector": "#t"}], run_dir)
    assert path.endswith("table-02.csv")
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert rows == [["支店", "残高", ""], ["本店", "1,000", "円"], ["", '"-5"', "改行\nあり"]]


def test_extract_table_needs_a_table(business, run_dir):
    with pytest.raises(ActionError, match="表（table 要素）ではありません"):
        _run([business, {"action": "extract_table", "selector": "#out"}], run_dir)


# 開けるサイトの制限。同じサーバーを、許した名前 127.0.0.1 と許していない名前 localhost で呼び分ける


class _Site(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.hits.append((self.headers["Host"].split(":")[0], self.path))
        body, kind, status = self.server.pages.get(self.path, "ok"), "text/html; charset=utf-8", 200
        extra = {"Access-Control-Allow-Origin": "*"}
        if self.path == "/redirect":
            status, extra["Location"] = 302, self.server.outside + "/redirected"
        elif self.path.endswith(".js"):
            kind = "text/javascript"
        elif self.path == "/file":
            extra["Content-Disposition"] = 'attachment; filename="report.csv"'
        data = body.encode()
        self.send_response(status)
        for key, value in {"Content-Type": kind, **extra}.items():
            self.send_header(key, value)
        if self.path == "/chunked":
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(data), data))
            return
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        self.server.pages["/posted"] = self.rfile.read(size).decode()
        self.path = "/posted"
        self.do_GET()


@pytest.fixture
def site():
    with ThreadingHTTPServer(("127.0.0.1", 0), _Site) as server:
        server.daemon_threads = True
        port = server.server_address[1]
        server.hits, server.pages = [], {}
        server.inside, server.outside = f"http://127.0.0.1:{port}", f"http://localhost:{port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


def _outside_hits(site):
    return [path for host, path in site.hits if host == "localhost"]


ESCAPES = {
    "画像": "<img src='OUT/x'>",
    "埋め込みページ": "<iframe src='OUT/x'></iframe>",
    "fetch": "<script>fetch('OUT/x', {mode: 'no-cors'})</script>",
    "リダイレクトを追うfetch": "<script>fetch('/redirect', {mode: 'no-cors'})</script>",
    "sendBeacon": "<script>navigator.sendBeacon('OUT/x', 'secret')</script>",
    "WebSocket": "<script>new WebSocket('OUT/x'.replace('http', 'ws'))</script>",
    "Worker": "<script>new Worker('/worker.js')</script>",
    "Service Worker": "<script>navigator.serviceWorker.register('/sw.js')</script>",
    "別タブ": "<a id=go target=_blank href='OUT/x'>go</a>",
    "別タブのリダイレクト": "<a id=go target=_blank href='/redirect'>go</a>",
    "別タブの中の通信": "<a id=go target=_blank href='/popup'>go</a>",
}


def _escape(site, run_dir, body, **raw):
    fill_in = lambda text: text.replace("OUT", site.outside)  # noqa: E731
    site.pages.update({
        "/": fill_in("<!doctype html><meta charset=utf-8><button id=go>go</button>" * ("id=go" not in body) + body),
        "/worker.js": fill_in("fetch('OUT/x', {mode: 'no-cors'})"),
        "/sw.js": fill_in("fetch('OUT/x', {mode: 'no-cors'})"),
        "/popup": fill_in("<script>new WebSocket('OUT/x'.replace('http', 'ws'))</script>"),
    })
    steps = [
        {"action": "command", "url": site.inside + "/"},
        {"action": "click", "selector": "#go"},
        {"action": "command", "url": "data:text/html,<script>setTimeout(()=>document.write('<p>x</p>'),700)</script>"},
        {"action": "wait_for", "selector": "p"},
    ]
    # 最後のページは別タブを消さないので、700ミリ秒のあいだに裏の通信も終わる
    return _run(steps, run_dir, **raw)


@pytest.mark.parametrize("name", ESCAPES)
def test_outside_is_blocked_on_every_route(site, run_dir, name):
    (log,) = _escape(site, run_dir, ESCAPES[name], allow_domains=["127.0.0.1"])
    assert _outside_hits(site) == []
    assert (run_dir / "blocked-domains.log").read_text(encoding="utf-8").split() == [site.outside.removeprefix("http://")]
    assert log == str(run_dir / "blocked-domains.log")


def test_the_same_routes_do_reach_outside_without_the_limit(site, run_dir):
    """上のテストが、もともと通信しないページを見て成功していないことを確かめる。"""
    for name, body in ESCAPES.items():
        site.hits.clear()
        assert _escape(site, run_dir, body) == []
        assert _outside_hits(site), name


@pytest.mark.parametrize(
    "body",
    ["<a id=go href='OUT/x'>go</a>", "<a id=go href='/redirect'>go</a>", "<form method=post action='OUT/x'><button id=go>go</button></form>"],
)
def test_moving_outside_stops_the_action(site, run_dir, body):
    site.pages["/"] = body.replace("OUT", site.outside)
    steps = [
        {"action": "command", "url": site.inside + "/"},
        {"action": "click", "selector": "#go"},
        {"action": "wait_for", "selector": "#next", "timeout": 1},
    ]
    with pytest.raises(ActionError, match="許していないので止めた宛先: localhost:"):
        _run(steps, run_dir, allow_domains="127.0.0.1")
    assert _outside_hits(site) == []
    assert (run_dir / "blocked-domains.log").exists()


def test_redirect_on_open_is_blocked(site, run_dir):
    with pytest.raises(ActionError, match="手順 1（command）(.|\n)*止めた宛先: localhost:"):
        _run([{"action": "command", "url": site.inside + "/redirect"}], run_dir, allow_domains=["127.0.0.1"])
    assert _outside_hits(site) == []


STUN = "<script>const c = new RTCPeerConnection({iceServers: [{urls: 'stun:HOST'}]}); c.createDataChannel('x'); c.createOffer().then(o => c.setLocalDescription(o))</script>"


def test_webrtc_does_not_go_around_the_limit(site, run_dir):
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # 送信はしない。このPCの外向きのアドレスを知るだけ
        address = probe.getsockname()[0]
    except OSError:
        pytest.skip("ネットワークがない環境")
    finally:
        probe.close()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind((address, 0))
        udp.settimeout(0.5)
        body = STUN.replace("HOST", f"{address}:{udp.getsockname()[1]}")
        _escape(site, run_dir, body, allow_domains=["127.0.0.1"])
        with pytest.raises(TimeoutError):
            udp.recv(100)
        _escape(site, run_dir, body)
        try:
            udp.recv(100)
        except TimeoutError:
            pytest.skip("制限がなくても WebRTC の通信が起きない環境")


def test_allowed_site_works_as_usual(site, run_dir):
    site.pages.update({
        "/": "<form method=post action=/post><input id=q name=q><button id=go>go</button></form>",
        "/posted": "",
        "/links": "<p>x</p><a id=dl target=_blank href=/file>file</a><iframe src=/chunked></iframe>"
        "<script>new WebSocket(`ws://${location.host}/ws`)</script>",
        "/file": "a,b",
        "/chunked": "<b>chunked</b>",
    })
    steps = [
        {"action": "command", "url": site.inside + "/"},
        {"action": "fill_form", "selector": "#q", "value": "x" * 100000},
        {"action": "click", "selector": "#go"},
        {"action": "wait_for_navigation"},
        {"action": "extract_text", "selector": "body"},
        {"action": "command", "url": site.inside + "/links"},
        {"action": "download", "selector": "#dl"},
    ]
    text, saved = _run(steps, run_dir, allow_domains=["127.0.0.1"])
    assert "x" * 100000 in open(text, encoding="utf-8").read()
    assert open(saved, encoding="utf-8").read() == "a,b"
    assert {("127.0.0.1", "/chunked"), ("127.0.0.1", "/ws")} <= set(site.hits)


def test_env_limits_every_action_and_cannot_be_widened(site, run_dir, monkeypatch):
    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", "127.0.0.1, example.com")
    steps = [{"action": "command", "url": site.outside + "/"}]
    for raw in ({}, {"allow_domains": ["localhost"]}):
        with pytest.raises(ActionError, match="手順 1: URL は、許したサイトにありません: localhost"):
            _run(steps, run_dir, **raw)
    assert site.hits == []


@pytest.mark.parametrize("value", [None, [], "", ["https://example.com"], ["example.com:443"], ["*"], ["${params.host}"]])
def test_broken_limit_is_an_error_not_no_limit(run_dir, value):
    with pytest.raises(ActionError, match="allow_domains"):
        _run([{"action": "command", "url": "data:text/html,x"}], run_dir, allow_domains=value)


def test_empty_env_is_an_error(run_dir, monkeypatch):
    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", " ")
    with pytest.raises(ActionError, match="BYKILT_ALLOW_DOMAINS"):
        _run([{"action": "command", "url": "data:text/html,x"}], run_dir)


@pytest.mark.parametrize(
    "url,ok",
    [
        ("https://example.com/a", True),
        ("https://EXAMPLE.com.:8443/", True),
        ("https://www.example.com/", False),
        ("https://a.b.corp.example/", True),
        ("https://corp.example/", False),
        ("https://evilcorp.example/", False),
        ("https://example.com.evil.test/", False),
        ("https://example.com@evil.test/", False),
        ("https://evil.test\\@example.com/", False),
        ("https://evil.test/?example.com", False),
        ("https://日本語.jp/", True),
        ("http://[::1]:80/", True),
        ("file:///etc/hosts", False),
        ("file://server/share/a.html", False),
    ],
)
def test_domain_matching(url, ok):
    action = Action("a", "browser-control", raw={"allow_domains": ["example.com", "*.corp.example", "日本語.jp", "::1"]})
    assert (url_problem(url, domain_rules(action)) is None) is ok


@pytest.mark.parametrize("outside", [False, True])
def test_goes_through_the_company_proxy(site, run_dir, monkeypatch, outside):
    """社内プロキシがあればそこを通る。http と https（CONNECT）の両方。"""
    seen = []

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append((self.command, self.path, self.headers["Proxy-Authorization"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<p>via proxy</p>")

        def do_CONNECT(self):
            seen.append((self.command, self.path, self.headers["Proxy-Authorization"]))
            self.send_error(502)

    with ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
        for name in ("http_proxy", "https_proxy"):
            monkeypatch.setenv(name, f"http://me:p%40ss@127.0.0.1:{proxy.server_address[1]}")
        steps = [
            {"action": "command", "url": "http://app.test/a?b=1", "wait_for": "p"},
            {"action": "command", "url": "https://other.test/" if outside else "https://app.test/"},
        ]
        with pytest.raises(ActionError, match="許したサイトにありません" if outside else "手順 2"):
            _run(steps, run_dir, allow_domains=["app.test"])
        proxy.shutdown()
    auth = "Basic " + base64.b64encode(b"me:p@ss").decode()
    if outside:
        assert seen == []
    else:
        assert ("GET", "http://app.test/a?b=1", auth) in seen
        assert ("CONNECT", "app.test:443", auth) in seen
