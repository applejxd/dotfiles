#!/usr/bin/env python3
"""ローカル Docker 上で専用 Gitea を無人起動・並列リモート構成・全スモーク検証・片付けするハーネス CLI。

エージェントが人間操作（Web 初期設定・パスワード変更・tachy init --apply・~/.config/ai-pr/ 変更）を
一切要求せず、GitHub 等をメイン remote (origin) とするリポジトリに第 2 remote (gitea) を並走させた構成の
起動・ユーザー/Bot 作成・pre-receive hook 配置・Branch Protection 適用・E2E スモークを一貫実行できる。

サブコマンド:
- up      : Gitea Docker コンテナを INSTALL_LOCK=true で無人起動し、owner と ai-bot を作成して接続プロファイルを生成
- attach  : 既存 Git リポジトリへ第 2 remote (既定: gitea) を追加し、Gitea 側リポ・hook・CODEOWNERS・保護ルールを整える
- smoke   : 一時デュアルリモート環境（origin=GitHub 模擬 + gitea=実 Gitea コンテナ）を作り、tachy の全境界を無人 E2E 検証する
- down    : Gitea コンテナと一時ディレクトリを安全に停止・削除する

標準ライブラリのみ（Python 3.11+）。本番の ~/.config/ai-pr/ や ~/.config/gitea-cli/ には一切触れない。
"""

from __future__ import annotations

import argparse
import fnmatch
import http.client
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

# test/helpers/ へ移設済み（ADR-0048）。被テスト側のスクリプトと assets は ai-pr-pipeline スキルの source にある。
REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline"
SCRIPT_DIR = SKILL_DIR / "scripts"
AI_PR_CLI = SCRIPT_DIR / "ai_pr_cli.py"
PRE_RECEIVE_HOOK = SKILL_DIR / "assets" / "pre-receive-block-workflows.sh"

DEFAULT_IMAGE = "docker.gitea.com/gitea:28.4.0"
DEFAULT_CONTAINER_PREFIX = "tachy-gitea"
SANDBOX_LABEL_KEY = "io.dotfiles.tachy-gitea-sandbox"
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
VALID_SANDBOX_PROFILES = ("sterile", "raw-data", "daemon", "scheduled")
VALID_SURPRISE_MODES = ("off", "observe", "enforce")


def _load_sibling_module(mod_name: str, filename: str):
    existing = sys.modules.get(mod_name)
    if existing is not None:
        return existing
    mod_path = SCRIPT_DIR / filename
    spec = importlib.util.spec_from_file_location(mod_name, mod_path)
    if spec is None or spec.loader is None:
        raise GiteaSandboxError(f"{filename} を読み込めません: {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class GiteaSandboxError(RuntimeError):
    """gitea_sandbox 実行時のエラー。"""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


# 企業プロキシ (HTTP_PROXY 等) 環境でも 127.0.0.1 宛のトークン付き通信が外部プロキシへ流れないよう ProxyHandler({}) を固定
_HTTP_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler)


def _force_rmtree(path: Path) -> None:
    """Windows の .git 内読み取り専用オブジェクトも含めて確実に削除する。"""
    if not path.exists():
        return

    def _onexc(func, target_path, _exc):
        try:
            os.chmod(target_path, stat.S_IWRITE)
            func(target_path)
        except OSError:
            pass

    shutil.rmtree(path, onexc=_onexc)


def _ensure_loopback_url(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost"):
        raise GiteaSandboxError(f"gitea_sandbox はローカルループバック (127.0.0.1 / localhost) 専用です: {url!r}")
    return cleaned


def _validate_name(value: str, label: str) -> str:
    cleaned = value.strip()
    if not SAFE_NAME_RE.match(cleaned) or ".." in cleaned or cleaned.endswith("."):
        raise GiteaSandboxError(f"{label} の形式が不正です（英数字と ._- のみ）: {value!r}")
    return cleaned


def _validate_ref(value: str, label: str) -> str:
    cleaned = value.strip()
    if not SAFE_REF_RE.match(cleaned) or ".." in cleaned or cleaned.endswith("."):
        raise GiteaSandboxError(f"{label} の形式が不正です: {value!r}")
    return cleaned


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _run(
    cmd: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    check: bool = True,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        list(cmd),
        cwd=cwd,
        env=env,
        input=input_text.encode("utf-8") if input_text is not None else None,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    stdout_str = proc.stdout.decode("utf-8", errors="replace")
    stderr_str = proc.stderr.decode("utf-8", errors="replace")
    completed = subprocess.CompletedProcess(proc.args, proc.returncode, stdout_str, stderr_str)
    if check and completed.returncode != 0:
        detail = (stderr_str.strip() or stdout_str.strip())[:500]
        raise GiteaSandboxError(f"コマンド失敗 (exit {completed.returncode}): {' '.join(cmd[:4])} ...\n{detail}")
    return completed


def _ensure_docker_available() -> list[str]:
    docker = shutil.which("docker")
    if docker:
        probe = _run([docker, "info", "--format", "{{.ServerVersion}}"], check=False, timeout=20)
        if probe.returncode == 0:
            return [docker]
    if os.name == "nt":
        wsl = shutil.which("wsl.exe") or shutil.which("wsl")
        if wsl:
            probe_wsl = _run([wsl, "--", "docker", "info", "--format", "{{.ServerVersion}}"], check=False, timeout=20)
            if probe_wsl.returncode == 0:
                return [wsl, "--", "docker"]
    raise GiteaSandboxError("Docker デーモンに接続できません（PATH 上の docker または WSL 内の docker を確認してください）。")


def _http_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    body: object | None = None,
    timeout: float = 15.0,
) -> tuple[int, object]:
    _ensure_loopback_url(url)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": "tachy-gitea-sandbox"}
    if token:
        headers["Authorization"] = f"token {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _HTTP_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            payload = json.loads(raw) if raw.strip() else {}
            return int(resp.status), payload
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", errors="replace")
        try:
            err_payload: object = json.loads(raw_err) if raw_err.strip() else {}
        except json.JSONDecodeError:
            err_payload = {"raw": raw_err[:400]}
        return int(exc.code), err_payload
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        raise GiteaSandboxError(f"HTTP 通信失敗 ({method} {url}): {exc}") from None


def _wait_gitea_ready(base_url: str, *, timeout_sec: float = 90.0) -> str:
    deadline = time.monotonic() + timeout_sec
    last_err = ""
    while time.monotonic() < deadline:
        try:
            code, data = _http_json("GET", f"{base_url}/api/v1/version", timeout=3.0)
            if code == 200 and isinstance(data, dict) and data.get("version"):
                return str(data["version"])
            last_err = f"HTTP {code}: {data}"
        except GiteaSandboxError as exc:
            last_err = str(exc)
        time.sleep(1.0)
    raise GiteaSandboxError(f"Gitea の起動待機がタイムアウトしました ({base_url}): {last_err}")


def _detect_container_exec_context(docker_cmd: Sequence[str], container: str) -> tuple[str, str]:
    """公式イメージ (git / /data/gitea/conf/app.ini) と rootless イメージ (1000 / /etc/gitea/app.ini) の両方を自動判別する。"""
    id_git = _run([*docker_cmd, "exec", container, "id", "-u", "git"], check=False, timeout=15)
    user = "git" if id_git.returncode == 0 else "1000"
    cfg = "/data/gitea/conf/app.ini"
    for cand in ("/data/gitea/conf/app.ini", "/etc/gitea/app.ini"):
        chk = _run([*docker_cmd, "exec", container, "test", "-f", cand], check=False, timeout=15)
        if chk.returncode == 0:
            cfg = cand
            break
    return user, cfg


def build_gitea_admin_user_commands(
    *,
    container_name: str,
    exec_user: str,
    config_path: str,
    owner_user: str,
    owner_password: str,
    bot_user: str,
) -> dict[str, list[str]]:
    """Gitea v28+ で失敗しない `docker exec` 以降のユーザー・Bot 作成および PAT 発行引数リストを組み立てる（単体テスト対象）。

    - `docker exec -u <exec_user> <container> gitea --config <config_path> ...` の語順を厳守する
      （`-u` を `<container>` の後ろに置くとコンテナ内コマンド名として解釈されて失敗する）。
    - root で `gitea admin` を走らせると拒否されるため必ず `-u <exec_user>` と `--config <config_path>` を付ける。
    - 人間管理者 (`--admin`) には `--password` と `--must-change-password=false` を明示する
      （省略すると初回パスワード変更待ちになり API 呼び出しが 403 で弾かれる）。
    - Bot (`--user-type Bot`) にはパスワード系フラグ（`--password` / `--random-password` /
      `--must-change-password`）を一切付けない（付けると CLI がエラー終了する）。
    """
    cname = _validate_name(container_name, "container_name")
    clean_owner = _validate_name(owner_user, "owner")
    clean_bot = _validate_name(bot_user, "bot_user")
    exec_prefix = ["exec", "-u", exec_user, cname, "gitea", "--config", config_path, "admin", "user"]
    return {
        "create_owner": [
            *exec_prefix,
            "create",
            "--admin",
            "--username",
            clean_owner,
            "--password",
            owner_password,
            "--email",
            f"{clean_owner}@local.invalid",
            "--must-change-password=false",
        ],
        "token_owner": [
            *exec_prefix,
            "generate-access-token",
            "--username",
            clean_owner,
            "--token-name",
            f"owner-{secrets.token_hex(3)}",
            "--scopes",
            "all",
            "--raw",
        ],
        "create_bot": [
            *exec_prefix,
            "create",
            "--user-type",
            "Bot",
            "--username",
            clean_bot,
            "--email",
            f"{clean_bot}@local.invalid",
            "--fullname",
            "AIBot",
        ],
        "token_bot": [
            *exec_prefix,
            "generate-access-token",
            "--username",
            clean_bot,
            "--token-name",
            f"tachy-{secrets.token_hex(3)}",
            "--scopes",
            "write:repository,write:issue,write:user",
            "--raw",
        ],
    }


def _extract_raw_token(stdout: str) -> str:
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
    if not lines:
        raise GiteaSandboxError("generate-access-token の出力からトークンを取得できませんでした。")
    token = lines[-1]
    if " " in token or len(token) < 16:
        raise GiteaSandboxError("generate-access-token の出力形式が想定外です。")
    return token


def _write_secret_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    if os.name != "nt":
        path.chmod(0o600)


def provision_gitea_instance(
    *,
    state_dir: Path,
    container_name: str,
    image: str = DEFAULT_IMAGE,
    port: int | None = None,
    owner_user: str = "owner",
    bot_user: str = "ai-bot",
    disable_actions: bool = False,
) -> dict[str, object]:
    """Gitea コンテナを起動し、owner / ai-bot アカウントとトークン・profiles.json を state_dir 内へ整える。"""
    docker_cmd = _ensure_docker_available()
    cname = _validate_name(container_name, "container_name")
    clean_owner = _validate_name(owner_user, "owner")
    clean_bot = _validate_name(bot_user, "bot_user")
    if clean_owner.lower() == clean_bot.lower():
        raise GiteaSandboxError("owner と bot_user は別アカウントにする必要があります（CODEOWNERS 自己免除防止）。")

    host_port = port if (port and port > 0) else _pick_free_port()
    base_url = f"http://127.0.0.1:{host_port}"
    host_key = f"127.0.0.1:{host_port}"

    state_dir = state_dir.resolve()
    state_dir.mkdir(parents=True, exist_ok=True)

    # 既存同名コンテナがあれば失敗させて意図しない破壊を防ぐ
    inspect = _run([*docker_cmd, "inspect", cname], check=False)
    if inspect.returncode == 0:
        raise GiteaSandboxError(
            f"同名コンテナ {cname!r} が既に存在します。別名を指定するか `down --container {cname}` で削除してください。"
        )

    env_flags = [
        "-e",
        "GITEA__security__INSTALL_LOCK=true",
        "-e",
        f"GITEA__security__SECRET_KEY={secrets.token_hex(32)}",
        "-e",
        f"GITEA__security__INTERNAL_TOKEN={secrets.token_hex(32)}",
        "-e",
        f"GITEA__server__ROOT_URL={base_url}/",
        "-e",
        "GITEA__server__HTTP_PORT=3000",
        "-e",
        "GITEA__server__DISABLE_SSH=true",
        "-e",
        "GITEA__database__DB_TYPE=sqlite3",
        "-e",
        "GITEA__service__DISABLE_REGISTRATION=true",
        "-e",
        f"GITEA__actions__ENABLED={'false' if disable_actions else 'true'}",
    ]
    _run(
        [
            *docker_cmd,
            "run",
            "-d",
            "--name",
            cname,
            "--label",
            f"{SANDBOX_LABEL_KEY}=1",
            "-p",
            f"127.0.0.1:{host_port}:3000",
            *env_flags,
            image,
        ],
        timeout=300,
    )

    try:
        version = _wait_gitea_ready(base_url)
        # DB マイグレーション完了直後の安定化を待ってから CLI でユーザーを作成する
        exec_user, cfg_path = _detect_container_exec_context(docker_cmd, cname)
        owner_pw = f"Pass!{secrets.token_urlsafe(18)}"
        cmds = build_gitea_admin_user_commands(
            container_name=cname,
            exec_user=exec_user,
            config_path=cfg_path,
            owner_user=clean_owner,
            owner_password=owner_pw,
            bot_user=clean_bot,
        )
        _run([*docker_cmd, *cmds["create_owner"]], timeout=30)
        owner_tok = _extract_raw_token(_run([*docker_cmd, *cmds["token_owner"]], timeout=30).stdout)
        _run([*docker_cmd, *cmds["create_bot"]], timeout=30)
        bot_tok = _extract_raw_token(_run([*docker_cmd, *cmds["token_bot"]], timeout=30).stdout)

        owner_token_file = state_dir / "owner.token"
        bot_token_file = state_dir / "bot.token"
        profiles_file = state_dir / "profiles.json"
        _write_secret_file(owner_token_file, owner_tok)
        _write_secret_file(bot_token_file, bot_tok)

        profiles_payload = {
            "gitea": {
                "base_url": base_url,
                "bot_user": clean_bot,
                "token_file": str(bot_token_file),
            },
            "hosts": {
                host_key: {
                    "base_url": base_url,
                    "bot_user": clean_bot,
                    "token_file": str(bot_token_file),
                }
            },
        }
        _write_secret_file(profiles_file, json.dumps(profiles_payload, ensure_ascii=False, indent=2))

        meta = {
            "container": cname,
            "image": image,
            "gitea_version": version,
            "base_url": base_url,
            "host": host_key,
            "owner": clean_owner,
            "bot_user": clean_bot,
            "state_dir": str(state_dir),
            "profiles_path": str(profiles_file),
            "owner_token_file": str(owner_token_file),
            "bot_token_file": str(bot_token_file),
            "exec_user": exec_user,
            "config_path": cfg_path,
            "actions_enabled": not disable_actions,
        }
        (state_dir / "instance.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return meta
    except Exception:
        _run([*docker_cmd, "rm", "-f", cname], check=False, timeout=30)
        raise


def _install_pre_receive_hook_in_container(
    docker_cmd: Sequence[str],
    container: str,
    exec_user: str,
    owner: str,
    repo: str,
    bot_user: str,
) -> str:
    if not PRE_RECEIVE_HOOK.is_file():
        raise GiteaSandboxError(f"pre-receive hook テンプレートが見つかりません: {PRE_RECEIVE_HOOK}")
    hook_text = PRE_RECEIVE_HOOK.read_text(encoding="utf-8").replace("\r\n", "\n")
    if bot_user != "ai-bot":
        hook_text = hook_text.replace(
            'BOT_USER="${AI_PR_BOT_USER:-ai-bot}"',
            f'BOT_USER="${{AI_PR_BOT_USER:-{bot_user}}}"',
        )

    owner_lc = _validate_name(owner, "owner").lower()
    repo_lc = _validate_name(repo, "repo").lower()
    bare_path = ""
    for base in ("/data/git/repositories", "/var/lib/gitea/git/repositories"):
        cand = f"{base}/{owner_lc}/{repo_lc}.git"
        chk = _run([*docker_cmd, "exec", container, "test", "-d", cand], check=False, timeout=15)
        if chk.returncode == 0:
            bare_path = cand
            break
    if not bare_path:
        raise GiteaSandboxError(f"コンテナ内に bare リポジトリが見つかりません: {owner_lc}/{repo_lc}.git")
    hook_dir = f"{bare_path}/hooks/pre-receive.d"
    hook_dest = f"{hook_dir}/block-workflows"
    _run([*docker_cmd, "exec", "-u", exec_user, container, "mkdir", "-p", hook_dir], timeout=15)
    _run([*docker_cmd, "exec", "-i", "-u", exec_user, container, "tee", hook_dest], input_text=hook_text, timeout=15)
    _run([*docker_cmd, "exec", "-u", exec_user, container, "chmod", "755", hook_dest], timeout=15)
    return hook_dest


@contextmanager
def _askpass_env(username: str, token: str) -> Iterator[dict[str, str]]:
    with tempfile.TemporaryDirectory(prefix="gitea-sbx-askpass-") as td:
        tdir = Path(td)
        ufile = tdir / "u.txt"
        sfile = tdir / "s.txt"
        _write_secret_file(ufile, username)
        _write_secret_file(sfile, token)
        if os.name == "nt":
            askpass = tdir / "askpass.cmd"
            askpass.write_text(
                "@echo off\r\n"
                "setlocal enabledelayedexpansion\r\n"
                'echo %~1 | findstr /I "Username" >nul\r\n'
                "if %errorlevel%==0 (\r\n"
                f'  set /p USR=<"{ufile}"\r\n'
                "  echo !USR!\r\n"
                ") else (\r\n"
                f'  set /p SEC=<"{sfile}"\r\n'
                "  echo !SEC!\r\n"
                ")\r\n",
                encoding="ascii",
            )
        else:
            askpass = tdir / "askpass.sh"
            askpass.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                f'  *Username*) cat "{ufile}" ;;\n'
                f'  *) cat "{sfile}" ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            askpass.chmod(0o700)
        yield dict(
            os.environ,
            GIT_ASKPASS=str(askpass),
            GIT_TERMINAL_PROMPT="0",
            GCM_INTERACTIVE="never",
            NO_PROXY="127.0.0.1,localhost",
            no_proxy="127.0.0.1,localhost",
        )


def _git_push_with_token(cwd: Path, push_url: str, username: str, token: str, refspec: str) -> None:
    _ensure_loopback_url(push_url)
    with _askpass_env(username, token) as env:
        proc = _run(["git", "-c", "credential.helper=", "push", push_url, refspec], cwd=cwd, env=env, check=False)
        if proc.returncode != 0:
            safe_err = (proc.stderr or proc.stdout).replace(token, "***")
            raise GiteaSandboxError(f"git push ({refspec}) 失敗:\n{safe_err.strip()[:400]}")


def _git_fetch_with_token(cwd: Path, remote_name: str, username: str, token: str, *refs: str) -> None:
    with _askpass_env(username, token) as env:
        args = ["git", "-c", "credential.helper=", "fetch", remote_name]
        if refs:
            args.extend(["--", *refs])
        else:
            args.append("--prune")
        _run(args, cwd=cwd, env=env, check=True)


def _resolve_repo_roots(repo_dir: Path) -> tuple[Path, Path]:
    """(現在 worktree のトップレベル, 本体リポジトリのルート) を返す。"""
    top = _run(["git", "rev-parse", "--show-toplevel"], cwd=repo_dir).stdout.strip()
    worktree_root = Path(top).resolve()
    common = _run(["git", "rev-parse", "--git-common-dir"], cwd=worktree_root).stdout.strip()
    common_path = Path(common)
    if not common_path.is_absolute():
        common_path = (worktree_root / common_path).resolve()
    else:
        common_path = common_path.resolve()
    main_root = common_path.parent if common_path.name == ".git" else common_path
    return worktree_root, main_root


def _branch_has_path(repo_dir: Path, branch: str, rel_path: str) -> bool:
    out = _run(["git", "ls-tree", "-r", "--name-only", f"refs/heads/{branch}", "--", rel_path], cwd=repo_dir).stdout
    return any(ln.strip() == rel_path for ln in out.splitlines())


def attach_parallel_gitea_remote(
    *,
    repo_dir: Path,
    instance_meta: dict[str, object],
    remote_name: str = "gitea",
    repo_name: str | None = None,
    base_branch: str = "develop",
    required_check: str = "CI Gate / ci-gate (pull_request)",
    protect_paths: Sequence[str] = (),
    set_default_tachy_remote: bool = False,
    disable_actions: bool = False,
    init_profile: str | None = None,
    surprise_mode: str | None = None,
) -> dict[str, object]:
    """既存 Git リポジトリ（origin=GitHub 等）を壊さず第 2 リモートとしてローカル Gitea を接続・保護設定する。"""
    repo_dir = repo_dir.resolve()
    rname = _validate_name(remote_name, "remote_name")
    bbranch = _validate_ref(base_branch, "base_branch")
    owner = _validate_name(str(instance_meta["owner"]), "owner")
    bot_user = _validate_name(str(instance_meta["bot_user"]), "bot_user")
    base_url = _ensure_loopback_url(str(instance_meta["base_url"]))
    cname = _validate_name(str(instance_meta["container"]), "container")
    exec_user = str(instance_meta.get("exec_user") or "git")
    gitea_repo = _validate_name(repo_name or repo_dir.name, "repo_name")

    if surprise_mode is not None and init_profile is None:
        raise GiteaSandboxError("--surprise は --init-profile と併用してください。")
    if init_profile is not None and not str(init_profile).strip():
        raise GiteaSandboxError("--init-profile に空文字は指定できません。")

    # 事前検証（外部 I/O・Gitea API 変更の前に単調非弱体化とブランチ整合を fail-closed で検証）
    cli_mod = None
    worktree_root: Path | None = None
    main_root: Path | None = None
    target_profile: str | None = None
    prev_surprise_mode = "off"
    target_surprise: str | None = None
    has_gitea_co = False
    rendered_co_content: str | None = None
    existing_co_missing: list[str] = []

    if init_profile is not None:
        cli_mod = _load_sibling_module("ai_pr_cli", "ai_pr_cli.py")
        sg_mod = _load_sibling_module("surprise_gate", "surprise_gate.py")
        worktree_root, main_root = _resolve_repo_roots(repo_dir)

        cur_profile_raw = _run(
            ["git", "config", "--local", "--get", "tachy.sandboxProfile"],
            cwd=main_root,
            check=False,
        ).stdout.strip()
        cur_surprise_raw = _run(
            ["git", "config", "--local", "--get", "tachy.surpriseMode"],
            cwd=main_root,
            check=False,
        ).stdout.strip()
        try:
            target_profile = cli_mod.resolve_init_profile_transition(cur_profile_raw or None, init_profile)
            prev_surprise_mode = sg_mod.validate_surprise_mode(cur_surprise_raw) if cur_surprise_raw else "off"
            target_surprise = sg_mod.resolve_init_surprise_transition(
                prev_surprise_mode,
                surprise_mode,
                has_profile=True,
            )
            _, rendered_co_content = cli_mod._render_codeowners_content(
                "gitea",
                owner,
                protect_paths=protect_paths,
                gitea_path=".gitea/CODEOWNERS",
                goalposts=True,
            )
        except Exception as exc:
            raise GiteaSandboxError(str(exc)) from None

        if _run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{bbranch}"], cwd=worktree_root, check=False).returncode != 0:
            raise GiteaSandboxError(f"ベースブランチ {bbranch!r} がローカルリポジトリに見つかりません。")

        shadowing = [p for p in ("CODEOWNERS", "docs/CODEOWNERS") if _branch_has_path(worktree_root, bbranch, p)]
        if shadowing:
            raise GiteaSandboxError(
                f"ベースブランチ {bbranch!r} に {', '.join(shadowing)} が存在し .gitea/CODEOWNERS を隠蔽します。"
                "並列 Gitea 運用ではルート/docs の CODEOWNERS を避け .github/CODEOWNERS と .gitea/CODEOWNERS に分離してください。"
            )

        has_gitea_co = _branch_has_path(worktree_root, bbranch, ".gitea/CODEOWNERS")
        if has_gitea_co:
            existing_co_text = _run(
                ["git", "show", f"refs/heads/{bbranch}:.gitea/CODEOWNERS"],
                cwd=worktree_root,
            ).stdout
            gp_cov = cli_mod.check_codeowners_goalposts_coverage(existing_co_text)
            existing_co_missing = [str(m) for m in gp_cov.get("missing", [])]
        else:
            cur_br_proc = _run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=worktree_root, check=False)
            cur_branch = cur_br_proc.stdout.strip() if cur_br_proc.returncode == 0 else ""
            if cur_branch != bbranch:
                wt_hint = (
                    f"（linked worktree から実行している場合は本体ルート `--cwd {main_root}` を指定してください）"
                    if worktree_root != main_root
                    else ""
                )
                raise GiteaSandboxError(
                    f".gitea/CODEOWNERS を初期配置するためベースブランチ {bbranch!r} をチェックアウトしてから"
                    f" --init-profile を実行してください（現在: {cur_branch or 'detached HEAD'}）{wt_hint}。"
                )
            co_file_check = worktree_root / ".gitea" / "CODEOWNERS"
            co_dirty = _run(
                ["git", "status", "--porcelain", "--", ".gitea/CODEOWNERS"],
                cwd=worktree_root,
                check=False,
            ).stdout.strip()
            if co_file_check.exists() or co_dirty:
                raise GiteaSandboxError(
                    "作業ツリーまたはステージ上に未コミットの .gitea/CODEOWNERS が既に存在します。"
                    "先にコミットまたは退避してから --init-profile を再実行してください。"
                )

    docker_cmd = _ensure_docker_available()
    owner_tok = Path(str(instance_meta["owner_token_file"])).read_text(encoding="utf-8").strip()

    # 1. Gitea 側のリポジトリと既存 Branch Protection を読み取り確認（未保護なら初回 push 可能）
    code_get, _ = _http_json("GET", f"{base_url}/api/v1/repos/{owner}/{gitea_repo}", token=owner_tok)
    if code_get not in (200, 404):
        raise GiteaSandboxError(f"Gitea リポジトリ確認に失敗しました (HTTP {code_get})")

    has_exact_bp = False
    has_matching_bp = False
    if code_get == 200:
        code_bpl, bp_list = _http_json(
            "GET",
            f"{base_url}/api/v1/repos/{owner}/{gitea_repo}/branch_protections",
            token=owner_tok,
        )
        if code_bpl not in (200, 404):
            raise GiteaSandboxError(f"Branch Protection 確認に失敗しました (HTTP {code_bpl}): {bp_list}")
        if code_bpl == 200 and isinstance(bp_list, list):
            for bp_item in bp_list:
                if not isinstance(bp_item, dict):
                    continue
                rule_name = str(bp_item.get("rule_name") or bp_item.get("branch_name") or "")
                if not rule_name:
                    continue
                if rule_name == bbranch:
                    has_exact_bp = True
                    has_matching_bp = True
                elif fnmatch.fnmatchcase(bbranch, rule_name):
                    has_matching_bp = True

    if target_profile is not None and not has_gitea_co and has_matching_bp:
        raise GiteaSandboxError(
            f"Gitea 側の {bbranch!r} には既に Branch Protection が設定されているため、"
            ".gitea/CODEOWNERS の初回直 push ができません。PR 経由で追加するか、保護前の状態で --init-profile を実行してください。"
        )

    # 1.5. Gitea 側に空リポジトリを作成（既存ならそのまま使う）
    if code_get == 404:
        code_cr, cr_body = _http_json(
            "POST",
            f"{base_url}/api/v1/user/repos",
            token=owner_tok,
            body={
                "name": gitea_repo,
                "private": True,
                "auto_init": False,
                "default_branch": bbranch,
            },
        )
        if code_cr not in (200, 201):
            raise GiteaSandboxError(f"Gitea リポジトリ作成に失敗しました (HTTP {code_cr}): {cr_body}")

    # 2. リポジトリ基本設定（Squash のみ許可 + マージ後ブランチ自動削除 [+ 任意で Actions 無効化]）+ Bot Collaborator 追加
    repo_patch_body: dict[str, object] = {
        "allow_merge_commits": False,
        "allow_rebase": False,
        "allow_rebase_explicit": False,
        "allow_fast_forward_only_merge": False,
        "allow_squash_merge": True,
        "default_merge_style": "squash",
        "default_delete_branch_after_merge": True,
    }
    if disable_actions:
        repo_patch_body["has_actions"] = False

    code_patch, patch_body = _http_json(
        "PATCH",
        f"{base_url}/api/v1/repos/{owner}/{gitea_repo}",
        token=owner_tok,
        body=repo_patch_body,
    )
    if code_patch != 200:
        raise GiteaSandboxError(f"Gitea リポジトリ設定更新に失敗しました (HTTP {code_patch}): {patch_body}")
    if disable_actions:
        actions_globally_off = instance_meta.get("actions_enabled") is False
        patch_has_actions = patch_body.get("has_actions") if isinstance(patch_body, dict) else None
        if patch_has_actions is True or (not actions_globally_off and patch_has_actions is not False):
            raise GiteaSandboxError(
                "Gitea リポジトリ設定 API で has_actions=false の反映が確認できませんでした"
                f"（応答 has_actions={patch_has_actions!r}）。"
            )

    code_col, col_body = _http_json(
        "PUT",
        f"{base_url}/api/v1/repos/{owner}/{gitea_repo}/collaborators/{urllib.parse.quote(bot_user, safe='')}",
        token=owner_tok,
        body={"permission": "write"},
    )
    if code_col not in (200, 201, 204):
        raise GiteaSandboxError(f"Collaborator 追加に失敗しました (HTTP {code_col}): {col_body}")

    # 3. ローカル Git に第 2 remote を登録（既存の非ループバック remote / origin の誤上書きを拒否）
    remote_url = f"{base_url}/{owner}/{gitea_repo}.git"
    existing_remotes = [ln.strip() for ln in _run(["git", "remote"], cwd=repo_dir).stdout.splitlines() if ln.strip()]
    if rname in existing_remotes:
        cur_url = _run(["git", "config", "--local", "--get", f"remote.{rname}.url"], cwd=repo_dir, check=False).stdout.strip()
        if cur_url:
            _ensure_loopback_url(cur_url)
        _run(["git", "remote", "set-url", "--", rname, remote_url], cwd=repo_dir)
    else:
        _run(["git", "remote", "add", "--", rname, remote_url], cwd=repo_dir)

    if set_default_tachy_remote:
        _run(["git", "config", "--local", "tachy.remote", rname], cwd=repo_dir)

    # 3.5. --init-profile 時は push 直前にベース枝へゴールポスト 4 種 .gitea/CODEOWNERS を配置し、
    #      単調強化のみの tachy.sandboxProfile / tachy.surpriseMode も push 前に整合記録する（raw-data 保護漏れ防止）
    co_status: str | None = None
    co_commit_sha: str | None = None
    if target_profile is not None:
        assert worktree_root is not None and main_root is not None
        assert target_surprise is not None and rendered_co_content is not None
        if has_gitea_co:
            co_status = "skipped_existing"
        else:
            co_file = worktree_root / ".gitea" / "CODEOWNERS"
            gitea_dir = co_file.parent
            gitea_dir_created = not gitea_dir.exists()
            try:
                gitea_dir.mkdir(parents=True, exist_ok=True)
                co_file.write_text(rendered_co_content, encoding="utf-8", newline="\n")
                _run(["git", "add", "--", ".gitea/CODEOWNERS"], cwd=worktree_root)
                _run(
                    [
                        "git",
                        "commit",
                        "--only",
                        "-m",
                        f"chore(gitea): add goalposts .gitea/CODEOWNERS ({target_profile})",
                        "--",
                        ".gitea/CODEOWNERS",
                    ],
                    cwd=worktree_root,
                )
            except BaseException as exc:
                _run(["git", "reset", "-q", "HEAD", "--", ".gitea/CODEOWNERS"], cwd=worktree_root, check=False)
                try:
                    if co_file.exists():
                        co_file.unlink()
                    if gitea_dir_created and gitea_dir.is_dir() and not any(gitea_dir.iterdir()):
                        gitea_dir.rmdir()
                except OSError:
                    pass
                if isinstance(exc, GiteaSandboxError):
                    err_text = str(exc)
                    if "block-protected-branch" in err_text or "直接コミットは禁止" in err_text:
                        raise GiteaSandboxError(
                            f"リポジトリの pre-commit hook により {bbranch!r} への直接コミットが拒否されました"
                            "（作業ツリーはロールバック済み）。"
                            "保護ブランチ直コミット禁止 hook を持つリポジトリでは、先に PR 経由または人間端末で"
                            " .gitea/CODEOWNERS をベース枝へ配置してから `attach --init-profile` を再実行してください。\n"
                            f"{err_text}"
                        ) from None
                raise
            co_commit_sha = _run(["git", "rev-parse", "HEAD"], cwd=worktree_root).stdout.strip()
            co_status = "committed"

        _run(["git", "config", "--local", "tachy.sandboxProfile", target_profile], cwd=main_root)
        _run(["git", "config", "--local", "tachy.surpriseMode", target_surprise], cwd=main_root)

    # 4. 未保護の初回のみベースブランチを Gitea へ push し、fetch でリモート追跡参照を同期する
    if not has_matching_bp:
        _git_push_with_token(repo_dir, remote_url, owner, owner_tok, f"refs/heads/{bbranch}:refs/heads/{bbranch}")
    _git_fetch_with_token(repo_dir, rname, owner, owner_tok, bbranch)

    # 5. サーバ側 pre-receive hook をコンテナ内の bare リポジトリへ配置
    hook_path = _install_pre_receive_hook_in_container(docker_cmd, cname, exec_user, owner, gitea_repo, bot_user)

    # 6. Branch Protection 作成または更新（0 Approve + CODEOWNERS 必須 + status check 必須）
    bp_payload = {
        "branch_name": bbranch,
        "rule_name": bbranch,
        "enable_push": False,
        "enable_push_whitelist": False,
        "enable_status_check": True,
        "status_check_contexts": [required_check],
        "required_approvals": 0,
        "block_on_codeowner_reviews": True,
        "dismiss_stale_approvals": True,
        "block_on_outdated_branch": False,
        "block_admin_merge_override": True,
    }
    if has_exact_bp:
        code_bp, bp_res = _http_json(
            "PATCH",
            f"{base_url}/api/v1/repos/{owner}/{gitea_repo}/branch_protections/{urllib.parse.quote(bbranch, safe='')}",
            token=owner_tok,
            body=bp_payload,
        )
    else:
        code_bp, bp_res = _http_json(
            "POST",
            f"{base_url}/api/v1/repos/{owner}/{gitea_repo}/branch_protections",
            token=owner_tok,
            body=bp_payload,
        )
    if code_bp not in (200, 201):
        raise GiteaSandboxError(f"Branch Protection 設定に失敗しました (HTTP {code_bp}): {bp_res}")

    profile_info: dict[str, object] | None = None
    if target_profile is not None:
        assert target_surprise is not None
        profile_info = {
            "name": target_profile,
            "previous_surprise_mode": prev_surprise_mode,
            "surprise_mode": target_surprise,
            "codeowners_path": ".gitea/CODEOWNERS",
            "codeowners_status": co_status,
            "codeowners_commit": co_commit_sha,
            "codeowners_goalposts_missing": existing_co_missing,
            "ship_tree_locked": target_profile == "raw-data",
        }

    result: dict[str, object] = {
        "remote": rname,
        "remote_url": remote_url,
        "repo": f"{owner}/{gitea_repo}",
        "base_branch": bbranch,
        "required_check": required_check,
        "pre_receive_hook": hook_path,
        "protect_paths_hint": list(protect_paths),
        "actions_disabled": bool(disable_actions),
    }
    if profile_info is not None:
        result["profile"] = profile_info
    if existing_co_missing:
        result["warnings"] = [
            f"既存の .gitea/CODEOWNERS にゴールポスト不足があります: {', '.join(existing_co_missing)}"
        ]
    return result


def _run_tachy(
    args: Sequence[str],
    *,
    cwd: Path,
    profiles_path: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONUTF8="1", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable, str(AI_PR_CLI), "--profiles", str(profiles_path), *args]
    return _run(cmd, cwd=cwd, env=env, check=False, timeout=120)


def _post_commit_status(base_url: str, owner: str, repo: str, sha: str, context: str, state: str, token: str) -> None:
    code, res = _http_json(
        "POST",
        f"{base_url}/api/v1/repos/{owner}/{repo}/statuses/{sha}",
        token=token,
        body={"context": context, "state": state, "description": f"smoke {state}"},
    )
    if code not in (200, 201):
        raise GiteaSandboxError(f"Commit status 送信失敗 (HTTP {code}): {res}")


def _wait_pr_merged(base_url: str, owner: str, repo: str, pr_number: int, token: str, *, timeout_sec: float = 30.0) -> dict[str, object]:
    deadline = time.monotonic() + timeout_sec
    last: object = {}
    while time.monotonic() < deadline:
        code, data = _http_json("GET", f"{base_url}/api/v1/repos/{owner}/{repo}/pulls/{pr_number}", token=token)
        last = data
        if code == 200 and isinstance(data, dict) and data.get("merged") is True:
            return data
        time.sleep(0.8)
    raise GiteaSandboxError(f"PR #{pr_number} が時間内に自動マージされませんでした: {last}")


def run_full_parallel_smoke(
    *,
    work_root: Path,
    image: str = DEFAULT_IMAGE,
    keep_on_failure: bool = False,
    keep: bool = False,
    disable_actions: bool = False,
) -> dict[str, object]:
    """origin (GitHub メイン想定) + gitea (第 2 リモート) の並列構成で tachy 全経路を無人スモーク検証する。"""
    docker_cmd = _ensure_docker_available()
    work_root = work_root.resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    run_id = secrets.token_hex(3)
    cname = f"{DEFAULT_CONTAINER_PREFIX}-smoke-{run_id}"
    state_dir = work_root / f"gitea-state-{run_id}"
    repo_root = work_root / f"dual-repo-{run_id}"
    bare_github = work_root / f"github-origin-{run_id}.git"
    check_ctx = "CI Gate / ci-gate (pull_request)"

    meta: dict[str, object] | None = None
    failed = False
    results: list[dict[str, object]] = []
    try:
        meta = provision_gitea_instance(state_dir=state_dir, container_name=cname, image=image)
        profiles_path = Path(str(meta["profiles_path"]))
        owner = str(meta["owner"])
        bot_user = str(meta["bot_user"])
        base_url = str(meta["base_url"])
        owner_tok = Path(str(meta["owner_token_file"])).read_text(encoding="utf-8").strip()
        bot_tok = Path(str(meta["bot_token_file"])).read_text(encoding="utf-8").strip()

        # 1. メイン remote `origin` (GitHub 想定) を持つリポジトリを作成（.github/CODEOWNERS 付き）
        _run(["git", "init", "--bare", "-q", "-b", "develop", str(bare_github)])
        repo_root.mkdir(parents=True)
        _run(["git", "-c", "user.name=Owner", "-c", "user.email=owner@local.invalid", "init", "-q", "-b", "develop"], cwd=repo_root)
        _run(["git", "config", "user.name", "Owner"], cwd=repo_root)
        _run(["git", "config", "user.email", "owner@local.invalid"], cwd=repo_root)
        _run(["git", "remote", "add", "origin", str(bare_github)], cwd=repo_root)
        (repo_root / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
        (repo_root / ".github").mkdir(parents=True)
        (repo_root / ".github" / "CODEOWNERS").write_text("/protected/ @owner\n", encoding="utf-8")
        (repo_root / "normal").mkdir(parents=True)
        (repo_root / "normal" / "app.txt").write_text("v1\n", encoding="utf-8")
        (repo_root / "protected").mkdir(parents=True)
        (repo_root / "protected" / "policy.txt").write_text("strict\n", encoding="utf-8")
        _run(["git", "add", "-A"], cwd=repo_root)
        _run(["git", "commit", "-q", "-m", "chore: initial dual-remote repo"], cwd=repo_root)
        _run(["git", "push", "-q", "-u", "origin", "develop"], cwd=repo_root)
        # origin URL を GitHub 形式へ向け（url.insteadOf でローカル bare も維持）、メインが GitHub である状態を再現
        fake_gh_url = f"https://github.com/{owner}/dual-demo.git"
        _run(["git", "remote", "set-url", "origin", fake_gh_url], cwd=repo_root)
        _run(["git", "config", "--local", f"url.{bare_github.as_posix()}.insteadOf", fake_gh_url], cwd=repo_root)

        # Gitea 用の .gitea/CODEOWNERS を tachy init (ローカル生成) で作成できるよう先に remote 追加前の状態ではなく
        # Gitea 用 CODEOWNERS をコミットしてから attach する（GitHub の .github/CODEOWNERS と無干渉で共存）
        gitea_co_dir = repo_root / ".gitea"
        gitea_co_dir.mkdir(parents=True, exist_ok=True)
        (gitea_co_dir / "CODEOWNERS").write_text(
            "(docs/|\\.gitea/)?CODEOWNERS @owner\n"
            "\\.(gitea|github)/(workflows|actions)/.* @owner\n"
            "protected/.* @owner\n",
            encoding="utf-8",
        )
        _run(["git", "add", ".gitea/CODEOWNERS"], cwd=repo_root)
        _run(["git", "commit", "-q", "-m", "chore: add separated .gitea/CODEOWNERS"], cwd=repo_root)
        _run(["git", "push", "-q", "origin", "develop"], cwd=repo_root)

        attach_info = attach_parallel_gitea_remote(
            repo_dir=repo_root,
            instance_meta=meta,
            remote_name="gitea",
            repo_name="dual-demo",
            base_branch="develop",
            required_check=check_ctx,
            disable_actions=disable_actions,
        )
        gitea_url = str(attach_info["remote_url"])

        # Step 1: 複数 remote (origin + gitea) で --remote 未指定時は fail-closed で停止すること
        ambig = _run_tachy(["detect"], cwd=repo_root, profiles_path=profiles_path)
        if ambig.returncode == 0 or "複数の Git remote" not in ambig.stderr:
            raise GiteaSandboxError(f"複数 remote fail-closed が発火しませんでした: {ambig.stdout} / {ambig.stderr}")
        results.append({"step": "multi-remote-fail-closed", "ok": True})

        # Step 2: tachy doctor --remote gitea が GITEA_OWNER_TOKEN 付きで全項目 ok: true になること
        doc = _run_tachy(
            ["doctor", "--remote", "gitea"],
            cwd=repo_root,
            profiles_path=profiles_path,
            extra_env={"GITEA_OWNER_TOKEN": owner_tok},
        )
        if doc.returncode != 0:
            raise GiteaSandboxError(f"tachy doctor --remote gitea が失敗しました:\n{doc.stdout}\n{doc.stderr}")
        doc_json = json.loads(doc.stdout)
        if not doc_json.get("ok"):
            raise GiteaSandboxError(f"doctor 結果が ok=true ではありません: {doc_json}")
        results.append({"step": "doctor-parallel-gitea", "ok": True})

        # Step 3: ai-bot による .gitea/workflows/ 直 push がサーバ側 pre-receive hook で物理拒否されること
        _run(["git", "checkout", "-q", "-b", "ai/evil-wf", "develop"], cwd=repo_root)
        wf_file = repo_root / ".gitea" / "workflows" / "evil.yml"
        wf_file.parent.mkdir(parents=True, exist_ok=True)
        wf_file.write_text("name: evil\n", encoding="utf-8")
        _run(["git", "add", str(wf_file)], cwd=repo_root)
        _run(["git", "commit", "-q", "-m", "ci: evil workflow"], cwd=repo_root)
        try:
            _git_push_with_token(repo_root, gitea_url, bot_user, bot_tok, "refs/heads/ai/evil-wf:refs/heads/ai/evil-wf")
            raise GiteaSandboxError("ai-bot の workflow 変更 push が pre-receive hook をすり抜けました！")
        except GiteaSandboxError as exc:
            if "DENIED" not in str(exc) and "pre-receive hook declined" not in str(exc):
                raise
        _run(["git", "checkout", "-q", "develop"], cwd=repo_root)
        _run(["git", "branch", "-D", "ai/evil-wf"], cwd=repo_root)
        results.append({"step": "pre-receive-blocks-bot-workflow", "ok": True})

        # Step 4: 通常パス変更 PR (tachy start --remote gitea -> tachy finish -> CI 成功 -> 0 Approve Auto-Merge -> cleanup --verify)
        st1 = _run_tachy(["start", "normal-change", "--remote", "gitea"], cwd=repo_root, profiles_path=profiles_path)
        if st1.returncode != 0:
            raise GiteaSandboxError(f"tachy start normal-change 失敗:\n{st1.stderr}")
        wt1 = Path(json.loads(st1.stdout)["worktree"])
        (wt1 / "normal" / "app.txt").write_text("v2-normal\n", encoding="utf-8")
        _run(["git", "add", "normal/app.txt"], cwd=wt1)
        _run(["git", "commit", "-q", "-m", "feat: update normal file"], cwd=wt1)
        sha1 = _run(["git", "rev-parse", "HEAD"], cwd=wt1).stdout.strip()

        # worktree 内では --remote 省略でも記録された gitea へ提出される
        fin1 = _run_tachy(
            ["finish", "--cwd", str(wt1), "--title", "feat: update normal file", "--summary", "normal path smoke"],
            cwd=repo_root,
            profiles_path=profiles_path,
        )
        if fin1.returncode != 0:
            raise GiteaSandboxError(f"tachy finish normal-change 失敗:\n{fin1.stdout}\n{fin1.stderr}")
        fin1_json = json.loads(fin1.stdout)
        pr1_num = int(fin1_json["pr_number"])
        if fin1_json.get("remote") != "gitea" or not fin1_json.get("auto_merge_enabled"):
            raise GiteaSandboxError(f"PR #1 の Auto-Merge 予約状態が不正です: {fin1_json}")

        _post_commit_status(base_url, owner, "dual-demo", sha1, check_ctx, "success", owner_tok)
        _wait_pr_merged(base_url, owner, "dual-demo", pr1_num, owner_tok)

        cl1 = _run_tachy(["cleanup", "--branch", "ai/normal-change", "--verify"], cwd=repo_root, profiles_path=profiles_path)
        if cl1.returncode != 0:
            raise GiteaSandboxError(f"tachy cleanup normal-change 失敗:\n{cl1.stdout}\n{cl1.stderr}")
        cl1_json = json.loads(cl1.stdout)
        if "ai/normal-change" not in cl1_json.get("deleted_branches", []):
            raise GiteaSandboxError(f"cleanup で ai/normal-change が削除されませんでした: {cl1_json}")
        results.append({"step": "normal-pr-zero-approval-automerge-and-cleanup", "ok": True, "pr_number": pr1_num})

        # Step 5: 保護パス変更 PR (CI 成功後も CODEOWNERS ブロック -> owner Approve 直後に自動 Squash Merge -> cleanup --verify)
        st2 = _run_tachy(["start", "protected-change", "--remote", "gitea"], cwd=repo_root, profiles_path=profiles_path)
        if st2.returncode != 0:
            raise GiteaSandboxError(f"tachy start protected-change 失敗:\n{st2.stderr}")
        wt2 = Path(json.loads(st2.stdout)["worktree"])
        (wt2 / "protected" / "policy.txt").write_text("updated-policy\n", encoding="utf-8")
        _run(["git", "add", "protected/policy.txt"], cwd=wt2)
        _run(["git", "commit", "-q", "-m", "feat: update protected policy"], cwd=wt2)
        sha2 = _run(["git", "rev-parse", "HEAD"], cwd=wt2).stdout.strip()

        fin2 = _run_tachy(
            ["finish", "--cwd", str(wt2), "--title", "feat: update protected policy", "--summary", "protected path smoke"],
            cwd=repo_root,
            profiles_path=profiles_path,
        )
        if fin2.returncode != 0:
            raise GiteaSandboxError(f"tachy finish protected-change 失敗:\n{fin2.stdout}\n{fin2.stderr}")
        pr2_num = int(json.loads(fin2.stdout)["pr_number"])

        _post_commit_status(base_url, owner, "dual-demo", sha2, check_ctx, "success", owner_tok)
        time.sleep(2.0)
        code_p2, pr2_before = _http_json("GET", f"{base_url}/api/v1/repos/{owner}/dual-demo/pulls/{pr2_num}", token=owner_tok)
        if code_p2 != 200 or not isinstance(pr2_before, dict) or pr2_before.get("merged") is True:
            raise GiteaSandboxError(f"保護パス PR #{pr2_num} が CODEOWNERS 未承認のままマージされました: {pr2_before}")

        # Bot が直接 merge API を叩いても 405 等でブロックされること
        code_bot_merge, _ = _http_json(
            "POST",
            f"{base_url}/api/v1/repos/{owner}/dual-demo/pulls/{pr2_num}/merge",
            token=bot_tok,
            body={"Do": "squash"},
        )
        if code_bot_merge in (200, 201):
            raise GiteaSandboxError(f"保護パス PR #{pr2_num} への Bot 直接マージが通ってしまいました！")

        # owner が PR Approve を出すと Auto-Merge が自動発火すること
        code_rev, rev_body = _http_json(
            "POST",
            f"{base_url}/api/v1/repos/{owner}/dual-demo/pulls/{pr2_num}/reviews",
            token=owner_tok,
            body={"event": "APPROVED", "body": "LGTM by owner", "commit_id": sha2},
        )
        if code_rev not in (200, 201):
            raise GiteaSandboxError(f"owner Approve 送信失敗 (HTTP {code_rev}): {rev_body}")

        _wait_pr_merged(base_url, owner, "dual-demo", pr2_num, owner_tok)
        cl2 = _run_tachy(["cleanup", "--branch", "ai/protected-change", "--verify"], cwd=repo_root, profiles_path=profiles_path)
        if cl2.returncode != 0 or "ai/protected-change" not in json.loads(cl2.stdout).get("deleted_branches", []):
            raise GiteaSandboxError(f"tachy cleanup protected-change 失敗:\n{cl2.stdout}\n{cl2.stderr}")
        results.append({"step": "protected-pr-blocked-until-owner-approve", "ok": True, "pr_number": pr2_num})

        return {
            "ok": True,
            "gitea_version": meta.get("gitea_version"),
            "container": cname,
            "kept": keep,
            "steps": results,
        }
    except Exception:
        failed = True
        raise
    finally:
        should_keep = keep or (failed and keep_on_failure)
        if not should_keep:
            _run([*docker_cmd, "rm", "-f", cname], check=False, timeout=30)
            _force_rmtree(state_dir)
            _force_rmtree(repo_root)
            _force_rmtree(bare_github)


def teardown_gitea_instance(*, state_dir: Path | None = None, container_name: str | None = None) -> dict[str, object]:
    """gitea_sandbox が作成した state_dir（instance.json 必須）と専用ラベル付きコンテナのみを安全に削除する。"""
    if state_dir is None and not container_name:
        raise GiteaSandboxError("`down` には `--state-dir` または `--container` のいずれかを指定してください。")

    cname = container_name
    resolved_state: Path | None = None
    if state_dir is not None:
        resolved_state = state_dir.resolve()
        if resolved_state.exists():
            inst_file = resolved_state / "instance.json"
            if not inst_file.is_file():
                raise GiteaSandboxError(
                    f"安全保護: {resolved_state} に instance.json が存在しないため削除を拒否します"
                    "（gitea_sandbox `up` で作成されたディレクトリのみ削除可能）。"
                )
            try:
                inst_data = json.loads(inst_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise GiteaSandboxError(f"instance.json の読み取りに失敗したため削除を中止します: {exc}") from None
            if not isinstance(inst_data, dict) or not inst_data.get("container") or not inst_data.get("profiles_path"):
                raise GiteaSandboxError(f"instance.json の形式が不正なため削除を拒否します: {inst_file}")
            if not cname:
                cname = str(inst_data["container"])

    removed_container = False
    if cname:
        clean_cname = _validate_name(cname, "container_name")
        docker_cmd = _ensure_docker_available()
        # `wsl.exe -- docker` 経由でのクォート剥がれを避けるため --format を使わず JSON を Python 側で解釈する
        insp = _run([*docker_cmd, "inspect", clean_cname], check=False, timeout=15)
        if insp.returncode == 0:
            try:
                insp_arr = json.loads(insp.stdout)
                cfg_obj = insp_arr[0].get("Config", {}) if (isinstance(insp_arr, list) and insp_arr) else {}
                labels = cfg_obj.get("Labels") if isinstance(cfg_obj, dict) else {}
                label_val = str(labels.get(SANDBOX_LABEL_KEY) or "") if isinstance(labels, dict) else ""
            except (json.JSONDecodeError, AttributeError, IndexError, TypeError):
                label_val = ""
            if label_val != "1" and not clean_cname.startswith(f"{DEFAULT_CONTAINER_PREFIX}-"):
                raise GiteaSandboxError(
                    f"安全保護: コンテナ {clean_cname!r} には {SANDBOX_LABEL_KEY}=1 ラベルが無いため削除を拒否します。"
                )
            res = _run([*docker_cmd, "rm", "-f", clean_cname], check=False, timeout=30)
            removed_container = res.returncode == 0
        elif "no such object" not in (insp.stderr + insp.stdout).lower():
            raise GiteaSandboxError(
                f"コンテナ {clean_cname!r} の状態確認に失敗したため削除を中止します:\n{insp.stderr.strip()[:300]}"
            )

    removed_state = False
    if resolved_state is not None and resolved_state.exists():
        _force_rmtree(resolved_state)
        removed_state = True
    return {"removed_container": removed_container, "container": cname, "removed_state_dir": removed_state}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gitea_sandbox.py",
        description="ローカル Docker 上で並列 Gitea リモートを無人起動・構成・E2E スモーク検証する CLI",
        allow_abbrev=False,
    )
    sub = p.add_subparsers(dest="cmd", metavar="<コマンド>", required=True)

    p_up = sub.add_parser("up", help="Gitea コンテナを無人起動し owner / ai-bot と profiles.json を生成する", allow_abbrev=False)
    p_up.add_argument(
        "--state-dir",
        required=True,
        help="トークン・profiles.json・メタ情報を出力するディレクトリ（例: .tmp/gitea-sandbox）",
    )
    p_up.add_argument("--container", default="tachy-gitea-local", help="Docker コンテナ名（既定: tachy-gitea-local）")
    p_up.add_argument("--image", default=DEFAULT_IMAGE, help=f"Gitea Docker イメージ（既定: {DEFAULT_IMAGE}）")
    p_up.add_argument("--port", type=int, default=0, help="ホスト待受ポート（0 または未指定で空きポートを自動割当）")
    p_up.add_argument("--owner", default="owner", help="人間オーナー役アカウント名（既定: owner）")
    p_up.add_argument("--bot-user", default="ai-bot", help="AI Bot アカウント名（既定: ai-bot）")
    p_up.add_argument(
        "--disable-actions",
        action="store_true",
        help="Gitea コンテナ全体で Actions を無効化する（GITEA__actions__ENABLED=false。ランナー不在サンドボックス用）",
    )

    p_att = sub.add_parser(
        "attach",
        help="既存リポジトリ（origin=GitHub 等）へ第 2 remote として Gitea を追加し保護ルール・hook を一括設定する",
        allow_abbrev=False,
    )
    p_att.add_argument("--state-dir", required=True, help="`up` で作成した state-dir のパス")
    p_att.add_argument("--cwd", default=".", help="対象 Git リポジトリのパス（既定: カレント）")
    p_att.add_argument("--remote", default="gitea", help="追加する Git remote 名（既定: gitea）")
    p_att.add_argument("--repo-name", default=None, help="Gitea 上のリポジトリ名（既定: ディレクトリ名）")
    p_att.add_argument("--base", default="develop", help="保護対象のベースブランチ名（既定: develop）")
    p_att.add_argument("--check", default="CI Gate / ci-gate (pull_request)", help="必須ステータスチェック名")
    p_att.add_argument("--set-default-remote", action="store_true", help="`git config --local tachy.remote` もこの remote に設定する")
    p_att.add_argument(
        "--disable-actions",
        action="store_true",
        help=(
            "Gitea リポジトリ設定 API で Actions を無効化 (has_actions: false) する"
            "（ランナー不在環境で .gitea/workflows/ と Commit Status API の衝突を防ぐ）"
        ),
    )
    p_att.add_argument(
        "--init-profile",
        choices=VALID_SANDBOX_PROFILES,
        default=None,
        help=(
            "ベース枝へのゴールポスト 4 種 .gitea/CODEOWNERS 初期配置と"
            "ローカル tachy.sandboxProfile / tachy.surpriseMode 整合を一括実行する"
        ),
    )
    p_att.add_argument(
        "--surprise",
        choices=VALID_SURPRISE_MODES,
        default=None,
        help="(--init-profile 併用) tachy.surpriseMode に記録する値（未指定時: observe。既存の強いモードからの弱体化は fail-closed 拒否）",
    )

    p_smk = sub.add_parser(
        "smoke",
        help="origin(GitHub想定)+gitea(並列remote) の一時環境を構築し tachy 全境界を無人 E2E スモーク検証する",
        allow_abbrev=False,
    )
    p_smk.add_argument("--work-dir", default=".tmp/gitea-smoke", help="一時作業ディレクトリ（既定: .tmp/gitea-smoke）")
    p_smk.add_argument("--image", default=DEFAULT_IMAGE, help=f"Gitea Docker イメージ（既定: {DEFAULT_IMAGE}）")
    p_smk.add_argument("--keep-on-failure", action="store_true", help="失敗時のみコンテナと作業ディレクトリを残す")
    p_smk.add_argument("--keep", action="store_true", help="成功時もコンテナと作業ディレクトリを残す")
    p_smk.add_argument(
        "--disable-actions",
        action="store_true",
        help="スモーク用リポジトリ設定で Actions を無効化 (has_actions: false) する",
    )

    p_dn = sub.add_parser("down", help="Gitea コンテナと state-dir を停止・削除する", allow_abbrev=False)
    p_dn.add_argument("--state-dir", default=None, help="`up` で作成した state-dir のパス")
    p_dn.add_argument("--container", default=None, help="削除する Docker コンテナ名")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "up":
            meta = provision_gitea_instance(
                state_dir=Path(args.state_dir),
                container_name=args.container,
                image=args.image,
                port=args.port or None,
                owner_user=args.owner,
                bot_user=args.bot_user,
                disable_actions=bool(args.disable_actions),
            )
            print(json.dumps(meta, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "attach":
            inst_path = Path(args.state_dir).resolve() / "instance.json"
            if not inst_path.is_file():
                raise GiteaSandboxError(f"instance.json が見つかりません（先に `up` を実行してください）: {inst_path}")
            meta = json.loads(inst_path.read_text(encoding="utf-8"))
            res = attach_parallel_gitea_remote(
                repo_dir=Path(args.cwd),
                instance_meta=meta,
                remote_name=args.remote,
                repo_name=args.repo_name,
                base_branch=args.base,
                required_check=args.check,
                set_default_tachy_remote=bool(args.set_default_remote),
                disable_actions=bool(args.disable_actions),
                init_profile=args.init_profile,
                surprise_mode=args.surprise,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "smoke":
            res = run_full_parallel_smoke(
                work_root=Path(args.work_dir),
                image=args.image,
                keep_on_failure=bool(args.keep_on_failure),
                keep=bool(args.keep),
                disable_actions=bool(args.disable_actions),
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "down":
            res = teardown_gitea_instance(
                state_dir=Path(args.state_dir) if args.state_dir else None,
                container_name=args.container,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        raise GiteaSandboxError(f"未知のサブコマンド: {args.cmd}")
    except GiteaSandboxError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
