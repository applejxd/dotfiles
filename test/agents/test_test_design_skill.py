"""test-design の短い入口、参照先、隣接スキルとの境界を検査する。"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / "home/dot_agents/skills"
SKILL = SKILLS / "test-design"


def test_skill_entrypoint_has_explicit_routing_boundaries():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\n")
    frontmatter, body = text[4:].split("\n---\n", 1)
    fields = yaml.safe_load(frontmatter)
    assert set(fields) == {"name", "description"}
    assert fields["name"] == "test-design"
    _, description_node = next(
        (key, value) for key, value in yaml.compose(frontmatter).value if key.value == "description"
    )
    assert description_node.style == '"'
    description = fields["description"]
    assert 0 < len(description) <= 1024
    use_for, except_for = description.split("で使う。", 1)
    for keyword in ("テストを設計", "回帰防止", "重複テスト", "監査", "剪定", "高速化"):
        assert keyword in use_for, keyword
    for keyword in (
        "formal-verify",
        "往復・冪等性",
        "review-loop",
        "experiment-runner",
        "仕様未確定",
        "見た目・命名",
    ):
        assert keyword in except_for, keyword

    assert {"## 入口の 5 問", "## 2 経路", "## 4 鉄則"} <= set(body.splitlines())
    for marker in (
        "不正状態を消せるか",
        "どこを直接検査するか",
        "往復・冪等性",
        "組合せ・操作列・境界空間",
        "formal-verify",
        "同種反例が 2 回以上",
        "Red→Green",
        "Canary",
        "残る未確認",
        "削除側が立証",
    ):
        assert marker in body, marker
    assert not (SKILL / "scripts").exists()


@pytest.mark.parametrize(
    ("reference", "headings"),
    [
        (
            "verify-design.md",
            (
                "formal-verify との役割分担",
                "重複テストを書かない判定",
                "故障から引く低コスト候補",
                "接続契約・障害注入・検査の独立性",
                "使い捨て確認の永続化境界",
                "3 列報告表と反合理化",
            ),
        ),
        (
            "audit-and-speed.md",
            (
                "計測して実行枠を分ける",
                "変更影響の選択実行と並列化",
                "検出力監査",
                "削除の立証責任と 3 分類",
                "Flaky・skip 管理と Hook 境界",
            ),
        ),
    ],
)
def test_entrypoint_links_to_required_reference_sections(reference, headings):
    entry = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert f"(references/{reference})" in entry
    lines = (SKILL / "references" / reference).read_text(encoding="utf-8").splitlines()
    for index, heading in enumerate(headings, start=1):
        assert f"## {index}. {heading}" in lines


def test_test_design_description_includes_ci_check_design():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    description = yaml.safe_load(text.split("---\n", 2)[1])["description"]
    use_for = description.split("で使う。", 1)[0]
    assert "CI に載せる検査の設計・拡充" in use_for


def test_ai_pr_pipeline_description_routes_beyond_minimal_ci_to_test_design():
    text = (SKILLS / "ai-pr-pipeline/SKILL.md").read_text(encoding="utf-8")
    description = yaml.safe_load(text.split("---\n", 2)[1])["description"]
    _, boundary = description.split("で使う。", 1)
    assert "最小 CI を超える検査・テストの設計は test-design" in boundary


@pytest.mark.parametrize("document", ["SKILL.md", "references/cli-and-ops.md"])
def test_ai_pr_pipeline_docs_route_ci_check_design_to_test_design(document):
    text = (SKILLS / "ai-pr-pipeline" / document).read_text(encoding="utf-8")
    if document == "SKILL.md":
        text = text.split("\n---\n", 1)[1]
    markers = ("最小 CI", "追加・拡充", "`test-design`", "`formal-verify`")
    assert any(all(marker in line for marker in markers) for line in text.splitlines()), document


def test_formal_verify_routes_ordinary_test_design_back_to_test_design():
    guide = (SKILLS / "formal-verify/references/routing-and-guide.md").read_text(encoding="utf-8")
    excluded = guide.split("### 形式手法が効かない 4 領域", 1)[1].split("\n### ", 1)[0]
    assert "（通常の検証設計・外部境界・テスト剪定・高速化）は `test-design` スキルを使う。" in excluded
    design = (SKILL / "references/verify-design.md").read_text(encoding="utf-8")
    assert "`formal-verify` へ渡す" in design
    assert "道具名（PBT など）ではなく" in design


def test_common_instructions_mention_test_design_and_evidence_boundaries():
    text = (ROOT / "home/.chezmoitemplates/agent-instructions-common.md").read_text(encoding="utf-8")
    assert "`formal-verify` スキルで網羅探索または形式検査" in text
    assert "`test-design` スキルを使う" in text
    for marker in ("型・制約で表現できなくする", "通常の性質検査は PBT でも `test-design`"):
        assert marker in text, marker
    for marker in ("実物確認と報告せず", "未確認境界", "無断で弱体化・skip・削除せず", "同じ故障の重複テストは避ける"):
        assert marker in text, marker


def test_retrospective_audit_is_bounded_and_counts_only_reproduced_failures():
    text = (SKILL / "references/audit-and-speed.md").read_text(encoding="utf-8")
    audit = text.split("\n## 3. 検出力監査\n", 1)[1].split("\n## ", 1)[0]
    _, heading, rest = audit.partition("\n### 過去故障の遡及確認（CI・スイート全体の見直し時のみ）\n")
    assert heading, "検出力監査に遡及確認の小節がない"
    section = rest.split("\n### ", 1)[0]
    for marker in (
        "単発の変更や修正では使わない",
        "最大 20 件程度",
        "故障の型に束ね",
        "修正前",
        "同等の故障注入",
        "狙った理由で落ち",
        "修正後",
        "通った件だけを数える",
        "未再現",
        "数値目標や単独の防止率スコアは置かない",
        "3 列報告表",
        "件数と理由",
        "](verify-design.md#3-故障から引く低コスト候補)",
    ):
        assert marker in section, marker
