"""pi-sandbox-toggle (コマンド実行の囲いをセッション途中で切り替える /sandbox) を、node で実際に動かして確かめる。

pi 本体の ``@earendil-works/pi-coding-agent`` は、最小の代役に差し替える (``createLocalBashOperations`` は、起動時の
``process.env.PIB_SANDBOX`` を見て、囲いの内側の印を返すかを決める。pi が起動のたびに環境変数を読む挙動の写し)。
実際の pi・bwrap・TUI は通らない (未検証。実機の確認は docs/spec/sandbox/pi-sandbox-runner.md#実行中の切り替え)。
node が無い・TypeScript の型の除去 (--experimental-strip-types) を使えない環境と、Linux 以外では skip する (skip は通過ではない)。
see docs/spec/sandbox/pi-sandbox-runner.md#実行中の切り替え
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "home" / "dot_pi" / "agent" / "local-packages" / "pi-sandbox-toggle"
SOURCE = PACKAGE / "src" / "index.ts"

STUB = """
export const createLocalBashOperations = ({ shellPath } = {}) => ({
  exec: async (command, cwd, { onData, timeout }) => {
    const s = globalThis.__stub;
    const sandbox = process.env.PIB_SANDBOX ?? null;  // 起動した時点の値 (起動後に親が変えても、子の環境は変わらない)
    s.calls.push({ shellPath, command, cwd, timeout, sandbox });
    if (s.gate) await s.gate;
    const inside = s.inside && sandbox;
    onData(Buffer.from(`PIB-PROBE:${inside ? '/tmp/pib-mise-state' : ''}\\n`));
    return { exitCode: s.exit ?? 0 };
  },
});
"""

# どの場面も、この前置きの後ろに書く。pi の代役 (registerTool を持たない = 道具を登録すると落ちる) と、画面の記録を作る
PRELUDE = """
import fs from 'node:fs';
import path from 'node:path';
const mod = await import('./index.ts');
const agentDir = process.env.PI_AGENT_DIR;
const cfgPath = path.join(agentDir, 'extensions', 'pi-permission-system', 'config.json');
const pibShell = `${process.env.HOME}/.local/bin/pib-shell`;
const projectDir = path.join(path.dirname(agentDir), 'project');
function setup({ env = {}, config, settings, hasUI = true, confirm = true, inside = true, exit = 0 } = {}) {
  for (const k of ['PIB_SANDBOX', 'PIB_ORIG_PATH']) delete process.env[k];
  Object.assign(process.env, env);
  fs.rmSync(path.join(agentDir, 'extensions'), { recursive: true, force: true });
  if (config !== undefined) {
    fs.mkdirSync(path.dirname(cfgPath), { recursive: true });
    fs.writeFileSync(cfgPath, typeof config === 'string' ? config : JSON.stringify(config));
  }
  fs.rmSync(projectDir, { recursive: true, force: true });
  fs.mkdirSync(projectDir, { recursive: true });
  globalThis.__stub = { inside, exit, calls: [] };
  const commands = {}, handlers = {}, notes = [], status = {}, order = [], confirms = [];
  const pi = {
    registerCommand: (n, d) => { commands[n] = d; },
    on: (n, h) => { handlers[n] = h; },
    getSettings: () => settings ?? { shellPath: pibShell },
  };
  const ctx = {
    hasUI, cwd: projectDir,
    ui: {
      notify: (m, l) => notes.push([l, m]),
      setStatus: (k, v) => { status[k] = v; },
      confirm: async (t, m) => { confirms.push([t, m]); return confirm; },
    },
    waitForIdle: async () => { order.push(`idle:${process.env.PIB_SANDBOX ?? ''}`); },
  };
  mod.default(pi);
  return { pi, ctx, commands, handlers, notes, status, order, confirms };
}
const readCfgRaw = () => (fs.existsSync(cfgPath) ? fs.readFileSync(cfgPath, 'utf8') : null);
const run = (t, args = '') => t.commands.sandbox.handler(args, t.ctx);
const tick = () => new Promise((r) => setTimeout(r, 30));
const out = (o) => console.log(JSON.stringify(o));
"""


def run_node(tmp_path: Path, scenario: str, *, home: str | None = None):
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux 専用 (囲い = bwrap)")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node が無い")
    work = tmp_path / "work"
    pkg = work / "node_modules" / "@earendil-works" / "pi-coding-agent"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text(
        json.dumps({"name": "@earendil-works/pi-coding-agent", "type": "module", "exports": "./index.js"}),
        encoding="utf-8",
    )
    (pkg / "index.js").write_text(STUB, encoding="utf-8")
    shutil.copy(SOURCE, work / "index.ts")
    (work / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (work / "main.mjs").write_text(PRELUDE + scenario, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("NODE_") and k not in ("PIB_SANDBOX", "PIB_ORIG_PATH")}
    env["PI_AGENT_DIR"] = str(tmp_path / "agent")
    env["HOME"] = home if home is not None else str(tmp_path / "home")
    probe = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", "-e", "0"],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    if probe.returncode != 0:
        pytest.skip("この node は TypeScript の型の除去 (--experimental-strip-types) を使えない")
    proc = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", "main.mjs"],
        cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_enable_from_a_plain_pi_sets_the_env_before_the_probe_and_never_writes_permission_config(tmp_path):
    """素の pi から on。試し実行は環境変数を書き換えた後に pi の bash と同じ shellPath で走る。
    permission-system の設定ファイルには一切書き込まず、auto-approve 案内を出す。"""
    got = run_node(tmp_path, """
const t = setup({ config: { debugLog: true } });
const beforeCfg = readCfgRaw();
await run(t, 'on');
out({ env: process.env.PIB_SANDBOX, calls: globalThis.__stub.calls, beforeCfg, afterCfg: readCfgRaw(),
      status: t.status, notes: t.notes, tools: typeof t.pi.registerTool, cwd: projectDir });
""")
    assert got["env"] == "1"
    (call,) = got["calls"]
    assert call["sandbox"] == "1" and call["cwd"] == got["cwd"] and call["timeout"] == 15
    assert call["shellPath"].endswith("/.local/bin/pib-shell")
    assert got["afterCfg"] == got["beforeCfg"]  # config.json に yoloMode などを書き込まない
    assert got["status"] == {"sandbox": "sandbox: on"}
    assert any("素の pi" in message for _, message in got["notes"])  # pib の起動時の検査を通っていない旨
    assert any("/permission-system:auto-approve" in message for _, message in got["notes"])
    assert got["tools"] == "undefined"  # モデルが呼べる道具は登録しない


def test_enable_in_a_pib_session_does_not_warn_about_the_plain_pi(tmp_path):
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_ORIG_PATH: '/usr/bin' } });
await run(t, 'on');
out({ notes: t.notes, cfg: readCfgRaw() });
""")
    assert not any("素の pi" in message for _, message in got["notes"])
    assert got["cfg"] is None  # 設定ファイルが無いときも作らない


def test_the_stub_probe_keeps_the_environment_it_was_started_with(tmp_path):
    """本物は、子を起動した時点の環境のコピーを子へ渡す。代役もそれに合わせる (起動後に親が変えても、出力は変わらない)。"""
    got = run_node(tmp_path, """
const stub = await import('@earendil-works/pi-coding-agent');
globalThis.__stub = { inside: true, exit: 0, calls: [] };
process.env.PIB_SANDBOX = '1';
let open;
globalThis.__stub.gate = new Promise((r) => { open = r; });
const chunks = [];
const pending = stub.createLocalBashOperations({}).exec('x', '/', { onData: (d) => chunks.push(d), timeout: 1 });
delete process.env.PIB_SANDBOX;
open();
await pending;
out({ text: Buffer.concat(chunks).toString() });
""")
    assert "PIB-PROBE:/tmp/pib-mise-state" in got["text"]


def test_no_argument_toggles_and_turning_off_waits_for_idle_without_touching_config(tmp_path):
    """引数なしは off → on → off。外すときは確認を出し、ターンの切れ目を待ってから囲いを外す。設定ファイルは触らない。"""
    got = run_node(tmp_path, """
const t = setup({ config: { debugLog: false } });
const beforeCfg = readCfgRaw();
await run(t, '');
const mid = { env: process.env.PIB_SANDBOX, status: t.status.sandbox };
await run(t, '');
out({ mid, env: process.env.PIB_SANDBOX ?? null, beforeCfg, afterCfg: readCfgRaw(), order: t.order,
      confirms: t.confirms, status: t.status, last: t.notes.at(-1) });
""")
    assert got["mid"] == {"env": "1", "status": "sandbox: on"}
    assert got["env"] is None and got["afterCfg"] == got["beforeCfg"]
    assert got["order"] == ["idle:1"]  # 待つのは、囲いが残っているうち
    assert len(got["confirms"]) == 1 and "/permission-system:auto-approve off" in got["confirms"][0][1]
    assert got["status"] == {"sandbox": "sandbox: off"}
    assert got["last"][0] == "warning" and "/permission-system:auto-approve off" in got["last"][1]


def test_turning_off_waits_for_the_running_turn_before_changing_env(tmp_path):
    """実行中のターンが終わる (idle) まで囲いを外さない。"""
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_SANDBOX: '1' } });
let release;
t.ctx.waitForIdle = () => new Promise((r) => { release = r; });
const pending = run(t, 'off');
await tick();
const during = process.env.PIB_SANDBOX ?? null;
release();
await pending;
out({ during, env: process.env.PIB_SANDBOX ?? null });
""")
    assert got == {"during": "1", "env": None}


def test_declining_the_confirmation_keeps_the_sandbox(tmp_path):
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_SANDBOX: '1' }, confirm: false });
await run(t, 'off');
out({ env: process.env.PIB_SANDBOX, order: t.order });
""")
    assert got == {"env": "1", "order": []}


def test_turning_off_succeeds_even_with_broken_permission_config(tmp_path):
    """permission-system の config.json には依存しないため、設定ファイルの有無や状態に関わらず囲いを外せる。"""
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_SANDBOX: '1' }, config: '{broken' });
await run(t, 'off');
out({ env: process.env.PIB_SANDBOX ?? null, cfg: readCfgRaw() });
""")
    assert got == {"env": None, "cfg": "{broken"}


def test_a_switch_in_progress_blocks_another_one(tmp_path):
    """試し実行の最中に別の /sandbox (off・status) が割り込んでも断る。終われば次の /sandbox を受け付ける。"""
    got = run_node(tmp_path, """
const t = setup();
let open;
globalThis.__stub.gate = new Promise((r) => { open = r; });
const first = run(t, 'on');
await tick();
await run(t, 'off');
await run(t, 'status');
const rejected = t.notes.filter(([, m]) => m.includes('実行中')).length;
open();
await first;
await run(t, 'status');
out({ env: process.env.PIB_SANDBOX ?? null, rejected, confirms: t.confirms.length,
      statusRan: t.notes.at(-1)[1].includes('確認した') });
""")
    assert got["rejected"] == 2 and got["confirms"] == 0
    assert got["env"] == "1"
    assert got["statusRan"] is True


def test_a_failed_probe_restores_the_previous_mode(tmp_path):
    """囲いが効かない (runner が無い・作業ディレクトリが広すぎる、など) とき、効いていない囲いを残さない。"""
    got = run_node(tmp_path, """
const t = setup({ inside: false });
await run(t, 'on');
out({ env: process.env.PIB_SANDBOX ?? null, status: t.status, last: t.notes.at(-1) });
""")
    assert got["env"] is None
    assert got["status"] == {"sandbox": "sandbox: off"}
    assert got["last"][0] == "error" and "効かない" in got["last"][1]


def test_a_failed_probe_while_sandboxed_keeps_the_previous_sandboxed_mode(tmp_path):
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_SANDBOX: '1' }, inside: false, exit: 2 });
await run(t, 'offline');
out({ env: process.env.PIB_SANDBOX });
""")
    assert got["env"] == "1"


def test_offline_mode_and_toggling_out_of_it(tmp_path):
    got = run_node(tmp_path, """
const t = setup();
await run(t, 'offline');
const mid = { env: process.env.PIB_SANDBOX, status: t.status.sandbox };
await run(t, '');
out({ mid, env: process.env.PIB_SANDBOX ?? null });
""")
    assert got["mid"] == {"env": "offline", "status": "sandbox: offline"}
    assert got["env"] is None


@pytest.mark.parametrize(
    "scenario",
    [
        "setup({ settings: { shellPath: '/bin/bash' } })",  # shellPath が pib-shell でない
        "setup({ settings: {} })",  # 未設定
    ],
)
def test_it_refuses_when_the_shell_is_not_pib_shell(tmp_path, scenario):
    got = run_node(tmp_path, f"""
const t = {scenario};
await run(t, 'on');
out({{ env: process.env.PIB_SANDBOX ?? null, calls: globalThis.__stub.calls.length, last: t.notes.at(-1) }});
""")
    assert got["env"] is None and got["calls"] == 0
    assert got["last"][0] == "error"


def test_the_tilde_form_of_the_shell_path_is_accepted_like_pib(tmp_path):
    got = run_node(tmp_path, """
const t = setup({ settings: { shellPath: '~/.local/bin/pib-shell' } });
await run(t, 'on');
out({ env: process.env.PIB_SANDBOX });
""")
    assert got["env"] == "1"


@pytest.mark.parametrize("name", ["home-dot", "home-slash", "home-double"])
def test_it_refuses_a_home_that_is_not_in_canonical_form(tmp_path, name):
    """pib と同じく、HOME は食い違いようのない表記だけを受け付ける (pi の解釈と OS の解釈がずれうるため)。"""
    home = {"home-dot": "/tmp/./h", "home-slash": "/tmp/h/", "home-double": "/tmp//h"}[name]
    got = run_node(tmp_path, """
const t = setup({ settings: { shellPath: '/tmp/./h/.local/bin/pib-shell' } });
await run(t, 'on');
out({ env: process.env.PIB_SANDBOX ?? null, calls: globalThis.__stub.calls.length });
""", home=home)
    assert got == {"env": None, "calls": 0}


def test_off_when_already_off_reports_status_without_confirm(tmp_path):
    got = run_node(tmp_path, """
const t = setup();
await run(t, 'off');
out({ confirms: t.confirms.length, last: t.notes.at(-1) });
""")
    assert got["confirms"] == 0
    assert got["last"][0] == "info" and "sandbox: off のまま" in got["last"][1]
    assert "/permission-system:auto-approve" in got["last"][1]


def test_turning_off_needs_a_ui_to_confirm(tmp_path):
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_SANDBOX: '1' }, hasUI: false });
await run(t, 'off');
out({ env: process.env.PIB_SANDBOX });
""")
    assert got == {"env": "1"}


@pytest.mark.parametrize(
    ("env", "reason", "expected_status", "expected_calls"),
    [
        ({"PIB_SANDBOX": "1"}, "startup", "sandbox: on", 1),
        ({"PIB_SANDBOX": "offline"}, "startup", "sandbox: offline", 1),
        ({}, "startup", "sandbox: off", 0),
        ({"PIB_SANDBOX": "1"}, "reload", "sandbox: on", 0),
        ({}, "new", "sandbox: off", 0),
    ],
)
def test_session_start_verifies_sandbox_only_on_startup_and_shows_status(
    tmp_path, env, reason, expected_status, expected_calls
):
    got = run_node(tmp_path, f"""
const t = setup({{ env: {json.dumps(env)} }});
await t.handlers.session_start({{ reason: {json.dumps(reason)} }}, t.ctx);
out({{ status: t.status, calls: globalThis.__stub.calls.length, cfg: readCfgRaw() }});
""")
    assert got["status"] == {"sandbox": expected_status}
    assert got["calls"] == expected_calls
    assert got["cfg"] is None  # 起動時も設定ファイルは作らない・触らない


@pytest.mark.parametrize(
    "scenario",
    [
        "inside: false",  # 試し実行で、囲いの内側の印が見えない
        "inside: true, settings: { shellPath: '/bin/bash' }",  # 実効の shellPath が pib-shell でない
    ],
)
def test_startup_flags_an_unverified_sandbox(tmp_path, scenario):
    """PIB_SANDBOX が立っているだけでは、囲いが効いているとは限らない。確かめられなければエラーを出しフッターに印を残す。"""
    got = run_node(tmp_path, f"""
const t = setup({{ env: {{ PIB_SANDBOX: '1' }}, {scenario} }});
await t.handlers.session_start({{ reason: 'startup' }}, t.ctx);
out({{ status: t.status.sandbox, errors: t.notes.filter(([l]) => l === 'error').length }});
""")
    assert got["errors"] == 1
    assert "効いていない" in got["status"]  # フッターにも出す


def test_unverified_footer_remains_on_status_and_clears_on_enable(tmp_path):
    """起動時検証失敗のフッター表示は /sandbox status では消えず、囲いの切り替え成功で消える。"""
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_SANDBOX: '1' }, inside: false });
await t.handlers.session_start({ reason: 'startup' }, t.ctx);
const afterStartup = t.status.sandbox;
globalThis.__stub.inside = true;
await run(t, 'status');
const afterStatus = t.status.sandbox;
await run(t, 'on');
out({ afterStartup, afterStatus, afterEnable: t.status.sandbox });
""")
    assert "効いていない" in got["afterStartup"]
    assert "効いていない" in got["afterStatus"]
    assert got["afterEnable"] == "sandbox: on"


def test_a_sandbox_command_during_the_startup_check_is_refused(tmp_path):
    """起動時の確認中も排他の枠を取り、その間の /sandbox は断る。終われば次の /sandbox を受け付ける。"""
    got = run_node(tmp_path, """
const t = setup({ env: { PIB_SANDBOX: '1' } });
let open;
globalThis.__stub.gate = new Promise((r) => { open = r; });
const startup = t.handlers.session_start({ reason: 'startup' }, t.ctx);
await tick();
await run(t, 'off');
const during = { env: process.env.PIB_SANDBOX, confirms: t.confirms.length,
                 rejected: t.notes.filter(([, m]) => m.includes('実行中')).length };
open();
await startup;
await run(t, 'status');
out({ during, env: process.env.PIB_SANDBOX ?? null, again: t.notes.at(-1)[1].includes('確認した') });
""")
    assert got["during"] == {"env": "1", "confirms": 0, "rejected": 1}
    assert got["env"] == "1"
    assert got["again"] is True


def test_the_startup_check_waits_for_a_command_that_started_first(tmp_path):
    """起動の途中に打たれた /sandbox が先に枠を取っていれば、起動時の確認はその終了を待ってから実行する。"""
    got = run_node(tmp_path, """
const t = setup({ inside: false });
let open;
globalThis.__stub.gate = new Promise((r) => { open = r; });
const first = run(t, 'on');
await tick();
const startup = t.handlers.session_start({ reason: 'startup' }, t.ctx);
await tick();
const during = process.env.PIB_SANDBOX ?? null;
open();
await first;
await startup;
out({ during, env: process.env.PIB_SANDBOX ?? null, status: t.status.sandbox });
""")
    assert got == {"during": "1", "env": None, "status": "sandbox: off"}


def test_status_reports_the_probe_and_auto_approve_guidance(tmp_path):
    got = run_node(tmp_path, """
const a = setup({ env: { PIB_SANDBOX: '1' } });
await run(a, 'status');
const b = setup();
await run(b, 'status');
const c = setup({ env: { PIB_SANDBOX: '1' }, inside: false });
await run(c, 'status');
out({ a: a.notes.at(-1), b: b.notes.at(-1), c: c.notes.at(-1) });
""")
    assert got["a"][0] == "info" and "確認した" in got["a"][1] and "/permission-system:auto-approve" in got["a"][1]
    assert got["b"][0] == "info" and "囲いなし" in got["b"][1] and "/permission-system:auto-approve" in got["b"][1]
    assert got["c"][0] == "error" and "効いていない" in got["c"][1]


def test_unknown_argument_and_completions(tmp_path):
    got = run_node(tmp_path, """
const t = setup();
await run(t, 'bogus');
out({ last: t.notes.at(-1), env: process.env.PIB_SANDBOX ?? null,
      all: t.commands.sandbox.getArgumentCompletions('').map((i) => i.value),
      pre: t.commands.sandbox.getArgumentCompletions('of').map((i) => i.value),
      none: t.commands.sandbox.getArgumentCompletions('zz') });
""")
    assert got["last"][0] == "warning" and got["env"] is None
    assert got["all"] == ["on", "offline", "off", "status"]
    assert got["pre"] == ["offline", "off"] and got["none"] is None


def test_it_registers_nothing_outside_linux(tmp_path):
    got = run_node(tmp_path, """
Object.defineProperty(process, 'platform', { value: 'darwin' });
const t = setup();
out({ commands: Object.keys(t.commands), handlers: Object.keys(t.handlers) });
""")
    assert got == {"commands": [], "handlers": []}


def test_the_package_is_a_pi_package_with_no_bundled_dependencies():
    meta = json.loads((PACKAGE / "package.json").read_text(encoding="utf-8"))
    assert meta["pi"]["extensions"] == ["./src/index.ts"]
    assert "dependencies" not in meta  # 本体が提供するものを同梱しない (pi の docs)
    src = SOURCE.read_text(encoding="utf-8")
    assert "yoloMode" not in src  # 45.0.0 で廃止されたキーを読み書きしない
    assert "pi-permissions.jsonc" not in src  # 46.0.0 で廃止された旧設定を参照しない
