"""PoC 用の pytest を 1 個の ZIP (``/fixtures/1`` に渡す単一の通常ファイル) にまとめる。

版と SHA-256 を固定した純 Python の wheel だけから作る。照合に失敗したら作らない。出力は作業ツリーの外に置く。

    uv run --no-project python scripts/pib_poc/build_pytest_zip.py --wheels DIR --out /tmp/…/pytest.zip [--download]

see docs/adr/0031-evaluate-existing-extensions-first.md の「例外として残す自作の一覧」
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

# (名前, 版, SHA-256)。py3-none-any の wheel に限る。更新するときは PyPI の JSON API の値へ置き換える
PINNED = (
    ("iniconfig", "2.3.1", "9121e2c1fdb355232495be3194c8dfe87ccc2d5dee45947b78e68f499790d7a7"),
    ("packaging", "26.4", "81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2"),
    ("pluggy", "1.7.0", "7dd7b0d8832ba3cb632c306926ded123429211b83641b35dc5c41ad2d34f9bec"),
    ("pygments", "2.21.1", "25abec17e464ad42ce80606a0f2f9d9097c59868e168ec41f28620c1d74f15e6"),
    ("pytest", "9.2.0", "07acdcf88ec174f907dc01af70bf52d49b014bbab03faeeade31c96b18c2e588"),
)
MAIN = "import sys\n\nfrom pytest import console_main\n\nsys.exit(console_main())\n"
STAMP = (2020, 1, 1, 0, 0, 0)  # 同じ入力から同じ ZIP になるよう、時刻は固定する


def wheel_name(name: str, version: str) -> str:
    return f"{name}-{version}-py3-none-any.whl"


def download(wheels: Path) -> None:
    wheels.mkdir(parents=True, exist_ok=True)
    for name, version, _ in PINNED:
        target = wheels / wheel_name(name, version)
        if target.exists():
            continue
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
            files = json.load(response)["urls"]
        url = next(item["url"] for item in files if item["filename"] == target.name)
        with urllib.request.urlopen(url, timeout=60) as response:
            target.write_bytes(response.read())


def build(wheels: Path, out: Path) -> str:
    """照合した wheel を 1 つの ZIP にまとめ、その SHA-256 を返す。"""
    members: dict[str, bytes] = {"__main__.py": MAIN.encode()}
    for name, version, digest in PINNED:
        wheel = wheels / wheel_name(name, version)
        content = wheel.read_bytes()  # 照合したバイト列をそのまま取り込む (開き直さない)
        if hashlib.sha256(content).hexdigest() != digest:
            raise SystemExit(f"SHA-256 が固定値と違う: {wheel}")
        with zipfile.ZipFile(io.BytesIO(content)) as source:
            for info in source.infolist():
                if info.is_dir() or ".data/" in info.filename:
                    continue
                if info.filename in members:
                    raise SystemExit(f"wheel の間でファイル名が重なる: {info.filename}")
                members[info.filename] = source.read(info)
    # 一時ファイルに書いてから置き換えるので、出力は新しい通常ファイル (nlink=1) になる
    handle, temporary = tempfile.mkstemp(dir=out.parent, suffix=".zip.tmp")
    with os.fdopen(handle, "wb") as stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as target:
        for filename in sorted(members):
            info = zipfile.ZipInfo(filename, STAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            target.writestr(info, members[filename])
    os.replace(temporary, out)
    return hashlib.sha256(out.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="固定した wheel から PoC 用の pytest ZIP を作る")
    parser.add_argument("--wheels", required=True, type=Path, help="wheel を置くディレクトリ")
    parser.add_argument("--out", required=True, type=Path, help="出力する ZIP (作業ツリーの外)")
    parser.add_argument("--download", action="store_true", help="無い wheel を PyPI から取得する")
    args = parser.parse_args(argv)
    if args.download:
        download(args.wheels)
    print(build(args.wheels, args.out.resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
