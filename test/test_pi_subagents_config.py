"""pi-subagents (stock の pi) の設定の描画を検証する。

~/.pi/agent/extensions/subagent/config.json の modify_ スクリプト・settings の subagents.agentOverrides・
permission の方針を、chezmoi execute-template で描画して確かめる。
実機の chezmoi apply は行わない。
see docs/spec/agent-config-generation.md#pi-subagents-の設定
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
HOME_SRC = ROOT / "home"
SUBAGENT_DIR = ".pi/agent/extensions/subagent"
CONFIG_MODIFY = (
    HOME_SRC / "dot_pi" / "agent" / "extensions" / "subagent" / "modify_config.json.py.tmpl"
)
SETTINGS_MODIFY = HOME_SRC / "dot_pi" / "agent" / "modify_settings.json.py.tmpl"
POLICY = HOME_SRC / ".chezmoitemplates" / "pi-permission-policy.json"
READ_ONLY = {"read", "grep", "find", "ls", "contact_supervisor"}
WRITE_TOOLS = {"bash", "write", "edit"}


def render(template: str, home: Path, *, username: str = "tester", data: dict | None = None) -> str:
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    context = {
        "chezmoi": {
            "os": "linux",
            "username": username,
            "kernel": {"osrelease": "Linux"},
            "homeDir": str(home),
            "workingTree": str(ROOT),
        }
    }
    context.update(data or {})
    wrapped = (
        "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}" + template + "{{ end }}"
    )
    env = dict(os.environ)
    result = subprocess.run(
        [chezmoi, "--source", str(ROOT), "execute-template"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def script(src: Path, tmp_path: Path, name: str, username: str = "tester", *, data=None) -> Path:
    # tester は会社 PC (is-work)、applejxd は家の機
    out = tmp_path / name
    out.write_text(
        render(src.read_text(encoding="utf-8"), tmp_path, username=username, data=data),
        encoding="utf-8",
    )
    return out


def run(path: Path, stdin: str) -> str:
    result = subprocess.run(
        [sys.executable, str(path)],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


@pytest.fixture
def config_script(tmp_path: Path) -> Path:
    return script(CONFIG_MODIFY, tmp_path, "modify_subagent_config.py")


@pytest.fixture
def settings_script(tmp_path: Path) -> Path:
    """会社 PC の既定プロファイル（work_pi_profile 未指定 = copilot）。"""
    return script(SETTINGS_MODIFY, tmp_path, "modify_settings.py")


@pytest.fixture
def work_bedrock_settings_script(tmp_path: Path) -> Path:
    """会社 PC のサブプロファイル（work_pi_profile = bedrock）。"""
    return script(SETTINGS_MODIFY, tmp_path, "modify_work_bedrock.py", data={"work_pi_profile": "bedrock"})


@pytest.fixture
def work_copilot_settings_script(tmp_path: Path) -> Path:
    return script(SETTINGS_MODIFY, tmp_path, "modify_work_copilot.py", data={"work_pi_profile": "copilot"})


@pytest.fixture
def home_settings_script(tmp_path: Path) -> Path:
    return script(SETTINGS_MODIFY, tmp_path, "modify_settings_home.py", "applejxd")


# --- config.json --------------------------------------------------------


def test_config_from_empty_input(config_script):
    out = json.loads(run(config_script, ""))
    assert out == {
        "forceTopLevelAsync": True,
        "worktreeProvider": "native",
        "maxActiveAsyncRunsPerSession": 6,
        "maxSubagentDepth": 2,
        "maxSubagentSpawnsPerRun": 64,
        "globalConcurrencyLimit": 12,
        "maxSubagentSpawnsPerSession": 0,  # 0 = 無制限 (1 セッション全体の長作業を止めない)
        "parallel": {"maxTasks": 16, "concurrency": 6},
    }


def test_config_forces_top_level_async_and_keeps_user_values(config_script):
    existing = {
        "forceTopLevelAsync": False,
        "worktreeProvider": "auto",
        "maxActiveAsyncRunsPerSession": 2,
        "timeoutMs": 3600000,
        "parallel": {"maxTasks": 12},
    }
    out = json.loads(run(config_script, json.dumps(existing)))
    assert out["forceTopLevelAsync"] is True  # 強制 (false にしても戻る)
    assert out["worktreeProvider"] == "auto"  # 無いときだけ補う
    assert out["maxActiveAsyncRunsPerSession"] == 2
    assert out["timeoutMs"] == 3600000  # 利用者のキーは保つ
    assert out["parallel"] == {"maxTasks": 12, "concurrency": 6}  # 利用者の値は保ち、無いキーだけ補う
    assert out["maxSubagentDepth"] == 2  # 無かったものは補う


def test_config_moves_the_old_default_limits_to_the_new_ones(config_script):
    """初期既定 (4・1・32) のままなら、利用者が選んだ値ではないので新しい既定へ移す。"""
    old = {"maxActiveAsyncRunsPerSession": 4, "maxSubagentDepth": 1, "maxSubagentSpawnsPerRun": 32}
    out = json.loads(run(config_script, json.dumps(old)))
    assert out["maxActiveAsyncRunsPerSession"] == 6
    assert out["maxSubagentDepth"] == 2
    assert out["maxSubagentSpawnsPerRun"] == 64


def test_config_moves_the_unlimited_legacy_defaults_to_the_new_ones(config_script):
    """2026-11-10 の上限撤廃既定 (0・8・10000・1000・parallel 64/16) のままなら新しい安全弁既定へ移す。"""
    legacy_unlimited = {
        "forceTopLevelAsync": True,
        "worktreeProvider": "native",
        "maxActiveAsyncRunsPerSession": 0,
        "maxSubagentDepth": 8,
        "maxSubagentSpawnsPerRun": 10000,
        "globalConcurrencyLimit": 1000,
        "maxSubagentSpawnsPerSession": 0,
        "parallel": {"maxTasks": 64, "concurrency": 16},
    }
    first = run(config_script, json.dumps(legacy_unlimited))
    out = json.loads(first)
    assert out == {
        "forceTopLevelAsync": True,
        "worktreeProvider": "native",
        "maxActiveAsyncRunsPerSession": 6,
        "maxSubagentDepth": 2,
        "maxSubagentSpawnsPerRun": 64,
        "globalConcurrencyLimit": 12,
        "maxSubagentSpawnsPerSession": 0,
        "parallel": {"maxTasks": 16, "concurrency": 6},
    }
    assert run(config_script, first) == first


def test_config_keeps_limits_the_user_chose(config_script):
    chosen = {
        "maxActiveAsyncRunsPerSession": 2,
        "maxSubagentDepth": 3,
        "maxSubagentSpawnsPerRun": 50,
        "globalConcurrencyLimit": 20,
        "maxSubagentSpawnsPerSession": 200,
        "parallel": {"maxTasks": 12, "concurrency": 5},
    }
    out = json.loads(run(config_script, json.dumps(chosen)))
    assert {k: out[k] for k in chosen} == chosen


def test_config_migrates_legacy_and_keeps_custom_values_when_mixed(config_script):
    """旧既定値と利用者のカスタム値が混在する場合、旧既定キーだけを新既定へ移しカスタム値は保つ。"""
    mixed = {
        "maxActiveAsyncRunsPerSession": 0,  # 旧無制限既定 → 6
        "maxSubagentDepth": 3,  # カスタム値 → 3 を維持
        "maxSubagentSpawnsPerRun": 50,  # カスタム値 → 50 を維持
        "globalConcurrencyLimit": 1000,  # 旧無制限既定 → 12
    }
    out = json.loads(run(config_script, json.dumps(mixed)))
    assert out["maxActiveAsyncRunsPerSession"] == 6
    assert out["maxSubagentDepth"] == 3
    assert out["maxSubagentSpawnsPerRun"] == 50
    assert out["globalConcurrencyLimit"] == 12


def test_config_does_not_treat_bool_as_legacy_int(config_script):
    """JSON の false/true (Python では bool は int のサブクラスで False==0・True==1) を旧既定値と誤認しない。"""
    weird = {"maxActiveAsyncRunsPerSession": False, "maxSubagentDepth": True}
    out = json.loads(run(config_script, json.dumps(weird)))
    assert out["maxActiveAsyncRunsPerSession"] is False
    assert out["maxSubagentDepth"] is True


def test_config_limits_are_valid_for_pi_subagents(config_script):
    """pi-subagents の設定の検証 (docs/configuration.md): 正の整数 (0 が許されるのは同時数と累計だけ)。"""
    out = json.loads(run(config_script, ""))
    for key in ("maxSubagentSpawnsPerRun", "globalConcurrencyLimit"):
        assert isinstance(out[key], int) and out[key] > 0, key  # 0 は使えない (読み込みが失敗・無視される)
    for key in ("maxActiveAsyncRunsPerSession", "maxSubagentSpawnsPerSession", "maxSubagentDepth"):
        assert isinstance(out[key], int) and out[key] >= 0, key


def test_config_fills_parallel_limits_key_by_key(config_script):
    out = json.loads(run(config_script, json.dumps({"parallel": {"maxTasks": 12}})))
    assert out["parallel"] == {"maxTasks": 12, "concurrency": 6}  # 利用者の値は保ち、無いキーだけ補う
    out = json.loads(run(config_script, json.dumps({"parallel": {"maxTasks": 12, "concurrency": 16}})))
    assert out["parallel"] == {"maxTasks": 12, "concurrency": 6}  # 旧既定 16 だけ新既定へ移し、12 は保つ
    out = json.loads(run(config_script, json.dumps({"parallel": "x"})))
    assert out["parallel"] == "x"  # 壊れた値には触らない


def test_config_is_idempotent_and_leaves_broken_json(config_script):
    first = run(config_script, '{"x": 1}')
    assert run(config_script, first) == first
    assert run(config_script, "{broken") == "{broken"
    assert run(config_script, "[1]") == "[1]"


# --- profile ごとの配備 -------------------------------------------------


def lines(text: str) -> set[str]:
    return {x.strip() for x in text.splitlines() if x.strip() and not x.startswith("#")}




def test_stock_ignore_keeps_subagent_config(tmp_path):
    rendered = lines(
        render(
            (HOME_SRC / ".chezmoiignore.tmpl").read_text(encoding="utf-8"),
            tmp_path,
        )
    )
    assert SUBAGENT_DIR not in rendered
    assert f"{SUBAGENT_DIR}/**" not in rendered
    assert not any(e.startswith(f"{SUBAGENT_DIR}/") for e in rendered)




# --- settings の subagents.agentOverrides -------------------------------


def test_settings_overrides_scout_and_oracle_read_only(settings_script):
    out = json.loads(run(settings_script, "{}"))
    overrides = out["subagents"]["agentOverrides"]
    # reviewer・worker は変えない。researcher・evidence-auditor は検索の MCP を足す (下の試験)
    assert set(overrides) == {"scout", "oracle", "researcher", "evidence-auditor"}
    for name in ("scout", "oracle"):
        tools = set(overrides[name]["tools"])
        assert not tools & WRITE_TOOLS, name
        assert tools <= READ_ONLY, name
    assert overrides["oracle"]["tools"] == ["read", "grep", "find", "ls"]
    assert "contact_supervisor" in overrides["scout"]["tools"]  # 親への問い合わせは残す


@pytest.mark.parametrize(
    ("username", "servers"),
    [("tester", ["agentcore-websearch", "webfetch"]), ("applejxd", ["websearch"])],
)
def test_settings_gives_search_agents_the_machines_search_mcp(tmp_path, username, servers):
    """検索の子は、機の検索・取得の MCP を mcp: で受け取る。組み込みの web_search 系 (pi-web-access) は入れない。"""
    path = script(SETTINGS_MODIFY, tmp_path, "modify_settings.py", username)
    overrides = json.loads(run(path, "{}"))["subagents"]["agentOverrides"]
    mcp = [f"mcp:{server}" for server in servers]
    assert overrides["researcher"]["tools"] == ["read", "write", *mcp]
    assert overrides["evidence-auditor"]["tools"] == ["read", *mcp]
    for name in ("researcher", "evidence-auditor"):
        assert not {"web_search", "fetch_content", "source_check"} & set(overrides[name]["tools"])
        assert not {"bash", "edit"} & set(overrides[name]["tools"]), name


# 組み込みの prompt が勧める pi-web-access のツール。stock の pi には無い
MISSING_TOOLS = ("fetch_content", "get_search_content", "queries", "workflow")


@pytest.mark.parametrize("username", ["tester", "applejxd"])
@pytest.mark.parametrize("name", ["researcher", "evidence-auditor"])
def test_settings_replaces_the_search_agent_prompt_with_the_machines_tool_names(
    tmp_path, username, name
):
    """組み込みの prompt は存在しないツール (fetch_content など) を勧める。機のツールに合わせた文面で置き換える。"""
    path = script(SETTINGS_MODIFY, tmp_path, "modify_settings.py", username)
    prompt = json.loads(run(path, "{}"))["subagents"]["agentOverrides"][name]["systemPrompt"]
    assert "{{" not in prompt and "}}" not in prompt  # 描画されている
    for missing in MISSING_TOOLS:
        assert missing not in prompt, missing
    # source_check は「無い」と書く 1 か所だけ (使えと言わない)
    assert prompt.count("source_check") == 1 and "no `source_check` tool" in prompt
    if username == "applejxd":
        assert "`mcp__websearch__web_search`" in prompt
        assert "`mcp__websearch__fetch_page`" in prompt
        assert "webfetch" not in prompt
    else:
        # 会社 PC も pi 組み込みの MCP の登録名 (mcp__<server>__<tool>) で指す
        assert "`mcp__webfetch__fetch`" in prompt
        assert "`mcp__agentcore_websearch__web_search_tool__WebSearch`" in prompt
        assert "mcp__websearch__" not in prompt
        assert "adapter" not in prompt.lower()
    # 成果物の様式は組み込みと同じ (researcher)
    if name == "researcher":
        assert "# Research: [topic]" in prompt


LEGACY_WORK_TOOLS = {
    "researcher": ["read", "write", "mcp:agentcore-websearch"],
    "evidence-auditor": ["read", "mcp:agentcore-websearch"],
}


def _overrides(output: str) -> dict:
    return json.loads(output)["subagents"]["agentOverrides"]


@pytest.mark.parametrize("name", ["researcher", "evidence-auditor"])
def test_settings_moves_the_old_default_tools_to_the_new_default_on_the_work_pc(tmp_path, name):
    """取得の MCP を足す前に apply 済みの会社 PC でも、子に webfetch が渡る。旧既定のままなら新既定へ移す (再適用しても同じ)。"""
    path = script(SETTINGS_MODIFY, tmp_path, "modify_settings.py", "tester")
    existing = {"subagents": {"agentOverrides": {name: {"tools": list(LEGACY_WORK_TOOLS[name])}}}}
    first = run(path, json.dumps(existing))
    assert "mcp:webfetch" in _overrides(first)[name]["tools"]
    assert _overrides(first)[name]["tools"] == _overrides(run(path, "{}"))[name]["tools"]
    assert run(path, first) == first


@pytest.mark.parametrize("name", ["researcher", "evidence-auditor"])
def test_settings_keeps_tools_the_user_changed_and_does_not_migrate_the_home_machine(tmp_path, name):
    work = script(SETTINGS_MODIFY, tmp_path, "modify_settings_work.py", "tester")
    custom = [*LEGACY_WORK_TOOLS[name], "grep"]  # 旧既定と違う配列は利用者の選択として保つ
    existing = {"subagents": {"agentOverrides": {name: {"tools": custom}}}}
    assert _overrides(run(work, json.dumps(existing)))[name]["tools"] == custom
    # 家の機の既定は変わっていない。会社 PC の旧既定と同じ配列があっても、家では移さない
    home = script(SETTINGS_MODIFY, tmp_path, "modify_settings_home.py", "applejxd")
    legacy = {"subagents": {"agentOverrides": {name: {"tools": list(LEGACY_WORK_TOOLS[name])}}}}
    assert _overrides(run(home, json.dumps(legacy)))[name]["tools"] == LEGACY_WORK_TOOLS[name]


def test_settings_manages_the_search_agent_prompt_but_keeps_other_user_keys(tmp_path):
    """systemPrompt はこの repo が管理する (古い文面を残さない)。同じ役の他のキー (model など) は保つ。"""
    path = script(SETTINGS_MODIFY, tmp_path, "modify_settings.py", "applejxd")
    existing = {
        "subagents": {
            "agentOverrides": {"researcher": {"systemPrompt": "old", "model": "a/b", "tools": ["read"]}}
        }
    }
    first = run(path, json.dumps(existing))
    researcher = json.loads(first)["subagents"]["agentOverrides"]["researcher"]
    assert researcher["systemPrompt"] != "old" and "research subagent" in researcher["systemPrompt"]
    assert researcher["model"] == "a/b" and researcher["tools"] == ["read"]
    assert run(path, first) == first


def test_settings_keeps_user_overrides(settings_script):
    existing = {
        "theme": "dark",
        "subagents": {
            "defaultModel": "x/y",
            "agentOverrides": {
                "reviewer": {"description": "mine"},
                "scout": {"tools": ["read"], "model": "a/b"},
                "oracle": {"thinking": "high"},
            },
        },
    }
    out = json.loads(run(settings_script, json.dumps(existing)))
    sub = out["subagents"]
    assert out["theme"] == "dark"
    assert sub["defaultModel"] == "x/y"
    assert sub["agentOverrides"]["reviewer"] == {"description": "mine"}
    assert sub["agentOverrides"]["scout"] == {
        "tools": ["read"],
        "model": "a/b",
    }  # 利用者の tools を保つ
    assert sub["agentOverrides"]["oracle"] == {
        "thinking": "high",
        "tools": ["read", "grep", "find", "ls"],
    }


def by_provider(out: dict) -> dict:
    return out["subagents"]["agentOverridesByProvider"]


def test_home_settings_assigns_models_by_role_for_copilot(home_settings_script):
    out = json.loads(run(home_settings_script, "{}"))
    models = {n: e["model"] for n, e in by_provider(out)["github-copilot"].items()}
    # スコープが決まった作業（探索・調査・実装）は Sonnet、計画と別系統の監査は Sol。
    assert models == {
        "scout": "github-copilot/claude-sonnet-5.6:medium",
        "researcher": "github-copilot/claude-sonnet-5.6:high",
        "worker": "github-copilot/claude-sonnet-5.6:high",
        "reviewer": "github-copilot/gpt-6.2-sol:xhigh",
        "evidence-auditor": "github-copilot/gpt-6.2-sol:xhigh",
        "oracle": "github-copilot/gpt-6.2-sol:xhigh",
        "planner": "github-copilot/gpt-6.2-sol:xhigh",
    }
    assert "advisor" not in models  # advisor は oracle の別名。設定は正規名の oracle に書く
    assert all(m.startswith("github-copilot/") for m in models.values())


def test_work_settings_assigns_models_by_role_for_copilot(settings_script):
    first = run(settings_script, "{}")
    out = json.loads(first)
    assert out["defaultProvider"] == "github-copilot"
    assert out["defaultModel"] == "gemini-4-neon"
    assert out["defaultThinkingLevel"] == "medium"
    assert out["enabledModels"] == ["github-copilot/gemini-4-neon", "github-copilot/*"]
    models = {n: e["model"] for n, e in by_provider(out)["github-copilot"].items()}
    assert models == {
        "scout": "github-copilot/claude-sonnet-5.6:medium",
        "researcher": "github-copilot/claude-sonnet-5.6:medium",
        "worker": "github-copilot/claude-sonnet-5.6:high",
        "reviewer": "github-copilot/gpt-6.2-sol:high",
        "evidence-auditor": "github-copilot/gpt-6.2-sol:high",
        "oracle": "github-copilot/gpt-6.2-sol:high",
        "planner": "github-copilot/gpt-6.2-sol:high",
    }
    assert run(settings_script, first) == first


def test_work_copilot_migrates_the_older_base_lineup(work_copilot_settings_script):
    old = {
        "scout": "claude-sonnet-5.5:low",
        "researcher": "gemini-4-neon:medium",
        "worker": "claude-sonnet-5.5:medium",
        "reviewer": "gpt-6.2-sol:high",
        "evidence-auditor": "gpt-6.2-sol:high",
        "oracle": "gpt-6.2-sol:high",
    }
    existing = {
        "dotfilesWorkCopilotModels": {"parentMigrated": True, "researcherManaged": True},
        "subagents": {"agentOverridesByProvider": {"github-copilot": {
            role: {"model": f"github-copilot/{model}", "description": role} for role, model in old.items()
        }}},
    }
    first = run(work_copilot_settings_script, json.dumps(existing))
    out = json.loads(first)
    defaults = by_provider(json.loads(run(work_copilot_settings_script, "{}")))["github-copilot"]
    assert by_provider(out)["github-copilot"] == {
        **{role: {**defaults[role], "description": role} for role in old},
        "planner": defaults["planner"],
    }
    # 今の既定と同じ値が既に書かれていた役は、管理中にしない
    assert out["dotfilesWorkCopilotModels"]["managedModels"] == {
        role: defaults[role]["model"] for role in ("scout", "researcher", "worker", "planner")
    }
    assert run(work_copilot_settings_script, first) == first


def test_work_copilot_migrates_the_managed_previous_lineup(work_copilot_settings_script):
    old = {
        "scout": "github-copilot/claude-sonnet-5.5:medium",
        "researcher": "github-copilot/gemini-4-neon:medium",
        "worker": "github-copilot/gpt-6.2-sol:high",
        "reviewer": "github-copilot/claude-sonnet-5.5:high",
        "evidence-auditor": "github-copilot/claude-sonnet-5.5:high",
        "oracle": "github-copilot/claude-opus-5.5:medium",
        "planner": "github-copilot/gemini-4-carbon:high",
    }
    existing = {
        "dotfilesWorkCopilotModels": {"parentMigrated": True, "managedModels": old},
        "subagents": {"agentOverridesByProvider": {"github-copilot": {
            role: {"model": model} for role, model in old.items()
        }}},
    }
    first = run(work_copilot_settings_script, json.dumps(existing))
    out = json.loads(first)
    fresh = json.loads(run(work_copilot_settings_script, "{}"))
    assert by_provider(out)["github-copilot"] == by_provider(fresh)["github-copilot"]
    assert out["dotfilesWorkCopilotModels"] == fresh["dotfilesWorkCopilotModels"]
    assert run(work_copilot_settings_script, first) == first


@pytest.mark.parametrize("previous", ["github-copilot/gpt-6.2-sol:xhigh", "github-copilot/gpt-6.2-sol:high"])
def test_work_copilot_migrates_managed_worker_defaults_and_keeps_custom(
    work_copilot_settings_script, work_bedrock_settings_script, previous
):
    """会社 Copilot の管理中旧既定 worker は新既定へ自動移行し、手動指定は Bedrock 往復も含めて保つ。"""
    current = "github-copilot/claude-sonnet-5.6:high"
    managed_old = {
        "dotfilesWorkCopilotModels": {
            "parentMigrated": True,
            "managedModels": {"worker": previous},
        },
        "subagents": {
            "agentOverridesByProvider": {
                "github-copilot": {
                    "worker": {"model": previous, "description": "mine"},
                }
            }
        },
    }
    migrated = run(work_copilot_settings_script, json.dumps(managed_old))
    out = json.loads(migrated)
    assert by_provider(out)["github-copilot"]["worker"] == {"model": current, "description": "mine"}
    assert out["dotfilesWorkCopilotModels"]["managedModels"]["worker"] == current
    assert run(work_copilot_settings_script, migrated) == migrated

    # 管理中の旧既定から Bedrock を経由して Copilot へ戻した場合も、新既定が生成される
    via_bedrock = run(work_bedrock_settings_script, json.dumps(managed_old))
    assert by_provider(json.loads(via_bedrock))["github-copilot"] == {"worker": {"description": "mine"}}
    back_to_copilot = json.loads(run(work_copilot_settings_script, via_bedrock))
    assert by_provider(back_to_copilot)["github-copilot"]["worker"] == {"model": current, "description": "mine"}
    assert back_to_copilot["dotfilesWorkCopilotModels"]["managedModels"]["worker"] == current

    # 利用者が手動で旧既定や別モデルを設定した場合は管理外として Bedrock 往復後も保つ
    for custom_model in (previous, "github-copilot/claude-sonnet-5.5:xhigh"):
        custom = {
            "subagents": {
                "agentOverridesByProvider": {
                    "github-copilot": {"worker": {"model": custom_model}},
                }
            }
        }
        kept = run(work_copilot_settings_script, json.dumps(custom))
        kept_data = json.loads(kept)
        assert by_provider(kept_data)["github-copilot"]["worker"]["model"] == custom_model
        assert "worker" not in kept_data["dotfilesWorkCopilotModels"].get("managedModels", {})
        via_bedrock_custom = run(work_bedrock_settings_script, kept)
        assert by_provider(json.loads(via_bedrock_custom))["github-copilot"]["worker"]["model"] == custom_model
        back_custom = json.loads(run(work_copilot_settings_script, via_bedrock_custom))
        assert by_provider(back_custom)["github-copilot"]["worker"]["model"] == custom_model
        assert "worker" not in back_custom["dotfilesWorkCopilotModels"].get("managedModels", {})


@pytest.mark.parametrize(("role", "recorded", "actual"), [
    ("scout", "github-copilot/claude-sonnet-5.5:medium", "github-copilot/claude-sonnet-5.5:low"),
    ("oracle", "github-copilot/claude-opus-5.5:medium", "github-copilot/gemini-4-carbon:high"),
])
def test_work_copilot_keeps_a_value_that_differs_from_the_managed_record(
    work_copilot_settings_script, work_bedrock_settings_script, role, recorded, actual
):
    """記録と違う値は、旧既定の一覧にあっても利用者の変更。反映を繰り返しても Bedrock を挟んでも保つ。"""
    existing = json.dumps({
        "dotfilesWorkCopilotModels": {"parentMigrated": True, "managedModels": {role: recorded}},
        "subagents": {"agentOverridesByProvider": {"github-copilot": {role: {"model": actual}}}},
    })
    for first_script in (work_copilot_settings_script, work_bedrock_settings_script):
        data = existing
        for target in (first_script, first_script, work_bedrock_settings_script, work_copilot_settings_script):
            data = run(target, data)
            out = json.loads(data)
            assert by_provider(out)["github-copilot"][role] == {"model": actual}
            assert out["dotfilesWorkCopilotModels"]["managedModels"][role] == recorded


def test_settings_assigns_models_by_role_for_bedrock(work_bedrock_settings_script):
    out = json.loads(run(work_bedrock_settings_script, "{}"))
    models = {n: e["model"] for n, e in by_provider(out)["amazon-bedrock"].items()}
    assert models["worker"] == "amazon-bedrock/us.anthropic.claude-sonnet-5-5:medium"
    assert models["scout"] == "amazon-bedrock/us.anthropic.claude-sonnet-5-5:low"
    assert models["researcher"] == "amazon-bedrock/us.anthropic.claude-sonnet-5-5:medium"
    assert models["reviewer"] == "amazon-bedrock/us.openai.gpt-6.2-sol:high"
    assert models["evidence-auditor"] == models["reviewer"]
    # Bedrock の oracle と planner は Sol。高価な Opus は使わない
    assert models["oracle"] == models["planner"] == models["reviewer"]
    assert all(m.startswith("amazon-bedrock/us.") for m in models.values())  # global. は使わない
    assert set(models) == {"scout", "researcher", "worker", "reviewer", "evidence-auditor", "oracle", "planner"}


def test_home_settings_keeps_both_provider_layers_and_unifies_bedrock_sol(home_settings_script):
    out = json.loads(run(home_settings_script, "{}"))
    assert set(by_provider(out)) == {"github-copilot", "amazon-bedrock"}
    assert all("model" not in e for e in out["subagents"]["agentOverrides"].values())
    bedrock = {n: e["model"] for n, e in by_provider(out)["amazon-bedrock"].items()}
    assert bedrock == {
        "scout": "amazon-bedrock/us.anthropic.claude-sonnet-5-5:low",
        "researcher": "amazon-bedrock/us.anthropic.claude-sonnet-5-5:medium",
        "worker": "amazon-bedrock/us.anthropic.claude-sonnet-5-5:medium",
        "reviewer": "amazon-bedrock/us.openai.gpt-6.2-sol:high",
        "evidence-auditor": "amazon-bedrock/us.openai.gpt-6.2-sol:high",
        "oracle": "amazon-bedrock/us.openai.gpt-6.2-sol:high",
        "planner": "amazon-bedrock/us.openai.gpt-6.2-sol:high",
    }


@pytest.mark.parametrize("value", ["", "Bedrock", "other", True, ["bedrock"]])
def test_work_settings_rejects_unknown_profile(tmp_path, value):
    with pytest.raises(AssertionError, match="work_pi_profile は bedrock または copilot"):
        script(SETTINGS_MODIFY, tmp_path, "invalid.py", data={"work_pi_profile": value})


def test_work_settings_switches_profiles_without_leaving_inactive_defaults(
    work_bedrock_settings_script, settings_script
):
    """既存の会社 Bedrock 機（work_pi_profile 未指定で Bedrock を使っていた機）が新既定 Copilot へ安全に切り替わり、
    work_pi_profile = bedrock を指定すれば元の Bedrock 設定へ戻せる。"""
    bedrock = run(work_bedrock_settings_script, "{}")
    switched = run(settings_script, bedrock)
    out = json.loads(switched)
    assert out["defaultProvider"] == "github-copilot"
    assert out["defaultModel"] == "gemini-4-neon"
    assert out["defaultThinkingLevel"] == "medium"
    assert out["enabledModels"] == ["github-copilot/gemini-4-neon", "github-copilot/*"]
    assert set(by_provider(out)) == {"github-copilot"}
    assert run(settings_script, switched) == switched
    restored = run(work_bedrock_settings_script, switched)
    restored_data = json.loads(restored)
    assert set(restored_data.pop("dotfilesWorkPiModels")) == {"github-copilot"}
    assert restored_data.pop("dotfilesWorkCopilotModels") == {"parentMigrated": True}
    assert restored_data == json.loads(bedrock)
    assert run(work_bedrock_settings_script, restored) == restored
    assert json.loads(run(settings_script, restored)) == out


@pytest.mark.parametrize("custom", [False, True])
def test_work_planner_model_round_trip_cleans_generated_models_and_keeps_user_choices(
    work_copilot_settings_script, work_bedrock_settings_script, custom,
):
    copilot, bedrock = "github-copilot", "amazon-bedrock"
    copilot_model = "github-copilot/gpt-6.2-sol:high"
    bedrock_model = "amazon-bedrock/us.openai.gpt-6.2-sol:high"
    entries = {copilot: {"description": "mine"}, bedrock: {"description": "mine"}}
    if custom:
        copilot_model = "github-copilot/gemini-4-carbon:medium"
        bedrock_model = "amazon-bedrock/us.openai.gpt-6.2-sol:medium"
        entries[copilot]["model"] = copilot_model
        entries[bedrock]["model"] = bedrock_model
    data = json.dumps({"subagents": {"agentOverridesByProvider": {
        provider: {"planner": entry} for provider, entry in entries.items()
    }}})
    for script_path, active, inactive, model in (
        (work_copilot_settings_script, copilot, bedrock, copilot_model),
        (work_bedrock_settings_script, bedrock, copilot, bedrock_model),
        (work_copilot_settings_script, copilot, bedrock, copilot_model),
    ):
        data = run(script_path, data)
        out = json.loads(data)
        layers = by_provider(out)
        assert layers[active]["planner"] == {**entries[active], "model": model}
        assert layers[inactive]["planner"] == entries[inactive]
        managed = out["dotfilesWorkCopilotModels"].get("managedModels", {})
        if active == copilot and not custom:
            assert managed["planner"] == copilot_model
        else:
            assert "planner" not in managed
        assert run(script_path, data) == data


@pytest.mark.parametrize("inactive", [False, True])
def test_work_copilot_migrates_legacy_parent_once(
    work_bedrock_settings_script, work_copilot_settings_script, inactive
):
    old = {
        "defaultProvider": "github-copilot",
        "defaultModel": "claude-sonnet-5.5",
        "defaultThinkingLevel": "medium",
        "enabledModels": ["github-copilot/claude-sonnet-5.5", "github-copilot/gemini-4-neon:high"],
    }
    before = json.dumps(old)
    if inactive:
        before = run(work_bedrock_settings_script, before)
    after = run(work_copilot_settings_script, before)
    out = json.loads(after)
    assert out["defaultModel"] == "gemini-4-neon"
    assert out["defaultThinkingLevel"] == "medium"
    assert out["enabledModels"] == ["github-copilot/gemini-4-neon", *old["enabledModels"]]
    assert run(work_copilot_settings_script, after) == after

    out["defaultModel"] = "claude-sonnet-5.5"
    reselected = run(work_bedrock_settings_script, json.dumps(out))
    restored = json.loads(run(work_copilot_settings_script, reselected))
    assert restored["defaultModel"] == "claude-sonnet-5.5"
    assert restored["defaultThinkingLevel"] == "medium"
    assert restored["enabledModels"][0] == "github-copilot/claude-sonnet-5.5"


@pytest.mark.parametrize("thinking", [None, "high"])
def test_work_copilot_keeps_sonnet_without_the_exact_legacy_effort(work_copilot_settings_script, thinking):
    old = {"defaultProvider": "github-copilot", "defaultModel": "claude-sonnet-5.5"}
    if thinking is not None:
        old["defaultThinkingLevel"] = thinking
    after = run(work_copilot_settings_script, json.dumps(old))
    out = json.loads(after)
    assert out["defaultModel"] == "claude-sonnet-5.5"
    assert out["defaultThinkingLevel"] == (thinking or "medium")
    assert run(work_copilot_settings_script, after) == after


@pytest.mark.parametrize("enabled_effort, model_effort, expected_model", [
    ("high", None, "claude-sonnet-5.5"),
    (None, "high", "claude-sonnet-5.5"),
    ("medium", "high", "gemini-4-neon"),
])
@pytest.mark.parametrize("inactive", [False, True])
def test_work_copilot_respects_startup_effort_precedence(
    work_bedrock_settings_script, work_copilot_settings_script, enabled_effort, model_effort, expected_model, inactive,
):
    sonnet = "github-copilot/claude-sonnet-5.5"
    candidate = f"{sonnet}:{enabled_effort}" if enabled_effort else sonnet
    old = {
        "defaultProvider": "github-copilot",
        "defaultModel": "claude-sonnet-5.5",
        "defaultThinkingLevel": "medium",
        "enabledModels": [candidate, "github-copilot/*"],
    }
    if model_effort:
        old["modelThinkingLevels"] = {sonnet: model_effort}
    before = json.dumps(old)
    if inactive:
        before = run(work_bedrock_settings_script, before)
    out = json.loads(run(work_copilot_settings_script, before))
    assert out["defaultModel"] == expected_model
    assert out.get("modelThinkingLevels") == old.get("modelThinkingLevels")
    expected_first = "github-copilot/gemini-4-neon" if expected_model == "gemini-4-neon" else candidate
    assert out["enabledModels"][0] == expected_first
    assert candidate in out["enabledModels"]


PREVIOUS_WORK_CHOICES = {
    "scout": {"model": "github-copilot/claude-sonnet-5.5:medium"},
    "researcher": {"model": "github-copilot/gemini-4-neon:medium", "description": "mine"},
    "worker": {"model": "github-copilot/gpt-6.2-sol:high"},
    "reviewer": {"model": "github-copilot/claude-sonnet-5.5:high"},
    "evidence-auditor": {"model": "github-copilot/claude-sonnet-5.5:high"},
    "oracle": {"model": "github-copilot/claude-opus-5.5:medium"},
}
CURRENT_WORK_CHOICES = {
    "scout": {"model": "github-copilot/claude-sonnet-5.6:medium"},
    "researcher": {"model": "github-copilot/claude-sonnet-5.6:medium", "description": "mine"},
    "worker": {"model": "github-copilot/claude-sonnet-5.6:high"},
    "reviewer": {"model": "github-copilot/gpt-6.2-sol:high"},
    "evidence-auditor": {"model": "github-copilot/gpt-6.2-sol:high"},
    "oracle": {"model": "github-copilot/gpt-6.2-sol:high"},
    "planner": {"model": "github-copilot/gpt-6.2-sol:high"},
}


@pytest.mark.parametrize("chosen", [PREVIOUS_WORK_CHOICES, CURRENT_WORK_CHOICES], ids=["previous", "current"])
@pytest.mark.parametrize("copilot_first", [False, True])
def test_work_bedrock_preserves_preexisting_choices_that_match_defaults(
    work_bedrock_settings_script, work_copilot_settings_script, copilot_first, chosen
):
    before = json.dumps({"subagents": {"agentOverridesByProvider": {"github-copilot": chosen}}})
    if copilot_first:
        before = run(work_copilot_settings_script, before)
    out = json.loads(run(work_bedrock_settings_script, before))
    assert by_provider(out)["github-copilot"] == chosen


def test_old_managed_researcher_is_removed_when_going_to_bedrock(
    work_bedrock_settings_script, work_copilot_settings_script
):
    previous = {
        "dotfilesWorkCopilotModels": {"parentMigrated": True, "researcherManaged": True},
        "subagents": {"agentOverridesByProvider": {"github-copilot": {
            "researcher": {"model": "github-copilot/gemini-4-neon:medium", "description": "mine"},
        }}},
    }
    upgraded = json.loads(run(work_copilot_settings_script, json.dumps(previous)))
    state = upgraded["dotfilesWorkCopilotModels"]
    assert state["managedModels"]["researcher"] == "github-copilot/claude-sonnet-5.6:medium"
    assert "researcherManaged" not in state
    for data in (previous, upgraded):
        restored = json.loads(run(work_bedrock_settings_script, json.dumps(data)))
        assert by_provider(restored)["github-copilot"] == {"researcher": {"description": "mine"}}
        assert restored["dotfilesWorkCopilotModels"] == {"parentMigrated": True}


@pytest.mark.parametrize("thinking", ["medium", "high"])
def test_work_copilot_migrates_only_the_legacy_sonnet_researcher(work_copilot_settings_script, thinking):
    entry = {"model": f"github-copilot/claude-sonnet-5.5:{thinking}", "description": "mine"}
    before = {"subagents": {"agentOverridesByProvider": {"github-copilot": {"researcher": entry}}}}
    out = json.loads(run(work_copilot_settings_script, json.dumps(before)))
    expected = "github-copilot/claude-sonnet-5.6:medium" if thinking == "medium" else entry["model"]
    assert by_provider(out)["github-copilot"]["researcher"] == {**entry, "model": expected}


def test_work_settings_restores_custom_parent_and_candidates_on_round_trip(
    work_bedrock_settings_script, work_copilot_settings_script
):
    copilot_models = ["github-copilot/claude-opus-5.5:low", "github-copilot/gpt-6.2-sol"]
    existing = {
        "defaultProvider": "github-copilot",
        "defaultModel": "claude-opus-5.5",
        "defaultThinkingLevel": "low",
        "enabledModels": [*copilot_models, "openrouter/*"],
        "subagents": {
            "agentOverridesByProvider": {
                "github-copilot": {"delegate": {"model": "github-copilot/gemini-4-neon:high"}},
            },
        },
    }
    bedrock = run(work_bedrock_settings_script, json.dumps(existing))
    out = json.loads(bedrock)
    assert all(p.startswith("amazon-bedrock/") for p in out["enabledModels"])
    assert out["dotfilesWorkPiModels"]["unscopedEnabledModels"] == ["openrouter/*"]
    assert out["dotfilesWorkPiModels"]["github-copilot"]["enabledModels"] == copilot_models
    assert by_provider(out)["github-copilot"] == existing["subagents"]["agentOverridesByProvider"]["github-copilot"]
    restored = run(work_copilot_settings_script, bedrock)
    out = json.loads(restored)
    assert out["enabledModels"] == copilot_models
    for key in ("defaultProvider", "defaultModel", "defaultThinkingLevel"):
        assert out[key] == existing[key]
    assert by_provider(out)["github-copilot"]["delegate"]["model"] == "github-copilot/gemini-4-neon:high"
    assert run(work_copilot_settings_script, restored) == restored


def test_work_settings_keeps_thinking_without_a_saved_model(
    work_bedrock_settings_script, work_copilot_settings_script
):
    existing = json.dumps({"defaultProvider": "amazon-bedrock", "defaultThinkingLevel": "high"})
    switched = run(work_copilot_settings_script, existing)
    for source in (existing, switched):
        out = json.loads(run(work_bedrock_settings_script, source))
        assert out["defaultModel"] == "us.anthropic.claude-sonnet-5-5"
        assert out["defaultThinkingLevel"] == "high"


def test_work_settings_keeps_active_choices_and_inactive_custom_roles(work_copilot_settings_script):
    existing = {
        "defaultProvider": "github-copilot",
        "defaultModel": "claude-opus-5.5",
        "defaultThinkingLevel": "low",
        "enabledModels": ["amazon-bedrock/*", "github-copilot/claude-opus-5.5:low", "*", "github-copilot/*"],
        "subagents": {"agentOverridesByProvider": {"amazon-bedrock": {
            "oracle": {"model": "amazon-bedrock/us.openai.gpt-6.1-sol:medium"},
            "reviewer": {"model": "amazon-bedrock/us.openai.gpt-6.1-sol:high", "description": "mine"},
        }}},
    }
    out = json.loads(run(work_copilot_settings_script, json.dumps(existing)))
    assert out["defaultModel"] == "claude-opus-5.5"
    assert out["defaultThinkingLevel"] == "low"
    assert out["enabledModels"] == ["github-copilot/claude-opus-5.5:low", "github-copilot/*"]
    assert by_provider(out)["amazon-bedrock"] == {
        "oracle": {"model": "amazon-bedrock/us.openai.gpt-6.1-sol:medium"},
        "reviewer": {"description": "mine"},
    }


def test_settings_moves_the_old_oracle_default_but_keeps_a_users_choice(home_settings_script):
    """前の既定 (Sonnet の xhigh) は Sol の xhigh へ移す。利用者が別のモデルにしていれば保つ。"""
    old = {
        "subagents": {
            "agentOverridesByProvider": {
                "github-copilot": {"oracle": {"model": "github-copilot/claude-sonnet-5.5:xhigh"}},
                "amazon-bedrock": {"oracle": {"model": "amazon-bedrock/us.anthropic.claude-opus-5-5:high"}},
            }
        }
    }
    out = json.loads(run(home_settings_script, json.dumps(old)))
    assert by_provider(out)["github-copilot"]["oracle"]["model"] == "github-copilot/gpt-6.2-sol:xhigh"
    assert by_provider(out)["amazon-bedrock"]["oracle"]["model"] == "amazon-bedrock/us.anthropic.claude-opus-5-5:high"


def test_settings_moves_the_previous_copilot_gpt_default_and_keeps_custom_bedrock(work_copilot_settings_script):
    """Copilot の 6.1 Sol は役ごとの既定へ移し、Bedrock の個別設定は保つ。"""
    old = {
        "subagents": {
            "agentOverridesByProvider": {
                "github-copilot": {
                    "reviewer": {"model": "github-copilot/gpt-6.1-sol:high"},
                    "evidence-auditor": {"model": "github-copilot/gpt-6.1-sol:high"},
                    "oracle": {"model": "github-copilot/gpt-6.1-sol:xhigh"},  # 利用者が思考の深さを変えた
                },
                "amazon-bedrock": {"reviewer": {"model": "amazon-bedrock/us.openai.gpt-6.1-sol:medium"}},
            }
        }
    }
    out = json.loads(run(work_copilot_settings_script, json.dumps(old)))
    copilot = by_provider(out)["github-copilot"]
    assert copilot["reviewer"]["model"] == "github-copilot/gpt-6.2-sol:high"
    assert copilot["evidence-auditor"]["model"] == "github-copilot/gpt-6.2-sol:high"
    assert copilot["oracle"]["model"] == "github-copilot/gpt-6.1-sol:xhigh"  # 利用者の選択を保つ
    assert by_provider(out)["amazon-bedrock"]["reviewer"]["model"] == "amazon-bedrock/us.openai.gpt-6.1-sol:medium"


@pytest.mark.parametrize("role", ["reviewer", "evidence-auditor", "oracle"])
def test_settings_migrates_bedrock_sol_6_1_default_everywhere(work_bedrock_settings_script, home_settings_script, role):
    """Bedrock 基底の reviewer/evidence-auditor/oracle は家・会社とも gpt-6.2-sol:high に統一し、旧 6.1-sol:high を移行する。"""
    for model, expected in (
        ("amazon-bedrock/us.openai.gpt-6.1-sol:high", "amazon-bedrock/us.openai.gpt-6.2-sol:high"),
        ("amazon-bedrock/us.openai.gpt-6.1-sol:medium", "amazon-bedrock/us.openai.gpt-6.1-sol:medium"),
        ("amazon-bedrock/global.openai.gpt-6.1-sol:high", "amazon-bedrock/global.openai.gpt-6.1-sol:high"),
    ):
        existing = {
            "subagents": {
                "agentOverridesByProvider": {
                    "amazon-bedrock": {role: {"model": model, "description": "mine"}},
                }
            }
        }
        for target in (work_bedrock_settings_script, home_settings_script):
            first = run(target, json.dumps(existing))
            assert by_provider(json.loads(first))["amazon-bedrock"][role] == {"model": expected, "description": "mine"}
            assert run(target, first) == first


@pytest.mark.parametrize(
    "role, expected",
    [("evidence-auditor", "github-copilot/gpt-6.2-sol:xhigh"), ("oracle", "github-copilot/gpt-6.2-sol:xhigh")],
)
@pytest.mark.parametrize("version", ["6.1", "6.2"])
def test_home_settings_moves_gpt_audit_defaults_to_the_new_default(home_settings_script, role, expected, version):
    """登録済みの旧既定だけ移し、同じ役の他のキーと Bedrock の値は保つ。再適用でも変わらない。"""
    bedrock = {
        name: {"model": "amazon-bedrock/us.openai.gpt-6.1-sol:medium"}
        for name in ("reviewer", "evidence-auditor", "oracle")
    }
    old = {
        "subagents": {
            "agentOverridesByProvider": {
                "github-copilot": {
                    role: {"model": f"github-copilot/gpt-{version}-sol:high", "description": "mine"},
                },
                "amazon-bedrock": bedrock,
            }
        }
    }
    first = run(home_settings_script, json.dumps(old))
    layers = by_provider(json.loads(first))
    assert layers["github-copilot"][role] == {"model": expected, "description": "mine"}
    for name, entry in bedrock.items():
        assert layers["amazon-bedrock"][name] == entry
    assert run(home_settings_script, first) == first


@pytest.mark.parametrize("scout_old", [
    "github-copilot/claude-sonnet-5.5:low",
    "github-copilot/gemini-4-neon:medium",
    "github-copilot/claude-sonnet-5.5:high",
])
@pytest.mark.parametrize("previous_home", [False, True])
def test_home_settings_moves_the_previous_copilot_assignment(home_settings_script, scout_old, previous_home):
    """旧共通設定と以前の自宅専用設定（scout の sonnet:high 含む）を、新既定に移す。他のキーは保つ。"""
    old = {
        "subagents": {
            "agentOverridesByProvider": {
                "github-copilot": {
                    "scout": {"model": scout_old},
                    "researcher": {"model": "github-copilot/claude-sonnet-5.5:medium"},
                    "worker": {"model": f"github-copilot/claude-sonnet-5.5:{'high' if previous_home else 'medium'}", "thinking": "low"},
                    "reviewer": {"model": "github-copilot/gpt-6.2-sol:high"},
                    "evidence-auditor": {"model": "github-copilot/gemini-4-carbon:medium"},
                    "oracle": {"model": "github-copilot/gemini-4-carbon:high"},
                    "delegate": {"model": "github-copilot/gemini-4-neon:high", "description": "mine"},
                },
            }
        }
    }
    first = run(home_settings_script, json.dumps(old))
    copilot = by_provider(json.loads(first))["github-copilot"]
    assert copilot["scout"]["model"] == "github-copilot/claude-sonnet-5.6:medium"
    assert copilot["researcher"]["model"] == "github-copilot/claude-sonnet-5.6:high"
    assert copilot["worker"] == {"model": "github-copilot/claude-sonnet-5.6:high", "thinking": "low"}
    assert copilot["reviewer"]["model"] == "github-copilot/gpt-6.2-sol:xhigh"
    assert copilot["evidence-auditor"]["model"] == "github-copilot/gpt-6.2-sol:xhigh"
    assert copilot["oracle"]["model"] == "github-copilot/gpt-6.2-sol:xhigh"
    assert copilot["delegate"] == {"description": "mine"}
    assert run(home_settings_script, first) == first


def test_home_settings_moves_the_neon_and_carbon_era_defaults(home_settings_script):
    """直前の自宅既定（Neon・Carbon・Sol xhigh・Sonnet の監査役）はすべて新配分へ移り、再適用で変わらない。"""
    previous = {
        "scout": "github-copilot/claude-sonnet-5.5:medium",
        "researcher": "github-copilot/gemini-4-neon:xhigh",
        "worker": "github-copilot/gpt-6.2-sol:xhigh",
        "reviewer": "github-copilot/claude-sonnet-5.5:high",
        "evidence-auditor": "github-copilot/claude-sonnet-5.5:high",
        "oracle": "github-copilot/gemini-4-carbon:high",
        "planner": "github-copilot/gemini-4-carbon:high",
    }
    existing = {"subagents": {"agentOverridesByProvider": {"github-copilot": {n: {"model": m} for n, m in previous.items()}}}}
    first = run(home_settings_script, json.dumps(existing))
    assert by_provider(json.loads(first))["github-copilot"] == by_provider(json.loads(run(home_settings_script, "{}")))["github-copilot"]
    assert run(home_settings_script, first) == first


def test_home_settings_moves_old_child_defaults_only_once(home_settings_script):
    """移行した後に旧既定と同じ値を選び直しても保つ。欠けた値の補完は続ける。"""
    first = json.loads(run(home_settings_script, "{}"))
    assert first["dotfilesHomeCopilotChildMigrated"] == 2
    layer = by_provider(first)["github-copilot"]
    reselected = {
        "scout": "github-copilot/claude-sonnet-5.5:medium",
        "researcher": "github-copilot/claude-sonnet-5.5:high",
        "worker": "github-copilot/gpt-6.2-sol:xhigh",
        "reviewer": "github-copilot/claude-sonnet-5.5:high",
        "oracle": "github-copilot/gemini-4-carbon:high",
    }
    for name, model in reselected.items():
        layer[name]["model"] = model
    layer["delegate"] = {"model": "github-copilot/gemini-4-neon:high"}
    del layer["planner"]
    second = run(home_settings_script, json.dumps(first))
    after = by_provider(json.loads(second))["github-copilot"]
    for name, model in reselected.items():
        assert after[name]["model"] == model, name
    assert after["delegate"]["model"] == "github-copilot/gemini-4-neon:high"
    assert after["planner"]["model"] == "github-copilot/gpt-6.2-sol:xhigh"
    assert run(home_settings_script, second) == second


def test_home_settings_v1_machine_migrates_only_the_v1_defaults(home_settings_script):
    """世代 1 の機は直前の既定だけを移し、それより前の旧既定を選び直した値は保つ。"""
    v1 = {
        "scout": "github-copilot/claude-sonnet-5.5:medium",
        "researcher": "github-copilot/claude-sonnet-5.5:high",
        "worker": "github-copilot/claude-sonnet-5.5:high",
    }
    reselected = {
        "reviewer": "github-copilot/claude-sonnet-5.5:high",
        "evidence-auditor": "github-copilot/claude-sonnet-5.5:high",
        "oracle": "github-copilot/gemini-4-carbon:high",
        "planner": "github-copilot/gemini-4-carbon:high",
        "delegate": "github-copilot/gemini-4-neon:high",
    }
    layer = {name: {"model": model} for name, model in (v1 | reselected).items()}
    existing = {
        "dotfilesHomeCopilotChildMigrated": 1,
        "subagents": {"agentOverridesByProvider": {"github-copilot": layer}},
    }
    first = run(home_settings_script, json.dumps(existing))
    out = json.loads(first)
    after = by_provider(out)["github-copilot"]
    defaults = by_provider(json.loads(run(home_settings_script, "{}")))["github-copilot"]
    for name in v1:
        assert after[name] == defaults[name], name
    for name, model in reselected.items():
        assert after[name]["model"] == model, name
    assert out["dotfilesHomeCopilotChildMigrated"] == 2
    assert run(home_settings_script, first) == first


@pytest.mark.parametrize("marker", [None, True, "1", 1.0, 0])
def test_home_settings_child_migration_requires_the_exact_marker(home_settings_script, marker):
    existing = {
        "dotfilesHomeCopilotChildMigrated": marker,
        "subagents": {"agentOverridesByProvider": {"github-copilot": {"worker": {"model": "github-copilot/gpt-6.2-sol:xhigh"}}}},
    }
    out = json.loads(run(home_settings_script, json.dumps(existing)))
    assert by_provider(out)["github-copilot"]["worker"]["model"] == "github-copilot/claude-sonnet-5.6:high"
    assert out["dotfilesHomeCopilotChildMigrated"] == 2 and type(out["dotfilesHomeCopilotChildMigrated"]) is int


def test_work_settings_has_no_home_child_marker(work_copilot_settings_script):
    assert "dotfilesHomeCopilotChildMigrated" not in json.loads(run(work_copilot_settings_script, "{}"))


def test_home_settings_keeps_a_users_choice_for_neon_roles(home_settings_script):
    chosen = {
        "scout": {"model": "github-copilot/claude-sonnet-5.5:max"},
        "researcher": {"model": "github-copilot/gemini-4-neon:high"},
        "worker": {"model": "github-copilot/claude-sonnet-5.5:max"},
        "delegate": {"model": "github-copilot/gpt-6.2-sol:high"},
    }
    existing = {"subagents": {"agentOverridesByProvider": {"github-copilot": chosen}}}
    layer = by_provider(json.loads(run(home_settings_script, json.dumps(existing))))["github-copilot"]
    for name, entry in chosen.items():
        assert layer[name] == entry


@pytest.mark.parametrize("model", ["inherit", "github-copilot/gpt-6.2-sol:medium"])
def test_home_delegate_default_keeps_an_explicit_common_model(home_settings_script, model):
    existing = {"subagents": {"agentOverrides": {"delegate": {"model": model}}}}
    out = json.loads(run(home_settings_script, json.dumps(existing)))
    assert out["subagents"]["agentOverrides"]["delegate"] == {"model": model}
    assert "delegate" not in by_provider(out)["github-copilot"]


@pytest.mark.parametrize("role", ["evidence-auditor", "oracle"])
@pytest.mark.parametrize("model", ["github-copilot/gpt-6.2-sol:medium", "github-copilot/gemini-4-carbon:low", "other/model:high"])
def test_settings_keeps_user_audit_models(work_copilot_settings_script, role, model):
    """モデルや思考の深さを独自に選んだ値は旧既定とみなさない。"""
    existing = {
        "subagents": {
            "agentOverridesByProvider": {"github-copilot": {role: {"model": model}}},
        }
    }
    first = run(work_copilot_settings_script, json.dumps(existing))
    assert by_provider(json.loads(first))["github-copilot"][role]["model"] == model
    assert run(work_copilot_settings_script, first) == first


def test_settings_keeps_a_users_model_and_other_providers(work_copilot_settings_script):
    existing = {
        "subagents": {
            "agentOverridesByProvider": {
                "github-copilot": {"worker": {"model": "x/y"}, "reviewer": {"thinking": "low"}},
                "openrouter": {"worker": {"model": "z/w"}},
            }
        },
    }
    out = json.loads(run(work_copilot_settings_script, json.dumps(existing)))
    layer = by_provider(out)["github-copilot"]
    assert layer["worker"]["model"] == "x/y"  # 利用者の model を保つ
    assert layer["reviewer"]["thinking"] == "low"
    assert layer["reviewer"]["model"] == "github-copilot/gpt-6.2-sol:high"  # 無いものは補う
    assert by_provider(out)["openrouter"] == {"worker": {"model": "z/w"}}  # 知らないプロバイダの層は触らない


HOME_PARENT = {"defaultProvider": "github-copilot", "defaultModel": "gpt-6.2-sol", "defaultThinkingLevel": "high"}
NEON_HIGH_PARENT = {"defaultProvider": "github-copilot", "defaultModel": "gemini-4-neon", "defaultThinkingLevel": "high"}
SONNET_XHIGH_PARENT = {"defaultProvider": "github-copilot", "defaultModel": "claude-sonnet-5.5", "defaultThinkingLevel": "xhigh"}
NEON_MEDIUM_PARENT = {**NEON_HIGH_PARENT, "defaultThinkingLevel": "medium"}
SOL_PARENT = HOME_PARENT  # v0 の旧既定と現行の既定が同じ
SONNET_MAX_PARENT = {"defaultProvider": "github-copilot", "defaultModel": "claude-sonnet-5.5", "defaultThinkingLevel": "max"}
HOME_PARENT_MIGRATION = "dotfilesHomeCopilotParentMigrated"


def _parent(out: dict) -> dict:
    return {k: out.get(k) for k in HOME_PARENT}


@pytest.mark.parametrize("existing", [
    {}, SOL_PARENT, NEON_MEDIUM_PARENT,
    {**NEON_MEDIUM_PARENT, HOME_PARENT_MIGRATION: True},
    {**NEON_HIGH_PARENT, HOME_PARENT_MIGRATION: 2},
    {**SONNET_XHIGH_PARENT, HOME_PARENT_MIGRATION: 3},
])
def test_home_parent_defaults_to_sol_high_and_migrates_once(home_settings_script, existing):
    first = run(home_settings_script, json.dumps(existing))
    out = json.loads(first)
    assert _parent(out) == HOME_PARENT
    assert out[HOME_PARENT_MIGRATION] == 4 and type(out[HOME_PARENT_MIGRATION]) is int
    assert run(home_settings_script, first) == first
    for manual in (SONNET_XHIGH_PARENT, NEON_MEDIUM_PARENT, NEON_HIGH_PARENT):
        reselected = json.loads(run(home_settings_script, json.dumps(out | manual)))
        assert _parent(reselected) == manual
        assert reselected[HOME_PARENT_MIGRATION] == 4


@pytest.mark.parametrize("chosen", [NEON_HIGH_PARENT, SONNET_XHIGH_PARENT])
def test_home_parent_keeps_a_value_without_the_marker_that_distributed_it(home_settings_script, chosen):
    """印が無い機の Neon high・Sonnet xhigh は、この repo が配った値ではないので保つ。"""
    out = json.loads(run(home_settings_script, json.dumps(chosen)))
    assert _parent(out) == chosen


@pytest.mark.parametrize(("migration", "chosen"), [
    (True, NEON_HIGH_PARENT),
    (True, SOL_PARENT),
    (True, SONNET_MAX_PARENT),
    (False, NEON_MEDIUM_PARENT),
    (1, NEON_MEDIUM_PARENT),
    (2, NEON_MEDIUM_PARENT),
    (2, SOL_PARENT),
    (3, NEON_MEDIUM_PARENT),
    (3, NEON_HIGH_PARENT),
    (True, SONNET_XHIGH_PARENT),
    (2, SONNET_XHIGH_PARENT),
    (4, SONNET_XHIGH_PARENT),
    ("3", SONNET_XHIGH_PARENT),
    ("1", NEON_MEDIUM_PARENT),
    (2.0, NEON_HIGH_PARENT),
])
def test_home_parent_migration_preserves_manual_choices_and_distinguishes_bool_from_int(
    home_settings_script, migration, chosen,
):
    existing = {**chosen, HOME_PARENT_MIGRATION: migration}
    first = run(home_settings_script, json.dumps(existing))
    out = json.loads(first)
    assert _parent(out) == chosen
    assert out[HOME_PARENT_MIGRATION] == 4 and type(out[HOME_PARENT_MIGRATION]) is int
    assert run(home_settings_script, first) == first


@pytest.mark.parametrize("custom", [
    {"enabledModels": ["github-copilot/claude-sonnet-5.5:xhigh", "github-copilot/*"]},
    {"modelThinkingLevels": {"github-copilot/claude-sonnet-5.5": "high"}},
    {"modelThinkingLevels": {"github-copilot/gpt-6.2-sol": "high"}},
])
def test_home_parent_does_not_migrate_custom_model_scope_or_effort(home_settings_script, custom):
    old = SONNET_XHIGH_PARENT | {HOME_PARENT_MIGRATION: 3} | custom
    out = json.loads(run(home_settings_script, json.dumps(old)))
    assert _parent(out) == SONNET_XHIGH_PARENT
    assert all(out[key] == value for key, value in custom.items())


@pytest.mark.parametrize(
    "chosen",
    [
        {**SONNET_MAX_PARENT, "defaultThinkingLevel": "medium"},  # 思考の深さだけ違う = 利用者の選択
        {**SONNET_MAX_PARENT, "defaultModel": "claude-opus-5.5"},
        {"defaultProvider": "github-copilot"},  # 一部だけ書いてある
        {"defaultModel": None},  # 明示の null と未指定を区別する
    ],
)
def test_home_parent_default_keeps_a_users_choice(tmp_path, chosen):
    home = script(SETTINGS_MODIFY, tmp_path, "modify_settings_home.py", "applejxd")
    out = json.loads(run(home, json.dumps(chosen)))
    assert {k: out[k] for k in HOME_PARENT if k in out} == chosen


def test_home_ignores_work_profile(home_settings_script, tmp_path):
    home = script(SETTINGS_MODIFY, tmp_path, "modify_settings_home_profile.py", "applejxd", data={"work_pi_profile": "copilot"})
    assert run(home, "{}") == run(home_settings_script, "{}")


def test_explicit_work_copilot_matches_the_unset_profile(settings_script, work_copilot_settings_script):
    assert run(work_copilot_settings_script, "{}") == run(settings_script, "{}")


def test_home_and_work_default_to_copilot_and_bedrock_is_opt_in(
    home_settings_script, settings_script, work_bedrock_settings_script
):
    """家・会社とも既定は Copilot、会社で work_pi_profile = bedrock を指定したときだけ Bedrock。"""
    assert json.loads(run(home_settings_script, "{}"))["enabledModels"] == ["github-copilot/*"]
    work_default = json.loads(run(settings_script, "{}"))
    assert work_default["defaultProvider"] == "github-copilot"
    assert work_default["defaultModel"] == "gemini-4-neon"
    assert work_default["defaultThinkingLevel"] == "medium"
    assert work_default["enabledModels"] == ["github-copilot/gemini-4-neon", "github-copilot/*"]
    work_bedrock = json.loads(run(work_bedrock_settings_script, "{}"))
    assert work_bedrock["defaultProvider"] == "amazon-bedrock"
    assert work_bedrock["defaultModel"] == "us.anthropic.claude-sonnet-5-5"
    assert work_bedrock["defaultThinkingLevel"] == "medium"
    assert work_bedrock["enabledModels"] == ["amazon-bedrock/us.anthropic.claude-sonnet-5-5", "amazon-bedrock/*"]


def test_neon_compaction_default_applies_at_home_and_work(
    home_settings_script, settings_script, work_bedrock_settings_script
):
    """会社 Copilot でも github-copilot/gemini-4-neon に reserveTokens = 650000 が設定される。"""
    neon = "github-copilot/gemini-4-neon"
    for target in (home_settings_script, settings_script, work_bedrock_settings_script):
        overrides = json.loads(run(target, "{}"))["compaction"]["modelOverrides"]
        assert overrides[neon] == {"reserveTokens": 650000}


def test_assigned_models_never_use_haiku():
    """割り当てるモデル (PROVIDER_AGENT_MODELS) は、Haiku を使わない。"""
    source = (HOME_SRC / ".chezmoitemplates" / "modify_pi_stock_settings.py.tmpl").read_text(encoding="utf-8")
    models = re.findall(r'"((?:github-copilot|amazon-bedrock)/[^"]+)"', source[source.index("PROVIDER_AGENT_MODELS") :])
    assert len(models) >= 12
    for model in models:
        assert "haiku" not in model


def test_settings_is_idempotent(settings_script):
    first = run(settings_script, "{}")
    assert run(settings_script, first) == first


# --- permission の方針 --------------------------------------------------


def test_permission_policy_for_subagents():
    permission = json.loads(POLICY.read_text(encoding="utf-8"))["permission"]
    assert permission["subagent_launch"] == "allow"  # workflow の子の起動。当面は許可 (ask へ戻せば、子ごとに内容を見られる)
    # pi-subagents 0.91.0 の 9 本 (起動・一覧・状況・誘導・再開・停止・待機・返信・workflow) と、常時登録の 2 本は許可
    for name in (
        "subagent",
        "subagent_agents",
        "subagent_status",
        "subagent_steer",
        "subagent_resume",
        "subagent_stop",
        "subagent_wait",
        "subagent_reply",
        "subagent_workflow",
        "subagent_child_command",
        "subagent_dismiss",
    ):
        assert permission[name] == "allow", name
    # 0.91.0 で廃止されたツールの規則は残さない (残すと存在しない道具を許可し続ける)
    for retired in ("subagents_enable", "subagent_supervisor", "bg_wait"):
        assert retired not in permission, retired
    # 稀用の 10 本 (予約・ミッション・agent 定義の編集・worktree 掃除など、親の外へ残る変更) は個別の allow を置かず、既定の ask に落とす
    for rare in (
        "subagent_schedule",
        "subagent_mission",
        "subagent_lane",
        "subagent_worktree",
        "subagent_agent_edit",
        "subagent_refine",
        "subagent_watchdog",
        "subagent_inspector",
        "subagent_project",
        "subagent_spawn_budget",
    ):
        assert rare not in permission, rare
    assert permission["*"] == "ask"


# --- agent 定義 (組み込みの写し + permission) --------------------------------

AGENTS_DIR = HOME_SRC / "dot_pi" / "agent" / "agents"
COPIED_AGENTS = ("worker", "reviewer", "scout", "oracle", "researcher", "evidence-auditor")
CUSTOM_AGENTS = ("planner",)
BUILTIN_AGENTS = Path.home() / ".pi" / "agent" / "npm" / "node_modules" / "pi-subagents" / "agents"


def split_agent(text: str) -> tuple[dict, str]:
    """frontmatter (key: value の行と、インデントした入れ子 1 段) と本文に分ける。yaml に依らない (skip させない)。"""
    assert text.startswith("---\n")
    end = text.index("\n---\n", 4)
    meta: dict = {}
    current = None
    for line in text[4:end].splitlines():
        if not line.strip():
            continue
        if line.startswith((" ", "\t")):
            key, _, value = line.strip().partition(":")
            meta[current][key.strip()] = value.strip()
            continue
        key, _, value = line.partition(":")
        current = key.strip()
        meta[current] = value.strip() if value.strip() else {}
    return meta, text[end + 5 :]


@pytest.mark.parametrize("name", COPIED_AGENTS + CUSTOM_AGENTS)
def test_agent_files_deny_outside_the_working_directory(name):
    """作業ツリーの外は、確認 (誰も答えず 5 分止まる) ではなく拒否にする。"""
    meta, _ = split_agent((AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8"))
    assert meta["name"] == name
    assert meta["permission"] == {"external_directory": "deny"}


@pytest.mark.parametrize("name", COPIED_AGENTS + CUSTOM_AGENTS)
def test_agent_permission_is_valid_for_pi_subagents(name):
    """pi-subagents は permission の値に allow / ask / deny の単一の値だけを許す (入れ子の map は agent 定義が無効になる。
    bash のルールも不可)。実機で確認 (2026-11-10): 入れ子の external_directory は Invalid agent definitions になった。"""
    meta, _ = split_agent((AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8"))
    for tool, value in meta["permission"].items():
        assert value in ("allow", "ask", "deny"), (tool, value)
        assert tool != "bash"


def test_planner_starts_fresh_with_read_only_tools():
    meta, _ = split_agent((AGENTS_DIR / "planner.md").read_text(encoding="utf-8"))
    assert meta["aliases"] == "plan"
    assert "advertise" not in meta  # 0.91.0 で廃止 (subagent_agents が有効な agent を全て列挙する。残すと意味のない項目になる)
    assert meta["acceptanceRole"] == "read-only"
    assert meta["defaultContext"] == "fresh"
    tools = {tool.strip() for tool in meta["tools"].split(",")}
    assert tools == READ_ONLY
    assert not tools & WRITE_TOOLS


@pytest.mark.skipif(not BUILTIN_AGENTS.is_dir(), reason="pi-subagents が入っていない (写しの食い違いは未検査)")
@pytest.mark.parametrize("name", COPIED_AGENTS)
def test_agent_files_match_the_builtin_except_permission(name):
    """組み込みの agent の写しである。permission 以外は無改変 (パッケージの版を上げたら、写し直す)。"""
    ours_meta, ours_body = split_agent((AGENTS_DIR / f"{name}.md").read_text(encoding="utf-8"))
    builtin_meta, builtin_body = split_agent((BUILTIN_AGENTS / f"{name}.md").read_text(encoding="utf-8"))
    ours_meta.pop("permission")
    assert ours_meta == builtin_meta
    assert ours_body == builtin_body




# --- 常設の委譲の指示 ---------------------------------------------------------

INSTRUCTIONS = HOME_SRC / ".chezmoitemplates" / "agent-instructions-stock.md"


def test_standing_delegation_instruction_authorizes_the_subagent_roles():
    """pi-subagents は「利用者の指示で委譲を求められたときだけ」子を起動する。常設の指示がその指示に当たる。"""
    text = INSTRUCTIONS.read_text(encoding="utf-8")
    assert "## 委譲（サブエージェント）" in text
    assert "利用者があらかじめ出している指示" in text
    assert "`subagent` に委譲できる" in text
    for role in ("scout", "researcher", "planner", "reviewer", "worker", "oracle"):
        assert f"`{role}`" in text, role
    assert "`async: true`" in text
    assert "自己申告を信じない" in text
    # 小さな作業は委譲しない (閾値が低くて過剰に委譲しないように、先頭の近くで除外する)。利用者の「委譲しないで」に従う
    assert text.index("小さな作業は委譲しない") < text.index("委譲してよい場面")
    assert "委譲しないで" in text
    # 承認が要る操作は任せない
    assert "`push`" in text and "`chezmoi apply`" in text
