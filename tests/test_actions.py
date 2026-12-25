import pytest

from bykilt.actions import ActionError, fill, find, parse

YAML = """
actions:
  - name: hello
    type: browser-control
    params:
      - name: query
        required: true
      - name: lang
        default: ja
    flow:
      - action: command
        url: "https://example.com/?q=${params.query}&l=${params.lang}"
  - name: old-style
    type: unlock-future
    flow: []
  - name: tmpl
    type: action_runner_template
    command: python ${template}
"""


def test_parse_and_aliases():
    actions = parse(YAML)
    assert [a.type for a in actions] == ["browser-control", "browser-control", "script"]


def test_markdown_llms_txt_with_yaml_block():
    md = "# Site\n\n> 説明\n\n```yaml\n" + YAML.strip() + "\n```\n\n## Docs\n"
    assert [a.name for a in parse(md)] == ["hello", "old-style", "tmpl"]


def test_params_defaults_and_required():
    a = find(parse(YAML), "hello")
    assert a.resolve_params({"query": "x y"}) == {"query": "x y", "lang": "ja"}
    with pytest.raises(ActionError, match="query"):
        a.resolve_params({})
    with pytest.raises(ActionError, match="未定義"):
        a.resolve_params({"query": "x", "nope": "1"})


def test_fill_placeholders():
    assert fill("${params.q}", {"q": "a"}) == "a"
    assert fill("--b ${params.b|chromium}", {}) == "--b chromium"
    assert fill(["${template}"], {}, {"template": "t.py"}) == ["t.py"]
    assert fill("${params.missing}", {}) == "${params.missing}"


@pytest.mark.parametrize(
    "text,msg",
    [
        ("actions:\n  - name: a\n    type: magic\n", "type"),
        ("actions:\n  - name: a\n    type: script\n  - name: a\n    type: script\n", "重複"),
        ("foo: 1\n", "actions"),
    ],
)
def test_parse_errors(text, msg):
    with pytest.raises(ActionError, match=msg):
        parse(text)


def test_repo_llms_txt_is_valid():
    from pathlib import Path

    from bykilt.actions import load

    assert load(Path(__file__).resolve().parents[1] / "llms.txt")


def test_load_remembers_the_folder(tmp_path):
    from bykilt.actions import load

    (tmp_path / "llms.txt").write_text(YAML, encoding="utf-8")
    assert {a.root for a in load(tmp_path / "llms.txt")} == {tmp_path.resolve()}
    assert find(parse(YAML), "hello").root is None


def test_resolve_params_checks_the_ledger_only_when_set(tmp_path, monkeypatch):
    a = find(parse(YAML), "hello")
    monkeypatch.delenv("BYKILT_APPROVED", raising=False)
    assert a.resolve_params({"query": "x"})
    monkeypatch.setenv("BYKILT_APPROVED", str(tmp_path / "none.jsonl"))
    with pytest.raises(ActionError, match="承認台帳を読めません"):
        a.resolve_params({"query": "x"})
    monkeypatch.setenv("BYKILT_APPROVED", "")
    with pytest.raises(ActionError, match="空です"):
        a.resolve_params({"query": "x"})
