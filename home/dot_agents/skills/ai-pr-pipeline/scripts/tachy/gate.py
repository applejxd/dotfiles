"""検問アダプタ。ティアごとの「ローカル検問」を差し替える口。標準ライブラリのみ（merge_gate.py を無改修で import する）。

- `NoneGate`（`gate = "none"`、`fast`）: 保護枝（既定ブランチ・main・master・develop・base）上での直実行を拒否するだけ。
  CI の待ちと HEAD 固定マージは pipeline 側が行う。
- `ThreeColorGate`（`three-color`、`checked`）: 同ディレクトリの `merge_gate.py`（決定論的 3 色信号機）を、
  公開前 `pre-open` と着地前 `pre-merge` の 2 扉で実行する。🔴赤 exit 20 / 🟡黄 exit 10 / 🟢緑 exit 0。
- `CodeownersGate`（`codeowners`、`strict`）: 段 3 で実装する差し替え口。いまは呼ばれたら fail-closed で止める。
"""
from __future__ import annotations

import importlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .common import EXIT_RED, EXIT_YELLOW, FlowError, atomic_write_text

PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "HEAD"})
PR_JSON_REL = ".tmp/tachy/pr-{number}.json"
BADGES = {0: "🟢 GREEN", EXIT_YELLOW: "🟡 YELLOW", EXIT_RED: "🔴 RED"}


@dataclass(frozen=True)
class GateResult:
    """検問 1 回の結果。exit_code は 0（緑）/ 10（黄）/ 20（赤）。"""

    exit_code: int
    summary: str
    reasons: tuple[str, ...] = ()

    @property
    def green(self) -> bool:
        return self.exit_code == 0

    @property
    def badge(self) -> str:
        return BADGES.get(self.exit_code, BADGES[EXIT_RED])

    def lines(self) -> list[str]:
        out = [f"[gate] {self.badge}: {self.summary}"]
        out += [f"[gate]   - {r}" for r in self.reasons]
        return out


@dataclass(frozen=True)
class GateContext:
    """検問に渡す入力。root は作業ツリーのルート、head_sha はローカルの先頭（push 前後で同じ値）。"""

    root: Path | None
    head: str
    base: str
    remote: str
    head_sha: str
    require_peer_review: bool = False
    title: str = ""
    body: str = ""
    compare_base: str = ""  # 比較元のブランチ名。空なら base。まだ remote に無い bundle の初回子 PR は作成元の既定の枝
    visibility: str = "unknown"  # repo_info() から導いた private / public / unknown

    @property
    def merge_gate_visibility(self) -> str | None:
        """merge_gate へ明示で渡す可視性。不明（unknown）は渡さない（merge_gate 側が他の根拠と合わせて worst を取る）。"""
        return None if self.visibility == "unknown" else self.visibility

    @property
    def base_ref(self) -> str:
        """merge_gate へ渡す比較元。fetch 済みの追跡 ref を完全修飾で指す（ローカル枝との曖昧さを避ける）。

        merge_gate は、この ref から SHA の解決と期待する base ブランチ名の導出（`refs/remotes/origin/main` → `main`）の
        両方を行うため、SHA そのものは渡せない（pre-merge で base ブランチ名が SHA と比較されて必ず不一致になる）。
        """
        return f"refs/remotes/{self.remote}/{self.compare_base or self.base}"


class Gate(Protocol):
    name: str

    def check_branch(self, *, head: str, base: str, default_branch: str) -> None: ...
    def pre_open(self, ctx: GateContext) -> GateResult: ...
    def pre_merge(self, ctx: GateContext, number: int, pr: dict[str, Any], repo: dict[str, Any], review_decision: str) -> GateResult: ...


def refuse_protected_head(head: str, base: str, default_branch: str) -> None:
    """保護枝（既定ブランチ・main・master・develop・base）上から着地を始めようとしたら拒否する。"""
    if head in PROTECTED_BRANCHES or head in (base, default_branch):
        raise FlowError(
            f"現在のブランチ '{head}' は保護枝です（base '{base}'・既定の枝 '{default_branch}'）。"
            "作業ブランチ（例: ai/<題>）を切って実行してください")


class NoneGate:
    """`fast`: 保護枝上での直実行の拒否だけ。"""

    name = "none"

    def check_branch(self, *, head: str, base: str, default_branch: str) -> None:
        refuse_protected_head(head, base, default_branch)

    def pre_open(self, ctx: GateContext) -> GateResult:
        return GateResult(0, "ローカル検問なし（gate = none）")

    def pre_merge(
        self, ctx: GateContext, number: int, pr: dict[str, Any], repo: dict[str, Any], review_decision: str = "",
    ) -> GateResult:
        return GateResult(0, "ローカル検問なし（gate = none）")


def load_merge_gate() -> Any:
    """同ディレクトリの merge_gate.py を無改修で import する（tachy_cli.py 以外から使われても探せるよう、親ディレクトリを足す）。"""
    here = str(Path(__file__).resolve().parent.parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("merge_gate")


def _result(code: int, payload: dict[str, Any]) -> GateResult:
    if code not in (0, EXIT_YELLOW, EXIT_RED):
        return GateResult(EXIT_RED, f"検問が想定外の終了コード {code} を返したため停止します")
    reasons = tuple(str(r) for r in (*(payload.get("red_reasons") or ()), *(payload.get("yellow_reasons") or ())))
    summary = str(payload.get("summary_ja") or payload.get("error") or "").strip() or BADGES[code]
    return GateResult(code, summary, reasons)


class ThreeColorGate:
    """`checked`: merge_gate.py の 3 色検問（pre-open / pre-merge）。"""

    name = "three-color"

    def __init__(self, merge_gate: Any = None) -> None:
        self._mg = merge_gate

    @property
    def mg(self) -> Any:
        if self._mg is None:
            self._mg = load_merge_gate()
        return self._mg

    def check_branch(self, *, head: str, base: str, default_branch: str) -> None:
        refuse_protected_head(head, base, default_branch)

    def _root(self, ctx: GateContext) -> Path:
        if ctx.root is None:
            raise FlowError("3 色検問は git の作業ツリーで実行してください")
        return ctx.root

    def _published_text_hits(self, ctx: GateContext) -> tuple[str, ...]:
        """これから公開する PR の題・本文・ブランチ名に、内蔵の秘密パターンが無いか走査する（生の文字列は返さない）。"""
        scanner = getattr(self.mg, "scan_builtin_secrets", None) or load_merge_gate().scan_builtin_secrets
        hits, errors = scanner((), [t for t in (ctx.title, ctx.body) if t], branch_name=ctx.head)
        return (*hits, *errors)

    def pre_open(self, ctx: GateContext) -> GateResult:
        try:
            code, payload = self.mg.run_door_check(
                door="pre-open", cwd=self._root(ctx), base_ref=ctx.base_ref, expected_head_sha=ctx.head_sha,
                require_peer_review=ctx.require_peer_review, visibility=ctx.merge_gate_visibility)
            published = self._published_text_hits(ctx)
        except FlowError:
            raise
        except Exception as e:  # 検問の異常は fail-closed（赤）
            return GateResult(EXIT_RED, f"pre-open 検問の実行中に異常が発生したため停止しました: {type(e).__name__}")
        result = _result(code, payload)
        if published:
            return GateResult(EXIT_RED, "公開する PR の題・本文・ブランチ名に秘密らしき文字列があります",
                              (*result.reasons, *(f"PUBLISHED_TEXT:{h}" for h in published)))
        return result

    def pre_merge(
        self, ctx: GateContext, number: int, pr: dict[str, Any], repo: dict[str, Any], review_decision: str = "",
    ) -> GateResult:
        root = self._root(ctx)
        rel = PR_JSON_REL.format(number=number)
        try:
            payload_json = json.dumps(pr_to_gate_json(pr, repo, review_decision), ensure_ascii=False)
            path = root / rel
            tmp_root = (root / ".tmp").resolve()
            path.resolve().relative_to(tmp_root)  # .tmp/ の外へは書かない
            atomic_write_text(path, payload_json, base=root)  # symlink を辿らず、原子的に置き換える
            code, payload = self.mg.run_door_check(
                door="pre-merge", cwd=root, base_ref=ctx.base_ref, expected_head_sha=ctx.head_sha,
                require_peer_review=ctx.require_peer_review, pr_json_path=rel, visibility=ctx.merge_gate_visibility)
        except FlowError:
            raise
        except Exception as e:
            return GateResult(EXIT_RED, f"pre-merge 検問の実行中に異常が発生したため停止しました: {type(e).__name__}")
        return _result(code, payload)


def visibility_of(repo: dict[str, Any]) -> str:
    """forge の repo 応答から可視性を導く。

    visibility が既知の文字列（public / private / internal）ならそれを優先する（GitHub の internal を private に潰さない）。
    無ければ（Gitea など）private の bool から。どちらも無ければ unknown。
    """
    visibility = repo.get("visibility")
    if isinstance(visibility, str) and visibility.strip().lower() in ("private", "public", "internal"):
        return visibility.strip().lower()
    private = repo.get("private")
    if isinstance(private, bool):
        return "private" if private else "public"
    return "unknown"


def pr_to_gate_json(pr: dict[str, Any], repo: dict[str, Any], review_decision: str = "") -> dict[str, Any]:
    """forge の PR 応答を merge_gate.normalize_pr_state が読める形にする（fail-closed。欠落を補完・捏造しない）。

    - head.sha は forge の値だけを使う。欠落・非文字列なら headSha を渡さず、merge_gate が不一致（赤）にする。
    - base.ref が欠落・非文字列なら FlowError（宛先を確かめられない PR は着地させない）。
    - 可視性は repo の応答から。bool / 既知の文字列で取れなければ "unknown"（"private" と決めつけない）。
    - CI は、呼び出し側が「対象 HEAD の全 run が成功」を確認してから pre-merge を呼ぶので success とする。
    - reviewDecision は forge のレビューから集約した値（CHANGES_REQUESTED を落とさない）。
    """
    head = pr.get("head")
    base = pr.get("base")
    base_ref = base.get("ref") if isinstance(base, dict) else None
    if not isinstance(base_ref, str) or not base_ref:
        raise FlowError("PR の base.ref を forge から取得できないため、着地前検問を実行できません")
    out: dict[str, Any] = {
        "state": pr.get("state") if isinstance(pr.get("state"), str) else "",
        "baseRefName": base_ref,
        "ci_status": "success",
        "reviewDecision": review_decision,
    }
    head_sha = head.get("sha") if isinstance(head, dict) else None
    if isinstance(head_sha, str) and head_sha:
        out["headSha"] = head_sha
    if "draft" in pr:
        out["draft"] = pr["draft"]  # bool 以外は merge_gate が型不正として弾く
    if pr.get("mergeable") is not None:
        out["mergeable"] = pr["mergeable"]
    if pr.get("mergeable_state"):
        out["mergeable_state"] = pr["mergeable_state"]
    if isinstance(repo.get("private"), bool):
        out["private"] = repo["private"]
    visibility = repo.get("visibility")
    if isinstance(visibility, str) and visibility.strip().lower() in ("private", "public", "internal"):
        out["visibility"] = visibility.strip().lower()
    if "private" not in out and "visibility" not in out:
        out["visibility"] = "unknown"
    return out


class CodeownersGate:
    """`strict`: CODEOWNERS 保護パス検知＋秘密走査。段 3 で実装する。いまは fail-closed。"""

    name = "codeowners"
    _MESSAGE = "codeowners ゲート（strict ティア）は Phase 3 で実装予定です（いまは使えません。fail-closed で停止します）"

    def check_branch(self, *, head: str, base: str, default_branch: str) -> None:
        raise FlowError(self._MESSAGE)

    def pre_open(self, ctx: GateContext) -> GateResult:
        raise FlowError(self._MESSAGE)

    def pre_merge(
        self, ctx: GateContext, number: int, pr: dict[str, Any], repo: dict[str, Any], review_decision: str = "",
    ) -> GateResult:
        raise FlowError(self._MESSAGE)


def make_gate(config: Any) -> Gate:
    """設定の gate から検問アダプタを作る。"""
    if config.gate == "three-color":
        return ThreeColorGate()
    if config.gate == "codeowners":
        return CodeownersGate()
    return NoneGate()
