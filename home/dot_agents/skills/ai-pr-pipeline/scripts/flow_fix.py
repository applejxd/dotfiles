"""`pr --fix`: CI が無い repo に、言語を検出した最小の CI を入れる。標準ライブラリのみ。

「CI が緑になってからだけ取り込む」運用は、CI が実在することが前提（段 0）。CI の無い repo では着地コマンドが止まるので、
`--fix` が、作業ブランチへ最小 CI を 1 コミットで足してから同じ PR で着地させる（CI 準備 PR と機能 PR の分割はしない）。

生成する CI は、その repo の実際の検査（テスト・ビルド）だけを走らせる。言語を検出できない repo には何も入れない
（空の検査は「緑の形をした無検査」になり、ゲートの目的に反するため）。
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from flow_common import FlowError

WORKFLOW_DIRS = (".gitea/workflows", ".github/workflows")
GitRunner = Callable[..., subprocess.CompletedProcess]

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
        "# gitea_flow の `pr --fix` が生成した最小 CI。必要に応じて育てる（検査を減らして緑にするのは、ゲートの目的に反する）。\n"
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


def ci_missing(root: Path, events_of: Callable[[list[str]], set[str]]) -> bool:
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
            if events_of(lines) & {"push", "pull_request"}:
                return False
    return True


def write_and_commit_ci(root: Path, forge: str, text: str, git: GitRunner) -> str:
    """CI ファイルを書き、そのファイルだけを 1 コミットにする（他のステージ済み変更は混ぜない）。戻り値: 相対パス。"""
    rel = ".github/workflows/ci.yml" if forge == "github" else ".gitea/workflows/ci.yml"
    path = root / rel
    if path.exists():
        raise FlowError(f"{rel} が既にあります（上書きしません）。push・pull_request で動くよう直してください")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    add = git(["add", "--", rel], cwd=str(root))
    if add.returncode != 0:
        raise FlowError(f"git add に失敗しました: {(add.stderr or add.stdout).strip()[-300:]}")
    commit = git(["commit", "-q", "-m", "ci: 最小 CI を追加（gitea_flow --fix）", "--", rel], cwd=str(root))
    if commit.returncode != 0:
        raise FlowError(f"git commit に失敗しました: {(commit.stderr or commit.stdout).strip()[-300:]}")
    return rel
