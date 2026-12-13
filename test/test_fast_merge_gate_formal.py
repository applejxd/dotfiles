"""高速開発ゲート（驚きカード状態遷移・無菌 worktree ツリー再構成）の形式検証 & Canary Spec-Lock テスト。

[保証済み範囲]
- `surprise_gate.parse_and_normalize_judge_output` × `decide_gate_action`:
  全 1,728 状態（mode 3 × timed_out 2 × exec_state 3 × json_valid 2 × raw_verdict 2 ×
  confidence 3 × surprises 2 × diff_truncated 2 × has_binary_diff 2）の独立オラクル検査＋6 種変異 Canary 監査。
- `ai_pr_cli.evaluate_sterility_findings`:
  全 2^10 = 1,024 状態の独立オラクル検査（全汚染・ベース祖先不一致・hooks 継承・作業用コミット到達の fail-closed）
  ＋5 種変異 Canary 監査。

[未保証の境界]
- LLM モデル自体の推論誤り（自然言語判断の精度・プロンプトインジェクション耐性）は静的形式検証の対象外であり、
  ローカル Docker Gitea 実機 E2E（S1〜S5）の実測で担保する。
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AI_PR_DIR = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"
VERIFY_GATE_PATH = ROOT / "home" / "dot_agents" / "skills" / "formal-verify" / "scripts" / "verify_gate.py"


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
