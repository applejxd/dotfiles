/**
 * pi-sandbox-toggle: コマンド実行の囲い (pib) の切り替え `/sandbox` と、組み込みファイルツール境界・権限連携。
 * このリポジトリだけが配る自作 (撤去の条件は docs/adr/0040-pi-sandbox-session-toggle.md)。
 *
 * 1. `/sandbox [on|offline|off|status]`: pi プロセスの PIB_SANDBOX を切り替え、試し実行で囲いの実効を確かめる。
 *    モデルが呼べる道具は登録しない。
 * 2. 組み込みファイルツール境界ガード (`tool_call`): read/write/edit/grep/find/ls は bwrap の外で動くため、
 *    PIB_SANDBOX 有効中は作業ディレクトリ・visible・hide・/proc・.git の境界 (dangling symlink 含む) を強制する。
 * 3. 権限連携 (`authorizerChain: ["pi-sandbox"]`): 全体の auto-approve は常時化せず、囲いが検証済みの間だけ
 *    境界内の合成 bash フロアと非実在パス引数 (nothing-on-disk) の ask を自動許可し、外部実在パスの ask は拒否する。
 * see docs/spec/sandbox/pi-sandbox-runner.md, docs/adr/0040-pi-sandbox-session-toggle.md
 */
import { readFileSync } from "node:fs";
import { isAbsolute, normalize } from "node:path";
import {
  createLocalBashOperations,
  type ExtensionAPI,
  type ExtensionCommandContext,
  type ExtensionContext,
} from "@earendil-works/pi-coding-agent";
import {
  type BoundaryPolicyLoader,
  decideSandboxAsk,
  evaluateFileToolAccess,
  FILE_TOOLS,
  findProjectConfigProblem,
  loadBoundaryPolicyFromRunner,
  parseSandboxEnv,
  type PermissionQueryLike,
  type PromptDetailsLike,
  type SandboxMode,
  type SandboxVerdict,
  walkKernelPath,
} from "./policy.ts";

type Mode = SandboxMode;

export interface SandboxExtensionDeps {
  loadBoundaryPolicy?: BoundaryPolicyLoader;
}

const SANDBOX_ENV = "PIB_SANDBOX";
// pib だけが立てる変数 (囲いの外の pi に渡る)。pib で起動したかの印
const PIB_MARK_ENV = "PIB_ORIG_PATH";
const STATUS_KEY = "sandbox";
const AUTHORIZER_NAME = "pi-sandbox";
const PERMISSIONS_READY_CHANNEL = "permissions:ready";
const SESSION_SERVICES_KEY = Symbol.for("@gotgenes/pi-permission-system:session-services");
const VERIFIED_SNAPSHOT_KEY = Symbol.for("pi-sandbox-toggle:verified-snapshot");

// 囲いの内側だけで、runner が MISE_STATE_DIR をこの値にする。囲いが実際に効いているかの試し実行の印
const INSIDE_STATE_DIR = "/tmp/pib-mise-state";
const PROBE_MARK = "PIB-PROBE:";
const PROBE_COMMAND = "printf 'PIB-PROBE:%s\\n' \"${MISE_STATE_DIR-}\"";
const PROBE_TIMEOUT_SECONDS = 15;
const ARGUMENTS = ["on", "offline", "off", "status"];
const USAGE = "/sandbox [on|offline|off|status]（引数なしは on と off の切り替え）";
const AUTO_APPROVE_HINT =
  "全体の自動承認（auto-approve）は連動しない。必要なら /permission-system:auto-approve on|off または /permission-system で切り替える";

interface AuthorizerLogLike {
  review(event: string, details?: Record<string, unknown>): void;
  debug(event: string, details?: Record<string, unknown>): void;
}

interface PermissionsServiceLike {
  registerAuthorizer?(
    name: string,
    authorize: (
      details: PromptDetailsLike,
      query: PermissionQueryLike,
      log: AuthorizerLogLike,
    ) => SandboxVerdict | Promise<SandboxVerdict>,
  ): () => void;
}

interface VerifiedSnapshot {
  mode: Mode;
  shellPath: string | undefined;
  verified: boolean;
  unverified?: string;
}

function currentMode(): Mode {
  const parsed = parseSandboxEnv(process.env[SANDBOX_ENV]);
  if (!parsed.ok) return "on"; // 不正な値は P0 ファイルガードを fail-closed (有効) に保つ
  return parsed.mode;
}

function sandboxEnvProblem(): string | undefined {
  const parsed = parseSandboxEnv(process.env[SANDBOX_ENV]);
  return parsed.ok ? undefined : `PIB_SANDBOX の値が不正です (${parsed.raw})`;
}

function applyMode(mode: Mode): void {
  if (mode === "off") delete process.env[SANDBOX_ENV];
  else process.env[SANDBOX_ENV] = mode === "offline" ? "offline" : "1";
}

function label(mode: Mode): string {
  return mode === "off" ? "sandbox: off" : mode === "offline" ? "sandbox: offline" : "sandbox: on";
}

function canonicalHome(): string | undefined {
  const home = process.env.HOME;
  if (!home || !isAbsolute(home) || normalize(home) !== home || (home.length > 1 && home.endsWith("/"))) {
    return undefined;
  }
  return home;
}

function resolveAgentDir(home: string): string {
  const raw = process.env.PI_CODING_AGENT_DIR || process.env.PI_AGENT_DIR;
  if (!raw) return `${home}/.pi/agent`;
  if (raw === "~") return home;
  if (raw.startsWith("~/")) return `${home}/${raw.slice(2)}`;
  return raw;
}

// pib が受け付けるのは、配備した pib-shell の絶対パスそのもの (~/ の略記は可)。HOME は食い違いようのない表記だけ
function expectedShellPath(): string | undefined {
  const home = canonicalHome();
  return home ? `${home}/.local/bin/pib-shell` : undefined;
}

function shellPathProblem(pi: ExtensionAPI, cwd?: string, options?: { ignoreEnv?: boolean }): string | undefined {
  if (!options?.ignoreEnv) {
    const envProb = sandboxEnvProblem();
    if (envProb) return envProb;
  }
  const home = canonicalHome();
  const want = expectedShellPath();
  if (!home || !want) return "HOME が正規の絶対パスではないため、pib-shell の場所を決められない";
  const settings = pi.getSettings() as { shellPath?: string; shellCommandPrefix?: unknown };
  const got = settings.shellPath;
  if (got !== want && got !== "~/.local/bin/pib-shell") {
    return `settings.json の shellPath が pib-shell (${want}) ではない（現在: ${got ?? "未設定"}）`;
  }
  if (settings.shellCommandPrefix !== undefined) {
    return "settings.json に shellCommandPrefix が設定されているため、囲いを検証できない";
  }
  if (cwd) {
    const projProb = findProjectConfigProblem(cwd, home, undefined, resolveAgentDir(home));
    if (projProb) return projProb;
  }
  return undefined;
}

function hasSandboxAuthorizerInConfig(agentDir: string): boolean {
  try {
    const raw = readFileSync(`${agentDir}/extensions/pi-permission-system/config.json`, "utf8").replace(/^\uFEFF/, "");
    const parsed = JSON.parse(raw) as { authorizerChain?: unknown };
    return Array.isArray(parsed?.authorizerChain) && parsed.authorizerChain.includes(AUTHORIZER_NAME);
  } catch {
    return false;
  }
}

function tail(text: string): string {
  const trimmed = text.trim();
  return trimmed.length > 300 ? `…${trimmed.slice(-300)}` : trimmed;
}

// pi の bash と同じ経路 (shellPath・起動時の環境変数) で、囲いの内側の印が見えるかを確かめる
async function probe(pi: ExtensionAPI, ctx: ExtensionContext): Promise<{ ok: boolean; detail: string }> {
  const chunks: Buffer[] = [];
  try {
    const ops = createLocalBashOperations({ shellPath: pi.getSettings().shellPath });
    const { exitCode } = await ops.exec(PROBE_COMMAND, ctx.cwd, {
      onData: (data: Buffer) => chunks.push(data),
      timeout: PROBE_TIMEOUT_SECONDS,
    });
    const out = Buffer.concat(chunks).toString("utf8");
    const inside = out.split("\n").some((line) => line.trim() === PROBE_MARK + INSIDE_STATE_DIR);
    if (exitCode === 0 && inside) return { ok: true, detail: "" };
    return { ok: false, detail: tail(out) || `終了コード ${exitCode}` };
  } catch (error) {
    return { ok: false, detail: error instanceof Error ? error.message : String(error) };
  }
}

// 切り替えの途中 (確認・idle 待ち・試し実行) に、別の /sandbox が割り込むと、状態と表示が食い違う。
// 1 つずつにする (pi のプロセスで共有する)。/sandbox は、取れなければ断る。起動時の確認は、取れるまで待つ
const LOCK = Symbol.for("pi-sandbox-toggle:lock");
type Lock = { busy: boolean; waiters: Array<() => void> };

function lockState(): Lock {
  const shared = globalThis as unknown as Record<symbol, Lock | undefined>;
  return (shared[LOCK] ??= { busy: false, waiters: [] });
}

function tryLock(): boolean {
  const lock = lockState();
  if (lock.busy) return false;
  lock.busy = true;
  return true;
}

async function lockWait(): Promise<void> {
  while (!tryLock()) await new Promise<void>((resolve) => lockState().waiters.push(resolve));
}

function unlock(): void {
  const lock = lockState();
  lock.busy = false;
  lock.waiters.shift()?.();
}

function readVerifiedSnapshot(): VerifiedSnapshot | undefined {
  return (globalThis as Record<symbol, VerifiedSnapshot | undefined>)[VERIFIED_SNAPSHOT_KEY];
}

function writeVerifiedSnapshot(snap: VerifiedSnapshot | undefined): void {
  const store = globalThis as Record<symbol, VerifiedSnapshot | undefined>;
  if (snap) store[VERIFIED_SNAPSHOT_KEY] = snap;
  else delete store[VERIFIED_SNAPSHOT_KEY];
}

function resolvePermissionsService(sessionId: string): PermissionsServiceLike | undefined {
  const map = (globalThis as Record<symbol, unknown>)[SESSION_SERVICES_KEY] as
    | Map<string, PermissionsServiceLike>
    | undefined;
  return map?.get(sessionId);
}

export default function (pi: ExtensionAPI, deps?: SandboxExtensionDeps): void {
  if (process.platform !== "linux") return; // 囲い (bwrap) は Linux 専用

  const loadBoundaryPolicy = deps?.loadBoundaryPolicy ?? loadBoundaryPolicyFromRunner;
  // 起動時に、囲いが効いていると確かめられなかったときの表示 (囲いを切り替えるまで残す)
  let unverified: string | undefined;
  let verified = false;
  let authorizerRegistered = false;
  let disposeAuthorizer: (() => void) | undefined;
  let startupPending: Promise<void> | undefined;
  let latestCwd = process.cwd();

  const saveSnapshot = (mode: Mode) => {
    if (mode === "off" && !unverified) {
      writeVerifiedSnapshot(undefined);
      return;
    }
    writeVerifiedSnapshot({
      mode,
      shellPath: pi.getSettings().shellPath,
      verified,
      unverified,
    });
  };

  const markVerified = (mode: Mode) => {
    unverified = undefined;
    verified = mode !== "off";
    saveSnapshot(mode);
  };

  const markUnverified = (banner?: string) => {
    verified = false;
    if (banner !== undefined) unverified = banner;
    saveSnapshot(currentMode());
  };

  const show = (ctx: ExtensionContext) => {
    latestCwd = ctx.cwd;
    if (ctx.hasUI) {
      ctx.ui.setStatus(STATUS_KEY, unverified ? `${label(currentMode())}（${unverified}）` : label(currentMode()));
    }
  };
  const say = (ctx: ExtensionContext, message: string, level: "info" | "warning" | "error" = "info") => {
    if (ctx.hasUI) ctx.ui.notify(message, level);
  };

  // pib と同じ検査 (shellPath・HOME・プロジェクト .pi 設定) と、囲いの内側の印の試し実行
  async function verify(ctx: ExtensionContext): Promise<{ ok: boolean; detail: string }> {
    const problem = shellPathProblem(pi, ctx.cwd);
    if (problem) return { ok: false, detail: problem };
    return probe(pi, ctx);
  }

  async function enable(mode: "on" | "offline", ctx: ExtensionContext): Promise<void> {
    const problem = shellPathProblem(pi, ctx.cwd, { ignoreEnv: true });
    if (problem) {
      say(ctx, `囲いを入れられない: ${problem}`, "error");
      return;
    }
    const before = currentMode();
    applyMode(mode);
    const result = await probe(pi, ctx);
    if (!result.ok) {
      applyMode(before); // 効いていない囲いを、効いているものとして残さない
      if (before === "off") markUnverified();
      show(ctx);
      say(ctx, `囲いが効かないため、切り替えなかった (${label(before)} のまま): ${result.detail}`, "error");
      return;
    }
    markVerified(mode);
    show(ctx);
    const notes = [
      "次のコマンドから囲いの内側で動く。すでに動いている背景ジョブ・子エージェントは、起動時の状態のまま",
      AUTO_APPROVE_HINT,
    ];
    if (!(PIB_MARK_ENV in process.env)) {
      notes.push("素の pi から入れた囲い。pib の起動時の検査 (--no-approve など) は通っていない。確実に守るなら pib で起動する");
    }
    say(ctx, `${label(mode)}\n${notes.join("\n")}`, "info");
  }

  async function disable(ctx: ExtensionCommandContext): Promise<void> {
    if (!ctx.hasUI) {
      say(ctx, "囲いを外す確認ができない (UI が無い) ため、切り替えなかった", "error");
      return;
    }
    const ok = await ctx.ui.confirm(
      "囲いを外す",
      "このあとのコマンドは、囲いなしで実行される（ホーム・認証・docker・Windows 側の実行ファイルが見える）。auto-approve が ON のままだと囲いなしの自動承認になるため、別途 /permission-system:auto-approve off で切る。外すか？",
    );
    if (!ok) {
      say(ctx, `${label(currentMode())} のまま`, "info");
      return;
    }
    await ctx.waitForIdle();
    applyMode("off");
    unverified = undefined;
    verified = false;
    writeVerifiedSnapshot(undefined);
    show(ctx);
    say(
      ctx,
      `${label("off")}\n次のコマンドから囲いなし。すでに動いている背景ジョブ・子エージェントは、起動時の状態のまま\nauto-approve が ON の場合は /permission-system:auto-approve off で手動解除する`,
      "warning",
    );
  }

  async function report(ctx: ExtensionContext): Promise<void> {
    const mode = currentMode();
    const home = canonicalHome();
    const agentDir = home ? resolveAgentDir(home) : undefined;
    const chainConfigured = agentDir ? hasSandboxAuthorizerInConfig(agentDir) : false;
    const lines = [label(mode)];
    let level: "info" | "warning" | "error" = "info";

    if (mode === "off") {
      lines.push("シェル隔離: 無効（コマンドは囲いなしで実行される）");
      lines.push("通信状態: online（囲いなし・制限なし）");
      lines.push("組み込みツール制限: 通常ポリシーのみ（path / path_write deny と external_directory ask）");
      lines.push(`承認状態: 通常確認（${AUTO_APPROVE_HINT}）`);
    } else {
      const result = await verify(ctx);
      if (result.ok) {
        const plainPiNote = PIB_MARK_ENV in process.env ? "" : " ※素の pi から有効化（--no-approve 等の起動検査なし）";
        lines.push(`シェル隔離: 有効（囲いの内側で動くことを確認した: bash / bg_run / ! / 子 bash）${plainPiNote}`);
      } else {
        lines.push(`シェル隔離: 囲いが効いていない: ${result.detail}`);
        level = "error";
      }
      lines.push(
        mode === "offline"
          ? "通信状態: offline（遮断: --unshare-net）"
          : "通信状態: online（通信可 — 遮断は /sandbox offline）",
      );
      lines.push(
        "組み込みツール制限: 有効（read / write / edit / grep / find / ls は bwrap 外で動くが、作業ディレクトリ外・秘密・/proc・dangling symlink を拒否）",
      );
      if (!result.ok) {
        lines.push(`承認状態: 連動停止（シェル隔離を確認できないため defer。${AUTO_APPROVE_HINT}）`);
      } else if (authorizerRegistered && chainConfigured) {
        lines.push(
          `承認状態: 境界内 ask ゼロ連動（稼働中: config.json の authorizerChain と登録の両方を確認 ※config.local.json 等の上書きは未参照。${AUTO_APPROVE_HINT}）`,
        );
      } else if (authorizerRegistered && !chainConfigured) {
        lines.push(
          `承認状態: 連動未完了（pi-sandbox は登録済みだが config.json の authorizerChain に未設定 — chezmoi apply が必要。${AUTO_APPROVE_HINT}）`,
        );
      } else if (!authorizerRegistered && chainConfigured) {
        lines.push(
          `承認状態: 連動未完了（config.json に設定済みだが pi-permission-system へ未登録。${AUTO_APPROVE_HINT}）`,
        );
      } else {
        lines.push(`承認状態: 通常確認（authorizerChain: pi-sandbox 未設定・未登録。${AUTO_APPROVE_HINT}）`);
      }
    }
    say(ctx, lines.join("\n"), level);
  }

  async function handle(arg: string, ctx: ExtensionCommandContext): Promise<void> {
    if (arg === "") {
      if (currentMode() === "off") await enable("on", ctx);
      else await disable(ctx);
    } else if (arg === "on" || arg === "offline") {
      await enable(arg, ctx);
    } else if (arg === "off") {
      if (currentMode() !== "off") {
        await disable(ctx);
      } else {
        say(ctx, `${label("off")} のまま\n${AUTO_APPROVE_HINT}`, "info");
      }
    } else if (arg === "status") {
      await report(ctx);
    } else {
      say(ctx, `使い方: ${USAGE}`, "warning");
    }
  }

  pi.registerCommand("sandbox", {
    description: "コマンド実行の囲いを切り替える（/sandbox [on|offline|off|status]。引数なしは on と off の切り替え）",
    getArgumentCompletions: (prefix: string) => {
      const items = ARGUMENTS.filter((name) => name.startsWith(prefix)).map((name) => ({ value: name, label: name }));
      return items.length > 0 ? items : null;
    },
    handler: async (args: string, ctx: ExtensionCommandContext) => {
      if (!tryLock()) {
        say(ctx, "別の /sandbox（または起動時の確認）を実行中。終わってからやり直す", "warning");
        return;
      }
      try {
        await handle(args.trim().toLowerCase(), ctx);
      } finally {
        unlock();
      }
    },
  });

  // P0: PIB_SANDBOX 有効中は、bwrap の外で動く組み込みファイルツールにも同じ境界を強制する
  pi.on("tool_call", async (event: { toolName: string; input?: Record<string, unknown> }, ctx: ExtensionContext) => {
    latestCwd = ctx.cwd;
    if (currentMode() === "off") return undefined;
    if (!FILE_TOOLS.has(event.toolName)) return undefined;

    const home = canonicalHome();
    if (!home) {
      return { block: true, reason: "sandbox (pib): HOME が正規の絶対パスではないため、ファイルの道具を止めました" };
    }
    const loaded = loadBoundaryPolicy(home, process.env);
    if (!loaded.ok) {
      return { block: true, reason: `sandbox (pib): ${loaded.reason}` };
    }
    const rawGlob =
      event.toolName === "find"
        ? event.input?.pattern
        : event.toolName === "grep"
          ? event.input?.glob
          : undefined;
    const decision = evaluateFileToolAccess({
      toolName: event.toolName,
      rawPath: event.input?.path,
      rawGlob,
      cwd: ctx.cwd,
      home,
      agentDir: resolveAgentDir(home),
      policy: loaded.policy,
    });
    if (!decision.allowed) {
      return { block: true, reason: decision.reason };
    }
    return undefined;
  });

  // P1: pi-permission-system の authorizerChain に "pi-sandbox" を登録する (sandbox OFF・未検証・切替中は常に defer)
  const eventsBus = (pi as unknown as { events?: { on?: (ch: string, cb: (payload: unknown) => void) => void } }).events;
  eventsBus?.on?.(PERMISSIONS_READY_CHANNEL, (payload: unknown) => {
    const sessionId = (payload as { sessionId?: unknown } | null)?.sessionId;
    if (typeof sessionId !== "string" || !sessionId) return;
    const service = resolvePermissionsService(sessionId);
    if (!service?.registerAuthorizer) return;

    disposeAuthorizer?.();
    disposeAuthorizer = undefined;
    authorizerRegistered = false;

    try {
      disposeAuthorizer = service.registerAuthorizer(AUTHORIZER_NAME, async (details, query, log) => {
        // 起動直後の試し実行 (waitForIdle を呼ばない) だけ完了を待ち、手動 /sandbox 切替中 (off の waitForIdle 等) は
        // 循環待ちを避けるため待たずに即 defer を返す
        if (startupPending) await startupPending;
        if (lockState().busy) return { kind: "defer" };

        const mode = currentMode();
        const activeVerified = mode !== "off" && verified && !unverified && !shellPathProblem(pi, latestCwd);
        if (!activeVerified) return { kind: "defer" };

        const cwdWalk = walkKernelPath(latestCwd);
        if (!cwdWalk.ok) return { kind: "defer" };

        const home = canonicalHome();
        const loaded = home ? loadBoundaryPolicy(home, process.env) : undefined;
        const verdict = decideSandboxAsk({
          mode,
          verified: activeVerified,
          realCwd: cwdWalk.finalPath,
          details,
          query,
          hideDirs: loaded?.ok ? loaded.policy.hide_dirs : [],
          hideFiles: loaded?.ok ? loaded.policy.hide_files : [],
        });
        if (verdict.kind !== "defer") {
          log?.review?.("pi_sandbox_authorizer_decision", {
            requestId: details.requestId,
            surface: details.surface,
            verdict: verdict.kind,
            mode,
          });
        }
        return verdict;
      });
      authorizerRegistered = true;
    } catch {
      authorizerRegistered = false;
    }
  });

  pi.on("session_shutdown", async () => {
    disposeAuthorizer?.();
    disposeAuthorizer = undefined;
    authorizerRegistered = false;
  });

  // 起動時に PIB_SANDBOX が立っていれば、囲いが実際に効いているかを確かめてフッターと検証状態を更新する。
  async function verifyAtStartup(ctx: ExtensionContext): Promise<void> {
    const mode = currentMode();
    if (mode !== "off") {
      const result = await verify(ctx);
      if (result.ok) {
        markVerified(mode);
      } else {
        markUnverified("効いていない");
        say(ctx, `${label(mode)} だが、囲いが効いていると確かめられない: ${result.detail}`, "error");
      }
    } else {
      unverified = undefined;
      verified = false;
      writeVerifiedSnapshot(undefined);
    }
    show(ctx);
  }

  pi.on("session_start", async (event: { reason?: string }, ctx: ExtensionContext) => {
    latestCwd = ctx.cwd;
    if (event?.reason !== "startup") {
      const mode = currentMode();
      const prev = readVerifiedSnapshot();
      // /reload 等では、同じプロセスで直前に記録された状態 (効いていない表示を含む) を引き継ぐ
      if (prev && prev.mode === mode) {
        unverified = prev.unverified;
        verified =
          mode !== "off" &&
          prev.verified &&
          !unverified &&
          !shellPathProblem(pi, ctx.cwd) &&
          prev.shellPath === pi.getSettings().shellPath;
      } else {
        verified = false;
      }
      show(ctx);
      return;
    }
    markUnverified();
    const runStartup = (async () => {
      await lockWait();
      try {
        await verifyAtStartup(ctx);
      } finally {
        unlock();
      }
    })();
    startupPending = runStartup;
    try {
      await runStartup;
    } finally {
      if (startupPending === runStartup) startupPending = undefined;
    }
  });
}
