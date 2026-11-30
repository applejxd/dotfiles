/**
 * pi-sandbox-toggle: コマンド実行の囲い (pib) を、セッションの途中で切り替える `/sandbox`。
 * このリポジトリだけが配る自作 (撤去の条件は docs/adr/0040-pi-sandbox-session-toggle.md)。
 *
 * pi は、コマンドを起動するたびに pi プロセスの環境変数を読む。pib-shell は PIB_SANDBOX が立っているときだけ囲う。
 * この拡張は、pi プロセスの PIB_SANDBOX を書き換えるだけで、囲い自体は pib-shell・pi-sandbox-runner が担う。
 * 権限の自動承認 (auto-approve) は @gotgenes/pi-permission-system 45.0.0 以降セッション単位・メモリ内管理へ
 * 移行しており、この拡張からは操作しない (必要時は `/permission-system:auto-approve on|off` または `/permission-system`)。
 * 切り替えは、利用者が打った `/sandbox` だけ。モデルが呼べる道具は登録しない。
 * see docs/spec/sandbox/pi-sandbox-runner.md#実行中の切り替え
 */
import { isAbsolute, normalize } from "node:path";
import {
  createLocalBashOperations,
  type ExtensionAPI,
  type ExtensionCommandContext,
  type ExtensionContext,
} from "@earendil-works/pi-coding-agent";

type Mode = "off" | "on" | "offline";

const SANDBOX_ENV = "PIB_SANDBOX";
// pib だけが立てる変数 (囲いの外の pi に渡る)。pib で起動したかの印
const PIB_MARK_ENV = "PIB_ORIG_PATH";
const STATUS_KEY = "sandbox";
// 囲いの内側だけで、runner が MISE_STATE_DIR をこの値にする。囲いが実際に効いているかの試し実行の印
const INSIDE_STATE_DIR = "/tmp/pib-mise-state";
const PROBE_MARK = "PIB-PROBE:";
const PROBE_COMMAND = "printf 'PIB-PROBE:%s\\n' \"${MISE_STATE_DIR-}\"";
const PROBE_TIMEOUT_SECONDS = 15;
const ARGUMENTS = ["on", "offline", "off", "status"];
const USAGE = "/sandbox [on|offline|off|status]（引数なしは on と off の切り替え）";
const AUTO_APPROVE_HINT =
  "確認の自動承認（auto-approve）は連動しない。必要なら /permission-system:auto-approve on|off または /permission-system で切り替える";

function currentMode(): Mode {
  const value = process.env[SANDBOX_ENV];
  if (value === "offline") return "offline";
  return value ? "on" : "off";
}

function applyMode(mode: Mode): void {
  if (mode === "off") delete process.env[SANDBOX_ENV];
  else process.env[SANDBOX_ENV] = mode === "offline" ? "offline" : "1";
}

function label(mode: Mode): string {
  return mode === "off" ? "sandbox: off" : mode === "offline" ? "sandbox: offline" : "sandbox: on";
}

// pib が受け付けるのは、配備した pib-shell の絶対パスそのもの (~/ の略記は可)。HOME は食い違いようのない表記だけ
function expectedShellPath(): string | undefined {
  const home = process.env.HOME;
  if (!home || !isAbsolute(home) || normalize(home) !== home || (home.length > 1 && home.endsWith("/"))) {
    return undefined;
  }
  return `${home}/.local/bin/pib-shell`;
}

function shellPathProblem(pi: ExtensionAPI): string | undefined {
  const want = expectedShellPath();
  if (!want) return "HOME が正規の絶対パスではないため、pib-shell の場所を決められない";
  const got = pi.getSettings().shellPath;
  if (got !== want && got !== "~/.local/bin/pib-shell") {
    return `settings.json の shellPath が pib-shell (${want}) ではない（現在: ${got ?? "未設定"}）`;
  }
  return undefined;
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

export default function (pi: ExtensionAPI): void {
  if (process.platform !== "linux") return; // 囲い (bwrap) は Linux 専用

  // 起動時に、囲いが効いていると確かめられなかったときの表示 (囲いを切り替えるまで残す)
  let unverified: string | undefined;

  const show = (ctx: ExtensionContext) => {
    if (ctx.hasUI) ctx.ui.setStatus(STATUS_KEY, unverified ? `${label(currentMode())}（${unverified}）` : label(currentMode()));
  };
  const say = (ctx: ExtensionContext, message: string, level: "info" | "warning" | "error" = "info") => {
    if (ctx.hasUI) ctx.ui.notify(message, level);
  };

  // pib と同じ検査 (shellPath・HOME) と、囲いの内側の印の試し実行
  async function verify(ctx: ExtensionContext): Promise<{ ok: boolean; detail: string }> {
    const problem = shellPathProblem(pi);
    if (problem) return { ok: false, detail: problem };
    return probe(pi, ctx);
  }

  async function enable(mode: "on" | "offline", ctx: ExtensionContext): Promise<void> {
    const problem = shellPathProblem(pi);
    if (problem) {
      say(ctx, `囲いを入れられない: ${problem}`, "error");
      return;
    }
    const before = currentMode();
    applyMode(mode);
    const result = await probe(pi, ctx);
    if (!result.ok) {
      applyMode(before); // 効いていない囲いを、効いているものとして残さない
      show(ctx);
      say(ctx, `囲いが効かないため、切り替えなかった (${label(before)} のまま): ${result.detail}`, "error");
      return;
    }
    unverified = undefined;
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
    show(ctx);
    say(
      ctx,
      `${label("off")}\n次のコマンドから囲いなし。すでに動いている背景ジョブ・子エージェントは、起動時の状態のまま\nauto-approve が ON の場合は /permission-system:auto-approve off で手動解除する`,
      "warning",
    );
  }

  async function report(ctx: ExtensionContext): Promise<void> {
    const mode = currentMode();
    const lines = [label(mode)];
    let level: "info" | "warning" | "error" = "info";
    if (mode === "off") {
      lines.push("コマンドは囲いなしで実行される");
    } else {
      const result = await verify(ctx);
      lines.push(result.ok ? "囲いの内側で動くことを確認した" : `囲いが効いていない: ${result.detail}`);
      if (!result.ok) level = "error";
    }
    lines.push(AUTO_APPROVE_HINT);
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

  // 起動時に PIB_SANDBOX が立っていれば、囲いが実際に効いているかを確かめてフッターに反映する。
  // pi は起動の途中 (session_start の完了前) から入力を受け付けるので、確認中も排他の枠を取り /sandbox の割り込みを防ぐ。
  async function verifyAtStartup(ctx: ExtensionContext): Promise<void> {
    const mode = currentMode();
    if (mode !== "off") {
      const result = await verify(ctx);
      if (result.ok) {
        unverified = undefined;
      } else {
        unverified = "効いていない";
        say(ctx, `${label(mode)} だが、囲いが効いていると確かめられない: ${result.detail}`, "error");
      }
    }
    show(ctx);
  }

  pi.on("session_start", async (event: { reason?: string }, ctx: ExtensionContext) => {
    if (event?.reason !== "startup") {
      show(ctx);
      return;
    }
    await lockWait();
    try {
      await verifyAtStartup(ctx);
    } finally {
      unlock();
    }
  });
}
