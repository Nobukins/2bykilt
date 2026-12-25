# llms.txt を点検する

書き間違いやサイトの変更に、仕事で使う前に気づくためのコマンドです。操作は実行しません。操作を公開するサイト運営者も、公開前の確認に使えます。

```bash
python -m bykilt.check                    # ./llms.txt を調べる
python -m bykilt.check path/to/llms.txt   # ファイルを指定する
python -m bykilt.check --live             # 最初のページも開いて調べる
```

問題は、操作名と手順の番号つきで全部並びます。

```text
NG  search 手順2 (clik): 知らない手順名です。使えるのは command, click, ...
NG  search 手順3 (fill_form): 未定義のパラメータ 'word' を使っています（params に足してください）
問題が 2 件あります
```

`NG` は直す必要がある問題、`--` は確かめられなかったことの知らせです。

## 調べること

- `name`、`type`、`flow`、`command` などの足りない項目と、重複した操作名
- 知らない手順名と、手順ごとに足りない項目（下の表）
- `params` に書いていないパラメータと、埋め込まれない `${...}`
- `git-script` の `git` が `https://` で始まるか

| 手順 | 必要な項目 |
|---|---|
| `command` | `url` |
| `click`、`wait_for` | `selector` |
| `fill_form` | `selector`、`value`（空にするときは `value: ""`） |
| `keyboard_press` | `key` |
| `extract_content`、`extract_text` | `selectors` か `selector` |
| `wait_for_navigation`、`scroll_to_bottom`、`screenshot` | なし |

`selector: #q` と書くと、YAML では `#` から後ろがコメントになります。`selector: "#q"` のように引用符で囲んでください。

知らない項目名（たとえば `wait_untill`）は知らせません。

## `--live` で調べること

`browser-control` の操作ごとに最初のページを開き、手順に出てくるセレクタがあるかを順に調べます。ページの下までのスクロールはしますが、クリック、入力、キー操作はしません。

- 要素が現れるまで10秒待ちます。遅いサイトでは `--wait 30` のように延ばせます。
- 最初の `click` か `keyboard_press` より後の手順は、操作しないと画面が分からないので調べません。
- `fill_form` より後で見つからないセレクタは、入力のあとに現れる要素かもしれないので、`NG` ではなく `--` で知らせます。
- パラメータは既定値で埋めます。既定値のないパラメータが要る URL やセレクタは調べません。
- 書き方に問題がある操作と、`script`、`git-script` はページを開きません。

ログインが必要なページは、ログイン前の画面を調べることになります。

## 終了コード

| コード | 意味 |
|---|---|
| 0 | 問題なし（`--` の知らせだけのときも 0） |
| 1 | 問題がある |
| 2 | ファイルを読めない、Chromium を起動できないなど、点検できなかった |

GitHub Actions などで定期的に `--live` を動かすと、サイトの変更に早く気づけます。
