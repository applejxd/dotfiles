"""T3 Code サーバー設定 (~/.t3/userdata/settings.json) の modify_ スクリプトを検証する。

- 空入力からの新規生成（基本セット 4 項目）
- 既存 JSON の部分マージ（他キーと storageCleanup 内の他キーの完全温存）
- storageCleanup が非 dict だった場合の安全な dict 化
- 2 回連続適用での完全一致（冪等性）
- 壊れた JSON・ルートが非 dict JSON の無変更素通し
- 一時宛先に対する chezmoi apply（.t3/userdata ありでは更新＋残差分 0、なしでは .t3 未作成）
実機の $HOME への chezmoi apply は行わない。
see docs/spec/t3code-remote-access.md#t3-code-サーバー設定の部分マージ
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME_SRC = ROOT / "home"
SETTINGS_MODIFY = HOME_SRC / "dot_t3" / "userdata" / "modify_private_settings.json.py.tmpl"

EXPECTED_STORAGE_CLEANUP = {
    "worktreeOnDelete": True,
    "worktreeOnMerge": True,
    "worktreeSettledAfterDays": 0,
    "worktreeUnchanged": True,
    "worktreeKeepWhen": "uncommitted-changes",
}
EXPECTED_TOP_LEVEL = {
    "sidebarAutoSettleOnMerge": True,
    "ghqCloneLayout": True,
    "linkedEnvironmentsEnabled": True,
}


def chezmoi_bin() -> str:
    found = shutil.which("chezmoi")
    if found is None:
        pytest.skip("chezmoi is not installed")
    return found


def render_script(tmp_path: Path, os_name: str = "linux", username: str = "tester") -> Path:
    context = {
        "chezmoi": {
            "os": os_name,
            "username": username,
            "kernel": {"osrelease": "Linux" if os_name == "linux" else os_name},
            "homeDir": str(tmp_path),
            "workingTree": str(ROOT),
        }
    }
    wrapped = (
        "{{ with "
        + json.dumps(json.dumps(context))
        + " | fromJson }}"
        + SETTINGS_MODIFY.read_text(encoding="utf-8")
        + "{{ end }}"
    )
    result = subprocess.run(
        [chezmoi_bin(), "--source", str(ROOT), "execute-template"],
        input=wrapped,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    safe_user = username.replace("\\", "_")
    script = tmp_path / f"modify_settings_{os_name}_{safe_user}.json.py"
    script.write_text(result.stdout, encoding="utf-8")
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


@pytest.fixture
def settings_script(tmp_path: Path) -> Path:
    return render_script(tmp_path)


def test_empty_and_whitespace_input_generates_base_four_items(settings_script):
    for raw in ("", "   \n\t  "):
        text = run_script(settings_script, raw)
        assert text.endswith("\n")
        out = json.loads(text)
        assert set(out) == {"storageCleanup", *EXPECTED_TOP_LEVEL}
        assert out["storageCleanup"] == EXPECTED_STORAGE_CLEANUP
        for key, expected in EXPECTED_TOP_LEVEL.items():
            assert out[key] is expected


def test_partial_merge_preserves_existing_keys_and_secrets_verbatim(settings_script):
    existing = {
        "providerInstances": [
            {"id": "pi-default", "driver": "pi", "label": "既定プロバイダ"},
        ],
        "projectSettingsOverrides": {
            "proj-1": {"defaultModel": "example/model", "nested": {"keep": [1, 2, 3]}},
        },
        "favorites": ["proj-1", "proj-2"],
        "worktreesDirectory": "/var/tmp/custom-worktrees",
        "environmentIcon": {"kind": "emoji", "emoji": "🚀"},
        "cloudSpeechCredentials": {"apiKey": "__REDACTED__"},
        "sourceControlHosts": [{"host": "example.invalid", "token": "__REDACTED__"}],
        "textGenerators": {"title": {"apiKey": "__REDACTED__"}},
        "usageLimitSources": [{"id": "s1", "credential": "__REDACTED__"}],
        "secretProviders": {"vault": {"token": "__REDACTED__"}},
        "storageCleanup": {
            "logsAfterDays": 30,
            "browserArtifactsAfterDays": 14,
            "worktreeOnDelete": False,
            "worktreeOnMerge": False,
            "worktreeSettledAfterDays": 7,
            "worktreeUnchanged": False,
            "worktreeKeepWhen": "always",
        },
        "sidebarAutoSettleOnMerge": False,
        "ghqCloneLayout": False,
        "linkedEnvironmentsEnabled": False,
    }
    snapshot = copy.deepcopy(existing)

    out = json.loads(run_script(settings_script, json.dumps(existing, ensure_ascii=False)))

    # 対象 4 項目は期待値に更新される
    for key, expected in EXPECTED_TOP_LEVEL.items():
        assert out[key] is expected
    for key, expected in EXPECTED_STORAGE_CLEANUP.items():
        assert out["storageCleanup"][key] == expected

    # storageCleanup 内の他キーがそのまま残る
    assert out["storageCleanup"]["logsAfterDays"] == 30
    assert out["storageCleanup"]["browserArtifactsAfterDays"] == 14

    # 他のトップレベルキーが 1 ビットも失われず完全一致する
    preserved_keys = [
        "providerInstances",
        "projectSettingsOverrides",
        "favorites",
        "worktreesDirectory",
        "environmentIcon",
        "cloudSpeechCredentials",
        "sourceControlHosts",
        "textGenerators",
        "usageLimitSources",
        "secretProviders",
    ]
    for key in preserved_keys:
        assert out[key] == snapshot[key], key


@pytest.mark.parametrize("bad_value", [None, "invalid", 123, ["a"], True])
def test_non_dict_storage_cleanup_is_replaced_safely(settings_script, bad_value):
    current = {"storageCleanup": bad_value, "favorites": ["p1"]}
    out = json.loads(run_script(settings_script, json.dumps(current)))
    assert out["storageCleanup"] == EXPECTED_STORAGE_CLEANUP
    assert out["favorites"] == ["p1"]
    for key, expected in EXPECTED_TOP_LEVEL.items():
        assert out[key] is expected


def test_modify_is_idempotent(settings_script):
    first_empty = run_script(settings_script, "")
    assert run_script(settings_script, first_empty) == first_empty

    user = json.dumps(
        {
            "favorites": ["日本語プロジェクト"],
            "storageCleanup": {"logsAfterDays": 30, "worktreeOnDelete": False},
            "ghqCloneLayout": False,
        },
        ensure_ascii=False,
    )
    once = run_script(settings_script, user)
    twice = run_script(settings_script, once)
    assert twice == once


@pytest.mark.parametrize("broken", ["{broken", "[1, 2, 3]", '"just-a-string"', "null", "42"])
def test_broken_or_non_dict_json_is_passed_through_unchanged(settings_script, broken):
    assert run_script(settings_script, broken) == broken


def _chezmoi_env(dest: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(dest)
    env["USERPROFILE"] = str(dest)
    env["PYTHONUTF8"] = "1"
    for key in ("BW_SESSION", "CHEZMOI", "CHEZMOI_ARGS"):
        env.pop(key, None)
    return env


def _init_temp_chezmoi(chezmoi: str, work: Path, dest: Path) -> tuple[list[str], dict[str, str]]:
    cfg = work / "chezmoi.toml"
    state = work / "state.boltdb"
    cache = work / "cache"
    env = _chezmoi_env(dest)
    base = [
        chezmoi,
        "--source",
        str(ROOT),
        "--destination",
        str(dest),
        "--config",
        str(cfg),
        "--persistent-state",
        str(state),
        "--cache",
        str(cache),
        "--no-tty",
    ]
    init = subprocess.run(
        [*base, "init", "--force"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert init.returncode == 0, init.stderr
    return base, env


def test_chezmoi_apply_updates_existing_userdata_with_zero_residual_diff(tmp_path):
    """$HOME/.t3/userdata が存在する一時宛先では settings.json が部分マージされ、残差分 0 になる。"""
    chezmoi = chezmoi_bin()
    dest = tmp_path / "dest"
    userdata = dest / ".t3" / "userdata"
    userdata.mkdir(parents=True)
    settings_path = userdata / "settings.json"
    initial = {
        "favorites": ["keep-me"],
        "storageCleanup": {"logsAfterDays": 45, "worktreeOnMerge": False},
        "ghqCloneLayout": False,
    }
    settings_path.write_text(json.dumps(initial, indent=2) + "\n", encoding="utf-8")

    base, env = _init_temp_chezmoi(chezmoi, tmp_path / "work", dest)
    apply_cmd = [*base, "apply", "--exclude", "scripts,externals", "--", str(settings_path)]
    applied = subprocess.run(
        apply_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert applied.returncode == 0, applied.stderr

    updated = json.loads(settings_path.read_text(encoding="utf-8"))
    assert updated["favorites"] == ["keep-me"]
    assert updated["storageCleanup"]["logsAfterDays"] == 45
    for key, expected in EXPECTED_STORAGE_CLEANUP.items():
        assert updated["storageCleanup"][key] == expected
    for key, expected in EXPECTED_TOP_LEVEL.items():
        assert updated[key] is expected

    diff = subprocess.run(
        [*base, "diff", "--exclude", "scripts,externals", "--", str(settings_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert diff.returncode == 0, diff.stderr
    assert diff.stdout.strip() == "", diff.stdout


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions only")
def test_chezmoi_apply_keeps_settings_file_private_0600_on_posix(tmp_path):
    """POSIX 環境では既存の 0600 権限を広げず、modify_private_ により 0600 のまま保つ。"""
    chezmoi = chezmoi_bin()
    dest = tmp_path / "dest"
    userdata = dest / ".t3" / "userdata"
    userdata.mkdir(parents=True)
    settings_path = userdata / "settings.json"
    settings_path.write_text('{"cloudSpeechCredentials": {"apiKey": "__REDACTED__"}}\n', encoding="utf-8")
    settings_path.chmod(0o600)

    base, env = _init_temp_chezmoi(chezmoi, tmp_path / "work", dest)
    applied = subprocess.run(
        [*base, "apply", "--exclude", "scripts,externals", "--", str(settings_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert applied.returncode == 0, applied.stderr
    assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600


def test_chezmoi_apply_creates_nothing_when_t3_userdata_is_absent(tmp_path):
    """$HOME/.t3/userdata が無い一時宛先では .t3 ディレクトリすら作られない。"""
    chezmoi = chezmoi_bin()
    dest = tmp_path / "dest"
    dest.mkdir(parents=True)

    base, env = _init_temp_chezmoi(chezmoi, tmp_path / "work", dest)
    applied = subprocess.run(
        [*base, "apply", "--exclude", "scripts,externals"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    assert applied.returncode == 0, applied.stderr
    assert not (dest / ".t3").exists()


@pytest.mark.parametrize("initial_binary", [None, "", "pi", "pi-t3"])
def test_linux_fills_default_pi_binary_path_with_pi_t3(tmp_path, initial_binary):
    """Linux / WSL では pi インスタンスの binaryPath が未設定・既定値なら ~/.local/bin/pi-t3 へ補完する。"""
    script = render_script(tmp_path, os_name="linux")
    expected_bin = f"{tmp_path}/.local/bin/pi-t3"
    cfg = {} if initial_binary is None else {"binaryPath": initial_binary}
    existing = {
        "providerInstances": {
            "pi": {"driver": "pi", "enabled": True, "config": cfg},
            "codex": {"driver": "codex", "enabled": False, "config": {"binaryPath": "codex"}},
        }
    }
    out = json.loads(run_script(script, json.dumps(existing)))
    assert out["providerInstances"]["pi"]["config"]["binaryPath"] == expected_bin
    assert out["providerInstances"]["codex"]["config"]["binaryPath"] == "codex"


def test_linux_preserves_custom_pi_binary_path(tmp_path):
    """利用者が独自の絶対パス等を binaryPath に設定している場合は上書きしない。"""
    script = render_script(tmp_path, os_name="linux")
    existing = {
        "providerInstances": {
            "pi": {"driver": "pi", "enabled": True, "config": {"binaryPath": "/opt/custom/pi"}},
        }
    }
    out = json.loads(run_script(script, json.dumps(existing)))
    assert out["providerInstances"]["pi"]["config"]["binaryPath"] == "/opt/custom/pi"


@pytest.mark.parametrize(
    "initial_binary",
    [
        None,
        "",
        "pi",
        "pi.exe",
        "pi.cmd",
        "pi-t3",
        "pi-t3.cmd",
        r"C:\Users\worker\AppData\Local\mise\shims\pi.cmd",
        "C:/Users/worker/AppData/Local/mise/shims/pi",
    ],
)
def test_windows_fills_default_or_shim_pi_binary_path_with_pi_t3_cmd(tmp_path, initial_binary):
    """Windows では既定値または旧 mise\\shims\\pi* を %USERPROFILE%\\.local\\bin\\pi-t3.cmd へ補完する。"""
    for username in ("tester", "applejxd"):
        script = render_script(tmp_path, os_name="windows", username=username)
        expected_bin = str(tmp_path).replace("/", "\\").rstrip("\\") + r"\.local\bin\pi-t3.cmd"
        cfg = {} if initial_binary is None else {"binaryPath": initial_binary}
        existing = {
            "providerInstances": {
                "pi": {"driver": "pi", "enabled": True, "config": cfg},
                "codex": {"driver": "codex", "enabled": False, "config": {"binaryPath": "codex"}},
            }
        }
        out = json.loads(run_script(script, json.dumps(existing)))
        assert out["providerInstances"]["pi"]["config"]["binaryPath"] == expected_bin
        assert out["providerInstances"]["codex"]["config"]["binaryPath"] == "codex"


def test_windows_preserves_custom_pi_binary_path_and_non_pi_shim(tmp_path):
    """Windows で利用者が独自パスを指定している場合や mise\\shims 配下の別コマンドは上書きしない。"""
    script = render_script(tmp_path, os_name="windows", username="tester")
    for custom in (
        r"D:\tools\pi\pi.exe",
        r"C:\Users\worker\AppData\Local\mise\shims\custom-pi.cmd",
    ):
        existing = {
            "providerInstances": {
                "pi": {"driver": "pi", "enabled": True, "config": {"binaryPath": custom}},
            }
        }
        out = json.loads(run_script(script, json.dumps(existing)))
        assert out["providerInstances"]["pi"]["config"]["binaryPath"] == custom


def test_darwin_does_not_rewrite_pi_binary_path(tmp_path):
    """macOS では pi-t3 を配らないため binaryPath に触れない。"""
    script = render_script(tmp_path, os_name="darwin")
    existing = {
        "providerInstances": {
            "pi": {"driver": "pi", "enabled": True, "config": {"binaryPath": "pi"}},
        }
    }
    out = json.loads(run_script(script, json.dumps(existing)))
    assert out["providerInstances"]["pi"]["config"]["binaryPath"] == "pi"


def test_work_windows_sets_background_activity_default_only_when_unset(tmp_path):
    """会社 Windows のみ未設定時に backgroundActivity の定期 I/O 抑制既定を補い、自宅や設定済みは触らない。"""
    work_win = render_script(tmp_path, os_name="windows", username="tester")
    out_empty = json.loads(run_script(work_win, ""))
    assert out_empty["backgroundActivity"] == {
        "schemaVersion": 1,
        "profile": "custom",
        "baseProfile": "balanced",
        "overrides": {
            "automaticGitFetchInterval": 0,
            "providerHealthRefreshInterval": 900000,
        },
    }
    # 冪等性
    assert json.loads(run_script(work_win, json.dumps(out_empty))) == out_empty

    # 利用者が既に backgroundActivity や関連キーを設定していれば温存する
    for user_cfg in (
        {"backgroundActivity": {"schemaVersion": 1, "profile": "performance", "overrides": {}}},
        {"backgroundActivityProfile": "balanced"},
        {"automaticGitFetchInterval": 60000},
        {"providerHealthRefreshInterval": 300000},
    ):
        merged = json.loads(run_script(work_win, json.dumps(user_cfg)))
        for k, v in user_cfg.items():
            assert merged[k] == v
        if "backgroundActivity" not in user_cfg:
            assert "backgroundActivity" not in merged

    # 自宅 Windows・会社 Linux・macOS では backgroundActivity を補わない
    for os_name, username in (("windows", "applejxd"), ("linux", "tester"), ("darwin", "tester")):
        other = render_script(tmp_path, os_name=os_name, username=username)
        assert "backgroundActivity" not in json.loads(run_script(other, ""))
