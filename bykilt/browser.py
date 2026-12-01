"""browser-control の flow を素の Playwright（Chromium）で動かす。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from bykilt.actions import Action, ActionError, fill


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
    outputs: list[str] = []
    slowmo = int(action.raw.get("slowmo") or 0)
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_options(headless, slowmo))
        context = browser.new_context(record_video_dir=str(run_dir) if record_video else None)
        page = context.new_page()
        try:
            for i, step in enumerate(steps, 1):
                out = _step(page, step, i, run_dir)
                if out:
                    outputs.append(out)
        finally:
            video = page.video
            context.close()
            browser.close()
            if video:
                outputs.append(str(video.path()))
    return outputs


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
