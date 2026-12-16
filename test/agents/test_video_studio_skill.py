from fnmatch import fnmatch
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PREFIX = ".agents/skills/video-studio"
SKILL = ROOT / "home/dot_agents/skills/video-studio"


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
def test_video_studio_runtime_artifacts_are_ignored_by_chezmoi(directory):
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
        "package.json",
        "package-lock.json",
        "assets/SPEC.template.md",
        "assets/brief.template.md",
        "assets/model-licenses.lock.json",
        "assets/review.html",
        "assets/styles/themes.json",
        "assets/styles/theme-runtime.js",
        "assets/styles/primitives.js",
        "assets/styles/primitives.css",
        "assets/styles/editorial-paper/DESIGN.md",
        "assets/styles/blueprint/DESIGN.md",
        "assets/styles/swiss-signal/DESIGN.md",
        "assets/styles/studio-light/DESIGN.md",
        "assets/styles/obsidian-cinema/DESIGN.md",
        "references/composition-grammar.md",
        "references/attribution.md",
        "references/narration-style.md",
        "references/storyline.md",
        "references/yomi.md",
        "scripts/pipeline.py",
        "scripts/preflight.py",
        "scripts/isolation_guard.py",
        "scripts/render_hyperframes.mjs",
        "scripts/lint_composition.mjs",
        "scripts/build.py",
        "scripts/finish.py",
        "scripts/diff_reel.py",
        "scripts/handoff.py",
        "scripts/review_server.py",
    ],
)
def test_video_studio_managed_payload_preserves_entrypoints(relative):
    assert (SKILL / relative).is_file()


def test_retired_conference_video_is_removed_from_source_and_listed_in_chezmoiremove():
    assert not (ROOT / "home/dot_agents/skills/conference-video").exists()
    remove_lines = [
        line.strip()
        for line in (ROOT / "home/.chezmoiremove").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert ".agents/skills/conference-video" in remove_lines
    ignore_lines = [
        line.strip()
        for line in (ROOT / "home/.chezmoiignore.tmpl").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any(line.startswith(".agents/skills/conference-video") for line in ignore_lines)
