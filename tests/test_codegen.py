import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bykilt.actions import ActionError, find, load
from bykilt.cli import main
from bykilt.codegen import adapt, add_action

CODEGEN = '''import re
from playwright.sync_api import Playwright, sync_playwright, expect


def run(playwright: Playwright) -> None:
    browser = playwright.chromium.launch(headless=False)
    context = browser.new_context()
    page = context.new_page()
    page.goto("https://example.com/")
{steps}
    context.close()
    browser.close()


with sync_playwright() as playwright:
    run(playwright)
'''


def _script(tmp_path: Path, *steps: str, name: str = "flow") -> Path:
    script = tmp_path / "myscript" / "recorded" / f"{name}.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(CODEGEN.replace("{steps}", "\n".join(f"    {s}" for s in steps)), encoding="utf-8")
    return script


def _record(llms: Path, script: Path, name: str = "flow") -> int:
    return main(["--llms", str(llms), "record", "https://example.com/", "--name", name, "--from-script", str(script)])


def test_record_from_existing_codegen_script(tmp_path):
    llms = tmp_path / "llms.txt"
    llms.write_text("# 手書きのコメント\nactions:\n  - name: a\n    type: script\n    command: echo a\n", encoding="utf-8")
    script = _script(tmp_path)

    assert _record(llms, script) == 0

    text = script.read_text(encoding="utf-8")
    assert 'headless=os.environ.get("BYKILT_HEADLESS") == "1"' in text
    assert 'executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None' in text
    assert "record_video_dir=bykilt_video_dir()" in text
    assert llms.read_text(encoding="utf-8").startswith("# 手書きのコメント")
    assert find(load(llms), "flow").raw["command"] == "python myscript/recorded/flow.py"
    assert _record(llms, script) == 2


def test_inputs_become_params(tmp_path):
    llms = tmp_path / "llms.txt"
    script = _script(
        tmp_path,
        'page.get_by_role("textbox", name="Full Name").fill("山田 \\"太郎\\"")',
        'page.get_by_role("textbox", name="Full Name").press("Enter")',
        'page.get_by_label("検索語").fill("業務効率化: 100% # 1")',
        'page.locator("input[name=\\"q\\"]").fill("2026")',
        'page.locator("#main > #search-2 > input").fill("一行目\\n二行目")',
        'page.get_by_label("Month").select_option("12")',
        'page.get_by_label("JSON").fill("{}")',
        'page.get_by_label("Memo").fill("")',
    )
    assert _record(llms, script) == 0

    action = find(load(llms), "flow")
    assert {p.name: p.default for p in action.params} == {
        "full_name": '山田 "太郎"',
        "input": "業務効率化: 100% # 1",
        "q": "2026",
        "search_2": "一行目\n二行目",
        "month": "12",
        "input_json": "{}",  # --json は bykilt run の引数なので避ける
    }
    assert {p.name: p.description for p in action.params}["input"] == "検索語"
    assert not any(p.required for p in action.params)
    text = script.read_text(encoding="utf-8")
    assert 'page.get_by_label("検索語").fill(bykilt_values["input"])' in text
    assert '.press("Enter")' in text and '.fill("")' in text


@pytest.mark.parametrize(
    "locator",
    [
        'get_by_label("Password")',
        'get_by_role("textbox", name="パスワード")',
        'get_by_placeholder("暗証番号")',
        'locator("input[type=\\"password\\"]")',
        'locator("#user_pass")',
        'locator("div").filter(has_text=re.compile(r"^Password$")).get_by_role("textbox")',
    ],
)
def test_password_is_removed(tmp_path, capsys, locator):
    llms = tmp_path / "llms.txt"
    script = _script(tmp_path, f'page.{locator}.fill("dummy-pw-1")', 'page.get_by_label("Again").fill("dummy-pw-1")', name="my-login")
    assert _record(llms, script) == 0

    text = script.read_text(encoding="utf-8")
    assert "dummy-pw-1" not in text + llms.read_text(encoding="utf-8")
    action = find(load(llms), "flow")
    assert action.params == []
    assert "BYKILT_MY_LOGIN_" in action.description
    assert "BYKILT_MY_LOGIN_" in capsys.readouterr().out

    env = {k: v for k, v in os.environ.items() if not k.startswith("BYKILT_")}
    proc = subprocess.run([sys.executable, str(script)], env=env, capture_output=True)
    assert proc.returncode == 1  # 値がなければ、ブラウザを開く前に止まる
    assert b"BYKILT_MY_LOGIN_" in proc.stderr and b"Traceback" not in proc.stderr


def test_password_left_elsewhere_is_reported_without_its_value(tmp_path, capsys):
    script = _script(tmp_path, 'page.get_by_label("Password").fill("dummy-pw-1")', 'page.goto("https://example.com/?p=dummy-pw-1")')
    adapt(script)
    err = capsys.readouterr().err
    assert "行目" in err and "dummy-pw-1" not in err


def test_similar_words_are_not_secrets(tmp_path):
    script = _script(tmp_path, 'page.get_by_label("Passport").fill("TK1")', 'page.get_by_label("Shipping").fill("東京")')
    adapt(script)
    assert "BYKILT_SECRETS = {}" in script.read_text(encoding="utf-8")


def test_env_names_differ_for_japanese_scripts(tmp_path):
    step = 'page.get_by_label("Password").fill("dummy-pw-1")'
    names = []
    for name in ("経費", "勤怠"):
        script = _script(tmp_path, step, name=name)
        adapt(script)
        add_action(tmp_path / "llms.txt", name, script, "https://example.com/", tmp_path)
        names.append(find(load(tmp_path / "llms.txt"), name).description)
    assert names[0] != names[1]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('launch(channel="chrome", headless=False)', 'launch(channel="chrome", headless=os.environ.get("BYKILT_HEADLESS") == "1")'),
        ("launch()", 'launch(headless=os.environ.get("BYKILT_HEADLESS") == "1")'),
        ('launch(\n        slow_mo=50,\n    )', 'launch(headless=os.environ.get("BYKILT_HEADLESS") == "1", \n        slow_mo=50,\n    )'),
        (
            'new_context(**playwright.devices["iPhone 13"], locale="ja-JP")',
            'new_context(record_video_dir=bykilt_video_dir(), **playwright.devices["iPhone 13"], locale="ja-JP")',
        ),
        ('new_context(record_video_dir="videos/")', 'new_context(record_video_dir=bykilt_video_dir(\'videos/\'))'),
        (
            'launch_persistent_context("日本語", headless=False)',
            'launch_persistent_context("日本語", record_video_dir=bykilt_video_dir(), headless=os.environ.get("BYKILT_HEADLESS") == "1")',
        ),
        # 使うブラウザの指定は Chromium にだけ効かせる
        (
            "chromium.launch(headless=HEADLESS)",
            'chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, headless=HEADLESS)',
        ),
        (
            'chromium.launch(headless=HEADLESS, executable_path="C:/chrome.exe")',
            "chromium.launch(headless=HEADLESS, executable_path=os.environ.get(\"PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH\") or 'C:/chrome.exe')",
        ),
        # 引数の数にかかわらず、足した引数の間にカンマが入る
        (
            'chromium.launch()',
            'chromium.launch(headless=os.environ.get("BYKILT_HEADLESS") == "1", executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None)',
        ),
        (
            'chromium.launch(headless=False)',
            'chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, headless=os.environ.get("BYKILT_HEADLESS") == "1")',
        ),
        (
            'chromium.launch(slow_mo=50, args=["--mute-audio"])',
            'chromium.launch(headless=os.environ.get("BYKILT_HEADLESS") == "1", executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, slow_mo=50, args=["--mute-audio"])',
        ),
        (
            'chromium.launch(slow_mo=50, headless=False, timeout=9)',
            'chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, slow_mo=50, headless=os.environ.get("BYKILT_HEADLESS") == "1", timeout=9)',
        ),
        (
            'chromium.launch_persistent_context("d")',
            'chromium.launch_persistent_context("d", headless=os.environ.get("BYKILT_HEADLESS") == "1", executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, record_video_dir=bykilt_video_dir())',
        ),
        (
            'chromium.launch_persistent_context("d", slow_mo=50)',
            'chromium.launch_persistent_context("d", headless=os.environ.get("BYKILT_HEADLESS") == "1", executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, record_video_dir=bykilt_video_dir(), slow_mo=50)',
        ),
        ("firefox.launch(headless=False)", 'firefox.launch(headless=os.environ.get("BYKILT_HEADLESS") == "1")'),
        # 前の版の bykilt が変換したスクリプト
        ('new_context(record_video_dir=os.environ.get("BYKILT_RUN_DIR"))', "new_context(record_video_dir=bykilt_video_dir())"),
        ('new_context(record_video_dir=os.environ.get("BYKILT_RUN_DIR", "v/"))', "new_context(record_video_dir=bykilt_video_dir('v/'))"),
        # 自分で書いた式は変えない
        ("new_context(record_video_dir=folder)", "new_context(record_video_dir=folder)"),
    ],
)
def test_run_settings_survive_arguments(tmp_path, before, after):
    script = tmp_path / "s.py"
    script.write_text(f"import re\n\n\ndef run(x):\n    return x.{before}\n", encoding="utf-8")
    adapt(script)
    text = script.read_text(encoding="utf-8")
    assert text.startswith("import re\n") and text.endswith(f"\n\n\ndef run(x):\n    return x.{after}\n")
    assert ("\nimport os\n" in text) == ("os.environ" in text)
    assert ("\ndef bykilt_video_dir(" in text) == ("bykilt_video_dir" in after)
    adapt(script)
    assert script.read_text(encoding="utf-8") == text


def test_adapt_twice_keeps_params_and_adds_new_steps(tmp_path):
    script = _script(tmp_path, 'page.get_by_label("Name").fill("A")', 'page.get_by_label("Password").fill("dummy-pw-1")')
    adapt(script)
    once = script.read_text(encoding="utf-8")
    adapt(script)
    assert script.read_text(encoding="utf-8") == once

    script.write_text(once.replace("    context.close()", '    page.get_by_label("Name").fill("B")\n    context.close()'), encoding="utf-8")
    adapt(script)
    text = script.read_text(encoding="utf-8")
    assert text.count("BYKILT_PARAMS = ") == 1
    add_action(tmp_path / "llms.txt", "flow", script, "https://example.com/", tmp_path)
    assert {p.name: p.default for p in find(load(tmp_path / "llms.txt"), "flow").params} == {"name": "A", "name_2": "B"}


def test_broken_inputs_leave_files_alone(tmp_path):
    script = tmp_path / "bad.py"
    script.write_text("def (\n", encoding="utf-8")
    with pytest.raises(ActionError):
        adapt(script)
    assert script.read_text(encoding="utf-8") == "def (\n"

    llms = tmp_path / "llms.txt"
    llms.write_text("actions: []\n", encoding="utf-8")  # この書き方の後ろには足せない
    with pytest.raises(ActionError, match="手で足してください"):
        add_action(llms, "flow", _script(tmp_path), "https://example.com/", tmp_path)
    assert llms.read_text(encoding="utf-8") == "actions: []\n"


def test_adapted_script_runs_in_chromium(tmp_path, capsys, monkeypatch):
    """記録 → 変換 → 値を変えて実行、までを本物の Chromium で通す。"""
    pytest.importorskip("playwright")
    page = tmp_path / "page.html"
    page.write_text(
        '<!doctype html><meta charset="utf-8"><label>検索語<input id="q"></label>'
        '<label>Password<input id="pw" type="password"></label>'
        "<button onclick=\"document.querySelector('#out').textContent=document.querySelector('#q').value+'/'+document.querySelector('#pw').value\">go</button>"
        '<p id="out"></p>',
        encoding="utf-8",
    )
    script = _script(
        tmp_path,
        f'page.goto("{page.as_uri()}")',
        'page.get_by_label("検索語").fill("業務効率化")',
        'page.get_by_label("Password").fill("dummy-pw-1")',
        'page.get_by_role("button", name="go").click()',
        'import pathlib',
        'pathlib.Path(os.environ["BYKILT_RUN_DIR"], "got.txt").write_text(page.locator("#out").inner_text(), encoding="utf-8")',
    )
    text = script.read_text(encoding="utf-8").replace('    page.goto("https://example.com/")\n', "")
    script.write_text(text.replace("new_context()", 'new_context(locale="ja-JP")'), encoding="utf-8")
    llms = tmp_path / "llms.txt"
    assert _record(llms, script) == 0
    monkeypatch.setenv("BYKILT_FLOW_PASSWORD", "from-env")

    for i, (args, expected) in enumerate([([], "業務効率化/from-env"), (["--input", "--経費 精算"], "--経費 精算/from-env")]):
        capsys.readouterr()
        code = main(["--llms", str(llms), "--artifacts", str(tmp_path / f"a{i}"), "run", "flow", "--json", *args])
        result = json.loads(capsys.readouterr().out)
        assert code == 0, result
        run_dir = Path(result["run_dir"])
        assert (run_dir / "got.txt").read_text(encoding="utf-8") == expected
        # 引数付きの new_context でも録画される。録画を省くのは、ブラウザを指定した PC に ffmpeg がないときだけ
        skipped = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") and (run_dir / "recording-skipped.log").exists()
        assert skipped or list(run_dir.glob("*.webm"))
        assert "from-env" not in (run_dir / "result.json").read_text(encoding="utf-8")


def _save_title(tmp_path: Path) -> Path:
    page = tmp_path / "page.html"
    page.write_text("<!doctype html><title>ok</title>", encoding="utf-8")
    script = _script(
        tmp_path,
        f'page.goto("{page.as_uri()}")',
        "import pathlib",
        'pathlib.Path(os.environ["BYKILT_RUN_DIR"], "got.txt").write_text(page.title(), encoding="utf-8")',
    )
    script.write_text(script.read_text(encoding="utf-8").replace('    page.goto("https://example.com/")\n', ""), encoding="utf-8")
    return script


def test_adapted_script_uses_the_given_browser(tmp_path, capsys, monkeypatch):
    """Playwright のブラウザも ffmpeg もない PC で、指定したブラウザを使って再生する。"""
    sync_api = pytest.importorskip("playwright.sync_api")
    exe = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if not exe:
        with sync_api.sync_playwright() as p:
            exe = p.chromium.executable_path
    llms = tmp_path / "llms.txt"
    assert _record(llms, _save_title(tmp_path)) == 0
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "no-browsers"))

    def replay(name: str) -> tuple[int, dict]:
        capsys.readouterr()
        code = main(["--llms", str(llms), "--artifacts", str(tmp_path / name), "run", "flow", "--json"])
        return code, json.loads(capsys.readouterr().out)

    monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", exe)
    code, result = replay("given")
    assert code == 0, result
    run_dir = Path(result["run_dir"])
    assert (run_dir / "got.txt").read_text(encoding="utf-8") == "ok"
    assert "ffmpeg" in (run_dir / "recording-skipped.log").read_text(encoding="utf-8")
    assert not list(run_dir.glob("*.webm"))

    monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", str(tmp_path / "missing-browser"))
    code, result = replay("missing")
    assert code == 1 and "missing-browser" in result["error"]  # ほかのブラウザで代用しない

    monkeypatch.delenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    code, result = replay("unset")
    assert code == 1 and "no-browsers" in result["error"]  # いままでどおり Playwright のブラウザを探す


def test_script_converted_by_older_version_can_be_updated(tmp_path):
    script = _script(tmp_path, 'page.get_by_label("Name").fill("A")')
    adapt(script)
    new = script.read_text(encoding="utf-8")
    start = new.index("\n\ndef bykilt_video_dir(")
    old = new[:start] + new[new.index("    return None\n", start) + len("    return None\n") :]
    old = old.replace("import subprocess\nimport sys\n", "").replace("bykilt_video_dir()", 'os.environ.get("BYKILT_RUN_DIR")')
    old = old.replace('executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH") or None, ', "")
    assert "bykilt_video_dir" not in old and "EXECUTABLE" not in old
    script.write_text(old, encoding="utf-8")
    adapt(script)
    text = script.read_text(encoding="utf-8")
    assert "bykilt_video_dir()" in text and text.count("def bykilt_video_dir(") == 1
    assert "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH\") or None" in text
    assert text.count("BYKILT_PARAMS = ") == 1 and text.count("import os\n") == 1
    compile(text, str(script), "exec")
