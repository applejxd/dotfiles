#!/usr/bin/env python3
"""変更したパスに応じて、走らせる試験・検査を選ぶ入口。

    python3 scripts/verify.py [--changed | --all] [--dry-run] [--list]

どの規則にも当たらないパス・「全件に回す領域」のパス・削除されたパスが 1 つでも
あれば全件にフォールバックする (取りこぼしより過剰な実行を選ぶ)。
試験が読むファイル (ソースの文字列・パス連結から拾う) の変更は、その試験を選ぶ。
see docs/spec/development.md#検証の方針と選択実行
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import functools
import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PYTEST_OPTS = ["-q"]
EXPERIMENT_EXP_TEST = "home/dot_agents/skills/experiment-runner/tests/test_exp.py"
FULL_TEST_TARGETS = ("test/", EXPERIMENT_EXP_TEST)
# pytest-xdist の worksteal は、重い試験ファイルも複数ワーカーで分担する。
# 方式の選び方と実測は docs/change/closed/0028-verification-speed-and-delegation.md。
# 既定はコア数の半分 (全コアだと実行中に PC が重くなる)。VERIFY_JOBS / --jobs で上書き。
# see docs/spec/development.md#検証の方針と選択実行


def jobs() -> int:
    raw = os.environ.get("VERIFY_JOBS", "")
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return max(1, (os.cpu_count() or 4) // 2)


def parallel_opts() -> list[str]:
    return ["-n", str(jobs()), "--dist", "worksteal"]


NICE_LEVEL = 10  # 子プロセス (pytest のワーカー) が継承する。対話的な作業を重くしない
PARALLEL_MIN_FILES = 3  # 少数のファイルだけの実行では、ワーカーの起動の方が高いので直列のまま
# 登録ずれを数秒で見つける試験 (全件の T0 に入れる)
REGISTRATION_TEST = "test/test_verify.py"
# T0 の pre-push の hook (raspi-regression-local) が実行する試験。T1 と T2 からは外す (hook の entry と一致することは試験で見る)
HOOK_PYTEST_FILES = ("test/test_raspi_detection.py",)
T0_PYTEST_FILES = (REGISTRATION_TEST, *HOOK_PYTEST_FILES)
LINT_TEMPLATES = ["mise", "exec", "--", "uv", "run", "--no-project", "python", "scripts/lint_templates.py"]
LINT_DOCS = [
    "mise",
    "exec",
    "--",
    "uv",
    "run",
    "--no-project",
    "python",
    "home/dot_agents/skills/sdd-docs/scripts/lint_docs.py",
]
# pyyaml を足さない試験 (AGENTS.md「検証」の表の形)
NO_YAML_TESTS = frozenset({"test_windows_assets", "test_chezmoi_templates"})
POWERSHELL_INTERACTIVE_TEST = "test/test_powershell_interactive.py"
WINDOWS_NOTE = "注意: Windows 実機では未検証 (docs/spec/development.md#windows-実機での検証)"

SELF_TEST = re.compile(r"^test/(?:.+/)?test_[^/]+\.py$")


@dataclass(frozen=True)
class Rule:
    """paths に当たる変更に対し、tests (stem の glob) と lint を選ぶ。

    covers=False の規則は「当たっても未知のパス扱い」(lint を足すだけ)。
    """

    name: str
    paths: tuple[str, ...]
    tests: tuple[str, ...] = ()
    lints: tuple[str, ...] = ()  # "templates" / "docs"
    full: bool = False
    covers: bool = True
    windows: bool = False


RULES: tuple[Rule, ...] = (
    Rule(
        "全件に回す領域 (全試験の入力・横断設定)",
        (
            "pyproject.toml",
            ".pre-commit-config.yaml",
            "mise.toml",
            "conftest.py",
            "uv.lock",
            "test/agents/agents_common.py",
        ),
        full=True,
        windows=True,
    ),
    Rule("試験ファイル自身", ()),  # 実体は plan() が処理する (SELF_TEST)
    Rule(
        "skill の検証",
        ("scripts/agents/validate_skills.py", "home/dot_agents/skills/*/SKILL.md", ".agents/skills/*/SKILL.md"),
        ("test_skill_frontmatter",),
    ),
    Rule(
        "pi の MCP の生成",
        (
            "scripts/agents/generate.py",
            "home/dot_pi/agent/modify_mcp*",
            "home/dot_config/agents/agentcore_websearch_mcp.py",
        ),
        ("test_mcp_servers", "test_modifier_wrappers", "test_pi_stock_config"),
    ),
    Rule("modify ラッパー", ("home/*/modify_*",), ("test_modifier_wrappers",)),
    Rule(
        "krun (補助スクリプトの短い入口)",
        (
            "home/dot_local/bin/executable_krun",
            "home/dot_local/bin/krun.cmd",
            "home/dot_local/share/zsh/site-functions/_krun",
        ),
        ("test_krun", "test_chezmoi_templates", "test_windows_assets"),
    ),
    Rule(
        "websearch の核と MCP サーバ",
        ("home/dot_config/agents/websearch/**",),
        ("test_websearch", "test_websearch_mcp"),
    ),
    Rule(
        "xsearch の核と MCP サーバ",
        ("home/dot_config/agents/xsearch/**",),
        ("test_xsearch",),
    ),
    Rule(
        "websearch の鍵スクリプト",
        ("home/.chezmoiscripts/*_websearch_keys.*",),
        ("test_websearch",),
    ),
    Rule("共通設定の検証", ("scripts/agents/validate_mcp.py",), ("test_mcp_servers",)),
    Rule(
        "session-ops",
        ("home/dot_agents/skills/session-ops/**",),
        ("test_friction_scan", "test_session_recall"),
    ),
    Rule(
        "pi の設定 (stock)",
        (
            "home/.chezmoitemplates/pi-stock-packages",
            "home/.chezmoitemplates/pi-mcp-servers.toml",
            "home/.chezmoitemplates/pi-permission-policy.json",
            "home/.chezmoitemplates/modify_pi_permission_config.py.tmpl",
            "home/dot_pi/agent/extensions/pi-permission-system/*",
            ".pi/extensions/pi-permission-system/*",
            "home/.chezmoitemplates/modify_pi_stock_settings.py.tmpl",
            "home/.chezmoitemplates/agent-instructions-stock.md",
            "home/.chezmoitemplates/agent-instructions-common.md",
            "home/.chezmoitemplates/agent-instructions-home.md",
            "home/dot_pi/agent/AGENTS.md.tmpl",
            "home/.chezmoiremove",
            "home/dot_pi/agent/**",
            "docs/spec/pi-commands.md",
            "home/dot_cc-safety-net/**",
            "test/agents/pi_stock/permission_check.mjs",
            "test/agents/pi_stock/permission_cases.json",
        ),
        (
            "test_pi_stock_config",
            "test_pi_commands_doc",
            "test_pi_compaction_config",
            "test_pi_subagents_config",
            "test_modify_pi_stock_formal",
            "test_pi_permission_decisions",
            "test_pi_permission_policy_formal",
            "test_modify_legacy_cp932",
            "test_pi_theme",
        ),
        ("templates",),
    ),
    Rule(
        "chezmoi データ・mise・git 設定",
        (
            "home/.chezmoiignore.tmpl",
            "home/.chezmoiremove",
            "home/.chezmoi.toml.tmpl",
            "home/dot_config/mise/config.toml.tmpl",
            "home/dot_config/git/config.tmpl",
            "home/dot_config/git/hooks/**",
            "home/dot_config/dotfiles-ai/**",
        ),
        (
            "test_chezmoi_templates",
            "test_chezmoi_deploy_boundary_formal",
            "test_git_global_hooks",
            "test_pi_stock_config",
            "test_raspi_detection",
            "test_python_requirement",
        ),
        ("templates",),
    ),
    Rule(
        "共有テンプレート",
        ("home/.chezmoitemplates/**",),
        (
            "test_modifier_wrappers",
            "test_mcp_servers",
            "test_pi_stock_config",
            "test_windows_assets",
            "test_raspi_detection",
        ),
        ("templates",),
        windows=True,
    ),
    Rule(
        "imozuru",
        ("home/dot_agents/skills/imozuru/**", "scripts/vendor/imozuru_patch.py"),
        ("test_imozuru", "test_chezmoi_templates"),
    ),
    Rule(
        "slide-studio",
        ("home/dot_agents/skills/slide-studio/**",),
        ("test_slide_studio_skill", "test_chezmoi_templates"),
    ),
    Rule(
        "video-studio",
        ("home/dot_agents/skills/video-studio/**",),
        ("test_video_studio_skill", "test_chezmoi_templates"),
    ),
    Rule(
        "github-operations",
        ("home/dot_agents/skills/github-operations/**",),
        ("test_github_operations_resolve",),
    ),
    Rule(
        "sdd-docs",
        ("home/dot_agents/skills/sdd-docs/**",),
        ("test_check_refs", "test_docs_state", "test_lint_docs"),
        ("docs",),
    ),
    Rule(
        "arxiv-paper-ja",
        ("home/dot_agents/skills/arxiv-paper-ja/**",),
        ("test_arxiv_paper_ja_skill", "test_chezmoi_templates"),
    ),
    Rule(
        "experiment-runner",
        ("home/dot_agents/skills/experiment-runner/**",),
        ("test_away_guard", "test_exp", "test_chezmoi_templates"),
    ),
    Rule(
        "multi-lens-brainstorm",
        ("home/dot_agents/skills/multi-lens-brainstorm/**",),
        ("test_skill_frontmatter", "test_pi_stock_config"),
        ("templates",),
    ),
    Rule(
        "review-loop",
        ("home/dot_agents/skills/review-loop/scripts/*.py",),
        ("test_review_converge",),
    ),
    Rule(
        "pi-sandbox-runner",
        (
            "home/dot_local/bin/executable_pi-sandbox-runner",
            "home/dot_local/bin/executable_pib",
            "home/dot_local/bin/executable_pib-shell",
            "home/dot_local/bin/executable_pib-handoff",
            "home/dot_local/bin/executable_khron",
            "home/dot_config/pi-sandbox/**",
            "home/dot_pi/agent/local-packages/pi-sandbox-toggle/**",
        ),
        ("test_pi_sandbox_runner", "test_pi_sandbox_toggle", "test_pib_handoff", "test_tachy_flow_model_formal"),
    ),
    Rule(
        "t3-usage-status",
        ("home/dot_pi/agent/local-packages/t3-usage-status/**",),
        ("test_t3_usage_status",),
    ),
    Rule(
        "T3 Code サーバー設定",
        ("home/dot_t3/**",),
        ("test_t3code_settings", "test_modify_legacy_cp932", "test_chezmoi_templates"),
        ("templates",),
    ),
    Rule(
        "Codex の設定 (config の部分管理・AGENTS.md・rules)",
        (
            "home/dot_codex/**",
            "home/.chezmoitemplates/agent-instructions-common.md",
            "home/.chezmoitemplates/agent-instructions-home.md",
        ),
        ("test_codex_config_modify", "test_codex_instructions", "test_chezmoi_templates"),
        ("templates",),
    ),
    Rule(
        "Gemini / agy の指示とスキル発見設定",
        (
            "home/dot_gemini/**",
            "home/.chezmoitemplates/agent-instructions-common.md",
            "home/.chezmoitemplates/agent-instructions-home.md",
        ),
        ("test_gemini_instructions", "test_chezmoi_templates"),
        ("templates",),
    ),
    Rule(
        "Pi の Copilot 画像ガード",
        (
            "home/dot_pi/agent/local-packages/pi-copilot-image-guard/**",
            "test/agents/pi_stock/copilot_image_guard.test.mjs",
        ),
        ("test_pi_copilot_image_guard",),
    ),
    Rule(
        "Pi の worktree trust 継承",
        (
            "home/dot_pi/agent/local-packages/pi-worktree-trust/**",
            "test/agents/pi_stock/worktree_trust.test.mjs",
        ),
        ("test_pi_worktree_trust",),
    ),
    Rule("env-check", ("home/dot_config/agents/env_check.py",), ("test_env_check",)),
    Rule(
        "formal-verify",
        ("home/dot_agents/skills/formal-verify/**",),
        ("test_formal_verify_skill",),
    ),
    Rule(
        "test-design",
        (
            "home/dot_agents/skills/test-design/**",
            "home/dot_agents/skills/formal-verify/references/routing-and-guide.md",
            "home/.chezmoitemplates/agent-instructions-common.md",
        ),
        ("test_test_design_skill",),
    ),
    Rule(
        "ai-pr-pipeline スキルと汎用 CLI",
        (
            "home/dot_agents/skills/ai-pr-pipeline/**",
            "home/dot_local/bin/executable_tachy",
            "home/dot_local/bin/tachy.cmd",
        ),
        (
            "test_ai_pr_pipeline_skill",
            "test_fast_merge_gate",
            "test_fast_merge_gate_formal",
            "test_tachy_codeowners_formal",
            "test_tachy_pr_lifecycle_formal",
            "test_tachy_flow_model_formal",
            "test_tachy_v2*",
            "test_chezmoi_templates",
        ),
    ),
    Rule(
        "Gitea E2E ヘルパー（test/ へ移設した gitea_sandbox.py と E2E 入口）",
        (
            "test/helpers/gitea_sandbox.py",
            "test/gitea_flow_e2e.py",
            "test/gitea_flow_e2e_runner.py",
        ),
        ("test_ai_pr_pipeline_skill", "test_tachy_v2*"),
    ),
    # Claude Code (予備のハーネス) は、ルール判定シミュレータやスキル文言の網羅試験を置かず、
    # modify テンプレートの最小契約 (初回生成・冪等性・未管理キー保持・不正 JSON 拒否) だけ継続検査する
    # (docs/spec/claude-code.md#試験の対象外)。
    Rule(
        "Claude Code の設定 (予備のハーネス。modify の最小契約のみ検査)",
        (
            "home/dot_claude/**",
            "home/modify_private_dot_claude.json",
            "home/.chezmoitemplates/claude-permissions.json",
            "home/.chezmoitemplates/claude-mcp-servers.json",
        ),
        ("test_claude_config_modify",),
        lints=("templates",),
    ),
    Rule(
        "テンプレート検査器",
        ("scripts/lint_templates.py",),
        ("test_lint_templates",),
        ("templates",),
    ),
    Rule(
        "CI ポリシー",
        (
            ".github/CODEOWNERS",
            "scripts/ci_policy.py",
            ".github/workflows/ci.yml",
            ".github/workflows/cleanup-closed-ai-branch.yml",
        ),
        ("test_ci_policy",),
    ),
    Rule(
        "隔離スモークと安全更新・切り戻し・一括更新",
        (
            "scripts/isolated_smoke.py",
            "scripts/chezmoi_safe_update.py",
            "scripts/fleet_update.py",
            "home/dot_vimrc",
            ".github/workflows/ci.yml",
        ),
        ("test_isolated_smoke", "test_chezmoi_safe_update", "test_fleet_update"),
    ),
    Rule(
        "検証の入口",
        ("scripts/verify.py",),
        ("test_verify", "test_verify_stamp"),
    ),
    Rule("検証の印", ("scripts/verify_stamp.py",), ("test_verify_stamp",)),
    Rule(
        "source 残骸の掃除",
        ("scripts/clean_stale_source.py",),
        ("test_clean_stale_source",),
    ),
    Rule("push 前の秘密検出", ("scripts/gitleaks_prepush.py",), ("test_gitleaks_prepush",)),
    Rule(
        "ステージの空ファイル・BOM・保護ブランチ検査",
        (
            "scripts/check_staged_drop.py",
            "scripts/check_ps1_bom.py",
            "scripts/check_protected_branch.py",
        ),
        ("test_check_staged_drop", "test_git_global_hooks", "test_windows_assets"),
    ),
    Rule("skill-lab のスキル同期", ("scripts/sync_skill_lab.py",), ("test_sync_skill_lab",)),
    Rule(
        "shell 設定",
        (
            "home/dot_config/shell/**",
            "home/dot_zshenv",
            "home/dot_local/bin/executable_pi-t3",
            "home/dot_local/bin/executable_zeno-server-wrapper",
        ),
        ("test_shell_functions", "test_shell_startup", "test_zshenv_tmpdir"),
    ),
    Rule(
        "chezmoiscripts",
        ("home/.chezmoiscripts/**",),
        (
            "test_bootstrap_scripts",
            "test_authorized_keys",
            "test_hf_login",
            "test_wsl_timesync_script",
            "test_t3code_remote_access",
            "test_home_agent_cli",
            "test_chezmoi_templates",
        ),
    ),
    Rule(
        "Windows 資産",
        (
            "home/.chezmoiscripts/300_windows/**",
            "home/dot_config/powershell/**",
            "home/dot_local/bin/*.cmd",
            "home/dot_wslconfig.tmpl",
            "scripts/windows/**",
            "*.ps1",
            "*.ps1.tmpl",
        ),
        (
            "test_windows_assets",
            "test_powershell_functions",
            "test_powershell_interactive",
            "test_wsl_persistence",
            "test_chezmoi_templates",
        ),
        windows=True,
    ),
    Rule(
        "Windows アプリ設定",
        ("home/AppData/**",),
        ("test_windows_terminal_settings", "test_windows_assets"),
        windows=True,
    ),
    # test_lint_docs は同じ lint の直接実行 (lints=docs) で代替する
    Rule("docs", ("docs/**",), lints=("docs",)),
    Rule("ルートの文書", ("README.md", "AGENTS.md", "CLAUDE.md", "test/README.md"), lints=("docs",)),
    # 以下は lint を足すだけ。未知のパス扱いは変えない
    Rule("*.tmpl の検査", ("*.tmpl",), lints=("templates",), covers=False),
)


@dataclass
class Plan:
    commands: list[list[str]] = field(default_factory=list)
    # 段の境界: commands[i] の後で、ここまでに失敗があれば次の段を始めない (--keep-going で続行)
    gates: list[int] = field(default_factory=list)
    full: bool = False
    windows: bool = False
    no_change: bool = False
    hits: dict[str, list[str]] = field(default_factory=dict)
    # 規則・参照で選んだ試験ファイル (全件の T1 に使う)
    selected: list[str] = field(default_factory=list)


def _match(pattern: str, path: str) -> bool:
    if pattern.endswith("/**"):
        return path.startswith(pattern[:-2])
    return fnmatch(path, pattern)


def normalize_path(path: str) -> str:
    """リポジトリ相対の / 区切りに揃える (./・\\・絶対パス・先頭の /)。"""
    text = path.replace("\\", "/")
    prefix = ROOT.as_posix() + "/"
    if text.startswith(prefix):
        text = text[len(prefix) :]
    norm = posixpath.normpath(text.lstrip("/")) if text.strip("/") else ""
    return "" if norm == "." else norm


_ROOT_NAMES = frozenset({"ROOT", "REPO", "REPO_ROOT", "REPO_DIR", "PROJECT_ROOT"})
MIN_REF_DIR_DEPTH = 3  # "home" や "scripts" のような広いディレクトリは参照として数えない


def _join(base: str | None, part: str | None) -> str | None:
    if base is None or part is None or part.startswith("/"):
        return None
    joined = posixpath.normpath(posixpath.join(base, part))
    if joined == ".":
        return ""
    return None if joined.startswith("..") else joined


def _eval_path(node: ast.AST, env: dict[str, str], me: str) -> str | None:
    """式をリポジトリ相対パスへ評価する。静的に決まらなければ None。"""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return me
        return env.get(node.id, "" if node.id in _ROOT_NAMES else None)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _join(_eval_path(node.left, env, me), _eval_path(node.right, env, me))
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        base = _eval_path(node.value, env, me)
        return None if not base else posixpath.dirname(base)
    if isinstance(node, ast.Subscript):
        value, index = node.value, node.slice
        if (
            isinstance(value, ast.Attribute)
            and value.attr == "parents"
            and isinstance(index, ast.Constant)
            and isinstance(index.value, int)
            and index.value >= 0
        ):
            cur = _eval_path(value.value, env, me)
            for _ in range(index.value + 1):
                if not cur:
                    return None
                cur = posixpath.dirname(cur)
            return cur
        return None
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "Path" and node.args:
            cur: str | None = ""
            for arg in node.args:
                cur = _join(cur, _eval_path(arg, env, me))
            return cur
        if (
            isinstance(func, ast.Attribute)
            and func.attr in {"resolve", "absolute"}
            and not node.args
        ):
            return _eval_path(func.value, env, me)
    return None


def _ref_candidates(tree: ast.Module, me: str) -> tuple[set[str], set[str]]:
    """(式として評価できたパス, 連結の一部に現れる "/" 入りの文字列)。"""
    env: dict[str, str] = {}
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            value = _eval_path(stmt.value, env, me)
            if value is not None:
                env[stmt.targets[0].id] = value
    inner: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            inner.update((id(node.left), id(node.right)))
    found: set[str] = set()
    loose: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and id(node) not in inner:
            value = _eval_path(node, env, me)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "/" in node.value:
            value = _join("", node.value)
            if id(node) in inner:
                if value:
                    loose.add(value)
                continue
        else:
            continue
        if value:
            found.add(value)
    return found, loose


@functools.cache
def _scan_test_file(root: Path, rel: str) -> frozenset[str]:
    """試験ファイルが読む、実在するリポジトリ内のファイル (と十分に狭いディレクトリ)。"""
    try:
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return frozenset()
    found, loose = _ref_candidates(tree, rel)
    refs: set[str] = set()
    for cand in sorted(found | loose):
        if len(cand) > 240 or any(c.isspace() or c == "\0" for c in cand):
            continue
        target = root / cand
        try:
            narrow_dir = (
                cand in found and target.is_dir() and cand.count("/") + 1 >= MIN_REF_DIR_DEPTH
            )
            if target.is_file() or narrow_dir:
                refs.add(cand)
        except OSError:
            continue
    return frozenset(refs)


def test_references(test_files: Sequence[str], root: Path = ROOT) -> dict[str, frozenset[str]]:
    """試験ファイル → その試験が読むパスの集合。"""
    return {f: _scan_test_file(root, f) for f in test_files}


def matching_rules(path: str) -> list[Rule]:
    return [r for r in RULES if any(_match(p, path) for p in r.paths)]


def resolve_tests(patterns: Sequence[str], test_files: Sequence[str]) -> list[str]:
    """stem の glob を、実在する試験ファイル (リポジトリ相対) に解決する。"""
    return sorted({f for f in test_files if any(fnmatch(Path(f).stem, p) for p in patterns)})


def pytest_command(
    files: Sequence[str], *, yaml: bool = True, ignore: Sequence[str] = ()
) -> list[str]:
    full_suite = tuple(files) == FULL_TEST_TARGETS
    # pytest は明示渡ししたファイルを --ignore だけでは除外しない。
    targets = [f for f in files if f not in ignore]
    parallel = full_suite or len(targets) >= PARALLEL_MIN_FILES
    cmd = ["uv", "run", "--with", "pytest"]
    if yaml:
        cmd += ["--with", "pyyaml"]
    if parallel:
        cmd += ["--with", "pytest-xdist"]
    if full_suite:
        # T2 だけ実行順を変え、試験が互いの状態に依存していないか確かめる。
        cmd += ["--with", "pytest-randomly"]
    if (
        os.name == "nt"
        and (full_suite or POWERSHELL_INTERACTIVE_TEST in files)
        and POWERSHELL_INTERACTIVE_TEST not in ignore
    ):
        cmd += ["--with", "pywinpty"]
    return [
        *cmd,
        "--no-project",
        "pytest",
        *targets,
        *PYTEST_OPTS,
        *[f"--ignore={f}" for f in sorted(ignore)],
        *(parallel_opts() if parallel else []),
    ]


def selected_commands(selected: Sequence[str]) -> list[list[str]]:
    """選んだ試験ファイルを、pyyaml の要否で分けた pytest コマンドにする。"""
    yaml_files = sorted(f for f in selected if Path(f).stem not in NO_YAML_TESTS)
    plain_files = sorted(set(selected) - set(yaml_files))
    commands: list[list[str]] = []
    if yaml_files:
        commands.append(pytest_command(yaml_files))
    if plain_files:
        commands.append(pytest_command(plain_files, yaml=False))
    return commands


def full_stages(
    t1_files: Sequence[str] = (),
    shell_files: Sequence[str] = (),
    test_files: Sequence[str] | None = None,
) -> list[list[list[str]]]:
    """全件を段に分ける: T0 (数秒〜数十秒の安い検査) → T1 (変更に当たる試験) → T2 (残りの全件)。

    T2 は T1 と T0 の試験を --ignore する補集合なので、取りこぼしも二重実行も出ない。
    test_files (全試験ファイル) を渡すと、補集合が空のときは T2 を省く (空のまま pytest を走らせると「試験なし」で失敗する)。
    lint_docs を直接呼ばないのは、pre-commit の hook (lint-docs-local) が --all-files で同じ検査をするため。
    """
    t0: list[list[str]] = [
        ["uv", "run", "pre-commit", "run", "--all-files"],
        # commit の stage には lint-templates-local と raspi-regression-local が無い (pre-push のみ)
        ["uv", "run", "pre-commit", "run", "--all-files", "--hook-stage", "pre-push"],
    ]
    if shell_files:
        t0.append(["mise", "exec", "shellcheck", "--", "shellcheck", *shell_files])
    t0.append(pytest_command([REGISTRATION_TEST]))
    stages = [t0]
    done = [f for f in dict.fromkeys([*t1_files, *T0_PYTEST_FILES])]
    t1 = selected_commands([f for f in t1_files if f not in T0_PYTEST_FILES])
    if t1:
        stages.append(t1)
    if test_files is None or set(test_files) - set(done):
        stages.append([pytest_command(FULL_TEST_TARGETS, ignore=done)])
    return stages


def flatten_stages(stages: Sequence[Sequence[list[str]]]) -> tuple[list[list[str]], list[int]]:
    """段の列を、平らなコマンド列と、各段の最後のコマンドの位置 (最後の段を除く) にする。"""
    commands: list[list[str]] = []
    gates: list[int] = []
    for i, stage in enumerate(stages):
        commands.extend(stage)
        if i < len(stages) - 1 and stage:
            gates.append(len(commands) - 1)
    return commands, gates


def full_commands(t1_files: Sequence[str] = (), shell_files: Sequence[str] = ()) -> list[list[str]]:
    return flatten_stages(full_stages(t1_files, shell_files))[0]


def plan(
    paths: Sequence[str],
    test_files: Sequence[str],
    *,
    exists: Callable[[str], bool] | None = None,
    refs: dict[str, frozenset[str]] | None = None,
    shell_files: Sequence[str] = (),
) -> Plan:
    """変更パスの列から実行するコマンド列を決める (git も実行もしない)。

    refs は試験ファイル → 読むパス (省略時はソースから拾う)。shell_files は全件の T0 で shellcheck する対象。
    全件のときも、規則・参照で選んだ試験を T1 として先に回す (失敗の見つかる順を早める)。
    """
    paths = list(dict.fromkeys(p for p in map(normalize_path, paths) if p))
    if not paths:
        return Plan(no_change=True)
    exists = exists or (lambda p: (ROOT / p).exists())
    refs = test_references(test_files) if refs is None else refs
    result = Plan()
    selected: set[str] = set()
    lints: set[str] = set()
    for path in paths:
        if not exists(path):
            # 削除されたファイルは、他の試験の import や収集を壊しうる
            result.full = True
            result.hits[path] = ["削除 → 全件"]
            continue
        rules = matching_rules(path)
        names = [r.name for r in rules]
        covered = any(r.covers for r in rules)
        readers = sorted(
            t
            for t in test_files
            if any(path == r or path.startswith(r + "/") for r in refs.get(t, ()))
        )
        if readers:
            covered = True
            names.append("試験が参照")
            selected.update(readers)
        if SELF_TEST.match(path):
            covered = True
            names.append("試験ファイル自身")
            if path in test_files:
                selected.add(path)
        if not covered:
            names = ["未一致 → 全件"]
            result.full = True
        for rule in rules:
            result.full |= rule.full
            result.windows |= rule.windows
            lints.update(rule.lints)
            selected.update(resolve_tests(rule.tests, test_files))
        result.hits[path] = names
    result.selected = sorted(selected)
    if result.full:
        result.windows = True
        result.commands, result.gates = flatten_stages(
            full_stages(result.selected, shell_files, test_files)
        )
        return result

    # 安い検査を先に、試験を後にする (安いものが落ちたら試験を始めない)
    cheap: list[list[str]] = []
    existing = [p for p in paths if exists(p)]
    if existing:
        cheap.append(["uv", "run", "pre-commit", "run", "--files", *existing])
    if "templates" in lints:
        cheap.append(list(LINT_TEMPLATES))
    if "docs" in lints:
        cheap.append(list(LINT_DOCS))
    changed_shell = [p for p in existing if p.endswith(".sh")]
    if changed_shell:
        cheap.append(["mise", "exec", "shellcheck", "--", "shellcheck", *changed_shell])
    tests = selected_commands(sorted(selected))
    result.commands = [*cheap, *tests]
    if cheap and tests:
        result.gates = [len(cheap) - 1]
    return result


def discover_test_files(root: Path = ROOT) -> list[str]:
    files = [p.relative_to(root).as_posix() for p in (root / "test").rglob("test_*.py")]
    if (root / EXPERIMENT_EXP_TEST).is_file():
        files.append(EXPERIMENT_EXP_TEST)
    return sorted(files)


def collect_changed(run: Callable[[list[str]], str], base: str = "HEAD") -> list[str]:
    """git から変更パスを集める。run はコマンド (引数リスト) を受けて stdout を返す。

    base との差分は、commit 済みの変更と作業ツリーの差分の両方を含む。--changed は base に統合先との merge-base を渡す。
    """
    # --no-renames: リネームを旧パスの削除 + 新パスの追加として両方評価する。-z: 改行を含む名前も安全に
    out = run(["git", "diff", "--name-only", "--no-renames", "-z", base]) + "\0"
    out += run(["git", "ls-files", "-z", "--others", "--exclude-standard"])
    return sorted({name for name in out.split("\0") if name})


def _git(cmd: list[str]) -> str:
    proc = subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"git が失敗しました: {shlex.join(cmd)}")
    return proc.stdout


def _git_try(cmd: list[str]) -> str | None:
    """git を実行し、成功なら stdout、失敗なら None (落とさない)。"""
    proc = subprocess.run(
        cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False
    )
    return proc.stdout if proc.returncode == 0 else None


def resolve_base(run: Callable[[list[str]], str | None]) -> tuple[str, str, str] | None:
    """統合先との merge-base を決める。(統合先名, merge-base の OID, HEAD の OID)。決められなければ None。

    統合先は git-flow の設定 (feature の startpoint → develop)、なければ main → develop → master の順で、存在するもの。
    """
    names: list[str] = []
    for key in ("gitflow.branch.feature.startpoint", "gitflow.branch.develop"):
        value = (run(["git", "config", "--get", key]) or "").strip()
        if value:
            names.append(value)
    names += ["main", "develop", "master"]
    head = (run(["git", "rev-parse", "--verify", "--quiet", "HEAD^{commit}"]) or "").strip()
    if not head:
        return None
    for name in dict.fromkeys(names):
        if (
            run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}^{{commit}}"])
            is None
        ):
            continue
        oid = (run(["git", "merge-base", "HEAD", f"refs/heads/{name}"]) or "").strip()
        if oid:
            return name, oid, head
    return None


def tracked_shell_files(
    run: Callable[[list[str]], str], exists: Callable[[str], bool] | None = None
) -> list[str]:
    """全件の shellcheck の対象 (git が追跡している実在の *.sh。未ステージで消したファイルは除く)。"""
    exists = exists or (lambda p: (ROOT / p).exists())
    return sorted(n for n in run(["git", "ls-files", "-z", "*.sh"]).split("\0") if n and exists(n))


def execute(
    commands: Sequence[Sequence[str]],
    gates: Sequence[int] = (),
    *,
    keep_going: bool = False,
) -> list[list[str]]:
    """コマンドを順に実行する。失敗したコマンドを返す。

    gates の位置 (段の最後) でこれまでに失敗があれば、次の段を始めない (安い検査の失敗を、重い検査の前に見せる)。
    keep_going なら段で止めず、従来どおり失敗しても最後まで続ける。
    """
    failed: list[list[str]] = []
    for i, cmd in enumerate(commands):
        print(f"$ {shlex.join(cmd)}", flush=True)
        try:
            code = subprocess.run(list(cmd), cwd=ROOT, check=False).returncode
        except OSError as exc:
            print(f"起動できません: {exc}", file=sys.stderr)
            code = 127
        if code != 0:
            failed.append(list(cmd))
        if failed and i in gates and not keep_going:
            rest = len(commands) - i - 1
            print(
                f"この段で失敗したので、残り {rest} 件を実行しません (--keep-going で続行)",
                flush=True,
            )
            break
    return failed


class LockTimeout(Exception):
    """全件検査のロックを待ちきれなかった (終了コード 3)。"""


LOCK_NOTICE_INTERVAL = 30.0  # 待っている間、この秒数ごとに保持者を知らせる
LOCK_DEFAULT_TIMEOUT = 1800.0
_held_locks: list[int] = []  # 開いたまま持つ (プロセスの終了で OS が解放する)


def _lock_timeout() -> float:
    try:
        return max(0.0, float(os.environ.get("VERIFY_LOCK_TIMEOUT", LOCK_DEFAULT_TIMEOUT)))
    except ValueError:
        return LOCK_DEFAULT_TIMEOUT


def _lock_path(root: Path) -> Path | None:
    proc = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=root, capture_output=True, encoding="utf-8", check=False,
    )  # fmt: skip
    out = proc.stdout.strip()
    if proc.returncode != 0 or not out:
        return None
    return (Path(root) / out).resolve() / "verify-all.lock"


def _holder_path(lock_path: Path) -> Path:
    return lock_path.with_suffix(".holder.json")


def _try_lock(fd: int) -> bool:
    if os.name == "nt":
        import msvcrt

        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _read_holder(lock_path: Path, fd: int) -> str:
    # Windows の msvcrt.locking は先頭 1 バイトを強制ロックするため、別ファイルから保持者を読む
    for reader in (
        lambda: _holder_path(lock_path).read_text(encoding="utf-8"),
        lambda: os.pread(fd, 4096, 0).decode("utf-8"),
    ):
        try:
            raw = reader().strip()
            if not raw:
                continue
            info = json.loads(raw)
            return f"{info['pid']} {info['cwd']} {info['started']}"
        except Exception:
            continue
    return "不明"


def _write_holder(lock_path: Path, fd: int, info: dict[str, object]) -> None:
    payload = json.dumps(info, ensure_ascii=False)
    # まず別ファイルへ原子的に書く（Windows でもロック中の別プロセスから読める）
    with contextlib.suppress(OSError):
        holder = _holder_path(lock_path)
        tmp = holder.with_name(f"{holder.name}.{os.getpid()}.tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, holder)
    if os.name != "nt":
        with contextlib.suppress(OSError, AttributeError):
            os.ftruncate(fd, 0)
            os.pwrite(fd, payload.encode("utf-8"), 0)


def acquire_all_lock(root: Path = ROOT, timeout: float | None = None) -> int | None:
    """全件検査の排他ロックを取る (リポジトリの全 worktree・全会話で 1 本だけ)。

    置き場は `git rev-parse --git-common-dir` の下の verify-all.lock。OS のファイルロックなので、プロセスが死ねば OS が解放する。
    取れなければ timeout 秒まで待ち (既定 VERIFY_LOCK_TIMEOUT、1800)、超えたら LockTimeout。0 は待たない。
    git でない・書けないときは、警告して None を返し続行する。
    """
    timeout = _lock_timeout() if timeout is None else timeout
    path = _lock_path(Path(root))
    if path is None:
        print("警告: git のリポジトリでないので、全件検査の排他ロックを取りません", file=sys.stderr)
        return None
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        print(f"警告: ロックファイルを開けないので排他しません: {exc}", file=sys.stderr)
        return None
    try:
        start = time.monotonic()
        next_notice = LOCK_NOTICE_INTERVAL
        while not _try_lock(fd):
            elapsed = time.monotonic() - start
            if elapsed >= timeout:
                raise LockTimeout(
                    f"他の全件検査が実行中のため終了します (待ち {int(elapsed)} 秒)。保持者: {_read_holder(path, fd)}"
                )
            if elapsed >= next_notice:
                print(
                    f"他の全件検査が実行中。待っている (経過 {int(elapsed)} 秒)。保持者: {_read_holder(path, fd)}",
                    file=sys.stderr, flush=True,
                )  # fmt: skip
                next_notice += LOCK_NOTICE_INTERVAL
            time.sleep(min(0.2, max(0.0, timeout - elapsed)))
    except BaseException:
        os.close(fd)
        raise
    info = {
        "pid": os.getpid(),
        "cwd": os.getcwd(),
        "started": datetime.now().isoformat(timespec="seconds"),
    }
    _write_holder(path, fd, info)
    _held_locks.append(fd)
    return fd


def _stamp_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import verify_stamp

    return verify_stamp


def _stamp_snapshot():
    """全件検証の開始時の作業ツリー。取れないときは None (印を書かない)。"""
    try:
        return _stamp_module().snapshot(ROOT)
    except Exception as exc:
        print(f"警告: 検証の開始時の状態を取れませんでした: {exc}", file=sys.stderr)
        return None


def _write_stamp(started=None, scope: str | None = None) -> None:
    """全件検証の成功を印に残す。失敗しても検証の結果は変えない。

    開始時の snapshot を記録し、終わりに同じ状態でなければ印を書かない
    (実行中に編集したファイルまで「検証済み」にしない)。
    """
    try:
        stamp = _stamp_module()
        if started is None:
            print("警告: 開始時の状態が無いので、検証の印を書きません", file=sys.stderr)
            return
        if stamp.snapshot(ROOT) != started:
            print(
                "警告: 実行中に作業ツリーが変わったので、検証の印を書きません (もう一度全件を回す)",
                file=sys.stderr,
            )
            return
        if scope is None:
            stamp.write_stamp(ROOT, started)
        else:
            stamp.write_stamp(ROOT, started, scope=scope)
    except Exception as exc:
        print(f"警告: 検証の印を書けませんでした: {exc}", file=sys.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="変更に応じた試験・検査の選択実行")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--changed", action="store_true", help="変更したパスから選ぶ (既定)")
    mode.add_argument("--all", action="store_true", help="全件を実行する")
    parser.add_argument("--dry-run", action="store_true", help="実行せずコマンドを列挙する")
    parser.add_argument(
        "--list", action="store_true", help="変更パスごとの当たった規則を出す (実行しない)"
    )
    parser.add_argument("--keep-going", action="store_true", help="段で失敗しても次の段を実行する")
    parser.add_argument(
        "--jobs",
        type=int,
        default=0,
        help="pytest の並列数 (既定: コア数の半分。VERIFY_JOBS でも指定できる)",
    )
    args = parser.parse_args(argv)
    if args.jobs > 0:
        os.environ["VERIFY_JOBS"] = str(args.jobs)

    test_files = discover_test_files()
    shell_files = tracked_shell_files(_git)
    if args.all:
        # 全件でも、変更に当たる試験を T1 として先に回す (変更が無ければ T1 は空)
        selection = plan(collect_changed(_git), test_files, shell_files=shell_files)
        commands, gates = flatten_stages(
            full_stages(selection.selected, shell_files, test_files)
        )
        result = Plan(
            commands=commands,
            gates=gates,
            full=True,
            windows=True,
            hits=selection.hits,
            selected=selection.selected,
        )
    else:
        base = resolve_base(_git_try)
        if base is None:
            print(
                "基準を決められません (統合先の枝が見つからない)。何も検査しません。",
                file=sys.stderr,
            )
            return 2
        base_name, base_oid, head_oid = base
        paths = collect_changed(_git, base_oid)
        print(f"基準: {base_name} との merge-base {base_oid[:8]}、対象 {len(paths)} 件", flush=True)
        result = plan(paths, test_files, shell_files=shell_files)
        if args.list:
            for path, names in result.hits.items():
                print(f"{path}: {', '.join(names) or '(なし)'}")
            return 0
    if result.no_change:
        if not args.all and head_oid != base_oid:
            print(
                "警告: 基準と HEAD は異なるが、変更パスが 0 件でした (選択規則は何も当たっていません)"
            )
        else:
            print("変更なし (基準と同一)" if not args.all else "変更なし")
        return 0
    if result.full:
        print("全件を実行します")
    if args.dry_run:
        for i, cmd in enumerate(result.commands):
            print(shlex.join(cmd))
            if i in result.gates:
                print("# --- 段の境界 (ここまでに失敗があれば次を始めない) ---")
        return 0
    if hasattr(os, "nice"):
        with contextlib.suppress(OSError):
            os.nice(NICE_LEVEL)  # 子プロセスが継承する。失敗しても検査は続ける
    started = None
    if result.full:
        try:
            acquire_all_lock(ROOT)
        except LockTimeout as exc:
            print(exc, file=sys.stderr)
            return 3
        started = _stamp_snapshot()
    failed = execute(result.commands, result.gates, keep_going=args.keep_going)
    if result.windows and os.name != "nt":
        print(WINDOWS_NOTE)
    if failed:
        print("失敗したコマンド:")
        for cmd in failed:
            print(f"  {shlex.join(cmd)}")
    if failed:
        return 1
    if result.full:
        _write_stamp(started)
    print("すべて成功")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
