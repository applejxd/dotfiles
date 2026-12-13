"""読み上げ前処理: 表示用の書き方を、ENGINE に渡す前に整える唯一の入口。

`derive_cue()` で台本の 1 項目から字幕と ENGINE に渡す文を導出する。
整形の規則は名前つきの表(RULES)で、理由と例を持つ。規則を足すときは、先に実エンジンで
影響を確かめ、`references/yomi.md` の「読み上げ前の整形」に書き、試験(`tests/test_speech.py`)
の例が通ることを確かめる。
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yomi  # noqa: E402

# 日本語(ASCII 以外の文字)に隣り合う空白。英数字同士の空白は含めない
_JA_SPACE = re.compile(
    r"(?<=[^\x00-\x7f])[ \t\u3000]+(?=\S)|(?<=\S)[ \t\u3000]+(?=[^\x00-\x7f])"
)


CUE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_CUE_PREFIX = re.compile(rf"\[#({CUE_ID_RE.pattern})\](?:[ \t]+|$)")
_TEX_PREFIX = re.compile(r"(?:\\[A-Za-z]+|[_^])\Z")
_HIRAGANA = str.maketrans({i: i + 0x60 for i in range(0x3041, 0x3097)})


@dataclass(frozen=True)
class Cue:
    index: int
    cue_id: str | None
    raw_body: str
    subtitle: str
    spoken: str
    unannotated: str
    rules: tuple[str, ...]


def _body_forms(text: str) -> tuple[str, str, str]:
    """字幕・インライン展開後・読み指定箇所を除外した辞書検査用の文。"""
    subtitle, spoken, unannotated = [], [], []
    start = depth = copied = 0
    tex = nested = False
    for ch in re.finditer(r"[{}]", text):
        i = ch.start()
        if ch[0] == "{":
            if depth == 0:
                start = i
                tex = bool(_TEX_PREFIX.search(text[:i]))
                nested = False
            else:
                nested = True
            depth += 1
            continue
        if depth == 0:
            raise ValueError("対応する '{' がない '}'")
        depth -= 1
        if depth:
            continue
        body = text[start + 1:i]
        if tex or "|" not in body:
            continue
        surface, reading = body.split("|", 1)
        if nested or not surface.strip() or "\n" in body or "\r" in body:
            raise ValueError(f"インライン読みの表記が不正: {body!r}")
        pron, _ = yomi.parse_reading(reading.translate(_HIRAGANA))
        prefix = text[copied:start]
        subtitle.extend((prefix, surface))
        spoken.extend((prefix, pron))
        unannotated.extend((prefix, " "))
        copied = i + 1
    if depth:
        raise ValueError("閉じていない '{'")
    rest = text[copied:]
    return ("".join(subtitle) + rest, "".join(spoken) + rest, "".join(unannotated) + rest)


def _inline_reading(text: str, entries: dict) -> str:
    return _body_forms(text)[1]


class Rule(NamedTuple):
    id: str
    reason: str
    example: tuple[str, str]  # (表示用の書き方, ENGINE に渡す文)
    apply: Callable[[str, dict], str]


def _ja_space(text: str, entries: dict) -> str:
    return _JA_SPACE.sub("", text)


def _compound_hyphen(text: str, entries: dict) -> str:
    for s in yomi.present_compounds(text, entries):
        text = yomi._compound_re(s).sub(yomi.engine_surface(s), text)
    return text


RULES: list[Rule] = [
    Rule(
        "inline-reading",
        "字幕には表記を残し、この行だけ指定の読みを ENGINE に渡す",
        ("{SLAM|す'らむ}", "スラム"),
        _inline_reading,
    ),
    Rule(
        "ja-space",
        "日本語と英数字の間の空白は、読み上げで息継ぎ(間)になる。字幕では読みやすいので残す",
        ("精度が 3 倍", "精度が3倍"),
        _ja_space,
    ),
    Rule(
        "compound-hyphen",
        "辞書の複合語(SLAM-MER)のハイフンは ENGINE の辞書に一致しないので、除いた形で渡す",
        ("SLAM-MER", "SLAMMER"),
        _compound_hyphen,
    ),
]


def _apply_rules(text: str, entries: dict, *, inline: str | None = None) -> tuple[str, list[dict]]:
    out = []
    for r in RULES:
        after = inline if r.apply is _inline_reading and inline is not None else r.apply(text, entries)
        if after != text:
            out.append({"rule": r.id, "before": text, "after": after})
        text = after
    return text, out


def derive_cue(raw_item: str, entries: dict, index: int) -> Cue:
    """箇条書きの項目本文(ハイフン除去済み)から字幕・読み上げ文を同時に作る。"""
    body = raw_item.strip()
    prefix = _CUE_PREFIX.match(body)
    cue_id = prefix[1] if prefix else None
    if prefix:
        body = body[prefix.end():]
    if "[#" in body or (prefix and not body):
        raise ValueError(f"cue ID の記法が不正: {raw_item!r}")
    subtitle, inline, unannotated = _body_forms(body)
    spoken, changes = _apply_rules(body, entries, inline=inline)
    return Cue(index, cue_id, body, subtitle, spoken, unannotated, tuple(x["rule"] for x in changes))


def parse_cue_item(raw_item: str, index: int = 0) -> Cue:
    """辞書無しで 1 項目を導出する。"""
    return derive_cue(raw_item, {}, index)


def parse_cues(items: Iterable[str], entries: dict | None = None) -> list[Cue]:
    """項目をファイル順で導出し、明示 ID が重複しないことを確認する。"""
    cues, seen = [], set()
    for i, item in enumerate(items):
        try:
            cue = derive_cue(item, entries, i) if entries is not None else parse_cue_item(item, i)
            if cue.cue_id is not None:
                if cue.cue_id in seen:
                    raise ValueError(f"cue ID が重複: {cue.cue_id}")
                seen.add(cue.cue_id)
        except ValueError as e:
            raise ValueError(f"{i + 1}行目: {e}") from e
        cues.append(cue)
    return cues


def prepare(text: str, entries: dict) -> str:
    """本文に規則を順に適用する。"""
    return _apply_rules(text, entries)[0]


def explain(text: str, entries: dict) -> list[dict]:
    """文を変えた規則と、その適用後の文(規則の順)。変わらなければ空。"""
    return _apply_rules(text, entries)[1]


def applied(text: str, entries: dict) -> list[str]:
    """文を変えた規則の ID。"""
    return [x["rule"] for x in explain(text, entries)]
