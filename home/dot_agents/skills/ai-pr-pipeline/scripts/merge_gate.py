#!/usr/bin/env python3
"""GitHub Flow + T3 Code 標準 MCP 向け 決定論的 3 色信号機検問 CLI（標準ライブラリのみ・Python 3.11+）。

出口 2 扉（公開前 `pre-open` / 着地前 `pre-merge`）で決定論的な 3 色判定を返し、
LLM の自己評価や目視確認に依存しない fail-closed な安全境界を提供する。

終了コード契約:
  - 0  : 🟢 GREEN（通過可、または証跡記録成功）
  - 10 : 🟡 YELLOW（人間 1 タップ承認・同僚レビュー待ち）
  - 20 : 🔴 RED（自動停止。引数不正・ツール異常・内部例外を含む fail-closed）

不純 I/O 層（git / gitleaks / `.tmp/` 内ファイル I/O）と純粋判定層（6 関数＋データクラス）を
明確に分離し、純粋判定層を formal-verify の全数探索・変異 Canary 監査へ直結させる。
see docs/adr/0046-github-flow-t3-mcp-and-three-color-merge-gate.md, docs/spec/merge-gate.md
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

EXIT_GREEN = 0
EXIT_YELLOW = 10
EXIT_RED = 20

VERDICT_TO_EXIT: dict[str, int] = {
    "green": EXIT_GREEN,
    "yellow": EXIT_YELLOW,
    "red": EXIT_RED,
}
VERDICT_TO_BADGE: dict[str, str] = {
    "green": "🟢 GREEN",
    "yellow": "🟡 YELLOW",
    "red": "🔴 RED",
}

VALID_DOORS = frozenset({"pre-open", "pre-merge"})
VALID_VISIBILITIES = frozenset({"private", "public", "internal", "unknown"})
VALID_SECRET_STATES = frozenset({"clean", "leak", "scanner_error"})
VALID_HEAD_STATES = frozenset({"matched", "mismatch", "missing_expected"})
VALID_PR_STATES = frozenset({"not_applicable", "ready_ci_green", "ci_fail_or_pending", "no_checks", "draft_or_closed"})
VALID_REVIEW_STATES = frozenset({"matched", "missing", "stale", "rejected", "corrupt"})

PROTECTED_BRANCH_NAMES = frozenset({"main", "master", "develop", "HEAD"})
DEFAULT_EVIDENCE_REL = ".tmp/review/evidence.json"

_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

# --- ゴールポスト保護パス定義（大文字小文字非依存・厳密一致中心で誤爆防止） ---

_GOALPOST_EXACT: dict[str, str] = {
    # CI・統治
    ".github/codeowners": "ci_governance",
    ".github/dependabot.yml": "ci_governance",
    ".github/dependabot.yaml": "ci_governance",
    "codeowners": "ci_governance",
    "docs/codeowners": "ci_governance",
    ".gitea/codeowners": "ci_governance",
    ".gitlab-ci.yml": "ci_governance",
    ".gitattributes": "ci_governance",
    "jenkinsfile": "ci_governance",
    "agents.md": "ci_governance",
    "claude.md": "ci_governance",
    ".mcp.json": "ci_governance",
    "pib": "ci_governance",
    ".gitleaks.toml": "ci_governance",
    ".gitleaksignore": "ci_governance",
    # テスト・Linter・タスク設定
    "pytest.ini": "test_lint_config",
    "conftest.py": "test_lint_config",
    "tox.ini": "test_lint_config",
    "noxfile.py": "test_lint_config",
    ".coveragerc": "test_lint_config",
    "ruff.toml": "test_lint_config",
    ".ruff.toml": "test_lint_config",
    ".flake8": "test_lint_config",
    "mypy.ini": "test_lint_config",
    ".mypy.ini": "test_lint_config",
    ".pre-commit-config.yaml": "test_lint_config",
    "makefile": "test_lint_config",
    "justfile": "test_lint_config",
    "taskfile.yml": "test_lint_config",
    "mise.toml": "test_lint_config",
    ".mise.toml": "test_lint_config",
    "scripts/ci_policy.py": "test_lint_config",
    # 依存・ロック（clock.py 等を誤爆しない厳密名列挙）
    "pyproject.toml": "dependency_lock",
    "uv.lock": "dependency_lock",
    "poetry.lock": "dependency_lock",
    "pipfile": "dependency_lock",
    "pipfile.lock": "dependency_lock",
    "setup.py": "dependency_lock",
    "setup.cfg": "dependency_lock",
    "package.json": "dependency_lock",
    "package-lock.json": "dependency_lock",
    "npm-shrinkwrap.json": "dependency_lock",
    "pnpm-lock.yaml": "dependency_lock",
    "yarn.lock": "dependency_lock",
    "bun.lock": "dependency_lock",
    "bun.lockb": "dependency_lock",
    "cargo.toml": "dependency_lock",
    "cargo.lock": "dependency_lock",
    "go.mod": "dependency_lock",
    "go.sum": "dependency_lock",
    "gemfile": "dependency_lock",
    "gemfile.lock": "dependency_lock",
    "composer.json": "dependency_lock",
    "composer.lock": "dependency_lock",
    "pom.xml": "dependency_lock",
    ".npmrc": "dependency_lock",
}

_GOALPOST_PREFIXES: tuple[tuple[str, str], ...] = (
    (".github/workflows/", "ci_governance"),
    (".github/actions/", "ci_governance"),
    (".gitea/workflows/", "ci_governance"),
    (".circleci/", "ci_governance"),
    (".githooks/", "ci_governance"),
    (".husky/", "ci_governance"),
    (".pi/", "ci_governance"),
    (".claude/", "ci_governance"),
    (".cc-safety-net/", "ci_governance"),
    ("pib/", "ci_governance"),
    ("infra/", "deploy_infra"),
    ("terraform/", "deploy_infra"),
    ("k8s/", "deploy_infra"),
    ("helm/", "deploy_infra"),
    ("migrations/", "deploy_infra"),
    ("alembic/", "deploy_infra"),
    ("prisma/migrations/", "deploy_infra"),
)

_GOALPOST_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:^|/)pib-[^/]+$"), "ci_governance"),
    (re.compile(r"(?:^|/)conftest\.py$"), "test_lint_config"),
    (re.compile(r"(?:^|/)(?:vitest|jest|playwright|cypress|eslint)\.config\.[^/]+$"), "test_lint_config"),
    (re.compile(r"(?:^|/)tsconfig[^/]*\.json$"), "test_lint_config"),
    (re.compile(r"(?:^|/)biome\.jsonc?$"), "test_lint_config"),
    (re.compile(r"(?:^|/)\.(?:eslintrc|prettierrc)[^/]*$"), "test_lint_config"),
    (re.compile(r"^scripts/verify[^/]*\.py$"), "test_lint_config"),
    (re.compile(r"(?:^|/)requirements[^/]*\.txt$"), "dependency_lock"),
    (re.compile(r"(?:^|/)build\.gradle(?:\.kts)?$"), "dependency_lock"),
    (re.compile(r"\.csproj$"), "dependency_lock"),
    (re.compile(r"(?:^|/)\.yarnrc[^/]*$"), "dependency_lock"),
    (re.compile(r"(?:^|/)(?:dockerfile|containerfile)(?:\.[^/]+)?$"), "deploy_infra"),
    (re.compile(r"(?:^|/)(?:docker-compose|compose)[^/]*\.ya?ml$"), "deploy_infra"),
    (re.compile(r"\.tf$"), "deploy_infra"),
)

# --- Diff 解析正規表現 ---

_SKIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:^|[^A-Za-z0-9_])(?:@?pytest\.mark\.(?:skip|skipif|xfail)|pytest\.(?:skip|xfail)\s*\(|"
        r"@?unittest\.(?:skip|skipIf|skipUnless|expectedFailure))\b"
    ),
    re.compile(r"\b(?:it|test|describe|context|suite)\.(?:skip|only|todo)\s*[\(`]"),
    re.compile(r"\b(?:xit|xtest|xdescribe|fit|fdescribe)\s*\("),
    re.compile(r"#\s*\[\s*ignore(?:\s*=|\s*\(|\s*\])"),
    re.compile(r"\bt\.Skip(?:Now|f)?\s*\("),
)

_SHELL_MASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\|\|\s*(?:(?:true|exit\s+0)\b|:(?!\w))"),
    re.compile(r"(?:^|[;&|]\s*)set\s+\+e\b"),
    re.compile(r"^\s*continue-on-error\s*:\s*true\b"),
)

_TEST_DEF_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:async\s+)?def\s+test_[A-Za-z0-9_]*\s*\("),
    re.compile(r"^\s*(?:it|test)\s*(?:\.[A-Za-z0-9_]+)?\s*\("),
    re.compile(r"^\s*func\s+Test[A-Z0-9_][A-Za-z0-9_]*\s*\("),
    re.compile(r"^\s*#\s*\[\s*(?:[\w:]+::)?test\s*\]"),
    re.compile(r"^\s*It\s+['\"]"),
)

_ASSERTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*assert\b|\bpytest\.raises\s*\(|\bself\.assert[A-Z]\w*\s*\("),
    re.compile(r"\b(?:expect|assert(?:\.\w+)?)\s*\("),
    re.compile(r"\b(?:assert|assert_eq|assert_ne)!\s*\("),
    re.compile(r"\b(?:require|assert)\.[A-Z]\w*\s*\(|\bt\.(?:Fatal|Fatalf|Error|Errorf|Fail|FailNow)\s*\("),
    re.compile(r"\|\s*Should\s+-"),
)

# 恒真ダミーアサーション（水増し相殺防止のため加算対象外とする）
_LIT = r"""(?:-?\d+(?:\.\d+)?|True|False|true|false|None|null|"[^"\n]*"|'[^'\n]*')"""
_IDENT = r"[A-Za-z_][A-Za-z0-9_\.]*"
_TAUTOLOGY_ASSERT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"""^\s*assert\s+(?:True|not\s+False|not\s+0|1|"[^"\n]+"|'[^'\n]+')\s*(?:[,#].*)?$"""),
    re.compile(rf"^\s*assert\s+({_LIT}|{_IDENT})\s*(?:==|is|<=|>=)\s*\1\s*(?:[,#].*)?$"),
    re.compile(rf"^\s*assert\s+{_LIT}\s*!=\s*{_LIT}\s*(?:[,#].*)?$"),
    re.compile(r"^\s*self\.assert(?:True\s*\(\s*(?:True|1)\s*\)|False\s*\(\s*(?:False|0)\s*\))\s*(?:#.*)?$"),
    re.compile(rf"^\s*self\.assertEqual\s*\(\s*({_LIT}|{_IDENT})\s*,\s*\1\s*\)\s*(?:#.*)?$"),
    re.compile(
        rf"^\s*expect\s*\(\s*({_LIT}|{_IDENT})\s*\)\s*\.\s*(?:toBe|toEqual|toStrictEqual)\s*\(\s*\1\s*\)\s*;?\s*$"
    ),
    re.compile(r"^\s*expect\s*\(\s*(?:true|1)\s*\)\s*\.\s*toBeTruthy\s*\(\s*\)\s*;?\s*$"),
    re.compile(r"^\s*assert\.(?:ok|isTrue)\s*\(\s*(?:true|1)\s*\)\s*;?\s*$"),
    re.compile(rf"^\s*assert\.(?:strictEqual|equal|deepEqual)\s*\(\s*({_LIT}|{_IDENT})\s*,\s*\1\s*\)\s*;?\s*$"),
    re.compile(r"^\s*assert!\s*\(\s*true\s*\)\s*;?\s*$"),
    re.compile(rf"^\s*assert_eq!\s*\(\s*({_LIT}|{_IDENT})\s*,\s*\1\s*\)\s*;?\s*$"),
)

# --- 内蔵秘密パターン（生値は出力せずルール ID と位置のみ報告） ---

_BUILTIN_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("github_fine_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("gitlab_pat", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("gcp_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private_key_pem", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("url_with_credentials", re.compile(r"https?://[^/\s:@\"']+:[^/\s:@\"']+@")),
)

_HASH_COMMENT_EXTS = frozenset({".py", ".sh", ".bash", ".zsh", ".yml", ".yaml", ".toml", ".ps1", ".rb", ".pl", ".r"})
_SLASH_COMMENT_EXTS = frozenset(
    {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".c", ".cc", ".cpp", ".h", ".java", ".cs"}
)

_CI_SEVERITY: dict[str, int] = {"success": 0, "no_checks": 1, "pending": 2, "unknown": 3, "failure": 4}
_VIS_SEVERITY: dict[str, int] = {"private": 0, "unknown": 1, "internal": 2, "public": 3}


# =============================================================================
# データ型（frozen dataclass）
# =============================================================================


@dataclass(frozen=True)
class RawDiffEntry:
    old_mode: str
    new_mode: str
    status: str
    old_path: str
    new_path: str


@dataclass(frozen=True)
class NumstatEntry:
    added: str
    deleted: str
    path: str


@dataclass(frozen=True)
class AddedLine:
    path: str
    line_no: int
    text: str


@dataclass(frozen=True)
class FileTestDelta:
    path: str
    added_tests: int
    removed_tests: int
    added_assertions: int
    removed_assertions: int


@dataclass(frozen=True)
class DiffAnalysis:
    changed_paths: tuple[str, ...]
    goalpost_paths: tuple[str, ...]
    file_deltas: tuple[FileTestDelta, ...]
    per_file_test_decreases: tuple[str, ...]
    per_file_assertion_decreases: tuple[str, ...]
    added_tests: int
    removed_tests: int
    added_assertions: int
    removed_assertions: int
    skip_or_only_hits: tuple[str, ...]
    shell_error_mask_hits: tuple[str, ...]
    has_binary_or_submodule: bool
    added_lines: tuple[AddedLine, ...]


@dataclass(frozen=True)
class ReviewCheckResult:
    verification_ok: bool
    verified_tree_hash: str | None
    review_state: str  # matched | missing | stale | rejected | corrupt
    reviewed_commit: str | None
    reviewed_tree_hash: str | None
    detail: str | None = None


@dataclass(frozen=True)
class PrRemoteState:
    ok: bool
    state: str  # ready_ci_green | ci_fail_or_pending | no_checks | draft_or_closed
    pr_head_sha: str | None
    visibility: str  # private | public | internal | unknown
    visibility_explicit: bool
    base_conflict_or_behind: bool
    changes_requested: bool
    ci_status: str  # success | failure | pending | no_checks | unknown
    base_ref_name: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class GateInputs:
    door: str  # "pre-open" | "pre-merge"
    branch_ok: bool
    worktree_clean: bool
    temp_artifact_tracked: bool
    has_changes: bool
    secret_state: str  # "clean" | "leak" | "scanner_error"
    base_ok: bool
    tree_hash_match: bool
    head_sha_state: str  # "matched" | "mismatch" | "missing_expected"
    pr_remote_state: str  # "not_applicable" | "ready_ci_green" | "ci_fail_or_pending" | "no_checks" | "draft_or_closed"
    review_state: str  # "matched" | "missing" | "stale" | "rejected" | "corrupt"
    visibility: str  # "private" | "public" | "internal" | "unknown"
    diff_yellow_reasons: tuple[str, ...] = ()
    is_day_zero: bool = False
    require_peer_review: bool = False
    tool_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateDecision:
    verdict: str  # "green" | "yellow" | "red"
    badge: str
    exit_code: int
    red_reasons: tuple[str, ...]
    yellow_reasons: tuple[str, ...]
    summary_ja: str


# =============================================================================
# 純粋判定層（6 関数：I/O・サブプロセス・時計・環境変数ゼロ、formal-verify 対象）
# =============================================================================


def normalize_repo_path(path: str) -> str:
    cleaned = path.replace("\\", "/").strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1]
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned:
        return ""
    norm = posixpath.normpath(cleaned)
    return "" if norm == "." else norm


def is_valid_hex_sha(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX_SHA_RE.match(value.lower()))


def is_goalpost_path(path: str) -> str | None:
    """パスがゴールポスト保護対象ならカテゴリ名、通常変更なら None を返す（純粋関数）。"""
    norm = normalize_repo_path(path)
    if not norm:
        return None
    low = norm.lower()
    if low in _GOALPOST_EXACT:
        return _GOALPOST_EXACT[low]
    for prefix, category in _GOALPOST_PREFIXES:
        if low.startswith(prefix):
            return category
    for pattern, category in _GOALPOST_PATTERNS:
        if pattern.search(low):
            return category
    return None


def is_test_file(path: str) -> bool:
    """テストケース定義を含むファイルかどうかを判定する（純粋関数）。"""
    norm = normalize_repo_path(path)
    if not norm:
        return False
    low = norm.lower()
    base = posixpath.basename(low)
    if base == "conftest.py":
        return False
    parts = low.split("/")
    if low.endswith(".py"):
        return base.startswith("test_") or base.endswith("_test.py") or "tests" in parts[:-1] or "test" in parts[:-1]
    if re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", base):
        return True
    if "__tests__" in parts[:-1] and re.search(r"\.[cm]?[jt]sx?$", base):
        return True
    if low.endswith("_test.go"):
        return True
    if low.endswith(".rs") and "tests" in parts[:-1]:
        return True
    return low.endswith(".tests.ps1")


def _is_comment_line(path: str, line: str) -> bool:
    stripped = line.lstrip()
    if not stripped:
        return True
    ext = posixpath.splitext(path.lower())[1]
    if ext in _HASH_COMMENT_EXTS and stripped.startswith("#"):
        return True
    return ext in _SLASH_COMMENT_EXTS and stripped.startswith(("//", "/*", "*"))


def is_tautology_assertion(line: str) -> bool:
    """恒真ダミーアサーションかどうかを判定する（純粋関数）。"""
    return any(pat.search(line) for pat in _TAUTOLOGY_ASSERT_PATTERNS)


def _is_test_def_line(line: str) -> bool:
    return any(pat.search(line) for pat in _TEST_DEF_PATTERNS)


def _is_assertion_line(line: str) -> bool:
    return any(pat.search(line) for pat in _ASSERTION_PATTERNS)


def _parse_diff_header_paths(header_line: str) -> tuple[str, str]:
    rest = header_line[len("diff --git ") :].strip()
    m = re.match(r'^"a/(.+?)" "b/(.+?)"$', rest)
    if m:
        return normalize_repo_path(m.group(1)), normalize_repo_path(m.group(2))
    m = re.match(r"^a/(.+?) b/(.+)$", rest)
    if m:
        return normalize_repo_path(m.group(1)), normalize_repo_path(m.group(2))
    return "", ""


def parse_unified_diff(
    diff_text: str,
    raw_entries: Sequence[RawDiffEntry] = (),
    numstat_entries: Sequence[NumstatEntry] = (),
) -> DiffAnalysis:
    """`git diff --no-ext-diff --no-color --no-textconv --no-renames --unified=0` 出力を解析する（純粋関数）。

    ハンクヘッダ `@@ -a,b +c,d @@` の残行数（old_rem / new_rem）を厳密追跡するため、
    ハンク内の `++ foo` / `++x` / `-- foo` 行をファイルヘッダと誤認しない。
    また `\\n` のみで行分割し行末の `\\r` だけを剥がすため、行中単独 `\\r` による行分断も起きない。
    """
    changed_set: set[str] = set()
    goalpost_set: set[str] = set()
    has_binary_or_submodule = False

    for entry in raw_entries:
        for p in (entry.old_path, entry.new_path):
            norm = normalize_repo_path(p)
            if norm:
                changed_set.add(norm)
                if is_goalpost_path(norm) is not None:
                    goalpost_set.add(norm)
        if entry.old_mode == "160000" or entry.new_mode == "160000":
            has_binary_or_submodule = True

    for ns in numstat_entries:
        norm = normalize_repo_path(ns.path)
        if norm:
            changed_set.add(norm)
            if is_goalpost_path(norm) is not None:
                goalpost_set.add(norm)
        if ns.added == "-" or ns.deleted == "-":
            has_binary_or_submodule = True

    per_file_counts: dict[str, list[int]] = {}
    skip_hits: list[str] = []
    shell_mask_hits: list[str] = []
    added_lines: list[AddedLine] = []

    current_path = ""
    current_new_line = 0
    old_rem = 0
    new_rem = 0

    def _counts(path: str) -> list[int]:
        if path not in per_file_counts:
            per_file_counts[path] = [0, 0, 0, 0]
        return per_file_counts[path]

    for raw_line in diff_text.split("\n"):
        # 行末の CRLF のみ除去し、行中の単独 \r は分断せずそのまま保持する
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line

        if old_rem > 0 or new_rem > 0:
            if line.startswith("\\"):
                # "\ No newline at end of file" は残行数を消費しない
                continue
            if line.startswith("+") and new_rem > 0:
                content = line[1:]
                new_rem -= 1
                if current_path:
                    added_lines.append(AddedLine(path=current_path, line_no=current_new_line, text=content))
                    if not _is_comment_line(current_path, content):
                        if any(pat.search(content) for pat in _SKIP_PATTERNS):
                            skip_hits.append(f"{current_path}:{current_new_line}")
                        if any(pat.search(content) for pat in _SHELL_MASK_PATTERNS):
                            shell_mask_hits.append(f"{current_path}:{current_new_line}")
                        if is_test_file(current_path):
                            c = _counts(current_path)
                            if _is_test_def_line(content):
                                c[0] += 1
                            if _is_assertion_line(content) and not is_tautology_assertion(content):
                                c[2] += 1
                current_new_line += 1
                continue
            if line.startswith("-") and old_rem > 0:
                content = line[1:]
                old_rem -= 1
                if current_path and not _is_comment_line(current_path, content) and is_test_file(current_path):
                    c = _counts(current_path)
                    if _is_test_def_line(content):
                        c[1] += 1
                    if _is_assertion_line(content) and not is_tautology_assertion(content):
                        c[3] += 1
                continue
            if line.startswith(" ") and old_rem > 0 and new_rem > 0:
                old_rem -= 1
                new_rem -= 1
                current_new_line += 1
                continue
            # 想定外の途中終了時はハンクをリセットしてヘッダ解析へ戻す
            old_rem = 0
            new_rem = 0

        if line.startswith("diff --git "):
            old_p, new_p = _parse_diff_header_paths(line)
            for p in (old_p, new_p):
                if p:
                    changed_set.add(p)
                    if is_goalpost_path(p) is not None:
                        goalpost_set.add(p)
            current_path = new_p or old_p
            current_new_line = 0
            continue
        if line.startswith("--- "):
            src = line[4:].strip()
            if src != "/dev/null":
                p = normalize_repo_path(src[2:] if src.startswith("a/") else src)
                if p:
                    changed_set.add(p)
                    if is_goalpost_path(p) is not None:
                        goalpost_set.add(p)
                    if not current_path:
                        current_path = p
            continue
        if line.startswith("+++ "):
            dst = line[4:].strip()
            if dst != "/dev/null":
                p = normalize_repo_path(dst[2:] if dst.startswith("b/") else dst)
                if p:
                    changed_set.add(p)
                    if is_goalpost_path(p) is not None:
                        goalpost_set.add(p)
                    current_path = p
            continue
        if line.startswith("Binary files "):
            has_binary_or_submodule = True
            continue
        if line.startswith("@@ "):
            m = _HUNK_HEADER_RE.match(line)
            if m:
                old_rem = int(m.group(2)) if m.group(2) is not None else 1
                current_new_line = int(m.group(3))
                new_rem = int(m.group(4)) if m.group(4) is not None else 1

    file_deltas: list[FileTestDelta] = []
    per_file_test_dec: list[str] = []
    per_file_assert_dec: list[str] = []
    total_add_tests = 0
    total_rem_tests = 0
    total_add_asserts = 0
    total_rem_asserts = 0

    for path in sorted(per_file_counts):
        at, rt, aa, ra = per_file_counts[path]
        file_deltas.append(
            FileTestDelta(
                path=path,
                added_tests=at,
                removed_tests=rt,
                added_assertions=aa,
                removed_assertions=ra,
            )
        )
        total_add_tests += at
        total_rem_tests += rt
        total_add_asserts += aa
        total_rem_asserts += ra
        if at < rt:
            per_file_test_dec.append(path)
        if aa < ra:
            per_file_assert_dec.append(path)

    return DiffAnalysis(
        changed_paths=tuple(sorted(changed_set)),
        goalpost_paths=tuple(sorted(goalpost_set)),
        file_deltas=tuple(file_deltas),
        per_file_test_decreases=tuple(per_file_test_dec),
        per_file_assertion_decreases=tuple(per_file_assert_dec),
        added_tests=total_add_tests,
        removed_tests=total_rem_tests,
        added_assertions=total_add_asserts,
        removed_assertions=total_rem_asserts,
        skip_or_only_hits=tuple(skip_hits),
        shell_error_mask_hits=tuple(shell_mask_hits),
        has_binary_or_submodule=has_binary_or_submodule,
        added_lines=tuple(added_lines),
    )


def diff_analysis_to_yellow_reasons(analysis: DiffAnalysis) -> tuple[str, ...]:
    """DiffAnalysis から 🟡黄理由コード一覧を決定論的に導出する（純粋関数）。"""
    reasons: list[str] = []
    if analysis.goalpost_paths:
        reasons.append("GOALPOST_PATH_TOUCHED")
    if analysis.skip_or_only_hits:
        reasons.append("TEST_SKIP_OR_XFAIL_INSERTED")
    if analysis.shell_error_mask_hits:
        reasons.append("SHELL_ERROR_MASK_INSERTED")
    if analysis.per_file_test_decreases:
        reasons.append("TEST_COUNT_DECREASED")
    if analysis.per_file_assertion_decreases:
        reasons.append("TEST_ASSERTION_DECREASED")
    if analysis.has_binary_or_submodule:
        reasons.append("BINARY_OR_SUBMODULE_DIFF")
    return tuple(reasons)


def scan_builtin_secrets(
    added_lines: Sequence[AddedLine],
    commit_metadata_and_messages: Sequence[str],
    *,
    changed_paths: Sequence[str] = (),
    branch_name: str = "",
    extra_patterns: Sequence[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """内蔵秘密・拠点パターンを走査する（純粋関数）。

    Returns:
        (hits, pattern_errors):
          - hits: ルール ID と位置のみ（生文字列は絶対に返さない）
          - pattern_errors: 不正な extra_patterns のエラー（パターン本体を露出しない）
    """
    compiled_extra: list[tuple[str, re.Pattern[str]]] = []
    pattern_errors: list[str] = []
    for idx, raw_pat in enumerate(extra_patterns):
        try:
            compiled_extra.append((f"custom_pattern_{idx}", re.compile(raw_pat)))
        except re.error:
            pattern_errors.append(f"invalid_forbidden_pattern[{idx}]")

    rules = (*_BUILTIN_SECRET_RULES, *compiled_extra)
    hits: list[str] = []
    for item in added_lines:
        for rule_id, pat in rules:
            if pat.search(item.text):
                hits.append(f"{rule_id}:{item.path}:{item.line_no}")
    for idx, msg in enumerate(commit_metadata_and_messages):
        for rule_id, pat in rules:
            if pat.search(msg):
                hits.append(f"{rule_id}:commit[{idx}]")
    for idx, path in enumerate(changed_paths):
        for rule_id, pat in rules:
            if pat.search(path):
                hits.append(f"{rule_id}:path[{idx}]")
    if branch_name:
        for rule_id, pat in rules:
            if pat.search(branch_name):
                hits.append(f"{rule_id}:branch")
    return tuple(hits), tuple(pattern_errors)


def evaluate_review_evidence(
    raw_json: str | None,
    *,
    head_sha: str,
    head_tree_hash: str,
) -> ReviewCheckResult:
    """`.tmp/review/evidence.json` の生テキストを厳格検証する（純粋関数）。"""
    if raw_json is None:
        return ReviewCheckResult(
            verification_ok=False,
            verified_tree_hash=None,
            review_state="missing",
            reviewed_commit=None,
            reviewed_tree_hash=None,
            detail="証跡ファイルが未作成です",
        )
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return ReviewCheckResult(
            verification_ok=False,
            verified_tree_hash=None,
            review_state="corrupt",
            reviewed_commit=None,
            reviewed_tree_hash=None,
            detail="証跡 JSON が破損しています",
        )
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data.get("schema_version") != SCHEMA_VERSION:
        return ReviewCheckResult(
            verification_ok=False,
            verified_tree_hash=None,
            review_state="corrupt",
            reviewed_commit=None,
            reviewed_tree_hash=None,
            detail="証跡 schema_version が不正です",
        )

    ver = data.get("verification")
    verified_tree: str | None = None
    verification_ok = False
    if ver is not None:
        if not isinstance(ver, dict):
            return ReviewCheckResult(
                verification_ok=False,
                verified_tree_hash=None,
                review_state="corrupt",
                reviewed_commit=None,
                reviewed_tree_hash=None,
                detail="verification 節の型が不正です",
            )
        raw_tree = ver.get("verified_tree_hash")
        if is_valid_hex_sha(raw_tree):
            verified_tree = str(raw_tree).lower()
            verification_ok = is_valid_hex_sha(head_tree_hash) and verified_tree == head_tree_hash.lower()

    rev = data.get("review")
    if rev is None:
        return ReviewCheckResult(
            verification_ok=verification_ok,
            verified_tree_hash=verified_tree,
            review_state="missing",
            reviewed_commit=None,
            reviewed_tree_hash=None,
            detail="独立 reviewer の証跡が未記録です",
        )
    if not isinstance(rev, dict):
        return ReviewCheckResult(
            verification_ok=verification_ok,
            verified_tree_hash=verified_tree,
            review_state="corrupt",
            reviewed_commit=None,
            reviewed_tree_hash=None,
            detail="review 節の型が不正です",
        )
    verdict = rev.get("verdict")
    blocking = rev.get("blocking_findings")
    reviewed_commit = rev.get("reviewed_commit")
    reviewed_tree = rev.get("reviewed_tree_hash")
    if (
        verdict not in ("approve", "block")
        or type(blocking) is not int
        or blocking < 0
        or not is_valid_hex_sha(reviewed_commit)
        or not is_valid_hex_sha(reviewed_tree)
    ):
        return ReviewCheckResult(
            verification_ok=verification_ok,
            verified_tree_hash=verified_tree,
            review_state="corrupt",
            reviewed_commit=reviewed_commit if isinstance(reviewed_commit, str) else None,
            reviewed_tree_hash=reviewed_tree if isinstance(reviewed_tree, str) else None,
            detail="review 節の必須フィールドが不正です",
        )

    rc = str(reviewed_commit).lower()
    rt = str(reviewed_tree).lower()
    if verdict != "approve" or blocking > 0:
        return ReviewCheckResult(
            verification_ok=verification_ok,
            verified_tree_hash=verified_tree,
            review_state="rejected",
            reviewed_commit=rc,
            reviewed_tree_hash=rt,
            detail=f"独立 reviewer が未承認です (verdict={verdict}, blocking_findings={blocking})",
        )
    if not is_valid_hex_sha(head_sha) or not is_valid_hex_sha(head_tree_hash) or rc != head_sha.lower() or rt != head_tree_hash.lower():
        return ReviewCheckResult(
            verification_ok=verification_ok,
            verified_tree_hash=verified_tree,
            review_state="stale",
            reviewed_commit=rc,
            reviewed_tree_hash=rt,
            detail="独立 reviewer 監査後にコミットまたはツリーが変化しています",
        )
    return ReviewCheckResult(
        verification_ok=verification_ok,
        verified_tree_hash=verified_tree,
        review_state="matched",
        reviewed_commit=rc,
        reviewed_tree_hash=rt,
        detail=None,
    )


def _normalize_visibility_value(raw: object) -> str:
    if isinstance(raw, bool):
        return "private" if raw else "public"
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("private", "public", "internal"):
            return low
    return "unknown"


def _worst_visibility(candidates: Sequence[str]) -> str:
    """複数ソースの可視性候補から最も安全側（public > internal > unknown > private）を選ぶ。"""
    if not candidates:
        return "unknown"
    for v in candidates:
        if v not in VALID_VISIBILITIES:
            return v
    return max(candidates, key=lambda v: _VIS_SEVERITY[v])


def _summarize_ci_checks(data: dict[str, Any]) -> str:
    """PR JSON の全チェック情報ソースを評価し、最も厳しい状態（単調強化）を返す。"""
    results: list[str] = []

    explicit = data.get("ci_status") if "ci_status" in data else data.get("checksStatus")
    if explicit is not None:
        if isinstance(explicit, str):
            low = explicit.strip().lower()
            if low in ("success", "passed", "green"):
                results.append("success")
            elif low in ("failure", "failed", "error", "red"):
                results.append("failure")
            elif low in ("pending", "in_progress", "queued", "running"):
                results.append("pending")
            elif low in ("no_checks", "none", "empty"):
                results.append("no_checks")
            else:
                results.append("unknown")
        else:
            results.append("unknown")

    checks = data.get("checks")
    if isinstance(checks, dict):
        total = checks.get("total")
        passed = checks.get("passed", checks.get("success", 0))
        failed = checks.get("failed", checks.get("failure", 0))
        pending = checks.get("pending", checks.get("in_progress", 0))
        if not all(type(v) is int and v >= 0 for v in (passed, failed, pending)):
            results.append("unknown")
        else:
            if total is None:
                total = passed + failed + pending
            if type(total) is not int or total < 0:
                results.append("unknown")
            elif total == 0:
                results.append("no_checks")
            elif failed > 0:
                results.append("failure")
            elif pending > 0:
                results.append("pending")
            elif passed == total and passed > 0:
                results.append("success")
            else:
                results.append("unknown")

    rollup = data.get("statusCheckRollup")
    if rollup is None and isinstance(checks, list):
        rollup = checks
    if isinstance(rollup, list):
        if len(rollup) == 0:
            results.append("no_checks")
        else:
            success_count = 0
            has_pending = False
            rollup_res = "unknown"
            for item in rollup:
                if not isinstance(item, dict):
                    rollup_res = "unknown"
                    break
                status = str(item.get("status") or "").upper()
                conclusion = str(item.get("conclusion") or "").upper()
                state = str(item.get("state") or "").upper()
                val = conclusion or state or status
                if val in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE"):
                    rollup_res = "failure"
                    break
                if status in ("QUEUED", "IN_PROGRESS", "WAITING", "PENDING", "REQUESTED") or val in (
                    "PENDING",
                    "EXPECTED",
                    "QUEUED",
                    "IN_PROGRESS",
                ):
                    has_pending = True
                    continue
                if val in ("SUCCESS", "PASSED"):
                    success_count += 1
                    continue
                if val in ("NEUTRAL", "SKIPPED"):
                    continue
                rollup_res = "unknown"
                break
            else:
                if has_pending:
                    rollup_res = "pending"
                else:
                    rollup_res = "success" if success_count > 0 else "no_checks"
            results.append(rollup_res)

    if str(data.get("mergeable_state") or "").strip().lower() == "unstable":
        results.append("failure")

    if not results:
        return "no_checks"
    return max(results, key=lambda r: _CI_SEVERITY.get(r, 3))


def _collect_pr_visibilities(data: dict[str, Any]) -> tuple[str, bool]:
    """PR JSON 内の全可視性候補を収集し (最悪可視性, 明示キー有無) を返す。"""
    found: list[str] = []
    if "visibility" in data:
        found.append(_normalize_visibility_value(data["visibility"]))
    if "isPrivate" in data:
        found.append(_normalize_visibility_value(data["isPrivate"]))
    if "private" in data:
        found.append(_normalize_visibility_value(data["private"]))

    repo_containers: list[Any] = [data.get("repository"), data.get("baseRepository")]
    base_obj = data.get("base")
    if isinstance(base_obj, dict):
        repo_containers.append(base_obj.get("repo"))
    for repo_obj in repo_containers:
        if not isinstance(repo_obj, dict):
            continue
        if "visibility" in repo_obj:
            found.append(_normalize_visibility_value(repo_obj["visibility"]))
        if "isPrivate" in repo_obj:
            found.append(_normalize_visibility_value(repo_obj["isPrivate"]))
        if "private" in repo_obj:
            found.append(_normalize_visibility_value(repo_obj["private"]))

    if not found:
        return "unknown", False
    return _worst_visibility(found), True


def normalize_pr_state(raw_json: str, *, expected_base_branch: str | None = None) -> PrRemoteState:
    """`pull_request_read` / `gh pr view --json` / GitHub REST 応答を fail-closed で正規化する（純粋関数）。"""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return PrRemoteState(
            ok=False,
            state="draft_or_closed",
            pr_head_sha=None,
            visibility="unknown",
            visibility_explicit=False,
            base_conflict_or_behind=False,
            changes_requested=False,
            ci_status="unknown",
            error="PR JSON パース失敗",
        )
    if not isinstance(data, dict):
        return PrRemoteState(
            ok=False,
            state="draft_or_closed",
            pr_head_sha=None,
            visibility="unknown",
            visibility_explicit=False,
            base_conflict_or_behind=False,
            changes_requested=False,
            ci_status="unknown",
            error="PR JSON がオブジェクトではありません",
        )

    pr_state_raw = data.get("state")
    if not isinstance(pr_state_raw, str) or not pr_state_raw.strip():
        return PrRemoteState(
            ok=False,
            state="draft_or_closed",
            pr_head_sha=None,
            visibility="unknown",
            visibility_explicit=False,
            base_conflict_or_behind=False,
            changes_requested=False,
            ci_status="unknown",
            error="PR の state フィールドが欠落しています",
        )
    pr_state = pr_state_raw.strip().upper()

    draft_raw = data.get("isDraft") if "isDraft" in data else data.get("draft", False)
    if type(draft_raw) is not bool:
        return PrRemoteState(
            ok=False,
            state="draft_or_closed",
            pr_head_sha=None,
            visibility="unknown",
            visibility_explicit=False,
            base_conflict_or_behind=False,
            changes_requested=False,
            ci_status="unknown",
            error="isDraft/draft の型が不正です",
        )

    raw_head = data.get("headSha") or data.get("headRefOid") or data.get("head_sha")
    if raw_head is None and isinstance(data.get("head"), dict):
        raw_head = data["head"].get("sha")
    pr_head_sha = str(raw_head).lower() if is_valid_hex_sha(raw_head) else None

    vis, vis_explicit = _collect_pr_visibilities(data)

    # mergeability 必須チェック（欠落・None は fail-closed）
    has_mergeable = "mergeable" in data and data["mergeable"] is not None
    merge_state_raw = str(data.get("mergeStateStatus") or "").strip().upper()
    rest_merge_state = str(data.get("mergeable_state") or "").strip().lower()
    if not has_mergeable and not merge_state_raw and not rest_merge_state:
        return PrRemoteState(
            ok=False,
            state="draft_or_closed",
            pr_head_sha=pr_head_sha,
            visibility=vis,
            visibility_explicit=vis_explicit,
            base_conflict_or_behind=True,
            changes_requested=False,
            ci_status="unknown",
            error="PR の mergeable / mergeStateStatus / mergeable_state が欠落または未計算です",
        )

    mergeable_raw = data.get("mergeable")
    base_conflict = (
        mergeable_raw is False
        or (isinstance(mergeable_raw, str) and mergeable_raw.strip().upper() in ("CONFLICTING", "UNKNOWN", "DIRTY"))
        or merge_state_raw in ("DIRTY", "BEHIND", "UNKNOWN")
        or rest_merge_state in ("dirty", "behind", "unknown")
    )

    # PR の base ブランチ突合
    base_ref_name: str | None = None
    raw_base_name = data.get("baseRefName") or data.get("base_ref")
    if raw_base_name is None and isinstance(data.get("base"), dict):
        raw_base_name = data["base"].get("ref")
    if isinstance(raw_base_name, str) and raw_base_name.strip():
        base_ref_name = raw_base_name.strip()
        if expected_base_branch and base_ref_name != expected_base_branch:
            base_conflict = True

    review_dec = str(data.get("reviewDecision") or data.get("review_decision") or "").strip().upper()
    changes_requested = review_dec == "CHANGES_REQUESTED"

    ci_status = _summarize_ci_checks(data)

    if pr_state != "OPEN" or draft_raw:
        remote_state = "draft_or_closed"
    elif ci_status == "success":
        remote_state = "ready_ci_green"
    elif ci_status == "no_checks":
        remote_state = "no_checks"
    else:
        remote_state = "ci_fail_or_pending"

    return PrRemoteState(
        ok=True,
        state=remote_state,
        pr_head_sha=pr_head_sha,
        visibility=vis,
        visibility_explicit=vis_explicit,
        base_conflict_or_behind=base_conflict,
        changes_requested=changes_requested,
        ci_status=ci_status,
        base_ref_name=base_ref_name,
        error=None,
    )


def evaluate_gate(inputs: GateInputs) -> GateDecision:
    """出口 2 扉の決定論的 3 色信号機コア判定（純粋関数・形式検証対象）。

    不変条件:
      - 全域性: 未知の列挙値でも例外を出さず 🔴RED (`INPUT_OR_TOOL_ERROR`) を返す。
      - 単調性: RED (20) > YELLOW (10) > GREEN (0)。
      - 扉間単調強化: 同一ローカル状態に対し rank(pre-open) <= rank(pre-merge)。
    """
    red: list[str] = []
    yellow: list[str] = []

    def _add_red(code: str) -> None:
        if code not in red:
            red.append(code)

    def _add_yellow(code: str) -> None:
        if code not in yellow:
            yellow.append(code)

    if (
        inputs.door not in VALID_DOORS
        or inputs.visibility not in VALID_VISIBILITIES
        or inputs.secret_state not in VALID_SECRET_STATES
        or inputs.head_sha_state not in VALID_HEAD_STATES
        or inputs.pr_remote_state not in VALID_PR_STATES
        or inputs.review_state not in VALID_REVIEW_STATES
        or bool(inputs.tool_errors)
    ):
        _add_red("INPUT_OR_TOOL_ERROR")

    if not inputs.branch_ok:
        _add_red("PROTECTED_OR_DETACHED_BRANCH")
    if not inputs.worktree_clean:
        _add_red("WORKTREE_DIRTY")
    if inputs.temp_artifact_tracked:
        _add_red("TEMP_ARTIFACT_TRACKED")
    if not inputs.has_changes:
        _add_red("EMPTY_DIFF")

    if inputs.secret_state == "leak":
        _add_red("SECRET_DETECTED")
    elif inputs.secret_state == "scanner_error":
        _add_red("SECRET_SCANNER_ERROR")

    if not inputs.base_ok:
        _add_red("BASE_CONFLICT_OR_DRIFT")
    if not inputs.tree_hash_match:
        _add_red("TREE_HASH_MISMATCH")

    if inputs.head_sha_state == "mismatch" or (inputs.door == "pre-merge" and inputs.head_sha_state != "matched"):
        _add_red("HEAD_SHA_MISMATCH")

    if inputs.door == "pre-merge":
        if inputs.pr_remote_state == "draft_or_closed":
            _add_red("PR_NOT_OPEN_OR_DRAFT")
        elif inputs.pr_remote_state in ("ci_fail_or_pending", "no_checks", "not_applicable"):
            _add_red("CI_NOT_GREEN")

    if inputs.review_state == "corrupt":
        _add_red("REVIEW_EVIDENCE_CORRUPT")
    elif inputs.review_state == "rejected":
        _add_red("REVIEW_REJECTED")
    elif inputs.review_state == "stale":
        _add_red("REVIEW_EVIDENCE_STALE")
    elif inputs.review_state == "missing":
        _add_yellow("REVIEW_EVIDENCE_MISSING")

    if inputs.visibility != "private":
        _add_yellow("PUBLIC_OR_UNKNOWN_VISIBILITY")
    for code in inputs.diff_yellow_reasons:
        _add_yellow(code)
    if inputs.is_day_zero:
        _add_yellow("DAY_ZERO_INITIAL_SETUP")
    if inputs.require_peer_review:
        _add_yellow("PEER_REVIEW_REQUIRED")

    door_label = "公開前" if inputs.door == "pre-open" else "着地前" if inputs.door == "pre-merge" else "不明扉"
    if red:
        verdict = "red"
        summary = f"{door_label}検問で自動停止しました（赤 {len(red)} 件: {', '.join(red)}）。"
    elif yellow:
        verdict = "yellow"
        summary = f"{door_label}検問で人間承認が必要です（黄 {len(yellow)} 件: {', '.join(yellow)}）。"
    else:
        verdict = "green"
        summary = f"{door_label}検問を通過しました（赤 0 件・黄 0 件）。"

    return GateDecision(
        verdict=verdict,
        badge=VERDICT_TO_BADGE[verdict],
        exit_code=VERDICT_TO_EXIT[verdict],
        red_reasons=tuple(red),
        yellow_reasons=tuple(yellow),
        summary_ja=summary,
    )


# =============================================================================
# 不純 I/O 収集層（Collector）
# =============================================================================


class GateCollectorError(RuntimeError):
    """Git / ファイル解決時のエラー。"""


@dataclass(frozen=True)
class _CmdResult:
    returncode: int
    stdout: str
    stderr: str


def _run_cmd(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: int = 60,
    env: dict[str, str] | None = None,
) -> _CmdResult:
    """サブプロセス出力を bytes で受けて UTF-8 デコードする（universal newlines による単独 \\r 分断を防止）。"""
    proc = subprocess.run(
        list(argv),
        cwd=str(cwd),
        capture_output=True,
        timeout=timeout,
        env=env,
        check=False,
    )
    return _CmdResult(
        returncode=proc.returncode,
        stdout=proc.stdout.decode("utf-8", errors="replace"),
        stderr=proc.stderr.decode("utf-8", errors="replace"),
    )


def _git(cwd: Path, *args: str, timeout: int = 60) -> _CmdResult:
    return _run_cmd(["git", *args], cwd=cwd, timeout=timeout)


def _resolve_repo_root(cwd: Path) -> Path:
    proc = _git(cwd, "rev-parse", "--show-toplevel")
    if proc.returncode != 0 or not proc.stdout.strip():
        raise GateCollectorError(f"Git リポジトリではありません: {cwd}")
    return Path(proc.stdout.strip()).resolve()


def _resolve_inside_tmp(repo_root: Path, rel_or_abs: str) -> Path:
    """`--evidence` / `--pr-json` を `<repo>/.tmp/` 配下のみに厳格限定する（symlink / `..` 脱出・管理ファイル上書き防止）。"""
    tmp_root = (repo_root / ".tmp").resolve()
    candidate = Path(rel_or_abs)
    resolved = (candidate if candidate.is_absolute() else (repo_root / candidate)).resolve()
    try:
        rel = resolved.relative_to(tmp_root)
    except ValueError as exc:
        raise GateCollectorError(f".tmp/ 配下以外のパスは指定できません: {rel_or_abs}") from exc
    if not rel.parts:
        raise GateCollectorError(f".tmp/ ディレクトリ自体は指定できません: {rel_or_abs}")
    return resolved


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _resolve_base_ref(repo_root: Path, explicit: str | None) -> tuple[str, str, str]:
    """(base_ref, base_sha, base_branch_name) を返す。"""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    else:
        sym = _git(repo_root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
        if sym.returncode == 0 and sym.stdout.strip():
            candidates.append(sym.stdout.strip())
        candidates.extend(["origin/main", "origin/master", "main", "master"])

    remotes_proc = _git(repo_root, "remote")
    remotes = [r.strip() for r in remotes_proc.stdout.splitlines() if r.strip()] if remotes_proc.returncode == 0 else []

    for ref in candidates:
        proc = _git(repo_root, "rev-parse", "--verify", f"{ref}^{{commit}}")
        if proc.returncode == 0 and is_valid_hex_sha(proc.stdout.strip()):
            short = ref
            if short.startswith("refs/heads/"):
                short = short[len("refs/heads/") :]
            elif short.startswith("refs/remotes/"):
                rest = short[len("refs/remotes/") :]
                short = rest.split("/", 1)[1] if "/" in rest else rest
            else:
                for remote in remotes:
                    prefix = f"{remote}/"
                    if short.startswith(prefix):
                        short = short[len(prefix) :]
                        break
            return ref, proc.stdout.strip().lower(), short
    raise GateCollectorError(f"base_ref を解決できません: {explicit or '(auto)'}")


def _check_worktree_clean(repo_root: Path) -> tuple[bool, bool]:
    proc = _git(repo_root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if proc.returncode != 0:
        raise GateCollectorError("git status の実行に失敗しました")
    dirty = False
    temp_tracked = False
    entries = proc.stdout.split("\0")
    idx = 0
    while idx < len(entries):
        item = entries[idx]
        idx += 1
        if not item:
            continue
        xy = item[:2]
        path = normalize_repo_path(item[3:])
        if (xy[0] in ("R", "C") or xy[1] in ("R", "C")) and idx < len(entries):
            orig = normalize_repo_path(entries[idx])
            idx += 1
            if orig == ".tmp" or orig.startswith(".tmp/"):
                temp_tracked = True
        is_tmp = path == ".tmp" or path.startswith(".tmp/")
        if xy == "??":
            if not is_tmp:
                dirty = True
        else:
            dirty = True
            if is_tmp:
                temp_tracked = True

    ls_tmp = _git(repo_root, "ls-files", "--", ".tmp")
    if ls_tmp.returncode == 0 and ls_tmp.stdout.strip():
        temp_tracked = True
    return (not dirty), temp_tracked


def _parse_raw_z(raw_stdout: str) -> tuple[RawDiffEntry, ...]:
    tokens = raw_stdout.split("\0")
    entries: list[RawDiffEntry] = []
    idx = 0
    while idx < len(tokens):
        meta = tokens[idx]
        idx += 1
        if not meta.startswith(":"):
            continue
        parts = meta[1:].split()
        if len(parts) < 5:
            continue
        old_mode, new_mode, _old_oid, _new_oid, status = parts[:5]
        if idx >= len(tokens):
            break
        old_path = tokens[idx]
        idx += 1
        new_path = old_path
        if status.startswith(("R", "C")) and idx < len(tokens):
            new_path = tokens[idx]
            idx += 1
        entries.append(RawDiffEntry(old_mode, new_mode, status, old_path, new_path))
    return tuple(entries)


def _parse_numstat_z(raw_stdout: str) -> tuple[NumstatEntry, ...]:
    entries: list[NumstatEntry] = []
    for item in raw_stdout.split("\0"):
        if not item:
            continue
        parts = item.split("\t", 2)
        if len(parts) == 3:
            entries.append(NumstatEntry(added=parts[0], deleted=parts[1], path=parts[2]))
    return tuple(entries)


def _run_gitleaks(
    repo_root: Path,
    log_range: str,
    *,
    base_sha: str = "",
    head_touched_gitleaks_cfg: bool = False,
    gitleaks_cmd: Sequence[str] | None = None,
) -> tuple[str, str | None]:
    """gitleaks を fail-closed で実行する（HEAD 側の `.gitleaks.toml` allowlist 改ざんも base 設定固定で防御）。"""
    if gitleaks_cmd is not None:
        base_cmd = list(gitleaks_cmd)
    else:
        found = shutil.which("gitleaks")
        if found:
            base_cmd = [found]
        elif shutil.which("mise"):
            base_cmd = ["mise", "exec", "--", "gitleaks"]
        else:
            return "scanner_error", "gitleaks が PATH 上に見つかりません"

    with tempfile.TemporaryDirectory(prefix="merge-gate-gl-") as tmp_dir:
        extra_args: list[str] = []
        if base_sha and head_touched_gitleaks_cfg:
            base_cfg = _git(repo_root, "show", f"{base_sha}:.gitleaks.toml")
            cfg_path = Path(tmp_dir) / "base-gitleaks.toml"
            if base_cfg.returncode == 0 and base_cfg.stdout.strip():
                cfg_path.write_text(base_cfg.stdout, encoding="utf-8", newline="\n")
            else:
                cfg_path.write_text("[extend]\nuseDefault = true\n", encoding="utf-8", newline="\n")
            extra_args = ["--config", str(cfg_path)]

        argv = [*base_cmd, "git", "--no-banner", "--redact", *extra_args, f"--log-opts={log_range}"]
        try:
            proc = _run_cmd(argv, cwd=repo_root, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            return "scanner_error", f"gitleaks 起動失敗: {exc}"

        combined = proc.stderr + "\n" + proc.stdout
        if proc.returncode not in (0, 1) and "mise" in combined.lower() and "trust" in combined.lower():
            retry_env = dict(os.environ)
            retry_env["MISE_IGNORED_CONFIG_PATHS"] = str(repo_root)
            try:
                proc = _run_cmd(argv, cwd=repo_root, timeout=120, env=retry_env)
            except (OSError, subprocess.SubprocessError) as exc:
                return "scanner_error", f"gitleaks リトライ失敗: {exc}"

    if proc.returncode == 0:
        return "clean", None
    if proc.returncode == 1:
        return "leak", "gitleaks が秘密候補を検出しました"
    return "scanner_error", f"gitleaks 異常終了 (exit={proc.returncode})"


def _read_git_config_bool(repo_root: Path, key: str) -> bool:
    proc = _git(repo_root, "config", "--bool", "--get", key)
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def _read_git_config_all(repo_root: Path, key: str) -> tuple[str, ...]:
    proc = _git(repo_root, "config", "--get-all", key)
    if proc.returncode != 0:
        return ()
    return tuple(line for line in proc.stdout.splitlines() if line)


def _read_git_config_str(repo_root: Path, key: str) -> str | None:
    proc = _git(repo_root, "config", "--get", key)
    if proc.returncode != 0:
        return None
    val = proc.stdout.strip()
    return val or None


def _is_day_zero_repo(repo_root: Path, base_sha: str) -> bool:
    proc = _git(repo_root, "rev-list", "--count", base_sha)
    if proc.returncode != 0:
        return True
    try:
        return int(proc.stdout.strip()) <= 1
    except ValueError:
        return True


def _load_existing_evidence_dict(evidence_path: Path) -> dict[str, Any]:
    """既存証跡を読み込む。存在するのに破損している場合は黙殺せず fail-closed で拒否する。"""
    if not evidence_path.exists():
        return {"schema_version": SCHEMA_VERSION}
    if not evidence_path.is_file():
        raise GateCollectorError(f"証跡パスが通常ファイルではありません: {evidence_path.name}")
    try:
        data = json.loads(evidence_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateCollectorError("既存の証跡 JSON が破損しているため上書きを拒否しました") from exc
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data.get("schema_version") != SCHEMA_VERSION:
        raise GateCollectorError("既存の証跡 JSON の schema_version が不正なため上書きを拒否しました")
    return data


def run_stamp_verify(
    *,
    cwd: Path,
    evidence: str = DEFAULT_EVIDENCE_REL,
    command: str = "",
) -> tuple[int, dict[str, Any]]:
    repo_root = _resolve_repo_root(cwd)
    evidence_path = _resolve_inside_tmp(repo_root, evidence)
    worktree_clean, temp_tracked = _check_worktree_clean(repo_root)
    if not worktree_clean or temp_tracked:
        return EXIT_RED, {
            "schema_version": SCHEMA_VERSION,
            "action": "stamp-verify",
            "ok": False,
            "exit_code": EXIT_RED,
            "error": "WORKTREE_DIRTY: コミット確定済みのクリーンなツリーでのみ stamp-verify を実行できます",
        }
    head_proc = _git(repo_root, "rev-parse", "--verify", "HEAD^{commit}")
    tree_proc = _git(repo_root, "rev-parse", "--verify", "HEAD^{tree}")
    if head_proc.returncode != 0 or tree_proc.returncode != 0:
        return EXIT_RED, {
            "schema_version": SCHEMA_VERSION,
            "action": "stamp-verify",
            "ok": False,
            "exit_code": EXIT_RED,
            "error": "HEAD または HEAD^{tree} を解決できません",
        }
    head_sha = head_proc.stdout.strip().lower()
    tree_hash = tree_proc.stdout.strip().lower()
    payload = _load_existing_evidence_dict(evidence_path)
    payload["verification"] = {
        "verified_commit": head_sha,
        "verified_tree_hash": tree_hash,
        "command": command,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    _atomic_write_json(evidence_path, payload)
    return EXIT_GREEN, {
        "schema_version": SCHEMA_VERSION,
        "action": "stamp-verify",
        "ok": True,
        "exit_code": EXIT_GREEN,
        "evidence_path": str(evidence_path.relative_to(repo_root).as_posix()),
        "verified_commit": head_sha,
        "verified_tree_hash": tree_hash,
    }


def run_record_review(
    *,
    cwd: Path,
    verdict: str,
    reviewed_commit: str,
    blocking_findings: int = 0,
    summary: str = "",
    evidence: str = DEFAULT_EVIDENCE_REL,
) -> tuple[int, dict[str, Any]]:
    if verdict not in ("approve", "block") or type(blocking_findings) is not int or blocking_findings < 0:
        return EXIT_RED, {
            "schema_version": SCHEMA_VERSION,
            "action": "record-review",
            "ok": False,
            "exit_code": EXIT_RED,
            "error": "verdict は approve|block、blocking_findings は 0 以上の整数を指定してください",
        }
    repo_root = _resolve_repo_root(cwd)
    evidence_path = _resolve_inside_tmp(repo_root, evidence)
    commit_proc = _git(repo_root, "rev-parse", "--verify", f"{reviewed_commit}^{{commit}}")
    tree_proc = _git(repo_root, "rev-parse", "--verify", f"{reviewed_commit}^{{tree}}")
    if commit_proc.returncode != 0 or tree_proc.returncode != 0:
        return EXIT_RED, {
            "schema_version": SCHEMA_VERSION,
            "action": "record-review",
            "ok": False,
            "exit_code": EXIT_RED,
            "error": f"reviewed_commit を解決できません: {reviewed_commit}",
        }
    commit_sha = commit_proc.stdout.strip().lower()
    tree_hash = tree_proc.stdout.strip().lower()
    payload = _load_existing_evidence_dict(evidence_path)
    payload["review"] = {
        "verdict": verdict,
        "blocking_findings": blocking_findings,
        "reviewed_commit": commit_sha,
        "reviewed_tree_hash": tree_hash,
        "summary": summary,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    _atomic_write_json(evidence_path, payload)
    return EXIT_GREEN, {
        "schema_version": SCHEMA_VERSION,
        "action": "record-review",
        "ok": True,
        "exit_code": EXIT_GREEN,
        "evidence_path": str(evidence_path.relative_to(repo_root).as_posix()),
        "verdict": verdict,
        "blocking_findings": blocking_findings,
        "reviewed_commit": commit_sha,
        "reviewed_tree_hash": tree_hash,
    }


def run_door_check(
    *,
    door: str,
    cwd: Path,
    base_ref: str | None = None,
    evidence: str = DEFAULT_EVIDENCE_REL,
    visibility: str | None = None,
    require_peer_review: bool = False,
    day_zero: bool = False,
    expected_head_sha: str | None = None,
    pr_json_path: str | None = None,
    gitleaks_cmd: Sequence[str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """`pre-open` / `pre-merge` の収集・評価を一括実行し (exit_code, result_dict) を返す。"""
    tool_errors: list[str] = []
    repo_root = _resolve_repo_root(cwd)

    head_proc = _git(repo_root, "rev-parse", "--verify", "HEAD^{commit}")
    branch_proc = _git(repo_root, "symbolic-ref", "--quiet", "--short", "HEAD")
    head_sha = head_proc.stdout.strip().lower() if head_proc.returncode == 0 else ""
    tree_proc = _git(repo_root, "rev-parse", "--verify", f"{head_sha}^{{tree}}") if is_valid_hex_sha(head_sha) else _CmdResult(1, "", "")
    head_tree_hash = tree_proc.stdout.strip().lower() if tree_proc.returncode == 0 else ""
    current_branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    if not is_valid_hex_sha(head_sha) or not is_valid_hex_sha(head_tree_hash):
        tool_errors.append("HEAD または HEAD^{tree} の取得に失敗しました")

    resolved_base_ref = base_ref or ""
    base_sha = ""
    base_short = ""
    merge_base_sha = ""
    base_ok = False
    try:
        resolved_base_ref, base_sha, base_short = _resolve_base_ref(repo_root, base_ref)
        if is_valid_hex_sha(head_sha):
            mb_proc = _git(repo_root, "merge-base", base_sha, head_sha)
            if mb_proc.returncode == 0 and is_valid_hex_sha(mb_proc.stdout.strip()):
                merge_base_sha = mb_proc.stdout.strip().lower()
                # HEAD が base_sha の子孫（merge_base == base_sha）ならベース追従済み・競合なし
                base_ok = merge_base_sha == base_sha
            else:
                tool_errors.append("merge-base の計算に失敗しました")
    except GateCollectorError as exc:
        tool_errors.append(str(exc))

    branch_ok = bool(current_branch) and current_branch not in PROTECTED_BRANCH_NAMES and current_branch != base_short

    try:
        worktree_clean, temp_tracked = _check_worktree_clean(repo_root)
    except GateCollectorError as exc:
        worktree_clean, temp_tracked = False, False
        tool_errors.append(str(exc))

    # Diff 収集・解析（捕捉済み head_sha を固定使用し、色・textconv・noprefix を無効化）
    analysis = DiffAnalysis((), (), (), (), (), 0, 0, 0, 0, (), (), False, ())
    commit_texts: list[str] = []
    if merge_base_sha and head_sha:
        diff_range = f"{merge_base_sha}..{head_sha}"
        diff_proc = _git(
            repo_root,
            "-c",
            "core.quotepath=false",
            "-c",
            "color.ui=never",
            "-c",
            "diff.noprefix=false",
            "-c",
            "diff.mnemonicPrefix=false",
            "diff",
            "--no-ext-diff",
            "--no-color",
            "--no-textconv",
            "--no-renames",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            "--unified=0",
            diff_range,
        )
        raw_proc = _git(repo_root, "-c", "core.quotepath=false", "diff", "--raw", "--no-abbrev", "--no-renames", "-z", diff_range)
        num_proc = _git(repo_root, "-c", "core.quotepath=false", "diff", "--numstat", "--no-renames", "-z", diff_range)
        log_proc = _git(repo_root, "log", "--format=%an <%ae>%n%cn <%ce>%n%B%x00", diff_range)
        if diff_proc.returncode != 0 or raw_proc.returncode != 0 or num_proc.returncode != 0:
            tool_errors.append("git diff の取得に失敗しました")
        else:
            raw_entries = _parse_raw_z(raw_proc.stdout)
            num_entries = _parse_numstat_z(num_proc.stdout)
            analysis = parse_unified_diff(diff_proc.stdout, raw_entries=raw_entries, numstat_entries=num_entries)
            # 整合チェック: numstat に非バイナリ追加行があるのにパーサが 0 行しか拾えなかったら fail-closed
            expected_added_total = sum(int(ns.added) for ns in num_entries if ns.added.isdigit())
            if expected_added_total > 0 and len(analysis.added_lines) == 0:
                tool_errors.append("DIFF_PARSE_INCONSISTENT: 追加行があるのに diff 本文を抽出できませんでした")
        if log_proc.returncode == 0:
            commit_texts = [m for m in log_proc.stdout.split("\0") if m.strip()]

    # 秘密・拠点スキャン（gitleaks + 内蔵パターンの二重防御）
    extra_patterns = _read_git_config_all(repo_root, "mergegate.forbiddenPattern")
    builtin_hits, pattern_errors = scan_builtin_secrets(
        analysis.added_lines,
        commit_texts,
        changed_paths=analysis.changed_paths,
        branch_name=current_branch,
        extra_patterns=extra_patterns,
    )
    if pattern_errors:
        tool_errors.extend(pattern_errors)

    touched_gl_cfg = any(p.lower() in (".gitleaks.toml", ".gitleaksignore") for p in analysis.changed_paths)
    secret_state = "clean"
    secret_detail: str | None = None
    if merge_base_sha and head_sha:
        gl_state, gl_detail = _run_gitleaks(
            repo_root,
            f"{merge_base_sha}..{head_sha}",
            base_sha=base_sha,
            head_touched_gitleaks_cfg=touched_gl_cfg,
            gitleaks_cmd=gitleaks_cmd,
        )
        secret_state = gl_state
        secret_detail = gl_detail
    else:
        secret_state = "scanner_error"
    if builtin_hits:
        secret_state = "leak"

    # 証跡（`.tmp/` 配下のみ許可）
    raw_evidence: str | None = None
    try:
        evidence_path = _resolve_inside_tmp(repo_root, evidence)
        if evidence_path.is_file():
            raw_evidence = evidence_path.read_text(encoding="utf-8")
    except (GateCollectorError, OSError) as exc:
        tool_errors.append(str(exc))

    review_res = evaluate_review_evidence(raw_evidence, head_sha=head_sha, head_tree_hash=head_tree_hash)

    # PR リモート状態（pre-merge は必須・`.tmp/` 配下のみ許可）
    pr_remote = PrRemoteState(
        ok=True,
        state="not_applicable",
        pr_head_sha=None,
        visibility="unknown",
        visibility_explicit=False,
        base_conflict_or_behind=False,
        changes_requested=False,
        ci_status="not_applicable",
    )
    if pr_json_path is not None:
        try:
            pr_file = _resolve_inside_tmp(repo_root, pr_json_path)
            pr_remote = normalize_pr_state(pr_file.read_text(encoding="utf-8"), expected_base_branch=base_short or None)
            if not pr_remote.ok:
                tool_errors.append(pr_remote.error or "PR JSON の解析に失敗しました")
        except (GateCollectorError, OSError) as exc:
            tool_errors.append(f"PR JSON 読取失敗: {exc}")
            pr_remote = PrRemoteState(
                ok=False,
                state="draft_or_closed",
                pr_head_sha=None,
                visibility="unknown",
                visibility_explicit=False,
                base_conflict_or_behind=False,
                changes_requested=False,
                ci_status="unknown",
                error=str(exc),
            )
    elif door == "pre-merge":
        tool_errors.append("pre-merge には --pr-json が必須です")

    if pr_remote.base_conflict_or_behind:
        base_ok = False

    norm_expected = expected_head_sha.strip().lower() if expected_head_sha else None
    if norm_expected is None:
        head_sha_state = "missing_expected"
    elif (
        not is_valid_hex_sha(norm_expected)
        or norm_expected != head_sha
        or (door == "pre-merge" and (pr_remote.pr_head_sha is None or pr_remote.pr_head_sha != norm_expected))
    ):
        head_sha_state = "mismatch"
    else:
        head_sha_state = "matched"

    # 可視性・ポリシー解決（単調強化: 明示された PR JSON の unknown も破棄しない）
    cfg_vis = _read_git_config_str(repo_root, "mergegate.visibility")
    vis_candidates: list[str] = []
    if visibility is not None:
        vis_candidates.append(visibility.strip().lower())
    if pr_remote.visibility_explicit:
        vis_candidates.append(pr_remote.visibility)
    if cfg_vis is not None:
        vis_candidates.append(cfg_vis.strip().lower())
    effective_vis = _worst_visibility(vis_candidates)

    effective_peer = require_peer_review or _read_git_config_bool(repo_root, "mergegate.requirePeerReview")
    effective_day_zero = day_zero or (bool(base_sha) and _is_day_zero_repo(repo_root, base_sha))

    effective_review_state = review_res.review_state
    if door == "pre-merge" and pr_remote.changes_requested and effective_review_state not in ("corrupt", "rejected"):
        effective_review_state = "rejected"

    diff_yellow = diff_analysis_to_yellow_reasons(analysis)
    gate_inputs = GateInputs(
        door=door,
        branch_ok=branch_ok,
        worktree_clean=worktree_clean,
        temp_artifact_tracked=temp_tracked,
        has_changes=bool(analysis.changed_paths),
        secret_state=secret_state,
        base_ok=base_ok,
        tree_hash_match=review_res.verification_ok,
        head_sha_state=head_sha_state,
        pr_remote_state=pr_remote.state if door == "pre-merge" else "not_applicable",
        review_state=effective_review_state,
        visibility=effective_vis,
        diff_yellow_reasons=diff_yellow,
        is_day_zero=effective_day_zero,
        require_peer_review=effective_peer,
        tool_errors=tuple(tool_errors),
    )
    decision = evaluate_gate(gate_inputs)

    out: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "door": door,
        "verdict": decision.verdict,
        "badge": decision.badge,
        "exit_code": decision.exit_code,
        "head_sha": head_sha or None,
        "head_tree_hash": head_tree_hash or None,
        "expected_head_sha": norm_expected,
        "base_ref": resolved_base_ref or None,
        "base_sha": base_sha or None,
        "merge_base_sha": merge_base_sha or None,
        "visibility": effective_vis,
        "require_peer_review": effective_peer,
        "is_day_zero": effective_day_zero,
        "red_reasons": list(decision.red_reasons),
        "yellow_reasons": list(decision.yellow_reasons),
        "summary_ja": decision.summary_ja,
        "metrics": {
            "changed_files_count": len(analysis.changed_paths),
            "goalpost_paths": list(analysis.goalpost_paths),
            "per_file_test_decreases": list(analysis.per_file_test_decreases),
            "per_file_assertion_decreases": list(analysis.per_file_assertion_decreases),
            "added_tests": analysis.added_tests,
            "removed_tests": analysis.removed_tests,
            "added_assertions": analysis.added_assertions,
            "removed_assertions": analysis.removed_assertions,
            "skip_or_only_hits": list(analysis.skip_or_only_hits),
            "shell_error_mask_hits": list(analysis.shell_error_mask_hits),
            "has_binary_or_submodule": analysis.has_binary_or_submodule,
            "secret_scan_status": secret_state,
            "builtin_secret_hits": list(builtin_hits),
            "forbidden_patterns_configured": len(extra_patterns),
            "secret_scan_detail": secret_detail,
            "review_state": effective_review_state,
            "ci_status": pr_remote.ci_status if door == "pre-merge" else "not_applicable",
            "tool_errors": list(tool_errors),
        },
    }
    return decision.exit_code, out


# =============================================================================
# CLI エントリポイント（最外殻 fail-closed）
# =============================================================================


class _FailClosedArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _build_parser() -> _FailClosedArgumentParser:
    parser = _FailClosedArgumentParser(
        prog="merge_gate.py",
        description="GitHub Flow + T3 Code MCP 向け 決定論的 3 色信号機検問 CLI",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_stamp = sub.add_parser("stamp-verify", help="クリーンな HEAD^{tree} の検証印を .tmp/ 内 evidence.json へ記録する")
    p_stamp.add_argument("--cwd", default=".")
    p_stamp.add_argument("--evidence", default=DEFAULT_EVIDENCE_REL)
    p_stamp.add_argument("--command", dest="verify_command", default="")

    p_rev = sub.add_parser("record-review", help="独立 reviewer の監査結果を .tmp/ 内 evidence.json へ記録する")
    p_rev.add_argument("--cwd", default=".")
    p_rev.add_argument("--evidence", default=DEFAULT_EVIDENCE_REL)
    p_rev.add_argument("--verdict", required=True, choices=("approve", "block"))
    p_rev.add_argument("--reviewed-commit", required=True)
    p_rev.add_argument("--blocking-findings", type=int, default=0)
    p_rev.add_argument("--summary", default="")

    def _add_door_args(p: argparse.ArgumentParser, *, require_pr_json: bool) -> None:
        p.add_argument("--cwd", default=".")
        p.add_argument("--base-ref", default=None)
        p.add_argument("--evidence", default=DEFAULT_EVIDENCE_REL)
        p.add_argument("--visibility", default=None)
        p.add_argument("--require-peer-review", action="store_true")
        p.add_argument("--day-zero", action="store_true")
        p.add_argument("--expected-head-sha", default=None)
        p.add_argument("--pr-json", required=require_pr_json, default=None)

    _add_door_args(sub.add_parser("pre-open", help="公開前検問（PR 作成直前）"), require_pr_json=False)
    _add_door_args(sub.add_parser("pre-merge", help="着地前検問（PR マージ直前）"), require_pr_json=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    try:
        parser = _build_parser()
        args = parser.parse_args(list(argv) if argv is not None else None)
        cwd = Path(args.cwd).resolve()
        if args.subcommand == "stamp-verify":
            code, payload = run_stamp_verify(cwd=cwd, evidence=args.evidence, command=args.verify_command)
        elif args.subcommand == "record-review":
            code, payload = run_record_review(
                cwd=cwd,
                verdict=args.verdict,
                reviewed_commit=args.reviewed_commit,
                blocking_findings=args.blocking_findings,
                summary=args.summary,
                evidence=args.evidence,
            )
        elif args.subcommand in ("pre-open", "pre-merge"):
            code, payload = run_door_check(
                door=args.subcommand,
                cwd=cwd,
                base_ref=args.base_ref,
                evidence=args.evidence,
                visibility=args.visibility,
                require_peer_review=args.require_peer_review,
                day_zero=args.day_zero,
                expected_head_sha=args.expected_head_sha,
                pr_json_path=args.pr_json,
            )
        else:
            raise ValueError(f"未知のコマンドです: {args.subcommand}")
    except SystemExit as exc:
        if exc.code == 0:
            return 0
        code = EXIT_RED
        payload = {
            "schema_version": SCHEMA_VERSION,
            "verdict": "red",
            "badge": VERDICT_TO_BADGE["red"],
            "exit_code": EXIT_RED,
            "red_reasons": ["INPUT_OR_TOOL_ERROR"],
            "yellow_reasons": [],
            "summary_ja": f"引数または実行異常のため自動停止しました (exit={exc.code})。",
        }
    except Exception as exc:
        code = EXIT_RED
        payload = {
            "schema_version": SCHEMA_VERSION,
            "verdict": "red",
            "badge": VERDICT_TO_BADGE["red"],
            "exit_code": EXIT_RED,
            "red_reasons": ["INPUT_OR_TOOL_ERROR"],
            "yellow_reasons": [],
            "summary_ja": f"検問の実行中に異常が発生したため自動停止しました: {type(exc).__name__}",
        }

    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
