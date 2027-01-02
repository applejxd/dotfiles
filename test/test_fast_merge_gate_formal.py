"""merge_gate の小スコープ全探索と、pi-t3 の参照モデル検査・実ラッパーの代表照合。

pi-t3 の 900 状態と壊した版 5 種は、このファイル内の参照モデルの検査で、実ラッパーの保証ではない。
実ラッパーとの接続は代表ケースの照合だけが担う。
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
PI_T3_PATH = ROOT / "home" / "dot_local" / "bin" / "executable_pi-t3"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


mg = _load_module("merge_gate_spec", AI_PR_DIR / "merge_gate.py")


def _pi_t3_resolve_mode_reference(
    caller_env: str | None,
    userenv: str | None,
    ledger_state: str,  # "missing" | "corrupt" | "empty" | "has_other" | "has_target"
    match_kind: str,  # "cwd" | "worktree_main_root" | "none"
) -> tuple[int, str | None]:
    """pi-t3 の PIB_SANDBOX 優先順位＆opt-in 台帳解決の参照モデル（実 executable_pi-t3 と代表照合する）。"""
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


_PI_T3_CASES = tuple(
    itertools.product(
        (None, "", "0", "off", "false", "1", "on", "true", "offline", "bogus"),  # 呼出し側の環境変数
        (None, "", "0", "1", "offline", "bogus"),  # userenv
        ("missing", "corrupt", "empty", "has_other", "has_target"),  # opt-in 台帳
        ("cwd", "worktree_main_root", "none"),  # 台帳との一致
    )
)


def _pi_t3_expected(
    c_val: str | None, u_val: str | None, l_state: str, m_kind: str
) -> tuple[int, str | None]:
    """参照モデルの実装とは別に書いた、独立仕様の期待値。"""
    eff = c_val if (c_val is not None and c_val != "") else (u_val if (u_val is not None and u_val != "") else None)
    if eff is None:
        return 0, "1" if (l_state == "has_target" and m_kind != "none") else "off"
    if eff.lower() in ("0", "off", "false"):
        return 0, "off"
    if eff.lower() in ("1", "on", "true"):
        return 0, "1"
    if eff.lower() == "offline":
        return 0, "offline"
    return 2, None


def test_formal_pi_t3_reference_model_exhaustive_and_canaries():
    """参照モデルの検査: 優先順位と安全側への失敗を 900 状態の全数探索と壊した版 5 種で確かめる。"""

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

    assert _pi_t3_resolve_mode_reference("false", None, "has_target", "cwd") == (0, "off")
    assert _pi_t3_resolve_mode_reference(None, None, "has_target", "worktree_main_root") == (0, "1")
    assert len(_PI_T3_CASES) == 900
    reached = set()
    for case in _PI_T3_CASES:
        actual = _pi_t3_resolve_mode_reference(*case)
        assert actual == _pi_t3_expected(*case), (case, actual, _pi_t3_expected(*case))
        reached.add(actual)
    assert reached == {(0, "off"), (0, "1"), (0, "offline"), (2, None)}

    mutants = {
        "ledger_beats_explicit_off": mutant_ledger_beats_explicit_off,
        "corrupt_ledger_enables_sandbox": mutant_corrupt_ledger_fails_open_on,
        "ignore_worktree_main_root": mutant_ignore_worktree_main_root,
        "unknown_value_fail_open_off": mutant_unknown_value_falls_back_off,
        "false_rejected": mutant_false_not_recognized,
    }
    # 壊した版ごとに、代表入力と、そこで返すはずの誤った結果。
    wrong_results = {
        "ledger_beats_explicit_off": (("0", None, "has_target", "cwd"), (0, "1")),
        "corrupt_ledger_enables_sandbox": ((None, None, "corrupt", "cwd"), (0, "1")),
        "ignore_worktree_main_root": ((None, None, "has_target", "worktree_main_root"), (0, "off")),
        "unknown_value_fail_open_off": ((None, "bogus", "missing", "cwd"), (0, "off")),
        "false_rejected": (("false", None, "missing", "cwd"), (2, None)),
    }
    assert len(mutants) == 5 and wrong_results.keys() == mutants.keys()
    # 例外は検出と数えず、そのまま失敗させる。
    for name, (case, wrong) in wrong_results.items():
        assert _pi_t3_expected(*case) != wrong, (name, case)
        assert mutants[name](*case) == wrong, f"壊した版が検査を通過した: {name}"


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

    # 代表 24 ケースで実スクリプト出力と _pi_t3_resolve_mode_reference の一致を固定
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
        # 呼出し側が未指定・空文字なら userenv を採用し、userenv も無ければ台帳を見る
        (None, "1", "missing", "none", other),
        ("", "1", "missing", "none", other),
        (None, "0", "has_target", "cwd", repo),
        ("", "offline", "has_target", "cwd", repo),
        ("", None, "has_target", "cwd", repo),
        # 未知の userenv は起動を拒否し、空の台帳は無効にする
        (None, "bogus", "has_target", "cwd", repo),
        ("", "bogus", "missing", "none", other),
        (None, None, "empty", "cwd", repo),
    ]
    assert len(diff_cases) == 24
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
        elif l_state == "empty":
            ledger.parent.mkdir(parents=True, exist_ok=True)
            ledger.write_bytes(b"")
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
                assert dec.verdict == "red", f"I3 fail-closed violated: {inputs} -> {dec} [oracle_yellow={oracle_yellow}]"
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
    """F5a+F5b: merge_gate.evaluate_gate 34,560+1,024 状態全数探索＋11 種変異 Canary。"""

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

    assert _merge_gate_witness(mg.evaluate_gate)
    _merge_gate_core_independent_spec(mg.evaluate_gate)
    # 壊した版ごとに、破れるはずの不変条件の見出しと、違反する入力の条件を対にする。
    mutants = {
        # 赤と黄が競合する入力で落ちること
        "yellow_overrides_red": (
            r"I3 fail-closed violated: .*summary_ja='mut'.*oracle_yellow=True",
            mutant_yellow_overrides_red,
        ),
        "stale_review_is_green": (r"I3 fail-closed violated: .*review_state='stale'", mutant_stale_review_is_green),
        "unknown_visibility_is_green": (
            r"I4 yellow violated: .*visibility='unknown'",
            mutant_unknown_visibility_is_green,
        ),
        "scanner_error_is_yellow": (
            r"I3 fail-closed violated: .*secret_state='scanner_error'",
            mutant_scanner_error_is_yellow,
        ),
        "pre_merge_ignores_no_checks": (
            r"I3 fail-closed violated: .*pr_remote_state='no_checks'",
            mutant_pre_merge_ignores_no_checks,
        ),
        "pre_merge_skips_expected_sha": (
            r"I3 fail-closed violated: .*head_sha_state='missing_expected'",
            mutant_pre_merge_skips_expected_sha,
        ),
    }
    assert len(mutants) == 6
    for name, (violation, mutant) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            _merge_gate_core_independent_spec(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")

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

    _merge_gate_integrity_independent_spec(mg.evaluate_gate)
    integrity_mutants = {
        "drop_empty_diff": ("has_changes=False", mutant_drop_empty_diff),
        "drop_worktree_dirty": ("worktree_clean=False", mutant_drop_worktree_dirty),
        "drop_temp_tracked": ("temp_artifact_tracked=True", mutant_drop_temp_tracked),
        "drop_tool_errors": (r"tool_errors=\('boom',\)", mutant_drop_tool_errors),
        "drop_unknown_enum": ("secret_state='invalid_enum'", mutant_drop_unknown_enum),
    }
    assert len(integrity_mutants) == 5
    for name, (condition, mutant) in integrity_mutants.items():
        with pytest.raises(AssertionError, match=f"integrity fail-closed violated: .*{condition}"):
            _merge_gate_integrity_independent_spec(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")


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
            assert "++ SECRET_MARKER_LINE" in texts and "++foo_token" in texts, ("++ 行の脱落", texts)
            assert "SECRET_MARKER_LINE" not in ana.changed_paths
        # MINOR-1 恒久ガード: `|| :` を確実に検知
        assert ("SHELL_ERROR_MASK_INSERTED" in yellow) == has_colon_mask, (
            "エラー握りつぶしの検知",
            has_colon_mask,
            yellow,
        )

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

    assert (
        "TEST_ASSERTION_DECREASED"
        in real_pipeline(
            "diff --git a/tests/t.py b/tests/t.py\n--- a/tests/t.py\n+++ b/tests/t.py\n"
            "@@ -1,1 +1,1 @@\n-    assert calc(1) == 2\n+    assert 1 == 1\n"
        )[1]
    )
    _real_diff_parser_independent_spec(real_pipeline)
    mutants = {
        # `-> ()` は「実アサーションが純減したのに検出が出ない」側の違反
        "skip_tautology_filter": (r"I6 violated: .*taut=assert_true, other=0 -> \(\)", mutant_skip_tautology_filter),
        "global_assertion_sum": (r"I6 violated: .*taut=none, other=3 -> \(\)", mutant_global_assertion_sum),
        "drop_plusplus_lines": (r"\+\+ 行の脱落", mutant_drop_plusplus_lines),
        "miss_colon_mask": (r"エラー握りつぶしの検知', True, \(\)", mutant_miss_colon_mask),
    }
    assert len(mutants) == 4
    for name, (violation, mutant) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            _real_diff_parser_independent_spec(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")
