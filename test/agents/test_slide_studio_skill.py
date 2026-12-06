from fnmatch import fnmatch
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PREFIX = ".agents/skills/slide-studio"
SKILL = ROOT / "home/dot_agents/skills/slide-studio"


@pytest.mark.parametrize(
    "directory",
    [
        ".venv",
        "node_modules",
        ".pytest_cache",
        ".ruff_cache",
        ".tmp",
        "scripts/__pycache__",
        "tests/__pycache__",
    ],
)
def test_slide_studio_runtime_artifacts_are_ignored_by_chezmoi(directory):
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
        "assets/themes.json",
        "assets/html/slide-base.css",
        "assets/typst/slide-studio.typ",
        "assets/pptx/formal.pptx",
        "assets/pptx/casual.pptx",
        "assets/pptx/technical.pptx",
        "references/common-craft.md",
        "references/mode-html.md",
        "references/mode-typst.md",
        "references/mode-pptx.md",
        "scripts/validate_plan.py",
        "scripts/validate_themes.py",
        "scripts/build_html_deck.py",
        "scripts/build_typst_deck.py",
        "scripts/build_pptx_deck.py",
        "scripts/validate_pptx_deck.py",
        "package.json",
        "package-lock.json",
    ],
)
def test_slide_studio_managed_payload_preserves_entrypoints(relative):
    assert (SKILL / relative).is_file()


def test_retired_powerpoint_studio_is_removed_from_source_and_listed_in_chezmoiremove():
    assert not (ROOT / "home/dot_agents/skills/powerpoint-studio").exists()
    remove_lines = [
        line.strip()
        for line in (ROOT / "home/.chezmoiremove").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert ".agents/skills/powerpoint-studio" in remove_lines
