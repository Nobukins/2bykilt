"""一覧表（CSV）の1行を1回として、同じアクションを順に実行する。"""

from __future__ import annotations

import csv
import io
import os
import re
import sys
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TextIO

from bykilt.actions import Action, ActionError

STATUS, ERROR, RUN_DIR = RESULT_COLUMNS = ("成否", "エラー", "結果フォルダ")
OK, NG, PENDING = "ok", "NG", "未実行"
STOP_AFTER = 3  # 続けてこの行数だけ失敗したら止める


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


def is_read_only(action: Action) -> bool:
    """effect: read と書いた操作だけを読むだけとみなす。印がなければ書き込む操作として扱う。"""
    return action.raw.get("effect") == "read"


def secret_variables(action: Action) -> dict[str, str]:
    """secret: true のパラメータと、その値を入れる環境変数の名前。"""
    return {
        str(p["name"]): "BYKILT_SECRET_" + re.sub(r"\W", "_", str(p["name"])).upper()
        for p in action.raw.get("params") or []
        if p.get("secret")
    }


def secret_values(action: Action) -> dict[str, str]:
    found = {name: os.environ.get(variable, "") for name, variable in secret_variables(action).items()}
    return {name: value for name, value in found.items() if value}


def missing_secrets(action: Action) -> list[str]:
    """必須で既定値がないのに、値が入っていない環境変数。"""
    variables, given = secret_variables(action), secret_values(action)
    return [
        variables[p.name]
        for p in action.params
        if p.name in variables and p.required and p.default is None and p.name not in given
    ]


def refuse_secret_columns(action: Action, table: Table, source: Path) -> None:
    """CSV の値は results.csv にも写るので、秘密の列があれば読んだ時点で断る。"""
    found = {name: variable for name, variable in secret_variables(action).items() if name in table.header}
    if found:
        raise ActionError(
            f"{source}: {', '.join(found)} は秘密の値（secret: true）なので、一覧表には書けません。"
            f"列ごと消して、環境変数 {', '.join(found.values())} に入れてください（全部の行で同じ値を使います）"
        )


def missing_columns(action: Action, table: Table) -> list[str]:
    secrets = secret_variables(action)
    return [
        p.name
        for p in action.params
        if p.required and p.default is None and p.name not in table.header and p.name not in secrets
    ]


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
    variables, secrets, unset = secret_variables(action), secret_values(action), missing_secrets(action)
    absent = [
        p.name for p in action.params if p.name not in table.header and p.name not in missing and p.name not in variables
    ]
    print(f"{action.name}: {len(targets)}行を実行します（確認だけで、まだ実行していません）")
    print(f"  足りない列: {', '.join(missing) or 'なし'}")
    print(f"  使わない列: {', '.join(extra) or 'なし'}")
    if absent:
        print(f"  省略した列（既定値か空で実行）: {', '.join(absent)}")
    for name, variable in variables.items():
        state = "設定済み" if name in secrets else "足りません" if variable in unset else "未設定（既定値か空で実行）"
        print(f"  環境変数で渡す値: {name} = {variable}（{state}）")
    problems = len(missing) + len(unset)
    for row in targets:
        try:
            action.resolve_params(row_params(action, {**table.values(row), **secrets}))
        except ActionError as e:
            if not missing and not unset:  # 列や環境変数がないときに、同じ指摘を行の数だけ並べない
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


def confirm(action: Action, count: int, remaining: int) -> bool:
    """書き込むかもしれない操作は、件数を見せて人に確かめる。人がいなければ ActionError。"""
    needs_yes = "確認に答える人がいないため、実行しませんでした。無人で動かすときは --yes を付けてください"
    kind = "書き込む操作" if action.raw.get("effect") == "write" else "effect の印がなく、書き込むかもしれない操作"
    rest = f"（残りの{remaining}行は実行しません）" if remaining else ""
    # 標準出力をファイルに向けていても見えるように、標準エラーに出す
    print(f"{action.name}（{kind}）を {count}行に実行します{rest}", file=sys.stderr)
    if sys.stdin is None or not sys.stdin.isatty():
        raise ActionError(needs_yes)
    print("始めますか？ [y/N]: ", end="", file=sys.stderr, flush=True)
    try:
        answer = input()
    except EOFError as e:  # Windows の NUL は端末に見えるが、答えは返ってこない
        raise ActionError(needs_yes) from e
    return unicodedata.normalize("NFKC", answer).strip().lower() in ("y", "yes", "はい")


def run_batch(
    action: Action,
    source: Path,
    *,
    retry: bool = False,
    dry_run: bool = False,
    limit: int | None = None,
    stop_after: int = STOP_AFTER,
    yes: bool = False,
    root: Path,
    artifacts: Path,
    headless: bool = True,
    record_video: bool = True,
) -> int:
    """一覧表を実行して終了コードを返す（0: 全部成功、1: 失敗か問題あり、2: 始めなかった、130: 中断）。

    limit は先頭から実行する行数、stop_after は続けて何行失敗したら止めるか（0 なら止めない）。
    """
    table = read_table(source, retry=retry)
    refuse_secret_columns(action, table, source)
    targets = [row for row in table.rows if row.status != OK]
    if not targets:
        print("やり直す行はありません（すべて成功しています）")
        return 0
    waiting = len(targets)
    targets = targets[:limit]
    if dry_run:
        return 1 if check(action, table, targets) else 0
    missing = missing_columns(action, table)
    if missing:
        raise ActionError(f"{source}: 足りない列があります: {', '.join(missing)}（--dry-run で確認できます）")
    unset = missing_secrets(action)
    if unset:
        raise ActionError(f"秘密の値が入っていません。環境変数 {', '.join(unset)} に入れてください")
    extra = extra_columns(action, table)
    if extra:
        print(f"使わない列: {', '.join(extra)}", flush=True)
    if not yes and not is_read_only(action):
        try:
            if not confirm(action, len(targets), waiting - len(targets)):
                print("実行しませんでした")
                return 2
        except KeyboardInterrupt:
            print("実行しませんでした")
            return 130

    from bykilt.runner import run

    batch_dir = _new_dir(artifacts, action)
    results = batch_dir / "results.csv"
    secrets = secret_values(action)
    streak = 0
    for row in targets:
        row.status, row.error, row.run_dir = PENDING, "", ""
    # 途中で止まってもそこまでの結果が残るように、開いたまま1行ごとに書き直す（BOM は Excel 用）
    with results.open("w", encoding="utf-8-sig", newline="") as fh:
        _save(fh, table)
        try:
            for done, row in enumerate(targets, start=1):
                _run_row(run, action, {**table.values(row), **secrets}, row, batch_dir, root=root, headless=headless, record_video=record_video)
                _save(fh, table)
                note = f": {row.error.splitlines()[0]}" if row.error else ""
                print(f"[{done}/{len(targets)}] {row.status}  {row.number}行目{note}", flush=True)
                streak = 0 if row.status == OK else streak + 1
                if stop_after and streak >= stop_after and done < len(targets):
                    print(f"{streak}行続けて失敗したので止めました。残りの{len(targets) - done}行は実行していません")
                    break
        except KeyboardInterrupt:
            print("中断しました")
            code = 130
        else:
            code = 1 if any(row.status != OK for row in targets) else 0

    ok = sum(row.status == OK for row in targets)
    ng = sum(row.status == NG for row in targets)
    print(f"成功 {ok}行 / 失敗 {ng}行 / 未実行 {waiting - ok - ng}行")
    print(f"結果: {results}")
    if ok < waiting:
        print(f'やり直しと続き: bykilt batch {action.name} --retry-failed "{results}"')
    return code


def _run_row(run, action: Action, values: dict[str, str], row: Row, batch_dir: Path, **options) -> None:
    try:
        params = row_params(action, values)
        result = run(action, params, artifacts=batch_dir / f"row-{row.number:04d}", **options)
    except Exception as e:  # 保存先を作れないなど。残りの行は続ける
        row.status, row.error = NG, f"{type(e).__name__}: {e}"
        return
    row.run_dir = result["run_dir"]
    if result["ok"]:
        row.status = OK
    else:
        row.status, row.error = NG, result["error"].strip() or "原因不明の失敗"
