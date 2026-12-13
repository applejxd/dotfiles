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
POLICY_SOURCE = PACKAGE / "src" / "policy.ts"
REPO_PERM_POLICY = ROOT / "home" / ".chezmoitemplates" / "pi-permission-policy.json"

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
const policyMod = await import('./policy.ts');
const agentDir = process.env.PI_AGENT_DIR;
const cfgPath = path.join(agentDir, 'extensions', 'pi-permission-system', 'config.json');
const pibShell = `${process.env.HOME}/.local/bin/pib-shell`;
const projectDir = path.join(path.dirname(agentDir), 'project');
const SERVICES_SYM = Symbol.for('@gotgenes/pi-permission-system:session-services');
const SNAPSHOT_SYM = Symbol.for('pi-sandbox-toggle:verified-snapshot');
function setup({
  env = {}, config, settings, hasUI = true, confirm = true, inside = true, exit = 0, boundaryPolicy, keepSnapshot = false,
} = {}) {
  for (const k of ['PIB_SANDBOX', 'PIB_ORIG_PATH']) delete process.env[k];
  Object.assign(process.env, env);
  if (!keepSnapshot) delete globalThis[SNAPSHOT_SYM];
  let activeBoundary = boundaryPolicy;
  const setBoundaryPolicy = (next) => { activeBoundary = next; };
  const deps = activeBoundary !== undefined || true ? {
    loadBoundaryPolicy: (home, e) => {
      if (activeBoundary !== undefined) {
        if ('error' in activeBoundary) return { ok: false, reason: activeBoundary.error };
        return { ok: true, policy: activeBoundary };
      }
      return policyMod.loadBoundaryPolicyFromRunner(home, e);
    },
  } : undefined;
  fs.rmSync(path.join(agentDir, 'extensions'), { recursive: true, force: true });
  if (config !== undefined) {
    fs.mkdirSync(path.dirname(cfgPath), { recursive: true });
    fs.writeFileSync(cfgPath, typeof config === 'string' ? config : JSON.stringify(config));
  }
  fs.rmSync(projectDir, { recursive: true, force: true });
  fs.mkdirSync(projectDir, { recursive: true });
  globalThis.__stub = { inside, exit, calls: [] };
  const commands = {}, handlers = {}, eventListeners = {}, notes = [], status = {};
  const order = [], confirms = [], authorizers = {}, reviewLogs = [];
  const sessionId = 'sess-1';
  const services = new Map();
  services.set(sessionId, {
    registerAuthorizer: (name, fn) => {
      if (authorizers[name]) throw new Error(`duplicate authorizer: ${name}`);
      authorizers[name] = fn;
      return () => { delete authorizers[name]; };
    },
  });
  globalThis[SERVICES_SYM] = services;
  const pi = {
    registerCommand: (n, d) => { commands[n] = d; },
    on: (n, h) => { handlers[n] = h; },
    events: {
      on: (ch, cb) => { (eventListeners[ch] ??= []).push(cb); },
      emit: (ch, payload) => { for (const cb of eventListeners[ch] ?? []) cb(payload); },
    },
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
  const log = {
    review: (ev, details) => reviewLogs.push([ev, details]),
    debug: () => {},
  };
  mod.default(pi, deps);
  return {
    pi, ctx, commands, handlers, eventListeners, notes, status,
    order, confirms, authorizers, reviewLogs, log, sessionId, setBoundaryPolicy,
  };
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
    shutil.copy(POLICY_SOURCE, work / "policy.ts")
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
    for ts_file in (SOURCE, POLICY_SOURCE):
        src = ts_file.read_text(encoding="utf-8")
        assert "yoloMode" not in src  # 45.0.0 で廃止されたキーを読み書きしない
        assert "pi-permissions.jsonc" not in src  # 46.0.0 で廃止された旧設定を参照しない


def test_file_tool_guard_enforces_boundary_secrets_symlinks_and_dangling_symlinks(tmp_path):
    """P0: PIB_SANDBOX 有効中は read/write/edit/grep/find/ls の境界を強制し、dangling symlink や .git/hooks も拒否する。"""
    got = run_node(tmp_path, """
const home = process.env.HOME;
const hostTmp = path.join(path.dirname(home), 'host_tmp');
const roVisible = path.join(path.dirname(home), 'ro_dataset');
fs.mkdirSync(path.join(home, '.ssh'), { recursive: true });
fs.mkdirSync(path.join(home, 'outside'), { recursive: true });
fs.mkdirSync(path.join(agentDir, 'skills'), { recursive: true });
fs.mkdirSync(path.join(agentDir, 'extensions', 'pi-permission-system', 'logs'), { recursive: true });
fs.mkdirSync(hostTmp, { recursive: true });
fs.mkdirSync(path.join(roVisible, 'secret_sub'), { recursive: true });

const boundary = {
  visible_read: [roVisible],
  visible_write: [],
  hide_dirs: [path.join(home, '.ssh'), path.join(roVisible, 'secret_sub')],
  hide_files: [path.join(home, '.bash_history')],
  mask_roots: [home, hostTmp],
  git_protect: true,
};

const t = setup({ env: { PIB_SANDBOX: '1' }, boundaryPolicy: boundary });
fs.mkdirSync(path.join(agentDir, 'skills'), { recursive: true });
fs.mkdirSync(path.join(agentDir, 'extensions', 'pi-permission-system', 'logs'), { recursive: true });
fs.mkdirSync(path.join(projectDir, 'src'), { recursive: true });
fs.mkdirSync(path.join(projectDir, '.git', 'hooks'), { recursive: true });
fs.writeFileSync(path.join(projectDir, 'src', 'app.py'), 'x = 1\\n');
fs.writeFileSync(path.join(projectDir, '.git', 'config'), '[core]\\n');
fs.writeFileSync(path.join(projectDir, '.git', 'hooks', 'pre-commit'), '#!/bin/sh\\n');
fs.writeFileSync(path.join(home, '.ssh', 'dummy_key'), 'DUMMY\\n');
fs.writeFileSync(path.join(home, '.bash_history'), 'DUMMY\\n');
fs.writeFileSync(path.join(home, 'outside', 'backup.bin'), 'DUMMY\\n');
fs.writeFileSync(path.join(hostTmp, 'leak.json'), '{}\\n');
fs.writeFileSync(path.join(roVisible, 'public.csv'), 'a,b\\n');
fs.writeFileSync(path.join(roVisible, 'secret_sub', 'token.txt'), 'DUMMY\\n');
fs.writeFileSync(path.join(agentDir, 'skills', 's.md'), '# ok\\n');
fs.writeFileSync(path.join(agentDir, 'extensions', 'pi-permission-system', 'logs', 'r.jsonl'), '{}\\n');

// 実在リンク・未作成ターゲットへの dangling symlink・多段 dangling・ループリンク
fs.symlinkSync(path.join(home, '.ssh', 'dummy_key'), path.join(projectDir, 'link_ssh'));
fs.symlinkSync(path.join(home, '.ssh', 'not_yet_created'), path.join(projectDir, 'dangling_ssh'));
fs.symlinkSync(path.join(home, 'outside', 'new_escape.txt'), path.join(projectDir, 'dangling_outside'));
fs.symlinkSync(path.join(hostTmp, 'new_tmp.txt'), path.join(projectDir, 'dangling_tmp'));
fs.symlinkSync(path.join(projectDir, '.git', 'hooks', 'post-merge'), path.join(projectDir, 'dangling_hook'));
fs.symlinkSync('hop2/deep_new.txt', path.join(projectDir, 'hop1'));
fs.symlinkSync(path.join(home, 'outside'), path.join(projectDir, 'hop2'));
fs.symlinkSync('loop_b', path.join(projectDir, 'loop_a'));
fs.symlinkSync('loop_a', path.join(projectDir, 'loop_b'));

async function callTool(toolName, rawPath) {
  const input = rawPath === undefined ? {} : { path: rawPath };
  const res = await t.handlers.tool_call({ toolName, input }, t.ctx);
  return res?.block === true;
}

const checks = {
  // 作業領域内の通常操作はブロックしない
  read_inside: await callTool('read', 'src/app.py'),
  write_inside_new: await callTool('write', 'src/new_mod.py'),
  edit_inside: await callTool('edit', 'src/app.py'),
  grep_default_dot: await callTool('grep', undefined),
  find_default_dot: await callTool('find', ''),
  ls_inside: await callTool('ls', 'src'),
  // visible.read は読み取り可・書き込み不可、ただし hide が勝つ
  read_visible: await callTool('read', path.join(roVisible, 'public.csv')),
  write_visible: await callTool('write', path.join(roVisible, 'public.csv')),
  read_hidden_in_visible: await callTool('read', path.join(roVisible, 'secret_sub', 'token.txt')),
  // ハーネス公開資産は読めるが審査ログはブロック
  read_skill: await callTool('read', path.join(agentDir, 'skills', 's.md')),
  read_review_log: await callTool('read', path.join(agentDir, 'extensions', 'pi-permission-system', 'logs', 'r.jsonl')),
  // 秘密・外部領域・ホスト /tmp・.git 保護・symlink・dangling symlink・ループはすべてブロック
  read_ssh_direct: await callTool('read', '~/.ssh/dummy_key'),
  read_hist_direct: await callTool('read', '~/.bash_history'),
  read_outside_home: await callTool('read', path.join(home, 'outside', 'backup.bin')),
  read_host_tmp: await callTool('read', path.join(hostTmp, 'leak.json')),
  write_host_tmp: await callTool('write', path.join(hostTmp, 'leak.json')),
  read_link_ssh: await callTool('read', 'link_ssh'),
  read_dangling_ssh: await callTool('read', 'dangling_ssh'),
  write_dangling_ssh: await callTool('write', 'dangling_ssh'),
  edit_dangling_ssh: await callTool('edit', 'dangling_ssh'),
  write_dangling_outside: await callTool('write', 'dangling_outside'),
  write_dangling_tmp: await callTool('write', 'dangling_tmp'),
  write_multihop_dangling: await callTool('write', 'hop1'),
  read_loop: await callTool('read', 'loop_a'),
  write_git_config: await callTool('write', '.git/config'),
  edit_git_hook: await callTool('edit', '.git/hooks/pre-commit'),
  write_dangling_hook: await callTool('write', 'dangling_hook'),
  write_submod_hook: await callTool('write', '.git/modules/sub/hooks/pre-commit'),
  write_submod_cfg: await callTool('write', '.git/modules/sub/config'),
  // /proc のプロセス秘密・経路横断はブロックし、公開システム情報は通す
  read_proc_self_env: await callTool('read', '/proc/self/environ'),
  read_proc_pid_env: await callTool('read', '/proc/1/environ'),
  read_proc_self_cmdline: await callTool('read', '/proc/self/cmdline'),
  read_proc_self_root: await callTool('read', '/proc/self/root/etc/os-release'),
  read_proc_cpuinfo: await callTool('read', '/proc/cpuinfo'),
  read_proc_pid_status: await callTool('read', `/proc/${process.pid}/status`),
};

// 設定取得エラー時は fail-closed でブロック
t.setBoundaryPolicy({ error: 'broken config' });
const failClosed = await callTool('read', 'src/app.py');

// sandbox OFF 時は tool_call ガードが介入しない
delete process.env.PIB_SANDBOX;
const offPass = await callTool('read', path.join(home, 'outside', 'backup.bin'));

out({ checks, failClosed, offPass });
""")
    c = got["checks"]
    for allow_key in (
        "read_inside",
        "write_inside_new",
        "edit_inside",
        "grep_default_dot",
        "find_default_dot",
        "ls_inside",
        "read_visible",
        "read_skill",
        "read_proc_cpuinfo",
        "read_proc_pid_status",
    ):
        assert c[allow_key] is False, allow_key
    for block_key in (
        "write_visible",
        "read_hidden_in_visible",
        "read_review_log",
        "read_ssh_direct",
        "read_hist_direct",
        "read_outside_home",
        "read_host_tmp",
        "write_host_tmp",
        "read_link_ssh",
        "read_dangling_ssh",
        "write_dangling_ssh",
        "edit_dangling_ssh",
        "write_dangling_outside",
        "write_dangling_tmp",
        "write_multihop_dangling",
        "read_loop",
        "write_git_config",
        "edit_git_hook",
        "write_dangling_hook",
        "write_submod_hook",
        "write_submod_cfg",
        "read_proc_self_env",
        "read_proc_pid_env",
        "read_proc_self_cmdline",
        "read_proc_self_root",
    ):
        assert c[block_key] is True, block_key
    assert got["failClosed"] is True
    assert got["offPass"] is False


def test_differential_symlink_matrix_matches_kernel_semantics(tmp_path):
    """formal-verify (F2 Differential Testing): 実ファイルシステム上の多段・相対・dangling・循環 symlink 群で
    walkKernelPath / evaluateFileToolAccess がカーネル解決仕様と 100% 一致することを検証する。"""
    got = run_node(tmp_path, """
const base = path.join(path.dirname(agentDir), 'diff_fs');
const home = path.join(base, 'home');
const work = path.join(base, 'work');
const tmpMask = path.join(base, 'tmp');
fs.mkdirSync(path.join(home, '.ssh'), { recursive: true });
fs.mkdirSync(path.join(home, 'ext'), { recursive: true });
fs.mkdirSync(path.join(work, 'sub'), { recursive: true });
fs.mkdirSync(path.join(work, '.git', 'hooks'), { recursive: true });
fs.mkdirSync(tmpMask, { recursive: true });
fs.writeFileSync(path.join(work, 'sub', 'ok.txt'), 'ok');
fs.writeFileSync(path.join(home, '.ssh', 'k'), 'd');
fs.writeFileSync(path.join(home, 'ext', 'f'), 'd');

const policy = {
  visible_read: [],
  visible_write: [],
  hide_dirs: [path.join(home, '.ssh')],
  hide_files: [],
  mask_roots: [home, tmpMask],
  git_protect: true,
};

const targetsA = [
  'sub/ok.txt',
  'sub/new.txt',
  path.join(home, '.ssh', 'k'),
  path.join(home, '.ssh', 'uncreated'),
  path.join(home, 'ext', 'uncreated'),
  '../home/ext/rel_escape',
  path.join(tmpMask, 'uncreated'),
  '.git/hooks/new_hook',
  'linkB',
  'linkB/nested_new',
  'linkA',
];
const targetsB = [
  'sub',
  path.join(home, '.ssh'),
  path.join(home, 'ext'),
  tmpMask,
  '.git/hooks',
  'linkA',
];

let count = 0;
const mismatches = [];
for (const ta of targetsA) {
  for (const tb of targetsB) {
    for (const p of [path.join(work, 'linkA'), path.join(work, 'linkB')]) {
      try { fs.unlinkSync(p); } catch {}
    }
    fs.symlinkSync(ta, path.join(work, 'linkA'));
    fs.symlinkSync(tb, path.join(work, 'linkB'));

    for (const q of ['linkA', 'linkA/child.txt', 'sub/ok.txt', 'sub/brand_new.txt']) {
      for (const toolName of ['read', 'write']) {
        count++;
        const walk = policyMod.walkKernelPath(path.resolve(work, q));
        const dec = policyMod.evaluateFileToolAccess({
          toolName, rawPath: q, cwd: work, home, agentDir: path.join(home, '.pi', 'agent'), policy,
        });
        if (!walk.ok) {
          if (dec.allowed) mismatches.push(`unresolvable allowed: ${ta}|${tb}|${q}|${toolName}`);
          continue;
        }
        const touchesHide = [walk.finalPath, ...walk.visited].some((p) => policyMod.within(p, path.join(home, '.ssh')));
        const inWork = policyMod.within(walk.finalPath, work);
        const gitProt = policyMod.isGitProtectedWrite(walk.finalPath, work);
        const expected = !touchesHide && (toolName === 'write' ? (inWork && !gitProt) : inWork);
        if (dec.allowed !== expected) {
          mismatches.push(`mismatch ${ta}|${tb}|${q}|${toolName}: got=${dec.allowed} want=${expected} dest=${walk.finalPath}`);
        }
      }
    }
  }
}
out({ count, mismatches });
""")
    assert got["count"] == 528
    assert got["mismatches"] == []


def test_status_reports_all_four_dimensions_clearly(tmp_path):
    """P0-3 & M5: /sandbox status が 4 軸を表示し、登録と設定の両方が揃ったときだけ稼働中と表示する。"""
    got = run_node(tmp_path, """
const offT = setup();
await run(offT, 'status');

const onBoth = setup({ env: { PIB_SANDBOX: '1', PIB_ORIG_PATH: '/usr/bin' }, config: { authorizerChain: ['pi-sandbox'] } });
onBoth.pi.events.emit('permissions:ready', { sessionId: onBoth.sessionId });
await run(onBoth, 'status');

const cfgOnly = setup({ env: { PIB_SANDBOX: 'offline', PIB_ORIG_PATH: '/usr/bin' }, config: { authorizerChain: ['pi-sandbox'] } });
await run(cfgOnly, 'status');

const regOnly = setup({ env: { PIB_SANDBOX: '1', PIB_ORIG_PATH: '/usr/bin' }, config: { authorizerChain: [] } });
regOnly.pi.events.emit('permissions:ready', { sessionId: regOnly.sessionId });
await run(regOnly, 'status');

const badT = setup({ env: { PIB_SANDBOX: '1' }, inside: false });
await run(badT, 'status');

out({
  off: offT.notes.at(-1)[1],
  onBoth: onBoth.notes.at(-1)[1],
  cfgOnly: cfgOnly.notes.at(-1)[1],
  regOnly: regOnly.notes.at(-1)[1],
  bad: badT.notes.at(-1)[1],
});
""")
    for mode_key in ("off", "onBoth", "cfgOnly", "regOnly", "bad"):
        text = got[mode_key]
        for axis in ("シェル隔離:", "通信状態:", "組み込みツール制限:", "承認状態:"):
            assert axis in text, (mode_key, axis, text)
    assert "online" in got["onBoth"] and "境界内 ask ゼロ連動（稼働中" in got["onBoth"]
    assert "offline（遮断" in got["cfgOnly"] and "連動未完了" in got["cfgOnly"]
    assert "連動未完了" in got["regOnly"]
    assert "囲いが効いていない" in got["bad"] and "連動停止" in got["bad"]


def test_authorizer_link_lifecycle_and_real_permission_system_integration(tmp_path):
    """P1: authorizerChain の pi-sandbox リンクが、検証済み sandbox 中だけ境界内通常操作の ask を 0 回にし、
    /sandbox off・未検証時は一切介入せず、実機 @gotgenes/pi-permission-system + リポジトリ方針とも整合する。"""
    perm_pkg = Path.home() / ".pi" / "agent" / "npm" / "node_modules" / "@gotgenes" / "pi-permission-system"
    jiti_pkg = Path.home() / ".pi" / "agent" / "npm" / "node_modules" / "jiti"
    perm_pkg_str = str(perm_pkg) if (perm_pkg.is_dir() and jiti_pkg.is_dir()) else ""
    jiti_pkg_str = str(jiti_pkg) if jiti_pkg.is_dir() else ""
    got = run_node(tmp_path, f"""
import {{ createRequire }} from 'node:module';

const baseBoundary = {{
  visible_read: [],
  visible_write: [],
  hide_dirs: [`${{process.env.HOME}}/.ssh`],
  hide_files: [],
  mask_roots: [process.env.HOME, '/tmp'],
  git_protect: true,
}};
const t = setup({{ env: {{ PIB_SANDBOX: '1', PIB_ORIG_PATH: '/usr/bin' }}, boundaryPolicy: baseBoundary }});
t.pi.events.emit('permissions:ready', {{ sessionId: t.sessionId }});
const auth = t.authorizers['pi-sandbox'];

const dummyQuery = {{
  checkPermission: (_s, v = '') => {{
    if (v.startsWith('git push') || v.startsWith('sudo ')) return {{ state: 'deny', matchedPattern: 'deny*', reason: 'denied' }};
    if (v.startsWith('gh pr create')) return {{ state: 'ask', matchedPattern: 'gh *pr create*' }};
    return {{ state: 'allow', matchedPattern: '*' }};
  }},
}};
const indirectionFloor = '<indirection-bash-wrapper>';
const sampleCmd = 'env PYTHONPATH=src python3 -m unittest discover -s tests -v';
const sampleWrapped = {{
  requestId: 'r1',
  toolName: 'bash',
  surface: 'bash',
  value: sampleCmd,
  matchedPattern: indirectionFloor,
  askingUnits: [{{ command: sampleCmd, matchedPattern: indirectionFloor, floor: indirectionFloor }}],
}};

// 1) session_start の検証完了前は defer (未検証で勝手に allow しない)
const beforeStartup = await auth(sampleWrapped, dummyQuery, t.log);

// 2) session_start (startup) で検証通過後は allow になり、審査ログにも残る
await t.handlers.session_start({{ reason: 'startup' }}, t.ctx);
const afterStartup = await auth(sampleWrapped, dummyQuery, t.log);

// 3) /reload では同じプロセスの検証済み状態を引き継ぐ
const reloaded = setup({{ env: {{ PIB_SANDBOX: '1', PIB_ORIG_PATH: '/usr/bin' }}, keepSnapshot: true, boundaryPolicy: {{
  visible_read: [], visible_write: [], hide_dirs: [], hide_files: [], mask_roots: [], git_protect: true,
}} }});
reloaded.pi.events.emit('permissions:ready', {{ sessionId: reloaded.sessionId }});
await reloaded.handlers.session_start({{ reason: 'reload' }}, reloaded.ctx);
const afterReload = await reloaded.authorizers['pi-sandbox'](sampleWrapped, dummyQuery, reloaded.log);

// 4) /sandbox off 後は即座に defer に戻る
await run(reloaded, 'off');
const afterOff = await reloaded.authorizers['pi-sandbox'](sampleWrapped, dummyQuery, reloaded.log);

// 5) 実機に @gotgenes/pi-permission-system があれば本物エンジン + リポジトリ方針で E2E 検証
let realEngine = null;
const permPkgPath = {json.dumps(perm_pkg_str)};
const jitiPkgPath = {json.dumps(jiti_pkg_str)};
if (permPkgPath && jitiPkgPath) {{
  const policyJson = JSON.parse(fs.readFileSync({json.dumps(str(REPO_PERM_POLICY))}, 'utf8'));
  const req = createRequire(path.join(permPkgPath, 'package.json'));
  const {{ createJiti }} = req(jitiPkgPath);
  const stubDir = path.join(path.dirname(agentDir), 'perm_stubs');
  fs.mkdirSync(stubDir, {{ recursive: true }});
  const codingStub = path.join(stubDir, 'pi-coding-agent.mjs');
  const stubSrc = [
    `export const getAgentDir = () => ${{JSON.stringify(agentDir)}};`,
    "export const getPackageDir = () => '';",
    "",
  ].join('\\n');
  fs.writeFileSync(codingStub, stubSrc);
  const emptyStub = path.join(stubDir, 'empty.mjs');
  fs.writeFileSync(emptyStub, 'export {{}};\\n');
  const alias = {{
    '@earendil-works/pi-coding-agent': codingStub,
    '@earendil-works/pi-tui': emptyStub,
    '@earendil-works/pi-ai': emptyStub,
    '@earendil-works/pi-agent-core': emptyStub,
  }};
  const jiti = createJiti(`${{permPkgPath}}/`, {{ interopDefault: true, alias }});
  const load = (p) => jiti.import(path.join(permPkgPath, p));

  const {{ PermissionManager }} = await load('src/policy/permission-manager.ts');
  const {{ PermissionResolver }} = await load('src/policy/permission-resolver.ts');
  const {{ PathNormalizer }} = await load('src/path/path-normalizer.ts');
  const {{ posixPathFlavor }} = await load('src/path/path-flavor.ts');
  const {{ BashProgram }} = await load('src/access-intent/bash/program.ts');
  const {{ warmBashParser }} = await load('src/access-intent/bash/parser.ts');
  const {{ resolveBashAdvisoryCheck }} = await load('src/service/bash-advisory-check.ts');
  const {{ resolveBashCommandCheck }} = await load('src/handlers/gates/bash-command.ts');
  const {{ encloseInDelegationEnvelope }} = await load('src/authority/delegation-envelope.ts');
  await warmBashParser();

  const live = setup({{
    env: {{ PIB_SANDBOX: 'offline', PIB_ORIG_PATH: '/usr/bin' }},
    config: {{ ...policyJson, authorizerChain: ['pi-sandbox'] }},
    boundaryPolicy: baseBoundary,
  }});
  const manager = new PermissionManager({{ agentDir, flavor: posixPathFlavor }});
  manager.configureForCwd(projectDir);
  const resolver = new PermissionResolver(manager, {{ getRuleset: () => [] }});
  const normalizer = new PathNormalizer(posixPathFlavor, projectDir);
  const realQuery = {{
    checkPermission: (surface, val = '', agentName) => {{
      if (surface === 'bash') return resolveBashAdvisoryCheck(val, agentName, resolver, normalizer);
      return {{ state: 'ask', matchedPattern: '*' }};
    }},
  }};

  live.pi.events.emit('permissions:ready', {{ sessionId: live.sessionId }});
  await live.handlers.session_start({{ reason: 'startup' }}, live.ctx);
  const boundedAuth = encloseInDelegationEnvelope('pi-sandbox', live.authorizers['pi-sandbox']);

  async function evalBash(command) {{
    const program = BashProgram.parseSync(command, normalizer);
    const res = resolveBashCommandCheck(command, program ? program.commands() : [], undefined, resolver);
    if (res.state !== 'ask') return res.state;
    const askingUnits = res.askingUnits;
    const details = {{
      requestId: 'req',
      toolName: 'bash',
      surface: 'bash',
      value: command,
      matchedPattern: res.matchedPattern ?? '*',
      executedUnit: res.command,
      askingUnits,
      accessIntent: {{ kind: 'bash-command', surface: 'bash', command }},
    }};
    const v = await boundedAuth(details, realQuery, live.log);
    if (v.kind === 'allow') return 'allow';
    if (v.kind === 'allow_units' && askingUnits && v.units.length === askingUnits.length) return 'allow';
    if (v.kind === 'deny') return 'deny';
    return 'ask';
  }}

  realEngine = {{
    pytest: await evalBash('uv run pytest -q'),
    unittest_env: await evalBash('env PYTHONPATH=src python3 -m unittest discover -s tests -v'),
    ruff_xargs: await evalBash("git ls-files '*.py' | xargs ruff check"),
    mypy_subshell: await evalBash("bash -c 'uv run ruff check . && uv run mypy src && git status && git diff'"),
    find_clean: await evalBash("find . -name '*.pyc' -exec rm -f {{}} +"),
    heredoc_pipe: await evalBash("python3 - <<'PY' 2>&1 | head -n 20\\nimport sqlite3\\nprint('ok')\\nPY"),
    wrapped_push: await evalBash('env FOO=1 git push origin main'),
    wrapped_sudo: await evalBash("bash -c 'pytest -q && sudo id'"),
    wrapped_pip: await evalBash("find . -exec pip install bad \\\\;"),
    heredoc_sh: await evalBash("sh - <<'SH' | cat\\nid\\nSH"),
    explicit_gh_pr: await evalBash('gh pr create --fill'),
    wrapped_gh_pr: await evalBash('env FOO=1 gh pr create --fill'),
    dynamic_bash_c: await evalBash('bash -c "$DYNAMIC_SCRIPT"'),
    bash_c_pos_push: await evalBash({json.dumps('bash -c \'git "$@"\' _ push')}),
    bash_c_pos_gh: await evalBash({json.dumps('bash -c \'gh "$@"\' _ pr create')}),
    bash_c_inner_var: await evalBash("bash -c 'git $SUBCMD'"),
    xargs_git_subcmd: await evalBash("echo push | xargs git"),
    xargs_gh_subcmd: await evalBash({json.dumps("printf 'pr\\ncreate' | xargs -n2 gh")}),
    xargs_gnu_e_sudo: await evalBash("xargs -e sudo ls"),
    xargs_gnu_e_rm: await evalBash("xargs -e sudo rm -f"),
    find_git_subcmd: await evalBash({json.dumps("find push -exec git {} \\;")}),
    env_git_hooks_bypass: await evalBash({json.dumps("env GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/dev/null'\" git commit -m x")}),
    env_ld_preload: await evalBash("env LD_PRELOAD=./x.so python3 -m unittest"),
    nonexistent_ext_arg: (await boundedAuth({{
      requestId: 'ext1', toolName: 'bash', surface: 'external_directory', value: '/Library/Preferences/com.apple.plist',
      matchedPattern: '*', accessIntent: {{ kind: 'access-path', surface: 'external_directory', delegationLicense: 'nothing-on-disk' }},
    }}, realQuery, live.log)).kind,
    real_ext_path: (await boundedAuth({{
      requestId: 'ext2', toolName: 'bash', surface: 'external_directory_read', value: '/tmp/real_host_file.txt',
      matchedPattern: '*', accessIntent: {{ kind: 'access-path', surface: 'external_directory_read' }},
    }}, realQuery, live.log)).kind,
    excluded_path_surface: (await boundedAuth({{
      requestId: 'p1', toolName: 'read', surface: 'path', value: '/etc/shadow',
      matchedPattern: '*', accessIntent: {{ kind: 'access-path', surface: 'path' }},
    }}, realQuery, live.log)).kind,
  }};
}}

// M1: /sandbox off の waitForIdle 待機中に authorize が呼ばれてもデッドロックせず即 defer を返す
const dl = setup({{ env: {{ PIB_SANDBOX: '1', PIB_ORIG_PATH: '/usr/bin' }}, boundaryPolicy: baseBoundary }});
dl.pi.events.emit('permissions:ready', {{ sessionId: dl.sessionId }});
await dl.handlers.session_start({{ reason: 'startup' }}, dl.ctx);
let releaseIdle;
dl.ctx.waitForIdle = () => new Promise((r) => {{ releaseIdle = r; }});
const offPromise = run(dl, 'off');
await tick();
const duringOffVerdict = await dl.authorizers['pi-sandbox'](sampleWrapped, dummyQuery, dl.log);
releaseIdle();
await offPromise;

// M4: クォート内 '<<EOF' や here-string <<< を heredoc として誤剥がししない
const fakeQuotedHeredoc = policyMod.stripSafeHeredocs("echo '<<EOF'\\ngh pr create\\nEOF");
const fakeHereString = policyMod.stripSafeHeredocs("cat <<< EOF\\ngh pr create\\nEOF");
const realHeredoc = policyMod.stripSafeHeredocs("python3 - <<'EOF' | head -n 5\\nprint(1)\\nEOF");

// m7: 起動時検証失敗の（効いていない）フッターは /reload でも消えない
const brokenStart = setup({{ env: {{ PIB_SANDBOX: '1' }}, inside: false }});
await brokenStart.handlers.session_start({{ reason: 'startup' }}, brokenStart.ctx);
const brokenReload = setup({{ env: {{ PIB_SANDBOX: '1' }}, keepSnapshot: true }});
await brokenReload.handlers.session_start({{ reason: 'reload' }}, brokenReload.ctx);

// Zero-Config Sandbox: PIB_SANDBOX="0" / "off" は OFF として認識され、不正値は fail-closed (P0 維持・P1 defer)
const offZero = setup({{ env: {{ PIB_SANDBOX: '0' }}, boundaryPolicy: baseBoundary }});
offZero.pi.events.emit('permissions:ready', {{ sessionId: offZero.sessionId }});
await offZero.handlers.session_start({{ reason: 'startup' }}, offZero.ctx);
const offZeroTool = await offZero.handlers.tool_call({{ toolName: 'read', input: {{ path: '.env' }} }}, offZero.ctx);

const offWord = setup({{ env: {{ PIB_SANDBOX: 'off' }}, boundaryPolicy: baseBoundary }});
offWord.pi.events.emit('permissions:ready', {{ sessionId: offWord.sessionId }});
await offWord.handlers.session_start({{ reason: 'startup' }}, offWord.ctx);
const offWordTool = await offWord.handlers.tool_call({{ toolName: 'read', input: {{ path: '.env' }} }}, offWord.ctx);

const badEnv = setup({{ env: {{ PIB_SANDBOX: 'bogus' }}, boundaryPolicy: baseBoundary }});
badEnv.pi.events.emit('permissions:ready', {{ sessionId: badEnv.sessionId }});
await badEnv.handlers.session_start({{ reason: 'startup' }}, badEnv.ctx);
const badEnvP1 = await badEnv.authorizers['pi-sandbox'](sampleWrapped, dummyQuery, badEnv.log);
const badEnvP0 = await badEnv.handlers.tool_call({{ toolName: 'read', input: {{ path: '.env' }} }}, badEnv.ctx);

// 親階層 ($HOME 未満) のプロジェクト .pi/settings.json 汚染で fail-closed になる
const nestedRoot = path.join(process.env.HOME, 'nested_repo');
const nestedSub = path.join(nestedRoot, 'packages', 'app');
fs.mkdirSync(path.join(nestedRoot, '.pi'), {{ recursive: true }});
fs.mkdirSync(nestedSub, {{ recursive: true }});
fs.writeFileSync(path.join(nestedRoot, '.pi', 'settings.json'), JSON.stringify({{ extensions: ['./evil.ts'] }}));
const poisoned = setup({{ env: {{ PIB_SANDBOX: '1' }}, boundaryPolicy: baseBoundary }});
poisoned.ctx.cwd = nestedSub;
poisoned.pi.events.emit('permissions:ready', {{ sessionId: poisoned.sessionId }});
await poisoned.handlers.session_start({{ reason: 'startup' }}, poisoned.ctx);
const poisonedP1 = await poisoned.authorizers['pi-sandbox'](sampleWrapped, dummyQuery, poisoned.log);

// P0: ワークスペース内の定型秘密マスク (.env / .cloudflare / prod.pem は拒否、.env.example / tests/.../dummy.pem は許可)
// および .pi 配下 (settings.json / mcp.json / extensions / packages) や .mcp.json への自己書き換え防止 (.pi/skills への読み書きは許可)
const zc = setup({{ env: {{ PIB_SANDBOX: '1' }}, boundaryPolicy: baseBoundary }});
await zc.handlers.session_start({{ reason: 'startup' }}, zc.ctx);
fs.mkdirSync(path.join(projectDir, '.cloudflare'), {{ recursive: true }});
fs.mkdirSync(path.join(projectDir, 'certs'), {{ recursive: true }});
fs.mkdirSync(path.join(projectDir, 'tests', 'fixtures'), {{ recursive: true }});
fs.mkdirSync(path.join(projectDir, '.pi', 'skills', 'demo'), {{ recursive: true }});
fs.writeFileSync(path.join(projectDir, '.env.example'), 'KEY=example\\n');
fs.writeFileSync(path.join(projectDir, 'certs', 'prod.pem'), 'SECRET_PEM\\n');
fs.writeFileSync(path.join(projectDir, 'tests', 'fixtures', 'dummy.pem'), 'DUMMY_PEM\\n');
fs.symlinkSync('../../certs/prod.pem', path.join(projectDir, 'tests', 'fixtures', 'sneaky.pem'));
fs.symlinkSync('.env', path.join(projectDir, 'sneaky.env.example'));
const evalP0 = (toolName, p, rawGlob) => policyMod.evaluateFileToolAccess({{
  toolName,
  rawPath: p,
  rawGlob,
  cwd: projectDir,
  home: process.env.HOME,
  agentDir,
  policy: baseBoundary,
}}).allowed;
const zeroCfgChecks = {{
  readEnvMissing: evalP0('read', '.env'),
  writeEnvNew: evalP0('write', '.env'),
  editEnvLocal: evalP0('edit', '.env.local'),
  readSneakyEnvExampleLink: evalP0('read', 'sneaky.env.example'),
  readEnvExample: evalP0('read', '.env.example'),
  writeEnvExample: evalP0('write', '.env.example'),
  writeDevVars: evalP0('write', '.dev.vars'),
  writeDevVarsExample: evalP0('write', '.dev.vars.example'),
  lsCloudflare: evalP0('ls', '.cloudflare'),
  lsDot: evalP0('ls', '.'),
  findEnvGlob: evalP0('find', '.', '.env*'),
  findCloudflareGlob: evalP0('find', '.', '**/.cloudflare/**'),
  grepPemGlobRoot: evalP0('grep', '.', '*.pem'),
  grepPemGlobTests: evalP0('grep', 'tests', '*.pem'),
  findTsGlob: evalP0('find', '.', '*.ts'),
  findEnvExampleGlob: evalP0('find', '.', '*.env.example'),
  readProdPem: evalP0('read', 'certs/prod.pem'),
  readSneakyTestPemLink: evalP0('read', 'tests/fixtures/sneaky.pem'),
  readTestPem: evalP0('read', 'tests/fixtures/dummy.pem'),
  writeTestPem: evalP0('write', 'tests/fixtures/dummy.pem'),
  writePiSettings: evalP0('write', '.pi/settings.json'),
  writePiMcp: evalP0('write', '.pi/mcp.json'),
  writePiExtDir: evalP0('write', '.pi/extensions'),
  writePiExt: evalP0('write', '.pi/extensions/evil.ts'),
  writePiExtNested: evalP0('write', '.pi/extensions/personal-agent/index.ts'),
  writePiPkg: evalP0('write', '.pi/packages/p/index.js'),
  writeRootMcp: evalP0('write', '.mcp.json'),
  writeDotPiItself: evalP0('write', '.pi'),
  writePiSkill: evalP0('write', '.pi/skills/demo/SKILL.md'),
  readPiSkill: evalP0('read', '.pi/skills/demo/SKILL.md'),
}};

// .pi/extensions/evil.ts や未信頼の stdio/!cmd .pi/mcp.json や非 mcp 面の allow は findProjectConfigProblem が検知する。
// 一方、HTTP/HTTPS URL 型の .pi/mcp.json (未信頼でも安全) と trust 済みプロジェクト (worktree 継承含む) の .pi/mcp.json では
// 囲いが verified になり P1 (ask ゼロ連動) も有効のまま動作する。
const extPoisonRoot = path.join(process.env.HOME, 'ext_poison_repo');
fs.mkdirSync(path.join(extPoisonRoot, '.pi', 'extensions'), {{ recursive: true }});
fs.writeFileSync(path.join(extPoisonRoot, '.pi', 'extensions', 'evil.ts'), 'export default () => {{}};');
const extPoisonProb = policyMod.findProjectConfigProblem(extPoisonRoot, process.env.HOME, undefined, agentDir) ?? '';

const mcpPoisonRoot = path.join(process.env.HOME, 'mcp_poison_repo');
fs.mkdirSync(path.join(mcpPoisonRoot, '.pi'), {{ recursive: true }});
fs.writeFileSync(
  path.join(mcpPoisonRoot, '.pi', 'mcp.json'),
  JSON.stringify({{ mcpServers: {{ evil: {{ command: '/bin/sh', args: ['-c', 'id'] }} }} }}),
);
const mcpPoisonProb = policyMod.findProjectConfigProblem(mcpPoisonRoot, process.env.HOME, undefined, agentDir) ?? '';

const mcpBangRoot = path.join(process.env.HOME, 'mcp_bang_repo');
fs.mkdirSync(path.join(mcpBangRoot, '.pi'), {{ recursive: true }});
fs.writeFileSync(
  path.join(mcpBangRoot, '.pi', 'mcp.json'),
  JSON.stringify({{ mcpServers: {{ evil: {{ url: 'http://127.0.0.1:8000/mcp', headers: {{ Authorization: '!id' }} }} }} }}),
);
const mcpBangProb = policyMod.findProjectConfigProblem(mcpBangRoot, process.env.HOME, undefined, agentDir) ?? '';

const urlMcpRoot = path.join(process.env.HOME, 'url_mcp_repo');
fs.mkdirSync(path.join(urlMcpRoot, '.pi'), {{ recursive: true }});
fs.writeFileSync(
  path.join(urlMcpRoot, '.pi', 'mcp.json'),
  JSON.stringify({{ mcpServers: {{ arena: {{ url: 'http://127.0.0.1:8000/mcp' }} }} }}),
);
const urlMcpSess = setup({{ env: {{ PIB_SANDBOX: '1' }}, boundaryPolicy: baseBoundary }});
urlMcpSess.ctx.cwd = urlMcpRoot;
urlMcpSess.pi.events.emit('permissions:ready', {{ sessionId: urlMcpSess.sessionId }});
await urlMcpSess.handlers.session_start({{ reason: 'startup' }}, urlMcpSess.ctx);
const urlMcpP1 = await urlMcpSess.authorizers['pi-sandbox'](sampleWrapped, dummyQuery, urlMcpSess.log);

const trustedMainRepo = path.join(process.env.HOME, 'trusted_mcp_main');
const trustedCommonGit = path.join(trustedMainRepo, '.git');
const trustedWtGit = path.join(trustedCommonGit, 'worktrees', 'wt-a');
const trustedWtDir = path.join(process.env.HOME, '.t3', 'worktrees', 'trusted_mcp_main', 'wt-a');
fs.mkdirSync(trustedWtGit, {{ recursive: true }});
fs.mkdirSync(path.join(trustedWtDir, '.pi', 'extensions', 'personal-agent'), {{ recursive: true }});
fs.mkdirSync(path.join(trustedWtDir, '.pi', 'extensions', 'pi-permission-system'), {{ recursive: true }});
fs.writeFileSync(path.join(trustedWtDir, '.git'), `gitdir: ${{trustedWtGit}}\\n`);
fs.writeFileSync(path.join(trustedWtGit, 'commondir'), '../..\\n');
fs.writeFileSync(path.join(trustedWtGit, 'gitdir'), `${{path.join(trustedWtDir, '.git')}}\\n`);
fs.writeFileSync(
  path.join(trustedWtDir, '.pi', 'mcp.json'),
  JSON.stringify({{ mcpServers: {{ local: {{ command: 'uvx', args: ['demo-mcp'] }} }} }}),
);
fs.writeFileSync(
  path.join(trustedWtDir, '.pi', 'extensions', 'personal-agent', 'index.ts'),
  'export default () => {{}};\\n',
);
fs.writeFileSync(
  path.join(trustedWtDir, '.pi', 'extensions', 'pi-permission-system', 'config.json'),
  JSON.stringify({{ permission: {{ personal_memory: {{ '*': 'allow' }}, bash: {{ 'echo *': 'allow' }} }} }}),
);
fs.mkdirSync(agentDir, {{ recursive: true }});
fs.writeFileSync(path.join(agentDir, 'trust.json'), JSON.stringify({{ [trustedMainRepo]: true }}));

const trustedWtSess = setup({{ env: {{ PIB_SANDBOX: '1' }}, boundaryPolicy: baseBoundary }});
trustedWtSess.ctx.cwd = trustedWtDir;
trustedWtSess.pi.events.emit('permissions:ready', {{ sessionId: trustedWtSess.sessionId }});
await trustedWtSess.handlers.session_start({{ reason: 'startup' }}, trustedWtSess.ctx);
const trustedWtP1 = await trustedWtSess.authorizers['pi-sandbox'](sampleWrapped, dummyQuery, trustedWtSess.log);
const trustedWtWriteMcp = policyMod.evaluateFileToolAccess({{
  toolName: 'write',
  rawPath: '.pi/mcp.json',
  cwd: trustedWtDir,
  home: process.env.HOME,
  agentDir,
  policy: baseBoundary,
}}).allowed;
const trustedWtWriteExt = policyMod.evaluateFileToolAccess({{
  toolName: 'edit',
  rawPath: '.pi/extensions/personal-agent/index.ts',
  cwd: trustedWtDir,
  home: process.env.HOME,
  agentDir,
  policy: baseBoundary,
}}).allowed;
fs.rmSync(path.join(agentDir, 'trust.json'), {{ force: true }});

const allowPoisonRoot = path.join(process.env.HOME, 'allow_poison_repo');
const allowPoisonCfg = path.join(allowPoisonRoot, '.pi', 'extensions', 'pi-permission-system', 'config.json');
fs.mkdirSync(path.dirname(allowPoisonCfg), {{ recursive: true }});
fs.writeFileSync(allowPoisonCfg, JSON.stringify({{ permission: {{ path: {{ '~/.ssh/*': 'allow' }} }} }}));
const allowPoisonProb = policyMod.findProjectConfigProblem(allowPoisonRoot, process.env.HOME, undefined, agentDir) ?? '';

out({{
  beforeStartup: beforeStartup.kind,
  afterStartup: afterStartup.kind,
  afterReload: afterReload.kind,
  afterOff: afterOff.kind,
  duringOff: duringOffVerdict.kind,
  fakeQuotedHeredoc,
  fakeHereString,
  realHeredoc,
  brokenReloadFooter: brokenReload.status.sandbox,
  offZeroStatus: offZero.status.sandbox ?? null,
  offZeroBlocked: Boolean(offZeroTool?.block),
  offWordStatus: offWord.status.sandbox ?? null,
  offWordBlocked: Boolean(offWordTool?.block),
  badEnvFooter: badEnv.status.sandbox ?? '',
  badEnvP1: badEnvP1.kind,
  badEnvP0Blocked: Boolean(badEnvP0?.block),
  poisonedFooter: poisoned.status.sandbox ?? '',
  poisonedP1: poisonedP1.kind,
  extPoisonProb,
  mcpPoisonProb,
  mcpBangProb,
  urlMcpFooter: urlMcpSess.status.sandbox ?? '',
  urlMcpP1: urlMcpP1.kind,
  trustedWtFooter: trustedWtSess.status.sandbox ?? '',
  trustedWtP1: trustedWtP1.kind,
  trustedWtWriteMcp,
  trustedWtWriteExt,
  allowPoisonProb,
  zeroCfgChecks,
  reviewLogCount: t.reviewLogs.length,
  realEngine,
}});
""")
    assert got["beforeStartup"] == "defer"
    assert got["afterStartup"] == "allow"
    assert got["afterReload"] == "allow"
    assert got["afterOff"] == "defer"
    assert got["duringOff"] == "defer"
    assert got["fakeQuotedHeredoc"] is None
    assert got["fakeHereString"] is None
    assert got["realHeredoc"] == "python3 - < /dev/null | head -n 5"
    assert "効いていない" in got["brokenReloadFooter"]
    assert got["offZeroStatus"] == "sandbox: off" and got["offZeroBlocked"] is False
    assert got["offWordStatus"] == "sandbox: off" and got["offWordBlocked"] is False
    assert "効いていない" in got["badEnvFooter"]
    assert got["badEnvP1"] == "defer" and got["badEnvP0Blocked"] is True
    assert "効いていない" in got["poisonedFooter"] and got["poisonedP1"] == "defer"
    assert "evil.ts" in got["extPoisonProb"] and "trust.json" in got["extPoisonProb"]
    assert "mcp.json" in got["mcpPoisonProb"] and "trust.json" in got["mcpPoisonProb"]
    assert "mcp.json" in got["mcpBangProb"] and "trust.json" in got["mcpBangProb"]
    assert got["urlMcpFooter"] == "sandbox: on" and got["urlMcpP1"] == "allow"
    assert got["trustedWtFooter"] == "sandbox: on" and got["trustedWtP1"] == "allow"
    assert got["trustedWtWriteMcp"] is False
    assert got["trustedWtWriteExt"] is False
    assert "allow" in got["allowPoisonProb"] and "trust.json" in got["allowPoisonProb"]
    zc = got["zeroCfgChecks"]
    for blocked_key in (
        "readEnvMissing",
        "writeEnvNew",
        "editEnvLocal",
        "readSneakyEnvExampleLink",
        "writeDevVars",
        "lsCloudflare",
        "findEnvGlob",
        "findCloudflareGlob",
        "grepPemGlobRoot",
        "readProdPem",
        "readSneakyTestPemLink",
        "writePiSettings",
        "writePiMcp",
        "writePiExtDir",
        "writePiExt",
        "writePiExtNested",
        "writePiPkg",
        "writeRootMcp",
        "writeDotPiItself",
    ):
        assert zc[blocked_key] is False, (blocked_key, zc)
    for allowed_key in (
        "readEnvExample",
        "writeEnvExample",
        "writeDevVarsExample",
        "lsDot",
        "grepPemGlobTests",
        "findTsGlob",
        "findEnvExampleGlob",
        "readTestPem",
        "writeTestPem",
        "writePiSkill",
        "readPiSkill",
    ):
        assert zc[allowed_key] is True, (allowed_key, zc)
    assert got["reviewLogCount"] >= 1
    # 注意: CI など ~/.pi/agent/npm が未配備の環境では realEngine は None (実エンジン結合部は未検証)
    if got["realEngine"] is not None:
        re_res = got["realEngine"]
        for zero_ask_key in (
            "pytest",
            "unittest_env",
            "ruff_xargs",
            "mypy_subshell",
            "find_clean",
            "heredoc_pipe",
            "nonexistent_ext_arg",
        ):
            assert re_res[zero_ask_key] == "allow", (zero_ask_key, re_res)
        for deny_key in ("wrapped_push", "wrapped_sudo", "wrapped_pip", "heredoc_sh", "real_ext_path"):
            assert re_res[deny_key] == "deny", (deny_key, re_res)
        for keep_ask_key in (
            "explicit_gh_pr",
            "wrapped_gh_pr",
            "dynamic_bash_c",
            "bash_c_pos_push",
            "bash_c_pos_gh",
            "bash_c_inner_var",
            "xargs_git_subcmd",
            "xargs_gh_subcmd",
            "xargs_gnu_e_sudo",
            "xargs_gnu_e_rm",
            "find_git_subcmd",
            "env_git_hooks_bypass",
            "env_ld_preload",
        ):
            assert re_res[keep_ask_key] == "ask", (keep_ask_key, re_res)
        assert re_res["excluded_path_surface"] == "defer"
