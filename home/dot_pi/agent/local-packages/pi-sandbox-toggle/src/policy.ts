/**
 * pi-sandbox-toggle の境界判定と pi-permission-system 連携の純粋ロジック。
 *
 * 1. 組み込みファイルツール (read/write/edit/grep/find/ls) は bwrap の外で動くため、
 *    Linux カーネルと同じセグメント単位の symlink 解決 (未作成末端の dangling symlink も展開) で
 *    作業ディレクトリ・visible・hide・/proc・.git の境界を強制する。
 * 2. authorizerChain の "pi-sandbox" リンクとして、囲いが検証済みの間だけ境界内の合成 bash フロアと
 *    非実在パス引数 (nothing-on-disk) の ask を自動許可し、実在する外部パスの ask は拒否する。
 * see docs/spec/sandbox/pi-sandbox-runner.md, docs/adr/0040-pi-sandbox-session-toggle.md
 */
import { execFileSync } from "node:child_process";
import * as nodeFs from "node:fs";
import { posix } from "node:path";
import { fileURLToPath } from "node:url";

export type SandboxMode = "off" | "on" | "offline";

export type ParsedSandboxEnv =
  | { ok: true; mode: SandboxMode }
  | { ok: false; raw: string };

/**
 * PIB_SANDBOX 環境変数の統一解釈:
 * - undefined | "" | "0" | "off" (ASCII 大文字小文字無視) => "off"
 * - "1" | "on" (ASCII 大文字小文字無視) => "on"
 * - "offline" (ASCII 大文字小文字無視) => "offline"
 * - その他 => { ok: false } (fail-closed)
 */
export function parseSandboxEnv(raw: string | undefined): ParsedSandboxEnv {
  if (raw === undefined || raw === "" || raw === "0" || /^(?:[Oo][Ff][Ff])$/.test(raw)) {
    return { ok: true, mode: "off" };
  }
  if (raw === "1" || /^(?:[Oo][Nn])$/.test(raw)) {
    return { ok: true, mode: "on" };
  }
  if (/^(?:[Oo][Ff][Ff][Ll][Ii][Nn][Ee])$/.test(raw)) {
    return { ok: true, mode: "offline" };
  }
  return { ok: false, raw };
}

export const FILE_TOOLS = new Set(["read", "write", "edit", "grep", "find", "ls"]);
const WRITE_FILE_TOOLS = new Set(["write", "edit"]);
const OPTIONAL_PATH_TOOLS = new Set(["grep", "find", "ls"]);
const MAX_SYMLINK_HOPS = 40; // Linux MAXSYMLINKS
const MAX_WRAPPER_DEPTH = 3;

const UNICODE_SPACES = /[\u00A0\u2000-\u200A\u202F\u205F\u3000]/g;
const NARROW_NO_BREAK_SPACE = "\u202F";

export const SYNTHETIC_BASH_FLOORS = new Set([
  "<indirection-bash-wrapper>",
  "<opaque-bash-wrapper>",
  "<unparsed-bash-subtree>",
  "<unparseable-bash-command>",
]);

export interface StatInfo {
  isSymbolicLink(): boolean;
  isDirectory(): boolean;
  isFile?(): boolean;
  size?: number;
}

export interface FsOps {
  lstatSync(path: string): StatInfo;
  readlinkSync(path: string): string;
}

export const defaultFsOps: FsOps = {
  lstatSync: (p) => nodeFs.lstatSync(p),
  readlinkSync: (p) => nodeFs.readlinkSync(p, "utf8"),
};

export interface ConfigFsOps extends FsOps {
  readFileSync(path: string): string;
  readdirSync(path: string): string[];
}

export const defaultConfigFsOps: ConfigFsOps = {
  ...defaultFsOps,
  readFileSync: (p) => nodeFs.readFileSync(p, "utf8"),
  readdirSync: (p) => nodeFs.readdirSync(p),
};

export const FORBIDDEN_PROJECT_SETTINGS_KEYS = [
  "shellPath",
  "shellCommandPrefix",
  "extensions",
  "packages",
  "authorizerChain",
  "defaultProjectTrust",
  "npmCommand",
  "selfUpdateCommand",
] as const;

export const FORBIDDEN_PROJECT_PERM_KEYS = ["authorizerChain", "shellTools"] as const;

const MCP_SERVER_NAME_RE = /^[A-Za-z0-9_-]+$/;
const MCP_TOP_KEYS = new Set(["$schema", "mcpServers", "autoEnableCodemode"]);
const MCP_OVERRIDE_KEYS = new Set(["enabled", "exposure", "toolExposure"]);
const MCP_SHARED_ENTRY_KEYS = ["enabled", "description", "timeout", "protocol", "exposure", "toolExposure"];
const MCP_HTTP_KEYS = new Set(["type", "url", "headers", "oauth", ...MCP_SHARED_ENTRY_KEYS]);
const MCP_STDIO_KEYS = new Set(["type", "command", "args", "env", "cwd", ...MCP_SHARED_ENTRY_KEYS]);
const MCP_OAUTH_KEYS = new Set([
  "clientId",
  "clientSecret",
  "callbackPort",
  "callbackUrl",
  "scope",
  "clientName",
  "clientRegistration",
  "authServerMetadataUrl",
]);
const MAX_GIT_POINTER_BYTES = 8192;
const MAX_PARENT_SCAN_DEPTH = 256;
const MAX_EXT_SCAN_ENTRIES = 4096;

export type ProjectMcpClassification =
  | { kind: "safe_non_exec" }
  | { kind: "requires_trust" }
  | { kind: "invalid"; reason: string };

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function hasCommandOrEnvInterpolation(value: string): boolean {
  return value.startsWith("!") || value.includes("$");
}

function isRegularFileStat(st: StatInfo): boolean {
  if (st.isSymbolicLink() || st.isDirectory()) return false;
  return typeof st.isFile === "function" ? st.isFile() : true;
}

function isValidHttpMcpUrl(rawUrl: string): boolean {
  if (!rawUrl || /[\s\x00-\x1f\x7f]/.test(rawUrl) || rawUrl.startsWith("!")) return false;
  if (!/^https?:\/\//i.test(rawUrl)) return false;
  try {
    const parsed = new URL(rawUrl);
    return (parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.hostname.length > 0;
  } catch {
    return false;
  }
}

/**
 * プロジェクトの .pi/mcp.json を検証し、以下 3 種に分類する:
 * - safe_non_exec: HTTP/HTTPS URL のみ (!cmd 無し・command 無し・auth 無し) または override のみ (未 trust でも安全)
 * - requires_trust: 有効な stdio command または !cmd ヘッダ/OAuth 値を含む (trust 済みプロジェクトのみ許可)
 * - invalid: 構文・スキーマ違反、command と url の混在、project で禁止された auth 等 (常に拒否)
 */
export function classifyProjectMcpConfig(parsed: unknown): ProjectMcpClassification {
  if (!isPlainRecord(parsed)) {
    return { kind: "invalid", reason: "JSON オブジェクトではない" };
  }
  if (!Object.keys(parsed).every((k) => MCP_TOP_KEYS.has(k))) {
    return { kind: "invalid", reason: "未知のトップレベルキーがある" };
  }
  if (parsed.$schema !== undefined && typeof parsed.$schema !== "string") {
    return { kind: "invalid", reason: "$schema が文字列ではない" };
  }
  if (parsed.autoEnableCodemode !== undefined && typeof parsed.autoEnableCodemode !== "boolean") {
    return { kind: "invalid", reason: "autoEnableCodemode が真偽値ではない" };
  }
  if (parsed.mcpServers !== undefined && !isPlainRecord(parsed.mcpServers)) {
    return { kind: "invalid", reason: "mcpServers が JSON オブジェクトではない" };
  }

  let requiresTrust = false;
  const servers = (parsed.mcpServers ?? {}) as Record<string, unknown>;
  for (const [name, entry] of Object.entries(servers)) {
    if (!MCP_SERVER_NAME_RE.test(name) || !isPlainRecord(entry)) {
      return { kind: "invalid", reason: `mcpServers.${name} の定義が不正` };
    }
    if (entry.auth !== undefined) {
      return { kind: "invalid", reason: `mcpServers.${name}.auth はプロジェクト mcp.json では使えない` };
    }
    if (entry.enabled !== undefined && typeof entry.enabled !== "boolean") {
      return { kind: "invalid", reason: `mcpServers.${name}.enabled が真偽値ではない` };
    }

    const keys = Object.keys(entry);
    const hasCommand = Object.prototype.hasOwnProperty.call(entry, "command") && entry.command !== undefined;
    const hasUrl = Object.prototype.hasOwnProperty.call(entry, "url") && entry.url !== undefined;
    const hasType = Object.prototype.hasOwnProperty.call(entry, "type") && entry.type !== undefined;

    if (!hasCommand && !hasUrl && !hasType) {
      if (!keys.every((k) => MCP_OVERRIDE_KEYS.has(k))) {
        return { kind: "invalid", reason: `mcpServers.${name} に command または url が無い` };
      }
      continue;
    }

    if (hasUrl && !hasCommand) {
      if (!keys.every((k) => MCP_HTTP_KEYS.has(k))) {
        return { kind: "invalid", reason: `mcpServers.${name} に未知または不正なキーがある` };
      }
      if (typeof entry.url !== "string" || !isValidHttpMcpUrl(entry.url)) {
        return { kind: "invalid", reason: `mcpServers.${name}.url が有効な http/https URL ではない` };
      }
      if (hasType && entry.type !== "http" && entry.type !== "streamable-http") {
        return { kind: "invalid", reason: `mcpServers.${name}.type が不正` };
      }
      if (entry.headers !== undefined) {
        if (!isPlainRecord(entry.headers)) {
          return { kind: "invalid", reason: `mcpServers.${name}.headers がオブジェクトではない` };
        }
        for (const hv of Object.values(entry.headers)) {
          if (typeof hv !== "string") {
            return { kind: "invalid", reason: `mcpServers.${name}.headers の値が文字列ではない` };
          }
          if (hasCommandOrEnvInterpolation(hv)) requiresTrust = true;
        }
      }
      if (entry.oauth !== undefined) {
        if (!isPlainRecord(entry.oauth) || !Object.keys(entry.oauth).every((k) => MCP_OAUTH_KEYS.has(k))) {
          return { kind: "invalid", reason: `mcpServers.${name}.oauth が不正` };
        }
        if (entry.oauth.clientSecret !== undefined && typeof entry.oauth.clientSecret !== "string") {
          return { kind: "invalid", reason: `mcpServers.${name}.oauth.clientSecret が文字列ではない` };
        }
        for (const ov of Object.values(entry.oauth)) {
          if (typeof ov === "string" && hasCommandOrEnvInterpolation(ov)) requiresTrust = true;
        }
      }
      continue;
    }

    if (hasCommand && !hasUrl) {
      if (!keys.every((k) => MCP_STDIO_KEYS.has(k))) {
        return { kind: "invalid", reason: `mcpServers.${name} に未知または不正なキーがある` };
      }
      if (typeof entry.command !== "string" || entry.command.trim().length === 0) {
        return { kind: "invalid", reason: `mcpServers.${name}.command が空または文字列ではない` };
      }
      if (hasType && entry.type !== "stdio") {
        return { kind: "invalid", reason: `mcpServers.${name}.type が stdio ではない` };
      }
      if (entry.args !== undefined && (!Array.isArray(entry.args) || !entry.args.every((a) => typeof a === "string"))) {
        return { kind: "invalid", reason: `mcpServers.${name}.args が文字列配列ではない` };
      }
      if (entry.env !== undefined) {
        if (!isPlainRecord(entry.env) || !Object.values(entry.env).every((ev) => typeof ev === "string")) {
          return { kind: "invalid", reason: `mcpServers.${name}.env が文字列マップではない` };
        }
      }
      if (entry.cwd !== undefined && typeof entry.cwd !== "string") {
        return { kind: "invalid", reason: `mcpServers.${name}.cwd が文字列ではない` };
      }
      requiresTrust = true;
      continue;
    }

    return { kind: "invalid", reason: `mcpServers.${name} の transport 指定が不正` };
  }

  return requiresTrust ? { kind: "requires_trust" } : { kind: "safe_non_exec" };
}

function resolveRealDir(targetPath: string, fsOps: ConfigFsOps): string | null {
  const walked = walkKernelPath(posix.resolve(targetPath), fsOps);
  if (!walked.ok) return null;
  try {
    const st = fsOps.lstatSync(walked.finalPath);
    return !st.isSymbolicLink() && st.isDirectory() ? walked.finalPath : null;
  } catch {
    return null;
  }
}

function readSingleLineSmallRegularFile(filePath: string, fsOps: ConfigFsOps): string | null {
  let st: StatInfo;
  try {
    st = fsOps.lstatSync(filePath);
  } catch {
    return null;
  }
  if (!isRegularFileStat(st)) return null;
  if (st.size !== undefined && (st.size <= 0 || st.size > MAX_GIT_POINTER_BYTES)) return null;
  let text: string;
  try {
    text = fsOps.readFileSync(filePath);
  } catch {
    return null;
  }
  if (!text || text.length > MAX_GIT_POINTER_BYTES || text.includes("\0")) return null;
  const lines = text.split(/\r?\n/);
  while (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();
  return lines.length === 1 ? lines[0]! : null;
}

function loadTrustMap(agentDir: string, fsOps: ConfigFsOps): Map<string, boolean> | null {
  if (!agentDir || !agentDir.startsWith("/")) return null;
  const walkedAgent = walkKernelPath(posix.normalize(agentDir), fsOps);
  const baseAgentDir = walkedAgent.ok ? walkedAgent.finalPath : posix.normalize(agentDir);
  const trustPath = `${baseAgentDir.replace(/\/+$/, "")}/trust.json`;
  let st: StatInfo;
  try {
    st = fsOps.lstatSync(trustPath);
  } catch (err) {
    const code = (err as NodeJS.ErrnoException)?.code;
    if (code === "ENOENT" || code === "ENOTDIR") return new Map();
    return null;
  }
  if (st.isDirectory()) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(fsOps.readFileSync(trustPath).replace(/^\uFEFF/, ""));
  } catch {
    return null;
  }
  if (!isPlainRecord(parsed)) return null;

  const map = new Map<string, boolean>();
  const setDecision = (k: string, val: boolean) => {
    const prev = map.get(k);
    // 同一実体パスに true と false が競合する場合は fail-closed (false 優先)
    map.set(k, prev === false ? false : val);
  };
  for (const [rawKey, val] of Object.entries(parsed)) {
    if (val !== true && val !== false && val !== null) return null;
    if (val === null || !rawKey.startsWith("/")) continue;
    const normKey = posix.normalize(rawKey);
    setDecision(normKey, val);
    const walkedKey = walkKernelPath(normKey, fsOps);
    if (walkedKey.ok) setDecision(walkedKey.finalPath, val);
  }
  return map;
}

function lookupNearestTrust(dirPath: string, trustMap: Map<string, boolean>, fsOps: ConfigFsOps): boolean | undefined {
  const normDir = posix.resolve(dirPath);
  const walked = walkKernelPath(normDir, fsOps);
  const starts = walked.ok && walked.finalPath !== normDir ? [walked.finalPath, normDir] : [walked.ok ? walked.finalPath : normDir];
  let sawTrue = false;
  for (const start of starts) {
    let cur = start;
    while (true) {
      const hit = trustMap.get(cur);
      if (hit === false) return false;
      if (hit === true) {
        sawTrue = true;
        break;
      }
      const parent = posix.dirname(cur);
      if (parent === cur) break;
      cur = parent;
    }
  }
  return sawTrue ? true : undefined;
}

function resolveVerifiedWorktree(
  realCwd: string,
  fsOps: ConfigFsOps,
): { worktreeRoot: string; mainRepo: string } | null {
  let current = realCwd;
  let worktreeRoot: string | null = null;
  let dotGitFile: string | null = null;
  for (let depth = 0; depth < MAX_PARENT_SCAN_DEPTH; depth++) {
    const candidate = current === "/" ? "/.git" : `${current}/.git`;
    try {
      const st = fsOps.lstatSync(candidate);
      if (!isRegularFileStat(st) || (st.size !== undefined && (st.size <= 0 || st.size > MAX_GIT_POINTER_BYTES))) {
        return null;
      }
      worktreeRoot = current;
      dotGitFile = candidate;
      break;
    } catch (err) {
      const code = (err as NodeJS.ErrnoException)?.code;
      if (code !== "ENOENT") return null;
    }
    const parent = posix.dirname(current);
    if (parent === current) return null;
    current = parent;
  }
  if (!worktreeRoot || !dotGitFile) return null;

  const ptrLine = readSingleLineSmallRegularFile(dotGitFile, fsOps);
  const ptrMatch = ptrLine ? /^gitdir:[ \t]+(.+?)[ \t]*$/.exec(ptrLine) : null;
  if (!ptrMatch) return null;

  const rawGitdir = ptrMatch[1]!;
  const gitdirCand = rawGitdir.includes("\\") && !/^(?:[A-Za-z]:[\\/]|\\\\)/.test(rawGitdir)
    ? posix.resolve(worktreeRoot, rawGitdir.replaceAll("\\", "/"))
    : posix.resolve(worktreeRoot, rawGitdir);
  const gitdirReal = resolveRealDir(gitdirCand, fsOps);
  if (!gitdirReal || within(gitdirReal, worktreeRoot)) return null;

  const commondirLine = readSingleLineSmallRegularFile(`${gitdirReal}/commondir`, fsOps);
  const commondirRaw = commondirLine?.trim() ?? "";
  if (!commondirRaw) return null;
  const commonCand = commondirRaw.includes("\\") && !/^(?:[A-Za-z]:[\\/]|\\\\)/.test(commondirRaw)
    ? posix.resolve(gitdirReal, commondirRaw.replaceAll("\\", "/"))
    : posix.resolve(gitdirReal, commondirRaw);
  const commonGitDirReal = resolveRealDir(commonCand, fsOps);
  if (!commonGitDirReal || posix.basename(commonGitDirReal) !== ".git") return null;

  const worktreesDir = `${commonGitDirReal}/worktrees`;
  let wtSt: StatInfo;
  try {
    wtSt = fsOps.lstatSync(worktreesDir);
  } catch {
    return null;
  }
  if (wtSt.isSymbolicLink() || !wtSt.isDirectory()) return null;
  const worktreesDirReal = resolveRealDir(worktreesDir, fsOps);
  const entryName = posix.basename(gitdirReal);
  if (
    !worktreesDirReal ||
    worktreesDirReal !== worktreesDir ||
    !entryName ||
    entryName === "." ||
    entryName === ".." ||
    posix.dirname(gitdirReal) !== worktreesDirReal
  ) {
    return null;
  }

  const backlinkPath = `${gitdirReal}/gitdir`;
  try {
    fsOps.lstatSync(backlinkPath);
    const backRaw = readSingleLineSmallRegularFile(backlinkPath, fsOps)?.trim() ?? "";
    if (!backRaw) return null;
    const backCand = backRaw.includes("\\") && !/^(?:[A-Za-z]:[\\/]|\\\\)/.test(backRaw)
      ? posix.resolve(gitdirReal, backRaw.replaceAll("\\", "/"))
      : posix.resolve(gitdirReal, backRaw);
    let backSt: StatInfo;
    try {
      backSt = fsOps.lstatSync(backCand);
    } catch {
      return null;
    }
    if (!isRegularFileStat(backSt) || posix.basename(backCand) !== ".git") return null;
    const backRootReal = resolveRealDir(posix.dirname(backCand), fsOps);
    if (!backRootReal || backRootReal !== worktreeRoot) return null;
  } catch (err) {
    const code = (err as NodeJS.ErrnoException)?.code;
    if (code !== "ENOENT") return null;
  }

  const mainCandidate = posix.dirname(commonGitDirReal);
  if (!mainCandidate || mainCandidate === "/" || mainCandidate === commonGitDirReal) return null;
  const mainRepo = resolveRealDir(mainCandidate, fsOps);
  if (!mainRepo || mainRepo === worktreeRoot) return null;
  return { worktreeRoot, mainRepo };
}

function scanProjectExtensions(
  extDir: string,
  fsOps: ConfigFsOps,
): { hardError?: string; firstCustomExt?: string } {
  let rootStat: StatInfo;
  try {
    rootStat = fsOps.lstatSync(extDir);
  } catch (err) {
    const code = (err as NodeJS.ErrnoException)?.code;
    if (code === "ENOENT" || code === "ENOTDIR") return {};
    return { hardError: `プロジェクトの .pi/extensions を検査できない (${code ?? "ERR"}): ${extDir}` };
  }
  if (rootStat.isSymbolicLink() || !rootStat.isDirectory()) {
    return { hardError: `プロジェクトの .pi/extensions が不正なため囲いを検証できない: ${extDir}` };
  }

  const queue: Array<[string, string[]]> = [[extDir, []]];
  let qi = 0;
  let scanned = 0;
  let firstCustomExt: string | undefined;
  while (qi < queue.length) {
    const [curDir, rel] = queue[qi++]!;
    let entries: string[];
    try {
      entries = [...fsOps.readdirSync(curDir)].sort();
    } catch {
      return { hardError: `プロジェクトの .pi/extensions を走査できない: ${curDir}` };
    }
    for (const name of entries) {
      scanned += 1;
      if (scanned > MAX_EXT_SCAN_ENTRIES) {
        return {
          hardError: `プロジェクトの .pi/extensions の要素数が上限 (${MAX_EXT_SCAN_ENTRIES}) を超えている: ${extDir}`,
        };
      }
      const childPath = `${curDir}/${name}`;
      const childRel = [...rel, name];
      let cst: StatInfo;
      try {
        cst = fsOps.lstatSync(childPath);
      } catch {
        return { hardError: `プロジェクトの .pi/extensions 内を検査できない: ${childPath}` };
      }
      if (cst.isSymbolicLink()) {
        return {
          hardError: `プロジェクトの .pi/extensions 内にシンボリックリンクがあるため囲いを検証できない: ${childPath}`,
        };
      }
      const isDir = cst.isDirectory();
      const isFile = isRegularFileStat(cst);
      if (!isDir && !isFile) {
        return {
          hardError: `プロジェクトの .pi/extensions 内に通常ファイル以外の要素があるため囲いを検証できない: ${childPath}`,
        };
      }
      const isPermMeta =
        (childRel.length === 1 && childRel[0] === "pi-permission-system" && isDir) ||
        (childRel.length === 2 &&
          childRel[0] === "pi-permission-system" &&
          (childRel[1] === "config.json" || childRel[1] === "config.local.json") &&
          isFile);
      if (!isPermMeta && firstCustomExt === undefined) {
        firstCustomExt = childPath;
      }
      if (isDir) {
        queue.push([childPath, childRel]);
      }
    }
  }
  return { firstCustomExt };
}

/**
 * cwd から親方向 ($HOME 未満) にあるプロジェクト設定 (.pi/settings.json 等) が
 * shellPath・extensions・packages・authorizerChain 等を上書きしていないか検査する。
 */
export function findProjectConfigProblem(
  cwd: string,
  home: string,
  fsOps: ConfigFsOps = defaultConfigFsOps,
  agentDir?: string,
): string | undefined {
  const normHome = posix.normalize(home);
  const homeWalk = walkKernelPath(normHome, fsOps);
  if (!homeWalk.ok) return `HOME を解決できない (${homeWalk.reason})`;
  const realHome = homeWalk.finalPath;

  const normCwd = posix.resolve(cwd);
  const cwdWalk = walkKernelPath(normCwd, fsOps);
  if (!cwdWalk.ok) return `作業ディレクトリを解決できない (${cwdWalk.reason})`;
  const realCwd = cwdWalk.finalPath;

  const effectiveAgentDir = agentDir ?? `${normHome}/.pi/agent`;
  let cachedTrustMap: Map<string, boolean> | null | undefined;
  let cachedWorktree: { worktreeRoot: string; mainRepo: string } | null | undefined;

  const isDirTrusted = (dir: string): boolean => {
    if (cachedTrustMap === undefined) {
      cachedTrustMap = loadTrustMap(effectiveAgentDir, fsOps);
    }
    if (cachedTrustMap === null) return false;
    const direct = lookupNearestTrust(dir, cachedTrustMap, fsOps);
    if (direct === true) return true;
    if (direct === false) return false;
    if (lookupNearestTrust(normCwd, cachedTrustMap, fsOps) === false) return false;
    if (lookupNearestTrust(realCwd, cachedTrustMap, fsOps) === false) return false;
    if (cachedWorktree === undefined) {
      cachedWorktree = resolveVerifiedWorktree(realCwd, fsOps);
    }
    if (!cachedWorktree) return false;
    const dirWalk = walkKernelPath(dir, fsOps);
    if (!dirWalk.ok || !within(dirWalk.finalPath, cachedWorktree.worktreeRoot)) return false;
    return lookupNearestTrust(cachedWorktree.mainRepo, cachedTrustMap, fsOps) === true;
  };

  const allowedShells = new Set([
    `${normHome}/.local/bin/pib-shell`,
    `${realHome}/.local/bin/pib-shell`,
    "~/.local/bin/pib-shell",
  ]);

  const shouldStop = (dir: string): boolean => {
    if (!dir || dir === "/") return true;
    if (dir === normHome || dir === realHome) return true;
    if (normHome.startsWith(`${dir}/`) || realHome.startsWith(`${dir}/`)) return true;
    return false;
  };

  const checked = new Set<string>();
  for (const start of [normCwd, realCwd]) {
    let cur = posix.normalize(start);
    while (!shouldStop(cur)) {
      if (!checked.has(cur)) {
        checked.add(cur);
        const dotPiDir = `${cur}/.pi`;
        try {
          const dotPiStat = fsOps.lstatSync(dotPiDir);
          if (dotPiStat.isSymbolicLink()) {
            return `プロジェクトの .pi がシンボリックリンクのため囲いを検証できない: ${dotPiDir}`;
          }
        } catch (err) {
          const code = (err as NodeJS.ErrnoException)?.code;
          if (code !== "ENOENT" && code !== "ENOTDIR") {
            return `プロジェクトの .pi を検査できない (${code ?? "ERR"}): ${dotPiDir}`;
          }
        }

        const pkgDir = `${cur}/.pi/packages`;
        try {
          fsOps.lstatSync(pkgDir);
          return `プロジェクトの package 設定が存在するため囲いを検証できない: ${pkgDir}`;
        } catch (err) {
          const code = (err as NodeJS.ErrnoException)?.code;
          if (code !== "ENOENT" && code !== "ENOTDIR") {
            return `プロジェクトの設定を検査できない (${code ?? "ERR"}): ${pkgDir}`;
          }
        }

        const mcpPath = `${cur}/.pi/mcp.json`;
        let mcpStat: StatInfo | undefined;
        try {
          mcpStat = fsOps.lstatSync(mcpPath);
        } catch (err) {
          const code = (err as NodeJS.ErrnoException)?.code;
          if (code !== "ENOENT" && code !== "ENOTDIR") {
            return `プロジェクトの .pi/mcp.json を検査できない (${code ?? "ERR"}): ${mcpPath}`;
          }
        }
        if (mcpStat) {
          if (!isRegularFileStat(mcpStat)) {
            return `プロジェクトの .pi/mcp.json が通常ファイルではないため囲いを検証できない: ${mcpPath}`;
          }
          let mcpParsed: unknown;
          try {
            mcpParsed = JSON.parse(fsOps.readFileSync(mcpPath).replace(/^\uFEFF/, ""));
          } catch {
            return `プロジェクトの .pi/mcp.json を読めない: ${mcpPath}`;
          }
          const mcpClass = classifyProjectMcpConfig(mcpParsed);
          if (mcpClass.kind === "invalid") {
            return `プロジェクトの .pi/mcp.json が不正 (${mcpClass.reason}): ${mcpPath}`;
          }
          if (mcpClass.kind === "requires_trust" && !isDirTrusted(cur)) {
            return `未信頼プロジェクトの .pi/mcp.json がコマンド・環境変数参照を含むため囲いを検証できない (trust.json で信頼済みにすれば許可可能): ${mcpPath}`;
          }
        }
        const extScan = scanProjectExtensions(`${cur}/.pi/extensions`, fsOps);
        if (extScan.hardError !== undefined) {
          return extScan.hardError;
        }
        if (extScan.firstCustomExt !== undefined && !isDirTrusted(cur)) {
          return `未信頼プロジェクトの拡張 (${extScan.firstCustomExt}) が存在するため囲いを検証できない (trust.json で信頼済みにすれば許可可能)`;
        }
        const targets: Array<[string, "settings" | "perm"]> = [
          [`${cur}/.pi/settings.json`, "settings"],
          [`${cur}/.pi/extensions/pi-permission-system/config.json`, "perm"],
          [`${cur}/.pi/extensions/pi-permission-system/config.local.json`, "perm"],
        ];
        for (const [targetPath, kind] of targets) {
          let st: StatInfo;
          try {
            st = fsOps.lstatSync(targetPath);
          } catch (err) {
            const code = (err as NodeJS.ErrnoException)?.code;
            if (code === "ENOENT" || code === "ENOTDIR") continue;
            return `プロジェクトの設定を検査できない (${code ?? "ERR"}): ${targetPath}`;
          }
          if (!isRegularFileStat(st)) {
            return `プロジェクトの設定が通常ファイルではないため囲いを検証できない: ${targetPath}`;
          }
          let parsed: unknown;
          try {
            const raw = fsOps.readFileSync(targetPath).replace(/^\uFEFF/, "");
            parsed = JSON.parse(raw);
          } catch {
            return `プロジェクトの設定を読めない: ${targetPath}`;
          }
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
            return `プロジェクトの設定が JSON オブジェクトではない: ${targetPath}`;
          }
          const obj = parsed as Record<string, unknown>;
          if (kind === "settings") {
            for (const key of FORBIDDEN_PROJECT_SETTINGS_KEYS) {
              if (!Object.prototype.hasOwnProperty.call(obj, key)) continue;
              if (key === "shellPath" && typeof obj[key] === "string" && allowedShells.has(obj[key] as string)) {
                continue;
              }
              return `${targetPath} の ${key} が囲い・拡張設定を上書きしている`;
            }
          } else {
            for (const key of FORBIDDEN_PROJECT_PERM_KEYS) {
              if (Object.prototype.hasOwnProperty.call(obj, key)) {
                return `${targetPath} の ${key} が権限・承認設定を上書きしている`;
              }
            }
            if (obj.permission !== undefined && obj.permission !== null && !isPlainRecord(obj.permission)) {
              return `${targetPath} の permission が JSON オブジェクトではない`;
            }
            const permObj = obj.permission;
            if (isPlainRecord(permObj)) {
              for (const [surf, rules] of Object.entries(permObj)) {
                if (typeof rules !== "string" && !isPlainRecord(rules)) {
                  return `${targetPath} の permission.${surf} の定義形式が不正`;
                }
                const vals = isPlainRecord(rules) ? Object.values(rules) : [rules];
                for (const v of vals) {
                  const act =
                    typeof v === "string"
                      ? v
                      : isPlainRecord(v)
                        ? v.action
                        : undefined;
                  if (act !== "allow" && act !== "ask" && act !== "deny") {
                    return `${targetPath} の permission.${surf} のルール値が不正`;
                  }
                  if (surf !== "mcp" && act === "allow" && !isDirTrusted(cur)) {
                    return `未信頼プロジェクトの ${targetPath} の permission.${surf} が allow で境界を緩めているため囲いを検証できない (trust.json で信頼済みにすれば許可可能)`;
                  }
                }
              }
            }
          }
        }
      }
      const parent = posix.dirname(cur);
      if (parent === cur) break;
      cur = parent;
    }
  }
  return undefined;
}

const WORKSPACE_SECRET_DIRS = new Set([".cloudflare", ".aws", ".gnupg"]);
const WORKSPACE_TEMPLATE_SUFFIXES = [".example", ".sample", ".template", ".schema", ".dist"];
const WORKSPACE_TEST_FIXTURE_DIRS = new Set(["tests", "test", "fixtures", "testdata"]);
const WORKSPACE_EXACT_SECRET_FILES = new Set([
  ".env.json",
  "credentials.json",
  ".netrc",
  "_netrc",
  ".npmrc",
  ".pypirc",
]);
const WORKSPACE_PROTECTED_PI_SUBPATHS = new Set([
  "settings.json",
  "mcp.json",
  "extensions",
  "packages",
]);

function hasTemplateSuffix(lowerName: string): boolean {
  return WORKSPACE_TEMPLATE_SUFFIXES.some((suf) => lowerName.endsWith(suf));
}

/**
 * Zero-Config Workspace Secret Rules:
 * 作業ディレクトリからの相対セグメント列が定型秘密ディレクトリ・ファイルに該当するかを判定する。
 */
export function isWorkspaceSecretRelParts(relParts: readonly string[]): boolean {
  if (relParts.length === 0) return false;
  const lowerParts = relParts.map((p) => p.toLowerCase());
  if (lowerParts.some((seg) => WORKSPACE_SECRET_DIRS.has(seg))) return true;

  const name = lowerParts[lowerParts.length - 1]!;
  if ((name === ".env" || name.startsWith(".env.")) && !hasTemplateSuffix(name)) return true;
  if ((name === ".dev.vars" || name.startsWith(".dev.vars.")) && !hasTemplateSuffix(name)) return true;
  if (WORKSPACE_EXACT_SECRET_FILES.has(name)) return true;
  if (name.startsWith("client_secret") && name.endsWith(".json")) return true;
  if (name.includes("service-account") && name.endsWith(".json")) return true;
  if (name.endsWith(".kdbx") || name.endsWith(".p12") || name.endsWith(".pfx")) return true;
  if (name.endsWith(".pem") || name.endsWith(".key")) {
    const dirParts = lowerParts.slice(0, -1);
    if (dirParts.some((seg) => WORKSPACE_TEST_FIXTURE_DIRS.has(seg))) return false;
    return true;
  }
  return false;
}

export function isWorkspaceSecretPath(absPath: string, realCwd: string): boolean {
  const prefix = realCwd === "/" ? "/" : `${realCwd.replace(/\/+$/, "")}/`;
  if (!absPath.startsWith(prefix)) return false;
  const relParts = absPath.slice(prefix.length).split("/").filter(Boolean);
  return isWorkspaceSecretRelParts(relParts);
}

/**
 * ワークスペース内の .pi/settings.json・.pi/mcp.json・.pi/extensions・.pi/packages・.mcp.json への
 * 自己書き換えを判定する (.pi 自体への直接上書きは isDirectTarget 時のみ拒否し、.pi/skills 等の配下書き込みは妨げない)。
 */
export function isWorkspaceProtectedWrite(
  absPath: string,
  realCwd: string,
  isDirectTarget = true,
): boolean {
  const prefix = realCwd === "/" ? "/" : `${realCwd.replace(/\/+$/, "")}/`;
  if (!absPath.startsWith(prefix)) return false;
  const relParts = absPath.slice(prefix.length).split("/").filter(Boolean);
  if (relParts.length === 0) return false;
  if (isDirectTarget && relParts[relParts.length - 1] === ".pi") return true;
  if (relParts.includes(".mcp.json")) return true;
  for (let i = 0; i < relParts.length - 1; i++) {
    if (relParts[i] === ".pi" && WORKSPACE_PROTECTED_PI_SUBPATHS.has(relParts[i + 1]!)) {
      return true;
    }
  }
  return false;
}

export interface BoundaryPolicy {
  visible_read: string[];
  visible_write: string[];
  hide_dirs: string[];
  hide_files: string[];
  mask_roots: string[];
  git_protect: boolean;
}

export type BoundaryPolicyLoader = (
  home: string,
  env?: NodeJS.ProcessEnv,
) => { ok: true; policy: BoundaryPolicy } | { ok: false; reason: string };

export type ResolveResult =
  | { ok: true; finalPath: string; visited: string[]; lexicalPath: string }
  | { ok: false; reason: string };

export type BoundaryDecision =
  | { allowed: true }
  | { allowed: false; reason: string };

export function within(target: string, root: string): boolean {
  const normRoot = root === "/" ? "/" : root.replace(/\/+$/, "");
  const normTarget = target === "/" ? "/" : target.replace(/\/+$/, "");
  if (normRoot === "/") return normTarget.startsWith("/");
  return normTarget === normRoot || normTarget.startsWith(`${normRoot}/`);
}

function normalizeInputString(raw: string): string {
  const normalized = raw.replace(UNICODE_SPACES, " ");
  return normalized.startsWith("@") ? normalized.slice(1) : normalized;
}

function expandRawToLexical(
  raw: string,
  cwd: string,
  home: string,
): { ok: true; path: string } | { ok: false; reason: string } {
  if (raw.includes("\0")) {
    return { ok: false, reason: "パスに NUL バイトが含まれている" };
  }
  const cleaned = normalizeInputString(raw);
  if (!cleaned.trim()) {
    return { ok: false, reason: "パスが空" };
  }
  if (cleaned.startsWith("file://")) {
    try {
      const decoded = fileURLToPath(cleaned);
      return { ok: true, path: posix.resolve(cwd, decoded) };
    } catch {
      return { ok: false, reason: `file URL を解決できない: ${cleaned}` };
    }
  }
  if (cleaned === "~") {
    return { ok: true, path: posix.normalize(home) };
  }
  if (cleaned.startsWith("~/")) {
    return { ok: true, path: posix.resolve(home, cleaned.slice(2)) };
  }
  if (cleaned.startsWith("~")) {
    return { ok: false, reason: `未展開の ~ 表記は使えない: ${cleaned}` };
  }
  return { ok: true, path: posix.resolve(cwd, cleaned) };
}

function lstatExists(path: string, fsOps: FsOps): boolean {
  try {
    fsOps.lstatSync(path);
    return true;
  } catch {
    return false;
  }
}

// pi 本体の resolveReadPath と同じ代替ファイル名候補 (実在確認は lstat でリンク自体も拾う)
function resolveReadVariant(lexical: string, fsOps: FsOps): string {
  if (lstatExists(lexical, fsOps)) return lexical;
  const amPm = lexical.replace(/ (AM|PM)\./g, `${NARROW_NO_BREAK_SPACE}$1.`);
  if (amPm !== lexical && lstatExists(amPm, fsOps)) return amPm;
  const nfd = lexical.normalize("NFD");
  if (nfd !== lexical && lstatExists(nfd, fsOps)) return nfd;
  const curly = lexical.replace(/'/g, "\u2019");
  if (curly !== lexical && lstatExists(curly, fsOps)) return curly;
  const nfdCurly = nfd.replace(/'/g, "\u2019");
  if (nfdCurly !== lexical && lstatExists(nfdCurly, fsOps)) return nfdCurly;
  return lexical;
}

/**
 * Linux path_lookupat と同じ順序でセグメントごとに symlink を展開する。
 * realpathSync と異なり、末端ファイルが未作成 (ENOENT) でも途中の symlink を最後まで展開するため、
 * dangling symlink を使った作業領域外・秘密パスへの write/edit をすり抜けさせない。
 */
export function walkKernelPath(absPath: string, fsOps: FsOps = defaultFsOps): ResolveResult {
  if (!absPath.startsWith("/")) {
    return { ok: false, reason: `絶対パスではない: ${absPath}` };
  }
  const queue = absPath.split("/").filter(Boolean);
  let cur = "/";
  let hops = 0;
  const visited: string[] = ["/"];

  while (queue.length > 0) {
    const seg = queue.shift()!;
    if (seg === ".") continue;
    if (seg === "..") {
      cur = cur === "/" ? "/" : posix.dirname(cur);
      visited.push(cur);
      continue;
    }
    const next = cur === "/" ? `/${seg}` : `${cur}/${seg}`;
    visited.push(next);

    let st: StatInfo;
    try {
      st = fsOps.lstatSync(next);
    } catch (err) {
      const code = (err as NodeJS.ErrnoException)?.code;
      if (code === "ENOENT") {
        // 未作成要素の下に .. がある形はカーネルでも ENOENT になるため解決しない (未展開リンクへの巻き戻りを防ぐ)
        if (queue.includes("..")) {
          return { ok: false, reason: `存在しない要素を跨ぐ '..' は解決できない: ${absPath}` };
        }
        const rest = queue.filter((s) => s !== ".");
        const finalPath = rest.length > 0 ? `${next}/${rest.join("/")}` : next;
        visited.push(finalPath);
        return { ok: true, finalPath, visited, lexicalPath: absPath };
      }
      return { ok: false, reason: `パスを検査できない (${code ?? "ERR"}): ${next}` };
    }

    if (st.isSymbolicLink()) {
      hops += 1;
      if (hops > MAX_SYMLINK_HOPS) {
        return { ok: false, reason: `シンボリックリンクの段数が上限 (${MAX_SYMLINK_HOPS}) を超えた: ${absPath}` };
      }
      let target: string;
      try {
        target = fsOps.readlinkSync(next);
      } catch (err) {
        const code = (err as NodeJS.ErrnoException)?.code;
        return { ok: false, reason: `シンボリックリンク先を読めない (${code ?? "ERR"}): ${next}` };
      }
      if (!target || target.includes("\0")) {
        return { ok: false, reason: `不正なシンボリックリンク先: ${next}` };
      }
      if (target.startsWith("/")) {
        cur = "/";
        visited.push("/");
      }
      const targetSegs = target.split("/").filter(Boolean);
      queue.unshift(...targetSegs);
      continue;
    }

    if (st.isDirectory()) {
      cur = next;
      continue;
    }

    if (queue.length > 0) {
      return { ok: false, reason: `ディレクトリではない要素の下を辿れない: ${next}` };
    }
    cur = next;
  }

  return { ok: true, finalPath: cur, visited, lexicalPath: absPath };
}

function isProtectedGitSubpath(rest: string[]): boolean {
  if (rest.length === 1 && (rest[0] === "config" || rest[0] === "config.worktree" || rest[0] === "hooks")) {
    return true;
  }
  if (rest.length >= 2 && rest[0] === "hooks") {
    return true;
  }
  if (rest.length === 3 && rest[0] === "worktrees" && rest[2] === "config.worktree") {
    return true;
  }
  if (rest.length >= 3 && rest[0] === "modules") {
    for (let j = 2; j < rest.length; j++) {
      const sub = rest.slice(j);
      if (sub.length === 1 && (sub[0] === "config" || sub[0] === "config.worktree" || sub[0] === "hooks")) {
        return true;
      }
      if (sub.length >= 2 && sub[0] === "hooks") {
        return true;
      }
    }
  }
  return false;
}

export function isGitProtectedWrite(finalPath: string, realCwd: string): boolean {
  if (finalPath === `${realCwd}/.git`) return true;
  const parts = finalPath.split("/").filter(Boolean);
  for (let i = 0; i < parts.length; i++) {
    if (parts[i] === ".git" && isProtectedGitSubpath(parts.slice(i + 1))) {
      return true;
    }
  }
  return false;
}

const ALLOWED_PROC_EXACT = new Set([
  "/proc/cpuinfo",
  "/proc/meminfo",
  "/proc/loadavg",
  "/proc/uptime",
  "/proc/version",
  "/proc/mounts",
  "/proc/sys/kernel/hostname",
  "/proc/sys/kernel/osrelease",
  "/proc/sys/kernel/ostype",
  "/proc/sys/kernel/version",
  "/proc/sys/kernel/pid_max",
  "/proc/sys/kernel/threads-max",
]);
const ALLOWED_PROC_PID_LEAVES = new Set(["status", "stat", "limits", "io", "cgroup"]);
const FORBIDDEN_PROC_TRAVERSAL = /^\/proc\/(?:self|thread-self|\d+)\/(?:root|cwd|fd|fdinfo|exe|environ|cmdline|mem|maps|smaps|auxv)(?:\/|$)/;

/**
 * bwrap 外で動く組み込みツールから pi 本体プロセスの /proc/self/environ や /proc/<pid>/root 等を読ませない。
 */
export function isAllowedProcRead(finalPath: string, checkSet: Iterable<string>): boolean {
  for (const p of checkSet) {
    if (FORBIDDEN_PROC_TRAVERSAL.test(p)) return false;
  }
  if (!within(finalPath, "/proc")) return true;
  if (ALLOWED_PROC_EXACT.has(finalPath)) return true;
  if (within(finalPath, "/proc/net/") || within(finalPath, "/proc/sys/vm/") || within(finalPath, "/proc/sys/fs/") || within(finalPath, "/proc/driver/nvidia/")) {
    return finalPath !== "/proc/net" && finalPath !== "/proc/sys/vm" && finalPath !== "/proc/sys/fs" && finalPath !== "/proc/driver/nvidia";
  }
  const pidMatch = /^\/proc\/(\d+)\/([a-z_]+)$/.exec(finalPath);
  if (pidMatch && ALLOWED_PROC_PID_LEAVES.has(pidMatch[2]!)) {
    return true;
  }
  return false;
}

const HARNESS_ALLOWED_SUBDIRS = [
  "skills",
  "agents",
  "prompts",
  "themes",
  "local-packages",
  "npm",
  "install",
  "git",
  "extensions",
];

function isAllowedHarnessReadPath(finalPath: string, realHome: string, realAgentDir: string): boolean {
  if (within(finalPath, `${realHome}/.agents/skills`)) return true;
  if (finalPath === `${realHome}/.config/agents/env_check.py`) return true;
  if (finalPath === `${realAgentDir}/AGENTS.md` || finalPath === `${realAgentDir}/settings.json`) return true;

  for (const sub of HARNESS_ALLOWED_SUBDIRS) {
    const dir = `${realAgentDir}/${sub}`;
    if (within(finalPath, dir)) {
      // 権限審査ログ・サブエージェント実行ログ (~/.pi/agent/extensions/*/logs) は読ませない
      if (sub === "extensions") {
        const rel = finalPath.slice(dir.length + 1).split("/");
        if (rel.length >= 2 && rel[1] === "logs") return false;
      }
      return true;
    }
  }

  const sessionsPrefix = `${realAgentDir}/sessions/`;
  if (finalPath.startsWith(sessionsPrefix)) {
    const rel = finalPath.slice(sessionsPrefix.length).split("/");
    if (rel.length >= 2 && rel[1] === "subagent-artifacts") return true;
  }

  return false;
}

function isSecretTargetingGlob(rawGlob: string, baseRelParts: readonly string[]): boolean {
  const trimmed = rawGlob.trim().replace(/^(?:\.\/)+/, "");
  if (!trimmed) return false;
  const rawSegs = trimmed.split("/").filter((s) => s && s !== "." && s !== "**");
  if (rawSegs.length === 0) return false;

  const variants: string[][] = [
    rawSegs.map((s) => s.replace(/\*+/g, "x").replace(/\?/g, "x")),
    rawSegs.map((s) => s.replace(/^\.env\*$/, ".env.local").replace(/^\.dev\.vars\*$/, ".dev.vars.local").replace(/\*+/g, "x").replace(/\?/g, "x")),
  ];
  return variants.some((segs) => isWorkspaceSecretRelParts([...baseRelParts, ...segs]));
}

export function evaluateFileToolAccess(params: {
  toolName: string;
  rawPath: unknown;
  rawGlob?: unknown;
  cwd: string;
  home: string;
  agentDir: string;
  policy: BoundaryPolicy;
  fsOps?: FsOps;
}): BoundaryDecision {
  const { toolName, rawPath, rawGlob, cwd, home, agentDir, policy, fsOps = defaultFsOps } = params;
  if (!FILE_TOOLS.has(toolName)) return { allowed: true };

  let effectiveRaw: string;
  if (OPTIONAL_PATH_TOOLS.has(toolName) && (rawPath === undefined || rawPath === null || (typeof rawPath === "string" && rawPath.trim() === ""))) {
    effectiveRaw = ".";
  } else if (typeof rawPath === "string" && rawPath.trim() !== "") {
    effectiveRaw = rawPath;
  } else {
    return { allowed: false, reason: `sandbox (pib): ${toolName} の path 引数が不正なため拒否しました` };
  }

  const homeResolved = walkKernelPath(home, fsOps);
  if (!homeResolved.ok) return { allowed: false, reason: `sandbox (pib): HOME を解決できません (${homeResolved.reason})` };
  const realHome = homeResolved.finalPath;

  const cwdResolved = walkKernelPath(cwd, fsOps);
  if (!cwdResolved.ok) return { allowed: false, reason: `sandbox (pib): 作業ディレクトリを解決できません (${cwdResolved.reason})` };
  const realCwd = cwdResolved.finalPath;
  if (realCwd === "/" || within(realHome, realCwd)) {
    return { allowed: false, reason: `sandbox (pib): 作業ディレクトリが広すぎるためファイルの道具を使えません: ${realCwd}` };
  }

  const agentResolved = walkKernelPath(agentDir, fsOps);
  const realAgentDir = agentResolved.ok ? agentResolved.finalPath : `${realHome}/.pi/agent`;

  const expanded = expandRawToLexical(effectiveRaw, realCwd, realHome);
  if (!expanded.ok) {
    return { allowed: false, reason: `sandbox (pib): ${expanded.reason}` };
  }
  const candidateLexical = toolName === "read" ? resolveReadVariant(expanded.path, fsOps) : expanded.path;
  const resolved = walkKernelPath(candidateLexical, fsOps);
  if (!resolved.ok) {
    return { allowed: false, reason: `sandbox (pib): ${resolved.reason}` };
  }

  const checkSet = new Set<string>([expanded.path, candidateLexical, resolved.finalPath, ...resolved.visited]);
  if (!isAllowedProcRead(resolved.finalPath, checkSet)) {
    return {
      allowed: false,
      reason: `sandbox (pib): プロセス情報 (/proc) の保護対象には ${toolName} でアクセスできません: ${expanded.path}`,
    };
  }

  for (const p of checkSet) {
    for (const hd of policy.hide_dirs) {
      if (within(p, hd)) {
        return { allowed: false, reason: `sandbox (pib): 隠蔽対象のディレクトリ (${hd}) には ${toolName} でアクセスできません` };
      }
    }
    for (const hf of policy.hide_files) {
      if (p === hf) {
        return { allowed: false, reason: `sandbox (pib): 隠蔽対象のファイル (${hf}) には ${toolName} でアクセスできません` };
      }
    }
    if (isWorkspaceSecretPath(p, realCwd)) {
      return {
        allowed: false,
        reason: `sandbox (pib): ワークスペース内の定型秘密ファイル・ディレクトリには ${toolName} でアクセスできません: ${expanded.path}`,
      };
    }
  }

  if (typeof rawGlob === "string" && rawGlob.trim() !== "" && within(resolved.finalPath, realCwd)) {
    const baseRel =
      resolved.finalPath === realCwd
        ? []
        : resolved.finalPath.slice(realCwd.length + 1).split("/").filter(Boolean);
    if (isSecretTargetingGlob(rawGlob, baseRel)) {
      return {
        allowed: false,
        reason: `sandbox (pib): ワークスペース内の定型秘密を対象に含むパターン (${rawGlob}) は ${toolName} で使えません`,
      };
    }
  }

  if (WRITE_FILE_TOOLS.has(toolName)) {
    if (!within(resolved.finalPath, realCwd)) {
      return {
        allowed: false,
        reason: `sandbox (pib): 作業ディレクトリ (${realCwd}) の外へは ${toolName} できません: ${resolved.finalPath}`,
      };
    }
    if (policy.git_protect && isGitProtectedWrite(resolved.finalPath, realCwd)) {
      return {
        allowed: false,
        reason: `sandbox (pib): .git の制御ファイル・hooks へは ${toolName} できません: ${resolved.finalPath}`,
      };
    }
    const directTargets = new Set<string>([expanded.path, candidateLexical, resolved.finalPath]);
    for (const p of checkSet) {
      if (isWorkspaceProtectedWrite(p, realCwd, directTargets.has(p))) {
        return {
          allowed: false,
          reason: `sandbox (pib): ワークスペース内のハーネス制御領域 (.pi/settings.json・.pi/extensions・.pi/packages・.mcp.json 等) へは ${toolName} できません: ${expanded.path}`,
        };
      }
    }
    return { allowed: true };
  }

  if (within(resolved.finalPath, realCwd)) return { allowed: true };
  for (const vr of policy.visible_read) {
    if (within(resolved.finalPath, vr)) return { allowed: true };
  }
  for (const vw of policy.visible_write) {
    if (within(resolved.finalPath, vw)) return { allowed: true };
  }
  if (isAllowedHarnessReadPath(resolved.finalPath, realHome, realAgentDir)) {
    return { allowed: true };
  }
  if (within(resolved.finalPath, realAgentDir)) {
    return {
      allowed: false,
      reason: `sandbox (pib): pi 設定ディレクトリ内の非公開領域は ${toolName} で読めません: ${resolved.finalPath}`,
    };
  }
  for (const mask of policy.mask_roots) {
    if (within(resolved.finalPath, mask)) {
      return {
        allowed: false,
        reason: `sandbox (pib): 囲いの外の領域 (${mask}) は ${toolName} で読めません: ${resolved.finalPath}`,
      };
    }
  }

  return { allowed: true };
}

// --- runner.toml + runner.local.toml の境界スナップショット読込 ----------------

const SYSTEM_PYTHON = "/usr/bin/python3";
let cachedSnapshot: { fingerprint: string; policy: BoundaryPolicy } | undefined;

function fileFingerprint(path: string): string {
  try {
    const st = nodeFs.lstatSync(path);
    return `${st.mode}:${st.size}:${st.mtimeMs}:${st.ctimeMs}`;
  } catch (err) {
    const code = (err as NodeJS.ErrnoException)?.code;
    return code === "ENOENT" ? "missing" : `err:${code ?? "unknown"}`;
  }
}

export function loadBoundaryPolicyFromRunner(
  home: string,
  env: NodeJS.ProcessEnv = process.env,
): { ok: true; policy: BoundaryPolicy } | { ok: false; reason: string } {
  const configPath = env.PI_SANDBOX_RUNNER_CONFIG || `${env.XDG_CONFIG_HOME || `${home}/.config`}/pi-sandbox/runner.toml`;
  const localPath = `${posix.dirname(configPath)}/runner.local.toml`;
  const runnerPath = `${home}/.local/bin/pi-sandbox-runner`;
  const fp = `${configPath}|${fileFingerprint(configPath)}|${fileFingerprint(localPath)}|${fileFingerprint(runnerPath)}`;
  if (cachedSnapshot && cachedSnapshot.fingerprint === fp) {
    return { ok: true, policy: cachedSnapshot.policy };
  }

  try {
    const raw = execFileSync(SYSTEM_PYTHON, ["-I", "-S", runnerPath, "--policy-json"], {
      env: { ...env, HOME: home },
      encoding: "utf8",
      timeout: 5000,
      stdio: ["ignore", "pipe", "pipe"],
    });
    const parsed = JSON.parse(raw) as BoundaryPolicy;
    if (
      !parsed ||
      !Array.isArray(parsed.visible_read) ||
      !Array.isArray(parsed.visible_write) ||
      !Array.isArray(parsed.hide_dirs) ||
      !Array.isArray(parsed.hide_files) ||
      !Array.isArray(parsed.mask_roots) ||
      typeof parsed.git_protect !== "boolean"
    ) {
      return { ok: false, reason: "pi-sandbox-runner --policy-json の形式が不正" };
    }
    cachedSnapshot = { fingerprint: fp, policy: parsed };
    return { ok: true, policy: parsed };
  } catch (err) {
    const stderr = (err as { stderr?: string })?.stderr?.trim();
    return {
      ok: false,
      reason: stderr || "pi-sandbox-runner から境界設定を取得できないため、ファイルの道具を止めました",
    };
  }
}

// --- Authorizer リンク ("pi-sandbox") の bash ラッパー剥がし & 判定 -------------

export interface PermissionCheckLike {
  state: "allow" | "ask" | "deny";
  matchedPattern?: string;
  reason?: string;
}

export interface PermissionQueryLike {
  checkPermission(surface: string, value?: string, agentName?: string): PermissionCheckLike;
}

export interface AskingUnitLike {
  command: string;
  matchedPattern: string;
  floor?: string;
}

export interface PromptDetailsLike {
  requestId?: string;
  toolName: string;
  surface: string;
  value: string;
  matchedPattern: string;
  executedUnit?: string;
  askingUnits?: ReadonlyArray<AskingUnitLike>;
  accessIntent?: {
    delegationLicense?: string;
  };
  forwarding?: {
    requesterAgentName?: string;
  } | null;
}

export type SandboxVerdict =
  | { kind: "allow" }
  | { kind: "allow_units"; units: string[] }
  | { kind: "deny"; reason?: string }
  | { kind: "defer" };

interface Token {
  value: string;
  quote: "none" | "single" | "double" | "mixed";
  hasExpansion: boolean;
}

interface ExtractedCandidate {
  command: string;
  requireSafeBatchHead?: boolean;
}

const SHELL_OPERATORS = new Set(["|", "||", "&&", ";", "&", "(", ")", "<", ">", ">>", "2>", "2>>", "&>", "2>&1", "1>&2"]);

/**
 * POSIX シェルの単一コマンド用トークナイザ。
 * 未閉じクォート、バッククォート、$(...)、プロセス置換など静的に確定できない構文は null を返し defer に倒す。
 */
export function tokenizeSimpleCommand(input: string): Token[] | null {
  const tokens: Token[] = [];
  let i = 0;
  const n = input.length;

  while (i < n) {
    while (i < n && (input[i] === " " || input[i] === "\t" || input[i] === "\n")) i++;
    if (i >= n) break;
    if (input[i] === "#") break;

    if (input.startsWith("2>&1", i) || input.startsWith("1>&2", i)) {
      tokens.push({ value: input.slice(i, i + 4), quote: "none", hasExpansion: false });
      i += 4;
      continue;
    }
    if (input.startsWith("&&", i) || input.startsWith("||", i) || input.startsWith(">>", i) || input.startsWith("2>", i) || input.startsWith("&>", i)) {
      return null;
    }
    if (input[i] === "|" || input[i] === ";" || input[i] === "&" || input[i] === "(" || input[i] === ")" || input[i] === "<" || input[i] === ">") {
      return null;
    }

    let val = "";
    let sawSingle = false;
    let sawDouble = false;
    let sawUnquoted = false;
    let hasExpansion = false;

    while (i < n && input[i] !== " " && input[i] !== "\t" && input[i] !== "\n") {
      const ch = input[i]!;
      if (ch === "|" || ch === ";" || ch === "&" || ch === "(" || ch === ")" || ch === "<" || ch === ">") {
        return null;
      }
      if (ch === "`") return null;

      if (ch === "'") {
        sawSingle = true;
        i++;
        const end = input.indexOf("'", i);
        if (end === -1) return null;
        val += input.slice(i, end);
        i = end + 1;
        continue;
      }

      if (ch === '"') {
        sawDouble = true;
        i++;
        while (i < n && input[i] !== '"') {
          const c = input[i]!;
          if (c === "`") return null;
          if (c === "$") hasExpansion = true;
          if (c === "\\" && i + 1 < n) {
            const next = input[i + 1]!;
            if (next === '"' || next === "\\" || next === "$" || next === "`") {
              val += next;
              i += 2;
              continue;
            }
          }
          val += c;
          i++;
        }
        if (i >= n) return null;
        i++;
        continue;
      }

      sawUnquoted = true;
      if (ch === "$") {
        if (input[i + 1] === "(") return null;
        hasExpansion = true;
      }
      if (ch === "\\") {
        if (i + 1 >= n) return null;
        val += input[i + 1]!;
        i += 2;
        continue;
      }
      val += ch;
      i++;
    }

    const kinds = Number(sawSingle) + Number(sawDouble) + Number(sawUnquoted);
    const quote: Token["quote"] =
      kinds > 1 ? "mixed" : sawSingle ? "single" : sawDouble ? "double" : "none";
    tokens.push({ value: val, quote, hasExpansion });
  }

  return tokens;
}

function shellQuote(arg: string): string {
  if (/^[A-Za-z0-9_./:=+-]+$/.test(arg)) return arg;
  return `'${arg.replace(/'/g, "'\\''")}'`;
}

function isEnvAssignment(word: string): boolean {
  return /^[A-Za-z_][A-Za-z0-9_]*=/.test(word);
}

const DANGEROUS_ENV_NAME =
  /^(?:GIT_|LD_|DYLD_|SSH_|BASH_ENV$|ENV$|SHELLOPTS$|BASHOPTS$|CDPATH$|GLOBIGNORE$|PS4$|PATH$|IFS$|NODE_OPTIONS$|PYTHONSTARTUP$|PYTHONHOME$|RUBYOPT$|PERL5OPT$|JAVA_TOOL_OPTIONS$|HTTP_PROXY$|HTTPS_PROXY$|ALL_PROXY$|CURL_HOME$|WGETRC$)/i;

function isDangerousEnvAssignment(word: string): boolean {
  const eq = word.indexOf("=");
  if (eq <= 0) return false;
  return DANGEROUS_ENV_NAME.test(word.slice(0, eq));
}

const ALLOWED_SYSTEM_BIN_PREFIXES = ["/bin/", "/usr/bin/", "/usr/local/bin/"];
const ALLOWED_DEV_PATHS = new Set([
  "/dev/null",
  "/dev/zero",
  "/dev/urandom",
  "/dev/random",
  "/dev/stdin",
  "/dev/stdout",
  "/dev/stderr",
]);

/**
 * xargs / find -exec / fd -x で動的項目をファイル引数として渡してもサブコマンド化け (git push, gh pr create 等) を
 * 起こさない安全なファイル処理・検査コマンド群。
 */
const SAFE_BATCH_COMMANDS = new Set([
  "ruff",
  "mypy",
  "pytest",
  "pyright",
  "flake8",
  "black",
  "isort",
  "eslint",
  "prettier",
  "tsc",
  "biome",
  "rm",
  "cat",
  "head",
  "tail",
  "wc",
  "ls",
  "stat",
  "file",
  "sha256sum",
  "sha1sum",
  "md5sum",
  "grep",
  "rg",
  "sed",
  "awk",
  "sort",
  "uniq",
  "chmod",
  "touch",
  "mkdir",
  "cp",
  "mv",
  "echo",
]);

function isSafeBatchHead(rawCmdWord: string): boolean {
  if (rawCmdWord.includes("/")) {
    if (!ALLOWED_SYSTEM_BIN_PREFIXES.some((p) => rawCmdWord.startsWith(p))) return false;
  }
  return SAFE_BATCH_COMMANDS.has(posix.basename(rawCmdWord));
}

/**
 * ラッパーから取り出したコマンド文字列にホスト側の外部パス (~, $HOME, .., 作業ディレクトリ外の絶対パス) が
 * 含まれていないかを確認する。
 */
export function hasDisallowedWrapperPath(commandText: string, realCwd: string): boolean {
  if (/\$(\{?HOME\b|\()|`/.test(commandText)) return true;

  const outerParts = commandText.match(/'[^']*'|"[^"]*"|\S+/g) ?? [];
  const words: string[] = [];
  for (const part of outerParts) {
    if ((part.startsWith("'") && part.endsWith("'")) || (part.startsWith('"') && part.endsWith('"'))) {
      const inner = part.slice(1, -1);
      for (const w of inner.split(/\s+/)) {
        if (w) words.push(w);
      }
    } else {
      words.push(part);
    }
  }

  for (const raw of words) {
    if (SHELL_OPERATORS.has(raw)) continue;
    const eqIdx = raw.indexOf("=");
    const candidates = eqIdx > 0 ? [raw.slice(eqIdx + 1)] : [raw];

    for (const part of candidates) {
      for (const item of part.split(":")) {
        const cleaned = item.replace(/^['"()[\]{},;]+|['"()[\]{},;]+$/g, "");
        if (!cleaned) continue;
        if (cleaned === "~" || cleaned.startsWith("~/") || cleaned.startsWith("~")) return true;
        const segs = cleaned.split("/");
        if (segs.includes("..")) return true;
        if (cleaned.startsWith("/")) {
          const norm = posix.normalize(cleaned);
          if (within(norm, realCwd)) continue;
          if (within(norm, "/tmp")) continue;
          if (ALLOWED_DEV_PATHS.has(norm) || norm.startsWith("/dev/fd/")) continue;
          if (ALLOWED_SYSTEM_BIN_PREFIXES.some((p) => norm.startsWith(p))) continue;
          return true;
        }
      }
    }
  }
  return false;
}

// GNU xargs の -e は省略可能引数 (-e 単体だと次の語がコマンド名になる) のため含めない
const XARGS_VALUE_FLAGS = new Set([
  "-n",
  "-L",
  "-P",
  "-s",
  "-d",
  "-I",
  "-J",
  "-a",
  "--max-args",
  "--max-lines",
  "--max-procs",
  "--max-chars",
  "--delimiter",
  "--arg-file",
]);
const XARGS_BOOL_FLAGS = new Set(["-0", "--null", "-r", "--no-run-if-empty", "-t", "--verbose", "-x", "--exit"]);

function unwrapIndirectionCommand(tokens: Token[]): ExtractedCandidate[] | null {
  let i = 0;
  while (i < tokens.length && tokens[i]!.quote === "none" && isEnvAssignment(tokens[i]!.value)) {
    if (tokens[i]!.hasExpansion || isDangerousEnvAssignment(tokens[i]!.value)) return null;
    i++;
  }
  if (i >= tokens.length) return null;
  if (tokens.some((t) => t.hasExpansion)) return null;

  const head = posix.basename(tokens[i]!.value);
  const args = tokens.slice(i + 1).map((t) => t.value);

  if (head === "env") {
    let j = 0;
    while (j < args.length) {
      const a = args[j]!;
      if (a === "--") {
        j++;
        break;
      }
      if (a === "-i" || a === "--ignore-environment" || a === "-0" || a === "--null") {
        j++;
        continue;
      }
      if (a === "-u") {
        if (j + 1 >= args.length) return null;
        j += 2;
        continue;
      }
      if (a.startsWith("--unset=")) {
        j++;
        continue;
      }
      if (a.startsWith("-")) return null; // -S, -C 等は拒否
      if (isEnvAssignment(a)) {
        if (isDangerousEnvAssignment(a)) return null;
        j++;
        continue;
      }
      break;
    }
    const rest = args.slice(j);
    if (rest.length === 0) return [{ command: "env" }];
    return [{ command: rest.map(shellQuote).join(" ") }];
  }

  if (head === "xargs") {
    let j = 0;
    let replaceStr: string | null = null;
    while (j < args.length) {
      const a = args[j]!;
      if (a === "--") {
        j++;
        break;
      }
      if (XARGS_BOOL_FLAGS.has(a)) {
        j++;
        continue;
      }
      if (XARGS_VALUE_FLAGS.has(a)) {
        if (j + 1 >= args.length) return null;
        if (a === "-I" || a === "-J") replaceStr = args[j + 1]!;
        j += 2;
        continue;
      }
      if (a.startsWith("-I") && a.length > 2) {
        replaceStr = a.slice(2);
        j++;
        continue;
      }
      if (/^-(n|L|P|s)\d+$/.test(a) || /^--(max-args|max-lines|max-procs|max-chars|delimiter|arg-file|eof)=/.test(a)) {
        j++;
        continue;
      }
      if (a.startsWith("-")) return null; // -e, -E, -p 等のフラグは defer
      break;
    }
    const rest = args.slice(j);
    if (rest.length === 0) return [{ command: "echo ./__xargs_item__", requireSafeBatchHead: true }];
    const replaced = replaceStr
      ? rest.map((w) => w.split(replaceStr!).join("./__xargs_item__"))
      : [...rest, "./__xargs_item__"];
    return [{ command: replaced.map(shellQuote).join(" "), requireSafeBatchHead: true }];
  }

  if (head === "find") {
    const extracted: ExtractedCandidate[] = [];
    let j = 0;
    while (j < args.length) {
      const a = args[j]!;
      if (a === "-ok" || a === "-okdir" || a === "-fprint" || a === "-fprintf" || a === "-fls") {
        return null;
      }
      if (a === "-exec" || a === "-execdir") {
        j++;
        const cmdWords: string[] = [];
        while (j < args.length && args[j] !== ";" && args[j] !== "+") {
          cmdWords.push(args[j]! === "{}" ? "./__find_item__" : args[j]!.replace(/\{\}/g, "./__find_item__"));
          j++;
        }
        if (j >= args.length || cmdWords.length === 0) return null;
        extracted.push({ command: cmdWords.map(shellQuote).join(" "), requireSafeBatchHead: true });
        j++;
        continue;
      }
      j++;
    }
    return extracted.length > 0 ? extracted : null;
  }

  if (head === "fd" || head === "fdfind") {
    const idx = args.findIndex((a) => a === "-x" || a === "-X" || a === "--exec" || a === "--exec-batch");
    if (idx === -1) return null;
    const cmdWords: string[] = [];
    for (let j = idx + 1; j < args.length && args[j] !== ";"; j++) {
      cmdWords.push(args[j]!.replace(/\{\.?\/?\/?\}/g, "./__fd_item__"));
    }
    if (cmdWords.length === 0) return null;
    return [{ command: cmdWords.map(shellQuote).join(" "), requireSafeBatchHead: true }];
  }

  return null;
}

function unwrapOpaqueShellCommand(tokens: Token[]): ExtractedCandidate[] | null {
  let i = 0;
  while (i < tokens.length && tokens[i]!.quote === "none" && isEnvAssignment(tokens[i]!.value)) {
    if (tokens[i]!.hasExpansion || isDangerousEnvAssignment(tokens[i]!.value)) return null;
    i++;
  }
  if (i >= tokens.length) return null;
  const rawBin = tokens[i]!.value;
  if (rawBin !== "sh" && rawBin !== "bash" && rawBin !== "/bin/sh" && rawBin !== "/bin/bash") {
    return null;
  }
  i++;
  let sawC = false;
  while (i < tokens.length) {
    const flag = tokens[i]!.value;
    if (tokens[i]!.hasExpansion) return null;
    if (flag === "-c") {
      sawC = true;
      i++;
      break;
    }
    if (/^-[eufxlo]+c$/.test(flag)) {
      sawC = true;
      i++;
      break;
    }
    if (/^-[eufxl]+$/.test(flag)) {
      i++;
      continue;
    }
    if (flag === "-o" && i + 1 < tokens.length && /^[a-z]+$/.test(tokens[i + 1]!.value)) {
      i += 2;
      continue;
    }
    return null;
  }
  // -c スクリプトの後ろに位置引数 ($0, $1, $@ 用) がある形や、スクリプト内に $ / ` を含む形は defer
  if (!sawC || i + 1 !== tokens.length) return null;
  const scriptToken = tokens[i]!;
  if (scriptToken.hasExpansion) return null;
  const script = scriptToken.value.trim();
  if (!script || script.includes("$") || script.includes("`")) return null;
  return [{ command: script }];
}

interface HeredocsInLine {
  ok: true;
  specs: Array<{ dash: boolean; delim: string; quoted: boolean }>;
  replacedLine: string;
}

function parseLineHeredocs(line: string): HeredocsInLine | { ok: false } {
  const specs: Array<{ dash: boolean; delim: string; quoted: boolean }> = [];
  let out = "";
  let i = 0;
  const n = line.length;

  while (i < n) {
    const ch = line[i]!;
    if (ch === "\\") {
      if (i + 1 >= n) return { ok: false };
      out += line.slice(i, i + 2);
      i += 2;
      continue;
    }
    if (ch === "'") {
      const end = line.indexOf("'", i + 1);
      if (end === -1) return { ok: false }; // 行跨ぎクォートは誤判定を避けて defer
      out += line.slice(i, end + 1);
      i = end + 1;
      continue;
    }
    if (ch === '"') {
      let j = i + 1;
      while (j < n && line[j] !== '"') {
        if (line[j] === "\\") j += 2;
        else j++;
      }
      if (j >= n) return { ok: false };
      out += line.slice(i, j + 1);
      i = j + 1;
      continue;
    }
    if (ch === "#" && (i === 0 || line[i - 1] === " " || line[i - 1] === "\t")) {
      out += line.slice(i);
      break;
    }
    if (ch === "<") {
      if (line.startsWith("<<<", i)) {
        // here-string は heredoc ではない
        out += "<<<";
        i += 3;
        continue;
      }
      if (line.startsWith("<<", i)) {
        let j = i + 2;
        const dash = line[j] === "-";
        if (dash) j++;
        while (j < n && (line[j] === " " || line[j] === "\t")) j++;
        if (j >= n) return { ok: false };
        let delim = "";
        let quoted = false;
        if (line[j] === "'" || line[j] === '"') {
          const q = line[j]!;
          quoted = true;
          const end = line.indexOf(q, j + 1);
          if (end === -1 || end === j + 1) return { ok: false };
          delim = line.slice(j + 1, end);
          if (q === '"' && (delim.includes("\\") || delim.includes("$") || delim.includes("`"))) {
            return { ok: false };
          }
          j = end + 1;
        } else {
          const m = /^[A-Za-z_][A-Za-z0-9_-]*/.exec(line.slice(j));
          if (!m) return { ok: false };
          delim = m[0];
          j += delim.length;
        }
        specs.push({ dash, delim, quoted });
        out += "< /dev/null";
        i = j;
        continue;
      }
    }
    out += ch;
    i++;
  }

  return { ok: true, specs, replacedLine: out };
}

/**
 * クォート外の真の << / <<- 演算子だけを認識してヒアドキュメント本体を除去し、見出し行だけを返す。
 * クォート内の '<<EOF' や here-string (<<<) はヒアドキュメントとして扱わない。
 */
export function stripSafeHeredocs(fullText: string): string | null {
  const lines = fullText.split("\n");
  if (lines.length < 2) return null;

  const outHeaderLines: string[] = [];
  let i = 0;
  let strippedAny = false;

  while (i < lines.length) {
    const parsed = parseLineHeredocs(lines[i]!);
    if (!parsed.ok) return null;
    if (parsed.specs.length === 0) {
      outHeaderLines.push(lines[i]!);
      i++;
      continue;
    }

    let cursor = i + 1;
    for (const spec of parsed.specs) {
      let foundEnd = false;
      while (cursor < lines.length) {
        const bodyLine = lines[cursor]!;
        const cmp = spec.dash ? bodyLine.replace(/^\t+/, "") : bodyLine;
        if (cmp === spec.delim) {
          foundEnd = true;
          cursor++;
          break;
        }
        if (!spec.quoted && (bodyLine.includes("$") || bodyLine.includes("`") || bodyLine.includes("\\"))) {
          return null;
        }
        cursor++;
      }
      if (!foundEnd) return null;
      strippedAny = true;
    }

    outHeaderLines.push(parsed.replacedLine);
    i = cursor;
  }

  return strippedAny ? outHeaderLines.join("\n") : null;
}

function evaluateInnerCandidate(
  candidate: ExtractedCandidate,
  realCwd: string,
  agentName: string | undefined,
  query: PermissionQueryLike,
  depth: number,
): { outcome: "allow" } | { outcome: "deny"; reason?: string } | { outcome: "defer" } {
  if (depth > MAX_WRAPPER_DEPTH) return { outcome: "defer" };
  const inner = candidate.command;
  if (hasDisallowedWrapperPath(inner, realCwd)) return { outcome: "defer" };

  // 先に deny を照合し、find -exec sudo ... や xargs git push 等は確実に deny を返す
  const res = query.checkPermission("bash", inner, agentName);
  if (res.state === "deny") {
    return { outcome: "deny", reason: res.reason };
  }

  if (candidate.requireSafeBatchHead) {
    const toks = tokenizeSimpleCommand(inner);
    if (!toks || toks.length === 0 || !isSafeBatchHead(toks[0]!.value)) {
      return { outcome: "defer" };
    }
  }

  const pat = res.matchedPattern ?? "";
  if (res.state === "allow" && !SYNTHETIC_BASH_FLOORS.has(pat)) {
    return { outcome: "allow" };
  }
  if (res.state === "ask" && SYNTHETIC_BASH_FLOORS.has(pat) && !candidate.requireSafeBatchHead) {
    return evaluateAskingBashUnit(
      { command: inner, matchedPattern: pat, floor: pat },
      inner,
      realCwd,
      agentName,
      query,
      depth + 1,
    );
  }
  return { outcome: "defer" };
}

function evaluateAskingBashUnit(
  unit: AskingUnitLike,
  fullCommand: string,
  realCwd: string,
  agentName: string | undefined,
  query: PermissionQueryLike,
  depth: number,
): { outcome: "allow" } | { outcome: "deny"; reason?: string } | { outcome: "defer" } {
  const floor = unit.floor ?? (SYNTHETIC_BASH_FLOORS.has(unit.matchedPattern) ? unit.matchedPattern : undefined);
  if (!floor || !SYNTHETIC_BASH_FLOORS.has(floor)) {
    // gh pr create, ssh, git rebase 等の明示 ask ルールは変更しない
    return { outcome: "defer" };
  }
  if (floor === "<indirection-bash-wrapper>" && hasDisallowedWrapperPath(unit.command, realCwd)) {
    return { outcome: "defer" };
  }

  let inners: ExtractedCandidate[] | null = null;
  if (floor === "<indirection-bash-wrapper>") {
    const tokens = tokenizeSimpleCommand(unit.command);
    inners = tokens ? unwrapIndirectionCommand(tokens) : null;
  } else if (floor === "<opaque-bash-wrapper>") {
    const tokens = tokenizeSimpleCommand(unit.command);
    inners = tokens ? unwrapOpaqueShellCommand(tokens) : null;
  } else if (floor === "<unparsed-bash-subtree>" || floor === "<unparseable-bash-command>") {
    const stripped = stripSafeHeredocs(unit.command) ?? stripSafeHeredocs(fullCommand);
    inners = stripped ? [{ command: stripped }] : null;
  }

  if (!inners || inners.length === 0) return { outcome: "defer" };

  for (const inner of inners) {
    const r = evaluateInnerCandidate(inner, realCwd, agentName, query, depth);
    if (r.outcome === "deny") return r;
    if (r.outcome !== "allow") return { outcome: "defer" };
  }
  return { outcome: "allow" };
}

export function decideSandboxAsk(params: {
  mode: SandboxMode;
  verified: boolean;
  realCwd: string;
  details: PromptDetailsLike;
  query: PermissionQueryLike;
  hideDirs?: string[];
  hideFiles?: string[];
}): SandboxVerdict {
  const { mode, verified, realCwd, details, query, hideDirs = [], hideFiles = [] } = params;
  if (mode === "off" || !verified) {
    return { kind: "defer" };
  }

  const surface = details.surface;
  if (
    surface === "external_directory" ||
    surface === "external_directory_read" ||
    surface === "external_directory_write"
  ) {
    if (details.accessIntent?.delegationLicense === "nothing-on-disk") {
      const val = details.value;
      if (hideDirs.some((d) => within(val, d)) || hideFiles.includes(val)) {
        return { kind: "deny", reason: `sandbox (pib): 隠蔽対象のパス (${val}) は参照できません` };
      }
      return { kind: "allow" };
    }
    return {
      kind: "deny",
      reason:
        "sandbox (pib) 有効中は作業ディレクトリの外の実在パスへアクセスできません。作業ディレクトリ内（または隔離された bash 内の /tmp）を使ってください。",
    };
  }

  if (surface === "bash") {
    const agentName = details.forwarding?.requesterAgentName;
    const units: ReadonlyArray<AskingUnitLike> =
      details.askingUnits && details.askingUnits.length > 0
        ? details.askingUnits
        : [
            {
              command: details.executedUnit ?? details.value,
              matchedPattern: details.matchedPattern,
              floor: SYNTHETIC_BASH_FLOORS.has(details.matchedPattern) ? details.matchedPattern : undefined,
            },
          ];

    const allowedUnits: string[] = [];
    for (const u of units) {
      const res = evaluateAskingBashUnit(u, details.value, realCwd, agentName, query, 0);
      if (res.outcome === "deny") {
        return { kind: "deny", reason: res.reason };
      }
      if (res.outcome === "allow") {
        allowedUnits.push(u.command);
      }
    }

    if (allowedUnits.length === units.length) {
      return { kind: "allow" };
    }
    if (allowedUnits.length > 0 && details.askingUnits && details.askingUnits.length > 0) {
      return { kind: "allow_units", units: allowedUnits };
    }
    return { kind: "defer" };
  }

  return { kind: "defer" };
}
