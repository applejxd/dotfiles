"""formal-verify スキルの入口・参照と、移行期間中だけ残す verify_gate.py の単体試験。

verify_gate.py の試験と旧 pstack 5 件の撤去検査は、実テストが直接検証へ移った後にまとめて撤去する。
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "home" / "dot_agents" / "skills" / "formal-verify"
SKILL_MD = SKILL_DIR / "SKILL.md"
SCRIPT = SKILL_DIR / "scripts" / "verify_gate.py"
REFERENCES = (
    "routing-and-guide.md",
    "recipes-model-and-smt.md",
    "recipes-code-and-proof.md",
)


def _load_gate():
    spec = importlib.util.spec_from_file_location("verify_gate", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load_gate()


def _entry() -> tuple[dict, str]:
    frontmatter, body = SKILL_MD.read_text(encoding="utf-8")[4:].split("\n---\n", 1)
    return yaml.safe_load(frontmatter), body


def _reference(name: str) -> str:
    return (SKILL_DIR / "references" / name).read_text(encoding="utf-8")


def test_skill_entrypoint_states_conditions_timing_and_exclusions():
    fm, body = _entry()
    assert fm["name"] == "formal-verify"
    assert len(fm["description"]) <= 1024
    for marker in (
        "真偽で書ける性質",
        "組み合わせ・順序・境界",
        "純粋ロジックか小モデル",
        "予防",
        "2回以上反復",
        "仕様未確定",
        "定性指摘",
        "外部環境依存",
        "test-design",
    ):
        assert marker in fm["description"], marker
    for marker in (
        "3 条件",
        "真偽で書ける性質",
        "組合せ・順序・境界の探索",
        "純粋核か小モデル",
        "予防",
        "2 回以上反復",
        "仕様未確定",
        "定性指摘",
        "外部環境依存",
        "単発の単純ミス",
        "`test-design`",
    ):
        assert marker in body, marker


def test_skill_entrypoint_requires_direct_check_nonvacuity_and_bounded_claims():
    _, body = _entry()
    for marker in (
        "本番関数を直接",
        "conformance",
        "保証はモデルに限る",
        "探索の上限",
        "本番との接続",
        "未保証の境界",
        "回帰テストに固定",
        "無断で導入しない",
    ):
        assert marker in body, marker

    nonvacuity = body.split("\n## 4. 非空虚性\n", 1)[1].split("\n## ", 1)[0]
    for marker in (
        "同じ仕様",
        "**到達**",
        "本番の**合格**",
        "**変異の検出**",
        "検出に数えない",
        "失敗した後に前提（`assume` など）を緩めない",
    ):
        assert marker in nonvacuity, marker


def test_references_exist_and_are_linked_from_entrypoint():
    _, body = _entry()
    assert sorted(p.name for p in (SKILL_DIR / "references").glob("*.md")) == sorted(REFERENCES)
    for ref in REFERENCES:
        assert f"(references/{ref})" in body, ref


def test_references_keep_routing_and_guarantee_boundaries():
    for name, markers in (
        (
            "routing-and-guide.md",
            (
                "アンカリング防止",
                "効く 3 条件",
                "効かない 4 領域",
                "レビュー・デバッグ反復時の打破手順",
                "探索の幅",
                "本番との接続",
                "直接検証",
                "差分検査",
                "モデル単独",
                "全操作列の網羅ではない",
            ),
        ),
        (
            "recipes-model-and-smt.md",
            (
                "本番の遷移関数",
                "独立モデルとの差分",
                "定義域",
                "全操作列の網羅ではない",
                "反例が出なくても証明ではなく",
                "`unknown`・タイムアウトは未解決",
            ),
        ),
        (
            "recipes-code-and-proof.md",
            ("契約の実到達", "展開上限", "前提の矛盾", "公理と未証明", "本番との接続"),
        ),
    ):
        text = _reference(name)
        for marker in markers:
            assert marker in text, (name, marker)


@pytest.mark.parametrize("relpath", ["SKILL.md", *(f"references/{ref}" for ref in REFERENCES)])
def test_active_procedures_do_not_route_to_legacy_gate(relpath):
    """旧ゲートは既存の実テストが移るまで残すだけで、現役の手順は案内しない。"""
    text = (SKILL_DIR / relpath).read_text(encoding="utf-8")
    for legacy in ("verify_gate", "audit_callable", "VERIFIED"):
        assert legacy not in text, legacy


def test_retired_pstack_prose_skills_are_removed_and_in_chezmoiremove():
    chezmoiremove = (ROOT / "home" / ".chezmoiremove").read_text(encoding="utf-8")
    for retired in ("verify-state", "verify-behavior", "blast-radius", "prevent-repeat", "reframe"):
        assert not (ROOT / "home" / "dot_agents" / "skills" / retired).exists()
        assert f".agents/skills/{retired}" in chezmoiremove


def test_verify_gate_never_imports_or_calls_subprocess():
    """python3 スクリプトの read 効果を経由した任意コマンド実行バイパスを構造的に禁止する。"""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported: set[str] = set()
    called_names: set[str] = set()
    called_attrs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                called_names.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                called_attrs.add(node.func.attr)
    assert imported.isdisjoint({"subprocess", "pty", "runpy", "importlib"})
    assert called_names.isdisjoint({"eval", "exec", "__import__", "compile"})
    assert called_attrs.isdisjoint({"system", "popen", "spawnl", "spawnlp", "spawnv", "spawnvp"})


def test_probe_environment_uses_injected_which():
    fake = {"python3": "/usr/bin/python3", "uv": "/usr/bin/uv", "dafny": "/opt/dafny/dafny"}
    result = gate.probe_environment(which=fake.get)
    assert result["tools"]["python3"] == "/usr/bin/python3"
    assert result["tools"]["uv"] == "/usr/bin/uv"
    assert result["tools"]["dafny"] == "/opt/dafny/dafny"
    assert result["tools"]["kani"] is None
    assert result["instant_lanes"] == {
        "python_stdlib_bfs": True,
        "uv_ephemeral_packages": True,
        "npx_ephemeral_packages": False,
    }


def test_evaluate_audit_accepts_valid_witness_pass_and_killed_canaries():
    report = gate.evaluate_audit(
        witness_exit=0,
        pass_exit=0,
        canary_exits=[1, 2],
        explored_states=42,
        lean_axioms_text="'my_thm' depends on axioms:\n  [propext,\n   Classical.choice]\n'pure_thm' does not depend on any axioms\n",
    )
    assert report["ok"] is True
    assert report["status"] == "VERIFIED"
    assert report["reasons"] == []


@pytest.mark.parametrize(
    ("kwargs", "expected_code"),
    [
        (
            {"witness_exit": 1, "pass_exit": 0, "canary_exits": [1]},
            "WITNESS_FAILED",
        ),
        (
            {"witness_exit": 0, "pass_exit": 0, "canary_exits": [1], "explored_states": 0},
            "ZERO_STATES_EXPLORED",
        ),
        (
            {"witness_exit": 0, "pass_exit": 1, "canary_exits": [1]},
            "IMPLEMENTATION_FAILED",
        ),
        (
            {"witness_exit": 0, "pass_exit": 0, "canary_exits": [1, 0]},
            "VACUOUS_SPEC_DETECTED",
        ),
        (
            {"witness_exit": 0, "pass_exit": 0, "canary_exits": [127]},
            "CANARY_EXECUTION_ERROR",
        ),
        (
            {
                "witness_exit": 0,
                "pass_exit": 0,
                "canary_exits": [1],
                "lean_axioms_text": "error: unknown identifier 'my_thm'\n",
            },
            "LEAN_AXIOMS_UNRECOGNIZED",
        ),
        (
            {
                "witness_exit": 0,
                "pass_exit": 0,
                "canary_exits": [1],
                "lean_axioms_text": "'bad_thm' depends on axioms: [propext, sorryAx]\n",
            },
            "sorryAx",
        ),
        (
            {
                "witness_exit": 0,
                "pass_exit": 0,
                "canary_exits": [1],
                "lean_axioms_text": "'wrapped_thm' depends on axioms:\n  [propext,\n   my_untrusted_axiom]\n",
            },
            "my_untrusted_axiom",
        ),
    ],
)
def test_evaluate_audit_rejects_vacuous_or_unsound_results(kwargs, expected_code):
    report = gate.evaluate_audit(**kwargs)
    assert report["ok"] is False
    assert report["status"] == "REJECTED"
    assert any(expected_code in r for r in report["reasons"]), report["reasons"]


def test_audit_callable_catches_vacuous_spec_and_passes_sound_spec():
    def real_clamp(x: int) -> int:
        return max(0, min(10, x))

    def broken_clamp(x: int) -> int:
        return x  # 上限・下限ガード欠落

    def sound_spec(fn) -> None:
        for v in (-5, 0, 5, 10, 15):
            out = fn(v)
            assert 0 <= out <= 10
            if 0 <= v <= 10:
                assert out == v

    def vacuous_spec(fn) -> None:
        _ = fn(5)
        assert True  # 恒真アサーション (Vacuous!)

    good = gate.audit_callable(
        sound_spec,
        real_impl=real_clamp,
        mutants={"no_bounds": broken_clamp},
        witness_fn=lambda fn: fn(15) == 10,
    )
    assert good["ok"] is True
    assert good["killed_mutants"] == ["no_bounds"]

    bad = gate.audit_callable(
        vacuous_spec,
        real_impl=real_clamp,
        mutants={"a": broken_clamp},
        witness_fn=lambda fn: fn(5) == 5,
    )
    assert bad["ok"] is False
    assert bad["killed_mutants"] == []
    assert any("VACUOUS_SPEC_DETECTED" in r for r in bad["reasons"])

    crashed = gate.audit_callable(
        sound_spec,
        real_impl=real_clamp,
        mutants={"type_bug": lambda _x: "not_an_int"},
        witness_fn=lambda fn: fn(15) == 10,
    )
    assert crashed["ok"] is False
    assert crashed["killed_mutants"] == []
    assert any("CANARY_CRASHED" in r for r in crashed["reasons"])


def test_cli_probe_and_audit_exit_codes(tmp_path):
    p_probe = subprocess.run(
        [sys.executable, str(SCRIPT), "probe"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert p_probe.returncode == 0
    data = json.loads(p_probe.stdout)
    assert "tools" in data and "instant_lanes" in data

    axioms_file = tmp_path / "axioms.txt"
    axioms_file.write_text("'ok_thm' depends on axioms: [propext]\n", encoding="utf-8")

    p_ok = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "audit",
            "--witness-exit",
            "0",
            "--pass-exit",
            "0",
            "--canary-exit",
            "1",
            "--explored-states",
            "16",
            "--lean-axioms-file",
            str(axioms_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert p_ok.returncode == 0
    assert json.loads(p_ok.stdout)["status"] == "VERIFIED"

    p_vacuous = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "audit",
            "--witness-exit",
            "0",
            "--pass-exit",
            "0",
            "--canary-exit",
            "0",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert p_vacuous.returncode == 2
    assert "VACUOUS_SPEC_DETECTED" in p_vacuous.stdout
