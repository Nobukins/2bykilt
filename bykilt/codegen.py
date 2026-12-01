"""Playwright codegen で操作を記録し、script アクションとして llms.txt に足す。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from bykilt.actions import ActionError, find, load

# codegen の出力を、bykilt から動かしたときに headless と録画が効くように直す
_REWRITES = [
    ("launch(headless=False)", 'launch(headless=os.environ.get("BYKILT_HEADLESS") == "1")'),
    ("context = browser.new_context()", 'context = browser.new_context(record_video_dir=os.environ.get("BYKILT_RUN_DIR"))'),
]


def record(url: str, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "playwright", "codegen", "--target", "python", "-o", str(out), url]
    proc = subprocess.run(cmd)
    if proc.returncode != 0 or not out.exists():
        raise ActionError("codegen が記録を保存しませんでした（ブラウザを閉じると保存されます）")


def adapt(script: Path) -> None:
    text = script.read_text(encoding="utf-8")
    for old, new in _REWRITES:
        text = text.replace(old, new)
    if "import os" not in text:
        text = "import os\n" + text
    script.write_text(text, encoding="utf-8")


def add_action(llms: Path, name: str, script: Path, url: str, root: Path) -> None:
    if llms.exists():
        try:
            find(load(llms), name)
        except ActionError:
            pass
        else:
            raise ActionError(f"アクション '{name}' はもうあります")
    rel = script.resolve().relative_to(root.resolve()) if script.resolve().is_relative_to(root.resolve()) else script
    block = (
        f"\n  - name: {name}\n"
        f"    type: script\n"
        f'    description: "codegen で記録 ({url})"\n'
        f"    command: python {rel.as_posix()}\n"
    )
    text = llms.read_text(encoding="utf-8") if llms.exists() else "actions:\n"
    if "```" in text:
        raise ActionError("Markdown 形式の llms.txt には自動で追記できません。手で足してください:\n" + block)
    llms.write_text(text.rstrip("\n") + "\n" + block, encoding="utf-8")
