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

## Edge だけの PC で再生する

Playwright の Chromium を入れられない PC では、使うブラウザの実行ファイルを環境変数 `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` に指定すると、記録した操作もそのブラウザで再生します。Windows の PowerShell で Edge を使う例です。

```powershell
$env:PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
bykilt run search
```

- 指定しなければ、Playwright の Chromium で再生します。
- 録画に使う ffmpeg がない PC では、録画なしで実行し、結果に `recording-skipped.log` を残します。
- 指定できるのは Chromium 系のブラウザ（Edge、Chrome など）です。
- Windows の実物の Edge で、入力、選択、ファイルの添付、ダウンロードの再生を、変更のたびに自動で確かめています。
- 記録（`bykilt record`）には Playwright の Chromium が要ります。記録は別の PC で行い、`llms.txt` と `myscript` を移してください。

### 前の版で記録したスクリプト

記録し直す必要はありませんが、そのままではこの指定が効きません。登録済みの名前とスクリプトを指定して、一度だけ変換してください。

```bash
bykilt record https://example.com --name search --from-script myscript/recorded/search.py
```

`アクション 'search' はもうあります` と出て終わりますが、スクリプトの更新は済んでいて、`llms.txt` は変わりません。スクリプトの中身が変わるので、[承認](approve.md)した操作だけを動かしている場合は、承認もやり直してください。

## 前に記録したスクリプトを取り込む

```bash
bykilt record https://example.com --name old-flow --from-script path/to/old_flow.py
```

指定したファイルそのものを書き換えます。`launch()` や `new_context()` に付いている引数は残したまま、画面なしの実行、使うブラウザ、録画の設定が効くようにします。

`llms.txt` が Markdown 形式のときなど、自動で追記できない場合は、足す内容を表示して止まります。
