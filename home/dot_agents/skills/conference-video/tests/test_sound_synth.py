"""AC-38: reproducible offline sound, aligned to the same CFR as the picture."""

from array import array
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import wave

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/sound_synth.py"


class SoundSynthTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.wav = self.directory / "sound.wav"
        self.cues = self.directory / "cues.json"

    def generate(self, preset, duration=1, *args):
        return subprocess.run([sys.executable, str(SCRIPT), "--preset", preset,
                               "--duration", str(duration), "--out", str(self.wav), *args],
                              capture_output=True, text=True, check=False)

    def read_audio(self, channels=1):
        with wave.open(str(self.wav)) as w:
            self.assertEqual((w.getnchannels(), w.getframerate(), w.getsampwidth()), (channels, 48000, 2))
            audio = array("h", w.readframes(w.getnframes()))
        if sys.byteorder == "big":
            audio.byteswap()
        return audio

    def test_presets_are_distinct_deterministic_unclipped_and_audible(self):
        signatures = []
        for preset in ("light", "dark"):
            with self.subTest(preset=preset):
                result = self.generate(preset)
                self.assertEqual(result.returncode, 0, result.stderr)
                first = self.wav.read_bytes()
                result = self.generate(preset)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.wav.read_bytes(), first)
                samples = self.read_audio()
                self.assertEqual(len(samples), 48000)
                self.assertGreater(max(abs(x) for x in samples), 500)
                self.assertLess(max(abs(x) for x in samples), 32767)
                signatures.append(first)
        self.assertNotEqual(*signatures)

    def test_timestamps_frame_wins_over_seconds_and_equals_exact_time_list(self):
        self.cues.write_text(json.dumps({"fps": 30, "subtitles": [{"start_frame": 12, "start_s": 0.1}]}))
        result = self.generate("light", 1, "--cues", str(self.cues), "--channels", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        aligned = self.wav.read_bytes()
        samples = self.read_audio(channels=2)
        self.assertEqual(len(samples), 96000)
        self.assertFalse(any(samples[:12 * 1600 * 2]))
        self.assertTrue(any(samples[12 * 1600 * 2:12 * 1600 * 2 + 96]))
        self.assertNotEqual(samples[::2], samples[1::2])
        self.cues.write_text("[0.4]")
        self.assertEqual(self.generate("light", 1, "--cues", str(self.cues), "--channels", "2").returncode, 0)
        self.assertEqual(self.wav.read_bytes(), aligned)

    def test_overlapping_cues_are_limited_and_invalid_input_does_not_replace_output(self):
        self.cues.write_text(json.dumps([0.0] * 64))
        result = self.generate("dark", 0.13, "--cues", str(self.cues))
        self.assertEqual(result.returncode, 0, result.stderr)
        samples = self.read_audio()
        self.assertEqual(len(samples), 6240)
        self.assertLess(max(abs(x) for x in samples), 32767)
        before = self.wav.read_bytes()
        for duration in ("nan", "inf", "-1", "0.000001"):
            with self.subTest(duration=duration):
                self.assertEqual(self.generate("light", duration).returncode, 2)
        self.cues.write_text("[NaN]")
        self.assertEqual(self.generate("light", 1, "--cues", str(self.cues)).returncode, 2)
        self.assertEqual(self.wav.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
