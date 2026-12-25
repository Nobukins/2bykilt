---
name: verify-2bykilt
description: 2bykilt の変更が本当に動くかを確かめ、証拠を残す。コードを変えた後、PR を出す前、「動くか確かめて」と頼まれたときに使う。
---

# 2bykilt を確かめる

リポジトリの一番上のフォルダで行う。外のサイトにはつながない。

## 1. 準備（初回だけ）

```bash
python -m venv .venv
. .venv/bin/activate              # Windows は .venv\Scripts\activate
pip install -e ".[dev]"
python -m playwright install chromium
```

Chromium をダウンロードできない環境では、入っている Chrome か Chromium の実行ファイルを `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` に指定する。ただし記録したスクリプトはこの指定を見ないので、`test_adapted_script_runs_in_chromium` だけは失敗する。このテストは CI の結果で確かめ、報告にもそう書く。

## 2. 通しで確かめる

```bash
python .claude/skills/verify-2bykilt/verify.py
```

テストを全部流し、`bykilt ui` を起動し、練習用のページを相手に、画面の「実行」を本物のブラウザで押す。成功なら終了コード 0、どこかで失敗すれば 1。

証拠は `artifacts/verify/<時刻>/` に残る。

- `report.md`: 合否のまとめ
- `tests.log`: テストの出力
- `ui-index.png`、`ui-result.png`: 実行前と実行後の画面
- `artifacts/runs/`: 操作の結果（`result.json`、画面の写真、取り出した内容、録画）

## 3. 変えたところを確かめる

2 は基本の動きしか見ない。頼まれた「確かめ方」を、使う人と同じ入口（コマンドか画面）で試す。わざと失敗する場合も 1 つ試す。

## 4. 報告する

- `ui-result.png` を自分の目で見てから、成功と言う。
- PR に、流したコマンド、結果、試した「確かめ方」を書く。`artifacts/` は Git に入れない。
- 失敗や、試せなかったことは、そのまま書く。同じ失敗を直すときは、落ちたテストだけを流し直す。
