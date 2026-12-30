"""executable_pib-handoff / executable_khron の設定・境界・ホスト操作の試験。"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import itertools
import json
import os
import posixpath
import random
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "home" / "dot_local" / "bin" / "executable_pib-handoff"
WRAPPER = SCRIPT.with_name("executable_khron")
CONF = ROOT / "home" / "dot_config" / "pi-sandbox"
loader = importlib.machinery.SourceFileLoader("pib_handoff_under_test", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec
ph = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = ph
loader.exec_module(ph)
linux_only = pytest.mark.skipif(
    sys.platform != "linux", reason="Linux の shebang・パイプ・O_NOFOLLOW を使う"
)


def _bwrap_usable() -> bool:
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        return False
    proc = subprocess.run(
        [bwrap, "--ro-bind", "/", "/", "true"], capture_output=True, timeout=30, check=False
    )
    return proc.returncode == 0


@pytest.mark.parametrize(
    "name",
    [
        "a.json",
        "a-b.C_d9.jsonl",
        "a.txt",
        "0.md",
        "x.csv",
        "x.tsv",
        "x.yaml",
        "x.yml",
        "x.toml",
        "A" * 128 + ".txt",
    ],
)
def test_validate_inbox_filename_accepts_supported_basenames(name):
    assert ph.validate_inbox_filename(name) == name


@pytest.mark.parametrize(
    "name",
    [
        ".a.json",
        "a..b.json",
        "a/b.json",
        "a\\b.json",
        "../a.json",
        "a.json\n",
        "a.zip",
        "A" * 129 + ".txt",
    ],
)
def test_validate_inbox_filename_rejects_escape_or_unsupported_names(name):
    with pytest.raises(ph.HandoffError):
        ph.validate_inbox_filename(name)


ROOTS = {"home_real": "/home/me", "work_real": "/work/tree", "main_repo_real": "/main/repo"}


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "//var",
        "relative",
        "/home",
        "/home/me",
        "/work",
        "/work/tree/.tmp",
        "/main",
        "/main/repo/private",
        "/private/../private",
    ],
)
def test_validate_data_path_rejects_broad_or_overlapping_paths(path):
    assert ph.validate_data_path(path, **ROOTS) is not None


def test_validate_data_path_allows_nonoverlapping_home_descendant_and_sibling():
    assert ph.validate_data_path("/home/me/data", **ROOTS) is None
    assert ph.validate_data_path("/work/tree-other", **ROOTS) is None


@pytest.mark.parametrize(
    ("path", "allowed"),
    [
        ("/", False),
        ("/home", False),
        ("/home/me", False),
        ("/usr/libexec", False),
        ("/var", False),
        ("/var/run", False),
        ("/tmp/session/work/.tmp/out", False),
        ("/tmp/main", False),
        ("/home/me/cache", False),
        ("/home/me/cache/visible/sub", False),
        ("/home/me/secrets", False),
        ("/home/me/secrets/file", False),
        ("/home/me/.pi/state", False),
        ("/home/me/.config", False),
        ("/home/me/private", True),
        ("/tmp/session/out", True),
        ("/mnt/d/out", True),
        ("/work/tree-other/out", False),
        ("/opt/private/out", False),
        ("/var/lib/out", False),
        ("/tmp", False),
        ("/run/user/42/private", False),
    ],
)
def test_validate_out_dir_boundary_checks_both_directions(path, allowed):
    reason = ph.validate_out_dir_boundary(
        path,
        home_real="/home/me",
        work_real="/tmp/session/work",
        main_repo_real="/tmp/main/repo",
        visible_paths=["/home/me/cache/visible"],
        hide_paths=["/home/me/secrets/file"],
        control_paths=["/home/me/.pi", "/home/me/.config/pi-sandbox"],
    )
    assert (reason is None) is allowed


def test_parse_config_merges_top_level_profile_and_named_items():
    shared = ph.parse_config("""
version = 1
max_inbox_bytes = 100
[profiles.demo]
repo_names = ["other"]
view = "echo '{}'"
check = "true"
[profiles.demo.views.audit]
command = ["tool", "audit"]
""")
    local = ph.parse_config(
        """
max_check_lines = 5
[profiles.demo]
path = "~/work/demo"
data = "/example/fixture"
out_dir = "/example/output"
default_view = "audit"
[profiles.demo.views.audit]
command = ["tool", "new-audit"]
output = "custom.json"
[profiles.demo.checks.extract]
command = "tool extract"
""",
        local=True,
    )
    cfg = ph.merge_config(shared, local)
    profile = cfg.profiles["demo"]
    assert (cfg.max_inbox_bytes, cfg.max_check_lines, cfg.timeout_sec) == (100, 5, 300)
    assert (profile.path, profile.data, profile.out_dir, profile.repo_names) == (
        "~/work/demo",
        "/example/fixture",
        "/example/output",
        ("other",),
    )
    assert profile.views == {
        "view": ph.View("echo '{}'", "view.json"),
        "audit": ph.View(("tool", "new-audit"), "custom.json"),
    }
    assert profile.checks == {"check": "true", "extract": "tool extract"}
    assert ph.resolve_item(cfg.profiles, "demo", "view", None) == ("demo", "audit")
    assert ph.resolve_item(cfg.profiles, None, "check", "demo:extract") == ("demo", "extract")
    with pytest.raises(ph.HandoffError):
        ph.resolve_item(cfg.profiles, "demo", "check", None)


@pytest.mark.parametrize(
    ("text", "local"),
    [
        ("", False),
        ("version=true", False),
        ("version=1.0", False),
        ("version=2", True),
        ("version=1\nstray=0", False),
        ("version=1\nmax_check_lines=2", False),
        ("version=1\nmax_inbox_bytes=104857601", False),
        ("version=1\ntimeout_sec=true", False),
        ("version=1\nprofiles=[]", False),
        ('[profiles."-demo"]', True),
        ("[profiles.demo]\nrepo_names=[1]", True),
        ("[profiles.demo]\ncheck=[]", True),
        ('[profiles.demo]\nview=["", "a"]', True),
        ('[profiles.demo.views.audit]\noutput="ok.json"', True),
        ('[profiles.demo.views.audit]\ncommand="x"\noutput="../x.json"', True),
        ('[profiles.demo.checks.extract]\ncommand="x"\noutput="x.json"', True),
        ('version=1\n[profiles.demo]\npath="/example/path"', False),
        ('version=1\n[profiles.demo]\ndata="/example/data"', False),
        ('version=1\n[profiles.demo]\nout_dir="/example/out"', False),
        ('[profiles.demo]\ndata="~/example/../data"', True),
        ('[profiles.demo]\nout_dir="relative"', True),
    ],
)
def test_parse_config_rejects_invalid_schema(text, local):
    with pytest.raises(ph.HandoffError):
        ph.parse_config(text, local=local)


def test_load_config_missing_files_and_example(tmp_path):
    assert ph.load_config(tmp_path / "handoff.toml") == ph.Config()
    assert (
        ph.merge_config(
            ph.parse_config((CONF / "handoff.toml").read_text(encoding="utf-8")),
            ph.parse_config(
                (CONF / "handoff.local.toml.example").read_text(encoding="utf-8"),
                local=True,
            ),
        )
        == ph.Config()
    )
    assert (
        ph.config_path({"XDG_CONFIG_HOME": str(tmp_path)}, "unused")
        == tmp_path / "pi-sandbox" / "handoff.toml"
    )
    assert (
        ph.config_path({"PI_HANDOFF_CONFIG": str(tmp_path / "custom.toml")}, "unused")
        == tmp_path / "custom.toml"
    )


@pytest.mark.parametrize("bad", [b"\xff", b"[broken", b"unknown = 2", None])
def test_load_config_rejects_existing_broken_local_file(tmp_path, bad):
    local = tmp_path / "handoff.local.toml"
    if bad is None:
        local.mkdir()
    else:
        local.write_bytes(bad)
    with pytest.raises(ph.HandoffError):
        ph.load_config(tmp_path / "handoff.toml")


def test_match_profile_path_beats_name_and_target_prefers_current_item(tmp_path):
    base = tmp_path.resolve()
    work, main = base / "linked", base / "demo"
    shared = ph.parse_config(
        'version=1\n[profiles.demo]\nview="demo"\n[profiles.explicit.views.demo]\ncommand="explicit"'
    )
    local = ph.parse_config('[profiles.explicit]\npath="~/demo"', local=True)
    profiles = ph.merge_config(shared, local).profiles
    assert ph.match_profile(profiles, str(work), str(main), str(base)) == "explicit"
    # リンクされた worktree の末尾名 (demo) だけでは別リポジトリ (other) に一致させない。
    assert (
        ph.match_profile(profiles, str(base / "wt" / "demo"), str(base / "other"), str(base))
        is None
    )
    assert ph.resolve_item(profiles, "explicit", "view", "demo") == ("explicit", "demo")
    assert ph.resolve_item(profiles, "explicit", "view", "demo:view") == ("demo", "view")
    assert ph.resolve_item(profiles, None, "view", "demo") == ("demo", "view")


@pytest.mark.parametrize(
    ("lines", "wanted"),
    [
        (3, ["1", "... (3 lines omitted) ...", "5"]),
        (4, ["1", "2", "... (2 lines omitted) ...", "5"]),
    ],
)
def test_truncate_check_output_keeps_line_budget_and_columns(lines, wanted):
    assert ph.truncate_check_output("1\n2\n3\n4\n5", max_lines=lines) == wanted
    assert ph.truncate_check_output("x" * 241 + "\nshort") == ["x" * 237 + "...", "short"]


@pytest.mark.parametrize(
    ("is_git", "branch", "chezmoi", "remote", "want"),
    [
        (False, "main", False, "origin", None),
        (True, "", False, "origin", None),
        (True, "feature", False, "--bad", None),
        (True, "feature", False, "up.stream", "git"),
        (True, "main", True, "origin", None),
        (True, "develop", True, "origin", None),
        (True, "ai/Bad", True, "origin", None),
        (True, "ai/scope", True, "origin", "tachy"),
        (True, "ai/scope", False, "origin", "tachy"),
    ],
)
def test_decide_ship_plan(is_git, branch, chezmoi, remote, want):
    kwargs = dict(is_git_repo=is_git, branch=branch, is_chezmoi_repo=chezmoi, remote=remote)
    if want is None:
        with pytest.raises(ph.HandoffError):
            ph.decide_ship_plan(**kwargs)
    else:
        assert ph.decide_ship_plan(**kwargs) == want


@pytest.mark.parametrize(
    ("flag", "chezmoi", "refs", "want"),
    [
        (False, False, False, None),
        (False, False, True, ("cleanup",)),
        (False, True, False, ("safe-update", "status")),
        (True, False, True, ("cleanup", "safe-update", "status")),
    ],
)
def test_decide_apply_plan(flag, chezmoi, refs, want):
    kwargs = dict(use_chezmoi=flag, is_chezmoi_repo=chezmoi, has_ai_branches=refs)
    if want is None:
        with pytest.raises(ph.HandoffError):
            ph.decide_apply_plan(**kwargs)
    else:
        assert ph.decide_apply_plan(**kwargs) == want


def test_linked_worktree_discovery_and_git_config_preflight(tmp_path):
    main, linked = tmp_path / "main", tmp_path / "linked"
    main.mkdir()
    git = shutil.which("git")
    assert git is not None
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }

    def run(cwd, *args):
        subprocess.run([git, *args], cwd=cwd, env=env, check=True, capture_output=True)

    run(main, "init", "-q")
    run(
        main,
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--allow-empty",
        "-qm",
        "fixture",
    )
    run(main, "worktree", "add", "-qb", "ai/fixture", str(linked))
    subdir = linked / "src"
    subdir.mkdir()
    assert ph.discover_repo(str(subdir), env) == ph.Repo(str(linked.resolve()), str(main.resolve()))
    ph._validate_git_config(git, str(linked), env)
    run(main, "config", "--local", "core.sshCommand", "fixture")
    with pytest.raises(ph.HandoffError, match="Git のローカル設定"):
        ph._validate_git_config(git, str(linked), env)
    run(main, "config", "--local", "--unset", "core.sshCommand")
    run(main, "config", "--local", "extensions.worktreeConfig", "true")
    ph._validate_git_config(git, str(linked), env)
    run(linked, "config", "--worktree", "core.hooksPath", "fixture")
    with pytest.raises(ph.HandoffError, match="Git のローカル設定"):
        ph._validate_git_config(git, str(linked), env)
    run(linked, "config", "--worktree", "--unset", "core.hooksPath")
    run(main, "config", "--local", "credential.helper", "!evil")
    with pytest.raises(ph.HandoffError, match="Git のローカル設定"):
        ph._validate_git_config(git, str(linked), env)
    run(main, "config", "--local", "--unset", "credential.helper")
    hook = main / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\n", encoding="utf-8")
    with pytest.raises(ph.HandoffError, match="pre-push"):
        ph._validate_push_hooks(git, ph.Repo(str(linked), str(main)), env)
    hook.unlink()
    (linked / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")
    with pytest.raises(ph.HandoffError, match="pre-commit"):
        ph._validate_push_hooks(git, ph.Repo(str(linked), str(main)), env)


def test_safe_trusted_path_removes_relative_empty_and_both_worktrees(tmp_path):
    base = tmp_path.resolve()
    work, main, wanted = (base / n for n in ("work", "main", "safe"))
    alleged = ["", "bin", str(work / ".venv" / "bin"), str(main / "bin"), str(wanted), str(wanted)]
    assert ph.safe_trusted_path(os.pathsep.join(alleged), (str(work), str(main))) == str(
        wanted.resolve()
    )


def test_safe_trusted_path_keeps_host_bin_when_called_from_home(tmp_path):
    base = tmp_path.resolve()
    home = base / "home"
    trusted = home / ".local" / "bin"
    work = home / "work"
    path = os.pathsep.join(map(str, (base, home, trusted, work / ".venv" / "bin")))
    assert ph.safe_trusted_path(
        path, (str(base), str(home), str(work)), home_real=str(home)
    ) == str(trusted.resolve())


@pytest.mark.parametrize(
    "env",
    [
        {"PI_SANDBOX_ACTIVE": "1"},
        {"PIB_SANDBOX": "offline"},
        {"MISE_STATE_DIR": "/tmp/pib-mise-state"},
    ],
)
def test_main_rejects_sandbox_before_help(capsys, env):
    assert ph.main(["--help"], env) == 2
    output = capsys.readouterr()
    assert not output.out and "ホスト側ターミナル" in output.err


def test_status_reports_existence_without_disclosing_data_or_output(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ph, "discover_repo", lambda *_: ph.Repo(str(tmp_path)))
    data, out = tmp_path / "secret-fixture", tmp_path / "secret-out"
    data.mkdir()
    monkeypatch.setattr(
        ph,
        "load_config",
        lambda *_: ph.Config(
            profiles={
                tmp_path.name: ph.Profile(
                    (tmp_path.name,),
                    data=str(data),
                    out_dir=str(out),
                    checks={"go": "echo"},
                )
            }
        ),
    )
    assert ph.main([], {"HOME": str(tmp_path), "PI_SANDBOX_ACTIVE": "0"}) == 0
    stdout = capsys.readouterr().out
    assert "data: configured ✓" in stdout and "out_dir: configured ✗" in stdout
    assert "checks: go" in stdout and "status / view / check / ship / apply" in stdout
    assert data.name not in stdout and out.name not in stdout


@pytest.mark.parametrize(
    ("code", "payload", "want"),
    [
        (0, b'{"count":1}', 0),
        (0, b"", 1),
        (0, b"not json", 1),
        (0, b"NaN", 1),
        (0, b"\xff", 1),
        (3, b'{"count":1}', 1),
    ],
)
def test_main_view_only_writes_successful_valid_json(
    monkeypatch, capsys, tmp_path, code, payload, want
):
    repo = ph.Repo(str(tmp_path / "work"))
    monkeypatch.setattr(ph, "discover_repo", lambda *_: repo)
    profile = ph.Profile(("work",), views={"audit": ph.View("audit", "audit.json")})
    monkeypatch.setattr(ph, "load_config", lambda *_: ph.Config(profiles={"work": profile}))
    monkeypatch.setattr(ph.os, "getuid", lambda: 1000, raising=False)
    runner = ph._runner_module()
    runner.load_config = lambda _: runner.Config()
    runner.find_bwrap = lambda: "/usr/bin/bwrap"
    monkeypatch.setattr(ph, "_runner_module", lambda: runner)
    monkeypatch.setattr(ph, "build_handoff_command", lambda *_, **__: ["stub"])
    monkeypatch.setattr(ph, "capture_bounded", lambda *_, **__: (code, payload))
    writes = []
    monkeypatch.setattr(ph, "safe_write_inbox", lambda *args: writes.append(args))
    assert ph.main(["view"], {"HOME": str(tmp_path)}) == want
    output = capsys.readouterr()
    if want == 0:
        assert writes == [(repo.work, "audit.json", payload)]
        assert output.out == f"OK: wrote .tmp/inbox/audit.json ({len(payload)} B)\n"
    else:
        assert not writes and not output.out and output.err.count("\n") == 1
    # 別リポジトリから <profile>:<item> を明示指定しても拒否する。
    monkeypatch.setattr(ph, "discover_repo", lambda *_: ph.Repo(str(tmp_path / "unrelated")))
    assert ph.main(["view", "work:audit"], {"HOME": str(tmp_path)}) == 2


def test_build_handoff_command_enforces_unshare_net_ro_mounts_hide_order_and_remount_ro():
    runner = ph._runner_module()
    cfg = runner.load_config(ROOT / "home" / "dot_config" / "pi-sandbox" / "runner.toml")
    dirs = {
        "/home/u",
        "/home/u/.cache/uv",
        "/home/u/.local/share/mise",
        "/home/u/repo/work",
        "/home/u/repo/main/.git",
        "/home/u/repo/main/.git/objects",
        "/home/u/repo/main/.git/refs",
        "/home/u/repo/main/.git/worktrees/work",
        "/tmp",
        "/var/tmp",
        "/mnt",
        "/media",
        "/run/user",
    }
    files = {
        "/home/u/.config/pi-sandbox/handoff.local.toml",
        "/home/u/.git-credentials",
        "/home/u/repo/work/.git",
        "/home/u/repo/main/.git/HEAD",
        "/home/u/repo/main/.git/worktrees/work/gitdir",
        "/home/u/repo/main/.git/worktrees/work/commondir",
    }
    texts = {
        "/home/u/repo/work/.git": "gitdir: /home/u/repo/main/.git/worktrees/work\n",
        "/home/u/repo/main/.git/worktrees/work/gitdir": "/home/u/repo/work/.git\n",
        "/home/u/repo/main/.git/worktrees/work/commondir": "../..\n",
    }
    host = runner.Host(
        home="/home/u",
        uid=1000,
        exists=lambda p: p in dirs or p in files,
        isdir=lambda p: p in dirs,
        issock=lambda _: False,
        realpath=posixpath.normpath,
        islink=lambda _: False,
        glob=lambda _: [],
        read_text=lambda p: texts.get(p, ""),
    )
    roots = [("usr", None), ("bin", "usr/bin"), ("etc", None), ("proc", None), ("tmp", None)]
    view_argv = ph.build_handoff_command(
        runner,
        cfg,
        host,
        bwrap="/usr/bin/bwrap",
        work="/home/u/repo/work",
        env={"GH_TOKEN": "s", "PIB_ORIG_PATH": "/p", "VIRTUAL_ENV": "/v", "KEEP": "1"},
        command=("ibe", "audit", "/data"),
        data="/mnt/d/backup",
        out=None,
        root_entries=roots,
    )
    for flag in ("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-net"):
        assert flag in view_argv
    assert "--bind" not in view_argv
    assert ["--symlink", "usr/bin", "/bin"] in [view_argv[i : i + 3] for i in range(len(view_argv))]
    triples = [view_argv[i : i + 3] for i in range(len(view_argv) - 2)]
    pairs = [view_argv[i : i + 2] for i in range(len(view_argv) - 1)]
    assert ["--ro-bind", "/home/u/.cache/uv", "/home/u/.cache/uv"] in triples
    assert ["--ro-bind", "/home/u/repo/work", "/home/u/repo/work"] in triples
    assert [
        "--ro-bind",
        "/home/u/repo/main/.git/worktrees/work",
        "/home/u/repo/main/.git/worktrees/work",
    ] in triples
    assert ["--ro-bind", "/mnt/d/backup", "/data"] in triples
    assert ["--tmpfs", "/out"] in pairs
    work_idx = triples.index(["--ro-bind", "/home/u/repo/work", "/home/u/repo/work"])
    hide_idx = triples.index(
        [
            "--ro-bind",
            "/dev/null",
            "/home/u/.config/pi-sandbox/handoff.local.toml",
        ]
    )
    remount_idx = pairs.index(["--remount-ro", "/"])
    first_unset_idx = view_argv.index("--unsetenv")
    assert work_idx < hide_idx < remount_idx < first_unset_idx
    unset_vars = {view_argv[i + 1] for i, a in enumerate(view_argv) if a == "--unsetenv"}
    assert {"GH_TOKEN", "PIB_ORIG_PATH", "VIRTUAL_ENV"} <= unset_vars and "KEEP" not in unset_vars
    assert view_argv[-4:] == ["--", "ibe", "audit", "/data"]

    check_argv = ph.build_handoff_command(
        runner,
        cfg,
        host,
        bwrap="/usr/bin/bwrap",
        work="/home/u/repo/work",
        env={},
        command="echo ok",
        data="/mnt/d/backup",
        out="/home/u/check-out",
        root_entries=roots,
    )
    rw_binds = [
        check_argv[i : i + 3] for i, a in enumerate(check_argv) if a == "--bind"
    ]
    assert rw_binds == [["--bind", "/home/u/check-out", "/out"]]


@pytest.mark.parametrize(
    ("code", "raw_lines", "want_rc", "marker"),
    [
        (0, ["hello\t\x1b[31mred\x1b[0m"], 0, "OK: check 'smoke' passed\n"),
        (5, ["bad\x07line"], 5, "FAIL: check 'smoke' exited with 5\n"),
        (-9, ["killed"], 137, "FAIL: check 'smoke' exited with -9\n"),
    ],
)
def test_main_check_sanitizes_control_chars_and_propagates_exit_code(
    monkeypatch, capsys, tmp_path, code, raw_lines, want_rc, marker
):
    base = tmp_path.resolve()
    repo = ph.Repo(str(base / "work"))
    monkeypatch.setattr(ph, "discover_repo", lambda *_: repo)
    profile = ph.Profile(("work",), checks={"smoke": "run-check"})
    monkeypatch.setattr(ph, "load_config", lambda *_: ph.Config(profiles={"work": profile}))
    monkeypatch.setattr(ph.os, "getuid", lambda: 1000, raising=False)
    runner = ph._runner_module()
    runner.load_config = lambda _: runner.Config()
    runner.find_bwrap = lambda: "/usr/bin/bwrap"
    monkeypatch.setattr(ph, "_runner_module", lambda: runner)
    monkeypatch.setattr(ph, "build_handoff_command", lambda *_, **__: ["stub"])
    monkeypatch.setattr(ph, "capture_check_output", lambda *_, **__: (code, raw_lines))
    assert ph.main(["check"], {"HOME": str(base)}) == want_rc
    output = capsys.readouterr()
    assert "\x1b" not in output.out and "\x07" not in output.out and not output.err
    assert output.out.endswith(marker)
    if code == 0:
        assert "hello\t?[31mred?[0m\n" in output.out


@pytest.fixture
def mock_host(monkeypatch, tmp_path):
    calls = []
    base = tmp_path.resolve()
    work_dir = str(base / "repo" / "work")
    main_dir = str(base / "repo" / "main")
    monkeypatch.setattr(ph, "discover_repo", lambda *_: ph.Repo(work_dir, main_dir))
    monkeypatch.setattr(ph, "_find_cli", lambda name, *_: f"/trusted/{name}")
    monkeypatch.setattr(ph, "_validate_git_config", lambda *_: None)
    monkeypatch.setattr(ph, "_validate_push_hooks", lambda *_: None)
    monkeypatch.setattr(ph, "_run_cli", lambda argv, cwd, env: calls.append((argv, cwd, env)) or 0)
    return calls


def test_main_regular_ship_uses_fixed_arguments_and_preview_is_readonly(
    monkeypatch, capsys, mock_host, tmp_path
):
    expected_work = str(tmp_path.resolve() / "repo" / "work")
    monkeypatch.setattr(ph, "_git_read", lambda *a: _ship_git(*a, branch="feature", remote_name="upstream"))
    argv = ["ship", "--remote", "upstream", "--pr", "--base", "release"]
    assert ph.main([*argv, "--dry-run"], {}) == 0
    assert not mock_host and "push -u upstream HEAD" in capsys.readouterr().out
    assert ph.main(argv, {"GIT_SSH_COMMAND": "bad", "MISE_TRUSTED_CONFIG_PATHS": "/evil"}) == 0
    assert [entry[0] for entry in mock_host] == [
        ["/trusted/git", "-c", "core.fsmonitor=false", "push", "-u", "upstream", "HEAD"],
        ["/trusted/gh", "pr", "create", "--fill", "--base", "release"],
    ]
    assert all(
        cwd == expected_work
        and "GIT_SSH_COMMAND" not in env
        and "MISE_TRUSTED_CONFIG_PATHS" not in env
        and expected_work in env["MISE_IGNORED_CONFIG_PATHS"].split(os.pathsep)
        for _, cwd, env in mock_host
    )


def _cleanup_payload(rows, **overrides):
    events = [dict(branch=branch, outcome=outcome, reason_code=reason, path=None, line="[cleanup] 結果")
              for branch, outcome, reason in rows]
    outcomes = {e["outcome"] for e in events}
    status = "error" if "error" in outcomes else "deferred" if "deferred" in outcomes else "ok"
    return json.dumps({"schema_version": 1, "command": "cleanup", "status": status, "events": events,
                       **overrides}).encode()


def _mock_apply_git(monkeypatch, current="main", *, refs=True):
    def read(_git, _cwd, _env, cmd, *_args):
        output = {"symbolic-ref": f"refs/heads/{current}\n", "for-each-ref": "refs/heads/ai/active\n" if refs else "",
                  "check-ref-format": ""}
        return SimpleNamespace(stdout=output[cmd], returncode=0)

    monkeypatch.setattr(ph, "_git_read", read)


def test_main_apply_rebases_cwd_to_main_and_uses_dry_run(monkeypatch, capsys, mock_host, tmp_path):
    _mock_apply_git(monkeypatch)
    base = tmp_path.resolve()
    root = str(base / ".local" / "share" / "chezmoi")
    env = {"HOME": str(base)}

    def capture(argv, *, cwd, env, inherit_stderr, **_limits):
        assert inherit_stderr
        mock_host.append((argv, cwd, env))
        reason = ("deferred", "DRY_RUN") if "--dry-run" in argv else ("done", "OK")
        return 0, _cleanup_payload([("ai/active", *reason)])

    monkeypatch.setattr(ph, "capture_bounded", capture)
    assert ph.main(["apply", "--chezmoi", "--dry-run", "--branch", "ai/active"], env) == 0
    assert [(argv, cwd) for argv, cwd, _ in mock_host] == [
        (["/trusted/tachy", "cleanup", "--worktrees", "--json", "--dry-run"], root)
    ]
    assert "mise run safe-update" in capsys.readouterr().out
    mock_host.clear()
    assert ph.main(["apply", "--chezmoi", "--branch", "ai/active"], env) == 0
    assert [argv[1:] for argv, _, _ in mock_host] == [
        ["cleanup", "--worktrees", "--json"], ["run", "safe-update"], ["--status"],
    ]
    assert all(cwd == root for _, cwd, _ in mock_host)


@pytest.mark.parametrize(("current", "branch_arg", "rows", "code", "reason"), [
    ("ai/active", [], [("ai/active", "deferred", "PR_NOT_MERGED")], 0, "PR_NOT_MERGED"),
    ("main", ["--branch", "ai/active"], [("ai/active", "deferred", "KEEP_FILES")], 0, "KEEP_FILES"),
    ("main", ["--branch", "ai/active"], [], 0, "TARGET_NOT_CLEANED"),
    ("main", [], [("ai/other", "error", "BRANCH_DELETE_FAILED")], 1, "CLEANUP_ERROR"),
    ("main", [], [("ai/other", "error", "BRANCH_DELETE_FAILED")], 0, "CLEANUP_ERROR"),
    ("main", [], [], 1, "CLEANUP_ERROR"),
    ("main", [], [("ai/other", "deferred", "KEEP_FILES")], 0, None),
    ("ai/active", [], [("ai/other", "deferred", "KEEP_FILES"), ("ai/active", "done", "OK")], 0, None),
])
def test_main_apply_gate(monkeypatch, capsys, mock_host, tmp_path, current, branch_arg, rows, code, reason):
    base = tmp_path.resolve()
    root = str(base / ".local" / "share" / "chezmoi")
    work = str(base / "work")
    monkeypatch.setattr(ph, "discover_repo", lambda *_: ph.Repo(work, root))
    _mock_apply_git(monkeypatch, current, refs=bool(rows) or not branch_arg)
    captures = []

    def capture(argv, *, cwd, **_kwargs):
        captures.append((argv[1:], cwd))
        return code, _cleanup_payload(rows)

    monkeypatch.setattr(ph, "capture_bounded", capture)
    result = ph.main(["apply", *branch_arg], {"HOME": str(base)})
    assert captures == [(["cleanup", "--worktrees", "--json"], root)]
    if reason:
        assert result != 0 and not mock_host
        assert capsys.readouterr().err == f"pib-handoff: {reason}: 後続の反映を中止します\n"
    else:
        assert result == 0 and [argv[1:] for argv, _, _ in mock_host] == [["run", "safe-update"], ["--status"]]


@pytest.mark.parametrize(("argv", "git_replies", "message"), [
    (["--branch", "main"], {}, "--branch には ai/* のブランチを指定してください"),
    (["--branch", "ai/invalid..ref"], {("check-ref-format", "refs/heads/ai/invalid..ref"): (1, "")},
     "--branch には ai/* のブランチを指定してください"),
    ([], {("symbolic-ref", "--quiet", "HEAD"): (128, "")}, "現在のブランチを確認できません"),
    (["--chezmoi"], {("symbolic-ref", "--quiet", "HEAD"): (0, "refs/heads/ai/active\n")},
     "反映先が別リポジトリです。反映先の ai/* を --branch で指定してください"),
])
def test_main_apply_rejects_unusable_branch_before_cleanup(monkeypatch, capsys, mock_host, tmp_path, argv, git_replies, message):
    commands = []

    def read(_git, _cwd, _env, *cmd):
        commands.append(cmd)
        code, output = git_replies[cmd]
        return SimpleNamespace(stdout=output, returncode=code)

    def unexpected_cleanup(*_a, **_kw):
        pytest.fail("無効な対象枝で cleanup を実行した")

    monkeypatch.setattr(ph, "_git_read", read)
    monkeypatch.setattr(ph, "capture_bounded", unexpected_cleanup)
    assert ph.main(["apply", *argv], {"HOME": str(tmp_path)}) != 0
    assert commands == list(git_replies) and not mock_host
    assert capsys.readouterr().err == f"pib-handoff: {message}\n"


def test_main_apply_on_detached_head_does_not_infer_target_branch(monkeypatch, capsys, mock_host, tmp_path):
    base = tmp_path.resolve()
    root = str(base / ".local" / "share" / "chezmoi")
    work = str(base / "detached")
    monkeypatch.setattr(ph, "discover_repo", lambda *_: ph.Repo(work, root))

    def read(_git, cwd, _env, cmd, *_args):
        if cmd == "symbolic-ref":
            assert cwd == work
            return SimpleNamespace(stdout="", returncode=1)
        assert cmd == "for-each-ref" and cwd == root
        return SimpleNamespace(stdout="refs/heads/ai/other\n", returncode=0)

    def capture(argv, *, cwd, **_kw):
        assert argv[1:] == ["cleanup", "--worktrees", "--json"] and cwd == root
        return 0, _cleanup_payload([("ai/other", "deferred", "KEEP_FILES")])

    monkeypatch.setattr(ph, "_git_read", read)
    monkeypatch.setattr(ph, "capture_bounded", capture)
    assert ph.main(["apply"], {"HOME": str(base)}) == 0
    assert [(argv[1:], cwd) for argv, cwd, _ in mock_host] == [(["run", "safe-update"], root), (["--status"], root)]
    assert not capsys.readouterr().err


@pytest.mark.parametrize("payload", [b"not json", _cleanup_payload([], schema_version=True),
    _cleanup_payload([], command="pr"), _cleanup_payload([], events=[{"outcome": "done"}]),
    _cleanup_payload([("ai/x", "done", "OK"), ("ai/x", "done", "OK")]),
])
def test_main_apply_refuses_invalid_cleanup_payload(monkeypatch, capsys, mock_host, tmp_path, payload):
    _mock_apply_git(monkeypatch)
    monkeypatch.setattr(ph, "capture_bounded", lambda *_a, **_kw: (0, payload))
    assert ph.main(["apply", "--chezmoi"], {"HOME": str(tmp_path)}) != 0
    assert not mock_host and "JSON 契約" in capsys.readouterr().err


SHIP_RESULT = {
    "schema_version": 1, "command": "pr", "phase": "pr", "status": "submitted", "reason_code": "OK",
    "next_actor": "human", "next_action": "review", "platform": "github",
}


def _ship_git(*argv, remote="https://github.com/example/repo.git", branch="ai/demo", remote_name="origin"):
    stdout = {
        "HEAD": branch, "--format=%s": "feat: test", "--format=%b": "summary", remote_name: remote,
    }[argv[-1]]
    return SimpleNamespace(stdout=stdout, returncode=0)


def test_main_tachy_ship_keeps_bw_session_out_of_output_and_pr_env(
    monkeypatch, capsys, mock_host, tmp_path
):

    def run(argv, **kwargs):
        if argv[1] == "doctor":
            assert argv == ["/trusted/tachy", "doctor", "--remote", "origin"]
            return SimpleNamespace(returncode=1)
        assert argv[:2] == ["/trusted/chezmoi", "apply"]
        assert kwargs["env"]["BW_SESSION"] == "not-a-real-session"
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        return SimpleNamespace(returncode=0)

    child_calls = []
    data = {**SHIP_RESULT, "title": "a\x1b\nb"}

    def capture(argv, **kwargs):
        child_calls.append((argv, kwargs))
        return 0, json.dumps(data).encode()

    work = tmp_path.resolve() / "repo" / "work"
    work.mkdir(parents=True)
    writes = []
    safe_write = ph.safe_write_inbox

    def write(*args):
        writes.append(args)
        if sys.platform == "linux":
            safe_write(*args)

    monkeypatch.setattr(ph, "_git_read", _ship_git)
    monkeypatch.setattr(ph.subprocess, "run", run)
    monkeypatch.setattr(ph, "capture_bounded", capture)
    monkeypatch.setattr(ph, "safe_write_inbox", write)
    assert ph.main(
        ["ship", "--remote", "origin", "--base", "develop"],
        {"HOME": str(tmp_path), "BW_SESSION": "not-a-real-session"},
    ) == 0
    assert mock_host == []
    (command, options), = child_calls
    assert "BW_SESSION" not in options["env"] and options["inherit_stderr"] is True
    assert options["cwd"] == str(work)
    assert command == [
        "/trusted/tachy", "pr", "--json", "--title=feat: test", "--body=summary", "--remote", "origin", "--base", "develop",
    ]
    (out_work, out_name, normalized), = writes
    assert (out_work, out_name) == (str(work), "tachy-pr.json")
    assert json.loads(normalized) == {**data, "title": "a  b"}
    if sys.platform == "linux":
        assert (work / ".tmp" / "inbox" / out_name).read_bytes() == normalized
    out = capsys.readouterr()
    assert "submitted / OK / 次: review" in out.out
    assert "not-a-real-session" not in out.out + out.err


@pytest.mark.parametrize("state", [b"true\n", b"unknown\n", None])
def test_ship_dotfiles_refuses_work_profile_or_missing_verdict(monkeypatch, capsys, mock_host, tmp_path, state):
    monkeypatch.setattr(ph, "_git_read", lambda *a: _ship_git(*a, remote="git@github.com:AppleJXD/dotfiles.git"))
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(stdout=state or b"", returncode=0 if state is not None else 1)

    monkeypatch.setattr(ph.subprocess, "run", run)
    assert ph.main(["ship", "--dry-run"], {"HOME": str(tmp_path)}) == 2
    assert calls == [["/trusted/chezmoi", "execute-template", '{{ includeTemplate "is-work" . }}']]
    assert "is-work" in capsys.readouterr().err


def test_ship_dotfiles_refuses_work_profile_on_git_mode(monkeypatch, capsys, mock_host, tmp_path):
    def git_read(*argv):
        remote = "git@github.com:AppleJXD/dotfiles.git" if "--push" in argv else "git@github.com:example/repo.git"
        return _ship_git(*argv, remote=remote, branch="feature")

    def run(argv, **_):
        assert argv == ["/trusted/chezmoi", "execute-template", '{{ includeTemplate "is-work" . }}']
        return SimpleNamespace(stdout=b"true\n", returncode=0)

    monkeypatch.setattr(ph, "_git_read", git_read)
    monkeypatch.setattr(ph.subprocess, "run", run)
    assert ph.main(["ship", "--pr"], {"HOME": str(tmp_path)}) == 2
    assert mock_host == []
    assert "is-work" in capsys.readouterr().err


def test_ship_dotfiles_writes_blocked_preflight_and_propagates_child_exit(monkeypatch, capsys, mock_host, tmp_path):
    monkeypatch.setattr(ph, "_git_read", lambda *a: _ship_git(*a, remote="https://github.com/%61pplejxd/dotfiles.git"))
    visited = []

    def run(argv, **_):
        visited.append(argv[1])
        return SimpleNamespace(stdout=b"false\n", returncode=0)

    monkeypatch.setattr(ph.subprocess, "run", run)
    reason = "WORKFLOWS_HUMAN_PUSH"
    action = "human-push-then-no-push"
    check = {"name": "workflows_human_push", "status": "fail", "reason_code": reason, "message": "human push"}
    data = {**SHIP_RESULT, "status": "blocked", "phase": "preflight", "reason_code": reason, "next_action": action,
            "preflight": {"ok": False, "checks": [check], "blocked_reason_code": reason,
                          "next_actor": "human", "next_action": action, "next_command": "tachy pr --no-push"}}
    monkeypatch.setattr(ph, "capture_bounded", lambda *_, **__: (1, json.dumps(data).encode()))
    writes = []
    monkeypatch.setattr(ph, "safe_write_inbox", lambda *a: writes.append(a))
    assert ph.main(["ship", "--dry-run"], {"HOME": str(tmp_path)}) == 1
    assert visited == ["execute-template", "doctor"]
    (_, name, inbox), = writes
    assert name == "tachy-pr.json" and json.loads(inbox) == data
    assert f"blocked / {reason} / 次: {action}" in capsys.readouterr().out


@pytest.mark.parametrize("payload", [
    b"not-json", b'{"schema_version":NaN}', b'{"schema_version":Infinity}',
    json.dumps({**SHIP_RESULT, "schema_version": True}).encode(),
    json.dumps({**SHIP_RESULT, "schema_version": 2}).encode(),
    json.dumps({**SHIP_RESULT, "unexpected": 1}).encode(),
    json.dumps({**SHIP_RESULT, "status": "bogus"}).encode(),
    json.dumps({**SHIP_RESULT, "head_sha": "bad"}).encode(),
    json.dumps({**SHIP_RESULT, "pr_url": "http://github.com/example/repo/pull/1"}).encode(),
    json.dumps({**SHIP_RESULT, "pr_number": True}).encode(),
    json.dumps(SHIP_RESULT).encode().replace(b'{', b'{"schema_version":1,', 1),
])
@pytest.mark.parametrize("child_code", [0, 17])
def test_ship_rejects_invalid_json_without_writing(monkeypatch, capsys, mock_host, tmp_path, payload, child_code):
    monkeypatch.setattr(ph, "_git_read", _ship_git)
    monkeypatch.setattr(ph.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=0))
    monkeypatch.setattr(ph, "capture_bounded", lambda *_, **__: (child_code, payload))
    monkeypatch.setattr(ph, "safe_write_inbox", lambda *_: pytest.fail("不正な結果を書き込んだ"))
    assert ph.main(["ship"], {"HOME": str(tmp_path)}) == (child_code or 2)
    cap = capsys.readouterr()
    assert not cap.out and "JSON 契約" in cap.err
    assert f"tachy が PR を作成済みの可能性があります（exit={child_code}）" in cap.err


@pytest.mark.parametrize("child_code", [0, 17])
@pytest.mark.parametrize("error, cause", [
    (OSError(13, "Permission denied", "private-path"), "Permission denied"),
    (ph.HandoffError("inbox は通常ファイルに限ります"), "通常ファイル"),
])
def test_ship_reports_inbox_write_failure(monkeypatch, capsys, mock_host, tmp_path, child_code, error, cause):
    def write(*_):
        raise error

    monkeypatch.setattr(ph, "_git_read", _ship_git)
    monkeypatch.setattr(ph.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=0))
    monkeypatch.setattr(ph, "capture_bounded", lambda *_, **__: (child_code, json.dumps(SHIP_RESULT).encode()))
    monkeypatch.setattr(ph, "safe_write_inbox", write)
    assert ph.main(["ship"], {"HOME": str(tmp_path)}) == (child_code or 2)
    cap = capsys.readouterr()
    assert not cap.out and cause in cap.err and ".tmp/inbox/tachy-pr.json" in cap.err
    assert "private-path" not in cap.err
    assert f"tachy が PR を作成済みの可能性があります（exit={child_code}）" in cap.err


def test_ship_reports_capture_failure_without_claiming_exit_is_known(monkeypatch, capsys, mock_host, tmp_path):
    def capture(*_, **__):
        raise ph.CaptureError("タイムアウトしました")

    monkeypatch.setattr(ph, "_git_read", _ship_git)
    monkeypatch.setattr(ph.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=0))
    monkeypatch.setattr(ph, "capture_bounded", capture)
    monkeypatch.setattr(ph, "safe_write_inbox", lambda *_: pytest.fail("取得できていない結果を書き込んだ"))
    assert ph.main(["ship"], {"HOME": str(tmp_path)}) == 2
    cap = capsys.readouterr()
    assert not cap.out and "タイムアウトしました" in cap.err
    assert "tachy が PR を作成済みの可能性があります（exit=不明）" in cap.err


@linux_only
def test_safe_write_inbox_refuses_symlink_and_hardlink_and_sets_mode(tmp_path):
    work, external = tmp_path / "work", tmp_path / "external"
    work.mkdir()
    external.mkdir()
    with pytest.raises(ph.HandoffError):
        ph.safe_write_inbox(str(work), "../escape.txt", b"x")
    (work / ".tmp").symlink_to(external, target_is_directory=True)
    with pytest.raises(OSError):
        ph.safe_write_inbox(str(work), "audit.json", b"x")
    (work / ".tmp").unlink()
    (work / ".tmp").mkdir()
    inbox = work / ".tmp" / "inbox"
    inbox.symlink_to(external, target_is_directory=True)
    with pytest.raises(OSError):
        ph.safe_write_inbox(str(work), "audit.json", b"x")
    inbox.unlink()
    ph.safe_write_inbox(str(work), "audit.json", b"old")
    output, secret = inbox / "audit.json", external / "secret"
    secret.write_bytes(b"unchanged")
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    ph.safe_write_inbox(str(work), "audit.json", b"new")
    assert output.read_bytes() == b"new"
    output.unlink()
    for make_link in (lambda: output.symlink_to(secret), lambda: os.link(secret, output)):
        make_link()
        with pytest.raises(ph.HandoffError):
            ph.safe_write_inbox(str(work), "audit.json", b"x")
        output.unlink()
    assert secret.read_bytes() == b"unchanged" and not list(inbox.iterdir())


@linux_only
def test_capture_bounded_stops_on_timeout_limit_and_merges_stderr():
    def capture(source, limit=16, timeout=5):
        return ph.capture_bounded(
            [sys.executable, "-c", source],
            env=dict(os.environ),
            max_bytes=limit,
            timeout_sec=timeout,
            merge_stderr=True,
        )

    assert capture("import sys; print('oops', file=sys.stderr); sys.exit(3)") == (3, b"oops\n")
    with pytest.raises(ph.CaptureError, match="バイト上限"):
        capture("print('x' * 4096)")
    with pytest.raises(ph.CaptureError, match="タイムアウト"):
        capture("import time; time.sleep(10)", timeout=1)


@linux_only
def test_khron_wrapper_ignores_fake_programs_and_bash_env(tmp_path):
    for source, name in ((SCRIPT, "pib-handoff"), (WRAPPER, "khron")):
        dest = tmp_path / name
        shutil.copyfile(source, dest)
        dest.chmod(0o700)
    fake = tmp_path / "fake"
    fake.mkdir()
    marker = tmp_path / "ran"
    startup = fake / "startup"
    startup.write_text(f"printf ran > '{marker}'\n", encoding="utf-8")
    for name in ("python3", "dirname", "readlink"):
        program = fake / name
        program.write_text("#!/bin/sh\nexit 9\n", encoding="utf-8")
        program.chmod(0o700)
    env = {"HOME": str(tmp_path), "PATH": str(fake), "BASH_ENV": str(startup), "LANG": "C.UTF-8"}
    for name in ("khron", "pib-handoff"):
        proc = subprocess.run(
            [str(tmp_path / name), "--help"], cwd=fake, env=env, capture_output=True, check=False
        )
        assert proc.returncode == 0, proc.stderr
        assert b"status" in proc.stdout
    assert not marker.exists()
    bad = tmp_path / "handoff.local.toml"
    bad.symlink_to(tmp_path / "absent")
    with pytest.raises(ph.HandoffError):
        ph.load_config(tmp_path / "handoff.toml")


@linux_only
@pytest.mark.parametrize("force_harness", [False, True])
def test_view_and_check_end_to_end_pipeline(monkeypatch, capsys, tmp_path, force_harness):
    base = tmp_path.resolve()
    home = base / "home"
    work = home / "repo"
    data = base / "raw-data"
    out_dir = home / "check-out"
    conf_dir = home / ".config" / "pi-sandbox"
    for d in (work / ".tmp", data, out_dir, conf_dir):
        d.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=work, check=True)
    (data / "sample.txt").write_text("SECRET_RAW_DATA\n", encoding="utf-8")
    shutil.copyfile(CONF / "runner.toml", conf_dir / "runner.toml")
    (conf_dir / "handoff.toml").write_text("version = 1\n", encoding="utf-8")
    use_real_bwrap = not force_harness and _bwrap_usable()
    if use_real_bwrap:
        host_netns = os.readlink("/proc/self/ns/net")
        (work / "probe_view.py").write_text(
            "import errno, json, os, pathlib\n"
            "netns = os.readlink('/proc/self/ns/net')\n"
            "try:\n"
            "    hidden = (pathlib.Path.home() / '.config/pi-sandbox/handoff.local.toml').read_bytes()\n"
            "except PermissionError:\n"
            "    hidden = b''\n"
            "ro = False\n"
            "try:\n"
            "    pathlib.Path('.tmp/leak').write_text('x')\n"
            "except OSError as exc:\n"
            "    ro = exc.errno == errno.EROFS\n"
            "print(json.dumps({'net_isolated': netns != "
            f"{host_netns!r}"
            ", 'hidden_len': len(hidden), 'work_ro': ro, "
            "'has_data': pathlib.Path('/data/sample.txt').is_file()}))\n",
            encoding="utf-8",
        )
        (work / "probe_check.py").write_text(
            "import pathlib\n"
            "pathlib.Path('/out/result.txt').write_text('verified\\n')\n"
            "print('check-line-ok')\n",
            encoding="utf-8",
        )
    else:
        # userns 制限下の Linux CI でも skip 増を起こさず全パイプラインと bwrap 引数を検証する。
        fake_bwrap = base / "fake-bwrap"
        fake_bwrap.write_text(
            f"#!{sys.executable}\n"
            "import os, subprocess, sys\n"
            "argv = sys.argv[1:]\n"
            "sep = argv.index('--')\n"
            "opts, cmd = argv[:sep], argv[sep + 1:]\n"
            "triples = [opts[i:i + 3] for i in range(len(opts) - 2)]\n"
            "pairs = [opts[i:i + 2] for i in range(len(opts) - 1)]\n"
            "assert '--unshare-net' in opts and ['--remount-ro', '/'] in pairs\n"
            f"assert ['--ro-bind', {str(work)!r}, {str(work)!r}] in triples\n"
            f"assert ['--ro-bind', '/dev/null', {str(conf_dir / 'handoff.local.toml')!r}] in triples\n"
            f"assert ['--ro-bind', {str(data)!r}, '/data'] in triples\n"
            "cwd = opts[opts.index('--chdir') + 1]\n"
            "env = dict(os.environ)\n"
            "for i, token in enumerate(opts):\n"
            "    if token == '--setenv':\n"
            "        env[opts[i + 1]] = opts[i + 2]\n"
            "if ['--bind', "
            f"{str(out_dir)!r}"
            ", '/out'] in triples:\n"
            f"    env['FAKE_OUT'] = {str(out_dir)!r}\n"
            "raise SystemExit(subprocess.call(cmd, cwd=cwd, env=env))\n",
            encoding="utf-8",
        )
        fake_bwrap.chmod(0o700)
        real_loader = ph._runner_module

        def patched_runner():
            mod = real_loader()
            mod.find_bwrap = lambda: str(fake_bwrap)
            return mod

        monkeypatch.setattr(ph, "_runner_module", patched_runner)
        (work / "probe_view.py").write_text(
            "import json, os\n"
            "print(json.dumps({'net_isolated': os.environ.get('PI_SANDBOX_ACTIVE') == '1', "
            "'hidden_len': 0, 'work_ro': True, 'has_data': True}))\n",
            encoding="utf-8",
        )
        (work / "probe_check.py").write_text(
            "import os, pathlib\n"
            "pathlib.Path(os.environ['FAKE_OUT'], 'result.txt').write_text('verified\\n')\n"
            "print('check-line-ok')\n",
            encoding="utf-8",
        )
    (conf_dir / "handoff.local.toml").write_text(
        f'version = 1\n[profiles.repo]\npath = "{work}"\ndata = "{data}"\nout_dir = "{out_dir}"\n'
        f'[profiles.repo.views.audit]\ncommand = ["{sys.executable if not use_real_bwrap else "/usr/bin/python3"}", "probe_view.py"]\n'
        'output = "audit.json"\n'
        f'[profiles.repo.checks.smoke]\ncommand = ["{sys.executable if not use_real_bwrap else "/usr/bin/python3"}", "probe_check.py"]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(work)
    env = {
        "HOME": str(home),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PI_SANDBOX_RUNNER_CONFIG": str(conf_dir / "runner.toml"),
        "PI_HANDOFF_CONFIG": str(conf_dir / "handoff.toml"),
    }
    assert ph.main(["view"], env) == 0
    payload = json.loads((work / ".tmp" / "inbox" / "audit.json").read_text(encoding="utf-8"))
    assert payload == {"net_isolated": True, "hidden_len": 0, "work_ro": True, "has_data": True}
    assert not (work / ".tmp" / "leak").exists()
    capsys.readouterr()
    assert ph.main(["check"], env) == 0
    check_stdout = capsys.readouterr().out
    assert check_stdout == "check-line-ok\nOK: check 'smoke' passed\n"
    assert (out_dir / "result.txt").read_text(encoding="utf-8") == "verified\n"


def test_stream_line_truncator_chunk_invariance_and_narrow_col_spec_lock():
    """Spec-Lock (formal-verify): 任意のチャンク境界 (UTF-8 / CRLF 跨ぎ) と狭い max_cols でも
    一括切り詰めと完全一致し、省略マーカー行を含め max_lines / max_cols を絶対に超えない。"""
    rng = random.Random(20261212)
    # Hypothesis が発見した反例 (max_cols < len("... (2 lines omitted) ...")) の固定回帰
    narrow = ph.truncate_check_output("\na\nb\n\x00", max_lines=3, max_cols=10)
    assert narrow == ["", "... (2 ...", "\x00"]
    assert all(len(ln) <= 10 for ln in narrow)

    alphabet = ["a", "あ", "🧪", "\t", "0123456789"]
    seps = ["\n", "\r\n", "\r"]
    for _ in range(120):
        n_lines = rng.randint(0, 30)
        sep = rng.choice(seps)
        raw_text = sep.join(
            "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
            for _ in range(n_lines)
        )
        if rng.choice((True, False)):
            raw_text += sep
        payload = raw_text.encode("utf-8")
        max_lines = rng.randint(3, 12)
        max_cols = rng.randint(8, 50)
        cuts = sorted({0, len(payload), *(rng.randint(0, len(payload)) for _ in range(12))})
        trunc = ph.StreamLineTruncator(max_lines=max_lines, max_cols=max_cols)
        for a, b in itertools.pairwise(cuts):
            trunc.feed_bytes(payload[a:b], final=False)
        trunc.feed_bytes(b"", final=True)
        got = trunc.result()
        want = ph.truncate_check_output(
            payload.decode("utf-8", errors="replace"), max_lines=max_lines, max_cols=max_cols
        )
        assert got == want
        assert len(got) <= max_lines
        assert all(len(ln) <= max_cols for ln in got)


def test_out_dir_boundary_matches_independent_sandbox_visibility_oracle():
    """Spec-Lock (formal-verify): 許可された out_dir 配下が pib サンドボックス内から 100% 不可視であり、
    かつ秘密・制御・システム・作業領域と一切交差しないことを全候補木上で検証する。"""
    candidates = (
        "/",
        "/usr",
        "/usr/local/out",
        "/etc/out",
        "/opt/private/out",
        "/var/lib/out",
        "/tmp",
        "/tmp/out",
        "/tmp/work",
        "/tmp/work/.tmp/out",
        "/mnt",
        "/mnt/d/out",
        "/home",
        "/home/u",
        "/home/u/private_out",
        "/home/u/repo",
        "/home/u/repo/.tmp/out",
        "/home/u/cache/vis",
        "/home/u/cache/vis/sub",
        "/home/u/cache",
        "/home/u/.ssh",
        "/home/u/.ssh/sub",
        "/home/u/.pi",
    )
    masks = ("/tmp", "/var/tmp", "/mnt", "/media", "/run/user", "/home/u")
    vis = ["/home/u/cache/vis"]
    hide = ["/home/u/.ssh"]
    ctrl = ["/home/u/.pi", "/home/u/.config/pi-sandbox", "/home/u/.local/bin"]

    def sub(a: str, b: str) -> bool:
        return a == b or a.startswith(b.rstrip("/") + "/")

    for work in ("/home/u/repo", "/tmp/work"):
        for cand in candidates:
            allowed = (
                ph.validate_out_dir_boundary(
                    cand,
                    home_real="/home/u",
                    work_real=work,
                    main_repo_real="/home/u/main_repo",
                    visible_paths=vis,
                    hide_paths=hide,
                    control_paths=ctrl,
                    mask_roots=masks,
                )
                is None
            )
            if allowed:
                probe = cand.rstrip("/") + "/leaf"
                # サンドボックス内から見える条件に絶対に当たらないこと
                in_mask = any(sub(probe, m) for m in masks)
                in_vis = any(sub(probe, v) for v in vis)
                in_work = sub(probe, work) or sub(probe, "/home/u/main_repo")
                assert in_mask and not in_vis and not in_work
                for p in (*ph.SYSTEM_DIRS, *hide, *ctrl):
                    assert not (sub(cand, p) or sub(p, cand))


@linux_only
def test_capture_check_output_completes_on_huge_log_without_byte_limit_kill():
    """check は max_inbox_bytes を超える長大進捗ログでも kill せず完走し、定数行数に切り詰める。"""
    code, lines = ph.capture_check_output(
        [sys.executable, "-c", "for i in range(50000): print(f'row-{i:05d}-padding')"],
        env=dict(os.environ),
        timeout_sec=15,
        max_lines=5,
    )
    assert code == 0
    assert lines == [
        "row-00000-padding",
        "row-00001-padding",
        "... (49996 lines omitted) ...",
        "row-49998-padding",
        "row-49999-padding",
    ]


def test_pib_handoff_allows_explicit_off_modes_and_blocks_active_or_unknown_sandbox(capsys):
    """PIB_SANDBOX が未設定・空・0・off のときはホスト実行を認め、1・on・offline・未知の値は拒否する。"""
    for allowed_env in ({}, {"PIB_SANDBOX": ""}, {"PIB_SANDBOX": "0"}, {"PIB_SANDBOX": "off"}, {"PIB_SANDBOX": "OFF"}):
        with pytest.raises(SystemExit) as exc:
            ph.main(["--unknown-flag"], env=allowed_env)
        assert exc.value.code == 2
        assert "usage: khron " in capsys.readouterr().err
    for blocked_val in ("1", "on", "ON", "offline", "OFFLINE", "bogus"):
        assert ph.main(["status"], env={"PIB_SANDBOX": blocked_val}) == 2
        assert "サンドボックス内からは実行できません" in capsys.readouterr().err
