// サンドボックス Step 0 PoC: Pi の 7 ツールと `!` を、1 件に固定した作業ツリーの `pib --t3-strict` 内だけで実行する。
// 通常の Pi は読まない。PoC 専用の起動か `pi-sandboxed` が、`--extension` に絶対パスを指定して読み込む。
// see docs/adr/0031-evaluate-existing-extensions-first.md の「例外として残す自作の一覧」
import { lstatSync, realpathSync } from "node:fs";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Text } from "@earendil-works/pi-tui";
import { IsolatedRunner, IsolationError, type Launcher } from "./isolation.ts";

const FILE_TIMEOUT_MS = 30_000;
const BASH_TIMEOUT_S = 120;
const BASH_TIMEOUT_MAX_S = 600;
// pi の上限 (50 KB・2000 行) を超えて渡すと、pi が `!` の出力全体をホストの一時ファイルへ書くので、下回らせる
const OUTPUT_MAX = 48 * 1024;
const LINES_MAX = 1900;
// 拡張が読み込めなくなっても (再読込の失敗など)、pi の標準のシェルがコマンドを実行しないための設定値
const REFUSING_SHELLS = ["/usr/bin/false", "/bin/false"];
const REPLY_MAX = 1024 * 1024;

const str = { type: "string" };
const num = { type: "number" };
const bool = { type: "boolean" };
const object = (properties: Record<string, unknown>, required: string[] = []) =>
	({ type: "object", properties, required, additionalProperties: false }) as never;

const FILE_TOOLS = {
	read: ["UTF-8 テキストファイルを読む", object({ path: str, offset: num, limit: num }, ["path"])],
	write: ["ファイルを作成・上書きする", object({ path: str, content: str }, ["path", "content"])],
	edit: [
		"完全一致で一意な oldText を newText に置換する",
		object(
			{ path: str, edits: { type: "array", items: object({ oldText: str, newText: str }, ["oldText", "newText"]) } },
			["path", "edits"],
		),
	],
	grep: [
		"ファイルの中身を正規表現で検索する",
		object({ pattern: str, path: str, glob: str, ignoreCase: bool, literal: bool, limit: num }, ["pattern"]),
	],
	find: ["glob パターンでファイルを探す", object({ pattern: str, path: str, limit: num }, ["pattern"])],
	ls: ["ディレクトリの中身を一覧する", object({ path: str, limit: num })],
} as const;

const bashArgv = (command: string) => [
	"/bin/bash",
	"--noprofile",
	"--norc",
	"-c",
	// 利用者向けの stderr は隔離の中で stdout に合わせる。command は argv で渡し、文字列に埋め込まない
	'exec 2>&1; exec /bin/bash --noprofile --norc -c "$1"',
	"bash",
	command,
];

const printable = (text: string) => text.replace(/\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]/g, "");

/** 起動時に 1 回だけ読む管理側の設定。モデルの入力は、ここに一切混ざらない。 */
export function loadLauncher(env: NodeJS.ProcessEnv): Launcher {
	const { PIB_BRIDGE_WORKTREE: worktree, PIB_BRIDGE_PIB: pib, PIB_BRIDGE_PYTEST_ZIP: zip } = env;
	for (const [name, value] of Object.entries({ PIB_BRIDGE_WORKTREE: worktree, PIB_BRIDGE_PIB: pib })) {
		if (!value || !isAbsolute(value)) throw new IsolationError(`${name} に絶対パスを指定して起動する`);
	}
	// ホストの pi が実行・読み書きする場所が作業ツリー内にあると、隔離内から中身やリンクを書き換えて、ホストで
	// 実行・変更させられる。リンクを含まない正規のパス (後から向き先を変えられない) で、ツリーの外であることを要求する
	const packageDir = resolve(fileURLToPath(new URL("..", import.meta.url)));
	const root = realpathSync(worktree!);
	const code = ["executor.py", "src/pib-bridge.ts", "src/isolation.ts"].map((name) => `${packageDir}/${name}`);
	const { PI_CODING_AGENT_DIR: agentDir } = env;
	for (const path of [pib!, packageDir, ...code, process.cwd(), ...(agentDir ? [agentDir] : [])]) {
		if (realpathSync(path) !== path) throw new IsolationError(`リンクを含まない正規のパスで指定する: ${path}`);
		if (path === root || path.startsWith(`${root}/`)) {
			throw new IsolationError(`作業ツリーの中のコード・cwd・設定は、ホストで使わない: ${path}`);
		}
	}
	const executor = fileURLToPath(new URL("../executor.py", import.meta.url));
	const fixtures = zip ? [executor, zip] : [executor];
	return { python: "/usr/bin/python3", pib: pib!, worktree: worktree!, fixtures, startupMs: 20_000, settleMs: 5_000 };
}

// 正規のパスでの包含。作業ツリーの場所は、起動器 (pi-sandboxed) が T3 の置き場に限る
const within = (root: string, path: string) => path === root || path.startsWith(`${root}/`);

/** 自分が所有し、権限が指定どおり。 */
const isOwned = (info: { uid: number; mode: number }, mode: number) =>
	info.uid === process.getuid?.() && (info.mode & 0o7777) === mode;

/** 拡張の再読込を越えて残すもの: 最初に予約を確かめた実体と、最初の違反。 */
export type Latch = { violation?: string; reserved?: string };

/**
 * `PIB_BRIDGE_SESSION_FILE` (起動器が予約した 1 本) を検査し、実行のたびに同じ実体かを確かめる関数を返す。
 * 保存先は、専用プロファイル (PI_CODING_AGENT_DIR) の隣の `sessions/` に限る。不正なら例外 (解除する指定は無い)。
 */
export function reservedSession(env: NodeJS.ProcessEnv, worktree: string, latch: Latch = {}): () => boolean {
	const { PIB_BRIDGE_SESSION_FILE: file = "", PI_CODING_AGENT_DIR: agentDir = "" } = env;
	const refuse = (why: string) => new IsolationError(`PIB_BRIDGE_SESSION_FILE が不正 (${why}): ${file}`);
	if (!isAbsolute(file) || !basename(file).endsWith(".jsonl")) throw refuse("絶対パスの .jsonl でない");
	if (!isAbsolute(agentDir)) throw refuse("PI_CODING_AGENT_DIR が無い");
	const directory = join(dirname(resolve(agentDir)), "sessions");
	if (dirname(file) !== directory) throw refuse("専用の保存先の直下でない");
	if (realpathSync(file) !== file) throw refuse("リンクを含む");
	if (within(realpathSync(worktree), file)) throw refuse("作業ツリーの中");
	const parent = lstatSync(directory);
	if (!parent.isDirectory() || !isOwned(parent, 0o700)) throw refuse("保存先が自分だけのディレクトリでない");
	const reserved = lstatSync(file);
	if (!reserved.isFile() || reserved.nlink !== 1 || !isOwned(reserved, 0o600)) {
		throw refuse("ハードリンクの無い自分だけの通常ファイルでない");
	}
	const identity = `${reserved.dev}:${reserved.ino}:${file}`;
	latch.reserved ??= identity;
	if (latch.reserved !== identity) throw refuse("最初に予約したファイルと違う");
	return () => {
		try {
			const now = lstatSync(file);
			const same = now.dev === reserved.dev && now.ino === reserved.ino;
			return same && now.isFile() && now.nlink === 1 && realpathSync(file) === file;
		} catch {
			return false;
		}
	};
}

export type SessionFacts = {
	mode: string | undefined;
	sessionFile: string | undefined;
	cwdOutside: boolean;
	fileIntact: boolean;
	shellRefusing: boolean;
};

/**
 * セッションの許可の判定と状態。
 * - `expected` が無い (Step 0): 保存しない RPC の起動だけを許す。
 * - `expected` がある (予約した 1 ファイル): その保存先の RPC の起動だけを許し、一度でも条件が崩れたら戻らない。
 *   セッションの切り替え・分岐も許さない。
 */
export class SessionGate {
	readonly expected: string | undefined;
	#latch: Latch;
	#started = false;

	/** latch には、拡張の再読込を越えて違反を残す入れ物を渡す。 */
	constructor(expected: string | undefined, latch: Latch = {}) {
		this.expected = expected;
		this.#latch = latch;
	}

	get persistent(): boolean {
		return this.expected !== undefined;
	}

	/** セッションの開始を記録して、条件を満たさなければ理由を返す。 */
	start(facts: SessionFacts): string | undefined {
		this.#started = true;
		return this.check(facts);
	}

	/** 実行の直前の判定。条件を満たさなければ理由を返す。 */
	check(facts: SessionFacts): string | undefined {
		if (this.#latch.violation) return this.#latch.violation;
		const reason = this.#judge(facts);
		// 開始前の呼び出しは拒否するだけで、開始後の判定には持ち越さない
		if (this.persistent && this.#started) this.#latch.violation = reason;
		return reason;
	}

	#judge(facts: SessionFacts): string | undefined {
		// shellRefusing は分割代入しない (前の条件で拒否するときは、設定を読まない)
		const { mode, sessionFile, cwdOutside, fileIntact } = facts;
		if (!this.#started || mode !== "rpc") return "この PoC は RPC の起動 (--mode rpc) だけで使う";
		if (!this.persistent) {
			if (sessionFile !== undefined) return "セッションを保存しない起動 (--no-session) だけで使う";
		} else {
			if (sessionFile !== this.expected) return "予約したセッションファイル以外では実行しない";
			if (!cwdOutside) return "セッションの cwd が作業ツリーの中なので実行しない";
			if (!fileIntact) return "予約したセッションファイルが置き換えられた";
		}
		if (!facts.shellRefusing) return `PoC 専用の pi の設定で shellPath を ${REFUSING_SHELLS[0]} にして起動する`;
		return undefined;
	}
}

// 予約した 1 本の起動の状態は、プロセスで共有する (拡張の再読込で解除も取り直しもしない)
const LATCH = Symbol.for("pib-bridge.session-violation");
const processLatch = (): Latch => ((globalThis as { [LATCH]?: Latch })[LATCH] ??= {});

/** 出力の末尾だけを保ち、pi の上限を下回る文字列にする。 */
export function tailBuffer() {
	let tail = Buffer.alloc(0);
	let dropped = 0;
	return {
		push(data: Buffer) {
			const all = Buffer.concat([tail, data]);
			tail = all.subarray(Math.max(0, all.length - OUTPUT_MAX));
			dropped += all.length - tail.length;
		},
		text(): string {
			// 不正なバイトは置換文字 (3 バイト) に化けて長くなるので、文字列にしてから切り直す
			let bytes = Buffer.from(printable(tail.toString("utf8")));
			let cut = dropped + Math.max(0, bytes.length - OUTPUT_MAX);
			bytes = bytes.subarray(Math.max(0, bytes.length - OUTPUT_MAX));
			let lines = bytes.toString("utf8").split("\n");
			if (lines.length > LINES_MAX) {
				cut += Buffer.byteLength(lines.slice(0, -LINES_MAX).join("\n")) + 1;
				lines = lines.slice(-LINES_MAX);
			}
			return (cut ? `[先頭の ${cut} バイト以上を省いた]\n` : "") + lines.join("\n");
		},
	};
}

export default function pibBridge(pi: ExtensionAPI): void {
	// 設定が無くても、7 ツールと `!` は登録して必ず失敗させる (標準のツールやシェルへ戻さない)
	let runner: IsolatedRunner | undefined;
	let broken = "";
	let pytest = "";
	// 指定が空でも保存する起動として扱う (不正な指定は、すべて拒否になる)
	const latch = processLatch();
	const gate = new SessionGate(process.env.PIB_BRIDGE_SESSION_FILE, latch);
	let worktree = "";
	let sessionIntact = () => false;
	try {
		const launcher = loadLauncher(process.env);
		if (gate.persistent) {
			sessionIntact = reservedSession(process.env, launcher.worktree, latch);
			worktree = realpathSync(launcher.worktree);
		}
		// 予約した 1 本の起動は、待ち行列から取り出して起動する直前にも判定する
		runner = new IsolatedRunner(launcher, gate.persistent ? () => verify() : undefined);
		if (launcher.fixtures.length > 1) {
			pytest = "。pytest は `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 /usr/bin/python3 -I -S -B /fixtures/1 -p no:cacheprovider --capture=sys -q tests`";
		}
	} catch (error) {
		broken = (error as Error).message;
		if (gate.persistent) latch.violation ??= broken;
	}
	// TUI は、拡張の再読込に失敗すると標準の描画がホストのファイルを読む。確認した RPC の起動だけで動かす
	let context: ExtensionContext | undefined;
	// 保存しない起動は、開始の時点の値で判定する。保存する起動は、実行のたびに読み直す
	let started: { mode: string | undefined; sessionFile: string | undefined } | undefined;
	let reported = false;
	const refusingShell = () => REFUSING_SHELLS.includes(pi.getSettings().shellPath ?? "");
	const cwdOutside = () => {
		try {
			const cwd = context!.sessionManager.getCwd();
			return realpathSync(cwd) === cwd && !within(worktree, cwd);
		} catch {
			return false;
		}
	};
	// shellPath の設定は、判定がそこまで進んだときにだけ読む
	const facts = (shell = refusingShell): SessionFacts => ({
		mode: started?.mode,
		sessionFile: gate.persistent ? context?.sessionManager.getSessionFile() : started?.sessionFile,
		cwdOutside: !gate.persistent || cwdOutside(),
		fileIntact: !gate.persistent || sessionIntact(),
		get shellRefusing() {
			return shell();
		},
	});
	// 理由を通知として出してから、pi に終了を求める (予約した 1 本の起動では 1 回だけ)
	const stop = (reason: string) => {
		if ((gate.persistent && reported) || !context) return;
		reported = true;
		context.ui.notify(`pib-bridge: ${reason}`, "error");
		context.shutdown();
	};
	pi.on("session_start", (_event, ctx) => {
		context = ctx;
		// 保存先は、途中のリンクを隔離内から向け替えられると host への書き込み先が変わるので、予約した 1 本だけを使う
		started = { mode: ctx.mode, sessionFile: ctx.sessionManager.getSessionFile() };
		if (gate.persistent) {
			const reason = runner ? gate.start(facts()) : broken;
			if (reason) stop(reason);
			return;
		}
		// 保存しない起動の開始時は、shellPath を見ない (実行のたびに確かめる)
		const reason = gate.start(facts(() => true));
		if (reason) stop(reason);
	});
	// 予約した 1 本の起動では、別のセッションへの切り替えと分岐を許さない
	if (gate.persistent) {
		pi.on("session_before_switch", () => ({ cancel: true }));
		pi.on("session_before_fork", () => ({ cancel: true }));
	}
	// 実行の直前の判定
	const verify = () => {
		const reason = gate.check(facts());
		if (!reason) return;
		if (gate.persistent) stop(reason);
		throw new IsolationError(reason);
	};
	const isolated = (): IsolatedRunner => {
		if (!runner) throw new IsolationError(broken);
		// 保存しない起動は、呼び出しの時点で判定する (待ち行列や中断の判定より先)
		if (!gate.persistent) verify();
		return runner;
	};
	const refused = (error: unknown) =>
		error instanceof IsolationError ? new Error(`隔離エラー (再試行しない。通常実行にも切り替えない): ${error.message}`) : error;

	async function fileOp(op: string, args: unknown, signal: AbortSignal | undefined): Promise<string> {
		const chunks: Buffer[] = [];
		let size = 0;
		const code = await isolated().run(["/usr/bin/python3", "-I", "-S", "-B", "/fixtures/0"], {
			input: JSON.stringify({ op, args }),
			signal,
			timeoutMs: FILE_TIMEOUT_MS,
			onData: (data) => {
				size += data.length;
				if (size > REPLY_MAX) throw new Error("実行器の応答が大きすぎる");
				chunks.push(data);
			},
		});
		const reply = code === 0 ? JSON.parse(Buffer.concat(chunks).toString("utf8")) : undefined;
		if (!reply) throw new Error(`実行器が失敗した (code ${code})`);
		if (!reply.ok) throw new Error(String(reply.error));
		return String(reply.text);
	}

	async function bash(command: string, seconds: number | undefined, signal: AbortSignal | undefined): Promise<string> {
		const tail = tailBuffer();
		const code = await isolated().run(bashArgv(command), {
			signal,
			timeoutMs: Math.min(seconds && seconds > 0 ? seconds : BASH_TIMEOUT_S, BASH_TIMEOUT_MAX_S) * 1000,
			onData: tail.push,
		});
		const output = tail.text() || "(no output)";
		if (code !== 0) throw new Error(`${output}\n\nCommand exited with code ${code}`);
		return output;
	}

	// 標準の描画はホストのファイルを読む (edit の差分の下見など) ので、7 ツールとも自前の描画にする
	const render = (name: string) => ({
		renderCall: (args: Record<string, unknown>) =>
			new Text(`${name} ${printable(String(args?.command ?? args?.path ?? args?.pattern ?? ""))}`, 0, 0),
		renderResult: (result: { content: { type: string; text?: string }[] }) =>
			new Text(printable(result.content.map((c) => c.text ?? "").join("\n")), 0, 0),
	});
	const register = (
		name: string,
		description: string,
		parameters: never,
		run: (args: any, signal: AbortSignal | undefined) => Promise<string>,
	) =>
		pi.registerTool({
			name,
			label: name,
			description: `${description}。固定した作業ツリーの隔離内だけで動き、その外と通信は使えない。パスはツリーの根からの相対で指定する${name === "bash" ? pytest : ""}`,
			parameters,
			...render(name),
			async execute(_id, args, signal) {
				try {
					return { content: [{ type: "text" as const, text: await run(args, signal) }], details: undefined };
				} catch (error) {
					throw refused(error);
				}
			},
		});

	for (const [name, [description, parameters]] of Object.entries(FILE_TOOLS)) {
		register(name, description, parameters, (args, signal) => fileOp(name, args, signal));
	}
	register("bash", "bash コマンドを実行する (stderr も返す)", object({ command: str, timeout: num }, ["command"]), (args, signal) =>
		bash(args.command, args.timeout, signal),
	);

	const names = new Set([...Object.keys(FILE_TOOLS), "bash"]);
	// 起動条件を誤って標準の他のツールが残っても、この PoC では実行させない
	pi.on("tool_call", (event) =>
		names.has(event.toolName) ? undefined : { block: true, reason: "pib-bridge: 隔離外のツールは使えない" },
	);

	// `!` も同じ隔離経路。例外を投げず、失敗も処理済みの結果にして標準のシェルへ渡さない
	pi.on("user_bash", () => ({
		operations: {
			exec: async (command, _cwd, { onData, signal, timeout }) => {
				const tail = tailBuffer();
				let exitCode = 125;
				let failed = "";
				try {
					const seconds = Math.min(timeout && timeout > 0 ? timeout : BASH_TIMEOUT_MAX_S, BASH_TIMEOUT_MAX_S);
					exitCode = await isolated().run(bashArgv(command), { onData: tail.push, signal, timeoutMs: seconds * 1000 });
				} catch (error) {
					failed = `pib-bridge: ${(refused(error) as Error).message}\n`;
				}
				// まとめて 1 回で渡す (逐次の表示はしない)
				const output = tail.text() + failed;
				if (output) onData(Buffer.from(output));
				return { exitCode };
			},
		},
	}));

	pi.on("session_shutdown", () => runner?.close());
}
