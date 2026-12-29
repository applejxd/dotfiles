"""描画した stock settings modifier の移行を有界全探索する。

[保証済み範囲] 親と子の旧既定・現行既定・独自設定、世代マーカーの型と境界、3 プロファイルでの
冪等性・管理外データ保持。壊れた JSON とオブジェクトでない JSON の原文保持。
[未保証の境界] 任意 JSON・プロファイルをまたぐ任意長の履歴、実機での Pi モデル解決・chezmoi apply。
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODIFIER = ROOT / "home/.chezmoitemplates/modify_pi_stock_settings.py.tmpl"
sys.path.insert(0, str(ROOT / "home/dot_agents/skills/formal-verify/scripts"))
from verify_gate import audit_callable  # noqa: E402

HOME_PARENT = "dotfilesHomeCopilotParentMigrated"
HOME_CHILD = "dotfilesHomeCopilotChildMigrated"
WORK_STATE = "dotfilesWorkCopilotModels"
COPILOT, BEDROCK = "github-copilot", "amazon-bedrock"
PROFILES = {"home": COPILOT, "copilot": COPILOT, "bedrock": BEDROCK}
ABSENT = object()
CUSTOM = {"theme": "利用者テーマ", "futureSetting": [True, 1, None, {"値": [0, False]}]}


def _json(value):
    # Python の等値は True == 1・1 == 1.0。JSON の型まで比較する。
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


@pytest.fixture(scope="module")
def modify(tmp_path_factory):
    chezmoi = shutil.which("chezmoi")
    assert chezmoi, "stock modifier の描画には CI と同じ chezmoi が必要"
    root = tmp_path_factory.mktemp("stock-formal")
    (root / "chezmoi.toml").touch()
    template = MODIFIER.read_text(encoding="utf-8")
    scripts = {}
    for profile in PROFILES:
        data = dict(
            packages="npm:pi-workspace-history@1\n",
            researcherPrompt="検索",
            evidenceAuditorPrompt="出典",
            isWork="false" if profile == "home" else "true",
            workProfile=profile if profile != "home" else "copilot",
            osName="linux" if profile == "home" else "windows",
            shellPath="",
            selfUpdateScript="",
        )
        proc = subprocess.run(
            [
                chezmoi,
                "-S",
                str(root),
                "-D",
                str(root),
                "-c",
                str(root / "chezmoi.toml"),
                "execute-template",
            ],
            input="{{ with "
            + json.dumps(json.dumps(data))
            + " | fromJson }}"
            + template
            + "{{ end }}",
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=15,
        )
        script = {"__name__": "stock_settings_formal"}
        exec(compile(proc.stdout, str(MODIFIER), "exec"), script)
        scripts[profile] = script

    def run(profile, text):
        # 入出力だけ差し替え、型境界と本体の main をプロセス起動なしで検証する。
        with io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n") as out:
            stdio = SimpleNamespace(
                stdin=SimpleNamespace(buffer=io.BytesIO(text.encode())), stdout=out
            )
            scripts[profile]["sys"] = stdio
            assert scripts[profile]["main"]() == 0
            out.flush()
            return out.buffer.getvalue().decode()

    return run


def _set_if_present(obj, key, value):
    if value is not ABSENT:
        obj[key] = value


def _check_transition(run, profile, before, where):
    first = run(profile, _json(before))
    after = json.loads(first)
    preserved = {key: after[key] for key in CUSTOM if key in after}
    assert _json(preserved) == _json(CUSTOM), ("管理外キー", profile, where, preserved)
    assert run(profile, first) == first, ("冪等性", profile, where, before)
    return after


# 親の自宅移行は時系列のイベント表。完了済み世代の旧値は選び直しとして保つ。
HOME_CURRENT = ("claude-sonnet-5.5", "xhigh")
PARENT_LEGACY = (
    ("gpt-6.2-sol", "high"),
    ("gemini-4-neon", "medium"),
    ("gemini-4-neon", "high"),
)
HOME_MIGRATIONS = {
    "missing": {0, 1},
    "null": {0, 1},
    "old-bool": {1},
    "v2": {2},
}
PARENT_MARKERS = {
    "missing": ABSENT,
    "null": None,
    "old-bool": True,
    "false": False,
    "v0-int": 0,
    "v1-int": 1,
    "v2": 2,
    "v2-float": 2.0,
    "v3": 3,
    "string": "2",
    "broken": [2],
}


def _assert_parent(run):
    choices = (ABSENT, *PARENT_LEGACY, HOME_CURRENT, ("custom", "minimal"), (True, "medium"))
    for marker, choice, custom_cycle, custom_effort in product(
        PARENT_MARKERS, choices, (False, True), (False, True)
    ):
        before = dict(CUSTOM)
        _set_if_present(before, HOME_PARENT, PARENT_MARKERS[marker])
        if choice is not ABSENT:
            before.update(
                defaultProvider=COPILOT, defaultModel=choice[0], defaultThinkingLevel=choice[1]
            )
        if custom_cycle:
            before["enabledModels"] = [f"{COPILOT}/custom"]
        if custom_effort:
            before["modelThinkingLevels"] = {f"{COPILOT}/{HOME_CURRENT[0]}": "minimal"}
        where = (marker, choice, custom_cycle, custom_effort)
        after = _check_transition(run, "home", before, where)
        migrations = {PARENT_LEGACY[i] for i in HOME_MIGRATIONS.get(marker, ())}
        expected = (
            HOME_CURRENT
            if choice is ABSENT or (choice in migrations and not (custom_cycle or custom_effort))
            else choice
        )
        assert (after["defaultModel"], after["defaultThinkingLevel"]) == expected, (
            "親の既定",
            where,
            expected,
        )
        assert after["defaultProvider"] == COPILOT
        assert _json(after[HOME_PARENT]) == "3", ("親マーカーは整数", where)
        assert after["enabledModels"] == before.get("enabledModels", [f"{COPILOT}/*"]), where
        if custom_effort:
            assert after["modelThinkingLevels"] == before["modelThinkingLevels"], where

    for profile, marker, choice in product(
        ("copilot", "bedrock"), (ABSENT, True, 1, False, {}, "true"), (ABSENT, "legacy", "custom")
    ):
        provider = PROFILES[profile]
        state = {"future": {"setting": True}}
        _set_if_present(state, "parentMigrated", marker)
        before = {**CUSTOM, WORK_STATE: state, "defaultProvider": provider}
        if choice is not ABSENT:
            before["defaultModel"] = (
                ("claude-sonnet-5.5" if profile == "copilot" else "us.anthropic.claude-sonnet-5-5")
                if choice == "legacy"
                else "custom"
            )
            before["defaultThinkingLevel"] = "medium" if choice == "legacy" else "high"
        where = (marker, choice)
        after = _check_transition(run, profile, before, where)
        expected = before.get("defaultModel", "us.anthropic.claude-sonnet-5-5")
        if profile == "copilot":
            assert after[WORK_STATE]["parentMigrated"] is True, where
            if choice is ABSENT or (choice == "legacy" and marker is not True):
                expected = "gemini-4-neon"
        assert after["defaultProvider"] == provider and after["defaultModel"] == expected, (
            profile,
            where,
            expected,
        )
        assert after["enabledModels"][0] == f"{provider}/{expected}", (profile, where)
        assert after[WORK_STATE]["future"] == state["future"], (profile, where)


# docs/spec/agent-config-generation.md#pi-subagents-の設定 の役割別配分。
CHILD_DEFAULTS = {
    "home": dict(
        scout="claude-sonnet-5.5:medium",
        researcher="claude-sonnet-5.5:high",
        worker="claude-sonnet-5.5:high",
        reviewer="gpt-6.2-sol:xhigh",
        oracle="gpt-6.2-sol:xhigh",
        planner="gpt-6.2-sol:xhigh",
        **{"evidence-auditor": "gpt-6.2-sol:xhigh"},
    ),
    "copilot": dict(
        scout="claude-sonnet-5.5:medium",
        researcher="gemini-4-neon:medium",
        worker="gpt-6.2-sol:high",
        reviewer="claude-sonnet-5.5:high",
        oracle="claude-opus-5.5:medium",
        planner="gemini-4-carbon:high",
        **{"evidence-auditor": "claude-sonnet-5.5:high"},
    ),
    "bedrock": dict(
        scout="us.anthropic.claude-sonnet-5-5:low",
        researcher="us.anthropic.claude-sonnet-5-5:medium",
        worker="us.anthropic.claude-sonnet-5-5:medium",
        reviewer="us.openai.gpt-6.2-sol:high",
        oracle="us.openai.gpt-6.2-sol:high",
        planner="us.openai.gpt-6.2-sol:high",
        **{"evidence-auditor": "us.openai.gpt-6.2-sol:high"},
    ),
}
CHILD_LEGACY = {
    "home": {
        "scout": ("gemini-4-neon:medium", "claude-sonnet-5.5:high"),
        "researcher": ("gemini-4-neon:xhigh",),
        "worker": ("gpt-6.2-sol:xhigh",),
        "reviewer": ("gpt-6.1-sol:high", "claude-sonnet-5.5:high"),
        "evidence-auditor": ("gpt-6.1-sol:high", "gpt-6.2-sol:high", "claude-sonnet-5.5:high"),
        "oracle": ("claude-sonnet-5.5:xhigh", "gpt-6.1-sol:high", "gpt-6.2-sol:high"),
        "delegate": ("gemini-4-neon:high",),
    },
    "copilot": {
        "reviewer": ("gpt-6.1-sol:high", "gpt-6.2-sol:high"),
        "evidence-auditor": ("gpt-6.1-sol:high", "gpt-6.2-sol:high", "gemini-4-carbon:medium"),
        "oracle": (
            "claude-sonnet-5.5:xhigh",
            "gpt-6.1-sol:high",
            "gpt-6.2-sol:high",
            "gemini-4-carbon:high",
        ),
    },
    "bedrock": {
        "reviewer": ("us.openai.gpt-6.1-sol:high",),
        "evidence-auditor": ("us.openai.gpt-6.1-sol:high",),
        "oracle": ("us.anthropic.claude-sonnet-5-5:xhigh", "us.openai.gpt-6.1-sol:high"),
    },
}


# 役割ごとにプロファイル上書きを導入する前、Copilot 共通層に入っていた既定。
COPILOT_BASELINE = {
    "scout": "claude-sonnet-5.5:low",
    "researcher": "claude-sonnet-5.5:medium",
    "worker": "claude-sonnet-5.5:medium",
    "reviewer": "gpt-6.2-sol:high",
    "evidence-auditor": "gemini-4-carbon:medium",
    "oracle": "gemini-4-carbon:high",
    "planner": "gemini-4-carbon:high",
}
CHILD_MARKERS = (ABSENT, True, False, 0, 1, 1.0, "1", {"bad": 1})


def _assert_children(run):
    for profile, defaults in CHILD_DEFAULTS.items():
        provider = PROFILES[profile]
        inactive = BEDROCK if provider == COPILOT else COPILOT
        for role, current in defaults.items():
            old = CHILD_LEGACY[profile].get(role, ())
            if provider == COPILOT:
                old = tuple(dict.fromkeys((*old, COPILOT_BASELINE[role])))
            tracked_worker = profile == "copilot" and role == "worker"
            markers = CHILD_MARKERS if profile == "home" else (ABSENT,)
            values = (
                ABSENT,
                None,
                False,
                1,
                ["broken"],
                "custom:medium",
                *dict.fromkeys((current, *old)),
            )
            if tracked_worker:
                values = (*values, "gpt-6.2-sol:xhigh")
            for marker, selected, managed in product(
                markers, values, (False, True) if tracked_worker else (False,)
            ):
                entry = {"future": [False, 0]}
                model = f"{provider}/{selected}" if isinstance(selected, str) else selected
                _set_if_present(entry, "model", model)
                other = {"userRole": {"model": f"{inactive}/custom"}}
                before = {
                    **CUSTOM,
                    "subagents": {
                        "agentOverridesByProvider": {provider: {role: entry}, inactive: other}
                    },
                }
                _set_if_present(before, HOME_CHILD, marker)
                if managed and isinstance(model, str):
                    before[WORK_STATE] = {"managedModels": {role: model}}
                where = (role, marker, selected, managed)
                after = _check_transition(run, profile, before, where)
                layers = after["subagents"]["agentOverridesByProvider"]
                got = layers[provider][role]
                migrate = (selected in old and not (type(marker) is int and marker == 1)) or (
                    tracked_worker and managed and selected == "gpt-6.2-sol:xhigh"
                )
                expected = f"{provider}/{current}" if selected is ABSENT or migrate else model
                assert _json(got) == _json({**entry, "model": expected}), (
                    "子の既定",
                    profile,
                    where,
                    got,
                    expected,
                )
                assert layers[inactive]["userRole"] == other["userRole"], (profile, where)
                if profile == "home":
                    assert _json(after[HOME_CHILD]) == "1", ("子マーカーは整数", where)


def _assert_retired_delegate(run):
    legacy = f"{COPILOT}/{CHILD_LEGACY['home']['delegate'][0]}"
    for marker, choice, metadata in product(
        CHILD_MARKERS, (ABSENT, legacy, f"{COPILOT}/custom"), (False, True)
    ):
        entry = {"future": [False, 0]} if metadata else {}
        _set_if_present(entry, "model", choice)
        before = {
            **CUSTOM,
            "subagents": {"agentOverridesByProvider": {COPILOT: {"delegate": entry}}},
        }
        _set_if_present(before, HOME_CHILD, marker)
        where = ("delegate", marker, choice, metadata)
        after = _check_transition(run, "home", before, where)
        retained = dict(entry)
        retired = choice == legacy and not (type(marker) is int and marker == 1)
        if retired:
            del retained["model"]
        actual = after["subagents"]["agentOverridesByProvider"][COPILOT].get("delegate")
        assert actual == (None if retired and not retained else retained), (where, actual, retained)


def test_formal_stock_settings_exhaustive_and_canary(modify):
    def spec(run):
        _assert_parent(run)
        _assert_children(run)
        _assert_retired_delegate(run)
        for profile, raw in product(
            PROFILES, ("  {", '{"theme": "壊れた"', "null", "false", " 1 ", '[{"key": 1}]', '"x"')
        ):
            assert run(profile, raw) == raw, ("破損入力と非 object は原文保持", profile, raw)

    def drop_custom(profile, text):
        data = json.loads(modify(profile, text))
        return _json({key: value for key, value in data.items() if key != "futureSetting"})

    def confuse_marker(profile, text):
        data = json.loads(text)
        if profile == "home" and data.get(HOME_CHILD) is True:
            data[HOME_CHILD] = 1
        return modify(profile, _json(data))

    report = audit_callable(
        spec,
        modify,
        {
            "管理外キーを落とす": drop_custom,
            "bool True を子マーカー整数 1 と同一視する": confuse_marker,
        },
        witness_fn=lambda run: json.loads(run("home", "{}"))["defaultModel"] == HOME_CURRENT[0],
    )
    assert report["ok"], report
    assert len(report["killed_mutants"]) == 2


@pytest.mark.parametrize(("key", "next_version"), ((HOME_PARENT, 4), (HOME_CHILD, 2)))
def test_formal_stock_settings_does_not_downgrade_future_markers(modify, key, next_version):
    before = {key: next_version}
    old_parent = {
        "defaultProvider": COPILOT,
        "defaultModel": "gemini-4-neon",
        "defaultThinkingLevel": "medium",
    }
    old_child = f"{COPILOT}/{COPILOT_BASELINE['oracle']}"
    if key == HOME_PARENT:
        before.update(old_parent)
    else:
        before["subagents"] = {
            "agentOverridesByProvider": {COPILOT: {"oracle": {"model": old_child}}}
        }
    result = json.loads(modify("home", _json(before)))
    actual = result[key]
    assert type(actual) is int and actual == next_version, (key, next_version, actual)
    if key == HOME_PARENT:
        assert {field: result[field] for field in old_parent} == old_parent
    else:
        assert (
            result["subagents"]["agentOverridesByProvider"][COPILOT]["oracle"]["model"] == old_child
        )
