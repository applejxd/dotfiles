"""home/dot_local/bin/executable_krun と krun.cmd: 補助スクリプト (.tmp/keep/<話題>/) の短い入口。"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KRUN = ROOT / "home" / "dot_local" / "bin" / "executable_krun"
KRUN_CMD = ROOT / "home" / "dot_local" / "bin" / "krun.cmd"


def _load_krun_module():
    loader = importlib.machinery.SourceFileLoader("executable_krun", str(KRUN))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def make_topic(root: Path, name: str, scripts: dict[str, str], mtime: int | None = None) -> Path:
    d = root / name
    d.mkdir(parents=True)
    for fname, body in scripts.items():
        (d / fname).write_text(body, encoding="utf-8", newline="\n")
    if mtime is not None:
        os.utime(d, (mtime, mtime))
    return d


def krun(root: Path | None, *args: str, cwd: Path | None = None, env_extra: dict[str, str] | None = None):
    env = {k: v for k, v in os.environ.items() if k not in ("KRUN_ROOT", "PK_ROOT")}
    if root is not None:
        env["HOME"] = str(root.parent / "home")  # 実際のホームの置き場を読まない
        env["KRUN_ROOT"] = str(root)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(KRUN), *args],
        cwd=cwd or (root.parent if root is not None else ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


@pytest.fixture
def keep(tmp_path: Path) -> Path:
    root = tmp_path / "keep"
    root.mkdir()
    return root


ECHO = '# {desc}\nset -eu\necho "args=$*"\nexit 3\n'


def test_runs_the_entry_with_arguments_and_passes_the_exit_code(keep):
    make_topic(keep, "pending-e2e", {"e2e.sh": ECHO.format(desc="試験の道具")})
    r = krun(keep, "pending-e2e", "status", "x y")
    assert r.returncode == 3
    assert r.stdout.strip() == "args=status x y"
    assert "→ sh" in r.stderr and "e2e.sh" in r.stderr  # 実行前に、実際のパスを示す


def test_unique_partial_match_runs_and_ambiguous_does_not(keep):
    marker = keep.parent / "ran"
    body = f'touch "{marker.as_posix()}"\n'
    make_topic(keep, "pending-e2e", {"a.sh": body})
    make_topic(keep, "pending-cleanup", {"b.sh": body})
    ok = krun(keep, "e2e")
    assert ok.returncode == 0 and marker.exists()
    marker.unlink()
    amb = krun(keep, "pending")
    assert amb.returncode == 2
    assert "pending-e2e" in amb.stderr and "pending-cleanup" in amb.stderr
    assert not marker.exists(), "曖昧なのに実行された"


def test_run_sh_is_preferred_over_other_scripts(keep):
    make_topic(keep, "t", {"run.sh": "echo run\n", "other.sh": "echo other\n"})
    assert krun(keep, "t").stdout.strip() == "run"


def test_several_scripts_without_run_sh_is_refused(keep):
    marker = keep.parent / "ran"
    make_topic(keep, "t", {"a.sh": f"touch {marker}\n", "b.sh": f"touch {marker}\n"})
    r = krun(keep, "t")
    assert r.returncode == 2 and "run.sh" in r.stderr
    assert not marker.exists()


@pytest.mark.parametrize("flag", ["-n", "--dry-run"])
def test_dry_run_shows_the_head_comment_and_does_not_execute(keep, flag):
    marker = keep.parent / "ran"
    make_topic(keep, "t", {"x.sh": f"set -eu\n# 1 行目の説明\n# 2 行目\ntouch {marker}\n"})
    r = krun(keep, flag, "t")
    assert r.returncode == 0
    assert "x.sh" in r.stdout and "# 1 行目の説明" in r.stdout and "# 2 行目" in r.stdout
    assert not marker.exists(), f"{flag} なのに実行された"


def test_dry_run_without_topic_fails_with_usage(keep):
    r = krun(keep, "-n")
    assert r.returncode == 2
    assert "krun -n <話題>" in r.stderr


@pytest.mark.parametrize("bad", ["..", "a/b", "a\\b", "."])
def test_path_like_topic_names_are_refused(keep, bad):
    marker = keep.parent / "ran"
    (keep.parent / "x.sh").write_text(f"touch {marker}\n", encoding="utf-8")
    r = krun(keep, bad)
    assert r.returncode == 2
    assert not marker.exists()


def test_an_entry_symlinked_outside_the_root_is_refused(keep):
    marker = keep.parent / "ran"
    outside = keep.parent / "outside.sh"
    outside.write_text(f'touch "{marker.as_posix()}"\n', encoding="utf-8")
    d = make_topic(keep, "t", {})
    try:
        (d / "run.sh").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("シンボリックリンクを作れない環境")
    r = krun(keep, "t")
    assert r.returncode == 2 and "外" in r.stderr
    assert not marker.exists(), "置き場の外のスクリプトが実行された"


def test_no_arguments_shows_usage_and_the_topics_with_descriptions_newest_first(keep):
    make_topic(keep, "old-topic", {"a.sh": "# 古い話題の説明\n"}, mtime=1_000_000_000)
    make_topic(
        keep, "new-topic", {"b.sh": "#!/bin/sh\nset -eu\n# 新しい話題の説明\n"}, mtime=1_900_000_000
    )
    make_topic(keep, "commit-draft", {})  # スクリプトの無い話題は出さない
    r = krun(keep)
    assert r.returncode == 0
    out = r.stdout.splitlines()
    assert out[0].startswith("使い方: krun")
    names = [ln.split()[0] for ln in out[1:]]
    assert names == ["new-topic", "old-topic"], out
    assert "新しい話題の説明" in r.stdout and "古い話題の説明" in r.stdout


def test_help_shows_japanese_guide(keep):
    r = krun(keep, "--help")
    assert r.returncode == 0
    assert "krun" in r.stdout and "KRUN_ROOT" in r.stdout and "PK_ROOT" in r.stdout


def test_long_descriptions_are_clipped_for_a_narrow_screen(keep):
    make_topic(keep, "t", {"a.sh": "# " + "あ" * 80 + "\n"})
    line = krun(keep).stdout.splitlines()[1]
    assert line.endswith("...")
    width = sum(2 if ord(c) > 0x2E80 else 1 for c in line)
    assert width <= 60, (width, line)


def test_complete_emits_name_and_escaped_description(keep):
    make_topic(keep, "t", {"a.sh": "# 例: a:b の説明\n"})
    r = krun(keep, "--complete")
    assert r.returncode == 0
    assert r.stdout.strip() == "t:例\\: a\\:b の説明"


def test_krun_root_takes_precedence_over_pk_root_and_pk_root_works_as_fallback(tmp_path):
    keep_krun = tmp_path / "keep-krun"
    keep_pk = tmp_path / "keep-pk"
    make_topic(keep_krun, "only-krun", {"run.sh": "echo from-krun\n"})
    make_topic(keep_pk, "only-pk", {"run.sh": "echo from-pk\n"})

    # KRUN_ROOT と PK_ROOT の両方があるときは KRUN_ROOT が優先
    r1 = krun(
        None,
        "only-krun",
        cwd=tmp_path,
        env_extra={"HOME": str(tmp_path / "home"), "KRUN_ROOT": str(keep_krun), "PK_ROOT": str(keep_pk)},
    )
    assert r1.returncode == 0 and r1.stdout.strip() == "from-krun"

    # KRUN_ROOT 未設定なら PK_ROOT へ互換フォールバック
    r2 = krun(
        None,
        "only-pk",
        cwd=tmp_path,
        env_extra={"HOME": str(tmp_path / "home"), "PK_ROOT": str(keep_pk)},
    )
    assert r2.returncode == 0 and r2.stdout.strip() == "from-pk"


def test_root_falls_back_to_the_nearest_dot_tmp_keep_upward(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".tmp" / "keep").mkdir(parents=True)
    make_topic(repo / ".tmp" / "keep", "found", {"a.sh": "echo here\n"})
    sub = repo / "sub" / "dir"
    sub.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k not in ("KRUN_ROOT", "PK_ROOT")}
    env["HOME"] = str(tmp_path / "home")
    r = subprocess.run(
        [sys.executable, str(KRUN), "found"],
        cwd=sub,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert r.returncode == 0 and r.stdout.strip() == "here", r.stderr


def test_unknown_topic_lists_the_candidates(keep):
    make_topic(keep, "known", {"a.sh": "# 説明\n"})
    r = krun(keep, "nope")
    assert r.returncode == 2 and "known" in r.stderr


def test_resolve_windows_sh_falls_back_to_git_for_windows_when_path_lacks_sh(tmp_path, monkeypatch):
    """PATH に sh が無くても %ProgramFiles%\\Git\\bin\\sh.exe を見つけて PATH へ補完する。"""
    mod = _load_krun_module()
    prog = tmp_path / "Program Files"
    git_bin_sh = prog / "Git" / "bin" / "sh.exe"
    git_bin_sh.parent.mkdir(parents=True)
    git_bin_sh.write_text("", encoding="utf-8")

    monkeypatch.setattr(mod.shutil, "which", lambda _cmd, path=None: None)
    sh_bin, child_env = mod.resolve_windows_sh({"Path": r"C:\Windows\System32", "ProgramFiles": str(prog)})
    assert sh_bin == str(git_bin_sh)
    assert child_env["Path"].startswith(f"{git_bin_sh.parent};")


def test_windows_krun_cmd_runs_and_preserves_exit_code(tmp_path):
    """Windows の krun.cmd が実行・引数渡し・非ゼロ終了コード伝搬と Git sh 補完を行えること。"""
    if os.name != "nt":
        pytest.skip("Windows 専用試験")
    fake_home = tmp_path / "home"
    target_script = fake_home / ".local" / "bin" / "krun"
    target_script.parent.mkdir(parents=True)
    shutil.copy2(KRUN, target_script)

    keep = tmp_path / "keep"
    make_topic(keep, "demo", {"run.sh": '# デモの道具\necho "args=$*"\nexit 3\n'})

    env = dict(os.environ, USERPROFILE=str(fake_home), HOME=str(fake_home), KRUN_ROOT=str(keep))

    # 1. --help は exit 0 で日本語ヘルプを出す
    p_help = subprocess.run(
        ["cmd.exe", "/c", str(KRUN_CMD), "--help"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert p_help.returncode == 0, p_help.stderr
    assert "krun" in p_help.stdout

    # 2. スクリプト実行で引数と非ゼロ終了コード (3) がそのまま伝搬する
    p_run = subprocess.run(
        ["cmd.exe", "/c", str(KRUN_CMD), "demo", "a", "b c"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert p_run.returncode == 3, p_run.stderr
    assert p_run.stdout.strip() == "args=a b c"

    # 3. 未知の話題は exit 2 をそのまま返す (0 に潰れない)
    p_err = subprocess.run(
        ["cmd.exe", "/c", str(KRUN_CMD), "nope"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert p_err.returncode == 2
    assert "demo" in p_err.stderr
