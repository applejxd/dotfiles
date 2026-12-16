"""下書きから変更・指摘のある区間だけを抜き出す。最終動画には触れない。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

import finish
import preflight
import review_sheet

REEL = "diff_reel.mp4"
MANIFEST = "diff_manifest.json"
MERGE_GAP_S = 0.5


def plan_intervals(
    timestamps: dict,
    changed_scenes: Mapping[str, list[dict]],
    notes: list[dict],
    pad_s: float = 1.0,
) -> list[dict]:
    """シーン変更と未確認の指摘を集約し、パディング後に近い区間を結合する。"""
    reasons: dict[int, list[str]] = {}
    note_ids: dict[int, list[str]] = {}
    for name, rows in changed_scenes.items():
        for row in rows:
            reasons.setdefault(row["index"], []).append(f"シーン変更: {name}")
    for note in notes:
        if note["stale"] or note["status"] not in (review_sheet.OPEN, review_sheet.PROPOSED):
            continue
        i = note["line"] - 1
        label = "修正提案" if note["status"] == review_sheet.PROPOSED else "未対応"
        detail = note.get("proposal") or note["note"]
        reasons.setdefault(i, []).append(f"{label}: {detail}")
        note_ids.setdefault(i, []).append(note["id"])

    intervals = []
    for i, row in enumerate(timestamps["subtitles"]):
        if i not in reasons or row["end_s"] <= row["start_s"]:
            continue
        start = round(max(0, row["start_s"] - pad_s), 9)
        end = round(min(timestamps["total_duration_s"], row["end_s"] + pad_s), 9)
        if end <= start:
            continue
        reading = "|".join(phrase["text"] for phrase in row.get("phrases", []))
        cue = {
            "line": i + 1,
            "cue_id": row.get("cue_id"),
            "start_s": row["start_s"],
            "end_s": row["end_s"],
            "reasons": reasons[i],
            "reading": reading or row.get("spoken", row.get("subtitle", row.get("text", ""))),
            "note_ids": note_ids.get(i, []),
        }
        if intervals and start <= intervals[-1]["end_s"] + MERGE_GAP_S:
            intervals[-1]["end_s"] = max(intervals[-1]["end_s"], end)
            intervals[-1]["cues"].append(cue)
        else:
            intervals.append({"start_s": start, "end_s": end, "cues": [cue]})
    return intervals


def _font() -> Path | None:
    if shutil.which("fc-match"):
        # fontconfig prefers Japanese coverage and falls back to an installed font.
        result = subprocess.run(
            ["fc-match", "-f", "%{file}", "sans-serif:lang=ja"], capture_output=True, text=True,
        )
        if result.returncode == 0 and result.stdout and (path := Path(result.stdout)).is_file():
            return path
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for path in (
        windows_fonts / "meiryo.ttc",
        Path("/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc"),
        windows_fonts / "arial.ttf",
    ):
        if path.is_file():
            return path
    return None


def _run_ffmpeg(args: list[str], staging: Path) -> None:
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", *args], cwd=staging, capture_output=True, text=True,
    )
    if result.returncode:
        raise RuntimeError(f"差分動画の ffmpeg が失敗: {result.stderr.strip()[-1000:]}")


def _fit(text: str, chars: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= chars else text[:chars - 1] + "…"


def _filters(interval: dict, width: int, height: int, staging: Path, font: str) -> str:
    band_h = max(24, (round(height * 90 / 1080) // 2) * 2)
    pixel_format = "yuv420p" if width % 2 == height % 2 == 0 else "yuv444p"
    filters = [f"format={pixel_format}", f"pad=iw:ih+{2 * band_h}:0:{band_h}:color=black"]
    font_size = max(8, band_h * 2 // 5)
    chars = max(1, (width - 8) // font_size)
    font_option = f"fontfile={font}:" if font else ""
    for i, cue in enumerate(interval["cues"]):
        start = max(0, cue["start_s"] - interval["start_s"])
        end = cue["end_s"] - interval["start_s"]
        marker = f"[#{cue['cue_id']}]" if cue["cue_id"] else f"L{cue['line']}"
        stamp = f"{cue['start_s']:.3f}-{cue['end_s']:.3f}s"
        heading = f"{marker}  {stamp}\n{_fit(' / '.join(cue['reasons']), chars)}"
        reading = _fit(f"TTS: {cue['reading']}", chars)
        for side, text, y in (
            ("top", heading, f"({band_h}-th)/2"),
            ("bottom", reading, f"h-{band_h}+({band_h}-th)/2"),
        ):
            # Relative ASCII filenames avoid filter escaping; expansion=none treats percent signs literally.
            name = f"{side}-{i}.txt"
            (staging / name).write_text(text, encoding="utf-8")
            filters.append(
                f"drawtext={font_option}textfile={name}:expansion=none:fontcolor=white:"
                f"fontsize={font_size}:x=4:y={y}:enable='gte(t,{start:.9f})*lt(t,{end:.9f})'"
            )
    return ",".join(filters)


def _render(draft: Path, intervals: list[dict], staging: Path) -> None:
    try:
        width, height, _ = finish.probe(draft)
    except (subprocess.CalledProcessError, KeyError, IndexError) as e:
        raise RuntimeError(f"{draft.name} の映像情報を取得できません") from e
    font = ""
    if path := _font():
        font = "font" + path.suffix.lower()
        shutil.copyfile(path, staging / font)
    segments = []
    reel_cursor = 0.0
    for i, interval in enumerate(intervals):
        name = REEL if len(intervals) == 1 else f"part-{i}.mp4"
        start, end = interval["start_s"], interval["end_s"]
        _run_ffmpeg([
            "-ss", f"{start:.9f}", "-i", str(draft), "-t", f"{end - start:.9f}",
            "-map", "0:v:0", "-map", "0:a:0?", "-vf", _filters(interval, width, height, staging, font),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", name,
        ], staging)
        try:
            _, _, actual_dur = finish.probe(staging / name)
        except (subprocess.CalledProcessError, KeyError, IndexError):
            actual_dur = end - start
        interval["reel_start_s"] = round(reel_cursor, 9)
        reel_cursor += actual_dur
        interval["reel_end_s"] = round(reel_cursor, 9)
        segments.append(f"file '{name}'\n")
    if len(segments) > 1:
        (staging / "concat.txt").write_text("".join(segments), encoding="ascii")
        _run_ffmpeg(["-f", "concat", "-i", "concat.txt", "-c", "copy", REEL], staging)


def generate_diff_reel(
    workdir: Path | str,
    changed_scenes: Mapping[str, list[dict]],
    *,
    timestamps: dict | None = None,
    pad_s: float = 1.0,
) -> dict:
    """DRAFT の差分を作り、完成したファイルだけを置換する(マニフェストは最後)。"""
    workdir = Path(workdir).resolve()
    if timestamps is None:
        timestamps = json.loads((workdir / "timestamps.json").read_text(encoding="utf-8"))
    notes = review_sheet.read_notes(workdir, current_cues=timestamps["subtitles"])
    intervals = plan_intervals(timestamps, changed_scenes, notes, pad_s)
    can_render = bool(intervals) and "drawtext" in preflight.ffmpeg_filters()
    if intervals and not can_render:
        print("警告: ffmpeg に drawtext フィルタが無いため diff_reel.mp4 の生成を省略しマニフェストのみ記録します", file=sys.stderr)
    manifest = {"has_reel": can_render, "intervals": intervals}
    with tempfile.TemporaryDirectory(prefix=".diff-reel-", dir=workdir) as tmp:
        staging = Path(tmp)
        if can_render:
            _render(workdir / "draft.mp4", intervals, staging)
        (staging / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if can_render:
            os.replace(staging / REEL, workdir / REEL)
        else:
            (workdir / REEL).unlink(missing_ok=True)
        os.replace(staging / MANIFEST, workdir / MANIFEST)
    return manifest
