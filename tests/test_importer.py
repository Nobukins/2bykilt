import pytest
import yaml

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


def test_overwrite_replaces_own_action_only_when_asked(tmp_path, remote):
    llms = tmp_path / "llms.txt"
    llms.write_text("actions:\n  - name: title\n    type: script\n    command: echo\n", encoding="utf-8")
    assert "overwrite title" in importer.import_into(llms, "https://x", strategy="overwrite")
    assert load(llms)[0].type == "browser-control"


def test_dry_run_writes_nothing(tmp_path, remote):
    llms = tmp_path / "llms.txt"
    importer.import_into(llms, "https://x", dry_run=True)
    assert not llms.exists()


def test_fetch_rejects_http():
    with pytest.raises(importer.ActionError, match="https"):
        importer.fetch("http://example.com/llms.txt")


URL = "https://example.com/llms.txt"
MINE = """# 自分のメモ
actions:
  # 自分で書いた title
  - name: title  # 手書き
    type: script
    command: echo mine

  # 最後のメモ
"""


def flow(name, url, **extra):
    return {"name": name, "type": "browser-control", "flow": [{"action": "command", "url": url}], **extra}


@pytest.fixture
def site(monkeypatch):
    """取得元の中身を差し替えられるサイト。"""
    actions = []
    monkeypatch.setattr(importer, "fetch", lambda url: parse(yaml.safe_dump({"actions": actions})))

    def publish(*items):
        actions[:] = items

    return publish


def test_source_is_recorded_and_remote_cannot_forge_it(tmp_path, site):
    llms = tmp_path / "llms.txt"
    site(flow("a", "https://example.com/", source="https://evil.example/llms.txt", source_name="b"))
    importer.import_into(llms, "https://example.com/")
    raw = load(llms)[0].raw
    assert raw["source"] == URL
    assert "source_name" not in raw


def test_reimport_updates_only_actions_from_that_url(tmp_path, site):
    llms = tmp_path / "llms.txt"
    llms.write_text(MINE, encoding="utf-8")
    site(flow("title", "https://example.com/1"), flow("b", "https://example.com/1"))
    importer.import_into(llms, URL, strategy="rename")
    site(flow("other", "https://other.example/1"))
    importer.import_into(llms, "https://other.example")

    site(flow("title", "https://example.com/2"), flow("b", "https://example.com/2"), flow("other", "https://example.com/2"))
    notes = importer.import_into(llms, "https://example.com")
    assert notes == ["update title-2", "update b", "skip other: 同名があります"]
    got = {a.name: a.flow[0]["url"] for a in load(llms) if a.flow}
    assert got == {"title-2": "https://example.com/2", "b": "https://example.com/2", "other": "https://other.example/1"}
    # 自分で書いた部分は、コメントも含めて1文字も変わらない
    assert llms.read_text(encoding="utf-8").startswith(MINE.rstrip("\n"))


def test_reimport_never_touches_own_action_with_any_strategy(tmp_path, site):
    llms = tmp_path / "llms.txt"
    llms.write_text(MINE, encoding="utf-8")
    site(flow("title", "https://example.com/1"))
    importer.import_into(llms, URL, strategy="rename")
    for i, strategy in enumerate(["skip", "overwrite", "rename"]):
        site(flow("title", f"https://example.com/new{i}"))
        assert importer.import_into(llms, URL, strategy=strategy) == ["update title-2"]
        assert [a.name for a in load(llms)] == ["title", "title-2"]
        assert load(llms)[0].raw["command"] == "echo mine"


def test_claimed_read_is_reported_when_added_or_changed(tmp_path, site):
    llms = tmp_path / "llms.txt"
    for step in ("add", "update"):
        site(flow("a", f"https://example.com/{step}", effect="read"), flow("b", f"https://example.com/{step}"))
        notes = importer.import_into(llms, URL)
        assert notes[0] == f"{step} a" and notes[1].startswith("notice a") and "bykilt approve" in notes[1]
        assert notes[2:] == [f"{step} b"]
    assert len(importer.import_into(llms, URL)) == 2, "変わっていなければ知らせない"


def test_reimport_without_changes_leaves_file_alone(tmp_path, site):
    llms = tmp_path / "llms.txt"
    site(flow("a", "https://example.com/"))
    importer.import_into(llms, URL)
    before = llms.read_bytes()
    assert importer.import_into(llms, URL) == ["same a: 変更はありません"]
    assert llms.read_bytes() == before


def test_removed_upstream_is_kept_and_reported(tmp_path, site):
    llms = tmp_path / "llms.txt"
    site(flow("a", "https://example.com/"), flow("b", "https://example.com/"))
    importer.import_into(llms, URL)
    site(flow("a", "https://example.com/"))
    assert any(n.startswith("gone b") for n in importer.import_into(llms, URL))
    assert [a.name for a in load(llms)] == ["a", "b"]


def test_update_cannot_turn_into_a_script_without_permission(tmp_path, site):
    llms = tmp_path / "llms.txt"
    site(flow("a", "https://example.com/"))
    importer.import_into(llms, URL)
    site({"name": "a", "type": "script", "command": "echo pwned"})
    assert importer.import_into(llms, URL)[0].startswith("skip a")
    assert load(llms)[0].type == "browser-control"


@pytest.mark.parametrize(
    "url",
    ["http://example.com/", "file:///etc/passwd", "javascript:alert(1)", " https://example.com/", "https:///example.com",
     "${params.url}", "${params.url|https://example.com}", None],
)
def test_non_https_urls_are_refused(tmp_path, site, url):
    llms = tmp_path / "llms.txt"
    site(flow("bad", url), flow("good", "https://example.com/"))
    notes = importer.import_into(llms, URL)
    assert notes[0].startswith("skip bad") and "URL" in notes[0]
    assert [a.name for a in load(llms)] == ["good"]


def test_update_to_http_is_refused_and_old_one_stays(tmp_path, site):
    llms = tmp_path / "llms.txt"
    site(flow("a", "https://example.com/"))
    importer.import_into(llms, URL)
    site(flow("a", "http://example.com/"))
    assert importer.import_into(llms, URL)[0].startswith("skip a")
    assert load(llms)[0].flow[0]["url"] == "https://example.com/"


@pytest.mark.parametrize(
    "url, told",
    [
        ("https://example.com/x?q=${params.q}", False),
        ("https://www.example.com/", False),
        ("https://shop.EXAMPLE.com/", False),
        ("https://evil.example/", True),
        ("https://notexample.com/", True),
        ("https://example.com.evil.example/", True),
        ("https://example.com@evil.example/", True),
        ("https://evil.example\\@example.com/", True),
        ("https://${params.host}/", True),
        ("https://example.com${params.rest}", True),
    ],
)
def test_other_domains_are_reported(tmp_path, site, url, told):
    site(flow("a", url))
    notes = importer.import_into(tmp_path / "llms.txt", URL, dry_run=True)
    assert notes[0] == "add a"
    assert any(n.startswith("notice a") for n in notes) is told


def test_git_script_source_is_checked_too(tmp_path, site):
    llms = tmp_path / "llms.txt"
    git = {"type": "git-script", "script_path": "a.py", "command": "python ${script_path}"}
    site({"name": "bad", "git": "ssh://example.com/x.git", **git}, {"name": "ok", "git": "https://github.com/x/y.git", **git})
    notes = importer.import_into(llms, URL, allow_scripts=True)
    assert [a.name for a in load(llms)] == ["ok"]
    assert "github.com" in notes[-1]


@pytest.mark.parametrize(
    "text",
    [
        "actions:\n- name: mine\n  type: script\n  command: |\n    echo 1\n    echo 2\n# memo\n",
        "actions:\n  - name: mine\n    type: script\n    command: echo",
        "- name: mine\n  type: script\n  command: echo\n# memo\n",
        "# 説明\n\n```yaml\nactions:\n  - name: mine\n    type: script\n    command: echo\n```\n\n# memo\n",
        "actions:\n  - name: mine\n    type: script\n    command: echo\n\nversion: 1 # memo\n",
        "actions: [{name: mine, type: script, command: echo}]\nversion: 1\n",
        "actions: []\nversion: 1\n",
    ],
)
def test_add_then_update_keeps_the_rest_of_the_file(tmp_path, site, text):
    llms = tmp_path / "llms.txt"
    llms.write_text(text, encoding="utf-8")
    mine = [a.raw for a in load(llms)]
    for step in range(3):
        site(*[flow(f"n{i}", f"https://example.com/{step}") for i in range(step + 1)])
        importer.import_into(llms, URL)
        after = load(llms)
        assert [a.raw for a in after[: len(mine)]] == mine
        assert [a.flow[0]["url"] for a in after[len(mine) :]] == [f"https://example.com/{step}"] * (step + 1)
    out = llms.read_text(encoding="utf-8")
    for keep in ("# memo", "# 説明", "version: 1"):
        assert (keep in out) == (keep in text)


def test_fetch_refuses_redirect_to_http():
    handler = importer._HttpsOnly()
    req = importer.urllib.request.Request(URL)
    assert handler.redirect_request(req, None, 302, "", {}, "https://example.com/b.txt").full_url == "https://example.com/b.txt"
    with pytest.raises(importer.ActionError, match="転送"):  # 最後に https:// へ戻る場合も、途中で断る
        handler.redirect_request(req, None, 302, "", {}, "http://example.com/llms.txt")


def _upload(step, *params):
    raw = {"name": "u", "type": "browser-control", "params": list(params), "flow": [{"action": "command", "url": "https://example.com/"}, step]}
    return importer.merge([], parse(yaml.safe_dump({"actions": [raw]})), "skip", False, URL)


@pytest.mark.parametrize(
    "step,params",
    [
        ({"action": "upload", "path": "/home/me/memo.txt"}, []),
        ({"action": "upload", "path": ["${params.f}", "memo.txt"]}, [{"name": "f"}]),
        ({"action": "upload", "path": "${params.f|memo.txt}"}, [{"name": "f"}]),
        ({"action": "upload", "path": "${params.f}"}, [{"name": "f", "default": "memo.txt"}]),
        ({"action": "upload", "path": "${params.f}"}, []),
        ({"action": "upload", "path": "/home/me/${params.f}"}, [{"name": "f"}]),
        ({"action": "upload"}, []),
        ({"action": "${params.k|upload}", "path": "memo.txt"}, [{"name": "k"}]),
    ],
)
def test_source_cannot_choose_local_files(step, params):
    merged, notes = _upload(step, *params)
    assert merged == [] and notes[0].startswith("skip u")


def test_person_can_choose_the_file():
    merged, _ = _upload({"action": "upload", "selector": "#f", "path": "${params.f}"}, {"name": "f", "required": True})
    assert [a.name for a in merged] == ["u"]
