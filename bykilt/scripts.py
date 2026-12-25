"""script / git-script を子プロセスとして動かす。"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from bykilt.actions import GIT_SCRIPT, Action, ActionError, fill
from bykilt.browser import ALLOW_ENV, domain_rules

CACHE = Path(os.environ.get("BYKILT_CACHE", Path.home() / ".cache" / "bykilt"))
# UTF-8 で出力しないコマンド（Windows の標準コマンドなど）の文字コード
LEGACY_ENCODING = "oem" if os.name == "nt" else "utf-8"


def run_script(
    action: Action, params: dict[str, str], run_dir: Path, headless: bool, root: Path, record_video: bool = True
) -> list[str]:
    _refuse_if_limited(action)
    if "login" in action.raw:  # 黙って無視すると、ログインなしの画面で動いてしまう
        raise ActionError(
            f"{action.name}: {action.type} の操作では login を使えないので、実行しませんでした。"
            "ログイン状態を使うには、browser-control の操作に書き換えてください"
        )
    raw = action.raw
    command = raw.get("command")
    if not command:
        raise ActionError(f"{action.name}: command がありません")
    cwd = root
    save_to = str(run_dir.resolve())  # 別のフォルダ（cwd）で動くので、相対パスのままでは違う場所を指す
    extra = {"template": str(raw.get("template", "")), "script": str(raw.get("script", ""))}
    if action.type == GIT_SCRIPT:
        cwd = checkout(str(raw["git"]), str(raw.get("version", "main")))
        extra["script_path"] = str(raw.get("script_path", ""))
    # 先に分割してから埋め込むので、空白を含む値も1つの引数のまま渡る
    tokens = _split(command)
    argv = [fill(tok, params, extra) for tok in tokens]
    _check_pytest_values(action, tokens, argv)
    # 隣の __pycache__ は、元のファイルと中身が違っていても読まれるので使わない。承認したコードをいつも読み直す
    compiled = str(CACHE / "pycache")
    if argv and argv[0] in ("python", "python3"):
        argv[:1] = [sys.executable, "-X", f"pycache_prefix={compiled}"]
    env = dict(os.environ)
    env.update(
        RECORDING_PATH=save_to,
        BYKILT_RUN_DIR=save_to,
        BYKILT_HEADLESS="1" if headless else "0",
        BYKILT_BROWSER_TYPE="chromium",
        PYTHONPYCACHEPREFIX=compiled,
    )
    # Windows の Python は既定で UTF-8 を使わないので、日本語の出力やファイルが OS によって変わらないようにする
    env.setdefault("PYTHONUTF8", "1")
    log = run_dir / "output.log"
    try:
        with log.open("wb") as fh:
            proc = subprocess.run(
                argv, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT, timeout=raw.get("timeout") or None
            )
    finally:
        _to_utf8(log)
        if not record_video:
            _drop_recordings(run_dir)
    if proc.returncode != 0:
        tail = log.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise ActionError(f"{action.name}: 終了コード {proc.returncode}\n{tail}")
    return [str(log)]


def _check_pytest_values(action: Action, tokens: list[str], argv: list[str]) -> None:
    """pytest は @ で始まる値をファイルに書かれた引数として、- で始まる値を指定として読むので、渡さない。"""
    if not any(re.fullmatch(r"(.*[/\\])?(pytest|py\.test)(\.exe)?", tok, re.I) for tok in tokens):
        return
    for token, value in zip(tokens, argv):
        if token.startswith("${params.") and value.startswith(("@", "-")):
            raise ActionError(f"{action.name}: @ や - で始まる値は、pytest に渡せません: {value}")


def _refuse_if_limited(action: Action) -> None:
    """スクリプトの通信先は見張れないので、開けるサイトの制限がかかっているときは動かさない。"""
    if not domain_rules(action):  # 制限の書き間違いも、ここで断られる
        return
    found = [f"環境変数 {ALLOW_ENV}"] if ALLOW_ENV in os.environ else []
    if "allow_domains" in action.raw:
        found.append("この操作の allow_domains")
    raise ActionError(
        f"{action.name}: 開けるサイトの制限（{'と、'.join(found)}）があるので、実行しませんでした。"
        f"{action.type} の操作（bykilt record で記録した操作も含む）は、どのサイトへ通信するかを bykilt から制限できません。"
        "制限したまま使うには、browser-control の操作に書き換えてください"
    )


def _drop_recordings(run_dir: Path) -> None:
    """Playwright が付ける名前の録画だけを消す。

    記録したスクリプトは、結果の保存先（BYKILT_RUN_DIR）があると必ず録画する。保存先は写真などにも使うので
    渡さないわけにはいかず、終わってから消す。
    """
    for video in run_dir.glob("page@*.webm"):
        try:
            video.unlink()
        except OSError as e:
            print(f"警告: 録画を消せませんでした: {video}（{e.strerror}）", file=sys.stderr)


def _split(command: str, windows: bool = os.name == "nt") -> list[str]:
    """コマンドを引数に分ける。Windows では \\ をパスの区切りとしてそのまま残す。"""
    if not windows:
        return shlex.split(command)
    lexer = shlex.shlex(command, posix=True, punctuation_chars=False)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    return list(lexer)


def _to_utf8(log: Path) -> None:
    """UTF-8 でない行だけを LEGACY_ENCODING として読み直し、ログ全体を UTF-8 にそろえる。"""
    data = log.read_bytes()
    try:
        data.decode("utf-8")
        return
    except UnicodeDecodeError:
        pass
    lines = []
    for line in data.split(b"\n"):
        try:
            lines.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            lines.append(line.decode(LEGACY_ENCODING, errors="replace"))
    log.write_bytes("\n".join(lines).encode("utf-8"))


def checkout(url: str, version: str) -> Path:
    if not url.startswith("https://"):
        raise ActionError(f"git は https:// の URL だけ使えます: {url}")
    dest = CACHE / "git" / hashlib.sha1(f"{url}@{version}".encode()).hexdigest()[:16]
    if len(version) in (40, 64) and set(version) <= set("0123456789abcdef"):
        # clone --branch はコミットを受け付けない。同じ名前のブランチやタグに化けないよう、番号の一致も確かめる
        git = ["git", "-C", str(dest)]
        if not (dest / ".git").exists():
            dest.mkdir(parents=True, exist_ok=True)
            subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "fetch", "-q", "--depth", "1", url, version], check=True)
        subprocess.run([*git, "checkout", "-q", "--force", "--detach", version], check=True)
        subprocess.run([*git, "clean", "-ffdxq"], check=True)  # 前の実行で残ったファイルを混ぜない
        head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        if head != version:
            raise ActionError(f"指定したコミットではないものが取れました: {version}（実際は {head}）")
        return dest
    if (dest / ".git").exists():
        subprocess.run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", version], check=True)
        subprocess.run(["git", "-C", str(dest), "checkout", "-q", "FETCH_HEAD"], check=True)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", version, url, str(dest)], check=True)
    return dest
