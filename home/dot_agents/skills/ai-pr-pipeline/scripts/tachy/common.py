"""tachy の共通部品: エラー・終了コード・CI の待ち方（run 単位）・git 実行・秘密の伏せ字。標準ライブラリのみ。

保護（必須チェック）を張れない repo では、サーバが「緑になったらマージ」を待ってくれない。そこで
コマンド自身が、対象 HEAD の workflow run（Gitea・GitHub 共通の `actions/runs` 応答形）を数えて緑を判定する。

チェック（status context）単位では判定しない。`needs` を持つ後続 job のチェックは先行 job の完了後に
現れるので、「いま見えているものが全部緑」でマージすると早すぎる（実測: docs/research/agents/ci-wait-target-measurement-2026-12.md）。
run は最後の job まで `completed` にならないので、run 単位なら安全に待てる。
"""
from __future__ import annotations

import contextlib
import os
import re
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_TIMEOUT, EXIT_CI_FAILED, EXIT_NO_CI = 0, 1, 2, 3, 4, 5
# 3 色検問（merge_gate.py）の終了コードと同じ値（check は透過返却し、pr / bundle も黄・赤で同じ値を返す）
EXIT_YELLOW, EXIT_RED = 10, 20


class FlowError(Exception):
    """利用者に見せてよいメッセージと機械判定用コードを持つエラー。"""

    def __init__(self, message: str, code: str = "ERROR") -> None:
        super().__init__(message)
        self.code = code


class GateUnavailable(FlowError):
    """サーバ側のゲート（保護＋自動マージ予約）を使えない。auto モードでは run 単位の待機に切り替える合図。"""


SUCCESS_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})


@dataclass(frozen=True)
class Run:
    id: int
    name: str
    event: str
    status: str
    conclusion: str | None


def parse_runs(data: Any, sha: str | None = None) -> list[Run]:
    """`actions/runs` の応答（`{"workflow_runs": [...]}`）を Run の一覧にする。

    fail-closed: 想定外の形・非 dict の要素・必須項目（id・status）の欠落・対象 HEAD（sha）と違う run を、
    黙って捨てず FlowError にする（捨てると、失敗した run を見落として緑と誤判定しうる）。
    """
    items = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise FlowError("actions/runs の応答が想定外の形です（workflow_runs が配列ではありません）")
    runs: list[Run] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise FlowError(f"actions/runs の {i + 1} 件目が想定外の形です（オブジェクトではありません）")
        rid, status = item.get("id"), item.get("status")
        if type(rid) is not int or not isinstance(status, str) or not status:
            raise FlowError(f"actions/runs の {i + 1} 件目に必須項目（id・status）がありません")
        conclusion = item.get("conclusion")
        if conclusion is not None and not isinstance(conclusion, str):
            raise FlowError(f"actions/runs の {i + 1} 件目の conclusion が文字列ではありません")
        if sha is not None:
            got = item.get("head_sha")
            if not isinstance(got, str) or got.lower() != sha.lower():
                raise FlowError(f"actions/runs の {i + 1} 件目（id={rid}）が対象 HEAD {sha[:8]} の run ではありません"
                                "（head_sha が欠落または不一致）")
        name = item.get("name") or item.get("display_title") or item.get("path") or str(rid)
        runs.append(Run(rid, str(name), str(item.get("event") or ""), status, conclusion or None))
    return runs


def judge_runs(runs: list[Run]) -> tuple[str, str]:
    """(none | pending | failed | ok, 表示用の要約)。成功系以外（cancelled・action_required・結論なしを含む）は失敗。"""
    if not runs:
        return "none", "run なし"
    bad = [r for r in runs if r.status == "completed" and r.conclusion not in SUCCESS_CONCLUSIONS]
    if bad:
        return "failed", ", ".join(f"{r.name}={r.conclusion or '結論なし'}" for r in bad)
    done = sum(1 for r in runs if r.status == "completed")
    if done == len(runs):
        return "ok", f"run {done}/{len(runs)} 件が成功"
    return "pending", f"run {done}/{len(runs)} 件が完了"


@dataclass(frozen=True)
class WaitResult:
    state: str  # ok / failed / no-ci / timeout / head-moved
    sha: str
    detail: str
    elapsed: float


def wait_for_runs(
    fetch: Callable[[], tuple[str, list[Run]]], *, grace: float = 30.0, timeout: float = 900.0,
    interval: float = 5.0, settle: float = 3.0,
    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
    log: Callable[[str], None] = print,
) -> WaitResult:
    """`fetch()` が返す (対象 HEAD, その HEAD の全 run) を、緑・赤・CI なしのどれかに確定するまで見る。

    - 失敗は即座に確定する（他の run の完了を待たない）。
    - 緑は「全 run が完了」かつ「その状態が `settle` 秒続き、run が増えない」で確定する（後から現れる run を拾う）。
    - `grace` 秒を過ぎても run が 1 件も無ければ CI なし（`paths` 除外・workflow なし・トリガ違い）。
    - 待機中に HEAD が変わったら head-moved を返す（旧 HEAD の結果でマージしない）。
    """
    start = clock()
    first_sha: str | None = None
    last_sig: tuple | None = None
    ok_since: float | None = None
    ok_sig: tuple | None = None
    while True:
        sha, runs = fetch()
        now = clock() - start
        if first_sha is None:
            first_sha = sha
        elif sha != first_sha:
            return WaitResult("head-moved", sha, f"HEAD が {first_sha[:8]} から {sha[:8]} に変わりました", now)
        state, detail = judge_runs(runs)
        sig = tuple(sorted((r.id, r.status, r.conclusion) for r in runs))
        if sig != last_sig:
            log(f"[wait] {sha[:8]}: {detail}")
            last_sig = sig
        if state == "failed":
            return WaitResult("failed", sha, detail, now)
        if state == "ok":
            if ok_sig != sig:
                ok_sig, ok_since = sig, clock()
            if clock() - (ok_since if ok_since is not None else clock()) >= settle:
                return WaitResult("ok", sha, detail, now)
        else:
            ok_sig, ok_since = None, None
            if state == "none" and now >= grace:
                return WaitResult("no-ci", sha, f"{grace:g} 秒以内に run が現れません", now)
        if now >= timeout:
            return WaitResult("timeout", sha, detail, now)
        sleep(interval)


# ---------------------------------------------------------------------------
# 秘密の取り扱い・API 応答・git
# ---------------------------------------------------------------------------

def redact(text: str, secrets: list[str]) -> str:
    """ログ・エラー文面からトークン（および派生値）を伏せ字にする。"""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def message_of(data: Any) -> str:
    """forge の応答からエラーメッセージを取り出す（300 文字まで）。"""
    if isinstance(data, dict):
        return str(data.get("message") or data.get("error") or "")[:300]
    if isinstance(data, str):
        return data[:300]
    return ""


GitRunner = Callable[..., subprocess.CompletedProcess]


def run_git(args: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300, check=False,
    )


def split_slug(slug: str) -> tuple[str, str]:
    m = re.fullmatch(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?", slug.strip())
    if not m:
        raise FlowError(f"--repo は owner/repo 形式で指定してください: {slug!r}")
    return m.group(1), m.group(2)


_BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


def valid_branch_name(name: object) -> bool:
    """git のブランチ名として安全な形か。先頭 `-`・`..`・`//`・`@{`・末尾の `/`・`.`・`.lock`・空白・制御文字を拒否する。"""
    if not isinstance(name, str) or not name or len(name) > 200 or not _BRANCH_RE.fullmatch(name):
        return False
    if ".." in name or "//" in name or "@{" in name or name.endswith(("/", ".", ".lock")):
        return False
    return not any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))


_REMOTE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def valid_remote_name(name: object) -> bool:
    """git の remote 名として安全な形か（先頭 `-`・`..`・空白・スラッシュを拒否する）。"""
    return isinstance(name, str) and len(name) <= 100 and bool(_REMOTE_RE.fullmatch(name)) and ".." not in name \
        and not name.endswith((".", ".lock"))


def require_branch(name: object, what: str = "ブランチ名") -> str:
    """valid_branch_name を満たさなければ FlowError。CLI 引数・設定・forge の応答のすべてに同じ検証を使う。"""
    if not valid_branch_name(name):
        raise FlowError(f"{what}が不正です: {name!r}（先頭 `-`・`..`・空白・末尾 `/` などは使えません）")
    return str(name)


def require_remote(name: object) -> str:
    if not valid_remote_name(name):
        raise FlowError(f"remote 名が不正です: {name!r}")
    return str(name)


# ---------------------------------------------------------------------------
# ファイル書き込み（symlink 追跡の拒否・原子的置換）
# ---------------------------------------------------------------------------

def ensure_no_symlink_path(base: Path, target: Path) -> None:
    """base（信頼する根。自身は検査しない）から target までの、既に存在する各要素が symlink でないことを確かめる。

    ダングリング symlink も `lstat` で検出する。target が base の外なら拒否する。
    """
    try:
        rel = target.relative_to(base)
    except ValueError:
        raise FlowError(f"書き込み先が境界の外です: {target}（境界: {base}）") from None
    cur = base
    for part in rel.parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return
        except OSError as e:
            raise FlowError(f"{cur} を調べられません: {e}") from None
        if stat.S_ISLNK(st.st_mode):
            raise FlowError(f"symlink は辿りません（書き込みを拒否しました）: {cur}")


def atomic_write_text(path: Path, text: str, *, base: Path | None = None) -> None:
    """同じ親ディレクトリの一時ファイルへ書いてから `os.replace` で置き換える（固定名の一時ファイルは使わない）。

    base を渡すと、base から path までの symlink を書き込みの前後で拒否する。base なしでも path 自身の symlink は拒否する。
    """
    atomic_write_bytes(path, text.encode("utf-8"), base=base)


def atomic_write_bytes(path: Path, data: bytes, *, base: Path | None = None) -> None:
    """`atomic_write_text` のバイト列版（改行・エンコーディングを変えずに書く。復元用）。"""
    if base is not None:
        ensure_no_symlink_path(base, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if base is not None:
        ensure_no_symlink_path(base, path)
    if os.path.islink(path):
        raise FlowError(f"symlink は辿りません（書き込みを拒否しました）: {path}")
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        mode = stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else 0o644  # mkstemp は 0600 で作るため、元の権限に揃える
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
