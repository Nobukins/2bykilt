import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

from bykilt.ui import make_handler


def test_ui_lists_and_runs_actions(tmp_path):
    llms = tmp_path / "llms.txt"
    llms.write_text(
        "actions:\n"
        "  - name: echo\n"
        "    type: script\n"
        "    description: あいさつ\n"
        "    params:\n"
        "      - name: who\n"
        "        required: true\n"
        "    command: python -c \"import sys; print('hello', sys.argv[1])\" ${params.who}\n",
        encoding="utf-8",
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(llms, tmp_path / "a", headed=False))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        index = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "echo" in index and "あいさつ" in index and "name='who'" in index

        data = urllib.parse.urlencode({"who": "bykilt 太郎"}).encode()
        page = urllib.request.urlopen(base + "/run/echo", data=data).read().decode("utf-8")
        assert "成功" in page and "hello bykilt 太郎" in page

        link = page.split("href='/files/")[1].split("'")[0]
        log = urllib.request.urlopen(base + "/files/" + link).read().decode("utf-8")
        assert "hello bykilt 太郎" in log

        try:
            urllib.request.urlopen(base + "/files/" + urllib.parse.quote(str(llms)))
            raise AssertionError("artifacts の外のファイルが読めてしまった")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        server.shutdown()
