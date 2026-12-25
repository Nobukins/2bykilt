import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bykilt import session
from bykilt.actions import load
from bykilt.check import check_text, main

HEAD = "actions:\n  - name: a\n    type: browser-control\n    params:\n      - name: q\n    flow:\n"
OPEN = "      - {action: command, url: 'https://example.com/'}\n"


def _messages(text: str) -> list[str]:
    return [str(f) for f in check_text(text)[1]]


def _write(tmp_path: Path, text: str) -> str:
    llms = tmp_path / "llms.txt"
    llms.write_text(text, encoding="utf-8")
    return str(llms)


def test_repo_llms_txt_passes(capsys):
    assert main([str(Path(__file__).resolve().parents[1] / "llms.txt")]) == 0
    assert "問題は見つかりませんでした" in capsys.readouterr().out


def test_repo_actions_say_whether_they_write():
    actions = load(Path(__file__).resolve().parents[1] / "llms.txt")
    assert {a.name: a.raw.get("effect") for a in actions if a.raw.get("effect") not in ("read", "write")} == {}


@pytest.mark.parametrize(
    "step,expected",
    [
        ("{action: clik, selector: h1}", "知らない手順名"),
        ("{selector: h1}", "action（手順名）がありません"),
        ("{action: [click]}", "知らない手順名"),
        ("just text", "手順は"),
        ("{action: command}", "url がありません"),
        ("{action: command, url: example.com}", "url は https://"),
        ("{action: command, url: 'localhost:8080'}", "url は https://"),
        ("{action: command, url: 'https://example.com/', wait_until: loaded}", "wait_until"),
        ("{action: click}", "selector がありません"),
        ("{action: wait_for}", "selector がありません"),
        ("{action: fill_form, selector: h1}", "value がありません"),
        ("{action: select, value: x}", "selector がありません"),
        ("{action: select, selector: h1}", "value（選ぶ項目"),
        ("{action: upload, selector: h1}", "path（添付"),
        ("{action: upload, selector: h1, path: '${params.nope}'}", "未定義のパラメータ 'nope'"),
        ("{action: download}", "selector がありません"),
        ("{action: extract_table}", "selector がありません"),
        ("{action: keyboard_press}", "key がありません"),
        ("{action: extract_content}", "selector がありません"),
        ("{action: extract_content, selectors: h1}", "selectors はリスト"),
        ("{action: extract_content, selectors: [{label: x}]}", "selector がありません"),
        ("{action: extract_content, selectors: [{selector: h1, fields: [href]}]}", "fields は"),
        ("{action: fill_form, selector: h1, value: '${params.nope}'}", "未定義のパラメータ 'nope'"),
        ("{action: fill_form, selector: h1, value: '${params.nope|x}'}", "未定義のパラメータ 'nope'"),
        ("{action: fill_form, selector: h1, value: '${q}'}", "${params.q}"),
        ("{action: fill_form, selector: h1, value: '${params.my-q}'}", "書き方が正しくありません"),
    ],
)
def test_step_problems_name_action_and_step(step, expected):
    (message,) = _messages(HEAD + OPEN + f"      - {step}\n")
    assert message.startswith("NG  a 手順2")
    assert expected in message


@pytest.mark.parametrize(
    "step",
    [
        "{action: click, selector: h1, timeout: 5000}",
        "{action: fill_form, selector: h1, value: ''}",
        "{action: fill_form, selector: h1, value: '${params.q|x}'}",
        "{action: select, selector: h1, value: ''}",
        "{action: select, selector: h1, value: [a, 1]}",
        "{action: upload, selector: h1, path: [a.csv, '${params.q}']}",
        "{action: download, selector: h1}",
        "{action: extract_table, selector: h1}",
        "{action: keyboard_press, selector: Tab}",
        "{action: command, url: '${params.q}'}",
        "{action: extract_text, selector: h1}",
        "{action: extract_content, selectors: [h1, {selector: h2, fields: text}]}",
    ],
)
def test_valid_steps_pass(step):
    assert _messages(HEAD + OPEN + f"      - {step}\n") == []


def test_selector_before_opening_a_page():
    (message,) = _messages(HEAD + "      - {action: click, selector: h1}\n" + OPEN)
    assert "手順1 (click)" in message and "より前" in message


def _limited(domains: str, url: str) -> list[str]:
    return _messages((HEAD + f"      - {{action: command, url: '{url}'}}\n").replace("    flow:", f"    allow_domains: {domains}\n    flow:"))


def test_allow_domains():
    assert _limited("[example.com]", "https://example.com/") == []
    assert _limited("[example.com]", "https://${params.q}/") == []
    (message,) = _limited("[example.com]", "https://www.example.com/")
    assert "手順1 (command)" in message and "許したサイトにありません: www.example.com" in message
    for broken in ("", "[]", "['https://example.com/']", "['${params.q}']"):
        (message,) = _limited(broken, "https://example.com/")
        assert message.startswith("NG  a: allow_domains")


def test_allow_domains_refuses_scripts():
    (message,) = _messages("actions:\n  - {name: s, type: script, command: echo, allow_domains: [example.com]}\n")
    assert "allow_domains" in message and "実行を断ります" in message


def test_global_limit_is_noted_for_scripts(monkeypatch):
    text = "actions:\n  - {name: s, type: script, command: echo}\n"
    assert _messages(text) == []
    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", "example.com")
    (message,) = _messages(text)
    assert message.startswith("--") and "BYKILT_ALLOW_DOMAINS" in message


def _with_login(name: str) -> list[str]:
    return _messages((HEAD + OPEN).replace("    flow:", f"    login: {name}\n    flow:"))


def test_login_name(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "folder", lambda: tmp_path / "logins")
    for left, name in ((3600, "portal"), (-1, "old")):
        session.save(session.Login(name, "https://example.com/", ["example.com"], 8, time.time() + left, {}))
    assert _with_login("portal") == []
    (message,) = _with_login("potral")
    assert message.startswith("--") and "「potral」" in message and "portal" in message.split("保存済み")[1]
    (message,) = _with_login("old")
    assert message.startswith("--") and "期限が切れています" in message
    (message,) = _with_login('"${params.q}"')
    assert message.startswith("NG")


def test_login_refuses_scripts():
    (message,) = _messages("actions:\n  - {name: s, type: script, command: echo, login: portal}\n")
    assert message.startswith("NG") and "login" in message and "実行を断ります" in message


def test_all_problems_are_listed_not_just_the_first():
    text = """
actions:
  - type: script
  - {name: t, type: magic}
  - {name: n}
  - {name: p, type: script, command: x, params: [q]}
  - {name: e, type: browser-control}
  - {name: s, type: script}
  - {name: s, type: script, command: "echo 'x"}
"""
    out = "\n".join(_messages(text))
    for expected in (
        "1番目の操作: name", "t: type は", "n: type がありません", "p: params は", "e: flow に",
        "s: command がありません", "s: 同じ名前", "s: command の引用符",
    ):
        assert expected in out


def test_script_placeholders():
    text = """
actions:
  - {name: shell, type: script, command: 'sh -c "echo ${HOME}"'}
  - {name: undefined, type: script, command: 'echo ${params.q}'}
  - {name: template, type: script, command: 'python ${template}'}
  - {name: git, type: git-script, command: 'python ${script_path}'}
  - {name: ssh, type: git-script, git: 'git@example.com:a/b', script_path: a.py, command: 'python ${script_path}'}
"""
    messages = _messages(text)
    assert not any("shell" in m for m in messages)
    out = "\n".join(messages)
    for expected in ("undefined: 未定義", "template: ${template}", "git: git（", "git: ${script_path}", "ssh: git は https://"):
        assert expected in out
    assert len(messages) == 5


def test_exit_codes(tmp_path, capsys):
    assert main([_write(tmp_path, "actions: [\n")]) == 1
    assert main([_write(tmp_path, "foo: 1\n")]) == 1
    assert main([str(tmp_path / "none.txt")]) == 2
    assert "読めません" in capsys.readouterr().err
    (tmp_path / "sjis.txt").write_bytes("actions: [] # 日本語".encode("cp932"))
    assert main([str(tmp_path / "sjis.txt")]) == 1


# クリック、入力、キー操作のどれかが起きると見出しが変わり、最後の抽出で分かる
PAGE = """<!doctype html><html><body><h1>ok</h1><input id="q"><button id="go">go</button><p id="hidden" hidden>x</p>
<script>
for (const t of ['click', 'input', 'keydown']) addEventListener(t, () => document.querySelector('h1').remove(), true);
setTimeout(() => { const d = document.createElement('p'); d.id = 'late'; d.textContent = 'x'; document.body.append(d) }, 300);
</script></body></html>"""


def _live(tmp_path, capsys, steps: str, url: str = "") -> tuple[int, str]:
    page = tmp_path / "page.html"
    page.write_text(PAGE, encoding="utf-8")
    text = HEAD + f"      - {{action: command, url: '{url or page.as_uri()}'}}\n" + steps
    code = main([_write(tmp_path, text), "--live", "--wait", "2"])
    return code, capsys.readouterr().out


def test_live_finds_selectors_without_touching_the_page(tmp_path, capsys):
    steps = (
        "      - {action: scroll_to_bottom}\n"
        "      - {action: wait_for, selector: '#late'}\n"
        "      - {action: fill_form, selector: '#q', value: x}\n"
        "      - {action: extract_content, selectors: [h1, '#hidden']}\n"
        "      - {action: click, selector: '#go'}\n"
        "      - {action: extract_content, selectors: ['#result']}\n"
    )
    code, out = _live(tmp_path, capsys, steps)
    assert code == 0, out
    assert "NG" not in out and "いまのページにはありません" not in out
    assert "a 手順7: 手順6の操作で" in out


def test_live_reports_missing_and_hidden_selectors(tmp_path, capsys):
    steps = (
        "      - {action: extract_content, selectors: ['#gone']}\n"
        "      - {action: wait_for, selector: 'p['}\n"
        "      - {action: click, selector: '#hidden'}\n"
    )
    code, out = _live(tmp_path, capsys, steps)
    assert code == 1
    assert "NG  a 手順2 (extract_content): セレクタが見つかりません: #gone" in out
    assert "NG  a 手順3 (wait_for): セレクタを調べられません" in out
    assert "NG  a 手順4 (click): セレクタが見つからないか" in out


def test_live_missing_after_input_is_only_a_notice(tmp_path, capsys):
    steps = "      - {action: fill_form, selector: '#q', value: x}\n      - {action: click, selector: '#suggestion'}\n"
    code, out = _live(tmp_path, capsys, steps)
    assert code == 0
    assert "--  a 手順3 (click): いまのページにはありません" in out


def test_live_page_that_does_not_open(tmp_path, capsys):
    code, out = _live(tmp_path, capsys, "", url=(tmp_path / "none.html").as_uri())
    assert code == 1
    assert "NG  a 手順1 (command): ページを開けません" in out


def test_live_skips_what_needs_params(tmp_path, capsys):
    code, out = _live(tmp_path, capsys, "", url="https://example.com/${params.q}")
    assert code == 0
    assert "--  a 手順1 (command): URL にパラメータが要る" in out


def test_live_obeys_the_site_limit(tmp_path, capsys, monkeypatch):
    hits = []

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            hits.append(self.headers["Host"].split(":")[0])
            self.send_response(200)
            self.end_headers()
            self.wfile.write(f"<h1>x</h1><img src='http://localhost:{self.server.server_address[1]}/'>".encode())

    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", "127.0.0.1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        step = "      - {action: click, selector: h1}\n"
        code, out = _live(tmp_path, capsys, step, url=f"http://127.0.0.1:{port}/")
        assert code == 0 and f"止めた宛先: localhost:{port}" in out
        code, out = _live(tmp_path, capsys, step, url=f"http://localhost:{port}/")
        assert code == 1 and "許したサイトにありません: localhost" in out
        server.shutdown()
    assert set(hits) == {"127.0.0.1"}
