"""`cleanup`（マージ済みの作業ブランチ・worktree の掃除）と `issues`（着手できる Issue の列挙）。標準ライブラリのみ。

どちらも forge の API が正本。squash マージは `git branch --merged` で検出できないので、「その head の PR が merged で、
PR の head と手元の先頭が同じ」ことを確かめたブランチだけを消す（未マージのコミットを持つ枝は残す）。
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from flow_client import ForgeClient

GitRunner = Callable[..., subprocess.CompletedProcess]
DEFAULT_LABEL = "ai:ready"
# T3 Code が管理する worktree は T3 の `storageCleanup` に任せる（外から消すと T3 側の状態と食い違う）
T3_WORKTREE_MARK = "/.t3/"


def _out(git: GitRunner, cwd: str | None, *args: str) -> str:
    res = git(list(args), cwd=cwd)
    return res.stdout.strip() if res.returncode == 0 else ""


def local_branches(git: GitRunner, cwd: str | None) -> dict[str, str]:
    text = _out(git, cwd, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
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


def worktrees(git: GitRunner, cwd: str | None) -> list[Worktree]:
    text = _out(git, cwd, "worktree", "list", "--porcelain")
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


def cleanup(
    fc: ForgeClient, git: GitRunner, cwd: str | None, base: str, *, dry_run: bool = False, remove_worktrees: bool = False,
    switch: bool = True, update_base: Callable[[], str] | None = None,
) -> list[str]:
    """マージ済みの作業ブランチ（と、許可されたとき worktree）を消す。戻り値: 結果の行。"""
    lines: list[str] = []
    branches = local_branches(git, cwd)
    current = _out(git, cwd, "rev-parse", "--abbrev-ref", "HEAD")
    trees = {w.branch: w for w in worktrees(git, cwd) if w.branch}
    here = str(Path(_out(git, cwd, "rev-parse", "--show-toplevel") or cwd or ".").resolve())
    merged: list[str] = []
    for name, tip in sorted(branches.items()):
        if name == base:
            continue
        pr = fc.find_pr(name, base, state="all")
        if not pr or not pr.get("merged"):
            lines.append(f"[cleanup] 残す: {name}（{'PR なし' if not pr else 'PR は未マージ'}）")
        elif (pr.get("head") or {}).get("sha") != tip:
            lines.append(f"[cleanup] 残す: {name}（PR の head と手元の先頭が違う。未 push のコミットがある）")
        else:
            merged.append(name)

    for name in merged:
        wt = trees.get(name)
        if wt is not None and Path(wt.path).resolve() != Path(here):
            if not remove_worktrees:
                lines.append(f"[cleanup] 残す: {name}（worktree {wt.path} で使用中。--worktrees で消せる）")
            elif wt.main or T3_WORKTREE_MARK in wt.path.replace("\\", "/") + "/":
                lines.append(f"[cleanup] 残す: {name}（{'主 worktree' if wt.main else 'T3 管理の worktree'}: {wt.path}）")
            elif not is_clean(git, wt.path):
                lines.append(f"[cleanup] 残す: {name}（worktree {wt.path} に未コミットの変更がある）")
            elif keep_files(wt.path):
                lines.append(f"[cleanup] 残す: {name}（worktree {wt.path} の .tmp/keep/ に資料がある。必要なものを退避してから消す）")
            elif dry_run:
                lines.append(f"[cleanup] (dry-run) worktree を削除: {wt.path}")
                lines.append(f"[cleanup] (dry-run) ブランチを削除: {name}")
            else:
                res = git(["worktree", "remove", wt.path], cwd=cwd)
                if res.returncode != 0:
                    lines.append(f"[cleanup] 残す: {name}（worktree を消せない: {(res.stderr or res.stdout).strip()[-200:]}）")
                    continue
                lines.append(f"[cleanup] worktree を削除: {wt.path}")
                lines.extend(_delete_branch(git, cwd, name, dry_run=False))
            continue
        if name == current:
            if not switch:
                lines.append(f"[cleanup] 残す: {name}（現在のブランチ。--no-switch のため切り替えない）")
                continue
            if not is_clean(git, here):
                lines.append(f"[cleanup] 残す: {name}（現在のブランチで、未コミットの変更がある）")
                continue
            if base not in branches:
                lines.append(f"[cleanup] 残す: {name}（現在のブランチ。ローカルに '{base}' が無く切り替えられない）")
                continue
            if dry_run:
                lines.append(f"[cleanup] (dry-run) '{base}' に切り替えて {name} を削除")
                continue
            res = git(["switch", "-q", base], cwd=cwd)
            if res.returncode != 0:
                lines.append(f"[cleanup] 残す: {name}（'{base}' に切り替えられない: {(res.stderr or res.stdout).strip()[-200:]}）")
                continue
            lines.append(f"[cleanup] '{base}' に切り替え")
            if update_base is not None:
                lines.append(update_base())
        lines.extend(_delete_branch(git, cwd, name, dry_run=dry_run))
    if not merged:
        lines.append("[cleanup] 消すブランチはありません")
    return lines


def _delete_branch(git: GitRunner, cwd: str | None, name: str, *, dry_run: bool) -> list[str]:
    if dry_run:
        return [f"[cleanup] (dry-run) ブランチを削除: {name}"]
    res = git(["branch", "-D", name], cwd=cwd)
    if res.returncode != 0:
        return [f"[cleanup] 残す: {name}（削除に失敗: {(res.stderr or res.stdout).strip()[-200:]}）"]
    return [f"[cleanup] ブランチを削除: {name}"]


# ---------------------------------------------------------------------------
# issues
# ---------------------------------------------------------------------------

def slugify(title: str, limit: int = 30) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:limit].strip("-")
    return slug or "issue"


def claims_for(number: int, branches: list[str], prs: list[dict[str, Any]]) -> list[str]:
    """既にその Issue に着手している痕跡（`ai/<N>-…` の枝、枝名か本文・題名が `#N` を指す open な PR）。"""
    branch_re = re.compile(rf"^ai/(?:issue-)?{number}(?:[-/_].*)?$")
    ref_re = re.compile(rf"(?<![\w/]){re.escape('#' + str(number))}(?!\d)")
    found = [f"branch:{b}" for b in branches if branch_re.match(b)]
    for pr in prs:
        head = ((pr.get("head") or {}).get("ref")) or ""
        text = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
        if branch_re.match(head) or ref_re.search(text):
            tag = f"pr:#{pr.get('number')}"
            if tag not in found:
                found.append(tag)
    return found


def issue_report(fc: ForgeClient, label: str = DEFAULT_LABEL) -> list[dict[str, Any]]:
    """ラベル付きの open な Issue を、着手済みかどうか（二重着手の回避）つきで返す。PR は含めない。"""
    issues = fc.issues(label)
    if not issues:
        return []
    branches, prs = fc.branches(), fc.open_prs()
    report = []
    for issue in sorted(issues, key=lambda i: int(i.get("number") or 0)):
        number = int(issue["number"])
        claims = claims_for(number, branches, prs)
        report.append({
            "number": number,
            "title": issue.get("title") or "",
            "url": issue.get("html_url") or issue.get("url") or "",
            "claimed_by": claims,
            "suggested_branch": f"ai/{number}-{slugify(str(issue.get('title') or ''))}",
        })
    return report


def format_report(report: list[dict[str, Any]], label: str) -> list[str]:
    if not report:
        return [f"[issues] ラベル '{label}' の open な Issue はありません"]
    lines = []
    for r in report:
        state = "着手済み(" + ", ".join(r["claimed_by"]) + ")" if r["claimed_by"] else "未着手"
        lines.append(f"[issues] #{r['number']} {r['title']} -> {state}" + ("" if r["claimed_by"] else f" / 枝名: {r['suggested_branch']}"))
    return lines


def init_label(fc: ForgeClient, label: str = DEFAULT_LABEL) -> str:
    created = fc.ensure_label(label, "0e8a16", "AI が自律で着手してよい Issue")
    return f"[issues] ラベル '{label}': {'作成' if created else '既にある'}"
