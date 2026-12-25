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
  - name: hello-script
    type: script
    command: python -c "print('hi')"
"""


@pytest.fixture
def llms(tmp_path):
    page = tmp_path / "page.html"
    page.write_text(
        "<input id=q oninput=\"document.getElementById('out').textContent='hello '+this.value\"><p id=out></p>",
        encoding="utf-8",
    )
    path = tmp_path / "llms.txt"
    path.write_text(LLMS.replace("PAGE", page.as_uri()), encoding="utf-8")
    return path


def _session(target, body):
    """テスト用クライアントでつないで body(client) を動かす。"""
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    import anyio
    from mcp import Client

    async def main():
        async with Client(target) as client:
            return await body(client)

    return anyio.run(main)


def _server(llms, **kwargs):
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    kwargs.setdefault("record_video", False)
    return mcp_server.build_server(llms, llms.parent / "artifacts", **kwargs)


def _call(server, name, arguments=None):
    async def body(client):
        return await client.call_tool(name, arguments or {})

    return _session(server, body)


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
    assert set(tools) == {"greet", mcp_server.safe_name("請求書を送る")}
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


def test_browser_action_over_stdio(llms, tmp_path):
    """AI アプリと同じように別プロセスで起動し、実際に Chromium を動かす。"""
    pytest.importorskip("mcp", reason="公式 SDK は Python 3.11 以上の任意インストール")
    import os

    from mcp import StdioServerParameters

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = StdioServerParameters(
        command=sys.executable,
        args=["-m", "bykilt.mcp_server", "--llms", str(llms), "--no-video"],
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
