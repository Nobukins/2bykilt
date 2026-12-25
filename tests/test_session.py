import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bykilt import browser, session
from bykilt.actions import Action, ActionError
from bykilt.cli import main
from bykilt.runner import run

TOKEN = "dummy-session-<0123456789>&abcdef"
STATE = {
    "cookies": [
        {"name": "sid", "value": TOKEN, "domain": "app.example.com", "path": "/", "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"}
    ],
    "origins": [],
}


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    path = tmp_path / "home" / "logins"
    monkeypatch.setattr(session, "folder", lambda: path)
    monkeypatch.delenv("BYKILT_ALLOW_DOMAINS", raising=False)
    monkeypatch.delenv("BYKILT_APPROVED", raising=False)
    return path


def _login(name="portal", url="https://app.example.com/login", sites=("app.example.com",), hours=8, left=3600.0, state=STATE):
    login = session.Login(name, url, list(sites), hours, time.time() + left, state)
    session.save(login)
    return login


def _use(urls=("https://app.example.com/a",), **raw):
    return session.for_action(Action("demo", "browser-control", raw={"login": "portal", **raw}), list(urls))


# 保存


def test_folder_is_outside_the_repository(monkeypatch, tmp_path):
    monkeypatch.undo()
    assert not session.folder().is_relative_to(Path(__file__).resolve().parents[1])


def test_saved_login_comes_back(store):
    _login("勘定系")
    assert session.find("勘定系").state == STATE
    assert (store / ".gitignore").read_text(encoding="utf-8") == "*\n"
    assert not list(store.glob("*.tmp"))


@pytest.mark.skipif(os.name == "nt", reason="Windows は暗号化で守る")
def test_only_the_person_can_read_it(store):
    old = os.umask(0)
    try:
        _login()
    finally:
        os.umask(old)
    (path,) = store.glob("*.login")
    assert path.stat().st_mode & 0o777 == 0o600
    assert store.stat().st_mode & 0o777 == 0o700
    path.chmod(0o640)
    with pytest.raises(ActionError, match="ほかの人も読める"):
        session.find("portal")


@pytest.mark.skipif(os.name != "nt", reason="Windows だけ")
def test_windows_file_is_encrypted(store):
    _login()
    (path,) = store.glob("*.login")
    data = path.read_bytes()
    assert b"dummy-session" not in data and b"example.com" not in data
    assert session.find("portal").state == STATE


@pytest.mark.skipif(os.name != "nt", reason="Windows だけ")
def test_windows_default_folder_is_closed_to_other_people(monkeypatch):
    monkeypatch.undo()
    base = session.folder().parents[1]  # AppData\Local
    # *S-1-1-0 は Everyone、*S-1-5-32-545 は Users、*S-1-5-11 は Authenticated Users
    for sid in ("*S-1-1-0", "*S-1-5-32-545", "*S-1-5-11"):
        found = subprocess.run(["icacls", str(base), "/findsid", sid], capture_output=True).stdout
        assert str(base).encode() not in found, found


def test_broken_file_can_be_removed(store, capsys):
    _login()
    (path,) = store.glob("*.login")
    path.write_bytes(b"{broken " + TOKEN.encode())
    assert main(["login"]) == 0
    err = capsys.readouterr().err
    assert "logout --all" in err and TOKEN not in err
    assert main(["logout", "--all"]) == 0
    assert not list(store.glob("*.login"))


# 期限


@pytest.mark.parametrize("left", [-1, 9 * 3600])  # 過ぎたときと、時計が戻されたとき
def test_expired_login_is_refused_and_erased(left):
    _login(left=left)
    for _ in range(2):  # 消した後も、同じ理由で断る
        with pytest.raises(ActionError, match=r"(?s)期限が切れています.*bykilt login portal"):
            _use()
    assert session.find("portal").state is None


def test_list_and_logout(capsys):
    _login()
    _login("old", left=-1)
    assert main(["login"]) == 0
    out = capsys.readouterr().out
    assert "portal  app.example.com" in out and "期限切れ" in out and "dummy" not in out
    assert main(["logout", "portal"]) == 0
    assert session.find("portal") is None and session.find("old")
    assert main(["logout", "portal"]) == 0
    assert "ありません" in capsys.readouterr().out


# どの操作で使えるか


def test_action_without_login_uses_none():
    _login()
    assert session.for_action(Action("demo", "browser-control", raw={}), ["https://app.example.com/"]) is None


def test_unsaved_login_is_explained():
    with pytest.raises(ActionError, match="bykilt login portal --url"):
        _use()


@pytest.mark.parametrize("url", ["https://evil.example/", "https://x.app.example.com/", "http://app.example.com/", " http://app.example.com/", "file:///etc/hosts"])
def test_login_is_not_used_for_other_sites(url):
    _login()
    assert _use().name == "portal"
    with pytest.raises(ActionError, match="専用です"):
        _use(["https://app.example.com/", url])


def test_imported_action_cannot_borrow_a_login():
    _login()
    with pytest.raises(ActionError, match="取り込んだ操作"):
        _use(source="https://evil.example/llms.txt")
    assert _use(source="https://app.example.com/llms.txt")


@pytest.mark.parametrize("name", [None, "", True, ["portal"], "${params.login}", "../x"])
def test_bad_login_name_is_refused(name):
    with pytest.raises(ActionError, match="ログインの名前"):
        _use(login=name)


def test_only_the_named_sites_are_kept():
    def cookie(domain):
        return {"name": "a", "value": "b", "domain": domain}

    state = {
        "cookies": [cookie(d) for d in ("app.example.com", ".example.com", "sso.example.com", ".idp.test")],
        "origins": [{"origin": o, "localStorage": []} for o in ("https://app.example.com:8443", "https://idp.test")],
    }
    kept, others = session._only(state, ["app.example.com"])
    assert [c["domain"] for c in kept["cookies"]] == ["app.example.com", ".example.com"]
    assert [o["origin"] for o in kept["origins"]] == ["https://app.example.com:8443"]
    assert others == ["idp.test", "sso.example.com"]
    kept, _ = session._only(state, ["*.example.com"])
    assert len(kept["cookies"]) == 3


def test_tokens_inside_json_are_hidden_too():
    inner = "inner-token-0123456789"
    storage = [{"name": "auth", "value": json.dumps({"a": [{"t": inner}], "home": "https://app.example.com/home"})}, {"name": "lang", "value": "ja"}]
    login = _login(state={"cookies": STATE["cookies"], "origins": [{"origin": "https://app.example.com", "localStorage": storage}]})
    text = login.clean(f"ja {inner} https://app.example.com/home dummy-session-%3C0123456789%3E%26abcdef dummy-session-&lt;0123456789&gt;&amp;abcdef")
    assert text == "ja *** https://app.example.com/home *** ***"


# 実際のブラウザで、ログインから実行まで


class _Portal(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        body = "<!doctype html><p id=who>ログインしてください</p>"
        if self.path == "/login":
            self.send_header("Set-Cookie", f"sid={self.server.token}; HttpOnly")
            body = f"<!doctype html><script>localStorage.setItem('key', '{self.server.key}')</script>"
        elif self.server.token in (self.headers["Cookie"] or ""):
            body = f"<!doctype html><p id=who>山田さん</p><input type=hidden value={self.server.token}><i id=key></i><script>key.textContent = localStorage.getItem('key')?.length</script>"
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture
def portal(monkeypatch):
    pytest.importorskip("playwright")
    options = browser.launch_options
    monkeypatch.setattr(browser, "launch_options", lambda headless, slowmo=0: options(True, slowmo))  # CI には画面がない
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda: time.sleep(1) or "")
    with ThreadingHTTPServer(("127.0.0.1", 0), _Portal) as server:
        server.daemon_threads = True
        server.token, server.key = "dummy-cookie-0123456789", "dummy-storage-0123456789"
        server.url = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


def _flow(portal, *steps, **raw):
    return Action("demo", "browser-control", raw={"flow": [{"action": "command", "url": portal.url + "/"}, *steps], **raw})


WHO = {"action": "extract_content", "selectors": [{"selector": "#who"}, {"selector": "#key"}, {"selector": "body", "fields": ["html"]}]}


@pytest.mark.parametrize("record_video", [False, True])
def test_login_once_then_run(portal, tmp_path, capsys, record_video, monkeypatch):
    assert main(["login", "portal", "--url", portal.url + "/login", "--hours", "2"]) == 0
    shown = capsys.readouterr()
    result = run(_flow(portal, WHO, login="portal"), {}, root=tmp_path, artifacts=tmp_path / "a", record_video=record_video)
    assert result["ok"], result
    (path,) = [o for o in result["outputs"] if o.endswith(".json")]
    got = json.loads(Path(path).read_text(encoding="utf-8"))["results"]
    assert got[0]["items"][0]["text"] == "山田さん"
    assert got[1]["items"][0]["text"] == str(len(portal.key))
    assert "***" in got[2]["items"][0]["html"]

    # login: を書かない操作には渡らない
    plain = run(_flow(portal, WHO), {}, root=tmp_path, artifacts=tmp_path / "a", record_video=False)
    assert "ログインしてください" in Path(plain["outputs"][0]).read_text(encoding="utf-8")

    # 失敗したときに残すものにも、保存した中身は出ない。サイトの制限とも一緒に使える
    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", "127.0.0.1")
    nope = {"action": "click", "selector": f"#nope-{portal.token}", "timeout": 0.5}
    failed = run(_flow(portal, nope, login="portal"), {}, root=tmp_path, artifacts=tmp_path / "a", record_video=False)
    assert "bykilt login portal" in failed["error"]
    assert "山田さん" in (Path(failed["run_dir"]) / "failure-02.html").read_text(encoding="utf-8")
    everything = repr((shown, result, failed)).encode()
    everything += b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and "logins" not in p.parts)
    for value in (portal.token, portal.key):
        assert value.encode() not in everything


def test_login_again_without_url(portal, capsys):
    assert main(["login", "portal", "--url", portal.url + "/login", "--hours", "2"]) == 0
    before = session.find("portal")
    assert main(["login", "portal"]) == 0
    after = session.find("portal")
    assert (after.url, after.sites, after.hours) == (before.url, before.sites, 2)
    assert after.expires > before.expires


def test_nothing_to_keep_is_not_saved(portal, capsys):
    assert main(["login", "portal", "--url", portal.url + "/"]) == 2
    assert "保存していません" in capsys.readouterr().err
    assert session.find("portal") is None


@pytest.mark.parametrize("stop", [EOFError, KeyboardInterrupt])
def test_stopping_saves_nothing(portal, monkeypatch, capsys, stop):
    def interrupted():
        raise stop

    monkeypatch.setattr("builtins.input", interrupted)
    assert main(["login", "portal", "--url", portal.url + "/login"]) == 2
    assert session.find("portal") is None


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["new"], "--url"),
        (["new", "--url", "app.example.com"], "https://"),
        (["new", "--url", "https://app.example.com", "--hours", "721"], "720"),
        (["new", "--url", "https://app.example.com"], "ターミナル"),
        (["--url", "https://app.example.com"], "名前を付けて"),
    ],
)
def test_login_arguments_are_checked(argv, message, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert main(["login", *argv]) == 2
    assert message in capsys.readouterr().err


def test_login_respects_the_global_limit(monkeypatch, capsys):
    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", "app.example.com")
    assert main(["login", "new", "--url", "https://other.example.com/"]) == 2
    assert "許したサイトにありません" in capsys.readouterr().err
