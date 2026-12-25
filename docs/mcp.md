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
claude mcp add 2bykilt -- /path/to/python -m bykilt mcp --llms /path/to/llms.txt
```

Claude Desktop など、JSON の設定ファイルを使うアプリ:

```json
{
  "mcpServers": {
    "2bykilt": {
      "command": "/path/to/python",
      "args": ["-m", "bykilt", "mcp", "--llms", "/path/to/llms.txt"]
    }
  }
}
```

前の書き方（`-m bykilt.mcp_server`）のままでも動きます。

つながると、操作が引数の説明つきで一覧に出ます。`llms.txt` は毎回読み直すので、操作の中身を直せば次の実行から反映されます。増やした操作が一覧に出ないときは、AI アプリをつなぎ直してください。

## 人の承認

読むだけの操作は AI が自由に呼べます。書き込む操作は、呼び出すたびに人へ確認が出て、承認したときだけ動きます。どちらなのかは、`llms.txt` の `effect` で決まります。

```yaml
actions:
  - name: check-balance
    type: browser-control
    effect: read      # 読むだけ。承認なしで動く
  - name: send-invoice
    type: browser-control
    effect: write     # 書き込む。毎回、承認が要る
```

- **`effect` を書いていない操作は `write` として扱います。** 書き間違えたときも同じです。
- 確認には、操作名、説明、渡す値が出ます。AI が省略した引数も、実際に使う既定値で出ます。
- `params` に `secret: true` を付けた値は `***` と出ます。
- 承認は1回の実行にだけ効きます。確認を出した後に `llms.txt` が書き換わっても、確認に出た操作の手順と値で動きます。`script` が呼び出すファイルの中身までは固定しません。
- 拒否したとき、確認を閉じたとき、AI アプリに確認を出す機能（MCP の elicitation のフォーム）がないときは、実行しません。

`effect: read` は書いた人の申告です。2bykilt は手順が本当に読むだけかを調べないので、中身を確かめてから付けてください。AI アプリには読み取り専用の印として伝わります。ほかのサイトから取り込んだ操作の `effect: read` は、[承認するまで](import.md)書き込みとして扱います。

確認を出すのは AI アプリです。確認に自動で答える設定やフックを AI アプリに入れると、人が見ないまま動きます。書き込む操作を使うときは入れないでください。

## 返ってくるもの

| 項目 | 内容 |
|---|---|
| `ok` | 成功なら `true` |
| `error` | 失敗の理由。成功なら `null` |
| `outputs` | 保存したファイル（スクリーンショット、抽出した内容、録画、ログ）の絶対パス |
| `run_dir` | この実行の結果フォルダ |
| `seconds` | かかった秒数 |

画面の内容が外部の AI に渡らないように、返すのはファイルの中身ではなくパスです。失敗の理由からも、画面の内容や出力が混ざる部分を除きます。全文は `run_dir` の `result.json` にあります。

`--return-text` を付けて起動すると、抽出した本文が `extracted` に入り、失敗の理由も全文になります。AI に渡してよい内容かを確かめてから付けてください。付けなくても、AI アプリがこのフォルダを読める設定なら、AI は中身を読めます。

## 起動の指定

| 指定 | 意味 |
|---|---|
| `--llms` | 使う `llms.txt`（既定は `BYKILT_LLMS`、なければ `./llms.txt`） |
| `--artifacts` | 結果の保存先（既定は `BYKILT_ARTIFACTS`、なければ `llms.txt` と同じ場所の `artifacts`） |
| `--only 操作名 ...` | 名指しした操作だけを公開する。例: `--only check-balance send-invoice` |
| `--return-text` | 抽出した本文と、失敗の理由の全文も AI に返す |
| `--allow-scripts` | `script` と `git-script` も公開する |
| `--headed` | ブラウザを画面に出す |
| `--no-video` | 録画しない |

## 知っておくこと

- **`script` と `git-script` は最初は出ません。** 手元の PC でコマンドが動くためです。中身を確かめた `llms.txt` でだけ `--allow-scripts` を付けてください。`bykilt record` で記録した操作も `script` なので、AI から呼ぶにはこの指定が要ります。
- **実行は1件ずつです。** 同時に呼ばれた分は順番を待ちます。AI アプリを2つつなぐとサーバーも2つになり、制限はそれぞれの中だけで効きます。
- **動き出した操作は途中で止まりません。** AI アプリ側で取り消しても最後まで動きます。
- **パスワードを引数で渡すと、AI との会話に残ります。** 引数で渡さないでください。`secret: true` を付けた値は `result.json` には残りませんが（[証跡の説明](evidence.md)）、会話からは消せません。
- 操作や引数の名前に日本語や記号があると、AI には `action-1a2b3c4d` のような英数字の名前で見えます。元の操作名は表示名として、引数は説明として渡ります。
