#!/usr/bin/env python3
"""CC Safety Net の利用者ポリシーに既定の片付け案内だけを補う。"""

import json
import sys

RULE_ID = "git.branch-force-delete"
MESSAGE = {
    "reason": (
        "git branch -D はマージを未確認のまま強制削除するため禁止です。"
        "マージ済みの作業ブランチ・worktree は `tachy cleanup --worktrees --dry-run` で対象を確認し、"
        "`tachy cleanup --worktrees` で片付けてください。"
    ),
    "intent": "use_alternative",
}


def add_cleanup_hint(raw: bytes) -> bytes:
    # 既存の安全設定・利用者独自の文言は上書きしない。不正な入力も勝手に修復しない。
    try:
        policy = json.loads(raw.decode("utf-8")) if raw else {"version": 1}
        if not isinstance(policy, dict) or type(policy.get("version")) is not int or policy["version"] != 1:
            return raw
        protection = policy.setdefault("destructive_command_protection", {})
        if not isinstance(protection, dict):
            return raw
        messages = protection.setdefault("messages", {})
        if not isinstance(messages, dict) or RULE_ID in messages:
            return raw
        messages[RULE_ID] = MESSAGE
        return (json.dumps(policy, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    except (ValueError, RecursionError):
        return raw


if __name__ == "__main__":
    sys.stdout.buffer.write(add_cleanup_hint(sys.stdin.buffer.read()))
