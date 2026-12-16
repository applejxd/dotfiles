#!/usr/bin/env python3
import argparse
import json
from math import isfinite
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from experience_budget import experience_errors, experience_warnings
from structured_blocks import find_banned_term_errors, find_fine_print_caption_errors, find_list_marker_errors
from validate_themes import THEME_NAMES

ASPECTS = {"16:9": (1280, 720), "4:3": (960, 720)}
MODES = ("html", "typst", "pptx")
ROLES = ("title", "agenda", "hook", "context", "evidence", "mechanism", "decision", "action", "close", "summary")
VISUAL_TYPES = ("chart", "diagram", "screenshot", "photo", "table", "native-shapes", "none")


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def positive_number(value):
    return type(value) is int and value > 0 or type(value) is float and isfinite(value) and value > 0


def validate_plan(plan):
    if not isinstance(plan, dict):
        return ["/ must be an object"]
    errors = []

    def required_text(data, key, path, limit=None):
        value = data.get(key)
        if not nonempty(value):
            errors.append(f"{path}/{key} must be a non-empty string")
            return None
        value = value.strip()
        if limit is not None and len(value) > limit:
            errors.append(f"{path}/{key} exceeds the {limit}-character budget")
        return value

    def allowed(data, key, path, choices):
        if data.get(key) not in choices:
            errors.append(f"{path}/{key} must be one of {', '.join(choices)}")

    def optional_positive(data, key, path):
        if key in data and not positive_number(data[key]):
            errors.append(f"{path}/{key} must be a positive number")

    meta = plan.get("meta")
    if not isinstance(meta, dict):
        errors.append("/meta must be an object")
    else:
        for key in ("title", "audience", "objective", "language"):
            required_text(meta, key, "/meta")
        for key, choices in (("mode", MODES), ("theme", THEME_NAMES), ("aspect_ratio", tuple(ASPECTS))):
            allowed(meta, key, "/meta", choices)
        optional_positive(meta, "duration_minutes", "/meta")

    slides = plan.get("slides")
    if not isinstance(slides, list) or not slides:
        return errors + ["/slides must be a non-empty array"]
    seen_ids = set()
    previous_layout, streak = None, 0
    for index, slide in enumerate(slides):
        path = f"/slides/{index}"
        if not isinstance(slide, dict):
            errors.append(f"{path} must be an object")
            previous_layout, streak = None, 0
            continue
        slide_id = required_text(slide, "id", path)
        if slide_id is not None:
            if slide_id == "__deck__":
                errors.append(f"{path}/id must not use reserved review id '__deck__'")
            elif slide_id in seen_ids:
                errors.append(f"{path}/id duplicates {slide_id!r}")
            seen_ids.add(slide_id)
        allowed(slide, "role", path, ROLES)
        required_text(slide, "title", path, 100)
        if "claim" not in slide and ("blocks" in slide or slide.get("kind") == "title"):
            required_text({"claim": slide.get("title")}, "claim", path, 220)
        else:
            required_text(slide, "claim", path, 220)
        evidence = slide.get("evidence")
        if not isinstance(evidence, list) or not all(nonempty(item) for item in evidence):
            errors.append(f"{path}/evidence must be an array of non-empty strings")
        elif slide.get("role") in ("evidence", "decision") and not evidence:
            errors.append(f"{path}/evidence must cite a source for an evidence or decision slide")
        visual = slide.get("visual")
        if not isinstance(visual, dict):
            errors.append(f"{path}/visual must be an object")
        else:
            visual_type = visual.get("type")
            allowed(visual, "type", f"{path}/visual", VISUAL_TYPES)
            if visual_type in VISUAL_TYPES and visual_type != "none":
                required_text(visual, "purpose", f"{path}/visual")
        layout = required_text(slide, "layout", path)
        streak = streak + 1 if layout is not None and layout == previous_layout else 1
        if streak >= 3:
            errors.append(f"{path}/layout repeats {layout!r} for three consecutive slides")
        previous_layout = layout
        required_text(slide, "speaker_goal", path)
        optional_positive(slide, "timing_seconds", path)
    return (
        errors
        + experience_errors(slides)
        + find_banned_term_errors(plan)
        + find_fine_print_caption_errors(plan)
        + find_list_marker_errors(plan)
    )


def main():
    parser = argparse.ArgumentParser(description="Validate a slide-studio deck plan or unified deck.json.")
    parser.add_argument("plan", type=Path)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--strict", action="store_true", help="Treat rhythm warnings as errors")
    args = parser.parse_args()
    warnings = []
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        errors = validate_plan(plan)
        if isinstance(plan, dict):
            warnings = experience_warnings(plan.get("slides"))
    except (OSError, ValueError) as error:
        errors = [str(error)]
    if args.strict:
        errors.extend(warnings)
        warnings = []
    if args.as_json:
        report = {"valid": not errors, "errors": errors}
        if warnings:
            report["warnings"] = warnings
        print(json.dumps(report, ensure_ascii=False))
    else:
        for warning in warnings:
            print(f"Warning: {warning}", file=sys.stderr)
        if errors:
            print("\n".join(errors), file=sys.stderr)
        else:
            print(f"Deck plan is valid: {args.plan}")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
