"""テスト、画面の起動、1操作の実行を通して行い、証拠を artifacts/verify/<時刻>/ に残す。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
WORD = "確認テスト"

PAGE = """<!doctype html><html lang=ja><meta charset=utf-8><title>練習用</title>
<h1>練習用の受付</h1><input id=q><button id=go>検索</button><p id=answer hidden></p>
<script>go.onclick = () => { answer.textContent = '受付: ' + q.value; answer.hidden = false }</script>
"""

ACTIONS = """actions:
  - name: verify-demo
    type: browser-control
    description: 練習用のページで検索する
    effect: read
    params:
      - name: query
        required: true
    flow:
      - action: command
        url: "http://127.0.0.1:%d/page.html"
      - action: fill_form
        selector: "#q"
        value: "${params.query}"
      - action: click
        selector: "#go"
      - action: wait_for
        selector: "#answer"
      - action: screenshot
        prefix: verify
      - action: extract_content
        selectors: ["#answer"]
"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def run_tests(out: Path) -> str:
    log = out / "tests.log"
    with log.open("wb") as f:
        code = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider"], cwd=REPO, stdout=f, stderr=subprocess.STDOUT).returncode
    lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    summary = lines[-1].strip("= ") if lines else "出力なし"
    if code:
        raise RuntimeError(f"{summary}（{log} を見る）")
    return summary


def run_from_ui(out: Path) -> str:
    """bykilt ui を起動し、使う人と同じように値を入れて「実行」を押す。"""
    from playwright.sync_api import sync_playwright

    site = out / "site"
    site.mkdir()
    (site / "page.html").write_text(PAGE, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(site)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    llms = out / "llms.txt"
    llms.write_text(ACTIONS % server.server_address[1], encoding="utf-8")

    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    cmd = [sys.executable, "-m", "bykilt", "--llms", str(llms), "--artifacts", str(out / "artifacts"), "ui", "--port", "0", "--no-open"]
    ui = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
    try:
        first = ui.stdout.readline()
        found = re.search(r"http://\S+", first)
        if not found:
            raise RuntimeError(f"画面が起動しない: {first}{ui.stdout.read()}")
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None)
            page = browser.new_page()
            page.goto(found.group())
            page.fill("[name=query]", WORD)
            page.screenshot(path=out / "ui-index.png", full_page=True)
            page.click("button:has-text('実行')")
            page.wait_for_selector("h1 .ok, h1 .ng", timeout=120_000)
            page.screenshot(path=out / "ui-result.png", full_page=True)
            browser.close()
    finally:
        ui.terminate()
        ui.wait()
        server.shutdown()

    results = list((out / "artifacts" / "runs").glob("*/result.json"))
    if len(results) != 1:
        raise RuntimeError(f"result.json が {len(results)} 件ある（1件のはず）")
    result = json.loads(results[0].read_text(encoding="utf-8"))
    if not result["ok"]:
        raise RuntimeError(result["error"])
    texts = [p.read_text(encoding="utf-8") for p in results[0].parent.glob("*.json") if p != results[0]]
    if not any(f"受付: {WORD}" in t for t in texts):
        raise RuntimeError("取り出した内容に、入れた値が出てこない")
    if not list(results[0].parent.glob("verify*.png")):
        raise RuntimeError("操作中の画面の写真がない")
    return f"{result['seconds']} 秒、出力 {len(result['outputs'])} 件"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    out = REPO / "artifacts" / "verify" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    commit = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    lines, ok = [f"# 確認の結果（{commit}）", ""], True
    for name, step in (("テスト", run_tests), ("画面から1操作を実行", run_from_ui)):
        print(f"{name} …", flush=True)
        try:
            line = f"- 成功: {name}（{step(out)}）"
        except Exception as e:  # 片方が失敗しても、もう片方の結果と証拠を残す
            ok, line = False, f"- 失敗: {name}: {type(e).__name__}: {e}"
        print(line, flush=True)
        lines.append(line)
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"証拠: {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
