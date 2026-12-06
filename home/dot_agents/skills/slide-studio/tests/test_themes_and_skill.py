import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "validate_themes.py"


def load_validator():
    spec = importlib.util.spec_from_file_location("validate_themes", SCRIPT)
    validator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(validator)
    return validator


class ThemesAndSkillTest(unittest.TestCase):
    def test_validate_themes_and_check_skill_cli(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--check-skill"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("3 themes", result.stdout)

    def test_validate_themes_wcag_math_and_broken_pairs(self):
        validator = load_validator()
        self.assertAlmostEqual(validator.contrast_ratio("#FFFFFF", "#000000"), 21)
        self.assertAlmostEqual(validator.contrast_ratio("#64748B", "#FFFFFF"), 4.7588, places=4)
        data = json.loads((ROOT / "assets/themes.json").read_text(encoding="utf-8"))
        self.assertEqual(validator.validate_themes(data), [])
        self.assertEqual(set(data["themes"]), {"formal", "casual", "technical"})
        expected_spec = {
            "formal": {"base": "#FFFFFF", "surface": "#F8FAFC", "ink": "#1E293B", "main": "#234B7A", "mainSoft": "#F1F5FA", "accent": "#A85314", "accentFill": "#D1742A"},
            "casual": {"base": "#FFFFFF", "surface": "#F6F9FC", "ink": "#1F2D3D", "main": "#2F6FA1", "mainSoft": "#EEF4FA", "accent": "#A6521B", "accentFill": "#D47A3E", "accentSoft": "#FCF7F2"},
            "technical": {"base": "#FFFFFF", "surface": "#F8FAFC", "ink": "#1F2328", "main": "#2A4B6C", "mainSoft": "#F2F6FA", "accent": "#A85314", "accentFill": "#C86A22", "accentSoft": "#FBF6F1"},
        }
        for name, spec_tokens in expected_spec.items():
            for token, color in spec_tokens.items():
                self.assertEqual(data["themes"][name][token], color, f"{name}.{token}")
        for name, changes in {
            "insufficient-muted": {"muted": "#888888"},
            "insufficient-muted-on-mainSoft": {"muted": "#64748B"},
            "insufficient-badge": {"badgeBackground": "accentFill"},
            "insufficient-accent": {"accent": "#B86026"},
            "insufficient-accent-on-accentSoft": {"accent": "#B55E25", "mainSoft": "#FFFFFF"},
            "insufficient-accent-on-mainSoft": {"accent": "#B55E25", "accentSoft": "#FFFFFF"},
            "invalid-radius": {"radius": "3em"},
        }.items():
            with self.subTest(name=name):
                broken = copy.deepcopy(data)
                broken["themes"]["casual"].update(changes)
                self.assertTrue(validator.validate_themes(broken))
        del data["roles"]["accent"]
        del data["themes"]["technical"]
        self.assertTrue(validator.validate_themes(data))

    def test_check_skill_fails_long_skill_links_and_css(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            path = Path(directory)
            (path / "SKILL.md").write_text("# Skill\n" * 501 + "[missing](references/not-there.md)\n", encoding="utf-8")
            (path / "assets/html").mkdir(parents=True)
            (path / "assets/html/slide-base.css").write_text(
                ".slide { BoX-ShaDow: 0 0 black; background: radial-gradient(white, pink); filter: blur(1px); }"
                ".overlay { -webkit-backdrop-filter: blur(1px); }",
                encoding="utf-8",
            )
            errors = " ".join(load_validator().check_skill(path))
        for part in ("500", "references/not-there.md", "box-shadow", "radial-gradient", "filter", "backdrop-filter"):
            self.assertIn(part, errors)
