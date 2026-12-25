"""examples/finance/README.md のコマンドを、同梱の架空の練習画面に対してそのまま動かす。"""

import csv
import json
import re
import shlex
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bykilt.check import check_text
from bykilt.cli import main

ROOT = Path(__file__).resolve().parents[1]
FINANCE = ROOT / "examples" / "finance"
DEFAULT_BASE = "http://127.0.0.1:8766"
PNG = b"\x89PNG\r\n\x1a\n"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def llms(tmp_path):
    """練習用サイトを空いているポートで動かし、既定の宛先をそこへ向けた llms.txt を渡す。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(FINANCE / "site")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    text = (FINANCE / "llms.txt").read_text(encoding="utf-8")
    assert DEFAULT_BASE in text
    path = tmp_path / "llms.txt"
    path.write_text(text.replace(DEFAULT_BASE, f"http://127.0.0.1:{server.server_address[1]}"), encoding="utf-8")
    try:
        yield path
    finally:
        server.shutdown()
        server.server_close()


def _readme_args(command, name):
    """README の `bykilt --llms ... <command> <name> ...` の行から、command 以降の引数を取り出す。"""
    readme = (FINANCE / "README.md").read_text(encoding="utf-8")
    prefix = "bykilt --llms examples/finance/llms.txt "
    found = re.findall(rf"^{re.escape(prefix)}({command} {re.escape(name)}\b.*)$", readme, re.M)
    assert found, f"README に {command} {name} のコマンドがない"
    return shlex.split(found[0])


def _read(outputs):
    paths = [Path(p) for p in outputs]
    data = json.loads(next(p for p in paths if p.suffix == ".json").read_text(encoding="utf-8"))
    shot = next(p for p in paths if p.suffix == ".png")
    assert shot.read_bytes().startswith(PNG)
    return {r["label"]: [i["text"] for i in r["items"]] for r in data["results"]}


def _run(llms, artifacts, capsys, args):
    code = main(["--llms", str(llms), "--artifacts", str(artifacts), *args, "--no-video", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 0, result
    return result


def test_actions_are_valid_and_read_only():
    actions, findings = check_text((FINANCE / "llms.txt").read_text(encoding="utf-8"))
    assert findings == []
    assert {a.name: a.raw.get("effect") for a in actions} == {"finance-inquiry": "read", "finance-rates": "read"}


def test_inquiry_keeps_evidence(llms, tmp_path, capsys):
    result = _run(llms, tmp_path, capsys, _readme_args("run", "finance-inquiry"))
    texts = _read(result["outputs"])
    assert texts["照会結果"] == ["該当あり: 1件"]
    assert dict(zip(texts["項目"], texts["内容"])) == {
        "契約番号": "0000001", "名義": "見本 一郎", "残高": "1,234,567円", "状態": "契約中",
    }
    assert texts["照会日時"][0]


def test_rates_can_be_fetched_again_without_overwriting(llms, tmp_path, capsys):
    args = _readme_args("run", "finance-rates")
    first, second = (_run(llms, tmp_path, capsys, args) for _ in range(2))
    assert first["run_dir"] != second["run_dir"]
    for result in (first, second):
        texts = _read(result["outputs"])
        assert texts["基準日"] == ["2027年4月1日"]
        assert dict(zip(texts["商品"], texts["年利"]))["見本 定期預金 1年"] == "0.20%"
        assert len(texts["お知らせ"]) == 2


def test_batch_inquiry_records_every_row(llms, tmp_path, monkeypatch):
    args = _readme_args("batch", "finance-inquiry")
    monkeypatch.chdir(ROOT)  # README のとおり、CSV はリポジトリからの相対パス
    assert main(["--llms", str(llms), "--artifacts", str(tmp_path), *args, "--no-video"]) == 0
    results = next((tmp_path / "batch").glob("*/results.csv"))
    rows = list(csv.DictReader(results.read_text(encoding="utf-8-sig").splitlines()))
    assert [r["成否"] for r in rows] == ["ok"] * 3
    runs = [json.loads((Path(r["結果フォルダ"]) / "result.json").read_text(encoding="utf-8")) for r in rows]
    answers = [_read(run["outputs"])["照会結果"] for run in runs]
    assert answers == [["該当あり: 1件"], ["該当あり: 1件"], ["該当なし"]]
