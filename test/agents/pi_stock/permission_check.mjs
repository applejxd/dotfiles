// pi-permission-system (package) の判定エンジンを直接呼び、(コマンド → 判定) の表を照合するための駆動。
// 引数は JSON ファイルのパス 1 つ。中身: { pkg, jiti, aliasRoot, policy, project?, bash: [cmd...], surface: [[surface, value]...] }
//   pkg        @gotgenes/pi-permission-system のディレクトリ
//   jiti       jiti のディレクトリ (拡張の TypeScript を読む)
//   aliasRoot  @earendil-works/* を含む node_modules (pi 本体の install)
//   policy     config.json の中身 (permission / commandEffects / shellTools)。45.0.0 以降は auto-approve がセッション単位 (既定 off) のため yoloMode は書かない
//   bashCwd    bash 判定表の相対引数の解決起点 (任意)。設定読込や access の cwd は変えない
//   project    作業ツリーの .pi/extensions/pi-permission-system/config.json の中身 (任意)
//   globalLocal  ~/.pi/agent/extensions/pi-permission-system/config.local.json の中身 (任意。46.1.0 の global-local スコープ)
//   projectLocal 作業ツリーの .pi/extensions/pi-permission-system/config.local.json の中身 (任意。46.1.0 の project-local スコープ)
//   alias      [[surface, [別名, 実体, ...]]...]。symlink の別名と解決後の実体を合わせた判定 (任意)
//   agents     { <agent 名>: <~/.pi/agent/agents/<名>.md の中身> } (任意)。agent の frontmatter の permission は、グローバルより後に重なって勝つ
//   agentBash  [[agent 名, cmd]...]。その agent として bash を判定する (任意)
//   mcpTools   [MCP ツールのフルネーム (mcp__<server>__<tool>)...]。実ゲートの normalizeInput (対象の生成。面全体の mcp を含む) と
//              evaluateAnyValue (対象のどれかに一致した最後の規則が勝つ) で判定する (任意)
//   mcpServers  mcp.json に宣言されたサーバ名の一覧 (任意)。名前の分け方に効く
// 標準出力へ JSON: { bash: [{state, pattern}...], surface: [{action, pattern}...], access: [[{path, effect, source}...]...], alias: [{action, pattern}...], agentBash: [{state, pattern}...], mcpTools: [{action, pattern, values, surface}...] }
// bash は、実際のゲートと同じく複合コマンドを分解し、ラッパーの床 (opaque / indirection / unparsed) も含めて判定する。
// access: [cmd...] は、bash のトークンの投影 (作業ツリーの外のパスと、commandEffects を含む向き) を返す。
// surface の照合は規則の評価だけ (向きに応じた ask の判定は、access の向きと surface の判定を合わせて読む)。
// see docs/spec/agent-config-generation.md#permission-system-の設定
import { createRequire } from "node:module";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const input = JSON.parse(readFileSync(process.argv[2], "utf-8"));
const require = createRequire(join(input.pkg, "package.json"));
const { createJiti } = require(input.jiti);
const agentDir = mkdtempSync(join(tmpdir(), "perm-agent-"));
const stubDir = mkdtempSync(join(tmpdir(), "perm-stub-"));
const alias = {};
if (input.aliasRoot) {
  for (const n of ["pi-coding-agent", "pi-tui", "pi-ai", "pi-agent-core"]) {
    alias[`@earendil-works/${n}`] = join(input.aliasRoot, "@earendil-works", n);
  }
} else {
  // Windows standalone (pi.exe) 等で @earendil-works/* の展開ディレクトリが無い環境向けの最小スタブ
  const codingStub = join(stubDir, "pi-coding-agent.mjs");
  writeFileSync(codingStub, `export const getAgentDir = () => ${JSON.stringify(agentDir)};\nexport const getPackageDir = () => "";\n`);
  const emptyStub = join(stubDir, "empty.mjs");
  writeFileSync(emptyStub, "export {};\n");
  alias["@earendil-works/pi-coding-agent"] = codingStub;
  for (const n of ["pi-tui", "pi-ai", "pi-agent-core"]) alias[`@earendil-works/${n}`] = emptyStub;
}
const jiti = createJiti(`${input.pkg}/`, { interopDefault: true, alias });
const load = (p) => jiti.import(join(input.pkg, p));

const { PermissionManager } = await load("src/policy/permission-manager.ts");
const { PermissionResolver } = await load("src/policy/permission-resolver.ts");
const { PathNormalizer } = await load("src/path/path-normalizer.ts");
const { BashProgram } = await load("src/access-intent/bash/program.ts");
const { warmBashParser } = await load("src/access-intent/bash/parser.ts");
const { resolveBashAdvisoryCheck } = await load("src/service/bash-advisory-check.ts");
const { evaluate, evaluateAnyValue } = await load("src/policy/rule.ts");
const { normalizeInput } = await load("src/access-intent/input-normalizer.ts");
const { posixPathFlavor, win32PathFlavor } = await load("src/path/path-flavor.ts");
const { foldDeclaredCommandEffects } = await load("src/config/command-effects-config.ts");

const activeFlavor = input.flavor === "win32" ? win32PathFlavor : input.flavor === "posix" ? posixPathFlavor : (process.platform === "win32" ? win32PathFlavor : posixPathFlavor);
mkdirSync(join(agentDir, "extensions/pi-permission-system"), { recursive: true });
writeFileSync(join(agentDir, "extensions/pi-permission-system/config.json"), JSON.stringify(input.policy));
if (input.globalLocal) {
  writeFileSync(join(agentDir, "extensions/pi-permission-system/config.local.json"), JSON.stringify(input.globalLocal));
}
mkdirSync(join(agentDir, "agents"), { recursive: true });
for (const [name, body] of Object.entries(input.agents ?? {})) writeFileSync(join(agentDir, "agents", `${name}.md`), body);
const cwd = mkdtempSync(join(tmpdir(), "perm-proj-"));
if (input.project || input.projectLocal) {
  mkdirSync(join(cwd, ".pi/extensions/pi-permission-system"), { recursive: true });
}
if (input.project) {
  writeFileSync(join(cwd, ".pi/extensions/pi-permission-system/config.json"), JSON.stringify(input.project));
}
if (input.projectLocal) {
  writeFileSync(join(cwd, ".pi/extensions/pi-permission-system/config.local.json"), JSON.stringify(input.projectLocal));
}
const cleanup = () => {
  for (const d of [agentDir, stubDir, cwd]) rmSync(d, { recursive: true, force: true });
};
process.on("exit", cleanup);
// 42.0.0 の PermissionManager は isYoloEnabled を受け取る（省略時デフォルト false）。46.1.0 では削除されたが余分プロパティは無視されるため省略で両版互換。
const manager = new PermissionManager({ agentDir, flavor: activeFlavor });
manager.configureForCwd(cwd);
const resolver = new PermissionResolver(manager, { getRuleset: () => [] });
const normalizer = new PathNormalizer(activeFlavor, cwd);
const bashNormalizer = input.bashCwd ? new PathNormalizer(activeFlavor, input.bashCwd) : normalizer;
await warmBashParser();
if (!BashProgram.parseSync("true", normalizer)) {
  console.error("bash のパーサーが温まらない");
  process.exit(2);
}

const rules = manager.getComposedConfigRules();
const out = { bash: [], surface: [], access: [], alias: [], agentBash: [], mcpTools: [] };
const declared = foldDeclaredCommandEffects({}, input.policy.commandEffects, "global");
for (const cmd of input.bash ?? []) {
  const r = resolveBashAdvisoryCheck(cmd, undefined, resolver, bashNormalizer);
  out.bash.push({ state: r.state, pattern: r.matchedPattern ?? null });
}
for (const [agent, cmd] of input.agentBash ?? []) {
  const r = resolveBashAdvisoryCheck(cmd, agent, resolver, normalizer);
  out.agentBash.push({ state: r.state, pattern: r.matchedPattern ?? null });
}
for (const cmd of input.access ?? []) {
  const program = BashProgram.parseSync(cmd, normalizer, { commandEffects: declared });
  out.access.push(program.externalAccesses().map((a) => ({ path: a.path.value(), effect: a.effect.effect, source: a.effect.source })));
}
for (const [surface, value] of input.surface ?? []) {
  const r = evaluate(surface, value, rules, activeFlavor);
  out.surface.push({ action: r.action, pattern: r.pattern });
}
// alias: [[surface, [書いたままの別名, 解決した実体, ...]]...]。実ゲートと同じ evaluateAnyValue (値のどれかに一致した最後の規則が勝つ) で判定する
for (const [surface, values] of input.alias ?? []) {
  const { rule } = evaluateAnyValue(surface, values, rules, activeFlavor);
  out.alias.push({ action: rule.action, pattern: rule.pattern });
}
// mcpTools: Pi の MCP ツール (mcp__<server>__<tool>) の判定。対象の生成は実ゲートの normalizeInput をそのまま使う
for (const tool of input.mcpTools ?? []) {
  const { surface, values } = normalizeInput(tool, undefined, input.mcpServers ?? []);
  const { rule } = evaluateAnyValue(surface, values, rules, activeFlavor);
  out.mcpTools.push({ action: rule.action, pattern: rule.pattern, values, surface });
}
console.log(JSON.stringify(out));
