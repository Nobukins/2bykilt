"""一覧表（CSV）の1行を1回として、同じアクションを順に実行する。

行を動かす前に「不明」と書いて保存し、終わったら本当の結果に置き換える。強制終了や電源断で止まると、
動いていた行が「不明」のまま残る。書き込む操作では、人が確かめて書き直すまで、その行を動かさない。
"""

from __future__ import annotations

import csv
import io
import os
import re
import sys
import time
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from bykilt.actions import Action, ActionError
from bykilt.approve import effect_label, is_read_only
from bykilt.evidence import _lock

STATUS, ERROR, RUN_DIR = RESULT_COLUMNS = ("成否", "エラー", "結果フォルダ")
OK, NG, PENDING, UNKNOWN = STATUSES = ("ok", "NG", "未実行", "不明")
STOP_AFTER = 3  # 続けてこの行数だけ失敗したら止める
RESULTS = "results.csv"
NEXT = "next.txt"  # 実行中はロックし、続きを始めたら続きの results.csv の場所を書く
SAVE_WAIT = 600.0  # Windows の Excel が results.csv を開いている間、閉じるのを待つ秒数
CUT_OFF = "実行中に止まったため、最後まで動いたか分かりません"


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
            rows.append(Row(number, cells[:-3], _status(path, number, cells[-3]), *cells[-2:]))
        else:
            rows.append(Row(number, cells))
    if not rows:
        raise ActionError(f"{path}: 実行する行がありません")
    return Table(header, rows)


def _status(path: Path, number: int, text: str) -> str:
    """人が書き直した「成否」も読む。読めない言葉を未実行とみなすと二重に動かすので断る。"""
    found = unicodedata.normalize("NFKC", text).strip().casefold()
    for status in STATUSES:
        if found == status.casefold():
            return status
    raise ActionError(f"{path}: {number}行目の{STATUS}は {'、'.join(STATUSES)} のどれかで書いてください（{text!r}）")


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


def _safe_name(action: Action) -> str:
    return re.sub(r"[^\w.-]", "_", action.name)


def _new_dir(artifacts: Path, action: Action) -> Path:
    base = artifacts.resolve() / "batch" / f"{datetime.now():%Y%m%d-%H%M%S}-{_safe_name(action)}"
    path, n = base, 1
    while True:
        try:
            path.mkdir(parents=True)
            return path
        except FileExistsError:
            n += 1
            path = base.with_name(f"{base.name}-{n}")


def _save(path: Path, table: Table) -> None:
    """電源が切れても、前の中身か新しい中身のどちらかが丸ごと残るように書く。"""
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8-sig", newline="") as fh:  # BOM は Excel 用
        writer = csv.writer(fh)
        writer.writerow([*table.header, *RESULT_COLUMNS])
        writer.writerows([*row.cells, row.status, _as_text(row.error), row.run_dir] for row in table.rows)
        fh.flush()
        os.fsync(fh.fileno())
    _when_free(lambda: os.replace(temp, path), path)
    if os.name == "nt":  # 置き換えたことまでディスクに届ける
        _when_free(lambda: _sync(path, os.O_RDWR), path)
    else:
        with suppress(OSError):  # フォルダの fsync ができないディスクもある
            _sync(path.parent, os.O_RDONLY)


def _as_text(cell: str) -> str:
    """エラー文には操作名やサイトの言葉が入る。Excel が数式として動かさないように ' を付ける。"""
    return "'" + cell if unicodedata.normalize("NFKC", cell[:1]) in ("=", "+", "-", "@", "\t", "\r", "\n") else cell


def _sync(path: Path, flags: int) -> None:
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _when_free(step: Callable[[], None], path: Path) -> None:
    """Windows では、Excel などが開いているファイルを置き換えられない。閉じるまで待つ。"""
    start, told = time.monotonic(), False
    while True:
        try:
            return step()
        except PermissionError:
            waited = time.monotonic() - start
            if waited > SAVE_WAIT:
                raise
            if waited > 2 and not told:
                print(f"{path} をほかのソフトが開いているので待っています。閉じると続けます", file=sys.stderr, flush=True)
                told = True
            time.sleep(0.05)


@contextmanager
def _hold(folder: Path) -> Iterator[BinaryIO]:
    """この結果を、ほかの bykilt batch に同時に使わせない。強制終了や電源断のときは OS が外す。"""
    try:
        fh = (folder / NEXT).open("a+b")
    except OSError as e:
        raise ActionError(f"{folder / NEXT} を開けないため、始めませんでした（{e.strerror}）") from e
    with fh:
        try:
            _lock(fh.fileno(), True)
        except OSError as e:
            if isinstance(e, (BlockingIOError, PermissionError)):
                raise ActionError(f"この結果のまとめ実行は、まだ動いています: {folder}") from e
            raise ActionError(f"{folder / NEXT} をロックできないため、始めませんでした（{e}）") from e
        try:
            yield fh
        finally:
            _lock(fh.fileno(), False)


def _next_of(folder: Path) -> str:
    """この結果の続きを始めていれば、続きの results.csv の場所。"""
    try:
        return (folder / NEXT).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def _batch_dir(source: Path, table: Table) -> Path | None:
    """渡された結果を作ったまとめ実行のフォルダ。別の場所に保存し直したものは、中の結果フォルダからたどる。"""
    if (source.parent / NEXT).is_file():
        return source.parent
    paths = [p for row in table.rows if row.run_dir for p in (Path(row.run_dir), *Path(row.run_dir).parents)]
    folders = {p.parent for p in paths if re.fullmatch(r"row-\d+", p.name)}
    # 名前は日時で始まるので、いちばん後ろが最後の実行
    return max((f for f in folders if f.is_dir()), key=lambda f: f.name, default=None)


def _cut_off_before(artifacts: Path, action: Action, table: Table) -> Path | None:
    """同じ一覧表を実行していて途中で止まり、まだ続きを始めていない results.csv。"""
    for path in sorted((artifacts / "batch").glob(f"*-{_safe_name(action)}*/{RESULTS}"), reverse=True):
        try:
            old = read_table(path, retry=True)
            if any(row.status == UNKNOWN for row in old.rows) and not _next_of(path.parent):
                if old.header == table.header and [r.cells for r in old.rows] == [r.cells for r in table.rows]:
                    return path
        except (ActionError, OSError):
            continue  # ほかの用途のファイルや壊れたファイル
    return None


def confirm(action: Action, count: int, remaining: int) -> bool:
    """書き込むかもしれない操作は、件数を見せて人に確かめる。人がいなければ ActionError。"""
    needs_yes = "確認に答える人がいないため、実行しませんでした。無人で動かすときは --yes を付けてください"
    rest = f"（残りの{remaining}行は実行しません）" if remaining else ""
    # 標準出力をファイルに向けていても見えるように、標準エラーに出す
    print(f"{action.name}（{effect_label(action)}）を {count}行に実行します{rest}", file=sys.stderr)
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
    read_only = is_read_only(action)
    # 読むだけの操作は二重に動いても困らないので、「不明」の行もやり直す
    held = [] if read_only else [row for row in table.rows if row.status == UNKNOWN]
    targets = [row for row in table.rows if row.status != OK and (read_only or row.status != UNKNOWN)]
    if not targets and held:
        _ask_to_check(held)
        return 1
    if not targets:
        print("やり直す行はありません（すべて成功しています）")
        return 0
    if held:
        print(f"「{UNKNOWN}」の{len(held)}行は実行しません: {', '.join(str(row.number) for row in held)}行目", flush=True)
    waiting = len(targets)
    targets = targets[:limit]
    if dry_run:
        return 1 if check(action, table, targets) or held else 0
    missing = missing_columns(action, table)
    if missing:
        raise ActionError(f"{source}: 足りない列があります: {', '.join(missing)}（--dry-run で確認できます）")
    unset = missing_secrets(action)
    if unset:
        raise ActionError(f"秘密の値が入っていません。環境変数 {', '.join(unset)} に入れてください")
    extra = extra_columns(action, table)
    if extra:
        print(f"使わない列: {', '.join(extra)}", flush=True)

    options = {"root": root, "headless": headless, "record_video": record_video}
    if read_only:
        return _execute(action, table, targets, artifacts, stop_after, options)
    if not retry and (cut_off := _cut_off_before(artifacts, action, table)):
        note = (
            f"同じ一覧表のまとめ実行が、途中で止まったか、まだ動いています: {cut_off}\n"
            "最初から実行すると、終わった行も二重に動きます。"
            f'続きから進めるなら: bykilt batch {action.name} --retry-failed "{cut_off}"'
        )
        if yes:
            raise ActionError(f"{note}\nそれでも最初から実行するなら、--yes を外して確認に答えてください")
        print(f"注意: {note}", file=sys.stderr)
    before = _batch_dir(source, table) if retry else None
    with _hold(before) if before else nullcontext() as marker:
        if before and (newer := _next_of(before)):
            raise ActionError(f"この結果の続きは、もう始めています。二重に動かさないよう、新しい結果を渡してください: {newer}")
        if not yes:
            try:
                if not confirm(action, len(targets), waiting - len(targets)):
                    print("実行しませんでした")
                    return 2
            except KeyboardInterrupt:
                print("実行しませんでした")
                return 130
        return _execute(action, table, targets, artifacts, stop_after, options, marker) or (1 if held else 0)


def _ask_to_check(rows: list[Row]) -> None:
    held = [row for row in rows if row.status == UNKNOWN]
    print(f"「{UNKNOWN}」の{len(held)}行は、書き込めたか分かりません。二重に動かさないよう、確かめるまで実行しません:")
    for row in held:
        print(f"  {row.number}行目  {row.run_dir}")
    print(f"  相手の画面を確かめ、書き込めていれば {STATUS} を {OK} に、いなければ {PENDING} に直して、もう一度渡してください", flush=True)


def _execute(
    action: Action,
    table: Table,
    targets: list[Row],
    artifacts: Path,
    stop_after: int,
    options: dict[str, Any],
    marker: BinaryIO | None = None,
) -> int:
    """行を順に動かす。marker は続きの元になった結果の next.txt。"""
    from bykilt.runner import run

    batch_dir = _new_dir(artifacts, action)
    results = batch_dir / RESULTS
    secrets = secret_values(action)
    for row in targets:
        row.status, row.error, row.run_dir = PENDING, "", ""
    code, streak = 1, 0
    with _hold(batch_dir):
        try:
            _save(results, table)
            if marker:  # 1行目を動かす前に、元の結果から二度と続けられないようにする
                marker.write(str(results).encode("utf-8"))
                marker.flush()
                os.fsync(marker.fileno())
        except OSError as e:
            raise ActionError(f"結果を保存できないため、始めませんでした: {e}") from e
        print(f"途中の結果: {results}", flush=True)
        try:
            for done, row in enumerate(targets, start=1):
                folder = batch_dir / f"row-{row.number:04d}"
                row.status, row.error, row.run_dir = UNKNOWN, CUT_OFF, str(folder)
                try:
                    _save(results, table)  # 前の行の結果も、ここで一緒に残る
                except OSError as e:
                    row.status, row.error, row.run_dir = PENDING, "", ""
                    print(f"結果を保存できないので止めました: {e}")
                    break
                _run_row(run, action, {**table.values(row), **secrets}, row, folder, options)
                note = f": {row.error.splitlines()[0]}" if row.error else ""
                print(f"[{done}/{len(targets)}] {row.status}  {row.number}行目{note}", flush=True)
                streak = 0 if row.status == OK else streak + 1
                if stop_after and streak >= stop_after and done < len(targets):
                    print(f"{streak}行続けて失敗したので止めました。残りの{len(targets) - done}行は実行していません")
                    break
            code = 0 if all(row.status == OK for row in targets) else 1
        except KeyboardInterrupt:
            print("中断しました")
            code = 130
        finally:
            try:
                _save(results, table)
            except OSError as e:
                print(f"最後の結果を保存できませんでした。最後に動いた行は「{UNKNOWN}」のままです: {e}", file=sys.stderr)
                code = code or 1

    count = {status: sum(row.status == status for row in targets) for status in STATUSES}
    left = [row for row in table.rows if row.status != OK]
    unknown = sum(row.status == UNKNOWN for row in left)
    pending = len(left) - count[NG] - unknown
    print(f"成功 {count[OK]}行 / 失敗 {count[NG]}行 / 未実行 {pending}行" + (f" / 不明 {unknown}行" if unknown else ""))
    print(f"結果: {results}")
    if unknown and not is_read_only(action):
        _ask_to_check(table.rows)
    if left:
        print(f'やり直しと続き: bykilt batch {action.name} --retry-failed "{results}"')
    return code


def _run_row(run, action: Action, values: dict[str, str], row: Row, folder: Path, options: dict[str, Any]) -> None:
    try:
        params = row_params(action, values)
        result = run(action, params, artifacts=folder, **options)
    except Exception as e:  # 結果を書けないなど。操作は終わっているかもしれない。残りの行は続ける
        row.error = f"{type(e).__name__}: {e}"
        return
    row.run_dir = result["run_dir"]
    if result["ok"]:
        row.status, row.error = OK, ""
    else:
        row.status, row.error = NG, result["error"].strip() or "原因不明の失敗"
