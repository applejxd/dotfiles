"""forge（Gitea・GitHub）を同じ形で扱う client と、接続先（remote）の解決。標準ライブラリのみ。

Gitea と GitHub は、PR・actions/runs・branches・issues の REST がほぼ同形なので、差分（PR の探し方・マージの動詞・
ブランチ削除）だけを `kind` で分ける。GitHub は `gh api` 経由（`gh` の認証をそのまま使う。トークンは扱わない）。
Gitea は `gt api` 経由を既定とし、PAT を直接扱う `Api` との選択は `auth.py` が持つ。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .common import (
    FlowError,
    GitRunner,
    Run,
    message_of,
    parse_runs,
    redact,
    require_branch,
    run_git,
    split_slug,
)
from .pushguard import check_remote_push_urls

PAGE_SIZE = 100
MAX_PAGES = 30
_NODE_ID_RE = re.compile(r"[A-Za-z0-9_=\-]{4,200}")
_OID_RE = re.compile(r"[0-9a-f]{40,64}")
# expectedHeadOid: 予約時点の head がこの SHA でなければ GitHub 側が拒否する（検問・push した先端以外を予約しない）
_AUTOMERGE_MUTATION = (
    "mutation($id: ID!, $headOid: GitObjectID!) { enablePullRequestAutoMerge("
    "input: {pullRequestId: $id, mergeMethod: SQUASH, expectedHeadOid: $headOid}) { pullRequest { number } } }")


class ApiError(FlowError):
    def __init__(self, message: str, *, kind: str, status: int | None = None) -> None:
        super().__init__(message)
        self.kind, self.status = kind, status


class ApiLike(Protocol):
    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]: ...
    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = ...) -> Any: ...


# ---------------------------------------------------------------------------
# GitHub: gh api
# ---------------------------------------------------------------------------

GhRunner = Callable[..., subprocess.CompletedProcess]
_STATUS_RE = re.compile(r"^HTTP/\S+\s+(\d{3})")


def _run_gh(cmd: list[str], *, input: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, input=input, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120, check=False)
    except FileNotFoundError:
        raise FlowError("`gh`（GitHub CLI）が見つかりません。インストールして `gh auth login` してください") from None
    except subprocess.TimeoutExpired:
        raise FlowError("`gh api` が 120 秒以内に終わりませんでした") from None


class GhApi:
    """`gh api -i` の薄いラッパー。Api と同じく HTTP エラーでは例外を投げず (status, data) を返す。トークンは持たない。"""

    token = ""

    def __init__(self, hostname: str = "github.com", *, run: GhRunner = _run_gh) -> None:
        self.hostname = hostname
        self.base_url = f"https://{hostname}"
        self._run = run

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        cmd = ["gh", "api", "-i", "--hostname", self.hostname, "-X", method, path.lstrip("/")]
        data = None
        if body is not None:
            cmd += ["--input", "-"]
            data = json.dumps(body)
        res = self._run(cmd, input=data)
        out = res.stdout or ""
        head, sep, payload = out.replace("\r\n", "\n").partition("\n\n")
        m = _STATUS_RE.match(head)
        if not m:
            raise FlowError(f"{method} {path}: gh api が失敗しました（{(res.stderr or out).strip()[:300]}）")
        status = int(m.group(1))
        payload = payload if sep else ""
        if not payload.strip():
            return status, None
        try:
            return status, json.loads(payload)
        except ValueError:
            return status, payload

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        status, data = self.request(method, path, body)
        if status not in expect:
            raise ApiError(f"{method} {path}: HTTP {status} {message_of(data)}", kind="http", status=status)
        return data


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------

def evaluate_pr_target(
    kind: str, pr: dict[str, Any], expected_base: str, expected_head: str, expected_repo: str,
    *, expected_number: int | None = None, purpose: str = "write",
) -> str | None:
    """PR の照合に成功したら None、失敗したら拒否理由のコードを返す。"""
    if purpose not in ("write", "read"):
        return "purpose"
    number = pr.get("number")
    numbered = isinstance(number, int) and not isinstance(number, bool) and number > 0
    if expected_number is not None and (not numbered or number != expected_number):
        return "number"
    base, head = pr.get("base"), pr.get("head")
    if not isinstance(base, dict) or base.get("ref") != expected_base:
        return "base"
    repo = base.get("repo")
    full = repo.get("full_name") if isinstance(repo, dict) else None
    if not isinstance(full, str) or full.casefold() != expected_repo.casefold():
        return "repo"
    ref = head.get("ref") if isinstance(head, dict) else None
    if ref == expected_head:
        return None
    # Gitea は終了後、作業ブランチが削除されると、この PR 専用の ref を返す。読取時だけ許す。
    if (purpose == "read" and kind == "gitea" and (pr.get("merged") is True or pr.get("state") == "closed")
            and numbered and ref == f"refs/pull/{number}/head"):
        return None
    return "head"


def evaluate_merged_sha(expect_sha: str, actual_sha: Any) -> bool:
    """マージ済みの HEAD が、照合に使う空でない SHA と一致するか。"""
    return bool(expect_sha) and actual_sha == expect_sha


class ForgeClient:
    """kind は "gitea" か "github"。認証と HTTP の差は api に任せる。"""

    def __init__(self, kind: str, api: ApiLike, owner: str, repo: str) -> None:
        if kind not in ("gitea", "github"):
            raise ValueError(kind)
        self.kind, self.api, self.owner, self.repo = kind, api, owner, repo
        self.root = f"/repos/{owner}/{repo}"

    # --- repo / PR ---
    def repo_info(self) -> dict[str, Any]:
        info = self.api.call("GET", self.root, expect=(200,))
        if not isinstance(info, dict):
            raise FlowError("repo の応答が想定外の形です")
        if info.get("default_branch") is not None:
            require_branch(info["default_branch"], "forge が返した default_branch")
        return info

    @staticmethod
    def checked_pr(pr: Any) -> dict[str, Any]:
        """forge が返した PR の head.ref・base.ref がブランチ名として安全な形か検証する（不正なら FlowError）。"""
        if not isinstance(pr, dict):
            raise FlowError("PR の応答が想定外の形です")
        for side in ("head", "base"):
            ref = (pr.get(side) or {}).get("ref") if isinstance(pr.get(side), dict) else None
            if ref is not None:
                require_branch(ref, f"forge が返した PR の {side}.ref")
        return pr

    def get_pr(self, number: int) -> dict[str, Any]:
        return self.checked_pr(self.api.call("GET", f"{self.root}/pulls/{number}", expect=(200,)))

    def require_target(
        self, pr: dict[str, Any], base: str, head: str, *, expected_number: int | None = None, purpose: str = "write",
    ) -> dict[str, Any]:
        """PR が期待した番号・宛先・作業ブランチ・repo と一致しなければ FlowError。"""
        repo = f"{self.owner}/{self.repo}"
        reason = evaluate_pr_target(self.kind, pr, base, head, repo, expected_number=expected_number, purpose=purpose)
        if reason is None:
            return pr
        number = pr.get("number")
        if reason == "purpose":
            raise FlowError(f"PR の照合目的が不正です: {purpose!r}")
        if reason == "number":
            raise FlowError(f"PR 番号が期待と違います（期待: #{expected_number} / 実際: {number!r}）。停止します")
        base_obj, head_obj = pr.get("base"), pr.get("head")
        if reason == "base":
            got = base_obj.get("ref") if isinstance(base_obj, dict) else None
            raise FlowError(f"PR #{number} の宛先が期待と違います（期待: {base} / 実際: {got!r}）。着地しません")
        if reason == "head":
            got = head_obj.get("ref") if isinstance(head_obj, dict) else None
            raise FlowError(f"PR #{number} の作業ブランチが期待と違います（期待: {head} / 実際: {got!r}）。着地しません")
        repo_obj = base_obj.get("repo") if isinstance(base_obj, dict) else None
        full = repo_obj.get("full_name") if isinstance(repo_obj, dict) else None
        raise FlowError(
            f"PR #{number} の宛先 repo を照合できないか、期待と違います"
            f"（期待: {repo} / 実際: {full!r}）。着地しません")

    def verify_pr(
        self, number: int, base: str, head: str, *, require_base_sha: bool = False, purpose: str = "write",
    ) -> dict[str, Any]:
        """PR を取り直し、番号・宛先・作業ブランチ・repo を照合して返す。

        require_base_sha=True（strict の Auto-Merge 予約）は、`base.sha` の欠落・空・非文字列も fail-closed で拒否する
        （比較元の SHA を照合できない PR は予約しない）。
        """
        pr = self.require_target(self.get_pr(number), base, head, expected_number=number, purpose=purpose)
        if require_base_sha:
            base_obj = pr.get("base")
            sha = base_obj.get("sha") if isinstance(base_obj, dict) else None
            if not isinstance(sha, str) or not _OID_RE.fullmatch(sha.lower()):
                raise FlowError(f"PR #{number} の base.sha を取得できない（欠落・空・不正）ため、比較元を照合できず停止します")
        return pr

    def find_pr(self, head: str, base: str, *, state: str = "open") -> dict[str, Any] | None:
        """head ブランチの PR を 1 件返す（無ければ None）。state は open / all。"""
        purpose = "read" if state == "all" else "write"
        if self.kind == "gitea":
            status, data = self.api.request(
                "GET", f"{self.root}/pulls/{urllib.parse.quote(base, safe='')}/{urllib.parse.quote(head, safe='')}")
            if status == 200 and isinstance(data, dict):
                if state == "open" and data.get("state") != "open":
                    return None
                return self.require_target(self.checked_pr(data), base, head, purpose=purpose)
            if status == 404:
                return None
            raise FlowError(f"PR の取得に失敗: HTTP {status} {message_of(data)}")
        q = urllib.parse.quote(f"{self.owner}:{head}", safe="")
        status, data = self.api.request("GET", f"{self.root}/pulls?head={q}&state={state}&per_page=30")
        if status != 200 or not isinstance(data, list):
            raise FlowError(f"PR の取得に失敗: HTTP {status} {message_of(data)}")
        for pr in data:  # 新しい順。同じ head から別の base へ出した PR は除く
            if isinstance(pr, dict) and ((pr.get("base") or {}).get("ref") in (None, base)):
                # 一覧の応答には `merged` が無く `merged_at` だけがある（単体の応答には両方ある）
                pr.setdefault("merged", bool(pr.get("merged_at")))
                return self.require_target(self.checked_pr(pr), base, head, purpose=purpose)
        return None

    def create_pr(self, head: str, base: str, title: str, body: str) -> tuple[dict[str, Any], bool]:
        """(PR, 新規作成したか)。同じ head の open な PR があれば再利用する。"""
        status, data = self.api.request("POST", f"{self.root}/pulls",
                                        {"head": head, "base": base, "title": title, "body": body})
        if status == 201 and isinstance(data, dict):
            return self.require_target(self.checked_pr(data), base, head), True
        if status in (409, 422):
            existing = self.find_pr(head, base)
            if existing:
                return existing, False
        raise FlowError(f"PR を作成できません: HTTP {status} {message_of(data)}")

    # --- GitHub: Auto-Merge 予約（GraphQL） ---
    @staticmethod
    def node_id(pr: dict[str, Any]) -> str:
        """PR 応答の GraphQL node ID（`node_id`）。欠落・不正な形なら FlowError（Auto-Merge を予約できない）。"""
        value = pr.get("node_id")
        if not isinstance(value, str) or not _NODE_ID_RE.fullmatch(value):
            raise FlowError(f"PR #{pr.get('number')} の応答に node_id が無い、または不正な形です（Auto-Merge を予約できません）")
        return value

    def enable_github_automerge(self, pr_node_id: str, expected_head_oid: str) -> tuple[str, str]:
        """GraphQL `enablePullRequestAutoMerge`（Squash）で Auto-Merge を予約する。`expectedHeadOid` に検問済みの head を必ず渡す。

        戻り値: (outcome, message)。outcome は enabled / already-enabled（予約済みなので正常）/ failed（理由を message に）。
        HTTP 層のエラー・応答の形の異常は FlowError（呼び出し側が PR 作成後の失敗として報告する）。
        """
        if self.kind != "github":
            raise FlowError("Auto-Merge の GraphQL 予約は GitHub 専用です")
        if not isinstance(pr_node_id, str) or not _NODE_ID_RE.fullmatch(pr_node_id):
            raise FlowError("PR の node_id の形が不正です")
        if not isinstance(expected_head_oid, str) or not _OID_RE.fullmatch(expected_head_oid.lower()):
            raise FlowError("Auto-Merge を予約する head の SHA（expectedHeadOid）の形が不正です")
        status, data = self.api.request("POST", "/graphql", {
            "query": _AUTOMERGE_MUTATION, "variables": {"id": pr_node_id, "headOid": expected_head_oid.lower()}})
        if status != 200 or not isinstance(data, dict):
            raise FlowError(f"Auto-Merge の予約（GraphQL）に失敗: HTTP {status} {message_of(data)}")
        errors = data.get("errors")
        if errors:
            messages = [str(e.get("message", "")) if isinstance(e, dict) else str(e) for e in errors] if isinstance(errors, list) \
                else [str(errors)]
            text = "; ".join(m for m in messages if m)[:300] or "（理由なし）"
            if "already enabled" in text.lower():
                return "already-enabled", text
            return "failed", text
        payload = ((data.get("data") or {}).get("enablePullRequestAutoMerge") or {}) if isinstance(data.get("data"), dict) else {}
        if isinstance(payload, dict) and isinstance(payload.get("pullRequest"), dict):
            return "enabled", ""
        return "failed", "Auto-Merge の予約の応答が想定外の形です"

    # --- GitHub: 対象枝にサーバが実際に効かせている保護（Ruleset 等の実効ルール） ---
    def effective_branch_rules(self, branch: str) -> list[dict[str, Any]]:
        """`GET /repos/{owner}/{repo}/rules/branches/{branch}`（その枝に効いている全 Ruleset のルール）。取得できなければ FlowError。"""
        status, data = self.api.request("GET", f"{self.root}/rules/branches/{urllib.parse.quote(branch, safe='')}")
        if status != 200 or not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise FlowError(f"枝 '{branch}' の実効ルールを取得できません（HTTP {status} {message_of(data)}）。"
                            "サーバ側の保護を確認できないため停止します")
        return data

    # --- bundle（短命の枝にまとめる） ---
    def branch_sha(self, name: str) -> str | None:
        """ブランチの先端コミット（SHA）。ブランチが無ければ None。応答が読めなければ FlowError。"""
        status, data = self.api.request("GET", f"{self.root}/branches/{urllib.parse.quote(name, safe='/')}")
        if status == 404:
            return None
        commit = data.get("commit") if isinstance(data, dict) else None
        sha = (commit.get("id") or commit.get("sha")) if isinstance(commit, dict) else None
        if status != 200 or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40,64}", sha):
            raise FlowError(f"ブランチ '{name}' の先端を取得できません: HTTP {status} {message_of(data)}")
        return sha.lower()

    def branch_exists(self, name: str) -> bool:
        return self.branch_sha(name) is not None

    def ensure_branch(self, name: str, source: str, source_sha: str | None = None) -> bool:
        """name のブランチが無ければ、source の先端から作る。作ったら True、既にあれば False。

        source_sha（検問・設定確認に使った検証済みの SHA）を渡すと、作った枝の先端がそれと一致することを確かめる。
        一致しなければ（検証のあとに source が動いた）作った枝を消して FlowError にする。
        """
        created = self._ensure_branch(name, source, source_sha)
        if source_sha:
            # 作った場合も、競合（既に存在）で作れなかった場合も、先端が検証済みの SHA と一致することを確かめてから進む
            tip = self.branch_sha(name)
            if tip != source_sha.lower():
                if created:
                    # 期待 SHA を条件にできない DELETE は、並行して push された未マージの先端を消しかねない。枝は残して止める
                    raise FlowError(f"bundle '{name}' の作成元（{source}）が、検証した先端（{source_sha[:8]}）から動いたため停止します"
                                    f"（作った枝の先端は {(tip or '不明')[:8]}。並行更新を消さないよう、枝は残します。"
                                    "確認してから手で消してください）")
                raise FlowError(f"bundle '{name}' は既に存在し、先端（{(tip or '不明')[:8]}）が検証した先端（{source_sha[:8]}）と違います。"
                                "停止します（既存の枝は消しません）")
        return created

    def _ensure_branch(self, name: str, source: str, source_sha: str | None) -> bool:
        if self.kind == "gitea":
            status, data = self.api.request(
                "POST", f"{self.root}/branches", {"new_branch_name": name, "old_branch_name": source})
            exists = status == 409
        else:
            sha = source_sha or ""
            if not sha:
                status, data = self.api.request("GET", f"{self.root}/git/ref/heads/{urllib.parse.quote(source, safe='/')}")
                sha = ((data or {}).get("object") or {}).get("sha") if status == 200 and isinstance(data, dict) else ""
                if not sha:
                    raise FlowError(f"ブランチ '{source}' の先端を取得できません: HTTP {status} {message_of(data)}")
            status, data = self.api.request("POST", f"{self.root}/git/refs", {"ref": f"refs/heads/{name}", "sha": sha})
            exists = status == 422 and "already exists" in message_of(data).lower()
        if status == 201:
            return True
        if exists:
            return False
        raise FlowError(f"ブランチ '{name}' を作成できません: HTTP {status} {message_of(data)}")

    def delete_branch(self, name: str) -> bool:
        """name のブランチを消す（いま作った bundle を、使えないと分かったときに戻すため）。消せたら True。"""
        quoted = urllib.parse.quote(name, safe="/")
        path = f"{self.root}/branches/{quoted}" if self.kind == "gitea" else f"{self.root}/git/refs/heads/{quoted}"
        status, _ = self.api.request("DELETE", path)
        return status in (200, 204)

    def update_pr(self, number: int, title: str, body: str) -> None:
        """PR の題と本文を更新する（再利用した PR に、後から足した内容を反映するため）。"""
        status, data = self.api.request("PATCH", f"{self.root}/pulls/{number}", {"title": title, "body": body})
        if status not in (200, 201):
            raise FlowError(f"PR #{number} を更新できません: HTTP {status} {message_of(data)}")

    def prs_into(self, base: str, state: str, *, pages: int = 10) -> tuple[list[dict[str, Any]], bool]:
        """base 向けの PR（新しい順。state は open か merged）と、走査を上限で打ち切ったか。

        Gitea の一覧には base での絞り込みが無いため、新しい順に走査して base で絞る（merged は closed のうち merged のもの）。
        """
        per_page, found, truncated = 50, [], False
        listed = "open" if state == "open" else "closed"
        for page in range(1, pages + 1):
            query = f"state={listed}&base={urllib.parse.quote(base, safe='')}&page={page}&limit={per_page}&per_page={per_page}"
            status, data = self.api.request("GET", f"{self.root}/pulls?{query}")
            if status != 200 or not isinstance(data, list):
                raise FlowError(f"PR の一覧を取得できません: HTTP {status} {message_of(data)}")
            found += [p for p in data if isinstance(p, dict) and (p.get("base") or {}).get("ref") == base
                      and (state == "open" or p.get("merged") or p.get("merged_at"))]
            if not data:
                break
            truncated = page == pages
        return found, truncated

    # --- CI ---
    def pages(
        self, path: str, *, key: str | None = None, what: str, max_pages: int | None = None,
        ident: Callable[[Any], Any] | None = None,
    ) -> list[Any]:
        """一覧 API を全ページ取得する。key があれば応答の `{key: [...]}` の配列を使う。

        fail-closed: ページが進まない（同じ内容の繰り返し）・`total_count` に満たないまま空になる・上限のページ数に達しても続く、
        のどれかなら、一部だけを見て判断しないよう FlowError にする。ident を渡すと、要素の識別子の重複（ページ間の重なり）と、
        ページ間での `total_count` の変動、最終的な件数と `total_count` の不一致も FlowError にする。
        """
        joiner = "&" if "?" in path else "?"
        collected: list[Any] = []
        total: int | None = None
        seen: set[str] = set()
        ids: set[Any] = set()
        max_pages = MAX_PAGES if max_pages is None else max_pages
        for page in range(1, max_pages + 1):
            status, data = self.api.request("GET", f"{path}{joiner}page={page}&limit={PAGE_SIZE}&per_page={PAGE_SIZE}")
            if status != 200:
                old_gitea = what == "actions/runs" and self.kind == "gitea" and status == 404
                hint = "（Gitea 1.24 未満は actions/runs が無い）" if old_gitea else ""
                raise FlowError(f"{what} を取得できません: HTTP {status} {message_of(data)}{hint}")
            if key is not None:
                items = data.get(key) if isinstance(data, dict) else None
                if isinstance(data, dict) and "total_count" in data:
                    if type(data["total_count"]) is not int or data["total_count"] < 0:
                        raise FlowError(f"{what} の total_count が 0 以上の整数ではありません: {data['total_count']!r}")
                    if total is not None and data["total_count"] != total:
                        raise FlowError(
                            f"{what} の total_count がページ間で変わりました（{total} → {data['total_count']}）。取得し直してください")
                    total = data["total_count"]
            else:
                items = data
            if not isinstance(items, list):
                raise FlowError(f"{what} の応答が想定外の形です")
            if not items:
                break
            fingerprint = json.dumps(items, sort_keys=True, default=str)
            if fingerprint in seen:
                raise FlowError(f"{what} のページングが進みません（同じ内容が繰り返されました）")
            seen.add(fingerprint)
            if ident is not None:
                for item in items:
                    item_id = ident(item)
                    if item_id is None:
                        continue  # 識別子の無い要素は、呼び出し側の検証（parse_runs など）が拒否する
                    if item_id in ids:
                        raise FlowError(
                            f"{what} に同じ ID（{item_id}）の行が重複しています（ページの重なり）。一部だけを見て判断しないため停止します")
                    ids.add(item_id)
            collected.extend(items)
            if total is not None and len(collected) >= total:
                break
        else:
            raise FlowError(f"{what} が {max_pages} ページの上限に達しても終わりません（一部だけを見て判断しないため停止します）")
        if total is not None and len(collected) != total:
            raise FlowError(f"{what} の件数が total_count={total} と一致しません（{len(collected)} 件）")
        return collected

    def runs_for(self, sha: str) -> list[Run]:
        """対象 HEAD の全 run（イベントは絞らない・全ページ）。取得できない・形が不正・別 HEAD の run が混じるときは FlowError。"""
        items = self.pages(f"{self.root}/actions/runs?head_sha={sha}", key="workflow_runs", what="actions/runs",
                           ident=lambda r: r.get("id") if isinstance(r, dict) and type(r.get("id")) in (int, str) else None)
        return parse_runs({"workflow_runs": items}, sha)

    _REVIEW_BLOCK = frozenset({"CHANGES_REQUESTED", "REQUEST_CHANGES"})
    _REVIEW_CLEAR = frozenset({"APPROVED", "DISMISSED"})
    _REVIEW_NEUTRAL = frozenset({"COMMENT", "COMMENTED", "PENDING", "REQUEST_REVIEW"})

    def review_decision(self, number: int) -> str:
        """PR のレビュー状態を集約する。いずれかの担当者の最新の状態が変更要求なら CHANGES_REQUESTED（落とさない）。

        返り値: CHANGES_REQUESTED / APPROVED / ""（レビューなし・コメントのみ・取り下げ）。
        fail-closed: 認識できない状態・非 dict の行・担当者を識別できない行・id の無い行があれば FlowError。
        変更要求は、同じ担当者の APPROVED か DISMISSED（または dismissed = true）でだけ解除する。コメント・保留では解除しない。
        """
        reviews = self.pages(f"{self.root}/pulls/{number}/reviews", what="PR のレビュー")
        rows: list[tuple[int, Any, str]] = []
        for i, review in enumerate(reviews):
            if not isinstance(review, dict):
                raise FlowError(f"PR のレビューの {i + 1} 件目が想定外の形です")
            state = review.get("state")
            state = state.upper() if isinstance(state, str) else ""
            if state not in self._REVIEW_BLOCK | self._REVIEW_CLEAR | self._REVIEW_NEUTRAL:
                raise FlowError(f"PR のレビューの {i + 1} 件目の state を認識できません: {review.get('state')!r}（安全側で停止します）")
            rid = review.get("id")
            if type(rid) is not int:
                raise FlowError(f"PR のレビューの {i + 1} 件目に id がありません（順序を決められないため停止します）")
            user = review.get("user")
            who: Any = None
            if isinstance(user, dict):
                if type(user.get("id")) is int:
                    who = ("id", user["id"])
                elif isinstance(user.get("login"), str) and user["login"]:
                    who = ("login", user["login"].casefold())
            if who is None:
                raise FlowError(f"PR のレビューの {i + 1} 件目の担当者（user.id / user.login）を識別できません")
            if review.get("dismissed") is True and state in self._REVIEW_BLOCK:
                state = "DISMISSED"
            rows.append((rid, who, state))
        current: dict[Any, str] = {}
        for _, who, state in sorted(rows, key=lambda r: r[0]):
            if state in self._REVIEW_BLOCK:
                current[who] = "CHANGES_REQUESTED"
            elif state in self._REVIEW_CLEAR:
                current[who] = state
            # コメント・保留・レビュー依頼は、それまでの状態を変えない
        states = set(current.values())
        if "CHANGES_REQUESTED" in states:
            return "CHANGES_REQUESTED"
        return "APPROVED" if "APPROVED" in states else ""

    def poll(
        self, number: int, expect_sha: str = "", *, base: str | None = None, head: str | None = None,
    ) -> Callable[[], tuple[str, list[Run]]]:
        """wait_for_runs に渡す fetch。PR が merged / closed になっていたら PrGone を投げる。

        expect_sha は、いま push した手元の先頭。PR の head がそこに追いつくまでは「反映待ち」の run 1 件（未完了）を返し、
        古い HEAD の run の失敗を今回の結果と取り違えない（push 直後は PR の head が少し遅れうる）。
        追いつく前に head が「遅れていた値」とも expect_sha とも違う値になったら、別の push で動いたと見て、その head を追う。
        """
        waiting = {"on": bool(expect_sha), "lag": ""}

        def fetch() -> tuple[str, list[Run]]:
            # 待機中に宛先が変わっていたら止める。
            pr = (self.verify_pr(number, base, head, purpose="read")
                  if base is not None and head is not None else self.get_pr(number))
            sha = (pr.get("head") or {}).get("sha") or ""
            if pr.get("merged") is True:
                raise PrGone(merged=True, head_sha=sha)
            if pr.get("state") == "closed":
                raise PrGone(merged=False, head_sha=sha)
            if waiting["on"]:
                if sha == expect_sha:
                    waiting["on"] = False  # 追いついた
                else:
                    waiting["lag"] = waiting["lag"] or sha
                    if sha == waiting["lag"]:
                        return expect_sha, [Run(0, "PR の HEAD の反映待ち", "", "queued", None)]
                    waiting["on"] = False  # 別の push で動いた。以後は PR の head をそのまま追う
            return sha, self.runs_for(sha)
        return fetch

    # --- merge ---
    def merge_pinned(self, number: int, sha: str, head: str) -> tuple[str, str]:
        """確認した HEAD を指定して squash マージする。戻り値: (merged | head-moved | failed, メッセージ)。

        マージ後にリモートの作業ブランチを消す操作は、ここでは行わない（head は将来の照合用に受け取るだけ）。
        """
        if self.kind == "gitea":
            status, data = self.api.request(
                "POST", f"{self.root}/pulls/{number}/merge",
                {"Do": "squash", "head_commit_id": sha, "delete_branch_after_merge": True})
        else:
            status, data = self.api.request(
                "PUT", f"{self.root}/pulls/{number}/merge", {"merge_method": "squash", "sha": sha})
        message = message_of(data)
        if status in (200, 204):
            # GitHub の枝削除 API（DELETE git/refs）には期待 SHA を指定する条件が無い。マージ直後に別のコミットが push されていると、
            # 未マージの先端を消してしまうため、ここでは消さない（repo 設定の delete_branch_on_merge か、SHA 照合つきの cleanup に委ねる）
            return "merged", ""
        if status == 409:
            # 409 は、HEAD の不一致だけでなく、マージの競合でも返る。PR の head が実際に変わったときだけ待ち直す
            now = (self.get_pr(number).get("head") or {}).get("sha")
            if now and now != sha:
                return "head-moved", f"HTTP 409 {message}（PR の HEAD が {sha[:8]} から {now[:8]} に変わった）"
        return "failed", f"HTTP {status} {message}"


def valid_check_contexts(value: Any) -> list[str]:
    """必須チェックの一覧から、非空文字列の `context` だけを取り出す（`[{}]`・空文字・非 dict は無効＝空）。"""
    if not isinstance(value, list):
        return []
    return [c["context"] for c in value if isinstance(c, dict) and isinstance(c.get("context"), str) and c["context"].strip()]


def protection_problems(rules: list[dict[str, Any]]) -> list[str]:
    """実効ルールが strict の前提（Code Owner 承認必須の PR・必須チェック 1 件以上・直 push 不可）を満たさない点。空なら満たす。

    直 push の禁止は、`pull_request` ルール（PR 必須）か `non_fast_forward`（強制 push・履歴の書き換え禁止）のどちらかで担保する。
    複数の Ruleset が重なるときは、どれか 1 つでも該当すればサーバ側で効く。
    """
    problems: list[str] = []

    def params(rule: dict[str, Any]) -> dict[str, Any]:
        value = rule.get("parameters")
        return value if isinstance(value, dict) else {}

    pulls = [r for r in rules if r.get("type") == "pull_request"]
    if not pulls:
        problems.append("pull_request ルール（PR 必須）が効いていません")
    elif not any(params(r).get("require_code_owner_review") is True for r in pulls):
        problems.append("pull_request ルールの require_code_owner_review が true ではありません")
    checks = [r for r in rules if r.get("type") == "required_status_checks"]
    if not any(valid_check_contexts(params(r).get("required_status_checks")) for r in checks):
        problems.append("required_status_checks（非空の context を持つ必須チェック 1 件以上）が効いていません")
    if not pulls and not any(r.get("type") == "non_fast_forward" for r in rules):
        problems.append("直 push を禁じるルール（pull_request か non_fast_forward）が効いていません")
    return problems


class PrGone(Exception):
    """待機中に PR が merged / closed になった。"""

    def __init__(self, *, merged: bool, head_sha: str = "") -> None:
        super().__init__("merged" if merged else "closed")
        self.merged = merged
        self.head_sha = head_sha


# ---------------------------------------------------------------------------
# Gitea API
# ---------------------------------------------------------------------------

def _origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    try:
        port = parsed.port or {"http": 80, "https": 443}.get(scheme, 0)
    except ValueError:
        port = -1
    return scheme, (parsed.hostname or "").lower(), port


GtRunner = Callable[..., subprocess.CompletedProcess]
_GT_AUTH_FIELDS = ("host", "user", "active", "credential_available", "credential_store", "git_credential_helper", "method", "error")
_GT_CONNECTION_RE = re.compile(r"cannot reach|timed? ?out|timeout|connection refused|connection reset|no such host", re.IGNORECASE)


def _run_gt(
    cmd: list[str], *, input: str | None = None, env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    child_env = dict(os.environ if env is None else env)
    child_env.update(GITEA_CLI_NO_UPDATE_NOTIFIER="1", GITEA_CLI_COLOR="never", GITEA_CLI_ERROR_FORMAT="json")
    # gt の repo 指定 URL は --host より優先される。tachy が指定したホスト・アカウントだけを使う。
    for name in ("GITEA_TOKEN", "GITEA_CLI_REPO", "GITEA_CLI_USER"):
        child_env.pop(name, None)
    try:
        return subprocess.run(cmd, input=input, env=child_env, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120, check=False)
    except FileNotFoundError:
        raise ApiError("`gt`（gitea-cli）が見つかりません", kind="cli") from None
    except subprocess.TimeoutExpired:
        raise ApiError("`gt` が 120 秒以内に終わりませんでした", kind="connection") from None
    except OSError:
        raise ApiError("`gt` を実行できません", kind="cli") from None


def _gt_instance(url: str) -> tuple[tuple[str, str, int], str] | None:
    try:
        origin, p = _origin(url), urllib.parse.urlparse(url)
    except ValueError:
        return None
    if origin[0] not in ("http", "https") or not origin[1] or origin[2] <= 0 or p.username is not None or p.query or p.fragment:
        return None
    return origin, p.path.rstrip("/")


def _gt_credential_available(row: dict[str, Any]) -> bool:
    return row.get("credential_available") is True and not row.get("error")


def probe_gt_auth(
    base_url: str, *, user: str | None = None, verify: bool = False, run: GtRunner = _run_gt, env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """対象の gt アカウントと認証の可否を返す。認証値や gt の生エラーは持ち出さない。"""
    search_path = None if env is None else env.get("PATH", os.defpath)
    if shutil.which("gt", path=search_path) is None:
        return {"credential_available": False, "error": "gt が未導入です"}
    want = _gt_instance(base_url)
    if want is None:
        return {"credential_available": False, "error": "Gitea の URL が不正です"}
    fields = (*_GT_AUTH_FIELDS, "scopes", "verified") if verify else _GT_AUTH_FIELDS
    cmd = ["gt", "--no-input", "auth", "status", *(["--verify"] if verify else []), "--host", base_url,
           *(["--user", user] if user else []), "--json", ",".join(fields)]
    try:
        res = run(cmd) if env is None else run(cmd, env=env)
        rows = json.loads(res.stdout) if res.returncode == 0 else None
    except (FlowError, ValueError):
        rows = None
    if not isinstance(rows, list):
        return {"credential_available": False, "error": "gt auth status の結果を取得できません"}
    matches = [row for row in rows if isinstance(row, dict)
               and isinstance(row.get("host"), str) and _gt_instance(row["host"]) == want
               and isinstance(row.get("user"), str) and row["user"] and (not user or row["user"] == user)]
    if not matches:
        return {"credential_available": False, "error": "対象の gt アカウントがありません"}
    row = max(matches, key=lambda row: (_gt_credential_available(row), row.get("active") is True))
    info = {k: row[k] for k in _GT_AUTH_FIELDS if k != "error" and k in row and type(row[k]) in (str, bool, type(None))}
    info["host"] = base_url
    info["credential_available"] = _gt_credential_available(row)
    info["error"] = None if info["credential_available"] else "gt の保存済み資格情報を利用できません"
    if verify:
        scopes, verified = row.get("scopes"), row.get("verified")
        info["scopes"] = scopes if isinstance(scopes, list) and all(isinstance(scope, str) for scope in scopes) else None
        info["verified"] = verified if isinstance(verified, bool) else None
    return info


def missing_gt_scopes(scopes: Sequence[str]) -> list[str]:
    """取得済みのスコープから、不足を補える最小スコープを返す。"""
    granted = set(scopes)
    if granted & {"all", "write:all"}:
        return []
    missing = []
    if "write:repository" not in granted:
        missing.append("write:repository")
    if not granted & {"read:user", "write:user"}:
        missing.append("read:user")
    return missing


def _gt_error(stderr: str) -> dict[str, Any]:
    for line in reversed(stderr.splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("error"), dict):
            return value["error"]
    return {}


class GtApi:
    """`gt api -i` を使い、認証値を保持せずに Gitea API を呼ぶ。"""

    token = ""

    def __init__(self, base_url: str, *, user: str | None = None, run: GtRunner = _run_gt) -> None:
        self.base_url = base_url.rstrip("/")
        self.user = user
        self._run = run

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        cmd = ["gt", "--no-input", "--host", self.base_url, *(["--user", self.user] if self.user else []),
               "api", "-i", "-X", method, path.lstrip("/"), *(["--input", "-"] if body is not None else [])]
        res = self._run(cmd, input=json.dumps(body) if body is not None else None)
        # gh と違い、gt はヘッダを標準エラー、API 本文を標準出力に書く。
        stderr = res.stderr or ""
        match = next((found for line in stderr.splitlines() if (found := _STATUS_RE.match(line))), None)
        if match:
            text = res.stdout or ""
            try:
                data = json.loads(text) if text.strip() else None
            except ValueError:
                data = text
            return int(match.group(1)), data
        error = _gt_error(stderr)
        status = error.get("status")
        if type(status) is int:
            return status, {"message": error.get("message")}
        if error.get("kind") == "authentication" or error.get("code") == 4 or res.returncode == 4:
            raise ApiError(f"{method} {path}: gt の認証を利用できません。`gt auth login --host {self.base_url}` を実行してください",
                           kind="auth")
        message = error.get("message")
        if error.get("kind") == "connection" or _GT_CONNECTION_RE.search(message if isinstance(message, str) else stderr):
            raise ApiError(f"{method} {path}: gt は Gitea に接続できません", kind="connection")
        raise ApiError(f"{method} {path}: gt api が失敗しました（exit {res.returncode}）", kind="cli")

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        status, data = self.request(method, path, body)
        if status not in expect:
            raise ApiError(f"{method} {path}: HTTP {status} {message_of(data)}", kind="http", status=status)
        return data


def redact_json(value: Any, secrets: list[str]) -> Any:
    """JSON をデコードしたあとの全文字列（値・キー）から、トークンを伏せ字にする。"""
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, list):
        return [redact_json(v, secrets) for v in value]
    if isinstance(value, dict):
        return {redact(k, secrets) if isinstance(k, str) else k: redact_json(v, secrets) for k, v in value.items()}
    return value


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    """認証ヘッダ付きのリクエストが、別オリジン（scheme・host・port のどれかが違う）やスキームのダウングレードへ
    リダイレクトされたら、辿らず拒否する（PAT を別の相手へ送らない）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(req.full_url) != _origin(urllib.parse.urljoin(req.full_url, newurl)):
            raise FlowError("認証つきのリクエストが別オリジンへリダイレクトされたため拒否しました"
                            f"（{_origin(req.full_url)[1]} → {_origin(urllib.parse.urljoin(req.full_url, newurl))[1]}）")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Api:
    """Gitea API v1 の薄いラッパー。HTTP エラーでは例外を投げず (status, data) を返す。

    応答本文は、受け取った直後（切り詰め・解析・FlowError 化・出力の前）に必ずトークンを伏せ字にする。
    """

    def __init__(self, base_url: str, token: str, *, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(SameOriginRedirect)

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        url = f"{self.base_url}/api/v1{path}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"token {self.token}")
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ApiError(f"{method} {path}: 接続できません（{redact(str(e), [self.token])}）", kind="connection") from None
        if not raw:
            return status, None
        text = redact(raw.decode("utf-8", "replace"), [self.token])
        try:
            # JSON の `\uXXXX` エスケープは生の文字列置換をすり抜け、デコードで復元されうる。復元後の文字列にも必ず適用する
            return status, redact_json(json.loads(text), [self.token])
        except ValueError:
            return status, text

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        status, data = self.request(method, path, body)
        if status not in expect:
            raise ApiError(f"{method} {path}: HTTP {status} {message_of(data)}", kind="http", status=status)
        return data


GITHUB_API_BASE = "https://api.github.com"


class GitHubAppApi:
    """GitHub App の Installation Token（`Authorization: Bearer`）で REST・GraphQL を呼ぶ薄いラッパー。

    Api と同じく HTTP エラーでは例外を投げず (status, data) を返す。`/graphql` だけは `<base>/graphql`、
    それ以外は `<base><path>`（`/repos/...`）へ送る。リダイレクトは同一オリジンだけ（SameOriginRedirect）。
    応答本文は、受け取った直後（切り詰め・解析・FlowError 化・出力の前）と JSON デコード後に必ずトークンを伏せ字にする。
    """

    def __init__(self, token: str, *, base_url: str = GITHUB_API_BASE, timeout: float = 30.0, extra_secrets: tuple[str, ...] = ()) -> None:
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._secrets = [token, *extra_secrets]
        self._opener = urllib.request.build_opener(SameOriginRedirect)

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        url = f"{self.base_url}{path}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        req.add_header("User-Agent", "tachy")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ApiError(f"{method} {path}: 接続できません（{redact(str(e), self._secrets)}）", kind="connection") from None
        if not raw:
            return status, None
        text = redact(raw.decode("utf-8", "replace"), self._secrets)
        try:
            return status, redact_json(json.loads(text), self._secrets)  # `\uXXXX` 経由の復元後にも伏せ字を適用する
        except ValueError:
            return status, text

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        status, data = self.request(method, path, body)
        if status not in expect:
            raise ApiError(f"{method} {path}: HTTP {status} {message_of(data)}", kind="http", status=status)
        return data


# ---------------------------------------------------------------------------
# 接続先の推論（git remote）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RemoteInfo:
    base_url: str
    owner: str
    repo: str


def parse_http_remote(url: str) -> RemoteInfo | None:
    """http(s) の remote URL から (base_url, owner, repo) を取り出す。認証情報は捨てる。ssh 系は None。"""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None
    owner, repo = parts[-2], parts[-1].removesuffix(".git")
    prefix = "/".join(parts[:-2])
    host = parsed.hostname if ":" not in parsed.hostname else f"[{parsed.hostname}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    base = f"{parsed.scheme}://{netloc}" + (f"/{prefix}" if prefix else "")
    return RemoteInfo(base, owner, repo)


_SCP_LIKE_RE = re.compile(r"^(?:([^@/\s]+)@)?(\[[^\]\s]+\]|[^/:\s]+):(?!//)([^/:\s]+)/([^/:\s]+?)(?:\.git)?/?$")


def parse_ssh_remote(url: str) -> tuple[str, str] | None:
    """ssh 系の remote URL から (owner, repo) だけを取り出す。接続先の URL は推論できない（GITEA_URL が要る）。

    受理するのは `ssh://[user@]host[:port]/owner/repo`（IPv6 の `[::1]` を含む）と scp 形式 `[user@]host:owner/repo`。
    相対・絶対のローカルパス、`file://`、Windows のドライブ（`C:foo/bar` のように `user@` なしの 1 文字ホスト）は ssh として扱わない。
    """
    text = url.strip()
    if text.startswith("ssh://"):
        try:
            parsed = urllib.parse.urlparse(text)
            parsed.port  # noqa: B018  不正なポートはここで ValueError
        except ValueError:
            return None
        parts = [p for p in parsed.path.split("/") if p]
        if not parsed.hostname or len(parts) != 2:
            return None
        return parts[0], parts[1].removesuffix(".git")
    m = _SCP_LIKE_RE.fullmatch(text)
    if m and (m.group(1) or len(m.group(2)) > 1):
        return m.group(3), m.group(4)
    return None


def remote_host(url: str) -> str:
    """remote URL のホスト名（http(s)・ssh://・scp 形式）。分からなければ空。"""
    text = url.strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme in ("http", "https", "ssh") and parsed.hostname:
        return parsed.hostname.lower()
    m = _SCP_LIKE_RE.fullmatch(text)
    return m.group(2).strip("[]").lower() if m and (m.group(1) or len(m.group(2)) > 1) else ""


@dataclass
class Target:
    """操作対象の repo。kind は "gitea" か "github"。"""

    base_url: str
    owner: str
    repo: str
    remote: str = "origin"
    cwd: str | None = None
    kind: str = "gitea"

    @property
    def host(self) -> str:
        """設定の照合に使うホスト（ポートがあれば含める。認証情報は含めない）。"""
        netloc = urllib.parse.urlparse(self.base_url).netloc
        return netloc.rsplit("@", 1)[-1].lower()

    @property
    def slugs(self) -> tuple[str, str]:
        """設定（repos.toml）の照合キー。`<host>/<owner>/<repo>` を先、`<owner>/<repo>` を後に返す。"""
        return f"{self.host}/{self.owner}/{self.repo}", f"{self.owner}/{self.repo}"


def detect_forge(
    *, forge: str, url: str | None, remote: str, cwd: str | None, env: dict[str, str] | None = None, git: GitRunner = run_git,
) -> str:
    """forge の種別。auto は origin のホストが github.com なら GitHub、それ以外は Gitea。"""
    env = os.environ if env is None else env
    if forge != "auto":
        return forge
    if (url or env.get("GITEA_URL") or "").strip():
        return "gitea"
    res = git(["remote", "get-url", "--", remote], cwd=cwd)
    return "github" if res.returncode == 0 and remote_host(res.stdout) == "github.com" else "gitea"


def resolve_target(
    kind: str, *, url: str | None, repo: str | None, remote: str, cwd: str | None,
    env: dict[str, str] | None = None, git: GitRunner = run_git,
) -> Target:
    """remote から接続先と owner/repo を決める（`--repo` / `--url` / `GITEA_URL` が優先）。GitHub は github.com 固定。"""
    env = os.environ if env is None else env
    info: RemoteInfo | None = None
    ssh_slug: tuple[str, str] | None = None
    res = git(["remote", "get-url", "--", remote], cwd=cwd)
    if res.returncode == 0:
        info = parse_http_remote(res.stdout)
        if info is None:
            ssh_slug = parse_ssh_remote(res.stdout)
    if repo:
        owner, name = split_slug(repo)
    elif info:
        owner, name = info.owner, info.repo
    elif ssh_slug:
        owner, name = ssh_slug
    else:
        raise FlowError(
            f"リポジトリを特定できません（remote '{remote}' が http(s) でない、または無い）。--repo owner/repo を指定してください")
    if kind == "github":
        return Target("https://github.com", owner, name, remote, cwd, "github")
    base = (url or env.get("GITEA_URL") or "").strip().rstrip("/") or (info.base_url if info else "")
    if not base:
        raise FlowError("Gitea の URL を特定できません。GITEA_URL か --url を指定してください（ssh remote では URL を推論できません）")
    return Target(base, owner, name, remote, cwd, "gitea")


def resolve_create_target(
    *, url: str | None, owner: str | None, name: str | None, remote: str, cwd: str | None,
    env: dict[str, str] | None = None, git: GitRunner = run_git,
) -> Target:
    """`init --create` 用: repo はまだ存在しないので、URL（--url / GITEA_URL / origin の http URL）と名前だけを決める。"""
    env = os.environ if env is None else env
    base = (url or env.get("GITEA_URL") or "").strip().rstrip("/")
    if not base:
        res = git(["remote", "get-url", "--", remote], cwd=cwd)
        info = parse_http_remote(res.stdout) if res.returncode == 0 else None
        base = info.base_url if info else ""
    if not base:
        raise FlowError("Gitea の URL を特定できません。GITEA_URL か --url を指定してください")
    repo_name = name or Path(cwd or os.getcwd()).resolve().name
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", repo_name):
        raise FlowError(f"repo 名が不正です: {repo_name!r}（--name で指定してください）")
    return Target(base, owner or "", repo_name, remote, cwd, "gitea")


def remote_identity(url: str) -> tuple[str, str, str] | None:
    """remote URL から (host, owner, repo)（小文字）を取り出す。http(s)・ssh://・scp 形式。解釈できなければ None。"""
    info = parse_http_remote(url)
    if info is not None:
        host = (urllib.parse.urlparse(info.base_url).hostname or "").lower()
        return host, info.owner.lower(), info.repo.lower()
    slug = parse_ssh_remote(url)
    host = remote_host(url)
    if slug is not None and host:
        return host, slug[0].lower(), slug[1].lower()
    return None


def _http_endpoint(url: str) -> tuple[str, str, int, str, str, str] | None:
    """http(s) の URL から (scheme, host, 正規化したポート, パス接頭辞, owner, repo) を取り出す。http は 80、https は 443 を既定とする。"""
    info = parse_http_remote(url)
    if info is None:
        return None
    parsed = urllib.parse.urlparse(info.base_url)
    port = parsed.port or {"http": 80, "https": 443}[parsed.scheme]
    return parsed.scheme, (parsed.hostname or "").lower(), port, parsed.path.strip("/"), info.owner.lower(), info.repo.lower()


def _describe_endpoint(e: tuple[str, str, int, str, str, str]) -> str:
    return f"{e[0]}://{e[1]}:{e[2]}/{e[3]}/{e[4]}/{e[5]}"


def ensure_remote_matches_target(target: Target, git: GitRunner = run_git) -> None:
    """git の取得元・push 先（remote の URL 全件）と、API の操作先（target）が同じ repo であることを確かめる。違えば FlowError。

    `--repo` / `--url` / `GITEA_URL` / `pushurl` で食い違うと、別の repo の内容を信頼して取得したまま、ここの API で書き込んだり、
    別の宛先へ push したりする。取得 URL と `pushurl` の全件について、scheme（http / https）・host・正規化ポート・
    パス接頭辞・owner・repo（host・owner・repo は大文字小文字を除く）を照合する。
    ssh 系の URL は、ポートとパス接頭辞を API と対応づけられないので
    host・owner・repo だけを照合する。
    """
    fetch = git(["remote", "get-url", "--", target.remote], cwd=target.cwd)
    push = git(["remote", "get-url", "--push", "--all", "--", target.remote], cwd=target.cwd)
    urls = [fetch.stdout.strip(), *(line.strip() for line in push.stdout.splitlines())]
    if fetch.returncode != 0 or push.returncode != 0 or not all(urls):
        raise FlowError(f"remote '{target.remote}' の取得 URL・push URL を取得できないため、取得元と操作先を照合できません")
    want = _http_endpoint(f"{target.base_url.rstrip('/')}/{target.owner}/{target.repo}")
    if want is None:
        raise FlowError(f"API の操作先 URL を解釈できません: {target.base_url!r}")
    for url in dict.fromkeys(urls):
        got = _http_endpoint(url)
        if got is not None:
            same, shown = got == want, _describe_endpoint(got)
        else:
            ident = remote_identity(url)
            if ident is None:
                raise FlowError(
                    f"remote '{target.remote}' の URL を解釈できない（http(s)・ssh 以外）ため、取得元と操作先を照合できません")
            same, shown = ident == (want[1], want[4], want[5]), "/".join(ident)
        if not same:
            raise FlowError(
                f"git の remote '{target.remote}' の URL（{shown}）と API の操作先（{_describe_endpoint(want)}）が"
                "違うため停止します（--repo / --url / pushurl で別の repo・ホスト・ポート・パスを指していないか確認してください）")


def current_branch(cwd: str | None, git: GitRunner = run_git) -> str:
    res = git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
    name = res.stdout.strip()
    if res.returncode != 0 or not name or name == "HEAD":
        raise FlowError("現在のブランチを特定できません（detached HEAD）。--head を指定してください")
    return name


def head_commit_message(cwd: str | None, git: GitRunner = run_git) -> tuple[str, str]:
    subject = git(["log", "-1", "--format=%s"], cwd=cwd).stdout.strip()
    body = git(["log", "-1", "--format=%b"], cwd=cwd).stdout.strip()
    return subject, body


def push_branch(
    target: Target, branch: str, sha: str, env: dict[str, str], secrets: list[str], git: GitRunner = run_git,
    log: Callable[[str], None] = print, *, guard: bool = False,
) -> None:
    """検問済みの SHA を、明示の refspec（`<sha>:refs/heads/<branch>`）で push する。

    可変のブランチ名ではなく SHA を指すので、検問のあとにブランチが動いても、検問していない内容は公開されない。
    guard=True（GitHub App 名義。env の `core.hooksPath` を隔離して共通 pre-push フックを動かさない）のときは、
    そのフックが行う push 先ガード（`pushguard.allow`）を、トークンを渡す前にこのプロセスで直接実行する。
    """
    require_branch(branch)
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise FlowError(f"push する SHA が不正です: {sha!r}")
    if guard:
        check_remote_push_urls(target.remote, git, target.cwd, windows=os.name == "nt")
    # --no-follow-tags: `push.followTags=true` の環境でも、検問していないタグを一緒に送らない
    out = git(["push", "--no-recurse-submodules", "--no-follow-tags", "--set-upstream", "--", target.remote, f"{sha}:refs/heads/{branch}"],
              cwd=target.cwd, env=env)
    if out.returncode != 0:
        raise FlowError("git push に失敗しました: " + redact((out.stderr or out.stdout).strip(), secrets)[-600:])
    log(f"[push] 完了: {target.remote}/{branch}（{sha[:8]}）")


def remote_branch_sha(
    target: Target, branch: str, env: dict[str, str], secrets: list[str], git: GitRunner = run_git,
) -> str | None:
    """リモートのブランチの現在の SHA（無ければ None）。`--no-push` で、検問済みの SHA と一致するかの照合に使う。"""
    require_branch(branch)
    out = git(["ls-remote", "--", target.remote, f"refs/heads/{branch}"], cwd=target.cwd, env=env)
    if out.returncode != 0:
        raise FlowError("git ls-remote に失敗しました: " + redact((out.stderr or out.stdout).strip(), secrets)[-300:])
    for line in out.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == f"refs/heads/{branch}":
            return sha.strip().lower()
    return None
