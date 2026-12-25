"""llms.txt のアクションを MCP の道具として公開する（python -m bykilt.mcp_server）。

公式 SDK（mcp）は任意の追加インストール。SDK を読み込むのは build_server() と serve() の中だけにして、
入れていない環境でもこのファイルを import できるようにしている。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bykilt import __version__
from bykilt.actions import BROWSER, Action, ActionError, load
from bykilt.runner import run

if TYPE_CHECKING:
    from mcp.server import Server

NEED_SDK = "MCP の公式 SDK がありません。Python 3.11 以上で pip install -e '.[mcp]' を実行してください"

INSTRUCTIONS = (
    "llms.txt に書かれた確認済みのブラウザ操作を実行します。1件ずつ順番に動きます。"
    "結果の ok が成否、error が失敗の理由、outputs が保存したファイルのパスです。"
)


def safe_name(name: str) -> str:
    """AI 側で使える名前（英数字と _ - の64文字まで）にする。変えたときは元の名前のハッシュを付けて区別する。"""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()[:8]
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:55]
    return f"{stem or 'action'}-{digest}"


def input_schema(action: Action) -> dict[str, Any]:
    secrets = {str(p["name"]) for p in action.raw.get("params") or [] if p.get("secret")}
    props: dict[str, Any] = {}
    for p in action.params:
        prop: dict[str, Any] = {"type": "string", "description": p.description or p.name}
        if p.default is not None and p.name not in secrets:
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
) -> Server:
    import anyio
    import anyio.to_thread
    from mcp.server import Server, ServerRequestContext
    from mcp.shared.exceptions import MCPError
    from mcp.types import CallToolRequestParams, CallToolResult, ListToolsResult, PaginatedRequestParams, TextContent, Tool

    root = llms.resolve().parent
    artifacts = artifacts.resolve()
    one_at_a_time = anyio.Lock()

    def reply(result: dict[str, Any]) -> CallToolResult:
        text = json.dumps(result, ensure_ascii=False, indent=2)
        return CallToolResult(
            content=[TextContent(type="text", text=text)], structured_content=result, is_error=not result["ok"]
        )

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
                )
                for a in actions
                if allow_scripts or a.type == BROWSER
            ]
        )

    def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            action = next((a for a in load(llms) if safe_name(a.name) == name), None)
            if action is None:
                raise ActionError(f"操作 '{name}' がありません")
            if action.type != BROWSER and not allow_scripts:
                raise ActionError(f"操作 '{name}' は手元でコマンドを動かすので、--allow-scripts を付けて起動したときだけ使えます")
            result = run(
                action,
                to_params(action, arguments),
                root=root,
                artifacts=artifacts,
                headless=headless,
                record_video=record_video,
            )
        except (ActionError, OSError) as e:
            return {"ok": False, "error": str(e), "outputs": []}
        # 引数は返さない（パスワードなどを会話に残さないため）
        return {
            "ok": result["ok"],
            "error": result.get("error"),
            "outputs": result.get("outputs", []),
            "run_dir": result["run_dir"],
            "seconds": result["seconds"],
        }

    async def call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        async with one_at_a_time:
            # 呼び出しが取り消されても、動き出した操作が終わるまで次を始めない
            return reply(await anyio.to_thread.run_sync(execute, params.name, params.arguments or {}))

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


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="python -m bykilt.mcp_server", description="llms.txt のアクションを AI から呼べるようにする MCP サーバー（stdio）"
    )
    ap.add_argument("--llms", default=os.environ.get("BYKILT_LLMS", "llms.txt"), help="アクション定義のファイル（既定: ./llms.txt）")
    ap.add_argument("--artifacts", default=os.environ.get("BYKILT_ARTIFACTS"), help="実行結果の保存先（既定: llms.txt と同じ場所の artifacts）")
    ap.add_argument("--allow-scripts", action="store_true", help="script / git-script も公開する（手元でコマンドが動きます）")
    ap.add_argument("--headed", action="store_true", help="ブラウザを画面に出す")
    ap.add_argument("--no-video", action="store_true", help="録画しない")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    llms = Path(args.llms)
    # 標準出力は MCP の通信に使うので、案内は標準エラーに出す
    try:
        load(llms)
    except (ActionError, OSError) as e:
        print(f"error: {llms} を読めません: {e}", file=sys.stderr)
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
        )
    except ImportError:
        print(f"error: {NEED_SDK}", file=sys.stderr)
        return 2
    serve(server)
    return 0


if __name__ == "__main__":
    sys.exit(main())
