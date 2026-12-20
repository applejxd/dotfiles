"""gitea_flow の単体テスト（ネットワーク・git は偽物に差し替え）。

    python3 -m unittest discover -s test -p 'test_gitea_flow.py'
"""
from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import os
import random
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"))
import gitea_flow as gf  # noqa: E402

TOKEN = "s3cr3t-token-value"

_STATE_DIR = tempfile.TemporaryDirectory()
STATE_DIR = Path(_STATE_DIR.name) / "state"
os.environ["GITEA_FLOW_STATE"] = str(STATE_DIR)  # 試験が実際の ~/.config を読み書きしない


def tearDownModule():
    _STATE_DIR.cleanup()


def set_applied(contexts):
    """この CLI が以前に自動設定した必須チェック名を、TARGET に対して記録した状態にする。"""
    for f in STATE_DIR.glob("*") if STATE_DIR.exists() else []:
        f.unlink()
    if contexts is not None:
        gf.save_applied(TARGET, "main", contexts)


class FakeApi(gf.Api):
    """(method, path) → [(status, data), ...] の台本で応答する。呼び出しは calls に記録する。"""

    def __init__(self, routes: dict[tuple[str, str], list[tuple[int, object]]]) -> None:
        super().__init__("http://gitea.test", TOKEN)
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


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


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

TARGET = gf.Target("http://gitea.test", "owner", "repo", "origin", None)


def repo_info(**over):
    base = {
        "default_branch": "main", "permissions": {"admin": True, "push": True}, "has_actions": True,
        "allow_merge_commits": True, "allow_rebase": True, "allow_rebase_explicit": True,
        "allow_squash_merge": True, "default_merge_style": "merge", "default_delete_branch_after_merge": False,
    }
    base.update(over)
    return base


def protect_args(**over):
    ns = argparse.Namespace(branch=None, check=None, dry_run=False)
    for k, v in over.items():
        setattr(ns, k, v)
    return ns


def workflow_routes():
    return {
        ("GET", "/repos/owner/repo/contents/.gitea/workflows?ref=main"): [(200, [{"name": "ci.yml", "type": "file"}])],
        ("GET", "/repos/owner/repo/contents/.gitea/workflows/ci.yml?ref=main"): [(200, {"content": b64(CI_YML)})],
    }


def quiet(fn, *a, **k):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        result = fn(*a, **k)
    return result, out.getvalue(), err.getvalue()


class RemoteParsingTests(unittest.TestCase):
    def test_http_with_credentials_are_dropped(self):
        info = gf.parse_http_remote("http://user:pw@nas.local:4000/applejxd/mytv.git")
        self.assertEqual(info, gf.RemoteInfo("http://nas.local:4000", "applejxd", "mytv"))
        self.assertNotIn("pw", info.base_url)

    def test_ssh_remotes_are_not_inferred(self):
        self.assertIsNone(gf.parse_http_remote("ssh://git@nas:2222/o/r.git"))
        self.assertIsNone(gf.parse_http_remote("git@nas:o/r.git"))

    def test_ssh_remotes_give_owner_and_repo_only(self):
        self.assertEqual(gf.parse_ssh_remote("git@nas:o/r.git"), ("o", "r"))
        self.assertEqual(gf.parse_ssh_remote("ssh://git@nas:2222/o/r.git"), ("o", "r"))
        self.assertIsNone(gf.parse_ssh_remote("https://h/o/r.git"))

    def test_valid_ssh_forms_are_accepted(self):
        for url in ("git@a:owner/repo.git", "ssh://git@[2001:db8::1]:2222/owner/repo.git", "git@[::1]:owner/repo", "ssh://h/owner/repo"):
            with self.subTest(url=url):
                self.assertEqual(gf.parse_ssh_remote(url), ("owner", "repo"))

    def test_local_paths_are_not_ssh(self):
        for url in ("../owner/repo", "./owner/repo", "/srv/git/owner/repo", "C:/x/y", "C:foo/bar", "file:///a/b", "owner/repo",
                    "ssh://h/a/b/c"):
            with self.subTest(url=url):
                self.assertIsNone(gf.parse_ssh_remote(url))

    def test_local_path_origin_never_resolves_to_a_forge_repo(self):
        def git(args, cwd=None, env=None):
            return subprocess.CompletedProcess(args, 0, "../owner/repo\n", "")
        with self.assertRaises(gf.FlowError):
            gf.resolve_target(url=None, repo=None, remote="origin", cwd=None, env={"GITEA_URL": "https://forge.test"}, git=git)

    def test_subpath_is_kept_in_base(self):
        info = gf.parse_http_remote("https://h.example/gitea/o/r")
        self.assertEqual((info.base_url, info.owner, info.repo), ("https://h.example/gitea", "o", "r"))

    def test_split_slug(self):
        self.assertEqual(gf.split_slug("a/b.git"), ("a", "b"))
        with self.assertRaises(gf.FlowError):
            gf.split_slug("nope")

    def test_resolve_target_prefers_explicit(self):
        def git(args, cwd=None, env=None):
            return subprocess.CompletedProcess(args, 0, "ssh://git@nas:2222/o/r.git\n", "")
        # ssh remote では owner/repo は導出できるが、接続先の URL は GITEA_URL（または --url）が要る
        self.assertRaises(gf.FlowError, gf.resolve_target, url=None, repo=None, remote="origin", cwd=None, env={}, git=git)
        t = gf.resolve_target(url="http://nas:4000/", repo=None, remote="origin", cwd=None, env={}, git=git)
        self.assertEqual((t.base_url, t.owner, t.repo), ("http://nas:4000", "o", "r"))
        t = gf.resolve_target(url=None, repo="x/y", remote="origin", cwd=None, env={"GITEA_URL": "http://nas:4000"}, git=git)
        self.assertEqual((t.base_url, t.owner, t.repo), ("http://nas:4000", "x", "y"))


class TokenTests(unittest.TestCase):
    def test_env_wins(self):
        self.assertEqual(gf.load_token(None, {"GITEA_TOKEN": " abc "}), ("abc", "env:GITEA_TOKEN"))

    def test_file_and_missing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "t")
            p.write_text("filetok\n")
            os.chmod(p, 0o600)
            self.assertEqual(gf.load_token(str(p), {})[0], "filetok")
            with self.assertRaises(gf.FlowError) as cm:
                gf.load_token(str(Path(d, "none")), {})
            self.assertNotIn("filetok", str(cm.exception))

    def test_loose_permission_warns_but_works(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "t")
            p.write_text("tok")
            os.chmod(p, 0o644)
            (tok, _), _, err = quiet(lambda: gf.load_token(str(p), {}))
            self.assertEqual(tok, "tok")
            if os.name == "nt":  # POSIX の権限ビットは Windows の ACL を表さない
                self.assertNotIn("0600", err)
            else:
                self.assertIn("0600", err)
            self.assertNotIn("tok\n", err)

    def test_redact(self):
        self.assertEqual(gf.redact("a TOKEN b", ["TOKEN", ""]), "a *** b")


class WorkflowParsingTests(unittest.TestCase):
    def test_basic(self):
        wf = gf.parse_workflow("ci.yml", CI_YML)
        self.assertEqual((wf.name, wf.on_pull_request), ("CI Gate", True))
        self.assertEqual([(j.job_id, j.name, j.has_matrix) for j in wf.jobs], [("ci-gate", "ci-gate", False)])

    def test_job_name_override_quotes_comments(self):
        text = (
            "# header\nname: 'My CI'  # comment\non: [push, pull_request]\njobs:\n"
            "  # note\n  test:\n    name: \"Unit Tests\"\n    runs-on: x\n  lint:\n    runs-on: y\n"
        )
        wf = gf.parse_workflow("a.yml", text)
        self.assertEqual(wf.name, "My CI")
        self.assertTrue(wf.on_pull_request)
        self.assertEqual([(j.job_id, j.name) for j in wf.jobs], [("test", "Unit Tests"), ("lint", "lint")])

    def test_matrix_detected_and_step_name_not_confused(self):
        text = (
            "on: pull_request\njobs:\n  t:\n    strategy:\n      matrix:\n        py: ['3.11']\n"
            "    steps:\n      - name: not-a-job-name\n        run: x\n"
        )
        wf = gf.parse_workflow("m.yml", text)
        self.assertTrue(wf.jobs[0].has_matrix)
        self.assertEqual(wf.jobs[0].name, "t")

    def test_push_only_is_not_pull_request(self):
        wf = gf.parse_workflow("p.yml", "on: push\njobs:\n  a:\n    runs-on: x\n")
        self.assertFalse(wf.on_pull_request)

    def test_on_is_read_structurally_not_by_text_search(self):
        jobs = "jobs:\n  a:\n    runs-on: x\n"
        cases = {
            "on: push  # pull_request: planned\n": False,
            "on:\n  # pull_request:\n  push:\n": False,
            "on:\n  push:\n    branches: [main]\n": False,
            "on:\n  pull_request_target:\n": False,
            "on: pull_request\n": True,
            "on: [push, pull_request]\n": True,
            "on:\n  push:\n    branches: [main]\n  pull_request:\n    branches: [main]\n": True,
            "on:\n  - push\n  - pull_request\n": True,
            "on: {pull_request: {branches: [main]}}\n": True,
            "on:\n- pull_request\n": True,  # インデントなしの配列（正当な YAML）
            "on:\n- push\n": False,
            "on: {push: {branches: [pull_request]}}\n": False,  # フィルタ内の値はイベントではない
            "on:\n  push:\n    branches:\n    - pull_request\n": False,
            "on: {push, pull_request}\n": True,
            "on:\n- \"pull_request\"\n": True,
            "on:\n  - 'pull_request'  # c\n": True,
            "on: {push: {branches: ['release]']}, pull_request: {}}\n": True,  # 引用符内の括弧は構造ではない
            "on: {push: {branches: ['release]}', pull_request, 'stable']}}\n": False,
            "on: [push, 'pull_request']  # c\n": True,
            "on:\n  \"pull_request\":\n    branches: [main]\n": True,
            "on: {pull_request: , push: }\n": True,
            'on: {push: {branches: ["release]}"]}, "pull\\x5frequest": {}}\n': True,  # YAML のエスケープを解く
            'on: [push, "pull\\u005frequest"]\n': True,
            'on: [push, "pull_\\request"]\n': False,  # \r は改行（CR）
            'on:\n  - "pull\\x5frequest"\n': True,
            "on: [push, pull_request: ]\n": False,  # 1 組の対応を持つ要素はイベント名ではない
        }
        for head, expected in cases.items():
            with self.subTest(head=head):
                self.assertEqual(gf.parse_workflow("w.yml", head + jobs).on_pull_request, expected)


_EVENTS = ["push", "pull_request", "pull_request_target", "workflow_dispatch", "schedule"]
_FILTERS = ["branches: [main]", "branches: ['release]']", "branches: ['a,b', pull_request]", "types: [opened]"]


def _quoted(name: str, rng: random.Random) -> str:
    if name == "pull_request" and rng.random() < 0.3:  # エスケープで書いた名前（正しいものと、別の文字になるもの）
        forms = ["pull\\x5frequest", "pull\\u005frequest", "pull\\U0000005frequest", "pull_\\request", "pull\\_request"]
        return '"' + rng.choice(forms) + '"'
    return rng.choice([name, f'"{name}"', f"'{name}'"])


def _random_on(rng: random.Random) -> str:
    """`on:` の書き方（1 行・ブロック・インデントなしの配列・引用・コメント・フィルタ）を無作為に作る。"""
    evs = rng.sample(_EVENTS, rng.randint(1, 3))
    style = rng.choice(["scalar", "flowlist", "flowmap", "blocklist", "blocklist0", "blockmap"])
    comment = rng.choice(["", "  # c"])
    if style == "scalar":
        return f"on: {_quoted(evs[0], rng)}{comment}\n"
    if style == "flowlist":
        return f"on: [{', '.join(_quoted(e, rng) for e in evs)}]{comment}\n"
    if style == "flowmap":
        parts = [f"{_quoted(e, rng)}: {{{rng.choice(_FILTERS)}}}" if rng.random() < 0.5 else _quoted(e, rng) for e in evs]
        return "on: {" + ", ".join(parts) + "}" + comment + "\n"
    if style in ("blocklist", "blocklist0"):
        pad = "  " if style == "blocklist" else ""
        return "on:" + comment + "\n" + "".join(f"{pad}- {_quoted(e, rng)}{rng.choice(['', '  # x'])}\n" for e in evs)
    out = "on:" + comment + "\n"
    for e in evs:
        flt = rng.choice(["branches: [main]", "branches: ['release]']", "branches:\n      - pull_request", "types: [opened]", ""])
        out += f"  {_quoted(e, rng)}:\n" + (f"    {flt}\n" if flt else "")
    return out


class FlowParserTerminationTests(unittest.TestCase):
    def test_garbage_flow_input_always_terminates_without_error(self):
        rng = random.Random(7)
        alphabet = "[]{},:'\" #-ab\\_"
        for text in ["on: [push, pull_request: ]\n", "on: [:, ::, ]\n", "on: {: , :: }\n", "on: [\n", "on: {\n", 'on: ["\n']:
            gf.parse_workflow("w.yml", text + "jobs:\n  a:\n    runs-on: x\n")
        for _ in range(3000):
            body = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
            gf.parse_workflow("w.yml", f"on: {body}\njobs:\n  a:\n    runs-on: x\n")


@unittest.skipUnless(importlib.util.find_spec("yaml"), "PyYAML が無い（uv の検証環境では入っている）")
class OnTriggerAgainstPyYamlTests(unittest.TestCase):
    def test_on_pull_request_matches_pyyaml(self):
        import yaml

        rng = random.Random(20261220)
        jobs = "jobs:\n  a:\n    runs-on: x\n"
        for _ in range(3000):
            text = _random_on(rng) + jobs
            doc = yaml.safe_load(text)
            on = doc.get(True, doc.get("on"))  # YAML 1.1 では `on` が真偽値になる
            want = on == "pull_request" if isinstance(on, str) else "pull_request" in (on or [])
            self.assertEqual(gf.parse_workflow("w.yml", text).on_pull_request, want, text)


class DeriveContextTests(unittest.TestCase):
    def test_named_and_unnamed(self):
        named = gf.parse_workflow("a.yml", CI_YML)
        unnamed = gf.parse_workflow("b.yml", "on: pull_request\njobs:\n  build:\n    runs-on: x\n")
        self.assertEqual(gf.derive_contexts([named, unnamed]),
                         ["CI Gate / ci-gate (pull_request)", "* / build (pull_request)"])

    def test_push_only_workflow_ignored(self):
        self.assertEqual(gf.derive_contexts([gf.parse_workflow("p.yml", "on: push\njobs:\n  a:\n    runs-on: x\n")]), [])

    def test_matrix_requires_explicit_check(self):
        wf = gf.parse_workflow("m.yml", "on: pull_request\njobs:\n  t:\n    strategy:\n      matrix:\n        a: [1]\n")
        with self.assertRaises(gf.FlowError):
            gf.derive_contexts([wf])


class DiffersTests(unittest.TestCase):
    def test_list_order_insensitive(self):
        self.assertFalse(gf.differs({"c": ["b", "a"], "x": 1}, {"c": ["a", "b"]}))
        self.assertTrue(gf.differs({"c": ["a"]}, {"c": ["a", "b"]}))
        self.assertTrue(gf.differs(None, {"x": 1}))
        self.assertTrue(gf.differs({}, {"x": False}))


class ProtectTests(unittest.TestCase):
    def routes(self, existing_prot=None):
        r = workflow_routes()
        r[("GET", "/repos/owner/repo")] = [(200, repo_info())]
        r[("GET", "/repos/owner/repo/branch_protections/main")] = [(404, {})] if existing_prot is None else [(200, existing_prot)]
        r[("PATCH", "/repos/owner/repo")] = [(200, {})]
        r[("POST", "/repos/owner/repo/branch_protections")] = [(201, {})]
        r[("PATCH", "/repos/owner/repo/branch_protections/main")] = [(200, {})]
        return r

    def test_creates_protection_with_derived_context(self):
        api = FakeApi(self.routes())
        rc, out, _ = quiet(gf.cmd_protect, api, TARGET, protect_args())
        self.assertEqual(rc, 0)
        post = next(c for c in api.writes() if c[0] == "POST")
        self.assertEqual(post[2]["status_check_contexts"], ["CI Gate / ci-gate (pull_request)"])
        self.assertFalse(post[2]["enable_push"])
        self.assertTrue(post[2]["enable_status_check"])
        self.assertTrue(post[2]["block_admin_merge_override"])
        self.assertEqual(post[2]["branch_name"], "main")
        patch = next(c for c in api.writes() if c[0] == "PATCH")
        self.assertTrue(patch[2]["allow_squash_merge"])
        self.assertFalse(patch[2]["allow_merge_commits"])
        self.assertNotIn(TOKEN, out)

    def test_idempotent_second_run_writes_nothing(self):
        desired = gf.protection_payload(["CI Gate / ci-gate (pull_request)"])
        routes = self.routes(existing_prot={**desired, "branch_name": "main"})
        routes[("GET", "/repos/owner/repo")] = [(200, repo_info(**gf.REPO_SETTINGS))]
        api = FakeApi(routes)
        rc, out, _ = quiet(gf.cmd_protect, api, TARGET, protect_args())
        self.assertEqual(rc, 0)
        self.assertEqual(api.writes(), [])
        self.assertIn("変更なし", out)

    def test_updates_when_contexts_differ(self):
        stale = {**gf.protection_payload(["old"]), "branch_name": "main"}
        api = FakeApi(self.routes(existing_prot=stale))
        quiet(gf.cmd_protect, api, TARGET, protect_args())
        self.assertTrue(any(c[0] == "PATCH" and c[1].endswith("/branch_protections/main") for c in api.writes()))

    def test_dry_run_never_writes(self):
        api = FakeApi(self.routes())
        rc, out, _ = quiet(gf.cmd_protect, api, TARGET, protect_args(dry_run=True))
        self.assertEqual((rc, api.writes()), (0, []))
        self.assertIn("dry-run", out)

    def test_refuses_without_workflow(self):
        r = self.routes()
        r[("GET", "/repos/owner/repo/contents/.gitea/workflows?ref=main")] = [(404, {})]
        r[("GET", "/repos/owner/repo/contents/.github/workflows?ref=main")] = [(404, {})]
        api = FakeApi(r)
        with self.assertRaises(gf.FlowError) as cm:
            quiet(gf.cmd_protect, api, TARGET, protect_args())
        self.assertIn("先に", str(cm.exception))
        self.assertEqual(api.writes(), [])

    def test_derived_contexts_are_recorded_but_explicit_ones_are_not(self):
        set_applied(None)
        quiet(gf.cmd_protect, FakeApi(self.routes()), TARGET, protect_args())
        self.assertEqual(gf.load_applied(TARGET, "main"), ["CI Gate / ci-gate (pull_request)"])
        set_applied(None)
        quiet(gf.cmd_protect, FakeApi(self.routes()), TARGET, protect_args(check=["* / x (pull_request)"]))
        self.assertEqual(gf.load_applied(TARGET, "main"), [])
        quiet(gf.cmd_protect, FakeApi(self.routes()), TARGET, protect_args(dry_run=True))
        self.assertEqual(gf.load_applied(TARGET, "main"), [])

    def test_unchanged_protection_does_not_claim_the_names_as_auto(self):
        desired = gf.protection_payload(["CI Gate / ci-gate (pull_request)"])
        routes = self.routes(existing_prot={**desired, "branch_name": "main"})
        routes[("GET", "/repos/owner/repo")] = [(200, repo_info(**gf.REPO_SETTINGS))]
        set_applied(None)
        quiet(gf.cmd_protect, FakeApi(routes), TARGET, protect_args())
        self.assertEqual(gf.load_applied(TARGET, "main"), [])  # 由来が分からない名前は、自動設定とみなさない

    def test_explicit_check_skips_workflow_lookup(self):
        r = self.routes()
        api = FakeApi({k: v for k, v in r.items() if "contents" not in k[1]})
        quiet(gf.cmd_protect, api, TARGET, protect_args(check=["* / x (pull_request)"]))
        post = next(c for c in api.writes() if c[0] == "POST")
        self.assertEqual(post[2]["status_check_contexts"], ["* / x (pull_request)"])

    def test_requires_admin(self):
        r = self.routes()
        r[("GET", "/repos/owner/repo")] = [(200, repo_info(permissions={"admin": False}))]
        with self.assertRaises(gf.FlowError):
            quiet(gf.cmd_protect, FakeApi(r), TARGET, protect_args())


class AutoMergeTests(unittest.TestCase):
    def test_statuses(self):
        for status, expected in ((200, "merged"), (201, "scheduled")):
            api = FakeApi({("POST", "/repos/owner/repo/pulls/3/merge"): [(status, {})]})
            self.assertEqual(gf.schedule_automerge(api, TARGET, 3), expected)
            body = api.calls[0][2]
            self.assertEqual((body["Do"], body["merge_when_checks_succeed"]), ("squash", True))
        api = FakeApi({("POST", "/repos/owner/repo/pulls/3/merge"): [(405, {"message": "later"})]})
        self.assertTrue(gf.schedule_automerge(api, TARGET, 3).startswith("failed(HTTP 405"))
        for message in ("pull request is already scheduled to auto merge when checks succeed [pull_id: 3]",):
            api = FakeApi({("POST", "/repos/owner/repo/pulls/3/merge"): [(409, {"message": message})]})
            self.assertEqual(gf.schedule_automerge(api, TARGET, 3), "already")
        for message in ("conflict", "Auto merge could not be scheduled", "pull request is not already scheduled"):
            api = FakeApi({("POST", "/repos/owner/repo/pulls/3/merge"): [(409, {"message": message})]})
            self.assertTrue(gf.schedule_automerge(api, TARGET, 3).startswith("failed(HTTP 409"), message)


class WaitTests(unittest.TestCase):
    def run_wait(self, states, timeout=60):
        pulls = [(200, s[0]) for s in states]
        stats = [(200, s[1]) for s in states]
        api = FakeApi({
            ("GET", "/repos/owner/repo/pulls/9"): pulls,
            ("GET", "/repos/owner/repo/commits/abc/status"): stats,
        })
        t = [0.0]
        def clock():
            return t[0]
        def sleep(sec):
            t[0] += sec
        rc, out, _ = quiet(gf.wait_for_merge, api, TARGET, 9, timeout=timeout, interval=10, sleep=sleep, clock=clock)
        return rc, out

    def pull(self, **kw):
        return {"merged": False, "state": "open", "head": {"sha": "abc"}, **kw}

    def test_merged(self):
        rc, _out = self.run_wait([(self.pull(), {"state": "pending", "statuses": []}),
                                 (self.pull(merged=True), {})])
        self.assertEqual(rc, gf.EXIT_OK)

    def test_ci_failure(self):
        rc, out = self.run_wait([(self.pull(), {"state": "failure", "statuses": [{"context": "CI", "status": "failure"}]})])
        self.assertEqual(rc, gf.EXIT_CI_FAILED)
        self.assertIn("CI=failure", out)

    def test_closed_without_merge(self):
        rc, _ = self.run_wait([(self.pull(state="closed"), {})])
        self.assertEqual(rc, gf.EXIT_CI_FAILED)

    def test_timeout(self):
        rc, out = self.run_wait([(self.pull(), {"state": "pending", "statuses": []})], timeout=25)
        self.assertEqual(rc, gf.EXIT_TIMEOUT)
        self.assertIn("予約済み", out)


class PushTests(unittest.TestCase):
    def make_git(self, remote_url, push_rc=0, push_err=""):
        self.calls = []
        def git(args, cwd=None, env=None):
            self.calls.append((args, env))
            if args[:2] == ["remote", "get-url"]:
                return subprocess.CompletedProcess(args, 0, remote_url + "\n", "")
            return subprocess.CompletedProcess(args, push_rc, "", push_err)
        return git

    def test_token_goes_via_env_not_argv(self):
        api = FakeApi({("GET", "/user"): [(200, {"login": "me"})]})
        gf_git = self.make_git("http://gitea.test/owner/repo.git")
        quiet(gf.push_branch, api, TARGET, "ai/x", gf_git)
        args, env = self.calls[-1]
        self.assertNotIn(TOKEN, " ".join(args))
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.http://gitea.test/.extraHeader")
        expected = base64.b64encode(f"me:{TOKEN}".encode()).decode()
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], f"Authorization: Basic {expected}")
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")

    def test_ssh_remote_gets_no_header(self):
        api = FakeApi({})
        gf_git = self.make_git("ssh://git@gitea.test:2222/owner/repo.git")
        quiet(gf.push_branch, api, TARGET, "ai/x", gf_git)
        self.assertNotIn("GIT_CONFIG_COUNT", self.calls[-1][1])

    def test_failure_redacts_secret(self):
        api = FakeApi({("GET", "/user"): [(200, {"login": "me"})]})
        expected = base64.b64encode(f"me:{TOKEN}".encode()).decode()
        gf_git = self.make_git("http://gitea.test/owner/repo.git", 1, f"fatal: Authorization: Basic {expected} {TOKEN} rejected")
        with self.assertRaises(gf.FlowError) as cm:
            quiet(gf.push_branch, api, TARGET, "ai/x", gf_git)
        self.assertNotIn(TOKEN, str(cm.exception))
        self.assertNotIn(expected, str(cm.exception))


class PrFlowTests(unittest.TestCase):
    def test_find_or_create_reuses_existing_on_conflict(self):
        api = FakeApi({
            ("POST", "/repos/owner/repo/pulls"): [(409, {"message": "exists"})],
            ("GET", "/repos/owner/repo/pulls/main/ai%2Fx"): [(200, {"number": 5})],
        })
        pull, _out, _ = quiet(gf.find_or_create_pr, api, TARGET, "ai/x", "main", "t", "b")
        self.assertEqual(pull["number"], 5)

    def pr_ns(self, **over):
        ns = argparse.Namespace(base=None, head="ai/x", no_push=True, title="t", body="b",
                                no_automerge=False, wait=0, interval=1)
        for k, v in over.items():
            setattr(ns, k, v)
        return ns

    def pr_routes(self, protection, merge_status=201, merge_body=None):
        routes = {
            ("GET", "/repos/owner/repo"): [(200, repo_info())],
            ("GET", "/repos/owner/repo/branch_protections/main"): [protection],
            ("POST", "/repos/owner/repo/pulls"): [(201, {"number": 7})],
            ("POST", "/repos/owner/repo/pulls/7/merge"): [(merge_status, merge_body or {})],
        }
        return routes

    def run_pr(self, api, **over):
        over.setdefault("mode", "server")  # 既存の保護あり経路を検証する（auto の切り替えは test_gitea_flow_land.py）
        original = gf.head_commit_message
        gf.head_commit_message = lambda cwd, git=gf.run_git: ("subject", "")
        try:
            return quiet(gf.cmd_pr, api, TARGET, self.pr_ns(**over))
        finally:
            gf.head_commit_message = original

    def test_gate_present_does_not_touch_protection(self):
        guard = {"enable_status_check": True, "status_check_contexts": ["CI / x (pull_request)"]}
        api = FakeApi(self.pr_routes((200, guard)))
        rc, out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertIn("自動マージ: scheduled", out)
        self.assertEqual([c[1] for c in api.writes()], ["/repos/owner/repo/pulls", "/repos/owner/repo/pulls/7/merge"])

    def test_missing_gate_applies_protect_before_merge(self):
        routes = self.pr_routes((404, {}))
        routes.update(workflow_routes())
        routes[("PATCH", "/repos/owner/repo")] = [(200, {})]
        routes[("POST", "/repos/owner/repo/branch_protections")] = [(201, {})]
        api = FakeApi(routes)
        rc, out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertIn("先に protect を適用", out)
        order = [c[1] for c in api.writes()]
        self.assertLess(order.index("/repos/owner/repo/branch_protections"), order.index("/repos/owner/repo/pulls/7/merge"))

    def guarded_routes(self, contexts, workflow=True):
        guard = {"enable_status_check": True, "status_check_contexts": contexts}
        routes = self.pr_routes((200, guard))
        if workflow:
            routes.update(workflow_routes())
        routes[("PATCH", "/repos/owner/repo")] = [(200, {})]
        routes[("PATCH", "/repos/owner/repo/branch_protections/main")] = [(200, {})]
        return routes

    def protection_patch(self, api):
        return next((c for c in api.writes() if c[1] == "/repos/owner/repo/branch_protections/main"), None)

    def test_stale_auto_applied_check_is_replaced_before_merge(self):
        set_applied(["Old / gone (pull_request)"])
        api = FakeApi(self.guarded_routes(["Old / gone (pull_request)"]))
        rc, out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertIn("現行の workflow が発行しない", out)
        self.assertEqual(self.protection_patch(api)[2]["status_check_contexts"], ["CI Gate / ci-gate (pull_request)"])
        order = [(c[0], c[1]) for c in api.writes()]
        self.assertLess(order.index(("PATCH", "/repos/owner/repo/branch_protections/main")),
                        order.index(("POST", "/repos/owner/repo/pulls/7/merge")))
        self.assertEqual(gf.load_applied(TARGET, "main"), ["CI Gate / ci-gate (pull_request)"])

    def test_explicit_check_that_differs_from_derived_name_is_kept(self):
        set_applied(None)  # この CLI が設定した記録は無い（明示した --check・他の CI）
        explicit = "Runner reported / ci-gate (pull_request)"
        api = FakeApi(self.guarded_routes([explicit]))
        rc, out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertIsNone(self.protection_patch(api))
        self.assertIn("明示設定とみなして残します", out)

    def test_external_check_is_kept_next_to_a_replaced_auto_check(self):
        set_applied(["Old / gone (pull_request)"])
        api = FakeApi(self.guarded_routes(["Old / gone (pull_request)", "external/ci"]))
        rc, _out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertEqual(self.protection_patch(api)[2]["status_check_contexts"],
                         ["external/ci", "CI Gate / ci-gate (pull_request)"])

    def test_auto_check_with_no_pull_request_workflow_stops_instead_of_waiting_forever(self):
        set_applied(["CI Gate / ci-gate (pull_request)"])
        push_only = CI_YML.replace("pull_request:", "push:")
        routes = self.guarded_routes(["CI Gate / ci-gate (pull_request)"])
        routes[("GET", "/repos/owner/repo/contents/.gitea/workflows/ci.yml?ref=main")] = [(200, {"content": b64(push_only)})]
        api = FakeApi(routes)
        with self.assertRaises(gf.FlowError) as cm:
            self.run_pr(api)
        self.assertIn("発行しません", str(cm.exception))
        self.assertEqual(api.writes(), [])

    def test_matching_or_glob_required_check_is_trusted(self):
        set_applied(None)
        for ctx in ("CI Gate / ci-gate (pull_request)", "* / ci-gate (pull_request)"):
            api = FakeApi(self.guarded_routes([ctx]))
            rc, out, _ = self.run_pr(api)
            self.assertEqual(rc, 0)
            self.assertIsNone(self.protection_patch(api), ctx)
            self.assertNotIn("明示設定", out)

    def test_unknowable_workflow_names_keep_existing_protection(self):
        set_applied(["Custom / matrix (3.12) (pull_request)"])
        matrix = "name: M\non: pull_request\njobs:\n  t:\n    strategy:\n      matrix:\n        py: ['3.12']\n"
        routes = self.guarded_routes(["Custom / matrix (3.12) (pull_request)"])
        routes[("GET", "/repos/owner/repo/contents/.gitea/workflows/ci.yml?ref=main")] = [(200, {"content": b64(matrix)})]
        api = FakeApi(routes)
        rc, _out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertIsNone(self.protection_patch(api))

    def test_state_roundtrip_and_unwritable_state_is_not_fatal(self):
        set_applied(["a", "b"])
        self.assertEqual(gf.load_applied(TARGET, "main"), ["a", "b"])
        self.assertEqual(gf.load_applied(TARGET, "other"), [])
        blocker = Path(_STATE_DIR.name, "file")
        blocker.write_text("x")
        env = {"GITEA_FLOW_STATE": str(blocker / "nested")}
        gf.save_applied(TARGET, "main", ["x"], env)  # 親がファイルで書けない: 例外にしない
        self.assertEqual(gf.load_applied(TARGET, "main", env), [])

    def test_state_is_per_repo_so_interleaved_writers_do_not_lose_records(self):
        other = gf.Target("http://gitea.test", "owner", "other", "origin", None)
        set_applied(None)
        gf.save_applied(TARGET, "main", ["A"])
        gf.save_applied(other, "main", ["B"])  # 別 repo の保存が、先の記録を消さない
        gf.save_applied(TARGET, "main", ["A", "A2"])
        self.assertEqual(gf.load_applied(TARGET, "main"), ["A", "A2"])
        self.assertEqual(gf.load_applied(other, "main"), ["B"])
        self.assertEqual([f for f in STATE_DIR.glob("*.tmp")], [])  # 一時ファイルが残らない

    def test_explicit_protect_removes_the_name_from_the_auto_record(self):
        explicit = "CI Gate / ci-gate (pull_request)"
        set_applied([explicit, "Old / gone (pull_request)"])
        quiet(gf.cmd_protect, FakeApi(ProtectTests.routes(None)), TARGET, protect_args(check=[explicit]))
        self.assertEqual(gf.load_applied(TARGET, "main"), ["Old / gone (pull_request)"])

    def test_missing_workflows_make_auto_names_unsatisfiable_but_keep_external_ones(self):
        set_applied(["CI Gate / ci-gate (pull_request)"])
        gone = {("GET", "/repos/owner/repo/contents/.gitea/workflows?ref=main"): [(404, {})],
                ("GET", "/repos/owner/repo/contents/.github/workflows?ref=main"): [(404, {})]}
        routes = self.guarded_routes(["CI Gate / ci-gate (pull_request)"], workflow=False)
        routes.update(gone)
        api = FakeApi(routes)
        with self.assertRaises(gf.FlowError):
            self.run_pr(api)
        self.assertEqual(api.writes(), [])
        # 外部 CI だけの repo（記録なし）は、workflow が無くても警告なしで着地できる
        set_applied(None)
        routes = self.guarded_routes(["external/ci"], workflow=False)
        routes.update(gone)
        api = FakeApi(routes)
        rc, out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertNotIn("明示設定", out)

    def test_workflow_listing_failure_keeps_the_existing_protection(self):
        set_applied(["Old / gone (pull_request)"])
        routes = self.guarded_routes(["Old / gone (pull_request)"], workflow=False)
        routes[("GET", "/repos/owner/repo/contents/.gitea/workflows?ref=main")] = [(500, {"message": "boom"})]
        api = FakeApi(routes)
        rc, _out, _ = self.run_pr(api)
        self.assertEqual(rc, 0)
        self.assertIsNone(self.protection_patch(api))

    def test_protection_without_required_checks_is_not_a_gate(self):
        self.assertFalse(gf.gate_ok({"enable_status_check": True, "status_check_contexts": []}))
        self.assertFalse(gf.gate_ok({"enable_status_check": False, "status_check_contexts": ["x"]}))
        self.assertFalse(gf.gate_ok(None))

    def test_missing_gate_and_no_workflow_stops_before_any_write(self):
        routes = self.pr_routes((404, {}))
        routes[("GET", "/repos/owner/repo/contents/.gitea/workflows?ref=main")] = [(404, {})]
        routes[("GET", "/repos/owner/repo/contents/.github/workflows?ref=main")] = [(404, {})]
        api = FakeApi(routes)
        with self.assertRaises(gf.FlowError):
            self.run_pr(api)
        self.assertEqual(api.writes(), [])

    def test_failed_reservation_is_an_error_not_success(self):
        guard = {"enable_status_check": True, "status_check_contexts": ["CI / x (pull_request)"]}
        api = FakeApi(self.pr_routes((200, guard), merge_status=405, merge_body={"message": "nope"}))
        with self.assertRaises(gf.FlowError) as cm:
            self.run_pr(api, wait=30)
        self.assertIn("予約できません", str(cm.exception))

    def test_no_automerge_skips_gate_and_reservation(self):
        api = FakeApi(self.pr_routes((404, {})))
        rc, out, _ = self.run_pr(api, no_automerge=True)
        self.assertEqual(rc, 0)
        self.assertIn("予約しません", out)
        self.assertEqual([c[1] for c in api.writes()], ["/repos/owner/repo/pulls"])

    def test_head_equal_base_is_rejected(self):
        api = FakeApi({("GET", "/repos/owner/repo"): [(200, repo_info())]})
        ns = argparse.Namespace(base=None, head="main", no_push=True, title=None, body=None,
                                no_automerge=False, wait=0, interval=1)
        with self.assertRaises(gf.FlowError):
            quiet(gf.cmd_pr, api, TARGET, ns)


class CreateTests(unittest.TestCase):
    URL = "http://gitea.test/me/svc.git"

    def ns(self, **over):
        base = dict(owner=None, branch="main", public=False, no_push=False)
        base.update(over)
        return argparse.Namespace(**base)

    def make_git(self, *, remote=None, branch="main", inside=True):
        self.calls = []
        def git(args, cwd=None, env=None):
            self.calls.append(args)
            if args[:2] == ["rev-parse", "--is-inside-work-tree"]:
                return subprocess.CompletedProcess(args, 0 if inside else 128, "true\n" if inside else "", "")
            if args[:2] == ["rev-parse", "--abbrev-ref"]:
                return subprocess.CompletedProcess(args, 0, branch + "\n", "")
            if args[:2] == ["remote", "get-url"]:
                return (subprocess.CompletedProcess(args, 0, remote + "\n", "") if remote
                        else subprocess.CompletedProcess(args, 2, "", "no such remote"))
            return subprocess.CompletedProcess(args, 0, "", "")
        return git

    def api(self, create=(201, {}), login="me"):
        return FakeApi({("GET", "/user"): [(200, {"login": login})],
                        ("POST", "/user/repos"): [create],
                        ("POST", "/orgs/team/repos"): [create]})

    def target(self, owner=""):
        return gf.Target("http://gitea.test", owner, "svc", "origin", None)

    def test_creates_private_repo_adds_remote_and_pushes(self):
        api, git = self.api(), self.make_git()
        rc, out, _ = quiet(gf.cmd_create, api, self.target(), self.ns(), git)
        self.assertEqual(rc, 0)
        body = next(c for c in api.calls if c[0] == "POST")[2]
        self.assertEqual((body["name"], body["private"], body["default_branch"]), ("svc", True, "main"))
        self.assertIn(["remote", "add", "origin", "http://gitea.test/me/svc.git"], self.calls)
        self.assertTrue(any(c[0] == "push" and "refs/heads/main:refs/heads/main" in c for c in self.calls))
        self.assertNotIn(TOKEN, out)

    def test_org_owner_uses_org_endpoint(self):
        api, git = self.api(), self.make_git()
        quiet(gf.cmd_create, api, self.target("team"), self.ns(), git)
        self.assertTrue(any(c[0] == "POST" and c[1] == "/orgs/team/repos" for c in api.calls))

    def test_existing_repo_is_idempotent_and_matching_remote_is_kept(self):
        api, git = self.api(create=(409, {"message": "exists"})), self.make_git(remote=self.URL)
        rc, out, _ = quiet(gf.cmd_create, api, self.target(), self.ns(), git)
        self.assertEqual(rc, 0)
        self.assertIn("既に存在", out)
        self.assertFalse(any(c[:2] == ["remote", "add"] for c in self.calls))

    def test_missing_write_user_scope_gives_reissue_hint(self):
        api = self.api(create=(403, {"message": "token does not have at least one of required scope(s), required=[write:user]"}))
        with self.assertRaises(gf.FlowError) as cm:
            quiet(gf.cmd_create, api, self.target(), self.ns(), self.make_git())
        self.assertIn("nas:gitea-token", str(cm.exception))

    def test_mismatched_remote_is_not_overwritten(self):
        git = self.make_git(remote="http://other.test/x/y.git")
        with self.assertRaises(gf.FlowError):
            quiet(gf.cmd_create, self.api(), self.target(), self.ns(), git)
        self.assertFalse(any(c[0] == "push" for c in self.calls))

    def test_wrong_branch_is_rejected_before_push(self):
        git = self.make_git(branch="ai/x")
        with self.assertRaises(gf.FlowError):
            quiet(gf.cmd_create, self.api(), self.target(), self.ns(), git)
        self.assertFalse(any(c[0] == "push" for c in self.calls))

    def test_not_a_git_repo_or_no_push_skips_push(self):
        for ns, git in ((self.ns(), self.make_git(inside=False)), (self.ns(no_push=True), self.make_git())):
            rc, out, _ = quiet(gf.cmd_create, self.api(), self.target(), ns, git)
            self.assertEqual(rc, 0)
            self.assertFalse(any(c[0] == "push" for c in self.calls))
            self.assertIn("clone URL", out)

    def test_resolve_create_target(self):
        def git(args, cwd=None, env=None):
            return subprocess.CompletedProcess(args, 0, "http://u:p@nas:4000/o/r.git\n", "")
        ns = argparse.Namespace(url=None, owner=None, name=None, remote="origin", cwd="/tmp/my-svc")
        t = gf.resolve_create_target(ns, env={}, git=git)
        self.assertEqual((t.base_url, t.repo), ("http://nas:4000", "my-svc"))
        self.assertNotIn("p@", t.base_url)
        ns.url = "http://explicit:1/"
        self.assertEqual(gf.resolve_create_target(ns, env={}, git=git).base_url, "http://explicit:1")
        ns.name = "bad name"
        with self.assertRaises(gf.FlowError):
            gf.resolve_create_target(ns, env={}, git=git)


if __name__ == "__main__":
    unittest.main()
