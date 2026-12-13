"""AC-37: normalized audio and exact 30 fps boundaries from cumulative samples."""

import contextlib
from fractions import Fraction
import io
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "scripts"), str(HERE)]
import tts_generate
from fake_voicevox import FakeVoicevox
from voicevox_engine import Engine
from wavutil import compute_cfr_frames, ensure_pcm48k_mono, wav_info


def pcm(rate, channels, width, frames):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        w.writeframes(frames)
    return out.getvalue()


class ChunkSyncTests(unittest.TestCase):
    def test_normalization_preserves_48k_and_converts_stereo_and_sample_widths(self):
        already = pcm(48000, 1, 2, b"\x00\x00\x64\x00")
        self.assertIs(ensure_pcm48k_mono(already), already)
        for rate in (16000, 24000, 44100, 48000, 96000):
            with self.subTest(rate=rate):
                # Stereo channels contain 1000 and 3000: downmix is 2000, not left-only.
                frame = b"\xe8\x03\xb8\x0b"
                normalized = ensure_pcm48k_mono(pcm(rate, 2, 2, frame * rate))
                self.assertEqual(wav_info(normalized), (1, 2, 48000, 1.0))
                with wave.open(io.BytesIO(normalized)) as w:
                    self.assertEqual(w.readframes(w.getnframes()), b"\xd0\x07" * 48000)
        normalized = ensure_pcm48k_mono(pcm(48000, 1, 1, b"\x80\xff\x00"))
        with wave.open(io.BytesIO(normalized)) as w:
            self.assertEqual(w.readframes(3), b"\x00\x00\x00\x7f\x00\x80")
        normalized = ensure_pcm48k_mono(pcm(24000, 1, 2, b"\x00\x00\x64\x00"))
        with wave.open(io.BytesIO(normalized)) as w:
            self.assertEqual(w.readframes(4), b"\x00\x00\x32\x00\x64\x00\x64\x00")
        with self.assertRaises((ValueError, wave.Error)):
            ensure_pcm48k_mono(already[:-1])
        zero_rate = already[:24] + b"\x00" * 4 + already[28:]
        with self.assertRaises((ValueError, wave.Error)):
            ensure_pcm48k_mono(zero_rate)

    def test_cfr_properties_over_1000_random_chunk_sequences(self):
        rng = random.Random(37)
        for case in range(1000):
            fps, rate = rng.choice([(30, 48000), (24, 44100), (60, 48000)])
            counts = [rng.randrange(500000) for _ in range(rng.randrange(1, 50))]
            rows = compute_cfr_frames(counts, fps, rate)
            self.assertEqual(len(rows), len(counts))
            start = previous_end = 0
            for i, (n, row) in enumerate(zip(counts, rows)):
                end = start + n
                self.assertEqual(row, {
                    "index": i, "samples": n,
                    "cum_start_samples": start, "cum_end_samples": end,
                    "start_frame": previous_end, "end_frame": round(Fraction(end * fps, rate)),
                    "duration_frames": row["end_frame"] - previous_end,
                    "start_s": start / rate, "end_s": end / rate, "duration_s": n / rate,
                }, case)
                self.assertLessEqual(previous_end, row["end_frame"], case)
                start, previous_end = end, row["end_frame"]
            self.assertLessEqual(abs(previous_end - Fraction(sum(counts) * fps, rate)), Fraction(1, 2))

    def test_cfr_supports_bankers_rounding_and_zero_length_chunks(self):
        self.assertEqual(compute_cfr_frames([]), [])
        self.assertEqual([x["end_frame"] for x in compute_cfr_frames([800, 0, 1600, 1600])], [0, 0, 2, 2])
        with self.assertRaises(ValueError):
            compute_cfr_frames([5, -1])


class VoicevoxEngineTests(unittest.TestCase):
    def test_optional_sampling_rate_does_not_mutate_query_or_change_defaults(self):
        engine = Engine()
        original = {"outputSamplingRate": 24000}
        with patch.object(engine, "_call", return_value=original) as call:
            self.assertIs(engine.audio_query("本文", 2), original)
            self.assertEqual(engine.audio_query("本文", 2, output_sampling_rate=48000), {"outputSamplingRate": 48000})
            self.assertEqual(original["outputSamplingRate"], 24000)
            engine.synthesis(original, 2)
            self.assertIs(call.call_args.kwargs["body"], original)
            engine.synthesize(original, 2, output_sampling_rate=48000)
            self.assertEqual(call.call_args.kwargs["body"]["outputSamplingRate"], 48000)
            self.assertEqual(original["outputSamplingRate"], 24000)

    def test_speaker_license_info_for_voicevox_and_aivis_api(self):
        engine = Engine()
        speaker = {"name": "話者", "speaker_uuid": "speaker-uuid", "styles": [{"id": 2}]}
        model = {"manifest": {"uuid": "model-uuid", "license": "ACML-1.0"}, "speakers": [speaker]}
        with patch.object(engine, "_call", side_effect=[[speaker], {"model-uuid": model}]):
            info = engine.speaker_license_info(2)
        self.assertEqual((info["uuid"], info["license"], info["speaker_uuid"]), ("model-uuid", "ACML-1.0", "speaker-uuid"))
        with patch.object(engine, "_call", side_effect=[[speaker], None, {"policy": "独自話者利用条件"}]):
            info = engine.speaker_license_info(2)
        self.assertEqual((info["name"], info["policy"], info["license"]), ("話者", "独自話者利用条件", None))
        with patch.object(engine, "_call", return_value=[speaker]):
            self.assertIsNone(engine.speaker_license_info(999))


class TtsChunkSyncTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.narration = self.work / "narration.txt"
        self.narration.write_text("subtitles:\n- 甲です。\n- 乙です。\n- 丙です。\n", encoding="utf-8")

    def run_tts(self, url, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = tts_generate.main(["--narration", str(self.narration), "--workdir", str(self.work),
                                      "--engine-url", url, "--yomi", *args])
        return code, err.getvalue()

    def test_mixed_rate_chunks_and_existing_cache_normalize_before_timestamps(self):
        with FakeVoicevox() as fake:
            fake.rates = [24000, 16000, 44100]
            code, err = self.run_tts(fake.url)
            self.assertEqual(code, 0, err)
            ts_path = self.work / "timestamps.json"
            before = ts_path.read_bytes()
            ts = json.loads(before)
            self.assertEqual((ts["fps"], ts["sample_rate"]), (30, 48000))
            chunks = sorted((self.work / ".tts-cache").glob("*.wav"))
            samples = []
            for path in chunks:
                with wave.open(str(path)) as w:
                    self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 48000))
                    samples.append(w.getnframes())
            with wave.open(str(self.work / "voiceover.wav")) as w:
                self.assertEqual(w.getnframes(), sum(samples))
            rows = ts["subtitles"]
            self.assertCountEqual([row["samples"] for row in rows], samples)
            for row, expected in zip(rows, compute_cfr_frames([row["samples"] for row in rows])):
                for name in ("start_frame", "end_frame"):
                    self.assertEqual(row[name], expected[name])
            code, err = self.run_tts(fake.url)
            self.assertEqual(code, 0, err)
            self.assertEqual(fake.synthesis_count(), 3)
            self.assertEqual(ts_path.read_bytes(), before)

    def test_legacy_24k_cache_is_accepted_without_resynthesis(self):
        with FakeVoicevox() as fake:
            code, err = self.run_tts(fake.url)
            self.assertEqual(code, 0, err)
            for path in (self.work / ".tts-cache").glob("*.wav"):
                path.write_bytes(pcm(24000, 1, 2, b"\x10\x00" * 9600))
            code, err = self.run_tts(fake.url)
            self.assertEqual(code, 0, err)
            self.assertEqual(fake.synthesis_count(), 3)
            ts = json.loads((self.work / "timestamps.json").read_bytes())
            self.assertEqual([row["samples"] for row in ts["subtitles"]], [19200] * 3)

    def test_isolated_tts_accepts_approved_metadata_and_scopes_cache_to_model_hash(self):
        model = {"uuid": "11111111-2222-4333-8444-555555555555", "license": "CC0-1.0"}
        lock = self.work / "models.json"
        with FakeVoicevox() as fake, patch.object(tts_generate.isolation_guard, "enforce_isolation"):
            fake.aivm_models = {
                model["uuid"]: {
                    "manifest": {"uuid": model["uuid"], "license": model["license"]},
                    "speakers": [{
                        "name": "四国めたん",
                        "speaker_uuid": "00000000-0000-4000-8000-000000000002",
                        "styles": [{"id": 2, "name": "ノーマル"}],
                    }],
                }
            }
            for i, sha in enumerate(("a" * 64, "a" * 64, "b" * 64)):
                model["sha256"] = sha
                lock.write_text(json.dumps({
                    "allowed_licenses": ["ACML-1.0", "CC0-1.0"],
                    "denied_license_patterns": ["ACML-NC", "NC", "AGPL", "PolyForm"],
                    "approved_models": [model],
                }))
                code, err = self.run_tts(fake.url, "--isolated", "--model-license-lock", str(lock),
                                         "--model-meta", json.dumps(model))
                self.assertEqual(code, 0, err)
                self.assertEqual(fake.synthesis_count(), (3, 3, 6)[i])

    def test_isolated_tts_rejects_mismatched_speaker_model_binding_with_exit_4(self):
        """M-1: --model-meta を自己申告しても ENGINE の話者→モデル UUID/license が不一致なら exit 4。"""
        model = {"uuid": "11111111-2222-4333-8444-555555555555", "sha256": "a" * 64, "license": "ACML-1.0"}
        lock = self.work / "models.json"
        lock.write_text(json.dumps({
            "allowed_licenses": ["ACML-1.0", "CC0-1.0"],
            "denied_license_patterns": ["ACML-NC", "NC", "AGPL", "PolyForm"],
            "approved_models": [model],
        }))
        with FakeVoicevox() as fake, patch.object(tts_generate.isolation_guard, "enforce_isolation"):
            # /aivm_models が無い(未束縛話者)
            code, err = self.run_tts(fake.url, "--isolated", "--model-license-lock", str(lock),
                                     "--model-meta", json.dumps(model), "--speaker", "2")
            self.assertEqual(code, 4, err)
            self.assertEqual(fake.synthesis_count(), 0)
            # 話者 2 は承認モデルだが話者 3 は未承認(別モデル) → 話者 3 を指定すると exit 4
            fake.aivm_models = {
                model["uuid"]: {
                    "manifest": {"uuid": model["uuid"], "license": "ACML-1.0"},
                    "speakers": [{
                        "name": "四国めたん",
                        "speaker_uuid": "00000000-0000-4000-8000-000000000002",
                        "styles": [{"id": 2, "name": "ノーマル"}],
                    }],
                },
                "99999999-2222-4333-8444-555555555555": {
                    "manifest": {"uuid": "99999999-2222-4333-8444-555555555555", "license": "ACML-NC-1.0"},
                    "speakers": [{
                        "name": "ずんだもん",
                        "speaker_uuid": "00000000-0000-4000-8000-000000000003",
                        "styles": [{"id": 3, "name": "ノーマル"}],
                    }],
                },
            }
            code, err = self.run_tts(fake.url, "--isolated", "--model-license-lock", str(lock),
                                     "--model-meta", json.dumps(model), "--speaker", "3")
            self.assertEqual(code, 4, err)
            self.assertEqual(fake.synthesis_count(), 0)

    def test_tts_isolation_and_license_fail_before_engine_or_outputs(self):
        transcript = self.work / "timestamps.json"
        transcript.write_bytes(b"keep")
        with patch.object(tts_generate.isolation_guard, "enforce_isolation", side_effect=SystemExit(3)) as enforce:
            self.assertEqual(self.run_tts("invalid", "--isolated")[0], 3)
            enforce.assert_called_once_with()
        with patch.object(tts_generate.isolation_guard, "enforce_isolation"):
            self.assertEqual(self.run_tts("invalid", "--isolated")[0], 4)
        lock = str(HERE.parent / "assets/model-licenses.lock.json")
        self.assertEqual(self.run_tts("invalid", "--model-license-lock", lock, "--model-meta", '{"license":"ACML-NC-1.0"}')[0], 4)
        self.assertEqual(self.run_tts("invalid", "--model-license-lock", lock)[0], 4)
        self.assertEqual(transcript.read_bytes(), b"keep")
        self.assertFalse((self.work / ".tts-cache").exists())


if __name__ == "__main__":
    unittest.main()
