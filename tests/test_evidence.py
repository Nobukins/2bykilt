import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from bykilt import evidence
from bykilt.actions import find, load
from bykilt.approve import fingerprint
from bykilt.codegen import adapt
from bykilt.runner import run

SECRET = "p w/あ\"'&%x9"
LLMS = """actions:
  - name: hello
    type: script
    command: python hello.py
  - name: login
    type: script
    params:
      - {name: user}
      - {name: password, secret: true}
    command: python fail.py ${params.user} ${params.password}
  - name: open
    type: browser-control
    params:
      - {name: password, secret: true}
    flow:
      - {action: command, url: "http://127.0.0.1:1/?p=${params.password}"}
  - name: named
    type: browser-control
    params:
      - {name: password, secret: true}
    flow:
      - {action: screenshot, prefix: "a-${params.password}"}
  - name: moving
    type: git-script
    git: http://example.com/x.git
    command: python x.py
"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "llms.txt").write_text(LLMS, encoding="utf-8")
    (tmp_path / "hello.py").write_text(
        "import os, pathlib\n"
        "d = pathlib.Path(os.environ['BYKILT_RUN_DIR'], 'sub'); d.mkdir(); (d / 'got.txt').write_text('hi')\n",
        encoding="utf-8",
    )
    (tmp_path / "fail.py").write_text(
        "import sys, urllib.parse as u, json\n"
        "p = sys.argv[2]; print(p, repr(p), json.dumps(p), u.quote(p, safe=''), u.quote_plus(p)); sys.exit(1)\n",
        encoding="utf-8",
    )
    return tmp_path


def _run(project, name, params=None, **options):
    action = find(load(project / "llms.txt"), name)
    return run(action, params or {}, root=project, artifacts=project / "artifacts", **options)


def _log(project) -> list[bytes]:
    return (project / "audit.jsonl").read_bytes().splitlines(keepends=True)


def _verify(project, *args) -> int:
    return evidence.main(["verify", "--llms", str(project / "llms.txt"), *args])


def test_result_says_who_when_what(project):
    result = _run(project, "hello")
    run_dir = Path(result["run_dir"])
    assert result["ok"], result
    assert json.loads((run_dir / "result.json").read_text(encoding="utf-8")) == result
    assert result["user"] == evidence.user() and result["host"] and result["version"]
    started, finished = (datetime.fromisoformat(result[key]) for key in ("started_at", "finished_at"))
    assert started.tzinfo and started <= finished
    assert result["fingerprint"] == fingerprint(find(load(project / "llms.txt"), "hello"))
    assert result["files"]["sub/got.txt"] == hashlib.sha256(b"hi").hexdigest()
    assert set(result["files"]) == {"output.log", "sub/got.txt"}


@pytest.mark.skipif(os.name == "nt", reason="Windows では環境変数を見ない")
def test_user_is_not_taken_from_environment(monkeypatch):
    before = evidence.user()
    monkeypatch.setenv("LOGNAME", "someone-else")
    monkeypatch.setenv("USER", "someone-else")
    assert evidence.user() == before != "someone-else"


def test_code_not_fixed_is_noted(project):
    result = _run(project, "moving")  # https でないので、取りに行く前に失敗する
    assert not result["ok"]
    assert len(result["fingerprint"]) == 64
    assert "定義だけ" in result["fingerprint_note"]


def test_secret_is_not_recorded(project):
    result = _run(project, "login", {"user": "taro", "password": SECRET})
    text = (Path(result["run_dir"]) / "result.json").read_text(encoding="utf-8")
    assert result["params"] == {"user": "taro", "password": "***"}
    assert "終了コード 1" in result["error"] and "***" in result["error"]
    for shown in (text, result["error"], b"".join(_log(project)).decode()):
        assert "x9" not in shown and "%E3" not in shown


def test_secret_in_url_is_not_recorded(project):
    pytest.importorskip("playwright")
    result = _run(project, "open", {"password": SECRET}, record_video=False)
    assert not result["ok"]
    assert "127.0.0.1" in result["error"] and "x9" not in json.dumps(result, ensure_ascii=False)


def test_secret_cut_in_half_is_not_recorded(project):
    (project / "fail.py").write_text("import sys; print(sys.argv[2] + 'z' * 1990); sys.exit(1)", encoding="utf-8")
    result = _run(project, "login", {"user": "taro", "password": "abcdefghijklmnop"})
    assert "mnop" not in result["error"] and "zzz" in result["error"]


def test_secret_cannot_name_a_file(project):
    result = _run(project, "named", {"password": SECRET})
    assert not result["ok"] and "prefix" in result["error"]


def test_stopped_run_is_recorded(project, monkeypatch):
    def stop(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr("bykilt.scripts.run_script", stop)
    with pytest.raises(KeyboardInterrupt):
        _run(project, "hello")
    assert [json.loads(line)["ok"] for line in _log(project)] == [False]
    assert _verify(project) == 0


def test_log_uses_root_even_if_artifacts_move(project, tmp_path_factory):
    action = find(load(project / "llms.txt"), "hello")
    for i in range(2):
        run(action, {}, root=project, artifacts=tmp_path_factory.mktemp("row"))
    assert len(_log(project)) == 2
    assert _verify(project) == 0


def test_verify_finds_changes(project, capsys):
    for _ in range(3):
        _run(project, "hello")
    log, lines = project / "audit.jsonl", _log(project)
    assert json.loads(lines[0])["prev"] == evidence.START
    assert json.loads(lines[1])["prev"] == json.loads(lines[0])["hash"]
    head = json.loads(lines[2])["hash"]
    assert _verify(project, "--head", head) == 0
    assert "3件" in capsys.readouterr().out

    rewritten = json.loads(lines[1])
    rewritten["user"] = "someone-else"
    body = {k: v for k, v in rewritten.items() if k != "hash"}
    consistent = evidence._encode({**body, "hash": hashlib.sha256(evidence._encode(body)).hexdigest()}) + b"\n"
    for broken, where in [
        ([lines[0], evidence._encode(rewritten) + b"\n", lines[2]], "2行目"),
        ([lines[0], consistent, lines[2]], "3行目"),  # その行の指紋まで作り直した場合
        ([lines[0], lines[2]], "2行目"),
        (lines[1:], "1行目"),
        ([lines[0], lines[2], lines[1]], "2行目"),
        ([*lines[:2], lines[2].replace(b"true", b"false")], "3行目"),
        ([*lines[:2], lines[2][:40]], "3行目"),
    ]:
        log.write_bytes(b"".join(broken))
        assert _verify(project) == 1
        assert where in capsys.readouterr().out

    log.write_bytes(b"".join(lines[:2]))  # 末尾の削除は、控えた指紋と比べたときだけわかる
    assert _verify(project) == 0
    assert _verify(project, "--head", head) == 1


def test_verify_checks_result_files(project, capsys):
    changed, removed, output = (Path(_run(project, "hello")["run_dir"]) for _ in range(3))
    (removed / "result.json").unlink()
    assert _verify(project) == 0
    assert "1件あります" in capsys.readouterr().out
    text = (changed / "result.json").read_text(encoding="utf-8")
    (changed / "result.json").write_text(text.replace('"ok": true', '"ok": false'), encoding="utf-8")
    (output / "sub" / "got.txt").write_text("no", encoding="utf-8")
    assert _verify(project) == 1
    out = capsys.readouterr().out
    assert "1行目の結果" in out and "3行目の結果" in out and "2行目の結果" not in out


def test_log_continues_after_a_half_written_line(project):
    _run(project, "hello")
    log = project / "audit.jsonl"
    log.write_bytes(log.read_bytes() + b'{"action": "hel')
    _run(project, "hello")
    assert evidence.verify(log).problems == ["2行目: 書き換えられたか、壊れています"]


def test_long_line_before(tmp_path):
    log = tmp_path / "audit.jsonl"
    for name in ("a" * 10000, "b" * 5000, "c"):
        evidence.append(log, {"action": name})
    assert evidence.verify(log).problems == []


def test_concurrent_processes_keep_the_chain(tmp_path):
    log = tmp_path / "audit.jsonl"
    code = (
        "import sys, pathlib; from concurrent.futures import ThreadPoolExecutor as T; from bykilt.evidence import append\n"
        "with T(4) as t: list(t.map(lambda i: append(pathlib.Path(sys.argv[1]), {'action': str(i)}), range(25)))"
    )
    procs = [subprocess.Popen([sys.executable, "-c", code, str(log)]) for _ in range(4)]
    assert [p.wait(timeout=120) for p in procs] == [0] * 4
    report = evidence.verify(log)
    assert (report.count, report.problems) == (100, [])


def test_unwritable_log_does_not_change_the_outcome(project, capsys):
    (project / "audit.jsonl").mkdir()
    result = _run(project, "hello")
    assert result["ok"] and "audit.jsonl" in result["audit_error"]
    assert "audit_error" in (Path(result["run_dir"]) / "result.json").read_text(encoding="utf-8")
    assert "警告" in capsys.readouterr().err


def test_verify_without_log(tmp_path):
    assert evidence.main(["verify", "--llms", str(tmp_path / "llms.txt")]) == 2


@pytest.mark.parametrize("record_video", [True, False])
def test_no_video_applies_to_recorded_scripts(project, record_video):
    (project / "hello.py").write_text(
        "import os, pathlib\n"
        "d = pathlib.Path(os.environ['BYKILT_RUN_DIR'])\n"
        "for name in ('page@0a1b.webm', 'mine.webm', 'shot.png'): (d / name).write_text('x')\n",
        encoding="utf-8",
    )
    result = _run(project, "hello", record_video=record_video)
    kept = {"output.log", "mine.webm", "shot.png"} | ({"page@0a1b.webm"} if record_video else set())
    assert set(result["files"]) == kept


def test_no_video_with_a_real_recorded_script(project):
    pytest.importorskip("playwright")
    script = project / "hello.py"
    script.write_text(
        "from playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        "    browser = p.chromium.launch()\n"
        "    context = browser.new_context()\n"
        "    page = context.new_page()\n"
        "    page.goto('data:text/html,hi')\n"
        "    context.close()\n"
        "    browser.close()\n",
        encoding="utf-8",
    )
    adapt(script)
    recorded = _run(project, "hello")
    if not any(name.endswith(".webm") for name in recorded.get("files", {})):
        pytest.skip("録画できない環境")
    result = _run(project, "hello", record_video=False)
    assert result["ok"], result
    assert set(result["files"]) == {"output.log"}


def test_verify_finds_files_added_later(project, capsys):
    run_dir = Path(_run(project, "hello")["run_dir"])
    (run_dir / "Thumbs.db").write_bytes(b"x")
    assert _verify(project) == 0
    (run_dir / "sub" / "confirm-01.png").write_bytes(b"x")
    assert _verify(project) == 1
    assert "confirm-01.png は記録の後に足されています" in capsys.readouterr().out


def test_file_named_with_a_secret_is_not_reported_as_added(project, capsys):
    (project / "fail.py").write_text("import os, pathlib, sys\npathlib.Path(os.environ['BYKILT_RUN_DIR'], sys.argv[2] + '.txt').write_text('x')\n", encoding="utf-8")
    result = _run(project, "login", {"user": "a", "password": "himitsu-no-atai"})
    assert "***.txt" in result["files"]
    _verify(project)
    assert "足されています" not in capsys.readouterr().out
