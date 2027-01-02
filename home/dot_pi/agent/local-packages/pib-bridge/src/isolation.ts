// `pib --t3-strict` を 1 回ずつ起動する共通関数 (Pi に依存しない)。ready 行の照合に失敗したら非隔離へ戻さない。
// see docs/spec/sandbox/pi-sandbox-runner.md#t3-サーバ向けの強制隔離入口
import { type ChildProcess, spawn } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { constants } from "node:os";

export const READY = Buffer.from('{"status":"ready"}\n');

export type Launcher = {
	python: string;
	pib: string;
	worktree: string;
	fixtures: string[]; // 順に /fixtures/0, /fixtures/1, …
	startupMs: number; // ready を待つ期限
	settleMs: number; // 終了後に、出力が閉じて子孫が消えるのを待つ期限
};

export type RunOptions = {
	input?: string;
	signal?: AbortSignal;
	timeoutMs: number;
	onData: (data: Buffer) => void;
};

/** 隔離が確認できない。再試行しても通常実行へ切り替えてもいけない。 */
export class IsolationError extends Error {}

// 終了や子孫の消滅を確認できなかった実行があれば、拡張を読み直しても (同じプロセスの間は) 起動しない
const UNCONFIRMED = Symbol.for("pib-bridge.unconfirmed");
const shared = globalThis as { [UNCONFIRMED]?: string };

/** stdout 先頭の ready 行を 1 バイトずつ照合する。分割して届いてもよい。 */
export class ReadyFrame {
	#matched = 0;
	get ready(): boolean {
		return this.#matched === READY.length;
	}
	/** ready 行を消費して残りを返す。1 バイトでも違えば例外。 */
	push(chunk: Buffer): Buffer {
		let used = 0;
		while (!this.ready && used < chunk.length) {
			if (chunk[used] !== READY[this.#matched]) throw new IsolationError("ready 行が不正");
			used += 1;
			this.#matched += 1;
		}
		return chunk.subarray(used);
	}
}

type Proc = { pid: number; start: string };

function procStat(pid: number): { state: string; ppid: number; start: string } | undefined {
	try {
		const text = readFileSync(`/proc/${pid}/stat`, "utf8");
		const fields = text.slice(text.lastIndexOf(")") + 2).split(" "); // 3 番目の欄 (状態) から
		return { state: fields[0], ppid: Number(fields[1]), start: fields[19] };
	} catch (error) {
		// 「もう居ない」以外の読み取り失敗は、不在と扱わない (消滅を確認したことにしない)
		const code = (error as NodeJS.ErrnoException).code;
		if (code === "ENOENT" || code === "ESRCH") return undefined;
		throw error;
	}
}

/** root とその子孫。bwrap の PID 名前空間の init が含まれれば、その消滅で中の全プロセスの消滅が分かる。 */
function processTree(root: number): Proc[] {
	const children = new Map<number, Proc[]>();
	let own: Proc | undefined;
	for (const name of readdirSync("/proc")) {
		const pid = Number(name);
		if (!Number.isInteger(pid)) continue;
		const info = procStat(pid);
		if (!info) continue;
		const proc = { pid, start: info.start };
		if (pid === root) own = proc;
		children.set(info.ppid, [...(children.get(info.ppid) ?? []), proc]);
	}
	const tree = own ? [own] : [];
	const parents = [root];
	for (const parent of parents) {
		for (const child of children.get(parent) ?? []) {
			tree.push(child);
			parents.push(child.pid);
		}
	}
	return tree;
}

const alive = ({ pid, start }: Proc): boolean => {
	try {
		const info = procStat(pid);
		return info !== undefined && info.start === start && info.state !== "Z" && info.state !== "X";
	} catch {
		return true; // 読めなければ、消えたとは言えない
	}
};

const signal = (pid: number, name: NodeJS.Signals) => {
	try {
		process.kill(pid, name);
	} catch {}
};

/**
 * 子孫を止めてから、プロセス群と子孫へ SIGKILL を送り、対象を返す。列挙できなければ undefined (消滅を確認できない)。
 * 先に SIGSTOP で、新しい子が増えなくなるまで数える (止まった親は子を作れず、親が死んで付け替わることもない)。
 */
function killTree(child: ChildProcess): Proc[] | undefined {
	if (child.pid === undefined) return [];
	const found = new Map<number, Proc>();
	let complete = true;
	try {
		for (let grown = true; grown; ) {
			grown = false;
			for (const proc of processTree(child.pid)) {
				if (found.has(proc.pid)) continue;
				found.set(proc.pid, proc);
				signal(proc.pid, "SIGSTOP");
				grown = true;
			}
		}
	} catch {
		complete = false;
	}
	signal(-child.pid, "SIGKILL");
	for (const proc of found.values()) if (alive(proc)) signal(proc.pid, "SIGKILL");
	return complete ? [...found.values()] : undefined;
}

export class IsolatedRunner {
	readonly launcher: Launcher;
	readonly #guard: () => void;
	#queue: Promise<unknown> = Promise.resolve();
	#broken: string | undefined;
	#stop: ((reason: Error) => void) | undefined;

	/** guard は、待ち行列から取り出した起動の直前に呼ぶ。起動してはいけなければ例外を投げる。 */
	constructor(launcher: Launcher, guard: () => void = () => {}) {
		this.launcher = launcher;
		this.#guard = guard;
	}

	/** 以後の起動を閉じ、実行中の隔離を止めて、待っている呼び出しが片付くまで待つ (セッション終了時)。 */
	async close(): Promise<void> {
		this.#broken = "セッションを終了したので実行しない";
		this.#stop?.(new Error("セッションの終了で止めた"));
		await this.#queue;
	}

	/** 直列に実行する。終了コードを返すのは、ready を確認して実行器が終わったときだけ。 */
	run(argv: string[], options: RunOptions): Promise<number> {
		const result = this.#queue.then(() => this.#run(argv, options));
		this.#queue = result.catch(() => {});
		return result;
	}

	async #run(argv: string[], { input, signal: abort, timeoutMs, onData }: RunOptions): Promise<number> {
		const broken = shared[UNCONFIRMED] ?? this.#broken;
		if (broken) throw new IsolationError(broken);
		if (abort?.aborted) throw new Error("取り消された (起動していない)");
		const { python, pib, worktree, fixtures, startupMs, settleMs } = this.launcher;
		const args = ["-I", "-S", pib, "--t3-strict", "--worktree", worktree];
		args.push(...fixtures.flatMap((file) => ["--fixture", file]), "--", ...argv);
		this.#guard(); // 起動までに await を挟まない (待っている間の変化を見逃さない)
		let child: ChildProcess;
		try {
			// env は空。ホストの環境変数・追加のファイル記述子は渡さない。detached はプロセス群ごと止めるため
			child = spawn(python, args, { cwd: "/", env: {}, shell: false, detached: true, stdio: ["pipe", "pipe", "pipe"] });
		} catch (error) {
			throw new IsolationError(`隔離の起動に失敗した: ${(error as Error).message}`);
		}
		const frame = new ReadyFrame();
		let failure: Error | undefined;
		let killed: Proc[] | undefined = [];
		let preamble = "";
		let settle: NodeJS.Timeout | undefined;
		let exited: number | undefined; // exit で見た終了コード (出力が閉じなくても失わない)
		let deadline: NodeJS.Timeout | undefined;
		let finish: (status: number | undefined) => void = () => {};
		const done = new Promise<number | undefined>((resolve) => {
			finish = resolve;
		});
		// 停止を求めた時点か終了した時点から数え、出力が閉じなければ待つのをやめて、以後の起動を拒否する
		const expectClose = () => {
			settle ??= setTimeout(() => {
				if (!(failure instanceof IsolationError)) {
					const code = exited === 125 ? "隔離の失敗 (code 125)。" : "";
					failure = new IsolationError(`${code}終了を確認できない`);
				}
				shared[UNCONFIRMED] = "前の実行の終了を確認できないので、以後は実行しない";
				killTree(child);
				child.stdout?.destroy();
				child.stderr?.destroy();
				finish(undefined);
			}, settleMs);
		};
		const stop = (reason: Error) => {
			if (failure) return;
			failure = reason;
			killed = killTree(child);
			expectClose();
		};
		this.#stop = stop;
		const startup = setTimeout(() => stop(new IsolationError("ready 行が期限内に届かない")), startupMs);
		const onAbort = () => stop(new Error("取り消されたので止めた"));
		abort?.addEventListener("abort", onAbort, { once: true });
		if (abort?.aborted) onAbort();

		child.stdin?.on("error", () => {}); // 起動に失敗した相手への書き込み (EPIPE) は、終了側で扱う
		child.stdin?.end(input ?? "");
		child.stderr?.resume(); // ホストの診断用。モデルへは渡さず、溜めない
		child.stdout?.on("data", (chunk: Buffer) => {
			try {
				if (!frame.ready && preamble.length < 512) preamble += chunk.toString("utf8");
				const rest = frame.push(chunk);
				if (frame.ready) {
					clearTimeout(startup);
					// 実行の期限は ready から数える。ready の前の遅れは、常に起動の失敗 (隔離エラー) になる
					deadline ??= setTimeout(() => stop(new Error(`実行が期限 (${timeoutMs} ms) を超えたので止めた`)), timeoutMs);
				}
				if (rest.length && !failure) onData(rest);
			} catch (error) {
				const code = /"reasonCode": ?"([A-Z_]+)"/.exec(preamble)?.[1];
				stop(code ? new IsolationError(`pib が隔離を拒否した (${code})`) : (error as Error));
			}
		});

		child.once("error", () => {
			if (child.pid === undefined) finish(undefined);
		});
		child.once("exit", (code) => {
			exited = code ?? undefined;
			expectClose();
		});
		child.once("close", (code, signalName) => {
			finish(signalName ? 128 + (constants.signals[signalName] ?? 0) : (code ?? undefined));
		});
		const status = await done;
		for (const timer of [startup, deadline, settle]) clearTimeout(timer);
		abort?.removeEventListener("abort", onAbort);
		this.#stop = undefined;

		if (failure && !(await this.#gone(killed))) {
			shared[UNCONFIRMED] = "前の実行の子孫の消滅を確認できないので、以後は実行しない";
			throw new IsolationError(shared[UNCONFIRMED]);
		}
		// 理由の分かる隔離エラー (pib の拒否など) を最初に伝える。125 は pib の失敗の予約なので、
		// ready の後でも、中断や期限と競合しても、隔離エラーにする
		if (failure instanceof IsolationError) throw failure;
		if ((status ?? exited) === 125) throw new IsolationError("隔離の失敗 (code 125)");
		if (failure) throw failure;
		if (child.pid === undefined) throw new IsolationError("隔離の起動に失敗した (spawn)");
		if (!frame.ready) throw new IsolationError(`ready 行が無いまま終了した (code ${status})`);
		if (status === undefined) throw new IsolationError("終了コードが分からない");
		return status;
	}

	async #gone(tree: Proc[] | undefined): Promise<boolean> {
		if (tree === undefined) return false;
		const until = Date.now() + this.launcher.settleMs;
		while (tree.some(alive)) {
			if (Date.now() > until) return false;
			await new Promise((resolve) => setTimeout(resolve, 10));
		}
		return true;
	}
}
