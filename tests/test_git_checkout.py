"""git-script が、version に書いたとおりの中身を取り、保存先も正しいことを確かめる。"""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from bykilt import scripts
from bykilt.actions import parse
from bykilt.runner import run

URL = "https://git.example/tools.git"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """手元のリポジトリを URL の代わりに使う。"""
    path = tmp_path / "origin"
    path.mkdir()
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"url.{path.as_uri()}.insteadOf",
        "GIT_CONFIG_VALUE_0": URL,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(scripts, "CACHE", tmp_path / "cache")

    def git(*args):
        return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(text):
        (path / "t.py").write_text(f"print('{text}')\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", text)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    return SimpleNamespace(git=git, commit=commit)


def _text(folder):
    return (folder / "t.py").read_text(encoding="utf-8")


def test_commit_stays_the_same_after_the_branch_moves(repo):
    first = repo.commit("one")
    repo.commit("two")
    for _ in range(2):  # 初回と、取得済みのとき
        folder = scripts.checkout(URL, first)
        assert "one" in _text(folder)
        # 前の実行が書き換えたり残したりしたものは、次の実行に混ぜない
        (folder / "t.py").write_text("print('changed')\n", encoding="utf-8")
        (folder / "json.py").write_text("", encoding="utf-8")
    assert not (scripts.checkout(URL, first) / "json.py").exists()


def test_branch_named_like_a_commit_is_not_used(repo):
    repo.commit("one")
    name = "0123456789abcdef0123456789abcdef01234567"
    repo.git("update-ref", f"refs/heads/{name}", "HEAD")
    with pytest.raises(subprocess.CalledProcessError):
        scripts.checkout(URL, name)


def test_branch_and_tag_work_as_before(repo):
    repo.commit("one")
    repo.git("tag", "v1")
    assert "one" in _text(scripts.checkout(URL, "main"))
    repo.commit("two")
    assert "two" in _text(scripts.checkout(URL, "main"))
    assert "one" in _text(scripts.checkout(URL, "v1"))
    assert "one" in _text(scripts.checkout(URL, "v1"))


def test_run_git_script_pinned_to_a_commit(repo, tmp_path):
    first = repo.commit("one")
    repo.commit("two")
    action = parse(
        f"actions:\n  - name: pinned\n    type: git-script\n    git: {URL}\n    version: {first}\n"
        "    script_path: t.py\n    command: python ${script_path}\n"
    )[0]
    result = run(action, {}, root=tmp_path, artifacts=tmp_path / "a")
    assert result["ok"], result
    with open(result["outputs"][0], encoding="utf-8") as fh:
        assert "one" in fh.read()


@pytest.mark.parametrize("kind", ["git-script", "script"])
def test_saved_files_go_to_the_run_folder(repo, tmp_path, monkeypatch, kind):
    """既定の ./artifacts のような相対パスで、別のフォルダから実行しても、結果フォルダに入る。"""
    (tmp_path / "origin" / "save.py").write_text(
        "import os, pathlib\n"
        "for key in ('RECORDING_PATH', 'BYKILT_RUN_DIR'):\n"
        "    pathlib.Path(os.environ[key], key + '.txt').write_text('saved')\n",
        encoding="utf-8",
    )
    repo.commit("one")
    action = parse(f"actions:\n  - name: save\n    type: {kind}\n    git: {URL}\n    command: python save.py\n")[0]
    monkeypatch.chdir(tmp_path)
    result = run(action, {}, root=tmp_path / "origin", artifacts=Path("artifacts"))
    assert result["ok"], result
    names = {p.name for p in Path(result["run_dir"]).iterdir()}
    assert {"RECORDING_PATH.txt", "BYKILT_RUN_DIR.txt"} <= names
