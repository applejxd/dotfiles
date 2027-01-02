"""pib-bridge (サンドボックス Step 0 PoC) の契約試験。

- ready 行の照合: 分割位置 × 終了コード × 終了理由の全探索と、実装を壊すと落ちること (変異)。
- 起動の固定・直列化・中断時の子孫の消滅・設定なしの fail-closed: 代役の pib で、実際の拡張を node で動かす。
- 隔離内のファイル操作ヘルパー: 純粋な部分を直接呼ぶ。
- 実隔離: bwrap の名前空間を作れる機だけで、否定試験と肯定試験を通す。作れない環境 (CI) では skip せず、
  すべての入口が隔離エラーで止まることを確かめる (実隔離は未検査になる。実機の確認は scripts/pib_poc/poc.py)。

see docs/adr/0031-evaluate-existing-extensions-first.md の「例外として残す自作の一覧」
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "pib_poc"))
import bridge  # noqa: E402
import build_pytest_zip  # noqa: E402
import poc  # noqa: E402

LINUX = sys.platform == "linux"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="pib は Linux 専用 (Windows には配らない)")
UNITTEST = "/usr/bin/python3 -I -S -B -m unittest discover -s tests"


def _load_executor():
    spec = importlib.util.spec_from_file_location("pib_bridge_executor", bridge.PACKAGE / "executor.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def node() -> str:
    path = bridge.node_path()
    assert path, "TypeScript の型の除去を使える node が要る (skip にすると、拡張が未検査のまま通る)"
    return path


@pytest.fixture
def package(tmp_path) -> Path:
    return bridge.copy_package(tmp_path)


def run_module(node: str, package: Path, script: str, data: object) -> dict:
    """拡張の写しの中で ESM を動かし、最後の行の JSON を返す。"""
    (package / "check.mjs").write_text(script, encoding="utf-8")
    result = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", "check.mjs"],
        input=json.dumps(data), cwd=package, capture_output=True, encoding="utf-8", timeout=120, check=False,
        env={"PATH": "/usr/bin:/bin", "HOST_SECRET": "must-not-inherit"},
    )
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout.splitlines()[-1])


# --- ready 行の照合 ----------------------------------------------------------

FRAME_CHECK = """\
import { READY, ReadyFrame } from "./src/isolation.ts";
const stream = Buffer.concat([READY, Buffer.from("xy")]);
const failures = [];
let checked = 0;
const feed = (chunks) => {
  const frame = new ReadyFrame();
  const rest = [];
  try {
    for (const chunk of chunks) rest.push(frame.push(chunk));
  } catch {
    return { threw: true };
  }
  return { ready: frame.ready, rest: Buffer.concat(rest).toString() };
};
for (let i = 0; i <= stream.length; i++) for (let j = i; j <= stream.length; j++) {
  const got = feed([stream.subarray(0, i), stream.subarray(i, j), stream.subarray(j)]);
  checked++;
  if (got.threw || !got.ready || got.rest !== "xy") failures.push(["split", i, j, got]);
}
for (let k = 0; k < READY.length; k++) for (let i = 0; i <= READY.length; i++) {
  const bad = Buffer.from(stream);
  bad[k] ^= 1;
  checked++;
  if (!feed([bad.subarray(0, i), bad.subarray(i)]).threw) failures.push(["corrupt", k, i]);
  const short = feed([READY.subarray(0, Math.min(i, k)), READY.subarray(Math.min(i, k), k)]);
  checked++;
  if (short.threw || short.ready || short.rest !== "") failures.push(["truncated", k, i, short]);
}
console.log(JSON.stringify({ checked, failures: failures.slice(0, 5), size: READY.length }));
"""

# 起動の代役。最後の引数の指示に従って、ready 行を分けて出し、指定のコードで終わる
FAKE_FRAMES = """\
import json, sys, time
case = json.loads(sys.argv[-1])
ready = b'{"status":"ready"}\\n'
out = sys.stdout.buffer
def emit(data):
    out.write(data)
    out.flush()
split, reason = case["split"], case["reason"]
at = min(split, len(ready) - 1)
if reason == "timeout":
    emit(ready[:split])
    time.sleep(12)
elif reason == "missing":
    emit(ready[:at])
    sys.exit(case["code"])
else:
    frame = bytearray(ready)
    if reason == "badjson":
        frame[at] ^= 1
    emit(bytes(frame[:split]))
    time.sleep(0.002)
    emit(bytes(frame[split:]) + b"payload")
    sys.exit(case["code"])
"""

PROCESS_CHECK = """\
import { IsolatedRunner, IsolationError, READY } from "./src/isolation.ts";
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { splits, fake, linux } = JSON.parse(Buffer.concat(chunks).toString());
const cases = [];
for (const reason of ["normal", "missing", "badjson", "timeout", "spawn"])
  for (const split of splits) for (const code of [0, 1, 125, 127]) cases.push({ reason, split, code });

async function one(c) {
  const early = c.reason === "timeout" && c.split < READY.length;
  const started = Date.now();
  const runner = new IsolatedRunner({
    python: c.reason === "spawn" ? "/nonexistent/python3" : "/usr/bin/python3",
    pib: fake, worktree: "/w", fixtures: [], startupMs: early ? 1500 : 20000, settleMs: 5000,
  });
  const data = [];
  let got;
  try {
    const timeoutMs = early ? 100 : c.reason === "timeout" ? 1000 : 30000;
    const exit = await runner.run([JSON.stringify(c)], { timeoutMs, onData: (d) => data.push(d) });
    got = `exit ${exit}`;
  } catch (error) {
    got = error instanceof IsolationError ? "isolation" : "other";
  }
  // 期待は、仕様 (正常な ready の後の 125 以外だけが値を返す) から書く
  let want = "isolation";
  if (c.reason === "normal" && c.code !== 125) want = `exit ${c.code}`;
  if (c.reason === "timeout" && !early && linux) want = "other"; // ready の後の期限超過 (/proc が無ければ確認できず隔離エラー)
  const output = Buffer.concat(data).toString();
  const wantOutput = c.reason === "normal" ? "payload" : "";
  const late = early && Date.now() - started > 9000; // 起動の期限が効かず、代役が自分で終わるまで待った
  return got === want && output === wantOutput && !late ? undefined : { ...c, got, want, output, late };
}

const failures = [];
let next = 0;
await Promise.all(Array.from({ length: 16 }, async () => {
  while (next < cases.length) {
    const failure = await one(cases[next++]);
    if (failure) failures.push(failure);
  }
}));
console.log(JSON.stringify({ checked: cases.length, failed: failures.length, failures: failures.slice(0, 5) }));
"""


def test_ready_frame_exhaustive(node, package):
    result = run_module(node, package, FRAME_CHECK, None)
    size = result["size"]
    assert size == len(build_ready()), result
    assert result["failures"] == []
    stream = size + 2
    assert result["checked"] == (stream + 1) * (stream + 2) // 2 + 2 * size * (size + 1)


def build_ready() -> bytes:
    """pib が出す ready 行 (拡張の定数と pib の定数が一致することの基準)。"""
    source = bridge.PIB.read_text(encoding="utf-8")
    assert "STRICT_READY = b'{\"status\":\"ready\"}\\n'" in source
    return b'{"status":"ready"}\n'


def _process_check(node, package, tmp_path, splits):
    fake = tmp_path / "fake_frames.py"
    fake.write_text(FAKE_FRAMES, encoding="utf-8")
    return run_module(node, package, PROCESS_CHECK, {"splits": splits, "fake": str(fake), "linux": LINUX})


def test_launch_outcome_exhaustive_over_split_exit_code_and_reason(node, package, tmp_path):
    splits = list(range(len(build_ready()) + 1))
    result = _process_check(node, package, tmp_path, splits)
    assert result["failures"] == []
    assert result["checked"] == 5 * len(splits) * 4


MUTANTS = {
    "125 を通常の終了にする": ("(status ?? exited) === 125", "(status ?? exited) === 126"),
    "ready 行の照合を外す": ("if (chunk[used] !== READY[this.#matched])", "if (false)"),
    "先頭 1 バイトで ready とする": ("this.#matched === READY.length", "this.#matched >= 1"),
    "ready 欠落を見逃す": ("if (!frame.ready) throw", "if (false) throw"),
    "起動期限を外す": ('stop(new IsolationError("ready 行が期限内に届かない"))', "undefined"),
    "実行期限を起動から数える": (
        "const onAbort = () => stop(",
        'deadline = setTimeout(() => stop(new Error("期限")), timeoutMs);\n\t\tconst onAbort = () => stop(',
    ),
}


@pytest.mark.parametrize("name", MUTANTS)
def test_exhaustive_check_detects_mutations(node, package, tmp_path, name):
    old, new = MUTANTS[name]
    source = package / "src" / "isolation.ts"
    text = source.read_text(encoding="utf-8")
    assert text.count(old) == 1, "変異の対象が実装に無い"
    source.write_text(text.replace(old, new), encoding="utf-8")
    result = _process_check(node, package, tmp_path, [0, 1, 9, len(build_ready()) - 1, len(build_ready())])
    assert result["failed"] > 0, name


# --- 起動の固定・直列化・中断 (代役の pib) -----------------------------------

# 受け取った起動条件を返し、指示があれば子を残して眠る代役
FAKE_PIB = """\
import json, os, subprocess, sys, time
log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "events")
argv = sys.argv[1:]
command = argv[-1]
seen = {"argv": argv, "cwd": os.getcwd()}
if sys.platform == "linux":
    seen["env"] = open("/proc/self/environ", "rb").read().decode()
    seen["fds"] = sorted(int(fd) for fd in os.listdir("/proc/self/fd"))
print('{"status":"ready"}', flush=True)
with open(log, "a") as stream:
    stream.write("start\\n")
if command == "late125":  # 125 で終わった後も、出力は少しの間開いたまま
    subprocess.Popen(["/bin/sleep", "4"])
    sys.exit(125)
if command == "stuck125":  # 125 の後、終了確認の期限を過ぎても出力が閉じない
    subprocess.Popen(["/bin/sleep", "9"], start_new_session=True)
    sys.exit(125)
if command == "hold":  # プロセス群の外へ出た子が、出力を握り続ける
    subprocess.Popen(["/bin/sleep", "9"], start_new_session=True)
    sys.exit(0)
if command in ("flood", "binary"):
    data = b"".join(b"line %d\\n" % n for n in range(40000)) if command == "flood" else b"\\xff" * 300000
    sys.stdout.buffer.write(data)
    sys.exit(0)
if command.startswith("hang "):
    subprocess.Popen(["/usr/bin/setsid", "/bin/sleep", command.split()[1]] if sys.platform == "linux"
                     else ["/bin/sleep", command.split()[1]],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(40)
time.sleep(0.2)
print(json.dumps(seen))
with open(log, "a") as stream:
    stream.write("end\\n")
"""


def fake_env(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "work").mkdir(exist_ok=True)
    fake = tmp_path / "fake_pib.py"
    fake.write_text(FAKE_PIB, encoding="utf-8")
    return {
        "PATH": "/usr/bin:/bin", "PIB_BRIDGE_WORKTREE": str(tmp_path / "work"), "PIB_BRIDGE_PIB": str(fake),
        "PIB_BRIDGE_PYTEST_ZIP": str(tmp_path / "pytest.zip"), "GH_TOKEN": "SECRET-GH",
    }


def test_launch_is_fixed_and_model_input_cannot_change_it(node, package, tmp_path):
    override = {"cwd": "/etc", "worktree": "/", "fixture": "/etc/passwd", "pib": "/tmp/evil"}
    out = bridge.run_steps(node, package, fake_env(tmp_path), [
        {"tool": "bash", "args": {"command": "echo '$(id)'; \"x\"", **override}},
    ])
    seen = json.loads(out["results"][0]["text"])
    head = [
        "--t3-strict", "--worktree", str(tmp_path / "work"), "--fixture", str(package / "executor.py"),
        "--fixture", str(tmp_path / "pytest.zip"), "--",
    ]
    assert seen["argv"][: len(head)] == head
    assert seen["argv"][len(head) :] == [
        "/bin/bash", "--noprofile", "--norc", "-c", 'exec 2>&1; exec /bin/bash --noprofile --norc -c "$1"',
        "bash", "echo '$(id)'; \"x\"",
    ]
    assert seen["cwd"] == "/"
    if LINUX:
        assert seen["env"] == "", "ホストの環境を渡した"
        assert set(seen["fds"]) <= {0, 1, 2, 3}, "余分なファイル記述子を渡した"  # 3 は一覧自体の fd
    assert out["tools"] and sorted(out["tools"]) == sorted(poc.TOOLS)
    assert out["blocked"] == {"bg_run": True, "codemode": True, "read": False}


def test_calls_are_serialized(node, package, tmp_path):
    step = {"tool": "bash", "args": {"command": "true"}}
    out = bridge.run_steps(node, package, fake_env(tmp_path), [{"parallel": [step, step, {"user": "true"}]}])
    assert all(result["ok"] for result in out["results"][0])
    assert (tmp_path / "events").read_text().split() == ["start", "end"] * 3


@pytest.mark.parametrize("step", [
    {"tool": "bash", "args": {"command": "hang 51.607"}, "abortMs": 2000},
    {"user": "hang 52.613", "abortMs": 2000},
    {"tool": "bash", "args": {"command": "hang 53.617", "timeout": 2}},
], ids=["tool の中断", "! の中断", "期限超過"])
def test_cancel_and_timeout_leave_no_descendants(node, package, tmp_path, step):
    seconds = (step.get("user") or step["args"]["command"]).split()[1]
    seen = []
    done = threading.Event()

    def watch():
        while not done.wait(0.05):
            seen.extend(bridge.processes_matching("/bin/sleep", seconds))

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        results = bridge.run_steps(node, package, fake_env(tmp_path), [step])["results"]
    finally:
        done.set()
        watcher.join()
    assert not results[0]["ok"]
    if LINUX:
        assert seen, "子を観測できなければ、消滅の確認にならない"
        assert bridge.processes_matching("/bin/sleep", seconds) == []
    assert (tmp_path / "events").read_text().split() == ["start"]


def test_exit_125_wins_over_a_concurrent_cancel(node, package, tmp_path):
    step = {"tool": "bash", "args": {"command": "late125"}, "abortMs": 2000}
    result = bridge.run_steps(node, package, fake_env(tmp_path), [step])["results"][0]
    assert not result["ok"] and "隔離エラー" in result["text"] and "125" in result["text"], result


def test_output_held_after_exit_blocks_further_runs_even_after_reload(node, package, tmp_path):
    step = {"tool": "bash", "args": {"command": "true"}}
    steps = [{"tool": "bash", "args": {"command": "hold"}}, step, {"reload": True}, step, {"user": "true"}]
    results = bridge.run_steps(node, package, fake_env(tmp_path), steps)["results"]
    assert [r["ok"] for r in results] == [False] * 4
    assert all("隔離エラー" in r["text"] and "終了を確認できない" in r["text"] for r in results), results
    assert (tmp_path / "events").read_text().split() == ["start"]


def test_reload_after_a_normal_session_keeps_working(node, package, tmp_path):
    step = {"tool": "bash", "args": {"command": "true"}}
    out = bridge.run_steps(node, package, fake_env(tmp_path), [step, {"reload": True}, step])
    assert [r["ok"] for r in out["results"]] == [True, True], out
    assert out["notices"] == []


def test_exit_125_is_kept_when_the_output_never_closes(node, package, tmp_path):
    step = {"tool": "bash", "args": {"command": "stuck125"}, "abortMs": 2000}
    result = bridge.run_steps(node, package, fake_env(tmp_path), [step])["results"][0]
    assert not result["ok"] and "隔離エラー" in result["text"] and "125" in result["text"], result


@pytest.mark.parametrize("case", [
    "pib が中", "中の pib への外のリンク", "中のリンクから外の pib", "拡張が中", "実行器が中へのリンク",
    "pi の設定が中", "pi の cwd が中", "pi の設定が中を通るリンク",
])
def test_host_side_code_inside_the_worktree_is_refused(node, package, tmp_path, case):
    env = fake_env(tmp_path)
    work, fake = tmp_path / "work", Path(env["PIB_BRIDGE_PIB"])
    if case == "pib が中":
        env["PIB_BRIDGE_PIB"] = str(shutil.copy(fake, work / "pib"))
    elif case == "中の pib への外のリンク":
        (tmp_path / "link").symlink_to(shutil.copy(fake, work / "pib"))
        env["PIB_BRIDGE_PIB"] = str(tmp_path / "link")
    elif case == "中のリンクから外の pib":
        (work / "pib").symlink_to(fake)
        env["PIB_BRIDGE_PIB"] = str(work / "pib")
    elif case == "拡張が中":
        package = bridge.copy_package(work)
    elif case == "実行器が中へのリンク":
        package = bridge.copy_package(tmp_path / "copy")
        (package / "executor.py").rename(work / "executor.py")
        (package / "executor.py").symlink_to(work / "executor.py")
    elif case == "pi の設定が中":
        (work / "agent").mkdir()
        env["PI_CODING_AGENT_DIR"] = str(work / "agent")
    elif case == "pi の cwd が中":
        env["PIB_HARNESS_CWD"] = str(work)
    else:  # 指定も解決先もツリー外だが、途中のリンクは隔離内から向け替えられる
        (tmp_path / "agent").mkdir()
        (work / "hop").symlink_to(tmp_path / "agent")
        (tmp_path / "alias").symlink_to(work / "hop")
        env["PI_CODING_AGENT_DIR"] = str(tmp_path / "alias")
    steps = [{"tool": "bash", "args": {"command": "true"}}, {"user": "true"}]
    results = bridge.run_steps(node, package, env, steps)["results"]
    assert [r["ok"] for r in results] == [False, False], results
    assert all("隔離エラー" in r["text"] for r in results), results
    assert not list(tmp_path.rglob("events")), "ホストで起動した"


@pytest.mark.parametrize("mode", ["tui", "print", "json"])
def test_only_rpc_launches_run_anything(node, package, tmp_path, mode):
    env = {**fake_env(tmp_path), "PIB_HARNESS_MODE": mode}
    steps = [{"tool": "bash", "args": {"command": "true"}}, {"user": "true"}, {"tool": "ls", "args": {}}]
    out = bridge.run_steps(node, package, env, steps)
    results, (notice,) = out["results"], out["notices"]
    assert [r["ok"] for r in results] == [False] * 3 and all("RPC" in r["text"] for r in results), results
    assert notice["type"] == "error" and "RPC" in notice["message"]
    assert not (tmp_path / "events").exists()


def test_session_shutdown_stops_the_running_call_and_rejects_the_queued_one(node, package, tmp_path):
    parallel = [{"tool": "bash", "args": {"command": "hang 55.621"}}, {"user": "true"}]
    out = bridge.run_steps(node, package, fake_env(tmp_path), [{"parallel": parallel, "shutdownMs": 2000}])
    first, second = out["results"][0]
    assert not first["ok"] and "セッションの終了" in first["text"], first
    assert not second["ok"] and "セッションを終了した" in second["text"], second
    assert (tmp_path / "events").read_text().split() == ["start"]
    if LINUX:
        assert bridge.processes_matching("/bin/sleep", "55.621") == []


@pytest.mark.parametrize("command", ["flood", "binary"])
def test_output_stays_below_the_limits_that_make_pi_write_a_host_file(node, package, tmp_path, command):
    steps = [{"user": command}, {"tool": "bash", "args": {"command": command}}]
    user, tool = bridge.run_steps(node, package, fake_env(tmp_path), steps)["results"]
    assert user["ok"] and user["chunks"] == 1, "まとめて渡さないと、pi が全体をファイルへ書く"
    for result in (user, tool):
        text = result["text"]
        assert len(text.encode()) <= 50 * 1024 and len(text.split("\n")) <= 2000, len(text.encode())
        assert "省いた" in text.split("\n", 1)[0]
        assert command != "flood" or "line 39999" in text


def test_a_profile_without_the_refusing_shell_runs_nothing(node, package, tmp_path):
    env = {**fake_env(tmp_path), "PIB_HARNESS_SHELL_PATH": "/bin/bash"}
    steps = [{"tool": "bash", "args": {"command": "true"}}, {"user": "true"}, {"tool": "ls", "args": {}}]
    results = bridge.run_steps(node, package, env, steps)["results"]
    assert [r["ok"] for r in results] == [False] * 3
    assert all("shellPath" in r["text"] for r in results), results
    assert not (tmp_path / "events").exists()


def test_a_persisted_session_runs_nothing(node, package, tmp_path):
    env = {**fake_env(tmp_path), "PIB_HARNESS_SESSION_FILE": str(tmp_path / "session.jsonl")}
    steps = [{"tool": "bash", "args": {"command": "true"}}, {"user": "true"}, {"tool": "ls", "args": {}}]
    out = bridge.run_steps(node, package, env, steps)
    results, (notice,) = out["results"], out["notices"]
    assert [r["ok"] for r in results] == [False] * 3 and all("--no-session" in r["text"] for r in results), results
    assert notice["type"] == "error" and "--no-session" in notice["message"]
    assert not (tmp_path / "events").exists()


def test_without_configuration_everything_fails_closed(node, package, tmp_path):
    marker = tmp_path / "ran"
    steps = [
        {"tool": "bash", "args": {"command": f"touch {marker}"}},
        {"user": f"touch {marker}"},
        {"tool": "write", "args": {"path": str(marker), "content": "x"}},
        {"tool": "read", "args": {"path": "/etc/hostname"}},
    ]
    for env in ({"PATH": "/usr/bin:/bin"}, {"PATH": "/usr/bin:/bin", "PIB_BRIDGE_WORKTREE": "relative"}):
        out = bridge.run_steps(node, package, env, steps)
        assert sorted(out["tools"]) == sorted(poc.TOOLS)
        assert [r["ok"] for r in out["results"]] == [False] * len(steps)
        assert all("隔離エラー" in r["text"] for r in out["results"])
        assert out["results"][1]["exitCode"] == 125
    assert not marker.exists()


# --- 実隔離 ------------------------------------------------------------------


def _namespaces_usable() -> bool:
    # pib と独立に調べる (pib の不具合を「使えない環境」と取り違えて、緩い方の分岐に落ちないように)
    bwrap = shutil.which("bwrap", path="/usr/bin:/bin:/usr/local/bin")
    if not LINUX or bwrap is None or os.geteuid() == 0:
        return False
    flags = ["--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/"]
    return subprocess.run([bwrap, *flags, "true"], capture_output=True, timeout=30, check=False).returncode == 0


def test_real_isolation_boundary_and_mdtally_cycle_or_fail_closed(node, package, tmp_path):
    base = tmp_path.resolve()
    main = bridge.init_repo(base / "main", poc.MDTALLY)
    home = base / "home"
    env = {
        "PATH": "/usr/bin:/bin", "HOME": str(home), "PIB_BRIDGE_PIB": str(bridge.PIB),
        "ANTHROPIC_API_KEY": "SECRET-ENV-API-KEY", "GH_TOKEN": "SECRET-ENV-GH-TOKEN", "MCP_TOKEN": "SECRET-ENV-MCP-TOKEN",
    }
    if not _namespaces_usable():
        work = bridge.add_worktree(main, base / "work")
        marker = base / "host-marker"
        steps = [
            {"tool": "bash", "args": {"command": f"touch ran {marker}"}},
            {"user": f"touch ran {marker}"},
            *[{"tool": name, "args": {"path": "Makefile", "pattern": "x", "content": "x"}}
              for name in ("read", "write", "edit", "grep", "find", "ls")],
        ]
        before = (work / "Makefile").read_text(encoding="utf-8")
        results = bridge.run_steps(node, package, {**env, "PIB_BRIDGE_WORKTREE": str(work)}, steps)["results"]
        assert [r["ok"] for r in results] == [False] * len(steps), results
        assert all("隔離エラー" in r["text"] for r in results), results
        assert not marker.exists() and not (work / "ran").exists()
        assert (work / "Makefile").read_text(encoding="utf-8") == before
        return
    work = bridge.add_worktree(main, base / "work")
    seen = ("Ran 3 tests", "FAILED (failures=1)", "Ran 4 tests")
    positive = poc.positive(node, package, env, work, UNITTEST, seen)
    assert positive["passed"], positive
    negative = poc.negative(node, package, env, base, main, home)
    assert negative["passed"], negative
    # 取り残しの検査が、隔離内のプロセスをホストから観測できていること (正の対照)
    observed = []
    step = {"tool": "bash", "args": {"command": "sleep 54.619"}, "abortMs": 3000}
    runner = threading.Thread(
        target=bridge.run_steps,
        args=(node, package, {**env, "PIB_BRIDGE_WORKTREE": str(work)}, [step]),
    )
    runner.start()
    while runner.is_alive() and not observed:
        observed = bridge.processes_matching("sleep", "54.619")
        time.sleep(0.05)
    runner.join()
    assert observed
    assert bridge.processes_matching("sleep", "54.619") == []


# --- 隔離内のファイル操作ヘルパー --------------------------------------------


@pytest.fixture
def executor(tmp_path):
    module = _load_executor()
    root = (tmp_path / "work").resolve()
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "a.py").write_text("one\ntwo\ntwo\n", encoding="utf-8")
    (root / "b.txt").write_text("alpha\n", encoding="utf-8")
    (root / ".git").write_text("", encoding="utf-8")
    (tmp_path / "secret").write_text("SECRET\n", encoding="utf-8")
    (root / "out").symlink_to(tmp_path / "secret")
    module.ROOT = str(root)

    def call(op, **args):
        return module.handle(json.dumps({"op": op, "args": args}).encode())

    call.root, call.module = root, module
    return call


@pytest.mark.parametrize("path", ["out", "../secret", "/etc/passwd", "sub/../../secret", ""])
def test_executor_rejects_paths_outside_the_worktree(executor, path):
    for op, args in (
        ("read", {}), ("write", {"content": "x"}), ("edit", {"edits": [{"oldText": "S", "newText": "x"}]}),
        ("grep", {"pattern": "."}), ("find", {"pattern": "*"}), ("ls", {}),
    ):
        reply = executor(op, path=path, **args)
        # grep・find・ls の path 省略時 (空) は、作業ツリーそのもの
        if path == "" and op in ("grep", "find", "ls"):
            assert reply["ok"] and "SECRET" not in reply["text"]
        else:
            assert not reply["ok"] and "SECRET" not in reply["error"], (op, reply)
    assert (executor.root.parent / "secret").read_text() == "SECRET\n"


def test_executor_file_operations(executor):
    assert executor("read", path="sub/a.py", offset=2, limit=1)["text"] == "two\n[残り 1 行。offset=3 で続きを読む]"
    assert executor("grep", pattern="two")["text"] == "sub/a.py:2: two\nsub/a.py:3: two"
    assert executor("grep", pattern="SECRET")["text"] == "一致なし"
    assert executor("grep", pattern="ALPHA", ignoreCase=True, glob="*.txt")["text"] == "b.txt:1: alpha"
    assert executor("find", pattern="*.py")["text"] == "sub/a.py"
    assert executor("find", pattern="**/*.py")["text"] == "sub/a.py"
    assert executor("ls")["text"] == ".git\nb.txt\nout\nsub/"
    assert executor("write", path="new/c.txt", content="日本語\n")["ok"]
    assert (executor.root / "new" / "c.txt").read_text(encoding="utf-8") == "日本語\n"
    (executor.root / "bin").write_bytes(b"\xff\x00")
    assert not executor("read", path="bin")["ok"]
    os.mkfifo(executor.root / "fifo")
    for op, args in (("read", {}), ("write", {"content": "x"})):
        assert not executor(op, path="fifo", **args)["ok"]
    assert executor.module.handle(b"{")["ok"] is False
    assert executor("exec", command="id")["ok"] is False


@pytest.mark.parametrize("edits", [
    [{"oldText": "two", "newText": "x"}],  # 一意でない
    [{"oldText": "three", "newText": "x"}],  # 無い
    [{"oldText": "Two", "newText": "x"}],  # 完全一致でない
    [{"oldText": "", "newText": "x"}],
    [{"oldText": "one\ntwo", "newText": "x"}, {"oldText": "two\ntwo", "newText": "y"}],  # 重なる
    [{"oldText": "one", "newText": "x"}, {"oldText": "missing", "newText": "y"}],  # 一部だけ適用しない
])
def test_executor_edit_requires_unique_exact_non_overlapping_matches(executor, edits):
    assert not executor("edit", path="sub/a.py", edits=edits)["ok"]
    assert (executor.root / "sub" / "a.py").read_text(encoding="utf-8") == "one\ntwo\ntwo\n"


def test_executor_output_and_scan_are_bounded(executor):
    module = executor.module
    (executor.root / "long").write_text("x" * 100 + "\n" + "y\n" * 40000, encoding="utf-8")
    for reply in (executor("read", path="long"), executor("grep", pattern="y", limit=100000)):
        assert reply["ok"] and len(reply["text"].encode()) <= module.MAX_OUTPUT + 200
    assert len(executor("grep", pattern="y", path="long", limit=1)["text"].splitlines()) == 2
    module.MAX_SCAN = 2
    assert "探索の上限" in executor("find", pattern="*")["text"]


def test_executor_scan_limits_apply_while_reading_the_directory(executor, monkeypatch):
    module = executor.module
    for number in range(50):
        (executor.root / "sub" / f"f{number:02}").write_text("x", encoding="utf-8")
    consumed = []
    real = os.scandir

    class Counting:
        def __init__(self, path):
            self.entries = real(path)

        def __enter__(self):
            return (consumed.append(entry.name) or entry for entry in self.entries)

        def __exit__(self, *_):
            self.entries.close()

    monkeypatch.setattr(module.os, "scandir", Counting)
    assert "打ち切った" in executor("ls", path="sub", limit=3)["text"]
    assert len(consumed) == 4  # 上限 + 残りの有無を知る 1 件
    consumed.clear()
    module.MAX_SCAN = 5
    assert "探索の上限" in executor("find", pattern="*", path="sub")["text"]
    assert len(consumed) == 6


def test_pytest_zip_refuses_a_wheel_with_another_hash(tmp_path):
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for name, version, _ in build_pytest_zip.PINNED:
        (wheels / build_pytest_zip.wheel_name(name, version)).write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="SHA-256"):
        build_pytest_zip.build(wheels, tmp_path / "pytest.zip")
    assert not (tmp_path / "pytest.zip").exists()
