#!/usr/bin/env python3
import argparse
from html import escape
import json
from math import isfinite
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
from experience_budget import require_experience
from structured_blocks import boolean_at, check_list_items, read_compare_or_flow, read_stat_hero, require_no_banned_terms
from validate_plan import ASPECTS
from validate_themes import COLOR_TOKENS, LENGTH_TOKENS, ROOT, validate_themes

SVG_ALLOWED_TAGS = {
    "svg", "g", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "path", "text", "tspan", "defs", "marker", "title", "desc",
}
SVG_FORBIDDEN_STYLE = re.compile(r"url\s*\(|expression\s*\(|image-set|gradient|filter|backdrop-filter|box-shadow|[\\@]", re.IGNORECASE)
SVG_LOCAL_URL = re.compile(r"^url\(#[\w-]+\)$")
ET.register_namespace("", "http://www.w3.org/2000/svg")

UNIT_SPACE = re.compile(r"(?<=\d) +(?=(?:km/h|ms|mm|cm|km|mg|kg|GB|MB|kB|Hz|px|pt|m|g|s|h|%|秒|分|時間|日|件|人|円)(?![A-Za-z]))")
NAVIGATION = """(() => {
  const slides = [...document.querySelectorAll('.slide')];
  const isEditing = target => target.closest('input, textarea, select, button, a, [contenteditable]');
  document.addEventListener('keydown', event => {
    if (event.altKey || event.ctrlKey || event.metaKey || isEditing(event.target)) return;
    if (!['ArrowRight', 'ArrowLeft', ' ', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const nearest = slides.reduce((best, slide, index) =>
      Math.abs(slide.getBoundingClientRect().top) < Math.abs(slides[best].getBoundingClientRect().top) ? index : best, 0);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? slides.length - 1
      : nearest + (event.key === 'ArrowLeft' || (event.shiftKey && event.key === ' ') ? -1 : 1);
    slides[Math.max(0, Math.min(slides.length - 1, next))].scrollIntoView();
  });
})();"""


def require(condition, path, expectation):
    if not condition:
        raise ValueError(f"{path} {expectation}")


def object_at(value, path):
    require(isinstance(value, dict), path, "must be an object")
    return value


def array_at(value, path, allow_empty=False):
    require(isinstance(value, list) and (allow_empty or value), path,
            "must be an array" if allow_empty else "must be a non-empty array")
    return value


def text_at(value, path):
    require(isinstance(value, str) and value.strip(), path, "must be a non-empty string")
    return escape(UNIT_SPACE.sub("\u00a0", value.strip()))


def is_number(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def text_or_number(value, path):
    return str(value) if is_number(value) else text_at(value, path)


def render_table(block, path):
    headers = array_at(block.get("headers"), f"{path}/headers")
    rows = array_at(block.get("rows"), f"{path}/rows")
    numeric = array_at(block.get("numeric_columns", []), f"{path}/numeric_columns", allow_empty=True)
    require(all(type(index) is int and 0 <= index < len(headers) for index in numeric),
            f"{path}/numeric_columns", "must contain zero-based column indices")
    highlight_row = block.get("highlight_row")
    if "highlight_row" in block:
        require(type(highlight_row) is int and 0 <= highlight_row < len(rows), f"{path}/highlight_row",
                "must be a zero-based row index")

    def cell(tag, index, value):
        scope = ' scope="col"' if tag == "th" else ""
        cls = ' class="numeric"' if index in numeric else ""
        return f"<{tag}{scope}{cls}>{value}</{tag}>"

    caption = f'<caption>{text_at(block["caption"], f"{path}/caption")}</caption>' if "caption" in block else ""
    head = "".join(cell("th", i, text_at(value, f"{path}/headers/{i}")) for i, value in enumerate(headers))
    body = []
    for i, row in enumerate(rows):
        row_path = f"{path}/rows/{i}"
        require(isinstance(row, list) and len(row) == len(headers), row_path, "must match the header column count")
        cells = "".join(cell("td", j, text_or_number(value, f"{row_path}/{j}")) for j, value in enumerate(row))
        cls = ' class="highlight-row"' if i == highlight_row else ""
        body.append(f"<tr{cls}>{cells}</tr>")
    density = ' class="compact-table"' if len(rows) >= 5 else ''
    return f'<table{density}>{caption}<thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def render_compare_or_flow(block, path):
    members, caption = read_compare_or_flow(block, path, text_at)
    kind = block["type"]
    groups = []
    for i, (label, title, items, highlight, ordered) in enumerate(members):
        if kind == "flow" and i:
            groups.append('<span class="flow-arrow" aria-hidden="true">→</span>')
        label_html = f'<p class="group-label">{label}</p>' if label is not None else ''
        list_tag = "ol" if ordered else "ul"
        bullets = "".join(f"<li>{item}</li>" for item in items)
        cls = " is-highlighted" if highlight else ""
        groups.append(
            f'<section class="{kind}-group{cls}">{label_html}<h3>{title}</h3><{list_tag}>{bullets}</{list_tag}></section>'
        )
    caption_html = f'<figcaption>{caption}</figcaption>' if caption is not None else ''
    return f'<figure class="{kind}"><div class="{kind}-groups">{"".join(groups)}</div>{caption_html}</figure>'


def render_stat_hero(block, path):
    stats, items, summary, caption = read_stat_hero(block, path, text_at, text_or_number)
    cells = []
    for value, label, highlight in stats:
        cls = ' is-highlighted' if highlight else ''
        cells.append(f'<div class="hero-stat{cls}"><p class="hero-value">{value}</p><p class="hero-label">{label}</p></div>')
    conclusions = f'<p>{summary}</p>' if summary is not None else ''
    if items:
        conclusions = '<ul>' + ''.join(f'<li>{item}</li>' for item in items) + '</ul>'
    caption_html = f'<figcaption>{caption}</figcaption>' if caption is not None else ''
    return f'<figure class="stat-hero"><div class="hero-stats">{"".join(cells)}</div>{conclusions}{caption_html}</figure>'


def render_chart(block, path):
    label = text_at(block.get("label"), f"{path}/label")
    items = []
    for i, item in enumerate(array_at(block.get("items"), f"{path}/items")):
        item_path = f"{path}/items/{i}"
        item = object_at(item, item_path)
        name = text_at(item.get("label"), f"{item_path}/label")
        value = item.get("value")
        require(is_number(value) and value >= 0, f"{item_path}/value", "must be a finite non-negative number")
        highlight = item.get("highlight", False)
        require(type(highlight) is bool, f"{item_path}/highlight", "must be a boolean")
        items.append((name, value, highlight))
    require(sum(highlight for _, _, highlight in items) <= 1, f"{path}/items", "may highlight at most one bar")
    maximum = max(value for _, value, _ in items) or 1
    rows = []
    for name, value, highlight in items:
        width = value / maximum * 1000
        cls = ' class="highlight-bar"' if highlight else ""
        rows.append(f'<div class="chart-row"><span>{name}</span>'
                    f'<svg aria-hidden="true" viewBox="0 0 1000 20" preserveAspectRatio="none">'
                    f'<rect{cls} width="{width:.9g}" height="20"/></svg><span class="numeric">{value}</span></div>')
    return (f'<figure class="chart"><figcaption>{label}</figcaption>{"".join(rows)}'
            '<div class="chart-row chart-origin"><span></span><span>0</span></div></figure>')


def sanitize_svg(raw_svg, path):
    require(isinstance(raw_svg, str) and raw_svg.strip(), f"{path}/svg", "must be a non-empty inline SVG string")
    require(not re.search(r"<[!?]", raw_svg), f"{path}/svg", "must not contain XML comments, CDATA, processing instructions or DOCTYPE")
    try:
        root = ET.fromstring(raw_svg)
    except (ET.ParseError, RecursionError) as error:
        raise ValueError(f"{path}/svg must be well-formed XML: {error}") from error

    def local_name(tag):
        return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

    require(local_name(root.tag) == "svg", f"{path}/svg", "root element must be <svg>")
    require(bool(root.attrib.get("viewBox")), f"{path}/svg", "root <svg> must specify viewBox")
    for elem in root.iter():
        tag = local_name(elem.tag)
        require(tag in SVG_ALLOWED_TAGS, f"{path}/svg", f"disallowed SVG element <{tag}>")
        for attr, val in elem.attrib.items():
            attr_name = local_name(attr).lower()
            require(not attr_name.startswith("on"), f"{path}/svg", f"event handler attribute {attr_name} is disallowed")
            require(attr_name != "href", f"{path}/svg", "href attribute is disallowed in inline diagram SVG")
            require(attr_name != "filter", f"{path}/svg", "filter attribute is disallowed in inline diagram SVG")
            require("\\" not in val, f"{path}/svg", "backslash escapes are disallowed in SVG attributes")
            if attr_name == "style":
                require(not SVG_FORBIDDEN_STYLE.search(val), f"{path}/svg", "forbidden CSS function/effect in SVG style")
            elif attr_name in ("fill", "stroke"):
                require("url(" not in val.lower(), f"{path}/svg", "paint server url(...) is disallowed on fill/stroke")
            elif "url(" in val.lower():
                require(bool(SVG_LOCAL_URL.fullmatch(val.strip())), f"{path}/svg",
                        f"only local fragment url(#id) is allowed on {attr_name}")
    return ET.tostring(root, encoding="unicode")


def render_svg_diagram(block, path):
    label = f'<figcaption>{text_at(block["label"], f"{path}/label")}</figcaption>' if "label" in block else ""
    serialized = sanitize_svg(block.get("svg"), path)
    return f'<figure class="diagram">{label}{serialized}</figure>'


def render_blocks(blocks, path, *, in_column=False, boxless=False):
    output = []
    for index, block in enumerate(array_at(blocks, path, allow_empty=not in_column)):
        at = f"{path}/{index}"
        block = object_at(block, at)
        kind = block.get("type")
        if kind == "bullets":
            items = array_at(block.get("items"), f"{at}/items")
            ordered = boolean_at(block, "ordered", at)
            parsed = [text_at(item, f'{at}/items/{i}') for i, item in enumerate(items)]
            check_list_items([item if isinstance(item, str) else "" for item in items], f"{at}/items", ordered=ordered)
            list_tag = "ol" if ordered else "ul"
            output.append(f"<{list_tag}>" + "".join(f"<li>{item}</li>" for item in parsed) + f"</{list_tag}>")
        elif kind == "paragraph":
            role = block.get("role")
            if role not in (None, "caption"):
                raise ValueError(f"{at}/role must be caption when specified")
            cls = ' class="slide-caption"' if role == "caption" else ""
            output.append(f'<p{cls}>{text_at(block.get("text"), f"{at}/text")}</p>')
        elif kind == "table":
            output.append(render_table(block, at))
        elif kind in ("compare", "flow"):
            output.append(render_compare_or_flow(block, at))
        elif kind == "stat_hero":
            output.append(render_stat_hero(block, at))
        elif kind == "bar_chart":
            output.append(render_chart(block, at))
        elif kind == "svg":
            output.append(render_svg_diagram(block, at))
        elif kind == "kpi":
            label = text_at(block.get("label"), f"{at}/label")
            value = text_or_number(block.get("value"), f"{at}/value")
            open_kpi = boolean_at(block, "boxless", at) or boxless
            cls = ' is-boxless' if open_kpi else ''
            output.append(f'<div class="kpi{cls}"><p class="badge">{label}</p><p class="kpi-value">{value}</p></div>')
        elif kind == "two_column" and not in_column:
            open_columns = boolean_at(block, "boxless", at)
            left = render_blocks(block.get("left"), f"{at}/left", in_column=True, boxless=open_columns)
            right = render_blocks(block.get("right"), f"{at}/right", in_column=True, boxless=open_columns)
            cls = ' is-boxless' if open_columns else ''
            output.append(f'<div class="two-column{cls}"><div class="column">{left}</div><div class="column">{right}</div></div>')
        else:
            raise ValueError(f"{at}/type is unknown or not permitted in a column: {kind!r}")
    return "\n".join(output)


def build_deck(deck):
    deck = object_at(deck, "/")
    meta = object_at(deck.get("meta"), "/meta")
    title = text_at(meta.get("title"), "/meta/title")
    language = meta.get("language")
    require(isinstance(language, str) and re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", language),
            "/meta/language", "must be a language tag such as ja or en-US")
    theme_data = json.loads((ROOT / "assets/themes.json").read_text(encoding="utf-8"))
    errors = validate_themes(theme_data)
    if errors:
        raise ValueError("Invalid theme assets:\n" + "\n".join(errors))
    themes = theme_data["themes"]
    theme_name = meta.get("theme")
    require(isinstance(theme_name, str) and theme_name in themes, "/meta/theme", "must name a built-in theme")
    aspect = meta.get("aspect_ratio")
    require(isinstance(aspect, str) and aspect in ASPECTS, "/meta/aspect_ratio", "must be 16:9 or 4:3")
    width, height = ASPECTS[aspect]
    theme = themes[theme_name]
    declarations = "\n".join(f"  --{key}: {theme[key]};" for key in (*COLOR_TOKENS, *LENGTH_TOKENS))
    css = (ROOT / "assets/html/slide-base.css").read_text(encoding="utf-8")
    show_page_numbers = boolean_at(meta, "show_page_numbers", "/meta")
    raw_slides = array_at(deck.get("slides"), "/slides")
    pad_width = 2 if len(raw_slides) >= 10 else 1
    slides = []
    seen_ids = set()
    for index, slide in enumerate(raw_slides):
        path = f"/slides/{index}"
        slide = object_at(slide, path)
        raw_id = slide.get("id")
        require(isinstance(raw_id, str) and raw_id.strip(), f"{path}/id", "must be a non-empty string")
        slide_id = escape(raw_id.strip())
        require(slide_id not in seen_ids, f"{path}/id", "must be unique")
        seen_ids.add(slide_id)
        heading = text_at(slide.get("title"), f"{path}/title")
        kind = slide.get("kind", "content")
        require(kind in ("content", "title"), f"{path}/kind", "must be content or title")
        page_badge = f'<span class="slide-page" aria-hidden="true">P{index + 1:0{pad_width}d}</span>' if show_page_numbers else ""
        if kind == "title":
            require("blocks" not in slide, f"{path}/blocks", "is not supported on title slides")
            if "eyebrow" in slide or page_badge:
                eyebrow_part = f'<p class="title-eyebrow">{text_at(slide["eyebrow"], f"{path}/eyebrow")}</p>' if "eyebrow" in slide else '<span></span>'
                eyebrow_html = f'<div class="title-top">{eyebrow_part}{page_badge}</div>'
            else:
                eyebrow_html = '<div class="title-top is-empty"></div>'
            subtitle = f'<p class="title-subtitle">{text_at(slide["subtitle"], f"{path}/subtitle")}</p>' if "subtitle" in slide else ""
            meta_items = array_at(slide.get("meta_items", []), f"{path}/meta_items", allow_empty=True)
            meta_html = ""
            if meta_items:
                spans = "".join(f'<span>{text_at(item, f"{path}/meta_items/{i}")}</span>' for i, item in enumerate(meta_items))
                meta_html = f'<div class="title-meta">{spans}</div>'
            slides.append(
                f'<section class="slide slide-title" id="{slide_id}">'
                f'{eyebrow_html}'
                f'<div class="title-hero"><h1>{heading}</h1>{subtitle}</div>'
                f'{meta_html}</section>'
            )
            continue
        prefix = ""
        if "tabs" in slide and theme["structure"] == "technical":
            tabs = array_at(slide.get("tabs"), f"{path}/tabs")
            active_tab = slide.get("active_tab", 0)
            require(type(active_tab) is int and 0 <= active_tab < len(tabs), f"{path}/active_tab",
                    "must be a zero-based tab index")
            tab_html = "".join(
                f'<span class="slide-tab{" is-active" if i == active_tab else ""}">'
                f'{text_at(label, f"{path}/tabs/{i}")}</span>'
                for i, label in enumerate(tabs)
            )
            prefix = f'<div class="slide-tabbar">{tab_html}{page_badge}</div>\n'
        elif "section" in slide:
            section = text_at(slide.get("section"), f"{path}/section")
            if theme["structure"] == "technical":
                prefix = f'<div class="slide-tabbar"><span class="slide-tab is-active">{section}</span>{page_badge}</div>\n'
            else:
                prefix = f'<p class="slide-kicker">{section}</p>\n'
        blocks = render_blocks(slide.get("blocks"), f"{path}/blocks")
        slides.append(f'<section class="slide" id="{slide_id}">{prefix}<h2>{heading}</h2>\n<div class="slide-body">{blocks}</div></section>')
    require_experience(deck.get("slides"))
    require_no_banned_terms(deck)
    return f'''<!doctype html>
<html lang="{language}" data-theme="{theme['structure']}" data-aspect="{aspect}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
@page {{ size: {width}px {height}px; margin: 0; }}
:root {{
  --slide-width: {width}px;
  --slide-height: {height}px;
{declarations}
  --badgeBackground: var(--{theme['badgeBackground']});
}}
{css}
</style>
</head>
<body>
<main>
{chr(10).join(slides)}
</main>
<aside class="deck-nav" aria-hidden="true">← / → · Space · Home / End</aside>
<script>{NAVIGATION}</script>
</body>
</html>
'''


def main():
    parser = argparse.ArgumentParser(description="Build one self-contained HTML slide deck from structured JSON.")
    parser.add_argument("deck", type=Path)
    parser.add_argument("--output", "-o", type=Path, required=True)
    args = parser.parse_args()
    try:
        html = build_deck(json.loads(args.deck.read_text(encoding="utf-8")))
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(html)
    except (OSError, ValueError) as error:
        print(f"Build failed: {error}", file=sys.stderr)
        return 1
    print(f"Built HTML deck: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
