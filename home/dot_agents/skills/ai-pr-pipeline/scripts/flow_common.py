"""gitea_flow の共有部品: エラー・終了コード・CI の待ち方（run 単位）。標準ライブラリのみ。

保護（必須チェック）を張れない repo では、サーバが「緑になったらマージ」を待ってくれない。そこで
コマンド自身が、対象 HEAD の workflow run（Gitea・GitHub 共通の `actions/runs` 応答形）を数えて緑を判定する。

チェック（status context）単位では判定しない。`needs` を持つ後続 job のチェックは先行 job の完了後に
現れるので、「いま見えているものが全部緑」でマージすると早すぎる（実測: docs/research/agents/ci-wait-target-measurement-2026-12.md）。
run は最後の job まで `completed` にならないので、run 単位なら安全に待てる。
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_TIMEOUT, EXIT_CI_FAILED, EXIT_NO_CI = 0, 1, 2, 3, 4, 5


class FlowError(Exception):
    """利用者に見せてよいメッセージだけを持つエラー。"""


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


def parse_runs(data: Any) -> list[Run]:
    """`actions/runs` の応答（`{"workflow_runs": [...]}`）を Run の一覧にする。想定外の形は空にする。"""
    items = data.get("workflow_runs") if isinstance(data, dict) else None
    runs: list[Run] = []
    for item in items or []:
        if not isinstance(item, dict) or "id" not in item:
            continue
        name = item.get("name") or item.get("display_title") or item.get("path") or str(item["id"])
        runs.append(Run(int(item["id"]), str(name), str(item.get("event") or ""),
                        str(item.get("status") or ""), item.get("conclusion") or None))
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
