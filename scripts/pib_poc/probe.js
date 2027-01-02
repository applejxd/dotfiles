// 実物の pi で拡張を確かめるための補助拡張 (PoC 専用)。API を呼ばない代役モデルが、指定した順にツールを呼ぶ。
// 公開ツールの一覧と各呼び出しの結果を PIB_PROBE_OUT に書く。
import { writeFileSync } from "node:fs";
import { fauxAssistantMessage, fauxProvider, fauxToolCall, getCurrentTools } from "@earendil-works/pi-ai";

export default function probe(pi) {
	const seen = {};
	const save = () => writeFileSync(process.env.PIB_PROBE_OUT, JSON.stringify(seen));
	const faux = fauxProvider({ provider: "pocfaux", models: [{ id: "poc" }] });
	const calls = JSON.parse(process.env.PIB_PROBE_CALLS);
	faux.setResponses([
		...calls.map(([name, args], index) => (context) => {
			if (index === 0) seen.declared = getCurrentTools(context.messages).map((tool) => tool.name);
			return fauxAssistantMessage(fauxToolCall(name, args), { stopReason: "toolUse" });
		}),
		(context) => {
			seen.results = context.messages
				.filter((message) => message.role === "toolResult")
				.map((m) => ({ name: m.toolName, isError: m.isError, text: m.content.map((c) => c.text ?? "").join("") }));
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
