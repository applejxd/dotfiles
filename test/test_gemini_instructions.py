"""`~/.gemini/GEMINI.md` (Gemini CLI・agy の全体の指示) の生成 (`home/dot_gemini/GEMINI.md.tmpl`) の試験。

Pi と共有する汎用の節に、家の機だけ共通の家向け指示と T3 Code 向けの委譲指示を足す。
守ることは次の 3 つ。

1. 共通の節が 1 回だけ入り、tailnet と agy 固有の T3 Code 委譲指示は家の機 (is-work でない) だけに入る。
2. pi 固有の指示 (委譲・膠着時の診断・ハンドオフ札など) を出さない。
3. agy の 1 ファイルあたりの上限 (24,000 バイト。超えると行の境界で切られる) に収まる。
Antigravity のスキル発見設定には、T3 Code でも使える配布スキルだけを載せる。
see docs/spec/cli-management.md#geminimd指示
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME_SRC = ROOT / "home"
TEMPLATES = HOME_SRC / ".chezmoitemplates"
GEMINI_TEMPLATE = HOME_SRC / "dot_gemini" / "GEMINI.md.tmpl"
AGY_SKILLS_TEMPLATE = HOME_SRC / "dot_gemini" / "config" / "skills.json.tmpl"
# agy が 1 つの指示ファイルを読む上限 (内蔵の docs `agy-customizations/docs/rules.md`、agy 1.6.1)。超えると行の境界で切る
AGY_RULE_FILE_LIMIT_BYTES = 24_000
# pi 固有の指示に出る語。GEMINI.md に出たら、共有してはいけない節が混ざっている
PI_ONLY_WORDS = (
    "## 委譲",
    "subagent",
    "agy-exec",
    "oracle",
    "scout",
    "worker",
    "pi-permission",
    "## 複雑な不具合の修正が膠着したとき",
    "ハンドオフ札",
    "bg_run",
    "agentScope",
    "watchdog",
)


def execute_with_context(template: Path, context: dict) -> str:
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    wrapped = "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}" + template.read_text(encoding="utf-8") + "{{ end }}"
    done = subprocess.run(
        [chezmoi, "--source", str(ROOT), "execute-template"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=dict(os.environ),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def render(*, os_name: str, username: str) -> str:
    context = {"chezmoi": {"os": os_name, "username": username, "kernel": {"osrelease": "Linux"}}}
    return execute_with_context(GEMINI_TEMPLATE, context)


def section(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8").strip()


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_common_section_is_in_every_machine_and_the_home_section_only_at_home(os_name):
    home = render(os_name=os_name, username="applejxd")
    work = render(os_name=os_name, username="worker")

    for text in (home, work):
        assert text.startswith("# 個人用カスタム指示（Gemini / Antigravity 用）\n")
        assert text.count(section("agent-instructions-common.md")) == 1
        assert text.count("## 応答・書式・検証") == 1
        for marker in (
            "差分パッチ全文",
            "同じ worktree 内の `.tmp/review/`",
            "`bash`・別 worktree への `cd`・作業ツリー外の読取を禁止",
            '`t3_thread_send`（`mode: "queue"`）',
            "監視状況（`tachy pr --wait` 中／監視なし）",
            "受領ターン",
            "`watch_pull_request`",
            "`archive 可` / `settle 可（保留・後で確認）` / `継続`",
        ):
            assert text.count(marker) == 1, marker
    assert section("agent-instructions-home.md") in home
    assert "tailscale" not in work  # 会社の機へ家の機の節 (tailnet) を出さない


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_agy_t3_delegation_instructions_are_only_in_the_home_profile(os_name):
    home = render(os_name=os_name, username="applejxd")
    work = render(os_name=os_name, username="worker")
    heading = "## T3 Code での委譲と役割分担"

    assert home.count(heading) == 1
    assert home.index(heading) > home.index(section("agent-instructions-home.md"))
    t3_section = home.split(heading, 1)[1]
    assert heading not in work
    # ツール名は共通の別環境委譲規約にも出るため、agy 固有の指示だけを検査する。
    for marker in (
        "自宅機でのみ使う",
        "ADR-0037",
        "自作 MCP の宣言は Pi に集約し、agy には追加しない",
        "X 検索は `xsearch`、ウェブ検索は `websearch` が使える Pi 環境",
        "調査・実装・テスト・レビューは `delegate_task` で Pi に積極的に委譲する",
        "gemini-4-neon",
        "別系統の候補が尽きたら同系統で済ませず未監査として止める",
        "`claude-sonnet-5.6` → `claude-sonnet-5.5` → `gpt-6.2-sol`",
        "フォールバック親は Pi / `github-copilot/gpt-6.2-sol`",
        '`model: "github-copilot/claude-sonnet-5.6"`',
        '`model: "github-copilot/gpt-6.2-sol"`',
        '`providerInstanceId: "pi"`、`model: "openai-codex/gpt-6.3-astra"`、`thinking: "high"`',
    ):
        assert marker in t3_section
        assert marker not in work
    assert 'providerInstanceId: "codex"' not in t3_section

    for marker in (
        "## 自宅機での実行先",
        "`codex --cloud`",
        "`codex exec --cloud`",
        "`gh agent-task create --repo github.com/<owner>/<repo> --base main '<指示>'`",
        "対話型の `copilot --cloud` は未実測",
        "`agy --remote-agent`",
    ):
        assert marker in home
        assert marker not in work


@pytest.mark.parametrize("username", ["applejxd", "worker"])
def test_no_pi_only_instructions_and_it_fits_the_agy_limit(username):
    text = render(os_name="linux", username=username)

    for word in PI_ONLY_WORDS:
        assert word not in text, word
    assert len(text.encode("utf-8")) < AGY_RULE_FILE_LIMIT_BYTES
    assert text.endswith("\n") and not text.endswith("\n\n")


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_agy_discovers_only_the_multi_lens_brainstorm_skill(os_name):
    assert not AGY_SKILLS_TEMPLATE.with_suffix("").exists()
    # chezmoi の homeDir は Windows でも / 区切り。
    home_dir = "C:/Users/Test User" if os_name == "windows" else "/home/tester"
    path_type = PureWindowsPath if os_name == "windows" else PurePosixPath
    text = execute_with_context(AGY_SKILLS_TEMPLATE, {"chezmoi": {"os": os_name, "homeDir": home_dir}})
    config = json.loads(text)

    (entry,) = config["entries"]
    assert "~" not in entry["path"]
    skills_path = path_type(entry["path"])
    assert skills_path.is_absolute()
    assert skills_path == path_type(home_dir) / ".agents" / "skills"
    assert entry["include_only"] == ["multi-lens-brainstorm"]
    assert text == json.dumps(config, indent=2) + "\n"
    for name in entry["include_only"]:
        assert (HOME_SRC / "dot_agents" / "skills" / name / "SKILL.md").is_file(), name
