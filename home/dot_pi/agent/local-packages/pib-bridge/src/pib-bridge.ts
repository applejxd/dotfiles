// サンドボックス Step 0 PoC: Pi の 7 ツールと `!` を、1 件に固定した作業ツリーの `pib --t3-strict` 内だけで実行する。
// 通常の Pi は読まない。PoC 専用の起動で `--extension` に絶対パスを指定して読み込む (起動条件は scripts/pib_poc/poc.py)。
// see docs/adr/0031-evaluate-existing-extensions-first.md の「例外として残す自作の一覧」
import { realpathSync } from "node:fs";
import { isAbsolute, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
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
	try {
		const launcher = loadLauncher(process.env);
		runner = new IsolatedRunner(launcher);
		if (launcher.fixtures.length > 1) {
			pytest = "。pytest は `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 /usr/bin/python3 -I -S -B /fixtures/1 -p no:cacheprovider --capture=sys -q tests`";
		}
	} catch (error) {
		broken = (error as Error).message;
	}
	// TUI は、拡張の再読込に失敗すると標準の描画がホストのファイルを読む。確認した RPC の起動だけで動かす
	let mode: string | undefined;
	let persisted = false;
	const refusal = (): string | undefined => {
		if (mode !== "rpc") return "この PoC は RPC の起動 (--mode rpc) だけで使う";
		if (persisted) return "セッションを保存しない起動 (--no-session) だけで使う";
		return undefined;
	};
	pi.on("session_start", (_event, ctx) => {
		mode = ctx.mode;
		// 保存先は、途中のリンクを隔離内から向け替えられると host への書き込み先が変わるので、保存そのものを使わない
		persisted = ctx.sessionManager.getSessionFile() !== undefined;
		const reason = refusal();
		if (!reason) return;
		// 理由を通知として出してから、pi に終了を求める
		ctx.ui.notify(`pib-bridge: ${reason}`, "error");
		ctx.shutdown();
	});
	const isolated = (): IsolatedRunner => {
		if (!runner) throw new IsolationError(broken);
		const reason = refusal();
		if (reason) throw new IsolationError(reason);
		if (!REFUSING_SHELLS.includes(pi.getSettings().shellPath ?? "")) {
			throw new IsolationError(`PoC 専用の pi の設定で shellPath を ${REFUSING_SHELLS[0]} にして起動する`);
		}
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
