// pi-worktree-trust: 信頼済み本体リポジトリの Git worktree へ project trust を一時継承する核ロジック。
// 子プロセスを起動せず FS 読み取りのみで .git -> commondir / gitdir を双方向検証する。
// see docs/spec/agent-config-generation.md#worktree-への-project-trust-継承
import * as fs from "node:fs";
import * as path from "node:path";

const MAX_GIT_FILE_BYTES = 8192;
const MAX_PARENT_DEPTH = 256;
const undecided = () => ({ trusted: "undecided" });

function samePath(left, right, pathApi) {
  return pathApi.sep === "\\" ? left.toLowerCase() === right.toLowerCase() : left === right;
}

function isWindowsAbsolutePath(rawPath) {
  return /^(?:[A-Za-z]:[\\/]|\\\\)/.test(rawPath);
}

function realpathDir(targetPath, fsApi) {
  try {
    const resolveReal =
      typeof fsApi.realpathSync?.native === "function" ? fsApi.realpathSync.native : fsApi.realpathSync;
    const real = resolveReal.call(fsApi, targetPath);
    return fsApi.statSync(real).isDirectory() ? real : null;
  } catch {
    return null;
  }
}

function readSmallRegularFile(filePath, fsApi) {
  let st;
  try {
    st = fsApi.lstatSync(filePath);
  } catch {
    return null;
  }
  if (!st || st.isSymbolicLink() || !st.isFile() || st.size <= 0 || st.size > MAX_GIT_FILE_BYTES) {
    return null;
  }
  if (typeof fsApi.openSync !== "function") {
    try {
      const text = fsApi.readFileSync(filePath, "utf8");
      return typeof text === "string" && text.length <= MAX_GIT_FILE_BYTES && !text.includes("\0") ? text : null;
    } catch {
      return null;
    }
  }
  let fd;
  try {
    fd = fsApi.openSync(filePath, "r");
    const fst = fsApi.fstatSync(fd);
    if (!fst || fst.isSymbolicLink?.() || !fst.isFile() || fst.size <= 0 || fst.size > MAX_GIT_FILE_BYTES) {
      return null;
    }
    const buf = Buffer.allocUnsafe(fst.size);
    const bytesRead = fsApi.readSync(fd, buf, 0, fst.size, 0);
    if (bytesRead <= 0 || bytesRead > MAX_GIT_FILE_BYTES) return null;
    const text = buf.subarray(0, bytesRead).toString("utf8");
    return text.includes("\0") ? null : text;
  } catch {
    return null;
  } finally {
    if (fd !== undefined) {
      try {
        fsApi.closeSync(fd);
      } catch {
        // ignore close errors on read-only fd
      }
    }
  }
}

function splitSingleNonEmptyLine(text) {
  if (typeof text !== "string") return null;
  const lines = text.split(/\r?\n/);
  while (lines.length > 0 && lines[lines.length - 1] === "") {
    lines.pop();
  }
  return lines.length === 1 ? lines[0] : null;
}

function parseGitdirPointer(text) {
  const line = splitSingleNonEmptyLine(text);
  if (line === null) return null;
  const match = /^gitdir:[ \t]+(.+?)[ \t]*$/.exec(line);
  return match ? match[1] : null;
}

function parseCommondirValue(text) {
  const line = splitSingleNonEmptyLine(text);
  if (line === null) return null;
  const trimmed = line.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function resolveGitTargetDir(baseDir, rawTarget, fsApi, pathApi) {
  const candidates = [pathApi.resolve(baseDir, rawTarget)];
  // WSL 等の POSIX 側から Windows 形式の相対 gitdir / commondir を読む場合だけを補う。
  if (pathApi.sep === "/" && rawTarget.includes("\\") && !isWindowsAbsolutePath(rawTarget)) {
    candidates.push(pathApi.resolve(baseDir, rawTarget.replaceAll("\\", "/")));
  }
  for (const candidate of candidates) {
    try {
      if (fsApi.statSync(candidate).isDirectory()) {
        return candidate;
      }
    } catch {
      // fall through
    }
  }
  return null;
}

function resolveGitTargetFile(baseDir, rawTarget, fsApi, pathApi) {
  const candidates = [pathApi.resolve(baseDir, rawTarget)];
  if (pathApi.sep === "/" && rawTarget.includes("\\") && !isWindowsAbsolutePath(rawTarget)) {
    candidates.push(pathApi.resolve(baseDir, rawTarget.replaceAll("\\", "/")));
  }
  for (const candidate of candidates) {
    try {
      const st = fsApi.lstatSync(candidate);
      if (!st.isSymbolicLink() && st.isFile()) {
        return candidate;
      }
    } catch {
      // fall through
    }
  }
  return null;
}

function findNearestWorktreeDotGit(startDir, fsApi, pathApi) {
  let current = startDir;
  for (let depth = 0; depth < MAX_PARENT_DEPTH; depth++) {
    const dotGit = pathApi.join(current, ".git");
    try {
      const st = fsApi.lstatSync(dotGit);
      // 最初に見つかる .git が通常ディレクトリや symlink の場合は親へ突き抜けず即打ち切る。
      if (st.isSymbolicLink() || !st.isFile() || st.size <= 0 || st.size > MAX_GIT_FILE_BYTES) {
        return null;
      }
      return { worktreeRoot: current, dotGitFile: dotGit };
    } catch (err) {
      if (err?.code !== "ENOENT") {
        return null;
      }
    }
    const parent = pathApi.dirname(current);
    if (parent === current) {
      return null;
    }
    current = parent;
  }
  return null;
}

export function resolveWorktreeContext(cwd, options = {}) {
  const fsApi = options.fs ?? fs;
  const pathApi = options.path ?? path;
  if (typeof cwd !== "string" || cwd.trim() === "") {
    return null;
  }

  const cwdResolved = pathApi.resolve(cwd);
  const cwdReal = realpathDir(cwdResolved, fsApi);
  if (!cwdReal) {
    return null;
  }

  const found = findNearestWorktreeDotGit(cwdReal, fsApi, pathApi);
  if (!found) {
    return null;
  }

  const gitdirRaw = parseGitdirPointer(readSmallRegularFile(found.dotGitFile, fsApi));
  if (!gitdirRaw) {
    return null;
  }

  const gitdirResolved = resolveGitTargetDir(found.worktreeRoot, gitdirRaw, fsApi, pathApi);
  const gitdirReal = gitdirResolved ? realpathDir(gitdirResolved, fsApi) : null;
  if (!gitdirReal) {
    return null;
  }

  const commondirRaw = parseCommondirValue(readSmallRegularFile(pathApi.join(gitdirReal, "commondir"), fsApi));
  if (!commondirRaw) {
    return null;
  }

  const commonGitDirResolved = resolveGitTargetDir(gitdirReal, commondirRaw, fsApi, pathApi);
  const commonGitDirReal = commonGitDirResolved ? realpathDir(commonGitDirResolved, fsApi) : null;
  if (!commonGitDirReal || pathApi.basename(commonGitDirReal) !== ".git") {
    return null;
  }

  // <gitdirReal> が <commonGitDirReal>/worktrees/<entry> 直下であることを確認し、外部 .git への偽装 commondir を弾く。
  const worktreesDir = pathApi.join(commonGitDirReal, "worktrees");
  let worktreesStat;
  try {
    worktreesStat = fsApi.lstatSync(worktreesDir);
  } catch {
    return null;
  }
  if (!worktreesStat || worktreesStat.isSymbolicLink() || !worktreesStat.isDirectory()) {
    return null;
  }
  const worktreesDirReal = realpathDir(worktreesDir, fsApi);
  const gitdirEntry = pathApi.basename(gitdirReal);
  if (
    !worktreesDirReal ||
    !samePath(worktreesDirReal, worktreesDir, pathApi) ||
    !gitdirEntry ||
    gitdirEntry === "." ||
    gitdirEntry === ".." ||
    !samePath(pathApi.dirname(gitdirReal), worktreesDirReal, pathApi)
  ) {
    return null;
  }

  // 実 git worktree が持つ逆リンク gitdir がある場合は一致を必須とし既存エントリ盗用を弾く（最小合成フィクスチャ互換のため ENOENT のみ許容）。
  const backlinkPath = pathApi.join(gitdirReal, "gitdir");
  try {
    fsApi.lstatSync(backlinkPath);
    const backlinkRaw = splitSingleNonEmptyLine(readSmallRegularFile(backlinkPath, fsApi))?.trim() ?? "";
    const backlinkFile = backlinkRaw ? resolveGitTargetFile(gitdirReal, backlinkRaw, fsApi, pathApi) : null;
    const backlinkRootReal =
      backlinkFile && pathApi.basename(backlinkFile) === ".git"
        ? realpathDir(pathApi.dirname(backlinkFile), fsApi)
        : null;
    if (!backlinkRootReal || !samePath(backlinkRootReal, found.worktreeRoot, pathApi)) {
      return null;
    }
  } catch (err) {
    if (err?.code !== "ENOENT") {
      return null;
    }
  }

  const mainRepoCandidate = pathApi.dirname(commonGitDirReal);
  const parsedMain = pathApi.parse(mainRepoCandidate);
  if (
    !mainRepoCandidate ||
    samePath(mainRepoCandidate, commonGitDirReal, pathApi) ||
    samePath(mainRepoCandidate, parsedMain.root, pathApi)
  ) {
    return null;
  }
  const mainRepo = realpathDir(mainRepoCandidate, fsApi);
  if (!mainRepo || samePath(mainRepo, found.worktreeRoot, pathApi)) {
    return null;
  }

  return {
    cwdResolved,
    cwdReal,
    worktreeRoot: found.worktreeRoot,
    mainRepo,
  };
}

export function createWorktreeTrustHandler(codingAgent, options = {}) {
  const fsApi = options.fs ?? fs;
  const pathApi = options.path ?? path;

  return async function handleProjectTrust(event, _ctx) {
    try {
      const rawCwd = event?.cwd;
      const resolved = resolveWorktreeContext(rawCwd, { fs: fsApi, path: pathApi });
      if (!resolved) {
        return undecided();
      }

      const mod = typeof codingAgent === "function" ? await codingAgent() : codingAgent;
      const ProjectTrustStore = mod?.ProjectTrustStore;
      const getAgentDir = mod?.getAgentDir;
      if (typeof ProjectTrustStore !== "function" || typeof getAgentDir !== "function") {
        return undecided();
      }

      const agentDir = getAgentDir();
      if (typeof agentDir !== "string" || agentDir.trim() === "") {
        return undecided();
      }

      const store = new ProjectTrustStore(agentDir);
      if (typeof store?.getEntry !== "function") {
        return undecided();
      }

      const checked = new Set();
      for (const candidateCwd of [rawCwd, resolved.cwdResolved, resolved.cwdReal]) {
        if (typeof candidateCwd !== "string" || checked.has(candidateCwd)) continue;
        checked.add(candidateCwd);
        const existing = store.getEntry(candidateCwd);
        if (existing !== null && existing !== undefined) {
          return undecided();
        }
      }

      if (store.getEntry(resolved.mainRepo)?.decision === true) {
        return { trusted: "yes", remember: false };
      }
      return undecided();
    } catch {
      return undecided();
    }
  };
}

export function registerWorktreeTrust(pi, codingAgent, options = {}) {
  pi.on("project_trust", createWorktreeTrustHandler(codingAgent, options));
}
