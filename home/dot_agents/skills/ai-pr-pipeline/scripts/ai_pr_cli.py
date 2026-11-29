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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="GitHub / Gitea 両対応の汎用 ai/* PR パイプライン CLI")
    p.add_argument("--profiles", default=None, help=f"プロファイル JSON パス（既定: {DEFAULT_PROFILE_PATH}）")
    p.add_argument("--platform", choices=["github", "gitea"], default=None, help="プラットフォームを明示指定")
    p.add_argument("--base", default=None, help="PR ベースブランチを明示指定（既定: develop があれば develop、無ければ origin/HEAD）")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_det = sub.add_parser("detect", help="対象リポジトリの platform / owner / repo / base を判別する")
    p_det.add_argument("--cwd", default=None)

    p_chk = sub.add_parser("check-auth", help="プロファイル認証と対象リポジトリへの疎通を確認する")
    p_chk.add_argument("--cwd", default=None)

    p_st = sub.add_parser("start", help="ai/<slug> 枝と .tmp/worktrees/<slug> を作成する")
    p_st.add_argument("slug")
    p_st.add_argument("--from-ref", default=None)
    p_st.add_argument("--cwd", default=None)

    p_sub = sub.add_parser("submit", help="現在の ai/* 枝を非強制 push し PR 作成＋Squash Auto-Merge を予約する")
    p_sub.add_argument("--title", required=True)
    p_sub.add_argument("--summary", required=True)
    p_sub.add_argument("--cwd", default=None)
    p_sub.add_argument("--dry-run", action="store_true")

    p_cl = sub.add_parser("cleanup", help="完了済み ai/* の worktree・ローカル枝を安全に片付けベース枝を同期する")
    p_cl.add_argument("--branch", default=None)
    p_cl.add_argument("--verify", action="store_true", help="API で PR の merged 状態と先端 SHA 一致を照合して削除する")
    p_cl.add_argument("--allow-squashed", action="store_true")
    p_cl.add_argument("--dry-run", action="store_true")
    p_cl.add_argument("--cwd", default=None)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "detect":
            return cmd_detect(args)
        if args.cmd == "check-auth":
            return cmd_check_auth(args)
        if args.cmd == "start":
            return cmd_start(args)
        if args.cmd == "submit":
            return cmd_submit(args)
        if args.cmd == "cleanup":
            return cmd_cleanup(args)
        raise AiPrCliError(f"未知のサブコマンド: {args.cmd}")
    except AiPrCliError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
