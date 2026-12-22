"""認証アダプタ。提出主体（誰の名義で forge を操作し push するか）を差し替える口。標準ライブラリのみ。

- `UserAuth`（`auth_mode = "user"`）: Gitea は PAT（`GITEA_TOKEN` / `--token-file` / `~/.config/gitea-flow/token`）、
  GitHub は `gh` の認証をそのまま使う（トークンは扱わない）。トークンは標準出力・標準エラー・引数・ログのどこにも出さない。
- `GitHubAppAuth`（`auth_mode = "github-app"`）: 段 3 で実装する差し替え口。いまは呼ばれたら fail-closed で止める。
"""
from __future__ import annotations

import base64
import os
import stat
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Protocol

from .common import FlowError, GitRunner, run_git
from .forge import Api, ApiLike, GhApi, Target

DEFAULT_TOKEN_FILE = "~/.config/gitea-flow/token"


class AuthAdapter(Protocol):
    """提出主体の差し替え口。"""

    name: str

    def make_api(self, kind: str, base_url: str) -> ApiLike:
        """forge API のクライアントを返す（kind は gitea / github）。"""

    def git_env(self, api: Any, target: Target, git: GitRunner = ...) -> tuple[dict[str, str], list[str]]:
        """git push・fetch に渡す環境変数と、伏せ字にする値を返す。"""


def load_token(token_file: str | None, env: dict[str, str] | None = None) -> tuple[str, str]:
    """(token, source) を返す。見つからなければ FlowError。トークン本体は例外文面に含めない。"""
    env = os.environ if env is None else env
    if env.get("GITEA_TOKEN", "").strip():
        return env["GITEA_TOKEN"].strip(), "env:GITEA_TOKEN"
    path_s = token_file or env.get("GITEA_TOKEN_FILE") or DEFAULT_TOKEN_FILE
    path = Path(path_s).expanduser()
    if not path.is_file():
        raise FlowError(
            f"トークンが見つかりません（GITEA_TOKEN も {path} も無い）。"
            "発行は `mise run nas:gitea-token`（hosts/nas）か、ローカル検証用 Gitea の owner.token を指定してください"
        )
    mode = path.stat().st_mode
    if os.name != "nt" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"[tachy] 警告: {path} の権限が広すぎます（0600 推奨）", file=sys.stderr)
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise FlowError(f"トークンファイルが空です: {path}")
    return token, f"file:{path}"


class UserAuth:
    """本人名義（Gitea PAT・`gh` の認証）。"""

    name = "user"

    def __init__(self, *, token_file: str | None = None, env: dict[str, str] | None = None) -> None:
        self.token_file = token_file
        self.env = env

    def make_api(self, kind: str, base_url: str) -> ApiLike:
        if kind == "github":
            return GhApi()
        token, _ = load_token(self.token_file, self.env)
        return Api(base_url, token)

    def git_env(self, api: Any, target: Target, git: GitRunner = run_git) -> tuple[dict[str, str], list[str]]:
        """Gitea の http(s) remote ならトークンを環境変数経由のヘッダで渡す（引数・URL に出さない）。

        GitHub（`gh` の認証）と ssh の remote は、git 自身の認証（credential helper・ssh 鍵）に任せる。
        """
        res = git(["remote", "get-url", "--", target.remote], cwd=target.cwd)
        url = res.stdout.strip() if res.returncode == 0 else ""
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"
        token = getattr(api, "token", "")
        secrets = [token] if token else []
        if token and urllib.parse.urlparse(url).scheme in ("http", "https"):
            user = api.call("GET", "/user", expect=(200,)).get("login", "")
            basic = base64.b64encode(f"{user}:{token}".encode()).decode()
            secrets.append(basic)
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = f"http.{api.base_url}/.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {basic}"
        return env, secrets


class GitHubAppAuth:
    """専用 GitHub App / Bot 名義（`strict` ティア）。段 3 で実装する。いまは fail-closed。"""

    name = "github-app"

    def __init__(self, *, app_config: str | None = None, app_pem: str | None = None) -> None:
        self.app_config = app_config
        self.app_pem = app_pem

    def make_api(self, kind: str, base_url: str) -> ApiLike:
        raise FlowError("github-app 認証は Phase 3 で実装予定です（いまは使えません。fail-closed で停止します）")

    def git_env(self, api: Any, target: Target, git: GitRunner = run_git) -> tuple[dict[str, str], list[str]]:
        raise FlowError("github-app 認証は Phase 3 で実装予定です（いまは使えません。fail-closed で停止します）")


def make_auth(config: Any, *, token_file: str | None = None, env: dict[str, str] | None = None) -> AuthAdapter:
    """設定の auth_mode から認証アダプタを作る。token_file は`--token-file` ＞ 設定 `token_path` の順で使う。"""
    if config.auth_mode == "github-app":
        return GitHubAppAuth(app_config=config.app_config, app_pem=config.app_pem)
    return UserAuth(token_file=token_file or config.token_path, env=env)
