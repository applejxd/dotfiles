"""scripts/chezmoi_safe_update.py（隔離プレフライト＋自動ファイル切り戻し＋副作用警告）の状態遷移試験。"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "chezmoi_safe_update.py"

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

_spec = importlib.util.spec_from_file_location("chezmoi_safe_update", SCRIPT)
assert _spec is not None and _spec.loader is not None
safe_update = importlib.util.module_from_spec(_spec)
sys.modules["chezmoi_safe_update"] = safe_update
_spec.loader.exec_module(safe_update)

needs_chezmoi = pytest.mark.skipif(not shutil.which("chezmoi"), reason="chezmoi is not installed")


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


def _create_mini_dotfiles_repo(repo: Path, *, marker: str = "v1") -> str:
    """isolated_smoke と chezmoi apply の両方を高速に通せる最小 chezmoi リポジトリを作る。"""
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".chezmoiroot").write_text("home\n", encoding="utf-8")

    home = repo / "home"
    home.mkdir(exist_ok=True)
    (home / ".chezmoi.toml.tmpl").write_text('[data]\n    marker = "ok"\n', encoding="utf-8")

    for rel in safe_update.isolated_smoke.PI_JSON_TARGETS:
        parts = rel.split("/")
        # chezmoi source 形式へ変換 (.pi -> dot_pi)
        src_parts = [f"dot_{p[1:]}" if p.startswith(".") else p for p in parts]
        fp = home.joinpath(*src_parts)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps({"version": marker}) + "\n", encoding="utf-8")

    git_cfg = home / "dot_config" / "git" / "config"
    git_cfg.parent.mkdir(parents=True, exist_ok=True)
    git_cfg.write_text("[core]\n\tautocrlf = false\n", encoding="utf-8")
    git_hooks = home / "dot_config" / "git" / "hooks"
    git_hooks.mkdir(parents=True, exist_ok=True)
    for hook_name in ("executable_pre-commit", "executable_commit-msg"):
        (git_hooks / hook_name).write_text("#!/usr/bin/env sh\nexit 0\n", encoding="utf-8")

    # dot_vimrc.tmpl で .chezmoi.workingTree を埋め込み、一時 worktree パスが実機 dest に焼き込まれないこと（P0 回帰）も検証する
    (home / "dot_vimrc.tmpl").write_text(
        f'" marker={marker}\n" wt={{{{ .chezmoi.workingTree }}}}\nset encoding=utf-8\nsilent! colorscheme iceberg\n'
        "if has('clipboard') && empty($SSH_CONNECTION)\n  set clipboard=unnamedplus\nendif\n",
        encoding="utf-8",
    )

    if os.name == "nt":
        prof = home / "dot_config" / "powershell" / "profile.ps1"
        prof.parent.mkdir(parents=True, exist_ok=True)
        prof.write_text(f"$global:__marker = '{marker}'\n", encoding="utf-8-sig")
        krun = home / "dot_local" / "bin" / "executable_krun"
        krun.parent.mkdir(parents=True, exist_ok=True)
        krun.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n", encoding="utf-8")
        shutil.copy2(ROOT / "home" / "dot_local" / "bin" / "krun.cmd", home / "dot_local" / "bin" / "krun.cmd")
    else:
        shellenv = home / "dot_config" / "shell" / "shellenv.sh"
        shellenv.parent.mkdir(parents=True, exist_ok=True)
        shellenv.write_text(f"#!/bin/sh\nexport __MARKER='{marker}'\n", encoding="utf-8")
        (home / "dot_zshenv").write_text("export __ZSH_OK=1\n", encoding="utf-8")
        krun = home / "dot_local" / "bin" / "executable_krun"
        krun.parent.mkdir(parents=True, exist_ok=True)
        krun.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n", encoding="utf-8")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"feat: init {marker}")
    return _git(repo, "rev-parse", "HEAD").strip()


@needs_chezmoi
def test_update_happy_path_preflight_failure_and_manual_rollback(tmp_path, capsys):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(origin))

    seed = tmp_path / "seed"
    sha_v1 = _create_mini_dotfiles_repo(seed, marker="v1")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "-u", "origin", "main")

    # クライアント端末のクローンと隔離 $HOME（-b main を明示して git 既定ブランチ差に依存しない）
    client = tmp_path / "client-repo"
    _git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(client))
    dest = tmp_path / "dest"
    dest.mkdir()
    state_dir = tmp_path / "state"
    cz_cfg = tmp_path / "cz" / "chezmoi.toml"
    cz_state = tmp_path / "cz" / "state.boltdb"

    common = [
        "--source",
        str(client),
        "--dest",
        str(dest),
        "--state-dir",
        str(state_dir),
        "--chezmoi-config",
        str(cz_cfg),
        "--chezmoi-state",
        str(cz_state),
        "--min-entries",
        "5",
    ]

    # 1. 初回 update（v1 適用）→ 成功し last_good_sha == sha_v1 になる
    rc1 = safe_update.main(["update", *common, "--exclude-scripts"])
    captured1 = capsys.readouterr()
    assert rc1 == 0, f"stdout={captured1.out}\nstderr={captured1.err}"
    out1 = json.loads(captured1.out)
    assert out1["ok"] is True
    assert out1["last_good_sha"] == sha_v1
    assert '"version": "v1"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")
    vimrc_text = (dest / ".vimrc").read_text(encoding="utf-8")
    assert "safe-update-wt-" not in vimrc_text
    assert client.as_posix() in vimrc_text.replace("\\", "/")

    # 2. v2（正常な更新）を origin に push → client が ff-only で追随し適用される
    (seed / "home" / "dot_pi" / "agent" / "settings.json").write_text('{"version": "v2"}\n', encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "feat: v2")
    sha_v2 = _git(seed, "rev-parse", "HEAD").strip()
    _git(seed, "push", "-q", "origin", "main")

    rc2 = safe_update.main(["update", *common, "--exclude-scripts"])
    captured2 = capsys.readouterr()
    assert rc2 == 0, f"stdout={captured2.out}\nstderr={captured2.err}"
    out2 = json.loads(captured2.out)
    assert out2["ok"] is True
    assert out2["branch_ff_updated"] is True
    assert out2["last_good_sha"] == sha_v2
    assert '"version": "v2"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")

    # 3. v3（壊れた JSON を含むコミット）を origin に push → プレフライトで阻止され実機 v2 は無傷・HEAD も v2 のまま
    (seed / "home" / "dot_pi" / "agent" / "settings.json").write_text("{broken json", encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "feat: broken v3")
    _git(seed, "push", "-q", "origin", "main")

    assert safe_update.main(["update", *common, "--exclude-scripts"]) == 1
    out3 = json.loads(capsys.readouterr().out)
    assert out3["ok"] is False
    assert out3["stage"] == "preflight"
    assert out3["dest_untouched"] is True
    assert '"version": "v2"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")
    assert _git(client, "rev-parse", "HEAD").strip() == sha_v2

    # 4. 手動 rollback で sha_v1 へ切り戻せる
    rc4 = safe_update.main(["rollback", *common, "--to", sha_v1])
    captured4 = capsys.readouterr()
    assert rc4 == 0, f"stdout={captured4.out}\nstderr={captured4.err}"
    out4 = json.loads(captured4.out)
    assert out4["ok"] is True
    assert out4["rolled_back_to"] == sha_v1
    assert '"version": "v1"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")
    vimrc_rb = (dest / ".vimrc").read_text(encoding="utf-8")
    assert "safe-update-wt-" not in vimrc_rb
    assert client.as_posix() in vimrc_rb.replace("\\", "/")
    assert _git(client, "branch", "--show-current").strip() == "main"
    assert _git(client, "rev-parse", "HEAD").strip() == sha_v2


@pytest.mark.parametrize(
    "token",
    [
        "--source=/tmp/repo", "--dest=/tmp/home", "--target=HEAD", "--branch=main", "--no-fetch", "--no-init",
        "--state-dir=/tmp/state", "--chezmoi-config=/tmp/config", "--chezmoi-state=/tmp/db", "--min-entries=0",
        "--to=HEAD", "--keep-checkout", "--dry", "--exclude", "--apply-t=1", "--qui", "HEAD",
        "--apply-timeout=-1", "--apply-timeout=0", "--apply-timeout=3601",
    ],
)
def test_apply_main_rejects_unregistered_arguments(token, monkeypatch):
    def unexpected(_args):
        pytest.fail("引数を拒否する前に apply-main が起動した")

    monkeypatch.setattr(safe_update, "_cmd_apply_main", unexpected)
    with pytest.raises(SystemExit) as exc:
        safe_update.main(["apply-main", token])
    assert exc.value.code == 2


@pytest.mark.parametrize("seconds", [1, 2, 3599, 3600])
def test_apply_main_accepts_valid_timeout(seconds, monkeypatch):
    def dispatched(args):
        assert args.apply_timeout == seconds
        return 0

    monkeypatch.setattr(safe_update, "_cmd_apply_main", dispatched)
    assert safe_update.main(["apply-main", "--apply-timeout", str(seconds)]) == 0


@pytest.fixture
def apply_main_repos(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "base")
    client = tmp_path / "home" / ".local" / "share" / "chezmoi"
    client.parent.mkdir(parents=True)
    _git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(client))
    _git(origin, "commit", "-q", "--allow-empty", "-m", "next")
    origin_url = _git(client, "remote", "get-url", "origin").strip()
    return client, origin, origin_url


def _use_apply_main_fixture(monkeypatch, home, repo, origin_url):
    apply = safe_update._cmd_apply_main

    def run(args):
        return apply(args, expected_home=home, expected_source=repo, allowed_origin_urls={origin_url})

    monkeypatch.setattr(safe_update, "_cmd_apply_main", run)
    monkeypatch.setattr(safe_update, "ROOT", repo)
    monkeypatch.setattr(Path, "home", lambda: home)


@pytest.mark.parametrize("home_matches", [True, False])
@pytest.mark.parametrize("source_matches", [True, False])
@pytest.mark.parametrize(
    ("origin_url", "trusted"),
    [
        ("https://github.com/applejxd/dotfiles", True),
        ("https://github.com/applejxd/dotfiles.git", True),
        ("git@github.com:applejxd/dotfiles", True),
        ("git@github.com:applejxd/dotfiles.git", True),
        ("ssh://git@github.com/applejxd/dotfiles", True),
        ("ssh://git@github.com/applejxd/dotfiles.git", True),
        ("https://github.com/applejxd/other.git", False),
        ("https://example.com/applejxd/dotfiles.git", False),
        (None, False),  # ローカルパスを指す通常の clone。
    ],
)
def test_apply_main_identity_gate_exhaustive_small_scope(
    apply_main_repos, home_matches, source_matches, origin_url, trusted, tmp_path, monkeypatch, capsys,
):
    repo, origin, _ = apply_main_repos
    home = tmp_path / "home"
    monkeypatch.setenv("USERPROFILE" if os.name == "nt" else "HOME", str(home))
    if not source_matches:
        repo = tmp_path / "other-clone"
        _git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(repo))
    if origin_url is not None:
        _git(repo, "remote", "set-url", "origin", origin_url)
    monkeypatch.setattr(safe_update, "ROOT", repo)
    apply = safe_update._cmd_apply_main
    monkeypatch.setattr(
        safe_update, "_cmd_apply_main",
        lambda args: apply(args, expected_home=home if home_matches else tmp_path / "real-home"),
    )
    called = []

    def update(args, *, verify_main):
        called.append((args.source, args.dest))
        verify_main()
        return 0

    monkeypatch.setattr(safe_update, "_cmd_update", update)
    rc = safe_update.main(["apply-main", "--dry-run"])
    allowed = home_matches and source_matches and trusted
    assert rc == (0 if allowed else 1)
    assert called == ([(repo.resolve(), home.resolve())] if allowed else [])
    error = capsys.readouterr().err
    if not home_matches:
        assert "実ユーザーのホームと一致しません" in error
    elif not source_matches:
        assert "既定の本体 checkout" in error
    elif not trusted:
        assert "信頼済みの applejxd/dotfiles" in error


@pytest.mark.parametrize("checkout", ["main", "main-old", "detached", "linked-main"])
@pytest.mark.parametrize("remote", ["ff", "diverged", "stale", "missing"])
def test_apply_main_gate_exhaustive_small_scope(apply_main_repos, checkout, remote, tmp_path, monkeypatch, capsys):
    repo, origin, origin_url = apply_main_repos
    if remote == "diverged":
        _git(repo, "commit", "-q", "--allow-empty", "-m", "local only")
    elif remote == "stale":
        # fetch は成功するが既存の origin/main は更新されない。
        _git(repo, "config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
    elif remote == "missing":
        _git(repo, "remote", "remove", "origin")
    if checkout == "main-old":
        _git(repo, "checkout", "-q", "-b", checkout)
    elif checkout == "detached":
        _git(repo, "checkout", "-q", "--detach")
    elif checkout == "linked-main":
        _git(repo, "checkout", "-q", "-b", "other")
        linked = tmp_path / "linked"
        _git(repo, "worktree", "add", "-q", str(linked), "main")
        repo = linked

    local_sha = _git(repo, "rev-parse", "HEAD").strip()
    remote_sha = _git(origin, "rev-parse", "HEAD").strip()
    dest = tmp_path / "dest"
    _use_apply_main_fixture(monkeypatch, dest, repo, origin_url)
    monkeypatch.setattr(safe_update, "DEFAULT_STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(safe_update.shutil, "which", lambda _: "chezmoi")
    preflight_shas = []

    def preflight(repo_arg, sha, *_args, **_kwargs):
        assert repo_arg == repo.resolve()
        preflight_shas.append(sha)
        return safe_update.isolated_smoke.SmokeReport(True, "isolated", os.name, str(repo), str(dest))

    monkeypatch.setattr(safe_update, "_preflight_commit", preflight)
    rc = safe_update.main(["apply-main", "--dry-run", "--exclude-scripts", "-q"])
    allowed = (checkout, remote) == ("main", "ff")
    assert rc == (0 if allowed else 1)
    assert preflight_shas == ([remote_sha, local_sha] if allowed else [])
    assert not dest.exists()
    assert _git(repo, "rev-parse", "HEAD").strip() == local_sha
    if allowed:
        assert json.loads(capsys.readouterr().out)["to_sha"] == remote_sha


@pytest.mark.parametrize("options", [[], ["--exclude-scripts"], ["--dry-run"], ["--dry-run", "--exclude-scripts"]])
def test_apply_main_uses_fixed_paths_and_scrubs_child_environment(
    apply_main_repos, options, tmp_path, monkeypatch, capsys,
):
    repo, origin, origin_url = apply_main_repos
    local_sha = _git(repo, "rev-parse", "HEAD").strip()
    remote_sha = _git(origin, "rev-parse", "HEAD").strip()
    dest = tmp_path / "dest"
    state_dir = tmp_path / "state"
    # 古い state の切り戻し先は入口に影響しない。
    safe_update.save_state(state_dir, {"last_good_sha": "not-a-commit"})
    _use_apply_main_fixture(monkeypatch, dest, repo, origin_url)
    monkeypatch.setattr(safe_update, "DEFAULT_STATE_DIR", state_dir)
    monkeypatch.setattr(safe_update.shutil, "which", lambda _: "chezmoi")
    seen = []
    real_run = safe_update._run
    overrides = (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_SHALLOW_FILE", "GIT_NAMESPACE",
        "GIT_SSH_COMMAND", "GIT_EXEC_PATH", "GIT_ASKPASS", "GIT_PROXY_COMMAND", "GIT_NO_REPLACE_OBJECTS", "GIT_UNKNOWN_KEY",
    )

    def run(cmd, **kwargs):
        effective_env = kwargs.get("env") or os.environ
        assert {k: v for k, v in effective_env.items() if k.startswith("GIT_")} == {"GIT_NO_REPLACE_OBJECTS": "1"}
        if cmd[0] == "git":
            seen.append(tuple(cmd[1:]))
            return real_run(cmd, **kwargs)
        seen.append(tuple(cmd[1:]))
        # chezmoi の実機処理は呼ばず、組み立てたコマンドだけを検査する。
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(safe_update, "_run", run)
    preflight_shas = []

    def preflight(_repo, sha, *_args, **_kwargs):
        preflight_shas.append(sha)
        return safe_update.isolated_smoke.SmokeReport(True, "isolated", os.name, str(repo), str(dest))

    monkeypatch.setattr(safe_update, "_preflight_commit", preflight)
    monkeypatch.setattr(safe_update, "_clean_stale_source_best_effort", lambda _: None)
    monkeypatch.setattr(safe_update.isolated_smoke, "check_destination", lambda *_args, **_kwargs: [])
    with monkeypatch.context() as injected:
        for key in overrides:
            injected.setenv(key, "injected")
        assert safe_update.main(["apply-main", "--quiet", "--apply-timeout", "10", *options]) == 0
        assert all(os.environ[key] == "injected" for key in overrides)

    assert ("fetch", "origin", "main") in seen
    assert ("merge-base", "--is-ancestor", local_sha, remote_sha) in seen
    assert preflight_shas == [remote_sha, local_sha]
    full_args = ("-S", str(repo.resolve()), "--working-tree", str(repo.resolve()), "-D", str(dest.resolve()))
    result = json.loads(capsys.readouterr().out)
    if "--dry-run" in options:
        assert result["dry_run"] is True
        assert not any("apply" in cmd or "init" in cmd for cmd in seen)
        assert _git(repo, "rev-parse", "HEAD").strip() == local_sha
    else:
        assert result["branch_ff_updated"] is True
        assert (*full_args, "init", "--force", "--no-tty", "--promptDefaults") in seen
        extra = ("--exclude", "scripts,externals") if "--exclude-scripts" in options else ()
        assert (*full_args, "apply", "--no-tty", "--force", *extra) in seen
        assert _git(repo, "rev-parse", "HEAD").strip() == remote_sha
    assert _git(repo, "branch", "--show-current").strip() == "main"
    assert not dest.exists()


@needs_chezmoi
@pytest.mark.parametrize(
    ("pending", "always"),
    [
        ([".chezmoiscripts/100_linux/run_onchange_after_125_mise.sh"], [".chezmoiscripts/400_unix/440_authorized_keys.sh"]),
        # 毎回実行だけでも apply で走るので、切り戻し時に副作用警告を出す（`bool(plan.pending)` へ退行させない）
        ([], [".chezmoiscripts/400_unix/440_authorized_keys.sh"]),
    ],
    ids=["pending-and-always", "always-only"],
)
def test_post_smoke_failure_triggers_auto_file_rollback_and_warns_script_side_effects(
    tmp_path, monkeypatch, capsys, pending, always
):
    repo = tmp_path / "repo"
    sha_v1 = _create_mini_dotfiles_repo(repo, marker="v1")

    # v2 コミットを作る（run_once スクリプト付きの更新を模擬）
    (repo / "home" / "dot_pi" / "agent" / "settings.json").write_text('{"version": "v2"}\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: v2")
    sha_v2 = _git(repo, "rev-parse", "HEAD").strip()
    # client 側は一旦 v1 に戻しておく
    _git(repo, "checkout", "-q", "-B", "main", sha_v1)

    dest = tmp_path / "dest"
    dest.mkdir()
    state_dir = tmp_path / "state"
    cz_cfg = tmp_path / "cz" / "chezmoi.toml"
    cz_state = tmp_path / "cz" / "state.boltdb"

    common = [
        "--source",
        str(repo),
        "--dest",
        str(dest),
        "--state-dir",
        str(state_dir),
        "--chezmoi-config",
        str(cz_cfg),
        "--chezmoi-state",
        str(cz_state),
        "--min-entries",
        "5",
    ]

    # まず v1 を正常適用して last_good_sha を記録する
    assert safe_update.main(["update", *common, "--target", sha_v1, "--no-fetch", "--exclude-scripts"]) == 0
    capsys.readouterr()
    assert '"version": "v1"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")

    # 本番適用時には run_once スクリプトが予定されており、かつ本番後スモークだけ環境要因で失敗したケースを注入する
    orig_check_dest = safe_update.isolated_smoke.check_destination
    call_count = {"n": 0}

    def injected_check_dest(target_dest: Path, *, min_entries: int = 1):
        # target_dest が本番 dest の 1 回目（v2 適用直後）だけ失敗させ、ロールバック後の確認は本物を通す
        if target_dest.resolve() == dest.resolve():
            call_count["n"] += 1
            if call_count["n"] == 1:
                return [safe_update.isolated_smoke.StepResult("injected-post-check", "failed", "simulated post-apply breakage")]
        return orig_check_dest(target_dest, min_entries=min_entries)

    monkeypatch.setattr(safe_update.isolated_smoke, "check_destination", injected_check_dest)
    monkeypatch.setattr(
        safe_update,
        "_detect_pending_scripts",
        lambda *args, **kwargs: safe_update._ScriptPlan(list(pending), list(always), True),
    )

    rc = safe_update.main(["update", *common, "--target", sha_v2, "--no-fetch"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["rolled_back"] is True
    assert out["rolled_back_to"] == sha_v1
    assert out["pending_scripts"] == pending
    assert out["always_scripts"] == always
    assert out["side_effect_warning"] is not None
    # 実機 dest のファイルは自動的に v1 へ戻っていること
    assert '"version": "v1"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")
    # source 本体の HEAD も v1 のまま動いていないこと
    assert _git(repo, "rev-parse", "HEAD").strip() == sha_v1


def test_dirty_source_and_concurrent_lock_are_rejected(tmp_path, capsys):
    repo = tmp_path / "repo"
    _create_mini_dotfiles_repo(repo, marker="v1")
    (repo / "home" / "dot_vimrc.tmpl").write_text("dirty\n", encoding="utf-8")

    state_dir = tmp_path / "state"
    dest = tmp_path / "dest"
    dest.mkdir()
    rc = safe_update.main(["update", "--source", str(repo), "--dest", str(dest), "--state-dir", str(state_dir), "--no-fetch"])
    assert rc == 1
    assert "未コミット" in capsys.readouterr().err

    # 排他ロック保持中は 2 本目が即座に拒否される
    with (
        safe_update._exclusive_lock(state_dir),
        pytest.raises(safe_update.SafeUpdateError, match="実行中"),
        safe_update._exclusive_lock(state_dir),
    ):
        pass


@needs_chezmoi
def test_apply_timeout_triggers_rollback_and_first_run_unverified_fallback_stops_safely(
    tmp_path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    sha_v1 = _create_mini_dotfiles_repo(repo, marker="v1")
    (repo / "home" / "dot_pi" / "agent" / "settings.json").write_text('{"version": "v2"}\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: v2")
    sha_v2 = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "-B", "main", sha_v1)

    dest = tmp_path / "dest"
    dest.mkdir()
    state_dir = tmp_path / "state"
    cz_cfg = tmp_path / "cz" / "chezmoi.toml"
    cz_state = tmp_path / "cz" / "state.boltdb"
    common = [
        "--source",
        str(repo),
        "--dest",
        str(dest),
        "--state-dir",
        str(state_dir),
        "--chezmoi-config",
        str(cz_cfg),
        "--chezmoi-state",
        str(cz_state),
        "--min-entries",
        "5",
    ]

    # 1. 初回実行（last_good_sha 未記録）で本番 apply がタイムアウト相当で失敗しても、
    #    事前検証済みの from_sha (sha_v1) へ自動ロールバックされてクラッシュしない（P1 回帰）
    real_apply = safe_update._apply_from_real_repo
    calls = {"n": 0}

    def timeout_first_apply(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return False, "chezmoi apply failed (exit 124): timed out after 1s"
        return real_apply(**kwargs)

    monkeypatch.setattr(safe_update, "_apply_from_real_repo", timeout_first_apply)
    rc = safe_update.main(["update", *common, "--target", sha_v2, "--no-fetch", "--exclude-scripts"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["rolled_back"] is True
    assert out["rolled_back_to"] == sha_v1
    assert "timed out" in out["reason"]
    assert '"version": "v1"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")
    assert "safe-update-wt-" not in (dest / ".vimrc").read_text(encoding="utf-8")
    assert _git(repo, "rev-parse", "HEAD").strip() == sha_v1

    # 2. 初回実行かつ元の HEAD 自体が壊れていた場合、壊れた HEAD を再適用せず rollback_failed を記録する
    repo_bad = tmp_path / "repo-bad"
    _create_mini_dotfiles_repo(repo_bad, marker="bad0")
    (repo_bad / "home" / "dot_pi" / "agent" / "settings.json").write_text("{broken-head", encoding="utf-8")
    _git(repo_bad, "add", "-A")
    _git(repo_bad, "commit", "-q", "-m", "chore: broken initial head")
    sha_bad = _git(repo_bad, "rev-parse", "HEAD").strip()

    (repo_bad / "home" / "dot_pi" / "agent" / "settings.json").write_text('{"version": "good"}\n', encoding="utf-8")
    _git(repo_bad, "add", "-A")
    _git(repo_bad, "commit", "-q", "-m", "fix: good target")
    sha_good = _git(repo_bad, "rev-parse", "HEAD").strip()
    _git(repo_bad, "checkout", "-q", "-B", "main", sha_bad)

    dest2 = tmp_path / "dest2"
    dest2.mkdir()
    state2 = tmp_path / "state2"
    calls["n"] = 0
    rc2 = safe_update.main(
        [
            "update",
            "--source",
            str(repo_bad),
            "--dest",
            str(dest2),
            "--state-dir",
            str(state2),
            "--chezmoi-config",
            str(tmp_path / "cz2" / "chezmoi.toml"),
            "--chezmoi-state",
            str(tmp_path / "cz2" / "state.boltdb"),
            "--min-entries",
            "5",
            "--target",
            sha_good,
            "--no-fetch",
            "--exclude-scripts",
        ]
    )
    assert rc2 == 1
    out2 = json.loads(capsys.readouterr().out)
    assert out2["rolled_back"] is False
    assert "隔離スモーク不合格" in out2["rollback_detail"]
    assert _git(repo_bad, "rev-parse", "HEAD").strip() == sha_bad


@needs_chezmoi
def test_safe_update_preserves_chezmoi_data_and_backs_up_or_restores_config(
    tmp_path, monkeypatch, capsys
):
    """safe-update の本番 init で手動 [data] が温存され、失敗時は退避バックアップから chezmoi.toml が復元される。"""
    monkeypatch.delenv("no_proxy", raising=False)
    repo = tmp_path / "repo"
    sha_v1 = _create_mini_dotfiles_repo(repo, marker="v1")
    # 本リポジトリの実際の .chezmoi.toml.tmpl を使って [data] 温存挙動を検証する
    shutil.copy2(ROOT / "home" / ".chezmoi.toml.tmpl", repo / "home" / ".chezmoi.toml.tmpl")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: use real chezmoi.toml.tmpl")
    sha_v1_real = _git(repo, "rev-parse", "HEAD").strip()

    # v2 コミット（後段で適用失敗ロールバックを試す）
    (repo / "home" / "dot_pi" / "agent" / "settings.json").write_text('{"version": "v2"}\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: v2")
    sha_v2 = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "-B", "main", sha_v1_real)

    dest = tmp_path / "dest"
    dest.mkdir()
    state_dir = tmp_path / "state"
    cz_cfg = tmp_path / "cz" / "chezmoi.toml"
    cz_cfg.parent.mkdir(parents=True)
    cz_state = tmp_path / "cz" / "state.boltdb"

    initial_cfg_text = """[data]
work = true
no_sudo = true
custom_tag = "lab-machine"
no_proxy = "localhost,machine.internal"
"""
    cz_cfg.write_text(initial_cfg_text, encoding="utf-8")

    common = [
        "--source",
        str(repo),
        "--dest",
        str(dest),
        "--state-dir",
        str(state_dir),
        "--chezmoi-config",
        str(cz_cfg),
        "--chezmoi-state",
        str(cz_state),
        "--min-entries",
        "5",
    ]

    # 1. 正常 update: 既存の chezmoi.toml が state_dir/last_chezmoi.toml.bak へ退避され、
    #    chezmoi init 後も [data] が型を保って温存される
    rc1 = safe_update.main(["update", *common, "--target", sha_v1_real, "--no-fetch", "--exclude-scripts"])
    cap1 = capsys.readouterr()
    assert rc1 == 0, f"stdout={cap1.out}\nstderr={cap1.err}"
    backup_path = state_dir / safe_update.CHEZMOI_CONFIG_BACKUP_NAME
    assert backup_path.is_file()
    assert backup_path.read_text(encoding="utf-8") == initial_cfg_text

    after_v1 = tomllib.loads(cz_cfg.read_text(encoding="utf-8"))
    assert after_v1["data"]["work"] is True
    assert after_v1["data"]["no_sudo"] is True
    assert after_v1["data"]["custom_tag"] == "lab-machine"
    assert after_v1["data"]["no_proxy"] == "localhost,machine.internal"

    # 2. v2 適用時に init が壊れた・または apply 途中で設定が書き換わったあとに失敗した場合、
    #    退避バックアップから直前の chezmoi.toml が自動復元されること
    pre_v2_cfg_bytes = cz_cfg.read_bytes()
    real_apply = safe_update._apply_from_real_repo
    calls = {"n": 0}

    def corrupt_then_fail_first_apply(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # 本番段で chezmoi.toml が手動キー欠損状態に壊れた後に失敗したケースを模擬
            cz_cfg.write_text('[data]\n    no_proxy = "broken"\n', encoding="utf-8")
            return False, "chezmoi apply failed (exit 1): simulated failure"
        return real_apply(**kwargs)

    monkeypatch.setattr(safe_update, "_apply_from_real_repo", corrupt_then_fail_first_apply)
    rc2 = safe_update.main(["update", *common, "--target", sha_v2, "--no-fetch", "--exclude-scripts"])
    assert rc2 == 1
    out2 = json.loads(capsys.readouterr().out)
    assert out2["rolled_back"] is True
    assert out2["config_restored"] is True
    assert out2["config_backup"] == str(backup_path)
    # 失敗前に退避していた chezmoi.toml がバイト単位で完全復元されていること
    assert cz_cfg.read_bytes() == pre_v2_cfg_bytes
    restored = tomllib.loads(cz_cfg.read_text(encoding="utf-8"))
    assert restored["data"]["work"] is True
    assert restored["data"]["custom_tag"] == "lab-machine"
    assert sha_v1 != sha_v2

    # 3. 手動 rollback で [data] 温存を持たない旧世代 (sha_v1) へ切り戻しても、
    #    有効な既存 chezmoi.toml があれば旧世代 init をスキップして手動 [data] を保持する
    rc3 = safe_update.main(["rollback", *common, "--to", sha_v1])
    cap3 = capsys.readouterr()
    assert rc3 == 0, f"stdout={cap3.out}\nstderr={cap3.err}"
    out3 = json.loads(cap3.out)
    assert out3["ok"] is True
    assert out3["config_backup"] == str(backup_path)
    after_manual_rb = tomllib.loads(cz_cfg.read_text(encoding="utf-8"))
    assert after_manual_rb["data"]["work"] is True
    assert after_manual_rb["data"]["custom_tag"] == "lab-machine"
    assert '"version": "v1"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")


def test_config_backup_and_restore_error_and_validation_guards(tmp_path, monkeypatch, capsys):
    """restore/backup の OSError 保護・壊れた TOML の復元スキップ・cfg_file=None パス解決を検証する。"""
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    target_cfg = tmp_path / "cfg" / "chezmoi.toml"
    target_cfg.parent.mkdir()
    target_cfg.write_text('[data]\nwork = true\n', encoding="utf-8")

    # 1. 壊れた TOML バックアップは復元せず False を返す（壊れた設定で上書きしない）
    bad_bak = state_dir / safe_update.CHEZMOI_CONFIG_BACKUP_NAME
    bad_bak.write_text("[data\nbroken = ", encoding="utf-8")
    assert safe_update.restore_chezmoi_config(bad_bak, target_cfg) is False
    assert "不正な TOML" in capsys.readouterr().err
    assert tomllib.loads(target_cfg.read_text(encoding="utf-8"))["data"]["work"] is True

    # 2. _atomic_write_bytes が OSError を投げても restore/backup は例外を外へ漏らさず False/None を返す
    def boom(*args, **kwargs):
        raise OSError("simulated permission denied")

    monkeypatch.setattr(safe_update, "_atomic_write_bytes", boom)
    assert safe_update.backup_chezmoi_config(target_cfg, state_dir) is None
    assert "退避に失敗" in capsys.readouterr().err

    good_bak = state_dir / "good.bak"
    good_bak.write_text('[data]\nwork = true\n', encoding="utf-8")
    assert safe_update.restore_chezmoi_config(good_bak, target_cfg) is False
    assert "復元に失敗" in capsys.readouterr().err

    # 3. _resolve_chezmoi_config_path のフォールバック（chezmoi 実行失敗時は XDG_CONFIG_HOME → dest/.config）
    monkeypatch.setattr(
        safe_update,
        "_run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1, "", "err"),
    )
    xdg_dir = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    assert safe_update._resolve_chezmoi_config_path("chezmoi", tmp_path, tmp_path / "dest", None) == (
        xdg_dir / "chezmoi" / "chezmoi.toml"
    )
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert safe_update._resolve_chezmoi_config_path("chezmoi", tmp_path, tmp_path / "dest", None) == (
        tmp_path / "dest" / ".config" / "chezmoi" / "chezmoi.toml"
    )


def test_strip_ansi_and_apply_error_reason_preserves_body_after_heavy_ansi(tmp_path, monkeypatch):
    """PowerShell 7 の大量な ANSI エスケープでエラー本文が切り詰め枠から溢れないことを検証する。"""
    # CSI (色・太字・リセット) と OSC (ハイパーリンク/タイトル) の両方を除去できること
    sample = (
        "\x1b]0;PowerShell\x07"
        "\x1b[31;1mException:\x1b[0m "
        "\x1b]8;;https://example.invalid\x1b\\link\x1b]8;;\x1b\\"
        " \x1b[36mexit code -1978335150\x1b[0m"
    )
    assert safe_update._strip_ansi(sample) == "Exception: link exit code -1978335150"

    # ANSI コードだけで 400 文字超を占める PowerShell 7 風 stderr を返すモック apply
    ansi_padding = "\x1b[31;1m\x1b[0m\x1b[36;1m\x1b[0m" * 30  # 660 chars of pure ANSI
    noisy_stderr = (
        f"{ansi_padding}"
        "\x1b[31;1mchezmoi: exit status 1\x1b[0m\n"
        "\x1b[31;1mException: \x1b[0m"
        "\x1b[36;1mC:\\temp\\run_onchange_after_313_mise.ps1:14\x1b[0m\n"
        "\x1b[31;1mLine | 14 | throw \"mise install failed with exit code 1\"\x1b[0m\n"
        "ACTUAL_ROOT_CAUSE_MARKER: winget locked 0x8A150052"
    )
    assert len(noisy_stderr) > 800

    def fake_run(cmd, *, cwd=None, env=None, timeout=900):
        return subprocess.CompletedProcess(list(cmd), 1, "", noisy_stderr)

    monkeypatch.setattr(safe_update, "_run", fake_run)

    ok, detail = safe_update._apply_from_real_repo(
        chezmoi="chezmoi",
        repo=tmp_path,
        dest_dir=tmp_path / "dest",
        config_file=None,
        state_db=None,
        run_init=False,
        exclude_scripts=False,
        apply_timeout=60,
    )
    assert ok is False
    assert "\x1b" not in detail
    assert "chezmoi apply failed (exit 1):" in detail
    assert "ACTUAL_ROOT_CAUSE_MARKER: winget locked 0x8A150052" in detail

    # init 失敗時も同様に ANSI が除去されてエラー本体が残ること
    ok_init, detail_init = safe_update._apply_from_real_repo(
        chezmoi="chezmoi",
        repo=tmp_path,
        dest_dir=tmp_path / "dest",
        config_file=None,
        state_db=None,
        run_init=True,
        exclude_scripts=False,
        apply_timeout=60,
    )
    assert ok_init is False
    assert "\x1b" not in detail_init
    assert "chezmoi init failed (exit 1):" in detail_init
    assert "ACTUAL_ROOT_CAUSE_MARKER: winget locked 0x8A150052" in detail_init

    # stderr が空で stdout にのみ ANSI 付きエラーが出る場合もフォールバックで取得し、上限で切り詰めること
    long_stdout = "\x1b[31m" + ("E" * 800) + "\x1b[0m"
    monkeypatch.setattr(
        safe_update,
        "_run",
        lambda cmd, *, cwd=None, env=None, timeout=900: subprocess.CompletedProcess(list(cmd), 1, long_stdout, ""),
    )
    ok_stdout, detail_stdout = safe_update._apply_from_real_repo(
        chezmoi="chezmoi",
        repo=tmp_path,
        dest_dir=tmp_path / "dest",
        config_file=None,
        state_db=None,
        run_init=False,
        exclude_scripts=False,
        apply_timeout=60,
    )
    assert ok_stdout is False
    assert "\x1b" not in detail_stdout
    prefix = "chezmoi apply failed (exit 1): "
    assert detail_stdout.startswith(prefix)
    assert len(detail_stdout.removeprefix(prefix)) == safe_update._ERROR_DETAIL_MAX_CHARS


@needs_chezmoi
def test_advisory_warning_in_check_dest_keeps_ok_and_never_rolls_back(tmp_path, monkeypatch, capsys):
    """check-dest が warning を返してもロールバックせず ok=True で完走し warnings へ記録する。"""
    repo = tmp_path / "repo"
    sha_v1 = _create_mini_dotfiles_repo(repo, marker="v1")

    (repo / "home" / "dot_pi" / "agent" / "settings.json").write_text('{"version": "v2"}\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: v2")
    sha_v2 = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "-B", "main", sha_v1)

    dest = tmp_path / "dest"
    dest.mkdir()
    state_dir = tmp_path / "state"
    cz_cfg = tmp_path / "cz" / "chezmoi.toml"
    cz_state = tmp_path / "cz" / "state.boltdb"

    common = [
        "--source",
        str(repo),
        "--dest",
        str(dest),
        "--state-dir",
        str(state_dir),
        "--chezmoi-config",
        str(cz_cfg),
        "--chezmoi-state",
        str(cz_state),
        "--min-entries",
        "5",
    ]

    # まず v1 を正常適用して last_good_sha を確定させる
    assert safe_update.main(["update", *common, "--target", sha_v1, "--no-fetch", "--exclude-scripts"]) == 0
    capsys.readouterr()

    # 本番段の check_destination だけで t3-browser-apparmor warning を返すようにする
    real_check_dest = safe_update.isolated_smoke.check_destination
    warn_msg = 'sudo t3 browser setup --base-dir ~/.t3（secure_path 時: sudo "$(command -v t3)" browser setup --base-dir ~/.t3）'

    def check_dest_with_warning(target_dest: Path, *, min_entries: int = 1):
        steps = real_check_dest(target_dest, min_entries=min_entries)
        if target_dest.resolve() == dest.resolve():
            steps = [s for s in steps if s.name != "t3-browser-apparmor"]
            steps.append(safe_update.isolated_smoke.StepResult("t3-browser-apparmor", "warning", warn_msg))
        return steps

    monkeypatch.setattr(safe_update.isolated_smoke, "check_destination", check_dest_with_warning)

    rc = safe_update.main(["update", *common, "--target", sha_v2, "--no-fetch", "--exclude-scripts"])
    cap = capsys.readouterr()
    assert rc == 0, f"stdout={cap.out}\nstderr={cap.err}"
    out = json.loads(cap.out)
    assert out["ok"] is True
    assert out["last_good_sha"] == sha_v2
    assert "rolled_back" not in out
    assert len(out["warnings"]) == 1
    assert "t3-browser-apparmor" in out["warnings"][0]
    assert "browser setup --base-dir ~/.t3" in out["warnings"][0]
    # v2 がそのまま残り v1 へロールバックされていないこと
    assert '"version": "v2"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")

    st = safe_update.load_state(state_dir)
    assert st["last_good_sha"] == sha_v2
    assert st["last_attempt"]["status"] == "ok"
    assert st["last_attempt"]["warnings"] == out["warnings"]


def test_noninteractive_env_injects_apt_and_needrestart_defaults_without_overwriting_explicit(monkeypatch):
    """_noninteractive_env は既定で非対話/needrestart 抑止を注入し、明示設定があれば尊重する。"""
    for k in safe_update.NONINTERACTIVE_ENV_DEFAULTS:
        monkeypatch.delenv(k, raising=False)
    env = safe_update._noninteractive_env()
    assert env["DEBIAN_FRONTEND"] == "noninteractive"
    assert env["NEEDRESTART_SUSPEND"] == "1"
    assert env["NEEDRESTART_MODE"] == "l"
    assert env["UCF_FORCE_CONFFOLD"] == "1"

    custom = safe_update._noninteractive_env({"NEEDRESTART_MODE": "a"})
    assert custom["NEEDRESTART_MODE"] == "a"
    assert custom["NEEDRESTART_SUSPEND"] == "1"


def test_run_streaming_forwards_output_emits_heartbeat_and_handles_timeout(capsys, tmp_path):
    """_run_streaming がリアルタイム出力・無音ハートビート・タイムアウト (exit 124) を安全に処理する。"""
    release = tmp_path / "heartbeat-seen"

    class ObservedProgress(safe_update._ProgressReporter):
        saw_stdout = False

        def detail(self, message):
            super().detail(message)
            if message == "[apply] LINE_ONE":
                self.saw_stdout = True
            elif self.saw_stdout and message.startswith("[apply] 実行中..."):
                release.touch()

    # 最初の stdout が転送され、無音中の通知が出てから子の stderr を出す。
    py_script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "print('LINE_ONE', flush=True)\n"
        "while not Path(sys.argv[1]).exists():\n"
        "    time.sleep(0.01)\n"
        "print('ERR_TWO', file=sys.stderr, flush=True)\n"
    )
    proc = safe_update._run_streaming(
        [sys.executable, "-c", py_script, str(release)],
        timeout=10,
        progress=ObservedProgress(enabled=True, prefix="safe-update"),
        stream_prefix="apply",
        heartbeat_sec=0.08,
    )
    cap = capsys.readouterr()
    assert proc.returncode == 0
    assert "LINE_ONE" in proc.stdout
    assert "ERR_TWO" in proc.stderr
    assert cap.out == ""  # stdout を一切汚染しないこと
    assert "[apply] LINE_ONE" in cap.err
    assert "[apply] ERR_TWO" in cap.err
    assert "[apply] 実行中..." in cap.err

    # 2. タイムアウト時に exit 124 を返して子プロセスを確実に終了させる
    progress = safe_update._ProgressReporter(enabled=True, prefix="safe-update")
    proc_to = safe_update._run_streaming(
        [sys.executable, "-c", "from threading import Event; Event().wait(timeout=10)"],
        timeout=0.2,
        progress=progress,
        stream_prefix="apply",
        heartbeat_sec=0.05,
    )
    cap_to = capsys.readouterr()
    assert proc_to.returncode == 124
    assert "timed out" in proc_to.stderr
    assert cap_to.out == ""

    # 3. 孫プロセスがパイプを握ったままでも pipe.close() でハングせず exit 124 で即返ること
    #    (親をタイムアウト終了させた後も孫が 6 秒パイプを保持するが、合計 2 秒の join 上限後に close をスキップして戻る)
    grandchild_py = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'])\n"
        "time.sleep(10)\n"
    )
    t_gc = safe_update.time.monotonic()
    proc_gc = safe_update._run_streaming(
        [sys.executable, "-c", grandchild_py],
        timeout=0.2,
        progress=progress,
        stream_prefix="apply",
        heartbeat_sec=0.05,
    )
    gc_elapsed = safe_update.time.monotonic() - t_gc
    assert proc_gc.returncode == 124
    assert gc_elapsed < 3.5, f"孫プロセスがパイプを保持した状態でハングしました ({gc_elapsed:.2f}s)"

    # 4. stderr が BrokenPipeError を出しても _ProgressReporter は例外を外へ漏らさないこと
    class _BrokenStream:
        def write(self, _s: str) -> int:
            raise BrokenPipeError("broken pipe")

        def flush(self) -> None:
            raise BrokenPipeError("broken pipe")

    orig_stderr = sys.stderr
    try:
        sys.stderr = _BrokenStream()  # type: ignore[assignment]
        progress.step(1, 1, "ignored on broken pipe")
    finally:
        sys.stderr = orig_stderr


@needs_chezmoi
def test_safe_update_emits_japanese_nm_progress_to_stderr_and_respects_quiet(tmp_path, capsys):
    """safe-update は既定で日本語 N/M 進捗を stderr へ出し stdout JSON を汚染せず、--quiet で抑止できる。"""
    repo = tmp_path / "repo"
    sha_v1 = _create_mini_dotfiles_repo(repo, marker="v1")
    dest = tmp_path / "dest"
    dest.mkdir()
    state_dir = tmp_path / "state"
    cz_cfg = tmp_path / "cz" / "chezmoi.toml"
    cz_state = tmp_path / "cz" / "state.boltdb"
    common = [
        "--source",
        str(repo),
        "--dest",
        str(dest),
        "--state-dir",
        str(state_dir),
        "--chezmoi-config",
        str(cz_cfg),
        "--chezmoi-state",
        str(cz_state),
        "--min-entries",
        "5",
    ]

    # 1. dry-run（全 3 ステップ）の N/M 進捗
    rc_dry = safe_update.main(["update", *common, "--target", sha_v1, "--no-fetch", "--dry-run"])
    cap_dry = capsys.readouterr()
    assert rc_dry == 0
    assert json.loads(cap_dry.out)["dry_run"] is True
    for step_tag in ("[safe-update 1/3]", "[safe-update 2/3]", "[safe-update 3/3]", "[preflight 1/5]", "[preflight 5/5]"):
        assert step_tag in cap_dry.err

    # 2. 通常 update（全 6 ステップ）の N/M 進捗
    rc_up = safe_update.main(["update", *common, "--target", sha_v1, "--no-fetch", "--exclude-scripts"])
    cap_up = capsys.readouterr()
    assert rc_up == 0
    assert json.loads(cap_up.out)["ok"] is True
    for step_tag in (
        "[safe-update 1/6]",
        "[safe-update 2/6]",
        "[safe-update 3/6]",
        "[safe-update 4/6]",
        "[safe-update 5/6]",
        "[safe-update 6/6]",
    ):
        assert step_tag in cap_up.err

    # 3. --quiet 指定時は進捗ログを一切出さない
    rc_quiet = safe_update.main(["update", *common, "--target", sha_v1, "--no-fetch", "--exclude-scripts", "--quiet"])
    cap_quiet = capsys.readouterr()
    assert rc_quiet == 0
    assert json.loads(cap_quiet.out)["ok"] is True
    assert "[safe-update" not in cap_quiet.err
    assert "[preflight" not in cap_quiet.err


def test_detect_pending_scripts_separates_always_from_pending(tmp_path, monkeypatch):
    """毎回走る run_ は未実行から分け、source と対応が取れないものは未実行として扱う。外部コマンドは status だけ。"""
    scripts_dir = tmp_path / "home" / ".chezmoiscripts"
    (scripts_dir / "000_unix").mkdir(parents=True)
    (tmp_path / ".chezmoiroot").write_text("home\n", encoding="utf-8")
    for name in ("run_before_005_python.sh.tmpl", "run_once_after_130_shell.sh", "run_onchange_after_125_mise.sh.tmpl"):
        (scripts_dir / "000_unix" / name).write_text("echo x\n", encoding="utf-8")
    # `.literal` は後ろの once のターゲット名（demo.sh.literal）と取り違えるので、always と断定しない
    for name in ("run_after_demo.sh.literal", "run_once_after_demo.sh.literal.literal"):
        (scripts_dir / "000_unix" / name).write_text("echo x\n", encoding="utf-8")
    status = (
        " R .chezmoiscripts/000_unix/005_python.sh\n"
        " R .chezmoiscripts/000_unix/125_mise.sh\n"
        "R  .chezmoiscripts/000_unix/130_shell.sh\n"
        " R .chezmoiscripts/000_unix/999_unknown.sh\n"  # source に対応が無い
        " R .chezmoiscripts/000_unix/demo.sh.literal\n"
        " M .vimrc\n"
    )
    state = {"status_rc": 0}
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(list(cmd), state["status_rc"], status, "")

    monkeypatch.setattr(safe_update, "_run", fake_run)
    monkeypatch.setattr(safe_update, "_clean_stale_source_best_effort", lambda _repo: None)
    args = ("chezmoi", tmp_path, tmp_path / "dest", None, None)

    plan = safe_update._detect_pending_scripts(*args)
    assert plan.ok is True
    assert plan.pending == [
        ".chezmoiscripts/000_unix/125_mise.sh",
        ".chezmoiscripts/000_unix/130_shell.sh",
        ".chezmoiscripts/000_unix/999_unknown.sh",
        ".chezmoiscripts/000_unix/demo.sh.literal",
    ]
    assert plan.always == [".chezmoiscripts/000_unix/005_python.sh"]
    # sudo 判定・副作用警告の入力には毎回実行分も含まれる
    assert sorted(plan.will_run) == [
        ".chezmoiscripts/000_unix/005_python.sh",
        ".chezmoiscripts/000_unix/125_mise.sh",
        ".chezmoiscripts/000_unix/130_shell.sh",
        ".chezmoiscripts/000_unix/999_unknown.sh",
        ".chezmoiscripts/000_unix/demo.sh.literal",
    ]
    # 分類のために status 以外の外部コマンドを呼ばない（apply 前の待ち時間を増やさない）
    assert len(calls) == 1 and "status" in calls[0]

    # status 自体の失敗は ok=False（呼び出し側が <unknown> として安全側に警告する）
    state["status_rc"] = 1
    assert safe_update._detect_pending_scripts(*args) == safe_update._ScriptPlan([], [], False)


@needs_chezmoi
def test_source_script_conditions_match_chezmoi_dump(tmp_path):
    """ファイル名からの分類が、実物の chezmoi が dump する condition と一致する（命名規則の適合）。"""
    repo = tmp_path / "repo"
    scripts_dir = repo / "home" / ".chezmoiscripts" / "100_linux"
    scripts_dir.mkdir(parents=True)
    (repo / ".chezmoiroot").write_text("home\n", encoding="utf-8")
    names = [
        f"run_{frequency}{order}{index}{frequency[:-1]}{order[:-1]}.sh{suffix}"
        for index, (frequency, order, suffix) in enumerate(
            (frequency, order, suffix)
            for frequency in ("", "once_", "onchange_")
            for order in ("", "before_", "after_")
            for suffix in ("", ".tmpl")
        )
    ]
    for name in names:
        # run_once_ は内容のハッシュで重複除外されるので、1 件ずつ内容を変える
        (scripts_dir / name).write_text(f"#!/bin/sh\necho {name}\n", encoding="utf-8")

    cfg = tmp_path / "chezmoi.toml"
    cfg.write_text("", encoding="utf-8")
    proc = subprocess.run(
        [
            shutil.which("chezmoi"),
            "-S",
            str(repo),
            "-D",
            str(tmp_path / "dest"),
            "-c",
            str(cfg),
            "--persistent-state",
            str(tmp_path / "state.boltdb"),
            "dump",
            "--include",
            "scripts",
            "--format",
            "json",
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    expected = {name: entry["condition"] for name, entry in json.loads(proc.stdout).items()}
    assert len(expected) == len(names)
    assert set(expected.values()) == {"always", "once", "onchange"}
    assert safe_update._source_script_conditions(repo) == expected


def test_script_uses_sudo_and_empty_preauth():
    """sudo の誤検知を防ぎ、候補が空なら事前認証しない。"""
    assert safe_update._script_uses_sudo("# sudo は使わない\necho '例: sudo apt-get install -y python3.12'\n") is False
    assert safe_update._script_uses_sudo("command -v sudo >/dev/null 2>&1 || exit 0\n") is False
    assert safe_update._script_uses_sudo("echo pseudo\npseudo_cmd\n") is False
    assert safe_update._script_uses_sudo("start_sudo_keepalive\n") is True
    assert safe_update._script_uses_sudo("if ! sudo chsh -s /bin/zsh user; then exit 1; fi\n") is True
    assert safe_update._script_uses_sudo("sudo env DEBIAN_FRONTEND=noninteractive apt-get update\n") is True

    progress = safe_update._ProgressReporter(enabled=True, prefix="safe-update")
    ok_empty, bin_empty, reason_empty = safe_update._preauth_sudo_if_needed(
        sudo_scripts=[], progress=progress, total_steps=6
    )
    assert (ok_empty, bin_empty, reason_empty) == (True, None, "not_needed")


@pytest.mark.skipif(os.name == "nt", reason="Windows は sudo の事前認証・keepalive を使わない")
def test_posix_detects_sudo_and_handles_preauth_and_keepalive(monkeypatch, capsys):
    progress = safe_update._ProgressReporter(enabled=True, prefix="safe-update")
    scripts = [".chezmoiscripts/100_linux/121_ubuntu.sh"]

    # _detect_sudo_scripts の実ロジック（chezmoi cat・パス結合・失敗時の安全側扱い・空リスト）
    cat_calls: list[list[str]] = []

    def fake_cat_run(cmd, **_kw):
        cmd_list = list(cmd)
        cat_calls.append(cmd_list)
        target = cmd_list[-1]
        if target.endswith("121_ubuntu.sh"):
            return subprocess.CompletedProcess(cmd_list, 0, "start_sudo_keepalive\n", "")
        if target.endswith("005_python.sh"):
            return subprocess.CompletedProcess(cmd_list, 0, "echo 'sudo apt-get install'\n", "")
        return subprocess.CompletedProcess(cmd_list, 124, "", "timed out")

    monkeypatch.setattr(safe_update, "_run", fake_cat_run)
    assert safe_update._detect_sudo_scripts("chezmoi", Path("/repo"), Path("/dest"), None, None, []) == []
    detected = safe_update._detect_sudo_scripts(
        "chezmoi",
        Path("/repo"),
        Path("/dest"),
        None,
        None,
        [
            ".chezmoiscripts/000_unix/005_python.sh",
            ".chezmoiscripts/100_linux/121_ubuntu.sh",
            ".chezmoiscripts/100_linux/999_unknown.sh",
        ],
        progress=progress,
    )
    assert detected == [
        ".chezmoiscripts/100_linux/121_ubuntu.sh",
        ".chezmoiscripts/100_linux/999_unknown.sh",
    ]
    assert cat_calls[0][-2:] == ["cat", "/dest/.chezmoiscripts/000_unix/005_python.sh"]
    assert "安全側で事前認証対象に含めます" in capsys.readouterr().err

    # 非 TTY では sudo -v を呼ばずにスキップ
    monkeypatch.setattr(safe_update.shutil, "which", lambda name: "/usr/bin/sudo" if name == "sudo" else None)
    monkeypatch.setattr(safe_update, "_has_interactive_tty", lambda: False)
    called_v: list[str] = []
    monkeypatch.setattr(safe_update, "_run_interactive_sudo_v", lambda sb: (called_v.append(sb), 0)[1])
    ok_nontty, bin_nontty, reason_nontty = safe_update._preauth_sudo_if_needed(
        sudo_scripts=scripts, progress=progress, total_steps=6
    )
    assert (ok_nontty, bin_nontty, reason_nontty) == (True, None, "non_interactive_or_no_sudo")
    assert called_v == []

    # 対話 TTY + sudo -n true 成功（認証済み）→ sudo -v は呼ばず keepalive 用パスだけ返す
    monkeypatch.setattr(safe_update, "_has_interactive_tty", lambda: True)
    monkeypatch.setattr(
        safe_update,
        "_run",
        lambda cmd, **_kw: subprocess.CompletedProcess(list(cmd), 0, "", ""),
    )
    ok_cached, bin_cached, reason_cached = safe_update._preauth_sudo_if_needed(
        sudo_scripts=scripts, progress=progress, total_steps=6
    )
    assert (ok_cached, bin_cached, reason_cached) == (True, "/usr/bin/sudo", "already_authenticated")
    assert called_v == []

    # 対話 TTY + sudo -n true 失敗 → 日本語案内を出して sudo -v を呼ぶ
    monkeypatch.setattr(
        safe_update,
        "_run",
        lambda cmd, **_kw: subprocess.CompletedProcess(list(cmd), 1, "", "password required"),
    )
    ok_auth, bin_auth, reason_auth = safe_update._preauth_sudo_if_needed(
        sudo_scripts=scripts, progress=progress, total_steps=6
    )
    cap_auth = capsys.readouterr()
    assert (ok_auth, bin_auth, reason_auth) == (True, "/usr/bin/sudo", "ok")
    assert called_v == ["/usr/bin/sudo"]
    assert cap_auth.out == ""
    assert "121_ubuntu.sh" in cap_auth.err
    assert "先に sudo パスワードを入力してください" in cap_auth.err

    # KeyboardInterrupt でキャンセル時は False を返す
    def cancel_sudo(_sb: str) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(safe_update, "_run_interactive_sudo_v", cancel_sudo)
    ok_cancel, bin_cancel, reason_cancel = safe_update._preauth_sudo_if_needed(
        sudo_scripts=scripts, progress=progress, total_steps=6
    )
    assert ok_cancel is False
    assert bin_cancel is None
    assert "cancelled" in reason_cancel

    # _sudo_keepalive は一定間隔で sudo -n true を呼び、一時タイムアウト (124) では即終了しない
    import threading

    pings: list[list[str]] = []
    two_pings = threading.Event()

    def fake_ping(cmd, **_kw):
        pings.append(list(cmd))
        if len(pings) == 1:
            return subprocess.CompletedProcess(list(cmd), 124, "", "transient timeout")
        two_pings.set()
        return subprocess.CompletedProcess(list(cmd), 0, "", "")

    monkeypatch.setattr(safe_update, "_run", fake_ping)
    with safe_update._sudo_keepalive("/usr/bin/sudo", interval_sec=0.02):
        assert two_pings.wait(timeout=2.0), "keepalive が一時タイムアウト後に継続しませんでした"
    assert len(pings) >= 2
    assert pings[0] == ["/usr/bin/sudo", "-n", "true"]


@needs_chezmoi
def test_update_sudo_preauth_failure_leaves_dest_and_repo_untouched(tmp_path, monkeypatch, capsys):
    """事前 sudo 認証が失敗・キャンセルされた場合、実機 apply を走らせず source HEAD も元へ戻して終了する。"""
    repo = tmp_path / "repo"
    sha_v1 = _create_mini_dotfiles_repo(repo, marker="v1")
    (repo / "home" / "dot_pi" / "agent" / "settings.json").write_text('{"version": "v2"}\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: v2")
    sha_v2 = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "-B", "main", sha_v1)

    dest = tmp_path / "dest"
    dest.mkdir()
    state_dir = tmp_path / "state"
    cz_cfg = tmp_path / "cz" / "chezmoi.toml"
    cz_state = tmp_path / "cz" / "state.boltdb"
    common = [
        "--source",
        str(repo),
        "--dest",
        str(dest),
        "--state-dir",
        str(state_dir),
        "--chezmoi-config",
        str(cz_cfg),
        "--chezmoi-state",
        str(cz_state),
        "--min-entries",
        "5",
    ]

    # まず v1 を適用しておく
    assert safe_update.main(["update", *common, "--target", sha_v1, "--no-fetch", "--exclude-scripts"]) == 0
    capsys.readouterr()

    # v2 更新時に sudo 必要スクリプトがあり、事前 sudo 認証が失敗するケースを注入
    monkeypatch.setattr(
        safe_update,
        "_detect_pending_scripts",
        lambda *_a, **_kw: safe_update._ScriptPlan([], [".chezmoiscripts/100_linux/121_ubuntu.sh"], True),
    )
    sudo_inputs: list[list[str]] = []

    def fake_detect_sudo(*args, **_kw):
        # 毎回実行（always）のスクリプトも apply で走るので、sudo 判定の入力から外れてはいけない
        sudo_inputs.append(list(args[5]))
        return [".chezmoiscripts/100_linux/121_ubuntu.sh"]

    monkeypatch.setattr(safe_update, "_detect_sudo_scripts", fake_detect_sudo)
    monkeypatch.setattr(
        safe_update,
        "_preauth_sudo_if_needed",
        lambda **_kw: (False, None, "sudo authentication failed (exit 1)"),
    )
    apply_called = {"n": 0}

    def fail_if_apply_called(**_kw):
        apply_called["n"] += 1
        raise AssertionError("sudo 事前認証失敗後に本番 apply が呼ばれました")

    monkeypatch.setattr(safe_update, "_apply_from_real_repo", fail_if_apply_called)

    rc = safe_update.main(["update", *common, "--target", sha_v2, "--no-fetch"])
    cap = capsys.readouterr()
    assert rc == 1
    assert apply_called["n"] == 0
    out = json.loads(cap.out)
    assert out["ok"] is False
    assert out["stage"] == "sudo_auth"
    assert out["dest_untouched"] is True
    assert out["pending_scripts"] == []
    assert sudo_inputs == [[".chezmoiscripts/100_linux/121_ubuntu.sh"]]
    assert '"version": "v1"' in (dest / ".pi" / "agent" / "settings.json").read_text(encoding="utf-8")
    assert _git(repo, "rev-parse", "HEAD").strip() == sha_v1
    assert _git(repo, "branch", "--show-current").strip() == "main"
