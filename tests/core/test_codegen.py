from bykilt.actions import find, load
from bykilt.cli import main

CODEGEN = '''import re
from playwright.sync_api import Playwright, sync_playwright, expect


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("https://example.com/")
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)
'''


def test_record_from_existing_codegen_script(tmp_path, capsys):
    llms = tmp_path / "llms.txt"
    llms.write_text("# 手書きのコメント\nactions:\n  - name: a\n    type: script\n    command: echo a\n", encoding="utf-8")
    script = tmp_path / "myscript" / "recorded" / "flow.py"
    script.parent.mkdir(parents=True)
    script.write_text(CODEGEN, encoding="utf-8")

    assert main(["--llms", str(llms), "record", "https://example.com/", "--name", "flow", "--from-script", str(script)]) == 0

    text = script.read_text(encoding="utf-8")
    assert 'headless=os.environ.get("BYKILT_HEADLESS") == "1"' in text
    assert 'record_video_dir=os.environ.get("BYKILT_RUN_DIR")' in text
    assert llms.read_text(encoding="utf-8").startswith("# 手書きのコメント")
    assert find(load(llms), "flow").raw["command"] == "python myscript/recorded/flow.py"
    assert main(["--llms", str(llms), "record", "https://example.com/", "--name", "flow", "--from-script", str(script)]) == 2
