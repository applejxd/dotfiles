"""`pr` / `bundle land` / `status` / `doctor` / `cleanup` の本体。標準ライブラリのみ。

着地の流れ（ティアは設定で決まる。gate は検問、auto_merge はマージするか）:

1. 保護枝上での実行を拒否（全ティア）。base ブランチの `.github/tachy.toml` より弱い設定（格下げ）も拒否
2. （client 着地・`--fix`）CI が無ければ最小 CI を足す
3. 公開内容（SHA・宛先・題・本文）を確定し、検問 pre-open
   （checked: 3 色。🔴停止 20・🟡停止 10〔同僚レビュー待ちだけ、または `--open-on-yellow` なら PR 作成可〕・🟢通過）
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
import sys
import urllib.parse
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .auth import TokenError
from .bundle import BUNDLE_SETTLE_SEC, build_land_text, bundle_ref, is_bundle_ref
from .codeowners import (
    CODEOWNERS_CANDIDATES,
    changed_paths,
    classify_at,
    owned_paths,
    read_codeowners,
)
from .common import (
    EXIT_CI_FAILED,
    EXIT_ERROR,
    EXIT_NO_CI,
    EXIT_OK,
    EXIT_RED,
    EXIT_TIMEOUT,
    EXIT_YELLOW,
    SUCCESS_CONCLUSIONS,
    FlowError,
    GateUnavailable,
    judge_runs,
    redact,
    require_branch,
    wait_for_runs,
)
from .config import (
    REPO_CONFIG_REL,
    TachyConfig,
    config_from_text,
    local_entry,
    local_repos_path,
    resolve_machine_tier,
    validate_entry,
)
from .context import Context
from .contract import (
    code_owner_approval_state,
    decide_next,
    evaluate_approve_gate,
    evaluate_strict_review,
    finalize,
)
from .forge import (
    ApiError,
    ForgeClient,
    GtApi,
    PrGone,
    current_branch,
    ensure_remote_matches_target,
    evaluate_merged_sha,
    head_commit_message,
    missing_gt_scopes,
    probe_gt_auth,
    protection_problems,
    push_branch,
    redact_json,
    remote_branch_sha,
)
from .gate import PROTECTED_BRANCHES, GateContext, GateResult, require_branch_prefix, visibility_of
from .onboard import apply_fix, ci_missing
from .preflight import run_preflight
from .protect import ensure_gate, read_protection, schedule_automerge
from .tidy import Event, cleanup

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


def _auth_trusted(ctx: Context) -> bool:
    """認証アダプタが、信頼済みの base 設定との照合を終えている（鍵の署名・トークン発行をしてよい）か。App 以外は常に True。"""
    return bool(getattr(ctx.auth, "trusted", True))


def _plain_git_env() -> tuple[dict[str, str], list[str]]:
    """tachy 自身は認証を足さない git の環境（本人の git の設定どおり。プロンプトは出さない）。"""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env, []


def remote_default_branch(ctx: Context) -> str:
    """remote の既定の枝（`git ls-remote --symref <remote> HEAD`）。API（トークン）を使わずに知る。取得できなければ FlowError。"""
    env, _ = _plain_git_env()
    res = ctx.git(["ls-remote", "--symref", "--", ctx.target.remote, "HEAD"], cwd=ctx.target.cwd, env=env)
    if res.returncode == 0:
        for line in res.stdout.splitlines():
            m = re.fullmatch(r"ref: refs/heads/(\S+)\tHEAD", line.strip())
            if m:
                return require_branch(m.group(1), "remote の既定の枝")
    raise FlowError(f"remote '{ctx.target.remote}' の既定の枝を取得できないため停止します（信頼済みの base 設定を読めません）")


def establish_trust(ctx: Context, base_arg: str | None = None) -> None:
    """作業ブランチ由来の設定で GitHub App を使う前に、信頼済みの base の `.github/tachy.toml` と照合する。

    repo 内設定（作業ブランチで書き換えられうる）が指す `app_profile` の秘密鍵で署名・トークン発行を行う前に、
    トークンなし（tachy は認証を足さない）で base（既定の枝と対象の枝）を fetch し、単調非弱体化（tier・gate・auth_mode・
    app_profile の格下げ禁止）を確かめる。通ってはじめて `auth.trust()` で署名・トークン発行を許す。
    設定の出所がローカル設定・既定のとき（信頼済み）と、App 以外の認証では何もしない。
    """
    auth = ctx.auth
    if _auth_trusted(ctx):
        return
    ensure_remote_matches_target(ctx.target, ctx.git)
    default_branch = remote_default_branch(ctx)
    base = require_branch(base_arg or ctx.config.base_branch or default_branch, "base")
    shas = {default_branch: fetch_trusted(ctx, default_branch)}
    if base != default_branch:
        shas[base] = fetch_trusted(ctx, base)
    enforce_base_policy(ctx, shas)
    if not _base_vouches_for_app(ctx, base, shas[base], default_branch):
        # base が同じ App を名指しで認めていない（設定が無い初回導入・base が App 未指定・別の枝だけが App 設定を持つ等）:
        # 作業ブランチの `.github/tachy.toml` が指す App を、そのまま信用してはいけない
        # （PR 1 本で任意の App 鍵の署名・トークン発行を起こせてしまう）。本人の明示承認があるときだけ進む
        _require_bootstrap_approval(ctx)
    auth.trust()  # type: ignore[attr-defined]
    if ctx.fc is not None:
        api_default = ctx.fc.repo_info().get("default_branch") or ""
        if api_default != default_branch:
            raise FlowError(f"git の remote の既定の枝（{default_branch}）と API の既定の枝（{api_default or '無し'}）が違うため停止します")


BOOTSTRAP_ENV = "TACHY_ALLOW_BOOTSTRAP_APP"


def _base_vouches_for_app(ctx: Context, base: str, sha: str, default_branch: str) -> bool:
    """base の設定を根拠に、作業ブランチ指定の `app_profile` を信用してよいか。

    次をすべて満たすときだけ True: ① base に `.github/tachy.toml` がある ② その `auth_mode` が github-app で、`app_profile` が
    作業ブランチ側と同じ ③ 取得した base 枝が、設定上の `base_branch` か forge の既定の枝である（作業ブランチが選んだ
    任意の未保護の枝に App 設定を置いて、信頼の根拠にさせない）。
    """
    text = _base_config_text(ctx, base, sha)
    if text is None:
        return False
    if base not in {ctx.config.base_branch, default_branch}:
        return False
    machine, _ = resolve_machine_tier(os.environ, Path.home())
    base_cfg = config_from_text(text, where=f"base '{base}' の {REPO_CONFIG_REL}", machine_tier=machine)
    return base_cfg.auth_mode == "github-app" and bool(base_cfg.app_profile) and base_cfg.app_profile == ctx.config.app_profile


def _require_bootstrap_approval(ctx: Context) -> None:
    """base が作業ブランチ指定の App を認めていないとき、その使用が本人に承認されていなければ FlowError。

    承認は次のどちらか: ① ローカル設定（~/.config/tachy/repos.toml）のこの repo のエントリが同じ `app_profile` を明示している
    （`app_config` と `app_pem` を明示している場合は、その明示パスの鍵を使う）／② 環境変数 TACHY_ALLOW_BOOTSTRAP_APP=<app_profile>。
    """
    profile = ctx.config.app_profile
    if os.environ.get(BOOTSTRAP_ENV) and profile and os.environ[BOOTSTRAP_ENV] == profile:
        return
    path = local_repos_path(os.environ)
    entry = local_entry(path, ctx.target.slugs, explicit=bool(os.environ.get("TACHY_REPOS_CONFIG")))
    if entry is not None:
        raw = validate_entry(f"ローカル repo 設定（{path}）", entry[1], layer="local")
        if profile and raw.get("app_profile") == profile:
            return
        if raw.get("app_config") and raw.get("app_pem"):
            ctx.auth.app_config, ctx.auth.app_pem = raw["app_config"], raw["app_pem"]  # type: ignore[attr-defined]
            return
    raise FlowError(
        f"base が {REPO_CONFIG_REL} で同じ GitHub App（app_profile={profile!r}）を認めていない初回導入（設定なし・App 未指定・"
        "既定の枝や設定上の base_branch 以外の枝など）では、作業ブランチが指定する App で署名・"
        "トークン発行をしません（PR で任意の App 鍵を使わせないため）。使うなら、ローカル設定 ~/.config/tachy/repos.toml の"
        f"この repo のエントリに同じ app_profile（か app_config / app_pem）を明示するか、環境変数 {BOOTSTRAP_ENV}=<app_profile> で"
        "承認してください")


def fetch_trusted(ctx: Context, branch: str) -> str:
    """remote の `branch` の最新コミット（SHA）を取得して返す。fetch に失敗したら FlowError（fail-closed）。

    古い追跡ブランチやローカルの枝へはフォールバックしない。検問の比較元と base の設定は、いま remote にある内容だけを信頼する。
    """
    ensure_remote_matches_target(ctx.target, ctx.git)  # 取得元（git の remote）と操作先（API）が同じ repo であること
    trusted = _auth_trusted(ctx)
    env, secrets = ctx.auth.git_env(ctx.api, ctx.target, ctx.git) if trusted else _plain_git_env()
    remote = ctx.target.remote
    tracking = f"refs/remotes/{remote}/{branch}"
    res = ctx.git(["fetch", "--no-tags", "--quiet", "--no-recurse-submodules", "--", remote, f"+refs/heads/{branch}:{tracking}"],
                  cwd=ctx.target.cwd, env=env)
    if res.returncode != 0:
        raise FlowError(f"remote '{remote}' の '{branch}' を fetch できないため停止します（古い追跡ブランチでは検問しません）: "
                        + redact((res.stderr or res.stdout).strip(), secrets)[-300:])
    sha = _resolve_commit(ctx, "FETCH_HEAD")
    if _resolve_commit(ctx, tracking) != sha:
        raise FlowError(f"fetch した '{branch}' の FETCH_HEAD と追跡ブランチ {tracking} の SHA が一致しないため停止します")
    if ctx.fc is not None and trusted:  # 未信頼のうちは API（トークン）を使わない。信頼確立後の再取得で照合する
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
    ctx.fc.require_target(pr, base, head, expected_number=number)
    decision = ctx.fc.review_decision(number)  # 変更要求（CHANGES_REQUESTED）を落とさない。取得できなければ FlowError
    repo = ctx.fc.repo_info()
    fetch_trusted(ctx, base)  # 比較元の追跡 ref を最新・検証済みにしてから、merge_gate へ ref で渡す
    gctx = GateContext(ctx.root, head, base, ctx.target.remote, sha, ctx.config.require_peer_review,
                       visibility=visibility_of(repo))
    return ctx.gate.pre_merge(gctx, number, pr, repo, decision)


GATE_RANK = {"none": 0, "three-color": 1, "codeowners": 2}
TIER_RANK = {"fast": 0, "checked": 1, "strict": 2}
CI_POLICY_RANK = {"disabled": 0, "auto": 1, "required": 2}


def weakening(current: TachyConfig, base: TachyConfig) -> list[str]:
    """current が base より弱くなっている点（単調非弱体化の違反）。"""
    problems: list[str] = []
    if base.auth_mode == "github-app" and current.auth_mode != "github-app":
        problems.append(f"auth_mode が github-app から {current.auth_mode} に下がっています（提出主体の差し替え）")
    if TIER_RANK[current.tier] < TIER_RANK[base.tier]:
        problems.append(f"tier が {base.tier} から {current.tier} に下がっています")
    if GATE_RANK.get(current.gate, 0) < GATE_RANK.get(base.gate, 0):
        problems.append(f"gate が {base.gate} から {current.gate} に下がっています")
    if CI_POLICY_RANK[current.ci_policy] < CI_POLICY_RANK[base.ci_policy]:
        problems.append(f"ci_policy が {base.ci_policy} から {current.ci_policy} に下がっています")
    if current.auto_merge and not base.auto_merge:
        problems.append("auto_merge が false から true に変わっています")
    if base.require_peer_review and not current.require_peer_review:
        problems.append("require_peer_review が true から false に変わっています")
    if base.branch_prefix and current.branch_prefix != base.branch_prefix:
        shown = "撤去" if not current.branch_prefix else f"{current.branch_prefix!r} に変更"
        problems.append(f"branch_prefix {base.branch_prefix!r} が{shown}されています")
    if base.app_profile and current.app_profile != base.app_profile:
        problems.append(f"app_profile {base.app_profile!r} が変更・撤去されています（提出主体の差し替え）")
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


def enforce_base_policy(ctx: Context, bases: dict[str, str]) -> str | None:
    """作業ブランチの設定が、base（と既定の枝）の `.github/tachy.toml` より弱くなっていたら fail-closed で止める。

    bases は {ブランチ名: fetch 済みの最新コミット SHA}。ティア・ゲート・CI 方針・自動マージ・同僚レビュー必須の格下げで、
    作業ブランチ自身が検問を緩めて着地するのを防ぐ。

    戻り値: 信頼済みの base 設定が定める `branch_prefix`（無ければ None）。cleanup などは作業ブランチ側の値ではなくこれを使う。
    """
    machine, _ = resolve_machine_tier(os.environ, Path.home())
    trusted_prefix: str | None = None
    for branch, sha in bases.items():
        text = _base_config_text(ctx, branch, sha)
        if text is None:
            continue
        base_cfg = config_from_text(text, where=f"base '{branch}' の {REPO_CONFIG_REL}", machine_tier=machine)
        problems = weakening(ctx.config, base_cfg)
        if problems:
            raise FlowError(f"作業ブランチの設定が base '{branch}' の {REPO_CONFIG_REL} より弱くなっているため停止します: "
                            + "；".join(problems) + "。設定の格下げは base 側（レビューを通した変更）で行ってください")
        trusted_prefix = trusted_prefix or base_cfg.branch_prefix
    return trusted_prefix


def recheck_base_policy(ctx: Context, base: str) -> str | None:
    """base（と既定の枝）を fetch し直して、最新の `.github/tachy.toml` に対する単調非弱体化を再評価する。"""
    assert ctx.fc is not None
    default_branch = ctx.fc.repo_info().get("default_branch") or "main"
    shas = {default_branch: fetch_trusted(ctx, default_branch)}
    if base != default_branch:
        shas[base] = fetch_trusted(ctx, base)
    return enforce_base_policy(ctx, shas)


def summarize_checks(combined: dict[str, Any]) -> str:
    statuses = combined.get("statuses") or []
    if not statuses:
        return "チェック未報告"
    return ", ".join(f"{s.get('context')}={s.get('status') or s.get('state')}" for s in statuses)


def pr_state(
    ctx: Context, number: int, *, base: str | None = None, head: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert ctx.fc is not None
    pull = (ctx.fc.verify_pr(number, base, head, purpose="read")
            if base is not None and head is not None else ctx.fc.get_pr(number))
    sha = (pull.get("head") or {}).get("sha", "")
    combined: dict[str, Any] = {}
    if sha:
        status, data = ctx.api.request("GET", f"/repos/{ctx.target.owner}/{ctx.target.repo}/commits/{sha}/status")
        if status == 200 and isinstance(data, dict):
            combined = data
    return pull, combined


def _require_merged_sha(number: int, expect_sha: str, actual_sha: Any) -> None:
    if expect_sha and not evaluate_merged_sha(expect_sha, actual_sha):
        raise FlowError(f"マージ済み PR #{number} の HEAD が push した先端（{expect_sha[:8]}）と一致しません")


def wait_for_merge(
    ctx: Context, number: int, *, timeout: float, interval: float = 5.0, base: str | None = None, head: str | None = None,
    expect_sha: str = "",
) -> int:
    """server モード: Gitea の自動マージを待ち、push した SHA が分かる場合はマージ済みの HEAD と照合する。"""
    deadline = ctx.clock() + timeout
    last = ""
    while True:
        pull, combined = pr_state(ctx, number, base=base, head=head)
        if pull.get("merged") is True:
            _require_merged_sha(number, expect_sha, (pull.get("head") or {}).get("sha"))
            ctx.log(f"[pr] マージ完了: #{number}")
            return EXIT_OK
        if pull.get("state") == "closed":
            ctx.result.update(status="closed", merged=False)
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
                _require_merged_sha(number, expect_sha, gone.head_sha)
                ctx.result.update(status="merged", merged=True)
                log(f"[pr] マージ完了: #{number}（待機中に他の手段でマージされた）")
                return EXIT_OK
            ctx.result["status"] = "closed"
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
                ctx.result["status"] = "submitted"
                log(f"[pr] #{number}: HEAD {res.sha[:8]} の {res.detail}を確認しました。"
                    "auto_merge=false のため自動マージを省略しました（PR は open のままです）")
                return EXIT_OK
            recheck_base_policy(ctx, base)  # 待機中に base 側の設定が厳格化されていたら、古い許可のままマージしない
            fc.verify_pr(number, base, head)  # マージ直前にも、宛先・作業ブランチ・repo を取り直して照合する
            outcome, message = fc.merge_pinned(number, res.sha, head)
            if outcome == "merged":
                ctx.result.update(status="merged", merged=True, head_sha=res.sha)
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


def _skip_checked_ci(cfg: TachyConfig, *, merge: bool, ci_missing_in_worktree: bool = False) -> bool:
    return cfg.tier == "checked" and not merge and (
        cfg.ci_policy == "disabled" or (cfg.ci_policy == "auto" and ci_missing_in_worktree))


def _delete_branch_hints(ctx: Context, info: dict[str, Any]) -> list[str]:
    if ctx.kind != "github" or info.get("delete_branch_on_merge") is not False:
        return []
    target = ctx.target
    web = target.base_url.rstrip("/")
    # GitHub の Target は github.com 固定。リンク・コピペ用コマンドは安全な repo 名だけで組み立てる。
    parts = (target.owner, target.repo)
    if web != "https://github.com" or any(
        part in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts
    ):
        return []
    slug = "/".join(parts)
    hints = [f"マージ後の作業ブランチ自動削除が無効です。{web}/{slug}/settings → General → Automatically delete head branches"]
    perms = info.get("permissions")
    if isinstance(perms, dict) and perms.get("admin") is True:
        # -F は文字列ではなく JSON の真偽値を送り、ホストは実行環境の gh 設定に任せない。
        hints.append(f"管理者が有効にするコマンド: gh api -X PATCH repos/{slug} -F delete_branch_on_merge=true --hostname github.com")
    return hints


def _pr_preflight(ctx: Context, *, head: str = "", base: str = "", base_sha: str = "", checked_sha: str = "",
                  no_push: bool = False, retry_base: str | None = None) -> bool:
    def is_ancestor() -> bool:
        if base_sha == checked_sha:
            return True
        res = ctx.git(["merge-base", "--is-ancestor", base_sha, checked_sha], cwd=ctx.target.cwd)
        if res.returncode not in (0, 1):
            raise FlowError("base が公開予定のコミットの祖先か照合できません")
        return res.returncode == 0

    def workflows_changed() -> bool:
        # rename 元・先の一方が workflow でも検出し、外部 diff は起動しない。
        res = ctx.git(["diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base_sha, checked_sha, "--"],
                      cwd=ctx.target.cwd)
        if res.returncode != 0:
            raise FlowError("公開予定の workflow の変更を照合できません")
        return any(path.casefold().startswith(".github/workflows/") for path in res.stdout.split("\0"))

    def remote_at_head() -> bool:
        try:
            env, secrets = ctx.auth.git_env(ctx.api, ctx.target, ctx.git)
            return remote_branch_sha(ctx.target, head, env, secrets, ctx.git) == checked_sha
        except FlowError:
            return False  # 一致を証明できなければ再開しない。

    complete = bool(base_sha and checked_sha)
    flight = run_preflight(
        slug=f"{ctx.target.owner}/{ctx.target.repo}", env=os.environ,
        check_remote=lambda: ensure_remote_matches_target(ctx.target, ctx.git),
        auth_trusted=_auth_trusted(ctx) if base_sha else None,
        is_ancestor=is_ancestor if complete else None,
        workflows_changed=workflows_changed if complete and ctx.config.auth_mode == "github-app" else None,
        remote_at_head=remote_at_head if no_push else None,
        remote=ctx.target.remote, head=head, checked_sha=checked_sha, base=base, retry_base=retry_base,
    )
    ctx.result["preflight"] = flight.to_dict()
    if not flight.ok:
        ctx.result.update(phase="preflight", status="blocked", reason_code=flight.blocked_reason_code)
        if flight.next_command:
            ctx.result["next_command"] = flight.next_command
        secrets = list(getattr(ctx.auth, "known_secrets", []) or [])
        _say(f"[tachy] エラー: {redact(flight.checks[-1].message, secrets)}")
        if flight.next_command:
            _say(f"[pr] 再開手順: {flight.next_command}")
    return flight.ok


def cmd_pr(ctx: Context, args: Any) -> int:
    if ctx.config.tier == "strict":
        return cmd_pr_strict(ctx, args)
    ctx.result.update(platform=ctx.kind, tier=ctx.config.tier, dry_run=bool(getattr(args, "dry_run", False)))
    if not _pr_preflight(ctx):
        return EXIT_ERROR
    if ctx.fc is None:
        ctx.connect()
    establish_trust(ctx, args.base)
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
    require_branch_prefix(head, cfg.branch_prefix)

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

    checked_sha = "" if remote_head else _local_sha(ctx, head)
    ctx.result.update(branch=head, base=base, repo=f"{ctx.target.owner}/{ctx.target.repo}")
    if not _pr_preflight(ctx, head=head, base=base, base_sha=base_sha, checked_sha=checked_sha,
                         no_push=args.no_push, retry_base=args.base):
        return EXIT_ERROR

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
    if _skip_checked_ci(cfg, merge=merge):
        mode = "none"
        if getattr(args, "fix", False):
            log('[pr] ci_policy=disabled のため --fix による CI の追加は行いません')
    elif not merge and gate.name == "none":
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
            if cfg.auth_mode == "github-app":
                raise FlowError("GitHub App 名義では --fix を使えません（.github/workflows/ は人手で足します）")
            if dry_run:
                if ci_missing(ctx.root):
                    log("[pr] (dry-run) CI が無いため、実行時は最小 CI を 1 コミットで追加します（今回は追加しません）")
            else:
                apply_fix(ctx.root, kind, base, head, getattr(args, "runs_on", "ubuntu-latest"), ctx.git, log)
                fixed_sha = _local_sha(ctx, head)
                if fixed_sha != checked_sha and not _pr_preflight(ctx, head=head, base=base, base_sha=base_sha,
                                                                  checked_sha=fixed_sha, no_push=args.no_push):
                    return EXIT_ERROR
                checked_sha = fixed_sha
        elif not getattr(args, "skip_ci_check", False) and ctx.root is not None and ci_missing(ctx.root):
            if _skip_checked_ci(cfg, merge=merge, ci_missing_in_worktree=True):
                mode = "none"
                log('[pr] CI 未検出（ci_policy=auto）のため CI 待機を省略し、公開前検問を通して PR を提出します。'
                    '外部 CI を待ちたい repo は ci_policy = "required" を設定してください')
            else:
                log(f"[pr] CI（push・pull_request で動く workflow）が作業ツリーにありません（mode={mode} ci_policy={cfg.ci_policy}）。"
                    "CI が緑になってからだけ取り込む運用のため、push も PR 作成もしません。`pr --fix` で最小 CI を足せます")
                if cfg.tier == "checked" and not cfg.auto_merge:
                    log('[pr] CI を使わない repo なら auto_merge = false と ci_policy = "disabled" を設定できます')
                return EXIT_NO_CI

    # 検問と push は preflight を通した SHA を対象にする。
    hold = False
    peer_review_pending = False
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
            peer_review_pending = cfg.tier == "checked" and opened.yellow_only_peer_review
            if not peer_review_pending and not getattr(args, "open_on_yellow", False):
                log("[pr] 検問が 🟡 のため停止します（push も PR 作成もしません。PR の作成までは `--open-on-yellow`）")
                return EXIT_YELLOW
            hold = merge or not peer_review_pending

    if dry_run:
        if gate.name != "none" and new_bundle:
            _prepare_bundle(ctx, base, default_branch, default_sha, dry_run=True)
        log(f"[pr] (dry-run) {head} -> {base} / tier={cfg.tier} gate={gate.name} mode={mode} ci_policy={cfg.ci_policy}"
            f" CI 待機={'省略' if mode == 'none' or hold else 'あり'} 自動マージ={'する' if merge and not hold else 'しない'}"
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
    ctx.result.update(pr_number=number, created=created)
    pr_url = pull.get("html_url")
    if isinstance(pr_url, str) and pr_url.startswith("https://"):
        ctx.result["pr_url"] = pr_url  # HTTP の自己ホスト URL は機械向け出力に載せない。
    if pushed_sha:
        ctx.result["head_sha"] = pushed_sha
    for hint in _delete_branch_hints(ctx, info):
        log(f"[pr] ヒント: {hint}")

    if hold:
        log(f"[pr] 🟡 のためマージはしません: #{number}。人間が確認してください（検問の理由は上記）")
        if peer_review_pending:
            log("[pr] 同僚の Approve を待ちます")
        return EXIT_YELLOW
    if mode == "none":
        ctx.result["status"] = "awaiting-approval" if peer_review_pending else "submitted"
        url = pull.get("html_url")
        head_note = f" / {'検問済み ' if gate.name != 'none' else ''}HEAD {pushed_sha}" if pushed_sha else ""
        log(f"[pr] PR 提出完了: #{number}{f' {url}' if url else ''}{head_note}")
        log(f"[pr] CI 待機は省略しました（ci_policy={cfg.ci_policy}）。自動マージは予約しません: #{number}")
        if peer_review_pending:
            log("[pr] 同僚の Approve とマージ判断を待ちます")
        else:
            log("[pr] PR の差分を人間が確認し、マージを判断してください")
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
                code = wait_for_merge(ctx, number, timeout=args.wait, interval=args.interval,
                                      base=base, head=head, expect_sha=pushed_sha)
                if code == EXIT_OK:
                    ctx.result.update(status="merged", merged=True)
                return code
            ctx.result["status"] = "auto-merge-scheduled"
            return EXIT_OK
        if args.mode == "server":
            raise FlowError(f"自動マージを予約できません: {result}。保護（必須チェック）を `init` で確認してください")
        log(f"[pr] 自動マージを予約できないため、CI の完了を待ってからマージします: {result}")
    return land_client(ctx, args, number, head, base, expect_sha=pushed_sha, merge=merge)


# ---------------------------------------------------------------------------
# strict（GitHub App 名義・CODEOWNERS 検問・サーバ側 Auto-Merge）
# ---------------------------------------------------------------------------

def _say(message: str) -> None:
    """strict の `pr` は標準出力を JSON 結果だけにするため、経過は標準エラーへ出す。"""
    print(message, file=sys.stderr)


def _emit(ctx: Context, result: dict[str, Any], *, exit_code: int = EXIT_OK, command: str = "pr") -> None:
    """結果の JSON（標準出力）。認証アダプタが知るトークン・JWT は、念のため全文字列から伏せ字にしてから出す。"""
    secrets = list(getattr(ctx.auth, "known_secrets", []) or [])
    payload = finalize(result, command=command, exit_code=exit_code, default_phase=command)
    print(json.dumps(redact_json(payload, secrets), ensure_ascii=False, indent=2))


def _await_pr_head(ctx: Context, number: int, base: str, head: str, sha: str) -> dict[str, Any]:
    """PR の head が push した SHA に追いつくまで取り直す（push 直後は遅れうる）。追いつかなければ FlowError。"""
    assert ctx.fc is not None
    for attempt in range(4):
        pull = ctx.fc.verify_pr(number, base, head)
        if (pull.get("head") or {}).get("sha") == sha:
            return pull
        if attempt < 3:
            ctx.sleep(2.0)
    raise FlowError(f"PR #{number} の head が push した先端（{sha[:8]}）と一致しないため停止します（別の push で動いた可能性があります）")


def _wait_strict(ctx: Context, number: int, base: str, head: str, sha: str, *, timeout: float, interval: float) -> str:
    """サーバ側の Auto-Merge が終わるのを見守る。戻り値: merged / closed / head-moved / ci-failed / timeout。

    契約: Auto-Merge の予約は GraphQL の `expectedHeadOid` で、予約時点の HEAD を検問済みの SHA に固定する。予約後に別の主体が
    push した場合は、サーバ側 Ruleset（push による CI の再実行と `dismiss_stale_reviews_on_push`）が最終防壁になる。
    ここでは「マージ成功」を返す前に、PR の head が検問済みの SHA のままであることを確かめ、差し替わっていたら黙って成功にせず
    head-moved（エラー）にする。
    """
    assert ctx.fc is not None
    deadline = ctx.clock() + timeout
    last = ""
    while True:
        pull = ctx.fc.verify_pr(number, base, head, purpose="read")  # 待機中も、宛先・作業ブランチ・repo の改変を見る
        current = ((pull.get("head") or {}).get("sha") or "").lower()
        if pull.get("merged"):
            return "merged" if current == sha.lower() else "head-moved"  # merged の前に head.sha を確かめる（不明も差し替え扱い）
        if pull.get("state") == "closed":
            return "closed"
        if current and current != sha.lower():
            return "head-moved"
        state, detail = judge_runs(ctx.fc.runs_for(current)) if current else ("none", "run なし")
        if state == "failed":
            _say(f"[pr] CI 失敗: #{number} {detail}")
            return "ci-failed"
        if detail != last:
            _say(f"[pr] 待機中: #{number} {detail}")
            last = detail
        if ctx.clock() >= deadline:
            return "timeout"
        ctx.sleep(interval)


def _pinned_problem(pull: dict[str, Any], checked_sha: str, base_sha: str) -> str | None:
    """Auto-Merge 予約の直前の SHA 照合。検問・push した head と、検問の比較元の base からずれていれば理由を返す。"""
    head_sha = ((pull.get("head") or {}).get("sha") or "").lower()
    if head_sha != checked_sha.lower():
        return f"PR の head（{head_sha[:8] or '不明'}）が検問・push した先端（{checked_sha[:8]}）と違います"
    pr_base = (pull.get("base") or {}).get("sha")
    if not isinstance(pr_base, str) or not pr_base:
        return "PR の base.sha を取得できないため、検問の比較元と照合できません"
    if pr_base.lower() != base_sha.lower():
        return (f"PR の base の先頭（{pr_base[:8]}）が検問の比較元（{base_sha[:8]}）と違います。"
                "base が動いたため、もう一度実行して検問し直してください")
    return None


def cmd_pr_strict(ctx: Context, args: Any) -> int:
    code = _cmd_pr_strict(ctx, args)
    # --json なしで既存の検問停止は stderr のみ。完了結果と新規 preflight 停止は JSON。
    if not getattr(args, "json", False) and ("changed_count" in ctx.result or ctx.result.get("status") == "blocked"):
        _emit(ctx, ctx.result, exit_code=code)
    return code


def _cmd_pr_strict(ctx: Context, args: Any) -> int:
    """strict の `pr`: CODEOWNERS 検問 → App 名義で明示 SHA を非強制 push → PR 作成/再利用 → Squash Auto-Merge 予約。

    標準出力は JSON の結果だけ（経過は標準エラー）。保護パスに当たる PR は Code Owner の Approve が要るため、
    `--wait` でも無限に待たず「Approve 待ち」を明示して正常終了する。
    """
    cfg, gate = ctx.config, ctx.gate
    if ctx.kind != "github":
        raise FlowError("strict ティア（GitHub App 名義）は GitHub（github.com）専用です")
    if getattr(args, "fix", False):
        raise FlowError("--fix は strict ティアでは使えません（.github/workflows/** は人手で足します）")
    dry_run = bool(getattr(args, "dry_run", False))
    ctx.result.update(platform=ctx.kind, tier=cfg.tier, auth_mode=cfg.auth_mode, dry_run=dry_run)
    if not _pr_preflight(ctx):
        return EXIT_ERROR
    if ctx.fc is None:
        ctx.connect()
    establish_trust(ctx, args.base)  # 作業ブランチ由来の設定で鍵の署名・トークン発行をする前に、信頼済みの base 設定と照合する
    fc = ctx.fc
    assert fc is not None
    info = fc.repo_info()
    default_branch = info.get("default_branch") or "main"
    base = require_branch(args.base or cfg.base_branch or default_branch, "base")
    if is_bundle_ref(base):
        raise FlowError("strict ティアは bundle 向けの PR に未対応です（通常の `tachy pr` を使ってください）")
    head = require_branch(args.head or current_branch(ctx.target.cwd, ctx.git), "head")
    if head == base:
        raise FlowError(f"現在のブランチが base '{base}' と同じです。作業ブランチ（例: ai/<題>）で実行してください")
    gate.check_branch(head=head, base=base, default_branch=default_branch)  # 保護枝・branch_prefix

    # base の最新を fetch して信頼し（失敗は停止）、設定の単調非弱体化と検問の比較元はこの SHA だけを使う
    default_sha = fetch_trusted(ctx, default_branch)
    base_sha = default_sha if base == default_branch else fetch_trusted(ctx, base)
    enforce_base_policy(ctx, {default_branch: default_sha, **({} if base == default_branch else {base: base_sha})})

    checked_sha = _local_sha(ctx, head)
    ctx.result.update(branch=head, base=base, repo=f"{ctx.target.owner}/{ctx.target.repo}")
    if not _pr_preflight(ctx, head=head, base=base, base_sha=base_sha, checked_sha=checked_sha,
                         no_push=args.no_push, retry_base=args.base):
        return EXIT_ERROR
    subject, body = head_commit_message(ctx.target.cwd, ctx.git)
    title = args.title or subject or head
    pr_body = args.body if args.body is not None else body
    local = current_branch(ctx.target.cwd, ctx.git)
    if local != head:
        raise FlowError(f"strict は現在のブランチ（{local}）を検問するため、--head '{head}' と一致させてください")
    if checked_sha != _head_sha(ctx):
        raise FlowError("検問する HEAD と公開するブランチの先端が一致しません")
    opened = gate.pre_open(GateContext(
        ctx.root, head, base, ctx.target.remote, checked_sha, cfg.require_peer_review, title, pr_body,
        visibility=visibility_of(info), base_sha=base_sha))  # 照合済みの明示 SHA（可変の追跡 ref は読み直さない）
    for line in opened.lines():
        _say(line)
    if opened.exit_code != 0:
        _say("[pr] 検問が停止判定のため停止します（push も PR 作成もしません）")
        return opened.exit_code if opened.exit_code in (EXIT_YELLOW, EXIT_RED) else EXIT_RED
    protected = list(opened.protected_paths)
    result = ctx.result
    result.update(title=title, changed_count=opened.changed_count, protected_paths=protected)
    if dry_run:
        _say(f"[pr] (dry-run) {head} -> {base} / tier={cfg.tier} gate={gate.name}（push・PR 作成・Auto-Merge 予約はしません）")
        return EXIT_OK

    if _local_sha(ctx, head) != checked_sha:
        raise FlowError(f"検問のあとに '{head}' の先端が動いたため停止します（検問した {checked_sha[:8]}）。もう一度実行してください")
    env, secrets = ctx.auth.git_env(ctx.api, ctx.target, ctx.git)
    if not args.no_push:
        # 認証つきの push は作業ツリー由来のフックを動かさない（core.hooksPath の隔離）。代わりに push 先ガードをここで直接実行する
        push_branch(ctx.target, head, checked_sha, env, secrets, ctx.git, _say, guard=True)
    else:
        remote_sha = remote_branch_sha(ctx.target, head, env, secrets, ctx.git)
        if remote_sha != checked_sha:
            raise FlowError(f"--no-push ですが、リモートの '{head}' が検問済みの先端と一致しません"
                            f"（リモート: {(remote_sha or '（無い）')[:8]} / 手元: {checked_sha[:8]}）。push してから実行してください")
    pull, created = fc.create_pr(head, base, title, pr_body)
    number = int(pull["number"])
    _say(f"[pr] {'PR 作成' if created else '既存の PR を再利用'}: #{number}")
    pull = _await_pr_head(ctx, number, base, head, checked_sha)
    for hint in _delete_branch_hints(ctx, info):
        _say(f"[pr] ヒント: {hint}")
    node_id = fc.node_id(pull)
    result.update({
        "dry_run": False, "pr_number": number, "pr_url": pull.get("html_url"), "head_sha": checked_sha, "created": created,
        "auto_merge_enabled": False, "needs_human_approval": bool(protected), "merged": False})

    merge = cfg.auto_merge and not getattr(args, "no_auto_merge", False)
    if not merge:
        _say(f"[pr] 自動マージは予約しません: #{number}")
        result["status"] = "submitted"
        return EXIT_OK
    # 予約の直前に、最新の base がこの設定を許すことと、PR の宛先・作業ブランチ・repo・SHA（検問した head と比較元の base）、
    # 対象枝にサーバが実際に効かせている保護（Ruleset の実効ルール）を取り直して確かめてからサーバへ委ねる（fail-closed）
    recheck_base_policy(ctx, base)
    try:
        latest = fc.verify_pr(number, base, head, require_base_sha=True)  # base.sha の欠落も拒否する
        problem = _pinned_problem(latest, checked_sha, base_sha)
    except FlowError as e:
        problem = str(e)
    if problem is None:
        try:
            missing = protection_problems(fc.effective_branch_rules(base))
        except FlowError as e:
            missing = [str(e)]
        problem = ("対象枝のサーバ側の保護が不十分なため Auto-Merge を予約しません: " + "；".join(missing)) if missing else None
    if problem is not None:
        result["auto_merge_error"] = problem
        _say(f"[pr] Auto-Merge を予約しません: #{number}: {problem}")
        return EXIT_ERROR
    outcome, message = fc.enable_github_automerge(node_id, checked_sha)  # expectedHeadOid: 検問・push した head 以外は予約させない
    if outcome == "failed":
        result["auto_merge_error"] = message
        _say(f"[pr] Auto-Merge を予約できません: #{number}: {message}")
        return EXIT_ERROR
    result["auto_merge_enabled"] = True
    _say(f"[pr] Squash Auto-Merge を予約: #{number}" + ("（既に予約済み）" if outcome == "already-enabled" else ""))
    if protected:
        _say(f"[pr] 保護パス {len(protected)} 件に該当するため、Code Owner の Approve 待ちです"
             "（人間が PR を Approve すると Auto-Merge されます）")
        for path in protected:
            _say(f"[pr]   - {path}")
        result["status"] = "awaiting-approval"
        return EXIT_OK
    if not args.wait:
        result["status"] = "auto-merge-scheduled"
        return EXIT_OK
    outcome = _wait_strict(ctx, number, base, head, checked_sha, timeout=float(args.wait), interval=args.interval)
    result["status"] = outcome
    result["merged"] = outcome == "merged"
    if outcome == "merged":
        _say(f"[pr] マージ完了: #{number}")
        return EXIT_OK
    if outcome == "timeout":
        _say(f"[pr] タイムアウト: #{number} 未マージ。Auto-Merge は予約済みのまま残ります")
        return EXIT_TIMEOUT
    if outcome == "head-moved":
        _say(f"[pr] PR の HEAD が検問済みの SHA（{checked_sha[:8]}）から差し替わりました: #{number}。"
             "マージ済みの場合も、検問していない内容が入った可能性があります。確認してください")
        return EXIT_ERROR
    _say(f"[pr] マージされませんでした: #{number}（{outcome}）")
    return EXIT_CI_FAILED


# ---------------------------------------------------------------------------
# bundle land
# ---------------------------------------------------------------------------

def cmd_bundle_land(ctx: Context, args: Any) -> int:
    """bundle に取り込み済みの PR を集め、bundle → 既定の枝の PR を作って、CI が緑になったら squash する。

    子の PR は `pr --base bundle/<id>` で着地済みであること。`Closes #N` は子の PR の題・本文から集約して本文に入れる
    （forge は、既定の枝へのマージでしか Issue を閉じない）。
    """
    if ctx.config.tier == "strict":
        if ctx.kind != "github":
            raise FlowError("strict ティア（GitHub App 名義）は GitHub（github.com）専用です")
        raise FlowError("strict ティアは `bundle land` に未対応です（通常の `tachy pr` を使ってください）")
    if not _pr_preflight(ctx):
        return EXIT_ERROR
    if ctx.fc is None:
        ctx.connect()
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

def _ci_outcome(conclusions: list[str]) -> str:
    if any(c not in SUCCESS_CONCLUSIONS | {"cancelled", "pending"} for c in conclusions):
        return "failed"
    if "cancelled" in conclusions:
        return "cancelled"
    if "pending" in conclusions:
        return "pending"
    return "green" if conclusions else "none"


def _strict_required_ci(fc: ForgeClient, rules: list[dict[str, Any]], sha: str) -> str:
    """実効 Ruleset の必須コンテキストを、その SHA のチェックで照合する。未到着の必須チェックは緑にしない。"""
    required = set()
    for rule in rules:
        if rule.get("type") != "required_status_checks":
            continue
        params = rule.get("parameters")
        checks = params.get("required_status_checks") if isinstance(params, dict) else None
        if not isinstance(checks, list) or not checks:
            raise FlowError("必須チェックの定義を確認できません")
        for check in checks:
            name = check.get("context") if isinstance(check, dict) else None
            app = check.get("integration_id") if isinstance(check, dict) else None
            if not isinstance(name, str) or not name or (app is not None and type(app) is not int):
                raise FlowError("必須チェックの名前・発行元を確認できません")
            required.add((name, app if app and app > 0 else None))
    if not required:
        return "none"
    rows = fc.pages(f"{fc.root}/commits/{sha}/check-runs?filter=latest", key="check_runs", what="必須チェック",
                    ident=lambda c: c.get("id") if isinstance(c, dict) else None)
    checks_by_name: dict[str, list[tuple[int | None, str]]] = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("head_sha") != sha or not isinstance(row.get("name"), str)
                or not isinstance(row.get("status"), str)):
            raise FlowError("チェックの応答を対象 SHA と照合できません")
        issuer = row.get("app")
        app_id = issuer.get("id") if isinstance(issuer, dict) else None
        result = row.get("conclusion")
        conclusion = result if isinstance(result, str) else "unknown"
        checks_by_name.setdefault(row["name"], []).append(
            (app_id, conclusion if row["status"] == "completed" else "pending"))
    # 発行元を限定していない場合、同名の commit status も必須になる。
    # 発行元が必須の context では、発行元を照合できるチェックランだけを採用する。
    if any(app is None for _, app in required):
        statuses = fc.pages(f"{fc.root}/commits/{sha}/status", key="statuses", what="コミットステータス")
        for row in statuses:
            if not isinstance(row, dict) or not isinstance(row.get("context"), str) or not isinstance(row.get("state"), str):
                raise FlowError("コミットステータスを確認できません")
            checks_by_name.setdefault(row["context"], []).append((None, row["state"]))
    conclusions = []
    for name, app in required:
        matches = [result for issuer, result in checks_by_name.get(name, ()) if app is None or app == issuer]
        conclusions.extend(matches or ["pending"])
    return _ci_outcome(conclusions)


def _strict_review(fc: ForgeClient, number: int, base: str, sha: str, base_sha: str) -> tuple[str, str, bool, Any]:
    """GitHub の判定を 1 回の問い合わせで読む: (reviewDecision, mergeStateStatus, Draft か, 最新レビューの一覧)。

    latestOpinionatedReviews は書込権限のある人ごとの最新レビューで、取り下げられた承認は DISMISSED になる。
    """
    query = """query($owner: String!, $repo: String!, $number: Int!) {
      repository(owner: $owner, name: $repo) {
        pullRequest(number: $number) {
          state headRefOid baseRefName baseRefOid reviewDecision isDraft mergeStateStatus
          latestOpinionatedReviews(first: 100, writersOnly: true) {
            pageInfo { hasNextPage }
            nodes { state author { login } commit { oid } }
          }
        }
      }
    }"""
    data = fc.api.call("POST", "/graphql", {
        "query": query, "variables": {"owner": fc.owner, "repo": fc.repo, "number": number},
    }, expect=(200,))
    try:
        pr = data["data"]["repository"]["pullRequest"]
        decision = pr["reviewDecision"]
        merge_state, is_draft, reviews = pr["mergeStateStatus"], pr["isDraft"], pr["latestOpinionatedReviews"]
        observed = (pr["state"], pr["headRefOid"], pr["baseRefName"], pr["baseRefOid"])
        if (data.get("errors") or observed != ("OPEN", sha, base, base_sha)  # 宛先が変わればルールも変わる
                or decision not in (None, "APPROVED", "REVIEW_REQUIRED", "CHANGES_REQUESTED")
                or not isinstance(merge_state, str) or type(is_draft) is not bool):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise FlowError("必須レビューの判定を対象 SHA と照合できません") from exc
    return decision or "", merge_state, is_draft, reviews


def _strict_code_owner_evidence(
    ctx: Context, rules: list[dict[str, Any]], reviews: Any, base_sha: str, sha: str,
) -> tuple[str, str]:
    """reviewDecision が空のときの根拠: (変更要求があれば CHANGES_REQUESTED, Code Owner の承認の状態)。"""
    try:
        if reviews["pageInfo"]["hasNextPage"] is not False or not isinstance(reviews["nodes"], list):
            raise ValueError
        nodes = []
        for review in reviews["nodes"]:
            state, author, commit = review["state"], review["author"], review["commit"]
            # 削除済みアカウントの author と、失われたコミットの commit は null になる（中の項目は null にならない）。
            login = None if author is None else author["login"]
            oid = None if commit is None else commit["oid"]
            if (state not in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING")
                    or (author is not None and not isinstance(login, str))
                    or (commit is not None and not isinstance(oid, str))):
                raise ValueError
            nodes.append((state, login, oid))
    except (KeyError, TypeError, ValueError) as exc:
        raise FlowError("最新レビューの一覧を確認できません") from exc
    if any(state == "CHANGES_REQUESTED" for state, _, _ in nodes):
        return "CHANGES_REQUESTED", "missing"
    required = False
    for rule in rules:
        if rule.get("type") != "pull_request":
            continue
        params = rule.get("parameters")
        value = params.get("require_code_owner_review") if isinstance(params, dict) else None
        if type(value) is not bool:
            raise FlowError("Code Owner の承認を求めるルールを確認できません")
        required = required or value
    if not required:
        return "", "satisfied"
    _, text = read_codeowners(ctx.git, ctx.target.cwd, base_sha)
    owners = owned_paths(text, changed_paths(ctx.git, ctx.target.cwd, base_sha, sha))
    # 持ち主と突き合わせられない（author が null の）承認は数えない。
    approved = [(login, oid) for state, login, oid in nodes if state == "APPROVED" and login is not None]
    return "", code_owner_approval_state(
        owners, [login for login, _ in approved], [login for login, oid in approved if oid == sha])


def _require_valid_codeowners(fc: ForgeClient, base_sha: str) -> None:
    """承認を依頼する前に、GitHub 自身が CODEOWNERS の構文・持ち主の誤りを報告していないことを確かめる。

    GitHub は不存在の持ち主などを無視するので、誤りがあれば手元の照合は根拠にならない。
    """
    status, data = fc.api.request("GET", f"{fc.root}/codeowners/errors?ref={base_sha}")
    if status != 200 or not isinstance(data, dict) or data.get("errors") != []:
        raise FlowError("base の CODEOWNERS に誤りが無いことを確認できません（codeowners/errors）。承認は依頼しません")


def _status_json(ctx: Context, args: Any, head: str, base: str, pull: dict | None) -> int:
    assert ctx.fc is not None
    fc, tier = ctx.fc, ctx.config.tier
    state, required_ci, decision = "none", "none", ""
    sha_match = base_up_to_date = awaiting = approved = False
    expected = args.expect_sha.lower() if args.expect_sha is not None else None
    expected_sha_source = "explicit" if expected is not None else "local"
    if expected is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected):
        raise FlowError("--expect-sha には短縮していない SHA を指定してください")
    pr_fields = {}
    if pull is not None:
        number = int(pull["number"])
        fresh = fc.verify_pr(number, base, head, purpose="read")
        state = "merged" if fresh.get("merged") is True else fresh.get("state")
        if state not in ("open", "merged", "closed"):
            raise FlowError("PR の開閉状態を確認できません")
        raw_sha = (fresh.get("head") or {}).get("sha")
        sha = raw_sha.lower() if isinstance(raw_sha, str) else None
        if expected is None and state in ("open", "merged"):
            expected = _local_sha(ctx, head)
        sha_match = evaluate_merged_sha(expected or "", sha)
        pr_fields = {"pr_number": number, "pr_url": fresh.get("html_url"), "head_sha": sha,
                     "auto_merge_enabled": bool(fresh.get("auto_merge"))}
        if state == "open" and sha_match and sha is not None:
            base_sha = fetch_trusted(ctx, base)
            ancestor = ctx.git(["merge-base", "--is-ancestor", base_sha, sha], cwd=ctx.target.cwd)
            if ancestor.returncode not in (0, 1):
                raise FlowError("PR の HEAD と最新 base の祖先関係を確認できません")
            base_up_to_date = ancestor.returncode == 0
            if base_up_to_date:
                if tier == "strict":
                    rules = fc.effective_branch_rules(base)  # CI と承認の判定に同じ応答を使う
                    required_ci = _strict_required_ci(fc, rules, sha)
                    decision, merge_state, is_draft, reviews = _strict_review(fc, number, base, sha, base_sha)
                    awaiting = decision == "REVIEW_REQUIRED"
                    if required_ci == "green":  # CI が緑でなければ承認もマージも案内しないので、確定を求めない
                        owner_approval = "satisfied"
                        if decision == "":
                            decision, owner_approval = _strict_code_owner_evidence(ctx, rules, reviews, base_sha, sha)
                        awaiting = evaluate_strict_review(review_decision=decision, merge_state=merge_state,
                                                          is_draft=is_draft, owner_approval=owner_approval)
                        if awaiting and decision == "":
                            _require_valid_codeowners(fc, base_sha)
                else:
                    required_ci = _ci_outcome([
                        (r.conclusion or "unknown") if r.status == "completed" else "pending" for r in fc.runs_for(sha)
                    ])
                    if ctx.config.require_peer_review:
                        decision = fc.review_decision(number)
                        awaiting = not decision
                approved = decision == "APPROVED"
    gate = evaluate_approve_gate(pr_state=state, sha_match=sha_match, base_up_to_date=base_up_to_date,
                                 required_ci=required_ci, review_decision=decision, awaiting_approval=awaiting,
                                 expected_sha_source=expected_sha_source)
    budgets = {key: getattr(args, key) for key in ("reruns_used", "fix_rounds_used", "base_updates_used")}
    status, reason, actor, action = decide_next({**gate, **budgets, "tier": tier, "approved": approved,
                                                "auto_merge_enabled": pr_fields.get("auto_merge_enabled", False)})
    # 変更要求は「承認不要」とは別。CI の観測値は変えず、安全側で停止する。
    if reason == "READY_TO_MERGE" and decision == "CHANGES_REQUESTED":
        status, reason, actor, action = "blocked", "REVIEW_CHANGES_REQUESTED", "human", "stop"
    _emit(ctx, {**pr_fields, **budgets, "platform": ctx.kind, "tier": tier, "branch": head, "base": base,
                "expected_sha": expected, "approve_gate": gate, "status": status, "reason_code": reason,
                "next_actor": actor, "next_action": action}, command="status")
    return EXIT_OK


def cmd_status(ctx: Context, args: Any) -> int:
    assert ctx.fc is not None
    fc, cfg, log = ctx.fc, ctx.config, ctx.log
    establish_trust(ctx, args.base)  # 作業ブランチ由来の App 設定は、信頼済みの base 設定と照合してから使う
    head = args.head or current_branch(ctx.target.cwd, ctx.git)
    base = args.base or cfg.base_branch or fc.repo_info().get("default_branch") or "main"
    if getattr(args, "json", False):
        return _status_json(ctx, args, head, base, fc.find_pr(head, base, state="all"))
    log(f"[status] tier={cfg.tier} gate={cfg.gate} auto_merge={cfg.auto_merge}（設定元: {cfg.describe_source()}）")
    pull = fc.find_pr(head, base, state="all")
    if pull is None:
        log(f"[status] {head} -> {base}: PR なし")
        return EXIT_OK
    if cfg.tier == "strict":
        return _status_strict(ctx, int(pull["number"]), head, base)
    if ctx.kind == "github":
        fresh = fc.verify_pr(int(pull["number"]), base, head, purpose="read")
        state = "merged" if fresh.get("merged") else fresh.get("state")
        sha = (fresh.get("head") or {}).get("sha") or ""
        _, detail = judge_runs(fc.runs_for(sha)) if sha else ("none", "run なし")
        log(f"[status] #{pull['number']} {head} -> {base}: {state} / {detail}")
        return EXIT_OK
    fresh, combined = pr_state(ctx, int(pull["number"]), base=base, head=head)
    state = "merged" if fresh.get("merged") is True else fresh.get("state")
    log(f"[status] #{pull['number']} {head} -> {base}: {state} / {summarize_checks(combined)}")
    return EXIT_OK


def _status_strict(ctx: Context, number: int, head: str, base: str) -> int:
    """strict: PR の状態・CI・Auto-Merge の予約・レビュー・保護パス該当（信頼済み base の CODEOWNERS で判定）を表示する。"""
    assert ctx.fc is not None
    fc, log = ctx.fc, ctx.log
    fresh = fc.verify_pr(number, base, head, purpose="read")
    state = "merged" if fresh.get("merged") else fresh.get("state")
    sha = (fresh.get("head") or {}).get("sha") or ""
    _, detail = judge_runs(fc.runs_for(sha)) if sha else ("none", "run なし")
    decision = fc.review_decision(number)
    auto = "予約済み" if fresh.get("auto_merge") else "未予約"
    log(f"[status] #{number} {head} -> {base}: {state} / {detail} / Auto-Merge: {auto} / レビュー: {decision or 'なし'}")
    files = fc.pages(f"{fc.root}/pulls/{number}/files", what="PR のファイル",
                     ident=lambda f: f.get("filename") if isinstance(f, dict) else None)
    paths: list[str] = []
    for item in files:
        if isinstance(item, dict):
            paths += [p for p in (item.get("filename"), item.get("previous_filename")) if isinstance(p, str) and p]
    rel, cls = classify_at(ctx.git, ctx.target.cwd, fetch_trusted(ctx, base), paths)
    if cls.protected:
        log(f"[status] 保護パス {len(cls.protected)} 件（{rel}）: Code Owner の Approve が必要です")
        for path in cls.protected:
            log(f"[status]   - {path}")
    else:
        log("[status] 保護パスなし")
    for path in cls.case_evasion:
        log(f"[status] 警告: 大文字小文字すり抜けの候補: {path}")
    return EXIT_OK


def cmd_cleanup(ctx: Context, args: Any) -> int:
    assert ctx.fc is not None
    fc = ctx.fc
    establish_trust(ctx, args.base)  # 作業ブランチ由来の App 設定は、信頼済みの base 設定と照合してから使う
    info = fc.repo_info()
    default_branch = info.get("default_branch") or "main"
    base = require_branch(args.base or ctx.config.base_branch or default_branch, "base")
    # 全ティア共通: 認証つきの pull・ローカル枝の削除・切替の前に、取得元（git の remote）と操作先（API）の一致と、
    # base の設定（単調非弱体化）を照合する。作業ブランチ側でティアを格下げしても、この照合は飛ばせない
    ensure_remote_matches_target(ctx.target, ctx.git)
    trusted_prefix = recheck_base_policy(ctx, base)
    branch_prefix = trusted_prefix or ctx.config.branch_prefix
    protected = frozenset({*PROTECTED_BRANCHES, base, default_branch})

    def update_base() -> Event:
        def failure(message: str) -> Event:
            return Event(None, "error", "BASE_PULL_FAILED", None, f"[cleanup] 警告: '{base}' を更新できません: {message}")

        try:
            env, secrets = ctx.auth.git_env(ctx.api, ctx.target, ctx.git)
        except FlowError as e:
            return failure(str(e))
        out = ctx.git(["pull", "--ff-only", "--no-recurse-submodules", "--", ctx.target.remote, base], cwd=ctx.target.cwd, env=env)
        if out.returncode != 0:
            return failure(redact((out.stderr or out.stdout).strip(), secrets)[-300:])
        return Event(None, "done", "OK", None, f"[cleanup] '{base}' を更新")

    events = cleanup(fc, ctx.git, ctx.target.cwd, base, dry_run=args.dry_run, remove_worktrees=args.worktrees,
                     switch=not args.no_switch, update_base=update_base, protected=protected,
                     branch_prefix=branch_prefix, strict_reads=getattr(args, "json", False))
    if not getattr(args, "json", False):
        for event in events:
            ctx.log(event.line)
        return EXIT_OK
    outcomes = {e.outcome for e in events}
    status = "error" if "error" in outcomes else "deferred" if "deferred" in outcomes else "ok"
    code = EXIT_ERROR if status == "error" else EXIT_OK
    reason = {"error": "CLEANUP_ERROR", "deferred": "CLEANUP_DEFERRED", "ok": "OK"}[status]
    _emit(ctx, {"status": status, "platform": ctx.kind, "reason_code": reason,
                "next_actor": "none" if status == "ok" else "human", "next_action": "none" if status == "ok" else "stop",
                "events": [asdict(event) for event in events]}, exit_code=code, command="cleanup")
    return code


def _doctor_auth_error(ctx: Context, report: dict[str, Any], error: FlowError, *, checking_repo: bool = False) -> None:
    if isinstance(error, TokenError):
        report.update(auth_source=error.source, auth_status=error.code, remediation=error.remediation)
        return
    if isinstance(error, ApiError):
        if error.kind == "connection":
            report.update(auth_status="connection_error", remediation="接続先 URL・ネットワーク・TLS 設定を確認してください")
        elif checking_repo and error.status in (403, 404):
            report.update(
                auth_status="repo_forbidden",
                remediation="repo 名・コラボレータ設定・対象 repo へのアクセス権限を確認してください",
            )
        elif error.kind == "auth" or error.status in (401, 403):
            if ctx.kind == "gitea":
                remediation = (
                    f"`gt auth login --host {ctx.target.base_url}` で再認証するか、"
                    "明示 PAT の `read:user` / `write:repository` スコープを確認してください"
                )
            else:
                remediation = "GitHub の認証と権限を確認してください"
            report.update(auth_status="auth_rejected", remediation=remediation)


def _doctor_user_repo(ctx: Context, api: Any, report: dict[str, Any], problems: list[str]) -> dict[str, Any] | None:
    for name, path in (("ユーザー", "/user"), ("repo", f"/repos/{ctx.target.owner}/{ctx.target.repo}")):
        try:
            data = api.call("GET", path, expect=(200,))
            if not isinstance(data, dict):
                raise FlowError(f"{name}の応答が想定外の形です")
        except FlowError as e:
            _doctor_auth_error(ctx, report, e, checking_repo=name == "repo")
            # gt の認証値を tachy は知らないため、応答本文や CLI の生エラーを診断へ転載しない。
            detail = f"（HTTP {e.status}）" if isinstance(e, ApiError) and e.status is not None else ""
            problems.append(f"{name}を確認できません{detail}" if isinstance(api, GtApi) else str(e))
            return None
        if name == "ユーザー":
            report["user"] = data.get("login")
        else:
            return data
    return None


def _doctor_gt_hint(ctx: Context, gt_info: dict[str, Any]) -> str | None:
    helper = gt_info.get("git_credential_helper")
    if helper and str(helper).strip().casefold() not in ("", "none", "false"):
        return None
    target = ctx.target
    remote = ctx.git(["remote", "get-url", "--", target.remote], cwd=target.cwd)
    if remote.returncode == 0 and remote.stdout.strip().startswith(("http://", "https://")):
        return f"HTTP(S) remote の Git 認証を設定してください: `gt auth setup-git --host {target.base_url}`"
    return None


def cmd_doctor(ctx: Context, args: Any) -> int:
    """接続・認証・解決されたティア/設定元・ゲート種別・CI・保護状態を構造化して表示する（書き込まない）。"""
    cfg, target = ctx.config, ctx.target
    report: dict[str, Any] = {
        "tier": cfg.tier,
        "source": cfg.source,
        "source_path": cfg.source_path,
        "gate": cfg.gate,
        "auth_mode": cfg.auth_mode,
        "auth_source": None,
        "auth_status": "error",
        "remediation": None,
        "auto_merge": cfg.auto_merge,
        "ci_policy": cfg.ci_policy,
        "require_peer_review": cfg.require_peer_review,
        "base_branch": cfg.base_branch,
        "forge": ctx.kind,
        "url": target.base_url,
        "repo": f"{target.owner}/{target.repo}",
    }
    problems: list[str] = []
    info: dict[str, Any] = {}
    api = ctx.api
    app_mode = cfg.auth_mode == "github-app"
    trust_failed = False
    if (app_mode or not _auth_trusted(ctx)) and ctx.kind == "github":  # GitHub 以外は make_api が「GitHub 専用」の問題として報告する
        try:
            establish_trust(ctx, None)  # 作業ブランチ由来の設定の鍵で署名・トークン発行をする前に、信頼済みの base 設定と照合する
        except FlowError as e:
            trust_failed = True
            api = None
            problems.append(str(e))
    if api is None and not trust_failed:
        try:
            api = ctx.auth.make_api(ctx.kind, target.base_url)
        except FlowError as e:
            _doctor_auth_error(ctx, report, e)
            problems.append(str(e))
    if app_mode:
        report["branch_prefix"] = cfg.branch_prefix
        report["app_profile"] = cfg.app_profile
        report["auth_source"] = f"github-app:{cfg.app_profile or '（明示パス）'}"
    elif api is not None:
        report["auth_source"] = getattr(ctx.auth, "last_source", None) or ("gh" if ctx.kind == "github" else None)
    scopes = None
    if isinstance(api, GtApi):
        gt_info = getattr(ctx.auth, "last_gt_info", None) or {}
        verification = probe_gt_auth(target.base_url, user=api.user, verify=True, env=getattr(ctx.auth, "env", None))
        scopes = verification.get("scopes")
        report["gt"] = {key: gt_info.get(key) for key in ("user", "credential_store", "git_credential_helper", "method")}
        report["gt"].update(scopes=scopes, verified=verification.get("verified"))
    if api is not None and app_mode:
        # Installation Token は `/user` を呼べない。App 設定の疎通と repo への到達を確かめる。
        try:
            info = ForgeClient(ctx.kind, api, target.owner, target.repo).repo_info()
        except FlowError as e:
            _doctor_auth_error(ctx, report, e, checking_repo=True)
            problems.append(str(e))
            api = None
    if api is not None and app_mode:
        report["auth_status"] = "ok"
        branch = cfg.base_branch or info.get("default_branch") or "main"
        report["app"] = {"profile": cfg.app_profile, "installation_token": "発行できました（値は表示しません）"}
        report["default_branch"] = info.get("default_branch")
        report["allow_auto_merge"] = info.get("allow_auto_merge")
        if info.get("allow_auto_merge") is False:
            problems.append("repo の設定で Auto-Merge が無効です（Settings → General → Allow auto-merge）")
        found = ""
        try:
            for rel in CODEOWNERS_CANDIDATES:
                ref = urllib.parse.quote(branch, safe="")
                status, _ = api.request("GET", f"/repos/{target.owner}/{target.repo}/contents/{rel}?ref={ref}")
                if status == 200:
                    found = rel
                    break
        except FlowError as e:
            problems.append(f"CODEOWNERS を確認できません: {e}")
        report["codeowners"] = {"branch": branch, "path": found or None}
        if not found:
            problems.append(f"base '{branch}' に CODEOWNERS がありません（strict ティアは保護パスを判定できません）")
        try:
            missing = protection_problems(ForgeClient(ctx.kind, api, target.owner, target.repo).effective_branch_rules(branch))
            report["protection"] = {
                "branch": branch, "state": "ok" if not missing else "不十分", "problems": missing,
                "scope": "実効ルール（GET /rules/branches/{base}）のみ。バイパス無しの検証は init --apply（管理者権限）が担保"}
        except FlowError as e:
            missing = [str(e)]
            report["protection"] = {"branch": branch, "state": "確認できません", "problems": missing}
        problems += [f"対象枝 '{branch}' のサーバ側の保護: {m}" for m in missing]
    elif api is not None and (user_info := _doctor_user_repo(ctx, api, report, problems)) is not None:
        info = user_info
        perms = info.get("permissions") if isinstance(info.get("permissions"), dict) else {}
        report["auth_status"] = "ok"
        if perms.get("push") is False:
            problems.append("対象 repo への push 権限がありません")
            report.update(auth_status="repo_no_push", remediation="対象 repo の書き込み権限を管理者に確認してください")
        report["default_branch"] = info.get("default_branch")
        report["permissions"] = {"admin": perms.get("admin"), "push": perms.get("push")}
        report["has_actions"] = info.get("has_actions")
        branch = cfg.base_branch or info.get("default_branch") or "main"
        if ctx.kind == "gitea" and perms.get("admin"):
            try:
                state, _ = read_protection(api, target, branch)
            except FlowError as e:
                state = "取得失敗" if isinstance(api, GtApi) else f"取得失敗（{e}）"
            report["protection"] = {"branch": branch, "state": state}
        elif ctx.kind == "gitea":
            report["protection"] = {"branch": branch, "state": "未確認（管理者権限なし。pr は CI の完了を待つ client で着地）"}
        else:
            report["protection"] = {"branch": branch, "state": "対象外（GitHub は repo 設定を触らず、client で CI の完了を待つ）"}
    if scopes and (missing := missing_gt_scopes(scopes)):
        problems.append(f"gt トークンに必須スコープが不足しています（不足: {', '.join(missing)}）。"
                        "PR 作成・マージに必要な API が 403 で拒否される可能性があります")
        if report["auth_status"] == "ok":
            report.update(
                auth_status="scope_insufficient",
                remediation=("`write:repository` と `read:user` スコープ付きトークンで "
                             f"`gt auth login --host {target.base_url}` を再実行してください"),
            )
    if ctx.root is not None:
        report["ci_in_worktree"] = not ci_missing(ctx.root)
    report["problems"] = problems
    if report["auth_status"] == "error":
        report["remediation"] = "問題欄を参照し、対象 repo・接続先・認証設定を確認してください"
    if ctx.kind == "github":
        report["delete_branch_on_merge"] = info.get("delete_branch_on_merge")
    hints = _delete_branch_hints(ctx, info)
    if "gt" in report and (hint := _doctor_gt_hint(ctx, report["gt"])):
        hints.append(hint)
    report["hints"] = hints
    secrets = list(getattr(ctx.auth, "known_secrets", ()))
    if not app_mode and (token := getattr(api, "token", "")):
        secrets.append(token)

    def log(text: str) -> None:
        ctx.log(redact(text, secrets))

    if getattr(args, "json", False):
        ctx.log(json.dumps(redact_json(report, secrets), ensure_ascii=False, indent=2))
    else:
        log(f"[doctor] ティア: {cfg.tier} / 設定元: {cfg.describe_source()}")
        log(f"[doctor] ゲート: {cfg.gate} / 認証: {cfg.auth_mode} / 自動マージ: {cfg.auto_merge} / ci_policy={cfg.ci_policy}"
            f" / 同僚レビュー必須: {cfg.require_peer_review} / base: {cfg.base_branch or '（既定の枝）'}")
        log(f"[doctor] 認証経路: {report['auth_source'] or '（未解決）'} / 認証状態: {report['auth_status']}")
        if report["remediation"]:
            log(f"[doctor] 復旧案内: {report['remediation']}")
        if "app" in report:
            log(f"[doctor] 接続 OK: {target.base_url}（{ctx.kind}）/ GitHub App（プロファイル {cfg.app_profile or '（明示パス）'}）の"
                "Installation Token を発行できました")
            log(f"[doctor] repo {report['repo']}: default_branch={report['default_branch']} "
                f"allow_auto_merge={report['allow_auto_merge']} branch_prefix={cfg.branch_prefix or '（なし）'}")
            log(f"[doctor] CODEOWNERS: {report['codeowners']['path'] or 'なし'}（{report['codeowners']['branch']}）")
            prot = report["protection"]
            log(f"[doctor] 保護: {prot['branch']} = {prot['state']}（Code Owner 承認必須・必須チェック・直 push 不可の実効ルール）")
            log("[doctor] 注: App のトークン（metadata: read）では Ruleset の定義（bypass_actors など）を読めないため、"
                "実効ルール（GET /rules/branches/{base}）だけを検証しています。バイパス無し・対象枝の完全な照合は "
                "`tachy init --tier strict --apply`（管理者権限）が担保します")
        elif "permissions" in report:
            log(f"[doctor] 接続 OK: {target.base_url}（{ctx.kind}）/ ユーザー={report['user']}")
            p = report["permissions"]
            log(f"[doctor] repo {report['repo']}: default_branch={report['default_branch']} admin={p['admin']} "
                f"push={p['push']} actions={report['has_actions']}")
            log(f"[doctor] 保護: {report['protection']['branch']} = {report['protection']['state']}")
        if "ci_in_worktree" in report:
            hint = "あり" if report["ci_in_worktree"] else "なし（`init` か `pr --fix` で最小 CI を足せます）"
            log(f"[doctor] CI（作業ツリー）: {hint}")
        for hint in hints:
            log(f"[doctor] ヒント: {hint}")
        for p in problems:
            log(f"[doctor] 問題: {p}")
    return EXIT_OK if not problems else 1
