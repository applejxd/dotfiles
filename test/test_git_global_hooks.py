"""全リポジトリ共通 Git hooks ディスパッチャ・保護ブランチ hook・PowerShell UTF-8 BOM hook の検査。"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOOKS_SRC = ROOT / "home" / "dot_config" / "git" / "hooks"
BOM_SCRIPT = ROOT / "scripts" / "check_ps1_bom.py"
BRANCH_SCRIPT = ROOT / "scripts" / "check_protected_branch.py"


def _install_global_hooks(dest: Path) -> Path:
    hooks_dir = dest / "global-hooks"
    hooks_dir.mkdir(parents=True)
    for src in HOOKS_SRC.glob("executable_*"):
        target = hooks_dir / src.name.removeprefix("executable_")
        target.write_bytes(src.read_bytes())
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return hooks_dir


def _git_env(tmp_path: Path, hooks_dir: Path) -> dict[str, str]:
    gitconfig = tmp_path / "gitconfig"
    hooks_posix = hooks_dir.as_posix()
    gitconfig.write_text(
        f"[core]\n\thooksPath = {hooks_posix}\n[commit]\n\tgpgsign = false\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    for key in [k for k in env if k.startswith("GIT_")]:
        del env[key]
    env.update(
        GIT_CONFIG_GLOBAL=str(gitconfig),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="Test User",
        GIT_AUTHOR_EMAIL="test@example.invalid",
        GIT_COMMITTER_NAME="Test User",
        GIT_COMMITTER_EMAIL="test@example.invalid",
    )
    return env


def _init_repo(repo: Path, env: dict[str, str], branch: str = "main") -> None:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=repo, env=env, check=True)


def test_gitattributes_enforces_lf_on_all_shipped_git_hooks():
    gitattributes = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "home/dot_config/git/hooks/executable_* text eol=lf" in gitattributes
    files = sorted(HOOKS_SRC.glob("executable_*"))
    assert len(files) == 21
    for f in files:
        raw = f.read_bytes()
        assert b"\r" not in raw, f"{f.name} contains CR"
        assert raw.startswith(b"#!/usr/bin/env sh\n"), f.name


def test_all_shipped_git_hooks_pass_shellcheck_when_available():
    shellcheck = shutil.which("shellcheck")
    if shellcheck is None:
        pytest.skip("shellcheck is not installed")
    files = sorted(HOOKS_SRC.glob("executable_*"))
    assert files
    res = subprocess.run(
        [shellcheck, "-s", "sh", *[str(f) for f in files]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_global_pre_commit_blocks_secret_filenames_and_allows_templates(tmp_path: Path):
    hooks_dir = _install_global_hooks(tmp_path)
    env = _git_env(tmp_path, hooks_dir)
    repo = tmp_path / "repo"
    _init_repo(repo, env)

    # .env.example / .env.local.example とスペース・日本語パスは通過すること
    (repo / ".env.example").write_text("API_KEY=\n", encoding="utf-8")
    (repo / ".env.local.example").write_text("API_KEY=\n", encoding="utf-8")
    (repo / "日本語 メモ.md").write_text("# 見出し\n=======\n本文\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", ".env.example", ".env.local.example", "日本語 メモ.md"],
        cwd=repo,
        env=env,
        check=True,
    )
    ok = subprocess.run(
        ["git", "commit", "-m", "feat: add templates and setext heading"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert ok.returncode == 0, ok.stderr

    # .env や *.pem や id_ed25519 はブロックされること
    for secret_name in (".env", ".env.local", "server.pem", "private.key", "id_ed25519"):
        subprocess.run(["git", "reset", "-q", "HEAD"], cwd=repo, env=env, check=False)
        p = repo / secret_name
        p.write_text("placeholder\n", encoding="utf-8")
        subprocess.run(["git", "add", "-f", secret_name], cwd=repo, env=env, check=True)
        bad = subprocess.run(
            ["git", "commit", "-m", f"feat: add {secret_name}"],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert bad.returncode != 0, secret_name
        assert "秘密・鍵ファイルのステージを拒否" in bad.stderr
        p.unlink()


def test_global_pre_commit_blocks_conflict_markers(tmp_path: Path):
    hooks_dir = _install_global_hooks(tmp_path)
    env = _git_env(tmp_path, hooks_dir)
    repo = tmp_path / "repo"
    _init_repo(repo, env)

    marker = "<" * 7 + " HEAD\nour line\n" + "=" * 7 + "\ntheir line\n" + ">" * 7 + " branch\n"
    (repo / "app.txt").write_text(marker, encoding="utf-8")
    subprocess.run(["git", "add", "app.txt"], cwd=repo, env=env, check=True)
    bad = subprocess.run(
        ["git", "commit", "-m", "feat: broken merge"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert bad.returncode != 0
    assert "マージコンフリクトマーカー" in bad.stderr


def test_global_commit_msg_blocks_ai_coauthor_and_allows_human_coauthor(tmp_path: Path):
    hooks_dir = _install_global_hooks(tmp_path)
    env = _git_env(tmp_path, hooks_dir)
    repo = tmp_path / "repo"
    _init_repo(repo, env)

    (repo / "a.txt").write_text("ok\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, env=env, check=True)

    for ai_footer in (
        "Co-Authored-By: Claude <noreply@anthropic.com>",
        "Co-authored-by: GitHub Copilot <copilot@users.noreply.github.com>",
        "🤖 Generated with [Claude Code](https://claude.com/claude-code)",
    ):
        bad = subprocess.run(
            ["git", "commit", "-m", "feat: test", "-m", ai_footer],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert bad.returncode != 0, ai_footer
        assert "AI 共同著者タグ" in bad.stderr

    # 人間の Co-Authored-By（Devin 氏を含む）は通ること
    for human_footer in (
        "Co-Authored-By: Alice <alice@example.invalid>",
        "Co-Authored-By: Devin Smith <devin.smith@example.invalid>",
    ):
        (repo / "a.txt").write_text(f"{human_footer}\n", encoding="utf-8")
        subprocess.run(["git", "add", "a.txt"], cwd=repo, env=env, check=True)
        ok = subprocess.run(
            ["git", "commit", "-m", "feat: pair work", "-m", human_footer],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert ok.returncode == 0, ok.stderr


def test_global_hooks_chain_to_repo_local_hooks_including_worktree_and_pre_push_stdin(tmp_path: Path):
    hooks_dir = _install_global_hooks(tmp_path)
    env = _git_env(tmp_path, hooks_dir)
    repo = tmp_path / "repo"
    _init_repo(repo, env)

    marker_file = tmp_path / "local-hook-ran.txt"
    local_hook = repo / ".git" / "hooks" / "pre-commit"
    local_hook.write_bytes(
        f"#!/usr/bin/env sh\nprintf 'ran\\n' >> '{marker_file.as_posix()}'\n".encode()
    )
    local_hook.chmod(local_hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    (repo / "hello.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.txt"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-m", "feat: v1"], cwd=repo, env=env, check=True)
    assert marker_file.read_text(encoding="utf-8").splitlines() == ["ran"]

    # worktree でも本体の .git/hooks/pre-commit へチェインされること
    wt = tmp_path / "wt"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "ai/test", str(wt)], cwd=repo, env=env, check=True)
    (wt / "hello.txt").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.txt"], cwd=wt, env=env, check=True)
    subprocess.run(["git", "commit", "-m", "feat: v2"], cwd=wt, env=env, check=True)
    assert marker_file.read_text(encoding="utf-8").splitlines() == ["ran", "ran"]

    # pre-push の stdin パススルーとサーバー側 update hook のチェイン
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], env=env, check=True)
    push_stdin = tmp_path / "pre-push-stdin.txt"
    local_pre_push = repo / ".git" / "hooks" / "pre-push"
    local_pre_push.write_bytes(f"#!/usr/bin/env sh\ncat > '{push_stdin.as_posix()}'\n".encode())
    local_pre_push.chmod(local_pre_push.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    update_marker = tmp_path / "server-update.txt"
    bare_update = bare / "hooks" / "update"
    bare_update.write_bytes(f"#!/usr/bin/env sh\nprintf '%s\\n' \"$1\" >> '{update_marker.as_posix()}'\n".encode())
    bare_update.chmod(bare_update.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=repo, env=env, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, env=env, check=True)
    assert "refs/heads/main" in push_stdin.read_text(encoding="utf-8")
    assert update_marker.read_text(encoding="utf-8").splitlines() == ["refs/heads/main"]


def test_check_protected_branch_blocks_real_commit_and_skips_manual_all_files(tmp_path: Path):
    env = _git_env(tmp_path, _install_global_hooks(tmp_path))
    # グローバル hook は外し、スクリプト単体と実 git commit の挙動を検証する
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    repo = tmp_path / "repo"
    _init_repo(repo, env, branch="develop")

    # 手動 `pre-commit run --all-files` 相当（GIT_AUTHOR_DATE / GIT_INDEX_FILE なし）では 0 で素通り
    manual = subprocess.run(
        [sys.executable, str(BRANCH_SCRIPT)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert manual.returncode == 0

    # 実 git commit 相当の環境変数が渡された場合（または --enforce）では develop をブロック
    commit_env = dict(env, GIT_AUTHOR_DATE="@1700000000 +0000", GIT_INDEX_FILE=str(repo / ".git" / "index"))
    blocked = subprocess.run(
        [sys.executable, str(BRANCH_SCRIPT)],
        cwd=repo,
        env=commit_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert blocked.returncode == 1
    assert "'develop' ブランチへの直接コミットは禁止" in blocked.stderr

    # ai/* ブランチでは実 git commit 時も通過
    subprocess.run(["git", "checkout", "-q", "-b", "ai/ok"], cwd=repo, env=env, check=True)
    allowed = subprocess.run(
        [sys.executable, str(BRANCH_SCRIPT)],
        cwd=repo,
        env=commit_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert allowed.returncode == 0

    # 本物の `git commit` -> `.git/hooks/pre-commit` 経由でも GIT_AUTHOR_DATE / GIT_INDEX_FILE が渡り develop が止まること
    local_hook = repo / ".git" / "hooks" / "pre-commit"
    py_posix = Path(sys.executable).as_posix()
    script_posix = BRANCH_SCRIPT.as_posix()
    local_hook.write_bytes(f"#!/usr/bin/env sh\nexec '{py_posix}' '{script_posix}'\n".encode())
    local_hook.chmod(local_hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    (repo / "f.txt").write_text("ok on ai\n", encoding="utf-8")
    subprocess.run(["git", "add", "f.txt"], cwd=repo, env=env, check=True)
    ok_commit = subprocess.run(
        ["git", "commit", "-m", "feat: allowed on ai/ok"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert ok_commit.returncode == 0, ok_commit.stderr

    subprocess.run(["git", "checkout", "-q", "-b", "develop"], cwd=repo, env=env, check=True)
    (repo / "f2.txt").write_text("bad on develop\n", encoding="utf-8")
    subprocess.run(["git", "add", "f2.txt"], cwd=repo, env=env, check=True)
    bad_commit = subprocess.run(
        ["git", "commit", "-m", "feat: blocked on develop"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert bad_commit.returncode != 0
    assert "'develop' ブランチへの直接コミットは禁止" in bad_commit.stderr


def test_global_pre_commit_falls_back_to_pre_commit_hook_impl_and_skips_mise_shims(tmp_path: Path):
    hooks_dir = _install_global_hooks(tmp_path)
    env = _git_env(tmp_path, hooks_dir)
    repo = tmp_path / "repo"
    _init_repo(repo, env)
    (repo / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")
    (repo / "x.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "x.txt"], cwd=repo, env=env, check=True)

    # 1. mise/shims 配下の壊れた gitleaks / pre-commit は無視し、後ろの実体 pre-commit hook-impl を呼ぶこと
    shim_dir = tmp_path / "mise" / "shims"
    shim_dir.mkdir(parents=True)
    for bad_tool in ("gitleaks", "pre-commit"):
        s = shim_dir / bad_tool
        s.write_bytes(b"#!/usr/bin/env sh\necho 'shim exploded' >&2\nexit 99\n")
        s.chmod(s.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    real_bin = tmp_path / "real-bin"
    real_bin.mkdir()
    called_log = tmp_path / "hook-impl.log"
    fake_pc = real_bin / "pre-commit"
    fake_pc.write_bytes(
        f"#!/usr/bin/env sh\nprintf '%s\\n' \"$*\" >> '{called_log.as_posix()}'\n".encode()
    )
    fake_pc.chmod(fake_pc.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # mise 自体は見つからないようにして shim 除外ロジックと hook-impl 呼び出しを検証する
    sys_dirs = [
        p
        for p in env.get("PATH", "").split(os.pathsep)
        if p and "mise" not in p.lower()
    ]
    env_with_fake = dict(
        env,
        PATH=os.pathsep.join([str(shim_dir), str(real_bin), *sys_dirs]),
    )
    ok = subprocess.run(
        ["git", "commit", "-m", "feat: trigger hook-impl"],
        cwd=repo,
        env=env_with_fake,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    logged = called_log.read_text(encoding="utf-8")
    assert "hook-impl --config=.pre-commit-config.yaml --hook-type=pre-commit" in logged


def test_check_ps1_bom_rejects_missing_bom_and_skips_chezmoitemplates(tmp_path: Path):
    good = tmp_path / "home" / "ok.ps1"
    bad = tmp_path / "home" / "bad.ps1.tmpl"
    exempt = tmp_path / "home" / ".chezmoitemplates" / "powershell" / "part.ps1"
    for p in (good, bad, exempt):
        p.parent.mkdir(parents=True, exist_ok=True)
    good.write_bytes(b"\xef\xbb\xbfWrite-Host 'ok'\n")
    bad.write_bytes(b"Write-Host 'no bom'\n")
    exempt.write_bytes(b"Write-Host 'template fragment'\n")

    res_ok = subprocess.run(
        [sys.executable, str(BOM_SCRIPT), good.as_posix(), exempt.as_posix()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res_ok.returncode == 0

    res_bad = subprocess.run(
        [sys.executable, str(BOM_SCRIPT), good.as_posix(), bad.as_posix(), exempt.as_posix()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res_bad.returncode == 1
    assert "bad.ps1.tmpl" in res_bad.stderr
    assert "part.ps1" not in res_bad.stderr
