"""アクションを1回実行し、結果を run ディレクトリと dict で返す。"""

from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from bykilt import evidence
from bykilt.actions import BROWSER, Action, ActionError


def _new_run_dir(runs: Path, name: str) -> Path:
    """実行ごとに新しいフォルダを作る。同じ秒に重なったら -2, -3 … を付ける。"""
    safe = re.sub(r"[^\w.-]", "_", name)
    base = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{safe}"
    runs.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        run_dir = runs / (base if n == 1 else f"{base}-{n}")
        try:
            run_dir.mkdir()
            return run_dir
        except FileExistsError:
            n += 1


def run(
    action: Action,
    params: dict[str, str],
    *,
    root: Path,
    artifacts: Path,
    headless: bool = True,
    record_video: bool = True,
) -> dict[str, Any]:
    run_dir = _new_run_dir(artifacts / "runs", action.name)
    started = time.monotonic()
    result: dict[str, Any] = {"action": action.name, "type": action.type, "run_dir": str(run_dir)}
    result.update(evidence.begin(action, root))
    secrets = evidence.Secrets(action, params)
    try:
        secrets.check_file_names(action)
        values = action.resolve_params(params)
        result["params"] = secrets.params(values)
        if action.type == BROWSER:
            from bykilt.browser import run_flow

            outputs = run_flow(action, values, run_dir, headless, record_video)
        else:
            from bykilt.scripts import run_script

            outputs = run_script(action, values, run_dir, headless, root, record_video)
        result.update(ok=True, outputs=outputs)
    except ActionError as e:
        result.update(ok=False, error=secrets.error(str(e)))
    except Exception as e:  # ブラウザやプロセスの失敗もそのまま結果に載せる
        result.update(ok=False, error=secrets.error(f"{type(e).__name__}: {e}"))
    except BaseException as e:  # Ctrl+C など。途中まで動いた操作も証跡に残してから止まる
        result.update(ok=False, error=f"途中で止められました（{type(e).__name__}）")
        raise
    finally:
        result["seconds"] = round(time.monotonic() - started, 2)
        evidence.finish(result, run_dir, root, secrets)
    return result
