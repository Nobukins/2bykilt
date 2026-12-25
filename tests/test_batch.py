import csv
import sys
from pathlib import Path

import pytest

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
    assert [r["成否"] for r in _read(first)] == ["ok", "未実行", "未実行"]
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
    llms.write_text(f"actions:\n  - name: free\n    type: script\n    command: {Path(sys.executable).as_posix()} -c \"{CHECK}\" ${{params.x}}\n", encoding="utf-8")
    assert main(["--llms", str(llms), "--artifacts", str(tmp_path / "a"), "batch", "free", "--csv", str(_csv(tmp_path, "x\n1\n"))]) == 0
    assert _got(_read(_results(tmp_path)[0])[0]) == "1"
