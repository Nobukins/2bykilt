"""OS や Python の版が違っても同じように動くことを確かめる。"""

import ast
from pathlib import Path

import pytest

from bykilt import runner, scripts
from bykilt.actions import parse

PACKAGE = Path(runner.__file__).parent


def _action(command: str):
    return parse(f"actions:\n  - name: jp\n    type: script\n    command: '{command}'\n")[0]


@pytest.fixture
def run_script_file(tmp_path):
    def go(body: str):
        (tmp_path / "s.py").write_text(body, encoding="utf-8")
        return runner.run(_action("python s.py"), {}, root=tmp_path, artifacts=tmp_path / "a")

    return go


@pytest.mark.parametrize("path", sorted(PACKAGE.glob("*.py")), ids=lambda p: p.name)
def test_no_backslashes_inside_fstring_braces(path):
    """3.12 未満では、f文字列の { } の中に \\ を書くと構文エラーになる。"""
    source = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FormattedValue):
            assert "\\" not in (ast.get_source_segment(source, node.value) or ""), f"{path.name}:{node.lineno}"


def test_runs_in_the_same_second_get_separate_folders(tmp_path, monkeypatch):
    class Frozen(runner.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 2, 3, 4, 5)

    monkeypatch.setattr(runner, "datetime", Frozen)
    action = _action('python -c "print(1)"')
    results = [runner.run(action, {}, root=tmp_path, artifacts=tmp_path / "a") for _ in range(3)]
    assert all(r["ok"] for r in results), results
    assert [Path(r["run_dir"]).name for r in results] == [
        "20260102-030405-jp", "20260102-030405-jp-2", "20260102-030405-jp-3",
    ]
    assert all((Path(r["run_dir"]) / "result.json").exists() for r in results)


def test_japanese_output_of_python_child_is_utf8(run_script_file, monkeypatch):
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    result = run_script_file('print("業務効率化 ①")\n')
    assert result["ok"], result
    assert "業務効率化 ①" in Path(result["outputs"][0]).read_text(encoding="utf-8")


def test_japanese_error_of_non_utf8_child_is_readable(run_script_file, monkeypatch):
    monkeypatch.setattr(scripts, "LEGACY_ENCODING", "cp932")
    result = run_script_file(
        "import sys\n"
        'sys.stdout.buffer.write("UTF-8の行\\n".encode("utf-8") + "見つかりません\\n".encode("cp932"))\n'
        "sys.exit(3)\n"
    )
    assert not result["ok"]
    assert "終了コード 3" in result["error"]
    assert "UTF-8の行" in result["error"] and "見つかりません" in result["error"]
    log = Path(result["run_dir"]) / "output.log"
    assert "見つかりません" in log.read_text(encoding="utf-8")


def test_windows_paths_survive_command_splitting():
    command = r'C:\Python\python.exe "my script.py" ${params.q}'
    assert scripts._split(command, windows=True) == [r"C:\Python\python.exe", "my script.py", "${params.q}"]
    assert scripts._split(r"echo a\ b", windows=False) == ["echo", "a b"]
