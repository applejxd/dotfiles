"""AC-30: v3 下書きビルドを偽 HyperFrames・偽 ENGINE・実リンタ/ffmpeg で検証。"""

import contextlib
import io
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import wave

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'scripts'))
sys.path.insert(0, str(HERE))
import build
import review_sheet
from fake_voicevox import FakeVoicevox

SPECS = 'LOOK: #F4F1EA 3px\nBANNED: cards\n'
TEXTS = ['ひとつめです。', 'ふたつめです。', 'みっつめです。']
STAGE = '<main data-no-timeline data-composition-id="demo" data-width="1920" data-height="1080" data-duration="10">{}</main>'
FAKE = shlex.join([sys.executable, str(HERE / 'fake_hyperframes.py')])


@unittest.skipUnless(all(shutil.which(exe) for exe in ('node', 'ffmpeg', 'ffprobe')), 'Node/ffmpeg/ffprobe が必要')
class BuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.write('SPEC.md', SPECS)
        self.write('composition.html', STAGE.format('<canvas></canvas>'))
        (self.work / 'scenes').mkdir()
        for name in ('01-hook', '02-result', '03-end'):
            self.write(f'scenes/{name}.html', STAGE.format('<canvas></canvas>'))
        self.write_timing()

    def write(self, name, text):
        (self.work / name).write_text(text, encoding='utf-8')

    def write_timing(self, texts=TEXTS, counts=(15, 17, 16)):
        start = 0
        rows = []
        for i, (text, frames) in enumerate(zip(texts, counts)):
            end = start + frames
            rows.append({'index': i, 'text': text, 'start_s': start / 30, 'end_s': end / 30,
                         'duration_s': frames / 30, 'samples': frames * 1600, 'start_frame': start, 'end_frame': end})
            start = end
        self.write('timestamps.json', json.dumps({'fps': 30, 'total_duration_s': start / 30, 'subtitles': rows}))
        self.write('narration.txt', 'subtitles:\n' + ''.join(f'- {text}\n' for text in texts))
        with wave.open(str(self.work / 'voiceover.wav'), 'wb') as wav:
            wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
            wav.writeframes(bytes(start * 1600 * 2))

    def build(self, *args, tts=False, fake=True):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = build.main(['--workdir', str(self.work), *(['--render-command', FAKE] if fake else []),
                               *([] if tts else ['--no-tts']), *args])
        return code, out.getvalue()

    def succeed(self, *args, **kwargs):
        code, out = self.build(*args, **kwargs)
        self.assertEqual(code, 0, out)

    def calls(self):
        log = self.work / 'hyperframes-calls.jsonl'
        return [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []

    def clear_calls(self):
        (self.work / 'hyperframes-calls.jsonl').unlink(missing_ok=True)

    def records(self):
        return json.loads((self.work / 'build.json').read_text())['entries']

    def diff_manifest(self):
        return json.loads((self.work / 'diff_manifest.json').read_text())

    def test_build_renders_scenes_concat_finishes_and_reuses_all_when_unchanged(self):
        self.write('video.mp4', 'do not overwrite')
        self.succeed('--sfx')
        self.assertEqual([(c['html'], c['start'], c['end']) for c in self.calls()], [
            ('scenes/01-hook.html', 0, 15), ('scenes/02-result.html', 0, 17), ('scenes/03-end.html', 0, 16),
        ])
        self.assertEqual(set(self.records()), {'01-hook', '02-result', '03-end'})
        self.assertEqual(self.records()['02-result']['lines'][0]['index'], 1)
        self.assertEqual(set(self.records()['02-result']), {'fingerprint', 'lines', 'mp4', 'rendered_at'})
        self.assertEqual(self.diff_manifest(), {'has_reel': False, 'intervals': []})
        self.assertFalse((self.work / 'diff_reel.mp4').exists())
        self.assertTrue((self.work / 'draft_silent.mp4').is_file())
        self.assertTrue((self.work / 'draft.mp4').is_file())
        self.assertIn('DRAFT', (self.work / 'subtitles.draft.ass').read_text())
        self.assertEqual((self.work / 'video.mp4').read_text(), 'do not overwrite')
        with wave.open(str(self.work / 'sfx.wav'), 'rb') as wav:
            self.assertEqual((wav.getframerate(), wav.getnframes()), (48000, 76800))
        probe = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                         'stream=r_frame_rate,nb_frames', '-of', 'json', str(self.work / 'draft_silent.mp4')])
        self.assertEqual(json.loads(probe)['streams'], [{'r_frame_rate': '30/1', 'nb_frames': '48'}])
        before = (self.work / 'draft.mp4').stat().st_mtime_ns
        self.clear_calls()
        self.succeed('--sfx')
        self.assertEqual(self.calls(), [])
        self.assertEqual((self.work / 'draft.mp4').stat().st_mtime_ns, before)
        self.succeed()  # disabling SFX changes only the mix, not the rendered scenes
        self.assertEqual(self.calls(), [])
        self.assertGreater((self.work / 'draft.mp4').stat().st_mtime_ns, before)

    def test_stale_timestamps_are_rejected_when_reusing_audio(self):
        self.write('narration.txt', 'subtitles:\n- 新しい台本です。\n')
        code, out = self.build()
        self.assertEqual(code, 2, out)
        self.assertIn('narration.txt', out)
        self.assertEqual(self.calls(), [])

    def test_build_diffs_changed_scenes_and_notes_and_removes_a_stale_reel(self):
        self.write('video.mp4', 'unchanged')
        key = review_sheet.note_key(TEXTS[0])
        review_sheet.notes_store(self.work).update(key, None, review_sheet.make_entry(1, TEXTS[0], '聞き直す'))
        review_sheet.propose_notes(self.work, [key])
        self.succeed()  # The initial render alone is not a change, but proposed notes are included.
        self.assertEqual(self.diff_manifest()['intervals'][0]['cues'][0]['note_ids'], [key])
        self.write('scenes/03-end.html', STAGE.format('<canvas></canvas><p>更新</p>'))
        self.succeed()
        manifest = self.diff_manifest()
        self.assertTrue(manifest['has_reel'])
        self.assertTrue((self.work / 'diff_reel.mp4').is_file())
        self.assertEqual([c['line'] for c in manifest['intervals'][0]['cues']], [1, 3])
        self.assertIn('03-end', manifest['intervals'][0]['cues'][1]['reasons'][0])
        review_sheet.change_status(self.work, [key], review_sheet.FIXED)
        self.succeed()
        self.assertFalse(self.diff_manifest()['has_reel'])
        self.assertFalse((self.work / 'diff_reel.mp4').exists())
        self.assertEqual((self.work / 'video.mp4').read_text(), 'unchanged')

    def test_no_tts_rejects_inline_reading_changes_with_identical_display_text(self):
        self.write('narration.txt', 'subtitles:\n- [#x] {ひとつめ|ヒトツメ}です。\n' +
                   ''.join(f'- {text}\n' for text in TEXTS[1:]))
        with FakeVoicevox() as engine:
            self.succeed('--engine-url', engine.url, '--yomi', tts=True)
        self.succeed()
        narr = self.work / 'narration.txt'
        self.write('narration.txt', narr.read_text().replace('ヒトツメ', 'ヒトツ'))
        code, out = self.build()
        self.assertEqual(code, 2, out)
        self.assertIn('--no-tts', out)

    def test_changing_one_scene_asset_narration_or_html_only_rerenders_that_scene(self):
        (self.work / 'scenes/data').mkdir()
        self.write('scenes/data/curve.csv', 'x,y\n1,2')
        self.write('scenes/02-result.html', STAGE.format('<canvas></canvas><script>const DEPENDS = ["./data/curve.csv"];</script>'))
        self.succeed()
        self.clear_calls()
        self.write('scenes/data/curve.csv', 'x,y\n2,1')
        self.succeed()
        self.assertEqual([c['html'] for c in self.calls()], ['scenes/02-result.html'])
        self.clear_calls()
        self.write_timing(texts=[TEXTS[0], TEXTS[1], '新しい結論です。'])
        self.succeed()
        self.assertEqual([c['html'] for c in self.calls()], ['scenes/03-end.html'])
        self.clear_calls()
        self.write('scenes/01-hook.html', STAGE.format('<canvas></canvas><p>入口</p>'))
        self.succeed()
        self.assertEqual([c['html'] for c in self.calls()], ['scenes/01-hook.html'])

    def test_shared_fingerprints_and_forced_rerenders(self):
        self.succeed()
        for file in ('SPEC.md', 'composition.html'):
            self.clear_calls()
            self.write(file, (self.work / file).read_text() + '\n')
            self.succeed()
            self.assertEqual(len(self.calls()), 3)
        self.clear_calls()
        self.succeed('--theme', 'swiss-signal')
        self.assertEqual(len(self.calls()), 3)
        self.clear_calls()
        self.succeed('--theme', 'swiss-signal', '--full')
        self.assertEqual(len(self.calls()), 3)
        self.clear_calls()
        self.succeed('--theme', 'swiss-signal', '--rerender', '02-result')
        self.assertEqual([c['html'] for c in self.calls()], ['scenes/02-result.html'])

    def test_single_composition_uses_absolute_cfr_ranges_by_data_scene(self):
        shutil.rmtree(self.work / 'scenes')
        self.write('composition.html', STAGE.format(
            '<section data-scene="intro" data-lines="1-2"></section><section data-scene="outro" data-lines="3"></section>'))
        self.succeed()
        self.assertEqual([(c['html'], c['start'], c['end']) for c in self.calls()], [
            ('composition.html', 0, 32), ('composition.html', 32, 48),
        ])

    def test_missing_inputs_and_corrupt_state_are_reported_together_before_tts(self):
        for name in ('composition.html', 'SPEC.md', 'narration.txt', 'timestamps.json', 'voiceover.wav'):
            (self.work / name).unlink()
        self.write('build.json', '{broken')
        with mock.patch('preflight.check_node', return_value=(False, 'Node missing')), \
             mock.patch('preflight.check_hyperframes', return_value=(False, 'hyperframes missing')), \
             mock.patch('preflight.check_browser', return_value=(False, 'chrome-headless-shell missing')), \
             mock.patch('preflight.check_ffmpeg', return_value=(False, 'ffmpeg missing')):
            code, out = self.build(fake=False)
        self.assertEqual(code, 2, out)
        for name in ('composition.html', 'SPEC.md', 'narration.txt', 'timestamps.json', 'voiceover.wav',
                     'build.json', 'Node', 'ffmpeg', 'hyperframes', 'chrome-headless-shell'):
            self.assertIn(name, out)
        self.assertEqual((self.work / 'build.json').read_text(), '{broken')
        self.assertEqual(self.calls(), [])

    def test_lint_and_render_failures_keep_the_previous_drafts(self):
        self.succeed()
        old = [(self.work / name).read_bytes() for name in ('draft.mp4', 'draft_silent.mp4')]
        for text, failure in [('<nav>HUD</nav>', 'video-grammar-no-slides'), ('<!-- FAKE_RENDER_FAIL -->', '02-result')]:
            self.clear_calls()
            self.write('scenes/02-result.html', STAGE.format(text))
            code, out = self.build()
            self.assertEqual(code, 1, out)
            self.assertIn(failure, out)
            self.assertEqual([(self.work / name).read_bytes() for name in ('draft.mp4', 'draft_silent.mp4')], old)
            if text.startswith('<nav'):
                self.assertEqual(self.calls(), [])

    def test_isolation_exit_3_precedes_input_and_license_checks(self):
        (self.work / 'SPEC.md').unlink()
        with mock.patch('isolation_guard.enforce_isolation', side_effect=SystemExit(3)) as guard:
            code, out = self.build('--isolated', '--model-meta', '{}')
        guard.assert_called_once()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.calls(), [])

    def test_model_license_violation_exits_4_before_building(self):
        lock = str(HERE.parent / 'assets/model-licenses.lock.json')
        code, out = self.build('--model-license-lock', lock, '--model-meta', '{"license":"ACML-NC-1.0"}')
        self.assertEqual(code, 4, out)
        self.assertIn('ACML-NC', out)
        self.assertEqual(self.calls(), [])

    def test_fake_engine_chunk_first_timing_feeds_real_linter_and_fake_renderer(self):
        for f in ('voiceover.wav', 'timestamps.json'):
            (self.work / f).unlink()
        with FakeVoicevox() as engine:
            self.succeed('--engine-url', engine.url, '--yomi', tts=True)
            self.clear_calls()
            self.succeed('--engine-url', engine.url, '--yomi', tts=True)
        self.assertEqual(self.calls(), [])
        self.assertEqual(json.loads((self.work / 'timestamps.json').read_text())['fps'], 30)

    def test_diff_reel_error_warns_without_failing_draft_build(self):
        with mock.patch('diff_reel.generate_diff_reel', side_effect=RuntimeError('drawtext missing')):
            code, out = self.build()
        self.assertEqual(code, 0, out)
        self.assertIn('差分動画の作成を省略', out)
        self.assertTrue((self.work / 'draft.mp4').is_file())
