#!/usr/bin/env python3
"""PR の保護パス判定・PR タイトル検証・JUnit 検査・CI 集約判定（ci-gate）の単一ソース。

see docs/adr/0044-github-app-auto-merge-and-3os-ci.md
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path

# ADR-0049 / ADR-0050 の保護核。CODEOWNERS と同じ綴りを保持し、ケース違いも別途検出する。
PROTECTED_EXACT_CASED: frozenset[str] = frozenset(
    (
        ".chezmoiroot",
        ".github/CODEOWNERS",
        ".github/tachy.toml",
        ".gitleaks.toml",
        ".gitleaksignore",
        ".pre-commit-config.yaml",
        "CODEOWNERS",
        "docs/CODEOWNERS",
        "home/.chezmoi.toml.tmpl",
        "home/.chezmoiexternal.toml.tmpl",
        "home/.chezmoiignore.tmpl",
        "home/.chezmoiremove",
        "home/.chezmoitemplates/agent-cli-install.sh.tmpl",
        "home/.chezmoitemplates/apt-noninteractive.sh.tmpl",
        "home/.chezmoitemplates/claude-mcp-servers.json",
        "home/.chezmoitemplates/claude-permissions.json",
        "home/.chezmoitemplates/modify_json.py.tmpl",
        "home/.chezmoitemplates/modify_pi_permission_config.py.tmpl",
        "home/.chezmoitemplates/modify_pi_stock_settings.py.tmpl",
        "home/.chezmoitemplates/pi-mcp-servers.toml",
        "home/.chezmoitemplates/pi-permission-policy.json",
        "home/.chezmoitemplates/pi-stock-packages",
        "home/.chezmoitemplates/retry-marker.sh.tmpl",
        "home/.chezmoitemplates/sudo-keepalive.sh.tmpl",
        "home/AppData/Local/Packages/Microsoft.WindowsTerminal_8wekyb3d8bbwe/LocalState/modify_settings.json.py",
        "home/AppData/Roaming/Keypirinha/User/modify_easysearch.ini",
        "home/AppData/Roaming/Keypirinha/User/modify_filescatalog.ini",
        "home/AppData/Roaming/Keypirinha/User/modify_websearch.ini",
        "home/Documents/PowerShell/profile.ps1.tmpl",
        "home/Documents/WindowsPowerShell/profile.ps1.tmpl",
        "home/create_dot_gitconfig",
        "home/dot_agents/skills/ai-pr-pipeline/scripts/merge_gate.py",
        "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy_cli.py",
        "home/dot_bash_profile",
        "home/dot_bashrc",
        "home/dot_claude/modify_private_settings.json",
        "home/dot_codex/modify_private_config.toml.py.tmpl",
        "home/dot_config/git/config.tmpl",
        "home/dot_local/share/zsh/site-functions/_krun",
        "home/dot_pi/agent/modify_compaction.json.py.tmpl",
        "home/dot_pi/agent/modify_mcp.json.py.tmpl",
        "home/dot_pi/agent/modify_settings.json.py.tmpl",
        "home/dot_profile",
        "home/dot_t3/userdata/modify_private_client-settings.json.py.tmpl",
        "home/dot_t3/userdata/modify_private_settings.json.py.tmpl",
        "home/dot_zshenv",
        "home/dot_zshrc.tmpl",
        "home/modify_private_dot_claude.json",
        "mise.toml",
        "scripts/chezmoi_safe_update.py",
        "scripts/ci_policy.py",
        "scripts/clean_stale_source.py",
        "scripts/fleet_update.py",
        "scripts/gitleaks_prepush.py",
        "scripts/isolated_smoke.py",
    )
)
PROTECTED_EXACT: frozenset[str] = frozenset(p.lower() for p in PROTECTED_EXACT_CASED)

PROTECTED_PREFIXES_CASED: tuple[str, ...] = (
    ".github/actions/",
    ".github/workflows/",
    ".pi/extensions/pi-permission-system/",
    "home/.chezmoiscripts/",
    "home/.chezmoitemplates/powershell/",
    "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy/",
    "home/dot_cc-safety-net/",
    "home/dot_config/agents/",
    "home/dot_config/dotfiles-ai/",
    "home/dot_config/git/hooks/",
    "home/dot_config/mise/",
    "home/dot_config/pi-sandbox/",
    "home/dot_config/powershell/",
    "home/dot_config/shell/",
    "home/dot_local/bin/",
    "home/dot_pi/agent/agents/",
    "home/dot_pi/agent/extensions/",
    "home/dot_pi/agent/local-packages/",
    "home/dot_zshrc.d/",
)
PROTECTED_PREFIXES: tuple[str, ...] = tuple(p.lower() for p in PROTECTED_PREFIXES_CASED)

PROTECTED_PATTERNS_CASED: tuple[re.Pattern[str], ...] = ()
PROTECTED_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p.pattern, re.IGNORECASE) for p in PROTECTED_PATTERNS_CASED
)

# Conventional Commits の件名規則（PR タイトル → Squash コミット件名）。
CONVENTIONAL_TITLE = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(?:\([a-z0-9._/-]+\))?!?: .+$"
)
MAX_TITLE_LEN = 72


def normalize_path(path: str) -> str:
    cleaned = path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return posixpath.normpath(cleaned) if cleaned else ""


def is_protected_path(path: str) -> bool:
    norm = normalize_path(path)
    if not norm or norm == ".":
        return False
    low = norm.lower()
    if low in PROTECTED_EXACT:
        return True
    if any(low.startswith(prefix) for prefix in PROTECTED_PREFIXES):
        return True
    return any(pattern.match(norm) for pattern in PROTECTED_PATTERNS)


def is_protected_path_exact_case(path: str) -> bool:
    """大文字小文字を厳密に区別した保護パス判定（GitHub CODEOWNERS の一致条件に対応）。"""
    norm = normalize_path(path)
    if not norm or norm == ".":
        return False
    if norm in PROTECTED_EXACT_CASED:
        return True
    if any(norm.startswith(prefix) for prefix in PROTECTED_PREFIXES_CASED):
        return True
    return any(pattern.match(norm) for pattern in PROTECTED_PATTERNS_CASED)


def find_case_evasion_paths(paths: Sequence[str]) -> list[str]:
    """大文字小文字を変えて CODEOWNERS をすり抜け得る保護パス（例: Home/.chezmoiscripts/x.sh）を返す。"""
    return sorted({normalize_path(p) for p in paths if is_protected_path(p) and not is_protected_path_exact_case(p)})


def find_protected_paths(paths: Sequence[str]) -> list[str]:
    return sorted({normalize_path(p) for p in paths if is_protected_path(p)})


def validate_pr_title(title: str) -> str | None:
    """PR タイトルが Conventional Commits に合えば None、違反なら理由文字列を返す。"""
    stripped = title.strip()
    if not stripped:
        return "PR タイトルが空です"
    if "\n" in stripped or "\r" in stripped:
        return "PR タイトルに改行を含められません"
    if len(stripped) > MAX_TITLE_LEN:
        return f"PR タイトルは {MAX_TITLE_LEN} 文字以内にしてください（現在 {len(stripped)} 文字）"
    if stripped.endswith("."):
        return "PR タイトルの末尾にピリオドを付けないでください"
    if not CONVENTIONAL_TITLE.match(stripped):
        return (
            "PR タイトルは Conventional Commits 形式"
            "（例: fix(vim): SSH 経由では unnamedplus を無効にする）にしてください"
        )
    return None


# runner が割り当てられず、実行されなかったジョブの結果（`needs.<job>.result == 'abandoned'`）。
# 失敗ではなく「検証されなかった」だけなので、GitHub ホストの macOS ランナーの容量逼迫で頻発する macOS に限って許容する。
# 注意: 公式の値の一覧（success / failure / cancelled / skipped）には無い値で、2026-12-21 の macOS で観測した。
# 後続 push による取り消し（全ジョブが 'cancelled'）・テスト失敗（'failure'）・タイムアウトは、許容しない。
JOB_ABANDONED = "abandoned"
ABANDON_TOLERATED_JOBS: frozenset[str] = frozenset({"macos"})


def abandoned_tolerated(
    job_results: dict[str, str], tolerated: frozenset[str] = ABANDON_TOLERATED_JOBS
) -> list[str]:
    """runner が割り当てられず、未検証のまま通過を許容したジョブ名（警告の表示用）。"""
    return sorted(n for n, r in job_results.items() if r == JOB_ABANDONED and n in tolerated)


def evaluate_gate(
    job_results: dict[str, str],
    *,
    protected_required: bool,
    approval_result: str | None = None,
    tolerated: frozenset[str] = ABANDON_TOLERATED_JOBS,
) -> tuple[bool, list[str]]:
    """ci-gate の合否を判定する。

    - 全必須ジョブが厳密に 'success' でなければ不合格（'skipped' / 'cancelled' / 'failure' を通過させない）。
      例外は、runner が割り当てられず実行されなかった 'abandoned' の `tolerated`（既定は macOS だけ）。未検証のまま通過する。
    - 保護パス変更がある場合は承認ジョブ結果も厳密に 'success' を要求する（'abandoned' も許容しない）。
    """
    reasons: list[str] = []
    if not job_results:
        return False, ["必須ジョブの結果が空です"]
    for name, result in sorted(job_results.items()):
        if result == JOB_ABANDONED and name in tolerated:
            continue
        if result != "success":
            reasons.append(f"必須ジョブ '{name}' が success ではありません（result={result!r}）")
    if protected_required and approval_result != "success":
        reasons.append(
            f"保護パスの変更に対する承認ジョブが success ではありません（result={approval_result!r}）"
        )
    return (not reasons), reasons


def summarize_junit(xml_path: Path) -> dict[str, int]:
    """pytest の JUnit XML を集計する。"""
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    tests = sum(int(s.attrib.get("tests", 0)) for s in suites)
    failures = sum(int(s.attrib.get("failures", 0)) for s in suites)
    errors = sum(int(s.attrib.get("errors", 0)) for s in suites)
    skipped = sum(int(s.attrib.get("skipped", 0)) for s in suites)
    passed = max(0, tests - failures - errors - skipped)
    return {
        "tests": tests,
        "passed": passed,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
    }


def evaluate_junit(
    stats: dict[str, int],
    *,
    min_passed: int,
    max_skipped: int,
) -> tuple[bool, list[str]]:
    """0 件収集・失敗・passed 下限割れ・skip 上限超過を不合格にする。

    レーン別の閾値は ci.yml が渡す（docs/spec/testing.md）。
    """
    reasons: list[str] = []
    if stats["tests"] <= 0:
        reasons.append("収集されたテストが 0 件です")
    if stats["failures"] > 0 or stats["errors"] > 0:
        reasons.append(f"失敗またはエラーがあります（failures={stats['failures']}, errors={stats['errors']}）")
    if stats["passed"] < min_passed:
        reasons.append(f"passed が下限を下回っています（passed={stats['passed']} < min_passed={min_passed}）")
    if stats["skipped"] > max_skipped:
        reasons.append(f"skipped が上限を超えています（skipped={stats['skipped']} > max_skipped={max_skipped}）")
    return (not reasons), reasons


def changed_files_between(base_ref: str, head_ref: str = "HEAD", cwd: Path | None = None) -> list[str]:
    proc = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", f"{base_ref}...{head_ref}"],
        cwd=cwd,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise SystemExit(f"git diff に失敗しました: {err}")
    raw = proc.stdout.decode("utf-8", errors="replace")
    return sorted({normalize_path(p) for p in raw.split("\0") if p})


def _write_github_output(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8", newline="\n") as fh:
        for key, value in values.items():
            fh.write(f"{key}={value}\n")


def _cmd_check_paths(args: argparse.Namespace) -> int:
    if args.files:
        paths = list(args.files)
    elif args.base:
        paths = changed_files_between(args.base, args.head)
    else:
        paths = [line.strip() for line in sys.stdin if line.strip()]
    protected = find_protected_paths(paths)
    has_protected = bool(protected)
    payload = {
        "changed_count": len(paths),
        "protected": has_protected,
        "protected_paths": protected,
    }
    _write_github_output(
        {
            "protected": "true" if has_protected else "false",
            "protected_count": str(len(protected)),
        }
    )
    print(json.dumps(payload, ensure_ascii=False))
    return 0


def _cmd_check_case(args: argparse.Namespace) -> int:
    if args.files:
        paths = list(args.files)
    elif args.base:
        paths = changed_files_between(args.base, args.head)
    else:
        paths = [line.strip() for line in sys.stdin if line.strip()]
    evasions = find_case_evasion_paths(paths)
    print(json.dumps({"ok": not evasions, "case_evasion_paths": evasions}, ensure_ascii=False))
    if evasions:
        print(f"CODEOWNERS 大文字小文字すり抜け候補を検出: {evasions}", file=sys.stderr)
        return 1
    return 0


def _cmd_check_title(args: argparse.Namespace) -> int:
    err = validate_pr_title(args.title)
    if err:
        print(err, file=sys.stderr)
        return 1
    print(f"OK: {args.title.strip()}")
    return 0


def _cmd_check_gate(args: argparse.Namespace) -> int:
    results: dict[str, str] = {}
    for item in args.job:
        if "=" not in item:
            print(f"--job は name=result 形式で指定してください: {item}", file=sys.stderr)
            return 2
        name, result = item.split("=", 1)
        results[name] = result
    ok, reasons = evaluate_gate(
        results,
        protected_required=(args.protected == "true"),
        approval_result=args.approval,
    )
    if ok:
        for name in abandoned_tolerated(results):
            # Actions の画面に注釈として出す。この PR は、そのジョブの検証を経ずに通過する
            print(
                f"::warning title=ci-gate::{name} は runner が割り当てられず実行されませんでした（abandoned）。"
                "この変更は未検証のまま通過します（main への push の CI で動けば、そこで確認されます）"
            )
        print("ci-gate: PASS")
        return 0
    for reason in reasons:
        print(f"ci-gate: FAIL: {reason}", file=sys.stderr)
    return 1


def _cmd_check_junit(args: argparse.Namespace) -> int:
    xml_path = Path(args.xml)
    if not xml_path.is_file():
        print(f"JUnit XML が見つかりません: {xml_path}", file=sys.stderr)
        return 1
    stats = summarize_junit(xml_path)
    ok, reasons = evaluate_junit(stats, min_passed=args.min_passed, max_skipped=args.max_skipped)
    print(json.dumps({"ok": ok, **stats, "reasons": reasons}, ensure_ascii=False))
    if not ok:
        for reason in reasons:
            print(f"junit-gate: FAIL: {reason}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CI ポリシー（保護パス・PR タイトル・JUnit・ci-gate）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_paths = sub.add_parser("check-paths", help="保護パスの変更有無を判定する")
    p_paths.add_argument("--base", help="比較元の git ref（base...head で差分を取る）")
    p_paths.add_argument("--head", default="HEAD", help="比較先の git ref（既定 HEAD）")
    p_paths.add_argument("files", nargs="*", help="明示するファイル一覧（省略時は --base か標準入力）")
    p_paths.set_defaults(func=_cmd_check_paths)

    p_case = sub.add_parser("check-case", help="CODEOWNERS を大文字小文字差ですり抜ける保護パス変更を拒否する")
    p_case.add_argument("--base", help="比較元の git ref（base...head で差分を取る）")
    p_case.add_argument("--head", default="HEAD", help="比較先の git ref（既定 HEAD）")
    p_case.add_argument("files", nargs="*", help="明示するファイル一覧（省略時は --base か標準入力）")
    p_case.set_defaults(func=_cmd_check_case)

    p_title = sub.add_parser("check-title", help="PR タイトルが Conventional Commits か検査する")
    p_title.add_argument("title", help="PR タイトル文字列")
    p_title.set_defaults(func=_cmd_check_title)

    p_gate = sub.add_parser("check-gate", help="ci-gate の集約合否を判定する")
    p_gate.add_argument("--job", action="append", default=[], help="必須ジョブ結果 (name=result)")
    p_gate.add_argument("--protected", choices=("true", "false"), default="false")
    p_gate.add_argument("--approval", default="", help="承認ジョブの結果")
    p_gate.set_defaults(func=_cmd_check_gate)

    p_junit = sub.add_parser("check-junit", help="JUnit XML を検査し、passed 下限と skip 上限を適用する")
    p_junit.add_argument("xml", help="pytest --junitxml の出力ファイル")
    p_junit.add_argument("--min-passed", type=int, required=True, help="最低限必要な passed 件数")
    p_junit.add_argument("--max-skipped", type=int, required=True, help="許容する最大 skipped 件数")
    p_junit.set_defaults(func=_cmd_check_junit)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())
