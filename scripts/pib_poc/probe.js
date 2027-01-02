// 実物の pi で拡張を確かめるための補助拡張 (PoC 専用)。API を呼ばない代役モデルが、指定した順にツールを呼ぶ。
// 公開ツールの一覧と各呼び出しの結果を PIB_PROBE_OUT に書く。
import { writeFileSync } from "node:fs";
import { fauxAssistantMessage, fauxProvider, fauxToolCall, getCurrentTools } from "@earendil-works/pi-ai";

export default function probe(pi) {
	const seen = {};
	const save = () => writeFileSync(process.env.PIB_PROBE_OUT, JSON.stringify(seen));
	const faux = fauxProvider({ provider: "pocfaux", models: [{ id: "poc" }] });
	const calls = JSON.parse(process.env.PIB_PROBE_CALLS);
	// 2 ターン目 (同じプロセスへの次の prompt) で呼ぶツール。指定が無ければ 1 ターンだけ
	const second = JSON.parse(process.env.PIB_PROBE_SECOND ?? "[]");
	const call = ([name, args]) => fauxAssistantMessage(fauxToolCall(name, args), { stopReason: "toolUse" });
	const results = (context) =>
		context.messages
			.filter((message) => message.role === "toolResult")
			.map((m) => ({ name: m.toolName, isError: m.isError, text: m.content.map((c) => c.text ?? "").join("") }));
	faux.setResponses([
		...calls.map((entry, index) => (context) => {
			if (index === 0) seen.declared = getCurrentTools(context.messages).map((tool) => tool.name);
			return call(entry);
		}),
		(context) => {
			seen.results = results(context);
			save();
			return fauxAssistantMessage("done");
		},
		...second.map((entry) => () => call(entry)),
		(context) => {
			seen.second = results(context).slice(calls.length);
			save();
			return fauxAssistantMessage("done");
		},
	]);
	pi.registerProvider(faux.provider);
	pi.on("session_start", () => {
		seen.active = pi.getActiveTools();
		seen.all = pi.getAllTools().map((tool) => tool.name);
		save();
	});
}
