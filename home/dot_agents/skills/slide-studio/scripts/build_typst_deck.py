#!/usr/bin/env python3
import argparse
import json
from math import isfinite
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
from build_html_deck import sanitize_svg
from experience_budget import require_experience
from structured_blocks import boolean_at, check_list_items, read_compare_or_flow, read_stat_hero, require_no_banned_terms
from validate_themes import COLOR_TOKENS, LENGTH_TOKENS, ROOT, validate_themes

ASPECT_RATIOS = {"16:9": "16-9", "4:3": "4-3", "16-9": "16-9", "4-3": "4-3"}
UNIT_SPACE = re.compile(r"(?<=\d) +(?=(?:km/h|ms|mm|cm|km|mg|kg|GB|MB|kB|Hz|px|pt|m|g|s|h|%|秒|分|時間|日|件|人|円)(?![A-Za-z]))")
# Emoji_Presentation plus pictographic Emoji, excluding plain ©, ™ and text arrows as in HTML mode.
EMOJI = re.compile(
    "[‼⁉ℹ⌚-⌛⌨⏏⏩-⏳⏸-⏺Ⓜ▪-▫▶◀◻-◾☀-☄☎☑☔-☕☘☝"
    "☠☢-☣☦☪☮-☯☸-☺♀♂♈-♓♟-♠♣♥-♦♨♻♾-♿⚒-⚗⚙⚛-⚜⚠-⚡"
    "⚧⚪-⚫⚰-⚱⚽-⚾⛄-⛅⛈⛎-⛏⛑⛓-⛔⛩-⛪⛰-⛵⛷-⛺⛽✂✅✈-✍✏✒✔"
    "✖✝✡✨✳-✴❄❇❌❎❓-❕❗❣-❤➕-➗➡➰➿⤴-⤵⬅-⬇⬛-⬜"
    "⭐⭕〰〽㊗㊙🀄🃏🅰-🅱🅾-🅿🆎🆑-🆚🇦-🇿🈁-🈂🈚🈯🈲-🈺🉐-🉑🌀-🌡"
    "🌤-🎓🎖-🎗🎙-🎛🎞-🏰🏳-🏵🏷-📽📿-🔽🕉-🕎🕐-🕧🕯-🕰🕳-🕺🖇🖊-🖍🖐🖕-🖖🖤-🖥🖨🖱-🖲🖼"
    "🗂-🗄🗑-🗓🗜-🗞🗡🗣🗨🗯🗳🗺-🙏🚀-🛅🛋-🛒🛕-🛗🛜-🛥🛩🛫-🛬🛰🛳-🛼🟠-🟫🟰"
    "🤌-🤺🤼-🥅🥇-🧿🩰-🩼🪀-🪉🪏-🫆🫎-🫜🫟-🫩🫰-🫸](?!\ufe0e)|\ufe0f|[0-9#*]\u20e3"
)
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
MATH_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|\\[^\n]|//|/\*|[#$"`]|[A-Za-z]+', re.DOTALL)
MATH_FORBIDDEN = {
    "#", "$", '"', "`", "//", "/*", "std", "eval", "read", "raw", "include", "import", "image", "bibliography",
    "csv", "json", "yaml", "toml", "xml", "cbor", "pdf", "plugin", "emoji",
}


def require(condition, path, expectation):
    if not condition:
        raise ValueError(f"{path} {expectation}")


def object_at(value, path):
    require(isinstance(value, dict), path, "must be an object")
    return value


def array_at(value, path, *, allow_empty=False):
    require(isinstance(value, list) and (allow_empty or value), path,
            "must be an array" if allow_empty else "must be a non-empty array")
    return value


def string_at(value, path):
    require(isinstance(value, str) and value.strip(), path, "must be a non-empty string")
    require(not EMOJI.search(value), path, "must not contain emoji")
    require(not CONTROL.search(value), path, "must not contain control characters or unpaired surrogates")
    return value


def string_literal(value):
    return json.dumps(value, ensure_ascii=False)


def text_at(value, path):
    value = UNIT_SPACE.sub("\u00a0", string_at(value, path).strip())
    return f"text({string_literal(value)})"


def text_or_number(value, path):
    if type(value) is int or (type(value) is float and isfinite(value)):
        value = str(value)
    return text_at(value, path)


def optional_value(obj, key, path, encode=text_at):
    return encode(obj[key], f"{path}/{key}") if key in obj else "none"


def array_literal(items):
    return "(" + "".join(f"{item}, " for item in items) + ")"


def index_at(value, size, path):
    require(type(value) is int and 0 <= value < size, path, "must be a zero-based index in range")
    return value


def render_table(block, path):
    headers = array_at(block.get("headers"), f"{path}/headers")
    rows = array_at(block.get("rows"), f"{path}/rows")
    numeric = array_at(block.get("numeric_columns", []), f"{path}/numeric_columns", allow_empty=True)
    numeric = array_literal(index_at(value, len(headers), f"{path}/numeric_columns/{i}")
                            for i, value in enumerate(numeric))
    highlight = index_at(block["highlight_row"], len(rows), f"{path}/highlight_row") if "highlight_row" in block else "none"
    caption = optional_value(block, "caption", path)
    head = array_literal(text_at(value, f"{path}/headers/{i}") for i, value in enumerate(headers))
    cells = []
    for i, row in enumerate(rows):
        row_path = f"{path}/rows/{i}"
        require(isinstance(row, list) and len(row) == len(headers), row_path, "must match the header column count")
        cells.extend(text_or_number(value, f"{row_path}/{j}") for j, value in enumerate(row))
    return f"#studio-table(studio-tokens, {head}, {array_literal(cells)}, {numeric}, {highlight}, {caption})"


def render_compare_or_flow(block, path):
    groups, caption = read_compare_or_flow(block, path, text_at)
    entries = array_literal(f"(label: {label or 'none'}, title: {title}, items: {array_literal(items)}, "
                            f"highlight: {'true' if highlight else 'false'}, ordered: {'true' if ordered else 'false'})"
                            for label, title, items, highlight, ordered in groups)
    return (f"#studio-compare-or-flow(studio-tokens, {entries}, {caption or 'none'}, "
            f"flow: {'true' if block['type'] == 'flow' else 'false'})")


def render_stat_hero(block, path):
    stats, items, summary, caption = read_stat_hero(block, path, text_at, text_or_number)
    cells = array_literal(f"(value: {value}, label: {label}, highlight: {'true' if highlight else 'false'})"
                          for value, label, highlight in stats)
    return (f"#studio-stat-hero(studio-tokens, {cells}, {array_literal(items)}, "
            f"{summary or 'none'}, {caption or 'none'})")


def render_math(block, path):
    body_path = f"{path}/body"
    body = string_at(block.get("body"), body_path).strip()
    # Math is evaluated in math mode, never spliced into the document. Forbid code and access to std.
    require(not any(token.group() in MATH_FORBIDDEN for token in MATH_TOKEN.finditer(body)), body_path,
            'must be Typst math without embedded code, raw backticks, comments or file access (quote reserved words such as "std" or "pdf")')
    require(r"\u{" not in body, body_path, "must use Unicode characters directly, not Typst Unicode escapes")
    label = optional_value(block, "label", path, lambda value, at: string_literal(string_at(value, at).strip()))
    caption = optional_value(block, "caption", path)
    return f"#studio-math(studio-tokens, {string_literal(body)}, {label}, {caption})"


def render_bar_chart(block, path):
    label = optional_value(block, "label", path)
    unit = optional_value(block, "unit", path)
    items = []
    highlighted = 0
    for j, raw in enumerate(array_at(block.get("items"), f"{path}/items")):
        at = f"{path}/items/{j}"
        item = object_at(raw, at)
        name = text_at(item.get("label"), f"{at}/label")
        value = item.get("value")
        require((type(value) is int or (type(value) is float and isfinite(value))) and value >= 0,
                f"{at}/value", "must be a finite non-negative number")
        hl = item.get("highlight", False)
        require(type(hl) is bool, f"{at}/highlight", "must be a boolean")
        highlighted += int(hl)
        items.append(f"(label: {name}, value: {value}, highlight: {'true' if hl else 'false'})")
    require(highlighted <= 1, f"{path}/items", "may highlight at most one bar")
    return f"#studio-bar-chart(studio-tokens, {label}, {array_literal(items)}, {unit})"


def resolve_svg_for_typst(raw_svg, path, theme):
    serialized = sanitize_svg(raw_svg, path)
    # Replace CSS theme variables var(--token) with concrete hex colors for standalone SVG rendering.
    def replace_var(match):
        token = match.group(1)
        if token in COLOR_TOKENS and token in theme:
            return theme[token]
        return match.group(0)
    resolved = re.sub(r"var\(--([A-Za-z0-9_-]+)\)", replace_var, serialized)
    resolved = resolved.replace('font-family="inherit"', 'font-family="BIZ UDPGothic, Noto Sans CJK JP, sans-serif"')
    if "font-family=" not in resolved:
        resolved = resolved.replace("<svg ", '<svg font-family="BIZ UDPGothic, Noto Sans CJK JP, sans-serif" ', 1)
    # Remove XML namespace prefix ns0: if ElementTree emitted it for default SVG namespace.
    resolved = resolved.replace("ns0:", "").replace("xmlns:ns0=", "xmlns=")
    if "xmlns=" not in resolved:
        resolved = resolved.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    return resolved


def render_blocks(blocks, path, *, in_column=False, boxless=False, theme=None):
    output = []
    for i, block in enumerate(array_at(blocks, path, allow_empty=not in_column)):
        at = f"{path}/{i}"
        block = object_at(block, at)
        kind = block.get("type")
        if kind == "paragraph":
            role = block.get("role")
            if role not in (None, "caption"):
                raise ValueError(f"{at}/role must be caption when specified")
            content = text_at(block.get("text"), f"{at}/text")
            output.append(f"#studio-caption(studio-tokens, {content})" if role == "caption" else f"#par({content})")
        elif kind == "bullets":
            items = array_at(block.get("items"), f"{at}/items")
            ordered = boolean_at(block, "ordered", at)
            parsed = [text_at(value, f"{at}/items/{j}") for j, value in enumerate(items)]
            check_list_items([value if isinstance(value, str) else "" for value in items], f"{at}/items", ordered=ordered)
            fn = "enum" if ordered else "list"
            output.append(f"#{fn}({', '.join(parsed)})")
        elif kind == "table":
            output.append(render_table(block, at))
        elif kind in ("compare", "flow"):
            output.append(render_compare_or_flow(block, at))
        elif kind == "stat_hero":
            output.append(render_stat_hero(block, at))
        elif kind == "kpi":
            label = text_at(block.get("label"), f"{at}/label")
            value = text_or_number(block.get("value"), f"{at}/value")
            open_kpi = boolean_at(block, "boxless", at) or boxless
            flag = ", boxless: true" if open_kpi else ""
            output.append(f"#studio-kpi(studio-tokens, {label}, {value}{flag})")
        elif kind == "bar_chart":
            output.append(render_bar_chart(block, at))
        elif kind == "svg":
            caption = optional_value(block, "label", at) if "label" in block else optional_value(block, "caption", at)
            resolved = resolve_svg_for_typst(block.get("svg"), at, theme or {})
            output.append(f"#studio-svg(studio-tokens, {string_literal(resolved)}, {caption})")
        elif kind == "two_column" and not in_column:
            open_columns = boolean_at(block, "boxless", at)
            left = render_blocks(block.get("left"), f"{at}/left", in_column=True, boxless=open_columns, theme=theme)
            right = render_blocks(block.get("right"), f"{at}/right", in_column=True, boxless=open_columns, theme=theme)
            output.append(f"#studio-columns(studio-tokens)[\n{left}\n][\n{right}\n]")
        elif kind == "math":
            output.append(render_math(block, at))
        elif kind == "theorem":
            name = text_at(block.get("kind"), f"{at}/kind")
            title = optional_value(block, "title", at)
            body = text_at(block.get("body"), f"{at}/body")
            output.append(f"#studio-theorem(studio-tokens, {name}, {title}, {body})")
        elif kind == "code":
            body = string_literal(string_at(block.get("body"), f"{at}/body"))
            lang = optional_value(block, "lang", at, lambda value, path: string_literal(string_at(value, path).strip()))
            output.append(f"#studio-code(studio-tokens, {body}, {lang})")
        else:
            raise ValueError(f"{at}/type is unknown or not permitted in a column: {kind!r}")
    return "\n\n".join(output)


def render_slides(slides, theme=None):
    result = []
    seen_ids = set()
    for i, slide in enumerate(array_at(slides, "/slides")):
        path = f"/slides/{i}"
        slide = object_at(slide, path)
        slide_id = string_at(slide.get("id"), f"{path}/id").strip()
        require(slide_id not in seen_ids, f"{path}/id", "must be unique")
        seen_ids.add(slide_id)
        title = text_at(slide.get("title"), f"{path}/title")
        kind = slide.get("kind", "content")
        require(kind in ("content", "title"), f"{path}/kind", "must be content or title")
        if kind == "title":
            require("blocks" not in slide, f"{path}/blocks", "is not supported on title slides")
            eyebrow = optional_value(slide, "eyebrow", path)
            subtitle = optional_value(slide, "subtitle", path)
            meta_items = array_at(slide.get("meta_items", []), f"{path}/meta_items", allow_empty=True)
            meta_literal = array_literal(text_at(item, f"{path}/meta_items/{j}") for j, item in enumerate(meta_items))
            result.append(f"#studio-title-slide(studio-tokens, {title}, {eyebrow}, {subtitle}, {meta_literal})")
            continue
        section = optional_value(slide, "section", path)
        tabs = array_at(slide["tabs"], f"{path}/tabs") if "tabs" in slide else []
        active = index_at(slide["active_tab"], len(tabs), f"{path}/active_tab") if "active_tab" in slide else 0
        tab_content = array_literal(text_at(tab, f"{path}/tabs/{j}") for j, tab in enumerate(tabs))
        blocks = render_blocks(slide.get("blocks"), f"{path}/blocks", theme=theme)
        result.append(f"#studio-slide(studio-tokens, {title}, {section}, {tab_content}, {active})[\n{blocks}\n]")
    return result


def build_deck(deck):
    deck = object_at(deck, "/")
    require_no_banned_terms(deck)
    meta = object_at(deck.get("meta"), "/meta")
    title = text_at(meta.get("title"), "/meta/title")
    language = meta.get("language")
    require(isinstance(language, str) and re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*", language),
            "/meta/language", "must be a language tag such as ja or en-US")
    aspect = meta.get("aspect_ratio")
    require(isinstance(aspect, str) and aspect in ASPECT_RATIOS, "/meta/aspect_ratio", "must be 16:9 or 4:3")
    aspect = ASPECT_RATIOS[aspect]
    theme_data = json.loads((ROOT / "assets/themes.json").read_text(encoding="utf-8"))
    errors = validate_themes(theme_data)
    if errors:
        raise ValueError("Invalid theme assets:\n" + "\n".join(errors))
    themes = theme_data["themes"]
    name = meta.get("theme")
    require(isinstance(name, str) and name in themes, "/meta/theme", "must name a built-in theme")
    theme = themes[name]
    colors = [f'{key}: rgb("{theme[key]}")' for key in COLOR_TOKENS]
    lengths = [f'{key}: {int(theme[key][:-2]) * 0.75:g}pt' for key in LENGTH_TOKENS]
    tokens = ",\n  ".join([*colors, *lengths, f'structure: "{name}"'])
    info = ", ".join([f"title: {title}"] + [f"{key}: {optional_value(meta, key, '/meta')}" for key in ("subtitle", "author", "date")])
    slides = render_slides(deck.get("slides"), theme=theme)
    require_experience(deck.get("slides"))
    template = (ROOT / "assets/typst/slide-studio.typ").read_text(encoding="utf-8")
    lang_parts = language.split("-")
    lang_code = lang_parts[0].lower()
    region = f'"{lang_parts[1].upper()}"' if len(lang_parts) >= 2 and re.fullmatch(r"[A-Za-z]{2}", lang_parts[1]) else "none"
    return (f"// slide-studio: {aspect} {len(slides)}\n{template}\n#let studio-tokens = (\n  {tokens},\n)\n"
            f'#show: studio-deck.with(studio-tokens, aspect-ratio: "{aspect}", '
            f'language: "{lang_code}", region: {region}, info: config-info({info}))\n\n'
            + "\n\n".join(slides) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Build a self-contained Touying deck from structured JSON.")
    parser.add_argument("deck", type=Path)
    parser.add_argument("--output", "-o", type=Path, required=True)
    args = parser.parse_args()
    try:
        source = build_deck(json.loads(args.deck.read_text(encoding="utf-8")))
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(source)
    except (OSError, ValueError) as error:
        print(f"Build failed: {error}", file=sys.stderr)
        return 1
    print(f"Built Typst deck: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
