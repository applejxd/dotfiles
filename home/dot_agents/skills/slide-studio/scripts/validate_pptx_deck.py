#!/usr/bin/env python3
import argparse
from collections import Counter
from colorsys import rgb_to_hsv
from copy import deepcopy
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile
import zlib

sys.dont_write_bytecode = True
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')

from lxml import etree

from build_pptx_deck import AUTOFIT, EMOJI, RUN_PROPERTIES, image_dimensions_bytes, normalize_text_xml
from inspect_pptx_template import NS, parse_xml, tag, theme_color_scheme
from validate_themes import relative_luminance

PRESENTATION = 'ppt/presentation.xml'
REQUIRED = {'[Content_Types].xml', '_rels/.rels', PRESENTATION}
PART_ORDER = {tag(f'p:{name}'): index for index, name in enumerate(
    'sldMasterIdLst notesMasterIdLst handoutMasterIdLst sldIdLst sldSz notesSz smartTags embeddedFontLst '
    'custShowLst photoAlbum custDataLst kinsoku defaultTextStyle modifyVerifier extLst'.split())}
RESIDUE = re.compile(r'Click\s+to\s+add|タイトルを入力|テキストを入力|\b(?:TODO|TBD)\b|Lorem\s+ipsum|\{\{[^{}]+\}\}', re.I)
INCH = 914400


def issue(findings, code, part, message):
    findings.append({'severity': 'error', 'code': code, 'part': part, 'message': message})


def rel_source(name):
    if name == '_rels/.rels':
        return ''
    path = PurePosixPath(name)
    if path.parent.name != '_rels' or not path.name.endswith('.rels') or path.name == '.rels':
        raise ValueError(f'not an OPC relationship part: {name}')
    return str(path.parent.parent / path.name.removesuffix('.rels'))


def rel_target(source, target):
    uri = urlsplit(target)
    if uri.scheme or uri.netloc or uri.query or not uri.path or '\\' in uri.path:
        raise ValueError(f'invalid internal relationship target: {target!r}')
    path = unquote(uri.path)
    if path.startswith('/'):
        return posixpath.normpath(path).lstrip('/')
    return posixpath.normpath(posixpath.join(posixpath.dirname(source), path))


def read_package(path, findings):
    roots, links = {}, {}
    with ZipFile(path) as archive:
        counts = Counter(archive.namelist())
        names = {name for name in counts if not name.endswith('/')}
        for name, count in sorted(counts.items()):
            if name.endswith('/'):
                issue(findings, 'zip-directory', name, 'directory entries are not allowed')
            if count > 1:
                issue(findings, 'zip-duplicate', name, 'duplicate ZIP entry')
        for name in sorted(REQUIRED - names):
            issue(findings, 'required-part', name, 'required OOXML part is missing')
        for name in sorted(names):
            try:
                data = archive.read(name)  # ZipFile verifies each member CRC as it is read.
            except (BadZipFile, RuntimeError, EOFError, zlib.error) as error:
                issue(findings, 'zip', name, str(error))
                continue
            if name.endswith(('.xml', '.rels', '.vml', '.svg')):
                try:
                    roots[name] = parse_xml(data)
                except (ValueError, etree.XMLSyntaxError) as error:
                    issue(findings, 'xml', name, str(error))
            elif name.startswith('ppt/media/') and name.lower().endswith(('.png', '.jpg', '.jpeg')):
                if image_dimensions_bytes(data) is None:
                    issue(findings, 'broken-image', name, 'embedded image part is empty or has an invalid PNG/JPEG header')
    for name, root in roots.items():
        if not name.endswith('.rels'):
            continue
        try:
            source = rel_source(name)
        except ValueError as error:
            issue(findings, 'relationship', name, str(error))
            continue
        if source and source not in names:
            issue(findings, 'relationship', name, f'relationship source part is missing: {source}')
        if root.tag != tag('rel:Relationships'):
            issue(findings, 'relationship', name, 'unexpected relationship document root')
            continue
        edges = links.setdefault(source, {})
        for rel in root.findall('rel:Relationship', NS):
            rid, kind, target = rel.get('Id'), rel.get('Type'), rel.get('Target')
            if not all((rid, kind, target)) or rid in edges:
                issue(findings, 'relationship', name, 'missing or duplicate relationship attributes')
                continue
            if rel.get('TargetMode') == 'External':
                edges[rid] = (kind.rsplit('/', 1)[-1], None)
                continue
            try:
                resolved = rel_target(source, target)
            except ValueError as error:
                issue(findings, 'relationship', name, str(error))
                continue
            edges[rid] = (kind.rsplit('/', 1)[-1], resolved)
            if resolved not in names:
                issue(findings, 'relationship', name, f'{rid} points to missing part {resolved}')
    for name, root in roots.items():
        if not name.startswith('ppt/') or not name.endswith('.xml'):
            continue
        for node in root.iter():
            for attribute, rid in node.attrib.items():
                if attribute.startswith('{' + NS['r'] + '}') and rid not in links.get(name, {}):
                    issue(findings, 'relationship', name, f'XML references missing relationship ID {rid}')
    if related(links, '', 'officeDocument') != [PRESENTATION]:
        issue(findings, 'relationship', '_rels/.rels', 'officeDocument relationship must point to the presentation')
    ct_root = roots.get('[Content_Types].xml')
    if ct_root is not None:
        defaults = {el.get('Extension', '').lower() for el in ct_root if etree.QName(el).localname == 'Default' and el.get('Extension')}
        overrides = {el.get('PartName', '').lstrip('/') for el in ct_root if etree.QName(el).localname == 'Override' and el.get('PartName')}
        for part in sorted(names):
            if part == '[Content_Types].xml':
                continue
            ext = part.rsplit('.', 1)[-1].lower() if '.' in part.rsplit('/', 1)[-1] else ''
            if part not in overrides and ext not in defaults:
                issue(findings, 'content-type', '[Content_Types].xml', f'no Content-Type entry resolves part {part}')
    for name, root in roots.items():
        if root.tag not in (tag('p:sld'), tag('p:sldLayout'), tag('p:sldMaster'), tag('p:notes'), tag('p:notesMaster')):
            continue
        seen_ids = set()
        for cnv in root.xpath('.//p:cNvPr', namespaces=NS):
            raw_id = cnv.get('id', '')
            if not raw_id.isdigit() or not (1 <= int(raw_id) <= 2147483647):
                issue(findings, 'shape-id', name, f'p:cNvPr/@id must be a positive 32-bit signed integer, got {raw_id!r}')
            elif raw_id in seen_ids:
                issue(findings, 'shape-id', name, f'duplicate p:cNvPr/@id {raw_id!r}')
            else:
                seen_ids.add(raw_id)
    return roots, links, names


def related(links, source, kind):
    return [target for relation, target in links.get(source, {}).values() if relation == kind and target is not None]


def slide_size(root):
    if root is None:
        return {}
    size = root.find('p:sldSz', NS)
    return dict(size.attrib) if size is not None else {}


def check_presentation(roots, links, findings):
    root = roots.get(PRESENTATION)
    if root is None:
        return
    if root.tag != tag('p:presentation'):
        issue(findings, 'xml', PRESENTATION, 'unexpected presentation document root')
    ranks = [PART_ORDER[child.tag] for child in root if child.tag in PART_ORDER]
    if ranks != sorted(set(ranks)):
        issue(findings, 'schema-order', PRESENTATION, 'presentation children are duplicated or out of OOXML schema order')
    size = slide_size(root)
    if any(not size.get(attr, '').isdigit() or int(size[attr]) <= 0 for attr in ('cx', 'cy')):
        issue(findings, 'slide-size', PRESENTATION, 'presentation must declare positive cx/cy in p:sldSz')
    for kind in ('sld', 'sldMaster', 'notesMaster', 'handoutMaster'):
        rel_kind = 'slide' if kind == 'sld' else 'slideMaster' if kind == 'sldMaster' else kind
        ids = root.findall(f'p:{kind}IdLst/p:{kind}Id', NS)
        declared = [node.get(tag('r:id')) for node in ids]
        relations = [rid for rid, (relation, _) in links.get(PRESENTATION, {}).items() if relation == rel_kind]
        if Counter(declared) != Counter(relations) or len(declared) != len(set(declared)):
            issue(findings, 'relationship', PRESENTATION, f'{kind}IdLst does not match the {rel_kind} relationships')
    masters = related(links, PRESENTATION, 'slideMaster')
    for slide in related(links, PRESENTATION, 'slide'):
        layouts = related(links, slide, 'slideLayout')
        owners = related(links, layouts[0], 'slideMaster') if len(layouts) == 1 else []
        if len(owners) != 1 or owners[0] not in masters or layouts[0] not in related(links, owners[0], 'slideLayout'):
            issue(findings, 'relationship', slide, 'slide must link to one layout registered by a presentation master')
    for master in masters:
        themes = related(links, master, 'theme')
        if len(themes) != 1 or themes[0] not in roots or roots[themes[0]].tag != tag('a:theme'):
            issue(findings, 'relationship', master, 'slide master must link to one valid theme document')
        node = roots.get(master)
        if node is not None:
            declared = [element.get(tag('r:id')) for element in node.findall('p:sldLayoutIdLst/p:sldLayoutId', NS)]
            relations = [rid for rid, (kind, _) in links.get(master, {}).items() if kind == 'slideLayout']
            if Counter(declared) != Counter(relations) or len(declared) != len(set(declared)):
                issue(findings, 'relationship', master, 'sldLayoutIdLst does not match the slideLayout relationships')


def check_text_contract(roots, language, findings):
    for name, root in roots.items():
        if not name.startswith('ppt/') or not name.endswith('.xml'):
            continue
        if any(node.get('lang') != language for node in root.iter(*RUN_PROPERTIES)) or any(
            node.find('a:rPr', NS) is None and node.find('a:t', NS) is not None
            for node in root.iter(tag('a:r'), tag('a:fld'))
        ):
            issue(findings, 'language', name, f'text run properties must declare lang="{language}"')
        if (next(root.iter(AUTOFIT[1], AUTOFIT[2]), None) is not None or any(
            sum(child.tag == AUTOFIT[0] for child in body) != 1 for body in root.iter(tag('a:bodyPr'))
        )):
            issue(findings, 'autofit', name, 'expected exactly one noAutofit in every text body, without other autofit modes')


def text_entries(root):
    for para in root.iter(tag('a:p')):
        text = ''.join(child.text or '' for child in para.iter(tag('a:t'))).strip()
        if text:
            yield text
    for node in root.xpath('//c:strCache/c:pt/c:v | //c:strLit/c:pt/c:v | //c:tx/c:v', namespaces=NS):
        if node.text and node.text.strip():
            yield node.text.strip()


def docprop_texts(root, name):
    if name == 'docProps/app.xml':
        for node in root.iter():
            local = etree.QName(node).localname
            if local in ('lpstr', 'Company', 'Manager', 'Template') and node.text and node.text.strip():
                yield node.text.strip()
    elif name == 'docProps/core.xml':
        for node in root.iter():
            local = etree.QName(node).localname
            if local in ('subject', 'description', 'keywords') and node.text and node.text.strip():
                yield node.text.strip()


def part_text(roots, *, include_layouts=False, include_docprops=False):
    slides = {n for n, root in roots.items() if root.tag == tag('p:sld')}
    visual_parts = slides | {n for n, root in roots.items() if root.tag in (tag('p:notes'), tag('c:chartSpace'))}
    if include_layouts:
        visual_parts |= {n for n, root in roots.items() if root.tag in (tag('p:sldMaster'), tag('p:sldLayout'))}
    for name in sorted(visual_parts):
        yield name, list(text_entries(roots[name]))
    if include_docprops:
        for name in ('docProps/app.xml', 'docProps/core.xml'):
            if name in roots:
                entries = list(docprop_texts(roots[name], name))
                if entries:
                    yield name, entries


def fingerprint(root, language):
    if root is None:
        return None
    clean = deepcopy(root)
    normalize_text_xml(clean, language)
    for node in clean.iter():
        if len(node) and node.text is not None and not node.text.strip():
            node.text = None
        if node.tail is not None and not node.tail.strip():
            node.tail = None
    return hashlib.sha256(etree.tostring(clean, method='c14n', with_comments=False)).hexdigest()


def template_parts(roots, links, language):
    masters = related(links, PRESENTATION, 'slideMaster')
    layouts = [layout for master in masters for layout in related(links, master, 'slideLayout')]
    themes = {theme for master in masters for theme in related(links, master, 'theme')}
    return {kind: Counter(fingerprint(roots.get(name), language) for name in names) for kind, names in
            [('master', masters), ('layout', layouts), ('theme', themes)]}


def check_fidelity(roots, links, ref_roots, ref_links, language, findings):
    size = slide_size(roots.get(PRESENTATION))
    if not size or size != slide_size(ref_roots.get(PRESENTATION)):
        issue(findings, 'template-size', PRESENTATION, 'p:sldSz differs from the template')
    previous, actual = (template_parts(tree, graph, language) for tree, graph in ((ref_roots, ref_links), (roots, links)))
    for kind, before in previous.items():
        if not before or None in before or None in actual[kind] or before != actual[kind]:
            issue(findings, f'template-{kind}', PRESENTATION, f'{kind} definitions/count differ from the template')
    layout_text = {text for root in ref_roots.values() if root.tag in (tag('p:sldLayout'), tag('p:sldMaster'))
                   for text in text_entries(root)}
    return {text for _, texts in part_text(ref_roots) for text in texts
            if text not in layout_text and len(text) >= 2 and any(char.isalpha() for char in text)}


def check_residue(roots, names, forbidden, samples, findings):
    for name in sorted(names):
        if name.lower().startswith('docprops/thumbnail.'):
            issue(findings, 'template-thumbnail', name, 'stale thumbnail image in docProps must be removed')
    for name, texts in part_text(roots, include_layouts=True, include_docprops=True):
        root = roots[name]
        visible_part = root.tag not in (tag('p:sldMaster'), tag('p:sldLayout'))
        if any(EMOJI.search(text) for text in texts):
            issue(findings, 'emoji', name, 'emoji is not allowed in slide text')
        if any(RESIDUE.search(text) for text in texts):
            issue(findings, 'placeholder-text', name, 'unreplaced prompt or placeholder text')
        for term in sorted(forbidden):
            if any(term.casefold() in entry.casefold() for entry in texts):
                issue(findings, 'forbidden-text', name, f'found forbidden text: {term!r}')
        for term in sorted(samples):
            if visible_part and any(term in entry for entry in texts):
                issue(findings, 'template-sample-text', name, f'found old template sample text: {term!r}')


def direct_color(fill, scheme, mapping, placeholder_color=None):
    if fill is None:
        return None
    for color in fill:
        value = color.get('val', '')
        if color.tag == tag('a:srgbClr'):
            rgb = value
        elif color.tag == tag('a:sysClr'):
            rgb = color.get('lastClr', '')
        elif color.tag == tag('a:schemeClr'):
            rgb = placeholder_color if value == 'phClr' else scheme.get(mapping.get(value, value))
        else:
            continue
        if not rgb or not re.fullmatch(r'[0-9A-Fa-f]{6}', rgb):
            continue
        channels = [int(rgb[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        for modifier in color:
            try:
                factor = int(modifier.get('val', '100000')) / 100000
            except ValueError:
                continue
            if modifier.tag == tag('a:shade'):
                channels = [channel * factor for channel in channels]
            elif modifier.tag == tag('a:tint'):
                channels = [1 - (1 - channel) * factor for channel in channels]
            elif modifier.tag == tag('a:alpha'):
                channels = [1 - (1 - channel) * factor for channel in channels]
        return ''.join(f'{round(max(0, min(channel, 1)) * 255):02X}' for channel in channels)
    return None


def background_style(background, theme, scheme, mapping):
    fill = background.find('p:bgPr', NS)
    placeholder_color = None
    if fill is None:
        ref = background.find('p:bgRef', NS)
        if ref is None or theme is None or not ref.get('idx', '').isdigit():
            return None, False
        placeholder_color = direct_color(ref, scheme, mapping)
        index = int(ref.get('idx'))
        if index in (0, 1000):
            return None, False
        role = 'bgFillStyleLst' if index > 1000 else 'fillStyleLst'
        styles = theme.find(f'a:themeElements/a:fmtScheme/a:{role}', NS)
        fill = None
        index -= 1001 if index > 1000 else 1
        if styles is not None and 0 <= index < len(styles):
            fill = styles[index]
    if fill is None:
        return None, False
    if fill.tag in (tag('a:solidFill'), tag('a:gradFill')):
        return direct_color(fill, scheme, mapping, placeholder_color), fill.tag == tag('a:gradFill')
    return direct_color(fill.find('a:solidFill', NS), scheme, mapping), fill.find('a:gradFill', NS) is not None


def background_color(value, gradient, part, findings):
    if gradient:
        issue(findings, 'gradient-background', part, 'gradient background is not allowed')
    if value is None:
        return
    hue, saturation, brightness = rgb_to_hsv(*(int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)))
    if relative_luminance('#' + value) < 0.75:
        issue(findings, 'dark-background', part, f'background #{value} has relative luminance below 0.75')
    elif 32 <= hue * 360 <= 64 and 0.025 < saturation <= 0.32 and brightness >= 0.92:
        issue(findings, 'cream-background', part, f'background #{value} is cream')


def bounds(shape):
    transform = shape.find('p:spPr/a:xfrm', NS)
    if transform is None:
        return None
    offset, extent = transform.find('a:off', NS), transform.find('a:ext', NS)
    if offset is None or extent is None:
        return None
    try:
        return tuple(int(node.get(attr, '0')) for node, attr in ((offset, 'x'), (offset, 'y'), (extent, 'cx'), (extent, 'cy')))
    except ValueError:
        return None


def shape_list(root):
    if root is not None:
        return root.xpath('./p:cSld/p:spTree/p:sp | ./p:cSld/p:spTree/p:cxnSp', namespaces=NS)
    return []


def title_bounds(slide_shapes, layout_shapes, master_shapes):
    for shape in slide_shapes:
        ph = shape.find('p:nvSpPr/p:nvPr/p:ph', NS)
        if ph is None or ph.get('type') not in ('title', 'ctrTitle'):
            continue
        direct = bounds(shape)
        if direct is not None:
            return direct
        for inherited in [*layout_shapes, *master_shapes]:
            other = inherited.find('p:nvSpPr/p:nvPr/p:ph', NS)
            if (other is not None and other.get('type') in ('title', 'ctrTitle')
                    and other.get('idx', '0') == ph.get('idx', '0')):
                fallback = bounds(inherited)
                if fallback is not None:
                    return fallback
    return None


def check_hard_floor(roots, links, findings):
    size = slide_size(roots.get(PRESENTATION))
    try:
        width, height = int(size.get('cx', 0)), int(size.get('cy', 0))
    except ValueError:
        return  # check_presentation already reports invalid dimensions.
    checked_decoration, checked_background = set(), set()

    def check_background(name, color, gradient):
        key = (name, color, gradient)
        if key not in checked_background:
            checked_background.add(key)
            background_color(color, gradient, name, findings)
    for slide, slide_root in roots.items():
        if slide_root.tag != tag('p:sld'):
            continue
        layout = next(iter(related(links, slide, 'slideLayout')), '')
        master = next(iter(related(links, layout, 'slideMaster')), '')
        theme = roots.get(next(iter(related(links, master, 'theme')), ''))
        scheme = theme_color_scheme(theme) if theme is not None else {}
        chain = [(slide, slide_root), (layout, roots.get(layout)), (master, roots.get(master))]
        mapping = {'bg1': 'lt1', 'tx1': 'dk1', 'bg2': 'lt2', 'tx2': 'dk2'}
        for _, root in reversed(chain):
            if root is None:
                continue
            override = root.find('p:clrMap', NS)
            if override is None:
                override = root.find('p:clrMapOvr/a:overrideClrMapping', NS)
            if override is not None:
                mapping.update(override.attrib)
        for name, root in chain:
            if root is not None:
                background = root.find('p:cSld/p:bg', NS)
                if background is not None:
                    check_background(name, *background_style(background, theme, scheme, mapping))
                    break
        title_box = title_bounds(*(shape_list(root) for _, root in chain))
        for index, (name, root) in enumerate(chain):
            if index == 2 and any(node is not None and node.get('showMasterSp') in ('0', 'false') for _, node in chain[:2]):
                continue
            for shape in shape_list(root):
                box = bounds(shape)
                if box is None or shape.find('p:nvSpPr/p:nvPr/p:ph', NS) is not None or any(text_entries(shape)):
                    continue
                x, y, w, h = box
                props = shape.find('p:spPr', NS)
                solid = props.find('a:solidFill', NS)
                line = props.find('a:ln', NS)
                gradient = props.find('a:gradFill', NS) is not None
                fill_ref = shape.find('p:style/a:fillRef', NS) if props.find('a:noFill', NS) is None else None
                if width > 0 and height > 0 and w >= width * 0.9 and h >= height * 0.85:
                    if solid is None and not gradient and fill_ref is not None:
                        # a:fillRef has the same index/color model as p:bgRef.
                        background = etree.Element(tag('p:bg'))
                        ref = deepcopy(fill_ref)
                        ref.tag = tag('p:bgRef')
                        background.append(ref)
                        check_background(name, *background_style(background, theme, scheme, mapping))
                    else:
                        check_background(name, direct_color(solid, scheme, mapping), gradient)
                if solid is None and not gradient and fill_ref is None and shape.tag != tag('p:cxnSp') and (
                    line is None or line.find('a:noFill', NS) is not None
                ):
                    continue
                violation = None
                if 0 < w <= 0.18 * INCH and h >= 0.75 * INCH and h >= w * 8:
                    violation = ('side-bar', 'thin one-sided vertical color bar')
                if title_box is not None:
                    tx, ty, tw, th = title_box
                    # The master may legitimately have a full-width rail at the very top.
                    if (w >= 0.18 * INCH and w <= min(tw * 0.65, 3 * INCH) and h <= 0.12 * INCH
                            and -min(0.45 * INCH, th * 0.65) <= y - (ty + th) <= 0.42 * INCH
                            and tx - 0.35 * INCH <= x <= tx + tw - w):
                        violation = ('title-decoration', 'short horizontal decoration immediately below the title')
                if violation and (name, box, violation[0]) not in checked_decoration:
                    checked_decoration.add((name, box, violation[0]))
                    issue(findings, violation[0], name, violation[1])


def render_deck(path, directory, soffice, expected):
    pdftoppm = shutil.which('pdftoppm')
    if not pdftoppm:
        raise ValueError('pdftoppm is not on PATH; PNG conversion was not run')
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        raise FileExistsError(f'render directory must be new or empty: {directory}')
    with tempfile.TemporaryDirectory() as working:
        work = Path(working)
        profile = (work / 'lo-profile').as_uri()
        result = subprocess.run([soffice, f'-env:UserInstallation={profile}', '--headless', '--convert-to', 'pdf',
                                 '--outdir', str(work), str(path.resolve())], capture_output=True, text=True, timeout=120)
        pdf = work / f'{path.stem}.pdf'
        if result.returncode or not pdf.is_file():
            raise ValueError('LibreOffice PDF conversion failed: ' + (result.stderr or result.stdout).strip())
        result = subprocess.run([pdftoppm, '-r', '144', '-png', str(pdf), str(work / 'slide')], capture_output=True,
                                text=True, timeout=120)
        images = sorted(work.glob('slide-*.png'))
        if result.returncode or not images or len(images) != expected:
            raise ValueError(f'PNG conversion produced {len(images)} pages; expected {expected}: {result.stderr.strip()}')
        directory.mkdir(parents=True, exist_ok=True)
        for source in [pdf, *images]:
            with source.open('rb') as original, (directory / source.name).open('xb') as output:
                shutil.copyfileobj(original, output)
        return [str(directory / source.name) for source in [pdf, *images]]


def validate(path, template=None, forbidden=(), render_dir=None):
    findings, rendered = [], []
    soffice = shutil.which('soffice') or shutil.which('libreoffice')
    try:
        roots, links, names = read_package(path, findings)
    except (OSError, ValueError, BadZipFile) as error:
        issue(findings, 'zip', str(path), str(error))
        roots, links, names = {}, {}, set()
    check_presentation(roots, links, findings)
    properties = roots.get(next(iter(related(links, '', 'core-properties')), 'docProps/core.xml'))
    language = ((properties.findtext('dc:language', namespaces=NS) if properties is not None else None) or 'ja-JP').strip()
    if language.lower().split('-')[0] == 'ja':
        language = 'ja-JP'
    check_text_contract(roots, language, findings)
    samples = set()
    if template is not None:
        try:
            reference_findings = []
            ref_roots, ref_links, _ = read_package(template, reference_findings)
            for finding in reference_findings:
                if finding['code'] != 'zip-directory':
                    issue(findings, 'template-package', finding['part'], finding['message'])
            samples = check_fidelity(roots, links, ref_roots, ref_links, language, findings)
        except (OSError, ValueError, BadZipFile, etree.C14NError) as error:
            issue(findings, 'template-package', str(template), str(error))
    check_residue(roots, names, {term for term in forbidden if term.strip()}, samples, findings)
    check_hard_floor(roots, links, findings)
    if render_dir is not None:
        if not soffice:
            issue(findings, 'soffice-unavailable', str(path), 'soffice is not on PATH; PDF/PNG conversion was not run')
        elif not findings:
            try:
                rendered = render_deck(path, render_dir, soffice, len(related(links, PRESENTATION, 'slide')))
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                issue(findings, 'render', str(path), str(error))
    return {'path': str(path), 'passed': not findings, 'errors': len(findings), 'findings': findings,
            'soffice_available': bool(soffice), 'real_powerpoint_verified': False, 'rendered': rendered}


def main():
    parser = argparse.ArgumentParser(description='Validate PPTX package, text contract, template fidelity and Hard Floor.')
    parser.add_argument('pptx', type=Path)
    parser.add_argument('--template', type=Path, help='compare masters, layouts, themes, dimensions and sample text')
    parser.add_argument('--forbid-text', action='extend', nargs='+', default=[])
    parser.add_argument('--render-dir', type=Path, help='optional new or empty directory for PDF and PNG review')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    report = validate(args.pptx, args.template, args.forbid_text, args.render_dir)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for finding in report['findings']:
            print(f"FAIL [{finding['code']}] {finding['part']}: {finding['message']}")
        print(f"{report['errors']} FAIL; soffice_available: {str(report['soffice_available']).lower()}; "
              'real_powerpoint_verified: false')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
