"""サーバ側ゲート（Gitea のブランチ保護＋必須チェック＋自動マージ予約）。標準ライブラリのみ。

`fast` ティアの「張れる forge で自動適用（直 push 禁止・必須 CI・0 承認・管理者上書き禁止）」を担う。
必須チェック名は workflow から導出する（matrix は導出できないので `check` を明示させる）。
この CLI が書いた導出名だけを状態ファイルに記録し、後の自動更新で明示設定・他の CI の名前を触らない。
"""
from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

from .common import EXIT_OK, FlowError, GateUnavailable, message_of
from .forge import Target
from .workflow import derive_contexts, fetch_workflows

DEFAULT_STATE_DIR = "~/.config/tachy/state"

REPO_SETTINGS = {
    "allow_merge_commits": False,
    "allow_rebase": False,
    "allow_rebase_explicit": False,
    "allow_squash_merge": True,
    "default_merge_style": "squash",
    "default_delete_branch_after_merge": True,
}


def _state_key(target: Target, branch: str) -> str:
    return f"{target.base_url}/{target.owner}/{target.repo}@{branch}"


def _state_file(target: Target, branch: str, env: dict[str, str] | None = None) -> Path:
    """repo・枝ごとに別ファイル（並行する着地が互いの記録を消さない）。置き場は TACHY_STATE（ディレクトリ）で変えられる。"""
    env = os.environ if env is None else env
    base = Path(env.get("TACHY_STATE") or DEFAULT_STATE_DIR).expanduser()
    digest = hashlib.sha256(_state_key(target, branch).encode("utf-8")).hexdigest()[:24]
    return base / f"{digest}.json"


def load_applied(target: Target, branch: str, env: dict[str, str] | None = None) -> list[str]:
    """この CLI が書き込んだ必須チェック名（導出名）。明示した `--check`・他の CI・由来が分からない名前は含まない。"""
    try:
        data = json.loads(_state_file(target, branch, env).read_text(encoding="utf-8"))
        value = data.get("contexts", []) if data.get("key") == _state_key(target, branch) else []
    except (OSError, ValueError, AttributeError):
        return []
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def save_applied(target: Target, branch: str, contexts: list[str], env: dict[str, str] | None = None) -> None:
    """ベストエフォートで記録する（囲いの中などで書けなくても着地は止めない）。秘密は入れない（チェック名だけ）。"""
    path = _state_file(target, branch, env)
    tmp = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state-", suffix=".tmp")  # 書き手ごとに固有の一時ファイル
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"key": _state_key(target, branch), "contexts": list(contexts)}, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def protection_payload(contexts: list[str]) -> dict[str, Any]:
    return {
        "enable_push": False,
        "enable_push_whitelist": False,
        "enable_status_check": True,
        "status_check_contexts": contexts,
        "required_approvals": 0,
        "block_on_outdated_branch": False,
        "block_admin_merge_override": True,
    }


def differs(existing: dict[str, Any] | None, desired: dict[str, Any]) -> bool:
    """desired の全キーが existing に同値で入っていなければ True（リスト値は順不同で比較）。"""
    if not isinstance(existing, dict):
        return True
    for key, want in desired.items():
        have = existing.get(key)
        if isinstance(want, list):
            if sorted(map(str, have or [])) != sorted(map(str, want)):
                return True
        elif have != want:
            return True
    return False



def schedule_automerge(api: Any, target: Target, number: int) -> str:
    """squash の自動マージを予約する。戻り値: merged / scheduled / already / failed(理由)。"""
    status, data = api.request(
        "POST", f"/repos/{target.owner}/{target.repo}/pulls/{number}/merge",
        {"Do": "squash", "merge_when_checks_succeed": True, "delete_branch_after_merge": True})
    if status in (200, 204):
        return "merged"
    if status == 201:
        return "scheduled"
    message = message_of(data)
    # Gitea の ErrAlreadyScheduledToAutoMerge: "pull request is already scheduled to auto merge when checks succeed"
    if status == 409 and re.search(r"\bis already scheduled to auto merge\b", message, re.IGNORECASE):
        return "already"
    return f"failed(HTTP {status} {message})"


def gate_ok(protection: Any) -> bool:
    """ブランチ保護が「必須チェックを 1 つ以上要求する」形か（CI を待たずにマージされないための条件）。"""
    return (isinstance(protection, dict) and bool(protection.get("enable_status_check"))
            and bool(protection.get("status_check_contexts")))


def _ctx_match(a: str, b: str) -> bool:
    return a == b or fnmatch.fnmatchcase(b, a) or fnmatch.fnmatchcase(a, b)



def apply_protection(
    api: Any, target: Target, *, branch: str | None = None, check: list[str] | None = None, dry_run: bool = False,
    log=print, preserve_stricter: bool = False,
) -> int:
    """保護ブランチ＋必須チェックを冪等に適用する（Gitea）。導出できない・管理者でないときは GateUnavailable。

    preserve_stricter = True（通常の `pr` の自動保護）のときは、書き込む直前に取り直した最新の保護に、承認数などの
    より厳しい要件があれば、何も書かずに GateUnavailable にする（読んだあとに厳格化された場合の弱体化を防ぐ）。
    """
    owner, repo = target.owner, target.repo
    info = api.call("GET", f"/repos/{owner}/{repo}", expect=(200,))
    if isinstance(info, dict) and not (info.get("permissions") or {}).get("admin", True):
        raise GateUnavailable("このトークンのユーザーは対象 repo の管理者権限がありません（ブランチ保護は管理者のみ）")
    branch = branch or info.get("default_branch") or "main"

    if check:
        contexts, how = list(check), "--check 指定"
    else:
        workflows = fetch_workflows(api, owner, repo, branch)
        contexts = derive_contexts(workflows)
        how = "workflow から導出（" + ", ".join(w.file for w in workflows if w.on_pull_request) + "）"
        if not contexts:
            raise GateUnavailable(
                f"ブランチ '{branch}' に pull_request で動く workflow がありません。"
                "必須チェックが無いと CI なしで自動マージされるため、先に .gitea/workflows/ci.yml を "
                f"'{branch}' へ push してから実行してください（保護適用後は直 push できません）"
            )

    desired_repo = dict(REPO_SETTINGS)
    desired_prot = protection_payload(contexts)
    log(f"[protect] {owner}/{repo} branch={branch}")
    log(f"[protect] 必須チェック({how}): " + " | ".join(contexts))

    repo_changed = differs(info, desired_repo)
    status, existing = api.request("GET", f"/repos/{owner}/{repo}/branch_protections/{urllib.parse.quote(branch, safe='')}")
    if status not in (200, 404):
        raise FlowError(f"GET branch_protections/{branch}: HTTP {status} {message_of(existing)}")
    prot_exists = status == 200
    if preserve_stricter and prot_exists:
        _refuse_to_loosen(existing, branch)
    prot_changed = (not prot_exists) or differs(existing, desired_prot)

    if dry_run:
        log(f"[protect] (dry-run) repo 設定: {'変更あり' if repo_changed else '変更なし'} / "
            f"ブランチ保護: {'更新' if prot_exists and prot_changed else '作成' if not prot_exists else '変更なし'}")
        log(json.dumps({"repo": desired_repo, "protection": desired_prot}, ensure_ascii=False, indent=2))
        return EXIT_OK

    if repo_changed:
        api.call("PATCH", f"/repos/{owner}/{repo}", desired_repo, expect=(200,))
    log(f"[protect] repo 設定（squash のみ・マージ後ブランチ削除）: {'適用' if repo_changed else '変更なし'}")

    qb = urllib.parse.quote(branch, safe="")
    if not prot_exists:
        api.call("POST", f"/repos/{owner}/{repo}/branch_protections",
                 {"branch_name": branch, "rule_name": branch, **desired_prot}, expect=(201,))
        log("[protect] ブランチ保護: 作成")
    elif prot_changed:
        api.call("PATCH", f"/repos/{owner}/{repo}/branch_protections/{qb}", desired_prot, expect=(200,))
        log("[protect] ブランチ保護: 更新")
    else:
        log("[protect] ブランチ保護: 変更なし")
    if check:  # 明示した名前は「自動設定」の記録から外す（後の自動更新で触らない）
        save_applied(target, branch, [c for c in load_applied(target, branch) if c not in contexts])
    elif not prot_exists or prot_changed:  # この呼び出しが実際に書いた導出名だけを記録する（変更なしなら由来は不明のまま）
        save_applied(target, branch, contexts)
    return EXIT_OK


def read_protection(api: Any, target: Target, branch: str) -> tuple[str, Any]:
    """(状態, 保護の内容)。状態は gate-ok / weak / none / unreadable。doctor 用（書き込まない）。"""
    status, existing = api.request(
        "GET", f"/repos/{target.owner}/{target.repo}/branch_protections/{urllib.parse.quote(branch, safe='')}")
    if status in (401, 403):
        return "unreadable", None
    if status == 404:
        return "none", None
    if status != 200:
        raise FlowError(f"GET branch_protections/{branch}: HTTP {status} {message_of(existing)}")
    return ("gate-ok" if gate_ok(existing) else "weak"), existing


# protection_payload が設定する値より厳しい（= 書き戻すと弱体化する）既存の保護の項目
_STRICTER_KEYS = ("block_on_outdated_branch", "block_on_rejected_reviews", "block_on_official_review_requests",
                  "dismiss_stale_approvals", "ignore_stale_approvals", "require_signed_commits", "enable_approvals_whitelist")


def stricter_than_payload(existing: Any) -> list[str]:
    """既存の保護の、protection_payload を書くと弱体化してしまう項目（承認数・追従必須・却下ブロックなど）。"""
    if not isinstance(existing, dict):
        return []
    found: list[str] = []
    approvals = existing.get("required_approvals")
    if isinstance(approvals, int) and not isinstance(approvals, bool) and approvals > 0:
        found.append(f"required_approvals={approvals}")
    found += [f"{key}=true" for key in _STRICTER_KEYS if existing.get(key) is True]
    return found


def _refuse_to_loosen(existing: Any, base: str) -> None:
    stricter = stricter_than_payload(existing)
    if stricter:
        raise GateUnavailable(
            f"'{base}' の既存の保護にはより厳しい要件（{', '.join(stricter)}）があり、自動保護で上書きすると弱体化するため、"
            "サーバ側のゲートは使いません（保護の更新は `init` で明示してください）")


def ensure_gate(api: Any, target: Target, base: str, *, log=print) -> None:
    """base に有効な必須チェックの保護が無い（または、この CLI が設定した名前が満たせなくなった）なら、マージ前に直す。

    明示設定・他の CI が設定した名前は、現行 workflow の導出名と違っても触らない（警告だけ）。
    現行 workflow から名前を導出できない場合（matrix・workflow なし）も、既存の設定を信頼する。
    """
    state, existing = read_protection(api, target, base)
    if state == "unreadable":  # 保護の取得は repo 管理者だけ。管理者でないなら、サーバ側のゲートは使えない
        raise GateUnavailable("ブランチ保護を読めません（保護の設定は repo 管理者だけ）")
    if state != "gate-ok":
        _refuse_to_loosen(existing, base)  # 既存の保護（承認数など）を、承認 0 件の保護で上書きして弱体化させない
        log(f"[pr] '{base}' に必須チェックの保護が無いため、先に protect を適用します（CI の緑を待たずにマージされるのを防ぐ）")
        apply_protection(api, target, branch=base, log=log, preserve_stricter=True)
        return
    contexts = list(existing.get("status_check_contexts") or [])
    try:  # 取得に失敗した・matrix で導出できない場合は既存を信頼する。workflow が無いと確認できた場合は「導出名なし」として扱う
        derived: list[str] | None = derive_contexts(fetch_workflows(api, target.owner, target.repo, base))
    except FlowError:
        derived = None
    if derived is None:
        return
    unmatched = [c for c in contexts if not any(_ctx_match(c, d) for d in derived)]
    if not unmatched:
        return
    applied = load_applied(target, base)
    auto = [c for c in unmatched if c in applied]
    manual = [c for c in unmatched if c not in applied]
    if manual and derived:
        log(f"[pr] 必須チェック {', '.join(manual)} は現行の workflow の導出名と異なりますが、明示設定とみなして残します"
            "（CI が緑でも着地できない場合は `init` で導出名に更新）")
    if not auto:
        return
    keep = [c for c in contexts if c not in auto]
    added = [d for d in derived if not any(_ctx_match(c, d) for c in keep)]
    new = keep + added
    if not new:
        raise GateUnavailable(
            f"必須チェック {', '.join(auto)} は現行の workflow が発行しません（pull_request で動く workflow が無い）。"
            f"'{base}' に CI を入れてから実行してください")
    _refuse_to_loosen(existing, base)
    log(f"[pr] 必須チェック {', '.join(auto)} は現行の workflow が発行しないため、張り直します")
    apply_protection(api, target, branch=base, check=new, log=log, preserve_stricter=True)
    save_applied(target, base, [c for c in applied if c in new] + added)
