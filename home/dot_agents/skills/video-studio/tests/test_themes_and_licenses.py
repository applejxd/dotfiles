"""AC-32/33: local, seekable style packs and an OSI-only dependency lock."""

import json
from pathlib import Path
import subprocess
import unittest

SKILL = Path(__file__).resolve().parents[1]
STYLES = SKILL / "assets/styles"
THEMES = {"editorial-paper", "blueprint", "swiss-signal", "studio-light", "obsidian-cinema"}


def luminance(color):
    rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return sum(
        w * (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
        for w, c in zip((0.2126, 0.7152, 0.0722), rgb)
    )


class ThemesAndLicensesTests(unittest.TestCase):
    def test_theme_manifest_and_four_file_packs(self):
        manifest = json.loads((STYLES / "themes.json").read_text())
        self.assertEqual(manifest["default_theme"], "editorial-paper")
        self.assertEqual(set(manifest["themes"]), THEMES)
        for name, theme in manifest["themes"].items():
            with self.subTest(theme=name):
                self.assertEqual(name, theme["id"])
                self.assertTrue(theme["name"])
                self.assertIs(theme["opt_in_only"], name == "obsidian-cinema")
                self.assertIn(theme["polarity"], {"light", "mid", "dark"})
                self.assertIn(theme["sound_preset"], {"light", "dark"})
                self.assertIsInstance(theme["allow_glow"], bool)
                if name in {"editorial-paper", "swiss-signal", "studio-light"}:
                    self.assertFalse(theme["allow_glow"])
                for key in ("typography", "motion", "banned"):
                    self.assertTrue(theme[key])
                self.assertTrue({"bg", "ink", "muted", "accent1", "accent2", "grid", "axis"} <= theme["palette"].keys())
                folder = STYLES / name
                self.assertEqual({p.name for p in folder.iterdir()}, {"DESIGN.md", "tokens.css", "motion.js", "stage.html"})
                design = (folder / "DESIGN.md").read_text()
                self.assertLessEqual(len(design.splitlines()), 80)
                css = (folder / "tokens.css").read_text()
                self.assertIn(":root", css)
                for token, color in theme["palette"].items():
                    self.assertRegex(color, r"^#[0-9A-F]{6}$")
                    self.assertRegex(css, rf"--{token}:\s*{color}\s*;")
                    self.assertIn(color, design)
                lo, hi = sorted(luminance(theme["palette"][k]) for k in ("bg", "ink"))
                self.assertGreaterEqual((hi + 0.05) / (lo + 0.05), 4.5)
                stage = (folder / "stage.html").read_text()
                self.assertNotRegex(stage, r"(?i)gsap|https?://|[\"']\s*//")
                for snippet in ('data-no-timeline', 'data-width="1920"', 'data-height="1080"', 'data-fps="30"', 'hf-seek'):
                    self.assertIn(snippet, stage)
        paper = manifest["themes"]["editorial-paper"]["palette"]
        self.assertEqual([paper[k] for k in ("bg", "ink", "accent1", "accent2")],
                         ["#F4F1EA", "#14161F", "#1D4ED8", "#D9381E"])
        # One Voice: all 5 themes share the same OFL sans-serif typography and stage floor
        typos = [theme["typography"] for theme in manifest["themes"].values()]
        self.assertEqual(len({json.dumps(t, sort_keys=True) for t in typos}), 1)
        t0 = typos[0]
        self.assertIn("Lato", t0["family"])
        self.assertIn("Noto Sans CJK JP", t0["family"])
        self.assertGreaterEqual(t0["hero_px"], 64)
        self.assertGreaterEqual(t0["label_px"], 40)
        self.assertLessEqual(t0["weight_hero"], 600)
        self.assertLessEqual(t0["weight_label"], 600)
        self.assertGreaterEqual(t0["caption_top_px"], 880)
        self.assertTrue(440 <= t0["stage_center_calm_px"] <= 510)
        self.assertLessEqual(t0["stage_bottom_math_px"], 700)
        for name in THEMES:
            css = (STYLES / name / "tokens.css").read_text()
            self.assertNotIn("--stage-bottom:", css, f"{name}/tokens.css still defines legacy --stage-bottom")
            for tok in ("--font-voice:", "--t-hero:", "--t-label:", "--caption-top:", "--stage-center-calm:", "--stage-bottom-math:"):
                self.assertIn(tok, css, f"{name}/tokens.css missing {tok}")
            self.assertIn(f"--t-hero: {t0['hero_px']}px;", css)
            self.assertIn(f"--caption-top: {t0['caption_top_px']}px;", css)
            self.assertIn(f"--stage-center-calm: {t0['stage_center_calm_px']}px;", css)
            self.assertIn(f"--stage-bottom-math: {t0['stage_bottom_math_px']}px;", css)

    def test_node_manifest_and_lock_have_no_gsap(self):
        for name in ("package.json", "package-lock.json"):
            text = (SKILL / name).read_text()
            self.assertNotIn("gsap", text.lower(), name)
        pkg = json.loads((SKILL / "package.json").read_text())
        lock = json.loads((SKILL / "package-lock.json").read_text())
        self.assertEqual(pkg["name"], "video-studio")
        self.assertEqual(lock["name"], pkg["name"])
        self.assertEqual(lock["packages"][""]["name"], pkg["name"])
        self.assertEqual(pkg["type"], "module")
        self.assertIs(pkg["private"], True)
        self.assertEqual(set(pkg["dependencies"]), {"hyperframes", "playwright-core", "katex", "animejs", "three"})
        self.assertEqual(pkg["dependencies"], lock["packages"][""]["dependencies"])
        self.assertEqual(pkg["dependencies"]["hyperframes"], "^0.10.40")

    def test_theme_runtime_selects_and_seeks_deterministically(self):
        result = subprocess.run(["node", "--input-type=module", "-e", """
            import assert from 'node:assert/strict';
            import { readFileSync } from 'node:fs';
            import { computeFrameFromSamples, findActiveBeat, interpolateCamera,
                     resolveTheme } from './assets/styles/theme-runtime.js';
            const manifest = JSON.parse(readFileSync('assets/styles/themes.json'));
            assert.equal(resolveTheme(manifest).id, 'editorial-paper');
            assert.equal(resolveTheme(manifest, {requestedTheme: 'blueprint'}).id, 'blueprint');
            assert.throws(() => resolveTheme(manifest, {requestedTheme: 'obsidian-cinema'}));
            assert.throws(() => resolveTheme(manifest, {requestedTheme: 'obsidian-cinema', allowDark: 'true'}));
            assert.throws(() => resolveTheme(manifest, {requestedTheme: 'constructor'}));
            assert.equal(resolveTheme(manifest, {requestedTheme: 'obsidian-cinema', allowDark: true}).id,
                         'obsidian-cinema');
            assert.deepEqual([0, 800, 801, 2400, 4000, 48000].map(n => computeFrameFromSamples(n)),
                             [0, 0, 1, 2, 2, 30]);
            const beats = [{start_frame:0, end_frame:7}, {start_frame:7, end_frame:12}];
            assert.equal(findActiveBeat(7, beats), beats[1]);
            assert.equal(findActiveBeat(12, beats), undefined);
            assert.deepEqual(interpolateCamera({x:0, y:0, zoom:1}, {x:20, y:10, zoom:2}, .5),
                             {x:10, y:5, zoom:1.5});
            for (const [id, theme] of Object.entries(manifest.themes)) {
              const { motion } = await import(`./assets/styles/${id}/motion.js`);
              assert.equal(motion.curve, theme.motion);
              assert.equal(motion.ease(0), 0);
              assert.equal(motion.ease(1), 1);
              assert.ok(motion.ease(.5) > 0 && motion.ease(.5) < 1);
            }
        """], cwd=SKILL, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_skill_documents_deanchoring_lookdev_and_primitives(self):
        text = (SKILL / "SKILL.md").read_text()
        self.assertIn("\nname: video-studio\n", text)
        self.assertLessEqual(len(text.splitlines()), 500)
        for keyword in ("脱アンカリング", "3 つの演出コンセプト", "Lookdev", "5〜10 秒",
                        "Hard Floor", "Open Ceiling", "[data-ui-replica]", "primitives.js", "primitives.css"):
            self.assertIn(keyword, text)
        for filename in ("primitives.js", "primitives.css"):
            self.assertTrue((STYLES / filename).is_file())
        css = (STYLES / "primitives.css").read_text()
        for classname in ("shell", "header", "row", "badge", "code"):
            self.assertIn(f".vs-ui-{classname}", css)
        for classname in ("focus-ring", "marker-wipe", "dim"):
            self.assertIn(f".vs-{classname}", css)

    def test_evals_cover_the_video_domains_and_static_slide_boundary(self):
        evals = json.loads((SKILL / "evals/evals.json").read_text())
        self.assertEqual(evals["skill_name"], "video-studio")
        for keyword in ("CVPR", "プロダクトデモ", "コンセプトムービー"):
            self.assertTrue(any(keyword in case["prompt"] for case in evals["evals"]), keyword)
        triggers = json.loads((SKILL / "evals/trigger-evals.json").read_text())
        for keyword, expected in (("プロダクトデモ動画", True), ("コンセプトムービー", True), ("PowerPoint", False)):
            self.assertTrue(any(keyword in c["query"] and c["should_trigger"] is expected for c in triggers), keyword)

    def test_composition_template_and_grammar_name_the_required_constraints(self):
        for p in (SKILL / "assets/SPEC.template.md", SKILL / "references/composition-grammar.md"):
            text = p.read_text()
            for keyword in ("LOOK", "BANNED", "KaTeX", "マッチカット"):
                self.assertIn(keyword, text)


if __name__ == "__main__":
    unittest.main()
