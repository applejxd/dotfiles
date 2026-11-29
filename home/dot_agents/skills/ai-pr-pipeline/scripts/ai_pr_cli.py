#!/usr/bin/env python3
"""GitHub / Gitea 両対応の汎用 ai/* PR 提出・片付け CLI（標準ライブラリのみ・Python 3.11+）。

各リポジトリへ独自スクリプトを複製せず、以下を共通入口として強制する:
- 対象リポジトリの origin URL からプラットフォーム（github / gitea）・ホスト・owner/repo・
  既定ベースブランチを自動判別する。
- 作業枝は ai/<slug> のみ、push は非強制、.github/workflows/**・.gitea/workflows/** の変更は
  入口で即座に拒否する。
- push 前に gitleaks（利用可能な場合）で秘密スキャンを実行する。
- GitHub は専用 GitHub App の短命トークン、Gitea は専用 Bot アカウントの PAT を一時 askpass で
  渡し、トークン・秘密鍵・JWT をコマンドライン引数や標準出力へ出さない。
- PR 作成後に Squash Auto-Merge を予約し、マージ後は PR の終端状態と先端 SHA の一致を API で
  照合してからローカル worktree・枝の削除とベースブランチ ff-only 同期を行う。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

AI_BRANCH_RE = re.compile(r"^ai/[a-z0-9][a-z0-9._-]{0,63}$")
CONVENTIONAL_TITLE_RE = re.compile(
    r"^(feat|fix|docs|chore|refactor|test|ci|build|perf|style|revert)(\([a-z0-9._/-]+\))?!?:\s+\S.+$"
)
WORKFLOW_PATH_RE = re.compile(r"^\.(github|gitea)/(workflows|actions)/", re.IGNORECASE)
SAFE_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
SAFE_WORKFLOW_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.ya?ml$")
DEFAULT_PROFILE_PATH = Path.home() / ".config" / "ai-pr" / "profiles.json"
LEGACY_DOTFILES_APP_DIR = Path.home() / ".config" / "dotfiles-ai"


class AiPrCliError(RuntimeError):
    """ai_pr_cli のユーザー向けエラー。"""


@dataclass(frozen=True)
class RepoTarget:
    platform: str  # "github" | "gitea"
    host: str
    scheme: str  # "https" | "http"
    owner: str
    repo: str
    base_branch: str
    remote_url: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def web_base(self) -> str:
        return f"{self.scheme}://{self.host}"

    @property
    def api_base(self) -> str:
        if self.platform == "github":
            if self.host.lower() == "github.com":
                return "https://api.github.com"
            return f"{self.web_base}/api/v3"
        return f"{self.web_base}/api/v1"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def validate_ai_branch(branch: str) -> str:
    name = branch.strip()
    if not AI_BRANCH_RE.match(name) or ".." in name or name.endswith("."):
        raise AiPrCliError(f"ブランチ名は ai/<英小文字・数字・._-> の形式にしてください: {branch!r}")
    return name


def validate_pr_title(title: str) -> str:
    cleaned = title.strip()
    if not CONVENTIONAL_TITLE_RE.match(cleaned):
        raise AiPrCliError(
            f"PR タイトルは Conventional Commits 形式にしてください（例: 'feat: ...'）: {cleaned!r}"
        )
    return cleaned


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and proc.returncode != 0:
        raise AiPrCliError(f"git {' '.join(args)} が失敗しました:\n{proc.stderr.strip()}")
    return proc


def _main_worktree_root(cwd: Path) -> Path:
    common = _git(cwd, "rev-parse", "--git-common-dir").stdout.strip()
    common_path = Path(common)
    if not common_path.is_absolute():
        common_path = (cwd / common_path).resolve()
    return common_path.parent


def sanitize_remote_url(url: str) -> str:
    """ログ・エラー出力向けに URL の userinfo（認証トークン等）を除去する。"""
    raw = url.strip()
    if "://" not in raw:
        return raw
    parsed = urllib.parse.urlparse(raw)
    if parsed.username is None and parsed.password is None:
        return raw
    netloc = parsed.hostname or ""
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    return urllib.parse.urlunparse(parsed._replace(netloc=netloc))


def parse_remote_url(url: str, *, platform_hint: str | None = None) -> tuple[str, str, str, str, str]:
    """Git remote URL から (platform, scheme, host, owner, repo) を抽出する。

    SSH URL（ssh://... または git@host:...）では SSH ポートを HTTP API ホストへ引き継がない。
    """
    raw = url.strip()
    scheme = "https"
    host = ""
    path = ""

    # SCP 形式: git@host:owner/repo(.git)
    scp = re.match(r"^(?:[^@]+@)?([^:/\s]+):([^/\s].+)$", raw)
    if scp and "://" not in raw:
        host = scp.group(1)
        path = scp.group(2)
    else:
        parsed = urllib.parse.urlparse(raw)
        if not parsed.hostname or not parsed.path:
            raise AiPrCliError(f"origin URL を解釈できません: {sanitize_remote_url(url)!r}")
        is_ssh = parsed.scheme.lower() in ("ssh", "git+ssh")
        scheme = "http" if parsed.scheme.lower() == "http" else "https"
        host = parsed.hostname
        if parsed.port and not is_ssh:
            host = f"{host}:{parsed.port}"
        path = parsed.path.lstrip("/")

    path = re.sub(r"\.git$", "", path.rstrip("/"))
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        raise AiPrCliError(f"owner/repo を origin URL から取得できません: {sanitize_remote_url(url)!r}")
    owner, repo = parts[-2], parts[-1]

    if host.lower() == "ssh.github.com":
        host = "github.com"

    if platform_hint:
        platform = platform_hint.lower()
    elif host.lower() == "github.com" or host.lower().endswith(".github.com"):
        platform = "github"
    else:
        platform = "gitea"
    if platform not in ("github", "gitea"):
        raise AiPrCliError(f"未対応の platform です: {platform!r}")
    return platform, scheme, host, owner, repo


def apply_profile_base_url(target: RepoTarget, profile: dict[str, object]) -> RepoTarget:
    """プロファイルに base_url が指定されていれば scheme / host を上書きする（SSH origin や非標準 HTTP ポート対応）。"""
    raw_base = str(profile.get("base_url") or "").strip()
    if not raw_base:
        return target
    parsed = urllib.parse.urlparse(raw_base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise AiPrCliError(f"プロファイルの base_url が不正です: {raw_base!r}")
    host = parsed.hostname
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return RepoTarget(
        platform=target.platform,
        host=host,
        scheme=parsed.scheme,
        owner=target.owner,
        repo=target.repo,
        base_branch=target.base_branch,
        remote_url=target.remote_url,
    )


def detect_base_branch(cwd: Path, explicit: str | None = None) -> str:
    if explicit:
        return explicit.strip()
    # 1. develop がリモートにあれば develop を既定とする
    if _git(cwd, "show-ref", "--verify", "--quiet", "refs/remotes/origin/develop", check=False).returncode == 0:
        return "develop"
    # 2. origin/HEAD の指す先
    sym = _git(cwd, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False)
    if sym.returncode == 0 and sym.stdout.strip().startswith("origin/"):
        return sym.stdout.strip().removeprefix("origin/")
    # 3. main / master フォールバック
    for cand in ("main", "master"):
        if _git(cwd, "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{cand}", check=False).returncode == 0:
            return cand
    return "main"


def detect_repo_target(
    cwd: Path,
    *,
    platform_hint: str | None = None,
    base_branch: str | None = None,
) -> RepoTarget:
    remote_url = _git(cwd, "remote", "get-url", "origin").stdout.strip()
    platform, scheme, host, owner, repo = parse_remote_url(remote_url, platform_hint=platform_hint)
    base = detect_base_branch(cwd, explicit=base_branch)
    return RepoTarget(
        platform=platform,
        host=host,
        scheme=scheme,
        owner=owner,
        repo=repo,
        base_branch=base,
        remote_url=sanitize_remote_url(remote_url),
    )


def load_profiles(profile_path: Path | None = None) -> dict[str, object]:
    path = (profile_path or Path(os.environ.get("AI_PR_PROFILES", str(DEFAULT_PROFILE_PATH)))).expanduser()
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise AiPrCliError(f"プロファイル JSON の形式が不正です: {path}")
        return data
    return {}


def resolve_platform_profile(target: RepoTarget, profiles: dict[str, object]) -> dict[str, object]:
    hosts = profiles.get("hosts")
    if isinstance(hosts, dict):
        for key in (target.host, target.host.lower(), target.web_base):
            if key in hosts and isinstance(hosts[key], dict):
                return dict(hosts[key])
    section = profiles.get(target.platform)
    if isinstance(section, dict):
        return dict(section)
    # GitHub 用レガシー設定 (~/.config/dotfiles-ai/app.json) へフォールバック
    if target.platform == "github":
        legacy_dir = Path(os.environ.get("DOTFILES_AI_APP_DIR", str(LEGACY_DOTFILES_APP_DIR))).expanduser()
        legacy_json = legacy_dir / "app.json"
        if legacy_json.is_file():
            meta = json.loads(legacy_json.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                meta.setdefault("pem_path", str(legacy_dir / "app.pem"))
                return meta
    raise AiPrCliError(
        f"{target.platform} ({target.host}) の認証プロファイルが見つかりません。"
        f" {DEFAULT_PROFILE_PATH} を設定してください。"
    )


def _find_openssl() -> str:
    found = shutil.which("openssl")
    if found:
        return found
    if os.name == "nt":
        for cand in (
            r"C:\Program Files\Git\mingw64\bin\openssl.exe",
            r"C:\Program Files\Git\usr\bin\openssl.exe",
        ):
            if Path(cand).is_file():
                return cand
    raise AiPrCliError("openssl が見つかりません（GitHub App JWT 署名に必要）")


def _sign_rs256(signing_input: bytes, pem_path: Path) -> bytes:
    try:
        openssl = _find_openssl()
    except AiPrCliError:
        try:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import padding
        except ImportError as exc:
            raise AiPrCliError("openssl も cryptography も利用できません") from exc
        key = serialization.load_pem_private_key(pem_path.read_bytes(), password=None)
        return key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr]

    proc = subprocess.run(
        [openssl, "dgst", "-sha256", "-sign", str(pem_path)],
        input=signing_input,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AiPrCliError(f"openssl での JWT 署名に失敗しました（exit {proc.returncode}）")
    return proc.stdout


def build_github_app_jwt(app_id: int, pem_path: Path, *, now: int | None = None) -> str:
    ts = int(time.time()) if now is None else now
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url(
        json.dumps({"iat": ts - 60, "exp": ts + 540, "iss": str(app_id)}, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = _b64url(_sign_rs256(signing_input, pem_path))
    return f"{header}.{payload}.{sig}"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Authorization ヘッダを別ホストへ漏洩させないためリダイレクトを拒否する。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise AiPrCliError(f"予期しないリダイレクト (HTTP {code}) を拒否しました: {sanitize_remote_url(newurl)}")


_HTTP_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def _http_json(
    method: str,
    url: str,
    *,
    auth_header: str,
    accept: str = "application/json",
    body: object | None = None,
) -> object:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "Accept": accept,
        "Authorization": auth_header,
        "User-Agent": "ai-pr-cli",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _HTTP_OPENER.open(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:400]
        raise AiPrCliError(f"API {method} {url} が失敗しました (HTTP {exc.code}): {err_body}") from None
    except urllib.error.URLError as exc:
        raise AiPrCliError(f"API {method} {url} への接続に失敗しました: {exc.reason}") from None


def mint_auth(target: RepoTarget, profile: dict[str, object]) -> tuple[str, str, str]:
    """(git_user, secret_token, api_auth_header) を返す。"""
    if target.platform == "github":
        app_id = int(profile["app_id"])  # type: ignore[arg-type]
        installation_id = int(profile["installation_id"])  # type: ignore[arg-type]
        pem_path = Path(str(profile["pem_path"])).expanduser()
        if not pem_path.is_file():
            raise AiPrCliError(f"GitHub App 秘密鍵が見つかりません: {pem_path}")
        jwt_token = build_github_app_jwt(app_id, pem_path)
        data = _http_json(
            "POST",
            f"{target.api_base}/app/installations/{installation_id}/access_tokens",
            auth_header=f"Bearer {jwt_token}",
            accept="application/vnd.github+json",
            body={},
        )
        token = str(data.get("token", "")) if isinstance(data, dict) else ""
        if not token:
            raise AiPrCliError("GitHub App の Installation Token を取得できませんでした")
        return "x-access-token", token, f"Bearer {token}"

    # Gitea
    bot_user = str(profile.get("bot_user") or "ai-bot").strip()
    if not SAFE_USER_RE.match(bot_user):
        raise AiPrCliError(f"bot_user の形式が不正です（英数字と ._- のみ許可）: {bot_user!r}")
    token = ""
    if profile.get("token_file"):
        tf = Path(str(profile["token_file"])).expanduser()
        if not tf.is_file():
            raise AiPrCliError(f"Gitea Bot トークンファイルが見つかりません: {tf}")
        token = tf.read_text(encoding="utf-8").strip()
    elif profile.get("token"):
        token = str(profile["token"]).strip()
    elif os.environ.get("GITEA_AI_BOT_TOKEN"):
        token = os.environ["GITEA_AI_BOT_TOKEN"].strip()
    if not token:
        raise AiPrCliError("Gitea Bot トークンが未設定です（token_file または GITEA_AI_BOT_TOKEN を設定）")
    return bot_user, token, f"token {token}"


def _ensure_clean_worktree(root: Path) -> None:
    st = _git(root, "status", "--porcelain").stdout.strip()
    if st:
        raise AiPrCliError(f"未コミット変更が残っています。コミット後に submit してください:\n{st}")


def _changed_files_from_base(root: Path, base_branch: str) -> list[str]:
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", "diff", "--no-renames", "-z", "--name-only", f"origin/{base_branch}...HEAD"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise AiPrCliError(f"git diff --name-only が失敗しました:\n{err}")
    return [chunk.decode("utf-8", errors="surrogateescape") for chunk in proc.stdout.split(b"\0") if chunk]


def _run_gitleaks(root: Path, base_branch: str) -> None:
    gitleaks = shutil.which("gitleaks")
    if not gitleaks:
        return
    proc = subprocess.run(
        [gitleaks, "git", "--log-opts", f"origin/{base_branch}..HEAD", "--redact"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise AiPrCliError(f"gitleaks が秘密候補を検出しました（push 中止）:\n{proc.stderr.strip()[:400]}")


def _push_with_askpass(root: Path, target: RepoTarget, branch: str, git_user: str, token: str) -> None:
    """認証トークンをプロセス引数・URL に露出させず一時 GIT_ASKPASS で非強制 push する。"""
    if not SAFE_USER_RE.match(git_user):
        raise AiPrCliError(f"git_user の形式が不正です: {git_user!r}")
    push_url = f"{target.web_base}/{target.owner}/{target.repo}.git"
    with tempfile.TemporaryDirectory(prefix="ai-pr-askpass-") as tmp:
        tmp_dir = Path(tmp)
        user_file = tmp_dir / "user"
        user_file.write_text(git_user, encoding="utf-8")
        secret_file = tmp_dir / "secret"
        secret_file.write_text(token, encoding="utf-8")
        if os.name != "nt":
            user_file.chmod(0o600)
            secret_file.chmod(0o600)

        if os.name == "nt":
            askpass = tmp_dir / "askpass.cmd"
            askpass.write_text(
                "@echo off\r\n"
                "setlocal enabledelayedexpansion\r\n"
                'echo %~1 | findstr /I "Username" >nul\r\n'
                "if %errorlevel%==0 (\r\n"
                f'  set /p USR=<"{user_file}"\r\n'
                "  echo !USR!\r\n"
                ") else (\r\n"
                f'  set /p SEC=<"{secret_file}"\r\n'
                "  echo !SEC!\r\n"
                ")\r\n",
                encoding="ascii",
            )
        else:
            askpass = tmp_dir / "askpass.sh"
            askpass.write_text(
                "#!/bin/sh\n"
                'case "$1" in\n'
                f'  *Username*) cat "{user_file}" ;;\n'
                f'  *) cat "{secret_file}" ;;\n'
                "esac\n",
                encoding="utf-8",
            )
            askpass.chmod(0o700)

        env = dict(os.environ)
        env["GIT_ASKPASS"] = str(askpass)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "never"
        refspec = f"refs/heads/{branch}:refs/heads/{branch}"
        proc = subprocess.run(
            ["git", "-c", "credential.helper=", "push", push_url, refspec],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            safe_err = proc.stderr.replace(token, "***") if token else proc.stderr
            raise AiPrCliError(f"git push ({branch}) に失敗しました:\n{safe_err.strip()[:500]}")


# --- Platform-specific PR API helpers ---


def _github_create_or_update_pr(
    target: RepoTarget, branch: str, title: str, body: str, auth_header: str
) -> dict[str, object]:
    q = urllib.parse.urlencode({"state": "open", "head": f"{target.owner}:{branch}"})
    existing = _http_json(
        "GET",
        f"{target.api_base}/repos/{target.full_name}/pulls?{q}",
        auth_header=auth_header,
        accept="application/vnd.github+json",
    )
    if isinstance(existing, list) and existing:
        pr = existing[0]
        return _http_json(  # type: ignore[return-value]
            "PATCH",
            f"{target.api_base}/repos/{target.full_name}/pulls/{pr['number']}",
            auth_header=auth_header,
            accept="application/vnd.github+json",
            body={"title": title, "body": body},
        )
    return _http_json(  # type: ignore[return-value]
        "POST",
        f"{target.api_base}/repos/{target.full_name}/pulls",
        auth_header=auth_header,
        accept="application/vnd.github+json",
        body={"title": title, "body": body, "head": branch, "base": target.base_branch},
    )


def _github_enable_auto_merge(target: RepoTarget, node_id: str, title: str, summary: str, auth_header: str) -> tuple[bool, str]:
    gql_url = "https://api.github.com/graphql" if target.host.lower() == "github.com" else f"{target.web_base}/api/graphql"
    query = """
    mutation($prId: ID!, $headline: String!, $body: String!) {
      enablePullRequestAutoMerge(input: {
        pullRequestId: $prId,
        mergeMethod: SQUASH,
        commitHeadline: $headline,
        commitBody: $body
      }) {
        pullRequest { number }
      }
    }
    """
    try:
        resp = _http_json(
            "POST",
            gql_url,
            auth_header=auth_header,
            accept="application/vnd.github+json",
            body={"query": query, "variables": {"prId": node_id, "headline": title, "body": summary}},
        )
        if isinstance(resp, dict) and resp.get("errors"):
            msg = "; ".join(str(e.get("message", e)) for e in resp["errors"])
            return False, msg
        return True, "enabled"
    except AiPrCliError as exc:
        return False, str(exc)


def _gitea_create_or_update_pr(
    target: RepoTarget, branch: str, title: str, body: str, auth_header: str
) -> dict[str, object]:
    open_prs = _http_json(
        "GET",
        f"{target.api_base}/repos/{target.full_name}/pulls?state=open&limit=50",
        auth_header=auth_header,
    )
    if isinstance(open_prs, list):
        for pr in open_prs:
            head = pr.get("head") or {}
            if head.get("ref") == branch:
                return _http_json(  # type: ignore[return-value]
                    "PATCH",
                    f"{target.api_base}/repos/{target.full_name}/pulls/{pr['number']}",
                    auth_header=auth_header,
                    body={"title": title, "body": body},
                )
    return _http_json(  # type: ignore[return-value]
        "POST",
        f"{target.api_base}/repos/{target.full_name}/pulls",
        auth_header=auth_header,
        body={"title": title, "body": body, "head": branch, "base": target.base_branch},
    )


def _gitea_enable_auto_merge(
    target: RepoTarget, pr_number: int, head_sha: str, auth_header: str
) -> tuple[bool, str]:
    try:
        _http_json(
            "POST",
            f"{target.api_base}/repos/{target.full_name}/pulls/{pr_number}/merge",
            auth_header=auth_header,
            body={
                "Do": "squash",
                "merge_when_checks_succeed": True,
                "delete_branch_after_merge": True,
                "head_commit_id": head_sha,
            },
        )
        return True, "scheduled"
    except AiPrCliError as exc:
        return False, str(exc)


def _verify_pr_merged_on_remote(target: RepoTarget, branch: str, local_sha: str, auth_header: str) -> tuple[bool, str]:
    if target.platform == "github":
        q_open = urllib.parse.urlencode({"state": "open", "head": f"{target.owner}:{branch}"})
        opens = _http_json(
            "GET",
            f"{target.api_base}/repos/{target.full_name}/pulls?{q_open}",
            auth_header=auth_header,
            accept="application/vnd.github+json",
        )
        if isinstance(opens, list) and opens:
            return False, "open PR が存在"
        q_closed = urllib.parse.urlencode(
            {"state": "closed", "head": f"{target.owner}:{branch}", "sort": "updated", "direction": "desc", "per_page": 20}
        )
        closed = _http_json(
            "GET",
            f"{target.api_base}/repos/{target.full_name}/pulls?{q_closed}",
            auth_header=auth_header,
            accept="application/vnd.github+json",
        )
        if isinstance(closed, list):
            for pr in closed:
                head_sha = str((pr.get("head") or {}).get("sha") or "")
                if head_sha == local_sha:
                    if pr.get("merged_at"):
                        return True, f"PR #{pr.get('number')} merged ({local_sha[:8]})"
                    return False, f"PR #{pr.get('number')} は未マージで close"
        return False, "一致する merged PR が見つからない"

    # Gitea
    for state in ("open", "closed"):
        prs = _http_json(
            "GET",
            f"{target.api_base}/repos/{target.full_name}/pulls?state={state}&limit=50",
            auth_header=auth_header,
        )
        if not isinstance(prs, list):
            continue
        for pr in prs:
            head = pr.get("head") or {}
            if head.get("ref") != branch:
                continue
            if state == "open":
                return False, f"open PR #{pr.get('number')} が存在"
            if str(head.get("sha") or "") == local_sha:
                if pr.get("merged"):
                    return True, f"PR #{pr.get('number')} merged ({local_sha[:8]})"
                return False, f"PR #{pr.get('number')} は未マージで close"
    return False, "一致する merged PR が見つからない"


# --- Subcommands ---


def cmd_detect(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    target = detect_repo_target(cwd, platform_hint=args.platform, base_branch=args.base)
    print(
        json.dumps(
            {
                "platform": target.platform,
                "host": target.host,
                "owner": target.owner,
                "repo": target.repo,
                "base_branch": target.base_branch,
                "api_base": target.api_base,
                "remote_url": target.remote_url,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_check_auth(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    target = detect_repo_target(cwd, platform_hint=args.platform, base_branch=args.base)
    profiles = load_profiles(Path(args.profiles) if args.profiles else None)
    profile = resolve_platform_profile(target, profiles)
    target = apply_profile_base_url(target, profile)
    git_user, _token, auth_header = mint_auth(target, profile)
    accept = "application/vnd.github+json" if target.platform == "github" else "application/json"
    repo_info = _http_json("GET", f"{target.api_base}/repos/{target.full_name}", auth_header=auth_header, accept=accept)
    out = {
        "ok": True,
        "platform": target.platform,
        "repo": target.full_name,
        "git_user": git_user,
        "default_branch": repo_info.get("default_branch") if isinstance(repo_info, dict) else None,
        "allow_squash_merge": repo_info.get("allow_squash_merge") if isinstance(repo_info, dict) else None,
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0


def _render_codeowners_content(
    platform: str,
    owner: str,
    *,
    protect_paths: Sequence[str] = (),
    include_agent_docs: bool = True,
) -> tuple[str, str]:
    """(配置相対パス, CODEOWNERS 本文) を返す。"""
    clean_owner = owner.lstrip("@").strip()
    if not SAFE_USER_RE.match(clean_owner):
        raise AiPrCliError(f"--owner の形式が不正です（英数字と ._- のみ許可）: {owner!r}")

    if platform == "github":
        lines = [
            "# GitHub 用 CODEOWNERS（最優先パス .github/CODEOWNERS に配置。末尾に * は書かない）",
            f"/.github/CODEOWNERS @{clean_owner}",
            f"/CODEOWNERS @{clean_owner}",
            f"/docs/CODEOWNERS @{clean_owner}",
            f"/.github/workflows/ @{clean_owner}",
            f"/.github/actions/ @{clean_owner}",
        ]
        if include_agent_docs:
            lines.extend([f"/AGENTS.md @{clean_owner}", f"/CLAUDE.md @{clean_owner}"])
        for p in protect_paths:
            norm = p.strip().lstrip("/")
            if norm:
                lines.append(f"/{norm} @{clean_owner}")
        return ".github/CODEOWNERS", "\n".join(lines) + "\n"

    # Gitea (Go regexp, ルート最優先)
    lines = [
        "# Gitea 用 CODEOWNERS（最優先パス ルート CODEOWNERS・Go 正規表現。末尾に .* は書かない）",
        f"(docs/|\\.gitea/)?CODEOWNERS @{clean_owner}",
        f"\\.(gitea|github)/(workflows|actions)/.* @{clean_owner}",
    ]
    if include_agent_docs:
        lines.extend([f"AGENTS\\.md @{clean_owner}", f"CLAUDE\\.md @{clean_owner}"])
    for p in protect_paths:
        norm = p.strip().lstrip("/")
        if norm:
            lines.append(f"{norm} @{clean_owner}")
    return "CODEOWNERS", "\n".join(lines) + "\n"


def _github_ruleset_payload(base_branch: str, required_check: str, *, include_admin_bypass: bool = True) -> dict[str, object]:
    bypass = (
        [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"}]
        if include_admin_bypass
        else []
    )
    return {
        "name": f"protect-{base_branch}-ai-pr",
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [f"refs/heads/{base_branch}"], "exclude": []}},
        "bypass_actors": bypass,
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 0,
                    "dismiss_stale_reviews_on_push": True,
                    "require_code_owner_review": True,
                    "require_last_push_approval": False,
                    "required_review_thread_resolution": False,
                    "allowed_merge_methods": ["squash"],
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": True,
                    "do_not_enforce_on_create": False,
                    "required_status_checks": [{"context": required_check, "integration_id": 15368}],
                },
            },
        ],
    }


def _gitea_branch_protection_payload(base_branch: str, required_check: str) -> dict[str, object]:
    return {
        "branch_name": base_branch,
        "rule_name": base_branch,
        "enable_push": False,
        "enable_push_whitelist": False,
        "enable_status_check": True,
        "status_check_contexts": [required_check],
        "required_approvals": 0,
        "block_on_codeowner_reviews": True,
        "dismiss_stale_approvals": True,
        "block_on_outdated_branch": True,
        "block_admin_merge_override": True,
    }


def _require_human_tty(target: RepoTarget, summary_lines: Sequence[str], *, action_label: str = "tachy init --apply") -> None:
    """人間専用操作（`tachy init --apply` / `tachy promote`）は対話端末（TTY）からの明示確認を必須とする。"""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise AiPrCliError(
            f"{action_label} は人間の対話端末（TTY）からのみ実行できます（エージェントや非対話シェルからは実行禁止）。"
        )
    print(
        f"\n[{action_label}] リモート操作を実行します: {target.platform} / {target.full_name} ({target.api_base})",
        flush=True,
    )
    for ln in summary_lines:
        print(f"  - {ln}", flush=True)
    try:
        answer = input(f"続行するには '{target.full_name}' を入力してください: ").strip()
    except EOFError:
        answer = ""
    if answer != target.full_name:
        raise AiPrCliError("確認入力が一致しないためキャンセルされました。")


def _apply_github_remote(target: RepoTarget, required_check: str) -> dict[str, object]:
    gh = shutil.which("gh")
    if not gh:
        raise AiPrCliError("gh CLI が PATH に見つかりません（GitHub の --apply には人間ログイン済みの gh が必要）。")
    ruleset_payload = _github_ruleset_payload(target.base_branch, required_check)

    # 1. リポジトリ基本設定（Squash / Auto-Merge / 自動ブランチ削除）
    repo_patch = {
        "allow_squash_merge": True,
        "allow_auto_merge": True,
        "delete_branch_on_merge": True,
    }
    p_repo = subprocess.run(
        [gh, "api", "-X", "PATCH", f"repos/{target.full_name}", "--input", "-"],
        input=json.dumps(repo_patch),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if p_repo.returncode != 0:
        raise AiPrCliError(f"gh api PATCH repos/{target.full_name} に失敗しました:\n{p_repo.stderr.strip()[:400]}")

    # 2. 既存同名 Ruleset があれば更新、無ければ作成
    p_list = subprocess.run(
        [gh, "api", f"repos/{target.full_name}/rulesets"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    existing_id = None
    if p_list.returncode == 0 and p_list.stdout.strip():
        try:
            for rs in json.loads(p_list.stdout):
                if isinstance(rs, dict) and rs.get("name") == ruleset_payload["name"]:
                    existing_id = rs.get("id")
                    break
        except json.JSONDecodeError:
            pass

    method = "PUT" if existing_id else "POST"
    endpoint = f"repos/{target.full_name}/rulesets/{existing_id}" if existing_id else f"repos/{target.full_name}/rulesets"
    p_rs = subprocess.run(
        [gh, "api", "-X", method, endpoint, "--input", "-"],
        input=json.dumps(ruleset_payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if p_rs.returncode != 0:
        raise AiPrCliError(f"Ruleset の{method}に失敗しました:\n{p_rs.stderr.strip()[:400]}")
    rs_data = json.loads(p_rs.stdout) if p_rs.stdout.strip() else {}
    return {
        "repo_settings": "updated",
        "ruleset_action": "updated" if existing_id else "created",
        "ruleset_id": rs_data.get("id"),
        "ruleset_name": ruleset_payload["name"],
    }


def _apply_gitea_remote(target: RepoTarget, required_check: str, bot_user: str) -> dict[str, object]:
    owner_token = os.environ.get("GITEA_OWNER_TOKEN", "").strip()
    if not owner_token:
        raise AiPrCliError(
            "Gitea の --apply にはリポジトリ所有者のトークンが必要です。実行時だけ GITEA_OWNER_TOKEN 環境変数を渡してください。"
        )
    auth = f"token {owner_token}"
    # 1. Squash のみ許可 + 自動ブランチ削除
    _http_json(
        "PATCH",
        f"{target.api_base}/repos/{target.full_name}",
        auth_header=auth,
        body={
            "allow_merge_commits": False,
            "allow_rebase": False,
            "allow_rebase_explicit": False,
            "allow_fast_forward_only_merge": False,
            "allow_squash_merge": True,
            "default_merge_style": "squash",
            "default_delete_branch_after_merge": True,
        },
    )
    # 2. Bot を Write Collaborator に追加
    _http_json(
        "PUT",
        f"{target.api_base}/repos/{target.full_name}/collaborators/{urllib.parse.quote(bot_user, safe='')}",
        auth_header=auth,
        body={"permission": "write"},
    )
    # 3. Branch Protection 作成または更新
    bp_payload = _gitea_branch_protection_payload(target.base_branch, required_check)
    existing = _http_json("GET", f"{target.api_base}/repos/{target.full_name}/branch_protections", auth_header=auth)
    has_rule = isinstance(existing, list) and any(
        isinstance(item, dict) and item.get("rule_name") == target.base_branch for item in existing
    )
    if has_rule:
        _http_json(
            "PATCH",
            f"{target.api_base}/repos/{target.full_name}/branch_protections/{urllib.parse.quote(target.base_branch, safe='')}",
            auth_header=auth,
            body=bp_payload,
        )
        bp_action = "updated"
    else:
        _http_json(
            "POST",
            f"{target.api_base}/repos/{target.full_name}/branch_protections",
            auth_header=auth,
            body=bp_payload,
        )
        bp_action = "created"
    return {
        "repo_settings": "updated",
        "bot_collaborator": bot_user,
        "branch_protection_action": bp_action,
        "branch_protection_rule": target.base_branch,
    }


def cmd_init(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    target = detect_repo_target(cwd, platform_hint=args.platform, base_branch=args.base)
    profiles = load_profiles(Path(args.profiles) if args.profiles else None)
    bot_user = "ai-bot"
    try:
        profile = resolve_platform_profile(target, profiles)
        target = apply_profile_base_url(target, profile)
        if profile.get("bot_user"):
            bot_user = str(profile["bot_user"]).strip()
    except AiPrCliError:
        pass

    owner = args.owner or target.owner
    required_check = args.check.strip()
    co_rel, co_content = _render_codeowners_content(
        target.platform,
        owner,
        protect_paths=args.protect or [],
        include_agent_docs=not args.no_agent_docs,
    )
    co_path = cwd / co_rel
    co_exists = co_path.exists()

    if args.dry_run and args.apply:
        raise AiPrCliError("--dry-run と --apply は同時に指定できません。")

    # --apply 時はローカルファイルへ書く前に人間の対話確認を行う（拒否時にゴミを残さない）
    remote_result: dict[str, object] = {"mode": "dry-run" if args.dry_run else ("apply" if args.apply else "local-only")}
    if target.platform == "github":
        payload = _github_ruleset_payload(target.base_branch, required_check)
        remote_result["ruleset_payload"] = payload
        remote_result["manual_steps"] = [
            "1. GitHub App のインストール設定に対象リポジトリを追加する（Web UI）",
            f"2. {co_rel} と CI ワークフロー（codeowners/errors 0件チェック含む）を人間がコミット・push する",
            "3. まだ Ruleset 未適用なら、人間端末から `tachy init --apply`（または出力 payload を gh api へ投入）を実行する",
        ]
        if args.apply:
            _require_human_tty(
                target,
                [
                    "リポジトリ設定: allow_squash_merge=true, allow_auto_merge=true, delete_branch_on_merge=true",
                    f"Ruleset '{payload['name']}' を {target.base_branch} へ作成/更新"
                    f"（0承認 + CODEOWNERS + 必須チェック '{required_check}'）",
                ],
            )
            remote_result["applied"] = _apply_github_remote(target, required_check)
    else:
        payload = _gitea_branch_protection_payload(target.base_branch, required_check)
        remote_result["branch_protection_payload"] = payload
        remote_result["manual_steps"] = [
            "1. サーバ側へ pre-receive hook を配置: "
            "~/.agents/skills/ai-pr-pipeline/assets/pre-receive-block-workflows.sh "
            "-> <repo>.git/hooks/pre-receive.d/block-workflows (chmod 755)",
            f"2. {co_rel} と CI ワークフロー（または中央 Scoped Workflows）を人間がコミット・push する",
            "3. まだ Branch Protection 未適用なら、人間端末から `GITEA_OWNER_TOKEN=... tachy init --apply` を実行する",
        ]
        if args.apply:
            _require_human_tty(
                target,
                [
                    "リポジトリ設定: Squash のみ許可 + default_delete_branch_after_merge=true",
                    f"Write Collaborator 追加: {bot_user}",
                    f"Branch Protection '{target.base_branch}' を作成/更新"
                    f"（0承認 + block_on_codeowner_reviews + 必須チェック '{required_check}'）",
                ],
            )
            remote_result["applied"] = _apply_gitea_remote(target, required_check, bot_user)

    # CODEOWNERS の生成（--apply が承認された後、または既定のローカル初期化時のみ書き込む）
    if args.dry_run:
        co_status = "would_skip_existing" if (co_exists and not args.force) else "would_write"
    elif co_exists and not args.force:
        co_status = "skipped_existing"
    else:
        co_path.parent.mkdir(parents=True, exist_ok=True)
        co_path.write_text(co_content, encoding="utf-8", newline="\n")
        co_status = "written"

    out = {
        "platform": target.platform,
        "repo": target.full_name,
        "base_branch": target.base_branch,
        "codeowners_path": co_rel,
        "codeowners_status": co_status,
        "codeowners_preview": co_content if args.dry_run else None,
        "remote": remote_result,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """対象リポジトリの認証・設定・CODEOWNERS・保護ルールの状態を読み取り専用で一括診断する。"""
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    target = detect_repo_target(cwd, platform_hint=args.platform, base_branch=args.base)
    profiles = load_profiles(Path(args.profiles) if args.profiles else None)
    checks: list[dict[str, object]] = []

    # 1. ローカル CODEOWNERS の配置確認
    expected_co = ".github/CODEOWNERS" if target.platform == "github" else "CODEOWNERS"
    checks.append(
        {
            "name": "local-codeowners",
            "ok": (cwd / expected_co).is_file(),
            "detail": f"{expected_co} {'あり' if (cwd / expected_co).is_file() else '未配置'}",
        }
    )

    # 2. プロファイル認証 + リモート読み取り診断
    try:
        profile = resolve_platform_profile(target, profiles)
        target = apply_profile_base_url(target, profile)
        git_user, _token, auth_header = mint_auth(target, profile)
        checks.append({"name": "auth", "ok": True, "detail": f"{target.platform} ({git_user})"})
    except AiPrCliError as exc:
        checks.append({"name": "auth", "ok": False, "detail": str(exc)})
        summary = {"ok": False, "platform": target.platform, "repo": target.full_name, "checks": checks}
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 1

    accept = "application/vnd.github+json" if target.platform == "github" else "application/json"
    repo_info = _http_json("GET", f"{target.api_base}/repos/{target.full_name}", auth_header=auth_header, accept=accept)
    if isinstance(repo_info, dict):
        squash_ok = bool(repo_info.get("allow_squash_merge"))
        checks.append({"name": "allow-squash-merge", "ok": squash_ok, "detail": str(squash_ok)})
        if target.platform == "github":
            am_ok = bool(repo_info.get("allow_auto_merge"))
            del_ok = bool(repo_info.get("delete_branch_on_merge"))
            checks.append({"name": "allow-auto-merge", "ok": am_ok, "detail": str(am_ok)})
            checks.append({"name": "delete-branch-on-merge", "ok": del_ok, "detail": str(del_ok)})
            try:
                co_err = _http_json(
                    "GET",
                    f"{target.api_base}/repos/{target.full_name}/codeowners/errors?ref={urllib.parse.quote(target.base_branch, safe='')}",
                    auth_header=auth_header,
                    accept=accept,
                )
                errs = co_err.get("errors", []) if isinstance(co_err, dict) else []
                checks.append({"name": "codeowners-errors", "ok": len(errs) == 0, "detail": f"{len(errs)} errors"})
            except AiPrCliError as exc:
                checks.append({"name": "codeowners-errors", "ok": False, "detail": str(exc)})
            try:
                rulesets = _http_json(
                    "GET",
                    f"{target.api_base}/repos/{target.full_name}/rulesets",
                    auth_header=auth_header,
                    accept=accept,
                )
                active_rs = (
                    [r.get("name") for r in rulesets if isinstance(r, dict) and r.get("enforcement") == "active"]
                    if isinstance(rulesets, list)
                    else []
                )
                rs_detail = ", ".join(str(x) for x in active_rs) or "none"
                checks.append({"name": "active-rulesets", "ok": len(active_rs) > 0, "detail": rs_detail})
            except AiPrCliError as exc:
                checks.append({"name": "active-rulesets", "ok": False, "detail": str(exc)})
        else:
            del_ok = bool(repo_info.get("default_delete_branch_after_merge"))
            checks.append({"name": "delete-branch-after-merge", "ok": del_ok, "detail": str(del_ok)})
            try:
                bps = _http_json(
                    "GET",
                    f"{target.api_base}/repos/{target.full_name}/branch_protections",
                    auth_header=auth_header,
                )
                matched = (
                    [b for b in bps if isinstance(b, dict) and b.get("rule_name") == target.base_branch]
                    if isinstance(bps, list)
                    else []
                )
                co_req = bool(matched and matched[0].get("block_on_codeowner_reviews"))
                bp_detail = f"rule={target.base_branch}, codeowner_reviews={co_req}"
                checks.append({"name": "branch-protection", "ok": bool(matched), "detail": bp_detail})
            except AiPrCliError as exc:
                checks.append({"name": "branch-protection", "ok": False, "detail": str(exc)})

    all_ok = all(bool(c.get("ok")) for c in checks)
    print(
        json.dumps(
            {
                "ok": all_ok,
                "platform": target.platform,
                "repo": target.full_name,
                "base_branch": target.base_branch,
                "checks": checks,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if all_ok else 1


def cmd_start(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    target = detect_repo_target(cwd, platform_hint=args.platform, base_branch=args.base)
    branch = validate_ai_branch(f"ai/{args.slug}" if not args.slug.startswith("ai/") else args.slug)
    slug = branch.removeprefix("ai/")
    main_root = _main_worktree_root(cwd)
    wt_path = main_root / ".tmp" / "worktrees" / slug
    if wt_path.exists():
        raise AiPrCliError(f"worktree が既に存在します: {wt_path}")
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    start_ref = args.from_ref or target.base_branch
    _git(main_root, "worktree", "add", "-b", branch, str(wt_path), start_ref)
    print(json.dumps({"branch": branch, "worktree": str(wt_path), "base": start_ref}, ensure_ascii=False))
    return 0


def cmd_submit(args: argparse.Namespace) -> int:
    root = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    target = detect_repo_target(root, platform_hint=args.platform, base_branch=args.base)
    branch = validate_ai_branch(_git(root, "branch", "--show-current").stdout.strip())
    title = validate_pr_title(args.title)
    summary = args.summary.strip()
    _ensure_clean_worktree(root)

    changed = _changed_files_from_base(root, target.base_branch)
    if not changed:
        raise AiPrCliError(f"origin/{target.base_branch} からの差分がありません。")
    workflow_hits = [p for p in changed if WORKFLOW_PATH_RE.match(p)]
    if workflow_hits:
        raise AiPrCliError(
            f"ワークフロー定義の変更は AI から submit できません（人間が push してください）: {workflow_hits}"
        )

    if args.dry_run:
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "platform": target.platform,
                    "repo": target.full_name,
                    "branch": branch,
                    "base": target.base_branch,
                    "title": title,
                    "changed_count": len(changed),
                },
                ensure_ascii=False,
            )
        )
        return 0

    _run_gitleaks(root, target.base_branch)
    profiles = load_profiles(Path(args.profiles) if args.profiles else None)
    profile = resolve_platform_profile(target, profiles)
    target = apply_profile_base_url(target, profile)
    git_user, token, auth_header = mint_auth(target, profile)

    _push_with_askpass(root, target, branch, git_user, token)
    _git(root, "fetch", "origin", branch, check=False)
    _git(root, "branch", f"--set-upstream-to=origin/{branch}", branch, check=False)
    head_sha = _git(root, "rev-parse", "HEAD").stdout.strip()

    if target.platform == "github":
        pr = _github_create_or_update_pr(target, branch, title, summary, auth_header)
        am_ok, am_note = _github_enable_auto_merge(target, str(pr["node_id"]), title, summary, auth_header)
    else:
        pr = _gitea_create_or_update_pr(target, branch, title, summary, auth_header)
        am_ok, am_note = _gitea_enable_auto_merge(target, int(pr["number"]), head_sha, auth_header)

    print(
        json.dumps(
            {
                "platform": target.platform,
                "repo": target.full_name,
                "branch": branch,
                "pr_number": pr.get("number"),
                "pr_url": pr.get("html_url"),
                "auto_merge_enabled": am_ok,
                "auto_merge_note": am_note,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    main_root = _main_worktree_root(cwd)
    target = detect_repo_target(main_root, platform_hint=args.platform, base_branch=args.base)
    _git(main_root, "fetch", "origin", "--prune")

    updated_base = False
    cur_branch = _git(main_root, "branch", "--show-current").stdout.strip()
    if (
        not args.dry_run
        and cur_branch == target.base_branch
        and not _git(main_root, "status", "--porcelain").stdout.strip()
    ):
        updated_base = (
            _git(main_root, "merge", "--ff-only", f"origin/{target.base_branch}", check=False).returncode == 0
        )

    if args.allow_squashed and not args.branch:
        raise AiPrCliError("--allow-squashed は誤削除防止のため --branch と併用してください。")

    wt_root = (main_root / ".tmp" / "worktrees").resolve()
    br_lines = _git(
        main_root,
        "for-each-ref",
        "--format=%(refname:short)\t%(upstream:track)",
        "refs/heads/ai/",
    ).stdout.splitlines()
    upstream_track: dict[str, str] = {}
    targets: list[str] = []
    for ln in br_lines:
        if not ln.strip():
            continue
        name, _, track = ln.partition("\t")
        upstream_track[name.strip()] = track.strip()
        targets.append(name.strip())
    if args.branch:
        targets = [validate_ai_branch(args.branch)]

    wt_map: dict[str, Path] = {}
    cur_wt: Path | None = None
    for ln in _git(main_root, "worktree", "list", "--porcelain").stdout.splitlines():
        if ln.startswith("worktree "):
            cur_wt = Path(ln[len("worktree ") :]).resolve()
        elif ln.startswith("branch refs/heads/") and cur_wt is not None:
            wt_map[ln[len("branch refs/heads/") :]] = cur_wt

    auth_cache: str | None = None

    def get_auth() -> tuple[RepoTarget, str]:
        nonlocal auth_cache, target
        if auth_cache is None:
            profiles = load_profiles(Path(args.profiles) if args.profiles else None)
            profile = resolve_platform_profile(target, profiles)
            target = apply_profile_base_url(target, profile)
            _, _, auth_cache = mint_auth(target, profile)
        return target, auth_cache

    removed_worktrees: list[str] = []
    deleted_branches: list[str] = []
    verified_prs: dict[str, str] = {}
    skipped: list[str] = []

    for branch in targets:
        if _git(main_root, "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{branch}", check=False).returncode == 0:
            skipped.append(f"{branch} (リモートに残存)")
            continue
        track = upstream_track.get(branch, "")
        if (not args.branch or args.allow_squashed or args.verify) and track != "[gone]":
            skipped.append(f"{branch} (未 push または追跡対象外: track={track or 'none'})")
            continue

        is_ancestor = (
            _git(main_root, "merge-base", "--is-ancestor", branch, f"origin/{target.base_branch}", check=False).returncode
            == 0
        )
        verified_note = ""
        if not is_ancestor:
            if args.verify:
                local_sha = _git(main_root, "rev-parse", f"refs/heads/{branch}").stdout.strip()
                resolved_target, auth_header = get_auth()
                ok, reason = _verify_pr_merged_on_remote(resolved_target, branch, local_sha, auth_header)
                if not ok:
                    skipped.append(f"{branch} ({reason})")
                    continue
                verified_note = reason
            elif not args.allow_squashed:
                skipped.append(f"{branch} (未マージ。--verify または --branch {branch} --allow-squashed を指定)")
                continue

        wt = wt_map.get(branch)
        if wt is not None:
            if wt_root not in wt.parents:
                skipped.append(f"{branch} (.tmp/worktrees 外のため保護)")
                continue
            if _git(wt, "status", "--porcelain").stdout.strip():
                skipped.append(f"{branch} (worktree に未コミット変更あり)")
                continue
            if not args.dry_run:
                _git(main_root, "worktree", "remove", str(wt))
            removed_worktrees.append(str(wt))

        if not args.dry_run:
            flag = "-d" if is_ancestor else "-D"
            _git(main_root, "branch", flag, branch)
        deleted_branches.append(branch)
        if verified_note:
            verified_prs[branch] = verified_note

    print(
        json.dumps(
            {
                "dry_run": args.dry_run,
                "verify": args.verify,
                "platform": target.platform,
                "base_branch": target.base_branch,
                "updated_base": updated_base,
                "removed_worktrees": removed_worktrees,
                "deleted_branches": deleted_branches,
                "verified_prs": verified_prs,
                "skipped": skipped,
            },
            ensure_ascii=False,
        )
    )
    return 0


def _summarize_promote_diff(cwd: Path, from_branch: str, to_branch: str) -> str:
    """昇格前後の差分概要（コミット数・SHA・FF 可否）をローカル git から取得する。"""
    _git(cwd, "fetch", "origin", "--", from_branch, to_branch, check=False)
    p_from = _git(cwd, "rev-parse", "--short", f"origin/{from_branch}", check=False)
    p_to = _git(cwd, "rev-parse", "--short", f"origin/{to_branch}", check=False)
    if p_from.returncode != 0 or p_to.returncode != 0:
        return f"origin/{to_branch} -> origin/{from_branch}（リモート参照の事前集計を省略）"
    cnt = _git(cwd, "rev-list", "--count", f"origin/{to_branch}..origin/{from_branch}", check=False).stdout.strip() or "?"
    ff = _git(cwd, "merge-base", "--is-ancestor", f"origin/{to_branch}", f"origin/{from_branch}", check=False).returncode == 0
    return (
        f"origin/{to_branch} ({p_to.stdout.strip()}) -> origin/{from_branch} ({p_from.stdout.strip()})"
        f" / +{cnt} commits / fast-forward={'可' if ff else '不可(merge)'}"
    )


def _dispatch_github_promote(target: RepoTarget, workflow: str, ref: str, dry_run: bool) -> dict[str, object]:
    gh = shutil.which("gh")
    if not gh:
        raise AiPrCliError("gh CLI が PATH に見つかりません（GitHub の promote には人間ログイン済みの gh が必要）。")
    dry_str = "true" if dry_run else "false"
    proc = subprocess.run(
        [gh, "workflow", "run", workflow, "-R", target.full_name, "--ref", ref, "-f", f"dry_run={dry_str}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise AiPrCliError(f"gh workflow run {workflow} に失敗しました:\n{proc.stderr.strip()[:400]}")
    return {
        "dispatched": True,
        "platform": "github",
        "repo": target.full_name,
        "workflow": workflow,
        "ref": ref,
        "dry_run": dry_run,
        "actions_url": f"{target.web_base}/{target.full_name}/actions/workflows/{workflow}",
    }


def _dispatch_gitea_promote(target: RepoTarget, workflow: str, ref: str, dry_run: bool) -> dict[str, object]:
    owner_token = os.environ.get("GITEA_OWNER_TOKEN", "").strip()
    if not owner_token:
        raise AiPrCliError(
            "Gitea の promote には実行権限のあるトークンが必要です。実行時だけ GITEA_OWNER_TOKEN 環境変数を渡してください。"
        )
    dry_str = "true" if dry_run else "false"
    wf_enc = urllib.parse.quote(workflow, safe="")
    _http_json(
        "POST",
        f"{target.api_base}/repos/{target.full_name}/actions/workflows/{wf_enc}/dispatches",
        auth_header=f"token {owner_token}",
        body={"ref": ref, "inputs": {"dry_run": dry_str}},
    )
    return {
        "dispatched": True,
        "platform": "gitea",
        "repo": target.full_name,
        "workflow": workflow,
        "ref": ref,
        "dry_run": dry_run,
        "actions_url": f"{target.web_base}/{target.full_name}/actions",
    }


def cmd_promote(args: argparse.Namespace) -> int:
    """【人間端末 TTY 専用】promote-main ワークフローを手動起動する（3 OS 隔離スモーク → 承認 → main 昇格）。"""
    # いかなる git fetch やネットワークアクセスよりも先に、引数検証と TTY チェックを行う
    workflow = args.workflow.strip()
    ref = args.ref.strip()
    if not SAFE_WORKFLOW_RE.match(workflow) or ".." in workflow:
        raise AiPrCliError(f"--workflow はファイル名のみ指定してください（例: promote-main.yml）: {workflow!r}")
    if not SAFE_REF_RE.match(ref) or ".." in ref:
        raise AiPrCliError(f"--ref の形式が不正です（先頭ハイフン・空白・.. は不可）: {ref!r}")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise AiPrCliError(
            "tachy promote は人間の対話端末（TTY）からのみ実行できます（エージェントや非対話シェルからは実行禁止）。"
        )

    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    target = detect_repo_target(cwd, platform_hint=args.platform, base_branch=args.base)
    if not SAFE_REF_RE.match(target.base_branch) or ".." in target.base_branch:
        raise AiPrCliError(f"--base の形式が不正です: {target.base_branch!r}")
    profiles = load_profiles(Path(args.profiles) if args.profiles else None)
    try:
        profile = resolve_platform_profile(target, profiles)
        target = apply_profile_base_url(target, profile)
    except AiPrCliError:
        pass

    diff_summary = _summarize_promote_diff(cwd, target.base_branch, "main")
    mode_desc = (
        "dry_run=true（3 OS 隔離スモークと承認確認のみ・main 更新なし）"
        if args.dry_run
        else "dry_run=false（実昇格: 承認後に main を更新）"
    )
    _require_human_tty(
        target,
        [
            f"ワークフロー: {workflow} (ref={ref})",
            f"モード: {mode_desc}",
            f"差分概要: {diff_summary}",
        ],
        action_label="tachy promote",
    )

    if target.platform == "github":
        res = _dispatch_github_promote(target, workflow, ref, args.dry_run)
    else:
        res = _dispatch_gitea_promote(target, workflow, ref, args.dry_run)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    # --app などの短縮表記で権限ポリシーの deny をすり抜けないよう全パーサで allow_abbrev=False を強制する
    epilog = (
        "よく使う流れ:\n"
        "  1. 作業開始 (AI/人) : tachy start <slug>\n"
        "  2. PR 提出 (AI/人)  : tachy finish --cwd .tmp/worktrees/<slug> --title \"feat: ...\" --summary \"...\"\n"
        "  3. 後片付け (AI/人) : tachy cleanup --verify\n"
        "  4. 新規リポ導入     : tachy init            (安全なローカル生成のみ)\n"
        "                        tachy init --apply    (人間端末専用: Ruleset/BP も API 適用)\n"
        "  5. 状態診断         : tachy doctor\n"
        "  6. main 昇格 (人のみ): tachy promote        (3 OS 隔離スモーク → 承認 → main 更新)\n"
        "                        tachy promote --dry-run\n"
        "\n"
        "各サブコマンドの詳細は `tachy <コマンド> --help` を参照してください。"
    )
    p = argparse.ArgumentParser(
        prog="tachy",
        description="GitHub / Gitea 両対応の汎用 ai/* PR パイプライン CLI (tachy)",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    p.add_argument("--profiles", default=None, help=f"プロファイル JSON のパス（既定: {DEFAULT_PROFILE_PATH}）")
    p.add_argument(
        "--platform",
        choices=["github", "gitea"],
        default=None,
        help="プラットフォームを明示指定（未指定時は origin から自動判別）",
    )
    p.add_argument("--base", default=None, help="PR ベースブランチを明示指定（既定: develop があれば develop、無ければ origin/HEAD）")
    sub = p.add_subparsers(dest="cmd", metavar="<コマンド>", required=True)

    p_det = sub.add_parser("detect", help="対象リポジトリの platform / owner / repo / base を判別する", allow_abbrev=False)
    p_det.add_argument("--cwd", default=None, help="対象リポジトリのディレクトリ（既定: カレント）")

    p_chk = sub.add_parser("check-auth", help="プロファイル認証と対象リポジトリへの疎通を確認する", allow_abbrev=False)
    p_chk.add_argument("--cwd", default=None, help="対象リポジトリのディレクトリ（既定: カレント）")

    p_doc = sub.add_parser("doctor", help="認証・リポ設定・CODEOWNERS・保護ルールを読み取り専用で一括診断する", allow_abbrev=False)
    p_doc.add_argument("--cwd", default=None, help="対象リポジトリのディレクトリ（既定: カレント）")

    p_init = sub.add_parser(
        "init",
        help="CODEOWNERS 生成とセットアップ手順出力（--apply は人間端末専用でリモート設定まで適用）",
        allow_abbrev=False,
    )
    p_init.add_argument("--owner", default=None, help="CODEOWNERS に記載する人間オーナー名（既定: origin の owner）")
    p_init.add_argument("--check", default="ci-gate", help="必須ステータスチェック名（既定: ci-gate）")
    p_init.add_argument("--protect", action="append", default=[], help="追加で保護するパス（複数回指定可）")
    p_init.add_argument("--no-agent-docs", action="store_true", help="AGENTS.md / CLAUDE.md を保護テンプレートから外す")
    p_init.add_argument("--force", action="store_true", help="既存の CODEOWNERS を上書きする")
    p_init.add_argument("--dry-run", action="store_true", help="ファイルを変更せず生成予定内容のみ表示する")
    p_init.add_argument("--apply", action="store_true", help="【人間 TTY 専用】リポ設定と Ruleset/BP も API で適用する")
    p_init.add_argument("--cwd", default=None, help="対象リポジトリのディレクトリ（既定: カレント）")

    p_st = sub.add_parser("start", help="ai/<slug> 枝と .tmp/worktrees/<slug> を作成する", allow_abbrev=False)
    p_st.add_argument("slug", help="作業名（英小文字・数字・._-。ai/ 接頭辞は自動付与）")
    p_st.add_argument("--from-ref", default=None, help="分岐元の git ref（既定: ベースブランチ）")
    p_st.add_argument("--cwd", default=None, help="対象リポジトリのディレクトリ（既定: カレント）")

    p_sub = sub.add_parser(
        "submit",
        aliases=["finish"],
        help="現在の ai/* 枝を非強制 push し PR 作成＋Squash Auto-Merge を予約する",
        allow_abbrev=False,
    )
    p_sub.add_argument("--title", required=True, help="PR タイトル（Conventional Commits 形式。例: 'feat: ...'）")
    p_sub.add_argument("--summary", required=True, help="PR 本文の要約（1〜3 行）")
    p_sub.add_argument("--cwd", default=None, help="提出する worktree のディレクトリ（既定: カレント）")
    p_sub.add_argument("--dry-run", action="store_true", help="push・PR 作成を行わず事前検査のみ実行する")

    p_cl = sub.add_parser("cleanup", help="完了済み ai/* の worktree・ローカル枝を安全に片付けベース枝を同期する", allow_abbrev=False)
    p_cl.add_argument("--branch", default=None, help="特定の ai/* 枝だけ片付ける")
    p_cl.add_argument("--verify", action="store_true", help="API で PR の merged 状態と先端 SHA 一致を照合して削除する")
    p_cl.add_argument("--allow-squashed", action="store_true", help="手動確認済みの Squash/未マージ close 枝を --branch と併用して削除する")
    p_cl.add_argument("--dry-run", action="store_true", help="削除せず対象の一覧だけを表示する")
    p_cl.add_argument("--cwd", default=None, help="対象リポジトリのディレクトリ（既定: カレント）")

    p_pro = sub.add_parser(
        "promote",
        help="【人間 TTY 専用】promote-main ワークフローを起動し 3 OS 隔離スモーク＋承認で main へ昇格する",
        allow_abbrev=False,
    )
    p_pro.add_argument("--workflow", default="promote-main.yml", help="起動するワークフローファイル名（既定: promote-main.yml）")
    p_pro.add_argument("--ref", default="main", help="ワークフローを実行するブランチ（既定: main）")
    p_pro.add_argument("--dry-run", action="store_true", help="3 OS 隔離スモークと承認確認まで行い main の更新は行わない")
    p_pro.add_argument("--cwd", default=None, help="対象リポジトリのディレクトリ（既定: カレント）")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "detect":
            return cmd_detect(args)
        if args.cmd == "check-auth":
            return cmd_check_auth(args)
        if args.cmd == "doctor":
            return cmd_doctor(args)
        if args.cmd == "init":
            return cmd_init(args)
        if args.cmd == "start":
            return cmd_start(args)
        if args.cmd in ("submit", "finish"):
            return cmd_submit(args)
        if args.cmd == "cleanup":
            return cmd_cleanup(args)
        if args.cmd == "promote":
            return cmd_promote(args)
        raise AiPrCliError(f"未知のサブコマンド: {args.cmd}")
    except AiPrCliError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
