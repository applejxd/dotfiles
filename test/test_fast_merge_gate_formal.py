"""merge_gate と pi-t3 の小スコープ全探索・変異 Canary 検証。

Linux カーネルと bwrap 自体の挙動は検証範囲外。
"""

from __future__ import annotations

import importlib.util
import itertools
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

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
mg = _load_module("merge_gate_spec", AI_PR_DIR / "merge_gate.py")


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


def test_formal_pi_t3_sandbox_opt_in_priority_exhaustive_and_canary_audit():
    """pi-t3 の優先順位と安全側への失敗を 900 状態の全数探索と変異 5 種で検証する。"""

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


@pytest.mark.skipif(sys.platform == "win32", reason="pi-t3 の POSIX ラッパーは /bin/bash で動く")
def test_pi_t3_sandbox_matches_formal_reference(tmp_path):
    """実 executable_pi-t3 の出力を参照モデルと照合する。"""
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

        env = {"HOME": str(fake_home), "PATH": f"{fake_bin}:{Path(sys.executable).parent}:/usr/bin:/bin"}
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
