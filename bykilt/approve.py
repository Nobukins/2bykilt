"""操作を承認台帳に記録し、承認したときと同じ手順だけを動かす（bykilt approve）。

台帳は1行1承認の JSON Lines。同じ操作の承認が複数あれば、最後の行だけが有効。
"""

from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import importlib.metadata
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from bykilt.actions import _PLACEHOLDER, BROWSER, GIT_SCRIPT, Action, ActionError, fill, find, load
from bykilt.scripts import _split

LEDGER = "approved.jsonl"  # 場所の指定がないとき、llms.txt と同じフォルダに置く台帳
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_PYTEST = re.compile(r"(pytest|py\.test)(\.exe)?", re.I)
_INTERPRETER = re.compile(
    r"(python[\d.]*|pythonw|py|pytest|py\.test|bash|sh|zsh|dash|node|ruby|perl|pwsh|powershell)(\.exe)?", re.I
)
_INLINE = re.compile(r"-[A-Za-z]*c|-e|-Command")  # 次の引数がコードそのもの
_TAKES_VALUE = {"-X", "-W", "-o", "-r", "-ExecutionPolicy"}
_CODE = (".py", ".pyw", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl", ".ps1", ".bat", ".cmd")
_BATCH = (".bat", ".cmd")
# ほかのコマンドを動かすためのコマンド。どの引数でも、動くものが変わる
_LAUNCHER = re.compile(
    r"(env|sudo|doas|nohup|nice|timeout|time|xargs|exec|start|wsl|uv|uvx|pipx|npx|npm|pnpm|yarn|bun|bunx|deno|tsx|ts-node"
    r"|java|php|lua|rscript|osascript|cscript|wscript|mshta|rundll32|regsvr32|msiexec|make|docker|ssh|git)(\.exe)?",
    re.I,
)
_GLUED = re.compile(r"-[A-Za-z]*?[mc].+")  # python -mpkg のように、続けて書いたもの
_PYTEST_LOADS = {"--rootdir", "--confcutdir", "--override-ini", "--config-file", "--import-mode", "--pyargs", "--pdbcls"}
_IMPORTABLE = {".py", ".pyw", ".pyc", ".pyd", ".so"}


def fingerprint(action: Action) -> str:
    """手順の指紋。llms.txt の定義の全部と、script が呼び出すコードの中身から作る。"""
    return _digest(action, called_files(action))


def _digest(action: Action, files: list[Path]) -> str:
    code = sorted([_label(action, f), _hash_file(f)] for f in files)
    text = json.dumps(["bykilt-approve-1", _canonical(action.raw), code])
    return hashlib.sha256(text.encode()).hexdigest()


def _canonical(value: Any) -> Any:
    """書く順番に左右されず、型の違い（1 と "1" など）は区別する形にする。"""
    if isinstance(value, dict):
        return ["dict", sorted(([_canonical(k), _canonical(v)] for k, v in value.items()), key=json.dumps)]
    if isinstance(value, (list, tuple)):
        return ["list", [_canonical(v) for v in value]]
    return [type(value).__name__, str(value)]


def _label(action: Action, path: Path) -> str:
    if action.root and path.is_relative_to(action.root):
        return path.relative_to(action.root).as_posix()
    return path.as_posix()


def _hash_file(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError as e:
        raise ActionError(f"呼び出すファイルを読めません: {path}（{e.strerror}）") from e
    # Git が Windows で改行を変えても、同じ中身なら同じ指紋にする
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def called_files(action: Action) -> list[Path]:
    """script が呼び出すコードのファイル。何が動くかを承認時に決められない書き方は断る。"""
    if action.type == BROWSER:
        return []
    raw = action.raw
    pinned = action.type == GIT_SCRIPT
    if pinned and not _COMMIT.fullmatch(str(raw.get("version", ""))):
        raise ActionError(
            f"{action.name}: git-script は version にコミット（40桁の英数字）を書いたものだけ承認できます。"
            "ブランチやタグは後から中身が変わります"
        )
    if not pinned and action.root is None:
        raise ActionError(f"{action.name}: llms.txt の場所がわからないため、呼び出すスクリプトを確かめられません")
    try:
        tokens = _split(str(raw.get("command") or ""))
    except ValueError as e:
        raise ActionError(f"{action.name}: command を読めません: {e}") from e
    if not tokens:
        raise ActionError(f"{action.name}: command がありません")

    extra = {key: str(raw.get(key, "")) for key in ("template", "script", "script_path")}
    argv = [fill(tok, {}, extra) for tok in tokens]
    code_at = {i for i, tok in enumerate(argv) if tok.lower().endswith(_CODE)}
    try:
        fixed, target, module, inline = _entry(argv)
    except ValueError as e:
        raise ActionError(f"{action.name}: {e}") from e
    if any(_has_param(tokens[i]) for i in code_at | set(range(fixed)) | _loads_code(argv, tokens)):
        raise ActionError(
            f"{action.name}: 動かすプログラムやコードを ${{params...}} で変えられるため、承認できません。"
            "パラメータはスクリプト名より後ろの引数だけに使ってください"
        )
    if target is not None:
        code_at.add(target)
    if pinned:  # 中身はコミットで決まる。取ってきたフォルダの外だけは決まらない
        for i in code_at:
            if _outside(argv[i]):
                raise ActionError(f"{action.name}: 取ってきたリポジトリの外のファイルは承認できません: {argv[i]}")
        return []

    root = action.root.resolve()
    files: set[Path] = set()
    search: list[Path] = []
    if module or inline:  # python -m と -c は、llms.txt のあるフォルダからも import する
        search.append(root)
        files |= _modules({module.split(".")[0]} if module else _imports(inline), search)
    for i in code_at:
        path = (root / argv[i].split("::")[0]).resolve()  # :: は pytest のテスト名
        if path.is_dir():
            files |= _importable(path)
        elif path.is_file():
            files.add(path)
        else:
            raise ActionError(f"{action.name}: 呼び出すファイルがありません: {argv[i]}")
        search.append(path if path.is_dir() else path.parent)
        if any(_PYTEST.fullmatch(_basename(tok)) for tok in argv[:i]):
            files |= {d / "conftest.py" for d in [path, *path.parents] if (d / "conftest.py").is_file()}
    program = root / argv[0]
    if program.is_file() and not _INTERPRETER.fullmatch(_basename(argv[0])):
        files.add(program.resolve())
    if module or inline or any(f.suffix in _IMPORTABLE for f in files):
        files = _with_imports(files, search)
    return sorted(files)


def _basename(token: str) -> str:
    return token.replace("\\", "/").rsplit("/", 1)[-1]


def _has_param(token: str) -> bool:
    return any(m.group(1).startswith("params.") for m in _PLACEHOLDER.finditer(token))


def _outside(token: str) -> bool:
    if PurePosixPath(token).is_absolute() or PureWindowsPath(token).anchor or PureWindowsPath(token).drive:
        return True
    return ".." in PureWindowsPath(token).parts


def _loads_code(argv: list[str], tokens: list[str]) -> set[int]:
    """スクリプト名より後ろでも、動くコードを変えられてしまう引数の位置。"""
    everything = set(range(len(argv)))
    names = [_basename(tok) for tok in argv]
    # Windows のコマンドプロンプトは、値の中の & などを命令として読む
    if re.fullmatch(r"cmd(\.exe)?", names[0], re.I) or any(tok.lower().endswith(_BATCH) for tok in argv):
        return everything
    start = next((i for i, name in enumerate(names) if _INTERPRETER.fullmatch(name)), None)
    if start is None:
        if not _LAUNCHER.fullmatch(names[0]):
            return set()
        script = next((i for i, tok in enumerate(argv) if tok.lower().endswith(_CODE)), len(argv))
        return set(range(script))
    if re.fullmatch(r"(node|ruby|perl|pwsh|powershell)(\.exe)?", names[start], re.I):
        inline = next((i for i in range(start + 1, len(argv)) if _INLINE.fullmatch(argv[i])), None)
        script = next((i for i in range(start + 1, len(argv)) if argv[i].lower().endswith(_CODE)), len(argv))
        # コードの後ろの引数も、続きのコードや指定として読まれる
        return everything if inline is not None and inline < script else set()
    pytest = _pytest_at(argv)
    if pytest is None:
        return set()
    # pytest は、名前のない引数をテストのファイルとして読み込む。--名前 の値だけを認める
    loads = set()
    for i in range(pytest + 1, len(argv)):
        if not _has_param(tokens[i]):
            continue
        before = argv[i - 1]
        name = tokens[i].split("=", 1)[0]
        glued = "=" in tokens[i] and name.startswith("--") and not _has_param(name)
        option = name if glued else before
        if not (glued or (before.startswith("--") and "=" not in before) or before in ("-k", "-m")) or option in _PYTEST_LOADS:
            loads.add(i)
    return loads


def _pytest_at(argv: list[str]) -> int | None:
    """pytest そのものの位置（python -m pytest なら pytest の位置）。"""
    for i, tok in enumerate(argv):
        if _PYTEST.fullmatch(_basename(tok)) and (i == 0 or argv[i - 1] == "-m" or not _INTERPRETER.fullmatch(_basename(argv[0]))):
            return i
        if i and tok.lower().endswith(_CODE):
            return None
    return None


def _entry(argv: list[str]) -> tuple[int, int | None, str | None, str | None]:
    """(先頭から何個の引数で動くコードが決まるか, 呼び出すファイルの位置, python -m のモジュール名, python -c のコード)"""
    start = next((i for i, tok in enumerate(argv) if _INTERPRETER.fullmatch(_basename(tok))), None)
    if start is None:
        return 1, None, None, None
    pytest = bool(_PYTEST.fullmatch(_basename(argv[start])))
    python = not pytest and _basename(argv[start]).lower().startswith("py")
    module = None
    i = start + 1
    while i < len(argv):
        tok = argv[i]
        if python and not pytest and tok != "-m" and not _INLINE.fullmatch(tok) and _GLUED.fullmatch(tok) and tok[1] not in "WX":
            raise ValueError(f"python の -m と -c は、ほかの文字と続けずに、空白で区切って書いてください: {tok}")
        if not pytest and _INLINE.fullmatch(tok):
            return i + 2, None, module, argv[i + 1] if python and i + 1 < len(argv) else None
        if not pytest and tok == "-m" and i + 1 < len(argv):
            module = argv[i + 1]
            if module != "pytest":
                return i + 2, None, module, None
            pytest = True
            i += 2
        elif tok in _TAKES_VALUE:
            i += 2
        elif tok.startswith("-"):
            i += 1
        else:
            return i + 1, i, module, None
    return len(argv), None, module, None


def _importable(folder: Path) -> set[Path]:
    return {
        p for p in folder.rglob("*") if p.suffix in _IMPORTABLE and "__pycache__" not in p.parts and p.is_file()
    }


def _modules(names: set[str] | frozenset[str], folders: list[Path]) -> set[Path]:
    """folders の中で、names を import したときに読まれるファイル。"""
    found: set[Path] = set()
    for folder in folders:
        for entry in folder.iterdir():
            name = entry.name.split(".")[0]
            if name not in names:
                continue
            if entry.is_dir():
                if name not in _known_names() or (entry / "__init__.py").exists():
                    found |= _importable(entry)
            elif entry.suffix in _IMPORTABLE:
                found.add(entry)
    return found


@functools.lru_cache(maxsize=None)
def _known_names() -> frozenset[str]:
    """標準ライブラリと、インストール済みの部品の、import するときの名前。"""
    return frozenset(sys.stdlib_module_names) | frozenset(importlib.metadata.packages_distributions())


def _with_imports(files: set[Path], folders: list[Path]) -> set[Path]:
    """Python のコードが import する、同じフォルダのファイルもたどって足す。"""
    # 標準ライブラリやインストール済みの部品と同じ名前のファイルを隣に置くと、そちらが読まれることがある
    done: set[Path] = set()
    todo = files | _modules(_known_names(), folders)
    while todo:
        done |= todo
        names = set().union(*(_imports(f.read_bytes()) for f in todo if f.suffix in (".py", ".pyw")))
        todo = _modules(names, folders) - done
    return done


def _imports(source: str | bytes) -> set[str]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return set()  # 中身は指紋に入る。壊れたコードは実行しても動かない
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    return names


def read_ledger(path: Path) -> dict[str, dict[str, str]]:
    """操作名ごとの最後の承認。読めない行があれば、台帳ごと信用しない。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise ActionError(f"承認台帳を読めません: {path}（{e}）") from e
    latest = {}
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            valid = all(isinstance(entry[key], str) and entry[key] for key in ("action", "fingerprint", "by", "at"))
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            raise ActionError(f"承認台帳の {number}行目を読めません: {path}")
        latest[entry["action"]] = entry
    return latest


def check(action: Action, ledger: str) -> None:
    """承認されていないか、承認後に変わっていれば ActionError にする。"""
    if not ledger.strip():
        raise ActionError("環境変数 BYKILT_APPROVED が空です。承認台帳の場所を入れるか、変数ごと消してください")
    entry = read_ledger(Path(ledger)).get(action.name)
    if entry is None:
        raise ActionError(f"{action.name}: 承認されていないため、実行しません")
    if fingerprint(action) != entry["fingerprint"]:
        raise ActionError(
            f"{action.name}: 承認された後に手順が変わったため、実行しません"
            f"（最後の承認: {entry['by']}、{entry['at']}）"
        )


def is_read_only(action: Action) -> bool:
    """人に聞かずに動かしてよいか。effect: read と書いた操作だけを読むだけとみなす。

    取り込んだ操作（source がある）の印は取得元の申告なので、使う人が今の中身を承認しているときだけ信じる。
    """
    if action.raw.get("effect") != "read":
        return False
    if "source" not in action.raw:
        return True
    ledger = os.environ.get("BYKILT_APPROVED")
    if ledger is None:
        if action.root is None:
            return False
        ledger = str(action.root / LEDGER)
    try:
        check(action, ledger)
    except ActionError:
        return False
    return True


def effect_label(action: Action) -> str:
    """確認を出すときに、その理由として見せる言葉。"""
    effect = action.raw.get("effect")
    if effect == "write":
        return "書き込む操作"
    if effect == "read":
        return "取得元は読むだけとしていて、手元ではまだ承認していない操作"
    return "effect の印がなく、書き込むかもしれない操作"


def approve(action: Action, by: str, ledger: Path) -> tuple[dict[str, str], list[Path]]:
    """承認を台帳の末尾に足す。書いた内容と、指紋に含めたファイルを返す。"""
    by = by.strip()
    if not by:
        raise ActionError("--by に承認者の名前を入れてください")
    files = called_files(action)
    if ledger.exists():
        read_ledger(ledger)  # 壊れた台帳には足さない
    entry = {
        "action": action.name,
        "fingerprint": _digest(action, files),
        "by": by,
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    try:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with ledger.open("a+b") as fh:
            if fh.tell():
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    line = "\n" + line
            fh.write(line.encode())
    except OSError as e:
        raise ActionError(f"承認台帳に書けません: {ledger}（{e.strerror}）") from e
    return entry, files


def add_arguments(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("name", help="操作名")
    ap.add_argument("--by", required=True, metavar="承認者", help="手順を確かめて承認した人")
    ap.add_argument(
        "--ledger",
        default=os.environ.get("BYKILT_APPROVED"),
        help="承認台帳（既定: BYKILT_APPROVED、なければ llms.txt と同じ場所の approved.jsonl）",
    )


def execute(args: argparse.Namespace) -> int:
    llms = Path(args.llms)
    ledger = Path(args.ledger) if args.ledger else llms.resolve().parent / LEDGER
    try:
        action = find(load(llms), args.name)
        entry, files = approve(action, args.by, ledger)
    except (ActionError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"承認しました: {entry['action']}（{entry['by']}、{entry['at']}）")
    print(f"  手順の指紋: {entry['fingerprint']}")
    for f in files:
        print(f"  中身も確かめるファイル: {_label(action, f)}")
    print(f"  承認台帳: {ledger}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bykilt.approve", description="操作を承認し、承認台帳に記録する")
    ap.add_argument("--llms", default=os.environ.get("BYKILT_LLMS", "llms.txt"), help="アクション定義のファイル（既定: ./llms.txt）")
    add_arguments(ap)
    return execute(ap.parse_args(argv))


if __name__ == "__main__":
    from bykilt.cli import _prepare_output

    _prepare_output()
    sys.exit(main())
