# 一覧表でまとめて実行する

Excel などで作った一覧表（CSV）を渡すと、1行を1回として、同じアクションを上から順に実行します。

## 使い方

1行目にパラメータ名、2行目から値を書きます。パラメータ名は `bykilt list` で確認できます。

```csv
query,備考
業務効率化,A社向け
在庫管理,B社向け
```

Excel では「CSV UTF-8」と「CSV（コンマ区切り）」のどちらで保存しても読めます。

```bash
# 1. 実行せずに、列の過不足と空の必須セルを調べる
bykilt batch search-nogtips --csv 一覧.csv --dry-run

# 2. 先頭の5行だけ試す
bykilt batch search-nogtips --csv 一覧.csv --limit 5

# 3. 全部の行を実行する
bykilt batch search-nogtips --csv 一覧.csv

# 4. 失敗した行と、まだの行だけ実行する（パスは実行の最後に表示されます）
bykilt batch search-nogtips --retry-failed artifacts/batch/20261225-150000-search-nogtips/results.csv
```

`--headed`（ブラウザを画面に出す）と `--no-video`（録画しない）は `bykilt run` と同じです。

`--limit` で試したあとに 3 を実行すると、試した行ももう一度動きます。書き込む操作では、4 の `--retry-failed` に試した結果の `results.csv` を渡して続きから進めてください。

## 事故を防ぐ仕組み

### 続けて失敗したら止まる

3行続けて失敗すると止まり、残りの行を `未実行` として `results.csv` に書きます。画面が変わった日などに、同じ間違いを全部の行でくり返さないためです。必須のセルが空で `NG` になった行も失敗に数えます。

行数は `--stop-after 10` のように変えられます。`--stop-after 0` なら止まりません。

### 書き込む操作は確認してから始まる

`llms.txt` の操作には、読むだけか書き込むかを `effect` で書けます。

```yaml
  - name: search-nogtips
    effect: read   # 読むだけ。書き込む操作は write
```

`effect: read` の操作はすぐに始まります。`effect: write` の操作と、`effect` を書いていない操作は、件数を表示して `y` と答えたときだけ始まります。ほかのサイトから取り込んだ操作は、`effect: read` でも[承認するまで](import.md)確認が出ます。

タスクスケジューラーなど、答える人がいない実行では `--yes` を付けてください。付けないと1行も実行せずに止まります（終了コード 2）。

### 秘密の値は一覧表に書けない

パスワードなど `secret: true` を付けたパラメータの列が一覧表にあると、実行せずに止まります（`--dry-run` も同じ）。一覧表の値は `results.csv` にも写るためです。

```yaml
    params:
      - name: user
        required: true
      - name: password
        required: true
        secret: true
```

代わりに、環境変数 `BYKILT_SECRET_<パラメータ名>` に入れます。名前は大文字にし、`-` などの記号は `_` に置き換えます。上の例なら `BYKILT_SECRET_PASSWORD` です。全部の行で同じ値を使います。次の書き方なら、値がコマンドの履歴に残りません。

```powershell
# Windows（PowerShell）
$env:BYKILT_SECRET_PASSWORD = [Net.NetworkCredential]::new('', (Read-Host 'パスワード' -AsSecureString)).Password
```

```bash
# macOS / Linux
read -rs BYKILT_SECRET_PASSWORD && export BYKILT_SECRET_PASSWORD
```

## 結果

`artifacts/batch/<日時>-<操作名>/` に、行ごとの結果フォルダ `row-<行番号>/` と `results.csv` ができます。行番号は Excel で開いたときの番号です。

`results.csv` は元の列の右に次の3列を足したもので、そのまま Excel で開けます。

| 列 | 内容 |
| --- | --- |
| 成否 | `ok`、`NG`、`未実行`（途中で止まったときや、`--limit` の残り） |
| エラー | 失敗した理由 |
| 結果フォルダ | 画面の画像やログの保存先 |

- 1行が失敗しても、残りの行は続けます。
- 途中で止めても（Ctrl+C）、そこまでの結果が残ります。`--retry-failed` に渡すと続きから実行します。
- `--retry-failed` は `ok` 以外の行を実行し、全部の行が入った新しい `results.csv` を作ります。渡す前に Excel で値を直しても構いませんが、右端の3列は残してください。`--limit` と一緒に使うと、対象の先頭だけを実行します。
- `NG` の行と、Ctrl+C で止めた瞬間の行は、途中まで書き込んでいることがあります。書き込む操作では、やり直す前に相手の画面を確かめてください。

## 列と空のセル

- 必須で既定値のないパラメータの列がないときは、1行も実行せずに止まります。
- パラメータにない列（備考など）は実行に使わず、`results.csv` にそのまま残します。
- 空のセルは「指定なし」です。既定値があれば使い、必須で既定値がなければその行だけ `NG` になります。
- 全部のセルが空の行は飛ばします。`results.csv` にも入りません。
- `params` を書いていないアクションには、全部の列をパラメータとして渡します。

## 終了コード

| コード | 意味 |
| --- | --- |
| 0 | 実行した行が全部成功した（`--limit` の残りは数えない）。`--dry-run` では問題なし |
| 1 | 失敗した行がある（続けて失敗して止まったときも）。`--dry-run` では列、必須セル、環境変数のどれかに問題がある |
| 2 | 一覧表や llms.txt を読めない、必須の列がない、確認で断った、`--yes` がないなどで、実行を始めなかった |
| 130 | Ctrl+C で止めた |
