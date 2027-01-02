"""モデル B の有界差分検査。forge 応答の妥当性・並行更新・実端末への反映は範囲外。

各テストは本番関数の観測値を独立した期待値と直接照合し、壊した版は代表入力で予定した誤った観測値になることを確かめる。
壊した版の例外は検出と数えず、そのまま失敗させる。
"""
from __future__ import annotations

import sys
from itertools import product
from pathlib import Path

from test_pib_handoff import ph

SKILLS = Path(__file__).resolve().parents[1] / "home" / "dot_agents" / "skills"
sys.path.insert(0, str(SKILLS / "ai-pr-pipeline" / "scripts"))
from tachy import contract, pipeline, preflight  # noqa: E402

BOOL = (False, True)
PR_STATES = ("open", "merged", "closed", "none")
CI_STATES = ("green", "pending", "failed", "cancelled", "none")
TIERS = ("fast", "checked", "strict")
COUNTS = (0, 1, 2, 3)  # 初期値・上限直前・上限・上限超過


def test_approve_gate_exhaustive():
    keys = ("pr_state", "sha_match", "base_up_to_date", "required_ci", "review_decision", "awaiting_approval",
            "expected_sha_source")
    decisions = ("", "REVIEW_REQUIRED", "APPROVED", "CHANGES_REQUESTED")
    observations = list(product(PR_STATES, BOOL, BOOL, CI_STATES, decisions, BOOL, ("explicit", "local")))
    # 承認可となる積集合を列挙。review_decision 自体は観測値として透過する。
    ready_rows = {("open", True, True, "green", decision, True, "explicit") for decision in decisions}
    assert len(observations) == 1_280

    reached = set()
    for row in observations:
        kwargs = dict(zip(keys, row, strict=True))
        actual = contract.evaluate_approve_gate(**kwargs)
        assert actual == {**kwargs, "ready": row in ready_rows}, row
        if actual["ready"]:
            reached.add(row)
    assert reached == ready_rows and len(reached) == 4

    def with_changes(**changes):
        return lambda **kwargs: {**contract.evaluate_approve_gate(**(kwargs | changes)), **kwargs}

    # 壊した版ごとに、承認不可の入力。壊した版はそこで承認可と返す。
    mutants = {
        "SHA 不一致を無視": (with_changes(sha_match=True), ("open", False, True, "green", "", True, "explicit")),
        "ローカル SHA でも承認可能": (with_changes(expected_sha_source="explicit"),
                              ("open", True, True, "green", "", True, "local")),
        "base 遅延を無視": (with_changes(base_up_to_date=True), ("open", True, False, "green", "", True, "explicit")),
        "未緑でも承認可能": (with_changes(required_ci="green"), ("open", True, True, "failed", "", True, "explicit")),
        "終了した PR でも承認可能": (with_changes(pr_state="open"), ("merged", True, True, "green", "", True, "explicit")),
        "承認待ちでなくても承認可能": (with_changes(awaiting_approval=True),
                           ("open", True, True, "green", "", False, "explicit")),
    }
    assert len(mutants) == 6
    for name, (mutant, row) in mutants.items():
        assert row in observations and row not in ready_rows, (name, row)
        kwargs = dict(zip(keys, row, strict=True))
        assert mutant(**kwargs) == {**kwargs, "ready": True}, f"壊した版が検査を通過した: {name}"


def test_strict_review_exhaustive():
    decisions = ("", "REVIEW_REQUIRED", "APPROVED", "CHANGES_REQUESTED")
    merge_states = ("BEHIND", "BLOCKED", "CLEAN", "DIRTY", "DRAFT", "HAS_HOOKS", "UNKNOWN", "UNSTABLE", "FUTURE_STATE")
    owner_states = ("satisfied", "unconfirmed", "missing")
    keys = ("review_decision", "merge_state", "is_draft", "owner_approval")
    observations = list(product(decisions, merge_states, BOOL, owner_states))
    assert len(observations) == 216
    # 仕様表: 案内を出せる組だけを列挙する。表に無い組は Draft か検証未確定で停止（例外）。True = 承認待ち、False = 依頼しない。
    table = {("", "BLOCKED", False, "missing"): True}
    for owner in owner_states:
        table["REVIEW_REQUIRED", "BLOCKED", False, owner] = True
        for state in ("BEHIND", "BLOCKED", "CLEAN", "DIRTY", "HAS_HOOKS", "UNKNOWN", "UNSTABLE", "FUTURE_STATE"):
            table["CHANGES_REQUESTED", state, False, owner] = False
        for state in ("CLEAN", "HAS_HOOKS", "UNSTABLE"):
            table["APPROVED", state, False, owner] = False
    for state in ("CLEAN", "HAS_HOOKS", "UNSTABLE"):
        table["", state, False, "satisfied"] = False

    draft, unverified = object(), object()  # 予定した 2 種類の停止（例外）の観測値。本番の戻り値とは一致しない

    draft_message = "PR が Draft のため、承認もマージ可も案内できません"
    unverified_message = ("承認の要否を確定できません（検証未確定）。承認は依頼せず、少し待って status を再実行してください: "
                          "mergeStateStatus={merge_state} reviewDecision={decision} Code Owner の承認={owner_approval}")

    def call(impl, kwargs):
        # 型・code・メッセージ全文が一致する停止だけを観測値にする。それ以外の例外はそのまま失敗させる。
        try:
            return impl(**kwargs)
        except contract.FlowError as err:
            if type(err) is contract.FlowError and err.code == "ERROR":
                if str(err) == draft_message:
                    return draft
                if str(err) == unverified_message.format(decision=kwargs["review_decision"] or "なし", **kwargs):
                    return unverified
            raise

    def observe(impl, row):
        return call(impl, dict(zip(keys, row, strict=True)))

    def expected(row):
        _, merge_state, is_draft, _ = row
        return table.get(row, draft if is_draft or merge_state == "DRAFT" else unverified)

    reached = set()
    for row in observations:
        actual = observe(contract.evaluate_strict_review, row)
        assert actual is expected(row), (row, actual)
        reached.add(actual)
    assert reached == {True, False, draft, unverified}

    def with_changes(**changes):
        return lambda **kwargs: contract.evaluate_strict_review(**(kwargs | changes))

    def replacing(key, old, new):
        return lambda **kwargs: contract.evaluate_strict_review(**(kwargs | {key: new if kwargs[key] == old else kwargs[key]}))

    def unverified_as(value):
        def mutate(**kwargs):
            # この入力で予定した停止だけを変換する。別の停止はそのまま返し、検出に数えない。
            actual = call(contract.evaluate_strict_review, kwargs)
            stop = expected(tuple(kwargs[key] for key in keys))
            return value if stop in (draft, unverified) and actual is stop else actual
        return mutate

    # 壊した版ごとに、代表入力と、そこで返すはずの誤った観測値。
    mutants = {
        "Draft を無視": (with_changes(is_draft=False), ("REVIEW_REQUIRED", "BLOCKED", True, "missing"), True),
        "未承認の保護パスを無視": (replacing("owner_approval", "missing", "satisfied"),
                          ("", "CLEAN", False, "missing"), False),
        "照合できない承認でマージ可": (replacing("owner_approval", "unconfirmed", "satisfied"),
                           ("", "CLEAN", False, "unconfirmed"), False),
        "照合できない承認を再依頼": (replacing("owner_approval", "unconfirmed", "missing"),
                          ("", "BLOCKED", False, "unconfirmed"), True),
        "BLOCKED を見ない": (with_changes(merge_state="BLOCKED"), ("REVIEW_REQUIRED", "CLEAN", False, "satisfied"), True),
        "承認判定なしを承認済みとみなす": (replacing("review_decision", "", "APPROVED"),
                             ("", "CLEAN", False, "missing"), False),
        "未確定をマージ可にする": (unverified_as(False), ("", "UNKNOWN", False, "unconfirmed"), False),
        "未確定を承認依頼にする": (unverified_as(True), ("", "UNKNOWN", False, "unconfirmed"), True),
    }
    assert len(mutants) == 8
    for name, (mutant, row, wrong) in mutants.items():
        assert row in observations and expected(row) is not wrong, (name, row)
        assert observe(mutant, row) is wrong, f"壊した版が検査を通過した: {name}"


def test_code_owner_approval_state_exhaustive():
    owner_sets = ((), ("@a",), ("@a", "@b"), ("@org/team",), ("@a", "@org/team"), ("x@example.com",))
    # 有効な承認は全レビュー、現 HEAD の承認はその部分集合。c は持ち主でない（team の所属は分からない）。
    # "org/team" という名の承認者は実在しないが、team の指定と文字列で一致させないことを確かめる。
    logins = ("A", "b", "c", "org/team")
    subsets = [tuple(x for x, used in zip(logins, row, strict=True) if used) for row in product(BOOL, repeat=4)]
    cases = [(paths, live, head) for length in range(3) for paths in product(owner_sets, repeat=length)
             for live in subsets for head in subsets if set(head) <= set(live)]
    assert len(cases) == (1 + 6 + 36) * 81
    # 仕様表: 現 HEAD で本人と照合できる承認者と、不足が確定する有効な承認者の組。
    confirmed_by = {("@a",): {"A"}, ("@a", "@b"): {"A", "b"}, ("@org/team",): set(), ("@a", "@org/team"): {"A"},
                    ("x@example.com",): set()}
    not_a = tuple(live for live in subsets if "A" not in live)
    missing_when = {("@a",): not_a, ("@a", "@b"): tuple(live for live in not_a if "b" not in live), ("@org/team",): ((),),
                    ("@a", "@org/team"): ((),), ("x@example.com",): ((),)}

    def observe(impl, paths, live, head):
        return impl({str(i): owners for i, owners in enumerate(paths)}, live, head)

    def expected(paths, live, head):
        owned = [owners for owners in paths if owners]
        if all(confirmed_by[owners] & set(head) for owners in owned):
            return "satisfied"
        if any(live in missing_when[owners] for owners in owned):
            return "missing"
        return "unconfirmed"

    real = contract.code_owner_approval_state
    reached = set()
    for case in cases:
        actual = observe(real, *case)
        assert actual == expected(*case), case
        reached.add(actual)
    assert reached == {"satisfied", "unconfirmed", "missing"}

    # 壊した版ごとに、代表入力と、そこで返すはずの誤った観測値。
    mutants = {
        "承認のコミットを見ない": (
            lambda owners, live, head: real(owners, live, live),
            ((("@a",),), ("A",), ()), "satisfied"),
        "旧 HEAD の承認を数えない": (
            lambda owners, live, head: real(owners, head, head),
            ((("@a",),), ("A",), ()), "missing"),
        "不足と確定できなければ承認済み": (
            lambda owners, live, head: (
                "satisfied" if real(owners, live, head) == "unconfirmed"
                and not contract.code_owner_approval_missing(owners, head) else real(owners, live, head)),
            ((("@org/team",),), ("c",), ("c",)), "satisfied"),
    }
    assert len(mutants) == 3
    for name, (mutant, case, wrong) in mutants.items():
        assert case in cases and expected(*case) != wrong, (name, case)
        assert observe(mutant, *case) == wrong, f"壊した版が検査を通過した: {name}"


def test_code_owner_approval_missing_exhaustive():
    owner_sets = ((), ("@a",), ("@b",), ("@a", "@b"), ("@org/team",), ("@a", "@org/team"), ("x@example.com",))
    approver_sets = ((), ("a",), ("A",), ("b",), ("c",), ("a", "b"))
    cases = [(paths, approvers) for length in range(3) for paths in product(owner_sets, repeat=length)
             for approvers in approver_sets]
    assert len(cases) == (1 + 7 + 49) * 6

    def path_missing(owners, approvers):
        # 仕様表: 持ち主の組ごとに「未承認と確定できる」承認者の組を直接並べる。
        table = {
            (): (),
            ("@a",): ((), ("b",), ("c",)),
            ("@b",): ((), ("a",), ("A",), ("c",)),
            ("@a", "@b"): ((), ("c",)),
            ("@org/team",): ((),),
            ("@a", "@org/team"): ((),),
            ("x@example.com",): ((),),
        }
        return approvers in table[owners]

    def expected(paths, approvers):
        return any(path_missing(owners, approvers) for owners in paths)

    def observe(impl, paths, approvers):
        return impl({str(i): owners for i, owners in enumerate(paths)}, approvers)

    real = contract.code_owner_approval_missing
    for case in cases:
        assert observe(real, *case) is expected(*case), case
    assert {real({"p": owners}, approvers) for owners in owner_sets for approvers in approver_sets} == {False, True}

    # 壊した版ごとに、代表入力と、そこで返すはずの誤った観測値。
    mutants = {
        "誰か 1 人の承認で足りる": (
            lambda owners, approvers: not approvers and real(owners, approvers),
            ((("@a",),), ("c",)), False),
        "最初のパスだけ見る": (
            lambda owners, approvers: real(dict(list(owners.items())[:1]), approvers),
            ((("@a",), ("@b",)), ("a",)), False),
        "team の承認を常に未承認にする": (
            lambda owners, approvers: real(
                {k: tuple(o.replace("/", "-") for o in v) for k, v in owners.items()}, approvers),
            ((("@org/team",),), ("c",)), True),
        "保護パスなしも未承認にする": (
            lambda owners, approvers: not owners or real(owners, approvers),
            ((), ()), True),
    }
    assert len(mutants) == 4
    for name, (mutant, case, wrong) in mutants.items():
        assert case in cases and expected(*case) is not wrong, (name, case)
        assert observe(mutant, *case) is wrong, f"壊した版が検査を通過した: {name}"


def test_ci_outcome_exhaustive():
    # 検査対象の SUCCESS_CONCLUSIONS を参照せず、結論を重大度へ写す仕様表。
    rank = ("none", "green", "pending", "cancelled", "failed")
    severity = {"success": 1, "skipped": 1, "neutral": 1, "pending": 2, "cancelled": 3,
                "failure": 4, "error": 4, "timed_out": 4, "startup_failure": 4, "stale": 4,
                "action_required": 4, "unknown": 4, "future_conclusion": 4}
    observations = [row for length in range(4) for row in product(severity, repeat=length)]
    assert len(observations) == 2_380

    def expected(row):
        return rank[max((severity[c] for c in row), default=0)]

    reached = set()
    for row in observations:
        actual = pipeline._ci_outcome(list(row))
        assert actual == expected(row), row
        reached.add(actual)
    assert reached == set(rank)

    def prefer_over(actual, preferred, outcomes):
        def mutate(row):
            result = pipeline._ci_outcome(row)
            if result == actual and any(c in outcomes for c in row):
                return preferred
            return result
        return mutate

    # 壊した版ごとに、代表入力と、そこで返すはずの誤った観測値。
    mutants = {
        "失敗より取消を優先": (prefer_over("failed", "cancelled", {"cancelled"}), ("failure", "cancelled"), "cancelled"),
        "取消より保留を優先": (prefer_over("cancelled", "pending", {"pending"}), ("cancelled", "pending"), "pending"),
        "保留より成功を優先": (prefer_over("pending", "green", {"success"}), ("pending", "success"), "green"),
        "空の結論列も成功": (lambda row: pipeline._ci_outcome(row) if row else "green", (), "green"),
        "タイムアウトを取消に分類": (
            lambda row: pipeline._ci_outcome(["cancelled" if c == "timed_out" else c for c in row]),
            ("timed_out",), "cancelled"),
    }
    assert len(mutants) == 5
    for name, (mutant, row, wrong) in mutants.items():
        assert row in observations and expected(row) != wrong, (name, row)
        assert mutant(list(row)) == wrong, f"壊した版が検査を通過した: {name}"


# 各軸の組み合わせを順序付きの条件式ではなく、互いに素な段の表として定義する。
TERMINAL = {
    ("merged", True): ("merged", "MERGED_SHA_MATCH", "agent", "cleanup"),
    ("merged", False): ("head-moved", "HEAD_MOVED", "human", "stop"),
    **{("closed", match): ("closed", "PR_CLOSED", "human", "stop") for match in BOOL},
    **{("none", match): ("blocked", "NO_PR", "agent", "submit") for match in BOOL},
}
OPEN_BLOCK = {
    (False, False): ("head-moved", "PR_SHA_CHANGED", "human", "stop"),
    (False, True): ("head-moved", "PR_SHA_CHANGED", "human", "stop"),
    (True, False): ("blocked", "BASE_BEHIND", "agent", "update-base"),
}
RETRY = {
    "BASE_BEHIND": ("base_updates_used", ("blocked", "BASE_UPDATE_LIMIT", "human", "stop")),
    "RUNNER_CANCELLED": ("reruns_used", ("ci-failed", "RUNNER_RETRY_LIMIT", "human", "stop")),
    "CODE_FAILED": ("fix_rounds_used", ("ci-failed", "CODE_FIX_LIMIT", "human", "stop")),
}
CI_BLOCK = {
    "none": ("blocked", "NO_CI", "human", "stop"),
    "pending": ("submitted", "CI_PENDING", "ci", "wait"),
    "cancelled": ("ci-failed", "RUNNER_CANCELLED", "agent", "rerun-ci"),
    "failed": ("ci-failed", "CODE_FAILED", "agent", "fix-and-resubmit"),
}
MERGE = {
    ("strict", True): ("auto-merge-scheduled", "READY_TO_MERGE", "server", "wait"),
    ("strict", False): ("submitted", "READY_TO_MERGE", "agent", "submit"),
    **{(tier, enabled): ("submitted", "READY_TO_MERGE", "agent", "wait")
       for tier in ("checked", "fast") for enabled in BOOL},
}
APPROVAL = ("awaiting-approval", "AWAIT_APPROVAL", "human", "approve")


def _next_oracle(obs):
    tier, state, match, base, ci, awaiting, approved = (
        obs[k] for k in ("tier", "pr_state", "sha_match", "base_up_to_date", "required_ci", "awaiting_approval", "approved")
    )
    terminal = TERMINAL.get((state, match))
    merge = APPROVAL if (awaiting, approved) == (True, False) else MERGE[tier, obs.get("auto_merge_enabled", True)]
    result = terminal or OPEN_BLOCK.get((match, base)) or CI_BLOCK.get(ci) or merge
    cutoff = RETRY.get(result[1])
    return cutoff[1] if cutoff and obs[cutoff[0]] not in (0, 1) else result


def test_next_exhaustive():
    keys = ("tier", "pr_state", "sha_match", "base_up_to_date", "required_ci", "awaiting_approval", "approved",
            "reruns_used", "fix_rounds_used", "base_updates_used", "auto_merge_enabled")
    observations = [dict(zip(keys, row, strict=True)) for row in product(
        TIERS, PR_STATES, BOOL, BOOL, CI_STATES, BOOL, BOOL, COUNTS, COUNTS, COUNTS, BOOL,
    )]
    assert len(observations) == 122_880
    # 旧呼び出し同様、キー省略は予約済みとして扱う。
    observations.append(dict(zip(keys[:-1], ("strict", "open", True, True, "green", False, True, 0, 0, 0), strict=True)))

    reached = set()
    for obs in observations:
        actual = contract.decide_next(obs)
        assert actual == _next_oracle(obs), (obs, actual)
        status, reason, actor, action = actual
        assert status in contract.STATUSES and reason in contract.REASON_CODES
        assert actor in contract.NEXT_ACTORS and action in contract.NEXT_ACTIONS
        reached.add(actual)
    assert reached == {*TERMINAL.values(), *OPEN_BLOCK.values(), *CI_BLOCK.values(), *MERGE.values(), APPROVAL,
                       *(result for _, result in RETRY.values())}

    def off_by_one(key):
        return lambda obs: contract.decide_next(obs | {key: 1}) if obs[key] == 2 else contract.decide_next(obs)

    # 壊した版ごとに、代表入力と、そこで返すはずの誤った観測値。代表入力は、予約済みでサーバ待ちになる観測との差分で書く。
    waiting = dict(zip(keys, ("strict", "open", True, True, "green", False, True, 0, 0, 0, True), strict=True))
    server_wait = ("auto-merge-scheduled", "READY_TO_MERGE", "server", "wait")
    mutants = {
        "SHA 不一致を無視": (
            lambda obs: contract.decide_next(obs | {"sha_match": True}),
            waiting | {"sha_match": False}, server_wait),
        "古い base を許可": (
            lambda obs: contract.decide_next(obs | {"base_up_to_date": True}),
            waiting | {"base_up_to_date": False}, server_wait),
        "base 予算を 1 回超過": (
            off_by_one("base_updates_used"), waiting | {"base_up_to_date": False, "base_updates_used": 2},
            ("blocked", "BASE_BEHIND", "agent", "update-base")),
        "再実行予算を 1 回超過": (
            off_by_one("reruns_used"), waiting | {"required_ci": "cancelled", "reruns_used": 2},
            ("ci-failed", "RUNNER_CANCELLED", "agent", "rerun-ci")),
        "修正予算を 1 回超過": (
            off_by_one("fix_rounds_used"), waiting | {"required_ci": "failed", "fix_rounds_used": 2},
            ("ci-failed", "CODE_FAILED", "agent", "fix-and-resubmit")),
        "承認済みでも Approve を依頼": (
            lambda obs: contract.decide_next(obs | {"approved": False}),
            waiting | {"awaiting_approval": True}, ("awaiting-approval", "AWAIT_APPROVAL", "human", "approve")),
        "Auto-Merge 未予約でもサーバを待つ": (
            lambda obs: contract.decide_next(obs | {"auto_merge_enabled": True}),
            waiting | {"auto_merge_enabled": False}, server_wait),
        "予約状態省略時の既定値を未予約に変更": (
            lambda obs: contract.decide_next({"auto_merge_enabled": False, **obs}),
            {k: v for k, v in waiting.items() if k != "auto_merge_enabled"},
            ("submitted", "READY_TO_MERGE", "agent", "submit")),
    }
    assert len(mutants) == 8
    for name, (mutant, obs, wrong) in mutants.items():
        assert obs in observations and _next_oracle(obs) != wrong, (name, obs)
        assert mutant(obs) == wrong, f"壊した版が検査を通過した: {name}"


def test_workflows_human_handoff_exhaustive():
    # preflight の全体の停止優先順は test_tachy_pr_lifecycle_formal.py が検証する。
    # ここでは workflow 差分の委譲札と、提出済み SHA での再開条件を検証する。
    cases = list(product(BOOL, (None, True, False), ("origin", "upstream"), (None, "release")))
    sha = "a" * 40

    def observe(impl, workflow, remote_tip_matches, remote, retry_base):
        result = impl(slug="owner/repo", env={}, workflows_changed=lambda: workflow,
                      remote_at_head=None if remote_tip_matches is None else lambda: remote_tip_matches,
                      remote=remote, head="ai/demo", checked_sha=sha, retry_base=retry_base)
        return result.ok, result.blocked_reason_code, result.next_actor, result.next_action, result.next_command

    def expected(case):
        workflow, remote_tip_matches, remote, retry_base = case
        passes = (workflow, remote_tip_matches) in {(False, None), (False, False), (False, True), (True, True)}
        if passes:
            return True, "OK", "none", "none", None
        retry = {("origin", None): "", ("origin", "release"): " --base release",
                 ("upstream", None): " --remote upstream", ("upstream", "release"): " --remote upstream --base release"}
        return (False, "WORKFLOWS_HUMAN_PUSH", "human", "human-push-then-no-push",
                f"git push {remote} {sha}:refs/heads/ai/demo && tachy pr --no-push{retry[remote, retry_base]}")

    reached = set()
    for case in cases:
        actual = observe(preflight.run_preflight, *case)
        assert actual == expected(case), case
        reached.add(actual[1])
    assert reached == {"OK", "WORKFLOWS_HUMAN_PUSH"}

    # 壊した版ごとに、停止すべき代表入力。壊した版はそこで通過させる。
    mutants = {
        "workflow 検問を省く": (
            lambda **kw: preflight.run_preflight(**(kw | {"workflows_changed": None})),
            (True, None, "origin", None)),
        "no-push 時は SHA の一致が不要": (
            lambda **kw: preflight.run_preflight(
                **(kw | {"remote_at_head": (lambda: True) if kw["remote_at_head"] is not None else None})),
            (True, False, "origin", None)),
    }
    wrong = (True, "OK", "none", "none", None)
    assert len(mutants) == 2
    for name, (mutant, case) in mutants.items():
        assert case in cases and expected(case) != wrong, (name, case)
        assert observe(mutant, *case) == wrong, f"壊した版が検査を通過した: {name}"


def test_apply_gate_exhaustive():
    variants = (None, ("done", "OK"), ("deferred", "PR_NOT_MERGED"), ("deferred", "KEEP_FILES"),
                ("error", "BRANCH_DELETE_FAILED"))
    cases = []
    for one, two, target in product(variants, variants, (None, "ai/one", "ai/two", "ai/missing")):
        state = {"ai/one": one, "ai/two": two}
        events = [{"branch": branch, "outcome": row[0], "reason_code": row[1]} for branch, row in state.items() if row]
        selected = state.get(target)
        if variants[-1] in state.values():
            expected = (False, "CLEANUP_ERROR")
        else:
            expected = {
                variants[0]: (False, "TARGET_NOT_CLEANED"), variants[1]: (True, "OK"),
                variants[2]: (False, "PR_NOT_MERGED"), variants[3]: (False, "KEEP_FILES"),
            }[variants[1] if target is None else selected]
        cases.extend((order, target, expected) for order in (events, events[::-1]))

    assert len(cases) == 5 * 5 * 4 * 2
    reached = set()
    for events, target, expected in cases:
        actual = ph.decide_apply_gate(events, target)
        assert actual == expected, (events, target)
        reached.add(actual)
    assert reached == {
        (True, "OK"), (False, "CLEANUP_ERROR"), (False, "TARGET_NOT_CLEANED"),
        (False, "PR_NOT_MERGED"), (False, "KEEP_FILES"),
    }

    def event(branch, outcome, reason_code):
        return {"branch": branch, "outcome": outcome, "reason_code": reason_code}

    # 壊した版ごとに、反映を拒否すべき代表入力と拒否理由。壊した版はそこで反映を許可する。
    mutants = {
        "対象以外のエラーを無視": (
            lambda events, target: ph.decide_apply_gate(
                [e for e in events if e["outcome"] != "error" or e["branch"] == target], target),
            [event("ai/one", "done", "OK"), event("ai/two", "error", "BRANCH_DELETE_FAILED")], "ai/one",
            "CLEANUP_ERROR"),
        "対象が未完了でも反映": (
            lambda events, target: ph.decide_apply_gate(
                [e | {"outcome": "done"} if e["outcome"] == "deferred" else e for e in events], target),
            [event("ai/one", "deferred", "PR_NOT_MERGED")], "ai/one", "PR_NOT_MERGED"),
        "対象なしでも反映": (
            lambda events, target: ph.decide_apply_gate(events, None),
            [event("ai/one", "done", "OK")], "ai/missing", "TARGET_NOT_CLEANED"),
    }
    assert len(mutants) == 3
    for name, (mutant, events, target, reason) in mutants.items():
        assert (events, target, (False, reason)) in cases, (name, events, target)
        assert mutant(events, target) == (True, "OK"), f"壊した版が検査を通過した: {name}"


def test_contract_enums_match_handoff():
    assert ph._SHIP_FIELDS["status"] == contract.STATUSES
    assert ph._SHIP_FIELDS["reason_code"] == contract.REASON_CODES
    assert ph._SHIP_FIELDS["next_actor"] == contract.NEXT_ACTORS
    assert ph._SHIP_FIELDS["next_action"] == contract.NEXT_ACTIONS
    assert ph._CLEANUP_EVENT_REASONS == contract.CLEANUP_EVENT_REASONS
