import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from bykilt.cli import main

PAGE = """<!doctype html><html><body>
<h1>Hello bykilt</h1>
<input id="q"><button id="go" onclick="document.getElementById('out').textContent='searched:'+document.getElementById('q').value">go</button>
<p id="out"></p>
</body></html>"""


def _write(tmp_path: Path, body: str) -> Path:
    llms = tmp_path / "llms.txt"
    llms.write_text(body, encoding="utf-8")
    return llms


def _run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr().out
    return code, out


def test_list_json(tmp_path, capsys):
    llms = _write(tmp_path, "actions:\n  - name: a\n    type: script\n    command: echo hi\n    params:\n      - name: x\n        required: true\n")
    code, out = _run(capsys, "--llms", str(llms), "list", "--json")
    assert code == 0
    assert json.loads(out)[0]["params"][0] == {"name": "x", "required": True, "description": ""}


def test_run_script_passes_params_and_env(tmp_path, capsys):
    llms = _write(
        tmp_path,
        "actions:\n"
        "  - name: echo\n"
        "    type: script\n"
        "    params:\n"
        "      - name: query\n"
        "        required: true\n"
        "    command: python -c \"import os,sys; open(os.environ['RECORDING_PATH']+'/got.txt','w').write(sys.argv[1])\" ${params.query}\n",
    )
    code, out = _run(capsys, "run", "echo", "--query", "業務 効率化", "--llms", str(llms), "--artifacts", str(tmp_path / "a"), "--json")
    result = json.loads(out)
    assert code == 0, result
    assert (Path(result["run_dir"]) / "got.txt").read_text(encoding="utf-8") == "業務 効率化"
    assert json.loads((Path(result["run_dir"]) / "result.json").read_text(encoding="utf-8"))["ok"] is True


def test_run_failure_is_reported(tmp_path, capsys):
    llms = _write(tmp_path, f"actions:\n  - name: bad\n    type: script\n    command: {sys.executable} -c \"raise SystemExit(3)\"\n")
    code, out = _run(capsys, "--llms", str(llms), "--artifacts", str(tmp_path / "a"), "run", "bad", "--json")
    assert code == 1
    assert "終了コード 3" in json.loads(out)["error"]


def test_unknown_action(tmp_path, capsys):
    llms = _write(tmp_path, "actions: []\n")
    assert main(["--llms", str(llms), "run", "nothing"]) == 2


def test_run_browser_flow_in_chromium(tmp_path, capsys):
    pytest.importorskip("playwright")
    page = tmp_path / "page.html"
    page.write_text(PAGE, encoding="utf-8")
    llms = _write(
        tmp_path,
        "actions:\n"
        "  - name: search\n"
        "    type: browser-control\n"
        "    params:\n"
        "      - name: query\n"
        "        required: true\n"
        "    flow:\n"
        f"      - action: command\n        url: \"{page.as_uri()}\"\n        wait_for: \"#q\"\n"
        "      - action: fill_form\n        selector: \"#q\"\n        value: \"${params.query}\"\n"
        "      - action: click\n        selector: \"#go\"\n"
        "      - action: keyboard_press\n        selector: \"Tab\"\n"
        "      - action: scroll_to_bottom\n"
        "      - action: screenshot\n        prefix: shot\n"
        "      - action: extract_content\n        selectors:\n          - selector: h1\n          - selector: \"#out\"\n            fields: [text, html]\n",
    )
    code, out = _run(capsys, "--llms", str(llms), "--artifacts", str(tmp_path / "a"), "run", "search", "-p", "query=a b", "--no-video", "--json")
    result = json.loads(out)
    assert code == 0, result
    shot, extract = result["outputs"]
    assert Path(shot).stat().st_size > 0
    data = json.loads(Path(extract).read_text(encoding="utf-8"))
    assert data["results"][0]["items"][0]["text"] == "Hello bykilt"
    assert data["results"][1]["items"][0]["text"] == "searched:a b"


@pytest.mark.parametrize("argv", [["list"], ["run", "a"], ["batch", "a", "--csv", "x.csv"]])
def test_missing_llms_is_explained_in_japanese(tmp_path, capsys, argv):
    assert main(["--llms", str(tmp_path / "llms.txt"), *argv]) == 2
    err = capsys.readouterr().err
    assert "見つかりません" in err and "--llms" in err


@pytest.mark.parametrize(("encoding", "expected"), [("cp1252", "utf-8"), ("cp932", "cp932")])
def test_japanese_output_to_a_pipe(tmp_path, encoding, expected):
    # 英語版 Windows のパイプは cp1252 で日本語を書けず、日本語版は cp932 で絵文字を書けない
    llms = _write(tmp_path, "actions:\n  - name: a\n    type: script\n    description: 見出し🎉\n    command: echo hi\n")
    env = {**os.environ, "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"}
    proc = subprocess.run([sys.executable, "-m", "bykilt", "--llms", str(llms), "list"], env=env, capture_output=True)
    assert proc.returncode == 0, proc.stderr
    assert "見出し" in proc.stdout.decode(expected)


TOOLS = "actions:\n  - name: a\n    type: script\n    command: python -c \"pass\"\n"


def test_tools_are_subcommands(tmp_path, capsys, monkeypatch):
    """点検、承認、実行、証跡、集計を bykilt だけで通す。--llms は前にも後ろにも書ける。"""
    monkeypatch.chdir(tmp_path)
    for key in ("BYKILT_LLMS", "BYKILT_ARTIFACTS", "BYKILT_APPROVED"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "work").mkdir()
    llms = str(_write(tmp_path / "work", TOOLS))
    assert main(["--llms", llms, "check"]) == 0
    assert main(["check", llms]) == 0
    assert main(["approve", "a", "--by", "佐藤", "--llms", llms]) == 0
    monkeypatch.setenv("BYKILT_APPROVED", str(tmp_path / "work" / "approved.jsonl"))
    assert main(["run", "a", "--llms", llms]) == 0
    capsys.readouterr()
    assert _run(capsys, "evidence", "verify", "--llms", llms)[1].startswith("ok  1件")
    month = datetime.now().strftime("%Y-%m")
    assert main(["--llms", llms, "report", "--month", month, "--hourly-cost", "3000"]) == 0
    assert (tmp_path / "artifacts" / "report" / f"{month}.md").exists()


@pytest.mark.parametrize("argv", [["check"], ["approve", "a", "--by", "x"], ["evidence", "verify"], ["mcp"]])
def test_tools_explain_missing_llms(tmp_path, capsys, argv):
    assert main(["--llms", str(tmp_path / "none" / "llms.txt"), *argv]) == 2
    assert "none" in capsys.readouterr().err
