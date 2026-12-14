#!/usr/bin/env python3
import argparse
import json
from math import isfinite
import os
from pathlib import Path
import re
import subprocess
import sys

sys.dont_write_bytecode = True
PAGE_SIZES = {"16-9": (841.89, 473.56), "4-3": (793.70, 595.28)}
DECK_HEADER = re.compile(r"// slide-studio: (16-9|4-3) ([1-9][0-9]*)")
PAGE_SIZE = re.compile(r"^Page\s+(\d+)\s+size:\s+(\d+(?:\.\d+)?) x (\d+(?:\.\d+)?) pts", re.MULTILINE)
OVERFLOW = re.compile(r"\[touying\] detecting slide content overflow at page (\d+) \(slide (\d+),")


def fail(report, code, message, **details):
    item = {"code": code, "message": message, **details}
    if item not in report["failures"]:
        report["failures"].append(item)


def record_warning(report, warning):
    message = warning.message.replace("\b", "")
    match = OVERFLOW.search(message)
    if match:
        # Touying's uniwarn emits this as a deliberately invalid font family.
        fail(report, "overflow", message[match.start():], page=int(match[1]), slide=int(match[2]))
    else:
        fail(report, "compile-warning", message, diagnostic=warning.diagnostic.replace("\b", ""))


def write_artifact(path, content):
    with path.open("xb") as handle:
        handle.write(content)


def poppler(command, *args):
    result = subprocess.run([command, *args], env={**os.environ, "LC_ALL": "C"},
                            capture_output=True, encoding="utf-8", errors="replace", check=False)
    if result.returncode:
        raise ValueError(f"{command} failed: {result.stderr.strip()}")
    return result.stdout


def inspect_pdf(path, report, aspect):
    try:
        info = poppler("pdfinfo", str(path))
        match = re.search(r"^Pages:\s+([1-9][0-9]*)\s*$", info, re.MULTILINE)
        if not match:
            raise ValueError("pdfinfo did not report a positive page count")
        pages = report["pages"] = int(match[1])
    except (OSError, ValueError) as error:
        fail(report, "pdf-pages", str(error))
        return

    try:
        info = poppler("pdfinfo", "-f", "1", "-l", str(pages), str(path))
        sizes = [(int(page), float(width), float(height)) for page, width, height in PAGE_SIZE.findall(info)]
        report["page_sizes_pt"] = [[width, height] for _, width, height in sizes]
        if [page for page, _, _ in sizes] != list(range(1, pages + 1)):
            fail(report, "pdf-size", "pdfinfo did not report dimensions for every page")
        for page, width, height in sizes:
            candidates = [name for name, (w, h) in PAGE_SIZES.items()
                          if abs(w - width) <= 1 and abs(h - height) <= 1]
            if aspect is None and candidates:
                aspect = candidates[0]
            if aspect not in candidates:
                fail(report, "pdf-size", f"{width:g} x {height:g} pt does not match {aspect or '16-9 or 4-3'}", page=page)
    except (OSError, ValueError) as error:
        fail(report, "pdf-size", str(error))

    try:
        text = poppler("pdftotext", "-enc", "UTF-8", str(path), "-")
        page_text = text.removesuffix("\f").split("\f")
        report["vector_text"] = len(page_text) == pages and all(page.strip() for page in page_text)
        if not report["vector_text"]:
            fail(report, "pdf-text", "pdftotext did not extract text from every page")
    except (OSError, ValueError) as error:
        fail(report, "pdf-text", str(error))


def regular_bold_families(fonts):
    weights = {}
    for font in fonts:
        if font.style == "normal" and font.weight in (400, 700):
            weights.setdefault(font.family.lower(), set()).add(font.weight)
    return sorted(family for family, found in weights.items() if found == {400, 700})


def render_deck(source, out_dir, ppi, skip_pdf, report):
    try:
        import typst
    except ImportError:
        fail(report, "runtime", "Install the pinned typst package: uv run --no-project --with typst==0.15.2")
        return

    version = str(getattr(typst, "__version__", ""))
    if not version.startswith("0.15."):
        fail(report, "runtime", f"Unsupported typst package version {version or 'unknown'}; require 0.15.x (e.g. typst==0.15.2)")
        return

    with source.open(encoding="utf-8") as handle:
        header = DECK_HEADER.fullmatch(handle.readline().rstrip("\r\n"))
    aspect, expected_pages = (header[1], int(header[2])) if header else (None, None)
    cache = Path(os.environ.get("TYPST_PACKAGE_CACHE_PATH") or (Path.cwd() / ".tmp/typst-cache"))
    font_dir_env = os.environ.get("SLIDE_STUDIO_FONT_DIR")
    candidate_font_dir = Path(font_dir_env) if font_dir_env else (Path.cwd() / ".tmp/fonts/slide-studio")
    font_paths = [candidate_font_dir] if candidate_font_dir.is_dir() else []
    sys_inputs = {"slide-studio-regular-bold": "\n".join(regular_bold_families(typst.Fonts(font_paths=font_paths).fonts()))}
    try:
        compiler = typst.Compiler(
            source, root=source.parent, package_cache_path=cache, font_paths=font_paths, sys_inputs=sys_inputs,
        )
        images, warnings = compiler.compile_with_warnings(format="png", ppi=ppi)
        for warning in warnings:
            record_warning(report, warning)
        if isinstance(images, bytes):
            images = [images]
        for index, image in enumerate(images, start=1):
            write_artifact(out_dir / f"slide-{index:02}.png", image)
            report["png_count"] += 1

        if not skip_pdf:
            pdf, warnings = compiler.compile_with_warnings(format="pdf")
            for warning in warnings:
                record_warning(report, warning)
            pdf_path = out_dir / "deck.pdf"
            write_artifact(pdf_path, pdf)
            inspect_pdf(pdf_path, report, aspect)
    except typst.TypstError as error:
        fail(report, "compile-error", error.message, diagnostic=error.diagnostic)
        return

    pages = report["pages"]
    count = report["png_count"]
    if pages is not None and count != pages:
        fail(report, "png-count", f"Expected {pages} PNGs (PDF page count); got {count}")
    if expected_pages is not None:
        if pages is not None and pages != expected_pages:
            fail(report, "pdf-pages", f"Expected {expected_pages} PDF pages (source slide count); got {pages}")
        if count != expected_pages:
            fail(report, "png-count", f"Expected {expected_pages} PNGs (source slide count); got {count}")


def main():
    parser = argparse.ArgumentParser(description="Render and validate a Touying deck as PDF and per-slide PNGs.")
    parser.add_argument("deck", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--ppi", type=float, default=144)
    parser.add_argument("--skip-pdf", action="store_true", help="only render PNGs; skip PDF inspection")
    parser.add_argument("--json", action="store_true", help="also print the JSON report to stdout")
    args = parser.parse_args()
    if not isfinite(args.ppi) or args.ppi <= 0:
        parser.error("--ppi must be positive and finite")

    report = {"ok": False, "failures": [], "pages": None, "page_sizes_pt": [], "png_count": 0, "vector_text": None}
    try:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        if any(args.out_dir.iterdir()):
            raise ValueError("--out-dir must be new or empty")
    except (OSError, ValueError) as error:
        fail(report, "output-directory", str(error))
    else:
        try:
            render_deck(args.deck.resolve(), args.out_dir, args.ppi, args.skip_pdf, report)
        except Exception as error:
            fail(report, "render-error", str(error))
        report["ok"] = not report["failures"]
        try:
            write_artifact(args.out_dir / "report.json", (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        except OSError as error:
            fail(report, "output-report", str(error))
            report["ok"] = False

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report["failures"]:
        for item in report["failures"]:
            print(f"{item['code']}: {item['message']}", file=sys.stderr)
    else:
        print(f"Rendered {report['png_count']} slide(s): {args.out_dir}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
