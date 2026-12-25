<img src="./assets/2bykilt-ai.png" alt="2Bykilt" width="full"/>

# 2bykilt

毎週くり返しているブラウザ作業を、一度書いておけば何度でも同じように実行できる道具です。操作はコマンドか画面のボタンで Chromium が実行し、取り出した内容、画面の画像、実行の記録をファイルに残します。実行のたびに AI に考えさせないので、毎回同じ手順で動きます。

金融機関など、審査が要る職場で使うときは [審査用の表](docs/finance/review.md)、[8週間の試験導入計画](docs/finance/pilot.md)、[架空の金融サイトでの実例](examples/finance/README.md) を先に見てください。

| こんな仕事に | 実例 |
|---|---|
| 取引先の公開ページから、お知らせや価格を取り出す | `example-prices` |
| 注文フォームに入力し、送信の手前で止めて人が確かめる | `example-order` |
| 検索結果の画面を、証拠の画像として保存する | `example-search` |

3つとも、同梱の練習用サイト（架空の店）ですぐ試せます。

## はじめかた

Windows、macOS、Linux で動きます（CI で3つともテストしています）。Python 3.10 以上と git を用意してください。

### 1. 入れる

```bash
git clone https://github.com/Nobukins/2bykilt.git
cd 2bykilt
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
python -m playwright install chromium
```

Windows では「コマンド プロンプト」を使い、3行目と4行目を次に替えます。手順3の `source .venv/bin/activate` も、同じように `.venv\Scripts\activate` に替えてください。

```bat
py -m venv .venv
.venv\Scripts\activate
```

Linux で Chromium の起動に必要な部品が足りないときは、最後の行を `python -m playwright install --with-deps chromium` に替えます。

### 2. 練習用サイトを動かす

```bash
python -m http.server 8765 --bind 127.0.0.1 --directory examples/site
```

このターミナルは開いたままにします。ブラウザで http://127.0.0.1:8765 を開くと、これから操作するページを見られます。

### 3. 最初の1つを実行する

別のターミナルを開き、2bykilt のフォルダで実行します。

```bash
source .venv/bin/activate
bykilt run example-prices
```

`ok  example-prices` と、保存したファイルの場所が出れば成功です。`extract-02.json` に、お知らせ、商品、価格が入っています。`ERR_CONNECTION_REFUSED` と出たら、手順2の練習用サイトが動いていません。

### 4. 残りの実例を試す

```bash
bykilt run example-order --company "見本株式会社" --item "コピー用紙 A4" --quantity 5
bykilt run example-search --query "コピー用紙"
```

`example-order` は確認画面まで進み、「送信する」を押さずに終わります。`confirm-08.png` で入力内容を確かめられます。`example-search` は、検索結果の画面を `evidence-05.png` に残します。

コマンドの代わりに画面でも使えます。`bykilt` とだけ打つと画面が開くので、操作を選んで値を入れ、「実行」を押します。登録や送信など書き込む操作では、ボタンが「確認へ」に変わり、値を確かめてから動きます（[docs/ui.md](docs/ui.md)）。

自分の仕事に合わせて書き換える方法は [examples/README.md](examples/README.md) にあります。

## 基本のコマンド

```bash
bykilt            # 画面を開く（python -m bykilt でも同じ）
bykilt list       # 操作の一覧
bykilt run 名前   # 操作を実行（--headed を付けるとブラウザの動きが見える）
bykilt check      # llms.txt の書き間違いを、実行せずに調べる
```

ほかのコマンドは、必要になったときに使います。`bykilt コマンド --help` で指定の一覧が出ます。

| したいこと | コマンド | 説明 |
|---|---|---|
| 一覧表（CSV）の行ごとに、まとめて実行する | `bykilt batch` | [docs/batch.md](docs/batch.md) |
| ブラウザでの操作を記録して、操作を作る | `bykilt record` | [docs/record.md](docs/record.md) |
| ログインが必要な画面で使う（会社の SSO は、普段の Chrome や Edge のまま使える） | `bykilt login`、`bykilt logout` | [docs/login.md](docs/login.md) |
| 承認した操作だけを動かす | `bykilt approve` | [docs/approve.md](docs/approve.md) |
| 実行の記録が書き換えられていないか確かめる | `bykilt evidence verify` | [docs/evidence.md](docs/evidence.md) |
| 減った時間と金額を月ごとにまとめる | `bykilt report` | [docs/report.md](docs/report.md) |
| AI アプリから操作を呼ぶ | `bykilt mcp` | [docs/mcp.md](docs/mcp.md) |
| ほかのサイトの操作を取り込む | `bykilt import` | [docs/import.md](docs/import.md) |
| ネットにつながらない Windows に入れる | | [docs/offline.md](docs/offline.md) |

実行結果（スクリーンショット、抽出した内容、録画、ログ、`result.json`）は `artifacts/runs/<時刻>-<名前>/` に残ります。入力した値も `result.json` に残ります。パスワードなどのパラメータには `secret: true` を付けると、`***` になります。実行した人や時刻の記録と、書き換えの確かめ方は [docs/evidence.md](docs/evidence.md) にあります。

## 操作を記録する（codegen）

```bash
bykilt record https://example.com --name my-flow
```

ブラウザが開くので、いつもの操作をしてから閉じます。記録は `myscript/recorded/my-flow.py` に保存され、`llms.txt` に `my-flow` が追加されます。あとは `bykilt run my-flow` で何度でも再生できます。

記録中に入力した値はパラメータになり、次からは値を変えて実行できます。パスワードの扱いと名前の変え方は [docs/record.md](docs/record.md) にあります。

## llms.txt の書き方

```yaml
actions:
  - name: search-nogtips
    type: browser-control
    description: nogtips を検索して結果を保存
    effect: read                 # 読むだけ。書き込む操作は write
    params:
      - name: query
        required: true
    flow:
      - action: command          # ページを開く
        url: "https://nogtips.wordpress.com/"
      - action: fill_form
        selector: "#search-2 > form > label > input"
        value: "${params.query}"
      - action: keyboard_press
        key: Enter
      - action: screenshot
        prefix: result
      - action: extract_content
        selectors: [h1]
```

| type | 何をするか |
|---|---|
| `browser-control` | `flow` の手順を Chromium で実行する |
| `script` | `command` を実行する（codegen の記録や自作スクリプト） |
| `git-script` | `git` のリポジトリを取ってきて、その中で `command` を実行する |

`flow` で使える手順は `command`（`url`, `wait_until`, `wait_for`）、`click`、`fill_form`、`keyboard_press`、`wait_for`、`wait_for_navigation`、`scroll_to_bottom`、`screenshot`、`extract_content` と、業務画面向けの `select`（選択）、`upload`（添付）、`download`（保存）、`extract_table`（表を CSV に）です。値には `${params.名前}` や `${params.名前|既定値}` を書けます。

どの手順にも `timeout` で待つ時間を**秒**で書けます（書かなければ30秒）。遅い画面だけ `timeout: 60` のように延ばします。

操作には、次の印を付けられます。

| 印 | 意味 |
|---|---|
| `effect: read` / `write` | 読むだけか、書き込むか。`read` でなければ、画面、まとめ実行、AI から動かす前に人へ確認が出る。`bykilt run` では出ない |
| `allow_domains: [example.com]` | 書いたサイト以外への通信を止める（`browser-control` だけ） |
| `login: 名前` | `bykilt login 名前` で登録したログインを使う（`browser-control` だけ） |
| `secret: true` | `params` の項目に付ける。値を `result.json` に残さない |
| `manual_minutes: 5` | 手作業なら1件に何分かかるか。`bykilt report` の計算に使う |

業務画面向けの手順、サイトの制限、点検のくわしい説明は [docs/llms-txt.md](docs/llms-txt.md) にあります。

`llms.txt` は素の YAML でも、[llmstxt.org](https://llmstxt.org/) 形式の Markdown に ```` ```yaml ```` ブロックで埋め込んでも読めます。

## ほかのサイトの操作を取り込む

```bash
bykilt import https://example.com/llms.txt --dry-run
bykilt import https://example.com/llms.txt --strategy rename
```

`script` と `git-script` は手元でコマンドが動くので、`--allow-scripts` を付けたときだけ取り込みます。
取り込んだ操作は、`effect: read` と書いてあっても、中身を確かめて `bykilt approve` で承認するまで、動かす前に確認が出ます。
同じ URL から取り込み直したときの動きは [docs/import.md](docs/import.md) にあります。

## エージェントから使う

`bykilt list --json` で操作と引数の一覧を、`bykilt run <name> --json` で実行結果（成否、出力ファイル、所要時間、エラー）を JSON で受け取れます。終了コードは成功 0、実行失敗 1、使い方の誤り 2 です。

Claude などの AI アプリに道具として渡すには、`bykilt mcp` を登録します。書き込む操作は、呼ばれるたびに人の承認を求めます（[docs/mcp.md](docs/mcp.md)）。

## 設定

| 環境変数 | 意味 |
|---|---|
| `BYKILT_LLMS` | 使う llms.txt（既定 `./llms.txt`） |
| `BYKILT_ARTIFACTS` | 結果の保存先（既定 `./artifacts`） |
| `BYKILT_APPROVED` | 承認台帳の場所。入れると、[承認した操作](docs/approve.md)だけが動く |
| `BYKILT_ALLOW_DOMAINS` | すべての操作で[開けるサイト](docs/llms-txt.md#開けるサイトを制限する)。例: `app.example.com,*.cdn.example.com` |
| `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` | 使う Chromium / Chrome / Edge の実行ファイル |

`script` を実行するとき、子プロセスには `RECORDING_PATH` / `BYKILT_RUN_DIR`（結果の保存先）と `BYKILT_HEADLESS` が渡ります。

## ライセンス

MIT
