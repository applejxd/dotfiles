#!/usr/bin/env python3
"""gitea_flow: 「CI が通った変更だけ取り込む」運用（Gitea・GitHub）を、人手ゼロで回す CLI。

標準ライブラリのみ。AI が repo のディレクトリで次を打つだけで完結する（人間の操作・ブラウザ不要）。

  gitea_flow.py doctor              # 接続・認証・権限の自己診断
  gitea_flow.py create              # （Gitea）repo を作成し、カレントの git repo を初回 push
  gitea_flow.py protect             # （Gitea）保護ブランチ＋必須チェックを冪等に適用（チェック名は workflow から自動導出）
  gitea_flow.py pr --wait 900       # push → PR 作成 → CI が緑になったら squash マージ（→ 結果待ち）
  gitea_flow.py pr --fix            # CI が無い repo に、言語を検出した最小 CI を足してから同じ PR で着地
  gitea_flow.py status              # 現在ブランチの PR と CI の状態
  gitea_flow.py cleanup             # マージ済みの作業ブランチ（と --worktrees で worktree）を消す

`pr` の着地方式（--mode）: server＝保護＋サーバ側の自動マージ予約（Gitea で保護を張れるとき）、
client＝コマンドが対象 HEAD の run の完了を待ち、緑ならその HEAD を指定してマージ（保護を張れない repo・GitHub）。
auto（既定）は server を試み、使えなければ client に切り替える。

接続先とリポジトリは、`origin` の URL から推論する（github.com なら GitHub、それ以外は Gitea）。ssh の remote などで
Gitea の URL を推論できない場合は `GITEA_URL`（または `--url`）と `--repo owner/repo` を渡す。
Gitea のトークンは `GITEA_TOKEN` 環境変数、無ければ `--token-file` / `GITEA_TOKEN_FILE` / `~/.config/gitea-flow/token`。
GitHub は `gh` の認証を使う（トークンは扱わない）。トークンは標準出力・標準エラー・引数・ログのどこにも出さない。

終了コード: 0=成功 / 1=エラー / 2=使い方 / 3=待機タイムアウト / 4=CI 失敗・PR クローズ / 5=CI が無い（run が現れない）
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from flow_bundle import BUNDLE_SETTLE_SEC, build_land_text, bundle_ref, is_bundle_ref
from flow_client import ForgeClient, GhApi, PrGone
from flow_common import (
    EXIT_CI_FAILED,
    EXIT_ERROR,
    EXIT_NO_CI,
    EXIT_OK,
    EXIT_TIMEOUT,
    FlowError,
    GateUnavailable,
    judge_runs,
    wait_for_runs,
)
from flow_fix import ci_missing, detect_stack, render_ci, write_and_commit_ci
from flow_tidy import cleanup

DEFAULT_TOKEN_FILE = "~/.config/gitea-flow/token"
DEFAULT_STATE_DIR = "~/.config/gitea-flow/state"
WORKFLOW_DIRS = (".gitea/workflows", ".github/workflows")


# ---------------------------------------------------------------------------
# 秘密の取り扱い
# ---------------------------------------------------------------------------

def redact(text: str, secrets: list[str]) -> str:
    """ログ・エラー文面からトークン（および派生値）を伏せ字にする。"""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def load_token(token_file: str | None, env: dict[str, str] | None = None) -> tuple[str, str]:
    """(token, source) を返す。見つからなければ FlowError。トークン本体は例外文面に含めない。"""
    env = os.environ if env is None else env
    if env.get("GITEA_TOKEN", "").strip():
        return env["GITEA_TOKEN"].strip(), "env:GITEA_TOKEN"
    path_s = token_file or env.get("GITEA_TOKEN_FILE") or DEFAULT_TOKEN_FILE
    path = Path(path_s).expanduser()
    if not path.is_file():
        raise FlowError(
            f"トークンが見つかりません（GITEA_TOKEN も {path} も無い）。"
            "発行は `mise run nas:gitea-token`（hosts/nas）か、ローカル検証用 Gitea の owner.token を指定してください"
        )
    mode = path.stat().st_mode
    if os.name != "nt" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"[gitea_flow] 警告: {path} の権限が広すぎます（0600 推奨）", file=sys.stderr)
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise FlowError(f"トークンファイルが空です: {path}")
    return token, f"file:{path}"


# ---------------------------------------------------------------------------
# HTTP クライアント
# ---------------------------------------------------------------------------

class Api:
    """Gitea API v1 の薄いラッパー。HTTP エラーでは例外を投げず (status, data) を返す。"""

    def __init__(self, base_url: str, token: str, *, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        url = f"{self.base_url}/api/v1{path}"
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"token {self.token}")
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise FlowError(f"{method} {path}: 接続できません（{redact(str(e), [self.token])}）") from None
        if not raw:
            return status, None
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, raw.decode("utf-8", "replace")

    def call(self, method: str, path: str, body: Any = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> Any:
        status, data = self.request(method, path, body)
        if status not in expect:
            raise FlowError(f"{method} {path}: HTTP {status} {_message(data)}")
        return data


def _message(data: Any) -> str:
    if isinstance(data, dict):
        return str(data.get("message") or data.get("error") or "")[:300]
    if isinstance(data, str):
        return data[:300]
    return ""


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


def split_slug(slug: str) -> tuple[str, str]:
    m = re.fullmatch(r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?", slug.strip())
    if not m:
        raise FlowError(f"--repo は owner/repo 形式で指定してください: {slug!r}")
    return m.group(1), m.group(2)


GitRunner = Callable[..., subprocess.CompletedProcess]


def run_git(args: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=300, check=False,
    )


@dataclass
class Target:
    base_url: str
    owner: str
    repo: str
    remote: str
    cwd: str | None = None


def resolve_target(
    *, url: str | None, repo: str | None, remote: str, cwd: str | None,
    env: dict[str, str] | None = None, git: GitRunner = run_git,
) -> Target:
    env = os.environ if env is None else env
    explicit_url = (url or env.get("GITEA_URL") or "").strip().rstrip("/")
    info: RemoteInfo | None = None
    ssh_slug: tuple[str, str] | None = None
    res = git(["remote", "get-url", remote], cwd=cwd)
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
            f"リポジトリを特定できません（remote '{remote}' が http(s) でない、または無い）。--repo owner/repo を指定してください"
        )
    base = explicit_url or (info.base_url if info else "")
    if not base:
        raise FlowError("Gitea の URL を特定できません。GITEA_URL か --url を指定してください（ssh remote では URL を推論できません）")
    return Target(base, owner, name, remote, cwd)


def resolve_create_target(
    args: argparse.Namespace, env: dict[str, str] | None = None, git: GitRunner = run_git,
) -> Target:
    """create 用: repo はまだ存在しないので、URL だけ（--url / GITEA_URL / origin の http URL）と名前を決める。"""
    env = os.environ if env is None else env
    base = (args.url or env.get("GITEA_URL") or "").strip().rstrip("/")
    if not base:
        res = git(["remote", "get-url", args.remote], cwd=args.cwd)
        info = parse_http_remote(res.stdout) if res.returncode == 0 else None
        base = info.base_url if info else ""
    if not base:
        raise FlowError("Gitea の URL を特定できません。GITEA_URL か --url を指定してください")
    name = args.name or Path(args.cwd or os.getcwd()).resolve().name
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise FlowError(f"repo 名が不正です: {name!r}（--name で指定してください）")
    return Target(base, args.owner or "", name, args.remote, args.cwd)


# ---------------------------------------------------------------------------
# workflow → 必須チェック名の導出
# ---------------------------------------------------------------------------

@dataclass
class JobInfo:
    job_id: str
    name: str
    has_matrix: bool = False


@dataclass
class WorkflowInfo:
    file: str
    name: str | None
    on_pull_request: bool
    jobs: list[JobInfo] = field(default_factory=list)


_KEY_RE = re.compile(r"^(\s*)([A-Za-z0-9_][A-Za-z0-9_.-]*)\s*:\s*(.*?)\s*$")


def _unquote(value: str) -> str:
    value = re.sub(r"\s+#.*$", "", value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _flow_skip(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


_DQ_SIMPLE = {"0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f", "r": "\r",
              "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85", "_": "\xa0", "L": "\u2028", "P": "\u2029"}
_DQ_HEX = {"x": 2, "u": 4, "U": 8}


def _dq_unescape(raw: str) -> str:
    """YAML の二重引用符スカラーのエスケープ（\\x5f・\\u005f・\\_ など）を解く。不正な並びはそのまま残す（例外にしない）。"""
    out: list[str] = []
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch != "\\" or i + 1 >= len(raw):
            out.append(ch)
            i += 1
            continue
        esc = raw[i + 1]
        if esc in _DQ_HEX:
            width = _DQ_HEX[esc]
            digits = raw[i + 2:i + 2 + width]
            try:
                if len(digits) == width and re.fullmatch(r"[0-9A-Fa-f]+", digits):
                    out.append(chr(int(digits, 16)))
                    i += 2 + width
                    continue
            except (ValueError, OverflowError):
                pass
        elif esc in _DQ_SIMPLE:
            out.append(_DQ_SIMPLE[esc])
            i += 2
            continue
        out.append(ch)  # 不正なエスケープは文字どおりに残す
        i += 1
    return "".join(out)


def _flow_scalar(text: str, i: int) -> tuple[str, int]:
    """引用符つき・なしのスカラーを 1 つ読む（引用符内の括弧・カンマ・コロンは構造として扱わない）。"""
    if i < len(text) and text[i] in "\"'":
        quote, i = text[i], i + 1
        buf: list[str] = []
        while i < len(text):
            ch = text[i]
            if quote == "'" and ch == "'" and text[i + 1:i + 2] == "'":  # '' は ' のエスケープ
                buf.append("'")
                i += 2
            elif quote == '"' and ch == "\\" and i + 1 < len(text):
                buf.append(text[i:i + 2])
                i += 2
            elif ch == quote:
                i += 1
                break
            else:
                buf.append(ch)
                i += 1
        raw = "".join(buf)
        return (_dq_unescape(raw) if quote == '"' else raw), i
    start = i
    while i < len(text) and text[i] not in ",]}":
        if text[i] == ":" and (i + 1 >= len(text) or text[i + 1] in " \t,]}[{"):
            break
        i += 1
    return text[start:i].strip(), i


def _flow_value(text: str, i: int) -> tuple[Any, int]:
    """1 行表記（flow style）の YAML を読む。list / dict / str / None を返す。

    壊れた入力でも例外にせず、必ず終了する（各ループは毎回 1 文字以上進め、反復回数にも上限を置く）。
    `[a: b]`（1 組の対応を持つ配列）は YAML どおり `{a: b}` の要素として読む。
    """
    i = _flow_skip(text, i)
    if i >= len(text) or text[i] in ",]}":
        return None, i
    opener = text[i]
    if opener not in "[{":
        return _flow_scalar(text, i)
    items: list[Any] = []
    mapping: dict[str, Any] = {}
    i += 1
    for _ in range(len(text) * 2 + 8):
        i = _flow_skip(text, i)
        if i >= len(text):
            break
        if text[i] in "]}":
            i += 1
            break
        if text[i] == ",":
            i += 1
            continue
        before = i
        if opener == "[":
            value, i = _flow_value(text, i)
            j = _flow_skip(text, i)
            if isinstance(value, str) and j < len(text) and text[j] == ":":  # [a: b] は 1 組の対応
                pair, i = _flow_value(text, j + 1)
                items.append({value: pair})
            else:
                items.append(value)
        else:
            key, i = _flow_scalar(text, i)
            j = _flow_skip(text, i)
            value = None
            if j < len(text) and text[j] == ":":
                value, i = _flow_value(text, j + 1)
            mapping[key] = value
        if i <= before:  # 進まない構造（`:` 単独など）は 1 文字読み捨てて先へ進める
            i = before + 1
    return (items if opener == "[" else mapping), i


def _flow_names(value: str) -> set[str]:
    """`on:` の 1 行表記（scalar / [a, b] / {a: {...}, b}）から、イベント名だけを取り出す。フィルタ内の値は含めない。"""
    parsed, _ = _flow_value(value, 0)
    if isinstance(parsed, dict):
        return {k for k in parsed if k}
    if isinstance(parsed, list):
        return {v for v in parsed if isinstance(v, str) and v}
    return {parsed} if isinstance(parsed, str) and parsed else set()


_BLOCK_ITEM_RE = re.compile(r"""^-\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^']|'')*)'|([A-Za-z_][A-Za-z0-9_]*))\s*(?:#.*)?$""")
_BLOCK_KEY_RE = re.compile(r"""^\s*(?:"((?:[^"\\]|\\.)+)"|'((?:[^']|'')+)'|([A-Za-z_][A-Za-z0-9_.-]*))\s*:(?:\s|$)""")


def _block_scalar(m: re.Match[str]) -> str:
    """ブロック形式の要素・キーの正規表現の結果から、引用を解いた文字列を返す。"""
    double, single, plain = m.groups()
    if double is not None:
        return _dq_unescape(double)
    if single is not None:
        return single.replace("''", "'")
    return plain


def _on_events(lines: list[str]) -> set[str]:
    """トップレベルの `on:` が指すイベント名の集合。コメントと、ネストしたキー・値（branches など）は含めない。"""
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#") or _indent(line) != 0:
            continue
        m = _KEY_RE.match(line)
        if not m or m.group(2) != "on":
            continue
        value = m.group(3).strip()
        if value and not value.startswith("#"):  # on: push / on: [push, pull_request] / on: {pull_request: {...}}
            return _flow_names(re.sub(r"\s+#.*$", "", value) if value[:1] not in "\"'[{" else value)
        events: set[str] = set()
        child_indent: int | None = None
        for nxt in lines[i + 1:]:
            if not nxt.strip() or nxt.lstrip().startswith("#"):
                continue
            ind = _indent(nxt)
            if ind == 0 and not nxt.startswith("-"):  # インデントなしの配列（on:\n- push）は on の子
                break
            if child_indent is None:
                child_indent = ind
            if ind != child_indent:
                continue
            item = _BLOCK_ITEM_RE.match(nxt.strip())
            key = _BLOCK_KEY_RE.match(nxt)
            if item:
                events.add(_block_scalar(item))
            elif key:
                events.add(_block_scalar(key))
        return events
    return set()


def parse_workflow(file: str, text: str) -> WorkflowInfo:
    """YAML パーサ無しで、チェック名の導出に必要な最小情報（name / pull_request / jobs）だけを読む。"""
    lines = text.splitlines()
    name: str | None = None
    jobs_at: int | None = None
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#") or _indent(line) != 0:
            continue
        m = _KEY_RE.match(line)
        if not m:
            continue
        if m.group(2) == "name" and name is None:
            name = _unquote(m.group(3)) or None
        elif m.group(2) == "jobs":
            jobs_at = i
            break
    on_pr = "pull_request" in _on_events(lines)
    jobs: list[JobInfo] = []
    if jobs_at is not None:
        body: list[str] = []
        for line in lines[jobs_at + 1:]:
            if line.strip() and not line.lstrip().startswith("#") and _indent(line) == 0:
                break
            body.append(line)
        meaningful = [ln for ln in body if ln.strip() and not ln.lstrip().startswith("#")]
        if meaningful:
            job_indent = _indent(meaningful[0])
            current: JobInfo | None = None
            prop_indent: int | None = None
            for line in meaningful:
                ind = _indent(line)
                m = _KEY_RE.match(line)
                if ind == job_indent and m:
                    current = JobInfo(job_id=m.group(2), name=m.group(2))
                    jobs.append(current)
                    prop_indent = None
                    continue
                if current is None or ind <= job_indent:
                    continue
                if prop_indent is None:
                    prop_indent = ind
                if m and ind == prop_indent and m.group(2) == "name" and m.group(3):
                    current.name = _unquote(m.group(3)) or current.name
                if m and m.group(2) == "matrix":
                    current.has_matrix = True
    return WorkflowInfo(file=file, name=name, on_pull_request=on_pr, jobs=jobs)


def derive_contexts(workflows: list[WorkflowInfo]) -> list[str]:
    """PR で走る workflow の全 job から必須チェック名（glob）を作る。

    形式は Gitea Actions の `<workflow名> / <job名> (<event>)`。workflow に `name:` が無いと表示名が
    ファイル名由来になり確証が持てないため、その部分だけ `*` にする。matrix 付き job は名前が変わるため
    導出せず、利用者に --check を要求する。
    """
    contexts: list[str] = []
    for wf in workflows:
        if not wf.on_pull_request:
            continue
        for job in wf.jobs:
            if job.has_matrix:
                raise GateUnavailable(
                    f"{wf.file} の job '{job.job_id}' は matrix のためチェック名を自動導出できません。"
                    "--check '<workflow> / <job> (<matrix値>) (pull_request)' を明示してください"
                )
            contexts.append(f"{wf.name or '*'} / {job.name} (pull_request)")
    # 重複除去（順序維持）
    return list(dict.fromkeys(contexts))


def fetch_workflows(api: Api, target: Target, ref: str) -> list[WorkflowInfo]:
    owner, repo = target.owner, target.repo
    q = urllib.parse.quote(ref, safe="")
    for directory in WORKFLOW_DIRS:
        status, entries = api.request("GET", f"/repos/{owner}/{repo}/contents/{directory}?ref={q}")
        if status == 404:
            continue
        if status != 200:
            raise FlowError(f"{directory} を取得できません: HTTP {status} {_message(entries)}")
        if not isinstance(entries, list):
            continue
        result: list[WorkflowInfo] = []
        for entry in entries:
            fname = entry.get("name", "")
            if entry.get("type") != "file" or not fname.endswith((".yml", ".yaml")):
                continue
            path = f"{directory}/{fname}"
            data = api.call("GET", f"/repos/{owner}/{repo}/contents/{path}?ref={q}", expect=(200,))
            text = base64.b64decode(data.get("content", "")).decode("utf-8", "replace")
            result.append(parse_workflow(path, text))
        if result:
            return result
    return []


# ---------------------------------------------------------------------------
# protect
# ---------------------------------------------------------------------------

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
    """repo・枝ごとに別ファイル（並行する着地が互いの記録を消さない）。置き場は GITEA_FLOW_STATE（ディレクトリ）で変えられる。"""
    env = os.environ if env is None else env
    base = Path(env.get("GITEA_FLOW_STATE") or DEFAULT_STATE_DIR).expanduser()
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


def cmd_protect(api: Api, target: Target, args: argparse.Namespace) -> int:
    owner, repo = target.owner, target.repo
    info = api.call("GET", f"/repos/{owner}/{repo}", expect=(200,))
    if isinstance(info, dict) and not (info.get("permissions") or {}).get("admin", True):
        raise GateUnavailable("このトークンのユーザーは対象 repo の管理者権限がありません（ブランチ保護は管理者のみ）")
    branch = args.branch or info.get("default_branch") or "main"

    if args.check:
        contexts, how = list(args.check), "--check 指定"
    else:
        workflows = fetch_workflows(api, target, branch)
        contexts = derive_contexts(workflows)
        how = "workflow から導出（" + ", ".join(w.file for w in workflows if w.on_pull_request) + "）"
        if not contexts:
            raise GateUnavailable(
                f"ブランチ '{branch}' に pull_request で動く workflow がありません。"
                "必須チェックが無いと CI なしで自動マージされるため、先に .gitea/workflows/ci.yml を "
                f"'{branch}' へ push してから実行してください（保護適用後は直 push できません）。"
                "別名のチェックを必須にするなら --check を指定"
            )

    desired_repo = dict(REPO_SETTINGS)
    desired_prot = protection_payload(contexts)
    print(f"[protect] {owner}/{repo} branch={branch}")
    print(f"[protect] 必須チェック({how}): " + " | ".join(contexts))

    repo_changed = differs(info, desired_repo)
    status, existing = api.request("GET", f"/repos/{owner}/{repo}/branch_protections/{urllib.parse.quote(branch, safe='')}")
    if status not in (200, 404):
        raise FlowError(f"GET branch_protections/{branch}: HTTP {status} {_message(existing)}")
    prot_exists = status == 200
    prot_changed = (not prot_exists) or differs(existing, desired_prot)

    if args.dry_run:
        print(f"[protect] (dry-run) repo 設定: {'変更あり' if repo_changed else '変更なし'} / "
              f"ブランチ保護: {'更新' if prot_exists and prot_changed else '作成' if not prot_exists else '変更なし'}")
        print(json.dumps({"repo": desired_repo, "protection": desired_prot}, ensure_ascii=False, indent=2))
        return EXIT_OK

    if repo_changed:
        api.call("PATCH", f"/repos/{owner}/{repo}", desired_repo, expect=(200,))
    print(f"[protect] repo 設定（squash のみ・マージ後ブランチ削除）: {'適用' if repo_changed else '変更なし'}")

    qb = urllib.parse.quote(branch, safe="")
    if not prot_exists:
        api.call("POST", f"/repos/{owner}/{repo}/branch_protections",
                 {"branch_name": branch, "rule_name": branch, **desired_prot}, expect=(201,))
        print("[protect] ブランチ保護: 作成")
    elif prot_changed:
        api.call("PATCH", f"/repos/{owner}/{repo}/branch_protections/{qb}", desired_prot, expect=(200,))
        print("[protect] ブランチ保護: 更新")
    else:
        print("[protect] ブランチ保護: 変更なし")
    if args.check:  # 明示した名前は「自動設定」の記録から外す（後の自動更新で触らない）
        save_applied(target, branch, [c for c in load_applied(target, branch) if c not in contexts])
    elif not prot_exists or prot_changed:  # この呼び出しが実際に書いた導出名だけを記録する（変更なしなら由来は不明のまま）
        save_applied(target, branch, contexts)
    return EXIT_OK


# ---------------------------------------------------------------------------
# pr / status
# ---------------------------------------------------------------------------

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


def git_auth_env(api: Any, target: Target, git: GitRunner = run_git) -> tuple[dict[str, str], list[str]]:
    """git の認証環境と、伏せ字にする値。Gitea の http(s) remote ならトークンを環境変数経由のヘッダで渡す（引数・URL に出さない）。

    GitHub（`gh` の認証）と ssh の remote は、git 自身の認証（credential helper・ssh 鍵）に任せる。
    """
    res = git(["remote", "get-url", target.remote], cwd=target.cwd)
    url = res.stdout.strip() if res.returncode == 0 else ""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    secrets = [api.token] if api.token else []
    if api.token and urllib.parse.urlparse(url).scheme in ("http", "https"):
        user = api.call("GET", "/user", expect=(200,)).get("login", "")
        basic = base64.b64encode(f"{user}:{api.token}".encode()).decode()
        secrets.append(basic)
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = f"http.{api.base_url}/.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {basic}"
    return env, secrets


def push_branch(api: Any, target: Target, branch: str, git: GitRunner = run_git) -> None:
    """ブランチを push する。"""
    env, secrets = git_auth_env(api, target, git)
    out = git(["push", "--set-upstream", target.remote, f"refs/heads/{branch}:refs/heads/{branch}"],
              cwd=target.cwd, env=env)
    if out.returncode != 0:
        raise FlowError("git push に失敗しました: " + redact((out.stderr or out.stdout).strip(), secrets)[-600:])
    print(f"[push] 完了: {target.remote}/{branch}")


def find_or_create_pr(api: Api, target: Target, head: str, base: str, title: str, body: str) -> dict[str, Any]:
    owner, repo = target.owner, target.repo
    status, data = api.request("POST", f"/repos/{owner}/{repo}/pulls",
                               {"head": head, "base": base, "title": title, "body": body})
    if status == 201:
        print(f"[pr] PR 作成: #{data['number']}")
        return data
    if status in (409, 422):
        s2, existing = api.request(
            "GET", f"/repos/{owner}/{repo}/pulls/{urllib.parse.quote(base, safe='')}/{urllib.parse.quote(head, safe='')}")
        if s2 == 200 and isinstance(existing, dict):
            print(f"[pr] 既存の PR を再利用: #{existing['number']}")
            return existing
    raise FlowError(f"PR を作成できません: HTTP {status} {_message(data)}")


def schedule_automerge(api: Api, target: Target, number: int) -> str:
    """squash の自動マージを予約する。戻り値: merged / scheduled / already / failed(理由)。"""
    status, data = api.request(
        "POST", f"/repos/{target.owner}/{target.repo}/pulls/{number}/merge",
        {"Do": "squash", "merge_when_checks_succeed": True, "delete_branch_after_merge": True})
    if status in (200, 204):
        return "merged"
    if status == 201:
        return "scheduled"
    message = _message(data)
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


def ensure_gate(api: Api, target: Target, base: str) -> None:
    """base に有効な必須チェックの保護が無い（または、この CLI が設定した名前が満たせなくなった）なら、マージ前に直す。

    明示設定・他の CI が設定した名前は、現行 workflow の導出名と違っても触らない（警告だけ）。
    現行 workflow から名前を導出できない場合（matrix・workflow なし）も、既存の設定を信頼する。
    """
    status, existing = api.request(
        "GET", f"/repos/{target.owner}/{target.repo}/branch_protections/{urllib.parse.quote(base, safe='')}")
    if status in (401, 403):  # 保護の取得は repo 管理者だけ。管理者でないなら、サーバ側のゲートは使えない
        raise GateUnavailable(f"ブランチ保護を読めません（HTTP {status}。保護の設定は repo 管理者だけ）")
    if status not in (200, 404):
        raise FlowError(f"GET branch_protections/{base}: HTTP {status} {_message(existing)}")
    if not (status == 200 and gate_ok(existing)):
        print(f"[pr] '{base}' に必須チェックの保護が無いため、先に protect を適用します（CI の緑を待たずにマージされるのを防ぐ）")
        cmd_protect(api, target, argparse.Namespace(branch=base, check=None, dry_run=False))
        return
    contexts = list(existing.get("status_check_contexts") or [])
    try:  # 取得に失敗した・matrix で導出できない場合は既存を信頼する。workflow が無いと確認できた場合は「導出名なし」として扱う
        derived: list[str] | None = derive_contexts(fetch_workflows(api, target, base))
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
        print(f"[pr] 必須チェック {', '.join(manual)} は現行の workflow の導出名と異なりますが、明示設定とみなして残します"
              "（CI が緑でも着地できない場合は `protect` で導出名に更新）")
    if not auto:
        return
    keep = [c for c in contexts if c not in auto]
    added = [d for d in derived if not any(_ctx_match(c, d) for c in keep)]
    new = keep + added
    if not new:
        raise GateUnavailable(
            f"必須チェック {', '.join(auto)} は現行の workflow が発行しません（pull_request で動く workflow が無い）。"
            f"'{base}' に CI を入れてから実行してください")
    print(f"[pr] 必須チェック {', '.join(auto)} は現行の workflow が発行しないため、protect で張り直します")
    cmd_protect(api, target, argparse.Namespace(branch=base, check=new, dry_run=False))
    save_applied(target, base, [c for c in applied if c in new] + added)


def pr_state(api: Api, target: Target, number: int) -> tuple[dict[str, Any], dict[str, Any]]:
    pull = api.call("GET", f"/repos/{target.owner}/{target.repo}/pulls/{number}", expect=(200,))
    sha = (pull.get("head") or {}).get("sha", "")
    combined: dict[str, Any] = {}
    if sha:
        status, data = api.request("GET", f"/repos/{target.owner}/{target.repo}/commits/{sha}/status")
        if status == 200 and isinstance(data, dict):
            combined = data
    return pull, combined


def summarize_checks(combined: dict[str, Any]) -> str:
    statuses = combined.get("statuses") or []
    if not statuses:
        return "チェック未報告"
    return ", ".join(f"{s.get('context')}={s.get('status') or s.get('state')}" for s in statuses)


def wait_for_merge(
    api: Api, target: Target, number: int, *, timeout: float, interval: float = 5.0,
    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
    reserved: bool = True,
) -> int:
    deadline = clock() + timeout
    last = ""
    while True:
        pull, combined = pr_state(api, target, number)
        if pull.get("merged"):
            print(f"[pr] マージ完了: #{number}")
            return EXIT_OK
        if pull.get("state") == "closed":
            print(f"[pr] マージされずクローズ: #{number}")
            return EXIT_CI_FAILED
        state = combined.get("state", "")
        summary = summarize_checks(combined)
        if state in ("failure", "error"):
            print(f"[pr] CI 失敗: #{number} {summary}")
            return EXIT_CI_FAILED
        if summary != last:
            print(f"[pr] 待機中: #{number} {summary}")
            last = summary
        if clock() >= deadline:
            tail = "自動マージは予約済みのまま残ります" if reserved else "自動マージは予約していません"
            print(f"[pr] タイムアウト: #{number} 未マージ（{summary}）。{tail}")
            return EXIT_TIMEOUT
        sleep(interval)


def _forge_kind(args: argparse.Namespace) -> str:
    return getattr(args, "forge_kind", "gitea")


def apply_fix(target: Target, kind: str, base: str, head: str, runs_on: str, git: GitRunner = run_git) -> bool:
    """CI（push・pull_request で動く workflow）が作業ツリーに無ければ、言語を検出した最小 CI を 1 コミットで足す。戻り値: 足したか。"""
    top = git(["rev-parse", "--show-toplevel"], cwd=target.cwd).stdout.strip()
    if not top:
        raise FlowError("git の作業ツリーを特定できません（--fix は作業ツリーで実行します）")
    root = Path(top)
    if not ci_missing(root, _on_events):
        return False
    if current_branch(target.cwd, git) != head:
        here = current_branch(target.cwd, git)
        raise FlowError(f"--fix は現在のブランチ（{here}）にコミットを足すため、--head '{head}' と一致させてください")
    stack = detect_stack(root)
    if stack is None:
        raise FlowError("CI が無く、言語も検出できないため最小 CI を作れません（対応: python-uv / python-pip / node / go / rust）。"
                        "検査を持つ CI を手で足してから実行してください")
    rel = write_and_commit_ci(root, kind, render_ci(stack, root, forge=kind, base=base, runs_on=runs_on), git)
    print(f"[fix] CI が無いため最小 CI を追加: {rel}（検出: {stack}, runs-on: {runs_on}）")
    return True


def land_client(
    fc: ForgeClient, number: int, head: str, args: argparse.Namespace, *, expect_sha: str = "",
    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
) -> int:
    """対象 HEAD の run がすべて成功するのを待ち、緑ならその HEAD を指定して squash マージする（保護に頼らない着地）。"""
    total = float(args.wait or 1800.0)
    deadline = clock() + total
    grace = float(getattr(args, "grace", 30.0))
    while True:
        try:
            res = wait_for_runs(fc.poll(number, expect_sha), grace=grace, timeout=max(deadline - clock(), 0.0),
                                interval=args.interval, settle=float(getattr(args, "settle", 3.0)), sleep=sleep, clock=clock)
        except PrGone as gone:
            if gone.merged:
                print(f"[pr] マージ完了: #{number}（待機中に他の手段でマージされた）")
                return EXIT_OK
            print(f"[pr] マージされずクローズ: #{number}")
            return EXIT_CI_FAILED
        if res.state == "ok":
            outcome, message = fc.merge_pinned(number, res.sha, head)
            if outcome == "merged":
                print(f"[pr] マージ完了: #{number}（HEAD {res.sha[:8]} の {res.detail}を確認して squash）")
                return EXIT_OK
            if outcome == "head-moved":
                print(f"[pr] 確認後に HEAD が変わったためマージしません。新しい HEAD で待ち直します（{message}）")
                expect_sha = ""  # 以後は、PR の head をそのまま追う
                continue
            raise FlowError(f"マージできません: {message}。競合・レビュー必須などの設定を確認してください")
        if res.state == "head-moved":
            print(f"[pr] {res.detail}。新しい HEAD で待ち直します")
            expect_sha = ""
            continue
        if res.state == "failed":
            print(f"[pr] CI 失敗: #{number} {res.detail}")
            return EXIT_CI_FAILED
        if res.state == "no-ci":
            print(f"[pr] CI なし: #{number} {res.detail}。CI が緑になってからだけ取り込む運用のためマージしません。"
                  "`pr --fix` で最小 CI を足すか、push・pull_request で動く workflow を足してください")
            return EXIT_NO_CI
        print(f"[pr] タイムアウト: #{number} 未マージ（{res.detail}）。もう一度 `pr` を実行すると同じ PR の続きから待ちます")
        return EXIT_TIMEOUT


def cmd_pr(api: Any, target: Target, args: argparse.Namespace) -> int:
    kind = _forge_kind(args)
    mode = getattr(args, "mode", "auto")
    fc = ForgeClient(kind, api, target.owner, target.repo)
    info = fc.repo_info()
    default_branch = info.get("default_branch") or "main"
    base = args.base or default_branch
    head = args.head or current_branch(target.cwd)
    if head == base:
        raise FlowError(f"現在のブランチが base '{base}' と同じです。作業ブランチ（例: ai/<題>）で実行してください")
    if kind == "github":
        if mode == "server":
            raise FlowError("GitHub は --mode server（保護＋自動マージ予約）に未対応です。--mode client（既定）を使ってください")
        mode = "client"
    if args.no_automerge:
        mode = "none"
    if is_bundle_ref(base):
        # bundle 向け: 保護も自動マージ予約も使わず、CI の完了を待って HEAD を指定して squash する（重い CI は bundle → 既定の枝で 1 回）
        base = bundle_ref(base)
        if mode == "server":
            raise FlowError("bundle 向けの PR は --mode server（保護＋自動マージ予約）に対応しません。client（既定）で着地します")
        if mode == "auto":
            mode = "client"
        if fc.ensure_branch(base, default_branch):
            landed, scan_cut = fc.prs_into(base, "merged")
            if scan_cut and not landed:
                print(f"[pr] 警告: 着地済みの PR の走査を上限で打ち切りました。'{base}' が過去に着地済みの名前でないかは確認できていません")
            if landed:  # 着地済みの名前を使い回すと、古い PR を取り込み済みと数えて、別の Issue を閉じうる
                # いま作った空の枝は消す（残すと、次の実行で「既存の bundle」と見なされて、この確認が素通りする）
                removed = fc.delete_branch(base)
                raise FlowError(
                    f"bundle '{base}' は、すでに着地した PR（#{landed[0]['number']} など）が向いていた名前です。別の名前を使ってください"
                    + ("" if removed else f"（いま作った空の '{base}' を消せませんでした。手で消してください）"))
            print(f"[pr] bundle '{base}' を '{default_branch}' の先端から作成しました")

    if mode in ("auto", "server"):
        try:
            if (info.get("permissions") or {}).get("admin") is False:
                raise GateUnavailable("このトークンのユーザーは対象 repo の管理者権限がありません（ブランチ保護は管理者のみ）")
            ensure_gate(api, target, base)
            mode = "server"
        except GateUnavailable as e:
            if mode == "server":
                raise
            print(f"[pr] サーバ側のゲート（保護＋自動マージ予約）を使えないため、CI の完了を待ってからマージします: {e}")
            mode = "client"

    # 既定の題・本文は、`--fix` が足す CI コミットより前の先端（利用者の変更）から読む。後から読むと CI コミットの件名になる。
    subject, body = head_commit_message(target.cwd)
    if mode == "client":
        if getattr(args, "fix", False):
            apply_fix(target, kind, base, head, getattr(args, "runs_on", "ubuntu-latest"))
        elif not getattr(args, "skip_ci_check", False):
            top = run_git(["rev-parse", "--show-toplevel"], cwd=target.cwd).stdout.strip()
            if top and ci_missing(Path(top), _on_events):
                print("[pr] CI（push・pull_request で動く workflow）が作業ツリーにありません。"
                      "CI が緑になってからだけ取り込む運用のため、push も PR 作成もしません。`pr --fix` で最小 CI を足せます")
                return EXIT_NO_CI

    pushed_sha = ""
    if not args.no_push:
        push_branch(api, target, head)
        pushed_sha = run_git(["rev-parse", f"refs/heads/{head}"], cwd=target.cwd).stdout.strip()
    title = args.title or subject or head
    pr_body = args.body if args.body is not None else body
    if kind == "gitea":
        pull = find_or_create_pr(api, target, head, base, title, pr_body)
    else:
        pull, created = fc.create_pr(head, base, title, pr_body)
        print(f"[pr] {'PR 作成' if created else '既存の PR を再利用'}: #{pull['number']}")
    number = int(pull["number"])

    if mode == "none":
        print(f"[pr] 自動マージは予約しません: #{number}")
        if args.wait and kind == "gitea":
            return wait_for_merge(api, target, number, timeout=args.wait, interval=args.interval, reserved=False)
        return EXIT_OK
    if mode == "server":
        result = schedule_automerge(api, target, number)
        print(f"[pr] 自動マージ: {result}")
        if not result.startswith("failed"):
            if args.wait:
                return wait_for_merge(api, target, number, timeout=args.wait, interval=args.interval, reserved=True)
            return EXIT_OK
        if getattr(args, "mode", "auto") == "server":
            raise FlowError(f"自動マージを予約できません: {result}。保護（必須チェック）を `protect` で確認してください")
        print(f"[pr] 自動マージを予約できないため、CI の完了を待ってからマージします: {result}")
    return land_client(fc, number, head, args, expect_sha=pushed_sha)


def cmd_bundle_land(api: Any, target: Target, args: argparse.Namespace) -> int:
    """bundle に取り込み済みの PR を集め、bundle → 既定の枝の PR を作って、CI が緑になったら squash する。

    子の PR は `pr --base bundle/<id>` で着地済みであること。`Closes #N` は子の PR の題・本文から集約して本文に入れる
    （forge は、既定の枝へのマージでしか Issue を閉じない）。
    """
    kind = _forge_kind(args)
    fc = ForgeClient(kind, api, target.owner, target.repo)
    default_branch = fc.repo_info().get("default_branch") or "main"
    ref = bundle_ref(args.id)
    prs, truncated = fc.prs_into(ref, "merged")
    if not prs:
        raise FlowError(f"{ref} に取り込み済みの PR がありません。子の PR を `pr --base {ref}` で先に着地させてください")
    title, body = build_land_text(ref, prs)
    title = args.title or title
    body = args.body if args.body is not None else body
    waiting, _ = fc.prs_into(ref, "open")
    print(f"[bundle] {ref} → {default_branch}: 取り込み済み {len(prs)} 件（" + "、".join(f"#{p['number']}" for p in sorted(
        prs, key=lambda p: int(p["number"]))) + "）")
    if truncated:
        print("[bundle] 警告: PR の走査を上限で打ち切りました。古い PR の `Closes #N` が本文に入っていない可能性があります")
    if waiting:
        print(f"[bundle] 警告: {ref} 向けに open な PR が {len(waiting)} 件あります（" +
              "、".join(f"#{p['number']}" for p in waiting) + "）。着地を待つなら、先にそれらを着地させてください")
    if args.dry_run:
        print(f"[bundle] dry-run: 題: {title}\n{body}", end="")
        return EXIT_OK
    existing = fc.find_pr(ref, default_branch)
    if existing:  # 赤のあとに子を足して再実行したとき、既存の PR の本文（Closes #N）を最新にする
        fc.update_pr(int(existing["number"]), title, body)
    # 常に client: 既定の枝の保護の必須チェックに、後から足した重い CI が入っていなくても、その HEAD の run をすべて待ってから、
    # 確認した HEAD を指定してマージする（server の自動マージ予約は、必須チェックだけを待つ）
    pr_args = argparse.Namespace(
        head=ref, base=default_branch, title=title, body=body, no_push=True, no_automerge=False, mode="client", fix=False,
        runs_on="ubuntu-latest", grace=args.grace, wait=args.wait, interval=args.interval, forge_kind=kind,
        skip_ci_check=True,
        # bundle の先端には、子の着地で動いた push の run（軽い CI）が完了済みで残る。PR 作成直後に重い CI の run が登録されるまでの
        # 窓で「全 run 完了」と見誤らないよう、緑の確定までの待ちを通常（3 秒）より長くする
        settle=BUNDLE_SETTLE_SEC)
    return cmd_pr(api, target, pr_args)


def cmd_create(api: Api, target: Target, args: argparse.Namespace, git: GitRunner = run_git) -> int:
    """repo を作成（冪等）し、カレントの git repo に origin を設定して初回 push する。"""
    login = api.call("GET", "/user", expect=(200,)).get("login", "")
    owner = args.owner or target.owner or login
    name = target.repo
    branch = args.branch
    path = "/user/repos" if owner == login else f"/orgs/{urllib.parse.quote(owner, safe='')}/repos"
    status, data = api.request(
        "POST", path, {"name": name, "private": not args.public, "default_branch": branch, "auto_init": False})
    if status == 201:
        print(f"[create] repo 作成: {owner}/{name} ({'public' if args.public else 'private'}, default={branch})")
    elif status == 409:
        print(f"[create] repo は既に存在します: {owner}/{name}（そのまま使います）")
    elif status == 403 and "write:user" in _message(data):
        raise FlowError("トークンに write:user スコープがありません。`mise run nas:gitea-token -- --force` で再発行してください")
    else:
        raise FlowError(f"repo を作成できません: HTTP {status} {_message(data)}")

    target = Target(target.base_url, owner, name, target.remote, target.cwd)
    clone_url = f"{target.base_url}/{owner}/{name}.git"
    if args.no_push:
        print(f"[create] push は省略しました。clone URL: {clone_url}")
        return EXIT_OK
    inside = git(["rev-parse", "--is-inside-work-tree"], cwd=target.cwd)
    if inside.returncode != 0:
        print(f"[create] カレントが git repo でないため push しません。clone URL: {clone_url}")
        return EXIT_OK
    current = current_branch(target.cwd, git)
    if current != branch:
        raise FlowError(f"現在のブランチ '{current}' が default branch '{branch}' と違います。"
                        f"'{branch}' で実行するか --branch を指定してください（--no-push で作成のみも可）")
    have = git(["remote", "get-url", target.remote], cwd=target.cwd)
    if have.returncode != 0:
        git(["remote", "add", target.remote, clone_url], cwd=target.cwd)
        print(f"[create] remote '{target.remote}' を追加: {clone_url}")
    elif have.stdout.strip().removesuffix(".git") != clone_url.removesuffix(".git"):
        raise FlowError(f"remote '{target.remote}' は既に別の URL を向いています（上書きしません）。--remote で別名を指定してください")
    push_branch(api, target, branch, git)
    print("[create] 次: CI（.gitea/workflows/）が push 済みなら `gitea_flow.py protect`")
    return EXIT_OK


def cmd_status(api: Any, target: Target, args: argparse.Namespace) -> int:
    head = args.head or current_branch(target.cwd)
    kind = _forge_kind(args)
    fc = ForgeClient(kind, api, target.owner, target.repo)
    base = args.base or fc.repo_info().get("default_branch") or "main"
    pull = fc.find_pr(head, base, state="all")
    if pull is None:
        print(f"[status] {head} -> {base}: PR なし")
        return EXIT_OK
    state = "merged" if pull.get("merged") else pull.get("state")
    if kind == "github":
        fresh = fc.get_pr(int(pull["number"]))
        state = "merged" if fresh.get("merged") else fresh.get("state")
        sha = (fresh.get("head") or {}).get("sha") or ""
        _, detail = judge_runs(fc.runs_for(sha)) if sha else ("none", "run なし")
        print(f"[status] #{pull['number']} {head} -> {base}: {state} / {detail}")
        return EXIT_OK
    _, combined = pr_state(api, target, int(pull["number"]))
    print(f"[status] #{pull['number']} {head} -> {base}: {state} / {summarize_checks(combined)}")
    return EXIT_OK


def cmd_doctor(api: Any, target: Target, args: argparse.Namespace) -> int:
    kind = _forge_kind(args)
    user = api.call("GET", "/user", expect=(200,))
    print(f"[doctor] 接続 OK: {api.base_url}（{kind}）/ ユーザー={user.get('login')}")
    info = api.call("GET", f"/repos/{target.owner}/{target.repo}", expect=(200,))
    perms = info.get("permissions") or {}
    print(f"[doctor] repo {target.owner}/{target.repo}: default_branch={info.get('default_branch')} "
          f"admin={perms.get('admin')} push={perms.get('push')} actions={info.get('has_actions')}")
    if kind == "gitea" and not perms.get("admin"):
        print("[doctor] 警告: 管理者権限なし（protect は実行できません。pr は CI の完了を待つ client モードで着地します）")
    return EXIT_OK


def cmd_cleanup(api: Any, target: Target, args: argparse.Namespace) -> int:
    kind = _forge_kind(args)
    fc = ForgeClient(kind, api, target.owner, target.repo)
    base = args.base or fc.repo_info().get("default_branch") or "main"

    def update_base() -> str:
        env, secrets = git_auth_env(api, target)
        out = run_git(["pull", "--ff-only", target.remote, base], cwd=target.cwd, env=env)
        if out.returncode != 0:
            return f"[cleanup] 警告: '{base}' を更新できません: " + redact((out.stderr or out.stdout).strip(), secrets)[-300:]
        return f"[cleanup] '{base}' を更新"

    for line in cleanup(fc, run_git, target.cwd, base, dry_run=args.dry_run, remove_worktrees=args.worktrees,
                        switch=not args.no_switch, update_base=update_base):
        print(line)
    return EXIT_OK


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gitea_flow", description="「CI が緑になってからだけ取り込む」運用（Gitea・GitHub）を人手ゼロで回す CLI")
    p.add_argument("--forge", choices=("auto", "gitea", "github"), default="auto",
                   help="forge（既定 auto: origin のホストが github.com なら GitHub、それ以外は Gitea）")
    p.add_argument("--url", help="Gitea の URL（既定: GITEA_URL、無ければ origin の http(s) URL から推論）")
    p.add_argument("--repo", help="owner/repo（既定: origin から推論）")
    p.add_argument("--remote", default="origin", help="対象 remote（既定 origin）")
    p.add_argument("--cwd", help="git 操作の作業ディレクトリ（既定: カレント）")
    p.add_argument("--token-file", help=f"Gitea のトークンファイル（既定: GITEA_TOKEN_FILE か {DEFAULT_TOKEN_FILE}）")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="接続・認証・権限を診断する").set_defaults(func=cmd_doctor)

    pc = sub.add_parser("create", help="（Gitea）repo を作成し、カレントの git repo を初回 push する（冪等）")
    pc.add_argument("--name", help="repo 名（既定: カレントディレクトリ名）")
    pc.add_argument("--owner", help="所有者（既定: トークンのユーザー。別名なら Org として作成）")
    pc.add_argument("--branch", default="main", help="default branch（既定 main）")
    pc.add_argument("--public", action="store_true", help="公開 repo にする（既定は private）")
    pc.add_argument("--no-push", action="store_true", help="作成のみで push しない")
    pc.set_defaults(func=cmd_create)

    pp = sub.add_parser("protect", help="（Gitea）保護ブランチ＋必須チェックを冪等に適用する")
    pp.add_argument("--branch", help="保護するブランチ（既定: repo の default branch）")
    pp.add_argument("--check", action="append", help="必須チェック名（glob 可。複数指定可。未指定は workflow から導出）")
    pp.add_argument("--dry-run", action="store_true", help="変更せず内容だけ表示する")
    pp.set_defaults(func=cmd_protect)

    pr = sub.add_parser("pr", help="push → PR 作成 → CI が緑になったら squash マージ（→ 待機）")
    pr.add_argument("--head", help="作業ブランチ（既定: 現在のブランチ）")
    pr.add_argument("--base", help="取り込み先（既定: repo の default branch）")
    pr.add_argument("--title", help="PR タイトル（既定: 最新コミットの件名）")
    pr.add_argument("--body", help="PR 本文（既定: 最新コミットの本文）")
    pr.add_argument("--no-push", action="store_true", help="push を省略する（push 済みのとき）")
    pr.add_argument("--no-automerge", action="store_true", help="マージしない（PR を作るだけ）")
    pr.add_argument("--mode", choices=("auto", "server", "client"), default="auto",
                    help="着地方式。server=保護＋サーバ側の自動マージ予約、client=run の完了を待って HEAD を指定してマージ、"
                         "auto=server を試し、使えなければ client（既定）。GitHub は常に client")
    pr.add_argument("--fix", action="store_true", help="CI が無ければ、言語を検出した最小 CI を足してから着地する（client のとき）")
    pr.add_argument("--runs-on", default="ubuntu-latest", help="--fix が生成する CI の runs-on（Runner のラベル。既定 ubuntu-latest）")
    pr.add_argument("--grace", type=float, default=30.0, help="client: run が 1 件も現れなければ CI なしとみなすまでの秒（既定 30）")
    pr.add_argument("--wait", type=float, default=0, metavar="SEC",
                    help="マージ・失敗が確定するまで最大 SEC 秒待つ（client は待たないと着地できないため、未指定なら 1800 秒）")
    pr.add_argument("--interval", type=float, default=5.0, help="待機中のポーリング間隔秒（既定 5）")
    pr.set_defaults(func=cmd_pr)

    pb = sub.add_parser("bundle", help="子の PR を bundle/<id> にまとめ、重い CI を 1 回にして既定の枝へ着地する")
    pbs = pb.add_subparsers(dest="bundle_command", required=True)
    pl = pbs.add_parser("land", help="bundle/<id> に取り込み済みの PR をまとめて、既定の枝へ着地する（子は `pr --base bundle/<id>`）")
    pl.add_argument("id", help="bundle の名前（`x` か `bundle/x`）")
    pl.add_argument("--title", help="PR タイトル（既定: 最初の PR の題 ほか N 件）")
    pl.add_argument("--body", help="PR 本文（既定: 取り込み済みの PR の一覧と、集約した `Closes #N`）")
    pl.add_argument("--dry-run", action="store_true", help="PR を作らず、まとめる内容だけ表示する")
    pl.add_argument("--grace", type=float, default=30.0, help="client: run が 1 件も現れなければ CI なしとみなすまでの秒（既定 30）")
    pl.add_argument("--wait", type=float, default=0, metavar="SEC",
                    help="マージ・失敗が確定するまで最大 SEC 秒待つ（bundle の着地は常に client のため、未指定なら 1800 秒）")
    pl.add_argument("--interval", type=float, default=5.0, help="待機中のポーリング間隔秒（既定 5）")
    pl.set_defaults(func=cmd_bundle_land)

    ps = sub.add_parser("status", help="現在ブランチの PR と CI の状態を表示する")
    ps.add_argument("--head")
    ps.add_argument("--base")
    ps.set_defaults(func=cmd_status)

    pk = sub.add_parser("cleanup", help="マージ済みの作業ブランチ（と --worktrees で worktree）を消す")
    pk.add_argument("--base", help="取り込み先（既定: repo の default branch）")
    pk.add_argument("--dry-run", action="store_true", help="消さずに対象だけ表示する")
    pk.add_argument("--worktrees", action="store_true",
                    help="マージ済みブランチの worktree も消す（未コミットの変更が無く、T3 管理でないものだけ）")
    pk.add_argument("--no-switch", action="store_true", help="現在のブランチがマージ済みでも base へ切り替えない")
    pk.set_defaults(func=cmd_cleanup)
    return p


def _remote_host(url: str) -> str:
    """remote URL のホスト名（http(s)・ssh://・scp 形式）。分からなければ空。"""
    text = url.strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme in ("http", "https", "ssh") and parsed.hostname:
        return parsed.hostname.lower()
    m = _SCP_LIKE_RE.fullmatch(text)
    return m.group(2).strip("[]").lower() if m and (m.group(1) or len(m.group(2)) > 1) else ""


def detect_forge(args: argparse.Namespace, env: dict[str, str] | None = None, git: GitRunner = run_git) -> str:
    env = os.environ if env is None else env
    if args.forge != "auto":
        return args.forge
    if (args.url or env.get("GITEA_URL") or "").strip():
        return "gitea"
    res = git(["remote", "get-url", args.remote], cwd=args.cwd)
    return "github" if res.returncode == 0 and _remote_host(res.stdout) == "github.com" else "gitea"


def resolve_github_target(args: argparse.Namespace, git: GitRunner = run_git) -> Target:
    res = git(["remote", "get-url", args.remote], cwd=args.cwd)
    url = res.stdout.strip() if res.returncode == 0 else ""
    if args.repo:
        owner, name = split_slug(args.repo)
    else:
        info = parse_http_remote(url)
        slug = (info.owner, info.repo) if info else parse_ssh_remote(url)
        if not slug:
            raise FlowError(f"リポジトリを特定できません（remote '{args.remote}' が無い）。--repo owner/repo を指定してください")
        owner, name = slug
    return Target("https://github.com", owner, name, args.remote, args.cwd)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        kind = detect_forge(args)
        args.forge_kind = kind
        if kind == "github":
            if args.command in ("create", "protect"):
                raise FlowError(f"`{args.command}` は Gitea 専用です。GitHub は `pr`（CI の完了を待ってマージ）を使います")
            return args.func(GhApi(), resolve_github_target(args), args)
        token, _ = load_token(args.token_file)
        if args.command == "create":
            target = resolve_create_target(args)
        else:
            target = resolve_target(url=args.url, repo=args.repo, remote=args.remote, cwd=args.cwd)
        api = Api(target.base_url, token)
        return args.func(api, target, args)
    except FlowError as e:
        print(f"[gitea_flow] エラー: {e}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
