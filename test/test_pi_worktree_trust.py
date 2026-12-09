"""pi-worktree-trust 拡張の単体試験とパッケージ境界検査。

Node.js 標準テストランナーで全 OS（Linux / Windows / macOS）で skip なしに実行する。
see docs/spec/agent-config-generation.md#worktree-への-project-trust-継承
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PACKAGE = ROOT / "home" / "dot_pi" / "agent" / "local-packages" / "pi-worktree-trust"
ENTRY_FILE = SOURCE_PACKAGE / "src" / "index.js"
CORE_FILE = SOURCE_PACKAGE / "src" / "core.js"
NODE_TEST = ROOT / "test" / "agents" / "pi_stock" / "worktree_trust.test.mjs"


def test_worktree_trust_node_suite():
    node = shutil.which("node")
    assert node is not None, "Node.js が PATH に見つからない"
    result = subprocess.run(
        [node, "--test", str(NODE_TEST)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_worktree_trust_package_manifest_and_zero_subprocess_boundary():
    """パッケージ構成が規約通りであり、子プロセス起動・ツール登録・永続書き込みを行わないことを静的に保証する。"""
    manifest = json.loads((SOURCE_PACKAGE / "package.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "pi-worktree-trust-local"
    assert manifest["private"] is True
    assert manifest["type"] == "module"
    assert manifest["pi"] == {"extensions": ["./src/index.js"]}
    assert "dependencies" not in manifest
    assert (SOURCE_PACKAGE / "README.md").is_file()
    assert ENTRY_FILE.is_file()
    assert CORE_FILE.is_file()

    combined_src = ENTRY_FILE.read_text(encoding="utf-8") + "\n" + CORE_FILE.read_text(encoding="utf-8")
    for forbidden in (
        "child_process",
        "spawn",
        "execSync",
        "execFile",
        "registerTool",
        "registerCommand",
        "remember: true",
        "store.set(",
        "store.setMany(",
    ):
        assert forbidden not in combined_src, f"禁止された呼び出しが含まれている: {forbidden}"
