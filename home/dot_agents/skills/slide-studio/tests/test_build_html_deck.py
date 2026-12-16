import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_html_deck.py"


def deck():
    return {
        "meta": {"title": "資料 <テスト>", "language": "ja", "theme": "formal", "aspect_ratio": "4:3"},
        "slides": [{"id": 'one" aria-hidden="true', "title": "機械検査 & PDF", "blocks": [
            {"type": "bullets", "items": ["<script>alert(1)</script>", "所要時間 0.33 s"]},
            {"type": "two_column", "left": [{"type": "kpi", "label": "所要時間", "value": "0.33 s"}],
             "right": [{"type": "table", "headers": ["区分", "量 (件)"], "rows": [["実績", 4]],
                        "numeric_columns": [1], "highlight_row": 0}]},
            {"type": "bar_chart", "label": "月別 (件)", "items": [{"label": "今月", "value": 4},
                                                                   {"label": "先月", "value": 3}]},
        ]}],
    }


class BuildHtmlDeckTest(unittest.TestCase):
    def run_deck(self, data):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            source = Path(directory) / "deck.json"
            source.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            out = source.with_suffix(".html")
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), "--output", str(out)],
                                    capture_output=True, text=True, check=False)
            return result, out.read_text(encoding="utf-8") if out.exists() else None

    def test_build_html_deck_escapes_all_contexts_and_embeds_css_and_controls(self):
        result, html = self.run_deck(deck())
        self.assertEqual(result.returncode, 0, result.stderr)
        for part in ('lang="ja"', '<title>資料 &lt;テスト&gt;</title>', 'data-theme="formal"',
                     'id="one&quot; aria-hidden=&quot;true"', '機械検査 &amp; PDF',
                     '@page { size: 960px 720px; margin: 0; }', '--accent: #A85314;',
                     '&lt;script&gt;alert(1)&lt;/script&gt;', '0.33\u00a0s', 'tabular-nums', '<svg', '<table', 'ArrowRight'):
            self.assertIn(part, html)
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertNotRegex(html, r'<(?:script|link)\b[^>]+(?:src|href)=')

    def test_build_html_deck_rejects_unknown_theme_or_aspect_before_writing(self):
        for key, value in (("theme", "retro"), ("aspect_ratio", "21:9")):
            with self.subTest(key=key):
                data = deck()
                data["meta"][key] = value
                result, html = self.run_deck(data)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(key, result.stderr)
                self.assertIsNone(html)

    def test_build_html_deck_rejects_bad_blocks_before_writing(self):
        for block in ({"type": "raw_html"}, {"type": "bullets", "items": "not an array"},
                      {"type": "table", "headers": ["Name"], "rows": [["one", "extra"]]},
                      {"type": "bar_chart", "label": "Bad", "items": [{"label": "A", "value": -1}]}):
            with self.subTest(block=block):
                data = deck()
                data["slides"][0]["blocks"] = [block]
                result, html = self.run_deck(data)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("/slides/0/blocks/0", result.stderr)
                self.assertIsNone(html)

    def test_build_html_deck_validates_compare_flow_and_stat_hero_entries(self):
        entry = {"title": "小見出し", "items": ["要点"]}
        stat = {"value": 0, "label": "全 10 件を検査"}
        for block, field in (
            ({"type": "compare", "columns": [entry]}, "/columns"),
            ({"type": "compare", "columns": [entry, {**entry, "items": [" "]}]}, "/items/0"),
            ({"type": "compare", "columns": [entry, {**entry, "label": None}]}, "/label"),
            ({"type": "flow", "steps": [entry] * 6}, "/steps"),
            ({"type": "flow", "steps": [entry, {**entry, "step": 2}]}, "/step"),
            ({"type": "flow", "steps": [entry, {**entry, "items": ["one"] * 5}]}, "/items"),
            ({"type": "compare", "columns": [{**entry, "highlight": True}] * 2}, "/columns"),
            ({"type": "stat_hero", "stats": [stat] * 4}, "/stats"),
            ({"type": "stat_hero", "stats": [{**stat, "value": False}]}, "/value"),
            ({"type": "stat_hero", "stats": [{**stat, "label": " "}]}, "/label"),
            ({"type": "stat_hero", "stats": [stat], "summary": "結論", "items": ["要点"]}, "both items and summary"),
            ({"type": "stat_hero", "stats": [{**stat, "highlight": True}] * 2}, "/stats"),
            ({"type": "two_column", "boxless": 1, "left": [], "right": []}, "/boxless"),
        ):
            with self.subTest(block=block):
                data = deck()
                data["slides"][0]["blocks"] = [block]
                result, html = self.run_deck(data)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(field, result.stderr)
                self.assertIsNone(html)

    def test_build_html_deck_enforces_slide_wide_experience_budgets(self):
        left = {"type": "bullets", "items": ["左の項目"] * 4}
        right = {"type": "bullets", "items": ["右の項目"] * 4}
        columns = {"type": "two_column", "left": [left], "right": [right]}
        marks = {"type": "stat_hero", "stats": [{"value": 1, "label": "全件", "highlight": True}]}
        chart = {"type": "bar_chart", "label": "記録", "items": [{"label": "実績", "value": 4, "highlight": True}]}
        para = {"type": "paragraph", "text": "要点"}
        comp_ok = {"type": "compare", "columns": [{"title": "A", "items": ["1"]}, {"title": "B", "items": ["2"]}]}
        flow_ok = {"type": "flow", "steps": [{"title": "1", "items": ["a"]}, {"title": "2", "items": ["b"]}]}
        bad = deck()
        bad["slides"][0]["blocks"] = [marks, {**columns, "left": [chart], "right": [para]}]
        result, html = self.run_deck(bad)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("at most one element per slide", result.stderr)
        self.assertIsNone(html)
        mixed_streak = deck()
        orig0 = mixed_streak["slides"][0]
        mixed_streak["slides"] = [
            {**orig0, "id": "s1", "blocks": [comp_ok]},
            {**orig0, "id": "s2", "blocks": [flow_ok]},
            {**orig0, "id": "s3", "blocks": [comp_ok]},
        ]
        res_mix, _ = self.run_deck(mixed_streak)
        self.assertEqual(res_mix.returncode, 0, res_mix.stderr)
        self.assertIn("Warning: /slides/2/blocks repeats visual signature 'open_columns'", res_mix.stderr)
        data = deck()
        original = data["slides"][0]
        data["slides"] = [{**original, "id": str(i), "blocks": [para] * i + [marks]} for i in range(3)]
        result, html = self.run_deck(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Warning: /slides/2/blocks repeats visual signature 'stat_hero'", result.stderr)
        data["slides"][1] = {"id": "cover", "kind": "title", "title": "扉"}
        data["slides"][2].update(role="agenda", blocks=[columns])
        result, html = self.run_deck(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Warning:", result.stderr)
        self.assertIn('class="stat-hero"', html)

    def test_build_html_deck_renders_optional_section_and_technical_tabs(self):
        casual = deck()
        casual["meta"]["theme"] = "casual"
        casual["slides"][0]["section"] = "Point 1"
        res_c, html_c = self.run_deck(casual)
        self.assertEqual(res_c.returncode, 0, res_c.stderr)
        self.assertIn('<p class="slide-kicker">Point 1</p>', html_c)

        tech = deck()
        tech["meta"]["theme"] = "technical"
        tech["slides"][0]["tabs"] = ["全体構成", "出力方式の比較"]
        tech["slides"][0]["active_tab"] = 1
        res_t, html_t = self.run_deck(tech)
        self.assertEqual(res_t.returncode, 0, res_t.stderr)
        self.assertIn('<div class="slide-tabbar">', html_t)
        self.assertIn('<span class="slide-tab is-active">出力方式の比較</span>', html_t)

    def test_build_html_deck_renders_safe_svg_diagram_and_rejects_unsafe_svg(self):
        data = deck()
        data["slides"][0]["blocks"] = [{
            "type": "svg",
            "label": "図 1　包含関係",
            "svg": '<svg viewBox="0 0 600 200" xmlns="http://www.w3.org/2000/svg">'
                   '<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6">'
                   '<path d="M 0 0 L 10 5 L 0 10 z" fill="var(--main)"/></marker></defs>'
                   '<rect x="10" y="10" width="580" height="180" fill="var(--mainSoft)" stroke="var(--main)"/>'
                   '<line x1="20" y1="80" x2="200" y2="80" stroke="var(--main)" marker-end="url(#a)"/>'
                   '<text x="30" y="50" fill="var(--ink)">ホスト境界</text></svg>',
        }]
        result, html = self.run_deck(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('<figure class="diagram"><figcaption>図 1　包含関係</figcaption><svg', html)
        self.assertIn('marker-end="url(#a)"', html)

        for bad_svg in (
            '<svg viewBox="0 0 100 100"><script>alert(1)</script></svg>',
            '<svg viewBox="0 0 100 100"><rect onclick="alert(1)" width="10" height="10"/></svg>',
            '<svg viewBox="0 0 100 100"><foreignObject><div>hi</div></foreignObject></svg>',
            '<svg viewBox="0 0 100 100"><defs><linearGradient id="g"/></defs></svg>',
            '<svg viewBox="0 0 100 100"><rect width="10" height="10" filter="blur(2px)"/></svg>',
            '<svg viewBox="0 0 100 100"><image href="http://example.com/a.png"/></svg>',
            '<svg viewBox="0 0 1 1"><title><![CDATA[><img src=x onerror=alert(1)>]]></title></svg>',
            '<svg viewBox="0 0 1 1"><?x "><script>alert(1)</script>" ?></svg>',
            '<svg viewBox="0 0 1 1"><!-- comment --><rect width="1" height="1"/></svg>',
            '<svg viewBox="0 0 100 100"><line x1="0" y1="0" x2="10" y2="10" marker-end="url(http://example.com/m#a)"/></svg>',
            '<svg viewBox="0 0 100 100"><rect width="10" height="10" style="background:\\75rl(http://x)"/></svg>',
            '<svg viewBox="0 0 100 100"><rect width="10" height="10" fill="\\75rl(http://x/y#a)"/></svg>',
            '<svg><rect width="10" height="10"/></svg>',
        ):
            with self.subTest(bad_svg=bad_svg):
                bad = deck()
                bad["slides"][0]["blocks"] = [{"type": "svg", "svg": bad_svg}]
                res, out_html = self.run_deck(bad)
                self.assertEqual(res.returncode, 1, res.stderr)
                self.assertIsNone(out_html)

    def test_build_html_deck_renders_dedicated_title_slide_and_rejects_unknown_kind(self):
        data = deck()
        data["meta"]["theme"] = "technical"
        data["slides"].insert(0, {
            "id": "cover",
            "kind": "title",
            "eyebrow": "設計共有",
            "title": "コーディングエージェントのハーネス論",
            "subtitle": "公開一次研究と実践知見から導く 3 層分離",
            "meta_items": ["公開資料 × 実運用", "2026-12-04"],
        })
        result, html = self.run_deck(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('<section class="slide slide-title" id="cover">', html)
        self.assertIn('<h1>コーディングエージェントのハーネス論</h1>', html)
        self.assertIn('<div class="title-meta"><span>公開資料 × 実運用</span><span>2026-12-04</span></div>', html)

        bad = deck()
        bad["slides"][0]["kind"] = "unknown"
        res_bad, html_bad = self.run_deck(bad)
        self.assertEqual(res_bad.returncode, 1, res_bad.stderr)
        self.assertIsNone(html_bad)

        bad_blocks = deck()
        bad_blocks["slides"][0] = {"id": "cover", "kind": "title", "title": "表紙", "blocks": [{"type": "paragraph", "text": "本文"}]}
        res_blocks, html_blocks = self.run_deck(bad_blocks)
        self.assertEqual(res_blocks.returncode, 1, res_blocks.stderr)
        self.assertIsNone(html_blocks)

    def test_build_html_deck_supports_ordered_lists_rejects_manual_markers_and_banned_terms(self):
        data = deck()
        data["meta"]["banned_terms"] = ["Bitwarden", "空の VM"]
        data["slides"] = [
            {
                "id": "ordered-compare",
                "title": "番号付きリストと単一ブロック表示",
                "blocks": [
                    {
                        "type": "compare",
                        "columns": [
                            {"label": "事情", "title": "4 つの制約", "ordered": True, "items": ["ツール再現", "計算資源"]},
                            {"label": "対策", "title": "手元隔離", "items": ["OS サンドボックスで守る"]},
                        ],
                    }
                ],
                "notes": "安全な話者ノート",
            },
            {
                "id": "ordered-bullets",
                "title": "番号付き箇条書き",
                "blocks": [{"type": "bullets", "ordered": True, "items": ["第一歩", "第二歩"]}],
            },
        ]
        result, html = self.run_deck(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('<ol><li>ツール再現</li><li>計算資源</li></ol>', html)
        self.assertIn('<ol><li>第一歩</li><li>第二歩</li></ol>', html)
        self.assertIn('align-content: safe center;', html)

        for bad_item in ("① ツール再現", "1. ツール再現", "(1) ツール再現", "• ツール再現", "- ツール再現"):
            bad = deck()
            bad["slides"] = [
                {
                    "id": "dup",
                    "title": "二重記号",
                    "blocks": [{"type": "bullets", "items": [bad_item]}],
                }
            ]
            res_bad, html_bad = self.run_deck(bad)
            self.assertEqual(res_bad.returncode, 1, f"expected failure for {bad_item}")
            self.assertIsNone(html_bad)

        bad_notes = deck()
        bad_notes["meta"]["banned_terms"] = ["Bitwarden", "12345"]
        bad_notes["slides"][0]["notes"] = "社内では bitwarden を利用"
        res_banned, html_banned = self.run_deck(bad_notes)
        self.assertEqual(res_banned.returncode, 1)
        self.assertIn("banned term", res_banned.stderr)
        self.assertIsNone(html_banned)

        # SVG <tspan> 分割・全角 NFKC・数値セルの banned_terms 捕捉
        svg_split = deck()
        svg_split["meta"]["banned_terms"] = ["Bitwarden"]
        svg_split["slides"][0]["blocks"] = [
            {
                "type": "svg",
                "label": "図 1",
                "svg": '<svg viewBox="0 0 200 100"><text x="10" y="50">Bit<tspan>warden</tspan></text></svg>',
            }
        ]
        res_split, _ = self.run_deck(svg_split)
        self.assertEqual(res_split.returncode, 1)
        self.assertIn("banned term", res_split.stderr)

        num_banned = deck()
        num_banned["meta"]["banned_terms"] = ["12345"]
        num_banned["slides"][0]["blocks"] = [
            {"type": "bar_chart", "label": "図 1", "items": [{"label": "A", "value": 12345}]}
        ]
        res_num, _ = self.run_deck(num_banned)
        self.assertEqual(res_num.returncode, 1)
        self.assertIn("banned term", res_num.stderr)

        # 正当な文頭（西暦括弧・空白なし丸数字参照）は誤爆しない
        valid_items = deck()
        valid_items["slides"][0]["blocks"] = [
            {"type": "bullets", "items": ["(2025) 年度実績を比較", "①の矢印部分を押す"]}
        ]
        res_valid_items, _ = self.run_deck(valid_items)
        self.assertEqual(res_valid_items.returncode, 0, res_valid_items.stderr)

    def test_build_html_deck_refuses_to_overwrite_existing_output(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            source = Path(directory) / "deck.json"
            source.write_text(json.dumps(deck(), ensure_ascii=False), encoding="utf-8")
            out = Path(directory) / "existing.html"
            out.write_text("keep", encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), "--output", str(out)],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(out.read_text(encoding="utf-8"), "keep")

    def test_build_html_deck_renders_caption_paragraph_and_rejects_unknown_role(self):
        data = deck()
        data["slides"][0]["blocks"] = [{"type": "paragraph", "role": "caption", "text": "出典: テスト"}]
        result, html = self.run_deck(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('<p class="slide-caption">出典: テスト</p>', html)

        bad = deck()
        bad["slides"][0]["blocks"] = [{"type": "paragraph", "role": "unknown", "text": "出典"}]
        res_bad, html_bad = self.run_deck(bad)
        self.assertEqual(res_bad.returncode, 1)
        self.assertIsNone(html_bad)

        # 正当な 1 行出典（末尾句点あり・書名に「注記」を含む）は誤爆しない
        for ok_caption in ("出典：総務省『通信利用動向調査』令和5年。", "出典：『注記の作法』(2026)"):
            ok_c = deck()
            ok_c["slides"][0]["blocks"] = [{"type": "paragraph", "role": "caption", "text": ok_caption}]
            res_ok, _ = self.run_deck(ok_c)
            self.assertEqual(res_ok.returncode, 0, f"unexpected rejection for {ok_caption}: {res_ok.stderr}")

        # 細字逃げ（契約書の米印・補足・複数文・改行・SVG label・文字参照）を拒否
        for bad_caption in (
            "※ 例外条件あり",
            "補足：前提条件",
            "出典：A。なお実測は別条件",
            "出典：A\n補足あり",
            "Note: extra caveat",
        ):
            fp = deck()
            fp["slides"][0]["blocks"] = [{"type": "paragraph", "role": "caption", "text": bad_caption}]
            res_fp, html_fp = self.run_deck(fp)
            self.assertEqual(res_fp.returncode, 1, f"expected rejection for {bad_caption}")
            self.assertIn("fine-print caption", res_fp.stderr)
            self.assertIsNone(html_fp)

        fp_svg = deck()
        fp_svg["slides"][0]["blocks"] = [
            {
                "type": "svg",
                "label": "図 1",
                "svg": '<svg viewBox="0 0 200 100"><text x="10" y="50" data-role = "caption">&#x203B; 細字の言い訳</text></svg>',
            }
        ]
        res_svg, html_svg = self.run_deck(fp_svg)
        self.assertEqual(res_svg.returncode, 1)
        self.assertIn("fine-print caption", res_svg.stderr)
        self.assertIsNone(html_svg)

        fp_svg_label = deck()
        fp_svg_label["slides"][0]["blocks"] = [
            {
                "type": "svg",
                "label": "図 1 ※ 別条件",
                "svg": '<svg viewBox="0 0 200 100"><text x="10" y="50">OK</text></svg>',
            }
        ]
        res_svg_lbl, _ = self.run_deck(fp_svg_label)
        self.assertEqual(res_svg_lbl.returncode, 1)
        self.assertIn("fine-print caption", res_svg_lbl.stderr)
