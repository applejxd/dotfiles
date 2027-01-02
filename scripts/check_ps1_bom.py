#!/usr/bin/env python3
"""PowerShell ソース（*.ps1 / *.ps1.tmpl / *.psm1 / *.psd1）の UTF-8 BOM を検査する。

Windows PowerShell 5.1 は BOM の無いスクリプトを CP932 として読み、日本語コメント末の
バイトが改行を飲み込んで次行のコードを黙って消すため、コミット時点で弾く。
`home/.chezmoitemplates/` 配下は `includeTemplate` で他ファイルの途中に埋め込まれるため対象外。
see docs/spec/shell.md#powershellプロファイル
"""

from __future__ import annotations

import sys
from pathlib import Path

UTF8_BOM = b"\xef\xbb\xbf"
SUFFIXES = (".ps1", ".ps1.tmpl", ".psm1", ".psd1")


def check_paths(paths: list[Path]) -> list[str]:
    missing: list[str] = []
    for path in paths:
        norm = path.as_posix()
        if "/.chezmoitemplates/" in f"/{norm}":
            continue
        if not norm.lower().endswith(SUFFIXES):
            continue
        if not path.is_file():
            continue
        if not path.read_bytes().startswith(UTF8_BOM):
            missing.append(norm)
    return missing


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    missing = check_paths([Path(a) for a in args])
    if not missing:
        return 0
    print("UTF-8 BOM が無い PowerShell ソースがあります（UTF-8 with BOM で保存してください）:", file=sys.stderr)
    for p in missing:
        print(f"  - {p}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
