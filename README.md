<img src="./assets/2bykilt-ai.png" alt="2Bykilt" width="full"/>

# 2bykilt

ブラウザでいつもやる操作を `llms.txt` に YAML で書いておき、コマンド1つか画面のボタン1つで Chromium に実行させる道具です。操作は Playwright codegen で記録すればよく、コードを書かなくても始められます。

## はじめかた

macOS と Linux で動きます（CI で両方テストしています）。Python 3.10 以上が必要です。

```bash
pip install -e .
python -m playwright install chromium

bykilt            # 画面が開く。アクションを選んで「実行」（python -m bykilt でも同じ）
bykilt list       # アクションの一覧
bykilt run get-title
bykilt run search-nogtips --query "業務効率化"
```

実行結果（スクリーンショット、抽出した内容、録画、ログ、`result.json`）は `artifacts/runs/<時刻>-<名前>/` に残ります。

## 操作を記録する（codegen）

```bash
bykilt record https://example.com --name my-flow
```

ブラウザが開くので、いつもの操作をしてから閉じます。記録は `myscript/recorded/my-flow.py` に保存され、`llms.txt` に `my-flow` が追加されます。あとは `bykilt run my-flow` で何度でも再生できます。

## llms.txt の書き方

```yaml
actions:
  - name: search-nogtips
    type: browser-control
    description: nogtips を検索して結果を保存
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

`flow` で使える手順は `command`（`url`, `wait_until`, `wait_for`）、`click`、`fill_form`、`keyboard_press`、`wait_for`、`wait_for_navigation`、`scroll_to_bottom`、`screenshot`、`extract_content` です。値には `${params.名前}` や `${params.名前|既定値}` を書けます。

`llms.txt` は素の YAML でも、[llmstxt.org](https://llmstxt.org/) 形式の Markdown に ```` ```yaml ```` ブロックで埋め込んでも読めます。

## ほかのサイトのアクションを取り込む

```bash
bykilt import https://example.com/llms.txt --dry-run
bykilt import https://example.com/llms.txt --strategy rename
```

`script` と `git-script` は手元でコマンドが動くので、`--allow-scripts` を付けたときだけ取り込みます。

## エージェントから使う

`bykilt list --json` でアクションと引数の一覧を、`bykilt run <name> --json` で実行結果（成否、出力ファイル、所要時間、エラー）を JSON で受け取れます。終了コードは成功 0、実行失敗 1、使い方の誤り 2 です。

## 設定

| 環境変数 | 意味 |
|---|---|
| `BYKILT_LLMS` | 使う llms.txt（既定 `./llms.txt`） |
| `BYKILT_ARTIFACTS` | 結果の保存先（既定 `./artifacts`） |
| `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` | 使う Chromium / Chrome の実行ファイル |

`script` を実行するとき、子プロセスには `RECORDING_PATH` / `BYKILT_RUN_DIR`（結果の保存先）と `BYKILT_HEADLESS` が渡ります。

## ライセンス

MIT
