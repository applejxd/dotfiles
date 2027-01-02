"""SKILL.md の frontmatter が全ファイルで妥当かを確認する。

frontmatter が壊れたスキルは CLI に黙って読み飛ばされ、起動時に
"Failed to load 1 skill." としか出ない。pre-commit の
skill-frontmatter-local と同じ検証をリポジトリ全体に掛ける。

Run with: ``uv run --with pytest --no-project pytest test/agents/ -q``
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]

sys.path.insert(0, str(ROOT / "scripts" / "agents"))

import validate_skills as vs  # noqa: E402

SKILL_PATHS = vs.discover()

# 収集ロジックと独立に書いた既知のパス。glob を使い回すと自己確認になる。
CONSOLIDATED_SKILLS = [
    "home/dot_agents/skills/session-ops/SKILL.md",
    "home/dot_agents/skills/instruction-ops/SKILL.md",
    "home/dot_agents/skills/python-migration/SKILL.md",
    "home/dot_agents/skills/experiment-runner/SKILL.md",
    "home/dot_agents/skills/math-studio/SKILL.md",
    ".agents/skills/dotfiles-ops/SKILL.md",
    "home/dot_agents/skills/formal-verify/SKILL.md",
    "home/dot_agents/skills/test-design/SKILL.md",
]


def test_skill_files_are_discovered():
    assert SKILL_PATHS, f"{vs.SKILL_ROOTS} に SKILL.md が無い"


@pytest.mark.parametrize("relpath", CONSOLIDATED_SKILLS)
def test_known_skills_are_collected(relpath: str):
    """OpenCode 専用の checkpoint は `home/*/skills/` の形に収まらず漏れていた。"""
    assert ROOT / relpath in SKILL_PATHS


# Claude Code (予備のハーネス) 向けの写し (home/dot_claude/skills) は、検査・試験の対象外 (ADR-0041)。
# SKILL_ROOTS には足さず、ここで明示して除く
EXCLUDED_ROOTS = ("home/dot_claude/skills/",)


def tracked_skill_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", ":(glob)home/**/SKILL.md"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return [ROOT / p for p in out.split("\0") if p and not p.startswith(EXCLUDED_ROOTS)]


def test_every_tracked_skill_is_collected():
    """新しい配布先を足したときに SKILL_ROOTS の更新漏れを検出する。

    skill に同梱した資材の中の SKILL.md（skill ディレクトリの配下）は除く。
    """
    skill_dirs = {path.parent for path in SKILL_PATHS}
    missed = [
        path
        for path in tracked_skill_files()
        if path.is_file() and path not in SKILL_PATHS and not any(d in path.parents for d in skill_dirs)
    ]
    assert not missed, f"SKILL_ROOTS に無い場所の SKILL.md: {missed}"


def test_pre_commit_hook_covers_the_same_files():
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text("utf-8"))
    [hook] = [
        hook
        for repo in config["repos"]
        for hook in repo["hooks"]
        if hook["id"] == "skill-frontmatter-local"
    ]
    pattern = re.compile(hook["files"])
    for relpath in CONSOLIDATED_SKILLS:
        assert pattern.search(relpath), relpath
    for path in SKILL_PATHS:
        assert pattern.search(path.relative_to(ROOT).as_posix()), path


@pytest.mark.parametrize("path", SKILL_PATHS, ids=lambda p: p.parent.name)
def test_skill_frontmatter_is_valid(path: Path):
    errors = vs.validate(path)
    assert not errors, f"{path.relative_to(ROOT)}: " + " / ".join(errors)


@pytest.mark.parametrize("path", SKILL_PATHS, ids=lambda p: p.parent.name)
def test_all_skills_allow_automatic_model_invocation(path: Path):
    """スキル名を覚えなくても自然文で発火するよう、配布・repo 専用スキルとも手動起動限定にしない。"""
    frontmatter, _ = vs.split_frontmatter(path.read_text(encoding="utf-8"))
    data = yaml.safe_load(frontmatter)
    assert data.get("disable-model-invocation") is not True, (
        f"{path.relative_to(ROOT)}: disable-model-invocation: true が残っている"
    )


def write_skill(tmp_path: Path, name: str, frontmatter: str) -> Path:
    skill_dir = tmp_path / name
    skill_dir.mkdir()
    path = skill_dir / "SKILL.md"
    path.write_text(f"---\n{frontmatter}\n---\n\n# {name}\n", encoding="utf-8")
    return path


def test_colon_in_unquoted_description_is_rejected(tmp_path):
    """今回の再発防止対象。`undefined symbol: _ZNK3c10` のコロンで落ちる。"""
    path = write_skill(
        tmp_path,
        "sample",
        "name: sample\ndescription: 「undefined symbol: _ZNK3c10」と言われたら使う",
    )
    errors = vs.validate(path)
    assert errors
    assert "YAML パースに失敗" in errors[0]


def test_colon_in_quoted_description_is_accepted(tmp_path):
    path = write_skill(
        tmp_path,
        "sample",
        'name: sample\ndescription: "「undefined symbol: _ZNK3c10」と言われたら使う"',
    )
    assert vs.validate(path) == []


def test_hash_in_unquoted_description_is_rejected(tmp_path):
    """パースは通るが ` #` 以降が無言で捨てられるため、引用符を要求する。"""
    path = write_skill(tmp_path, "sample", "name: sample\ndescription: use # for comments")
    errors = vs.validate(path)
    assert any("引用符で囲むこと" in e for e in errors)


def test_name_must_match_directory(tmp_path):
    path = write_skill(tmp_path, "sample", "name: other\ndescription: x")
    errors = vs.validate(path)
    assert any("ディレクトリ名" in e for e in errors)


def test_missing_frontmatter_is_rejected(tmp_path):
    skill_dir = tmp_path / "sample"
    skill_dir.mkdir()
    path = skill_dir / "SKILL.md"
    path.write_text("# sample\n", encoding="utf-8")
    assert vs.validate(path) == ["先頭の `---` で囲んだ YAML frontmatter が無い"]


def test_missing_description_is_rejected(tmp_path):
    path = write_skill(tmp_path, "sample", "name: sample")
    errors = vs.validate(path)
    assert any("description が無い" in e for e in errors)


def test_too_long_description_is_rejected(tmp_path):
    long_text = "あ" * (vs.MAX_DESCRIPTION_LEN + 1)
    path = write_skill(tmp_path, "sample", f"name: sample\ndescription: {long_text}")
    errors = vs.validate(path)
    assert any("文字を超える" in e for e in errors)


def write_skill_with_body(tmp_path: Path, name: str, frontmatter: str, body: str) -> Path:
    skill_dir = tmp_path / name
    skill_dir.mkdir()
    path = skill_dir / "SKILL.md"
    path.write_text(f"---\n{frontmatter}\n---\n\n{body}\n", encoding="utf-8")
    return path


def test_fork_with_conversation_dependent_body_is_rejected(tmp_path):
    """★fork は会話の分岐ではなく新規コンテキストのサブエージェント。

    2026-09-19 に adr skill を廃止した理由がこれ (ac7749a)。同じ欠陥が
    explain / learn に残っていた。OpenCode は context を読み捨てるので
    無害だが、Claude Code 側で効くと会話が見えないまま要約を書く。

    """
    path = write_skill_with_body(
        tmp_path,
        "sample",
        "name: sample\ndescription: x\ncontext: fork",
        "これまでの会話を振り返り、要約せよ。",
    )
    errors = vs.validate(path)
    assert any("context: fork" in e for e in errors)


def test_fork_without_conversation_dependency_is_accepted(tmp_path):
    """入力がリポジトリの状態で完結するなら fork してよい。"""
    path = write_skill_with_body(
        tmp_path,
        "sample",
        "name: sample\ndescription: x\ncontext: fork",
        "`git diff` を読んでコミットメッセージを書く。",
    )
    assert vs.validate(path) == []


def test_conversation_dependent_body_without_fork_is_accepted(tmp_path):
    path = write_skill_with_body(
        tmp_path,
        "sample",
        "name: sample\ndescription: x",
        "これまでの会話を振り返り、要約せよ。",
    )
    assert vs.validate(path) == []


# ---------------------------------------------------------------------------
# description と本文の整合 (個別の skill)
# ---------------------------------------------------------------------------

DISTRIBUTED_SKILLS = ROOT / "home/dot_agents/skills"


def load_skill(name: str) -> tuple[dict, str]:
    frontmatter, body = vs.split_frontmatter(
        (DISTRIBUTED_SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    )
    return yaml.safe_load(frontmatter), body


@pytest.mark.parametrize("relpath", CONSOLIDATED_SKILLS, ids=lambda p: Path(p).parent.name)
def test_consolidated_skill_entry_bodies_are_at_most_1200_characters(relpath):
    _, body = vs.split_frontmatter((ROOT / relpath).read_text(encoding="utf-8"))
    assert 0 < len(body.strip()) <= 1200


def test_instruction_ops_proposes_by_default():
    """description・本文・参照先で、会話からの追記は既定で提案まで。"""
    data, body = load_skill("instruction-ops")
    assert "提案" in data["description"]
    assert "明示依頼なしに対象ファイルへ書き込まない" in body
    append = (
        DISTRIBUTED_SKILLS / "instruction-ops/references/append-from-conversation.md"
    ).read_text(encoding="utf-8")
    assert "書き込まない" in append
    assert "明示的" in append
    assert "親エージェント" not in append


def test_review_loop_description_states_the_real_stop_condition():
    data, body = load_skill("review-loop")
    rounds = re.search(r"上限: (\d+) ラウンド", body).group(1)
    assert "P0" in data["description"] and "P1" in data["description"]
    assert f"{rounds} ラウンド" in data["description"]
    # トリガーの言い回しは残す
    assert "「指摘が無くなるまで直して」" in data["description"]
    # 入口バンドラー構成に統一され、旧 converge.py / references/ は撤去済み
    skill_dir = DISTRIBUTED_SKILLS / "review-loop"
    assert (skill_dir / "scripts" / "bundle.py").is_file()
    assert not (skill_dir / "scripts" / "converge.py").exists()
    assert not (skill_dir / "references").exists()
    assert "bundle.py pack" in body and "bundle.py verify-seal" in body
    # 反例のモグラ叩き時に構造条件と除外境界で formal-verify へ切り替えられ、立ち止まりとの優先順も明確である
    # 立ち止まり節の文言で通らないよう、Step D の節に絞る
    step_d = body.split("\n### Step D", 1)[1].split("\n## ", 1)[0]
    for marker in (
        "formal-verify",
        "真偽",
        "仕様未確定",
        "立ち止まりサイン（2 ラウンド連続）より先に 1 回だけ",
        "を宣言して探索",
        "本番コードに接続",
    ):
        assert marker in step_d, marker


def test_python_migration_routes_dependency_and_toolkit_migrations():
    data, body = load_skill("python-migration")
    for marker in ("pyproject.toml", "uv.lock", "mise.toml", "CUDA 11", "数値検証", "単発の uv add"):
        assert marker in data["description"], marker
    for ref in ("uv-and-mise.md", "cuda-toolkit.md"):
        assert f"(references/{ref})" in body
        assert (DISTRIBUTED_SKILLS / "python-migration/references" / ref).is_file()


def test_instruction_ops_keeps_ablation_process_and_neighbour_boundaries():
    data, body = load_skill("instruction-ops")
    refs = DISTRIBUTED_SKILLS / "instruction-ops/references"
    for word in (
        "AGENTS.md", "SKILL.md", "Full vs Ablated", "KEEP", "PRUNE", "REWRITE",
        "sdd-docs", "readme-writer", "session-ops", "review-loop",
    ):
        assert word in data["description"], word
    audit = (refs / "ablation-audit.md").read_text(encoding="utf-8")
    for marker in (
        "4 原則", 'agent: "delegate"', "oracle", 'cwd: "/tmp"',
        "Full", "Ablated", "Positive", "Negative",
        "承認なしに対象ファイルを削除・書き換えない",
    ):
        assert marker in audit, marker
    assert "(references/ablation-audit.md)" in body
    authoring = (refs / "skill-authoring.md").read_text(encoding="utf-8")
    assert "(ablation-audit.md)" in authoring
    # 新設・改稿と既存スキルの退行検査の両方から同じ指針へたどれること。
    assert "(references/creative-design.md)" in body
    assert "(creative-design.md)" in authoring and "(creative-design.md)" in audit
    assert (refs / "creative-design.md").is_file()


def test_session_ops_routes_recall_and_friction_analysis():
    data, body = load_skill("session-ops")
    for marker in ("session_recall.py", "friction_scan.py", "--approvals", "--models"):
        assert marker in data["description"] and marker in body, marker
    for marker in ("コードレビュー", "単発バグ調査"):
        assert marker in data["description"], marker
    for script in ("session_recall.py", "friction_scan.py", "measure_routing.py"):
        assert (DISTRIBUTED_SKILLS / "session-ops/scripts" / script).is_file()


def test_experiment_runner_keeps_benchmark_and_away_modes_separate():
    data, body = load_skill("experiment-runner")
    for marker in ("exp.py", "away_guard.py", "複数 seed", "専用 git worktree"):
        assert marker in data["description"], marker
    assert "①から勝手に②へ昇格しない" in body
    for ref in ("benchmark-loop.md", "away-worktree.md", "config.md"):
        assert f"(references/{ref})" in body
        assert (DISTRIBUTED_SKILLS / "experiment-runner/references" / ref).is_file()


def test_dotfiles_ops_preserves_spec_anchors_and_operator_references():
    skill = ROOT / ".agents/skills/dotfiles-ops/SKILL.md"
    _, body = vs.split_frontmatter(skill.read_text(encoding="utf-8"))
    assert {"## 検証", "## 権限ポリシーを変えるとき"} <= set(body.splitlines())
    for ref in ("worker-contract.md", "bundle-and-stack.md", "pi-extensions.md", "permission-policy.md"):
        assert f"(references/{ref})" in body
        assert (skill.parent / "references" / ref).is_file()


def test_global_instructions_cover_progressive_disclosure_and_subject_scale():
    """状態集約 UI での未到達情報非露出と、実解像度での被写体スケール確認をグローバル指示に保つ。"""
    # この節は Pi と Gemini が共有する (agent-instructions-common.md。stock は取り込む)
    stock = (ROOT / "home/.chezmoitemplates/agent-instructions-common.md").read_text(encoding="utf-8")
    for marker in (
        "初期状態（t=0）",
        "未到達・未開示・内部専用の情報が露出していないか",
        "実表示解像度",
        "豆粒化や余白過多で潰れず判別できる十分な面積",
        "formal-verify",
    ):
        assert marker in stock, marker


def test_multi_lens_brainstorm_skill_defines_boundaries_and_roster_workflow():
    """隣接スキルとの境界、両バックエンドの並列起動、掛け算と引き算の統合を固定する。"""
    data, body = load_skill("multi-lens-brainstorm")
    assert set(data) == {"name", "description"}
    assert data["name"] == "multi-lens-brainstorm"
    assert not (DISTRIBUTED_SKILLS / "multi-lens-brainstorm" / "scripts").exists()
    for word in ("アンカリング", "council-mode", "oracle", "review-loop"):
        assert word in data["description"], word
    for marker in (
        "roster.local.toml",
        "roster.toml",
        "orchestrator_capabilities",
        "`providerInstanceId` または `driverKind`",
        "同一モデルの別経路",
        "省略したレンズを報告する",
        "`runtimeMode` は指定せず親設定を継承する",
        "`delegate_task` の起動に失敗した場合は原因を報告して止まり",
        "delegate_task({",
        "task_status",
        'mode: "async"',
        'role: "design"',
        'isolation: "shared"',
        "target: { providerInstanceId, model, options }",
        'agent: "delegate"',
        "tasks: [",
        "【制約】ツールによるファイル作成・編集・コマンド実行・作業ツリー調査・サブエージェント起動は一切禁止。",
        "ブリーフの事実だけに基づき、テキスト提案のみ出力する。",
        "他レンズの存在や出力は見せず",
        "ポーリングしない",
        "足し算",
        "掛け算",
        "引き算",
    ):
        assert marker in body, marker


RETIRED_SKILL_NAMES = (
    "feature-orchestration",
    "oss-research",
    "friction-review",
    "tailscale-serve",
    "pi-extension-dev",
    "dotfiles-conventions",
    "chezmoi-usage",
    "verify-state",
    "verify-behavior",
    "blast-radius",
    "prevent-repeat",
    "reframe",
    "conference-video",
)
VENDOR_SKILLS = {
    "arxiv-paper-ja",
    "experiment-runner",
    "readme-writer",
    "sdd-docs",
    "slide-studio",
    "video-studio",
}


@pytest.mark.parametrize("path", SKILL_PATHS, ids=lambda p: p.parent.name)
def test_non_vendor_skill_descriptions_do_not_route_to_retired_skills(path: Path):
    """非 vendor スキルの description に廃止・統合元の旧スキル名が残って迷子誘導しないことを固定する。"""
    if path.parent.name in VENDOR_SKILLS:
        return
    frontmatter, _ = vs.split_frontmatter(path.read_text(encoding="utf-8"))
    desc = yaml.safe_load(frontmatter)["description"]
    for retired in RETIRED_SKILL_NAMES:
        assert retired not in desc, f"{path.relative_to(ROOT)}: description に旧スキル名 {retired} が残っている"
