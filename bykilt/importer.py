"""ほかのサイトの llms.txt からアクションを取り込む。"""

from __future__ import annotations

import urllib.request
from pathlib import Path

import yaml

from bykilt.actions import BROWSER, Action, ActionError, load, parse


def fetch(url: str) -> list[Action]:
    if not url.startswith("https://"):
        raise ActionError("取り込みは https:// の URL だけです")
    if not url.endswith(".txt"):
        url = url.rstrip("/") + "/llms.txt"
    req = urllib.request.Request(url, headers={"User-Agent": "2bykilt"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return parse(resp.read(1_000_000).decode("utf-8"))


def merge(local: list[Action], remote: list[Action], strategy: str, allow_scripts: bool) -> tuple[list[Action], list[str]]:
    """取り込み後のアクション一覧と、何をしたかの説明を返す。"""
    merged = list(local)
    names = {a.name for a in local}
    notes = []
    for a in remote:
        if a.type != BROWSER and not allow_scripts:
            notes.append(f"skip {a.name}: {a.type} は手元でコマンドを動かすので --allow-scripts が必要です")
            continue
        if a.name in names:
            if strategy == "skip":
                notes.append(f"skip {a.name}: 同名があります")
                continue
            if strategy == "overwrite":
                merged = [a if m.name == a.name else m for m in merged]
                notes.append(f"overwrite {a.name}")
                continue
            n = 2
            while f"{a.name}-{n}" in names:
                n += 1
            a = Action(f"{a.name}-{n}", a.type, a.description, a.params, {**a.raw, "name": f"{a.name}-{n}"})
        merged.append(a)
        names.add(a.name)
        notes.append(f"add {a.name}")
    return merged, notes


def write(llms: Path, actions: list[Action], local: list[Action]) -> None:
    text = llms.read_text(encoding="utf-8") if llms.exists() else ""
    kept = [a.raw for a in local]
    if [a.raw for a in actions[: len(local)]] == kept and "```" not in text:
        # 追加だけなら末尾に足して、手書きのコメントを残す
        new = [a.raw for a in actions[len(local) :]]
        block = yaml.safe_dump(new, allow_unicode=True, sort_keys=False)
        indented = "".join("  " + line if line.strip() else line for line in block.splitlines(True))
        base = text.rstrip("\n") if text.strip() else "actions:"
        llms.write_text(base + "\n\n" + indented, encoding="utf-8")
        return
    data = {"actions": [a.raw for a in actions]}
    llms.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def import_into(llms: Path, url: str, strategy: str = "skip", allow_scripts: bool = False, dry_run: bool = False) -> list[str]:
    local = load(llms) if llms.exists() else []
    merged, notes = merge(local, fetch(url), strategy, allow_scripts)
    if not dry_run and any(n.startswith(("add", "overwrite")) for n in notes):
        write(llms, merged, local)
    return notes
