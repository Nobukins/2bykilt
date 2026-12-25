# llms.txt の手順、サイトの制限、点検

- [業務画面の手順](#業務画面の手順): 選択、添付、保存、表の取り出し
- [開けるサイトを制限する](#開けるサイトを制限する): `allow_domains`
- [llms.txt を点検する](#llmstxt-を点検する): `bykilt check`

基本の書き方は [README](../README.md) にあります。

## 業務画面の手順

`browser-control` の `flow` で使えます。

```yaml
flow:
  - action: command
    url: "https://app.example.com/balance"
  - action: select          # 選択肢を選ぶ。value は値でも、画面に見える文字でもよい
    selector: "#branch"
    value: "大阪支店"
  - action: upload          # ファイルを添付する。複数なら path をリストで書く
    selector: "input[type=file]"
    path: "${params.file}"
  - action: extract_table   # 表を table-04.csv に保存する
    selector: "#balances"
  - action: download        # 押して始まるダウンロードを保存する
    selector: "#export"
    timeout: 60             # ダウンロードが始まるまで待つ秒数
```

- `select`: `<select>` の選択欄だけが対象です。複数選ぶ欄では `value` をリストで書きます。見た目だけの選択欄は `click` で操作します。
- `command`: `url` を `"${params.base}/list"` のように値から始めたときは、`https://` か `http://` で始まる値だけを受け付けます。PCの中のファイル（`file://`）などを、呼び出す人やAIが値で開くことはできません。
- `screenshot`: `prefix` は写真の名前の先頭です。`..` や絶対パスで、結果フォルダの外は指定できません。
- `upload`: `selector` は、ボタンではなく `input type="file"` を指します。隠れていても使えます。`path` は bykilt を起動したフォルダから見た場所で、ファイルがなければブラウザを開く前に止まります。`path` をパラメータにすると、呼び出す人やAIがそのPCのどのファイルでも選べます。
- `download`: `download-05-元のファイル名` の形で実行結果のフォルダに保存します。別のタブで始まるダウンロードも受け取ります。
- `extract_table`: `selector` に合う最初の `<table>` を、Excel で開けるCSV（UTF-8、BOM付き）にします。結合されたセルは左上にだけ文字を入れ、残りは空です。画面で隠れている行も入ります。次のページの行は入りません。文字は画面のまま保存するので、`=` で始まるセルは Excel では数式として扱われます。

## 開けるサイトを制限する

操作に `allow_domains` を書くと、書いたサイト以外への通信を止めます。

```yaml
  - name: balance
    type: browser-control
    allow_domains: [app.example.com, "*.cdn.example.com"]
    flow: ...
```

| 書き方 | 許す範囲 |
|---|---|
| `example.com` | `example.com` だけ。`www.example.com` は含まない |
| `*.example.com` | `www.example.com` や `a.b.example.com`。`example.com` は含まない |

環境変数 `BYKILT_ALLOW_DOMAINS="app.example.com,*.cdn.example.com"` で、すべての操作にかけられます。両方あるときは、両方で許したサイトだけを開けます。操作の側から全体の制限を広げることはできません。

- **止まるもの**: ページの移動、リダイレクト、別タブ、画像、埋め込み、`fetch`、WebSocket、Service Worker、WebRTC の通信です。
- **結果**: 止めた宛先は、実行結果のフォルダの `blocked-domains.log` に `名前:ポート` で残ります。広告や計測への通信が止まっただけなら操作は続きます。同じタブで許していないサイトへ移動しようとしたときは、操作は失敗します。ただし、最後の手順の後に移動が始まったときと、別タブのときは、止めるだけで失敗にはなりません。画面が崩れるときは、このファイルを見て必要なサイトを足してください。
- **書き間違い**: 一覧が空のとき、`https://` やポートを付けたとき、`${params...}` を使ったときは、制限なしで動かさずに断ります。
- **`file://` の URL** は、制限しているあいだは使えません。

### 制限が効かない範囲

- **`script` と `git-script` は、制限があるあいだは動きません。** スクリプトがどこへ通信するかは bykilt から止められないので、`BYKILT_ALLOW_DOMAINS` か、その操作の `allow_domains` があるときは、実行前に理由を示して断ります。`git-script` のコードも取りに行きません。`bykilt record` で記録した操作も `script` です。制限したまま使うには、`browser-control` に書き換えてください。
- 制限を無視してスクリプトを動かす設定はありません。中身を確かめたスクリプトを使うときは、`BYKILT_ALLOW_DOMAINS` を設定していない環境で、別に実行します。そのときの通信は、社内プロキシやファイアウォールで制限してください。
- 見るのは宛先の名前だけです。許したサイトの中のどのページか、何を送ったかは見ません。だれでも書き込めるサイトや共有のCDNを許すと、そこを通じて外へ出せます。
- llms.txt や環境変数を書き換えられる人は、制限も変えられます。
- 社内プロキシは、環境変数（`HTTPS_PROXY` など）と、Windows、macOS の設定に固定で書いたものを使います。自動設定（PAC）と、Windows 統合認証（NTLM、Kerberos）のプロキシには対応していません。その環境では、制限を付けた操作は外につながりません。

## llms.txt を点検する

書き間違いやサイトの変更に、仕事で使う前に気づくためのコマンドです。操作は実行しません。操作を公開するサイト運営者も、公開前の確認に使えます。

```bash
bykilt check                      # ./llms.txt を調べる
bykilt check path/to/llms.txt     # ファイルを指定する
bykilt check --live               # 最初のページも開いて調べる
```

問題は、操作名と手順の番号つきで全部並びます。

```text
NG  search 手順2 (clik): 知らない手順名です。使えるのは command, click, ...
NG  search 手順3 (fill_form): 未定義のパラメータ 'word' を使っています（params に足してください）
問題が 2 件あります
```

`NG` は直す必要がある問題、`--` は確かめられなかったことの知らせです。

### 調べること

- `name`、`type`、`flow`、`command` などの足りない項目と、重複した操作名
- 知らない手順名と、手順ごとに足りない項目（下の表）
- `params` に書いていないパラメータと、埋め込まれない `${...}`
- `git-script` の `git` が `https://` で始まるか
- `allow_domains` の書き間違いと、`command` の `url` がその中にあるか
- `script` と `git-script` に、実行を断られる指定（`allow_domains`、`login`）が書いてあるか。環境変数 `BYKILT_ALLOW_DOMAINS` があるために実行できないときは `--` で知らせます
- `login` に書いた名前が、この PC に保存されていて期限内か（[ログインした状態を使い回す](login.md)）。別の PC で点検することもあるので、`NG` ではなく `--` で知らせます

| 手順 | 必要な項目 |
|---|---|
| `command` | `url` |
| `click`、`wait_for` | `selector` |
| `fill_form` | `selector`、`value`（空にするときは `value: ""`） |
| `select` | `selector`、`value` |
| `upload` | `selector`、`path` |
| `download`、`extract_table` | `selector` |
| `keyboard_press` | `key` |
| `extract_content`、`extract_text` | `selectors` か `selector` |
| `wait_for_navigation`、`scroll_to_bottom`、`screenshot` | なし |

`selector: #q` と書くと、YAML では `#` から後ろがコメントになります。`selector: "#q"` のように引用符で囲んでください。

知らない項目名（たとえば `wait_untill`）は知らせません。

### `--live` で調べること

`browser-control` の操作ごとに最初のページを開き、手順に出てくるセレクタがあるかを順に調べます。ページの下までのスクロールはしますが、クリック、入力、キー操作はしません。`allow_domains` と `BYKILT_ALLOW_DOMAINS` の制限は、点検でも効きます。

- 要素が現れるまで10秒待ちます。遅いサイトでは `--wait 30` のように延ばせます。
- 最初の `click`、`download`、`keyboard_press` より後の手順は、操作しないと画面が分からないので調べません。
- `fill_form`、`select`、`upload` より後で見つからないセレクタは、入力のあとに現れる要素かもしれないので、`NG` ではなく `--` で知らせます。
- パラメータは既定値で埋めます。既定値のないパラメータが要る URL やセレクタは調べません。
- 書き方に問題がある操作と、`script`、`git-script` はページを開きません。

ログインが必要なページは、ログイン前の画面を調べることになります。

### 終了コード

| コード | 意味 |
|---|---|
| 0 | 問題なし（`--` の知らせだけのときも 0） |
| 1 | 問題がある |
| 2 | ファイルを読めない、Chromium を起動できないなど、点検できなかった |

GitHub Actions などで定期的に `--live` を動かすと、サイトの変更に早く気づけます。
