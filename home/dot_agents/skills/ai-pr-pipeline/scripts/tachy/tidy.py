"""`cleanup`（マージ済みの作業ブランチ・worktree の掃除）。標準ライブラリのみ。

forge の API が正本。squash マージは `git branch --merged` で検出できないので、「その head の PR が merged で、
PR の head と手元の先頭が同じ」ことを確かめたブランチだけを消す（未マージのコミットを持つ枝は残す）。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .common import FlowError, GitRunner
from .forge import ForgeClient, evaluate_merged_sha

# T3 Code が管理する worktree は T3 の `storageCleanup` に任せる（外から消すと T3 側の状態と食い違う）
T3_WORKTREE_MARK = "/.t3/"


def _out(git: GitRunner, cwd: str | None, *args: str, strict: bool = False) -> str:
    res = git(list(args), cwd=cwd)
    if strict and res.returncode != 0:
        raise FlowError(f"git {' '.join(args)} の結果を取得できません")
    return res.stdout.strip() if res.returncode == 0 else ""


def local_branches(git: GitRunner, cwd: str | None, *, strict: bool = False) -> dict[str, str]:
    text = _out(git, cwd, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads", strict=strict)
    result: dict[str, str] = {}
    for line in text.splitlines():
        name, _, sha = line.rpartition(" ")
        if name and sha:
            result[name] = sha
    return result


@dataclass(frozen=True)
class Worktree:
    path: str
    branch: str | None
    main: bool


def worktrees(git: GitRunner, cwd: str | None, *, strict: bool = False) -> list[Worktree]:
    text = _out(git, cwd, "worktree", "list", "--porcelain", strict=strict)
    result: list[Worktree] = []
    path: str | None = None
    branch: str | None = None
    for line in [*text.splitlines(), ""]:
        if line.startswith("worktree "):
            path, branch = line[len("worktree "):], None
        elif line.startswith("branch refs/heads/"):
            branch = line[len("branch refs/heads/"):]
        elif not line and path is not None:
            result.append(Worktree(path, branch, main=not result))
            path = None
    return result


def is_clean(git: GitRunner, path: str) -> bool:
    res = git(["status", "--porcelain"], cwd=path)
    return res.returncode == 0 and not res.stdout.strip()


def keep_files(path: str) -> bool:
    """worktree の `.tmp/keep/`（gitignore される計画・レビュー資料の置き場）に実ファイルがあるか。消すと戻らない。"""
    base = Path(path) / ".tmp" / "keep"
    return base.is_dir() and any(p.is_file() for p in base.rglob("*"))


@dataclass(frozen=True)
class Event:
    branch: str | None
    outcome: str
    reason_code: str
    path: str | None
    line: str


def cleanup(
    fc: ForgeClient, git: GitRunner, cwd: str | None, base: str, *, dry_run: bool = False, remove_worktrees: bool = False,
    switch: bool = True, update_base: Callable[[], Event] | None = None, protected: frozenset[str] = frozenset(),
    branch_prefix: str | None = None, strict_reads: bool = False,
) -> list[Event]:
    """マージ済みの作業ブランチ（と、許可されたとき worktree）を消す。"""
    events: list[Event] = []

    def add(branch: str | None, outcome: str, reason: str, line: str, path: str | None = None) -> None:
        events.append(Event(branch, outcome, reason, path, f"[cleanup] {line}"))
    branches = local_branches(git, cwd, strict=strict_reads)
    current = _out(git, cwd, "rev-parse", "--abbrev-ref", "HEAD", strict=strict_reads)
    trees = {w.branch: w for w in worktrees(git, cwd, strict=strict_reads) if w.branch}
    here = str(Path(_out(git, cwd, "rev-parse", "--show-toplevel", strict=strict_reads) or cwd or ".").resolve())
    merged: list[str] = []
    for name, tip in sorted(branches.items()):
        if name == base or name in protected:
            continue  # 保護枝（main・master・develop・base・既定の枝）は、マージ済みでも消さない
        if branch_prefix and not name.startswith(branch_prefix):
            continue  # branch_prefix が設定されていれば、その接頭辞の作業枝だけを削除候補にする
        pr = fc.find_pr(name, base, state="all")
        if not pr or pr.get("merged") is not True:
            add(name, "deferred", "PR_NOT_MERGED" if pr else "NO_PR", f"残す: {name}（{'PR なし' if not pr else 'PR は未マージ'}）")
        elif not evaluate_merged_sha(tip, (pr.get("head") or {}).get("sha")):
            add(name, "deferred", "UNPUSHED_COMMITS", f"残す: {name}（PR の head と手元の先頭が違う。未 push のコミットがある）")
        else:
            merged.append(name)

    for name in merged:
        wt = trees.get(name)
        if wt is not None and Path(wt.path).resolve() != Path(here):
            if not remove_worktrees:
                add(name, "deferred", "WORKTREE_IN_USE", f"残す: {name}（worktree {wt.path} で使用中。--worktrees で消せる）", wt.path)
            elif wt.main or T3_WORKTREE_MARK in wt.path.replace("\\", "/") + "/":
                kind = "主 worktree" if wt.main else "T3 管理の worktree"
                add(name, "deferred", "PROTECTED_WORKTREE", f"残す: {name}（{kind}: {wt.path}）", wt.path)
            elif not is_clean(git, wt.path):
                add(name, "deferred", "DIRTY_WORKTREE", f"残す: {name}（worktree {wt.path} に未コミットの変更がある）", wt.path)
            elif keep_files(wt.path):
                add(name, "deferred", "KEEP_FILES",
                    f"残す: {name}（worktree {wt.path} の .tmp/keep/ に資料がある。必要なものを退避してから消す）", wt.path)
            elif dry_run:
                add(None, "deferred", "DRY_RUN", f"(dry-run) worktree を削除: {wt.path}", wt.path)
                events.append(_delete_branch(git, cwd, name, dry_run=True, path=wt.path))
            else:
                res = git(["worktree", "remove", "--", wt.path], cwd=cwd)
                if res.returncode != 0:
                    detail = (res.stderr or res.stdout).strip()[-200:]
                    add(name, "error", "WORKTREE_REMOVE_FAILED", f"残す: {name}（worktree を消せない: {detail}）", wt.path)
                    continue
                # 途中の成功を対象ブランチの完了と誤認させない。
                add(None, "done", "OK", f"worktree を削除: {wt.path}", wt.path)
                events.append(_delete_branch(git, cwd, name, dry_run=False, path=wt.path))
            continue
        if name == current:
            if not switch:
                add(name, "deferred", "SWITCH_DISABLED", f"残す: {name}（現在のブランチ。--no-switch のため切り替えない）", here)
                continue
            if not is_clean(git, here):
                add(name, "deferred", "DIRTY_WORKTREE", f"残す: {name}（現在のブランチで、未コミットの変更がある）", here)
                continue
            if base not in branches:
                add(name, "error", "BASE_MISSING", f"残す: {name}（現在のブランチ。ローカルに '{base}' が無く切り替えられない）", here)
                continue
            if dry_run:
                add(name, "deferred", "DRY_RUN", f"(dry-run) '{base}' に切り替えて {name} を削除", here)
                continue
            res = git(["switch", "-q", "--", base], cwd=cwd)
            if res.returncode != 0:
                detail = (res.stderr or res.stdout).strip()[-200:]
                add(name, "error", "SWITCH_FAILED", f"残す: {name}（'{base}' に切り替えられない: {detail}）", here)
                continue
            add(None, "done", "OK", f"'{base}' に切り替え", here)
            if update_base is not None:
                events.append(update_base())
        events.append(_delete_branch(git, cwd, name, dry_run=dry_run, path=wt.path if wt else None))
    if not merged:
        add(None, "done", "OK", "消すブランチはありません")
    return events


def _delete_branch(git: GitRunner, cwd: str | None, name: str, *, dry_run: bool, path: str | None) -> Event:
    if dry_run:
        return Event(name, "deferred", "DRY_RUN", path, f"[cleanup] (dry-run) ブランチを削除: {name}")
    res = git(["branch", "-D", "--", name], cwd=cwd)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()[-200:]
        return Event(name, "error", "BRANCH_DELETE_FAILED", path, f"[cleanup] 残す: {name}（削除に失敗: {detail}）")
    return Event(name, "done", "OK", path, f"[cleanup] ブランチを削除: {name}")
