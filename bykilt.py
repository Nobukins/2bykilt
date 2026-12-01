"""互換のための入口。`python bykilt.py` は `bykilt` コマンドと同じです。"""

import sys

from bykilt.cli import main

if __name__ == "__main__":
    sys.exit(main())
