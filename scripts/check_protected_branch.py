#!/usr/bin/env python3
"""main / develop への直接コミットを拒否する（実 git commit 時のみ発火）。

pre-commit 組込の `no-commit-to-branch` は `pre-commit run --all-files`（push CI や
develop 上での `mise run verify:all`）でも常に失敗してしまうため、Git が `git commit`
実行時にだけ渡す `GIT_INDEX_FILE` / `GIT_AUTHOR_DATE` の有無で実コミット時のみ判定する
（明示検査時は `--enforce` を渡す）。
see docs/spec/development.md#hook-の-stage-の分け方
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

PROTECTED_BRANCHES = frozenset({"main", "develop"})


def is_real_git_commit_invocation(env: dict[str, str] | None = None) -> bool:
    e = os.environ if env is None else env
    # git commit は hook 呼び出し時に GIT_AUTHOR_DATE と GIT_INDEX_FILE を設定する。
    # 手動の `pre-commit run --all-files` や push CI では設定されない。
    return bool(e.get("GIT_AUTHOR_DATE") and e.get("GIT_INDEX_FILE"))


def current_branch() -> str | None:
    proc = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--enforce", action="store_true", help="手動実行でも強制検査する")
    args = parser.parse_args(argv)

    if not args.enforce and not is_real_git_commit_invocation():
        return 0

    branch = current_branch()
    if branch in PROTECTED_BRANCHES:
        print(
            f"[block-protected-branch] '{branch}' ブランチへの直接コミットは禁止されています。"
            " `git worktree add -b ai/<slug> <path> origin/develop` で `ai/<slug>` worktree を切って作業してください。",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
