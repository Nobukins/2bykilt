"""誰が、いつ、どの手順を、どんな結果で実行したかを残し、後から確かめる（bykilt evidence verify）。

実行のたびに、llms.txt と同じフォルダの audit.jsonl へ1行を足す。各行は前の行の指紋を含むので、
途中の行を書き換えたり消したりすると、つながりが合わなくなる。
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import socket
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote

from bykilt import __version__
from bykilt.actions import _PLACEHOLDER, BROWSER, Action, ActionError
from bykilt.approve import fingerprint

LOG = "audit.jsonl"
RESULT = "result.json"
MASK = "***"
START = "0" * 64  # 最初の行が指す「前の行の指紋」
LOCK_SECONDS = 30.0
_LOCK_AT = 2**31 - 2  # Windows のロックは読み書きも止めるので、中身が届かない位置に掛ける
_BY_OS = {"Thumbs.db", "desktop.ini", ".DS_Store"}  # フォルダを開いただけで OS が作るもの
_RECOGNIZABLE = 4  # これより短い秘密は、ほかの文字とたまたま一致しただけかもしれない


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def user() -> str:
    """OS のユーザー名。環境変数は本人が変えられるので使わない。"""
    if os.name == "nt":
        return os.getlogin()
    import pwd

    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:  # コンテナなど、名前のないユーザー
        return f"uid {os.getuid()}"


def begin(action: Action, root: Path) -> dict[str, Any]:
    """実行の直前に、result.json へ載せる項目を集める。"""
    try:
        name = user()
    except OSError as e:
        name = f"不明（{e}）"
    found = {"user": name, "host": socket.gethostname(), "version": __version__, "started_at": now()}
    try:
        found["fingerprint"] = fingerprint(action if action.root else replace(action, root=root.resolve()))
    except (ActionError, OSError) as e:
        # 呼び出すコードが1つに決まらない操作は、llms.txt の定義だけの指紋にして、理由も残す
        found["fingerprint"] = fingerprint(replace(action, type=BROWSER))
        found["fingerprint_note"] = f"llms.txt の定義だけの指紋です。{e}"
    return found


class Secrets:
    """secret: true のパラメータの値を、記録に残す文から消す。"""

    def __init__(self, action: Action, given: dict[str, str]) -> None:
        self.names = {str(p["name"]) for p in action.raw.get("params") or [] if p.get("secret")}
        defaults = {p.name: p.default for p in action.params}
        found = {str(v) for name in self.names for v in (given.get(name), defaults.get(name)) if v}
        self.values = sorted(found, key=len, reverse=True)

    def check_file_names(self, action: Action) -> None:
        for step in action.flow:
            used = {m.group(1) for m in _PLACEHOLDER.finditer(str(step.get("prefix") or ""))}
            if used & {f"params.{name}" for name in self.names}:
                raise ActionError(f"{action.name}: secret のパラメータは、ファイル名になる prefix には使えません")

    def params(self, values: dict[str, str]) -> dict[str, str]:
        return {k: MASK if k in self.names else self.scrub(v, _RECOGNIZABLE) for k, v in values.items()}

    def scrub(self, text: str, shortest: int = 1) -> str:
        for value in self.values:
            if len(value) >= shortest:
                text = re.sub("".join(map(_any_form, value)), MASK, text)
        return text

    def error(self, text: str) -> str:
        """エラー文は途中で切られていることがあるので、行の端に残った切れ端も消す。"""
        return "\n".join(map(self._ends, self.scrub(text).split("\n")))

    def _ends(self, line: str) -> str:
        for value in self.values:
            for n in range(len(value) - 1, _RECOGNIZABLE - 1, -1):
                if line.startswith(value[-n:]):
                    line = MASK + line[n:]
                if line.endswith(value[:n]):
                    line = line[:-n] + MASK
        return line


def _any_form(char: str) -> str:
    """1文字の、そのままの形と、URL・JSON・Python・HTML の中での形のどれにも合う正規表現。"""
    percent = "".join(f"%{b:02X}" for b in char.encode("utf-8", "surrogatepass"))
    forms = {char, percent, percent.lower(), quote(char, errors="replace"), html.escape(char), repr(char)[1:-1]}
    forms |= {json.dumps(char)[1:-1], json.dumps(char, ensure_ascii=False)[1:-1]}
    if char in "'\"`":
        forms.add("\\" + char)
    if char == " ":
        forms.add("+")
    return "(?:" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) + ")"


def finish(result: dict[str, Any], run_dir: Path, root: Path, secrets: Secrets) -> None:
    """result.json を書き、その指紋を audit.jsonl に足す。"""
    result["finished_at"] = now()
    result["files"] = {
        secrets.scrub(p.relative_to(run_dir).as_posix(), _RECOGNIZABLE): _hash_or_none(p)
        for p in sorted(run_dir.rglob("*"))
        if p.is_file() and p != run_dir / RESULT
    }
    path = run_dir / RESULT
    path.write_bytes(_encode(result, indent=2))
    folder, base = run_dir.resolve(), root.resolve()
    entry = {
        "action": result["action"],
        "ok": result["ok"],
        **{key: result[key] for key in ("user", "host", "version", "started_at", "finished_at", "fingerprint")},
        "run_dir": folder.relative_to(base).as_posix() if folder.is_relative_to(base) else folder.as_posix(),
        "result_sha256": _hash_file(path),
    }
    try:
        append(root / LOG, entry)
    except OSError as e:
        # 操作はもう終わっているので成否は変えず、証跡が欠けたことを結果と画面の両方に残す
        result["audit_error"] = f"{root / LOG} に記録できませんでした: {e}"
        path.write_bytes(_encode(result, indent=2))
        print(f"警告: {result['audit_error']}", file=sys.stderr)


def _encode(value: dict[str, Any], indent: int | None = None) -> bytes:
    # UTF-8 にできない文字（壊れたファイル名など）は JSON の \\udcXX の形になり、読み戻せる
    return json.dumps(value, ensure_ascii=False, indent=indent).encode("utf-8", "backslashreplace")


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def _hash_or_none(path: Path) -> str | None:
    try:
        return _hash_file(path)
    except OSError:
        return None


def append(log: Path, entry: dict[str, Any]) -> None:
    """前の行の指紋を含めて1行足す。ほかの実行が足している間は待つ。"""
    with log.open("a+b") as fh, _locked(fh):
        last, complete = _last_line(fh)
        entry = {**entry, "prev": _hash_of(last) if last else START}
        line = _encode({**entry, "hash": hashlib.sha256(_encode(entry)).hexdigest()}) + b"\n"
        fh.write(line if complete else b"\n" + line)
        fh.flush()
        os.fsync(fh.fileno())


@contextmanager
def _locked(fh: BinaryIO) -> Iterator[None]:
    deadline = time.monotonic() + LOCK_SECONDS
    while True:
        try:
            _lock(fh.fileno(), True)
            break
        except OSError as e:
            if not isinstance(e, (BlockingIOError, PermissionError)) or time.monotonic() > deadline:
                raise
            time.sleep(0.02)
    try:
        yield
    finally:
        _lock(fh.fileno(), False)


def _lock(fd: int, on: bool) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, _LOCK_AT, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if on else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB if on else fcntl.LOCK_UN)


def _last_line(fh: BinaryIO) -> tuple[bytes, bool]:
    """最後の行と、その行が改行まで書き終わっているか。"""
    size = fh.seek(0, os.SEEK_END)
    if not size:
        return b"", True
    span = 4096
    while True:
        fh.seek(max(size - span, 0))
        data = fh.read()
        complete = data.endswith(b"\n")
        body = data[:-1] if complete else data
        if b"\n" in body or span >= size:
            return body.rsplit(b"\n", 1)[-1], complete
        span *= 2


def _read_entry(line: bytes) -> dict[str, Any] | None:
    """この道具が書いたとおりの行なら中身を返す。1文字でも変わっていれば None。"""
    try:
        entry = json.loads(line)
        claimed = entry.pop("hash")
        if hashlib.sha256(_encode(entry)).hexdigest() != claimed or _encode({**entry, "hash": claimed}) != line:
            return None
        return {**entry, "hash": claimed}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def _hash_of(line: bytes) -> str:
    entry = _read_entry(line)
    return entry["hash"] if entry else hashlib.sha256(line).hexdigest()


@dataclass
class Report:
    count: int = 0
    head: str = START  # 最新の指紋
    hashes: set[str] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)
    missing: int = 0  # 結果のファイルが残っていない実行


def verify(log: Path) -> Report:
    """つながりと、残っている結果のファイルが、記録したときのままかを調べる。"""
    report = Report()
    with log.open("rb") as fh:
        for number, raw in enumerate(fh, start=1):
            line = raw[:-1] if raw.endswith(b"\n") else raw
            entry = _read_entry(line)
            if entry is None:
                report.problems.append(f"{number}行目: 書き換えられたか、壊れています")
            else:
                if entry.get("prev") != report.head:
                    report.problems.append(f"{number}行目: 前の行とつながりません（行の削除、入れ替え、書き換え）")
                gone, changed, added = _changed_files(log.parent / str(entry.get("run_dir")), entry.get("result_sha256"))
                report.missing += gone
                report.problems += [f"{number}行目の結果: {path} が書き換えられています" for path in changed]
                report.problems += [f"{number}行目の結果: {path} は記録の後に足されています" for path in added]
            report.count += 1
            report.head = _hash_of(line)
            report.hashes.add(report.head)
    return report


def _changed_files(run_dir: Path, expected: Any) -> tuple[bool, list[Path], list[Path]]:
    """(残っていないファイルがあるか, 中身の変わったファイル, 記録にないファイル)"""
    result = run_dir / RESULT
    if not result.is_file():
        return True, [], []
    if _hash_or_none(result) != expected:
        return False, [result], []
    files = json.loads(result.read_bytes())["files"]
    present = {name: digest for name, digest in files.items() if (run_dir / name).is_file()}
    changed = [run_dir / name for name, digest in present.items() if digest and _hash_or_none(run_dir / name) != digest]
    # 秘密の値を伏せた名前（***）は、元の名前と比べられないので、伏せた所は何でもよいことにする
    known = [re.compile(".*".join(map(re.escape, name.split(MASK))), re.S) for name in files]
    names = {p.relative_to(run_dir).as_posix(): p for p in sorted(run_dir.rglob("*")) if p.is_file() and p != result}
    added = [
        path
        for name, path in names.items()
        if name not in files and path.name not in _BY_OS and not any(pattern.fullmatch(name) for pattern in known)
    ]
    return len(present) < len(files), changed, added


def add_arguments(ap: argparse.ArgumentParser) -> None:
    sub = ap.add_subparsers(dest="evidence_cmd", required=True)
    check = sub.add_parser("verify", help=f"{LOG} と結果のファイルが、書き換えられていないか調べる")
    check.add_argument("--llms", default=argparse.SUPPRESS, help="アクション定義のファイル（既定: ./llms.txt）")
    check.add_argument("--head", metavar="指紋", help="前に控えた最新の指紋。記録の中に残っているかも調べる")


def execute(args: argparse.Namespace) -> int:
    log = Path(args.llms).resolve().parent / LOG
    try:
        report = verify(log)
    except OSError as e:
        print(f"error: 証跡を読めません: {log}（{e.strerror}）", file=sys.stderr)
        return 2
    if args.head and args.head.strip().lower() not in report.hashes:
        report.problems.append("控えた指紋が記録の中にありません（末尾の削除か、全体の作り直し）")
    for problem in report.problems:
        print(f"NG  {problem}")
    if not report.problems:
        print(f"ok  {report.count}件の記録に、書き換えと途中の削除は見つかりませんでした")
    if report.missing:
        print(f"    結果のファイルが残っていない実行が {report.missing}件あります（中身は確かめていません）")
    print(f"    最新の指紋: {report.head}")
    return 1 if report.problems else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bykilt.evidence", description="実行の証跡を確かめる")
    ap.add_argument("--llms", default=os.environ.get("BYKILT_LLMS", "llms.txt"), help="アクション定義のファイル（既定: ./llms.txt）")
    add_arguments(ap)
    return execute(ap.parse_args(argv))


if __name__ == "__main__":
    from bykilt.cli import _prepare_output

    _prepare_output()
    sys.exit(main())
