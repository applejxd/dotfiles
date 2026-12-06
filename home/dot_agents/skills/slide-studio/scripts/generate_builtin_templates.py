#!/usr/bin/env python3
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER as PH
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.util import Inches, Pt

from build_pptx_deck import BUILTINS, SCHEME_TOKENS, load_themes, px, rgb, save_pptx
from inspect_pptx_template import NS, read_master_theme, tag
from validate_themes import ROOT

SIZE_EMU = (12192000, 6858000)
LAYOUT_NAMES = ('Title Slide', 'Title and Content')


def builtin_fonts():
    import json
    data = json.loads((ROOT / 'assets/themes.json').read_text(encoding='utf-8'))
    pptx_fonts = data.get('typography', {}).get('pptx', {})
    return (
        pptx_fonts.get('latin', 'BIZ UDPGothic'),
        pptx_fonts.get('ea', 'BIZ UDPGothic'),
        pptx_fonts.get('mono', 'Consolas'),
    )


def solid_style(node, color):
    fill_types = {tag(f'a:{name}') for name in ('noFill', 'solidFill', 'gradFill', 'blipFill', 'pattFill', 'grpFill')}
    for child in list(node):
        if child.tag in fill_types:
            node.remove(child)
    fill = etree.Element(tag('a:solidFill'))
    etree.SubElement(fill, tag('a:srgbClr'), val=color[1:])
    predecessors = ('xfrm', 'prstGeom', 'custGeom') if node.tag == tag('p:spPr') else ('ln',)
    predecessor_tags = {tag(f'a:{name}') for name in predecessors}
    offset = 0
    while offset < len(node) and node[offset].tag in predecessor_tags:
        offset += 1
    node.insert(offset, fill)


def set_theme(master, name, tokens):
    theme = read_master_theme(master)
    theme.set('name', f'slide-studio {name}')
    scheme = theme.find('a:themeElements/a:clrScheme', NS)
    scheme.set('name', name)
    for slot, token in {**SCHEME_TOKENS, 'hlink': 'main', 'folHlink': 'accent'}.items():
        entry = scheme.find(f'a:{slot}', NS)
        entry.remove(entry[0])
        etree.SubElement(entry, tag('a:srgbClr'), val=tokens[token][1:])
    latin_font, ea_font, _ = builtin_fonts()
    fonts = theme.find('a:themeElements/a:fontScheme', NS)
    fonts.set('name', ea_font if latin_font == ea_font else f'{latin_font} / {ea_font}')
    for role in ('majorFont', 'minorFont'):
        group = fonts.find(f'a:{role}', NS)
        group.find('a:latin', NS).set('typeface', latin_font)
        group.find('a:ea', NS).set('typeface', ea_font)
        group.find('a:font[@script="Jpan"]', NS).set('typeface', ea_font)
    master.part.part_related_by(RT.THEME)._blob = etree.tostring(theme, encoding='UTF-8', xml_declaration=True, standalone=True)


def number_style(shape, slide_width, gutter, tokens):
    shape.left, shape.top, shape.width, shape.height = slide_width - gutter - Inches(0.65), Inches(7.02), Inches(0.65), Inches(0.25)
    paragraph = shape.text_frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.RIGHT
    paragraph.font.size = Pt(11)
    paragraph.font.color.rgb = rgb(tokens['muted'])
    shape.text_frame.margin_top = shape.text_frame.margin_bottom = 0


def shape_box(shape, x, y, width, height, *, centered=False):
    shape.left, shape.top, shape.width, shape.height = x, Inches(y), width, Inches(height)
    frame = shape.text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE if centered else MSO_ANCHOR.TOP
    frame.word_wrap = True
    frame.clear()  # Built-in layouts do not ship sample or editor prompt text.


def build_template(name, tokens, output):
    ppt = Presentation()
    ppt.slide_width, ppt.slide_height = SIZE_EMU
    sld_sz = ppt._element.find('p:sldSz', NS)
    if 'type' in sld_sz.attrib:
        del sld_sz.attrib['type']
    master = ppt.slide_masters[0]
    master._element.cSld.set('name', f'slide-studio {name}')
    for i in reversed(range(len(master.slide_layouts))):
        if master.slide_layouts[i].name not in LAYOUT_NAMES:
            master.slide_layouts.remove(master.slide_layouts[i])
    set_theme(master, name, tokens)
    master.background.fill.solid()
    master.background.fill.fore_color.rgb = rgb(tokens['base'])
    gutter = px(tokens['gutter'])
    width = ppt.slide_width - 2 * gutter
    for shape in list(master.placeholders):
        kind = shape.placeholder_format.type
        if kind in (PH.DATE, PH.FOOTER):
            shape._element.getparent().remove(shape._element)
        elif kind == PH.SLIDE_NUMBER:
            number_style(shape, ppt.slide_width, gutter, tokens)
        elif kind == PH.TITLE:
            shape_box(shape, gutter, 0.63, width, 1.0)
        elif kind == PH.BODY:
            shape_box(shape, gutter, 1.82, width, 4.93)
        else:
            shape.text_frame.clear()
    for role, color, size in [('titleStyle', 'main', 28), ('bodyStyle', 'ink', 21), ('otherStyle', 'ink', 18)]:
        style = master._element.find(f'p:txStyles/p:{role}', NS)
        for rpr in style.iter(tag('a:defRPr')):
            rpr.set('sz', str(size * 100))
            solid_style(rpr, tokens[color])
            if role == 'titleStyle':
                rpr.set('b', '1')
        if role == 'otherStyle':
            # Native numeric table cells also select this built-in Latin monospace face explicitly.
            mono = style.find('a:lvl2pPr/a:defRPr/a:latin', NS)
            if mono is not None:
                mono.set('typeface', 'Consolas')
    for layout in master.slide_layouts:
        cover = layout.name == 'Title Slide'
        for shape in list(layout.placeholders):
            fmt = shape.placeholder_format
            if fmt.type in (PH.DATE, PH.FOOTER):
                shape._element.getparent().remove(shape._element)
            elif fmt.type == PH.SLIDE_NUMBER:
                number_style(shape, ppt.slide_width, gutter, tokens)
            elif fmt.idx == 0:
                shape._element.ph.set('type', 'title')
                shape_box(shape, gutter, 2.08 if cover else 0.63, width, 1.25 if cover else 1.0, centered=cover)
            elif fmt.idx == 1:
                shape._element.ph.set('type', 'subTitle' if cover else 'body')
                shape_box(shape, gutter, 3.57 if cover else 1.82, width, 1.65 if cover else 4.93)
    if name in ('formal', 'technical'):
        # MasterShapes has no public add_shape; compute a valid 32-bit positive cNvPr id from spTree only
        # (master.shapes._next_shape_id includes sldLayoutId values >= 2^31 which PowerPoint rejects with 0x80070570).
        existing_ids = [
            int(val) for val in master.shapes._spTree.xpath('.//p:cNvPr/@id')
            if val.isdigit()
        ]
        next_id = max(existing_ids, default=1) + 1
        height = px('3px') if name == 'formal' else px('14px')
        rect = master.shapes._spTree.add_autoshape(
            next_id, 'Master top rule' if name == 'formal' else 'Master top rail',
            'rect', 0, 0, ppt.slide_width, height,
        )
        solid_style(rect.find('p:spPr', NS), tokens['main' if name == 'formal' else 'mainSoft'])
        etree.SubElement(etree.SubElement(rect.find('p:spPr', NS), tag('a:ln')), tag('a:noFill'))
        rect.remove(rect.find('p:style', NS))
    ppt.core_properties.title = f'slide-studio / {name}'
    ppt.core_properties.author = 'slide-studio'
    ppt.core_properties.comments = ''
    save_pptx(ppt, output, 'ja-JP')


def main():
    parser = argparse.ArgumentParser(description='Generate the three token-based built-in PPTX templates.')
    parser.add_argument('--out-dir', type=Path, default=BUILTINS, help='new or empty template directory')
    args = parser.parse_args()
    try:
        themes = load_themes()
        if args.out_dir.exists() and (not args.out_dir.is_dir() or any(args.out_dir.iterdir())):
            raise FileExistsError(f'output must be a new or empty directory: {args.out_dir}')
        args.out_dir.mkdir(parents=True, exist_ok=True)
        for name, tokens in themes.items():
            build_template(name, tokens, args.out_dir / f'{name}.pptx')
    except (OSError, ValueError, KeyError, etree.XMLSyntaxError) as error:
        print(f'Template generation failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
