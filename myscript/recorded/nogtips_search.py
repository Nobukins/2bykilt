# bykilt record https://nogtips.wordpress.com/ --name nogtips-recorded で記録したものの例。
# codegen の出力に、bykilt から動かしたときの headless と録画の設定が足してある。
# 引数: 検索語（省略時は「業務効率化」）
import os
import subprocess
import sys

from playwright.sync_api import Playwright, sync_playwright


def bykilt_video_dir(default=None):
    """録画の保存先。ブラウザを指定した PC に ffmpeg がなければ None を返し、録画なしで実行する。"""
    folder = os.environ.get("BYKILT_RUN_DIR", default)
    if not folder or not os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        return folder
    command = [sys.executable, "-m", "playwright", "install", "--dry-run", "ffmpeg"]  # 場所を調べるだけ
    found = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace").stdout
    places = [line.split(":", 1)[1].strip() for line in found.splitlines() if "Install location:" in line]
    places = [place for place in places if os.path.basename(place).startswith("ffmpeg")]
    if not places or os.path.isdir(places[0]):
        return folder
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "recording-skipped.log"), "w", encoding="utf-8") as note:
        note.write("ffmpeg がないため、録画なしで実行しました。\n")
        note.write("録画するには python -m playwright install ffmpeg を実行してください。\n")
    return None


def run(playwright: Playwright) -> None:
    query = sys.argv[1] if len(sys.argv) > 1 else "業務効率化"
    browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, headless=os.environ.get("BYKILT_HEADLESS") == "1")
    context = browser.new_context(record_video_dir=bykilt_video_dir())
    page = context.new_page()
    page.goto("https://nogtips.wordpress.com/")
    page.locator("#search-2 > form > label > input").fill(query)
    page.locator("#search-2 > form > label > input").press("Enter")
    page.wait_for_load_state()
    out = os.environ.get("BYKILT_RUN_DIR", ".")
    page.screenshot(path=os.path.join(out, "result.png"), full_page=True)
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)
