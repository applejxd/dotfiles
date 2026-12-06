#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
THEME_NAMES = ("formal", "casual", "technical")
ROLES = {
    "base": ["base", "surface", "ink", "muted", "line"],
    "main": ["main", "mainSoft"],
    "accent": ["accent", "accentFill", "accentSoft"],
}
COLOR_TOKENS = tuple(token for tokens in ROLES.values() for token in tokens)
LENGTH_TOKENS = ("radius", "gutter", "blockGap", "panelPadding")
TEXT_PAIRS = (
    ("ink", "base"), ("ink", "surface"), ("ink", "mainSoft"), ("ink", "accentSoft"),
    ("muted", "base"), ("muted", "surface"), ("muted", "mainSoft"),
    ("main", "base"), ("main", "surface"), ("main", "mainSoft"), ("base", "main"),
    ("accent", "base"), ("accent", "accentSoft"), ("accent", "mainSoft"),
)
REFERENCES = ("common-craft", "mode-html", "mode-typst", "mode-pptx")


def relative_luminance(color):
    def linear(channel):
        value = channel / 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    rgb = [linear(int(color[i:i + 2], 16)) for i in (1, 3, 5)]
    return sum(weight * channel for weight, channel in zip((0.2126, 0.7152, 0.0722), rgb))


def contrast_ratio(foreground, background):
    low, high = sorted((relative_luminance(foreground), relative_luminance(background)))
    return (high + 0.05) / (low + 0.05)


def validate_themes(data):
    if not isinstance(data, dict):
        return ["themes.json must contain an object"]
    errors = []
    if data.get("roles") != ROLES:
        errors.append("roles must define the base, main and accent color tokens")
    themes = data.get("themes")
    if not isinstance(themes, dict) or set(themes) != set(THEME_NAMES):
        return errors + ["themes must contain exactly formal, casual and technical"]
    for name, theme in themes.items():
        if not isinstance(theme, dict):
            errors.append(f"{name} must be an object")
            continue
        bad_colors = [key for key in COLOR_TOKENS if not isinstance(theme.get(key), str)
                      or not re.fullmatch(r"#[0-9A-Fa-f]{6}", theme[key])]
        for key in bad_colors:
            errors.append(f"{name}.{key} must be a #RRGGBB color")
        for key in LENGTH_TOKENS:
            if not isinstance(theme.get(key), str) or not re.fullmatch(r"[0-9]+px", theme[key]):
                errors.append(f"{name}.{key} must be an integer pixel length")
        if theme.get("structure") != name or not isinstance(theme.get("tone"), str) or not theme["tone"].strip():
            errors.append(f"{name} requires its named structure and a non-empty tone")
        badge = theme.get("badgeBackground")
        if badge not in ("main", "accent", "accentFill"):
            errors.append(f"{name}.badgeBackground must be main, accent or accentFill")
        if bad_colors:
            continue
        if theme["base"].upper() != "#FFFFFF":
            errors.append(f"{name}.base must be white")
        pairs = (*TEXT_PAIRS, ("base", badge)) if badge in ("main", "accent", "accentFill") else TEXT_PAIRS
        for foreground, background in pairs:
            ratio = contrast_ratio(theme[foreground], theme[background])
            if ratio < 4.5:
                errors.append(f"{name}: {foreground} on {background} is {ratio:.3f}:1 (minimum 4.5:1)")
    return errors


def check_skill(root=ROOT):
    skill = (root / "SKILL.md").read_text(encoding="utf-8")
    css = (root / "assets/html/slide-base.css").read_text(encoding="utf-8")
    errors = []
    if len(skill.splitlines()) > 500:
        errors.append("SKILL.md exceeds 500 lines")
    destinations = re.findall(r"\]\(\s*<?([^\s)>]+)", skill)
    destinations += re.findall(r"^\s*\[[^]]+\]:\s*<?([^\s>]+)", skill, re.MULTILINE)
    relative = set()
    for link in destinations:
        target = urlsplit(link)
        if not target.scheme and not target.netloc and target.path and not target.path.startswith("/"):
            path = unquote(target.path)
            relative.add(path)
            if not (root / path).exists():
                errors.append(f"SKILL.md link missing: {link}")
    for name in REFERENCES:
        if f"references/{name}.md" not in relative:
            errors.append(f"SKILL.md must link to references/{name}.md")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL).lower()
    properties = re.findall(r"(?<![\w-])(?:-webkit-|-moz-)?(backdrop-filter|box-shadow|filter)\s*:", css)
    gradients = re.findall(r"(?<![\w-])([\w-]*gradient)\s*\(", css)
    errors.extend(f"slide-base.css contains forbidden CSS: {item}" for item in sorted(set(properties + gradients)))
    return errors


def main():
    parser = argparse.ArgumentParser(description="Check slide-studio theme tokens and their WCAG contrast.")
    parser.add_argument("--check-skill", action="store_true", help="also validate SKILL.md and the base stylesheet")
    args = parser.parse_args()
    try:
        data = json.loads((ROOT / "assets/themes.json").read_text(encoding="utf-8"))
        errors = validate_themes(data)
        if args.check_skill:
            errors.extend(check_skill())
    except (OSError, ValueError) as error:
        errors = [str(error)]
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    suffix = "; SKILL.md and base CSS checks passed" if args.check_skill else ""
    print(f"{len(THEME_NAMES)} themes passed the token and WCAG 4.5:1 contrast checks{suffix}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
