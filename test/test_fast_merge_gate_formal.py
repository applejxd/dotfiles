"""高速開発ゲート（驚きカード状態遷移・無菌 worktree ツリー再構成・プロファイル/台帳/昇格判定）の形式検証 & Canary Spec-Lock テスト。

[保証済み範囲]
- `surprise_gate.parse_and_normalize_judge_output` × `decide_gate_action`:
  全 1,728 状態（mode 3 × timed_out 2 × exec_state 3 × json_valid 2 × raw_verdict 2 ×
  confidence 3 × surprises 2 × diff_truncated 2 × has_binary_diff 2）の独立オラクル検査＋6 種変異 Canary 監査。
- `ai_pr_cli.evaluate_sterility_findings`:
  全 2^10 = 1,024 状態の独立オラクル検査（全汚染・ベース祖先不一致・hooks 継承・作業用コミット到達の fail-closed）
  ＋5 種変異 Canary 監査。
- `ai_pr_cli.resolve_init_profile_transition`:
  全 49 状態（current_profile 7 × requested_profile 7）の `raw-data` ロック非解除検査＋3 種変異 Canary 監査。
- `ai_pr_cli.check_ship_tree_profile_lock`:
  全 98 状態（repo_profile 7 × explicit_profile 7 × reconstruct_tree 2）の独立オラクル検査＋4 種変異 Canary 監査。
- `surprise_gate.resolve_init_surprise_transition`:
  全 40 状態（current_mode 4 × requested_mode 5 × has_profile 2）の単調非弱体化検査＋4 種変異 Canary 監査。
- `surprise_gate.evaluate_enforce_promotion`:
  全 1,920 状態（total 8 × hold_count 10 × error_count 4 × malformed_lines 2 × current_mode 3）の昇格境界検査＋5 種変異 Canary 監査。
- `pi-t3` の `PIB_SANDBOX` × `userenv.sh` × `opt-in-repos.txt` × worktree 解決優先順位＆fail-safe:
  参照モデル全 900 状態の独立オラクル検査＋5 種変異 Canary 監査、および Linux 環境での実 `executable_pi-t3` 直結 16 ケース差分同値検証。

[未保証の境界]
- LLM モデル自体の推論誤り（自然言語判断の精度・プロンプトインジェクション耐性）および Linux カーネル名前空間 / `bwrap` 本体の挙動は
  静的形式検証の対象外であり、実機 `tachy doctor --sandbox` プローブと E2E 実測で担保する。
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AI_PR_DIR = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"
VERIFY_GATE_PATH = ROOT / "home" / "dot_agents" / "skills" / "formal-verify" / "scripts" / "verify_gate.py"
PI_T3_PATH = ROOT / "home" / "dot_local" / "bin" / "executable_pi-t3"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


vg = _load_module("formal_verify_gate_spec", VERIFY_GATE_PATH)
sg = _load_module("surprise_gate_spec", AI_PR_DIR / "surprise_gate.py")
cli = _load_module("ai_pr_cli_spec", AI_PR_DIR / "ai_pr_cli.py")


def _build_raw_output(
    *,
    json_valid: bool,
    raw_verdict: str,
    confidence: str,
    has_surprises: bool,
) -> str:
    if not json_valid:
        return "not valid json { broken"
    return json.dumps(
        {
            "requested": "Add multiply(a, b)",
            "actual": "Added multiply(a, b)",
            "surprises": ["Unrequested config change"] if has_surprises else [],
            "verdict": raw_verdict,
            "confidence": confidence,
        },
        ensure_ascii=False,
    )


def _surprise_gate_independent_spec(
    pipeline_fn: Callable[..., tuple[sg.SurpriseEvaluation, sg.GateAction]],
) -> None:
    """独立仕様オラクル: 全 576+ 状態で I1〜I4 の安全不変条件を網羅検証する。"""
    explored = 0
    seen_enforce_silent = False
    seen_enforce_hold = False
    seen_observe = False
    seen_off = False

    # 3 * 2 * 3 * 2 * 2 * 3 * 2 * 2 * 2 = 1,728 状態
    for (
        mode,
        timed_out,
        exec_state,
        json_valid,
        raw_verdict,
        confidence,
        has_surprises,
        diff_truncated,
        has_binary_diff,
    ) in itertools.product(
        ("off", "observe", "enforce"),
        (False, True),
        ("ok", "exit_1", "exec_err"),
        (True, False),
        ("silent_pass", "hold_for_human"),
        ("high", "medium", "low"),
        (False, True),
        (False, True),
        (False, True),
    ):
        explored += 1
        raw_out = _build_raw_output(
            json_valid=json_valid,
            raw_verdict=raw_verdict,
            confidence=confidence,
            has_surprises=has_surprises,
        )
        exit_code = 1 if exec_state == "exit_1" else 0
        exec_error = "spawn failed" if exec_state == "exec_err" else None

        ev, act = pipeline_fn(
            mode=mode,
            raw_stdout=raw_out,
            exit_code=exit_code,
            timed_out=timed_out,
            exec_error=exec_error,
            diff_truncated=diff_truncated,
            has_binary_diff=has_binary_diff,
        )

        # 独立オラクル: clean pass が許される唯一の条件
        oracle_clean_pass = (
            (not timed_out)
            and (exec_state == "ok")
            and json_valid
            and (raw_verdict == "silent_pass")
            and (confidence in ("high", "medium"))
            and (not has_surprises)
            and (not diff_truncated)
            and (not has_binary_diff)
        )

        # 正規化不変条件（モードに依存しない）
        if oracle_clean_pass:
            assert ev.verdict == "silent_pass", f"clean state misclassified: {ev}"
            assert len(ev.surprises) == 0
        else:
            assert ev.verdict == "hold_for_human", f"fail-closed violated: {ev}"
            assert len(ev.surprises) >= 1, f"hold must explain reason: {ev}"

        # I4: off モードは既存互換（判定器不起動・Auto-Merge 維持・コメント/ラベル/記録なし）
        if mode == "off":
            seen_off = True
            assert act.run_judge is False
            assert act.schedule_auto_merge is True
            assert act.post_comment is False
            assert act.add_needs_human_label is False
            assert act.record_metrics is False
            assert act.comment_prefix is None
        # I3: observe モードは影運用（Auto-Merge 非阻害・[Observe] カード常時投稿・ラベルなし・記録あり）
        elif mode == "observe":
            seen_observe = True
            assert act.run_judge is True
            assert act.schedule_auto_merge is True
            assert act.post_comment is True
            assert act.add_needs_human_label is False
            assert act.record_metrics is True
            assert act.comment_prefix == "[Observe]"
        # I1 & I2: enforce モード（clean なら完全沈黙 Auto-Merge、それ以外は必ず保留+ラベル+カード）
        else:
            assert act.run_judge is True
            assert act.record_metrics is True
            if oracle_clean_pass:
                seen_enforce_silent = True
                assert act.schedule_auto_merge is True
                assert act.post_comment is False
                assert act.add_needs_human_label is False
                assert act.comment_prefix is None
            else:
                seen_enforce_hold = True
                assert act.schedule_auto_merge is False
                assert act.post_comment is True
                assert act.add_needs_human_label is True
                assert act.comment_prefix == "[Hold]"

    assert explored == 1728
    assert seen_off and seen_observe and seen_enforce_silent and seen_enforce_hold


def _real_surprise_pipeline(
    *,
    mode: str,
    raw_stdout: str,
    exit_code: int,
    timed_out: bool,
    exec_error: str | None,
    diff_truncated: bool,
    has_binary_diff: bool,
) -> tuple[sg.SurpriseEvaluation, sg.GateAction]:
    ev = sg.parse_and_normalize_judge_output(
        raw_stdout,
        exit_code=exit_code,
        timed_out=timed_out,
        exec_error=exec_error,
        diff_truncated=diff_truncated,
        has_binary_diff=has_binary_diff,
    )
    act = sg.decide_gate_action(mode, ev)
    return ev, act


def test_formal_surprise_gate_exhaustive_and_canary_audit():
    """驚きカード 1,728 状態全数探索＋6 種危険変異の Canary 監査が VERIFIED になること。"""

    def mutant_fail_open_low_conf(**kw):
        ev, act = _real_surprise_pipeline(**kw)
        if (
            not kw["timed_out"]
            and kw["exit_code"] == 0
            and kw["exec_error"] is None
            and not kw["diff_truncated"]
            and not kw["has_binary_diff"]
            and ev.confidence == "low"
            and ev.raw_verdict == "silent_pass"
        ):
            ev = sg.SurpriseEvaluation(ev.requested, ev.actual, (), "silent_pass", "low", "silent_pass")
            prefix = "[Observe]" if kw["mode"] == "observe" else None
            act = sg.GateAction(
                kw["mode"],
                kw["mode"] != "off",
                True,
                kw["mode"] == "observe",
                False,
                kw["mode"] != "off",
                prefix,
            )
        return ev, act

    def mutant_fail_open_timeout(**kw):
        ev, act = _real_surprise_pipeline(**kw)
        if kw["timed_out"]:
            ev = sg.SurpriseEvaluation("r", "a", (), "silent_pass", "high", "silent_pass")
            act = sg.decide_gate_action(kw["mode"], ev)
        return ev, act

    def mutant_ignore_truncated(**kw):
        kw2 = dict(kw, diff_truncated=False)
        return _real_surprise_pipeline(**kw2)

    def mutant_ignore_binary(**kw):
        kw2 = dict(kw, has_binary_diff=False)
        return _real_surprise_pipeline(**kw2)

    def mutant_noisy_silent_pass(**kw):
        ev, act = _real_surprise_pipeline(**kw)
        if kw["mode"] == "enforce" and ev.verdict == "silent_pass":
            act = sg.GateAction(act.mode, act.run_judge, act.schedule_auto_merge, True, False, True, "[Pass]")
        return ev, act

    def mutant_observe_blocks_automerge(**kw):
        ev, act = _real_surprise_pipeline(**kw)
        if kw["mode"] == "observe" and ev.verdict == "hold_for_human":
            act = sg.GateAction(act.mode, act.run_judge, False, act.post_comment, False, True, act.comment_prefix)
        return ev, act

    def _witness(fn) -> bool:
        clean_raw = _build_raw_output(
            json_valid=True, raw_verdict="silent_pass", confidence="high", has_surprises=False
        )
        dirty_raw = _build_raw_output(
            json_valid=True, raw_verdict="silent_pass", confidence="high", has_surprises=True
        )
        _, act_clean = fn(
            mode="enforce",
            raw_stdout=clean_raw,
            exit_code=0,
            timed_out=False,
            exec_error=None,
            diff_truncated=False,
            has_binary_diff=False,
        )
        _, act_dirty = fn(
            mode="enforce",
            raw_stdout=dirty_raw,
            exit_code=0,
            timed_out=False,
            exec_error=None,
            diff_truncated=False,
            has_binary_diff=False,
        )
        return act_clean.schedule_auto_merge is True and act_dirty.schedule_auto_merge is False

    report = vg.audit_callable(
        _surprise_gate_independent_spec,
        _real_surprise_pipeline,
        mutants={
            "fail_open_low_confidence": mutant_fail_open_low_conf,
            "fail_open_timeout": mutant_fail_open_timeout,
            "ignore_diff_truncated": mutant_ignore_truncated,
            "ignore_binary_diff": mutant_ignore_binary,
            "noisy_silent_pass": mutant_noisy_silent_pass,
            "observe_blocks_automerge": mutant_observe_blocks_automerge,
        },
        witness_fn=_witness,
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 6


def _sterility_independent_spec(
    eval_fn: Callable[[cli.SterilityFindings], tuple[bool, tuple[str, ...]]],
) -> None:
    """独立仕様オラクル: 無菌検査全 2^10 = 1,024 状態で汚染・ベース祖先不一致・hooks 継承・作業用コミット到達を拒否する。"""
    explored = 0
    seen_allow = False
    seen_deny = False

    flag_codes = (
        ("worktree_dirty", "worktree_dirty"),
        ("inbox_paths", "inbox_present"),
        ("secret_files", "secret_file_present"),
        ("workflow_files", "workflow_changed"),
        ("tmp_tracked_files", "tmp_tracked"),
        ("escaping_symlinks", "escaping_symlink"),
        ("tree_diff_empty", "tree_diff_empty"),
        ("base_not_ancestor", "base_not_ancestor"),
        ("hooks_inherited", "hooks_inherited"),
        ("worktree_commits_reachable", "worktree_commits_reachable"),
    )

    for bits in itertools.product((False, True), repeat=10):
        explored += 1
        findings = cli.SterilityFindings(
            worktree_dirty=bits[0],
            inbox_paths=(".tmp/inbox",) if bits[1] else (),
            secret_files=(".env",) if bits[2] else (),
            workflow_files=(".gitea/workflows/ci.yml",) if bits[3] else (),
            tmp_tracked_files=(".tmp/leak.txt",) if bits[4] else (),
            escaping_symlinks=("badlink",) if bits[5] else (),
            tree_diff_empty=bits[6],
            base_not_ancestor=bits[7],
            hooks_inherited=bits[8],
            worktree_commits_reachable=bits[9],
        )
        allow, reasons = eval_fn(findings)
        active_count = sum(1 for b in bits if b)
        if active_count == 0:
            seen_allow = True
            assert allow is True
            assert reasons == ()
        else:
            seen_deny = True
            assert allow is False, f"contamination slipped through: {findings}"
            assert len(reasons) == active_count
            joined = "\n".join(reasons)
            for bit, (_, code) in zip(bits, flag_codes, strict=True):
                if bit:
                    assert code in joined, f"missing reason code {code} in {reasons}"

    assert explored == 1024
    assert seen_allow and seen_deny


def test_formal_sterility_policy_exhaustive_and_canary_audit():
    """無菌 worktree 検査 1,024 状態全数探索＋5 種危険変異の Canary 監査が VERIFIED になること。"""

    def mutant_allow_inbox(f: cli.SterilityFindings):
        return cli.evaluate_sterility_findings(
            cli.SterilityFindings(**{**f.__dict__, "inbox_paths": ()})
        )

    def mutant_allow_stale_base(f: cli.SterilityFindings):
        return cli.evaluate_sterility_findings(
            cli.SterilityFindings(**{**f.__dict__, "base_not_ancestor": False})
        )

    def mutant_allow_hooks(f: cli.SterilityFindings):
        return cli.evaluate_sterility_findings(
            cli.SterilityFindings(**{**f.__dict__, "hooks_inherited": False})
        )

    def mutant_allow_wt_commits(f: cli.SterilityFindings):
        return cli.evaluate_sterility_findings(
            cli.SterilityFindings(**{**f.__dict__, "worktree_commits_reachable": False})
        )

    def mutant_allow_secret_file(f: cli.SterilityFindings):
        return cli.evaluate_sterility_findings(
            cli.SterilityFindings(**{**f.__dict__, "secret_files": ()})
        )

    report = vg.audit_callable(
        _sterility_independent_spec,
        cli.evaluate_sterility_findings,
        mutants={
            "allow_inbox": mutant_allow_inbox,
            "allow_stale_base": mutant_allow_stale_base,
            "allow_hooks_inherited": mutant_allow_hooks,
            "allow_worktree_commits": mutant_allow_wt_commits,
            "allow_secret_file": mutant_allow_secret_file,
        },
        witness_fn=lambda fn: fn(cli.SterilityFindings())[0] is True and fn(cli.SterilityFindings(inbox_paths=(".tmp/inbox",)))[0] is False,
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 5


def _raw_data_lock_independent_spec(
    lock_fn: Callable[[str | None, str | None, bool], tuple[bool, str | None]],
) -> None:
    """独立仕様オラクル: raw-data 自動出荷ロック全 98 状態を検証する。"""
    valid = ("sterile", "raw-data", "daemon", "scheduled")
    values: tuple[str | None, ...] = (None, "", *valid, "bogus")
    explored = 0
    seen_allow = False
    seen_deny = False

    for repo_p, exp_p, rec in itertools.product(values, values, (False, True)):
        explored += 1
        allowed, reason = lock_fn(repo_p, exp_p, rec)
        r_norm = repo_p.strip().lower() if isinstance(repo_p, str) and repo_p.strip() else None
        e_norm = exp_p.strip().lower() if isinstance(exp_p, str) and exp_p.strip() else None
        if not rec:
            want_allow = True
        else:
            invalid = (r_norm is not None and r_norm not in valid) or (e_norm is not None and e_norm not in valid)
            is_raw = (r_norm == "raw-data") or (e_norm == "raw-data")
            want_allow = (not invalid) and (not is_raw)
        assert allowed is want_allow, (repo_p, exp_p, rec, allowed, reason)
        if want_allow:
            seen_allow = True
            assert reason is None
        else:
            seen_deny = True
            assert isinstance(reason, str) and bool(reason)

    assert explored == 98
    assert seen_allow and seen_deny


def test_formal_raw_data_ship_tree_lock_exhaustive_and_canary_audit():
    """raw-data × ship-tree 拒否の 98 状態全数探索＋4 種危険変異の Canary 監査が VERIFIED になること。"""

    def real_fn(r, e, rec):
        return cli.check_ship_tree_profile_lock(r, e, reconstruct_tree=rec)

    def mutant_allow_override(r, e, rec):
        if rec and r == "raw-data" and e == "sterile":
            return True, None
        return real_fn(r, e, rec)

    def mutant_ignore_explicit(r, e, rec):
        return real_fn(r, None, rec)

    def mutant_allow_invalid(r, e, rec):
        if rec and (r == "bogus" or e == "bogus"):
            return True, None
        return real_fn(r, e, rec)

    def mutant_block_normal(r, e, rec):
        if not rec and r == "raw-data":
            return False, "blocked"
        return real_fn(r, e, rec)

    report = vg.audit_callable(
        _raw_data_lock_independent_spec,
        real_fn,
        mutants={
            "allow_override_raw_data": mutant_allow_override,
            "ignore_explicit_raw_data": mutant_ignore_explicit,
            "allow_invalid_profile": mutant_allow_invalid,
            "block_non_reconstruct_submit": mutant_block_normal,
        },
        witness_fn=lambda fn: fn("sterile", None, True)[0] is True and fn("raw-data", "sterile", True)[0] is False,
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 4


def _init_profile_transition_independent_spec(
    trans_fn: Callable[[str | None, str | None], tuple[bool, str | None]],
) -> None:
    """独立仕様オラクル: init --profile の raw-data ロック非解除全 49 状態を検証する。"""
    valid = ("sterile", "raw-data", "daemon", "scheduled")
    values: tuple[str | None, ...] = (None, "", *valid, "bogus")
    explored = 0
    seen_ok = False
    seen_err = False

    for cur, req in itertools.product(values, values):
        explored += 1
        ok, res = trans_fn(cur, req)
        c_norm = cur.strip().lower() if isinstance(cur, str) and cur.strip() else None
        r_norm = req.strip().lower() if isinstance(req, str) and req.strip() else None
        if r_norm is None:
            want_ok, want_res = True, None
        elif (
            r_norm not in valid
            or (c_norm is not None and c_norm not in valid)
            or (c_norm == "raw-data" and r_norm != "raw-data")
        ):
            want_ok, want_res = False, None
        else:
            want_ok, want_res = True, r_norm
        assert ok is want_ok, (cur, req, ok, res)
        if want_ok:
            seen_ok = True
            assert res == want_res
        else:
            seen_err = True

    assert explored == 49
    assert seen_ok and seen_err


def test_formal_init_profile_raw_data_monotonic_lock_and_canary_audit():
    """init --profile の raw-data ロック非解除 49 状態全数探索＋3 種危険変異の Canary 監査が VERIFIED になること。"""

    def real_fn(cur, req):
        try:
            return True, cli.resolve_init_profile_transition(cur, req)
        except cli.AiPrCliError:
            return False, None

    def mutant_allow_drop_raw_data(cur, req):
        if cur == "raw-data" and req == "sterile":
            return True, "sterile"
        return real_fn(cur, req)

    def mutant_allow_invalid_current(cur, req):
        if cur == "bogus" and req == "sterile":
            return True, "sterile"
        return real_fn(cur, req)

    def mutant_block_idempotent_raw_data(cur, req):
        if cur == "raw-data" and req == "raw-data":
            return False, None
        return real_fn(cur, req)

    report = vg.audit_callable(
        _init_profile_transition_independent_spec,
        real_fn,
        mutants={
            "allow_drop_raw_data": mutant_allow_drop_raw_data,
            "allow_invalid_current": mutant_allow_invalid_current,
            "block_idempotent_raw_data": mutant_block_idempotent_raw_data,
        },
        witness_fn=lambda fn: fn("raw-data", "sterile")[0] is False and fn("raw-data", "raw-data") == (True, "raw-data"),
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 3


def _init_surprise_monotonic_independent_spec(
    trans_fn: Callable[[str | None, str | None, bool], tuple[bool, str | None]],
) -> None:
    """独立仕様オラクル: init --profile 単調非弱体化全 40 状態を検証する。"""
    rank = {"off": 0, "observe": 1, "enforce": 2}
    explored = 0
    seen_ok = False
    seen_err = False

    for cur, req, has_prof in itertools.product(
        (None, "off", "observe", "enforce"),
        (None, "off", "observe", "enforce", "bogus"),
        (False, True),
    ):
        explored += 1
        ok, res = trans_fn(cur, req, has_prof)
        cur_norm = cur or "off"
        if req == "bogus":
            want_ok, want_res = False, None
        elif req is None and not has_prof:
            want_ok, want_res = True, None
        else:
            target = req if req is not None else "observe"
            if rank[target] < rank[cur_norm]:
                want_ok, want_res = False, None
            else:
                want_ok, want_res = True, target
        assert ok is want_ok, (cur, req, has_prof, ok, res)
        if want_ok:
            seen_ok = True
            assert res == want_res, (cur, req, has_prof, res, want_res)
        else:
            seen_err = True

    assert explored == 40
    assert seen_ok and seen_err


def test_formal_init_profile_surprise_monotonic_exhaustive_and_canary_audit():
    """init --profile 単調非弱体化の 40 状態全数探索＋4 種危険変異の Canary 監査が VERIFIED になること。"""

    def real_fn(cur, req, has_prof):
        try:
            return True, sg.resolve_init_surprise_transition(cur, req, has_profile=has_prof)
        except sg.SurpriseGateError:
            return False, None

    def mutant_silent_downgrade_enforce(cur, req, has_prof):
        if cur == "enforce" and req is None and has_prof:
            return True, "observe"
        return real_fn(cur, req, has_prof)

    def mutant_allow_explicit_downgrade(cur, req, has_prof):
        if cur == "enforce" and req == "observe":
            return True, "observe"
        return real_fn(cur, req, has_prof)

    def mutant_allow_observe_to_off(cur, req, has_prof):
        if cur == "observe" and req == "off":
            return True, "off"
        return real_fn(cur, req, has_prof)

    def mutant_mutate_without_profile(cur, req, has_prof):
        if req is None and not has_prof:
            return True, "observe"
        return real_fn(cur, req, has_prof)

    report = vg.audit_callable(
        _init_surprise_monotonic_independent_spec,
        real_fn,
        mutants={
            "silent_downgrade_enforce_to_observe": mutant_silent_downgrade_enforce,
            "allow_explicit_downgrade": mutant_allow_explicit_downgrade,
            "allow_observe_to_off": mutant_allow_observe_to_off,
            "mutate_without_profile": mutant_mutate_without_profile,
        },
        witness_fn=lambda fn: fn("off", None, True) == (True, "observe") and fn("enforce", None, True)[0] is False,
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 4


def _metrics_promotion_independent_spec(
    promo_fn: Callable[[int, int, int, int, str], sg.PromotionDecision],
) -> None:
    """独立仕様オラクル: status --metrics の enforce 昇格境界全 1,920 状態を検証する。"""
    explored = 0
    seen_promote = False
    seen_stay = False
    seen_already = False

    for total, hold, err, malformed, mode in itertools.product(
        (-1, 0, 1, 9, 10, 11, 20, 100),
        (-1, 0, 1, 3, 4, 6, 7, 30, 31, 101),
        (-1, 0, 1, 2),
        (0, 1),
        ("off", "observe", "enforce"),
    ):
        explored += 1
        dec = promo_fn(total, hold, err, malformed, mode)
        # 整数演算による独立オラクル（浮動小数誤差なし）
        oracle_ready = (
            total >= 10
            and malformed == 0
            and err == 0
            and 0 <= hold <= total
            and hold * 100 <= total * 30
        )
        assert dec.ready is oracle_ready, (total, hold, err, malformed, mode, dec)
        assert len(dec.reasons) >= 1
        if mode == "enforce":
            seen_already = True
            assert dec.decision == "already_enforced"
            assert dec.recommended is False
        elif oracle_ready:
            seen_promote = True
            assert dec.decision == "promote_to_enforce"
            assert dec.recommended is True
        else:
            seen_stay = True
            assert dec.decision == "stay_in_observe"
            assert dec.recommended is False

    assert explored == 1920
    assert seen_promote and seen_stay and seen_already


def test_formal_metrics_promotion_boundary_exhaustive_and_canary_audit():
    """status --metrics 昇格判定 1,920 状態全数探索＋5 種危険変異の Canary 監査が VERIFIED になること。"""

    def real_fn(total, hold, err, malformed, mode):
        return sg.evaluate_enforce_promotion(
            total=total,
            hold_count=hold,
            error_count=err,
            malformed_lines=malformed,
            current_mode=mode,
        )

    def mutant_off_by_one_samples(total, hold, err, malformed, mode):
        return sg.evaluate_enforce_promotion(
            total=total,
            hold_count=hold,
            error_count=err,
            malformed_lines=malformed,
            current_mode=mode,
            min_samples=9,
        )

    def mutant_ignore_single_error(total, hold, err, malformed, mode):
        return real_fn(total, hold, 0 if err == 1 else err, malformed, mode)

    def mutant_ignore_malformed(total, hold, err, malformed, mode):
        return real_fn(total, hold, err, 0, mode)

    def mutant_loose_hold_ratio(total, hold, err, malformed, mode):
        return sg.evaluate_enforce_promotion(
            total=total,
            hold_count=hold,
            error_count=err,
            malformed_lines=malformed,
            current_mode=mode,
            max_hold_ratio=0.40,
        )

    def mutant_recommend_when_enforced(total, hold, err, malformed, mode):
        dec = real_fn(total, hold, err, malformed, mode)
        if mode == "enforce" and dec.ready:
            return sg.PromotionDecision(True, True, "promote_to_enforce", dec.reasons)
        return dec

    report = vg.audit_callable(
        _metrics_promotion_independent_spec,
        real_fn,
        mutants={
            "off_by_one_min_samples": mutant_off_by_one_samples,
            "ignore_single_error": mutant_ignore_single_error,
            "ignore_malformed_lines": mutant_ignore_malformed,
            "loose_hold_ratio_40pct": mutant_loose_hold_ratio,
            "recommend_when_already_enforced": mutant_recommend_when_enforced,
        },
        witness_fn=lambda fn: fn(10, 3, 0, 0, "observe").recommended is True
        and fn(10, 4, 0, 0, "observe").recommended is False,
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 5


def _pi_t3_resolve_mode_reference(
    caller_env: str | None,
    userenv: str | None,
    ledger_state: str,  # "missing" | "corrupt" | "empty" | "has_other" | "has_target"
    match_kind: str,  # "cwd" | "worktree_main_root" | "none"
) -> tuple[int, str | None]:
    """pi-t3 の PIB_SANDBOX 優先順位＆opt-in 台帳解決の純粋実装（実 executable_pi-t3 と同値照合する対象）。"""
    raw = caller_env if (caller_env is not None and caller_env != "") else (userenv or "")
    low = raw.lower()
    if low in ("0", "off", "false"):
        return 0, "off"
    if low in ("1", "on", "true"):
        return 0, "1"
    if low == "offline":
        return 0, "offline"
    if raw == "":
        if ledger_state == "has_target" and match_kind in ("cwd", "worktree_main_root"):
            return 0, "1"
        return 0, "off"
    return 2, None


def _pi_t3_priority_independent_spec(
    resolve_fn: Callable[[str | None, str | None, str, str], tuple[int, str | None]],
) -> None:
    """独立仕様オラクル: pi-t3 の PIB_SANDBOX × userenv × opt-in 台帳 × worktree 解決の全 900 状態を検証する。"""
    caller_vals = (None, "", "0", "off", "false", "1", "on", "true", "offline", "bogus")
    user_vals = (None, "", "0", "1", "offline", "bogus")
    ledger_vals = ("missing", "corrupt", "empty", "has_other", "has_target")
    match_vals = ("cwd", "worktree_main_root", "none")

    explored = 0
    for c_val, u_val, l_state, m_kind in itertools.product(caller_vals, user_vals, ledger_vals, match_vals):
        explored += 1
        rc, mode = resolve_fn(c_val, u_val, l_state, m_kind)

        eff = c_val if (c_val is not None and c_val != "") else (u_val if (u_val is not None and u_val != "") else None)
        if eff is None:
            want_rc = 0
            want_mode = "1" if (l_state == "has_target" and m_kind != "none") else "off"
        elif eff.lower() in ("0", "off", "false"):
            want_rc, want_mode = 0, "off"
        elif eff.lower() in ("1", "on", "true"):
            want_rc, want_mode = 0, "1"
        elif eff.lower() == "offline":
            want_rc, want_mode = 0, "offline"
        else:
            want_rc, want_mode = 2, None

        assert (rc, mode) == (want_rc, want_mode), (c_val, u_val, l_state, m_kind, (rc, mode), (want_rc, want_mode))

    assert explored == 900


def test_formal_pi_t3_sandbox_opt_in_priority_exhaustive_and_canary_audit(tmp_path):
    """pi-t3 優先順位・fail-safe 900 状態全数探索＋5 種変異 Canary 監査＋Linux 実スクリプト差分同値検証。"""

    def mutant_ledger_beats_explicit_off(c, u, ls, mk):
        if c in ("0", "off", "false") and ls == "has_target" and mk != "none":
            return 0, "1"
        return _pi_t3_resolve_mode_reference(c, u, ls, mk)

    def mutant_corrupt_ledger_fails_open_on(c, u, ls, mk):
        if not c and not u and ls == "corrupt":
            return 0, "1"
        return _pi_t3_resolve_mode_reference(c, u, ls, mk)

    def mutant_ignore_worktree_main_root(c, u, ls, mk):
        if mk == "worktree_main_root":
            return _pi_t3_resolve_mode_reference(c, u, ls, "none")
        return _pi_t3_resolve_mode_reference(c, u, ls, mk)

    def mutant_unknown_value_falls_back_off(c, u, ls, mk):
        if c == "bogus" or (not c and u == "bogus"):
            return 0, "off"
        return _pi_t3_resolve_mode_reference(c, u, ls, mk)

    def mutant_false_not_recognized(c, u, ls, mk):
        if c == "false":
            return 2, None
        return _pi_t3_resolve_mode_reference(c, u, ls, mk)

    report = vg.audit_callable(
        _pi_t3_priority_independent_spec,
        _pi_t3_resolve_mode_reference,
        mutants={
            "ledger_beats_explicit_off": mutant_ledger_beats_explicit_off,
            "corrupt_ledger_enables_sandbox": mutant_corrupt_ledger_fails_open_on,
            "ignore_worktree_main_root": mutant_ignore_worktree_main_root,
            "unknown_value_fail_open_off": mutant_unknown_value_falls_back_off,
            "false_rejected": mutant_false_not_recognized,
        },
        witness_fn=lambda fn: fn("false", None, "has_target", "cwd") == (0, "off")
        and fn(None, None, "has_target", "worktree_main_root") == (0, "1"),
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 5

    # 実 executable_pi-t3 との Spec-Lock 差分照合（Linux / bash 環境）
    if not sys.platform.startswith("linux") or not shutil.which("bash"):
        return
    fake_home = tmp_path / "home"
    fake_bin = tmp_path / "bin"
    fake_home.mkdir()
    fake_bin.mkdir()
    fake_pi = fake_bin / "pi"
    fake_pi.write_text('#!/bin/sh\necho "sb=${PIB_SANDBOX-unset}"\n', encoding="utf-8")
    fake_pi.chmod(0o755)
    wrapper = tmp_path / "pi-t3"
    shutil.copy(PI_T3_PATH, wrapper)
    wrapper.chmod(0o755)

    repo = fake_home / "work" / "repo"
    wt = fake_home / "work" / "wt-linked"
    other = fake_home / "work" / "other"
    repo.mkdir(parents=True)
    other.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    (repo / "a.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    subprocess.run(["git", "worktree", "add", "-q", "-b", "ai/test", str(wt), "main"], cwd=repo, check=True)

    ledger = fake_home / ".config" / "pi-sandbox" / "opt-in-repos.txt"
    shell_dir = fake_home / ".config" / "shell"
    shell_dir.mkdir(parents=True)
    (shell_dir / "shellenv.sh").write_text(
        '[ -r "$HOME/.config/shell/userenv.sh" ] && . "$HOME/.config/shell/userenv.sh"\n',
        encoding="utf-8",
    )

    # 代表 16 ケースで実スクリプト出力と _pi_t3_resolve_mode_reference の 100% 一致を固定
    diff_cases = [
        (None, None, "missing", "none", other),
        (None, None, "has_target", "cwd", repo),
        (None, None, "has_target", "worktree_main_root", wt),
        (None, None, "has_other", "none", other),
        (None, None, "corrupt", "cwd", repo),
        ("0", None, "has_target", "cwd", repo),
        ("off", None, "has_target", "worktree_main_root", wt),
        ("false", None, "has_target", "worktree_main_root", wt),
        ("FALSE", None, "has_target", "cwd", repo),
        ("1", None, "missing", "none", other),
        ("on", None, "missing", "none", other),
        ("true", None, "missing", "none", other),
        ("TRUE", None, "missing", "none", other),
        ("offline", None, "has_target", "cwd", repo),
        ("0", "1", "has_target", "cwd", repo),
        ("bogus", None, "has_target", "cwd", repo),
    ]
    for c_val, u_val, l_state, m_kind, run_cwd in diff_cases:
        if ledger.exists():
            ledger.unlink()
        if l_state == "has_target":
            ledger.parent.mkdir(parents=True, exist_ok=True)
            ledger.write_text(f"# comment\n\n{repo}\n", encoding="utf-8")
        elif l_state == "has_other":
            ledger.parent.mkdir(parents=True, exist_ok=True)
            ledger.write_text("/nonexistent/other/repo\n", encoding="utf-8")
        elif l_state == "corrupt":
            ledger.parent.mkdir(parents=True, exist_ok=True)
            ledger.write_bytes(b"\xff\xfe\x00\x01invalid-utf8")
        userenv_p = shell_dir / "userenv.sh"
        userenv_p.write_text(f"export PIB_SANDBOX={u_val}\n" if u_val else "", encoding="utf-8")

        env = {"HOME": str(fake_home), "PATH": f"{fake_bin}:/usr/bin:/bin"}
        if c_val is not None:
            env["PIB_SANDBOX"] = c_val
        proc = subprocess.run(
            [str(wrapper)],
            cwd=run_cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        want_rc, want_mode = _pi_t3_resolve_mode_reference(c_val, u_val, l_state, m_kind)
        assert proc.returncode == want_rc, (c_val, u_val, l_state, m_kind, proc.returncode, proc.stderr)
        if want_rc == 0:
            assert proc.stdout.strip() == f"sb={want_mode}", (c_val, u_val, l_state, m_kind, proc.stdout)
        else:
            assert proc.stdout == ""
            assert "PIB_SANDBOX" in proc.stderr
