"""`pr` / `bundle land` / `status` / `doctor` / `cleanup` の本体。標準ライブラリのみ。

着地の流れ（ティアは設定で決まる。gate は検問、auto_merge はマージするか）:

1. 保護枝上での実行を拒否（全ティア）。base ブランチの `.github/tachy.toml` より弱い設定（格下げ）も拒否
2. （client 着地・`--fix`）CI が無ければ最小 CI を足す
3. 公開内容（SHA・宛先・題・本文）を確定し、検問 pre-open
   （checked: 3 色。🔴停止 20・🟡停止 10〔`--open-on-yellow` なら PR 作成まで〕・🟢通過）
4. （bundle 子 PR は検問のあとに枝を作成）検問済みの SHA を明示の refspec で push → PR 作成
5. server（Gitea で保護を張れるとき）は自動マージ予約、client は対象 HEAD の全 run が成功するまで待つ
6. 検問 pre-merge（checked: 🔴停止 20・🟡停止 10・🟢緑）→ auto_merge なら HEAD を指定して squash

終了コード: 0=成功 / 1=エラー / 2=使い方 / 3=待機タイムアウト / 4=CI 失敗・PR クローズ / 5=CI が無い / 10=🟡黄 / 20=🔴赤
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

from .bundle import BUNDLE_SETTLE_SEC, build_land_text, bundle_ref, is_bundle_ref
from .common import (
    EXIT_CI_FAILED,
    EXIT_NO_CI,
    EXIT_OK,
    EXIT_RED,
    EXIT_TIMEOUT,
    EXIT_YELLOW,
    FlowError,
    GateUnavailable,
    judge_runs,
    redact,
    require_branch,
    wait_for_runs,
)
from .config import REPO_CONFIG_REL, TachyConfig, config_from_text, resolve_machine_tier
from .context import Context
from .forge import (
    PrGone,
    current_branch,
    ensure_remote_matches_target,
    head_commit_message,
    push_branch,
    remote_branch_sha,
)
from .gate import GateContext, GateResult, visibility_of
from .onboard import apply_fix, ci_missing
from .protect import ensure_gate, read_protection, schedule_automerge
from .tidy import cleanup

# ---------------------------------------------------------------------------
# 補助
# ---------------------------------------------------------------------------

def _local_sha(ctx: Context, branch: str) -> str:
    """ローカルのブランチ先端のコミット（公開する内容）。無ければ FlowError。"""
    res = ctx.git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}"], cwd=ctx.target.cwd)
    sha = res.stdout.strip().lower()
    if res.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise FlowError(f"ローカルにブランチ '{branch}' がありません（push するコミットを特定できません）")
    return sha


def _head_sha(ctx: Context) -> str:
    res = ctx.git(["rev-parse", "HEAD"], cwd=ctx.target.cwd)
    sha = res.stdout.strip().lower()
    if res.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise FlowError("HEAD のコミットを特定できません")
    return sha


def fetch_trusted(ctx: Context, branch: str) -> str:
    """remote の `branch` の最新コミット（SHA）を取得して返す。fetch に失敗したら FlowError（fail-closed）。

    古い追跡ブランチやローカルの枝へはフォールバックしない。検問の比較元と base の設定は、いま remote にある内容だけを信頼する。
    """
    ensure_remote_matches_target(ctx.target, ctx.git)  # 取得元（git の remote）と操作先（API）が同じ repo であること
    env, secrets = ctx.auth.git_env(ctx.api, ctx.target, ctx.git)
    remote = ctx.target.remote
    tracking = f"refs/remotes/{remote}/{branch}"
    res = ctx.git(["fetch", "--no-tags", "--quiet", "--", remote, f"+refs/heads/{branch}:{tracking}"], cwd=ctx.target.cwd, env=env)
    if res.returncode != 0:
        raise FlowError(f"remote '{remote}' の '{branch}' を fetch できないため停止します（古い追跡ブランチでは検問しません）: "
                        + redact((res.stderr or res.stdout).strip(), secrets)[-300:])
    sha = _resolve_commit(ctx, "FETCH_HEAD")
    if _resolve_commit(ctx, tracking) != sha:
        raise FlowError(f"fetch した '{branch}' の FETCH_HEAD と追跡ブランチ {tracking} の SHA が一致しないため停止します")
    if ctx.fc is not None:
        api_tip = ctx.fc.branch_sha(branch)
        if api_tip != sha:  # 取得元と API の操作先で、同じ枝の先端が違う（別の repo を指している・fetch 後に push された）
            raise FlowError(
                f"git で fetch した '{branch}' の先端（{sha[:8]}）と API の先端（{(api_tip or '無し')[:8]}）が違うため停止します")
    return sha


def _resolve_commit(ctx: Context, rev: str) -> str:
    res = ctx.git(["rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], cwd=ctx.target.cwd)
    sha = res.stdout.strip().lower()
    if res.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise FlowError(f"{rev} のコミットを特定できないため停止します")
    return sha


def _report(ctx: Context, result: GateResult) -> None:
    for line in result.lines():
        ctx.log(line)


def _pre_merge(ctx: Context, number: int, base: str, head: str, sha: str) -> GateResult | None:
    """pre-merge 検問。gate = none は検問なし（None）。mergeable が未計算なら数回待ち直す。"""
    if ctx.gate.name == "none":
        return None
    assert ctx.fc is not None
    pr = ctx.fc.get_pr(number)
    for _ in range(3):
        if pr.get("mergeable") is not None:
            break
        ctx.sleep(2.0)
        pr = ctx.fc.get_pr(number)
    ctx.fc.require_target(pr, base, head)
    decision = ctx.fc.review_decision(number)  # 変更要求（CHANGES_REQUESTED）を落とさない。取得できなければ FlowError
    repo = ctx.fc.repo_info()
    fetch_trusted(ctx, base)  # 比較元の追跡 ref を最新・検証済みにしてから、merge_gate へ ref で渡す
    gctx = GateContext(ctx.root, head, base, ctx.target.remote, sha, ctx.config.require_peer_review,
                       visibility=visibility_of(repo))
    return ctx.gate.pre_merge(gctx, number, pr, repo, decision)


GATE_RANK = {"none": 0, "three-color": 1, "codeowners": 2}
TIER_RANK = {"fast": 0, "checked": 1, "strict": 2}


def weakening(current: TachyConfig, base: TachyConfig) -> list[str]:
    """current が base より弱くなっている点（単調非弱体化の違反）。"""
    problems: list[str] = []
    if TIER_RANK[current.tier] < TIER_RANK[base.tier]:
        problems.append(f"tier が {base.tier} から {current.tier} に下がっています")
    if GATE_RANK.get(current.gate, 0) < GATE_RANK.get(base.gate, 0):
        problems.append(f"gate が {base.gate} から {current.gate} に下がっています")
    if current.auto_merge and not base.auto_merge:
        problems.append("auto_merge が false から true に変わっています")
    if base.require_peer_review and not current.require_peer_review:
        problems.append("require_peer_review が true から false に変わっています")
    return problems


def _base_config_text(ctx: Context, branch: str, sha: str) -> str | None:
    """検証済みの base コミット（sha）の `.github/tachy.toml` の本文。「取得できたが設定なし」は None、取得・解析のエラーは FlowError。"""
    tree = ctx.git(["ls-tree", "-z", sha, "--", REPO_CONFIG_REL], cwd=ctx.target.cwd)
    if tree.returncode != 0:
        raise FlowError(f"base '{branch}' の {REPO_CONFIG_REL} を調べられません（取得エラーのため停止します）")
    entries = [e for e in tree.stdout.split("\0") if e]
    if not entries:
        return None  # base を正常に取得でき、そこに設定が無い
    meta, _, path = entries[0].partition("\t")
    fields = meta.split()
    if len(entries) != 1 or path != REPO_CONFIG_REL or len(fields) != 3 or fields[1] != "blob" or fields[0] not in ("100644", "100755"):
        raise FlowError(
            f"base '{branch}' の {REPO_CONFIG_REL} が通常のファイルではありません（symlink・submodule など）。設定として読みません")
    shown = ctx.git(["show", f"{sha}:{REPO_CONFIG_REL}"], cwd=ctx.target.cwd)
    if shown.returncode != 0:
        raise FlowError(f"base '{branch}' の {REPO_CONFIG_REL} を読めません")
    return shown.stdout


def enforce_base_policy(ctx: Context, bases: dict[str, str]) -> None:
    """作業ブランチの設定が、base（と既定の枝）の `.github/tachy.toml` より弱くなっていたら fail-closed で止める。

    bases は {ブランチ名: fetch 済みの最新コミット SHA}。ティア・ゲート・自動マージ・同僚レビュー必須の格下げで、
    作業ブランチ自身が検問を緩めて着地するのを防ぐ。
    """
    machine, _ = resolve_machine_tier(os.environ, Path.home())
    for branch, sha in bases.items():
        text = _base_config_text(ctx, branch, sha)
        if text is None:
            continue
        base_cfg = config_from_text(text, where=f"base '{branch}' の {REPO_CONFIG_REL}", machine_tier=machine)
        problems = weakening(ctx.config, base_cfg)
        if problems:
            raise FlowError(f"作業ブランチの設定が base '{branch}' の {REPO_CONFIG_REL} より弱くなっているため停止します: "
                            + "；".join(problems) + "。設定の格下げは base 側（レビューを通した変更）で行ってください")


def recheck_base_policy(ctx: Context, base: str) -> None:
    """base（と既定の枝）を fetch し直して、最新の `.github/tachy.toml` に対する単調非弱体化を再評価する。"""
    assert ctx.fc is not None
    default_branch = ctx.fc.repo_info().get("default_branch") or "main"
    shas = {default_branch: fetch_trusted(ctx, default_branch)}
    if base != default_branch:
        shas[base] = fetch_trusted(ctx, base)
    enforce_base_policy(ctx, shas)


def summarize_checks(combined: dict[str, Any]) -> str:
    statuses = combined.get("statuses") or []
    if not statuses:
        return "チェック未報告"
    return ", ".join(f"{s.get('context')}={s.get('status') or s.get('state')}" for s in statuses)


def pr_state(
    ctx: Context, number: int, *, base: str | None = None, head: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert ctx.fc is not None
    pull = ctx.fc.get_pr(number)
    if base is not None and head is not None:
        ctx.fc.require_target(pull, base, head)
    sha = (pull.get("head") or {}).get("sha", "")
    combined: dict[str, Any] = {}
    if sha:
        status, data = ctx.api.request("GET", f"/repos/{ctx.target.owner}/{ctx.target.repo}/commits/{sha}/status")
        if status == 200 and isinstance(data, dict):
            combined = data
    return pull, combined


def wait_for_merge(
    ctx: Context, number: int, *, timeout: float, interval: float = 5.0, base: str | None = None, head: str | None = None,
) -> int:
    """server モード: サーバ側の自動マージ（予約済み）が終わるのを、コミットステータスで見守る（Gitea）。"""
    deadline = ctx.clock() + timeout
    last = ""
    while True:
        pull, combined = pr_state(ctx, number, base=base, head=head)
        if pull.get("merged"):
            ctx.log(f"[pr] マージ完了: #{number}")
            return EXIT_OK
        if pull.get("state") == "closed":
            ctx.log(f"[pr] マージされずクローズ: #{number}")
            return EXIT_CI_FAILED
        summary = summarize_checks(combined)
        if combined.get("state", "") in ("failure", "error"):
            ctx.log(f"[pr] CI 失敗: #{number} {summary}")
            return EXIT_CI_FAILED
        if summary != last:
            ctx.log(f"[pr] 待機中: #{number} {summary}")
            last = summary
        if ctx.clock() >= deadline:
            ctx.log(f"[pr] タイムアウト: #{number} 未マージ（{summary}）。自動マージは予約済みのまま残ります")
            return EXIT_TIMEOUT
        ctx.sleep(interval)


# ---------------------------------------------------------------------------
# 着地（client）
# ---------------------------------------------------------------------------

def land_client(
    ctx: Context, args: Any, number: int, head: str, base: str, *, expect_sha: str = "", merge: bool = True,
) -> int:
    """対象 HEAD の run がすべて成功するのを待ち、検問を通ったら、その HEAD を指定して squash マージする（保護に頼らない着地）。"""
    assert ctx.fc is not None
    fc, log = ctx.fc, ctx.log
    total = float(args.wait or 1800.0)
    deadline = ctx.clock() + total
    grace = float(getattr(args, "grace", 30.0))
    while True:
        try:
            res = wait_for_runs(fc.poll(number, expect_sha, base=base, head=head), grace=grace, timeout=max(deadline - ctx.clock(), 0.0),
                                interval=args.interval, settle=float(getattr(args, "settle", 3.0)),
                                sleep=ctx.sleep, clock=ctx.clock, log=log)
        except PrGone as gone:
            if gone.merged:
                log(f"[pr] マージ完了: #{number}（待機中に他の手段でマージされた）")
                return EXIT_OK
            log(f"[pr] マージされずクローズ: #{number}")
            return EXIT_CI_FAILED
        if res.state == "ok":
            verdict = _pre_merge(ctx, number, base, head, res.sha)
            if verdict is not None:
                _report(ctx, verdict)
                if not verdict.green:
                    log(f"[pr] 検問が {verdict.badge} のため自動マージしません: #{number}（HEAD {res.sha[:8]}）")
                    return verdict.exit_code
            if not merge:
                log(f"[pr] #{number}: HEAD {res.sha[:8]} の {res.detail}を確認しました。"
                    "auto_merge=false のため自動マージを省略しました（PR は open のままです）")
                return EXIT_OK
            recheck_base_policy(ctx, base)  # 待機中に base 側の設定が厳格化されていたら、古い許可のままマージしない
            fc.verify_pr(number, base, head)  # マージ直前にも、宛先・作業ブランチ・repo を取り直して照合する
            outcome, message = fc.merge_pinned(number, res.sha, head)
            if outcome == "merged":
                log(f"[pr] マージ完了: #{number}（HEAD {res.sha[:8]} の {res.detail}を確認して squash）")
                return EXIT_OK
            if outcome == "head-moved":
                log(f"[pr] 確認後に HEAD が変わったためマージしません。新しい HEAD で待ち直します（{message}）")
                expect_sha = ""  # 以後は、PR の head をそのまま追う
                continue
            raise FlowError(f"マージできません: {message}。競合・レビュー必須などの設定を確認してください")
        if res.state == "head-moved":
            log(f"[pr] {res.detail}。新しい HEAD で待ち直します")
            expect_sha = ""
            continue
        if res.state == "failed":
            log(f"[pr] CI 失敗: #{number} {res.detail}")
            return EXIT_CI_FAILED
        if res.state == "no-ci":
            log(f"[pr] CI なし: #{number} {res.detail}。CI が緑になってからだけ取り込む運用のためマージしません。"
                "`pr --fix` で最小 CI を足すか、push・pull_request で動く workflow を足してください")
            return EXIT_NO_CI
        log(f"[pr] タイムアウト: #{number} 未マージ（{res.detail}）。もう一度 `pr` を実行すると同じ PR の続きから待ちます")
        return EXIT_TIMEOUT


# ---------------------------------------------------------------------------
# pr
# ---------------------------------------------------------------------------

def _prepare_bundle(ctx: Context, base: str, default_branch: str, source_sha: str, *, dry_run: bool) -> None:
    """bundle/<id> が無ければ、検証済みの既定の枝の先端（source_sha）から作る（着地済みの名前の使い回しは拒否）。"""
    assert ctx.fc is not None
    fc, log = ctx.fc, ctx.log
    if dry_run:
        log(f"[pr] (dry-run) bundle '{base}' が無ければ '{default_branch}' の先端から作成します（今回は作成しません）")
        return
    if fc.ensure_branch(base, default_branch, source_sha):
        landed, scan_cut = fc.prs_into(base, "merged")
        if scan_cut and not landed:
            log(f"[pr] 警告: 着地済みの PR の走査を上限で打ち切りました。'{base}' が過去に着地済みの名前でないかは確認できていません")
        if landed:  # 着地済みの名前を使い回すと、古い PR を取り込み済みと数えて、別の Issue を閉じうる
            # いま作った空の枝は消す（残すと、次の実行で「既存の bundle」と見なされて、この確認が素通りする）
            removed = fc.delete_branch(base)
            raise FlowError(
                f"bundle '{base}' は、すでに着地した PR（#{landed[0]['number']} など）が向いていた名前です。別の名前を使ってください"
                + ("" if removed else f"（いま作った空の '{base}' を消せませんでした。手で消してください）"))
        log(f"[pr] bundle '{base}' を '{default_branch}' の先端から作成しました")


def cmd_pr(ctx: Context, args: Any) -> int:
    assert ctx.fc is not None
    fc, cfg, gate, log = ctx.fc, ctx.config, ctx.gate, ctx.log
    kind = ctx.kind
    dry_run = bool(getattr(args, "dry_run", False))
    remote_head = bool(getattr(args, "remote_head", False))  # bundle land: head はサーバ上の枝（ローカルに無い）
    info = fc.repo_info()
    default_branch = info.get("default_branch") or "main"
    base = require_branch(args.base or cfg.base_branch or default_branch, "base")
    head = require_branch(args.head or current_branch(ctx.target.cwd, ctx.git), "head")
    if head == base:
        raise FlowError(f"現在のブランチが base '{base}' と同じです。作業ブランチ（例: ai/<題>）で実行してください")
    bundle_base = is_bundle_ref(base)
    if bundle_base:
        base = bundle_ref(base)
    gate.check_branch(head=head, base=base, default_branch=default_branch)

    # base の最新を fetch して信頼する（失敗は停止）。設定の単調非弱体化と、検問の比較元は、この SHA だけを使う
    default_sha = fetch_trusted(ctx, default_branch)
    new_bundle = False
    if base == default_branch:
        base_sha = default_sha
    elif bundle_base and not fc.branch_exists(base):
        # まだ remote に無い bundle: 作成元の検証済みの既定の枝の先端を比較元にする（作成は pre-open を通ったあと）
        new_bundle, base_sha = True, default_sha
    else:
        base_sha = fetch_trusted(ctx, base)
    enforce_base_policy(ctx, {default_branch: default_sha, **({} if base == default_branch else {base: base_sha})})

    mode = args.mode
    if kind == "github":
        if mode == "server":
            raise FlowError("GitHub は --mode server（保護＋自動マージ予約）に未対応です。--mode client（既定）を使ってください")
        mode = "client"
    if gate.name != "none":
        # 検問は「CI が緑になった HEAD」に対して pre-merge を通す必要があるため、サーバ側の自動マージ予約は使えない
        if mode == "server":
            raise FlowError(f"gate = {gate.name} のティアは --mode server（サーバ側の自動マージ予約）に対応しません。client で着地します")
        mode = "client"
    merge = cfg.auto_merge and not getattr(args, "no_auto_merge", False)
    if not merge and gate.name == "none":
        mode = "none"
    if bundle_base:
        # bundle 向け: 保護も自動マージ予約も使わず、CI の完了を待って HEAD を指定して squash する（重い CI は bundle → 既定の枝で 1 回）
        if mode == "server":
            raise FlowError("bundle 向けの PR は --mode server（保護＋自動マージ予約）に対応しません。client（既定）で着地します")
        if mode == "auto":
            mode = "client"

    # 検問なし（fast）は従来の順。検問あり（checked）は、リモートへ書く操作（bundle の枝の作成）を pre-open のあとに回す
    if gate.name == "none":
        if new_bundle:
            _prepare_bundle(ctx, base, default_branch, default_sha, dry_run=dry_run)
        if mode in ("auto", "server") and not dry_run:
            try:
                if (info.get("permissions") or {}).get("admin") is False:
                    raise GateUnavailable("このトークンのユーザーは対象 repo の管理者権限がありません（ブランチ保護は管理者のみ）")
                ensure_gate(ctx.api, ctx.target, base, log=log)
                mode = "server"
            except GateUnavailable as e:
                if mode == "server":
                    raise
                log(f"[pr] サーバ側のゲート（保護＋自動マージ予約）を使えないため、CI の完了を待ってからマージします: {e}")
                mode = "client"

    # 既定の題・本文は、`--fix` が足す CI コミットより前の先端（利用者の変更）から読む。後から読むと CI コミットの件名になる。
    # 公開する内容（題・本文）は、検問の前にここで確定する。
    subject, body = head_commit_message(ctx.target.cwd, ctx.git)
    title = args.title or subject or head
    pr_body = args.body if args.body is not None else body
    if mode == "client" or (mode == "auto" and dry_run):
        if getattr(args, "fix", False):
            if ctx.root is None:
                raise FlowError("git の作業ツリーを特定できません（--fix は作業ツリーで実行します）")
            if dry_run:
                if ci_missing(ctx.root):
                    log("[pr] (dry-run) CI が無いため、実行時は最小 CI を 1 コミットで追加します（今回は追加しません）")
            else:
                apply_fix(ctx.root, kind, base, head, getattr(args, "runs_on", "ubuntu-latest"), ctx.git, log)
        elif not getattr(args, "skip_ci_check", False) and ctx.root is not None and ci_missing(ctx.root):
            log("[pr] CI（push・pull_request で動く workflow）が作業ツリーにありません。"
                "CI が緑になってからだけ取り込む運用のため、push も PR 作成もしません。`pr --fix` で最小 CI を足せます")
            return EXIT_NO_CI

    # 公開する SHA は、CI の追加（--fix）まで済んだあとのローカルブランチの先端。検問も push も、この SHA だけを対象にする。
    checked_sha = "" if remote_head else _local_sha(ctx, head)
    hold = False
    if gate.name != "none":
        local = current_branch(ctx.target.cwd, ctx.git)
        if local != head:
            raise FlowError(f"gate = {gate.name} は現在のブランチ（{local}）を検問するため、--head '{head}' と一致させてください")
        if checked_sha != _head_sha(ctx):
            raise FlowError("検問する HEAD と公開するブランチの先端が一致しません")
        opened = gate.pre_open(GateContext(
            ctx.root, head, base, ctx.target.remote, checked_sha, cfg.require_peer_review, title, pr_body,
            compare_base=default_branch if new_bundle else "", visibility=visibility_of(info)))
        _report(ctx, opened)
        if opened.exit_code == EXIT_RED:
            log("[pr] 検問が 🔴 のため停止します（push も PR 作成もしません）")
            return EXIT_RED
        if opened.exit_code == EXIT_YELLOW:
            if not getattr(args, "open_on_yellow", False):
                log("[pr] 検問が 🟡 のため停止します（push も PR 作成もしません。PR の作成までは `--open-on-yellow`）")
                return EXIT_YELLOW
            hold = True

    if dry_run:
        if gate.name != "none" and new_bundle:
            _prepare_bundle(ctx, base, default_branch, default_sha, dry_run=True)
        log(f"[pr] (dry-run) {head} -> {base} / tier={cfg.tier} gate={gate.name} mode={mode} 自動マージ={'する' if merge else 'しない'}"
            "（push・PR 作成・マージはしません）")
        return EXIT_OK

    if gate.name != "none" and new_bundle:
        _prepare_bundle(ctx, base, default_branch, default_sha, dry_run=False)  # 検問を通ったあとでだけ、リモートに枝を作る

    pushed_sha = ""
    if not remote_head:
        env, secrets = ctx.auth.git_env(ctx.api, ctx.target, ctx.git)
        if not args.no_push:
            push_branch(ctx.target, head, checked_sha, env, secrets, ctx.git, log)
        else:
            remote_sha = remote_branch_sha(ctx.target, head, env, secrets, ctx.git)
            if remote_sha != checked_sha:
                raise FlowError(
                    f"--no-push ですが、リモートの '{head}' が検問済みの先端と一致しません"
                    f"（リモート: {(remote_sha or '（無い）')[:8]} / 手元: {checked_sha[:8]}）。push してから実行してください")
        pushed_sha = checked_sha
    pull, created = fc.create_pr(head, base, title, pr_body)
    log(f"[pr] {'PR 作成' if created else '既存の PR を再利用'}: #{pull['number']}")
    number = int(pull["number"])

    if hold:
        log(f"[pr] 🟡 のためマージはしません: #{number}。人間が確認してください（検問の理由は上記）")
        return EXIT_YELLOW
    if mode == "none":
        log(f"[pr] 自動マージは予約しません: #{number}")
        return EXIT_OK
    if mode == "server":
        # server 予約方式の契約: 予約したあとは CLI が切れてもサーバが自動マージする（ADR-0047 の段 1 の設計）ので、
        # 待機中の base 変更は止められない。そのため予約の直前に、最新の base が（fast かつ auto_merge = true などで）この設定を
        # 許すことを確かめてからサーバへ委ねる。待機中の変更まで止めたいときは `--mode client` かサーバ側の保護変更を使う。
        recheck_base_policy(ctx, base)
        fc.verify_pr(number, base, head)  # 予約の直前に、宛先・作業ブランチ・repo を取り直して照合する
        result = schedule_automerge(ctx.api, ctx.target, number)
        log(f"[pr] 自動マージ: {result}")
        if not result.startswith("failed"):
            if args.wait:
                return wait_for_merge(ctx, number, timeout=args.wait, interval=args.interval, base=base, head=head)
            return EXIT_OK
        if args.mode == "server":
            raise FlowError(f"自動マージを予約できません: {result}。保護（必須チェック）を `init` で確認してください")
        log(f"[pr] 自動マージを予約できないため、CI の完了を待ってからマージします: {result}")
    return land_client(ctx, args, number, head, base, expect_sha=pushed_sha, merge=merge)


# ---------------------------------------------------------------------------
# bundle land
# ---------------------------------------------------------------------------

def cmd_bundle_land(ctx: Context, args: Any) -> int:
    """bundle に取り込み済みの PR を集め、bundle → 既定の枝の PR を作って、CI が緑になったら squash する。

    子の PR は `pr --base bundle/<id>` で着地済みであること。`Closes #N` は子の PR の題・本文から集約して本文に入れる
    （forge は、既定の枝へのマージでしか Issue を閉じない）。
    """
    assert ctx.fc is not None
    fc, log = ctx.fc, ctx.log
    default_branch = fc.repo_info().get("default_branch") or "main"
    enforce_base_policy(ctx, {default_branch: fetch_trusted(ctx, default_branch)})
    if ctx.gate.name != "none":
        raise FlowError(
            f"gate = {ctx.gate.name} のティアでは `bundle land` の集約検問を未実装です（検問はローカルの HEAD を対象にし、"
            "bundle/<id> はサーバ上の枝のため）。現時点では checked ティアでの `bundle land` は未対応です。"
            "通常の `tachy pr` を使ってください（子の PR は各自 pre-open / pre-merge を通過します）")
    ref = bundle_ref(args.id)
    prs, truncated = fc.prs_into(ref, "merged")
    if not prs:
        raise FlowError(f"{ref} に取り込み済みの PR がありません。子の PR を `pr --base {ref}` で先に着地させてください")
    title, body = build_land_text(ref, prs)
    title = args.title or title
    body = args.body if args.body is not None else body
    waiting, _ = fc.prs_into(ref, "open")
    log(f"[bundle] {ref} → {default_branch}: 取り込み済み {len(prs)} 件（" + "、".join(f"#{p['number']}" for p in sorted(
        prs, key=lambda p: int(p["number"]))) + "）")
    if truncated:
        log("[bundle] 警告: PR の走査を上限で打ち切りました。古い PR の `Closes #N` が本文に入っていない可能性があります")
    if waiting:
        log(f"[bundle] 警告: {ref} 向けに open な PR が {len(waiting)} 件あります（" +
            "、".join(f"#{p['number']}" for p in waiting) + "）。着地を待つなら、先にそれらを着地させてください")
    if args.dry_run:
        log(f"[bundle] dry-run: 題: {title}\n{body}")
        return EXIT_OK
    existing = fc.find_pr(ref, default_branch)
    if existing:  # 赤のあとに子を足して再実行したとき、既存の PR の本文（Closes #N）を最新にする
        fc.update_pr(int(existing["number"]), title, body)
    # 常に client: 既定の枝の保護の必須チェックに、後から足した重い CI が入っていなくても、その HEAD の run をすべて待ってから、
    # 確認した HEAD を指定してマージする（server の自動マージ予約は、必須チェックだけを待つ）
    pr_args = argparse.Namespace(
        head=ref, base=default_branch, title=title, body=body, no_push=True, no_auto_merge=False, mode="client", fix=False,
        runs_on="ubuntu-latest", grace=args.grace, wait=args.wait, interval=args.interval, skip_ci_check=True, dry_run=False,
        open_on_yellow=False, remote_head=True,
        # bundle の先端には、子の着地で動いた push の run（軽い CI）が完了済みで残る。PR 作成直後に重い CI の run が登録されるまでの
        # 窓で「全 run 完了」と見誤らないよう、緑の確定までの待ちを通常（3 秒）より長くする
        settle=BUNDLE_SETTLE_SEC)
    return cmd_pr(ctx, pr_args)


# ---------------------------------------------------------------------------
# status / cleanup / doctor
# ---------------------------------------------------------------------------

def cmd_status(ctx: Context, args: Any) -> int:
    assert ctx.fc is not None
    fc, cfg, log = ctx.fc, ctx.config, ctx.log
    head = args.head or current_branch(ctx.target.cwd, ctx.git)
    base = args.base or cfg.base_branch or fc.repo_info().get("default_branch") or "main"
    log(f"[status] tier={cfg.tier} gate={cfg.gate} auto_merge={cfg.auto_merge}（設定元: {cfg.describe_source()}）")
    pull = fc.find_pr(head, base, state="all")
    if pull is None:
        log(f"[status] {head} -> {base}: PR なし")
        return EXIT_OK
    state = "merged" if pull.get("merged") else pull.get("state")
    if ctx.kind == "github":
        fresh = fc.get_pr(int(pull["number"]))
        state = "merged" if fresh.get("merged") else fresh.get("state")
        sha = (fresh.get("head") or {}).get("sha") or ""
        _, detail = judge_runs(fc.runs_for(sha)) if sha else ("none", "run なし")
        log(f"[status] #{pull['number']} {head} -> {base}: {state} / {detail}")
        return EXIT_OK
    _, combined = pr_state(ctx, int(pull["number"]))
    log(f"[status] #{pull['number']} {head} -> {base}: {state} / {summarize_checks(combined)}")
    return EXIT_OK


def cmd_cleanup(ctx: Context, args: Any) -> int:
    assert ctx.fc is not None
    fc = ctx.fc
    base = args.base or ctx.config.base_branch or fc.repo_info().get("default_branch") or "main"

    def update_base() -> str:
        env, secrets = ctx.auth.git_env(ctx.api, ctx.target, ctx.git)
        out = ctx.git(["pull", "--ff-only", "--", ctx.target.remote, base], cwd=ctx.target.cwd, env=env)
        if out.returncode != 0:
            return f"[cleanup] 警告: '{base}' を更新できません: " + redact((out.stderr or out.stdout).strip(), secrets)[-300:]
        return f"[cleanup] '{base}' を更新"

    for line in cleanup(fc, ctx.git, ctx.target.cwd, base, dry_run=args.dry_run, remove_worktrees=args.worktrees,
                        switch=not args.no_switch, update_base=update_base):
        ctx.log(line)
    return EXIT_OK


def cmd_doctor(ctx: Context, args: Any) -> int:
    """接続・認証・解決されたティア/設定元・ゲート種別・CI・保護状態を構造化して表示する（書き込まない）。"""
    cfg, target = ctx.config, ctx.target
    report: dict[str, Any] = {
        "tier": cfg.tier,
        "source": cfg.source,
        "source_path": cfg.source_path,
        "gate": cfg.gate,
        "auth_mode": cfg.auth_mode,
        "auto_merge": cfg.auto_merge,
        "require_peer_review": cfg.require_peer_review,
        "base_branch": cfg.base_branch,
        "forge": ctx.kind,
        "url": target.base_url,
        "repo": f"{target.owner}/{target.repo}",
    }
    problems: list[str] = []
    api = ctx.api
    if api is None:
        try:
            api = ctx.auth.make_api(ctx.kind, target.base_url)
        except FlowError as e:
            problems.append(str(e))
    if ctx.gate.name == "codeowners":
        problems.append("gate = codeowners（strict）は Phase 3 で実装予定のため、いまは使えません")
    if api is not None:
        user = api.call("GET", "/user", expect=(200,))
        report["user"] = user.get("login")
        info = api.call("GET", f"/repos/{target.owner}/{target.repo}", expect=(200,))
        perms = info.get("permissions") or {}
        report["default_branch"] = info.get("default_branch")
        report["permissions"] = {"admin": perms.get("admin"), "push": perms.get("push")}
        report["has_actions"] = info.get("has_actions")
        branch = cfg.base_branch or info.get("default_branch") or "main"
        if ctx.kind == "gitea" and perms.get("admin"):
            try:
                state, _ = read_protection(api, target, branch)
            except FlowError as e:
                state = f"取得失敗（{e}）"
            report["protection"] = {"branch": branch, "state": state}
        elif ctx.kind == "gitea":
            report["protection"] = {"branch": branch, "state": "未確認（管理者権限なし。pr は CI の完了を待つ client で着地）"}
        else:
            report["protection"] = {"branch": branch, "state": "対象外（GitHub は repo 設定を触らず、client で CI の完了を待つ）"}
    if ctx.root is not None:
        report["ci_in_worktree"] = not ci_missing(ctx.root)
    report["problems"] = problems

    if getattr(args, "json", False):
        ctx.log(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        ctx.log(f"[doctor] ティア: {cfg.tier} / 設定元: {cfg.describe_source()}")
        ctx.log(f"[doctor] ゲート: {cfg.gate} / 認証: {cfg.auth_mode} / 自動マージ: {cfg.auto_merge}"
                f" / 同僚レビュー必須: {cfg.require_peer_review} / base: {cfg.base_branch or '（既定の枝）'}")
        if api is not None:
            ctx.log(f"[doctor] 接続 OK: {target.base_url}（{ctx.kind}）/ ユーザー={report['user']}")
            p = report["permissions"]
            ctx.log(f"[doctor] repo {report['repo']}: default_branch={report['default_branch']} admin={p['admin']} "
                    f"push={p['push']} actions={report['has_actions']}")
            ctx.log(f"[doctor] 保護: {report['protection']['branch']} = {report['protection']['state']}")
        if "ci_in_worktree" in report:
            hint = "あり" if report["ci_in_worktree"] else "なし（`init` か `pr --fix` で最小 CI を足せます）"
            ctx.log(f"[doctor] CI（作業ツリー）: {hint}")
        for p in problems:
            ctx.log(f"[doctor] 問題: {p}")
    return EXIT_OK if not problems else 1
