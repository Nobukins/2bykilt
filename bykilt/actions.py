"""llms.txt（YAML）からアクションを読み、パラメータを埋め込む。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

import yaml

BROWSER = "browser-control"
SCRIPT = "script"
GIT_SCRIPT = "git-script"
TYPES = (BROWSER, SCRIPT, GIT_SCRIPT)

# 旧来の種類名は同じ動きをする種類へ読み替える
ALIASES = {"unlock-future": BROWSER, "action_runner_template": SCRIPT}

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][\w.]*)(?:\|([^}]*))?\}")


class ActionError(Exception):
    """アクションの定義や呼び出しが正しくない。"""


@dataclass
class Param:
    name: str
    required: bool = False
    description: str = ""
    default: str | None = None


@dataclass
class Action:
    name: str
    type: str
    description: str = ""
    params: list[Param] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    root: Path | None = None  # llms.txt のあるフォルダ。load() で読んだときだけ入る

    @property
    def flow(self) -> list[dict[str, Any]]:
        return self.raw.get("flow") or []

    def resolve_params(self, given: dict[str, str]) -> dict[str, str]:
        # どの入口からの実行も必ずここを通るので、承認はここで確かめる
        if "BYKILT_APPROVED" in os.environ:
            from bykilt.approve import check

            check(self, os.environ["BYKILT_APPROVED"])
        known = {p.name for p in self.params}
        unknown = set(given) - known
        if unknown and self.params:
            raise ActionError(f"{self.name}: 未定義のパラメータ {sorted(unknown)}")
        values = dict(given)
        for p in self.params:
            if p.name not in values:
                if p.default is not None:
                    values[p.name] = p.default
                elif p.required:
                    raise ActionError(f"{self.name}: パラメータ '{p.name}' が必要です")
        if self.type == BROWSER:
            _check_filled(self, values)
        return values


_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


def _check_filled(action: Action, values: dict[str, str]) -> None:
    """渡された値で、手順を書いた人が意図しない場所を開いたり、書き込んだりしないかを確かめる。"""
    for i, step in enumerate(action.flow, 1):
        if not isinstance(step, dict):
            continue
        written = str(step.get("url") or "")
        url = str(fill(written, values))
        # 種類（https: など）を手順に書かず、値で決める URL では、Web のページだけを開く
        if written and not _SCHEME.match(written) and not re.match(r"https?://", url, re.I):
            raise ActionError(f"{action.name}: 手順 {i}: url に渡せるのは https:// か http:// で始まる値だけです")
        prefix = str(fill(step.get("prefix") or "", values))
        path = PureWindowsPath(prefix)  # / と円記号の両方を区切りとして読む
        if path.anchor or ".." in path.parts or "\0" in prefix:
            raise ActionError(f"{action.name}: 手順 {i}: prefix で、結果フォルダの外は指定できません")


_FENCE = re.compile(r"^```ya?ml[^\n]*\n(.*?)^```", re.S | re.M)


def _yaml_source(text: str) -> str:
    """素の YAML か、Markdown（llmstxt.org 形式）の ```yaml ブロックから actions を取り出す。"""
    blocks = [b for b in _FENCE.findall(text) if "actions:" in b]
    return blocks[0] if blocks else text


def parse(text: str) -> list[Action]:
    try:
        data = yaml.safe_load(_yaml_source(text)) or {}
    except yaml.YAMLError as e:
        raise ActionError(f"YAML として読めません: {e}") from e
    items = data.get("actions") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ActionError("llms.txt に actions: のリストがありません")
    actions = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not item.get("name"):
            raise ActionError(f"name のないアクションがあります: {item!r}")
        name = str(item["name"])
        if name in seen:
            raise ActionError(f"アクション名が重複しています: {name}")
        seen.add(name)
        kind = ALIASES.get(item.get("type"), item.get("type"))
        if kind not in TYPES:
            raise ActionError(f"{name}: type は {', '.join(TYPES)} のどれかです（{item.get('type')!r}）")
        params = [
            Param(
                name=str(p["name"]),
                required=bool(p.get("required", False)),
                description=str(p.get("description", "")),
                default=None if p.get("default") is None else str(p["default"]),
            )
            for p in item.get("params") or []
        ]
        actions.append(Action(name, kind, str(item.get("description", "")), params, item))
    return actions


def load(path: str | Path) -> list[Action]:
    actions = parse(Path(path).read_text(encoding="utf-8"))
    root = Path(path).resolve().parent
    for a in actions:
        a.root = root
    return actions


def find(actions: list[Action], name: str) -> Action:
    for a in actions:
        if a.name == name:
            return a
    raise ActionError(f"アクション '{name}' がありません（bykilt list で一覧を確認）")


def fill(value: Any, params: dict[str, str], extra: dict[str, str] | None = None) -> Any:
    """${params.x} / ${params.x|既定値} / ${script_path} などを埋め込む。"""
    if isinstance(value, dict):
        return {k: fill(v, params, extra) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, params, extra) for v in value]
    if not isinstance(value, str):
        return value
    extra = extra or {}

    def sub(m: re.Match[str]) -> str:
        key, default = m.group(1), m.group(2)
        if key.startswith("params."):
            got = params.get(key[len("params."):])
        else:
            got = extra.get(key)
        if got is None or got == "":
            if default is not None:
                return default
            if got is None:
                return m.group(0)
        return str(got)

    return _PLACEHOLDER.sub(sub, value)
