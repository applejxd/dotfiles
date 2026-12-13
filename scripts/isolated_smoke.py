#!/usr/bin/env python3
"""3 OS（Linux / Windows / macOS）共通の隔離 chezmoi apply ＋ 起動スモーク検査。

2 つのモードを持つ:
1. 隔離スモーク（既定、`isolate`）:
   使い捨てディレクトリへ `chezmoi init --force` → `apply --exclude scripts,externals`
   → 残差分 0 件検査 → 生成済みファイルの非破壊起動スモークを実行する。
   実機の `$HOME` を一切書き換えず、`develop` → `main` 昇格ゲートや更新前プレフライトに使う。
2. 宛先検査（`check-dest`）:
   既存の展開先（実 `$HOME` や任意の隔離先）に対し、非破壊の起動スモークだけを実行する。
   `chezmoi_safe_update.py` の本番適用後ヘルスチェック・ロールバック後確認に使う。

see docs/adr/0045-stage3-smoke-promotion-and-safe-update.md
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC
    r"|[@-Z\\-_]"  # 2 バイト ESC シーケンス
    r")"
)


def strip_ansi(text: str) -> str:
    """PowerShell 等の出力に含まれる ANSI CSI / OSC エスケープシーケンスを除去する。"""
    return _ANSI_ESCAPE_RE.sub("", text)


def format_error_detail(text: str, *, max_chars: int = 400) -> str:
    """ANSI エスケープを除去してからトリミングし、本文が欠損しないように整形する。"""
    cleaned = strip_ansi(text).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars]


PI_JSON_TARGETS: tuple[str, ...] = (
    ".pi/agent/settings.json",
    ".pi/agent/mcp.json",
    ".pi/agent/compaction.json",
    ".pi/agent/extensions/pi-permission-system/config.json",
    ".pi/agent/extensions/subagent/config.json",
)


class SmokeError(RuntimeError):
    """スモーク検査の失敗。"""


@dataclass
class StepResult:
    name: str
    status: str  # "passed" | "skipped" | "warning" | "failed"
    detail: str = ""


@dataclass
class SmokeReport:
    ok: bool
    mode: str
    os_name: str
    source: str
    dest: str
    applied_entries: int = 0
    steps: list[StepResult] = field(default_factory=list)


def _run(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = 180,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(cmd),
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
        stdout = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return subprocess.CompletedProcess(list(cmd), 124, stdout, f"timed out after {timeout}s: {stderr}")
    except OSError as exc:
        return subprocess.CompletedProcess(list(cmd), 127, "", f"os error: {exc}")


def _is_mise_shim_path(binary_path: str) -> bool:
    """取得した実行ファイルパスが mise shim かどうかを判定する。"""
    p = Path(binary_path)
    parts_lower = [part.lower() for part in p.parts]
    if "mise" in parts_lower and "shims" in parts_lower:
        return True
    try:
        if p.is_symlink():
            target_name = p.resolve().name.lower()
            if target_name in {"mise", "mise.exe"}:
                return True
    except OSError:
        pass
    return False


def _resolve_chezmoi_binary() -> str | None:
    """隔離スモークで使う chezmoi 実行ファイルを解決する。

    `shutil.which("chezmoi")` が mise shim を指している場合、`HOME=dest` に差し替えた
    隔離環境では実ホームの trusted-configs が見えず `mise ERROR ... not trusted` で失敗する。
    そのため shim 検知時は元の環境のまま `mise which chezmoi` で実体バイナリへ解決する。
    """
    chezmoi = shutil.which("chezmoi")
    if not chezmoi:
        return None
    if not _is_mise_shim_path(chezmoi):
        return chezmoi
    mise_bin = shutil.which("mise")
    if not mise_bin:
        return chezmoi
    proc = _run([mise_bin, "which", "chezmoi"], timeout=15)
    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            candidate = line.strip()
            if candidate and Path(candidate).is_file():
                return candidate
    return chezmoi


def _resolve_vim_binary(*, is_windows: bool | None = None) -> str | None:
    """起動スモークで使う vim 実行ファイルを解決する。

    Windows では PowerShell プロファイル（`profile.ps1.tmpl` の `function vim`）と揃え、
    `%ProgramFiles%\\Git\\usr\\bin\\vim.exe` が存在すれば PATH 上の別物（scoop `gow` の古い
    Vim 7.4 等）より優先し、無ければ `shutil.which("vim")` にフォールバックする。
    """
    if is_windows is None:
        is_windows = os.name == "nt"
    if is_windows:
        program_files = (os.environ.get("PROGRAMFILES") or os.environ.get("PROGRAMW6432") or "").strip()
        if program_files:
            git_vim = Path(program_files) / "Git" / "usr" / "bin" / "vim.exe"
            if git_vim.is_file():
                return str(git_vim)
    return shutil.which("vim")


def _extract_vim_diagnostics(output: str) -> str:
    """`vim -V1` などの診断出力から無関係な runtimepath 探索ログを除いて要約する。"""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    filtered = [
        ln
        for ln in lines
        if not ln.startswith("not found in '")
        and not ln.startswith("Reading viminfo ")
        and not ln.startswith("Writing viminfo ")
    ]
    chosen = filtered or lines
    return " | ".join(chosen)[:240]


def _vim_failure_detail(
    label: str,
    vim_bin: str,
    proc: subprocess.CompletedProcess[str],
    vimrc: Path,
    vim_cmd: str,
    env: dict[str, str],
) -> str:
    """`vim-smoke` 失敗時に使用した vim パスとエラー詳細を組み立てる。

    `-es`（silent Ex モード）はエラー出力を抑止するため、stderr/stdout が空なら
    `-V1` 付きで再実行してエラー行を補完する。
    """
    raw = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    diag = _extract_vim_diagnostics(raw)
    if not diag and proc.returncode not in (124, 127):
        diag_proc = _run(
            [vim_bin, "-X", "-Nu", str(vimrc), "-i", "NONE", "-es", "-V1", "-c", vim_cmd, "-c", "qa!"],
            env=env,
            timeout=20,
        )
        diag_raw = (diag_proc.stderr or "").strip() or (diag_proc.stdout or "").strip()
        diag = _extract_vim_diagnostics(diag_raw)
    base = f"{label} exit {proc.returncode} (vim={vim_bin})"
    return f"{base}: {diag}" if diag else base


def _isolated_env(dest: Path) -> dict[str, str]:
    """起動スモークが実機の認証・Bitwarden・SSH・X11 状態に触れない最小環境を作る。

    Windows では `LOCALAPPDATA` を書き換えずに親環境の値を引き継ぐ。`dest\\AppData\\Local` に
    差し替えると実機の `%LOCALAPPDATA%\\Programs\\Python` や `%LOCALAPPDATA%\\Python`
    （pymanager のランタイム）が見つからなくなる恐れがあるため。
    """
    env = dict(os.environ)
    env["HOME"] = str(dest)
    env["USERPROFILE"] = str(dest)
    env["PYTHONUTF8"] = "1"
    for key in (
        "BW_SESSION",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "SSH_CONNECTION",
        "SSH_CLIENT",
        "SSH_TTY",
        "CHEZMOI",
        "CHEZMOI_ARGS",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
    ):
        env.pop(key, None)
    return env


T3_BROWSER_APPARMOR_SYSCTL = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
T3_BROWSER_APPARMOR_PROFILE = Path("/etc/apparmor.d/t3-chrome-headless-shell")


def check_t3_browser_apparmor(
    dest: Path,
    *,
    platform_name: str | None = None,
    sysctl_path: Path = T3_BROWSER_APPARMOR_SYSCTL,
    profile_path: Path = T3_BROWSER_APPARMOR_PROFILE,
) -> StepResult:
    """Ubuntu 23.10+ の AppArmor userns 制限下で T3 Code 用プロファイル漏れを非破壊検知する。

    `sudo` なしで判定でき、プロファイル不在でも `"failed"` ではなく `"warning"` を返すことで
    `safe-update` の自動ロールバックを絶対に発動させない。
    """
    plat = sys.platform if platform_name is None else platform_name
    if not plat.startswith("linux"):
        return StepResult("t3-browser-apparmor", "skipped", "Linux 以外では対象外")

    if not (dest / ".t3").exists():
        return StepResult("t3-browser-apparmor", "skipped", ".t3 が存在しません")

    try:
        sysctl_value = sysctl_path.read_text(encoding="utf-8").strip()
    except OSError:
        return StepResult("t3-browser-apparmor", "skipped", "apparmor_restrict_unprivileged_userns なし")

    if sysctl_value != "1":
        return StepResult(
            "t3-browser-apparmor",
            "skipped",
            f"apparmor_restrict_unprivileged_userns={sysctl_value or '0'}",
        )

    if profile_path.exists():
        return StepResult("t3-browser-apparmor", "passed", str(profile_path))

    return StepResult(
        "t3-browser-apparmor",
        "warning",
        (
            f"AppArmor の非特権 userns 制限が有効ですが {profile_path} が未配置のため "
            "T3 Code の html_preview / chrome-headless-shell がブロックされます。"
            "次を実行してください: sudo t3 browser setup --base-dir ~/.t3"
            '（sudo の secure_path で t3 が見つからない場合: sudo "$(command -v t3)" browser setup --base-dir ~/.t3）'
        ),
    )


def check_destination(dest: Path, *, min_entries: int = 1) -> list[StepResult]:
    """展開済みディレクトリ dest に対して非破壊の整合・起動スモークを実行する。"""
    results: list[StepResult] = []
    dest = dest.resolve()

    if not dest.is_dir():
        results.append(StepResult("dest-exists", "failed", f"ディレクトリが存在しません: {dest}"))
        return results

    # 1. 生成済み Pi JSON ファイル群の構文とルート型
    bad_json: list[str] = []
    checked_json = 0
    for rel in PI_JSON_TARGETS:
        fp = dest / rel
        if not fp.is_file():
            bad_json.append(f"{rel} (missing)")
            continue
        try:
            parsed = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            bad_json.append(f"{rel} ({exc})")
            continue
        if not isinstance(parsed, dict):
            bad_json.append(f"{rel} (root is {type(parsed).__name__}, expected object)")
            continue
        checked_json += 1

    if bad_json:
        results.append(StepResult("pi-json", "failed", "; ".join(bad_json)))
    else:
        results.append(StepResult("pi-json", "passed", f"{checked_json} files valid"))

    # 2. git 設定ファイルの構文検査と共通 hooks ディスパッチャ配置
    git_bin = shutil.which("git")
    git_cfg = dest / ".config" / "git" / "config"
    git_hooks = dest / ".config" / "git" / "hooks"
    if not git_cfg.is_file():
        results.append(StepResult("git-config", "failed", ".config/git/config が存在しません"))
    elif not (git_hooks / "pre-commit").is_file() or not (git_hooks / "commit-msg").is_file():
        results.append(StepResult("git-config", "failed", ".config/git/hooks/{pre-commit,commit-msg} が存在しません"))
    elif not git_bin:
        results.append(StepResult("git-config", "skipped", "git が PATH にありません"))
    else:
        proc = _run([git_bin, "config", "--file", str(git_cfg), "--list"], env=_isolated_env(dest), timeout=20)
        if proc.returncode != 0:
            results.append(StepResult("git-config", "failed", format_error_detail(proc.stderr, max_chars=300)))
        else:
            count = len([ln for ln in proc.stdout.splitlines() if ln.strip()])
            results.append(StepResult("git-config", "passed", f"{count} entries + global hooks"))

    # 3. Vim 起動スモーク（ローカル設定と SSH 接続時の unnamedplus 抑止の両方）
    vimrc = dest / ".vimrc"
    vim_bin = _resolve_vim_binary()
    if not vimrc.is_file():
        results.append(StepResult("vim-smoke", "failed", ".vimrc が存在しません"))
    elif not vim_bin:
        results.append(StepResult("vim-smoke", "skipped", "vim が PATH にありません"))
    else:
        env_local = _isolated_env(dest)
        # -X: ヘッドレス Linux 上でも X11 サーバへ接続しない（ハング・エラー防止）
        # -i NONE: 実ホームや展開先の viminfo を読み書きしない
        p_local = _run([vim_bin, "-X", "-Nu", str(vimrc), "-i", "NONE", "-es", "-c", "qa!"], env=env_local, timeout=20)
        if p_local.returncode != 0:
            results.append(
                StepResult(
                    "vim-smoke",
                    "failed",
                    _vim_failure_detail("local", vim_bin, p_local, vimrc, "qa!", env_local),
                )
            )
        else:
            env_ssh = dict(env_local, SSH_CONNECTION="192.0.2.1 50000 192.0.2.2 22")
            ssh_cmd = 'if &clipboard !=# "" | cquit 2 | endif'
            p_ssh = _run(
                [vim_bin, "-X", "-Nu", str(vimrc), "-i", "NONE", "-es", "-c", ssh_cmd, "-c", "qa!"],
                env=env_ssh,
                timeout=20,
            )
            if p_ssh.returncode != 0:
                results.append(
                    StepResult(
                        "vim-smoke",
                        "failed",
                        _vim_failure_detail("ssh clipboard guard", vim_bin, p_ssh, vimrc, ssh_cmd, env_ssh),
                    )
                )
            else:
                results.append(StepResult("vim-smoke", "passed", "local + SSH_CONNECTION guard ok"))

    # 4. OS 別のシェル・補助コマンド起動スモーク
    krun_bin = dest / ".local" / "bin" / "krun"
    if os.name == "nt":
        pwsh = shutil.which("pwsh")
        prof = dest / ".config" / "powershell" / "profile.ps1"
        if not prof.is_file():
            results.append(StepResult("pwsh-profile", "failed", ".config/powershell/profile.ps1 が存在しません"))
        elif not pwsh:
            results.append(StepResult("pwsh-profile", "skipped", "pwsh が PATH にありません"))
        else:
            cmd = f'. "{prof}"; Write-Output "SMOKE_PWSH_OK"'
            proc = _run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", cmd], env=_isolated_env(dest), timeout=45)
            if proc.returncode != 0 or "SMOKE_PWSH_OK" not in proc.stdout:
                detail = format_error_detail(proc.stderr.strip() or proc.stdout.strip(), max_chars=300)
                results.append(StepResult("pwsh-profile", "failed", f"exit {proc.returncode}: {detail}"))
            else:
                results.append(StepResult("pwsh-profile", "passed", "profile.ps1 loaded"))

        krun_cmd = dest / ".local" / "bin" / "krun.cmd"
        if not krun_bin.is_file() or not krun_cmd.is_file():
            results.append(StepResult("krun-cli", "failed", ".local/bin/krun または krun.cmd が存在しません"))
        else:
            proc = _run(["cmd.exe", "/c", str(krun_cmd), "--help"], env=_isolated_env(dest), timeout=15)
            if proc.returncode != 0:
                results.append(StepResult("krun-cli", "failed", f"exit {proc.returncode}: {proc.stderr.strip()[:240]}"))
            else:
                results.append(StepResult("krun-cli", "passed", "krun.cmd --help ok"))
    else:
        shellenv = dest / ".config" / "shell" / "shellenv.sh"
        zshenv = dest / ".zshenv"
        env_unix = _isolated_env(dest)

        bash_bin = shutil.which("bash")
        if not shellenv.is_file():
            results.append(StepResult("bash-shellenv", "failed", ".config/shell/shellenv.sh が存在しません"))
        elif not bash_bin:
            results.append(StepResult("bash-shellenv", "skipped", "bash が PATH にありません"))
        else:
            proc = _run(
                [bash_bin, "--norc", "--noprofile", "-c", '. "$HOME/.config/shell/shellenv.sh" && printf SMOKE_BASH_OK'],
                env=env_unix,
                timeout=20,
            )
            if proc.returncode != 0 or "SMOKE_BASH_OK" not in proc.stdout:
                results.append(StepResult("bash-shellenv", "failed", f"exit {proc.returncode}: {proc.stderr.strip()[:240]}"))
            else:
                results.append(StepResult("bash-shellenv", "passed", "shellenv.sh loaded"))

        zsh_bin = shutil.which("zsh")
        if not zshenv.is_file():
            results.append(StepResult("zsh-startup", "failed", ".zshenv が存在しません"))
        elif not zsh_bin:
            results.append(StepResult("zsh-startup", "skipped", "zsh が PATH にありません"))
        else:
            proc = _run(
                [zsh_bin, "-f", "-c", '. "$HOME/.zshenv" && . "$HOME/.config/shell/shellenv.sh" && printf SMOKE_ZSH_OK'],
                env=env_unix,
                timeout=20,
            )
            if proc.returncode != 0 or "SMOKE_ZSH_OK" not in proc.stdout:
                results.append(StepResult("zsh-startup", "failed", f"exit {proc.returncode}: {proc.stderr.strip()[:240]}"))
            else:
                results.append(StepResult("zsh-startup", "passed", ".zshenv + shellenv.sh loaded"))

        if not krun_bin.is_file():
            results.append(StepResult("krun-cli", "failed", ".local/bin/krun が存在しません"))
        else:
            proc = _run([sys.executable, str(krun_bin), "--help"], env=env_unix, timeout=15)
            if proc.returncode != 0:
                results.append(StepResult("krun-cli", "failed", f"exit {proc.returncode}: {proc.stderr.strip()[:240]}"))
            else:
                results.append(StepResult("krun-cli", "passed", "krun --help ok"))

    # 5. Ubuntu 23.10+ AppArmor での T3 Code headless browser プロファイル漏れ検知（advisory のみ）
    results.append(check_t3_browser_apparmor(dest))

    if min_entries > 0:
        # 巨大な実 $HOME でも min_entries 個に到達した時点で即打ち切る
        count = sum(1 for _ in itertools.islice(dest.rglob("*"), min_entries))
        if count < min_entries:
            results.append(StepResult("entry-count", "failed", f"展開エントリ数が少なすぎます: {count} < {min_entries}"))
        else:
            results.append(StepResult("entry-count", "passed", f">= {count} entries"))

    return results


def _count_empty_precreated_appdata_dirs(precreated_appdata_dirs: tuple[Path, ...]) -> int:
    """事前作成した (dest/AppData/Local, dest/AppData) のうち空のまま残った個数を返す。"""
    if not precreated_appdata_dirs:
        return 0
    appdata_local, appdata_root = precreated_appdata_dirs
    if not (appdata_local.is_dir() and not any(appdata_local.iterdir())):
        return 0
    if appdata_root.is_dir() and list(appdata_root.iterdir()) == [appdata_local]:
        return 2
    return 1


def run_isolated_smoke(
    source_root: Path,
    *,
    work_parent: Path | None = None,
    keep_temp: bool = False,
    min_entries: int = 50,
    is_windows: bool | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> SmokeReport:
    """source_root を隔離環境へ init + 2 回 apply + 残差分 0 検査 + 起動スモークする。

    `is_windows` は単体テスト用のプラットフォーム上書きで、`dest/AppData/Local` の事前作成と
    Unix 用 Python shim 作成の分岐を制御する（省略時は `os.name == "nt"`）。
    `progress_cb` は `(step_index, total_steps, message)` を受け取る任意コールバック。
    """
    source_root = source_root.resolve()
    chezmoi = _resolve_chezmoi_binary()
    if not chezmoi:
        raise SmokeError("chezmoi が PATH に見つかりません")

    if is_windows is None:
        is_windows = os.name == "nt"

    def _emit(step: int, message: str) -> None:
        if progress_cb is not None:
            progress_cb(step, 5, message)

    steps: list[StepResult] = []
    parent_dir = str(work_parent.resolve()) if work_parent else None
    if parent_dir:
        Path(parent_dir).mkdir(parents=True, exist_ok=True)

    tmp_ctx = tempfile.mkdtemp(prefix="chezmoi-smoke-", dir=parent_dir)
    tmp_dir = Path(tmp_ctx)
    dest = tmp_dir / "dest"
    dest.mkdir(parents=True, exist_ok=True)
    # Windows の py -3（pymanager / Python ランチャー）は USERPROFILE 配下に AppData\Local が
    # 存在しないと exit 109 で異常終了するケースがあるため、chezmoi init / apply より前に用意する。
    # LOCALAPPDATA は実機ランタイム探索を壊さないよう _isolated_env で親環境の値を維持する。
    precreated_appdata_dirs: tuple[Path, ...] = ()
    if is_windows:
        appdata_local = dest / "AppData" / "Local"
        appdata_local.mkdir(parents=True, exist_ok=True)
        precreated_appdata_dirs = (appdata_local, dest / "AppData")
    cfg = tmp_dir / "chezmoi.toml"
    state_db = tmp_dir / "chezmoistate.boltdb"

    env = _isolated_env(dest)
    base_cmd = [
        chezmoi,
        "-S",
        str(source_root),
        "--working-tree",
        str(source_root),
        "-D",
        str(dest),
        "-c",
        str(cfg),
        "--persistent-state",
        str(state_db),
    ]

    try:
        # 1. init --force（.chezmoi.toml.tmpl 描画検証を含む）
        _emit(1, "chezmoi init（設定テンプレート描画）を実行しています...")
        r_init = _run([*base_cmd, "init", "--force", "--no-tty", "--promptDefaults"], env=env, timeout=60)
        if r_init.returncode != 0 or not cfg.is_file() or not cfg.read_text(encoding="utf-8").strip():
            steps.append(
                StepResult(
                    "chezmoi-init",
                    "failed",
                    format_error_detail(r_init.stderr, max_chars=400) or "chezmoi.toml が生成されませんでした",
                )
            )
            return SmokeReport(False, "isolate", sys.platform, str(source_root), str(dest), 0, steps)
        steps.append(StepResult("chezmoi-init", "passed", "config rendered"))

        # 2. 1 回目 apply（scripts と externals を除外して純粋なテンプレート・modify 展開を検査）
        _emit(2, "chezmoi apply 1回目（テンプレート・modify 展開）を実行しています...")
        # Unix では chezmoi.toml が ~/.local/bin/chezmoi-python3 を指す場合があるため、
        # apply 後に掃除可能な形で Python 3.11+ shim を用意する。
        created_shim: Path | None = None
        if not is_windows:
            shim = dest / ".local" / "bin" / "chezmoi-python3"
            if not shim.exists():
                shim.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shim.symlink_to(sys.executable)
                except OSError:
                    shim.write_text(f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n", encoding="utf-8")
                    shim.chmod(0o755)
                created_shim = shim

        r_apply1 = _run(
            [*base_cmd, "apply", "--exclude", "scripts,externals", "--no-tty", "--force"],
            env=env,
            timeout=180,
        )
        if r_apply1.returncode != 0:
            steps.append(StepResult("chezmoi-apply-1", "failed", format_error_detail(r_apply1.stderr, max_chars=400)))
            return SmokeReport(False, "isolate", sys.platform, str(source_root), str(dest), 0, steps)
        # テスト用の最小リポ等で AppData 配下に 1 つも展開されなかった場合でも、事前作成ディレクトリが
        # applied_entries を水増ししないよう空のまま残った分だけ控除する。
        empty_precreated = _count_empty_precreated_appdata_dirs(precreated_appdata_dirs)
        applied_entries = (
            sum(1 for _ in dest.rglob("*"))
            - (1 if created_shim and created_shim.exists() else 0)
            - empty_precreated
        )
        steps.append(StepResult("chezmoi-apply-1", "passed", f"{applied_entries} entries"))

        # 3. 1 回目直後の残差分検査（modify_ の初回冪等性違反もここで検出する）
        _emit(3, "残差分 0 件チェック（冪等性検証）を実行しています...")
        r_diff1 = _run([*base_cmd, "diff", "--exclude", "scripts,externals", "--no-tty"], env=env, timeout=120)
        diff_files = [
            ln.split(" b/", 1)[0].removeprefix("diff --git a/")
            for ln in r_diff1.stdout.splitlines()
            if ln.startswith("diff --git ")
        ]
        if r_diff1.returncode != 0:
            steps.append(
                StepResult(
                    "residual-diff",
                    "failed",
                    f"diff exit {r_diff1.returncode}: {format_error_detail(r_diff1.stderr, max_chars=300)}",
                )
            )
            return SmokeReport(False, "isolate", sys.platform, str(source_root), str(dest), applied_entries, steps)
        if diff_files:
            sample = ", ".join(diff_files[:8])
            steps.append(StepResult("residual-diff", "failed", f"残差分 {len(diff_files)} 件: {sample}"))
            return SmokeReport(False, "isolate", sys.platform, str(source_root), str(dest), applied_entries, steps)
        steps.append(StepResult("residual-diff", "passed", "0 residual diffs"))

        # 4. 2 回目 apply（再実行時のエラー無し・冪等性の確認）
        _emit(4, "chezmoi apply 2回目（再適用検証）を実行しています...")
        r_apply2 = _run(
            [*base_cmd, "apply", "--exclude", "scripts,externals", "--no-tty", "--force"],
            env=env,
            timeout=180,
        )
        if r_apply2.returncode != 0:
            steps.append(StepResult("chezmoi-apply-2", "failed", format_error_detail(r_apply2.stderr, max_chars=400)))
            return SmokeReport(False, "isolate", sys.platform, str(source_root), str(dest), applied_entries, steps)
        steps.append(StepResult("chezmoi-apply-2", "passed", "idempotent"))

        # 5. 展開物への起動スモーク（テスト用の最小リポで min_entries を水増ししないよう仮 shim は掃除する。
        #    一方、Windows の dest/AppData/Local は check_destination 内の krun.cmd -> py -3 実行時にも
        #    必要なため実行中は残し、entry-count だけは check_destination 後に空ディレクトリを掃除してから
        #    判定することで、py -3 の安定性と min_entries の正確さを両立する）
        _emit(5, "起動スモーク検査（Pi JSON / git / vim / shell / krun）を実行しています...")
        if created_shim is not None and created_shim.exists():
            created_shim.unlink(missing_ok=True)
        dest_steps = check_destination(dest, min_entries=0)
        for pre_dir in precreated_appdata_dirs:
            if pre_dir.is_dir() and not any(pre_dir.iterdir()):
                pre_dir.rmdir()
        if min_entries > 0:
            count = sum(1 for _ in itertools.islice(dest.rglob("*"), min_entries))
            if count < min_entries:
                dest_steps.append(
                    StepResult("entry-count", "failed", f"展開エントリ数が少なすぎます: {count} < {min_entries}")
                )
            else:
                dest_steps.append(StepResult("entry-count", "passed", f">= {count} entries"))
        steps.extend(dest_steps)
        ok = all(s.status != "failed" for s in steps)
        return SmokeReport(ok, "isolate", sys.platform, str(source_root), str(dest), applied_entries, steps)
    finally:
        if not keep_temp:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="隔離 chezmoi apply ＋ 起動スモーク検査")
    sub = parser.add_subparsers(dest="cmd")

    p_iso = sub.add_parser("isolate", help="使い捨てディレクトリへ init/apply/diff + 起動スモークを実行する（既定）")
    p_iso.add_argument("--source", type=Path, default=ROOT, help="chezmoi リポジトリのルート")
    p_iso.add_argument("--work-dir", type=Path, default=None, help="一時ディレクトリの親パス")
    p_iso.add_argument("--min-entries", type=int, default=50, help="最低展開エントリ数")
    p_iso.add_argument("--keep-temp", action="store_true", help="デバッグ用に一時ディレクトリを残す")
    p_iso.add_argument("-q", "--quiet", action="store_true", help="標準エラーへの日本語進捗出力を抑止する")

    p_dest = sub.add_parser("check-dest", help="既存の展開先に対して非破壊の起動スモークだけを実行する")
    p_dest.add_argument("dest", type=Path, help="検査対象のホームディレクトリ")
    p_dest.add_argument("--min-entries", type=int, default=1, help="最低エントリ数")
    p_dest.add_argument("-q", "--quiet", action="store_true", help="標準エラーへの日本語進捗出力を抑止する")

    parsed = parser.parse_args(argv)
    quiet = bool(getattr(parsed, "quiet", False))

    def _emit_stderr(line: str) -> None:
        if quiet:
            return
        with contextlib.suppress(OSError, ValueError):
            print(line, file=sys.stderr, flush=True)

    try:
        if parsed.cmd == "check-dest":
            dest = parsed.dest.resolve()
            _emit_stderr(f"[smoke 1/1] 展開先ヘルスチェックを実行しています ({dest})...")
            steps = check_destination(dest, min_entries=parsed.min_entries)
            ok = all(s.status != "failed" for s in steps)
            report = SmokeReport(ok, "check-dest", sys.platform, "", str(dest), 0, steps)
            status_text = "合格" if ok else "不合格"
            _emit_stderr(f"[smoke 1/1] 展開先ヘルスチェック{status_text}")
        else:
            src = getattr(parsed, "source", ROOT)
            work_dir = getattr(parsed, "work_dir", None)
            min_entries = getattr(parsed, "min_entries", 50)
            keep_temp = getattr(parsed, "keep_temp", False)

            def _smoke_progress(step: int, total: int, message: str) -> None:
                _emit_stderr(f"[smoke {step}/{total}] {message}")

            report = run_isolated_smoke(
                src,
                work_parent=work_dir,
                keep_temp=keep_temp,
                min_entries=min_entries,
                progress_cb=_smoke_progress,
            )
            status_text = "合格" if report.ok else "不合格"
            _emit_stderr(f"[smoke 完了] 隔離スモーク{status_text} ({report.applied_entries} entries)")
    except SmokeError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
