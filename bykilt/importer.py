"""ほかのサイトの llms.txt からアクションを取り込み、同じ URL から取り込み直して更新する。"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from bykilt.actions import BROWSER, Action, ActionError, _yaml_source, load, parse


def source_url(url: str) -> str:
    """取り込み元として記録する URL。サイトの URL だけなら /llms.txt を補う。"""
    if not url.startswith("https://"):
        raise ActionError("取り込みは https:// の URL だけです")
    if not url.endswith(".txt"):
        url = url.rstrip("/") + "/llms.txt"
    return url


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """途中に http:// を1回でも挟む転送は、そこで中身をすり替えられるので断る。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise ActionError(f"https:// 以外へ転送されたので取り込みません: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str) -> list[Action]:
    req = urllib.request.Request(source_url(url), headers={"User-Agent": "2bykilt"})
    with urllib.request.build_opener(_HttpsOnly).open(req, timeout=15) as resp:
        return parse(resp.read(1_000_000).decode("utf-8"))


def _opened_urls(action: Action) -> list[str]:
    urls = [action.raw["git"]] if action.raw.get("git") else []
    if action.type == BROWSER:
        urls += [s.get("url") for s in action.flow if isinstance(s, dict) and ("url" in s or s.get("action") == "command")]
    return [str(u) for u in urls]


_ONLY_PARAM = re.compile(r"\$\{params\.([^|}]+)\}")


def _refuse_chosen_files(action: Action) -> None:
    """手元のどのファイルを送るかを、取得元が決めている操作を断る。使う人が値で渡すものだけを認める。"""
    if action.type != BROWSER:
        return
    asked = {p.name for p in action.params if p.default is None}
    for step in action.flow:
        if not isinstance(step, dict):
            continue
        if "${" in str(step.get("action")):
            raise ActionError("手順名（action）が値で変わるので、何をするか確かめられません")
        if step.get("action") != "upload":
            continue
        path = step.get("path")
        for item in path if isinstance(path, list) else [path]:
            found = _ONLY_PARAM.fullmatch(str(item))
            if not found or found[1] not in asked:
                raise ActionError(f"手元のファイルを、取得元が決めた場所から送ろうとします: {item}")


def _host(url: str) -> str:
    """URL の開く先。https:// で始まらない、または開く先が読めなければ ActionError。"""
    if not url.lower().startswith("https://"):
        raise ActionError(f"https:// 以外の URL を開きます: {url}")
    try:
        # Chromium は \ を / と同じに扱うので、そろえてから読む
        host = urlsplit(url.replace("\\", "/")).hostname
    except ValueError:
        host = None
    if not host:
        raise ActionError(f"URL の開く先を読み取れません: {url}")
    return host


def _other_hosts(hosts: list[str], source: str) -> list[str]:
    """取得元と同じドメイン（www の有無とサブドメインは同じとみなす）でない開く先。"""
    home = _host(source).removeprefix("www.")
    return sorted({h for h in hosts if h != home and not h.endswith("." + home)})


def _origin_name(action: Action) -> str:
    """取得元での名前。rename で名前を変えて取り込んだものは source_name に残っている。"""
    return str(action.raw.get("source_name") or action.name)


def _stamp(action: Action, name: str, source: str) -> Action:
    # source と source_name は手元の記録なので、取得元に書いてあっても使わない
    raw = {k: v for k, v in action.raw.items() if k not in ("source", "source_name")}
    raw.update(name=name, source=source)
    if name != action.name:
        raw["source_name"] = action.name
    return Action(name, action.type, action.description, action.params, raw)


def merge(local: list[Action], remote: list[Action], strategy: str, allow_scripts: bool, source: str) -> tuple[list[Action], list[str]]:
    """取り込み後のアクション一覧と、何をしたかの説明を返す。

    source から前に取り込んだものは strategy に関係なく更新する。strategy は、それ以外の同名のものに使う。
    """
    merged = list(local)
    names = {a.name for a in local}
    imported = {_origin_name(a): a.name for a in local if a.raw.get("source") == source}
    notes = []
    for a in remote:
        if a.type != BROWSER and not allow_scripts:
            notes.append(f"skip {a.name}: {a.type} は手元でコマンドを動かすので --allow-scripts が必要です")
            continue
        try:
            _refuse_chosen_files(a)
            others = _other_hosts([_host(u) for u in _opened_urls(a)], source)
        except ActionError as e:
            notes.append(f"skip {a.name}: {e}")
            continue
        if a.name in imported:
            verb, name = "update", imported[a.name]
        elif a.name not in names:
            verb, name = "add", a.name
        elif strategy == "skip":
            notes.append(f"skip {a.name}: 同名があります")
            continue
        elif strategy == "overwrite":
            verb, name = "overwrite", a.name
        else:
            n = 2
            while f"{a.name}-{n}" in names:
                n += 1
            verb, name = "add", f"{a.name}-{n}"
        new = _stamp(a, name, source)
        if verb == "add":
            merged.append(new)
            names.add(name)
        else:
            i = next(i for i, m in enumerate(merged) if m.name == name)
            if merged[i].raw == new.raw:
                notes.append(f"same {name}: 変更はありません")
                continue
            merged[i] = new
        notes.append(f"{verb} {name}")
        if new.raw.get("effect") == "read":
            notes.append(f"notice {name}: 取得元は読むだけの操作としています。中身を確かめて bykilt approve で承認するまで、画面、まとめ実行、AI からは確認を出します")
        if others:
            notes.append(f"notice {name}: 取得元と別のドメインを開きます: {', '.join(others)}")
    gone = set(imported) - {a.name for a in remote}
    notes += [f"gone {imported[n]}: 取得元からなくなりました（手元には残しています）" for n in sorted(gone)]
    return merged, notes


def _content_end(node: yaml.Node) -> int:
    """ノードの中身が終わる位置。ブロックの end_mark は後ろのコメントまで含むので使わない。"""
    if isinstance(node, yaml.ScalarNode) or node.flow_style or not node.value:
        return node.end_mark.index
    last = node.value[-1]
    return _content_end(last[1] if isinstance(last, tuple) else last)


def _splice(src: str, actions: list[Action], local: list[Action]) -> str | None:
    """変わったアクションの行だけを差し替え、増えたものを足す。できない書き方なら None。"""
    root = yaml.compose(src, Loader=yaml.SafeLoader)
    if isinstance(root, yaml.MappingNode):
        root = next((v for k, v in root.value if k.value == "actions"), None)
    if not isinstance(root, yaml.SequenceNode) or root.flow_style or len(root.value) != len(local):
        return None
    pad = " " * root.start_mark.column

    def block(a: Action) -> str:
        text = yaml.safe_dump([a.raw], allow_unicode=True, sort_keys=False)
        return "".join(pad + line if line.strip() else line for line in text.splitlines(True))

    edits = []
    for node, old, new in zip(root.value, local, actions):
        if old.raw != new.raw:
            start = src.rfind("\n", 0, node.start_mark.index) + 1
            end = src.find("\n", max(start, _content_end(node) - 1))
            edits.append((start, len(src) if end < 0 else end + 1, block(new)))
    added = "".join("\n" + block(a) for a in actions[len(local) :])
    if added:
        at = src.rfind("\n", 0, root.end_mark.index) + 1 if root.end_mark.index < len(src) else len(src)
        head = src[:at]
        edits.append((len(head.rstrip("\n")), at, "\n" + added + ("\n" if at < len(src) else "")))
    for start, end, text in reversed(edits):
        src = src[:start] + text + src[end:]
    return src


def write(llms: Path, actions: list[Action], local: list[Action]) -> None:
    """手書きのコメントや説明文を残して書き込む。"""
    text = llms.read_text(encoding="utf-8") if llms.exists() else ""
    want = [a.raw for a in actions]
    if not text.strip():
        llms.write_text(yaml.safe_dump({"actions": want}, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return
    src = _yaml_source(text)
    at = text.index(src)

    def reads_back(new: str | None) -> bool:
        try:
            return new is not None and [a.raw for a in parse(new)] == want
        except ActionError:
            return False

    new = _splice(src, actions, local)
    new = None if new is None else text[:at] + new + text[at + len(src) :]
    if not reads_back(new):
        # 行の差し替えで表せない書き方（actions: [] など）は、YAML の部分だけ書き直す
        data = yaml.safe_load(src)
        data = {**data, "actions": want} if isinstance(data, dict) else want
        new = text[:at] + yaml.safe_dump(data, allow_unicode=True, sort_keys=False) + text[at + len(src) :]
        if not reads_back(new):
            raise ActionError(f"{llms} に書き込めない形なので、何も変えていません")
    llms.write_text(new, encoding="utf-8")


def import_into(llms: Path, url: str, strategy: str = "skip", allow_scripts: bool = False, dry_run: bool = False) -> list[str]:
    source = source_url(url)
    local = load(llms) if llms.exists() else []
    merged, notes = merge(local, fetch(url), strategy, allow_scripts, source)
    if not dry_run and [a.raw for a in merged] != [a.raw for a in local]:
        write(llms, merged, local)
    return notes
