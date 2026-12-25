"""README に書いた実例のコマンドを、同梱の練習用サイトに対してそのまま動かす。"""

import json
import re
import shlex
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bykilt.cli import main

ROOT = Path(__file__).resolve().parents[1]
PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def site():
    """練習用サイトを空いているポートで動かし、URL と、開かれたパスの一覧を渡す。"""
    paths = []

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            paths.append(self.path)

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(ROOT / "examples" / "site")))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", paths
    finally:
        server.shutdown()
        server.server_close()


def _readme_args(name):
    """README の `bykilt run <name> ...` の行から、run より後ろの引数を取り出す。"""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    found = re.findall(rf"^bykilt run ({re.escape(name)}\b.*)$", readme, re.M)
    assert found, f"README に {name} のコマンドがない"
    return shlex.split(found[0], comments=True)


def _run(name, base, tmp_path, capsys):
    code = main(["--llms", str(ROOT / "llms.txt"), "--artifacts", str(tmp_path), "run", *_readme_args(name), "--base", base, "--no-video", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert code == 0, result
    outputs = [Path(p) for p in result["outputs"]]
    extract = next(p for p in outputs if p.suffix == ".json")
    data = json.loads(extract.read_text(encoding="utf-8"))
    texts = {r["label"]: [i["text"] for i in r["items"]] for r in data["results"]}
    return texts, [p for p in outputs if p.suffix == ".png"]


def test_prices(site, tmp_path, capsys):
    texts, _ = _run("example-prices", site[0], tmp_path, capsys)
    assert len(texts["お知らせ"]) == 3
    assert dict(zip(texts["商品"], texts["価格"]))["コピー用紙 A4"] == "3,980円"


def test_order_stops_before_sending(site, tmp_path, capsys):
    base, paths = site
    texts, shots = _run("example-order", base, tmp_path, capsys)
    assert texts["入力内容"] == ["見本株式会社", "コピー用紙 A4", "5", ""]
    assert shots[0].read_bytes().startswith(PNG)
    assert "/order.html" in " ".join(paths)
    assert "order-sent" not in " ".join(paths)


def test_search_saves_evidence(site, tmp_path, capsys):
    texts, shots = _run("example-search", site[0], tmp_path, capsys)
    assert texts["件数"] == ["「コピー用紙」の検索結果: 2件"]
    assert texts["商品"] == ["コピー用紙 A4", "コピー用紙 A3"]
    assert shots[0].name.startswith("evidence")
    assert shots[0].read_bytes().startswith(PNG)
