"""ログインした状態を、本人だけが読める場所に期限つきで保存し、以後の実行で使う（bykilt login）。"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from bykilt.actions import Action, ActionError
from bykilt.evidence import MASK

DEFAULT_HOURS = 8
MAX_HOURS = 24 * 30
_NAME = re.compile(r"[\w.-]{1,64}")
_SHORTEST_TOKEN = 16  # これより短い値は、画面の普通の文字と区別できない


@dataclass
class Login:
    name: str
    url: str
    sites: list[str]
    hours: int
    expires: float = 0.0
    state: dict[str, Any] | None = field(default=None, repr=False)  # None は、期限が切れて中身を消したもの
    profile: str | None = None  # 「chrome/Profile 1」。普段のブラウザを使うとき。state には拡張機能の鍵だけが入る

    @property
    def usable(self) -> bool:
        # 残りが保存した時間より長いのは、PCの時計が戻されたとき
        return self.state is not None and 0 < self.expires - time.time() <= self.hours * 3600 + 60

    @property
    def until(self) -> str:
        return datetime.fromtimestamp(self.expires).strftime("%Y-%m-%d %H:%M")

    @property
    def how(self) -> str:
        """一覧に出す、使い方の種類。"""
        if not self.profile:
            return "専用のブラウザ"
        from bykilt.profile import label

        if self.state is None:
            return label(self.profile)
        return f"{label(self.profile)}、{'許可を省く' if self.state.get('token') else '毎回許可する'}"

    def clean(self, text: str) -> str:
        """ログイン情報の値が混じっていたら伏せる。"""
        for form in self._token_forms:
            text = text.replace(form, MASK)
        return text

    @cached_property
    def _token_forms(self) -> list[str]:
        """伏せる値の、そのままの形と、URL・HTML・JSON の中での形。長いものから伏せる。"""
        forms: set[str] = set()
        for token in _tokens(self.state) if self.state else ():
            forms |= {token, quote(token), quote(token, safe=""), html.escape(token), html.escape(token, quote=False)}
            forms.add(json.dumps(token)[1:-1])
        return sorted(forms, key=len, reverse=True)


def folder() -> Path:
    """リポジトリの外の、本人のフォルダ。"""
    if os.name == "nt":
        # 別のPCへ同期される AppData\Roaming は使わない
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "bykilt" / "logins"
    return Path.home() / ".bykilt" / "logins"


def check_name(name: Any) -> str:
    if isinstance(name, (str, int)) and not isinstance(name, bool) and _NAME.fullmatch(str(name)):
        return str(name)
    raise ActionError(f"ログインの名前は、文字、数字、_ . - で64文字までです（パラメータは使えません）: {name!r}")


def _path(name: str) -> Path:
    # 大文字小文字の区別や使えない名前がOSで違うので、ファイル名には指紋を使う
    return folder() / f"{hashlib.sha256(name.encode('utf-8')).hexdigest()[:32]}.login"


def save(login: Login) -> None:
    data = json.dumps(asdict(login), ensure_ascii=False).encode("utf-8")
    path = _path(login.name)
    try:
        if os.name == "nt":
            data = _dpapi(data, protect=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            path.parent.chmod(0o700)
        # ホームフォルダごとGitで管理している人もいる
        (path.parent / ".gitignore").write_text("*\n", encoding="utf-8")
        fd, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")  # 初めから本人だけが読める権限で作られる
        try:
            with os.fdopen(fd, "wb") as fh:
                _check_private(Path(temp))
                fh.write(data)
            os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise
    except OSError as e:
        raise ActionError(f"ログイン「{login.name}」を保存できませんでした: {path.parent}（{e.strerror}）") from e


def _check_private(path: Path) -> None:
    if os.name == "nt":
        return  # 中身を本人のアカウントで暗号化しているので、ファイルの権限には頼らない
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ActionError(f"ほかの人も読める状態なので、ログインの保存先として使えません: {path}")


def _read(path: Path) -> Login:
    _check_private(path)
    data = path.read_bytes()
    try:
        return Login(**json.loads(_dpapi(data, protect=False) if os.name == "nt" else data))
    except (OSError, ValueError, TypeError):
        raise ActionError(
            f"保存したログインを読めません（壊れているか、別の人か別のPCで保存したもの）: {path}\n"
            "  bykilt logout --all で消し、ログインし直してください"
        ) from None  # 元のエラーには中身が載ることがある


def find(name: str) -> Login | None:
    """保存したログイン。期限が切れていれば、その場で中身を消す。"""
    path = _path(name)
    return _drop_expired(_read(path)) if path.exists() else None


def _drop_expired(login: Login) -> Login:
    if login.state is not None and not login.usable:
        login.state = None
        save(login)
    return login


def saved() -> Iterator[Login | ActionError]:
    for path in sorted(folder().glob("*.login")):
        try:
            yield _drop_expired(_read(path))
        except ActionError as e:
            yield e


def remove(name: str | None) -> int:
    """消した数を返す。None ならすべて消す。読めなくなったものも消せる。"""
    paths = [_path(name)] if name is not None else [*folder().glob("*.login"), *folder().glob("*.tmp")]
    count = 0
    for path in paths:
        try:
            path.unlink()
            count += 1
        except FileNotFoundError:
            pass
        except OSError as e:
            raise ActionError(f"消せませんでした: {path}（{e.strerror}）") from e
    return count


def for_action(action: Action, urls: list[str]) -> Login | None:
    """操作の login: に書いたログイン。使えないときは、ブラウザを開く前に理由を知らせる。"""
    if "login" not in action.raw:
        return None
    name = check_name(action.raw["login"])  # パラメータは埋め込まない。呼ぶ側がログインを選べてしまう
    login = find(name)
    if login is None:
        raise ActionError(
            f"{action.name}: ログイン「{name}」が保存されていません。\n"
            f"  先に bykilt login {name} --url ログイン画面のURL を実行してください"
        )
    if not login.usable:
        raise ActionError(
            f"{action.name}: ログイン「{name}」の期限が切れています（{login.until} まで）。\n"
            f"  bykilt login {name} でログインし直してください"
        )
    source = action.raw.get("source")
    if source and outside(login, str(source)):
        raise ActionError(
            f"{action.name}: ほかのサイトから取り込んだ操作には、ログイン「{name}」を使えません（取り込み元: {source}）。\n"
            "  手順を確かめて使うときは、llms.txt のこの操作から source の行を消してください"
        )
    for url in urls:
        problem = outside(login, url)
        if problem:
            raise ActionError(f"{action.name}: ログイン「{name}」は {', '.join(login.sites)} 専用です。{problem}")
    return login


def outside(login: Login, url: str) -> str | None:
    from bykilt.browser import url_problem

    problem = url_problem(url, [login.sites])
    if not problem and urlsplit(login.url).scheme == "https" and urlsplit(url).scheme == "http":
        return f"暗号化されない http:// では使えません: {url}"
    return problem


def sign_in(
    name: str, url: str | None, extra_sites: list[str], hours: int | None, profile: str | None = None, no_ask: bool = False
) -> Login:
    """画面にブラウザを出し、人がログインし終えたら状態を保存する。profile があれば、普段のブラウザを使う約束を保存する。"""
    from playwright.sync_api import Error, sync_playwright

    from bykilt.browser import domain_rules, launch_options, parse_domains, site_gate, url_problem

    check_name(name)
    if hours is not None and hours > MAX_HOURS:
        raise ActionError(f"--hours は {MAX_HOURS}（30日）までです")
    if url is None:
        before = find(name)
        if before is None:
            raise ActionError(f"ログイン「{name}」は初めてです。--url でログイン画面のURLを指定してください")
        url, sites, hours, profile = before.url, before.sites, hours or before.hours, profile or before.profile
    else:
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = None
        if not host or urlsplit(url).scheme not in ("http", "https"):
            raise ActionError(f"--url は https:// から書いてください: {url}")
        sites = parse_domains([host], "--url")
    if extra_sites:
        sites = list(dict.fromkeys([*sites, *parse_domains(extra_sites, "--site")]))
    rules = domain_rules(Action(name, ""))
    problem = url_problem(url, rules)
    if problem:
        raise ActionError(problem)
    if not sys.stdin.isatty():
        raise ActionError("ログインは人が画面で行います。ターミナルから実行してください")
    if profile:
        return _use_profile(Login(name, url, sites, hours or DEFAULT_HOURS), profile, rules, no_ask)
    if no_ask:
        raise ActionError("--no-ask は、--profile と一緒に使います")

    with sync_playwright() as p, site_gate(rules) as gate:
        browser = p.chromium.launch(**launch_options(False), **(gate.launch_options() if gate else {}))
        try:
            context = browser.new_context(no_viewport=True)
            context.on("dialog", lambda dialog: None)  # 受け取り手がないと自動で閉じられ、人が答えられない
            page = context.new_page()
            try:
                page.goto(url, wait_until="commit")
            except Error as e:
                raise ActionError(f"ログイン画面を開けませんでした: {str(e).splitlines()[0]}") from None
            _wait_for_person(name, sites)
            try:
                state = context.storage_state()
            except Error:
                raise ActionError("ブラウザが先に閉じられたので保存していません。開いたまま Enter を押してください") from None
        finally:
            try:
                browser.close()
            except Error:  # 人が先に閉じたか、Ctrl+C でブラウザも止まった
                pass
    kept, others = _only(state, sites)
    if not kept["cookies"] and not kept["origins"]:
        if gate and gate.blocked:
            raise ActionError(f"許していないサイトが必要なため、ログインできませんでした: {', '.join(gate.blocked)}")
        hint = f"\n  ほかのサイトの情報はありました: {', '.join(others[:10])}\n  使うサイトなら --site で足してください" if others else ""
        raise ActionError(f"{', '.join(sites)} のログイン情報が見つからないので、保存していません。{hint}")
    hours = hours or DEFAULT_HOURS
    login = Login(name, url, sites, hours, time.time() + hours * 3600, kept)
    save(login)
    return login


def _use_profile(login: Login, choice: str, rules: list[list[str]], no_ask: bool) -> Login:
    """何が使えるようになるかを見せて確かめ、一度つないで、ログイン済みの画面が出ることを人が見てから保存する。"""
    import getpass

    from playwright.sync_api import Error, sync_playwright

    from bykilt import profile

    login.profile = profile.choose(choice)
    refused = profile.problem(login, rules, [])
    if refused:
        raise ActionError(refused)
    print(f"普段お使いの {profile.label(login.profile)}を、ログインしたまま操作に使います。")
    print(f"  使う操作: llms.txt に login: {login.name} と書いたものだけ（今から{login.hours}時間）")
    print(f"  操作するサイト: {', '.join(login.sites)} だけ")
    print("  知っておくこと: 拡張機能の仕組みの上では、このプロファイルでログイン中のすべてのサイトに手が届きます。")
    print("  Cookie やパスワードは写しません。操作は、サイトの記録では自分がしたことになります。")
    if no_ask:
        print("  毎回の許可を省きます。鍵をこのPCに保存するので、期限まで、確認なしで実行できるようになります。")
    try:
        if input("続けますか？ [y/N] ").strip().lower() not in ("y", "yes"):
            raise ActionError("やめました。何も保存していません")
        token = ""
        if no_ask:
            print("ブラウザで拡張機能（Playwright Extension）のアイコンを押し、Token の欄の文字を写して、ここに貼ってください。")
            token = getpass.getpass("Token（画面には出ません）: ").strip().rpartition("=")[2]
            if not re.fullmatch(r"[\w-]{20,200}", token):
                raise ActionError("拡張機能の Token の形ではありません。何も保存していません")
        login.state = {"cookies": [], "origins": [], "token": token}
        with sync_playwright() as p, profile.connect(p, login) as (_, page):
            try:
                page.goto(login.url, wait_until="commit")
            except Error as e:
                raise ActionError(login.clean(f"画面を開けませんでした: {str(e).splitlines()[0]}")) from None
            print("新しいタブを開きました。ログインを求められたら、ふつうにログインしてください。")
            print("ログインした後の画面が出たら、タブは開いたまま、ここで Enter を押してください。やめるときは Ctrl+C です。")
            input()
            try:
                page.wait_for_timeout(1)  # 待っている間に移った先を受け取る
                profile.wait_for_site(page, login, 5000)
            except Error:
                raise ActionError("タブが先に閉じられたので保存していません。開いたまま Enter を押してください") from None
    except (EOFError, KeyboardInterrupt):
        raise ActionError("やめました。何も保存していません") from None
    login.expires = time.time() + login.hours * 3600
    save(login)
    return login


def _wait_for_person(name: str, sites: list[str]) -> None:
    print(f"開いたブラウザでログインしてください（{', '.join(sites)} の状態だけを「{name}」として保存します）。")
    print("ログインした後の画面が出たら、ブラウザは開いたまま、ここで Enter を押してください。やめるときは Ctrl+C です。")
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        raise ActionError("やめました。何も保存していません") from None


def _only(state: Any, sites: list[str]) -> tuple[dict[str, Any], list[str]]:
    """使うサイトに送られる分だけを残す。共通ログイン基盤などの、より広く使える情報は持たない。"""
    from bykilt.browser import _allowed

    def sent(domain: str) -> bool:
        if _allowed(domain.lstrip("."), [sites]):
            return True
        return domain.startswith(".") and any(s.removeprefix("*").endswith(domain) for s in sites)

    cookies = [c for c in state["cookies"] if sent(c["domain"])]
    hosts = {o["origin"]: urlsplit(o["origin"]).hostname or "" for o in state["origins"]}
    origins = [o for o in state["origins"] if _allowed(hosts[o["origin"]], [sites])]
    others = {c["domain"].lstrip(".") for c in state["cookies"] if c not in cookies}
    others |= {hosts[o["origin"]] for o in state["origins"] if o not in origins}
    return {"cookies": cookies, "origins": origins}, sorted(others)


def _tokens(state: dict[str, Any]) -> Iterator[str]:
    """伏せる値。Cookie と localStorage の値のうち、鍵らしい長さのもの（JSON なら中の値も）。"""
    values: list[Any] = [c["value"] for c in state["cookies"]]
    values += [state["token"]] if state.get("token") else []
    values += [item["value"] for o in state["origins"] for item in o["localStorage"]]
    while values:
        value = values.pop()
        if isinstance(value, (dict, list)):
            values += value.values() if isinstance(value, dict) else value
        elif isinstance(value, str) and len(value) >= _SHORTEST_TOKEN and not value.startswith(("http://", "https://")):
            yield value
            if value[0] in "{[":
                try:
                    values.append(json.loads(value))
                except (ValueError, RecursionError):
                    pass


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Windows の、本人のアカウントでしか戻せない暗号化（DPAPI）。"""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("kernel32").LocalFree
    local_free.argtypes, local_free.restype = [ctypes.c_void_p], ctypes.c_void_p
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    pointer, blob = ctypes.c_void_p, ctypes.POINTER(Blob)
    call.argtypes = [blob, pointer, pointer, pointer, pointer, wintypes.DWORD, blob]
    call.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(data, len(data))
    source, target = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), Blob()
    no_dialog = 1  # CRYPTPROTECT_UI_FORBIDDEN
    if not call(ctypes.byref(source), None, None, None, None, no_dialog, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        local_free(target.data)
