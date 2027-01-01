"""tachy の共通 JSON 契約と観測から次の手を決めるモデル B。"""
from __future__ import annotations

from collections.abc import Collection, Mapping

from .common import (
    EXIT_CI_FAILED,
    EXIT_NO_CI,
    EXIT_OK,
    EXIT_RED,
    EXIT_TIMEOUT,
    EXIT_YELLOW,
    FlowError,
)

SCHEMA_VERSION = 1
RERUN_MAX = 2
FIX_MAX = 2
BASE_UPDATE_MAX = 2
EXIT_STATUSES = {
    EXIT_OK: "ok", EXIT_TIMEOUT: "timeout", EXIT_CI_FAILED: "ci-failed", EXIT_NO_CI: "no-ci",
    EXIT_RED: "gate-red", EXIT_YELLOW: "gate-yellow",
}
# status: (reason_code, next_actor, next_action)
OUTCOMES = {
    "ok": ("OK", "none", "none"),
    "dry-run": ("OK", "agent", "run-pr"),
    "submitted": ("OK", "human", "review"),
    "awaiting-approval": ("APPROVAL_REQUIRED", "human", "approve"),
    "auto-merge-scheduled": ("AUTO_MERGE_SCHEDULED", "agent", "watch"),
    "merged": ("OK", "none", "none"),
    "closed": ("PR_CLOSED", "human", "inspect"),
    "head-moved": ("HEAD_MOVED", "human", "inspect"),
    "ci-failed": ("CI_FAILED", "agent", "inspect"),
    "timeout": ("TIMEOUT", "agent", "watch"),
    "no-ci": ("NO_CI", "agent", "inspect"),
    "gate-red": ("GATE_RED", "agent", "inspect"),
    "gate-yellow": ("GATE_YELLOW", "human", "review"),
    "error": ("ERROR", "agent", "inspect"),
    "blocked": ("ERROR", "human", "stop"),
    "deferred": ("CLEANUP_DEFERRED", "human", "stop"),
}
PREFLIGHT_REASONS = {
    "WORK_PROFILE_FORBIDDEN": ("human", "stop"),
    "REMOTE_MISMATCH": ("human", "stop"),
    "AUTH_UNAVAILABLE": ("human", "inspect"),
    "BASE_BEHIND": ("agent", "update-base"),
    "WORKFLOWS_HUMAN_PUSH": ("human", "human-push-then-no-push"),
    "SANDBOX_OFFLINE": ("human", "stop"),
}
# 観測時の結果は pr 提出直後の結果（OUTCOMES）とは別契約。
_STATUS_ROWS = {
    "MERGED_SHA_MATCH": ("merged", "agent", "cleanup"),
    "HEAD_MOVED": ("head-moved", "human", "stop"),
    "PR_CLOSED": ("closed", "human", "stop"),
    "NO_PR": ("blocked", "agent", "submit"),
    "PR_SHA_CHANGED": ("head-moved", "human", "stop"),
    "BASE_UPDATE_LIMIT": ("blocked", "human", "stop"),
    "BASE_BEHIND": ("blocked", "agent", "update-base"),
    "RUNNER_RETRY_LIMIT": ("ci-failed", "human", "stop"),
    "RUNNER_CANCELLED": ("ci-failed", "agent", "rerun-ci"),
    "CODE_FIX_LIMIT": ("ci-failed", "human", "stop"),
    "CODE_FAILED": ("ci-failed", "agent", "fix-and-resubmit"),
    "NO_CI": ("blocked", "human", "stop"),
    "CI_PENDING": ("submitted", "ci", "wait"),
    "AWAIT_APPROVAL": ("awaiting-approval", "human", "approve"),
}
CLEANUP_EVENT_REASONS = frozenset({
    "OK", "DRY_RUN", "PR_NOT_MERGED", "NO_PR", "UNPUSHED_COMMITS", "WORKTREE_IN_USE",
    "PROTECTED_WORKTREE", "DIRTY_WORKTREE", "KEEP_FILES", "SWITCH_DISABLED", "BASE_MISSING",
    "WORKTREE_REMOVE_FAILED", "SWITCH_FAILED", "BRANCH_DELETE_FAILED", "BASE_PULL_FAILED",
})
STATUSES = frozenset(OUTCOMES)
REASON_CODES = (frozenset(reason for reason, _, _ in OUTCOMES.values()) | PREFLIGHT_REASONS.keys()
                | _STATUS_ROWS.keys() | CLEANUP_EVENT_REASONS
                | {"READY_TO_MERGE", "REVIEW_CHANGES_REQUESTED", "CLEANUP_ERROR", "HUMAN_APPLY_ONLY", "TARGET_NOT_CLEANED"})
NEXT_ACTORS = (frozenset(actor for _, actor, _ in OUTCOMES.values()) | {actor for actor, _ in PREFLIGHT_REASONS.values()}
               | {actor for _, actor, _ in _STATUS_ROWS.values()} | {"server"})
NEXT_ACTIONS = (frozenset(action for _, _, action in OUTCOMES.values()) | {action for _, action in PREFLIGHT_REASONS.values()}
                | {action for _, _, action in _STATUS_ROWS.values()})


def _owner_logins(owners: Collection[str]) -> set[str]:
    """承認者と突き合わせられる持ち主（個人）のログイン。team（`@org/team`）とメールは含めない。"""
    return {o[1:].casefold() for o in owners if o.startswith("@") and "/" not in o}


def code_owner_approval_missing(owners_by_path: Mapping[str, tuple[str, ...]], approvers: Collection[str]) -> bool:
    """持ち主のいる変更パスに、承認が足りないと確定できるものがあるか。"""
    approved = {login.casefold() for login in approvers}
    for owners in owners_by_path.values():
        if not owners:
            continue
        users = _owner_logins(owners)
        if approved & users:
            continue
        # team・メールの持ち主は承認者と突き合わせられない。誰の承認も無いときだけ未承認と確定する。
        if not approved or all(o.startswith("@") and "/" not in o for o in owners):
            return True
    return False


def code_owner_approval_state(
    owners_by_path: Mapping[str, tuple[str, ...]], approvers: Collection[str], head_approvers: Collection[str],
) -> str:
    """satisfied: 持ち主本人の現 HEAD への承認を全パスで照合できた / missing: 承認の不足が確定 / unconfirmed: どちらでもない。"""
    head = {login.casefold() for login in head_approvers}
    if all(not owners or head & _owner_logins(owners) for owners in owners_by_path.values()):
        return "satisfied"
    return "missing" if code_owner_approval_missing(owners_by_path, approvers) else "unconfirmed"


def evaluate_strict_review(*, review_decision: str, merge_state: str, is_draft: bool, owner_approval: str) -> bool:
    """strict の CI 緑の PR が承認待ちか。確定できなければ FlowError（承認もマージ可も案内しない）。

    承認数 0 + Code Owner 必須の ruleset は、承認待ちでも reviewDecision が空のままになる。承認待ちは GitHub の BLOCKED、
    承認不要は GitHub のマージ可能な状態と、それぞれ承認側の根拠がそろう場合だけ。変更要求は呼び出し側が停止させる。
    """
    if is_draft or merge_state == "DRAFT":
        raise FlowError("PR が Draft のため、承認もマージ可も案内できません")
    if review_decision == "CHANGES_REQUESTED":
        return False
    if merge_state == "BLOCKED" and (
            review_decision == "REVIEW_REQUIRED" or (review_decision == "" and owner_approval == "missing")):
        return True
    if merge_state in {"CLEAN", "HAS_HOOKS", "UNSTABLE"} and (
            review_decision == "APPROVED" or (review_decision == "" and owner_approval == "satisfied")):
        return False
    raise FlowError(
        "承認の要否を確定できません（検証未確定）。承認は依頼せず、少し待って status を再実行してください: "
        f"mergeStateStatus={merge_state} reviewDecision={review_decision or 'なし'} Code Owner の承認={owner_approval}")


def evaluate_approve_gate(
    *, pr_state, sha_match, base_up_to_date, required_ci, review_decision, awaiting_approval, expected_sha_source,
) -> dict:
    return {
        "pr_state": pr_state, "sha_match": sha_match, "base_up_to_date": base_up_to_date,
        "required_ci": required_ci, "review_decision": review_decision, "awaiting_approval": awaiting_approval,
        "expected_sha_source": expected_sha_source,
        "ready": (expected_sha_source == "explicit" and pr_state == "open" and sha_match
                  and base_up_to_date and required_ci == "green" and awaiting_approval),
    }


def decide_next(obs) -> tuple[str, str, str, str]:
    state, ci = obs["pr_state"], obs["required_ci"]
    if state == "merged":
        reason = "MERGED_SHA_MATCH" if obs["sha_match"] else "HEAD_MOVED"
    elif state in {"closed", "none"}:
        reason = "PR_CLOSED" if state == "closed" else "NO_PR"
    elif not obs["sha_match"]:
        reason = "PR_SHA_CHANGED"
    elif not obs["base_up_to_date"]:
        reason = "BASE_UPDATE_LIMIT" if obs["base_updates_used"] >= BASE_UPDATE_MAX else "BASE_BEHIND"
    elif ci == "cancelled":
        reason = "RUNNER_RETRY_LIMIT" if obs["reruns_used"] >= RERUN_MAX else "RUNNER_CANCELLED"
    elif ci == "failed":
        reason = "CODE_FIX_LIMIT" if obs["fix_rounds_used"] >= FIX_MAX else "CODE_FAILED"
    elif ci in {"none", "pending"}:
        reason = "NO_CI" if ci == "none" else "CI_PENDING"
    elif ci != "green" or state != "open":
        raise ValueError("未知の PR または CI の観測状態です")
    elif obs["awaiting_approval"] and not obs["approved"]:
        reason = "AWAIT_APPROVAL"
    elif obs["tier"] == "strict":
        if obs.get("auto_merge_enabled", True) is True:
            return "auto-merge-scheduled", "READY_TO_MERGE", "server", "wait"
        return "submitted", "READY_TO_MERGE", "agent", "submit"
    else:
        return "submitted", "READY_TO_MERGE", "agent", "wait"
    status, actor, action = _STATUS_ROWS[reason]
    return status, reason, actor, action


def finalize(result: dict, *, command: str, exit_code: int, default_phase: str = "pr") -> dict:
    default_status = "dry-run" if exit_code == EXIT_OK and result.get("dry_run") else EXIT_STATUSES.get(exit_code, "error")
    status = result.get("status", default_status)
    reason, actor, action = OUTCOMES.get(status, OUTCOMES["error"])
    reason = result.get("reason_code", reason)
    actor, action = PREFLIGHT_REASONS.get(reason, (actor, action))
    return {
        "schema_version": SCHEMA_VERSION, "command": command, "phase": default_phase,
        "status": status, "reason_code": reason, "next_actor": actor, "next_action": action,
        "platform": "unknown", **result,
    }


def error_payload(err: FlowError, *, command: str, phase: str, extra: dict | None = None) -> dict:
    reason = err.code if err.code in REASON_CODES else "ERROR"
    return finalize({**(extra or {}), "status": "error", "reason_code": reason, "message": str(err)},
                    command=command, exit_code=1, default_phase=phase)
