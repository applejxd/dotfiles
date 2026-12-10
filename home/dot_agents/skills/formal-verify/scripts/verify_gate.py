#!/usr/bin/env python3
"""formal-verify の環境検知 (probe) と空虚証明防止ゲート (audit) を行う補助 CLI。

権限バイパス防止のため、任意のシェルコマンド実行 (subprocess) は一切持たない。
- ``probe``: PATH 上の検証器・ランナーの有無を副作用ゼロで JSON 出力する。
- ``audit``: Witness / Pass / Canary の実行結果や Lean 公理出力を受け取り、
  空虚な証明 (Vacuous Pass・Canary 生存・禁止公理混入・0 状態通過) を機械拒否する。
- Python の検証スクリプトからは ``audit_callable`` を import して関数注入型
  ブラックボックス・カナリア検査を直接実行できる。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

# Lean 4 標準の許容公理 (Lean 4 Reference Manual "Validating a Lean Proof")
ALLOWED_LEAN_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
FORBIDDEN_LEAN_MARKERS = ("sorryAx", "Lean.ofReduceBool", "Lean.trustCompiler")
# シェル未検出・実行不能・タイムアウト等の異常終了コードは Canary Kill の証拠として認めない
INVALID_CANARY_EXITS = frozenset({124, 125, 126, 127, 137})
_LEAN_AXIOM_LIST_RE = re.compile(r"depends on axioms:\s*\[([^\]]*)\]", re.DOTALL)
_LEAN_NO_AXIOMS_RE = re.compile(r"does not depend on any axioms")

PROBED_TOOLS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("python3", ("python3", "python")),
    ("uv", ("uv",)),
    ("npx", ("npx",)),
    ("java", ("java",)),
    ("z3", ("z3",)),
    ("cvc5", ("cvc5",)),
    ("quint", ("quint",)),
    ("tlc", ("tlc",)),
    ("apalache", ("apalache-mc",)),
    ("alloy", ("alloy",)),
    ("crosshair", ("crosshair",)),
    ("kani", ("cargo-kani", "kani")),
    ("cbmc", ("cbmc",)),
    ("dafny", ("dafny",)),
    ("verus", ("verus",)),
    ("lean", ("lean", "lake")),
)


def probe_environment(which: Callable[[str], str | None] = shutil.which) -> dict[str, Any]:
    """利用可能な検証ツールと即時実行レーンを副作用ゼロで返す。"""
    found: dict[str, str | None] = {}
    for logical_name, candidates in PROBED_TOOLS:
        resolved = None
        for binary in candidates:
            path = which(binary)
            if path:
                resolved = path
                break
        found[logical_name] = resolved

    instant_runners = {
        "python_stdlib_bfs": found["python3"] is not None,
        "uv_ephemeral_packages": found["uv"] is not None,  # z3-solver, hypothesis, crosshair-tool
        "npx_ephemeral_packages": found["npx"] is not None,  # @informalsystems/quint, fast-check
    }
    return {
        "tools": found,
        "instant_lanes": instant_runners,
    }


def check_lean_axioms_text(text: str) -> list[str]:
    """``#print axioms`` の出力テキストを fail-closed で検査する（複数行折り返し対応）。"""
    errors: list[str] = []
    stripped = text.strip()
    if not stripped:
        return ["LEAN_AXIOMS_EMPTY: Lean 公理出力が空です (`#print axioms <thm>` の出力を渡してください)"]

    for marker in FORBIDDEN_LEAN_MARKERS:
        if marker in stripped:
            errors.append(f"FORBIDDEN_LEAN_AXIOM: 禁止された公理・マーカーが検出されました: {marker}")

    if "depends on axioms:" in stripped and not _LEAN_AXIOM_LIST_RE.search(stripped):
        errors.append("LEAN_AXIOMS_MALFORMED: `depends on axioms:` の角括弧リストが閉じていません")

    list_matches = _LEAN_AXIOM_LIST_RE.findall(stripped)
    no_axiom_matches = _LEAN_NO_AXIOMS_RE.findall(stripped)
    if not list_matches and not no_axiom_matches:
        errors.append(
            "LEAN_AXIOMS_UNRECOGNIZED: `#print axioms` の出力行 "
            "(`depends on axioms:` / `does not depend on any axioms`) が見つかりません"
        )

    for bracket_body in list_matches:
        axioms = [a.strip() for a in re.split(r"[,\s]+", bracket_body) if a.strip()]
        unexpected = [a for a in axioms if a not in ALLOWED_LEAN_AXIOMS]
        if unexpected:
            errors.append(f"UNAPPROVED_LEAN_AXIOM: 標準外の公理に依存しています: {', '.join(unexpected)}")
    return errors


def evaluate_audit(
    *,
    witness_exit: int,
    pass_exit: int,
    canary_exits: Sequence[int],
    explored_states: int | None = None,
    lean_axioms_text: str | None = None,
) -> dict[str, Any]:
    """Witness / Pass / Canary の終了コードと補助証跡から合否を判定する。"""
    reasons: list[str] = []

    if witness_exit != 0:
        reasons.append(
            f"WITNESS_FAILED: 到達確認が失敗しました (exit={witness_exit})。前提矛盾による空虚通過の疑いがあります。"
        )
    if explored_states is not None and explored_states <= 0:
        reasons.append(
            f"ZERO_STATES_EXPLORED: 探索状態数が {explored_states} です。前提条件が空集合になっています。"
        )
    if pass_exit != 0:
        reasons.append(
            f"IMPLEMENTATION_FAILED: 本実装の検証が失敗しました (exit={pass_exit})。仕様を弱めず実装または仕様根拠を確認してください。"
        )
    if not canary_exits:
        reasons.append("MISSING_CANARY: 変異実装 (Canary) の検査結果が 1 件も指定されていません。")
    else:
        survived = [idx for idx, code in enumerate(canary_exits, start=1) if code == 0]
        invalid = [
            f"#{idx}(exit={code})"
            for idx, code in enumerate(canary_exits, start=1)
            if code in INVALID_CANARY_EXITS or code < 0
        ]
        if survived:
            reasons.append(
                "VACUOUS_SPEC_DETECTED: 壊した変異実装 (Canary #"
                + ", #".join(map(str, survived))
                + ") が exit 0 で通過しました。仕様が恒真または出力未結合です。"
            )
        if invalid:
            reasons.append(
                "CANARY_EXECUTION_ERROR: 変異実装の検査がコマンド未検出・タイムアウト等の異常コードで終了しました: "
                + ", ".join(invalid)
            )

    if lean_axioms_text is not None:
        reasons.extend(check_lean_axioms_text(lean_axioms_text))

    ok = len(reasons) == 0
    return {
        "ok": ok,
        "status": "VERIFIED" if ok else "REJECTED",
        "witness_exit": witness_exit,
        "pass_exit": pass_exit,
        "canary_exits": list(canary_exits),
        "explored_states": explored_states,
        "reasons": reasons,
    }


def audit_callable(
    spec_fn: Callable[[Any], None],
    real_impl: Any,
    mutants: Mapping[str, Any],
    witness_fn: Callable[[Any], bool] | None = None,
    failure_exceptions: tuple[type[BaseException], ...] = (AssertionError,),
) -> dict[str, Any]:
    """Python 検証スクリプト内で同一 ``spec_fn`` に本実装と変異実装群を注入して機械監査する。

    - ``spec_fn(impl)`` は仕様違反時に ``AssertionError`` (または ``failure_exceptions``) を送出する純粋検査関数。
    - ``Spec`` コードを一切書き換えずに ``mutants`` の全件が仕様違反例外で落ちることを検証する。
    """
    reasons: list[str] = []
    if witness_fn is not None:
        try:
            reached = bool(witness_fn(real_impl))
        except Exception as exc:
            reached = False
            reasons.append(f"WITNESS_ERROR: {exc}")
        if not reached:
            reasons.append("WITNESS_FAILED: witness_fn が True を返しませんでした。")

    try:
        spec_fn(real_impl)
    except Exception as exc:
        reasons.append(f"IMPLEMENTATION_FAILED: {exc}")

    survived: set[str] = set()
    crashed: dict[str, str] = {}
    if not mutants:
        reasons.append("MISSING_CANARY: mutants が空です。")
    else:
        for name, mutant in mutants.items():
            try:
                spec_fn(mutant)
            except failure_exceptions:
                continue
            except Exception as exc:
                crashed[name] = f"{type(exc).__name__}: {exc}"
                continue
            survived.add(name)
        if survived:
            reasons.append(
                "VACUOUS_SPEC_DETECTED: 変異実装が仕様検査を通過しました: "
                + ", ".join(m for m in mutants if m in survived)
            )
        if crashed:
            reasons.append(
                "CANARY_CRASHED: 変異実装が仕様違反以外の実行時エラーで停止しました: "
                + ", ".join(f"{k} ({v})" for k, v in crashed.items())
            )

    ok = len(reasons) == 0
    return {
        "ok": ok,
        "status": "VERIFIED" if ok else "REJECTED",
        "killed_mutants": [k for k in mutants if k not in survived and k not in crashed],
        "reasons": reasons,
    }


def _cmd_probe(_args: argparse.Namespace) -> int:
    json.dump(probe_environment(), sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    axioms_text: str | None = None
    if args.lean_axioms_file is not None:
        axioms_text = Path(args.lean_axioms_file).read_text(encoding="utf-8")

    report = evaluate_audit(
        witness_exit=args.witness_exit,
        pass_exit=args.pass_exit,
        canary_exits=args.canary_exit,
        explored_states=args.explored_states,
        lean_axioms_text=axioms_text,
    )
    json.dump(report, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0 if report["ok"] else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_probe = sub.add_parser("probe", help="PATH 上の形式的検証ツール・一時実行ランナーを検知する")
    p_probe.set_defaults(func=_cmd_probe)

    p_audit = sub.add_parser("audit", help="Witness / Pass / Canary 結果から空虚証明を機械検査する")
    p_audit.add_argument(
        "--witness-exit",
        type=int,
        required=True,
        help="到達確認 (Witness / Sanity) の終了コード (0 が必須)",
    )
    p_audit.add_argument(
        "--pass-exit",
        type=int,
        required=True,
        help="本実装に対する検証の終了コード (0 が必須)",
    )
    p_audit.add_argument(
        "--canary-exit",
        type=int,
        action="append",
        required=True,
        help="同一仕様に変異実装を入れた Canary 検証の終了コード (非 0 が必須。複数指定可)",
    )
    p_audit.add_argument(
        "--explored-states",
        type=int,
        default=None,
        help="探索された状態数・テスト数 (0 以下の場合は空虚として拒否)",
    )
    p_audit.add_argument(
        "--lean-axioms-file",
        type=str,
        default=None,
        help="Lean 4 の `#print axioms` 出力を保存したテキストファイルパス",
    )
    p_audit.set_defaults(func=_cmd_audit)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
