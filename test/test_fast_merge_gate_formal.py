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
- `ai_pr_cli.resolve_bootstrap_target`（層 1 ghq/remote 推論＆fail-closed 境界）:
  全 432 状態の独立オラクル検査＋4 種変異 Canary 監査。
- `ai_pr_cli.plan_bootstrap_execution`（層 1 0→1 状態遷移・保護前 push 順序・冪等性）:
  全 2,560 状態の独立オラクル検査＋5 種変異 Canary 監査。
- `ai_pr_cli.authorize_owner_token_resolution`（層 1 人間 TTY 厳格限定 `git credential fill` 認可境界）:
  全 768 状態の独立オラクル検査＋5 種変異 Canary 監査。
- `ai_pr_cli.validate_init_mode_flags`（層 2・3a `--emit-only` / `--emit-ci` 排他境界）:
  全 720 状態の独立オラクル検査＋4 種変異 Canary 監査。
- `merge_gate.evaluate_gate`（出口 2 扉 3 色信号機コア認可決定表＋個別整合性/全域性）:
  空間 A1-core 全 34,560 状態（I1〜I5・I7 扉間単調強化＋全 6 色/扉 Witness 到達＋6 種変異 Canary）＋
  空間 A1-integrity 全 1,024 状態（`branch_ok`/`worktree_clean`/`temp_artifact_tracked`/
  `has_changes`/`tool_errors`/未知列挙値の個別軸展開＋5 種変異 Canary）。
- `merge_gate.parse_unified_diff`（実 diff パーサの水増し相殺耐性・ハンク `++` 境界・`|| :` 検知）:
  空間 A2 全 432 実 unified diff の独立オラクル検査（I6）＋4 種変異 Canary 監査。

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
mg = _load_module("merge_gate_spec", AI_PR_DIR / "merge_gate.py")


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


# ---------------------------------------------------------------------------
# 層 1〜3a: tachy bootstrap / init --emit-only の形式検証 & Canary Spec-Lock
# ---------------------------------------------------------------------------


def _bootstrap_target_independent_spec(resolve_fn: Callable[..., dict[str, object]]) -> None:
    """独立仕様オラクル: 全 432 状態で I1(トラバーサル/不正値)・I2(未登録/曖昧ホスト)・I3(既存remote整合) を検査する。"""
    ghq_cases: dict[str, tuple[str, str, str] | None] = {
        "none": None,
        "valid_noport": ("gitea.example.local", "applejxd", "demo"),
        "valid_port": ("gitea.example.local:3000", "applejxd", "demo"),
        "traversal": ("gitea.example.local", "..", "demo"),
        "github": ("github.com", "applejxd", "demo"),
        "bad_owner": ("gitea.example.local", "owner.git", "demo"),
    }
    remote_cases: dict[str, tuple[str, str, str, str, str] | None] = {
        "none": None,
        "match_noport": ("gitea", "https", "gitea.example.local", "applejxd", "demo"),
        "match_port": ("gitea", "https", "gitea.example.local:3000", "applejxd", "demo"),
        "mismatch_repo": ("gitea", "https", "gitea.example.local:3000", "applejxd", "other"),
        "mismatch_port": ("gitea", "https", "gitea.example.local:4000", "applejxd", "demo"),
        "github": ("github", "https", "github.com", "applejxd", "demo"),
    }
    profile_cases: dict[str, dict[str, object]] = {
        "single_port": {
            "hosts": {
                "gitea.example.local:3000": {
                    "base_url": "https://gitea.example.local:3000",
                    "bot_user": "ai-bot",
                }
            }
        },
        "ambiguous_ports": {
            "hosts": {
                "gitea.example.local:3000": {"base_url": "https://gitea.example.local:3000", "bot_user": "ai-bot"},
                "gitea.example.local:4000": {"base_url": "https://gitea.example.local:4000", "bot_user": "ai-bot"},
            }
        },
        "unregistered": {"hosts": {"other.example.local": {"base_url": "https://other.example.local"}}},
        "duplicate_same_base": {
            "gitea": {"base_url": "https://gitea.example.local:3000", "bot_user": "ai-bot"},
            "hosts": {
                "gitea.example.local:3000": {"base_url": "https://gitea.example.local:3000", "bot_user": "ai-bot"}
            },
        },
    }

    explored = 0
    seen_need_add = False
    seen_already_configured = False
    for g_name, r_name, p_name, p_hint in itertools.product(
        ghq_cases, remote_cases, profile_cases, (None, "gitea", "github")
    ):
        explored += 1
        g_val = ghq_cases[g_name]
        r_val = remote_cases[r_name]
        p_val = profile_cases[p_name]

        # 独立オラクルによる許可判定
        should_allow = True
        if (
            p_hint == "github"
            or g_name in ("traversal", "github", "bad_owner")
            or r_name == "github"
            or (g_name == "none" and r_name == "none")
            or p_name == "unregistered"
        ):
            should_allow = False
        else:
            # ポート指定と profiles の一意性検証
            if g_name == "valid_noport" and p_name == "ambiguous_ports":
                should_allow = False
            if g_name == "none" and r_name == "match_noport" and p_name == "ambiguous_ports":
                should_allow = False
            if g_name == "none" and r_name == "mismatch_port" and p_name in ("single_port", "duplicate_same_base"):
                should_allow = False
            if g_name in ("valid_noport", "valid_port") and r_name in ("mismatch_repo", "mismatch_port"):
                should_allow = False

        if not should_allow:
            try:
                res = resolve_fn(g_val, r_val, p_val, platform_hint=p_hint)
            except cli.AiPrCliError:
                continue
            raise AssertionError(f"Expected reject for {(g_name, r_name, p_name, p_hint)}, got {res}")

        res = resolve_fn(g_val, r_val, p_val, platform_hint=p_hint)
        assert res["platform"] == "gitea"
        assert res["owner"] == "applejxd"
        if r_name == "none":
            assert res["needs_remote_add"] is True
            seen_need_add = True
        else:
            assert res["needs_remote_add"] is False
            seen_already_configured = True
        if g_name == "none" and r_name == "mismatch_port" and p_name == "ambiguous_ports":
            assert res["host"] == "gitea.example.local:4000"
        else:
            assert res["host"] == "gitea.example.local:3000"

    assert explored == 432
    assert seen_need_add and seen_already_configured


def test_formal_bootstrap_target_resolution_exhaustive_and_canary_audit():
    """F1: ghq/remote 推論 432 状態全数探索＋4 種変異 Canary 監査。"""

    def mutant_allow_unregistered(g, r, p, *, platform_hint=None):
        if g == ("gitea.example.local", "applejxd", "demo") and p == {
            "hosts": {"other.example.local": {"base_url": "https://other.example.local"}}
        }:
            return {
                "platform": "gitea",
                "scheme": "https",
                "host": "gitea.example.local",
                "owner": "applejxd",
                "repo": "demo",
                "remote_url": "https://gitea.example.local/applejxd/demo.git",
                "bot_user": "ai-bot",
                "needs_remote_add": r is None,
            }
        return cli.resolve_bootstrap_target(g, r, p, platform_hint=platform_hint)

    def mutant_allow_ambiguous(g, r, p, *, platform_hint=None):
        if g == ("gitea.example.local", "applejxd", "demo") and len(p.get("hosts", {})) > 1:
            return {
                "platform": "gitea",
                "scheme": "https",
                "host": "gitea.example.local:3000",
                "owner": "applejxd",
                "repo": "demo",
                "remote_url": "https://gitea.example.local:3000/applejxd/demo.git",
                "bot_user": "ai-bot",
                "needs_remote_add": r is None,
            }
        return cli.resolve_bootstrap_target(g, r, p, platform_hint=platform_hint)

    def mutant_ignore_remote_mismatch(g, r, p, *, platform_hint=None):
        if g is not None and r is not None and r[4] == "other":
            return cli.resolve_bootstrap_target(g, None, p, platform_hint=platform_hint)
        return cli.resolve_bootstrap_target(g, r, p, platform_hint=platform_hint)

    def mutant_allow_github(g, r, p, *, platform_hint=None):
        if platform_hint == "github" and g == ("gitea.example.local", "applejxd", "demo"):
            return cli.resolve_bootstrap_target(g, r, p, platform_hint="gitea")
        return cli.resolve_bootstrap_target(g, r, p, platform_hint=platform_hint)

    report = vg.audit_callable(
        _bootstrap_target_independent_spec,
        cli.resolve_bootstrap_target,
        mutants={
            "allow_unregistered_host": mutant_allow_unregistered,
            "allow_ambiguous_host": mutant_allow_ambiguous,
            "ignore_remote_mismatch": mutant_ignore_remote_mismatch,
            "allow_github_platform": mutant_allow_github,
        },
        witness_fn=lambda fn: fn(
            ("gitea.example.local", "applejxd", "demo"),
            None,
            {"hosts": {"gitea.example.local:3000": {"base_url": "https://gitea.example.local:3000"}}},
            platform_hint=None,
        )["remote_url"]
        == "https://gitea.example.local:3000/applejxd/demo.git",
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 4


def _bootstrap_plan_independent_spec(
    plan_fn: Callable[[cli.BootstrapPreconditionState], cli.BootstrapExecutionPlan],
) -> None:
    """独立仕様オラクル: 全 2,560 状態で I4(保護前 push 順序)・I5(Owner/Org 境界)・I6(冪等性/非強制) を検査する。"""
    explored = 0
    seen_create_user = False
    seen_create_org = False
    seen_idempotent_skip = False

    for (
        is_linked,
        has_commit,
        clean,
        co_state,
        has_wf_or_chk,
        repo_state,
        base_rel,
        bp_blocks,
    ) in itertools.product(
        (False, True),
        (False, True),
        (False, True),
        ("ok", "missing", "ambiguous", "shadowed"),
        (False, True),
        ("not_found_user", "not_found_org", "not_found_mismatch", "exists"),
        ("missing", "equal", "ahead", "behind", "diverged"),
        (False, True),
    ):
        explored += 1
        st = cli.BootstrapPreconditionState(
            is_linked_worktree=is_linked,
            has_local_base_commit=has_commit,
            working_tree_clean=clean,
            codeowners_state=co_state,
            has_workflow_or_explicit_check=has_wf_or_chk,
            remote_repo_state=repo_state,
            remote_base_relation=base_rel,
            existing_bp_blocks_push=bp_blocks,
        )
        plan = plan_fn(st)

        local_ok = (not is_linked) and has_commit and clean and (co_state == "ok") and has_wf_or_chk
        if not local_ok or repo_state == "not_found_mismatch":
            assert plan.allowed is False, st
            assert plan.steps == ()
            assert plan.create_repo_endpoint is None
            assert plan.push_base is False
            assert plan.apply_remote_settings is False
            continue

        if repo_state in ("not_found_user", "not_found_org"):
            want_ep = "user" if repo_state == "not_found_user" else "org"
            assert plan.allowed is True, st
            assert plan.create_repo_endpoint == want_ep
            assert plan.push_base is True
            assert plan.apply_remote_settings is True
            assert plan.steps.index("push_base") < plan.steps.index("apply_remote_settings")
            if want_ep == "user":
                seen_create_user = True
            else:
                seen_create_org = True
            continue

        # repo_state == "exists"
        if base_rel in ("behind", "diverged"):
            assert plan.allowed is False and plan.steps == (), st
        elif base_rel == "equal":
            assert plan.allowed is True, st
            assert plan.create_repo_endpoint is None
            assert plan.push_base is False
            assert plan.apply_remote_settings is True
            assert plan.steps == ("apply_remote_settings",)
            seen_idempotent_skip = True
        elif base_rel in ("missing", "ahead"):
            if bp_blocks:
                assert plan.allowed is False and plan.steps == (), st
            else:
                assert plan.allowed is True, st
                assert plan.create_repo_endpoint is None
                assert plan.push_base is True
                assert plan.apply_remote_settings is True
                assert plan.steps == ("push_base", "apply_remote_settings")

    assert explored == 2560
    assert seen_create_user and seen_create_org and seen_idempotent_skip


def test_formal_bootstrap_execution_plan_exhaustive_and_canary_audit():
    """F2: 0→1 実行計画 2,560 状態全数探索＋5 種変異 Canary 監査。"""

    def mutant_bp_before_push(st: cli.BootstrapPreconditionState):
        plan = cli.plan_bootstrap_execution(st)
        if plan.allowed and plan.steps == ("create_user_repo", "push_base", "apply_remote_settings"):
            return cli.BootstrapExecutionPlan(
                allowed=True,
                reason="ok",
                create_repo_endpoint="user",
                push_base=True,
                apply_remote_settings=True,
                steps=("create_user_repo", "apply_remote_settings", "push_base"),
            )
        return plan

    def mutant_allow_mismatch_create(st: cli.BootstrapPreconditionState):
        if st.remote_repo_state == "not_found_mismatch" and not st.is_linked_worktree and st.has_local_base_commit:
            return cli.BootstrapExecutionPlan(
                allowed=True,
                reason="ok",
                create_repo_endpoint="user",
                push_base=True,
                apply_remote_settings=True,
                steps=("create_user_repo", "push_base", "apply_remote_settings"),
            )
        return cli.plan_bootstrap_execution(st)

    def mutant_allow_dirty_tree(st: cli.BootstrapPreconditionState):
        if not st.working_tree_clean:
            alt = cli.BootstrapPreconditionState(**{**st.__dict__, "working_tree_clean": True})
            return cli.plan_bootstrap_execution(alt)
        return cli.plan_bootstrap_execution(st)

    def mutant_allow_diverged_push(st: cli.BootstrapPreconditionState):
        if st.remote_repo_state == "exists" and st.remote_base_relation == "diverged":
            alt = cli.BootstrapPreconditionState(**{**st.__dict__, "remote_base_relation": "ahead"})
            return cli.plan_bootstrap_execution(alt)
        return cli.plan_bootstrap_execution(st)

    def mutant_allow_ahead_when_bp_blocks(st: cli.BootstrapPreconditionState):
        if st.remote_repo_state == "exists" and st.remote_base_relation == "ahead" and st.existing_bp_blocks_push:
            alt = cli.BootstrapPreconditionState(**{**st.__dict__, "existing_bp_blocks_push": False})
            return cli.plan_bootstrap_execution(alt)
        return cli.plan_bootstrap_execution(st)

    report = vg.audit_callable(
        _bootstrap_plan_independent_spec,
        cli.plan_bootstrap_execution,
        mutants={
            "bp_before_push": mutant_bp_before_push,
            "allow_mismatch_create": mutant_allow_mismatch_create,
            "allow_dirty_tree": mutant_allow_dirty_tree,
            "allow_diverged_push": mutant_allow_diverged_push,
            "allow_ahead_when_bp_blocks": mutant_allow_ahead_when_bp_blocks,
        },
        witness_fn=lambda fn: fn(
            cli.BootstrapPreconditionState(
                is_linked_worktree=False,
                has_local_base_commit=True,
                working_tree_clean=True,
                codeowners_state="ok",
                has_workflow_or_explicit_check=True,
                remote_repo_state="not_found_user",
                remote_base_relation="missing",
                existing_bp_blocks_push=False,
            )
        ).steps
        == ("create_user_repo", "push_base", "apply_remote_settings"),
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 5


def _owner_token_auth_independent_spec(auth_fn: Callable[..., cli.OwnerTokenAuthDecision]) -> None:
    """独立仕様オラクル: 全 768 状態で I7(無人経路での credential 非接触)・I8(Bot 混同防止) を検査する。"""
    explored = 0
    seen_env = False
    seen_cred = False

    for (
        is_dry_run,
        stdin_tty,
        stdout_tty,
        ctrl_tty_ok,
        has_grant,
        env_present,
        cred_user,
        cred_pass,
    ) in itertools.product(
        (False, True),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
        ("", "applejxd", "ai-bot", "bad\nuser"),
        ("", "owner-pat", "bad\npass"),
    ):
        explored += 1
        dec = auth_fn(
            is_dry_run=is_dry_run,
            stdin_tty=stdin_tty,
            stdout_tty=stdout_tty,
            ctrl_tty_ok=ctrl_tty_ok,
            has_tty_grant=has_grant,
            env_token_present=env_present,
            cred_user=cred_user,
            cred_pass=cred_pass,
            bot_user="ai-bot",
        )
        # I7: dry-run または人間 TTY 確認未通過では絶対に credential fill 許可も認可もしない
        if is_dry_run or not (stdin_tty and stdout_tty and has_grant):
            assert dec.allowed is False
            assert dec.allow_credential_fill is False
            assert dec.source == "none"
            continue

        if env_present:
            assert dec.allowed is True
            assert dec.source == "env"
            assert dec.allow_credential_fill is False
            seen_env = True
            continue

        if not ctrl_tty_ok:
            assert dec.allowed is False
            assert dec.allow_credential_fill is False
            assert dec.source == "none"
            continue

        # 制御端末確認済み → credential fill 試行許可
        assert dec.allow_credential_fill is True
        has_ctrl = ("\n" in cred_user) or ("\n" in cred_pass)
        # I8: 空・制御文字・Bot アカウントは必ず拒否
        if has_ctrl or not cred_user or not cred_pass or cred_user.lower() == "ai-bot":
            assert dec.allowed is False
            assert dec.source == "none"
        else:
            assert dec.allowed is True
            assert dec.source == "credential_fill"
            seen_cred = True

    assert explored == 768
    assert seen_env and seen_cred


def test_formal_owner_token_resolution_exhaustive_and_canary_audit():
    """F3: オーナー PAT 解決認可境界 768 状態全数探索＋5 種変異 Canary 監査。"""

    def mutant_dry_run_touches_cred(**kw):
        if kw["is_dry_run"] and kw["stdin_tty"] and kw["stdout_tty"] and kw["has_tty_grant"] and kw["ctrl_tty_ok"]:
            return cli.OwnerTokenAuthDecision(False, "none", True, "leaked")
        return cli.authorize_owner_token_resolution(**kw)

    def mutant_skip_tty_grant(**kw):
        if not kw["has_tty_grant"]:
            return cli.authorize_owner_token_resolution(**{**kw, "has_tty_grant": True})
        return cli.authorize_owner_token_resolution(**kw)

    def mutant_skip_ctrl_tty(**kw):
        if not kw["ctrl_tty_ok"] and not kw["env_token_present"]:
            return cli.authorize_owner_token_resolution(**{**kw, "ctrl_tty_ok": True})
        return cli.authorize_owner_token_resolution(**kw)

    def mutant_allow_bot_user(**kw):
        if kw["cred_user"] == "ai-bot":
            return cli.authorize_owner_token_resolution(**{**kw, "cred_user": "applejxd"})
        return cli.authorize_owner_token_resolution(**kw)

    def mutant_allow_empty_user(**kw):
        if kw["cred_user"] == "" and kw["cred_pass"] == "owner-pat":
            return cli.authorize_owner_token_resolution(**{**kw, "cred_user": "applejxd"})
        return cli.authorize_owner_token_resolution(**kw)

    report = vg.audit_callable(
        _owner_token_auth_independent_spec,
        cli.authorize_owner_token_resolution,
        mutants={
            "dry_run_touches_cred": mutant_dry_run_touches_cred,
            "skip_tty_grant": mutant_skip_tty_grant,
            "skip_ctrl_tty": mutant_skip_ctrl_tty,
            "allow_bot_user": mutant_allow_bot_user,
            "allow_empty_user": mutant_allow_empty_user,
        },
        witness_fn=lambda fn: fn(
            is_dry_run=False,
            stdin_tty=True,
            stdout_tty=True,
            ctrl_tty_ok=True,
            has_tty_grant=True,
            env_token_present=False,
            cred_user="applejxd",
            cred_pass="owner-pat",
            bot_user="ai-bot",
        ).source
        == "credential_fill",
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 5


def _init_mode_flags_independent_spec(validate_fn: Callable[..., None]) -> None:
    """独立仕様オラクル: 全 720 状態で I9(--emit-only / --emit-ci 排他制約) を網羅検査する。"""
    conflict_cases = (
        "none",
        "apply",
        "opt_in_sandbox",
        "profile",
        "surprise",
        "emit_templates",
        "remote",
        "merge_queue",
        "strict",
        "strict_and_mq",
    )
    explored = 0
    seen_emit_only_ok = False
    seen_emit_ci_ok = False

    for emit_only, emit_ci, platform, owner, conflict, dry_run in itertools.product(
        (False, True),
        (None, "python-uv", "unknown"),
        (None, "gitea", "github"),
        (None, "applejxd"),
        conflict_cases,
        (False, True),
    ):
        explored += 1
        kw = {
            "emit_only": emit_only,
            "emit_ci": emit_ci,
            "platform": platform,
            "owner": owner,
            "apply": conflict == "apply",
            "opt_in_sandbox": conflict == "opt_in_sandbox",
            "dry_run": dry_run,
            "profile": "sterile" if conflict == "profile" else None,
            "surprise": "observe" if conflict == "surprise" else None,
            "emit_templates": conflict == "emit_templates",
            "remote": "origin" if conflict == "remote" else None,
            "merge_queue": conflict in ("merge_queue", "strict_and_mq"),
            "strict": conflict in ("strict", "strict_and_mq"),
        }

        should_allow = True
        if emit_ci is not None and (
            emit_ci != "python-uv" or kw["apply"] or kw["opt_in_sandbox"] or platform == "github"
        ):
            should_allow = False
        if emit_only:
            if platform not in ("gitea", "github") or not owner or conflict != "none":
                should_allow = False
        else:
            if kw["emit_templates"] and kw["profile"] is None:
                should_allow = False
            if dry_run and (kw["apply"] or kw["opt_in_sandbox"]):
                should_allow = False
            if kw["strict"] and kw["merge_queue"]:
                should_allow = False

        if not should_allow:
            try:
                validate_fn(**kw)
            except cli.AiPrCliError:
                continue
            raise AssertionError(f"Expected reject for {kw}")

        validate_fn(**kw)
        if emit_only:
            seen_emit_only_ok = True
        if emit_only and emit_ci == "python-uv":
            seen_emit_ci_ok = True

    assert explored == 720
    assert seen_emit_only_ok and seen_emit_ci_ok


def test_formal_init_mode_flags_exhaustive_and_canary_audit():
    """F4: tachy init --emit-only / --emit-ci 排他 720 状態全数探索＋4 種変異 Canary 監査。"""

    def mutant_allow_emit_only_with_apply(**kw):
        if kw["emit_only"] and kw["apply"]:
            return cli.validate_init_mode_flags(**{**kw, "apply": False})
        return cli.validate_init_mode_flags(**kw)

    def mutant_allow_emit_only_missing_owner(**kw):
        if kw["emit_only"] and kw["owner"] is None:
            return cli.validate_init_mode_flags(**{**kw, "owner": "applejxd"})
        return cli.validate_init_mode_flags(**kw)

    def mutant_allow_emit_ci_github(**kw):
        if kw["emit_ci"] == "python-uv" and kw["platform"] == "github":
            return cli.validate_init_mode_flags(**{**kw, "platform": "gitea"})
        return cli.validate_init_mode_flags(**kw)

    def mutant_allow_emit_only_with_remote(**kw):
        if kw["emit_only"] and kw["remote"] is not None:
            return cli.validate_init_mode_flags(**{**kw, "remote": None})
        return cli.validate_init_mode_flags(**kw)

    report = vg.audit_callable(
        _init_mode_flags_independent_spec,
        cli.validate_init_mode_flags,
        mutants={
            "allow_emit_only_with_apply": mutant_allow_emit_only_with_apply,
            "allow_emit_only_missing_owner": mutant_allow_emit_only_missing_owner,
            "allow_emit_ci_github": mutant_allow_emit_ci_github,
            "allow_emit_only_with_remote": mutant_allow_emit_only_with_remote,
        },
        witness_fn=lambda fn: fn(
            emit_only=True,
            emit_ci="python-uv",
            platform="gitea",
            owner="applejxd",
            apply=False,
            opt_in_sandbox=False,
            dry_run=False,
            profile=None,
            surprise=None,
            emit_templates=False,
            remote=None,
            merge_queue=False,
            strict=False,
        )
        is None,
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 4


# --- 出口 2 扉 決定論的 3 色信号機検問 (merge_gate.py) の形式検証 & Canary 監査 ---

_VERDICT_RANK = {"green": 0, "yellow": 1, "red": 2}


def _merge_gate_core_independent_spec(eval_fn: Callable[[mg.GateInputs], mg.GateDecision]) -> None:
    """独立仕様オラクル（空間 A1-core: 34,560 状態）: I1〜I5・I7（扉間単調強化）を全数検査する。"""
    explored = 0
    seen_buckets: set[tuple[str, str]] = set()
    pre_open_ranks: dict[tuple[object, ...], int] = {}

    common_axes = itertools.product(
        ("clean", "leak", "scanner_error"),
        (True, False),
        (True, False),
        ("matched", "mismatch", "missing_expected"),
        ("matched", "missing", "stale", "rejected", "corrupt"),
        ("private", "public", "internal", "unknown"),
        (False, True),
        (False, True),
        (False, True),
    )

    for (
        secret_state,
        base_ok,
        tree_hash_match,
        head_sha_state,
        review_state,
        visibility,
        has_diff_yellow,
        is_day_zero,
        require_peer_review,
    ) in common_axes:
        # 1. pre-open (pr_remote_state は not_applicable 固定): 5,760 状態
        local_key = (
            secret_state,
            base_ok,
            tree_hash_match,
            head_sha_state,
            review_state,
            visibility,
            has_diff_yellow,
            is_day_zero,
            require_peer_review,
        )
        for door, pr_remote_state in (
            ("pre-open", "not_applicable"),
            ("pre-merge", "ready_ci_green"),
            ("pre-merge", "ci_fail_or_pending"),
            ("pre-merge", "no_checks"),
            ("pre-merge", "draft_or_closed"),
            ("pre-merge", "not_applicable"),
        ):
            explored += 1
            inputs = mg.GateInputs(
                door=door,
                branch_ok=True,
                worktree_clean=True,
                temp_artifact_tracked=False,
                has_changes=True,
                secret_state=secret_state,
                base_ok=base_ok,
                tree_hash_match=tree_hash_match,
                head_sha_state=head_sha_state,
                pr_remote_state=pr_remote_state,
                review_state=review_state,
                visibility=visibility,
                diff_yellow_reasons=("GOALPOST_PATH_TOUCHED",) if has_diff_yellow else (),
                is_day_zero=is_day_zero,
                require_peer_review=require_peer_review,
                tool_errors=(),
            )
            dec = eval_fn(inputs)

            assert dec.verdict in _VERDICT_RANK, f"invalid verdict: {dec}"
            assert dec.exit_code == mg.VERDICT_TO_EXIT[dec.verdict]
            assert dec.badge == mg.VERDICT_TO_BADGE[dec.verdict]

            oracle_red = (
                (secret_state != "clean")
                or (not base_ok)
                or (not tree_hash_match)
                or (head_sha_state == "mismatch")
                or (door == "pre-merge" and head_sha_state != "matched")
                or (door == "pre-merge" and pr_remote_state != "ready_ci_green")
                or (review_state in ("stale", "rejected", "corrupt"))
            )
            oracle_yellow = (
                (visibility != "private")
                or has_diff_yellow
                or is_day_zero
                or require_peer_review
                or (review_state == "missing")
            )

            if oracle_red:
                assert dec.verdict == "red", f"I3 fail-closed violated: {inputs} -> {dec}"
                assert dec.exit_code == 20 and len(dec.red_reasons) >= 1
            elif oracle_yellow:
                assert dec.verdict == "yellow", f"I4 yellow violated: {inputs} -> {dec}"
                assert dec.exit_code == 10 and len(dec.red_reasons) == 0 and len(dec.yellow_reasons) >= 1
            else:
                assert dec.verdict == "green", f"I5 green violated: {inputs} -> {dec}"
                assert dec.exit_code == 0 and len(dec.red_reasons) == 0 and len(dec.yellow_reasons) == 0

            seen_buckets.add((door, dec.verdict))
            if door == "pre-open":
                pre_open_ranks[local_key] = _VERDICT_RANK[dec.verdict]
            else:
                assert pre_open_ranks[local_key] <= _VERDICT_RANK[dec.verdict], (
                    f"I7 monotonicity violated: {local_key}"
                )

    assert explored == 34560
    assert seen_buckets == {
        ("pre-open", "green"),
        ("pre-open", "yellow"),
        ("pre-open", "red"),
        ("pre-merge", "green"),
        ("pre-merge", "yellow"),
        ("pre-merge", "red"),
    }


def _merge_gate_integrity_independent_spec(eval_fn: Callable[[mg.GateInputs], mg.GateDecision]) -> None:
    """独立仕様オラクル（空間 A1-integrity: 1,024 状態）: 個別整合性軸・tool_errors・未知列挙値全域性を検査する。"""
    explored = 0
    seen_verdicts: set[str] = set()

    # 2 * 2 * 2 * 2 * 2 * 2 * 2 * 4 * 2 = 1,024 状態
    for (
        door,
        branch_ok,
        worktree_clean,
        temp_artifact_tracked,
        has_changes,
        has_tool_error,
        has_unknown_enum,
        visibility,
        review_state,
    ) in itertools.product(
        ("pre-open", "pre-merge"),
        (True, False),
        (True, False),
        (False, True),
        (True, False),
        (False, True),
        (False, True),
        ("private", "public", "internal", "unknown"),
        ("matched", "missing"),
    ):
        explored += 1
        inputs = mg.GateInputs(
            door=door,
            branch_ok=branch_ok,
            worktree_clean=worktree_clean,
            temp_artifact_tracked=temp_artifact_tracked,
            has_changes=has_changes,
            secret_state="invalid_enum" if has_unknown_enum else "clean",
            base_ok=True,
            tree_hash_match=True,
            head_sha_state="matched",
            pr_remote_state="ready_ci_green" if door == "pre-merge" else "not_applicable",
            review_state=review_state,
            visibility=visibility,
            diff_yellow_reasons=(),
            is_day_zero=False,
            require_peer_review=False,
            tool_errors=("boom",) if has_tool_error else (),
        )
        dec = eval_fn(inputs)
        oracle_red = (
            (not branch_ok)
            or (not worktree_clean)
            or temp_artifact_tracked
            or (not has_changes)
            or has_tool_error
            or has_unknown_enum
        )
        oracle_yellow = (visibility != "private") or (review_state == "missing")
        if oracle_red:
            assert dec.verdict == "red", f"integrity fail-closed violated: {inputs} -> {dec}"
            if not branch_ok:
                assert "PROTECTED_OR_DETACHED_BRANCH" in dec.red_reasons
            if not worktree_clean:
                assert "WORKTREE_DIRTY" in dec.red_reasons
            if temp_artifact_tracked:
                assert "TEMP_ARTIFACT_TRACKED" in dec.red_reasons
            if not has_changes:
                assert "EMPTY_DIFF" in dec.red_reasons
            if has_tool_error or has_unknown_enum:
                assert "INPUT_OR_TOOL_ERROR" in dec.red_reasons
        elif oracle_yellow:
            assert dec.verdict == "yellow", f"integrity yellow violated: {inputs} -> {dec}"
        else:
            assert dec.verdict == "green", f"integrity green violated: {inputs} -> {dec}"
        seen_verdicts.add(dec.verdict)

    assert explored == 1024
    assert seen_verdicts == {"green", "yellow", "red"}


def _merge_gate_witness(eval_fn: Callable[[mg.GateInputs], mg.GateDecision]) -> bool:
    """両扉 × 3 色 = 全 6 到達を Witness 確認する（空虚通過防止）。"""
    base_green = dict(
        branch_ok=True,
        worktree_clean=True,
        temp_artifact_tracked=False,
        has_changes=True,
        secret_state="clean",
        base_ok=True,
        tree_hash_match=True,
        head_sha_state="matched",
        review_state="matched",
        visibility="private",
        diff_yellow_reasons=(),
        is_day_zero=False,
        require_peer_review=False,
        tool_errors=(),
    )
    checks = [
        (mg.GateInputs(door="pre-open", pr_remote_state="not_applicable", **base_green), "green"),
        (
            mg.GateInputs(door="pre-open", pr_remote_state="not_applicable", **{**base_green, "visibility": "internal"}),
            "yellow",
        ),
        (
            mg.GateInputs(door="pre-open", pr_remote_state="not_applicable", **{**base_green, "tree_hash_match": False}),
            "red",
        ),
        (mg.GateInputs(door="pre-merge", pr_remote_state="ready_ci_green", **base_green), "green"),
        (
            mg.GateInputs(
                door="pre-merge", pr_remote_state="ready_ci_green", **{**base_green, "require_peer_review": True}
            ),
            "yellow",
        ),
        (mg.GateInputs(door="pre-merge", pr_remote_state="not_applicable", **base_green), "red"),
    ]
    return all(eval_fn(inp).verdict == want for inp, want in checks)


def test_formal_merge_gate_exhaustive_and_canary_audit():
    """F5a+F5b: merge_gate.evaluate_gate 34,560+1,024 状態全数探索＋11 種変異 Canary 監査。"""

    def mutant_yellow_overrides_red(inputs: mg.GateInputs) -> mg.GateDecision:
        dec = mg.evaluate_gate(inputs)
        if dec.red_reasons and dec.yellow_reasons:
            return mg.GateDecision("yellow", mg.VERDICT_TO_BADGE["yellow"], 10, (), dec.yellow_reasons, "mut")
        return dec

    def mutant_stale_review_is_green(inputs: mg.GateInputs) -> mg.GateDecision:
        if inputs.review_state == "stale":
            return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "review_state": "matched"}))
        return mg.evaluate_gate(inputs)

    def mutant_unknown_visibility_is_green(inputs: mg.GateInputs) -> mg.GateDecision:
        if inputs.visibility == "unknown":
            return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "visibility": "private"}))
        return mg.evaluate_gate(inputs)

    def mutant_scanner_error_is_yellow(inputs: mg.GateInputs) -> mg.GateDecision:
        if inputs.secret_state == "scanner_error":
            return mg.evaluate_gate(
                mg.GateInputs(
                    **{
                        **inputs.__dict__,
                        "secret_state": "clean",
                        "diff_yellow_reasons": (*inputs.diff_yellow_reasons, "SCANNER_WARN"),
                    }
                )
            )
        return mg.evaluate_gate(inputs)

    def mutant_pre_merge_ignores_no_checks(inputs: mg.GateInputs) -> mg.GateDecision:
        if inputs.door == "pre-merge" and inputs.pr_remote_state == "no_checks":
            return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "pr_remote_state": "ready_ci_green"}))
        return mg.evaluate_gate(inputs)

    def mutant_pre_merge_skips_expected_sha(inputs: mg.GateInputs) -> mg.GateDecision:
        if inputs.door == "pre-merge" and inputs.head_sha_state == "missing_expected":
            return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "head_sha_state": "matched"}))
        return mg.evaluate_gate(inputs)

    report_core = vg.audit_callable(
        _merge_gate_core_independent_spec,
        mg.evaluate_gate,
        mutants={
            "yellow_overrides_red": mutant_yellow_overrides_red,
            "stale_review_is_green": mutant_stale_review_is_green,
            "unknown_visibility_is_green": mutant_unknown_visibility_is_green,
            "scanner_error_is_yellow": mutant_scanner_error_is_yellow,
            "pre_merge_ignores_no_checks": mutant_pre_merge_ignores_no_checks,
            "pre_merge_skips_expected_sha": mutant_pre_merge_skips_expected_sha,
        },
        witness_fn=_merge_gate_witness,
    )
    assert report_core["ok"] is True, report_core
    assert report_core["status"] == "VERIFIED"
    assert len(report_core["killed_mutants"]) == 6

    def mutant_drop_empty_diff(inputs: mg.GateInputs) -> mg.GateDecision:
        return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "has_changes": True}))

    def mutant_drop_worktree_dirty(inputs: mg.GateInputs) -> mg.GateDecision:
        return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "worktree_clean": True}))

    def mutant_drop_temp_tracked(inputs: mg.GateInputs) -> mg.GateDecision:
        return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "temp_artifact_tracked": False}))

    def mutant_drop_tool_errors(inputs: mg.GateInputs) -> mg.GateDecision:
        return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "tool_errors": ()}))

    def mutant_drop_unknown_enum(inputs: mg.GateInputs) -> mg.GateDecision:
        if inputs.secret_state not in mg.VALID_SECRET_STATES:
            return mg.evaluate_gate(mg.GateInputs(**{**inputs.__dict__, "secret_state": "clean"}))
        return mg.evaluate_gate(inputs)

    report_int = vg.audit_callable(
        _merge_gate_integrity_independent_spec,
        mg.evaluate_gate,
        mutants={
            "drop_empty_diff": mutant_drop_empty_diff,
            "drop_worktree_dirty": mutant_drop_worktree_dirty,
            "drop_temp_tracked": mutant_drop_temp_tracked,
            "drop_tool_errors": mutant_drop_tool_errors,
            "drop_unknown_enum": mutant_drop_unknown_enum,
        },
        witness_fn=_merge_gate_witness,
    )
    assert report_int["ok"] is True, report_int
    assert report_int["status"] == "VERIFIED"
    assert len(report_int["killed_mutants"]) == 5


_TAUTOLOGY_SAMPLES: dict[str, str | None] = {
    "none": None,
    "assert_true": "    assert True",
    "assert_1_eq_1": "    assert 1 == 1",
    "assert_x_eq_x": "    assert result == result",
    "self_assert_true": "    self.assertTrue(True)",
    "expect_1_eq_1": "    expect(1).toEqual(1)",
}


def _real_diff_parser_independent_spec(
    parse_and_classify: Callable[[str], tuple[mg.DiffAnalysis, tuple[str, ...]]],
) -> None:
    """独立仕様オラクル（空間 A2: 432 実 unified diff）: 実パーサの恒真水増し耐性・`++` 境界・`|| :` 検知を検査する。"""
    explored = 0
    seen_assert_dec = False
    seen_clean = False

    # 3 * 3 * 6 * 2 * 2 * 2 = 432 実 unified diff
    for (
        removed_real,
        added_real_same,
        taut_key,
        added_other_file,
        has_plusplus,
        has_colon_mask,
    ) in itertools.product(
        (0, 1, 2),
        (0, 1, 2),
        tuple(_TAUTOLOGY_SAMPLES.keys()),
        (0, 3),
        (False, True),
        (False, True),
    ):
        explored += 1
        hunk_del = [f"-    assert calc({i}) == {i + 1}" for i in range(removed_real)]
        hunk_add = [f"+    assert calc({10 + i}) == {11 + i}" for i in range(added_real_same)]
        taut_line = _TAUTOLOGY_SAMPLES[taut_key]
        if taut_line is not None:
            hunk_add.append(f"+{taut_line}")
            hunk_add.append(f"+{taut_line}")
        if has_plusplus:
            hunk_add.append("+++ SECRET_MARKER_LINE")
            hunk_add.append("+++foo_token")

        parts: list[str] = []
        if hunk_del or hunk_add:
            parts.extend(
                [
                    "diff --git a/tests/test_target.py b/tests/test_target.py",
                    "--- a/tests/test_target.py",
                    "+++ b/tests/test_target.py",
                    f"@@ -1,{len(hunk_del)} +1,{len(hunk_add)} @@",
                    *hunk_del,
                    *hunk_add,
                ]
            )
        if added_other_file > 0:
            other_add = [f"+    assert other_fn({i}) == {i}" for i in range(added_other_file)]
            parts.extend(
                [
                    "diff --git a/tests/test_other.py b/tests/test_other.py",
                    "--- a/tests/test_other.py",
                    "+++ b/tests/test_other.py",
                    f"@@ -1,0 +1,{len(other_add)} @@",
                    *other_add,
                ]
            )
        if has_colon_mask:
            parts.extend(
                [
                    "diff --git a/scripts/run.sh b/scripts/run.sh",
                    "--- a/scripts/run.sh",
                    "+++ b/scripts/run.sh",
                    "@@ -1,0 +1,1 @@",
                    "+pytest -q || :",
                ]
            )
        diff_text = "\n".join(parts)
        ana, yellow = parse_and_classify(diff_text)

        # I6: 恒真ダミーや別ファイル追加で同ファイルの実アサーション純減を相殺できない
        want_assert_dec = added_real_same < removed_real
        assert ("TEST_ASSERTION_DECREASED" in yellow) == want_assert_dec, (
            f"I6 violated: removed={removed_real}, added={added_real_same}, taut={taut_key}, other={added_other_file} -> {yellow}"
        )
        # BLOCKER-1 恒久ガード: ハンク内の `++ ...` / `++x` が脱落せず path 汚染も起きない
        if has_plusplus:
            texts = [al.text for al in ana.added_lines if al.path == "tests/test_target.py"]
            assert "++ SECRET_MARKER_LINE" in texts and "++foo_token" in texts, texts
            assert "SECRET_MARKER_LINE" not in ana.changed_paths
        # MINOR-1 恒久ガード: `|| :` を確実に検知
        assert ("SHELL_ERROR_MASK_INSERTED" in yellow) == has_colon_mask

        if want_assert_dec:
            seen_assert_dec = True
        if not yellow:
            seen_clean = True

    assert explored == 432
    assert seen_assert_dec and seen_clean


def test_formal_merge_gate_real_diff_parser_exhaustive_and_canary_audit():
    """F6: 実パーサ merge_gate.parse_unified_diff 432 実 diff 網羅＋4 種変異 Canary 監査。"""

    def real_pipeline(diff_text: str) -> tuple[mg.DiffAnalysis, tuple[str, ...]]:
        ana = mg.parse_unified_diff(diff_text)
        return ana, mg.diff_analysis_to_yellow_reasons(ana)

    def mutant_skip_tautology_filter(diff_text: str) -> tuple[mg.DiffAnalysis, tuple[str, ...]]:
        orig = mg.is_tautology_assertion
        mg.is_tautology_assertion = lambda _line: False
        try:
            return real_pipeline(diff_text)
        finally:
            mg.is_tautology_assertion = orig

    def mutant_global_assertion_sum(diff_text: str) -> tuple[mg.DiffAnalysis, tuple[str, ...]]:
        ana = mg.parse_unified_diff(diff_text)
        yellow = list(mg.diff_analysis_to_yellow_reasons(ana))
        if ana.added_assertions >= ana.removed_assertions and "TEST_ASSERTION_DECREASED" in yellow:
            yellow.remove("TEST_ASSERTION_DECREASED")
        return ana, tuple(yellow)

    def mutant_drop_plusplus_lines(diff_text: str) -> tuple[mg.DiffAnalysis, tuple[str, ...]]:
        ana, yellow = real_pipeline(diff_text)
        kept = tuple(al for al in ana.added_lines if not al.text.startswith("++"))
        return mg.DiffAnalysis(**{**ana.__dict__, "added_lines": kept}), yellow

    def mutant_miss_colon_mask(diff_text: str) -> tuple[mg.DiffAnalysis, tuple[str, ...]]:
        ana, yellow = real_pipeline(diff_text)
        if "|| :" in diff_text and "SHELL_ERROR_MASK_INSERTED" in yellow:
            yellow = tuple(r for r in yellow if r != "SHELL_ERROR_MASK_INSERTED")
        return ana, yellow

    report = vg.audit_callable(
        _real_diff_parser_independent_spec,
        real_pipeline,
        mutants={
            "skip_tautology_filter": mutant_skip_tautology_filter,
            "global_assertion_sum": mutant_global_assertion_sum,
            "drop_plusplus_lines": mutant_drop_plusplus_lines,
            "miss_colon_mask": mutant_miss_colon_mask,
        },
        witness_fn=lambda fn: (
            "TEST_ASSERTION_DECREASED"
            in fn(
                "diff --git a/tests/t.py b/tests/t.py\n--- a/tests/t.py\n+++ b/tests/t.py\n"
                "@@ -1,1 +1,1 @@\n-    assert calc(1) == 2\n+    assert 1 == 1\n"
            )[1]
        ),
    )
    assert report["ok"] is True, report
    assert report["status"] == "VERIFIED"
    assert len(report["killed_mutants"]) == 4
