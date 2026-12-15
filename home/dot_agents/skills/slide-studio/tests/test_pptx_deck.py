import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE, PP_PLACEHOLDER
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

SKILL = Path(__file__).resolve().parents[1]
THEMES = json.loads((SKILL / 'assets/themes.json').read_text(encoding='utf-8'))['themes']
BUILTINS = SKILL / 'assets/pptx'
NS = {
    'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    'c': 'http://schemas.openxmlformats.org/drawingml/2006/chart',
    'p': 'http://schemas.openxmlformats.org/presentationml/2006/main',
}
DECK = {
    'meta': {'title': '観測の報告', 'language': 'ja', 'theme': 'formal', 'aspect_ratio': '16:9'},
    'slides': [
        {'id': 'cover', 'kind': 'title', 'title': '観測の報告', 'eyebrow': '定例報告',
         'subtitle': '窓口の待ち時間', 'meta_items': ['調査班'], 'notes': '観測範囲を説明する。'},
        {'id': 'result', 'title': '午後は待ち時間が短い', 'section': '結果',
         'tabs': ['調査', '結果'], 'active_tab': 1, 'notes': '同じ窓口で測った。', 'blocks': [
             {'type': 'paragraph', 'text': '差は 6 min でした。'},
             {'type': 'two_column', 'left': [
                 {'type': 'table', 'headers': ['時間帯', '待ち時間 (min)'], 'rows': [['午前', 18], ['午後', 12]],
                  'numeric_columns': [1], 'highlight_row': 1},
                 {'type': 'bullets', 'items': ['同じ窓口', '同じ測定方法']},
             ], 'right': [
                 {'type': 'bar_chart', 'label': '待ち時間 (min)', 'items': [
                     {'label': '午前', 'value': 18}, {'label': '午後', 'value': 12}]}]},
         ]},
        {'id': 'amount', 'title': '差は 6 min', 'blocks': [{'type': 'kpi', 'label': '時間差', 'value': '6 min'}]},
    ],
}


def xml(archive, name):
    return etree.fromstring(archive.read(name))


def rewrite(source, destination, replacements):
    with ZipFile(source) as original, ZipFile(destination, 'x') as changed:
        for name in sorted(set(original.namelist()) | set(replacements)):
            if name in replacements:
                value = replacements[name]
                if value is not None:
                    changed.writestr(name, value)
            else:
                changed.writestr(name, original.read(name))


class PptxDeckTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)

    def cli(self, script, *args):
        return subprocess.run([sys.executable, str(SKILL / 'scripts' / (script + '.py')), *map(str, args)],
                              capture_output=True, text=True, encoding='utf-8', check=False)

    def build(self, deck=DECK, *, template=None, out='deck.pptx'):
        source = self.work / 'deck.json'
        source.write_text(json.dumps(deck, ensure_ascii=False), encoding='utf-8')
        output = self.work / out
        args = ('--template', template) if template is not None else ()
        return self.cli('build_pptx_deck', source, '--output', output, *args), output

    def validate(self, path, *args, expected=0):
        result = self.cli('validate_pptx_deck', path, '--json', *args)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['passed'], expected == 0)
        self.assertEqual(report['soffice_available'], bool(shutil.which('soffice')))
        self.assertIs(report['real_powerpoint_verified'], False)
        return report

    def assert_contract(self, path):
        with ZipFile(path) as archive:
            self.assertIsNone(archive.testzip())
            self.assertFalse(any(name.endswith('/') for name in archive.namelist()))
            for name in archive.namelist():
                if name.startswith('ppt/') and name.endswith('.xml'):
                    root = xml(archive, name)
                    for node in root.xpath('//a:rPr | //a:defRPr | //a:endParaRPr', namespaces=NS):
                        self.assertEqual(node.get('lang'), 'ja-JP', name)
                    for node in root.xpath('//a:bodyPr', namespaces=NS):
                        self.assertEqual(len(node.findall('a:noAutofit', NS)), 1, name)
                        self.assertIsNone(node.find('a:normAutofit', NS), name)
                        self.assertIsNone(node.find('a:spAutoFit', NS), name)
                    for node in root.xpath('//a:r[a:t] | //a:fld[a:t]', namespaces=NS):
                        self.assertIsNotNone(node.find('a:rPr', NS), name)

    def test_generate_builtin_templates_from_tokens_and_refuse_overwrite(self):
        destination = self.work / 'themes'
        result = self.cli('generate_builtin_templates', '--out-dir', destination)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({p.name for p in destination.iterdir()}, {name + '.pptx' for name in THEMES})
        for name, tokens in THEMES.items():
            with self.subTest(theme=name):
                path = destination / (name + '.pptx')
                with ZipFile(path) as regenerated, ZipFile(BUILTINS / path.name) as shipped:
                    self.assertEqual(regenerated.namelist(), shipped.namelist())
                    for part in shipped.namelist():
                        self.assertEqual(regenerated.read(part), shipped.read(part), part)
                self.assert_contract(path)
                ppt = Presentation(path)
                self.assertEqual((ppt.slide_width, ppt.slide_height), (12192000, 6858000))
                self.assertEqual(len(ppt.slide_masters), 1)
                self.assertEqual(len(ppt.slides), 0)
                for layout_name, kind in [('Title Slide', PP_PLACEHOLDER.SUBTITLE),
                                          ('Title and Content', PP_PLACEHOLDER.BODY)]:
                    layout = ppt.slide_layouts.get_by_name(layout_name)
                    types = {s.placeholder_format.idx: s.placeholder_format.type for s in layout.placeholders}
                    self.assertEqual(types[0], PP_PLACEHOLDER.TITLE)
                    self.assertEqual(types[1], kind)
                with ZipFile(path) as archive:
                    scheme = xml(archive, 'ppt/theme/theme1.xml')
                    for slot, token in [('lt1', 'base'), ('dk1', 'ink'), ('accent1', 'main'), ('accent2', 'accentFill')]:
                        self.assertEqual(scheme.find(f'.//a:{slot}/a:srgbClr', NS).get('val'), tokens[token][1:])
                    master = xml(archive, 'ppt/slideMasters/slideMaster1.xml')
                    self.assertIsNotNone(master.find('.//p:otherStyle//a:defRPr[@lang="ja-JP"]', NS))
                    decoration = master.xpath('./p:cSld/p:spTree/p:sp[not(p:nvSpPr/p:nvPr/p:ph)]', namespaces=NS)
                    if name in ('formal', 'technical'):
                        self.assertEqual(len(decoration), 1)
                        self.assertEqual(int(decoration[0].find('p:spPr/a:xfrm/a:ext', NS).get('cy')),
                                         (3 if name == 'formal' else 14) * 9525)
                    else:
                        self.assertEqual(decoration, [])
                report = self.cli('inspect_pptx_template', path)
                self.assertEqual(report.returncode, 0, report.stderr)
                inventory = json.loads(report.stdout)
                self.assertEqual(inventory['theme_fonts']['major']['ea'], 'BIZ UDPGothic')
                self.assertEqual(inventory['theme_fonts']['minor']['Jpan'], 'BIZ UDPGothic')
                self.assertEqual(inventory['theme_fonts']['minor']['latin'], 'Segoe UI')
        self.assertNotEqual(self.cli('generate_builtin_templates', '--out-dir', destination).returncode, 0)

    def test_build_and_validate_all_three_builtins_with_native_blocks(self):
        for name, tokens in THEMES.items():
            with self.subTest(theme=name):
                deck = copy.deepcopy(DECK)
                deck['meta']['theme'] = name
                if name == 'casual':  # A column of JSON numbers is right-aligned even without an explicit index.
                    del deck['slides'][1]['blocks'][1]['left'][0]['numeric_columns']
                result, path = self.build(deck, out=name + '.pptx')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.validate(path, '--template', BUILTINS / (name + '.pptx'))
                self.assert_contract(path)
                ppt = Presentation(path)
                self.assertEqual(len(ppt.slides), 3)
                self.assertEqual(ppt.slides[0].shapes.title.text, '観測の報告')
                self.assertIn('観測範囲を説明する。', ppt.slides[0].notes_slide.notes_text_frame.text)
                content = ppt.slides[1]
                self.assertTrue(any('6\u00a0min' in s.text for s in content.shapes if s.has_text_frame))
                self.assertTrue(any(s.is_placeholder and s.placeholder_format.type == PP_PLACEHOLDER.SLIDE_NUMBER
                                    for s in content.shapes))
                table = next(s.table for s in content.shapes if s.has_table)
                self.assertEqual(table.cell(2, 1).text, '12')
                self.assertEqual(table.cell(2, 1).text_frame.paragraphs[0].alignment.name, 'RIGHT')
                first_run = table.cell(2, 0).text_frame.paragraphs[0].runs[0]
                self.assertTrue(first_run.font.bold)
                self.assertEqual(str(first_run.font.color.rgb), tokens['accent'][1:])
                self.assertEqual(str(table.cell(2, 0).fill.fore_color.rgb), tokens['accentSoft'][1:])
                self.assertFalse(table.cell(2, 0)._tc.xpath('./a:tcPr/a:lnL/a:solidFill | ./a:tcPr/a:lnR/a:solidFill'))
                chart = next(s.chart for s in content.shapes if s.has_chart)
                self.assertEqual(chart.value_axis.minimum_scale, 0)
                self.assertTrue(chart.plots[0].data_labels.show_value)
                self.assertEqual(str(chart.series[0].points[0].format.fill.fore_color.rgb), tokens['muted'][1:])
                self.assertEqual(str(chart.series[0].points[1].format.fill.fore_color.rgb), tokens['muted'][1:])

    def test_build_pptx_deck_open_blocks_and_compact_native_table_from_integrated_source(self):
        data = copy.deepcopy(DECK)
        speaker = {'role': 'mechanism', 'claim': '測定の手順', 'evidence': [], 'layout': 'flow',
                   'visual': {'type': 'native-shapes', 'purpose': '手順を示す'}, 'speaker_goal': '説明する'}
        entries = [{'title': '午前', 'items': ['測る']}, {'title': '午後', 'items': ['確かめる'], 'highlight': True}]
        tables = [{'type': 'table', 'headers': ['回', '記録'], 'rows': [[i, i * 2] for i in range(count)]}
                  for count in (4, 6)]
        blocks = [{'type': 'flow', 'steps': entries, 'caption': '手順の記録'},
                  {'type': 'compare', 'columns': entries},
                  {'type': 'stat_hero', 'stats': [{'value': '12 分', 'label': '午後 6 回の中央値', 'highlight': True}],
                   'summary': '同じ窓口で測った。'},
                  {'type': 'two_column', 'boxless': True,
                   'left': [{'type': 'kpi', 'label': '午前の中央値', 'value': 18}],
                   'right': [{'type': 'paragraph', 'text': '同じ窓口'}]}, *tables]
        data['slides'] = [{**speaker, 'id': f'open-{i}', 'title': '元の見出し', 'blocks': [block]}
                          for i, block in enumerate(blocks)]
        data['slides'][0].update(pptx_overrides={'title': '発表用の見出し'}, notes='話者だけが見る説明。')
        result, path = self.build(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.validate(path, '--template', BUILTINS / 'formal.pptx')
        slides = list(Presentation(path).slides)
        self.assertEqual(slides[0].shapes.title.text, '発表用の見出し')
        self.assertIn('話者だけが見る説明。', slides[0].notes_slide.notes_text_frame.text)
        for slide in slides[:4]:
            self.assertTrue(all(shape.has_text_frame and shape.text.strip() for shape in slide.shapes))
        self.assertTrue({'01', '02', '→', '手順の記録'} <= {shape.text for shape in slides[0].shapes})
        highlighted = next(shape for shape in slides[1].shapes if shape.text == '午後')
        self.assertEqual(str(highlighted.text_frame.paragraphs[0].runs[0].font.color.rgb), THEMES['formal']['accent'][1:])
        value = next(shape for shape in slides[2].shapes if shape.text.startswith('12'))
        self.assertEqual(value.text_frame.paragraphs[0].runs[0].font.size, Pt(40))
        short, compact = (next(shape.table for shape in slide.shapes if shape.has_table) for slide in slides[-2:])
        self.assertEqual(len(compact.rows), 7)
        self.assertLess(compact.cell(0, 0).margin_top, short.cell(0, 0).margin_top)
        self.assertLess(compact.rows[0].height, short.rows[0].height)

        data['slides'][0]['pptx_overrides']['blocks'] = [blocks[0]]
        result, invalid_ov = self.build(data, out='invalid-ov.pptx')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pptx_overrides', result.stderr)
        self.assertFalse(invalid_ov.exists())

        del data['slides'][0]['pptx_overrides']['blocks']
        data['slides'][0]['blocks'] = [blocks[0], blocks[1]]
        result, invalid = self.build(data, out='invalid.pptx')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('at most one element per slide', result.stderr)
        self.assertFalse(invalid.exists())

    def make_custom_template(self):
        template = self.work / 'custom-source.pptx'
        ppt = Presentation()
        layout = ppt.slide_layouts.get_by_name('Title and Content')
        layout.name = '研究室本文'
        layout.placeholders[1]._element.ph.set('idx', '7')
        sample = ppt.slides.add_slide(layout)
        sample.shapes.title.text = '固有の旧タイトル'
        sample.placeholders[7].text = '固有の旧内容'
        sample.notes_slide.notes_text_frame.text = '固有の旧ノート'
        with template.open('xb') as output:
            ppt.save(output)
        with ZipFile(template) as archive:
            theme = xml(archive, 'ppt/theme/theme1.xml')
        for role in ('majorFont', 'minorFont'):
            font = theme.find(f'.//a:{role}', NS)
            font.find('a:ea', NS).set('typeface', '')
            font.find('a:font[@script="Jpan"]', NS).set('typeface', 'Custom Jpan')
        changed = self.work / 'custom.pptx'
        rewrite(template, changed, {'ppt/theme/theme1.xml': etree.tostring(theme)})
        return changed

    def test_custom_template_preserves_layout_theme_and_dimensions_and_removes_samples(self):
        template = self.make_custom_template()
        inspected = self.cli('inspect_pptx_template', template)
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        inventory = json.loads(inspected.stdout)
        self.assertEqual(inventory['theme_fonts']['major']['ea'], 'Custom Jpan')
        custom = next(layout for layout in inventory['layouts'] if layout['name'] == '研究室本文')
        self.assertIn(7, {ph['idx'] for ph in custom['placeholders']})
        deck = copy.deepcopy(DECK)
        deck['meta']['aspect_ratio'] = '4:3'
        deck['slides'] = [{'id': 'a', 'title': '新しい題名', 'blocks': [{'type': 'paragraph', 'text': '新しい本文'}]}]
        result, path = self.build(deck, template=template)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.validate(path, '--template', template, '--forbid-text', '固有の旧')
        ppt, ref = Presentation(path), Presentation(template)
        self.assertEqual((ppt.slide_width, ppt.slide_height), (ref.slide_width, ref.slide_height))
        self.assertEqual(len(ppt.slide_layouts), len(ref.slide_layouts))
        self.assertEqual(len(ppt.slides), 1)
        self.assertEqual(ppt.slides[0].slide_layout.name, '研究室本文')
        self.assertEqual(ppt.slides[0].placeholders[7].text, '新しい本文')
        with ZipFile(template) as original, ZipFile(path) as output:
            before = xml(original, 'ppt/theme/theme1.xml')
            after = xml(output, 'ppt/theme/theme1.xml')
            for child in ('a:fontScheme', 'a:clrScheme'):
                self.assertEqual(etree.tostring(before.find(f'a:themeElements/{child}', NS), method='c14n'),
                                 etree.tostring(after.find(f'a:themeElements/{child}', NS), method='c14n'))
            self.assertFalse(any('固有の旧'.encode() in output.read(name) for name in output.namelist() if name.endswith('.xml')))
        self.assert_contract(path)

    def test_custom_template_rejects_mismatched_ratio_and_accepts_omitted_ratio(self):
        template = self.make_custom_template()
        deck = copy.deepcopy(DECK)
        deck['slides'] = [{'id': 'a', 'title': '観測の報告', 'blocks': []}]
        result, path = self.build(deck, template=template)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('template dimensions', result.stderr)
        self.assertFalse(path.exists())
        del deck['meta']['aspect_ratio']
        result, path = self.build(deck, template=template)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.validate(path, '--template', template)
        self.assertEqual(Presentation(path).slide_width, Presentation(template).slide_width)

    def test_validator_detects_template_sample_notes_and_theme_changes(self):
        template = self.make_custom_template()
        deck = copy.deepcopy(DECK)
        deck['meta']['aspect_ratio'] = '4:3'
        deck['slides'] = [{'id': 'a', 'title': '新しい題名', 'blocks': [], 'notes': '固有の旧ノート'}]
        result, source = self.build(deck, template=template)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(source) as archive:
            theme = xml(archive, 'ppt/theme/theme1.xml')
            theme.find('.//a:majorFont/a:latin', NS).set('typeface', 'Different Font')
        changed = self.work / 'changed.pptx'
        rewrite(source, changed, {'ppt/theme/theme1.xml': etree.tostring(theme)})
        report = self.validate(changed, '--template', template, expected=1)
        self.assertTrue({'template-theme', 'template-sample-text'} <= {item['code'] for item in report['findings']})

    def test_builder_rejects_bad_aspect_emoji_controls_duplicate_ids_and_overwrite(self):
        for change, expected in [('aspect', '4:3'), ('emoji', 'emoji'), ('keycap', 'emoji'),
                                 ('control', 'control'), ('ids', '/slides/1/id')]:
            with self.subTest(change=change):
                deck = copy.deepcopy(DECK)
                if change == 'aspect':
                    deck['meta']['aspect_ratio'] = '4:3'
                elif change in ('emoji', 'keycap', 'control'):
                    deck['slides'][0]['notes'] += {'emoji': '😀', 'keycap': '1️⃣', 'control': '\x01'}[change]
                else:
                    deck['slides'][1]['id'] = deck['slides'][0]['id']
                result, path = self.build(deck)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
                self.assertFalse(path.exists())
        path.write_bytes(b'keep')
        self.assertNotEqual(self.build()[0].returncode, 0)
        self.assertEqual(path.read_bytes(), b'keep')

    def test_validator_detects_inherited_backgrounds_emoji_and_decorative_shapes(self):
        result, source = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, color in [('dark', '202832'), ('cream', 'FFF4DC')]:
            with self.subTest(name=name):
                ppt = Presentation(source)
                fill = ppt.slide_masters[0].background.fill
                fill.solid()
                fill.fore_color.rgb = RGBColor.from_string(color)
                path = self.work / f'{name}.pptx'
                ppt.save(path)
                self.assertIn(f'{name}-background', {item['code'] for item in self.validate(path, expected=1)['findings']})
        ppt = Presentation(source)
        slide = ppt.slides[1]
        title = slide.shapes.title
        for x, y, w, h in [(title.left, title.top + title.height + Inches(0.06), Inches(1), Inches(0.04)),
                           (Inches(0), Inches(2), Inches(0.06), Inches(2))]:
            shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
            shape.fill.solid()
            shape.fill.fore_color.rgb = RGBColor.from_string('D1742A')
        title.text_frame.paragraphs[0].runs[0].text = '残骸 {{title}} 😀'
        path = self.work / 'decorations.pptx'
        ppt.save(path)
        report = self.validate(path, '--forbid-text', '残骸', '時間差', expected=1)
        self.assertTrue({'emoji', 'title-decoration', 'side-bar', 'placeholder-text', 'forbidden-text'} <=
                        {item['code'] for item in report['findings']}, report)

    def test_validator_checks_relationship_order_zip_and_text_contract_together(self):
        result, source = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(source) as archive:
            presentation = xml(archive, 'ppt/presentation.xml')
            notes = presentation.find('p:notesMasterIdLst', NS)
            presentation.insert(presentation.index(presentation.find('p:sldIdLst', NS)) + 1, notes)
            slide = xml(archive, 'ppt/slides/slide2.xml')
            slide.find('.//a:rPr', NS).set('lang', 'en-US')
            body = slide.find('.//a:bodyPr', NS)
            body.replace(body.find('a:noAutofit', NS), OxmlElement('a:normAutofit'))
        bad = self.work / 'bad.pptx'
        rewrite(source, bad, {'ppt/presentation.xml': etree.tostring(presentation),
                              'ppt/slides/slide2.xml': etree.tostring(slide), 'ppt/slides/slide3.xml': None,
                              'ppt/': b'', 'ppt/broken.xml': b'<broken'})
        report = self.validate(bad, expected=1)
        self.assertTrue({'schema-order', 'relationship', 'zip-directory', 'xml', 'language', 'autofit'} <=
                        {item['code'] for item in report['findings']}, report)

    def test_builder_cleans_docprops_and_validator_detects_stale_docprops_and_content_types(self):
        template = self.make_custom_template()
        with ZipFile(template) as archive:
            self.assertIn('docProps/app.xml', archive.namelist())
        deck = copy.deepcopy(DECK)
        deck['meta']['aspect_ratio'] = '4:3'
        deck['slides'] = [{'id': 'a', 'title': '新しい題名', 'blocks': [{'type': 'paragraph', 'text': '新しい本文'}]}]
        result, clean = self.build(deck, template=template)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(clean) as archive:
            self.assertFalse(any(n.lower().startswith('docprops/thumbnail.') for n in archive.namelist()))
            app_xml = archive.read('docProps/app.xml').decode('utf-8')
            self.assertIn('新しい題名', app_xml)
            self.assertNotIn('固有の旧タイトル', app_xml)

        stale = self.work / 'stale-docprops.pptx'
        stale_app = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"'
            ' xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
            '<TitlesOfParts><vt:vector size="1" baseType="lpstr"><vt:lpstr>固有の旧タイトル</vt:lpstr></vt:vector></TitlesOfParts>'
            '</Properties>'
        ).encode('utf-8')
        rewrite(clean, stale, {
            'docProps/app.xml': stale_app,
            'docProps/thumbnail.jpeg': b'\xff\xd8\xff\xd9',
            'ppt/untyped.unknownext': b'data',
        })
        report = self.validate(stale, '--template', template, expected=1)
        codes = {item['code'] for item in report['findings']}
        self.assertTrue({'template-sample-text', 'template-thumbnail', 'content-type'} <= codes, report)

    def test_image_block_preserves_aspect_and_rejects_broken_images(self):
        import struct, zlib
        def make_png(w, h):
            def chunk(tag, data):
                return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
            ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
            raw = b''.join(b'\x00' + b'\x2a\x4b\x6c' * w for _ in range(h))
            return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')

        img_ok = self.work / 'diagram.png'
        img_ok.write_bytes(make_png(320, 160))
        img_jpg = self.work / 'photo.jpg'
        # Minimal valid JPEG: SOI + APP1 (dummy EXIF) + fill 0xFF + SOF0 (240x120) + EOI
        app1 = b'\xff\xe1' + struct.pack('>H', 8) + b'Exif\x00\x00'
        sof0 = b'\xff\xff\xc0' + struct.pack('>HBHHB', 11, 8, 120, 240, 1) + b'\x01\x11\x00'
        img_jpg.write_bytes(b'\xff\xd8' + app1 + sof0 + b'\xff\xd9')
        img_tiny = self.work / 'tiny.png'
        img_tiny.write_bytes(make_png(16, 16))
        img_bad_ext = self.work / 'note.gif'
        img_bad_ext.write_bytes(b'GIF89a')

        template = self.make_custom_template()
        deck = copy.deepcopy(DECK)
        deck['meta']['aspect_ratio'] = '4:3'
        deck['slides'] = [
            {
                'id': 'img-png',
                'title': '構造図の埋め込み',
                'blocks': [{'type': 'image', 'path': 'diagram.png', 'alt': '構成図サンプル', 'caption': '図 1　テスト図', 'max_height_in': 2.5}],
            },
            {
                'id': 'img-jpg',
                'title': 'JPEG 図版の埋め込み',
                'blocks': [{'type': 'image', 'path': 'photo.jpg', 'alt': 'JPEG サンプル', 'max_height_in': 2.0}],
            },
        ]
        result, built = self.build(deck, template=template)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.validate(built, '--template', template)
        self.assertTrue(report['passed'], report)
        with ZipFile(built) as archive:
            ns = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
                  'p': 'http://schemas.openxmlformats.org/presentationml/2006/main'}
            slide1 = etree.fromstring(archive.read('ppt/slides/slide1.xml'))
            self.assertEqual(slide1.xpath('string(//p:pic/p:nvPicPr/p:cNvPr/@descr)', namespaces=ns), '構成図サンプル')
            cx = int(slide1.xpath('string(//p:pic/p:spPr/a:xfrm/a:ext/@cx)', namespaces=ns))
            cy = int(slide1.xpath('string(//p:pic/p:spPr/a:xfrm/a:ext/@cy)', namespaces=ns))
            self.assertAlmostEqual(cx / cy, 2.0, places=2)
            self.assertLessEqual(cy, int(2.5 * 914400) + 1)
            slide2 = etree.fromstring(archive.read('ppt/slides/slide2.xml'))
            cx2 = int(slide2.xpath('string(//p:pic/p:spPr/a:xfrm/a:ext/@cx)', namespaces=ns))
            cy2 = int(slide2.xpath('string(//p:pic/p:spPr/a:xfrm/a:ext/@cy)', namespaces=ns))
            self.assertAlmostEqual(cx2 / cy2, 2.0, places=2)
            self.assertLessEqual(cy2, int(2.0 * 914400) + 1)
            media = sorted(n for n in archive.namelist() if n.startswith('ppt/media/'))
            self.assertEqual(len(media), 2)
        corrupted = self.work / 'corrupted-img.pptx'
        rewrite(built, corrupted, {media[0]: b'not-a-png'})
        bad_report = self.validate(corrupted, '--template', template, expected=1)
        self.assertIn('broken-image', {item['code'] for item in bad_report['findings']}, bad_report)

        for bad_block, needle, out_name in [
            ({'type': 'image', 'path': str(img_tiny), 'alt': 'tiny'}, '64x64', 'tiny.pptx'),
            ({'type': 'image', 'path': 'missing.png', 'alt': 'missing'}, 'does not exist', 'missing.pptx'),
            ({'type': 'image', 'path': str(img_bad_ext), 'alt': 'gif'}, 'PNG and JPEG', 'gif.pptx'),
            ({'type': 'image', 'path': 'diagram.png', 'alt': 'tall', 'max_height_in': 8.0}, '0.8 and 5.0', 'tall.pptx'),
        ]:
            bad_deck = copy.deepcopy(deck)
            bad_deck['slides'] = [{'id': 'bad', 'title': '負例', 'blocks': [bad_block]}]
            res, _ = self.build(bad_deck, template=template, out=out_name)
            self.assertNotEqual(res.returncode, 0, out_name)
            self.assertIn(needle, res.stderr, out_name)

    def test_shape_id_bounds_and_bar_chart_powerpoint_compatibility(self):
        result, built = self.build(DECK)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.validate(built, '--template', SKILL / 'assets' / 'pptx' / 'formal.pptx')
        self.assertTrue(report['passed'], report)
        with ZipFile(built) as archive:
            ns = {'c': 'http://schemas.openxmlformats.org/drawingml/2006/chart',
                  'p': 'http://schemas.openxmlformats.org/presentationml/2006/main'}
            master = etree.fromstring(archive.read('ppt/slideMasters/slideMaster1.xml'))
            ids = [int(x) for x in master.xpath('.//p:cNvPr/@id', namespaces=ns)]
            self.assertTrue(all(1 <= val <= 2147483647 for val in ids), ids)
            chart = etree.fromstring(archive.read('ppt/charts/chart1.xml'))
            self.assertEqual(chart.xpath('string(//c:autoTitleDeleted/@val)', namespaces=ns), '1')
            self.assertEqual(chart.xpath('string(//c:invertIfNegative/@val)', namespaces=ns), '0')
            self.assertEqual(chart.xpath('string(//c:catAx/c:crosses/@val)', namespaces=ns), 'autoZero')
            self.assertEqual(chart.xpath('string(//c:valAx/c:crosses/@val)', namespaces=ns), 'autoZero')
            ax_ids = [int(x) for x in chart.xpath('//c:axId/@val', namespaces=ns)]
            self.assertTrue(ax_ids and all(val > 0 for val in ax_ids), ax_ids)

        bad_id = self.work / 'bad-shape-id.pptx'
        with ZipFile(built) as archive:
            master_root = etree.fromstring(archive.read('ppt/slideMasters/slideMaster1.xml'))
        target_cnv = master_root.xpath('.//p:cNvPr[@name="Master top rule"]', namespaces=ns)[0]
        target_cnv.set('id', '2147483651')
        rewrite(built, bad_id, {'ppt/slideMasters/slideMaster1.xml': etree.tostring(master_root, encoding='UTF-8', xml_declaration=True, standalone=True)})
        bad_report = self.validate(bad_id, expected=1)
        self.assertIn('shape-id', {item['code'] for item in bad_report['findings']}, bad_report)

    def test_kpi_label_wrapping_pushes_value_below_without_overlap(self):
        deck = copy.deepcopy(DECK)
        deck['slides'] = [{
            'id': 'kpi-wrap',
            'title': '2 カラム長い KPI ラベル',
            'blocks': [{
                'type': 'two_column',
                'left': [{'type': 'kpi', 'label': 'OS 隔離による確認削減（Anthropic 2025 実測値）', 'value': '84 %'}],
                'right': [{'type': 'paragraph', 'text': '右列の補足'}],
            }],
        }]
        result, built = self.build(deck)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(built) as archive:
            ns = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
                  'p': 'http://schemas.openxmlformats.org/presentationml/2006/main'}
            slide = etree.fromstring(archive.read('ppt/slides/slide1.xml'))
            boxes = []
            for sp in slide.xpath('//p:sp', namespaces=ns):
                txt = ''.join(sp.xpath('.//a:t/text()', namespaces=ns))
                if 'Anthropic 2025' in txt or '84' in txt:
                    y = int(sp.xpath('string(.//a:off/@y)', namespaces=ns))
                    h = int(sp.xpath('string(.//a:ext/@cy)', namespaces=ns))
                    boxes.append((txt, y, h))
            self.assertEqual(len(boxes), 2, boxes)
            label_box = next(b for b in boxes if 'Anthropic 2025' in b[0])
            value_box = next(b for b in boxes if '84' in b[0])
            self.assertGreaterEqual(value_box[1], label_box[1] + label_box[2])
            self.assertGreater(label_box[2], int(30 * 12700))

    def test_svg_block_in_pptx_sanitizes_resolves_theme_and_embeds_png(self):
        deck = copy.deepcopy(DECK)
        deck['slides'] = [{
            'id': 'svg-slide',
            'title': 'インライン SVG 構造図の直接埋め込み',
            'blocks': [{
                'type': 'svg',
                'label': '図 1　PPTX 直接 SVG ブロック',
                'alt': '3 層構造図',
                'max_height_in': 3.0,
                'svg': '<svg viewBox="0 0 600 200" xmlns="http://www.w3.org/2000/svg" font-family="inherit">'
                       '<rect x="10" y="10" width="260" height="180" rx="8" fill="var(--mainSoft)" stroke="var(--main)"/>'
                       '<text x="140" y="108" text-anchor="middle" fill="var(--main)" font-size="28">最小核</text></svg>',
            }],
        }]
        result, built = self.build(deck)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.validate(built, '--template', SKILL / 'assets' / 'pptx' / 'formal.pptx')
        self.assertTrue(report['passed'], report)
        with ZipFile(built) as archive:
            media = [n for n in archive.namelist() if n.startswith('ppt/media/') and n.endswith('.png')]
            self.assertEqual(len(media), 1, archive.namelist())
            jp_png = archive.read(media[0])
            slide_xml = archive.read('ppt/slides/slide1.xml').decode('utf-8')
            self.assertIn('descr="3 層構造図"', slide_xml)

        # Guard against ensure_ascii=True turning Japanese text into literal \uXXXX inside Typst string literals.
        sys.path.insert(0, str(SKILL / 'scripts'))
        from build_pptx_deck import typst_svg_source
        src_check = typst_svg_source('<svg><text>最小核</text></svg>', '#FFFFFF')
        self.assertIn('最小核', src_check)
        self.assertNotIn('\\u6700', src_check)

        escaped_deck = copy.deepcopy(deck)
        escaped_deck['slides'][0]['blocks'][0]['svg'] = escaped_deck['slides'][0]['blocks'][0]['svg'].replace('最小核', '\\\\u6700\\\\u5c0f\\\\u6838')
        res_esc, built_esc = self.build(escaped_deck, out='esc-svg.pptx')
        self.assertEqual(res_esc.returncode, 0, res_esc.stderr)
        with ZipFile(built_esc) as archive:
            esc_png = archive.read('ppt/media/image1.png')
        self.assertNotEqual(jp_png, esc_png)

        bad_deck = copy.deepcopy(deck)
        bad_deck['slides'][0]['blocks'][0]['svg'] = '<svg viewBox="0 0 100 100"><script>alert(1)</script></svg>'
        bad_res, _ = self.build(bad_deck, out='bad-svg.pptx')
        self.assertNotEqual(bad_res.returncode, 0)
        self.assertIn('disallowed SVG element', bad_res.stderr)

    def test_builtin_title_size_28pt_and_caption_paragraph_role(self):
        with ZipFile(SKILL / 'assets' / 'pptx' / 'formal.pptx') as archive:
            master_xml = archive.read('ppt/slideMasters/slideMaster1.xml').decode('utf-8')
        self.assertIn('sz="2800"', master_xml)

        deck = copy.deepcopy(DECK)
        deck['slides'] = [{
            'id': 'cap-slide',
            'title': '出典サイズ調整',
            'blocks': [
                {'type': 'bullets', 'items': ['本文項目']},
                {'type': 'paragraph', 'role': 'caption', 'text': '出典: テスト (2026)'},
            ],
        }]
        result, built = self.build(deck, out='caption.pptx')
        self.assertEqual(result.returncode, 0, result.stderr)
        ns = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main'}
        with ZipFile(built) as archive:
            slide_root = etree.fromstring(archive.read('ppt/slides/slide1.xml'))
        cap_runs = [r for r in slide_root.xpath('.//a:r', namespaces=ns)
                    if '出典: テスト' in ''.join(r.xpath('.//a:t/text()', namespaces=ns))]
        self.assertEqual(len(cap_runs), 1)
        cap_rpr = cap_runs[0].find('a:rPr', ns)
        self.assertEqual(cap_rpr.get('sz'), '1400')
        self.assertEqual(cap_rpr.xpath('string(.//a:srgbClr/@val)', namespaces=ns), '5E6D82')

        # Custom --template path: body text inherits template default (no explicit sz), caption sets 1400 + muted.
        custom_template = self.make_custom_template()
        custom_deck = copy.deepcopy(deck)
        custom_deck['meta'].pop('aspect_ratio', None)
        res_custom, built_custom = self.build(custom_deck, template=custom_template, out='caption-custom.pptx')
        self.assertEqual(res_custom.returncode, 0, res_custom.stderr)
        with ZipFile(built_custom) as archive:
            custom_root = etree.fromstring(archive.read('ppt/slides/slide1.xml'))
        body_runs = [r for r in custom_root.xpath('.//a:r', namespaces=ns)
                     if '本文項目' in ''.join(r.xpath('.//a:t/text()', namespaces=ns))]
        custom_cap_runs = [r for r in custom_root.xpath('.//a:r', namespaces=ns)
                           if '出典: テスト' in ''.join(r.xpath('.//a:t/text()', namespaces=ns))]
        self.assertEqual(len(body_runs), 1)
        self.assertIsNone(body_runs[0].find('a:rPr', ns).get('sz'))
        self.assertEqual(len(custom_cap_runs), 1)
        self.assertEqual(custom_cap_runs[0].find('a:rPr', ns).get('sz'), '1400')

        bad_deck = copy.deepcopy(deck)
        bad_deck['slides'][0]['blocks'][1]['role'] = 'unknown'
        bad_res, _ = self.build(bad_deck, out='bad-caption.pptx')
        self.assertEqual(bad_res.returncode, 1)

    def test_validator_detects_zip_crc_failure(self):
        result, source = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        body = b'unique zip payload for the CRC mutation'
        clean = self.work / 'clean-stored.pptx'
        rewrite(source, clean, {'test-payload.bin': body})
        broken = self.work / 'bad-crc.pptx'
        with broken.open('xb') as output:
            output.write(clean.read_bytes().replace(body, b'X' + body[1:], 1))
        report = self.validate(broken, expected=1)
        self.assertTrue(any(f['code'] == 'zip' and f['part'] == 'test-payload.bin' for f in report['findings']))

    @unittest.skipIf(shutil.which('soffice'), 'exercise the missing-soffice path')
    def test_render_request_reports_missing_soffice_after_static_checks(self):
        result, source = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.validate(source, '--forbid-text', '時間差', '--render-dir', self.work / 'png', expected=1)
        self.assertTrue({'forbidden-text', 'soffice-unavailable'} <= {item['code'] for item in report['findings']})
        self.assertFalse((self.work / 'png').exists())


if __name__ == '__main__':
    unittest.main()
