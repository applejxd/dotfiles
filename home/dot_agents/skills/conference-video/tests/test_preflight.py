"""AC-30/32/36/38: preflight checks the v3 stack without requiring libass or TTS."""

import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import preflight


class PreflightTests(unittest.TestCase):
    def test_only_required_audio_filters_are_mandatory(self):
        with mock.patch.object(preflight.shutil, 'which', side_effect=lambda program: program), \
             mock.patch.object(preflight, 'ffmpeg_filters', return_value={'loudnorm', 'sidechaincompress', 'aresample'}):
            self.assertTrue(preflight.check_ffmpeg()[0])
        with mock.patch.object(preflight.shutil, 'which', side_effect=lambda program: program), \
             mock.patch.object(preflight, 'ffmpeg_filters', return_value={'ass', 'loudnorm', 'sidechaincompress'}):
            ok, message = preflight.check_ffmpeg()
            self.assertFalse(ok)
            self.assertIn('aresample', message)

    def test_node_24_is_the_minimum(self):
        with mock.patch.object(preflight.shutil, 'which', return_value='node'), \
             mock.patch.object(preflight.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'v23.2.0\n', '')):
            self.assertFalse(preflight.check_node()[0])

    def test_preflight_validates_empty_wave_a_lock_and_rejects_bad_lock(self):
        self.assertTrue(preflight.check_license_lock(preflight.MODEL_LICENSE_LOCK)[0])
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / 'lock.json'
            lock.write_text('{"allowed_licenses":["ACML-NC-1.0"],"denied_license_patterns":[],"approved_models":[]}', encoding='utf-8')
            self.assertFalse(preflight.check_license_lock(lock)[0])

    def test_skip_tts_and_optional_ass_are_explicit_in_output(self):
        with contextlib.ExitStack() as stack:
            for name in ('check_node', 'check_hyperframes', 'check_browser', 'check_ffmpeg', 'check_font', 'check_license_lock'):
                stack.enter_context(mock.patch.object(preflight, name, return_value=(True, name)))
            stack.enter_context(mock.patch.object(preflight, 'ffmpeg_filters', return_value=set()))
            engine = stack.enter_context(mock.patch.object(preflight, 'check_engine'))
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            self.assertEqual(preflight.main(['--skip-tts']), 0)
        engine.assert_not_called()
        self.assertIn('optional', out.getvalue())
        self.assertIn('ass', out.getvalue())
