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
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODIFIER = ROOT / "home/.chezmoitemplates/modify_pi_stock_settings.py.tmpl"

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
HOME_CURRENT = ("gpt-6.2-sol", "high")
PARENT_LEGACY = (
    ("gpt-6.2-sol", "high"),
    ("gemini-4-neon", "medium"),
    ("gemini-4-neon", "high"),
    ("claude-sonnet-5.5", "xhigh"),
)
HOME_MIGRATIONS = {
    "missing": {0, 1},
    "null": {0, 1},
    "old-bool": {1},
    "v2": {2},
    "v3": {3},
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
    "v4": 4,
    "string": "2",
    "broken": [2],
}


def _assert_parent(run):
    choices = (ABSENT, *PARENT_LEGACY, ("custom", "minimal"), (True, "medium"))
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
        assert _json(after[HOME_PARENT]) == "4", ("親マーカーは整数", where)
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
        scout="claude-sonnet-5.6:medium",
        researcher="claude-sonnet-5.6:high",
        worker="claude-sonnet-5.6:high",
        reviewer="gpt-6.2-sol:xhigh",
        oracle="gpt-6.2-sol:xhigh",
        planner="gpt-6.2-sol:xhigh",
        **{"evidence-auditor": "gpt-6.2-sol:xhigh"},
    ),
    "copilot": dict(
        scout="claude-sonnet-5.6:medium",
        researcher="claude-sonnet-5.6:medium",
        worker="claude-sonnet-5.6:high",
        reviewer="gpt-6.2-sol:high",
        oracle="gpt-6.2-sol:high",
        planner="gpt-6.2-sol:high",
        **{"evidence-auditor": "gpt-6.2-sol:high"},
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


# 自宅の世代 1 の既定。世代 1 以下の機だけ移す (CHILD_LEGACY["home"] は印の導入前だけ)。
HOME_V1_LEGACY = {
    "scout": ("claude-sonnet-5.5:medium",),
    "researcher": ("claude-sonnet-5.5:high",),
    "worker": ("claude-sonnet-5.5:high",),
}
# 会社 Copilot の直前の既定。管理中の値だけ移す。
WORK_MANAGED_LEGACY = {
    "scout": ("claude-sonnet-5.5:medium",),
    "researcher": ("gemini-4-neon:medium",),
    "worker": ("gpt-6.2-sol:xhigh", "gpt-6.2-sol:high"),
    "reviewer": ("claude-sonnet-5.5:high",),
    "evidence-auditor": ("claude-sonnet-5.5:high",),
    "oracle": ("claude-opus-5.5:medium",),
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
CHILD_MARKERS = (ABSENT, True, False, 0, 1, 2, 1.0, "1", {"bad": 1})


def _generation(marker):
    return marker if type(marker) is int else 0


def _assert_children(run):
    for profile, defaults in CHILD_DEFAULTS.items():
        provider = PROFILES[profile]
        inactive = BEDROCK if provider == COPILOT else COPILOT
        for role, current in defaults.items():
            old = CHILD_LEGACY[profile].get(role, ())
            if provider == COPILOT:
                old = tuple(dict.fromkeys((*old, COPILOT_BASELINE[role])))
            v1 = HOME_V1_LEGACY.get(role, ()) if profile == "home" else ()
            tracked = WORK_MANAGED_LEGACY.get(role, ()) if profile == "copilot" else ()
            markers = CHILD_MARKERS if profile == "home" else (ABSENT,)
            values = (
                ABSENT,
                None,
                False,
                1,
                ["broken"],
                "custom:medium",
                *dict.fromkeys((current, *old, *v1, *tracked)),
            )
            records = (None, "same", "custom:record", *tracked) if profile == "copilot" else (None,)
            for marker, selected, record in product(markers, values, records):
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
                recorded = (
                    model if record == "same" else record and f"{provider}/{record}"
                )
                if not isinstance(recorded, str):
                    recorded = None
                if recorded:
                    before[WORK_STATE] = {"managedModels": {role: recorded}}
                where = (role, marker, selected, record)
                after = _check_transition(run, profile, before, where)
                layers = after["subagents"]["agentOverridesByProvider"]
                got = layers[provider][role]
                if profile == "home":
                    generation = _generation(marker)
                    migrate = (generation < 1 and selected in old) or (
                        generation <= 1 and selected in v1
                    )
                else:
                    # 記録と違う値は利用者の変更。記録と同じ値だけが管理中の旧既定。
                    edited = recorded is not None and selected is not ABSENT and model != recorded
                    managed = recorded is not None and model == recorded
                    migrate = not edited and (selected in old or (managed and selected in tracked))
                expected = f"{provider}/{current}" if selected is ABSENT or migrate else model
                assert _json(got) == _json({**entry, "model": expected}), (
                    "子の既定",
                    profile,
                    migrate,
                    where,
                    got,
                    expected,
                )
                assert layers[inactive]["userRole"] == other["userRole"], (profile, where)
                if profile == "copilot":
                    # 書いた役だけ記録を更新し、それ以外の記録は消さない。今の既定と同じ値は管理中にしない。
                    wrote = selected is ABSENT or (migrate and selected != current)
                    owned = after[WORK_STATE].get("managedModels", {}).get(role)
                    assert owned == (f"{provider}/{current}" if wrote else recorded), (
                        "管理の記録",
                        where,
                        owned,
                    )
                if profile == "home":
                    assert _json(after[HOME_CHILD]) == "2", ("子マーカーは整数", where)


def _assert_inactive_copilot(run):
    """Bedrock へ切り替えたときの Copilot 層と、戻したときの値。"""
    for role, current in CHILD_DEFAULTS["copilot"].items():
        old = tuple(
            dict.fromkeys((*CHILD_LEGACY["copilot"].get(role, ()), COPILOT_BASELINE[role]))
        )
        tracked = WORK_MANAGED_LEGACY.get(role, ())
        values = tuple(dict.fromkeys(("custom:medium", current, *old, *tracked)))
        for selected, record in product(values, (None, "same", "custom:record", *tracked)):
            model = f"{COPILOT}/{selected}"
            entry = {"model": model, "future": [False, 0]}
            before = {
                **CUSTOM,
                "subagents": {"agentOverridesByProvider": {COPILOT: {role: entry}}},
            }
            recorded = model if record == "same" else record and f"{COPILOT}/{record}"
            if recorded:
                before[WORK_STATE] = {"managedModels": {role: recorded}}
            where = ("inactive", role, selected, record)
            after = _check_transition(run, "bedrock", before, where)
            edited = recorded is not None and model != recorded
            removed = recorded == model or (
                recorded is None and selected in old and selected != current
            )
            got = after["subagents"]["agentOverridesByProvider"][COPILOT][role]
            assert got == ({"future": entry["future"]} if removed else entry), (where, got)
            owned = after.get(WORK_STATE, {}).get("managedModels", {}).get(role)
            assert owned == (recorded if edited else None), ("管理の記録", where, owned)
            back = _check_transition(run, "copilot", after, where)
            restored = back["subagents"]["agentOverridesByProvider"][COPILOT][role]["model"]
            assert restored == (f"{COPILOT}/{current}" if removed else model), (where, restored)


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
        retired = choice == legacy and _generation(marker) < 1
        if retired:
            del retained["model"]
        actual = after["subagents"]["agentOverridesByProvider"][COPILOT].get("delegate")
        assert actual == (None if retired and not retained else retained), (where, actual, retained)


def test_formal_stock_settings_exhaustive_and_canary(modify):
    def spec(run):
        _assert_parent(run)
        _assert_children(run)
        _assert_inactive_copilot(run)
        _assert_retired_delegate(run)
        for profile, raw in product(
            PROFILES, ("  {", '{"theme": "壊れた"', "null", "false", " 1 ", '[{"key": 1}]', '"x"')
        ):
            assert run(profile, raw) == raw, ("破損入力と非 object は原文保持", profile, raw)

    def drop_custom(profile, text):
        data = json.loads(modify(profile, text))
        return _json({key: value for key, value in data.items() if key != "futureSetting"})

    # 壊した版は対象の条件に当たる入力だけを書き換える。常に再直列化すると、
    # 狙った契約ではなくキー順の違い (冪等性) で落ちる。
    def confuse_marker(profile, text):
        data = json.loads(text)
        if profile == "home" and data.get(HOME_CHILD) is True:
            data[HOME_CHILD] = 1
            text = _json(data)
        return modify(profile, text)

    def forget_generation(profile, text):
        data = json.loads(text)
        if profile == "home" and type(data.get(HOME_CHILD)) is int and data[HOME_CHILD] == 1:
            del data[HOME_CHILD]
            text = _json(data)
        return modify(profile, text)

    def forget_edited_record(profile, text):
        # 旧実装の再現: 値が記録と違う役の記録を捨てる。壊れた入力はそのまま通す。
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return modify(profile, text)
        if profile == "home" or not isinstance(data, dict) or WORK_STATE not in data:
            return modify(profile, text)
        layer = data.get("subagents", {}).get("agentOverridesByProvider", {}).get(COPILOT, {})
        records = data[WORK_STATE].get("managedModels", {})
        for role in list(records):
            if "model" in layer.get(role, {}) and layer[role]["model"] != records[role]:
                del records[role]
                text = _json(data)
        return modify(profile, text)

    assert json.loads(modify("home", "{}"))["defaultModel"] == HOME_CURRENT[0]
    spec(modify)
    # 壊した版ごとに、破れるはずの契約（違反の見出し）を対にする。世代の印は、期待が移行する/保つの向きと値まで照合する。
    mutants = {
        "管理外キーを落とす": ("管理外キー", drop_custom),
        "bool True を子マーカー整数 1 と同一視する": (
            r"子の既定', 'home', True, \('\w+', True,",
            confuse_marker,
        ),
        "世代 1 の機を印の導入前として扱う": (r"子の既定', 'home', False, \('\w+', 1,", forget_generation),
        "記録と違う値の記録を捨てる": (r"管理の記録', \(.*'custom:record'\), None\)", forget_edited_record),
    }
    assert len(mutants) == 4
    for name, (violation, mutant) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            spec(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")


@pytest.mark.parametrize(("key", "next_version"), ((HOME_PARENT, 5), (HOME_CHILD, 3)))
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
