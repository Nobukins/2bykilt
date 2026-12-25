"""Playwright Extension を、公開されているソースから作る。使い方: python tests/extension/build.py 出力先

ストアの拡張機能は、開発用の Chromium には自動で入れられない。同じソースの同じ ID のものを作って読み込む。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
COMMIT = "4222ebe7f99e30789ee65f29b14ac9f29f7ff9bd"  # microsoft/playwright v1.66.1
SOURCE = "packages/extension"


def build(out: Path) -> None:
    npm = shutil.which("npm")
    assert npm, "npm がありません"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        git = ["git", "-C", temp]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "sparse-checkout", "set", SOURCE], check=True)
        fetch = ["fetch", "-q", "--depth", "1", "--filter=blob:none", "https://github.com/microsoft/playwright", COMMIT]
        subprocess.run([*git, *fetch], check=True)
        subprocess.run([*git, "checkout", "-q", COMMIT], check=True)
        root = Path(temp) / "work"  # 元の場所のままだと、npm が Playwright 全体の構成を読みにいく
        shutil.copytree(Path(temp) / SOURCE, root)
        for name in ("package.json", "package-lock.json"):
            shutil.copy(HERE / name, root / name)
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=root, check=True)
        out.mkdir(parents=True, exist_ok=True)
        script = "require('esbuild').buildSync(JSON.parse(process.argv[1]))"
        common = {"bundle": True, "format": "esm", "jsx": "automatic", "define": {"process.env.NODE_ENV": '"production"'}}
        pages = {**common, "entryPoints": ["src/ui/connect.tsx", "src/ui/manage.tsx"], "outdir": str(out / "lib/ui")}
        worker = {**common, "entryPoints": ["src/background.ts"], "outfile": str(out / "lib/background.mjs")}
        for options in (pages, worker):
            subprocess.run(["node", "-e", script, json.dumps(options)], cwd=root, check=True)
        for name in ("connect", "manage"):
            page = (root / f"src/ui/{name}.html").read_text(encoding="utf-8")
            assert f'src="{name}.tsx"' in page
            page = page.replace(f'src="{name}.tsx"', f'src="lib/ui/{name}.js"')
            page = page.replace("</head>", f'<link rel="stylesheet" href="lib/ui/{name}.css"></head>')
            (out / f"{name}.html").write_text(page, encoding="utf-8")
        shutil.copy(root / "manifest.json", out)
        shutil.copytree(root / "icons", out / "icons", dirs_exist_ok=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve())
