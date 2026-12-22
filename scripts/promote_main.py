#!/usr/bin/env python3
"""`develop` → `main` 昇格ワークフロー（promote-main.yml）を人間端末から手動起動する。

`dotfiles`（applejxd/dotfiles）固有の責務で、汎用の PR パイプライン（tachy）からは分離している
（docs/adr/0048-tachy-v2-tiered-pipeline.md）。入口は `mise run promote`。

    mise run promote                      # 差分を表示し、リポジトリ名の入力確認のうえ実昇格を起動する
    mise run promote -- --dry-run         # 3 OS 隔離スモークと承認確認だけ（main は更新しない。入力確認は必須）

実昇格・dry-run とも、リポジトリ名（applejxd/dotfiles）の手入力確認を毎回求める（確認の省略手段は設けない）。

**人間の対話端末（stdin と stdout が TTY）からのみ実行できる**。エージェントや非対話シェルからは拒否する。
`pi-permission-policy.json` の `deny` 規則も同じ入口を拒否する。

標準ライブラリのみ（Python 3.11+）。GitHub への到達は人間ログイン済みの `gh` を使う。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Sequence

REPO = "applejxd/dotfiles"
# GH_HOST 等で他ホスト（GitHub Enterprise など）へ向かないよう、ホストを github.com に固定して gh へ渡す
HOST = "github.com"
REPO_WITH_HOST = f"{HOST}/{REPO}"
FROM_BRANCH = "develop"
TO_BRANCH = "main"
DEFAULT_WORKFLOW = "promote-main.yml"
MAX_SUBJECTS = 10
MAX_SUBJECT_LEN = 120

# 端末へ出す外部由来の文字列から ANSI エスケープ列（CSI / OSC）を、パラメータ部ごと先に除く
_ANSI_SEQ_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x9b[0-?]*[ -/]*[@-~]")

# ワークフローはファイル名だけを許可する（`/`・`\`・`..` や先頭ハイフンを含む値は拒否）
_WORKFLOW_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml$")

# gh を呼ぶ関数の型（テストで差し替える）。引数は argv、戻り値は CompletedProcess[str]
Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class PromoteError(RuntimeError):
    """昇格の事前検査・起動の失敗。"""


def validate_workflow(value: str) -> str:
    """`--workflow` をファイル名のみに制限する。"""
    name = value.strip()
    if "/" in name or "\\" in name or ".." in name or not _WORKFLOW_RE.match(name):
        raise PromoteError(f"--workflow はファイル名のみ指定してください（例: {DEFAULT_WORKFLOW}）: {value!r}")
    return name


def _is_interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def require_human_tty() -> None:
    """人間の対話端末（stdin・stdout とも TTY）以外では拒否する。ネットワークや gh より先に呼ぶ。"""
    if not _is_interactive():
        raise PromoteError(
            "promote は人間の対話端末（TTY）からのみ実行できます（エージェントや非対話シェルからは実行禁止）。"
        )


def _default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _gh_path() -> str:
    gh = shutil.which("gh")
    if not gh:
        raise PromoteError("gh CLI が PATH に見つかりません（人間ログイン済みの gh が必要です）。")
    return gh


def _is_unsafe_char(ch: str) -> bool:
    """カテゴリ C*（Cc 制御・Cf 書式/双方向/ゼロ幅/BOM/Word Joiner・Cs・Co・Cn）と行・段落区切り（Zl・Zp）。"""
    cat = unicodedata.category(ch)
    return cat.startswith("C") or cat in ("Zl", "Zp")


def sanitize_text(text: str, limit: int = MAX_SUBJECT_LEN) -> str:
    """外部由来の文字列から ANSI エスケープ列と制御・書式・改行系の文字を除き、長さ上限で切り詰める。

    端末への escape 注入と表示崩れを防ぐ。ANSI 列は丸ごと削除し、その他の除去文字は空白 1 つに置き換える。
    """
    stripped = _ANSI_SEQ_RE.sub("", text)
    cleaned = "".join(" " if _is_unsafe_char(ch) else ch for ch in stripped).strip()
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def summarize_diff(gh: str, runner: Runner) -> str:
    """`main` → `develop` の差分（コミット数・fast-forward 可否・件名）を GitHub compare API から取得して整形する。

    取得に失敗しても昇格自体は止めない（人間が確認プロンプトで判断する）。
    """
    proc = runner([gh, "api", "--hostname", HOST, f"repos/{REPO}/compare/{TO_BRANCH}...{FROM_BRANCH}"])
    if proc.returncode != 0:
        return f"{TO_BRANCH} -> {FROM_BRANCH}（差分の事前集計に失敗: {sanitize_text(proc.stderr, 200)}）"
    unreadable = f"{TO_BRANCH} -> {FROM_BRANCH}（差分の事前集計結果を解釈できませんでした）"
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return unreadable
    # 欠落・型違いを 0 件・fast-forward 可と偽表示しない（人間の確認の根拠になるため厳格に検証する）
    if not isinstance(data, dict):
        return unreadable
    ahead, behind, commits = data.get("ahead_by"), data.get("behind_by"), data.get("commits")
    if not (_is_int(ahead) and _is_int(behind) and isinstance(commits, list)) or ahead < 0 or behind < 0:
        return unreadable
    subjects: list[str] = []
    for c in commits:
        commit = c.get("commit") if isinstance(c, dict) else None
        message = commit.get("message") if isinstance(commit, dict) else None
        if not isinstance(message, str):
            return unreadable
        # 件名は Git の改行（\n）だけで切り出す。splitlines() は U+2028/2029 等でも分割し、後続の可視文字を落とすため使わない
        first = message.split("\n", 1)[0].rstrip("\r")
        if first:
            subjects.append(sanitize_text(first))
    ff = "可" if behind == 0 else "不可(merge commit)"
    lines = [f"{TO_BRANCH} -> {FROM_BRANCH} / +{ahead} commits / fast-forward={ff}"]
    # compare API が返す最新側のコミットを優先して表示する
    shown = subjects[-MAX_SUBJECTS:][::-1]
    lines.extend(f"    - {s}" for s in shown)
    if ahead > len(shown):
        lines.append(f"    …ほか {ahead - len(shown)} 件")
    return "\n".join(lines)


def dispatch_workflow(gh: str, workflow: str, dry_run: bool, runner: Runner) -> dict[str, object]:
    """`gh workflow run` で promote-main を `develop` に対して起動する。"""
    dry_str = "true" if dry_run else "false"
    proc = runner([gh, "workflow", "run", workflow, "-R", REPO_WITH_HOST, "--ref", FROM_BRANCH, "-f", f"dry_run={dry_str}"])
    if proc.returncode != 0:
        raise PromoteError(f"gh workflow run {workflow} に失敗しました: {sanitize_text(proc.stderr, 400)}")
    return {
        "dispatched": True,
        "repo": REPO_WITH_HOST,
        "workflow": workflow,
        "ref": FROM_BRANCH,
        "dry_run": dry_run,
        "actions_url": f"https://{HOST}/{REPO}/actions/workflows/{workflow}",
    }


def confirm(prompt_input: Callable[[str], str] = input) -> None:
    """リポジトリ名の入力で人間の意思を確認する。"""
    try:
        answer = prompt_input(f"続行するには '{REPO}' を入力してください: ").strip()
    except EOFError:
        answer = ""
    if answer != REPO:
        raise PromoteError("確認入力が一致しないためキャンセルされました。")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="promote_main.py",
        description=f"{REPO} の {FROM_BRANCH} → {TO_BRANCH} 昇格ワークフローを人間端末から起動する",
        allow_abbrev=False,
    )
    ap.add_argument("--workflow", default=DEFAULT_WORKFLOW, help=f"起動するワークフローのファイル名（既定: {DEFAULT_WORKFLOW}）")
    ap.add_argument("--dry-run", action="store_true", help="dry_run=true で起動（3 OS 隔離スモークと承認確認のみ。main は更新しない）")
    return ap


def run(argv: Sequence[str] | None = None, *, runner: Runner = _default_runner, prompt_input: Callable[[str], str] = input) -> int:
    args = build_parser().parse_args(argv)
    try:
        # ネットワーク・gh より先に、引数検証と TTY ガードを済ませる
        workflow = validate_workflow(args.workflow)
        require_human_tty()
        gh = _gh_path()
        diff = summarize_diff(gh, runner)
        mode = (
            "dry_run=true（3 OS 隔離スモークと承認確認のみ・main 更新なし）"
            if args.dry_run
            else "dry_run=false（実昇格: 承認後に main を更新）"
        )
        print(f"\n[promote] {REPO} の {FROM_BRANCH} → {TO_BRANCH} 昇格ワークフローを起動します", flush=True)
        print(f"  - ワークフロー: {workflow} (ref={FROM_BRANCH})", flush=True)
        print(f"  - モード: {mode}", flush=True)
        print(f"  - 差分概要: {diff}", flush=True)
        confirm(prompt_input)
        result = dispatch_workflow(gh, workflow, args.dry_run, runner)
    except PromoteError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
