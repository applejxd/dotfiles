"""scripts/isolated_smoke.py（3 OS 共通の隔離 chezmoi apply ＋ 起動スモーク）の試験。"""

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
SCRIPT = ROOT / "scripts" / "isolated_smoke.py"

_spec = importlib.util.spec_from_file_location("isolated_smoke", SCRIPT)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["isolated_smoke"] = smoke
_spec.loader.exec_module(smoke)

needs_chezmoi = pytest.mark.skipif(not shutil.which("chezmoi"), reason="chezmoi is not installed")


def _write_minimal_valid_dest(dest: Path) -> None:
    """check_destination が全項目を通せる最小の展開先を作る。"""
    dest.mkdir(parents=True, exist_ok=True)
    for rel in smoke.PI_JSON_TARGETS:
        fp = dest / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text('{"ok": true}\n', encoding="utf-8")

    git_cfg = dest / ".config" / "git" / "config"
    git_cfg.parent.mkdir(parents=True, exist_ok=True)
    git_cfg.write_text("[core]\n\tautocrlf = false\n", encoding="utf-8")
    git_hooks = dest / ".config" / "git" / "hooks"
    git_hooks.mkdir(parents=True, exist_ok=True)
    for hook_name in ("pre-commit", "commit-msg"):
        (git_hooks / hook_name).write_text("#!/usr/bin/env sh\nexit 0\n", encoding="utf-8")

    (dest / ".vimrc").write_text(
        "set encoding=utf-8\n"
        "silent! colorscheme iceberg\n"
        "if has('clipboard') && empty($SSH_CONNECTION)\n"
        "  set clipboard=unnamedplus\n"
        "endif\n",
        encoding="utf-8",
    )

    if os.name == "nt":
        prof = dest / ".config" / "powershell" / "profile.ps1"
        prof.parent.mkdir(parents=True, exist_ok=True)
        prof.write_text("$global:__smoke = 1\n", encoding="utf-8-sig")
        krun = dest / ".local" / "bin" / "krun"
        krun.parent.mkdir(parents=True, exist_ok=True)
        krun.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        shutil.copy2(ROOT / "home" / "dot_local" / "bin" / "krun.cmd", dest / ".local" / "bin" / "krun.cmd")
    else:
        shellenv = dest / ".config" / "shell" / "shellenv.sh"
        shellenv.parent.mkdir(parents=True, exist_ok=True)
        shellenv.write_text("#!/bin/sh\nexport __SMOKE_SHELLENV=1\n", encoding="utf-8")
        (dest / ".zshenv").write_text("export __SMOKE_ZSHENV=1\n", encoding="utf-8")
        krun = dest / ".local" / "bin" / "krun"
        krun.parent.mkdir(parents=True, exist_ok=True)
        krun.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")


def test_check_destination_passes_on_valid_layout_and_detects_corruption(tmp_path):
    dest = tmp_path / "dest"
    _write_minimal_valid_dest(dest)

    steps = smoke.check_destination(dest, min_entries=5)
    failed = [s for s in steps if s.status == "failed"]
    assert not failed, failed

    # 1. Pi JSON 破損を検出する
    (dest / ".pi" / "agent" / "settings.json").write_text("{broken", encoding="utf-8")
    steps_bad_json = smoke.check_destination(dest, min_entries=5)
    by_name = {s.name: s for s in steps_bad_json}
    assert by_name["pi-json"].status == "failed"

    # 2. Vim の SSH_CONNECTION ガード違反を検出する（vim がある環境のみ）
    _write_minimal_valid_dest(dest)
    vim_bin = smoke._resolve_vim_binary()
    if vim_bin:
        (dest / ".vimrc").write_text("set clipboard=unnamedplus\n", encoding="utf-8")
        steps_bad_vim = smoke.check_destination(dest, min_entries=5)
        by_name_vim = {s.name: s for s in steps_bad_vim}
        # clipboard 対応ビルドなら失敗、非対応ビルドなら &clipboard=="" のためスキップ相当
        has_cb = smoke._run([vim_bin, "--version"]).stdout
        if "+clipboard" in has_cb:
            assert by_name_vim["vim-smoke"].status == "failed"
            assert f"vim={vim_bin}" in by_name_vim["vim-smoke"].detail


def test_resolve_chezmoi_binary_resolves_mise_shim_and_fallbacks(tmp_path, monkeypatch):
    """mise shim 経由の chezmoi を実体パスへ解決し、通常バイナリや失敗時は安全に扱う。"""
    # 1. mise/shims/chezmoi を検知して `mise which chezmoi` の実体パスへ解決する
    shim = tmp_path / ".local" / "share" / "mise" / "shims" / "chezmoi"
    shim.parent.mkdir(parents=True)
    shim.write_text("", encoding="utf-8")
    real_bin = tmp_path / ".local" / "share" / "mise" / "installs" / "chezmoi" / "2.0.0" / "bin" / "chezmoi"
    real_bin.parent.mkdir(parents=True)
    real_bin.write_text("", encoding="utf-8")

    run_calls: list[tuple[list[str], int | None]] = []

    def fake_which_shim(name: str) -> str | None:
        if name == "chezmoi":
            return str(shim)
        if name == "mise":
            return "/usr/local/bin/mise"
        return None

    def fake_run_ok(cmd, *, cwd=None, env=None, timeout=180):
        run_calls.append((list(cmd), timeout))
        return subprocess.CompletedProcess(list(cmd), 0, f"{real_bin}\n", "")

    monkeypatch.setattr(smoke.shutil, "which", fake_which_shim)
    monkeypatch.setattr(smoke, "_run", fake_run_ok)

    assert smoke._resolve_chezmoi_binary() == str(real_bin)
    assert run_calls == [(["/usr/local/bin/mise", "which", "chezmoi"], 15)]

    # 2. mise which が失敗または不在パスを返した場合は元の shim パスへ安全にフォールバックする
    monkeypatch.setattr(
        smoke,
        "_run",
        lambda cmd, **_kwargs: subprocess.CompletedProcess(list(cmd), 1, "", "mise error"),
    )
    assert smoke._resolve_chezmoi_binary() == str(shim)

    monkeypatch.setattr(
        smoke,
        "_run",
        lambda cmd, **_kwargs: subprocess.CompletedProcess(list(cmd), 0, str(tmp_path / "missing-bin") + "\n", ""),
    )
    assert smoke._resolve_chezmoi_binary() == str(shim)

    # 3. mise コマンド自体が PATH に無い場合も元の shim パスへフォールバックする
    monkeypatch.setattr(smoke.shutil, "which", lambda name: str(shim) if name == "chezmoi" else None)
    assert smoke._resolve_chezmoi_binary() == str(shim)

    # 4. 通常バイナリ（/usr/bin/chezmoi 等）では mise を一切呼ばない
    plain_bin = tmp_path / "usr" / "bin" / "chezmoi"
    plain_bin.parent.mkdir(parents=True)
    plain_bin.write_text("", encoding="utf-8")

    def fail_if_called(cmd, **_kwargs):
        raise AssertionError(f"通常バイナリでは mise を呼ばない想定です: {cmd}")

    monkeypatch.setattr(smoke.shutil, "which", lambda name: str(plain_bin) if name == "chezmoi" else "/usr/bin/mise")
    monkeypatch.setattr(smoke, "_run", fail_if_called)
    assert smoke._resolve_chezmoi_binary() == str(plain_bin)

    # 5. chezmoi が見つからない場合は None
    monkeypatch.setattr(smoke.shutil, "which", lambda _name: None)
    assert smoke._resolve_chezmoi_binary() is None


def test_resolve_chezmoi_binary_detects_symlink_to_mise(tmp_path, monkeypatch):
    """パス名に mise/shims を含まなくても実体 symlink 先が mise なら shim 扱いする。"""
    fake_mise = tmp_path / "bin" / "mise"
    fake_mise.parent.mkdir(parents=True)
    fake_mise.write_text("", encoding="utf-8")
    symlink_chezmoi = tmp_path / "custom" / "chezmoi"
    symlink_chezmoi.parent.mkdir(parents=True)
    try:
        symlink_chezmoi.symlink_to(fake_mise)
    except OSError:
        pytest.skip("symlink 作成権限がありません")

    real_bin = tmp_path / "real" / "chezmoi"
    real_bin.parent.mkdir(parents=True)
    real_bin.write_text("", encoding="utf-8")

    monkeypatch.setattr(
        smoke.shutil,
        "which",
        lambda name: str(symlink_chezmoi) if name == "chezmoi" else str(fake_mise),
    )
    monkeypatch.setattr(
        smoke,
        "_run",
        lambda cmd, **_kwargs: subprocess.CompletedProcess(list(cmd), 0, f"{real_bin}\n", ""),
    )
    assert smoke._resolve_chezmoi_binary() == str(real_bin)


def test_resolve_vim_binary_prefers_git_vim_on_windows_and_falls_back(tmp_path, monkeypatch):
    """Windows では %ProgramFiles%\\Git\\usr\\bin\\vim.exe を PATH より優先し、無ければ shutil.which に戻る。"""
    prog_files = tmp_path / "Program Files"
    git_vim = prog_files / "Git" / "usr" / "bin" / "vim.exe"
    git_vim.parent.mkdir(parents=True)
    git_vim.write_text("", encoding="utf-8")

    monkeypatch.setenv("PROGRAMFILES", str(prog_files))
    monkeypatch.delenv("PROGRAMW6432", raising=False)
    monkeypatch.setattr(smoke.shutil, "which", lambda _cmd: r"C:\scoop\shims\vim.exe")

    assert smoke._resolve_vim_binary(is_windows=True) == str(git_vim)

    # Git 付属 vim.exe が無ければ shutil.which("vim") にフォールバックする
    git_vim.unlink()
    assert smoke._resolve_vim_binary(is_windows=True) == r"C:\scoop\shims\vim.exe"

    # PROGRAMFILES 未設定でも PROGRAMW6432 が設定されていればそちらを参照する
    git_vim.write_text("", encoding="utf-8")
    monkeypatch.delenv("PROGRAMFILES", raising=False)
    monkeypatch.setenv("PROGRAMW6432", str(prog_files))
    assert smoke._resolve_vim_binary(is_windows=True) == str(git_vim)

    # PROGRAMFILES / PROGRAMW6432 両方未設定でも例外なく shutil.which にフォールバックする
    monkeypatch.delenv("PROGRAMW6432", raising=False)
    assert smoke._resolve_vim_binary(is_windows=True) == r"C:\scoop\shims\vim.exe"

    # 非 Windows では PROGRAMFILES を見ず shutil.which("vim") を使う
    monkeypatch.setenv("PROGRAMFILES", str(prog_files))
    monkeypatch.setattr(smoke.shutil, "which", lambda _cmd: "/usr/bin/vim")
    assert smoke._resolve_vim_binary(is_windows=False) == "/usr/bin/vim"


def test_vim_smoke_failure_detail_includes_vim_path_and_verbose_fallback(tmp_path, monkeypatch):
    """-es で stderr が空の失敗時は -V1 再実行でエラー詳細を補完し、使用した vim パスも残す。"""
    dest = tmp_path / "dest"
    _write_minimal_valid_dest(dest)
    fake_vim = r"C:\fake\vim.exe"
    monkeypatch.setattr(smoke, "_resolve_vim_binary", lambda: fake_vim)

    calls: list[list[str]] = []
    real_run = smoke._run

    def fake_run(cmd, *, cwd=None, env=None, timeout=180):
        cmd_list = list(cmd)
        if cmd_list[0] == fake_vim:
            calls.append(cmd_list)
            if "-V1" in cmd_list:
                return subprocess.CompletedProcess(
                    cmd_list,
                    1,
                    "",
                    "not found in 'packpath': \"pack/*/start/*\"\n"
                    "Error detected while processing .vimrc:\n"
                    "line   38:\n"
                    "E518: Unknown option: signcolumn=yes\n",
                )
            return subprocess.CompletedProcess(cmd_list, 1, "", "")
        return real_run(cmd_list, cwd=cwd, env=env, timeout=timeout)

    monkeypatch.setattr(smoke, "_run", fake_run)

    steps = smoke.check_destination(dest, min_entries=5)
    vim_step = {s.name: s for s in steps}["vim-smoke"]
    assert vim_step.status == "failed"
    assert f"vim={fake_vim}" in vim_step.detail
    assert "E518: Unknown option: signcolumn=yes" in vim_step.detail
    assert "not found in 'packpath'" not in vim_step.detail
    assert any("-V1" in c for c in calls)
    # local 失敗時は ssh チェックを実行しない
    assert len(calls) == 2


def test_vim_smoke_failure_detail_skips_verbose_rerun_on_timeout(tmp_path, monkeypatch):
    """タイムアウト(124)時は -V1 再実行を重ねず、タイムアウト理由と vim パスを返す。"""
    dest = tmp_path / "dest"
    _write_minimal_valid_dest(dest)
    fake_vim = r"C:\fake\vim.exe"
    monkeypatch.setattr(smoke, "_resolve_vim_binary", lambda: fake_vim)

    calls: list[list[str]] = []
    real_run = smoke._run

    def fake_run(cmd, *, cwd=None, env=None, timeout=180):
        cmd_list = list(cmd)
        if cmd_list[0] == fake_vim:
            calls.append(cmd_list)
            return subprocess.CompletedProcess(cmd_list, 124, "", "timed out after 20s: ")
        return real_run(cmd_list, cwd=cwd, env=env, timeout=timeout)

    monkeypatch.setattr(smoke, "_run", fake_run)

    steps = smoke.check_destination(dest, min_entries=5)
    vim_step = {s.name: s for s in steps}["vim-smoke"]
    assert vim_step.status == "failed"
    assert f"vim={fake_vim}" in vim_step.detail
    assert "timed out after 20s" in vim_step.detail
    assert len(calls) == 1


def test_cli_check_dest_outputs_json_and_exit_code(tmp_path, capsys):
    dest = tmp_path / "dest"
    _write_minimal_valid_dest(dest)
    rc = smoke.main(["check-dest", str(dest), "--min-entries", "5"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True

    (dest / ".config" / "git" / "config").unlink()
    rc2 = smoke.main(["check-dest", str(dest), "--min-entries", "5"])
    assert rc2 == 1
    out2 = json.loads(capsys.readouterr().out)
    assert out2["ok"] is False


@needs_chezmoi
def test_run_isolated_smoke_succeeds_on_real_repository_with_zero_residual_diff(tmp_path):
    """現在のリポジトリ全体が隔離 init + 2 回 apply + 残差分 0 + 起動スモークを通ることを検証する。"""
    report = smoke.run_isolated_smoke(ROOT, work_parent=tmp_path)
    failed = [(s.name, s.detail) for s in report.steps if s.status == "failed"]
    assert report.ok, f"隔離スモーク失敗: {failed}"
    step_map = {s.name: s.status for s in report.steps}
    assert step_map["chezmoi-init"] == "passed"
    assert step_map["chezmoi-apply-1"] == "passed"
    assert step_map["residual-diff"] == "passed"
    assert step_map["chezmoi-apply-2"] == "passed"
    assert step_map["pi-json"] == "passed"


def test_strip_ansi_and_format_error_detail():
    """isolated_smoke のエラー整形が ANSI エスケープ除去後に切り詰めることを検証する。"""
    noisy = "\x1b[31;1m" * 40 + "ROOT_CAUSE_TEXT" + "\x1b[0m"
    formatted = smoke.format_error_detail(noisy, max_chars=50)
    assert "\x1b" not in formatted
    assert formatted == "ROOT_CAUSE_TEXT"

    # 除去後の本文が max_chars を超える場合は max_chars で切り詰められること
    over = "\x1b[33m" + ("X" * 80) + "\x1b[0m"
    truncated = smoke.format_error_detail(over, max_chars=50)
    assert "\x1b" not in truncated
    assert len(truncated) == 50
    assert truncated == "X" * 50


def test_run_isolated_smoke_precreates_appdata_local_on_windows(tmp_path, monkeypatch):
    """Windows では chezmoi init/apply より前に dest/AppData/Local を事前作成し、LOCALAPPDATA は書き換えない。"""
    source_root = tmp_path / "src"
    source_root.mkdir()
    work_parent = tmp_path / "work"

    observed: list[tuple[str, bool, str | None]] = []
    sentinel_localappdata = r"C:\RealUser\AppData\Local"
    monkeypatch.setenv("LOCALAPPDATA", sentinel_localappdata)
    monkeypatch.setattr(smoke.shutil, "which", lambda cmd: "chezmoi" if cmd == "chezmoi" else None)

    def fake_run(cmd, *, cwd=None, env=None, timeout=180):
        cmd_list = list(cmd)
        dest_dir = Path(cmd_list[cmd_list.index("-D") + 1])
        cfg_file = Path(cmd_list[cmd_list.index("-c") + 1])
        subcmd = cmd_list[cmd_list.index("--persistent-state") + 2]
        observed.append((subcmd, (dest_dir / "AppData" / "Local").is_dir(), (env or {}).get("LOCALAPPDATA")))
        if subcmd == "init":
            cfg_file.write_text("[data]\n", encoding="utf-8")
        elif subcmd == "apply":
            (dest_dir / "marker.txt").write_text("ok\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    def fake_check_destination(dest: Path, *, min_entries: int = 1):
        # check_destination 実行中（krun.cmd -> py -3）も dest/AppData/Local を維持すること
        assert (dest / "AppData" / "Local").is_dir()
        assert min_entries == 0
        assert (dest / "marker.txt").is_file()
        return [smoke.StepResult("mock-dest", "passed", "ok")]

    monkeypatch.setattr(smoke, "_run", fake_run)
    monkeypatch.setattr(smoke, "check_destination", fake_check_destination)

    report = smoke.run_isolated_smoke(source_root, work_parent=work_parent, keep_temp=True, min_entries=1, is_windows=True)
    try:
        assert report.ok, report.steps
        # init / apply 1 回目 / diff / apply 2 回目すべてで dest/AppData/Local が存在し、LOCALAPPDATA は親値を維持する
        assert [sub for sub, _, _ in observed] == ["init", "apply", "diff", "apply"]
        assert all(exists for _, exists, _ in observed)
        assert all(la == sentinel_localappdata for _, _, la in observed)
        # 空のまま残った AppData / AppData/Local は applied_entries に水増しされず（marker.txt の 1 件のみ）、
        # check_destination 完了後に掃除された上で entry-count が判定されること
        assert report.applied_entries == 1
        assert {s.name: s.status for s in report.steps}["entry-count"] == "passed"
        assert not (Path(report.dest) / "AppData").exists()
    finally:
        shutil.rmtree(Path(report.dest).parent, ignore_errors=True)

    # 掃除後の実エントリは 1 件なので min_entries=2 は水増しされずに失敗すること
    report_short = smoke.run_isolated_smoke(source_root, work_parent=work_parent, min_entries=2, is_windows=True)
    assert not report_short.ok
    assert {s.name: s.status for s in report_short.steps}["entry-count"] == "failed"


def test_run_isolated_smoke_preserves_non_empty_appdata_local_on_windows(tmp_path, monkeypatch):
    """Windows で AppData/Local 配下に実ファイルが展開された場合は掃除せず applied_entries にも含める。"""
    source_root = tmp_path / "src"
    source_root.mkdir()
    work_parent = tmp_path / "work"

    monkeypatch.setattr(smoke.shutil, "which", lambda cmd: "chezmoi" if cmd == "chezmoi" else None)

    def fake_run(cmd, *, cwd=None, env=None, timeout=180):
        cmd_list = list(cmd)
        dest_dir = Path(cmd_list[cmd_list.index("-D") + 1])
        cfg_file = Path(cmd_list[cmd_list.index("-c") + 1])
        subcmd = cmd_list[cmd_list.index("--persistent-state") + 2]
        if subcmd == "init":
            cfg_file.write_text("[data]\n", encoding="utf-8")
        elif subcmd == "apply":
            target = dest_dir / "AppData" / "Local" / "app.ini"
            target.write_text("ok=1\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    def fake_check_destination(dest: Path, *, min_entries: int = 1):
        assert (dest / "AppData" / "Local" / "app.ini").is_file()
        assert min_entries == 0
        return [smoke.StepResult("mock-dest", "passed", "ok")]

    monkeypatch.setattr(smoke, "_run", fake_run)
    monkeypatch.setattr(smoke, "check_destination", fake_check_destination)

    report = smoke.run_isolated_smoke(source_root, work_parent=work_parent, keep_temp=True, min_entries=1, is_windows=True)
    try:
        assert report.ok, report.steps
        # AppData, AppData/Local, AppData/Local/app.ini の 3 エントリがそのまま残る
        assert report.applied_entries == 3
        assert (Path(report.dest) / "AppData" / "Local" / "app.ini").is_file()
    finally:
        shutil.rmtree(Path(report.dest).parent, ignore_errors=True)


def test_run_isolated_smoke_handles_roaming_only_with_empty_appdata_local_on_windows(tmp_path, monkeypatch):
    """AppData/Roaming だけ展開され AppData/Local が空のときは Local 1 件のみ控除・掃除し AppData は残す。"""
    source_root = tmp_path / "src"
    source_root.mkdir()
    work_parent = tmp_path / "work"

    monkeypatch.setattr(smoke.shutil, "which", lambda cmd: "chezmoi" if cmd == "chezmoi" else None)

    def fake_run(cmd, *, cwd=None, env=None, timeout=180):
        cmd_list = list(cmd)
        dest_dir = Path(cmd_list[cmd_list.index("-D") + 1])
        cfg_file = Path(cmd_list[cmd_list.index("-c") + 1])
        subcmd = cmd_list[cmd_list.index("--persistent-state") + 2]
        if subcmd == "init":
            cfg_file.write_text("[data]\n", encoding="utf-8")
        elif subcmd == "apply":
            roaming_file = dest_dir / "AppData" / "Roaming" / "cfg.ini"
            roaming_file.parent.mkdir(parents=True, exist_ok=True)
            roaming_file.write_text("k=v\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    def fake_check_destination(dest: Path, *, min_entries: int = 1):
        assert (dest / "AppData" / "Local").is_dir()
        assert (dest / "AppData" / "Roaming" / "cfg.ini").is_file()
        assert min_entries == 0
        return [smoke.StepResult("mock-dest", "passed", "ok")]

    monkeypatch.setattr(smoke, "_run", fake_run)
    monkeypatch.setattr(smoke, "check_destination", fake_check_destination)

    report = smoke.run_isolated_smoke(source_root, work_parent=work_parent, keep_temp=True, min_entries=3, is_windows=True)
    try:
        assert report.ok, report.steps
        # AppData, AppData/Roaming, AppData/Roaming/cfg.ini の 3 件（空の AppData/Local 1 件のみ控除）
        assert report.applied_entries == 3
        assert {s.name: s.status for s in report.steps}["entry-count"] == "passed"
        assert not (Path(report.dest) / "AppData" / "Local").exists()
        assert (Path(report.dest) / "AppData" / "Roaming" / "cfg.ini").is_file()
    finally:
        shutil.rmtree(Path(report.dest).parent, ignore_errors=True)


def test_run_isolated_smoke_skips_appdata_local_on_non_windows(tmp_path, monkeypatch):
    """非 Windows では dest/AppData/Local を事前作成しない。"""
    source_root = tmp_path / "src"
    source_root.mkdir()
    work_parent = tmp_path / "work"

    observed: list[tuple[str, bool]] = []
    monkeypatch.setattr(smoke.shutil, "which", lambda cmd: "chezmoi" if cmd == "chezmoi" else None)

    def fake_run(cmd, *, cwd=None, env=None, timeout=180):
        cmd_list = list(cmd)
        dest_dir = Path(cmd_list[cmd_list.index("-D") + 1])
        cfg_file = Path(cmd_list[cmd_list.index("-c") + 1])
        subcmd = cmd_list[cmd_list.index("--persistent-state") + 2]
        observed.append((subcmd, (dest_dir / "AppData" / "Local").exists()))
        if subcmd == "init":
            cfg_file.write_text("[data]\n", encoding="utf-8")
        elif subcmd == "apply":
            (dest_dir / "marker.txt").write_text("ok\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    monkeypatch.setattr(smoke, "_run", fake_run)
    monkeypatch.setattr(smoke, "check_destination", lambda _dest, *, min_entries=1: [smoke.StepResult("mock", "passed")])

    report = smoke.run_isolated_smoke(source_root, work_parent=work_parent, min_entries=1, is_windows=False)
    assert report.ok, report.steps
    assert [sub for sub, _ in observed] == ["init", "apply", "diff", "apply"]
    assert all(not exists for _, exists in observed)


def test_check_t3_browser_apparmor_all_five_branches_and_advisory_ok(tmp_path, monkeypatch, capsys):
    """t3-browser-apparmor の全 5 分岐と warning 時も check-dest の ok=True が維持されることを検証する。"""
    dest = tmp_path / "dest"
    _write_minimal_valid_dest(dest)
    sysctl = tmp_path / "apparmor_restrict_unprivileged_userns"
    profile = tmp_path / "t3-chrome-headless-shell"

    # 1. 非 Linux -> skipped
    r_non_linux = smoke.check_t3_browser_apparmor(
        dest,
        platform_name="win32",
        sysctl_path=sysctl,
        profile_path=profile,
    )
    assert r_non_linux.name == "t3-browser-apparmor"
    assert r_non_linux.status == "skipped"

    # 2. dest/.t3 不在 -> skipped
    sysctl.write_text("1\n", encoding="utf-8")
    r_no_t3 = smoke.check_t3_browser_apparmor(
        dest,
        platform_name="linux",
        sysctl_path=sysctl,
        profile_path=profile,
    )
    assert r_no_t3.status == "skipped"

    # 3. sysctl 不在 / 値が "1" 以外 -> skipped
    (dest / ".t3").mkdir()
    missing_sysctl = tmp_path / "does-not-exist"
    r_no_sysctl = smoke.check_t3_browser_apparmor(
        dest,
        platform_name="linux",
        sysctl_path=missing_sysctl,
        profile_path=profile,
    )
    assert r_no_sysctl.status == "skipped"

    sysctl.write_text("0\n", encoding="utf-8")
    r_sysctl_zero = smoke.check_t3_browser_apparmor(
        dest,
        platform_name="linux",
        sysctl_path=sysctl,
        profile_path=profile,
    )
    assert r_sysctl_zero.status == "skipped"

    # 4. Linux + .t3 存在 + sysctl == "1" + プロファイル存在 -> passed
    sysctl.write_text("1\n", encoding="utf-8")
    profile.write_text("profile t3-chrome-headless-shell {}\n", encoding="utf-8")
    r_passed = smoke.check_t3_browser_apparmor(
        dest,
        platform_name="linux",
        sysctl_path=sysctl,
        profile_path=profile,
    )
    assert r_passed.status == "passed"

    # 5. Linux + .t3 存在 + sysctl == "1" + プロファイル不在 -> warning（絶対に failed にしない）
    profile.unlink()
    r_warn = smoke.check_t3_browser_apparmor(
        dest,
        platform_name="linux",
        sysctl_path=sysctl,
        profile_path=profile,
    )
    assert r_warn.status == "warning"
    assert "sudo t3 browser setup --base-dir ~/.t3" in r_warn.detail
    assert 'sudo "$(command -v t3)" browser setup --base-dir ~/.t3' in r_warn.detail

    # CLI check-dest 経由で warning が含まれても終了コード 0 かつ ok=True を維持する
    monkeypatch.setattr(smoke, "check_t3_browser_apparmor", lambda _dest: r_warn)
    rc = smoke.main(["check-dest", str(dest), "--min-entries", "5"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    by_name = {s["name"]: s for s in payload["steps"]}
    assert by_name["t3-browser-apparmor"]["status"] == "warning"


def test_isolated_smoke_progress_callback_and_quiet_flag(tmp_path, monkeypatch, capsys):
    """isolated_smoke は progress_cb へ 1/5..5/5 を通知し、CLI の --quiet で stderr 進捗を抑止できる。"""
    source_root = tmp_path / "src"
    source_root.mkdir()
    monkeypatch.setattr(smoke.shutil, "which", lambda cmd: "chezmoi" if cmd == "chezmoi" else None)

    def fake_run(cmd, *, cwd=None, env=None, timeout=180):
        cmd_list = list(cmd)
        dest_dir = Path(cmd_list[cmd_list.index("-D") + 1])
        cfg_file = Path(cmd_list[cmd_list.index("-c") + 1])
        subcmd = cmd_list[cmd_list.index("--persistent-state") + 2]
        if subcmd == "init":
            cfg_file.write_text("[data]\n", encoding="utf-8")
        elif subcmd == "apply":
            (dest_dir / "marker.txt").write_text("ok\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    monkeypatch.setattr(smoke, "_run", fake_run)
    monkeypatch.setattr(smoke, "check_destination", lambda _dest, *, min_entries=1: [smoke.StepResult("mock", "passed")])

    seen: list[tuple[int, int]] = []
    report = smoke.run_isolated_smoke(
        source_root,
        work_parent=tmp_path / "w1",
        min_entries=1,
        is_windows=False,
        progress_cb=lambda step, total, _msg: seen.append((step, total)),
    )
    assert report.ok
    assert seen == [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)]

    rc_loud = smoke.main(["isolate", "--source", str(source_root), "--work-dir", str(tmp_path / "w2"), "--min-entries", "1"])
    cap_loud = capsys.readouterr()
    assert rc_loud == 0
    assert json.loads(cap_loud.out)["ok"] is True
    assert "[smoke 1/5]" in cap_loud.err
    assert "[smoke 5/5]" in cap_loud.err

    rc_quiet = smoke.main(
        ["isolate", "--source", str(source_root), "--work-dir", str(tmp_path / "w3"), "--min-entries", "1", "--quiet"]
    )
    cap_quiet = capsys.readouterr()
    assert rc_quiet == 0
    assert json.loads(cap_quiet.out)["ok"] is True
    assert "[smoke" not in cap_quiet.err
