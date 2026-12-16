#!/usr/bin/env python3
"""確認サーバ: 台本・読み・素材・動画の確認・承認・修正を、ブラウザの 1 画面で行う。

正本は作業フォルダの既存ファイルで、サーバはそれを読み書きする窓に過ぎない
(narration.txt / yomi.json / assets.json / notes.json / approvals.json)。
エージェントは、利用者が画面で操作した後、ファイルか `--summary` を読んで続ける。

  review_server.py --workdir DIR [--port N] [--no-open] [--webhook-url-file FILE]
      127.0.0.1 だけで待ち受け、`REVIEW_READY <URL>` を出す(URL は作業フォルダのパスから決まる)。
      `/api/handoff` 完了時に `REVIEW_HANDOFF #<seq> <handoff.json>` を stdout へ出し、
      `--webhook-url-file` 指定時はその URL へ JSON を POST する。
  review_server.py --workdir DIR --summary
      サーバなしで、承認の状態(承認 / 要修正 / 未承認 / 古い)、指摘の件数、最新 handoff を出す。

承認は内容のハッシュと一緒に記録し、承認後に内容が変わると「古い」になる。
終了コード: 0 = 成功、2 = 入力が不正(作業フォルダが無いなど)。
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import json
import math
import mimetypes
import os
import re
import shutil
import signal
import socket
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))

import assets_ledger  # noqa: E402
import diff_reel  # noqa: E402
import handoff  # noqa: E402
import narration_check  # noqa: E402
import release_check  # noqa: E402
import review_sheet  # noqa: E402
import speech  # noqa: E402
import state_store  # noqa: E402
import yomi  # noqa: E402

PAGE = Path(__file__).resolve().parent.parent / "assets" / "review.html"
# 承認は、構想(plan)と最終動画(video)の 2 点だけ(ADR-0004)。台本・読み・素材は承認しない作業状態で、
# 編集しても承認は失効しない。plan は着手の許可(あとで構想の文書を直しても失効しない。「変更あり」と示す)。
# video は、公開前チェック(機械)と人の確認 4 項目を通したうえでの承認で、動画が変われば失効する。
ITEMS = {
    "plan": ("構成案", "brief.md"),
    "video": ("動画", "video.mp4"),
}
# 画面が版(hash)を使う正本。承認の対象(ITEMS)に、台本の編集・指摘の版(script)を加える
HASHED = {**ITEMS, "script": ("台本", "narration.txt")}
APPROVED, NEEDS_FIX, CLEARED = "承認", "要修正", "未承認"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}
VIDEO_EXT = {".mp4", ".webm", ".mov", ".mkv", ".m4v"}
MAX_BODY = 1_000_000
REPLACE_RETRIES = (
    state_store.REPLACE_RETRIES
)  # 置き換えの再試行(Windows で他のアプリが一瞬開いている場合)
REPLACE_RETRY_DELAY = state_store.REPLACE_RETRY_DELAY
# 画面が「外で変わった」を見る正本(/api/rev)
REV_FILES = (
    "narration.txt",
    "yomi.json",
    "assets.json",
    "notes.json",
    "approvals.json",
    "brief.md",
    "timestamps.json",
    "voiceover.wav",
    "video.mp4",
    "draft.mp4",
    "description.txt",
    "handoff.json",
    diff_reel.REEL,
    diff_reel.MANIFEST,
)
MAX_CONNECTIONS = 128  # 同時に処理する接続の上限(超えた接続はすぐ閉じる)
BODY_DEADLINE = 15.0  # 本文の受信全体の締切(秒)。少しずつ送り続けても切る
CHUNK = 1 << 16


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def store_api_error(e: Exception, key: str = "") -> "ApiError":
    """state_store の例外を API の応答に写す(窓口の契約: 409 / 400 / 503 / 500)。"""
    if isinstance(e, state_store.Conflict):
        what = f"「{key}」" if key else "この項目"
        return ApiError(
            409,
            f"表示後に{what}が変わりました。再読み込みして、内容を確かめてから直してください",
        )
    if isinstance(e, (state_store.Corrupt, state_store.Invalid)):
        return ApiError(400, str(e))
    if isinstance(e, state_store.LockTimeout):
        return ApiError(503, str(e))
    return ApiError(500, str(e))


def validate_approval(item: str, rec) -> None:
    """承認 1 件の検証(state_store の validate に渡す)。不正なら ValueError。"""
    if item not in ITEMS:
        raise ValueError(f"不明な項目: {item!r}")
    if not isinstance(rec, dict) or rec.get("status") not in (APPROVED, NEEDS_FIX):
        raise ValueError("status は 承認 / 要修正")
    if not isinstance(rec.get("hash"), str):
        raise ValueError("hash が要る")
    for k in ("comment", "at"):
        if k in rec and not isinstance(rec[k], str):
            raise ValueError(f"{k} は文字列")
    if "confirmed" in rec:
        c = rec["confirmed"]
        if (
            item != "video"
            or not isinstance(c, list)
            or not all(isinstance(x, str) for x in c)
        ):
            raise ValueError("confirmed は動画の承認だけにある、文字列の配列")


# 書き込みルート: パス → (Workspace のメソッド名, 画面で見た版を示す必須フィールドの組)。
# hash = 対象ファイルの版、expected = 更新する記録そのものの、画面が見た値(新規は null)。
# 書き込みの入口はここに登録する(試験が、表と Workspace の公開メソッドの一致、
# 各ルートの「版が無ければ 400」「壊れた入力で何も書かない」を表から検査する)。
# approve の hash は「未承認に戻す」ときだけ要らない(expected は常に要る)。
ROUTES = {
    "/api/approve": ("approve", ("hash", "expected")),
    "/api/narration": ("edit_narration", ("hash",)),
    "/api/yomi": ("yomi_set", ("expected",)),
    "/api/yomi/delete": ("yomi_delete", ("expected",)),
    "/api/asset": ("asset_set", ("expected",)),
    "/api/note": ("note_set", ("expected",)),
    "/api/handoff": ("create_handoff", ("hash", "expected")),
}
# 読み取り専用の公開メソッド(上の表に無い公開メソッドは、書き込みの入口とみなして試験が止める)
READ_ONLY_METHODS = {
    "state",
    "rev",
    "approvals",
    "approvals_store",
    "read_approvals",
    "source_problem",
    "hash_of",
    "p",
}


class ApprovalsError(ValueError):
    """approvals.json が壊れている(黙って空扱いにすると承認の記録を失う)。"""


def _is_num(v) -> bool:
    try:
        return type(v) in (int, float) and math.isfinite(v)
    except OverflowError:
        return False


def _is_cue_id(v) -> bool:
    return isinstance(v, str) and speech.CUE_ID_RE.fullmatch(v) is not None


def atomic_write(path: Path, data: bytes, mode: int | None = None) -> None:
    """一時ファイル経由で原子的に置き換える。既存ファイルの権限は引き継ぎ、
    新規ファイルは mode(既定 0644)。mkstemp の 0600 をそのまま残さない。"""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(tmp, mode)  # 秘密のファイルは、既存が緩い権限でも必ず引き締める
        elif path.exists():
            shutil.copymode(path, tmp)
        else:
            os.chmod(tmp, 0o644)
        for i in range(REPLACE_RETRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: 他のアプリが一瞬開いているとき
                if i + 1 == REPLACE_RETRIES:
                    raise
                time.sleep(REPLACE_RETRY_DELAY)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


SERVICE = "video-studio-review"
LEGACY_SERVICES = ("conference-video-review",)
PORT_BASE, PORT_SPAN = 8700, 100  # 作業フォルダのパスから決める既定ポートの範囲


def workspace_id(workdir: Path | str) -> str:
    """作業フォルダのパスの識別子(絶対パスそのものは外へ出さない)。"""
    return hashlib.sha256(str(Path(workdir).resolve()).encode("utf-8")).hexdigest()[:12]


def default_port(workdir: Path | str) -> int:
    """作業フォルダのパスから決めた基準ポート(同じフォルダは常に同じ URL。Python の hash() は使わない)。"""
    return PORT_BASE + int(workspace_id(workdir), 16) % PORT_SPAN


def ping(port: int, timeout: float = 0.8) -> dict | None:
    """127.0.0.1:port の確認サーバの /api/ping。このサービスでなければ None。
    総時間の締切(timeout)を持つ(少しずつ答え続ける相手で待ち続けない)。200 以外は本文を待たない。"""
    deadline = time.monotonic() + timeout
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            conn.request("GET", "/api/ping")
            r = conn.getresponse()
            if r.status != 200:
                return None
            body = b""
            while len(body) < 4096:
                if time.monotonic() > deadline:
                    return None
                chunk = r.read1(512)
                if not chunk:
                    break
                body += chunk
        finally:
            conn.close()
        d = json.loads(body)
        return d if isinstance(d, dict) and d.get("service") in (SERVICE, *LEGACY_SERVICES) else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def live_url(workdir: Path | str, port: int | None = None) -> str | None:
    """この作業フォルダの確認サーバが動いていれば、その URL。"""
    port = port or default_port(workdir)
    d = ping(port)
    return (
        f"http://127.0.0.1:{port}/"
        if d and d.get("workspace_id") == workspace_id(workdir)
        else None
    )


def _file_signature(path: Path) -> tuple[int, int]:
    """承認の対象ファイルの、軽い版の署名(大きさと更新時刻)。ロックの中の再確認に使う。"""
    st = path.stat()
    return st.st_size, st.st_mtime_ns


def bytes_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def kind_of(name: str) -> str:
    ext = Path(name).suffix.lower()
    return "image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT else "other"


class Workspace:
    """作業フォルダの読み書き。書き込みは 1 つずつ(ロック)で、置き換えは原子的に行う。"""

    def __init__(self, workdir: Path | str):
        self.dir = Path(workdir).resolve()
        self.lock = threading.Lock()
        self._hash_cache: dict = {}

    def hash_of(self, path: Path) -> str:
        """内容のハッシュ(表示用)。大きな動画を毎回読まないよう、更新時刻とサイズでキャッシュする。
        承認と編集の判定は、キャッシュなしでその場で計算したハッシュで行う。"""
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size)
        hit = self._hash_cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        h = file_hash(path)
        self._hash_cache[path] = (key, h)
        return h

    def p(self, name: str) -> Path:
        return self.dir / name

    # ───── 読み取り ─────
    def _timestamps(self, errors: dict) -> dict | None:
        """timestamps.json を読む。無ければ None。壊れているときは errors に理由を入れて None。"""
        p = self.p("timestamps.json")
        if not p.is_file():
            return None
        try:
            ts = json.loads(p.read_text(encoding="utf-8"))
            subs = ts.get("subtitles") if isinstance(ts, dict) else None
            if not isinstance(subs, list) or not all(
                isinstance(s, dict)
                and isinstance(s.get("text"), str)
                and all(isinstance(s.get(k, s["text"]), str) for k in ("subtitle", "raw_body", "spoken"))
                and (s.get("cue_id") is None or _is_cue_id(s["cue_id"]))
                and _is_num(s.get("start_s"))
                and _is_num(s.get("duration_s"))
                and isinstance(s.get("phrases", []), list)
                and all(
                    isinstance(x, dict) and isinstance(x.get("text"), str)
                    for x in s.get("phrases", [])
                )
                for s in subs
            ):
                raise ValueError("subtitles の形式が不正")
            return ts
        except (ValueError, OSError) as e:
            errors["timestamps"] = f"timestamps.json が読めない: {e}"
            return None

    def _script(self, errors: dict) -> dict:
        subs = (self._timestamps(errors) or {}).get("subtitles", [])
        entries = self._guard(errors, "yomi", lambda: yomi.resolve(None, self.dir), {})
        cues = None
        if self.p("narration.txt").is_file():
            cues = self._guard(errors, "script", lambda: narration_check.parse_cues(
                self.p("narration.txt"), yomi.confirmed(entries),
            ), None)
        stale = False
        if cues is None:
            cues = [speech.Cue(i, s.get("cue_id"), s.get("raw_body", s["text"]),
                               s.get("subtitle", s["text"]), s.get("spoken", s["text"]), "", ())
                    for i, s in enumerate(subs)]
        elif subs:
            stale = len(cues) != len(subs) or any(
                c.subtitle != s.get("subtitle", s["text"])
                or ("cue_id" in s and c.cue_id != s["cue_id"])
                or ("raw_body" in s and c.raw_body != s["raw_body"])
                for c, s in zip(cues, subs)
            )
        timings = self._cue_timings(cues, subs)
        lines = []
        for c in cues:
            s = timings.get(c.index)
            lines.append({
                "index": c.index, "text": c.subtitle, "cue_id": c.cue_id,
                "raw_body": c.raw_body, "spoken": c.spoken,
                "start_s": s["start_s"] if s else None,
                "duration_s": s["duration_s"] if s else None,
                "reading": "|".join(x["text"] for x in s.get("phrases", [])) if s else "",
            })
        audio = "voiceover.wav" if self.p("voiceover.wav").is_file() else None
        return {
            "lines": lines,
            "audio": audio,
            "audio_rev": self._stamp(audio),  # 再合成で差し替わったことを画面が見つける
            "stale": stale,
        }

    @staticmethod
    def _cue_timings(cues: list[speech.Cue], subs: list[dict]) -> dict[int, dict]:
        timed_ids = {s["cue_id"]: s for s in subs if s.get("cue_id")}
        timings = {c.index: timed_ids[c.cue_id] for c in cues if c.cue_id in timed_ids}
        if len(cues) == len(subs):
            pairs = zip(cues, subs)
        else:
            # 古い時刻に ID が無くても、追加・分割で後続の同文行をずらさない。
            blocks = SequenceMatcher(None, [c.subtitle for c in cues], [s["text"] for s in subs],
                                     autojunk=False).get_opcodes()
            pairs = (pair for _, a, b, c, d in blocks for pair in zip(cues[a:b], subs[c:d]))
        for cue, row in pairs:
            if cue.index not in timings and not row.get("cue_id"):
                timings[cue.index] = row
        return timings

    def _yomi(self, errors: dict) -> list[dict]:
        p = self.p("yomi.json")
        if not p.is_file():
            return []
        try:
            raw = (
                yomi.dict_store(p).read().entries
            )  # 1 回の読み取りから、表示と expected を作る
        except state_store.Corrupt as e:
            errors["yomi"] = str(e)
            return []
        out = []
        for k, v in raw.items():
            full = {"status": yomi.CONFIRMED, "note": "", **v}  # 表示は既定値を補う
            out.append(
                {
                    "surface": k,
                    "reading": yomi.format_reading(full["pron"], full["accent"]),
                    "status": full["status"],
                    "note": full["note"],
                    "entry": v,  # 補完前の生の値。画面が「見た値」として更新に添える(比較交換)
                }
            )
        return out

    def _assets(self, errors: dict) -> list[dict]:
        p = self.p("assets.json")
        if not p.is_file():
            return []
        try:
            raw = (
                assets_ledger.store(p).read().entries
            )  # 1 回の読み取りから、表示と expected を作る
            rows = assets_ledger.rows_from_entries(raw)
        except (ValueError, assets_ledger.state_store.StoreError) as e:
            errors["assets"] = str(e)
            return []
        out = []
        for r in rows:
            d = dict(r)
            d["kind"] = kind_of(r["ファイル"])
            d["url"] = "/files/" + quote(r["ファイル"])
            d["credit"] = assets_ledger.short_credit(r)
            d["exists"] = self.p(r["ファイル"]).is_file()
            d["entry"] = raw[
                r["ファイル"]
            ]  # 画面が「見た値」として更新に添える(比較交換)
            out.append(d)
        return out

    def _notes(self, cues: list[dict]) -> list[dict]:
        """表示と expected は同じ読み取り結果から取得する。"""
        notes = review_sheet.read_notes(self.dir, current_cues=cues or None)
        for n in notes:
            cue = cues[n["line"] - 1] if cues and not n["stale"] else None
            t = cue["start_s"] if cue else None
            n.update(start=review_sheet.mmss(t) if t is not None else "",
                     text_changed=bool(cue and n["text"] != cue["text"]),
                     proposed_at=n.get("proposed_at"), proposal=n.get("proposal"))
        return notes

    def _read_handoff(self) -> dict | None:
        try:
            latest = handoff.read_handoff(self.dir)
            json.dumps(latest, allow_nan=False)
            return latest
        except (state_store.Corrupt, ValueError, RecursionError) as e:
            raise ValueError(f"handoff.json が読めない: {e}") from e

    def _diff_manifest(self) -> dict:
        try:
            doc = json.loads(self.p(diff_reel.MANIFEST).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"has_reel": False, "segments": []}
        except RecursionError as e:
            raise ValueError("diff_manifest.json の入れ子が深すぎます") from e
        if (
            not isinstance(doc, dict) or not isinstance(intervals := doc.get("intervals"), list)
            or not isinstance(has_reel := doc.get("has_reel"), bool)
            or (has_reel and not intervals)
        ):
            raise ValueError("diff_manifest.json の区間が不正")
        # ビルド側の本編区間を、画面でシークできる連結後の時刻に投影する。
        segments, reel_start, source_end = [], 0.0, 0.0
        for interval in intervals:
            if (
                not isinstance(interval, dict) or not _is_num(start := interval.get("start_s"))
                or not _is_num(end := interval.get("end_s")) or not source_end <= start < end
                or not isinstance(cues := interval.get("cues"), list)
            ):
                raise ValueError("diff_manifest.json の開始・終了時刻または cues が不正")
            segment_cues = []
            for cue in cues:
                if (
                    not isinstance(cue, dict) or type(cue.get("line")) is not int or cue["line"] < 1
                    or (cue.get("cue_id") is not None and not _is_cue_id(cue["cue_id"]))
                    or not _is_num(cue.get("start_s")) or not _is_num(cue.get("end_s"))
                    or not isinstance(cue.get("reading"), str)
                    or not all(isinstance(cue.get(k), list) and all(isinstance(x, str) for x in cue[k])
                               for k in ("reasons", "note_ids"))
                ):
                    raise ValueError("diff_manifest.json の cue が不正")
                segment_cues.append({k: cue.get(k) for k in (
                    "line", "cue_id", "start_s", "end_s", "reading", "reasons", "note_ids",
                )})
            r_start = interval.get("reel_start_s")
            if r_start is not None:
                if not _is_num(r_start) or r_start < 0:
                    raise ValueError("diff_manifest.json の reel_start_s が不正")
                seg_reel_start = round(float(r_start), 9)
            else:
                seg_reel_start = round(reel_start, 9)
            r_end = interval.get("reel_end_s")
            if r_end is not None:
                if not _is_num(r_end) or r_end < seg_reel_start:
                    raise ValueError("diff_manifest.json の reel_end_s が不正")
                reel_start = float(r_end)
            else:
                reel_start = seg_reel_start + (end - start)
            segments.append({"source_start_s": start, "source_end_s": end,
                             "reel_start_s": seg_reel_start, "cues": segment_cues})
            source_end = end
        return {"has_reel": has_reel and bool(segments), "segments": segments}

    def _shown_video(self) -> tuple[str | None, str | None]:
        for kind, name in (("final", "video.mp4"), ("draft", "draft.mp4")):
            if self.p(name).is_file():
                return kind, name
        return None, None

    def approvals_store(self) -> state_store.Store:
        return state_store.Store(self.p("approvals.json"), validate=validate_approval)

    def read_approvals(self) -> dict:
        """approvals.json の生の記録。無ければ {}。壊れていれば ApprovalsError(黙って空にしない)。"""
        try:
            return self.approvals_store().read().entries
        except state_store.Corrupt as e:
            hint = (
                "旧形式(台本・読み・素材の承認が入っている)。承認は構成案と動画の 2 点だけになった。"
                "approvals.json を別名に退避して承認し直してください"
                if "不明な項目" in str(e)
                else "内容を確認して直すか、別名に退避してから承認し直してください"
            )
            raise ApprovalsError(f"approvals.json が壊れている({e})。{hint}") from e

    def approvals(self, fresh: bool = False) -> dict:
        """承認の状態(現在の内容とのハッシュ比較つき)。壊れていれば ApprovalsError。
        fresh=True はキャッシュを使わず、その場でハッシュを計算する(ゲート・要約用)。"""
        out = {}
        for item, rec in self.read_approvals().items():
            f = self.p(ITEMS[item][1])
            if not f.is_file():
                now = ""
            else:
                now = file_hash(f) if fresh else self.hash_of(f)
            differs = rec.get("hash") != now
            if item == "plan":  # 着手の許可: 失効しない。承認後に変わったことだけ示す
                out[item] = {**rec, "stale": False, "changed": differs}
            else:
                out[item] = {**rec, "stale": differs}
        return out

    def source_problem(self, item: str) -> str | None:
        """承認の対象の正本が読めないときの理由(読めれば None)。ゲートで使う。"""
        try:
            if item == "plan" and self.p("brief.md").is_file():
                self.p("brief.md").read_text(
                    encoding="utf-8"
                )  # 表示できない構成案は承認しない
        except (ValueError, OSError) as e:
            return str(e)
        return None

    def _guard(self, errors: dict, key: str, fn, default):
        try:
            return fn()
        except (ValueError, OSError) as e:
            errors[key] = str(e)
            return default

    def rev(self) -> dict:
        """正本の大きさと更新時刻から作る短い文字列。画面が「外で変わったか」を安価に見る用
        (内容の読み取り・ハッシュ計算はしない)。"""
        parts = []
        for name in REV_FILES:
            try:
                st = self.p(name).stat()
                parts.append(f"{name}:{st.st_size}:{st.st_mtime_ns}")
            except OSError:
                parts.append(f"{name}:-")
        return {"rev": hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]}

    def _stamp(self, name: str | None) -> str:
        """ファイルの大きさと更新時刻(画面が動画の差し替えを見つける用)。"""
        if not name:
            return ""
        try:
            st = self.p(name).stat()
        except OSError:
            return ""
        return f"{st.st_size}:{st.st_mtime_ns}"

    def state(self) -> dict:
        errors: dict = {}
        brief = self.p("brief.md")
        # ハッシュは内容を読む**前**に取る。読む最中に外部で変わっても、未確認の版を
        # 承認しない(変わったら承認は 409 になり、安全側に倒れる)。
        hashes = {
            item: (self.hash_of(self.p(f)) if self.p(f).is_file() else None)
            for item, (_, f) in HASHED.items()
        }
        video_kind, shown = self._shown_video()
        draft_file = "draft.mp4" if self.p("draft.mp4").is_file() else None
        draft_newer = False
        if draft_file and self.p("video.mp4").is_file():
            try:
                draft_newer = self.p(draft_file).stat().st_mtime_ns > self.p("video.mp4").stat().st_mtime_ns
            except OSError:
                draft_newer = False
        script = self._guard(errors, "script", lambda: self._script(errors),
                             {"lines": [], "audio": None, "stale": False})
        latest = self._guard(errors, "handoff", self._read_handoff, None)
        reel = diff_reel.REEL if self.p(diff_reel.REEL).is_file() else None
        manifest = self._guard(errors, "diff_manifest", self._diff_manifest,
                               {"has_reel": False, "segments": []})
        return {
            "workdir": str(self.dir),
            "script": script,
            "yomi": self._guard(errors, "yomi", lambda: self._yomi(errors), []),
            "yomi_layers": yomi.describe_layers(self.dir),
            "assets": self._guard(errors, "assets", lambda: self._assets(errors), []),
            "notes": self._guard(errors, "notes", lambda: self._notes(script["lines"]), []),
            "approvals": self._guard(errors, "approvals", self.approvals, {}),
            "hashes": hashes,
            "video": shown,  # 画面で見せる動画(最終がなければ下書き)
            "video_rev": self._stamp(shown),
            "video_kind": video_kind,
            "draft_video": draft_file,
            "draft_video_rev": self._stamp(draft_file),
            "draft_newer": draft_newer,
            "diff_reel": reel,
            "diff_reel_rev": self._stamp(reel),
            "diff_manifest": manifest,
            "handoff": latest,
            "handoff_entry": latest,
            "release": release_check.report(self.dir),
            "release_rev": release_check.release_rev(self.dir),  # 人の確認の対象の版
            "brief": self._guard(
                errors,
                "brief",
                lambda: brief.read_text(encoding="utf-8") if brief.is_file() else "",
                "",
            ),
            "errors": errors,
        }

    # ───── 書き込み ─────
    def approve(self, body: dict) -> dict:
        item, status = body.get("item"), body.get("status")
        if not isinstance(item, str) or item not in ITEMS:
            raise ApiError(400, f"item は {' / '.join(ITEMS)} のどれか")
        if status not in (APPROVED, NEEDS_FIX, CLEARED):
            raise ApiError(400, f"status は {APPROVED} / {NEEDS_FIX} / {CLEARED}")
        comment = str(body.get("comment", "")).strip()
        target = self.p(ITEMS[item][1])
        given = body.get("hash")
        if status != CLEARED and (not isinstance(given, str) or not given):
            raise ApiError(400, "hash が要る(画面で見た版のハッシュ)")
        expected = self._expected(body)  # 画面が見たこの項目の承認記録(無ければ null)
        if expected:  # 画面に出すために計算した値(stale・changed)は記録の一部ではない
            expected = {
                k: v for k, v in expected.items() if k not in ("stale", "changed")
            }
        if status == APPROVED and (problem := self.source_problem(item)):
            raise ApiError(
                400, f"読めない正本は承認できません(先に直してください): {problem}"
            )
        changed = ApiError(
            409,
            f"表示後に {target.name} が変わりました。再読み込みして、内容を確かめてから承認してください",
        )
        sig = None
        if status != CLEARED:
            if not target.is_file():
                raise ApiError(400, f"対象のファイルが無い: {target.name}")
            sig = _file_signature(target)
            if file_hash(target) != given:  # 重いハッシュ計算はロックの外で行う
                raise changed

        def guard():  # ロックの中では、軽い確認(大きさと更新時刻が、ハッシュを取った時から不変)だけ行う
            if sig is not None and _file_signature(target) != sig:
                raise changed

        confirmed = None
        if item == "video" and status == APPROVED:
            confirmed = body.get("confirmed")
            if not isinstance(confirmed, list) or not all(
                isinstance(x, str) for x in confirmed
            ):
                raise ApiError(400, "confirmed が要る(人が確かめた項目の配列)")
            lacking = [i for i in release_check.HUMAN_IDS if i not in confirmed]
            if lacking:
                raise ApiError(
                    400, "公開前に人が確かめる項目が未確認です: " + "、".join(lacking)
                )
            rev = body.get("release_rev")
            if not isinstance(rev, str) or not rev:
                raise ApiError(
                    400, "release_rev が要る(画面で確かめた動画・説明文・台帳の版)"
                )
            if rev != release_check.release_rev(self.dir):
                raise ApiError(
                    409,
                    "確認した後に、動画・説明文・素材台帳が変わりました。"
                    "再読み込みして、人の確認 4 項目をやり直してください",
                )
            if fails := release_check.failures(release_check.machine_checks(self.dir)):
                raise ApiError(400, "公開前チェックが通りません: " + " / ".join(fails))
        new = (
            None
            if status == CLEARED
            else {
                "status": status,
                "comment": comment,
                "hash": given,
                "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                **(
                    {"confirmed": sorted(set(confirmed)), "release_rev": rev}
                    if confirmed is not None
                    else {}
                ),
            }
        )
        try:
            self.approvals_store().update(
                item, expected, new, guard=guard if sig else None
            )
        except state_store.Corrupt as e:
            raise ApiError(
                409,
                f"approvals.json が壊れている({e})。内容を確認して直すか、"
                "別名に退避してから承認し直してください",
            ) from e
        except state_store.StoreError as e:
            raise store_api_error(e, item) from e
        return {"ok": True}

    @staticmethod
    def _changed_script() -> ApiError:
        return ApiError(409, "表示後に narration.txt が変わりました。再読み込みして、内容を確かめてください")

    @staticmethod
    def _script_hash(body: dict) -> str:
        given = body.get("hash")
        if not isinstance(given, str) or not given:
            raise ApiError(400, "hash が要る(画面で見た台本のハッシュ)")
        return given

    @staticmethod
    def _edit_text(body: dict, field: str) -> str:
        text = body.get(field)
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, f"{field}: 本文が空")
        if text.splitlines() != [text] or "```" in text:
            raise ApiError(400, f"{field}: 本文は箇条書きの 1 行にする")
        return text.strip()

    @staticmethod
    def _narration_rows(lines: list[str]) -> list[tuple[int, str, str, str]]:
        rows = []
        in_block = False
        for i, ln in enumerate(lines):
            if not in_block:
                in_block = re.match(r"^subtitles:\s*$", ln) is not None
                continue
            m = re.fullmatch(r"([ \t]*-[ \t]*)(.*?)(\r\n|\n|\r|)", ln)
            if m:
                rows.append((i, *m.groups()))
            elif ln.strip() and not ln[0].isspace():
                break
        return rows

    @staticmethod
    def _narration_edit(raw: bytes, idx: int, op: str, text: str,
                        second: str | None, assign: bool) -> bytes:
        lines = raw.decode("utf-8").splitlines(keepends=True)
        rows = Workspace._narration_rows(lines)
        if not rows or idx >= len(rows):
            raise ValueError(f"{idx} 行目は台本に無い")
        items = [item for _, _, item, _ in rows]
        cues = speech.parse_cues(items)
        used = {c.cue_id for c in cues if c.cue_id is not None}

        def added(item: str) -> str:
            if (used or assign) and speech.parse_cue_item(item).cue_id is None:
                n = 1
                while f"c{n:03d}" in used:
                    n += 1
                return f"[#c{n:03d}] {item}"
            return item

        i, prefix, _, eol = rows[max(0, idx)]
        newline = eol or next((end for _, _, _, end in rows if end), "\n")
        if op == "insert":
            text = added(text)
            speech.parse_cues(items[:idx + 1] + [text] + items[idx + 1:])
            if idx == -1:
                lines.insert(i, f"{prefix}{text}{newline}")
            else:
                if not eol:
                    lines[i] += newline
                lines.insert(i + 1, f"{prefix}{text}{eol}")
        else:
            given_id = speech.parse_cue_item(text).cue_id
            if cid := cues[idx].cue_id:
                if given_id is None:
                    text = f"[#{cid}] {text}"
                elif given_id != cid:
                    raise ValueError(f"既存の cue ID {cid} は変更できません")
            if given_id is not None:
                used.add(given_id)
            edited = [text] if second is None else [text, added(second)]
            speech.parse_cues(items[:idx] + edited + items[idx + 1:])
            lines[i] = newline.join(prefix + item for item in edited) + eol
        return "".join(lines).encode("utf-8")

    def edit_narration(self, body: dict) -> dict:
        op = body.get("op", "replace")
        if op not in ("replace", "split", "insert"):
            raise ApiError(400, "op は replace / split / insert")
        idx = body.get("index")
        if type(idx) is not int or idx < (-1 if op == "insert" else 0):
            raise ApiError(400, "index は 0 以上の整数(insert の先頭追加だけ -1)")
        text = self._edit_text(body, "text")
        second = self._edit_text(body, "second_text") if op == "split" else None
        assign = body.get("assign_cue_id", False)
        if type(assign) is not bool:
            raise ApiError(400, "assign_cue_id は真偽値")
        given = self._script_hash(body)
        p = self.p("narration.txt")
        with self.lock:
            try:
                raw = p.read_bytes()
            except FileNotFoundError as e:
                raise ApiError(400, "narration.txt が無い") from e
            if bytes_hash(raw) != given:
                raise self._changed_script()
            try:
                new = self._narration_edit(raw, idx, op, text, second, assign)
            except ValueError as e:
                raise ApiError(400, f"台本の記法が不正: {e}") from e
            atomic_write(self.p("narration.txt.bak"), raw)
            try:
                atomic_write(p, new)
            except PermissionError:
                raise ApiError(
                    503,
                    "narration.txt を置き換えられません。他のアプリ(エディタ・ウイルス対策など)で"
                    "開いているか、読み取り専用になっています。閉じて、もう一度保存してください"
                    "(内容は元のままです)",
                )
        return {"ok": True, "needs_resynthesis": True}

    @staticmethod
    def _expected(body: dict):
        """画面が見た、その項目の値(新規は null)。無ければ 400。"""
        if "expected" not in body:
            raise ApiError(400, "expected が要る(画面で見たその項目の値。新規は null)")
        exp = body["expected"]
        if exp is not None and not isinstance(exp, dict):
            raise ApiError(400, "expected は項目の値(辞書)か null")
        return exp

    def yomi_set(self, body: dict) -> dict:
        surface = str(body.get("surface", "")).strip()
        if not surface or "\n" in surface or "\r" in surface:
            raise ApiError(400, "表記が空か不正")
        status = body.get("status", yomi.CONFIRMED)
        if status not in (yomi.CONFIRMED, yomi.CANDIDATE):
            raise ApiError(400, f"状態は {yomi.CONFIRMED} か {yomi.CANDIDATE}")
        try:
            entry = yomi.make_entry(
                str(body.get("reading", "")).strip(),
                status,
                str(body.get("note", "")).strip(),
            )
        except ValueError as e:
            raise ApiError(400, f"読みが不正: {e}") from e
        expected = self._expected(body)
        try:
            yomi.dict_store(self.p("yomi.json")).update(surface, expected, entry)
        except state_store.StoreError as e:
            raise store_api_error(e, surface) from e
        return {"ok": True}

    def yomi_delete(self, body: dict) -> dict:
        surface = str(body.get("surface", "")).strip()
        expected = self._expected(body)
        if expected is None:
            raise ApiError(400, f"この動画の辞書に無い: {surface}")
        try:
            yomi.dict_store(self.p("yomi.json")).update(surface, expected, None)
        except state_store.StoreError as e:
            raise store_api_error(e, surface) from e
        return {"ok": True}

    def asset_set(self, body: dict) -> dict:
        status = body.get("status")
        if status not in assets_ledger.STATUSES:
            raise ApiError(400, f"状態は {' / '.join(assets_ledger.STATUSES)}")
        p = self.p("assets.json")
        if not p.is_file():
            raise ApiError(400, "assets.json が無い")
        name = body.get("file")
        if not isinstance(name, str) or not name:
            raise ApiError(400, "file が要る(台帳のファイル名)")
        expected = self._expected(body)
        if expected is None:
            raise ApiError(400, f"台帳に無い: {name}")
        new = {**expected, "状態": status, "メモ": str(body.get("note", "")).strip()}
        try:
            assets_ledger.store(p).update(name, expected, new)
        except assets_ledger.state_store.StoreError as e:
            raise store_api_error(e, name) from e
        return {"ok": True}

    def note_set(self, body: dict) -> dict:
        """見た台本の行と、指摘の生の値(expected)に束縛して書く。"""
        line = body.get("line")
        if type(line) is not int or line < 1:
            raise ApiError(400, "line は 1 以上の整数(いま見ている行)")
        text = body.get("text")
        if not isinstance(text, str) or not text:
            raise ApiError(400, "text が要る(画面で見たその行の本文)")
        raw_note = body.get("note", "")
        if not isinstance(raw_note, str):
            raise ApiError(400, "note は文字列")
        note = raw_note.strip()
        status = body.get("status", review_sheet.OPEN)
        if status not in review_sheet.STATUSES:
            raise ApiError(400, "status は open / proposed / fixed")
        proposal = body.get("proposal")
        if proposal is not None and (not isinstance(proposal, str) or status == review_sheet.OPEN):
            raise ApiError(400, "proposal は proposed / fixed のときだけ(文字列)")
        expected = self._expected(body)
        seen = expected or {}
        seen_id, cue_id = seen.get("cue_id"), body.get("cue_id")
        if any(cid is not None and not _is_cue_id(cid) for cid in (seen_id, cue_id)):
            raise ApiError(400, "cue_id が不正")
        if seen_id and cue_id and seen_id != cue_id:
            raise ApiError(409, "指摘の cue ID が違います。再読み込みしてください")
        narr = self.p("narration.txt")
        if not narr.is_file():
            raise ApiError(400, "narration.txt が無い")
        old_text = seen.get("text")
        legacy_key = review_sheet.note_key(old_text if isinstance(old_text, str) else text)
        old_key = f"c:{seen_id}" if seen_id else legacy_key
        status_only = seen.get("note") == note and old_text == text and proposal is None
        changed = ApiError(409, "その行の本文が変わりました。再読み込みして、確かめてから書いてください")
        store = review_sheet.notes_store(self.dir)

        def current_cues() -> list[speech.Cue]:
            try:
                return narration_check.parse_cues(narr)
            except (ValueError, OSError) as e:
                raise ApiError(400, f"台本が読めない: {e}") from e

        def current_position(cues: list[speech.Cue]) -> speech.Cue | None:
            if cid := (cue_id or seen_id):
                return next((c for c in cues if c.cue_id == cid and c.subtitle == text), None)
            matches = [c for c in cues if c.subtitle == text]
            if expected is not None:
                entries = store.read().entries
                match = review_sheet._legacy_binding(
                    [(c.index + 1, c.cue_id) for c in matches], entries, seen.get("line"),
                )
                if match is None and matches:
                    raise state_store.Conflict()  # 一致する行はすべて cue ID の指摘で占有されている
                return cues[match[0] - 1] if match else None
            return next((c for c in matches if c.index + 1 == line), matches[0] if matches else None)

        try:
            with self.lock:
                if not note:
                    key = old_key if expected is not None or cue_id is None else f"c:{cue_id}"
                    store.update(key, expected, None)
                    return {"ok": True, "id": key}

                if expected is not None and not seen_id and text != old_text:
                    raise changed  # 本文キーの指摘を別の本文へ付け替えない
                # 古い指摘も、本文を触らず状態だけなら変更できる。
                status_without_binding = status_only and (seen_id or ("cue_id" in body and cue_id is None))
                pos = None if status_without_binding else current_position(current_cues())
                if pos is None and not status_only:
                    raise changed
                cid = seen_id or (pos.cue_id if pos else None)
                key = f"c:{cid}" if cid else legacy_key
                promoting = expected is not None and key != old_key

                def guard():
                    if status_only and not promoting:
                        return
                    cues = current_cues()
                    now = current_position(cues)
                    if now is None or now.cue_id != pos.cue_id or now.index != pos.index:
                        raise changed
                    if expected is None and cid:
                        # 古い画面の「新規」で、同じ cue に結び付いた旧指摘を隠さない。
                        bound = review_sheet.read_notes(self.dir, current_cues=cues)
                        if any(n["cue_id"] == cid and not n["stale"] for n in bound):
                            raise state_store.Conflict()

                at = review_sheet.now_iso()
                new = review_sheet.make_entry(
                    pos.index + 1 if pos else seen.get("line", line),
                    old_text if cid and expected is not None else text, note,
                    status=status, at=at, cue_id=cid, fixed_at=seen.get("fixed_at"),
                    proposed_at=(seen.get("proposed_at") or (at if status == review_sheet.PROPOSED else None))
                    if status != review_sheet.OPEN else None,
                    proposal=(proposal if proposal is not None else seen.get("proposal"))
                    if status != review_sheet.OPEN else None,
                )
                if promoting:
                    store.update_many({old_key: (expected, None), key: (None, new)}, guard=guard)
                else:
                    store.update(key, expected, new, guard=guard)
        except state_store.StoreError as e:
            raise store_api_error(e) from e
        return {"ok": True, "id": key}

    def create_handoff(self, body: dict) -> dict:
        given = self._script_hash(body)
        expected = self._expected(body)
        narr = self.p("narration.txt")

        def guard():
            try:
                current = file_hash(narr)
            except FileNotFoundError:
                current = None
            if current != given:
                raise self._changed_script()

        try:
            with self.lock:
                guard()
                # 内容が同じ台本について、見た latest と一致する場合だけ次の番号を記録する。
                if self._read_handoff() != expected:
                    raise state_store.Conflict()
                kind, video = self._shown_video()
                hashes = {"script": given, **{
                    key: self.hash_of(self.p(name)) if name and self.p(name).is_file() else None
                    for key, name in (("yomi", "yomi.json"), ("assets", "assets.json"),
                                      ("notes", "notes.json"), ("video", video))
                }}
                errors: dict = {}
                script = self._script(errors)
                if errors.keys() & {"script", "yomi"}:
                    raise ValueError(" / ".join(errors[k] for k in ("script", "yomi") if k in errors))
                notes = [n for n in self._notes(script["lines"]) if n["status"] != review_sheet.FIXED]
                entry = handoff.create_handoff(
                    self.dir, expected=expected, video_kind=kind, base_hashes=hashes,
                    target_cue_ids=list(dict.fromkeys(n["cue_id"] for n in notes if n["cue_id"] and not n["stale"])),
                    target_note_ids=[n["id"] for n in notes],
                    open_notes=[n for n in notes if n["status"] == review_sheet.OPEN],
                    proposed_notes=[n for n in notes if n["status"] == review_sheet.PROPOSED],
                    yomi_candidates=yomi.candidates_in(yomi.resolve(None, self.dir)),
                    script_stale=script["stale"], guard=guard,
                )
        except state_store.StoreError as e:
            raise store_api_error(e, "handoff") from e
        except ValueError as e:
            raise ApiError(400, str(e)) from e
        return {"ok": True, "handoff": entry}


def gate_problems(ws: Workspace, required: list[str]) -> list[str]:
    """必要な承認が揃っていない理由(空なら通過)。承認済みでも、正本が読めないと停止。
    approvals.json が壊れていれば ApprovalsError。"""
    ap = ws.approvals(fresh=True)  # 安全の要。表示用のキャッシュを信じない
    out = []
    for item in required:
        label = ITEMS[item][0]
        rec = ap.get(item)
        if rec is None:
            out.append(f"{label}: {CLEARED}")
        elif rec["stale"]:
            out.append(f"{label}: 古い(承認後に変更)")
        elif rec["status"] == NEEDS_FIX:
            out.append(f"{label}: {NEEDS_FIX}({rec.get('comment', '')})")
        elif msg := ws.source_problem(item):
            out.append(f"{label}: 読めない({msg})")
        elif item == "video":
            # 承認の後に、公開前チェックの前提が崩れていないか(候補の読み・未対応の指摘・仮の素材など)
            lacking = [
                i for i in release_check.HUMAN_IDS if i not in rec.get("confirmed", [])
            ]
            if lacking:
                out.append(f"{label}: 人の確認が不足({'、'.join(lacking)})")
            for f in release_check.failures(release_check.machine_checks(ws.dir)):
                out.append(f"{label}: 公開前チェックが通らない: {f}")
    return out


def summary_lines(ws: Workspace) -> tuple[list[str], bool]:
    """(行, 問題なしか)。approvals.json が壊れていれば ApprovalsError。
    指摘を読めない(notes.json が壊れている)ときは、問題ありを返す。"""
    ap = ws.approvals(fresh=True)
    out = []
    for item, (label, _) in ITEMS.items():
        rec = ap.get(item)
        if rec is None:
            state = CLEARED
        elif rec["stale"]:
            state = "古い"
        elif rec["status"] == APPROVED and rec.get("changed"):
            state = "承認(承認後に変更あり)"
        elif rec["status"] == NEEDS_FIX:
            state = f"要修正({rec['comment']})" if rec.get("comment") else NEEDS_FIX
        else:
            state = APPROVED
        out.append(f"{label}: {state}")
    ok = True
    try:
        notes = ws._notes(ws._script({})["lines"])
        open_n = sum(n["status"] == review_sheet.OPEN for n in notes)
        proposed_n = sum(n["status"] == review_sheet.PROPOSED for n in notes)
        fixed_n = sum(n["status"] == review_sheet.FIXED for n in notes)
        out.append(f"指摘 {open_n} 件(対応済み {fixed_n} 件) / 確認待ち {proposed_n} 件")
    except (ValueError, OSError) as e:
        ok = False
        out.append(f"指摘: 読めない({e})")
    try:
        latest = ws._read_handoff()
        out.append(f"最新 handoff: #{latest['seq']}" if latest else "最新 handoff: なし")
    except (ValueError, OSError) as e:
        out.append(f"最新 handoff: 読めない({e})")
    return out, ok


# ───────────── HTTP ─────────────


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """`bytes=a-b` / `a-` / `-n` を (開始, 終了) に。満たせなければ ValueError。"""
    if size <= 0:
        raise ValueError("range")
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not m or (m.group(1) == "" and m.group(2) == ""):
        raise ValueError("range")
    a, b = m.groups()
    if a == "":
        n = int(b)
        if n == 0:
            raise ValueError("range")
        return max(size - n, 0), size - 1
    start = int(a)
    end = min(int(b), size - 1) if b else size - 1
    if start >= size or end < start:
        raise ValueError("range")
    return start, end


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        # スレッドを作る前に上限を確かめる(超えた接続はすぐ閉じ、資源を使い切らせない)
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    # Windows の SO_REUSEADDR は同じポートへの二重バインドを許してしまうので、使わない
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        """ブラウザが接続を閉じただけのエラーでログを埋めない(それ以外は従来どおり表示)。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def inline_safe(ctype: str) -> bool:
    """ブラウザの中で表示してよい型(画像・動画・音声)。SVG は直接開くとスクリプトを実行できるので除く。"""
    base = ctype.split(";")[0].strip().lower()
    return base != "image/svg+xml" and base.split("/")[0] in ("image", "video", "audio")


def _parse_allowed_origin(raw: str) -> tuple[str, str]:
    """明示オプトインのリバースプロキシ用オリジン(例: Tailscale Serve)を厳密検証する。"""
    s = raw.strip()
    if not s or "*" in s or any(c.isspace() for c in s):
        raise ValueError(f"--allow-origin が不正: {raw!r}")
    u = urlparse(s)
    if (
        u.scheme not in ("http", "https")
        or not u.netloc
        or u.username is not None
        or u.password is not None
        or u.path not in ("", "/")
        or u.params or u.query or u.fragment
    ):
        raise ValueError(f"--allow-origin は scheme://host[:port] 形式が必要: {raw!r}")
    return f"{u.scheme}://{u.netloc}", u.netloc


def _load_webhook_url(path: str | Path) -> str:
    """`--webhook-url-file` から通知先 URL を読み込み、https または loopback http のみ許可する。"""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"--webhook-url-file が見つからない: {p}")
    url = p.read_text(encoding="utf-8").strip()
    u = urlparse(url)
    is_loopback = u.hostname in ("127.0.0.1", "localhost", "::1")
    if not url or any(c.isspace() for c in url) or not u.netloc:
        raise ValueError("--webhook-url-file の URL が不正")
    if u.scheme == "https" or (u.scheme == "http" and is_loopback):
        return url
    raise ValueError("--webhook-url-file は https:// または loopback の http:// のみ許可")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = build_opener(_NoRedirect())


def _post_webhook(url: str, payload: dict) -> dict:
    """handoff 完了を外部 webhook へ POST する(リダイレクト追従せず、URL・トークンは返さない)。"""
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = Request(
        url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=5.0) as resp:
            code = getattr(resp, "status", None) or resp.getcode()
            return {"sent": 200 <= int(code) < 300, "status": int(code)}
    except Exception as e:
        code = getattr(e, "code", None)
        if hasattr(e, "close"):
            try:
                e.close()
            except Exception:
                pass
        return {
            "sent": False,
            "status": int(code) if isinstance(code, int) else None,
            "error": type(e).__name__,
        }


def make_server(
    workdir,
    port: int = 0,
    host="127.0.0.1",
    allow_origins: tuple[str, ...] = (),
    webhook_url: str | None = None,
    on_handoff=None,
):
    ws = Workspace(workdir)
    parsed = [_parse_allowed_origin(o) for o in allow_origins]
    extra_origins = tuple(o for o, _ in parsed)
    extra_hosts = tuple(h for _, h in parsed)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "review"
        timeout = 10  # 1 回の受信の待ち時間。本文全体は BODY_DEADLINE でも切る

        def log_message(self, *a):  # 静かに
            pass

        # ── 共通 ──
        def end_headers(self):
            self._security_headers()
            super().end_headers()

        def _security_headers(self):
            # 他サイトからの埋め込み・MIME の推測を拒否する(全応答で共通)
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")

        def _send(self, status: int, body: bytes, ctype: str, extra=None, close=False):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if close:  # 未読の本文が残る接続は再利用しない
                self.send_header("Connection", "close")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj, close=False):
            self._send(
                status,
                json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                "application/json; charset=utf-8",
                close=close,
            )

        def _internal_error(self):
            traceback.print_exc()  # 詳細はサーバのログだけ。画面には返さない
            try:
                self._json(
                    500, {"error": "内部エラー(サーバのログを見てください)"}, close=True
                )
            except OSError:
                pass

        def _authorized(self) -> bool:
            port_ = self.server.server_address[1]
            if self.headers.get("Host", "") not in (
                f"127.0.0.1:{port_}",
                f"localhost:{port_}",
                *extra_hosts,
            ):
                return False
            origin = self.headers.get("Origin")
            if origin is not None and origin not in (
                f"http://127.0.0.1:{port_}",
                f"http://localhost:{port_}",
                *extra_origins,
            ):
                return False  # 他のサイトからの要求(ブラウザは Origin を付ける)
            return True

        # ── GET ──
        def do_GET(self):
            u = urlparse(self.path)
            if not self._authorized():
                return self._json(403, {"error": "forbidden"})
            try:
                if u.path == "/":
                    return self._send(
                        200, PAGE.read_bytes(), "text/html; charset=utf-8"
                    )
                if (
                    u.path == "/api/ping"
                ):  # 同じフォルダのサーバが動いているかの確認用(絶対パスは返さない)
                    return self._json(
                        200,
                        {
                            "service": SERVICE,
                            "version": 1,
                            "workspace_id": workspace_id(ws.dir),
                        },
                    )
                if u.path == "/api/state":
                    return self._json(200, ws.state())
                if u.path == "/api/rev":
                    return self._json(200, ws.rev())
                if u.path.startswith("/files/"):
                    return self._file(u.path[len("/files/") :])
            except ApiError as e:
                return self._json(e.status, {"error": e.message})
            except Exception:
                return self._internal_error()
            self._json(404, {"error": "not found"})

        def _file(self, rel_quoted: str):
            rel = unquote(rel_quoted)
            if (
                not rel
                or rel.startswith("/")
                or "\x00" in rel
                or ".." in Path(rel).parts
            ):
                return self._json(404, {"error": "not found"})
            p = (ws.dir / rel).resolve()
            if not p.is_relative_to(ws.dir) or not p.is_file():
                return self._json(404, {"error": "not found"})
            try:
                f = p.open(
                    "rb"
                )  # 先に開き、開いた実体の大きさで長さを決める(差し替え・短縮に備える)
            except OSError:
                return self._json(404, {"error": "not found"})
            with f:
                size = os.fstat(f.fileno()).st_size
                ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
                status, start, end, extra = 200, 0, size - 1, {"Accept-Ranges": "bytes"}
                rng = self.headers.get("Range")
                if rng:
                    try:
                        start, end = parse_range(rng, size)
                    except ValueError:
                        return self._send(
                            416, b"", "text/plain", {"Content-Range": f"bytes */{size}"}
                        )
                    status = 206
                    extra["Content-Range"] = f"bytes {start}-{end}/{size}"
                length = end - start + 1 if size else 0
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-cache")
                if not inline_safe(
                    ctype
                ):  # メディア以外は表示せず保存に回す(スクリプトを実行させない)
                    self.send_header("Content-Disposition", "attachment")
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    f.seek(start)
                    left = length
                    while left > 0:
                        chunk = f.read(min(CHUNK, left))
                        if not chunk:
                            self.close_connection = True  # 宣言した長さに足りない: 接続を閉じる(応答の境界を壊さない)
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
                except OSError:
                    self.close_connection = True

        def _read_body(self, n: int) -> bytes:
            """宣言した長さの本文を、総締切つきで読む。足りなければ 400、遅すぎれば 408(接続は閉じる)。"""
            deadline = time.monotonic() + BODY_DEADLINE
            buf = bytearray()
            while len(buf) < n:
                if time.monotonic() > deadline:
                    raise ApiError(408, "本文の受信が遅すぎます")
                chunk = self.rfile.read1(min(CHUNK, n - len(buf)))
                if not chunk:
                    raise ApiError(
                        400, "本文が途中で切れています(Content-Length に足りない)"
                    )
                buf += chunk
            return bytes(buf)

        # ── POST ──
        def do_POST(self):
            u = urlparse(self.path)
            if not self._authorized():
                return self._json(403, {"error": "forbidden"}, close=True)
            route = ROUTES.get(u.path)
            fn = getattr(ws, route[0]) if route else None
            if fn is None:
                return self._json(404, {"error": "not found"}, close=True)
            ctype = (
                (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            )
            if (
                ctype != "application/json"
            ):  # 他サイトのフォーム送信(事前確認なし)を拒否
                return self._json(
                    415, {"error": "Content-Type は application/json"}, close=True
                )
            try:
                consumed = False
                raw_len = self.headers.get("Content-Length")
                if raw_len is None:
                    raise ApiError(400, "Content-Length が要る")
                try:
                    n = int(raw_len)
                except ValueError:
                    raise ApiError(400, "Content-Length が不正") from None
                if n < 0:
                    raise ApiError(400, "Content-Length が不正")
                if n > MAX_BODY:
                    return self._json(413, {"error": "本文が大きすぎる"}, close=True)
                raw = self._read_body(n)
                consumed = True
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ApiError(400, "JSON のオブジェクトが要る")
                result = fn(body)
                if u.path == "/api/handoff" and isinstance(result, dict) and result.get("ok"):
                    entry = result.get("handoff") or {}
                    handoff_path = str((ws.dir / "handoff.json").resolve())
                    seq = entry.get("seq", "?")
                    try:
                        print(f"REVIEW_HANDOFF #{seq} {handoff_path}", flush=True)
                    except Exception:
                        pass
                    if callable(on_handoff):
                        try:
                            on_handoff(entry, handoff_path)
                        except Exception:
                            pass
                    if webhook_url:
                        try:
                            wh_res = _post_webhook(
                                webhook_url,
                                {
                                    "event": "review_handoff",
                                    "seq": entry.get("seq"),
                                    "workspace": ws.dir.resolve().name,
                                    "handoff_file": "handoff.json",
                                    "target_note_ids": entry.get("target_note_ids", []),
                                    "open_note_count": len(entry.get("open_notes", [])),
                                    "proposed_note_count": len(entry.get("proposed_notes", [])),
                                },
                            )
                        except Exception as e:
                            wh_res = {"sent": False, "status": None, "error": type(e).__name__}
                        result = {**result, "webhook": wh_res}
                self._json(200, result)
            except ApiError as e:
                self._json(
                    e.status,
                    {"error": e.message},
                    close=not consumed,
                )
            except (ValueError, RecursionError):
                self._json(400, {"error": "JSON が不正"})
            except Exception:
                self._internal_error()

    httpd = _Server((host, port), Handler)
    httpd.daemon_threads = True
    httpd.workspace = ws
    return httpd


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--workdir", default=".")
    ap.add_argument(
        "--port",
        type=int,
        default=None,
        help="既定は作業フォルダのパスから決めたポート(8700〜8799)。0 なら空いているポート",
    )
    ap.add_argument(
        "--allow-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="Tailscale Serve 等の明示リバースプロキシ用オリジン(例: https://host.ts.net:10443)",
    )
    ap.add_argument(
        "--webhook-url-file",
        default=None,
        metavar="FILE",
        help="handoff 確定時に JSON を POST する webhook URL を書いたローカルファイル(任意)",
    )
    ap.add_argument("--no-open", action="store_true", help="ブラウザを自動で開かない")
    ap.add_argument(
        "--summary", action="store_true", help="承認の状態、指摘の件数、最新 handoff を出す"
    )
    ap.add_argument(
        "--require",
        help="--summary と併用。先へ進むに必要な承認(plan,script,yomi,assets,video のカンマ区切り)。"
        "揃っていない・古い・要修正・正本が読めないと終了コード 1",
    )
    a = ap.parse_args(argv)

    w = Path(a.workdir)
    if not w.is_dir():
        print(f"エラー: 作業フォルダが無い: {w}")
        return 2
    required: list[str] = []
    if a.require is not None:
        if not a.summary:
            print("エラー: --require は --summary と併用する")
            return 2
        required = [x.strip() for x in a.require.split(",") if x.strip()]
        bad = [x for x in required if x not in ITEMS]
        if bad or not required:
            print(
                f"エラー: --require は {','.join(ITEMS)} のうちから指定する: {bad or a.require!r}"
            )
            return 2
    if a.summary:
        try:
            ws = Workspace(w)
            lines, ok = summary_lines(ws)
            problems = gate_problems(ws, required)
        except ApprovalsError as e:
            print(f"エラー: {e}")
            return 1
        print("\n".join(lines))
        shown = live_url(ws.dir, a.port or None)
        print(
            f"確認画面: {shown}"
            if shown
            else f"確認画面: 停止中(起動: python3 {Path(__file__).resolve()} --workdir {ws.dir})"
        )
        if required:
            if problems:
                print("ゲート: 停止")
                print("\n".join(f"  - {x}" for x in problems))
            else:
                print(f"ゲート: 通過({', '.join(ITEMS[x][0] for x in required)})")
        return 0 if ok and not problems else 1
    w = Path(w).resolve()
    print(f"作業フォルダ: {w}", flush=True)
    port = default_port(w) if a.port is None else a.port  # --port 0 は空いているポート
    if not 0 <= port <= 65535:
        print(f"エラー: --port は 0〜65535: {port}")
        return 2
    try:
        allow_origins = tuple(_parse_allowed_origin(o)[0] for o in a.allow_origin)
        webhook_url = _load_webhook_url(a.webhook_url_file) if a.webhook_url_file else None
    except ValueError as e:
        print(f"エラー: {e}")
        return 2
    try:
        httpd = make_server(w, port, allow_origins=allow_origins, webhook_url=webhook_url)
    except OSError as e:
        in_use = {errno.EADDRINUSE, 10048} | ({10013} if os.name == "nt" else set())
        if e.errno not in in_use:
            print(
                f"エラー: ポート {port} で待ち受けられません({e.strerror or e})。--port で別のポートを指定してください"
            )
            return 2
        # ポートが使用中: 同じフォルダのサーバならその URL を案内して終わる(自動では繰り上げない)
        for _ in range(6):  # 起動直後で応答できないことがあるので、少し待つ
            d = ping(port)
            if d:
                break
            time.sleep(0.25)
        if d and d.get("workspace_id") == workspace_id(w):
            print("既に起動中です(新しいサーバは起動しません)", flush=True)
            print(f"REVIEW_READY http://127.0.0.1:{port}/", flush=True)
            return 0
        why = (
            "別の作業フォルダの確認サーバが使っています"
            if d
            else "他のプログラムが使っています"
        )
        print(
            f"エラー: ポート {port} は使用中です({why})。--port で別のポートを指定してください: {e}"
        )
        return 2
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"

    def _term(*_):
        raise KeyboardInterrupt  # SIGTERM でも正常終了する

    signal.signal(signal.SIGTERM, _term)
    try:
        print(f"REVIEW_READY {url}", flush=True)
        print("終了するには Ctrl+C", flush=True)
        if not a.no_open:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
