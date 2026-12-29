"""scripts/fleet_update.py（T3 Code 自動発見・並列安全更新・idle セッション再読込 CLI）の試験。"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "fleet_update.py"

_spec = importlib.util.spec_from_file_location("fleet_update", SCRIPT)
assert _spec is not None and _spec.loader is not None
fleet_update = importlib.util.module_from_spec(_spec)
sys.modules["fleet_update"] = fleet_update
_spec.loader.exec_module(fleet_update)


def _create_dummy_t3_home(tmp_path: Path, rows: list[tuple[Any, ...]], *, with_fenced: bool = True) -> Path:
    """テスト用のダミー T3_HOME（statev2.sqlite + 触れてはいけない secrets/）を作る。"""
    t3_home = tmp_path / "t3home"
    userdata = t3_home / "userdata"
    userdata.mkdir(parents=True)
    secrets_dir = t3_home / "secrets"
    secrets_dir.mkdir(parents=True)
    (secrets_dir / "peer-token-secret").write_text("DO_NOT_READ_THIS_SECRET\n", encoding="utf-8")

    db_path = userdata / "statev2.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        fenced_col = ", fenced INTEGER NOT NULL DEFAULT 0" if with_fenced else ""
        conn.execute(
            f"""
            CREATE TABLE peer_environment_links (
                environment_id TEXT PRIMARY KEY,
                secret_name TEXT NOT NULL,
                label TEXT NOT NULL,
                urls_json TEXT NOT NULL,
                access TEXT NOT NULL,
                linked_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_reached_at TEXT,
                last_error TEXT
                {fenced_col}
            )
            """
        )
        if with_fenced:
            conn.executemany(
                """
                INSERT INTO peer_environment_links
                (environment_id, secret_name, label, urls_json, access, linked_at, expires_at, fenced)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        else:
            conn.executemany(
                """
                INSERT INTO peer_environment_links
                (environment_id, secret_name, label, urls_json, access, linked_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        conn.commit()
    finally:
        conn.close()
    return t3_home


def test_discover_from_t3_cli_and_classify_urls(tmp_path, monkeypatch):
    cli_payload = {
        "environments": [
            {"environmentId": "env-self", "label": "Self", "isLocal": True, "urls": ["http://127.0.0.1:3773"]},
            {
                "environmentId": "env-wsl",
                "label": "Ubuntu WSL",
                "urls": ["http://127.0.0.1:3776"],
                "access": "full-access",
                "fenced": False,
            },
            {
                "environmentId": "env-remote",
                "label": "linux-box",
                "urls": ["https://linux-box.example.test:8443"],
                "access": "full-access",
                "fenced": False,
            },
            {
                "environmentId": "env-relay",
                "label": "relay-node",
                "urls": ["https://abc123.t3.codes/env"],
                "access": "full-access",
                "fenced": False,
            },
            {
                "environmentId": "env-tunnel",
                "label": "remote-linux-box",
                "urls": ["http://127.0.0.1:3777"],
                "access": "full-access",
                "fenced": False,
            },
            {
                "environmentId": "env-mixed",
                "label": "dual-url-linux",
                "urls": ["http://127.0.0.1:3778", "https://dual-linux.example.test:8443"],
                "access": "full-access",
                "fenced": False,
            },
        ]
    }

    monkeypatch.setattr(fleet_update.shutil, "which", lambda name: "/usr/bin/t3" if name == "t3" else None)

    def fake_run(cmd, **_kwargs):
        assert cmd == ["/usr/bin/t3", "environment", "list", "--json"]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(cli_payload), "")

    monkeypatch.setattr(fleet_update, "_run", fake_run)

    _defaults, hosts = fleet_update.discover_hosts(
        config_path=tmp_path / "missing.toml",
        include_local=True,
        is_windows=True,
        wsl_distros=["Ubuntu-24.04", "Debian"],
    )

    by_name = {h.name: h for h in hosts}
    assert set(by_name) == {
        "local",
        "Ubuntu WSL",
        "linux-box",
        "relay-node",
        "remote-linux-box",
        "dual-url-linux",
    }
    assert by_name["local"].kind == "local"
    assert by_name["local"].exclude_scripts is False

    assert by_name["Ubuntu WSL"].kind == "wsl"
    assert by_name["Ubuntu WSL"].distro == "Ubuntu-24.04"
    assert by_name["Ubuntu WSL"].source == "t3-cli"
    assert by_name["Ubuntu WSL"].exclude_scripts is True

    assert by_name["linux-box"].kind == "ssh"
    assert by_name["linux-box"].target == "linux-box.example.test"
    assert by_name["linux-box"].source == "t3-cli"

    assert by_name["relay-node"].kind == "unresolved"
    assert "hosts.toml" in (by_name["relay-node"].skip_reason or "")

    # ループバック URL のみでもラベルに WSL が無い別マシン（SSH トンネル等）は wsl に誤分類せず unresolved にする
    assert by_name["remote-linux-box"].kind == "unresolved"
    assert by_name["remote-linux-box"].distro is None
    assert "WSL" in (by_name["remote-linux-box"].skip_reason or "")
    assert "hosts.toml" in (by_name["remote-linux-box"].skip_reason or "")

    # ループバックと通常ホスト名が併記されていれば非ループバック側から ssh 解決する
    assert by_name["dual-url-linux"].kind == "ssh"
    assert by_name["dual-url-linux"].target == "dual-linux.example.test"


def test_discover_sqlite_readonly_fallback_never_touches_secrets(tmp_path, monkeypatch):
    t3_home = _create_dummy_t3_home(
        tmp_path,
        [
            (
                "env-1",
                "peer-token-secret",
                "WSL Dev",
                json.dumps(["http://127.0.0.1:3776"]),
                "full-access",
                "2026-01-01T00:00:00Z",
                "2099-01-01T00:00:00Z",
                0,
            ),
            (
                "env-2",
                "peer-token-secret",
                "mac-studio",
                json.dumps(["https://mac-node.example.test:4433"]),
                "full-access",
                "2026-01-01T00:00:00Z",
                "2099-01-01T00:00:00Z",
                0,
            ),
            (
                "env-3",
                "peer-token-secret",
                "fenced-box",
                json.dumps(["https://fenced.example.test:4433"]),
                "read-only",
                "2026-01-01T00:00:00Z",
                "2099-01-01T00:00:00Z",
                1,
            ),
        ],
    )

    # read-only URI 接続を検証し、secrets/ 配下へのアクセスがあれば即座に失敗させる
    real_connect = sqlite3.connect
    connect_calls: list[tuple[Any, dict[str, Any]]] = []

    def spy_connect(database, *args, **kwargs):
        connect_calls.append((database, dict(kwargs)))
        return real_connect(database, *args, **kwargs)

    real_open = Path.open
    secrets_dir = (t3_home / "secrets").resolve()

    def guard_open(self: Path, *args, **kwargs):
        if secrets_dir in self.resolve().parents or self.resolve() == secrets_dir:
            raise AssertionError(f"secrets/ へアクセスしました: {self}")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(fleet_update.sqlite3, "connect", spy_connect)
    monkeypatch.setattr(Path, "open", guard_open)
    monkeypatch.setattr(fleet_update.shutil, "which", lambda _name: None)

    _defaults, hosts = fleet_update.discover_hosts(
        config_path=tmp_path / "missing.toml",
        t3_home=t3_home,
        include_local=False,
        is_windows=True,
        wsl_distros=["Ubuntu"],
    )

    assert len(connect_calls) == 1
    uri, kwargs = connect_calls[0]
    assert isinstance(uri, str) and uri.startswith("file:") and "mode=ro" in uri
    assert kwargs.get("uri") is True

    by_name = {h.name: h for h in hosts}
    assert by_name["WSL Dev"].kind == "wsl"
    assert by_name["WSL Dev"].distro == "Ubuntu"
    assert by_name["WSL Dev"].source == "t3-sqlite"
    assert by_name["mac-studio"].kind == "ssh"
    assert by_name["mac-studio"].target == "mac-node.example.test"
    assert by_name["fenced-box"].enabled is False
    assert by_name["fenced-box"].skip_reason == "fenced"


def test_discover_hosts_toml_merge_overrides_disable_and_static(tmp_path):
    t3_home = _create_dummy_t3_home(
        tmp_path,
        [
            (
                "env-relay-1",
                "sec-1",
                "Office Relay",
                json.dumps(["https://node.t3.codes/r"]),
                "full-access",
                "2026-01-01T00:00:00Z",
                "2099-01-01T00:00:00Z",
                0,
            ),
            (
                "env-disable-1",
                "sec-2",
                "Ignore Me",
                json.dumps(["https://ignore.example.test:4433"]),
                "full-access",
                "2026-01-01T00:00:00Z",
                "2099-01-01T00:00:00Z",
                0,
            ),
        ],
    )

    cfg = tmp_path / "hosts.toml"
    cfg.write_text(
        """
[defaults]
default_branch = "main"
exclude_scripts = true
recycle_idle = true
timeout = 420
max_workers = 2

[[overrides]]
environment_id = "env-relay-1"
name = "office-box"
ssh_target = "dev@office-box.example.test"
branch = "develop"
recycle_idle = false

[[overrides]]
label = "Ignore Me"
enabled = false

[[hosts]]
name = "pi-node"
kind = "ssh"
target = "pi@pi-node.example.test"
repo_path = "~/dotfiles"
branch = "main"
exclude_scripts = true
recycle_idle = false
""",
        encoding="utf-8",
    )

    defaults, hosts = fleet_update.discover_hosts(
        config_path=cfg,
        t3_home=t3_home,
        include_local=True,
        is_windows=False,
        wsl_distros=[],
        use_t3_cli=False,
    )

    assert defaults.timeout == 420
    assert defaults.max_workers == 2
    by_name = {h.name: h for h in hosts}
    assert set(by_name) == {"local", "office-box", "Ignore Me", "pi-node"}

    # リレーだった環境が overrides で ssh 解決される
    assert by_name["office-box"].kind == "ssh"
    assert by_name["office-box"].target == "dev@office-box.example.test"
    assert by_name["office-box"].branch == "develop"
    assert by_name["office-box"].recycle_idle is False
    assert by_name["office-box"].skip_reason is None

    # label 一致で無効化
    assert by_name["Ignore Me"].enabled is False
    assert by_name["Ignore Me"].skip_reason == "hosts.toml で無効化"

    # 静的ホスト追加
    assert by_name["pi-node"].kind == "ssh"
    assert by_name["pi-node"].source == "static"
    assert by_name["pi-node"].target == "pi@pi-node.example.test"
    assert by_name["pi-node"].repo_path == "~/dotfiles"


@pytest.mark.parametrize(
    "bad_target",
    [
        "-oProxyCommand=sh",
        "--help",
        "host;rm -rf /",
        "user@host name",
        "host$(id)",
        "host`id`",
        "host\n-oEvil=1",
        "",
    ],
)
def test_validate_ssh_target_rejects_injection(bad_target):
    with pytest.raises(fleet_update.FleetUpdateError):
        fleet_update.validate_ssh_target(bad_target)


@pytest.mark.parametrize(
    "bad_distro",
    ["-d", "Ubuntu;id", "Ubuntu 24", "../etc", "Ubuntu\nsh", ""],
)
def test_validate_wsl_distro_rejects_injection(bad_distro):
    with pytest.raises(fleet_update.FleetUpdateError):
        fleet_update.validate_wsl_distro(bad_distro)


@pytest.mark.parametrize(
    "bad_branch",
    ["-main", "main;id", "feat..evil", "a@{0}", "branch name", "main\n", ""],
)
def test_validate_branch_rejects_injection(bad_branch):
    with pytest.raises(fleet_update.FleetUpdateError):
        fleet_update.validate_branch(bad_branch)


@pytest.mark.parametrize(
    "bad_repo",
    ["-rf", "~/a;id", "~/../secret", "/tmp/a$(id)", "~/a b", ""],
)
def test_validate_repo_path_rejects_injection(bad_repo):
    with pytest.raises(fleet_update.FleetUpdateError):
        fleet_update.validate_repo_path(bad_repo)


def test_build_commands_shapes_and_batch_mode():
    local = fleet_update.HostTarget(name="local", kind="local", source="local", repo_path=str(ROOT))
    local_cmd = fleet_update.build_update_command(local, branch="develop", dry_run=True, exclude_scripts=False)
    assert local_cmd[0] == sys.executable
    assert local_cmd[1].endswith("chezmoi_safe_update.py")
    assert local_cmd[2:] == ["update", "--branch", "develop", "--dry-run"]

    wsl = fleet_update.HostTarget(
        name="wsl-dev",
        kind="wsl",
        source="t3-sqlite",
        distro="Ubuntu-24.04",
        repo_path="~/.local/share/chezmoi",
    )
    wsl_cmd = fleet_update.build_update_command(wsl, branch="main", dry_run=False, exclude_scripts=True)
    assert wsl_cmd[:8] == ["wsl.exe", "-d", "Ubuntu-24.04", "--cd", "~", "-e", "bash", "-lc"]
    assert 'export PATH="$HOME/.local/bin:$PATH:$HOME/.local/share/mise/shims";' in wsl_cmd[8]
    assert '"$HOME"/.local/share/chezmoi' in wsl_cmd[8]
    assert "--exclude-scripts" in wsl_cmd[8]
    assert "--branch main" in wsl_cmd[8]

    recycle_wsl = fleet_update.build_recycle_command(wsl)
    assert recycle_wsl[:8] == ["wsl.exe", "-d", "Ubuntu-24.04", "--cd", "~", "-e", "bash", "-lc"]
    assert 'export PATH="$HOME/.local/bin:$PATH:$HOME/.local/share/mise/shims";' in recycle_wsl[8]
    assert "t3 environment recycle-idle --json" in recycle_wsl[8]

    ssh = fleet_update.HostTarget(
        name="remote-box",
        kind="ssh",
        source="t3-cli",
        target="user@remote.example.test",
        repo_path="~/.local/share/chezmoi",
    )
    ssh_cmd = fleet_update.build_update_command(
        ssh, branch="main", dry_run=True, exclude_scripts=True
    )
    assert ssh_cmd[:8] == [
        "ssh",
        "-n",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "user@remote.example.test",
        "--",
    ]
    assert ssh_cmd[8].startswith("bash -lc ")
    assert 'export PATH="$HOME/.local/bin:$PATH:$HOME/.local/share/mise/shims";' in ssh_cmd[8]
    assert "--dry-run" in ssh_cmd[8]
    assert "--exclude-scripts" in ssh_cmd[8]

    ssh_apply_cmd = fleet_update.build_update_command(
        ssh, branch="main", dry_run=False, exclude_scripts=True, apply_timeout=420
    )
    assert "--apply-timeout 420" in ssh_apply_cmd[8]

    recycle_ssh = fleet_update.build_recycle_command(ssh)
    assert recycle_ssh[:8] == ssh_cmd[:8]
    assert 'export PATH="$HOME/.local/bin:$PATH:$HOME/.local/share/mise/shims";' in recycle_ssh[8]
    assert "t3 environment recycle-idle --json" in recycle_ssh[8]


def test_inner_apply_timeout_and_outer_timeout_status_message(monkeypatch):
    assert fleet_update.compute_inner_apply_timeout(600) == 420
    assert fleet_update.compute_inner_apply_timeout(120) == 60

    host = fleet_update.HostTarget(name="slow-box", kind="ssh", source="static", target="slow.example.test")
    seen_cmds: list[list[str]] = []

    def fake_timeout(cmd, **_kwargs):
        seen_cmds.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 124, "", "timed out after 600s")

    monkeypatch.setattr(fleet_update, "_run", fake_timeout)
    res = fleet_update.execute_host_update(
        host,
        branch_override=None,
        dry_run=False,
        include_scripts=False,
        local_exclude_scripts=False,
        no_recycle=False,
        timeout=600,
    )
    assert seen_cmds and "--apply-timeout 420" in seen_cmds[0][8]
    assert res.ok is False
    assert res.rolled_back is None
    assert "chezmoi_safe_update.py status" in (res.error or "")


@pytest.mark.parametrize(
    "bad_toml",
    [
        '[defaults]\ntimeout = "600"\n',
        '[defaults]\nmax_workers = true\n',
        '[defaults]\nexclude_scripts = "false"\n',
        '[[overrides]]\nlabel = "x"\nenabled = "false"\n',
    ],
)
def test_load_fleet_config_rejects_wrong_types_with_fleet_error(tmp_path, bad_toml):
    cfg = tmp_path / "bad.toml"
    cfg.write_text(bad_toml, encoding="utf-8")
    with pytest.raises(fleet_update.FleetUpdateError):
        fleet_update.discover_hosts(config_path=cfg, include_local=True, use_t3_cli=False, t3_home=tmp_path)


def test_parallel_execution_completes_all_hosts_when_one_fails(monkeypatch):
    hosts = [
        fleet_update.HostTarget(name="host-ok", kind="ssh", source="static", target="ok.example.test"),
        fleet_update.HostTarget(name="host-fail", kind="ssh", source="static", target="fail.example.test"),
        fleet_update.HostTarget(
            name="host-unresolved",
            kind="unresolved",
            source="t3-sqlite",
            skip_reason="リレー URL のため未解決",
        ),
        fleet_update.HostTarget(
            name="host-wsl",
            kind="wsl",
            source="t3-sqlite",
            distro="Ubuntu-24.04",
        ),
    ]

    executed: list[str] = []
    lock = threading.Lock()

    def fake_run(cmd, **_kwargs):
        joined = " ".join(cmd)
        with lock:
            executed.append(joined)
        if "recycle-idle" in joined:
            if "ok.example.test" in joined:
                payload = {
                    "results": [
                        {
                            "environmentId": "env-ok",
                            "label": "host-ok",
                            "ok": True,
                            "recycledSessionCount": 2,
                            "unloadedThreadCount": 1,
                            "skippedBusyCount": 1,
                            "skippedPendingRequestCount": 0,
                            "skippedBackgroundWorkCount": 0,
                            "skippedNonResumableCount": 0,
                            "refreshedProviders": True,
                            "error": None,
                        }
                    ]
                }
                return subprocess.CompletedProcess(cmd, 0, json.dumps(payload), "")
            # WSL 側は旧版 t3 で未対応を模擬
            return subprocess.CompletedProcess(cmd, 2, "", "error: unknown subcommand 'recycle-idle'")

        if "fail.example.test" in joined:
            time.sleep(0.05)
            return subprocess.CompletedProcess(
                cmd,
                1,
                json.dumps(
                    {
                        "ok": False,
                        "stage": "apply_or_post_smoke",
                        "reason": "chezmoi apply failed",
                        "rolled_back": True,
                        "pending_scripts": ["run_once_10_pkg.sh"],
                        "side_effect_warning": "外部副作用は自動では戻りません",
                    }
                ),
                "",
            )

        # ok.example.test と wsl は更新成功（前後にシェル挨拶が混ざっても JSON 抽出できることも確認）
        return subprocess.CompletedProcess(
            cmd,
            0,
            "welcome banner\n"
            + json.dumps(
                {
                    "ok": True,
                    "from_sha": "11111111aaaa",
                    "to_sha": "22222222bbbb",
                    "pending_scripts": ["run_onchange_20_tool.sh"],
                }
            ),
            "",
        )

    monkeypatch.setattr(fleet_update, "_run", fake_run)

    results = fleet_update.run_fleet_update(hosts, max_workers=4, timeout=60)
    assert [r.name for r in results] == ["host-ok", "host-fail", "host-unresolved", "host-wsl"]

    r_ok, r_fail, r_unres, r_wsl = results
    assert r_ok.ok is True
    assert r_ok.status == "ok"
    assert r_ok.from_sha == "11111111aaaa"
    assert r_ok.to_sha == "22222222bbbb"
    assert r_ok.pending_scripts == ["run_onchange_20_tool.sh"]
    assert r_ok.recycle.status == "ok"
    assert r_ok.recycle.recycled_sessions == 2
    assert r_ok.recycle.skipped_busy == 1
    assert r_ok.recycle.refreshed_providers is True

    assert r_fail.ok is False
    assert r_fail.status == "failed"
    assert r_fail.rolled_back is True
    assert r_fail.side_effect_warning == "外部副作用は自動では戻りません"
    assert r_fail.recycle.status == "skipped"  # 失敗ホストには recycle を走らせない

    assert r_unres.ok is True
    assert r_unres.status == "skipped_unresolved"

    # 旧版 t3 でも更新自体は成功扱い
    assert r_wsl.ok is True
    assert r_wsl.status == "ok"
    assert r_wsl.recycle.status == "unsupported"


@pytest.mark.parametrize(
    ("rc", "stdout", "stderr", "expected_status"),
    [
        (127, "", "T3_NOT_FOUND", "unsupported"),
        (2, "", "Unknown command: recycle-idle", "unsupported"),
        (1, "", "Error: connect ECONNREFUSED 127.0.0.1:3776", "not_running"),
        (1, "", "server is not running", "not_running"),
        (1, "", "unexpected internal failure", "failed"),
        (
            0,
            json.dumps(
                {
                    "results": [
                        {
                            "environmentId": "e1",
                            "label": "node",
                            "ok": False,
                            "recycledSessionCount": 0,
                            "unloadedThreadCount": 0,
                            "skippedBusyCount": 0,
                            "skippedPendingRequestCount": 0,
                            "skippedBackgroundWorkCount": 0,
                            "skippedNonResumableCount": 0,
                            "refreshedProviders": False,
                            "error": "permission denied",
                        }
                    ]
                }
            ),
            "",
            "failed",
        ),
    ],
)
def test_interpret_recycle_process_fallbacks(rc, stdout, stderr, expected_status):
    proc = subprocess.CompletedProcess(["t3", "environment", "recycle-idle", "--json"], rc, stdout, stderr)
    res = fleet_update.interpret_recycle_process(proc)
    assert res.status == expected_status


def test_cli_dry_run_and_exit_code_on_failure(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "hosts.toml"
    cfg.write_text(
        """
[[hosts]]
name = "box-a"
kind = "ssh"
target = "a.example.test"

[[hosts]]
name = "box-b"
kind = "ssh"
target = "b.example.test"
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(fleet_update, "_discover_from_t3_cli", lambda: None)
    monkeypatch.setattr(fleet_update, "_discover_from_sqlite", lambda _p: [])

    # 1. discover --json
    rc_disc = fleet_update.main(["discover", "--config", str(cfg), "--no-local", "--json"])
    assert rc_disc == 0
    disc_out = json.loads(capsys.readouterr().out)
    assert [h["name"] for h in disc_out["hosts"]] == ["box-a", "box-b"]

    # 2. update --dry-run（recycle は呼ばれない）
    calls: list[list[str]] = []

    def fake_run_dry(cmd, **_kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps(
                {
                    "ok": True,
                    "dry_run": True,
                    "from_sha": "aaaaaaaa",
                    "to_sha": "bbbbbbbb",
                    "already_up_to_date": False,
                    "pending_scripts": ["run_once_demo.sh"],
                }
            ),
            "",
        )

    monkeypatch.setattr(fleet_update, "_run", fake_run_dry)
    rc_dry = fleet_update.main(["--dry-run", "--config", str(cfg), "--no-local", "--json"])
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["ok"] is True
    assert all(r["status"] == "dry_run_ok" for r in dry_out["results"])
    assert all(r["recycle"]["status"] == "skipped" for r in dry_out["results"])
    assert not any("recycle-idle" in " ".join(c) for c in calls)

    # 3. 1 台失敗時は終了コード 1 を返す
    def fake_run_one_fail(cmd, **_kwargs):
        joined = " ".join(cmd)
        if "b.example.test" in joined:
            return subprocess.CompletedProcess(cmd, 255, "", "ssh: Could not resolve hostname")
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps({"ok": True, "from_sha": "aaaaaaaa", "to_sha": "aaaaaaaa"}),
            "",
        )

    monkeypatch.setattr(fleet_update, "_run", fake_run_one_fail)
    rc_fail = fleet_update.main(["update", "--config", str(cfg), "--no-local", "--no-recycle", "--json"])
    assert rc_fail == 1
    fail_out = json.loads(capsys.readouterr().out)
    assert fail_out["ok"] is False
    by_name = {r["name"]: r for r in fail_out["results"]}
    assert by_name["box-a"]["ok"] is True
    assert by_name["box-b"]["ok"] is False


def test_no_shell_true_in_fleet_update_source():
    assert "shell=True" not in SCRIPT.read_text(encoding="utf-8")


def test_fleet_update_propagates_advisory_warnings_while_staying_ok(tmp_path, monkeypatch, capsys):
    """ホスト JSON に warnings が含まれていても ok=True のまま表・標準エラー・JSON へ伝搬する。"""
    cfg = tmp_path / "hosts.toml"
    cfg.write_text(
        """
[[hosts]]
name = "ubuntu-node"
kind = "ssh"
target = "ubuntu-node.example.test"
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(fleet_update, "_discover_from_t3_cli", lambda: None)
    monkeypatch.setattr(fleet_update, "_discover_from_sqlite", lambda _p: [])

    advisory = "t3-browser-apparmor: /etc/apparmor.d/t3-chrome-headless-shell が未配置です (sudo t3 browser setup --base-dir ~/.t3)"

    def fake_run(cmd, **_kwargs):
        return subprocess.CompletedProcess(
            cmd,
            0,
            json.dumps(
                {
                    "ok": True,
                    "from_sha": "11111111",
                    "to_sha": "22222222",
                    "pending_scripts": [],
                    "warnings": [advisory],
                }
            ),
            "",
        )

    monkeypatch.setattr(fleet_update, "_run", fake_run)

    # 1. JSON 出力: ok=True のまま results[0].warnings に伝搬する
    rc_json = fleet_update.main(["update", "--config", str(cfg), "--no-local", "--no-recycle", "--json"])
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["results"][0]["ok"] is True
    assert payload["results"][0]["status"] == "ok"
    assert payload["results"][0]["warnings"] == [advisory]

    # 2. テーブル出力: WARNINGS 列に件数、stderr に [ADVISORY:ubuntu-node] が出る
    rc_tbl = fleet_update.main(["update", "--config", str(cfg), "--no-local", "--no-recycle"])
    assert rc_tbl == 0
    cap_tbl = capsys.readouterr()
    assert "WARNINGS" in cap_tbl.out
    assert "ubuntu-node" in cap_tbl.out
    assert f"[ADVISORY:ubuntu-node] {advisory}" in cap_tbl.err


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("prod-xxxx.t3coderelay.com", True),
        ("preview-abcd.t3coderelay.com", True),
        ("t3coderelay.com", True),
        ("PROD-XXXX.T3CODERELAY.COM.", True),
        ("abc123.t3.codes", True),
        ("fake-t3coderelay.com", False),
        ("t3coderelay.com.example.test", False),
        ("linux-box.example.test", False),
    ],
)
def test_is_relay_host_recognizes_t3coderelay_and_rejects_lookalikes(host, expected):
    assert fleet_update._is_relay_host(host) is expected


def test_t3coderelay_classified_as_unresolved_and_skipped_or_overridden(tmp_path, monkeypatch, capsys):
    """*.t3coderelay.com リンクが SSH 誤接続せず unresolved スキップ＋hosts.toml 案内になることを検証する。"""
    cli_records = [
        {
            "source": "t3-cli",
            "environment_id": "env-t3connect-only",
            "label": "relay-only-box",
            "urls": ["https://prod-xxxx.t3coderelay.com"],
            "access": "full-access",
            "expires_at": None,
            "fenced": False,
        },
        {
            "source": "t3-cli",
            "environment_id": "env-t3connect-dual",
            "label": "relay-and-direct-box",
            "urls": [
                "https://prod-yyyy.t3coderelay.com",
                "https://direct-box.example.test:8443",
            ],
            "access": "full-access",
            "expires_at": None,
            "fenced": False,
        },
    ]

    # 1. WSL / Linux 実行（is_windows=False）と Windows 実行（is_windows=True）の両方で分類を検証
    for is_win in (False, True):
        _defaults, hosts = fleet_update.discover_hosts(
            config_path=tmp_path / "missing.toml",
            include_local=False,
            is_windows=is_win,
            wsl_distros=["Ubuntu-24.04"] if is_win else [],
            t3_cli_records=cli_records,
        )
        by_name = {h.name: h for h in hosts}
        relay_only = by_name["relay-only-box"]
        assert relay_only.kind == "unresolved"
        assert relay_only.target is None
        assert "リレー URL" in (relay_only.skip_reason or "")
        assert "hosts.toml" in (relay_only.skip_reason or "")

        # リレー URL と直接 URL が併記されていれば直接 URL 側で ssh 解決する
        dual = by_name["relay-and-direct-box"]
        assert dual.kind == "ssh"
        assert dual.target == "direct-box.example.test"

    # 2. update 実行時に relay-only-box へ ssh を一切発行せず skipped_unresolved + hosts.toml 案内になること
    monkeypatch.setattr(fleet_update, "_discover_from_t3_cli", lambda: [cli_records[0]])

    def fail_if_ssh_called(cmd, **_kwargs):
        raise AssertionError(f"unresolved リレーホストに対して外部コマンドが呼ばれました: {cmd}")

    monkeypatch.setattr(fleet_update, "_run", fail_if_ssh_called)

    missing_cfg = tmp_path / "missing.toml"
    rc_up = fleet_update.main(["update", "--config", str(missing_cfg), "--no-local"])
    assert rc_up == 0
    out_up = capsys.readouterr().out
    assert "skipped_unresolved" in out_up
    assert "relay-only-box" in out_up
    assert "[[overrides]]" in out_up
    assert "ssh_target" in out_up

    # 3. hosts.toml の [[overrides]] で ssh_target 指定時は ssh 解決、enabled = false 指定時は無効化されること
    cfg_ssh = tmp_path / "override_ssh.toml"
    cfg_ssh.write_text(
        '[[overrides]]\nlabel = "relay-only-box"\nssh_target = "dev@relay-resolved.example.test"\n',
        encoding="utf-8",
    )
    _d1, hosts_ssh = fleet_update.discover_hosts(
        config_path=cfg_ssh,
        include_local=False,
        is_windows=False,
        t3_cli_records=[cli_records[0]],
    )
    assert hosts_ssh[0].kind == "ssh"
    assert hosts_ssh[0].target == "dev@relay-resolved.example.test"
    assert hosts_ssh[0].skip_reason is None

    cfg_off = tmp_path / "override_off.toml"
    cfg_off.write_text(
        '[[overrides]]\nlabel = "relay-only-box"\nenabled = false\n',
        encoding="utf-8",
    )
    _d2, hosts_off = fleet_update.discover_hosts(
        config_path=cfg_off,
        include_local=False,
        is_windows=False,
        t3_cli_records=[cli_records[0]],
    )
    assert hosts_off[0].enabled is False
    res_off = fleet_update.run_fleet_update(hosts_off, max_workers=1, timeout=30)
    assert res_off[0].status == "skipped_disabled"
    assert res_off[0].ok is True


def test_fleet_update_emits_nm_progress_heartbeat_and_respects_quiet(tmp_path, monkeypatch, capsys):
    """fleet-update は stderr へ逐次 N/M 進捗とハートビートを出し stdout JSON を汚染せず、--quiet で抑止できる。"""
    hosts = [
        fleet_update.HostTarget(name="fast-host", kind="local", source="local"),
        fleet_update.HostTarget(name="slow-host", kind="ssh", source="static", target="slow.example.test"),
    ]

    heartbeat = threading.Event()
    emit = fleet_update._emit_fleet_progress

    def observe_progress(enabled, message):
        emit(enabled, message)
        if enabled and message.startswith("[fleet-update] 実行中...") and "完了 1/2" in message:
            heartbeat.set()

    def fake_execute(host, **_kwargs):
        if host.name == "slow-host":
            assert heartbeat.wait(timeout=5), "fast-host 完了後のハートビートが届かなかった"
        return fleet_update.HostExecutionResult(
            name=host.name,
            kind=host.kind,
            source=host.source,
            status="ok",
            ok=True,
            from_sha="aaaa1111",
            to_sha="bbbb2222",
            already_up_to_date=False,
        )

    monkeypatch.setattr(fleet_update, "execute_host_update", fake_execute)
    monkeypatch.setattr(fleet_update, "_emit_fleet_progress", observe_progress)

    res = fleet_update.run_fleet_update(hosts, max_workers=2, progress=True, heartbeat_sec=0.07)
    cap = capsys.readouterr()
    assert [r.name for r in res] == ["fast-host", "slow-host"]
    assert all(r.ok for r in res), res
    assert cap.out == ""
    assert "[fleet-update 1/2] fast-host (local):" in cap.err
    assert "[fleet-update 2/2] slow-host (ssh):" in cap.err
    assert "[fleet-update] 実行中..." in cap.err
    assert "[fleet-update 完了]" in cap.err

    # CLI の --json と --quiet 併用時は stderr 進捗を出さず stdout JSON のみ出力する
    monkeypatch.setattr(
        fleet_update,
        "discover_hosts",
        lambda **_kwargs: (fleet_update.FleetDefaults(), hosts[:1]),
    )
    rc_q = fleet_update.main(["update", "--json", "--quiet"])
    cap_q = capsys.readouterr()
    assert rc_q == 0
    assert json.loads(cap_q.out)["ok"] is True
    assert "[fleet-update" not in cap_q.err

    # 非 JSON 失敗時は進捗行を除いた末尾から実エラー本文を抽出すること
    noisy_progress_stderr = (
        "\n".join(f"[safe-update {i}/6] 進捗行 {'x' * 80}" for i in range(1, 7))
        + "\n  [apply] 通常の適用ログ\n"
        + "Traceback (most recent call last):\n"
        + "RuntimeError: REAL_FAILURE_TAIL_MARKER\n"
    )
    extracted = fleet_update._extract_non_json_error(noisy_progress_stderr, "", 1)
    assert "REAL_FAILURE_TAIL_MARKER" in extracted
    assert "[safe-update 1/6]" not in extracted
