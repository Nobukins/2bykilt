"""開けるサイトの制限があるとき、制限を守れない script / git-script を実行前に断ることを確かめる。"""

import json
from pathlib import Path

import pytest

from bykilt import scripts
from bykilt.actions import parse
from bykilt.runner import run

SCRIPT = """
actions:
  - name: job
    type: script
    command: python job.py
"""
GIT = """
actions:
  - name: job
    type: git-script
    git: https://git.example/tools.git
    command: python job.py
"""
LIMIT = "    allow_domains: [app.example.com]\n"


@pytest.fixture(autouse=True)
def no_limit(monkeypatch):
    monkeypatch.delenv("BYKILT_ALLOW_DOMAINS", raising=False)


@pytest.fixture
def execute(tmp_path):
    """操作を実行し、結果と、スクリプトが本当に動いたかを返す。"""
    (tmp_path / "job.py").write_text("open('ran.txt', 'w').close()\n", encoding="utf-8")

    def go(text):
        result = run(parse(text)[0], {}, root=tmp_path, artifacts=tmp_path / "artifacts")
        return result, (tmp_path / "ran.txt").exists()

    return go


def test_runs_as_before_without_limit(execute):
    result, ran = execute(SCRIPT)
    assert result["ok"], result.get("error")
    assert ran


def test_global_limit_refuses_script_and_leaves_reason_in_result(execute, monkeypatch):
    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", "app.example.com")
    result, ran = execute(SCRIPT)
    assert not result["ok"] and not ran
    assert "環境変数 BYKILT_ALLOW_DOMAINS" in result["error"]
    assert "実行しませんでした" in result["error"]
    saved = json.loads((Path(result["run_dir"]) / "result.json").read_text(encoding="utf-8"))
    assert saved["error"] == result["error"]


def test_limit_on_action_refuses_script(execute):
    result, ran = execute(SCRIPT + LIMIT)
    assert not result["ok"] and not ran
    assert "この操作の allow_domains" in result["error"]
    assert "環境変数" not in result["error"]


@pytest.mark.parametrize("where", ["env", "action"])
def test_git_script_is_refused_before_fetching_code(execute, monkeypatch, where):
    monkeypatch.setattr(scripts, "checkout", lambda *a: pytest.fail("コードを取りに行った"))
    if where == "env":
        monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", "app.example.com")
    result, _ = execute(GIT + (LIMIT if where == "action" else ""))
    assert "実行しませんでした" in result["error"]


@pytest.mark.parametrize("value", ["", "https://app.example.com"])
def test_broken_limit_is_not_treated_as_no_limit(execute, monkeypatch, value):
    monkeypatch.setenv("BYKILT_ALLOW_DOMAINS", value)
    result, ran = execute(SCRIPT)
    assert not result["ok"] and not ran
    assert "BYKILT_ALLOW_DOMAINS" in result["error"]


@pytest.mark.parametrize("text", [SCRIPT, GIT])
def test_login_is_refused_instead_of_ignored(execute, monkeypatch, text):
    monkeypatch.setattr(scripts, "checkout", lambda *a: pytest.fail("リポジトリを取りに行った"))
    result, ran = execute(text + "    login: portal\n")
    assert not result["ok"] and not ran
    assert "login を使えない" in result["error"]
