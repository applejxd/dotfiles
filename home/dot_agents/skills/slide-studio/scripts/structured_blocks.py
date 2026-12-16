"""Shared schema for the open comparison, flow, and statistics blocks."""

import re
import unicodedata
import xml.etree.ElementTree as ET

MANUAL_LIST_MARKER_RE = re.compile(
    r"^\s*(?:[•・▪▸●■◆]|[-*–—]\s+|[①-⑳]\s+|\([1-9]\d?\)\s+|（[1-9]\d?）\s+|\d{1,2}[.)）．、]\s+)"
)

FINE_PRINT_CAPTION_RE = re.compile(
    r"(?:\n|。(?!\s*$)|(?:^|[\s　/／・(（])(?:※|＊|注記[:：]|注\d*[:：]|補足[:：]|前提[:：]|Note\s*:|（注）|\(注\)))",
    flags=re.IGNORECASE,
)


def _iter_svg_caption_texts(svg_markup):
    try:
        root = ET.fromstring(svg_markup)
    except ET.ParseError:
        for m in re.finditer(
            r'<text\b[^>]*data-role\s*=\s*["\']caption["\'][^>]*>(.*?)</text>',
            svg_markup,
            flags=re.DOTALL,
        ):
            yield re.sub(r"<[^>]+>", "", m.group(1))
        return
    for elem in root.iter():
        if elem.attrib.get("data-role") == "caption":
            yield "".join(elem.itertext())


def _svg_plain_text(svg_markup):
    try:
        root = ET.fromstring(svg_markup)
    except ET.ParseError:
        return re.sub(r"<[^>]+>", "", svg_markup)
    return "\n".join("".join(elem.itertext()) for elem in root.iter())


def find_fine_print_caption_errors(deck):
    """Reject multi-sentence prose, line breaks, or disclaimer prefixes hidden in captions."""
    if not isinstance(deck, dict):
        return []
    slides = deck.get("slides")
    if not isinstance(slides, list):
        return []
    errors = []

    def check_caption(value, path):
        if not isinstance(value, str):
            return
        match = FINE_PRINT_CAPTION_RE.search(value)
        if match:
            token = match.group(0).strip() or repr(match.group(0))
            errors.append(
                f"{path} hides prose/disclaimer ({token!r}) in fine-print caption; "
                "captions are for one-line figure/table labels and source citations only — promote key points to body text or remove them"
            )

    def walk_blocks(blocks, base):
        if not isinstance(blocks, list):
            return
        for i, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            at = f"{base}/{i}"
            if "caption" in block:
                check_caption(block.get("caption"), f"{at}/caption")
            if block.get("type") == "paragraph" and block.get("role") == "caption":
                check_caption(block.get("text"), f"{at}/text")
            if block.get("type") == "svg":
                if "label" in block:
                    check_caption(block.get("label"), f"{at}/label")
                if isinstance(block.get("svg"), str):
                    for cap_text in _iter_svg_caption_texts(block["svg"]):
                        check_caption(cap_text, f"{at}/svg[data-role=caption]")
            for side in ("left", "right"):
                if side in block:
                    walk_blocks(block.get(side), f"{at}/{side}")

    for s_idx, slide in enumerate(slides):
        if isinstance(slide, dict):
            walk_blocks(slide.get("blocks"), f"/slides/{s_idx}/blocks")
    return errors


def check_list_items(items, path, *, ordered=False):
    for j, item in enumerate(items):
        if isinstance(item, str) and MANUAL_LIST_MARKER_RE.match(item):
            if ordered:
                raise ValueError(
                    f"{path}/{j} must not include a manual list marker when ordered is true; remove the leading marker prefix"
                )
            raise ValueError(
                f"{path}/{j} must not start with a manual list marker; remove the leading marker prefix "
                "(and set ordered: true if a numbered list is intended)"
            )


def find_list_marker_errors(deck):
    """Validate ordered flags and manual list markers across bullets, compare, flow, and stat_hero."""
    if not isinstance(deck, dict):
        return []
    slides = deck.get("slides")
    if not isinstance(slides, list):
        return []
    errors = []

    def check_items(items, path, ordered):
        if not isinstance(items, list):
            return
        try:
            check_list_items(items, path, ordered=ordered)
        except ValueError as exc:
            errors.append(str(exc))

    def walk_blocks(blocks, base):
        if not isinstance(blocks, list):
            return
        for i, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            at = f"{base}/{i}"
            btype = block.get("type")
            if btype == "bullets":
                ordered = block.get("ordered", False)
                if type(ordered) is not bool:
                    errors.append(f"{at}/ordered must be a boolean")
                else:
                    check_items(block.get("items"), f"{at}/items", ordered)
            elif btype in ("compare", "flow"):
                group = "steps" if btype == "flow" else "columns"
                members = block.get(group)
                if isinstance(members, list):
                    for m_idx, member in enumerate(members):
                        if not isinstance(member, dict):
                            continue
                        mat = f"{at}/{group}/{m_idx}"
                        ordered = member.get("ordered", False)
                        if type(ordered) is not bool:
                            errors.append(f"{mat}/ordered must be a boolean")
                        else:
                            check_items(member.get("items"), f"{mat}/items", ordered)
            elif btype == "stat_hero" and "items" in block:
                check_items(block.get("items"), f"{at}/items", False)
            for side in ("left", "right"):
                if side in block:
                    walk_blocks(block.get(side), f"{at}/{side}")

    for s_idx, slide in enumerate(slides):
        if isinstance(slide, dict):
            walk_blocks(slide.get("blocks"), f"/slides/{s_idx}/blocks")
    return errors


def _norm_text(value):
    return unicodedata.normalize("NFKC", value).casefold()


def find_banned_term_errors(deck):
    """Scan all leaf text/numbers (including parsed SVG text, claim, and speaker notes) against meta.banned_terms."""
    if not isinstance(deck, dict):
        return []
    meta = deck.get("meta")
    if not isinstance(meta, dict) or "banned_terms" not in meta:
        return []
    raw_terms = meta.get("banned_terms")
    if not isinstance(raw_terms, list) or any(not isinstance(t, str) or not t.strip() for t in raw_terms):
        return ["/meta/banned_terms must be an array of non-empty strings"]
    terms = [(t.strip(), _norm_text(t.strip())) for t in raw_terms]
    if not terms:
        return []
    errors = []

    def scan_text(text_val, path):
        folded = _norm_text(text_val)
        for original, needle in terms:
            if needle in folded:
                errors.append(
                    f"{path} contains banned term {original!r} (from /meta/banned_terms); remove or replace it across slides and notes"
                )

    def walk(node, path, *, in_blocks=False):
        if isinstance(node, str):
            scan_text(node, path)
        elif in_blocks and isinstance(node, (int, float)) and not isinstance(node, bool):
            scan_text(str(node), path)
        elif isinstance(node, list):
            for i, item in enumerate(node):
                walk(item, f"{path}/{i}", in_blocks=in_blocks)
        elif isinstance(node, dict):
            is_svg_block = node.get("type") == "svg"
            for key, value in node.items():
                if path == "/meta" and key == "banned_terms":
                    continue
                child_path = f"{path}/{key}"
                if is_svg_block and key == "svg" and isinstance(value, str):
                    # Check both raw markup and XML-parsed concatenated text (catches split <tspan> terms)
                    combined = value + "\n" + _svg_plain_text(value)
                    scan_text(combined, child_path)
                else:
                    walk(value, child_path, in_blocks=in_blocks or key == "blocks")

    walk(deck, "")
    return errors


def require_clean_deck(deck):
    errors = find_banned_term_errors(deck) + find_fine_print_caption_errors(deck) + find_list_marker_errors(deck)
    if errors:
        raise ValueError("\n".join(errors))


require_no_banned_terms = require_clean_deck


def boolean_at(block, key, path):
    value = block.get(key, False)
    if type(value) is not bool:
        raise ValueError(f"{path}/{key} must be a boolean")
    return value


def read_compare_or_flow(block, path, text_at):
    flow = block["type"] == "flow"
    group, label_key, maximum, max_items = ("steps", "step", 5, 4) if flow else ("columns", "label", 3, 5)
    group_path = f"{path}/{group}"
    members = block.get(group)
    if not isinstance(members, list) or not 2 <= len(members) <= maximum:
        raise ValueError(f"{group_path} must be an array of 2 to {maximum} entries")

    result = []
    for i, member in enumerate(members):
        at = f"{group_path}/{i}"
        if not isinstance(member, dict):
            raise ValueError(f"{at} must be an object")
        label = member.get(label_key, f"{i + 1:02d}") if flow else member.get(label_key)
        if flow or label_key in member:
            label = text_at(label, f"{at}/{label_key}")
        title = text_at(member.get("title"), f"{at}/title")
        items = member.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= max_items:
            raise ValueError(f"{at}/items must be an array of 1 to {max_items} entries")
        ordered = boolean_at(member, "ordered", at)
        raw_items = [item if isinstance(item, str) else "" for item in items]
        parsed_items = [text_at(item, f"{at}/items/{j}") for j, item in enumerate(items)]
        check_list_items(raw_items, f"{at}/items", ordered=ordered)
        result.append((label, title, parsed_items, boolean_at(member, "highlight", at), ordered))
    if sum(highlight for _, _, _, highlight, _ in result) > 1:
        raise ValueError(f"{group_path} may highlight at most one entry")
    caption = text_at(block["caption"], f"{path}/caption") if "caption" in block else None
    return result, caption


def read_stat_hero(block, path, text_at, text_or_number):
    stats = block.get("stats")
    if not isinstance(stats, list) or not 1 <= len(stats) <= 3:
        raise ValueError(f"{path}/stats must be an array of 1 to 3 entries")
    result = []
    for i, stat in enumerate(stats):
        at = f"{path}/stats/{i}"
        if not isinstance(stat, dict):
            raise ValueError(f"{at} must be an object")
        result.append((text_or_number(stat.get("value"), f"{at}/value"), text_at(stat.get("label"), f"{at}/label"),
                       boolean_at(stat, "highlight", at)))
    if sum(highlight for _, _, highlight in result) > 1:
        raise ValueError(f"{path}/stats may highlight at most one entry")
    items, summary = [], None
    if "items" in block:
        if "summary" in block:
            raise ValueError(f"{path} must not specify both items and summary")
        if not isinstance(block["items"], list) or not 1 <= len(block["items"]) <= 4:
            raise ValueError(f"{path}/items must be an array of 1 to 4 entries")
        items = [text_at(item, f"{path}/items/{j}") for j, item in enumerate(block["items"])]
        check_list_items([item if isinstance(item, str) else "" for item in block["items"]], f"{path}/items")
    if "summary" in block:
        summary = text_at(block["summary"], f"{path}/summary")
    caption = text_at(block["caption"], f"{path}/caption") if "caption" in block else None
    return result, items, summary, caption


PPTX_OVERRIDE_KEYS = {"title", "section", "eyebrow", "subtitle", "meta_items"}


def pptx_record(record, path):
    if not isinstance(record, dict):
        raise ValueError(f"{path} must be an object")
    overrides = record.get("pptx_overrides", {})
    if not isinstance(overrides, dict) or not (overrides.keys() <= PPTX_OVERRIDE_KEYS):
        allowed = ", ".join(sorted(PPTX_OVERRIDE_KEYS))
        raise ValueError(f"{path}/pptx_overrides must be an object containing only {allowed}")
    rendered = {key: value for key, value in record.items() if key != "pptx_overrides"} | overrides
    if "section" in rendered:
        rendered.pop("tabs", None)
        rendered.pop("active_tab", None)
    return rendered
