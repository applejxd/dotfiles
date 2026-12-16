#!/usr/bin/env python3
import argparse
from copy import deepcopy
from io import BytesIO
import json
from math import isfinite
import os
from pathlib import Path
import re
import struct
import sys
import unicodedata
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

sys.dont_write_bytecode = True
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.shapes import MSO_SHAPE, PP_PLACEHOLDER as PH
from pptx.enum.text import PP_ALIGN
from pptx.exc import PackageNotFoundError
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.util import Inches, Pt

from build_html_deck import sanitize_svg
from experience_budget import require_experience
from inspect_pptx_template import NS, parse_xml, read_master_theme, tag, theme_color_scheme
from structured_blocks import (
    boolean_at,
    check_list_items,
    pptx_record,
    read_compare_or_flow,
    read_stat_hero,
    require_no_banned_terms,
)
from validate_themes import COLOR_TOKENS, ROOT, THEME_NAMES, contrast_ratio, validate_themes

BUILTINS = ROOT / 'assets/pptx'
ASPECTS = {'16:9': 16 / 9, '4:3': 4 / 3}
TITLE_TYPES = (PH.TITLE, PH.CENTER_TITLE)
BODY_TYPES = (PH.BODY, PH.OBJECT)
COVER_TYPES = (PH.SUBTITLE, *BODY_TYPES)
SCHEME_TOKENS = dict(dk1='ink', lt1='base', dk2='muted', lt2='surface', accent1='main',
                     accent2='accentFill', accent3='accent', accent4='mainSoft', accent5='accentSoft', accent6='line')
RUN_PROPERTIES = (tag('a:rPr'), tag('a:defRPr'), tag('a:endParaRPr'))
AUTOFIT = (tag('a:noAutofit'), tag('a:normAutofit'), tag('a:spAutoFit'))
EMOJI = re.compile(r'[\U0001F1E6-\U0001F1FF\U0001F300-\U0001F6FF\U0001F7E0-\U0001F7EB'
                   r'\U0001F900-\U0001FAFF\u231A\u231B\u23E9-\u23F3\u23F8-\u23FA'
                   r'\u25FD\u25FE\u2600-\u2604\u2614\u2615\u263A\u2648-\u2653\u267F'
                   r'\u2693\u26A1\u26BD\u26BE\u26C4\u26C5\u26CE\u26D4\u26EA\u26F2\u26F3\u26F5\u26FA\u26FD'
                   r'\u2705\u270A\u270B\u2728\u274C\u274E\u2753-\u2755\u2757\u2795-\u2797\u27B0\u27BF\uFE0F]'
                   r'|[#*0-9]\u20E3')
UNIT_SPACE = re.compile(r'(?<=\d)[ \t]+(?=%|°[CF]|℃|‰|μs|µs|'
                        r'(?:ns|ms|s|min|h|Hz|kHz|MHz|GHz|mm|cm|m|km|mg|g|kg|mL|L|Pa|kPa|MPa|'
                        r'kWh|W|kW|V|A|B|kB|MB|GB|TB|KiB|MiB|GiB)(?![A-Za-z])|'
                        r'(?:円|人|件|分|秒|時|日|年|個|冊|台|本|枚|点|回|倍|割))')


def require(condition, path, expectation):
    if not condition:
        raise ValueError(f'{path} {expectation}')


def load_themes():
    data = json.loads((ROOT / 'assets/themes.json').read_text(encoding='utf-8'))
    errors = validate_themes(data)
    if errors:
        raise ValueError('Invalid theme assets:\n' + '\n'.join(errors))
    return data['themes']


def normalize_text_xml(root, language):
    """Change text properties only; do not reorder the presentation or its relationships."""
    changed = False
    for node in root.iter(tag('a:r'), tag('a:fld')):
        if node.find('a:t', NS) is not None and node.find('a:rPr', NS) is None:
            node.insert(0, etree.Element(tag('a:rPr')))
            changed = True
    for node in root.iter(*RUN_PROPERTIES):
        if node.get('lang') != language:
            node.set('lang', language)
            changed = True
    for body in root.iter(tag('a:bodyPr')):
        existing = [child for child in body if child.tag in AUTOFIT]
        if [child.tag for child in existing] == [AUTOFIT[0]]:
            continue
        for child in existing:
            body.remove(child)
        # CT_TextBodyProperties: prstTxWarp precedes the fit choice; 3D and extLst follow it.
        warp = body.find('a:prstTxWarp', NS)
        body.insert(body.index(warp) + 1 if warp is not None else 0, etree.Element(AUTOFIT[0]))
        changed = True
    return changed


def save_pptx(presentation, path, language):
    root = presentation._element
    notes_masters = [rel.rId for rel in presentation.part.rels.values() if rel.reltype == RT.NOTES_MASTER]
    if notes_masters and root.find('p:notesMasterIdLst', NS) is None:
        # python-pptx 1.0.2 relates a newly created notes master but omits its declaration.
        # Insert a missing declaration only; never move an existing one or rename theme parts.
        require(len(notes_masters) == 1, 'Presentation', 'has ambiguous notes master relationships')
        declaration = etree.Element(tag('p:notesMasterIdLst'))
        etree.SubElement(declaration, tag('p:notesMasterId'), {tag('r:id'): notes_masters[0]})
        root.insert_element_before(declaration, 'p:handoutMasterIdLst', 'p:sldIdLst', 'p:sldSz', 'p:notesSz')
    presentation.core_properties.language = language
    slide_titles = []
    for slide in presentation.slides:
        title_shape = slide.shapes.title
        slide_titles.append(title_shape.text.strip() if title_shape is not None and title_shape.has_text_frame else '')
    notes_count = sum(1 for slide in presentation.slides if slide.has_notes_slide)
    generated, clean = BytesIO(), BytesIO()
    presentation.save(generated)
    with ZipFile(generated) as source, ZipFile(clean, 'w') as destination:
        thumb_parts = {n for n in source.namelist() if n.lower().startswith('docprops/thumbnail.')}
        for name in sorted(source.namelist()):
            if name.endswith('/') or name in thumb_parts:
                continue
            data = source.read(name)
            if name == '_rels/.rels' and thumb_parts:
                rels_root = parse_xml(data)
                for rel in list(rels_root):
                    if rel.get('Type', '').endswith('/metadata/thumbnail'):
                        rels_root.remove(rel)
                data = etree.tostring(rels_root, encoding='UTF-8', xml_declaration=True, standalone=True)
            elif name == '[Content_Types].xml' and thumb_parts:
                ct_root = parse_xml(data)
                for child in list(ct_root):
                    part_name = (child.get('PartName') or '').lstrip('/')
                    if part_name in thumb_parts:
                        ct_root.remove(child)
                data = etree.tostring(ct_root, encoding='UTF-8', xml_declaration=True, standalone=True)
            elif name == 'docProps/app.xml':
                ep = 'http://schemas.openxmlformats.org/officeDocument/2006/extended-properties'
                vt = 'http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes'
                app_root = etree.Element(f'{{{ep}}}Properties', nsmap={None: ep, 'vt': vt})
                etree.SubElement(app_root, f'{{{ep}}}Application').text = 'slide-studio'
                etree.SubElement(app_root, f'{{{ep}}}Slides').text = str(len(presentation.slides))
                etree.SubElement(app_root, f'{{{ep}}}Notes').text = str(notes_count)
                if slide_titles:
                    titles = etree.SubElement(app_root, f'{{{ep}}}TitlesOfParts')
                    vec = etree.SubElement(titles, f'{{{vt}}}vector', size=str(len(slide_titles)), baseType='lpstr')
                    for stitle in slide_titles:
                        etree.SubElement(vec, f'{{{vt}}}lpstr').text = stitle
                data = etree.tostring(app_root, encoding='UTF-8', xml_declaration=True, standalone=True)
            elif name.startswith('ppt/') and name.endswith('.xml'):
                root = parse_xml(data)
                if normalize_text_xml(root, language):
                    data = etree.tostring(root, encoding='UTF-8', xml_declaration=True, standalone=True)
            destination.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    with path.open('xb') as output:
        output.write(clean.getbuffer())


def check_characters(value, path=''):
    if isinstance(value, dict):
        for key, child in value.items():
            check_characters(key, path or '/')
            check_characters(child, f'{path}/{key}')
    elif isinstance(value, list):
        for index, child in enumerate(value):
            check_characters(child, f'{path}/{index}')
    elif isinstance(value, str):
        require(not EMOJI.search(value), path, 'must not contain emoji')
        require(not any((unicodedata.category(char) in ('Cc', 'Cs') and char not in '\t\n\r')
                        or char in '\ufffe\uffff' for char in value), path,
                'must not contain invalid control characters or XML code points')


def text(value, path):
    require(isinstance(value, str) and value.strip(), path, 'must be a non-empty string')
    return UNIT_SPACE.sub('\u00a0', value.strip())


def number(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def text_or_number(value, path):
    return str(value) if number(value) else text(value, path)


def array(value, path, *, empty=False):
    require(isinstance(value, list) and (empty or value), path,
            'must be an array' if empty else 'must be a non-empty array')
    return value


def index_at(value, length, path):
    require(type(value) is int and 0 <= value < length, path, 'must be a valid zero-based index')
    return value


def image_dimensions_bytes(raw):
    if raw[:8] == b'\x89PNG\r\n\x1a\n' and len(raw) >= 24 and raw[12:16] == b'IHDR':
        w, h = struct.unpack('>II', raw[16:24])
        return (w, h) if w > 0 and h > 0 else None
    if raw[:2] == b'\xff\xd8':
        i = 2
        n = len(raw)
        while i + 1 < n:
            if raw[i] != 0xFF:
                break
            while i < n and raw[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = raw[i]
            i += 1
            if marker in (0x01, 0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack('>H', raw[i:i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3) and seg_len >= 7:
                h, w = struct.unpack('>HH', raw[i + 3:i + 7])
                return (w, h) if w > 0 and h > 0 else None
            i += seg_len
    return None


def image_dimensions(path):
    return image_dimensions_bytes(path.read_bytes())


def resolve_image(raw_path, path_label, base_dir):
    require(isinstance(raw_path, str) and raw_path.strip(), path_label, 'must be a non-empty file path')
    candidate = Path(raw_path.strip())
    if not candidate.is_absolute() and base_dir is not None:
        candidate = (base_dir / candidate).resolve()
    else:
        candidate = candidate.resolve()
    require(candidate.is_file(), path_label, f'image file does not exist: {raw_path}')
    require(candidate.suffix.lower() in ('.png', '.jpg', '.jpeg'), path_label, 'only PNG and JPEG images are supported')
    dims = image_dimensions(candidate)
    require(dims is not None and dims[0] >= 64 and dims[1] >= 64, path_label,
            'image must be a valid PNG or baseline/progressive JPEG with dimensions at least 64x64 px')
    return candidate, dims[0], dims[1]


def typst_svg_source(resolved_svg, bg):
    return (
        f'#set page(width: auto, height: auto, margin: 4pt, fill: rgb("{bg}"))\n'
        f'#image(bytes({json.dumps(resolved_svg, ensure_ascii=False)}), format: "svg", width: 960pt)\n'
    )


def render_svg_to_png_bytes(sanitized_svg, palette):
    try:
        import typst
    except ImportError as error:
        raise ValueError('svg blocks in PPTX require typst==0.15.2 (uv run --with typst==0.15.2)') from error
    def replace_var(match):
        token = match.group(1)
        if token in COLOR_TOKENS and token in palette:
            return palette[token]
        return match.group(0)
    resolved = re.sub(r'var\(--([A-Za-z0-9_-]+)\)', replace_var, sanitized_svg)
    resolved = resolved.replace('font-family="inherit"', 'font-family="BIZ UDPGothic, Noto Sans CJK JP, sans-serif"')
    if 'font-family=' not in resolved:
        resolved = resolved.replace('<svg ', '<svg font-family="BIZ UDPGothic, Noto Sans CJK JP, sans-serif" ', 1)
    resolved = resolved.replace('ns0:', '').replace('xmlns:ns0=', 'xmlns=')
    if 'xmlns=' not in resolved:
        resolved = resolved.replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    bg = palette.get('base', '#FFFFFF')
    typ_src = typst_svg_source(resolved, bg)
    font_dir_env = os.environ.get('SLIDE_STUDIO_FONT_DIR')
    candidate_font_dir = Path(font_dir_env) if font_dir_env else (Path.cwd() / '.tmp/fonts/slide-studio')
    font_paths = [candidate_font_dir] if candidate_font_dir.is_dir() else []
    try:
        png = typst.compile(typ_src.encode('utf-8'), format='png', ppi=192, font_paths=font_paths)
    except Exception as error:
        raise ValueError(f'svg could not be rasterized: {error}') from error
    if isinstance(png, list):
        png = png[0]
    dims = image_dimensions_bytes(png)
    require(dims is not None and dims[0] >= 64 and dims[1] >= 64, 'svg', 'failed to rasterize SVG to a valid PNG')
    return png, dims[0], dims[1]


def svg_viewbox_aspect(sanitized_svg, path):
    match = re.search(r'viewBox="([^"]+)"', sanitized_svg)
    require(match is not None, f'{path}/svg', 'root <svg> must specify viewBox')
    raw_parts = [p for p in re.split(r'[\s,]+', match.group(1).strip()) if p]
    try:
        parts = [float(p) for p in raw_parts]
    except ValueError as error:
        raise ValueError(f'{path}/svg viewBox must contain four finite numbers') from error
    require(len(parts) == 4 and all(isfinite(v) for v in parts) and parts[2] > 0 and parts[3] > 0,
            f'{path}/svg', 'viewBox must specify positive width and height')
    return parts[2], parts[3]


def read_blocks(blocks, path, *, in_column=False, boxless=False, base_dir=None):
    result = []
    for i, block in enumerate(array(blocks, path, empty=not in_column)):
        at = f'{path}/{i}'
        require(isinstance(block, dict), at, 'must be an object')
        kind = block.get('type')
        if kind == 'paragraph':
            role = block.get('role')
            require(role in (None, 'caption'), f'{at}/role', 'must be caption when specified')
            data = (text(block.get('text'), f'{at}/text'), role)
        elif kind == 'bullets':
            ordered = boolean_at(block, 'ordered', at)
            raw_items = array(block.get('items'), f'{at}/items')
            parsed = [text(item, f'{at}/items/{j}') for j, item in enumerate(raw_items)]
            check_list_items(parsed, f'{at}/items', ordered=ordered)
            data = (parsed, ordered)
        elif kind == 'kpi':
            data = (text(block.get('label'), f'{at}/label'), text_or_number(block.get('value'), f'{at}/value'),
                    boolean_at(block, 'boxless', at) or boxless)
        elif kind in ('compare', 'flow'):
            data = read_compare_or_flow(block, at, text)
        elif kind == 'stat_hero':
            data = read_stat_hero(block, at, text, text_or_number)
        elif kind == 'table':
            headers = [text(cell, f'{at}/headers/{j}') for j, cell in
                       enumerate(array(block.get('headers'), f'{at}/headers'))]
            raw_rows = array(block.get('rows'), f'{at}/rows')
            rows = []
            for j, row in enumerate(raw_rows):
                require(isinstance(row, list) and len(row) == len(headers), f'{at}/rows/{j}',
                        'must match the header column count')
                rows.append([text_or_number(cell, f'{at}/rows/{j}/{k}') for k, cell in enumerate(row)])
            if 'numeric_columns' in block:
                numeric = {index_at(j, len(headers), f'{at}/numeric_columns')
                           for j in array(block['numeric_columns'], f'{at}/numeric_columns', empty=True)}
            else:
                numeric = {index for index, column in enumerate(zip(*raw_rows)) if all(map(number, column))}
            highlight = index_at(block['highlight_row'], len(rows), f'{at}/highlight_row') if 'highlight_row' in block else None
            caption = text(block['caption'], f'{at}/caption') if 'caption' in block else None
            data = (headers, rows, numeric, highlight, caption)
        elif kind == 'bar_chart':
            items = []
            for j, item in enumerate(array(block.get('items'), f'{at}/items')):
                where = f'{at}/items/{j}'
                require(isinstance(item, dict), where, 'must be an object')
                value, highlight = item.get('value'), item.get('highlight', False)
                require(number(value) and 0 <= value <= sys.float_info.max / 2, f'{where}/value',
                        'must be a finite non-negative chart value')
                require(type(highlight) is bool, f'{where}/highlight', 'must be a boolean')
                items.append((text(item.get('label'), f'{where}/label'), value, highlight))
            require(sum(highlight for _, _, highlight in items) <= 1, f'{at}/items', 'may highlight at most one bar')
            data = (text(block.get('label'), f'{at}/label'), items)
        elif kind == 'image':
            img_path, px_w, px_h = resolve_image(block.get('path'), f'{at}/path', base_dir)
            alt = text(block.get('alt'), f'{at}/alt')
            caption = text(block['caption'], f'{at}/caption') if 'caption' in block else None
            max_h_in = block.get('max_height_in', 3.0)
            require(number(max_h_in) and 0.8 <= float(max_h_in) <= 5.0, f'{at}/max_height_in',
                    'must be between 0.8 and 5.0 inches')
            data = (img_path, px_w, px_h, alt, caption, float(max_h_in))
        elif kind == 'svg':
            sanitized = sanitize_svg(block.get('svg'), at)
            vb_w, vb_h = svg_viewbox_aspect(sanitized, at)
            caption = text(block['label'], f'{at}/label') if 'label' in block else (
                text(block['caption'], f'{at}/caption') if 'caption' in block else None
            )
            alt = text(block['alt'], f'{at}/alt') if 'alt' in block else (caption or '構造図')
            max_h_in = block.get('max_height_in', 3.6)
            require(number(max_h_in) and 0.8 <= float(max_h_in) <= 5.0, f'{at}/max_height_in',
                    'must be between 0.8 and 5.0 inches')
            data = (sanitized, vb_w, vb_h, alt, caption, float(max_h_in))
        elif kind == 'two_column' and not in_column:
            open_columns = boolean_at(block, 'boxless', at)
            data = tuple(read_blocks(block.get(side), f'{at}/{side}', in_column=True, boxless=open_columns,
                                     base_dir=base_dir) for side in ('left', 'right'))
        else:
            raise ValueError(f'{at}/type is unknown or not permitted in a column: {kind!r}')
        result.append((kind, data))
    return result


def placeholder(shapes, types, preferred_idx):
    candidates = [s for s in shapes if s.has_text_frame and s.placeholder_format.type in types]
    return min(candidates, key=lambda s: (s.placeholder_format.idx != preferred_idx,
                                        types.index(s.placeholder_format.type), s.placeholder_format.idx), default=None)


def choose_layout(ppt, kind, needs_body):
    body_types = COVER_TYPES if kind == 'title' else BODY_TYPES
    layouts = []
    for master in ppt.slide_masters:
        for layout in master.slide_layouts:
            title = placeholder(layout.placeholders, TITLE_TYPES, 0)
            body = placeholder(layout.placeholders, body_types, 1)
            if title is None or (needs_body and body is None):
                continue
            layout_type = layout._element.get('type')
            if kind == 'title':
                rank = (layout.name != 'Title Slide', layout_type != 'title',
                        body is None or body.placeholder_format.type != PH.SUBTITLE)
            else:
                rank = (layout.name != 'Title and Content', layout_type not in ('obj', 'tx'),
                        layout_type == 'title', body is None, -(body.width * body.height) if body is not None else 0)
            layouts.append((rank, layout, title, body))
    require(bool(layouts), 'Template', f'needs a {kind} layout with a title' + (' and body placeholder' if needs_body else ''))
    _, layout, title, body = min(layouts, key=lambda item: item[0])
    return layout, title, body


def slide_placeholder(slide, layout_shape):
    fmt = layout_shape.placeholder_format
    clone = slide.placeholders[fmt.idx]  # python-pptx SlidePlaceholders indexes by p:ph/@idx
    require(clone.placeholder_format.type == fmt.type, 'Template', f'placeholder idx {fmt.idx} has an unexpected type')
    return clone


def remove_sample_slides(ppt):
    slides = ppt.slides._sldIdLst
    if not len(slides):
        return
    sample_rids = {slide.rId for slide in slides}
    sample_parts = {ppt.part.related_part(rid) for rid in sample_rids}
    # Custom shows and sections refer to slide IDs that will be removed or reused.
    custom_shows = ppt._element.find('p:custShowLst', NS)
    if custom_shows is not None:
        ppt._element.remove(custom_shows)
    extensions = ppt._element.find('p:extLst', NS)
    if extensions is not None:
        for extension in list(extensions):
            if extension.find('{http://schemas.microsoft.com/office/powerpoint/2010/main}sectionLst') is not None:
                extensions.remove(extension)
    for slide in list(slides):
        slides.remove(slide)
    for rid in sample_rids:
        ppt.part.drop_rel(rid)
    require(sample_parts.isdisjoint(ppt.part.package.iter_parts()), 'Template',
            'a retained part links to a removed sample slide; remove that link from the template first')


def slide_number(slide, layout, position):
    shape = placeholder(layout.placeholders, (PH.SLIDE_NUMBER,), 12)
    if shape is None:
        return
    clone = deepcopy(shape._element)
    nv = clone.find('p:nvSpPr/p:cNvPr', NS)
    existing_ids = [
        int(val) for val in slide.shapes._spTree.xpath('.//p:cNvPr/@id')
        if val.isdigit()
    ]
    nv.set('id', str(max(existing_ids, default=1) + 1))
    body = clone.find('p:txBody', NS)
    for para in body.findall('a:p', NS):
        body.remove(para)
    paragraph = etree.SubElement(body, tag('a:p'))
    original_style = shape._element.find('p:txBody/a:p/a:pPr', NS)
    if original_style is not None:
        paragraph.append(deepcopy(original_style))
    field = etree.SubElement(paragraph, tag('a:fld'), type='slidenum',
                             id='{' + str(uuid5(NAMESPACE_URL, f'slide-studio/slide-number/{position}')).upper() + '}')
    etree.SubElement(field, tag('a:t')).text = str(position)
    slide.shapes._spTree.insert_element_before(clone, 'p:extLst')


def slide_palette(master, themes):
    theme = read_master_theme(master)
    scheme = theme_color_scheme(theme)
    name = theme.get('name', '').removeprefix('slide-studio ')
    if theme.get('name', '').startswith('slide-studio ') and name in themes:
        # The embedded scheme controls colors even when the same asset is passed via --template.
        return {**themes[name], **{token: '#' + scheme[slot] for slot, token in SCHEME_TOKENS.items()}}
    base, ink, main, fill = ('#' + scheme.get(slot, fallback) for slot, fallback in
                             [('lt1', 'FFFFFF'), ('dk1', '222222'), ('accent1', '222222'), ('accent2', '555555')])
    soft = '#' + scheme.get('lt2', base[1:])
    dk2 = '#' + scheme['dk2'] if 'dk2' in scheme else None
    if dk2 and dk2.upper() != ink.upper() and contrast_ratio(dk2, base) >= 4.5:
        muted = dk2
    else:
        muted = '#64748B' if contrast_ratio('#64748B', base) >= 4.5 else ink
    accent = fill if min(contrast_ratio(fill, base), contrast_ratio(fill, soft)) >= 4.5 else ink
    return dict(base=base, ink=ink, main=main, muted=muted, accent=accent, accentFill=fill,
                accentSoft=soft, mainSoft=soft, line=muted, structure='custom', radius='0px', blockGap='24px')


def rgb(color):
    return RGBColor.from_string(color.removeprefix('#'))


def px(length):
    return int(length.removesuffix('px')) * 9525


def write_paragraph(para, text, *, bullets=False, ordered=False, size=None, color=None, bold=None, mono=False, right=False,
                    retain_alignment=False, bullet_spacing=10):
    if not retain_alignment:
        para.alignment = PP_ALIGN.RIGHT if right else PP_ALIGN.LEFT
        properties = para._p.get_or_add_pPr()
        if bullets and ordered:
            bullet = etree.Element(tag('a:buAutoNum'), type='arabicPeriod')
        elif bullets:
            bullet = etree.Element(tag('a:buChar'), char='•')
        else:
            bullet = etree.Element(tag('a:buNone'))
        properties.insert_element_before(bullet, 'a:tabLst', 'a:defRPr', 'a:extLst')
        if bullets:
            properties.set('marL', str(Pt(22 if ordered else 18)))
            properties.set('indent', str(-Pt(18 if ordered else 15)))
            para.line_spacing = 1.18
            para.space_after = Pt(bullet_spacing)
    for i, entry in enumerate(text.split('\n')):
        if i:
            para.add_line_break()
        run = para.add_run()
        run.text = entry
        if size is not None:
            run.font.size = Pt(size)
        if color:
            run.font.color.rgb = rgb(color)
        if bold is not None:
            run.font.bold = bold
        if mono:
            run.font.name = 'Consolas'


def write_text(frame, lines, **style):
    frame.clear()
    for index, line in enumerate(lines):
        para = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        write_paragraph(para, line, **style)


def text_box(slide, box, lines, **style):
    frame = slide.shapes.add_textbox(*box).text_frame
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.word_wrap = True
    write_text(frame, lines, **style)
    return frame


def panel(slide, box, palette):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, *box)
    shape.adjustments[0] = min(px(palette['radius']) / min(box[2:]), 0.5)
    shape.fill.solid()
    shape.fill.fore_color.rgb = rgb(palette['mainSoft'])
    shape.line.fill.background()
    shape._element.find('p:style/a:effectRef', NS).set('idx', '0')
    return shape


def text_height(content, width, size):
    # A packing estimate, not a rendered text-fit check; the supplied template sets the region.
    line_width = max(width / Pt(size), 1)
    lines = 0
    for part in content.split('\n'):
        used = sum(1 if unicodedata.east_asian_width(char) in ('W', 'F') else 0.57 for char in part)
        lines += max(1, int(-(-used // line_width)))
    return Pt(size * 1.4 * lines)


def compare_or_flow_geometry(kind, data, width):
    groups, caption = data
    gutter = Pt(30 if kind == 'flow' else 28)
    column_w = (width - gutter * (len(groups) - 1)) // len(groups)
    require(column_w > Pt(36), 'Template', f'body region is too narrow for {kind}')
    label_h = max((text_height(label, column_w, 15) + Pt(4) for label, *_ in groups if label), default=0)
    title_h = max(text_height(title, column_w, 21) for _, title, _, _, _ in groups) + Pt(8)
    items_h = max(sum(text_height(item, column_w - Pt(22 if ordered else 18), 18) + Pt(5) for item in items)
                  for _, _, items, _, ordered in groups)
    caption_h = text_height(caption, width, 14) + Pt(8) if caption else 0
    return column_w, gutter, label_h, title_h, items_h, caption_h


def stat_hero_geometry(data, width):
    stats, items, summary, caption = data
    gutter = Pt(24)
    column_w = (width - gutter * (len(stats) - 1)) // len(stats)
    require(column_w > Pt(36), 'Template', 'body region is too narrow for stat_hero')
    value_h = max(text_height(value, column_w, 40) for value, _, _ in stats) + Pt(3)
    label_h = max(text_height(label, column_w, 17) for _, label, _ in stats)
    conclusions_h = (sum(text_height(item, width - Pt(18), 19) + Pt(5) for item in items) if items else
                     text_height(summary, width, 19) if summary else 0)
    caption_h = text_height(caption, width, 14) + Pt(8) if caption else 0
    return column_w, gutter, value_h, label_h, conclusions_h + Pt(12) if conclusions_h else 0, caption_h


def block_height(kind, data, width, gap):
    if kind == 'paragraph':
        content, role = data
        size = 14 if role == 'caption' else 20
        return text_height(content, width, size) + Pt(3)
    if kind == 'bullets':
        lines, ordered = data
        extra = Pt(10) * max(0, len(lines) - 1)
        return sum(text_height(line, width - Pt(22 if ordered else 18), 20) for line in lines) + extra + Pt(3)
    if kind == 'kpi':
        label, value, boxless = data
        if boxless:
            return text_height(label, width, 17) + Pt(6) + text_height(value, width, 29)
        label_h = text_height(label, max(width - Pt(20), Pt(36)), 17) + Pt(6)
        return label_h + Pt(44) + Pt(20)
    if kind in ('compare', 'flow'):
        return sum(compare_or_flow_geometry(kind, data, width)[2:])
    if kind == 'stat_hero':
        return sum(stat_hero_geometry(data, width)[2:])
    if kind == 'table':
        headers, rows, _, _, caption = data
        cap_h = text_height(caption, width, 15) + Pt(6) if caption else 0
        return sum(table_row_height(row, width, compact=len(rows) >= 5) for row in [headers, *rows]) + cap_h
    if kind == 'bar_chart':
        label_h = text_height(data[0], width, 15) + Pt(6)
        return Inches(max(1.45, 0.48 * len(data[1]) + 0.65)) + label_h
    if kind in ('image', 'svg'):
        _, px_w, px_h, _, caption, max_h_in = data
        cap_h = text_height(caption, width, 15) + Pt(6) if caption else 0
        fit_h = min(Inches(max_h_in), int(width * px_h / px_w))
        return fit_h + cap_h
    if kind == 'section':
        return Pt(28)
    if kind == 'two_column':
        return max(sequence_height(column, (width - gap) // 2, gap) for column in data)
    raise ValueError(f'Unsupported block: {kind}')


def sequence_height(blocks, width, gap):
    return sum(block_height(kind, data, width, gap) for kind, data in blocks) + max(0, len(blocks) - 1) * gap


def render_compare_or_flow(slide, box, kind, data, palette):
    x, y, width, _ = box
    groups, caption = data
    column_w, gutter, label_h, title_h, items_h, caption_h = compare_or_flow_geometry(kind, data, width)
    for i, (label, title, items, highlight, ordered) in enumerate(groups):
        left = x + i * (column_w + gutter)
        if label:
            text_box(slide, (left, y, column_w, label_h), [label], size=15, color=palette['muted'], bold=True)
        text_box(slide, (left, y + label_h, column_w, title_h), [title], size=21, bold=True,
                 color=palette['accent' if highlight else 'main'])
        text_box(slide, (left, y + label_h + title_h, column_w, items_h), items, size=18, color=palette['ink'],
                 bullets=True, ordered=ordered, bullet_spacing=5)
        if i and kind == 'flow':
            text_box(slide, (left - gutter + Pt(4), y + label_h, gutter - Pt(10), Pt(26)), ['→'],
                     size=18, color=palette['muted'])
    if caption:
        text_box(slide, (x, y + label_h + title_h + items_h + Pt(8), width, caption_h - Pt(8)),
                 [caption], size=14, color=palette['muted'])


def render_stat_hero(slide, box, data, palette):
    x, y, width, _ = box
    stats, items, summary, caption = data
    column_w, gutter, value_h, label_h, conclusions_h, caption_h = stat_hero_geometry(data, width)
    for i, (value, label, highlight) in enumerate(stats):
        left = x + i * (column_w + gutter)
        text_box(slide, (left, y, column_w, value_h), [value], size=40, bold=True,
                 color=palette['accent' if highlight else 'main'])
        text_box(slide, (left, y + value_h, column_w, label_h), [label], size=17, color=palette['muted'])
    y += value_h + label_h
    if conclusions_h:
        text_box(slide, (x, y + Pt(12), width, conclusions_h - Pt(12)), items or [summary], size=19,
                 color=palette['ink'], bullets=bool(items), bullet_spacing=5)
    if caption:
        text_box(slide, (x, y + conclusions_h + Pt(8), width, caption_h - Pt(8)), [caption], size=14,
                 color=palette['muted'])


def table_row_height(row, width, *, compact):
    size = 15 if compact else 17
    return max(text_height(cell, width // len(row) - Pt(14.4), size) for cell in row) + Pt(6 if compact else 9)


def render_table(slide, box, data, palette):
    x, y, w, h = box
    headers, rows, numeric, highlight, caption = data
    if caption:
        cap_h = text_height(caption, w, 15) + Pt(6)
        text_box(slide, (x, y, w, cap_h), [caption], size=15, color=palette['main'], bold=True)
        y += cap_h
        h -= cap_h
    compact = len(rows) >= 5
    rows = [headers, *rows]
    table = slide.shapes.add_table(len(rows), len(headers), x, y, w, h).table
    table.first_row = table.horz_banding = False
    for i, values in enumerate(rows):
        table.rows[i].height = table_row_height(values, w, compact=compact)
        marked = i > 0 and i - 1 == highlight
        for j, value in enumerate(values):
            cell = table.cell(i, j)
            cell.margin_top = cell.margin_bottom = Pt(2.5 if compact else 4)
            cell.fill.solid()
            header_color = palette['main'] if contrast_ratio(palette['base'], palette['main']) >= 4.5 else None
            cell.fill.fore_color.rgb = rgb((header_color or palette['base']) if i == 0 else
                                           palette['accentSoft'] if marked else palette['base'])
            color = (palette['base'] if header_color else palette['main']) if i == 0 else (
                palette['accent'] if marked and j == 0 else palette['ink'])
            write_text(cell.text_frame, [value], size=15 if compact else 17, color=color, bold=i == 0 or (marked and j == 0),
                       right=j in numeric, mono=i > 0 and j in numeric and palette['structure'] != 'custom')
            properties = cell._tc.get_or_add_tcPr()
            for side in ('L', 'R', 'T', 'B', 'TlToBr', 'BlToTr'):
                line = etree.Element(tag('a:ln' + side), w=str(Pt(0.75)))
                if side == 'B':
                    fill = etree.SubElement(line, tag('a:solidFill'))
                    etree.SubElement(fill, tag('a:srgbClr'), val=palette['line'][1:])
                else:
                    etree.SubElement(line, tag('a:noFill'))
                properties.insert(properties.index(properties.find('a:solidFill', NS)), line)


def render_chart(slide, box, data, palette):
    x, y, w, h = box
    label, items = data
    label_h = text_height(label, w, 15) + Pt(6)
    text_box(slide, (x, y, w, label_h), [label], size=15, color=palette['main'], bold=True)
    # Reverse items so the first item sits at the top of a horizontal bar chart while keeping
    # standard minMax + autoZero axes (avoids PowerPoint crossing/inversion bugs with maxMin + crosses=max).
    ordered = list(reversed(items))
    source = CategoryChartData()
    source.categories = [name for name, _, _ in ordered]
    source.add_series(label, [value for _, value, _ in ordered])
    chart = slide.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, x, y + label_h, w, h - label_h, source).chart
    chart.has_title = False
    chart.has_legend = False
    plot = chart.plots[0]
    plot.vary_by_categories = False
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.show_value = True
    labels.position = XL_LABEL_POSITION.OUTSIDE_END
    labels.font.size = Pt(14)
    chart.category_axis.major_tick_mark = XL_TICK_MARK.NONE
    chart.category_axis.tick_labels.font.size = Pt(14)
    chart.value_axis.minimum_scale = 0
    maximum = max(value for _, value, _ in ordered)
    chart.value_axis.maximum_scale = maximum * 1.25 if maximum else 1
    chart.value_axis.tick_labels.font.size = Pt(11)
    chart.value_axis.has_major_gridlines = False
    series = chart.series[0]
    series.invert_if_negative = False
    series.format.fill.solid()
    series.format.fill.fore_color.rgb = rgb(palette['muted'])
    series.format.line.fill.background()
    for point, (_, _, highlighted) in zip(series.points, ordered):
        point.format.fill.solid()
        point.format.fill.fore_color.rgb = rgb(palette['accentFill'] if highlighted else palette['muted'])
        point.format.line.fill.background()
    # Normalize negative python-pptx chart axis IDs to positive 32-bit unsigned integers (CT_UnsignedInt).
    chart_el = chart._chartSpace
    id_map = {}
    for node in chart_el.xpath('.//c:axId | .//c:crossAx'):
        old_id = node.get('val')
        if old_id and old_id.lstrip('-').isdigit() and int(old_id) <= 0:
            if old_id not in id_map:
                id_map[old_id] = str(100001 + len(id_map))
            node.set('val', id_map[old_id])


def render_image(slide, box, data, palette):
    x, y, w, h = box
    img_source, px_w, px_h, alt, caption, _ = data
    cap_h = text_height(caption, w, 15) + Pt(6) if caption else 0
    avail_h = h - cap_h
    scale = min(w / px_w, avail_h / px_h)
    draw_w, draw_h = int(px_w * scale), int(px_h * scale)
    left = x + (w - draw_w) // 2
    top = y + (avail_h - draw_h) // 2
    source = img_source if isinstance(img_source, BytesIO) else str(img_source)
    pic = slide.shapes.add_picture(source, left, top, width=draw_w, height=draw_h)
    nv = pic._element.find('p:nvPicPr/p:cNvPr', NS)
    if nv is not None:
        nv.set('descr', alt)
    if caption:
        text_box(slide, (x, y + avail_h + Pt(3), w, cap_h - Pt(3)), [caption], size=15, color=palette['muted'])


def render_svg_block(slide, box, data, palette):
    sanitized, _, _, alt, caption, max_h_in = data
    png_bytes, px_w, px_h = render_svg_to_png_bytes(sanitized, palette)
    render_image(slide, box, (BytesIO(png_bytes), px_w, px_h, alt, caption, max_h_in), palette)


def render_section(slide, box, data, palette):
    labels, active = data
    if palette['structure'] not in ('technical', 'casual'):
        text_box(slide, box, ['  /  '.join(labels)], size=15, color=palette['main'], bold=True)
        return
    x, y, width, height = box
    gap = Pt(6)
    tab_width = min(Inches(2.15), (width - gap * (len(labels) - 1)) // len(labels))
    require(tab_width > Pt(30), 'Template', 'body region is too narrow for the section tabs')
    for i, label in enumerate(labels):
        tab_box = (x + (tab_width + gap) * i, y, tab_width, height)
        tab = panel(slide, tab_box, palette)
        frame = tab.text_frame
        frame.margin_top = Pt(4)
        frame.margin_bottom = 0
        write_text(frame, [label], size=14, color=palette['main'], bold=i == active)
        if palette['structure'] == 'technical' and i == active:
            tab.fill.fore_color.rgb = rgb(palette['main'])
            frame.paragraphs[0].runs[0].font.color.rgb = rgb(palette['base'])


def render_blocks(slide, box, blocks, palette, *, body=None, center=True):
    x, y, width, total_box_h = box
    gap = px(palette['blockGap'])
    leading_section = blocks and blocks[0][0] == 'section'
    if center and not leading_section:
        used_h = sequence_height(blocks, width, gap)
        if used_h < total_box_h:
            y += int((total_box_h - used_h) * 0.30)
    for idx, (kind, data) in enumerate(blocks):
        height = block_height(kind, data, width, gap)
        if idx == 0 and leading_section:
            render_section(slide, (x, y, width, height), data, palette)
            y += height + gap
            rest = blocks[1:]
            if center and rest:
                rem_h = max(total_box_h - (height + gap), 0)
                used_rest = sequence_height(rest, width, gap)
                if used_rest < rem_h:
                    y += int((rem_h - used_rest) * 0.30)
            continue
        area = (x, y, width, height)
        if kind in ('paragraph', 'bullets'):
            if kind == 'paragraph':
                content, role = data
                lines = [content]
                ordered = False
                size = 14 if role == 'caption' else (20 if palette['structure'] != 'custom' else None)
                color = palette['muted'] if role == 'caption' else palette['ink']
            else:
                lines, ordered = data
                size = 20 if palette['structure'] != 'custom' else None
                color = palette['ink']
            if body is not None:
                body.left, body.top, body.width, body.height = area
                frame = body.text_frame
                frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
                write_text(frame, lines, bullets=kind == 'bullets', ordered=ordered, size=size,
                           color=palette['muted'] if kind == 'paragraph' and role == 'caption' else None)
            else:
                text_box(slide, area, lines, size=size or 20, color=color, bullets=kind == 'bullets', ordered=ordered)
        elif kind == 'table':
            render_table(slide, area, data, palette)
        elif kind in ('compare', 'flow'):
            render_compare_or_flow(slide, area, kind, data, palette)
        elif kind == 'stat_hero':
            render_stat_hero(slide, area, data, palette)
        elif kind == 'bar_chart':
            render_chart(slide, area, data, palette)
        elif kind == 'image':
            render_image(slide, area, data, palette)
        elif kind == 'svg':
            render_svg_block(slide, area, data, palette)
        elif kind == 'kpi':
            label, value, boxless = data
            pad = Pt(10) if not boxless and palette['structure'] in ('casual', 'technical', 'formal') else 0
            if pad:
                panel(slide, area, palette)
            inner_w = max(width - 2 * pad, Pt(36))
            label_h = text_height(label, inner_w, 17) + Pt(6)
            text_box(slide, (x + pad, y + pad, inner_w, label_h), [label], size=17,
                     color=palette['main'], bold=True)
            value_h = text_height(value, inner_w, 29) if boxless else Pt(40)
            text_box(slide, (x + pad, y + pad + label_h, inner_w, value_h), [value], size=29,
                     color=palette['ink'], bold=True)
        elif kind == 'two_column':
            column_width = (width - gap) // 2
            require(column_width > Pt(36), 'Template', 'body region is too narrow for two columns')
            for i, column in enumerate(data):
                render_blocks(
                    slide,
                    (x + i * (column_width + gap), y, column_width, height),
                    column,
                    palette,
                    center=False,
                )
        elif kind == 'section':
            render_section(slide, area, data, palette)
        body = None
        y += height + gap


def fill_slide(ppt, record, position, themes, path, *, base_dir=None):
    kind = record.get('kind', 'content')
    require(kind in ('title', 'content'), f'{path}/kind', 'must be title or content')
    title = text(record.get('title'), f'{path}/title')
    notes = text(record['notes'], f'{path}/notes') if 'notes' in record and record['notes'] != '' else None
    if kind == 'title':
        require('blocks' not in record, f'{path}/blocks', 'is not supported on title slides')
        subtitle = [text(record[key], f'{path}/{key}') for key in ('eyebrow', 'subtitle') if key in record]
        meta_items = [text(item, f'{path}/meta_items/{i}') for i, item in
                      enumerate(array(record.get('meta_items', []), f'{path}/meta_items', empty=True))]
        if meta_items:
            subtitle.append('  ·  '.join(meta_items))
        blocks = []
    else:
        subtitle = []
        blocks = read_blocks(record.get('blocks'), f'{path}/blocks', base_dir=base_dir)
        tabs = [text(item, f'{path}/tabs/{i}') for i, item in enumerate(array(record['tabs'], f'{path}/tabs'))] if 'tabs' in record else []
        active = index_at(record.get('active_tab', 0), len(tabs), f'{path}/active_tab') if tabs or 'active_tab' in record else 0
        section = text(record['section'], f'{path}/section') if 'section' in record else None
        if tabs or section:
            blocks.insert(0, ('section', (tabs or [section], active)))
    layout, layout_title, layout_body = choose_layout(ppt, kind, bool(blocks or subtitle))
    slide = ppt.slides.add_slide(layout)
    slide._element.cSld.set('name', record['id'].strip())
    title_shape = slide_placeholder(slide, layout_title)
    write_text(title_shape.text_frame, title.split('\n'), retain_alignment=True)
    body = slide_placeholder(slide, layout_body) if layout_body is not None else None
    if subtitle:
        write_text(body.text_frame, subtitle, retain_alignment=True)
    if blocks:
        palette = slide_palette(layout.slide_master, themes)
        x, y, width, height = (body.left, body.top, body.width, body.height)
        require(width > Pt(36) and height > 0, path, 'template body placeholder has no usable content region')
        ordered_blocks = sum(1 for k, d in blocks if k == 'bullets' and d[1])
        if all(kind in ('paragraph', 'bullets') for kind, _ in blocks) and ordered_blocks <= 1:
            # Keep the pane and its default body type styling for plain text.
            frame = body.text_frame
            frame.clear()
            para = frame.paragraphs[0]
            for block_kind, data in blocks:
                if block_kind == 'paragraph':
                    content, role = data
                    if para.text:
                        para = frame.add_paragraph()
                    write_paragraph(para, content, bullets=False,
                                    size=14 if role == 'caption' else None,
                                    color=palette['muted'] if role == 'caption' else None)
                else:
                    lines, ordered = data
                    for line in lines:
                        if para.text:
                            para = frame.add_paragraph()
                        write_paragraph(para, line, bullets=True, ordered=ordered)
        else:
            gap = px(palette['blockGap'])
            require(sequence_height(blocks, width, gap) <= height, path,
                    'blocks exceed the template body region; shorten the content or split the slide')
            render_blocks(slide, (x, y, width, height), blocks, palette, body=body)
    for shape in list(slide.placeholders):
        if shape.has_text_frame and not shape.text:
            shape._element.getparent().remove(shape._element)
    slide_number(slide, layout, position)
    if notes is not None:
        frame = slide.notes_slide.notes_text_frame
        require(frame is not None, path, 'template notes master has no body placeholder for notes')
        frame.text = notes


def build_deck(deck, output, template=None, *, base_dir=None):
    require(isinstance(deck, dict) and isinstance(deck.get('meta'), dict), '/meta', 'must be an object')
    check_characters(deck)
    require_no_banned_terms(deck)
    meta = deck['meta']
    title = text(meta.get('title'), '/meta/title')
    language = meta.get('language')
    require(isinstance(language, str) and re.fullmatch(r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*', language),
            '/meta/language', 'must be a language tag such as ja or en-US')
    if language.lower().split('-')[0] == 'ja':
        language = 'ja-JP'
    theme = meta.get('theme')
    require(theme in THEME_NAMES, '/meta/theme', 'must name a built-in theme')
    aspect = meta.get('aspect_ratio', '16:9' if template is None else None)
    require(('aspect_ratio' not in meta and template is not None) or (isinstance(aspect, str) and aspect in ASPECTS),
            '/meta/aspect_ratio', 'must be 16:9 or 4:3')
    if output.exists() or output.is_symlink():
        raise FileExistsError(f'output already exists: {output}')
    themes = load_themes()
    ppt = Presentation(template if template is not None else BUILTINS / f'{theme}.pptx')
    if aspect is not None:
        require(ppt.slide_height and abs(ppt.slide_width / ppt.slide_height - ASPECTS[aspect]) <= 0.03,
                '/meta/aspect_ratio', f'{aspect} does not match the template dimensions; specify a matching --template '
                '(the built-in templates are fixed at 16:9)')
    remove_sample_slides(ppt)
    ppt.core_properties.title = title
    ppt.core_properties.subject = ''
    ppt.core_properties.comments = ''
    ppt.core_properties.keywords = ''
    ids = set()
    records = [pptx_record(record, f'/slides/{i}') for i, record in enumerate(array(deck.get('slides'), '/slides'))]
    for i, record in enumerate(records):
        path = f'/slides/{i}'
        slide_id = text(record.get('id'), f'{path}/id')
        require(slide_id not in ids, f'{path}/id', 'must be unique')
        ids.add(slide_id)
        fill_slide(ppt, record, i + 1, themes, path, base_dir=base_dir)
    require_experience(records)
    save_pptx(ppt, output, language)


def main():
    parser = argparse.ArgumentParser(description='Build an editable PPTX using a supplied or built-in template.')
    parser.add_argument('deck', type=Path)
    parser.add_argument('--output', '-o', type=Path, required=True)
    parser.add_argument('--template', type=Path)
    args = parser.parse_args()
    try:
        build_deck(json.loads(args.deck.read_text(encoding='utf-8')), args.output, args.template,
                   base_dir=args.deck.resolve().parent)
    except (OSError, ValueError, KeyError, BadZipFile, etree.XMLSyntaxError, PackageNotFoundError) as error:
        print(f'Build failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
