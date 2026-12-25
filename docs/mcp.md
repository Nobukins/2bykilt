# AI から呼ぶ（MCP）

`llms.txt` に書いた操作を、Claude などの AI から道具として呼べるようにします。AI は画面を推測しながら操作する代わりに、確かめ済みの操作を名前と引数で呼びます。

## 入れ方

Python 3.11 以上が必要です。[MCP の公式 SDK](https://github.com/modelcontextprotocol/python-sdk) は追加で入れます。MCP を使わない人は入れなくてかまいません。

```bash
pip install -e ".[mcp]"
python -m playwright install chromium
```

## AI アプリにつなぐ

サーバーは AI アプリが必要なときに起動するので、自分で動かしておく必要はありません。`python` と `llms.txt` は絶対パスで書きます。仮想環境に入れた場合は、その中の `python` を指定します。

Claude Code:

```bash
claude mcp add 2bykilt -- /path/to/python -m bykilt.mcp_server --llms /path/to/llms.txt
```

Claude Desktop など、JSON の設定ファイルを使うアプリ:

```json
{
  "mcpServers": {
    "2bykilt": {
      "command": "/path/to/python",
      "args": ["-m", "bykilt.mcp_server", "--llms", "/path/to/llms.txt"]
    }
  }
}
```

つながると、操作が引数の説明つきで一覧に出ます。`llms.txt` は毎回読み直すので、操作の中身を直せば次の実行から反映されます。増やした操作が一覧に出ないときは、AI アプリをつなぎ直してください。

## 返ってくるもの

| 項目 | 内容 |
|---|---|
| `ok` | 成功なら `true` |
| `error` | 失敗の理由。成功なら `null` |
| `outputs` | 保存したファイル（スクリーンショット、抽出した内容、録画、ログ）の絶対パス |
| `run_dir` | この実行の結果フォルダ |
| `seconds` | かかった秒数 |

返すのはファイルの中身ではなくパスです。中身を AI に読ませるには、AI アプリ側でそのフォルダを読めるようにします。

## 起動の指定

| 指定 | 意味 |
|---|---|
| `--llms` | 使う `llms.txt`（既定は `BYKILT_LLMS`、なければ `./llms.txt`） |
| `--artifacts` | 結果の保存先（既定は `BYKILT_ARTIFACTS`、なければ `llms.txt` と同じ場所の `artifacts`） |
| `--allow-scripts` | `script` と `git-script` も公開する |
| `--headed` | ブラウザを画面に出す |
| `--no-video` | 録画しない |

## 知っておくこと

- **`script` と `git-script` は最初は出ません。** 手元の PC でコマンドが動くためです。中身を確かめた `llms.txt` でだけ `--allow-scripts` を付けてください。`bykilt record` で記録した操作も `script` なので、AI から呼ぶにはこの指定が要ります。
- **実行は1件ずつです。** 同時に呼ばれた分は順番を待ちます。AI アプリを2つつなぐとサーバーも2つになり、制限はそれぞれの中だけで効きます。
- **動き出した操作は途中で止まりません。** AI アプリ側で取り消しても最後まで動きます。送信や注文をする操作は、AI アプリの「実行前に確認する」設定を有効にして使ってください。
- **パスワードを引数で渡すと、AI との会話と `result.json` に残ります。** 今は引数で渡さないでください。
- 操作や引数の名前に日本語や記号があると、AI には `action-1a2b3c4d` のような英数字の名前で見えます。元の操作名は表示名として、引数は説明として渡ります。
