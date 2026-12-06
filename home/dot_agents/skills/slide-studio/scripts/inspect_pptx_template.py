#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8')

from lxml import etree
from pptx import Presentation
from pptx.exc import PackageNotFoundError
from pptx.opc.constants import RELATIONSHIP_TYPE as RT

NS = {
    'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
    'p': 'http://schemas.openxmlformats.org/presentationml/2006/main',
    'c': 'http://schemas.openxmlformats.org/drawingml/2006/chart',
    'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
    'rel': 'http://schemas.openxmlformats.org/package/2006/relationships',
    'dc': 'http://purl.org/dc/elements/1.1/',
}


def tag(name):
    prefix, local = name.split(':')
    return f'{{{NS[prefix]}}}{local}'


def parse_xml(data):
    root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    if root.getroottree().docinfo.doctype:
        raise ValueError('OOXML must not contain a DOCTYPE')
    return root


def read_master_theme(master):
    return parse_xml(master.part.part_related_by(RT.THEME).blob)


def theme_color_scheme(theme):
    scheme = theme.find('a:themeElements/a:clrScheme', NS)
    colors = {}
    if scheme is not None:
        for entry in scheme:
            if len(entry):
                color = entry[0]
                value = color.get('lastClr') if color.tag == tag('a:sysClr') else color.get('val')
                if color.tag in (tag('a:sysClr'), tag('a:srgbClr')) and value:
                    colors[etree.QName(entry).localname] = value.upper()
    return colors


def theme_fonts(theme):
    fonts = {}
    for role in ('major', 'minor'):
        node = theme.find(f'a:themeElements/a:fontScheme/a:{role}Font', NS)
        mapping = {}
        if node is not None:
            for child in node:
                if isinstance(child.tag, str) and child.get('typeface'):
                    mapping[child.get('script') or etree.QName(child).localname] = child.get('typeface')
            if not mapping.get('ea') and mapping.get('Jpan'):
                mapping['ea'] = mapping['Jpan']
        fonts[role] = mapping
    return fonts


def inspect_template(path):
    presentation = Presentation(path)
    masters, layouts = [], []
    for index, master in enumerate(presentation.slide_masters):
        fonts = theme_fonts(read_master_theme(master))
        masters.append({'index': index, 'name': master.name, 'theme_fonts': fonts})
        for layout in master.slide_layouts:
            layouts.append({
                'master_index': index,
                'name': layout.name,
                'placeholders': [{'idx': shape.placeholder_format.idx,
                                  'type': shape.placeholder_format.type.name}
                                 for shape in layout.placeholders],
            })
    width, height = presentation.slide_width, presentation.slide_height
    return {
        'path': str(path.resolve()),
        'slide_size_emu': {'width': width, 'height': height},
        'slide_size_inches': {'width': round(width / 914400, 4), 'height': round(height / 914400, 4)},
        'theme_fonts': masters[0]['theme_fonts'] if masters else {},
        'masters': masters,
        'layouts': layouts,
    }


def main():
    parser = argparse.ArgumentParser(description='Inventory PPTX masters, layouts, placeholders and theme fonts.')
    parser.add_argument('template', type=Path)
    parser.add_argument('--output', type=Path, help='write JSON to a new file instead of stdout')
    args = parser.parse_args()
    try:
        report = json.dumps(inspect_template(args.template), ensure_ascii=False, indent=2)
        if args.output is None:
            print(report)
        else:
            with args.output.open('x', encoding='utf-8') as output:
                print(report, file=output)
    except (OSError, ValueError, KeyError, etree.XMLSyntaxError, PackageNotFoundError) as error:
        print(f'Template inspection failed: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
