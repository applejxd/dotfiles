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
