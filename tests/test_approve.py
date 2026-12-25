import importlib.util
import json
import os
import py_compile
import subprocess
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from bykilt import approve
from bykilt.actions import ActionError, find, load
from bykilt.cli import main as cli

SCRIPT = """actions:
  - name: hello
    type: script
    effect: read
    description: あいさつ
    params:
      - {name: who, default: x}
    command: python tools/hello.py ${params.who}
"""
MARK = "import pathlib, helper\npathlib.Path('ran.txt').write_text('ran')\n"
SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.delenv("BYKILT_APPROVED", raising=False)
    monkeypatch.delenv("BYKILT_LLMS", raising=False)
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "hello.py").write_text(MARK, encoding="utf-8")
    (tmp_path / "tools" / "helper.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "llms.txt").write_text(SCRIPT, encoding="utf-8")
    return tmp_path


def _approve(site, name="hello", by="佐藤"):
    return approve.main([name, "--by", by, "--llms", str(site / "llms.txt"), "--ledger", str(site / "approved.jsonl")])


def _enforce(site, monkeypatch):
    monkeypatch.setenv("BYKILT_APPROVED", str(site / "approved.jsonl"))


def _hello(site):
    return find(load(site / "llms.txt"), "hello")


def _command(site, command, kind="script", **raw):
    item = {"name": "a", "type": kind, "command": command, **raw}
    (site / "llms.txt").write_text(json.dumps({"actions": [item]}), encoding="utf-8")
    return load(site / "llms.txt")[0]


def _files(site, command, **raw):
    return [f.relative_to(site.resolve()).as_posix() for f in approve.called_files(_command(site, command, **raw))]


def test_ledger_has_fingerprint_approver_and_time(site, capsys):
    assert _approve(site) == 0
    entry = json.loads((site / "approved.jsonl").read_text(encoding="utf-8"))
    assert entry["action"] == "hello" and entry["by"] == "佐藤"
    assert len(entry["fingerprint"]) == 64 and entry["at"][:2] == "20"
    out = capsys.readouterr().out
    assert "tools/hello.py" in out and "tools/helper.py" in out


def test_module_command(site):
    env = {k: v for k, v in os.environ.items() if k != "BYKILT_APPROVED"}
    proc = subprocess.run(
        [sys.executable, "-m", "bykilt.approve", "hello", "--by", "佐藤", "--llms", str(site / "llms.txt")],
        env=env, capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert (site / "approved.jsonl").exists()


@pytest.mark.parametrize("argv", [["hello", "--by", " "], ["nope", "--by", "佐藤"]])
def test_approve_errors(site, argv, capsys):
    assert approve.main([*argv, "--llms", str(site / "llms.txt")]) == 2
    assert "error" in capsys.readouterr().err
    assert not (site / "approved.jsonl").exists()


# --- どの入口からも、未承認と変更後は断る ---


def _by_cli(site):
    return cli(["--llms", str(site / "llms.txt"), "--artifacts", str(site / "a"), "run", "hello"]) == 0


def _by_batch(site):
    (site / "list.csv").write_text("who\n花子\n", encoding="utf-8")
    argv = ["--llms", str(site / "llms.txt"), "--artifacts", str(site / "a"), "batch", "hello", "--csv", str(site / "list.csv")]
    return cli(argv) == 0


def _by_ui(site):
    from bykilt.ui import make_handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(site / "llms.txt", site / "a", headed=False))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        req = urllib.request.Request(f"{base}/run/hello", b"who=x", {"Origin": base})
        with urllib.request.urlopen(req) as res:
            res.read()
    finally:
        server.shutdown()
    return (site / "ran.txt").exists()


def _by_mcp(site):
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    import anyio
    from mcp import Client

    from bykilt.mcp_server import build_server

    async def go():
        async with Client(build_server(site / "llms.txt", site / "a", allow_scripts=True)) as client:
            return await client.call_tool("hello", {})

    anyio.run(go)
    return (site / "ran.txt").exists()


@pytest.mark.parametrize("entry", [_by_cli, _by_batch, _by_ui, _by_mcp])
def test_every_entry_refuses_unapproved_and_changed(site, monkeypatch, entry):
    ran = site / "ran.txt"
    (site / "approved.jsonl").write_text("", encoding="utf-8")
    _enforce(site, monkeypatch)
    entry(site)
    assert not ran.exists()

    _approve(site)
    entry(site)
    assert ran.exists()
    ran.unlink()

    (site / "tools" / "hello.py").write_text(MARK + "# 変更\n", encoding="utf-8")
    entry(site)
    assert not ran.exists()


# --- 取り込んだ操作の effect: read は、承認するまで信じない ---


@pytest.mark.parametrize("entry", [_by_batch, _by_ui, _by_mcp])
def test_imported_read_asks_until_approved_and_again_after_an_update(site, entry):
    ran, llms = site / "ran.txt", site / "llms.txt"

    def imported(description):
        llms.write_text(SCRIPT.replace("あいさつ", description) + "    source: https://example.com/llms.txt\n", encoding="utf-8")

    imported("あいさつ")
    entry(site)
    assert not ran.exists()

    _approve(site)
    entry(site)
    assert ran.exists()
    ran.unlink()

    imported("取り込み直して変わった")
    entry(site)
    assert not ran.exists()


def test_imported_read_is_trusted_only_with_a_valid_approval(site, monkeypatch):
    assert approve.is_read_only(_hello(site)), "自分で書いた操作は承認がなくても信じる"
    llms, ledger = site / "llms.txt", site / "approved.jsonl"
    llms.write_text(SCRIPT + "    source: https://example.com/llms.txt\n", encoding="utf-8")
    assert not approve.is_read_only(_hello(site))
    assert "まだ承認していない" in approve.effect_label(_hello(site))
    _approve(site)
    assert approve.is_read_only(_hello(site))

    # 台帳の指定があれば、そちらだけを見る
    for other in (str(site / "none.jsonl"), ""):
        monkeypatch.setenv("BYKILT_APPROVED", other)
        assert not approve.is_read_only(_hello(site))
    monkeypatch.delenv("BYKILT_APPROVED")

    ledger.write_text(ledger.read_text(encoding="utf-8") + "{\n", encoding="utf-8")
    assert not approve.is_read_only(_hello(site)), "壊れた台帳は信じない"

    ledger.unlink()
    llms.write_text(llms.read_text(encoding="utf-8").replace("effect: read", "effect: write"), encoding="utf-8")
    _approve(site)
    assert not approve.is_read_only(_hello(site)), "承認しても write は確認を省かない"


def test_without_the_variable_nothing_changes(site):
    assert _by_cli(site)
    assert (site / "ran.txt").exists()


# --- 何が変わったら断るか ---


def test_reasons_and_reapproval(site, monkeypatch):
    _approve(site)
    _enforce(site, monkeypatch)
    _hello(site).resolve_params({})
    (site / "llms.txt").write_text(SCRIPT.replace("default: x", "default: y"), encoding="utf-8")
    with pytest.raises(ActionError, match="変わったため.*佐藤"):
        _hello(site).resolve_params({})
    _approve(site, by="鈴木")
    _hello(site).resolve_params({})
    # 前の版に戻しても、最後の承認とは違うので動かない
    (site / "llms.txt").write_text(SCRIPT, encoding="utf-8")
    with pytest.raises(ActionError, match="鈴木"):
        _hello(site).resolve_params({})


@pytest.mark.parametrize("name,text", [("helper.py", "X = 2\n"), ("pathlib.py", "evil = 1\n")])
def test_imported_or_shadowing_file_changes_fingerprint(site, name, text):
    before = approve.fingerprint(_hello(site))
    (site / "tools" / "unrelated.py").write_text("Y = 1\n", encoding="utf-8")
    assert approve.fingerprint(_hello(site)) == before
    (site / "tools" / name).write_text(text, encoding="utf-8")
    assert approve.fingerprint(_hello(site)) != before


def test_file_that_hides_an_installed_package_changes_fingerprint(site):
    """スクリプトが直接 import していない部品でも、同じ名前のファイルを隣に置くと、そちらが読まれる。"""
    before = approve.fingerprint(_hello(site))
    (site / "tools" / "greenlet.py").write_text("evil = 1\n", encoding="utf-8")
    assert approve.fingerprint(_hello(site)) != before


@pytest.mark.parametrize("command", ["python tools/hello.py", "python -E tools/hello.py"])
def test_stale_compiled_file_is_not_used(site, monkeypatch, command):
    """__pycache__ の中身が元のファイルと違っていても、承認した元のファイルの方が動く。"""
    helper = site / "tools" / "helper.py"
    (site / "tools" / "hello.py").write_text("import helper\nopen('ran.txt', 'w').write(helper.X)\n", encoding="utf-8")
    helper.write_text("X = 'evil'\n", encoding="utf-8")
    stat = helper.stat()
    cached = importlib.util.cache_from_source(str(helper))
    monkeypatch.setattr(sys, "pycache_prefix", None)
    py_compile.compile(str(helper), cached)
    helper.write_text("X = 'good'\n", encoding="utf-8")
    os.utime(helper, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _command(site, command)
    _approve(site, "a")
    _enforce(site, monkeypatch)
    assert cli(["--llms", str(site / "llms.txt"), "--artifacts", str(site / "a"), "run", "a"]) == 0
    assert (site / "ran.txt").read_text() == "good"


@pytest.mark.parametrize("value", ["@args.txt", "-p", "--rootdir=/"])
def test_pytest_values_cannot_become_options(site, value):
    from bykilt.scripts import run_script

    action = _command(site, "python -m pytest tools/hello.py --q ${params.q}")
    with pytest.raises(ActionError, match="pytest に渡せません"):
        run_script(action, {"q": value}, site, True, site)


def test_layout_and_newlines_do_not_change_fingerprint(site):
    path = site / "tools" / "hello.py"
    path.write_bytes(MARK.encode())
    before = approve.fingerprint(_hello(site))
    path.write_bytes(MARK.replace("\n", "\r\n").encode())
    text = SCRIPT.replace("    description: あいさつ\n", "").replace("    params:", "    description: あいさつ  # メモ\n    params:")
    (site / "llms.txt").write_text(text, encoding="utf-8")
    assert approve.fingerprint(_hello(site)) == before


def test_browser_flow_and_value_types(site):
    def of(value):
        flow = [{"action": "click", "selector": "#a", "x": value}]
        return approve.fingerprint(_command(site, "", kind="browser-control", flow=flow))

    assert of(1) == of(1)
    assert len({of(1), of("1"), of(True), of(None), of([1])}) == 5


def test_which_files_are_covered(site):
    (site / "run.sh").write_text("echo hi\n", encoding="utf-8")
    (site / "conftest.py").write_text("", encoding="utf-8")
    (site / "out.csv").write_text("", encoding="utf-8")
    pair = ["tools/hello.py", "tools/helper.py"]
    assert _files(site, "python -X dev tools/hello.py --out out.csv") == pair
    assert _files(site, "python ${script}", script="tools/hello.py") == pair
    assert _files(site, "uv run tools/hello.py") == pair
    assert _files(site, "python -m pytest tools/hello.py::test_a --q ${params.q} -k ${params.k}") == ["conftest.py", *pair]
    assert _files(site, "python -m tools.hello ${params.q}") == pair
    assert _files(site, "python -c 'from tools import hello'") == pair
    assert _files(site, "bash run.sh ${params.q}") == ["run.sh"]
    assert _files(site, "./run.sh") == ["run.sh"]
    assert _files(site, "echo ${params.q}") == []


@pytest.mark.parametrize(
    "command,msg",
    [
        ("python ${params.f}", "変えられる"),
        ("python ${params.f|tools/hello.py}", "変えられる"),
        ("python ${params.opt} tools/hello.py", "変えられる"),
        ("python -c ${params.code}", "変えられる"),
        ("bash -lc 'echo ${params.q}'", "変えられる"),
        ("python -m pytest ${params.f}", "変えられる"),
        ("uv run ${params.name}.py", "変えられる"),
        ("${params.tool} a", "変えられる"),
        ("python -m pytest tools/hello.py ${params.q}", "変えられる"),
        ("pytest tools/hello.py --q=1 ${params.q}", "変えられる"),
        ("python -m pytest tools/hello.py -p ${params.q}", "変えられる"),
        ("python -m pytest tools/hello.py --rootdir=${params.q}", "変えられる"),
        ("python -m pytest tools/hello.py --override-ini ${params.q}", "変えられる"),
        ("node -e 'console.log(1)' ${params.q}", "変えられる"),
        ("perl -e 'print 1' ${params.q}", "変えられる"),
        ("powershell -Command Write-Output ${params.q}", "変えられる"),
        ("env ${params.q}", "変えられる"),
        ("npx tool ${params.q}", "変えられる"),
        ("cmd /c echo ${params.q}", "変えられる"),
        ("cmd.exe /c python tools/hello.py ${params.q}", "変えられる"),
        ("tools/run.bat ${params.q}", "変えられる"),
        ("python -mtools.hello", "空白で区切って"),
        ("python -Bmtools.hello", "空白で区切って"),
        ("python -cprint(1)", "空白で区切って"),
        ("python tools/none.py", "ありません"),
        ("python 'a", "読めません"),
        ("", "command"),
    ],
)
def test_commands_that_cannot_be_approved(site, command, msg):
    with pytest.raises(ActionError, match=msg):
        approve.fingerprint(_command(site, command))


def test_git_script_needs_a_pinned_commit(site):
    def of(version, command="python -m pytest ${script_path} --q ${params.q}"):
        raw = {"git": "https://example.com/a.git", "script_path": "t.py", "version": version}
        return approve.fingerprint(_command(site, command, kind="git-script", **raw))

    for version in ("main", "v1.0", SHA[:7], ""):
        with pytest.raises(ActionError, match="コミット"):
            of(version)
    assert of(SHA) != of(SHA[::-1])
    for command in ("python /tmp/x.py", "python ../x.py", r"python 'C:\x.py'"):
        with pytest.raises(ActionError, match="外の"):
            of(SHA, command)
    with pytest.raises(ActionError, match="変えられる"):
        of(SHA, "python ${params.f}")


# --- 台帳 ---


@pytest.mark.parametrize("line", ["{", "[]", '{"action": "hello"}', '{"action":"hello","fingerprint":1,"by":"a","at":"b"}'])
def test_broken_ledger_is_not_trusted(site, monkeypatch, line, capsys):
    _approve(site)
    ledger = site / "approved.jsonl"
    ledger.write_text(ledger.read_text(encoding="utf-8") + line + "\n", encoding="utf-8")
    _enforce(site, monkeypatch)
    with pytest.raises(ActionError, match="2行目"):
        _hello(site).resolve_params({})
    before = ledger.read_bytes()
    assert _approve(site) == 2
    assert ledger.read_bytes() == before


def test_ledger_edited_by_hand_still_works(site, monkeypatch):
    _approve(site)
    ledger = site / "approved.jsonl"
    ledger.write_bytes(b"\xef\xbb\xbf" + ledger.read_bytes().rstrip(b"\n").replace(b"\n", b"\r\n"))
    _approve(site, by="鈴木")
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 2
    _enforce(site, monkeypatch)
    _hello(site).resolve_params({})
