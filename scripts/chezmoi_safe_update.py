#!/usr/bin/env python3
"""隔離プレフライト ＋ 自動ファイル切り戻し ＋ 副作用明示を備えた chezmoi 安全更新 CLI。

不変条件:
1. 実機 `$HOME` へ触れる前に、必ず target SHA（および未検証の切り戻し候補 SHA）を一時 worktree ＋
   隔離環境でプレフライト検証する。テンプレート破損・modify エラー・JSON/シェル/Vim 破損は
   実機を 1 バイトも変えずに阻止する。
2. 本番適用とロールバック適用は、一時 worktree ではなく **恒久の本体 `source` ディレクトリ自身** を
   `-S <repo>`（`--working-tree <repo>`）として実行する。これにより `.chezmoi.sourceDir` や
   `.chezmoi.workingTree` を埋め込むテンプレート（`ccd`・`chezmoi.toml` hooks・`run_once_` ハッシュ）に
   使い捨てパスが焼き込まれる事故（P0）を構造的に防ぐ。
3. 本番適用（タイムアウト例外含む）または実機スモークが失敗した場合は、source を直前の正常 SHA へ
   安全に戻した上で、退避しておいた既存 `chezmoi.toml`（あれば）と本体 `source` から
   `--exclude scripts,externals` で管理ファイルを自動復元する。
4. `run_` / `run_once_` / `run_onchange_` が走る適用で失敗した場合は、ファイル復元に加えて
   「外部副作用（パッケージ・レジストリ・OS 設定・scriptState）は自動では戻らない」旨と
   該当スクリプト一覧を明示警告する。
5. 本番 `chezmoi init` 実行前に既存の `chezmoi.toml` が存在する場合は、`state_dir/last_chezmoi.toml.bak`
   へ原子的にバックアップを退避する。旧世代へのロールバック時や `init` 失敗時は退避バックアップから
   `chezmoi.toml` を復元し、手動設定の `[data]` が消失しないよう二重に保護する。

see docs/adr/0045-stage3-smoke-promotion-and-safe-update.md
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Collection, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import clean_stale_source  # noqa: E402
import isolated_smoke  # noqa: E402

ROOT = SCRIPT_DIR.parent
DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "dotfiles-safe-update"
CHEZMOI_CONFIG_BACKUP_NAME = "last_chezmoi.toml.bak"
_APPLY_MAIN_ORIGIN_URLS = frozenset(
    url + suffix
    for url in (
        "https://github.com/applejxd/dotfiles",
        "git@github.com:applejxd/dotfiles",
        "ssh://git@github.com/applejxd/dotfiles",
    )
    for suffix in ("", ".git")
)
_ERROR_DETAIL_MAX_CHARS = 600
DEFAULT_HEARTBEAT_SECONDS = 15.0
DEFAULT_SUDO_KEEPALIVE_SECONDS = 45.0

_SUDO_CMD_RE = re.compile(r"(?:^|[;&|(\s])sudo(?:\s|$)")
_SUDO_KEEPALIVE_RE = re.compile(r"\bstart_sudo_keepalive\b")
_SUDO_PROBE_RE = re.compile(r"\b(?:command\s+-v|which|type)\s+sudo\b")
_ECHO_OR_PRINTF_RE = re.compile(r"^(?:echo|printf)\b")

# Linux の apt / debconf / needrestart / ucf が対話画面（サービス再起動確認 TUI 等）で
# 停止したり、実行中のサービスを意図せず再起動したりしないための既定環境変数。
NONINTERACTIVE_ENV_DEFAULTS: dict[str, str] = {
    "DEBIAN_FRONTEND": "noninteractive",
    "NEEDRESTART_SUSPEND": "1",
    "NEEDRESTART_MODE": "l",
    "UCF_FORCE_CONFFOLD": "1",
}


class _ProgressReporter:
    """`stdout` の JSON 出力契約を壊さずに `stderr` へ日本語の N/M 進捗を逐次出力する。"""

    def __init__(self, *, enabled: bool = True, prefix: str = "safe-update") -> None:
        self.enabled = enabled
        self.prefix = prefix
        self._lock = threading.Lock()

    def _write(self, line: str) -> None:
        if not self.enabled:
            return
        with self._lock, contextlib.suppress(OSError, ValueError):
            print(line, file=sys.stderr, flush=True)

    def step(self, current: int, total: int, message: str, *, prefix: str | None = None) -> None:
        tag = self.prefix if prefix is None else prefix
        self._write(f"[{tag} {current}/{total}] {message}")

    def note(self, message: str, *, prefix: str | None = None) -> None:
        tag = self.prefix if prefix is None else prefix
        self._write(f"[{tag}] {message}")

    def detail(self, message: str) -> None:
        self._write(f"  {message}")

    def sub_callback(self, sub_prefix: str) -> Callable[[int, int, str], None]:
        def _cb(step: int, total: int, message: str) -> None:
            self._write(f"  [{sub_prefix} {step}/{total}] {message}")

        return _cb


def _noninteractive_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """子プロセスへ非対話 apt / needrestart 抑止の既定環境変数を注入する（既存指定は尊重）。"""
    env = dict(os.environ if base_env is None else base_env)
    for key, val in NONINTERACTIVE_ENV_DEFAULTS.items():
        env.setdefault(key, val)
    return env


def _fmt_elapsed(seconds: float) -> str:
    return f"{seconds:.1f}s"


def _strip_ansi(text: str) -> str:
    """PowerShell 等の出力に含まれる ANSI CSI / OSC エスケープシーケンスを除去する。"""
    return isolated_smoke.strip_ansi(text)


def _format_error_detail(text: str, *, max_chars: int = _ERROR_DETAIL_MAX_CHARS) -> str:
    """失敗理由の切り詰め前に ANSI エスケープを除去し、本文が欠損しないように整形する。"""
    return isolated_smoke.format_error_detail(text, max_chars=max_chars)


class SafeUpdateError(RuntimeError):
    """安全更新 CLI のエラー。"""


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _run(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = 900,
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


_ORIG_RUN = _run


def _run_streaming(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int | None = 900,
    progress: _ProgressReporter | None = None,
    stream_prefix: str = "apply",
    heartbeat_sec: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """外部コマンドの出力をリアルタイムに `stderr` へ流しつつ実行する。

    - `progress` が無効、または単体テストで `_run` が差し替えられている場合は `_run` へ委譲し、
      既存のモック試験との互換性を完全に保つ。
    - 出力が一定時間途切れた場合は経過時間付きハートビートを出して無言待機を防ぐ。
    """
    if _run is not _ORIG_RUN or progress is None or not progress.enabled:
        return _run(cmd, cwd=cwd, env=env, timeout=timeout)

    hb = DEFAULT_HEARTBEAT_SECONDS if heartbeat_sec is None else heartbeat_sec
    cmd_list = list(cmd)
    try:
        proc = subprocess.Popen(
            cmd_list,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(cmd_list, 127, "", f"os error: {exc}")

    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    activity_lock = threading.Lock()
    started = time.monotonic()
    last_activity = [started]

    def _pump(pipe: Any, sink: list[str]) -> None:
        if pipe is None:
            return
        try:
            for line in pipe:
                sink.append(line)
                cleaned = line.rstrip("\r\n")
                if cleaned:
                    with activity_lock:
                        last_activity[0] = time.monotonic()
                    progress.detail(f"[{stream_prefix}] {cleaned}")
        except OSError:
            pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, stdout_chunks), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, stderr_chunks), daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    poll_slice = min(0.5, hb / 2) if hb > 0 else 0.5
    poll_slice = max(0.05, poll_slice)
    try:
        while True:
            try:
                proc.wait(timeout=poll_slice)
                break
            except subprocess.TimeoutExpired:
                now = time.monotonic()
                elapsed = now - started
                if timeout is not None and elapsed >= timeout:
                    timed_out = True
                    with contextlib.suppress(OSError):
                        proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        with contextlib.suppress(OSError):
                            proc.kill()
                        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                            proc.wait(timeout=5)
                    break
                if hb > 0:
                    emit_hb = False
                    with activity_lock:
                        if now - last_activity[0] >= hb:
                            last_activity[0] = now
                            emit_hb = True
                    if emit_hb:
                        progress.detail(f"[{stream_prefix}] 実行中... (経過 {int(elapsed)}s)")
    finally:
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(timeout=5)
        join_deadline = time.monotonic() + 2.0
        for thread in (t_out, t_err):
            remaining = max(0.0, join_deadline - time.monotonic())
            thread.join(timeout=remaining)
        # 孫プロセスがパイプを開いたまま残ってリーダースレッドが read でブロック中のとき、
        # CPython の BufferedReader.close() は内部ロック待ちで永久ハングするため、
        # 終了済みのスレッドのパイプだけを閉じる（生存中スレッドは daemon に委ねる）。
        for thread, pipe in ((t_out, proc.stdout), (t_err, proc.stderr)):
            if pipe is not None and not thread.is_alive():
                with contextlib.suppress(OSError):
                    pipe.close()

    out_text = "".join(stdout_chunks)
    err_text = "".join(stderr_chunks)
    if timed_out:
        return subprocess.CompletedProcess(cmd_list, 124, out_text, f"timed out after {timeout}s: {err_text}")
    rc = proc.returncode if proc.returncode is not None else 1
    return subprocess.CompletedProcess(cmd_list, rc, out_text, err_text)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd=repo, timeout=120)
    if check and proc.returncode != 0:
        raise SafeUpdateError(f"git {' '.join(args)} が失敗しました: {_strip_ansi(proc.stderr).strip()}")
    return proc


@contextlib.contextmanager
def _exclusive_lock(state_dir: Path) -> Iterator[None]:
    """同一端末での多重 update / rollback を防ぐ OS レベル排他ロック。"""
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "update.lock"
    fh = lock_path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            if fh.tell() == 0 and lock_path.stat().st_size == 0:
                fh.write(b"\0")
                fh.flush()
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise SafeUpdateError(f"別の safe-update が実行中です: {lock_path}") from exc
            try:
                yield
            finally:
                fh.seek(0)
                with contextlib.suppress(OSError):
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise SafeUpdateError(f"別の safe-update が実行中です: {lock_path}") from exc
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def load_state(state_dir: Path) -> dict[str, object]:
    path = state_dir / "state.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state_dir: Path, state: dict[str, object]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "state.json"
    fd, tmp_name = tempfile.mkstemp(prefix="state-", suffix=".tmp", dir=str(state_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


def _atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """一時ファイル + `os.replace` でバイト列を原子的に書き込む。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{path.name}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


def _is_valid_toml_bytes(data: bytes) -> bool:
    """バイト列が構文正当な UTF-8 TOML かを検証する。"""
    try:
        tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    return True


def _resolve_chezmoi_config_path(
    chezmoi: str,
    repo_root: Path,
    dest_dir: Path,
    config_file: Path | None,
) -> Path | None:
    """本番実行対象となる `chezmoi.toml` の実パスを特定する。"""
    if config_file is not None:
        return config_file
    proc = _run(
        [
            chezmoi,
            "-S",
            str(repo_root),
            "--working-tree",
            str(repo_root),
            "-D",
            str(dest_dir),
            "execute-template",
            "{{ .chezmoi.configFile }}",
        ],
        timeout=30,
    )
    if proc.returncode == 0:
        resolved = proc.stdout.strip()
        if resolved:
            return Path(resolved)
    xdg_cfg = os.environ.get("XDG_CONFIG_HOME")
    if xdg_cfg:
        return Path(xdg_cfg) / "chezmoi" / "chezmoi.toml"
    return dest_dir / ".config" / "chezmoi" / "chezmoi.toml"


def backup_chezmoi_config(config_path: Path | None, state_dir: Path) -> Path | None:
    """既存の `chezmoi.toml` が存在すれば `state_dir/last_chezmoi.toml.bak` へ原子的に退避する。

    読み書きで `OSError` が発生した場合は警告を標準エラーへ出して `None` を返す。
    """
    if config_path is None or not config_path.is_file():
        return None
    backup_path = state_dir / CHEZMOI_CONFIG_BACKUP_NAME
    try:
        _atomic_write_bytes(backup_path, config_path.read_bytes())
    except OSError as exc:
        print(f"warning: chezmoi.toml の退避に失敗しました ({config_path}): {exc}", file=sys.stderr)
        return None
    return backup_path


def restore_chezmoi_config(backup_path: Path | None, config_path: Path | None) -> bool:
    """退避済み `last_chezmoi.toml.bak` が構文正当な TOML なら `config_path` へ原子的に復元する。

    `OSError` 発生時や退避ファイルが破損している場合は例外を投げずに `False` を返す
    （ロールバック本体の中断や壊れた設定での上書きを防ぐ）。
    """
    if backup_path is None or config_path is None or not backup_path.is_file():
        return False
    try:
        data = backup_path.read_bytes()
    except OSError as exc:
        print(f"warning: 退避済み chezmoi.toml の読込に失敗しました ({backup_path}): {exc}", file=sys.stderr)
        return False
    if not _is_valid_toml_bytes(data):
        print(f"warning: 退避済み chezmoi.toml が不正な TOML のため復元をスキップします ({backup_path})", file=sys.stderr)
        return False
    # シンボリックリンクだった場合はリンク先の通常ファイルを保って上書きし、既存パーミッションも維持する
    target_path = config_path.resolve() if config_path.is_symlink() else config_path
    orig_mode: int | None = None
    with contextlib.suppress(OSError):
        orig_mode = target_path.stat().st_mode & 0o777
    try:
        _atomic_write_bytes(target_path, data, mode=orig_mode)
    except OSError as exc:
        print(f"warning: chezmoi.toml の復元に失敗しました ({target_path}): {exc}", file=sys.stderr)
        return False
    return True


@contextlib.contextmanager
def _detached_worktree(repo: Path, commit_sha: str, work_parent: Path) -> Iterator[Path]:
    """プレフライト専用の一時 detached worktree を作って後始末する。本番 apply には使わない。"""
    work_parent.mkdir(parents=True, exist_ok=True)
    wt_dir = Path(tempfile.mkdtemp(prefix="safe-update-wt-", dir=str(work_parent)))
    wt_dir.rmdir()
    _git(repo, "worktree", "add", "--detach", str(wt_dir), commit_sha)
    try:
        yield wt_dir
    finally:
        _git(repo, "worktree", "remove", "--force", str(wt_dir), check=False)
        shutil.rmtree(wt_dir, ignore_errors=True)


def _checkout_repo_at(repo: Path, sha: str, *, branch: str = "") -> None:
    """クリーン確認済みの source 本体を、`git reset --hard` を使わずに指定 SHA へ切り替える。"""
    if branch:
        _git(repo, "checkout", "-B", branch, sha)
    else:
        _git(repo, "checkout", "--detach", sha)


def _chezmoi_base_cmd(
    chezmoi: str,
    repo_root: Path,
    dest_dir: Path,
    config_file: Path | None,
    state_db: Path | None,
) -> list[str]:
    cmd = [chezmoi, "-S", str(repo_root), "--working-tree", str(repo_root), "-D", str(dest_dir)]
    if config_file is not None:
        cmd.extend(["-c", str(config_file)])
    if state_db is not None:
        cmd.extend(["--persistent-state", str(state_db)])
    return cmd


def _clean_stale_source_best_effort(repo_root: Path) -> None:
    """古い chezmoi.toml (hook 未設定) のホストでも inconsistent state を防ぐため事前に残骸を掃除する。"""
    with contextlib.suppress(Exception), contextlib.redirect_stdout(sys.stderr):
        clean_stale_source.clean(repo_root, False)


class _ScriptPlan(NamedTuple):
    """今回の apply で走る chezmoi スクリプトの内訳。"""

    pending: list[str]
    """`run_once_` / `run_onchange_` のうち今回実行される（=本当に未実行の）もの。表示・記録の対象。"""
    always: list[str]
    """`run_`（once / onchange 無し）で毎 apply 走るもの。常に `status` へ `R` で出るため表示から除く。"""
    ok: bool
    """`chezmoi status` の取得に成功したか。"""

    @property
    def will_run(self) -> list[str]:
        """今回の apply で実際に走る全スクリプト（sudo 判定・副作用警告はこちらを使う）。"""
        return [*self.pending, *self.always]


# chezmoi のスクリプト命名規則: `run_[once_|onchange_][before_|after_]<名前>[.tmpl]`
_SOURCE_SCRIPT_RE = re.compile(r"^run_(?:(once|onchange)_)?(?:(?:before|after)_)?(.+?)(?:\.tmpl)?$")


def _source_script_conditions(repo_root: Path) -> dict[str, str]:
    """source の `.chezmoiscripts/` のファイル名から `{ターゲットパス: always|once|onchange}` を作る。

    表示を整えるための分類なので、外部コマンドは呼ばない（本番 apply 前の時間と自動切り戻しの余裕を使わない）。
    対応が取れないスクリプトは、呼び出し側が未実行として扱う（安全側）。
    """
    marker = repo_root / ".chezmoiroot"
    try:
        source = repo_root / marker.read_text(encoding="utf-8").strip() if marker.is_file() else repo_root
        paths = [p for p in (source / ".chezmoiscripts").rglob("run_*") if p.is_file()]
    except OSError:
        return {}
    conditions: dict[str, str] = {}
    for path in paths:
        match = _SOURCE_SCRIPT_RE.match(path.name)
        # `literal_` / `.literal` は属性の解釈が変わり対応が一意に決まらないので扱わない（未実行扱い）
        if match and "literal_" not in path.name and ".literal" not in path.name:
            target = path.parent.relative_to(source) / match.group(2)
            conditions[target.as_posix()] = match.group(1) or "always"
    return conditions


def _detect_pending_scripts(
    chezmoi: str,
    repo_root: Path,
    dest_dir: Path,
    config_file: Path | None,
    state_db: Path | None,
) -> _ScriptPlan:
    """`chezmoi status --include scripts` の `R` エントリを「未実行」と「毎回実行」に分けて返す。

    毎回実行（`once_` / `onchange_` の無い `run_`）は実行履歴を持たず常に `R` になるため、未実行とは区別する。
    """
    _clean_stale_source_best_effort(repo_root)
    cmd = [
        *_chezmoi_base_cmd(chezmoi, repo_root, dest_dir, config_file, state_db),
        "status",
        "--include",
        "scripts",
        "--no-tty",
    ]
    proc = _run(cmd, timeout=90)
    if proc.returncode != 0:
        return _ScriptPlan([], [], False)
    scripts: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) >= 4 and "R" in line[:2]:
            scripts.append(line[3:].strip())
    conditions = _source_script_conditions(repo_root)
    pending = [sc for sc in scripts if conditions.get(sc) != "always"]
    always = [sc for sc in scripts if conditions.get(sc) == "always"]
    return _ScriptPlan(pending, always, True)


def _script_uses_sudo(script_body: str) -> bool:
    """展開済みスクリプト本文に実コマンドとしての `sudo` / `start_sudo_keepalive` が含まれるか判定する。

    コメント行・先頭 `echo`/`printf` の案内行・`command -v sudo` 等の存在確認行は除外する
    簡易ヒューリスティック。
    """
    for raw_line in script_body.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or _ECHO_OR_PRINTF_RE.match(line):
            continue
        if _SUDO_KEEPALIVE_RE.search(line):
            return True
        if _SUDO_CMD_RE.search(line) and not _SUDO_PROBE_RE.search(line):
            return True
    return False


def _detect_sudo_scripts(
    chezmoi: str,
    repo_root: Path,
    dest_dir: Path,
    config_file: Path | None,
    state_db: Path | None,
    scripts: Sequence[str],
    *,
    progress: _ProgressReporter | None = None,
) -> list[str]:
    """今回の apply で走る全スクリプト（未実行・毎回実行の両方）のうち `sudo` を使用するものを展開結果 (`chezmoi cat`) から抽出する。

    `chezmoi cat` が失敗した場合は、対話パスワード待ちへハートビートが割り込む事故を防ぐため
    安全側で `sudo` 候補へ含め、進捗へ注意を出す。
    """
    if os.name == "nt" or not scripts:
        return []
    base = _chezmoi_base_cmd(chezmoi, repo_root, dest_dir, config_file, state_db)
    sudo_scripts: list[str] = []
    for rel in scripts:
        proc = _run([*base, "cat", str(dest_dir / rel)], timeout=15)
        if proc.returncode != 0:
            if progress is not None:
                progress.detail(f"warning: {Path(rel).name} の sudo 判定に失敗 (exit {proc.returncode}) — 安全側で事前認証対象に含めます")
            sudo_scripts.append(rel)
        elif _script_uses_sudo(proc.stdout):
            sudo_scripts.append(rel)
    return sudo_scripts


def _has_interactive_tty() -> bool:
    """現在のプロセスが人間と対話できる端末（TTY）に接続されているか判定する。"""
    for stream in (sys.stdin, sys.stderr):
        try:
            if stream is not None and stream.isatty():
                return True
        except (OSError, ValueError):
            continue
    return False


def _run_interactive_sudo_v(sudo_bin: str) -> int:
    """対話端末で `sudo -v` を実行する（`stdout` の JSON 汚染を防ぐため `stdout` は `stderr` へ流す）。"""
    proc = subprocess.run([sudo_bin, "-v"], stdout=sys.stderr, check=False)
    return int(proc.returncode)


def _preauth_sudo_if_needed(
    *,
    sudo_scripts: Sequence[str],
    progress: _ProgressReporter,
    total_steps: int,
) -> tuple[bool, str | None, str]:
    """対話実行かつ `sudo` を使う予定スクリプトがある場合、本番適用＋ハートビート開始前に認証を済ませる。

    戻り値: `(ok, keepalive_sudo_bin, reason)`
    """
    if os.name == "nt" or not sudo_scripts:
        return True, None, "not_needed"
    sudo_bin = shutil.which("sudo")
    if not sudo_bin or not _has_interactive_tty():
        return True, None, "non_interactive_or_no_sudo"

    # すでに認証キャッシュが有効（または NOPASSWD）ならパスワードを尋ねず keepalive のみ有効化する
    check = _run([sudo_bin, "-n", "true"], timeout=10)
    if check.returncode == 0:
        return True, sudo_bin, "already_authenticated"

    names = ", ".join(Path(s).name for s in sudo_scripts)
    progress.step(
        4,
        total_steps,
        f"sudo 認証が必要なスクリプトがあります ({names})。",
    )
    progress.detail("先に sudo パスワードを入力してください（入力完了後に本番適用を開始します）:")
    try:
        rc = _run_interactive_sudo_v(sudo_bin)
    except KeyboardInterrupt:
        progress.note("sudo 認証がキャンセルされました。実機は未変更のまま終了します。")
        return False, None, "sudo authentication cancelled by user (KeyboardInterrupt)"
    except OSError as exc:
        return False, None, f"sudo -v failed to start: {exc}"

    if rc != 0:
        progress.note(f"sudo 認証に失敗しました (exit {rc})。実機は未変更のまま終了します。")
        return False, None, f"sudo authentication failed (exit {rc})"

    progress.detail("sudo 認証が完了しました。")
    return True, sudo_bin, "ok"


@contextlib.contextmanager
def _sudo_keepalive(
    sudo_bin: str | None,
    *,
    interval_sec: float = DEFAULT_SUDO_KEEPALIVE_SECONDS,
) -> Iterator[None]:
    """事前認証済み `sudo` キャッシュを長時間 apply 中に切らさないためのバックグラウンド延長。"""
    if not sudo_bin:
        yield
        return
    stop_event = threading.Event()

    def _keeper() -> None:
        consecutive_transient_errors = 0
        while not stop_event.wait(interval_sec):
            proc = _run([sudo_bin, "-n", "true"], timeout=10)
            if proc.returncode == 0:
                consecutive_transient_errors = 0
                continue
            if proc.returncode == 1:
                return
            consecutive_transient_errors += 1
            if consecutive_transient_errors >= 3:
                return

    thread = threading.Thread(target=_keeper, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop_event.set()
        thread.join(timeout=2.0)


def _apply_from_real_repo(
    *,
    chezmoi: str,
    repo: Path,
    dest_dir: Path,
    config_file: Path | None,
    state_db: Path | None,
    run_init: bool,
    exclude_scripts: bool,
    apply_timeout: int | None,
    progress: _ProgressReporter | None = None,
) -> tuple[bool, str]:
    """恒久の本体 `repo` から `dest_dir` へ chezmoi init / apply を実行する（一時パスを焼き込まない）。"""
    _clean_stale_source_best_effort(repo)
    base = _chezmoi_base_cmd(chezmoi, repo, dest_dir, config_file, state_db)
    run_env = _noninteractive_env()
    if run_init:
        if progress is not None:
            progress.detail("chezmoi init --force を実行しています...")
        r_init = _run_streaming(
            [*base, "init", "--force", "--no-tty", "--promptDefaults"],
            env=run_env,
            timeout=120,
            progress=progress,
            stream_prefix="init",
        )
        if r_init.returncode != 0:
            detail = _format_error_detail(r_init.stderr or r_init.stdout)
            return False, f"chezmoi init failed (exit {r_init.returncode}): {detail}"
    apply_cmd = [*base, "apply", "--no-tty", "--force"]
    if exclude_scripts:
        apply_cmd.extend(["--exclude", "scripts,externals"])
    if progress is not None:
        mode_note = "（scripts 除外）" if exclude_scripts else ""
        progress.detail(f"chezmoi apply を実行しています{mode_note}...")
    r_apply = _run_streaming(
        apply_cmd,
        env=run_env,
        timeout=apply_timeout,
        progress=progress,
        stream_prefix="apply",
    )
    if r_apply.returncode != 0:
        detail = _format_error_detail(r_apply.stderr or r_apply.stdout)
        return False, f"chezmoi apply failed (exit {r_apply.returncode}): {detail}"
    return True, "ok"


def _preflight_commit(
    repo: Path,
    sha: str,
    work_parent: Path,
    *,
    min_entries: int,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> isolated_smoke.SmokeReport:
    with _detached_worktree(repo, sha, work_parent) as wt:
        return isolated_smoke.run_isolated_smoke(
            wt,
            work_parent=work_parent,
            min_entries=min_entries,
            progress_cb=progress_cb,
        )


def _cmd_status(args: argparse.Namespace) -> int:
    repo = args.source.resolve()
    state_dir = args.state_dir.resolve()
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    branch = _git(repo, "branch", "--show-current").stdout.strip()
    dirty = bool(_git(repo, "status", "--porcelain").stdout.strip())
    st = load_state(state_dir)
    out = {
        "source": str(repo),
        "branch": branch,
        "head_sha": head,
        "dirty": dirty,
        "state_dir": str(state_dir),
        "last_good_sha": st.get("last_good_sha"),
        "last_good_at": st.get("last_good_at"),
        "last_chezmoi_config_backup": st.get("last_chezmoi_config_backup"),
        "last_attempt": st.get("last_attempt"),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


@contextlib.contextmanager
def _apply_main_git_environment() -> Iterator[None]:
    # 掃除・chezmoi hook を含む間接的な Git 起動にも同じ環境を継承させる。
    saved = {key: os.environ.pop(key) for key in tuple(os.environ) if key.startswith("GIT_")}
    os.environ["GIT_NO_REPLACE_OBJECTS"] = "1"
    try:
        yield
    finally:
        os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
        os.environ.update(saved)


def _require_main_checkout(repo: Path, expected_source: Path, allowed_origin_urls: Collection[str]) -> None:
    if repo.resolve() != expected_source.resolve():
        raise SafeUpdateError("apply-main は既定の本体 checkout でのみ実行できます。")
    if not (repo / ".git").is_dir():
        raise SafeUpdateError("apply-main は本体の Git チェックアウト専用です（linked worktree 不可）。")
    git_dir = _git(repo, "rev-parse", "--git-dir").stdout.strip()
    common_dir = _git(repo, "rev-parse", "--git-common-dir").stdout.strip()
    if (repo / git_dir).resolve() != (repo / common_dir).resolve():
        raise SafeUpdateError("apply-main は linked worktree では実行できません。")
    head = _git(repo, "symbolic-ref", "--quiet", "HEAD", check=False)
    if head.returncode != 0 or head.stdout.strip() != "refs/heads/main":
        raise SafeUpdateError("apply-main は現在のブランチが main のときだけ実行できます。")

    origin = _git(repo, "remote", "get-url", "origin", check=False)
    if origin.returncode != 0 or origin.stdout.strip() not in allowed_origin_urls:
        raise SafeUpdateError("apply-main は信頼済みの applejxd/dotfiles を origin にしている場合だけ実行できます。")


def _cmd_apply_main(
    args: argparse.Namespace,
    *,
    expected_home: Path | None = None,
    expected_source: Path | None = None,
    allowed_origin_urls: Collection[str] = _APPLY_MAIN_ORIGIN_URLS,
) -> int:
    home = Path.home().resolve()
    if expected_home is None:
        if os.name == "posix":
            import pwd

            try:
                expected_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
            except KeyError as exc:
                raise SafeUpdateError("apply-main の実ユーザーのホームを特定できません。") from exc
        else:
            expected_home = home
    if home != expected_home.resolve():
        raise SafeUpdateError("apply-main のホームが実ユーザーのホームと一致しません。")

    repo = ROOT.resolve()
    source = expected_source if expected_source is not None else home / ".local" / "share" / "chezmoi"
    args.source = repo
    args.dest = home
    args.state_dir = DEFAULT_STATE_DIR

    def verify_main() -> None:
        _require_main_checkout(repo, source, allowed_origin_urls)

    with _apply_main_git_environment():
        verify_main()
        return _cmd_update(args, verify_main=verify_main)


def _cmd_update(args: argparse.Namespace, *, verify_main: Callable[[], None] | None = None) -> int:
    strict_main = verify_main is not None
    chezmoi = shutil.which("chezmoi")
    if not chezmoi:
        raise SafeUpdateError("chezmoi が PATH に見つかりません")

    repo = args.source.resolve()
    dest = args.dest.resolve()
    state_dir = args.state_dir.resolve()
    cfg_file = args.chezmoi_config.resolve() if args.chezmoi_config else None
    state_db = args.chezmoi_state.resolve() if args.chezmoi_state else None
    # 一時 worktree 置き場は source 外の state_dir 配下にまとめる
    work_parent = state_dir / "work"
    apply_timeout = None if args.apply_timeout <= 0 else args.apply_timeout
    progress = _ProgressReporter(enabled=not getattr(args, "quiet", False), prefix="safe-update")
    total_steps = 3 if args.dry_run else 6
    started_all = time.monotonic()

    with _exclusive_lock(state_dir):
        if _git(repo, "status", "--porcelain").stdout.strip():
            raise SafeUpdateError("source リポジトリに未コミットの変更があります。先に片付けてください。")

        from_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
        cur_branch = _git(repo, "branch", "--show-current").stdout.strip()
        if strict_main and cur_branch != "main":
            raise SafeUpdateError("apply-main の開始後に main から切り替わりました。")
        st = load_state(state_dir)
        recorded_good = st.get("last_good_sha")
        # 厳格な入口では状態ファイルで切り戻し先を差し替えず、開始時の main だけを候補にする。
        has_recorded_good = not strict_main and isinstance(recorded_good, str) and bool(recorded_good)
        fallback_good_sha = str(recorded_good) if has_recorded_good else from_sha

        # 1. 更新先 SHA の解決（--target 未指定時は origin/<branch> を fetch して解決）
        step1_started = time.monotonic()
        if strict_main:
            progress.step(1, total_steps, "更新先コミットを確認しています... (branch=main, origin を fetch)")
            _git(repo, "fetch", "origin", "main")
            target_sha = _git(repo, "rev-parse", "--verify", "refs/remotes/origin/main^{commit}").stdout.strip()
            fetched_sha = _git(repo, "rev-parse", "--verify", "FETCH_HEAD^{commit}").stdout.strip()
            if target_sha != fetched_sha:
                raise SafeUpdateError("今回 fetch した main と origin/main が一致しません。")
            can_ff_branch = True
        elif args.target:
            progress.step(1, total_steps, f"更新先コミットを確認しています... (target={args.target})")
            if not args.no_fetch:
                _git(repo, "fetch", "origin", check=False)
            target_sha = _git(repo, "rev-parse", "--verify", f"{args.target}^{{commit}}").stdout.strip()
            can_ff_branch = False
        else:
            ref_branch = args.branch or cur_branch or "main"
            fetch_note = "fetch なし" if args.no_fetch else "origin を fetch"
            progress.step(1, total_steps, f"更新先コミットを確認しています... (branch={ref_branch}, {fetch_note})")
            if not args.no_fetch:
                _git(repo, "fetch", "origin", ref_branch)
            remote_ref = f"origin/{ref_branch}"
            if _git(repo, "rev-parse", "--verify", "--quiet", remote_ref, check=False).returncode == 0:
                target_sha = _git(repo, "rev-parse", remote_ref).stdout.strip()
            else:
                target_sha = _git(repo, "rev-parse", ref_branch).stdout.strip()
            can_ff_branch = bool(cur_branch and cur_branch == ref_branch)

        if can_ff_branch and _git(repo, "merge-base", "--is-ancestor", from_sha, target_sha, check=False).returncode != 0:
            raise SafeUpdateError(
                f"現在の HEAD ({from_sha[:8]}) から更新先 ({target_sha[:8]}) へ fast-forward できません。"
            )
        sha_summary = f"{target_sha[:8]} (最新)" if from_sha == target_sha else f"{from_sha[:8]} -> {target_sha[:8]}"
        progress.step(1, total_steps, f"完了: {sha_summary} ({_fmt_elapsed(time.monotonic() - step1_started)})")

        # 2. 実機を触る前の隔離プレフライト（失敗時は実機・ブランチとも無傷で即停止）
        step2_started = time.monotonic()
        progress.step(2, total_steps, f"隔離プレフライトを実行しています ({target_sha[:8]})...")
        preflight = _preflight_commit(
            repo,
            target_sha,
            work_parent,
            min_entries=args.min_entries,
            progress_cb=progress.sub_callback("preflight"),
        )
        if not preflight.ok:
            failed = [f"{s.name}: {s.detail}" for s in preflight.steps if s.status == "failed"]
            progress.step(
                2,
                total_steps,
                f"隔離プレフライト不合格 ({_fmt_elapsed(time.monotonic() - step2_started)}) — 実機は未変更のまま終了します",
            )
            st["last_attempt"] = {
                "at": _now_iso(),
                "from_sha": from_sha,
                "to_sha": target_sha,
                "status": "preflight_failed",
                "reason": "; ".join(failed),
                "pending_scripts": [],
            }
            save_state(state_dir, st)
            print(
                json.dumps(
                    {
                        "ok": False,
                        "stage": "preflight",
                        "from_sha": from_sha,
                        "to_sha": target_sha,
                        "dest_untouched": True,
                        "failed_steps": failed,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1

        # 初回実行（last_good_sha 未記録）かつ from_sha != target_sha の場合、切り戻し先になる from_sha も先に検証しておく
        fallback_preflight_ok = True
        if not has_recorded_good and fallback_good_sha != target_sha:
            progress.detail(f"初回実行のため切り戻し候補 ({fallback_good_sha[:8]}) の隔離プレフライトも確認しています...")
            fb_report = _preflight_commit(
                repo,
                fallback_good_sha,
                work_parent,
                min_entries=args.min_entries,
                progress_cb=progress.sub_callback("fallback"),
            )
            fallback_preflight_ok = fb_report.ok
        progress.step(2, total_steps, f"隔離プレフライト合格 ({_fmt_elapsed(time.monotonic() - step2_started)})")

        if args.dry_run:
            step3_started = time.monotonic()
            progress.step(3, total_steps, "実行予定スクリプトを確認しています (--dry-run)...")
            with _detached_worktree(repo, target_sha, work_parent) as target_wt:
                plan = (
                    _ScriptPlan([], [], True)
                    if args.exclude_scripts
                    else _detect_pending_scripts(chezmoi, target_wt, dest, cfg_file, state_db)
                )
            pending_scripts, status_ok = plan.pending, plan.ok
            if pending_scripts:
                progress.detail(f"実行予定スクリプト: {len(pending_scripts)} 件")
                for sc in pending_scripts:
                    progress.detail(f"  - {sc}")
            else:
                progress.detail("実行予定スクリプト: 0 件")
            if plan.always:
                progress.detail(f"（毎回実行 {len(plan.always)} 件は除外）")
            progress.step(
                3,
                total_steps,
                f"dry-run 完了 ({_fmt_elapsed(time.monotonic() - step3_started)} / 合計 {_fmt_elapsed(time.monotonic() - started_all)})",
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "dry_run": True,
                        "preflight": "passed",
                        "from_sha": from_sha,
                        "to_sha": target_sha,
                        "already_up_to_date": from_sha == target_sha,
                        "pending_scripts": pending_scripts,
                        "pending_scripts_known": status_ok,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        # 3. 本番 init 前に既存の chezmoi.toml を state_dir へ原子的に退避し、source を更新先へ向ける
        if verify_main is not None:
            verify_main()
            if _git(repo, "rev-parse", "HEAD").stdout.strip() != from_sha or _git(repo, "status", "--porcelain").stdout.strip():
                raise SafeUpdateError("プレフライト中に source が変更されました。")
        step3_started = time.monotonic()
        progress.step(3, total_steps, "既存 chezmoi.toml の退避と実行予定スクリプトの確認を行っています...")
        effective_cfg_path = _resolve_chezmoi_config_path(chezmoi, repo, dest, cfg_file)
        cfg_backup_path = backup_chezmoi_config(effective_cfg_path, state_dir)

        target_branch_for_apply = cur_branch if can_ff_branch else ""
        if can_ff_branch and from_sha != target_sha:
            _git(repo, "merge", "--ff-only", target_sha)
        elif not can_ff_branch and from_sha != target_sha:
            _checkout_repo_at(repo, target_sha, branch="")

        plan = _ScriptPlan([], [], True)
        pending_scripts: list[str] = []
        status_ok = True
        apply_ok = False
        apply_detail = "interrupted"
        post_failed: list[str] = []
        post_warnings: list[str] = []

        try:
            if not args.exclude_scripts:
                plan = _detect_pending_scripts(chezmoi, repo, dest, cfg_file, state_db)
                pending_scripts, status_ok = plan.pending, plan.ok
            backup_note = "退避あり" if cfg_backup_path is not None else "退避なし"
            if args.exclude_scripts:
                scripts_note = "scripts 除外"
            elif status_ok:
                always_note = f"、毎回実行 {len(plan.always)} 件は除外" if plan.always else ""
                scripts_note = f"予定スクリプト {len(pending_scripts)} 件{always_note}"
            else:
                scripts_note = "予定スクリプト取得失敗"
            progress.step(
                3,
                total_steps,
                f"完了 ({backup_note}, {scripts_note}, {_fmt_elapsed(time.monotonic() - step3_started)})",
            )
            for sc in pending_scripts:
                progress.detail(f"- {sc}")

            # 4a. 対話実行かつ sudo を伴う予定スクリプトがある場合は、ハートビート開始前に事前認証を完了させる
            sudo_scripts = (
                []
                if args.exclude_scripts
                else _detect_sudo_scripts(
                    chezmoi,
                    repo,
                    dest,
                    cfg_file,
                    state_db,
                    plan.will_run,
                    progress=progress,
                )
            )
            sudo_ok, sudo_keepalive_bin, sudo_reason = _preauth_sudo_if_needed(
                sudo_scripts=sudo_scripts,
                progress=progress,
                total_steps=total_steps,
            )
            if not sudo_ok:
                if from_sha != target_sha:
                    _checkout_repo_at(repo, from_sha, branch=cur_branch)
                st["last_attempt"] = {
                    "at": _now_iso(),
                    "from_sha": from_sha,
                    "to_sha": target_sha,
                    "status": "sudo_auth_failed",
                    "reason": sudo_reason,
                    "pending_scripts": pending_scripts,
                }
                save_state(state_dir, st)
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "stage": "sudo_auth",
                            "from_sha": from_sha,
                            "to_sha": target_sha,
                            "dest_untouched": True,
                            "reason": sudo_reason,
                            "pending_scripts": pending_scripts,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 1

            # 4b. 恒久パス（repo）から本番 init/apply を実行する
            step4_started = time.monotonic()
            progress.step(4, total_steps, "本番適用を実行しています (chezmoi init / apply)...")
            with _sudo_keepalive(sudo_keepalive_bin):
                apply_ok, apply_detail = _apply_from_real_repo(
                    chezmoi=chezmoi,
                    repo=repo,
                    dest_dir=dest,
                    config_file=cfg_file,
                    state_db=state_db,
                    run_init=not args.no_init,
                    exclude_scripts=args.exclude_scripts,
                    apply_timeout=apply_timeout,
                    progress=progress,
                )
            if apply_ok:
                progress.step(4, total_steps, f"本番適用完了 ({_fmt_elapsed(time.monotonic() - step4_started)})")
                step5_started = time.monotonic()
                progress.step(5, total_steps, "実機ヘルスチェック（起動スモーク）を実行しています...")
                post_steps = isolated_smoke.check_destination(dest, min_entries=args.min_entries)
                post_failed = [f"{s.name}: {s.detail}" for s in post_steps if s.status == "failed"]
                post_warnings = [f"{s.name}: {s.detail}" for s in post_steps if s.status == "warning"]
                if post_failed:
                    progress.step(
                        5,
                        total_steps,
                        f"実機ヘルスチェック不合格 ({len(post_failed)} 件, {_fmt_elapsed(time.monotonic() - step5_started)})",
                    )
                else:
                    warn_note = f" / 警告 {len(post_warnings)} 件" if post_warnings else ""
                    progress.step(
                        5,
                        total_steps,
                        f"実機ヘルスチェック合格{warn_note} ({_fmt_elapsed(time.monotonic() - step5_started)})",
                    )
            else:
                progress.step(4, total_steps, f"本番適用失敗 ({_fmt_elapsed(time.monotonic() - step4_started)})")
        except KeyboardInterrupt:
            apply_ok = False
            apply_detail = "interrupted by user (KeyboardInterrupt)"
            progress.note("中断 (KeyboardInterrupt) を検知しました。自動ロールバックへ移行します...")

        # 5a. 成功: target_branch で無かった場合（--target 指定）は元のブランチ位置へ戻すか detached を整理し、last_good_sha を記録
        if apply_ok and not post_failed:
            progress.step(6, total_steps, "更新状態 (state.json) を記録しています...")
            if not target_branch_for_apply and cur_branch:
                _checkout_repo_at(repo, from_sha, branch=cur_branch)
            now = _now_iso()
            st["last_good_sha"] = target_sha
            st["last_good_at"] = now
            if cfg_backup_path is not None:
                st["last_chezmoi_config_backup"] = str(cfg_backup_path)
            attempt_record: dict[str, object] = {
                "at": now,
                "from_sha": from_sha,
                "to_sha": target_sha,
                "status": "ok",
                "pending_scripts": pending_scripts,
                "warnings": post_warnings,
            }
            st["last_attempt"] = attempt_record
            save_state(state_dir, st)
            progress.step(
                6,
                total_steps,
                f"更新完了: {sha_summary} (合計 {_fmt_elapsed(time.monotonic() - started_all)})",
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "from_sha": from_sha,
                        "to_sha": target_sha,
                        "branch_ff_updated": bool(can_ff_branch and from_sha != target_sha),
                        "last_good_sha": target_sha,
                        "pending_scripts": pending_scripts,
                        "warnings": post_warnings,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        # 5b. 失敗: 本体 source を切り戻し先へ戻し、退避済み chezmoi.toml と管理ファイルを自動復元する
        failure_reason = apply_detail if not apply_ok else f"post-smoke failed: {'; '.join(post_failed)}"
        rb_sha = fallback_good_sha
        progress.note(f"失敗を検知したため直前世代 ({rb_sha[:8]}) へ自動ロールバックします...")
        progress.step(1, 3, "退避済み chezmoi.toml を復元しています...", prefix="rollback")
        config_restored = restore_chezmoi_config(cfg_backup_path, effective_cfg_path)

        if not fallback_preflight_ok:
            # 初回実行で元の from_sha 自体が壊れていた場合は壊れた元世代を上書きせず停止する
            _checkout_repo_at(repo, from_sha, branch=cur_branch)
            rb_ok = False
            rb_detail = f"切り戻し候補 {rb_sha[:8]} が未検証かつ隔離スモーク不合格のため再適用を中止しました"
            rb_smoke_failed: list[str] = []
            progress.step(2, 3, "切り戻し候補が隔離スモーク不合格のため再適用を中止しました", prefix="rollback")
        else:
            rb_branch = cur_branch if (cur_branch and rb_sha == from_sha) else ""
            _checkout_repo_at(repo, rb_sha, branch=rb_branch)
            progress.step(2, 3, f"管理ファイルを直前世代 ({rb_sha[:8]}) へ復元しています...", prefix="rollback")
            # 退避済み chezmoi.toml を復元できた場合、旧世代で init を再実行すると
            # 旧テンプレートが手動 [data] を上書きする恐れがあるため init をスキップしてそのまま適用する。
            rb_ok, rb_detail = _apply_from_real_repo(
                chezmoi=chezmoi,
                repo=repo,
                dest_dir=dest,
                config_file=cfg_file,
                state_db=state_db,
                run_init=(not args.no_init) and (not config_restored),
                exclude_scripts=True,
                apply_timeout=300,
                progress=progress,
            )
            if not rb_branch and cur_branch:
                _checkout_repo_at(repo, from_sha, branch=cur_branch)
            rb_smoke_failed = []
            if rb_ok:
                progress.step(3, 3, "ロールバック後の実機ヘルスチェックを実行しています...", prefix="rollback")
                rb_steps = isolated_smoke.check_destination(dest, min_entries=args.min_entries)
                rb_smoke_failed = [f"{s.name}: {s.detail}" for s in rb_steps if s.status == "failed"]

        rollback_clean = rb_ok and not rb_smoke_failed
        progress.step(
            3,
            3,
            f"自動ロールバック{'完了' if rollback_clean else '失敗'} (合計 {_fmt_elapsed(time.monotonic() - started_all)})",
            prefix="rollback",
        )
        scripts_may_have_run = (not args.exclude_scripts) and (bool(plan.will_run) or not status_ok)
        side_effect_warning = None
        if scripts_may_have_run:
            side_effect_warning = (
                "管理ファイルは直前世代へ戻しましたが、chezmoi scripts による外部副作用"
                "（パッケージ導入・レジストリ・OS 設定・scriptState 記録）および新規追加専用ファイルは自動では戻りません。"
                "必要に応じてログとスクリプト内容を確認してください。"
            )

        now = _now_iso()
        st["last_attempt"] = {
            "at": now,
            "from_sha": from_sha,
            "to_sha": target_sha,
            "status": "rolled_back" if rollback_clean else "rollback_failed",
            "reason": failure_reason,
            "rolled_back_to": rb_sha,
            "rollback_detail": rb_detail if not rb_ok else "; ".join(rb_smoke_failed) or "ok",
            "config_restored": config_restored,
            "config_backup": str(cfg_backup_path) if cfg_backup_path is not None else None,
            "pending_scripts": pending_scripts if status_ok else ["<unknown: chezmoi status failed>"],
            "always_scripts": plan.always,
            "side_effect_warning": side_effect_warning,
        }
        save_state(state_dir, st)

        print(
            json.dumps(
                {
                    "ok": False,
                    "stage": "apply_or_post_smoke",
                    "reason": failure_reason,
                    "rolled_back": rollback_clean,
                    "rolled_back_to": rb_sha,
                    "rollback_detail": st["last_attempt"]["rollback_detail"],
                    "config_restored": config_restored,
                    "config_backup": str(cfg_backup_path) if cfg_backup_path is not None else None,
                    "pending_scripts": st["last_attempt"]["pending_scripts"],
                    "always_scripts": plan.always,
                    "side_effect_warning": side_effect_warning,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1


def _cmd_rollback(args: argparse.Namespace) -> int:
    chezmoi = shutil.which("chezmoi")
    if not chezmoi:
        raise SafeUpdateError("chezmoi が PATH に見つかりません")

    repo = args.source.resolve()
    dest = args.dest.resolve()
    state_dir = args.state_dir.resolve()
    cfg_file = args.chezmoi_config.resolve() if args.chezmoi_config else None
    state_db = args.chezmoi_state.resolve() if args.chezmoi_state else None
    work_parent = state_dir / "work"
    progress = _ProgressReporter(enabled=not getattr(args, "quiet", False), prefix="rollback")
    total_steps = 2 if args.dry_run else 4
    started_all = time.monotonic()

    with _exclusive_lock(state_dir):
        if _git(repo, "status", "--porcelain").stdout.strip():
            raise SafeUpdateError("source リポジトリに未コミットの変更があります。先に片付けてください。")

        progress.step(1, total_steps, "切り戻し先コミットを確認しています...")
        orig_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        orig_branch = _git(repo, "branch", "--show-current").stdout.strip()
        st = load_state(state_dir)
        raw_target = args.to or st.get("last_good_sha")
        if not raw_target or not isinstance(raw_target, str):
            raise SafeUpdateError("ロールバック先 SHA が指定されておらず、state.json に last_good_sha もありません。")
        target_sha = _git(repo, "rev-parse", "--verify", f"{raw_target}^{{commit}}").stdout.strip()
        progress.step(1, total_steps, f"完了: {orig_head[:8]} -> {target_sha[:8]}")

        step2_started = time.monotonic()
        progress.step(2, total_steps, f"切り戻し先 ({target_sha[:8]}) の隔離プレフライトを実行しています...")
        pre = _preflight_commit(
            repo,
            target_sha,
            work_parent,
            min_entries=args.min_entries,
            progress_cb=progress.sub_callback("preflight"),
        )
        if not pre.ok:
            failed = [f"{s.name}: {s.detail}" for s in pre.steps if s.status == "failed"]
            raise SafeUpdateError(f"ロールバック先 {target_sha[:8]} が隔離スモークに不合格です: {'; '.join(failed)}")
        progress.step(2, total_steps, f"隔離プレフライト合格 ({_fmt_elapsed(time.monotonic() - step2_started)})")

        if args.dry_run:
            print(
                json.dumps(
                    {"ok": True, "dry_run": True, "rollback_to": target_sha, "preflight": "passed"},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        # 既存の chezmoi.toml を state_dir へ退避しておく（失敗時に手動設定を失わないため）
        step3_started = time.monotonic()
        progress.step(3, total_steps, f"既存 chezmoi.toml の退避と管理ファイル復元 ({target_sha[:8]}) を実行しています...")
        effective_cfg_path = _resolve_chezmoi_config_path(chezmoi, repo, dest, cfg_file)
        cfg_backup_path = backup_chezmoi_config(effective_cfg_path, state_dir)
        # 有効な既存 chezmoi.toml がある場合は旧世代テンプレートの `init` で手動 `[data]` を
        # 上書き消失させないよう `init` をスキップする（未作成または破損時は `init` で再生成する）。
        has_valid_existing_cfg = False
        if cfg_backup_path is not None:
            with contextlib.suppress(OSError):
                has_valid_existing_cfg = _is_valid_toml_bytes(cfg_backup_path.read_bytes())

        # 恒久の本体 repo を一時的に target_sha（detached）へ切り替えて適用し、
        # 終了後に元のブランチへ戻す（--keep-checkout 指定時は target_sha に留める）
        _checkout_repo_at(repo, target_sha, branch="")
        try:
            ok, detail = _apply_from_real_repo(
                chezmoi=chezmoi,
                repo=repo,
                dest_dir=dest,
                config_file=cfg_file,
                state_db=state_db,
                run_init=(not args.no_init) and (not has_valid_existing_cfg),
                exclude_scripts=True,
                apply_timeout=300,
                progress=progress,
            )
        finally:
            if not args.keep_checkout and orig_branch:
                _checkout_repo_at(repo, orig_head, branch=orig_branch)

        if not ok:
            restore_chezmoi_config(cfg_backup_path, effective_cfg_path)
            raise SafeUpdateError(f"ロールバック適用に失敗しました: {detail}")
        progress.step(3, total_steps, f"管理ファイル復元完了 ({_fmt_elapsed(time.monotonic() - step3_started)})")

        step4_started = time.monotonic()
        progress.step(4, total_steps, "ロールバック後の実機ヘルスチェックと状態記録を行っています...")
        steps = isolated_smoke.check_destination(dest, min_entries=args.min_entries)
        failed = [f"{s.name}: {s.detail}" for s in steps if s.status == "failed"]
        if failed:
            restore_chezmoi_config(cfg_backup_path, effective_cfg_path)
            raise SafeUpdateError(f"ロールバック後の起動スモークに失敗しました: {'; '.join(failed)}")

        now = _now_iso()
        st["last_good_sha"] = target_sha
        st["last_good_at"] = now
        if cfg_backup_path is not None:
            st["last_chezmoi_config_backup"] = str(cfg_backup_path)
        st["last_attempt"] = {
            "at": now,
            "from_sha": orig_head,
            "to_sha": target_sha,
            "status": "manual_rollback_ok",
            "note": "scripts/externals は再実行していません（管理ファイルのみ復元）",
        }
        save_state(state_dir, st)
        step4_elapsed = _fmt_elapsed(time.monotonic() - step4_started)
        total_elapsed = _fmt_elapsed(time.monotonic() - started_all)
        progress.step(
            4,
            total_steps,
            f"ロールバック完了: {target_sha[:8]} ({step4_elapsed} / 合計 {total_elapsed})",
        )
        print(
            json.dumps(
                {
                    "ok": True,
                    "rolled_back_to": target_sha,
                    "config_backup": str(cfg_backup_path) if cfg_backup_path is not None else None,
                    "note": "管理ファイルを復元しました（chezmoi scripts の外部副作用と新規追加専用ファイルは対象外です）。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0


def _add_common_paths(p: argparse.ArgumentParser) -> None:
    p.add_argument("--source", type=Path, default=ROOT, help="chezmoi リポジトリのルート")
    p.add_argument("--dest", type=Path, default=Path.home(), help="適用先ホームディレクトリ（既定: $HOME）")
    p.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR, help="last_good_sha 等の記録先")
    p.add_argument("--chezmoi-config", type=Path, default=None, help="隔離試験用の chezmoi.toml パス")
    p.add_argument("--chezmoi-state", type=Path, default=None, help="隔離試験用の chezmoistate.boltdb パス")
    p.add_argument("--min-entries", type=int, default=50, help="スモーク時の最低エントリ数")


def _bounded_apply_timeout(value: str) -> int:
    seconds = int(value)
    if not 1 <= seconds <= 3600:
        raise argparse.ArgumentTypeError("--apply-timeout は 1〜3600 秒を指定してください。")
    return seconds


def _add_update_options(p: argparse.ArgumentParser, *, bounded_timeout: bool = False) -> None:
    p.add_argument("--exclude-scripts", action="store_true", help="scripts と externals を除外してファイルのみ適用する")
    p.add_argument(
        "--apply-timeout", type=_bounded_apply_timeout if bounded_timeout else int, default=3600,
        help="本番 apply のタイムアウト秒数（1〜3600、既定 3600）" if bounded_timeout
        else "本番 apply のタイムアウト秒数（0 以下で無制限、既定 3600）",
    )
    p.add_argument("--dry-run", action="store_true", help="隔離プレフライトと実行予定スクリプト確認だけ行う")
    p.add_argument("-q", "--quiet", action="store_true", help="標準エラーへの日本語進捗出力を抑止する")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="隔離プレフライト＋自動ファイル切り戻し付き chezmoi 安全更新 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="現在の HEAD と last_good_sha・直近の試行状態を表示する")
    _add_common_paths(p_st)
    p_st.set_defaults(func=_cmd_status)

    p_up = sub.add_parser("update", help="隔離プレフライト後に更新適用し、失敗時は直前正常世代へ自動切り戻す")
    _add_common_paths(p_up)
    p_up.add_argument("--branch", default=None, help="追跡対象ブランチ（既定: 現在のブランチまたは main）")
    p_up.add_argument("--target", default=None, help="特定のコミット/ref へ適用する（試験・検証用）")
    p_up.add_argument("--no-fetch", action="store_true", help="git fetch を省略する")
    p_up.add_argument("--no-init", action="store_true", help="chezmoi init --force を省略する")
    _add_update_options(p_up)
    p_up.set_defaults(func=_cmd_update)

    p_main = sub.add_parser(
        "apply-main", help="本体 main を origin/main へ fast-forward して実ユーザーのホームに適用する", allow_abbrev=False,
    )
    _add_update_options(p_main, bounded_timeout=True)
    p_main.set_defaults(
        func=_cmd_apply_main,
        chezmoi_config=None, chezmoi_state=None, min_entries=50, no_init=False,
    )

    p_rb = sub.add_parser("rollback", help="指定 SHA または last_good_sha の管理ファイルへ切り戻す")
    _add_common_paths(p_rb)
    p_rb.add_argument("--to", default=None, help="切り戻し先コミット SHA（省略時は last_good_sha）")
    p_rb.add_argument("--no-init", action="store_true", help="chezmoi init --force を省略する")
    p_rb.add_argument("--keep-checkout", action="store_true", help="ロールバック後も source を detached のまま切り戻し先 SHA に留める")
    p_rb.add_argument("--dry-run", action="store_true", help="ロールバック先の隔離スモーク確認だけ行う")
    p_rb.add_argument("-q", "--quiet", action="store_true", help="標準エラーへの日本語進捗出力を抑止する")
    p_rb.set_defaults(func=_cmd_rollback)

    parsed = parser.parse_args(argv)
    try:
        return int(parsed.func(parsed))
    except SafeUpdateError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
