// pib-bridge の実際の拡張を、Pi の代役 (登録だけを受ける) で読み込んで操作列を実行する。PoC と試験が共用する。
// 使い方: node --experimental-strip-types harness.mjs <pib-bridge を写したディレクトリ>
// stdin: {"steps": [{"tool": "read", "args": {...}, "abortMs"?: 500} | {"user": "コマンド", "abortMs"?: 500}
//                   | {"event": "session_before_switch"} | {"env": {...}} | {"fs": [["unlink", path], ...]}]}
// 設定は、本番と同じく環境変数 PIB_BRIDGE_* から拡張が読む。pi-tui は呼び出し側が node_modules に代役を置く。
import { linkSync, renameSync, symlinkSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { steps = [] } = JSON.parse(Buffer.concat(chunks).toString("utf8"));

if (process.env.PIB_HARNESS_CWD) process.chdir(process.env.PIB_HARNESS_CWD);
const notices = [];
let shutdowns = 0;
const context = (mode) => ({
	mode,
	shutdown: () => shutdowns++,
	ui: { notify: (message, type) => notices.push({ message, type }) },
	sessionManager: {
		getSessionFile: () => process.env.PIB_HARNESS_SESSION_FILE,
		getCwd: () => process.env.PIB_HARNESS_SESSION_CWD ?? process.cwd(),
	},
});
const fileOps = { link: linkSync, rename: renameSync, symlink: symlinkSync, unlink: unlinkSync, write: writeFileSync };

const tools = new Map();
const handlers = new Map();
const { default: pibBridge } = await import(pathToFileURL(join(process.argv[2], "src", "pib-bridge.ts")).href);
// 実物の pi では、PoC 専用の設定 (settings.json) の shellPath が返る
const shellPath = process.env.PIB_HARNESS_SHELL_PATH ?? "/usr/bin/false";
let settingsReads = 0;
const pi = {
	getSettings: () => (settingsReads++, { shellPath }),
	registerTool: (tool) => tools.set(tool.name, tool),
	on: (name, handler) => handlers.set(name, handler),
};
pibBridge(pi);

async function run(step) {
	const controller = new AbortController();
	if (step.aborted) controller.abort(); // 呼び出しの前に取り消し済み
	const timer = step.abortMs === undefined ? undefined : setTimeout(() => controller.abort(), step.abortMs);
	const started = performance.now();
	let result;
	try {
		if (step.user !== undefined) {
			const { operations } = await handlers.get("user_bash")({ command: step.user });
			const output = [];
			const { exitCode } = await operations.exec(step.user, "/ignored", {
				onData: (data) => output.push(data),
				signal: controller.signal,
			});
			result = { ok: exitCode === 0, exitCode, chunks: output.length, text: Buffer.concat(output).toString("utf8") };
		} else {
			const reply = await tools.get(step.tool).execute("id", step.args, controller.signal);
			result = { ok: true, text: reply.content[0].text };
		}
	} catch (error) {
		result = { ok: false, text: error.message };
	}
	clearTimeout(timer);
	return { ...result, ms: performance.now() - started };
}

// "parallel" は直列化の確認用の組。"shutdownMs" は、実行中と待機中の呼び出しがある間にセッションを終える
await handlers.get("session_start")({}, context(process.env.PIB_HARNESS_MODE ?? "rpc"));
const results = [];
for (const step of steps) {
	// 途中で、セッションの状態 (env) やホストのファイルを変える
	if (step.env) {
		Object.assign(process.env, step.env);
		continue;
	}
	if (step.fs) {
		for (const [op, ...args] of step.fs) fileOps[op](...args);
		continue;
	}
	if (step.event) {
		// 登録していないイベントは null (pi は素通しする)
		results.push({ ok: true, handled: (await handlers.get(step.event)?.({}, context("rpc"))) ?? null });
		continue;
	}
	if (step.reload) {
		// 拡張の再読込と同じく、終了を通知してから別のインスタンスを読み込む
		await handlers.get("session_shutdown")({});
		const again = await import(`${pathToFileURL(join(process.argv[2], "src", "pib-bridge.ts")).href}?reload`);
		again.default(pi);
		await handlers.get("session_start")({}, context("rpc"));
		continue;
	}
	if (!step.parallel) {
		results.push(await run(step));
		continue;
	}
	const running = Promise.all(step.parallel.map(run));
	if (step.shutdownMs !== undefined) {
		await new Promise((resolve) => setTimeout(resolve, step.shutdownMs));
		await handlers.get("session_shutdown")({});
	}
	results.push(await running);
}
const blocked = {};
for (const name of ["bg_run", "codemode", "read"]) blocked[name] = (await handlers.get("tool_call")({ toolName: name }))?.block ?? false;
console.log(JSON.stringify({ tools: [...tools.keys()], blocked, results, notices, shutdowns, settingsReads }));
