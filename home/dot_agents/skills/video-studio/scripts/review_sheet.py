#!/usr/bin/env python3
"""聞き取り用の確認シート(review.csv)を作る・指摘(notes.json)を読み書きする。

指摘の正本は `notes.json`。確認サーバの画面と、この CLI が窓口(state_store)経由で書く(ADR-0003)。
指摘は cue ID (`c:<cue_id>`) または従来の本文 ID (`n` + 16 進 10 桁) で追従する。
本文 ID の指摘は、本文が一致し、cue ID の指摘が付いていない行へ追従する。
修正提案 (`proposed`) と人による確認済み (`fixed`) は区別する。

`review.csv` は、timestamps.json と notes.json から作る**書き出し専用**の表(Excel などで見る)で、
手で書き込んでも取り込まない。列: 行, 開始(分:秒), 本文, 読み(アクセント句を | で区切った仮名), 指摘。

使い方:
  review_sheet.py --workdir DIR                 review.csv を作る
  review_sheet.py --workdir DIR --notes [--all]  指摘の一覧(既定は未対応だけ。ID つき)
  review_sheet.py --workdir DIR --propose ID... [--proposal TEXT]  修正を提案する(確認は画面で行う)
  review_sheet.py --workdir DIR --reopen ID...   「対応済み」を未対応へ戻す
  review_sheet.py --workdir DIR --remove ID...   指摘を消す

終了コード: 0 = 成功、2 = 入力が無い・指摘が壊れている・ID が無い。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import narration_check  # noqa: E402
import speech  # noqa: E402
import state_store  # noqa: E402

HEADER = ["行", "開始", "本文", "読み", "指摘"]
NOTES_FILE = "notes.json"
OPEN, PROPOSED, FIXED = "open", "proposed", "fixed"
STATUSES = (OPEN, PROPOSED, FIXED)
FIELDS = {"line", "cue_id", "text", "note", "status", "at", "proposed_at", "proposal", "fixed_at"}
KEY_RE = re.compile(rf"(?:n[0-9a-f]{{10}}|c:{speech.CUE_ID_RE.pattern})\Z")


def mmss(sec: float) -> str:
    s = int(sec)
    return f"{s // 60}:{s % 60:02d}"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# ───────────── 指摘(notes.json) ─────────────


def note_key(text: str) -> str:
    """指摘した行の本文から作る ID。行が動いても同じ本文の行へついていく。"""
    return "n" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def make_entry(
    line: int,
    text: str,
    note: str,
    status: str = OPEN,
    at: str | None = None,
    fixed_at: str | None = None,
    *,
    cue_id: str | None = None,
    proposed_at: str | None = None,
    proposal: str | None = None,
) -> dict:
    e = {
        "line": line,
        "text": text,
        "note": note,
        "status": status,
        "at": at or now_iso(),
    }
    for name, value in (("cue_id", cue_id), ("proposed_at", proposed_at), ("proposal", proposal)):
        if value is not None:
            e[name] = value
    if status == FIXED:
        e["fixed_at"] = fixed_at or now_iso()
    return e


def validate_entry(key: str, e) -> None:
    """1 件の検証(state_store の validate に渡す)。不正なら ValueError。"""
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise ValueError("キーは c:<cue_id> か、本文 ID (n + 16 進 10 桁)")
    if not isinstance(e, dict) or set(e) - FIELDS:
        raise ValueError("指摘の項目が不正")
    line = e.get("line")
    if isinstance(line, bool) or not isinstance(line, int) or line < 1:
        raise ValueError("line は 1 以上の整数")
    for k in ("text", "note", "at"):
        if not isinstance(e.get(k), str):
            raise ValueError(f"{k} は文字列")
    if not e["text"]:
        raise ValueError("text が空")
    if key.startswith("c:"):
        if e.get("cue_id") != key[2:]:
            raise ValueError("キーが cue_id と合わない")
    elif "cue_id" in e or key != note_key(e["text"]):
        raise ValueError("キーが本文と合わないか、旧キーに cue_id がある")
    if not e["note"].strip():
        raise ValueError("note が空(消すときは項目を消す)")
    if e.get("status") not in STATUSES:
        raise ValueError("status は open / proposed / fixed のいずれか")
    for name in ("proposed_at", "proposal"):
        if name in e and (e["status"] == OPEN or not isinstance(e[name], str)):
            raise ValueError(f"{name} は proposed / fixed のときだけ(文字列)")
    if "fixed_at" in e and (e["status"] != FIXED or not isinstance(e["fixed_at"], str)):
        raise ValueError("fixed_at は対応済みのときだけ(文字列)")


def notes_store(workdir: Path | str) -> state_store.Store:
    return state_store.Store(Path(workdir) / NOTES_FILE, validate=validate_entry)


def _line_cues(
    current_lines: list[str] | None, current_cues: list[speech.Cue | dict] | None
) -> list[tuple[str | None, str]] | None:
    if current_cues is not None:
        return [
            (cue.get("cue_id"), cue.get("subtitle", cue.get("text"))) if isinstance(cue, dict)
            else (cue.cue_id, cue.subtitle)
            for cue in current_cues
        ]
    return None if current_lines is None else [(None, text) for text in current_lines]


def _legacy_matches(rows, text):
    return [(i, cid) for i, (cid, subtitle) in enumerate(rows, 1) if subtitle == text]


def _legacy_binding(matches, entries, prior_line):
    # ID のない旧来の同文行だけなら、前に指摘した位置を優先する。
    prior = (prior_line, None)
    if prior in matches and not any(cid is not None for _, cid in matches):
        return prior
    return next(((line, cid) for line, cid in matches if cid is None or f"c:{cid}" not in entries), None)


def read_notes(
    workdir: Path | str,
    current_lines: list[str] | None = None,
    current_cues: list[speech.Cue | dict] | None = None,
) -> list[dict]:
    """指摘を cue ID または未占有の同文行へ追従させる。"""
    try:
        entries = notes_store(workdir).read().entries
    except state_store.Corrupt as e:
        raise ValueError(str(e)) from e
    rows = _line_cues(current_lines, current_cues)
    by_id = {cid: i for i, (cid, _) in enumerate(rows or [], 1) if cid is not None}
    out = []
    for key, e in entries.items():
        line, cid = e["line"], e.get("cue_id")
        stale = False
        if rows is not None:
            if cid is not None:
                match = (by_id[cid], cid) if cid in by_id else None
            else:
                matches = _legacy_matches(rows, e["text"])
                match = _legacy_binding(matches, entries, line)
            if match is None:
                stale = True
            else:
                line, cid = match
        out.append(
            {
                "id": key,
                "line": line,
                "text": e["text"],
                "note": e["note"],
                "status": e["status"],
                "at": e["at"],
                "fixed_at": e.get("fixed_at", ""),
                **{k: e[k] for k in ("proposed_at", "proposal") if k in e},
                "cue_id": cid,
                "stale": stale,
                "moved": line != e["line"],
                "entry": e,  # 画面が「見た記録」として更新に添える(比較交換)
            }
        )
    out.sort(key=lambda n: (n["line"], n["at"], n["id"]))
    return out


def _require_notes(ids: list[str], entries: dict) -> None:
    missing = [i for i in ids if i not in entries]
    if missing:
        raise ValueError("指摘が無い: " + " ".join(missing))


def _promotion(key, entry, rows, entries):
    if not key.startswith("n"):
        return key, entry
    matches = _legacy_matches(rows, entry["text"])
    if not matches:
        return key, entry
    match = _legacy_binding(matches, entries, entry["line"])
    if match is None:
        taken = f"c:{matches[0][1]}"
        raise state_store.Conflict(entries[taken], f"{taken} にはすでに指摘があります")
    line, cid = match
    if cid is None:
        return key, entry
    return f"c:{cid}", {**entry, "line": line, "cue_id": cid}


def _current_cues(workdir: Path) -> list[speech.Cue | dict]:
    try:
        return narration_check.parse_cues(workdir / "narration.txt")
    except FileNotFoundError:
        try:
            ts = json.loads((workdir / "timestamps.json").read_text(encoding="utf-8"))
            if not isinstance(ts, dict) or not isinstance(rows := ts.get("subtitles"), list) or not all(
                isinstance(row, dict) and isinstance(row.get("subtitle", row.get("text")), str) for row in rows
            ):
                raise ValueError("timestamps.json の subtitles が不正")
            return rows
        except FileNotFoundError:
            return []


def promote_note(
    workdir: Path | str, note_id: str, current_cues: list[speech.Cue | dict] | None = None
) -> str:
    """旧キーが cue ID へ追従できるなら、指摘を失わずキーを置換する。"""
    store = notes_store(workdir)
    entries = store.read().entries
    _require_notes([note_id], entries)
    if current_cues is None:
        current_cues = _current_cues(Path(workdir))
    cur = entries[note_id]
    key, new = _promotion(note_id, cur, _line_cues(None, current_cues), entries)
    if key != note_id:
        store.update_many({note_id: (cur, None), key: (None, new)})
    return key


def propose_notes(
    workdir: Path | str,
    ids: list[str],
    proposal: str | None = None,
    *,
    current_cues: list[speech.Cue | dict] | None = None,
) -> list[str]:
    """指定した指摘を一括で提案済みにする。必要なら cue ID キーへ同時に昇格する。"""
    store = notes_store(workdir)
    entries = store.read().entries
    _require_notes(ids, entries)
    if current_cues is None:
        current_cues = _current_cues(Path(workdir))
    rows = _line_cues(None, current_cues)
    changes, result = {}, []
    at = now_iso()
    for note_id in dict.fromkeys(ids):
        cur = entries[note_id]
        if cur["status"] == FIXED:
            raise ValueError(f"{note_id} はすでに確認済み")
        key, new = _promotion(note_id, cur, rows, entries)
        new = {**new, "status": PROPOSED, "proposed_at": at}
        if proposal is not None:
            new["proposal"] = proposal
        if key != note_id:
            changes[note_id] = (cur, None)
            changes[key] = (None, new)
        else:
            changes[key] = (cur, new)
        result.append(key)
    store.update_many(changes)
    return result


def change_status(workdir: Path | str, ids: list[str], status: str | None) -> list[str]:
    """内部用の状態変更(status が None なら削除)。"""
    store = notes_store(workdir)
    entries = store.read().entries
    _require_notes(ids, entries)
    changes = {}
    for i in ids:
        cur = entries[i]
        new = None
        if status is not None:
            omit = {"fixed_at", "proposed_at", "proposal"} if status == OPEN else {"fixed_at"}
            new = {k: v for k, v in cur.items() if k not in omit}
            new["status"] = status
            if status == FIXED:
                new["fixed_at"] = now_iso()
        changes[i] = (cur, new)
    try:
        store.update_many(changes)
    except state_store.Conflict as e:
        raise ValueError("指摘は別の更新と重なった。もう一度試す") from e
    return ids


# ───────────── 書き出し ─────────────


def build_rows(ts: dict, notes: dict[int, str] | None = None) -> list[list[str]]:
    rows = []
    for i, s in enumerate(ts["subtitles"], 1):
        reading = "|".join(p["text"] for p in s.get("phrases", []))
        rows.append(
            [str(i), mmss(s["start_s"]), s["text"], reading, (notes or {}).get(i, "")]
        )
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--workdir", default=".")
    ap.add_argument("--timestamps", default="timestamps.json")
    ap.add_argument("--out", default="review.csv")
    ap.add_argument(
        "--notes",
        action="store_true",
        help="指摘の一覧を表示する(既定は未対応だけ。ID つき)",
    )
    ap.add_argument("--all", action="store_true", help="--notes で対応済みも表示する")
    actions = ap.add_mutually_exclusive_group()
    actions.add_argument("--fix", nargs="*", metavar="ID", help="使用不可。--propose を使う")
    actions.add_argument("--propose", nargs="+", metavar="ID", help="修正を提案する")
    actions.add_argument("--reopen", nargs="+", metavar="ID", help="未対応へ戻す")
    actions.add_argument("--remove", nargs="+", metavar="ID", help="指摘を消す")
    ap.add_argument("--proposal", help="--propose で提案内容を記録する")
    a = ap.parse_args(argv)

    w = Path(a.workdir)
    if a.fix is not None:
        print("エラー: 確認済みにできるのは確認画面だけです。CLI では --propose を使ってください")
        return 2
    if a.proposal is not None and not a.propose:
        print("エラー: --proposal は --propose と一緒に使ってください")
        return 2
    if a.propose:
        try:
            proposed = propose_notes(w, a.propose, a.proposal)
        except (ValueError, OSError, state_store.StoreError) as e:
            print(f"エラー: {e}")
            return 2
        print(f"--propose: {len(proposed)} 件 ({', '.join(proposed)})")
        return 0
    for flag, ids, status in (
        ("--reopen", a.reopen, OPEN),
        ("--remove", a.remove, None),
    ):
        if ids:
            try:
                change_status(w, ids, status)
            except (ValueError, state_store.StoreError) as e:
                print(f"エラー: {e}")
                return 2
            print(f"{flag}: {len(ids)} 件")
            return 0

    tsp = w / a.timestamps
    ts = None
    if tsp.is_file():
        ts = json.loads(tsp.read_text(encoding="utf-8"))
    current = ts["subtitles"] if ts else None
    narr = w / "narration.txt"
    if (
        narr.is_file()
    ):  # 「古い」の基準はいまの台本(再合成前でも、timestamps.json より新しい)
        try:
            current = narration_check.parse_cues(narr)
        except (ValueError, OSError):
            pass  # 台本が読めないときは timestamps.json を基準にする
    try:
        notes = read_notes(w, current_cues=current)
    except ValueError as e:
        print(f"エラー: {e}")
        return 2

    if a.notes:
        starts = (
            {i: mmss(s["start_s"]) for i, s in enumerate(ts["subtitles"], 1)}
            if ts
            else {}
        )
        shown = [n for n in notes if a.all or n["status"] != FIXED]
        for n in shown:
            marks = []
            if n["stale"]:
                marks.append("古い: 台本が変わった")
            if n["status"] == FIXED:
                marks.append("対応済み")
            elif n["status"] == PROPOSED:
                marks.append("提案済み・確認待ち")
            mark = f"({'・'.join(marks)})" if marks else ""
            when = f"({starts[n['line']]})" if n["line"] in starts else ""
            print(
                f"[{n['id']}] {n['line']}行目{when} {n['text']}{mark}\n   指摘: {n['note']}"
            )
            if n.get("proposal"):
                print(f"   修正提案: {n['proposal']}")
        fixed = sum(1 for n in notes if n["status"] == FIXED)
        tail = f"(対応済み {fixed} 件は --all で表示)" if fixed and not a.all else ""
        print(f"指摘 {len(shown)} 件{tail}")
        return 0

    if ts is None:
        print(f"エラー: {tsp.name} が無い(先に tts_generate.py を実行する)")
        return 2
    out = w / a.out

    def cell(n: dict) -> str:
        mark = ("【古い】" if n["stale"] else "") + {
            FIXED: "【対応済み】", PROPOSED: "【提案済み・確認待ち】",
        }.get(n["status"], "")
        return mark + n["note"]

    by_line: dict[int, str] = {}
    occupied = {n["line"] for n in notes if not n["stale"] and n["id"].startswith("c:")}
    for n in notes:
        if n["stale"] and n["line"] in occupied:
            continue
        by_line[n["line"]] = (
            by_line[n["line"]] + " / " + cell(n) if n["line"] in by_line else cell(n)
        )
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.writer(f)
        wr.writerow(HEADER)
        wr.writerows(build_rows(ts, by_line))
    print(
        f"書き出し: {out.resolve()}({len(ts['subtitles'])} 行。Excel 用。取り込みはしない。指摘は画面で書く)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
