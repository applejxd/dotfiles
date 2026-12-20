"""gitea_flow の着地（client モード）・GitHub・`--fix`・`cleanup`・`issues` の単体テスト（ネットワークは偽物、git は一時 repo か偽物）。

    python3 -m unittest discover -s test -p 'test_gitea_flow_land.py'
"""
from __future__ import annotations

import argparse
import functools
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"))
import flow_client as fcl  # noqa: E402
import flow_common as fco  # noqa: E402
import flow_fix as ffx  # noqa: E402
import flow_tidy as ftd  # noqa: E402
import gitea_flow as gf  # noqa: E402

_STATE_DIR = tempfile.TemporaryDirectory()


def setUpModule():
    # 試験が実際の ~/.config を読み書きしない。import 時には設定しない（test_gitea_flow.py の設定を上書きしてしまうため）
    global _ENV
    _ENV = mock.patch.dict(os.environ, {"GITEA_FLOW_STATE": str(Path(_STATE_DIR.name) / "state")})
    _ENV.start()


def tearDownModule():
    _ENV.stop()
    _STATE_DIR.cleanup()


class FakeApi(gf.Api):
    """(method, path) → [(status, data), ...] の台本で応答する。最後の応答は繰り返す。"""

    def __init__(self, routes, base_url="http://gitea.test", token="s3cr3t"):
        super().__init__(base_url, token)
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls: list[tuple[str, str, object]] = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        queue = self.routes.get((method, path))
        if not queue:
            return 404, {"message": f"no route {method} {path}"}
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PATCH", "PUT", "DELETE")]


class FakeGh(fcl.GhApi):
    """GitHub 用: gh を呼ばず、同じ台本形式で応答する。"""

    def __init__(self, routes):
        super().__init__()
        self.inner = FakeApi(routes, base_url="https://github.com", token="")
        self.calls = self.inner.calls

    def request(self, method, path, body=None):
        return self.inner.request(method, path, body)

    def writes(self):
        return self.inner.writes()


def quiet(fn, *a, **k):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = fn(*a, **k)
    return rc, out.getvalue(), err.getvalue()


def runs_payload(*items):
    return {"workflow_runs": [{"id": i, "name": "CI", "event": "pull_request", "status": s, "conclusion": c}
                              for i, s, c in items]}


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, d):
        self.t += d


SHA = "a" * 40
SHA2 = "b" * 40


# ---------------------------------------------------------------------------
# flow_common: run 単位の待ち方
# ---------------------------------------------------------------------------

class RunJudgeTests(unittest.TestCase):
    def test_parse_runs_accepts_gitea_and_github_shapes(self):
        gitea = {"workflow_runs": [{"id": 4, "name": None, "display_title": "feat", "event": "pull_request",
                                    "status": "completed", "conclusion": "success", "path": "ci.yml@refs/pull/3/head"}]}
        github = {"workflow_runs": [{"id": 9, "name": "CI", "event": "push", "status": "in_progress", "conclusion": None}]}
        self.assertEqual(fco.parse_runs(gitea), [fco.Run(4, "feat", "pull_request", "completed", "success")])
        self.assertEqual(fco.parse_runs(github), [fco.Run(9, "CI", "push", "in_progress", None)])
        self.assertEqual(fco.parse_runs({"workflow_runs": [{"no": "id"}, 3]}), [])
        self.assertEqual(fco.parse_runs("junk"), [])

    def test_judge(self):
        def run(s, c=None):
            return fco.Run(1, "w", "pull_request", s, c)

        self.assertEqual(fco.judge_runs([])[0], "none")
        self.assertEqual(fco.judge_runs([run("queued")])[0], "pending")
        self.assertEqual(fco.judge_runs([run("completed", "success"), run("in_progress")])[0], "pending")
        for ok in ("success", "skipped", "neutral"):
            self.assertEqual(fco.judge_runs([run("completed", ok)])[0], ok and "ok")
        for bad in ("failure", "cancelled", "timed_out", "action_required", None):
            self.assertEqual(fco.judge_runs([run("completed", bad)])[0], "failed", bad)
        # 他の run が走っていても、失敗は即座に確定する
        self.assertEqual(fco.judge_runs([run("completed", "failure"), run("in_progress")])[0], "failed")


class WaitTests(unittest.TestCase):
    def scripted(self, steps, sha=SHA):
        """steps: 各ポーリングの [(id, status, conclusion)] 。最後は繰り返す。(sha, runs) を返す fetch を作る。"""
        queue = list(steps)

        def fetch():
            items = queue.pop(0) if len(queue) > 1 else queue[0]
            return sha, [fco.Run(i, "CI", "pull_request", s, c) for i, s, c in items]
        return fetch

    def wait(self, fetch, **kw):
        clock = Clock()
        res = fco.wait_for_runs(fetch, sleep=clock.sleep, clock=clock.now, log=lambda _m: None, **kw)
        return res, clock

    def test_needs_chain_is_one_run_that_stays_pending_until_the_last_job(self):
        # 実測: needs の連鎖でも run は 1 件のまま queued → in_progress → queued → completed と動く
        steps = [[(1, "queued", None)], [(1, "in_progress", None)], [(1, "queued", None)], [(1, "in_progress", None)],
                 [(1, "completed", "success")]]
        res, clock = self.wait(self.scripted(steps), interval=1.0, settle=3.0)
        self.assertEqual(res.state, "ok")
        self.assertGreaterEqual(clock.t, 4 + 3)  # 完了の観測から settle 秒は待つ

    def test_failure_is_decided_immediately(self):
        res, clock = self.wait(self.scripted([[(1, "completed", "failure"), (2, "in_progress", None)]]), interval=1.0)
        self.assertEqual((res.state, clock.t), ("failed", 0.0))
        self.assertIn("failure", res.detail)

    def test_no_run_within_grace_is_no_ci(self):
        res, clock = self.wait(self.scripted([[]]), grace=30.0, interval=5.0)
        self.assertEqual(res.state, "no-ci")
        self.assertGreaterEqual(clock.t, 30.0)

    def test_run_that_appears_during_settle_is_waited_for(self):
        # 2 つ目の workflow の run が、1 つ目の完了の少し後に現れる
        steps = [[(1, "completed", "success")], [(1, "completed", "success"), (2, "queued", None)],
                 [(1, "completed", "success"), (2, "completed", "success")]]
        res, _clock = self.wait(self.scripted(steps), interval=1.0, settle=3.0)
        self.assertEqual(res.state, "ok")
        self.assertIn("2/2", res.detail)

    def test_head_change_is_reported(self):
        shas = iter([SHA, SHA, SHA2])
        def fetch():
            return next(shas), [fco.Run(1, "CI", "pull_request", "in_progress", None)]

        res, _ = self.wait(fetch, interval=1.0)
        self.assertEqual((res.state, res.sha), ("head-moved", SHA2))

    def test_timeout(self):
        res, _ = self.wait(self.scripted([[(1, "in_progress", None)]]), timeout=20.0, interval=5.0)
        self.assertEqual(res.state, "timeout")


# ---------------------------------------------------------------------------
# flow_client
# ---------------------------------------------------------------------------

class GhApiTests(unittest.TestCase):
    def api(self, stdout, returncode=0, stderr=""):
        calls = []

        def run(cmd, *, input=None):
            calls.append((cmd, input))
            return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
        return fcl.GhApi(run=run), calls

    def test_parses_status_and_json_body(self):
        api, calls = self.api('HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n{"a": 1}')
        self.assertEqual(api.request("GET", "/repos/o/r"), (200, {"a": 1}))
        self.assertEqual(calls[0][0], ["gh", "api", "-i", "--hostname", "github.com", "-X", "GET", "repos/o/r"])

    def test_http_error_is_returned_not_raised_and_body_is_sent_via_stdin(self):
        api, calls = self.api('HTTP/2.0 409 Conflict\r\nX: y\r\n\r\n{"message": "Head branch was modified"}', returncode=1)
        status, data = api.request("PUT", "/repos/o/r/pulls/1/merge", {"sha": SHA})
        self.assertEqual((status, data["message"]), (409, "Head branch was modified"))
        self.assertEqual(calls[0][0][-2:], ["--input", "-"])
        self.assertEqual(json.loads(calls[0][1]), {"sha": SHA})

    def test_no_content_and_missing_headers(self):
        api, _ = self.api("HTTP/2.0 204 No Content\r\nX: y\r\n\r\n")
        self.assertEqual(api.request("DELETE", "/x"), (204, None))
        broken, _ = self.api("", returncode=1, stderr="gh: To get started with GitHub CLI, please run: gh auth login")
        with self.assertRaises(gf.FlowError) as cm:
            broken.request("GET", "/x")
        self.assertIn("gh auth login", str(cm.exception))


class ClientTests(unittest.TestCase):
    def gitea(self, routes):
        api = FakeApi(routes)
        return fcl.ForgeClient("gitea", api, "owner", "repo"), api

    def github(self, routes):
        api = FakeGh(routes)
        return fcl.ForgeClient("github", api, "owner", "repo"), api

    def test_gitea_merge_pins_head_and_squashes(self):
        c, api = self.gitea({("POST", "/repos/owner/repo/pulls/7/merge"): [(200, None)]})
        self.assertEqual(c.merge_pinned(7, SHA, "ai/x"), ("merged", ""))
        self.assertEqual(api.calls[0][2], {"Do": "squash", "head_commit_id": SHA, "delete_branch_after_merge": True})

    def test_github_merge_pins_sha_and_deletes_the_branch(self):
        c, api = self.github({("PUT", "/repos/owner/repo/pulls/7/merge"): [(200, {"merged": True})],
                              ("DELETE", "/repos/owner/repo/git/refs/heads/ai/x"): [(204, None)]})
        self.assertEqual(c.merge_pinned(7, SHA, "ai/x")[0], "merged")
        self.assertEqual(api.calls[0][2], {"merge_method": "squash", "sha": SHA})
        self.assertEqual(api.calls[1][:2], ("DELETE", "/repos/owner/repo/git/refs/heads/ai/x"))

    def test_merge_outcomes(self):
        pr = ("GET", "/repos/owner/repo/pulls/7")
        merge = ("POST", "/repos/owner/repo/pulls/7/merge")
        # 409 のとき、PR の head が実際に変わっていれば待ち直す
        c, _ = self.gitea({merge: [(409, {"message": "Head commit mismatch"})], pr: [(200, {"head": {"sha": "b" * 40}})]})
        self.assertEqual(c.merge_pinned(7, SHA, "ai/x")[0], "head-moved")
        # head が同じなら、409 は競合など別の理由。待ち直しても同じ結果になるため failed
        c, _ = self.gitea({merge: [(409, {"message": "Merge Conflict"})], pr: [(200, {"head": {"sha": SHA}})]})
        outcome, message = c.merge_pinned(7, SHA, "ai/x")
        self.assertEqual(outcome, "failed")
        self.assertIn("Merge Conflict", message)
        c, _ = self.gitea({merge: [(405, {"message": "not mergeable"})]})
        self.assertEqual(c.merge_pinned(7, SHA, "ai/x")[0], "failed")

    def test_find_and_create_pr(self):
        c, _ = self.gitea({("GET", "/repos/owner/repo/pulls/main/ai%2Fx"): [(200, {"number": 3, "state": "closed", "merged": True})]})
        self.assertIsNone(c.find_pr("ai/x", "main"))  # open だけ
        self.assertEqual(c.find_pr("ai/x", "main", state="all")["number"], 3)
        c, _ = self.github({("GET", "/repos/owner/repo/pulls?head=owner%3Aai%2Fx&state=open&per_page=30"): [(200, [{"number": 5}])],
                            ("POST", "/repos/owner/repo/pulls"): [(422, {"message": "A pull request already exists"})]})
        pr, created = c.create_pr("ai/x", "main", "t", "b")
        self.assertEqual((pr["number"], created), (5, False))

    def test_github_find_pr_filters_by_base_and_fills_merged(self):
        q = "/repos/owner/repo/pulls?head=owner%3Aai%2Fx&state=all&per_page=30"
        c, _ = self.github({("GET", q): [(200, [
            {"number": 9, "base": {"ref": "develop"}, "merged_at": None},
            {"number": 8, "base": {"ref": "main"}, "merged_at": "2026-12-20T00:00:00Z"}])]})
        pr = c.find_pr("ai/x", "main", state="all")
        self.assertEqual(pr["number"], 8)  # 別の base 向けの PR は取らない
        self.assertIs(pr["merged"], True)  # 一覧の応答には merged が無く merged_at だけがある
        c, _ = self.github({("GET", q): [(200, [{"number": 9, "base": {"ref": "main"}, "merged_at": None}])]})
        self.assertIs(c.find_pr("ai/x", "main", state="all")["merged"], False)

    def test_runs_for_reports_old_gitea(self):
        c, _ = self.gitea({})
        with self.assertRaises(gf.FlowError) as cm:
            c.runs_for(SHA)
        self.assertIn("1.24", str(cm.exception))

    def test_poll_waits_until_the_pr_head_catches_up_with_the_pushed_commit(self):
        c, _ = self.gitea({("GET", "/repos/owner/repo/pulls/7"): [(200, {"state": "open", "head": {"sha": "old"}})]})
        sha, runs = c.poll(7, expect_sha=SHA)()
        self.assertEqual(sha, SHA)  # 古い HEAD の run（失敗かもしれない）を、今回の結果として返さない
        self.assertEqual(fco.judge_runs(runs)[0], "pending")

    def test_poll_follows_a_head_that_moves_after_catching_up_or_before(self):
        pr = ("GET", "/repos/owner/repo/pulls/7")

        def head(sha):
            return (200, {"state": "open", "head": {"sha": sha}})

        def runs_of(sha):
            path = f"/repos/owner/repo/actions/runs?head_sha={sha}&limit=100&per_page=100"
            return {("GET", path): [(200, runs_payload((1, "in_progress", None)))]}

        # 追いついた後に別の push で動いたら、新しい head を追う（旧 expect_sha に固執しない）
        c, _ = self.gitea({pr: [head(SHA), head("b" * 40)], **runs_of(SHA), **runs_of("b" * 40)})
        fetch = c.poll(7, expect_sha=SHA)
        self.assertEqual(fetch()[0], SHA)
        self.assertEqual(fetch()[0], "b" * 40)
        # 追いつく前（遅れた値のまま）は待ち、遅れた値とも手元の先頭とも違う値になったら、その head を追う
        c, _ = self.gitea({pr: [head("old"), head("old"), head("c" * 40)], **runs_of("c" * 40)})
        fetch = c.poll(7, expect_sha=SHA)
        self.assertEqual(fetch()[0], SHA)
        self.assertEqual(fetch()[0], SHA)
        self.assertEqual(fetch()[0], "c" * 40)

    def test_poll_signals_a_pr_that_is_gone(self):
        c, _ = self.gitea({("GET", "/repos/owner/repo/pulls/7"): [(200, {"merged": True, "state": "closed"})]})
        with self.assertRaises(fcl.PrGone) as cm:
            c.poll(7)()
        self.assertTrue(cm.exception.merged)

    def test_ensure_label_uses_each_forges_color_format(self):
        c, api = self.github({("GET", "/repos/owner/repo/labels?limit=100&per_page=100"): [(200, [])],
                              ("POST", "/repos/owner/repo/labels"): [(201, {})]})
        self.assertTrue(c.ensure_label("ai:ready", "0e8a16", "d"))
        self.assertEqual(api.calls[1][2]["color"], "0e8a16")
        c, api = self.gitea({("GET", "/repos/owner/repo/labels?limit=100&per_page=100"): [(200, [{"name": "ai:ready"}])]})
        self.assertFalse(c.ensure_label("ai:ready", "0e8a16", "d"))
        self.assertEqual(api.writes(), [])


# ---------------------------------------------------------------------------
# flow_fix
# ---------------------------------------------------------------------------

def make_repo(files: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp(prefix="flow-land-"))
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@example.invalid"],
                 ["add", "-A"], ["commit", "-q", "-m", "init", "--allow-empty"], ["checkout", "-q", "-b", "ai/x"]):
        subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)
    return root


def git_out(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=True).stdout


class FixTests(unittest.TestCase):
    def setUp(self):
        self.dirs: list[Path] = []

    def tearDown(self):
        import shutil
        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)

    def repo(self, files):
        root = make_repo(files)
        self.dirs.append(root)
        return root

    def test_detect_stack(self):
        cases = [({"pyproject.toml": "", "uv.lock": ""}, "python-uv"), ({"pyproject.toml": ""}, "python-pip"),
                 ({"requirements.txt": ""}, "python-pip"), ({"package.json": "{}"}, "node"), ({"go.mod": ""}, "go"),
                 ({"Cargo.toml": ""}, "rust"), ({"README.md": ""}, None)]
        for files, want in cases:
            self.assertEqual(ffx.detect_stack(self.repo(files)), want, files)

    def test_rendered_ci_is_a_real_gate_the_flow_can_read(self):
        root = self.repo({"pyproject.toml": "[project]\nname='x'\n", "uv.lock": "", "tests/test_a.py": "def test_a(): pass\n"})
        for forge in ("gitea", "github"):
            text = ffx.render_ci("python-uv", root, forge=forge, base="main", runs_on="ubuntu-latest")
            info = gf.parse_workflow("ci.yml", text)
            self.assertTrue(info.on_pull_request)
            self.assertEqual([j.name for j in info.jobs], ["ci"])
            self.assertEqual(gf.derive_contexts([info]), ["CI / ci (pull_request)"])
            self.assertIn("uv run --frozen --with pytest pytest", text)  # pyproject に pytest が無い
            self.assertEqual("actions/checkout@v4" in text, forge == "github")
            self.assertNotIn("${{ matrix", text)

    def test_rendered_ci_is_valid_yaml(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML が無い")
        for stack, files in (("python-uv", {"pyproject.toml": "", "uv.lock": ""}), ("python-pip", {"requirements.txt": ""}),
                             ("node", {"package.json": json.dumps({"scripts": {"test": "jest", "build": "tsc"}})}),
                             ("go", {"go.mod": ""}), ("rust", {"Cargo.toml": ""})):
            root = self.repo(files)
            for forge in ("gitea", "github"):
                data = yaml.safe_load(ffx.render_ci(stack, root, forge=forge, base="main", runs_on="wsl-latest"))
                self.assertIn(True if True in data else "on", data)
                self.assertEqual(data["jobs"]["ci"]["runs-on"], "wsl-latest")
                self.assertTrue(all(("run" in s) or ("uses" in s) for s in data["jobs"]["ci"]["steps"]), (stack, forge))

    def test_node_ci_skips_the_default_test_stub_and_missing_scripts(self):
        stub = {"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}
        root = self.repo({"package.json": json.dumps(stub)})
        with self.assertRaises(gf.FlowError):  # install だけの CI は「緑の形をした無検査」なので作らない
            ffx.render_ci("node", root, forge="github", base="main", runs_on="ubuntu-latest")
        root = self.repo({"package.json": json.dumps({"scripts": {"build": "tsc", "test": 'echo "no test specified"'}})})
        text = ffx.render_ci("node", root, forge="github", base="main", runs_on="ubuntu-latest")
        self.assertNotIn("npm run test", text)
        self.assertIn("npm run build", text)
        self.assertIn("npm install", text)
        root = self.repo({"package.json": json.dumps({"scripts": {"test": "vitest", "lint": "eslint ."}}), "package-lock.json": "{}"})
        text = ffx.render_ci("node", root, forge="gitea", base="main", runs_on="ubuntu-latest")
        self.assertIn("npm ci", text)
        self.assertIn("npm run test", text)
        self.assertIn("npm run lint", text)

    def test_without_tests_python_only_compiles(self):
        root = self.repo({"pyproject.toml": "", "uv.lock": ""})
        text = ffx.render_ci("python-uv", root, forge="github", base="main", runs_on="ubuntu-latest")
        self.assertIn("compileall", text)
        self.assertNotIn("pytest", text)

    def test_unsafe_values_are_rejected(self):
        root = self.repo({"go.mod": ""})
        with self.assertRaises(gf.FlowError):
            ffx.render_ci("go", root, forge="github", base="main", runs_on="ubuntu-latest\n  evil: 1")
        with self.assertRaises(gf.FlowError):
            ffx.render_ci("go", root, forge="github", base="main]\n", runs_on="ubuntu-latest")

    def test_ci_missing(self):
        root = self.repo({".gitea/workflows/dispatch.yml": "name: D\non: workflow_dispatch\njobs: {}\n"})
        self.assertTrue(ffx.ci_missing(root, gf._on_events))
        (root / ".github/workflows").mkdir(parents=True)
        (root / ".github/workflows/ci.yml").write_text("name: C\non: [push]\njobs: {}\n")
        self.assertFalse(ffx.ci_missing(root, gf._on_events))

    def test_commit_contains_only_the_ci_file_and_keeps_other_staged_changes(self):
        root = self.repo({"go.mod": "module x\n"})
        (root / "other.txt").write_text("staged\n")
        subprocess.run(["git", "add", "other.txt"], cwd=root, check=True)
        rel = ffx.write_and_commit_ci(root, "gitea", "name: CI\n", gf.run_git)
        self.assertEqual(rel, ".gitea/workflows/ci.yml")
        files = git_out(root, "show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(files, [".gitea/workflows/ci.yml"])
        staged = git_out(root, "diff", "--cached", "--name-only").split()
        self.assertEqual(staged, ["other.txt"])
        with self.assertRaises(gf.FlowError):  # 上書きしない
            ffx.write_and_commit_ci(root, "gitea", "name: CI\n", gf.run_git)


# ---------------------------------------------------------------------------
# flow_tidy
# ---------------------------------------------------------------------------

class FakeGit:
    """git の呼び出しを台本で返し、実行した引数を記録する。"""

    def __init__(self, branches, current, worktrees="", dirty=()):
        self.branches, self.current, self.worktrees, self.dirty = branches, current, worktrees, set(dirty)
        self.calls: list[list[str]] = []

    def __call__(self, args, *, cwd=None, env=None):
        self.calls.append(list(args))
        def cp(out="", rc=0):
            return subprocess.CompletedProcess(args, rc, out, "")

        if args[:1] == ["for-each-ref"]:
            return cp("\n".join(f"{n} {s}" for n, s in self.branches.items()))
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return cp(self.current)
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return cp(cwd or "/repo")
        if args[:2] == ["worktree", "list"]:
            return cp(self.worktrees)
        if args[:2] == ["status", "--porcelain"]:
            return cp(" M x" if (cwd in self.dirty) else "")
        return cp()

    def ran(self, *prefix):
        return any(c[:len(prefix)] == list(prefix) for c in self.calls)


def pr_route(branch, sha, merged=True):
    q = branch.replace("/", "%2F")
    return {("GET", f"/repos/owner/repo/pulls/main/{q}"): [(200, {"number": 1, "state": "closed", "merged": merged, "head": {"sha": sha}})]}


class CleanupTests(unittest.TestCase):
    def run_cleanup(self, git, routes, **kw):
        client = fcl.ForgeClient("gitea", FakeApi(routes), "owner", "repo")
        return ftd.cleanup(client, git, "/repo", "main", **kw)

    def test_only_merged_branches_with_the_same_head_are_deleted(self):
        git = FakeGit({"main": "m", "ai/done": "s1", "ai/open": "s2", "ai/extra": "s3", "ai/none": "s4"}, current="main")
        routes = {**pr_route("ai/done", "s1"), **pr_route("ai/open", "s2", merged=False), **pr_route("ai/extra", "OLD")}
        lines = self.run_cleanup(git, routes)
        self.assertTrue(git.ran("branch", "-D", "ai/done"))
        for kept in ("ai/open", "ai/extra", "ai/none"):
            self.assertFalse(git.ran("branch", "-D", kept), kept)
        self.assertTrue(any("未 push" in ln for ln in lines))

    def test_current_merged_branch_switches_to_base_and_updates(self):
        git = FakeGit({"main": "m", "ai/done": "s1"}, current="ai/done", worktrees="worktree /repo\nbranch refs/heads/ai/done\n")
        lines = self.run_cleanup(git, pr_route("ai/done", "s1"), update_base=lambda: "[cleanup] '更新'")
        self.assertTrue(git.ran("switch", "-q", "main"))
        self.assertTrue(git.ran("branch", "-D", "ai/done"))
        self.assertIn("[cleanup] '更新'", lines)

    def test_dirty_current_branch_is_kept(self):
        git = FakeGit({"main": "m", "ai/done": "s1"}, current="ai/done", dirty={"/repo"})
        self.run_cleanup(git, pr_route("ai/done", "s1"))
        self.assertFalse(git.ran("switch", "-q", "main"))
        self.assertFalse(git.ran("branch", "-D", "ai/done"))

    def test_dry_run_changes_nothing(self):
        git = FakeGit({"main": "m", "ai/done": "s1"}, current="main")
        lines = self.run_cleanup(git, pr_route("ai/done", "s1"), dry_run=True)
        self.assertFalse(git.ran("branch", "-D", "ai/done"))
        self.assertTrue(any("dry-run" in ln for ln in lines))

    def test_worktree_removal_rules(self):
        wts = ("worktree /repo\nbranch refs/heads/main\n\n"
               "worktree /repo/.tmp/worktrees/a\nbranch refs/heads/ai/a\n\n"
               "worktree /home/u/.t3/worktrees/p/b\nbranch refs/heads/ai/b\n\n"
               "worktree /repo/.tmp/worktrees/c\nbranch refs/heads/ai/c\n")
        branches = {"main": "m", "ai/a": "sa", "ai/b": "sb", "ai/c": "sc"}
        routes = {**pr_route("ai/a", "sa"), **pr_route("ai/b", "sb"), **pr_route("ai/c", "sc")}
        git = FakeGit(branches, current="main", worktrees=wts, dirty={"/repo/.tmp/worktrees/c"})
        lines = self.run_cleanup(git, routes)  # --worktrees なし: 何も消さない
        self.assertFalse(git.ran("worktree", "remove"))
        self.assertEqual(sum("--worktrees で消せる" in ln for ln in lines), 3)
        git = FakeGit(branches, current="main", worktrees=wts, dirty={"/repo/.tmp/worktrees/c"})
        self.run_cleanup(git, routes, remove_worktrees=True)
        self.assertTrue(git.ran("worktree", "remove", "/repo/.tmp/worktrees/a"))
        self.assertTrue(git.ran("branch", "-D", "ai/a"))
        self.assertFalse(git.ran("worktree", "remove", "/home/u/.t3/worktrees/p/b"))  # T3 管理は触らない
        self.assertFalse(git.ran("worktree", "remove", "/repo/.tmp/worktrees/c"))  # 未コミットの変更あり
        self.assertFalse(git.ran("branch", "-D", "ai/b"))
        self.assertFalse(git.ran("branch", "-D", "ai/c"))


    def test_worktree_with_keep_files_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp) / ".tmp" / "keep"
            keep.mkdir(parents=True)
            (keep / "plan.md").write_text("plan\n", encoding="utf-8")  # gitignore 対象で、status には出ない資料
            wts = f"worktree /repo\nbranch refs/heads/main\n\nworktree {tmp}\nbranch refs/heads/ai/a\n"
            git = FakeGit({"main": "m", "ai/a": "sa"}, current="main", worktrees=wts)
            lines = self.run_cleanup(git, pr_route("ai/a", "sa"), remove_worktrees=True)
            self.assertFalse(git.ran("worktree", "remove"))
            self.assertFalse(git.ran("branch", "-D", "ai/a"))
            self.assertTrue(any(".tmp/keep/" in ln for ln in lines), lines)
            (keep / "plan.md").unlink()  # 資料が無ければ消せる
            git = FakeGit({"main": "m", "ai/a": "sa"}, current="main", worktrees=wts)
            self.run_cleanup(git, pr_route("ai/a", "sa"), remove_worktrees=True)
            self.assertTrue(git.ran("worktree", "remove", tmp))


class IssueTests(unittest.TestCase):
    def test_claims(self):
        prs = [{"number": 3, "head": {"ref": "ai/12-fix"}, "title": "t", "body": ""},
               {"number": 4, "head": {"ref": "feature/y"}, "title": "refs #7", "body": ""},
               {"number": 5, "head": {"ref": "feature/z"}, "title": "t", "body": "fixes #123"}]
        self.assertEqual(ftd.claims_for(12, ["ai/12-fix", "ai/120-other"], prs), ["branch:ai/12-fix", "pr:#3"])
        self.assertEqual(ftd.claims_for(7, [], prs), ["pr:#4"])
        self.assertEqual(ftd.claims_for(12, [], prs[2:]), [])  # #123 は #12 ではない
        self.assertEqual(ftd.claims_for(1, ["ai/issue-1", "ai/10-x"], []), ["branch:ai/issue-1"])

    def test_report_excludes_prs_and_marks_claimed(self):
        issues = [{"number": 12, "title": "Fix the bug!", "html_url": "u12", "pull_request": None},  # Gitea は null を持つ
                  {"number": 9, "title": "日本語のみ", "html_url": "u9"},
                  {"number": 50, "title": "a pr", "pull_request": {}}]
        client = fcl.ForgeClient("github", FakeGh({
            ("GET", "/repos/owner/repo/issues?state=open&labels=ai%3Aready&limit=100&per_page=100"): [(200, issues)],
            ("GET", "/repos/owner/repo/branches?limit=100&per_page=100"): [(200, [{"name": "ai/12-fix-the-bug"}, {"name": "main"}])],
            ("GET", "/repos/owner/repo/pulls?state=open&limit=100&per_page=100"): [(200, [])],
        }), "owner", "repo")
        report = ftd.issue_report(client)
        self.assertEqual([r["number"] for r in report], [9, 12])
        self.assertEqual(report[0]["claimed_by"], [])
        self.assertEqual(report[0]["suggested_branch"], "ai/9-issue")
        self.assertEqual(report[1]["claimed_by"], ["branch:ai/12-fix-the-bug"])
        lines = ftd.format_report(report, "ai:ready")
        self.assertIn("未着手", lines[0])
        self.assertIn("着手済み", lines[1])

    def test_empty(self):
        client = fcl.ForgeClient("gitea", FakeApi({
            ("GET", "/repos/owner/repo/issues?state=open&labels=ai%3Aready&limit=100&per_page=100&type=issues"): [(200, [])],
        }), "owner", "repo")
        self.assertEqual(ftd.issue_report(client), [])
        self.assertIn("ありません", ftd.format_report([], "ai:ready")[0])


# ---------------------------------------------------------------------------
# cmd_pr: 着地方式（auto / client / server）と GitHub
# ---------------------------------------------------------------------------

CI_FILE = {".github/workflows/ci.yml": (
    "name: CI\non: pull_request\njobs:\n  ci:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n")}


class LandTests(unittest.TestCase):
    def setUp(self):
        self.dirs: list[Path] = []
        self.clock = Clock()
        self._land = gf.land_client
        gf.land_client = functools.partial(self._land, sleep=self.clock.sleep, clock=self.clock.now)
        self._hcm = gf.head_commit_message
        gf.head_commit_message = lambda cwd, git=gf.run_git: ("subject", "")

    def tearDown(self):
        import shutil
        gf.land_client = self._land
        gf.head_commit_message = self._hcm
        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)

    def repo(self, files):
        root = make_repo(files)
        self.dirs.append(root)
        return root

    def ns(self, root, **over):
        ns = argparse.Namespace(base=None, head="ai/x", no_push=True, title="t", body="b", no_automerge=False, wait=0,
                                interval=1.0, mode="auto", fix=False, runs_on="ubuntu-latest", grace=30.0, forge_kind="gitea")
        for k, v in over.items():
            setattr(ns, k, v)
        return ns

    def target(self, root, kind="gitea"):
        return gf.Target("https://github.com" if kind == "github" else "http://gitea.test", "owner", "repo", "origin", str(root))

    def gitea_routes(self, *, admin=False, protection=(404, {}), runs=None, merge=(200, None), pr_state=None):
        info = {"default_branch": "main", "permissions": {"admin": admin}, "allow_squash_merge": True, "allow_merge_commits": True}
        pr = pr_state or {"number": 7, "state": "open", "merged": False, "head": {"sha": SHA}}
        runs = runs or [(200, runs_payload((1, "queued", None))), (200, runs_payload((1, "completed", "success")))]
        return {
            ("GET", "/repos/owner/repo"): [(200, info)],
            ("GET", "/repos/owner/repo/branch_protections/main"): [protection],
            ("POST", "/repos/owner/repo/pulls"): [(201, {"number": 7})],
            ("GET", "/repos/owner/repo/pulls/7"): [(200, pr)],
            ("GET", f"/repos/owner/repo/actions/runs?head_sha={SHA}&limit=100&per_page=100"): runs,
            ("POST", "/repos/owner/repo/pulls/7/merge"): [merge],
        }

    def merges(self, api):
        return [c for c in api.calls if c[0] in ("POST", "PUT") and c[1].endswith("/pulls/7/merge")]

    def test_auto_without_admin_falls_back_to_client_and_merges_the_checked_head(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.gitea_routes(admin=False))
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root))
        self.assertEqual(rc, 0, out)
        self.assertIn("CI の完了を待ってからマージします", out)
        merge = self.merges(api)
        self.assertEqual(len(merge), 1)
        self.assertEqual(merge[0][2]["head_commit_id"], SHA)
        self.assertEqual([c for c in api.writes() if "branch_protections" in c[1]], [])  # 保護は触らない

    def test_auto_with_a_gate_uses_the_server_reservation_without_polling_runs(self):
        root = self.repo(CI_FILE)
        guard = {"enable_status_check": True, "status_check_contexts": ["CI / ci (pull_request)"]}
        routes = self.gitea_routes(admin=True, protection=(200, guard), merge=(201, {}))
        routes[("GET", "/repos/owner/repo/contents/.gitea/workflows?ref=main")] = [(404, {})]
        routes[("GET", "/repos/owner/repo/contents/.github/workflows?ref=main")] = [(404, {})]
        api = FakeApi(routes)
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root))
        self.assertEqual(rc, 0, out)
        self.assertIn("自動マージ: scheduled", out)
        self.assertFalse([c for c in api.calls if "actions/runs" in c[1]])

    def test_auto_falls_back_to_client_when_reservation_fails(self):
        root = self.repo(CI_FILE)
        guard = {"enable_status_check": True, "status_check_contexts": ["external/ci"]}
        routes = self.gitea_routes(admin=True, protection=(200, guard))
        routes[("POST", "/repos/owner/repo/pulls/7/merge")] = [(405, {"message": "nope"}), (200, None)]
        routes[("GET", "/repos/owner/repo/contents/.gitea/workflows?ref=main")] = [(404, {})]
        routes[("GET", "/repos/owner/repo/contents/.github/workflows?ref=main")] = [(404, {})]
        api = FakeApi(routes)
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root))
        self.assertEqual(rc, 0, out)
        self.assertIn("予約できないため", out)
        self.assertEqual(self.merges(api)[-1][2]["head_commit_id"], SHA)

    def test_client_failure_does_not_merge(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.gitea_routes(runs=[(200, runs_payload((1, "completed", "failure")))]))
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client"))
        self.assertEqual(rc, gf.EXIT_CI_FAILED, out)
        self.assertEqual(self.merges(api), [])

    def test_client_no_run_is_no_ci_and_does_not_merge(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.gitea_routes(runs=[(200, {"workflow_runs": []})]))
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client", grace=10.0))
        self.assertEqual(rc, gf.EXIT_NO_CI, out)
        self.assertEqual(self.merges(api), [])

    def test_client_timeout_keeps_the_pr_open(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.gitea_routes(runs=[(200, runs_payload((1, "in_progress", None)))]))
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client", wait=20))
        self.assertEqual(rc, gf.EXIT_TIMEOUT, out)
        self.assertEqual(self.merges(api), [])

    def test_head_moving_after_the_check_restarts_the_wait(self):
        root = self.repo(CI_FILE)
        new = "b" * 40
        routes = self.gitea_routes(runs=[(200, runs_payload((1, "completed", "success")))])
        routes[("POST", "/repos/owner/repo/pulls/7/merge")] = [(409, {"message": "Head commit mismatch"}), (200, None)]
        routes[("GET", f"/repos/owner/repo/actions/runs?head_sha={new}&limit=100&per_page=100")] = [
            (200, runs_payload((2, "completed", "success")))]

        class Moving(FakeApi):  # マージの 409 のあと、PR の head が新しい commit に変わる
            def request(self, method, path, body=None):
                result = super().request(method, path, body)
                if method == "POST" and path.endswith("/pulls/7/merge") and result[0] == 409:
                    self.routes[("GET", "/repos/owner/repo/pulls/7")] = [(200, {"number": 7, "state": "open", "merged": False,
                                                                                   "head": {"sha": new}})]
                return result

        api = Moving(routes)
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client"))
        self.assertEqual(rc, 0, out)
        merges = self.merges(api)
        self.assertEqual([m[2]["head_commit_id"] for m in merges], [SHA, new])
        self.assertIn("HEAD が変わった", out)

    def test_merge_conflict_stops_instead_of_waiting_until_the_deadline(self):
        root = self.repo(CI_FILE)
        routes = self.gitea_routes(runs=[(200, runs_payload((1, "completed", "success")))])
        routes[("POST", "/repos/owner/repo/pulls/7/merge")] = [(409, {"message": "Merge Conflict"})]
        api = FakeApi(routes)
        with self.assertRaises(gf.FlowError) as cm:
            quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client"))
        self.assertIn("Merge Conflict", str(cm.exception))
        self.assertEqual(len(self.merges(api)), 1)

    def test_auto_falls_back_to_client_when_branch_protection_is_not_readable(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.gitea_routes(admin=True, protection=(403, {"message": "forbidden"})))
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root))
        self.assertEqual(rc, 0, out)
        self.assertIn("CI の完了を待ってからマージします", out)
        self.assertEqual(len(self.merges(api)), 1)

    def test_pr_closed_while_waiting(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.gitea_routes(pr_state={"number": 7, "state": "closed", "merged": False, "head": {"sha": SHA}}))
        rc, _out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client"))
        self.assertEqual(rc, gf.EXIT_CI_FAILED)
        self.assertEqual(self.merges(api), [])

    def test_no_ci_in_the_work_tree_stops_before_push_and_pr(self):
        root = self.repo({"go.mod": "module x\n"})
        api = FakeApi(self.gitea_routes())
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client"))
        self.assertEqual(rc, gf.EXIT_NO_CI)
        self.assertIn("--fix", out)
        self.assertEqual(api.writes(), [])

    def test_fix_adds_ci_on_the_branch_then_lands(self):
        root = self.repo({"go.mod": "module x\n"})
        api = FakeApi(self.gitea_routes())
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client", fix=True))
        self.assertEqual(rc, 0, out)
        self.assertIn("最小 CI を追加: .gitea/workflows/ci.yml", out)
        subject = git_out(root, "log", "-1", "--format=%s").strip()
        self.assertTrue(subject.startswith("ci:"))
        self.assertEqual(len(self.merges(api)), 1)

    def test_fix_keeps_the_work_commit_as_the_default_title_and_body(self):
        """`--fix` の CI コミットが最新になっても、既定の題・本文は利用者の変更から取る（GitHub 実機で、題が「ci: …」になった不具合）。"""
        gf.head_commit_message = self._hcm  # setUp の偽物を戻し、既定の題・本文の経路を実コードで通す
        root = self.repo({"go.mod": "module x\n"})
        (root / "feature.go").write_text("package x\n", encoding="utf-8")
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        for args in (["add", "-A"], ["commit", "-q", "-m", "feat: 機能を足す", "-m", "本文の 1 行目"]):
            subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)
        api = FakeApi(self.gitea_routes())
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.ns(root, mode="client", fix=True, title=None, body=None))
        self.assertEqual(rc, 0, out)
        self.assertTrue(git_out(root, "log", "-1", "--format=%s").startswith("ci:"))  # 最新は CI コミット
        created = next(c for c in api.calls if c[0] == "POST" and c[1] == "/repos/owner/repo/pulls")[2]
        self.assertEqual(created["title"], "feat: 機能を足す")
        self.assertEqual(created["body"], "本文の 1 行目")

    def test_fix_refuses_unknown_stacks(self):
        root = self.repo({"README.md": "x"})
        with self.assertRaises(gf.FlowError) as cm:
            quiet(gf.cmd_pr, FakeApi(self.gitea_routes()), self.target(root), self.ns(root, mode="client", fix=True))
        self.assertIn("言語も検出できない", str(cm.exception))

    def test_server_mode_does_not_fall_back(self):
        root = self.repo(CI_FILE)
        with self.assertRaises(gf.GateUnavailable):
            quiet(gf.cmd_pr, FakeApi(self.gitea_routes(admin=False)), self.target(root), self.ns(root, mode="server"))

    def github_routes(self, runs=None, merge=(200, {"merged": True})):
        runs = runs or [(200, runs_payload((1, "in_progress", None))), (200, runs_payload((1, "completed", "success")))]
        return {
            ("GET", "/repos/owner/repo"): [(200, {"default_branch": "main"})],
            ("POST", "/repos/owner/repo/pulls"): [(201, {"number": 7})],
            ("GET", "/repos/owner/repo/pulls/7"): [(200, {"number": 7, "state": "open", "merged": False, "head": {"sha": SHA}})],
            ("GET", f"/repos/owner/repo/actions/runs?head_sha={SHA}&limit=100&per_page=100"): runs,
            ("PUT", "/repos/owner/repo/pulls/7/merge"): [merge],
            ("DELETE", "/repos/owner/repo/git/refs/heads/ai/x"): [(204, None)],
        }

    def test_github_lands_by_waiting_for_runs_and_pinning_the_head(self):
        root = self.repo(CI_FILE)
        api = FakeGh(self.github_routes())
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root, "github"), self.ns(root, forge_kind="github"))
        self.assertEqual(rc, 0, out)
        put = [c for c in api.calls if c[0] == "PUT"]
        self.assertEqual(put[0][2], {"merge_method": "squash", "sha": SHA})
        self.assertTrue([c for c in api.calls if c[0] == "DELETE"])
        self.assertFalse([c for c in api.calls if "branch_protections" in c[1] or "/protection" in c[1]])

    def test_github_rejects_server_mode_and_github_only_commands(self):
        root = self.repo(CI_FILE)
        with self.assertRaises(gf.FlowError):
            quiet(gf.cmd_pr, FakeGh(self.github_routes()), self.target(root, "github"), self.ns(root, forge_kind="github", mode="server"))
        rc, _out, err = quiet(gf.main, ["--forge", "github", "--repo", "o/r", "protect"])
        self.assertEqual(rc, gf.EXIT_ERROR)
        self.assertIn("Gitea 専用", err)


class ForgeDetectionTests(unittest.TestCase):
    def git(self, url):
        return lambda args, *, cwd=None, env=None: subprocess.CompletedProcess(args, 0 if url else 1, (url or "") + "\n", "")

    def ns(self, **over):
        ns = argparse.Namespace(forge="auto", url=None, repo=None, remote="origin", cwd=None)
        for k, v in over.items():
            setattr(ns, k, v)
        return ns

    def test_remote_host(self):
        for url, host in (("https://github.com/o/r.git", "github.com"), ("git@github.com:o/r.git", "github.com"),
                          ("ssh://git@GitHub.com/o/r", "github.com"), ("http://nas:4000/o/r.git", "nas"),
                          ("/local/path", ""), ("C:\\x\\y", "")):
            self.assertEqual(gf._remote_host(url), host, url)

    def test_detect_forge(self):
        self.assertEqual(gf.detect_forge(self.ns(), {}, self.git("git@github.com:o/r.git")), "github")
        self.assertEqual(gf.detect_forge(self.ns(), {}, self.git("http://nas:4000/o/r.git")), "gitea")
        self.assertEqual(gf.detect_forge(self.ns(), {}, self.git("")), "gitea")
        # Gitea の URL を明示したら、origin が github.com でも Gitea
        self.assertEqual(gf.detect_forge(self.ns(url="http://nas:4000"), {}, self.git("git@github.com:o/r.git")), "gitea")
        self.assertEqual(gf.detect_forge(self.ns(), {"GITEA_URL": "http://nas:4000"}, self.git("git@github.com:o/r.git")), "gitea")
        self.assertEqual(gf.detect_forge(self.ns(forge="github"), {}, self.git("http://nas:4000/o/r.git")), "github")

    def test_resolve_github_target(self):
        t = gf.resolve_github_target(self.ns(), self.git("git@github.com:owner/repo.git"))
        self.assertEqual((t.base_url, t.owner, t.repo), ("https://github.com", "owner", "repo"))
        t = gf.resolve_github_target(self.ns(), self.git("https://github.com/o2/r2"))
        self.assertEqual((t.owner, t.repo), ("o2", "r2"))
        t = gf.resolve_github_target(self.ns(repo="x/y"), self.git(""))
        self.assertEqual((t.owner, t.repo), ("x", "y"))
        with self.assertRaises(gf.FlowError):
            gf.resolve_github_target(self.ns(), self.git(""))


if __name__ == "__main__":
    unittest.main()
