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


# --- pre-push の push 先ガード（ADR-0047 §2）---------------------------------------------------
# 許可リスト = global 設定の pushguard.allow（機ごとの config.local から include される値）。
# 「保有する範囲」= github.com/applejxd/ 配下と、NAS の Gitea（host 全体）。会社の org などは公開 repo に書かない。

GUARD_ALLOW = ["github.com/applejxd/", "http://nas.example.test:4000/"]

# (期待, push 先 URL)。ok = 許可（exit 0）/ ng = 拒否（exit 1）
GUARD_CASES = [
    # 保有する範囲
    ("ok", "https://github.com/applejxd/dotfiles.git"),
    ("ok", "https://github.com/applejxd/dotfiles"),
    ("ok", "https://github.com/ApplejXD/dotfiles.git"),
    ("ok", "git@github.com:applejxd/dotfiles.git"),
    ("ok", "ssh://git@github.com/applejxd/dotfiles.git"),
    ("ok", "https://" + "x-access-token" + ":" + "TOKEN" + "@" + "github.com/applejxd/dotfiles.git"),
    ("ok", "http://nas.example.test:4000/applejxd/mytv.git"),
    ("ok", "http://nas.example.test:4000/other-user/anything.git"),
    # ネットワークを通らない宛先は対象外
    ("ok", "/srv/git/bare.git"),
    ("ok", "./bare.git"),
    ("ok", "../bare.git"),
    ("ok", "bare.git"),  # ':' を含まない相対のパスは、git もローカルとして扱う
    ("ok", "sub/bare.git"),
    ("ok", "sub/my repo.git"),
    ("ok", "file:///srv/git/bare.git"),
    ("ok", "http://127.0.0.1:3000/me/repo.git"),  # ループバック（使い捨ての Gitea など）
    ("ok", "http://localhost:3000/me/repo.git"),
    ("ok", "ssh://git@127.0.0.1:2222/me/repo.git"),
    ("ok", "http://[::1]:3000/me/repo.git"),
    # 保有しない範囲
    ("ng", "https://github.com/other/repo.git"),
    ("ng", "git@github.com:other/repo.git"),
    ("ng", "ssh://git@github.com/other/repo.git"),
    ("ng", "git://github.com/other/repo.git"),
    ("ng", "https://someone@github.com/other/repo.git"),
    ("ng", "https://" + "someone" + ":" + "pw" + "@" + "github.com/other/repo.git"),
    ("ng", "https://evil.example@github.com/other/repo.git"),
    # 前方一致・ホスト偽装のすり抜け
    ("ng", "https://github.com/applejxd-evil/repo.git"),
    ("ng", "https://github.com/applejxd2/repo.git"),
    ("ng", "https://github.com.evil.example/applejxd/repo.git"),
    ("ng", "https://evil.example/github.com/applejxd/repo.git"),
    ("ng", "http://nas.example.test:4001/applejxd/mytv.git"),
    ("ng", "http://nas.example.test.evil.example:4000/applejxd/mytv.git"),
    ("ng", "https://github.com:443/applejxd/repo.git"),
    ("ng", "http://127.0.0.1.evil.example/me/repo.git"),  # ループバックの偽装
    ("ng", "http://localhost.evil.example:3000/me/repo.git"),
    ("ng", "http://127.0.0.2:3000/me/repo.git"),
    ("ng", "http://evil.example/127.0.0.1/me/repo.git"),
    # 判定できない形は拒否側に倒す
    ("ng", "https://github.com/applejxd/../other/repo.git"),
    ("ng", "https://github.com/applejxd%2f..%2fother/repo.git"),
    ("ng", "https://github.com/applejxd\\..\\other/repo.git"),
    ("ng", "https://evil.example#@github.com/applejxd/x"),  # authority の偽装（# ? で URL が切れる）
    ("ng", "https://evil.example?@github.com/applejxd/x"),
    ("ng", "http://evil.example#@127.0.0.1/x"),
    # 別 host・scp 形式の別 owner
    ("ng", "https://gitlab.com/applejxd/repo.git"),
    ("ng", "git@gitlab.com:applejxd/repo.git"),
    ("ng", "github.com:other/repo.git"),
    ("ng", "other@github.com:other/repo.git"),
]


def _guard_env(tmp_path: Path, allow: list[str], *, via_include: bool = True) -> tuple[dict[str, str], Path]:
    hooks_dir = _install_global_hooks(tmp_path)
    env = _git_env(tmp_path, hooks_dir)
    lines = "".join(f"\tallow = {a}\n" for a in allow)
    section = f"[pushguard]\n{lines}" if allow else ""
    gitconfig = Path(env["GIT_CONFIG_GLOBAL"])
    if via_include:  # 実機では ~/.config/git/config.local に置く（config.tmpl が include する）
        local = tmp_path / "config.local"
        local.write_text(section, encoding="utf-8")
        with gitconfig.open("a", encoding="utf-8") as f:
            f.write(f"[include]\n\tpath = {local.as_posix()}\n")
    else:
        with gitconfig.open("a", encoding="utf-8") as f:
            f.write(section)
    repo = tmp_path / "repo"
    _init_repo(repo, env)
    return env, repo


def _run_pre_push(repo: Path, env: dict[str, str], url: str) -> subprocess.CompletedProcess[str]:
    # git が pre-push を呼ぶのと同じ引数（$1 = remote 名、$2 = push 先 URL）で、全リポジトリ共通のディスパッチャを実行する
    return subprocess.run(
        ["git", "hook", "run", "pre-push", "--", "origin", url],
        cwd=repo, env=env, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL, check=False,
    )


def test_pre_push_guard_decision_table(tmp_path: Path):
    env, repo = _guard_env(tmp_path, GUARD_ALLOW)
    wrong = []
    for want, url in GUARD_CASES:
        res = _run_pre_push(repo, env, url)
        got = "ok" if res.returncode == 0 else "ng"
        if got != want:
            wrong.append(f"{url}: 期待 {want} / 実際 {got} (rc={res.returncode}) {res.stderr.strip()}")
        if want == "ng":
            assert "[pushguard] 拒否" in res.stderr, (url, res.stderr)
    assert not wrong, "\n".join(wrong)


def test_pre_push_guard_denies_all_network_pushes_when_the_allowlist_is_empty(tmp_path: Path):
    env, repo = _guard_env(tmp_path, [])
    res = _run_pre_push(repo, env, "https://github.com/applejxd/dotfiles.git")
    assert res.returncode == 1
    assert "未設定" in res.stderr
    assert _run_pre_push(repo, env, "/srv/git/bare.git").returncode == 0  # ローカル宛は通る


@pytest.mark.parametrize("allow", [[], ["github.com/example-org/"]])
@pytest.mark.parametrize(
    ("url", "owner_prefix", "repo_prefix"),
    [
        ("git@github.com:My-Org/My-Repo.git", "github.com/my-org/", "github.com/my-org/my-repo/"),
        ("https://gitea.example.test:3000/my-org/my-repo.git/",
         "gitea.example.test:3000/my-org/", "gitea.example.test:3000/my-org/my-repo/"),
        ("https://github.com/my-org/", "github.com/my-org/", None),
        ("https://gitea.example.test:3000/", "gitea.example.test:3000/", None),
    ],
)
def test_pre_push_guard_suggests_exact_prefixes(tmp_path: Path, allow, url, owner_prefix, repo_prefix):
    env, repo = _guard_env(tmp_path, allow)
    res = _run_pre_push(repo, env, url)
    assert res.returncode == 1
    assert ("保有する範囲（git config" if allow else "未設定") in res.stderr
    command = 'git config --file "$HOME/.config/git/config.local" --add pushguard.allow'
    assert f'{command} "{owner_prefix}"' in res.stderr
    assert f"[pushguard]\n    allow = {owner_prefix}\n" in res.stderr
    if repo_prefix:
        assert f'{command} "{repo_prefix}"' in res.stderr
    else:
        assert res.stderr.count(command) == 1
    assert "git config --show-scope --includes --get-all pushguard.allow" in res.stderr


@pytest.mark.parametrize("unsafe", ['"', "$", "`", "!", "\n", "\r", "\t", " ", "\x1b", ";", "%", "\\", "..", "#", "?"])
def test_pre_push_guard_does_not_echo_unsafe_remote_url(tmp_path: Path, unsafe):
    env, repo = _guard_env(tmp_path, ["github.com/example-org/"])
    res = _run_pre_push(repo, env, f"https://github.com/example-org/repo{unsafe}invalid-marker.git")
    assert res.returncode == 1 and "判定できない文字" in res.stderr
    assert "--add pushguard.allow" not in res.stderr and "invalid-marker" not in res.stderr


def test_pre_push_guard_reads_global_config_directly_and_ignores_repo_local_config(tmp_path: Path):
    env, repo = _guard_env(tmp_path, GUARD_ALLOW, via_include=False)  # include を介さず、global に直接
    assert _run_pre_push(repo, env, "https://github.com/applejxd/x.git").returncode == 0
    # repo 側の設定（.git/config）で許可リストを広げても効かない
    with (repo / ".git" / "config").open("a", encoding="utf-8") as f:
        f.write("[pushguard]\n\tallow = github.com/other/\n")
    assert _run_pre_push(repo, env, "https://github.com/other/x.git").returncode == 1


def test_pre_push_guard_reads_the_managed_xdg_config_even_when_home_has_an_empty_gitconfig(tmp_path: Path):
    # 実機の構成: ~/.gitconfig は空、本体は ~/.config/git/config（hooksPath と config.local の include）。
    # `git config --global` はこのとき XDG 側を読まず、個人の機でも全 push が止まる（実測）ため、GIT_CONFIG_GLOBAL を使わずに確かめる
    hooks_dir = _install_global_hooks(tmp_path)
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".gitconfig").write_text("", encoding="utf-8")
    (home / ".config" / "git" / "config.local").write_text("[pushguard]\n\tallow = github.com/applejxd/\n", encoding="utf-8")
    (home / ".config" / "git" / "config").write_text(
        f"[core]\n\thooksPath = {hooks_dir.as_posix()}\n[include]\n\tpath = {(home / '.config' / 'git' / 'config.local').as_posix()}\n",
        encoding="utf-8",
    )
    env = _git_env(tmp_path, hooks_dir)
    for key in ("GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME"):
        env.pop(key, None)
    env.update(HOME=str(home), USERPROFILE=str(home))
    repo = tmp_path / "repo"
    _init_repo(repo, env)
    assert _run_pre_push(repo, env, "https://github.com/applejxd/x.git").returncode == 0
    assert _run_pre_push(repo, env, "https://github.com/other/x.git").returncode == 1


def test_pre_push_guard_ignores_allowlist_entries_from_the_command_scope(tmp_path: Path):
    # -c / GIT_CONFIG_COUNT で足した許可は読まない（global・system の設定だけを読む）
    env, repo = _guard_env(tmp_path, GUARD_ALLOW)
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="pushguard.allow", GIT_CONFIG_VALUE_0="github.com/other/")
    assert _run_pre_push(repo, env, "https://github.com/other/x.git").returncode == 1
    assert _run_pre_push(repo, env, "https://github.com/applejxd/x.git").returncode == 0


def test_pre_push_guard_stops_the_chain_when_denied_and_continues_when_allowed(tmp_path: Path):
    env, repo = _guard_env(tmp_path, GUARD_ALLOW)
    marker = tmp_path / "local-pre-push.txt"
    local_hook = repo / ".git" / "hooks" / "pre-push"
    local_hook.write_bytes(f"#!/usr/bin/env sh\nprintf '%s %s\\n' \"$1\" \"$2\" >> '{marker.as_posix()}'\n".encode())
    local_hook.chmod(local_hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    assert _run_pre_push(repo, env, "https://github.com/other/x.git").returncode == 1
    assert not marker.exists()  # 拒否したら、リポジトリ固有の pre-push には進まない
    assert _run_pre_push(repo, env, "https://github.com/applejxd/x.git").returncode == 0
    assert marker.read_text(encoding="utf-8").splitlines() == ["origin https://github.com/applejxd/x.git"]


def test_git_passes_the_rewritten_push_url_to_pre_push(tmp_path: Path):
    # 実際の git が $2 に渡すのは、pushInsteadOf などの書き換えを終えた push 先であること（ガードの前提）
    env, repo = _guard_env(tmp_path, GUARD_ALLOW)
    bare_dir = tmp_path / "bares"
    bare = bare_dir / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], env=env, check=True)
    (repo / "hello.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.txt"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: v1"], cwd=repo, env=env, check=True)

    marker = tmp_path / "args.txt"
    local_hook = repo / ".git" / "hooks" / "pre-push"
    local_hook.write_bytes(f"#!/usr/bin/env sh\nprintf '%s|%s\\n' \"$1\" \"$2\" >> '{marker.as_posix()}'\ncat >/dev/null\n".encode())
    local_hook.chmod(local_hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    with Path(env["GIT_CONFIG_GLOBAL"]).open("a", encoding="utf-8") as f:
        f.write(f'[url "{bare_dir.as_posix()}/"]\n\tpushInsteadOf = alias:\n')
    subprocess.run(["git", "remote", "add", "origin", "alias:remote.git"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, env=env, check=True)
    assert marker.read_text(encoding="utf-8").splitlines() == [f"origin|{bare_dir.as_posix()}/remote.git"]
