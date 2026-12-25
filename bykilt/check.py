"""llms.txt を実行せずに点検する。

bykilt check [ファイル]         書き間違いを調べる
bykilt check [ファイル] --live  最初のページも開き、セレクタの有無を調べる
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from bykilt import profile, session
from bykilt.actions import _PLACEHOLDER, BROWSER, GIT_SCRIPT, Action, ActionError, _yaml_source, fill, parse
from bykilt.browser import ALLOW_ENV, domain_rules, launch_options, parse_domains, site_gate, url_problem

EXTRACT = ("extract_content", "extract_text")
NEEDS_SELECTOR = ("click", "fill_form", "wait_for", "select", "upload", "download", "extract_table")
KINDS = (
    "command", *NEEDS_SELECTOR, "keyboard_press", "wait_for_navigation", "scroll_to_bottom", "screenshot", *EXTRACT,
)
WAIT_UNTIL = ("load", "domcontentloaded", "networkidle", "commit")
FIELDS = ("text", "html")

_HAS_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:(?!\d)")
_BROKEN_PARAM = re.compile(r"\$\{\s*params\b[^}]*\}?")


@dataclass
class Finding:
    """点検で分かったこと。problem=False は、確かめられなかったことの知らせ。"""

    action: str
    message: str
    step: int | None = None
    kind: str = ""
    problem: bool = True

    def __str__(self) -> str:
        where = self.action
        if self.step is not None:
            where += f" 手順{self.step}" + (f" ({self.kind})" if self.kind else "")
        return f"{'NG' if self.problem else '--'}  {where}: {self.message}"


def check_text(text: str) -> tuple[list[Action], list[Finding]]:
    """読めた操作の一覧と、見つかった問題を返す。1つ目の問題で止まらず最後まで調べる。"""
    try:
        data = yaml.safe_load(_yaml_source(text)) or {}
    except yaml.YAMLError as e:
        return [], [Finding("(全体)", f"YAML として読めません: {e}")]
    items = data.get("actions") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return [], [Finding("(全体)", "actions: のリストがありません")]

    actions: list[Action] = []
    findings: list[Finding] = []
    seen: set[str] = set()
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict) or not item.get("name"):
            findings.append(Finding(f"{number}番目の操作", "name がありません"))
            continue
        name = str(item["name"])
        if name in seen:
            findings.append(Finding(name, "同じ名前の操作がほかにもあります"))
        seen.add(name)
        shape = _shape_error(item)
        if shape:
            findings.append(Finding(name, shape))
            continue
        try:
            action = parse(yaml.safe_dump({"actions": [item]}, allow_unicode=True))[0]
        except ActionError as e:
            findings.append(Finding(name, str(e).removeprefix(f"{name}: ")))
            continue
        actions.append(action)
        findings.extend(_check_flow(action) if action.type == BROWSER else _check_script(action))
    return actions, findings


def _shape_error(item: dict[str, Any]) -> str | None:
    """parse() が例外で落ちる形を、先に言葉で知らせる。"""
    if not isinstance(item.get("type"), str):
        return "type がありません"
    params = item.get("params") or []
    if not isinstance(params, list) or not all(isinstance(p, dict) and p.get("name") for p in params):
        return "params は「- name: 名前」の形のリストで書きます"
    return None


def _check_flow(action: Action) -> Iterator[Finding]:
    rules = []
    if "allow_domains" in action.raw:
        try:
            rules = [parse_domains(action.raw["allow_domains"], "allow_domains")]
        except ActionError as e:
            yield Finding(action.name, str(e))
    if "login" in action.raw:
        yield from _check_login(action)
    flow = action.flow
    if not isinstance(flow, list) or not flow:
        yield Finding(action.name, "flow に手順のリストがありません")
        return
    opened = False
    for i, step in enumerate(flow, 1):
        if not isinstance(step, dict):
            yield Finding(action.name, "手順は「- action: 手順名」の形で書きます", i)
            continue
        kind = step.get("action")
        if not kind:
            yield Finding(action.name, "action（手順名）がありません", i)
            continue
        if kind not in KINDS:
            yield Finding(action.name, f"知らない手順名です。使えるのは {', '.join(KINDS)}", i, str(kind))
            continue
        messages = _step_errors(kind, step)
        if kind == "command":
            opened = True
            url = step.get("url")
            problem = url_problem(url, rules) if not messages and "${" not in url else None
            if problem:
                messages.append(problem)
        elif not opened and (kind in NEEDS_SELECTOR or kind in EXTRACT):
            messages.append("ページを開く command より前にあります")
        messages += _placeholder_errors(action, step, extras=None)
        for message in messages:
            yield Finding(action.name, message, i, kind)


def _check_login(action: Action) -> Iterator[Finding]:
    """login: の名前。ログインは PC ごとに保存するので、ないことは問題ではなく知らせにする。"""
    try:
        name = session.check_name(action.raw["login"])
    except ActionError as e:
        yield Finding(action.name, str(e))
        return
    try:
        login = session.find(name)
    except ActionError as e:
        yield Finding(action.name, str(e), problem=False)
        return
    if login:
        if not login.usable:
            message = f"ログイン「{name}」の期限が切れています。実行の前に bykilt login {name} が要ります"
            yield Finding(action.name, message, problem=False)
        if login.profile:
            try:
                refused = profile.problem(login, domain_rules(action), action.flow if isinstance(action.flow, list) else [])
            except ActionError:  # 制限の書き間違いは、ほかの点検が知らせる
                refused = None
            if refused:
                yield Finding(action.name, refused, problem=False)
        return
    names = [item.name for item in session.saved() if isinstance(item, session.Login)]
    yield Finding(
        action.name,
        f"ログイン「{name}」は、このPCに保存されていません（保存済み: {', '.join(names) or 'なし'}）。"
        f"名前が正しければ、実行の前に bykilt login {name} --url ログイン画面のURL が要ります",
        problem=False,
    )


def _step_errors(kind: str, step: dict[str, Any]) -> list[str]:
    errors = []
    if kind == "command":
        url = step.get("url")
        if not url:
            errors.append("url がありません")
        elif not isinstance(url, str) or not (url.startswith("${") or _HAS_SCHEME.match(url)):
            errors.append(f"url は https:// などから書きます: {url}")
        wait_until = step.get("wait_until", "load")
        if wait_until not in WAIT_UNTIL and "${" not in str(wait_until):
            errors.append(f"wait_until は {', '.join(WAIT_UNTIL)} のどれかです: {wait_until}")
    elif kind in NEEDS_SELECTOR:
        errors += _selector_errors(step.get("selector"))
        if kind == "fill_form" and step.get("value") is None:
            errors.append('value がありません（空にするときは value: "" と書きます）')
        if kind == "select" and step.get("value") in (None, []):
            errors.append("value（選ぶ項目の値か、画面に見える文字）がありません")
        if kind == "upload" and not step.get("path"):
            errors.append("path（添付するファイル）がありません")
    elif kind == "keyboard_press":
        if not (step.get("key") or step.get("selector")):
            errors.append("key がありません")
    elif kind in EXTRACT:
        if step.get("selectors") and not isinstance(step["selectors"], list):
            return ["selectors はリストで書きます"]
        for spec in _extract_specs(step):
            fields: Any = None
            if isinstance(spec, dict):
                spec, fields = spec.get("selector"), spec.get("fields")
            errors += _selector_errors(spec)
            for name in [fields] if isinstance(fields, str) else fields or []:
                if name not in FIELDS:
                    errors.append(f"fields は {', '.join(FIELDS)} だけ使えます: {name}")
    return errors


def _selector_errors(selector: Any) -> list[str]:
    if selector is None or selector == "":
        return ["selector がありません（# で始まるときは引用符で囲みます）"]
    if not isinstance(selector, str):
        return [f"selector は文字列で書きます: {selector}"]
    return []


def _extract_specs(step: dict[str, Any]) -> list[Any]:
    return step.get("selectors") or [step.get("selector")]


def _check_script(action: Action) -> Iterator[Finding]:
    raw = action.raw
    if "allow_domains" in raw:
        yield Finding(action.name, f"allow_domains があると、{action.type} の操作は実行を断ります（使えるのは {BROWSER} だけ）")
    elif ALLOW_ENV in os.environ:
        message = f"環境変数 {ALLOW_ENV} があるので、このPCでは {action.type} の操作の実行を断ります"
        yield Finding(action.name, message, problem=False)
    if "login" in raw:
        yield Finding(action.name, f"login があると、{action.type} の操作は実行を断ります（使えるのは {BROWSER} だけ）")
    # 値が空のまま埋め込まれると、引数が抜けた形で動いてしまう
    extras = {"template": raw.get("template"), "script": raw.get("script")}
    if action.type == GIT_SCRIPT:
        extras["script_path"] = raw.get("script_path")
        git = raw.get("git")
        if not git:
            yield Finding(action.name, "git（リポジトリの URL）がありません")
        elif not str(git).startswith("https://"):
            yield Finding(action.name, f"git は https:// の URL だけ使えます: {git}")
    command = raw.get("command")
    if not command:
        yield Finding(action.name, "command がありません")
        return
    if not isinstance(command, str):
        yield Finding(action.name, "command は文字列で書きます")
        return
    try:
        shlex.split(command)
    except ValueError:
        yield Finding(action.name, "command の引用符が閉じていません")
    for message in _placeholder_errors(action, command, extras):
        yield Finding(action.name, message)


def _placeholder_errors(action: Action, value: Any, extras: dict[str, Any] | None) -> list[str]:
    """extras は command で使える params 以外の名前。flow では None。"""
    known = {p.name for p in action.params}
    errors: dict[str, None] = {}  # 順番を保って重複を除く
    for text in _strings(value):
        for m in _PLACEHOLDER.finditer(text):
            key, default = m.group(1), m.group(2)
            if key.startswith("params."):
                name = key[len("params."):]
                if name not in known:
                    errors[f"未定義のパラメータ '{name}' を使っています（params に足してください）"] = None
            elif extras is None:
                errors[f"{m.group(0)} は埋め込まれません（パラメータなら ${{params.{key}}} と書きます）"] = None
            elif key in ("template", "script", "script_path") and default is None and not extras.get(key):
                errors[f"{m.group(0)} を使っていますが、{key} がありません"] = None
        # 正しい埋め込みを除いて残った ${params...} は、書き方が崩れている
        for m in _BROKEN_PARAM.finditer(_PLACEHOLDER.sub("", text)):
            errors[f"パラメータの書き方が正しくありません: {m.group(0)}"] = None
    return list(errors)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def check_live(actions: list[Action], wait: float = 10) -> list[Finding]:
    """各操作の最初のページを開いてセレクタを探す。クリックや入力はしない。"""
    from playwright.sync_api import Error, sync_playwright

    findings: list[Finding] = []
    targets = []
    for action in actions:
        if action.type == BROWSER:
            targets.append(action)
        else:
            findings.append(Finding(action.name, f"{action.type} はページを開いて確かめられません", problem=False))
    if not targets:
        return findings
    with sync_playwright() as p:
        for action in targets:
            with site_gate(domain_rules(action)) as gate:
                try:
                    browser = p.chromium.launch(**launch_options(True), **(gate.launch_options() if gate else {}))
                except Error as e:
                    raise ActionError(
                        f"Chromium を起動できません（python -m playwright install chromium で入ります）: {_first_line(e)}"
                    ) from e
                try:
                    findings.extend(_live_flow(browser.new_page(), action, wait * 1000))
                finally:
                    browser.close()
                if gate and gate.blocked:
                    message = f"許していないので止めた宛先: {', '.join(gate.blocked)}"
                    findings.append(Finding(action.name, message, problem=False))
    return findings


def _live_flow(page: Any, action: Action, wait_ms: float) -> Iterator[Finding]:
    from playwright.sync_api import Error

    defaults = {p.name: p.default for p in action.params if p.default is not None}
    steps = list(enumerate(fill(action.flow, defaults), 1))
    while steps and steps[0][1]["action"] != "command":
        steps.pop(0)
    if not steps:
        yield Finding(action.name, "ページを開く手順がないので確かめていません", problem=False)
        return

    first, step = steps.pop(0)
    if "${" in step["url"]:
        yield Finding(action.name, "URL にパラメータが要るので、ページを開いて確かめていません", first, "command", False)
        return
    problem = url_problem(step["url"], domain_rules(action))
    if problem:
        yield Finding(action.name, problem, first, "command")
        return
    try:
        response = page.goto(step["url"], wait_until=step.get("wait_until", "load"))
    except Error as e:
        yield Finding(action.name, f"ページを開けません: {_first_line(e)}", first, "command")
        return
    if response is not None and response.status >= 400:
        yield Finding(action.name, f"ページが HTTP {response.status} を返しました: {step['url']}", first, "command")
        return
    if step.get("wait_for"):
        yield from _look(page, action, first, "command", step["wait_for"], "visible", wait_ms, False)

    filled = False
    for i, step in steps:
        kind = step["action"]
        if kind == "command":
            yield Finding(action.name, "2ページ目からは確かめていません", i, kind, False)
            return
        if kind == "scroll_to_bottom":
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        elif kind in NEEDS_SELECTOR:
            # ファイルの入力欄は、隠して別のボタンを見せる画面が多い
            state = "attached" if kind in ("upload", "extract_table") else "visible"
            yield from _look(page, action, i, kind, step["selector"], state, wait_ms, filled)
        elif kind in EXTRACT:
            for spec in _extract_specs(step):
                selector = spec["selector"] if isinstance(spec, dict) else spec
                yield from _look(page, action, i, kind, selector, "attached", wait_ms, filled)
        if kind in ("fill_form", "select", "upload"):
            filled = True
        elif kind in ("click", "keyboard_press", "download"):
            # この先の画面は操作しないと現れない
            if i < len(action.flow):
                yield Finding(action.name, f"手順{i}の操作で画面が変わりうるので、ここから先は確かめていません", i + 1, problem=False)
            return


def _look(
    page: Any, action: Action, step: int, kind: str, selector: str, state: str, wait_ms: float, filled: bool
) -> Iterator[Finding]:
    from playwright.sync_api import Error, TimeoutError

    if "${" in selector:
        yield Finding(action.name, f"セレクタにパラメータが要るので確かめていません: {selector}", step, kind, False)
        return
    try:
        page.wait_for_selector(selector, state=state, timeout=wait_ms)
    except TimeoutError:
        if filled:  # 入力候補のように、入力して初めて現れる要素かもしれない
            message = f"いまのページにはありません。入力のあとに現れる要素でなければ、直す必要があります: {selector}"
            yield Finding(action.name, message, step, kind, False)
        else:
            missing = "見つからないか、画面に見えていません" if state == "visible" else "見つかりません"
            yield Finding(action.name, f"セレクタが{missing}: {selector}", step, kind)
    except Error as e:
        yield Finding(action.name, f"セレクタを調べられません: {selector}（{_first_line(e)}）", step, kind)


def _first_line(e: Exception) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0]


def _seconds(text: str) -> float:
    value = float(text)
    if not 0 < value < float("inf"):  # Playwright では 0 が「無制限に待つ」になる
        raise argparse.ArgumentTypeError("0 より大きい秒数を指定してください")
    return value


def add_arguments(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("file", nargs="?", help="点検するファイル（既定: ./llms.txt）")
    ap.add_argument("--live", action="store_true", help="最初のページを開き、セレクタの有無も調べる（クリックや入力はしない）")
    ap.add_argument("--wait", type=_seconds, default=10, metavar="秒", help="--live で要素が現れるのを待つ秒数（既定: 10）")


def execute(args: argparse.Namespace) -> int:
    file = args.file or args.llms
    try:
        text = Path(file).read_text(encoding="utf-8")
    except UnicodeDecodeError:
        print("NG  (全体): UTF-8 で保存されていません")
        return 1
    except OSError as e:
        print(f"error: {file} を読めません: {e.strerror}", file=sys.stderr)
        return 2

    actions, findings = check_text(text)
    if args.live:
        broken = {f.action for f in findings}
        try:
            findings += check_live([a for a in actions if a.name not in broken], args.wait)
        except ActionError as e:
            for f in findings:
                print(f)
            print(f"error: {e}", file=sys.stderr)
            return 2

    for f in findings:
        print(f)
    problems = [f for f in findings if f.problem]
    if problems:
        print(f"問題が {len(problems)} 件あります")
        return 1
    print(f"問題は見つかりませんでした（操作 {len(actions)} 件）")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bykilt.check", description="llms.txt を実行せずに点検する")
    ap.add_argument("--llms", default=os.environ.get("BYKILT_LLMS", "llms.txt"), help="アクション定義のファイル（既定: ./llms.txt）")
    add_arguments(ap)
    return execute(ap.parse_args(argv))


if __name__ == "__main__":
    from bykilt.cli import _prepare_output

    _prepare_output()
    sys.exit(main())
