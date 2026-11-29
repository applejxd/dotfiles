"""home/dot_agents/skills/ai-pr-pipeline/scripts/ai_pr_cli.py と pre-receive hook の単体試験（ネットワーク不使用）。"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline"
SCRIPT = SKILL_DIR / "scripts" / "ai_pr_cli.py"
HOOK_SCRIPT = SKILL_DIR / "assets" / "pre-receive-block-workflows.sh"

_spec = importlib.util.spec_from_file_location("ai_pr_cli", SCRIPT)
assert _spec is not None and _spec.loader is not None
cli = importlib.util.module_from_spec(_spec)
sys.modules["ai_pr_cli"] = cli
_spec.loader.exec_module(cli)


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
    assert "tachy promote" in help_text
    assert "main 昇格" in help_text
