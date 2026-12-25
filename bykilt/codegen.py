"""Playwright codegen で操作を記録し、script アクションとして llms.txt に足す。"""

from __future__ import annotations

import ast
import hashlib
import re
import shlex
import subprocess
import sys
from pathlib import Path

import yaml

from bykilt.actions import ActionError, find, load, parse

_HEADLESS = 'os.environ.get("BYKILT_HEADLESS") == "1"'

# 入力値を書き込む Playwright のメソッド
_INPUTS = ("fill", "type", "press_sequentially", "select_option", "set_input_files")

# 欄の名前やセレクタがこれに当たったら、値をファイルに残さない
_SECRET = re.compile(
    r"passw|passphrase|passcode|pwd|secret|token|api.?key|one.?time|security.?code|card.?number"
    r"|(?<![a-z])(?:pass|pw|pin|otp|cvv|cvc)(?![a-z])"
    r"|パスワード|パスコード|パスフレーズ|暗証|合言葉|ワンタイム|認証コード|確認コード|セキュリティ ?コード|カード番号",
    re.I,
)

# bykilt run 自身の引数と同じ名前はパラメータに使えない
_RESERVED = {"param", "headed", "json", "llms", "artifacts", "help", "h"}

_BLOCK = '''
# bykilt が足した部分。記録した入力値は、実行時に --名前=値 で変えられる
BYKILT_PARAMS = {params}
# 値をファイルに残さない入力。右の名前の環境変数から読む
BYKILT_SECRETS = {secrets}


def _bykilt_values():
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for name, default in BYKILT_PARAMS.items():
        parser.add_argument("--" + name, default=default)
    values = vars(parser.parse_known_args()[0])
    for name, env in BYKILT_SECRETS.items():
        if not os.environ.get(env):
            raise SystemExit("環境変数 " + env + " に値を入れてから実行してください")
        values[name] = os.environ[env]
    return values


bykilt_values = _bykilt_values()
'''


def record(url: str, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "playwright", "codegen", "--target", "python", "-o", str(out), url]
    proc = subprocess.run(cmd)
    if proc.returncode != 0 or not out.exists():
        raise ActionError("codegen が記録を保存しませんでした（ブラウザを閉じると保存されます）")


class _Source:
    """構文木の位置を使って、元の書き方を保ったままソースの一部だけを書き換える。"""

    def __init__(self, text: str) -> None:
        self.data = text.encode("utf-8")
        self.starts = [0]
        for line in self.data.split(b"\n"):
            self.starts.append(self.starts[-1] + len(line) + 1)
        self.edits: list[tuple[int, int, str]] = []

    def start(self, node: ast.AST) -> int:
        return self.starts[node.lineno - 1] + node.col_offset

    def end(self, node: ast.AST) -> int:
        return self.starts[node.end_lineno - 1] + node.end_col_offset

    def replace(self, node: ast.AST, new: str) -> None:
        self.edits.append((self.start(node), self.end(node), new))

    def insert(self, at: int, new: str) -> None:
        self.edits.append((at, at, new))

    def add_keyword(self, call: ast.Call, keyword: str) -> None:
        if call.args:
            self.insert(self.end(call.args[-1]), f", {keyword}")
        else:
            at = self.data.index(b"(", self.end(call.func)) + 1
            self.insert(at, f"{keyword}, " if call.keywords else keyword)

    def result(self) -> str:
        data = self.data
        for start, end, new in sorted(self.edits, reverse=True):
            data = data[:start] + new.encode("utf-8") + data[end:]
        return data.decode("utf-8")


def _parse(text: str, script: Path) -> ast.Module:
    try:
        return ast.parse(text)
    except SyntaxError as e:
        raise ActionError(f"{script} を Python として読めません（{e.lineno} 行目）") from e


def _method_calls(tree: ast.AST) -> list[ast.Call]:
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    return sorted(calls, key=lambda c: (c.end_lineno, c.end_col_offset))


def _strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _input_value(call: ast.Call) -> ast.expr | None:
    """fill(値) と page.fill(セレクタ, 値) の、値のほうを返す。"""
    if call.func.attr not in _INPUTS or not 1 <= len(call.args) <= 2:
        return None
    return call.args[-1]


def _target(call: ast.Call) -> list[str]:
    """入力先を表す文字列。欄にいちばん近いものが先頭。"""
    if len(call.args) == 2:
        return _strings(call.args[0])
    found: list[str] = []
    node: ast.AST = call.func.value
    while isinstance(node, (ast.Call, ast.Attribute)):
        if isinstance(node, ast.Call):
            named = [k.value for k in node.keywords if k.arg == "name"]
            for part in named + node.args + [k.value for k in node.keywords if k.arg != "name"]:
                found += _strings(part)
            node = node.func
        else:
            node = node.value
    return found


def _slug(target: list[str]) -> str:
    """欄の名前やセレクタから、英数字のパラメータ名を作る。作れなければ空。"""
    text = target[0] if target else ""
    attr = re.search(r"\[name=[\"']?([\w-]+)", text)
    ids = re.findall(r"#([\w-]+)", text)
    if attr:
        text = attr.group(1)
    elif ids:
        text = ids[-1]
    return re.sub(r"[^a-z0-9]+", "_", text.lower())[:30].strip("_")


def _unique(base: str, used: set[str]) -> str:
    if base[0].isdigit() or base in _RESERVED:
        base = f"input_{base}"
    name, n = base, 2
    while name in used:
        name, n = f"{base}_{n}", n + 1
    used.add(name)
    return name


def _env_name(script: Path, name: str) -> str:
    """操作ごとに別の環境変数にする（ほかのサイトのパスワードを送らないため）。"""
    stem = re.sub(r"[^A-Za-z0-9]+", "_", script.stem).strip("_")
    if not script.stem.isascii():  # 日本語の名前どうしが同じ変数にならないように
        stem = f"{stem}_{hashlib.sha1(script.stem.encode('utf-8')).hexdigest()[:6]}".strip("_")
    return f"BYKILT_{stem}_{name}".upper()


def _assigned(tree: ast.Module, name: str) -> tuple[ast.expr | None, dict[str, str]]:
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            try:
                return node.value, dict(ast.literal_eval(node.value))
            except (ValueError, TypeError) as e:
                raise ActionError(f"{name} は文字列だけの辞書にしてください（{node.lineno} 行目）") from e
    return None, {}


def _literal(values: dict[str, str]) -> str:
    if not values:
        return "{}"
    return "{\n" + "".join(f"    {k!r}: {v!r},\n" for k, v in values.items()) + "}"


def _use_run_settings(src: _Source, calls: list[ast.Call]) -> bool:
    """headless と録画先を bykilt の設定に従わせる。ほかの引数はそのまま残す。"""
    changed = False
    for call in calls:
        method = call.func.attr
        given = {k.arg: k.value for k in call.keywords}
        if method in ("launch", "launch_persistent_context"):
            value = given.get("headless")
            if isinstance(value, ast.Constant):
                src.replace(value, _HEADLESS)
                changed = True
            elif value is None and None not in given:  # **設定 の中に headless があるかもしれないときは触らない
                src.add_keyword(call, f"headless={_HEADLESS}")
                changed = True
        if method in ("new_context", "launch_persistent_context"):
            value = given.get("record_video_dir")
            if isinstance(value, ast.Constant):
                src.replace(value, f'os.environ.get("BYKILT_RUN_DIR", {value.value!r})')
                changed = True
            elif value is None:
                src.add_keyword(call, 'record_video_dir=os.environ.get("BYKILT_RUN_DIR")')
                changed = True
    return changed


def _insert_header(src: _Source, tree: ast.Module, header: str) -> None:
    """先頭の説明文と import の並びのすぐ後ろに足す。"""
    last = None
    for node in tree.body:
        is_doc = last is None and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if not (is_doc or isinstance(node, (ast.Import, ast.ImportFrom))):
            break
        last = node
    if last is not None:
        src.insert(src.end(last), "\n" + header.rstrip("\n"))
    else:
        src.insert(0, header.lstrip("\n") + "\n")


def adapt(script: Path) -> None:
    """記録したスクリプトを、値を変えて bykilt から動かせる形に直す。"""
    text = script.read_text(encoding="utf-8")
    tree = _parse(text, script)
    src = _Source(text)
    calls = _method_calls(tree)
    needs_os = _use_run_settings(src, calls)

    params_node, params = _assigned(tree, "BYKILT_PARAMS")
    secrets_node, secrets = _assigned(tree, "BYKILT_SECRETS")
    used = set(params) | set(secrets)
    inputs = []
    for call in calls:
        value = _input_value(call)
        if isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value:
            inputs.append((value, _target(call)))

    # 確認用の欄など、名前では分からなくても同じ値が入っていれば同じ秘密として扱う
    secret_names: dict[str, str] = {}
    for value, target in inputs:
        if value.value not in secret_names and any(_SECRET.search(t) for t in target):
            name = _unique(_slug(target) or "password", used)
            secret_names[value.value] = name
            secrets[name] = _env_name(script, name)
    param_names: dict[tuple[str, ...], str] = {}
    for value, target in inputs:
        name = secret_names.get(value.value)
        if name is None:
            key = (value.value, *target)
            if key not in param_names:
                param_names[key] = _unique(_slug(target) or "input", used)
                params[param_names[key]] = value.value
            name = param_names[key]
        src.replace(value, f'bykilt_values["{name}"]')

    header = ""
    if inputs:
        if params_node is not None and secrets_node is not None:  # 直したスクリプトに手順を足して、もう一度取り込んだとき
            src.replace(params_node, _literal(params))
            src.replace(secrets_node, _literal(secrets))
        else:
            header = "import argparse\nimport os\n" + _BLOCK.replace("{params}", _literal(params)).replace("{secrets}", _literal(secrets))
    has_os = any(isinstance(n, ast.Import) and any(a.name == "os" and not a.asname for a in n.names) for n in tree.body)
    if not header and needs_os and not has_os:
        header = "import os\n"
    if header:
        _insert_header(src, tree, header)

    text = src.result()
    tree = _parse(text, script)
    script.write_text(text, encoding="utf-8")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if any(len(s) >= 4 and s in node.value for s in secret_names):
                print(f"注意: {script} の {node.lineno} 行目に、パスワードと同じ文字列が残っています", file=sys.stderr)


def _yaml_str(value: str) -> str:
    return yaml.safe_dump(value, allow_unicode=True, default_style='"', width=float("inf")).strip()


def _descriptions(tree: ast.Module) -> dict[str, str]:
    """パラメータ名 → 記録した欄の名前。"""
    found: dict[str, str] = {}
    for call in _method_calls(tree):
        value = _input_value(call)
        if isinstance(value, ast.Subscript) and isinstance(value.value, ast.Name) and value.value.id == "bykilt_values":
            for name in _strings(value.slice):
                found.setdefault(name, next(iter(_target(call)), ""))
    return found


def add_action(llms: Path, name: str, script: Path, url: str, root: Path) -> None:
    if llms.exists():
        try:
            find(load(llms), name)
        except ActionError:
            pass
        else:
            raise ActionError(f"アクション '{name}' はもうあります")
    rel = script.resolve().relative_to(root.resolve()) if script.resolve().is_relative_to(root.resolve()) else script
    tree = _parse(script.read_text(encoding="utf-8"), script)
    params = _assigned(tree, "BYKILT_PARAMS")[1]
    secrets = _assigned(tree, "BYKILT_SECRETS")[1]
    labels = _descriptions(tree)

    description = f"codegen で記録 ({url})"
    if secrets:
        description += f" 環境変数 {', '.join(secrets.values())} が必要"
    command = " ".join(["python", shlex.quote(rel.as_posix())] + [f"--{p}=${{params.{p}}}" for p in params])
    block = f"\n  - name: {name}\n    type: script\n    description: {_yaml_str(description)}\n"
    if params:
        block += "    params:\n"
    for param, default in params.items():
        block += f"      - name: {param}\n        default: {_yaml_str(default)}\n"
        if labels.get(param):
            block += f"        description: {_yaml_str(labels[param])}\n"
    block += f"    command: {_yaml_str(command)}\n"

    text = llms.read_text(encoding="utf-8") if llms.exists() else "actions:\n"
    if "```" in text:
        raise ActionError("Markdown 形式の llms.txt には自動で追記できません。手で足してください:\n" + block)
    text = text.rstrip("\n") + "\n" + block
    try:
        find(parse(text), name)
    except ActionError as e:
        raise ActionError(f"{llms} の書き方に合わせて追記できませんでした。手で足してください:\n{block}") from e
    llms.write_text(text, encoding="utf-8")
    for env in secrets.values():
        print(f"実行の前に、環境変数 {env} に値を入れてください（記録した値は消しました）")
