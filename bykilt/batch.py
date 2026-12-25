"""一覧表（CSV）の1行を1回として、同じアクションを順に実行する。"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TextIO

from bykilt.actions import Action, ActionError

STATUS, ERROR, RUN_DIR = RESULT_COLUMNS = ("成否", "エラー", "結果フォルダ")
OK, NG, PENDING = "ok", "NG", "未実行"


@dataclass
class Row:
    number: int  # Excel で開いたときの行番号（見出しが1行目）
    cells: list[str]
    status: str = PENDING
    error: str = ""
    run_dir: str = ""


@dataclass
class Table:
    header: list[str]
    rows: list[Row]

    def values(self, row: Row) -> dict[str, str]:
        return {name: cell for name, cell in zip(self.header, row.cells) if name}


def _decode(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ActionError(f"一覧表を開けません: {path}（{e.strerror}）") from e
    for encoding in ("utf-8-sig", "cp932"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\0" not in text:  # UTF-16 や .xlsx は CSV として読まない
            return text
    raise ActionError(f"{path}: 文字コードを読めません。Excel で「CSV UTF-8」か「CSV」を選んで保存し直してください")


def read_table(path: Path, *, retry: bool = False) -> Table:
    """CSV を読む。retry なら前回の results.csv として、結果の列も読み戻す。"""
    try:
        records = list(csv.reader(io.StringIO(_decode(path), newline="")))
    except csv.Error as e:
        raise ActionError(f"{path}: CSV として読めません: {e}") from e
    header = [name.strip() for name in records[0]] if records else []
    if not any(header):
        raise ActionError(f"{path}: 1行目に列の名前がありません")
    names = [name for name in header if name]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise ActionError(f"{path}: 同じ名前の列があります: {', '.join(repeated)}")

    if retry:
        if tuple(header[-3:]) != RESULT_COLUMNS:
            raise ActionError(f"{path}: 前回の結果ではありません。bykilt batch が出した results.csv を渡してください")
        header = header[:-3]
    else:
        reserved = [name for name in RESULT_COLUMNS if name in header]
        if reserved:
            raise ActionError(
                f"{path}: {', '.join(reserved)} は結果用の列名です。"
                "失敗した行のやり直しなら --retry-failed に渡し、そうでなければ列名を変えてください"
            )

    width = len(header) + (3 if retry else 0)
    rows = []
    for number, cells in enumerate(records[1:], start=2):
        if not any(cell.strip() for cell in cells):
            continue
        if any(cells[width:]):
            raise ActionError(f"{path}: {number}行目の列が見出しより多いです（値の中のカンマは \" で囲みます）")
        cells = (cells + [""] * width)[:width]
        if retry:
            rows.append(Row(number, cells[:-3], *cells[-3:]))
        else:
            rows.append(Row(number, cells))
    if not rows:
        raise ActionError(f"{path}: 実行する行がありません")
    return Table(header, rows)


def missing_columns(action: Action, table: Table) -> list[str]:
    return [p.name for p in action.params if p.required and p.default is None and p.name not in table.header]


def extra_columns(action: Action, table: Table) -> list[str]:
    """実行に使わない列。params のないアクションには run と同じく全部の列を渡す。"""
    known = {p.name for p in action.params}
    return [name for name in table.header if name and name not in known] if known else []


def row_params(action: Action, values: dict[str, str]) -> dict[str, str]:
    """空のセルは「指定なし」として、既定値や必須の検査が働くようにする。"""
    if not action.params:
        return values
    params = {}
    for p in action.params:
        value = values.get(p.name, "")
        if value or (p.default is None and not p.required):
            params[p.name] = value
    return params


def check(action: Action, table: Table, targets: list[Row]) -> int:
    """実行せずに列の過不足と空の必須セルを表示し、問題の数を返す。"""
    missing, extra = missing_columns(action, table), extra_columns(action, table)
    absent = [p.name for p in action.params if p.name not in table.header and p.name not in missing]
    print(f"{action.name}: {len(targets)}行を実行します（確認だけで、まだ実行していません）")
    print(f"  足りない列: {', '.join(missing) or 'なし'}")
    print(f"  使わない列: {', '.join(extra) or 'なし'}")
    if absent:
        print(f"  省略した列（既定値か空で実行）: {', '.join(absent)}")
    problems = len(missing)
    for row in targets:
        try:
            action.resolve_params(row_params(action, table.values(row)))
        except ActionError as e:
            if not missing:  # 列ごとないときに、同じ指摘を行の数だけ並べない
                print(f"  {row.number}行目: {e}")
                problems += 1
    return problems


def _new_dir(artifacts: Path, action: Action) -> Path:
    safe = re.sub(r"[^\w.-]", "_", action.name)
    base = artifacts.resolve() / "batch" / f"{datetime.now():%Y%m%d-%H%M%S}-{safe}"
    path, n = base, 1
    while True:
        try:
            path.mkdir(parents=True)
            return path
        except FileExistsError:
            n += 1
            path = base.with_name(f"{base.name}-{n}")


def _save(fh: TextIO, table: Table) -> None:
    fh.seek(0)
    writer = csv.writer(fh)
    writer.writerow([*table.header, *RESULT_COLUMNS])
    for row in table.rows:
        writer.writerow([*row.cells, row.status, row.error, row.run_dir])
    fh.truncate()
    fh.flush()


def run_batch(
    action: Action,
    source: Path,
    *,
    retry: bool = False,
    dry_run: bool = False,
    root: Path,
    artifacts: Path,
    headless: bool = True,
    record_video: bool = True,
) -> int:
    """一覧表を実行して終了コードを返す（0: 全部成功、1: 失敗か問題あり、130: 中断）。"""
    table = read_table(source, retry=retry)
    targets = [row for row in table.rows if row.status != OK]
    if not targets:
        print("やり直す行はありません（すべて成功しています）")
        return 0
    if dry_run:
        return 1 if check(action, table, targets) else 0
    missing = missing_columns(action, table)
    if missing:
        raise ActionError(f"{source}: 足りない列があります: {', '.join(missing)}（--dry-run で確認できます）")
    extra = extra_columns(action, table)
    if extra:
        print(f"使わない列: {', '.join(extra)}")

    from bykilt.runner import run

    batch_dir = _new_dir(artifacts, action)
    results = batch_dir / "results.csv"
    for row in targets:
        row.status, row.error, row.run_dir = PENDING, "", ""
    # 途中で止まってもそこまでの結果が残るように、開いたまま1行ごとに書き直す（BOM は Excel 用）
    with results.open("w", encoding="utf-8-sig", newline="") as fh:
        _save(fh, table)
        try:
            for done, row in enumerate(targets, start=1):
                _run_row(run, action, table, row, batch_dir, root=root, headless=headless, record_video=record_video)
                _save(fh, table)
                note = f": {row.error.splitlines()[0]}" if row.error else ""
                print(f"[{done}/{len(targets)}] {row.status}  {row.number}行目{note}", flush=True)
        except KeyboardInterrupt:
            print("中断しました")
            code = 130
        else:
            code = 1 if any(row.status != OK for row in targets) else 0

    failed = [row for row in targets if row.status != OK]
    print(f"成功 {len(targets) - len(failed)}行 / 失敗・未実行 {len(failed)}行")
    print(f"結果: {results}")
    if failed:
        print(f'やり直し: bykilt batch {action.name} --retry-failed "{results}"')
    return code


def _run_row(run, action: Action, table: Table, row: Row, batch_dir: Path, **options) -> None:
    try:
        params = row_params(action, table.values(row))
        result = run(action, params, artifacts=batch_dir / f"row-{row.number:04d}", **options)
    except Exception as e:  # 保存先を作れないなど。残りの行は続ける
        row.status, row.error = NG, f"{type(e).__name__}: {e}"
        return
    row.run_dir = result["run_dir"]
    if result["ok"]:
        row.status = OK
    else:
        row.status, row.error = NG, result["error"].strip() or "原因不明の失敗"
