"""PR ライフサイクルの有界全探索（T2 × F2）と、壊した版を検出することの確認。

保証済み範囲は、列挙した forge 応答の同値類と SHA の比較、実 wait / land / cleanup への接続。
任意 JSON、ネットワーク、同時 push やローカル ref 更新との競合はこのモデルの範囲外。
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "home" / "dot_agents" / "skills"
sys.path.insert(0, str(SKILLS / "ai-pr-pipeline" / "scripts"))
from tachy import pipeline, tidy  # noqa: E402
from tachy.common import FlowError  # noqa: E402
from tachy.forge import ForgeClient, evaluate_merged_sha, evaluate_pr_target  # noqa: E402
from tachy.preflight import run_preflight  # noqa: E402

BASE, HEAD, REPO = "main", "ai/x", "owner/repo"
LIFECYCLE = {
    "open": ("open", False), "closed": ("closed", False), "merged": ("closed", True),
    "open-merged": ("open", True), "open-int": ("open", 1), "open-str": ("open", "true"),
    "open-missing": ("open", None), "closed-missing": ("closed", None),
}
NUMBERS = {"match": 1, "mismatch": 8, "missing": None, "bool": True, "zero": 0, "negative": -1, "float": 1.0, "str": "1"}
REPOS = {"match": "Owner/Repo", "wrong": "other/repo", "missing": None, "non-string": 123}


@dataclass(frozen=True)
class TargetCase:
    forge: str
    purpose: str
    lifecycle: str
    ref: str
    number: str
    pinned: bool
    base: str
    repo: str


TARGET_CASES = tuple(TargetCase(*row) for row in product(
    ("gitea", "github"), ("write", "read", "invalid"), LIFECYCLE,
    ("expected", "own-pull", "other-pull", "other-branch", "missing"), NUMBERS, (True, False),
    ("match", "wrong", "missing"), REPOS,
))


def _target(case: TargetCase) -> str | None:
    number = NUMBERS[case.number]
    state, merged = LIFECYCLE[case.lifecycle]
    ref = {"expected": HEAD, "own-pull": f"refs/pull/{number}/head", "other-pull": "refs/pull/9/head",
           "other-branch": "ai/y", "missing": None}[case.ref]
    pr = {"state": state, "head": {"ref": ref} if ref is not None else {}}
    if case.base != "missing":
        pr["base"] = {"ref": BASE if case.base == "match" else "release", "repo": {"full_name": REPOS[case.repo]}}
    if number is not None:
        pr["number"] = number
    if merged is not None:
        pr["merged"] = merged
    return evaluate_pr_target(case.forge, pr, BASE, HEAD, REPO, expected_number=1 if case.pinned else None, purpose=case.purpose)


# 応答データではなく同値類の決定表を仕様とする。PR 専用 ref を許す組だけを列挙する。
PULL_REF_ROWS = {
    ("gitea", "read", "closed"), ("gitea", "read", "merged"),
    ("gitea", "read", "open-merged"), ("gitea", "read", "closed-missing"),
}


def _target_oracle(case: TargetCase) -> str | None:
    permitted_refs = {"expected"}
    if (case.forge, case.purpose, case.lifecycle) in PULL_REF_ROWS and case.number in {"match", "mismatch"}:
        permitted_refs.add("own-pull")
    rejection_table = (
        (case.purpose == "invalid", "purpose"),
        (case.pinned and case.number != "match", "number"),
        (case.base != "match", "base"),
        (case.repo != "match", "repo"),
        (case.ref not in permitted_refs, "head"),
    )
    return next((reason for rejects, reason in rejection_table if rejects), None)


def _assert_target(impl) -> None:
    assert len(TARGET_CASES) == len(set(TARGET_CASES)) == 46_080
    for case in TARGET_CASES:
        result = impl(case)
        assert result == _target_oracle(case), (case, result, _target_oracle(case))
        if result is not None:
            continue
        assert case.base == case.repo == "match", ("I1: 宛先と repo は常に一致", case)
        assert not case.pinned or case.number == "match", ("I2: 番号指定時は正の整数で一致", case)
        assert case.purpose != "invalid", ("I3: 照合目的は既知", case)
        if case.purpose == "write" or case.forge == "github":
            assert case.ref == "expected", ("I4: 書込と GitHub では作業ブランチのみ", case)
        if case.ref != "expected":
            assert case.ref == "own-pull" and case.number in {"match", "mismatch"}, ("I5: 自 PR の終了参照のみ", case)
            assert case.lifecycle in {"closed", "merged", "open-merged", "closed-missing"}, ("I5: 終了確認", case)


def _target_witness(impl) -> bool:
    ordinary = TargetCase("gitea", "write", "open", "expected", "match", True, "match", "match")
    terminal = replace(ordinary, purpose="read", ref="own-pull")
    return all(impl(case) is None for case in (ordinary, replace(ordinary, forge="github"),
               replace(terminal, lifecycle="closed"), replace(terminal, lifecycle="merged"))) and all(
        impl(case) == rejection for case, rejection in (
            (replace(terminal, lifecycle="closed", purpose="write"), "head"),
            (replace(ordinary, number="mismatch"), "number"),
            (replace(ordinary, base="wrong"), "base"),
            (replace(ordinary, repo="missing"), "repo"),
            (replace(ordinary, purpose="invalid"), "purpose"),
        )
    )


def test_formal_pr_target_exhaustive_and_canaries():
    assert _target_witness(_target)
    _assert_target(_target)
    mutants = {
        "未知の目的を許す": lambda c: _target(replace(c, purpose="read") if c.purpose == "invalid" else c),
        "番号不一致を許す": lambda c: _target(replace(c, pinned=False)),
        "True を PR #1 とみなす": lambda c: _target(replace(c, number="match") if c.number == "bool" else c),
        "宛先不一致を許す": lambda c: _target(replace(c, base="match")),
        "repo 不一致を許す": lambda c: _target(replace(c, repo="match")),
        "書込でも PR 専用 ref を許す": lambda c: _target(replace(c, purpose="read") if c.purpose == "write" else c),
        "GitHub でも PR 専用 ref を許す": lambda c: _target(replace(c, forge="gitea")),
        "未終了でも PR 専用 ref を許す": lambda c: _target(replace(c, lifecycle="merged")),
        "truthy な merged を終了とみなす": lambda c: _target(
            replace(c, lifecycle="open-merged") if c.lifecycle in {"open-int", "open-str"} else c),
        "別 PR の ref を許す": lambda c: _target(replace(c, ref="own-pull") if c.ref == "other-pull" else c),
        "番号未指定時に不正番号で専用 ref を許す": lambda c: _target(
            replace(c, number="match") if not c.pinned and c.ref == "own-pull" else c),
    }
    # 壊した版ごとに、決定表では拒否する代表入力と、その拒否理由。壊した版はそこで受理（None）する。
    ordinary = TargetCase("gitea", "write", "open", "expected", "match", True, "match", "match")
    terminal = replace(ordinary, purpose="read", lifecycle="closed", ref="own-pull")
    accepted = {
        "未知の目的を許す": (replace(ordinary, purpose="invalid"), "purpose"),
        "番号不一致を許す": (replace(ordinary, number="mismatch"), "number"),
        "True を PR #1 とみなす": (replace(ordinary, number="bool"), "number"),
        "宛先不一致を許す": (replace(ordinary, base="wrong"), "base"),
        "repo 不一致を許す": (replace(ordinary, repo="wrong"), "repo"),
        "書込でも PR 専用 ref を許す": (replace(terminal, purpose="write"), "head"),
        "GitHub でも PR 専用 ref を許す": (replace(terminal, forge="github"), "head"),
        "未終了でも PR 専用 ref を許す": (replace(terminal, lifecycle="open"), "head"),
        "truthy な merged を終了とみなす": (replace(terminal, lifecycle="open-int"), "head"),
        "別 PR の ref を許す": (replace(terminal, ref="other-pull"), "head"),
        "番号未指定時に不正番号で専用 ref を許す": (replace(terminal, number="missing", pinned=False), "head"),
    }
    assert len(mutants) == 11 and accepted.keys() == mutants.keys()
    # 例外は検出と数えず、そのまま失敗させる。
    for name, (case, reason) in accepted.items():
        assert _target_oracle(case) == reason, (name, case)
        assert mutants[name](case) is None, f"壊した版が検査を通過した: {name}"
    # 狭い壊し方は、より広い壊し方の代表入力は拒否し続ける（別の壊し方との取り違えを防ぐ）。
    for narrow, broad in (
        ("True を PR #1 とみなす", "番号不一致を許す"),
        ("truthy な merged を終了とみなす", "未終了でも PR 専用 ref を許す"),
    ):
        case, reason = accepted[broad]
        assert mutants[narrow](case) == reason, (narrow, broad)


SHA1, SHA2 = "a" * 40, "a" * 39 + "b"
SHA_CASES = tuple(product(("", SHA1, SHA2), (True, False, 1, None), (None, "", SHA1, SHA2)))


def _observe_sha(expected, merged, actual):
    """GET と git だけを差し替え、完了と削除は実コードで観測する。"""
    pr = {"number": 1, "state": "closed", "merged": merged, "base": {"ref": BASE, "repo": {"full_name": REPO}},
          "head": {"ref": "refs/pull/1/head"}}
    if actual is not None:
        pr["head"]["sha"] = actual

    def request(method, path):
        assert method == "GET", (method, path)
        return (404, {}) if path.endswith("/status") else (200, pr)

    def call(method, path, *, expect):
        status, data = request(method, path)
        assert status in expect, (method, path, status)
        return data

    api = SimpleNamespace(request=request, call=call)
    fc = ForgeClient("gitea", api, "owner", "repo")
    ctx = SimpleNamespace(fc=fc, api=api, target=SimpleNamespace(owner="owner", repo="repo"),
                          log=lambda _: None, clock=lambda: 0, sleep=lambda _: None, result={})
    observed = []
    for action in (
        lambda: pipeline.wait_for_merge(ctx, 1, base=BASE, head=HEAD, timeout=0, expect_sha=expected),
        lambda: pipeline.land_client(ctx, SimpleNamespace(wait=1, interval=1), 1, HEAD, BASE, expect_sha=expected),
    ):
        try:
            code = action()
        except FlowError as exc:
            assert "push した先端" in str(exc), exc
            observed.append(False)
        else:
            # 完了以外に許すのは「マージされずクローズ」だけ。タイムアウトなどは観測に丸めない。
            assert code in (pipeline.EXIT_OK, pipeline.EXIT_CI_FAILED), (code, expected, merged, actual)
            observed.append(code == pipeline.EXIT_OK)

    deleted = []

    def git(args, *, cwd):
        out = {"for-each-ref": f"{HEAD} {expected}\n", "rev-parse": BASE, "worktree": "", "branch": ""}[args[0]]
        if args[:3] == ["branch", "-D", "--"]:
            deleted.append(args[3])
        return subprocess.CompletedProcess(args, 0, out, "")

    tidy.cleanup(fc, git, str(ROOT), BASE)
    assert deleted in ([], [HEAD]), deleted
    return (*observed, bool(deleted))


# 既知 SHA の完了確定・削除は対角線だけ。
PINNED_MATCHES = {(SHA1, SHA1), (SHA2, SHA2)}
SHA_MUTANTS = {
    "欠落 SHA を許す": lambda expected, actual: bool(expected) and (not actual or expected == actual),
    "短縮 SHA の一致で許す": lambda expected, actual: bool(expected and actual) and expected[:8] == actual[:8],
    "空の SHA 同士も一致とみなす": lambda expected, actual: expected == actual,
}
# 壊した版ごとに、誤って一致とみなすはずの (固定 SHA, PR の SHA)。
SHA_WRONG_MATCHES = {
    "欠落 SHA を許す": {(SHA1, None), (SHA1, ""), (SHA2, None), (SHA2, "")},
    "短縮 SHA の一致で許す": {(SHA1, SHA2), (SHA2, SHA1)},
    "空の SHA 同士も一致とみなす": {("", "")},
}


def test_formal_merged_sha_core_exhaustive_and_canaries():
    pairs = tuple(product(("", SHA1, SHA2), (None, "", SHA1, SHA2)))
    assert len(pairs) == 12
    for pair in pairs:
        assert evaluate_merged_sha(*pair) == (pair in PINNED_MATCHES), ("I6: SHA 照合", pair)
    assert len(SHA_MUTANTS) == 3 and SHA_WRONG_MATCHES.keys() == SHA_MUTANTS.keys()
    for name, mutant in SHA_MUTANTS.items():
        # 正しい一致は保ったまま、対象の組だけを誤って受理する。
        for pair in pairs:
            assert mutant(*pair) == (pair in PINNED_MATCHES | SHA_WRONG_MATCHES[name]), (name, pair)


def _expected_sha_observation(expected, merged, actual):
    """(wait の完了, land の完了, cleanup の削除)。未固定時の完了観測は可、削除は不可。"""
    matches = merged is True and (expected, actual) in PINNED_MATCHES
    completed = matches or (merged is True and expected == "")
    return completed, completed, matches


def test_formal_merged_sha_wiring_and_canaries(monkeypatch):
    assert len(SHA_CASES) == 48  # True と整数 1 を含むため set 化しない。
    reached = set()
    for case in SHA_CASES:
        actual_result = _observe_sha(*case)
        assert actual_result == _expected_sha_observation(*case), ("I6: 完了・削除", case, actual_result)
        reached.add(actual_result)
    assert reached == {(True, True, True), (False, False, False), (True, True, False)}
    assert _observe_sha(SHA1, True, SHA1) == (True, True, True)
    assert _observe_sha(SHA1, False, SHA1) == (False, False, False)
    assert _observe_sha(SHA1, True, None) == (False, False, False)
    assert _observe_sha("", True, None) == (True, True, False)

    # pipeline と tidy の名前束縛を別々に壊す。対象の組では、その経路の観測（0・1 は完了、2 は削除）だけが
    # 誤って成立し、ほかの入力の観測は変わらないことを見る。
    # 空の SHA 同士の変異は配線では観測できない（pipeline は未固定なら照合を呼ばず、tidy.local_branches は
    # 空の SHA の枝を列挙しない）。未固定の枝を削除しないのは枝列挙側の契約で、空同士の拒否は核の検査で固定する。
    for name in ("欠落 SHA を許す", "短縮 SHA の一致で許す"):
        for module, targeted in ((pipeline, (True, True, False)), (tidy, (False, False, True))):
            with monkeypatch.context() as m:
                m.setattr(module, "evaluate_merged_sha", SHA_MUTANTS[name])
                wrongly_accepted = 0
                for case in SHA_CASES:
                    expected, merged, actual = case
                    want = _expected_sha_observation(*case)
                    if merged is True and (expected, actual) in SHA_WRONG_MATCHES[name]:
                        assert want == (False, False, False), (name, case)
                        want = targeted
                        wrongly_accepted += 1
                    assert _observe_sha(*case) == want, (name, module.__name__, case)
            assert wrongly_accepted == len(SHA_WRONG_MATCHES[name]), (name, module.__name__)


def test_formal_preflight_stop_priority_and_workflow_resume():
    def observe(case):
        forbidden, sandbox, mismatch, auth_missing, behind, workflow, no_push, matches = case
        env = {"PIB_SANDBOX": sandbox, "TACHY_FORBID_REPOS": " other/r, OWNER/REPO " if forbidden else "other/r"}
        reads = []

        def probe(name, result):
            reads.append(name)
            return result

        def check_remote():
            if probe("remote", mismatch):
                raise FlowError("remote mismatch")

        flight = run_preflight(slug=REPO, env=env, check_remote=check_remote, auth_trusted=not auth_missing,
                               is_ancestor=lambda: probe("base", not behind), workflows_changed=lambda: probe("workflow", workflow),
                               remote_at_head=(lambda: probe("tip", matches)) if no_push else None, head=HEAD, checked_sha=SHA1)
        return flight.ok, flight.blocked_reason_code, flight.next_command, tuple(reads)

    bools = (False, True)
    cases = tuple(product(bools, ("off", " ON ", " Offline "), *([bools] * 6)))
    assert len(cases) == 384
    # 停止時に人間へ渡すのは、確認済み SHA の push と --no-push での再開だけ。
    resume = f"git push origin {SHA1}:refs/heads/{HEAD} && tachy pr --no-push"

    def expected(case):
        # 書き込み許可と後続読み取りの打ち切りを独立した表で定める。
        forbidden, sandbox, mismatch, auth_missing, behind, workflow, no_push, matches = case
        rows = (
            (forbidden, "WORK_PROFILE_FORBIDDEN", ()),
            (sandbox == " Offline ", "SANDBOX_OFFLINE", ()),
            (mismatch, "REMOTE_MISMATCH", ("remote",)),
            (auth_missing, "AUTH_UNAVAILABLE", ("remote",)),
            (behind, "BASE_BEHIND", ("remote", "base")),
            (workflow and (no_push, matches) != (True, True), "WORKFLOWS_HUMAN_PUSH", None),
        )
        reason, reads = next(((reason, reads) for reject, reason, reads in rows if reject), ("OK", None))
        if reads is None:
            reads = ("remote", "base", "workflow", *(["tip"] if workflow and no_push else []))
        return reason == "OK", reason, resume if reason == "WORKFLOWS_HUMAN_PUSH" else None, reads

    reached = set()
    for case in cases:
        actual = observe(case)
        assert actual == expected(case), (case, actual, expected(case))
        reached.add(actual[1])
    assert reached == {"OK", "WORK_PROFILE_FORBIDDEN", "SANDBOX_OFFLINE", "REMOTE_MISMATCH",
                       "AUTH_UNAVAILABLE", "BASE_BEHIND", "WORKFLOWS_HUMAN_PUSH"}

    def replace_case(case, i, value):
        return (*case[:i], value, *case[i + 1:])

    mutants = {
        "禁止 repo を無視": lambda c: observe(replace_case(c, 0, False)),
        "base 遅延を許可": lambda c: observe(replace_case(c, 4, False)),
        "no-push なら SHA を見ない": lambda c: observe(replace_case(c, 7, True)),
        "同じ SHA なら no-push が不要": lambda c: observe(replace_case(c, 6, c[6] or c[7])),
    }
    assert len(mutants) == 4
    # 壊した版は観測値が表と食い違うことを確かめる。例外は検出と数えず、そのまま失敗させる。
    for name, mutant in mutants.items():
        assert any(mutant(case) != expected(case) for case in cases), f"壊した版が検査を通過した: {name}"
