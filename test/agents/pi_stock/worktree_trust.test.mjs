import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
  createWorktreeTrustHandler,
  registerWorktreeTrust,
  resolveWorktreeContext,
} from "../../../home/dot_pi/agent/local-packages/pi-worktree-trust/src/core.js";

const PACKAGE_SRC_DIR = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../../home/dot_pi/agent/local-packages/pi-worktree-trust/src",
);

async function withTempDir(fn) {
  const rawDir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-wt-trust-"));
  const dir = safeCanonical(rawDir);
  try {
    return await fn(dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

function safeCanonical(targetPath) {
  try {
    return fs.realpathSync.native(targetPath);
  } catch {
    return path.resolve(targetPath);
  }
}

/**
 * Pi 本体の ProjectTrustStore (findNearestTrustEntry) と同じく、
 * 正規化した cwd から親ディレクトリ方向へ最も近い保存済み決定を返すテスト用ストア。
 */
function createMockCodingAgent(decisionsMap, { pathApi = path, realpath = (p) => safeCanonical(p) } = {}) {
  const normalizedEntries = new Map();
  for (const [rawKey, decision] of Object.entries(decisionsMap)) {
    const canon = realpath(pathApi.resolve(rawKey));
    const key = pathApi.sep === "\\" ? canon.toLowerCase() : canon;
    normalizedEntries.set(key, { path: canon, decision });
  }

  class MockProjectTrustStore {
    constructor(agentDir) {
      this.agentDir = agentDir;
    }

    getEntry(cwd) {
      let cur = realpath(pathApi.resolve(cwd));
      for (let i = 0; i < 128; i++) {
        const key = pathApi.sep === "\\" ? cur.toLowerCase() : cur;
        if (normalizedEntries.has(key)) {
          return normalizedEntries.get(key);
        }
        const parent = pathApi.dirname(cur);
        if (parent === cur) break;
        cur = parent;
      }
      return null;
    }
  }

  return {
    ProjectTrustStore: MockProjectTrustStore,
    getAgentDir: () => "/mock/agent",
  };
}

/**
 * 本物の git worktree と同じディレクトリ・ファイル構造を純粋 FS で組み立てる。
 */
function setupWorktreeFixture(
  baseDir,
  {
    name = "wt-feature",
    relativeGitdir = false,
    backslashPointers = false,
    includeBacklink = true,
    worktreeSubpath = ["worktrees-ext", "wt-feature"],
  } = {},
) {
  const mainRepo = path.join(baseDir, "main-repo");
  const adminDir = path.join(mainRepo, ".git", "worktrees", name);
  const worktreeRoot = path.join(baseDir, ...worktreeSubpath);
  fs.mkdirSync(adminDir, { recursive: true });
  fs.mkdirSync(worktreeRoot, { recursive: true });

  const formatPointer = (target) => (backslashPointers ? target.replaceAll("/", "\\") : target);

  const rawGitdir = relativeGitdir ? path.relative(worktreeRoot, adminDir) : adminDir;
  const lineEnding = backslashPointers ? "\r\n" : "\n";
  fs.writeFileSync(path.join(worktreeRoot, ".git"), `gitdir: ${formatPointer(rawGitdir)}${lineEnding}`, "utf8");
  fs.writeFileSync(path.join(adminDir, "commondir"), `${formatPointer("../..")}${lineEnding}`, "utf8");
  if (includeBacklink) {
    const rawBacklink = relativeGitdir
      ? path.relative(adminDir, path.join(worktreeRoot, ".git"))
      : path.join(worktreeRoot, ".git");
    fs.writeFileSync(path.join(adminDir, "gitdir"), `${formatPointer(rawBacklink)}${lineEnding}`, "utf8");
  }

  return { mainRepo, adminDir, worktreeRoot };
}

function mountHandler(decisionsMap, extraOptions = {}) {
  const handlers = new Map();
  registerWorktreeTrust(
    { on: (eventName, handler) => handlers.set(eventName, handler) },
    createMockCodingAgent(decisionsMap),
    extraOptions,
  );
  const handler = handlers.get("project_trust");
  assert.equal(typeof handler, "function");
  return (cwd) => handler({ type: "project_trust", cwd }, { cwd, mode: "rpc", hasUI: false });
}

test("入口 src/index.js が @earendil-works/pi-coding-agent の静的 import 経由で project_trust を登録し動作する", async () => {
  await withTempDir(async (tmp) => {
    const { mainRepo, worktreeRoot } = setupWorktreeFixture(tmp);
    globalThis.__MOCK_PI_CODING_AGENT__ = createMockCodingAgent({ [mainRepo]: true });
    try {
      const stubPkgDir = path.join(tmp, "node_modules", "@earendil-works", "pi-coding-agent");
      fs.mkdirSync(stubPkgDir, { recursive: true });
      fs.writeFileSync(
        path.join(stubPkgDir, "package.json"),
        JSON.stringify({ name: "@earendil-works/pi-coding-agent", type: "module", exports: "./index.js" }),
        "utf8",
      );
      fs.writeFileSync(
        path.join(stubPkgDir, "index.js"),
        "export const ProjectTrustStore = globalThis.__MOCK_PI_CODING_AGENT__.ProjectTrustStore;\n" +
          "export const getAgentDir = globalThis.__MOCK_PI_CODING_AGENT__.getAgentDir;\n",
        "utf8",
      );

      const copiedPkgSrc = path.join(tmp, "pkg", "src");
      fs.mkdirSync(copiedPkgSrc, { recursive: true });
      fs.writeFileSync(path.join(tmp, "pkg", "package.json"), JSON.stringify({ type: "module" }), "utf8");
      fs.copyFileSync(path.join(PACKAGE_SRC_DIR, "core.js"), path.join(copiedPkgSrc, "core.js"));
      fs.copyFileSync(path.join(PACKAGE_SRC_DIR, "index.js"), path.join(copiedPkgSrc, "index.js"));

      const entryMod = await import(pathToFileURL(path.join(copiedPkgSrc, "index.js")).href);
      const handlers = new Map();
      entryMod.default({ on: (name, fn) => handlers.set(name, fn) });
      const res = await handlers.get("project_trust")({ type: "project_trust", cwd: worktreeRoot }, {});
      assert.deepEqual(res, { trusted: "yes", remember: false });
    } finally {
      delete globalThis.__MOCK_PI_CODING_AGENT__;
    }
  });
});

test("① 本体 decision:true の worktree（絶対 gitdir:・逆リンク有無の両方）で { trusted: 'yes', remember: false } になる", async () => {
  await withTempDir(async (tmp) => {
    const full = setupWorktreeFixture(tmp, { name: "wt-full", relativeGitdir: false, includeBacklink: true });
    const minimal = setupWorktreeFixture(tmp, {
      name: "wt-min",
      relativeGitdir: false,
      includeBacklink: false,
      worktreeSubpath: ["worktrees-ext", "wt-min"],
    });
    const decide = mountHandler({ [full.mainRepo]: true });
    assert.deepEqual(await decide(full.worktreeRoot), { trusted: "yes", remember: false });
    assert.deepEqual(await decide(minimal.worktreeRoot), { trusted: "yes", remember: false });
  });
});

test("① 本体 decision:true の worktree（相対 gitdir:・サブディレクトリ cwd）で継承される", async () => {
  await withTempDir(async (tmp) => {
    const { mainRepo, worktreeRoot } = setupWorktreeFixture(tmp, { relativeGitdir: true });
    const subDir = path.join(worktreeRoot, "packages", "sub", "deep");
    fs.mkdirSync(subDir, { recursive: true });
    const decide = mountHandler({ [mainRepo]: true });
    assert.deepEqual(await decide(subDir), { trusted: "yes", remember: false });
  });
});

test("① Windows パス区切り（相対バックスラッシュ gitdir: / commondir / CRLF）で継承される", async () => {
  await withTempDir(async (tmp) => {
    const { mainRepo, worktreeRoot } = setupWorktreeFixture(tmp, {
      relativeGitdir: true,
      backslashPointers: true,
    });
    const subDir = path.join(worktreeRoot, "src");
    fs.mkdirSync(subDir, { recursive: true });
    const decide = mountHandler({ [mainRepo]: true });
    assert.deepEqual(await decide(subDir), { trusted: "yes", remember: false });
  });
});

test("① Windows ドライブレター絶対パス・バックスラッシュ区切り・大小文字混在（path.win32 仮想 FS）で継承される", async () => {
  const files = new Map();
  const dirs = new Set([
    "C:\\",
    "C:\\Users",
    "C:\\Users\\dev",
    "C:\\Users\\dev\\repo",
    "C:\\Users\\dev\\repo\\.git",
    "C:\\Users\\dev\\repo\\.git\\worktrees",
    "C:\\Users\\dev\\repo\\.git\\worktrees\\wt1",
    "C:\\Users\\dev\\.t3",
    "C:\\Users\\dev\\.t3\\wt1",
    "C:\\Users\\dev\\.t3\\wt1\\nested",
  ]);
  files.set("C:\\Users\\dev\\.t3\\wt1\\.git", "gitdir: C:\\Users\\dev\\repo\\.git\\worktrees\\wt1\r\n");
  files.set("C:\\Users\\dev\\repo\\.git\\worktrees\\wt1\\commondir", "..\\..\r\n");
  files.set("C:\\Users\\dev\\repo\\.git\\worktrees\\wt1\\gitdir", "C:/Users/dev/.t3/wt1/.git\r\n");

  const normWin = (p) => path.win32.resolve(p);
  const findActual = (collection, target) => {
    const lower = normWin(target).toLowerCase();
    for (const item of collection) {
      const candidate = Array.isArray(item) ? item[0] : item;
      if (candidate.toLowerCase() === lower) return item;
    }
    return undefined;
  };

  const winFs = {
    lstatSync(target) {
      const fileHit = findActual(files.entries(), target);
      if (fileHit) {
        const size = Buffer.byteLength(fileHit[1], "utf8");
        return { isSymbolicLink: () => false, isFile: () => true, isDirectory: () => false, size };
      }
      const dirHit = findActual(dirs, target);
      if (dirHit) {
        return { isSymbolicLink: () => false, isFile: () => false, isDirectory: () => true, size: 0 };
      }
      const err = new Error(`ENOENT: ${target}`);
      err.code = "ENOENT";
      throw err;
    },
    statSync(target) {
      return this.lstatSync(target);
    },
    realpathSync(target) {
      const fileHit = findActual(files.entries(), target);
      if (fileHit) return fileHit[0];
      const dirHit = findActual(dirs, target);
      if (dirHit) return dirHit;
      const err = new Error(`ENOENT: ${target}`);
      err.code = "ENOENT";
      throw err;
    },
    readFileSync(target) {
      const fileHit = findActual(files.entries(), target);
      if (!fileHit) throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
      return fileHit[1];
    },
  };

  const codingAgent = createMockCodingAgent(
    { "c:\\users\\dev\\repo": true },
    { pathApi: path.win32, realpath: (p) => winFs.realpathSync(p) },
  );
  const handler = createWorktreeTrustHandler(codingAgent, {
    fs: winFs,
    path: path.win32,
  });

  const res = await handler({ type: "project_trust", cwd: "c:\\Users\\dev\\.t3\\wt1\\nested" }, {});
  assert.deepEqual(res, { trusted: "yes", remember: false });
});

test("② 本体が未信頼（null）または decision:false の worktree では { trusted: 'undecided' } になる", async () => {
  await withTempDir(async (tmp) => {
    const { mainRepo, worktreeRoot } = setupWorktreeFixture(tmp);

    const decideUntrusted = mountHandler({});
    assert.deepEqual(await decideUntrusted(worktreeRoot), { trusted: "undecided" });

    const decideDeniedMain = mountHandler({ [mainRepo]: false });
    assert.deepEqual(await decideDeniedMain(worktreeRoot), { trusted: "undecided" });
  });
});

test("③ worktree 自身または親フォルダに decision:false / true が保存済みなら本体が true でも { trusted: 'undecided' } になる", async () => {
  await withTempDir(async (tmp) => {
    const { mainRepo, worktreeRoot } = setupWorktreeFixture(tmp, {
      worktreeSubpath: ["t3-worktrees", "repo", "wt-1"],
    });
    const wtParent = path.join(tmp, "t3-worktrees");
    const wtSub = path.join(worktreeRoot, "sub");
    fs.mkdirSync(wtSub, { recursive: true });

    // worktree 自体が明示拒否
    const decideSelfFalse = mountHandler({ [mainRepo]: true, [worktreeRoot]: false });
    assert.deepEqual(await decideSelfFalse(worktreeRoot), { trusted: "undecided" });
    assert.deepEqual(await decideSelfFalse(wtSub), { trusted: "undecided" });

    // worktree の親フォルダが明示拒否
    const decideParentFalse = mountHandler({ [mainRepo]: true, [wtParent]: false });
    assert.deepEqual(await decideParentFalse(wtSub), { trusted: "undecided" });

    // worktree 自体が既に明示許可済みでも介入せず Pi 標準判定へ委ねる
    const decideSelfTrue = mountHandler({ [mainRepo]: true, [worktreeRoot]: true });
    assert.deepEqual(await decideSelfTrue(worktreeRoot), { trusted: "undecided" });
  });
});

test("④ 通常の .git ディレクトリ・非 Git フォルダ・入れ子の別リポジトリでは { trusted: 'undecided' } になる", async () => {
  await withTempDir(async (tmp) => {
    // 通常の .git ディレクトリ（かつ通常リポジトリでは ProjectTrustStore すら呼ばない）
    const normalRepo = path.join(tmp, "normal-repo");
    fs.mkdirSync(path.join(normalRepo, ".git"), { recursive: true });
    let storeCalled = false;
    const handler = createWorktreeTrustHandler(async () => {
      storeCalled = true;
      return createMockCodingAgent({ [normalRepo]: true });
    });
    assert.deepEqual(await handler({ type: "project_trust", cwd: normalRepo }, {}), { trusted: "undecided" });
    assert.equal(storeCalled, false);

    // 非 Git フォルダ
    const plainDir = path.join(tmp, "plain-dir");
    fs.mkdirSync(plainDir, { recursive: true });
    assert.deepEqual(await handler({ type: "project_trust", cwd: plainDir }, {}), { trusted: "undecided" });
    assert.equal(storeCalled, false);

    // 信頼済み worktree の内部に clone された通常の別 Git リポジトリ（親の worktree へ突き抜けない）
    const { mainRepo, worktreeRoot } = setupWorktreeFixture(tmp);
    const nestedClone = path.join(worktreeRoot, ".tmp", "external-clone");
    fs.mkdirSync(path.join(nestedClone, ".git"), { recursive: true });
    const decide = mountHandler({ [mainRepo]: true });
    assert.deepEqual(await decide(nestedClone), { trusted: "undecided" });
  });
});

test("④ 壊れた .git ファイル・巨大ファイル・存在しないパスでは例外を投げず { trusted: 'undecided' } になる", async () => {
  await withTempDir(async (tmp) => {
    const trustedMain = path.join(tmp, "trusted-main");
    fs.mkdirSync(path.join(trustedMain, ".git", "worktrees"), { recursive: true });
    const decide = mountHandler({ [trustedMain]: true });

    const cases = [
      ["empty", ""],
      ["no-prefix", "/some/path\n"],
      ["blank-target", "gitdir:    \n"],
      ["multi-line", `gitdir: ${trustedMain}/.git/worktrees/x\nextra-line\n`],
      ["nul-byte", `gitdir: ${trustedMain}/.git/worktrees/x\0evil\n`],
      ["missing-gitdir", `gitdir: ${path.join(tmp, "does-not-exist")}\n`],
      ["oversized", `gitdir: ${"a".repeat(9000)}\n`],
    ];

    for (const [label, content] of cases) {
      const dir = path.join(tmp, `bad-${label}`);
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, ".git"), content, "utf8");
      assert.deepEqual(await decide(dir), { trusted: "undecided" }, label);
    }

    assert.deepEqual(await decide(path.join(tmp, "nonexistent-cwd")), { trusted: "undecided" });
    assert.deepEqual(await decide(""), { trusted: "undecided" });
    assert.deepEqual(await decide(undefined), { trusted: "undecided" });
  });
});

test("④ 無関係な信頼済みリポジトリの .git を指す偽装 commondir や既存 worktree 盗用を拒否する", async () => {
  await withTempDir(async (tmp) => {
    const { mainRepo, adminDir } = setupWorktreeFixture(tmp, { name: "legit-wt" });
    const decide = mountHandler({ [mainRepo]: true });

    // 攻撃1: 攻撃者フォルダ内に偽 gitdir を置き、commondir だけ信頼済み mainRepo/.git を指す
    const attackerA = path.join(tmp, "attacker-commondir");
    const fakeGitdir = path.join(attackerA, "fake-admin");
    fs.mkdirSync(fakeGitdir, { recursive: true });
    fs.writeFileSync(path.join(attackerA, ".git"), `gitdir: ${fakeGitdir}\n`, "utf8");
    fs.writeFileSync(path.join(fakeGitdir, "commondir"), `${path.join(mainRepo, ".git")}\n`, "utf8");
    assert.equal(resolveWorktreeContext(attackerA), null);
    assert.deepEqual(await decide(attackerA), { trusted: "undecided" });

    // 攻撃2: 攻撃者フォルダの .git から信頼済みリポジトリの実在 .git/worktrees/legit-wt を直接指す（逆リンク不一致）
    const attackerB = path.join(tmp, "attacker-hijack");
    fs.mkdirSync(attackerB, { recursive: true });
    fs.writeFileSync(path.join(attackerB, ".git"), `gitdir: ${adminDir}\n`, "utf8");
    assert.equal(resolveWorktreeContext(attackerB), null);
    assert.deepEqual(await decide(attackerB), { trusted: "undecided" });

    // 攻撃3: ベアリポジトリ形式（commonGitDir の basename が .git でない）
    const bareHolder = path.join(tmp, "bare-holder");
    const bareRepo = path.join(bareHolder, "bare.git");
    const bareWtAdmin = path.join(bareRepo, "worktrees", "wt1");
    const bareWt = path.join(tmp, "bare-wt");
    fs.mkdirSync(bareWtAdmin, { recursive: true });
    fs.mkdirSync(bareWt, { recursive: true });
    fs.writeFileSync(path.join(bareWt, ".git"), `gitdir: ${bareWtAdmin}\n`, "utf8");
    fs.writeFileSync(path.join(bareWtAdmin, "commondir"), "../..\n", "utf8");
    fs.writeFileSync(path.join(bareWtAdmin, "gitdir"), `${path.join(bareWt, ".git")}\n`, "utf8");
    assert.equal(resolveWorktreeContext(bareWt), null);
    const decideBareHolder = mountHandler({ [bareHolder]: true });
    assert.deepEqual(await decideBareHolder(bareWt), { trusted: "undecided" });
  });
});

test("④ .git や commondir が symlink の場合は拒否する（OS 権限に依らず lstat モックでも検証）", async () => {
  await withTempDir(async (tmp) => {
    const { mainRepo, adminDir, worktreeRoot } = setupWorktreeFixture(tmp);
    const fakeWt = path.join(tmp, "symlink-dotgit-wt");
    fs.mkdirSync(fakeWt, { recursive: true });
    let createdSymlink = false;
    try {
      fs.symlinkSync(path.join(worktreeRoot, ".git"), path.join(fakeWt, ".git"));
      createdSymlink = true;
    } catch {
      // Windows 開発者モード無効時は権限エラーになるため下の lstat モックで検証する
    }
    if (createdSymlink) {
      const decide = mountHandler({ [mainRepo]: true });
      assert.deepEqual(await decide(fakeWt), { trusted: "undecided" });
    }

    for (const symlinkTarget of [
      safeCanonical(path.join(worktreeRoot, ".git")),
      safeCanonical(path.join(adminDir, "commondir")),
    ]) {
      const symlinkFs = {
        ...fs,
        lstatSync(target) {
          const real = fs.lstatSync(target);
          if (safeCanonical(target) === symlinkTarget) {
            return Object.create(real, {
              isSymbolicLink: { value: () => true },
              isFile: { value: () => false },
            });
          }
          return real;
        },
      };
      assert.equal(resolveWorktreeContext(worktreeRoot, { fs: symlinkFs }), null, symlinkTarget);
    }
  });
});

test("④ ProjectTrustStore / getAgentDir 不在や例外発生時も { trusted: 'undecided' } にフォールバックする", async () => {
  await withTempDir(async (tmp) => {
    const { worktreeRoot } = setupWorktreeFixture(tmp);

    for (const brokenMod of [
      undefined,
      {},
      { ProjectTrustStore: "not-fn", getAgentDir: () => "/a" },
      { ProjectTrustStore: class {}, getAgentDir: () => "" },
    ]) {
      const h = createWorktreeTrustHandler(brokenMod);
      assert.deepEqual(await h({ type: "project_trust", cwd: worktreeRoot }, {}), { trusted: "undecided" });
    }

    const throwingHandler = createWorktreeTrustHandler({
      getAgentDir: () => "/mock/agent",
      ProjectTrustStore: class {
        getEntry() {
          throw new Error("corrupted lock");
        }
      },
    });
    assert.deepEqual(await throwingHandler({ type: "project_trust", cwd: worktreeRoot }, {}), { trusted: "undecided" });
  });
});
