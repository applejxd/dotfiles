#!/usr/bin/env python3
"""Per-slide review studio server for slide-studio decks (stdlib only).

Binds strictly to 127.0.0.1. Enforces exact Host/Origin checks (with explicit
--allow-origin opt-in for reverse proxies such as Tailscale Serve), JSON-only
POSTs, security headers, atomic JSON writes, real PNG SHA-256 change tracking,
and safe handoff notifications (stdout REVIEW_HANDOFF #<seq> + optional webhook).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

PAGE = Path(__file__).resolve().parent.parent / "assets" / "html" / "review.html"
SLIDE_PNG_RE = re.compile(r"^slide-(\d+)\.png$")
BEFORE_PNG_RE = re.compile(r"^(?:slide-\d+|id-[A-Za-z0-9._-]+)\.png$")
VALID_STATUSES = {"unreviewed", "pending_verify", "ok", "needs_fix"}
VALID_NOTE_STATES = {"open", "proposed", "verified"}
DECK_WIDE_SLIDE_ID = "__deck__"
MAX_BODY = 256 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = build_opener(_NoRedirect())


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def safe_before_name(slide_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(slide_id)).strip("_") or "slide"
    return f"id-{cleaned[:80]}.png"


def parse_allowed_origin(raw: str) -> tuple[str, str]:
    s = str(raw).strip()
    if not s or "*" in s or any(ch.isspace() for ch in s):
        raise ValueError(f"invalid --allow-origin: {raw!r}")
    u = urlparse(s)
    if (
        u.scheme not in ("http", "https")
        or not u.netloc
        or u.username is not None
        or u.password is not None
        or u.path not in ("", "/")
        or u.params
        or u.query
        or u.fragment
    ):
        raise ValueError(f"--allow-origin must be scheme://host[:port]: {raw!r}")
    return f"{u.scheme}://{u.netloc.lower()}", u.netloc.lower()


def load_webhook_url(path: str | Path) -> str:
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"--webhook-url-file not found: {p}")
    url = p.read_text(encoding="utf-8").strip()
    u = urlparse(url)
    host = (u.hostname or "").lower()
    if not url or any(ch.isspace() for ch in url) or not u.netloc:
        raise ValueError("invalid URL in --webhook-url-file")
    if u.scheme == "https" or (u.scheme == "http" and host in ("127.0.0.1", "localhost", "::1")):
        return url
    raise ValueError("--webhook-url-file only allows https:// or loopback http://")


def post_webhook(url: str | None, payload: dict) -> dict:
    if not url:
        return {"configured": False, "sent": False}
    req = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=5.0) as resp:
            code = int(getattr(resp, "status", None) or resp.getcode())
            return {"configured": True, "sent": 200 <= code < 300, "status": code}
    except Exception as exc:
        code = getattr(exc, "code", None)
        if hasattr(exc, "close"):
            try:
                exc.close()
            except Exception:
                pass
        return {
            "configured": True,
            "sent": False,
            "status": int(code) if isinstance(code, int) else None,
            "error": type(exc).__name__,
        }


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def visible_texts(blocks: list[dict]) -> list[str]:
    out: list[str] = []
    for block in blocks or []:
        kind = block.get("type")
        if kind == "paragraph":
            out.append(str(block.get("text", "")))
        elif kind == "bullets":
            out.extend(str(item) for item in block.get("items", []))
        elif kind == "code":
            out.append(str(block.get("code", "")))
        elif kind == "table":
            out.extend(str(cell) for cell in block.get("headers", []))
            for row in block.get("rows", []):
                out.extend(str(cell) for cell in row)
            if block.get("caption"):
                out.append(str(block["caption"]))
        elif kind == "compare":
            for col in block.get("columns", []):
                out.extend([str(col.get("label", "")), str(col.get("title", ""))])
                out.extend(str(item) for item in col.get("items", []))
            if block.get("caption"):
                out.append(str(block["caption"]))
        elif kind == "flow":
            for step in block.get("steps", []):
                out.extend([str(step.get("step", "")), str(step.get("title", ""))])
                out.extend(str(item) for item in step.get("items", []))
            if block.get("caption"):
                out.append(str(block["caption"]))
        elif kind == "stat_hero":
            for st in block.get("stats", []):
                out.extend([str(st.get("value", "")), str(st.get("label", ""))])
            out.extend(str(i) for i in block.get("items", []))
            if block.get("summary"):
                out.append(str(block["summary"]))
            if block.get("caption"):
                out.append(str(block["caption"]))
        elif kind == "bar_chart":
            if block.get("label"):
                out.append(str(block["label"]))
            for item in block.get("items", []):
                out.append(f"{item.get('label', '')} {item.get('value', '')}")
        elif kind == "kpi":
            out.extend([str(block.get("label", "")), str(block.get("value", ""))])
        elif kind == "two_column":
            out.extend(visible_texts(block.get("left", [])))
            out.extend(visible_texts(block.get("right", [])))
        elif kind == "svg":
            if block.get("label"):
                out.append(str(block["label"]))
            out.extend(re.findall(r">([^<]+)<", str(block.get("svg", ""))))
    return [text.strip() for text in out if text and text.strip()]


def slide_content_hash(slide: dict, png_path: Path | None) -> str:
    hasher = hashlib.sha256()
    canonical = json.dumps(
        {k: slide.get(k) for k in ("id", "kind", "title", "subtitle", "claim", "blocks", "notes")},
        ensure_ascii=False,
        sort_keys=True,
    )
    hasher.update(canonical.encode("utf-8"))
    if png_path and png_path.is_file():
        hasher.update(b"|png|")
        hasher.update(png_path.read_bytes())
    return hasher.hexdigest()[:12]


def find_rendered_pngs(rendered_dir: Path) -> dict[int, Path]:
    found: dict[int, Path] = {}
    if not rendered_dir.is_dir():
        return found
    base = rendered_dir.resolve()
    for entry in rendered_dir.iterdir():
        if not entry.is_file():
            continue
        match = SLIDE_PNG_RE.match(entry.name)
        if match:
            resolved = entry.resolve()
            if resolved.is_relative_to(base):
                found[int(match.group(1))] = resolved
    return found


def _validate_tags(tags) -> list[str]:
    if not isinstance(tags, list):
        raise ValueError("tags must be a list of strings")
    cleaned: list[str] = []
    for item in tags:
        if not isinstance(item, str):
            raise ValueError("each tag must be a string")
        text = item.strip()
        if text:
            cleaned.append(text)
    return cleaned


def _validate_body(body) -> str:
    if not isinstance(body, str):
        raise ValueError("body must be a string")
    return body.strip()


class ReviewStore:
    def __init__(
        self,
        deck_path: Path,
        rendered_dir: Path,
        state_dir: Path,
        webhook_url: str | None = None,
    ) -> None:
        self.deck_path = deck_path.resolve()
        self.rendered_dir = rendered_dir.resolve()
        self.state_dir = state_dir.resolve()
        self.state_path = self.state_dir / "review-state.json"
        self.handoff_path = self.state_dir / "review-handoff.json"
        self.before_dir = self.state_dir / "before"
        self.webhook_url = webhook_url
        self._lock = threading.Lock()

    def _load_state_unlocked(self) -> dict:
        if not self.state_path.is_file():
            return {
                "version": 2,
                "current_round": 1,
                "slides": {},
                "notes": [],
                "next_note_id": 1,
                "next_handoff_seq": 1,
            }
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        data.setdefault("version", 2)
        data.setdefault("slides", {})
        data.setdefault("notes", [])
        data.setdefault("next_note_id", len(data["notes"]) + 1)
        data.setdefault("next_handoff_seq", 1)
        data.setdefault("current_round", int(data.get("next_handoff_seq") or 1))
        for note in data["notes"]:
            note.setdefault("round", 1)
        return data

    def _save_state_unlocked(self, state: dict) -> None:
        atomic_write_json(self.state_path, state)

    def revision(self) -> str:
        parts = []
        for path in (self.deck_path, self.state_path, self.handoff_path):
            if path.is_file():
                st = path.stat()
                parts.append(f"{path.name}:{st.st_size}:{st.st_mtime_ns}")
        for num, png in sorted(find_rendered_pngs(self.rendered_dir).items()):
            st = png.stat()
            parts.append(f"p{num}:{st.st_size}:{st.st_mtime_ns}")
        return hashlib.sha256("|".join(parts).encode("ascii")).hexdigest()[:16]

    def snapshot_before(self) -> int:
        with self._lock:
            return self._snapshot_before_unlocked()

    def _snapshot_before_unlocked(self) -> int:
        deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
        pngs = find_rendered_pngs(self.rendered_dir)
        self.before_dir.mkdir(parents=True, exist_ok=True)
        for existing in self.before_dir.glob("*.png"):
            existing.unlink()
        count = 0
        for idx, slide in enumerate(deck.get("slides", []), 1):
            src = pngs.get(idx)
            if not src:
                continue
            sid = str(slide.get("id", f"slide-{idx}"))
            shutil.copy2(src, self.before_dir / safe_before_name(sid))
            count += 1
        return count

    def _resolve_before_png(self, slide_id: str, num: int) -> Path | None:
        base = self.before_dir.resolve()
        for name in (safe_before_name(slide_id), f"slide-{num:02d}.png"):
            candidate = self.before_dir / name
            if candidate.is_file():
                resolved = candidate.resolve()
                if resolved.is_relative_to(base):
                    return resolved
        return None

    def build_payload(self) -> dict:
        with self._lock:
            deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
            state = self._load_state_unlocked()
            pngs = find_rendered_pngs(self.rendered_dir)
            slides_out = []
            counts = {"ok": 0, "pending_verify": 0, "needs_fix": 0, "unreviewed": 0, "changed": 0}
            active_slide_ids = set()
            for idx, slide in enumerate(deck.get("slides", []), 1):
                sid = str(slide.get("id", f"slide-{idx}"))
                active_slide_ids.add(sid)
                png = pngs.get(idx)
                png_hash = hashlib.sha256(png.read_bytes()).hexdigest()[:12] if png and png.is_file() else ""
                before_png = self._resolve_before_png(sid, idx)
                cur_hash = slide_content_hash(slide, png)
                rec = state["slides"].get(sid, {})
                status = rec.get("status", "unreviewed")
                if status not in VALID_STATUSES:
                    status = "unreviewed"
                saved_hash = rec.get("content_hash")
                changed = bool(saved_hash and saved_hash != cur_hash)
                counts[status] += 1
                if changed:
                    counts["changed"] += 1
                texts = [str(slide.get("title", "")), str(slide.get("subtitle", ""))] + visible_texts(
                    slide.get("blocks", [])
                )
                joined = " ".join(t for t in texts if t)
                char_count = len(re.sub(r"\s+", "", joined))
                number_count = len(re.findall(r"\d+(?:[.,]\d+)?", joined))
                slide_notes = [
                    n for n in state["notes"] if n.get("slide_id") == sid and sid != DECK_WIDE_SLIDE_ID
                ]
                slides_out.append(
                    {
                        "num": idx,
                        "id": sid,
                        "kind": slide.get("kind", "content"),
                        "tab": slide.get("tab"),
                        "role": slide.get("role", ""),
                        "title": slide.get("title", ""),
                        "claim": slide.get("claim", ""),
                        "notes": slide.get("notes", ""),
                        "evidence": slide.get("evidence", []),
                        "timing_seconds": slide.get("timing_seconds"),
                        "block_types": [b.get("type", "") for b in slide.get("blocks", [])],
                        "char_count": char_count,
                        "number_count": number_count,
                        "status": status,
                        "changed": changed,
                        "open_note_count": sum(1 for n in slide_notes if n.get("state") == "open"),
                        "proposed_note_count": sum(1 for n in slide_notes if n.get("state") == "proposed"),
                        "verified_note_count": sum(1 for n in slide_notes if n.get("state") == "verified"),
                        "content_hash": cur_hash,
                        "image_url": f"/images/current/{png.name}?v={png_hash}" if png and png_hash else None,
                        "before_image_url": (
                            f"/images/before/{before_png.name}?v={before_png.stat().st_mtime_ns}"
                            if before_png
                            else None
                        ),
                    }
                )
            last_handoff = None
            if self.handoff_path.is_file():
                try:
                    last_handoff = json.loads(self.handoff_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    last_handoff = None
            active_note_ids = active_slide_ids | {DECK_WIDE_SLIDE_ID}
            note_counts = {
                "open": sum(1 for n in state["notes"] if n.get("state") == "open" and n.get("slide_id") in active_note_ids),
                "proposed": sum(1 for n in state["notes"] if n.get("state") == "proposed" and n.get("slide_id") in active_note_ids),
                "verified": sum(1 for n in state["notes"] if n.get("state") == "verified"),
            }
            general_notes = [n for n in state["notes"] if n.get("slide_id") == DECK_WIDE_SLIDE_ID]
            general_note_counts = {
                "open": sum(1 for n in general_notes if n.get("state") == "open"),
                "proposed": sum(1 for n in general_notes if n.get("state") == "proposed"),
                "verified": sum(1 for n in general_notes if n.get("state") == "verified"),
            }
            raw_ratio = str(deck.get("meta", {}).get("aspect_ratio") or "16:9").strip()
            norm_ratio = "4:3" if raw_ratio in ("4:3", "4-3") else "16:9"
            return {
                "rev": self.revision(),
                "meta": {
                    "title": deck.get("meta", {}).get("title") or self.deck_path.parent.name,
                    "aspect_ratio": norm_ratio,
                    "slide_count": len(slides_out),
                    "current_round": int(state.get("current_round") or 1),
                    "counts": counts,
                    "note_counts": note_counts,
                    "general_note_counts": general_note_counts,
                },
                "slides": slides_out,
                "notes": state["notes"],
                "last_handoff": last_handoff,
            }

    def _find_slide(self, deck: dict, slide_id: str) -> tuple[int, dict]:
        for idx, slide in enumerate(deck.get("slides", []), 1):
            if str(slide.get("id", f"slide-{idx}")) == slide_id:
                return idx, slide
        raise KeyError(f"unknown slide_id: {slide_id}")

    def set_status(self, slide_id: str, status: str) -> dict:
        if status not in VALID_STATUSES:
            raise ValueError(f"invalid status: {status}")
        with self._lock:
            deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
            idx, slide = self._find_slide(deck, slide_id)
            pngs = find_rendered_pngs(self.rendered_dir)
            state = self._load_state_unlocked()
            ts = now_iso()
            verified_notes = 0
            if status == "ok":
                for note in state["notes"]:
                    if note.get("slide_id") == slide_id and note.get("state") == "proposed":
                        note["state"] = "verified"
                        note["verified_at"] = ts
                        note["updated_at"] = ts
                        verified_notes += 1
            state["slides"][slide_id] = {
                "status": status,
                "content_hash": slide_content_hash(slide, pngs.get(idx)),
                "updated_at": ts,
            }
            self._save_state_unlocked(state)
            return {**state["slides"][slide_id], "verified_notes": verified_notes}

    def add_note(self, slide_id: str, tags: list[str], body: str) -> dict:
        clean_tags = _validate_tags(tags)
        clean_body = _validate_body(body)
        if not clean_tags and not clean_body:
            raise ValueError("tag or body is required")
        with self._lock:
            state = self._load_state_unlocked()
            nid = f"n{state['next_note_id']}"
            state["next_note_id"] += 1
            ts = now_iso()
            if slide_id == DECK_WIDE_SLIDE_ID:
                note = {
                    "id": nid,
                    "round": int(state.get("current_round") or 1),
                    "slide_id": DECK_WIDE_SLIDE_ID,
                    "slide_num": 0,
                    "slide_title": "全体・複数頁",
                    "tags": clean_tags,
                    "body": clean_body,
                    "state": "open",
                    "created_at": ts,
                }
                state["notes"].append(note)
                self._save_state_unlocked(state)
                return note
            deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
            idx, slide = self._find_slide(deck, slide_id)
            pngs = find_rendered_pngs(self.rendered_dir)
            note = {
                "id": nid,
                "round": int(state.get("current_round") or 1),
                "slide_id": slide_id,
                "slide_num": idx,
                "slide_title": slide.get("title", ""),
                "tags": clean_tags,
                "body": clean_body,
                "state": "open",
                "created_at": ts,
            }
            state["notes"].append(note)
            state["slides"][slide_id] = {
                "status": "needs_fix",
                "content_hash": slide_content_hash(slide, pngs.get(idx)),
                "updated_at": ts,
            }
            self._save_state_unlocked(state)
            return note

    def update_note(
        self,
        note_id: str,
        *,
        state_value: str | None = None,
        body: str | None = None,
        tags: list[str] | None = None,
        resolution: str | None = None,
    ) -> dict:
        clean_tags = _validate_tags(tags) if tags is not None else None
        clean_body = _validate_body(body) if body is not None else None
        clean_res = _validate_body(resolution) if resolution is not None else None
        if state_value is not None and state_value not in VALID_NOTE_STATES:
            raise ValueError(f"invalid note state: {state_value}")
        with self._lock:
            deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
            pngs = find_rendered_pngs(self.rendered_dir)
            slides_by_id = {
                str(s.get("id", f"slide-{i}")): (i, s) for i, s in enumerate(deck.get("slides", []), 1)
            }
            state = self._load_state_unlocked()
            for note in state["notes"]:
                if note["id"] == note_id:
                    next_tags = clean_tags if clean_tags is not None else note.get("tags", [])
                    next_body = clean_body if clean_body is not None else note.get("body", "")
                    if not next_tags and not next_body:
                        raise ValueError("tag or body is required")
                    ts = now_iso()
                    if state_value is not None:
                        note["state"] = state_value
                        if state_value == "proposed":
                            note["proposed_at"] = ts
                        elif state_value == "verified":
                            note["verified_at"] = ts
                    if clean_res is not None:
                        note["resolution"] = clean_res
                    note["tags"] = next_tags
                    note["body"] = next_body
                    note["updated_at"] = ts
                    sid = note.get("slide_id", "")
                    if sid in slides_by_id and state_value is not None:
                        idx, slide = slides_by_id[sid]
                        slide_notes = [n for n in state["notes"] if n.get("slide_id") == sid]
                        open_left = sum(1 for n in slide_notes if n.get("state") == "open")
                        prop_left = sum(1 for n in slide_notes if n.get("state") == "proposed")
                        rec = state["slides"].get(sid, {})
                        if state_value == "open":
                            state["slides"][sid] = {
                                "status": "needs_fix",
                                "content_hash": slide_content_hash(slide, pngs.get(idx)),
                                "updated_at": ts,
                            }
                        elif state_value == "verified" and open_left == 0 and prop_left == 0 and rec.get("status") == "pending_verify":
                            state["slides"][sid] = {
                                "status": "ok",
                                "content_hash": slide_content_hash(slide, pngs.get(idx)),
                                "updated_at": ts,
                            }
                    self._save_state_unlocked(state)
                    return note
            raise KeyError(f"unknown note_id: {note_id}")

    def mark_proposed(self, proposals: dict[str, str]) -> dict:
        if not isinstance(proposals, dict):
            raise ValueError("proposals must be a mapping of note_id to resolution text")
        with self._lock:
            deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
            active_ids = {str(s.get("id", f"slide-{i}")) for i, s in enumerate(deck.get("slides", []), 1)}
            state = self._load_state_unlocked()
            ts = now_iso()
            proposed_count = 0
            archived_removed = 0
            touched_slides: set[str] = set()
            for note in state["notes"]:
                nid = note.get("id")
                if nid not in proposals:
                    continue
                if note.get("state") == "verified":
                    continue
                res_text = _validate_body(proposals[nid])
                sid = str(note.get("slide_id", ""))
                note["resolution"] = res_text
                note["updated_at"] = ts
                if sid != DECK_WIDE_SLIDE_ID and sid not in active_ids:
                    note["state"] = "verified"
                    note["verified_at"] = ts
                    archived_removed += 1
                else:
                    note["state"] = "proposed"
                    note["proposed_at"] = ts
                    proposed_count += 1
                    if sid != DECK_WIDE_SLIDE_ID:
                        touched_slides.add(sid)
            transitioned_slides = 0
            for sid in touched_slides:
                slide_notes = [n for n in state["notes"] if n.get("slide_id") == sid]
                has_open = any(n.get("state") == "open" for n in slide_notes)
                has_proposed = any(n.get("state") == "proposed" for n in slide_notes)
                if not has_open and has_proposed:
                    prev = state["slides"].get(sid, {})
                    # Keep existing content_hash so changed=True stays visible for Before/After review
                    state["slides"][sid] = {
                        **prev,
                        "status": "pending_verify",
                        "updated_at": ts,
                    }
                    transitioned_slides += 1
            self._save_state_unlocked(state)
            return {
                "proposed_notes": proposed_count,
                "archived_removed_notes": archived_removed,
                "pending_verify_slides": transitioned_slides,
            }

    def verify_all_proposed(self) -> dict:
        with self._lock:
            deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
            pngs = find_rendered_pngs(self.rendered_dir)
            slides_by_id = {
                str(s.get("id", f"slide-{i}")): (i, s) for i, s in enumerate(deck.get("slides", []), 1)
            }
            state = self._load_state_unlocked()
            ts = now_iso()
            verified_notes = 0
            touched: set[str] = set()
            for note in state["notes"]:
                if note.get("state") == "proposed":
                    note["state"] = "verified"
                    note["verified_at"] = ts
                    note["updated_at"] = ts
                    verified_notes += 1
                    touched.add(str(note.get("slide_id", "")))
            ok_slides = 0
            for sid, rec in list(state["slides"].items()):
                if sid not in slides_by_id:
                    continue
                if rec.get("status") == "pending_verify" or sid in touched:
                    has_open = any(n.get("slide_id") == sid and n.get("state") == "open" for n in state["notes"])
                    if not has_open and rec.get("status") == "pending_verify":
                        idx, slide = slides_by_id[sid]
                        state["slides"][sid] = {
                            "status": "ok",
                            "content_hash": slide_content_hash(slide, pngs.get(idx)),
                            "updated_at": ts,
                        }
                        ok_slides += 1
            self._save_state_unlocked(state)
            return {"verified_notes": verified_notes, "ok_slides": ok_slides}

    def delete_note(self, note_id: str) -> bool:
        with self._lock:
            state = self._load_state_unlocked()
            before = len(state["notes"])
            state["notes"] = [n for n in state["notes"] if n["id"] != note_id]
            if len(state["notes"]) == before:
                raise KeyError(f"unknown note_id: {note_id}")
            self._save_state_unlocked(state)
            return True

    def create_handoff(
        self,
        general_comment: str = "",
        *,
        notify: bool = True,
        force: bool = False,
    ) -> dict:
        if not isinstance(general_comment, str):
            raise ValueError("general_comment must be a string")
        clean_comment = general_comment.strip()
        with self._lock:
            deck = json.loads(self.deck_path.read_text(encoding="utf-8"))
            state = self._load_state_unlocked()
            pngs = find_rendered_pngs(self.rendered_dir)
            open_notes = [n for n in state["notes"] if n.get("state") == "open"]
            general_notes = [n for n in open_notes if n.get("slide_id") == DECK_WIDE_SLIDE_ID]
            needs_fix_slides = []
            for idx, slide in enumerate(deck.get("slides", []), 1):
                sid = str(slide.get("id", f"slide-{idx}"))
                rec = state["slides"].get(sid, {})
                slide_notes = [
                    n for n in open_notes if n.get("slide_id") == sid and sid != DECK_WIDE_SLIDE_ID
                ]
                if rec.get("status") == "needs_fix" or slide_notes:
                    cur_hash = slide_content_hash(slide, pngs.get(idx))
                    needs_fix_slides.append(
                        {
                            "num": idx,
                            "id": sid,
                            "title": slide.get("title", ""),
                            "content_hash": cur_hash,
                            "notes": slide_notes,
                        }
                    )
            if not force and not needs_fix_slides and not open_notes and not clean_comment:
                raise ValueError("no needs_fix slides or open notes to hand off")
            snapshot_count = self._snapshot_before_unlocked()
            for item in needs_fix_slides:
                state["slides"][item["id"]] = {
                    "status": "needs_fix",
                    "content_hash": item["content_hash"],
                    "updated_at": now_iso(),
                }
            open_tag_counts: dict[str, int] = {}
            for note in open_notes:
                for tag in note.get("tags") or []:
                    open_tag_counts[tag] = open_tag_counts.get(tag, 0) + 1
            open_tag_counts = dict(sorted(open_tag_counts.items(), key=lambda kv: (-kv[1], kv[0])))
            seq = int(state.get("next_handoff_seq") or 1)
            state["next_handoff_seq"] = seq + 1
            state["current_round"] = seq + 1
            self._save_state_unlocked(state)
            effective_comment = clean_comment or "\n".join(
                n.get("body", "") for n in general_notes if n.get("body")
            )
            general_part = f" / 全体指摘 {len(general_notes)} 件" if general_notes else ""
            handoff = {
                "version": 2,
                "seq": seq,
                "round": seq,
                "created_at": now_iso(),
                "deck_path": str(self.deck_path),
                "state_dir": str(self.state_dir),
                "handoff_path": str(self.handoff_path),
                "before_snapshot_count": snapshot_count,
                "general_comment": effective_comment,
                "general_notes": general_notes,
                "needs_fix_count": len(needs_fix_slides),
                "open_note_count": len(open_notes),
                "open_tag_counts": open_tag_counts,
                "slides": needs_fix_slides,
                "chat_prompt": (
                    f"スライドレビュー Round #{seq} を確定しました（要修正 {len(needs_fix_slides)} 頁"
                    f"{general_part} / 指摘 {len(open_notes)} 件）。`{self.handoff_path}` を確認し、"
                    "根本原因（生成元の仕組み／個別修正）を整理して進めてください。"
                ),
            }
            atomic_write_json(self.handoff_path, handoff)
        if notify:
            try:
                print(f"REVIEW_HANDOFF #{seq} {self.handoff_path}", flush=True)
            except Exception:
                pass
            try:
                handoff["webhook"] = post_webhook(
                    self.webhook_url,
                    {
                        "event": "review_handoff",
                        "seq": seq,
                        "handoff_file": self.handoff_path.name,
                        "deck_name": self.deck_path.parent.name,
                        "needs_fix_count": handoff["needs_fix_count"],
                        "open_note_count": handoff["open_note_count"],
                        "created_at": handoff["created_at"],
                    },
                )
            except Exception as exc:
                handoff["webhook"] = {"configured": bool(self.webhook_url), "sent": False, "error": type(exc).__name__}
        return handoff

    def summary_text(self) -> str:
        payload = self.build_payload()
        counts = payload["meta"]["counts"]
        open_notes = [n for n in payload["notes"] if n.get("state") == "open"]
        proposed_notes = [n for n in payload["notes"] if n.get("state") == "proposed"]
        open_tag_counts: dict[str, int] = {}
        for note in open_notes:
            for tag in note.get("tags") or []:
                open_tag_counts[tag] = open_tag_counts.get(tag, 0) + 1
        tag_summary = (
            " / tags: " + ", ".join(f"{k}={v}" for k, v in sorted(open_tag_counts.items(), key=lambda kv: (-kv[1], kv[0])))
            if open_tag_counts
            else ""
        )
        lines = [
            f"Deck: {payload['meta']['title']} ({payload['meta']['slide_count']} slides, Round #{payload['meta']['current_round']})",
            (
                f"Status: OK={counts['ok']} / 確認待ち={counts['pending_verify']} / "
                f"要修正={counts['needs_fix']} / 未確認={counts['unreviewed']} / 変更あり={counts['changed']}"
            ),
            f"Notes: open={len(open_notes)} / proposed={len(proposed_notes)}{tag_summary}",
        ]
        for note in open_notes:
            tag_str = f"[{'・'.join(note['tags'])}] " if note.get("tags") else ""
            if note.get("slide_id") == DECK_WIDE_SLIDE_ID:
                lines.append(f"  - [全体] ({DECK_WIDE_SLIDE_ID}): {tag_str}{note.get('body', '')}")
            else:
                lines.append(f"  - P{note['slide_num']:02d} ({note['slide_id']}): {tag_str}{note.get('body', '')}")
        if payload["last_handoff"]:
            h = payload["last_handoff"]
            lines.append(
                f"Last handoff: #{h.get('seq', '?')} {h.get('created_at')} ({h.get('needs_fix_count')} slides, {self.handoff_path})"
            )
        return "\n".join(lines)


def make_handler(
    store: ReviewStore,
    *,
    allow_origins: tuple[str, ...] = (),
):
    parsed = [parse_allowed_origin(o) for o in allow_origins]
    extra_origins = {o for o, _ in parsed}
    extra_hosts = {h for _, h in parsed}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _allowed_hosts_and_origins(self) -> tuple[set[str], set[str]]:
            port = self.server.server_address[1]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"} | extra_hosts
            origins = {
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
                f"http://[::1]:{port}",
            } | extra_origins
            return hosts, origins

        def _authorized(self, *, require_origin: bool) -> bool:
            hosts, origins = self._allowed_hosts_and_origins()
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in hosts:
                return False
            origin = self.headers.get("Origin")
            if origin is None:
                return not require_origin
            return origin.strip().lower() in origins

        def _security_headers(self, *, cache_control: str = "no-store") -> None:
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")

        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self._security_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(
            self,
            code: int,
            content_type: str,
            data: bytes,
            *,
            cache_control: str = "no-store",
        ) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self._security_headers(cache_control=cache_control)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                raise ValueError("Content-Length is required")
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError("invalid Content-Length") from exc
            if length < 0:
                raise ValueError("invalid Content-Length")
            if length > MAX_BODY:
                raise OverflowError("request body too large")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            if len(raw) != length:
                raise ValueError("truncated request body")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON object required")
            return data

        def do_GET(self) -> None:
            if not self._authorized(require_origin=False):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return
            path = urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", PAGE.read_bytes())
                    return
                if path == "/api/state":
                    self._send_json(HTTPStatus.OK, store.build_payload())
                    return
                if path == "/api/rev":
                    self._send_json(HTTPStatus.OK, {"rev": store.revision()})
                    return
                if path.startswith("/images/current/") or path.startswith("/images/before/"):
                    parts = path.strip("/").split("/")
                    if len(parts) == 3:
                        is_current = parts[1] == "current"
                        pattern = SLIDE_PNG_RE if is_current else BEFORE_PNG_RE
                        if pattern.match(parts[2]):
                            base = store.rendered_dir if is_current else store.before_dir
                            target = (base / parts[2]).resolve()
                            if target.is_relative_to(base.resolve()) and target.is_file():
                                raw_bytes = target.read_bytes()
                                parsed_q = dict(
                                    pair.split("=", 1) for pair in urlparse(self.path).query.split("&") if "=" in pair
                                )
                                req_v = parsed_q.get("v")
                                version_ok = False
                                if req_v:
                                    if is_current:
                                        version_ok = hashlib.sha256(raw_bytes).hexdigest()[:12] == req_v
                                    else:
                                        version_ok = str(target.stat().st_mtime_ns) == req_v
                                cache_ctl = "private, max-age=3600" if version_ok else "no-store"
                                self._send_bytes(
                                    HTTPStatus.OK,
                                    "image/png",
                                    raw_bytes,
                                    cache_control=cache_ctl,
                                )
                                return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            except Exception:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal server error"})

        def do_POST(self) -> None:
            if not self._authorized(require_origin=True):
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Content-Type must be application/json"})
                return
            path = urlparse(self.path).path
            try:
                body = self._read_json()
                if path == "/api/status":
                    slide_id = body.get("slide_id")
                    status = body.get("status")
                    if not isinstance(slide_id, str) or not isinstance(status, str):
                        raise ValueError("slide_id and status must be strings")
                    rec = store.set_status(slide_id, status)
                    self._send_json(HTTPStatus.OK, {"ok": True, "record": rec, "rev": store.revision()})
                    return
                if path == "/api/notes":
                    slide_id = body.get("slide_id")
                    if not isinstance(slide_id, str):
                        raise ValueError("slide_id must be a string")
                    tags = body.get("tags") if "tags" in body else []
                    note_body = body.get("body") if "body" in body else ""
                    note = store.add_note(slide_id, tags, note_body)
                    self._send_json(HTTPStatus.CREATED, {"ok": True, "note": note, "rev": store.revision()})
                    return
                if path == "/api/notes/update":
                    note_id = body.get("id")
                    if not isinstance(note_id, str):
                        raise ValueError("id must be a string")
                    state_value = body.get("state")
                    if state_value is not None and not isinstance(state_value, str):
                        raise ValueError("state must be a string")
                    note = store.update_note(
                        note_id,
                        state_value=state_value,
                        body=body.get("body") if "body" in body else None,
                        tags=body.get("tags") if "tags" in body else None,
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "note": note, "rev": store.revision()})
                    return
                if path == "/api/notes/delete":
                    note_id = body.get("id")
                    if not isinstance(note_id, str):
                        raise ValueError("id must be a string")
                    store.delete_note(note_id)
                    self._send_json(HTTPStatus.OK, {"ok": True, "rev": store.revision()})
                    return
                if path == "/api/notes/verify-all":
                    summary = store.verify_all_proposed()
                    self._send_json(HTTPStatus.OK, {"ok": True, **summary, "rev": store.revision()})
                    return
                if path == "/api/handoff":
                    comment = body.get("general_comment", "")
                    force = bool(body.get("force", False))
                    handoff = store.create_handoff(comment, force=force)
                    self._send_json(HTTPStatus.OK, {"ok": True, "handoff": handoff, "rev": store.revision()})
                    return
                if path == "/api/snapshot-before":
                    count = store.snapshot_before()
                    self._send_json(HTTPStatus.OK, {"ok": True, "count": count, "rev": store.revision()})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            except OverflowError as exc:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": str(exc)})
            except KeyError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except (ValueError, UnicodeDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "internal server error"})

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-slide review studio server for slide-studio")
    parser.add_argument("--deck", type=Path, required=True, help="Path to canonical deck.json")
    parser.add_argument("--rendered", type=Path, required=True, help="Path to rendered slide PNG directory")
    parser.add_argument("--state-dir", type=Path, default=None, help="Directory for review-state/handoff/before")
    parser.add_argument("--port", type=int, default=0, help="TCP port on 127.0.0.1 (0 = ephemeral)")
    parser.add_argument(
        "--allow-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="Explicit reverse-proxy origin to allow (e.g. https://host.ts.net:7443)",
    )
    parser.add_argument("--webhook-url-file", type=Path, default=None, help="File containing webhook URL to POST on handoff")
    parser.add_argument("--summary", action="store_true", help="Print review summary and exit")
    parser.add_argument("--snapshot-before", action="store_true", help="Save current PNGs to before/ and exit")
    parser.add_argument(
        "--mark-proposed-json",
        type=str,
        default=None,
        metavar="FILE",
        help="JSON file (or '-' for stdin) mapping note_id to 1-line resolution to mark as proposed",
    )
    args = parser.parse_args(argv)

    if not args.deck.is_file():
        print(f"Error: deck not found: {args.deck}", file=sys.stderr)
        return 2
    if not args.rendered.is_dir():
        print(f"Error: rendered directory not found: {args.rendered}", file=sys.stderr)
        return 2
    try:
        allow_origins = tuple(parse_allowed_origin(o)[0] for o in args.allow_origin)
        webhook_url = load_webhook_url(args.webhook_url_file) if args.webhook_url_file else None
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    state_dir = args.state_dir or (args.deck.resolve().parent / ".review")
    store = ReviewStore(args.deck, args.rendered, state_dir, webhook_url=webhook_url)

    if args.mark_proposed_json is not None:
        try:
            raw_text = (
                sys.stdin.read()
                if args.mark_proposed_json == "-"
                else Path(args.mark_proposed_json).read_text(encoding="utf-8")
            )
            parsed_json = json.loads(raw_text)
            if isinstance(parsed_json, list):
                mapping = {str(item["id"]): str(item.get("resolution", "")) for item in parsed_json}
            elif isinstance(parsed_json, dict):
                mapping = {str(k): str(v) for k, v in parsed_json.items()}
            else:
                raise ValueError("JSON must be an object or list of {id, resolution}")
            res = store.mark_proposed(mapping)
        except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(res, ensure_ascii=False))
        return 0
    if args.snapshot_before:
        count = store.snapshot_before()
        print(f"Snapshotted {count} slide PNGs to {store.before_dir}")
        return 0
    if args.summary:
        print(store.summary_text())
        return 0
    if not PAGE.is_file():
        print(f"Error: review UI template missing: {PAGE}", file=sys.stderr)
        return 2

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(store, allow_origins=allow_origins))
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"

    def _stop(_sig, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    print(f"REVIEW_READY {url}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
