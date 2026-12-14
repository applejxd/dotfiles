"""Shared schema for the open comparison, flow, and statistics blocks."""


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
        result.append((label, title, [text_at(item, f"{at}/items/{j}") for j, item in enumerate(items)],
                       boolean_at(member, "highlight", at)))
    if sum(highlight for _, _, _, highlight in result) > 1:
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
