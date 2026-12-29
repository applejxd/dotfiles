"""Claude の設定を変換する chezmoi テンプレートの入出力契約。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MCP_MODIFY = "home/modify_private_dot_claude.json"
SETTINGS_MODIFY = "home/dot_claude/modify_private_settings.json"
MCP_DECLARATION = "home/.chezmoitemplates/claude-mcp-servers.json"
PERMISSION_DECLARATION = "home/.chezmoitemplates/claude-permissions.json"
WORK_ALLOW = ["mcp__agentcore-websearch", "mcp__webfetch"]
REQUIRED_PERMISSIONS = {
    "deny": {
        "Bash(sudo *)",
        "Bash(git push*)",
        "Bash(git config*)",
        "Read(**/.env)",
        "Read(~/.claude.json)",
        "Edit(~/.claude/settings.json)",
    },
    "ask": {
        "Bash(chezmoi *apply*)",
        "Bash(chezmoi *update*)",
        "Bash(gh *pr create*)",
        "Bash(docker push*)",
        "Bash(git restore *)",
    },
}


@pytest.fixture
def render(tmp_path):
    """実テンプレートに stdin を渡す。apply は使わず、宛先・設定・状態を隔離する。"""
    chezmoi = shutil.which("chezmoi")
    assert chezmoi, "Claude の modify テンプレート検証には chezmoi が必要"
    config = tmp_path / "chezmoi.toml"

    def run(source, stdin=b"", *, work=True):
        config.write_text(f"[data]\nwork = {str(work).lower()}\n", encoding="utf-8")
        return subprocess.run(
            [
                chezmoi,
                "--source", str(ROOT),
                "--destination", str(tmp_path),
                "--config", str(config),
                "--cache", str(tmp_path / "cache"),
                "--persistent-state", str(tmp_path / "state.boltdb"),
                "execute-template", "--with-stdin", "--file", str(ROOT / source),
            ],
            input=stdin,
            capture_output=True,
            check=False,
            timeout=15,
        )

    return run


def successful_output(result):
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    return result.stdout


@pytest.fixture
def permissions():
    declared = json.loads((ROOT / PERMISSION_DECLARATION).read_bytes())
    assert set(declared) == set(REQUIRED_PERMISSIONS)
    for decision, required in REQUIRED_PERMISSIONS.items():
        rules = declared[decision]
        assert isinstance(rules, list) and all(isinstance(rule, str) for rule in rules)
        assert not (missing := required - set(rules)), (decision, missing)
    assert set(declared["deny"]).isdisjoint(declared["ask"])
    return declared


@pytest.fixture
def mcp_servers(render):
    declared = json.loads(successful_output(render(MCP_DECLARATION)))
    assert set(declared) == {"agentcore-websearch", "webfetch"}
    for name, command in (("agentcore-websearch", "uv"), ("webfetch", "uvx")):
        server = declared[name]
        assert server["type"] == "stdio"
        assert server["command"] == command
        assert isinstance(server["args"], list) and all(isinstance(arg, str) for arg in server["args"])
    assert any(arg.endswith("/.config/agents/agentcore_websearch_mcp.py") for arg in declared["agentcore-websearch"]["args"])
    assert any(arg.startswith("mcp-server-fetch==") for arg in declared["webfetch"]["args"])
    return declared


def test_first_mcp_deployment_and_already_current_bytes(render, mcp_servers):
    initial = successful_output(render(MCP_MODIFY))
    assert json.loads(initial) == {"mcpServers": mcp_servers}
    # Claude 本体が別の整形で書いても、既に宣言どおりなら 1 byte も書き換えない。
    compact = json.dumps(json.loads(initial), separators=(",", ":")).encode() + b"\r\n"
    assert successful_output(render(MCP_MODIFY, compact)) == compact


def test_mcp_replaces_only_managed_servers_and_is_idempotent(render, mcp_servers):
    existing = {
        "numStartups": 9007199254740993,  # 2**53 + 1: chezmoi の JSON 変換が整数の精度を保つことを確認する。
        "projects": {"example": {"hasTrustDialogAccepted": True}},
        "mcpServers": {
            "user-server": {"command": "user-command", "args": []},
            "webfetch": {"command": "old-command", "custom": True},
        },
    }
    modified = successful_output(render(MCP_MODIFY, json.dumps(existing).encode()))
    assert json.loads(modified) == {
        **existing,
        "mcpServers": {"user-server": existing["mcpServers"]["user-server"], **mcp_servers},
    }
    assert successful_output(render(MCP_MODIFY, modified)) == modified


@pytest.mark.parametrize("work", [False, True], ids=["home", "work"])
def test_settings_first_deployment_and_selective_update(render, permissions, work):
    expected_permissions = {**permissions, **({"allow": WORK_ALLOW} if work else {})}
    assert json.loads(successful_output(render(SETTINGS_MODIFY, work=work))) == {"permissions": expected_permissions}

    existing = {
        "enabledPlugins": {"user-plugin": True},
        "hooks": {"PreToolUse": []},
        "permissions": {
            "defaultMode": "default",
            "allow": ["Read", "mcp__webfetch"],
            "deny": ["Bash(old-deny)"],
            "ask": ["Bash(old-ask)"],
        },
    }
    expected_allow = ["Read", "mcp__webfetch", *(["mcp__agentcore-websearch"] if work else [])]
    modified = successful_output(render(SETTINGS_MODIFY, json.dumps(existing).encode(), work=work))
    assert json.loads(modified) == {
        **existing,
        "permissions": {**permissions, "defaultMode": "default", "allow": expected_allow},
    }
    assert successful_output(render(SETTINGS_MODIFY, modified, work=work)) == modified


@pytest.mark.parametrize("source", [MCP_MODIFY, SETTINGS_MODIFY], ids=["mcp", "settings"])
@pytest.mark.parametrize("raw", [b" \t\r\n", b"null"], ids=["whitespace", "null"])
def test_whitespace_and_null_are_equivalent_to_empty_input(render, source, raw):
    empty = successful_output(render(source))
    assert json.loads(successful_output(render(source, raw))) == json.loads(empty)


@pytest.mark.parametrize("source", [MCP_MODIFY, SETTINGS_MODIFY], ids=["mcp", "settings"])
@pytest.mark.parametrize("raw", [b'{"unfinished":', b'["not-an-object"]', b'"not-an-object"'])
def test_invalid_input_fails_without_emitting_replacement(render, source, raw):
    result = render(source, raw)
    assert result.returncode != 0
    assert result.stdout == b""
    assert b"executing" in result.stderr
