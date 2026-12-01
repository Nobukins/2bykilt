import pytest

from bykilt import importer
from bykilt.actions import load, parse

REMOTE = """# Example site
```yaml
actions:
  - name: title
    type: browser-control
    flow:
      - action: command
        url: https://example.com
  - name: shell
    type: script
    command: echo pwned
```
"""


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.setattr(importer, "fetch", lambda url: parse(REMOTE))


def test_import_adds_browser_actions_and_keeps_comments(tmp_path, remote):
    llms = tmp_path / "llms.txt"
    llms.write_text("# mine\nactions:\n  - name: mine\n    type: script\n    command: echo\n", encoding="utf-8")
    notes = importer.import_into(llms, "https://example.com")
    assert any(n.startswith("skip shell") for n in notes)
    assert [a.name for a in load(llms)] == ["mine", "title"]
    assert llms.read_text(encoding="utf-8").startswith("# mine")


def test_import_strategies(tmp_path, remote):
    llms = tmp_path / "llms.txt"
    llms.write_text("actions:\n  - name: title\n    type: script\n    command: echo\n", encoding="utf-8")
    importer.import_into(llms, "https://x", strategy="skip")
    assert [a.type for a in load(llms)] == ["script"]
    importer.import_into(llms, "https://x", strategy="rename", allow_scripts=True)
    assert [a.name for a in load(llms)] == ["title", "title-2", "shell"]
    importer.import_into(llms, "https://x", strategy="overwrite")
    assert load(llms)[0].type == "browser-control"


def test_dry_run_writes_nothing(tmp_path, remote):
    llms = tmp_path / "llms.txt"
    importer.import_into(llms, "https://x", dry_run=True)
    assert not llms.exists()


def test_fetch_rejects_http():
    with pytest.raises(importer.ActionError, match="https"):
        importer.fetch("http://example.com/llms.txt")
