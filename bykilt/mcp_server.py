"""llms.txt のアクションを MCP の道具として公開する（bykilt mcp）。

読むだけ（effect: read）の操作はそのまま動かし、それ以外は人がその場で承認したときだけ動かす。

公式 SDK（mcp）は任意の追加インストール。SDK を読み込むのは build_server() と serve() の中だけにして、
入れていない環境でもこのファイルを import できるようにしている。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bykilt import __version__
from bykilt.actions import _PLACEHOLDER, BROWSER, Action, ActionError, load
from bykilt.approve import is_read_only
from bykilt.runner import run

if TYPE_CHECKING:
    from mcp.server import Server

NEED_SDK = "MCP の公式 SDK がありません。Python 3.11 以上で pip install -e '.[mcp]' を実行してください"

INSTRUCTIONS = (
    "llms.txt に書かれた確認済みのブラウザ操作を実行します。1件ずつ順番に動きます。"
    "読み取り専用の印がない操作は、呼び出すたびに人へ確認が出て、承認されたときだけ動きます。"
    "結果の ok が成否、error が失敗の理由、outputs が保存したファイルのパスです。"
)

NOT_SUPPORTED = (
    "この操作は人の承認が必要ですが、お使いの AI アプリには確認を出す機能（MCP の elicitation）がないため、実行していません。"
    "読むだけの操作なら、内容を確かめた人が llms.txt に effect: read と書くと承認なしで動きます。"
    "ほかのサイトから取り込んだ操作は、bykilt approve で承認すると動きます"
)
NOT_APPROVED = "人が承認しなかったため、実行していません。同じ操作を繰り返さず、どうするかを本人に聞いてください"
MAX_WAITING = 100  # 返事を待つ確認の上限。超えたら古いものから無効にする


def safe_name(name: str) -> str:
    """AI 側で使える名前（英数字と _ - の64文字まで）にする。変えたときは元の名前のハッシュを付けて区別する。"""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:55]
    return f"{stem or 'action'}-{digest}"


def secret_names(action: Action) -> set[str]:
    return {str(p["name"]) for p in action.raw.get("params") or [] if p.get("secret")}


def _visible(text: str) -> str:
    """改行や見えない文字を記号に直す。値の中に偽の説明を書いて、承認する人をだませないようにする。"""
    return "".join(c if c.isprintable() or c == "\u3000" else ascii(c)[1:-1] for c in text)


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _texts(item)


def shown_values(action: Action, values: dict[str, str]) -> dict[str, str]:
    """承認する人に見せる値。空の値の代わりに、手順の中の ${params.x|代わり} が使われるなら、それも見せる。"""
    hidden = secret_names(action)
    used: dict[str, list[str]] = {}
    for key, instead in (m.groups() for text in _texts(action.raw) for m in _PLACEHOLDER.finditer(text)):
        name = key.removeprefix("params.")
        if name != key and instead and not values.get(name) and _visible(instead) not in used.setdefault(name, []):
            used[name].append(_visible(instead))
    shown = {}
    for name in dict.fromkeys([*(p.name for p in action.params), *values, *used]):
        text = _visible(values.get(name, "")) or "（空欄）"
        if name in used:
            text = f"（空欄なので、手順に書かれた値を使います: {'、'.join(used[name])}）"
        shown[_visible(name)] = "***" if name in hidden and (values.get(name) or name in used) else text
    return shown


def approval_message(action: Action, params: dict[str, str]) -> str:
    """承認する人に見せる文。省略された引数も既定値で見せる。過不足があれば、人に聞く前に ActionError にする。"""
    lines = [f"AI が操作「{_visible(action.name)}」を実行しようとしています。"]
    if action.description:
        lines.append(f"説明: {_visible(action.description)}")
    values = shown_values(action, action.resolve_params(params))
    lines += [f"・{name}: {text}" for name, text in values.items()]
    if not values:
        lines.append("渡す値はありません。")
    lines.append("この内容で実行してよければ承認してください。")
    return "\n".join(lines)


def short_error(action: Action, error: str) -> str:
    """失敗の理由から、画面の内容や出力が混ざる部分を除く。全文は result.json に残っている。"""
    if action.type != BROWSER:
        return error.split("\n", 1)[0]
    return re.sub(r"\n?Call log:.*?(?=\n画面の写真|\nHTML|\Z)", "", error, flags=re.S)


def extracted(outputs: list[str]) -> list[Any]:
    """extract_content が保存した内容を読む。"""
    paths = [Path(o) for o in outputs]
    return [json.loads(p.read_text(encoding="utf-8")) for p in paths if re.fullmatch(r"extract-\d+\.json", p.name)]


def input_schema(action: Action) -> dict[str, Any]:
    hidden = secret_names(action)
    props: dict[str, Any] = {}
    for p in action.params:
        prop: dict[str, Any] = {"type": "string", "description": p.description or p.name}
        if p.default is not None and p.name not in hidden:
            prop["default"] = p.default
        props[safe_name(p.name)] = prop
    schema: dict[str, Any] = {"type": "object", "properties": props}
    required = [safe_name(p.name) for p in action.params if p.required and p.default is None]
    if required:
        schema["required"] = required
    if props:
        schema["additionalProperties"] = False
    return schema


def to_params(action: Action, arguments: dict[str, Any]) -> dict[str, str]:
    """AI が渡した引数を run() 用の文字列にする。過不足の確認は run() に任せる。"""
    names = {safe_name(p.name): p.name for p in action.params}
    params = {}
    for key, value in arguments.items():
        if value is None:  # 省略と同じ扱い
            continue
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif not isinstance(value, (str, int, float)):
            raise ActionError(f"{action.name}: 引数 '{key}' は文字列で渡してください")
        params[names.get(key, key)] = str(value)
    return params


def build_server(
    llms: Path,
    artifacts: Path,
    *,
    allow_scripts: bool = False,
    headless: bool = True,
    record_video: bool = True,
    only: list[str] | None = None,
    return_text: bool = False,
) -> Server:
    import anyio
    import anyio.to_thread
    from mcp.server import Server, ServerRequestContext
    from mcp.shared.exceptions import MCPError
    from mcp.types import (
        CallToolRequestParams,
        CallToolResult,
        ClientCapabilities,
        ElicitationCapability,
        ElicitRequest,
        ElicitRequestFormParams,
        ElicitResult,
        FormElicitationCapability,
        InputRequiredResult,
        ListToolsResult,
        PaginatedRequestParams,
        TextContent,
        Tool,
        ToolAnnotations,
    )
    from mcp_types.version import MODERN_PROTOCOL_VERSIONS

    root = llms.resolve().parent
    artifacts = artifacts.resolve()
    one_at_a_time = anyio.Lock()
    can_ask = ClientCapabilities(elicitation=ElicitationCapability(form=FormElicitationCapability()))
    # 確認を出して返事を待っている呼び出し。合言葉 → (操作名, 引数, 人に見せた操作と値)
    waiting: dict[str, tuple[str, dict[str, Any], Action, dict[str, str]]] = {}

    def reply(result: dict[str, Any]) -> CallToolResult:
        text = json.dumps(result, ensure_ascii=False, indent=2)
        return CallToolResult(
            content=[TextContent(type="text", text=text)], structured_content=result, is_error=not result["ok"]
        )

    def failed(error: str) -> CallToolResult:
        return reply({"ok": False, "error": error, "outputs": []})

    def public(action: Action) -> bool:
        return (allow_scripts or action.type == BROWSER) and (only is None or action.name in only)

    async def list_tools(ctx: ServerRequestContext, params: PaginatedRequestParams | None) -> ListToolsResult:
        # 毎回読み直すので、記録や編集で増えた操作もサーバーを止めずに出てくる
        try:
            actions = load(llms)
        except (ActionError, OSError) as e:
            raise MCPError(-32603, f"{llms} を読めません: {e}") from e
        return ListToolsResult(
            tools=[
                Tool(
                    name=safe_name(a.name),
                    title=a.name,
                    description=a.description or a.name,
                    input_schema=input_schema(a),
                    annotations=ToolAnnotations(read_only_hint=is_read_only(a)),
                )
                for a in actions
                if public(a)
            ]
        )

    def choose(name: str) -> Action:
        action = next((a for a in load(llms) if safe_name(a.name) == name), None)
        if action is None or (only is not None and action.name not in only):
            raise ActionError(f"操作 '{name}' がありません")
        if not public(action):
            raise ActionError(f"操作 '{name}' は手元でコマンドを動かすので、--allow-scripts を付けて起動したときだけ使えます")
        return action

    def execute(action: Action, params: dict[str, str]) -> dict[str, Any]:
        try:
            result = run(action, params, root=root, artifacts=artifacts, headless=headless, record_video=record_video)
            texts = extracted(result.get("outputs", [])) if return_text else None
        except (ActionError, OSError) as e:
            return {"ok": False, "error": str(e), "outputs": []}
        error = result.get("error")
        # 引数は返さない（パスワードなどを会話に残さないため）
        data = {
            "ok": result["ok"],
            "error": error if error is None or return_text else short_error(action, error),
            "outputs": result.get("outputs", []),
            "run_dir": result["run_dir"],
            "seconds": result["seconds"],
        }
        if texts is not None:
            data["extracted"] = texts
        return data

    async def execute_in_turn(action: Action, params: dict[str, str]) -> CallToolResult:
        async with one_at_a_time:
            # 呼び出しが取り消されても、動き出した操作が終わるまで次を始めない
            return reply(await anyio.to_thread.run_sync(execute, action, params))

    async def call_tool(
        ctx: ServerRequestContext, params: CallToolRequestParams
    ) -> CallToolResult | InputRequiredResult:
        arguments = params.arguments or {}
        if params.request_state is not None:
            # 新しい MCP の2回目の呼び出し。合言葉は1回だけ有効で、人に見せた操作と値をそのまま動かす
            asked = waiting.pop(params.request_state, None)
            if asked is None or asked[:2] != (params.name, arguments):
                return failed("承認の確認が無効になっています。もう一度、操作を呼び出してください")
            answer = (params.input_responses or {}).get("approval")
            if not isinstance(answer, ElicitResult) or answer.action != "accept":
                return failed(NOT_APPROVED)
            return await execute_in_turn(*asked[2:])

        try:
            action = choose(params.name)
            values = to_params(action, arguments)
            if is_read_only(action):
                return await execute_in_turn(action, values)
            message = approval_message(action, values)
        except (ActionError, OSError) as e:
            return failed(str(e))
        if not ctx.session.check_client_capability(can_ask):
            return failed(NOT_SUPPORTED)

        # 入力欄のない確認。承認か拒否かだけを選んでもらう
        form: dict[str, Any] = {"type": "object", "properties": {}}
        if ctx.session.protocol_version in MODERN_PROTOCOL_VERSIONS:
            # 新しい MCP ではサーバーから質問を送れない。確認の内容を返し、AI アプリが返事を付けて呼び直す
            if len(waiting) >= MAX_WAITING:
                del waiting[next(iter(waiting))]
            token = secrets.token_urlsafe(32)
            waiting[token] = (params.name, arguments, action, values)
            question = ElicitRequest(params=ElicitRequestFormParams(message=message, requested_schema=form))
            return InputRequiredResult(input_requests={"approval": question}, request_state=token)
        try:
            answer = await ctx.session.elicit_form(message, form, related_request_id=ctx.request_id)
        except MCPError as e:
            return failed(f"承認の確認を出せなかったため、実行していません: {e}")
        if answer.action != "accept":
            return failed(NOT_APPROVED)
        return await execute_in_turn(action, values)

    return Server(
        "2bykilt", version=__version__, instructions=INSTRUCTIONS, on_list_tools=list_tools, on_call_tool=call_tool
    )


def serve(server: Server) -> None:
    import anyio
    from mcp.server.stdio import stdio_server

    async def main() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(main)


def add_arguments(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--allow-scripts", action="store_true", help="script / git-script も公開する（手元でコマンドが動きます）")
    ap.add_argument("--only", nargs="+", action="extend", metavar="操作名", help="名指しした操作だけを公開する")
    ap.add_argument("--return-text", action="store_true", help="抽出した本文も AI に返す（画面の内容が AI に渡ります）")
    ap.add_argument("--headed", action="store_true", help="ブラウザを画面に出す")
    ap.add_argument("--no-video", action="store_true", help="録画しない")


def execute(args: argparse.Namespace) -> int:
    llms = Path(args.llms)
    # 標準出力は MCP の通信に使うので、案内は標準エラーに出す
    try:
        actions = {a.name: a for a in load(llms)}
    except (ActionError, OSError) as e:
        print(f"error: {llms} を読めません: {e}", file=sys.stderr)
        return 2
    for name in args.only or []:
        if name not in actions:
            print(f"error: --only の操作 '{name}' が {llms} にありません", file=sys.stderr)
            return 2
        if actions[name].type != BROWSER and not args.allow_scripts:
            print(f"error: --only の操作 '{name}' を公開するには --allow-scripts も必要です", file=sys.stderr)
            return 2
    # AI アプリは別のフォルダから起動することが多いので、保存先は llms.txt の場所を基準にする
    artifacts = Path(args.artifacts) if args.artifacts else llms.resolve().parent / "artifacts"
    try:
        server = build_server(
            llms.resolve(),
            artifacts,
            allow_scripts=args.allow_scripts,
            headless=not args.headed,
            record_video=not args.no_video,
            only=args.only,
            return_text=args.return_text,
        )
    except ImportError:
        print(f"error: {NEED_SDK}", file=sys.stderr)
        return 2
    serve(server)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m bykilt.mcp_server", description="llms.txt のアクションを AI から呼べるようにする MCP サーバー（stdio）"
    )
    ap.add_argument("--llms", default=os.environ.get("BYKILT_LLMS", "llms.txt"), help="アクション定義のファイル（既定: ./llms.txt）")
    ap.add_argument("--artifacts", default=os.environ.get("BYKILT_ARTIFACTS"), help="実行結果の保存先（既定: llms.txt と同じ場所の artifacts）")
    add_arguments(ap)
    return execute(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
