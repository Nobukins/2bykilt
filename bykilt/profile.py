"""普段使っている Chrome や Edge のプロファイルに、公式の拡張機能を通してつなぐ（bykilt login --profile）。

プロファイルの中身（Cookie や鍵）は写さない。本人のブラウザの中に新しいタブを開き、そのタブだけを操作する。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from bykilt.actions import ActionError
from bykilt.session import Login, outside

BROWSERS = {"chrome": "Chrome", "msedge": "Edge"}
EXTENSION_URL = "https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm"
ASK_SECONDS = 120  # 人が Allow を押すのを待つ時間
TOKEN_SECONDS = 30
_FOLDERS = {
    "nt": {"chrome": "Google/Chrome/User Data", "msedge": "Microsoft/Edge/User Data"},
    "darwin": {"chrome": "Google/Chrome", "msedge": "Microsoft Edge"},
    "linux": {"chrome": "google-chrome", "msedge": "microsoft-edge"},
}


def _data_folder(browser: str) -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / _FOLDERS["nt"][browser]
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / _FOLDERS["darwin"][browser]
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / _FOLDERS["linux"][browser]


def _endpoint(profile: str) -> str:
    browser, directory = profile.split("/", 1)
    return f"extension://{browser}/{quote(directory, safe='')}"


def profiles(browser: str) -> dict[str, str]:
    """プロファイルのフォルダ名と、ブラウザに出ている名前。"""
    try:
        state = json.loads((_data_folder(browser) / "Local State").read_text(encoding="utf-8"))
        return {str(k): str(v.get("name") or k) for k, v in state["profile"]["info_cache"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def choose(value: str) -> str:
    """--profile の指定を「chrome/Profile 1」の形にする。どれか決まらないときは、選ばずに一覧を見せる。"""
    browser, _, directory = value.partition("/")
    if browser not in BROWSERS:
        raise ActionError(f"--profile は chrome か msedge から書きます（例: --profile \"chrome/Profile 1\"）: {value}")
    found = profiles(browser)
    # 初めて開いた直後は一覧がまだ書かれていないので、フォルダがあればそれを使う
    named = directory and not re.search(r"[/\\]|^\.+$", directory) and (_data_folder(browser) / directory).is_dir()
    if directory in found or named:
        return f"{browser}/{directory}"
    if not found:
        raise ActionError(f"{BROWSERS[browser]} のプロファイルが見つかりません: {_data_folder(browser)}")
    if not directory and len(found) == 1:
        return f"{browser}/{next(iter(found))}"
    rows = "\n".join(f"  --profile \"{browser}/{key}\"  {name}" for key, name in found.items())
    raise ActionError(f"{BROWSERS[browser]} のどのプロファイルを使うか、次から選んで指定してください:\n{rows}")


def label(profile: str | None) -> str:
    browser, _, directory = (profile or "/").partition("/")
    name = profiles(browser).get(directory, directory)
    return f"{BROWSERS[browser]} の「{name}」" + (f"（{directory}）" if name != directory else "")


def problem(login: Login, rules: list[list[str]], flow: list[Any]) -> str | None:
    """普段のブラウザではできないこと。黙って弱い動きにせず、始める前に断る。"""
    again = f"bykilt login {login.name} --url ログイン画面のURL で、専用のブラウザのログインに変えると使えます"
    if rules:
        return (
            f"ログイン「{login.name}」は普段のブラウザを使うので、開けるサイトの制限（allow_domains、BYKILT_ALLOW_DOMAINS）を"
            f"守らせることができません。{again}"
        )
    if any(isinstance(step, dict) and step.get("action") == "download" for step in flow):
        return f"ログイン「{login.name}」は普段のブラウザを使うので、download の手順は使えません。{again}"
    return None


@contextmanager
def connect(p: Any, login: Login, slowmo: int = 0) -> Iterator[tuple[Any, Any]]:
    """本人のブラウザに新しいタブを開いて渡し、終わったら、開いたタブだけを閉じる。"""
    from playwright.sync_api import Error

    assert login.profile and login.state is not None
    token = login.state.get("token")
    headers = {"x-playwright-extension-client-name": "2bykilt", "x-playwright-extension-tab-group-title": f"2bykilt {login.name}"}
    if token:
        headers["x-playwright-extension-token"] = token
    else:
        print(f"{label(login.profile)}に出た画面で Allow を押してください（{ASK_SECONDS}秒まで待ちます）。", file=sys.stderr, flush=True)
    try:
        # no_defaults: 本人のブラウザの表示や保存先の設定を変えない
        browser = p.chromium.connect_over_cdp(
            _endpoint(login.profile),
            headers=headers,
            no_defaults=True, is_local=True, slow_mo=slowmo,
            timeout=(TOKEN_SECONDS if token else ASK_SECONDS) * 1000,
        )
    except Error as e:
        raise ActionError(_why_not(login, str(e))) from None
    try:
        try:
            context = browser.contexts[0]
            theirs = [page for page in context.pages if page.url != "about:blank"]  # 本人が選んで渡したタブには触らない
            page = context.new_page()
        except (Error, IndexError) as e:
            raise ActionError(_why_not(login, str(e))) from None
        try:
            yield context, page
        finally:
            for opened in context.pages:
                if opened not in theirs:
                    try:
                        opened.close()
                    except Error:  # 人が先に閉じた
                        pass
    finally:
        try:
            browser.close()  # つながりを切るだけで、本人のブラウザは閉じない
        except Error:
            pass


def _why_not(login: Login, error: str) -> str:
    where = label(login.profile)
    if "Extension not found" in error:
        return f"{where}に Playwright Extension が入っていません。そのプロファイルで次を開いて追加してください:\n  {EXTENSION_URL}"
    if "did not connect within" in error:
        if login.state and login.state.get("token"):
            return (
                f"{where}につながりませんでした。拡張機能の鍵が変わったか、拡張機能が止められています。"
                f"bykilt login {login.name} --no-ask でやり直してください"
            )
        return f"{where}で許可されなかったので、つなぎませんでした。拡張機能が会社の設定で止められていないかも確かめてください"
    if "Cannot attach" in error:
        return f"{where}は、会社の設定で開発者ツールが禁止されているため操作できません。管理者に確かめてください"
    if "executable not found" in error:
        return f"{where}を起動できません。標準の場所に入っているか確かめてください"
    return login.clean(f"{where}につながりませんでした: {error.splitlines()[0] if error else ''}")


def off_site(page: Any, login: Login) -> bool:
    return outside(login, page.url) is not None


def wait_for_site(page: Any, login: Login, timeout_ms: float) -> None:
    """SSO の往復が終わり、使うと決めたサイトに戻るまで待つ。ほかのサイトの画面は、読みも操作もしない。"""
    deadline = time.monotonic() + timeout_ms / 1000
    while off_site(page, login):
        if time.monotonic() > deadline:
            raise ActionError(
                f"いまの画面は {urlsplit(page.url).hostname or '開けなかったページ'} で、"
                f"ログイン「{login.name}」で使うサイト（{', '.join(login.sites)}）ではないので、操作しませんでした。"
                "普段のブラウザで、ログインし直しや追加の認証を求められていないか確かめてください"
            )
        page.wait_for_timeout(100)


class OnSite:
    """使うと決めたサイトの画面にある要素だけを操作する page。

    page.fill() などは、要素を待つ間に別のサイトへ移ると、移った先の同じ名前の欄に入力してしまう。
    先に要素をつかんでからサイトを確かめると、その後で移っても、つかんだ要素は使えなくなるだけで済む。
    """

    def __init__(self, page: Any, login: Login) -> None:
        self._page, self._login, self._timeout_ms = page, login, 30_000.0

    def set_default_timeout(self, timeout_ms: float) -> None:
        self._page.set_default_timeout(timeout_ms)
        self._timeout_ms = timeout_ms

    def __getattr__(self, name: str) -> Any:
        return getattr(self._page, name)

    def click(self, selector: str) -> None:
        self._act("click", selector)

    def fill(self, selector: str, value: str) -> None:
        self._act("fill", selector, value)

    def select_option(self, selector: str, value: Any) -> None:
        self._act("select_option", selector, value)

    def set_input_files(self, selector: str, files: list[str]) -> None:
        self._act("set_input_files", selector, files)

    def _act(self, method: str, selector: str, *args: Any) -> None:
        from playwright.sync_api import Error

        deadline = time.monotonic() + self._timeout_ms / 1000

        def left() -> float:
            return max(1.0, (deadline - time.monotonic()) * 1000)

        while True:
            element = self._page.wait_for_selector(selector, state="attached", timeout=left())
            if off_site(self._page, self._login):
                wait_for_site(self._page, self._login, left())
                continue
            try:
                getattr(element, method)(*args, timeout=left())
                return
            except Error as e:
                # 画面が描き直されて要素が入れ替わっただけなら、つかみ直す。まだ何も操作していない
                if "not attached to the DOM" not in str(e) or time.monotonic() >= deadline:
                    raise


# 「key」のように Storage の関数と同じ名前の項目は、Object.values では取れない
_STORED = """() => JSON.stringify([localStorage, sessionStorage].flatMap(
  store => [...Array(store.length).keys()].map(i => store.getItem(store.key(i)))))"""


def cleaner(context: Any, page: Any, login: Login) -> Callable[[str], str]:
    """結果に混じったログイン情報を伏せる。値はそのつど画面から読むだけで、保存しない。"""
    from playwright.sync_api import Error

    values = {login.state["token"]} if login.state and login.state.get("token") else set()

    def clean(text: str) -> str:
        try:
            values.update(c["value"] for c in context.cookies([u for u in (page.url, login.url) if u.startswith("http")]))
            # evaluate は応答しない画面で戻ってこないので、待ち時間を決められる方を使う
            stored = page.wait_for_function(_STORED, timeout=2000)
            values.update(json.loads(stored.json_value()))
        except Error:  # 閉じた画面や、記憶域を使えない画面
            pass
        state = {"cookies": [{"value": v} for v in values], "origins": []}
        return Login(login.name, login.url, login.sites, login.hours, state=state).clean(text)

    return clean
