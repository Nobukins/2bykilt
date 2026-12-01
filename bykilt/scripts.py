"""script / git-script を子プロセスとして動かす。"""

from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
import sys
from pathlib import Path

from bykilt.actions import GIT_SCRIPT, Action, ActionError, fill

CACHE = Path(os.environ.get("BYKILT_CACHE", Path.home() / ".cache" / "bykilt"))


def run_script(action: Action, params: dict[str, str], run_dir: Path, headless: bool, root: Path) -> list[str]:
    raw = action.raw
    command = raw.get("command")
    if not command:
        raise ActionError(f"{action.name}: command がありません")
    cwd = root
    extra = {"template": str(raw.get("template", "")), "script": str(raw.get("script", ""))}
    if action.type == GIT_SCRIPT:
        cwd = checkout(str(raw["git"]), str(raw.get("version", "main")))
        extra["script_path"] = str(raw.get("script_path", ""))
    # 先に分割してから埋め込むので、空白を含む値も1つの引数のまま渡る
    argv = [fill(tok, params, extra) for tok in shlex.split(command)]
    if argv and argv[0] in ("python", "python3"):
        argv[0] = sys.executable
    env = dict(os.environ)
    env.update(
        RECORDING_PATH=str(run_dir),
        BYKILT_RUN_DIR=str(run_dir),
        BYKILT_HEADLESS="1" if headless else "0",
        BYKILT_BROWSER_TYPE="chromium",
    )
    log = run_dir / "output.log"
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(
            argv, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT, timeout=raw.get("timeout") or None
        )
    if proc.returncode != 0:
        tail = log.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise ActionError(f"{action.name}: 終了コード {proc.returncode}\n{tail}")
    return [str(log)]


def checkout(url: str, version: str) -> Path:
    if not url.startswith("https://"):
        raise ActionError(f"git は https:// の URL だけ使えます: {url}")
    dest = CACHE / "git" / hashlib.sha1(f"{url}@{version}".encode()).hexdigest()[:16]
    if (dest / ".git").exists():
        subprocess.run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", version], check=True)
        subprocess.run(["git", "-C", str(dest), "checkout", "-q", "FETCH_HEAD"], check=True)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", version, url, str(dest)], check=True)
    return dest
