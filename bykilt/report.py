"""保存済みの result.json から、1か月の効果（件数・成功率・減った時間・金額）をまとめる。"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from bykilt.actions import Action, ActionError, load
from bykilt.cli import _prepare_output

# bykilt run / 画面 / AI からの実行と、bykilt batch の1行ごとの実行
RESULTS = ("runs/*/result.json", "batch/*/row-*/runs/*/result.json")
COLUMNS = ("操作", "実行件数", "成功件数", "成功率（%）", "手作業（分/件）", "減った時間（分）", "金額（円）")
_STAMP = re.compile(r"(\d{8}-\d{6})-")
_ONE, _TENTH = Decimal("1"), Decimal("0.1")


@dataclass
class Line:
    name: str
    runs: int = 0
    ok: int = 0
    minutes: Decimal | None = None  # 手作業なら1件にかかる分。None なら効果を計算しない

    @property
    def rate(self) -> Decimal:
        return _round(Decimal(self.ok * 100) / self.runs, _TENTH)

    @property
    def saved(self) -> Decimal | None:
        return None if self.minutes is None else self.minutes * self.ok

    def yen(self, hourly_cost: Decimal) -> Decimal | None:
        return None if self.saved is None else _round(self.saved * hourly_cost / 60, _ONE)


def _round(value: Decimal, unit: Decimal) -> Decimal:
    return value.quantize(unit, rounding=ROUND_HALF_UP)


def _number(value: object) -> Decimal | None:
    """0 以上の数なら Decimal、そうでなければ None。"""
    if isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() and 0 <= number < 10**9 else None


def manual_minutes(action: Action) -> Decimal | None:
    value = action.raw.get("manual_minutes")
    if value is None:
        return None
    number = _number(value)
    if number is None:
        raise ActionError(f"{action.name}: manual_minutes は 0 以上の数（分）で書きます（{value!r}）")
    return number


def _runs(artifacts: Path, month: str) -> Iterator[tuple[Path, str | None, bool]]:
    """その月の実行を (ファイル, 操作名, 成功したか) で返す。読めない記録の操作名は None。"""
    for pattern in RESULTS:
        for path in sorted(artifacts.glob(pattern)):
            # 実行した日時は result.json にないので、結果フォルダの名前から読む
            stamp = _STAMP.match(path.parent.name)
            if not stamp or not stamp[1].startswith(month.replace("-", "")):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                yield path, str(data["action"]), data["ok"] is True
            except (OSError, ValueError, KeyError, TypeError):
                yield path, None, False


def collect(artifacts: Path, actions: list[Action], month: str) -> tuple[list[Line], list[Path]]:
    """操作ごとの集計（件数の多い順）と、読めなかった記録を返す。"""
    known = {a.name: a for a in actions}
    lines: dict[str, Line] = {}
    broken = []
    for path, name, ok in _runs(artifacts, month):
        if name is None:
            broken.append(path)
            continue
        if name not in lines:
            lines[name] = Line(name, minutes=manual_minutes(known[name]) if name in known else None)
        lines[name].runs += 1
        lines[name].ok += ok
    return sorted(lines.values(), key=lambda line: (-line.runs, line.name)), broken


def _plain(value: Decimal | int | None) -> str:
    """CSV 用。余分な 0 と指数表記を出さない。"""
    if value is None:
        return ""
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _comma(value: Decimal | int | None) -> str:
    if value is None:
        return "—"
    whole, dot, rest = _plain(value).partition(".")
    return f"{int(whole):,}{dot}{rest}"


def _cells(line: Line, hourly_cost: Decimal) -> list[Decimal | int | None]:
    return [line.runs, line.ok, line.rate, line.minutes, line.saved, line.yen(hourly_cost)]


def to_markdown(lines: list[Line], broken: list[Path], month: str, hourly_cost: Decimal) -> str:
    year, mon = month.split("-")
    out = [f"# 2bykilt の効果（{year}年{int(mon)}月）", ""]
    runs, ok = sum(line.runs for line in lines), sum(line.ok for line in lines)
    valued = [line for line in lines if line.minutes is not None]
    saved = sum((line.saved for line in valued), Decimal(0))
    yen = sum((line.yen(hourly_cost) for line in valued), Decimal(0))
    if not lines:
        out += ["この月に集計できる実行はありません。", ""]
    else:
        if valued:
            hours = _round(saved / 60, _TENTH)
            out += [f"**減った時間は {_comma(hours)}時間、金額にして {_comma(yen)}円（仮定に基づく算出）です。**", ""]
        else:
            out += ["**`manual_minutes` のある操作がないため、金額は計算していません。**", ""]
        rate = Line("", runs, ok).rate
        out += [f"実行 {_comma(runs)}件のうち {_comma(ok)}件が成功しました（成功率 {_comma(rate)}%）。", ""]
        out += [f"| {' | '.join(COLUMNS)} |", "| --- |" + " ---: |" * (len(COLUMNS) - 1)]
        for line in lines:
            name = " ".join(line.name.split()).replace("\\", "\\\\").replace("|", "\\|")
            out.append(f"| {name} | {' | '.join(_comma(cell) for cell in _cells(line, hourly_cost))} |")
        total = [runs, ok, rate, None, saved if valued else None, yen if valued else None]
        out += [f"| **合計** | {' | '.join(_comma(cell) for cell in total)} |", ""]

    out += [
        "## 計算の前提",
        "",
        f"- 金額 = 成功件数 × 手作業の時間（分/件） ÷ 60 × 1時間あたりの人件費 {_comma(hourly_cost)}円。操作ごとに1円未満を四捨五入しています。",
        "- 金額は**仮定に基づく算出**です。残業代や外注費が実際に減った額とは別のものです。",
        "- 手作業の時間は `llms.txt` の `manual_minutes` に書かれた見積もりで、実測ではありません。",
        "- 失敗した実行は効果に数えていません。準備や結果の確認に人がかけた時間は差し引いていません。",
    ]
    skipped = len(lines) - len(valued)
    if skipped:
        out.append(f"- 「—」の操作（{skipped}種類）は `manual_minutes` がないため、件数だけを出し、時間と金額の合計に含めていません。")
    if broken:
        out.append(f"- 読めない記録が {len(broken)}件あり、件数に含めていません。")
    return "\n".join(out) + "\n"


def _text_cell(text: str) -> str:
    """操作名はほかのサイトから取り込んだものもあるので、Excel が数式として動かさないようにする。"""
    return f"'{text}" if text.lstrip().startswith(("=", "+", "-", "@")) else text


def write_csv(path: Path, lines: list[Line], hourly_cost: Decimal) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:  # BOM は Excel 用
        writer = csv.writer(fh)
        writer.writerow(COLUMNS)
        for line in lines:
            writer.writerow([_text_cell(line.name), *(_plain(cell) for cell in _cells(line, hourly_cost))])


def _month(text: str) -> str:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", text):
        raise argparse.ArgumentTypeError(f"2027-04 の形で書きます: {text}")
    try:
        datetime.strptime(text, "%Y-%m")
    except ValueError:
        raise argparse.ArgumentTypeError(f"ない月です: {text}") from None
    return text


def _cost(text: str) -> Decimal:
    number = _number(text)
    if not number:
        raise argparse.ArgumentTypeError(f"0 より大きい数（円）で書きます: {text}")
    return number


def add_arguments(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--month", type=_month, required=True, metavar="YYYY-MM", help="集計する月")
    ap.add_argument("--hourly-cost", type=_cost, required=True, metavar="円", help="1時間あたりの人件費")
    ap.add_argument("--out", help="レポートの保存先フォルダ（既定: 実行結果の保存先の report）")


def execute(args: argparse.Namespace) -> int:
    llms, artifacts = Path(args.llms), Path(args.artifacts or "artifacts")
    out = Path(args.out) if args.out else artifacts / "report"
    try:
        if not artifacts.is_dir():
            raise ActionError(f"実行結果のフォルダが見つかりません: {artifacts}（--artifacts で指定できます）")
        lines, broken = collect(artifacts, load(llms), args.month)
        text = to_markdown(lines, broken, args.month, args.hourly_cost)
        out.mkdir(parents=True, exist_ok=True)
        md, table = out / f"{args.month}.md", out / f"{args.month}.csv"
        md.write_text(text, encoding="utf-8")
        write_csv(table, lines, args.hourly_cost)
    except (ActionError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(text)
    for path in broken:
        print(f"読めない記録: {path}", file=sys.stderr)
    print(f"保存先: {md}\n        {table}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    _prepare_output()
    ap = argparse.ArgumentParser(prog="python -m bykilt.report", description="1か月の実行結果から、減った時間と金額をまとめる")
    ap.add_argument("--llms", default=os.environ.get("BYKILT_LLMS", "llms.txt"), help="アクション定義のファイル（既定: ./llms.txt）")
    ap.add_argument("--artifacts", default=os.environ.get("BYKILT_ARTIFACTS"), help="実行結果の保存先（既定: ./artifacts）")
    add_arguments(ap)
    return execute(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
