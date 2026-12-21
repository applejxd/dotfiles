"""bundle マージ: 軽い CI だけで着地した子 PR を `bundle/<id>` にまとめ、重い CI は bundle → 既定の枝の 1 回で済ませる。

純粋な部品（名前の検証・`Closes #N` の抽出・PR の題と本文の組み立て）。forge の API は flow_client.ForgeClient が持つ。標準ライブラリのみ。

- 子の PR は `pr --base bundle/<id>` で、bundle へ着地する（保護も自動マージ予約も使わず、CI の完了を待って HEAD を指定して squash）。
- bundle → 既定の枝は `bundle land <id>`。bundle に取り込み済みの PR の `Closes #N` を本文へ集約する
  （forge は、既定の枝へのマージでしか Issue を閉じないため）。
"""
from __future__ import annotations

import re
from typing import Any

from flow_common import FlowError

BUNDLE_SETTLE_SEC = 15.0  # `bundle land` が緑を確定するまでの待ち（通常は 3 秒。重い CI の run の登録を待つ窓）
BUNDLE_PREFIX = "bundle/"
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# `Closes #4`・`fixes: #12`・`Resolved #3`。別リポジトリの `owner/repo#N` は対象にしない
_CLOSES_RE = re.compile(r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+#(\d+)\b")


def is_bundle_ref(ref: str) -> bool:
    return ref.startswith(BUNDLE_PREFIX)


def bundle_ref(value: str) -> str:
    """`x` も `bundle/x` も `bundle/x` に直す。使える文字は英数字・`.`・`_`・`-`（先頭は英数字、64 文字まで）。"""
    ident = value[len(BUNDLE_PREFIX):] if is_bundle_ref(value) else value
    if not _ID_RE.fullmatch(ident) or ".." in ident or ident.endswith("."):
        raise FlowError(f"bundle の名前 '{value}' は使えません（英数字・. _ - だけ、先頭は英数字、64 文字まで）")
    return BUNDLE_PREFIX + ident


def closing_issues(texts: list[str]) -> list[int]:
    """題・本文から `Closes #N` 系の Issue 番号を、重複なし・昇順で返す。"""
    found = {int(m.group(1)) for text in texts for m in _CLOSES_RE.finditer(text or "")}
    return sorted(found)


def build_land_text(ref: str, prs: list[dict[str, Any]]) -> tuple[str, str]:
    """bundle → 既定の枝の PR の題と本文。prs は bundle に取り込み済みの PR（番号の昇順に並べ直す）。"""
    ordered = sorted(prs, key=lambda p: int(p["number"]))
    first = (ordered[0].get("title") or "").strip() or ref
    count = len(ordered)
    title = first if count == 1 else f"{first} ほか {count - 1} 件（{ref}）"
    lines = [f"{ref} の {count} 件をまとめて着地する。", ""]
    lines += [f"- #{p['number']} {(p.get('title') or '').strip()}" for p in ordered]
    issues = closing_issues([f"{p.get('title') or ''}\n{p.get('body') or ''}" for p in ordered])
    if issues:
        lines.append("")
        lines += [f"Closes #{n}" for n in issues]
    return title, "\n".join(lines) + "\n"
