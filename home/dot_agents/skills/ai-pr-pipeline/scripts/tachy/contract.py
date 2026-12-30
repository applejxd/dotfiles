"""`tachy pr` の共通 JSON 契約。既存の strict 固有フィールドはそのまま残す。"""
from __future__ import annotations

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
}
PREFLIGHT_REASONS = {
    "WORK_PROFILE_FORBIDDEN": ("human", "stop"),
    "REMOTE_MISMATCH": ("human", "stop"),
    "AUTH_UNAVAILABLE": ("human", "inspect"),
    "BASE_BEHIND": ("agent", "update-base"),
    "WORKFLOWS_HUMAN_PUSH": ("human", "human-push-then-no-push"),
    "SANDBOX_OFFLINE": ("human", "stop"),
}
STATUSES = frozenset(OUTCOMES)
REASON_CODES = frozenset(reason for reason, _, _ in OUTCOMES.values()) | PREFLIGHT_REASONS.keys()
NEXT_ACTORS = frozenset(actor for _, actor, _ in OUTCOMES.values()) | {actor for actor, _ in PREFLIGHT_REASONS.values()}
NEXT_ACTIONS = frozenset(action for _, _, action in OUTCOMES.values()) | {action for _, action in PREFLIGHT_REASONS.values()}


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
