"""`tachy init` と `pr --fix`: 最小 CI の生成（言語検出）・設定ファイルの書き出し・初期適用。標準ライブラリのみ。

「CI が緑になってからだけ取り込む」運用は、CI が実在することが前提。CI の無い repo では着地コマンドが止まるので、
`init`（または `pr --fix`）が、作業ブランチへ最小 CI を 1 コミットで足す。

生成する CI は、その repo の実際の検査（テスト・ビルド）だけを走らせる。言語を検出できない repo には何も入れない
（空の検査は「緑の形をした無検査」になり、ゲートの目的に反するため）。
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .codeowners import has_owner_rule, owned_paths
from .common import (
    EXIT_OK,
    EXIT_USAGE,
    FlowError,
    GateUnavailable,
    GitRunner,
    atomic_write_bytes,
    atomic_write_text,
    ensure_no_symlink_path,
    require_branch,
    require_remote,
    run_git,
)
from .config import (
    REPO_CONFIG_REL,
    TIERS,
    load_config,
    local_repos_path,
    resolve_machine_tier,
    validate_entry,
)
from .forge import (
    Target,
    current_branch,
    detect_forge,
    protection_problems,
    push_branch,
    resolve_target,
    valid_check_contexts,
)
from .protect import apply_protection
from .workflow import WORKFLOW_DIRS, on_events

# ランナー側の道具（uv・node・go・cargo）は、PATH に無ければ ~/.local/bin などを足して探す（mise の shim を含む）
# 作業ツリーの仮想環境・依存・git の中は、構文検査の対象にしない
_COMPILE_EXCLUDE = "-x '(^|/)(\\.venv|node_modules|\\.git)(/|$)'"

_PATH_PRELUDE = 'export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$HOME/.local/share/mise/shims:$PATH"'

# Gitea 用の checkout（外部 Action を使わない。`github.token` で取得し、トークンを .git/config に残さない）
_GITEA_CHECKOUT = """\
      - name: Checkout
        env:
          FLOW_TOKEN: ${{ github.token }}
        run: |
          set -eu
          ws="${GITHUB_WORKSPACE:-$(pwd)}"
          case "${ws}" in ""|"/"|"${HOME:-/nonexistent}") echo "unsafe workspace: ${ws}" >&2; exit 1;; esac
          mkdir -p "${ws}"; cd "${ws}"
          command -v git >/dev/null 2>&1 || { echo "git not found" >&2; exit 1; }
          git init -q
          git remote add origin "${GITHUB_SERVER_URL%/}/${GITHUB_REPOSITORY}.git" 2>/dev/null || true
          fetch() {
            auth="$(printf 'x-access-token:%s' "${FLOW_TOKEN}" | base64 | tr -d '\\r\\n')"
            GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 \\
              GIT_CONFIG_KEY_0="http.${GITHUB_SERVER_URL%/}/.extraheader" \\
              GIT_CONFIG_VALUE_0="Authorization: Basic ${auth}" \\
              git -c credential.helper= fetch --no-tags --depth=1 origin "$1"
          }
          fetch "+${GITHUB_SHA}" || fetch "+${GITHUB_REF}"
          git checkout -f -q --detach FETCH_HEAD
"""


def detect_stack(root: Path) -> str | None:
    """repo 直下のファイルから言語を決める（python-uv / python-pip / node / go / rust。分からなければ None）。"""
    def has(name: str) -> bool:
        return (root / name).is_file()

    if has("pyproject.toml") and has("uv.lock"):
        return "python-uv"
    if has("pyproject.toml") or has("requirements.txt") or has("setup.py"):
        return "python-pip"
    if has("package.json"):
        return "node"
    if has("go.mod"):
        return "go"
    if has("Cargo.toml"):
        return "rust"
    return None


def has_python_tests(root: Path) -> bool:
    for d in ("tests", "test"):
        base = root / d
        if base.is_dir() and (any(base.rglob("test_*.py")) or any(base.rglob("*_test.py"))):
            return True
    return any(root.glob("test_*.py")) or any(root.glob("*_test.py"))


def _node_scripts(root: Path) -> dict[str, str]:
    try:
        data = json.loads((root / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in scripts.items()} if isinstance(scripts, dict) else {}


def _run_step(name: str, lines: list[str], indent: str = "      ") -> str:
    body = "\n".join(f"{indent}    {ln}" for ln in lines)
    return f"{indent}- name: {name}\n{indent}  run: |\n{body}\n"


def _steps(stack: str, root: Path, forge: str) -> str:
    gh = forge == "github"
    out = ""
    prelude = ["set -eu", _PATH_PRELUDE]
    if stack == "python-uv":
        if gh:
            out += "      - uses: astral-sh/setup-uv@v5\n"
        out += _run_step("Sync locked dependencies", [*prelude, "uv sync --frozen"])
        if has_python_tests(root):
            names = [n for n in ("pyproject.toml", "uv.lock") if (root / n).is_file()]
            text = "".join((root / n).read_text(encoding="utf-8", errors="replace") for n in names)
            cmd = "uv run --frozen pytest" if re.search(r"\bpytest\b", text) else "uv run --frozen --with pytest pytest"
            out += _run_step("Test", [*prelude, cmd])
        else:
            out += _run_step("Compile check", [*prelude, f"uv run --frozen python -m compileall -q {_COMPILE_EXCLUDE} ."])
    elif stack == "python-pip":
        if gh:
            out += "      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.x'\n"
        install = ["python3 -m venv .venv", ". .venv/bin/activate"]
        if (root / "requirements.txt").is_file():
            install.append("pip install -r requirements.txt")
        if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file():
            install.append("pip install .")
        out += _run_step("Install", [*prelude, *install])
        if has_python_tests(root):
            out += _run_step("Test", [*prelude, ". .venv/bin/activate", "pip install pytest", "pytest"])
        else:
            out += _run_step("Compile check", [*prelude, ". .venv/bin/activate", f"python -m compileall -q {_COMPILE_EXCLUDE} ."])
    elif stack == "node":
        if gh:
            out += "      - uses: actions/setup-node@v4\n        with:\n          node-version: lts/*\n"
        install = "npm ci" if (root / "package-lock.json").is_file() else "npm install --no-audit --no-fund"
        out += _run_step("Install", [*prelude, install])
        scripts = _node_scripts(root)
        checks = 0
        for key in ("lint", "build", "test"):
            value = scripts.get(key)
            if value and not (key == "test" and "no test specified" in value):
                out += _run_step(key.capitalize(), [*prelude, f"npm run {key}"])
                checks += 1
        if checks == 0:  # install だけの CI は「緑の形をした無検査」になる
            raise FlowError("package.json に検査できる script（lint・build・test）が無いため、最小 CI を作れません。"
                            "検査を持つ CI を手で足してから実行してください")
    elif stack == "go":
        if gh:
            out += "      - uses: actions/setup-go@v5\n        with:\n          go-version-file: go.mod\n"
        out += _run_step("Vet and test", [*prelude, "go vet ./...", "go test ./..."])
    elif stack == "rust":
        out += _run_step("Test", [*prelude, "cargo test --locked"])
    else:
        raise FlowError(f"未対応の言語です: {stack}")
    return out


def render_ci(stack: str, root: Path, *, forge: str, base: str, runs_on: str) -> str:
    """最小 CI の YAML。job は 1 つ（名前 `ci`）で、チェック名は `CI / ci (pull_request)` になる。"""
    if not re.fullmatch(r"[A-Za-z0-9_.\-/]+", base):
        raise FlowError(f"base ブランチ名が不正です: {base!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.\-:]+", runs_on):
        raise FlowError(f"--runs-on が不正です: {runs_on!r}")
    checkout = "      - uses: actions/checkout@v4\n" if forge == "github" else _GITEA_CHECKOUT
    return (
        "# tachy の `init` / `pr --fix` が生成した最小 CI。必要に応じて育てる（検査を減らして緑にするのは、ゲートの目的に反する）。\n"
        "name: CI\n"
        "on:\n"
        "  pull_request:\n"
        "  push:\n"
        f"    branches: [{base}]\n"
        "jobs:\n"
        "  ci:\n"
        "    name: ci\n"
        f"    runs-on: {runs_on}\n"
        "    timeout-minutes: 15\n"
        "    steps:\n"
        f"{checkout}{_steps(stack, root, forge)}"
    )


def ci_missing(root: Path) -> bool:
    """push か pull_request で動く workflow が、作業ツリーに 1 つも無いか。"""
    for directory in WORKFLOW_DIRS:
        base = root / directory
        if not base.is_dir():
            continue
        for file in sorted([*base.glob("*.yml"), *base.glob("*.yaml")]):
            try:
                lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            if on_events(lines) & {"push", "pull_request"}:
                return False
    return True


def write_ci_file(root: Path, forge: str, text: str, git: GitRunner, *, commit: bool = True) -> str:
    """CI ファイルを書き、commit=True ならそのファイルだけを 1 コミットにする（他のステージ済み変更は混ぜない）。戻り値: 相対パス。"""
    rel = ".github/workflows/ci.yml" if forge == "github" else ".gitea/workflows/ci.yml"
    path = root / rel
    ensure_no_symlink_path(root, path)  # symlink（ダングリング含む）経由で repo の外へ書かない
    if os.path.lexists(path):
        raise FlowError(f"{rel} が既にあります（上書きしません）。push・pull_request で動くよう直してください")
    atomic_write_text(path, text, base=root)
    if commit:
        commit_file(root, rel, "ci: 最小 CI を追加（tachy）", git)
    return rel


def commit_file(root: Path, rel: str, message: str, git: GitRunner) -> None:
    add = git(["add", "--", rel], cwd=str(root))
    if add.returncode != 0:
        raise FlowError(f"git add に失敗しました: {(add.stderr or add.stdout).strip()[-300:]}")
    commit = git(["commit", "-q", "-m", message, "--", rel], cwd=str(root))
    if commit.returncode != 0:
        raise FlowError(f"git commit に失敗しました: {(commit.stderr or commit.stdout).strip()[-300:]}")


def minimal_ci_text(root: Path, kind: str, base: str, runs_on: str) -> tuple[str, str]:
    """(検出した言語, 最小 CI の YAML)。言語を検出できない・検査できる script が無いときは FlowError。"""
    stack = detect_stack(root)
    if stack is None:
        raise FlowError("CI が無く、言語も検出できないため最小 CI を作れません（対応: python-uv / python-pip / node / go / rust）。"
                        "検査を持つ CI を手で足してから実行してください")
    return stack, render_ci(stack, root, forge=kind, base=base, runs_on=runs_on)


def apply_fix(
    root: Path, kind: str, base: str, head: str, runs_on: str, git: GitRunner = run_git, log: Callable[[str], None] = print,
) -> bool:
    """`pr --fix`: CI が作業ツリーに無ければ、言語を検出した最小 CI を 1 コミットで足す。戻り値: 足したか。"""
    if not ci_missing(root):
        return False
    here = current_branch(str(root), git)
    if here != head:
        raise FlowError(f"--fix は現在のブランチ（{here}）にコミットを足すため、--head '{head}' と一致させてください")
    stack, text = minimal_ci_text(root, kind, base, runs_on)
    rel = write_ci_file(root, kind, text, git)
    log(f"[fix] CI が無いため最小 CI を追加: {rel}（検出: {stack}, runs-on: {runs_on}）")
    return True


# ---------------------------------------------------------------------------
# 設定ファイルの書き出し
# ---------------------------------------------------------------------------

DEFAULT_APP_PROFILE = "dotfiles-ai"
DEFAULT_BRANCH_PREFIX = "ai/"

_STRICT_TEMPLATE = """\
# tachy v2 の設定（strict ティア）。このファイル自身と tachy 本体を .github/CODEOWNERS の保護パスに含め、ティアの格下げを防ぐこと。
tier = "strict"
{base_branch}branch_prefix = {branch_prefix}
auto_merge = true
gate = "codeowners"

[auth]
mode = "github-app"
# 秘密の場所は書けない。実体は ~/.config/<app_profile>/{{app.json,app.pem}} へ固定で解決する
app_profile = {app_profile}
"""

_CODEOWNERS_TEMPLATE = """\
# tachy strict の保護パス（最小核）。ここに当たる変更だけ Code Owner の Approve が要り、それ以外は 0 Approve で Squash Auto-Merge される。
# 末尾に `*` を書かないこと（通常変更まで Approve 待ちになる）。保護したいパスは、必要に応じて下に足す。

# CODEOWNERS 自身と全候補パス（別パス新設による乗っ取り防止）
/.github/CODEOWNERS {owner}
/CODEOWNERS {owner}
/docs/CODEOWNERS {owner}

# tachy の設定と CI・検問の設定
/.github/tachy.toml {owner}
/.github/workflows/ {owner}
/.github/actions/ {owner}
/.gitleaks.toml {owner}
/.gitleaksignore {owner}
"""

_OWNER_RE = re.compile(r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:/[A-Za-z0-9._-]{1,100})?")


def render_config(
    tier: str, *, no_auto_merge: bool = False, peer_review: bool = False, app_profile: str = DEFAULT_APP_PROFILE,
    branch_prefix: str = DEFAULT_BRANCH_PREFIX, base_branch: str | None = None,
) -> str:
    """設定ファイル（repo 内・repos.toml の 1 エントリ共通）の本文。生成後に検証器へ通す。"""
    if tier == "strict":
        text = _STRICT_TEMPLATE.format(
            base_branch=f"base_branch = {json.dumps(base_branch)}\n" if base_branch else "",
            branch_prefix=json.dumps(branch_prefix), app_profile=json.dumps(app_profile))
    else:
        lines = ["# tachy v2 の設定（checked ティア）。優先順: repo 内 .github/tachy.toml ＞ ~/.config/tachy/repos.toml ＞ 機既定。",
                 'tier = "checked"']
        if no_auto_merge:
            lines.append("auto_merge = false")
        if peer_review:
            lines.append("require_peer_review = true")
        text = "\n".join(lines) + "\n"
    # 自分が書いた設定が検証器を通らない状態は出さない（strict は repo 内設定に固定なので repo 層の厳格な検証に通す）
    validate_entry("生成した設定", tomllib.loads(text), layer="repo" if tier == "strict" else "local")
    return text


def render_codeowners(owner: str) -> str:
    if not _OWNER_RE.fullmatch(owner):
        raise FlowError(f"--code-owner が不正です: {owner!r}（`@user` か `@org/team` の形で指定してください）")
    return _CODEOWNERS_TEMPLATE.format(owner=owner)


def write_repo_config(root: Path, text: str, *, force: bool) -> str:
    path = root / REPO_CONFIG_REL
    ensure_no_symlink_path(root, path)
    if os.path.lexists(path) and not force:
        raise FlowError(f"{REPO_CONFIG_REL} が既にあります（上書きしません。置き換えるなら --force）")
    atomic_write_text(path, text, base=root)
    return REPO_CONFIG_REL


def _toml_key(key: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.:\-/\[\]]+", key):
        raise FlowError(f"設定のキーに使えない文字があります: {key!r}")
    return json.dumps(key)


def upsert_local_config(path: Path, key: str, text: str, *, force: bool, check_only: bool = False) -> None:
    """repos.toml に `[repos."<key>"]` を足す（既存の他エントリ・コメントは保つ）。既にあれば force のときだけ置き換える。"""
    ensure_no_symlink_path(path.parent.parent, path)  # repos.toml 自身と、その置き場（~/.config/tachy）は symlink を辿らない
    existing = path.read_text(encoding="utf-8") if os.path.lexists(path) else ""
    try:
        data = tomllib.loads(existing)
    except tomllib.TOMLDecodeError as e:
        raise FlowError(f"{path} の TOML が壊れています（手で直してください）: {e}") from None
    repos = data.get("repos", {})
    present = isinstance(repos, dict) and any(k.casefold() == key.casefold() for k in repos)
    if present and not force:
        raise FlowError(f"{path} に [repos.\"{key}\"] が既にあります（上書きしません。置き換えるなら --force）")
    if check_only:
        return
    lines = existing.splitlines()
    if present:
        header = re.compile(r"^\s*\[repos\.(?:\"" + re.escape(key) + r"\"|'" + re.escape(key) + r"')\]\s*(?:#.*)?$", re.IGNORECASE)
        start = next((i for i, ln in enumerate(lines) if header.match(ln)), None)
        if start is None:
            raise FlowError(f"{path} の [repos.\"{key}\"] の書き方が想定外です。手で置き換えてください")
        end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
        lines = lines[:start] + lines[end:]
    block = [f"[repos.{_toml_key(key)}]", *text.splitlines()]
    out = "\n".join(lines).rstrip("\n")
    out = (out + "\n\n" if out else "") + "\n".join(block) + "\n"
    try:
        written = tomllib.loads(out)["repos"]
        validate_entry("書き込み後の検証", next(v for k, v in written.items() if k.casefold() == key.casefold()))
    except (tomllib.TOMLDecodeError, KeyError, StopIteration) as e:
        raise FlowError(f"{path} を更新すると TOML として不正になるため中止しました: {e}") from None
    atomic_write_text(path, out, base=path.parent.parent)


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------

def _stdio_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _git_top(cwd: str | None, git: GitRunner) -> Path:
    res = git(["rev-parse", "--show-toplevel"], cwd=cwd)
    if res.returncode != 0 or not res.stdout.strip():
        raise FlowError("git の作業ツリーで実行してください（`init` は作業ツリーを対象にします）")
    return Path(res.stdout.strip())


def _local_base_branch(root: Path, git: GitRunner) -> str:
    sym = git(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], cwd=str(root))
    if sym.returncode == 0 and sym.stdout.strip().startswith("origin/"):
        return sym.stdout.strip()[len("origin/"):]
    cur = git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=str(root)).stdout.strip()
    return cur if cur and cur != "HEAD" else "main"


def create_repo(ctx: Any, args: Any, base: str, root: Path, git: GitRunner, log: Callable[[str], None]) -> Target:
    """Gitea に repo を作成し（冪等）、カレントの git repo に origin を設定して `base` を初回 push する。"""
    api, target = ctx.api, ctx.target
    login = api.call("GET", "/user", expect=(200,)).get("login", "")
    owner = args.owner or target.owner or login
    path = "/user/repos" if owner == login else f"/orgs/{urllib.parse.quote(owner, safe='')}/repos"
    status, data = api.request(
        "POST", path, {"name": target.repo, "private": not args.public, "default_branch": base, "auto_init": False})
    if status == 201:
        log(f"[init] repo 作成: {owner}/{target.repo} ({'public' if args.public else 'private'}, default={base})")
    elif status == 409:
        log(f"[init] repo は既に存在します: {owner}/{target.repo}（そのまま使います）")
    elif status == 403 and "write:user" in str(data):
        raise FlowError("トークンに write:user スコープがありません。トークンを再発行してください")
    else:
        raise FlowError(f"repo を作成できません: HTTP {status} {str(data)[:300]}")
    made = Target(target.base_url, owner, target.repo, target.remote, target.cwd, "gitea")
    clone_url = f"{made.base_url}/{owner}/{made.repo}.git"
    here = current_branch(str(root), git)
    if here != base:
        raise FlowError(f"現在のブランチ '{here}' が default branch '{base}' と違います。'{base}' で実行するか --branch を指定してください")
    have = git(["remote", "get-url", "--", made.remote], cwd=str(root))
    if have.returncode != 0:
        git(["remote", "add", "--", made.remote, clone_url], cwd=str(root))
        log(f"[init] remote '{made.remote}' を追加: {clone_url}")
    elif have.stdout.strip().removesuffix(".git") != clone_url.removesuffix(".git"):
        raise FlowError(f"remote '{made.remote}' は既に別の URL を向いています（上書きしません）。--remote で別名を指定してください")
    env, secrets = ctx.auth.git_env(api, made, ctx.git)  # push は文脈の git 実行器（認証つきの forge 操作の側）で行う
    push_branch(made, base, _local_sha(base, root, ctx.git), env, secrets, ctx.git, log)
    return made


def _local_sha(branch: str, root: Path, git: GitRunner) -> str:
    res = git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}"], cwd=str(root))
    if res.returncode != 0 or not res.stdout.strip():
        raise FlowError(f"ローカルにブランチ '{branch}' がありません（push するコミットを特定できません）")
    return res.stdout.strip().lower()


def apply_server_protection(
    ctx: Any, target: Target, log: Callable[[str], None], *, branch: str | None = None, check: list[str] | None = None,
) -> None:
    """張れる forge（Gitea）でサーバ保護を適用する。適用できない理由は通知だけして止めない。

    branch は保護するブランチ（`--branch`。省略は forge の既定の枝）、check は必須チェック名の手動指定（`--check`。matrix 用）。
    """
    if ctx.kind != "gitea":
        log("[init] GitHub は repo 設定・ブランチ保護を触りません（pr が CI の完了を待ってマージします）")
        return
    try:
        apply_protection(ctx.api, target, branch=branch, check=check, log=log)
    except GateUnavailable as e:
        log(f"[init] 保護は未適用: {e}")


def cmd_init(
    args: Any, *, context_factory: Callable[..., Any], env: dict[str, str] | None = None, git: GitRunner = run_git,
    is_tty: Callable[[], bool] = _stdio_tty, log: Callable[[str], None] = print,
    read_line: Callable[[str], str] = input, gh_run: Callable[..., subprocess.CompletedProcess] | None = None,
) -> int:
    """`tachy init`: ティアに応じたオンボーディング。fast は設定ファイルを置かない（ADR-0048 §2）。"""
    env = dict(os.environ) if env is None else env
    tier = args.tier or resolve_machine_tier(env, Path.home())[0]
    if tier not in TIERS:
        raise FlowError(f"tier が不正です: {tier!r}")
    if args.local and tier != "checked":
        raise FlowError("--local は checked ティアの設定（~/.config/tachy/repos.toml）にだけ使えます"
                        "（fast は設定ファイルを置かず、strict はティア格下げを防ぐため repo 内設定に固定します）")
    if (args.no_auto_merge or args.peer_review) and tier != "checked":
        raise FlowError("--no-auto-merge / --peer-review は checked ティアでだけ使えます")
    apply = bool(args.apply) or (not args.emit_only and tier != "strict")
    if args.create and not apply:
        raise FlowError("--create はサーバ側の操作を伴うため --emit-only と併用できません（strict の既定も emit-only です）")
    if tier == "strict":
        if args.create:
            raise FlowError("--create は Gitea 専用です（strict は GitHub 専用）")
        if apply and not is_tty():
            print("[tachy] エラー: strict の初期適用（--apply）は人間の TTY 端末専用です。AI・パイプ・CI からは実行できません"
                  "（--emit-only で雛形だけ作れます）", file=sys.stderr)
            return EXIT_USAGE
        return init_strict(args, env=env, git=git, apply=apply, log=log, read_line=read_line, gh_run=gh_run)

    root = _git_top(args.cwd, git)
    kind = detect_forge(forge=args.forge, url=args.url, remote=args.remote, cwd=str(root), env=env, git=git)
    require_remote(args.remote)
    has_remote = git(["remote", "get-url", "--", args.remote], cwd=str(root)).returncode == 0

    # 対象ブランチは 1 回だけ解決して検証し、生成 CI と保護適用の両方へ同じ値を渡す。
    # 接続できるとき（apply・既存の remote）は forge の既定の枝、オフライン・create はローカル（origin/HEAD か現在の枝）。
    ctx = None
    if apply and args.create:
        if kind != "gitea":
            raise FlowError("--create は Gitea 専用です（GitHub の repo は `gh repo create` で作ってください）")
        ctx = context_factory(args, create=True)
        base = require_branch(args.branch or _local_base_branch(root, git), "ブランチ名")
    elif apply and has_remote:
        ctx = context_factory(args)
        default = ctx.fc.repo_info().get("default_branch") if ctx.fc is not None else None
        base = require_branch(args.branch or default or _local_base_branch(root, git), "ブランチ名")
    else:
        base = require_branch(args.branch or _local_base_branch(root, git), "ブランチ名")

    # 設定を書き換える前の「既存の実効設定」。これが自動マージ不可・同僚レビュー必須なら、--force で書き換えたあとも
    # サーバの保護には触れない（設定を緩めながらサーバ側の保護を書き換える経路を作らない）。読めない既存設定も安全側（触れない）。
    prior_allows = _prior_allows_protection(args, root, env, git, ctx, log)
    log(f"[init] tier={tier} / {'適用' if apply else 'emit-only（コミット・push・リモート操作をしない）'} / forge={kind}")

    # 先に衝突を調べる（途中まで進んでから止めない）
    text = render_config(tier, no_auto_merge=args.no_auto_merge, peer_review=args.peer_review) if tier != "fast" else ""
    local_key = ""
    if tier == "checked" and args.local:
        target = resolve_target(kind, url=args.url, repo=args.repo, remote=args.remote, cwd=str(root), env=env, git=git)
        local_key = target.slugs[0]
        upsert_local_config(local_repos_path(env), local_key, text, force=args.force, check_only=True)
    elif tier != "fast" and os.path.lexists(root / REPO_CONFIG_REL) and not args.force:
        raise FlowError(f"{REPO_CONFIG_REL} が既にあります（上書きしません。置き換えるなら --force）")

    # CI
    if ci_missing(root):
        try:
            stack, ci_text = minimal_ci_text(root, kind, base, args.runs_on)
        except FlowError as e:
            log(f"[init] 警告: 最小 CI は作りません（{e}）")
        else:
            rel = write_ci_file(root, kind, ci_text, git, commit=apply)
            log(f"[init] 最小 CI を{'コミット' if apply else '生成（未コミット）'}: {rel}（検出: {stack}, runs-on: {args.runs_on}）")
    else:
        log("[init] CI は既にあります（push・pull_request で動く workflow を検出）")

    # 設定ファイル（fast は置かない）
    if tier != "fast":
        if local_key:
            upsert_local_config(local_repos_path(env), local_key, text, force=args.force)
            log(f"[init] ローカル設定に書き出し: {local_repos_path(env)} の [repos.\"{local_key}\"]")
        else:
            rel = write_repo_config(root, text, force=args.force)
            if apply:
                commit_file(root, rel, f"chore(tachy): {tier} ティアの設定を追加", git)
            log(f"[init] 設定を{'コミット' if apply else '生成（未コミット）'}: {rel}")

    if not apply:
        log("[init] emit-only のためサーバ側（repo 作成・push・保護）には触れていません")
        return EXIT_OK

    # リモート操作（fast・checked）。サーバ保護を触るかは、CLI フラグではなく「実効設定」（pr が実際に使う設定）で決める
    check = list(args.check) if getattr(args, "check", None) else None
    if args.create:
        assert ctx is not None
        made = create_repo(ctx, args, base, root, git, log)
        if prior_allows and _protect_wanted(root, made, env, log):
            apply_server_protection(ctx, made, log, branch=base, check=check)
        return EXIT_OK
    if ctx is None:
        log(f"[init] remote '{args.remote}' が無いため、サーバ側の操作は省略しました（Gitea なら `init --create`）")
        return EXIT_OK
    if prior_allows and _protect_wanted(root, ctx.target, env, log):
        apply_server_protection(ctx, ctx.target, log, branch=base, check=check)
    return EXIT_OK


def _prior_allows_protection(
    args: Any, root: Path, env: dict[str, str], git: GitRunner, ctx: Any, log: Callable[[str], None],
) -> bool:
    """設定を書き換える前の既存の実効設定が、サーバ保護の適用を許すか（auto_merge = true かつ require_peer_review = false）。"""
    try:
        slugs = ctx.target.slugs if ctx is not None else ()
        prior = load_config(root, slugs, env=env)
    except FlowError as e:
        log(f"[init] 既存の設定を読めないため、サーバ側の設定には触れません: {e}")
        return False
    if prior.auto_merge and not prior.require_peer_review:
        return True
    log(f"[init] 既存の実効設定（tier={prior.tier}, auto_merge={prior.auto_merge}, "
        f"require_peer_review={prior.require_peer_review}）に従い、サーバ側の設定には触れません")
    return False


def _protect_wanted(root: Path, target: Target, env: dict[str, str], log: Callable[[str], None]) -> bool:
    """サーバ保護（repo 設定・ブランチ保護）を書いてよいか。実効設定が「自動マージする・同僚レビュー不要」のときだけ。

    会社既定（checked・auto_merge = false）や同僚レビュー必須の repo では、サーバの設定を書き換えない。
    """
    cfg = load_config(root, target.slugs, env=env)
    if cfg.auto_merge and not cfg.require_peer_review:
        return True
    log(f"[init] 実効設定（tier={cfg.tier}, auto_merge={cfg.auto_merge}, require_peer_review={cfg.require_peer_review}）では"
        "サーバ側の設定に触れません")
    return False


# ---------------------------------------------------------------------------
# strict: 雛形の生成（emit-only）と GitHub Ruleset の適用（--apply・人間 TTY 専用）
# ---------------------------------------------------------------------------

GITHUB_ACTIONS_INTEGRATION_ID = 15368  # GitHub Actions アプリ（必須チェックの発行元）
_CHECK_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _./():\-]{0,99}")
CODEOWNERS_REL = ".github/CODEOWNERS"
_CODEOWNERS_OTHER = ("CODEOWNERS", "docs/CODEOWNERS")


def _run_gh(cmd: list[str], *, input: str | None = None) -> subprocess.CompletedProcess:
    """人間ログイン済みの `gh` を実行する。見つからない・時間切れは FlowError。"""
    try:
        return subprocess.run(cmd, input=input, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=120, check=False)
    except FileNotFoundError:
        raise FlowError("`gh`（GitHub CLI）が見つかりません。インストールして `gh auth login` してください") from None
    except subprocess.TimeoutExpired:
        raise FlowError("`gh api` が 120 秒以内に終わりませんでした") from None


def strict_ruleset_payload(base: str, checks: list[str]) -> dict[str, Any]:
    """strict の Ruleset: 直 push 禁止（PR 必須）・Code Owner の承認必須（承認数は 0）・push で古い承認を失効・Squash のみ・必須チェック。

    必須チェックが無いと Auto-Merge は承認（0 件）だけで即マージされてしまうので、checks は 1 件以上を要する。
    管理者のバイパスは持たせない（bypass_actors は空）。
    """
    if not checks:
        raise FlowError("strict の Ruleset には必須チェック名が要ります（--check。例: ci-gate）。"
                        "無いと Auto-Merge が CI を待たずにマージしてしまうため、適用しません")
    return {
        "name": f"tachy-strict-{base}",
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": [f"refs/heads/{base}"], "exclude": []}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {
                "required_approving_review_count": 0,
                "dismiss_stale_reviews_on_push": True,
                "require_code_owner_review": True,
                "require_last_push_approval": False,
                "required_review_thread_resolution": False,
                "allowed_merge_methods": ["squash"],
            }},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": False,
                "do_not_enforce_on_create": False,
                "required_status_checks": [{"context": c, "integration_id": GITHUB_ACTIONS_INTEGRATION_ID} for c in checks],
            }},
        ],
    }


def _make_gh_api(gh_run: Callable[..., subprocess.CompletedProcess]) -> Callable[..., subprocess.CompletedProcess]:
    """人間ログイン済みの `gh api`（github.com 固定。`GH_HOST` の誤爆を避けるため `--hostname` を明示）を呼ぶ関数。"""

    def gh_api(method: str, path: str, body: Any = None) -> subprocess.CompletedProcess:
        cmd = ["gh", "api", "--hostname", "github.com", "-X", method, path]
        if body is not None:
            cmd += ["--input", "-"]
        return gh_run(cmd, input=None if body is None else json.dumps(body))

    return gh_api


def _gh_failure(what: str, res: subprocess.CompletedProcess) -> FlowError:
    tail = (res.stderr or res.stdout or "").strip()[:300]
    hint = ("（HTTP 403: 管理者権限が足りません。GitHub の Settings → Rules で手動設定してください）"
            if "403" in tail else "")
    return FlowError(f"{what}に失敗しました{hint}: {tail}")


def verify_remote_codeowners(owner: str, repo: str, branch: str, gh_run: Callable[..., subprocess.CompletedProcess]) -> str:
    """リモートの対象枝に、所有者を 1 件以上定義した CODEOWNERS があることを確かめる（戻り値: そのパス）。無ければ FlowError。

    Ruleset を先に適用すると、CODEOWNERS が無い枝では Code Owner の承認を求められず（または誰も承認できず）、保護が空洞化するか
    PR が永久に詰まる。そのため、repo 設定にも Ruleset にも触れる前に、GitHub 上の対象枝を直接確かめる（ローカルのコミットは見ない）。
    """
    gh_api = _make_gh_api(gh_run)
    slug = f"{owner}/{repo}"
    ref = urllib.parse.quote(branch, safe="")
    # GitHub 自身が構文エラー・無効な所有者を報告していないこと（errors が空リスト）。取得できなければ fail-closed
    errs = gh_api("GET", f"repos/{slug}/codeowners/errors?ref={ref}")
    if errs.returncode != 0:
        raise _gh_failure(f"リモートの CODEOWNERS の検証（codeowners/errors。{branch}）", errs)
    try:
        listed_errors = json.loads(errs.stdout).get("errors")
    except (ValueError, AttributeError):
        listed_errors = None
    if not isinstance(listed_errors, list):
        raise FlowError(f"codeowners/errors の応答を解釈できません（{branch}）。Ruleset は適用しません")
    if listed_errors:
        first = listed_errors[0] if isinstance(listed_errors[0], dict) else {}
        raise FlowError(f"リモートの CODEOWNERS（{branch}）に GitHub が報告するエラーが {len(listed_errors)} 件あります"
                        f"（例: {first.get('kind')!r} {first.get('path')}:{first.get('line')} {str(first.get('message', ''))[:120]!r}）。"
                        "Ruleset は適用しません（構文・所有者を直して PR で取り込んでください）")
    # GitHub が使う CODEOWNERS は、`.github/` → ルート → `docs/` の最初の 1 つ。strict は `.github/CODEOWNERS` を必須とし、
    # ルート・`docs/` だけのものは拒否する（先に .github/CODEOWNERS を足されると、保護していない側が有効になって乗っ取られる）
    rel = CODEOWNERS_REL
    res = gh_api("GET", f"repos/{slug}/contents/{rel}?ref={ref}")
    if res.returncode != 0:
        tail = (res.stderr or res.stdout).strip()
        if "404" in tail or "Not Found" in tail:
            raise FlowError(f"リモートの '{branch}' に {CODEOWNERS_REL} がありません（ルートや docs/ だけの CODEOWNERS は使いません）。"
                            "repo 設定も Ruleset も変更しません。先に `tachy init --tier strict --emit-only` で生成した CODEOWNERS を"
                            "通常の PR で取り込んでから、もう一度 --apply してください")
        raise _gh_failure(f"リモートの {rel}（{branch}）の確認", res)
    try:
        data = json.loads(res.stdout)
    except ValueError:
        data = None
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("type") != "file" or not isinstance(content, str) or data.get("encoding") != "base64":
        raise FlowError(f"リモートの {rel}（{branch}）が通常のファイルとして読めません。Ruleset は適用しません")
    try:
        text = base64.b64decode(content).decode("utf-8")
        if not has_owner_rule(text):
            raise FlowError(f"リモートの {rel}（{branch}）に所有者を持つ規則がありません。Ruleset は適用しません"
                            "（先に CODEOWNERS を通常の PR で取り込んでください）")
        owned = owned_paths(text, (CODEOWNERS_REL, *_CODEOWNERS_OTHER, REPO_CONFIG_REL))
    except (ValueError, UnicodeDecodeError) as e:
        raise FlowError(f"リモートの {rel}（{branch}）を解釈できません（{type(e).__name__}）。Ruleset は適用しません") from None
    # 全候補パス（別パスの CODEOWNERS 新設による乗っ取りの防止）と tachy の設定に所有者が付いていること
    unowned = [p for p, owners in owned.items() if not owners]
    if unowned:
        raise FlowError(f"リモートの {rel}（{branch}）が {', '.join(unowned)} に所有者を付けていません。"
                        "Ruleset は適用しません（保護を PR で書き換えられてしまうため）")
    return rel


def ruleset_problems(data: Any, base: str, checks: list[str] | None = None) -> list[str]:
    """再取得した Ruleset が strict の前提を満たさない点。空なら満たす。

    enforcement・対象枝（include に含み exclude に含まない）・バイパス無し（bypass_actors が空＝App も管理者も迂回できない）・
    Code Owner 承認必須・必須チェックの名前と発行元（checks を渡したとき、`context` と `integration_id` が一致する）を確かめる。
    """
    if not isinstance(data, dict):
        return ["Ruleset の応答が想定外の形です"]
    problems: list[str] = []
    if data.get("enforcement") != "active":
        problems.append(f"enforcement が active ではありません（{data.get('enforcement')!r}）")
    cond = data.get("conditions") if isinstance(data.get("conditions"), dict) else {}
    ref_name = cond.get("ref_name") if isinstance(cond.get("ref_name"), dict) else {}
    include, exclude = ref_name.get("include"), ref_name.get("exclude")
    ref = f"refs/heads/{base}"
    if not isinstance(include, list) or ref not in include:
        problems.append(f"対象枝 {ref} が conditions.ref_name.include に含まれていません")
    if not isinstance(exclude, list):
        problems.append("conditions.ref_name.exclude を確認できません")
    elif ref in exclude or exclude:  # 対象枝そのものの除外はもちろん、パターンによる除外も確認しきれないので空を要求する
        problems.append(f"conditions.ref_name.exclude が空ではありません（{exclude!r}）。対象枝が除外されていないことを確認できません")
    if data.get("bypass_actors") != []:
        problems.append("bypass_actors が空ではありません（App・管理者などが保護を迂回できる可能性があります）")
    rules = data.get("rules") if isinstance(data.get("rules"), list) else []
    pulls = [r for r in rules if isinstance(r, dict) and r.get("type") == "pull_request"]
    pr_params = [r["parameters"] for r in pulls if isinstance(r.get("parameters"), dict)]
    if not any(p.get("require_code_owner_review") is True for p in pr_params):
        problems.append("pull_request ルールの require_code_owner_review が true ではありません")
    if not any(p.get("dismiss_stale_reviews_on_push") is True for p in pr_params):
        problems.append("pull_request ルールの dismiss_stale_reviews_on_push が true ではありません"
                        "（予約後の push で古い Approve が残ってしまいます）")
    if not any(p.get("required_approving_review_count") == 0 for p in pr_params):
        problems.append(
            "pull_request ルールの required_approving_review_count が 0 ではありません（0 Approve の自動マージ設計と合いません）")
    present = {r.get("type") for r in rules if isinstance(r, dict)}
    for needed in ("non_fast_forward", "deletion"):
        if needed not in present:
            problems.append(f"{needed} ルールがありません（履歴の書き換え・枝の削除を禁じていません）")
    check_rules = [r for r in rules if isinstance(r, dict) and r.get("type") == "required_status_checks"]
    got: list[dict[str, Any]] = []
    for r in check_rules:
        params = r.get("parameters") if isinstance(r.get("parameters"), dict) else {}
        listed = params.get("required_status_checks")
        got += [c for c in listed if isinstance(c, dict)] if isinstance(listed, list) else []
    if not valid_check_contexts(got):
        problems.append("required_status_checks（非空の context を持つ必須チェック 1 件以上）がありません")
    elif checks is not None:
        want = {(c, GITHUB_ACTIONS_INTEGRATION_ID) for c in checks}
        have = {(c.get("context"), c.get("integration_id")) for c in got}
        if not want <= have:
            problems.append(f"必須チェックの名前・発行元が期待と違います（期待: {sorted(want)} / 実際: {sorted(have, key=str)}）")
    return problems


def apply_github_ruleset(
    owner: str, repo: str, base: str, checks: list[str], gh_run: Callable[..., subprocess.CompletedProcess], log: Callable[[str], None],
) -> dict[str, Any]:
    """strict の Ruleset と repo の基本設定（Squash のみ・Auto-Merge 許可・マージ後の枝削除）を、`gh`（本人のログイン）で適用する。

    適用順（安全側）: ① Ruleset を作成・更新 → ② 再取得して `pull_request`（Code Owner 承認必須）・必須チェックが効いていることを検証
    → ③ 最後に repo 設定（`allow_auto_merge` を含む）を有効化する。Auto-Merge を許可する時点で、必ず保護が効いている状態にする
    （①②が失敗したら③へ進まない）。ホストは github.com 固定。管理者権限が足りない（HTTP 403）ときは手動設定の案内を添えて止める。
    トークン・応答の秘密は扱わない（`gh` が認証する）。
    """
    payload = strict_ruleset_payload(base, checks)
    slug = f"{owner}/{repo}"
    gh_api = _make_gh_api(gh_run)

    listed = gh_api("GET", f"repos/{slug}/rulesets")
    existing_id = None
    if listed.returncode == 0 and (listed.stdout or "").strip():
        try:
            for rs in json.loads(listed.stdout):
                if isinstance(rs, dict) and rs.get("name") == payload["name"]:
                    existing_id = rs.get("id")
                    break
        except ValueError:
            pass
    elif listed.returncode != 0:
        raise _gh_failure("既存 Ruleset の一覧取得", listed)
    method, path = ("PUT", f"repos/{slug}/rulesets/{existing_id}") if existing_id else ("POST", f"repos/{slug}/rulesets")
    res = gh_api(method, path, payload)
    if res.returncode != 0:
        raise _gh_failure(f"Ruleset の{method}", res)
    try:
        data = json.loads(res.stdout) if (res.stdout or "").strip() else {}
    except ValueError:
        data = {}
    ruleset_id = existing_id or (data.get("id") if isinstance(data, dict) else None)
    action = "更新" if existing_id else "作成"
    log(f"[init] Ruleset を{action}: {payload['name']}"
        f"（Code Owner 承認必須・承認数 0・直 push 禁止・Squash のみ・必須チェック {', '.join(checks)}）")

    if not ruleset_id:
        raise FlowError("Ruleset の ID を取得できないため、効いていることを確認できません。repo 設定（Auto-Merge）は変更しません")
    fetched = gh_api("GET", f"repos/{slug}/rulesets/{ruleset_id}")
    if fetched.returncode != 0:
        raise _gh_failure("Ruleset の再取得", fetched)
    try:
        current = json.loads(fetched.stdout)
    except ValueError:
        current = None
    problems = ruleset_problems(current, base, checks)
    if problems:
        raise FlowError("再取得した Ruleset が strict の前提を満たしません: " + "；".join(problems)
                        + "。repo 設定（Auto-Merge）は変更しません")
    # 定義だけでなく、対象枝へ実際に効いていること（実効ルール）も確かめる。`pr` / `doctor` が App トークンで見るのと同じ API
    effective = gh_api("GET", f"repos/{slug}/rules/branches/{urllib.parse.quote(base, safe='')}")
    if effective.returncode != 0:
        raise _gh_failure(f"枝 '{base}' の実効ルールの確認", effective)
    try:
        rules = json.loads(effective.stdout)
    except ValueError:
        rules = None
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        raise FlowError(f"枝 '{base}' の実効ルールの応答を解釈できません。repo 設定（Auto-Merge）は変更しません")
    effective_problems = protection_problems(rules)
    if effective_problems:
        raise FlowError(f"Ruleset は作成しましたが、枝 '{base}' に実効ルールとして効いていません: "
                        + "；".join(effective_problems) + "。repo 設定（Auto-Merge）は変更しません")
    log("[init] Ruleset の定義（対象枝・バイパス無し・必須チェック）と、枝の実効ルール（Code Owner 承認必須・必須チェック）を確認しました")

    res = gh_api("PATCH", f"repos/{slug}", {
        "allow_squash_merge": True, "allow_merge_commit": False, "allow_rebase_merge": False, "allow_auto_merge": True,
        "delete_branch_on_merge": True})
    if res.returncode != 0:
        raise _gh_failure(f"repo 設定（{slug}）の更新", res)
    log(f"[init] repo 設定を更新: {slug}（Squash のみ・Auto-Merge 許可・マージ後に枝を削除）")
    return {"ruleset_action": "updated" if existing_id else "created", "ruleset_id": ruleset_id, "ruleset_name": payload["name"]}


def commit_files(root: Path, rels: list[str], message: str, git: GitRunner) -> None:
    add = git(["add", "--", *rels], cwd=str(root))
    if add.returncode != 0:
        raise FlowError(f"git add に失敗しました: {(add.stderr or add.stdout).strip()[-300:]}")
    commit = git(["commit", "-q", "-m", message, "--", *rels], cwd=str(root))
    if commit.returncode != 0:
        raise FlowError(f"git commit に失敗しました: {(commit.stderr or commit.stdout).strip()[-300:]}")


def _write_strict_files(root: Path, files: dict[str, str], *, force: bool) -> None:
    """複数ファイルを全部か無かで書く。先に全件の衝突（symlink・既存）を調べ、途中で失敗したら書いた分を元へ戻す。

    書き込み前に既存のバイト列を退避し、失敗したら、既存だったものは元の内容へ復元し、新規だったものは削除する（`--force` の上書きも含む）。
    """
    for rel in files:
        path = root / rel
        ensure_no_symlink_path(root, path)
        if os.path.lexists(path) and not force:
            raise FlowError(f"{rel} が既にあります（上書きしません。置き換えるなら --force）")
    originals: dict[Path, bytes | None] = {}
    for rel in files:
        path = root / rel
        originals[path] = path.read_bytes() if os.path.lexists(path) else None
    touched: list[Path] = []
    try:
        for rel, text in files.items():
            path = root / rel
            touched.append(path)  # 書き込み中に失敗しても、元へ戻す対象にする
            atomic_write_text(path, text, base=root)
    except BaseException as original:
        failed: list[str] = []
        for path in reversed(touched):
            old = originals[path]
            try:
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write_bytes(path, old, base=root)  # 復元も原子的置換（途中で壊れた中間状態を残さない）
            except (OSError, FlowError) as e:
                failed.append(f"{path.relative_to(root).as_posix()}（{type(e).__name__}: {e}）")
        if failed:
            # 復元に失敗したものは握り潰さない。どのファイルが手動での復旧を要するかと、元のエラーを一緒に伝える
            raise FlowError(f"書き込みに失敗し（{type(original).__name__}: {original}）、元へ戻す処理も失敗しました。"
                            f"手動で復旧してください: {', '.join(failed)}") from original
        raise


def init_strict(
    args: Any, *, env: dict[str, str], git: GitRunner, apply: bool, log: Callable[[str], None],
    read_line: Callable[[str], str] = input, gh_run: Callable[..., subprocess.CompletedProcess] | None = None,
) -> int:
    """`tachy init --tier strict`。

    - `--emit-only`（既定）: `.github/tachy.toml` と最小核の `.github/CODEOWNERS` を生成するだけ（リモート操作・コミットなし）。
    - `--apply`（人間の TTY 専用。呼び出し側が確認済み）: リポジトリ名の手入力確認のあと、不足ファイルを生成してコミットし、
      GitHub の repo 設定と Ruleset を本人のログイン済み `gh` で適用する。App の権限は使わない。
    """
    root = _git_top(args.cwd, git)
    require_remote(args.remote)
    app_profile = args.app_profile or DEFAULT_APP_PROFILE
    prefix = args.branch_prefix or DEFAULT_BRANCH_PREFIX
    base = require_branch(args.branch or _local_base_branch(root, git), "ブランチ名")
    tachy_text = render_config("strict", app_profile=app_profile, branch_prefix=prefix, base_branch=args.branch)

    owner_handle = args.code_owner
    target: Target | None = None
    if git(["remote", "get-url", "--", args.remote], cwd=str(root)).returncode == 0 or args.repo:
        kind_hint = "github" if args.forge in ("auto", "github") else args.forge
        target = resolve_target(kind_hint, url=args.url, repo=args.repo, remote=args.remote, cwd=str(root), env=env, git=git)
    if not owner_handle:
        if target is None:
            raise FlowError("CODEOWNERS の所有者を決められません（origin が無い）。--code-owner @user を指定してください")
        owner_handle = f"@{target.owner}"
    codeowners_text = render_codeowners(owner_handle)
    log(f"[init] tier=strict / {'適用（人間 TTY）' if apply else 'emit-only（コミット・push・リモート操作をしない）'}"
        f" / app_profile={app_profile} / branch_prefix={prefix}")

    checks: list[str] = []
    if apply:
        kind = detect_forge(forge=args.forge, url=args.url, remote=args.remote, cwd=str(root), env=env, git=git)
        if kind != "github" or target is None:
            raise FlowError("strict の --apply は GitHub（github.com）専用です（origin か --repo で対象を指定してください）")
        checks = list(args.check or [])
        if not checks:
            raise FlowError("strict の --apply には必須チェック名が要ります（--check。例: ci-gate）。"
                            "無いと Auto-Merge が CI を待たずにマージしてしまいます")
        bad = [c for c in checks if not _CHECK_NAME_RE.fullmatch(c)]
        if bad:
            raise FlowError(f"--check の名前が不正です: {bad[0]!r}")
        slug = f"{target.owner}/{target.repo}"
        typed = read_line(f"[init] GitHub の repo {slug} の枝 '{base}' に Ruleset（Code Owner 承認必須・直 push 禁止）を適用します。"
                          "続けるには repo 名（owner/repo）を入力してください: ")
        if typed.strip() != slug:
            raise FlowError("入力した repo 名が対象と一致しないため中止しました（何も変更していません）")
        # 何かを書く（ローカルのファイル・repo 設定・Ruleset）前に、リモートの対象枝に有効な CODEOWNERS があることを確かめる
        found = verify_remote_codeowners(target.owner, target.repo, base, gh_run or _run_gh)
        log(f"[init] リモートの '{base}' に有効な CODEOWNERS を確認: {found}")

    wanted = {REPO_CONFIG_REL: tachy_text, CODEOWNERS_REL: codeowners_text}
    if apply and not args.force:
        # 適用: 既にあるファイルは作り直さない（既存の strict 設定は検証して使う）。無いものだけ足してコミットする
        existing = {rel for rel in wanted if os.path.lexists(root / rel)}
        if REPO_CONFIG_REL in existing:
            cfg = load_config(root, target.slugs if target else (), env=env)
            if cfg.tier != "strict" or cfg.gate != "codeowners":
                raise FlowError(f"既存の {REPO_CONFIG_REL} が strict（gate = codeowners）ではありません。"
                                "確認するか --force で置き換えてください")
            log(f"[init] 既存の {REPO_CONFIG_REL} を使います（tier=strict）")
        if CODEOWNERS_REL in existing:
            log(f"[init] 既存の {CODEOWNERS_REL} を使います")
        wanted = {rel: text for rel, text in wanted.items() if rel not in existing}
    if wanted and not args.force:
        # 他の CODEOWNERS 候補があると、.github/CODEOWNERS を足すと既存のものを隠してしまう
        for other in _CODEOWNERS_OTHER:
            if CODEOWNERS_REL in wanted and os.path.lexists(root / other):
                raise FlowError(f"{other} が既にあります（.github/CODEOWNERS を足すと隠れてしまうため作りません。置き換えるなら --force）")
    if wanted:
        _write_strict_files(root, wanted, force=args.force)
        log(f"[init] 生成{'（コミット）' if apply else '（未コミット）'}: " + ", ".join(wanted))
        if apply:
            commit_files(root, list(wanted), "chore(tachy): strict ティアの設定と CODEOWNERS を追加", git)
    if not apply:
        log("[init] emit-only のためサーバ側（Ruleset・repo 設定）には触れていません")
        return EXIT_OK
    assert target is not None
    apply_github_ruleset(target.owner, target.repo, base, checks, gh_run or _run_gh, log)
    return EXIT_OK
