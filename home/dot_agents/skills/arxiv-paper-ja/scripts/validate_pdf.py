#!/usr/bin/env python3
"""Validate a translated paper PDF, its TeX log, and optionally its TeX sources."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

FATAL_PATTERNS = {
    "missing glyph": re.compile(r"Missing character"),
    "undefined citation": re.compile(r"Citation .* undefined"),
    "undefined reference": re.compile(r"Reference .* undefined|undefined references"),
    "fatal TeX error": re.compile(
        r"Fatal error|Emergency stop|Undefined control sequence|! LaTeX Error:"
    ),
}

OVERFULL_HBOX_RE = re.compile(r"Overfull \\hbox")
INPUT_CMD_RE = re.compile(r"\\(?:input|include)\{([^}]+)\}")
LINE_COMMENT_RE = re.compile(r"(?<!\\)((?:\\\\)*)%.*$", re.MULTILINE)
VERBATIM_OR_COMMENT_BLOCK_RE = re.compile(
    r"\\begin\{(comment|verbatim|lstlisting|minted)\}.*?\\end\{\1\}",
    re.DOTALL,
)
MACRO_DEF_LINE_RE = re.compile(
    r"^\s*\\(?:def|edef|gdef|xdef|newcommand|renewcommand|providecommand|newenvironment|renewenvironment)\b.*$",
    re.MULTILINE,
)
ENV_TAG_RE = re.compile(r"\\(begin|end)\{([A-Za-z0-9*]+)\}")
MATH_TEXT_CMD_RE = re.compile(r"\\(?:text|mbox)\{")
ENGLISH_MATH_FUNC_RE = re.compile(
    r"\b(?:where|such\s+that|with|for\s+all|otherwise|if\s+and\s+only\s+if|subject\s+to)\b",
    re.IGNORECASE,
)


def run(*command: str) -> str:
    result = subprocess.run(
        command,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout


def _strip_tex_comments(source: str) -> str:
    # 先に行コメントを落としてからブロックコメントを除去する（% \begin{comment} の誤発火防止）
    no_line = LINE_COMMENT_RE.sub(r"\1", source)
    return VERBATIM_OR_COMMENT_BLOCK_RE.sub("", no_line)


def _iter_braced_args(text: str, cmd_re: re.Pattern[str]) -> list[str]:
    results: list[str] = []
    for match in cmd_re.finditer(text):
        pos = match.end()
        depth = 1
        start = pos
        while pos < len(text) and depth > 0:
            ch = text[pos]
            if ch == "\\" and pos + 1 < len(text):
                pos += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1
        if depth == 0:
            results.append(text[start : pos - 1])
    return results


def _expand_tex_tree(entry: Path, root_dir: Path, visited: set[Path], warnings: list[str]) -> str:
    resolved = entry.resolve()
    if resolved in visited:
        return ""
    visited.add(resolved)
    raw = _strip_tex_comments(resolved.read_text(encoding="utf-8", errors="replace"))

    def _replace_input(match: re.Match[str]) -> str:
        rel = match.group(1).strip()
        candidate = root_dir / rel
        if not candidate.suffix:
            candidate = candidate.with_suffix(".tex")
        resolved_child = candidate.resolve()
        if not resolved_child.is_relative_to(root_dir):
            warnings.append(f"unsafe input path skipped: {rel}")
            return ""
        if not resolved_child.is_file():
            warnings.append(f"missing input file: {rel}")
            return ""
        return _expand_tex_tree(resolved_child, root_dir, visited, warnings)

    return INPUT_CMD_RE.sub(_replace_input, raw)


def inspect_tex_tree(tex_path: Path) -> tuple[list[str], list[str], list[str], list[str]]:
    """TeX ソース群の document 均衡 (致命的)・環境不均衡 (警告)・\\input 異常 (警告)・数式内英語 (警告) を検査する。"""
    resolved = tex_path.resolve()
    if not resolved.is_file():
        raise SystemExit(f"TeX ファイルがありません: {resolved}")
    root_dir = resolved.parent
    input_warnings: list[str] = []
    combined = _expand_tex_tree(resolved, root_dir, set(), input_warnings)

    doc_issues: list[str] = []
    doc_begins = sum(1 for k, e in ENV_TAG_RE.findall(combined) if k == "begin" and e == "document")
    doc_ends = sum(1 for k, e in ENV_TAG_RE.findall(combined) if k == "end" and e == "document")
    if doc_begins != 1 or doc_ends != 1:
        doc_issues.append(f"document count begin={doc_begins} end={doc_ends}")

    # プリアンブルやマクロ定義行（\def\be{\begin{equation}} 等）での意図的な非対称定義を誤検出しないよう除外
    body_for_env = combined
    begin_doc_match = re.search(r"\\begin\{document\}", combined)
    if begin_doc_match:
        body_for_env = combined[begin_doc_match.start() :]
    body_for_env = MACRO_DEF_LINE_RE.sub("", body_for_env)

    env_warnings: list[str] = []
    stack: list[str] = []
    for kind, env in ENV_TAG_RE.findall(body_for_env):
        if kind == "begin":
            stack.append(env)
        else:
            if not stack:
                env_warnings.append(f"unbalanced end{{{env}}}")
            elif stack[-1] != env:
                env_warnings.append(f"unbalanced begin{{{stack[-1]}}} vs end{{{env}}}")
                if env in stack:
                    while stack and stack[-1] != env:
                        stack.pop()
                    if stack:
                        stack.pop()
            else:
                stack.pop()
    for unclosed in stack:
        env_warnings.append(f"unbalanced unclosed begin{{{unclosed}}}")

    math_warnings: list[str] = []
    for snippet in _iter_braced_args(combined, MATH_TEXT_CMD_RE):
        for match in ENGLISH_MATH_FUNC_RE.finditer(snippet):
            math_warnings.append(f"math English '{match.group(0)}' in '{snippet.strip()[:40]}'")

    return doc_issues, env_warnings, input_warnings, math_warnings


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--text-output", type=Path)
    parser.add_argument("--tex", type=Path, help="訳文ルート TeX（\\input を辿って環境均衡・数式内英語を検査）")
    parser.add_argument("--strict-tex", action="store_true", help="--tex の環境不均衡・\\input・数式内英語警告でも終了コード 1 にする")
    args = parser.parse_args()

    if args.strict_tex and not args.tex:
        raise SystemExit("--strict-tex には --tex の指定が必要です")

    pdf = args.pdf.resolve()
    if not pdf.is_file():
        raise SystemExit(f"PDF がありません: {pdf}")

    info = run("pdfinfo", str(pdf))
    pages = re.search(r"^Pages:\s+(\d+)$", info, re.MULTILINE)
    if not pages or int(pages.group(1)) < 1:
        raise SystemExit("PDF のページ数を確認できません")

    text_output = (args.text_output or pdf.with_suffix(".txt")).resolve()
    subprocess.run(["pdftotext", str(pdf), str(text_output)], check=True)
    text = text_output.read_text(encoding="utf-8", errors="replace")
    if len(text.strip()) < 100:
        raise SystemExit("PDF から十分な本文テキストを抽出できません")
    if "\ufffd" in text:
        raise SystemExit("抽出テキストに置換文字 U+FFFD があります")

    failures: list[str] = []
    overfull_count: int | None = None
    if args.log:
        log_path = args.log.resolve()
        if not log_path.is_file():
            raise SystemExit(f"TeX ログがありません: {log_path}")
        log = log_path.read_text(encoding="utf-8", errors="replace")
        failures = [name for name, pattern in FATAL_PATTERNS.items() if pattern.search(log)]
        overfull_count = len(OVERFULL_HBOX_RE.findall(log))

    tex_doc_issues: list[str] = []
    tex_env_warnings: list[str] = []
    tex_input_warnings: list[str] = []
    tex_math_warnings: list[str] = []
    if args.tex:
        tex_doc_issues, tex_env_warnings, tex_input_warnings, tex_math_warnings = inspect_tex_tree(
            args.tex
        )

    print(f"pages={pages.group(1)}")
    print(f"text_chars={len(text)}")
    if overfull_count is not None:
        print(f"overfull_hbox={overfull_count}")
    if args.tex:
        print("tex_doc_issues=" + (", ".join(tex_doc_issues) if tex_doc_issues else "none"))
        print("tex_env_issues=" + (", ".join(tex_env_warnings) if tex_env_warnings else "none"))
        print(f"tex_input_warnings={len(tex_input_warnings)}")
        for warn in tex_input_warnings[:20]:
            print(f"  input_warning: {warn}")
        print(f"tex_math_english_warnings={len(tex_math_warnings)}")
        for warn in tex_math_warnings[:20]:
            print(f"  warning: {warn}")
    strict_failures = args.strict_tex and (
        tex_env_warnings or tex_input_warnings or tex_math_warnings
    )
    if failures or tex_doc_issues or strict_failures:
        if failures:
            print("failures=" + ", ".join(failures))
        sys.exit(1)
    print("fatal_log_issues=none")


if __name__ == "__main__":
    main()
