#!/usr/bin/env python3
"""gitea_flow の E2E（使い捨て Gitea＋実 Runner）。client 着地・`--fix`・auto の切り替え・cleanup・issues を実機で確かめる。
本番には一切触れない。

保護＋自動マージ予約の経路（server）は gitea_flow_e2e.py が、Runner なしで確かめる。ここは Actions が実際に動く環境が要る。

  bash .tmp/run-e2e-runner.sh        # 使い捨て Gitea と Runner の起動・実行・後始末まで

Runner は host モード（ラベル ubuntu-latest:host）。`--fix` の生成 CI が使う node・npm を足した派生イメージを、その場で作る。

検証する性質:
  C1 client: needs の連鎖 CI で、全 job の完了後にだけマージされ、ブランチが消える
  C2 client: 失敗する CI はマージされず終了コード 4
  C3 client: paths で除外され run が現れない PR は CI なし（終了コード 5）でマージされない
  C4 auto: matrix の CI（チェック名を導出できず保護を張れない）は client に切り替わって着地する
  C5 client: 待機中に PR の HEAD が変わったら、新しい HEAD の CI を待ち直して、その HEAD をマージする
  C6 --fix: CI の無い repo に最小 CI（node）が足され、実 Runner で緑になって着地する。2 回目は保護を張って server で着地する
  C7 cleanup: マージ済みの現在ブランチから base へ戻り、マージ済みブランチだけを消す
  C8 issues: ラベル付きの open な Issue を、着手済み（ai/<N>-… の枝）かどうかつきで列挙する
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gitea_flow_e2e as ge

SCRIPTS = ge.FLOW.parent
sys.path.insert(0, str(SCRIPTS))
import gitea_sandbox as sandbox  # noqa: E402

check = ge.check
RUNNER_IMAGE = "gitea-flow-e2e-runner:local"
JOB = "    runs-on: ubuntu-latest\n    steps:\n      - run: {cmd}\n"
CHAIN = ("name: Chain\non: pull_request\njobs:\n"
         "  a:\n    name: Job A\n" + JOB.format(cmd='"sleep 3"') +
         "  b:\n    name: Job B\n    needs: a\n" + JOB.format(cmd='"sleep 3"') +
         "  gate:\n    name: ci-gate\n    needs: [a, b]\n    if: always()\n" + JOB.format(cmd='"echo gate"'))


def sh(*cmd: str, check_rc: bool = True, input_text: str | None = None, timeout: float = 600) -> subprocess.CompletedProcess:
    res = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8", input=input_text, timeout=timeout)
    if check_rc and res.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:3])} 失敗: {(res.stderr or res.stdout).strip()[-400:]}")
    return res


def start_runner(state: Path, meta: dict) -> str:
    """Actions 有効の使い捨て Gitea に、host モードの Runner を登録して起動する。戻り値: Runner のコンテナ名。"""
    gitea = str(meta["container"])
    exec_user, cfg = sandbox._detect_container_exec_context(["docker"], gitea)
    token = sh("docker", "exec", "-u", exec_user, gitea, "gitea", "--config", cfg, "actions", "generate-runner-token").stdout.strip()
    if sh("docker", "image", "inspect", RUNNER_IMAGE, check_rc=False).returncode != 0:
        sh("docker", "build", "-t", RUNNER_IMAGE, "-", input_text="FROM gitea/runner:5.2.4\nRUN apk add --no-cache nodejs npm\n")
    name = f"{gitea}-runner"
    sh("docker", "rm", "-f", name, check_rc=False)
    # host ネットワーク: Gitea の ROOT_URL（127.0.0.1:<port>）を、Runner の job（checkout）からもそのまま辿れるようにする
    sh("docker", "run", "-d", "--name", name, "--network", "host", "-e", f"GITEA_INSTANCE_URL={meta['base_url']}",
       "-e", f"GITEA_RUNNER_REGISTRATION_TOKEN={token}", "-e", "GITEA_RUNNER_NAME=e2e",
       "-e", "GITEA_RUNNER_LABELS=ubuntu-latest:host", RUNNER_IMAGE)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        logs = sh("docker", "logs", name, check_rc=False)
        if "Starting runner daemon" in logs.stdout + logs.stderr:
            return name
        time.sleep(1)
    raise RuntimeError("Runner が起動しません: " + sh("docker", "logs", name, check_rc=False).stderr[-400:])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", required=True, help="Actions 有効の gitea_sandbox.py up の state-dir")
    ap.add_argument("--keep-runner", action="store_true")
    args = ap.parse_args()
    state = Path(args.state_dir)
    meta = json.loads((state / "instance.json").read_text())
    token_file = state / "owner.token"
    base, owner = meta["base_url"], meta["owner"]
    g = ge.Gitea(base, token_file.read_text().strip(), owner)
    ge.FLOW_STATE.append(Path(tempfile.mkdtemp(prefix="flow-state-", dir=state.parent)))
    runner = start_runner(state, meta)
    name = f"flow-e2e-r-{int(time.time())}"
    work = Path(tempfile.mkdtemp(prefix="flow-e2e-r-", dir=state.parent))
    print(f"[e2e-r] {base} repo={owner}/{name} runner={runner}")
    st, _ = g.api("POST", "/user/repos", {"name": name, "default_branch": "main", "private": True})
    assert st == 201, f"repo 作成に失敗: HTTP {st}"
    env = g.git_env()

    def commit(message: str, **files: str) -> str:
        for rel, text in files.items():
            p = work / rel.replace("__", "/")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        ge.git(work, "add", "-A")
        ge.git(work, "commit", "-q", "-m", message)
        return ge.git(work, "rev-parse", "HEAD").stdout.strip()

    def branch(name_: str) -> None:
        ge.git(work, "checkout", "-q", "main")
        ge.git(work, "pull", "-q", "origin", "main", env=env)
        ge.git(work, "checkout", "-q", "-b", name_)

    def flow(*a: str, timeout: float = 240) -> subprocess.CompletedProcess:
        return ge.flow(work, token_file, *a, timeout=timeout)

    def pull_by_head(head: str) -> dict:
        """PR を探す。マージ後に枝が消えると head.ref は元の名前を保たないため、題名（`feat: <枝名の末尾>`）でも探す。"""
        _, pulls = g.api("GET", f"/repos/{owner}/{name}/pulls?state=all&limit=50")
        title = "feat: " + head.rsplit("/", 1)[-1]
        return next((p for p in pulls if p["head"]["ref"] == head or p["title"] == title), {})

    try:
        ge.git(work, "init", "-q", "-b", "main")
        commit("chore: initial with chain ci", **{".gitea/workflows/ci.yml": CHAIN, "README.md": "e2e\n"})
        ge.git(work, "remote", "add", "origin", f"{base}/{owner}/{name}.git")
        ge.git(work, "push", "-q", "origin", "main", env=env)

        print("[C1] client: needs の連鎖 CI の完了後にだけマージされる")
        branch("ai/c1")
        commit("feat: c1", **{"c1.txt": "c1\n"})
        t0 = time.monotonic()
        r = flow("pr", "--mode", "client", "--wait", "120", "--interval", "2")
        check("rc=0 でマージ完了", r.returncode == 0 and "マージ完了" in r.stdout, r.stdout + r.stderr)
        elapsed = time.monotonic() - t0
        check("全 job（約 6 秒）の完了を待ってから着地した（チェック単位なら 2 秒未満で早まる）", elapsed >= 6, f"{elapsed:.1f}s")
        p = pull_by_head("ai/c1")
        check("PR は merged", p.get("merged") is True, json.dumps(p)[:200])
        st, _ = g.api("GET", f"/repos/{owner}/{name}/branches/ai%2Fc1")
        check("マージ後にブランチが消える", st == 404, f"HTTP {st}")
        _, runs = g.api("GET", f"/repos/{owner}/{name}/actions/runs?head_sha={p['head']['sha']}")
        states = [(x["status"], x.get("conclusion")) for x in runs["workflow_runs"]]
        check("run は 1 件で success", states == [("completed", "success")], json.dumps(runs)[:300])

        print("[C7] cleanup: マージ済みの現在ブランチから base へ戻り、マージ済みだけを消す")
        ge.git(work, "checkout", "-q", "-b", "ai/keep")
        commit("feat: keep", **{"keep.txt": "k\n"})
        ge.git(work, "checkout", "-q", "ai/c1")
        r = flow("cleanup")
        cur = ge.git(work, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        branches = ge.git(work, "branch", "--format=%(refname:short)").stdout.split()
        check("cleanup が成功し main に戻る", r.returncode == 0 and cur == "main", f"rc={r.returncode} cur={cur} {r.stdout}{r.stderr}")
        check("マージ済み ai/c1 は消え、未マージの ai/keep は残る", "ai/c1" not in branches and "ai/keep" in branches, str(branches))
        check("main が更新され squash の結果（c1.txt）を含む", (work / "c1.txt").exists(), r.stdout)
        ge.git(work, "branch", "-D", "ai/keep")

        print("[C2] client: 失敗する CI はマージされない")
        bad = CHAIN.replace('"sleep 3"', '"exit 1"', 1)
        branch("ai/c2")
        commit("feat: c2", **{"c2.txt": "c2\n", ".gitea/workflows/ci.yml": bad})
        r = flow("pr", "--mode", "client", "--wait", "120", "--interval", "2")
        check("終了コード 4（CI 失敗）", r.returncode == 4 and "CI 失敗" in r.stdout, f"rc={r.returncode} {r.stdout}{r.stderr}")
        check("未マージ", pull_by_head("ai/c2").get("merged") is False, "")

        print("[C3] client: run が現れない（paths 除外）PR は CI なしでマージされない")
        paths = "name: Paths\non:\n  pull_request:\n    paths: ['src/**']\njobs:\n  only:\n    name: Only\n" + JOB.format(cmd='"echo ok"')
        branch("ai/c3")
        commit("feat: c3", **{"c3.txt": "c3\n", ".gitea/workflows/ci.yml": paths})
        r = flow("pr", "--mode", "client", "--wait", "120", "--interval", "2", "--grace", "10")
        check("終了コード 5（CI なし）", r.returncode == 5 and "CI なし" in r.stdout, f"rc={r.returncode} {r.stdout}{r.stderr}")
        check("未マージ", pull_by_head("ai/c3").get("merged") is False, "")

        print("[C4] auto: matrix の CI は保護を張れず、client に切り替わって着地する")
        matrix = ("name: Matrix\non: pull_request\njobs:\n  t:\n    strategy:\n      matrix:\n        v: ['1', '2']\n"
                  "    name: T ${{ matrix.v }}\n" + JOB.format(cmd='"echo ok"'))
        ge.git(work, "checkout", "-q", "main")
        ge.git(work, "pull", "-q", "origin", "main", env=env)
        commit("ci: matrix", **{".gitea/workflows/ci.yml": matrix})  # 保護前なので base へ直接入れられる
        ge.git(work, "push", "-q", "origin", "main", env=env)
        branch("ai/c4")
        commit("feat: c4", **{"c4.txt": "c4\n"})
        r = flow("pr", "--wait", "120", "--interval", "2")
        check("チェック名を導出できない base でも、client に切り替わって着地する",
              r.returncode == 0 and "CI の完了を待ってからマージします" in r.stdout and "マージ完了" in r.stdout,
              f"rc={r.returncode} {r.stdout}{r.stderr}")
        st, prot = g.api("GET", f"/repos/{owner}/{name}/branch_protections/main")
        check("保護は張られていない（導出できないので触らない）", st == 404, f"HTTP {st}")

        print("[C5] client: 待機中に HEAD が変わったら、新しい HEAD を待ち直してその HEAD をマージする")
        slow = CHAIN.replace('"sleep 3"', '"sleep 6"')
        branch("ai/c5")
        commit("feat: c5", **{"c5.txt": "first\n", ".gitea/workflows/ci.yml": slow})
        second: dict[str, str] = {}

        def push_second() -> None:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not pull_by_head("ai/c5"):
                time.sleep(0.5)
            time.sleep(2.0)
            second["sha"] = commit("feat: c5 second", **{"c5b.txt": "second\n"})
            ge.git(work, "push", "-q", "origin", "ai/c5", env=env)

        th = threading.Thread(target=push_second)
        th.start()
        r = flow("pr", "--mode", "client", "--wait", "200", "--interval", "2")
        th.join()
        p = pull_by_head("ai/c5")
        check("HEAD が変わったことを検知して待ち直した", "待ち直します" in r.stdout, r.stdout + r.stderr)
        check("rc=0 でマージ済み", r.returncode == 0 and p.get("merged") is True, f"rc={r.returncode} {r.stdout}{r.stderr}")
        check("マージされた HEAD は 2 回目のコミット（確認した HEAD をマージ）", p.get("head", {}).get("sha") == second.get("sha"),
              f"{p.get('head', {}).get('sha')} vs {second.get('sha')}")

        print("[C6] --fix: CI の無い repo に最小 CI を足して着地し、2 回目は server で着地する")
        name2 = f"{name}-fix"
        st, _ = g.api("POST", "/user/repos", {"name": name2, "default_branch": "main", "private": True})
        assert st == 201, f"repo 作成に失敗: HTTP {st}"
        work2 = Path(tempfile.mkdtemp(prefix="flow-e2e-r2-", dir=state.parent))
        try:
            ge.git(work2, "init", "-q", "-b", "main")
            pkg = json.dumps({"name": "x", "version": "1.0.0", "scripts": {"test": "node -e \"process.exit(0)\""}})
            (work2 / "package.json").write_text(pkg)
            (work2 / "README.md").write_text("fix\n")
            ge.git(work2, "add", "-A")
            ge.git(work2, "commit", "-q", "-m", "chore: initial")
            ge.git(work2, "remote", "add", "origin", f"{base}/{owner}/{name2}.git")
            ge.git(work2, "push", "-q", "origin", "main", env=env)
            ge.git(work2, "checkout", "-q", "-b", "ai/f1")
            (work2 / "f1.txt").write_text("f1\n")
            ge.git(work2, "add", "-A")
            ge.git(work2, "commit", "-q", "-m", "feat: f1")
            r = ge.flow(work2, token_file, "pr", "--fix", "--wait", "240", "--interval", "3", "--grace", "40", timeout=300)
            check("--fix が最小 CI を足し、実 Runner で緑になって着地する",
                  r.returncode == 0 and "最小 CI を追加" in r.stdout and "マージ完了" in r.stdout,
                  f"rc={r.returncode} {r.stdout}{r.stderr}")
            st, _ = g.api("GET", f"/repos/{owner}/{name2}/contents/.gitea/workflows/ci.yml?ref=main")
            check("CI がマージされた main に入っている", st == 200, f"HTTP {st}")
            ge.git(work2, "checkout", "-q", "main")
            ge.git(work2, "pull", "-q", "origin", "main", env=env)
            ge.git(work2, "checkout", "-q", "-b", "ai/f2")
            (work2 / "f2.txt").write_text("f2\n")
            ge.git(work2, "add", "-A")
            ge.git(work2, "commit", "-q", "-m", "feat: f2")
            r = ge.flow(work2, token_file, "pr", "--wait", "240", "--interval", "3", timeout=300)
            check("2 回目は保護を張り、導出名が実 Runner の発行名と一致して server（予約）で着地する",
                  r.returncode == 0 and "自動マージ: scheduled" in r.stdout and "マージ完了" in r.stdout,
                  f"rc={r.returncode} {r.stdout}{r.stderr}")
            st, prot = g.api("GET", f"/repos/{owner}/{name2}/branch_protections/main")
            check("必須チェック `CI / ci (pull_request)` が設定された",
                  st == 200 and "CI / ci (pull_request)" in (prot.get("status_check_contexts") or []), json.dumps(prot)[:300])
        finally:
            g.api("DELETE", f"/repos/{owner}/{name2}")
            import shutil
            shutil.rmtree(work2, ignore_errors=True)

        print("[C8] issues: 着手済みかどうかつきで列挙する")
        r = flow("issues", "--init-labels")
        check("ラベルを作成", r.returncode == 0 and "作成" in r.stdout, r.stdout + r.stderr)
        _, labels = g.api("GET", f"/repos/{owner}/{name}/labels")
        lid = next(x["id"] for x in labels if x["name"] == "ai:ready")
        numbers = []
        for title in ("Do the first thing", "Second thing"):
            _, issue = g.api("POST", f"/repos/{owner}/{name}/issues", {"title": title, "labels": [lid]})
            numbers.append(issue["number"])
        g.api("POST", f"/repos/{owner}/{name}/issues", {"title": "no label"})
        n1, n2 = numbers
        branch(f"ai/{n1}-do-the-first-thing")  # Gitea の Issue と PR は番号を共有する
        commit("feat: i1", **{"i1.txt": "i\n"})
        ge.git(work, "push", "-q", "origin", f"ai/{n1}-do-the-first-thing", env=env)
        r = flow("issues", "--json")
        report = json.loads(r.stdout) if r.returncode == 0 else []
        by = {x["number"]: x for x in report}
        check("ラベル付きの 2 件だけ（ラベルなしは含まない）", sorted(by) == sorted(numbers), r.stdout + r.stderr)
        check("1 件目は ai/<N>-… の枝で着手済み、2 件目は未着手",
              by.get(n1, {}).get("claimed_by") == [f"branch:ai/{n1}-do-the-first-thing"] and by.get(n2, {}).get("claimed_by") == [],
              json.dumps(report))
    finally:
        g.api("DELETE", f"/repos/{owner}/{name}")
        import shutil
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(ge.FLOW_STATE[0], ignore_errors=True)
        if not args.keep_runner:
            sh("docker", "rm", "-f", runner, check_rc=False)

    failed = [n for n, ok, _ in ge.results if not ok]
    print(f"\n[e2e-r] {len(ge.results) - len(failed)}/{len(ge.results)} PASS")
    for n in failed:
        print(f"  FAIL: {n}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
