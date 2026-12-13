#!/usr/bin/env python3
"""T3 Code リンク環境の自動発見と全ホスト並列安全更新・idle セッション再読込 CLI。

人間実行（`mise run fleet-update`）を前提とし、以下を一括で行う:
1. T3 Code（`t3 environment list --json`、フォールバックで read-only SQLite
   `peer_environment_links`）から接続済み環境を秘密ファイル非接触で自動発見する。
2. 任意の `~/.config/dotfiles-fleet/hosts.toml` で既定値・上書き・無効化・静的ホストを統合する。
3. 各ホストで `chezmoi_safe_update.py update` を並列実行し、結果 JSON と `pending_scripts` を集約する。
4. 更新成功ホスト（`--dry-run` / `--no-recycle` を除く）で `t3 environment recycle-idle --json` を実行し、
   idle エージェントセッションだけを安全に再読込する（未対応・未起動でも更新成功は維持する）。

see docs/spec/automation-pipeline.md
"""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from collections.abc import Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "dotfiles-fleet" / "hosts.toml"
DEFAULT_REMOTE_REPO_PATH = "~/.local/share/chezmoi"
DEFAULT_TIMEOUT = 600
DEFAULT_MAX_WORKERS = 4
DEFAULT_SSH_CONNECT_TIMEOUT = 10
DEFAULT_HEARTBEAT_SECONDS = 15.0

VALID_KINDS = frozenset({"local", "wsl", "ssh", "unresolved"})

# シェルメタ文字や先頭ハイフンによるオプションインジェクションを弾く厳格パターン
_CONTROL_OR_NL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SSH_HOST_USER_IPV6_RE = re.compile(r"^(?:[A-Za-z0-9._-]+@)?(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9][A-Za-z0-9._-]*)$")
_WSL_DISTRO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,200}$")
_REPO_PATH_RE = re.compile(r"^(?:~(?:/[A-Za-z0-9._/+-]+)?|/[A-Za-z0-9._/+-]+|[A-Za-z0-9._+-][A-Za-z0-9._/+-]*)$")

# 既知の T3 Connect / リレー用ドメイン（SSH ターゲットにできない）
_RELAY_HOST_SUFFIXES = (
    ".t3.codes",
    ".t3coderelay.com",
    ".trycloudflare.com",
    ".ngrok.io",
    ".ngrok-free.app",
)


class FleetUpdateError(RuntimeError):
    """fleet_update CLI の設定・検証エラー。"""


@dataclass
class FleetDefaults:
    """hosts.toml の [defaults] 設定。"""

    branch: str | None = None
    exclude_scripts: bool = True
    local_exclude_scripts: bool = False
    recycle_idle: bool = True
    timeout: int = DEFAULT_TIMEOUT
    max_workers: int = DEFAULT_MAX_WORKERS
    repo_path: str = DEFAULT_REMOTE_REPO_PATH


@dataclass
class HostTarget:
    """解決済みの 1 ホスト分の実行対象。"""

    name: str
    kind: str  # "local" | "wsl" | "ssh" | "unresolved"
    source: str  # "local" | "t3-cli" | "t3-sqlite" | "static"
    enabled: bool = True
    environment_id: str | None = None
    label: str | None = None
    target: str | None = None  # ssh の user@host / host
    distro: str | None = None  # wsl の distro 名
    repo_path: str | None = None  # リモート / WSL / ローカルの chezmoi source パス
    branch: str | None = None
    exclude_scripts: bool = True
    recycle_idle: bool = True
    urls: list[str] = field(default_factory=list)
    access: str | None = None
    fenced: bool = False
    expired: bool = False
    skip_reason: str | None = None


@dataclass
class RecycleResult:
    """1 ホスト分の `t3 environment recycle-idle --json` 実行結果。"""

    status: str  # "ok" | "skipped" | "unsupported" | "not_running" | "failed"
    recycled_sessions: int = 0
    unloaded_threads: int = 0
    skipped_busy: int = 0
    skipped_pending_request: int = 0
    skipped_background_work: int = 0
    skipped_non_resumable: int = 0
    refreshed_providers: bool | None = None
    detail: str | None = None


@dataclass
class HostExecutionResult:
    """1 ホスト分の更新＋recycle 実行結果。"""

    name: str
    kind: str
    source: str
    status: str  # "ok" | "dry_run_ok" | "failed" | "skipped_unresolved" | "skipped_disabled"
    ok: bool
    branch: str | None = None
    from_sha: str | None = None
    to_sha: str | None = None
    already_up_to_date: bool | None = None
    rolled_back: bool | None = None
    pending_scripts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    side_effect_warning: str | None = None
    error: str | None = None
    recycle: RecycleResult = field(default_factory=lambda: RecycleResult(status="skipped"))


def _run(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    timeout: int | None = 60,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """外部コマンドを shell=False・stdin=DEVNULL で実行し、タイムアウト・OSError を正規化する。"""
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
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        return subprocess.CompletedProcess(list(cmd), 124, stdout, f"timed out after {timeout}s: {stderr}")
    except OSError as exc:
        return subprocess.CompletedProcess(list(cmd), 127, "", f"os error: {exc}")


def compute_inner_apply_timeout(outer_timeout: int) -> int:
    """外側 timeout より短く、自動ロールバックの余裕を残した内側 `--apply-timeout` 秒数を算出する。"""
    if outer_timeout <= 210:
        return max(10, outer_timeout // 2)
    return outer_timeout - 180


def validate_ssh_target(target: str) -> str:
    """SSH ターゲット文字列を厳格に検証する（先頭ハイフン・空白・制御文字・メタ文字を拒否）。"""
    if not isinstance(target, str) or not target:
        raise FleetUpdateError("SSH target が空です")
    if target.startswith("-") or _CONTROL_OR_NL_RE.search(target):
        raise FleetUpdateError(f"不正な SSH target です（先頭ハイフンまたは制御文字）: {target!r}")
    if any(ch.isspace() for ch in target):
        raise FleetUpdateError(f"不正な SSH target です（空白を含む）: {target!r}")
    if not _SSH_HOST_USER_IPV6_RE.fullmatch(target):
        raise FleetUpdateError(f"不正な SSH target です: {target!r}")
    return target


def validate_wsl_distro(distro: str) -> str:
    """WSL ディストロ名を厳格に検証する。"""
    if not isinstance(distro, str) or not distro:
        raise FleetUpdateError("WSL distro 名が空です")
    if distro.startswith("-") or _CONTROL_OR_NL_RE.search(distro) or not _WSL_DISTRO_RE.fullmatch(distro):
        raise FleetUpdateError(f"不正な WSL distro 名です: {distro!r}")
    return distro


def validate_branch(branch: str) -> str:
    """Git ブランチ名を厳格に検証する（先頭ハイフン・`..`・制御文字を拒否）。"""
    if not isinstance(branch, str) or not branch:
        raise FleetUpdateError("branch 名が空です")
    if (
        branch.startswith("-")
        or ".." in branch
        or "@{" in branch
        or branch.endswith(("/", ".lock"))
        or _CONTROL_OR_NL_RE.search(branch)
        or not _BRANCH_RE.fullmatch(branch)
    ):
        raise FleetUpdateError(f"不正な branch 名です: {branch!r}")
    return branch


def validate_repo_path(repo_path: str) -> str:
    """リモート / WSL の chezmoi リポジトリパスを厳格に検証する（`..`・改行・メタ文字を拒否）。"""
    if not isinstance(repo_path, str) or not repo_path:
        raise FleetUpdateError("repo_path が空です")
    if (
        repo_path.startswith("-")
        or _CONTROL_OR_NL_RE.search(repo_path)
        or ".." in repo_path.split("/")
        or not _REPO_PATH_RE.fullmatch(repo_path)
    ):
        raise FleetUpdateError(f"不正な repo_path です: {repo_path!r}")
    return repo_path


def _is_loopback_host(host: str) -> bool:
    low = host.strip().lower().rstrip(".")
    if low in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(low.strip("[]"))
    except ValueError:
        return False
    return ip.is_loopback


def _is_relay_host(host: str) -> bool:
    low = host.strip().lower().rstrip(".")
    return any(low == s.lstrip(".") or low.endswith(s) for s in _RELAY_HOST_SUFFIXES)


def _extract_host_from_url(url: str) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https", "ws", "wss"}:
        return None
    host = parsed.hostname
    if not host:
        return None
    return host


def _parse_iso_expired(expires_at: str | None) -> bool:
    if not expires_at or not isinstance(expires_at, str):
        return False
    text = expires_at.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt < datetime.now(UTC)


def _list_wsl_distros() -> list[str]:
    """Windows 上で利用可能な WSL ディストロ一覧を取得する（先頭が既定、Docker 用内部ディストロは除外）。"""
    if os.name != "nt":
        return []
    wsl_exe = shutil.which("wsl.exe") or shutil.which("wsl")
    if not wsl_exe:
        return []
    try:
        # wsl.exe -l -q は UTF-16LE で出力されることが多い
        proc = subprocess.run(
            [wsl_exe, "-l", "-q"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []
    raw = proc.stdout
    if b"\x00" in raw:
        text = raw.decode("utf-16-le", errors="ignore")
    else:
        text = raw.decode("utf-8", errors="ignore")
    distros: list[str] = []
    for line in text.splitlines():
        name = line.replace("\ufeff", "").strip()
        if not name:
            continue
        if name.lower().startswith("docker-desktop"):
            continue
        if _WSL_DISTRO_RE.fullmatch(name):
            distros.append(name)
    return distros


def _resolve_t3_home(t3_home: Path | None = None) -> Path:
    if t3_home is not None:
        return t3_home
    env_home = os.environ.get("T3CODE_HOME")
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".t3"


def _discover_from_t3_cli() -> list[dict[str, Any]] | None:
    """`t3 environment list --json` が使えればその結果を返す。利用不可なら None。"""
    t3_bin = shutil.which("t3")
    if not t3_bin:
        return None
    proc = _run([t3_bin, "environment", "list", "--json"], timeout=15)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        for key in ("environments", "links", "items", "results"):
            if isinstance(payload.get(key), list):
                items = payload[key]
                break
        else:
            return None
    else:
        return None

    records: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # 自機（local）エントリは別途構築するため除外する
        if item.get("isLocal") is True or str(item.get("kind", "")).lower() == "local":
            continue
        env_id = item.get("environmentId") or item.get("environment_id") or item.get("id")
        label = item.get("label") or item.get("name") or env_id
        urls = item.get("urls")
        if urls is None and isinstance(item.get("urlsJson"), str):
            try:
                urls = json.loads(item["urlsJson"])
            except json.JSONDecodeError:
                urls = []
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list):
            url_single = item.get("url")
            urls = [url_single] if isinstance(url_single, str) else []
        records.append(
            {
                "source": "t3-cli",
                "environment_id": str(env_id) if env_id is not None else None,
                "label": str(label) if label is not None else "",
                "urls": [str(u) for u in urls if isinstance(u, str)],
                "access": str(item.get("access")) if item.get("access") is not None else None,
                "expires_at": str(item.get("expiresAt") or item.get("expires_at") or "") or None,
                "fenced": bool(item.get("fenced", False)),
            }
        )
    return records


def _discover_from_sqlite(sqlite_path: Path) -> list[dict[str, Any]]:
    """T3 Code の `statev2.sqlite` から `peer_environment_links` を read-only で参照する。

    `secrets/` ディレクトリや `secret_name` 列には一切触れない。
    """
    if not sqlite_path.is_file():
        return []
    uri = f"{sqlite_path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        print(f"warning: T3 Code SQLite を read-only で開けませんでした ({sqlite_path}): {exc}", file=sys.stderr)
        return []
    try:
        cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='peer_environment_links'"
        )
        if cur.fetchone() is None:
            return []
        cols = {
            row[1]
            for row in conn.execute("PRAGMA table_info(peer_environment_links)").fetchall()
            if len(row) > 1
        }
        has_fenced = "fenced" in cols
        fenced_expr = "fenced" if has_fenced else "0"
        query = (
            "SELECT environment_id, label, urls_json, access, expires_at, "
            f"{fenced_expr} FROM peer_environment_links"
        )
        rows = conn.execute(query).fetchall()
    except sqlite3.Error as exc:
        print(f"warning: peer_environment_links の参照に失敗しました ({sqlite_path}): {exc}", file=sys.stderr)
        return []
    finally:
        conn.close()

    records: list[dict[str, Any]] = []
    for env_id, label, urls_json, access, expires_at, fenced in rows:
        try:
            parsed_urls = json.loads(urls_json) if isinstance(urls_json, str) else []
        except json.JSONDecodeError:
            parsed_urls = []
        if not isinstance(parsed_urls, list):
            parsed_urls = []
        records.append(
            {
                "source": "t3-sqlite",
                "environment_id": str(env_id) if env_id is not None else None,
                "label": str(label) if label is not None else "",
                "urls": [str(u) for u in parsed_urls if isinstance(u, str)],
                "access": str(access) if access is not None else None,
                "expires_at": str(expires_at) if expires_at is not None else None,
                "fenced": bool(fenced),
            }
        )
    return records


def _classify_discovered_link(
    record: dict[str, Any],
    *,
    is_windows: bool,
    wsl_distros: Sequence[str],
    defaults: FleetDefaults,
) -> HostTarget:
    """自動発見した 1 リンクを wsl / ssh / unresolved に分類する。"""
    env_id = record.get("environment_id")
    label = (record.get("label") or "").strip()
    name = label or (str(env_id) if env_id else "unnamed-peer")
    urls: list[str] = list(record.get("urls") or [])
    access = record.get("access")
    fenced = bool(record.get("fenced", False))
    expired = _parse_iso_expired(record.get("expires_at"))
    source = str(record.get("source") or "t3-sqlite")

    hosts = [h for u in urls if (h := _extract_host_from_url(u)) is not None]
    has_loopback = any(_is_loopback_host(h) for h in hosts)
    non_loopback_non_relay = [h for h in hosts if not _is_loopback_host(h) and not _is_relay_host(h)]
    label_mentions_wsl = "wsl" in label.lower()

    # Windows 上でラベルに WSL を含むリンクのみ WSL 種別として扱う
    # （SSH ポートフォワード経由の別 Linux マシンも 127.0.0.1 になり得るため、ループバック単独では wsl 扱いしない）
    if is_windows and label_mentions_wsl:
        matched_distro = _match_wsl_distro(label, wsl_distros)
        if matched_distro:
            return HostTarget(
                name=name,
                kind="wsl",
                source=source,
                enabled=not fenced,
                environment_id=env_id,
                label=label or None,
                distro=matched_distro,
                repo_path=defaults.repo_path,
                branch=defaults.branch,
                exclude_scripts=defaults.exclude_scripts,
                recycle_idle=defaults.recycle_idle,
                urls=urls,
                access=access,
                fenced=fenced,
                expired=expired,
                skip_reason="fenced" if fenced else None,
            )
        return HostTarget(
            name=name,
            kind="unresolved",
            source=source,
            enabled=True,
            environment_id=env_id,
            label=label or None,
            repo_path=defaults.repo_path,
            branch=defaults.branch,
            exclude_scripts=defaults.exclude_scripts,
            recycle_idle=defaults.recycle_idle,
            urls=urls,
            access=access,
            fenced=fenced,
            expired=expired,
            skip_reason="WSL ディストロを自動特定できませんでした。hosts.toml で distro を指定してください。",
        )

    # 通常ホスト名（MagicDNS / LAN ホスト名 / IP）があれば SSH ターゲット候補とする
    if non_loopback_non_relay:
        candidate = non_loopback_non_relay[0]
        try:
            # IPv6 アドレスならそのままでは ssh ターゲット検証で [] なしでも扱いにくいので検証を通す
            ip_obj = ipaddress.ip_address(candidate)
            ssh_host = f"[{ip_obj}]" if ip_obj.version == 6 else str(ip_obj)
        except ValueError:
            ssh_host = candidate
        try:
            validated = validate_ssh_target(ssh_host)
        except FleetUpdateError:
            validated = None
        if validated:
            return HostTarget(
                name=name,
                kind="ssh",
                source=source,
                enabled=not fenced,
                environment_id=env_id,
                label=label or None,
                target=validated,
                repo_path=defaults.repo_path,
                branch=defaults.branch,
                exclude_scripts=defaults.exclude_scripts,
                recycle_idle=defaults.recycle_idle,
                urls=urls,
                access=access,
                fenced=fenced,
                expired=expired,
                skip_reason="fenced" if fenced else None,
            )

    # リレー URL のみ、URL 空、ループバックのみ（非 WSL / 非 Windows）等 → unresolved
    if any(_is_relay_host(h) for h in hosts):
        reason = "リレー URL のため SSH 接続先を自動導出できません。hosts.toml で ssh_target を指定してください。"
    elif has_loopback and is_windows:
        reason = (
            "ループバック URL のみでラベルに WSL を含まないため接続先を自動特定できませんでした。"
            "hosts.toml で ssh_target または distro を指定してください。"
        )
    elif has_loopback and not is_windows:
        reason = "ループバック URL のため接続先を自動導出できません。hosts.toml で kind / ssh_target を指定してください。"
    else:
        reason = "URL から SSH 接続先を自動導出できません。hosts.toml で ssh_target を指定してください。"

    return HostTarget(
        name=name,
        kind="unresolved",
        source=source,
        enabled=True,
        environment_id=env_id,
        label=label or None,
        repo_path=defaults.repo_path,
        branch=defaults.branch,
        exclude_scripts=defaults.exclude_scripts,
        recycle_idle=defaults.recycle_idle,
        urls=urls,
        access=access,
        fenced=fenced,
        expired=expired,
        skip_reason=reason,
    )


def _match_wsl_distro(label: str, wsl_distros: Sequence[str]) -> str | None:
    if not wsl_distros:
        return None
    low = label.lower()
    # 長いディストロ名から優先的に一致確認する（Ubuntu-24.04 と Ubuntu の曖昧さ回避）
    for distro in sorted(wsl_distros, key=len, reverse=True):
        if distro.lower() in low:
            return distro
    # 明示一致が無ければ Windows の既定ディストロ（wsl -l -q の先頭）を使う
    return wsl_distros[0]


def _require_bool(val: Any, key: str) -> bool:
    if not isinstance(val, bool):
        raise FleetUpdateError(f"{key} には真偽値（true / false）を指定してください: {val!r}")
    return val


def _require_positive_int(val: Any, key: str) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise FleetUpdateError(f"{key} には正の整数を指定してください: {val!r}")
    return val


def load_fleet_config(config_path: Path | None) -> tuple[FleetDefaults, list[dict[str, Any]], list[dict[str, Any]]]:
    """`hosts.toml` を読み込む。ファイルが存在しなければ既定値を返す。"""
    defaults = FleetDefaults()
    if config_path is None or not config_path.is_file():
        return defaults, [], []
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise FleetUpdateError(f"設定ファイルの読み込みに失敗しました ({config_path}): {exc}") from exc
    if not isinstance(data, dict):
        raise FleetUpdateError(f"設定ファイルの形式が不正です ({config_path})")

    raw_defaults = data.get("defaults")
    if raw_defaults is not None and not isinstance(raw_defaults, dict):
        raise FleetUpdateError("defaults はテーブル（[defaults]）で指定してください")
    if isinstance(raw_defaults, dict):
        if "default_branch" in raw_defaults or "branch" in raw_defaults:
            b = raw_defaults.get("default_branch", raw_defaults.get("branch"))
            if not isinstance(b, str) or not b.strip():
                raise FleetUpdateError("defaults.default_branch には空でない文字列を指定してください")
            defaults.branch = validate_branch(b.strip())
        if "exclude_scripts" in raw_defaults:
            defaults.exclude_scripts = _require_bool(raw_defaults["exclude_scripts"], "defaults.exclude_scripts")
        if "local_exclude_scripts" in raw_defaults:
            defaults.local_exclude_scripts = _require_bool(
                raw_defaults["local_exclude_scripts"], "defaults.local_exclude_scripts"
            )
        if "recycle_idle" in raw_defaults:
            defaults.recycle_idle = _require_bool(raw_defaults["recycle_idle"], "defaults.recycle_idle")
        if "timeout" in raw_defaults:
            defaults.timeout = _require_positive_int(raw_defaults["timeout"], "defaults.timeout")
        if "max_workers" in raw_defaults:
            defaults.max_workers = _require_positive_int(raw_defaults["max_workers"], "defaults.max_workers")
        if "repo_path" in raw_defaults:
            if not isinstance(raw_defaults["repo_path"], str):
                raise FleetUpdateError("defaults.repo_path には文字列を指定してください")
            defaults.repo_path = validate_repo_path(raw_defaults["repo_path"])

    overrides_raw = data.get("overrides", [])
    if not isinstance(overrides_raw, list):
        raise FleetUpdateError("overrides は配列テーブル（[[overrides]]）で指定してください")
    overrides: list[dict[str, Any]] = []
    for idx, item in enumerate(overrides_raw):
        if not isinstance(item, dict):
            raise FleetUpdateError(f"overrides[{idx}] はテーブルで指定してください")
        for bkey in ("enabled", "exclude_scripts", "recycle_idle"):
            if bkey in item:
                _require_bool(item[bkey], f"overrides[{idx}].{bkey}")
        overrides.append(item)

    hosts_raw = data.get("hosts", [])
    if not isinstance(hosts_raw, list):
        raise FleetUpdateError("hosts は配列テーブル（[[hosts]]）で指定してください")
    static_hosts: list[dict[str, Any]] = []
    for idx, item in enumerate(hosts_raw):
        if not isinstance(item, dict):
            raise FleetUpdateError(f"hosts[{idx}] はテーブルで指定してください")
        static_hosts.append(item)

    return defaults, overrides, static_hosts


def _apply_override(host: HostTarget, ov: dict[str, Any]) -> None:
    """`[[overrides]]` 1 件を HostTarget へ適用する。"""
    if "name" in ov and isinstance(ov["name"], str) and ov["name"].strip():
        host.name = ov["name"].strip()
    if "enabled" in ov:
        host.enabled = _require_bool(ov["enabled"], "overrides.enabled")
        if not host.enabled:
            host.skip_reason = "hosts.toml で無効化"
        elif host.skip_reason == "fenced":
            host.skip_reason = None

    ssh_target = ov.get("ssh_target", ov.get("target"))
    distro = ov.get("distro")
    kind = ov.get("kind")

    if isinstance(kind, str) and kind.strip():
        k = kind.strip().lower()
        if k not in VALID_KINDS:
            raise FleetUpdateError(f"未対応の kind です: {kind!r}")
        host.kind = k
    elif ssh_target is not None:
        host.kind = "ssh"
    elif distro is not None:
        host.kind = "wsl"

    if ssh_target is not None:
        host.target = validate_ssh_target(str(ssh_target).strip())
        if host.kind == "ssh":
            host.skip_reason = None if host.enabled else host.skip_reason
    if distro is not None:
        host.distro = validate_wsl_distro(str(distro).strip())
        if host.kind == "wsl":
            host.skip_reason = None if host.enabled else host.skip_reason
    if "branch" in ov and ov["branch"] is not None:
        host.branch = validate_branch(str(ov["branch"]).strip())
    if "exclude_scripts" in ov:
        host.exclude_scripts = _require_bool(ov["exclude_scripts"], "overrides.exclude_scripts")
    if "recycle_idle" in ov:
        host.recycle_idle = _require_bool(ov["recycle_idle"], "overrides.recycle_idle")
    if "repo_path" in ov and ov["repo_path"] is not None:
        if host.kind == "local":
            # ローカルパス（Windows ドライブレター等を含む）は Path 解決を許す
            host.repo_path = str(Path(str(ov["repo_path"]).strip()).expanduser())
        else:
            host.repo_path = validate_repo_path(str(ov["repo_path"]).strip())


def _override_matches(host: HostTarget, ov: dict[str, Any]) -> bool:
    ov_env_id = ov.get("environment_id")
    ov_label = ov.get("label")
    ov_match_name = ov.get("match_name")
    if ov_env_id is not None and host.environment_id is not None and str(ov_env_id) == host.environment_id:
        return True
    if ov_label is not None and host.label is not None and str(ov_label).lower() == host.label.lower():
        return True
    return bool(ov_match_name is not None and str(ov_match_name).lower() == host.name.lower())


def _build_static_host(entry: dict[str, Any], defaults: FleetDefaults) -> HostTarget:
    name = str(entry.get("name") or "").strip()
    if not name:
        raise FleetUpdateError("[[hosts]] エントリには name が必須です")
    raw_kind = str(entry.get("kind") or "ssh").strip().lower()
    if raw_kind not in {"local", "wsl", "ssh"}:
        raise FleetUpdateError(f"静的ホスト {name!r} の kind が不正です: {raw_kind!r}")
    enabled = _require_bool(entry["enabled"], f"hosts[{name}].enabled") if "enabled" in entry else True
    target_val = entry.get("ssh_target", entry.get("target"))
    distro_val = entry.get("distro")

    target: str | None = None
    distro: str | None = None
    if raw_kind == "ssh":
        if not target_val:
            raise FleetUpdateError(f"静的 ssh ホスト {name!r} には target または ssh_target が必須です")
        target = validate_ssh_target(str(target_val).strip())
    elif raw_kind == "wsl":
        if not distro_val:
            raise FleetUpdateError(f"静的 wsl ホスト {name!r} には distro が必須です")
        distro = validate_wsl_distro(str(distro_val).strip())

    branch = (
        validate_branch(str(entry["branch"]).strip())
        if entry.get("branch") is not None
        else defaults.branch
    )
    if entry.get("repo_path") is not None:
        raw_rp = str(entry["repo_path"]).strip()
        repo_path = str(Path(raw_rp).expanduser()) if raw_kind == "local" else validate_repo_path(raw_rp)
    else:
        repo_path = str(ROOT) if raw_kind == "local" else defaults.repo_path
    default_excl = defaults.local_exclude_scripts if raw_kind == "local" else defaults.exclude_scripts
    exclude_scripts = (
        _require_bool(entry["exclude_scripts"], f"hosts[{name}].exclude_scripts")
        if "exclude_scripts" in entry
        else default_excl
    )
    recycle_idle = (
        _require_bool(entry["recycle_idle"], f"hosts[{name}].recycle_idle")
        if "recycle_idle" in entry
        else defaults.recycle_idle
    )

    return HostTarget(
        name=name,
        kind=raw_kind,
        source="static",
        enabled=enabled,
        target=target,
        distro=distro,
        repo_path=repo_path,
        branch=branch,
        exclude_scripts=exclude_scripts,
        recycle_idle=recycle_idle,
        skip_reason=None if enabled else "hosts.toml で無効化",
    )


def discover_hosts(
    *,
    config_path: Path | None = DEFAULT_CONFIG_PATH,
    t3_home: Path | None = None,
    include_local: bool = True,
    is_windows: bool | None = None,
    wsl_distros: Sequence[str] | None = None,
    t3_cli_records: list[dict[str, Any]] | None = None,
    use_t3_cli: bool = True,
) -> tuple[FleetDefaults, list[HostTarget]]:
    """自機＋T3 Code 自動発見＋`hosts.toml` マージ後の対象ホスト一覧を返す。"""
    defaults, overrides, static_entries = load_fleet_config(config_path)
    win = (os.name == "nt") if is_windows is None else is_windows
    distros = list(_list_wsl_distros() if wsl_distros is None else wsl_distros)

    hosts: list[HostTarget] = []
    if include_local:
        local_host = HostTarget(
            name="local",
            kind="local",
            source="local",
            enabled=True,
            repo_path=str(ROOT),
            branch=defaults.branch,
            exclude_scripts=defaults.local_exclude_scripts,
            recycle_idle=defaults.recycle_idle,
        )
        for ov in overrides:
            if _override_matches(local_host, ov):
                _apply_override(local_host, ov)
        hosts.append(local_host)

    # T3 Code 自動発見: CLI 優先、利用不可時は read-only SQLite フォールバック
    discovered_records: list[dict[str, Any]] | None = None
    if t3_cli_records is not None:
        discovered_records = t3_cli_records
    elif use_t3_cli:
        discovered_records = _discover_from_t3_cli()

    if discovered_records is None:
        sqlite_path = _resolve_t3_home(t3_home) / "userdata" / "statev2.sqlite"
        discovered_records = _discover_from_sqlite(sqlite_path)

    for rec in discovered_records:
        target = _classify_discovered_link(rec, is_windows=win, wsl_distros=distros, defaults=defaults)
        for ov in overrides:
            if _override_matches(target, ov):
                _apply_override(target, ov)
        # 既定の local と同じ名前にならないよう安全確認（通常は衝突しない）
        hosts.append(target)

    # 静的 [[hosts]] 追加（同名があれば静的エントリで差し替え）
    existing_by_name = {h.name.lower(): idx for idx, h in enumerate(hosts)}
    for entry in static_entries:
        st_host = _build_static_host(entry, defaults)
        key = st_host.name.lower()
        if key in existing_by_name:
            hosts[existing_by_name[key]] = st_host
        else:
            existing_by_name[key] = len(hosts)
            hosts.append(st_host)

    return defaults, hosts


def _remote_repo_expr(repo_path: str) -> str:
    """`~/` 展開を安全に保ちつつ POSIX シェルで repo パスを組み立てる。"""
    validated = validate_repo_path(repo_path)
    if validated == "~":
        return '"$HOME"'
    if validated.startswith("~/"):
        rest = validated[2:]
        return '"$HOME"/' + shlex.quote(rest)
    return shlex.quote(validated)


def _build_remote_update_shell_script(
    *,
    repo_path: str,
    branch: str | None,
    dry_run: bool,
    exclude_scripts: bool,
    apply_timeout: int | None = None,
) -> str:
    """WSL / SSH 側で `chezmoi_safe_update.py update` を安全に呼ぶ POSIX シェル文字列を生成する。"""
    repo_expr = _remote_repo_expr(repo_path)
    args: list[str] = ["update"]
    if branch:
        args.extend(["--branch", validate_branch(branch)])
    if exclude_scripts:
        args.append("--exclude-scripts")
    if dry_run:
        args.append("--dry-run")
    elif apply_timeout is not None and apply_timeout > 0:
        args.extend(["--apply-timeout", str(int(apply_timeout))])
    quoted_args = " ".join(shlex.quote(a) for a in args)
    # ログインシェルで解決済みの実体バイナリ（mise/installs 等）を優先しつつ、shims は末尾フォールバックに置く
    return (
        'export PATH="$HOME/.local/bin:$PATH:$HOME/.local/share/mise/shims"; '
        f"REPO={repo_expr}; "
        'SCRIPT="$REPO/scripts/chezmoi_safe_update.py"; '
        'if [ ! -f "$SCRIPT" ]; then echo "script not found: $SCRIPT" >&2; exit 127; fi; '
        "if command -v uv >/dev/null 2>&1; then "
        f'exec uv run --no-project python "$SCRIPT" {quoted_args}; '
        "elif command -v python3 >/dev/null 2>&1; then "
        f'exec python3 "$SCRIPT" {quoted_args}; '
        "else echo 'python3/uv not found in PATH' >&2; exit 127; fi"
    )


def _build_remote_recycle_shell_script() -> str:
    """WSL / SSH 側で `t3 environment recycle-idle --json` を実行する POSIX シェル文字列を生成する。"""
    return (
        'export PATH="$HOME/.local/bin:$PATH:$HOME/.local/share/mise/shims"; '
        "if ! command -v t3 >/dev/null 2>&1; then echo 'T3_NOT_FOUND' >&2; exit 127; fi; "
        "exec t3 environment recycle-idle --json"
    )


def _format_ssh_destination(target: str) -> str:
    """`validate_ssh_target` 済み文字列を ssh CLI の宛先形式へ整形する（`[ipv6]` → `ipv6`）。"""
    validated = validate_ssh_target(target)
    if "@" in validated:
        user, host = validated.split("@", 1)
        if host.startswith("[") and host.endswith("]"):
            return f"{user}@{host[1:-1]}"
        return validated
    if validated.startswith("[") and validated.endswith("]"):
        return validated[1:-1]
    return validated


def build_update_command(
    host: HostTarget,
    *,
    branch: str | None,
    dry_run: bool,
    exclude_scripts: bool,
    apply_timeout: int | None = None,
    ssh_connect_timeout: int = DEFAULT_SSH_CONNECT_TIMEOUT,
) -> list[str]:
    """ホスト種別に応じた安全な update 実行コマンド（引数リスト・shell=False）を構築する。"""
    effective_branch = validate_branch(branch) if branch else (validate_branch(host.branch) if host.branch else None)
    if host.kind == "local":
        base_repo = Path(host.repo_path) if host.repo_path else ROOT
        script_path = base_repo / "scripts" / "chezmoi_safe_update.py"
        cmd = [sys.executable, str(script_path), "update"]
        if effective_branch:
            cmd.extend(["--branch", effective_branch])
        if exclude_scripts:
            cmd.append("--exclude-scripts")
        if dry_run:
            cmd.append("--dry-run")
        elif apply_timeout is not None and apply_timeout > 0:
            cmd.extend(["--apply-timeout", str(int(apply_timeout))])
        return cmd

    if host.kind == "wsl":
        distro = validate_wsl_distro(host.distro or "")
        repo_path = validate_repo_path(host.repo_path or DEFAULT_REMOTE_REPO_PATH)
        shell_cmd = _build_remote_update_shell_script(
            repo_path=repo_path,
            branch=effective_branch,
            dry_run=dry_run,
            exclude_scripts=exclude_scripts,
            apply_timeout=apply_timeout,
        )
        return ["wsl.exe", "-d", distro, "--cd", "~", "-e", "bash", "-lc", shell_cmd]

    if host.kind == "ssh":
        target = _format_ssh_destination(host.target or "")
        repo_path = validate_repo_path(host.repo_path or DEFAULT_REMOTE_REPO_PATH)
        shell_cmd = _build_remote_update_shell_script(
            repo_path=repo_path,
            branch=effective_branch,
            dry_run=dry_run,
            exclude_scripts=exclude_scripts,
            apply_timeout=apply_timeout,
        )
        remote_bash = f"bash -lc {shlex.quote(shell_cmd)}"
        return [
            "ssh",
            "-n",
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={int(ssh_connect_timeout)}",
            target,
            "--",
            remote_bash,
        ]

    raise FleetUpdateError(f"実行できないホスト種別です: {host.name} ({host.kind})")


def build_recycle_command(
    host: HostTarget,
    *,
    ssh_connect_timeout: int = DEFAULT_SSH_CONNECT_TIMEOUT,
) -> list[str]:
    """ホスト種別に応じた `t3 environment recycle-idle --json` コマンドを構築する。"""
    if host.kind == "local":
        t3_bin = shutil.which("t3") or "t3"
        return [t3_bin, "environment", "recycle-idle", "--json"]
    if host.kind == "wsl":
        distro = validate_wsl_distro(host.distro or "")
        return ["wsl.exe", "-d", distro, "--cd", "~", "-e", "bash", "-lc", _build_remote_recycle_shell_script()]
    if host.kind == "ssh":
        target = _format_ssh_destination(host.target or "")
        remote_bash = f"bash -lc {shlex.quote(_build_remote_recycle_shell_script())}"
        return [
            "ssh",
            "-n",
            "-o",
            "BatchMode=yes",
            "-o",
            f"ConnectTimeout={int(ssh_connect_timeout)}",
            target,
            "--",
            remote_bash,
        ]
    raise FleetUpdateError(f"recycle できないホスト種別です: {host.name} ({host.kind})")


def parse_json_from_output(text: str) -> dict[str, Any] | None:
    """標準出力（前後にログ行が混ざる可能性あり）から最後の JSON オブジェクトを抽出する。"""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # プロファイル出力等が先頭に混ざった場合に備え、末尾から JSON オブジェクト開始位置を探索する
    decoder = json.JSONDecoder()
    for idx in range(len(stripped) - 1, -1, -1):
        if stripped[idx] != "{":
            continue
        try:
            obj, end = decoder.raw_decode(stripped, idx)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and not stripped[end:].strip():
            return obj
    return None


def interpret_recycle_process(proc: subprocess.CompletedProcess[str]) -> RecycleResult:
    """`t3 environment recycle-idle --json` の実行結果を構造化＋優雅にフォールバック分類する。"""
    combined = f"{proc.stdout}\n{proc.stderr}".strip()
    low = combined.lower()

    if proc.returncode == 127 or "t3_not_found" in low or "os error:" in low or "command not found" in low:
        return RecycleResult(status="unsupported", detail="t3 CLI が見つかりません")

    data = parse_json_from_output(proc.stdout)
    if proc.returncode == 0 and isinstance(data, dict) and isinstance(data.get("results"), list):
        results = [r for r in data["results"] if isinstance(r, dict)]
        recycled = sum(int(r.get("recycledSessionCount", 0) or 0) for r in results)
        unloaded = sum(int(r.get("unloadedThreadCount", 0) or 0) for r in results)
        busy = sum(int(r.get("skippedBusyCount", 0) or 0) for r in results)
        pending = sum(int(r.get("skippedPendingRequestCount", 0) or 0) for r in results)
        bg = sum(int(r.get("skippedBackgroundWorkCount", 0) or 0) for r in results)
        non_resumable = sum(int(r.get("skippedNonResumableCount", 0) or 0) for r in results)
        refreshed = any(bool(r.get("refreshedProviders")) for r in results) if results else None
        errors = [str(r.get("error")) for r in results if not r.get("ok", True) and r.get("error")]
        if errors or any(r.get("ok") is False for r in results):
            err_msg = "; ".join(errors) if errors else "recycle-idle returned ok=false"
            return RecycleResult(
                status="failed",
                recycled_sessions=recycled,
                unloaded_threads=unloaded,
                skipped_busy=busy,
                skipped_pending_request=pending,
                skipped_background_work=bg,
                skipped_non_resumable=non_resumable,
                refreshed_providers=refreshed,
                detail=err_msg[:300],
            )
        return RecycleResult(
            status="ok",
            recycled_sessions=recycled,
            unloaded_threads=unloaded,
            skipped_busy=busy,
            skipped_pending_request=pending,
            skipped_background_work=bg,
            skipped_non_resumable=non_resumable,
            refreshed_providers=refreshed,
        )

    # 旧版 t3 でサブコマンド未対応
    unsupported_markers = (
        "unknown command",
        "unknown subcommand",
        "unrecognized command",
        "unrecognized option",
        "invalid command",
        "no such command",
        "unexpected argument",
    )
    if any(m in low for m in unsupported_markers):
        return RecycleResult(status="unsupported", detail="旧版 t3 のため recycle-idle 未対応")

    # T3 サーバ未起動・接続拒否
    not_running_markers = (
        "econnrefused",
        "connection refused",
        "not running",
        "server is not running",
        "failed to connect",
        "no active server",
        "could not connect",
    )
    if any(m in low for m in not_running_markers):
        return RecycleResult(status="not_running", detail="T3 Code サーバが起動していません")

    detail = (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")[:300]
    return RecycleResult(status="failed", detail=detail)


def execute_host_update(
    host: HostTarget,
    *,
    branch_override: str | None,
    dry_run: bool,
    include_scripts: bool,
    local_exclude_scripts: bool,
    no_recycle: bool,
    timeout: int,
) -> HostExecutionResult:
    """1 ホスト分の更新と（成功時の）idle セッション再読込を実行する。"""
    effective_branch = branch_override or host.branch
    if not host.enabled:
        return HostExecutionResult(
            name=host.name,
            kind=host.kind,
            source=host.source,
            status="skipped_disabled",
            ok=True,
            branch=effective_branch,
            error=host.skip_reason or "disabled",
        )
    if host.kind == "unresolved":
        return HostExecutionResult(
            name=host.name,
            kind=host.kind,
            source=host.source,
            status="skipped_unresolved",
            ok=True,
            branch=effective_branch,
            error=host.skip_reason or "接続先を自動導出できませんでした",
        )

    if host.kind == "local":
        exclude_scripts = True if local_exclude_scripts else (False if include_scripts else host.exclude_scripts)
    else:
        exclude_scripts = False if include_scripts else host.exclude_scripts

    inner_apply_timeout = None if dry_run else compute_inner_apply_timeout(timeout)
    try:
        cmd = build_update_command(
            host,
            branch=effective_branch,
            dry_run=dry_run,
            exclude_scripts=exclude_scripts,
            apply_timeout=inner_apply_timeout,
        )
    except FleetUpdateError as exc:
        return HostExecutionResult(
            name=host.name,
            kind=host.kind,
            source=host.source,
            status="failed",
            ok=False,
            branch=effective_branch,
            error=str(exc),
        )

    proc = _run(cmd, timeout=timeout)
    payload = parse_json_from_output(proc.stdout)
    err_payload = parse_json_from_output(proc.stderr) if payload is None else None
    parsed = payload if payload is not None else err_payload

    pending_scripts_raw = parsed.get("pending_scripts") if isinstance(parsed, dict) else None
    pending_scripts = (
        [str(item) for item in pending_scripts_raw]
        if isinstance(pending_scripts_raw, list)
        else []
    )
    warnings_raw = parsed.get("warnings") if isinstance(parsed, dict) else None
    warnings = (
        [str(item) for item in warnings_raw if str(item).strip()]
        if isinstance(warnings_raw, list)
        else []
    )
    from_sha = str(parsed["from_sha"]) if isinstance(parsed, dict) and parsed.get("from_sha") else None
    to_sha = str(parsed["to_sha"]) if isinstance(parsed, dict) and parsed.get("to_sha") else None
    already_up_to_date = (
        bool(parsed["already_up_to_date"])
        if isinstance(parsed, dict) and "already_up_to_date" in parsed
        else (from_sha is not None and to_sha is not None and from_sha == to_sha)
    )
    rolled_back = (
        bool(parsed["rolled_back"])
        if isinstance(parsed, dict) and "rolled_back" in parsed
        else None
    )
    side_effect_warning = (
        str(parsed["side_effect_warning"])
        if isinstance(parsed, dict) and parsed.get("side_effect_warning")
        else None
    )

    update_ok = proc.returncode == 0 and isinstance(parsed, dict) and parsed.get("ok") is True
    if not update_ok:
        err_msg: str
        if proc.returncode == 124 and parsed is None:
            err_msg = (
                f"外側タイムアウト（{timeout}s）で中断されたため状態不明です。"
                "対象ホストで chezmoi_safe_update.py status を確認してください。"
            )
        elif isinstance(parsed, dict):
            err_msg = str(
                parsed.get("reason")
                or parsed.get("error")
                or ("; ".join(str(x) for x in parsed.get("failed_steps", [])) if parsed.get("failed_steps") else "")
                or f"update failed (exit {proc.returncode})"
            )
        else:
            err_msg = _extract_non_json_error(proc.stderr, proc.stdout, proc.returncode)
        return HostExecutionResult(
            name=host.name,
            kind=host.kind,
            source=host.source,
            status="failed",
            ok=False,
            branch=effective_branch,
            from_sha=from_sha,
            to_sha=to_sha,
            already_up_to_date=already_up_to_date,
            rolled_back=rolled_back,
            pending_scripts=pending_scripts,
            warnings=warnings,
            side_effect_warning=side_effect_warning,
            error=err_msg,
        )

    if dry_run:
        return HostExecutionResult(
            name=host.name,
            kind=host.kind,
            source=host.source,
            status="dry_run_ok",
            ok=True,
            branch=effective_branch,
            from_sha=from_sha,
            to_sha=to_sha,
            already_up_to_date=already_up_to_date,
            pending_scripts=pending_scripts,
            warnings=warnings,
            recycle=RecycleResult(status="skipped", detail="dry-run"),
        )

    # 更新成功かつ recycle 有効なら、そのホスト自身で `t3 environment recycle-idle --json` を実行する
    if no_recycle or not host.recycle_idle:
        recycle = RecycleResult(status="skipped", detail="disabled")
    else:
        try:
            recycle_cmd = build_recycle_command(host)
        except FleetUpdateError as exc:
            recycle = RecycleResult(status="failed", detail=str(exc))
        else:
            r_proc = _run(recycle_cmd, timeout=min(timeout, 120))
            recycle = interpret_recycle_process(r_proc)

    return HostExecutionResult(
        name=host.name,
        kind=host.kind,
        source=host.source,
        status="ok",
        ok=True,
        branch=effective_branch,
        from_sha=from_sha,
        to_sha=to_sha,
        already_up_to_date=already_up_to_date,
        rolled_back=False,
        pending_scripts=pending_scripts,
        warnings=warnings,
        side_effect_warning=side_effect_warning,
        recycle=recycle,
    )


_PROGRESS_LINE_PREFIXES = (
    "[safe-update",
    "[preflight",
    "[fallback",
    "[rollback",
    "[init]",
    "[apply]",
)


def _extract_non_json_error(stderr: str, stdout: str, returncode: int, *, max_chars: int = 400) -> str:
    """JSON 出力がない失敗時に、進捗ログを除いた末尾から実エラー本文を抽出する。"""
    raw = stderr.strip() or stdout.strip()
    if not raw:
        return f"exit {returncode}"
    filtered = [ln for ln in raw.splitlines() if not ln.lstrip().startswith(_PROGRESS_LINE_PREFIXES)]
    candidate = "\n".join(filtered).strip() or raw
    if len(candidate) <= max_chars:
        return candidate
    return candidate[-max_chars:]


def _emit_fleet_progress(enabled: bool, line: str) -> None:
    if not enabled:
        return
    with contextlib.suppress(OSError, ValueError):
        print(line, file=sys.stderr, flush=True)


def _format_fleet_status_ja(result: HostExecutionResult) -> str:
    if result.status == "ok":
        return "更新完了 (最新)" if result.already_up_to_date else f"更新完了 ({_short_sha(result.from_sha)}->{_short_sha(result.to_sha)})"
    if result.status == "dry_run_ok":
        return "dry-run 合格"
    if result.status == "skipped_unresolved":
        return "スキップ (未解決)"
    if result.status == "skipped_disabled":
        return "スキップ (無効)"
    rb = " / ロールバック済み" if result.rolled_back else ""
    err = (result.error or "").splitlines()[0][:60] if result.error else "failed"
    return f"失敗{rb}: {err}"


def run_fleet_update(
    hosts: Sequence[HostTarget],
    *,
    branch_override: str | None = None,
    dry_run: bool = False,
    include_scripts: bool = False,
    local_exclude_scripts: bool = False,
    no_recycle: bool = False,
    max_workers: int = DEFAULT_MAX_WORKERS,
    timeout: int = DEFAULT_TIMEOUT,
    progress: bool = False,
    heartbeat_sec: float | None = None,
) -> list[HostExecutionResult]:
    """全ホストを並列実行し、入力順を保った結果リストを返す（1 台失敗しても他ホストは完走する）。"""
    if not hosts:
        return []
    workers = max(1, min(int(max_workers), len(hosts)))
    total = len(hosts)
    hb = DEFAULT_HEARTBEAT_SECONDS if heartbeat_sec is None else heartbeat_sec
    results_by_idx: dict[int, HostExecutionResult] = {}
    started_all = time.monotonic()
    last_emit = started_all

    if progress:
        mode_label = "dry-run 確認" if dry_run else "更新"
        host_names = ", ".join(h.name for h in hosts)
        _emit_fleet_progress(
            progress,
            f"[fleet-update] 対象ホスト {total} 件の{mode_label}を開始します (並列数={workers}: {host_names})...",
        )

    def _run_one(target_host: HostTarget) -> tuple[HostExecutionResult, float]:
        t0 = time.monotonic()
        res = execute_host_update(
            target_host,
            branch_override=branch_override,
            dry_run=dry_run,
            include_scripts=include_scripts,
            local_exclude_scripts=local_exclude_scripts,
            no_recycle=no_recycle,
            timeout=timeout,
        )
        return res, time.monotonic() - t0

    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {executor.submit(_run_one, host): idx for idx, host in enumerate(hosts)}
        pending = set(future_map.keys())
        completed_count = 0
        poll_slice = min(0.5, hb / 2) if (progress and hb > 0) else None
        if poll_slice is not None:
            poll_slice = max(0.05, poll_slice)

        while pending:
            done, pending = wait(pending, timeout=poll_slice, return_when=FIRST_COMPLETED)
            for future in done:
                idx = future_map[future]
                host = hosts[idx]
                try:
                    res, elapsed = future.result()
                except Exception as exc:
                    res = HostExecutionResult(
                        name=host.name,
                        kind=host.kind,
                        source=host.source,
                        status="failed",
                        ok=False,
                        branch=branch_override or host.branch,
                        error=f"unexpected error: {exc}",
                    )
                    elapsed = time.monotonic() - started_all
                results_by_idx[idx] = res
                completed_count += 1
                if progress:
                    last_emit = time.monotonic()
                    _emit_fleet_progress(
                        progress,
                        f"[fleet-update {completed_count}/{total}] {res.name} ({res.kind}): "
                        f"{_format_fleet_status_ja(res)} ({elapsed:.1f}s)",
                    )

            if progress and pending and hb > 0:
                now = time.monotonic()
                if now - last_emit >= hb:
                    last_emit = now
                    remaining_names = [hosts[future_map[f]].name for f in pending]
                    _emit_fleet_progress(
                        progress,
                        f"[fleet-update] 実行中... (完了 {completed_count}/{total}, "
                        f"残り: {', '.join(remaining_names)}, 経過 {int(now - started_all)}s)",
                    )

    if progress:
        ok_count = sum(1 for r in results_by_idx.values() if r.ok)
        fail_count = total - ok_count
        _emit_fleet_progress(
            progress,
            f"[fleet-update 完了] 全 {total} 件完了 (成功/スキップ={ok_count}, 失敗={fail_count}, "
            f"合計 {time.monotonic() - started_all:.1f}s)",
        )

    return [results_by_idx[i] for i in range(len(hosts))]


def _filter_hosts(hosts: Sequence[HostTarget], selected_names: Sequence[str] | None) -> list[HostTarget]:
    if not selected_names:
        return list(hosts)
    wanted = {n.strip().lower() for n in selected_names if n.strip()}
    matched = [
        h
        for h in hosts
        if h.name.lower() in wanted
        or (h.label and h.label.lower() in wanted)
        or (h.environment_id and h.environment_id.lower() in wanted)
    ]
    found_keys = set()
    for h in matched:
        found_keys.add(h.name.lower())
        if h.label:
            found_keys.add(h.label.lower())
        if h.environment_id:
            found_keys.add(h.environment_id.lower())
    missing = sorted(wanted - found_keys)
    if missing:
        raise FleetUpdateError(f"指定されたホストが見つかりません: {', '.join(missing)}")
    return matched


def _short_sha(sha: str | None) -> str:
    return sha[:8] if sha else "-"


def _format_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    header_line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    sep_line = "  ".join("-" * widths[i] for i in range(len(headers)))
    body = ["  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)) for row in rows]
    return "\n".join([header_line, sep_line, *body])


def format_discover_table(hosts: Sequence[HostTarget]) -> str:
    headers = ("HOST", "KIND", "SOURCE", "TARGET/DISTRO", "BRANCH", "SCRIPTS", "RECYCLE", "NOTE")
    rows: list[list[str]] = []
    for h in hosts:
        dest = h.target or h.distro or (h.repo_path if h.kind == "local" else "-") or "-"
        note = h.skip_reason or ("expired" if h.expired else ("ok" if h.enabled else "disabled"))
        rows.append(
            [
                h.name,
                h.kind,
                h.source,
                dest,
                h.branch or "(default)",
                "exclude" if h.exclude_scripts else "include",
                "on" if h.recycle_idle else "off",
                note,
            ]
        )
    return _format_table(headers, rows)


def format_update_table(results: Sequence[HostExecutionResult]) -> str:
    headers = ("HOST", "KIND", "BRANCH", "RESULT / SHA", "PENDING_SCRIPTS", "WARNINGS", "RECYCLE")
    rows: list[list[str]] = []
    for r in results:
        if r.status in {"ok", "dry_run_ok"}:
            sha_part = (
                f"{_short_sha(r.to_sha)} (up-to-date)"
                if r.already_up_to_date
                else f"{_short_sha(r.from_sha)}->{_short_sha(r.to_sha)}"
            )
            res_str = f"{r.status}: {sha_part}"
        elif r.status == "failed":
            rb = " [rolled-back]" if r.rolled_back else ""
            res_str = f"FAILED{rb}: {(r.error or '')[:60]}"
        else:
            res_str = f"{r.status}: {(r.error or '')[:60]}"

        if r.recycle.status == "ok":
            rec_str = f"ok (recycled={r.recycle.recycled_sessions}, busy={r.recycle.skipped_busy})"
        elif r.recycle.detail:
            rec_str = f"{r.recycle.status} ({r.recycle.detail[:40]})"
        else:
            rec_str = r.recycle.status

        rows.append(
            [
                r.name,
                r.kind,
                r.branch or "(default)",
                res_str,
                str(len(r.pending_scripts)),
                str(len(r.warnings)),
                rec_str,
            ]
        )
    return _format_table(headers, rows)


def _cmd_discover(args: argparse.Namespace) -> int:
    _defaults, hosts = discover_hosts(
        config_path=args.config,
        include_local=not args.no_local,
    )
    hosts = _filter_hosts(hosts, args.host)
    if args.json:
        print(json.dumps({"hosts": [asdict(h) for h in hosts]}, ensure_ascii=False, indent=2))
    else:
        print(format_discover_table(hosts))
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    branch_override = validate_branch(args.branch) if args.branch else None
    defaults, hosts = discover_hosts(
        config_path=args.config,
        include_local=not args.no_local,
    )
    hosts = _filter_hosts(hosts, args.host)
    max_workers = args.max_workers if args.max_workers is not None else defaults.max_workers
    timeout = args.timeout if args.timeout is not None else defaults.timeout
    if max_workers <= 0:
        raise FleetUpdateError("--max-workers は正の整数を指定してください")
    if timeout <= 0:
        raise FleetUpdateError("--timeout は正の整数を指定してください")

    results = run_fleet_update(
        hosts,
        branch_override=branch_override,
        dry_run=args.dry_run,
        include_scripts=args.include_scripts,
        local_exclude_scripts=args.exclude_scripts,
        no_recycle=args.no_recycle,
        max_workers=max_workers,
        timeout=timeout,
        progress=not getattr(args, "quiet", False),
    )
    overall_ok = all(r.ok for r in results)

    if args.json:
        print(
            json.dumps(
                {
                    "ok": overall_ok,
                    "dry_run": args.dry_run,
                    "results": [asdict(r) for r in results],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(format_update_table(results))
        unresolved = [r.name for r in results if r.status == "skipped_unresolved"]
        if unresolved:
            print(
                f"\n[NOTE] 未解決ホスト {len(unresolved)} 件 ({', '.join(unresolved)}) をスキップしました。"
                f" 対象に含めるには {args.config} の [[overrides]] で ssh_target または distro を指定してください。"
            )
        for r in results:
            for warn in r.warnings:
                print(f"\n[ADVISORY:{r.name}] {warn}", file=sys.stderr)
            if r.side_effect_warning:
                print(f"\n[WARNING:{r.name}] {r.side_effect_warning}", file=sys.stderr)
            if r.pending_scripts and args.dry_run:
                print(f"\n[pending_scripts:{r.name}] {', '.join(r.pending_scripts)}")

    return 0 if overall_ok else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="T3 Code リンク環境を自動発見し全ホストを並列安全更新・idle セッション再読込する CLI"
    )
    sub = parser.add_subparsers(dest="cmd")

    p_disc = sub.add_parser("discover", help="自動発見＋hosts.toml マージ後の対象ホスト一覧を表示する")
    p_disc.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="hosts.toml のパス")
    p_disc.add_argument("--host", action="append", default=None, help="表示対象ホストを絞る（複数指定可）")
    p_disc.add_argument("--no-local", action="store_true", help="自機（local）を除外する")
    p_disc.add_argument("--json", action="store_true", help="構造化 JSON で出力する")
    p_disc.set_defaults(func=_cmd_discover)

    p_up = sub.add_parser("update", help="全対象ホストで chezmoi_safe_update.py を並列実行する（既定）")
    p_up.add_argument("--dry-run", action="store_true", help="各ホストで --dry-run のみ実行する（無破壊）")
    p_up.add_argument("--branch", default=None, help="全ホストの追従ブランチを一時上書きする")
    p_up.add_argument("--host", action="append", default=None, help="対象ホストを絞る（複数指定可）")
    scripts_grp = p_up.add_mutually_exclusive_group()
    scripts_grp.add_argument(
        "--include-scripts",
        action="store_true",
        help="リモート / WSL でも --exclude-scripts を外して scripts を実行する",
    )
    scripts_grp.add_argument(
        "--exclude-scripts",
        action="store_true",
        help="ローカルホストでも --exclude-scripts を付与する",
    )
    p_up.add_argument("--no-recycle", action="store_true", help="更新後の t3 environment recycle-idle をスキップする")
    p_up.add_argument("--no-local", action="store_true", help="自機（local）を除外する")
    p_up.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="hosts.toml のパス")
    p_up.add_argument("--max-workers", type=int, default=None, help=f"並列数（既定 {DEFAULT_MAX_WORKERS}）")
    p_up.add_argument("--timeout", type=int, default=None, help=f"ホストあたりのタイムアウト秒数（既定 {DEFAULT_TIMEOUT}）")
    p_up.add_argument("-q", "--quiet", action="store_true", help="標準エラーへの日本語進捗出力を抑止する")
    p_up.add_argument("--json", action="store_true", help="構造化 JSON で出力する")
    p_up.set_defaults(func=_cmd_update)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # サブコマンド省略時は update を既定にする（ただし --help / -h はそのまま parser へ渡す）
    if not raw_argv or (raw_argv[0] not in {"discover", "update", "-h", "--help"}):
        raw_argv = ["update", *raw_argv]

    parser = _build_parser()
    parsed = parser.parse_args(raw_argv)
    try:
        return int(parsed.func(parsed))
    except FleetUpdateError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
