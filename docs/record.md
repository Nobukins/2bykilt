# 記録した操作を、値を変えて使い回す

`bykilt record` で一度記録すると、入力した検索語や氏名を変えて何度でも実行できます。

```bash
bykilt record https://example.com --name search   # ブラウザで操作して、閉じる
bykilt run search                                 # 記録したときの値で実行
bykilt run search --q "経費精算"                  # 値を変えて実行
```

パラメータの名前は `bykilt list` で確認できます。

## 記録のあとに変わること

記録中に文字を入力した欄、選択肢を選んだ欄、ファイルを添付した欄は、それぞれパラメータになります。記録した値は既定値として残ります。`llms.txt` にはこう書かれます。

```yaml
  - name: search
    type: script
    description: "codegen で記録 (https://example.com)"
    params:
      - name: q
        default: "業務効率化"
        description: "input[name=\"q\"]"
    command: "python myscript/recorded/search.py --q=${params.q}"
```

名前は、欄のラベルやセレクタの英数字から作ります。日本語だけのラベルからは作れないので `input`、`input_2` のようになり、元のラベルは `description` に入ります。

記録したスクリプトは単独でも動きます（`python myscript/recorded/search.py --q=経費精算`）。

## 名前を変える

次の3か所を同じ名前にそろえてください。

- `llms.txt` の `params` と `command`
- スクリプトの `BYKILT_PARAMS`
- スクリプトの `bykilt_values["名前"]`

## パスワード

パスワード、暗証番号、ワンタイムコード、カード番号の欄だと分かる入力は、記録した値を消し、環境変数から読む形に変えます。同じ値を入れたほかの欄も同じ扱いです。環境変数の名前は、記録の直後と `bykilt list` に出ます。

```bash
read -rs BYKILT_LOGIN_PASSWORD && export BYKILT_LOGIN_PASSWORD   # 入力は画面にも履歴にも残らない
bykilt run login
```

値がないときは、ブラウザを開く前に、足りない環境変数の名前を出して止まります。

見分ける手がかりは、欄のラベルとセレクタの文字だけです。`#field2` のような名前の欄に入れたパスワードは見分けられず、既定値として残ります。ログインを記録したときは、共有やコミットの前に、スクリプトと `llms.txt` を開いて確かめてください。

## 前に記録したスクリプトを取り込む

```bash
bykilt record https://example.com --name old-flow --from-script path/to/old_flow.py
```

指定したファイルそのものを書き換えます。`launch()` や `new_context()` に付いている引数は残したまま、画面なしの実行と録画の設定が効くようにします。

`llms.txt` が Markdown 形式のときなど、自動で追記できない場合は、足す内容を表示して止まります。
