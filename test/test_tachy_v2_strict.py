"""tachy v2 の strict ティア（GitHub App 認証・CODEOWNERS 検問・Auto-Merge 予約・init --tier strict）の単体試験。

全 OS 共通（非 Windows でも skip しない）。実 GitHub・実 gitleaks・実機の ~/.config/dotfiles-ai/ は使わない:
- 認証は tmp_path のテスト用の鍵（openssl で都度生成）かモック署名、トークン発行は 127.0.0.1 のローカルサーバ。
- forge は偽の GitHub（状態で偽装）、git は一時 repo（push・fetch だけ偽物）、gitleaks は差し替え可能なフック。
- 秘密らしき文字列は、ソースに生で書かず実行時に組み立てる。
"""
from __future__ import annotations

import argparse
import base64
import dataclasses
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from tachy import auth as tauth  # noqa: E402
from tachy import cli, onboard, pipeline  # noqa: E402
from tachy import codeowners as tco  # noqa: E402
from tachy import config as tc  # noqa: E402
from tachy import gate as tgate  # noqa: E402
from tachy.common import FlowError, run_git  # noqa: E402
from tachy.context import Context  # noqa: E402
from tachy.forge import ForgeClient, GitHubAppApi, SameOriginRedirect, Target  # noqa: E402

TOKEN = "ghs_" + "Tk3n" * 9  # Installation Token の代役（実行時に組み立てる）
JWT_ECHO_MARK = "JWTMARK"
CODEOWNERS_TEXT = """\
# テスト用 CODEOWNERS
/.github/CODEOWNERS @owner
/.github/tachy.toml @owner
/.github/workflows/ @owner
/secure/ @owner
/scripts/*.py @owner
"""
ROOT_PATH = "/repos/owner/repo"


# --- 環境の隔離 -------------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """実機の ~/.config・git のグローバル設定（hook など）を読み書きしない。"""
    home = tmp_path / "home"
    (home / ".config").mkdir(parents=True)
    gitconfig = home / "gitconfig"
    nohooks = home / "nohooks"
    nohooks.mkdir()
    gitconfig.write_text(
        f"[user]\n\tname = t\n\temail = t@example.com\n[core]\n\thooksPath = {nohooks.as_posix()}\n[commit]\n\tgpgsign = false\n"
        "[init]\n\tdefaultBranch = develop\n[pushguard]\n\tallow = github.com/owner/\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("TACHY_DEFAULT_TIER", "TACHY_REPOS_CONFIG", "TACHY_CONFIG", "GITEA_URL", "GITEA_TOKEN", "GITEA_TOKEN_FILE",
                 "GIT_CONFIG_COUNT", "GIT_ASKPASS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TACHY_STATE", str(tmp_path / "state"))
    return home


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def commit_files(repo: Path, files: dict[str, str], message: str = "chore: files") -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def make_repo(
    tmp_path: Path, *, files: dict[str, str] | None = None, base_files: dict[str, str] | None = None,
    codeowners: str | None = CODEOWNERS_TEXT, branch: str | None = "ai/x", remote: str | None = "https://github.com/owner/repo.git",
) -> Path:
    """develop に README・CODEOWNERS を置き、作業ブランチ（既定 ai/x）に files を 1 コミット足した repo。"""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "develop")
    base = {"README.md": "demo\n", ".gitignore": ".tmp/\n", **(base_files or {})}
    if codeowners is not None:
        base[".github/CODEOWNERS"] = codeowners
    commit_files(repo, base, "chore: init")
    if remote:
        git(repo, "remote", "add", "origin", remote)
    if branch:
        git(repo, "switch", "-q", "-c", branch)
        changes = files if files is not None else {"feature.txt": "x\n"}
        if changes:  # 空なら base と同じ先端（差分が空の作業ブランチ）
            commit_files(repo, changes, "feat: x\n\n本文")
    return repo


def head_sha(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def secret_text() -> str:
    return "ghp_" + "A1b2" * 9  # 内蔵パターン github_token に一致する（実行時に組み立てる）


# --- 偽の GitHub -----------------------------------------------------------------------------------------------------------

def first_page(path: str) -> bool:
    return urllib.parse.parse_qs(path.split("?", 1)[1] if "?" in path else "").get("page", ["1"])[0] == "1"


class FakeGitHub:
    """GitHub の REST・GraphQL を状態で偽装する。書き込み（POST・PATCH・PUT・DELETE）は self.calls に残す。"""

    token = ""

    def __init__(self, sha: str = "a" * 40, *, default: str = "develop") -> None:
        self.sha, self.default = sha, default
        self.calls: list[tuple[str, str, Any]] = []
        self.branch_shas: dict[str, str] = {}
        self.pr: dict[str, Any] | None = None
        self.conclusion: str | None = "success"
        self.run_status = "completed"
        self.allow_auto_merge: Any = True
        self.graphql: tuple[int, Any] = (200, {"data": {"enablePullRequestAutoMerge": {"pullRequest": {"number": 7}}}})
        self.gets = 0
        self.merge_at_get: int | None = None
        self.files: list[dict[str, Any]] = [{"filename": "feature.txt"}]
        self.contents: set[str] = {".github/CODEOWNERS"}
        self.reviews: list[dict[str, Any]] = []
        self.rules: Any = [  # 対象枝に効いている実効ルール（既定は strict の前提を満たす）
            {"type": "pull_request", "parameters": {"require_code_owner_review": True, "required_approving_review_count": 0}},
            {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci"}]}},
            {"type": "non_fast_forward"}]
        self.rules_status = 200
        self.move_head_at_get: int | None = None  # この回数目以降の PR 取得で、head を別のコミットへ動かす
        self.base_sha_override: str | None = None
        self.omit_base_sha = False  # PR 応答に base.sha が無い場合の再現

    def writes(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[0] in ("POST", "PATCH", "PUT", "DELETE")]

    def graphql_calls(self) -> list[tuple[str, str, Any]]:
        return [c for c in self.calls if c[1] == "/graphql"]

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        status, data = self.request(method, path, body)
        if status not in expect:
            raise FlowError(f"{method} {path}: HTTP {status}")
        return data

    def make_pr(self, head: str, base: str) -> dict[str, Any]:
        return {"number": 7, "node_id": "PR_kwDOtest123", "html_url": "https://github.com/owner/repo/pull/7", "state": "open",
                "merged": False, "merged_at": None, "auto_merge": None, "title": "t", "draft": False,
                "head": {"sha": self.sha, "ref": head},
                "base": {"ref": base, "sha": None if self.omit_base_sha else (
                    self.branch_shas.get(base) if self.base_sha_override is None else self.base_sha_override),
                         "repo": {"full_name": "owner/repo"}}}

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        if method == "POST" and path == "/graphql":
            return self.graphql
        if method == "GET" and path == ROOT_PATH:
            return 200, {"default_branch": self.default, "private": True, "visibility": "private",
                         "allow_auto_merge": self.allow_auto_merge}
        if method == "GET" and path.startswith(f"{ROOT_PATH}/branches/"):
            name = urllib.parse.unquote(path.split("/branches/", 1)[1])
            if name not in self.branch_shas:
                return 404, {"message": "Branch not found"}
            return 200, {"name": name, "commit": {"sha": self.branch_shas[name]}}
        if method == "POST" and path == f"{ROOT_PATH}/pulls":
            if self.pr is not None:
                return 422, {"message": "A pull request already exists"}
            self.pr = self.make_pr(body["head"], body["base"])
            self.pr.update(title=body["title"], body=body["body"])
            return 201, self.pr
        if method == "GET" and path.startswith(f"{ROOT_PATH}/pulls?"):
            listed = self.pr is not None and ("state=all" in path or self.pr["state"] == "open")
            return 200, [self.pr] if listed else []
        if method == "GET" and path.startswith(f"{ROOT_PATH}/pulls/7/reviews"):
            return 200, self.reviews if first_page(path) else []
        if method == "GET" and path.startswith(f"{ROOT_PATH}/pulls/7/files"):
            return 200, self.files if first_page(path) else []
        if method == "GET" and path == f"{ROOT_PATH}/pulls/7":
            self.gets += 1
            if self.pr is not None and self.merge_at_get is not None and self.gets >= self.merge_at_get:
                self.pr.update(merged=True, state="closed")
            if self.pr is not None and self.move_head_at_get is not None and self.gets >= self.move_head_at_get:
                self.pr["head"]["sha"] = "9" * 40
            return (200, self.pr) if self.pr else (404, {"message": "Not Found"})
        if method == "GET" and path.startswith(f"{ROOT_PATH}/actions/runs"):
            q = urllib.parse.parse_qs(path.split("?", 1)[1])
            if q.get("page", ["1"])[0] != "1":
                return 200, {"workflow_runs": [], "total_count": 1}
            run = {"id": 1, "name": "CI", "event": "pull_request", "status": self.run_status, "conclusion": self.conclusion,
                   "head_sha": q["head_sha"][0]}
            return 200, {"workflow_runs": [run], "total_count": 1}
        if method == "GET" and path.startswith(f"{ROOT_PATH}/rules/branches/"):
            return (200, self.rules) if self.rules_status == 200 else (self.rules_status, {"message": "denied"})
        if method == "GET" and path.startswith(f"{ROOT_PATH}/contents/"):
            rel = urllib.parse.unquote(path.split("/contents/", 1)[1].split("?", 1)[0])
            return (200, {"path": rel}) if rel in self.contents else (404, {"message": "Not Found"})
        return 404, {"message": f"no route {method} {path}"}


class FakeAuth:
    name = "github-app"
    known_secrets = (TOKEN,)

    def __init__(self, api: Any) -> None:
        self.api = api
        self.closed = 0

    def make_api(self, kind: str, base_url: str) -> Any:
        return self.api

    def git_env(self, api, target, git=run_git):
        return {}, [TOKEN]

    def close(self) -> None:
        self.closed += 1


class GuardedApi:
    """信頼確立（`GuardedAuth.trust()`）の前に呼ばれたら失敗する API 代理（トークン発行前の API 呼び出しを検出する）。"""

    def __init__(self, auth: GuardedAuth, api: Any) -> None:
        self.auth, self.api = auth, api

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        self.auth.require_trusted(f"API {method} {path}")
        return self.api.request(method, path, body)

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        self.auth.require_trusted(f"API {method} {path}")
        return self.api.call(method, path, body, expect=expect)


class GuardedAuth(FakeAuth):
    """repo 内設定（未信頼）由来の App 認証の代役: `trust()` の前に署名・トークン発行（git_env・API）が行われたら失敗する。"""

    def __init__(self, api: Any) -> None:
        super().__init__(api)
        self.trusted = False
        self.events: list[str] = []

    def require_trusted(self, what: str) -> None:
        if not self.trusted:
            self.events.append(f"VIOLATION:{what}")
            raise FlowError(f"信頼前に {what} が行われました（試験の違反）")

    def trust(self) -> None:
        self.events.append("trust")
        self.trusted = True

    def make_api(self, kind: str, base_url: str) -> Any:
        return GuardedApi(self, self.api)

    def git_env(self, api, target, git=run_git):
        self.require_trusted("git_env（署名・トークン発行・askpass）")
        self.events.append("git_env")
        return {"GIT_ASKPASS": "askpass-for-test"}, [TOKEN]


def make_config(**over: Any) -> tc.TachyConfig:
    base = {"tier": "strict", "base_branch": "develop", "auto_merge": True, "require_peer_review": False, "gate": "codeowners",
            "auth_mode": "github-app", "app_config": None, "app_pem": None, "token_path": None, "source": "repo", "source_path": None,
            "branch_prefix": "ai/", "app_profile": "dotfiles-ai"}
    return tc.TachyConfig(**{**base, **over})


def clean_scanner(root, merge_base, head_sha, base_sha, touched):
    return "clean", None


class StrictEnv:
    """1 回の CLI 実行に要る道具一式（偽の GitHub・時計・検問。push・fetch だけ偽物の git）。"""

    def __init__(self, repo: Path, forge: FakeGitHub, *, scanner=clean_scanner, auth_cls: type = FakeAuth, **cfg_over: Any) -> None:
        self.repo, self.forge, self.clock = repo, forge, Clock()
        self.pushes: list[list[str]] = []
        self.git_calls: list[tuple[list[str], dict[str, str] | None]] = []
        self.fetch_fails = False
        self.remote_sha: str | None = None
        self.config = make_config(**cfg_over)
        forge.sha = head_sha(repo)
        forge.branch_shas.setdefault("develop", git(repo, "rev-parse", "develop"))
        self.gate = tgate.CodeownersGate(branch_prefix=self.config.branch_prefix, git=run_git, secret_scanner=scanner)
        self.auth = auth_cls(forge)
        api = self.auth.make_api("github", "https://github.com")
        target = Target("https://github.com", "owner", "repo", "origin", str(repo), "github")

        def fake_git(args, *, cwd=None, env=None):
            self.git_calls.append((list(args), env))
            if args[:1] == ["push"]:
                self.pushes.append(list(args))
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[:1] == ["pull"]:
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[:1] == ["fetch"]:
                m = re.search(r"refs/heads/([^:\s]+)", args[-1])
                branch = m.group(1) if m else ""
                sha = self.forge.branch_shas.get(branch)
                if self.fetch_fails or sha is None:
                    return subprocess.CompletedProcess(args, 128, "", f"fatal: couldn't find remote ref {branch}")
                (self.repo / ".git" / "FETCH_HEAD").write_text(f"{sha}\t\tbranch '{branch}' of {args[-2]}\n", encoding="utf-8")
                upd = run_git(["update-ref", args[-1].split(":", 1)[1], sha], cwd=cwd)
                return subprocess.CompletedProcess(args, upd.returncode, "", upd.stderr)
            if args[:2] == ["ls-remote", "--symref"]:
                return subprocess.CompletedProcess(args, 0, f"ref: refs/heads/{self.forge.default}\tHEAD\n{self.forge.sha}\tHEAD\n", "")
            if args[:1] == ["ls-remote"]:
                out = "" if self.remote_sha is None else f"{self.remote_sha}\t{args[-1]}\n"
                return subprocess.CompletedProcess(args, 0, out, "")
            return run_git(args, cwd=cwd, env=env)

        self.ctx = Context("github", target, api, ForgeClient("github", api, "owner", "repo"), self.config, self.auth, self.gate,
                           repo, fake_git, self.clock.sleep, self.clock.now)

    def factory(self, args, *, connect=True, create=False):
        if not connect:
            self.ctx.api, self.ctx.fc = None, None
        return self.ctx

    def run(self, *argv: str) -> int:
        return cli.main(["--cwd", str(self.repo), *argv], context_factory=self.factory)


# --- ローカルの HTTP サーバ（トークン発行・REST・GraphQL の疎通。外部へは出ない） ------------------------------------------

class LocalServer:
    def __init__(self, mode: str = "ok", *, redirect_to: str = "") -> None:
        self.mode, self.redirect_to = mode, redirect_to
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.graphql_body: Any = {"data": {"enablePullRequestAutoMerge": {"pullRequest": {"number": 7}}}}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def _handle(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                outer.requests.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                status, payload, extra = outer.respond(self.command, self.path, self.headers.get("Authorization", ""))
                raw = payload.encode("utf-8") if isinstance(payload, str) else json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _handle

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def respond(self, method: str, path: str, auth: str) -> tuple[int, Any, dict[str, str]]:
        bearer = auth.removeprefix("Bearer ")
        if re.fullmatch(r"/app/installations/\d+/access_tokens", path):
            if self.mode == "ok":
                return 201, {"token": TOKEN, "expires_at": "2099-01-01T00:00:00Z"}, {}
            if self.mode == "echo-error":
                return 401, {"message": f"Bad credentials {bearer} {JWT_ECHO_MARK}"}, {}
            if self.mode == "redirect":
                return 302, "", {"Location": self.redirect_to}
            if self.mode == "bad-shape":
                return 201, {"token": "x y"}, {}
            if self.mode == "no-token":
                return 201, {}, {}
        if path == "/graphql":
            return 200, self.graphql_body, {}
        if path == "/repos/owner/repo":
            escaped = "\\u0067" + TOKEN[1:]  # `\uXXXX` エスケープ経由で復元されるトークン
            return 200, f'{{"default_branch": "develop", "plain": "{TOKEN}", "escaped": "{escaped}"}}', {}
        return 404, {"message": "no route"}, {}


@pytest.fixture
def servers():
    made: list[LocalServer] = []

    def make(mode: str = "ok", **kw: Any) -> LocalServer:
        s = LocalServer(mode, **kw)
        made.append(s)
        return s

    yield make
    for s in made:
        s.stop()


# --- GitHub App 認証 -----------------------------------------------------------------------------------------------------

def fake_signer(data: bytes, pem: Path) -> bytes:
    return b"SIG" + hashlib.sha256(data).digest()


def write_app(home: Path, *, profile: str = "dotfiles-ai", app_id: Any = 123, installation_id: Any = 456, pem: str = "dummy-pem") -> Path:
    d = home / ".config" / profile
    d.mkdir(parents=True, exist_ok=True)
    (d / "app.json").write_text(json.dumps({"app_id": app_id, "installation_id": installation_id, "note": "x"}), encoding="utf-8")
    (d / "app.pem").write_text(pem, encoding="utf-8")
    if os.name != "nt":
        (d / "app.json").chmod(0o600)
        (d / "app.pem").chmod(0o600)
    return d


def make_auth(home: Path, base: str = "http://127.0.0.1:1", **kw: Any) -> tauth.GitHubAppAuth:
    kw.setdefault("app_profile", "dotfiles-ai")
    kw.setdefault("repository", "repo")
    return tauth.GitHubAppAuth(home=home, api_base=base, signer=fake_signer, clock=lambda: 1_700_000_000, **kw)


def b64url_decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def test_build_app_jwt_structure_and_claims(tmp_path):
    jwt = tauth.build_app_jwt(123, tmp_path / "x.pem", now=1_700_000_000, signer=fake_signer)
    header, payload, sig = jwt.split(".")
    assert json.loads(b64url_decode(header)) == {"alg": "RS256", "typ": "JWT"}
    assert json.loads(b64url_decode(payload)) == {"iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540, "iss": "123"}
    assert b64url_decode(sig) == fake_signer(f"{header}.{payload}".encode("ascii"), tmp_path)
    assert "=" not in jwt  # base64url（パディングなし）


def test_build_app_jwt_signature_verifies_with_the_public_key_via_openssl(tmp_path):
    openssl = tauth.find_openssl()
    if openssl is None:
        pytest.skip("openssl が無い環境（署名の実検証は openssl が要る）")
    pem = tmp_path / "test.pem"
    subprocess.run([openssl, "genrsa", "-out", str(pem), "2048"], check=True, capture_output=True)
    pub = tmp_path / "pub.pem"
    subprocess.run([openssl, "rsa", "-in", str(pem), "-pubout", "-out", str(pub)], check=True, capture_output=True)
    jwt = tauth.build_app_jwt(42, pem, now=1_700_000_000)
    header, payload, sig = jwt.split(".")
    (tmp_path / "sig.bin").write_bytes(b64url_decode(sig))
    (tmp_path / "msg.txt").write_bytes(f"{header}.{payload}".encode("ascii"))
    verify = [openssl, "dgst", "-sha256", "-verify", str(pub), "-signature", str(tmp_path / "sig.bin"), str(tmp_path / "msg.txt")]
    ok = subprocess.run(verify, capture_output=True, text=True, encoding="utf-8")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    (tmp_path / "msg.txt").write_bytes(f"{header}.{payload}x".encode("ascii"))  # 改ざんは検証に失敗する
    bad = subprocess.run(verify, capture_output=True, text=True, encoding="utf-8")
    assert bad.returncode != 0


def test_signing_failure_never_includes_openssl_output(tmp_path):
    openssl = tauth.find_openssl()
    if openssl is None:
        pytest.skip("openssl が無い環境")
    pem = tmp_path / "broken.pem"
    pem.write_text("-----NOT A KEY-----\nSECRETBODY\n", encoding="utf-8")
    with pytest.raises(FlowError) as e:
        tauth.sign_rs256(b"data", pem)
    assert "SECRETBODY" not in str(e.value)


@pytest.mark.parametrize("data", [{"app_id": 1, "installation_id": 2}, {"app_id": "12", "installation_id": "34"}])
def test_load_app_config_accepts_positive_integers(tmp_path, data):
    p = tmp_path / "app.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    assert tauth.load_app_config(p) == (int(data["app_id"]), int(data["installation_id"]))


@pytest.mark.parametrize("text", [
    '{"app_id": 0, "installation_id": 1}', '{"app_id": -1, "installation_id": 1}', '{"app_id": true, "installation_id": 1}',
    '{"app_id": 1.5, "installation_id": 1}', '{"app_id": "1x", "installation_id": 1}', '{"app_id": 1}', '{"installation_id": 1}',
    "[]", "not json SECRETBODY", '{"app_id": null, "installation_id": null}', ""])
def test_load_app_config_rejects_bad_shapes_without_echoing_content(tmp_path, text):
    p = tmp_path / "app.json"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(FlowError) as e:
        tauth.load_app_config(p)
    assert "SECRETBODY" not in str(e.value)


def test_mint_token_posts_a_signed_jwt_and_returns_the_installation_token(tmp_path, servers):
    home = tmp_path / "home"
    write_app(home)
    srv = servers("ok")
    auth = make_auth(home, srv.base)
    assert auth.mint_token() == TOKEN
    method, path, headers, body = srv.requests[0]
    assert (method, path) == ("POST", "/app/installations/456/access_tokens")
    assert headers["authorization"].startswith("Bearer ") and json.loads(body) == {"repositories": ["repo"]}
    claims = json.loads(b64url_decode(headers["authorization"].split()[1].split(".")[1]))
    assert claims == {"iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540, "iss": "123"}
    assert auth.mint_token() == TOKEN and len(srv.requests) == 1  # 1 プロセスにつき 1 回
    assert TOKEN in auth.known_secrets and len(auth.known_secrets) == 2  # トークンと JWT の両方を伏せ字の対象にする


def test_mint_error_redacts_the_jwt_echoed_by_the_server(tmp_path, servers):
    home = tmp_path / "home"
    write_app(home)
    srv = servers("echo-error")
    auth = make_auth(home, srv.base)
    with pytest.raises(FlowError) as e:
        auth.mint_token()
    msg = str(e.value)
    sent_jwt = srv.requests[0][2]["authorization"].split()[1]
    assert sent_jwt not in msg and "***" in msg and "401" in msg and JWT_ECHO_MARK in msg


@pytest.mark.parametrize("mode", ["bad-shape", "no-token"])
def test_mint_rejects_unexpected_token_shapes(tmp_path, servers, mode):
    home = tmp_path / "home"
    write_app(home)
    with pytest.raises(FlowError, match="想定外"):
        make_auth(home, servers(mode).base).mint_token()


def test_mint_refuses_a_cross_origin_redirect_and_never_sends_the_jwt_there(tmp_path, servers):
    home = tmp_path / "home"
    write_app(home)
    other = servers("ok")
    srv = servers("redirect", redirect_to=f"{other.base}/app/installations/456/access_tokens")
    with pytest.raises(FlowError, match="別オリジン"):
        make_auth(home, srv.base).mint_token()
    assert other.requests == []  # 別オリジンには Authorization ヘッダ付きのリクエストが届かない


def test_same_origin_redirect_handler_refuses_scheme_downgrade_and_other_hosts():
    handler = SameOriginRedirect()
    req = urllib.request.Request("https://api.github.com/x")
    for new in ("http://api.github.com/x", "https://evil.example/x", "https://api.github.com:8443/x"):
        with pytest.raises(FlowError, match="別オリジン"):
            handler.redirect_request(req, None, 302, "Found", {}, new)
    assert handler.redirect_request(req, None, 302, "Found", {}, "https://api.github.com/y") is not None  # 同一オリジンは通す


def test_app_api_uses_bearer_token_and_redacts_plain_and_unicode_escaped_tokens(tmp_path, servers):
    srv = servers("ok")
    api = GitHubAppApi(TOKEN, base_url=srv.base, extra_secrets=("JWTSECRETVALUE",))
    status, data = api.request("GET", "/repos/owner/repo")
    assert status == 200 and srv.requests[0][2]["authorization"] == f"Bearer {TOKEN}"
    assert data["default_branch"] == "develop"
    assert TOKEN not in json.dumps(data) and data["plain"] == "***" and data["escaped"] == "***"
    status, data = api.request("POST", "/graphql", {"query": "x"})
    assert status == 200 and srv.requests[1][1] == "/graphql" and json.loads(srv.requests[1][3]) == {"query": "x"}


def test_app_api_connection_error_does_not_leak_token():
    api = GitHubAppApi(TOKEN, base_url="http://127.0.0.1:1", timeout=2)
    with pytest.raises(FlowError) as e:
        api.request("GET", "/repos/owner/repo")
    assert TOKEN not in str(e.value)


def test_make_api_returns_a_bearer_api_and_rejects_non_github(tmp_path, servers):
    home = tmp_path / "home"
    write_app(home)
    srv = servers("ok")
    auth = make_auth(home, srv.base)
    with pytest.raises(FlowError, match="GitHub"):
        auth.make_api("gitea", "http://gitea.test")
    assert srv.requests == []  # 拒否はトークン発行より前
    api = auth.make_api("github", "https://github.com")
    assert isinstance(api, GitHubAppApi) and api.token == TOKEN


def symlink_or_skip(link: Path, target: Path) -> bool:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        return False  # symlink を作れない環境（権限の無い Windows など）では、この前提の入力自体が作れない
    return True


@pytest.mark.parametrize("which", ["app.json", "app.pem", "profile-dir"])
def test_app_files_reject_symlinks_before_any_network_call(tmp_path, servers, which):
    home = tmp_path / "home"
    d = write_app(home)
    real = tmp_path / "real"
    real.mkdir()
    if which == "profile-dir":
        shutil.move(str(d), str(real / "p"))
        ok = symlink_or_skip(d, real / "p")
    else:
        (real / which).write_text((d / which).read_text(encoding="utf-8"), encoding="utf-8")
        (d / which).unlink()
        ok = symlink_or_skip(d / which, real / which)
    if not ok:
        return
    srv = servers("ok")
    with pytest.raises(FlowError, match="symlink"):
        make_auth(home, srv.base).mint_token()
    assert srv.requests == []


def test_app_files_missing_and_non_regular_are_rejected(tmp_path):
    home = tmp_path / "home"
    with pytest.raises(FlowError, match="見つかりません"):
        make_auth(home).mint_token()
    d = write_app(home)
    (d / "app.pem").unlink()
    (d / "app.pem").mkdir()
    with pytest.raises(FlowError, match="通常のファイル"):
        make_auth(home).mint_token()


def test_no_profile_and_no_explicit_paths_is_a_clear_error(tmp_path):
    with pytest.raises(FlowError, match="app_profile"):
        make_auth(tmp_path / "home", app_profile=None).mint_token()


@pytest.mark.parametrize("bad", ["../x", "A", "-x", "a/b", "a..b", ".x", ""])
def test_resolve_rejects_unsafe_profile_names(tmp_path, bad):
    with pytest.raises(FlowError):
        make_auth(tmp_path / "home", app_profile=bad or None)._resolve()


def test_explicit_paths_from_local_config_are_used_and_validated(tmp_path, servers):
    home = tmp_path / "home"
    d = tmp_path / "custom"
    d.mkdir()
    write = write_app(home)
    shutil.copy(write / "app.json", d / "a.json")
    shutil.copy(write / "app.pem", d / "a.pem")
    srv = servers("ok")
    auth = make_auth(home, srv.base, app_profile=None, app_config=str(d / "a.json"), app_pem=str(d / "a.pem"))
    assert auth.mint_token() == TOKEN
    for bad in ("../a.json", "rel/a.json"):
        with pytest.raises(FlowError):
            make_auth(home, app_profile=None, app_config=bad, app_pem=str(d / "a.pem"))._resolve()


# --- GIT_ASKPASS ---------------------------------------------------------------------------------------------------------

def https_target(repo: Path) -> Target:
    return Target("https://github.com", "owner", "repo", "origin", str(repo), "github")


def test_git_env_builds_a_private_askpass_that_is_removed_on_close(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    env, secrets = auth.git_env(None, https_target(repo))
    try:
        askpass = Path(env["GIT_ASKPASS"])
        tmp = askpass.parent
        assert askpass.is_file() and env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "never"
        assert env["GIT_CONFIG_COUNT"] == "5" and env["GIT_CONFIG_KEY_0"] == "credential.helper" and env["GIT_CONFIG_VALUE_0"] == ""
        assert env["GIT_CONFIG_KEY_1"] == "core.hooksPath" and Path(env["GIT_CONFIG_VALUE_1"]) == tmp / "hooks"
        # サブモジュールへの再帰（.gitmodules の別ホストへトークンつきで接続する経路）を禁じる
        assert (env["GIT_CONFIG_KEY_2"], env["GIT_CONFIG_VALUE_2"]) == ("fetch.recurseSubmodules", "false")
        assert (env["GIT_CONFIG_KEY_3"], env["GIT_CONFIG_VALUE_3"]) == ("push.recurseSubmodules", "no")
        assert (env["GIT_CONFIG_KEY_4"], env["GIT_CONFIG_VALUE_4"]) == ("submodule.recurse", "false")
        assert TOKEN in secrets
        assert TOKEN not in "".join(env.values())  # 環境変数にトークンそのものは載せない
        assert TOKEN not in askpass.read_text(encoding="utf-8")  # スクリプトにも載せない（0600 のファイルから読む）
        if os.name != "nt":
            assert (tmp / "token").stat().st_mode & 0o777 == 0o600
            assert askpass.stat().st_mode & 0o077 == 0 and tmp.stat().st_mode & 0o077 == 0  # 所有者のみ
        assert (tmp / "token").read_text(encoding="utf-8") == TOKEN
        env2, _ = auth.git_env(None, https_target(repo))  # 2 回目は同じ一時領域を再利用する
        assert env2["GIT_ASKPASS"] == env["GIT_ASKPASS"]
    finally:
        auth.close()
    assert not tmp.exists()
    auth.close()  # 何度呼んでもよい


@pytest.mark.skipif(os.name == "nt", reason="POSIX のシェルスクリプトの実行は Windows では検証しない（.cmd は別実装）")
def test_askpass_answers_username_and_password_prompts(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    env, _ = auth.git_env(None, https_target(repo))
    try:
        user = subprocess.run([env["GIT_ASKPASS"], "Username for 'https://github.com': "], capture_output=True, text=True,
                              encoding="utf-8", check=True)
        pw = subprocess.run([env["GIT_ASKPASS"], "Password for 'https://x-access-token@github.com': "], capture_output=True,
                            text=True, encoding="utf-8", check=True)
    finally:
        auth.close()
    assert user.stdout.strip() == "x-access-token" and pw.stdout.strip() == TOKEN


def test_git_env_requires_https_remotes(tmp_path):
    repo = make_repo(tmp_path, branch=None, remote="git@github.com:owner/repo.git")
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    with pytest.raises(FlowError, match="https"):
        auth.git_env(None, https_target(repo))
    assert auth._askpass_dir is None
    git(repo, "remote", "set-url", "origin", "https://github.com/owner/repo.git")
    git(repo, "remote", "set-url", "--push", "origin", "git@github.com:owner/repo.git")  # pushurl だけ ssh でも拒否する
    with pytest.raises(FlowError, match="https"):
        auth.git_env(None, https_target(repo))


def test_git_env_keeps_existing_git_config_entries(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, branch=None)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.x")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "1")
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    try:
        env, _ = auth.git_env(None, https_target(repo))
        assert env["GIT_CONFIG_COUNT"] == "6" and env["GIT_CONFIG_KEY_0"] == "core.x" and env["GIT_CONFIG_KEY_1"] == "credential.helper"
        assert env["GIT_CONFIG_KEY_2"] == "core.hooksPath"
        assert [env[f"GIT_CONFIG_KEY_{i}"] for i in (3, 4, 5)] == ["fetch.recurseSubmodules", "push.recurseSubmodules", "submodule.recurse"]
    finally:
        auth.close()


def test_make_auth_wires_the_profile_and_explicit_paths_from_config():
    adapter = tauth.make_auth(make_config(app_profile="p1", app_config="/a/app.json", app_pem="/a/app.pem"))
    assert (adapter.app_profile, adapter.app_config, adapter.app_pem) == ("p1", "/a/app.json", "/a/app.pem")


def test_cli_main_closes_the_auth_and_redacts_secrets_in_errors(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)

    def boom():
        raise FlowError(f"接続に失敗: token={TOKEN}")

    forge_client = env.ctx.fc
    forge_client.repo_info = boom  # type: ignore[method-assign]
    assert env.run("pr") == 1
    err = capsys.readouterr().err
    assert TOKEN not in err and "***" in err
    assert env.auth.closed == 1  # 失敗しても一時の GIT_ASKPASS を消す


# --- Auto-Merge（GraphQL） -------------------------------------------------------------------------------------------------

HEAD_OID = "a" * 40


def client(forge: Any) -> ForgeClient:
    return ForgeClient("github", forge, "owner", "repo")


def test_enable_github_automerge_sends_the_squash_mutation_and_reports_enabled():
    forge = FakeGitHub()
    assert client(forge).enable_github_automerge("PR_kwDOtest123", HEAD_OID) == ("enabled", "")
    (call,) = forge.graphql_calls()
    assert call[0] == "POST" and call[2]["variables"] == {"id": "PR_kwDOtest123", "headOid": HEAD_OID}
    assert "enablePullRequestAutoMerge" in call[2]["query"] and "SQUASH" in call[2]["query"]
    assert "expectedHeadOid: $headOid" in call[2]["query"]  # 予約する head を固定する（公式フィールド）
    assert "PR_kwDOtest123" not in call[2]["query"]  # ID は変数で渡す（クエリ文字列へ埋め込まない）


def test_enable_github_automerge_treats_already_enabled_as_success():
    forge = FakeGitHub()
    forge.graphql = (200, {"errors": [{"message": "Auto merge is already enabled for this pull request"}]})
    assert client(forge).enable_github_automerge("PR_kwDOtest123", HEAD_OID)[0] == "already-enabled"


@pytest.mark.parametrize("body", [
    {"errors": [{"message": "Pull request is in clean status"}]},
    {"errors": [{"message": "Auto merge is not allowed for this repository"}]},
    {"errors": "boom"},
    {"data": {"enablePullRequestAutoMerge": None}},
    {"data": None},
])
def test_enable_github_automerge_reports_failure_with_the_reason(body):
    forge = FakeGitHub()
    forge.graphql = (200, body)
    outcome, message = client(forge).enable_github_automerge("PR_kwDOtest123", HEAD_OID)
    assert outcome == "failed" and message


@pytest.mark.parametrize("response", [(401, {"message": "Bad credentials"}), (502, "bad gateway"), (200, "text")])
def test_enable_github_automerge_raises_on_http_or_shape_errors(response):
    forge = FakeGitHub()
    forge.graphql = response
    with pytest.raises(FlowError):
        client(forge).enable_github_automerge("PR_kwDOtest123", HEAD_OID)


@pytest.mark.parametrize("node", ["", "x", "a b", "a;b", None, "A" * 300])
def test_enable_github_automerge_validates_node_id_before_any_call(node):
    forge = FakeGitHub()
    with pytest.raises(FlowError):
        client(forge).enable_github_automerge(node, HEAD_OID)  # type: ignore[arg-type]
    assert forge.calls == []


def test_enable_github_automerge_is_github_only():
    with pytest.raises(FlowError, match="GitHub"):
        ForgeClient("gitea", FakeGitHub(), "o", "r").enable_github_automerge("PR_kwDOtest123", HEAD_OID)


def test_node_id_is_required_and_kept_by_get_find_and_create_pr():
    forge = FakeGitHub()
    fc = client(forge)
    pr, created = fc.create_pr("ai/x", "develop", "t", "b")
    assert created and fc.node_id(pr) == "PR_kwDOtest123"
    assert fc.node_id(fc.get_pr(7)) == "PR_kwDOtest123"
    found = fc.find_pr("ai/x", "develop")
    assert found is not None and fc.node_id(found) == "PR_kwDOtest123"
    again, created2 = fc.create_pr("ai/x", "develop", "t", "b")  # 422 → 既存を再利用
    assert not created2 and fc.node_id(again) == "PR_kwDOtest123"
    for bad in ({}, {"node_id": 5}, {"node_id": "a b"}, {"number": 7, "node_id": ""}):
        with pytest.raises(FlowError):
            ForgeClient.node_id(bad)


def test_graphql_goes_through_the_real_http_api_with_bearer_auth(servers):
    srv = servers("ok")
    fc = ForgeClient("github", GitHubAppApi(TOKEN, base_url=srv.base), "owner", "repo")
    assert fc.enable_github_automerge("PR_kwDOtest123", HEAD_OID) == ("enabled", "")
    method, path, headers, body = srv.requests[0]
    assert (method, path, headers["authorization"]) == ("POST", "/graphql", f"Bearer {TOKEN}")
    assert json.loads(body)["variables"] == {"id": "PR_kwDOtest123", "headOid": HEAD_OID}
    srv.graphql_body = {"errors": [{"message": f"leak {TOKEN}"}]}  # サーバが返した本文にトークンが混ざっても伏せ字
    outcome, message = fc.enable_github_automerge("PR_kwDOtest123", HEAD_OID)
    assert outcome == "failed" and TOKEN not in message and "***" in message


# --- 設定（strict で増えたキー） -------------------------------------------------------------------------------------------

def load(repo: Path, home: Path, env: dict[str, str] | None = None):
    return tc.load_config(repo, ("github.com/owner/repo", "owner/repo"), env=env or {}, home=home)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("prefix", ["ai/", "ai-", "bot/x/", "a"])
def test_branch_prefix_accepts_safe_prefixes(tmp_path, prefix):
    write(tmp_path / "r" / ".github" / "tachy.toml", f'tier = "fast"\nbranch_prefix = "{prefix}"\n')
    assert load(tmp_path / "r", tmp_path / "h").branch_prefix == prefix


@pytest.mark.parametrize("prefix", ["", "  ", "-ai/", "../", "a..b/", "a b/", "a//", "/ai/", "ai@{/", ".x/"])
def test_branch_prefix_rejects_unsafe_values(tmp_path, prefix):
    write(tmp_path / "r" / ".github" / "tachy.toml", f'tier = "fast"\nbranch_prefix = "{prefix}"\n')
    with pytest.raises(FlowError, match="branch_prefix"):
        load(tmp_path / "r", tmp_path / "h")


def test_branch_prefix_must_be_a_string(tmp_path):
    write(tmp_path / "r" / ".github" / "tachy.toml", 'tier = "fast"\nbranch_prefix = 3\n')
    with pytest.raises(FlowError, match="branch_prefix"):
        load(tmp_path / "r", tmp_path / "h")


@pytest.mark.parametrize("profile", ["dotfiles-ai", "a", "a.b_c-d", "0x"])
def test_app_profile_accepts_safe_names(tmp_path, profile):
    write(tmp_path / "r" / ".github" / "tachy.toml", f'tier = "strict"\n[auth]\nmode = "github-app"\napp_profile = "{profile}"\n')
    cfg = load(tmp_path / "r", tmp_path / "h")
    assert cfg.app_profile == profile and cfg.auth_mode == "github-app"


@pytest.mark.parametrize("profile", ["", "A", "-x", "../x", "a/b", "a\\\\b", "a..b", ".x", "a b", "x" * 65, "a."])
def test_app_profile_rejects_unsafe_names(tmp_path, profile):
    write(tmp_path / "r" / ".github" / "tachy.toml", f'tier = "strict"\n[auth]\nmode = "github-app"\napp_profile = "{profile}"\n')
    with pytest.raises(FlowError, match="app_profile"):
        load(tmp_path / "r", tmp_path / "h")


@pytest.mark.parametrize("key", ["app_config", "app_pem", "token_path"])
def test_secret_paths_cannot_be_set_in_repo_config_flat_or_in_auth_table(tmp_path, key):
    for body in (f'tier = "strict"\n{key} = "/x/y"\n', f'tier = "strict"\n[auth]\n{key} = "/x/y"\n'):
        write(tmp_path / "r" / ".github" / "tachy.toml", body)
        with pytest.raises(FlowError, match="repo 内設定に書けません"):
            load(tmp_path / "r", tmp_path / "h")


def test_local_config_may_set_explicit_app_paths_but_not_parent_refs(tmp_path):
    home = tmp_path / "h"
    write(home / ".config" / "tachy" / "repos.toml",
          '[repos."owner/repo"]\ntier = "strict"\n[repos."owner/repo".auth]\nmode = "github-app"\n'
          'app_config = "/s/a.json"\napp_pem = "/s/a.pem"\n')
    cfg = load(tmp_path / "r", home)
    assert (cfg.source, cfg.app_config, cfg.app_pem) == ("local", "/s/a.json", "/s/a.pem")
    write(home / ".config" / "tachy" / "repos.toml", '[repos."owner/repo"]\ntier = "strict"\napp_pem = "../a.pem"\n')
    with pytest.raises(FlowError, match=r"`\.\.`"):
        load(tmp_path / "r", home)


def test_auth_table_is_an_alias_and_conflicts_are_rejected(tmp_path):
    r = tmp_path / "r" / ".github" / "tachy.toml"
    write(r, 'tier = "strict"\nauth_mode = "github-app"\n')
    flat = load(tmp_path / "r", tmp_path / "h")
    write(r, 'tier = "strict"\n[auth]\nmode = "github-app"\n')
    assert load(tmp_path / "r", tmp_path / "h") == flat
    for body, needle in (('tier = "strict"\nauth_mode = "github-app"\n[auth]\nmode = "github-app"\n', "両方"),
                         ('tier = "strict"\n[auth]\nmystery = 1\n', "未知のキー"),
                         ('tier = "strict"\nauth = "x"\n', "表"),
                         ('tier = "strict"\n[auth]\nmode = "oauth"\n', "auth_mode")):
        write(r, body)
        with pytest.raises(FlowError, match=needle):
            load(tmp_path / "r", tmp_path / "h")


def test_dotfiles_own_tachy_toml_loads_as_strict_with_the_expected_settings(tmp_path):
    cfg = tc.load_config(ROOT, ("github.com/applejxd/dotfiles", "applejxd/dotfiles"), env={}, home=tmp_path / "h")
    assert (cfg.tier, cfg.gate, cfg.auth_mode, cfg.source) == ("strict", "codeowners", "github-app", "repo")
    assert (cfg.base_branch, cfg.branch_prefix, cfg.app_profile, cfg.auto_merge) == ("main", "ai/", "dotfiles-ai", True)
    assert cfg.app_config is None and cfg.app_pem is None and cfg.token_path is None


def test_dotfiles_codeowners_protects_tachy_itself():
    rules = tco.parse_codeowners((ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8"))
    sample = [".github/tachy.toml", "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy_cli.py",
              "home/dot_agents/skills/ai-pr-pipeline/scripts/tachy/auth.py", "README.md", "docs/spec/x.md"]
    cls = tco.classify(rules, sample)
    assert set(cls.protected) == set(sample[:3]) and cls.case_evasion == ()
    assert tco.classify(rules, [".GitHub/tachy.toml"]).case_evasion == (".GitHub/tachy.toml",)


def weaken(base_toml: str, cur: tc.TachyConfig) -> list[str]:
    base = tc.config_from_text(base_toml, where="base", machine_tier="fast")
    return pipeline.weakening(cur, base)


STRICT_BASE = 'tier = "strict"\nbranch_prefix = "ai/"\n[auth]\nmode = "github-app"\napp_profile = "dotfiles-ai"\n'


def test_weakening_refuses_removed_or_changed_branch_prefix_and_downgraded_tier():
    assert weaken(STRICT_BASE, make_config()) == []
    assert any("撤去" in p for p in weaken(STRICT_BASE, make_config(branch_prefix=None)))
    assert any("変更" in p and "'bot/'" in p for p in weaken(STRICT_BASE, make_config(branch_prefix="bot/")))
    downgraded = make_config(tier="checked", gate="three-color", auth_mode="user")
    assert any("tier が strict から checked" in p for p in weaken(STRICT_BASE, downgraded))
    assert any("app_profile" in p for p in weaken(STRICT_BASE, make_config(app_profile="other")))
    assert weaken('tier = "strict"\n', make_config(branch_prefix=None, app_profile=None)) == []  # base に無ければ新設は強化なので許す


def test_require_branch_prefix_helper():
    tgate.require_branch_prefix("ai/x", "ai/")
    tgate.require_branch_prefix("anything", None)
    with pytest.raises(FlowError, match="branch_prefix"):
        tgate.require_branch_prefix("feature/x", "ai/")


# --- CODEOWNERS の解釈 --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "path", "protected"), [
    ("/docs/ @o", "docs/a.md", True),
    ("/docs/ @o", "docs", False),  # 末尾スラッシュはディレクトリだけ
    ("/docs/ @o", "x/docs/a.md", False),  # 先頭スラッシュは根から
    ("docs/ @o", "x/docs/a.md", True),  # 中間にスラッシュが無ければ任意の深さ
    ("/a.txt @o", "a.txt", True),
    ("/a.txt @o", "a.txt/b", True),  # ファイル名の一致はその配下にも及ぶ（gitignore と同じ）
    ("*.py @o", "x/y/z.py", True),
    ("*.py @o", "x/y/z.pyc", False),
    ("/scripts/*.py @o", "scripts/a.py", True),
    ("/scripts/*.py @o", "scripts/sub/a.py", False),  # `*` は `/` を越えない
    ("/scripts/**/*.py @o", "scripts/sub/deep/a.py", True),
    ("/a/**/b @o", "a/b", True),
    ("/a/**/b @o", "a/x/y/b", True),
    ("/a/** @o", "a/x/y", True),
    ("/a?.txt @o", "ab.txt", True),
    ("/a?.txt @o", "a/.txt", False),
    ("/x @o\n/x", "x", False),  # オーナーの無い行は、保護を外す（最後に一致した行が勝つ）
    ("/x\n/x @o", "x", True),
    ("/x @o # コメント", "x", True),
    ("# /x @o", "x", False),
    ("/Docs/ @o", "docs/a", False),  # 大文字小文字は区別する
])
def test_codeowners_matching(text, path, protected):
    assert (path in tco.classify(tco.parse_codeowners(text), [path]).protected) is protected


def test_codeowners_case_evasion_is_reported_only_when_the_exact_case_does_not_match():
    rules = tco.parse_codeowners("/secure/ @o\n")
    cls = tco.classify(rules, ["secure/a", "Secure/a", "SECURE/b/c", "other/a"])
    assert cls.protected == ("secure/a",) and cls.case_evasion == ("SECURE/b/c", "Secure/a")


@pytest.mark.parametrize("line", ["!/x @o", "/x[ab] @o", "/x\\y @o", "/x] @o", "\\#a @o"])
def test_codeowners_unsupported_syntax_is_fail_closed(line):
    with pytest.raises(FlowError, match="構文"):
        tco.parse_codeowners(line)


def test_codeowners_is_read_from_the_trusted_commit_in_github_priority_order(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None, base_files={"CODEOWNERS": "/r @o\n", "docs/CODEOWNERS": "/d @o\n"})
    sha = git(repo, "rev-parse", "HEAD")
    assert tco.read_codeowners(run_git, str(repo), sha) == ("CODEOWNERS", "/r @o\n")
    commit_files(repo, {".github/CODEOWNERS": "/g @o\n"})
    assert tco.read_codeowners(run_git, str(repo), git(repo, "rev-parse", "HEAD"))[0] == ".github/CODEOWNERS"
    only_docs = make_repo(tmp_path / "docs-only", branch=None, codeowners=None, base_files={"docs/CODEOWNERS": "/d @o\n"})
    assert tco.read_codeowners(run_git, str(only_docs), git(only_docs, "rev-parse", "HEAD"))[0] == "docs/CODEOWNERS"


def test_missing_or_symlink_codeowners_is_fail_closed(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    with pytest.raises(FlowError, match="CODEOWNERS"):
        tco.read_codeowners(run_git, str(repo), git(repo, "rev-parse", "HEAD"))
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input="README.md", check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},.github/CODEOWNERS")  # symlink を FS に作らず index に直接入れる
    git(repo, "commit", "-q", "-m", "chore: symlink")
    with pytest.raises(FlowError, match="通常のファイル"):
        tco.read_codeowners(run_git, str(repo), git(repo, "rev-parse", "HEAD"))


def test_the_working_tree_codeowners_is_not_trusted_only_the_base_commit(tmp_path):
    repo = make_repo(tmp_path, files={"secure/x.txt": "x\n"}, codeowners="/secure/ @owner\n")
    commit_files(repo, {".github/CODEOWNERS": "# 保護を全部外した\n"}, "chore: weaken")  # 作業ブランチ側で保護を外しても…
    env = StrictEnv(repo, FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert "secure/x.txt" in result.protected_paths  # …判定は base の CODEOWNERS による


# --- CodeownersGate ---------------------------------------------------------------------------------------------------

def gate_ctx(env: StrictEnv, *, title: str = "feat: x", body: str = "") -> tgate.GateContext:
    sha = head_sha(env.repo)
    env.forge.branch_shas["develop"] = git(env.repo, "rev-parse", "develop")
    git(env.repo, "update-ref", "refs/remotes/origin/develop", env.forge.branch_shas["develop"])
    return tgate.GateContext(env.repo, git(env.repo, "rev-parse", "--abbrev-ref", "HEAD"), "develop", "origin", sha, False, title, body)


def test_gate_reports_protected_paths_and_a_green_result(tmp_path):
    repo = make_repo(tmp_path, files={"feature.txt": "x\n", ".github/workflows/ci.yml": "name: ci\n", "scripts/a.py": "x = 1\n"})
    env = StrictEnv(repo, FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert result.green and result.changed_count == 3
    assert result.protected_paths == (".github/workflows/ci.yml", "scripts/a.py") and result.case_evasion == ()


def test_gate_without_protected_paths_is_green_with_empty_list(tmp_path):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert result.green and result.protected_paths == () and "保護パスなし" in result.summary


def test_gate_stops_red_on_case_evasion(tmp_path):
    env = StrictEnv(make_repo(tmp_path, files={"Secure/evil.txt": "x\n"}), FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and result.case_evasion == ("Secure/evil.txt",)
    assert "CASE_EVASION:Secure/evil.txt" in result.reasons


def test_gate_stops_red_on_builtin_secret_in_added_lines_without_echoing_it(tmp_path):
    secret = secret_text()
    env = StrictEnv(make_repo(tmp_path, files={"cfg.txt": f"key = {secret}\n"}), FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and any(r.startswith("SECRET_BUILTIN:github_token:cfg.txt:1") for r in result.reasons)
    assert secret not in json.dumps(result.reasons) and secret not in "\n".join(result.lines())


def test_gate_stops_red_on_secrets_in_title_and_body(tmp_path):
    secret = secret_text()
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    for kw in ({"title": f"feat: {secret}"}, {"body": f"token {secret}"}):
        result = env.gate.pre_open(gate_ctx(env, **kw))
        assert result.exit_code == 20 and any(r.startswith("SECRET_BUILTIN:github_token:commit[") for r in result.reasons)
        assert secret not in json.dumps(result.reasons)


def test_gate_stops_red_when_gitleaks_reports_a_leak_or_errors_or_raises(tmp_path):
    repo = make_repo(tmp_path)
    for scanner, needle in ((lambda *a: ("leak", "x"), "GITLEAKS_FINDING"),
                            (lambda *a: ("scanner_error", "gitleaks 異常終了 (exit=2)"), "GITLEAKS_ERROR"),
                            (lambda *a: ("weird", None), "GITLEAKS_ERROR")):
        env = StrictEnv(repo, FakeGitHub(), scanner=scanner)
        result = env.gate.pre_open(gate_ctx(env))
        assert result.exit_code == 20 and any(r.startswith(needle) for r in result.reasons)

    def raising(*a):
        raise OSError("boom")
    env = StrictEnv(repo, FakeGitHub(), scanner=raising)
    result = env.gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and any("GITLEAKS_ERROR" in r for r in result.reasons)


def test_gate_default_scanner_is_fail_closed_when_gitleaks_is_missing(tmp_path, monkeypatch):
    """gitleaks が無い CI ランナーでも、既定のスキャナは fail-closed で 🔴 になる（PATH に gitleaks も mise も無い状態を再現）。"""
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    repo = make_repo(tmp_path)
    env = StrictEnv(repo, FakeGitHub())
    gate = tgate.CodeownersGate(branch_prefix="ai/", git=run_git)  # secret_scanner は既定
    result = gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and any(r.startswith("GITLEAKS_ERROR") for r in result.reasons)


def test_gate_scanner_receives_the_range_and_base_and_detects_gitleaks_config_changes(tmp_path):
    seen: list[tuple] = []
    repo = make_repo(tmp_path, files={".gitleaks.toml": "[extend]\nuseDefault = true\n"})
    env = StrictEnv(repo, FakeGitHub(), scanner=lambda *a: (seen.append(a), ("clean", None))[1])
    assert env.gate.pre_open(gate_ctx(env)).green
    root, merge_base, head, base_sha, touched = seen[0]
    assert (root, head, touched) == (repo, head_sha(repo), True)
    assert merge_base == base_sha == git(repo, "rev-parse", "develop")


def test_gate_refuses_dirty_worktree_tracked_tmp_empty_diff_and_branches(tmp_path):
    repo = make_repo(tmp_path)
    env = StrictEnv(repo, FakeGitHub())
    (repo / "untracked.txt").write_text("u\n", encoding="utf-8")
    with pytest.raises(FlowError, match="未コミット"):
        env.gate.pre_open(gate_ctx(env))
    (repo / "untracked.txt").unlink()
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(FlowError, match="未コミット"):
        env.gate.pre_open(gate_ctx(env))
    git(repo, "checkout", "--", "README.md")

    (repo / ".tmp").mkdir()
    (repo / ".tmp" / "leak.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "-f", ".tmp/leak.txt")  # .gitignore を越えて追跡させた状態
    git(repo, "commit", "-q", "-m", "chore: tmp")
    with pytest.raises(FlowError, match=r"\.tmp/"):
        env.gate.pre_open(gate_ctx(env))

    empty = make_repo(tmp_path / "e", files={})
    env2 = StrictEnv(empty, FakeGitHub())
    with pytest.raises(FlowError, match="差分が空"):
        env2.gate.pre_open(gate_ctx(env2))


def test_gate_branch_checks_protected_head_and_prefix(tmp_path):
    gate = tgate.CodeownersGate(branch_prefix="ai/")
    for head in ("develop", "main", "master", "HEAD"):
        with pytest.raises(FlowError, match="保護枝"):
            gate.check_branch(head=head, base="develop", default_branch="develop")
    with pytest.raises(FlowError, match="保護枝"):
        gate.check_branch(head="release", base="release", default_branch="develop")
    with pytest.raises(FlowError, match="branch_prefix"):
        gate.check_branch(head="feature/x", base="develop", default_branch="develop")
    gate.check_branch(head="ai/x", base="develop", default_branch="develop")
    tgate.CodeownersGate().check_branch(head="feature/x", base="develop", default_branch="develop")  # prefix なしなら制限しない


def test_gate_fails_closed_without_codeowners_in_the_base(tmp_path):
    env = StrictEnv(make_repo(tmp_path, codeowners=None), FakeGitHub())
    with pytest.raises(FlowError, match="CODEOWNERS"):
        env.gate.pre_open(gate_ctx(env))


def test_gate_pre_merge_defers_to_server_side_controls():
    result = tgate.CodeownersGate().pre_merge(tgate.GateContext(None, "ai/x", "develop", "origin", "a" * 40), 7, {}, {})
    assert result.green and "サーバ側" in result.summary


def test_added_lines_parser_tracks_paths_and_line_numbers():
    class L:
        def __init__(self, path, line_no, text):
            self.path, self.line_no, self.text = path, line_no, text

    diff = ("diff --git a/x.txt b/x.txt\n--- a/x.txt\n+++ b/x.txt\n@@ -1,0 +5,2 @@\n+one\n+two\n"
            "diff --git a/gone b/gone\n--- a/gone\n+++ /dev/null\n@@ -1 +0,0 @@\n-old\n")
    lines = tgate.added_lines(diff, L)
    assert [(i.path, i.line_no, i.text) for i in lines] == [("x.txt", 5, "one"), ("x.txt", 6, "two")]


# --- strict の pr ----------------------------------------------------------------------------------------------------------

def out_json(capsys) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def test_pr_dry_run_prints_a_structured_summary_and_writes_nothing(tmp_path, capsys):
    repo = make_repo(tmp_path, files={"feature.txt": "x\n", "scripts/ci_policy.py": "x = 1\n"})
    env = StrictEnv(repo, FakeGitHub())
    assert env.run("pr", "--dry-run") == 0
    cap = capsys.readouterr()
    data = json.loads(cap.out)  # 標準出力は JSON だけ（経過は標準エラー）
    assert data.pop("preflight")["ok"] is True
    assert data == {"dry_run": True, "tier": "strict", "auth_mode": "github-app", "platform": "github", "repo": "owner/repo",
                    "branch": "ai/x", "base": "develop", "title": "feat: x", "changed_count": 2,
                    "protected_paths": ["scripts/ci_policy.py"], "schema_version": 1, "command": "pr", "phase": "pr",
                    "status": "dry-run", "reason_code": "OK", "next_actor": "agent", "next_action": "run-pr"}
    assert "[gate]" in cap.err and "dry-run" in cap.err
    assert env.pushes == [] and env.forge.writes() == []


def test_pr_pushes_the_checked_sha_non_forced_creates_the_pr_and_reserves_squash_auto_merge(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    assert env.run("pr") == 0
    data = out_json(capsys)
    assert env.pushes == [[
        "push", "--no-recurse-submodules", "--no-follow-tags", "--set-upstream", "--", "origin", f"{head_sha(repo)}:refs/heads/ai/x"]]
    assert not any(a in ("--force", "-f", "--force-with-lease") for a in env.pushes[0])
    assert forge.pr and forge.pr["title"] == "feat: x" and forge.pr["body"] == "本文" and forge.pr["base"]["ref"] == "develop"
    (gql,) = forge.graphql_calls()
    assert gql[2]["variables"] == {"id": "PR_kwDOtest123", "headOid": head_sha(repo)}  # expectedHeadOid で検問済みの先端に固定
    assert data["pr_number"] == 7 and data["pr_url"] == "https://github.com/owner/repo/pull/7" and data["created"] is True
    assert data["auto_merge_enabled"] is True and data["needs_human_approval"] is False and data["protected_paths"] == []
    assert data["head_sha"] == head_sha(repo) and data["status"] == "auto-merge-scheduled" and data["merged"] is False
    assert TOKEN not in json.dumps(data)


def test_pr_reuses_an_existing_open_pr(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    forge.pr = forge.make_pr("ai/x", "develop")
    forge.pr["head"]["sha"] = head_sha(repo)
    assert env.run("pr") == 0
    data = out_json(capsys)
    assert data["created"] is False and data["auto_merge_enabled"] is True


@pytest.mark.parametrize("dry_run", [False, True])
def test_pr_workflow_change_requires_human_push_and_resumes_at_exact_sha(tmp_path, capsys, dry_run):
    repo = make_repo(tmp_path, files={".github/workflows/ci.yml": "name: ci\n"})
    env = StrictEnv(repo, FakeGitHub())
    flags = ["--dry-run"] if dry_run else []
    for push_flags, remote_sha in (([], head_sha(repo)), (["--no-push"], None), (["--no-push"], "b" * 40)):
        env.remote_sha = remote_sha
        assert env.run("pr", "--json", *flags, *push_flags) == 1
        data = out_json(capsys)
        assert data["status"] == "blocked" and data["reason_code"] == "WORKFLOWS_HUMAN_PUSH"
        assert data["next_actor"] == "human" and data["next_action"] == "human-push-then-no-push"
        assert f"git push origin {head_sha(repo)}:refs/heads/ai/x && tachy pr --no-push" in data["next_command"]
        assert not env.pushes and not env.forge.writes()
    env.remote_sha = head_sha(repo)
    assert env.run("pr", "--json", "--no-push", *flags) == 0
    assert out_json(capsys)["status"] == ("dry-run" if dry_run else "awaiting-approval")
    assert env.pushes == [] and bool(env.forge.pr) == (not dry_run)


def test_pr_workflow_preflight_blocks_a_mixed_case_path_before_push(tmp_path, capsys):
    repo = make_repo(tmp_path, files={".GitHub/Workflows/ci.yml": "name: ci\n"})
    env = StrictEnv(repo, FakeGitHub())
    assert env.run("pr", "--json") == 1
    data = out_json(capsys)
    assert (data["status"], data["reason_code"]) == ("blocked", "WORKFLOWS_HUMAN_PUSH")
    assert not env.pushes and not env.forge.writes()


def test_pr_with_protected_paths_does_not_wait_forever_and_flags_human_approval(tmp_path, capsys):
    repo = make_repo(tmp_path, files={"scripts/ci_policy.py": "x = 1\n"})
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    assert env.run("pr", "--wait", "600") == 0
    cap = capsys.readouterr()
    data = json.loads(cap.out)
    assert data["needs_human_approval"] is True and data["status"] == "awaiting-approval" and data["auto_merge_enabled"] is True
    assert data["protected_paths"] == ["scripts/ci_policy.py"] and "Approve 待ち" in cap.err
    assert env.clock.t == 0  # 待機（sleep）していない


def test_pr_wait_returns_when_the_server_side_auto_merge_completes(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    forge.merge_at_get = 5
    forge.run_status, forge.conclusion = "in_progress", None
    env = StrictEnv(repo, forge)
    assert env.run("pr", "--wait", "100", "--interval", "5") == 0
    data = out_json(capsys)
    assert data["merged"] is True and data["status"] == "merged"
    assert env.clock.t > 0


def test_pr_wait_reports_ci_failure_without_merging(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    forge.conclusion = "failure"
    env = StrictEnv(repo, forge)
    assert env.run("pr", "--wait", "100") == 4
    data = out_json(capsys)
    assert data["merged"] is False and data["status"] == "ci-failed"


def test_pr_wait_times_out_and_keeps_the_reservation(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    forge.run_status, forge.conclusion = "in_progress", None
    env = StrictEnv(repo, forge)
    assert env.run("pr", "--wait", "12", "--interval", "5") == 3
    cap = capsys.readouterr()
    assert json.loads(cap.out)["status"] == "timeout" and "予約済みのまま" in cap.err


def test_pr_wait_stops_if_the_pr_head_moves(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    orig = forge.request

    def request(method, path, body=None):
        status, data = orig(method, path, body)
        if method == "GET" and path == f"{ROOT_PATH}/pulls/7" and forge.gets >= 3 and isinstance(data, dict):
            data = {**data, "head": {**data["head"], "sha": "f" * 40}}
        return status, data

    forge.request = request  # type: ignore[method-assign]
    forge.run_status, forge.conclusion = "in_progress", None
    assert env.run("pr", "--wait", "100") == 1
    assert out_json(capsys)["status"] == "head-moved"


def test_pr_treats_already_enabled_as_success_and_reports_failures(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    forge.graphql = (200, {"errors": [{"message": "Auto merge is already enabled"}]})
    assert StrictEnv(repo, forge).run("pr") == 0
    assert out_json(capsys)["auto_merge_enabled"] is True

    forge2 = FakeGitHub()
    forge2.graphql = (200, {"errors": [{"message": "Pull request is in clean status"}]})
    env2 = StrictEnv(repo, forge2)
    assert env2.run("pr") == 1
    cap = capsys.readouterr()
    data = json.loads(cap.out)
    assert data["auto_merge_enabled"] is False and "clean status" in data["auto_merge_error"] and "予約できません" in cap.err


@pytest.mark.parametrize(("extra", "cfg"), [(["--no-auto-merge"], {}), ([], {"auto_merge": False})])
def test_pr_without_auto_merge_creates_the_pr_only(tmp_path, capsys, extra, cfg):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge, **cfg)
    assert env.run("pr", *extra) == 0
    data = out_json(capsys)
    assert data["auto_merge_enabled"] is False and forge.graphql_calls() == [] and data["pr_number"] == 7


def test_pr_no_push_requires_the_remote_to_match_the_checked_sha(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = StrictEnv(repo, FakeGitHub())
    env.remote_sha = "b" * 40
    assert env.run("pr", "--no-push") == 1
    assert "一致しません" in capsys.readouterr().err and env.forge.writes() == []
    env.remote_sha = head_sha(repo)
    assert env.run("pr", "--no-push") == 0 and env.pushes == []


@pytest.mark.parametrize(("kw", "needle"), [
    ({"files": {"Secure/e.txt": "x\n"}}, "CASE_EVASION"),
    ({"files": {"c.txt": f"k = {secret_text()}\n"}}, "SECRET_BUILTIN"),
])
def test_pr_stops_red_before_any_write(tmp_path, capsys, kw, needle):
    repo = make_repo(tmp_path, **kw)
    env = StrictEnv(repo, FakeGitHub())
    for flags in (["--dry-run"], []):
        assert env.run("pr", *flags) == 20
        cap = capsys.readouterr()
        assert cap.out == "" and needle in cap.err and secret_text() not in cap.err
    assert env.pushes == [] and env.forge.writes() == []


def test_pr_stops_red_when_gitleaks_cannot_run(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = StrictEnv(repo, FakeGitHub(), scanner=lambda *a: ("scanner_error", "gitleaks が PATH 上に見つかりません"))
    assert env.run("pr") == 20
    assert "GITLEAKS_ERROR" in capsys.readouterr().err and env.pushes == [] and env.forge.writes() == []


def test_pr_refuses_protected_branch_prefix_mismatch_dirty_and_non_github(tmp_path, capsys):
    repo = make_repo(tmp_path, branch="feature/x")
    env = StrictEnv(repo, FakeGitHub())
    assert env.run("pr") == 1
    assert "branch_prefix" in capsys.readouterr().err
    git(repo, "switch", "-q", "develop")
    assert env.run("pr") == 1
    assert "同じ" in capsys.readouterr().err  # base（develop）上での実行
    git(repo, "switch", "-q", "-c", "ai/y")
    commit_files(repo, {"a.txt": "a\n"})
    (repo / "dirty.txt").write_text("d\n", encoding="utf-8")
    env2 = StrictEnv(repo, FakeGitHub())
    assert env2.run("pr") == 1
    assert "未コミット" in capsys.readouterr().err
    (repo / "dirty.txt").unlink()
    env2.ctx.kind = "gitea"
    assert env2.run("pr") == 1
    assert "GitHub" in capsys.readouterr().err
    for e in (env, env2):
        assert e.pushes == [] and e.forge.writes() == []


def test_pr_refuses_fix_and_bundle_targets(tmp_path, capsys):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    assert env.run("pr", "--fix") == 1
    assert "--fix" in capsys.readouterr().err
    assert env.run("pr", "--base", "bundle/x") == 1
    assert "bundle" in capsys.readouterr().err
    assert env.forge.writes() == []


def test_pr_refuses_a_config_weaker_than_the_base(tmp_path, capsys):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    env = StrictEnv(repo, FakeGitHub(), branch_prefix=None)
    assert env.run("pr") == 1
    err = capsys.readouterr().err
    assert "弱くなっている" in err and "branch_prefix" in err
    assert env.pushes == [] and env.forge.writes() == []


def test_pr_stops_when_fetch_fails_or_api_tip_differs(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = StrictEnv(repo, FakeGitHub())
    env.fetch_fails = True
    assert env.run("pr") == 1
    assert "fetch できない" in capsys.readouterr().err
    env.fetch_fails = False
    env.forge.branch_shas["develop"] = git(repo, "rev-parse", "develop")
    orig = env.forge.request

    def request(method, path, body=None):
        if method == "GET" and path.endswith("/branches/develop"):
            return 200, {"commit": {"sha": "c" * 40}}
        return orig(method, path, body)

    env.forge.request = request  # type: ignore[method-assign]
    assert env.run("pr") == 1
    assert "違う" in capsys.readouterr().err and env.pushes == [] and env.forge.writes() == []


def test_pr_stops_if_the_pr_head_never_catches_up_with_the_pushed_sha(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    orig = forge.request

    def request(method, path, body=None):
        status, data = orig(method, path, body)
        if method in ("GET", "POST") and path.startswith(f"{ROOT_PATH}/pulls") and isinstance(data, dict) and "head" in data:
            data = {**data, "head": {**data["head"], "sha": "d" * 40}}
        return status, data

    forge.request = request  # type: ignore[method-assign]
    assert env.run("pr") == 1
    assert "一致しない" in capsys.readouterr().err and forge.graphql_calls() == []


def test_emit_redacts_known_secrets_in_the_json_result(tmp_path, capsys):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    pipeline._emit(env.ctx, {"title": f"x {TOKEN} y", TOKEN: [f"a{TOKEN}"]})
    out = capsys.readouterr().out
    assert TOKEN not in out and "***" in out


def test_bundle_land_is_not_supported_for_strict(tmp_path, capsys):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    assert env.run("bundle", "land", "x") == 1
    assert "未対応" in capsys.readouterr().err


# --- doctor / status / cleanup（strict） -----------------------------------------------------------------------------------

def test_doctor_checks_app_token_repo_access_and_codeowners(tmp_path, capsys):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    assert env.run("doctor") == 0
    out = capsys.readouterr().out
    assert "Installation Token を発行できました" in out and "CODEOWNERS: .github/CODEOWNERS" in out and TOKEN not in out
    assert env.forge.writes() == [] and all(c[1] != "/user" for c in env.forge.calls)  # Installation Token は /user を呼べない
    assert env.run("doctor", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["codeowners"] == {"branch": "develop", "path": ".github/CODEOWNERS"} and data["app_profile"] == "dotfiles-ai"
    assert data["branch_prefix"] == "ai/" and data["problems"] == [] and "user" not in data


def test_doctor_reports_missing_codeowners_and_disabled_auto_merge(tmp_path, capsys):
    forge = FakeGitHub()
    forge.contents.clear()
    forge.allow_auto_merge = False
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("doctor") == 1
    out = capsys.readouterr().out
    assert "CODEOWNERS がありません" in out and "Auto-Merge が無効" in out


def test_doctor_reports_app_configuration_problems_without_leaking(tmp_path, capsys):
    repo = make_repo(tmp_path)
    env = StrictEnv(repo, FakeGitHub())
    real = make_auth(tmp_path / "home")  # app.json が無い
    env.ctx.auth = real
    assert env.run("doctor") == 1
    out = capsys.readouterr().out
    assert "問題:" in out and "見つかりません" in out


def test_status_shows_pr_checks_auto_merge_and_protected_paths(tmp_path, capsys):
    repo = make_repo(tmp_path, files={".github/workflows/ci.yml": "name: ci\n"})
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    forge.pr = forge.make_pr("ai/x", "develop")
    forge.pr["head"]["sha"] = head_sha(repo)
    forge.pr["auto_merge"] = {"merge_method": "squash"}
    forge.files = [{"filename": ".github/workflows/ci.yml"}, {"filename": "new.txt", "previous_filename": "secure/old.txt"}]
    assert env.run("status") == 0
    out = capsys.readouterr().out
    assert "#7 ai/x -> develop: open" in out and "Auto-Merge: 予約済み" in out and "run 1/1 件が成功" in out
    assert "保護パス 2 件" in out and ".github/workflows/ci.yml" in out and "secure/old.txt" in out
    assert forge.writes() == []


@pytest.mark.parametrize(("check", "decision", "budget", "auto_merge", "reason", "ci"), [
    ("success", "REVIEW_REQUIRED", 0, True, "AWAIT_APPROVAL", "green"),
    ("success", "APPROVED", 0, True, "READY_TO_MERGE", "green"),
    ("success", "APPROVED", 0, False, "READY_TO_MERGE", "green"),
    (None, "REVIEW_REQUIRED", 0, True, "CI_PENDING", "pending"),
    ("other-app", "REVIEW_REQUIRED", 0, True, "CI_PENDING", "pending"),
    ("cancelled", "REVIEW_REQUIRED", 2, True, "RUNNER_RETRY_LIMIT", "cancelled"),
    ("failure", "REVIEW_REQUIRED", 0, True, "CODE_FAILED", "failed"),
    ("success", "CHANGES_REQUESTED", 0, True, "REVIEW_CHANGES_REQUESTED", "green"),
])
def test_status_json_strict_verifies_required_checks_and_review(
    tmp_path, capsys, monkeypatch, check, decision, budget, auto_merge, reason, ci,
):
    repo = make_repo(tmp_path)
    sha = head_sha(repo)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    forge.pr = forge.make_pr("ai/x", "develop")
    forge.pr["head"]["sha"] = sha
    forge.pr["auto_merge"] = {"merge_method": "squash"} if auto_merge else None
    forge.rules[1]["parameters"]["required_status_checks"] = [{"context": "ci", "integration_id": 42}]
    forge.graphql = (200, {"data": {"repository": {"pullRequest": {
        "state": "OPEN", "headRefOid": sha, "baseRefName": "develop",
        "baseRefOid": forge.branch_shas["develop"],
        **observed_pr("CLEAN" if decision == "APPROVED" else "BLOCKED", decision=decision),
    }}}})
    underlying = forge.request

    def request(method, path, body=None):
        if path.startswith(f"{ROOT_PATH}/commits/{sha}/check-runs?"):
            assert method == "GET"
            rows = [{"id": 1, "name": "optional", "app": {"id": 42}, "head_sha": sha,
                     "status": "completed", "conclusion": "failure"}]
            if check is not None:
                rows.append({"id": 2, "name": "ci", "app": {"id": 99 if check == "other-app" else 42}, "head_sha": sha,
                             "status": "completed", "conclusion": "success" if check == "other-app" else check})
            return 200, {"check_runs": rows, "total_count": len(rows)}
        return underlying(method, path, body)

    monkeypatch.setattr(forge, "request", request)
    assert env.run("status", "--json", "--expect-sha", sha, "--reruns-used", str(budget)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["reason_code"] == reason and result["auto_merge_enabled"] is auto_merge
    if reason == "READY_TO_MERGE":
        assert (result["status"], result["next_actor"], result["next_action"]) == (
            ("auto-merge-scheduled", "server", "wait") if auto_merge else ("submitted", "agent", "submit")
        )
    assert result["approve_gate"] == {"pr_state": "open", "sha_match": True, "base_up_to_date": True,
                                      "required_ci": ci, "review_decision": decision, "expected_sha_source": "explicit",
                                      "awaiting_approval": decision == "REVIEW_REQUIRED", "ready": reason == "AWAIT_APPROVAL"}
    [query] = forge.writes()
    assert query[:2] == ("POST", "/graphql") and query[2]["query"].startswith("query(")


def _strict_status(tmp_path, capsys, monkeypatch, *, pr: dict[str, Any], files: dict[str, str] | None = None,
                   check: str | None = "success", rules_code_owner: bool = True, codeowners: str = CODEOWNERS_TEXT,
                   codeowners_errors: tuple[int, Any] = (200, {"errors": []})):
    """status --json を、必須チェックと GraphQL の PR 観測を差し替えた偽の GitHub で実行する。"""
    repo = make_repo(tmp_path, files=files, codeowners=codeowners)
    sha = head_sha(repo)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    forge.pr = forge.make_pr("ai/x", "develop")
    forge.pr["head"]["sha"] = sha
    forge.pr["auto_merge"] = {"merge_method": "squash"}
    forge.rules[0]["parameters"]["require_code_owner_review"] = rules_code_owner
    forge.rules[1]["parameters"]["required_status_checks"] = [{"context": "ci", "integration_id": 42}]
    reviews = pr.get("latestOpinionatedReviews", {"nodes": []})
    for node in reviews["nodes"]:
        node["commit"]["oid"] = node["commit"]["oid"] or sha
    forge.graphql = (200, {"data": {"repository": {"pullRequest": {
        "state": "OPEN", "headRefOid": sha, "baseRefName": "develop",
        "baseRefOid": forge.branch_shas["develop"], **pr,
    }}}})
    underlying = forge.request

    def request(method, path, body=None):
        if path == f"{ROOT_PATH}/codeowners/errors?ref={forge.branch_shas['develop']}":
            assert method == "GET"
            return codeowners_errors
        if path.startswith(f"{ROOT_PATH}/commits/{sha}/check-runs?"):
            assert method == "GET"
            rows = [] if check is None else [{"id": 2, "name": "ci", "app": {"id": 42}, "head_sha": sha,
                                              "status": "completed", "conclusion": check}]
            return 200, {"check_runs": rows, "total_count": len(rows)}
        return underlying(method, path, body)

    monkeypatch.setattr(forge, "request", request)
    code = env.run("status", "--json", "--expect-sha", sha)
    return code, json.loads(capsys.readouterr().out), forge


def observed_pr(merge_state: str = "BLOCKED", *reviews: tuple[str, ...], decision: str | None = None,
                draft: bool = False) -> dict[str, Any]:
    """reviews は (login, state[, 旧コミットの SHA])。SHA を省くと現 HEAD へのレビュー。"""
    return {"reviewDecision": decision, "isDraft": draft, "mergeStateStatus": merge_state, "latestOpinionatedReviews": {
        "pageInfo": {"hasNextPage": False},
        "nodes": [{"state": state, "author": {"login": login}, "commit": {"oid": old[0] if old else None}}
                  for login, state, *old in reviews]}}


def test_status_json_strict_requests_approval_when_the_zero_approval_rule_leaves_no_review_decision(
    tmp_path, capsys, monkeypatch,
):
    """実例 #229: 承認数 0 + Code Owner 必須の ruleset は reviewDecision を null にし、旧承認は新 HEAD で DISMISSED。"""
    code, result, _ = _strict_status(tmp_path, capsys, monkeypatch, files={"secure/a.txt": "x\n"},
                                     pr=observed_pr("BLOCKED", ("owner", "DISMISSED")))
    assert code == 0
    assert (result["status"], result["reason_code"], result["approve_gate"]["ready"]) == (
        "awaiting-approval", "AWAIT_APPROVAL", True), result


PROTECTED = {"secure/a.txt": "x\n"}
GENERAL = {"feature.txt": "x\n"}
AWAIT = ("awaiting-approval", "AWAIT_APPROVAL", True)
MERGE_READY = ("auto-merge-scheduled", "READY_TO_MERGE", False)
UNVERIFIED = None  # status は失敗し、承認もマージ可も案内しない
CHANGES = ("blocked", "REVIEW_CHANGES_REQUESTED", False)
OLD = "e" * 40


@pytest.mark.parametrize(("files", "pr", "options", "expected"), [
    pytest.param(PROTECTED, observed_pr("BLOCKED"), {}, AWAIT, id="初回提出で未承認"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", ("passerby", "APPROVED")), {}, AWAIT, id="持ち主でない人の承認"),
    pytest.param({**PROTECTED, ".github/CODEOWNERS": "# 保護なし\n"}, observed_pr("BLOCKED"), {}, AWAIT,
                 id="作業枝で CODEOWNERS を緩めても base で判定"),
    pytest.param(PROTECTED, observed_pr("CLEAN", ("Owner", "APPROVED")), {}, MERGE_READY, id="持ち主の承認が有効"),
    pytest.param(GENERAL, observed_pr("CLEAN"), {}, MERGE_READY, id="一般変更"),
    pytest.param(GENERAL, observed_pr("UNSTABLE"), {}, MERGE_READY, id="任意チェックだけ失敗"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", ("owner", "APPROVED")), {}, UNVERIFIED, id="承認済みなのに BLOCKED"),
    pytest.param(PROTECTED, observed_pr("CLEAN"), {}, UNVERIFIED, id="未承認なのに CLEAN"),
    pytest.param(GENERAL, observed_pr("BLOCKED"), {}, UNVERIFIED, id="一般変更が別の理由で BLOCKED"),
    pytest.param(PROTECTED, observed_pr("BLOCKED"), {"rules_code_owner": False}, UNVERIFIED, id="ルールが承認を求めない"),
    pytest.param(PROTECTED, observed_pr("UNKNOWN"), {}, UNVERIFIED, id="GitHub が計算中"),
    pytest.param(PROTECTED, observed_pr("DIRTY"), {}, UNVERIFIED, id="競合"),
    pytest.param(PROTECTED, observed_pr("BEHIND", decision="REVIEW_REQUIRED"), {}, UNVERIFIED, id="base 遅れ"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", draft=True), {}, UNVERIFIED, id="Draft"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", decision="APPROVED"), {}, UNVERIFIED, id="APPROVED なのに BLOCKED"),
    pytest.param(PROTECTED, observed_pr("UNKNOWN", decision="REVIEW_REQUIRED"), {}, UNVERIFIED, id="REVIEW_REQUIRED だが計算中"),
    pytest.param(PROTECTED, observed_pr("CLEAN", decision="REVIEW_REQUIRED"), {}, UNVERIFIED, id="REVIEW_REQUIRED だが CLEAN"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", ("owner", "CHANGES_REQUESTED")), {}, CHANGES,
                 id="判定が空でも変更要求があれば停止"),
    pytest.param(PROTECTED, observed_pr("CLEAN", ("owner", "APPROVED", OLD)), {}, UNVERIFIED, id="旧 HEAD の承認で CLEAN"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", ("owner", "APPROVED", OLD)), {}, UNVERIFIED, id="旧 HEAD の承認で BLOCKED"),
    pytest.param(PROTECTED, observed_pr("CLEAN", ("owner", "APPROVED", OLD), ("passerby", "APPROVED")),
                 {"codeowners": "/secure/ @owner @org/team\n"}, UNVERIFIED, id="team を含む持ち主で照合できない承認"),
    pytest.param(PROTECTED, {**observed_pr(), "baseRefName": "other"}, {}, UNVERIFIED, id="問い合わせ中に宛先が変更"),
    pytest.param(PROTECTED, {**observed_pr(), "latestOpinionatedReviews": {"pageInfo": {"hasNextPage": False}, "nodes": {}}},
                 {}, UNVERIFIED, id="レビュー一覧がリストでない"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", ("owner", "SOMETHING_NEW")), {}, UNVERIFIED, id="未知のレビュー状態"),
    pytest.param(PROTECTED, observed_pr("BLOCKED", (None, "APPROVED")), {}, UNVERIFIED, id="author の中が null"),
    pytest.param(PROTECTED, observed_pr("BLOCKED"), {"codeowners_errors": (200, {"errors": [{"kind": "Unknown owner"}]})},
                 UNVERIFIED, id="GitHub が CODEOWNERS の誤りを報告"),
    pytest.param(PROTECTED, observed_pr("BLOCKED"), {"codeowners_errors": (404, {"message": "Not Found"})},
                 UNVERIFIED, id="CODEOWNERS の検証を読めない"),
    pytest.param(PROTECTED, {"reviewDecision": None}, {}, UNVERIFIED, id="応答の項目欠落"),
    pytest.param(PROTECTED, {**observed_pr(), "latestOpinionatedReviews": {"pageInfo": {"hasNextPage": True}, "nodes": []}},
                 {}, UNVERIFIED, id="レビューが 1 ページに収まらない"),
    pytest.param(PROTECTED, {**observed_pr(), "headRefOid": "f" * 40}, {}, UNVERIFIED, id="問い合わせ中に head が移動"),
])
def test_status_json_strict_zero_approval_code_owner_rule(tmp_path, capsys, monkeypatch, files, pr, options, expected):
    code, result, forge = _strict_status(tmp_path, capsys, monkeypatch, files=files, pr=pr, **options)
    if expected is UNVERIFIED:
        assert (code, result["status"], result["reason_code"]) == (1, "error", "ERROR"), result
        assert "approve_gate" not in result
    else:
        assert code == 0, result
        assert (result["status"], result["reason_code"], result["approve_gate"]["ready"]) == expected, result
    assert [c[:2] for c in forge.writes()] == [("POST", "/graphql")]  # 問い合わせ 1 回だけで、書き込みはしない
    assert sum("/rules/branches/" in c[1] for c in forge.calls) == 1  # CI と承認の判定は同じルール応答


@pytest.mark.parametrize(("check", "reason"), [("failure", "CODE_FAILED"), (None, "CI_PENDING")])
def test_status_json_strict_reports_ci_before_approval(tmp_path, capsys, monkeypatch, check, reason):
    """CI が緑でない間は、Draft や計算中の mergeStateStatus があっても CI の状態を返す。"""
    code, result, _ = _strict_status(tmp_path, capsys, monkeypatch, files=PROTECTED, check=check,
                                     pr=observed_pr("UNKNOWN", draft=True))
    assert code == 0 and result["reason_code"] == reason and result["approve_gate"]["ready"] is False, result


@pytest.mark.parametrize(("check", "decision", "reason"), [
    ("failure", None, "CODE_FAILED"), ("success", "REVIEW_REQUIRED", "AWAIT_APPROVAL"),
])
def test_status_json_strict_ignores_the_review_list_when_it_is_not_evidence(
    tmp_path, capsys, monkeypatch, check, decision, reason,
):
    pr = {**observed_pr(decision=decision), "latestOpinionatedReviews": {"pageInfo": {"hasNextPage": True}, "nodes": []}}
    code, result, _ = _strict_status(tmp_path, capsys, monkeypatch, files=PROTECTED, check=check, pr=pr)
    assert code == 0 and result["reason_code"] == reason, result


@pytest.mark.parametrize("failure", ["graphql", "rules", "codeowners"])
def test_status_json_strict_stops_when_approval_evidence_is_unreadable(tmp_path, capsys, monkeypatch, failure):
    if failure == "graphql":
        pr, options = {**observed_pr(), "mergeStateStatus": None}, {}
    elif failure == "rules":
        pr, options = observed_pr(), {"rules_code_owner": None}
    else:
        pr, options = observed_pr(), {"codeowners": "!unsupported @owner\n"}
    code, result, _ = _strict_status(tmp_path, capsys, monkeypatch, files=PROTECTED, pr=pr, **options)
    assert (code, result["status"]) == (1, "error") and "approve_gate" not in result, result


def test_status_without_pr(tmp_path, capsys):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    assert env.run("status") == 0
    assert "PR なし" in capsys.readouterr().out


def test_cleanup_removes_a_merged_branch_only_when_the_pr_head_matches(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    forge.pr = forge.make_pr("ai/x", "develop")
    forge.pr.update(merged=True, state="closed", merged_at="2026-01-01T00:00:00Z")
    forge.pr["head"]["sha"] = "e" * 40  # 手元の先頭と違う（未 push のコミットがある）
    assert env.run("cleanup") == 0
    assert "残す: ai/x" in capsys.readouterr().out and git(repo, "rev-parse", "--verify", "ai/x")
    forge.pr["head"]["sha"] = head_sha(repo)
    assert env.run("cleanup") == 0
    out = capsys.readouterr().out
    assert "ブランチを削除: ai/x" in out and "'develop' を更新" in out
    assert subprocess.run(["git", "rev-parse", "--verify", "-q", "ai/x"], cwd=repo, capture_output=True).returncode != 0
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "develop"


# --- init --tier strict ----------------------------------------------------------------------------------------------------

def no_factory(*a, **k):
    raise AssertionError("init は strict で文脈（App のトークン発行）を作らない")


def init_args(*argv: str) -> argparse.Namespace:
    return cli.build_parser().parse_args(["init", *argv])


def test_init_strict_emit_only_generates_both_files_without_touching_git(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    before = git(repo, "rev-parse", "HEAD")
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only"], context_factory=no_factory) == 0
    cfg = tc.load_config(repo, ("github.com/owner/repo", "owner/repo"), env={}, home=tmp_path / "h")
    assert (cfg.tier, cfg.gate, cfg.auth_mode, cfg.app_profile, cfg.branch_prefix, cfg.auto_merge) == (
        "strict", "codeowners", "github-app", "dotfiles-ai", "ai/", True)
    assert cfg.base_branch is None and cfg.source == "repo"
    text = (repo / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    cls = tco.classify(tco.parse_codeowners(text), [".github/tachy.toml", ".github/CODEOWNERS", ".github/workflows/ci.yml", "README.md"])
    assert cls.protected == (".github/CODEOWNERS", ".github/tachy.toml", ".github/workflows/ci.yml") and "@owner" in text
    assert "*" not in [ln.split()[0] for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    assert git(repo, "rev-parse", "HEAD") == before and "?? .github/" in git(repo, "status", "--porcelain")
    assert "emit-only" in capsys.readouterr().out


def test_init_strict_options_flow_into_the_generated_files(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    argv = ["init", "--cwd", str(repo), "--tier", "strict", "--emit-only", "--app-profile", "my-bot", "--branch-prefix", "bot/",
            "--code-owner", "@org/team", "--branch", "develop"]
    assert cli.main(argv, context_factory=no_factory) == 0
    cfg = tc.load_config(repo, (), env={}, home=tmp_path / "h")
    assert (cfg.app_profile, cfg.branch_prefix, cfg.base_branch) == ("my-bot", "bot/", "develop")
    assert "@org/team" in (repo / ".github" / "CODEOWNERS").read_text(encoding="utf-8")


@pytest.mark.parametrize("extra", [["--code-owner=owner"], ["--code-owner=@a b"], ["--app-profile=../x"],
                                   ["--app-profile=A"], ["--branch-prefix=-x/"], ["--branch-prefix=a..b/"]])
def test_init_strict_rejects_bad_options_and_writes_nothing(tmp_path, extra):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only", *extra], context_factory=no_factory) == 1
    assert not (repo / ".github" / "tachy.toml").exists() and not (repo / ".github" / "CODEOWNERS").exists()


def test_init_strict_refuses_to_overwrite_and_is_all_or_nothing(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    run = lambda *x: cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only", *x], context_factory=no_factory)  # noqa: E731
    (repo / ".github" / "CODEOWNERS").mkdir(parents=True)  # 2 つ目の書き込み先が塞がっている
    assert run() == 1
    assert not (repo / ".github" / "tachy.toml").exists()  # 1 つ目も作らない
    (repo / ".github" / "CODEOWNERS").rmdir()
    assert run() == 0
    first = (repo / ".github" / "tachy.toml").read_text(encoding="utf-8")
    (repo / ".github" / "tachy.toml").write_text(first + "# 手元の編集\n", encoding="utf-8")
    assert run() == 1  # 既存の上書きは拒否
    assert "# 手元の編集" in (repo / ".github" / "tachy.toml").read_text(encoding="utf-8")
    assert run("--force") == 0
    assert (repo / ".github" / "tachy.toml").read_text(encoding="utf-8") == first


def test_init_strict_does_not_shadow_another_codeowners_candidate(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None, base_files={"CODEOWNERS": "/x @o\n"})
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only"], context_factory=no_factory) == 1
    assert not (repo / ".github" / "tachy.toml").exists()


def test_init_strict_refuses_symlinked_targets(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".github").mkdir()
    if not symlink_or_skip(repo / ".github" / "tachy.toml", outside / "t.toml"):
        return
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only"], context_factory=no_factory) == 1
    assert not (outside / "t.toml").exists() and not (repo / ".github" / "CODEOWNERS").exists()


def test_init_strict_without_origin_needs_an_explicit_code_owner(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None, remote=None)
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only"], context_factory=no_factory) == 1
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only", "--code-owner", "@me"], context_factory=no_factory) == 0


FULL_CODEOWNERS = "/.github/ @owner\n/CODEOWNERS @owner\n/docs/CODEOWNERS @owner\n"  # 全候補パスと tachy.toml に所有者がある


class FakeGh:
    """`gh api` の代役（状態を持つ）。呼び出し（コマンドと入力）を記録し、既存の Ruleset・リモートの CODEOWNERS を差し替えられる。"""

    def __init__(
        self, *, rulesets: list[dict[str, Any]] | None = None, fail_on: str | None = None, fail_text: str = "HTTP 500",
        remote_files: dict[str, str] | None = None, weaken: Any = None, codeowners_errors: Any = None,
        effective: Any = None,
    ) -> None:
        self.calls: list[tuple[list[str], Any]] = []
        self.rulesets = rulesets or []
        self.fail_on, self.fail_text = fail_on, fail_text
        self.remote_files = {".github/CODEOWNERS": FULL_CODEOWNERS} if remote_files is None else remote_files
        self.weaken = weaken  # 保存後の Ruleset を再取得時に弱める関数（保護が効かない状態の再現）
        self.stored: dict[int, dict[str, Any]] = {}
        self.codeowners_errors = [] if codeowners_errors is None else codeowners_errors  # GET codeowners/errors の errors
        self.effective = effective  # 実効ルール（None なら保存した Ruleset のルール）。関数なら (保存済みのルール) → 返すルール

    def ops(self) -> list[tuple[str, str]]:
        return [(c[c.index("-X") + 1], c[c.index("-X") + 2]) for c, _ in self.calls]

    def __call__(self, cmd: list[str], *, input: str | None = None) -> subprocess.CompletedProcess:
        body = json.loads(input) if input else None
        self.calls.append((cmd, body))
        method, path = cmd[cmd.index("-X") + 1], cmd[cmd.index("-X") + 2]
        if self.fail_on == method:
            return subprocess.CompletedProcess(cmd, 1, "", self.fail_text)
        if method == "GET" and "/codeowners/errors" in path:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"errors": self.codeowners_errors}), "")
        if method == "GET" and "/rules/branches/" in path:
            stored_rules = [r for rs in self.stored.values() for r in rs.get("rules", [])]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.effective(stored_rules) if self.effective else stored_rules), "")
        if method == "GET" and "/contents/" in path:
            rel = urllib.parse.unquote(path.split("/contents/", 1)[1].split("?", 1)[0])
            if rel not in self.remote_files:
                return subprocess.CompletedProcess(cmd, 1, "", "gh: Not Found (HTTP 404)")
            content = base64.b64encode(self.remote_files[rel].encode("utf-8")).decode("ascii")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"type": "file", "encoding": "base64", "content": content}), "")
        if method == "GET" and path.endswith("/rulesets"):
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.rulesets), "")
        if method == "GET" and "/rulesets/" in path:
            rid = int(path.rsplit("/", 1)[1])
            data = self.stored.get(rid, {})
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.weaken(data) if self.weaken else data), "")
        if method in ("POST", "PUT") and "/rulesets" in path:
            rid = int(path.rsplit("/", 1)[1]) if method == "PUT" else 99
            self.stored[rid] = {**(body or {}), "id": rid}
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": rid}), "")
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": 99}), "")


def apply(repo: Path, gh: FakeGh, *argv: str, typed: str = "owner/repo", tty: bool = True):
    prompts: list[str] = []

    def read_line(prompt: str) -> str:
        prompts.append(prompt)
        return typed

    args = init_args("--cwd", str(repo), "--tier", "strict", "--apply", *argv)
    try:
        rc = onboard.cmd_init(args, context_factory=no_factory, env={}, is_tty=lambda: tty, read_line=read_line, gh_run=gh)
    finally:
        apply.prompts = prompts  # type: ignore[attr-defined]
    return rc


def test_init_strict_apply_requires_a_tty_and_exits_2(tmp_path, capsys):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh()
    args = init_args("--cwd", str(repo), "--tier", "strict", "--apply", "--check", "ci-gate")
    assert onboard.cmd_init(args, context_factory=no_factory, env={}, is_tty=lambda: False, gh_run=gh) == 2
    assert "TTY" in capsys.readouterr().err
    assert gh.calls == [] and not (repo / ".github" / "tachy.toml").exists()
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--apply", "--check", "ci-gate"], context_factory=no_factory) == 2


def test_init_strict_apply_asks_for_the_repo_name_and_applies_the_ruleset(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh()
    assert apply(repo, gh, "--check", "ci-gate", "--check", "lint (x)") == 0
    assert "owner/repo" in apply.prompts[0] and "'develop'" in apply.prompts[0]  # type: ignore[attr-defined]  # 対象の枝も明示する
    # ① リモートの CODEOWNERS（errors API・本文）を確認 → ② Ruleset 適用 → ③ 再取得・実効ルールを検証 → ④ 最後に repo 設定
    assert gh.ops() == [
        ("GET", "repos/owner/repo/codeowners/errors?ref=develop"),
        ("GET", "repos/owner/repo/contents/.github/CODEOWNERS?ref=develop"), ("GET", "repos/owner/repo/rulesets"),
        ("POST", "repos/owner/repo/rulesets"), ("GET", "repos/owner/repo/rulesets/99"), ("GET", "repos/owner/repo/rules/branches/develop"),
        ("PATCH", "repos/owner/repo")]
    assert all(c[c.index("--hostname") + 1] == "github.com" for c, _ in gh.calls)  # ホスト固定
    ruleset, patch = gh.calls[3][1], gh.calls[6][1]
    assert patch["allow_squash_merge"] is True and patch["allow_merge_commit"] is False and patch["allow_rebase_merge"] is False
    assert patch["allow_auto_merge"] is True and patch["delete_branch_on_merge"] is True
    assert ruleset["name"] == "tachy-strict-develop" and ruleset["enforcement"] == "active" and ruleset["bypass_actors"] == []
    assert ruleset["conditions"]["ref_name"]["include"] == ["refs/heads/develop"]
    rules = {r["type"]: r.get("parameters") for r in ruleset["rules"]}
    assert set(rules) == {"deletion", "non_fast_forward", "pull_request", "required_status_checks"}
    pr = rules["pull_request"]
    assert pr["required_approving_review_count"] == 0 and pr["require_code_owner_review"] is True
    assert pr["dismiss_stale_reviews_on_push"] is True and pr["allowed_merge_methods"] == ["squash"]
    assert [c["context"] for c in rules["required_status_checks"]["required_status_checks"]] == ["ci-gate", "lint (x)"]
    # 不足ファイルはコミットされ、設定は検証を通る
    assert git(repo, "log", "-1", "--format=%s").startswith("chore(tachy): strict")
    assert git(repo, "status", "--porcelain") == ""
    assert tc.load_config(repo, (), env={}, home=tmp_path / "h").tier == "strict"


def test_init_strict_apply_updates_an_existing_ruleset_and_reuses_existing_files(tmp_path):
    repo = make_repo(tmp_path, branch=None, base_files={".github/tachy.toml": STRICT_BASE})
    gh = FakeGh(rulesets=[{"name": "other", "id": 1}, {"name": "tachy-strict-develop", "id": 42}])
    before = git(repo, "rev-parse", "HEAD")
    assert apply(repo, gh, "--check", "ci-gate") == 0
    assert ("PUT", "repos/owner/repo/rulesets/42") in gh.ops() and gh.ops()[-1] == ("PATCH", "repos/owner/repo")
    assert git(repo, "rev-parse", "HEAD") == before  # 既存の tachy.toml・CODEOWNERS はそのまま（コミットを足さない）


def test_init_strict_apply_refuses_when_the_confirmation_does_not_match(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh()
    for typed in ("", "owner/other", "OWNER/REPO", "owner"):
        with pytest.raises(FlowError, match="一致しない"):
            apply(repo, gh, "--check", "ci-gate", typed=typed)
    assert gh.calls == [] and not (repo / ".github" / "tachy.toml").exists()


def test_init_strict_apply_requires_checks_github_and_valid_names(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh()
    with pytest.raises(FlowError, match="必須チェック名"):
        apply(repo, gh)  # 必須チェックが無いと Auto-Merge が CI を待たない
    with pytest.raises(FlowError, match="不正"):
        apply(repo, gh, "--check", "bad;name")
    assert apply.prompts == [] and gh.calls == []  # type: ignore[attr-defined]
    gitea = make_repo(tmp_path / "g", branch=None, codeowners=None, remote="http://gitea.test/owner/repo.git")
    with pytest.raises(FlowError, match="GitHub"):
        apply(gitea, gh, "--check", "ci-gate")
    assert gh.calls == []


def test_init_strict_apply_reports_permission_errors_with_a_manual_hint(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(fail_on="POST", fail_text="gh: Resource not accessible (HTTP 403)")
    with pytest.raises(FlowError, match=r"403.*手動"):
        apply(repo, gh, "--check", "ci-gate")
    assert ("PATCH", "repos/owner/repo") not in gh.ops()  # Ruleset が張れなかったら repo 設定（Auto-Merge）は触れない
    gh2 = FakeGh(fail_on="PATCH", fail_text="HTTP 403 Forbidden")
    with pytest.raises(FlowError, match="repo 設定"):
        apply(repo, gh2, "--check", "ci-gate")


def test_strict_ruleset_payload_requires_checks():
    with pytest.raises(FlowError):
        onboard.strict_ruleset_payload("develop", [])


def test_init_strict_create_is_gitea_only(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    assert cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--create", "--apply"], context_factory=no_factory) == 1
    with pytest.raises(FlowError, match="Gitea 専用"):
        onboard.cmd_init(init_args("--cwd", str(repo), "--tier", "strict", "--create", "--apply"), context_factory=no_factory, env={},
                         is_tty=lambda: True)


# =====================================================================================================================
# 独立監査（BLOCK）への修正の回帰試験
# =====================================================================================================================

# --- P0: 認証つき push は、作業ツリー・共通のフックを動かさず、push 先ガードを直接実行する ---------------------------------

def test_authenticated_push_does_not_run_hooks_but_a_plain_push_does(tmp_path, isolated_env):
    """共通 pre-push フック（core.hooksPath）へ GIT_ASKPASS が渡ると Installation Token を盗めるので、認証つきの git は隔離する。"""
    from tachy.forge import push_branch

    repo = make_repo(tmp_path, branch="ai/x")
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "local", str(bare))
    marker = tmp_path / "hook-ran.txt"
    hook = isolated_env / "nohooks" / "pre-push"  # グローバルの core.hooksPath（共通フックの代役）
    hook.write_text(f"#!/bin/sh\nprintf '%s' \"${{GIT_ASKPASS:-none}}\" > '{marker.as_posix()}'\nexit 0\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    sha = head_sha(repo)
    target = Target("https://github.com", "owner", "repo", "local", str(repo), "github")

    push_branch(target, "ai/control", sha, dict(os.environ), [], run_git, lambda m: None)  # 対照: 隔離なしならフックが動く
    assert marker.exists(), "対照実験: フックが動く構成になっていない"
    marker.unlink()

    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    https_origin = Target("https://github.com", "owner", "repo", "origin", str(repo), "github")
    env, secrets = auth.git_env(None, https_origin)
    try:
        push_branch(target, "ai/y", sha, env, secrets, run_git, lambda m: None, guard=True)
        assert not marker.exists()  # フックは動かない（GIT_ASKPASS を呼ぶ機会がない）
        assert git(bare, "rev-parse", "refs/heads/ai/y") == sha  # push 自体は成功している
    finally:
        auth.close()


@pytest.mark.parametrize("url", [
    "https://github.com/owner/repo.git", "https://user" + ":pw@github.com/Owner/Repo", "git@github.com:owner/repo.git",
    "ssh://git@github.com/owner/repo", "http://127.0.0.1:3000/x/y.git", "http://localhost/x/y", "https://[::1]:3000/x/y",
    "/abs/path.git", "./rel.git", "../rel.git", "file:///x/y.git", "bare.git",
])
def test_pushguard_allows_owned_and_local_destinations(tmp_path, url):
    from tachy import pushguard

    repo = make_repo(tmp_path, branch=None)
    pushguard.check_push_url(url, run_git, str(repo))


@pytest.mark.parametrize("url", [
    "https://github.com/evil/repo.git", "https://github.com/ownerevil/repo", "https://gitlab.com/owner/repo",
    "https://github.com.evil.example/owner/repo", "git@github.com:evil/repo.git", "https://github.com/owner/../evil/repo",
    "https://github.com/owner/repo%2fx", "https://github.com/owner/r#x", "https://github.com/owner/r?x", "https://github.com/owner\\x",
])
def test_pushguard_rejects_destinations_outside_the_allow_list(tmp_path, url):
    from tachy import pushguard

    repo = make_repo(tmp_path, branch=None)
    with pytest.raises(FlowError, match=r"pushguard|保有する範囲|判定できない"):
        pushguard.check_push_url(url, run_git, str(repo))


@pytest.mark.parametrize("has_allowlist", [False, True])
@pytest.mark.parametrize(
    ("url", "owner_prefix", "repo_prefix"),
    [
        ("git@github.com:My-Org/My-Repo.git", "github.com/my-org/", "github.com/my-org/my-repo/"),
        ("https://" + "x-access-token" + ":" + "dummy" + "@" + "gitea.example.test:3000/my-org/my-repo.git/",
         "gitea.example.test:3000/my-org/", "gitea.example.test:3000/my-org/my-repo/"),
        ("https://github.com/my-org/", "github.com/my-org/", None),
        ("https://gitea.example.test:3000/", "gitea.example.test:3000/", None),
    ],
)
def test_pushguard_suggests_exact_prefixes(tmp_path, isolated_env, has_allowlist, url, owner_prefix, repo_prefix):
    from tachy import pushguard

    repo = make_repo(tmp_path)
    if not has_allowlist:
        git(repo, "config", "--global", "--unset-all", "pushguard.allow")
    with pytest.raises(FlowError) as exc:
        pushguard.check_push_url(url, run_git, str(repo))
    out = str(exc.value)
    assert ("保有する範囲（git config" if has_allowlist else "未設定") in out
    command = 'git config --file "$HOME/.config/git/config.local" --add pushguard.allow'
    assert f'{command} "{owner_prefix}"' in out
    assert f"[pushguard]\n    allow = {owner_prefix}\n" in out
    if repo_prefix:
        assert f'{command} "{repo_prefix}"' in out
    else:
        assert out.count(command) == 1
    assert "git config --show-scope --includes --get-all pushguard.allow" in out
    assert "x-access-token:dummy" not in out


@pytest.mark.parametrize("unsafe", ['"', "$", "`", "!", "\n", "\r", "\t", " ", "\x1b", ";", "%", "\\", "..", "#", "?"])
def test_pushguard_does_not_echo_unsafe_remote_url(unsafe):
    from tachy import pushguard

    with pytest.raises(FlowError, match="判定できない文字") as exc:
        pushguard.check_push_url(f"https://github.com/example-org/repo{unsafe}invalid-marker.git")
    assert "--add pushguard.allow" not in str(exc.value) and "invalid-marker" not in str(exc.value)


def test_pushguard_reads_only_global_and_system_config_and_rejects_an_empty_list(tmp_path, isolated_env):
    from tachy import pushguard

    repo = make_repo(tmp_path, branch=None)
    git(repo, "config", "--local", "pushguard.allow", "github.com/evil/")  # repo 側の設定で許可範囲を広げさせない
    with pytest.raises(FlowError, match="保有する範囲"):
        pushguard.check_push_url("https://github.com/evil/repo.git", run_git, str(repo))
    cfg = isolated_env / "gitconfig"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("[pushguard]\n\tallow = github.com/owner/\n", ""), encoding="utf-8")
    with pytest.raises(FlowError, match="未設定"):
        pushguard.check_push_url("https://github.com/owner/repo.git", run_git, str(repo))
    pushguard.check_push_url("/local/path.git", run_git, str(repo))  # ローカルは対象外
    pushguard.check_push_url(r"C:\repo.git", run_git, str(repo), windows=True)
    with pytest.raises(FlowError):
        pushguard.check_push_url(r"C:\repo.git", run_git, str(repo), windows=False)


def test_push_branch_guard_rejects_before_any_git_push_including_pushurls(tmp_path):
    from tachy.forge import push_branch

    repo = make_repo(tmp_path, branch=None)
    calls: list[list[str]] = []
    urls = ["https://github.com/owner/repo.git\nhttps://github.com/evil/repo.git\n"]

    def fake(args, *, cwd=None, env=None):
        calls.append(list(args))
        if args[:3] == ["remote", "get-url", "--push"]:
            return subprocess.CompletedProcess(args, 0, urls[0], "")
        if args[:1] == ["config"]:
            return run_git(args, cwd=cwd, env=env)
        return subprocess.CompletedProcess(args, 0, "", "")

    target = https_target(repo)
    with pytest.raises(FlowError, match="保有する範囲"):
        push_branch(target, "ai/x", "a" * 40, {}, [], fake, lambda m: None, guard=True)
    assert not any(c[:1] == ["push"] for c in calls)
    urls[0] = "https://github.com/owner/repo.git\n"
    push_branch(target, "ai/x", "a" * 40, {}, [], fake, lambda m: None, guard=True)
    assert any(c[:1] == ["push"] for c in calls)


def test_strict_pr_does_not_push_when_the_push_destination_is_not_allowed(tmp_path, isolated_env):
    cfg = isolated_env / "gitconfig"
    text = cfg.read_text(encoding="utf-8").replace("allow = github.com/owner/", "allow = github.com/someone-else/")
    cfg.write_text(text, encoding="utf-8")
    forge = FakeGitHub()
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr") == 1
    assert env.pushes == [] and forge.writes() == []


# --- P1: gitleaks を作業ツリーから隔離し、base の設定・除外へ固定する ------------------------------------------------------

FAKE_GITLEAKS = r"""
import json, os, re, subprocess, sys
argv = sys.argv[1:]
assert argv[0] == "git", argv
def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None
target = argv[-1]
log_opts = next(a for a in argv if a.startswith("--log-opts=")).split("=", 1)[1]
cfg, ign = opt("--config"), opt("--gitleaks-ignore-path")
cfg_text = open(cfg, encoding="utf-8").read() if cfg else ""
ign_lines = [ln.strip() for ln in open(ign, encoding="utf-8").read().splitlines() if ln.strip()] if ign and os.path.isfile(ign) else []
allow_paths = [ln.split("=", 1)[1].strip() for ln in cfg_text.splitlines() if ln.startswith("allow_path =")]
record = {"argv": argv, "cwd": os.getcwd(), "target": target, "cfg_text": cfg_text, "ignore": ign_lines,
          "gitleaks_env": sorted(k for k in os.environ if k.startswith("GITLEAKS_")),
          "is_bare": os.path.isdir(os.path.join(target, "objects")) and not os.path.exists(os.path.join(target, ".git"))}
with open(os.environ["FAKE_GITLEAKS_RECORD"], "w", encoding="utf-8") as f:
    json.dump(record, f)
log = subprocess.run(["git", "--git-dir", target, "log", "-p", "-U0", "--format=COMMIT %H", *log_opts.split()],
                     capture_output=True, text=True, encoding="utf-8").stdout
path, leaked = "", False
for line in log.splitlines():
    if line.startswith("+++ "):
        path = line[4:].removeprefix("b/")
    elif line.startswith("+") and re.search(r"LEAKMARK_[A-Z0-9]{8}", line):
        if "gitleaks:allow" in line and "--ignore-gitleaks-allow" not in argv:
            continue
        if path in ign_lines or path in allow_paths:
            continue
        leaked = True
sys.exit(1 if leaked else 0)
"""
LEAK = "LEAKMARK_ABCD1234"


class FakeGitleaks:
    """gitleaks の代役（Python）。隔離した走査用リポジトリを読み、設定・除外・行内除外の扱いを記録する。"""

    def __init__(self, tmp_path: Path) -> None:
        self.script = tmp_path / "fake_gitleaks.py"
        self.script.write_text(FAKE_GITLEAKS, encoding="utf-8")
        self.record_path = tmp_path / "gitleaks-record.json"
        self.cmd = [sys.executable, str(self.script)]

    def scan(self, repo: Path) -> tuple[str, str | None]:
        base = git(repo, "rev-parse", "develop")
        return tgate.default_secret_scanner(repo, base, head_sha(repo), base, False, gitleaks_cmd=self.cmd)

    def record(self) -> dict[str, Any]:
        return json.loads(self.record_path.read_text(encoding="utf-8"))


@pytest.fixture
def fake_gitleaks(tmp_path, monkeypatch):
    fake = FakeGitleaks(tmp_path)
    monkeypatch.setenv("FAKE_GITLEAKS_RECORD", str(fake.record_path))
    monkeypatch.setenv("GITLEAKS_CONFIG_TOML", "[extend]\nuseDefault = false\n")  # 環境変数の設定は渡らないこと
    return fake


@pytest.mark.parametrize("files", [
    {"leak.txt": f"{LEAK} # gitleaks:allow\n"},  # 行内の gitleaks:allow
    {"leak.txt": f"{LEAK}\n", ".gitleaksignore": "leak.txt\n"},  # 作業ブランチの .gitleaksignore
    {"leak.txt": f"{LEAK}\n", ".gitleaks.toml": "allow_path = leak.txt\n"},  # 作業ブランチの .gitleaks.toml
])
def test_gitleaks_cannot_be_silenced_from_the_working_branch(tmp_path, fake_gitleaks, files):
    repo = make_repo(tmp_path, files=files)
    state, _ = fake_gitleaks.scan(repo)
    assert state == "leak"
    rec = fake_gitleaks.record()
    assert "--ignore-gitleaks-allow" in rec["argv"]
    assert any(a.startswith("--log-opts=-m ") for a in rec["argv"])  # マージコミットの diff も走査する
    assert rec["ignore"] == []  # base に .gitleaksignore が無ければ空（作業ブランチのものは使わない）
    assert "allow_path" not in rec["cfg_text"]  # base に設定が無ければ既定ルールだけ


def test_gitleaks_uses_the_base_config_and_ignore_file_and_a_worktree_less_scan_dir(tmp_path, fake_gitleaks):
    repo = make_repo(tmp_path, files={"known.txt": f"{LEAK}\n", "cfg-ok.txt": f"{LEAK}\n"},
                     base_files={".gitleaksignore": "known.txt\n", ".gitleaks.toml": "allow_path = cfg-ok.txt\n"})
    assert fake_gitleaks.scan(repo)[0] == "clean"  # base の除外・設定は効く（正当な運用は妨げない）
    rec = fake_gitleaks.record()
    assert rec["ignore"] == ["known.txt"] and "allow_path = cfg-ok.txt" in rec["cfg_text"]
    assert rec["gitleaks_env"] == [] and rec["is_bare"] is True  # GITLEAKS_* は渡さない。走査先は作業ツリーを持たない
    target = Path(rec["target"])
    assert target.name == "scan.git" and not str(target).startswith(str(repo)) and Path(rec["cwd"]) != repo
    assert not target.exists()  # 走査後に一時ディレクトリは消える


def test_gitleaks_base_config_that_is_a_symlink_is_fail_closed(tmp_path, fake_gitleaks):
    repo = make_repo(tmp_path, files={"a.txt": "x\n"})
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input="x", check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()
    git(repo, "checkout", "-q", "develop")
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},.gitleaks.toml")
    git(repo, "commit", "-q", "-m", "chore: symlink cfg")
    git(repo, "checkout", "-q", "ai/x")
    git(repo, "merge", "-q", "--no-edit", "develop")
    state, detail = tgate.default_secret_scanner(repo, git(repo, "rev-parse", "develop"), head_sha(repo), git(repo, "rev-parse", "develop"),
                                                 False, gitleaks_cmd=fake_gitleaks.cmd)
    assert state == "scanner_error" and "通常のファイル" in (detail or "")


@pytest.mark.parametrize(("cmd", "expected"), [
    (["definitely-not-installed-gitleaks"], "scanner_error"),
    ([sys.executable, "-c", "raise SystemExit(2)"], "scanner_error"),
    ([sys.executable, "-c", "raise SystemExit(1)"], "leak"),
    ([sys.executable, "-c", "pass"], "clean"),
])
def test_gitleaks_exit_codes_map_to_states(tmp_path, cmd, expected):
    repo = make_repo(tmp_path)
    base = git(repo, "rev-parse", "develop")
    assert tgate.default_secret_scanner(repo, base, head_sha(repo), base, False, gitleaks_cmd=cmd)[0] == expected


def test_codeowners_gate_default_scanner_goes_through_the_isolated_scan_and_stops_red(tmp_path, fake_gitleaks):
    repo = make_repo(tmp_path, files={"leak.txt": f"{LEAK} # gitleaks:allow\n"})
    env = StrictEnv(repo, FakeGitHub())
    gate = tgate.CodeownersGate(branch_prefix="ai/", git=run_git, gitleaks_cmd=fake_gitleaks.cmd)
    result = gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and "GITLEAKS_FINDING" in result.reasons


# --- P1: サーバ側の実効保護（Ruleset の実効ルール）の確認 ------------------------------------------------------------------

GOOD_RULES = [
    {"type": "pull_request", "parameters": {"require_code_owner_review": True}},
    {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci"}]}},
]


@pytest.mark.parametrize(("rules", "needles"), [
    (GOOD_RULES, []),
    ([*GOOD_RULES, {"type": "non_fast_forward"}], []),
    ([], ["pull_request", "required_status_checks", "直 push"]),
    ([GOOD_RULES[1], {"type": "non_fast_forward"}], ["pull_request ルール（PR 必須）"]),
    ([{"type": "pull_request", "parameters": {"require_code_owner_review": False}}, GOOD_RULES[1]], ["require_code_owner_review"]),
    ([{"type": "pull_request", "parameters": {}}, GOOD_RULES[1]], ["require_code_owner_review"]),
    ([GOOD_RULES[0]], ["required_status_checks"]),
    ([GOOD_RULES[0], {"type": "required_status_checks", "parameters": {"required_status_checks": []}}], ["required_status_checks"]),
    ([GOOD_RULES[0], {"type": "required_status_checks"}], ["required_status_checks"]),
    # 複数の Ruleset が重なるときは、どれか 1 つが Code Owner 承認を求めていれば効く
    ([{"type": "pull_request", "parameters": {"require_code_owner_review": False}}, *GOOD_RULES], []),
])
def test_protection_problems(rules, needles):
    from tachy.forge import protection_problems

    problems = protection_problems(rules)
    assert all(any(n in p for p in problems) for n in needles)
    assert bool(problems) is bool(needles)


@pytest.mark.parametrize(("status", "data"), [(403, {"message": "x"}), (404, {"message": "x"}), (200, {"not": "a list"}), (200, [1, 2])])
def test_effective_rules_fail_closed_on_http_errors_and_odd_shapes(status, data):
    class Api:
        def request(self, method, path, body=None):
            return status, data

    with pytest.raises(FlowError, match="実効ルール"):
        ForgeClient("github", Api(), "owner", "repo").effective_branch_rules("develop")


def test_effective_rules_url_encodes_the_branch():
    seen: list[str] = []

    class Api:
        def request(self, method, path, body=None):
            seen.append(path)
            return 200, []

    assert ForgeClient("github", Api(), "owner", "repo").effective_branch_rules("release/1.0") == []
    assert seen == ["/repos/owner/repo/rules/branches/release%2F1.0"]


@pytest.mark.parametrize("break_rules", [
    lambda f: setattr(f, "rules", []),
    lambda f: setattr(f, "rules", [GOOD_RULES[1]]),  # Code Owner 承認なし
    lambda f: setattr(f, "rules", [GOOD_RULES[0]]),  # 必須チェックなし
    lambda f: setattr(f, "rules_status", 403),  # 取得失敗
    lambda f: setattr(f, "rules_status", 404),
])
def test_strict_pr_does_not_reserve_auto_merge_without_effective_server_protection(tmp_path, capsys, break_rules):
    forge = FakeGitHub()
    break_rules(forge)
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr") == 1
    result = json.loads(capsys.readouterr().out)
    assert result["auto_merge_enabled"] is False and ("保護" in result["auto_merge_error"] or "実効ルール" in result["auto_merge_error"])
    assert forge.graphql_calls() == []  # 予約（GraphQL）は一切呼ばれない


def test_strict_pr_reserves_auto_merge_when_the_server_protection_is_effective(tmp_path, capsys):
    forge = FakeGitHub()
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr") == 0
    assert json.loads(capsys.readouterr().out)["auto_merge_enabled"] is True and len(forge.graphql_calls()) == 1


def test_doctor_reports_the_server_side_protection(tmp_path, capsys):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    assert env.run("doctor", "--json") == 0
    protection = json.loads(capsys.readouterr().out)["protection"]
    assert {k: protection[k] for k in ("branch", "state", "problems")} == {"branch": "develop", "state": "ok", "problems": []}
    assert "init --apply" in protection["scope"]  # Ruleset の定義（バイパス無し）は admin の init が担保する旨を明記
    forge = FakeGitHub()
    forge.rules = [GOOD_RULES[1]]
    env = StrictEnv(make_repo(tmp_path / "b"), forge)
    assert env.run("doctor") == 1
    out = capsys.readouterr().out
    assert "保護: develop = 不十分" in out and "pull_request ルール" in out
    forge.rules_status = 403
    assert env.run("doctor") == 1
    assert "確認できません" in capsys.readouterr().out


# --- P1: 検問・push・Auto-Merge 予約の SHA を一致させる --------------------------------------------------------------------

def test_gate_uses_the_explicit_base_sha_and_not_the_mutable_tracking_ref(tmp_path):
    repo = make_repo(tmp_path, files={"feature.txt": "x\n"})
    env = StrictEnv(repo, FakeGitHub())
    base = git(repo, "rev-parse", "develop")
    ctx = dataclasses.replace(gate_ctx(env), base_sha=base)
    git(repo, "update-ref", "refs/remotes/origin/develop", head_sha(repo))  # 追跡 ref が検問の途中で動いても…
    result = env.gate.pre_open(ctx)
    assert result.green and result.changed_count == 1  # …明示の base_sha で差分を取る（追跡 ref を読み直すと差分が空になる）
    with pytest.raises(FlowError, match="差分が空"):
        env.gate.pre_open(dataclasses.replace(ctx, base_sha=""))
    with pytest.raises(FlowError):
        env.gate.pre_open(dataclasses.replace(ctx, base_sha="1" * 40))  # 存在しない SHA は止める


def test_strict_pr_does_not_reserve_when_the_pr_head_moves_before_the_reservation(tmp_path, capsys):
    forge = FakeGitHub()
    forge.move_head_at_get = 2  # 作成直後の確認では一致し、予約直前の取り直しで別のコミットへ動く
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr") == 1
    result = json.loads(capsys.readouterr().out)
    assert "head" in result["auto_merge_error"] and result["auto_merge_enabled"] is False and forge.graphql_calls() == []


def test_strict_pr_does_not_reserve_when_the_pr_base_sha_differs_from_the_checked_base(tmp_path, capsys):
    forge = FakeGitHub()
    forge.base_sha_override = "f" * 40
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr") == 1
    assert "base" in json.loads(capsys.readouterr().out)["auto_merge_error"] and forge.graphql_calls() == []


@pytest.mark.parametrize("mode", ["omit", "empty", "non-string"])
def test_strict_pr_never_reserves_when_the_pr_response_has_no_usable_base_sha(tmp_path, capsys, mode):
    forge = FakeGitHub()
    if mode == "omit":
        forge.omit_base_sha = True
    else:
        forge.base_sha_override = "" if mode == "empty" else 12345
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr") == 1
    assert forge.graphql_calls() == []  # base.sha を照合できない PR は予約しない（fail-closed）
    assert "base.sha" in capsys.readouterr().err + ""


def test_strict_pr_stops_if_the_local_branch_moves_after_the_gate(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    real = env.gate.pre_open

    def move_after_gate(ctx):
        result = real(ctx)
        git(repo, "update-ref", "refs/heads/ai/x", git(repo, "rev-parse", "develop"))  # 検問のあとに枝が動く
        return result

    env.gate.pre_open = move_after_gate  # type: ignore[method-assign]
    assert env.run("pr") == 1
    assert env.pushes == [] and forge.writes() == []


# --- P1: 信頼済み base と照合する前に、作業ブランチ指定の App で署名・トークン発行をしない ----------

def test_weakening_forbids_downgrading_auth_mode():
    weak = make_config(tier="strict", auth_mode="user")  # 不変条件を通らない組み合わせでも、判定は独立して効く
    assert any("auth_mode が github-app から user" in p for p in weaken(STRICT_BASE, weak))
    assert not any("auth_mode" in p for p in weaken(STRICT_BASE, make_config()))


def test_trust_is_established_from_the_base_config_before_any_signing_or_api_call(tmp_path):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    forge = FakeGitHub()
    env = StrictEnv(repo, forge, auth_cls=GuardedAuth)
    assert env.run("pr", "--dry-run") == 0
    events = env.auth.events
    assert not any(e.startswith("VIOLATION") for e in events)
    assert events[0] == "trust" and "git_env" in events[1:]
    fetch_envs = [e for a, e in env.git_calls if a[:1] == ["fetch"]]
    assert fetch_envs[0] is not None and "GIT_ASKPASS" not in fetch_envs[0]  # 最初の fetch は tachy の認証なし
    assert fetch_envs[-1] == {"GIT_ASKPASS": "askpass-for-test"}  # 信頼確立後の fetch は App 名義
    assert forge.writes() == []


@pytest.mark.parametrize("over", [
    {"app_profile": "attacker"},  # 作業ブランチが別の App プロファイル（別の秘密鍵）を指す
    {"app_profile": None},
    {"tier": "strict", "auth_mode": "user"},  # 認証主体の格下げ
    {"branch_prefix": "x/"},
])
@pytest.mark.parametrize("command", [["pr"], ["pr", "--dry-run"], ["status"], ["cleanup"], ["doctor"]])
def test_a_tampered_working_tree_config_never_reaches_signing_or_token_minting(tmp_path, capsys, command, over):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    forge = FakeGitHub()
    env = StrictEnv(repo, forge, auth_cls=GuardedAuth, **over)
    assert env.run(*command) == 1
    assert env.auth.trusted is False and env.auth.events == []  # trust() も git_env も API も呼ばれていない
    assert forge.calls == [] and env.pushes == []
    captured = capsys.readouterr()
    assert "弱くなっている" in captured.err + captured.out


def test_real_github_app_auth_does_not_sign_until_trusted(tmp_path):
    signed: list[bytes] = []

    def counting_signer(data: bytes, pem: Path) -> bytes:
        signed.append(data)
        return b"SIG"

    home = tmp_path / "home2"
    write_app(home)
    auth = tauth.GitHubAppAuth(home=home, api_base="http://127.0.0.1:1", signer=counting_signer, clock=lambda: 1_700_000_000,
                               app_profile="dotfiles-ai", trusted=False, repository="repo")
    api = auth.make_api("github", "https://github.com")
    assert isinstance(api, tauth.DeferredAppApi) and auth.trusted is False
    target = https_target(make_repo(tmp_path, branch=None))
    for call in (lambda: auth.mint_token(), lambda: api.request("GET", "/x"), lambda: api.call("GET", "/x"), lambda: api.token,
                 lambda: auth.git_env(None, target)):
        with pytest.raises(FlowError, match="信頼済みの base"):
            call()
    assert signed == [] and auth.known_secrets == []
    auth.trust()
    assert auth.trusted is True


def test_make_auth_trusts_local_layer_settings_but_defers_repo_layer_settings():
    assert tauth.make_auth(make_config(source="repo")).trusted is False
    assert tauth.make_auth(make_config(source="local")).trusted is True
    assert tauth.make_auth(make_config(source="default")).trusted is True


# --- P1: cleanup は宛先・ポリシーを照合し、保護枝と接頭辞外の枝を消さない --------------------------------------------------

def destructive_calls(env: StrictEnv) -> list[list[str]]:
    """認証つき pull・ブランチ切替・ブランチ削除・worktree 操作（cleanup の書き込み側）。"""
    out = []
    for args, _ in env.git_calls:
        if args[:1] in (["pull"], ["switch"], ["worktree"]) or (args[:1] == ["branch"] and "-D" in args):
            out.append(args)
    return out


def merged_pr(forge: FakeGitHub, repo: Path) -> None:
    forge.pr = forge.make_pr("ai/x", "develop")
    forge.pr.update(merged=True, state="closed", merged_at="2026-01-01T00:00:00Z")
    forge.pr["head"]["sha"] = head_sha(repo)


def test_strict_cleanup_refuses_when_the_remote_points_to_another_repo(tmp_path, capsys):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    merged_pr(forge, repo)
    git(repo, "remote", "set-url", "origin", "https://github.com/owner/other.git")
    env = StrictEnv(repo, forge)
    assert env.run("cleanup") == 1
    assert "違う" in capsys.readouterr().err and destructive_calls(env) == []
    assert git(repo, "rev-parse", "--verify", "ai/x")


def test_strict_cleanup_refuses_a_config_weaker_than_the_base_policy(tmp_path, capsys):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    forge = FakeGitHub()
    merged_pr(forge, repo)
    env = StrictEnv(repo, forge, branch_prefix="bot/")
    assert env.run("cleanup") == 1
    assert "branch_prefix" in capsys.readouterr().err and destructive_calls(env) == []


def test_strict_cleanup_refuses_when_the_base_cannot_be_fetched(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    merged_pr(forge, repo)
    env = StrictEnv(repo, forge)
    env.fetch_fails = True
    assert env.run("cleanup") == 1 and destructive_calls(env) == []


def test_cleanup_never_deletes_protected_branches_or_branches_outside_the_prefix(tmp_path, capsys):
    repo = make_repo(tmp_path)
    for name in ("main", "master", "other/done", "release"):
        git(repo, "branch", name)  # いずれも PR の head と同じ先頭（偽の forge はどの枝にも「マージ済み」を返す）
    forge = FakeGitHub()
    merged_pr(forge, repo)
    env = StrictEnv(repo, forge)
    assert env.run("cleanup") == 0
    out = capsys.readouterr().out
    assert "ブランチを削除: ai/x" in out
    for name in ("main", "master", "other/done", "release", "develop"):
        assert git(repo, "rev-parse", "--verify", name)
        assert f"削除: {name}" not in out


def test_cleanup_without_a_prefix_still_keeps_protected_branches(tmp_path):
    repo = make_repo(tmp_path)
    git(repo, "branch", "main")
    forge = FakeGitHub()
    merged_pr(forge, repo)
    env = StrictEnv(repo, forge, branch_prefix=None)
    assert env.run("cleanup") == 0
    assert git(repo, "rev-parse", "--verify", "main")
    assert subprocess.run(["git", "rev-parse", "--verify", "-q", "ai/x"], cwd=repo, capture_output=True).returncode != 0


# --- P1: init --tier strict --apply の事前検証と適用順 ---------------------------------------------------------------------

@pytest.mark.parametrize("remote_files", [
    {},  # リモートの対象枝に CODEOWNERS が無い
    {".github/CODEOWNERS": "# 所有者なし\n/x\n"},  # 所有者を持つ規則が無い
    {".github/CODEOWNERS": "!/x @o\n"},  # GitHub が解釈しない構文
])
def test_init_strict_apply_stops_without_any_change_when_the_remote_lacks_valid_codeowners(tmp_path, remote_files):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(remote_files=remote_files)
    before = git(repo, "rev-parse", "HEAD")
    with pytest.raises(FlowError, match=r"CODEOWNERS|所有者|構文"):
        apply(repo, gh, "--check", "ci-gate")
    # 読み取りだけ。repo 設定にも Ruleset にも触れない
    assert gh.ops() and all(m == "GET" and ("/contents/" in p or "/codeowners/errors" in p) for m, p in gh.ops())
    assert not (repo / ".github" / "tachy.toml").exists() and not (repo / ".github" / "CODEOWNERS").exists()
    assert git(repo, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("files", [
    {"docs/CODEOWNERS": "* @owner\n"}, {"CODEOWNERS": "* @owner\n"}, {"CODEOWNERS": "* @owner\n", "docs/CODEOWNERS": "* @owner\n"},
])
def test_init_strict_apply_requires_the_github_codeowners_even_if_other_locations_exist(tmp_path, files):
    """ルートや docs/ だけの CODEOWNERS は、先に .github/CODEOWNERS を足されると無効になる（乗っ取り余地）ので拒否する。"""
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(remote_files=files)
    with pytest.raises(FlowError, match=r"\.github/CODEOWNERS がありません"):
        apply(repo, gh, "--check", "ci-gate")
    assert all(m == "GET" for m, _ in gh.ops())


def test_init_strict_apply_url_encodes_the_branch_for_the_remote_check(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh()
    assert apply(repo, gh, "--check", "ci-gate", "--branch", "release/1.0") == 0
    assert next(p for _, p in gh.ops() if "/contents/" in p).endswith("?ref=release%2F1.0")


def test_init_strict_apply_reports_remote_codeowners_read_errors(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    with pytest.raises(FlowError, match="失敗しました"):
        apply(repo, FakeGh(fail_on="GET", fail_text="HTTP 500"), "--check", "ci-gate")


@pytest.mark.parametrize(("weaken_fn", "needle"), [
    (lambda d: {**d, "rules": [r for r in d["rules"] if r["type"] != "pull_request"]}, "require_code_owner_review"),
    (lambda d: {**d, "rules": [r for r in d["rules"] if r["type"] != "required_status_checks"]}, "required_status_checks"),
    (lambda d: {**d, "enforcement": "disabled"}, "enforcement"),
    (lambda d: {**d, "conditions": {"ref_name": {"include": ["refs/heads/other"], "exclude": []}}}, "対象枝"),
    (lambda d: "not-a-dict", "想定外"),
])
def test_init_strict_apply_does_not_enable_auto_merge_unless_the_refetched_ruleset_is_effective(tmp_path, weaken_fn, needle):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(weaken=weaken_fn)
    with pytest.raises(FlowError, match=needle):
        apply(repo, gh, "--check", "ci-gate")
    assert ("POST", "repos/owner/repo/rulesets") in gh.ops() and ("GET", "repos/owner/repo/rulesets/99") in gh.ops()
    assert ("PATCH", "repos/owner/repo") not in gh.ops()  # repo 設定（allow_auto_merge）は最後。検証に失敗したら触れない


def test_init_strict_apply_stops_after_the_ruleset_when_its_id_is_unknown(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)

    class NoId(FakeGh):
        def __call__(self, cmd, *, input=None):
            res = super().__call__(cmd, input=input)
            if cmd[cmd.index("-X") + 1] == "POST":
                return subprocess.CompletedProcess(cmd, 0, "{}", "")
            return res

    gh = NoId()
    with pytest.raises(FlowError, match="ID"):
        apply(repo, gh, "--check", "ci-gate")
    assert ("PATCH", "repos/owner/repo") not in gh.ops()


# --- P2: CODEOWNERS の構文（GitHub 公式の例） ------------------------------------------------------------------------------

GITHUB_DOCS_EXAMPLE = """\
# In this example, @octocat owns any file in the `/apps`
# directory in the root of your repository except for the `/apps/github`
# subdirectory, as its owners are left empty.
*       @global-owner1 @global-owner2
*.js    @js-owner
*.go docs@example.com
*.txt @octo-org/octocats
/build/logs/ @doctocat
docs/*  docs@example.com
/docs/ @doctocat
/apps/ @octocat
/apps/github
"""


@pytest.mark.parametrize(("path", "protected"), [
    ("README.md", True),  # `*` はすべてのファイル
    ("any/deep/file.js", True),
    ("build/logs/a.log", True),
    ("build/logs/sub/b.log", True),  # `/build/logs/` は再帰
    ("docs/getting-started.md", True),  # 後ろの `/docs/ @doctocat` も一致する
    ("apps/a.txt", True),
    ("apps/github/b.txt", False),  # オーナーの無い行が後勝ち
])
def test_codeowners_github_documentation_examples(path, protected):
    rules = tco.parse_codeowners(GITHUB_DOCS_EXAMPLE)
    assert (path in tco.classify(rules, [path]).protected) is protected


@pytest.mark.parametrize(("pattern", "path", "protected"), [
    ("docs/* @o", "docs/a.md", True),
    ("docs/* @o", "docs/build-app/troubleshooting.md", False),  # 単一の `*` は `/` を跨がない（公式の例）
    ("docs/* @o", "x/docs/a.md", False),  # 中間にスラッシュがあるので根から
    ("/docs/* @o", "docs/sub/a.md", False),
    ("docs/** @o", "docs/a.md", True),
    ("docs/** @o", "docs/build-app/troubleshooting.md", True),  # `**` は再帰
    ("docs/** @o", "docs", False),
    ("docs/ @o", "docs/build-app/troubleshooting.md", True),  # ディレクトリは再帰
    ("/docs/ @o", "docs/build-app/troubleshooting.md", True),
    ("/docs/ @o", "x/docs/a.md", False),
    ("/apps/github @o", "apps/github/x.md", True),  # ファイル名・ディレクトリ名の指定は配下にも及ぶ
    ("/scripts/*.py @o", "scripts/a.py", True),
    ("/scripts/*.py @o", "scripts/sub/a.py", False),
    ("/a/*/c @o", "a/b/c", True),
    ("/a/*/c @o", "a/b/x/c", False),
    ("*.py @o", "deep/er/x.py", True),
    ("/f?o.txt @o", "foo.txt", True),
    ("/f?o.txt @o", "foo.txt/x", False),
])
def test_codeowners_star_does_not_cross_slashes_and_double_star_is_recursive(pattern, path, protected):
    assert (path in tco.classify(tco.parse_codeowners(pattern), [path]).protected) is protected


@pytest.mark.parametrize("line", ["\\#hash @o", "\\# @o", "!x @o", "/f[ab].txt @o", "/x\\ y @o"])
def test_codeowners_syntax_github_does_not_support_is_fail_closed(line):
    with pytest.raises(FlowError, match="構文"):
        tco.parse_codeowners(line)


def test_codeowners_hash_is_a_comment_only_at_line_start_or_after_whitespace():
    assert tco.parse_codeowners("# コメント\n   # インデントしたコメント\n") == []
    rules = tco.parse_codeowners("/a @o # 行末のコメント\n")
    assert rules[0].owners == ("@o",)
    assert tco.has_owner_rule("/a @o\n") and not tco.has_owner_rule("/a\n# c\n") and not tco.has_owner_rule("")


# --- P2: GIT_ASKPASS の削除の再試行と Windows 非 ASCII パス ----------------------------------------------------------------

def test_close_keeps_undeleted_directories_for_a_retry_and_removes_the_token_first(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    auth.git_env(None, https_target(repo))
    tmp = auth._pending[0]
    real_rmtree = shutil.rmtree
    attempts: list[Path] = []

    def failing_rmtree(path, *a, **k):
        attempts.append(Path(path))
        raise PermissionError("locked")

    monkeypatch.setattr(shutil, "rmtree", failing_rmtree)
    auth.close()
    assert auth._pending == [tmp] and tmp.exists()  # 削除に失敗したパスは追跡を残す
    assert not (tmp / "token").exists()  # ディレクトリを消せなくてもトークンのファイルは先に消している
    monkeypatch.setattr(shutil, "rmtree", real_rmtree)
    auth.close()  # atexit でも同じ close が呼ばれ、再試行される
    assert auth._pending == [] and not tmp.exists() and len(attempts) == 1


def test_close_drops_paths_that_are_already_gone_and_registers_atexit_once(tmp_path, monkeypatch):
    registered: list[Any] = []
    monkeypatch.setattr(tauth.atexit, "register", lambda fn, *a: registered.append(fn))
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    env, _ = auth.git_env(None, https_target(repo))
    shutil.rmtree(Path(env["GIT_ASKPASS"]).parent)  # 外から消された
    auth.close()
    assert auth._pending == []
    auth.git_env(None, https_target(repo))
    auth.close()
    assert len(registered) == 1 and registered[0] == auth.close


def test_windows_askpass_is_an_ascii_cmd_that_delegates_to_python_for_non_ascii_paths(tmp_path):
    parent = tmp_path / "一時ディレクトリ ü"
    parent.mkdir()
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home", windows=True, tmp_root=parent)
    auth._token = TOKEN
    env, _ = auth.git_env(None, https_target(repo))
    try:
        cmd = Path(env["GIT_ASKPASS"])
        assert cmd.name == "askpass.cmd" and "一時ディレクトリ" in str(cmd.parent)
        raw = cmd.read_bytes()
        raw.decode("ascii")  # .cmd 本文は ASCII のみ（バッチは OEM コードページで読まれる）
        assert b"%TACHY_ASKPASS_PYTHON%" in raw and b"%TACHY_ASKPASS_SCRIPT%" in raw and b"\r\n" in raw
        assert TOKEN.encode() not in raw and TOKEN not in "".join(env.values())
        assert env["TACHY_ASKPASS_PYTHON"] == sys.executable and Path(env["TACHY_ASKPASS_SCRIPT"]).parent == cmd.parent
        user = subprocess.run([sys.executable, env["TACHY_ASKPASS_SCRIPT"], "Username for 'https://github.com': "],
                              capture_output=True, text=True, encoding="utf-8", check=True)
        pw = subprocess.run([sys.executable, env["TACHY_ASKPASS_SCRIPT"], "Password for 'https://x-access-token@github.com': "],
                            capture_output=True, text=True, encoding="utf-8", check=True)
        assert user.stdout.strip() == "x-access-token" and pw.stdout.strip() == TOKEN  # 非 ASCII のパスでも読める
        assert (cmd.parent / "hooks").is_dir()
    finally:
        auth.close()
    assert not cmd.parent.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX の sh 用。Windows の .cmd は別の検査で確認する")
def test_posix_askpass_works_from_a_non_ascii_directory(tmp_path):
    parent = tmp_path / "一時 ü"
    parent.mkdir()
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home", tmp_root=parent)
    auth._token = TOKEN
    env, _ = auth.git_env(None, https_target(repo))
    try:
        out = subprocess.run([env["GIT_ASKPASS"], "Password for 'https://x-access-token@github.com': "], capture_output=True,
                             text=True, encoding="utf-8", check=True)
        assert out.stdout.strip() == TOKEN
    finally:
        auth.close()


# --- P2: init --emit-only --force の 2 ファイルの一括ロールバック ----------------------------------------------------------

def emit_strict(repo: Path, *extra: str) -> int:
    return cli.main(["init", "--cwd", str(repo), "--tier", "strict", "--emit-only", *extra], context_factory=no_factory)


def fail_on_nth_write(monkeypatch, nth: int) -> None:
    real = onboard.atomic_write_text
    calls = {"n": 0}

    def flaky(path, text, *, base=None):
        calls["n"] += 1
        if calls["n"] == nth:
            raise OSError("disk full")
        real(path, text, base=base)

    monkeypatch.setattr(onboard, "atomic_write_text", flaky)


def test_emit_force_restores_the_first_file_when_the_second_write_fails(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    assert emit_strict(repo) == 0
    tachy_toml, codeowners = repo / ".github" / "tachy.toml", repo / ".github" / "CODEOWNERS"
    tachy_toml.write_bytes(tachy_toml.read_bytes() + "# 手元の編集（日本語）\n".encode())
    codeowners.write_bytes("# 手元の CODEOWNERS\n/mine @me\n".encode())
    before = (tachy_toml.read_bytes(), codeowners.read_bytes())
    real = onboard.atomic_write_text
    fail_on_nth_write(monkeypatch, 2)
    with pytest.raises(OSError, match="disk full"):
        emit_strict(repo, "--force")
    assert (tachy_toml.read_bytes(), codeowners.read_bytes()) == before  # 1 つ目も元のバイト列へ戻る
    monkeypatch.setattr(onboard, "atomic_write_text", real)
    assert emit_strict(repo, "--force") == 0 and tachy_toml.read_bytes() != before[0]


def test_emit_force_removes_the_first_file_when_both_were_new_and_the_second_write_fails(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    fail_on_nth_write(monkeypatch, 2)
    with pytest.raises(OSError, match="disk full"):
        emit_strict(repo, "--force")
    assert not (repo / ".github" / "tachy.toml").exists() and not (repo / ".github" / "CODEOWNERS").exists()


def test_emit_force_restores_when_the_first_write_itself_fails(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    assert emit_strict(repo) == 0
    tachy_toml = repo / ".github" / "tachy.toml"
    before = tachy_toml.read_bytes()
    fail_on_nth_write(monkeypatch, 1)
    with pytest.raises(OSError, match="disk full"):
        emit_strict(repo, "--force")
    assert tachy_toml.read_bytes() == before


# =====================================================================================================================
# 2 回目の独立監査（BLOCK）への修正の回帰試験
# =====================================================================================================================

# --- P0: GIT_ASKPASS は許可したホストの https 以外にトークンを出さない・サブモジュールへ再帰しない・トークンは対象 repo 1 件に限定 ---

def run_askpass(env: dict[str, str], prompt: str) -> subprocess.CompletedProcess:
    """askpass の本体（askpass.py）を直接実行する。シェル・.cmd のラッパーは引数を素通しするだけ。"""
    return subprocess.run([sys.executable, env["TACHY_ASKPASS_SCRIPT"], prompt], capture_output=True, text=True, encoding="utf-8",
                          check=False)


@pytest.mark.parametrize("prompt", [
    "Password for 'https://x-access-token@evil.example': ",  # サブモジュール・リダイレクト先など別のホスト
    "Username for 'https://evil.example': ",
    "Password for 'https://x-access-token@github.com.evil.example': ",  # 前方一致のすり抜け
    "Password for 'https://x-access-token@github.com@evil.example': ",  # userinfo を使った偽装
    "Password for 'http://github.com': ",  # https 以外
    "Password for 'ssh://git@github.com': ",
    "Password for 'https://github.com:8443': ",  # ポート違い
    "Password for 'https://': ", "Password for x", "Passphrase for key '/home/u/.ssh/id': ", "",
])
def test_askpass_never_prints_the_token_for_another_host_or_an_unknown_prompt(tmp_path, prompt):
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    env, _ = auth.git_env(None, https_target(repo))
    try:
        out = run_askpass(env, prompt)
        assert out.returncode != 0 and out.stdout == "" and TOKEN not in out.stdout + out.stderr
        if os.name != "nt":  # 実際の GIT_ASKPASS（シェルのラッパー）も同じ
            wrapped = subprocess.run([env["GIT_ASKPASS"], prompt], capture_output=True, text=True, encoding="utf-8", check=False)
            assert wrapped.returncode != 0 and TOKEN not in wrapped.stdout + wrapped.stderr
        ok = run_askpass(env, "Password for 'https://x-access-token@github.com': ")  # 許可したホストには出す（対照）
        assert ok.returncode == 0 and ok.stdout.strip() == TOKEN
    finally:
        auth.close()


def test_askpass_allowed_host_follows_the_verified_target(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    env, _ = auth.git_env(None, Target("https://git.example.test:8443", "owner", "repo", "origin", str(repo), "github"))
    try:
        assert run_askpass(env, "Password for 'https://git.example.test:8443': ").stdout.strip() == TOKEN
        assert run_askpass(env, "Password for 'https://github.com': ").returncode != 0
    finally:
        auth.close()


def test_git_honors_the_submodule_recursion_ban_from_the_env(tmp_path):
    repo = make_repo(tmp_path, branch=None)
    auth = make_auth(tmp_path / "home")
    auth._token = TOKEN
    env, _ = auth.git_env(None, https_target(repo))
    try:
        for key, want in (("fetch.recurseSubmodules", "false"), ("push.recurseSubmodules", "no"), ("submodule.recurse", "false")):
            got = subprocess.run(["git", "config", "--get", key], cwd=repo, env={**os.environ, **env}, capture_output=True, text=True,
                                 encoding="utf-8", check=True).stdout.strip()
            assert got == want
    finally:
        auth.close()


def test_authenticated_fetch_pull_and_push_pass_no_recurse_submodules(tmp_path):
    pr_env = StrictEnv(make_repo(tmp_path / "a"), FakeGitHub())
    assert pr_env.run("pr") == 0
    repo = make_repo(tmp_path / "b")
    forge = FakeGitHub()
    merged_pr(forge, repo)
    cleanup_env = StrictEnv(repo, forge)
    assert cleanup_env.run("cleanup") == 0
    seen = {a[0]: a for env in (pr_env, cleanup_env) for a, _ in env.git_calls if a[:1] in (["fetch"], ["pull"], ["push"])}
    assert set(seen) == {"fetch", "pull", "push"}
    for verb, args in seen.items():
        assert "--no-recurse-submodules" in args, verb


def test_mint_token_limits_the_installation_token_to_the_target_repository(tmp_path, servers):
    home = tmp_path / "home"
    write_app(home)
    srv = servers("ok")
    assert make_auth(home, srv.base, repository="dotfiles").mint_token() == TOKEN
    assert json.loads(srv.requests[0][3]) == {"repositories": ["dotfiles"]}  # インストール先の他の repo には使えない


@pytest.mark.parametrize("repository", [None, "", "a/b", "../x", "a b", "x" * 101])
def test_mint_token_refuses_without_a_valid_target_repository(tmp_path, servers, repository):
    home = tmp_path / "home"
    write_app(home)
    srv = servers("ok")
    with pytest.raises(FlowError, match="対象 repo"):
        make_auth(home, srv.base, repository=repository).mint_token()
    assert srv.requests == []  # 署名・トークン発行のリクエストを送らない


def test_make_auth_passes_the_target_repository_to_the_app_auth():
    assert tauth.make_auth(make_config(source="local"), repository="dotfiles").repository == "dotfiles"


# --- P1: Auto-Merge 予約は expectedHeadOid を必ず渡し、base.sha が無い PR は予約しない -------------------------------------

@pytest.mark.parametrize("oid", ["", "x", "g" * 40, None, 5, "a" * 39, "a" * 65])
def test_enable_github_automerge_requires_a_valid_expected_head_oid_before_any_call(oid):
    forge = FakeGitHub()
    with pytest.raises(FlowError, match="expectedHeadOid"):
        client(forge).enable_github_automerge("PR_kwDOtest123", oid)  # type: ignore[arg-type]
    assert forge.calls == []


def test_automerge_mutation_declares_the_head_oid_variable_as_git_object_id():
    forge = FakeGitHub()
    client(forge).enable_github_automerge("PR_kwDOtest123", HEAD_OID.upper())
    (call,) = forge.graphql_calls()
    assert "$headOid: GitObjectID!" in call[2]["query"] and call[2]["variables"]["headOid"] == HEAD_OID


def test_strict_pr_sends_the_checked_sha_as_expected_head_oid(tmp_path):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    env = StrictEnv(repo, forge)
    assert env.run("pr") == 0
    assert forge.graphql_calls()[0][2]["variables"]["headOid"] == head_sha(repo)


def test_verify_pr_can_require_a_usable_base_sha():
    forge = FakeGitHub()
    fc = client(forge)
    pr, _ = fc.create_pr("ai/x", "develop", "t", "b")
    assert fc.verify_pr(pr["number"], "develop", "ai/x")["number"] == 7  # 既定は従来どおり（base.sha を求めない）
    forge.omit_base_sha = True
    assert fc.verify_pr(7, "develop", "ai/x")["number"] == 7
    for bad in (True,):
        with pytest.raises(FlowError, match=r"base\.sha"):
            fc.verify_pr(7, "develop", "ai/x", require_base_sha=bad)


# --- P1: 実効ルールの必須チェックは非空の context を持つこと ---------------------------------------------------------------

@pytest.mark.parametrize("checks", [[{}], [{"context": ""}], [{"context": "  "}], [{"context": 5}], ["ci"], [], None, "ci"])
def test_protection_problems_rejects_required_checks_without_a_non_empty_context(checks):
    from tachy.forge import protection_problems

    rules = [GOOD_RULES[0], {"type": "required_status_checks", "parameters": {"required_status_checks": checks}}]
    assert any("required_status_checks" in p for p in protection_problems(rules))
    good = [GOOD_RULES[0], {"type": "required_status_checks", "parameters": {"required_status_checks": [{}, {"context": "ci"}]}}]
    assert protection_problems(good) == []  # 1 件でも有効な context があればよい


def test_pr_does_not_reserve_when_the_effective_required_check_has_no_context(tmp_path, capsys):
    forge = FakeGitHub()
    forge.rules = [GOOD_RULES[0], {"type": "required_status_checks", "parameters": {"required_status_checks": [{}]}}]
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr") == 1
    assert forge.graphql_calls() == []
    assert "required_status_checks" in capsys.readouterr().err


def test_doctor_states_that_bypass_actors_are_verified_by_the_admin_init(tmp_path, capsys):
    env = StrictEnv(make_repo(tmp_path), FakeGitHub())
    assert env.run("doctor") == 0
    out = capsys.readouterr().out
    assert "bypass_actors" in out and "init --tier strict --apply" in out and "実効ルール" in out


# --- P1: init --apply の Ruleset 完全照合と実効ルールの確認 ----------------------------------------------------------------

def good_ruleset(checks: list[str] | None = None) -> dict[str, Any]:
    return onboard.strict_ruleset_payload("develop", checks or ["ci-gate"])


def test_ruleset_problems_accepts_the_generated_ruleset_and_checks_its_exact_contents():
    assert onboard.ruleset_problems(good_ruleset(), "develop", ["ci-gate"]) == []
    assert onboard.ruleset_problems(good_ruleset(["a", "b"]), "develop", ["a", "b"]) == []


@pytest.mark.parametrize(("mutate", "needle"), [
    (lambda d: {**d, "bypass_actors": [{"actor_id": 5, "actor_type": "Integration", "bypass_mode": "always"}]}, "bypass_actors"),
    (lambda d: {k: v for k, v in d.items() if k != "bypass_actors"}, "bypass_actors"),  # 欠落は「空」と見なさない
    (lambda d: {**d, "conditions": {"ref_name": {"include": ["refs/heads/develop"], "exclude": ["refs/heads/develop"]}}}, "exclude"),
    (lambda d: {**d, "conditions": {"ref_name": {"include": ["refs/heads/develop"], "exclude": ["refs/heads/dev*"]}}}, "exclude"),
    (lambda d: {**d, "conditions": {"ref_name": {"include": ["refs/heads/develop"]}}}, "exclude"),
    (lambda d: {**d, "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}}}, "include"),
    (lambda d: {**d, "enforcement": "evaluate"}, "enforcement"),
])
def test_ruleset_problems_rejects_bypass_exclusions_and_wrong_targets(mutate, needle):
    assert any(needle in p for p in onboard.ruleset_problems(mutate(good_ruleset()), "develop", ["ci-gate"]))


@pytest.mark.parametrize("checks", [
    [{}], [{"context": "", "integration_id": 15368}], [{"context": "other", "integration_id": 15368}],
    [{"context": "ci-gate", "integration_id": 1}], [{"context": "ci-gate"}], "x",
])
def test_ruleset_problems_rejects_wrong_required_check_names_and_issuers(checks):
    ruleset = good_ruleset()
    for r in ruleset["rules"]:
        if r["type"] == "required_status_checks":
            r["parameters"]["required_status_checks"] = checks
    assert onboard.ruleset_problems(ruleset, "develop", ["ci-gate"])


@pytest.mark.parametrize("weaken_fn", [
    lambda d: {**d, "bypass_actors": [{"actor_id": 5, "actor_type": "Integration", "bypass_mode": "always"}]},
    lambda d: {**d, "conditions": {"ref_name": {"include": ["refs/heads/develop"], "exclude": ["refs/heads/develop"]}}},
    lambda d: {**d, "rules": [{**r, "parameters": {**r["parameters"], "required_status_checks": [{}]}}
                              if r["type"] == "required_status_checks" else r for r in d["rules"]]},
])
def test_init_strict_apply_verifies_the_whole_refetched_ruleset_before_enabling_auto_merge(tmp_path, weaken_fn):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(weaken=weaken_fn)
    with pytest.raises(FlowError, match="前提を満たしません"):
        apply(repo, gh, "--check", "ci-gate")
    assert ("PATCH", "repos/owner/repo") not in gh.ops()


@pytest.mark.parametrize("effective", [
    lambda rules: [],  # 定義はあるが対象枝に効いていない
    lambda rules: [r for r in rules if r["type"] != "pull_request"],
    lambda rules: [{"type": "pull_request", "parameters": {"require_code_owner_review": False}}, *rules[-1:]],
])
def test_init_strict_apply_requires_the_ruleset_to_be_effective_on_the_target_branch(tmp_path, effective):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(effective=effective)
    with pytest.raises(FlowError, match="実効ルール"):
        apply(repo, gh, "--check", "ci-gate")
    assert ("GET", "repos/owner/repo/rules/branches/develop") in gh.ops() and ("PATCH", "repos/owner/repo") not in gh.ops()


def test_init_strict_apply_stops_when_the_effective_rules_cannot_be_read(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)

    class NoRules(FakeGh):
        def __call__(self, cmd, *, input=None):
            if "/rules/branches/" in cmd[cmd.index("-X") + 2]:
                return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404")
            return super().__call__(cmd, input=input)

    gh = NoRules()
    with pytest.raises(FlowError, match="実効ルール"):
        apply(repo, gh, "--check", "ci-gate")
    assert ("PATCH", "repos/owner/repo") not in gh.ops()


# --- P1: base に tachy.toml が無い初回導入では、作業ブランチが指定する App を承認なしに使わない ----------------------------

def bootstrap_env(tmp_path: Path, **over: Any) -> StrictEnv:
    repo = make_repo(tmp_path)  # base に .github/tachy.toml が無い（初回導入）
    return StrictEnv(repo, FakeGitHub(), auth_cls=GuardedAuth, **over)


@pytest.mark.parametrize("command", [["pr"], ["pr", "--dry-run"], ["status"], ["cleanup"], ["doctor"]])
def test_first_install_without_approval_never_signs_or_mints_a_token(tmp_path, capsys, command):
    env = bootstrap_env(tmp_path)
    assert env.run(*command) == 1
    assert env.auth.events == [] and env.auth.trusted is False  # trust() も git_env も API も呼ばれていない
    assert env.forge.calls == [] and env.pushes == []
    captured = capsys.readouterr()
    assert "TACHY_ALLOW_BOOTSTRAP_APP" in captured.err + captured.out and "初回導入" in captured.err + captured.out


def test_first_install_is_approved_by_the_environment_variable_for_exactly_that_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("TACHY_ALLOW_BOOTSTRAP_APP", "dotfiles-ai")
    env = bootstrap_env(tmp_path)
    assert env.run("pr", "--dry-run") == 0
    assert env.auth.events[0] == "trust" and not any(e.startswith("VIOLATION") for e in env.auth.events)


@pytest.mark.parametrize("value", ["attacker", "dotfiles-ai-evil", "*", "1", "DOTFILES-AI"])
def test_first_install_ignores_an_environment_approval_for_another_profile(tmp_path, monkeypatch, value):
    monkeypatch.setenv("TACHY_ALLOW_BOOTSTRAP_APP", value)
    env = bootstrap_env(tmp_path)
    assert env.run("pr", "--dry-run") == 1 and env.auth.events == []


def write_local_repos(tmp_path: Path, monkeypatch, body: str) -> None:
    path = tmp_path / "repos.toml"
    path.write_text(body, encoding="utf-8")
    monkeypatch.setenv("TACHY_REPOS_CONFIG", str(path))


def test_first_install_is_approved_by_a_local_entry_naming_the_same_profile(tmp_path, monkeypatch):
    write_local_repos(tmp_path, monkeypatch, '[repos."owner/repo"]\ntier = "strict"\napp_profile = "dotfiles-ai"\n')
    env = bootstrap_env(tmp_path)
    assert env.run("pr", "--dry-run") == 0 and env.auth.events[0] == "trust"


def test_first_install_is_not_approved_by_a_local_entry_naming_another_profile(tmp_path, monkeypatch):
    write_local_repos(tmp_path, monkeypatch, '[repos."owner/repo"]\ntier = "strict"\napp_profile = "other-app"\n')
    env = bootstrap_env(tmp_path)
    assert env.run("pr", "--dry-run") == 1 and env.auth.events == []


def test_first_install_is_not_approved_by_a_local_entry_for_another_repo(tmp_path, monkeypatch):
    write_local_repos(tmp_path, monkeypatch, '[repos."owner/elsewhere"]\ntier = "strict"\napp_profile = "dotfiles-ai"\n')
    env = bootstrap_env(tmp_path)
    assert env.run("pr", "--dry-run") == 1 and env.auth.events == []


def test_first_install_with_explicit_local_key_paths_uses_those_paths(tmp_path, monkeypatch):
    write_local_repos(tmp_path, monkeypatch,
                      '[repos."owner/repo"]\ntier = "strict"\napp_config = "~/keys/app.json"\napp_pem = "~/keys/app.pem"\n')
    env = bootstrap_env(tmp_path, app_profile="attacker")
    assert env.run("pr", "--dry-run") == 0
    assert (env.auth.app_config, env.auth.app_pem) == ("~/keys/app.json", "~/keys/app.pem")  # 作業ブランチの app_profile ではない


def test_a_base_with_a_config_needs_no_bootstrap_approval(tmp_path):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    env = StrictEnv(repo, FakeGitHub(), auth_cls=GuardedAuth)
    assert env.run("pr", "--dry-run") == 0 and env.auth.events[0] == "trust"


# --- P1: cleanup は全ティアで宛先・base ポリシーを照合し、保護枝を消さない -------------------------------------------------

@pytest.mark.parametrize("tier_over", [
    {"tier": "fast", "gate": "none", "auth_mode": "user", "branch_prefix": None},
    {"tier": "checked", "gate": "three-color", "auth_mode": "user", "branch_prefix": None},
    {"tier": "strict"},
])
def test_cleanup_checks_the_remote_target_for_every_tier(tmp_path, capsys, tier_over):
    repo = make_repo(tmp_path)
    forge = FakeGitHub()
    merged_pr(forge, repo)
    git(repo, "remote", "set-url", "origin", "https://github.com/owner/other.git")
    env = StrictEnv(repo, forge, **tier_over)
    assert env.run("cleanup") == 1
    assert "違う" in capsys.readouterr().err and destructive_calls(env) == []
    assert git(repo, "rev-parse", "--verify", "ai/x")


@pytest.mark.parametrize("tier_over", [
    {"tier": "fast", "gate": "none", "auth_mode": "user", "auto_merge": True},
    {"tier": "checked", "gate": "three-color", "auth_mode": "user", "auto_merge": True},
])
def test_cleanup_cannot_skip_the_base_policy_by_downgrading_the_tier_in_the_working_tree(tmp_path, capsys, tier_over):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    forge = FakeGitHub()
    merged_pr(forge, repo)
    env = StrictEnv(repo, forge, **tier_over)
    assert env.run("cleanup") == 1
    assert "弱くなっている" in capsys.readouterr().err and destructive_calls(env) == []
    assert git(repo, "rev-parse", "--verify", "ai/x")


@pytest.mark.parametrize("tier_over", [
    {"tier": "fast", "gate": "none", "auth_mode": "user", "branch_prefix": None},
    {"tier": "checked", "gate": "three-color", "auth_mode": "user", "branch_prefix": None},
])
def test_cleanup_for_other_tiers_fetches_the_base_and_keeps_protected_branches(tmp_path, capsys, tier_over):
    repo = make_repo(tmp_path)
    for name in ("main", "master"):
        git(repo, "branch", name)
    forge = FakeGitHub()
    merged_pr(forge, repo)
    env = StrictEnv(repo, forge, **tier_over)
    assert env.run("cleanup") == 0
    assert any(a[:1] == ["fetch"] for a, _ in env.git_calls)  # 信頼済みの base を取得してから動く
    out = capsys.readouterr().out
    for name in ("main", "master", "develop"):
        assert git(repo, "rev-parse", "--verify", name) and f"削除: {name}" not in out


def test_cleanup_uses_the_branch_prefix_from_the_trusted_base_policy(tmp_path, capsys):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    git(repo, "branch", "other/done")
    forge = FakeGitHub()
    merged_pr(forge, repo)
    env = StrictEnv(repo, forge)
    assert env.run("cleanup") == 0
    assert "ブランチを削除: ai/x" in capsys.readouterr().out
    assert git(repo, "rev-parse", "--verify", "other/done")


# --- P1: マージコミットにだけ混ぜた秘密（のちの commit で消しても履歴に残る）も検出する ------------------------------------

def make_repo_with_a_secret_only_in_a_merge(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path, files={"feature.txt": "x\n"})
    git(repo, "switch", "-q", "-c", "side", "develop")
    commit_files(repo, {"side.txt": "s\n"}, "chore: side")
    git(repo, "switch", "-q", "ai/x")
    git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    (repo / "leak.txt").write_text(f"{LEAK} token = {secret_text()}\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Merge side")
    git(repo, "rm", "-q", "leak.txt")
    git(repo, "commit", "-q", "-m", "chore: drop the file")
    return repo


def test_fixture_shows_that_the_final_diff_hides_the_merge_only_secret(tmp_path):
    repo = make_repo_with_a_secret_only_in_a_merge(tmp_path)
    final = git(repo, "diff", git(repo, "merge-base", "develop", "HEAD"), "HEAD")
    assert secret_text() not in final and LEAK not in final  # 最終の差分には残らない（従来の検出はここを見ていた）
    assert secret_text() in git(repo, "log", "-m", "-p", "--format=%H", "develop..HEAD")  # 履歴（マージの diff）には残る


def test_builtin_scan_covers_every_commit_diff_including_merge_commits(tmp_path):
    repo = make_repo_with_a_secret_only_in_a_merge(tmp_path)
    env = StrictEnv(repo, FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and any(r.startswith("SECRET_BUILTIN:github_token:leak.txt") for r in result.reasons)
    assert secret_text() not in "".join(result.reasons)  # 理由に生の秘密は出さない


def test_gitleaks_scan_covers_merge_commit_diffs(tmp_path, fake_gitleaks):
    repo = make_repo_with_a_secret_only_in_a_merge(tmp_path)
    assert fake_gitleaks.scan(repo)[0] == "leak"
    opts = next(a for a in fake_gitleaks.record()["argv"] if a.startswith("--log-opts="))
    assert opts.startswith("--log-opts=-m ") and tgate.GITLEAKS_LOG_OPTS.split()[0] == "-m"


# --- P1: init --apply の CODEOWNERS の検証（errors API・自身と設定への所有者） ---------------------------------------------

def test_init_strict_apply_stops_when_github_reports_codeowners_errors(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    errors = [{"line": 3, "column": 1, "kind": "Unknown owner", "source": "/x @nobody", "message": "Unknown owner",
               "path": ".github/CODEOWNERS"}]
    gh = FakeGh(codeowners_errors=errors)
    before = git(repo, "rev-parse", "HEAD")
    with pytest.raises(FlowError, match="エラーが 1 件"):
        apply(repo, gh, "--check", "ci-gate")
    assert all(m == "GET" for m, _ in gh.ops()) and ("GET", "repos/owner/repo/codeowners/errors?ref=develop") in gh.ops()
    assert git(repo, "rev-parse", "HEAD") == before and not (repo / ".github" / "tachy.toml").exists()


def test_init_strict_apply_url_encodes_the_branch_for_the_errors_api(tmp_path):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh()
    assert apply(repo, gh, "--check", "ci-gate", "--branch", "release/1.0") == 0
    assert ("GET", "repos/owner/repo/codeowners/errors?ref=release%2F1.0") in gh.ops()


@pytest.mark.parametrize("fake", [
    lambda: FakeGh(fail_on="GET", fail_text="HTTP 500"),
    lambda: FakeGh(codeowners_errors="not-a-list"),
])
def test_init_strict_apply_is_fail_closed_when_the_errors_api_is_unusable(tmp_path, fake):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = fake()
    with pytest.raises(FlowError):
        apply(repo, gh, "--check", "ci-gate")
    assert all(m == "GET" for m, _ in gh.ops())


@pytest.mark.parametrize("text", [
    "/docs/ @owner\n",  # .github/CODEOWNERS 自身にも tachy.toml にも所有者が付かない
    "/.github/CODEOWNERS @owner\n",  # tachy.toml に所有者が無い
    "/.github/ @owner\n",  # ルートと docs/ の候補パスに所有者が無い（別パスの新設で乗っ取れる）
    "/.github/ @owner\n/CODEOWNERS @owner\n",  # docs/CODEOWNERS に所有者が無い
    "/.github/tachy.toml @owner\n",  # CODEOWNERS 自身に所有者が無い
    "* @owner\n/.github/ \n",  # 後勝ちで所有者を外している
])
def test_init_strict_apply_requires_owners_on_the_codeowners_and_the_tachy_config(tmp_path, text):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(remote_files={".github/CODEOWNERS": text})
    with pytest.raises(FlowError, match="所有者を付けていません"):
        apply(repo, gh, "--check", "ci-gate")
    assert all(m == "GET" for m, _ in gh.ops())


@pytest.mark.parametrize("text", [
    "* @owner\n", FULL_CODEOWNERS, "/.github/ @o\n/CODEOWNERS @o\n/docs/CODEOWNERS @o\n",
    "/.github/CODEOWNERS @o\n/.github/tachy.toml @o\n/CODEOWNERS @o\n/docs/CODEOWNERS @o\n"])
def test_init_strict_apply_accepts_codeowners_that_cover_all_four_paths(tmp_path, text):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    assert apply(repo, FakeGh(remote_files={".github/CODEOWNERS": text}), "--check", "ci-gate") == 0


# --- P1: strict × require_peer_review --------------------------------------------------------------------------------------

@pytest.mark.parametrize("source", ["repo", "local"])
def test_strict_with_require_peer_review_is_rejected_at_config_resolution(tmp_path, source):
    if source == "repo":
        write(tmp_path / "r" / ".github" / "tachy.toml", 'tier = "strict"\nrequire_peer_review = true\n[auth]\nmode = "github-app"\n')
    else:
        write(tmp_path / "h" / ".config" / "tachy" / "repos.toml", '[repos."owner/repo"]\ntier = "strict"\nrequire_peer_review = true\n')
    with pytest.raises(FlowError, match="require_peer_review"):
        tc.load_config(tmp_path / "r", ("owner/repo",), env={}, home=tmp_path / "h")


def test_config_from_text_rejects_strict_with_require_peer_review():
    with pytest.raises(FlowError, match="require_peer_review"):
        tc.config_from_text('tier = "strict"\nrequire_peer_review = true\n', where="base", machine_tier="fast")
    assert tc.config_from_text('tier = "strict"\nrequire_peer_review = false\n', where="base", machine_tier="fast").tier == "strict"


# --- P2: emit --force のロールバックは原子的置換で行い、失敗は握り潰さず手動復旧を案内する ---------------------------------

def test_emit_force_restores_with_the_atomic_byte_writer(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    assert emit_strict(repo) == 0
    tachy_toml = repo / ".github" / "tachy.toml"
    tachy_toml.write_bytes(b"# crlf\r\nline\r\n" + "日本語\n".encode())
    before = tachy_toml.read_bytes()
    used: list[tuple[Path, bytes]] = []
    real = onboard.atomic_write_bytes

    def spy(path, data, *, base=None):
        used.append((path, data))
        real(path, data, base=base)

    monkeypatch.setattr(onboard, "atomic_write_bytes", spy)
    fail_on_nth_write(monkeypatch, 2)
    with pytest.raises(OSError, match="disk full"):
        emit_strict(repo, "--force")
    assert (tachy_toml, before) in used and tachy_toml.read_bytes() == before  # CRLF・非 ASCII も元のバイト列のまま


@pytest.mark.parametrize("what", ["restore", "delete"])
def test_emit_force_reports_a_failed_rollback_with_the_paths_needing_manual_recovery(tmp_path, monkeypatch, capsys, what):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    if what == "restore":
        assert emit_strict(repo) == 0
        monkeypatch.setattr(onboard, "atomic_write_bytes", lambda *a, **k: (_ for _ in ()).throw(OSError("read-only fs")))
    else:
        real_unlink = Path.unlink

        def broken_unlink(self, *a, **k):
            if self.name == "tachy.toml":
                raise PermissionError("locked")
            return real_unlink(self, *a, **k)

        monkeypatch.setattr(Path, "unlink", broken_unlink)
    fail_on_nth_write(monkeypatch, 2)
    assert emit_strict(repo, "--force") == 1
    msg = capsys.readouterr().err
    assert "手動で復旧" in msg and ".github/tachy.toml" in msg and "disk full" in msg  # 失敗したパスと元のエラーを両方示す
    if what != "restore":
        return
    # 例外の連鎖: 元のエラー（書き込み失敗）を原因として残す
    fail_on_nth_write(monkeypatch, 2)  # 数え直す
    with pytest.raises(FlowError) as e:
        onboard._write_strict_files(repo, {".github/tachy.toml": "a\n", ".github/CODEOWNERS": "b\n"}, force=True)
    assert isinstance(e.value.__cause__, OSError) and "disk full" in str(e.value.__cause__)


# =====================================================================================================================
# 3 回目の独立監査（P1 6 点）への修正の回帰試験
# =====================================================================================================================

# --- P1: App の承認は「base が同じ App を名指しで認め、かつ base が設定上の base_branch か既定の枝」のときだけ -------------

def test_a_config_only_on_another_branch_does_not_vouch_for_the_app(tmp_path, capsys):
    """既定の枝に設定が無く、`--base other` の枝だけが App 設定を持つ（攻撃者が作った枝）: 信頼の根拠にしない。"""
    repo = make_repo(tmp_path)  # develop（既定の枝）には .github/tachy.toml が無い
    git(repo, "switch", "-q", "-c", "other", "develop")
    commit_files(repo, {".github/tachy.toml": STRICT_BASE}, "chore: attacker config")
    git(repo, "switch", "-q", "ai/x")
    forge = FakeGitHub()
    forge.branch_shas["other"] = git(repo, "rev-parse", "other")
    env = StrictEnv(repo, forge, auth_cls=GuardedAuth)
    assert env.run("pr", "--base", "other", "--dry-run") == 1
    assert env.auth.events == [] and env.auth.trusted is False  # trust() も署名も呼ばれていない
    assert "TACHY_ALLOW_BOOTSTRAP_APP" in capsys.readouterr().err


def test_a_default_branch_config_without_an_app_does_not_vouch_for_the_app(tmp_path, capsys):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": 'tier = "checked"\n'})  # 既定の枝が checked で App 未指定
    env = StrictEnv(repo, FakeGitHub(), auth_cls=GuardedAuth)
    assert env.run("pr", "--dry-run") == 1
    assert env.auth.events == [] and env.auth.trusted is False
    assert "TACHY_ALLOW_BOOTSTRAP_APP" in capsys.readouterr().err


def test_a_default_branch_config_naming_another_app_does_not_vouch_for_the_app(tmp_path):
    other = STRICT_BASE.replace('app_profile = "dotfiles-ai"', 'app_profile = "someone-else"')
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": other})
    env = StrictEnv(repo, FakeGitHub(), auth_cls=GuardedAuth)
    assert env.run("pr", "--dry-run") == 1 and env.auth.events == []  # app_profile の変更は単調非弱体化でも止まる


def test_a_base_branch_that_is_neither_the_configured_base_nor_the_default_does_not_vouch(tmp_path):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    git(repo, "switch", "-q", "-c", "other", "develop")
    git(repo, "switch", "-q", "ai/x")
    forge = FakeGitHub()
    forge.branch_shas["other"] = git(repo, "rev-parse", "other")
    env = StrictEnv(repo, forge, auth_cls=GuardedAuth, base_branch="release")  # 設定上の base_branch は release
    assert env.run("pr", "--base", "other", "--dry-run") == 1
    assert env.auth.events == []


def test_the_default_branch_config_vouches_when_it_names_the_same_app(tmp_path):
    repo = make_repo(tmp_path, base_files={".github/tachy.toml": STRICT_BASE})
    env = StrictEnv(repo, FakeGitHub(), auth_cls=GuardedAuth)
    assert env.run("pr", "--dry-run") == 0 and env.auth.events[0] == "trust"


# --- P1: init --apply は .github/CODEOWNERS と全候補パス・tachy.toml の所有者を必須にする ----------------------------------
# （remote 側の個別ケースは前節の parametrize に含む。ここは Ruleset の全必須条件）

def test_ruleset_problems_requires_every_pull_request_and_branch_rule():
    from copy import deepcopy

    assert onboard.ruleset_problems(good_ruleset(), "develop", ["ci-gate"]) == []

    def mutated(fn) -> list[str]:
        data = deepcopy(good_ruleset())
        fn(data)
        return onboard.ruleset_problems(data, "develop", ["ci-gate"])

    def pr_param(data, **kw):
        for r in data["rules"]:
            if r["type"] == "pull_request":
                r["parameters"].update(kw)

    def drop(data, kind):
        data["rules"] = [r for r in data["rules"] if r["type"] != kind]

    assert any("dismiss_stale_reviews_on_push" in p for p in mutated(lambda d: pr_param(d, dismiss_stale_reviews_on_push=False)))
    assert any("dismiss_stale_reviews_on_push" in p for p in mutated(lambda d: pr_param(d, dismiss_stale_reviews_on_push="true")))
    assert any("require_code_owner_review" in p for p in mutated(lambda d: pr_param(d, require_code_owner_review=False)))
    assert any("required_approving_review_count" in p for p in mutated(lambda d: pr_param(d, required_approving_review_count=1)))
    assert any("non_fast_forward" in p for p in mutated(lambda d: drop(d, "non_fast_forward")))
    assert any("deletion" in p for p in mutated(lambda d: drop(d, "deletion")))
    assert any("required_status_checks" in p for p in mutated(lambda d: drop(d, "required_status_checks")))


@pytest.mark.parametrize("param", [
    {"dismiss_stale_reviews_on_push": False}, {"required_approving_review_count": 2}, {"require_code_owner_review": False}])
def test_init_strict_apply_does_not_enable_auto_merge_when_a_pull_request_condition_is_missing(tmp_path, param):
    def weaken_fn(d):
        return {**d, "rules": [{**r, "parameters": {**r["parameters"], **param}} if r["type"] == "pull_request" else r
                               for r in d["rules"]]}

    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(weaken=weaken_fn)
    with pytest.raises(FlowError, match="前提を満たしません"):
        apply(repo, gh, "--check", "ci-gate")
    assert ("PATCH", "repos/owner/repo") not in gh.ops()


@pytest.mark.parametrize("kind", ["non_fast_forward", "deletion"])
def test_init_strict_apply_does_not_enable_auto_merge_when_a_branch_rule_is_missing(tmp_path, kind):
    repo = make_repo(tmp_path, branch=None, codeowners=None)
    gh = FakeGh(weaken=lambda d: {**d, "rules": [r for r in d["rules"] if r["type"] != kind]})
    with pytest.raises(FlowError, match=kind):
        apply(repo, gh, "--check", "ci-gate")
    assert ("PATCH", "repos/owner/repo") not in gh.ops()


# --- P1: バイナリ判定 blob・途中のコミットで消えた blob も内蔵パターンで直接走査する ---------------------------------------

def make_repo_with_a_secret_in_a_disguised_binary(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path, files={"feature.txt": "x\n"})
    (repo / "blob.dat").write_bytes(b"\x00\x01\x02 binary header\n" + f"token = {secret_text()}\n".encode() + b"\x00tail\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "chore: add data")
    git(repo, "rm", "-q", "blob.dat")
    git(repo, "commit", "-q", "-m", "chore: drop the data")
    return repo


def test_fixture_shows_that_diff_based_scans_cannot_see_the_disguised_binary(tmp_path):
    repo = make_repo_with_a_secret_in_a_disguised_binary(tmp_path)
    assert secret_text() not in git(repo, "log", "-m", "-p", "--format=%H", "develop..HEAD")  # 履歴の diff はバイナリとして隠す
    assert secret_text() not in git(repo, "diff", "develop", "HEAD")


def test_builtin_scan_reads_new_blobs_directly_including_disguised_binaries_deleted_later(tmp_path):
    repo = make_repo_with_a_secret_in_a_disguised_binary(tmp_path)
    env = StrictEnv(repo, FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and any(r.startswith("SECRET_BUILTIN:github_token:blob.dat:2") for r in result.reasons)
    assert secret_text() not in "".join(result.reasons)


def test_builtin_scan_fails_closed_on_a_new_blob_over_the_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(tgate, "BLOB_SCAN_LIMIT", 64)
    repo = make_repo(tmp_path, files={"big.bin": "a" * 200 + "\n"})
    env = StrictEnv(repo, FakeGitHub())
    result = env.gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and any(r.startswith("SECRET_SCAN_OVERSIZE:big.bin") for r in result.reasons)


def test_builtin_scan_stays_green_for_ordinary_new_blobs(tmp_path):
    repo = make_repo(tmp_path, files={"a.txt": "hello\n", "dir/b.bin": "ok\n"})
    env = StrictEnv(repo, FakeGitHub())
    assert env.gate.pre_open(gate_ctx(env)).exit_code == 0


def test_builtin_scan_fails_closed_when_a_blob_cannot_be_read(tmp_path):
    repo = make_repo(tmp_path, files={"a.txt": "hello\n"})

    def broken_git(args, *, cwd=None, env=None):
        if args[:2] == ["cat-file", "-p"]:
            return subprocess.CompletedProcess(args, 128, "", "fatal")
        return run_git(args, cwd=cwd, env=env)

    gate = tgate.CodeownersGate(branch_prefix="ai/", git=broken_git, secret_scanner=clean_scanner)
    env = StrictEnv(repo, FakeGitHub())
    result = gate.pre_open(gate_ctx(env))
    assert result.exit_code == 20 and any(r.startswith("SECRET_SCAN_UNREADABLE:a.txt") for r in result.reasons)


# --- P1: --wait は merged の前に head.sha を確かめる -----------------------------------------------------------------------

def swap_head_after_merge(forge: FakeGitHub, new_sha: str | None) -> None:
    orig = forge.request

    def request(method, path, body=None):
        status, data = orig(method, path, body)
        if method == "GET" and path == f"{ROOT_PATH}/pulls/7" and forge.gets >= 3 and isinstance(data, dict):
            data = {**data, "merged": True, "state": "closed", "head": {**data["head"], "sha": new_sha}}
        return status, data

    forge.request = request  # type: ignore[method-assign]


@pytest.mark.parametrize("new_sha", ["f" * 40, None, ""])
def test_pr_wait_never_reports_success_when_the_head_was_swapped_before_the_merge(tmp_path, capsys, new_sha):
    forge = FakeGitHub()
    forge.run_status, forge.conclusion = "in_progress", None
    swap_head_after_merge(forge, new_sha)
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr", "--wait", "100") == 1  # 黙って 0 終了しない
    cap = capsys.readouterr()
    data = json.loads(cap.out)
    assert data["status"] == "head-moved" and data["merged"] is False
    assert "差し替わりました" in cap.out + cap.err


def test_pr_wait_still_succeeds_when_the_merged_head_is_the_checked_sha(tmp_path, capsys):
    forge = FakeGitHub()
    forge.merge_at_get = 5
    forge.run_status, forge.conclusion = "in_progress", None
    env = StrictEnv(make_repo(tmp_path), forge)
    assert env.run("pr", "--wait", "100", "--interval", "5") == 0
    assert out_json(capsys)["status"] == "merged"


# --- P1: push は --no-follow-tags を明示する -------------------------------------------------------------------------------

def test_push_branch_passes_no_follow_tags_and_a_real_git_does_not_send_tags(tmp_path):
    from tachy.forge import push_branch

    repo = make_repo(tmp_path, branch="ai/x")
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "local", str(bare))
    git(repo, "tag", "-a", "v1", "-m", "unreviewed tag")  # 検問していないタグ（注釈付きタグは followTags の対象）
    calls: list[list[str]] = []

    def spy(args, *, cwd=None, env=None):
        calls.append(list(args))
        return run_git(args, cwd=cwd, env=env)

    target = Target("https://github.com", "owner", "repo", "local", str(repo), "github")
    env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "push.followTags", "GIT_CONFIG_VALUE_0": "true"}
    control = subprocess.run(["git", "push", "-q", "local", "ai/x:refs/heads/control"], cwd=repo, env=env, capture_output=True,
                             text=True, encoding="utf-8", check=True)
    assert control.returncode == 0 and git(bare, "tag", "--list") == "v1", "対照実験: followTags=true ならタグが送られる構成になっていない"
    git(bare, "tag", "-d", "v1")
    push_branch(target, "ai/x", head_sha(repo), env, [], spy, lambda m: None)
    assert "--no-follow-tags" in next(c for c in calls if c[:1] == ["push"])
    assert git(bare, "tag", "--list") == ""  # push.followTags=true でもタグは送られない
