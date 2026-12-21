"""bundle マージ（`pr --base bundle/<id>` と `bundle land`）の単体テスト。ネットワークは偽物、git は一時 repo。

    python3 -m unittest discover -s test -p 'test_gitea_flow_bundle.py'
"""
from __future__ import annotations

import argparse
import functools
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"))
sys.path.insert(0, str(ROOT / "test"))
import flow_bundle as fbd  # noqa: E402
import flow_client as fcl  # noqa: E402
import flow_common as fco  # noqa: E402
import gitea_flow as gf  # noqa: E402
from test_gitea_flow_land import (  # noqa: E402
    CI_FILE,
    SHA,
    Clock,
    FakeApi,
    FakeGh,
    make_repo,
    quiet,
    runs_payload,
)

_STATE_DIR = tempfile.TemporaryDirectory()


def setUpModule():
    global _ENV
    _ENV = mock.patch.dict(os.environ, {"GITEA_FLOW_STATE": str(Path(_STATE_DIR.name) / "state")})
    _ENV.start()


def tearDownModule():
    _ENV.stop()
    _STATE_DIR.cleanup()


def list_routes(state, items, base="bundle/x", slug="owner/repo"):
    """prs_into の 1 ページ目に items、2 ページ目に空を返す台本（空ページで止まる）。"""
    q = base.replace("/", "%2F")
    return {("GET", f"/repos/{slug}/pulls?state={state}&base={q}&page={page}&limit=50&per_page=50"): [(200, data)]
            for page, data in ((1, list(items)), (2, []))}


def merged_pr(number, title, body="", base="bundle/x"):
    return {"number": number, "title": title, "body": body, "merged": True, "merged_at": "2026-12-21T00:00:00Z", "base": {"ref": base}}


class PureTests(unittest.TestCase):
    def test_bundle_ref_accepts_a_bare_id_or_the_full_ref(self):
        self.assertEqual(fbd.bundle_ref("x"), "bundle/x")
        self.assertEqual(fbd.bundle_ref("bundle/20261221-1"), "bundle/20261221-1")
        self.assertEqual(fbd.bundle_ref("a.b_c-d"), "bundle/a.b_c-d")

    def test_bundle_ref_rejects_names_that_could_point_elsewhere(self):
        for bad in ("", "bundle/", "a/b", "../x", "x/../y", "-x", ".x", "x.", "a..b", "a b", "a" * 65, "bundle/bundle/x"):
            with self.assertRaises(fco.FlowError, msg=bad):
                fbd.bundle_ref(bad)

    def test_closing_issues_collects_each_keyword_once_in_order(self):
        texts = ["feat: x\nCloses #4", "Fixes: #12 and resolved #3", "closes #4 again", "see owner/repo#9 and Closes other/repo#8"]
        self.assertEqual(fbd.closing_issues(texts), [3, 4, 12])
        self.assertEqual(fbd.closing_issues(["Closes#4", "close the issue #5", ""]), [])

    def test_land_text_for_a_single_pr_keeps_its_title(self):
        title, body = fbd.build_land_text("bundle/x", [merged_pr(5, "feat: shout を追加する", "Closes #4")])
        self.assertEqual(title, "feat: shout を追加する")
        self.assertIn("- #5 feat: shout を追加する", body)
        self.assertTrue(body.rstrip().endswith("Closes #4"))

    def test_land_text_lists_prs_in_number_order_and_aggregates_closes(self):
        prs = [merged_pr(6, "docs: README を追加する", "Closes #3"), merged_pr(5, "feat: shout を追加する", "Closes #4"),
               merged_pr(7, "chore: 整える", "")]
        title, body = fbd.build_land_text("bundle/x", prs)
        self.assertEqual(title, "feat: shout を追加する ほか 2 件（bundle/x）")
        self.assertLess(body.index("#5 "), body.index("#6 "))
        self.assertLess(body.index("#6 "), body.index("#7 "))
        self.assertIn("Closes #3\nCloses #4", body)  # 昇順
        self.assertIn("3 件をまとめて", body)

    def test_land_text_without_issues_has_no_closes_line(self):
        _, body = fbd.build_land_text("bundle/x", [merged_pr(5, "a"), merged_pr(6, "b")])
        self.assertNotIn("Closes", body)


class ClientTests(unittest.TestCase):
    def test_gitea_ensure_branch_creates_from_the_source_tip(self):
        api = FakeApi({("POST", "/repos/o/r/branches"): [(201, {})]})
        self.assertTrue(fcl.ForgeClient("gitea", api, "o", "r").ensure_branch("bundle/x", "main"))
        self.assertEqual(api.writes()[0][2], {"new_branch_name": "bundle/x", "old_branch_name": "main"})

    def test_gitea_ensure_branch_reuses_an_existing_one(self):
        api = FakeApi({("POST", "/repos/o/r/branches"): [(409, {"message": "exists"})]})
        self.assertFalse(fcl.ForgeClient("gitea", api, "o", "r").ensure_branch("bundle/x", "main"))

    def test_gitea_ensure_branch_fails_loudly_otherwise(self):
        api = FakeApi({("POST", "/repos/o/r/branches"): [(404, {"message": "no such branch"})]})
        with self.assertRaises(fco.FlowError):
            fcl.ForgeClient("gitea", api, "o", "r").ensure_branch("bundle/x", "main")

    def test_github_ensure_branch_creates_a_ref_at_the_source_sha(self):
        api = FakeGh({("GET", "/repos/o/r/git/ref/heads/main"): [(200, {"object": {"sha": SHA}})],
                      ("POST", "/repos/o/r/git/refs"): [(201, {})]})
        self.assertTrue(fcl.ForgeClient("github", api, "o", "r").ensure_branch("bundle/x", "main"))
        self.assertEqual(api.writes()[0][2], {"ref": "refs/heads/bundle/x", "sha": SHA})

    def test_github_ensure_branch_reuses_an_existing_ref(self):
        api = FakeGh({("GET", "/repos/o/r/git/ref/heads/main"): [(200, {"object": {"sha": SHA}})],
                      ("POST", "/repos/o/r/git/refs"): [(422, {"message": "Reference already exists"})]})
        self.assertFalse(fcl.ForgeClient("github", api, "o", "r").ensure_branch("bundle/x", "main"))

    def test_github_ensure_branch_stops_when_the_source_is_missing(self):
        api = FakeGh({("GET", "/repos/o/r/git/ref/heads/main"): [(404, {"message": "Not Found"})]})
        with self.assertRaises(fco.FlowError):
            fcl.ForgeClient("github", api, "o", "r").ensure_branch("bundle/x", "main")
        self.assertEqual(api.writes(), [])

    def test_prs_into_keeps_only_merged_prs_of_that_base(self):
        listing = [merged_pr(5, "a"), merged_pr(4, "other base", base="main"),
                   {"number": 3, "title": "closed unmerged", "merged": False, "merged_at": None, "base": {"ref": "bundle/x"}}]
        api = FakeApi(list_routes("closed", listing, slug="o/r"))
        found, truncated = fcl.ForgeClient("gitea", api, "o", "r").prs_into("bundle/x", "merged")
        self.assertEqual([p["number"] for p in found], [5])
        self.assertFalse(truncated)

    def test_prs_into_open_does_not_need_merged(self):
        open_pr = {"number": 8, "title": "wip", "merged": False, "base": {"ref": "bundle/x"}}
        api = FakeApi(list_routes("open", [open_pr], slug="o/r"))
        found, _ = fcl.ForgeClient("gitea", api, "o", "r").prs_into("bundle/x", "open")
        self.assertEqual([p["number"] for p in found], [8])

    def test_prs_into_does_not_stop_at_a_short_first_page(self):
        # サーバが per_page より少なく返しても、空ページまで読む
        routes = {("GET", "/repos/o/r/pulls?state=closed&base=bundle%2Fx&page=1&limit=50&per_page=50"): [(200, [merged_pr(5, "a")])],
                  ("GET", "/repos/o/r/pulls?state=closed&base=bundle%2Fx&page=2&limit=50&per_page=50"): [(200, [merged_pr(4, "b")])],
                  ("GET", "/repos/o/r/pulls?state=closed&base=bundle%2Fx&page=3&limit=50&per_page=50"): [(200, [])]}
        found, truncated = fcl.ForgeClient("gitea", FakeApi(routes), "o", "r").prs_into("bundle/x", "merged")
        self.assertEqual([p["number"] for p in found], [5, 4])
        self.assertFalse(truncated)

    def test_delete_branch_per_forge(self):
        gitea = FakeApi({("DELETE", "/repos/o/r/branches/bundle/x"): [(204, {})]})
        self.assertTrue(fcl.ForgeClient("gitea", gitea, "o", "r").delete_branch("bundle/x"))
        github = FakeGh({("DELETE", "/repos/o/r/git/refs/heads/bundle/x"): [(204, {})]})
        self.assertTrue(fcl.ForgeClient("github", github, "o", "r").delete_branch("bundle/x"))
        denied = FakeApi({("DELETE", "/repos/o/r/branches/bundle/x"): [(403, {"message": "no"})]})
        self.assertFalse(fcl.ForgeClient("gitea", denied, "o", "r").delete_branch("bundle/x"))

    def test_update_pr_patches_the_title_and_body(self):
        api = FakeApi({("PATCH", "/repos/o/r/pulls/7"): [(201, {})]})
        fcl.ForgeClient("gitea", api, "o", "r").update_pr(7, "t", "b")
        self.assertEqual(api.writes()[0], ("PATCH", "/repos/o/r/pulls/7", {"title": "t", "body": "b"}))
        denied = FakeApi({("PATCH", "/repos/o/r/pulls/7"): [(403, {"message": "no"})]})
        with self.assertRaises(fco.FlowError):
            fcl.ForgeClient("gitea", denied, "o", "r").update_pr(7, "t", "b")

    def test_prs_into_pages_and_reports_when_it_hit_the_limit(self):
        full = [merged_pr(i, f"t{i}", base="main") for i in range(50)]
        routes = {("GET", f"/repos/o/r/pulls?state=closed&base=bundle%2Fx&page={p}&limit=50&per_page=50"): [(200, full)] for p in (1, 2)}
        found, truncated = fcl.ForgeClient("gitea", FakeApi(routes), "o", "r").prs_into("bundle/x", "merged", pages=2)
        self.assertEqual(found, [])
        self.assertTrue(truncated)

    def test_prs_into_raises_on_http_errors(self):
        api = FakeApi({("GET", "/repos/o/r/pulls?state=closed&base=bundle%2Fx&page=1&limit=50&per_page=50"): [(500, {"message": "boom"})]})
        with self.assertRaises(fco.FlowError):
            fcl.ForgeClient("gitea", api, "o", "r").prs_into("bundle/x", "merged")


class BundleFlowTests(unittest.TestCase):
    """cmd_pr（子 → bundle）と cmd_bundle_land（bundle → 既定の枝）。"""

    def setUp(self):
        self.dirs: list[Path] = []
        self.clock = Clock()
        self._land = gf.land_client
        gf.land_client = functools.partial(self._land, sleep=self.clock.sleep, clock=self.clock.now)
        self._hcm = gf.head_commit_message
        gf.head_commit_message = lambda cwd, git=gf.run_git: ("subject", "")

    def tearDown(self):
        gf.land_client = self._land
        gf.head_commit_message = self._hcm
        for d in self.dirs:
            shutil.rmtree(d, ignore_errors=True)

    def repo(self, files):
        root = make_repo(files)
        self.dirs.append(root)
        return root

    def target(self, root, kind="gitea"):
        return gf.Target("https://github.com" if kind == "github" else "http://gitea.test", "owner", "repo", "origin", str(root))

    def child_ns(self, **over):
        ns = argparse.Namespace(base="bundle/x", head="ai/x", no_push=True, title="t", body="b", no_automerge=False, wait=0,
                                interval=1.0, mode="auto", fix=False, runs_on="ubuntu-latest", grace=30.0, forge_kind="gitea")
        for k, v in over.items():
            setattr(ns, k, v)
        return ns

    def land_ns(self, **over):
        ns = argparse.Namespace(id="x", title=None, body=None, dry_run=False, grace=30.0, wait=0, interval=1.0, forge_kind="gitea")
        for k, v in over.items():
            setattr(ns, k, v)
        return ns

    def info(self, admin=True):
        return {"default_branch": "main", "permissions": {"admin": admin}, "allow_squash_merge": True}

    def child_routes(self, *, runs=None, branch=(201, {}), landed=()):
        runs = runs or [(200, runs_payload((1, "completed", "success")))]
        return {
            **list_routes("closed", landed),
            ("GET", "/repos/owner/repo"): [(200, self.info())],
            ("POST", "/repos/owner/repo/branches"): [branch],
            ("DELETE", "/repos/owner/repo/branches/bundle/x"): [(204, None)],
            ("POST", "/repos/owner/repo/pulls"): [(201, {"number": 7})],
            ("GET", "/repos/owner/repo/pulls/7"): [(200, {"number": 7, "state": "open", "merged": False, "head": {"sha": SHA}})],
            ("GET", f"/repos/owner/repo/actions/runs?head_sha={SHA}&limit=100&per_page=100"): runs,
            ("POST", "/repos/owner/repo/pulls/7/merge"): [(200, None)],
        }

    def land_routes(self, prs, *, open_prs=(), runs=None, admin=False):
        runs = runs or [(200, runs_payload((1, "completed", "success")))]
        return {
            **list_routes("closed", prs),
            **list_routes("open", open_prs),
            ("GET", "/repos/owner/repo"): [(200, self.info(admin=admin))],
            ("POST", "/repos/owner/repo/pulls"): [(201, {"number": 7})],
            ("GET", "/repos/owner/repo/pulls/7"): [(200, {"number": 7, "state": "open", "merged": False, "head": {"sha": SHA}})],
            ("GET", f"/repos/owner/repo/actions/runs?head_sha={SHA}&limit=100&per_page=100"): runs,
            ("POST", "/repos/owner/repo/pulls/7/merge"): [(200, None)],
        }

    def merges(self, api):
        return [c for c in api.calls if c[0] in ("POST", "PUT") and c[1].endswith("/pulls/7/merge")]

    # --- 子の PR（--base bundle/<id>） ---
    def test_a_child_pr_creates_the_bundle_and_lands_by_client_without_touching_protection(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.child_routes())
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.child_ns())
        self.assertEqual(rc, 0, out)
        self.assertIn("bundle 'bundle/x' を 'main' の先端から作成", out)
        branch = next(c for c in api.calls if c[1].endswith("/branches"))
        self.assertEqual(branch[2], {"new_branch_name": "bundle/x", "old_branch_name": "main"})
        pr_create = next(c for c in api.calls if c[0] == "POST" and c[1].endswith("/pulls"))
        self.assertEqual(pr_create[2]["base"], "bundle/x")
        self.assertEqual(self.merges(api)[0][2]["head_commit_id"], SHA)
        self.assertEqual([c for c in api.calls if "branch_protections" in c[1] or "/contents/" in c[1]], [])  # 保護も予約も使わない

    def test_a_child_pr_reuses_an_existing_bundle(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.child_routes(branch=(409, {"message": "exists"})))
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.child_ns())
        self.assertEqual(rc, 0, out)
        self.assertNotIn("作成しました", out)
        self.assertEqual([c for c in api.calls if "state=closed" in c[1]], [])  # 既存の bundle では、毎回の走査をしない

    def test_a_child_pr_refuses_a_bundle_name_that_already_landed(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.child_routes(landed=[merged_pr(5, "old work", "Closes #1")]))
        with self.assertRaises(fco.FlowError) as ctx:
            quiet(gf.cmd_pr, api, self.target(root), self.child_ns())
        self.assertIn("別の名前", str(ctx.exception))
        self.assertEqual([c for c in api.writes() if c[1].endswith("/pulls")], [])  # PR は作らない
        # いま作った空の枝を消す（残すと、次の実行で既存の bundle と見なされて、この確認が素通りする）
        self.assertIn(("DELETE", "/repos/owner/repo/branches/bundle/x"), [c[:2] for c in api.writes()])

    def test_a_child_pr_with_a_red_ci_does_not_merge(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.child_routes(runs=[(200, runs_payload((1, "completed", "failure")))]))
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.child_ns())
        self.assertEqual(rc, gf.EXIT_CI_FAILED, out)
        self.assertEqual(self.merges(api), [])

    def test_server_mode_is_refused_for_a_bundle_before_any_write(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.child_routes())
        with self.assertRaises(fco.FlowError):
            quiet(gf.cmd_pr, api, self.target(root), self.child_ns(mode="server"))
        self.assertEqual(api.writes(), [])

    def test_an_invalid_bundle_name_is_refused_before_any_write(self):
        root = self.repo(CI_FILE)
        api = FakeApi(self.child_routes())
        with self.assertRaises(fco.FlowError):
            quiet(gf.cmd_pr, api, self.target(root), self.child_ns(base="bundle/../main"))
        self.assertEqual(api.writes(), [])

    def test_a_branch_that_merely_looks_similar_is_not_a_bundle(self):
        # `bundles/x` や `release` は従来どおり（bundle の枝は作らない）
        root = self.repo(CI_FILE)
        routes = self.child_routes()
        routes[("GET", "/repos/owner/repo/branch_protections/release")] = [(404, {})]
        api = FakeApi(routes)
        quiet(gf.cmd_pr, api, self.target(root), self.child_ns(base="bundles/x", mode="client"))
        self.assertEqual([c for c in api.calls if c[1].endswith("/branches")], [])

    def test_github_child_pr_creates_the_ref_and_merges_the_checked_head(self):
        root = self.repo(CI_FILE)
        routes = {
            **list_routes("closed", []),
            ("GET", "/repos/owner/repo"): [(200, {"default_branch": "main"})],
            ("GET", "/repos/owner/repo/git/ref/heads/main"): [(200, {"object": {"sha": SHA}})],
            ("POST", "/repos/owner/repo/git/refs"): [(201, {})],
            ("POST", "/repos/owner/repo/pulls"): [(201, {"number": 7})],
            ("GET", "/repos/owner/repo/pulls/7"): [(200, {"number": 7, "state": "open", "merged": False, "head": {"sha": SHA}})],
            ("GET", f"/repos/owner/repo/actions/runs?head_sha={SHA}&limit=100&per_page=100"):
                [(200, runs_payload((1, "completed", "success")))],
            ("PUT", "/repos/owner/repo/pulls/7/merge"): [(200, {})],
            ("DELETE", "/repos/owner/repo/git/refs/heads/ai/x"): [(204, None)],
        }
        api = FakeGh(routes)
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root, "github"), self.child_ns(forge_kind="github"))
        self.assertEqual(rc, 0, out)
        ref_call = next(c for c in api.calls if c[1].endswith("/git/refs"))
        self.assertEqual(ref_call[2], {"ref": "refs/heads/bundle/x", "sha": SHA})
        self.assertEqual(self.merges(api)[0][2], {"merge_method": "squash", "sha": SHA})

    # --- bundle → 既定の枝（bundle land） ---
    def test_land_aggregates_closes_and_merges_the_checked_head_even_without_a_local_ci(self):
        root = self.repo({"README.md": "no ci here\n"})  # 手元の作業ツリーに CI が無くても、bundle の CI はサーバの run で判定する
        prs = [merged_pr(6, "docs: README を追加する", "Closes #3"), merged_pr(5, "feat: shout を追加する", "Closes #4")]
        api = FakeApi(self.land_routes(prs))
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns())
        self.assertEqual(rc, 0, out)
        self.assertIn("取り込み済み 2 件（#5、#6）", out)
        create = next(c for c in api.calls if c[0] == "POST" and c[1].endswith("/pulls"))[2]
        self.assertEqual((create["head"], create["base"]), ("bundle/x", "main"))
        self.assertIn("Closes #3\nCloses #4", create["body"])
        self.assertEqual(create["title"], "feat: shout を追加する ほか 1 件（bundle/x）")
        self.assertEqual(self.merges(api)[0][2]["head_commit_id"], SHA)
        self.assertEqual([c for c in api.writes() if c[1].endswith("/branches")], [])  # land は枝を作らない

    def test_land_always_waits_for_every_run_even_when_the_protection_does_not_require_them(self):
        # 保護の必須チェックが軽い CI だけでも、重い CI（必須でない）が赤ならマージしない
        root = self.repo({"README.md": "x\n"})
        routes = self.land_routes([merged_pr(5, "a")], admin=True,
                                  runs=[(200, runs_payload((1, "completed", "success"), (2, "completed", "failure")))])
        routes[("GET", "/repos/owner/repo/branch_protections/main")] = [(200, {"enable_status_check": True,
                                                                              "status_check_contexts": ["CI / ci (pull_request)"]})]
        api = FakeApi(routes)
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns())
        self.assertEqual(rc, gf.EXIT_CI_FAILED, out)
        self.assertEqual(self.merges(api), [])
        self.assertEqual([c for c in api.calls if "branch_protections" in c[1]], [])  # 保護にも自動マージ予約にも頼らない

    def test_land_merges_only_after_the_slow_run_also_succeeds(self):
        root = self.repo({"README.md": "x\n"})
        slow = [(200, runs_payload((1, "completed", "success"), (2, "in_progress", None))),
                (200, runs_payload((1, "completed", "success"), (2, "completed", "success")))]
        api = FakeApi(self.land_routes([merged_pr(5, "a")], admin=True, runs=slow))
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns())
        self.assertEqual(rc, 0, out)
        merge = self.merges(api)
        self.assertEqual(len(merge), 1)
        self.assertNotIn("merge_when_checks_succeed", merge[0][2])
        polls = [i for i, c in enumerate(api.calls) if "actions/runs" in c[1]]
        self.assertGreaterEqual(len(polls), 2)
        self.assertLess(polls[1], api.calls.index(merge[0]))  # 2 回目の確認（遅い run の成功）のあとにマージ

    def test_land_waits_longer_than_usual_for_the_run_list_to_settle(self):
        # 重い CI の run が登録される前に「全 run 完了」と見誤らないよう、緑の確定までの待ちを通常（3 秒）より長くする
        root = self.repo({"README.md": "x\n"})
        api = FakeApi(self.land_routes([merged_pr(5, "a")]))
        with mock.patch.object(gf, "wait_for_runs", wraps=gf.wait_for_runs) as spy:
            rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns())
        self.assertEqual(rc, 0, out)
        self.assertEqual(spy.call_args.kwargs["settle"], fbd.BUNDLE_SETTLE_SEC)
        self.assertGreater(fbd.BUNDLE_SETTLE_SEC, 3.0)

    def test_a_child_pr_warns_when_the_scan_for_landed_prs_was_cut(self):
        root = self.repo(CI_FILE)
        url = "/repos/owner/repo/pulls?state=closed&base=bundle%2Fx&page={}&limit=50&per_page=50"
        cut = {("GET", url.format(n)): [(200, [merged_pr(90 - n, "other", base="main")])] for n in range(1, 11)}  # 空ページに届かない
        api = FakeApi({**self.child_routes(), **cut})
        rc, out, _ = quiet(gf.cmd_pr, api, self.target(root), self.child_ns())
        self.assertEqual(rc, 0, out)
        self.assertIn("確認できていません", out)  # 止めずに警告だけ

    def test_land_refreshes_the_body_of_a_reused_pr(self):
        root = self.repo({"README.md": "x\n"})
        routes = self.land_routes([merged_pr(5, "a", "Closes #4"), merged_pr(6, "b", "Closes #3")])
        existing = {"number": 7, "state": "open", "merged": False, "head": {"sha": SHA}}
        routes[("POST", "/repos/owner/repo/pulls")] = [(409, {"message": "exists"})]
        routes[("GET", "/repos/owner/repo/pulls/main/bundle%2Fx")] = [(200, existing)]
        routes[("PATCH", "/repos/owner/repo/pulls/7")] = [(201, {})]
        api = FakeApi(routes)
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns())
        self.assertEqual(rc, 0, out)
        patch = next(c for c in api.calls if c[0] == "PATCH")
        self.assertIn("Closes #3\nCloses #4", patch[2]["body"])  # あとから足した PR の Closes も入る
        self.assertIn("既存の PR を再利用", out)

    def test_land_with_a_red_ci_does_not_merge(self):
        root = self.repo({"README.md": "x\n"})
        api = FakeApi(self.land_routes([merged_pr(5, "a")], runs=[(200, runs_payload((1, "completed", "failure")))]))
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns())
        self.assertEqual(rc, gf.EXIT_CI_FAILED, out)
        self.assertEqual(self.merges(api), [])

    def test_land_dry_run_prints_the_plan_and_writes_nothing(self):
        root = self.repo({"README.md": "x\n"})
        api = FakeApi(self.land_routes([merged_pr(5, "feat: a", "Closes #4")]))
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns(dry_run=True))
        self.assertEqual(rc, 0, out)
        self.assertIn("dry-run", out)
        self.assertIn("Closes #4", out)
        self.assertEqual(api.writes(), [])

    def test_land_refuses_an_empty_bundle_before_any_write(self):
        root = self.repo({"README.md": "x\n"})
        api = FakeApi(self.land_routes([]))
        with self.assertRaises(fco.FlowError):
            quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns())
        self.assertEqual(api.writes(), [])

    def test_land_warns_about_prs_still_open_against_the_bundle(self):
        root = self.repo({"README.md": "x\n"})
        waiting = {"number": 9, "title": "wip", "merged": False, "base": {"ref": "bundle/x"}}
        api = FakeApi(self.land_routes([merged_pr(5, "a")], open_prs=[waiting]))
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns(dry_run=True))
        self.assertEqual(rc, 0, out)
        self.assertIn("open な PR が 1 件", out)
        self.assertIn("#9", out)

    def test_land_rejects_an_invalid_id_before_any_request(self):
        root = self.repo({"README.md": "x\n"})
        api = FakeApi(self.land_routes([merged_pr(5, "a")]))
        with self.assertRaises(fco.FlowError):
            quiet(gf.cmd_bundle_land, api, self.target(root), self.land_ns(id="../main"))
        self.assertEqual(api.writes(), [])

    def test_github_land_merges_and_deletes_the_bundle_ref(self):
        root = self.repo({"README.md": "x\n"})
        routes = {
            **list_routes("closed", [merged_pr(5, "feat: a", "Fixes #2")]),
            **list_routes("open", []),
            ("GET", "/repos/owner/repo/pulls?head=owner%3Abundle%2Fx&state=open&per_page=30"): [(200, [])],
            ("GET", "/repos/owner/repo"): [(200, {"default_branch": "main"})],
            ("POST", "/repos/owner/repo/pulls"): [(201, {"number": 7})],
            ("GET", "/repos/owner/repo/pulls/7"): [(200, {"number": 7, "state": "open", "merged": False, "head": {"sha": SHA}})],
            ("GET", f"/repos/owner/repo/actions/runs?head_sha={SHA}&limit=100&per_page=100"):
                [(200, runs_payload((1, "completed", "success")))],
            ("PUT", "/repos/owner/repo/pulls/7/merge"): [(200, {})],
            ("DELETE", "/repos/owner/repo/git/refs/heads/bundle/x"): [(204, None)],
        }
        api = FakeGh(routes)
        rc, out, _ = quiet(gf.cmd_bundle_land, api, self.target(root, "github"), self.land_ns(forge_kind="github"))
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.merges(api)[0][2], {"merge_method": "squash", "sha": SHA})
        self.assertIn(("DELETE", "/repos/owner/repo/git/refs/heads/bundle/x", None), api.calls)


class ParserTests(unittest.TestCase):
    def test_bundle_land_is_wired_into_the_cli(self):
        ns = gf.build_parser().parse_args(["bundle", "land", "x", "--dry-run", "--wait", "900"])
        self.assertIs(ns.func, gf.cmd_bundle_land)
        self.assertEqual((ns.id, ns.dry_run, ns.wait), ("x", True, 900.0))
        with self.assertRaises(SystemExit):  # bundle の着地は常に client。方式は選ばせない
            gf.build_parser().parse_args(["bundle", "land", "x", "--mode", "server"])


if __name__ == "__main__":
    unittest.main()
