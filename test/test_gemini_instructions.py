"""`~/.gemini/GEMINI.md` (Gemini CLI・agy の全体の指示) の生成 (`home/dot_gemini/GEMINI.md.tmpl`) の試験。

pi・Codex と共有する汎用の節 (`agent-instructions-common.md`) と、家の機の節 (`agent-instructions-home.md`) から生成する。
守ることは次の 3 つ。

1. 共通の節が 1 回だけ入り、家の機の節は家の機 (is-work でない) だけに入る (会社の機へ tailnet の指示を出さない)。
2. pi 固有の指示 (委譲・膠着時の診断・ハンドオフ札など) を出さない。
3. agy の 1 ファイルあたりの上限 (24,000 バイト。超えると行の境界で切られる) に収まる。
see docs/spec/cli-management.md#geminimd指示
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME_SRC = ROOT / "home"
TEMPLATES = HOME_SRC / ".chezmoitemplates"
GEMINI_TEMPLATE = HOME_SRC / "dot_gemini" / "GEMINI.md.tmpl"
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


def render(*, os_name: str, username: str) -> str:
    chezmoi = shutil.which("chezmoi")
    if chezmoi is None:
        pytest.skip("chezmoi is not installed")
    context = {"chezmoi": {"os": os_name, "username": username, "kernel": {"osrelease": "Linux"}}}
    wrapped = "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}" + GEMINI_TEMPLATE.read_text(encoding="utf-8") + "{{ end }}"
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
    assert section("agent-instructions-home.md") in home
    assert "tailscale" not in work  # 会社の機へ家の機の節 (tailnet) を出さない


@pytest.mark.parametrize("username", ["applejxd", "worker"])
def test_no_pi_only_instructions_and_it_fits_the_agy_limit(username):
    text = render(os_name="linux", username=username)

    for word in PI_ONLY_WORDS:
        assert word not in text, word
    assert len(text.encode("utf-8")) < AGY_RULE_FILE_LIMIT_BYTES
    assert text.endswith("\n") and not text.endswith("\n\n")
