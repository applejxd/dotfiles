"""pib-bridge (サンドボックス Step 0 PoC) の契約試験。

- ready 行の照合: 分割位置 × 終了コード × 終了理由の全探索と、実装を壊すと落ちること (変異)。
- 起動の固定・直列化・中断時の子孫の消滅・設定なしの fail-closed: 代役の pib で、実際の拡張を node で動かす。
- 隔離内のファイル操作ヘルパー: 純粋な部分を直接呼ぶ。
- 起動ラッパー pi-sandboxed: argv の許可表と provider 名の有界全探索と変異、配備先を差し替えた起動での
  argv・環境変数・予約ファイル・拒否 (exit 2)。実物の pi での確認は scripts/pib_poc/poc.py --launcher。
- 予約した 1 ファイルの永続セッション: 判定と状態遷移の有界全探索と変異、拡張の配線。
- 実隔離: bwrap の名前空間を作れる機だけで、否定試験と肯定試験を通す。作れない環境 (CI) では skip せず、
  すべての入口が隔離エラーで止まることを確かめる (実隔離は未検査になる。実機の確認は scripts/pib_poc/poc.py)。

see docs/adr/0031-evaluate-existing-extensions-first.md の「例外として残す自作の一覧」
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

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
if command.startswith("replace "):  # 実行中に、指定のファイルを別の実体へ置き換える
    path = command.split(" ", 1)[1]
    os.rename(path, path + ".old")
    open(path, "w").close()
    os.chmod(path, 0o600)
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


# --- 起動ラッパー pi-sandboxed: argv の許可表 --------------------------------

TRUSTED = "/h/.t3/caches/pi-t3-mcp-extension.ts"
OTHER = "/w/pi-t3-mcp-extension.ts"
ARGV_TOKENS = (
    "--version", "auth", "check", "--provider", "github-copilot", "--json", "--no-refresh", "--mode", "rpc",
    "--no-session", "--offline", "--no-approve", "--approve", "--no-extensions", "--no-tools", "--extension", "-e",
    TRUSTED, OTHER, "--session", "--session-dir", "--fork", "update", "--no-session=1",
)
# 期待は仕様 (許可する並びの列挙) から書く。実装の定数は使わない
ALLOWED = {
    ("--version",): "version",
    ("auth", "check", "--provider", "github-copilot", "--json", "--no-refresh"): "auth",  # provider は下の規則
    ("--mode", "rpc", "--no-session", "--offline"): "probe",
    ("--mode", "rpc", "--no-session", "--no-approve", "--offline"): "probe",
    ("--mode", "rpc", "--no-session", "--offline", "--no-extensions", "--no-tools"): "probe",
    ("--mode", "rpc", "--extension", TRUSTED): "rpc",
    ("--mode", "rpc", "--approve", "--extension", TRUSTED): "rpc",
    ("--mode", "rpc", "--no-approve", "--extension", TRUSTED): "rpc",
}


def _one_edit(args: tuple[str, ...]):
    """1 か所の挿入・削除・置換・隣の入れ替え。重複・並べ替え・値の欠落・未知の指定を含む。"""
    for i in range(len(args) + 1):
        for token in ARGV_TOKENS:
            yield (*args[:i], token, *args[i:])
    for i in range(len(args)):
        yield args[:i] + args[i + 1 :]
        for token in ARGV_TOKENS:
            yield (*args[:i], token, *args[i + 1 :])
    for i in range(len(args) - 1):
        yield (*args[:i], args[i + 1], args[i], *args[i + 2 :])


def argv_space():
    """長さ 3 以下の全列挙と、許可した並びから 2 か所以内を変えた列。"""
    for length in range(4):
        yield from itertools.product(ARGV_TOKENS, repeat=length)
    seen = set(ALLOWED)
    for seed in ALLOWED:
        for first in _one_edit(seed):
            if first in seen:
                continue
            seen.add(first)
            yield first
            yield from _one_edit(first)


AUTH_HEAD = ("auth", "check", "--provider")
AUTH_TAIL = ("--json", "--no-refresh")


def _safe_provider(name: str) -> bool:
    alphabet = set("abcdefghijklmnopqrstuvwxyz0123456789._-")
    return 0 < len(name) <= 64 and set(name) <= alphabet and name[0] not in "._-"


def argv_violation(module) -> tuple | None:
    """許可表と食い違う最初の入力。無ければ None。"""
    for args in argv_space():
        for announced in (TRUSTED, OTHER, None) if TRUSTED in args or OTHER in args else (TRUSTED,):
            want = ALLOWED.get(args)
            # auth は、provider が安全な名前なら何でもよい (語彙の "auth" や "rpc" も名前として安全)
            if len(args) == 6 and args[:3] == AUTH_HEAD and args[4:] == AUTH_TAIL:
                want = "auth" if _safe_provider(args[3]) else None
            if want == "rpc" and announced != TRUSTED:
                want = None
            try:
                got = module.classify(list(args), announced, TRUSTED)[0]
            except module.Refused:
                got = None
            if got != want:
                return args, announced, got, want
    return None


def provider_violation(module) -> str | None:
    alphabet = ("a", "z", "0", ".", "_", "-", "A", "/", " ", "\n", "\0", "é", "=", ";")
    names = ["".join(chars) for length in range(4) for chars in itertools.product(alphabet, repeat=length)]
    names += ["a" * 64, "a" * 65, "github-copilot", "openai-codex", "--offline"]
    for name in names:
        safe = _safe_provider(name)
        try:
            kind = module.classify(["auth", "check", "--provider", name, "--json", "--no-refresh"], None, TRUSTED)[0]
        except module.Refused:
            kind = None
        if (kind == "auth") != safe:
            return name
    return None


def test_launcher_argv_table_exhaustive():
    module = bridge.load_launcher()
    assert argv_violation(module) is None
    assert provider_violation(module) is None


ARGV_MUTANTS = {
    "probe を先頭一致にする": ("if args in PROBES:", "if any(args[: len(p)] == p for p in PROBES):"),
    "version を部分一致にする": ('if args == ("--version",):', 'if "--version" in args:'),
    "auth の末尾を順不同にする": ('args[4:] == ("--json", "--no-refresh")', 'sorted(args[4:]) == ["--json", "--no-refresh"]'),
    "auth の余分な引数を許す": ('args[4:] == ("--json", "--no-refresh")', 'args[4:6] == ("--json", "--no-refresh")'),
    "provider を先頭一致にする": ("PROVIDER.fullmatch(args[3])", "PROVIDER.match(args[3])"),
    "provider にパス文字を許す": ('r"[a-z0-9][a-z0-9._-]{0,63}"', 'r"[a-z0-9][a-z0-9._/-]{0,63}"'),
    "provider に先頭の - を許す": ('r"[a-z0-9][a-z0-9._-]{0,63}"', 'r"[a-z0-9._-]{1,64}"'),
    "拡張のパスを照合しない": ("if args[-1] != trusted or announced != trusted:", "if False:"),
    "T3 の知らせを照合しない": ("if args[-1] != trusted or announced != trusted:", "if args[-1] != trusted:"),
    "RPC の前置きを照合しない": ("args[:-2] in RPC_HEADS and ", "args[:2] == ('--mode', 'rpc') and "),
}


@pytest.mark.parametrize("name", ARGV_MUTANTS)
def test_launcher_argv_check_detects_mutations(tmp_path, name):
    old, new = ARGV_MUTANTS[name]
    text = bridge.LAUNCHER.read_text(encoding="utf-8")
    assert text.count(old) == 1, "変異の対象が実装に無い"
    mutant = tmp_path / "mutant"
    mutant.write_text(text.replace(old, new), encoding="utf-8")
    module = bridge.load_launcher(mutant, "pi_sandboxed_mutant")
    assert argv_violation(module) or provider_violation(module), name


# --- 起動ラッパー pi-sandboxed: 起動の組み立て (配備先を差し替える) --------------

# node の代役。受け取った argv・環境・cwd を書き出す
FAKE_NODE = """\
#!/bin/sh
printf '%s\\n' "$@" > '{out}/argv'
/usr/bin/env > '{out}/env'
/bin/pwd -P > '{out}/cwd'
"""


class Deployment:
    """使い捨ての配備先と作業ツリー。"""

    def __init__(self, base: Path) -> None:
        self.base = base.resolve()
        self.module = bridge.load_launcher()
        self.state = self.base / "state"
        self.install = self.base / "install"
        self.release = self.install / "releases" / "9.9.9"
        self.cli = self.release / "node_modules" / "pkg" / "cli.js"
        self.cli.parent.mkdir(parents=True)
        self.cli.write_text("// pi\n", encoding="utf-8")
        (self.release / "node_modules" / ".bin").mkdir()
        (self.release / "node_modules" / ".bin" / "pi").symlink_to("../pkg/cli.js")
        (self.install / "current-version").write_text("9.9.9\n", encoding="utf-8")
        self.out = self.base / "out"
        self.out.mkdir()
        self.node = self.base / "bin" / "node"
        self.node.parent.mkdir()
        self.node.write_text(FAKE_NODE.format(out=self.out), encoding="utf-8")
        self.node.chmod(0o755)
        self.extension = self.base / "t3" / "caches" / "pi-t3-mcp-extension.ts"
        self.extension.parent.mkdir(parents=True)
        self.extension.write_text("// t3\n", encoding="utf-8")
        self.worktrees = self.base / "worktrees"
        self.work = self.worktrees / "repo" / "job"
        self.work.mkdir(parents=True)
        (self.work / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
        self.config = {
            "state": str(self.state), "install": str(self.install), "nodes": [str(self.node)],
            "pib": str(bridge.PIB), "bridge": str(bridge.PACKAGE / "src" / "pib-bridge.ts"),
            "mcp_extension": str(self.extension), "worktrees": str(self.worktrees),
        }
        self.environ = {
            "T3_PI_MCP_EXTENSION_PATH": str(self.extension), "T3_MCP_URL": "http://x", "T3_MCP_BEARER_TOKEN": "SECRET",
            "NODE_OPTIONS": "--require=x", "NODE_PATH": "/x", "BASH_ENV": "/x", "PIB_ORIG_PATH": "/x",
            "PIB_BRIDGE_PYTEST_ZIP": "/x", "PI_CODING_AGENT_DIR": "/x", "PI_OFFLINE": "0", "GH_TOKEN": "SECRET",
            "HOME": "/x", "PATH": "/x:.", "TMPDIR": "/x", "PWD": "/x",
        }

    @property
    def rpc(self) -> list[str]:
        return ["--mode", "rpc", "--extension", str(self.extension)]

    def plan(self, argv: list[str]):
        return self.module.plan(argv, self.environ, self.module.Config(**self.config))

    def run(self, argv: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*bridge.launcher_argv(sys.executable, self.config), *argv], cwd=cwd or self.work,
            env={"PATH": "/usr/bin:/bin", **{k: v for k, v in self.environ.items() if k.startswith("T3_")}},
            capture_output=True, encoding="utf-8", timeout=60, check=False,
        )


@pytest.fixture
def deployment(tmp_path) -> Deployment:
    return Deployment(tmp_path)


PI_COMMON = [
    "--mode", "rpc", "--no-approve", "--no-extensions", "--no-mcp", "--no-skills", "--no-prompt-templates",
    "--no-context-files", "--no-themes",
]
BASE_ENV = {"HOME", "PI_CODING_AGENT_DIR", "TMPDIR", "JITI_FS_CACHE", "PATH"}


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_launcher_builds_the_rpc_launch_from_scratch(deployment, monkeypatch):
    work = deployment.work
    (work / ".pi").mkdir()
    (work / ".pi" / "settings.json").write_text('{"shellPath": "/bin/bash"}', encoding="utf-8")
    monkeypatch.chdir(work)
    launch = deployment.plan(["--mode", "rpc", "--approve", "--extension", str(deployment.extension)])
    state = deployment.state
    session = Path(launch.env["PIB_BRIDGE_SESSION_FILE"])
    assert list(launch.argv) == [
        str(deployment.node), str(deployment.cli), *PI_COMMON, "--no-builtin-tools", "--exclude-tools", "mcp__*",
        "--extension", str(bridge.PACKAGE / "src" / "pib-bridge.ts"), "--session", str(session),
    ]
    assert set(launch.env) == BASE_ENV | {"PIB_BRIDGE_WORKTREE", "PIB_BRIDGE_PIB", "PIB_BRIDGE_SESSION_FILE"}
    assert launch.env["HOME"] == str(state / "home") and launch.env["PI_CODING_AGENT_DIR"] == str(state / "agent")
    assert launch.env["PATH"] == "/usr/bin:/bin" and launch.env["JITI_FS_CACHE"] == "0"
    assert launch.env["PIB_BRIDGE_WORKTREE"] == str(work) and launch.env["PIB_BRIDGE_PIB"] == str(bridge.PIB)
    assert "SECRET" not in json.dumps(launch.env)
    assert session.parent == state / "sessions" and session.read_bytes() == b""
    assert session.stat().st_nlink == 1 and _mode(session) == 0o600
    cwd, tmp = Path(launch.cwd), Path(launch.env["TMPDIR"])
    for directory in (cwd, tmp):
        assert state in directory.parents and not list(directory.iterdir()) and _mode(directory) == 0o700
    for directory in (state, state / "agent", state / "home", state / "sessions"):
        assert _mode(directory) == 0o700, directory
    assert json.loads((state / "agent" / "settings.json").read_text()) == {"shellPath": "/usr/bin/false"}
    again = deployment.plan(deployment.rpc)
    assert again.env["PIB_BRIDGE_SESSION_FILE"] != str(session) and again.cwd != launch.cwd
    assert again.env["TMPDIR"] != launch.env["TMPDIR"]
    assert (work / ".pi" / "settings.json").read_text(encoding="utf-8") == '{"shellPath": "/bin/bash"}'
    assert sorted(p.name for p in work.rglob("*")) == [".git", ".pi", "settings.json"]
    with pytest.raises(FileExistsError):  # 予約は排他で、既存の会話を使い回さない
        deployment.module.reserve_session(str(session.parent), str(state), session.name)


@pytest.mark.parametrize("argv", [
    ["--version"],
    ["auth", "check", "--provider", "github-copilot", "--json", "--no-refresh"],
    ["--mode", "rpc", "--no-session", "--offline"],
    ["--mode", "rpc", "--no-session", "--no-approve", "--offline"],
    ["--mode", "rpc", "--no-session", "--offline", "--no-extensions", "--no-tools"],
], ids=["version", "auth", "probe", "probe-no-approve", "probe-no-tools"])
def test_launcher_short_lived_launches_reserve_nothing(deployment, argv):
    launch = deployment.plan(argv)
    probe = argv[0] == "--mode"
    want = [*PI_COMMON, "--offline", "--no-session", "--no-tools"] if probe else argv
    assert list(launch.argv) == [str(deployment.node), str(deployment.cli), *want]
    assert set(launch.env) == BASE_ENV and "SECRET" not in json.dumps(launch.env)
    again = deployment.plan(argv)
    runs = deployment.state / "runs"
    for one in (launch, again):  # 短命な起動も、起動ごとの空で非共有の cwd/tmp
        for directory in (Path(one.cwd), Path(one.env["TMPDIR"])):
            assert runs in directory.parents and not list(directory.iterdir()) and _mode(directory) == 0o700
    assert again.cwd != launch.cwd and again.env["TMPDIR"] != launch.env["TMPDIR"]
    assert not (deployment.state / "sessions").exists()


ME, OTHER_UID = 1000, 1001  # 判定の中の os.getuid() は、試験の間だけ ME にする (Windows にも収集できるように)
# (所有者, モード, 自分だけの主グループか, ACL があるか, 他の利用者が置き換えられるか)。仕様から書く
ANCESTORS = [
    (ME, 0o700, False, True, False), (ME, 0o755, False, False, False), (0, 0o755, False, False, False),
    (ME, 0o775, True, False, False),  # umask 002 の既定
    (ME, 0o775, False, False, True), (ME, 0o775, True, True, True), (0, 0o775, True, False, True),
    (ME, 0o777, True, False, True), (ME, 0o757, True, False, True), (0, 0o1777, False, False, False),
    (OTHER_UID, 0o755, True, False, True), (OTHER_UID, 0o1777, True, False, True),
    # sticky の例外は root だけ。利用者のものは、sticky が無いときと同じに扱う
    (ME, 0o1777, True, False, True), (ME, 0o1775, False, False, True), (ME, 0o1775, True, False, False),
]


def ancestor_violation(module, monkeypatch) -> tuple | None:
    monkeypatch.setattr(module.os, "getuid", lambda: ME, raising=False)
    for owner, mode, private, acl, want in ANCESTORS:
        module.private_group, module.has_acl = lambda _gid, p=private: p, lambda _fd, a=acl: a
        info = os.stat_result((stat.S_IFDIR | mode, 0, 0, 0, owner, 12345, 0, 0, 0, 0))
        if module.replaceable(info, -1) != want:
            return owner, oct(mode), private, acl, want
    return None


def test_launcher_accepts_a_group_writable_parent_only_for_a_private_group(monkeypatch):
    assert ancestor_violation(bridge.load_launcher(), monkeypatch) is None


ANCESTOR_MUTANTS = {
    "どのグループの書き込みも認める": ("private_group(info.st_gid) and", "True and"),
    "ACL を見ない": ("and not has_acl(fd))", ")"),
    "持ち主を問わない": ("info.st_uid == os.getuid() and private_group", "private_group"),
    "その他の書き込みを認める": ("if info.st_mode & stat.S_IWOTH:", "if False:"),
    "利用者の sticky も認める": ("stat.S_ISVTX and info.st_uid == 0:", "stat.S_ISVTX:"),
    "他の利用者の持ち物を認める": ("if info.st_uid not in (0, os.getuid()):", "if False:"),
}


@pytest.mark.parametrize("name", ANCESTOR_MUTANTS)
def test_launcher_ancestor_check_detects_mutations(tmp_path, monkeypatch, name):
    old, new = ANCESTOR_MUTANTS[name]
    text = bridge.LAUNCHER.read_text(encoding="utf-8")
    assert text.count(old) == 1, "変異の対象が実装に無い"
    (tmp_path / "mutant").write_text(text.replace(old, new), encoding="utf-8")
    assert ancestor_violation(bridge.load_launcher(tmp_path / "mutant", "pi_sandboxed_mutant"), monkeypatch), name


@pytest.mark.parametrize(("case", "private"), [
    ("only me", True), ("another member", False), ("another user's primary group", False),
    ("not my primary group", False), ("shared group name", False), ("second record with members", False),
    ("second record with another name", False), ("unrelated record with members", True),
])
def test_launcher_private_group_means_nobody_else_can_use_it(monkeypatch, case, private):
    module = bridge.load_launcher()
    me = SimpleNamespace(pw_name="me", pw_uid=os.getuid(), pw_gid=100 if case == "not my primary group" else 1000)
    others = [SimpleNamespace(pw_name="you", pw_uid=os.getuid() + 1, pw_gid=1000)]
    group = SimpleNamespace(
        gr_name="users" if case == "shared group name" else "me", gr_gid=1000,
        gr_mem=["me", "you"] if case == "another member" else [],
    )
    extra = {  # 引き当てには出ず、列挙にだけ出る登録。主グループが別の利用者は、ここでしか分からない
        "second record with members": SimpleNamespace(gr_name="me", gr_gid=1000, gr_mem=["you"]),
        "second record with another name": SimpleNamespace(gr_name="shared", gr_gid=1000, gr_mem=[]),
        "unrelated record with members": SimpleNamespace(gr_name="shared", gr_gid=2000, gr_mem=["you"]),
    }.get(case)
    monkeypatch.setattr(module.pwd, "getpwuid", lambda _uid: me)
    monkeypatch.setattr(module.pwd, "getpwall", lambda: [me, *(others if case.startswith("another user") else [])])
    monkeypatch.setattr(module.grp, "getgrgid", lambda _gid: group)
    monkeypatch.setattr(module.grp, "getgrall", lambda: [group, *([extra] if extra else [])])
    assert module.private_group(1000) is private


@pytest.mark.parametrize("private", [True, False])
def test_launcher_starts_below_a_0775_parent_only_for_a_private_group(deployment, monkeypatch, private):
    parent = deployment.base / "shared"
    parent.mkdir()
    parent.chmod(0o775)
    deployment.config["state"] = str(parent / "state")
    monkeypatch.setattr(deployment.module, "private_group", lambda _gid: private)
    if not private:
        with pytest.raises(deployment.module.Refused, match="置き換えられる"):
            deployment.plan(["--version"])
        return
    deployment.plan(["--version"])
    assert _mode(parent / "state") == 0o700


def test_launcher_refuses_a_parent_with_an_acl(deployment, monkeypatch):
    if not LINUX:
        assert not deployment.module.has_acl(-1)
        return
    parent = deployment.base / "acl"
    parent.mkdir()
    # 名前付きの利用者 (65534) に書き込みを与える ACL。権限ビットは 0775 に見える
    entries = ((1, 7, 0xFFFFFFFF), (2, 7, 65534), (4, 7, 0xFFFFFFFF), (0x10, 7, 0xFFFFFFFF), (0x20, 5, 0xFFFFFFFF))
    acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)
    os.setxattr(parent, "system.posix_acl_access", acl)
    assert _mode(parent) == 0o775
    monkeypatch.setattr(deployment.module, "private_group", lambda _gid: True)
    deployment.config["state"] = str(parent / "state")
    with pytest.raises(deployment.module.Refused, match="置き換えられる"):
        deployment.plan(["--version"])


def test_launcher_refuses_a_reservation_that_is_not_0600(deployment):
    sessions = deployment.state / "sessions"
    for directory in (deployment.state, sessions):
        directory.mkdir()
        directory.chmod(0o700)
    previous = os.umask(0o200)  # 作ったファイルが 0400 になる
    try:
        with pytest.raises(deployment.module.Refused, match="0600"):
            deployment.module.reserve_session(str(sessions), str(deployment.state), "a.jsonl")
    finally:
        os.umask(previous)


def test_launcher_refuses_to_run_from_inside_the_worktrees(deployment):
    deployment.config["worktrees"] = str(ROOT)  # このラッパー自身が、置き場の中にある形
    with pytest.raises(deployment.module.Refused, match="置き場の中"):
        deployment.plan(["--version"])


def test_launcher_execs_the_managed_node_and_ignores_the_caller_environment(deployment):
    result = deployment.run(deployment.rpc)
    assert result.returncode == 0, result.stderr
    argv = (deployment.out / "argv").read_text().splitlines()
    assert argv[0] == str(deployment.cli) and argv[-2] == "--session"
    env = dict(line.split("=", 1) for line in (deployment.out / "env").read_text().splitlines())
    passed = set(env) - {"PWD", "SHLVL", "_", "OLDPWD"}  # /bin/sh が足すもの
    assert passed == BASE_ENV | {"PIB_BRIDGE_WORKTREE", "PIB_BRIDGE_PIB", "PIB_BRIDGE_SESSION_FILE"}
    assert env["PIB_BRIDGE_WORKTREE"] == str(deployment.work)
    assert (deployment.out / "cwd").read_text().startswith(str(deployment.state / "runs"))


def _rewrite(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _break(case: str, d: Deployment) -> tuple[list[str], Path | None]:
    """配備先か入力を 1 つだけ壊し、(argv, cwd) を返す。"""
    argv, cwd = d.rpc, None
    agent = d.state / "agent"
    extension = str(d.extension)
    if case in ("session", "session-dir", "fork"):
        argv = [*argv, f"--{case}", str(d.base / "x")]
    elif case == "update":
        argv = ["update"]
    elif case == "duplicate":
        argv = [*argv, "--extension", extension]
    elif case == "reorder":
        argv = ["--extension", extension, "--mode", "rpc"]
    elif case == "other extension":
        argv = ["--mode", "rpc", "--extension", str(bridge.PACKAGE / "src" / "pib-bridge.ts")]
    elif case == "unannounced extension":
        del d.environ["T3_PI_MCP_EXTENSION_PATH"]
    elif case == "missing extension":
        d.extension.unlink()
    elif case == "linked extension":
        target = d.base / "elsewhere.ts"
        d.extension.rename(target)
        d.extension.symlink_to(target)
    elif case == "bad provider":
        argv = ["auth", "check", "--provider", "../x", "--json", "--no-refresh"]
    elif case == "no git":
        (d.work / ".git").unlink()
    elif case == "git directory":
        (d.work / ".git").unlink()
        (d.work / ".git").mkdir()
    elif case == "linked git":
        (d.work / ".git").rename(d.base / "pointer")
        (d.work / ".git").symlink_to(d.base / "pointer")
    elif case == "hardlinked git":
        os.link(d.work / ".git", d.base / "pointer")
    elif case == "state inside worktree":
        d.config["state"] = str(d.work / "state")
    elif case == "worktree inside state":
        cwd = d.state / "work"
        _rewrite(cwd / ".git", "gitdir: x\n")
        for directory in (d.state, cwd):
            directory.chmod(0o700)
    elif case in ("outside worktrees", "worktrees root", "project directory", "nested directory"):
        cwd = {
            "outside worktrees": d.base / "elsewhere" / "repo" / "job", "worktrees root": d.worktrees,
            "project directory": d.work.parent, "nested directory": d.work / "nested",
        }[case]
        _rewrite(cwd / ".git", "gitdir: x\n")
    elif case == "link out of worktrees":  # getcwd はリンクを解くので、置き場の外になる
        _rewrite(d.base / "real" / ".git", "gitdir: x\n")
        cwd = d.worktrees / "repo" / "link"
        cwd.symlink_to(d.base / "real")
    elif case == "node inside worktrees":
        shutil.copy2(d.node, d.work / "node")
        d.config["nodes"] = [str(d.work / "node")]
    elif case == "pi inside worktrees":
        d.config["install"] = str(d.install.rename(d.worktrees / "repo" / "install"))
    elif case == "pib inside worktrees":
        shutil.copy2(bridge.PIB, d.work / "pib")
        d.config["pib"] = str(d.work / "pib")
    elif case == "bridge inside worktrees":
        shutil.copytree(bridge.PACKAGE, d.work / "package", ignore=shutil.ignore_patterns("__pycache__"))
        d.config["bridge"] = str(d.work / "package" / "src" / "pib-bridge.ts")
    elif case == "linked state":
        (d.base / "real-state").mkdir(mode=0o700)
        d.state.symlink_to(d.base / "real-state")
    elif case == "open state":
        d.state.mkdir()
        d.state.chmod(0o755)
    elif case in ("open sessions", "linked sessions"):
        d.state.mkdir(mode=0o700)
        if case == "open sessions":
            (d.state / "sessions").mkdir()
            (d.state / "sessions").chmod(0o755)
        else:
            (d.base / "sessions").mkdir(mode=0o700)
            (d.state / "sessions").symlink_to(d.base / "sessions")
    elif case.endswith("settings"):
        d.state.mkdir(mode=0o700)
        agent.mkdir(mode=0o700)
        settings = agent / "settings.json"
        good = '{"shellPath": "/usr/bin/false"}'
        if case == "shell settings":
            settings.write_text('{"shellPath": "/bin/bash"}', encoding="utf-8")
        elif case == "broken settings":
            settings.write_text("{", encoding="utf-8")
        elif case == "list settings":
            settings.write_text("[]", encoding="utf-8")
        elif case in ("readable settings", "unwritable settings"):
            settings.write_text(good, encoding="utf-8")
            settings.chmod(0o644 if case == "readable settings" else 0o400)
        else:
            (d.base / "settings.json").write_text(good, encoding="utf-8")
            if case == "linked settings":
                settings.symlink_to(d.base / "settings.json")
            else:
                os.link(d.base / "settings.json", settings)
    elif case == "bad version":
        (d.install / "current-version").write_text("../9.9.9\n", encoding="utf-8")
    elif case == "release linked into worktree":
        d.release.rename(d.work / "release")
        d.release.symlink_to(d.work / "release")
    elif case.startswith("linked package "):
        package = d.base / "package"
        shutil.copytree(bridge.PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__"))
        file = package / case.removeprefix("linked package ")
        file.rename(d.work / file.name)
        file.symlink_to(d.work / file.name)
        d.config["bridge"] = str(package / "src" / "pib-bridge.ts")
    elif case == "replaceable parent":
        (d.base / "open").mkdir()
        (d.base / "open").chmod(0o777)
        d.config["state"] = str(d.base / "open" / "state")
    elif case == "sticky state":
        d.state.mkdir()
        d.state.chmod(0o1700)
    elif case == "cli outside release":
        (d.release / "node_modules" / ".bin" / "pi").unlink()
        (d.release / "node_modules" / ".bin" / "pi").symlink_to(d.extension)
    elif case == "no node":
        d.config["nodes"] = [str(d.base / "none")]
    else:
        assert case in ("no pib", "no bridge"), case
        d.config["pib" if case == "no pib" else "bridge"] = str(d.base / "none")
    return argv, cwd


@pytest.mark.parametrize("case", [
    "session", "session-dir", "fork", "update", "duplicate", "reorder", "other extension", "unannounced extension",
    "missing extension", "linked extension", "bad provider", "no git", "git directory", "linked git",
    "hardlinked git", "state inside worktree", "worktree inside state", "outside worktrees", "worktrees root",
    "project directory", "nested directory", "link out of worktrees", "node inside worktrees", "pi inside worktrees",
    "pib inside worktrees", "bridge inside worktrees", "linked state", "open state", "sticky state", "open sessions",
    "linked sessions", "shell settings", "broken settings", "list settings", "linked settings", "hardlinked settings",
    "readable settings", "unwritable settings", "bad version", "cli outside release", "release linked into worktree",
    "linked package src/pib-bridge.ts", "linked package src/isolation.ts", "linked package executor.py",
    "linked package src", "replaceable parent", "no node", "no pib", "no bridge",
])
def test_launcher_refuses_with_exit_2_and_starts_nothing(deployment, case):
    argv, cwd = _break(case, deployment)
    result = deployment.run(argv, cwd)
    assert result.returncode == 2 and result.stderr.startswith("pi-sandboxed: "), (result.returncode, result.stderr)
    assert "Traceback" not in result.stderr
    assert not list(deployment.out.iterdir()), "pi を起動した"
    assert not list(deployment.base.rglob("*.jsonl")), "拒否したのにセッションを予約した"


def test_launcher_default_paths_ignore_the_environment(monkeypatch):
    module = bridge.load_launcher()
    before = module.default_config()
    for name in ("HOME", "PI_CODING_AGENT_DIR", "XDG_STATE_HOME", "XDG_DATA_HOME", "T3CODE_HOME"):
        monkeypatch.setenv(name, "/nonexistent")
    assert module.default_config() == before
    assert before.mcp_extension.endswith("/.t3/caches/pi-t3-mcp-extension.ts")
    assert before.state.endswith("/.local/state/pi-sandboxed")
    assert before.worktrees.endswith("/.t3/worktrees")
    for path in (before.state, before.install, *before.nodes, before.pib, before.bridge, before.mcp_extension):
        assert not module.within(before.worktrees, path), path


# --- 予約した 1 ファイルの永続セッション: 判定と状態遷移の全探索 ------------------

GATE_CHECK = """\
import { SessionGate } from "./src/pib-bridge.ts";
const expected = "/s/a.jsonl";
const facts = [];
for (const mode of ["rpc", "tui", undefined]) for (const sessionFile of [expected, "/s/b.jsonl", undefined])
  for (const cwdOutside of [true, false]) for (const fileIntact of [true, false]) for (const shellRefusing of [true, false])
    facts.push({ mode, sessionFile, cwdOutside, fileIntact, shellRefusing });
const ops = facts.flatMap((f) => [["start", f], ["check", f]]);
let checked = 0, allowed = 0;
let failure;
for (const reserved of [undefined, expected]) {
  const persistent = reserved !== undefined;
  if (new SessionGate(reserved).persistent !== persistent) failure ??= { persistent: reserved };
  // 期待は仕様から書く: 開始後の RPC で拒否用のシェルのときだけ許す。保存しない起動はセッションファイルが無いこと、
  // 予約した起動は、その 1 本・ツリー外の cwd・ファイルが元のままで、かつ過去に一度も崩れていないこと
  const good = (f) => f.mode === "rpc" && f.shellRefusing &&
    (persistent ? f.sessionFile === reserved && f.cwdOutside && f.fileIntact : f.sessionFile === undefined);
  const walk = (history) => {
    const gate = new SessionGate(reserved);
    let started = false, poisoned = false;
    for (const [op, f] of history) {
      started ||= op === "start";
      const want = started && !poisoned && good(f);
      const got = gate[op](f) === undefined;
      checked++;
      if (want) allowed++;
      if (got !== want) { failure ??= { reserved, history, want, got }; return; }
      if (persistent && started && !want) poisoned = true;
    }
  };
  for (const a of ops) {
    for (const b of ops) {
      for (const c of ops) {
        walk([a, b, c]);
        if (failure) break;
      }
      if (failure) break;
    }
    if (failure) break;
  }
}
console.log(JSON.stringify({ checked, allowed, ops: ops.length, failure }));
"""


def test_session_gate_exhaustive(node, package):
    result = run_module(node, package, GATE_CHECK, None)
    assert "failure" not in result, result
    assert result["ops"] == 144 and result["checked"] == 2 * 144**3 * 3
    assert result["allowed"] > 0, "許される状態に到達していない"


GATE_MUTANTS = {
    "不一致を覚えない": ("if (this.persistent && this.#started) this.#latch.violation = reason;", ""),
    "覚えた不一致を見ない": ("if (this.#latch.violation) return this.#latch.violation;", ""),
    "開始前の拒否も覚える": ("if (this.persistent && this.#started) this.#latch", "if (this.persistent) this.#latch"),
    "開始を待たない": ('if (!this.#started || mode !== "rpc")', 'if (mode !== "rpc")'),
    "mode を見ない": ('if (!this.#started || mode !== "rpc")', "if (!this.#started)"),
    "保存する起動を素通しする": ("if (sessionFile !== undefined) return", "if (false) return"),
    "予約と別の保存先を許す": ("if (sessionFile !== this.expected) return", "if (false) return"),
    "ツリー内の cwd を許す": ("if (!cwdOutside) return", "if (false) return"),
    "置き換えたファイルを許す": ("if (!fileIntact) return", "if (false) return"),
    "shellPath を見ない": ("if (!facts.shellRefusing) return", "if (false) return"),
}


@pytest.mark.parametrize("name", GATE_MUTANTS)
def test_session_gate_check_detects_mutations(node, package, name):
    old, new = GATE_MUTANTS[name]
    source = package / "src" / "pib-bridge.ts"
    text = source.read_text(encoding="utf-8")
    assert text.count(old) == 1, "変異の対象が実装に無い"
    source.write_text(text.replace(old, new), encoding="utf-8")
    assert "failure" in run_module(node, package, GATE_CHECK, None), name


# --- 予約した 1 ファイルの永続セッション: 拡張の配線 ------------------------------

SWITCH_EVENTS = [{"event": "session_before_switch"}, {"event": "session_before_fork"}]
CANCELLED = {"ok": True, "handled": {"cancel": True}}
TRUE_BASH = {"tool": "bash", "args": {"command": "true"}}


def persisted_env(tmp_path: Path) -> dict[str, str]:
    base = tmp_path.resolve()
    env = fake_env(base)
    (base / "state" / "agent").mkdir(parents=True)
    (base / "state" / "sessions").mkdir(mode=0o700)
    (base / "state" / "sessions").chmod(0o700)
    session = base / "state" / "sessions" / "a.jsonl"
    session.touch(mode=0o600)
    session.chmod(0o600)
    return {
        **env, "PI_CODING_AGENT_DIR": str(base / "state" / "agent"), "PIB_BRIDGE_SESSION_FILE": str(session),
        "PIB_HARNESS_SESSION_FILE": str(session),
    }


def test_the_reserved_session_runs_and_cannot_be_switched_or_forked(node, package, tmp_path):
    env = persisted_env(tmp_path)
    steps = [TRUE_BASH, {"user": "true"}, *SWITCH_EVENTS, TRUE_BASH]
    out = bridge.run_steps(node, package, env, steps)
    first, user, switch, fork, second = out["results"]
    assert first["ok"] and user["ok"] and second["ok"], out
    assert switch == CANCELLED and fork == CANCELLED
    assert out["notices"] == [] and out["shutdowns"] == 0
    assert sorted(out["tools"]) == sorted(poc.TOOLS)
    assert out["blocked"] == {"bg_run": True, "codemode": True, "read": False}


def test_a_change_while_a_call_waits_in_the_queue_stops_that_call(node, package, tmp_path):
    env = persisted_env(tmp_path)
    replace = {"tool": "bash", "args": {"command": f"replace {env['PIB_BRIDGE_SESSION_FILE']}"}}
    out = bridge.run_steps(node, package, env, [{"parallel": [replace, TRUE_BASH]}])
    first, waiting = out["results"][0]
    assert first["ok"] and not waiting["ok"] and "置き換えられた" in waiting["text"], out
    assert (tmp_path / "events").read_text().split() == ["start", "end"], "待っていた呼び出しを起動した"
    assert out["shutdowns"] == 1


@pytest.mark.parametrize("when", ["at a call", "at load"])
def test_a_violation_survives_an_extension_reload(node, package, tmp_path, when):
    env = persisted_env(tmp_path)
    session = env["PIB_BRIDGE_SESSION_FILE"]
    away, back = {"fs": [["rename", session, session + ".away"]]}, {"fs": [["rename", session + ".away", session]]}
    broken = [away, TRUE_BASH] if when == "at a call" else [away, {"reload": True}]
    out = bridge.run_steps(node, package, env, [*broken, back, {"reload": True}, TRUE_BASH, {"user": "true"}])
    assert [r["ok"] for r in out["results"]] == [False] * len(out["results"]), out
    assert not (tmp_path / "events").exists(), "再読込で解除された"


def test_without_a_reservation_settings_are_read_only_when_a_call_gets_that_far(node, package, tmp_path):
    env = fake_env(tmp_path)
    assert bridge.run_steps(node, package, env, [])["settingsReads"] == 0
    assert bridge.run_steps(node, package, {**env, "PIB_HARNESS_MODE": "tui"}, [TRUE_BASH])["settingsReads"] == 0
    assert bridge.run_steps(node, package, env, [TRUE_BASH])["settingsReads"] == 1


def test_a_reload_does_not_adopt_a_replaced_reservation(node, package, tmp_path):
    # 違反を一度も検出しないうちに再読込しても、最初に確かめた実体が基準のまま
    env = persisted_env(tmp_path)
    session = env["PIB_BRIDGE_SESSION_FILE"]
    replace = {"fs": [["rename", session, session + ".away"], ["write", session, "", {"mode": 0o600}]]}
    out = bridge.run_steps(node, package, env, [TRUE_BASH, replace, {"reload": True}, TRUE_BASH])
    first, second = out["results"]
    assert first["ok"] and not second["ok"] and "最初に予約したファイル" in second["text"], out
    assert (tmp_path / "events").read_text().split() == ["start", "end"]


def test_without_a_reservation_the_refusal_comes_before_cancellation(node, package, tmp_path):
    env = {**fake_env(tmp_path), "PIB_HARNESS_SHELL_PATH": "/bin/bash"}
    result = bridge.run_steps(node, package, env, [{**TRUE_BASH, "aborted": True}])["results"][0]
    assert not result["ok"] and "shellPath" in result["text"], result


def test_without_a_reservation_switching_is_left_to_pi(node, package, tmp_path):
    out = bridge.run_steps(node, package, fake_env(tmp_path), SWITCH_EVENTS)
    assert [r["handled"] for r in out["results"]] == [None, None]


def _assert_refused_and_stopped(tmp_path: Path, out: dict, results: list[dict]) -> None:
    assert [r["ok"] for r in results] == [False] * len(results), results
    assert all("隔離エラー" in r["text"] for r in results), results
    assert [n["type"] for n in out["notices"]] == ["error"] and out["shutdowns"] == 1, out
    assert not (tmp_path / "events").exists(), "ホストで起動した"


@pytest.mark.parametrize("case", [
    "relative", "empty", "missing", "symlink", "hardlink", "directory", "inside worktree", "other directory",
    "not jsonl", "readable by others", "executable", "sticky sessions directory", "open sessions directory",
    "no agent directory",
])
def test_an_unsafe_reservation_runs_nothing(node, package, tmp_path, case):
    tmp_path = tmp_path.resolve()
    env = persisted_env(tmp_path)
    session = Path(env["PIB_BRIDGE_SESSION_FILE"])
    if case in ("relative", "empty"):
        env["PIB_BRIDGE_SESSION_FILE"] = "a.jsonl" if case == "relative" else ""
    elif case == "missing":
        session.unlink()
    elif case == "executable":
        session.chmod(0o700)
    elif case == "sticky sessions directory":
        session.parent.chmod(0o1700)
    elif case == "symlink":
        session.rename(tmp_path / "real.jsonl")
        session.symlink_to(tmp_path / "real.jsonl")
    elif case == "hardlink":
        os.link(session, tmp_path / "other.jsonl")
    elif case == "directory":
        session.unlink()
        session.mkdir(mode=0o700)
    elif case == "inside worktree":  # プロファイルの隣という規則は満たし、ツリー内であることだけで断る
        env["PIB_BRIDGE_WORKTREE"] = str(session.parent)
    elif case == "other directory":
        (tmp_path / "elsewhere").mkdir(mode=0o700)
        moved = session.rename(tmp_path / "elsewhere" / "a.jsonl")
        env["PIB_BRIDGE_SESSION_FILE"] = env["PIB_HARNESS_SESSION_FILE"] = str(moved)
    elif case == "not jsonl":
        moved = session.rename(session.with_suffix(".log"))
        env["PIB_BRIDGE_SESSION_FILE"] = env["PIB_HARNESS_SESSION_FILE"] = str(moved)
    elif case == "readable by others":
        session.chmod(0o644)
    elif case == "open sessions directory":
        session.parent.chmod(0o755)
    else:
        del env["PI_CODING_AGENT_DIR"]
    out = bridge.run_steps(node, package, env, [TRUE_BASH, {"user": "true"}, *SWITCH_EVENTS])
    _assert_refused_and_stopped(tmp_path, out, out["results"][:2])
    assert out["results"][2:] == [CANCELLED, CANCELLED]


@pytest.mark.parametrize("case", ["other file", "no file", "cwd in worktree", "shell", "tui"])
def test_a_launch_that_differs_from_the_reservation_runs_nothing(node, package, tmp_path, case):
    tmp_path = tmp_path.resolve()
    env = persisted_env(tmp_path)
    if case == "other file":
        env["PIB_HARNESS_SESSION_FILE"] = str(tmp_path / "state" / "sessions" / "b.jsonl")
    elif case == "no file":
        del env["PIB_HARNESS_SESSION_FILE"]
    elif case == "cwd in worktree":
        env["PIB_HARNESS_SESSION_CWD"] = str(tmp_path / "work")
    elif case == "shell":
        env["PIB_HARNESS_SHELL_PATH"] = "/bin/bash"
    else:
        env["PIB_HARNESS_MODE"] = "tui"
    out = bridge.run_steps(node, package, env, [TRUE_BASH, {"user": "true"}])
    _assert_refused_and_stopped(tmp_path, out, out["results"])


@pytest.mark.parametrize("case", ["symlink", "hardlink", "replaced", "other file", "cwd in worktree"])
def test_a_change_during_the_session_stops_every_later_call(node, package, tmp_path, case):
    tmp_path = tmp_path.resolve()
    env = persisted_env(tmp_path)
    session = env["PIB_BRIDGE_SESSION_FILE"]
    kept, link = str(tmp_path / "kept"), str(tmp_path / "link")
    (tmp_path / "decoy").write_text("", encoding="utf-8")
    change, undo = {
        "symlink": (
            {"fs": [["rename", session, kept], ["symlink", kept, session]]},
            {"fs": [["unlink", session], ["rename", kept, session]]},
        ),
        "hardlink": ({"fs": [["link", session, link]]}, {"fs": [["unlink", link]]}),
        "replaced": (
            {"fs": [["rename", session, kept], ["write", session, "", {"mode": 0o600}]]},
            {"fs": [["rename", kept, session]]},
        ),
        "other file": ({"env": {"PIB_HARNESS_SESSION_FILE": link}}, {"env": {"PIB_HARNESS_SESSION_FILE": session}}),
        "cwd in worktree": (
            {"env": {"PIB_HARNESS_SESSION_CWD": str(tmp_path / "work")}},
            {"env": {"PIB_HARNESS_SESSION_CWD": str(tmp_path)}},
        ),
    }[case]
    out = bridge.run_steps(node, package, env, [TRUE_BASH, change, TRUE_BASH, undo, TRUE_BASH, {"user": "true"}])
    first, *rest = out["results"]
    assert first["ok"], out
    assert [r["ok"] for r in rest] == [False] * 3 and all("隔離エラー" in r["text"] for r in rest), rest
    assert len(out["notices"]) == 1 and out["shutdowns"] == 1
    assert (tmp_path / "events").read_text().split() == ["start", "end"]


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
