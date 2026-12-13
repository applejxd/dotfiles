#!/usr/bin/env python3
"""レビューの引き継ぎ記録(handoff.json)を保存・表示する。"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import review_sheet
import speech
import state_store

LATEST = "latest"
HASH_KEYS = {"script", "yomi", "assets", "notes", "video"}
FIELDS = {
    "seq", "created_at", "prompt", "video_kind", "base_hashes", "target_cue_ids",
    "target_note_ids", "open_notes", "proposed_notes", "yomi_candidates", "script_stale",
}


def _prompt(seq: int) -> str:
    return f"handoff #{seq} を反映して"


def validate_entry(key: str, entry) -> None:
    if key != LATEST or not isinstance(entry, dict) or set(entry) != FIELDS:
        raise ValueError("handoff の項目が不正")
    seq = entry["seq"]
    if type(seq) is not int or seq < 1 or entry["prompt"] != _prompt(seq):
        raise ValueError("seq または prompt が不正")
    if not isinstance(entry["created_at"], str):
        raise ValueError("created_at は ISO 日時")
    datetime.fromisoformat(entry["created_at"])
    if entry["video_kind"] not in ("draft", "final", None):
        raise ValueError("video_kind は draft / final / null のいずれか")
    hashes = entry["base_hashes"]
    if not isinstance(hashes, dict) or set(hashes) != HASH_KEYS or not all(
        h is None or isinstance(h, str) for h in hashes.values()
    ):
        raise ValueError("base_hashes には script / yomi / assets / notes / video の版が必要")
    for name, pattern in (("target_cue_ids", speech.CUE_ID_RE), ("target_note_ids", review_sheet.KEY_RE)):
        if not isinstance(entry[name], list) or not all(
            isinstance(i, str) and pattern.fullmatch(i) for i in entry[name]
        ):
            raise ValueError(f"{name} は ID の配列")
    for name in ("open_notes", "proposed_notes", "yomi_candidates"):
        if not isinstance(entry[name], list):
            raise ValueError(f"{name} は配列")
    if not isinstance(entry["script_stale"], bool):
        raise ValueError("script_stale は真偽値")


def handoff_store(workdir: Path | str) -> state_store.Store:
    return state_store.Store(Path(workdir) / "handoff.json", validate=validate_entry)


def read_handoff(workdir: Path | str) -> dict | None:
    return handoff_store(workdir).read().entries.get(LATEST)


def create_handoff(
    workdir: Path | str,
    *,
    expected: dict | None,
    video_kind: str | None,
    base_hashes: dict[str, str | None],
    target_cue_ids: list[str],
    target_note_ids: list[str],
    open_notes: list[dict],
    proposed_notes: list[dict],
    yomi_candidates: list,
    script_stale: bool,
    guard: Callable[[], None] | None = None,
) -> dict:
    """呼出側が採ったレビューの状態を、見た handoff の次の版として保存する。"""
    if expected is not None:
        validate_entry(LATEST, expected)
    seq = (0 if expected is None else expected["seq"]) + 1
    entry = {
        "seq": seq,
        "created_at": review_sheet.now_iso(),
        "prompt": _prompt(seq),
        "video_kind": video_kind,
        "base_hashes": base_hashes,
        "target_cue_ids": target_cue_ids,
        "target_note_ids": target_note_ids,
        "open_notes": open_notes,
        "proposed_notes": proposed_notes,
        "yomi_candidates": yomi_candidates,
        "script_stale": script_stale,
    }
    snap = handoff_store(workdir).update(LATEST, expected, entry, guard=guard)
    return snap.entries[LATEST]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workdir", default=".")
    ap.add_argument("--summary", action="store_true", help="引き継ぎ用の短文だけ表示する")
    args = ap.parse_args(argv)
    try:
        entry = read_handoff(args.workdir)
    except (OSError, state_store.StoreError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2
    if entry is None:
        print("handoff はまだありません", file=sys.stderr)
        return 2
    print(entry["prompt"] if args.summary else json.dumps(entry, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
