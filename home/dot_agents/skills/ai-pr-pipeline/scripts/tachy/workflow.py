"""workflow ファイルの最小解析（YAML パーサ無し）と、必須チェック名の導出。標準ライブラリのみ。

`on:` のイベント名・`name:`・`jobs:` だけを読む。引用・1 行表記・ブロック表記・YAML のエスケープを扱い、
壊れた入力でも例外を投げず必ず終了する（形式検証は test/test_gitea_flow.py の既存試験が担う）。
"""
from __future__ import annotations

import base64
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from .common import FlowError, GateUnavailable, message_of

WORKFLOW_DIRS = (".gitea/workflows", ".github/workflows")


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


_QUOTED_ON_RE = re.compile(r"""^(["'])on\1(\s*:)""")


def _plain_on_key(lines: list[str]) -> list[str]:
    """yamllint の truthy 規則のために `"on":` と引用符で書かれるトップレベルのキーを、`on:` に直す（GitHub の workflow で一般的）。"""
    return [_QUOTED_ON_RE.sub(r"on\2", line) for line in lines]


def on_events(lines: list[str]) -> set[str]:
    """トップレベルの `on:`（`"on":` も可）が指すイベント名の集合。コメントと、ネストしたキー・値（branches など）は含めない。"""
    lines = _plain_on_key(lines)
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
    lines = _plain_on_key(text.splitlines())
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
    on_pr = "pull_request" in on_events(lines)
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
                    "`tachy init --check '<workflow> / <job> (<matrix値>) (pull_request)'` で明示してください"
                )
            contexts.append(f"{wf.name or '*'} / {job.name} (pull_request)")
    # 重複除去（順序維持）
    return list(dict.fromkeys(contexts))


def fetch_workflows(api: Any, owner: str, repo: str, ref: str) -> list[WorkflowInfo]:
    """forge 上の ref（ブランチ）にある workflow を読む（Gitea の contents API）。"""
    q = urllib.parse.quote(ref, safe="")
    for directory in WORKFLOW_DIRS:
        status, entries = api.request("GET", f"/repos/{owner}/{repo}/contents/{directory}?ref={q}")
        if status == 404:
            continue
        if status != 200:
            raise FlowError(f"{directory} を取得できません: HTTP {status} {message_of(entries)}")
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
