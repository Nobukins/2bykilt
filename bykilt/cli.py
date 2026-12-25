"""bykilt コマンドの入口。サブコマンドの一覧は _parser() にある。"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from pathlib import Path
from typing import Callable

from bykilt import __version__
from bykilt.actions import Action, ActionError, find, load

USAGE_EXAMPLES = """例:
  bykilt ui
  bykilt list
  bykilt run get-title
  bykilt run search-nogtips --query "業務効率化"
  bykilt run search-nogtips -p query=業務効率化 --json
  bykilt batch search-nogtips --csv 一覧.csv --dry-run
  bykilt record https://example.com --name my-flow
  bykilt check
  bykilt import https://example.com/llms.txt
"""


def _count(minimum: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        if not text.isdecimal() or int(text) < minimum:
            raise argparse.ArgumentTypeError(f"{minimum} 以上の整数で指定してください: {text}")
        return int(text)

    return parse


def _parser() -> argparse.ArgumentParser:
    # report は cli を import するので、先頭ではなくここで読む
    from bykilt import approve, check, evidence, mcp_server, report

    ap = argparse.ArgumentParser(prog="bykilt", description="llms.txt のアクションを Chromium で動かす", epilog=USAGE_EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"2bykilt {__version__}")
    ap.add_argument("--llms", default=os.environ.get("BYKILT_LLMS", "llms.txt"), help="アクション定義のファイル（既定: ./llms.txt）")
    ap.add_argument("--artifacts", default=os.environ.get("BYKILT_ARTIFACTS"), help="実行結果の保存先（既定: ./artifacts）")
    # サブコマンドの後ろに書いても効くように、同じ指定を各サブコマンドにも持たせる
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--llms", default=argparse.SUPPRESS)
    common.add_argument("--artifacts", default=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)

    ls = sub.add_parser("list", parents=[common], help="アクションの一覧")
    ls.add_argument("--json", action="store_true")

    run = sub.add_parser("run", parents=[common], allow_abbrev=False, help="アクションを実行（--名前 値 でパラメータも渡せる）")
    run.add_argument("name")
    run.add_argument("-p", "--param", action="append", default=[], metavar="KEY=VALUE")
    run.add_argument("--headed", action="store_true", help="ブラウザを画面に出す")
    run.add_argument("--no-video", action="store_true", help="録画しない")
    run.add_argument("--json", action="store_true", help="結果を JSON で出す（エージェント向け）")

    bat = sub.add_parser("batch", parents=[common], help="一覧表（CSV）の1行を1回として、まとめて実行")
    bat.add_argument("name")
    source = bat.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv", metavar="一覧.csv", help="1行目がパラメータ名の CSV（UTF-8 か Shift_JIS）")
    source.add_argument("--retry-failed", metavar="results.csv", help="前回の結果を渡し、成功していない行だけやり直す")
    bat.add_argument("--dry-run", action="store_true", help="実行せずに、列の過不足と空の必須セルを調べる")
    bat.add_argument("--limit", type=_count(1), metavar="行数", help="先頭からこの行数だけ試す")
    bat.add_argument("--stop-after", type=_count(0), default=3, metavar="行数", help="続けてこの行数だけ失敗したら止める（既定: 3、0 なら止めない）")
    bat.add_argument("--yes", action="store_true", help="実行前の確認を省く（無人実行用）")
    bat.add_argument("--headed", action="store_true", help="ブラウザを画面に出す")
    bat.add_argument("--no-video", action="store_true", help="録画しない")

    rec = sub.add_parser("record", parents=[common], help="Playwright codegen で操作を記録してアクションにする")
    rec.add_argument("url")
    rec.add_argument("--name", required=True)
    rec.add_argument("--out", help="記録したスクリプトの保存先（既定: myscript/recorded/<name>.py）")
    rec.add_argument("--from-script", help="記録せず、既存の codegen スクリプトを取り込む")

    signin = sub.add_parser("login", parents=[common], help="画面で一度ログインし、その状態を以後の実行で使う（名前なしなら保存したものの一覧）")
    signin.add_argument("name", nargs="?", help="ログインの名前。llms.txt の操作に login: 名前 と書くと使われる")
    signin.add_argument("--url", help="ログイン画面のURL（2回目からは省ける）")
    signin.add_argument("--site", action="append", default=[], metavar="サイト", help="ログイン画面と別のサイトも使うとき、その名前（何度でも書ける）")
    signin.add_argument("--profile", metavar="ブラウザ", help="普段使っている Chrome か Edge を、ログインしたまま使う（chrome、msedge、\"chrome/Profile 1\"）")
    signin.add_argument("--no-ask", action="store_true", help="--profile で、実行のたびにブラウザで許可を押すのを省く（まとめ実行、無人実行用）")
    signin.add_argument("--hours", type=_count(1), metavar="時間", help="使える時間（既定: 8、最大: 720）")

    out = sub.add_parser("logout", parents=[common], help="保存したログイン状態をこのPCから消す")
    which = out.add_mutually_exclusive_group(required=True)
    which.add_argument("name", nargs="?")
    which.add_argument("--all", action="store_true", help="すべて消す")

    ui = sub.add_parser("ui", parents=[common], help="ブラウザで使う画面を開く")
    ui.add_argument("--host", default="127.0.0.1")
    ui.add_argument("--port", type=int, default=7788)
    ui.add_argument("--headed", action="store_true", help="実行時にブラウザを画面に出す")
    ui.add_argument("--no-open", action="store_true", help="画面を自動で開かない")

    imp = sub.add_parser("import", parents=[common], help="ほかのサイトの llms.txt からアクションを取り込む")
    imp.add_argument("url")
    imp.add_argument("--strategy", choices=["skip", "overwrite", "rename"], default="skip")
    imp.add_argument("--allow-scripts", action="store_true", help="script / git-script も取り込む（手元でコマンドが動きます）")
    imp.add_argument("--dry-run", action="store_true")

    # 引数と動きは、それぞれの機能のファイルが持つ。python -m bykilt.<機能> でも同じものが動く
    tools = [
        ("check", check, "llms.txt の書き間違いを、実行せずに調べる"),
        ("approve", approve, "確かめた操作を承認台帳に記録する"),
        ("evidence", evidence, "実行の記録が書き換えられていないか確かめる"),
        ("report", report, "1か月の結果から、減った時間と金額をまとめる"),
        ("mcp", mcp_server, "AI アプリから操作を呼べるようにする（MCP サーバー）"),
    ]
    for name, module, text in tools:
        tool = sub.add_parser(name, parents=[common], help=text, description=text)
        module.add_arguments(tool)
        tool.set_defaults(execute=module.execute)
    return ap


def _extra_params(rest: list[str]) -> dict[str, str]:
    """run の後ろの --query 値 / --query=値 をパラメータにする。"""
    params: dict[str, str] = {}
    i = 0
    while i < len(rest):
        tok = rest[i]
        if not tok.startswith("--") or tok == "--":
            raise ActionError(f"読めない引数です: {tok}")
        key, eq, val = tok[2:].partition("=")
        if not eq:
            if i + 1 >= len(rest):
                raise ActionError(f"{tok} の値がありません")
            i += 1
            val = rest[i]
        params[key] = val
        i += 1
    return params


def _prepare_output() -> None:
    """日本語を書けない出力先（英語版 Windows のパイプなど）を UTF-8 にし、書けない文字で落ちないようにする。"""
    for stream in (sys.stdout, sys.stderr):
        if not isinstance(stream, io.TextIOWrapper):
            continue
        try:
            "日本語".encode(stream.encoding)
        except UnicodeEncodeError:
            stream.reconfigure(encoding="utf-8")
        else:
            stream.reconfigure(errors="backslashreplace")


def _load(llms: Path) -> list[Action]:
    if not llms.exists():
        raise ActionError(_no_llms(llms))
    return load(llms)


def _no_llms(llms: Path) -> str:
    return (
        f"アクション定義のファイルが見つかりません: {llms}\n"
        "  llms.txt のあるフォルダで実行するか、--llms で場所を指定してください。\n"
        "  新しく作るなら: bykilt record https://example.com --name my-flow"
    )


def main(argv: list[str] | None = None) -> int:
    _prepare_output()
    ap = _parser()
    argv = sys.argv[1:] if argv is None else argv
    if not argv:  # 引数なしで起動したら画面を開く（一般ユーザー向け）
        argv = ["ui"]
    args, rest = ap.parse_known_args(argv)
    if rest and args.cmd != "run":
        ap.error(f"知らない引数です: {' '.join(rest)}")
    if "execute" in args:
        return args.execute(args)
    args.artifacts = args.artifacts or "artifacts"
    llms = Path(args.llms)
    root = llms.resolve().parent
    try:
        if args.cmd == "list":
            return _list(llms, args.json)
        if args.cmd == "run":
            params = dict(p.split("=", 1) for p in args.param if "=" in p)
            params.update(_extra_params(rest))
            return _run(llms, root, args, params)
        if args.cmd == "batch":
            return _batch(llms, root, args)
        if args.cmd == "record":
            return _record(llms, root, args)
        if args.cmd == "ui":
            from bykilt.ui import serve

            if not llms.exists():
                print(_no_llms(llms), file=sys.stderr)
            serve(llms, Path(args.artifacts), args.host, args.port, args.headed, not args.no_open)
            return 0
        if args.cmd == "login":
            return _login(args)
        if args.cmd == "logout":
            return _logout(args)
        if args.cmd == "import":
            from bykilt.importer import import_into

            for note in import_into(llms, args.url, args.strategy, args.allow_scripts, args.dry_run):
                print(note)
            return 0
    except ActionError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 2


def _list(llms: Path, as_json: bool) -> int:
    actions = _load(llms)
    if as_json:
        rows = [
            {"name": a.name, "type": a.type, "description": a.description,
             "params": [{"name": p.name, "required": p.required, "description": p.description} for p in a.params]}
            for a in actions
        ]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for a in actions:
        ps = " ".join(f"--{p.name}" + ("" if p.required else "?") for p in a.params)
        print(f"{a.name:<32} {a.type:<16} {ps}  {a.description}".rstrip())
    return 0


def _run(llms: Path, root: Path, args: argparse.Namespace, params: dict[str, str]) -> int:
    from bykilt.runner import run

    action = find(_load(llms), args.name)
    result = run(action, params, root=root, artifacts=Path(args.artifacts), headless=not args.headed, record_video=not args.no_video)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result["ok"]:
        print(f"ok  {action.name}  ({result['seconds']}s)")
        for out in result["outputs"]:
            print(f"    {out}")
    else:
        print(f"NG  {action.name}: {result['error']}", file=sys.stderr)
    return 0 if result["ok"] else 1


def _batch(llms: Path, root: Path, args: argparse.Namespace) -> int:
    from bykilt.batch import run_batch

    return run_batch(
        find(_load(llms), args.name),
        Path(args.csv or args.retry_failed),
        retry=args.csv is None,
        dry_run=args.dry_run,
        limit=args.limit,
        stop_after=args.stop_after,
        yes=args.yes,
        root=root,
        artifacts=Path(args.artifacts),
        headless=not args.headed,
        record_video=not args.no_video,
    )


def _login(args: argparse.Namespace) -> int:
    from bykilt import session

    if args.name is None:
        if args.url or args.site or args.hours or args.profile or args.no_ask:
            raise ActionError("ログインの名前を付けてください。例: bykilt login portal --url https://app.example.com/login")
        found = list(session.saved())
        for item in found:
            if isinstance(item, ActionError):
                print(f"NG  {item}", file=sys.stderr)
            else:
                print(f"{item.name}  {', '.join(item.sites)}  {item.until} {'まで' if item.usable else 'で期限切れ'}  {item.how}")
        if not found:
            print("保存したログインはありません")
        return 0
    login = session.sign_in(args.name, args.url, args.site, args.hours, args.profile, args.no_ask)
    print(f"保存しました: {login.name}（{', '.join(login.sites)} 専用、{login.until} まで、{login.how}）")
    print(f"  使う操作に login: {login.name} と書いてください。消すには bykilt logout {login.name}")
    return 0


def _logout(args: argparse.Namespace) -> int:
    from bykilt import session

    names = None if args.all else args.name
    kept = [i for i in session.saved() if isinstance(i, session.Login) and i.profile and names in (None, i.name)]
    count = session.remove(None if args.all else session.check_name(args.name))
    print(f"このPCから消しました（{count}件）" if count else "保存したログインはありません")
    if kept:
        print("  ブラウザの側の許可も消すには、拡張機能（Playwright Extension）のアイコンを押し、Rotate token を押すか、拡張機能を削除してください")
    return 0


def _record(llms: Path, root: Path, args: argparse.Namespace) -> int:
    from bykilt import codegen

    if args.from_script:
        script = Path(args.from_script)
    else:
        script = Path(args.out or root / "myscript" / "recorded" / f"{args.name}.py")
        codegen.record(args.url, script)
    codegen.adapt(script)
    codegen.add_action(llms, args.name, script, args.url, root)
    print(f"added {args.name} -> {script}")
    print(f"  bykilt run {args.name}")
    return 0
