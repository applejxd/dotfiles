#!/usr/bin/env python3
"""chezmoi テンプレートを描画して、描画後の言語の linter にかける。

``identify`` は ``*.tmpl`` に一切タグを付けないため、pre-commit の
``check-toml`` / ruff / shellcheck はテンプレートを素通りする。
描画してから振り分けることで、通常のファイルと同じ検査を通す。

分岐の両側を通すために、ファイルごとに描画コンテキストを変える:

- OS 軸は ``home/.chezmoiscripts/`` のディレクトリ規約から決める
  (``100_linux/`` なら linux だけ、など)。
- username 軸は ``.chezmoi.username`` を参照するファイルだけ 2 通り回す。

``--skip-secrets`` を付けるので Bitwarden 等は呼ばれない。秘密を使う
テンプレートは chezmoi が "skip template" を返すので、それはスキップ扱いにする。

描画では見えない規則として、modify script (``modify_*.py.tmpl``。単体で描画できない
共有テンプレートを含む) の標準入出力が UTF-8 に固定されているかをソースの文字列で見る
(``check_modify_stdio``。see docs/spec/agent-config-generation.md#modify-スクリプトの文字コード)。

Usage:
    lint_templates.py [--source REPO] [PATH...]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# ディレクトリ規約は docs/spec/structure.md を参照
OS_BY_DIRECTORY = {
    "000_unix": ("linux", "darwin"),
    "100_linux": ("linux",),
    "200_mac": ("darwin",),
    "300_windows": ("windows",),
    "400_unix": ("linux", "darwin"),
}
EVERY_OS = ("linux", "darwin", "windows")
# 「個人用」と「それ以外」の両方の分岐を通す
USERS = ("applejxd", "other-user")
# Raspberry Pi 軸。鍵が無い状態 (init し直していないマシン) も通す
RASPI = (False, True)
# ヘッドレス Linux 軸。is-headless を参照するファイルだけ両方通す
HEADLESS = (False, True)
# sudo 無しモード軸。no-sudo を参照するファイルだけ両方通す
# (False でもデータで明示し、ホストに依存させない)
NO_SUDO = (False, True)

EXCLUDED = {
    # `execute-template --init` が要る (別経路)
    "home/.chezmoi.toml.tmpl",
    # 描画結果は ignore 記法で、対応する linter が無い
    "home/.chezmoiignore.tmpl",
}
# 単体では描画できない (呼び出し側から dict を受け取る)。
# test_modifier_wrappers.py が呼び出し側ごと検査している。
EXCLUDED_PREFIXES = ("home/.chezmoitemplates/",)

# chezmoi の modify script (標準入力の現状を変換して標準出力へ返す Python)
MODIFY_SCRIPT = re.compile(r"(?:^|/)modify_[^/]*\.py\.tmpl$")
# text の標準入出力のうち、UTF-8 への固定を求める口
TEXT_STREAMS = ("stdin", "stdout")

# chezmoi が --skip-secrets でテンプレートを飛ばすときの目印
SKIP_SENTINEL = "skip template"


def lint_toml(rendered: str) -> str | None:
    import tomllib

    try:
        tomllib.loads(rendered)
    except tomllib.TOMLDecodeError as exc:
        return str(exc)
    return None


def lint_python(rendered: str) -> str | None:
    try:
        compile(rendered, "<rendered>", "exec")
    except SyntaxError as exc:
        return f"{exc.msg} (line {exc.lineno})"
    return None


def lint_shell(rendered: str) -> str | None:
    if shutil.which("shellcheck") is None:
        raise SystemExit("shellcheck が見つかりません")
    # shebang があれば shellcheck に方言を判定させる (既存の *.sh と同じ扱い)。
    # source される断片には shebang が無いので、そのときだけ bash を仮定する。
    dialect = [] if rendered.lstrip().startswith("#!") else ["-s", "bash"]
    # Windows の text=True パイプは \n を \r\n へ変換するため、バイナリ入力で LF のまま渡す
    result = subprocess.run(
        ["shellcheck", *dialect, "-"],
        input=rendered.replace("\r\n", "\n").encode("utf-8"),
        capture_output=True,
        check=False,
    )
    out = result.stdout.decode("utf-8", errors="replace").strip()
    return out or None if result.returncode != 0 else None


# 拡張子 -> linter。ここに足せば対象が広がる。
# .ps1 は PSScriptAnalyzer (pwsh 本体) が要るため対象外。
# .zsh は shellcheck が zsh をサポートしないため対象外
# (bash として検査すると `else;` 等が誤検知になる)。
LINTERS = {
    ".toml": lint_toml,
    ".py": lint_python,
    ".sh": lint_shell,
}


def target_platforms(path: str) -> tuple[str, ...]:
    for directory, platforms in OS_BY_DIRECTORY.items():
        if f"/{directory}/" in f"/{path}":
            return platforms
    return EVERY_OS


def target_users(text: str) -> tuple[str, ...]:
    return USERS if ".chezmoi.username" in text else USERS[:1]


def target_raspi(text: str) -> tuple[bool, ...]:
    # includeTemplate 経由の参照 (is-raspi) と、データ直参照 (is_raspi) の両方を拾う
    return RASPI if ("is-raspi" in text or "is_raspi" in text) else RASPI[:1]


def target_headless(text: str) -> tuple[bool | None, ...]:
    return HEADLESS if "is-headless" in text else (None,)


def target_no_sudo(text: str) -> tuple[bool | None, ...]:
    return NO_SUDO if "no-sudo" in text else (None,)


def target_osreleases(platform: str, text: str) -> tuple[str | None, ...]:
    if platform != "linux":
        return (None,)
    if "osrelease" in text or "is-raspi" in text or "is_raspi" in text or "is-headless" in text:
        return ("6.8.0-generic", "6.6.87.2-microsoft-standard-WSL2")
    return ("6.8.0-generic",)


def render(
    source: Path,
    text: str,
    platform: str,
    username: str,
    raspi: bool = False,
    no_sudo: bool | None = None,
    osrelease: str | None = None,
    headless: bool | None = None,
) -> tuple[str | None, str]:
    """(描画結果, 理由) を返す。秘密でスキップしたときは (None, 理由)。"""
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        raise SystemExit("chezmoi が見つかりません (描画できないので検査できません)")
    chezmoi_data: dict[str, object] = {"os": platform, "username": username}
    if platform == "linux":
        # Windows や macOS から linux 向けテンプレートを描画するときは .chezmoi.kernel.osrelease が不在になる
        chezmoi_data["kernel"] = {"osrelease": osrelease or "6.8.0-generic"}
    data: dict[str, object] = {"chezmoi": chezmoi_data}
    # 鍵の不在そのものが分岐条件 (hasKey) なので、False 側では鍵を渡さない。
    if raspi:
        data["is_raspi"] = True
    if headless is not None:
        data["headless"] = headless
    if no_sudo is not None:
        data["no_sudo"] = no_sudo
    override = json.dumps(data)
    result = subprocess.run(
        [
            chezmoi,
            "--source",
            str(source),
            "execute-template",
            "--skip-secrets",
            "--override-data",
            override,
        ],
        input=text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        if SKIP_SENTINEL in result.stderr:
            return None, "秘密を含むためスキップ"
        return None, f"描画に失敗しました\n{result.stderr.strip()}"
    return result.stdout, ""


def check(source: Path, path: str) -> list[str]:
    text = (source / path).read_text(encoding="utf-8-sig")
    suffix = Path(path).with_suffix("").suffix
    linter = LINTERS.get(suffix)
    if linter is None:
        return []

    failures: list[str] = []
    for platform in target_platforms(path):
        for username in target_users(text):
            for raspi in target_raspi(text):
                for headless in target_headless(text):
                    for no_sudo in target_no_sudo(text):
                        for osrelease in target_osreleases(platform, text):
                            rel = f" osrelease={osrelease}" if osrelease and "microsoft" in osrelease else ""
                            hl = f" headless={headless}" if headless is not None else ""
                            where = (
                                f"{path} [os={platform} user={username} raspi={raspi}{hl} no_sudo={no_sudo}{rel}]"
                            )
                            rendered, reason = render(
                                source,
                                text,
                                platform,
                                username,
                                raspi,
                                no_sudo,
                                osrelease=osrelease,
                                headless=headless,
                            )
                            if rendered is None:
                                if not reason.startswith("秘密"):
                                    failures.append(f"{where}: {reason}")
                                continue
                            # {{ if }} で中身が全部消えるテンプレートがある
                            if not rendered.replace("\ufeff", "").strip():
                                continue
                            problem = linter(rendered)
                            if problem:
                                failures.append(f"{where}:\n{problem}")
    return failures


def tracked_templates(source: Path) -> list[str]:
    listed = subprocess.run(
        ["git", "-C", str(source), "ls-files", "-z", "--", "*.tmpl"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    # 未ステージの削除は index に残る。作業ツリーに残るものだけを描画する。
    # 壊れた symlink は削除ではないため、黙って検査対象から外さない。
    return [path for path in listed.stdout.split("\0") if path and os.path.lexists(source / path)]


def templates(source: Path, paths: list[str]) -> list[str]:
    paths = paths or tracked_templates(source)
    return [
        path
        for path in sorted(paths)
        if path.endswith(".tmpl")
        and path not in EXCLUDED
        and not path.startswith(EXCLUDED_PREFIXES)
    ]


def modify_scripts(source: Path, paths: list[str]) -> list[str]:
    """modify script のテンプレート。描画の対象外 (共有テンプレート) も含める。"""
    return sorted(p for p in (paths or tracked_templates(source)) if MODIFY_SCRIPT.search(p))


def _code_only(text: str) -> str:
    """説明文の ``sys.stdin`` や、コメントアウトした固定を使用と数えないよう、コメントと docstring を落とす。"""
    text = re.sub(r"\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''", '""', text)
    return re.sub(r"(?m)^[ \t]*#.*$", "", text)


def check_modify_stdio(path: str, text: str) -> list[str]:
    """text で使う標準入出力が、使う前に UTF-8 へ固定されているかを見る。

    Windows の標準入出力はロケールのコードページ (日本語環境は cp932) が既定で、UTF-8 の chezmoi と食い違う。
    ``.buffer`` 経由のバイト列の入出力は対象外 (自分でエンコードしている)。
    ``input()`` / ``print()`` のように ``sys.stdin`` / ``sys.stdout`` を名指ししない入出力は見ない。
    """
    code = _code_only(text)
    problems: list[str] = []
    for stream in TEXT_STREAMS:
        used = re.search(rf"\bsys\.{stream}\b(?!\.(?:buffer|reconfigure)\b)", code)
        if used is None:
            continue
        pin = re.search(rf"\bsys\.{stream}\.reconfigure\(\s*encoding\s*=\s*[\"']utf-?8[\"']", code)
        if pin is None or pin.start() > used.start():
            problems.append(
                f'{path}: sys.{stream} を text で使う前に sys.{stream}.reconfigure(encoding="utf-8") が要る'
                " (see docs/spec/agent-config-generation.md#modify-スクリプトの文字コード)"
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default=str(REPO), help="リポジトリのルート")
    parser.add_argument("paths", nargs="*", help="検査するテンプレート (既定は全件)")
    args = parser.parse_args(argv)

    source = Path(args.source)
    failures: list[str] = []
    for path in templates(source, args.paths):
        failures.extend(check(source, path))
    for path in modify_scripts(source, args.paths):
        failures.extend(check_modify_stdio(path, (source / path).read_text(encoding="utf-8-sig")))

    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
