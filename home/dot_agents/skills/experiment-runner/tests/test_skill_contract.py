"""Contract checks for experiment-runner skill files, links, and evals."""

from __future__ import annotations

import json
import re
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]


def test_skill_links_and_scripts_exist():
    skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "name: experiment-runner" in skill_md
    for rel in re.findall(r"\]\((references/[^)#]+)", skill_md):
        assert (SKILL_DIR / rel).is_file(), f"Missing referenced file: {rel}"
    for script_name in ("exp.py", "away_guard.py"):
        assert (SKILL_DIR / "scripts" / script_name).is_file()
        assert script_name in skill_md


def test_reference_cross_links_exist():
    refs_dir = SKILL_DIR / "references"
    for md in sorted(refs_dir.glob("*.md")):
        body = md.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([a-z0-9-]+\.md)(?:#[^)]+)?\)", body):
            assert (refs_dir / target).is_file(), f"{md.name} links to missing {target}"


def test_evals_and_trigger_evals_are_valid():
    evals = json.loads((SKILL_DIR / "evals" / "evals.json").read_text(encoding="utf-8"))
    assert evals["skill_name"] == "experiment-runner"
    assert len(evals["evals"]) >= 4

    triggers = json.loads((SKILL_DIR / "evals" / "trigger-evals.json").read_text(encoding="utf-8"))
    assert any(item["should_trigger"] is True for item in triggers)
    assert any(item["should_trigger"] is False for item in triggers)
