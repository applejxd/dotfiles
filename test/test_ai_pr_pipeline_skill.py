"""home/dot_agents/skills/ai-pr-pipeline/scripts/ai_pr_cli.py と pre-receive hook の単体試験（ネットワーク不使用）。"""

from __future__ import annotations

import fnmatch
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline"
SCRIPT = SKILL_DIR / "scripts" / "ai_pr_cli.py"
SANDBOX_SCRIPT = ROOT / "test" / "helpers" / "gitea_sandbox.py"
HOOK_SCRIPT = SKILL_DIR / "assets" / "pre-receive-block-workflows.sh"

_spec = importlib.util.spec_from_file_location("ai_pr_cli", SCRIPT)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
sys.modules["ai_pr_cli"] = cli
_spec.loader.exec_module(cli)

_sbx_spec = importlib.util.spec_from_file_location("gitea_sandbox", SANDBOX_SCRIPT)
assert _sbx_spec is not None and _sbx_spec.loader is not None
sbx = importlib.util.module_from_spec(_sbx_spec)
sys.modules["gitea_sandbox"] = sbx
_sbx_spec.loader.exec_module(sbx)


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


@pytest.mark.parametrize(
    ("url", "hint", "expected"),
    [
        ("https://github.com/applejxd/dotfiles.git", None, ("github", "https", "github.com", "applejxd", "dotfiles")),
        ("git@github.com:applejxd/dotfiles.git", None, ("github", "https", "github.com", "applejxd", "dotfiles")),
        ("https://gitea.example.internal/team/app.git", None, ("gitea", "https", "gitea.example.internal", "team", "app")),
        ("http://127.0.0.1:13088/owner/demo.git", None, ("gitea", "http", "127.0.0.1:13088", "owner", "demo")),
        # SSH の非標準ポート (2222) は HTTP API ホストへ引き継がない
        ("ssh://git@git.corp.local:2222/org/svc.git", "gitea", ("gitea", "https", "git.corp.local", "org", "svc")),
        # ssh.github.com は github.com へ正規化する
        ("ssh://git@ssh.github.com:443/applejxd/dotfiles.git", None, ("github", "https", "github.com", "applejxd", "dotfiles")),
    ],
)
def test_parse_remote_url(url: str, hint: str | None, expected: tuple[str, str, str, str, str]):
    assert cli.parse_remote_url(url, platform_hint=hint) == expected


def test_sanitize_remote_url_strips_userinfo():
    assert cli.sanitize_remote_url("https://bot:supersecret@gitea.local:3000/o/r.git") == "https://gitea.local:3000/o/r.git"
    assert cli.sanitize_remote_url("git@github.com:o/r.git") == "git@github.com:o/r.git"


def test_apply_profile_base_url_overrides_scheme_and_port():
    target = cli.RepoTarget(
        platform="gitea",
        host="git.corp.local",
        scheme="https",
        owner="org",
        repo="svc",
        base_branch="develop",
        remote_url="ssh://git@git.corp.local:2222/org/svc.git",
    )
    updated = cli.apply_profile_base_url(target, {"base_url": "http://127.0.0.1:3000"})
    assert updated.scheme == "http"
    assert updated.host == "127.0.0.1:3000"
    assert updated.api_base == "http://127.0.0.1:3000/api/v1"


@pytest.mark.parametrize("name", ["ai/demo", "ai/fix-1.2_a", "ai/x"])
def test_validate_ai_branch_accepts_valid(name: str):
    assert cli.validate_ai_branch(name) == name


@pytest.mark.parametrize("bad", ["main", "develop", "feature/x", "ai/", "ai/A", "ai/a..b", "ai/a:b", "ai/-x", "ai/x."])
def test_validate_ai_branch_rejects_invalid(bad: str):
    with pytest.raises(cli.AiPrCliError):
        cli.validate_ai_branch(bad)


def test_validate_pr_title():
    assert cli.validate_pr_title("feat(pi): add skill") == "feat(pi): add skill"
    with pytest.raises(cli.AiPrCliError):
        cli.validate_pr_title("update readme")


def test_resolve_platform_profile_prefers_host_then_platform():
    target = cli.RepoTarget(
        platform="gitea",
        host="gitea.local:3000",
        scheme="http",
        owner="o",
        repo="r",
        base_branch="develop",
        remote_url="http://gitea.local:3000/o/r.git",
    )
    profiles = {
        "gitea": {"bot_user": "default-bot", "token": "t1"},
        "hosts": {"gitea.local:3000": {"bot_user": "host-bot", "token": "t2"}},
    }
    assert cli.resolve_platform_profile(target, profiles)["bot_user"] == "host-bot"


def test_mint_auth_rejects_unsafe_bot_user():
    target = cli.RepoTarget("gitea", "gitea.local", "https", "o", "r", "develop", "https://gitea.local/o/r.git")
    with pytest.raises(cli.AiPrCliError):
        cli.mint_auth(target, {"bot_user": 'ai-bot"; id', "token": "tok"})


def _init_repo_with_develop(tmp_path: Path) -> Path:
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "develop", str(bare))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "remote", "add", "origin", str(bare))
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    wf_base = repo / ".github" / "workflows" / "existing.yml"
    wf_base.parent.mkdir(parents=True, exist_ok=True)
    wf_base.write_text("name: existing\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: init")
    _git(repo, "push", "-q", "-u", "origin", "develop")
    _git(repo, "remote", "set-url", "origin", "https://gitea.example.internal/owner/demo.git")
    return repo


def test_submit_dry_run_rejects_workflow_non_ascii_rename_and_actions(tmp_path, capsys):
    repo = _init_repo_with_develop(tmp_path)

    # 1. 通常変更は dry-run 成功
    _git(repo, "checkout", "-q", "-b", "ai/normal-edit")
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "feat: edit a")
    rc = cli.main(["submit", "--cwd", str(repo), "--title", "feat: edit a", "--summary", "s", "--dry-run"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["platform"] == "gitea"
    assert out["changed_count"] == 1

    # 2. 非 ASCII 名の .gitea/workflows/日本語.yml でも quotePath を無効化して拒否
    _git(repo, "checkout", "-q", "-b", "ai/non-ascii-wf", "develop")
    wf = repo / ".gitea" / "workflows" / "日本語.yml"
    wf.parent.mkdir(parents=True, exist_ok=True)
    wf.write_text("name: jp\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ci: add jp workflow")
    rc2 = cli.main(["submit", "--cwd", str(repo), "--title", "ci: add jp workflow", "--summary", "s", "--dry-run"])
    assert rc2 == 1
    assert "ワークフロー定義の変更" in capsys.readouterr().err

    # 3. git mv で .github/workflows/existing.yml を外へリネームしても --no-renames で拒否
    _git(repo, "checkout", "-q", "-b", "ai/rename-wf", "develop")
    (repo / "moved").mkdir()
    _git(repo, "mv", ".github/workflows/existing.yml", "moved/existing.yml")
    _git(repo, "commit", "-q", "-m", "ci: move workflow out")
    rc3 = cli.main(["submit", "--cwd", str(repo), "--title", "ci: move workflow out", "--summary", "s", "--dry-run"])
    assert rc3 == 1
    assert "ワークフロー定義の変更" in capsys.readouterr().err

    # 4. .github/actions/ ローカルアクション変更も拒否
    _git(repo, "checkout", "-q", "-b", "ai/local-action", "develop")
    act = repo / ".github" / "actions" / "my-act" / "action.yml"
    act.parent.mkdir(parents=True, exist_ok=True)
    act.write_text("name: act\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ci: add local action")
    rc4 = cli.main(["submit", "--cwd", str(repo), "--title", "ci: add local action", "--summary", "s", "--dry-run"])
    assert rc4 == 1
    assert "ワークフロー定義の変更" in capsys.readouterr().err


def test_pre_receive_hook_blocks_non_ascii_rename_orphan_and_case_mismatch(tmp_path):
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("sh が見つからない環境")

    bare = tmp_path / "bare.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "develop", str(bare))
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "develop")
    _git(work, "remote", "add", "origin", str(bare))
    (work / "readme.txt").write_text("init\n", encoding="utf-8")
    (work / ".gitea" / "workflows").mkdir(parents=True)
    (work / ".gitea" / "workflows" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "init")
    _git(work, "push", "-q", "-u", "origin", "develop")

    def run_hook(oldrev: str, newrev: str, refname: str, pusher: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, GITEA_PUSHER_NAME=pusher)
        return subprocess.run(
            [sh, str(HOOK_SCRIPT)],
            cwd=bare,
            input=f"{oldrev} {newrev} {refname}\n",
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    zero = "0" * 40

    # 1. 非 ASCII workflow 名 + 大文字小文字違いの bot 名（AI-Bot）でも拒否
    _git(work, "checkout", "-q", "-b", "ai/jp-wf", "develop")
    (work / ".gitea" / "workflows" / "日本語.yml").write_text("name: jp\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "jp wf")
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/tmp-jp")
    sha_jp = _git(bare, "rev-parse", "refs/heads/tmp-jp").strip()
    r1 = run_hook(zero, sha_jp, "refs/heads/ai/jp-wf", "AI-Bot")
    assert r1.returncode != 0

    # 2. workflow の外へのリネームも拒否
    _git(work, "checkout", "-q", "-b", "ai/mv-wf", "develop")
    _git(work, "mv", ".gitea/workflows/ci.yml", "moved.yml")
    _git(work, "commit", "-q", "-m", "mv wf")
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/tmp-mv")
    sha_mv = _git(bare, "rev-parse", "refs/heads/tmp-mv").strip()
    r2 = run_hook(zero, sha_mv, "refs/heads/ai/mv-wf", "ai-bot")
    assert r2.returncode != 0

    # 3. 複数コミットの孤立ブランチ（1 コミット目に workflow、先端は通常ファイル）も ls-tree で拒否
    _git(work, "checkout", "-q", "--orphan", "ai/orphan-wf")
    _git(work, "rm", "-rf", "-q", ".")
    (work / ".gitea" / "workflows").mkdir(parents=True, exist_ok=True)
    (work / ".gitea" / "workflows" / "evil.yml").write_text("name: evil\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "c1 evil")
    (work / "clean.txt").write_text("clean\n", encoding="utf-8")
    _git(work, "add", "clean.txt")
    _git(work, "commit", "-q", "-m", "c2 clean")
    _git(work, "push", "-q", "origin", "HEAD:refs/heads/tmp-orphan")
    sha_or = _git(bare, "rev-parse", "refs/heads/tmp-orphan").strip()
    r3 = run_hook(zero, sha_or, "refs/heads/ai/orphan-wf", "ai-bot")
    assert r3.returncode != 0

    # 4. 人間ユーザー（owner）なら許可
    r4 = run_hook(zero, sha_jp, "refs/heads/human/jp-wf", "owner")
    assert r4.returncode == 0


def test_verify_pr_merged_on_gitea(monkeypatch):
    target = cli.RepoTarget(
        platform="gitea",
        host="gitea.local",
        scheme="https",
        owner="owner",
        repo="demo",
        base_branch="develop",
        remote_url="https://gitea.local/owner/demo.git",
    )

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if "state=open" in url:
            return []
        return [{"number": 7, "merged": True, "head": {"ref": "ai/x", "sha": "deadbeef1234"}}]

    monkeypatch.setattr(cli, "_http_json", fake_http)
    ok, msg = cli._verify_pr_merged_on_remote(target, "ai/x", "deadbeef1234", "token xxx")
    assert ok is True
    assert "PR #7 merged" in msg

    ok2, msg2 = cli._verify_pr_merged_on_remote(target, "ai/x", "different000", "token xxx")
    assert ok2 is False
    assert "見つからない" in msg2


def test_verify_pr_merged_on_gitea_28_4_deleted_head_ref_and_guards(monkeypatch):
    """Gitea 28.4.0 で自動削除後の head.ref=refs/pull/N/head を head.label で照合し、他リポ・他ベースを誤一致しないこと。"""
    target = cli.RepoTarget(
        platform="gitea",
        host="gitea.example.internal",
        scheme="https",
        owner="owner",
        repo="demo",
        base_branch="develop",
        remote_url="https://gitea.example.internal/owner/demo.git",
    )

    # 1. head.ref が refs/pull/3/head に書き換わり head.label が ai/foo のみ残る実機応答
    def fake_http_label_plain(method, url, *, auth_header, accept="application/json", body=None):
        if "state=open" in url:
            return []
        return [
            {
                "number": 3,
                "merged": True,
                "head": {
                    "ref": "refs/pull/3/head",
                    "label": "ai/foo",
                    "sha": "111122223333",
                    "repo": {"full_name": "owner/demo"},
                },
                "base": {"ref": "develop"},
            }
        ]

    monkeypatch.setattr(cli, "_http_json", fake_http_label_plain)
    ok, msg = cli._verify_pr_merged_on_remote(target, "ai/foo", "111122223333", "token xxx")
    assert ok is True
    assert "PR #3 merged" in msg

    # 2. head.label が "<owner>:<branch>" 形式でも照合できる
    def fake_http_label_owner(method, url, *, auth_header, accept="application/json", body=None):
        if "state=open" in url:
            return []
        return [
            {
                "number": 4,
                "merged": True,
                "head": {
                    "ref": "refs/pull/4/head",
                    "label": "owner:ai/foo",
                    "sha": "444455556666",
                },
                "base": {"ref": "develop"},
            }
        ]

    monkeypatch.setattr(cli, "_http_json", fake_http_label_owner)
    ok_owner, msg_owner = cli._verify_pr_merged_on_remote(target, "ai/foo", "444455556666", "token xxx")
    assert ok_owner is True
    assert "PR #4 merged" in msg_owner

    # 3. 別オーナー（フォーク）の PR や別 base ブランチ宛 PR は誤一致しない
    def fake_http_mismatch(method, url, *, auth_header, accept="application/json", body=None):
        if "state=open" in url:
            return []
        return [
            {
                "number": 5,
                "merged": True,
                "head": {
                    "ref": "refs/pull/5/head",
                    "label": "otheruser:ai/foo",
                    "sha": "777788889999",
                    "repo": {"full_name": "otheruser/demo"},
                },
                "base": {"ref": "develop"},
            },
            {
                "number": 6,
                "merged": True,
                "head": {
                    "ref": "refs/pull/6/head",
                    "label": "ai/foo",
                    "sha": "777788889999",
                    "repo": {"full_name": "owner/demo"},
                },
                "base": {"ref": "main"},
            },
        ]

    monkeypatch.setattr(cli, "_http_json", fake_http_mismatch)
    ok_mis, _ = cli._verify_pr_merged_on_remote(target, "ai/foo", "777788889999", "token xxx")
    assert ok_mis is False

    # 4. _fetch_pr_for_branch も同様に削除後 head.label のマージ済み PR を拾える
    monkeypatch.setattr(cli, "_http_json", fake_http_label_plain)
    detail_calls = []

    def fake_detail(t, pr, auth):
        detail_calls.append(pr["number"])
        return {"number": pr["number"], "state": "merged"}

    monkeypatch.setattr(cli, "_gitea_pr_detail", fake_detail)
    pr_res = cli._fetch_pr_for_branch(target, "ai/foo", "token xxx")
    assert pr_res is not None and pr_res["number"] == 3
    assert detail_calls == [3]


def test_init_gitea_check_context_warning_and_apply_notice(tmp_path, capsys, monkeypatch):
    """Gitea の init で単純な --check 値に注意喚起を出し、フル形式なら警告なしになること。"""
    repo = _init_repo_with_develop(tmp_path)

    # 1. 既定（ci-gate）の dry-run で warnings と案内が含まれる（ワイルドカード例が実発行名に一致すること）
    rc1 = cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--dry-run"])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["remote"]["warnings"]
    assert "<workflow名> / <job名> (<event名>)" in out1["remote"]["warnings"][0]
    wildcard_example = "* / ci-gate (pull_request)"
    assert wildcard_example in out1["remote"]["warnings"][0]
    assert fnmatch.fnmatchcase("CI Gate / ci-gate (pull_request)", wildcard_example)
    assert any("<workflow名> / <job名> (<event名>)" in s for s in out1["remote"]["manual_steps"])

    # 2. フル形式・ワイルドカード形式の --check なら warnings なし・payload へそのまま反映
    full_ctx = "CI Gate / ci-gate (pull_request)"
    rc2 = cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--check", full_ctx, "--dry-run"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert "warnings" not in out2["remote"]
    assert out2["remote"]["branch_protection_payload"]["status_check_contexts"] == [full_ctx]

    rc2_wc = cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--check", "*ci-gate*", "--dry-run"])
    assert rc2_wc == 0
    out2_wc = json.loads(capsys.readouterr().out)
    assert "warnings" not in out2_wc["remote"]

    # 3. --apply で単純な ci-gate を渡した場合は stderr に WARNING を表示する
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "owner/demo")
    monkeypatch.setattr(cli, "_apply_gitea_remote", lambda *_a, **_kw: {"branch_protection_action": "created"})
    rc3 = cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--apply"])
    assert rc3 == 0
    captured = capsys.readouterr()
    assert "WARNING:" in captured.err
    assert "ci-gate" in captured.err


def test_init_protect_deduplicates_patterns_github_and_gitea(tmp_path, capsys):
    """tachy init --protect で既定パターンや重複指定を渡しても順序維持で重複排除されること。"""
    # Gitea
    _, gt_content = cli._render_codeowners_content(
        "gitea",
        "owner",
        protect_paths=["AGENTS\\.md", "/CLAUDE\\.md", "secret/.*", "secret/.*"],
    )
    gt_lines = [ln for ln in gt_content.splitlines() if ln and not ln.startswith("#")]
    assert gt_lines.count("AGENTS\\.md @owner") == 1
    assert gt_lines.count("CLAUDE\\.md @owner") == 1
    assert gt_lines.count("secret/.* @owner") == 1
    assert gt_lines[-1] == "secret/.* @owner"

    # GitHub
    _, gh_content = cli._render_codeowners_content(
        "github",
        "owner",
        protect_paths=["AGENTS.md", "/CLAUDE.md", ".github/workflows/", "infra/", "/infra/"],
    )
    gh_lines = [ln for ln in gh_content.splitlines() if ln and not ln.startswith("#")]
    assert gh_lines.count("/AGENTS.md @owner") == 1
    assert gh_lines.count("/CLAUDE.md @owner") == 1
    assert gh_lines.count("/.github/workflows/ @owner") == 1
    assert gh_lines.count("/infra/ @owner") == 1
    assert gh_lines[-1] == "/infra/ @owner"


def test_doctor_gitea_branch_protection_403_handling(tmp_path, capsys, monkeypatch):
    """Gitea doctor で Bot トークン 403 は権限分離正常として警告スキップ、GITEA_OWNER_TOKEN 403 は失敗扱い。"""
    repo = _init_repo_with_develop(tmp_path)
    (repo / "CODEOWNERS").write_text("AGENTS\\.md @owner\n", encoding="utf-8")

    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "bot-tok"}})
    monkeypatch.setattr(cli, "mint_auth", lambda _t, _p: ("ai-bot", "bot-tok", "token bot-tok"))

    seen_bp_auth: list[str] = []

    def fake_http_403(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/repos/owner/demo"):
            return {"allow_squash_merge": True, "default_delete_branch_after_merge": True}
        if url.endswith("/branch_protections"):
            seen_bp_auth.append(auth_header)
            raise cli.AiPrHttpError(
                403,
                f"API GET {url} が失敗しました (HTTP 403): user should be an owner or have admin permission",
            )
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_403)

    # 1. GITEA_OWNER_TOKEN 未指定で 403 → doctor 全体は ok（警告・スキップ表示）
    monkeypatch.delenv("GITEA_OWNER_TOKEN", raising=False)
    rc_bot = cli.main(["doctor", "--cwd", str(repo)])
    assert rc_bot == 0
    out_bot = json.loads(capsys.readouterr().out)
    assert out_bot["ok"] is True
    bp_bot = next(c for c in out_bot["checks"] if c["name"] == "branch-protection")
    assert bp_bot["ok"] is True
    assert bp_bot["skipped"] is True
    assert bp_bot["warning"] is True
    assert "GITEA_OWNER_TOKEN" in bp_bot["detail"]
    assert seen_bp_auth[-1] == "token bot-tok"

    # 2. GITEA_OWNER_TOKEN 指定時に 403 → 権限不足エラーとして doctor 失敗
    monkeypatch.setenv("GITEA_OWNER_TOKEN", "owner-weak-tok")
    rc_owner_403 = cli.main(["doctor", "--cwd", str(repo)])
    assert rc_owner_403 == 1
    out_owner_403 = json.loads(capsys.readouterr().out)
    assert out_owner_403["ok"] is False
    bp_owner_403 = next(c for c in out_owner_403["checks"] if c["name"] == "branch-protection")
    assert bp_owner_403["ok"] is False
    assert "GITEA_OWNER_TOKEN" in bp_owner_403["detail"]
    assert seen_bp_auth[-1] == "token owner-weak-tok"

    # 3. GITEA_OWNER_TOKEN 指定時に 200 で保護ルール検証成功
    def fake_http_ok(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/repos/owner/demo"):
            return {"allow_squash_merge": True, "default_delete_branch_after_merge": True}
        if url.endswith("/branch_protections"):
            assert auth_header == "token owner-strong-tok"
            return [{"rule_name": "develop", "block_on_codeowner_reviews": True}]
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setenv("GITEA_OWNER_TOKEN", "owner-strong-tok")
    monkeypatch.setattr(cli, "_http_json", fake_http_ok)
    rc_ok = cli.main(["doctor", "--cwd", str(repo)])
    assert rc_ok == 0
    out_ok = json.loads(capsys.readouterr().out)
    bp_ok = next(c for c in out_ok["checks"] if c["name"] == "branch-protection")
    assert bp_ok["ok"] is True
    assert "codeowner_reviews=True" in bp_ok["detail"]


def test_run_gitleaks_distinguishes_startup_error_from_secret_leak(tmp_path, monkeypatch, capsys):
    """_run_gitleaks は mise shim 未設定・起動失敗を秘密検出と誤認せず、不在時は stderr 警告付きでスキップする。"""
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/gitleaks" if name == "gitleaks" else None)

    captured_cmds: list[list[str]] = []

    def make_runner(returncode: int, stderr: str = "", stdout: str = ""):
        def _fake_run(cmd, **_kwargs):
            captured_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr)

        return _fake_run

    # 1. 正常終了 (exit 0)
    monkeypatch.setattr(cli.subprocess, "run", make_runner(0))
    cli._run_gitleaks(tmp_path, "develop")
    assert "--exit-code" in captured_cmds[-1]
    assert str(cli._GITLEAKS_LEAK_EXIT_CODE) in captured_cmds[-1]

    # 2. mise shim 既定バージョン未設定（exit 1 + No version is set for shim: gitleaks）は専用案内で失敗
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        make_runner(1, stderr="mise ERROR No version is set for shim: gitleaks"),
    )
    with pytest.raises(cli.AiPrCliError) as exc_mise:
        cli._run_gitleaks(tmp_path, "develop")
    assert "既定バージョンが未設定" in str(exc_mise.value)
    assert "mise use -g" in str(exc_mise.value)
    assert "秘密候補" not in str(exc_mise.value)

    # 3. 一般的な起動失敗（exit 1 + mise ERROR 以外）は実行失敗エラー
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        make_runner(1, stderr="gitleaks: permission denied"),
    )
    with pytest.raises(cli.AiPrCliError) as exc_generic:
        cli._run_gitleaks(tmp_path, "develop")
    assert "gitleaks の実行に失敗しました" in str(exc_generic.value)
    assert "秘密候補" not in str(exc_generic.value)

    # 4. 秘密検出（--exit-code 2）は秘密検出エラー
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        make_runner(cli._GITLEAKS_LEAK_EXIT_CODE, stderr="WRN leaks found: 1"),
    )
    with pytest.raises(cli.AiPrCliError) as exc_leak:
        cli._run_gitleaks(tmp_path, "develop")
    assert "秘密候補を検出しました" in str(exc_leak.value)

    # 5. 仮に exit 2 でも mise ERROR のような起動エラーなら秘密検出と誤認しない
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        make_runner(cli._GITLEAKS_LEAK_EXIT_CODE, stderr="mise ERROR No version is set for shim: gitleaks"),
    )
    with pytest.raises(cli.AiPrCliError) as exc_mise2:
        cli._run_gitleaks(tmp_path, "develop")
    assert "既定バージョンが未設定" in str(exc_mise2.value)
    assert "秘密候補" not in str(exc_mise2.value)

    # 6. PATH 上に gitleaks が全く無い場合は警告を stderr に出してスキップする（fail-open の明示）
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
    cli._run_gitleaks(tmp_path, "develop")
    captured = capsys.readouterr()
    assert "gitleaks が PATH 上に見つからないため" in captured.err


def test_gitea_setup_doc_has_28_4_guidance_and_no_private_host():
    """gitea-setup.md に Gitea 28.4.0 実機知見が汎用表現で含まれ、固有ローカルホスト名を含まないこと。"""
    doc = (SKILL_DIR / "references" / "gitea-setup.md").read_text(encoding="utf-8")
    assert "--user-type Bot" in doc
    assert "ai-bot@example.invalid" in doc
    assert "--random-password" in doc
    assert "generate-access-token" in doc
    assert "<workflow名> / <job名> (<event名>)" in doc
    assert "CI Gate / ci-gate (pull_request)" in doc
    assert "* / ci-gate (pull_request)" in doc
    assert "デッドロック" in doc
    assert "GITEA_OWNER_TOKEN" in doc
    assert "nas.local" not in doc


def test_skill_assets_and_references_exist():
    for rel in (
        "SKILL.md",
        "references/github-setup.md",
        "references/gitea-setup.md",
        "assets/pre-receive-block-workflows.sh",
        "assets/codeowners.github.example",
        "assets/codeowners.gitea.example",
        "scripts/ai_pr_cli.py",
    ):
        assert (SKILL_DIR / rel).is_file(), f"missing {rel}"
    # chezmoi が .tmpl 拡張子を外してしまう事故を防ぐため assets に .tmpl を置かない
    assert not list((SKILL_DIR / "assets").glob("*.tmpl"))
    # クロスプラットフォーム入口 tachy (Unix) / tachy.cmd (Windows) が揃っている
    assert (ROOT / "home" / "dot_local" / "bin" / "executable_tachy").is_file()
    assert (ROOT / "home" / "dot_local" / "bin" / "tachy.cmd").is_file()


def test_init_three_modes_and_tty_guard(tmp_path, capsys, monkeypatch):
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/sample.git")

    # 1. --dry-run: ファイルを生成せずプレビューだけ返す
    rc1 = cli.main(["init", "--cwd", str(repo), "--owner", "applejxd", "--protect", "infra/", "--dry-run"])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["codeowners_status"] == "would_write"
    assert "/infra/ @applejxd" in out1["codeowners_preview"]
    assert not (repo / ".github" / "CODEOWNERS").exists()

    # 2. 既定（ローカル安全生成のみ）: .github/CODEOWNERS を作成、再実行時は既存保護
    rc2 = cli.main(["init", "--cwd", str(repo), "--owner", "applejxd", "--protect", "infra/"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["codeowners_status"] == "written"
    assert out2["remote"]["mode"] == "local-only"
    assert (repo / ".github" / "CODEOWNERS").is_file()

    rc2_again = cli.main(["init", "--cwd", str(repo), "--owner", "applejxd"])
    assert rc2_again == 0
    assert json.loads(capsys.readouterr().out)["codeowners_status"] == "skipped_existing"

    # 3. --apply は非対話（TTY でない）環境では必ず拒否され、CODEOWNERS も書かない
    (repo / ".github" / "CODEOWNERS").unlink()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    rc3 = cli.main(["init", "--cwd", str(repo), "--owner", "applejxd", "--apply"])
    assert rc3 == 1
    assert "対話端末（TTY）" in capsys.readouterr().err
    assert not (repo / ".github" / "CODEOWNERS").exists()

    # 4. --app 等の短縮表記は allow_abbrev=False で拒否される（権限ポリシー迂回防止）
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["init", "--cwd", str(repo), "--app"])
    assert exc_info.value.code == 2


def test_windows_tachy_cmd_preserves_exit_code(tmp_path):
    """Windows の tachy.cmd が py/python 実行時の非ゼロ終了コードを正しく伝搬すること。"""
    if os.name != "nt":
        pytest.skip("Windows 専用試験")
    cmd_file = ROOT / "home" / "dot_local" / "bin" / "tachy.cmd"
    # 擬似 USERPROFILE に実スクリプトを配置して実行
    fake_home = tmp_path / "home"
    target_script = fake_home / ".agents" / "skills" / "ai-pr-pipeline" / "scripts" / "ai_pr_cli.py"
    target_script.parent.mkdir(parents=True)
    shutil.copy2(SCRIPT, target_script)
    env = dict(os.environ, USERPROFILE=str(fake_home))

    # 正常系: --help は exit 0
    p_ok = subprocess.run(
        ["cmd.exe", "/c", str(cmd_file), "--help"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert p_ok.returncode == 0
    assert "tachy" in p_ok.stdout

    # 異常系: 非 git ディレクトリでの detect は非ゼロをそのまま返す（0 に潰れない）
    non_git = tmp_path / "nogit"
    non_git.mkdir()
    p_err = subprocess.run(
        ["cmd.exe", "/c", str(cmd_file), "detect", "--cwd", str(non_git)],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert p_err.returncode != 0


def test_finish_alias_works_like_submit(tmp_path, capsys):
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai/finish-alias")
    (repo / "a.txt").write_text("alias-edit\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "feat: alias test")
    rc = cli.main(["finish", "--cwd", str(repo), "--title", "feat: alias test", "--summary", "s", "--dry-run"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["branch"] == "ai/finish-alias"


def test_promote_requires_tty_and_dispatches_on_confirm(tmp_path, capsys, monkeypatch):
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/dotfiles.git")

    # ネットワークへ出ないよう _summarize_promote_diff をスタブ化（かつ TTY 拒否前には呼ばれないことも検証）
    summary_called = []

    def fake_summary(cwd, from_b, to_b):
        summary_called.append((from_b, to_b))
        return f"origin/{to_b} -> origin/{from_b} (stub)"

    monkeypatch.setattr(cli, "_summarize_promote_diff", fake_summary)

    # 1. 非対話環境（AI/パイプ）は git fetch より前に必ず拒否
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    rc1 = cli.main(["promote", "--cwd", str(repo)])
    assert rc1 == 1
    assert "対話端末（TTY）" in capsys.readouterr().err
    assert summary_called == []

    # 2. 先頭ハイフンの --ref=（git fetch オプション注入）と不正 --workflow は TTY 前に拒否
    rc_opt = cli.main(["promote", "--cwd", str(repo), "--ref=--upload-pack=evil"])
    assert rc_opt == 1
    assert "形式が不正" in capsys.readouterr().err
    rc_wf = cli.main(["promote", "--cwd", str(repo), "--workflow", "../evil.yml"])
    assert rc_wf == 1
    assert "ファイル名のみ" in capsys.readouterr().err

    # 3. 対話 TTY でも owner/repo の確認入力が不一致ならキャンセル
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "wrong/repo")
    rc2 = cli.main(["promote", "--cwd", str(repo), "--dry-run"])
    assert rc2 == 1
    assert "キャンセル" in capsys.readouterr().err

    # 4. 確認入力一致で GitHub dispatch が呼ばれる
    called = {}

    def fake_dispatch(target, workflow, ref, dry_run):
        called.update({"repo": target.full_name, "workflow": workflow, "ref": ref, "dry_run": dry_run})
        return {"dispatched": True, "workflow": workflow, "ref": ref, "dry_run": dry_run}

    monkeypatch.setattr(cli, "_dispatch_github_promote", fake_dispatch)
    monkeypatch.setattr("builtins.input", lambda _prompt: "applejxd/dotfiles")
    rc3 = cli.main(["promote", "--cwd", str(repo), "--dry-run"])
    assert rc3 == 0
    assert called == {"repo": "applejxd/dotfiles", "workflow": "promote-main.yml", "ref": "main", "dry_run": True}


def test_help_is_in_japanese(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "よく使う流れ:" in help_text
    assert "tachy list" in help_text
    assert "tachy status" in help_text
    assert "tachy promote" in help_text
    assert "main 昇格" in help_text

    # list / status のサブコマンドヘルプも日本語で allow_abbrev=False
    for subcmd in ("list", "status"):
        with pytest.raises(SystemExit) as sub_exc:
            cli.build_parser().parse_args([subcmd, "--help"])
        assert sub_exc.value.code == 0
        sub_help = capsys.readouterr().out
        assert "--json" in sub_help
    with pytest.raises(SystemExit) as abbr_exc:
        cli.build_parser().parse_args(["status", "--bra", "ai/demo"])
    assert abbr_exc.value.code == 2


def test_list_offline_fallback_and_worktree_states(tmp_path, capsys, monkeypatch):
    """認証プロファイル無し（オフライン）でもローカル ai/* 枝・worktree・dirty 状態を落とさず表示する。"""
    repo = _init_repo_with_develop(tmp_path)
    monkeypatch.setenv("AI_PR_PROFILES", str(tmp_path / "nonexistent-profiles.json"))
    monkeypatch.setenv("DOTFILES_AI_APP_DIR", str(tmp_path / "nonexistent-legacy"))

    # ai/alpha: worktree 付きで未コミット変更あり
    wt_alpha = repo / ".tmp" / "worktrees" / "alpha"
    wt_alpha.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", "ai/alpha", str(wt_alpha), "develop")
    (wt_alpha / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")

    # ai/beta: ローカル枝のみ（worktree なし）
    _git(repo, "branch", "ai/beta", "develop")

    # テキスト出力
    rc = cli.main(["list", "--cwd", str(wt_alpha)])
    assert rc == 0
    text = capsys.readouterr().out
    assert "リモート PR: 取得不可" in text
    assert "* ai/alpha" in text
    assert "dirty:1" in text
    assert "ai/beta" in text
    assert "wtなし" in text
    assert "pr: (取得不可)" in text

    # JSON 出力
    rc_json = cli.main(["list", "--cwd", str(wt_alpha), "--json"])
    assert rc_json == 0
    data = json.loads(capsys.readouterr().out)
    assert data["pr_error"] is not None
    by_branch = {it["branch"]: it for it in data["items"]}
    assert set(by_branch.keys()) == {"ai/alpha", "ai/beta"}
    assert by_branch["ai/alpha"]["is_current"] is True
    assert by_branch["ai/alpha"]["dirty_count"] == 1
    assert by_branch["ai/beta"]["worktree"] is None
    assert by_branch["ai/beta"]["dirty_count"] is None


def test_list_github_and_all_flag(tmp_path, capsys, monkeypatch):
    """GitHub モックで ai/* 既定一覧と --all での通常ブランチ open PR 統合を検証する。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/dotfiles.git")
    _git(repo, "checkout", "-q", "-b", "ai/feat-one")

    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, "Bearer test-token", None))

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/pulls?state=open&per_page=100"):
            return [
                {
                    "number": 10,
                    "title": "feat: ai one",
                    "html_url": "https://github.com/applejxd/dotfiles/pull/10",
                    "state": "open",
                    "draft": False,
                    "head": {"ref": "ai/feat-one", "sha": "aaa111"},
                    "base": {"ref": "develop"},
                },
                {
                    "number": 11,
                    "title": "chore: normal pr",
                    "html_url": "https://github.com/applejxd/dotfiles/pull/11",
                    "state": "open",
                    "draft": True,
                    "head": {"ref": "feature/human-work", "sha": "bbb222"},
                    "base": {"ref": "develop"},
                },
            ]
        if url.endswith("/pulls/10"):
            return {
                "number": 10,
                "title": "feat: ai one",
                "html_url": "https://github.com/applejxd/dotfiles/pull/10",
                "state": "open",
                "draft": False,
                "mergeable": True,
                "mergeable_state": "blocked",
                "auto_merge": {"merge_method": "squash"},
                "requested_reviewers": [{"login": "applejxd"}],
                "requested_teams": [],
                "head": {"ref": "ai/feat-one", "sha": "aaa111"},
                "base": {"ref": "develop"},
            }
        if url.endswith("/pulls/11"):
            return {
                "number": 11,
                "title": "chore: normal pr",
                "html_url": "https://github.com/applejxd/dotfiles/pull/11",
                "state": "open",
                "draft": True,
                "mergeable": True,
                "mergeable_state": "draft",
                "auto_merge": None,
                "requested_reviewers": [],
                "requested_teams": [],
                "head": {"ref": "feature/human-work", "sha": "bbb222"},
                "base": {"ref": "develop"},
            }
        if "/reviews" in url:
            return []
        if "/check-runs" in url:
            return {"check_runs": [{"name": "ci-gate", "status": "completed", "conclusion": "success"}]}
        if "/status" in url:
            return {"statuses": []}
        if url.endswith("/graphql"):
            return {
                "data": {
                    "repository": {
                        "pullRequest": {"mergeStateStatus": "BLOCKED", "autoMergeRequest": None, "mergeQueueEntry": None}
                    }
                }
            }
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    # 既定（--all なし）: ai/* のみ
    rc1 = cli.main(["list", "--cwd", str(repo), "--json"])
    assert rc1 == 0
    d1 = json.loads(capsys.readouterr().out)
    assert [it["branch"] for it in d1["items"]] == ["ai/feat-one"]
    assert d1["items"][0]["pr"]["number"] == 10
    assert d1["items"][0]["pr"]["checks_summary"]["passed"] == 1

    # --all 付き: 通常ブランチの open PR も含まれる
    rc2 = cli.main(["list", "--cwd", str(repo), "--all"])
    assert rc2 == 0
    text2 = capsys.readouterr().out
    assert "ai/feat-one" in text2
    assert "#10 [blocked / checks: 全成功 (1/1)] feat: ai one" in text2
    assert "feature/human-work" in text2
    assert "remoteのみ" in text2
    assert "#11 [draft / checks: 全成功 (1/1)] chore: normal pr" in text2


def test_status_github_blocked_without_review_decision(tmp_path, capsys, monkeypatch):
    """GitHub で reviewDecision=null でも mergeable_state=blocked + requested_reviewers から承認待ちを表示する。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/dotfiles.git")
    _git(repo, "checkout", "-q", "-b", "ai/protected-change")
    (repo / "a.txt").write_text("updated\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "feat: edit a")

    # 未コミットの workflow 変更も検知できることを確認
    wf = repo / ".github" / "workflows" / "test-wf.yml"
    wf.write_text("name: test\n", encoding="utf-8")

    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, "Bearer test-token", None))

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if "/pulls?" in url and "state=open" in url:
            return [{"number": 42}]
        if url.endswith("/pulls/42"):
            return {
                "number": 42,
                "title": "feat: edit protected file",
                "html_url": "https://github.com/applejxd/dotfiles/pull/42",
                "state": "open",
                "draft": False,
                "mergeable": True,
                "mergeable_state": "blocked",
                "auto_merge": {"merge_method": "squash"},
                "requested_reviewers": [{"login": "applejxd"}],
                "requested_teams": [],
                "head": {"ref": "ai/protected-change", "sha": "abc12345"},
                "base": {"ref": "develop"},
            }
        if url.endswith("/pulls/42/reviews?per_page=100"):
            return [{"user": {"login": "reviewer-bot"}, "state": "COMMENTED"}]
        if "/check-runs" in url:
            return {
                "check_runs": [
                    {"name": "ci-gate", "status": "completed", "conclusion": "success"},
                    {"name": "windows", "status": "in_progress", "conclusion": None},
                ]
            }
        if "/status" in url:
            return {"statuses": []}
        if url.endswith("/graphql"):
            return {
                "data": {
                    "repository": {
                        "pullRequest": {"mergeStateStatus": "BLOCKED", "autoMergeRequest": None, "mergeQueueEntry": None}
                    }
                }
            }
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    rc_json = cli.main(["status", "--cwd", str(repo), "--json"])
    assert rc_json == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ahead"] == 1
    assert data["behind"] == 0
    assert data["dirty_count"] == 1
    assert data["changed_files_count"] == 1
    assert data["workflow_changed"] is True
    assert ".github/workflows/test-wf.yml" in data["workflow_files"]
    pr = data["pr"]
    assert pr["number"] == 42
    assert pr["mergeable_state"] == "blocked"
    assert pr["auto_merge"] is True
    assert pr["review"]["approval_waiting"] is True
    assert "承認待ち" in pr["review"]["summary"]
    assert "applejxd" in pr["review"]["summary"]
    assert pr["checks_summary"]["passed"] == 1
    assert pr["checks_summary"]["pending"] == 1

    # 日本語人間出力
    rc_txt = cli.main(["status", "--cwd", str(repo)])
    assert rc_txt == 0
    out_txt = capsys.readouterr().out
    assert "ahead/behind: +1 / -0" in out_txt
    assert "workflow変更: あり" in out_txt
    assert "PR        : #42 (open / mergeable_state: blocked)" in out_txt
    assert "Auto-Merge: 予約済み (squash)" in out_txt
    assert "承認待ち" in out_txt
    assert "[OK] ci-gate: success" in out_txt
    assert "[..] windows: in_progress" in out_txt


def test_status_gitea_and_branch_arg_validation(tmp_path, capsys, monkeypatch):
    """Gitea v28.4.0 API モックと --branch 引数検証・オフライン動作を検証する。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai/gitea-task")
    (repo / "a.txt").write_text("gitea\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "feat: gitea change")
    _git(repo, "checkout", "-q", "develop")

    # 不正な --branch 名（= 形式で先頭ハイフンや .. を渡した場合）は拒否
    rc_bad = cli.main(["status", "--cwd", str(repo), "--branch=--evil-opt"])
    assert rc_bad == 1
    assert "--branch の形式が不正" in capsys.readouterr().err
    rc_dots = cli.main(["status", "--cwd", str(repo), "--branch", "ai/a..b"])
    assert rc_dots == 1
    assert "--branch の形式が不正" in capsys.readouterr().err

    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, "token test-gitea-tok", None))

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if "/pulls?state=open" in url:
            return [{"number": 7, "head": {"ref": "ai/gitea-task", "sha": "999888"}}]
        if url.endswith("/pulls/7"):
            return {
                "number": 7,
                "title": "feat: gitea change",
                "html_url": "https://gitea.example.internal/owner/demo/pulls/7",
                "state": "open",
                "draft": False,
                "merged": False,
                "mergeable": True,
                "requested_reviewers": [{"login": "owner"}],
                "head": {"ref": "ai/gitea-task", "sha": "999888"},
                "base": {"ref": "develop"},
            }
        if url.endswith("/pulls/7/reviews"):
            return [{"user": {"username": "owner"}, "state": "APPROVED"}]
        if "/commits/999888/status" in url:
            return {
                "statuses": [
                    {"context": "ci-gate", "status": "success"},
                    {"context": "lint", "status": "failure"},
                ]
            }
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    rc = cli.main(["status", "--cwd", str(repo), "--branch", "ai/gitea-task", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["platform"] == "gitea"
    assert data["branch"] == "ai/gitea-task"
    assert data["ahead"] == 1
    assert data["pr"]["number"] == 7
    assert data["pr"]["mergeable_state"] == "unstable"
    assert data["pr"]["checks_summary"]["failed"] == 1
    assert data["pr"]["checks_summary"]["passed"] == 1
    assert data["pr"]["review"]["approved_by"] == ["owner"]

    # Gitea オフライン（認証失敗）時はローカル情報のみ出力して exit 0
    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, None, "認証プロファイル未設定"))
    rc_off = cli.main(["status", "--cwd", str(repo), "--branch", "ai/gitea-task"])
    assert rc_off == 0
    txt_off = capsys.readouterr().out
    assert "ahead/behind: +1 / -0" in txt_off
    assert "PR        : (取得不可: 認証プロファイル未設定)" in txt_off


def test_list_and_status_resilient_to_corrupt_profile_and_errors(tmp_path, capsys, monkeypatch):
    """壊れたプロファイル JSON・必須キー欠損・API 403・fork PR・Gitea COMMENT/dismissed を安全に処理する。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/dotfiles.git")
    _git(repo, "checkout", "-q", "-b", "ai/resilient")

    # 1. 壊れた profiles.json でも traceback せずローカル一覧を返す
    bad_prof = tmp_path / "broken.json"
    bad_prof.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setenv("AI_PR_PROFILES", str(bad_prof))
    monkeypatch.setenv("DOTFILES_AI_APP_DIR", str(tmp_path / "none"))
    rc_bad_json = cli.main(["list", "--cwd", str(repo), "--json"])
    assert rc_bad_json == 0
    d_bad = json.loads(capsys.readouterr().out)
    assert d_bad["pr_error"] and "JSONDecodeError" in d_bad["pr_error"]
    assert [it["branch"] for it in d_bad["items"]] == ["ai/resilient"]

    # 2. キー欠損プロファイル（KeyError）でも落ちない
    missing_key_prof = tmp_path / "missing-key.json"
    missing_key_prof.write_text('{"github": {"app_id": 1}}', encoding="utf-8")
    monkeypatch.setenv("AI_PR_PROFILES", str(missing_key_prof))
    rc_key = cli.main(["status", "--cwd", str(repo), "--json"])
    assert rc_key == 0
    d_key = json.loads(capsys.readouterr().out)
    assert d_key["pr_error"] and "KeyError" in d_key["pr_error"]

    # 3. checks / reviews の取得失敗時は「なし」ではなく「取得不可」を表示する
    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, "Bearer test", None))

    def fake_http_403(method, url, *, auth_header, accept="application/json", body=None):
        if "/pulls?" in url and "state=open" in url:
            return [{"number": 99}]
        if url.endswith("/pulls/99"):
            return {
                "number": 99,
                "title": "feat: test\x1b[31m",
                "html_url": "https://github.com/applejxd/dotfiles/pull/99",
                "state": "open",
                "draft": False,
                "mergeable": True,
                "mergeable_state": "clean",
                "auto_merge": None,
                "requested_reviewers": [],
                "requested_teams": [],
                "head": {
                    "ref": "ai/resilient",
                    "label": "applejxd:ai/resilient",
                    "sha": "123456",
                    "repo": {"full_name": "applejxd/dotfiles"},
                },
                "base": {"ref": "develop"},
            }
        if "/reviews" in url or "/check-runs" in url or "/status" in url or url.endswith("/graphql"):
            raise cli.AiPrCliError("HTTP 403 forbidden")
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_403)
    rc_403 = cli.main(["status", "--cwd", str(repo), "--json"])
    assert rc_403 == 0
    d_403 = json.loads(capsys.readouterr().out)
    assert d_403["pr"]["checks_summary"]["summary"] == "取得不可"
    assert d_403["pr"]["checks_summary"]["error"] is not None
    assert d_403["pr"]["review"]["summary"] == "取得不可"
    assert d_403["pr"]["review"]["error"] is not None

    # 人間向け出力では ANSI エスケープが除去される
    rc_txt = cli.main(["status", "--cwd", str(repo)])
    assert rc_txt == 0
    txt = capsys.readouterr().out
    assert "\x1b[" not in txt

    # 4. fork PR はローカル同名ブランチへ誤結合しない
    def fake_http_fork(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/pulls?state=open&per_page=100"):
            return [
                {
                    "number": 55,
                    "title": "feat: from fork",
                    "html_url": "https://github.com/applejxd/dotfiles/pull/55",
                    "state": "open",
                    "draft": False,
                    "head": {
                        "ref": "ai/resilient",
                        "label": "otheruser:ai/resilient",
                        "sha": "fff000",
                        "repo": {"full_name": "otheruser/dotfiles"},
                    },
                    "base": {"ref": "develop"},
                }
            ]
        if url.endswith("/pulls/55"):
            return {
                "number": 55,
                "title": "feat: from fork",
                "html_url": "https://github.com/applejxd/dotfiles/pull/55",
                "state": "open",
                "draft": False,
                "mergeable": True,
                "mergeable_state": "clean",
                "auto_merge": None,
                "requested_reviewers": [],
                "requested_teams": [],
                "head": {
                    "ref": "ai/resilient",
                    "label": "otheruser:ai/resilient",
                    "sha": "fff000",
                    "repo": {"full_name": "otheruser/dotfiles"},
                },
                "base": {"ref": "develop"},
            }
        if "/reviews" in url:
            return []
        if "/check-runs" in url:
            return {"check_runs": []}
        if "/status" in url:
            return {"statuses": []}
        if url.endswith("/graphql"):
            return {
                "data": {
                    "repository": {
                        "pullRequest": {"mergeStateStatus": "CLEAN", "autoMergeRequest": None, "mergeQueueEntry": None}
                    }
                }
            }
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_fork)
    rc_fork = cli.main(["list", "--cwd", str(repo), "--all", "--json"])
    assert rc_fork == 0
    d_fork = json.loads(capsys.readouterr().out)
    local_item = next(it for it in d_fork["items"] if it["branch"] == "ai/resilient")
    fork_item = next(it for it in d_fork["items"] if it["branch"] == "otheruser:ai/resilient")
    assert local_item["pr"] is None
    assert fork_item["local"] is False
    assert fork_item["pr"]["number"] == 55
    assert fork_item["pr"]["same_repo"] is False

    # 5. Gitea の COMMENT / REQUEST_REVIEW / dismissed レビューの集計
    rev_res = cli._summarize_reviews(
        mergeable_state="clean",
        requested_reviewers=[],
        reviews=[
            {"user": {"username": "alice"}, "state": "APPROVED", "dismissed": False},
            {"user": {"username": "alice"}, "state": "COMMENT", "dismissed": False},
            {"user": {"username": "bob"}, "state": "APPROVED", "dismissed": True},
            {"user": {"username": "carol"}, "state": "REQUEST_REVIEW", "dismissed": False},
        ],
        pr_state="open",
        draft=False,
    )
    assert rev_res["approved_by"] == ["alice"]
    assert "bob" not in rev_res["approved_by"]
    assert rev_res["approval_waiting"] is False


def test_init_merge_queue_flag_rules_and_strict_policy(tmp_path, capsys):
    """tachy init の既定は Loose（strict=false）で、--strict / --no-strict / --merge-queue が仕様どおり動くこと。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/my-org/sample.git")

    # 既定（OFF）: merge_queue ルール無し、strict=False（Loose）
    rc_def = cli.main(["init", "--cwd", str(repo), "--owner", "my-org", "--dry-run"])
    assert rc_def == 0
    out_def = json.loads(capsys.readouterr().out)
    assert out_def["remote"]["merge_queue"] is False
    assert out_def["remote"]["strict_status_checks"] is False
    rules_def = {r["type"]: r for r in out_def["remote"]["ruleset_payload"]["rules"]}
    assert "merge_queue" not in rules_def
    assert rules_def["required_status_checks"]["parameters"]["strict_required_status_checks_policy"] is False

    # --strict ON: strict_required_status_checks_policy=True
    rc_strict = cli.main(["init", "--cwd", str(repo), "--owner", "my-org", "--strict", "--dry-run"])
    assert rc_strict == 0
    out_strict = json.loads(capsys.readouterr().out)
    assert out_strict["remote"]["strict_status_checks"] is True
    rules_strict = {r["type"]: r for r in out_strict["remote"]["ruleset_payload"]["rules"]}
    assert rules_strict["required_status_checks"]["parameters"]["strict_required_status_checks_policy"] is True

    # --no-strict 明示: strict=False
    rc_ns = cli.main(["init", "--cwd", str(repo), "--owner", "my-org", "--no-strict", "--dry-run"])
    assert rc_ns == 0
    out_ns = json.loads(capsys.readouterr().out)
    assert out_ns["remote"]["strict_status_checks"] is False

    # --strict と --merge-queue の併用は拒否
    rc_conflict = cli.main(["init", "--cwd", str(repo), "--owner", "my-org", "--strict", "--merge-queue", "--dry-run"])
    assert rc_conflict == 1
    assert "併用できません" in capsys.readouterr().err

    # --merge-queue ON: merge_queue ルール追加、strict=False、手順に merge_group 案内あり
    rc_mq = cli.main(["init", "--cwd", str(repo), "--owner", "my-org", "--merge-queue", "--dry-run"])
    assert rc_mq == 0
    out_mq = json.loads(capsys.readouterr().out)
    assert out_mq["remote"]["merge_queue"] is True
    rules_mq = {r["type"]: r for r in out_mq["remote"]["ruleset_payload"]["rules"]}
    assert rules_mq["required_status_checks"]["parameters"]["strict_required_status_checks_policy"] is False
    mq_params = rules_mq["merge_queue"]["parameters"]
    assert mq_params["merge_method"] == "SQUASH"
    assert mq_params["grouping_strategy"] == "ALLGREEN"
    assert mq_params["min_entries_to_merge"] == 1
    assert mq_params["max_entries_to_build"] >= 1
    assert any("merge_group" in step for step in out_mq["remote"]["manual_steps"])

    # Gitea でも既定は block_on_outdated_branch=False、--strict で True になること
    _git(repo, "remote", "set-url", "origin", "https://gitea.example.internal/owner/demo.git")
    rc_gt_def = cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--dry-run"])
    assert rc_gt_def == 0
    out_gt_def = json.loads(capsys.readouterr().out)
    assert out_gt_def["remote"]["branch_protection_payload"]["block_on_outdated_branch"] is False

    rc_gt_st = cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--strict", "--dry-run"])
    assert rc_gt_st == 0
    out_gt_st = json.loads(capsys.readouterr().out)
    assert out_gt_st["remote"]["branch_protection_payload"]["block_on_outdated_branch"] is True


def test_status_and_list_display_merge_queue_entry(tmp_path, capsys, monkeypatch):
    """GitHub GraphQL の mergeQueueEntry（position/state/estimatedTimeToMerge）を status/list で表示する。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/my-org/sample.git")
    _git(repo, "checkout", "-q", "-b", "ai/mq-demo")

    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, "Bearer tok", None))

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if "/pulls?state=open&per_page=100" in url or ("/pulls?" in url and "state=open" in url):
            return [
                {
                    "number": 88,
                    "title": "feat: queued pr",
                    "html_url": "https://github.com/my-org/sample/pull/88",
                    "state": "open",
                    "draft": False,
                    "head": {"ref": "ai/mq-demo", "sha": "abc000"},
                    "base": {"ref": "develop"},
                }
            ]
        if url.endswith("/pulls/88"):
            return {
                "number": 88,
                "title": "feat: queued pr",
                "html_url": "https://github.com/my-org/sample/pull/88",
                "state": "open",
                "draft": False,
                "mergeable": True,
                "mergeable_state": "clean",
                "auto_merge": {"merge_method": "squash"},
                "requested_reviewers": [],
                "requested_teams": [],
                "head": {"ref": "ai/mq-demo", "sha": "abc000"},
                "base": {"ref": "develop"},
            }
        if url.endswith("/graphql"):
            return {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "mergeStateStatus": "CLEAN",
                            "autoMergeRequest": {"mergeMethod": "SQUASH"},
                            "mergeQueueEntry": {
                                "position": 2,
                                "state": "AWAITING_CHECKS",
                                "estimatedTimeToMerge": 180,
                                "enqueuedAt": "2026-11-30T00:00:00Z",
                            },
                        }
                    }
                }
            }
        if "/reviews" in url:
            return []
        if "/check-runs" in url:
            return {"check_runs": [{"name": "ci-gate", "status": "completed", "conclusion": "success"}]}
        if "/status" in url:
            return {"statuses": []}
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    rc_st = cli.main(["status", "--cwd", str(repo)])
    assert rc_st == 0
    txt_st = capsys.readouterr().out
    assert "MergeQueue: キュー投入中 (#2 AWAITING_CHECKS / 目安 180s)" in txt_st

    rc_ls = cli.main(["list", "--cwd", str(repo)])
    assert rc_ls == 0
    txt_ls = capsys.readouterr().out
    assert "queue: #2 AWAITING_CHECKS / 目安 180s" in txt_ls

    rc_json = cli.main(["status", "--cwd", str(repo), "--json"])
    assert rc_json == 0
    d = json.loads(capsys.readouterr().out)
    assert d["pr"]["merge_queue_entry"]["position"] == 2
    assert d["pr"]["merge_queue_entry"]["state"] == "AWAITING_CHECKS"


def test_github_enable_auto_merge_falls_back_to_enqueue_pull_request(monkeypatch):
    """enablePullRequestAutoMerge がエラー（即投入可能／auto-merge 無効）のとき enqueuePullRequest へフォールバックする。"""
    target = cli.RepoTarget("github", "github.com", "https", "my-org", "sample", "develop", "https://github.com/my-org/sample.git")
    calls: list[dict[str, object]] = []

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        assert isinstance(body, dict)
        calls.append(body)
        q = str(body.get("query") or "")
        if "enablePullRequestAutoMerge" in q:
            return {"errors": [{"message": "Pull request is in clean status"}]}
        if "enqueuePullRequest" in q:
            assert body["variables"]["expectedHeadOid"] == "deadbeef"
            return {"data": {"enqueuePullRequest": {"mergeQueueEntry": {"position": 1, "state": "QUEUED"}}}}
        raise AssertionError(f"unexpected query: {q}")

    monkeypatch.setattr(cli, "_http_json", fake_http)
    ok, note = cli._github_enable_auto_merge(target, "PR_node_1", "feat: x", "sum", "Bearer tok", head_sha="deadbeef")
    assert ok is True
    assert "enqueued (position=1, state=QUEUED)" in note
    assert len(calls) == 2

    # enqueuePullRequest も失敗した場合は元のエラーを返す
    def fake_http_both_fail(method, url, *, auth_header, accept="application/json", body=None):
        q = str(body.get("query") or "")
        if "enablePullRequestAutoMerge" in q:
            return {"errors": [{"message": "auto-merge disabled"}]}
        return {"errors": [{"message": "merge queue not enabled"}]}

    monkeypatch.setattr(cli, "_http_json", fake_http_both_fail)
    ok2, note2 = cli._github_enable_auto_merge(target, "PR_node_1", "feat: x", "sum", "Bearer tok", head_sha="deadbeef")
    assert ok2 is False
    assert "auto-merge disabled" in note2
    assert "merge queue not enabled" in note2


def test_doctor_checks_merge_group_trigger_when_merge_queue_active(tmp_path, capsys, monkeypatch):
    """Merge Queue 有効リポジトリで doctor が .github/workflows/*.yml の merge_group トリガ有無を検証する。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/my-org/sample.git")
    (repo / ".github" / "CODEOWNERS").write_text("/.github/workflows/ @my-org\n", encoding="utf-8")

    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"github": {"app_id": 1, "installation_id": 2, "pem_path": "x"}})
    monkeypatch.setattr(cli, "mint_auth", lambda _t, _p: ("x-access-token", "tok", "Bearer tok"))

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/repos/my-org/sample"):
            return {"allow_squash_merge": True, "allow_auto_merge": True, "delete_branch_on_merge": True}
        if "/codeowners/errors" in url:
            return {"errors": []}
        if url.endswith("/rulesets"):
            return [{"name": "protect-develop", "enforcement": "active"}]
        if "/rules/branches/develop" in url:
            return [{"type": "merge_queue", "parameters": {"merge_method": "SQUASH"}}]
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    # 1. merge_group トリガが無い → FAIL
    rc1 = cli.main(["doctor", "--cwd", str(repo)])
    assert rc1 == 1
    out1 = json.loads(capsys.readouterr().out)
    mq_chk1 = next(c for c in out1["checks"] if c["name"] == "merge-queue-workflow-trigger")
    assert mq_chk1["ok"] is False

    # 2. jobs: 配下の無関係な merge_group: は誤検出せず、on: リスト記法・ブロック記法を正しく検出する
    (repo / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\non:\n  pull_request:\njobs:\n  merge_group:\n    runs-on: ubuntu-latest\n",
        encoding="utf-8",
    )
    assert cli._workflows_have_merge_group_trigger(repo) == (False, [])

    (repo / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\non:\n  - pull_request\n  - merge_group\n",
        encoding="utf-8",
    )
    assert cli._workflows_have_merge_group_trigger(repo) == (True, ["ci.yml"])

    # 3. ci.yml に merge_group トリガ（ブロック記法）を追加 → PASS
    (repo / ".github" / "workflows" / "ci.yml").write_text(
        'name: ci\n"on":\n  pull_request:\n  merge_group:\n    types: [checks_requested]\n',
        encoding="utf-8",
    )
    rc2 = cli.main(["doctor", "--cwd", str(repo)])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    mq_chk2 = next(c for c in out2["checks"] if c["name"] == "merge-queue-workflow-trigger")
    assert mq_chk2["ok"] is True
    assert "ci.yml" in mq_chk2["detail"]


def test_run_gitleaks_untrusted_mise_fallback_and_secret_detection(tmp_path, monkeypatch):
    """_run_gitleaks の untrusted mise.toml 二段フォールバックと秘密検出・起動失敗の区別を検証する。"""
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/gitleaks" if name == "gitleaks" else None)

    # 1. 1 回目が mise ERROR ... not trusted → MISE_IGNORED_CONFIG_PATHS に root を付けてリトライし成功
    monkeypatch.delenv("MISE_IGNORED_CONFIG_PATHS", raising=False)
    monkeypatch.delenv("MISE_TRUSTED_CONFIG_PATHS", raising=False)
    calls_1: list[tuple[list[str], dict[str, str] | None]] = []

    def fake_run_retry_ok(cmd, **kwargs):
        calls_1.append((list(cmd), kwargs.get("env")))
        if len(calls_1) == 1:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr=f"mise ERROR Config files in {tmp_path / 'mise.toml'} are not trusted.\nTrust them with `mise trust`.",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run_retry_ok)
    cli._run_gitleaks(tmp_path, "develop")
    assert len(calls_1) == 2
    assert calls_1[0][1] is None  # 1 回目は既定 env のまま（trusted プロジェクト mise.toml を壊さない）
    assert "--exit-code" in calls_1[0][0]
    assert str(cli._GITLEAKS_LEAK_EXIT_CODE) in calls_1[0][0]
    retry_env_1 = calls_1[1][1]
    assert retry_env_1 is not None
    ignored_1 = retry_env_1["MISE_IGNORED_CONFIG_PATHS"].split(os.pathsep)
    assert str(tmp_path) in ignored_1
    assert str(tmp_path / "mise.toml") in ignored_1
    assert "MISE_TRUSTED_CONFIG_PATHS" not in retry_env_1

    # 2. 既存の MISE_IGNORED_CONFIG_PATHS があるとき、os.pathsep で追記され既存値が消えないこと
    existing_path = str(tmp_path / "already-ignored")
    parent_mise = tmp_path.parent / "mise.toml"
    monkeypatch.setenv("MISE_IGNORED_CONFIG_PATHS", existing_path)
    calls_2: list[dict[str, str] | None] = []

    def fake_run_preserve_existing(cmd, **kwargs):
        calls_2.append(kwargs.get("env"))
        if len(calls_2) == 1:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr=f"mise ERROR Config files in {parent_mise} are not trusted.",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run_preserve_existing)
    cli._run_gitleaks(tmp_path, "develop")
    assert len(calls_2) == 2
    retry_env_2 = calls_2[1]
    assert retry_env_2 is not None
    ignored_2 = retry_env_2["MISE_IGNORED_CONFIG_PATHS"].split(os.pathsep)
    assert ignored_2[0] == existing_path
    assert str(tmp_path) in ignored_2
    assert str(parent_mise) in ignored_2

    # 3. リトライ後も mise ERROR（グローバル未設定等）なら秘密検出と誤認せず分かりやすい案内で失敗
    monkeypatch.delenv("MISE_IGNORED_CONFIG_PATHS", raising=False)
    calls_3: list[dict[str, str] | None] = []

    def fake_run_retry_mise_fail(cmd, **kwargs):
        calls_3.append(kwargs.get("env"))
        if len(calls_3) == 1:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr=f"mise ERROR Config files in {tmp_path / 'mise.toml'} are not trusted.",
            )
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout="",
            stderr="mise ERROR No version is set for shim: gitleaks",
        )

    monkeypatch.setattr(cli.subprocess, "run", fake_run_retry_mise_fail)
    with pytest.raises(cli.AiPrCliError) as exc_untrusted_fail:
        cli._run_gitleaks(tmp_path, "develop")
    assert len(calls_3) == 2
    msg_fail = str(exc_untrusted_fail.value)
    assert "未 trust" in msg_fail
    assert "mise trust" in msg_fail
    assert "秘密候補" not in msg_fail

    # 4. 1 回目が秘密検出（--exit-code 2 + leaks found 等）ならリトライせず即座に秘密検出エラー
    calls_4: list[dict[str, str] | None] = []

    def fake_run_secret_leak(cmd, **kwargs):
        calls_4.append(kwargs.get("env"))
        return subprocess.CompletedProcess(
            cmd,
            cli._GITLEAKS_LEAK_EXIT_CODE,
            stdout="",
            stderr="WRN leaks found: 1",
        )

    monkeypatch.setattr(cli.subprocess, "run", fake_run_secret_leak)
    with pytest.raises(cli.AiPrCliError) as exc_leak:
        cli._run_gitleaks(tmp_path, "develop")
    assert len(calls_4) == 1
    assert "秘密候補を検出しました" in str(exc_leak.value)

    # 5. リトライ後に秘密検出（exit 2 + leaks found）となった場合は秘密検出エラーとして止める
    calls_5: list[dict[str, str] | None] = []

    def fake_run_retry_finds_leak(cmd, **kwargs):
        calls_5.append(kwargs.get("env"))
        if len(calls_5) == 1:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout="",
                stderr=f"mise ERROR Config files in {tmp_path / 'mise.toml'} are not trusted.",
            )
        return subprocess.CompletedProcess(
            cmd,
            cli._GITLEAKS_LEAK_EXIT_CODE,
            stdout="",
            stderr="WRN leaks found: 1",
        )

    monkeypatch.setattr(cli.subprocess, "run", fake_run_retry_finds_leak)
    with pytest.raises(cli.AiPrCliError) as exc_retry_leak:
        cli._run_gitleaks(tmp_path, "develop")
    assert len(calls_5) == 2
    assert "秘密候補を検出しました" in str(exc_retry_leak.value)

    # 6. リトライ後も再び not trusted で失敗した場合は 1 回リトライ（計 2 回）で停止し案内メッセージを返す
    calls_6: list[dict[str, str] | None] = []

    def fake_run_still_untrusted(cmd, **kwargs):
        calls_6.append(kwargs.get("env"))
        return subprocess.CompletedProcess(
            cmd,
            1,
            stdout="",
            stderr=f"mise ERROR Config files in {tmp_path.parent / 'mise.toml'} are not trusted.",
        )

    monkeypatch.setattr(cli.subprocess, "run", fake_run_still_untrusted)
    with pytest.raises(cli.AiPrCliError) as exc_still_untrusted:
        cli._run_gitleaks(tmp_path, "develop")
    assert len(calls_6) == 2
    assert "未 trust" in str(exc_still_untrusted.value)
    assert "mise trust" in str(exc_still_untrusted.value)

    # 7. 報告パスに NUL / pathsep / 相対文字列が混ざっても安全に除外され、root 重複も排除される
    monkeypatch.delenv("MISE_IGNORED_CONFIG_PATHS", raising=False)
    weird_output = "\n".join(
        [
            f"mise ERROR Config files in {tmp_path} are not trusted.",
            "mise ERROR Config files in /bad\0path/mise.toml are not trusted.",
            f"mise ERROR Config files in {tmp_path}{os.pathsep}/extra are not trusted.",
            "mise ERROR Config files in relative/mise.toml are not trusted.",
        ]
    )
    sanitized_env = cli._build_mise_ignored_env(tmp_path, weird_output)
    assert sanitized_env["MISE_IGNORED_CONFIG_PATHS"].split(os.pathsep) == [str(tmp_path)]


@pytest.mark.parametrize(
    "bad_remote",
    [
        "",
        "-u",
        "--upload-pack=evil",
        "https://evil.example/o/r.git",
        "git@evil.example:o/r.git",
        "origin/sub",
        "a..b",
        "origin.",
    ],
)
def test_validate_remote_name_rejects_unsafe_inputs(bad_remote: str):
    with pytest.raises(cli.AiPrCliError):
        cli.validate_remote_name(bad_remote)


def test_remote_selection_single_non_origin_and_zero_remotes(tmp_path, capsys):
    """remote が 0 個なら停止し、origin 以外の単一 remote (gitea) なら指定不要で自動採用されること。"""
    # 1. remote 0 個
    empty_repo = tmp_path / "no_remote"
    empty_repo.mkdir()
    _git(empty_repo, "init", "-q", "-b", "main")
    rc0 = cli.main(["detect", "--cwd", str(empty_repo)])
    assert rc0 == 1
    assert "Git remote が登録されていません" in capsys.readouterr().err

    # 2. origin が存在せず gitea 1 個だけのリポジトリ
    bare_gt = tmp_path / "gitea.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(bare_gt))
    single_gt = tmp_path / "single_gt"
    single_gt.mkdir()
    _git(single_gt, "init", "-q", "-b", "main")
    _git(single_gt, "remote", "add", "gitea", str(bare_gt))
    (single_gt / "README.md").write_text("hello\n", encoding="utf-8")
    _git(single_gt, "add", "README.md")
    _git(single_gt, "commit", "-q", "-m", "chore: init")
    _git(single_gt, "push", "-q", "-u", "gitea", "main")
    _git(single_gt, "remote", "set-url", "gitea", "https://gitea.example.internal/myuser/app.git")

    rc_det = cli.main(["detect", "--cwd", str(single_gt)])
    assert rc_det == 0
    det = json.loads(capsys.readouterr().out)
    assert det["remote"] == "gitea"
    assert det["platform"] == "gitea"
    assert det["owner"] == "myuser"
    assert det["repo"] == "app"
    assert det["base_branch"] == "main"


def test_multi_remote_fail_closed_and_branch_persistence_lifecycle(tmp_path, capsys, monkeypatch):
    """複数 remote 時は未指定で停止し、--remote / branch.<name>.tachyRemote / git config tachy.remote と cleanup 隔離が効くこと。"""
    bare_origin = tmp_path / "origin.git"
    bare_gitea = tmp_path / "gitea.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "develop", str(bare_origin))
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(bare_gitea))

    repo = tmp_path / "multi"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "remote", "add", "origin", str(bare_origin))
    _git(repo, "remote", "add", "gitea", str(bare_gitea))
    (repo / "app.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-q", "-m", "chore: base")
    _git(repo, "push", "-q", "-u", "origin", "develop")
    _git(repo, "branch", "main", "develop")
    _git(repo, "push", "-q", "gitea", "main:main")
    # URL を API 判別用のホストにしつつ、push/fetch 先の実体は tmp_path の bare を使う場合は set-url で切替検証する
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/fork-repo.git")
    _git(repo, "remote", "set-url", "gitea", "https://gitea.example.internal/applejxd/mirror-repo.git")

    # 1. 複数 remote + 設定なし + --remote なし -> origin に暗黙フォールバックせず fail-closed で停止
    rc_ambig = cli.main(["detect", "--cwd", str(repo)])
    assert rc_ambig == 1
    err_ambig = capsys.readouterr().err
    assert "複数の Git remote が登録されています" in err_ambig
    assert "origin" in err_ambig and "gitea" in err_ambig

    # 存在しない remote 名や URL 直指定も拒否
    rc_nonexist = cli.main(["detect", "--cwd", str(repo), "--remote", "upstream"])
    assert rc_nonexist == 1
    assert "存在しません" in capsys.readouterr().err
    rc_url = cli.main(["detect", "--cwd", str(repo), "--remote", "https://evil.example/x/y.git"])
    assert rc_url == 1
    assert "形式が不正" in capsys.readouterr().err

    # 2. サブコマンドの前後どちらに --remote を置いても解釈できる
    rc_before = cli.main(["--remote", "origin", "detect", "--cwd", str(repo)])
    assert rc_before == 0
    det_origin = json.loads(capsys.readouterr().out)
    assert det_origin["remote"] == "origin"
    assert det_origin["platform"] == "github"
    assert det_origin["base_branch"] == "develop"

    rc_after = cli.main(["detect", "--cwd", str(repo), "--remote", "gitea"])
    assert rc_after == 0
    det_gitea = json.loads(capsys.readouterr().out)
    assert det_gitea["remote"] == "gitea"
    assert det_gitea["platform"] == "gitea"
    assert det_gitea["base_branch"] == "main"

    # 3. tachy start --remote gitea で worktree 作成 + branch.ai/gt-feat.tachyRemote が記録され、gitea/main 基点になる
    rc_start_gt = cli.main(["start", "gt-feat", "--cwd", str(repo), "--remote", "gitea"])
    assert rc_start_gt == 0
    st_gt = json.loads(capsys.readouterr().out)
    assert st_gt["remote"] == "gitea"
    assert st_gt["base"] == "refs/remotes/gitea/main"
    wt_gt = Path(st_gt["worktree"])
    assert _git(repo, "config", "--local", "--get", "branch.ai/gt-feat.tachyRemote").strip() == "gitea"

    # worktree 内では --remote を省略しても記録済みの gitea が自動で選ばれる（status / finish --dry-run）
    (wt_gt / "app.txt").write_text("v2-gitea\n", encoding="utf-8")
    _git(wt_gt, "add", "app.txt")
    _git(wt_gt, "commit", "-q", "-m", "feat: gitea edit")

    monkeypatch.setenv("AI_PR_PROFILES", str(tmp_path / "missing-profiles.json"))
    monkeypatch.setenv("DOTFILES_AI_APP_DIR", str(tmp_path / "missing-legacy"))
    rc_stat = cli.main(["status", "--cwd", str(wt_gt), "--json"])
    assert rc_stat == 0
    stat_data = json.loads(capsys.readouterr().out)
    assert stat_data["remote"] == "gitea"
    assert stat_data["repo"] == "applejxd/mirror-repo"
    assert stat_data["base_branch"] == "main"
    assert stat_data["ahead"] == 1

    rc_sub_dry = cli.main(["finish", "--cwd", str(wt_gt), "--title", "feat: gitea edit", "--summary", "s", "--dry-run"])
    assert rc_sub_dry == 0
    sub_dry = json.loads(capsys.readouterr().out)
    assert sub_dry["remote"] == "gitea"
    assert sub_dry["repo"] == "applejxd/mirror-repo"
    assert sub_dry["base"] == "main"
    assert sub_dry["changed_count"] == 1

    # 4. ai/gt-feat の worktree の中から新しい別枝を start / list / status --branch develop するとき、
    #    現在枝の gitea を暗黙継承せず曖昧なら停止する
    rc_nested_ambig = cli.main(["start", "other-feat", "--cwd", str(wt_gt)])
    assert rc_nested_ambig == 1
    assert "複数の Git remote が登録されています" in capsys.readouterr().err

    rc_list_ambig = cli.main(["list", "--cwd", str(wt_gt)])
    assert rc_list_ambig == 1
    assert "複数の Git remote が登録されています" in capsys.readouterr().err

    rc_stat_non_ai = cli.main(["status", "--cwd", str(wt_gt), "--branch", "develop"])
    assert rc_stat_non_ai == 1
    assert "複数の Git remote が登録されています" in capsys.readouterr().err

    # start 時は --no-track のため push 前は upstream が未設定であること
    assert _git(repo, "for-each-ref", "--format=%(upstream:short)", "refs/heads/ai/gt-feat").strip() == ""

    # 5. git config --local tachy.remote origin を設定すれば、未指定時のリポジトリ既定は origin になりつつ、
    #    既に gitea が記録された ai/gt-feat 上では引き続き gitea が優先される
    _git(repo, "config", "--local", "tachy.remote", "origin")
    rc_repo_def = cli.main(["detect", "--cwd", str(repo)])
    assert rc_repo_def == 0
    assert json.loads(capsys.readouterr().out)["remote"] == "origin"

    rc_branch_wins = cli.main(["finish", "--cwd", str(wt_gt), "--title", "feat: gitea edit", "--summary", "s", "--dry-run"])
    assert rc_branch_wins == 0
    assert json.loads(capsys.readouterr().out)["remote"] == "gitea"

    # 6. cleanup での別リモート枝保護と --branch 指定時の記録リモート追従
    # fetch が実ファイルパスで通るよう url.<bare>.insteadOf を設定し、gitea 側は push -> リモート枝削除（[gone] 化）を再現
    _git(repo, "remote", "set-url", "origin", "http://127.0.0.1:9/applejxd/fork-repo.git")
    _git(repo, "config", "--local", f"url.{bare_origin.as_posix()}.insteadOf", "http://127.0.0.1:9/applejxd/fork-repo.git")
    _git(repo, "remote", "set-url", "gitea", "http://127.0.0.1:9/applejxd/mirror-repo.git")
    _git(repo, "config", "--local", f"url.{bare_gitea.as_posix()}.insteadOf", "http://127.0.0.1:9/applejxd/mirror-repo.git")

    _git(wt_gt, "push", "-q", "-u", "gitea", "ai/gt-feat")
    head_gt = _git(wt_gt, "rev-parse", "HEAD").strip()
    # bare_gitea 上で ai/gt-feat ブランチを削除して Squash マージ後の [gone] 状態を模擬
    _git(bare_gitea, "branch", "-D", "ai/gt-feat")

    # origin 向けの全体 cleanup では、実機の profiles.json を踏まないよう隔離した上で gitea に紐付く ai/gt-feat をスキップする
    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {})
    rc_cl_origin = cli.main(["cleanup", "--cwd", str(repo), "--dry-run"])
    assert rc_cl_origin == 0
    cl_origin = json.loads(capsys.readouterr().out)
    assert cl_origin["remote"] == "origin"
    assert cl_origin["deleted_branches"] == []
    assert any("ai/gt-feat" in s and "gitea" in s for s in cl_origin["skipped"]), cl_origin

    # --branch ai/gt-feat を指定した cleanup --verify では、記録された gitea が自動選択され API 照合の上で削除される
    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "bot", "token": "tok"}})
    monkeypatch.setattr(
        cli,
        "_verify_pr_merged_on_remote",
        lambda target, br, sha, _auth: (
            target.remote_name == "gitea" and br == "ai/gt-feat" and sha == head_gt,
            f"PR #99 merged ({sha[:8]})",
        ),
    )
    rc_cl_gt = cli.main(["cleanup", "--cwd", str(repo), "--branch", "ai/gt-feat", "--verify"])
    assert rc_cl_gt == 0
    cl_gt = json.loads(capsys.readouterr().out)
    assert cl_gt["remote"] == "gitea"
    assert cl_gt["deleted_branches"] == ["ai/gt-feat"]
    assert not wt_gt.exists()


def test_gitea_parallel_codeowners_separation_and_doctor(tmp_path, capsys, monkeypatch):
    """GitHub 併用時に tachy init --remote gitea が .gitea/CODEOWNERS へ分離し doctor が認識・遮蔽警告すること。"""
    repo = _init_repo_with_develop(tmp_path)
    bare_gt = tmp_path / "gitea-dual.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "develop", str(bare_gt))
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/dual.git")
    _git(repo, "remote", "add", "gitea", str(bare_gt))
    _git(repo, "push", "-q", "gitea", "develop:develop")
    _git(repo, "remote", "set-url", "gitea", "https://gitea.example.internal/owner/dual.git")
    (repo / ".github").mkdir(exist_ok=True)
    (repo / ".github" / "CODEOWNERS").write_text("/scripts/ @applejxd\n", encoding="utf-8")

    # 1. .github/CODEOWNERS がある状態で Gitea 用 init を行うと自動で .gitea/CODEOWNERS が選ばれる
    rc_init = cli.main(["init", "--cwd", str(repo), "--remote", "gitea", "--owner", "owner"])
    assert rc_init == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["codeowners_path"] == ".gitea/CODEOWNERS"
    assert init_out["codeowners_status"] == "written"
    assert (repo / ".gitea" / "CODEOWNERS").is_file()
    assert not (repo / "CODEOWNERS").exists()

    # 2. doctor --remote gitea が .gitea/CODEOWNERS を valid と判定する
    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "tok"}})

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/repos/owner/dual"):
            return {"allow_squash_merge": True, "default_delete_branch_after_merge": True}
        if url.endswith("/branch_protections"):
            return [{"rule_name": "develop", "block_on_codeowner_reviews": True}]
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)
    rc_doc_ok = cli.main(["doctor", "--cwd", str(repo), "--remote", "gitea"])
    assert rc_doc_ok == 0
    doc_ok = json.loads(capsys.readouterr().out)
    assert doc_ok["ok"] is True
    co_chk = next(c for c in doc_ok["checks"] if c["name"] == "local-codeowners")
    assert co_chk["ok"] is True
    assert ".gitea/CODEOWNERS" in co_chk["detail"]

    # 3. もし誤ってルート CODEOWNERS も置かれていると .gitea/CODEOWNERS が隠蔽されるため doctor が NG を出す
    (repo / "CODEOWNERS").write_text("# accidental root file\n", encoding="utf-8")
    rc_doc_shadow = cli.main(["doctor", "--cwd", str(repo), "--remote", "gitea"])
    assert rc_doc_shadow == 1
    doc_shadow = json.loads(capsys.readouterr().out)
    co_shadow = next(c for c in doc_shadow["checks"] if c["name"] == "local-codeowners")
    assert co_shadow["ok"] is False
    assert "隠蔽" in co_shadow["detail"]


def test_gitea_sandbox_user_commands_and_safety_guards(tmp_path):
    """gitea_sandbox.py のユーザー作成コマンドが Gitea v28+ の罠と docker exec -u 語順をすべて満たし、非ローカル URL を拒否すること。"""
    cmds = sbx.build_gitea_admin_user_commands(
        container_name="tachy-gitea-test",
        exec_user="git",
        config_path="/data/gitea/conf/app.ini",
        owner_user="owner",
        owner_password="Secret!Password123",
        bot_user="ai-bot",
    )
    # 罠1・2: `docker exec -u git <container> gitea --config ...` の語順を厳守（container の後ろに -u を置かない）
    for key, argv in cmds.items():
        assert argv[:7] == ["exec", "-u", "git", "tachy-gitea-test", "gitea", "--config", "/data/gitea/conf/app.ini"], (key, argv)

    # 罠3: 人間管理者 (--admin) には --password と --must-change-password=false が付く
    co = cmds["create_owner"]
    assert "--admin" in co
    assert "--password" in co
    assert "--must-change-password=false" in co
    assert "--user-type" not in co

    # 罠4: Bot (--user-type Bot) にはパスワード系フラグを一切付けない
    cb = cmds["create_bot"]
    assert "--user-type" in cb and cb[cb.index("--user-type") + 1] == "Bot"
    for forbidden in ("--password", "--random-password", "--must-change-password", "--must-change-password=false"):
        assert forbidden not in cb, f"Bot command must not contain {forbidden}: {cb}"

    # トークン生成はどちらも --raw 付きで Bot は最小スコープ
    assert "--raw" in cmds["token_owner"]
    assert "--raw" in cmds["token_bot"]
    tb = cmds["token_bot"]
    assert tb[tb.index("--scopes") + 1] == "write:repository,write:issue,write:user"

    # owner と bot_user の同一名指定や不正名、非ループバック URL へのアクセスを拒否
    with pytest.raises(sbx.GiteaSandboxError):
        sbx._http_json("GET", "https://gitea.example.com/api/v1/version")
    with pytest.raises(sbx.GiteaSandboxError):
        sbx._validate_name("--evil", "owner")

    # CLI パーサが allow_abbrev=False で up / attach / smoke / down を備えること
    parser = sbx.build_parser()
    parsed = parser.parse_args(["smoke", "--work-dir", str(tmp_path / "w")])
    assert parsed.cmd == "smoke"
    with pytest.raises(SystemExit):
        parser.parse_args(["smoke", "--wor", "x"])


def test_gitea_sandbox_teardown_guards_and_noninteractive_fetch(tmp_path, monkeypatch):
    """down が無関係なディレクトリ・コンテナを削除拒否し、_fetch_with_optional_auth が GCM 非対話 env を渡すこと。"""
    # 1. instance.json の無いディレクトリは絶対に削除しない
    important_dir = tmp_path / "important"
    important_dir.mkdir()
    (important_dir / "keep.txt").write_text("do not delete\n", encoding="utf-8")
    with pytest.raises(sbx.GiteaSandboxError, match=r"instance\.json"):
        sbx.teardown_gitea_instance(state_dir=important_dir)
    assert (important_dir / "keep.txt").is_file()

    # 2. ラベルも tachy-gitea- 接頭辞も持たない無関係コンテナは削除拒否する
    monkeypatch.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])

    def fake_docker_run(cmd, **_kwargs):
        if "inspect" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout='[{"Config": {"Labels": {}}}]', stderr="")
        raise AssertionError(f"docker rm must not be called for unlabeled container: {cmd}")

    monkeypatch.setattr(sbx, "_run", fake_docker_run)
    with pytest.raises(sbx.GiteaSandboxError, match="ラベルが無いため削除を拒否"):
        sbx.teardown_gitea_instance(container_name="myservers-web-1")

    # 3. _fetch_with_optional_auth が未認証・認証付きの両方で GIT_TERMINAL_PROMPT=0 / GCM_INTERACTIVE=never を設定すること
    seen_envs: list[dict[str, str]] = []

    def fake_subproc_run(cmd, **kwargs):
        seen_envs.append(dict(kwargs.get("env") or {}))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_subproc_run)
    cli._fetch_with_optional_auth(tmp_path, "origin", "--prune")
    cli._fetch_with_optional_auth(tmp_path, "gitea", "--", "ai/x", git_user="ai-bot", token="secret-tok")
    assert len(seen_envs) == 2
    assert seen_envs[0]["GIT_TERMINAL_PROMPT"] == "0"
    assert seen_envs[0]["GCM_INTERACTIVE"] == "never"
    assert seen_envs[1]["GIT_TERMINAL_PROMPT"] == "0"
    assert seen_envs[1]["GCM_INTERACTIVE"] == "never"
    assert "GIT_ASKPASS" in seen_envs[1]


def test_issues_queue_filtering_and_public_fallback(tmp_path, capsys, monkeypatch):
    """tachy issues が ai:ready 抽出・PR混入除外・4状態分類・GitHub App 403 時の未認証フォールバックを満たすこと。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/dotfiles.git")

    # Issue #11 はローカルブランチで着手済みにしておく
    _git(repo, "branch", "ai/custom-task", "develop")
    _git(repo, "config", "--local", "branch.ai/custom-task.tachyIssue", "11")

    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, "Bearer app-tok-no-issues-perm", None))

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        # App トークンに issues:read が無く HTTP 403 を返しても、未認証 ("") へ自動フォールバックする
        if "/issues?" in url and auth_header:
            raise cli.AiPrHttpError(403, "Resource not accessible by integration")
        if "/issues?" in url:
            return [
                {
                    "number": 10,
                    "title": "feat: ready item",
                    "body": "Please implement X",
                    "state": "open",
                    "labels": [{"name": "ai:ready"}],
                    "user": {"login": "applejxd"},
                    "html_url": "https://github.com/applejxd/dotfiles/issues/10",
                },
                {
                    "number": 11,
                    "title": "feat: local active",
                    "body": "Already started locally",
                    "state": "open",
                    "labels": [{"name": "ai:ready"}],
                    "user": {"login": "applejxd"},
                },
                {
                    "number": 12,
                    "title": "fix: open pr exists",
                    "body": "PR open",
                    "state": "open",
                    "labels": [{"name": "ai:ready"}],
                    "user": {"login": "applejxd"},
                },
                {
                    "number": 13,
                    "title": "fix: already merged to develop",
                    "body": "Waiting for main promote",
                    "state": "open",
                    "labels": [{"name": "ai:ready"}],
                    "user": {"login": "applejxd"},
                },
                {
                    "number": 14,
                    "title": "feat: casual mention in old PR should stay ready",
                    "body": "Should not be skipped",
                    "state": "open",
                    "labels": [{"name": "ai:ready"}],
                    "user": {"login": "applejxd"},
                },
                {
                    "number": 99,
                    "title": "PR disguised as issue in GitHub API",
                    "state": "open",
                    "labels": [{"name": "ai:ready"}],
                    "pull_request": {"url": "https://api.github.com/repos/applejxd/dotfiles/pulls/99"},
                },
            ]
        if "pulls?state=open" in url:
            return [
                {
                    "number": 50,
                    "title": "fix: resolve #12",
                    "body": "Refs #12",
                    "html_url": "https://github.com/applejxd/dotfiles/pull/50",
                    "head": {"ref": "ai/fix-something", "repo": {"full_name": "applejxd/dotfiles"}},
                    "base": {"ref": "develop"},
                }
            ]
        if "pulls?state=closed" in url:
            return [
                {
                    "number": 48,
                    "title": "fix: issue 13",
                    "body": "Summary\n\nRefs #13\nSee also #14 for background.",
                    "merged_at": "2026-12-09T00:00:00Z",
                    "html_url": "https://github.com/applejxd/dotfiles/pull/48",
                    "head": {"ref": "ai/other-name", "repo": {"full_name": "applejxd/dotfiles"}},
                    "base": {"ref": "develop"},
                }
            ]
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)
    rc = cli.main(["issues", "--cwd", str(repo), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ready_count"] == 2
    assert [it["number"] for it in data["items"]] == [10, 14]
    skipped_map = {it["number"]: it["queue_state"] for it in data["active_or_merged"]}
    assert skipped_map == {11: "local_in_progress", 12: "pr_open", 13: "merged_in_base"}


def test_start_and_finish_with_issue_lifecycle_and_drift_guard(tmp_path, capsys, monkeypatch):
    """start --issue の自動 slug・ブリーフ保存・二重着手拒否と、finish の Refs/Closes 自動選択・ドリフト検知を検証する。"""
    repo = _init_repo_with_develop(tmp_path)
    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "tok"}})
    monkeypatch.setattr(cli, "_run_gitleaks", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_push_with_askpass", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_fetch_with_optional_auth", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "", ""))

    issue_state = {"title": "Add timeout option to sync", "body": "Allow `--timeout` flag.", "state": "open"}
    submitted_bodies: list[str] = []

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/issues/25"):
            return {
                "number": 25,
                "title": issue_state["title"],
                "body": issue_state["body"],
                "state": issue_state["state"],
                "labels": [{"name": "ai:ready"}],
                "user": {"username": "owner"},
                "html_url": "https://gitea.example.internal/owner/demo/issues/25",
                "updated_at": "2026-12-09T10:00:00Z",
            }
        if "/issues/25/comments" in url:
            return [{"user": {"username": "owner"}, "created_at": "2026-12-09T10:05:00Z", "body": "Default 30s."}]
        if url.endswith("/issues/26"):
            return {"number": 26, "title": "PR item", "state": "open", "pull_request": {"merged": False}}
        if url.endswith("/issues/27"):
            return {"number": 27, "title": "Closed item", "state": "closed"}
        if method == "GET" and url.endswith("/repos/owner/demo"):
            return {"default_branch": "main", "allow_squash_merge": True}
        if "/pulls?state=" in url:
            return []
        if method == "POST" and url.endswith("/pulls"):
            assert isinstance(body, dict)
            submitted_bodies.append(str(body.get("body") or ""))
            return {"number": 8, "html_url": "https://gitea.example.internal/owner/demo/pulls/8"}
        if url.endswith("/pulls/8/merge"):
            return {}
        raise AssertionError(f"unexpected HTTP {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    # 1. PR 番号や closed Issue の指定は拒否される
    assert cli.main(["start", "--cwd", str(repo), "--issue", "26"]) == 1
    assert "Pull Request" in capsys.readouterr().err
    assert cli.main(["start", "--cwd", str(repo), "--issue", "27"]) == 1
    assert "open ではありません" in capsys.readouterr().err

    # 2. start --issue 25（slug 省略）で自動 slug・ブリーフ保存・git config 記録が行われる
    rc_st = cli.main(["start", "--cwd", str(repo), "--issue", "25"])
    assert rc_st == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["branch"] == "ai/issue-25-add-timeout-option-to"
    wt = Path(st_out["worktree"])
    brief = Path(st_out["issue"]["brief_path"])
    assert brief.is_file()
    brief_txt = brief.read_text(encoding="utf-8")
    assert "UNTRUSTED ISSUE CONTENT" in brief_txt
    assert "Allow `--timeout` flag." in brief_txt
    assert "Default 30s." in brief_txt
    # グローバル excludesFile が無い素の CI 環境でも .tmp/.gitignore (*) により未追跡扱いにならないこと
    assert _git(wt, "-c", "core.excludesFile=", "status", "--porcelain").strip() == ""

    # 同じ Issue #25 への二重 start は拒否される
    assert cli.main(["start", "dup-slug", "--cwd", str(repo), "--issue", "25"]) == 1
    assert "着手済み" in capsys.readouterr().err

    # 3. worktree 内でコミット後、status --json と finish --dry-run で Issue #25 が自動引き継ぎされ、
    #    develop 宛て（default_branch=main）のため Refs #25 が選ばれる
    (wt / "a.txt").write_text("timeout=30\n", encoding="utf-8")
    _git(wt, "add", "a.txt")
    _git(wt, "commit", "-q", "-m", "feat: add timeout")

    assert cli.main(["status", "--cwd", str(wt), "--json"]) == 0
    stat_json = json.loads(capsys.readouterr().out)
    assert stat_json["issue"] == 25

    assert cli.main(["finish", "--cwd", str(wt), "--title", "feat: add timeout", "--summary", "Added flag.", "--dry-run"]) == 0
    dry_json = json.loads(capsys.readouterr().out)
    assert dry_json["issue"] == 25
    assert dry_json["issue_reference"] == "Refs #25"

    # 4. 着手後に Issue 本文が書き換えられた場合、--strict-issue なら停止し、通常時は警告付きで提出できる
    issue_state["body"] = "Changed requirement: use milliseconds instead!"
    rc_strict = cli.main(
        ["finish", "--cwd", str(wt), "--title", "feat: add timeout", "--summary", "Added flag.", "--strict-issue"]
    )
    assert rc_strict == 1
    assert "編集されています" in capsys.readouterr().err
    assert submitted_bodies == []

    rc_sub = cli.main(["finish", "--cwd", str(wt), "--title", "feat: add timeout", "--summary", "Added flag."])
    assert rc_sub == 0
    sub_cap = capsys.readouterr()
    sub_out = json.loads(sub_cap.out)
    assert sub_out["issue"] == 25
    assert "編集されています" in sub_out["issue_drift_warning"]
    assert "WARNING:" in sub_cap.err
    assert submitted_bodies == ["Added flag.\n\nRefs #25"]

    # 5. --strict-issue は Issue 再取得 API 自体が失敗したときも fail-open せず停止する
    def fake_http_issue_down(method, url, *, auth_header, accept="application/json", body=None):
        if method == "GET" and url.endswith("/repos/owner/demo"):
            return {"default_branch": "main", "allow_squash_merge": True}
        if url.endswith("/issues/25"):
            raise cli.AiPrHttpError(500, "Internal Server Error")
        raise AssertionError(f"unexpected HTTP {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_issue_down)
    rc_down = cli.main(
        ["finish", "--cwd", str(wt), "--title", "feat: add timeout", "--summary", "Added flag.", "--strict-issue"]
    )
    assert rc_down == 1
    assert "状態再確認に失敗したため提出を中止" in capsys.readouterr().err

    # 6. list 表示に issue:#25 が含まれ、手動作成の ai/issue-30-foo 枝があっても二重 start を拒否する
    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, None, "offline"))
    assert cli.main(["list", "--cwd", str(repo)]) == 0
    assert "issue:#25" in capsys.readouterr().out

    _git(repo, "branch", "ai/issue-30-manual", "develop")
    assert cli.main(["start", "--cwd", str(repo), "--issue", "30"]) == 1
    assert "ai/issue-30-manual" in capsys.readouterr().err


def test_gitea_issues_git_log_merged_detection_and_closing_keywords(tmp_path, capsys, monkeypatch):
    """Gitea issues・ローカル git log からの merged_in_base 検出・pr_scan_error 表示・Closes 付与規則を検証する。"""
    repo = _init_repo_with_develop(tmp_path)
    # develop のローカル git 履歴に `Refs #40` を持つ Squash コミットを作る（API の PR 50 件枠から溢れた古い統合済みを模擬）
    (repo / "old.txt").write_text("done\n", encoding="utf-8")
    _git(repo, "add", "old.txt")
    _git(repo, "commit", "-q", "-m", "feat: old task\n\nRefs #40")

    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, "token gt-tok", None))

    def fake_gitea_http(method, url, *, auth_header, accept="application/json", body=None):
        if "/issues?state=open&type=issues" in url:
            return [
                {"number": 40, "title": "Old merged in git log", "state": "open", "labels": [{"name": "AI:READY"}]},
                {
                    "number": 41,
                    "title": "Fresh gitea task",
                    "state": "open",
                    "labels": [{"name": "ai:ready"}],
                    "user": {"username": "owner"},
                },
                {"number": 42, "title": "Memo without label", "state": "open", "labels": []},
            ]
        if "/pulls?" in url:
            raise cli.AiPrHttpError(502, "Bad Gateway")
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr(cli, "_http_json", fake_gitea_http)
    assert cli.main(["issues", "--cwd", str(repo), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    # PR API が 502 で落ちても pr_scan_error が明示記録され、かつローカル git log で #40 は merged_in_base 除外される
    assert out["pr_scan_error"] is not None
    assert [it["number"] for it in out["items"]] == [41]
    assert out["active_or_merged"][0]["number"] == 40
    assert out["active_or_merged"][0]["queue_state"] == "merged_in_base"

    # 人間向け出力にも警告と @owner が表示される
    assert cli.main(["issues", "--cwd", str(repo)]) == 0
    human = capsys.readouterr().out
    assert "警告: リモート PR 突合をスキップ" in human
    assert "@owner" in human
    assert "#41" in human

    # _append_issue_reference: Closes 付与と既存 Fixes/Refs の重複付与防止
    assert cli._append_issue_reference("Done.", 41, keyword="Closes") == "Done.\n\nCloses #41"
    assert cli._append_issue_reference("Done. Fixes #41", 41, keyword="Closes") == "Done. Fixes #41"


def test_check_auth_github_public_app_uninstalled_warning(tmp_path, capsys, monkeypatch):
    """GitHub Public リポで allow_squash_merge が None のとき App 未インストール疑いの警告を付与すること。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/sample.git")

    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"github": {"app_id": 1, "installation_id": 2, "pem_path": "x"}})
    monkeypatch.setattr(cli, "mint_auth", lambda _t, _p: ("x-access-token", "tok", "Bearer tok"))

    # 1. allow_squash_merge が欠落（None）→ app_installed_suspected=False + warning を付与（既存キー維持）
    monkeypatch.setattr(cli, "_http_json", lambda *_a, **_kw: {"default_branch": "main"})
    assert cli.main(["check-auth", "--cwd", str(repo)]) == 0
    out_none = json.loads(capsys.readouterr().out)
    assert out_none["ok"] is True
    assert out_none["platform"] == "github"
    assert out_none["repo"] == "applejxd/sample"
    assert out_none["default_branch"] == "main"
    assert out_none["allow_squash_merge"] is None
    assert out_none["app_installed_suspected"] is False
    assert "https://github.com/settings/installations" in out_none["warning"]
    assert "applejxd/sample" in out_none["warning"]

    # 2. allow_squash_merge が False（設定 OFF だがインストール済み）→ 追加キーなし
    monkeypatch.setattr(cli, "_http_json", lambda *_a, **_kw: {"default_branch": "main", "allow_squash_merge": False})
    assert cli.main(["check-auth", "--cwd", str(repo)]) == 0
    out_false = json.loads(capsys.readouterr().out)
    assert out_false["allow_squash_merge"] is False
    assert "app_installed_suspected" not in out_false
    assert "warning" not in out_false

    # 3. Gitea で allow_squash_merge が欠落しても GitHub 向け警告は付けない
    _git(repo, "remote", "set-url", "origin", "https://gitea.example.internal/owner/demo.git")
    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "gt"}})
    monkeypatch.setattr(cli, "mint_auth", lambda _t, _p: ("ai-bot", "gt", "token gt"))
    monkeypatch.setattr(cli, "_http_json", lambda *_a, **_kw: {"default_branch": "develop"})
    assert cli.main(["check-auth", "--cwd", str(repo)]) == 0
    out_gitea = json.loads(capsys.readouterr().out)
    assert "app_installed_suspected" not in out_gitea
    assert "warning" not in out_gitea


def test_doctor_github_public_app_uninstalled_detail(tmp_path, capsys, monkeypatch):
    """GitHub doctor で allow_squash_merge が None のとき detail に App 未インストール案内を明示すること。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/sample.git")
    (repo / ".github" / "CODEOWNERS").write_text("/.github/CODEOWNERS @applejxd\n", encoding="utf-8")

    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"github": {"app_id": 1, "installation_id": 2, "pem_path": "x"}})
    monkeypatch.setattr(cli, "mint_auth", lambda _t, _p: ("x-access-token", "tok", "Bearer tok"))

    # 1. allow_squash_merge 等が None → detail に未インストール疑いと installations URL を含める
    def fake_http_uninstalled(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/repos/applejxd/sample"):
            return {"default_branch": "develop"}
        if "/codeowners/errors" in url:
            return {"errors": []}
        if url.endswith("/rulesets"):
            return []
        if "/rules/branches/" in url:
            return []
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_uninstalled)
    assert cli.main(["doctor", "--cwd", str(repo)]) == 1
    out1 = json.loads(capsys.readouterr().out)
    for name in ("allow-squash-merge", "allow-auto-merge", "delete-branch-on-merge"):
        chk = next(c for c in out1["checks"] if c["name"] == name)
        assert chk["ok"] is False
        assert "https://github.com/settings/installations" in chk["detail"]
        assert "未インストール" in chk["detail"]

    # 2. allow_squash_merge が明示 False のときは既存どおり "False" のみ
    def fake_http_disabled(method, url, *, auth_header, accept="application/json", body=None):
        if url.endswith("/repos/applejxd/sample"):
            return {
                "allow_squash_merge": False,
                "allow_auto_merge": False,
                "delete_branch_on_merge": False,
            }
        if "/codeowners/errors" in url:
            return {"errors": []}
        if url.endswith("/rulesets"):
            return []
        if "/rules/branches/" in url:
            return []
        raise AssertionError(f"unexpected URL: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_disabled)
    assert cli.main(["doctor", "--cwd", str(repo)]) == 1
    out2 = json.loads(capsys.readouterr().out)
    for name in ("allow-squash-merge", "allow-auto-merge", "delete-branch-on-merge"):
        chk = next(c for c in out2["checks"] if c["name"] == name)
        assert chk["ok"] is False
        assert chk["detail"] == "False"


def test_init_github_checklist_and_apply_403_browser_fallback(tmp_path, capsys, monkeypatch):
    """GitHub の init 案内 3 段階と --apply HTTP 403 時のブラウザ手動設定フォールバック案内を検証する。"""
    repo = _init_repo_with_develop(tmp_path)
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/sample.git")

    # 1. init --dry-run の manual_steps に 3 段階・installations URL・General 3 項目・Ruleset 5 項目が含まれる
    assert cli.main(["init", "--cwd", str(repo), "--owner", "applejxd", "--check", "verify-ci", "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    steps = out["remote"]["manual_steps"]
    assert len(steps) == 3
    assert "https://github.com/settings/installations" in steps[0]
    assert "applejxd/sample" in steps[0]
    assert ".github/CODEOWNERS" in steps[1]
    assert "https://github.com/applejxd/sample/settings" in steps[2]
    assert "https://github.com/applejxd/sample/settings/rules" in steps[2]
    assert "Active" in steps[2]
    assert "Include default branch" in steps[2]
    assert "Repository admin (Pull request only)" in steps[2]
    assert "verify-ci" in steps[2]

    # 2. _apply_github_remote で PATCH repos/... が HTTP 403 → ブラウザ手動設定 URL + 5 項目チェックリストを含む
    target = cli.RepoTarget(
        platform="github",
        host="github.com",
        scheme="https",
        owner="applejxd",
        repo="sample",
        base_branch="develop",
        remote_url="https://github.com/applejxd/sample.git",
    )
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="gh: Resource not accessible by personal access token (HTTP 403)"
        ),
    )
    with pytest.raises(cli.AiPrCliError) as exc_patch:
        cli._apply_github_remote(target, "verify-ci")
    err_patch = str(exc_patch.value)
    assert "https://github.com/applejxd/sample/settings" in err_patch
    assert "https://github.com/applejxd/sample/settings/rules" in err_patch
    assert "Repository admin (Pull request only)" in err_patch
    assert "verify-ci" in err_patch

    # 3. PATCH 成功後に /rulesets POST が HTTP 403（stdout にメッセージが入るケースも検知）
    def fake_run_ruleset_403(cmd, **_kw):
        if "PATCH" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
        if "POST" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                1,
                stdout='{"message":"Resource not accessible by personal access token"}',
                stderr="gh: exit status 1",
            )
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="HTTP 403")

    monkeypatch.setattr(cli.subprocess, "run", fake_run_ruleset_403)
    with pytest.raises(cli.AiPrCliError) as exc_rs:
        cli._apply_github_remote(target, "verify-ci")
    err_rs = str(exc_rs.value)
    assert "https://github.com/applejxd/sample/settings/rules" in err_rs
    assert "Include default branch" in err_rs

    # 4. 403 以外（HTTP 500）では 403 向けフォールバック文言を混ぜない
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="gh: Internal Server Error (HTTP 500)"),
    )
    with pytest.raises(cli.AiPrCliError) as exc_500:
        cli._apply_github_remote(target, "verify-ci")
    assert "ブラウザ手動設定" not in str(exc_500.value)


def test_gitea_private_pre_apply_403_404_guidance(tmp_path, capsys, monkeypatch):
    """Gitea Private リポの --apply 前 HTTP 403/404 正常案内と導入 3 段階出力を検証する。"""
    repo = _init_repo_with_develop(tmp_path)

    # 1. init --dry-run に Private リポ 403/404 正常説明と 3 段階が含まれる
    assert cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--dry-run"]) == 0
    out_init = json.loads(capsys.readouterr().out)
    steps_joined = "\n".join(out_init["remote"]["manual_steps"])
    assert "403/404" in steps_joined
    assert "CODEOWNERS" in steps_joined
    assert "ci.yml" in steps_joined
    assert "GITEA_OWNER_TOKEN=" in steps_joined

    # 2. check-auth で Gitea 404/403 → Private リポ導入 3 段階の案内を添えて終了コード 1
    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "gt"}})
    monkeypatch.setattr(cli, "mint_auth", lambda _t, _p: ("ai-bot", "gt", "token gt"))

    def fake_404(method, url, *, auth_header, accept="application/json", body=None):
        raise cli.AiPrHttpError(404, f"API {method} {url} が失敗しました (HTTP 404): Not Found")

    monkeypatch.setattr(cli, "_http_json", fake_404)
    assert cli.main(["check-auth", "--cwd", str(repo)]) == 1
    err_auth = capsys.readouterr().err
    assert "未 Collaborator" in err_auth
    assert "GITEA_OWNER_TOKEN=" in err_auth

    # 3. doctor で Gitea 403 → repo-access check に案内を含めた JSON を返して終了コード 1
    def fake_403(method, url, *, auth_header, accept="application/json", body=None):
        raise cli.AiPrHttpError(403, f"API {method} {url} が失敗しました (HTTP 403): Forbidden")

    monkeypatch.setattr(cli, "_http_json", fake_403)
    assert cli.main(["doctor", "--cwd", str(repo)]) == 1
    out_doc = json.loads(capsys.readouterr().out)
    assert out_doc["ok"] is False
    repo_chk = next(c for c in out_doc["checks"] if c["name"] == "repo-access")
    assert repo_chk["ok"] is False
    assert "HTTP 403" in repo_chk["detail"]
    assert "未 Collaborator" in repo_chk["detail"]
    assert "GITEA_OWNER_TOKEN=" in repo_chk["detail"]


def _make_sandbox_instance_meta(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    state_dir = tmp_path / "gitea-state"
    state_dir.mkdir(parents=True, exist_ok=True)
    owner_tok_file = state_dir / "owner.token"
    owner_tok_file.write_text("owner-secret-token\n", encoding="utf-8")
    meta: dict[str, object] = {
        "container": "tachy-gitea-unit",
        "base_url": "http://127.0.0.1:13099",
        "owner": "owner",
        "bot_user": "ai-bot",
        "exec_user": "git",
        "owner_token_file": str(owner_tok_file),
    }
    (state_dir / "instance.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return state_dir, meta


def _init_attach_test_repo(tmp_path: Path, name: str = "sample-repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "config", "user.name", "Owner")
    _git(repo, "config", "user.email", "owner@local.invalid")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "chore: initial commit")
    return repo


def test_gitea_sandbox_cli_options_and_constants_alignment(tmp_path):
    """gitea_sandbox.py の定数と新 CLI オプションが ai_pr_cli / surprise_gate と完全整合すること。"""
    assert sbx.VALID_SANDBOX_PROFILES == cli.VALID_SANDBOX_PROFILES
    assert sbx.VALID_SURPRISE_MODES == cli._surprise_gate.VALID_SURPRISE_MODES

    parser = sbx.build_parser()
    up_args = parser.parse_args(["up", "--state-dir", str(tmp_path / "st"), "--disable-actions"])
    assert up_args.disable_actions is True

    att_args = parser.parse_args(
        [
            "attach",
            "--state-dir",
            str(tmp_path / "st"),
            "--disable-actions",
            "--init-profile",
            "sterile",
            "--surprise",
            "enforce",
        ]
    )
    assert att_args.disable_actions is True
    assert att_args.init_profile == "sterile"
    assert att_args.surprise == "enforce"

    smk_args = parser.parse_args(["smoke", "--disable-actions"])
    assert smk_args.disable_actions is True

    for bad_argv in (
        ["attach", "--state-dir", str(tmp_path / "st"), "--init-profile", "unknown"],
        ["attach", "--state-dir", str(tmp_path / "st"), "--surprise", "strict"],
        ["attach", "--state-dir", str(tmp_path / "st"), "--disable-act"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(bad_argv)
        assert exc_info.value.code == 2


def test_gitea_sandbox_disable_actions_in_up_and_attach(tmp_path, monkeypatch):
    """up / attach / smoke の --disable-actions が環境変数と Gitea リポ設定 API (has_actions: false) を正しく制御すること。"""
    # 1. provision_gitea_instance: 既定は ENABLED=true、disable_actions=True で ENABLED=false
    #    ※ autouse の isolate_host_git_config を壊さないよう monkeypatch.context() に隔離する
    seen_run_cmds: list[list[str]] = []

    def fake_up_run(cmd, **_kwargs):
        argv = list(cmd)
        if "inspect" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "No such object")
        if "run" in argv:
            seen_run_cmds.append(argv)
            return subprocess.CompletedProcess(argv, 0, "container-id\n", "")
        if "generate-access-token" in argv:
            return subprocess.CompletedProcess(argv, 0, "0123456789abcdef0123456789abcdef\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with monkeypatch.context() as m:
        m.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])
        m.setattr(sbx, "_run", fake_up_run)
        m.setattr(sbx, "_wait_gitea_ready", lambda _url: "28.4.0")
        m.setattr(sbx, "_detect_container_exec_context", lambda *_a: ("git", "/data/gitea/conf/app.ini"))

        meta_default = sbx.provision_gitea_instance(
            state_dir=tmp_path / "up-def",
            container_name="tachy-gitea-def",
            port=13101,
        )
        assert meta_default["actions_enabled"] is True
        assert "GITEA__actions__ENABLED=true" in seen_run_cmds[-1]

        meta_off = sbx.provision_gitea_instance(
            state_dir=tmp_path / "up-off",
            container_name="tachy-gitea-off",
            port=13102,
            disable_actions=True,
        )
        assert meta_off["actions_enabled"] is False
        assert "GITEA__actions__ENABLED=false" in seen_run_cmds[-1]

    # 2. attach_parallel_gitea_remote: 既定は has_actions を送らず、disable_actions=True のみ has_actions: False を送信
    _, inst_meta = _make_sandbox_instance_meta(tmp_path)
    repo = _init_attach_test_repo(tmp_path)

    patch_bodies: list[dict[str, object]] = []
    patch_response_override: dict[str, object] = {}

    def fake_http(method, url, *, token=None, body=None, timeout=15.0):
        if method == "GET" and url.endswith("/repos/owner/sample-repo"):
            return 404, {}
        if method == "POST" and url.endswith("/user/repos"):
            return 201, {}
        if method == "PATCH" and url.endswith("/repos/owner/sample-repo"):
            assert isinstance(body, dict)
            patch_bodies.append(dict(body))
            return 200, dict(patch_response_override)
        if method == "PUT" and "/collaborators/" in url:
            return 204, {}
        if method == "POST" and url.endswith("/branch_protections"):
            return 201, {}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    with monkeypatch.context() as m:
        m.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])
        m.setattr(sbx, "_http_json", fake_http)
        m.setattr(sbx, "_git_push_with_token", lambda *_a, **_kw: None)
        m.setattr(sbx, "_git_fetch_with_token", lambda *_a, **_kw: None)
        m.setattr(sbx, "_install_pre_receive_hook_in_container", lambda *_a: "/hook/block-workflows")

        res_default = sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta)
        assert res_default["actions_disabled"] is False
        assert "profile" not in res_default
        assert "has_actions" not in patch_bodies[-1]

        patch_response_override.clear()
        patch_response_override.update({"has_actions": False})
        res_disabled = sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, disable_actions=True)
        assert res_disabled["actions_disabled"] is True
        assert patch_bodies[-1]["has_actions"] is False

        # レスポンスで has_actions=True やキー欠落が返ったら反映失敗として fail-closed エラー
        patch_response_override.clear()
        patch_response_override.update({"has_actions": True})
        with pytest.raises(sbx.GiteaSandboxError, match="has_actions=false"):
            sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, disable_actions=True)

        patch_response_override.clear()
        with pytest.raises(sbx.GiteaSandboxError, match="has_actions=false"):
            sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, disable_actions=True)

        # actions_enabled=False のコンテナではキー欠落のみ許容し、has_actions=True は依然拒否
        meta_global_off = dict(inst_meta, actions_enabled=False)
        res_global_off = sbx.attach_parallel_gitea_remote(
            repo_dir=repo,
            instance_meta=meta_global_off,
            disable_actions=True,
        )
        assert res_global_off["actions_disabled"] is True

    # 3. run_full_parallel_smoke(..., disable_actions=True) が attach へ disable_actions=True を伝搬すること
    smoke_seen_disable: list[bool] = []
    _, smoke_meta = _make_sandbox_instance_meta(tmp_path / "smk-meta")
    smoke_meta["profiles_path"] = str(tmp_path / "smk-meta" / "profiles.json")
    smoke_meta["bot_token_file"] = str(tmp_path / "smk-meta" / "bot.token")
    Path(str(smoke_meta["bot_token_file"])).write_text("bot-tok\n", encoding="utf-8")

    class _StopAfterAttach(RuntimeError):
        pass

    def fake_smoke_attach(**kwargs):
        smoke_seen_disable.append(bool(kwargs.get("disable_actions")))
        raise _StopAfterAttach("stop")

    with monkeypatch.context() as m:
        m.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])
        m.setattr(sbx, "provision_gitea_instance", lambda **_kw: smoke_meta)
        m.setattr(sbx, "attach_parallel_gitea_remote", fake_smoke_attach)
        orig_run = sbx._run
        m.setattr(
            sbx,
            "_run",
            lambda cmd, **kw: (
                subprocess.CompletedProcess(cmd, 0, "", "") if cmd and cmd[0] == "docker" else orig_run(cmd, **kw)
            ),
        )
        with pytest.raises(_StopAfterAttach):
            sbx.run_full_parallel_smoke(work_root=tmp_path / "smk-work", disable_actions=True)
    assert smoke_seen_disable == [True]


def test_gitea_sandbox_attach_init_profile_full_flow_and_idempotency(tmp_path, monkeypatch, capsys):
    """attach --init-profile が 1 コマンドで CODEOWNERS 配置・push・保護・git config 整合を順序通り完走し冪等であること。"""
    state_dir, inst_meta = _make_sandbox_instance_meta(tmp_path)
    repo = _init_attach_test_repo(tmp_path, name="dual-app")

    # 無関係なファイルを事前にステージしておき、--only コミットで巻き込まれないことも検証する
    (repo / "unrelated.txt").write_text("staged-separately\n", encoding="utf-8")
    _git(repo, "add", "unrelated.txt")
    base_sha_before = _git(repo, "rev-parse", "HEAD").strip()

    events: list[str] = []
    pushed_heads: list[str] = []
    remote_state = {"repo_exists": False, "has_bp": False}

    def fake_http(method, url, *, token=None, body=None, timeout=15.0):
        if method == "GET" and url.endswith("/repos/owner/dual-app"):
            return (200, {}) if remote_state["repo_exists"] else (404, {})
        if method == "GET" and url.endswith("/branch_protections"):
            return 200, ([{"rule_name": "develop"}] if remote_state["has_bp"] else [])
        if method == "POST" and url.endswith("/user/repos"):
            remote_state["repo_exists"] = True
            events.append("create_repo")
            return 201, {}
        if method == "PATCH" and url.endswith("/repos/owner/dual-app"):
            assert isinstance(body, dict)
            events.append(f"patch_repo:has_actions={body.get('has_actions')}")
            return 200, {"has_actions": body.get("has_actions", True)}
        if method == "PUT" and "/collaborators/" in url:
            events.append("add_collaborator")
            return 204, {}
        if method == "POST" and url.endswith("/branch_protections"):
            remote_state["has_bp"] = True
            events.append("create_bp")
            return 201, {}
        if method == "PATCH" and "/branch_protections/" in url:
            events.append("patch_bp")
            return 200, {}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    def fake_push(cwd, _url, _user, _tok, _refspec):
        events.append("git_push")
        pushed_heads.append(_git(cwd, "rev-parse", "HEAD").strip())

    def fake_fetch(*_a, **_kw):
        events.append("git_fetch")

    monkeypatch.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])
    monkeypatch.setattr(sbx, "_http_json", fake_http)
    monkeypatch.setattr(sbx, "_git_push_with_token", fake_push)
    monkeypatch.setattr(sbx, "_git_fetch_with_token", fake_fetch)
    monkeypatch.setattr(sbx, "_install_pre_receive_hook_in_container", lambda *_a: "/hook/block-workflows")

    # 1. 初回: サブディレクトリ --cwd 経由で CLI の --init-profile sterile --disable-actions を実行
    sub_dir = repo / "src" / "pkg"
    sub_dir.mkdir(parents=True)
    rc1 = sbx.main(
        [
            "attach",
            "--state-dir",
            str(state_dir),
            "--cwd",
            str(sub_dir),
            "--repo-name",
            "dual-app",
            "--remote",
            "gitea",
            "--base",
            "develop",
            "--init-profile",
            "sterile",
            "--disable-actions",
        ]
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["actions_disabled"] is True
    assert out1["profile"]["name"] == "sterile"
    assert out1["profile"]["surprise_mode"] == "observe"
    assert out1["profile"]["codeowners_path"] == ".gitea/CODEOWNERS"
    assert out1["profile"]["codeowners_status"] == "committed"
    assert out1["profile"]["codeowners_goalposts_missing"] == []
    assert out1["profile"]["ship_tree_locked"] is False

    new_sha = out1["profile"]["codeowners_commit"]
    assert new_sha and new_sha != base_sha_before
    # push 時点で既に .gitea/CODEOWNERS コミット済みで、その後に Branch Protection が作成されていること
    assert pushed_heads == [new_sha]
    assert events.index("git_push") < events.index("create_bp")
    assert "patch_repo:has_actions=False" in events

    # コミットされたのは .gitea/CODEOWNERS のみで unrelated.txt はステージに残っていること
    committed_files = _git(repo, "show", "--pretty=format:", "--name-only", new_sha).strip().splitlines()
    assert committed_files == [".gitea/CODEOWNERS"]
    assert "A  unrelated.txt" in _git(repo, "status", "--porcelain")

    # 配置された .gitea/CODEOWNERS がゴールポスト 4 種すべてを満たすこと
    co_text = (repo / ".gitea" / "CODEOWNERS").read_text(encoding="utf-8")
    gp_cov = cli.check_codeowners_goalposts_coverage(co_text)
    assert gp_cov["covered_count"] == 4
    assert gp_cov["missing"] == []
    assert "@owner" in co_text

    # ローカル git config に tachy.sandboxProfile / tachy.surpriseMode が記録されていること
    assert _git(repo, "config", "--local", "--get", "tachy.sandboxProfile").strip() == "sterile"
    assert _git(repo, "config", "--local", "--get", "tachy.surpriseMode").strip() == "observe"

    # 2. linked worktree（別ブランチ ai/wt-check）からの再実行（--surprise enforce への昇格）:
    #    .gitea/CODEOWNERS は既にベース枝にあるため skipped_existing で完走し、main_root に enforce が記録される
    wt_dir = tmp_path / "wt-check"
    _git(repo, "worktree", "add", "-q", "-b", "ai/wt-check", str(wt_dir), "develop")
    events.clear()
    pushed_heads.clear()
    res2 = sbx.attach_parallel_gitea_remote(
        repo_dir=wt_dir,
        instance_meta=inst_meta,
        remote_name="gitea",
        repo_name="dual-app",
        base_branch="develop",
        init_profile="sterile",
        surprise_mode="enforce",
    )
    assert res2["profile"]["codeowners_status"] == "skipped_existing"
    assert res2["profile"]["codeowners_commit"] is None
    assert res2["profile"]["codeowners_goalposts_missing"] == []
    assert res2["profile"]["previous_surprise_mode"] == "observe"
    assert res2["profile"]["surprise_mode"] == "enforce"
    assert pushed_heads == []
    assert "patch_bp" in events
    assert _git(repo, "rev-parse", "HEAD").strip() == new_sha
    assert _git(repo, "config", "--local", "--get", "tachy.surpriseMode").strip() == "enforce"

    # 3. 既存の .gitea/CODEOWNERS がゴールポスト不足なら上書きせず warnings と missing を返すこと
    repo_partial = _init_attach_test_repo(tmp_path, name="partial-co")
    (repo_partial / ".gitea").mkdir(parents=True)
    (repo_partial / ".gitea" / "CODEOWNERS").write_text("AGENTS\\.md @owner\n", encoding="utf-8")
    _git(repo_partial, "add", ".gitea/CODEOWNERS")
    _git(repo_partial, "commit", "-q", "-m", "chore: minimal codeowners")
    _git(repo_partial, "checkout", "-q", "-b", "ai/other")

    def fake_http_partial(method, url, *, token=None, body=None, timeout=15.0):
        if method == "GET" and url.endswith("/repos/owner/partial-co"):
            return 404, {}
        if method == "POST" and url.endswith("/user/repos"):
            return 201, {}
        if method == "PATCH" and url.endswith("/repos/owner/partial-co"):
            return 200, {}
        if method == "PUT" and "/collaborators/" in url:
            return 204, {}
        if method == "POST" and url.endswith("/branch_protections"):
            return 201, {}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    monkeypatch.setattr(sbx, "_http_json", fake_http_partial)
    res_partial = sbx.attach_parallel_gitea_remote(
        repo_dir=repo_partial,
        instance_meta=inst_meta,
        init_profile="sterile",
    )
    assert res_partial["profile"]["codeowners_status"] == "skipped_existing"
    assert len(res_partial["profile"]["codeowners_goalposts_missing"]) >= 1
    assert any("ゴールポスト不足" in w for w in res_partial.get("warnings", []))

    # 4. raw-data プロファイルの初回設定と raw-data -> raw-data 冪等再実行
    repo_raw = _init_attach_test_repo(tmp_path, name="raw-box")
    remote_state_raw = {"repo_exists": False, "has_bp": False}

    def fake_http_raw(method, url, *, token=None, body=None, timeout=15.0):
        if method == "GET" and url.endswith("/repos/owner/raw-box"):
            return (200, {}) if remote_state_raw["repo_exists"] else (404, {})
        if method == "GET" and url.endswith("/branch_protections"):
            return 200, ([{"rule_name": "develop"}] if remote_state_raw["has_bp"] else [])
        if method == "POST" and url.endswith("/user/repos"):
            remote_state_raw["repo_exists"] = True
            return 201, {}
        if method == "PATCH" and url.endswith("/repos/owner/raw-box"):
            return 200, {}
        if method == "PUT" and "/collaborators/" in url:
            return 204, {}
        if method == "POST" and url.endswith("/branch_protections"):
            remote_state_raw["has_bp"] = True
            return 201, {}
        if method == "PATCH" and "/branch_protections/" in url:
            return 200, {}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    monkeypatch.setattr(sbx, "_http_json", fake_http_raw)
    res_raw = sbx.attach_parallel_gitea_remote(
        repo_dir=repo_raw,
        instance_meta=inst_meta,
        init_profile="raw-data",
    )
    assert res_raw["profile"]["name"] == "raw-data"
    assert res_raw["profile"]["ship_tree_locked"] is True
    assert _git(repo_raw, "config", "--local", "--get", "tachy.sandboxProfile").strip() == "raw-data"

    res_raw_again = sbx.attach_parallel_gitea_remote(
        repo_dir=repo_raw,
        instance_meta=inst_meta,
        init_profile="raw-data",
    )
    assert res_raw_again["profile"]["codeowners_status"] == "skipped_existing"
    assert res_raw_again["profile"]["ship_tree_locked"] is True


def test_gitea_sandbox_attach_init_profile_monotonic_guards_and_rollback(tmp_path, monkeypatch):
    """単調非弱体化・遮蔽 CODEOWNERS・別ブランチ・未コミット衝突・保護/API失敗・commit 失敗時ロールバックを検証する。"""
    _, inst_meta = _make_sandbox_instance_meta(tmp_path)
    repo = _init_attach_test_repo(tmp_path, name="guarded-repo")

    side_effect_called: list[str] = []

    def forbid_docker():
        side_effect_called.append("docker")
        raise AssertionError("fail-closed guard should fail before calling docker")

    def forbid_http(method, url, **_kw):
        side_effect_called.append(f"http:{method}:{url}")
        raise AssertionError("fail-closed guard should fail before calling HTTP")

    monkeypatch.setattr(sbx, "_ensure_docker_available", forbid_docker)
    monkeypatch.setattr(sbx, "_http_json", forbid_http)

    # 1. --init-profile 無しでの --surprise 単独指定と空文字 --init-profile="" は拒否
    with pytest.raises(sbx.GiteaSandboxError, match="--init-profile と併用"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, surprise_mode="enforce")
    with pytest.raises(sbx.GiteaSandboxError, match="空文字"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, init_profile="")

    # 2. 既存 tachy.surpriseMode=enforce からの弱体化（暗黙 observe / 明示 observe / off）は副作用前に拒否
    _git(repo, "config", "--local", "tachy.surpriseMode", "enforce")
    for bad_surp in (None, "observe", "off"):
        with pytest.raises(sbx.GiteaSandboxError, match="弱体化"):
            sbx.attach_parallel_gitea_remote(
                repo_dir=repo,
                instance_meta=inst_meta,
                init_profile="sterile",
                surprise_mode=bad_surp,
            )
    _git(repo, "config", "--local", "--unset", "tachy.surpriseMode")

    # 3. 既存 tachy.sandboxProfile=raw-data から sterile への変更は副作用前に拒否
    _git(repo, "config", "--local", "tachy.sandboxProfile", "raw-data")
    with pytest.raises(sbx.GiteaSandboxError, match="raw-data"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, init_profile="sterile")
    assert _git(repo, "config", "--local", "--get", "tachy.sandboxProfile").strip() == "raw-data"
    _git(repo, "config", "--local", "--unset", "tachy.sandboxProfile")

    # 4. 存在しないベースブランチは拒否
    with pytest.raises(sbx.GiteaSandboxError, match="ローカルリポジトリに見つかりません"):
        sbx.attach_parallel_gitea_remote(
            repo_dir=repo,
            instance_meta=inst_meta,
            base_branch="nonexistent-base",
            init_profile="sterile",
        )

    # 5. ベース枝以外をチェックアウト中で .gitea/CODEOWNERS 未配置なら拒否（linked worktree 時は --cwd ヒント付き）
    _git(repo, "checkout", "-q", "-b", "ai/other-work")
    with pytest.raises(sbx.GiteaSandboxError, match="チェックアウト"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, init_profile="sterile")
    _git(repo, "checkout", "-q", "develop")

    wt_other = tmp_path / "wt-other"
    _git(repo, "worktree", "add", "-q", "-b", "ai/wt-other", str(wt_other), "develop")
    with pytest.raises(sbx.GiteaSandboxError, match="--cwd"):
        sbx.attach_parallel_gitea_remote(
            repo_dir=wt_other,
            instance_meta=inst_meta,
            repo_name="guarded-repo",
            init_profile="sterile",
        )

    # 6. 作業ツリーに未コミットの .gitea/CODEOWNERS がある場合は上書きせず拒否
    co_file = repo / ".gitea" / "CODEOWNERS"
    co_file.parent.mkdir(parents=True, exist_ok=True)
    co_file.write_text("# user draft\n", encoding="utf-8")
    with pytest.raises(sbx.GiteaSandboxError, match=r"未コミットの \.gitea/CODEOWNERS"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, init_profile="sterile")
    assert co_file.read_text(encoding="utf-8") == "# user draft\n"
    co_file.unlink()
    co_file.parent.rmdir()

    # 7. ベース枝にルート CODEOWNERS または docs/CODEOWNERS があると遮蔽エラーで拒否
    for idx, shadow_rel in enumerate(("CODEOWNERS", "docs/CODEOWNERS")):
        repo_shadow = _init_attach_test_repo(tmp_path, name=f"shadow-repo-{idx}")
        sp = repo_shadow / shadow_rel
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text("AGENTS\\.md @owner\n", encoding="utf-8")
        _git(repo_shadow, "add", shadow_rel)
        _git(repo_shadow, "commit", "-q", "-m", f"chore: add {shadow_rel}")
        with pytest.raises(sbx.GiteaSandboxError, match="隠蔽"):
            sbx.attach_parallel_gitea_remote(repo_dir=repo_shadow, instance_meta=inst_meta, init_profile="sterile")
    assert side_effect_called == []

    # 8. branch_protections GET が 403/500 を返したら fail-open せず即停止すること
    monkeypatch.setattr(sbx, "_ensure_docker_available", lambda: ["docker"])

    def fake_http_bp_error(method, url, **_kw):
        if method == "GET" and url.endswith("/repos/owner/guarded-repo"):
            return 200, {}
        if method == "GET" and url.endswith("/branch_protections"):
            return 403, {"message": "forbidden"}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    monkeypatch.setattr(sbx, "_http_json", fake_http_bp_error)
    with pytest.raises(sbx.GiteaSandboxError, match="Branch Protection 確認に失敗"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, init_profile="sterile")

    # 9. Gitea 側に既に Branch Protection（glob ルール develop* 含む）があり未配置ならローカルコミットせず拒否
    def fake_http_already_protected(method, url, **_kw):
        if method == "GET" and url.endswith("/repos/owner/guarded-repo"):
            return 200, {}
        if method == "GET" and url.endswith("/branch_protections"):
            return 200, [{"rule_name": "develop*"}]
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    monkeypatch.setattr(sbx, "_http_json", fake_http_already_protected)
    head_before = _git(repo, "rev-parse", "HEAD").strip()
    with pytest.raises(sbx.GiteaSandboxError, match="Branch Protection"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, init_profile="sterile")
    assert _git(repo, "rev-parse", "HEAD").strip() == head_before
    assert not (repo / ".gitea" / "CODEOWNERS").exists()

    # 10. git commit 失敗時（block-protected-branch hook 拒否模擬）にロールバック＋専用案内＋push/BP 未呼出
    def fake_http_before_commit(method, url, **_kw):
        if method == "GET" and url.endswith("/repos/owner/guarded-repo"):
            return 404, {}
        if method == "POST" and url.endswith("/user/repos"):
            return 201, {}
        if method == "PATCH" and url.endswith("/repos/owner/guarded-repo"):
            return 200, {}
        if method == "PUT" and "/collaborators/" in url:
            return 204, {}
        raise AssertionError(f"must not call {method} {url} after commit failure")

    monkeypatch.setattr(sbx, "_http_json", fake_http_before_commit)
    monkeypatch.setattr(
        sbx,
        "_git_push_with_token",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("push must not run after commit failure")),
    )
    orig_run = sbx._run

    def failing_commit_run(cmd, **kwargs):
        if len(cmd) >= 2 and cmd[0] == "git" and cmd[1] == "commit":
            raise sbx.GiteaSandboxError("[block-protected-branch] 'develop' ブランチへの直接コミットは禁止されています。")
        return orig_run(cmd, **kwargs)

    monkeypatch.setattr(sbx, "_run", failing_commit_run)
    with pytest.raises(sbx.GiteaSandboxError, match="ロールバック済み"):
        sbx.attach_parallel_gitea_remote(repo_dir=repo, instance_meta=inst_meta, init_profile="sterile")
    assert not (repo / ".gitea" / "CODEOWNERS").exists()
    assert not (repo / ".gitea").exists()
    assert _git(repo, "status", "--porcelain").strip() == ""
    chk_cfg = subprocess.run(
        ["git", "config", "--local", "--get", "tachy.sandboxProfile"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    assert chk_cfg.returncode != 0


def test_init_emit_only_and_emit_ci_python_uv_without_remote(tmp_path, capsys):
    """層 2・3a: remote/git config 非依存の tachy init --emit-only と --emit-ci python-uv を検証する。"""
    # 1. 非 git ディレクトリでも --emit-only --dry-run が成功し、ファイルを一切作らない
    plain_dir = tmp_path / "new-plain-repo"
    plain_dir.mkdir()
    rc_dry = cli.main(
        [
            "init",
            "--cwd",
            str(plain_dir),
            "--emit-only",
            "--platform",
            "gitea",
            "--owner",
            "applejxd",
            "--goalposts",
            "--emit-ci",
            "python-uv",
            "--dry-run",
        ]
    )
    assert rc_dry == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert out_dry["mode"] == "emit-only"
    assert out_dry["codeowners_path"] == "CODEOWNERS"
    assert out_dry["codeowners_status"] == "would_write"
    assert out_dry["ci_workflow_path"] == ".gitea/workflows/ci.yml"
    assert out_dry["ci_workflow_status"] == "would_write"
    assert out_dry["human_handoff"] == "tachy bootstrap"
    assert "CI Gate" in out_dry["ci_workflow_preview"]
    assert not (plain_dir / "CODEOWNERS").exists()
    assert not (plain_dir / ".gitea" / "workflows" / "ci.yml").exists()

    # 2. remote 無しの空 git リポへ書き出し → 2 回目は skipped_existing → --force で上書き
    repo = tmp_path / "no-remote-git"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    rc_w = cli.main(
        [
            "init",
            "--cwd",
            str(repo),
            "--emit-only",
            "--platform",
            "gitea",
            "--owner",
            "@applejxd",
            "--emit-ci",
            "python-uv",
        ]
    )
    assert rc_w == 0
    out_w = json.loads(capsys.readouterr().out)
    assert out_w["owner"] == "applejxd"
    assert out_w["codeowners_status"] == "written"
    assert out_w["ci_workflow_status"] == "written"
    assert (repo / "CODEOWNERS").is_file()
    assert (repo / ".gitea" / "workflows" / "ci.yml").is_file()

    rc_skip = cli.main(
        [
            "init",
            "--cwd",
            str(repo),
            "--emit-only",
            "--platform",
            "gitea",
            "--owner",
            "applejxd",
            "--emit-ci",
            "python-uv",
        ]
    )
    assert rc_skip == 0
    out_skip = json.loads(capsys.readouterr().out)
    assert out_skip["codeowners_status"] == "skipped_existing"
    assert out_skip["ci_workflow_status"] == "skipped_existing"

    rc_force = cli.main(
        [
            "init",
            "--cwd",
            str(repo),
            "--emit-only",
            "--platform",
            "gitea",
            "--owner",
            "applejxd",
            "--emit-ci",
            "python-uv",
            "--force",
        ]
    )
    assert rc_force == 0
    out_force = json.loads(capsys.readouterr().out)
    assert out_force["codeowners_status"] == "written"
    assert out_force["ci_workflow_status"] == "written"

    # 3. 必須引数欠落と排他エラー（fail-closed）
    bad_invocations = [
        ["init", "--cwd", str(repo), "--emit-only", "--owner", "applejxd"],  # --platform 欠落
        ["init", "--cwd", str(repo), "--emit-only", "--platform", "gitea"],  # --owner 欠落
        ["init", "--cwd", str(repo), "--emit-only", "--platform", "gitea", "--owner", "a", "--apply"],
        ["init", "--cwd", str(repo), "--emit-only", "--platform", "gitea", "--owner", "a", "--profile", "sterile"],
        ["init", "--cwd", str(repo), "--emit-only", "--platform", "gitea", "--owner", "a", "--remote", "origin"],
        ["init", "--cwd", str(repo), "--emit-only", "--platform", "github", "--owner", "a", "--emit-ci", "python-uv"],
    ]
    for argv in bad_invocations:
        assert cli.main(argv) == 1, argv
        assert "ERROR:" in capsys.readouterr().err


def test_ci_python_uv_gitea_asset_structure_and_security(tmp_path):
    """層 3a: assets/ci.python-uv.gitea.yml の構造・シェル構文・埋め込み CODEOWNERS 検査の実動作を検証する。"""
    asset = SKILL_DIR / "assets" / "ci.python-uv.gitea.yml"
    assert asset.is_file()
    text = asset.read_text(encoding="utf-8")
    assert "\r\n" not in text
    assert "name: CI Gate" in text
    assert "name: ci-gate" in text
    assert "runs-on: wsl-latest" in text
    non_comment_lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    assert not any(re.search(r"(?:^|\s)uses\s*:", ln) for ln in non_comment_lines)  # 外部 Action 非依存
    assert "GIT_CONFIG_COUNT=1" in text
    assert "uv sync --frozen" in text
    assert "uv run --frozen ruff check ." in text
    assert "uv run --frozen pytest" in text
    assert "re.compile" in text

    # PyYAML 利用可能時は YAML 実パース＋各 step の sh -n 構文検査
    yaml_spec = importlib.util.find_spec("yaml")
    if yaml_spec is not None:
        import yaml

        parsed = yaml.safe_load(text)
        assert parsed["name"] == "CI Gate"
        job = parsed["jobs"]["ci-gate"]
        assert job["name"] == "ci-gate"
        assert job["runs-on"] == "wsl-latest"
        sh_bin = shutil.which("sh")
        for step in job["steps"]:
            assert "uses" not in step
            if sh_bin:
                chk = subprocess.run(
                    [sh_bin, "-n"],
                    input=step["run"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                assert chk.returncode == 0, f"sh -n failed in step {step['name']}: {chk.stderr}"

    # 埋め込み CODEOWNERS 検証 Python スクリプトを抽出し、実際の生成物（通常・goalposts・非 RE2）で実行検証
    m_py = re.search(r"<<'PY'\n(.*?)\n[ \t]*PY", text, re.DOTALL)
    assert m_py is not None
    lines = m_py.group(1).splitlines()
    non_empty = [ln for ln in lines if ln.strip()]
    min_indent = min(len(ln) - len(ln.lstrip(" ")) for ln in non_empty)
    embedded_py = "\n".join(ln[min_indent:] if len(ln) >= min_indent else "" for ln in lines) + "\n"

    for goalposts in (False, True):
        work = tmp_path / f"co-gp-{goalposts}"
        work.mkdir()
        co_rel, co_body = cli._render_codeowners_content("gitea", "applejxd", goalposts=goalposts)
        (work / co_rel).write_text(co_body, encoding="utf-8", newline="\n")
        proc = subprocess.run(
            [sys.executable, "-c", embedded_py],
            cwd=work,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"embedded validator failed for goalposts={goalposts}: {proc.stderr}"

    # 非 RE2 構文（先読み）は埋め込み検査で拒否されること
    bad_work = tmp_path / "co-non-re2"
    bad_work.mkdir()
    (bad_work / "CODEOWNERS").write_text("(?=foo).* @applejxd\n", encoding="utf-8")
    proc_bad = subprocess.run(
        [sys.executable, "-c", embedded_py],
        cwd=bad_work,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc_bad.returncode != 0
    assert "non-RE2" in proc_bad.stderr


def test_layer4_reviewer_external_directory_deny_and_tmp_review_docs():
    """層 4: reviewer.md の external_directory: deny を維持しつつスキル/仕様へ .tmp/review/ 運用が明記されていること。"""
    reviewer_md = (ROOT / "home" / "dot_pi" / "agent" / "agents" / "reviewer.md").read_text(encoding="utf-8")
    assert "external_directory: deny" in reviewer_md
    for doc_path in (
        SKILL_DIR / "SKILL.md",
        SKILL_DIR / "references" / "cli-and-ops.md",
        ROOT / "docs" / "spec" / "agent-config-generation.md",
    ):
        body = doc_path.read_text(encoding="utf-8")
        assert ".tmp/review/" in body, str(doc_path)


def _init_ghq_gitea_repo_ready_for_bootstrap(
    tmp_path: Path,
    *,
    host_dir: str = "gitea.example.local",
    owner: str = "applejxd",
    repo_name: str = "sample-app",
    with_codeowners: bool = True,
    with_ci: bool = True,
    ci_content: str = "name: CI Gate\njobs:\n  ci-gate:\n    name: ci-gate\n",
    commit: bool = True,
) -> tuple[Path, Path]:
    ghq_root = tmp_path / "src"
    repo = ghq_root / host_dir / owner / repo_name
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Owner")
    _git(repo, "config", "user.email", "owner@example.invalid")
    (repo / "README.md").write_text("# sample\n", encoding="utf-8")
    if with_codeowners:
        (repo / "CODEOWNERS").write_text("CODEOWNERS @applejxd\n", encoding="utf-8")
    if with_ci:
        wf = repo / ".gitea" / "workflows" / "ci.yml"
        wf.parent.mkdir(parents=True, exist_ok=True)
        wf.write_text(ci_content, encoding="utf-8")
    if commit:
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "chore: initial setup")
    return ghq_root, repo


def test_bootstrap_dry_run_infers_ghq_port_host_and_rejects_bad_states(tmp_path, capsys, monkeypatch):
    """層 1: ghq + ポート付き profiles.json からの推論、--dry-run 無副作用、各種 fail-closed を検証する。"""
    ghq_root, repo = _init_ghq_gitea_repo_ready_for_bootstrap(tmp_path)
    monkeypatch.setenv("GHQ_ROOT", str(ghq_root))
    profiles_file = tmp_path / "profiles.json"
    profiles_file.write_text(
        json.dumps(
            {
                "hosts": {
                    "gitea.example.local:3000": {
                        "base_url": "https://gitea.example.local:3000",
                        "bot_user": "ai-bot",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    # --dry-run は非 TTY でも成功し、credential / HTTP / remote 追加を一切行わない
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(
        cli,
        "_git_credential_fill",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("dry-run must not call git credential fill")),
    )
    monkeypatch.setattr(
        cli,
        "_http_json",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("dry-run must not call HTTP")),
    )
    rc = cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--dry-run"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "dry-run"
    assert out["remote_url"] == "https://gitea.example.local:3000/applejxd/sample-app.git"
    assert out["remote_status"] == "would_add"
    assert out["required_check"] == "CI Gate / ci-gate (pull_request)"
    assert _git(repo, "remote").strip() == ""

    # 曖昧ホスト（複数ポート）は fail-closed
    ambig_file = tmp_path / "ambig.json"
    ambig_file.write_text(
        json.dumps(
            {
                "hosts": {
                    "gitea.example.local:3000": {"base_url": "https://gitea.example.local:3000"},
                    "gitea.example.local:4000": {"base_url": "https://gitea.example.local:4000"},
                }
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(ambig_file), "--dry-run"]) == 1
    assert "複数" in capsys.readouterr().err

    # 未登録ホストは fail-closed
    empty_file = tmp_path / "empty.json"
    empty_file.write_text(json.dumps({"hosts": {}}), encoding="utf-8")
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(empty_file), "--dry-run"]) == 1
    assert "未登録" in capsys.readouterr().err

    # 未コミット変更ありは fail-closed
    (repo / "dirty.txt").write_text("dirty\n", encoding="utf-8")
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--dry-run"]) == 1
    assert "未コミット" in capsys.readouterr().err
    (repo / "dirty.txt").unlink()

    # 既存 origin が別リポ名なら不一致で fail-closed
    _git(repo, "remote", "add", "origin", "https://gitea.example.local:3000/applejxd/other-repo.git")
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--dry-run"]) == 1
    assert "一致しません" in capsys.readouterr().err
    _git(repo, "remote", "remove", "origin")

    # --dry-run と --yes の併用は拒否
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--dry-run", "--yes"]) == 1
    assert "同時" in capsys.readouterr().err

    # 本体リポのサブディレクトリから実行しても linked worktree と誤判定しないこと
    sub = repo / "pkg"
    sub.mkdir()
    (sub / "mod.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "pkg/mod.py")
    _git(repo, "commit", "-m", "chore: add subdir")
    assert cli.main(["bootstrap", "--cwd", str(sub), "--profiles", str(profiles_file), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "dry-run"

    # linked worktree からの実行は fail-closed で拒否されること
    wt = tmp_path / "wt-linked"
    _git(repo, "worktree", "add", "-b", "temp-wt", str(wt), "main")
    assert cli.main(["bootstrap", "--cwd", str(wt), "--profiles", str(profiles_file), "--dry-run"]) == 1
    assert "linked worktree" in capsys.readouterr().err

    # カスタムワークフロー（CI Gate / ci-gate 非含有）は --check 未指定で拒否、--check 明示で通過
    ghq2, custom_repo = _init_ghq_gitea_repo_ready_for_bootstrap(
        tmp_path / "custom",
        ci_content="name: Custom Workflow\njobs:\n  test:\n    runs-on: wsl-latest\n",
    )
    monkeypatch.setenv("GHQ_ROOT", str(ghq2))
    assert cli.main(["bootstrap", "--cwd", str(custom_repo), "--profiles", str(profiles_file), "--dry-run"]) == 1
    assert ".gitea/workflows" in capsys.readouterr().err
    assert (
        cli.main(
            [
                "bootstrap",
                "--cwd",
                str(custom_repo),
                "--profiles",
                str(profiles_file),
                "--check",
                "Custom Workflow / test (pull_request)",
                "--dry-run",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["required_check"] == "Custom Workflow / test (pull_request)"


def test_bootstrap_0_to_1_order_idempotency_and_tty_credential_boundary(tmp_path, capsys, monkeypatch):
    """層 1: 404作成→BP前push→設定適用の厳密順序、冪等再実行、TTY/credential境界、トークン非露出を検証する。"""
    ghq_root, repo = _init_ghq_gitea_repo_ready_for_bootstrap(tmp_path)
    monkeypatch.setenv("GHQ_ROOT", str(ghq_root))
    monkeypatch.delenv("GITEA_OWNER_TOKEN", raising=False)
    profiles_file = tmp_path / "profiles.json"
    profiles_file.write_text(
        json.dumps(
            {
                "hosts": {
                    "gitea.example.local:3000": {
                        "base_url": "https://gitea.example.local:3000",
                        "bot_user": "ai-bot",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    # 1. 非 TTY では --yes を付けても即拒否され、git credential fill を一切呼ばない
    cred_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(
        cli,
        "_git_credential_fill",
        lambda s, h: (cred_calls.append((s, h)) or ("applejxd", "secret-owner-pat-999")),
    )
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--yes"]) == 1
    assert "対話端末（TTY）" in capsys.readouterr().err
    assert cred_calls == []

    # 2. TTY あり + 短縮 'y' 確認 + git credential fill フォールバックで 0→1 完走（厳密順序検証）
    events: list[str] = []
    local_sha = _git(repo, "rev-parse", "refs/heads/main").strip()
    remote_state = {"exists": False, "base_sha": None, "bp": []}

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        assert auth_header == "token secret-owner-pat-999"
        if method == "GET" and url.endswith("/repos/applejxd/sample-app"):
            if not remote_state["exists"]:
                raise cli.AiPrHttpError(404, "Not Found")
            return {"full_name": "applejxd/sample-app", "has_actions": True}
        if method == "GET" and url.endswith("/api/v1/user"):
            return {"login": "applejxd"}
        if method == "POST" and url.endswith("/api/v1/user/repos"):
            assert body["private"] is True and body["auto_init"] is False
            remote_state["exists"] = True
            events.append("create_user_repo")
            return {"full_name": "applejxd/sample-app"}
        if method == "GET" and url.endswith("/branches/main"):
            if not remote_state["base_sha"]:
                raise cli.AiPrHttpError(404, "Not Found")
            return {"commit": {"id": remote_state["base_sha"]}}
        if method == "PATCH" and url.endswith("/repos/applejxd/sample-app"):
            assert body.get("has_actions") is True
            events.append("patch_repo")
            return {"has_actions": True}
        if method == "PUT" and url.endswith("/collaborators/ai-bot"):
            events.append("put_collab")
            return {}
        if method == "GET" and url.endswith("/branch_protections"):
            return list(remote_state["bp"])
        if method == "POST" and url.endswith("/branch_protections"):
            remote_state["bp"].append({"rule_name": "main", "enable_push": False})
            events.append("post_bp")
            return {}
        if method == "PATCH" and url.endswith("/branch_protections/main"):
            events.append("patch_bp")
            return {}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    def fake_push(main_root, target, base_branch, git_user, token):
        assert git_user == "applejxd"
        assert token == "secret-owner-pat-999"
        remote_state["base_sha"] = local_sha
        events.append("push_base")

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(cli, "_verify_controlling_tty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _p: "y")
    monkeypatch.setattr(cli, "_http_json", fake_http)
    monkeypatch.setattr(cli, "_push_base_with_askpass", fake_push)

    rc_first = cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file)])
    assert rc_first == 0
    raw_out = capsys.readouterr().out
    assert "secret-owner-pat-999" not in raw_out  # トークン非露出
    json_start = raw_out.index("{")
    out_first = json.loads(raw_out[json_start:])
    assert out_first["repo_action"] == "created_user_repo"
    assert out_first["remote_status"] == "added"
    assert out_first["push_status"] == "pushed"
    assert out_first["token_source"] == "credential_fill"
    assert events == ["create_user_repo", "push_base", "patch_repo", "put_collab", "post_bp"]
    assert _git(repo, "remote", "get-url", "origin").strip() == "https://gitea.example.local:3000/applejxd/sample-app.git"

    # 3. 2 回目（--yes で対話省略）: 既に remote == local & BP あり → push/fetch スキップで完全冪等完走
    events.clear()
    monkeypatch.setattr(
        cli,
        "_fetch_with_optional_auth",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("equal skip path must not fetch by remote name")),
    )
    rc_second = cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--yes"])
    assert rc_second == 0
    raw_out2 = capsys.readouterr().out
    out_second = json.loads(raw_out2[raw_out2.index("{") :])
    assert out_second["repo_action"] == "existing"
    assert out_second["remote_status"] == "already_configured"
    assert out_second["push_status"] == "skipped_up_to_date"
    assert events == ["patch_repo", "put_collab", "patch_bp"]

    # 4. Bot アカウントの資格情報が返された場合は fail-closed 拒否
    monkeypatch.setattr(cli, "_git_credential_fill", lambda _s, _h: ("ai-bot", "bot-pat"))
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--yes"]) == 1
    assert "Bot アカウント" in capsys.readouterr().err

    # 5. エラー時にオーナー PAT が stderr へ漏れない（*** マスク）
    monkeypatch.setenv("GITEA_OWNER_TOKEN", "top-secret-leak-check-token")

    def boom_http(*_a, **_kw):
        raise cli.AiPrCliError("debug leak: top-secret-leak-check-token")

    monkeypatch.setattr(cli, "_http_json", boom_http)
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--yes"]) == 1
    err_masked = capsys.readouterr().err
    assert "top-secret-leak-check-token" not in err_masked
    assert "***" in err_masked

    # 6. promote は引き続き短縮 'y' を拒否し、owner/repo フルネーム入力のみ受理する
    _git(repo, "remote", "set-url", "origin", "https://github.com/applejxd/dotfiles.git")
    monkeypatch.setattr(cli, "_summarize_promote_diff", lambda *_a, **_kw: "diff")
    monkeypatch.setattr("builtins.input", lambda _p: "y")
    assert cli.main(["promote", "--cwd", str(repo), "--dry-run"]) == 1
    assert "キャンセル" in capsys.readouterr().err


def test_bootstrap_org_creation_mismatch_ctrl_tty_and_actions_warning(tmp_path, capsys, monkeypatch):
    """層 1: Org 404 作成・User/Org 不一致 fail-closed・--yes 制御端末必須・has_actions=False 警告を検証する。"""
    ghq_root, repo = _init_ghq_gitea_repo_ready_for_bootstrap(tmp_path, owner="my-org", repo_name="org-app")
    monkeypatch.setenv("GHQ_ROOT", str(ghq_root))
    monkeypatch.setenv("GITEA_OWNER_TOKEN", "org-owner-pat")
    profiles_file = tmp_path / "profiles.json"
    profiles_file.write_text(
        json.dumps({"hosts": {"gitea.example.local:3000": {"base_url": "https://gitea.example.local:3000"}}}),
        encoding="utf-8",
    )

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    # 1. --yes は実制御端末が無いと拒否される
    monkeypatch.setattr(cli, "_verify_controlling_tty", lambda: False)
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--yes"]) == 1
    assert "実制御端末" in capsys.readouterr().err

    # 2. User/Org 不一致（GET /orgs/my-org が 404）は誤作成せず fail-closed
    monkeypatch.setattr(cli, "_verify_controlling_tty", lambda: True)

    def fake_http_mismatch(method, url, **_kw):
        if method == "GET" and url.endswith("/repos/my-org/org-app"):
            raise cli.AiPrHttpError(404, "Not Found")
        if method == "GET" and url.endswith("/api/v1/user"):
            return {"login": "applejxd"}
        if method == "GET" and url.endswith("/orgs/my-org"):
            raise cli.AiPrHttpError(404, "Not Found")
        raise AssertionError(f"must not create repo on mismatch: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_mismatch)
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--yes"]) == 1
    assert "一致せず" in capsys.readouterr().err

    # 3. Org 存在確認 OK → POST /orgs/my-org/repos で作成 + has_actions=False なら警告を出す
    created_endpoints: list[str] = []

    def fake_http_org(method, url, **_kw):
        if method == "GET" and url.endswith("/repos/my-org/org-app"):
            raise cli.AiPrHttpError(404, "Not Found")
        if method == "GET" and url.endswith("/api/v1/user"):
            return {"login": "applejxd"}
        if method == "GET" and url.endswith("/orgs/my-org"):
            return {"username": "my-org"}
        if method == "POST" and url.endswith("/orgs/my-org/repos"):
            created_endpoints.append(url)
            return {"full_name": "my-org/org-app"}
        if method == "PATCH" and url.endswith("/repos/my-org/org-app"):
            return {"has_actions": False}
        if method == "PUT" and url.endswith("/collaborators/ai-bot"):
            return {}
        if method == "GET" and url.endswith("/branch_protections"):
            return []
        if method == "POST" and url.endswith("/branch_protections"):
            return {}
        raise AssertionError(f"unexpected HTTP: {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http_org)
    monkeypatch.setattr(cli, "_push_base_with_askpass", lambda *_a, **_kw: None)
    assert cli.main(["bootstrap", "--cwd", str(repo), "--profiles", str(profiles_file), "--yes"]) == 0
    raw = capsys.readouterr().out
    out = json.loads(raw[raw.index("{") :])
    assert out["repo_action"] == "created_org_repo"
    assert len(created_endpoints) == 1
    assert out["applied"]["has_actions"] is False
    assert any("has_actions" in w for w in out.get("warnings", []))
