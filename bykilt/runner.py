"""アクションを1回実行し、結果を run ディレクトリと dict で返す。"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from bykilt.actions import BROWSER, Action, ActionError


def run(
    action: Action,
    params: dict[str, str],
    *,
    root: Path,
    artifacts: Path,
    headless: bool = True,
    record_video: bool = True,
) -> dict[str, Any]:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = artifacts / "runs" / f"{stamp}-{re.sub(r'[^\w.-]', '_', action.name)}"
    run_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    result: dict[str, Any] = {"action": action.name, "type": action.type, "run_dir": str(run_dir)}
    try:
        values = action.resolve_params(params)
        result["params"] = values
        if action.type == BROWSER:
            from bykilt.browser import run_flow

            outputs = run_flow(action, values, run_dir, headless, record_video)
        else:
            from bykilt.scripts import run_script

            outputs = run_script(action, values, run_dir, headless, root)
        result.update(ok=True, outputs=outputs)
    except ActionError as e:
        result.update(ok=False, error=str(e))
    except Exception as e:  # ブラウザやプロセスの失敗もそのまま結果に載せる
        result.update(ok=False, error=f"{type(e).__name__}: {e}")
    result["seconds"] = round(time.monotonic() - started, 2)
    (run_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
