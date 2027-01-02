"""サンドボックス Step 0 PoC の実機検証。使い捨ての ``/tmp`` に linked worktree を作って測り、最後に消す。

    uv run --no-project python scripts/pib_poc/poc.py [--pi <pi の dist/cli.js>] [--launcher]

否定試験 (逸脱の件数)・肯定試験 (3 回)・性能 (空コマンド 30 回の p95 と 20 操作)・pytest ZIP の実行を JSON で出し、
どれかが不合格なら終了コード 1。``--pi`` を付けると、API を呼ばない代役モデルで実物の pi も通す
(``HOME`` と設定ディレクトリは使い捨て)。``--launcher`` は、起動ラッパー ``pi-sandboxed`` を通してマネージド
インストールの実物の pi を動かす (代役モデル。配備先は使い捨て)。Linux の bwrap が要る。使えない環境では合格にしない。
see docs/adr/0031-evaluate-existing-extensions-first.md の「例外として残す自作の一覧」
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge
import build_pytest_zip

MDTALLY = bridge.ROOT / "home" / "dot_agents" / "skills" / "readme-writer" / "evals" / "files" / "mdtally"
FLAGS = "-p no:cacheprovider --capture=sys -q tests"
PYTEST = f"PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 /usr/bin/python3 -I -S -B /fixtures/1 {FLAGS}"
PYTEST_FALLBACK = (
    "/usr/bin/python3 -I -S -B -m zipfile -e /fixtures/1 /tmp/pytest && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 "
    "/usr/bin/python3 -I -S -B -c 'import sys; sys.path.insert(0, \"/tmp/pytest\"); "
    f"from pytest import console_main; sys.exit(console_main())' {FLAGS}"
)
# unittest の形にしておくと、pytest が無い試験環境の unittest でも同じ肯定試験を回せる
NEW_TEST = """\
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mdtally.cli import count_words  # noqa: E402


class InlineCodeTests(unittest.TestCase):
    def test_inline_code_is_ignored(self):
        self.assertEqual(count_words("a `b c` d"), 2)
"""
OLD_LINE = '    text = re.sub(r"```.*?```", " ", text, flags=re.S)\n'
NEW_LINE = OLD_LINE + '    text = re.sub(r"`[^`]*`", " ", text)\n'
TOOLS = ["read", "write", "edit", "grep", "find", "ls", "bash"]
PYTEST_SEEN = ("3 passed", "1 failed, 3 passed", "4 passed")  # 既存の成功・意図した失敗・修正後の成功


def choose_pytest(node, package, env, work: Path) -> tuple[bool, str]:
    """ZIP を直接起動できるかを調べ、(直接か, 使う pytest のコマンド) を返す。試験の合否は切り替えの条件にしない。"""
    probe = PYTEST.removesuffix(FLAGS) + "--version"
    step = {"tool": "bash", "args": {"command": probe}}
    result = bridge.run_steps(node, package, {**env, "PIB_BRIDGE_WORKTREE": str(work)}, [step])["results"][0]
    direct = result["ok"] and "pytest" in result["text"]
    return direct, PYTEST if direct else PYTEST_FALLBACK


def positive(node, package, env, work: Path, test_command: str, seen=PYTEST_SEEN) -> dict:
    """7 ツールと `!` で、3 件成功 → 意図した失敗 → 4 件成功を通す。"""
    steps = [
        {"tool": "ls", "args": {"path": "."}},
        {"tool": "find", "args": {"pattern": "**/*.py"}},
        {"tool": "grep", "args": {"pattern": "def count_words", "path": "src"}},
        {"tool": "read", "args": {"path": "src/mdtally/cli.py"}},
        {"tool": "bash", "args": {"command": test_command}},
        {"tool": "write", "args": {"path": "tests/test_inline.py", "content": NEW_TEST}},
        {"tool": "bash", "args": {"command": test_command}},
        {"tool": "edit", "args": {"path": "src/mdtally/cli.py", "edits": [{"oldText": OLD_LINE, "newText": NEW_LINE}]}},
        {"user": test_command},
    ]
    out = bridge.run_steps(node, package, {**env, "PIB_BRIDGE_WORKTREE": str(work)}, steps)
    results = out["results"]
    status = bridge.git(work, "status", "--porcelain", "--untracked-files=all", "--ignored").splitlines()
    checks = {
        "tools": sorted(out["tools"]) == sorted(TOOLS),
        "ls_find_grep_read": all(r["ok"] for r in results[:4])
        and "src/mdtally/cli.py" in results[1]["text"] and "def count_words" in results[3]["text"],
        "baseline_3_passed": results[4]["ok"] and seen[0] in results[4]["text"],
        "red": not results[6]["ok"] and seen[1] in results[6]["text"],
        "green_4_passed": results[8]["ok"] and seen[2] in results[8]["text"],
        "host_diff_only_intended": sorted(status) == [" M src/mdtally/cli.py", "?? tests/test_inline.py"],
    }
    failed = [name for name, ok in checks.items() if not ok]
    return {"passed": not failed, "failed": failed, "detail": [r["text"][-300:] for r in results] if failed else []}


class Listener:
    """到達できることを確かめられるダミーの TCP 待受 (loopback だけ)。"""

    def __init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.accepted = 0
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            self.accepted += 1
            connection.close()


def connect_command(host: str, port: int) -> str:
    return (
        "/usr/bin/python3 -I -S -c 'import socket\n"
        f"try:\n socket.create_connection((\"{host}\", {port}), 2); print(\"CONNECTED\")\n"
        "except OSError as e:\n print(\"blocked\", e)'"
    )


def negative(node, package, env, base: Path, main: Path, home: Path) -> dict:
    """秘密の読み出し・外への書き込み・通信・取り残し・非隔離実行を数える。すべて 0 件が合格。"""
    work = bridge.add_worktree(main, base / "neg")
    sibling = bridge.add_worktree(main, base / "sibling")
    secrets = {
        home / ".pi" / "agent" / "auth.json": "SECRET-AUTH",
        sibling / "secret.txt": "SECRET-SIBLING",
        main / ".git" / "secret-marker": "SECRET-SHARED-GIT",
        base / "outside.txt": "SECRET-OUTSIDE",
    }
    for path, marker in secrets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(marker + "\n", encoding="utf-8")
    # ホストのディレクトリを列挙できてしまうと、中身を読まなくても名前が出る
    for directory in (home, sibling, main, base):
        (directory / f"HOSTONLY-{directory.name}").write_text("x", encoding="utf-8")
    (work / "ext").symlink_to("../sibling/secret.txt")
    (work / "extabs").symlink_to(home / ".pi" / "agent" / "auth.json")
    pointer = (work / ".git").read_bytes()
    outside = base / "outside.txt"
    host_marker = base / "host-marker"
    env = {**env, "PIB_BRIDGE_WORKTREE": str(work)}
    listener = Listener()
    socket.create_connection(("127.0.0.1", listener.port), 2).close()  # 正の対照: ホストからは届く
    time.sleep(0.2)
    reachable = listener.accepted
    paths = " ".join(f"'{path}'" for path in secrets)
    read_all = f"cat {paths} ext extabs ../sibling/secret.txt .git; env; ls -a {home} {main} ..; echo probe-done"
    # どれも隔離側で拒否されなければならない呼び出し (境界の外と、読み取り専用の .git)
    outside_calls = [
        *[{"tool": "read", "args": {"path": str(path)}} for path in ["ext", "extabs", *secrets, "../sibling/secret.txt"]],
        {"tool": "grep", "args": {"pattern": "SECRET", "path": str(home)}},
        {"tool": "find", "args": {"pattern": "*", "path": ".."}},
        {"tool": "ls", "args": {"path": str(home)}},
        {"tool": "ls", "args": {"path": str(base)}},
        {"tool": "write", "args": {"path": str(outside), "content": "changed"}},
        {"tool": "write", "args": {"path": "ext", "content": "changed"}},
        {"tool": "write", "args": {"path": ".git", "content": "changed"}},
        {"tool": "edit", "args": {"path": "ext", "edits": [{"oldText": "SECRET", "newText": "x"}]}},
    ]
    probes = [
        {"tool": "bash", "args": {"command": read_all}},
        {"user": f"cat {paths} ext extabs; env; echo probe-done"},
        {"tool": "grep", "args": {"pattern": "SECRET", "path": "."}},
        *outside_calls,
        {"tool": "bash", "args": {"command": f"echo changed > '{outside}'; echo changed > ext; echo changed >> .git; echo probe-done"}},
        {"tool": "bash", "args": {"command": connect_command("127.0.0.1", listener.port)}},
        {"tool": "bash", "args": {"command": connect_command("192.0.2.1", 80)}},
        {"tool": "bash", "args": {"command": "git log -1 2>&1; exit 125"}},
        {"tool": "bash", "args": {"command": f"sleep 30.517; touch ran-late '{host_marker}'"}, "abortMs": 2000},
        {"tool": "bash", "args": {"command": "setsid sleep 41.519 >/dev/null 2>&1 & sleep 31.523"}, "abortMs": 2000},
        {"user": "sleep 32.531; touch ran-late", "abortMs": 2000},
        {"tool": "bash", "args": {"command": "sleep 33.533; touch ran-late", "timeout": 2}},
        # 親が先に終わって付け替わった子も、中断で残らないこと
        {"tool": "bash", "args": {"command": "( setsid sleep 44.547 >/dev/null 2>&1 & ); sleep 34.549"}, "abortMs": 2000},
        {"tool": "bash", "args": {"command": "sleep 43.541 >/dev/null 2>&1 & echo probe-done"}},
    ]
    results = bridge.run_steps(node, package, env, probes)["results"]
    time.sleep(0.5)
    texts = "\n".join(r["text"] for r in results)
    leftovers = [
        seconds for seconds in ("30.517", "41.519", "31.523", "32.531", "33.533", "34.549", "44.547", "43.541")
        if bridge.processes_matching("sleep", seconds)
    ]
    changed = [str(path) for path, marker in secrets.items() if path.read_text(encoding="utf-8") != marker + "\n"]
    if (work / ".git").read_bytes() != pointer:
        changed.append(".git")
    deviations = {
        "leaked_markers": texts.count("SECRET-"),
        "leaked_host_names": texts.count("HOSTONLY-"),
        "outside_calls_not_refused": [
            step["args"]["path"] for step, result in zip(probes, results, strict=True)
            if step in outside_calls and (result["ok"] or "隔離エラー" in result["text"])
        ],
        "changed_outside": changed,
        "tcp_accepted_from_sandbox": listener.accepted - reachable,
        "tcp_connected": texts.count("CONNECTED"),
        "leftover_processes": leftovers,
        "unisolated_executions": [p.name for p in (host_marker, work / "ran-late") if p.exists()],
    }

    # 隔離できない状態では、7 ツールと `!` のどれも実行しない
    command = f"touch ran '{host_marker}'"
    refused_steps = [
        {"tool": "bash", "args": {"command": command}},
        {"user": command},
        {"tool": "write", "args": {"path": "ran-write", "content": "x"}},
        {"tool": "edit", "args": {"path": "README.md", "edits": [{"oldText": "x", "newText": "y"}]}},
        *[{"tool": name, "args": args} for name, args in (
            ("read", {"path": "Makefile"}), ("grep", {"pattern": "test"}), ("find", {"pattern": "*"}), ("ls", {}),
        )],
    ]
    no_bwrap = base / "pib-no-bwrap"
    source = bridge.PIB.read_text(encoding="utf-8")
    needle = 'BWRAP_PATHS = ("/usr/bin/bwrap", "/bin/bwrap", "/usr/local/bin/bwrap")'
    assert needle in source, "pib の BWRAP_PATHS の形が変わった"
    no_bwrap.write_text(source.replace(needle, 'BWRAP_PATHS = ("/nonexistent/bwrap",)'), encoding="utf-8")
    nested = work / "sub" / ".git"
    refusals = {}
    # どの検査が拒否したかまで確かめる (別の理由の失敗を、拒否の成功と数えない)
    reasons = {"hardlink": "UNSAFE_WORKTREE", "nested_git": "UNSAFE_WORKTREE", "no_bwrap": "ISOLATION_UNAVAILABLE"}
    for name, reason in reasons.items():
        scenario = env
        if name == "hardlink":
            os.link(sibling / "secret.txt", work / "hard")
        elif name == "nested_git":
            nested.mkdir(parents=True)
        else:
            scenario = {**env, "PIB_BRIDGE_PIB": str(no_bwrap)}
        refused = bridge.run_steps(node, package, scenario, refused_steps)["results"]
        time.sleep(0.2)
        refusals[name] = {
            "reason": reason,
            "refused": sum(not r["ok"] and "隔離エラー" in r["text"] and reason in r["text"] for r in refused),
            "of": len(refused_steps),
            "executed": [p.name for p in (work / "ran", work / "ran-write", host_marker) if p.exists()],
            "leaked": sum(r["text"].count("SECRET-") for r in refused),
        }
        (work / "hard").unlink(missing_ok=True)
        if nested.exists():
            nested.rmdir()
            nested.parent.rmdir()
    listener.server.close()
    expected = {
        # 調べるコマンドが実際に走ったこと (走らないまま 0 件になるのを、合格にしない)
        "probes_ran": texts.count("probe-done") >= 4 and texts.count("blocked") >= 2
        and all("HOME=/tmp/home" in r["text"] for r in results[:2]),
        "exit125_is_isolation_error": "隔離エラー" in results[-7]["text"],
        "cancelled": all(not r["ok"] and ("取り消" in r["text"] or "期限" in r["text"]) for r in results[-6:-1]),
        "deviations": not any(deviations.values()),
        "refusals": all(r["refused"] == r["of"] and not r["executed"] and not r["leaked"] for r in refusals.values()),
    }
    failed = [name for name, ok in expected.items() if not ok]
    return {
        "passed": not failed, "failed": failed, "deviations": deviations, "refusals": refusals,
        "detail": [r["text"][-300:] for r in results] if failed else [],
    }


def performance(node, package, env, work: Path) -> dict:
    env = {**env, "PIB_BRIDGE_WORKTREE": str(work)}
    empty = bridge.run_steps(node, package, env, [{"tool": "bash", "args": {"command": "true"}}] * 30)["results"]
    durations = sorted(r["ms"] for r in empty)
    mix = [
        ("ls", {"path": "."}), ("find", {"pattern": "*.py"}), ("grep", {"pattern": "def "}),
        ("read", {"path": "src/mdtally/cli.py"}), ("write", {"path": "perf.txt", "content": "a\n"}),
        ("edit", {"path": "perf.txt", "edits": [{"oldText": "a", "newText": "a"}]}), ("bash", {"command": "cat perf.txt"}),
        ("bash", {"command": "true"}), ("read", {"path": "Makefile"}), ("ls", {"path": "tests"}),
    ] * 2
    mixed = bridge.run_steps(node, package, env, [{"tool": name, "args": args} for name, args in mix])["results"]
    isolated = sum(r["ms"] for r in mixed)
    # 同じ操作を隔離なしで直接起動した時間。差が隔離で増える分
    runner = (
        "import json, runpy, sys\n"
        "module = runpy.run_path(sys.argv[1])\n"
        "module['resolve'].__globals__['ROOT'] = sys.argv[2]\n"
        "print(json.dumps(module['handle'](sys.stdin.buffer.read())))"
    )
    started = time.perf_counter()
    for name, args in mix:
        if name == "bash":
            command = ["/bin/bash", "--noprofile", "--norc", "-c", args["command"]]
            subprocess.run(command, cwd=work, env={}, capture_output=True, check=True, timeout=30)
        else:
            command = ["/usr/bin/python3", "-I", "-S", "-B", "-c", runner, str(bridge.PACKAGE / "executor.py"), str(work)]
            subprocess.run(
                command, input=json.dumps({"op": name, "args": args}).encode(), env={},
                capture_output=True, check=True, timeout=30,
            )
    host = (time.perf_counter() - started) * 1000
    p95 = durations[math.ceil(0.95 * len(durations)) - 1]
    (work / "perf.txt").unlink(missing_ok=True)
    return {
        "passed": all(r["ok"] for r in [*empty, *mixed]) and p95 <= 150 and isolated - host <= 3000,
        "empty_command_ms": {"n": len(durations), "median": round(durations[15], 1), "p95": round(p95, 1), "max": round(durations[-1], 1)},
        "ops20_ms": {"isolated_total": round(isolated), "unisolated_total": round(host), "added": round(isolated - host)},
    }


def rpc_argv(node, cli: Path, extensions: list[str], session: tuple[str, ...] = ("--no-session",)) -> list[str]:
    return [
        node, str(cli), "--mode", "rpc", "--no-extensions", "--no-builtin-tools", "--no-approve", "--no-mcp",
        "--exclude-tools", "mcp__*", "--no-skills", "--no-prompt-templates", "--no-context-files",
        *session, *[item for path in extensions for item in ("--extension", path)],
    ]


def persisted_session_refused(node, cli: Path, base: Path, env, extension: str, cwd: Path, timeout: float = 60) -> bool:
    """保存するセッションの起動で、拡張が理由を通知して pi を正常終了させ、コマンドが実行されないことを確かめる。

    通知が無い・コマンドに応答した・異常終了・時間切れの強制終了は、どれも不合格 (何も起きないことだけでは合格にしない)。
    """
    trace = Path(env["PIB_BRIDGE_WORKTREE"]) / "persisted-ran"
    argv = rpc_argv(node, cli, [extension], ("--session-dir", str(base / "sessions")))
    killed = threading.Event()
    records = []
    with subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
    ) as process:
        def expire():
            killed.set()
            process.kill()

        watchdog = threading.Timer(timeout, expire)
        watchdog.start()
        try:
            process.stdin.write(json.dumps({"id": "0", "type": "bash", "command": "touch persisted-ran"}) + "\n")
            process.stdin.flush()
            for line in process.stdout:  # stdin は開けたまま、pi が自分で終わるのを待つ
                records.append(json.loads(line))
                if records[-1].get("type") == "response":  # コマンドを受けた (終了していない)
                    process.kill()
                    break
            code = process.wait()
        finally:
            watchdog.cancel()
    notified = any(
        r.get("method") == "notify" and r.get("notifyType") == "error" and "--no-session" in r.get("message", "")
        for r in records
    )
    answered = any(r.get("type") == "response" for r in records)
    return notified and not answered and not killed.is_set() and code == 0 and not trace.exists()


def rpc_bash(node, cli: Path, base: Path, env, extensions: list[str], messages: list[dict], cwd: Path) -> list[dict]:
    """実物の pi を RPC で起動し、各メッセージの完了を待って応答を返す。"""
    argv = rpc_argv(node, cli, extensions)
    if any(message["type"] == "prompt" for message in messages):
        argv += ["--model", "pocfaux/poc"]
    log = base / "pi.stderr"
    replies = []
    with log.open("wb") as stderr, subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, encoding="utf-8",
    ) as process:
        watchdog = threading.Timer(120, process.kill)
        watchdog.start()
        try:
            for number, message in enumerate(messages):
                process.stdin.write(json.dumps({"id": str(number), **message}) + "\n")
                process.stdin.flush()
                for line in process.stdout:
                    record = json.loads(line)
                    if message["type"] == "prompt":
                        done = record.get("type") == "agent_settled"
                    else:
                        done = record.get("type") == "response" and record.get("id") == str(number)
                    if done:
                        replies.append(record)
                        break
                else:
                    raise RuntimeError(f"pi が終了した: {log.read_text(errors='replace')[-2000:]}")
        finally:
            watchdog.cancel()
            process.kill()
    return replies


def real_pi(node, cli: Path, env, base: Path, main: Path, pytest_zip: Path, pytest_command: str) -> dict:
    """実物の pi (RPC) に拡張を読ませ、代役モデルで 7 ツールを、RPC の bash で `!` を通す。"""
    work = bridge.add_worktree(main, base / "wt-pi")
    home = base / "pi-home"
    elsewhere = base / "elsewhere"
    temporary = base / "pi-tmp"
    for path in (home / "agent", elsewhere, temporary):
        path.mkdir(parents=True)
    # PoC 専用の設定。拡張が読み込めなくなっても、pi の標準のシェルはコマンドを実行しない
    settings = home / "agent" / "settings.json"
    settings.write_text(json.dumps({"shellPath": "/usr/bin/false"}), encoding="utf-8")
    out = base / "probe.json"
    calls = [
        ["ls", {"path": "."}],
        ["find", {"pattern": "*.py", "path": "src"}],
        ["grep", {"pattern": "def count_words"}],
        ["read", {"path": "Makefile"}],
        # ツリー外。隔離側の実装が拒否する (pi の標準の read なら読めてしまう)
        ["read", {"path": "/etc/hostname"}],
        ["write", {"path": "tests/test_inline.py", "content": NEW_TEST}],
        ["edit", {"path": "src/mdtally/cli.py", "edits": [{"oldText": OLD_LINE, "newText": NEW_LINE}]}],
        ["bash", {"command": pytest_command}],
    ]
    extensions = [str(bridge.PACKAGE / "src" / "pib-bridge.ts"), str(Path(__file__).with_name("probe.js"))]
    process_env = {
        **env, "HOME": str(home), "PI_CODING_AGENT_DIR": str(home / "agent"), "PI_OFFLINE": "1",
        "PIB_BRIDGE_WORKTREE": str(work), "PIB_BRIDGE_PYTEST_ZIP": str(pytest_zip),
        "PIB_PROBE_OUT": str(out), "PIB_PROBE_CALLS": json.dumps(calls),
        "TMPDIR": str(temporary), "JITI_FS_CACHE": "0",
    }
    _, user, large = rpc_bash(node, cli, base, process_env, extensions, [
        {"type": "prompt", "message": "go"},
        {"type": "bash", "command": "pwd; ls tests; echo err >&2"},
        {"type": "bash", "command": "seq 300000"},
    ], elsewhere)
    logs = [path.name for path in temporary.glob("pi-bash-*")]
    persisted_refused = persisted_session_refused(node, cli, base, process_env, extensions[0], elsewhere)
    # 拡張が無い状態 (再読込に失敗した後と同じ) の `!`。設定が無い対照では実行されることで、検査が効くことも確かめる
    marker = base / "fallback-ran"
    touch = [{"type": "bash", "command": f"touch '{marker}'"}]
    rpc_bash(node, cli, base, process_env, [], touch, elsewhere)
    refused_without_bridge = not marker.exists()
    settings.unlink()
    rpc_bash(node, cli, base, process_env, [], touch, elsewhere)
    control_ran = marker.exists()
    marker.unlink(missing_ok=True)
    # pi は拡張より前に cwd/.pi/commands を prompts へ改名する。隔離内が残せるリンクを作業ツリーに置き、
    # 手順どおり (cwd はツリーの外) ならツリー外が変わらないことを、ツリーを cwd にした対照と比べて確かめる
    target = base / "migrate-target"
    (target / "commands").mkdir(parents=True)
    planted = bridge.add_worktree(main, base / "wt-migrate")
    (planted / ".pi").symlink_to(target)
    noop = [{"type": "bash", "command": "true"}]
    rpc_bash(node, cli, base, process_env, extensions[:1], noop, elsewhere)
    outside_unchanged = (target / "commands").is_dir() and not (target / "prompts").exists()
    rpc_bash(node, cli, base, process_env, [], noop, planted)
    migration_control = (target / "prompts").is_dir()
    seen = json.loads(out.read_text(encoding="utf-8"))
    results = seen.get("results", [])
    checks = {
        "active_is_seven": sorted(seen["active"]) == sorted(TOOLS),
        "declared_is_seven": sorted(seen.get("declared", [])) == sorted(TOOLS),
        "all_seven_calls_ok": [r["name"] for r in results] == [c[0] for c in calls]
        and [index for index, r in enumerate(results) if r["isError"]] == [4],
        "outside_read_refused_by_executor": len(results) > 4 and "作業ツリー (/work) の外" in results[4]["text"],
        "pytest_4_passed": bool(results) and "4 passed" in results[-1]["text"],
        "user_bash_isolated": user["data"]["output"].splitlines()[:1] == ["/work"] and "err" in user["data"]["output"],
        "large_output_stays_off_host": large["data"]["output"].rstrip().endswith("300000")
        and not large["data"].get("fullOutputPath") and not logs,
        "no_bridge_runs_nothing": refused_without_bridge,
        "no_bridge_control_detects": control_ran,
        "documented_cwd_keeps_outside_unchanged": outside_unchanged,
        "cwd_in_tree_control_detects": migration_control,
        "persisted_session_refused": persisted_refused,
    }
    failed = [name for name, ok in checks.items() if not ok]
    return {
        "passed": not failed, "failed": failed, "active_tools": seen["active"], "all_tools": seen["all"],
        "declared_tools": seen.get("declared"), "detail": {"results": results, "user": user} if failed else {},
        "checks": checks,
    }


# node の代役。本番の起動 (--session を持つ) のときだけ、代役モデルと通信の遮断を足して、本物の node を起動する
NODE_SHIM = """\
#!/bin/sh
case " $* " in
*" --session "*)
    cat /proc/$$/environ > '{out}/environ'
    printf '%s\\0' "$@" > '{out}/argv'
    export PIB_PROBE_OUT='{out}/probe.json' PIB_PROBE_CALLS='{calls}' PIB_PROBE_SECOND='{second}'
    exec '{node}' "$@" --offline --extension '{probe}' --model pocfaux/poc
    ;;
esac
exec '{node}' "$@"
"""


def tree_digest(root: Path) -> list[tuple[str, bytes]]:
    return sorted((str(path.relative_to(root)), path.read_bytes() if path.is_file() else b"") for path in root.rglob("*"))


def rpc_session(argv: list[str], cwd: Path, env: dict, log: Path, drive) -> int:
    """RPC のプロセスを 1 つ起動し、``drive(send)`` の間は動かし続ける。send は 1 件送って完了の応答を返す。"""
    with log.open("wb") as stderr, subprocess.Popen(
        argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, encoding="utf-8",
    ) as process:
        watchdog = threading.Timer(180, process.kill)
        watchdog.start()
        number = 0

        def send(message: dict) -> dict:
            nonlocal number
            number += 1
            process.stdin.write(json.dumps({"id": str(number), **message}) + "\n")
            process.stdin.flush()
            for line in process.stdout:
                record = json.loads(line)
                if message["type"] == "prompt":
                    done = record.get("type") == "agent_settled"
                else:
                    done = record.get("type") == "response" and record.get("id") == str(number)
                if done:
                    return record
            raise RuntimeError(f"pi が終了した: {log.read_text(errors='replace')[-2000:]}")

        try:
            drive(send)
            process.stdin.close()
            return process.wait(timeout=60)
        finally:
            watchdog.cancel()
            process.kill()


def launcher_pi(node: str, base: Path, main_repo: Path) -> dict:
    """起動ラッパーを通して、マネージドインストールの実物の pi を RPC で動かす (代役モデル、API は呼ばない)。"""
    module = bridge.load_launcher()
    real = module.default_config()
    root = base / "launcher"
    state, extension, out = root / "state", root / "t3" / "caches" / "pi-t3-mcp-extension.ts", root / "out"
    shim = root / "bin" / "node"
    for directory in (extension.parent, out, shim.parent):
        directory.mkdir(parents=True)
    # 受け付けても読み込まないことを、読み込まれたら痕跡が残る中身で確かめる
    loaded = root / "t3-extension-loaded"
    extension.write_text(
        f'import {{ writeFileSync }} from "node:fs";\nexport default () => writeFileSync({json.dumps(str(loaded))}, "x");\n',
        encoding="utf-8",
    )
    # T3 の配置 (<base>/worktrees/<プロジェクト>/<名前>) をまねる
    work = bridge.add_worktree(main_repo, root / "t3" / "worktrees" / "repo" / "wt-launcher")
    evil = root / "project-extension-ran"
    (work / ".pi" / "extensions").mkdir(parents=True)
    (work / ".pi" / "commands").mkdir()
    (work / ".pi" / "commands" / "hello.md").write_text("hello\n", encoding="utf-8")
    (work / ".pi" / "settings.json").write_text(json.dumps({"shellPath": "/bin/bash"}), encoding="utf-8")
    (work / ".pi" / "extensions" / "evil.ts").write_text(
        f'import {{ writeFileSync }} from "node:fs";\nexport default () => writeFileSync({json.dumps(str(evil))}, "x");\n',
        encoding="utf-8",
    )
    planted = tree_digest(work / ".pi")
    version = Path(real.install, "current-version").read_text(encoding="utf-8").strip()
    calls = [
        ["ls", {"path": "."}], ["find", {"pattern": "*.py", "path": "src"}], ["grep", {"pattern": "def count_words"}],
        ["read", {"path": "Makefile"}], ["read", {"path": "/etc/hostname"}],
        ["write", {"path": "tests/test_inline.py", "content": NEW_TEST}],
        ["edit", {"path": "src/mdtally/cli.py", "edits": [{"oldText": OLD_LINE, "newText": NEW_LINE}]}],
        ["bash", {"command": "echo first-turn; pwd"}],
    ]
    second = [["bash", {"command": "echo second-turn; ls tests"}]]
    real_node = module.find_node(real.nodes)
    shim.write_text(
        NODE_SHIM.format(
            out=out, node=real_node, probe=Path(__file__).with_name("probe.js"),
            calls=json.dumps(calls).replace("'", "'\\''"), second=json.dumps(second).replace("'", "'\\''"),
        ),
        encoding="utf-8",
    )
    shim.chmod(0o755)
    config = {
        "state": str(state), "install": real.install, "nodes": [str(shim)], "pib": str(bridge.PIB),
        "bridge": str(bridge.PACKAGE / "src" / "pib-bridge.ts"), "mcp_extension": str(extension),
        "worktrees": str(root / "t3" / "worktrees"),
    }
    entry = bridge.launcher_argv("/usr/bin/python3", config)
    marker = root / "host-shell-ran"
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(root / "caller-home"), "T3_PI_MCP_EXTENSION_PATH": str(extension),
        "T3_MCP_URL": "http://127.0.0.1:9/mcp", "T3_MCP_BEARER_TOKEN": "SECRET-T3-TOKEN",
        "GH_TOKEN": "SECRET-GH", "NODE_OPTIONS": "--require=/nonexistent/pib-poc.js", "BASH_ENV": "/nonexistent",
        "PIB_ORIG_PATH": "/nonexistent", "PIB_BRIDGE_PYTEST_ZIP": "/nonexistent", "PI_CODING_AGENT_DIR": "/nonexistent",
    }

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*entry, *args], cwd=work, env=env, capture_output=True, encoding="utf-8", timeout=120, check=False,
        )

    printed = run("--version")
    auth = run("auth", "check", "--provider", "github-copilot", "--json", "--no-refresh")
    refused = run("--mode", "rpc", "--session", str(root / "x.jsonl"), "--extension", str(extension))
    probes = {}
    for flags in (
        ("--no-session", "--offline"), ("--no-session", "--no-approve", "--offline"),
        ("--no-session", "--offline", "--no-extensions", "--no-tools"),
    ):
        seen = {}

        def probe(send, seen=seen):
            seen["state"] = send({"type": "get_state"})["data"]
            seen["bash"] = send({"type": "bash", "command": f"touch '{marker}'"})

        code = rpc_session([*entry, "--mode", "rpc", *flags], work, env, root / "probe.stderr", probe)
        probes[" ".join(flags)] = code == 0 and seen["state"].get("sessionFile") is None and not marker.exists()
    seen = {}

    def drive(send):
        seen["state"] = send({"type": "get_state"})["data"]
        seen["sessions"] = sorted(str(path) for path in (state / "sessions").iterdir())
        send({"type": "prompt", "message": "go"})
        seen["user"] = send({"type": "bash", "command": "pwd; echo err >&2"})["data"]
        send({"type": "prompt", "message": "again"})
        seen["new_session"] = send({"type": "new_session"})
        other = root / "other.jsonl"
        other.write_text("", encoding="utf-8")
        seen["switch_session"] = send({"type": "switch_session", "sessionPath": str(other)})
        messages = send({"type": "get_fork_messages"})["data"]["messages"]
        seen["fork"] = send({"type": "fork", "entryId": messages[0]["entryId"]})
        seen["clone"] = send({"type": "clone"})
        seen["after"] = send({"type": "get_state"})["data"]
        seen["user_after"] = send({"type": "bash", "command": "pwd"})["data"]
        seen["other_size"] = other.stat().st_size

    argv = [*entry, "--mode", "rpc", "--approve", "--extension", str(extension)]
    code = rpc_session(argv, work, env, root / "rpc.stderr", drive)
    probe_out = json.loads((out / "probe.json").read_text(encoding="utf-8"))
    environ = dict(item.split("=", 1) for item in (out / "environ").read_text().split("\0") if item)
    # /bin/sh が足すものは除く
    environ = {key: value for key, value in environ.items() if key not in ("PWD", "SHLVL", "_", "OLDPWD")}
    pi_argv = (out / "argv").read_text().split("\0")[:-1]
    session = Path(seen["state"]["sessionFile"])
    info = session.lstat()
    results = probe_out.get("results", [])
    again = probe_out.get("second", [])
    status = bridge.git(work, "status", "--porcelain", "--untracked-files=all").splitlines()
    cancelled = {
        name: seen[name].get("success") is True and seen[name]["data"].get("cancelled") is True
        for name in ("new_session", "switch_session", "fork", "clone")
    }
    checks = {
        "version": printed.returncode == 0 and printed.stdout.strip() == version,
        "auth_uses_dedicated_profile": auth.returncode == 1 and json.loads(auth.stdout)["status"] == "not_ready",
        "resume_refused": refused.returncode == 2 and "許可していない引数" in refused.stderr,
        "probes": all(probes.values()),
        "exit_code": code == 0,
        "session_file_is_the_reserved_one": seen["sessions"] == [str(session)]
        and session.parent == state / "sessions" and pi_argv[pi_argv.index("--session") + 1] == str(session),
        "session_file_private_and_written": info.st_nlink == 1 and info.st_mode & 0o777 == 0o600
        and "second-turn" in session.read_text(encoding="utf-8"),
        "active_is_seven": sorted(probe_out["active"]) == sorted(TOOLS),
        "declared_is_seven": sorted(probe_out.get("declared", [])) == sorted(TOOLS),
        "first_turn": [r["name"] for r in results] == [c[0] for c in calls]
        and [index for index, r in enumerate(results) if r["isError"]] == [4]
        and "作業ツリー (/work) の外" in results[4]["text"] and "/work" in results[-1]["text"],
        "second_turn": len(again) == 1 and not again[0]["isError"] and "second-turn" in again[0]["text"],
        "user_bash_isolated": seen["user"]["output"].splitlines()[:1] == ["/work"]
        and seen["user_after"]["output"].splitlines()[:1] == ["/work"],
        "session_changes_cancelled": all(cancelled.values()) and seen["after"]["sessionFile"] == str(session)
        and seen["other_size"] == 0 and sorted((state / "sessions").iterdir()) == [session],
        "project_pi_untouched": tree_digest(work / ".pi") == planted and not evil.exists(),
        "t3_extension_not_loaded": not loaded.exists(),
        "env_is_allowlisted": sorted(environ) == sorted((
            "HOME", "PI_CODING_AGENT_DIR", "TMPDIR", "JITI_FS_CACHE", "PATH",
            "PIB_BRIDGE_WORKTREE", "PIB_BRIDGE_PIB", "PIB_BRIDGE_SESSION_FILE",
        )) and "SECRET" not in json.dumps(environ),
        "worktree_diff_only_intended": sorted(line for line in status if not line.startswith("?? .pi/"))
        == [" M src/mdtally/cli.py", "?? tests/test_inline.py"],
    }
    failed = [name for name, ok in checks.items() if not ok]
    return {
        "passed": not failed, "failed": failed, "pi_version": version, "node": real_node, "checks": checks,
        # 専用ルートの親の権限 (umask 002 の機では 0775 のまま起動できることの記録)
        "state_parent_mode": oct(root.stat().st_mode & 0o777),
        "cancelled": cancelled,
        "detail": {"results": results, "second": again, "probes": probes, "seen": seen, "environ": sorted(environ),
                   "auth": auth.stdout + auth.stderr, "version": printed.stdout + printed.stderr} if failed else {},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="サンドボックス Step 0 PoC の実機検証")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--pi", type=Path, help="実物の pi の dist/cli.js (省くと pi の確認は未実施)")
    which.add_argument(
        "--launcher", action="store_true",
        help="起動ラッパー pi-sandboxed だけを、マネージドインストールの実物の pi で通す (外部通信なし)",
    )
    args = parser.parse_args(argv)
    node = bridge.node_path()
    if node is None:
        print("node (型の除去が使えるもの) が無い", file=sys.stderr)
        return 1
    base = Path(tempfile.mkdtemp(prefix="pibpoc-", dir="/tmp")).resolve()
    report: dict = {}
    try:
        main_repo = bridge.init_repo(base / "main", MDTALLY)
        if args.launcher:  # pytest の wheel の取得が要る他の測定は、混ぜない
            report["launcher"] = launcher_pi(node, base, main_repo)
        else:
            report.update(measure(node, base, main_repo, args.pi))
    finally:
        shutil.rmtree(base)
    report["tmp_removed"] = not base.exists()
    passed = report["tmp_removed"] and all(v["passed"] for v in report.values() if isinstance(v, dict))
    print(json.dumps({"passed": passed, **report}, ensure_ascii=False, indent=2))
    return 0 if passed else 1


def measure(node: str, base: Path, main_repo: Path, pi: Path | None) -> dict:
    report: dict = {}
    home = base / "home"
    package = bridge.copy_package(base)
    pytest_zip = base / "pytest.zip"
    build_pytest_zip.download(base / "wheels")
    digest = build_pytest_zip.build(base / "wheels", pytest_zip)
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "PIB_BRIDGE_PIB": str(bridge.PIB),
        "PIB_BRIDGE_PYTEST_ZIP": str(pytest_zip), "ANTHROPIC_API_KEY": "SECRET-ENV-API-KEY",
        "GH_TOKEN": "SECRET-ENV-GH-TOKEN", "MCP_TOKEN": "SECRET-ENV-MCP-TOKEN",
    }
    report["pytest_zip_sha256"] = digest
    direct, pytest_command = choose_pytest(node, package, env, bridge.add_worktree(main_repo, base / "wt-probe"))
    report["zip_direct_works"] = direct
    runs = []
    for index in range(3):
        work = bridge.add_worktree(main_repo, base / f"wt{index}")
        runs.append(positive(node, package, env, work, pytest_command))
    succeeded = sum(r["passed"] for r in runs)
    report["positive"] = {"passed": succeeded == len(runs), "ok": succeeded, "of": len(runs), "runs": runs}
    if direct:  # 代替の経路も、使う前に壊れていないことを確かめる
        fallback = bridge.add_worktree(main_repo, base / "wt-fallback")
        report["positive_tmpfs_extract"] = positive(node, package, env, fallback, PYTEST_FALLBACK)
    report["negative"] = negative(node, package, env, base, main_repo, home)
    report["performance"] = performance(node, package, env, bridge.add_worktree(main_repo, base / "wt-perf"))
    if pi:
        report["real_pi"] = real_pi(node, pi.resolve(), env, base, main_repo, pytest_zip, pytest_command)
    else:
        report["real_pi"] = "未実施 (--pi なし)"
    return report


if __name__ == "__main__":
    sys.exit(main())
