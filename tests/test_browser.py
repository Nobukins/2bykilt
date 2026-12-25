import time

import pytest

from bykilt.actions import Action, ActionError
from bykilt.browser import run_flow

pytest.importorskip("playwright")

PAGE = "<!doctype html><meta charset=utf-8><h1>受付</h1><input id=q disabled><button id=go>go</button>"


@pytest.fixture
def url(tmp_path):
    page = tmp_path / "page.html"
    page.write_text(PAGE, encoding="utf-8")
    return page.as_uri()


@pytest.fixture
def run_dir(tmp_path):
    path = tmp_path / "run"
    path.mkdir()
    return path


def _run(steps, run_dir, record_video=False):
    action = Action("demo", "browser-control", raw={"flow": steps})
    return run_flow(action, {}, run_dir, True, record_video)


def test_failure_keeps_screen_and_names_the_step(url, run_dir):
    started = time.monotonic()
    with pytest.raises(ActionError) as e:
        _run([{"action": "command", "url": url}, {"action": "click", "selector": "#nope", "timeout": 0.5}], run_dir)
    assert time.monotonic() - started < 20  # 既定の30秒を待たない
    png, source = run_dir / "failure-02.png", run_dir / "failure-02.html"
    for part in ("手順 2", "click", "#nope", "500ms", str(png), str(source)):
        assert part in str(e.value)
    assert png.read_bytes().startswith(b"\x89PNG")
    assert "受付" in source.read_text(encoding="utf-8")


def test_timeout_applies_to_its_own_step_only(url, run_dir):
    late = "data:text/html,<script>setTimeout(()=>document.body.append(document.createElement('p')),1500)</script><b>x</b>"
    steps = [
        {"action": "command", "url": url},
        {"action": "wait_for", "selector": "#go", "timeout": "1"},
        {"action": "command", "url": late},
        {"action": "wait_for", "selector": "body:has(p)"},
    ]
    assert _run(steps, run_dir) == []


def test_command_wait_for_uses_timeout(url, run_dir):
    with pytest.raises(ActionError, match="待った要素: #nope"):
        _run([{"action": "command", "url": url, "wait_for": "#nope", "timeout": 0.5}], run_dir)


def test_failure_does_not_show_typed_value(url, run_dir):
    with pytest.raises(ActionError) as e:
        _run(
            [
                {"action": "command", "url": url},
                {"action": "fill_form", "selector": "#q", "value": 'himitsu"1', "timeout": 0.5},
            ],
            run_dir,
        )
    assert "手順 2" in str(e.value)
    assert "himitsu" not in str(e.value)


@pytest.mark.parametrize("value", [0, -1, "abc", "nan", [1]])
def test_bad_timeout_is_rejected(run_dir, value):
    with pytest.raises(ActionError, match="手順 1 の timeout"):
        _run([{"action": "scroll_to_bottom", "timeout": value}], run_dir)


def test_without_ffmpeg_runs_without_video(url, run_dir, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    from bykilt.browser import launch_options

    with sync_playwright() as p:
        exe = launch_options(True).get("executable_path") or p.chromium.executable_path
    # Chromium はそのまま、ffmpeg だけが見つからない状態にする
    monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", exe)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "empty"))
    note, shot = _run([{"action": "command", "url": url}, {"action": "screenshot"}], run_dir, record_video=True)
    assert note == str(run_dir / "recording-skipped.log")
    assert "ffmpeg" in (run_dir / "recording-skipped.log").read_text(encoding="utf-8")
    assert shot.endswith("screenshot-02.png")
    assert not list(run_dir.glob("*.webm"))


def test_recording_has_short_name(url, run_dir):
    outputs = _run([{"action": "command", "url": url}], run_dir, record_video=True)
    if outputs == [str(run_dir / "recording-skipped.log")]:
        pytest.skip("録画できない環境")
    assert outputs == [str(run_dir / "recording.webm")]
    assert [p.name for p in run_dir.iterdir()] == ["recording.webm"]
