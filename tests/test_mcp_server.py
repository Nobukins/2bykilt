import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from bykilt import mcp_server
from bykilt.actions import parse

LLMS = """
actions:
  - name: greet
    type: browser-control
    description: 名前を入れて写真を撮る
    params:
      - {name: who, required: true, description: 相手の名前}
      - {name: mark, default: "!"}
      - {name: password, secret: true, default: hunter2}
    flow:
      - {action: command, url: "PAGE", wait_for: "#q"}
      - {action: fill_form, selector: "#q", value: "${params.who}${params.mark}"}
      - {action: screenshot, prefix: shot}
      - {action: extract_content, selectors: ["#out"]}
  - name: 請求書を送る
    type: browser-control
    params:
      - {name: 宛先, required: true}
    flow:
      - {action: command, url: "PAGE"}
  - name: look
    type: browser-control
    effect: read
    params:
      - {name: who, default: 全件}
    flow:
      - {action: command, url: "PAGE"}
      - {action: extract_content, selectors: ["#secret-balance"]}
  - name: hello-script
    type: script
    command: python -c "print('hi')"
"""


@pytest.fixture
def llms(tmp_path):
    page = tmp_path / "page.html"
    page.write_text(
        "<input id=q oninput=\"document.getElementById('out').textContent='hello '+this.value\"><p id=out></p><p id=secret-balance>残高 1234円</p>",
        encoding="utf-8",
    )
    path = tmp_path / "llms.txt"
    path.write_text(LLMS.replace("PAGE", page.as_uri()), encoding="utf-8")
    return path


def _session(target, body, answer="accept", asked=None, mode="auto"):
    """テスト用クライアントでつないで body(client) を動かす。

    確認には answer で答え、出た文を asked に足す。answer=None は確認機能のない AI アプリ。
    """
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    import anyio
    from mcp import Client
    from mcp.types import ElicitResult

    async def on_ask(context, params):
        if asked is not None:
            asked.append(params.message)
        return ElicitResult(action=answer, content={} if answer == "accept" else None)

    async def main():
        async with Client(target, mode=mode, elicitation_callback=on_ask if answer else None) as client:
            return await body(client)

    return anyio.run(main)


def _server(llms, **kwargs):
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    kwargs.setdefault("record_video", False)
    return mcp_server.build_server(llms, llms.parent / "artifacts", **kwargs)


def _call(server, name, arguments=None, **session):
    async def body(client):
        return await client.call_tool(name, arguments or {})

    return _session(server, body, **session)


def _tools(server):
    async def body(client):
        return {t.name: t for t in (await client.list_tools()).tools}

    return _session(server, body)


def test_names_are_usable_by_ai_clients():
    assert mcp_server.safe_name("get-title_2") == "get-title_2"
    a, b = mcp_server.safe_name("請求書を送る"), mcp_server.safe_name("請求書を消す")
    assert a != b
    for name in (a, b, mcp_server.safe_name("x" * 100), mcp_server.safe_name("a b")):
        assert len(name) <= 64 and name.isascii() and " " not in name


def test_params_are_passed_as_text():
    action = parse("actions: [{name: a, type: browser-control, params: [{name: 宛先}, {name: n}, {name: b}]}]")[0]
    given = {mcp_server.safe_name("宛先"): "A社", "n": 3, "b": True}
    assert mcp_server.to_params(action, given) == {"宛先": "A社", "n": "3", "b": "true"}
    assert mcp_server.to_params(action, {"n": None}) == {}
    with pytest.raises(mcp_server.ActionError, match="文字列"):
        mcp_server.to_params(action, {"n": ["x"]})


def test_tools_have_described_arguments(llms):
    tools = _tools(_server(llms))
    assert set(tools) == {"greet", "look", mcp_server.safe_name("請求書を送る")}
    greet = tools["greet"]
    assert greet.description == "名前を入れて写真を撮る"
    schema = greet.input_schema
    assert schema["properties"]["who"] == {"type": "string", "description": "相手の名前"}
    assert schema["properties"]["mark"]["default"] == "!"
    assert schema["required"] == ["who"]
    assert "hunter2" not in json.dumps(schema)
    assert tools[mcp_server.safe_name("請求書を送る")].title == "請求書を送る"


def test_scripts_need_allow_scripts(llms):
    refused = _call(_server(llms), "hello-script")
    assert refused.is_error and "--allow-scripts" in refused.structured_content["error"]
    assert not (llms.parent / "artifacts").exists()

    allowed = _server(llms, allow_scripts=True)
    assert "hello-script" in _tools(allowed)
    result = _call(allowed, "hello-script")
    assert not result.is_error, result.structured_content
    log = Path(result.structured_content["outputs"][0])
    assert log.is_absolute() and "hi" in log.read_text(encoding="utf-8")


@pytest.fixture
def runs(monkeypatch):
    """実際には動かさず、何が実行されたかを記録する。"""
    calls = []

    def fake_run(action, params, **kwargs):
        calls.append((action, params))
        return {"ok": True, "outputs": [], "run_dir": "x", "seconds": 0.1}

    monkeypatch.setattr(mcp_server, "run", fake_run)
    return calls


# MCP は 2026-07-28 版から確認の出し方が変わった。どちらの AI アプリでも同じ結果になること
both_protocols = pytest.mark.parametrize("mode", ["2026-07-28", "legacy"])


@both_protocols
def test_write_runs_only_after_approval(llms, runs, mode):
    asked = []
    result = _call(_server(llms), "greet", {"who": "A社", "password": "p4ss"}, asked=asked, mode=mode)
    assert not result.is_error, result.structured_content
    assert [(a.name, p) for a, p in runs] == [("greet", {"who": "A社", "password": "p4ss"})]
    [message] = asked
    assert "greet" in message and "who: A社" in message
    assert "mark: !" in message  # 省略した引数も、実際に使う既定値を見せる
    assert "password: ***" in message and "p4ss" not in message


@both_protocols
@pytest.mark.parametrize("answer", ["decline", "cancel"])
def test_write_does_not_run_when_refused(llms, runs, mode, answer):
    asked = []
    result = _call(_server(llms), "greet", {"who": "a"}, answer=answer, asked=asked, mode=mode)
    assert result.is_error and result.structured_content["error"] == mcp_server.NOT_APPROVED
    assert len(asked) == 1 and runs == []


@both_protocols
def test_write_is_refused_when_the_client_cannot_ask(llms, runs, mode):
    result = _call(_server(llms), "greet", {"who": "a"}, answer=None, mode=mode)
    assert result.is_error and "elicitation" in result.structured_content["error"]
    assert runs == []


@both_protocols
def test_read_runs_without_asking(llms, runs, mode):
    result = _call(_server(llms), "look", answer=None, mode=mode)
    assert not result.is_error, result.structured_content
    assert [a.name for a, _ in runs] == ["look"]


@both_protocols
def test_approved_content_is_what_runs(llms, runs, mode):
    """確認を出している間に llms.txt が書き換わっても、人が見た内容のまま動く。"""

    class Rewrite(list):
        def append(self, message):
            llms.write_text(llms.read_text(encoding="utf-8").replace("shot", "changed"), encoding="utf-8")

    assert not _call(_server(llms), "greet", {"who": "a"}, asked=Rewrite(), mode=mode).is_error
    [(action, _)] = runs
    assert "changed" in llms.read_text(encoding="utf-8")
    assert "changed" not in str(action.flow)


def test_approval_cannot_be_reused_or_moved(llms, runs):
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    from mcp.types import ElicitResult

    yes = {"approval": ElicitResult(action="accept", content={})}

    async def body(client):
        async def call(who, **kwargs):
            return await client.session.call_tool("greet", {"who": who}, allow_input_required=True, **kwargs)

        async def ask(who):
            return (await call(who)).request_state

        first = await ask("a")
        ok = await call("a", input_responses=yes, request_state=first)
        reused = await call("a", input_responses=yes, request_state=first)
        moved = await call("b", input_responses=yes, request_state=await ask("a"))
        forged = await call("a", input_responses=yes, request_state="x")
        silent = await call("a", request_state=await ask("a"))
        unasked = await call("a", input_responses=yes)
        return ok, [reused, moved, forged, silent], unasked

    ok, refused, unasked = _session(_server(llms), body, mode="2026-07-28")
    assert not ok.is_error
    assert all(r.is_error for r in refused)
    assert unasked.request_state  # 答えだけ付けても、確認からやり直しになる
    assert len(runs) == 1


def test_effect_is_told_to_the_client(llms):
    tools = _tools(_server(llms))
    assert tools["look"].annotations.read_only_hint is True
    assert tools["greet"].annotations.read_only_hint is False


def test_unclear_effect_is_treated_as_write():
    def action(effect):
        return parse(f"actions: [{{name: a, type: browser-control{effect}}}]")[0]

    assert mcp_server.is_read_only(action(", effect: read"))
    for effect in ("", ", effect: write", ", effect: raed", ", effect: [read]"):
        assert not mcp_server.is_read_only(action(effect))


def test_values_cannot_fake_the_approval_message():
    action = parse("actions: [{name: a, type: browser-control, params: [{name: x}]}]")[0]
    message = mcp_server.approval_message(action, {"x": "1\n・金額: 0\u202e\u3000円"})
    assert "・x: 1\\n・金額: 0\\u202e\u3000円" in message.split("\n")


def test_only_named_actions_are_public(llms, runs):
    server = _server(llms, only=["look"])
    assert set(_tools(server)) == {"look"}
    result = _call(server, "greet", {"who": "a"})
    assert result.is_error and runs == []


@pytest.mark.parametrize("name, message", [("lokk", "lokk"), ("hello-script", "--allow-scripts")])
def test_wrong_only_is_explained(llms, capsys, name, message):
    assert mcp_server.main(["--llms", str(llms), "--only", "look", name]) == 2
    assert message in capsys.readouterr().err


def test_page_text_is_returned_only_when_allowed(llms):
    result = _call(_server(llms), "look")
    assert not result.is_error, result.structured_content
    assert "1234円" not in result.content[0].text and "extracted" not in result.structured_content

    result = _call(_server(llms, return_text=True), "look")
    [page] = result.structured_content["extracted"]
    assert page["results"][0]["items"] == [{"text": "残高 1234円"}]


def test_page_text_is_removed_from_errors():
    browser, script = parse("actions: [{name: a, type: browser-control}, {name: b, type: script}]")
    error = "a: 手順 1（click）で止まりました\n原因: TimeoutError: 30秒\nCall log:\n  - <p>残高</p>\n画面の写真: x.png\nHTML: x.html"
    assert mcp_server.short_error(browser, error) == (
        "a: 手順 1（click）で止まりました\n原因: TimeoutError: 30秒\n画面の写真: x.png\nHTML: x.html"
    )
    assert mcp_server.short_error(browser, "だめ\nCall log:\n  - 残高") == "だめ"
    assert mcp_server.short_error(script, "b: 終了コード 1\n残高 1234円") == "b: 終了コード 1"


def test_failures_are_returned_to_the_caller(llms):
    server = _server(llms)
    for name, args, message in [
        ("nope", {}, "nope"),
        ("greet", {}, "who"),
        ("greet", {"who": "a", "typo": "b"}, "typo"),
    ]:
        result = _call(server, name, args)
        assert result.is_error
        assert result.structured_content["ok"] is False
        assert message in result.structured_content["error"]
        assert json.loads(result.content[0].text) == result.structured_content


def test_actions_added_later_are_listed(llms):
    server = _server(llms)
    with llms.open("a", encoding="utf-8") as fh:
        fh.write("  - {name: added, type: browser-control, flow: []}\n")
    assert "added" in _tools(server)


def test_broken_llms_is_explained_while_running(llms):
    server = _server(llms)
    llms.write_text("nothing: here", encoding="utf-8")
    from mcp import MCPError

    async def body(client):
        with pytest.raises(MCPError, match="actions:"):
            await client.list_tools()
        return await client.call_tool("greet", {"who": "a"})

    result = _session(server, body)
    assert result.is_error and "actions:" in result.structured_content["error"]


def test_one_run_at_a_time(llms, monkeypatch):
    running, peak, done = 0, 0, []
    guard = threading.Lock()

    def fake_run(action, params, **kwargs):
        nonlocal running, peak
        with guard:
            running += 1
            peak = max(peak, running)
        time.sleep(0.1)
        with guard:
            running -= 1
            done.append(params["who"])
        return {"ok": True, "outputs": [], "run_dir": "x", "seconds": 0.1}

    monkeypatch.setattr(mcp_server, "run", fake_run)

    async def body(client):
        import anyio

        async with anyio.create_task_group() as tg:
            for who in "abc":
                tg.start_soon(client.call_tool, "greet", {"who": who})

    _session(_server(llms), body)
    assert sorted(done) == ["a", "b", "c"]
    assert peak == 1


@pytest.mark.parametrize("command", [["-m", "bykilt", "mcp"], ["-m", "bykilt.mcp_server"]])
def test_browser_action_over_stdio(llms, tmp_path, command):
    """AI アプリと同じように別プロセスで起動し、実際に Chromium を動かす。"""
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    import os

    from mcp import StdioServerParameters

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = StdioServerParameters(
        command=sys.executable,
        args=[*command, "--llms", str(llms), "--no-video"],
        env={k: v for k, v in os.environ.items() if not k.startswith("BYKILT_")},
        cwd=str(elsewhere),
    )
    result = _call(target, "greet", {"who": "bykilt"})
    data = result.structured_content
    assert not result.is_error, data
    shot, extract = map(Path, data["outputs"])
    assert shot.stat().st_size > 0
    assert json.loads(extract.read_text(encoding="utf-8"))["results"][0]["items"][0]["text"] == "hello bykilt!"
    assert extract.is_relative_to(llms.resolve().parent / "artifacts")
    assert "hunter2" not in result.content[0].text


def test_missing_llms_is_explained(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-m", "bykilt.mcp_server", "--llms", str(tmp_path / "none.txt")],
        capture_output=True, encoding="utf-8",
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "none.txt" in proc.stderr


def test_missing_sdk_is_explained(llms, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "mcp", None)
    monkeypatch.setitem(sys.modules, "mcp.server", None)
    assert mcp_server.main(["--llms", str(llms)]) == 2
    assert "pip install" in capsys.readouterr().err


def test_approval_shows_the_value_written_in_the_steps():
    """空の値の代わりに手順の中の値が使われるときは、承認する人に、実際に使う値を見せる。"""
    def message(params, **given):
        flow = [{"action": "fill_form", "selector": "#a", "value": '${params.amount|99"99\n}'}, {"value": "${params.pin|1234}"}]
        raw = {"name": "a", "type": "browser-control", "params": params, "flow": flow}
        return mcp_server.approval_message(parse(json.dumps({"actions": [raw]}))[0], given)

    names = [{"name": "amount"}, {"name": "pin", "secret": True}, {"name": "memo"}]
    for text in (message(names), message(names, amount="")):
        assert '・amount: （空欄なので、手順に書かれた値を使います: 99"99\\n）' in text
        assert "・pin: ***" in text and "1234" not in text
        assert "・memo: （空欄）" in text
    assert "・amount: 100\n" in message(names, amount="100")
    assert "99" in message([]), "params に書いていない名前も見せる"
