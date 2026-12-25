#!/usr/bin/env python3
"""tachy v2 の E2E（使い捨てローカル Gitea 相手）。本番には一切触れない。

前提: gitea_sandbox.py で Gitea を起動済み（Runner 不在）。CI の結果は Commit Status API で模擬する。

  python3 test/helpers/gitea_sandbox.py up \\
      --state-dir .tmp/gitea-flow-e2e/sandbox --container gitea-flow-e2e --disable-actions
  python3 test/gitea_flow_e2e.py --state-dir .tmp/gitea-flow-e2e/sandbox
  python3 test/helpers/gitea_sandbox.py down --state-dir .tmp/gitea-flow-e2e/sandbox

検証する性質:
  1. protect が冪等（2 回目は変更なし）
  2. 保護後は main へ直 push できない
  3. CI 未報告の PR は自動マージされず、待機はタイムアウト（ゲートが効く）
  4. 失敗ステータスを報告しても PR は自動マージされない
  5. 成功ステータスが付くと予約済みの自動マージが走る（人間の操作なし）
  6. 管理者でも CI なしの API マージ（force_merge 含む）はできない
  7. 保護が無い repo でも pr が先に protect を適用し、CI の緑を待たずにはマージしない
  8. この CLI が設定した必須チェック名が満たせなくなっても、pr が張り直し、現行名の成功だけで着地する
  9. 明示した必須チェック名（導出名と違う）は、pr が書き換えない（警告だけ）
  10. 自動マージで枝が削除されても、pr --wait・status が成功する
  11. 未マージで閉じて枝を削除した PR の status は closed。cleanup はその枝を残し、マージ済みの枝だけを消す

予約が初回の pr で成立したことを示すため、ステータス更新後は PR を読んで自動マージを待つ。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from helpers.gitea_sandbox import _ensure_loopback_url, _http_json, _wait_pr_merged

TACHY = Path(__file__).resolve().parents[1] / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts" / "tachy_cli.py"
sys.path.insert(0, str(TACHY.parent))
from tachy.forge import Target  # noqa: E402
from tachy.protect import save_applied  # noqa: E402

CONTEXT = "CI Gate / ci-gate (pull_request)"
CI_YML = """\
name: CI Gate
on:
  pull_request:
jobs:
  ci-gate:
    runs-on: ubuntu-latest
    steps:
      - run: echo ok
"""

results: list[tuple[str, bool, str]] = []
TACHY_STATE: list[Path] = []  # tachy の「自動設定した必須チェック名」の記録先（ディレクトリ）。実際の ~/.config を汚さない


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


class Gitea:
    def __init__(self, base: str, token: str, owner: str) -> None:
        self.base, self.token, self.owner = _ensure_loopback_url(base), token, owner

    def api(self, method: str, path: str, body=None) -> tuple[int, object]:
        return _http_json(method, f"{self.base}/api/v1{path}", token=self.token, body=body)

    def wait_merged(self, repo: str, number: int) -> dict[str, object]:
        return _wait_pr_merged(self.base, self.owner, repo, number, self.token, timeout_sec=60)

    def git_env(self) -> dict[str, str]:
        basic = base64.b64encode(f"{self.owner}:{self.token}".encode()).decode()
        env = dict(os.environ)
        env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
                   GIT_CONFIG_KEY_0=f"http.{self.base}/.extraHeader",
                   GIT_CONFIG_VALUE_0=f"Authorization: Basic {basic}")
        return env


def git(cwd: Path, *args: str, env=None, check_rc: bool = True) -> subprocess.CompletedProcess:
    full = ["git", "-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid", *args]
    res = subprocess.run(full, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")
    if check_rc and res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失敗: {res.stderr.strip()[-300:]}")
    return res


def flow(
    cwd: Path, token_file: Path, *args: str, timeout: float = 120, on_waiting: Callable[[], None] | None = None,
) -> subprocess.CompletedProcess:
    env = dict(os.environ, GITEA_TOKEN_FILE=str(token_file), PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    state = TACHY_STATE[0]
    (state / "repos.toml").touch()
    for name in ("GITEA_TOKEN", "GITEA_URL"):
        env.pop(name, None)
    env.update(
        TACHY_STATE=str(state), TACHY_DEFAULT_TIER="fast", TACHY_REPOS_CONFIG=str(state / "repos.toml"),
        GIT_AUTHOR_NAME="e2e", GIT_AUTHOR_EMAIL="e2e@example.invalid",
        GIT_COMMITTER_NAME="e2e", GIT_COMMITTER_EMAIL="e2e@example.invalid",
        NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
    )
    cmd = [sys.executable, "-B", "-u", str(TACHY), "--forge", "gitea", "--cwd", str(cwd), *args]
    if on_waiting is None:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, timeout=timeout)

    def read_output(stream) -> str:
        lines = []
        scheduled = notified = False
        for line in stream:
            lines.append(line)
            scheduled |= "[pr] 自動マージ: scheduled" in line
            if scheduled and not notified and "[pr] 待機中:" in line:
                notified = True
                on_waiting()  # 自動マージ予約と最初の未マージ観測の後でだけ CI を緑にする。
        return "".join(lines)

    with (
        subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", env=env) as proc,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        output = executor.submit(read_output, proc.stdout)
        try:
            rc = proc.wait(timeout=timeout)
            return subprocess.CompletedProcess(cmd, rc, output.result(), "")
        finally:
            if proc.returncode is None:
                proc.kill()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", required=True)
    ap.add_argument("--keep", action="store_true", help="終了時に repo を削除しない")
    ap.add_argument("--check", help="init --apply に必須チェックのパターンを渡す（既定は workflow から導出）")
    ap.add_argument("--flow-token-file", help="tachy に使うトークン（既定: owner.token）。最小スコープの発行済みトークンの検証用")
    ap.add_argument("--control", action="store_true",
                    help="対照実験: protect を適用しないと直 push と CI なしマージができてしまうことを示す（検証が空虚でない証拠）")
    args = ap.parse_args()

    state = Path(args.state_dir)
    meta = json.loads((state / "instance.json").read_text())
    owner_token_file = state / "owner.token"
    token_file = Path(args.flow_token_file) if args.flow_token_file else owner_token_file
    base, owner = _ensure_loopback_url(meta["base_url"]), meta["owner"]
    g = Gitea(base, owner_token_file.read_text().strip(), owner)
    name = f"flow-e2e-{int(time.time())}"
    work = Path(tempfile.mkdtemp(prefix="flow-e2e-", dir=state.parent))
    TACHY_STATE.append(Path(tempfile.mkdtemp(prefix="flow-state-", dir=state.parent)))  # 作業ツリーの外（git add -A に入らない）
    flow_env = {"TACHY_STATE": str(TACHY_STATE[0])}
    this_repo = Target(base, owner, name, "origin", str(work), "gitea")

    print(f"[e2e] {base} repo={owner}/{name} work={work}")
    st, _ = g.api("POST", "/user/repos", {"name": name, "default_branch": "main", "private": True})
    assert st == 201, f"repo 作成に失敗: HTTP {st}"
    try:
        # --- 初期コミット（保護前なので直 push できる）
        git(work, "init", "-q", "-b", "main")
        (work / ".gitea/workflows").mkdir(parents=True)
        (work / ".gitea/workflows/ci.yml").write_text(CI_YML)
        (work / "README.md").write_text("e2e\n")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "chore: initial")
        git(work, "remote", "add", "origin", f"{base}/{owner}/{name}.git")
        git(work, "push", "-q", "origin", "main", env=g.git_env())

        if args.control:
            print("[control] protect を適用しない場合（これらは「通ってしまう」のが期待結果）")
            (work / "direct.txt").write_text("x")
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "direct")
            direct = git(work, "push", "origin", "main", env=g.git_env(), check_rc=False)
            check("[対照] 保護なしなら main へ直 push できてしまう", direct.returncode == 0, direct.stderr)
            git(work, "checkout", "-q", "-b", "ai/ctl")
            (work / "ctl.txt").write_text("c")
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "feat: control")
            # 現行の pr は保護を自動適用するため、対照は API を直に叩いて「ゲート無しの素の挙動」を示す
            git(work, "push", "-q", "origin", "ai/ctl", env=g.git_env())
            g.api("POST", f"/repos/{owner}/{name}/pulls", {"head": "ai/ctl", "base": "main", "title": "ctl"})
            st, _ = g.api("POST", f"/repos/{owner}/{name}/pulls/1/merge", {"Do": "squash"})
            check("[対照] 保護なしなら CI 未報告のまま API マージできてしまう", st in (200, 204), f"HTTP {st}")
            return_code = 0 if all(ok for _, ok, _ in results) else 1
            verdict = "想定どおり「ゲート無し」では通ってしまう" if return_code == 0 else "想定外（ゲート無しでも止まっている？）"
            print(f"\n[control] {verdict}")
            return return_code

        print("[1] protect")
        extra = ["--check", args.check] if args.check else []
        r1 = flow(work, token_file, "init", "--apply", *extra)
        check("protect 1 回目が成功", r1.returncode == 0, r1.stderr + r1.stdout)
        expected_ctx = args.check or CONTEXT
        check("チェック名を設定（既定は workflow から導出）", expected_ctx in r1.stdout, r1.stdout)
        r2 = flow(work, token_file, "init", "--apply", *extra)
        check("protect 2 回目は変更なし（冪等）", r2.returncode == 0 and r2.stdout.count("変更なし") == 2, r2.stdout)
        st, prot = g.api("GET", f"/repos/{owner}/{name}/branch_protections/main")
        check("API 上でも必須チェックが設定済み",
              st == 200 and prot.get("enable_status_check") and expected_ctx in (prot.get("status_check_contexts") or []),
              json.dumps(prot)[:300])

        print("[2] main への直 push")
        (work / "direct.txt").write_text("x")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "direct")
        direct = git(work, "push", "origin", "main", env=g.git_env(), check_rc=False)
        check("main へ直 push は拒否される", direct.returncode != 0, direct.stderr)
        git(work, "reset", "-q", "--hard", "HEAD~1")

        print("[3] CI 未報告の PR はマージされない")
        git(work, "checkout", "-q", "-b", "ai/ok")
        (work / "feature.txt").write_text("feature\n")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "feat: add feature", "-m", "本文")
        r = flow(work, token_file, "pr", "--wait", "12", "--interval", "2")
        check("push→PR→自動マージ予約まで進む（予約が成立している）",
              "PR 作成" in r.stdout and "自動マージ: scheduled" in r.stdout, r.stdout + r.stderr)
        check("CI 未報告では待機タイムアウト(3)", r.returncode == 3, f"rc={r.returncode} {r.stdout}")
        st, pull = g.api("GET", f"/repos/{owner}/{name}/pulls/1")
        check("未報告のうちは未マージ", st == 200 and not pull.get("merged"), json.dumps(pull)[:200])
        sha = pull["head"]["sha"]
        check("PR タイトルが最新コミット件名", pull.get("title") == "feat: add feature", pull.get("title", ""))

        print("[4] CI 失敗")
        st, _ = g.api("POST", f"/repos/{owner}/{name}/statuses/{sha}", {"state": "failure", "context": CONTEXT, "description": "e2e"})
        check("失敗ステータスが報告された", st in (200, 201), f"HTTP {st}")
        st, pull = g.api("GET", f"/repos/{owner}/{name}/pulls/1")
        check("失敗中は未マージ", st == 200 and not pull.get("merged"))

        print("[5] CI 成功 → 予約済み自動マージ")
        st, _ = g.api("POST", f"/repos/{owner}/{name}/statuses/{sha}", {"state": "success", "context": CONTEXT, "description": "e2e"})
        check("成功ステータスが報告された", st in (200, 201), f"HTTP {st}")
        pull = g.wait_merged(name, 1)
        check("成功報告だけで（再発行なしに）PR が merged", pull.get("merged") is True)
        st, _br = g.api("GET", f"/repos/{owner}/{name}/branches/ai%2Fok")
        check("マージ後に作業ブランチが削除される", st == 404, f"HTTP {st}")
        st, commits = g.api("GET", f"/repos/{owner}/{name}/commits?sha=main&limit=3")
        check("squash（親 1 つ）で取り込まれた", st == 200 and len(commits[0].get("parents", [])) == 1, json.dumps(commits)[:200])

        print("[6] 管理者でも CI なしの API マージはできない")
        git(work, "checkout", "-q", "main")
        git(work, "pull", "-q", "origin", "main", env=g.git_env())
        git(work, "checkout", "-q", "-b", "ai/bypass")
        (work / "bypass.txt").write_text("b")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "feat: bypass attempt")
        r = flow(work, token_file, "pr", "--no-auto-merge")
        check("--no-auto-merge で PR のみ作成", r.returncode == 0 and "予約しません" in r.stdout, r.stdout + r.stderr)
        st, pull = g.api("GET", f"/repos/{owner}/{name}/pulls/2")
        num = pull["number"]
        s1, _ = g.api("POST", f"/repos/{owner}/{name}/pulls/{num}/merge", {"Do": "squash"})
        s2, _ = g.api("POST", f"/repos/{owner}/{name}/pulls/{num}/merge", {"Do": "squash", "force_merge": True})
        check("通常マージ API は拒否", s1 != 200, f"HTTP {s1}")
        check("force_merge も拒否（admin 上書き禁止）", s2 != 200, f"HTTP {s2}")
        st, pull = g.api("GET", f"/repos/{owner}/{name}/pulls/{num}")
        check("バイパス試行後も未マージ", st == 200 and not pull.get("merged"))

        print("[7] 保護が無い repo でも pr が先に protect を適用する")
        st, _ = g.api("DELETE", f"/repos/{owner}/{name}/branch_protections/main")
        check("（準備）保護を外す", st in (200, 204), f"HTTP {st}")
        git(work, "checkout", "-q", "-b", "ai/gate")
        (work / "gate.txt").write_text("g")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "feat: gate")
        r = flow(work, token_file, "pr", "--wait", "12", "--interval", "2")
        check("pr が保護を自動適用してから予約する", "先に protect を適用" in r.stdout and "自動マージ: scheduled" in r.stdout,
              r.stdout + r.stderr)
        check("CI 未報告のうちは待機タイムアウト(3)", r.returncode == 3, f"rc={r.returncode} {r.stdout}")
        st, prot = g.api("GET", f"/repos/{owner}/{name}/branch_protections/main")
        check("保護（必須チェック）が張り直されている",
              st == 200 and bool(prot.get("enable_status_check")) and CONTEXT in (prot.get("status_check_contexts") or []),
              json.dumps(prot)[:300])
        st, pull = g.api("GET", f"/repos/{owner}/{name}/pulls/3")
        check("CI 未報告のうちは未マージ", st == 200 and not pull.get("merged"))

        print("[8] この CLI が設定した必須チェック名が満たせなくなっても、pr が張り直して着地できる状態にする")
        stale = "Old / gone (pull_request)"
        st, _ = g.api("PATCH", f"/repos/{owner}/{name}/branch_protections/main",
                      {"enable_status_check": True, "status_check_contexts": [stale]})
        check("（準備）古いチェック名だけを必須にする", st == 200, f"HTTP {st}")
        # 以前に pr / protect が自動で設定した名前だった、という記録（古い名前を自動設定した状態を再現する）
        save_applied(this_repo, "main", [stale], flow_env)
        git(work, "checkout", "-q", "main")
        git(work, "checkout", "-q", "-b", "ai/stale")
        (work / "stale.txt").write_text("s")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "feat: stale")
        r = flow(work, token_file, "pr", "--wait", "12", "--interval", "2")
        check("pr が古い必須チェックを検出して張り直す", "張り直します" in r.stdout and "自動マージ: scheduled" in r.stdout,
              r.stdout + r.stderr)
        st, prot = g.api("GET", f"/repos/{owner}/{name}/branch_protections/main")
        ctxs = (prot or {}).get("status_check_contexts") or []
        check("必須チェックが現行の workflow の名前になる", st == 200 and ctxs == [CONTEXT], json.dumps(prot)[:300])
        st, pull = g.api("GET", f"/repos/{owner}/{name}/pulls/4")
        sha = pull["head"]["sha"]
        g.api("POST", f"/repos/{owner}/{name}/statuses/{sha}", {"state": "success", "context": CONTEXT, "description": "e2e"})
        check("現行名の成功だけで着地する（再発行なし）", g.wait_merged(name, 4).get("merged") is True)

        print("[9] 明示した必須チェック名（導出名と違う）は、pr が勝手に書き換えない")
        explicit = "Runner reported / ci-gate (pull_request)"
        st, _ = g.api("PATCH", f"/repos/{owner}/{name}/branch_protections/main",
                      {"enable_status_check": True, "status_check_contexts": [explicit]})
        check("（準備）導出名と違う名前を明示で必須にする", st == 200, f"HTTP {st}")
        save_applied(this_repo, "main", [], flow_env)  # この CLI が設定した記録は無い（明示した名前）
        git(work, "checkout", "-q", "main")
        git(work, "pull", "-q", "origin", "main", env=g.git_env())
        git(work, "checkout", "-q", "-b", "ai/explicit")
        (work / "explicit.txt").write_text("e")
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "feat: explicit")
        r = flow(work, token_file, "pr", "--wait", "12", "--interval", "2")
        check("警告だけで残し、予約まで進む", "明示設定とみなして残します" in r.stdout and "自動マージ: scheduled" in r.stdout,
              r.stdout + r.stderr)
        st, prot = g.api("GET", f"/repos/{owner}/{name}/branch_protections/main")
        check("必須チェックは明示した名前のまま", st == 200 and (prot.get("status_check_contexts") or []) == [explicit],
              json.dumps(prot)[:300])

        print("[10] マージ後に枝を削除した Gitea 応答で pr --wait / status")
        root = f"/repos/{owner}/{name}"
        git(work, "checkout", "-q", "main")
        git(work, "checkout", "-q", "-b", "ai/wait-delete")
        (work / "wait-delete.txt").write_text("wait\n")
        git(work, "add", "wait-delete.txt")
        git(work, "commit", "-q", "-m", "feat: wait for merge and deletion")
        sha = git(work, "rev-parse", "HEAD").stdout.strip()

        def report_success() -> None:
            st, _ = g.api("POST", f"{root}/statuses/{sha}", {"state": "success", "context": explicit, "description": "e2e"})
            check("待機開始後に CI 成功を報告", st in (200, 201), f"HTTP {st}")

        # マージ後の枝削除が済んだ応答を、同じ pr --wait プロセスの次回ポーリングで照合する。
        r = flow(work, token_file, "pr", "--wait", "60", "--interval", "2", on_waiting=report_success)
        st, pull = g.api("GET", f"{root}/pulls/main/ai%2Fwait-delete")
        number = (pull or {}).get("number")
        check("pr --wait が予約後にマージ完了を返す", r.returncode == 0 and "自動マージ: scheduled" in r.stdout
              and f"マージ完了: #{number}\n" in r.stdout, r.stdout + r.stderr)
        head = (pull or {}).get("head") or {}
        check("マージ済み PR は自身の PR 専用 ref と同じ HEAD SHA を返す",
              st == 200 and pull.get("merged") is True and head.get("ref") == f"refs/pull/{number}/head" and head.get("sha") == sha,
              f"HTTP {st} PR #{number} head.ref={head.get('ref')}")
        st, _ = g.api("GET", f"{root}/branches/ai%2Fwait-delete")
        check("予約時に指定したマージ後の作業ブランチ削除が完了", st == 404, f"HTTP {st}")
        r = flow(work, token_file, "status", "--head", "ai/wait-delete")
        check("status が merged を返す", r.returncode == 0 and f"#{number} ai/wait-delete -> main: merged" in r.stdout,
              r.stdout + r.stderr)

        print("[11] 未マージで閉じ、枝を削除した Gitea 応答で status / cleanup")
        closed_tip = git(work, "rev-parse", "ai/bypass").stdout.strip()
        st, _ = g.api("PATCH", f"{root}/pulls/2", {"state": "closed"})
        check("未マージの PR を閉じる", st in (200, 201), f"HTTP {st}")
        st, _ = g.api("DELETE", f"{root}/branches/ai%2Fbypass")
        check("未マージの PR のリモート作業ブランチを削除", st == 204, f"HTTP {st}")
        st, pull = g.api("GET", f"{root}/pulls/2")
        check("未マージの closed PR も自身の PR 専用 ref を返す",
              st == 200 and pull.get("state") == "closed" and pull.get("merged") is False
              and pull["head"]["ref"] == "refs/pull/2/head", f"HTTP {st}")
        r = flow(work, token_file, "status", "--head", "ai/bypass")
        check("status が closed を返す", r.returncode == 0 and "#2 ai/bypass -> main: closed" in r.stdout,
              r.stdout + r.stderr)
        r = flow(work, token_file, "cleanup")
        check("cleanup は同じ SHA のマージ済み枝を削除",
              r.returncode == 0 and "ブランチを削除: ai/wait-delete" in r.stdout
              and not git(work, "branch", "--list", "ai/wait-delete").stdout.strip(), r.stdout + r.stderr)
        check("cleanup は未マージの枝とその先端を残す", r.returncode == 0 and "残す: ai/bypass（PR は未マージ）" in r.stdout
              and git(work, "rev-parse", "ai/bypass").stdout.strip() == closed_tip, r.stdout + r.stderr)
    finally:
        if not args.keep:
            g.api("DELETE", f"/repos/{owner}/{name}")
        import shutil
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(TACHY_STATE[0], ignore_errors=True)

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n[e2e] {len(results) - len(failed)}/{len(results)} PASS")
    for n in failed:
        print(f"  FAIL: {n}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
