"""forge（Gitea・GitHub）を同じ形で扱う client。run 単位の CI 待ち・ピン留めマージ・後片付けに使う。

Gitea と GitHub は、PR・actions/runs・branches・issues の REST がほぼ同形なので、差分（PR の探し方・マージの動詞・
ブランチ削除）だけを `kind` で分ける。GitHub は `gh api` 経由（`gh` の認証をそのまま使う。トークンは扱わない）。
"""
from __future__ import annotations

import json
import re
import subprocess
import urllib.parse
from collections.abc import Callable
from typing import Any, Protocol

from flow_common import FlowError, Run, parse_runs


class ApiLike(Protocol):
    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]: ...
    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = ...) -> Any: ...


def _message(data: Any) -> str:
    if isinstance(data, dict):
        return str(data.get("message") or data.get("error") or "")[:300]
    if isinstance(data, str):
        return data[:300]
    return ""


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
            raise FlowError(f"{method} {path}: HTTP {status} {_message(data)}")
        return data


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------

class ForgeClient:
    """kind は "gitea" か "github"。API 呼び出しは api（Api または GhApi）に任せる。"""

    def __init__(self, kind: str, api: ApiLike, owner: str, repo: str) -> None:
        if kind not in ("gitea", "github"):
            raise ValueError(kind)
        self.kind, self.api, self.owner, self.repo = kind, api, owner, repo
        self.root = f"/repos/{owner}/{repo}"

    # --- repo / PR ---
    def repo_info(self) -> dict[str, Any]:
        return self.api.call("GET", self.root, expect=(200,))

    def get_pr(self, number: int) -> dict[str, Any]:
        return self.api.call("GET", f"{self.root}/pulls/{number}", expect=(200,))

    def find_pr(self, head: str, base: str, *, state: str = "open") -> dict[str, Any] | None:
        """head ブランチの PR を 1 件返す（無ければ None）。state は open / all。"""
        if self.kind == "gitea":
            status, data = self.api.request(
                "GET", f"{self.root}/pulls/{urllib.parse.quote(base, safe='')}/{urllib.parse.quote(head, safe='')}")
            if status == 200 and isinstance(data, dict):
                if state == "open" and data.get("state") != "open":
                    return None
                return data
            if status == 404:
                return None
            raise FlowError(f"PR の取得に失敗: HTTP {status} {_message(data)}")
        q = urllib.parse.quote(f"{self.owner}:{head}", safe="")
        status, data = self.api.request("GET", f"{self.root}/pulls?head={q}&state={state}&per_page=30")
        if status != 200 or not isinstance(data, list):
            raise FlowError(f"PR の取得に失敗: HTTP {status} {_message(data)}")
        for pr in data:  # 新しい順。同じ head から別の base へ出した PR は除く
            if isinstance(pr, dict) and ((pr.get("base") or {}).get("ref") in (None, base)):
                # 一覧の応答には `merged` が無く `merged_at` だけがある（単体の応答には両方ある）
                pr.setdefault("merged", bool(pr.get("merged_at")))
                return pr
        return None

    def create_pr(self, head: str, base: str, title: str, body: str) -> tuple[dict[str, Any], bool]:
        """(PR, 新規作成したか)。同じ head の open な PR があれば再利用する。"""
        status, data = self.api.request("POST", f"{self.root}/pulls",
                                        {"head": head, "base": base, "title": title, "body": body})
        if status == 201 and isinstance(data, dict):
            return data, True
        if status in (409, 422):
            existing = self.find_pr(head, base)
            if existing:
                return existing, False
        raise FlowError(f"PR を作成できません: HTTP {status} {_message(data)}")

    # --- bundle（短命の枝にまとめる） ---
    def ensure_branch(self, name: str, source: str) -> bool:
        """name のブランチが無ければ、source の先端から作る。作ったら True、既にあれば False。"""
        if self.kind == "gitea":
            status, data = self.api.request(
                "POST", f"{self.root}/branches", {"new_branch_name": name, "old_branch_name": source})
            exists = status == 409
        else:
            status, data = self.api.request("GET", f"{self.root}/git/ref/heads/{urllib.parse.quote(source, safe='/')}")
            sha = ((data or {}).get("object") or {}).get("sha") if status == 200 and isinstance(data, dict) else ""
            if not sha:
                raise FlowError(f"ブランチ '{source}' の先端を取得できません: HTTP {status} {_message(data)}")
            status, data = self.api.request("POST", f"{self.root}/git/refs", {"ref": f"refs/heads/{name}", "sha": sha})
            exists = status == 422 and "already exists" in _message(data).lower()
        if status == 201:
            return True
        if exists:
            return False
        raise FlowError(f"ブランチ '{name}' を作成できません: HTTP {status} {_message(data)}")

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
            raise FlowError(f"PR #{number} を更新できません: HTTP {status} {_message(data)}")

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
                raise FlowError(f"PR の一覧を取得できません: HTTP {status} {_message(data)}")
            found += [p for p in data if isinstance(p, dict) and (p.get("base") or {}).get("ref") == base
                      and (state == "open" or p.get("merged") or p.get("merged_at"))]
            if not data:
                break
            truncated = page == pages
        return found, truncated

    # --- CI ---
    def runs_for(self, sha: str) -> list[Run]:
        """対象 HEAD の全 run（イベントは絞らない）。取得できない（古い Gitea・権限なし）ときは FlowError。"""
        status, data = self.api.request("GET", f"{self.root}/actions/runs?head_sha={sha}&limit=100&per_page=100")
        if status != 200:
            hint = "（Gitea 1.24 未満は actions/runs が無い）" if self.kind == "gitea" and status == 404 else ""
            raise FlowError(f"actions/runs を取得できません: HTTP {status} {_message(data)}{hint}")
        return parse_runs(data)

    def poll(self, number: int, expect_sha: str = "") -> Callable[[], tuple[str, list[Run]]]:
        """wait_for_runs に渡す fetch。PR が merged / closed になっていたら PrGone を投げる。

        expect_sha は、いま push した手元の先頭。PR の head がそこに追いつくまでは「反映待ち」の run 1 件（未完了）を返し、
        古い HEAD の run の失敗を今回の結果と取り違えない（push 直後は PR の head が少し遅れうる）。
        追いつく前に head が「遅れていた値」とも expect_sha とも違う値になったら、別の push で動いたと見て、その head を追う。
        """
        waiting = {"on": bool(expect_sha), "lag": ""}

        def fetch() -> tuple[str, list[Run]]:
            pr = self.get_pr(number)
            if pr.get("merged"):
                raise PrGone(merged=True)
            if pr.get("state") == "closed":
                raise PrGone(merged=False)
            sha = (pr.get("head") or {}).get("sha") or ""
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
        """確認した HEAD を指定して squash マージする。戻り値: (merged | head-moved | failed, メッセージ)。"""
        if self.kind == "gitea":
            status, data = self.api.request(
                "POST", f"{self.root}/pulls/{number}/merge",
                {"Do": "squash", "head_commit_id": sha, "delete_branch_after_merge": True})
        else:
            status, data = self.api.request(
                "PUT", f"{self.root}/pulls/{number}/merge", {"merge_method": "squash", "sha": sha})
        message = _message(data)
        if status in (200, 204):
            if self.kind == "github":  # GitHub は repo 設定を触らず、マージ後に自分で枝を消す（既に無ければ無視）
                self.api.request("DELETE", f"{self.root}/git/refs/heads/{urllib.parse.quote(head, safe='/')}")
            return "merged", ""
        if status == 409:
            # 409 は、HEAD の不一致だけでなく、マージの競合でも返る。PR の head が実際に変わったときだけ待ち直す
            now = (self.get_pr(number).get("head") or {}).get("sha")
            if now and now != sha:
                return "head-moved", f"HTTP 409 {message}（PR の HEAD が {sha[:8]} から {now[:8]} に変わった）"
        return "failed", f"HTTP {status} {message}"


class PrGone(Exception):
    """待機中に PR が merged / closed になった。"""

    def __init__(self, *, merged: bool) -> None:
        super().__init__("merged" if merged else "closed")
        self.merged = merged
