"""Windows に入っている実物の Edge で、Playwright のブラウザも ffmpeg もない PC と同じ条件で動かす。"""

import csv
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bykilt import session
from bykilt.cli import main

EDGE = Path(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe")

if os.name != "nt":
    pytest.skip("Windows の Edge で確かめる", allow_module_level=True)
if not EDGE.is_file() and not os.environ.get("CI"):  # CI では飛ばさず、失敗として知らせる
    pytest.skip("Edge が入っていない", allow_module_level=True)
pytest.importorskip("playwright")

COOKIE = "dummy-cookie-0123456789"
FORM = """<!doctype html><meta charset=utf-8><title>受付</title>
<label>氏名<input id=name></label><label>パスワード<input id=pw type=password></label>
<label>支店<select id=branch><option value=001>本店</option><option value=002>大阪支店</option></select></label>
<label>書類<input id=file type=file></label>
<button id=go>送信</button><a id=save href=/report.csv>保存</a><p id=out></p><p id=browser></p>
<table id=t><tr><th>支店</th><th>残高</th></tr><tr><td>本店</td><td>1,000</td></tr></table>
<script>
const $ = id => document.getElementById(id);
$('browser').textContent = navigator.userAgent;
$('go').onclick = async () => $('out').textContent =
  [$('name').value, $('pw').value, $('branch').value, $('file').files[0].name, await $('file').files[0].text()].join('/');
</script>"""

# Playwright codegen が書き出す形。最後の3行だけ、結果を確かめるために足した
RECORDED = '''import re
from playwright.sync_api import Playwright, sync_playwright, expect


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("URL/")
    page.get_by_role("textbox", name="氏名").click()
    page.get_by_role("textbox", name="氏名").fill("山田")
    page.get_by_role("textbox", name="パスワード").fill("dummy-pw-1")
    page.get_by_label("支店").select_option("001")
    page.get_by_label("書類").set_input_files("FILE")
    page.get_by_role("button", name="送信").click()
    expect(page.locator("#out")).to_contain_text("申請書")
    with page.expect_download() as download_info:
        page.get_by_role("link", name="保存").click()
    download = download_info.value
    folder = os.environ["BYKILT_RUN_DIR"]
    download.save_as(os.path.join(folder, "saved.csv"))
    page.locator("body").screenshot(path=os.path.join(folder, "page.png"))
    open(os.path.join(folder, "got.txt"), "w", encoding="utf-8").write(page.locator("#out").inner_text() + "\\n" + page.locator("#browser").inner_text())

    # ---------------------
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)
'''


class _Site(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        headers, body = {"Content-Type": "text/html; charset=utf-8"}, FORM
        if self.path == "/report.csv":
            headers = {"Content-Type": "text/csv", "Content-Disposition": "attachment; filename*=UTF-8''%E6%AE%8B%E9%AB%98.csv"}
            body = "支店,残高\n本店,1000\n"
        elif self.path == "/login":
            headers["Set-Cookie"] = f"sid={COOKIE}; HttpOnly"
            body = "<!doctype html><script>localStorage.setItem('key', 'dummy-storage-0123456789')</script>"
        elif self.path == "/me":
            who = "山田さん" if COOKIE in (self.headers["Cookie"] or "") else "ログインしてください"
            body = f"<!doctype html><p id=who>{who}</p><p id=key></p><script>key.textContent = localStorage.getItem('key')?.length</script>"
        self.send_response(200)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture
def site():
    with ThreadingHTTPServer(("127.0.0.1", 0), _Site) as server:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_address[1]}"
        server.shutdown()


@pytest.fixture(autouse=True)
def edge_only_pc(tmp_path, monkeypatch):
    assert EDGE.is_file(), f"Edge がありません: {EDGE}"
    monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", str(EDGE))
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "no-browsers"))
    monkeypatch.delenv("BYKILT_ALLOW_DOMAINS", raising=False)
    monkeypatch.delenv("BYKILT_APPROVED", raising=False)
    monkeypatch.setattr(session, "folder", lambda: tmp_path / "logins")


@pytest.fixture
def bykilt(tmp_path, capsys):
    """使う人と同じ `bykilt run` で動かし、結果を返す。"""

    def run(name, *args):
        capsys.readouterr()
        code = main(["--llms", str(tmp_path / "llms.txt"), "--artifacts", str(tmp_path / "artifacts"), "run", name, "--json", *args])
        result = json.loads(capsys.readouterr().out)
        assert (code == 0) == result["ok"]
        return result

    return run


def _actions(tmp_path, *actions):
    (tmp_path / "llms.txt").write_text(json.dumps({"actions": list(actions)}, ensure_ascii=False), encoding="utf-8")


def _file(tmp_path):
    path = tmp_path / "申請書.txt"
    path.write_text("内容", encoding="utf-8")
    return path


@pytest.mark.parametrize("shown", [False, True], ids=["画面なし", "画面あり"])
def test_recorded_script(site, bykilt, tmp_path, monkeypatch, shown):
    script = tmp_path / "myscript" / "flow.py"
    script.parent.mkdir()
    script.write_text(RECORDED.replace("URL", site).replace("FILE", str(_file(tmp_path)).replace("\\", "\\\\")), encoding="utf-8")
    assert main(["--llms", str(tmp_path / "llms.txt"), "record", site, "--name", "flow", "--from-script", str(script)]) == 0
    monkeypatch.setenv("BYKILT_FLOW_PASSWORD", "from-env")

    result = bykilt("flow", "--input", "佐藤 花子", *(["--headed"] if shown else []))
    assert result["ok"], result
    run_dir = Path(result["run_dir"])
    values, browser = (run_dir / "got.txt").read_text(encoding="utf-8").splitlines()
    assert values == "佐藤 花子/from-env/001/申請書.txt/内容"
    assert "Edg/" in browser
    assert "本店,1000" in (run_dir / "saved.csv").read_text(encoding="utf-8")
    assert (run_dir / "page.png").read_bytes().startswith(b"\x89PNG")
    assert "ffmpeg" in (run_dir / "recording-skipped.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("limited", [False, True], ids=["制限なし", "サイトを制限"])
def test_flow(site, bykilt, tmp_path, limited):
    flow = [
        {"action": "command", "url": site + "/"},
        {"action": "fill_form", "selector": "#name", "value": "山田"},
        {"action": "select", "selector": "#branch", "value": "大阪支店"},
        {"action": "upload", "selector": "#file", "path": str(_file(tmp_path))},
        {"action": "click", "selector": "#go"},
        {"action": "wait_for", "selector": "#out:has-text('内容')"},
        {"action": "extract_content", "selectors": ["#out", "#browser"]},
        {"action": "download", "selector": "#save"},
        {"action": "extract_table", "selector": "#t"},
        {"action": "screenshot"},
    ]
    _actions(tmp_path, {"name": "demo", "type": "browser-control", "flow": flow, **({"allow_domains": ["127.0.0.1"]} if limited else {})})
    result = bykilt("demo")
    assert result["ok"], result
    run_dir = Path(result["run_dir"])
    out, browser = json.loads((run_dir / "extract-07.json").read_text(encoding="utf-8"))["results"]
    assert out["items"][0]["text"] == "山田//002/申請書.txt/内容"
    assert "Edg/" in browser["items"][0]["text"]
    assert "本店,1000" in (run_dir / "download-08-残高.csv").read_text(encoding="utf-8")
    with (run_dir / "table-09.csv").open(encoding="utf-8-sig", newline="") as f:
        assert list(csv.reader(f)) == [["支店", "残高"], ["本店", "1,000"]]
    assert (run_dir / "screenshot-10.png").read_bytes().startswith(b"\x89PNG")


def test_login_is_saved_and_reused(site, bykilt, tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda: time.sleep(1) or "")  # 人がログインして Enter を押すまで
    assert main(["login", "portal", "--url", site + "/login"]) == 0

    action = {"type": "browser-control", "flow": [{"action": "command", "url": site + "/me"}, {"action": "extract_content", "selectors": ["#who", "#key"]}]}
    _actions(tmp_path, {"name": "me", "login": "portal", **action}, {"name": "guest", **action})
    for name, expected in (("me", ["山田さん", "24"]), ("guest", ["ログインしてください", ""])):
        result = bykilt(name)
        assert result["ok"], result
        got = json.loads((Path(result["run_dir"]) / "extract-02.json").read_text(encoding="utf-8"))["results"]
        assert [r["items"][0]["text"] for r in got] == expected
