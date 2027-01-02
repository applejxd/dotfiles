"""formal-verify スキルの入口・参照と、撤去した旧ゲート・旧 pstack 5 件の回帰防止。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "home" / "dot_agents" / "skills" / "formal-verify"
SKILL_MD = SKILL_DIR / "SKILL.md"
SCRIPT = SKILL_DIR / "scripts" / "verify_gate.py"
LEGACY_NAMES = ("verify_gate", "audit_callable", "evaluate_audit")
HISTORY_DIRS = ("docs/adr/", "docs/change/", "docs/research/")
REFERENCES = (
    "routing-and-guide.md",
    "recipes-model-and-smt.md",
    "recipes-code-and-proof.md",
)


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


def test_retired_pstack_prose_skills_are_removed_and_in_chezmoiremove():
    chezmoiremove = (ROOT / "home" / ".chezmoiremove").read_text(encoding="utf-8")
    for retired in ("verify-state", "verify-behavior", "blast-radius", "prevent-repeat", "reframe"):
        assert not (ROOT / "home" / "dot_agents" / "skills" / retired).exists()
        assert f".agents/skills/{retired}" in chezmoiremove


def test_retired_gate_script_is_removed_and_in_chezmoiremove():
    assert not SCRIPT.exists()
    lines = (ROOT / "home" / ".chezmoiremove").read_text(encoding="utf-8").splitlines()
    assert ".agents/skills/formal-verify/scripts/verify_gate.py" in lines


def test_retired_gate_is_not_referenced_outside_history():
    """撤去した旧ゲートの依存や誘導が、手順・仕様・テスト・CI の実行物へ戻らないことを確かめる。

    走査先を列挙すると漏れるので、Git の管理対象 (未追跡を含む) を全部読み、除外の方を限定する。
    """
    listed = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
    ).decode("utf-8")
    # このファイルは禁止語そのものを持ち、.chezmoiremove は削除対象のパスを持つ。
    allowed = {Path(__file__).resolve().relative_to(ROOT).as_posix(), "home/.chezmoiremove"}
    targets = [
        name
        for name in filter(None, listed.split("\0"))
        if name not in allowed and not name.startswith(HISTORY_DIRS) and (ROOT / name).is_file()
    ]
    for witness in (
        "home/dot_agents/skills/formal-verify/SKILL.md",
        "home/dot_agents/skills/test-design/SKILL.md",
        "docs/spec/verification-skills.md",
        "conftest.py",
        "scripts/isolated_smoke.py",
        "test/test.sh",
        "home/dot_agents/skills/experiment-runner/tests/test_exp.py",
    ):
        assert witness in targets, witness
    for name in targets:
        text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
        for legacy in LEGACY_NAMES:
            assert legacy not in text, (name, legacy)
    # 旧ゲートの判定語は、手順の合否として復活させない。
    for path in SKILL_DIR.rglob("*.md"):
        assert "VERIFIED" not in path.read_text(encoding="utf-8"), path.name
