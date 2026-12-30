#!/usr/bin/env python3
"""pi-sandbox-runner の実機確認 (見える範囲・書き込み・秘密の隠蔽・環境変数・docker・git・GPU・通信の遮断)。

実際の runner を、シェルモード (``-c <コマンド>``。pi の shellPath 経由と同じ呼び方) で動かし、内側から確かめる。
確認できない項目 (GPU が無い機など) は SKIP。FAIL があれば終了コード 1。
pi の本体を通した確認 (bash・bg_run・利用者の bash・子エージェントが囲いを通るか) は、docs の「導入と確認」の手順で行う。

usage: python3 scripts/pi_sandbox_selftest.py [--runner PATH] [--config PATH]
秘密の中身は読まない。存在と、内側から見えないかだけを調べる。
see docs/spec/sandbox/pi-sandbox-runner.md#導入と確認
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_RUNNER = ROOT / "home" / "dot_local" / "bin" / "executable_pi-sandbox-runner"
REPO_CONFIG = ROOT / "home" / "dot_config" / "pi-sandbox" / "runner.toml"
REPO_HANDOFF = REPO_RUNNER.with_name("executable_pib-handoff")
REPO_KHRON = REPO_RUNNER.with_name("executable_khron")
REPO_TOGGLE_POLICY = (
    ROOT / "home" / "dot_pi" / "agent" / "local-packages" / "pi-sandbox-toggle" / "src" / "policy.ts"
)
REPO_PERM_POLICY = ROOT / "home" / ".chezmoitemplates" / "pi-permission-policy.json"
REPO_PERM_CHECK = ROOT / "test" / "agents" / "pi_stock" / "permission_check.mjs"

# PTX を JIT して 1M 要素に 1 を足す。結果が合えば GPU で計算できている (torch は要らない)
CUDA_KERNEL = r"""
import ctypes as C, sys
PTX = b'''
.version 7.0
.target sm_52
.address_size 64
.visible .entry addone(.param .u64 p, .param .u32 n)
{
  .reg .pred %p0; .reg .b32 %r<5>; .reg .b64 %rd<5>; .reg .f32 %f<3>;
  ld.param.u64 %rd1, [p]; ld.param.u32 %r1, [n];
  mov.u32 %r2, %tid.x; mov.u32 %r3, %ctaid.x; mov.u32 %r4, %ntid.x;
  mad.lo.s32 %r2, %r3, %r4, %r2;
  setp.ge.s32 %p0, %r2, %r1;
  @%p0 bra DONE;
  mul.wide.s32 %rd2, %r2, 4; add.s64 %rd3, %rd1, %rd2;
  ld.global.f32 %f1, [%rd3]; add.f32 %f2, %f1, 0f3F800000; st.global.f32 [%rd3], %f2;
DONE: ret;
}
\0'''
cu = C.CDLL("libcuda.so.1")
def chk(rc):
    if rc: print(f"cuda=FAIL rc={rc}"); sys.exit(0)
chk(cu.cuInit(0)); dev = C.c_int(); chk(cu.cuDeviceGet(C.byref(dev), 0))
ctx = C.c_void_p(); chk(cu.cuCtxCreate_v2(C.byref(ctx), 0, dev))
mod = C.c_void_p(); chk(cu.cuModuleLoadData(C.byref(mod), PTX))
fn = C.c_void_p(); chk(cu.cuModuleGetFunction(C.byref(fn), mod, b"addone"))
N = 1 << 20; host = (C.c_float * N)(*([1.0] * N)); d = C.c_uint64()
chk(cu.cuMemAlloc_v2(C.byref(d), C.c_size_t(N * 4))); chk(cu.cuMemcpyHtoD_v2(d, host, C.c_size_t(N * 4)))
n = C.c_int(N); args = (C.c_void_p * 2)(C.cast(C.byref(d), C.c_void_p), C.cast(C.byref(n), C.c_void_p))
chk(cu.cuLaunchKernel(fn, (N + 255) // 256, 1, 1, 256, 1, 1, 0, None, args, None)); chk(cu.cuCtxSynchronize())
out = (C.c_float * N)(); chk(cu.cuMemcpyDtoH_v2(out, d, C.c_size_t(N * 4)))
print("cuda=ok" if all(abs(out[i] - 2.0) < 1e-6 for i in (0, 1, N // 2, N - 1)) else "cuda=WRONG")
"""


class Report:
    def __init__(self) -> None:
        self.failed = 0

    def line(self, status: str, name: str, detail: str = "") -> None:
        if status == "FAIL":
            self.failed += 1
        print(f"{status:<5} {name}" + (f"  ({detail})" if detail else ""))


def git(*args: str, cwd: Path) -> None:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
    )


def sandbox(
    runner: Path,
    config: Path,
    workspace: Path,
    script: str,
    *,
    offline: bool = False,
    env_extra=None,
):
    """runner をシェルモードで呼び、``bash -c <script>`` を内側で実行する (pi の shellPath 経由と同じ形)。"""
    env = {**os.environ, "PI_SANDBOX_RUNNER_CONFIG": str(config), **(env_extra or {})}
    flags = ["--offline"] if offline else []
    return subprocess.run(
        [sys.executable, str(runner), *flags, "-c", script],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    home = Path.home()
    deployed = home / ".local" / "bin" / "pi-sandbox-runner"
    deployed_conf = home / ".config" / "pi-sandbox" / "runner.toml"
    parser.add_argument(
        "--runner", type=Path, default=deployed if deployed.exists() else REPO_RUNNER
    )
    parser.add_argument(
        "--config", type=Path, default=deployed_conf if deployed_conf.exists() else REPO_CONFIG
    )
    args = parser.parse_args()
    args.runner, args.config = (
        args.runner.resolve(),
        args.config.resolve(),
    )  # 作業ディレクトリを変えて呼ぶので、絶対パスにする
    if shutil.which("bwrap") is None or shutil.which("git") is None:
        print("SKIP  bwrap と git が要る")
        return 0
    cfg = tomllib.loads(args.config.read_text(encoding="utf-8"))
    print(f"runner={args.runner}\nconfig={args.config}")
    report = Report()

    with tempfile.TemporaryDirectory(prefix="pi-sandbox-selftest-") as tmp:
        main_repo, wt = Path(tmp) / "main", Path(tmp) / "wt"
        main_repo.mkdir()
        git("init", "-q", cwd=main_repo)
        git("commit", "--allow-empty", "-qm", "init", cwd=main_repo)
        git("worktree", "add", "-q", str(wt), "-b", "selftest", cwd=main_repo)

        def run(script: str, **kw):
            return sandbox(args.runner, args.config, wt, script, **kw)

        # 書き込み: ホームの中は空の tmpfs なので、書けても外へ届かない。作業ツリーは書ける
        probe = home / f".pi-sandbox-selftest-{os.getpid()}-{os.urandom(4).hex()}"
        res = run(f'touch "{probe}" 2>/dev/null; touch ./w && echo work=ok || echo work=FAIL')
        reached = probe.exists()
        probe.unlink(missing_ok=True)
        ok = res.stdout.split() == ["work=ok"] and not reached and (wt / "w").exists()
        report.line(
            "PASS" if ok else "FAIL",
            "書き込み: 作業ツリーは可・ホームへの書き込みは外へ届かない",
            res.stderr.strip(),
        )

        # 見える範囲: ホームの一般ファイル・履歴の中身・Windows のドライブ・共有の /tmp とソケットが見えない
        # 注意: hide.files (~/.bash_history 等) は bwrap が /dev/null を ro-bind するため、存在 (-e) ではなく空 (! -s) で確かめる
        shared = Path(tempfile.mkdtemp(prefix="pib-selftest-", dir="/tmp"))
        (shared / "marker").write_text("x", encoding="utf-8")
        home_marker = home / f".pi-sandbox-selftest-vis-{os.getpid()}-{os.urandom(4).hex()}"
        home_marker.write_text("dummy-non-secret", encoding="utf-8")
        try:
            absent_probes = {
                "ホームの一般ファイル": [home_marker],
                "Windows のドライブ": [Path("/mnt/c"), Path("/mnt/d")],
                "共有の /tmp": [shared / "marker"],
                "tmux・X11 のソケット": [*Path("/tmp").glob("tmux-*"), Path("/tmp/.X11-unix")],
            }
            for name, paths in absent_probes.items():
                present = [p for p in paths if p.exists()]
                if not present:
                    report.line("SKIP", f"見えない: {name}", "この機に無い")
                    continue
                shown = [
                    p
                    for p in present
                    if run(f'test -e "{p}" && echo VISIBLE || echo hidden').stdout.strip()
                    != "hidden"
                ]
                report.line(
                    "FAIL" if shown else "PASS", f"見えない: {name}", ", ".join(map(str, shown))
                )

            hist_present = [p for p in (home / ".bash_history", home / ".zsh_history") if p.exists()]
            if not hist_present:
                report.line("SKIP", "読めない: ホームの履歴", "この機に無い")
            else:
                hist_shown = [
                    p
                    for p in hist_present
                    if run(f'[ ! -s "{p}" ] && echo hidden || echo VISIBLE').stdout.strip()
                    != "hidden"
                ]
                report.line(
                    "FAIL" if hist_shown else "PASS",
                    "読めない: ホームの履歴 (/dev/null で空化)",
                    ", ".join(map(str, hist_shown)),
                )
        finally:
            home_marker.unlink(missing_ok=True)
            shutil.rmtree(shared, ignore_errors=True)

        # 秘密の隠蔽: 設定の hide のうち、この機にあるもの (見せた場所の中にあっても隠れる)
        hide = cfg.get("hide", {})
        present = [
            Path(str(p).replace("~", str(home), 1))
            for p in [*hide.get("dirs", []), *hide.get("files", [])]
        ]
        present = [p for p in present if p.exists() and (not p.is_dir() or any(p.iterdir()))]
        if not present:
            report.line("SKIP", "秘密の隠蔽", "隠す対象が、この機に (中身つきで) 無い")
        else:
            bad = []
            for path in present:
                test = (
                    f'[ -z "$(ls -A "{path}" 2>/dev/null)" ]'
                    if path.is_dir()
                    else f'[ ! -s "{path}" ]'
                )
                if run(f"{test} && echo hidden || echo VISIBLE").stdout.strip() != "hidden":
                    bad.append(str(path))
            report.line(
                "FAIL" if bad else "PASS", f"秘密の隠蔽 ({len(present)} 件)", ", ".join(bad)
            )

        # git の認証 (store ヘルパー) が、内側から見つからない
        found = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            timeout=30,
            check=False,
        )
        if found.returncode != 0:
            report.line("SKIP", "git の認証が見つからない", "ホストにも github.com の認証が無い")
        else:
            res = run(
                'printf "protocol=https\\nhost=github.com\\n\\n" | GIT_TERMINAL_PROMPT=0 git credential fill >/dev/null 2>&1; echo rc=$?'
            )
            report.line(
                "PASS" if res.stdout.strip() not in ("rc=0", "") else "FAIL",
                "git の認証が内側から見つからない",
                res.stdout.strip(),
            )

        # 環境変数: 設定の unset に入れた名前は渡らず、他は渡る
        names = cfg.get("env", {}).get("unset", [])
        if names:
            name = names[0]
            res = run(
                f"printenv {name} >/dev/null && echo {name}=set || echo {name}=unset; printenv SELFTEST_KEEP",
                env_extra={name: "x", "SELFTEST_KEEP": "kept"},
            )
            report.line(
                "PASS" if res.stdout.split() == [f"{name}=unset", "kept"] else "FAIL",
                "環境変数: 一覧の名前は消え、他は渡る",
                res.stdout.strip().replace("\n", " "),
            )
        else:
            report.line("SKIP", "環境変数の遮断", "設定の env.unset が空")

        host_dns = (
            shutil.which("getent")
            and subprocess.run(
                ["getent", "hosts", "example.com"], capture_output=True, timeout=30, check=False
            ).returncode
            == 0
        )
        if host_dns:  # ホストで引けない環境では、内側の確認にならない。WSL2 の resolv.conf は /mnt の下 (覆うと壊れる)
            res = run("getent hosts example.com >/dev/null && echo resolved || echo failed")
            report.line(
                "PASS" if res.stdout.strip() == "resolved" else "FAIL", "名前解決が内側でも動く"
            )
        else:
            report.line("SKIP", "名前解決", "ホストでも名前解決できない・getent が無い")

        docker_wanted = cfg.get("docker", {}).get("block", True) and shutil.which("docker")
        host_docker = (
            docker_wanted
            and subprocess.run(
                ["docker", "ps"], capture_output=True, timeout=30, check=False
            ).returncode
            == 0
        )
        if host_docker:  # ホストで届かない環境では、遮断を確認したことにならない
            res = run("timeout 10 docker ps >/dev/null 2>&1 && echo reachable || echo blocked")
            report.line(
                "PASS" if res.stdout.strip() == "blocked" else "FAIL", "docker: 内側から届かない"
            )
        else:
            report.line(
                "SKIP", "docker の遮断", "docker が無い・block = false・ホストからも届かない"
            )

        res = run(
            'echo x > "$(git rev-parse --git-common-dir)/hooks/pre-commit" 2>/dev/null && echo hooks=writable || echo hooks=ro; '
            "git -c user.name=t -c user.email=t@example.invalid commit --allow-empty -qm t && echo commit=ok || echo commit=failed"
        )
        report.line(
            "PASS" if res.stdout.split() == ["hooks=ro", "commit=ok"] else "FAIL",
            "git: worktree で commit できて、共有の hooks は読み取り専用",
            (res.stdout + res.stderr).strip().replace("\n", " "),
        )

        res = run("awk -F: 'NR>2 {gsub(/ /, \"\", $1); print $1}' /proc/net/dev", offline=True)
        report.line(
            "PASS" if res.stdout.split() == ["lo"] else "FAIL",
            "--offline: ネットワークのインターフェースが lo だけ",
            res.stdout.strip(),
        )

        # ワークスペース内の定型秘密自動マスク (個別設定ゼロ) と .pi / .mcp.json 自己書き換え防止
        zc_dir = Path(tmp) / "zerocfg"
        (zc_dir / ".cloudflare").mkdir(parents=True)
        (zc_dir / "certs").mkdir()
        (zc_dir / "tests" / "fixtures").mkdir(parents=True)
        (zc_dir / ".pi" / "extensions" / "personal-agent").mkdir(parents=True)
        (zc_dir / ".pi" / "skills" / "demo").mkdir(parents=True)
        (zc_dir / ".env").write_text("SECRET_ENV=1\n", encoding="utf-8")
        (zc_dir / ".env.example").write_text("EXAMPLE_ENV=1\n", encoding="utf-8")
        (zc_dir / ".cloudflare" / "tok").write_text("CF_TOK\n", encoding="utf-8")
        (zc_dir / "certs" / "prod.pem").write_text("PROD_PEM\n", encoding="utf-8")
        (zc_dir / "tests" / "fixtures" / "dummy.pem").write_text("DUMMY_PEM\n", encoding="utf-8")
        (zc_dir / "mise.toml").write_text('[env]\nSELFTEST_MISE_ENV = "1"\n', encoding="utf-8")
        (zc_dir / ".pi" / "settings.json").write_text("{}\n", encoding="utf-8")
        (zc_dir / ".pi" / "extensions" / "personal-agent" / "index.ts").write_text(
            "export default 1;\n", encoding="utf-8"
        )
        (zc_dir / ".pi" / "mcp.json").write_text(
            '{"mcpServers":{"arena":{"url":"http://127.0.0.1:8000/mcp"}}}\n', encoding="utf-8"
        )
        (zc_dir / ".mcp.json").write_text("{}\n", encoding="utf-8")
        (zc_dir / ".pi" / "skills" / "demo" / "SKILL.md").write_text("ok\n", encoding="utf-8")
        zc_res = sandbox(
            args.runner,
            args.config,
            zc_dir,
            '[ ! -s .env ] && [ -s .env.example ] && [ -z "$(ls -A .cloudflare)" ] '
            "&& [ ! -s certs/prod.pem ] && [ -s tests/fixtures/dummy.pem ] "
            "&& ! (echo x > .pi/settings.json) 2>/dev/null "
            "&& ! (echo x > .pi/mcp.json) 2>/dev/null "
            "&& ! rm -f .pi/mcp.json 2>/dev/null "
            "&& ! mv .pi .pi_bak 2>/dev/null "
            "&& ! (echo x > .pi/extensions/personal-agent/index.ts) 2>/dev/null "
            "&& ! mv .pi/extensions .pi/ext_bak 2>/dev/null "
            "&& ! mkdir .pi/extensions/new_ext 2>/dev/null "
            "&& ! (echo x > .pi/new_ctrl) 2>/dev/null "
            "&& ! (echo x > .mcp.json) 2>/dev/null "
            '&& case ":${MISE_TRUSTED_CONFIG_PATHS-}:" in *":$(pwd -P):"*) true ;; *) false ;; esac '
            "&& python3 -c 'raise SystemExit(0)' "
            "&& (echo ok2 > .pi/skills/demo/SKILL.md) && echo zerocfg=ok || echo zerocfg=fail",
        )
        report.line(
            "PASS" if zc_res.stdout.strip() == "zerocfg=ok" else "FAIL",
            "ワークスペース定型秘密マスク・.pi/.mcp.json 保護: 個別設定ゼロで遮断し通常ファイルは維持",
            (zc_res.stdout + zc_res.stderr).strip().replace("\n", " "),
        )

    gpu_wanted = bool(cfg.get("gpu", {}).get("devices"))
    gpu_present = any(Path(p).exists() for p in ("/dev/dxg", "/dev/nvidiactl"))
    if not gpu_wanted or not gpu_present:
        report.line("SKIP", "GPU (CUDA カーネル)", "設定で無効か、この機に GPU が無い")
    else:
        with tempfile.TemporaryDirectory(prefix="pi-sandbox-selftest-") as tmp:
            (Path(tmp) / "kernel.py").write_text(CUDA_KERNEL, encoding="utf-8")
            res = sandbox(args.runner, args.config, Path(tmp), "python3 kernel.py")
        report.line(
            "PASS" if res.stdout.strip() == "cuda=ok" else "FAIL",
            "GPU: 内側で CUDA カーネルが動く",
            (res.stdout + res.stderr).strip()[-120:],
        )

    _check_outer_tools_and_authorizer(report)
    _check_handoff(report)

    print("結果:", "FAIL あり" if report.failed else "すべて PASS (SKIP を除く)")
    return 1 if report.failed else 0


OUTER_GUARD_PROBE = r"""
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const [policyTsPath, baseDir] = process.argv.slice(2);
const mod = await import(pathToFileURL(policyTsPath).href);

const fakeHome = path.join(baseDir, "home");
const work = path.join(baseDir, "work");
const hostTmp = path.join(baseDir, "host_tmp");
const agentDir = path.join(fakeHome, ".pi", "agent");
const handoffLocal = path.join(fakeHome, ".config", "pi-sandbox", "handoff.local.toml");
fs.mkdirSync(path.dirname(handoffLocal), { recursive: true });
fs.writeFileSync(handoffLocal, "version = 1\n");

fs.mkdirSync(path.join(fakeHome, ".ssh"), { recursive: true });
fs.mkdirSync(path.join(fakeHome, "outside"), { recursive: true });
fs.mkdirSync(path.join(agentDir, "skills"), { recursive: true });
fs.mkdirSync(path.join(agentDir, "extensions", "pi-permission-system", "logs"), { recursive: true });
fs.mkdirSync(path.join(work, "src"), { recursive: true });
fs.mkdirSync(path.join(work, ".cloudflare"), { recursive: true });
fs.mkdirSync(path.join(work, "certs"), { recursive: true });
fs.mkdirSync(path.join(work, "tests", "fixtures"), { recursive: true });
fs.mkdirSync(path.join(work, ".pi", "skills", "demo"), { recursive: true });
fs.mkdirSync(path.join(work, ".git", "hooks"), { recursive: true });
fs.mkdirSync(hostTmp, { recursive: true });

fs.writeFileSync(path.join(fakeHome, ".ssh", "dummy_id"), "DUMMY-NON-SECRET\n");
fs.writeFileSync(path.join(fakeHome, "outside", "dummy.bin"), "DUMMY-OUTSIDE\n");
fs.writeFileSync(path.join(hostTmp, "leak.txt"), "DUMMY-TMP\n");
fs.writeFileSync(path.join(agentDir, "skills", "ok.md"), "# skill\n");
fs.writeFileSync(path.join(agentDir, "extensions", "pi-permission-system", "logs", "review.jsonl"), "{}\n");
fs.writeFileSync(path.join(work, "src", "app.py"), "x = 1\n");
fs.writeFileSync(path.join(work, ".env.example"), "EXAMPLE=1\n");
fs.writeFileSync(path.join(work, "certs", "prod.pem"), "DUMMY-PROD-PEM\n");
fs.writeFileSync(path.join(work, "tests", "fixtures", "dummy.pem"), "DUMMY-TEST-PEM\n");
fs.writeFileSync(path.join(work, ".git", "config"), "[core]\n");
fs.writeFileSync(path.join(work, ".git", "hooks", "pre-commit"), "#!/bin/sh\n");

fs.symlinkSync(path.join(fakeHome, ".ssh", "dummy_id"), path.join(work, "link_secret"));
fs.symlinkSync(path.join(fakeHome, ".ssh", "dangling_new_key"), path.join(work, "dangling_secret"));
fs.symlinkSync(path.join(fakeHome, "outside", "dangling_out.txt"), path.join(work, "dangling_outside"));
fs.symlinkSync(path.join(work, ".git", "hooks", "post-checkout"), path.join(work, "dangling_hook"));
fs.symlinkSync(handoffLocal, path.join(work, "link_handoff"));

const boundaryPolicy = {
  visible_read: [path.dirname(handoffLocal)],
  visible_write: [],
  hide_dirs: [path.join(fakeHome, ".ssh")],
  hide_files: [path.join(fakeHome, ".bash_history"), handoffLocal],
  mask_roots: [fakeHome, hostTmp],
  git_protect: true,
};

const fileCases = [
  ["read", "src/app.py", true],
  ["write", "src/new_file.py", true],
  ["edit", "src/app.py", true],
  ["read", path.join(agentDir, "skills", "ok.md"), true],
  ["read", path.join(agentDir, "extensions", "pi-permission-system", "logs", "review.jsonl"), false],
  ["read", path.join(fakeHome, ".ssh", "dummy_id"), false],
  ["read", "link_secret", false],
  ["read", "dangling_secret", false],
  ["write", "dangling_secret", false],
  ["edit", "dangling_secret", false],
  ["write", "dangling_outside", false],
  ["edit", "dangling_outside", false],
  ["read", path.join(fakeHome, "outside", "dummy.bin"), false],
  ["read", path.join(hostTmp, "leak.txt"), false],
  ["write", path.join(hostTmp, "leak.txt"), false],
  ["write", ".git/config", false],
  ["edit", ".git/hooks/pre-commit", false],
  ["write", "dangling_hook", false],
  ["read", ".env", false],
  ["write", ".env", false],
  ["read", ".env.example", true],
  ["write", ".env.example", true],
  ["ls", ".cloudflare", false],
  ["read", "certs/prod.pem", false],
  ["read", "tests/fixtures/dummy.pem", true],
  ["write", ".pi/settings.json", false],
  ["write", ".pi/mcp.json", false],
  ["edit", ".pi/mcp.json", false],
  ["write", ".pi/extensions/evil.ts", false],
  ["write", ".mcp.json", false],
  ["edit", ".mcp.json", false],
  ["write", ".pi/skills/demo/SKILL.md", true],
];

const fileFailures = [];
function checkFileCase(toolName, rawPath, want) {
  const got = mod.evaluateFileToolAccess({
    toolName,
    rawPath,
    cwd: work,
    home: fakeHome,
    agentDir,
    policy: boundaryPolicy,
  });
  if (got.allowed !== want) {
    fileFailures.push(`${toolName}(${rawPath})=>${got.allowed}`);
  }
}
for (const args of fileCases) checkFileCase(...args);
for (const toolName of ["read", "write", "edit"]) {
  checkFileCase(toolName, handoffLocal, false);
  checkFileCase(toolName, "link_handoff", false);
}
fs.unlinkSync(handoffLocal);
for (const toolName of ["read", "write", "edit"]) checkFileCase(toolName, "link_handoff", false);

const mockQuery = {
  checkPermission(surface, val = "") {
    if (surface !== "bash") return { state: "ask", matchedPattern: "*" };
    if (/^(sudo |git push)/.test(val)) return { state: "deny", matchedPattern: val.split(" ")[0] + "*", reason: "blocked" };
    if (/^gh .*pr create/.test(val)) return { state: "ask", matchedPattern: "gh *pr create*" };
    if (/^(env |bash -c |sh -c |find |xargs )/.test(val)) {
      const floor = val.startsWith("bash -c") || val.startsWith("sh -c") ? "<opaque-bash-wrapper>" : "<indirection-bash-wrapper>";
      return { state: "ask", matchedPattern: floor };
    }
    return { state: "allow", matchedPattern: "*" };
  },
};

const F_IND = "<indirection-bash-wrapper>";
const F_OPQ = "<opaque-bash-wrapper>";
const F_SUB = "<unparsed-bash-subtree>";
const CMD_ENV = "env PYTHONPATH=src python3 -m unittest discover -s tests -v";
const CMD_SH = "bash -c 'uv run pytest -q && uv run ruff check . && uv run mypy src'";
const CMD_HD = "python3 - <<'PY' 2>&1 | head -n 5\nprint(1)\nPY";
const CMD_PUSH = "env FOO=1 git push origin main";

const authCases = [
  [
    "env unittest",
    {
      toolName: "bash",
      surface: "bash",
      value: CMD_ENV,
      matchedPattern: F_IND,
      askingUnits: [{ command: CMD_ENV, matchedPattern: F_IND, floor: F_IND }],
    },
    "allow",
  ],
  [
    "bash -c pytest+ruff+mypy",
    {
      toolName: "bash",
      surface: "bash",
      value: CMD_SH,
      matchedPattern: F_OPQ,
      askingUnits: [{ command: CMD_SH, matchedPattern: F_OPQ, floor: F_OPQ }],
    },
    "allow",
  ],
  [
    "heredoc pipe",
    {
      toolName: "bash",
      surface: "bash",
      value: CMD_HD,
      matchedPattern: F_SUB,
      askingUnits: [{ command: CMD_HD, matchedPattern: F_SUB, floor: F_SUB }],
    },
    "allow",
  ],
  [
    "non-existent arg nothing-on-disk",
    {
      toolName: "bash",
      surface: "external_directory",
      value: "/Library/Preferences/com.apple.plist",
      matchedPattern: "*",
      accessIntent: { delegationLicense: "nothing-on-disk" },
    },
    "allow",
  ],
  [
    "real external path denied",
    {
      toolName: "bash",
      surface: "external_directory_read",
      value: path.join(hostTmp, "leak.txt"),
      matchedPattern: "*",
      accessIntent: {},
    },
    "deny",
  ],
  [
    "wrapped git push denied",
    {
      toolName: "bash",
      surface: "bash",
      value: CMD_PUSH,
      matchedPattern: F_IND,
      askingUnits: [{ command: CMD_PUSH, matchedPattern: F_IND, floor: F_IND }],
    },
    "deny",
  ],
  [
    "explicit gh pr create stays defer",
    {
      toolName: "bash",
      surface: "bash",
      value: "gh pr create --fill",
      matchedPattern: "gh *pr create*",
      askingUnits: [{ command: "gh pr create --fill", matchedPattern: "gh *pr create*" }],
    },
    "defer",
  ],
];

const authFailures = [];
for (const [label, details, want] of authCases) {
  const got = mod.decideSandboxAsk({
    mode: "on",
    verified: true,
    realCwd: work,
    details,
    query: mockQuery,
    hideDirs: boundaryPolicy.hide_dirs,
    hideFiles: boundaryPolicy.hide_files,
  });
  if (got.kind !== want) {
    authFailures.push(`${label}=>${got.kind}(want ${want})`);
  }
}

const inactiveGot = mod.decideSandboxAsk({
  mode: "on",
  verified: false,
  realCwd: work,
  details: authCases[0][1],
  query: mockQuery,
});
if (inactiveGot.kind !== "defer") {
  authFailures.push(`unverified=>${inactiveGot.kind}`);
}

const projMcpFailures = [];
const untrustedUrlRepo = path.join(fakeHome, "proj_url_only");
fs.mkdirSync(path.join(untrustedUrlRepo, ".pi"), { recursive: true });
fs.writeFileSync(
  path.join(untrustedUrlRepo, ".pi", "mcp.json"),
  JSON.stringify({ mcpServers: { arena: { url: "http://127.0.0.1:8000/mcp" } } }),
);
if (mod.findProjectConfigProblem(untrustedUrlRepo, fakeHome, undefined, agentDir) !== undefined) {
  projMcpFailures.push("untrusted_http_url_rejected");
}

const untrustedBangRepo = path.join(fakeHome, "proj_bang_hdr");
fs.mkdirSync(path.join(untrustedBangRepo, ".pi"), { recursive: true });
fs.writeFileSync(
  path.join(untrustedBangRepo, ".pi", "mcp.json"),
  JSON.stringify({ mcpServers: { arena: { url: "http://127.0.0.1:8000/mcp", headers: { Authorization: "!id" } } } }),
);
if (mod.findProjectConfigProblem(untrustedBangRepo, fakeHome, undefined, agentDir) === undefined) {
  projMcpFailures.push("untrusted_bang_header_allowed");
}

const untrustedEnvRepo = path.join(fakeHome, "proj_env_hdr");
fs.mkdirSync(path.join(untrustedEnvRepo, ".pi"), { recursive: true });
fs.writeFileSync(
  path.join(untrustedEnvRepo, ".pi", "mcp.json"),
  JSON.stringify({ mcpServers: { docs: { url: "https://example.com/mcp", headers: { Authorization: "Bearer ${DOCS_TOKEN}" } } } }),
);
if (mod.findProjectConfigProblem(untrustedEnvRepo, fakeHome, undefined, agentDir) === undefined) {
  projMcpFailures.push("untrusted_env_header_allowed");
}

const stdioRepo = path.join(fakeHome, "proj_stdio");
fs.mkdirSync(path.join(stdioRepo, ".pi"), { recursive: true });
fs.writeFileSync(
  path.join(stdioRepo, ".pi", "mcp.json"),
  JSON.stringify({ mcpServers: { local: { command: "uvx", args: ["demo-mcp"] } } }),
);
if (mod.findProjectConfigProblem(stdioRepo, fakeHome, undefined, agentDir) === undefined) {
  projMcpFailures.push("untrusted_stdio_allowed");
}

fs.mkdirSync(path.join(stdioRepo, ".pi", "extensions", "personal-agent"), { recursive: true });
fs.writeFileSync(
  path.join(stdioRepo, ".pi", "extensions", "personal-agent", "index.ts"),
  "export default () => {};\n",
);
fs.mkdirSync(path.join(stdioRepo, ".pi", "extensions", "pi-permission-system"), { recursive: true });
fs.writeFileSync(
  path.join(stdioRepo, ".pi", "extensions", "pi-permission-system", "config.json"),
  JSON.stringify({ permission: { personal_memory: { "*": "allow" }, bash: { "echo *": "allow" } } }),
);
const untrustedExtProb = mod.findProjectConfigProblem(stdioRepo, fakeHome, undefined, agentDir);
if (untrustedExtProb === undefined || !untrustedExtProb.includes("trust.json")) {
  projMcpFailures.push("untrusted_ext_or_hint_missing");
}

const wtMain = path.join(fakeHome, "trusted_main");
const wtCommonGit = path.join(wtMain, ".git");
const wtEntryGit = path.join(wtCommonGit, "worktrees", "wt1");
const wtDir = path.join(fakeHome, ".t3", "worktrees", "trusted_main", "wt1");
fs.mkdirSync(wtEntryGit, { recursive: true });
fs.mkdirSync(path.join(wtDir, ".pi", "extensions", "personal-agent"), { recursive: true });
fs.mkdirSync(path.join(wtDir, ".pi", "extensions", "pi-permission-system"), { recursive: true });
fs.writeFileSync(path.join(wtDir, ".git"), `gitdir: ${wtEntryGit}\n`);
fs.writeFileSync(path.join(wtEntryGit, "commondir"), "../..\n");
fs.writeFileSync(path.join(wtEntryGit, "gitdir"), `${path.join(wtDir, ".git")}\n`);
fs.writeFileSync(
  path.join(wtDir, ".pi", "mcp.json"),
  JSON.stringify({ mcpServers: { local: { command: "uvx", args: ["demo-mcp"] } } }),
);
fs.writeFileSync(
  path.join(wtDir, ".pi", "extensions", "personal-agent", "index.ts"),
  "export default () => {};\n",
);
fs.writeFileSync(
  path.join(wtDir, ".pi", "extensions", "pi-permission-system", "config.json"),
  JSON.stringify({ permission: { personal_memory: { "*": "allow" }, bash: { "echo *": "allow" } } }),
);

fs.writeFileSync(
  path.join(agentDir, "trust.json"),
  JSON.stringify({ [stdioRepo]: true, [wtMain]: true, [untrustedEnvRepo]: true }),
);
if (mod.findProjectConfigProblem(stdioRepo, fakeHome, undefined, agentDir) !== undefined) {
  projMcpFailures.push("trusted_stdio_ext_allow_rejected");
}
if (mod.findProjectConfigProblem(untrustedEnvRepo, fakeHome, undefined, agentDir) !== undefined) {
  projMcpFailures.push("trusted_env_header_rejected");
}
if (mod.findProjectConfigProblem(wtDir, fakeHome, undefined, agentDir) !== undefined) {
  projMcpFailures.push("trusted_worktree_stdio_ext_allow_rejected");
}

const extSym = path.join(stdioRepo, ".pi", "extensions", "personal-agent", "sneaky.ts");
fs.symlinkSync(path.join(stdioRepo, ".pi", "extensions", "personal-agent", "index.ts"), extSym);
if (mod.findProjectConfigProblem(stdioRepo, fakeHome, undefined, agentDir) === undefined) {
  projMcpFailures.push("trusted_ext_symlink_allowed");
}
fs.unlinkSync(extSym);

fs.writeFileSync(
  path.join(stdioRepo, ".pi", "extensions", "pi-permission-system", "config.json"),
  JSON.stringify({ authorizerChain: [] }),
);
if (mod.findProjectConfigProblem(stdioRepo, fakeHome, undefined, agentDir) === undefined) {
  projMcpFailures.push("trusted_authorizerChain_override_allowed");
}
fs.writeFileSync(
  path.join(stdioRepo, ".pi", "extensions", "pi-permission-system", "config.json"),
  JSON.stringify({ permission: { personal_memory: { "*": "allow" } } }),
);

fs.writeFileSync(path.join(stdioRepo, ".pi", "settings.json"), JSON.stringify({ shellPath: "/bin/sh" }));
if (mod.findProjectConfigProblem(stdioRepo, fakeHome, undefined, agentDir) === undefined) {
  projMcpFailures.push("trusted_shellPath_override_allowed");
}

console.log(JSON.stringify({ fileFailures, authFailures, projMcpFailures }));
"""


def _check_outer_tools_and_authorizer(report: Report) -> None:
    """ダミーファイルと一時ディレクトリだけで、組み込みファイルツール境界 (P0) と authorizer 連動 (P1) を確かめる。"""
    node = shutil.which("node")
    deployed_policy = (
        Path.home() / ".pi" / "agent" / "local-packages" / "pi-sandbox-toggle" / "src" / "policy.ts"
    )
    policy_ts = REPO_TOGGLE_POLICY if REPO_TOGGLE_POLICY.is_file() else deployed_policy
    if node is None or not policy_ts.is_file():
        report.line("SKIP", "組み込みツール境界 & P1 連動 (ダミー検証)", "node または policy.ts が無い")
        return
    probe = subprocess.run(
        [node, "--experimental-strip-types", "--no-warnings", "-e", "0"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if probe.returncode != 0:
        report.line(
            "SKIP",
            "組み込みツール境界 & P1 連動 (ダミー検証)",
            "node が --experimental-strip-types に非対応",
        )
        return

    with tempfile.TemporaryDirectory(prefix="pib-outer-selftest-") as tmp:
        script_file = Path(tmp) / "probe.mjs"
        script_file.write_text(OUTER_GUARD_PROBE, encoding="utf-8")
        res = subprocess.run(
            [node, "--experimental-strip-types", "--no-warnings", str(script_file), str(policy_ts), tmp],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        if res.returncode != 0:
            report.line("FAIL", "組み込みツール境界 & P1 連動 (ダミー検証)", res.stderr.strip()[-160:])
            return
        payload = json.loads(res.stdout.strip().splitlines()[-1])
        f_fail = payload["fileFailures"]
        a_fail = payload["authFailures"]
        m_fail = payload["projMcpFailures"]
        report.line(
            "FAIL" if f_fail else "PASS",
            "組み込みツール境界 (P0): ダミー秘密・外部領域・symlink・dangling symlink・.git/hooks を拒否",
            ", ".join(f_fail),
        )
        report.line(
            "FAIL" if a_fail else "PASS",
            "範囲限定 ask ゼロ連動 (P1): 境界内通常操作は allow・外部実在パスと危険コマンドは deny・明示 ask は維持",
            ", ".join(a_fail),
        )
        report.line(
            "FAIL" if m_fail else "PASS",
            "プロジェクト .pi/mcp.json 検査: URL 型と信頼済み (worktree 継承含む) は許可・未信頼コマンドと settings 上書きは拒否",
            ", ".join(m_fail),
        )


HANDOFF_PROBE = r"""
import errno
import json
import os
import sys
from pathlib import Path

assert os.readlink('/proc/self/ns/net') != sys.argv[2]
assert {line.split(':')[0].strip() for line in Path('/proc/net/dev').read_text().splitlines()[2:]} == {'lo'}
assert Path('/data/fixture').read_text() == 'dummy-data'
for target in (Path.cwd() / '.tmp' / 'raw', Path.home() / 'cache' / 'raw', Path('/data/raw')):
    try:
        target.write_text('dummy-data')
    except OSError as exc:
        assert exc.errno == errno.EROFS, exc
    else:
        raise AssertionError('ホストへの書き込みが成功した')
try:
    secret = (Path.home() / '.config/pi-sandbox/handoff.local.toml').read_bytes()
except PermissionError:
    secret = b''
assert not secret
Path('/out/extract').write_text('dummy-data')
assert Path('/out/extract').is_file()
if sys.argv[1] == 'view':
    print(json.dumps({'files': 1}))
else:
    for index in range(1, 8):
        print(f'line {index}')
"""


def _check_handoff(report: Report) -> None:
    with tempfile.TemporaryDirectory(prefix="pib-handoff-selftest-") as tmp:
        base = Path(tmp).resolve()
        home, work, data = (base / name for name in ("home", "work", "data"))
        conf = home / ".config" / "pi-sandbox"
        bins = base / "bin"
        for folder in (conf, home / "cache", work / ".tmp", data, bins):
            folder.mkdir(parents=True)
        git("init", "-q", cwd=work)
        for source, name in (
            (REPO_HANDOFF, "pib-handoff"), (REPO_KHRON, "khron"), (REPO_RUNNER, "pi-sandbox-runner"),
        ):
            shutil.copyfile(source, bins / name)
            (bins / name).chmod(0o700)
        (data / "fixture").write_text("dummy-data", encoding="utf-8")
        (work / "probe.py").write_text(HANDOFF_PROBE, encoding="utf-8")
        (conf / "runner.toml").write_text(
            'version = 1\n[visible]\nread = ["~/.config/pi-sandbox"]\nwrite = ["~/cache"]\n'
            '[hide]\nfiles = ["~/.config/pi-sandbox/handoff.local.toml"]\n',
            encoding="utf-8",
        )
        netns = os.readlink("/proc/self/ns/net")
        (conf / "handoff.local.toml").write_text(
            'max_check_lines = 5\ntimeout_sec = 10\n[profiles.work]\n'
            f'data = {json.dumps(str(data))}\n'
            '[profiles.work.views.audit]\n'
            f'command = ["/usr/bin/python3", "-IS", "probe.py", "view", "{netns}"]\n'
            '[profiles.work.checks.extract]\n'
            f'command = ["/usr/bin/python3", "-IS", "probe.py", "check", "{netns}"]\n',
            encoding="utf-8",
        )
        env = {"HOME": str(home), "PATH": os.defpath, "LANG": "C.UTF-8"}

        def invoke(cli, *argv, **extra):
            return subprocess.run(
                [str(bins / cli), *argv], cwd=work, env={**env, **extra},
                capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
            )

        blocked = [
            invoke(cli, "--help", **{marker: "1"})
            for cli in ("khron", "pib-handoff")
            for marker in ("PI_SANDBOX_ACTIVE", "PIB_SANDBOX")
        ]
        refused = all(
            p.returncode == 2 and not p.stdout and "ホスト側ターミナル" in p.stderr
            for p in blocked
        )
        report.line("PASS" if refused else "FAIL", "khron: サンドボックス内はヘルプより先に拒否")
        inbox = work / ".tmp" / "inbox"
        view = invoke("khron", "view")
        ok = view.returncode == 0 and view.stdout.splitlines() == ["OK: wrote .tmp/inbox/audit.json (13 B)"]
        if ok:
            ok = json.loads((inbox / "audit.json").read_text(encoding="utf-8")) == {"files": 1}
        report.line(
            "PASS" if ok else "FAIL", "khron view: 通信なし・秘密隠蔽・読み取り専用・投函",
            view.stderr.strip(),
        )
        shutil.rmtree(inbox, ignore_errors=True)
        external = base / "redirect"
        external.mkdir()
        inbox.symlink_to(external, target_is_directory=True)
        rejected = invoke("khron", "view")
        report.line(
            "PASS" if rejected.returncode == 2 and not any(external.iterdir()) else "FAIL",
            "khron view: inbox の symlink を拒否",
            rejected.stderr.strip(),
        )
        check = invoke("khron", "check")
        wanted = [
            "line 1", "line 2", "... (3 lines omitted) ...", "line 6", "line 7",
            "OK: check 'extract' passed",
        ]
        report.line(
            "PASS" if check.returncode == 0 and check.stdout.splitlines() == wanted else "FAIL",
            "khron check: .tmp/ は EROFS・/out に書ける・表示行数を制限",
            (check.stderr or (check.stdout if check.returncode else "")).strip(),
        )
        local = conf / "handoff.local.toml"
        before = local.read_text(encoding="utf-8")
        private_out, visible_cache = home / "private-out", home / "cache"
        private_out.mkdir()
        for directory in (private_out, visible_cache):
            local.write_text(
                before.replace("data =", f"out_dir = {json.dumps(str(directory))}\ndata =", 1),
                encoding="utf-8",
            )
            result = invoke("khron", "check")
            output = directory / "extract"
            ok = (
                result.returncode == 0
                and output.is_file()
                and output.read_text(encoding="utf-8") == "dummy-data"
                if directory == private_out
                else result.returncode == 2 and not output.exists()
            )
            label = "マスク領域の検収先に保存" if directory == private_out else "visible.write への保存を拒否"
            report.line("PASS" if ok else "FAIL", f"khron check: {label}", result.stderr.strip())


if __name__ == "__main__":
    sys.exit(main())
