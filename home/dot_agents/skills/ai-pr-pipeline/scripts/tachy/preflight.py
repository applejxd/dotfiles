"""PR の書き込み前検査。環境と読み取り結果だけから通過・停止を決める。"""
from __future__ import annotations

import shlex
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from urllib.parse import unquote

from .common import FlowError
from .contract import PREFLIGHT_REASONS


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    reason_code: str = "OK"
    message: str = ""


@dataclass(frozen=True)
class Preflight:
    checks: tuple[Check, ...]
    next_command: str | None = None

    @property
    def blocked_reason_code(self) -> str:
        return next((check.reason_code for check in self.checks if check.status == "fail"), "OK")

    @property
    def ok(self) -> bool:
        return self.blocked_reason_code == "OK"

    @property
    def next_actor(self) -> str:
        return PREFLIGHT_REASONS.get(self.blocked_reason_code, ("none", "none"))[0]

    @property
    def next_action(self) -> str:
        return PREFLIGHT_REASONS.get(self.blocked_reason_code, ("none", "none"))[1]

    def to_dict(self) -> dict:
        return {
            "checks": [asdict(check) for check in self.checks], "ok": self.ok,
            "blocked_reason_code": self.blocked_reason_code, "next_actor": self.next_actor,
            "next_action": self.next_action, "next_command": self.next_command,
        }


def run_preflight(
    *, slug: str, env: Mapping[str, str], check_remote: Callable[[], None] | None = None,
    auth_trusted: bool | None = None, is_ancestor: Callable[[], bool] | None = None,
    workflows_changed: Callable[[], bool] | None = None, remote_at_head: Callable[[], bool] | None = None,
    remote: str = "origin", head: str = "", checked_sha: str = "", base: str = "", retry_base: str | None = None,
) -> Preflight:
    """読み取り専用の検査を順に実行し、最初の失敗で後続の読み取りも止める。未指定の検査は未実施。"""
    checks: list[Check] = []

    def fail(name: str, reason: str, message: str, command: str | None = None) -> Preflight:
        return Preflight((*checks, Check(name, "fail", reason, message)), command)

    forbidden = {entry.strip().casefold() for entry in env.get("TACHY_FORBID_REPOS", "").split(",")}
    if unquote(slug).casefold() in forbidden:
        return fail("work_profile", "WORK_PROFILE_FORBIDDEN", f"この環境では {slug} への PR 提出は禁止されています")
    checks.append(Check("work_profile", "pass"))
    # offline では remote の確認自体を試みない。
    sandbox = {env.get(key, "").strip().casefold() for key in ("PIB_SANDBOX", "PI_SANDBOX_ACTIVE")}
    if "offline" in sandbox:
        return fail("sandbox", "SANDBOX_OFFLINE", "オフラインの sandbox では PR を提出できません")
    checks.append(Check("sandbox", "warn", message="sandbox が有効です") if sandbox & {"on", "true", "1"}
                  else Check("sandbox", "pass"))
    if check_remote is not None:
        try:
            check_remote()
        except FlowError as err:
            return fail("remote_matches_target", "REMOTE_MISMATCH", str(err))
        checks.append(Check("remote_matches_target", "pass"))
    if auth_trusted is not None:
        if not auth_trusted:
            return fail("auth_trusted", "AUTH_UNAVAILABLE", "信頼済みの認証を利用できません")
        checks.append(Check("auth_trusted", "pass"))
    if is_ancestor is not None:
        if not is_ancestor():
            return fail("base_up_to_date", "BASE_BEHIND", f"'{head}' に最新の base '{base}' が含まれていません")
        checks.append(Check("base_up_to_date", "pass"))
    if workflows_changed is not None:
        if workflows_changed() and (remote_at_head is None or not remote_at_head()):
            push = shlex.join(["git", "push", remote, f"{checked_sha}:refs/heads/{head}"])
            retry = shlex.join(["tachy", "pr", "--no-push", *(["--remote", remote] if remote != "origin" else []),
                                *(["--base", retry_base] if retry_base else [])])
            return fail("workflows_human_push", "WORKFLOWS_HUMAN_PUSH",
                        ".github/workflows/ の変更は人間が push してから --no-push で再開してください", f"{push} && {retry}")
        checks.append(Check("workflows_human_push", "pass"))
    return Preflight(tuple(checks))
