"""formal-verify スキルと verify_gate.py (環境検知・空虚証明防止ゲート) の単体試験。"""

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


def _load_gate():
    spec = importlib.util.spec_from_file_location("verify_gate", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load_gate()


def test_skill_entrypoint_stays_compact_and_references_exist():
    text = SKILL_MD.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    end = text.index("\n---", 3)
    fm = yaml.safe_load(text[4:end])
    body = text[end + 4 :].strip()

    assert fm["name"] == "formal-verify"
    assert len(fm["description"]) <= 1024
    assert len(body) <= 1200, f"入口本文が長すぎる: {len(body)} 文字"

    for ref in (
        "routing-and-guide.md",
        "recipes-model-and-smt.md",
        "recipes-code-and-proof.md",
    ):
        assert (SKILL_DIR / "references" / ref).is_file(), ref
        assert ref in body

    for keyword in (
        "Quint",
        "TLA+",
        "z3-solver",
        "Alloy",
        "CrossHair",
        "Kani",
        "CBMC",
        "Dafny",
        "Verus",
        "Lean 4",
        "Canary",
        "assume",
        "反例",
        "3条件",
        "~/.agents/skills/formal-verify/scripts/verify_gate.py probe",
    ):
        assert keyword in body, keyword

    # description は構造条件先頭で予防・レビュー反復打破と対象外境界を明示する
    for marker in ("真偽で書ける性質", "2回以上反復", "仕様未確定"):
        assert marker in fm["description"], marker

    guide = (SKILL_DIR / "references" / "routing-and-guide.md").read_text(encoding="utf-8")
    for marker in ("アンカリング防止", "効く 3 条件", "効かない 4 領域", "レビュー・デバッグ反復時の打破手順"):
        assert marker in guide, marker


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
