"""scripts/ci_policy.py（保護パス判定・PR タイトル検証・ci-gate 集約判定）の試験。"""

from __future__ import annotations

import importlib.util
import itertools
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ci_policy.py"

_spec = importlib.util.spec_from_file_location("ci_policy", SCRIPT)
assert _spec is not None and _spec.loader is not None
policy = importlib.util.module_from_spec(_spec)
sys.modules["ci_policy"] = policy
_spec.loader.exec_module(policy)


@pytest.mark.parametrize(
    "path",
    [
        ".github/CODEOWNERS",
        ".github/workflows/ci.yml",
        ".github/workflows/nested/release.yml",
        ".gitleaks.toml",
        ".gitleaksignore",
        ".github/tachy.toml",
        "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy_cli.py",
        "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy/auth.py",
        "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy/nested/x.py",
        "home/.chezmoitemplates/modify_pi_permission_config.py.tmpl",
        ".pi/extensions/pi-permission-system/config.json",
        ".pi/extensions/pi-permission-system/config.local.json",
        "home/.chezmoitemplates/pi-mcp-servers.toml",
        "home/.chezmoitemplates/pi-permission-policy.json",
        "home/dot_cc-safety-net/rules/dotfiles-guard/rulebook.json",
        "home/dot_config/agents/agentcore_websearch_mcp.py",
        "home/dot_config/dotfiles-ai/private_app.pem.tmpl",
        "home/dot_config/pi-sandbox/runner.toml",
        "home/dot_config/pi-sandbox/handoff.toml",
        "home/dot_local/bin/executable_pib",
        "home/dot_local/bin/executable_pib-shell",
        "home/dot_local/bin/executable_pib-handoff",
        "home/dot_local/bin/executable_khron",
        "home/dot_local/bin/executable_pi-sandbox-runner",
        "home/dot_pi/agent/extensions/pi-permission-system/modify_config.json.py.tmpl",
        "home/dot_pi/agent/local-packages/t3-usage-status/src/index.ts",
        "home/dot_pi/agent/modify_mcp.json.py.tmpl",
        "home/.chezmoiscripts/100_linux/run_once_after_121_ubuntu.sh.tmpl",
        "scripts/gitleaks_prepush.py",
        "home/.chezmoiignore.tmpl",
        "home/.chezmoiremove",
        "scripts/chezmoi_safe_update.py",
        "scripts/ci_policy.py",
        "home/dot_pi/agent/extensions/../extensions/x.py",
        "CODEOWNERS",
        "docs/CODEOWNERS",
        ".github/workflows/sample.txt",
        ".github/actions/sample.txt",
        ".pi/extensions/pi-permission-system/sample.txt",
        "home/dot_cc-safety-net/sample.txt",
        "home/dot_config/pi-sandbox/sample.txt",
        "home/dot_local/bin/executable_pib-new",
        "home/dot_pi/agent/extensions/sample.txt",
        "home/dot_pi/agent/local-packages/sample.txt",
        "home/dot_config/dotfiles-ai/sample.txt",
        "home/dot_config/git/hooks/sample.txt",
        "home/.chezmoiscripts/sample.txt",
        "home/dot_local/bin/executable_tachy",
        "home/dot_local/bin/tachy.cmd",
        "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy/sample.txt",
        "home/dot_agents/skills/ai-pr-pipeline/scripts/merge_gate.py",
        "home/.chezmoi.toml.tmpl",
        "home/.chezmoitemplates/modify_pi_stock_settings.py.tmpl",
        "home/dot_pi/agent/modify_settings.json.py.tmpl",
        ".pre-commit-config.yaml",
        "home/dot_pi/agent/agents/worker.md",
        ".chezmoiroot",
        "mise.toml",
        "home/.chezmoiexternal.toml.tmpl",
        "scripts/isolated_smoke.py",
        "scripts/clean_stale_source.py",
        "scripts/fleet_update.py",
        "home/.chezmoitemplates/pi-stock-packages",
        "home/.chezmoitemplates/powershell/nested/a.ps1.tmpl",
        "home/dot_config/git/config.tmpl",
        "home/create_dot_gitconfig",
        "home/dot_config/shell/shellrc.sh.tmpl",
        "home/dot_config/mise/config.toml.tmpl",
        "home/dot_local/bin/executable_krun",
        "home/dot_local/bin/krun.cmd",
        "home/dot_local/share/zsh/site-functions/_krun",
        "home/dot_local/bin/executable_pi-t3",
        "home/dot_local/bin/pi-t3.cmd",
        "home/dot_local/bin/executable_zeno-server-wrapper",
        "home/dot_local/bin/executable_pib-handoff/child",
        "home/dot_local/bin/executable_pibfoo",
        # Windows パス区切り・大文字小文字・./ 付きでもすり抜けないこと
        r".github\workflows\ci.yml",
        "HOME/.chezmoitemplates/PI-PERMISSION-POLICY.JSON",
        "./home/.chezmoitemplates/pi-permission-policy.json",
        "home/dot_pi/agent/extensions/../extensions/x.py",
    ],
)
def test_protected_paths_are_detected(path: str):
    assert policy.is_protected_path(path), path


@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        "README.md",
        "home/dot_vimrc",
        "home/dot_agents/skills/formal-verify/SKILL.md",
        ".agents/skills/dotfiles-ops/SKILL.md",
        "home/dot_pi/agent/prompts/fleet.md",
        "home/dot_pi/agent/AGENTS.md.tmpl",
        "docs/spec/development.md",
        "docs/adr/0044-github-app-auto-merge-and-3os-ci.md",
        ".gitattributes",
        ".python-version",
        "pyproject.toml",
        "home/.chezmoiignore.tmpl.backup",
        "home/.chezmoiremove.backup",
        "home/dot_config/ai-pr/private_gitea-bot.token.tmpl",
        "home/dot_config/ai-pr/private_profiles.json.tmpl",
        "scripts/agents/validate_mcp.py",
        "scripts/agents/validate_skills.py",
        "scripts/check_staged_drop.py",
        "scripts/lint_templates.py",
        "scripts/pi_sandbox_selftest.py",
        "scripts/verify.py",
        "scripts/verify_stamp.py",
        "scripts/isolated_smoke.py.backup",
        "scripts/chezmoi_safe_update.py.backup",
        "test/agents/agents_common.py",
        "test/test_verify.py",
        "test/test_verify_stamp.py",
        "test/test_pi_permission_decisions.py",
        "test/agents/pi_stock/permission_cases.json",
        "test/test_pi_sandbox_runner.py",
        "test/test_pi_sandbox_toggle.py",
        "test/test_pib_handoff.py",
        "test/test_ci_policy.py",
        "test/test_isolated_smoke.py",
        "test/test_chezmoi_safe_update.py",
        "home/dot_local/bin-old/x",
        "home/dot_local/share/zsh/site-functions/_krun.bak",
        "home/dot_config/agents-old/x.py",
        "home/dot_config/mise-old/config.toml.tmpl",
        "home/.chezmoitemplates/powershell-old/x",
        ".github/actions-old/x",
        "home/dot_pi/agent/agents-old/worker.md",
        "docs/codeowners-not-a-candidate",
    ],
)
def test_non_protected_paths_allow_auto_merge(path: str):
    assert not policy.is_protected_path(path), path


@pytest.mark.parametrize(
    "title",
    [
        "fix(vim): SSH 経由では unnamedplus を無効にする",
        "feat: 3 OS CI と ci-gate を追加する",
        "docs(adr): ADR-0044 を起票する",
        "chore(deps)!: Python を 3.13 に固定する",
    ],
)
def test_valid_conventional_titles_pass(title: str):
    assert policy.validate_pr_title(title) is None


@pytest.mark.parametrize(
    ("title", "reason_fragment"),
    [
        ("", "空です"),
        ("Update dot_vimrc", "Conventional Commits"),
        ("fix(vim): 末尾ピリオドあり.", "ピリオド"),
        ("fix(vim): " + "a" * 70, "文字以内"),
        ("fix(vim): 1行目\n2行目", "改行"),
        ("unknown: 未知のタイプ", "Conventional Commits"),
    ],
)
def test_invalid_titles_are_rejected(title: str, reason_fragment: str):
    reason = policy.validate_pr_title(title)
    assert reason is not None and reason_fragment in reason


def test_evaluate_gate_requires_strict_success_and_blocks_skipped():
    base = {"static": "success", "linux": "success", "windows": "success", "macos": "success"}
    assert policy.evaluate_gate(base, protected_required=False)[0] is True

    # 依存ジョブが skipped / cancelled / failure なら絶対に通過させない
    for bad in ("skipped", "cancelled", "failure", ""):
        broken = dict(base, windows=bad)
        ok, reasons = policy.evaluate_gate(broken, protected_required=False)
        assert ok is False
        assert any("windows" in r for r in reasons)

    # 保護パス変更があるときは承認ジョブの success が必須
    ok, reasons = policy.evaluate_gate(base, protected_required=True, approval_result="skipped")
    assert ok is False
    assert any("承認" in r for r in reasons)

    ok, _ = policy.evaluate_gate(base, protected_required=True, approval_result="success")
    assert ok is True


GATE_JOBS = ("policy", "static", "linux", "windows", "macos")
GATE_RESULTS = ("success", "failure", "cancelled", "skipped", "abandoned", "")


def _gate_oracle(jobs: dict[str, str], protected: bool, approval: str | None) -> bool:
    """実装と独立に書いた期待値: 全ジョブが success（macos だけは abandoned も可）、保護パスなら承認が success。"""
    jobs_ok = all(r == "success" or (r == "abandoned" and n == "macos") for n, r in jobs.items())
    return jobs_ok and (not protected or approval == "success")


def test_evaluate_gate_exhaustive_small_scope_matches_the_oracle():
    """5 ジョブ × 6 結果 × （保護なし / 保護あり × 承認 6 結果）を全数で確かめる（約 5.4 万通り）。"""
    approvals = [(False, None)] + [(True, a) for a in GATE_RESULTS]
    count = 0
    for combo in itertools.product(GATE_RESULTS, repeat=len(GATE_JOBS)):
        jobs = dict(zip(GATE_JOBS, combo, strict=True))
        for protected, approval in approvals:
            ok, reasons = policy.evaluate_gate(jobs, protected_required=protected, approval_result=approval)
            assert ok is _gate_oracle(jobs, protected, approval), (jobs, protected, approval)
            assert (not reasons) is ok  # 合格なら理由なし、不合格なら必ず理由がある
            count += 1
    assert count == len(GATE_RESULTS) ** len(GATE_JOBS) * len(approvals)


def test_gate_tolerates_only_an_abandoned_macos():
    base = {"policy": "success", "static": "success", "linux": "success", "windows": "success"}
    # macOS の runner が割り当てられなかった（abandoned）だけなら通す。未検証なので、警告の対象にもなる
    jobs = dict(base, macos="abandoned")
    assert policy.evaluate_gate(jobs, protected_required=False)[0] is True
    assert policy.abandoned_tolerated(jobs) == ["macos"]
    # 他の OS・静的検査・policy の割り当て失敗は通さない（主力の検証が欠けるため）
    for name in ("policy", "static", "linux", "windows"):
        ok, reasons = policy.evaluate_gate(dict(jobs, **{name: "abandoned"}), protected_required=False)
        assert ok is False
        assert any(name in r for r in reasons)
    # macOS でも、本物の失敗・取り消し・skipped は通さない
    for bad in ("failure", "cancelled", "skipped", ""):
        assert policy.evaluate_gate(dict(base, macos=bad), protected_required=False)[0] is False
    # 後続の push による取り消し（全ジョブが cancelled）は、割り当て失敗ではない
    assert policy.evaluate_gate(dict.fromkeys(GATE_JOBS, "cancelled"), protected_required=False)[0] is False
    # 保護パスの承認ジョブは、abandoned でも通さない
    ok, _ = policy.evaluate_gate(jobs, protected_required=True, approval_result="abandoned")
    assert ok is False
    # success だけの結果は、警告の対象にならない
    assert policy.abandoned_tolerated(dict(base, macos="success")) == []


def test_cli_check_gate_warns_about_an_abandoned_macos(capsys):
    argv = ["check-gate", "--job", "linux=success", "--job", "macos=abandoned", "--protected", "false"]
    assert policy.main(argv) == 0
    out = capsys.readouterr().out
    assert "::warning title=ci-gate::macos" in out
    assert "ci-gate: PASS" in out
    assert policy.main(["check-gate", "--job", "linux=abandoned", "--job", "macos=success", "--protected", "false"]) == 1
    # 全部 success なら、警告は出さない
    capsys.readouterr()
    assert policy.main(["check-gate", "--job", "linux=success", "--job", "macos=success", "--protected", "false"]) == 0
    assert "::warning" not in capsys.readouterr().out


def test_cli_check_paths_writes_github_output(tmp_path, monkeypatch, capsys):
    out_file = tmp_path / "gh_out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    rc = policy.main(["check-paths", "home/dot_vimrc", "home/dot_pi/agent/extensions/foo.py"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["protected"] is True
    assert payload["protected_paths"] == ["home/dot_pi/agent/extensions/foo.py"]
    assert "protected=true\n" in out_file.read_text(encoding="utf-8")


def test_cli_check_gate_exit_codes():
    assert (
        policy.main(
            [
                "check-gate",
                "--job",
                "static=success",
                "--job",
                "linux=success",
                "--protected",
                "false",
            ]
        )
        == 0
    )
    assert (
        policy.main(
            [
                "check-gate",
                "--job",
                "static=success",
                "--job",
                "linux=skipped",
                "--protected",
                "false",
            ]
        )
        == 1
    )
    assert (
        policy.main(
            [
                "check-gate",
                "--job",
                "static=success",
                "--protected",
                "true",
                "--approval",
                "skipped",
            ]
        )
        == 1
    )


def test_junit_gate_rejects_zero_tests_and_excessive_skips(tmp_path):
    ok_xml = tmp_path / "ok.xml"
    ok_xml.write_text('<testsuites><testsuite tests="10" failures="0" errors="0" skipped="1"/></testsuites>', encoding="utf-8")
    assert policy.main(["check-junit", str(ok_xml), "--min-passed", "9", "--max-skipped", "1"]) == 0
    assert policy.main(["check-junit", str(ok_xml), "--min-passed", "10", "--max-skipped", "1"]) == 1
    assert policy.main(["check-junit", str(ok_xml), "--min-passed", "1", "--max-skipped", "0"]) == 1

    empty_xml = tmp_path / "empty.xml"
    empty_xml.write_text('<testsuites><testsuite tests="0" failures="0" errors="0" skipped="0"/></testsuites>', encoding="utf-8")
    assert policy.main(["check-junit", str(empty_xml), "--min-passed", "0", "--max-skipped", "0"]) == 1


def test_codeowners_covers_every_ci_policy_rule_and_blocks_case_evasion():
    """`.github/CODEOWNERS` が ci_policy の全保護規則を覆い、大文字小文字すり抜けも検出できること。"""
    import fnmatch

    co = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in co.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    patterns = [ln.split()[0] for ln in lines]
    assert "*" not in patterns
    assert "/CODEOWNERS" in patterns
    assert "/docs/CODEOWNERS" in patterns

    def matches_codeowners(rel_path: str) -> bool:
        for pat in patterns:
            p = pat.lstrip("/")
            if p.endswith("/"):
                if rel_path.startswith(p):
                    return True
            elif len(rel_path.split("/")) == len(p.split("/")) and fnmatch.fnmatchcase(rel_path, p):
                return True
        return False

    # PROTECTED_EXACT_CASED / PROTECTED_PREFIXES_CASED / PROTECTED_PATTERNS_CASED の全代表例が一致すること
    samples = list(policy.PROTECTED_EXACT_CASED)
    samples.extend(f"{prefix}sample.txt" for prefix in policy.PROTECTED_PREFIXES_CASED)
    samples.extend(
        [
            "home/dot_local/bin/executable_pib",
            "home/dot_local/bin/executable_pib-shell",
            "home/dot_local/bin/executable_pib-handoff",
        ]
    )
    missing = [s for s in samples if not matches_codeowners(s)]
    assert not missing, f"CODEOWNERS に漏れている保護パス: {missing}"

    # 大文字小文字すり抜け検知（Windows/macOS の大文字小文字非区別チェックアウト対策）
    assert policy.find_case_evasion_paths(
        ["Home/.chezmoiscripts/x.sh", "Scripts/ci_policy.py", ".GitHub/CODEOWNERS", "home/.chezmoiscripts/ok.sh", "Docs/a.md"]
    ) == [".GitHub/CODEOWNERS", "Home/.chezmoiscripts/x.sh", "Scripts/ci_policy.py"]
    assert policy.main(["check-case", "home/.chezmoiscripts/ok.sh", "README.md"]) == 0
    assert policy.main(["check-case", "Home/.chezmoiscripts/evil.sh"]) == 1


# ci_policy の正規表現（PROTECTED_PATTERNS_CASED）が表す CODEOWNERS のグロブ。正規表現を足したら、ここにも足す。
CI_POLICY_PATTERN_GLOBS: dict[str, str] = {}


def test_codeowners_and_ci_policy_entries_match_in_both_directions():
    """`.github/CODEOWNERS` と `scripts/ci_policy.py` の保護パスが、双方向に一致する（片側だけの追加を検出する）。"""
    lines = [
        ln.strip() for ln in (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    assert all(ln.startswith("/") for ln in lines), "保護パスはリポジトリの根を基準にする"
    owners = {ln.split()[0].removeprefix("/") for ln in lines}
    assert len(owners) == len(lines), "CODEOWNERS に重複したパターンがあります"

    policy_regexes = {p.pattern for p in policy.PROTECTED_PATTERNS_CASED}
    assert policy_regexes == set(CI_POLICY_PATTERN_GLOBS), "ci_policy の正規表現と、このテストのグロブ対応表がずれています"
    policy_tokens = set(policy.PROTECTED_EXACT_CASED) | set(policy.PROTECTED_PREFIXES_CASED)
    policy_tokens |= set(CI_POLICY_PATTERN_GLOBS.values())

    assert owners == policy_tokens
    assert len(owners) == 74
    assert f"保護核の {len(owners)} パターン" in (ROOT / "docs/spec/automation-pipeline.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("token", sorted(co_token for co_token in (
    *policy.PROTECTED_EXACT_CASED, *policy.PROTECTED_PREFIXES_CASED, *CI_POLICY_PATTERN_GLOBS.values()
)))
def test_every_protected_path_rejects_case_evasion(token):
    path = token + "nested/file" if token.endswith("/") else token.replace("*", "worker")
    assert policy.is_protected_path_exact_case(path)
    # 保護対象部分の全 1 文字大小反転と全反転を、全パターンで走査する。
    variants = {path.swapcase()}
    for i, char in enumerate(token.partition("*")[0]):
        if char.swapcase() != char:
            variants.add(path[:i] + char.swapcase() + path[i + 1 :])
    assert policy.find_case_evasion_paths([path, *variants]) == sorted(variants)


def test_ci_workflow_structure_keeps_always_gate_and_trusted_base():
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    jobs = wf["jobs"]
    gate = jobs["ci-gate"]
    assert gate["if"] == "always()"
    expected_needs = set(jobs.keys()) - {"ci-gate"}
    assert set(gate["needs"]) == expected_needs
    checkout_step = gate["steps"][0]
    assert "pull_request.base.sha" in checkout_step["with"]["ref"]
    # policy ジョブが base コミットの ci_policy.py を取り出していること
    policy_script = "\n".join(str(s.get("run", "")) for s in jobs["policy"]["steps"])
    assert 'git show "${BASE_SHA}:scripts/ci_policy.py"' in policy_script
    assert "git ls-tree" in policy_script
    assert "gitleaks git --log-opts" in policy_script


def test_ci_runs_on_main_push_and_keeps_each_os_verification():
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    assert workflow["on"]["push"]["branches"] == ["main"]
    assert "pull_request" in workflow["on"]

    exp_test = "home/dot_agents/skills/experiment-runner/tests/test_exp.py"
    common = {
        "test/agents/",
        "test/test_chezmoi_deploy_boundary_formal.py",
        "test/test_claude_config_modify.py",
        "test/test_codex_config_modify.py",
        "test/test_krun.py",
        "test/test_t3code_settings.py",
        "test/test_tachy_codeowners_formal.py",
        exp_test,
    }
    required_targets = {
        "linux": {"test/", exp_test},
        "windows": common | {"test/test_powershell_functions.py", "test/test_wsl_persistence.py"},
        "macos": common | {"test/test_bootstrap_scripts.py", "test/test_shell_startup.py"},
    }
    budgets = {"linux": (3500, 120), "windows": (1800, 80), "macos": (1900, 75)}
    for lane, (min_passed, max_skipped) in budgets.items():
        scripts = [s.get("run", "") for s in workflow["jobs"][lane]["steps"]]
        junit = next(i for i, script in enumerate(scripts) if "check-junit" in script)
        pytest_step, _, gate_flags = scripts[junit].partition("check-junit")
        targets = set(re.findall(r"\b(?:test|home)/\S*", pytest_step))
        assert required_targets[lane] <= targets, (lane, required_targets[lane] - targets)
        assert all((ROOT / path).exists() for path in targets), (lane, targets)
        assert gate_flags.split()[-4:] == ["--min-passed", str(min_passed), "--max-skipped", str(max_skipped)]

        temp = "$env:RUNNER_TEMP" if lane == "windows" else "$RUNNER_TEMP"
        assert scripts[junit + 1] == (
            f'uv run --python 3.13 --no-project python scripts/isolated_smoke.py isolate --work-dir "{temp}"'
        )
