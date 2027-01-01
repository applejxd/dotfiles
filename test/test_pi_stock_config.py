"""pi の設定 (stock) の描画を検証する。

除外 (.chezmoiignore.tmpl)・撤去 (.chezmoiremove)・settings.json の変換・MCP・
permission-system・AGENTS.md・プロンプトの中身を、chezmoi execute-template で描画して確かめる。
実機の chezmoi apply は行わない。
see docs/spec/agent-config-generation.md#pi-の設定
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# settings.json からの相対パスで指す、リポジトリが配るローカル版の package
LOCAL_PACKAGES = {
    "./local-packages/pi-copilot-image-guard",
    "./local-packages/pi-permission-explain",
    "./local-packages/pi-sandbox-toggle",
    "./local-packages/pi-worktree-trust",
    "./local-packages/t3-usage-status",
}
HOME_SRC = ROOT / "home"
PERMISSION_DIR = ".pi/agent/extensions/pi-permission-system"
PLAN_MODE_CONFIG = ".pi/agent/pi-plan-mode.json"
PLAN_MODE_MODIFY = HOME_SRC / "dot_pi" / "agent" / "modify_pi-plan-mode.json.py.tmpl"
NEW_PACKAGES = (
    "npm:pi-background@",
    "npm:@narumitw/pi-btw@",
    "npm:pi-show-token-rate@",
    "npm:pi-workspace-history@",
)
# stock の AGENTS.md に出さない語。旧ハーネスの feature の置き場 (.tmp/worktrees) は出さない。
# 一般の git worktree の指示は、全リポジトリへ効かせるので載せてよい。
HARNESS_WORDS = ("guarded_", "フルガード", ".tmp/worktrees", "pis", "kcage", "dotfiles-ops")


def chezmoi_bin() -> str:
    found = shutil.which("chezmoi")
    if found is None:
        pytest.skip("chezmoi is not installed")
    return found


def render(
    template: str,
    home: Path,
    *,
    os_name: str = "linux",
    username: str = "tester",
    data: dict | None = None,
) -> str:
    context = {
        "chezmoi": {
            "os": os_name,
            "username": username,
            "kernel": {"osrelease": "Linux"},
            "homeDir": str(home),
            "workingTree": str(ROOT),
        },
        **(data or {}),
    }
    wrapped = (
        "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}" + template + "{{ end }}"
    )
    env = dict(os.environ)
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def render_file(name: str, home: Path, **kw) -> str:
    return render((HOME_SRC / name).read_text(encoding="utf-8"), home, **kw)




def lines(text: str) -> set[str]:
    return {line.strip() for line in text.splitlines()}




# --- 判定 -------------------------------------------------------------
















# --- 除外と撤去 -------------------------------------------------------




















# --- settings.json ----------------------------------------------------


def stock_settings_script(tmp_path: Path, os_name: str = "linux", **kw) -> Path:
    script = tmp_path / "modify_settings.py"
    script.write_text(
        render_file(
            "dot_pi/agent/modify_settings.json.py.tmpl",
            tmp_path,
            os_name=os_name,
            **kw,
        ),
        encoding="utf-8",
    )
    return script


def run_script(script: Path, stdin: str) -> str:
    result = subprocess.run(
        [sys.executable, str(script)],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


def stock_packages(home: Path, username: str = "tester") -> list[str]:
    """描画した pi-stock-packages。tester は会社 PC (is-work)、applejxd は家の機。"""
    text = render(
        '{{ includeTemplate "pi-stock-packages" . }}',
        home,
                username=username,
    )
    return [x.strip() for x in text.splitlines() if x.strip() and not x.startswith("#")]


CUSTOM_SETTINGS = {
    "theme": "dark",
    "defaultProvider": "p",
    "defaultModel": "m",
    "defaultThinkingLevel": "high",
    "defaultTools": ["read"],
    "hideThinkingBlock": True,
    "extensions": [
        "~/.config/pi/harness",
        "!extensions/**",
        "+extensions/ask/index.ts",
        "+extensions/orca-agent-status.ts",
        "-builtin:codemode",
    ],
    "skills": ["~/.claude/skills", "-~/.agents/skills/orca-cli", "-~/.claude/skills/herdr"],
    "lastChangelogVersion": "0.1",
}


def test_stock_settings_removes_harness_keys_and_sets_packages(tmp_path):
    out = json.loads(run_script(stock_settings_script(tmp_path), json.dumps(CUSTOM_SETTINGS)))
    assert "extensions" not in out
    # 旧ハーネスの skills の印は消え、Orca のスキルの除外だけが残る
    assert out["skills"] == ["!computer-use", "!orca-cli", "!orchestration"]
    # 自作ハーネスの全置換の defaultTools (["read"]) は、読み取り専用の探索ツールの増分に置き換わる
    assert out["defaultTools"] == ["+grep", "+find", "+ls"]
    # 利用者のキーと pi 自身のキーは残る
    for key in (
        "theme",
        "hideThinkingBlock",
        "lastChangelogVersion",
    ):
        assert out[key] == CUSTOM_SETTINGS[key], key
    assert out["packages"] == stock_packages(tmp_path)
    assert out["defaultProvider"] == "github-copilot"
    assert out["defaultModel"] == "gemini-4-neon"
    assert out["defaultThinkingLevel"] == "medium"


def test_stock_settings_excludes_the_orca_skills_every_run(tmp_path):
    script = stock_settings_script(tmp_path)
    excluded = ["!computer-use", "!orca-cli", "!orchestration"]
    first = run_script(script, "")
    assert json.loads(first)["skills"] == excluded
    assert run_script(script, first) == first  # 何度流しても同じ (重複しない)
    # 利用者の項目 (戻しの +skills/orca-cli を含む) と並びを保ち、足りない除外だけを足す
    src = json.dumps({"skills": ["~/mine", "+skills/orca-cli", "!orca-cli"]})
    kept = json.loads(run_script(script, src))["skills"]
    assert kept == ["~/mine", "+skills/orca-cli", "!orca-cli", "!computer-use", "!orchestration"]
    # 旧ハーネスの印は取り除かれ、新しい 3 項目は残る
    mixed = json.dumps({"skills": ["~/.claude/skills", "-~/.agents/skills/orca-cli", "!orca-cli", "-~/.claude/skills/herdr"]})
    assert json.loads(run_script(script, mixed))["skills"] == ["!orca-cli", "!computer-use", "!orchestration"]
    # 配列でない skills は触らない
    assert json.loads(run_script(script, '{"skills": "x"}'))["skills"] == "x"


def test_stock_settings_keeps_user_extension_and_is_idempotent(tmp_path):
    script = stock_settings_script(tmp_path)
    src = {**CUSTOM_SETTINGS, "extensions": [*CUSTOM_SETTINGS["extensions"], "~/mine/index.ts"]}
    first = run_script(script, json.dumps(src))
    assert json.loads(first)["extensions"] == ["~/mine/index.ts"]
    assert run_script(script, first) == first


def test_stock_settings_drops_builtin_mcp_off_marker_so_the_builtin_mcp_comes_back(tmp_path):
    """pi-mcp-adapter が足した -builtin:mcp (組み込みの MCP を切る印) は、apply で取り除く。組み込みの MCP を使う構成のため。"""
    script = stock_settings_script(tmp_path)
    out = json.loads(run_script(script, json.dumps({"extensions": ["-builtin:mcp"], "theme": "x"})))
    assert "extensions" not in out
    assert out["theme"] == "x"


def test_stock_settings_from_empty_input(tmp_path):
    out = json.loads(run_script(stock_settings_script(tmp_path), ""))
    out.pop("subagents")  # agentOverrides は test_pi_subagents_config.py で検査
    out.pop("compaction")  # modelOverrides は test_pi_compaction_config.py で検査
    assert out == {
        "defaultTools": ["+grep", "+find", "+ls"],
        "skills": ["!computer-use", "!orca-cli", "!orchestration"],
        "packages": stock_packages(tmp_path),
        "defaultProvider": "github-copilot",
        "defaultModel": "gemini-4-neon",
        "defaultThinkingLevel": "medium",
        "enabledModels": ["github-copilot/gemini-4-neon", "github-copilot/*"],
        "dotfilesWorkCopilotModels": {
            "parentMigrated": True,
            "managedModels": {
                "scout": "github-copilot/claude-sonnet-5.6:medium",
                "researcher": "github-copilot/claude-sonnet-5.6:medium",
                "worker": "github-copilot/claude-sonnet-5.6:high",
                "reviewer": "github-copilot/gpt-6.2-sol:high",
                "evidence-auditor": "github-copilot/gpt-6.2-sol:high",
                "oracle": "github-copilot/gpt-6.2-sol:high",
                "planner": "github-copilot/gpt-6.2-sol:high",
            },
        },
        "shellPath": f"{tmp_path}/.local/bin/pib-shell",  # Linux だけ (下の試験)
        "httpIdleTimeoutMs": 900000,
    }


def test_stock_settings_sets_default_http_idle_timeout_and_preserves_user_override(tmp_path):
    """未設定時は httpIdleTimeoutMs=900000 (15 分) を補い、利用者の指定値 (0 / 'disabled' / 数値) は保つ。"""
    script = stock_settings_script(tmp_path)
    assert json.loads(run_script(script, "{}"))["httpIdleTimeoutMs"] == 900000
    for custom in (0, "disabled", 1800000):
        out = json.loads(run_script(script, json.dumps({"httpIdleTimeoutMs": custom})))
        assert out["httpIdleTimeoutMs"] == custom


def test_stock_settings_scopes_models_to_the_profile(tmp_path):
    """家・会社とも既定では Copilot を起動候補にする（会社は親モデルを先頭に置く）。"""
    home = json.loads(run_script(stock_settings_script(tmp_path, username="applejxd"), ""))
    work = json.loads(run_script(stock_settings_script(tmp_path, username="tester"), ""))
    assert home["enabledModels"] == ["github-copilot/*"]
    assert work["enabledModels"] == ["github-copilot/gemini-4-neon", "github-copilot/*"]


def test_stock_settings_keeps_the_users_enabled_models_and_is_idempotent(tmp_path):
    script = stock_settings_script(tmp_path, username="applejxd")
    mine = json.dumps({"enabledModels": ["github-copilot/*", "my-provider/*"]})
    assert json.loads(run_script(script, mine))["enabledModels"] == ["github-copilot/*", "my-provider/*"]
    first = run_script(script, "")
    assert run_script(script, first) == first


def test_stock_settings_sets_windows_self_update_command_and_preserves_user_override(tmp_path):
    """Windows のみ単体バイナリ用の selfUpdateCommand を補い、Linux/macOS には出さず、利用者指定は保つ。"""
    for username in ("applejxd", "tester"):
        win = json.loads(run_script(stock_settings_script(tmp_path, "windows", username=username), "{}"))
        expected_script = f"{tmp_path}\\.local\\bin\\pi-self-update.ps1".replace("/", "\\")
        assert win["selfUpdateCommand"] == [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            expected_script,
            "{version}",
        ]
    custom = ["custom-updater", "{version}"]
    preserved = json.loads(
        run_script(stock_settings_script(tmp_path, "windows"), json.dumps({"selfUpdateCommand": custom}))
    )
    assert preserved["selfUpdateCommand"] == custom
    for unix_os in ("linux", "darwin"):
        assert "selfUpdateCommand" not in json.loads(run_script(stock_settings_script(tmp_path, unix_os), "{}"))


def test_stock_settings_points_the_shell_at_pib_shell_only_on_linux(tmp_path):
    """pi のシェルは、コマンド実行の囲い (pib-shell) を指す。bwrap は Linux 専用なので、他の OS には入れない。"""
    linux = json.loads(run_script(stock_settings_script(tmp_path, "linux"), "{}"))
    assert linux["shellPath"] == f"{tmp_path}/.local/bin/pib-shell"
    for os_name in ("darwin", "windows"):
        assert "shellPath" not in json.loads(run_script(stock_settings_script(tmp_path, os_name), "{}"))


def test_stock_settings_keeps_a_shell_the_user_chose(tmp_path):
    """利用者が別のシェルを書いていれば触らない (pib が、囲いを指していないと知らせる)。"""
    script = stock_settings_script(tmp_path)
    out = json.loads(run_script(script, json.dumps({"shellPath": "/usr/bin/zsh"})))
    assert out["shellPath"] == "/usr/bin/zsh"


def test_stock_settings_keeps_user_incremental_default_tools(tmp_path):
    script = stock_settings_script(tmp_path)
    src = {**CUSTOM_SETTINGS, "defaultTools": ["+grep", "-ls"]}
    first = run_script(script, json.dumps(src))
    assert json.loads(first)["defaultTools"] == ["+grep", "-ls"]  # 利用者の増分指定は保つ
    assert run_script(script, first) == first


def test_stock_settings_leaves_broken_input_alone(tmp_path):
    assert run_script(stock_settings_script(tmp_path), "{broken") == "{broken"


def test_work_windows_filters_only_t3_dead_packages_and_disables_workspace_history(tmp_path):
    """会社 Windows (is-work かつ windows) のみ、T3 Code で 100% 死に機能となる 2 パッケージの拡張読込を止め、他はすべて維持する。"""
    work_win = stock_settings_script(tmp_path, os_name="windows", username="tester")
    out = json.loads(run_script(work_win, ""))

    filtered_entries = [entry for entry in out["packages"] if isinstance(entry, dict)]
    assert len(filtered_entries) == 2
    assert {
        next(p for p in ("npm:pi-workspace-history@", "npm:@narumitw/pi-btw@") if entry["source"].startswith(p))
        for entry in filtered_entries
    } == {"npm:pi-workspace-history@", "npm:@narumitw/pi-btw@"}
    for entry in filtered_entries:
        assert entry["extensions"] == []

    # 生きている拡張パッケージは通常文字列のまま残る
    plain_pkgs = [entry for entry in out["packages"] if isinstance(entry, str)]
    for must_keep in (
        "npm:pi-show-token-rate@",
        "./local-packages/t3-usage-status",
        "./local-packages/pi-copilot-image-guard",
        "./local-packages/pi-worktree-trust",
        "npm:pi-subagents@",
        "npm:@gotgenes/pi-permission-system@",
        "npm:cc-safety-net@",
    ):
        assert any(p.startswith(must_keep) for p in plain_pkgs), must_keep

    # 二重防衛として workspaceHistory.enabled = false が補完され、利用者設定があれば温存される
    assert out["workspaceHistory"] == {"enabled": False}
    assert json.loads(run_script(work_win, json.dumps(out))) == out

    user_ws = {"workspaceHistory": {"enabled": True, "maxWorkspaces": 5}}
    merged_ws = json.loads(run_script(work_win, json.dumps(user_ws)))["workspaceHistory"]
    assert merged_ws == {"enabled": True, "maxWorkspaces": 5}

    # 自宅 Windows・会社 Linux・自宅 Linux では一切フィルタせず workspaceHistory も足さない
    for os_name, username in (
        ("windows", "applejxd"),
        ("linux", "tester"),
        ("linux", "applejxd"),
    ):
        other = stock_settings_script(tmp_path, os_name=os_name, username=username)
        other_out = json.loads(run_script(other, ""))
        assert all(isinstance(entry, str) for entry in other_out["packages"]), (os_name, username)
        assert "workspaceHistory" not in other_out, (os_name, username)






# --- packages ---------------------------------------------------------


def test_stock_packages_are_pinned_npm(tmp_path):
    pkgs = stock_packages(tmp_path)
    assert len(pkgs) == len(set(pkgs)) > 0
    for pkg in pkgs:
        # このリポジトリが配るローカル版 (home/dot_pi/agent/local-packages/ の下) だけが、npm 以外の指定
        if pkg in LOCAL_PACKAGES:
            continue
        assert re.fullmatch(r"npm:(@[a-z0-9._-]+/)?[a-z0-9._-]+@\d+\.\d+\.\d+", pkg), pkg


def test_stock_packages_include_background_btw_token_rate_and_workspace_history(tmp_path):
    pkgs = stock_packages(tmp_path)
    for prefix in NEW_PACKAGES:
        assert any(p.startswith(prefix) for p in pkgs), prefix


# --- Sol 専用システム指示の廃止 (CHG-0070) ---
# 配布先の一致と frontmatter の条件の検査は、配るものが無くなったので次の 2 本に置き換えた。


@pytest.mark.parametrize("os_name", ["linux", "windows"])  # linux は WSL を含む
def test_retired_sol_profile_extension_is_dropped_from_existing_settings(tmp_path, os_name):
    """配備済みの settings.json に残る旧 package は、個人の機の反映で外れる。"""
    old = "npm:@gigamori/pi-model-prompts@0.1.2"
    script = stock_settings_script(tmp_path, os_name, username="applejxd")
    out = json.loads(run_script(script, json.dumps({"packages": [old]})))
    assert not any("pi-model-prompts" in str(entry) for entry in out["packages"])


def test_retired_sol_profile_removal_deletes_only_that_file(tmp_path):
    """実物の撤去の定義を隔離先へ適用する。消えるのは配備済みの 1 ファイルだけ。"""
    # 除外に残ると撤去されない。OS やプロファイルの条件を問わず、除外の定義に置き場を書かないことで確かめる。
    # 実物の除外は .chezmoi.homeDir (隔離先ではなく実 HOME) を見るので、適用の入力には入れない。
    assert "model-prompts" not in (HOME_SRC / ".chezmoiignore.tmpl").read_text(encoding="utf-8")
    source, dest = tmp_path / "source", tmp_path / "dest"
    source.mkdir()
    shutil.copyfile(HOME_SRC / ".chezmoiremove", source / ".chezmoiremove")
    prompts = dest / ".pi" / "agent" / "model-prompts"
    retired = prompts / "sol-behavior.md"
    kept = [prompts / name for name in ("mine.md", "sol-behavior.md.off", "nested/sol-behavior.md")]
    for path in (retired, *kept):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(path.name, encoding="utf-8")
    config = tmp_path / "chezmoi.toml"
    config.touch()
    subprocess.run(
        [
            chezmoi_bin(),
            "--source", str(source),
            "--destination", str(dest),
            "--config", str(config),
            "--persistent-state", str(tmp_path / "state.boltdb"),
            "--cache", str(tmp_path / "cache"),
            "--no-tty",
            "apply",
            "--force",
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    assert not retired.exists()
    for path in kept:
        assert path.read_text(encoding="utf-8") == path.name, path


def test_stock_packages_exclude_plan_mode_and_goal():
    packages = (HOME_SRC / ".chezmoitemplates" / "pi-stock-packages").read_text(encoding="utf-8")
    for name in ("@narumitw/pi-plan-mode", "@narumitw/pi-goal"):
        assert not any(line.strip().startswith(f"npm:{name}@") for line in packages.splitlines()), name


def test_stock_packages_pi_workspace_history_replaces_pi_rewind_everywhere(tmp_path):
    """pi-workspace-history は版固定で 1 回だけ入り、アーカイブ済みの @ayulab/pi-rewind は入れない。"""
    for user in ("applejxd", "tester"):
        pkgs = stock_packages(tmp_path, user)
        hits = [p for p in pkgs if "pi-workspace-history" in p]
        assert hits == ["npm:pi-workspace-history@0.5.3"], (user, hits)
        assert not any("pi-rewind" in p for p in pkgs), (user, pkgs)


def test_stock_packages_pi_btw_is_pinned_once_on_every_machine(tmp_path):
    """pi-btw は版固定で 1 回だけ入る。is-work の真偽（tester=会社 PC・applejxd=家の機）に依らない。"""
    for user in ("applejxd", "tester"):
        hits = [p for p in stock_packages(tmp_path, user) if "pi-btw" in p]
        assert hits == ["npm:@narumitw/pi-btw@0.65.0"], (user, hits)


def test_stock_packages_pi_show_token_rate_is_pinned_once_on_every_machine(tmp_path):
    """pi-show-token-rate は版固定で 1 回だけ入る。is-work の真偽（tester=会社 PC・applejxd=家の機）に依らない。"""
    for user in ("applejxd", "tester"):
        hits = [p for p in stock_packages(tmp_path, user) if "pi-show-token-rate" in p]
        assert hits == ["npm:pi-show-token-rate@0.3.0"], (user, hits)


def test_pi_btw_config_is_not_deployed():
    """pi-btw の設定 (pi-btw.json) は配らない。拡張の既定のままにする。"""
    assert not list(HOME_SRC.rglob("*pi-btw.json*"))


def test_stock_packages_never_include_pi_web_access(tmp_path):
    """家の検索は自作の MCP (websearch) に揃えた。どの機でも pi-web-access は入れない。"""
    for user in ("applejxd", "tester"):
        assert not any("pi-web-access" in p for p in stock_packages(tmp_path, user)), user


def test_stock_packages_have_no_mcp_adapter_on_any_machine(tmp_path):
    """MCP は pi 組み込みの MCP に一本化した (2026-11-17)。pi-mcp-adapter は、会社 PC (is-work) にも入れない。"""
    for user in ("tester", "applejxd"):
        assert not any("pi-mcp-adapter" in p for p in stock_packages(tmp_path, user)), user


# --- MCP 設定 (~/.pi/agent/mcp.json) ---------------------------------------

MCP_MODIFY = HOME_SRC / "dot_pi" / "agent" / "modify_mcp.json.py.tmpl"
MCP_TARGET = ".pi/agent/mcp.json"


def mcp_script(tmp_path: Path, username: str) -> Path:
    script = tmp_path / f"modify_mcp_{username}.py"
    script.write_text(
        render(
            MCP_MODIFY.read_text(encoding="utf-8"),
            tmp_path,
            username=username,
        ),
        encoding="utf-8",
    )
    return script




def test_mcp_json_home_declares_websearch_and_keeps_user_servers(tmp_path):
    script = mcp_script(tmp_path, "applejxd")
    existing = {"mcpServers": {"mine": {"command": "x"}}, "autoEnableCodemode": False}
    out = json.loads(run_script(script, json.dumps(existing)))
    servers = out["mcpServers"]
    assert servers["mine"] == {"command": "x"}
    assert out["autoEnableCodemode"] is False
    web = servers["websearch"]
    assert web["command"] == "uv"
    assert web["args"][:3] == ["run", "--no-project", "--quiet"]
    assert web["args"][3].endswith("/.config/agents/websearch/mcp_server.py")
    assert not {"requires_env", "transport", "purpose", "clis", "pi_exposure"} & set(web)
    assert web["exposure"] == "direct"
    xs = servers["xsearch"]
    assert xs["command"] == "uv"
    assert xs["args"][:3] == ["run", "--no-project", "--quiet"]
    assert xs["args"][3].endswith("/.config/agents/xsearch/mcp_server.py")
    assert xs["exposure"] == "deferred"
    again = run_script(script, json.dumps(out))
    assert json.loads(again) == out


def test_mcp_json_work_pc_has_no_websearch_but_has_webfetch(tmp_path):
    out = json.loads(run_script(mcp_script(tmp_path, "tester"), ""))
    assert "websearch" not in out["mcpServers"]
    assert "xsearch" not in out["mcpServers"]
    assert "agentcore-websearch" in out["mcpServers"]
    fetch = out["mcpServers"]["webfetch"]
    assert fetch["command"] == "uvx"
    assert fetch["exposure"] == "direct"
    home = json.loads(run_script(mcp_script(tmp_path, "applejxd"), ""))
    assert "webfetch" not in home["mcpServers"]


def test_mcp_json_keeps_user_keys_of_declared_server_and_broken_input(tmp_path):
    script = mcp_script(tmp_path, "applejxd")
    existing = {
        "mcpServers": {
            "websearch": {"command": "old", "args": [], "env": {"A": "1"}, "exposure": "deferred"}
        }
    }
    web = json.loads(run_script(script, json.dumps(existing)))["mcpServers"]["websearch"]
    assert web["command"] == "uv"
    assert web["env"] == {"A": "1"}
    assert web["exposure"] == "deferred"
    assert run_script(script, "{broken") == "{broken"


# --- AGENTS.md --------------------------------------------------------


def test_stock_agents_md_has_no_harness_words(tmp_path):
    text = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path)
    assert "日本語" in text
    for word in HARNESS_WORDS:
        assert word not in text, word


@pytest.mark.parametrize("username", ["applejxd", "tester"])
def test_stock_agents_md_renders_the_four_handoff_rules(tmp_path, username):
    text = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path, username=username)
    section = text.split("## 確認（ask）と安全\n", 1)[1]
    lines = section.split("**ハンドオフ札（人間ゲートの手順案内）**:\n\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert len(lines) == 4
    markers = (
        ("最大 1 コードブロック", "今すぐ貼る"),
        ("外部待ちターン", "コードブロック禁止"),
        ("<PATH>", "`khron`", ".tmp/inbox/", "番号付き"),
        ("リポジトリ直下の `.tmp/inbox/`", "境界外か揮発領域"),
    )
    for index, (line, required) in enumerate(zip(lines, markers, strict=True), 1):
        assert line.startswith(f"{index}. ")
        assert all(marker in line for marker in required)
    assert all(word not in text for word in (*HARNESS_WORDS, "applejxd/dotfiles"))


def test_stock_agents_md_adds_the_tailnet_policy_only_on_personal_machines(tmp_path):
    """開発中の Web サービスを tailnet だけに公開する指示は、家の機 (is-work でない) にだけ足す。会社 PC には出さない。"""
    personal = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path, username="applejxd")
    work = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path, username="tester")
    section = personal.split("## 開発中の Web サービス\n", 1)[1].split("\n## ", 1)[0]
    for marker in (
        "tailscale status", "tailscale serve status", "上書きしない", "--https=8443",
        "127.0.0.1", "tailscale serve --bg <ポート>", "tailnet 内だけに公開",
        "`0.0.0.0` と `tailscale funnel` は利用者明示時のみ", "事前の確認・警告は要らない",
        "/mnt/c/Program Files/Tailscale/tailscale.exe", "curl.exe",
        "`off` を付けて解除", "`tailscale serve reset` は `status` で他の公開が無いと確認したときだけ",
    ):
        assert marker in section, marker
    assert "tailscale-serve" not in section
    assert "# 自宅の機だけの指示" in personal and "# 自宅の機だけの指示" not in work
    assert "tailscale" not in work.lower()
    assert personal.startswith(work.rstrip("\n"))  # 共通の指示は同じで、家の機は末尾に節を足すだけ
    for word in HARNESS_WORDS:
        assert word not in personal, word


@pytest.mark.parametrize("os_name", ["linux", "windows"])
@pytest.mark.parametrize("username", ["applejxd", "tester"])
def test_stock_agents_md_guides_roles_across_providers_and_guards_expensive_models(tmp_path, os_name, username):
    text = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path, os_name=os_name, username=username)
    provider_para = text.split("**プロバイダとモデル**:", 1)[1].splitlines()[0]
    for marker in (
        "親のプロバイダ（`github-copilot` 等）を問わず上記分担と各役の既定モデルを使い",
        "利用者がモデルを明示したときだけ優先",
        "超高額モデル（`fable`・`astra` 等）は利用者が明示したときだけ使う",
    ):
        assert marker in provider_para, marker
    assert "`claude-sonnet-5.6` → `claude-sonnet-5.5` → `gpt-6.2-sol`" in text
    assert "別系統の候補が尽きたら同系統で済ませず未監査として止める" in text


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_stock_agents_md_has_the_same_delegation_policy_at_home_and_work(tmp_path, os_name):
    """家・会社とも、単独の実装・調査を委譲でき、小さな変更でも影響に応じて監査する。"""
    template = "dot_pi/agent/AGENTS.md.tmpl"
    policy = []
    for username in ("applejxd", "tester"):
        text = render_file(template, tmp_path, os_name=os_name, username=username)
        section = text.split("## 委譲（サブエージェント）\n", 1)[1].split("\n## ", 1)[0]
        for marker in (
            "利用者の委譲禁止を優先して子を起動しない",
            "独立監査が必須なら未監査でコミットせず報告",
            "単純な検索は親が担当",
            "最初の編集前",
            "引き継ぎと再検証に見合う利点があれば 1 件でも `worker`",
            "未確定の設計・判断は親または `planner` で固めてから再判定",
            "計画・設計の依頼（`/plan` 含む）",
            "複数ファイルにまたがる方針・I/F・影響範囲を先に整理するとき",
            "重大な未決事項だけ親が先に確認",
            '読み取り専用の `planner`（`context: "fresh"`）',
            "計画だけの依頼は編集せず提示で止める",
            '方針の点検・セカンドオピニオンは `oracle`（`context: "fresh"`）',
            "互いの結果を待たずに進められる場合だけ",
            "1 worktree 1 書き手。依存する作業は順に起動",
            "問いが 1 件でも、複数モジュールの依存・挙動は `scout`、複数の一次資料の照合は `researcher`",
            "少数回の検索・公式資料 1 件で済めば親が調べる",
            "互換性・権限・安全に影響する変更は、数行でもコミット前に新しいコンテキストの読み取り専用 `reviewer` が独立監査",
            "資料の渡し方は共通指示「独立監査と権限境界」に従う",
            "契約に目的・範囲・禁止事項・読む資料・停止条件・検査コマンドを書く",
            "親は同じ検査を再実行",
            "`async: true` で起動して応答を終え、完了通知で再開",
            "再委譲は明示された場合だけ",
            "承認が要る操作（`chezmoi apply`・外部書き込み。`push` は deny）と秘密は子に任せない",
        ):
            assert marker in section
        assert text.count("## 独立監査と権限境界\n") == 1
        policy.append(section)
    assert policy[0] == policy[1]


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_stock_agents_md_guides_attachment_copy_through_cat_not_cp(tmp_path, os_name):
    """添付 (T3 / Orca) の複写は、確認なしで通る ``cat <元> > .tmp/<話題>/<名>`` へ誘導する。

    ``cp``・``mv``・``unzip`` は向きが unproven で確認待ちになる (docs/spec/agent-config-generation.md の
    「T3 / Orca 添付の取り込み」)。案内の前提 (添付の読取 allow・書込を許さないこと) は方針側で固定する。
    """
    template = "dot_pi/agent/AGENTS.md.tmpl"
    for username in ("applejxd", "tester"):
        text = render_file(template, tmp_path, os_name=os_name, username=username)
        assert text.count("`cat <元> > .tmp/<話題>/<名>`") == 1
        line = next(row for row in text.splitlines() if "`cat <元> > .tmp/<話題>/<名>`" in row)
        for marker in (
            "Orca・T3 の添付",
            "~/.t3/userdata/attachments/",
            "~/.orca/agent-session-attachments/",
            "例外として",
            "`cp`・`mv`・`unzip`",
            "300 秒",
        ):
            assert marker in line, marker
    permission = json.loads((HOME_SRC / ".chezmoitemplates" / "pi-permission-policy.json").read_text(encoding="utf-8"))["permission"]
    for pattern in ("~/.t3/userdata/attachments/*", "~/.orca/agent-session-attachments/*"):
        assert permission["external_directory_read"][pattern] == "allow"
        assert pattern not in permission["external_directory"]


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_stock_agents_md_includes_debug_stalemate_guidance_at_home_and_work(tmp_path, os_name):
    template = "dot_pi/agent/AGENTS.md.tmpl"
    personal = render_file(template, tmp_path, os_name=os_name, username="applejxd")
    work = render_file(template, tmp_path, os_name=os_name, username="tester")
    common = render(
        '{{ includeTemplate "agent-instructions-stock.md" . | trim }}\n',
        tmp_path,
        os_name=os_name,
        username="tester",
    )
    assert work == common  # 会社側にも共通節として含まれる
    heading = "## 複雑な不具合の修正が膠着したとき"
    for text in (personal, work):
        assert text.count(heading) == 1
        section = text.split(heading, 1)[1].split("\n## ", 1)[0]
        for marker in (
            "2 回",
            "新しい証拠",
            'subagent_agents({ agent: "oracle", agentScope: "user" })',
            "読み取り専用の Pi の子",
            "`Runner:` の行が無い",
            "確認できなければ起動しない",
            "確認を通った場合だけ",
            "`oracle` を 1 回だけ",
            "`async: true`",
            '`options.agentScope: "user"`',
            '`context: "fresh"`',
            "仮説を区別できる最小の実験",
            "承認待ち",
            "親がその実験を行い",
            "元の再現手順や回帰テストで確認する",
            "報告して止める",
        ):
            assert marker in section
        assert "Astra" not in section
        assert "capabilities: true" not in section  # 0.91.0 で `subagent` の action は廃止された
        assert 'subagent({ action' not in section
    home_only = personal.split("# 自宅の機だけの指示", 1)[1]
    assert heading not in home_only


def test_tailscale_serve_skill_is_removed_without_an_ignore_conflict(tmp_path):
    assert not (HOME_SRC / "dot_agents/skills/tailscale-serve").exists()
    target = ".agents/skills/tailscale-serve"
    assert target in lines((HOME_SRC / ".chezmoiremove").read_text(encoding="utf-8"))
    for username in ("tester", "applejxd"):
        ignored = lines(render_file(".chezmoiignore.tmpl", tmp_path, username=username))
        assert not {target, target + "/", target + "/**"} & set(ignored)


def test_stock_agents_md_preserves_commit_and_environment_guards(tmp_path):
    text = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path, os_name="windows", username="tester")
    for marker in (
        "`<type>(<scope>): <件名>` + 1〜3 行の要約", "未測定の見込み数値は書かない",
        "`git diff --cached` と `git diff` を両方確認", "対象ファイルのみ明示ステージ",
        "無関係な既存 stage を無断で混ぜたり解除しない", "`git commit` は `&&` で連結せず単独で実行",
        "`env` / `printenv` は権限で止まる", "python3 ~/.config/agents/env_check.py {names|show|get <変数名>}",
        "Windows では `python3` の代わりに `py -3`",
    ):
        assert marker in text, marker


def test_stock_agents_md_asks_for_absolute_cd_until_upstream_fix(tmp_path):
    """TEMP-REMOVE: pi-permission-system が cd 先の ~・変数を解決しない間の一時対処。上流が直ったら削除する。

    理由・撤去の条件は docs/spec/temporary-workarounds.md#pi-permission-system-の-cd-先の誤判定
    """
    text = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path)
    assert "`cd` は絶対パスで書く" in text
    assert "TEMP-REMOVE" in text
    doc = (ROOT / "docs" / "spec" / "temporary-workarounds.md").read_text(encoding="utf-8")
    assert "## pi-permission-system の cd 先の誤判定" in doc


def test_stock_agents_md_waits_in_turn_under_t3_until_upstream_fix(tmp_path):
    """TEMP-REMOVE: T3 Code 配下は idle 中の完了通知が失われうるので、同じターンで子を待つ。

    理由・撤去の条件は docs/spec/temporary-workarounds.md#t3-code-の-idle-中の完了通知の欠落
    """
    text = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path)
    line = next(row for row in text.splitlines() if "**例外（T3 Code のツールがあるセッション）**" in row)
    for marker in (
        "同じターン内で `subagent_wait` を呼ぶ",
        "全件そろえて進むなら `all: true`、完了順に処理するなら省く",
        '`subagent_status({ id, view: "transcript" })`',
        "子の質問には `subagent_reply`",
        "`forceTopLevelAsync` は外さない",
        "TEMP-REMOVE",
    ):
        assert marker in line, marker
    doc = (ROOT / "docs" / "spec" / "temporary-workarounds.md").read_text(encoding="utf-8")
    assert "## T3 Code の idle 中の完了通知の欠落" in doc


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_stock_agents_md_includes_anti_anchoring_and_sunk_cost_guidance_at_home_and_work(tmp_path, os_name):
    """家・会社とも、出発点への固着（アンカリング・サンクコスト）防止と確定仕様・不可逆制約の保護を共通節に含む。"""
    for username in ("applejxd", "tester"):
        text = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path, os_name=os_name, username=username)
        section = text.split("## 応答・書式・検証\n", 1)[1].split("\n## ", 1)[0]
        assert "出発点への固着（アンカリング・サンクコスト）防止" in section
        assert "探索の叩き台" in section
        assert "不可逆制約" in section
        assert "今ゼロから作るなら最適か" in section
        assert "仕様や手段が確定形で指定されたときは余計な別案を出さずそのまま従う" in section
        assert "個別箇所／共通設計・テンプレート・スキル／自動検査" in section


@pytest.mark.parametrize("os_name", ["linux", "windows"])
@pytest.mark.parametrize("profile", ["home", "work-copilot", "work-bedrock"])
def test_multi_lens_brainstorm_roster_switches_between_home_and_work_profiles(tmp_path, os_name, profile):
    """共通レンズと両バックエンドの割当は家・会社 Copilot・会社 Bedrock で切り替わる。"""
    import tomllib

    home = profile == "home"
    bedrock = profile == "work-bedrock"
    roster = tomllib.loads(render_file(
        "dot_agents/skills/multi-lens-brainstorm/roster.toml.tmpl",
        tmp_path,
        os_name=os_name,
        username="tester" if profile == "work-copilot" else "applejxd",
        data={"work": True, "work_pi_profile": "bedrock"} if bedrock else None,
    ))
    assert roster["profile"] == ("home" if home else "work")
    lens_ids = ["structure", "experience", "inversion"]
    assert [lens["id"] for lens in roster["lenses"]] == lens_ids
    for lens in roster["lenses"]:
        assert set(lens) == {"id", "label", "focus"}
        assert lens["label"] and lens["focus"]
    bedrock_experience = {
        "label": "体験・ドメイン・引き算",
        "focus": "利用者・開発者の認知負荷と暗黙の前提見直しの観点から、直感的な体験と既存要素の削減・単純化案を設計する",
    }

    t3_lenses = roster["t3"]["lenses"]
    assert [lens["id"] for lens in t3_lenses] == (lens_ids[:2] if bedrock else lens_ids)
    if home:
        expected_candidates = [
            [("pi", "github-copilot/claude-sonnet-5.6", {"thinking": "xhigh"})],
            [("pi", "github-copilot/gpt-6.2-sol", {"thinking": "xhigh"})],
            [("pi", "github-copilot/grok-4.7", {"thinking": "high"})],
        ]
    elif bedrock:
        expected_candidates = [
            [("pi", "amazon-bedrock/us.anthropic.claude-sonnet-5-5", {"thinking": "high"})],
            [("pi", "amazon-bedrock/us.openai.gpt-6.2-sol", {"thinking": "high"})],
        ]
    else:
        expected_candidates = [
            [("pi", "github-copilot/claude-sonnet-5.6", {"thinking": "xhigh"})],
            [("pi", "github-copilot/gpt-6.2-sol", {"thinking": "xhigh"})],
            [("pi", "github-copilot/gemini-4-carbon", {"thinking": "high"})],
        ]
    assert [
        [(c["provider"], c["model"], c["options"]) for c in lens["candidates"]] for lens in t3_lenses
    ] == expected_candidates
    for lens in t3_lenses:
        overrides = bedrock_experience if bedrock and lens["id"] == "experience" else {}
        assert {k: v for k, v in lens.items() if k not in {"id", "candidates"}} == overrides

    pi = roster["pi_subagents"]
    assert pi["default_provider"] == ("amazon-bedrock" if bedrock else "github-copilot")
    assert set(pi["providers"]) == ({"github-copilot"} if home else {"github-copilot", "amazon-bedrock"})
    copilot_lenses = pi["providers"]["github-copilot"]["lenses"]
    copilot_models = (
        ["claude-sonnet-5.6:xhigh", "gpt-6.2-sol:xhigh", "grok-4.7:high"]
        if home else ["claude-sonnet-5.6:xhigh", "gpt-6.2-sol:xhigh", "gemini-4-carbon:high"]
    )
    assert copilot_lenses == [
        {"id": ident, "model": f"github-copilot/{model}"}
        for ident, model in zip(lens_ids, copilot_models, strict=True)
    ]
    if not home:
        assert pi["providers"]["amazon-bedrock"]["lenses"] == [
            {"id": "structure", "model": "amazon-bedrock/us.anthropic.claude-sonnet-5-5:high"},
            {"id": "experience", "model": "amazon-bedrock/us.openai.gpt-6.2-sol:high", **bedrock_experience},
        ]


def test_project_scope_forbids_dotfiles_issues_prs_on_work_profile_without_polluting_global_instructions(tmp_path):
    """applejxd/dotfiles の Issue・PR 禁止はプロジェクト指示だけに置き、グローバル指示には混ぜない。"""
    assert not (HOME_SRC / ".chezmoitemplates" / "agent-instructions-work.md").exists()
    for username, data in (("applejxd", None), ("tester", None), ("applejxd", {"work": True})):
        global_pi = render_file("dot_pi/agent/AGENTS.md.tmpl", tmp_path, username=username, data=data)
        assert "applejxd/dotfiles" not in global_pi
        assert "# 会社の機だけの指示" not in global_pi
    claude_md = (HOME_SRC / "dot_claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert "applejxd/dotfiles" not in claude_md

    repo_agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    for marker in (
        "applejxd/dotfiles", "会社プロファイルの機", 'includeTemplate "is-work"',
        "git worktree add", "tachy pr --dry-run", "tachy cleanup --worktrees",
        ".agents/skills/dotfiles-ops/SKILL.md",
    ):
        assert marker in repo_agents, marker
    skill = (ROOT / ".agents/skills/dotfiles-ops/SKILL.md").read_text(encoding="utf-8")
    assert "../../../AGENTS.md#ai-worktree-の運用" in skill


# --- permission-system の設定 ------------------------------------------

PERMISSION_POLICY = HOME_SRC / ".chezmoitemplates" / "pi-permission-policy.json"
PERMISSION_MODIFY = (
    HOME_SRC
    / "dot_pi"
    / "agent"
    / "extensions"
    / "pi-permission-system"
    / "modify_config.json.py.tmpl"
)
RUNTIME_KEYS = (
    "debugLog",
    "permissionReviewLog",
    "doublePressToConfirm",
    "promptNotifications",
)


def permission_script(tmp_path: Path, *, os_name: str = "linux") -> Path:
    script = tmp_path / f"modify_permission_{os_name}.py"
    script.write_text(
        render((PERMISSION_MODIFY).read_text(encoding="utf-8"), tmp_path, os_name=os_name),
        encoding="utf-8",
    )
    return script


def policy() -> dict:
    return json.loads(PERMISSION_POLICY.read_text(encoding="utf-8"))


def test_permission_config_from_empty_input_has_policy_and_runtime_defaults(tmp_path):
    out = json.loads(run_script(permission_script(tmp_path), ""))
    assert out["permission"] == policy()["permission"]
    assert out["commandEffects"] == policy()["commandEffects"]
    assert "yoloMode" not in out  # 45.0.0 (#1118) で廃止。auto-approve はセッション単位のため設定ファイルに書かない
    assert out["debugLog"] is False
    assert out["permissionReviewLog"] is True
    assert out["doublePressToConfirm"] is True
    assert out["promptNotifications"] == ["bell"]  # 承認待ちの BEL (Zed・Orca の通知)
    assert out["promptTimeoutMs"] == 300000  # 誰も答えない確認は、5 分で拒否して先へ進む (離席中に止まらない)


def test_permission_config_keeps_runtime_values_and_replaces_policy(tmp_path):
    script = permission_script(tmp_path)
    existing = {
        "yoloMode": True,
        "debugLog": True,
        "permissionReviewLog": False,
        "doublePressToConfirm": False,
        "promptNotifications": ["osc777"],
        "promptTimeoutMs": 60000,
        "shellTools": {"exec_command": {"commandArgument": "cmd"}},
        "permission": {"*": "allow", "bash": "allow"},
    }
    out = json.loads(run_script(script, json.dumps(existing)))
    assert "yoloMode" not in out  # 既存ファイルに残っていた廃止キーは警告防止のため自動除去する
    for key in (*RUNTIME_KEYS, "promptTimeoutMs"):
        assert out[key] == existing[key], key
    # shellTools はマージ: 利用者が足した項目を保ち、リポジトリの bg_run を入れる
    assert out["shellTools"] == {**existing["shellTools"], **policy()["shellTools"]}
    assert out["permission"] == policy()["permission"]  # 手で緩めた値は戻る


def test_permission_config_strips_retired_yolo_mode_false(tmp_path):
    """45.0.0 以前の既定で書かれていた yoloMode: false も、no longer read 警告を防ぐため除去する。"""
    out = json.loads(run_script(permission_script(tmp_path), json.dumps({"yoloMode": False, "debugLog": True})))
    assert "yoloMode" not in out
    assert out["debugLog"] is True


def test_permission_config_shell_tools_bg_run_replaces_hand_edit(tmp_path):
    existing = {"shellTools": {"bg_run": {"commandArgument": "cmd"}}}
    out = json.loads(run_script(permission_script(tmp_path), json.dumps(existing)))
    assert out["shellTools"]["bg_run"] == {"commandArgument": "command", "workdirArgument": "cwd"}


def test_permission_config_from_empty_input_has_shell_tools(tmp_path):
    out = json.loads(run_script(permission_script(tmp_path), ""))
    assert out["shellTools"] == policy()["shellTools"]
    assert out["shellTools"]["bg_run"] == {"commandArgument": "command", "workdirArgument": "cwd"}


def test_permission_config_is_idempotent(tmp_path):
    script = permission_script(tmp_path)
    first = run_script(script, "")
    assert run_script(script, first) == first


def test_permission_config_leaves_broken_input_alone(tmp_path):
    script = permission_script(tmp_path)
    assert run_script(script, "{broken") == "{broken"
    assert run_script(script, "[1]") == "[1]"


@pytest.mark.parametrize("os_name", ["linux", "darwin"])
def test_permission_config_non_windows_has_no_python3_deny(tmp_path, os_name):
    """Linux / macOS の生成 config.json には素の python3 deny を一切含めない。"""
    out = json.loads(run_script(permission_script(tmp_path, os_name=os_name), ""))
    bash = out["permission"]["bash"]
    assert "python3" not in bash and "python3 *" not in bash
    assert out["permission"] == policy()["permission"]


def test_permission_config_windows_injects_python3_deny_after_catchall(tmp_path):
    """Windows の生成 config.json にだけ素の python3 / python3 * の回避誘導付き deny を注入する。"""
    out = json.loads(run_script(permission_script(tmp_path, os_name="windows"), ""))
    bash = out["permission"]["bash"]
    keys = list(bash)
    assert keys[0] == "*" and bash["*"] == "allow"
    assert keys[1:3] == ["python3", "python3 *"]
    for pat in ("python3", "python3 *"):
        rule = bash[pat]
        assert isinstance(rule, dict) and rule["action"] == "deny"
        assert "py -3" in rule["reason"] and "uv run --no-project python" in rule["reason"]
    # 既存の個別ルール（python3 -m pip install* など）は後ろに保たれる
    assert keys.index("python3 -m pip install*") > keys.index("python3 *")
    # 他の面はポリシー正本と同一
    for surface, val in policy()["permission"].items():
        if surface != "bash":
            assert out["permission"][surface] == val, surface
    # 冪等性も保つ
    second = run_script(permission_script(tmp_path, os_name="windows"), json.dumps(out))
    assert json.loads(second) == out


def test_permission_policy_does_not_carry_runtime_keys():
    """実行時の値 (debugLog など) はリポジトリの方針に含めず、拡張の既定や config.local.json に委ねる。"""
    assert set(policy()) <= {"permission", "shellTools", "commandEffects"}


def test_permission_explain_local_package_is_wired_and_patched():
    """ask の説明 (押下式) のローカル版。上流 0.1.1 を取り込み、3 つの改変だけを加えた。配線・設定・改変の有無を固定する。
    権限を持たないことは、ソースの監査 (docs/research/agents/ask-auto-judge-evaluation-2026-11.md) の範囲で、この試験は証明しない。"""
    packages = (ROOT / "home" / ".chezmoitemplates" / "pi-stock-packages").read_text(encoding="utf-8").splitlines()
    assert "./local-packages/pi-permission-explain" in packages
    # npm 版と二重に入れない (同じ拡張が 2 回読み込まれる)
    assert not [p for p in packages if p.startswith("npm:pi-permission-explain")]
    pkg_dir = ROOT / "home" / "dot_pi" / "agent" / "local-packages" / "pi-permission-explain"
    meta = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))
    assert meta["pi"]["extensions"] == ["./src/index.ts"]
    assert "dependencies" not in meta  # 本体が提供するものを同梱しない (pi の docs)
    assert (pkg_dir / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")
    src = (pkg_dir / "src" / "index.ts").read_text(encoding="utf-8")
    # 出典と、上流 0.1.1 の src/index.ts の sha256 が、ファイルの先頭に残っている
    assert "5fb67a86b3d06e62e4402d20d69f5217791502457c9956c3a2a4c15eb875ae04" in src
    # 改変 1: 説明キーを consume しない (ダイアログへ通し、未回答の時計を止める)
    assert "consume: true" not in src
    # 改変 2: 説明は日本語
    assert "日本語の 1 文" in src and "You explain, in one sentence" not in src
    # 説明は軽いモデルで足りる。セッションの重いモデルを毎回呼ばない。機の種類 (is-work) でプロバイダを切り替える:
    # 会社 PC (tester) は Bedrock、家の機 (applejxd) は Copilot (テンプレートの描画は test_permission_explain_model_follows_the_machine)
    # 説明は判定役ではない。authorizerChain には載せない (方針ファイルの確認だけ)
    assert "authorizerChain" not in policy()


@pytest.mark.parametrize(("os_name", "wired"), [("linux", True), ("darwin", False), ("windows", False)])
def test_sandbox_toggle_local_package_is_wired_on_linux_only(tmp_path, os_name, wired):
    """囲いをセッション途中で切り替える /sandbox 拡張。囲い (bwrap・pib-shell) が Linux だけなので配備も Linux だけ。
    Linux では tool_call 境界ガードと permissions:ready 購読が先に働くよう permission-system より前に置く。"""
    text = render('{{ includeTemplate "pi-stock-packages" . }}', tmp_path, os_name=os_name)
    packages = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    assert ("./local-packages/pi-sandbox-toggle" in packages) is wired
    if wired:
        perm_idx = next(i for i, p in enumerate(packages) if p.startswith("npm:@gotgenes/pi-permission-system@"))
        assert packages.index("./local-packages/pi-sandbox-toggle") < perm_idx
    assert len(packages) == len(set(packages))


def test_permission_config_wires_pi_sandbox_authorizer_on_linux_only(tmp_path):
    """Linux だけ authorizerChain に pi-sandbox を入れ、利用者が追加した他のリンクは保つ。非 Linux では unregistered 警告防止のため外す。"""
    linux_script = permission_script(tmp_path, os_name="linux")
    out_empty = json.loads(run_script(linux_script, ""))
    assert out_empty["authorizerChain"] == ["pi-sandbox"]
    out_custom = json.loads(run_script(linux_script, json.dumps({"authorizerChain": ["custom-link", "pi-sandbox"]})))
    assert out_custom["authorizerChain"] == ["pi-sandbox", "custom-link"]
    assert json.loads(run_script(linux_script, json.dumps(out_custom))) == out_custom

    for non_linux in ("darwin", "windows"):
        other_script = permission_script(tmp_path, os_name=non_linux)
        assert "authorizerChain" not in json.loads(run_script(other_script, ""))
        cleaned = json.loads(run_script(other_script, json.dumps({"authorizerChain": ["pi-sandbox"]})))
        assert "authorizerChain" not in cleaned
        kept = json.loads(run_script(other_script, json.dumps({"authorizerChain": ["pi-sandbox", "custom-link"]})))
        assert kept["authorizerChain"] == ["custom-link"]


def test_t3_usage_status_line_is_unconditional_in_the_stock_packages_template():
    """T3 Code に費用とキャッシュヒット率を出す拡張は OS を問わない。
    pi-stock-packages の条件の外に 1 回だけ置く (chezmoi が無くても確かめる)。"""
    depth = 0
    hits = []
    for line in (ROOT / "home" / ".chezmoitemplates" / "pi-stock-packages").read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text.startswith(("{{ if", "{{- if")):
            depth += 1
        if text == "./local-packages/t3-usage-status":
            hits.append(depth)
        if text.startswith(("{{ end", "{{- end")) or "{{ end -}}" in text:
            depth -= 1
    assert hits == [0]


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
def test_t3_usage_status_local_package_is_wired_on_every_os(tmp_path, os_name):
    text = render('{{ includeTemplate "pi-stock-packages" . }}', tmp_path, os_name=os_name)
    packages = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    assert packages.count("./local-packages/t3-usage-status") == 1
    assert len(packages) == len(set(packages))


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
@pytest.mark.parametrize("username", ["applejxd", "tester"])
def test_copilot_image_guard_local_package_is_wired_everywhere(tmp_path, os_name, username):
    text = render('{{ includeTemplate "pi-stock-packages" . }}', tmp_path, os_name=os_name, username=username)
    assert text.splitlines().count("./local-packages/pi-copilot-image-guard") == 1
    package = HOME_SRC / "dot_pi" / "agent" / "local-packages" / "pi-copilot-image-guard"
    manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
    assert manifest["pi"]["extensions"] == ["./src/index.js"]
    assert (package / "src" / "index.js").is_file()
    assert "dependencies" not in manifest


@pytest.mark.parametrize("os_name", ["linux", "darwin", "windows"])
@pytest.mark.parametrize("username", ["applejxd", "tester"])
def test_worktree_trust_local_package_is_wired_everywhere(tmp_path, os_name, username):
    text = render('{{ includeTemplate "pi-stock-packages" . }}', tmp_path, os_name=os_name, username=username)
    assert text.splitlines().count("./local-packages/pi-worktree-trust") == 1
    package = HOME_SRC / "dot_pi" / "agent" / "local-packages" / "pi-worktree-trust"
    manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
    assert manifest["pi"]["extensions"] == ["./src/index.js"]
    assert (package / "src" / "index.js").is_file()
    assert "dependencies" not in manifest


def test_sandbox_toggle_is_never_a_tool_the_model_can_call():
    """切り替えは利用者が打った /sandbox だけ。モデルが呼べる道具 (registerTool) を登録すると、プロンプトの注入から囲いを外せてしまう。"""
    src = (ROOT / "home" / "dot_pi" / "agent" / "local-packages" / "pi-sandbox-toggle" / "src" / "index.ts").read_text(encoding="utf-8")
    assert "registerTool" not in src
    assert "registerCommand(\"sandbox\"" in src


def test_permission_explain_model_follows_the_machine(tmp_path):
    """説明のモデルは設定ファイル (テンプレート) で、is-work により切り替わる。キーは常に Ctrl+E (単独の y・enter にしない)。"""
    name = "dot_pi/agent/extensions/permission-explain/config.json.tmpl"
    work = json.loads(render_file(name, tmp_path, username="tester"))
    home = json.loads(render_file(name, tmp_path, username="applejxd"))
    assert work == {"key": "ctrl+e", "model": "amazon-bedrock/us.anthropic.claude-haiku-5-5"}
    assert home == {"key": "ctrl+e", "model": "github-copilot/claude-haiku-5.5"}


def _explain_load_config(tmp_path, base, local, script=None):
    """ローカル版を node で実際に動かす (pi の 2 つのパッケージは、最小の代役に差し替える)。script が無ければ loadConfig の結果を返す。"""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node が無い")
    agent = tmp_path / "agent"
    cfg_dir = agent / "extensions" / "permission-explain"
    cfg_dir.mkdir(parents=True)
    if base is not None:
        (cfg_dir / "config.json").write_text(base, encoding="utf-8")
    if local is not None:
        (cfg_dir / "config.local.json").write_text(local, encoding="utf-8")
    work = tmp_path / "work"
    for pkg, body in {
        "pi-coding-agent": "export const getAgentDir = () => process.env.PI_AGENT_DIR;\n",
        "pi-tui": (
            "export const isKeyRelease = () => false; export const isKeyRepeat = () => false; "
            "export const matchesKey = (data, key) => data === key;\n"
        ),
    }.items():
        d = work / "node_modules" / "@earendil-works" / pkg
        d.mkdir(parents=True)
        manifest = {"name": f"@earendil-works/{pkg}", "type": "module", "exports": "./index.js"}
        (d / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
        (d / "index.js").write_text(body, encoding="utf-8")
    src = ROOT / "home" / "dot_pi" / "agent" / "local-packages" / "pi-permission-explain" / "src" / "index.ts"
    shutil.copy(src, work / "index.ts")
    (work / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    # 実行者の環境 (NODE_OPTIONS の preload など) を引き継がない
    env = {k: v for k, v in os.environ.items() if not k.startswith("NODE_")}
    env["PI_AGENT_DIR"] = str(agent)
    probe = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", "-e", "0"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    if probe.returncode != 0:
        pytest.skip("この node は TypeScript の型の除去 (--experimental-strip-types) を使えない")
    proc = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", "-e",
         script or "import('./index.ts').then(m => console.log(JSON.stringify(m.__loadConfigForTest())))"],
        cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


_EXPLAIN_NOTIFICATIONS_SCRIPT = """
import('./index.ts').then((m) => {
  const handlers = {}; const events = {}; const notes = []; let input;
  m.default({ on: (n, h) => { handlers[n] = h; }, events: { on: (n, h) => { events[n] = h; } } });
  const ctx = {
    hasUI: true, mode: 'tui', model: undefined, signal: undefined,
    ui: { notify: (msg) => notes.push(msg), setWidget() {}, onTerminalInput: (cb) => { input = cb; return () => {}; } },
    modelRegistry: { find: () => undefined, hasConfiguredAuth: () => false, complete: async () => { throw new Error('x'); } },
  };
  handlers.session_start({}, ctx);
  events['permissions:ui_prompt']({
    requestId: 'r1', surface: 'bash', value: 'ls', request: { surface: 'bash', toolName: 'bash', value: 'ls' },
  });
  input('ctrl+e');
  console.log(JSON.stringify(notes));
});
"""


def test_permission_explain_local_config_overrides_only_the_model(tmp_path):
    """管理外の config.local.json (このマシンだけの上書き) は、model だけを上書きできる。
    key は上書きできない (単独の y・enter で承認に届くため)。"""
    base = '{"key": "ctrl+e", "model": "github-copilot/claude-haiku-5.5"}'
    # 上書きなし
    got = _explain_load_config(tmp_path / "a", base, None)
    assert got == {"config": {"key": "ctrl+e", "model": "github-copilot/claude-haiku-5.5"}}
    # model の上書き。key は config.json のまま
    got = _explain_load_config(tmp_path / "b", base, '{"model": "amazon-bedrock/us.anthropic.claude-haiku-5-5"}')
    assert got == {"config": {"key": "ctrl+e", "model": "amazon-bedrock/us.anthropic.claude-haiku-5-5"}}
    # key を書いても無視して警告する
    got = _explain_load_config(tmp_path / "c", base, '{"key": "y", "model": "x/y"}')
    assert got["config"] == {"key": "ctrl+e", "model": "x/y"}
    assert "key は上書きできない" in got["error"]
    # 壊れたローカルの設定は無視して警告する (config.json の値は保つ)
    got = _explain_load_config(tmp_path / "d", base, "{broken")
    assert got["config"] == {"key": "ctrl+e", "model": "github-copilot/claude-haiku-5.5"}
    assert "config.local.json" in got["error"]
    # config.json が壊れていても、ローカルの model は効く
    got = _explain_load_config(tmp_path / "e", "{broken", '{"model": "x/y"}')
    assert got["config"] == {"model": "x/y"}
    assert "config.json" in got["error"]
    # 不正な model (null・数値・配列・空・空白) は、値を出さずに警告し、config.json の値を保つ
    for i, bad in enumerate(['null', '3', '["a"]', '""', '"   "']):
        got = _explain_load_config(tmp_path / f"m{i}", base, f'{{"model": {bad}}}')
        assert got["config"] == {"key": "ctrl+e", "model": "github-copilot/claude-haiku-5.5"}, bad
        assert "model は空でない文字列にする" in got["error"], bad
    # 警告に、絶対パス・入力の断片 (秘密の目印) を出さない
    got = _explain_load_config(tmp_path / "leak", base, '{"model": "x/y", "SECRET-MARK-123": ')
    assert "SECRET-MARK-123" not in got["error"]
    assert str(tmp_path) not in got["error"]
    assert "JSON として読めない" in got["error"]


def test_permission_explain_notifications_never_show_config_values(tmp_path):
    """拡張を実際に動かして、通知 (設定の警告・モデル未解決・key の不正) に、設定の値 (絶対パス・秘密の目印) を出さない。"""
    secret = "/home/alice/SECRET-MARK-123"
    base = json.dumps({"key": "control+" + secret, "model": "github-copilot/claude-haiku-5.5"})
    local = json.dumps({"model": secret})
    notes = _explain_load_config(tmp_path, base, local, script=_EXPLAIN_NOTIFICATIONS_SCRIPT)
    text = "\n".join(notes)
    assert "SECRET-MARK-123" not in text and "/home/alice" not in text and str(tmp_path) not in text
    # 3 つの経路が、実際に通知を出した: key の不正・設定のモデルが見つからない (説明キーを押した)
    assert any("key" in n for n in notes) and any("モデルが見つからない" in n for n in notes), notes


def test_permission_explain_local_config_example_is_valid():
    example = ROOT / "home" / "dot_pi" / "agent" / "extensions" / "permission-explain" / "config.local.json.example"
    ex = json.loads(example.read_text(encoding="utf-8"))
    assert set(ex) == {"model"}


def test_permission_policy_matches_the_contract():
    perm = policy()["permission"]
    for tool in ("write", "edit"):
        assert perm[tool] == "allow", tool
    for tool in ("read", "grep", "find", "ls"):
        assert isinstance(perm[tool], dict) and perm[tool]["*"] == "allow", tool
        assert perm[tool]["~/.t3/userdata/secrets/files"]["action"] == "deny", tool
        assert perm[tool]["~/.t3/userdata/secrets/files/*"]["action"] == "deny", tool
    # YOLO を切る前提。bash は既定 allow で、止めるものだけを後ろの規則で決める (個別の判定は test_pi_permission_decisions.py の表)
    assert perm["bash"]["*"] == "allow"
    assert next(iter(perm["bash"])) == "*"  # 後勝ち: 既定を先頭に置く
    # 読み書きを事前許可する範囲だけを固定する。既定値と例外の順は
    # test_pi_permission_decisions.py のエンジン不要の順序検査で守る。
    assert {k for k, v in perm["external_directory"].items() if v == "allow"} == {
        "/tmp/*", "~/AppData/Local/Temp/*",
    }
    # 読み取りだけの許可リスト (pi 自身のディレクトリと Orca の貼り付け画像・添付ファイル)。広い許可 ("*": allow) にはしない
    read = perm["external_directory_read"]
    assert "*" not in read and "~/.pi/agent/extensions/*" in read
    assert "~/.pi/agent/local-packages/*" in read and "~/.pi/agent/local-packages" in read
    assert "~/.pi/agent/bin/*" not in read and "~/.pi/agent/bin" not in read
    for parent in ("~/.pi/agent/agents", "~/.pi/agent/skills", "~/.pi/agent/local-packages"):
        assert read[parent] == "allow", parent
    assert "~/.pi/agent/extensions" not in read, "extensions 親ディレクトリの allow は grep -r による logs 再帰読取を許すため置かない"
    # 添付、セッションとログの拒否、子の出力だけの例外は test_pi_permission_decisions.py の静的検査で守る。
    assert perm["mcp"]["*"] == "ask"
    assert perm["skill"]["*"] == "allow"

    def action(value):
        return value["action"] if isinstance(value, dict) else value

    bash = {k: action(v) for k, v in perm["bash"].items()}
    for denied in (
        "sudo *",
        "git push*",
        "sh",
        "bash",
        "printenv",
        "gh *auth token*",
        "gt *auth *token*",
        "gt secret *",
        "gt -* secret *",
        "gt *runner *token*",
        "gt *api *registration-token*",
        "gt *webhook *--reveal-url*",
        "bw get*",
        "op read*",
        "chezmoi *apply*",
        "chezmoi *update*",
        "git -C * config *",
        "git -C * config *--no-*",
    ):
        assert bash[denied] == "deny", denied
    # rm -rf の一律 deny は置かない (cc-safety-net が対象で判定する。2.0% の誤 deny を避ける)
    assert not any(k.startswith("rm ") for k in bash)
    # グローバル方針に素の python3 deny を置かない（Windows のみテンプレート側で注入）
    assert "python3" not in bash and "python3 *" not in bash
    for asked in (
        "gh *pr create*",
        "gt *pr create*",
        "gt *auth login*",
        "gt *api *-X*",
        "git rebase*",
        "git -C * rebase*",
        "npm publish*",
        "ssh *",
    ):
        assert bash[asked] == "ask", asked
    path = perm["path"]
    assert next(iter(path)) == "*" and path["*"] == "allow"  # 後勝ち: 全許可を先頭に置く
    keys = list(path)
    # 後続の順序検査で拒否も確認する規則はここに重ねない。
    for denied in (
        "~/.aws/*",
        "~/.gnupg/*",
        "~/.netrc",
        "~/.config/gh/*",
        "~/.config/gitea-cli/*",
        "~/AppData/Local/gitea-cli/*",
        "~/Library/Application Support/gitea-cli/*",
        "~/.config/agents/websearch-keys.json",
        "~/.grok/*",
        "~/.t3/userdata/secrets/*",
    ):
        assert action(path[denied]) == "deny", denied
    assert path["~/.t3/userdata/secrets/files/*"] == "ask"
    files_idx = keys.index("~/.t3/userdata/secrets/files/*")
    assert files_idx > keys.index("~/.t3/userdata/secrets/*")
    for later in (
        "*/.t3/userdata/secrets/files/../*",
        "*/.t3/userdata/secrets/files/..",
        "*/.t3/userdata/secrets/files/*/../*",
        "*/.t3/userdata/secrets/files/*/..",
        "~/.t3/userdata/secrets/*.bin",
        "*.env",
        "*.env.*",
        "*.pem",
        "~/.ssh/*",
    ):
        assert action(path[later]) == "deny", later
        assert keys.index(later) > files_idx, later
    # 入れる拡張の自分のツールと、pi 組み込みの tool_search は、毎回の確認を出さない (子の起動・ToDo・利用者への質問・ツールの検索)
    for tool in (
        "todo",
        "ask_user_question",
        "subagent",
        "subagent_agents",
        "subagent_status",
        "subagent_steer",
        "subagent_resume",
        "subagent_stop",
        "subagent_wait",
        "subagent_reply",
        "subagent_workflow",
        "tool_search",  # pi 組み込み。tool を宣言するだけで、宣言された各ツールの呼び出しは個別の規則で判定される
        "list_mcp_resources",  # pi 組み込み。読み取り専用の一覧 (資源のメタデータだけ)。本文を読む read_mcp_resource は ask のまま
        "list_mcp_resource_templates",  # 同上
        "bg_status",
        "bg_kill",
        "subagent_launch",  # ワークフローの子の起動 (当面は allow。docs の「subagent_launch は allow」)
        "contact_supervisor",
        "intercom",
        "structured_output",
        "subagent_command",
    ):
        assert perm[tool] == "allow", tool
    for retired_tool in ("plan_mode_question", "plan_mode_complete", "goal_complete", "goal_blocked", "goal_wait"):
        assert retired_tool not in perm, retired_tool
    # 本文を読む・スクリプトを走らせる組み込みの MCP 周りのツールは、個別の規則を置かず、既定の ask に落とす
    assert perm["*"] == "ask"
    for ask_tool in ("read_mcp_resource", "codemode"):
        assert ask_tool not in perm, ask_tool
    assert "bg_run" not in perm  # bg_run は shellTools で bash と同じ判定に通す (allow にしない)
    assert path["*.env.example"] == "allow"
    assert keys.index("*.env.example") > keys.index("*.env.*")  # 例外は deny より後


def _check_state_map(value, where: str) -> None:
    states = {"allow", "deny", "ask"}
    if isinstance(value, str):
        assert value in states, where
        return
    assert isinstance(value, dict) and value, where
    for pattern, act in value.items():
        assert pattern, where
        if isinstance(act, dict):
            assert set(act) <= {"action", "reason"} and act.get("action") == "deny", (
                where,
                pattern,
            )
            assert isinstance(act.get("reason", ""), str) and len(act.get("reason", "")) <= 500
        else:
            assert act in states, (where, pattern)


def test_every_deny_rule_carries_a_reason():
    """deny は、エージェントが「なぜ拒否され、代わりに何をすべきか」を読めるよう、理由をつける (ask には理由の仕組みが無い)。"""
    missing = []
    for surface, value in policy()["permission"].items():
        if isinstance(value, str):
            assert value != "deny", f"{surface} が理由のない単一の deny"
            continue
        for pattern, act in value.items():
            denied = act == "deny" or (isinstance(act, dict) and act.get("action") == "deny")
            if denied and not (isinstance(act, dict) and act.get("reason", "").strip()):
                missing.append((surface, pattern))
    assert not missing, f"理由のない deny: {missing}"


def _check_command_effects_value(value) -> None:
    """permissions.schema.json の effects 定義 (read / write またはその配列。空配列 [] はファイル非接触)。"""
    if isinstance(value, str):
        assert value in ("read", "write"), value
    else:
        assert isinstance(value, list) and len(value) <= 1000, value
        assert all(item in ("read", "write") for item in value), value


def _check_command_effects_entry(entry: dict) -> None:
    assert isinstance(entry, dict), entry
    assert set(entry) <= {"effects", "unlessOption", "subcommands"}, entry
    if "effects" in entry:
        _check_command_effects_value(entry["effects"])
    for stem in entry.get("unlessOption", []):
        assert re.fullmatch(r"-{1,2}[^-=\s][^=\s]*", stem), stem
    for sub, target in entry.get("subcommands", {}).items():
        assert re.fullmatch(r"[^-\s]\S*", sub), sub
        if isinstance(target, dict):
            _check_command_effects_entry(target)
        else:
            _check_command_effects_value(target)


def test_permission_policy_structure():
    """同梱のスキーマ (permissions.schema.json) の要点を、外部の依存なしで検査する。"""
    data = policy()
    for key, value in data["permission"].items():
        _check_state_map(value, key)
    for cmd, entry in data["commandEffects"].items():
        assert "/" not in cmd and "\\" not in cmd and " " not in cmd
        _check_command_effects_entry(entry)


def test_permission_policy_validates_against_bundled_schema(tmp_path):
    """環境変数 PI_PERMISSION_SCHEMA に permissions.schema.json のパスがあり、jsonschema が使えるときだけ全検査する。"""
    schema_path = os.environ.get("PI_PERMISSION_SCHEMA")
    if not schema_path:
        pytest.skip("PI_PERMISSION_SCHEMA is not set")
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    out = json.loads(run_script(permission_script(tmp_path), ""))
    jsonschema.validate(out, schema)


# --- プロンプトテンプレート (/fleet・/stepback) と静的な設定 --------------------------

PROMPTS = HOME_SRC / "dot_pi" / "agent" / "prompts"
# stock の pi に無いもの (自作ハーネスのツール・役割・起動)。/fleet・/stepback が指示してはならない
HARNESS_ONLY = ("guarded_task", "guarded_", "pis ", "--role", "フルガード", "kcage", "bypass")


def test_fleet_prompt_instructs_the_subagent_tool_not_the_harness():
    """pi の道具は subagent (pi-subagents)。自作ハーネスの guarded_task・pis の指示が残ると、存在しない道具を呼ばせる。"""
    text = (PROMPTS / "fleet.md").read_text(encoding="utf-8")
    assert "$ARGUMENTS" in text and text.startswith("---\n")
    opening = text.split("$ARGUMENTS", 1)[0]
    assert "この呼び出しや監査の条件より禁止を優先し、子を起動しない" in opening
    assert "別の規則で独立監査が必須なら、省略してコミットせず" in opening
    for word in HARNESS_ONLY:
        assert word not in text, word

    # 手順の自然文は固定しない。実際に使う道具と Git の復旧手段を本文で確認する。
    body = text.split("$ARGUMENTS", 1)[1]
    for marker in ("subagent(", "worktree", "git merge --abort", "bg_run", "wake_on"):
        assert marker in body, marker


def test_fleet_prompt_keeps_integration_concurrency_and_verification_contracts():
    """取り込みの前提・並列度の上限・検査の担当と回数を該当の節で守る。"""
    text = (PROMPTS / "fleet.md").read_text(encoding="utf-8")
    _, *parts = re.split(r"^## (.+)\n", text, flags=re.MULTILINE)
    sections = {heading.split(". ", 1)[0]: body for heading, body in zip(parts[::2], parts[1::2], strict=True)}
    contracts = (
        ("3", r"統合用の枝を先に[^。\n]*切る", "作業の枝より先に統合用の枝を切る"),
        ("3", r"取り込む前に[、\s]*統合用の worktree が clean", "取り込み前に clean を確認する"),
        ("3", r"履歴を書き換える操作は[^。\n]*使わない", "履歴を書き換えない"),
        ("4", r"進行中は\s*4\s*件まで", "同時進行は 4 件まで"),
        ("5", r"子には全体の検査を回させない", "全体の検査は子に任せない"),
        ("5", r"全体の検査\s*\([^\n]*\)[^\n]*\b1\s*回だけ回す", "全体の検査は 1 回だけ"),
    )
    missing = [
        f"節 {section}: {contract}"
        for section, pattern, contract in contracts
        if not re.search(pattern, sections.get(section, ""))
    ]
    assert not missing, "\n".join(missing)


def test_stepback_prompt_is_a_stock_prompt():
    text = (PROMPTS / "stepback.md").read_text(encoding="utf-8")
    assert "$ARGUMENTS" in text and "ステップバック" in text
    for word in HARNESS_ONLY:
        assert word not in text, word


def test_plan_prompt_delegates_read_only_planning_and_stops_before_implementation():
    text = (PROMPTS / "plan.md").read_text(encoding="utf-8")
    assert text.startswith("---\n")
    frontmatter, body = text[4:].split("\n---\n", 1)
    assert re.search(r"^description: \S", frontmatter, re.MULTILINE)
    assert 'argument-hint: "[依頼]"' in frontmatter.splitlines()
    for marker in (
        "$ARGUMENTS", "`planner`", "子を起動せず親自身が読み取りだけで計画を作る",
        '`async: true`', '`context: "fresh"`', "実装に進むか確認して止まる",
    ):
        assert marker in body, marker


def test_keybindings_free_ctrl_c_for_interrupt():
    """app.clear (既定は Ctrl+C) を外さないと、Ctrl+C を app.interrupt へ足しても入力の消去が先に効く。"""
    keys = json.loads((HOME_SRC / "dot_pi" / "agent" / "keybindings.json").read_text(encoding="utf-8"))
    assert keys["app.interrupt"] == ["escape", "ctrl+c"]
    assert keys["app.clear"] == []


# --- 除外と撤去 -------------------------------------------------------


def test_ignore_keeps_the_pi_configs_deployed(tmp_path):
    ignore = lines(render_file(".chezmoiignore.tmpl", tmp_path))
    assert not {".pi/agent/compaction.json", ".pi/agent/agents"} & ignore


@pytest.mark.parametrize("os_name", ["linux", "windows", "darwin"])
def test_ignore_keeps_the_pi_prompts_deployed_on_every_os(tmp_path, os_name):
    ignore = lines(render_file(".chezmoiignore.tmpl", tmp_path, os_name=os_name))
    directory = ".pi/agent/prompts"
    targets = {directory, f"{directory}/", f"{directory}/**", f"{directory}/*"}
    targets.update(f"{directory}/{name}.md" for name in ("fleet", "stepback", "plan"))
    assert not targets & ignore


def test_remove_lists_the_retired_plan_mode_config_without_a_modify_script():
    remove = lines((HOME_SRC / ".chezmoiremove").read_text(encoding="utf-8"))
    assert PLAN_MODE_CONFIG in remove
    assert not PLAN_MODE_MODIFY.exists()


def test_ignore_never_unignores_config_pi(tmp_path):
    """.chezmoiremove が .config/pi を消すので、除外を外すと apply が inconsistent state で止まる。"""
    for os_name in ("linux", "windows", "darwin"):
        ignore = lines(render_file(".chezmoiignore.tmpl", tmp_path, os_name=os_name))
        assert "!.config/pi/" not in ignore


def test_remove_lists_the_retired_custom_assets(tmp_path):
    remove = lines(render_file(".chezmoiremove", tmp_path))
    for target in (
        ".config/pi",
        ".pi/agent/models.json",
        ".pi/agent/extensions/subagents",
        ".pi/agent/extensions/todo",
        ".local/bin/pis",
        ".local/share/ocs",
    ):
        assert target in remove, target
    # package の設定と利用者の拡張が入る親は消さない
    assert ".pi/agent/extensions" not in remove
    assert PERMISSION_DIR not in remove


def test_source_has_no_target_that_remove_deletes(tmp_path):
    """ソースに同名が残ると、chezmoi apply が inconsistent state で失敗する。"""
    remove = lines(render_file(".chezmoiremove", tmp_path))
    deployed = set()
    for path in HOME_SRC.rglob("*"):
        if path.is_file():
            deployed.add(path.relative_to(HOME_SRC).as_posix())
    for target in remove:
        if not target or target.startswith("#"):
            continue
        source_name = "/".join(
            ("dot_" + part[1:]) if part.startswith(".") else part for part in target.split("/")
        )
        assert not any(d == source_name or d.startswith(source_name + "/") for d in deployed), target
