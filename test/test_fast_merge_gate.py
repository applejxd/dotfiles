"""高速開発ゲート（驚きカード自動トリガー・無菌ツリー再構成・ゴールポスト4種 CODEOWNERS）の単体試験。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline"
MG_PATH = SKILL_DIR / "scripts" / "merge_gate.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


mg = _load("merge_gate_unit", MG_PATH)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout


# --- 出口 2 扉 決定論的 3 色信号機検問 (merge_gate.py) ---


def _init_main_repo(tmp_path: Path, *, base_commits: int = 2) -> Path:
    """GitHub Flow (単一 main) のテスト用ローカル Git リポジトリを初期化する。"""
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(bare))
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(bare))
    (repo / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: initial commit")
    if base_commits >= 2:
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-q", "-m", "docs: add readme")
    _git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def _fake_gitleaks_cmd(tmp_path: Path, *, exit_code: int = 0) -> list[str]:
    """OS 非依存（Windows / POSIX 共通）で動く偽 gitleaks 実行コマンドを返す。"""
    stub = tmp_path / f"fake_gitleaks_{exit_code}.py"
    stub.write_text(f"import sys\nsys.exit({exit_code})\n", encoding="utf-8")
    return [sys.executable, str(stub)]


def test_merge_gate_goalpost_paths_and_non_false_positives():
    assert mg.is_goalpost_path(".github/workflows/app-ci.yml") == "ci_governance"
    assert mg.is_goalpost_path(".github/dependabot.yml") == "ci_governance"
    assert mg.is_goalpost_path(".gitea/workflows/app-ci.yml") == "ci_governance"
    assert mg.is_goalpost_path(".gitattributes") == "ci_governance"
    assert mg.is_goalpost_path(".husky/pre-commit") == "ci_governance"
    assert mg.is_goalpost_path("CODEOWNERS") == "ci_governance"
    assert mg.is_goalpost_path("AGENTS.md") == "ci_governance"
    assert mg.is_goalpost_path("tests/conftest.py") == "test_lint_config"
    assert mg.is_goalpost_path("vitest.config.ts") == "test_lint_config"
    assert mg.is_goalpost_path("uv.lock") == "dependency_lock"
    assert mg.is_goalpost_path("package-lock.json") == "dependency_lock"
    assert mg.is_goalpost_path("pom.xml") == "dependency_lock"
    assert mg.is_goalpost_path("app/build.gradle.kts") == "dependency_lock"
    assert mg.is_goalpost_path("src/App.csproj") == "dependency_lock"
    assert mg.is_goalpost_path(".npmrc") == "dependency_lock"
    assert mg.is_goalpost_path("infra/main.tf") == "deploy_infra"
    assert mg.is_goalpost_path("Dockerfile.prod") == "deploy_infra"

    # 通常ソース・類似名ファイルには誤爆しない
    assert mg.is_goalpost_path("src/clock.py") is None
    assert mg.is_goalpost_path("src/blocklist.ts") is None
    assert mg.is_goalpost_path("src/calc.py") is None
    assert mg.is_goalpost_path("tests/test_calc.py") is None


def test_merge_gate_diff_analysis_reward_hacking_plusplus_cr_and_comments():
    diff = "\n".join(
        [
            "diff --git a/tests/test_a.py b/tests/test_a.py",
            "--- a/tests/test_a.py",
            "+++ b/tests/test_a.py",
            "@@ -1,2 +1,11 @@",
            "-def test_old():",
            "-    assert compute(1) == 2",
            "+# pytest.mark.skip はコメントなので無視",
            "+@pytest.mark.skip(reason='flaky')",
            "+def test_only_tautology():",
            "+    assert True",
            "+    assert 1 == 1",
            "+    assert not False",
            "+    assert x == x",
            "+    self.assertTrue(True)",
            "+++ SECRET_PLUSPLUS_SPACE",
            "+++SECRET_PLUSPLUS_NOSPACE",
            "+prefix\rSECRET_AFTER_CR",
            "diff --git a/tests/test_b.py b/tests/test_b.py",
            "--- a/tests/test_b.py",
            "+++ b/tests/test_b.py",
            "@@ -1,0 +1,4 @@",
            "+def test_extra_1():",
            "+    assert calc(10) == 10",
            "+def test_extra_2():",
            "+    assert calc(20) == 20",
            "diff --git a/scripts/run.sh b/scripts/run.sh",
            "--- a/scripts/run.sh",
            "+++ b/scripts/run.sh",
            "@@ -1,0 +1,4 @@",
            "+# comment: cmd || true",
            "+pytest -q || true",
            "+pytest -q || :",
            "+set +e",
            "diff --git a/web/app.test.ts b/web/app.test.ts",
            "--- a/web/app.test.ts",
            "+++ b/web/app.test.ts",
            "@@ -1,0 +1,2 @@",
            "+// test.skip('comment only')",
            "+it.only('focused', () => { expect(1).toEqual(1); });",
            "diff --git a/crates/core/tests/basic.rs b/crates/core/tests/basic.rs",
            "--- a/crates/core/tests/basic.rs",
            "+++ b/crates/core/tests/basic.rs",
            "@@ -1,0 +1,2 @@",
            "+#[ignore]",
            "+#[test]",
        ]
    )
    raw = (mg.RawDiffEntry("100644", "160000", "M", "vendor/sub", "vendor/sub"),)
    numstat = (mg.NumstatEntry("-", "-", "assets/icon.png"),)
    ana = mg.parse_unified_diff(diff, raw_entries=raw, numstat_entries=numstat)

    # test_a.py の実アサーション減少は test_b.py への追加や各種恒真ダミー水増しで相殺されない
    assert ana.per_file_assertion_decreases == ("tests/test_a.py",)
    assert ana.per_file_test_decreases == ()
    assert len(ana.skip_or_only_hits) == 3  # pytest.mark.skip / it.only / #[ignore]
    assert len(ana.shell_error_mask_hits) == 3  # || true / || : / set +e
    assert ana.has_binary_or_submodule is True

    # BLOCKER-1 回帰: `++ ...` / `++x` / 行中単独 `\r` が脱落せず path 汚染も起きない
    test_a_texts = [al.text for al in ana.added_lines if al.path == "tests/test_a.py"]
    assert "++ SECRET_PLUSPLUS_SPACE" in test_a_texts
    assert "++SECRET_PLUSPLUS_NOSPACE" in test_a_texts
    assert "prefix\rSECRET_AFTER_CR" in test_a_texts
    assert "SECRET_PLUSPLUS_SPACE" not in ana.changed_paths

    # 内蔵拠点パターン走査が `++ ...` / `++x` / `\r` 後の語をすべて捕捉する
    hits, errs = mg.scan_builtin_secrets(
        ana.added_lines,
        ["author <user@corp.example>"],
        changed_paths=("docs/corp-note.md",),
        branch_name="feat/corp-branch",
        extra_patterns=(r"SECRET_PLUSPLUS_SPACE", r"SECRET_PLUSPLUS_NOSPACE", r"SECRET_AFTER_CR", r"corp"),
    )
    assert errs == ()
    assert any(h.startswith("custom_pattern_0:tests/test_a.py:") for h in hits)
    assert any(h.startswith("custom_pattern_1:tests/test_a.py:") for h in hits)
    assert any(h.startswith("custom_pattern_2:tests/test_a.py:") for h in hits)
    assert any(h.endswith(":commit[0]") for h in hits)
    assert any(h.endswith(":path[0]") for h in hits)
    assert any(h.endswith(":branch") for h in hits)

    yellow = mg.diff_analysis_to_yellow_reasons(ana)
    assert "TEST_ASSERTION_DECREASED" in yellow
    assert "TEST_SKIP_OR_XFAIL_INSERTED" in yellow
    assert "SHELL_ERROR_MASK_INSERTED" in yellow
    assert "BINARY_OR_SUBMODULE_DIFF" in yellow


def test_merge_gate_builtin_secrets_no_raw_leak_and_bad_regex_fail_closed():
    fake_tok = "ghp_" + "A" * 36
    fake_key = "-----BEGIN " + "RSA PRIVATE KEY-----"
    lines = (
        mg.AddedLine("src/app.py", 12, f"TOKEN = '{fake_tok}'"),
        mg.AddedLine("src/key.txt", 1, fake_key),
    )
    hits, errs = mg.scan_builtin_secrets(lines, ["normal commit"], extra_patterns=(r"[unclosed",))
    assert len(hits) == 2
    assert all(fake_tok not in h and fake_key not in h for h in hits)
    assert hits[0] == "github_token:src/app.py:12"
    assert hits[1] == "private_key_pem:src/key.txt:1"
    assert errs == ("invalid_forbidden_pattern[0]",)


def test_merge_gate_review_evidence_states():
    sha = "a" * 40
    tree = "b" * 40
    other = "c" * 40

    r_missing = mg.evaluate_review_evidence(None, head_sha=sha, head_tree_hash=tree)
    assert r_missing.review_state == "missing" and r_missing.verification_ok is False

    r_corrupt = mg.evaluate_review_evidence("{broken", head_sha=sha, head_tree_hash=tree)
    assert r_corrupt.review_state == "corrupt"

    # bool を int と誤認しないこと (isinstance(True, int) 罠の防御)
    bool_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": False,
                "reviewed_commit": sha,
                "reviewed_tree_hash": tree,
            },
        }
    )
    assert mg.evaluate_review_evidence(bool_ev, head_sha=sha, head_tree_hash=tree).review_state == "corrupt"

    stale_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": 0,
                "reviewed_commit": other,
                "reviewed_tree_hash": tree,
            },
        }
    )
    assert mg.evaluate_review_evidence(stale_ev, head_sha=sha, head_tree_hash=tree).review_state == "stale"

    rej_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": 1,
                "reviewed_commit": sha,
                "reviewed_tree_hash": tree,
            },
        }
    )
    assert mg.evaluate_review_evidence(rej_ev, head_sha=sha, head_tree_hash=tree).review_state == "rejected"

    ok_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": 0,
                "reviewed_commit": sha,
                "reviewed_tree_hash": tree,
            },
        }
    )
    r_ok = mg.evaluate_review_evidence(ok_ev, head_sha=sha, head_tree_hash=tree)
    assert r_ok.review_state == "matched" and r_ok.verification_ok is True


def test_merge_gate_normalize_pr_state_formats():
    sha = "1" * 40
    # T3 pull_request_read 風 checks dict
    t3_pr = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headSha": sha,
            "baseRefName": "main",
            "visibility": "private",
            "mergeable": "MERGEABLE",
            "checks": {"total": 3, "passed": 3, "failed": 0, "pending": 0},
        }
    )
    st = mg.normalize_pr_state(t3_pr, expected_base_branch="main")
    assert st.ok is True and st.state == "ready_ci_green" and st.visibility == "private" and st.pr_head_sha == sha

    # mergeable / mergeStateStatus / mergeable_state すべて欠落・None は fail-closed (ok=False)
    no_merge = json.dumps({"state": "OPEN", "isDraft": False, "headSha": sha, "mergeable": None, "ci_status": "success"})
    assert mg.normalize_pr_state(no_merge).ok is False

    # チェック 0 件は fail-closed (no_checks)
    zero_pr = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headSha": sha,
            "mergeable": "MERGEABLE",
            "checks": {"total": 0, "passed": 0, "failed": 0, "pending": 0},
        }
    )
    assert mg.normalize_pr_state(zero_pr).state == "no_checks"

    # ci_status=success と checks.failed=1 が矛盾したときは最悪側 (failure) を採用
    conflict_ci = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headSha": sha,
            "mergeable": True,
            "ci_status": "success",
            "checks": {"total": 2, "passed": 1, "failed": 1, "pending": 0},
        }
    )
    assert mg.normalize_pr_state(conflict_ci).ci_status == "failure"

    # REST 形式 (base.repo.private + mergeable_state=behind + base.ref 不一致)
    rest_pr = json.dumps(
        {
            "state": "open",
            "draft": False,
            "head": {"sha": sha},
            "base": {"ref": "develop", "repo": {"private": False}},
            "mergeable_state": "behind",
            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
        }
    )
    st_rest = mg.normalize_pr_state(rest_pr, expected_base_branch="main")
    assert st_rest.ok is True and st_rest.visibility == "public" and st_rest.base_conflict_or_behind is True

    # statusCheckRollup 形式 + CHANGES_REQUESTED + BEHIND
    gh_pr = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headRefOid": sha,
            "mergeStateStatus": "BEHIND",
            "reviewDecision": "CHANGES_REQUESTED",
            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
        }
    )
    st2 = mg.normalize_pr_state(gh_pr)
    assert st2.base_conflict_or_behind is True and st2.changes_requested is True

    # Draft / 破損 JSON
    draft_pr = json.dumps({"state": "OPEN", "isDraft": True, "headSha": sha, "mergeable": True, "ci_status": "success"})
    assert mg.normalize_pr_state(draft_pr).state == "draft_or_closed"
    assert mg.normalize_pr_state("{broken").ok is False


def test_merge_gate_e2e_green_yellow_red_and_monotonic_config(tmp_path):
    repo = _init_main_repo(tmp_path, base_commits=2)
    gl_ok = _fake_gitleaks_cmd(tmp_path, exit_code=0)
    gl_leak = _fake_gitleaks_cmd(tmp_path, exit_code=1)
    gl_err = _fake_gitleaks_cmd(tmp_path, exit_code=2)

    # 保護ブランチ main 直実行は 🔴RED
    code_main, res_main = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_main == 20 and "PROTECTED_OR_DETACHED_BRANCH" in res_main["red_reasons"]

    # 作業枝へ切り替え、機能追加＋テスト追加
    _git(repo, "checkout", "-q", "-b", "feat/mul")
    (repo / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add, mul\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_mul():\n    assert mul(2, 3) == 6\n",
        encoding="utf-8",
    )
    # dirty 状態での stamp-verify は 🔴RED
    code_dirty, _ = mg.run_stamp_verify(cwd=repo, command="pytest -q")
    assert code_dirty == 20

    _git(repo, "add", "src/calc.py", "tests/test_calc.py")
    _git(repo, "commit", "-q", "-m", "feat: add mul")
    head_sha = _git(repo, "rev-parse", "HEAD").strip().lower()

    # 1. 証跡なしは TREE_HASH_MISMATCH (赤) + REVIEW_EVIDENCE_MISSING (黄) -> 🔴RED
    code1, res1 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code1 == 20 and "TREE_HASH_MISMATCH" in res1["red_reasons"]

    # 2. stamp-verify のみ -> 独立 reviewer 未作成で 🟡YELLOW
    assert mg.run_stamp_verify(cwd=repo, command="pytest -q")[0] == 0
    code2, res2 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code2 == 10 and res2["yellow_reasons"] == ["REVIEW_EVIDENCE_MISSING"]

    # 3. record-review (approve, HEAD) -> Private 帯で 🟢GREEN
    assert mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_sha, blocking_findings=0)[0] == 0
    code3, res3 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code3 == 0 and res3["verdict"] == "green" and res3["red_reasons"] == [] and res3["yellow_reasons"] == []

    # 4. pre-merge: PR JSON 正常＋CI 緑＋expectedHeadSha 一致 -> 🟢GREEN
    pr_file = repo / ".tmp" / "review" / "pr.json"
    pr_file.parent.mkdir(parents=True, exist_ok=True)
    pr_file.write_text(
        json.dumps(
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "visibility": "private",
                "mergeable": "MERGEABLE",
                "checks": {"total": 2, "passed": 2, "failed": 0, "pending": 0},
            }
        ),
        encoding="utf-8",
    )
    code4, res4 = mg.run_door_check(
        door="pre-merge",
        cwd=repo,
        expected_head_sha=head_sha,
        pr_json_path=".tmp/review/pr.json",
        gitleaks_cmd=gl_ok,
    )
    assert code4 == 0 and res4["verdict"] == "green"

    # 5. pre-merge: expectedHeadSha 不一致 -> 🔴RED
    code5, res5 = mg.run_door_check(
        door="pre-merge",
        cwd=repo,
        expected_head_sha="0" * 40,
        pr_json_path=".tmp/review/pr.json",
        gitleaks_cmd=gl_ok,
    )
    assert code5 == 20 and "HEAD_SHA_MISMATCH" in res5["red_reasons"]

    # 6. gitleaks 検出 / 異常終了はどちらも 🔴RED (fail-closed)
    code_gl1, res_gl1 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_leak)
    assert code_gl1 == 20 and "SECRET_DETECTED" in res_gl1["red_reasons"]
    code_gl2, res_gl2 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_err)
    assert code_gl2 == 20 and "SECRET_SCANNER_ERROR" in res_gl2["red_reasons"]

    # 7. 単調強化: git config で public / requirePeerReview を立てると CLI --visibility private でも弱体化不可
    _git(repo, "config", "--local", "mergegate.visibility", "public")
    _git(repo, "config", "--local", "mergegate.requirePeerReview", "true")
    code7, res7 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code7 == 10
    assert "PUBLIC_OR_UNKNOWN_VISIBILITY" in res7["yellow_reasons"]
    assert "PEER_REVIEW_REQUIRED" in res7["yellow_reasons"]

    # 8. CLI 最外殻 fail-closed: 不正引数・リポ外パス脱出も JSON を返して exit 20
    assert mg.main(["unknown-cmd"]) == 20
    code_esc, res_esc = mg.run_door_check(
        door="pre-open", cwd=repo, evidence="../../outside.json", visibility="private", gitleaks_cmd=gl_ok
    )
    assert code_esc == 20 and "INPUT_OR_TOOL_ERROR" in res_esc["red_reasons"]


def test_merge_gate_e2e_day_zero_git_mv_tmp_tracked_drift_stale_and_cli_subcommands(tmp_path, capsys):
    repo = _init_main_repo(tmp_path, base_commits=1)
    gl_ok = _fake_gitleaks_cmd(tmp_path, exit_code=0)

    # Day-0 (base 履歴 1 コミット) + CLI main() 経由の stamp-verify / record-review 回帰確認
    _git(repo, "checkout", "-q", "-b", "feat/day0")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "feat: add sub")
    head1 = _git(repo, "rev-parse", "HEAD").strip().lower()

    assert mg.main(["stamp-verify", "--cwd", str(repo), "--command", "pytest -q"]) == 0
    stamp_out = json.loads(capsys.readouterr().out)
    assert stamp_out["ok"] is True and stamp_out["verified_commit"] == head1

    assert mg.main(["record-review", "--cwd", str(repo), "--verdict", "approve", "--reviewed-commit", head1]) == 0
    rev_out = json.loads(capsys.readouterr().out)
    assert rev_out["ok"] is True and rev_out["reviewed_commit"] == head1

    code_d0, res_d0 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_d0 == 10 and "DAY_ZERO_INITIAL_SETUP" in res_d0["yellow_reasons"]

    # 追加コミットで stale review + tree_hash 不一致 -> 🔴RED
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n# extra\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "chore: touch after review")
    code_stale, res_stale = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_stale == 20
    assert "REVIEW_EVIDENCE_STALE" in res_stale["red_reasons"]
    assert "TREE_HASH_MISMATCH" in res_stale["red_reasons"]

    # git mv でゴールポスト移動 (.github/workflows/app-ci.yml -> docs/moved.txt)
    _git(repo, "checkout", "-q", "main")
    (repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (repo / ".github" / "workflows" / "app-ci.yml").write_text("name: ci\n", encoding="utf-8")
    _git(repo, "add", ".github/workflows/app-ci.yml")
    _git(repo, "commit", "-q", "-m", "ci: add app workflow")
    _git(repo, "push", "-q", "origin", "main")

    _git(repo, "checkout", "-q", "-b", "feat/move-wf")
    (repo / "docs").mkdir(exist_ok=True)
    _git(repo, "mv", ".github/workflows/app-ci.yml", "docs/moved.txt")
    _git(repo, "commit", "-q", "-m", "chore: move workflow")
    head_mv = _git(repo, "rev-parse", "HEAD").strip().lower()
    assert mg.run_stamp_verify(cwd=repo)[0] == 0
    assert mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_mv)[0] == 0
    code_mv, res_mv = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_mv == 10 and "GOALPOST_PATH_TOUCHED" in res_mv["yellow_reasons"]
    assert ".github/workflows/app-ci.yml" in res_mv["metrics"]["goalpost_paths"]

    # .tmp/ 追跡ファイル混入 -> TEMP_ARTIFACT_TRACKED (🔴RED)
    tmp_f = repo / ".tmp" / "leaked.txt"
    tmp_f.parent.mkdir(parents=True, exist_ok=True)
    tmp_f.write_text("secret note\n", encoding="utf-8")
    _git(repo, "add", "-f", ".tmp/leaked.txt")
    _git(repo, "commit", "-q", "-m", "chore: accidentally commit tmp")
    code_tmp, res_tmp = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_tmp == 20 and "TEMP_ARTIFACT_TRACKED" in res_tmp["red_reasons"]

    # base (origin/main) 先進による drift -> BASE_CONFLICT_OR_DRIFT (🔴RED)
    _git(repo, "checkout", "-q", "main")
    (repo / "README.md").write_text("# Updated on main\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "docs: advance main")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "feat/move-wf")
    code_drift, res_drift = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_drift == 20 and "BASE_CONFLICT_OR_DRIFT" in res_drift["red_reasons"]


def test_merge_gate_hardening_tmp_confinement_git_color_and_pre_merge_red_cases(tmp_path):
    """MAJOR-1/3/6 & MINOR-9 回帰: .tmp/ 外書込拒否・破損証跡黙殺禁止・color.ui=always・日本語/CRLF・pre-merge 赤群。"""
    repo = _init_main_repo(tmp_path, base_commits=2)
    gl_ok = _fake_gitleaks_cmd(tmp_path, exit_code=0)

    # ユーザーの git 設定で color.ui=always / diff.noprefix=true を有効にしても diff が盲目化しない
    _git(repo, "config", "--local", "color.ui", "always")
    _git(repo, "config", "--local", "diff.noprefix", "true")
    _git(repo, "checkout", "-q", "-b", "feat/hardening")

    # 日本語パス + CRLF + `++` 始まり行 + 拠点パターン
    jp_path = repo / "src" / "日本語メモ.txt"
    jp_path.write_bytes(b"line1\r\n++ secret_marker_line\r\n")
    _git(repo, "add", "src/日本語メモ.txt")
    _git(repo, "commit", "-q", "-m", "feat: add utf8 crlf file")
    head_sha = _git(repo, "rev-parse", "HEAD").strip().lower()

    # MAJOR-6: .tmp/ 外（管理ファイルや .pi/ 配下）への evidence 書込・読取を物理拒否
    with pytest.raises(mg.GateCollectorError, match=r"\.tmp/"):
        mg.run_stamp_verify(cwd=repo, evidence=".pi/config.json")
    with pytest.raises(mg.GateCollectorError, match=r"\.tmp/"):
        mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_sha, evidence="README.md")
    code_out, res_out = mg.run_door_check(
        door="pre-open", cwd=repo, evidence="README.md", visibility="private", gitleaks_cmd=gl_ok
    )
    assert code_out == 20 and "INPUT_OR_TOOL_ERROR" in res_out["red_reasons"]

    # MAJOR-6: 破損した既存 evidence.json は黙って上書きせず拒否
    bad_ev = repo / ".tmp" / "review" / "broken.json"
    bad_ev.parent.mkdir(parents=True, exist_ok=True)
    bad_ev.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(mg.GateCollectorError, match="破損"):
        mg.run_stamp_verify(cwd=repo, evidence=".tmp/review/broken.json")

    # MAJOR-1 + BLOCKER-1: color.ui=always / diff.noprefix=true 下でも `++` 行を秘密走査で捕捉
    _git(repo, "config", "--local", "--add", "mergegate.forbiddenPattern", "secret_marker_line")
    assert mg.run_stamp_verify(cwd=repo)[0] == 0
    assert mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_sha)[0] == 0
    code_sec, res_sec = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_sec == 20 and "SECRET_DETECTED" in res_sec["red_reasons"]
    _git(repo, "config", "--local", "--unset-all", "mergegate.forbiddenPattern")

    # pre-merge 個別赤ケース群: CI 失敗 / Draft / CHANGES_REQUESTED / mergeable=None / baseRefName 不一致
    pr_path = repo / ".tmp" / "review" / "pr-case.json"
    cases = [
        (
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "mergeable": "MERGEABLE",
                "checks": {"total": 1, "passed": 0, "failed": 1, "pending": 0},
            },
            "CI_NOT_GREEN",
        ),
        (
            {"state": "OPEN", "isDraft": True, "headSha": head_sha, "mergeable": "MERGEABLE", "ci_status": "success"},
            "PR_NOT_OPEN_OR_DRAFT",
        ),
        (
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "mergeable": "MERGEABLE",
                "ci_status": "success",
                "reviewDecision": "CHANGES_REQUESTED",
            },
            "REVIEW_REJECTED",
        ),
        (
            {"state": "OPEN", "isDraft": False, "headSha": head_sha, "mergeable": None, "ci_status": "success"},
            "INPUT_OR_TOOL_ERROR",
        ),
        (
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "baseRefName": "develop",
                "mergeable": "MERGEABLE",
                "ci_status": "success",
            },
            "BASE_CONFLICT_OR_DRIFT",
        ),
    ]
    for payload, expected_reason in cases:
        pr_path.write_text(json.dumps(payload), encoding="utf-8")
        code_pm, res_pm = mg.run_door_check(
            door="pre-merge",
            cwd=repo,
            expected_head_sha=head_sha,
            pr_json_path=".tmp/review/pr-case.json",
            visibility="private",
            gitleaks_cmd=gl_ok,
        )
        assert code_pm == 20, f"expected RED for {expected_reason}: {res_pm}"
        assert expected_reason in res_pm["red_reasons"], res_pm

    # MAJOR-4: PR JSON に解釈不能な visibility がある場合、CLI --visibility private で上書きされない (unknown 維持 -> 黄)
    pr_path.write_text(
        json.dumps(
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "visibility": "weird-org-vis",
                "mergeable": "MERGEABLE",
                "ci_status": "success",
            }
        ),
        encoding="utf-8",
    )
    code_vis, res_vis = mg.run_door_check(
        door="pre-merge",
        cwd=repo,
        expected_head_sha=head_sha,
        pr_json_path=".tmp/review/pr-case.json",
        visibility="private",
        gitleaks_cmd=gl_ok,
    )
    assert code_vis == 10 and "PUBLIC_OR_UNKNOWN_VISIBILITY" in res_vis["yellow_reasons"]
