"""認証アダプタ。提出主体（誰の名義で forge を操作し push するか）を差し替える口。標準ライブラリのみ。

- `UserAuth`（`auth_mode = "user"`）: Gitea は既定で `gt`、GitHub は `gh` の認証を流用する。
  Gitea の明示指定と既存端末のフォールバックに限り PAT を直接使う（標準出力・標準エラー・引数・ログには出さない）。
- `GitHubAppAuth`（`auth_mode = "github-app"`）: 専用 GitHub App 名義（`strict`）。app.json（app_id・installation_id）と
  app.pem から RS256 JWT を作り、Installation Token を発行して REST・GraphQL と `GIT_ASKPASS` push に使う。
  JWT・Installation Token・秘密鍵は、引数・標準出力・標準エラー・例外・JSON 応答のどこにも出さない（`redact` / `redact_json`）。
  秘密の場所は `~/.config/<app_profile>/{app.json,app.pem}` へ固定で解決する（repo 内設定からのパス直接指定は config.py が拒否）。
"""
from __future__ import annotations

import atexit
import base64
import contextlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from .common import FlowError, GitRunner, message_of, redact, run_git
from .forge import (
    GITHUB_API_BASE,
    Api,
    ApiLike,
    GhApi,
    GitHubAppApi,
    GtApi,
    SameOriginRedirect,
    Target,
    _run_gt,
    probe_gt_auth,
    redact_json,
)

DEFAULT_TOKEN_FILE = "~/.config/gitea-flow/token"

# `GIT_ASKPASS` の本体。git が渡すプロンプトの URL を、同じ階層の `host`（許可したホスト）と照合してから応答する。
_ASKPASS_PY = r'''import pathlib
import re
import sys
import urllib.parse

here = pathlib.Path(__file__).resolve().parent
prompt = sys.argv[1] if len(sys.argv) > 1 else ""
allowed = (here / "host").read_text(encoding="utf-8").strip().lower()
found = re.search(r"'([^']+)'", prompt)
if not found:
    sys.exit(1)
try:
    parts = urllib.parse.urlsplit(found.group(1))
    host = (parts.hostname or "").lower()
    netloc = host + (":%d" % parts.port if parts.port else "")
except ValueError:
    sys.exit(1)
if parts.scheme != "https" or not host or netloc != allowed:
    sys.exit(1)
if prompt.startswith("Username"):
    sys.stdout.write("x-access-token\n")
elif prompt.startswith("Password"):
    sys.stdout.write((here / "token").read_text(encoding="utf-8") + "\n")
else:
    sys.exit(1)
'''


class AuthAdapter(Protocol):
    """提出主体の差し替え口。"""

    name: str

    def make_api(self, kind: str, base_url: str) -> ApiLike:
        """forge API のクライアントを返す（kind は gitea / github）。"""

    def git_env(self, api: Any, target: Target, git: GitRunner = ...) -> tuple[dict[str, str], list[str]]:
        """git push・fetch に渡す環境変数と、伏せ字にする値を返す。"""


class TokenError(FlowError):
    def __init__(self, message: str, *, code: str, source: str | None = None, remediation: str | None = None) -> None:
        super().__init__(message, code)
        self.source, self.remediation = source, remediation


def _sandbox_auth_hidden(env: Mapping[str, str]) -> bool:
    return (env.get("PIB_SANDBOX", "").strip().casefold() in {"1", "on", "offline"}
            or env.get("PI_SANDBOX_ACTIVE") == "1" or env.get("MISE_STATE_DIR") == "/tmp/pib-mise-state")


def load_token(token_file: str | None, env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """(token, source) を返す。`stat` で不存在と権限拒否を区別する（`is_file` は Python 3.14 で両方 False）。"""
    env = os.environ if env is None else env
    if env.get("GITEA_TOKEN", "").strip():
        return env["GITEA_TOKEN"].strip(), "env:GITEA_TOKEN"
    env_file = env.get("GITEA_TOKEN_FILE") or ""
    path = Path(token_file or (env_file if env_file.strip() else DEFAULT_TOKEN_FILE)).expanduser()
    source = f"file:{path}"
    code = "policy_denied" if _sandbox_auth_hidden(env) else "not_configured"
    try:
        mode = path.stat().st_mode
        if not stat.S_ISREG(mode):
            raise TokenError(f"通常のトークンファイルではありません: {path}", code=code, source=source)
        token = path.read_text(encoding="utf-8").strip()
    except PermissionError:
        raise TokenError(f"トークンファイルへのアクセスが拒否されました: {path}", code="policy_denied", source=source) from None
    except (FileNotFoundError, NotADirectoryError):
        raise TokenError(f"トークンが見つかりません（GITEA_TOKEN も {path} も無い）", code=code, source=source) from None
    except (OSError, UnicodeError):
        raise FlowError(f"トークンファイルを読み取れません: {path}") from None
    if not token:
        raise TokenError(f"トークンファイルが空です: {path}", code="not_configured", source=source)
    if os.name != "nt" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(redact(f"[tachy] 警告: {path} の権限が広すぎます（0600 推奨）", [token]), file=sys.stderr)
    return token, source


class UserAuth:
    """本人名義（Gitea の `gt` または PAT・GitHub の `gh`）。"""

    name = "user"

    def __init__(self, *, token_file: str | None = None, env: dict[str, str] | None = None) -> None:
        self.token_file = token_file
        self.env = env
        self.last_source: str | None = None
        self.last_gt_info: dict[str, Any] | None = None

    def make_api(self, kind: str, base_url: str) -> ApiLike:
        self.last_source = None
        self.last_gt_info = None
        if kind == "github":
            self.last_source = "gh"
            return GhApi()
        env = os.environ if self.env is None else self.env
        explicit = self.token_file or (env.get("GITEA_TOKEN") or "").strip() or (env.get("GITEA_TOKEN_FILE") or "").strip()
        user = (env.get("GITEA_CLI_USER") or "").strip() or None
        if not explicit:
            info = self.last_gt_info = probe_gt_auth(base_url, user=user, env=self.env)
            if info.get("credential_available") is True and not info.get("error"):
                self.last_source = f"gt:{info['user']}@{base_url}"
                selected_user = user or info["user"]
                if self.env is not None:
                    return GtApi(base_url, user=selected_user, run=partial(_run_gt, env=self.env))
                return GtApi(base_url, user=selected_user)
        try:
            if user and not explicit:
                code = "policy_denied" if _sandbox_auth_hidden(env) else "not_configured"
                raise TokenError("GITEA_CLI_USER で指定された gt アカウントを利用できません", code=code)
            token, self.last_source = load_token(self.token_file, env)
        except TokenError as e:
            login = f"`gt auth login --host {base_url}`"
            if e.code == "policy_denied":
                remediation = (
                    "アクセス制限やサンドボックス隔離で認証が隠れている可能性があります。"
                    f"ホスト側または通常端末で確認してください。通常端末で未設定なら {login} を実行してください"
                )
            elif user and not explicit:
                remediation = f"{login} を実行してください"
            else:
                remediation = (f"{login} を実行してください。HTTP(S) remote は続けて `gt auth setup-git --host {base_url}`、"
                               "E2E や個別指定は `--token-file` / `GITEA_TOKEN` も利用できます")
            if user and not explicit:
                remediation += f"。`gt auth status --host {base_url} --user <ユーザー名>` でログイン先を確認してください"
            detail = (self.last_gt_info or {}).get("error")
            message = f"{detail}。{e}" if detail else str(e)
            source = e.source if explicit or e.code == "policy_denied" else None
            raise TokenError(f"{message}。{remediation}", code=e.code, source=source, remediation=remediation) from None
        return Api(base_url, token)

    def git_env(self, api: Any, target: Target, git: GitRunner = run_git) -> tuple[dict[str, str], list[str]]:
        """Gitea の http(s) remote ならトークンを環境変数経由のヘッダで渡す（引数・URL に出さない）。

        `gt` / `gh` 経由と SSH remote は、Git 自身の認証（credential helper・SSH 鍵）に任せる。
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


# ---------------------------------------------------------------------------
# GitHub App
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"[0-9]{1,20}")
_REPO_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-]{8,512}")
_APP_JSON_MAX = 64 * 1024
_PEM_MAX = 64 * 1024


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def find_openssl() -> str | None:
    found = shutil.which("openssl")
    if found:
        return found
    if os.name == "nt":
        for cand in (r"C:\Program Files\Git\mingw64\bin\openssl.exe", r"C:\Program Files\Git\usr\bin\openssl.exe"):
            if Path(cand).is_file():
                return cand
    return None


def sign_rs256(signing_input: bytes, pem_path: Path) -> bytes:
    """RS256（RSASSA-PKCS1-v1_5 + SHA-256）の署名。`openssl dgst -sha256 -sign` を優先し、無ければ `cryptography`。

    秘密鍵はファイルのパスだけを渡す（鍵の中身を引数・標準出力・標準エラーに出さない）。失敗の文面に子プロセスの出力は含めない。
    """
    openssl = find_openssl()
    if openssl is None:
        try:
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import padding
        except ImportError:
            raise FlowError("openssl も cryptography も利用できません（GitHub App の JWT 署名に必要）") from None
        try:
            key = serialization.load_pem_private_key(pem_path.read_bytes(), password=None)
            return key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())  # type: ignore[union-attr,call-arg]
        except Exception:
            raise FlowError("GitHub App の秘密鍵を読み込めない、または署名に失敗しました（cryptography）") from None
    try:
        proc = subprocess.run([openssl, "dgst", "-sha256", "-sign", str(pem_path)], input=signing_input, capture_output=True,
                              timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        raise FlowError("openssl の実行に失敗しました（GitHub App の JWT 署名）") from None
    if proc.returncode != 0 or not proc.stdout:
        raise FlowError(f"openssl での JWT 署名に失敗しました（exit {proc.returncode}）。秘密鍵の形式を確認してください")
    return proc.stdout


def build_app_jwt(app_id: int, pem_path: Path, *, now: int | None = None,
                  signer: Callable[[bytes, Path], bytes] = sign_rs256) -> str:
    """RS256 の JWT。`iat = now - 60`・`exp = now + 540`（10 分未満）・`iss = str(app_id)`。"""
    ts = int(time.time()) if now is None else now
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url(json.dumps({"iat": ts - 60, "exp": ts + 540, "iss": str(app_id)}, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header}.{payload}".encode("ascii")
    return f"{header}.{payload}.{_b64url(signer(signing_input, pem_path))}"


def _reject_symlinks(path: Path, home: Path, what: str) -> None:
    """path（と、home 配下ならそこまでの各親）が symlink でないことを確かめる。home の外なら、親ディレクトリと対象だけを見る。"""
    try:
        rel_parts = path.relative_to(home).parts
        cur = home
    except ValueError:
        rel_parts = (path.name,)
        cur = path.parent
        _check_not_symlink(cur, what)
    for part in rel_parts:
        cur = cur / part
        _check_not_symlink(cur, what)


def _check_not_symlink(path: Path, what: str) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as e:
        raise FlowError(f"{what}（{path}）を調べられません: {type(e).__name__}") from None
    if stat.S_ISLNK(st.st_mode):
        raise FlowError(f"{what}の経路に symlink があります（辿りません）: {path}")


def _regular_file(path: Path, what: str, *, max_size: int) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise FlowError(f"{what}が見つかりません: {path}") from None
    except OSError as e:
        raise FlowError(f"{what}（{path}）を調べられません: {type(e).__name__}") from None
    if not stat.S_ISREG(st.st_mode):
        raise FlowError(f"{what}が通常のファイルではありません（symlink・ディレクトリなどは使いません）: {path}")
    if st.st_size == 0 or st.st_size > max_size:
        raise FlowError(f"{what}のサイズが不正です（空か大きすぎます）: {path}")
    if os.name != "nt" and st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"[tachy] 警告: {path} の権限が広すぎます（0600 推奨）", file=sys.stderr)


def _positive_id(value: Any, key: str) -> int:
    ok = (type(value) is int and value > 0) or (isinstance(value, str) and bool(_ID_RE.fullmatch(value)) and int(value) > 0)
    if not ok:
        raise FlowError(f"app.json の {key} が正の整数ではありません")
    return int(value)


def load_app_config(path: Path) -> tuple[int, int]:
    """app.json から (app_id, installation_id) を厳格に読む。内容は例外文面に含めない。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        raise FlowError(f"app.json を読めない、または JSON として不正です: {path}") from None
    if not isinstance(data, dict):
        raise FlowError("app.json がオブジェクトではありません")
    return _positive_id(data.get("app_id"), "app_id"), _positive_id(data.get("installation_id"), "installation_id")


class GitHubAppAuth:
    """専用 GitHub App 名義（`strict` ティア）。"""

    name = "github-app"

    def __init__(
        self, *, app_config: str | None = None, app_pem: str | None = None, app_profile: str | None = None,
        home: Path | None = None, api_base: str = GITHUB_API_BASE,
        signer: Callable[[bytes, Path], bytes] = sign_rs256, clock: Callable[[], float] = time.time,
        trusted: bool = True, windows: bool | None = None, tmp_root: Path | None = None, repository: str | None = None,
    ) -> None:
        self.app_config, self.app_pem, self.app_profile = app_config, app_pem, app_profile
        self.home = Path.home() if home is None else home
        self.api_base = api_base
        self._signer, self._clock = signer, clock
        self._token: str | None = None
        self._jwt: str | None = None
        self._askpass_dir: Path | None = None
        self._pending: list[Path] = []  # 削除に成功するまで保持する一時ディレクトリ（atexit でも再試行する）
        self._atexit = False
        self.repository = repository  # Installation Token を限定する対象 repo（名前のみ）
        self._windows = (os.name == "nt") if windows is None else windows
        self._tmp_root = tmp_root
        # trusted=False は、設定の出所が作業ブランチ（repo 内設定）で、信頼済み base の .github/tachy.toml と照合する前の状態。
        # 照合が通る（`trust()`）まで、秘密鍵の署名もトークン発行も行わない。
        self._trusted = trusted

    @property
    def trusted(self) -> bool:
        return self._trusted

    def trust(self) -> None:
        """base の設定との照合（単調非弱体化）が通ったあとに呼ぶ。以後、鍵の署名とトークン発行を許す。"""
        self._trusted = True

    # --- 秘密の場所 ---
    def _resolve(self) -> tuple[Path, Path]:
        """app.json・app.pem のパス。明示（ローカル設定）＞ `~/.config/<app_profile>/`。symlink・`..` は拒否する。"""
        base = self.home / ".config"
        paths: list[Path] = []
        for explicit, fname in ((self.app_config, "app.json"), (self.app_pem, "app.pem")):
            if explicit:
                if ".." in re.split(r"[\\/]", explicit):
                    raise FlowError(f"app_config / app_pem に `..` を含められません: {explicit!r}")
                path = Path(explicit).expanduser() if not explicit.startswith("~/") else self.home / explicit[2:]
                if not path.is_absolute():
                    raise FlowError(f"app_config / app_pem は絶対パス（か ~/ 始まり）で指定してください: {explicit!r}")
            elif self.app_profile:
                if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", self.app_profile) or ".." in self.app_profile:
                    raise FlowError(f"app_profile が不正です: {self.app_profile!r}")
                path = base / self.app_profile / fname
            else:
                raise FlowError("GitHub App の設定がありません。.github/tachy.toml の [auth] app_profile（例: \"dotfiles-ai\"）か、"
                                "ローカル設定 ~/.config/tachy/repos.toml の app_config / app_pem を指定してください")
            _reject_symlinks(path, self.home, "GitHub App の設定ファイル")
            paths.append(path)
        return paths[0], paths[1]

    # --- JWT・Installation Token ---
    @property
    def known_secrets(self) -> list[str]:
        return [s for s in (self._token, self._jwt) if s]

    def mint_token(self) -> str:
        """Installation Token を（1 プロセスにつき 1 回）発行する。"""
        if self._token:
            return self._token
        if not self._trusted:
            raise FlowError("信頼済みの base の .github/tachy.toml と照合する前には、GitHub App の署名・トークン発行を行いません")
        if not self.repository or not _REPO_NAME_RE.fullmatch(self.repository):
            raise FlowError("Installation Token を限定する対象 repo が分からない（または不正な名前の）ため、トークンを発行しません")
        config_path, pem_path = self._resolve()
        _regular_file(config_path, "app.json", max_size=_APP_JSON_MAX)
        _regular_file(pem_path, "app.pem", max_size=_PEM_MAX)
        app_id, installation_id = load_app_config(config_path)
        jwt = build_app_jwt(app_id, pem_path, now=int(self._clock()), signer=self._signer)
        self._jwt = jwt
        url = f"{self.api_base.rstrip('/')}/app/installations/{installation_id}/access_tokens"
        # 権限を対象 repo 1 件に限定する（インストール先の他の repo には使えないトークンにする）
        body = json.dumps({"repositories": [self.repository]}).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Authorization", f"Bearer {jwt}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "tachy")
        req.add_header("Content-Type", "application/json")
        secrets = [jwt]
        try:
            with urllib.request.build_opener(SameOriginRedirect).open(req, timeout=30) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise FlowError(f"Installation Token の発行先に接続できません（{redact(str(e), secrets)}）") from None
        text = redact(raw.decode("utf-8", "replace"), secrets)
        try:
            data = redact_json(json.loads(text), secrets) if text.strip() else None
        except ValueError:
            data = None
        if status != 201 or not isinstance(data, dict):
            raise FlowError(f"Installation Token を発行できません: HTTP {status} {message_of(data)}")
        token = data.get("token")
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            raise FlowError("Installation Token の応答が想定外の形です（token が無い、または不正）")
        self._token = token
        return token

    def make_api(self, kind: str, base_url: str) -> ApiLike:
        if kind != "github":
            raise FlowError("github-app 認証（strict ティア）は GitHub（github.com）専用です")
        if not self._trusted:
            return DeferredAppApi(self)
        return self._real_api()

    def _real_api(self) -> GitHubAppApi:
        token = self.mint_token()
        return GitHubAppApi(token, base_url=self.api_base, extra_secrets=tuple(s for s in (self._jwt,) if s))

    # --- git（GIT_ASKPASS） ---
    def _require_https_remote(self, target: Target, git: GitRunner) -> None:
        """App 名義で push・fetch するため、取得 URL と push URL の全件が https であることを確かめる（ssh は本人の鍵で動いてしまう）。"""
        fetch = git(["remote", "get-url", "--", target.remote], cwd=target.cwd)
        push = git(["remote", "get-url", "--push", "--all", "--", target.remote], cwd=target.cwd)
        urls = [fetch.stdout.strip(), *(ln.strip() for ln in push.stdout.splitlines())]
        if fetch.returncode != 0 or push.returncode != 0 or not all(urls):
            raise FlowError(f"remote '{target.remote}' の URL を取得できないため、App 名義の git 操作を行えません")
        for url in urls:
            if urllib.parse.urlparse(url).scheme != "https":
                raise FlowError(f"remote '{target.remote}' が https ではありません。strict は App 名義（GIT_ASKPASS）で操作するため"
                                "https の remote が必要です（ssh は本人の鍵で動いてしまいます）")

    def _script_name(self) -> str:
        return "askpass.cmd" if self._windows else "askpass.sh"

    def _ensure_askpass(self, token: str, host: str) -> Path:
        if self._askpass_dir is not None and (self._askpass_dir / "token").is_file():
            (self._askpass_dir / "host").write_text(host, encoding="utf-8", newline="")
            return self._askpass_dir / self._script_name()
        tmp = Path(tempfile.mkdtemp(prefix="tachy-askpass-", dir=None if self._tmp_root is None else str(self._tmp_root)))
        self._askpass_dir = tmp
        self._pending.append(tmp)
        if not self._atexit:
            atexit.register(self.close)
            self._atexit = True
        if not self._windows:
            tmp.chmod(0o700)
        secret = tmp / "token"
        fd = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(token)
        (tmp / "host").write_text(host, encoding="utf-8", newline="")  # トークンを渡してよい接続先（照合済みの対象 repo のホスト）
        (tmp / "hooks").mkdir()  # core.hooksPath の隔離先（常に空）
        # 応答は askpass.py（UTF-8）が行う。git が渡すプロンプト（`Password for 'https://…@github.com': `）の URL を検査し、
        # 許可したホストの https 以外（サブモジュールの別ホスト・リダイレクト先など）には、トークンも名前も出さずに失敗する。
        (tmp / "askpass.py").write_text(_ASKPASS_PY, encoding="utf-8", newline="\n")
        if self._windows:
            # .cmd は ASCII のみ（バッチ本文は OEM コードページで読まれ、非 ASCII のパスを書くと壊れる）。
            # Python の実体・スクリプトのパスは環境変数（Unicode）で渡す。
            script = tmp / "askpass.cmd"
            script.write_bytes(b'@echo off\r\n"%TACHY_ASKPASS_PYTHON%" "%TACHY_ASKPASS_SCRIPT%" %1\r\n')
        else:
            script = tmp / "askpass.sh"
            fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)  # 所有者のみ。git が直接実行するため実行ビットは要る
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(tmp / 'askpass.py'))} \"$@\"\n")
        return script

    def git_env(self, api: Any, target: Target, git: GitRunner = run_git) -> tuple[dict[str, str], list[str]]:
        """一時 `GIT_ASKPASS`（`x-access-token` と Installation Token。トークンは 0600 のファイルから読む）を返す。

        引数・URL・環境変数にトークンを載せない。git の credential helper は空にして、本人の保存済み資格情報を使わせない。
        `core.hooksPath` は空の一時ディレクトリへ向け、作業ツリー由来の未レビューのフック（`.pre-commit-config.yaml` 等を
        実行する共通 pre-push など）が `GIT_ASKPASS` を呼んで Installation Token を取れないようにする（秘密走査は push 前の検問で済み）。
        一時ファイルは `close()`（cli.main の終了時・`atexit`）で必ず消す。伏せ字にする値（トークン・JWT）も返す。
        """
        if not self._trusted:
            raise FlowError("信頼済みの base の .github/tachy.toml と照合する前には、GitHub App 名義の git 操作を行いません")
        self._require_https_remote(target, git)
        token = self._token or getattr(api, "token", "") or self.mint_token()
        askpass = self._ensure_askpass(token, target.host)
        env = dict(os.environ)
        env["GIT_ASKPASS"] = str(askpass)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "never"
        env.pop("SSH_ASKPASS", None)
        env["TACHY_ASKPASS_PYTHON"] = sys.executable
        env["TACHY_ASKPASS_SCRIPT"] = str(askpass.with_name("askpass.py"))
        try:
            count = int(env.get("GIT_CONFIG_COUNT") or 0)
        except ValueError:
            count = 0
        assert self._askpass_dir is not None
        entries = (
            ("credential.helper", ""), ("core.hooksPath", str(self._askpass_dir / "hooks")),
            # サブモジュールへの再帰を禁じる（.gitmodules の URL＝別ホストへ、トークンつきで接続させない）
            ("fetch.recurseSubmodules", "false"), ("push.recurseSubmodules", "no"), ("submodule.recurse", "false"))
        env["GIT_CONFIG_COUNT"] = str(count + len(entries))
        for offset, (key, value) in enumerate(entries):
            env[f"GIT_CONFIG_KEY_{count + offset}"] = key
            env[f"GIT_CONFIG_VALUE_{count + offset}"] = value
        return env, self.known_secrets or [token]

    def close(self) -> None:
        """一時の askpass ディレクトリ（スクリプトとトークンのファイル）を消す。何度呼んでもよい。

        削除に失敗したディレクトリは追跡を残し、次の `close()`（`atexit` を含む）で再試行する。
        """
        self._askpass_dir = None
        remaining: list[Path] = []
        for tmp in self._pending:
            with contextlib.suppress(OSError):
                (tmp / "token").unlink()  # ディレクトリごと消せない場合でも、トークンだけは先に消す
            try:
                shutil.rmtree(tmp)
            except FileNotFoundError:
                continue
            except OSError:
                if tmp.exists():
                    remaining.append(tmp)
        self._pending = remaining


class DeferredAppApi:
    """信頼済みの base 設定との照合（`GitHubAppAuth.trust()`）が通るまで、トークンの発行も API 呼び出しも行わない API 代理。"""

    def __init__(self, auth: GitHubAppAuth) -> None:
        self._auth = auth
        self._real: GitHubAppApi | None = None

    def _api(self) -> GitHubAppApi:
        if self._real is None:
            # 未信頼のうちは mint_token が FlowError で止める。
            self._real = self._auth._real_api()
        return self._real

    @property
    def token(self) -> str:
        return self._api().token

    @property
    def base_url(self) -> str:
        return self._auth.api_base.rstrip("/")

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        return self._api().request(method, path, body)

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        return self._api().call(method, path, body, expect=expect)


def make_auth(
    config: Any, *, token_file: str | None = None, env: dict[str, str] | None = None, repository: str | None = None,
) -> AuthAdapter:
    """設定の auth_mode から認証アダプタを作る。token_file は`--token-file` ＞ 設定 `token_path` の順で使う。"""
    if config.auth_mode == "github-app":
        # 設定の出所が作業ブランチ（repo 内設定）なら、base の設定と照合するまで未信頼（鍵の署名・トークン発行を保留する）
        return GitHubAppAuth(app_config=config.app_config, app_pem=config.app_pem, app_profile=config.app_profile,
                             trusted=config.source != "repo", repository=repository)
    return UserAuth(token_file=token_file or config.token_path, env=env)
