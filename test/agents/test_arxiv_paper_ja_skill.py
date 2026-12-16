"""arxiv-paper-ja スキル（skill-lab 正本複製）の配布除外・必須入口を確認する。"""

from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PREFIX = ".agents/skills/arxiv-paper-ja"
SKILL = ROOT / "home/dot_agents/skills/arxiv-paper-ja"


@pytest.mark.parametrize(
    "directory",
    [
        ".pytest_cache",
        ".ruff_cache",
        ".tmp",
        "scripts/__pycache__",
        "tests/__pycache__",
    ],
)
def test_arxiv_paper_ja_runtime_artifacts_are_ignored_by_chezmoi(directory):
    patterns = [
        line.strip()
        for line in (ROOT / "home/.chezmoiignore.tmpl").read_text(encoding="utf-8").splitlines()
        if line.startswith(f"{PREFIX}/")
    ]
    for target in (f"{PREFIX}/{directory}", f"{PREFIX}/{directory}/generated/file"):
        assert any(fnmatch(target, pattern) for pattern in patterns), target


@pytest.mark.parametrize(
    "relative",
    [
        "SKILL.md",
        "evals/evals.json",
        "evals/trigger-evals.json",
        "references/latex-typesetting.md",
        "references/licensing.md",
        "references/parallel-translation.md",
        "references/terminology.md",
        "references/translation-guidelines.md",
        "references/troubleshooting.md",
        "references/workflow.md",
        "scripts/fetch_arxiv_source.py",
        "scripts/validate_pdf.py",
        "tests/test_arxiv_paper_ja.py",
    ],
)
def test_arxiv_paper_ja_managed_payload_preserves_entrypoints(relative):
    assert (SKILL / relative).is_file()


def test_arxiv_paper_ja_legacy_executable_prefix_files_are_replaced():
    assert not (SKILL / "scripts/executable_fetch_arxiv_source.py").exists()
    assert not (SKILL / "scripts/executable_validate_pdf.py").exists()
