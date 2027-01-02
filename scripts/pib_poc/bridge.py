"""PoC と試験が共用する準備: 使い捨ての linked worktree、拡張の写し、代役の pi で拡張を動かす入口。"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "home" / "dot_pi" / "agent" / "local-packages" / "pib-bridge"
PIB = ROOT / "home" / "dot_local" / "bin" / "executable_pib"
LAUNCHER = ROOT / "home" / "dot_local" / "bin" / "executable_pi-sandboxed"
HARNESS = Path(__file__).with_name("harness.mjs")
TUI_STUB = "export class Text { constructor(text) { this.text = text; } }\n"


def node_path() -> str | None:
    """shim ではなく node の実体。環境を絞った起動でも同じ node が動くようにする。"""
    node = shutil.which("node")
    if node is None:
        return None
    probe = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", "-p", "process.execPath"],
        capture_output=True, encoding="utf-8", timeout=60, check=False,
    )
    return probe.stdout.strip() if probe.returncode == 0 else None


def copy_package(dest: Path) -> Path:
    """拡張を写し、pi-tui の代役を置く (本物の pi では、pi が解決する)。"""
    package = dest / "pib-bridge"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("node_modules", "__pycache__"))
    stub = package / "node_modules" / "@earendil-works" / "pi-tui"
    stub.mkdir(parents=True)
    (stub / "package.json").write_text('{"type": "module", "main": "index.js"}', encoding="utf-8")
    (stub / "index.js").write_text(TUI_STUB, encoding="utf-8")
    return package


# 起動ラッパーを、試験用の配備先で呼ぶ。本番の入口には、配備先を差し替える引数も環境変数も無い。
# 使い方: python3 -I -S -c LAUNCHER_ENTRY <このディレクトリ> <Config の JSON> <ラッパーの引数>...
LAUNCHER_ENTRY = """\
import json, sys
sys.path.insert(0, sys.argv[1])
import bridge
module = bridge.load_launcher()
sys.exit(module.main(sys.argv[3:], config=module.Config(**json.loads(sys.argv[2]))))
"""


def launcher_argv(python: str, config: dict) -> list[str]:
    return [python, "-I", "-S", "-B", "-c", LAUNCHER_ENTRY, str(Path(__file__).resolve().parent), json.dumps(config)]


def load_launcher(path: Path = LAUNCHER, name: str = "pi_sandboxed"):
    """拡張子の無い起動ラッパーを module として読み込む (試験と PoC が共用)。"""
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module  # dataclass は、定義した module を sys.modules から引く
    loader.exec_module(module)
    return module


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=pib-poc", "-c", "user.email=pib-poc@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        capture_output=True, encoding="utf-8", timeout=60, check=True,
    ).stdout


def init_repo(main: Path, source: Path | None = None) -> Path:
    """独立した Git リポジトリを作る (source があれば、その内容をコミットする)。"""
    if source is None:
        main.mkdir()
        (main / "README").write_text("pib-bridge\n", encoding="utf-8")
    else:
        shutil.copytree(source, main, ignore=shutil.ignore_patterns("__pycache__"))
    git(main, "init", "-q")
    git(main, "add", "-A")
    git(main, "commit", "-q", "-m", "init")
    return main


def add_worktree(main: Path, path: Path) -> Path:
    git(main, "worktree", "add", "-q", "--detach", str(path))
    return path


def run_steps(
    node: str, package: Path, env: Mapping[str, str], steps: list[dict], *, timeout: float = 180
) -> dict:
    """代役の pi で拡張を読み込み、操作列を実行した結果を返す。env は node にだけ渡る (隔離内へは渡らない)。"""
    result = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", str(HARNESS), str(package)],
        input=json.dumps({"steps": steps}), env=dict(env), cwd=package,
        capture_output=True, encoding="utf-8", timeout=timeout, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"harness が失敗した: {result.stderr[-2000:]}")
    return json.loads(result.stdout.splitlines()[-1])


def processes_matching(*argv: str) -> list[int]:
    """引数列を含むコマンドのホスト側 PID (取り残しの確認)。"""
    needle = b"\0".join(item.encode() for item in argv) + b"\0"
    found = []
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            if needle in (entry / "cmdline").read_bytes():
                found.append(int(entry.name))
        except OSError:
            continue
    return found
