import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts/build_typst_deck.py"
RENDER = ROOT / "scripts/render_typst_deck.py"
PAGE_SIZES = {"16:9": (841.89, 473.56), "4:3": (793.70, 595.28)}
THEMES = ("formal", "casual", "technical")
PLAIN_TEXT = '字面: #read("例.typ") [角括弧] $x$ *太字* _強調_ @参照 <印> `raw` \\path'


def sample_deck(theme="formal", aspect="16:9"):
    return {
        "meta": {"title": "和文組版", "language": "ja", "theme": theme, "aspect_ratio": aspect,
                 "subtitle": "サブタイトル", "author": "研究班", "date": "2026-12-03"},
        "slides": [
            {"id": "result", "title": "計測結果を比較する", "section": "観測", "blocks": [
                {"type": "paragraph", "text": "和文ABCの所要時間は 0.33 s。"},
                {"type": "math", "body": 'sum_(i=1)^n i = frac(n(n+1), 2), "日本語数式"',
                 "label": "eq-sum", "caption": "式 1　総和"},
                {"type": "table", "headers": ["区分", "時間（秒）"], "rows": [["基準", 1.25], ["実測", 0.33]],
                 "numeric_columns": [1], "highlight_row": 1, "caption": "表 1　計測時間"},
            ]},
            {"id": "method", "title": "計算手順を確認する", "section": "手順", "blocks": [
                {"type": "bullets", "items": ["直接比較する", "丸めない"]},
                {"type": "two_column", "left": [{"type": "kpi", "label": "所要時間", "value": "0.33 s"}],
                 "right": [{"type": "code", "lang": "python", "body": "value = 0.33\nprint(value)"}]},
                {"type": "theorem", "kind": "定理", "title": "加法性", "body": "部分和を加える。"},
            ]},
        ],
    }


class TypstDeckTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.source = self.work / "deck.json"
        self.typ = self.work / "deck.typ"
        self.out = self.work / "rendered"
        self.cache = os.environ.get("TYPST_PACKAGE_CACHE_PATH", str(ROOT.parents[1] / ".tmp/typst-cache"))

    def run_cli(self, script, *args):
        return subprocess.run([sys.executable, str(script), *map(str, args)],
                              cwd=self.work, env={**os.environ, "TYPST_PACKAGE_CACHE_PATH": self.cache},
                              capture_output=True, text=True, check=False)

    def build(self, data, *, target=None):
        self.source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return self.run_cli(BUILD, self.source, "--output", target or self.typ)

    def render(self, *flags):
        return self.run_cli(RENDER, self.typ, "--out-dir", self.out, *flags, "--json")

    def read_report(self, result):
        report = json.loads(result.stdout)
        self.assertEqual(report, json.loads((self.out / "report.json").read_text(encoding="utf-8")))
        return report


class BuildTypstDeckTest(TypstDeckTestCase):
    def test_build_typst_deck_embeds_template_tokens_and_all_block_types(self):
        data = sample_deck("technical", "4:3")
        data["slides"][1].update(tabs=["全体", "詳細"], active_tab=1)
        result = self.build(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.typ.read_text(encoding="utf-8")
        for part in ('@preview/touying:0.8.0', '@preview/cjk-spacer:0.2.1',
                     'config-common(breakable: false, clip: false, detect-overflow: auto)',
                     '"4-3"', '"全体"', '"詳細"', '"サブタイトル"', '"研究班"', '"2026-12-03"',
                     '"0.33\u00a0s"', '"eq-sum"', '"式 1　総和"', '"表 1　計測時間"',
                     '"直接比較する"', '"部分和を加える。"', 'value = 0.33\\nprint(value)'):
            with self.subTest(part=part):
                self.assertIn(part, source)
        theme = json.loads((ROOT / "assets/themes.json").read_text(encoding="utf-8"))["themes"]["technical"]
        for token, color in theme.items():
            if color.startswith("#"):
                self.assertIn(f'{token}: rgb("{color}")', source)
        self.assertNotRegex(source, r'#(?:import|include)\s+"(?!@preview/)')

    def test_build_typst_deck_quotes_literal_text_and_leaves_math_body_as_math(self):
        data = sample_deck()
        data["slides"][0]["blocks"][0]["text"] = PLAIN_TEXT
        result = self.build(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.typ.read_text(encoding="utf-8")
        self.assertIn(f'text({json.dumps(PLAIN_TEXT, ensure_ascii=False)})', source)
        self.assertIn('sum_(i=1)^n i = frac(n(n+1), 2)', source)

    def test_build_typst_deck_rejects_unknown_theme_ratio_and_empty_titles(self):
        for group, key, value in (("meta", "theme", "retro"), ("meta", "aspect_ratio", "21:9"),
                                  ("meta", "title", ""), ("slide", "title", "  ")):
            with self.subTest(group=group, key=key):
                data = sample_deck()
                (data["meta"] if group == "meta" else data["slides"][0])[key] = value
                self.assert_rejected(data, key)

    def test_build_typst_deck_rejects_malformed_blocks_and_tab_indices(self):
        for block in ({"type": "raw_typst"}, {"type": "bullets", "items": "not an array"},
                      {"type": "table", "headers": ["区分"], "rows": [["余分", 2]]},
                      {"type": "table", "headers": ["区分"], "rows": [["測定"]], "highlight_row": True},
                      {"type": "two_column", "left": [], "right": [{}]}):
            with self.subTest(block=block):
                data = sample_deck()
                data["slides"][0]["blocks"] = [block]
                self.assert_rejected(data, "/slides/0/blocks/0")
        data = sample_deck("technical")
        data["slides"][0].update(tabs=["観測"], active_tab=1)
        self.assert_rejected(data, "active_tab")
        for bad_slide, expected in (
            ({"id": "c1", "kind": "unknown", "title": "表紙"}, "/slides/0/kind"),
            ({"id": "c2", "kind": "title", "title": "表紙", "blocks": []}, "/slides/0/blocks"),
            ({"id": "c3", "kind": "title", "title": "表紙", "meta_items": "not-a-list"}, "/slides/0/meta_items"),
        ):
            with self.subTest(expected=expected):
                bad = sample_deck()
                bad["slides"] = [bad_slide]
                self.assert_rejected(bad, expected)

    def test_build_typst_deck_rejects_file_access_and_code_in_math(self):
        for expression in ('x + #read("file")', '#include "other.typ"', '#import "other.typ": *',
                           'std.read("file")', 'x_std.read("file")', 'x-std.read("file")',
                           'image("file.png")', '1 + #eval("1")', 'x $ #pagebreak() $ y',
                           'x /* " */ + std.read("file")', r'"\u{1f9ea}"',
                           '`"` #read("x.txt") `"`', '`"` #read("f") `"`', '`x`',
                           '½read("f")', 'x²std.read("f")', 'x1read("f")', 'raw("a", theme: "x")'):
            with self.subTest(expression=expression):
                data = sample_deck()
                data["slides"][0]["blocks"][1]["body"] = expression
                self.assert_rejected(data, "/slides/0/blocks/1/body")

    def test_build_typst_deck_rejects_emoji_before_writing(self):
        for text in ("🧪 実験", "⚠ 注意", "1️⃣", "日本🇯🇵"):
            with self.subTest(text=text):
                data = sample_deck()
                data["slides"][0]["blocks"][0]["text"] = text
                self.assert_rejected(data, "emoji")
        data = sample_deck()
        data["slides"][0]["title"] = "© 資料 ↔ 比較"
        result = self.build(data)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_build_typst_deck_refuses_to_overwrite_existing_file(self):
        self.typ.write_text("keep", encoding="utf-8")
        result = self.build(sample_deck())
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.typ.read_text(encoding="utf-8"), "keep")

    def assert_rejected(self, data, error):
        result = self.build(data)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(error, result.stderr)
        self.assertFalse(self.typ.exists())


class RenderTypstDeckPreflightTest(TypstDeckTestCase):
    def test_render_typst_deck_refuses_nonempty_output_directory(self):
        self.out.mkdir()
        existing = self.out / "report.json"
        existing.write_text("keep", encoding="utf-8")
        self.typ.write_text("Content", encoding="utf-8")
        result = self.render()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("empty", result.stdout + result.stderr)
        self.assertEqual(existing.read_text(encoding="utf-8"), "keep")
        self.assertEqual(list(self.out.iterdir()), [existing])

    def test_render_typst_deck_rejects_unsupported_typst_package_version(self):
        fake_pkg = self.work / "fake_site"
        fake_pkg.mkdir()
        (fake_pkg / "typst.py").write_text('__version__ = "0.14.0"\n', encoding="utf-8")
        self.typ.write_text("Content", encoding="utf-8")
        env = {**os.environ, "TYPST_PACKAGE_CACHE_PATH": self.cache, "PYTHONPATH": str(fake_pkg)}
        result = subprocess.run([sys.executable, str(RENDER), str(self.typ), "--out-dir", str(self.out), "--json"],
                                cwd=self.work, env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.read_report(result)
        self.assertEqual([failure["code"] for failure in report["failures"]], ["runtime"])
        self.assertIn("0.14.0", report["failures"][0]["message"])


@unittest.skipUnless(importlib.util.find_spec("typst"), "requires pinned typst Python package (see mode-typst.md)")
class RenderTypstDeckTest(TypstDeckTestCase):
    def test_render_typst_deck_all_themes_and_ratios_have_warning_free_vector_pdf_and_png(self):
        for theme in THEMES:
            for aspect, (width, height) in PAGE_SIZES.items():
                with self.subTest(theme=theme, aspect=aspect):
                    name = f"{theme}-{aspect.replace(':', '-')}"
                    self.typ = self.work / f"{name}.typ"
                    self.out = self.work / name
                    data = sample_deck(theme, aspect)
                    if theme == "technical":
                        data["slides"][1].update(tabs=["全体", "詳細"], active_tab=1)
                    build = self.build(data)
                    self.assertEqual(build.returncode, 0, build.stderr)
                    result = self.render()
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    report = self.read_report(result)
                    self.assertTrue(report["ok"])
                    self.assertEqual(report["failures"], [])
                    self.assertEqual(report["pages"], 2)
                    self.assertEqual(report["png_count"], 2)
                    self.assertTrue(report["vector_text"])
                    for measured_width, measured_height in report["page_sizes_pt"]:
                        self.assertAlmostEqual(measured_width, width, delta=1)
                        self.assertAlmostEqual(measured_height, height, delta=1)
                    for index in (1, 2):
                        png = self.out / f"slide-{index:02}.png"
                        header = png.read_bytes()[:24]
                        self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
                        for actual, expected in zip((int.from_bytes(header[16:20], "big"),
                                                     int.from_bytes(header[20:24], "big")), (width * 2, height * 2)):
                            self.assertAlmostEqual(actual, expected, delta=1)
                    document = subprocess.check_output(["pdftotext", str(self.out / "deck.pdf"), "-"], text=True)
                    for text in ("計測結果を比較する", "日本語数式", "計測時間", "部分和を加える。", "print(value)"):
                        self.assertIn(text, document)
                    if theme == "technical":
                        self.assertIn("詳細", document)

    def test_render_typst_deck_renders_dedicated_title_slide_without_warnings(self):
        for theme in THEMES:
            with self.subTest(theme=theme):
                self.typ = self.work / f"title-{theme}.typ"
                self.out = self.work / f"out-title-{theme}"
                data = sample_deck(theme, "16:9")
                cover = {"id": "cover", "kind": "title", "title": "コーディングエージェントのハーネス論"}
                if theme != "formal":
                    cover.update(eyebrow="技術発表", subtitle="公開一次研究と実践知見から導く 3 層分離",
                                 meta_items=["公開資料 × 実運用", "2026-12-04"])
                data["slides"].insert(0, cover)
                built = self.build(data)
                self.assertEqual(built.returncode, 0, built.stderr)
                result = self.render()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = self.read_report(result)
                self.assertTrue(report["ok"])
                self.assertEqual(report["pages"], 3)
                self.assertEqual(report["failures"], [])
                if theme == "formal":
                    pdf_text = subprocess.check_output(["pdftotext", str(self.out / "deck.pdf"), "-"], text=True)
                    pages = pdf_text.split("\x0c")
                    self.assertNotIn("1/3", pages[0].replace(" ", ""))
                    self.assertIn("2/3", pages[1].replace(" ", ""))
                    self.assertIn("3/3", pages[2].replace(" ", ""))

    def test_render_typst_deck_extracts_markup_characters_as_text(self):
        data = sample_deck()
        data["slides"] = [{"id": "literal", "title": "字面", "blocks": [{"type": "paragraph", "text": PLAIN_TEXT}]}]
        built = self.build(data)
        self.assertEqual(built.returncode, 0, built.stderr)
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        document = subprocess.check_output(["pdftotext", str(self.out / "deck.pdf"), "-"], text=True)
        self.assertIn(PLAIN_TEXT, " ".join(document.split()))

    def test_render_typst_deck_fails_overflow_without_splitting_the_slide(self):
        data = sample_deck()
        data["slides"] = [{"id": "overfull", "title": "過密なスライド", "blocks": [
            {"type": "paragraph", "text": "密度を検査する本文が段落の中で折り返す。" * 80}
        ]}]
        built = self.build(data)
        self.assertEqual(built.returncode, 0, built.stderr)
        result = self.render()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.read_report(result)
        self.assertFalse(report["ok"])
        self.assertEqual(report["pages"], 1)
        self.assertEqual(report["png_count"], 1)
        self.assertEqual([failure["code"] for failure in report["failures"]], ["overflow"])
        self.assertIn("[touying] detecting slide content overflow", report["failures"][0]["message"])
        self.assertTrue((self.out / "deck.pdf").is_file())
        self.assertTrue((self.out / "slide-01.png").is_file())

    def test_render_typst_deck_rejects_code_wider_than_its_column(self):
        data = sample_deck("technical")
        data["slides"][1]["blocks"][1]["left"] = [{"type": "code", "body": "x" * 140}]
        built = self.build(data)
        self.assertEqual(built.returncode, 0, built.stderr)
        result = self.render()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.read_report(result)
        self.assertEqual([failure["code"] for failure in report["failures"]], ["compile-error"])
        self.assertIn("Code line exceeds available width", report["failures"][0]["message"])

    def test_render_typst_deck_reports_compiler_error_and_general_warning(self):
        for name, source, code in (("error", "#undefined-variable", "compile-error"),
                                   ("warning", '#set text(font: "Nonexistent")\nHello', "compile-warning")):
            with self.subTest(name=name):
                self.out = self.work / name
                self.typ.write_text(source, encoding="utf-8")
                result = self.render("--skip-pdf")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                report = self.read_report(result)
                self.assertEqual([failure["code"] for failure in report["failures"]], [code])
                self.assertFalse((self.out / "deck.pdf").exists())

    def test_render_typst_deck_skip_pdf_still_renders_png_at_requested_ppi(self):
        built = self.build(sample_deck())
        self.assertEqual(built.returncode, 0, built.stderr)
        result = self.render("--skip-pdf", "--ppi", 72)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.read_report(result)
        self.assertEqual(report["failures"], [])
        self.assertEqual(report["png_count"], 2)
        self.assertFalse((self.out / "deck.pdf").exists())
        self.assertAlmostEqual(int.from_bytes((self.out / "slide-01.png").read_bytes()[16:20], "big"), 841.89, delta=1)

    def test_build_and_render_typst_open_blocks_and_compact_table_from_integrated_source(self):
        data = sample_deck("technical")
        entries = [{"title": "基準", "items": ["同じ窓口で測った"]},
                   {"title": "観測", "items": ["午後の方が短かった"], "highlight": True}]
        block_types = [
            {"type": "compare", "columns": entries, "caption": "同じ条件で比較"},
            {"type": "flow", "steps": [{**entries[0], "step": "準備"}, entries[1]]},
            {"type": "stat_hero", "stats": [{"value": "12 分", "label": "午後 6 回の中央値", "highlight": True}],
             "summary": "実測を使う。"},
            {"type": "table", "headers": ["回数", "時刻"], "rows": [[i, i * 2] for i in range(6)]},
            {"type": "two_column", "boxless": True,
             "left": [{"type": "kpi", "label": "平均値", "value": 12}],
             "right": [{"type": "paragraph", "text": "同じ場所"}]},
        ]
        data["slides"] = [{"id": f"open-{i}", "title": "測定結果", "role": "evidence", "claim": "観測",
                          "pptx_overrides": {"title": "PPTX 専用"}, "notes": "話者用", "blocks": [block]}
                         for i, block in enumerate(block_types)]
        result = self.build(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        source = self.typ.read_text(encoding="utf-8")
        self.assertIn('text("02")', source)
        self.assertIn('boxless: true', source)
        self.assertNotIn('PPTX 専用', source)
        self.assertNotIn('話者用', source)
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        report = self.read_report(result)
        self.assertEqual(report['failures'], [])
        self.assertEqual(report['pages'], 5)
        self.assertTrue(report['vector_text'])

    def test_build_and_render_typst_bar_chart_and_svg_blocks(self):
        data = sample_deck("formal")
        data["slides"] = [{
            "id": "visuals",
            "title": "グラフと SVG 構造図をベクター描画できる",
            "section": "図解",
            "blocks": [
                {
                    "type": "bar_chart",
                    "label": "図 1　コスト倍率",
                    "unit": "x",
                    "items": [
                        {"label": "最小核", "value": 1.0, "highlight": True},
                        {"label": "標準", "value": 2.4},
                    ],
                },
                {
                    "type": "svg",
                    "label": "図 2　テーマ色自動解決 SVG",
                    "svg": '<svg viewBox="0 0 320 60" xmlns="http://www.w3.org/2000/svg" font-family="inherit">'
                           '<rect x="4" y="4" width="120" height="52" rx="6" fill="var(--mainSoft)" stroke="var(--main)"/>'
                           '<text x="64" y="36" text-anchor="middle" fill="var(--main)" font-size="16">核</text></svg>',
                },
            ],
        }]
        built = self.build(data)
        self.assertEqual(built.returncode, 0, built.stderr)
        typ_src = self.typ.read_text(encoding="utf-8")
        self.assertIn("#234B7A", typ_src)
        self.assertNotIn("var(--main)", typ_src)
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.read_report(result)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["pages"], 1)

        bad = sample_deck("formal")
        bad["slides"] = [{
            "id": "bad-svg",
            "title": "危険な SVG は拒否する",
            "blocks": [{"type": "svg", "svg": '<svg viewBox="0 0 10 10"><script>alert(1)</script></svg>'}],
        }]
        bad_built = self.build(bad)
        self.assertNotEqual(bad_built.returncode, 0)
        self.assertIn("disallowed SVG element", bad_built.stderr)

    def test_build_typst_deck_caption_paragraph_and_unknown_role(self):
        data = sample_deck("formal")
        data["slides"] = [{
            "id": "cap",
            "title": "出典キャプション",
            "blocks": [{"type": "paragraph", "role": "caption", "text": "出典: テスト"}],
        }]
        built = self.build(data)
        self.assertEqual(built.returncode, 0, built.stderr)
        self.assertIn('#studio-caption(studio-tokens, text("出典: テスト"))', self.typ.read_text(encoding="utf-8"))

        bad = sample_deck("formal")
        bad["slides"] = [{
            "id": "bad-cap",
            "title": "不正ロール",
            "blocks": [{"type": "paragraph", "role": "unknown", "text": "出典"}],
        }]
        self.assertEqual(self.build(bad).returncode, 1)

    def test_typst_template_fails_clearly_if_no_body_font_has_regular_and_bold(self):
        import typst

        built = self.build(sample_deck())
        self.assertEqual(built.returncode, 0, built.stderr)
        compiler = typst.Compiler(self.typ, package_cache_path=self.cache,
                                  sys_inputs={"slide-studio-regular-bold": "unrelated font"})
        with self.assertRaisesRegex(typst.TypstError, "Install Regular and Bold weights"):
            compiler.compile_with_warnings()

    def test_render_typst_deck_checks_pdf_against_the_generated_page_contract(self):
        self.typ.write_text('// slide-studio: 16-9 2\n#set page(paper: "presentation-4-3")\nContent', encoding="utf-8")
        result = self.render()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.read_report(result)
        self.assertEqual({failure["code"] for failure in report["failures"]}, {"pdf-pages", "pdf-size", "png-count"})

    def test_render_typst_deck_rejects_wrong_pdf_dimensions_and_missing_vector_text(self):
        self.typ.write_text("#rect(width: 50pt, height: 50pt)", encoding="utf-8")
        result = self.render()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.read_report(result)
        self.assertEqual({failure["code"] for failure in report["failures"]}, {"pdf-size", "pdf-text"})
