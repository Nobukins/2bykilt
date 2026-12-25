# 金融の実例

画面を読むだけの仕事を2つ、架空の練習用サイト（`site/`）で試せます。会社、契約、金利はすべて架空です。

| 実例 | すること | 残るもの |
|---|---|---|
| `finance-inquiry` | 契約番号で照会する | 結果画面の画像、照会結果と契約内容の JSON |
| `finance-rates` | 公開ページの金利とお知らせを読み取る | 画面の画像、基準日と金利とお知らせの JSON |

導入を相談するときの資料は [審査用の表](../../docs/finance/review.md) と [8週間の試験導入計画](../../docs/finance/pilot.md) です。

## 動かす

先に [はじめかた](../../README.md#はじめかた) の手順1で 2bykilt を入れます。次に、練習用サイトを動かします。このターミナルは開いたままにします。

```bash
python -m http.server 8766 --bind 127.0.0.1 --directory examples/finance/site
```

別のターミナルで、2bykilt のフォルダから実行します。

```bash
bykilt --llms examples/finance/llms.txt run finance-inquiry --number 0000001
bykilt --llms examples/finance/llms.txt run finance-rates
```

`ok` の下に、保存したファイルの場所が出ます。

## 何件もまとめて照会する

一覧表の1行が1回の照会になります。結果の一覧は `artifacts/batch/` の `results.csv` に残ります。

```bash
bykilt --llms examples/finance/llms.txt batch finance-inquiry --csv examples/finance/inquiry.csv
```

`ok` は「照会の操作が最後まで動いた」という意味です。該当する契約がないときも `ok` で、JSON の照会結果が「該当なし」になります。

Excel は `0000001` を `1` に変えて保存することがあります。番号の列は「文字列」にしてから入力し、保存した後の値を確かめてください。

## 毎日取り出す

2bykilt には予約実行の機能がありません。Windows のタスク スケジューラか cron に `finance-rates` のコマンドを登録します。実行するたびに新しいフォルダへ保存するので、前の日の結果は上書きされません。前回との差を知らせる機能もないので、見比べるのは人か別の仕組みです。

## 自分の仕事に合わせるとき

- 実在の顧客の情報で試す前に、結果の置き場所と消す時期を決めてください。渡した契約番号は `result.json` に、画面の内容は画像と JSON に、そのままの形で残ります。
- パラメータに `secret: true` を付けると、`result.json` では `***` になります。画面に出た内容は、画像と JSON に残ります（[証跡](../../docs/evidence.md)）。
- `effect: read` は、読むだけの操作だという書いた人の申告です。2bykilt は中身を調べません。
- 相手のサイトの利用規約で、自動操作が禁止されていないか確かめてください。
- `url` と `selector` の変え方は [仕事の実例](../README.md#自分の仕事に合わせる) と同じです。
