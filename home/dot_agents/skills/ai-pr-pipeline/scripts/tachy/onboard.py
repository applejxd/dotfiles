"""`tachy init` と `pr --fix`: 最小 CI の生成（言語検出）・設定ファイルの書き出し・初期適用。標準ライブラリのみ。

「CI が緑になってからだけ取り込む」運用は、CI が実在することが前提。CI の無い repo では着地コマンドが止まるので、
`init`（または `pr --fix`）が、作業ブランチへ最小 CI を 1 コミットで足す。

生成する CI は、その repo の実際の検査（テスト・ビルド）だけを走らせる。言語を検出できない repo には何も入れない
（空の検査は「緑の形をした無検査」になり、ゲートの目的に反するため）。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tomllib
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .common import (
    EXIT_OK,
    EXIT_USAGE,
    FlowError,
    GateUnavailable,
    GitRunner,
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
    push_branch,
    resolve_target,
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

_STRICT_TEMPLATE = """\
# tachy v2 の設定（strict ティア）。このファイル自身を .github/CODEOWNERS の保護パスに含め、ティアの格下げを防ぐこと。
tier = "strict"
gate = "codeowners"
auth_mode = "github-app"
# app_config = "<GitHub App の設定ファイルのパス>"
# app_pem = "<GitHub App の秘密鍵のパス>"
"""


def render_config(tier: str, *, no_auto_merge: bool = False, peer_review: bool = False) -> str:
    """設定ファイル（repo 内・repos.toml の 1 エントリ共通）の本文。生成後に検証器へ通す。"""
    if tier == "strict":
        text = _STRICT_TEMPLATE
    else:
        lines = ["# tachy v2 の設定（checked ティア）。優先順: repo 内 .github/tachy.toml ＞ ~/.config/tachy/repos.toml ＞ 機既定。",
                 'tier = "checked"']
        if no_auto_merge:
            lines.append("auto_merge = false")
        if peer_review:
            lines.append("require_peer_review = true")
        text = "\n".join(lines) + "\n"
    validate_entry("生成した設定", tomllib.loads(text))  # 自分が書いた設定が検証器を通らない状態は出さない
    return text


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
    if tier == "strict" and apply:
        if not is_tty():
            print("[tachy] エラー: strict の初期適用（--apply）は人間の TTY 端末専用です。AI・パイプ・CI からは実行できません"
                  "（--emit-only で雛形だけ作れます）", file=sys.stderr)
            return EXIT_USAGE
        raise FlowError("strict の初期適用（サーバ側 Ruleset・App 連携）は Phase 3 で実装予定です（いまは fail-closed で停止します）")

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
