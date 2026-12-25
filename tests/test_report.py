import csv
import json
from datetime import datetime

import pytest

from bykilt import cli
from bykilt.report import main

LLMS = """actions:
  - name: 残高照会
    type: script
    manual_minutes: 10
    command: python -c "pass"
  - name: rate
    type: script
    manual_minutes: 2.5
    command: python -c "pass"
  - name: no-estimate
    type: script
    command: python -c "pass"
"""


@pytest.fixture
def site(tmp_path):
    (tmp_path / "llms.txt").write_text(LLMS, encoding="utf-8")
    (tmp_path / "a").mkdir()
    return tmp_path


def _save(folder, action, ok, stamp="20270405-101500", n=1):
    for i in range(n):
        run_dir = folder / "runs" / f"{stamp}-x-{i}"
        run_dir.mkdir(parents=True)
        (run_dir / "result.json").write_text(json.dumps({"action": action, "ok": ok}), encoding="utf-8")


def _report(site, *extra, month="2027-04", cost="3000"):
    return main(["--month", month, "--hourly-cost", cost, "--llms", str(site / "llms.txt"), "--artifacts", str(site / "a"), *extra])


def _rows(site, month="2027-04"):
    with (site / "a" / "report" / f"{month}.csv").open(encoding="utf-8-sig", newline="") as fh:
        return {row["操作"]: row for row in csv.DictReader(fh)}


def test_counts_single_and_batch_runs(site, capsys):
    _save(site / "a", "残高照会", True, n=2)
    _save(site / "a", "残高照会", False, stamp="20270406-101500")
    for row in (2, 3, 4):
        _save(site / "a" / "batch" / "20270407-090000-x" / f"row-{row:04d}", "残高照会", True)
    assert _report(site) == 0
    assert _rows(site)["残高照会"] == {
        "操作": "残高照会", "実行件数": "6", "成功件数": "5", "成功率（%）": "83.3",
        "手作業（分/件）": "10", "減った時間（分）": "50", "金額（円）": "2500",
    }
    text = (site / "a" / "report" / "2027-04.md").read_text(encoding="utf-8")
    assert text in capsys.readouterr().out
    assert "| 残高照会 | 6 | 5 | 83.3 | 10 | 50 | 2,500 |" in text
    assert "仮定に基づく算出" in text and "残業代や外注費" in text


def test_no_estimate_shows_counts_only(site):
    _save(site / "a", "no-estimate", True, n=3)
    _save(site / "a", "removed", True, stamp="20270406-000000")
    _save(site / "a", "rate", True, stamp="20270407-000000")
    assert _report(site) == 0
    rows = _rows(site)
    for name, count in (("no-estimate", "3"), ("removed", "1")):  # removed は今の llms.txt にない操作
        assert (rows[name]["実行件数"], rows[name]["減った時間（分）"], rows[name]["金額（円）"]) == (count, "", "")
    text = (site / "a" / "report" / "2027-04.md").read_text(encoding="utf-8")
    assert "| no-estimate | 3 | 3 | 100 | — | — | — |" in text
    assert "| **合計** | 5 | 5 | 100 | — | 2.5 | 125 |" in text


def test_only_failures_save_nothing(site):
    _save(site / "a", "残高照会", False, n=2)
    assert _report(site) == 0
    row = _rows(site)["残高照会"]
    assert (row["成功率（%）"], row["減った時間（分）"], row["金額（円）"]) == ("0", "0", "0")


def test_only_the_given_month(site):
    for stamp in ("20270331-235959", "20270401-000000", "20270430-235959", "20270501-000000"):
        _save(site / "a", "rate", True, stamp=stamp)
    assert _report(site) == 0
    assert _rows(site)["rate"]["実行件数"] == "2"


def test_month_without_runs(site):
    assert _report(site, month="2027-05") == 0
    assert "実行はありません" in (site / "a" / "report" / "2027-05.md").read_text(encoding="utf-8")
    assert _rows(site, "2027-05") == {}


def test_broken_records_are_reported_not_counted(site, capsys):
    _save(site / "a", "rate", True)
    for i, content in enumerate((b"{", b"[]", b'{"action": "rate"}', b"\xff")):
        run_dir = site / "a" / "runs" / f"20270408-00000{i}-rate"
        run_dir.mkdir()
        (run_dir / "result.json").write_bytes(content)
    assert _report(site) == 0
    out, err = capsys.readouterr()
    assert "読めない記録が 4件" in out and err.count("読めない記録: ") == 4
    assert _rows(site)["rate"]["実行件数"] == "1"


def test_pipe_in_name_keeps_the_table(site):
    _save(site / "a", "a|b", True)
    assert _report(site) == 0
    assert "| a\\|b | 1 |" in (site / "a" / "report" / "2027-04.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("value", ["-1", "ten", "true", ".nan", "[1]"])
def test_bad_manual_minutes_is_an_error(site, capsys, value):
    (site / "llms.txt").write_text(LLMS.replace("manual_minutes: 10", f"manual_minutes: {value}"), encoding="utf-8")
    _save(site / "a", "残高照会", True)
    assert _report(site) == 2
    assert "manual_minutes" in capsys.readouterr().err


@pytest.mark.parametrize("kw", [{"month": "2027-13"}, {"month": "2027-4"}, {"cost": "0"}, {"cost": "-5"}, {"cost": "nan"}])
def test_bad_arguments(site, kw):
    with pytest.raises(SystemExit) as e:
        _report(site, **kw)
    assert e.value.code == 2


def test_missing_folder_or_llms(site, capsys):
    assert _report(site, "--artifacts", str(site / "none")) == 2
    assert _report(site, "--llms", str(site / "none.txt")) == 2
    assert capsys.readouterr().err.count("error: ") == 2


def test_reads_what_run_and_batch_really_write(site):
    """結果フォルダの置き方が変わったら、ここで気づく。"""
    table = site / "list.csv"
    table.write_text("memo\nx\ny\n", encoding="utf-8")
    base = ["--llms", str(site / "llms.txt"), "--artifacts", str(site / "a")]
    before = f"{datetime.now():%Y-%m}"
    assert cli.main([*base, "run", "rate"]) == 0
    assert cli.main([*base, "batch", "rate", "--csv", str(table), "--yes"]) == 0
    month = f"{datetime.now():%Y-%m}"
    if month != before:
        pytest.skip("実行中に月が変わった")
    assert _report(site, "--out", str(site / "out"), month=month) == 0
    with (site / "out" / f"{month}.csv").open(encoding="utf-8-sig", newline="") as fh:
        assert [row["成功件数"] for row in csv.DictReader(fh)] == ["3"]


@pytest.mark.parametrize("name", ["=1+1", "+1", "-1", "@SUM(1)", " =1+1", "\t=1+1"])
def test_action_name_is_not_a_formula_in_excel(site, name):
    _save(site / "a", name, True)
    assert _report(site) == 0
    assert list(_rows(site)) == ["'" + name]
