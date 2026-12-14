import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate_plan.py"


def plan():
    return {
        "meta": {"title": "容量計画", "audience": "運用チーム", "objective": "増設を判断する",
                 "language": "ja", "mode": "html", "theme": "technical", "aspect_ratio": "16:9"},
        "slides": [{"id": "capacity", "role": "evidence", "title": "容量の実績",
                    "claim": "空き容量は今月も減っています", "evidence": ["月次計測"],
                    "visual": {"type": "none"}, "layout": "bullets", "speaker_goal": "実績を示す"}],
    }


class ValidatePlanTest(unittest.TestCase):
    def run_plan(self, data, *flags):
        with tempfile.TemporaryDirectory(dir=SCRIPT.parents[1] / "tests") as root:
            path = Path(root) / "deck-plan.json"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return subprocess.run([sys.executable, str(SCRIPT), str(path), *flags],
                                  capture_output=True, text=True, check=False)

    def assert_errors(self, data, *paths):
        result = self.run_plan(data, "--json")
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["valid"])
        for path in paths:
            self.assertTrue(any(error.startswith(path + " ") for error in report["errors"]), report)

    def test_validate_plan_all_modes_accept_visual_none_and_optional_timing(self):
        for mode in ("html", "typst", "pptx"):
            with self.subTest(mode=mode):
                data = plan()
                data["meta"]["mode"] = mode
                result = self.run_plan(data, "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout), {"valid": True, "errors": []})

    def test_validate_plan_rejects_bad_meta_and_overlong_headings(self):
        data = plan()
        data["meta"].update(audience=None, mode="pdf", theme="retro", aspect_ratio="3:2", duration_minutes=True)
        data["slides"][0].update(title="題" * 101, claim="主" * 221, timing_seconds=0)
        self.assert_errors(data, "/meta/audience", "/meta/mode", "/meta/theme", "/meta/aspect_ratio",
                           "/meta/duration_minutes", "/slides/0/title", "/slides/0/claim",
                           "/slides/0/timing_seconds")

    def test_validate_plan_rejects_duplicate_ids_and_three_identical_layouts(self):
        data = plan()
        slide = data["slides"][0]
        data["slides"] += [{**slide, "timing_seconds": 20}, {**slide, "id": "close", "evidence": [None]}]
        self.assert_errors(data, "/slides/1/id", "/slides/2/layout", "/slides/2/evidence")

    def test_validate_plan_rejects_three_diagrams_with_distinct_layouts(self):
        data = plan()
        original = data["slides"][0]
        diagrams = [{**original, "id": f"diagram-{i}", "layout": f"diagram-layout-{i}",
                     "visual": {"type": "diagram", "purpose": "位置関係を示す"}} for i in range(3)]
        data["slides"] = diagrams
        result = self.run_plan(data, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["warnings"],
                         ["/slides/2/visual/type repeats visual signature 'diagram' for three consecutive slides"])
        strict = self.run_plan(data, "--json", "--strict")
        self.assertEqual(strict.returncode, 1, strict.stderr)
        self.assertEqual(json.loads(strict.stdout)["errors"],
                         ["/slides/2/visual/type repeats visual signature 'diagram' for three consecutive slides"])
        data["slides"] = [*diagrams[:2], {**original, "layout": "compare"}, diagrams[2]]
        result = self.run_plan(data, "--json", "--strict")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"valid": True, "errors": []})

    def test_validate_plan_integrated_source_checks_visual_signature(self):
        data = plan()
        original = data["slides"][0]
        del original["claim"]
        original["title"] = "作業ツリーを観測する"
        original["blocks"] = [{"type": "stat_hero", "stats": [{"value": 4, "label": "全 5 件中"}]}]
        result = self.run_plan(data, "--json", "--strict")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"valid": True, "errors": []})
        data["slides"] = [{**original, "id": str(i), "layout": str(i)} for i in range(3)]
        result = self.run_plan(data, "--json", "--strict")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("repeats visual signature 'stat_hero'", json.loads(result.stdout)["errors"][0])

    def test_validate_plan_rejects_missing_slide_fields(self):
        data = plan()
        data["slides"] = [{}]
        self.assert_errors(data, *(f"/slides/0/{field}" for field in
                                   ("id", "role", "title", "claim", "evidence", "visual", "layout", "speaker_goal")))

    def test_validate_plan_rejects_non_object_plan(self):
        self.assert_errors([], "/")

    def test_validate_plan_rejects_empty_evidence_for_evidence_and_decision_roles(self):
        for role in ("evidence", "decision"):
            with self.subTest(role=role):
                data = plan()
                data["slides"][0].update(role=role, evidence=[])
                self.assert_errors(data, "/slides/0/evidence")
