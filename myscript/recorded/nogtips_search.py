# bykilt record https://nogtips.wordpress.com/ --name nogtips-recorded で記録したものの例。
# codegen の出力に、bykilt から動かしたときの headless と録画の設定が足してある。
# 引数: 検索語（省略時は「業務効率化」）
import os
import sys

from playwright.sync_api import Playwright, sync_playwright


def run(playwright: Playwright) -> None:
    query = sys.argv[1] if len(sys.argv) > 1 else "業務効率化"
    browser = playwright.chromium.launch(headless=os.environ.get("BYKILT_HEADLESS") == "1")
    context = browser.new_context(record_video_dir=os.environ.get("BYKILT_RUN_DIR"))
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
