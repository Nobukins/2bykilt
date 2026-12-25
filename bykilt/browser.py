"""browser-control の flow を素の Playwright（Chromium）で動かす。"""

from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

from bykilt.actions import Action, ActionError, fill

DEFAULT_TIMEOUT = 30.0  # 秒。手順に timeout がないときの待ち時間


def launch_options(headless: bool, slowmo: int = 0) -> dict[str, Any]:
    opts: dict[str, Any] = {"headless": headless, "slow_mo": slowmo}
    exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if exe:
        opts["executable_path"] = exe
    return opts


def run_flow(action: Action, params: dict[str, str], run_dir: Path, headless: bool, record_video: bool) -> list[str]:
    from playwright.sync_api import sync_playwright

    steps = fill(action.flow, params)
    if not steps:
        raise ActionError(f"{action.name}: flow が空です")
    timeouts = [_timeout_ms(action.name, i, step) for i, step in enumerate(steps, 1)]
    outputs: list[str] = []
    slowmo = int(action.raw.get("slowmo") or 0)
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_options(headless, slowmo))
        context, page, skipped = _open_page(browser, run_dir, record_video)
        if skipped:
            outputs.append(skipped)
        try:
            for i, step in enumerate(steps, 1):
                page.set_default_timeout(timeouts[i - 1])
                try:
                    out = _step(page, step, i, run_dir)
                except Exception as e:
                    raise ActionError(_failure(page, action.name, step, i, run_dir, e)) from e
                if out:
                    outputs.append(out)
        finally:
            video = page.video
            context.close()
            browser.close()
            if video:
                recorded = Path(video.path())
                if recorded.exists():
                    outputs.append(str(recorded.replace(run_dir / "recording.webm")))
                else:
                    outputs.append(_skipped(run_dir, "録画のファイルが作られませんでした。操作は実行しています。\n"))
    return outputs


def _timeout_ms(name: str, index: int, step: dict[str, Any]) -> float:
    """手順の timeout（秒）をミリ秒にする。書き間違いはブラウザを開く前に知らせる。"""
    value = step.get("timeout")
    if value is None:
        return DEFAULT_TIMEOUT * 1000
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        seconds = 0.0
    if not (math.isfinite(seconds) and seconds > 0):
        raise ActionError(f"{name}: 手順 {index} の timeout は0より大きい秒数で書いてください（{value!r}）")
    return seconds * 1000


def _open_page(browser: Any, run_dir: Path, record_video: bool) -> tuple[Any, Any, str | None]:
    """ページを開く。ffmpeg がなければ録画をやめ、その旨を書いたファイルのパスも返す。"""
    from playwright.sync_api import Error

    skipped = None
    if record_video:
        context = browser.new_context(record_video_dir=str(run_dir))
        try:
            return context, context.new_page(), None
        except Error as e:
            if "ffmpeg" not in str(e):
                raise
            context.close()
        skipped = _skipped(
            run_dir,
            "ffmpeg がないため、録画なしで実行しました。\n"
            "録画するには python -m playwright install ffmpeg を実行してください。\n",
        )
    context = browser.new_context()
    return context, context.new_page(), skipped


def _skipped(run_dir: Path, reason: str) -> str:
    note = run_dir / "recording-skipped.log"
    note.write_text(reason, encoding="utf-8")
    return str(note)


def _failure(page: Any, name: str, step: dict[str, Any], index: int, run_dir: Path, error: Exception) -> str:
    """止まったときの画面を保存し、どの手順がなぜ止まったかを文にする。"""
    lines = [f"{name}: 手順 {index}（{step.get('action')}）で止まりました"]
    for key, label in (("selector", "セレクタ"), ("selectors", "セレクタ"), ("wait_for", "待った要素"), ("url", "URL")):
        if step.get(key):
            lines.append(f"{label}: {step[key]}")
    # Playwright のログには入力した値が出るので伏せる
    reason = re.sub(r'fill\(".*"\)', 'fill("***")', str(error)).strip()
    lines.append(f"原因: {type(error).__name__}: {reason[:1000]}")
    lines += _save_screen(page, run_dir / f"failure-{index:02d}")
    return "\n".join(lines)


def _save_screen(page: Any, base: Path) -> list[str]:
    from playwright.sync_api import Error, TimeoutError

    png, source = base.with_suffix(".png"), base.with_suffix(".html")
    lines = []
    try:
        page.screenshot(path=str(png), timeout=5000)
        lines.append(f"画面の写真: {png}")
    except (Error, OSError) as e:
        lines.append(f"画面の写真は保存できませんでした: {str(e).splitlines()[0]}")
        if isinstance(e, TimeoutError):  # 応答しないページでは content() が戻ってこない
            return lines
    try:
        source.write_text(page.content(), encoding="utf-8")
        lines.append(f"HTML: {source}")
    except (Error, OSError) as e:
        lines.append(f"HTML は保存できませんでした: {str(e).splitlines()[0]}")
    return lines


def _step(page: Any, step: dict[str, Any], index: int, run_dir: Path) -> str | None:
    kind = step.get("action")
    selector = step.get("selector")
    if kind == "command":
        page.goto(step["url"], wait_until=step.get("wait_until", "load"))
        if step.get("wait_for"):
            page.wait_for_selector(step["wait_for"])
    elif kind == "click":
        page.click(selector)
        if step.get("wait_for_navigation"):
            page.wait_for_load_state()
    elif kind == "fill_form":
        page.fill(selector, str(step.get("value", "")))
    elif kind == "keyboard_press":
        key = step.get("key") or selector
        page.keyboard.press(key)
    elif kind == "wait_for":
        page.wait_for_selector(selector)
    elif kind == "wait_for_navigation":
        page.wait_for_load_state()
    elif kind == "scroll_to_bottom":
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    elif kind == "screenshot":
        name = f"{step.get('prefix') or 'screenshot'}-{index:02d}.png"
        path = run_dir / name
        page.screenshot(path=str(path), full_page=bool(step.get("full_page", False)))
        return str(path)
    elif kind in ("extract_content", "extract_text"):
        return _extract(page, step, index, run_dir)
    else:
        raise ActionError(f"知らない flow の action です: {kind!r}")
    return None


def _extract(page: Any, step: dict[str, Any], index: int, run_dir: Path) -> str:
    specs = step.get("selectors") or [step.get("selector")]
    results = []
    for spec in specs:
        if isinstance(spec, str):
            spec = {"selector": spec}
        fields = spec.get("fields") or ["text"]
        items = []
        for el in page.query_selector_all(spec["selector"]):
            item = {}
            if "text" in fields:
                item["text"] = el.inner_text().strip()
            if "html" in fields:
                item["html"] = el.inner_html()
            items.append(item)
        results.append({"selector": spec["selector"], "label": spec.get("label"), "items": items})
    path = run_dir / f"extract-{index:02d}.json"
    path.write_text(json.dumps({"url": page.url, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)
