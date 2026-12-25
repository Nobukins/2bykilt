import csv
import io
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bykilt import batch as batch_module
from bykilt import runner
from bykilt.cli import main

# 値が "bad" の行だけ失敗し、受け取った値を結果フォルダに残すアクション
CHECK = (
    "import os,sys; open(os.environ['RECORDING_PATH']+'/got.txt','w',encoding='utf-8').write('|'.join(sys.argv[1:])); "
    "sys.exit(3 if sys.argv[1]=='bad' else 0)"
)
LLMS = f"""actions:
  - name: check
    type: script
    effect: read
    params:
      - name: query
        required: true
      - name: size
        default: "10"
      - name: memo
    command: python -c "{CHECK}" ${{params.query}} ${{params.size}} ${{params.memo}}
"""


@pytest.fixture
def batch(tmp_path):
    llms = tmp_path / "llms.txt"
    llms.write_text(LLMS, encoding="utf-8")
    return lambda *argv: main(["--llms", str(llms), "--artifacts", str(tmp_path / "a"), "batch", "check", *map(str, argv)])


def _csv(tmp_path: Path, text: str, encoding: str = "utf-8") -> Path:
    path = tmp_path / "一覧.csv"
    path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
    return path


def _results(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "a" / "batch").glob("*/results.csv"), key=lambda p: p.stat().st_mtime_ns)


def _read(path: Path) -> list[dict]:
    raw = path.read_bytes()
    assert raw.count(b"\xef\xbb\xbf") == 1 and raw.startswith(b"\xef\xbb\xbf")  # Excel で文字化けしない
    with path.open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _got(row: dict) -> str:
    return (Path(row["結果フォルダ"]) / "got.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp932"])
def test_reads_excel_encodings(tmp_path, batch, encoding):
    table = _csv(tmp_path, "query,備考\n株式会社 髙橋①,至急\n表示,\n", encoding)
    assert batch("--csv", table) == 0
    rows = _read(_results(tmp_path)[0])
    assert [r["成否"] for r in rows] == ["ok", "ok"]
    assert [_got(r) for r in rows] == ["株式会社 髙橋①|10|", "表示|10|"]
    assert rows[0]["備考"] == "至急"


def test_failure_then_retry_only_failed_rows(tmp_path, batch, capsys):
    assert batch("--csv", _csv(tmp_path, "query,size\ngood,1\n,\nbad,2\n")) == 1
    first = _results(tmp_path)[0]
    rows = _read(first)
    assert [r["成否"] for r in rows] == ["ok", "NG"]
    assert "終了コード 3" in rows[1]["エラー"]
    assert rows[0]["結果フォルダ"] != rows[1]["結果フォルダ"]
    assert "--retry-failed" in capsys.readouterr().out

    # Excel で値を直して Shift_JIS で保存し直しても、やり直しに使える
    fixed = tmp_path / "fixed.csv"
    fixed.write_bytes(first.read_text(encoding="utf-8-sig").replace("bad,2", "直した,2").encode("cp932"))
    assert batch("--retry-failed", fixed) == 0
    second = _results(tmp_path)[1]
    again = _read(second)
    assert again[0] == rows[0]  # 成功した行は前回のまま
    assert _got(again[1]) == "直した|2|"
    assert again[1]["エラー"] == ""
    assert len(list(second.parent.glob("row-*"))) == 1

    assert batch("--retry-failed", second) == 0
    assert "やり直す行はありません" in capsys.readouterr().out
    assert len(_results(tmp_path)) == 2


def test_dry_run_reports_columns_without_running(tmp_path, batch, capsys):
    assert batch("--csv", _csv(tmp_path, "検索語,size\na,1\n"), "--dry-run") == 1
    out = capsys.readouterr().out
    assert "足りない列: query" in out and "使わない列: 検索語" in out and "memo" in out
    assert batch("--csv", _csv(tmp_path, "query\na\n"), "--dry-run") == 0
    assert batch("--csv", _csv(tmp_path, "query,size\na,1\n,2\n"), "--dry-run") == 1
    assert "3行目" in capsys.readouterr().out
    assert not (tmp_path / "a").exists()


def test_empty_required_cell_fails_only_that_row(tmp_path, batch):
    assert batch("--csv", _csv(tmp_path, "query,size\n,1\nb,\n")) == 1
    rows = _read(_results(tmp_path)[0])
    assert [r["成否"] for r in rows] == ["NG", "ok"]
    assert "'query' が必要" in rows[0]["エラー"]
    assert _got(rows[1]) == "b|10|"  # 空のセルは既定値になる


def test_interrupted_run_can_be_resumed(tmp_path, batch, monkeypatch):
    real, calls = runner.run, []

    def stop_at_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, "run", stop_at_second)
    assert batch("--csv", _csv(tmp_path, "query\na\nb\nc\n")) == 130
    first = _results(tmp_path)[0]
    assert [r["成否"] for r in _read(first)] == ["ok", "不明", "未実行"]
    assert batch("--retry-failed", first) == 0
    assert [r["成否"] for r in _read(_results(tmp_path)[1])] == ["ok", "ok", "ok"]
    assert len(calls) == 4


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("検索語\na\n".encode(), "足りない列があります: query"),
        ("query,query\na,b\n".encode(), "同じ名前の列"),
        ("query\na,b\n".encode(), "2行目の列が見出しより多い"),
        ("query\n".encode(), "実行する行がありません"),
        (b"", "列の名前がありません"),
        ("query,成否\na,\n".encode(), "--retry-failed"),
        ("query\na\n".encode("utf-16"), "文字コードを読めません"),
    ],
)
def test_bad_tables_are_refused_before_running(tmp_path, batch, capsys, data, message):
    path = tmp_path / "t.csv"
    path.write_bytes(data)
    assert batch("--csv", path) == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "a").exists()


def test_retry_needs_a_results_file(tmp_path, batch, capsys):
    assert batch("--retry-failed", _csv(tmp_path, "query\na\n")) == 2
    assert "前回の結果ではありません" in capsys.readouterr().err
    assert batch("--csv", tmp_path / "none.csv") == 2
    assert "一覧表を開けません" in capsys.readouterr().err


def test_action_without_params_gets_every_column(tmp_path):
    llms = tmp_path / "llms.txt"
    llms.write_text(f"actions:\n  - name: free\n    type: script\n    effect: read\n    command: {Path(sys.executable).as_posix()} -c \"{CHECK}\" ${{params.x}}\n", encoding="utf-8")
    assert main(["--llms", str(llms), "--artifacts", str(tmp_path / "a"), "batch", "free", "--csv", str(_csv(tmp_path, "x\n1\n"))]) == 0
    assert _got(_read(_results(tmp_path)[0])[0]) == "1"


def _statuses(tmp_path: Path) -> list[str]:
    return [r["成否"] for r in _read(_results(tmp_path)[-1])]


def test_stops_after_consecutive_failures(tmp_path, batch, capsys):
    table = _csv(tmp_path, "query\nbad\nbad\na\nbad\nbad\nbad\nb\nc\n")
    assert batch("--csv", table) == 1
    assert _statuses(tmp_path) == ["NG", "NG", "ok", "NG", "NG", "NG", "未実行", "未実行"]  # 成功すると数え直す
    out = capsys.readouterr().out
    assert "3行続けて失敗" in out and "成功 1行 / 失敗 5行 / 未実行 2行" in out

    assert batch("--csv", table, "--stop-after", 2) == 1
    assert _statuses(tmp_path) == ["NG", "NG"] + ["未実行"] * 6
    assert batch("--csv", table, "--stop-after", 0) == 1
    assert _statuses(tmp_path) == ["NG", "NG", "ok", "NG", "NG", "NG", "ok", "ok"]


def test_limit_runs_only_the_first_rows_and_can_be_continued(tmp_path, batch, capsys):
    assert batch("--csv", _csv(tmp_path, "query\na\nb\nbad\nc\n"), "--limit", 2) == 0
    assert _statuses(tmp_path) == ["ok", "ok", "未実行", "未実行"]
    out = capsys.readouterr().out
    assert "未実行 2行" in out and "--retry-failed" in out

    assert batch("--retry-failed", _results(tmp_path)[-1], "--limit", 1) == 1
    assert _statuses(tmp_path) == ["ok", "ok", "NG", "未実行"]
    with pytest.raises(SystemExit):
        batch("--csv", tmp_path / "一覧.csv", "--limit", 0)


class _Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize("effect", ["effect: write", "effect: Read?", ""])  # 読めない印も書き込みとして扱う
def test_write_actions_ask_before_running(tmp_path, monkeypatch, capsys, effect):
    llms = tmp_path / "llms.txt"
    llms.write_text(LLMS.replace("effect: read", effect), encoding="utf-8")
    table = _csv(tmp_path, "query\na\nb\nc\n")
    argv = ["--llms", str(llms), "--artifacts", str(tmp_path / "a"), "batch", "check", "--csv", str(table), "--limit", "2"]

    def answer(text, stdin=_Terminal):
        monkeypatch.setattr(sys, "stdin", stdin(text))
        return main(argv)

    assert answer("y\n", io.StringIO) == 2  # 端末でなければ、答えが流れてきても始めない
    assert "--yes" in capsys.readouterr().err
    assert answer("") == 2
    assert "--yes" in capsys.readouterr().err
    assert answer("\n") == 2
    assert "2行に実行します（残りの1行は実行しません）" in capsys.readouterr().err
    assert not (tmp_path / "a").exists()

    assert answer("ｙ\n") == 0
    assert _statuses(tmp_path) == ["ok", "ok", "未実行"]
    argv.append("--yes")
    assert answer("", io.StringIO) == 0
    assert len(_results(tmp_path)) == 2


def test_secret_comes_from_the_environment_not_the_table(tmp_path, monkeypatch, capsys):
    llms = tmp_path / "llms.txt"
    llms.write_text(LLMS.replace("- name: memo", "- name: pass-word\n        required: true\n        secret: true"), encoding="utf-8")
    seen = []
    monkeypatch.setattr(runner, "run", lambda action, params, **_: seen.append(params) or {"ok": True, "run_dir": "d"})
    monkeypatch.delenv("BYKILT_SECRET_PASS_WORD", raising=False)

    def batch(text, *argv):
        return main(["--llms", str(llms), "--artifacts", str(tmp_path / "a"), "batch", "check", "--csv", str(_csv(tmp_path, text)), *argv])

    for argv in ([], ["--dry-run"]):
        assert batch("query,pass-word\na,hunter2\n", *argv) == 2
        err = capsys.readouterr().err
        assert "BYKILT_SECRET_PASS_WORD" in err and "hunter2" not in err

    assert batch("query\na\n") == 2
    assert "BYKILT_SECRET_PASS_WORD" in capsys.readouterr().err
    assert batch("query\na\n", "--dry-run") == 1
    assert "足りません" in capsys.readouterr().out
    assert not (tmp_path / "a").exists() and not seen

    monkeypatch.setenv("BYKILT_SECRET_PASS_WORD", "hunter2")
    assert batch("query\na\n", "--dry-run") == 0
    assert batch("query\na\nb\n") == 0
    assert [p["pass-word"] for p in seen] == ["hunter2", "hunter2"]
    out = capsys.readouterr()
    assert "hunter2" not in out.out + out.err + _results(tmp_path)[0].read_text(encoding="utf-8-sig")


@pytest.fixture
def write_batch(tmp_path):
    """書き込む操作。動いた行を done.txt に足し、値が hang の行は足してから止まったままになる。"""
    (tmp_path / "write.py").write_text(
        "import sys, time\n"
        "open('done.txt', 'a', encoding='utf-8').write(sys.argv[1] + '\\n')\n"
        "time.sleep(60 if sys.argv[1] == 'hang' else 0)\n",
        encoding="utf-8",
    )
    llms = tmp_path / "llms.txt"
    llms.write_text(
        "actions:\n  - name: check\n    type: script\n    effect: write\n    params:\n"
        "      - name: query\n        required: true\n    command: python write.py ${params.query}\n",
        encoding="utf-8",
    )
    return lambda *argv: ["--llms", str(llms), "--artifacts", str(tmp_path / "a"), "batch", "check", "--yes", *map(str, argv)]


def _done(tmp_path: Path) -> list[str]:
    path = tmp_path / "done.txt"
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8-sig")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8-sig")


def test_killed_run_never_repeats_a_write(tmp_path, write_batch, capsys):
    table = _csv(tmp_path, "query\na\nhang\nc\n")
    child = subprocess.Popen([sys.executable, "-m", "bykilt", *write_batch("--csv", table)], stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while _done(tmp_path) != ["a", "hang"]:
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        first = _results(tmp_path)[0]
        # まだ動いている間は、続きも、最初からのやり直しも始めない
        assert main(write_batch("--retry-failed", first)) == 2
        assert "まだ動いています" in capsys.readouterr().err
        assert main(write_batch("--csv", table)) == 2
    finally:
        child.kill()  # 電源断や強制終了の代わり
        child.wait()
    assert _statuses(tmp_path) == ["ok", "不明", "未実行"]
    capsys.readouterr()

    # 同じコマンドをもう一度打っても、最初からは動かない
    assert main(write_batch("--csv", table)) == 2
    assert "--retry-failed" in capsys.readouterr().err

    # 続きは、不明の行を残して進む
    assert main(write_batch("--retry-failed", first)) == 1
    second = _results(tmp_path)[-1]
    assert _statuses(tmp_path) == ["ok", "不明", "ok"]
    assert "3行目" in capsys.readouterr().out
    assert _done(tmp_path) == ["a", "hang", "c"]

    # 古い結果からは続けられない。別の場所に保存し直しても同じ
    copy = tmp_path / "copy.csv"
    copy.write_bytes(first.read_bytes())
    for old in (first, copy):
        assert main(write_batch("--retry-failed", old)) == 2
        assert str(second) in capsys.readouterr().err

    # 不明だけになったら、人が直すまで動かない
    assert main(write_batch("--retry-failed", second)) == 1
    assert main(write_batch("--retry-failed", second, "--dry-run")) == 1
    assert "書き込めたか分かりません" in capsys.readouterr().out
    _edit(second, "hang,不明", "hang,済")
    assert main(write_batch("--retry-failed", second)) == 2
    assert "どれかで書いてください" in capsys.readouterr().err
    _edit(second, "hang,済", "b,未実行")
    assert main(write_batch("--retry-failed", second)) == 0
    assert _done(tmp_path) == ["a", "hang", "c", "b"]


def test_row_marked_ok_by_a_person_is_not_run(tmp_path, write_batch, monkeypatch):
    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(runner, "run", stop)
        assert main(write_batch("--csv", _csv(tmp_path, "query\na\nb\n"))) == 130
    first = _results(tmp_path)[0]
    _edit(first, "a,不明", "a,ＯＫ")
    assert main(write_batch("--retry-failed", first)) == 0
    assert _done(tmp_path) == ["b"]


def test_unwritable_result_of_a_row_is_unknown(tmp_path, write_batch, monkeypatch):
    def fail(*args, **kwargs):  # 操作は終わったが、結果を書くところで失敗した
        raise OSError("disk full")

    monkeypatch.setattr(runner, "run", fail)
    assert main(write_batch("--csv", _csv(tmp_path, "query\na\n"))) == 1
    assert _statuses(tmp_path) == ["不明"]


def test_stops_before_a_row_when_results_cannot_be_saved(tmp_path, write_batch, monkeypatch, capsys):
    real, calls = os.replace, []

    def replace(*args):
        calls.append(1)
        if len(calls) > 2:  # 1行目を動かしたあと、ずっと開かれたまま
            raise PermissionError("in use")
        real(*args)

    monkeypatch.setattr(batch_module, "SAVE_WAIT", 0.1)
    monkeypatch.setattr(os, "replace", replace)
    assert main(write_batch("--csv", _csv(tmp_path, "query\na\nb\n"))) == 1
    assert "止めました" in capsys.readouterr().out
    assert _done(tmp_path) == ["a"]
    assert _statuses(tmp_path) == ["不明", "未実行"]


def test_waits_while_another_program_holds_the_results(tmp_path, write_batch, monkeypatch):
    real, calls = os.replace, []

    def replace(*args):
        calls.append(1)
        if len(calls) == 3:
            raise PermissionError("in use")
        real(*args)

    monkeypatch.setattr(os, "replace", replace)
    assert main(write_batch("--csv", _csv(tmp_path, "query\na\nb\n"))) == 0
    assert _statuses(tmp_path) == ["ok", "ok"]


@pytest.mark.parametrize("error", ["=1+1: x", "+1", "-1", "@A1", "＝1", "\t=1"])
def test_error_is_not_a_formula_in_excel(tmp_path, batch, monkeypatch, error):
    monkeypatch.setattr(runner, "run", lambda *a, **_: {"ok": False, "error": error, "run_dir": "d"})
    table = _csv(tmp_path, "query\n=1+1\n-5\n")
    assert batch("--csv", table) == 1
    rows = _read(_results(tmp_path)[0])
    assert [r["エラー"] for r in rows] == ["'" + error.strip()] * 2
    assert [r["query"] for r in rows] == ["=1+1", "-5"]  # 渡された値は変えない。やり直しで同じ値を使うため
    # 読み戻して保存し直しても、' は増えない
    assert batch("--retry-failed", _results(tmp_path)[0], "--limit", 1) == 1
    assert _read(_results(tmp_path)[-1])[1]["エラー"] == "'" + error.strip()
