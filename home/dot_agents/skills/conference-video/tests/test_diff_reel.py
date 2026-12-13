"""差分の区間選択と DRAFT からの切り出しを検証する。"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import diff_reel  # noqa: E402
import finish  # noqa: E402
import review_sheet  # noqa: E402


def timestamps(ranges, total):
    return {
        "subtitles": [
            {"index": i, "cue_id": f"s{i}", "text": f"曲{i}", "spoken": f"キョク{i}",
             "start_s": start, "end_s": end}
            for i, (start, end) in enumerate(ranges)
        ],
        "total_duration_s": total,
    }


class IntervalTests(unittest.TestCase):
    def test_scene_change_union_notes_pads_clamps_and_merges_up_to_half_second(self):
        ts = timestamps([(0.2, 1.0), (3.5, 4.0), (6.51, 7.5), (10.2, 10.7), (12, 13)], 13.5)
        rows = ts["subtitles"]
        rows[1]["phrases"] = [{"text": "キョク"}, {"text": "イチ"}]
        changed = {"first-scene": [rows[0]], "last-scene": [rows[-1]]}
        notes = [
            {"id": "c:s0", "line": 1, "stale": False, "status": "open", "note": "発音確認"},
            {"id": "c:s1", "line": 2, "stale": False, "status": "proposed", "note": "元の指摘", "proposal": "新しい読み"},
            {"id": "c:s2", "line": 3, "stale": False, "status": "open", "note": "確認"},
            {"id": "c:gone", "line": 4, "stale": True, "status": "open", "note": "消えた"},
            {"id": "c:s3", "line": 4, "stale": False, "status": "fixed", "note": "済み"},
        ]
        planned = diff_reel.plan_intervals(ts, changed, notes)
        self.assertEqual([(i["start_s"], i["end_s"]) for i in planned], [(0, 5), (5.51, 8.5), (11, 13.5)])
        first, second = planned[0]["cues"]
        self.assertEqual(first["note_ids"], ["c:s0"])
        self.assertEqual(first["reasons"], ["シーン変更: first-scene", "未対応: 発音確認"])
        self.assertEqual(second["reading"], "キョク|イチ")
        self.assertEqual(second["reasons"], ["修正提案: 新しい読み"])
        self.assertEqual(planned[1]["cues"][0]["reading"], "キョク2")

    def test_annotation_text_is_literal_and_typical_1080p_keeps_the_frame_width_and_height(self):
        ts = timestamps([(0.5, 1)], 2)
        ts["subtitles"][0]["spoken"] = "A:B '%{pts}' \\ 50%"
        rows = ts["subtitles"]
        interval, = diff_reel.plan_intervals(ts, {"主題": rows}, [])
        with tempfile.TemporaryDirectory(prefix="日本語 ' ") as temp:
            stage = Path(temp)
            graph = diff_reel._filters(interval, 1920, 1080, stage, "")
            self.assertIn("pad=iw:ih+180:0:90", graph)
            self.assertEqual(graph.count("expansion=none"), 2)
            self.assertNotIn("ass=", graph)
            self.assertNotIn("fontfile=", graph)
            self.assertIn("[#s0]", (stage / "top-0.txt").read_text(encoding="utf-8"))
            self.assertEqual((stage / "bottom-0.txt").read_text(encoding="utf-8"), "TTS: A:B '%{pts}' \\ 50%")


class ReelTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="差分 ' ")
        self.addCleanup(temp.cleanup)
        self.workdir = Path(temp.name)
        self.ts = timestamps([(1.0, 2.0), (6.0, 7.0)], 8.0)
        (self.workdir / "timestamps.json").write_text(json.dumps(self.ts), encoding="utf-8")
        (self.workdir / "video.mp4").write_bytes(b"leave final alone")

    def test_empty_manifest_clears_old_reel_without_probing_draft(self):
        (self.workdir / diff_reel.REEL).write_bytes(b"obsolete")
        with mock.patch.object(diff_reel, "_render") as render:
            manifest = diff_reel.generate_diff_reel(self.workdir, {})
        render.assert_not_called()
        self.assertEqual(manifest, {"has_reel": False, "intervals": []})
        self.assertEqual(json.loads((self.workdir / diff_reel.MANIFEST).read_text()), manifest)
        self.assertFalse((self.workdir / diff_reel.REEL).exists())
        self.assertEqual((self.workdir / "video.mp4").read_bytes(), b"leave final alone")

    def test_render_failure_keeps_both_previous_outputs(self):
        for name in (diff_reel.REEL, diff_reel.MANIFEST):
            (self.workdir / name).write_bytes(b"previous")
        with mock.patch.object(diff_reel, "_render", side_effect=RuntimeError("broken ffmpeg")):
            with self.assertRaisesRegex(RuntimeError, "broken ffmpeg"):
                diff_reel.generate_diff_reel(self.workdir, {"scene": self.ts["subtitles"]})
        for name in (diff_reel.REEL, diff_reel.MANIFEST):
            self.assertEqual((self.workdir / name).read_bytes(), b"previous")
        self.assertEqual(list(self.workdir.glob(".diff-reel-*")), [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe が必要")
    def test_drawtext_reel_keeps_picture_size_adds_bands_and_preserves_audio(self):
        draft = self.workdir / "draft.mp4"
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x180:r=30:d=8",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=8", "-c:v", "libx264", "-c:a", "aac", str(draft),
        ], check=True)
        before = draft.read_bytes()
        review_sheet.notes_store(self.workdir).update("c:s1", None, review_sheet.make_entry(
            1, "古い表記", "音量50%: '%{pts}' を確認", cue_id="s1",
        ))
        manifest = diff_reel.generate_diff_reel(self.workdir, {"scene": [self.ts["subtitles"][0]]})
        self.assertTrue(manifest["has_reel"])
        self.assertEqual(manifest["intervals"][1]["cues"][0]["note_ids"], ["c:s1"])
        reel = self.workdir / diff_reel.REEL
        width, height, duration = finish.probe(reel)
        self.assertEqual((width, height), (320, 228))
        self.assertAlmostEqual(duration, 6, delta=0.15)
        streams = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
            "stream=codec_type", "-of", "csv=p=0", str(reel),
        ])
        self.assertEqual(streams.strip(), b"audio")
        frame = subprocess.check_output([
            "ffmpeg", "-v", "error", "-ss", "1.5", "-i", str(reel), "-frames:v", "1",
            "-threads", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ])
        row_bytes = width * 3
        self.assertGreater(max(frame[:24 * row_bytes]), 180)  # letters drawn on upper band
        self.assertGreater(max(frame[-24 * row_bytes:]), 180)  # TTS reading on lower band
        self.assertLess(max(frame[:3]), 15)  # black corner, not a resized frame
        self.assertGreater(frame[24 * row_bytes], 180)  # first picture row remains red
        self.assertEqual(draft.read_bytes(), before)
        self.assertEqual((self.workdir / "video.mp4").read_bytes(), b"leave final alone")
        # Measured reel_start_s / reel_end_s are recorded for each interval
        self.assertEqual(manifest["intervals"][0]["reel_start_s"], 0.0)
        self.assertGreater(manifest["intervals"][0]["reel_end_s"], 0.0)
        self.assertAlmostEqual(
            manifest["intervals"][1]["reel_start_s"],
            manifest["intervals"][0]["reel_end_s"],
            places=6,
        )

    def test_missing_drawtext_degrades_to_manifest_only_without_failing(self):
        (self.workdir / diff_reel.REEL).write_bytes(b"stale reel")
        with mock.patch.object(diff_reel.preflight, "ffmpeg_filters", return_value=set()):
            manifest = diff_reel.generate_diff_reel(self.workdir, {"01-a": [self.ts["subtitles"][0]]}, timestamps=self.ts)
        self.assertFalse(manifest["has_reel"])
        self.assertEqual(len(manifest["intervals"]), 1)
        self.assertFalse((self.workdir / diff_reel.REEL).exists())
        saved = json.loads((self.workdir / diff_reel.MANIFEST).read_text(encoding="utf-8"))
        self.assertFalse(saved["has_reel"])
        self.assertEqual(len(saved["intervals"]), 1)
