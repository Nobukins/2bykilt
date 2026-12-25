# ネットにつながらない Windows に入れる

依存ライブラリを含む一式を zip で受け取り、ネットなしで入れます。ブラウザは、入っている Microsoft Edge を使います。

## 必要なもの

- 64ビット（x64）の Windows
- Python 3.12、3.13、3.14 のどれか（一式には入っていません）
- Microsoft Edge

zip は Python の版ごとに分かれています。`py3.13` と付いた zip は Python 3.13 専用です。

## 1. 一式を受け取る（ネットにつながる PC）

正式版はまだ公開していません。いまは、GitHub にログインして[配布物を作るワークフロー](https://github.com/Nobukins/2bykilt/actions/workflows/release.yml?query=event%3Aworkflow_dispatch)の成功した実行を開き、Artifacts から使う Python の版を選びます。Artifacts は一定の期間で消えます。

受け取ったファイルを展開すると、次の2つが入っています。

- `2bykilt-<版>-windows-x64-py<Pythonの版>.zip`: 一式
- 同じ名前に `.sha256` が付いたファイル: 一式の SHA-256

この zip がこのリポジトリのワークフローで作られ、書き換えられていないことを、[GitHub CLI](https://cli.github.com/) で確かめます。

```powershell
gh attestation verify (Get-Item 2bykilt-*.zip).FullName --repo Nobukins/2bykilt
```

証明が付くのは、ワークフローを手で動かした実行だけです。PR の検査で作ったものには付きません。

## 2. 中身を確かめる（入れる PC）

zip を移したら、SHA-256 が `.sha256` のファイルと同じかを確かめ、展開します。

```powershell
(Get-FileHash (Get-Item 2bykilt-*.zip)).Hash
Get-Content 2bykilt-*.zip.sha256
Expand-Archive (Get-Item 2bykilt-*.zip).FullName C:\2bykilt
cd C:\2bykilt
```

| ファイル | 中身 |
| --- | --- |
| `wheels/` | 2bykilt と依存ライブラリ |
| `sbom.cdx.json` | 部品表（CycloneDX 形式）。部品の名前、版、ライセンス |
| `SHA256SUMS.txt` | 入っている全ファイルの SHA-256 |
| `llms.txt` | 動作確認用の操作 |
| `offline.md`、`SECURITY.md`、`LICENSE` | この手順書、脆弱性の連絡方法、ライセンス |

展開した後のファイルも確かめるときは、次を実行します。何も出なければ一致しています。

```powershell
Get-Content SHA256SUMS.txt | ForEach-Object {
  $hash, $file = $_ -split "  ", 2
  if ((Get-FileHash $file).Hash -ne $hash) { "中身が違います: $file" }
}
```

## 3. 入れて動かす

```powershell
python -m venv venv
venv\Scripts\python -m pip install --no-index --find-links wheels 2bykilt

# 使うブラウザを Edge にする
$env:PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH = "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"

venv\Scripts\bykilt list
venv\Scripts\bykilt run check
```

`ok  check` と出れば完了です。`--no-index` を付けているので、pip は外へ取りに行きません。

Edge の指定は、その PowerShell を閉じると消えます。ずっと使うときは次を1回実行し、PowerShell を開き直します。

```powershell
setx PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH "$env:PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"
```

## 導入前に情報システム部門に確かめること

- **Edge のリモートデバッグ**: 2bykilt は Edge をリモートデバッグの機能で動かします。グループポリシー [`RemoteDebuggingAllowed`](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-policies/remotedebuggingallowed) が無効の PC では動きません（`DevTools remote debugging is disallowed by the system admin` と出て止まります）。無効を勧めるセキュリティ基準（CIS Benchmark など）もあるので、最初に確かめてください。無効なら、2bykilt を使う PC だけ有効にできるかの相談が要ります。
- **実行できるプログラムの制限**: AppLocker などで制限しているなら、`venv` の中の `python.exe`、`bykilt.exe`、`node.exe`（`venv\Lib\site-packages\playwright\driver`）の許可が要ります。`bykilt.exe` に署名はありません。代わりに `venv\Scripts\python -m bykilt` でも動きます。

## Edge で確かめたこと

変更のたびに、Windows Server 2025 に入っている実物の Edge で、Playwright のブラウザも ffmpeg もない状態にして、次を自動で確かめています。

- 記録した操作の再生（画面あり、画面なし）。文字の入力、環境変数からのパスワード、選択、ファイルの添付、ダウンロード
- 普通の操作（`browser-control`）。入力、選択、添付、ダウンロード、表の CSV 保存、画面の写真、[開けるサイトの制限](https://github.com/Nobukins/2bykilt/blob/2bykilt/docs/llms-txt.md)
- [ログイン状態](https://github.com/Nobukins/2bykilt/blob/2bykilt/docs/login.md)の保存と使い回し

相手は練習用のページです。実際の業務サイト、Windows 10 や 11 の PC、会社のポリシーがかかった Edge では確かめていないので、導入する PC で先に1件試してください。

開けるサイトを制限すると、`blocked-domains.log` や失敗の理由に、業務サイトと関係のない `edge.microsoft.com` などが出ることがあります。Edge 自身が裏で行う通信を止めた記録で、操作は続きます。危険なサイトを見分ける SmartScreen の問い合わせ（`nav-edge.smartscreen.microsoft.com`）も止まるので、許すサイトには信頼できるものだけを書いてください。

## 使えないもの

- 録画: ffmpeg を入れていないので、録画なしで実行します。結果に `recording-skipped.log` が残ります。
- 操作の記録（`bykilt record`）: Playwright の Chromium が要ります。ネットにつながる PC で記録し、`llms.txt` と `myscript` を移してください。記録した操作は、手順3で指定した Edge で再生します。前の版で記録したスクリプトは、先に[一度だけ変換](https://github.com/Nobukins/2bykilt/blob/2bykilt/docs/record.md#前の版で記録したスクリプト)してください。
- `git-script` と、外の `llms.txt` の取り込み: 接続先に届かなければ失敗します。
- AI からの呼び出し（MCP）: 必要な部品を一式に入れていません。

## 更新と削除

新しい一式を別のフォルダに展開し、同じ手順で入れます。自分の `llms.txt` と `artifacts` は移してください。消すときはフォルダごと削除し、`setx` を使ったなら環境変数も消します。
