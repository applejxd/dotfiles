"""検問アダプタ。ティアごとの「ローカル検問」を差し替える口。標準ライブラリのみ（merge_gate.py を無改修で import する）。

- `NoneGate`（`gate = "none"`、`fast`）: 保護枝（既定ブランチ・main・master・develop・base）上での直実行を拒否するだけ。
  CI の待ちと HEAD 固定マージは pipeline 側が行う。
- `ThreeColorGate`（`three-color`、`checked`）: 同ディレクトリの `merge_gate.py`（決定論的 3 色信号機）を、
  公開前 `pre-open` と着地前 `pre-merge` の 2 扉で実行する。🔴赤 exit 20 / 🟡黄 exit 10 / 🟢緑 exit 0。
- `CodeownersGate`（`codeowners`、`strict`）: 保護枝・`branch_prefix`・dirty・`.tmp/` 追跡・空差分の拒否、秘密走査
  （gitleaks ＋ 内蔵パターンの二重防御。gitleaks 不在・異常終了は fail-closed で 🔴）、信頼済み base の CODEOWNERS による
  保護パス判定と大文字小文字すり抜けの 🔴停止。マージはサーバ側（Ruleset ＋ Auto-Merge）が行うため pre-merge の検問は持たない。
"""
from __future__ import annotations

import functools
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .codeowners import changed_paths, classify_at
from .common import EXIT_RED, EXIT_YELLOW, FlowError, GitRunner, atomic_write_text, run_git

PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "HEAD"})
PR_JSON_REL = ".tmp/tachy/pr-{number}.json"
BADGES = {0: "🟢 GREEN", EXIT_YELLOW: "🟡 YELLOW", EXIT_RED: "🔴 RED"}


@dataclass(frozen=True)
class GateResult:
    """検問 1 回の結果。exit_code は 0（緑）/ 10（黄）/ 20（赤）。"""

    exit_code: int
    summary: str
    reasons: tuple[str, ...] = ()
    protected_paths: tuple[str, ...] = ()  # codeowners: 変更パスのうち CODEOWNERS の保護パスに当たるもの
    case_evasion: tuple[str, ...] = ()  # codeowners: 大文字小文字すり抜けの候補
    changed_count: int = 0  # codeowners: 変更ファイル数
    red_reasons: tuple[str, ...] = ()
    yellow_reasons: tuple[str, ...] = ()

    @property
    def yellow_only_peer_review(self) -> bool:
        return self.exit_code == EXIT_YELLOW and not self.red_reasons and self.yellow_reasons == ("PEER_REVIEW_REQUIRED",)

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
    base_sha: str = ""  # 照合済みの比較元コミット。あれば可変の追跡 ref（base_ref）を読み直さず、この SHA だけを使う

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


def require_branch_prefix(head: str, prefix: str | None) -> None:
    """設定の branch_prefix があれば、作業ブランチがそれで始まることを強制する（例: `ai/`）。"""
    if prefix and not head.startswith(prefix):
        raise FlowError(f"作業ブランチ '{head}' が設定の branch_prefix '{prefix}' で始まりません。"
                        f"`{prefix}<題>` の作業ブランチを切って実行してください")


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
    red = tuple(str(r) for r in (payload.get("red_reasons") or ()))
    yellow = tuple(str(r) for r in (payload.get("yellow_reasons") or ()))
    summary = str(payload.get("summary_ja") or payload.get("error") or "").strip() or BADGES[code]
    return GateResult(code, summary, red + yellow, red_reasons=red, yellow_reasons=yellow)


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
            published_reasons = tuple(f"PUBLISHED_TEXT:{h}" for h in published)
            return GateResult(EXIT_RED, "公開する PR の題・本文・ブランチ名に秘密らしき文字列があります",
                              result.reasons + published_reasons,
                              red_reasons=result.red_reasons + published_reasons, yellow_reasons=result.yellow_reasons)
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


SecretScanner = Callable[[Path, str, str, str, bool], "tuple[str, str | None]"]
GITLEAKS_CFG_FILES = (".gitleaks.toml", ".gitleaksignore")
_DEFAULT_GITLEAKS_CFG = "[extend]\nuseDefault = true\n"


def _gitleaks_base_cmd(gitleaks_cmd: Sequence[str] | None) -> list[str] | None:
    if gitleaks_cmd is not None:
        return list(gitleaks_cmd)
    found = shutil.which("gitleaks")
    if found:
        return [found]
    if shutil.which("mise"):
        return ["mise", "exec", "--", "gitleaks"]
    return None


def _blob_at(git: GitRunner, root: Path, sha: str, rel: str) -> str | None:
    """base コミットの通常ファイル 1 つの本文。無ければ None。通常のファイルでない（symlink・submodule）・読めないときは FlowError。"""
    tree = git(["ls-tree", "-z", sha, "--", rel], cwd=str(root))
    if tree.returncode != 0:
        raise FlowError(f"base の {rel} を調べられません（gitleaks の設定を固定できないため停止します）")
    entries = [e for e in tree.stdout.split("\0") if e]
    if not entries:
        return None
    meta, _, path = entries[0].partition("\t")
    fields = meta.split()
    if len(entries) != 1 or path != rel or len(fields) != 3 or fields[1] != "blob" or fields[0] not in ("100644", "100755"):
        raise FlowError(f"base の {rel} が通常のファイルではありません（gitleaks の設定として読みません）")
    shown = git(["show", f"{sha}:{rel}"], cwd=str(root))
    if shown.returncode != 0:
        raise FlowError(f"base の {rel} を読めません（gitleaks の設定を固定できないため停止します）")
    return shown.stdout


# マージコミットの diff（各親との差分）も走査する。既定の `git log -p` はマージの diff を出さないので、
# マージコミットにだけ混ぜた秘密（のちの commit で消しても履歴に残る）を見逃してしまう
GITLEAKS_LOG_OPTS = "-m --full-history"


def default_secret_scanner(
    root: Path, merge_base: str, head_sha: str, base_sha: str, touched_cfg: bool = False, *,
    git: GitRunner = run_git, gitleaks_cmd: Sequence[str] | None = None, timeout: float = 120.0,
) -> tuple[str, str | None]:
    """gitleaks を、作業ツリーから隔離して実行する（作業ブランチは設定・除外・行内除外を一切変えられない）。

    - 作業ツリーを持たない一時の bare リポジトリ（オブジェクトは alternates で共有）を作り、`base_sha..head_sha` だけを走査する。
    - 設定は base コミットの `.gitleaks.toml`（無ければ既定ルール）、除外は base コミットの `.gitleaksignore`（あるときだけ）を
      一時ディレクトリへ複写して固定する。`--ignore-gitleaks-allow` で行内の `gitleaks:allow` も無効にする。
    - 環境変数の `GITLEAKS_CONFIG` 系は渡さない。

    戻り値: (clean | leak | scanner_error, 詳細)。gitleaks 不在・異常終了・設定の固定失敗は scanner_error（呼び出し側が 🔴 にする）。
    touched_cfg は互換のために受け取るが、常に base の設定へ固定するので使わない。
    """
    base_cmd = _gitleaks_base_cmd(gitleaks_cmd)
    if base_cmd is None:
        return "scanner_error", "gitleaks が PATH 上に見つかりません"
    common = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=str(root))
    objects = Path(common.stdout.strip()) / "objects" if common.returncode == 0 and common.stdout.strip() else None
    if objects is None or not objects.is_dir():
        return "scanner_error", "リポジトリのオブジェクトの場所を特定できません"
    try:
        cfg_text = _blob_at(git, root, base_sha, ".gitleaks.toml")
        ignore_text = _blob_at(git, root, base_sha, ".gitleaksignore")
    except FlowError as e:
        return "scanner_error", str(e)
    with tempfile.TemporaryDirectory(prefix="tachy-gitleaks-") as tmp:
        scan = Path(tmp) / "scan.git"
        init = git(["init", "--bare", "-q", str(scan)], cwd=tmp)
        if init.returncode != 0:
            return "scanner_error", "隔離した走査用リポジトリを作れません"
        info = scan / "objects" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "alternates").write_text(objects.as_posix() + "\n", encoding="utf-8", newline="\n")
        ref = git(["--git-dir", str(scan), "update-ref", "refs/heads/scan", head_sha], cwd=tmp)
        if ref.returncode != 0:
            return "scanner_error", "隔離した走査用リポジトリへ HEAD を登録できません"
        cfg_path = Path(tmp) / "base-gitleaks.toml"
        cfg_path.write_text(cfg_text if cfg_text and cfg_text.strip() else _DEFAULT_GITLEAKS_CFG, encoding="utf-8", newline="\n")
        ignore_path = Path(tmp) / "base-gitleaksignore"
        ignore_path.write_text(ignore_text or "", encoding="utf-8", newline="\n")
        argv = [*base_cmd, "git", "--no-banner", "--redact", "--ignore-gitleaks-allow", "--config", str(cfg_path),
                "--gitleaks-ignore-path", str(ignore_path), f"--log-opts={GITLEAKS_LOG_OPTS} {base_sha}..{head_sha}", str(scan)]
        env = {k: v for k, v in os.environ.items() if not k.startswith("GITLEAKS_")}
        try:
            proc = subprocess.run(argv, cwd=tmp, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return "scanner_error", f"gitleaks 起動失敗: {type(exc).__name__}"
    if proc.returncode == 0:
        return "clean", None
    if proc.returncode == 1:
        return "leak", "gitleaks が秘密候補を検出しました"
    return "scanner_error", f"gitleaks 異常終了 (exit={proc.returncode})"


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def added_lines(diff_text: str, line_type: Any) -> list[Any]:
    """`git diff -U0` の本文から追加行を取り出す（line_type は merge_gate.AddedLine）。パスは表示用なので厳密な引用解除はしない。"""
    out: list[Any] = []
    path, line_no = "", 0
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].strip().strip('"')
            path = "" if name == "/dev/null" else name.removeprefix("b/")
        elif raw.startswith("@@"):
            m = _HUNK_RE.match(raw)
            line_no = int(m.group(1)) if m else 0
        elif raw.startswith("+") and path:
            out.append(line_type(path, line_no, raw[1:]))
            line_no += 1
    return out


# 内蔵パターンで直接読む blob の上限。超える新規 blob は走査しきれないので fail-closed で停止する
BLOB_SCAN_LIMIT = 2 * 1024 * 1024


class CodeownersGate:
    """`strict`: CODEOWNERS 保護パス検知＋秘密走査。マージはサーバ側（Ruleset ＋ Auto-Merge）が制御する。"""

    name = "codeowners"

    def __init__(
        self, *, branch_prefix: str | None = None, git: GitRunner = run_git, secret_scanner: SecretScanner | None = None,
        merge_gate: Any = None, gitleaks_cmd: Sequence[str] | None = None,
    ) -> None:
        self.branch_prefix = branch_prefix
        self.git = git
        self.secret_scanner = secret_scanner or functools.partial(default_secret_scanner, git=git, gitleaks_cmd=gitleaks_cmd)
        self._mg = merge_gate

    @property
    def mg(self) -> Any:
        if self._mg is None:
            self._mg = load_merge_gate()
        return self._mg

    def check_branch(self, *, head: str, base: str, default_branch: str) -> None:
        refuse_protected_head(head, base, default_branch)
        require_branch_prefix(head, self.branch_prefix)

    def _out(self, root: Path, *args: str) -> str:
        res = self.git(list(args), cwd=str(root))
        if res.returncode != 0:
            raise FlowError(f"git {args[0]} に失敗しました（検問を実行できないため停止します）")
        return res.stdout

    def pre_open(self, ctx: GateContext) -> GateResult:
        if ctx.root is None:
            raise FlowError("codeowners 検問は git の作業ツリーで実行してください")
        root = ctx.root
        self.check_branch(head=ctx.head, base=ctx.base, default_branch=ctx.base)  # 保護枝・branch_prefix（base 枝も保護枝）
        if self._out(root, "status", "--porcelain=v1", "-z").strip("\0"):
            raise FlowError("作業ツリーに未コミットの変更または未追跡のファイルがあります。"
                            "コミットしてから実行してください（dirty な状態は検問しません）")
        if self._out(root, "ls-files", "-z", "--", ".tmp").strip("\0"):
            raise FlowError(".tmp/ 配下のファイルが git に追跡されています。公開しないよう追跡から外してください")
        try:
            # 照合済みの明示 SHA があれば、可変の追跡 ref を読み直さない（検問の途中で ref が動いても比較元は変わらない）
            base_sha = ctx.base_sha or self._out(root, "rev-parse", "--verify", f"{ctx.base_ref}^{{commit}}").strip()
            self._out(root, "cat-file", "-e", f"{base_sha}^{{commit}}")
            self._out(root, "cat-file", "-e", f"{ctx.head_sha}^{{commit}}")
            merge_base = self._out(root, "merge-base", base_sha, ctx.head_sha).strip()
        except FlowError:
            raise FlowError(f"base（{ctx.base_ref}）と HEAD の共通の祖先を求められないため停止します") from None
        paths = changed_paths(self.git, str(root), merge_base, ctx.head_sha)
        if not paths:
            raise FlowError("base との差分が空です（push・PR 作成するものがありません）")
        _, cls = classify_at(self.git, str(root), base_sha, paths)

        reasons: list[str] = [f"CASE_EVASION:{p}" for p in cls.case_evasion]
        reasons += self._secret_reasons(ctx, root, base_sha, merge_base, paths)
        if reasons:
            return GateResult(EXIT_RED, "秘密らしき文字列・保護パスの大文字小文字すり抜け・スキャナ異常のいずれかのため停止します",
                              tuple(reasons), cls.protected, cls.case_evasion, len(paths))
        note = f"保護パス {len(cls.protected)} 件（Code Owner の Approve が必要）" if cls.protected else "保護パスなし"
        return GateResult(0, f"変更 {len(paths)} 件 / {note}", (), cls.protected, (), len(paths))

    def _secret_reasons(self, ctx: GateContext, root: Path, base_sha: str, merge_base: str, paths: tuple[str, ...]) -> list[str]:
        """内蔵パターンと gitleaks の二重防御。理由にはルール ID と位置だけを入れ、生の文字列は入れない。"""
        mg = self.mg
        diff = self._out(root, "-c", "core.quotepath=false", "diff", "--no-color", "--no-renames", "-U0", merge_base, ctx.head_sha, "--")
        log = self._out(root, "log", "--format=%an <%ae>%n%cn <%ce>%n%B%x00", f"{base_sha}..{ctx.head_sha}")
        commit_texts = [m for m in log.split("\0") if m.strip()]
        # 最終の差分だけでなく、範囲内の全コミットの差分（マージコミットは各親との差分）も走査する。
        # 途中のコミットで入れて後続のコミットで消した秘密も、push すれば履歴に残るため
        history = self._out(root, "-c", "core.quotepath=false", "log", "-m", "--full-history", "-p", "-U0", "--no-color", "--no-renames",
                            "--format=%x01%H", f"{base_sha}..{ctx.head_sha}", "--")
        lines = added_lines(diff, mg.AddedLine)
        seen = {(a.path, a.line_no, a.text) for a in lines}
        blob_lines, blob_problems = self._new_blob_lines(root, base_sha, ctx.head_sha, mg.AddedLine)
        for a in (*added_lines(history, mg.AddedLine), *blob_lines):
            if (a.path, a.line_no, a.text) not in seen:
                seen.add((a.path, a.line_no, a.text))
                lines.append(a)
        hits, errors = mg.scan_builtin_secrets(
            lines, [*commit_texts, *(t for t in (ctx.title, ctx.body) if t)],
            changed_paths=paths, branch_name=ctx.head)
        reasons = [f"SECRET_BUILTIN:{h}" for h in (*hits, *errors)] + blob_problems
        touched = any(p.lower() in GITLEAKS_CFG_FILES for p in paths)
        try:
            state, detail = self.secret_scanner(root, merge_base, ctx.head_sha, base_sha, touched)
        except Exception as e:  # スキャナの異常は fail-closed（赤）
            state, detail = "scanner_error", f"スキャナの実行中に例外: {type(e).__name__}"
        if state == "leak":
            reasons.append("GITLEAKS_FINDING")
        elif state != "clean":
            reasons.append(f"GITLEAKS_ERROR:{detail or state}（gitleaks を実行できないため fail-closed で停止します）")
        return reasons

    def _new_blob_lines(self, root: Path, base_sha: str, head_sha: str, line_type: Any) -> tuple[list[Any], list[str]]:
        """`base_sha..head_sha` に含まれる新規 blob（途中のコミットで消えたものも）を、diff を経由せず直接読んで行にする。

        `git log -p` / `git diff` は、NUL バイトを含む等でバイナリと判定された blob の中身を出さないため、バイナリを装ったファイルに
        秘密を入れて後続のコミットで消す手口を、diff の走査だけでは見逃す。そこで新規 blob を `cat-file` で読み出す。
        上限（BLOB_SCAN_LIMIT）を超える blob・読めない blob は走査しきれないので、理由として返して fail-closed にする。
        """
        listing = self._out(root, "rev-list", "--objects", "--filter=object:type=blob", f"{base_sha}..{head_sha}")
        lines: list[Any] = []
        problems: list[str] = []
        done: set[str] = set()
        for entry in listing.splitlines():
            oid, _, name = entry.partition(" ")
            if not oid or oid in done:
                continue
            done.add(oid)
            label = name or oid[:12]
            size_res = self.git(["cat-file", "-s", oid], cwd=str(root))
            size = int(size_res.stdout.strip()) if size_res.returncode == 0 and size_res.stdout.strip().isdigit() else -1
            if size < 0:
                problems.append(f"SECRET_SCAN_UNREADABLE:{label}（blob の大きさを取得できないため走査できません）")
                continue
            if size > BLOB_SCAN_LIMIT:
                problems.append(f"SECRET_SCAN_OVERSIZE:{label}（{size} バイトで走査の上限 {BLOB_SCAN_LIMIT} バイトを超えています）")
                continue
            body = self.git(["cat-file", "-p", oid], cwd=str(root))
            if body.returncode != 0:
                problems.append(f"SECRET_SCAN_UNREADABLE:{label}（blob を読めないため走査できません）")
                continue
            for number, text in enumerate(body.stdout.splitlines(), 1):
                lines.append(line_type(label, number, text))
        return lines, problems

    def pre_merge(
        self, ctx: GateContext, number: int, pr: dict[str, Any], repo: dict[str, Any], review_decision: str = "",
    ) -> GateResult:
        # strict のマージは GitHub のサーバ側（Ruleset の Code Owner 承認・必須チェック ＋ Auto-Merge）が制御する。
        # クライアントがマージする経路は持たないので、ローカルの pre-merge 検問は行わない。
        return GateResult(0, "strict は GitHub のサーバ側（Ruleset ＋ Auto-Merge）がマージを制御します（ローカルの pre-merge 検問なし）")


def make_gate(config: Any, git: GitRunner = run_git) -> Gate:
    """設定の gate から検問アダプタを作る。"""
    if config.gate == "three-color":
        return ThreeColorGate()
    if config.gate == "codeowners":
        return CodeownersGate(branch_prefix=getattr(config, "branch_prefix", None), git=git)
    return NoneGate()
