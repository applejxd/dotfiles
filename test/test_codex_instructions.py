"""Codex の指示 (`~/.codex/AGENTS.md`) と実行規則 (`~/.codex/rules/*.rules`) の試験。

AGENTS.md は pi と共有する汎用の節 (`agent-instructions-common.md`) と家の機の節だけから生成する。pi 固有の指示 (委譲・
膠着時の診断・権限の回避) は混ぜない。実行規則は、`allow` が「サンドボックスの外で承認なしに実行」を意味するので、
許可・確認・禁止の一覧を試験に写して固定する (規則を変えるときは、この一覧も同じ変更で直す)。
描画と規則一覧は Codex なしでも検査する。Codex があれば `execpolicy check` で実際の Starlark 読み込みと代表判定も照合する。
see docs/spec/cli-management.md#codex-の設定
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME_SRC = ROOT / "home"
TEMPLATES = HOME_SRC / ".chezmoitemplates"
CODEX_SRC = HOME_SRC / "dot_codex"
RULES_DIR = CODEX_SRC / "rules"
# Codex が AGENTS.md を読む上限 (project_doc_max_bytes の既定。超えると後半が黙って切れる)
AGENTS_MD_LIMIT_BYTES = 32 * 1024
# pi 固有の指示に出る語。Codex の AGENTS.md に出たら、共有してはいけない節が混ざっている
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


def chezmoi_bin() -> str:
    found = shutil.which("chezmoi")
    if found is None:
        pytest.skip("chezmoi is not installed")
    return found


def render_template(source: str, *, os_name: str, username: str) -> str:
    context = {"chezmoi": {"os": os_name, "username": username, "kernel": {"osrelease": "Linux"}}}
    wrapped = "{{ with " + json.dumps(json.dumps(context)) + " | fromJson }}" + source + "{{ end }}"
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        env=dict(os.environ),
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def render_source(path: Path, *, os_name: str = "linux", username: str = "applejxd") -> str:
    return render_template(path.read_text(encoding="utf-8"), os_name=os_name, username=username)


# --- AGENTS.md ----------------------------------------------------------------------------------------------------


def common_section() -> str:
    return (TEMPLATES / "agent-instructions-common.md").read_text(encoding="utf-8").strip()


@pytest.mark.parametrize("os_name", ["linux", "windows"])
def test_codex_agents_md_has_common_instructions_and_the_home_section_only_at_home(os_name):
    home = render_source(CODEX_SRC / "AGENTS.md.tmpl", os_name=os_name, username="applejxd")
    work = render_source(CODEX_SRC / "AGENTS.md.tmpl", os_name=os_name, username="worker")
    home_section = (TEMPLATES / "agent-instructions-home.md").read_text(encoding="utf-8").strip()

    assert common_section() in home
    assert common_section() in work
    assert home_section in home
    assert "tailscale" not in work  # 会社の機へ家の機の節 (tailnet) を出さない (.chezmoiignore の除外が外れても漏れない)
    assert home.count("## 応答・書式・検証") == 1


@pytest.mark.parametrize("username", ["applejxd", "worker"])
def test_codex_agents_md_has_no_pi_only_instructions_and_fits_the_codex_limit(username):
    text = render_source(CODEX_SRC / "AGENTS.md.tmpl", username=username)

    for word in PI_ONLY_WORDS:
        assert word not in text, word
    assert len(text.encode("utf-8")) < AGENTS_MD_LIMIT_BYTES
    assert text.endswith("\n") and not text.endswith("\n\n")


@pytest.mark.parametrize("username", ["applejxd", "worker"])
def test_pi_stock_instructions_still_start_with_the_common_section(username):
    """共通の節を切り出しても、pi の AGENTS.md は同じ並び (共通の節 → 委譲 → …) で出る。"""
    text = render_source(HOME_SRC / "dot_pi/agent/AGENTS.md.tmpl", username=username)

    assert text.startswith("# 個人用カスタム指示（汎用版）\n")
    assert text.index(common_section()) < text.index("## 委譲（サブエージェント）")
    assert text.count(common_section()) == 1
    assert text.index("## 委譲（サブエージェント）") < text.index("## 複雑な不具合の修正が膠着したとき")


# --- rules/*.rules --------------------------------------------------------------------------------------------------


class Rule:
    def __init__(self, pattern, decision="allow", justification=None, match=(), not_match=()):
        assert isinstance(pattern, list) and pattern, "pattern は空でないリスト"
        assert decision in {"allow", "prompt", "forbidden"}, decision
        assert justification is None or justification.strip(), "justification は空にしない"
        self.pattern = pattern
        self.decision = decision
        self.match = list(match)
        self.not_match = list(not_match)

    def key(self) -> tuple[str, ...]:
        return tuple(e if isinstance(e, str) else "|".join(e) for e in self.pattern)

    def matches(self, argv: list[str]) -> bool:
        if len(argv) < len(self.pattern):
            return False
        return all(
            argv[i] == e if isinstance(e, str) else argv[i] in e for i, e in enumerate(self.pattern)
        )


def load_rules(path: Path) -> list[Rule]:
    """`.rules` は Starlark だが、使うのは `prefix_rule(...)` の呼び出しだけ。Python として評価して拾う。"""
    found: list[Rule] = []

    def prefix_rule(**kwargs):
        found.append(Rule(**kwargs))

    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), {"prefix_rule": prefix_rule})
    return found


def all_rules() -> list[tuple[str, Rule]]:
    return [(p.name, r) for p in sorted(RULES_DIR.glob("*.rules")) for r in load_rules(p)]


# 配る規則の全て。allow は「サンドボックスの外で承認なしに実行」なので、ここへ足す・外すときは根拠を docs にも書く
EXPECTED = {
    "docker.rules": {
        ("docker", "ps"): "allow",
        ("docker", "images"): "allow",
        ("docker", "logs"): "allow",
        ("docker", "inspect"): "allow",
        ("docker", "run"): "prompt",
        ("docker", "exec"): "prompt",
        ("docker", "build"): "prompt",
        ("docker", "rm"): "prompt",
        ("docker", "rmi"): "prompt",
        ("docker", "system", "prune"): "forbidden",
    },
    "gh.rules": {
        ("gh", "pr", "view"): "prompt",
        ("gh", "pr", "list"): "allow",
        ("gh", "issue", "list"): "allow",
        ("gh", "issue", "view"): "allow",
        ("gh", "repo", "view"): "allow",
        ("gh", "run", "list"): "allow",
        ("gh", "run", "view"): "allow",
        ("gh", "pr", "create"): "prompt",
        ("gh", "pr", "merge"): "prompt",
        ("gh", "pr", "checkout"): "prompt",
        ("gh", "issue", "create"): "prompt",
        ("gh", "issue", "close"): "prompt",
        ("gh", "repo", "clone"): "prompt",
    },
    "git.rules": {
        ("git", "log"): "allow",
        ("git", "status"): "allow",
        ("git", "diff"): "allow",
        ("git", "add"): "prompt",
        ("git", "commit"): "prompt",
        ("git", "push"): "prompt",
        ("git", "push", "--force"): "forbidden",
        ("git", "push", "-f"): "forbidden",
        ("git", "push", "--force-with-lease"): "forbidden",
        ("git", "reset"): "prompt",
        ("git", "clean"): "prompt",
        ("git", "branch", "-D"): "prompt",
    },
    "python.rules": {
        ("pip|pip3",): "forbidden",
        ("python|python3", "-m", "pip"): "forbidden",
    },
    "text_filters.rules": {
        ("grep",): "allow",
        ("sed",): "prompt",
    },
}
# 引数で別のコマンドを起動したりファイルへ書いたりできるので、サンドボックスの外で承認なしに動かす (allow) 対象にしない
NEVER_ALLOW = ("rg", "awk", "sed", "find", "xargs", "env", "bash", "sh", "zsh", "python", "python3", "node", "uv", "uvx", "tachy")


def test_the_distributed_rules_are_exactly_the_reviewed_set():
    actual: dict[str, dict[tuple[str, ...], str]] = {}
    for name, rule in all_rules():
        assert rule.key() not in actual.setdefault(name, {}), f"{name}: 同じ prefix が二重 {rule.key()}"
        actual[name][rule.key()] = rule.decision

    assert actual == EXPECTED
    assert {p.name for p in RULES_DIR.iterdir()} == set(EXPECTED)  # 一覧に無い規則ファイルを黙って配らない


def test_no_rule_allows_a_command_that_can_run_other_commands_outside_the_sandbox():
    for name, rule in all_rules():
        if rule.decision == "allow":
            head = rule.pattern[0]  # 文字列か、候補の列 (["rg", "grep"] など)
            for command in [head] if isinstance(head, str) else head:
                assert command not in NEVER_ALLOW, f"{name}: {rule.key()}"


def test_every_rule_example_matches_as_the_rule_declares(tmp_path):
    """CLI 未導入でも例を検査し、導入済みなら Codex 自身による規則読み込みも検査する。"""
    checked = 0
    for name, rule in all_rules():
        assert rule.match, f"{name}: {rule.key()} に match の例が無い"
        for example in rule.match:
            assert rule.matches(shlex.split(example)), f"{name}: {example!r} が {rule.key()} に合わない"
            checked += 1
        for example in rule.not_match:
            assert not rule.matches(shlex.split(example)), f"{name}: {example!r} が {rule.key()} に合ってしまう"
            checked += 1
    assert checked >= 60

    codex = shutil.which("codex")
    if codex is None:
        return

    version = "Codex（バージョン未取得）"

    def invoke(*args):
        try:
            return subprocess.run(
                [codex, *args],
                env=dict(os.environ, CODEX_HOME=str(tmp_path)),
                cwd=tmp_path,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            pytest.fail(f"{version}: {args!r}: {error}")

    result = invoke("--version")
    assert result.returncode == 0 and result.stdout.strip(), (version, result.stdout, result.stderr)
    version = result.stdout.strip()
    help_result = invoke("execpolicy", "check", "--help")
    if help_result.returncode and re.search(
        r"(?:(?:unrecognized|unknown) (?:subcommand|command)|unexpected argument) ['`\"](?:execpolicy|check)['`\"]",
        help_result.stderr + "\n" + help_result.stdout,
    ):
        # 旧版では実エンジンのみ対象外。上で実行した規則例の検査結果は有効。
        return
    assert help_result.returncode == 0, (version, help_result.stdout, help_result.stderr)

    rules_args = [arg for path in sorted(RULES_DIR.glob("*.rules")) for arg in ("--rules", str(path))]
    # execpolicy は argv を照合するだけで実行しない。利用者の default.rules は入力しない。
    for argv, expected in (
        (["git", "status", "--short"], "allow"),
        (["git", "push", "origin", "main"], "prompt"),
        (["python3", "-m", "pip", "--version"], "forbidden"),
        (["git", "rev-parse", "--show-toplevel"], None),
    ):
        result = invoke("execpolicy", "check", *rules_args, "--", *argv)
        assert result.returncode == 0, (version, argv, result.stdout, result.stderr)
        try:
            decision = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            pytest.fail(f"{version}: {argv!r}: 判定結果が JSON ではない: {error}")
        context = (version, argv, expected, decision)
        assert isinstance(decision, dict), context
        assert decision.get("decision") == expected, context
        if expected is None:
            assert decision.get("matchedRules") == [], context


def test_push_with_trailing_force_option_is_not_auto_approved():
    """位置付き forbidden は後置オプションに届かない。少なくとも確認を残す。"""
    argv = ["git", "push", "origin", "main", "--force"]
    decisions = {r.decision for _, r in all_rules() if r.matches(argv)}
    assert decisions & {"prompt", "forbidden"}


@pytest.mark.parametrize(
    ("command", "decision"),
    [
        # 最も厳しい判定が勝つ (forbidden > prompt > allow)
        ("git push --force origin main", "forbidden"),
        ("git push -f origin main", "forbidden"),
        ("git push origin main", "prompt"),
        ("git log --oneline", "allow"),
        ("pip install requests", "forbidden"),
        ("python3 -m pip list", "forbidden"),
        ("docker system prune -af", "forbidden"),
        ("grep -rn TODO .", "allow"),
    ],
)
def test_the_strictest_matching_rule_decides(command, decision):
    order = {"allow": 0, "prompt": 1, "forbidden": 2}
    argv = shlex.split(command)
    decisions = [r.decision for _, r in all_rules() if r.matches(argv)]

    assert decisions, command
    assert max(decisions, key=order.__getitem__) == decision


@pytest.mark.parametrize("command", ["rg --pre ./run.sh foo", "awk 'BEGIN{system(\"id\")}'", "uv run pytest", "ls -la"])
def test_commands_without_a_rule_are_left_to_the_sandbox(command):
    """規則に無い命令は、サンドボックスと承認の方針 (config.toml) が決める。規則で外へ出さない。"""
    argv = shlex.split(command)
    assert not [r for _, r in all_rules() if r.matches(argv)], command


def test_rules_files_are_plain_lf_text_without_the_unmanaged_default_file():
    for path in RULES_DIR.glob("*.rules"):
        assert b"\r" not in path.read_bytes(), path.name
        assert os.access(path, os.X_OK) is False or os.name == "nt", f"{path.name} に実行権限が付いている"
    # Codex が承認の画面で書く default.rules は、利用者のもの。repo では持たない (chezmoi は exact_ でないので触らない)
    assert not (RULES_DIR / "default.rules").exists()
    assert not any(p.name.startswith("exact_") for p in CODEX_SRC.iterdir())
