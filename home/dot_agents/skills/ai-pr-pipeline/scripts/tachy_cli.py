#!/usr/bin/env python3
"""tachy v2 の入口。`tachy.cli.main()` を呼ぶだけの薄いラッパー（本体は同ディレクトリの tachy/ パッケージ）。

  python3 tachy_cli.py init | pr | bundle land | check | doctor | status | cleanup

標準ライブラリのみ（Python 3.11+）。設計: docs/adr/0048-tachy-v2-tiered-pipeline.md
"""
from __future__ import annotations

import sys

from tachy.cli import main

if __name__ == "__main__":
    sys.exit(main())
