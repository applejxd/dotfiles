"""AC-35/36: production's host guard is checked before starting isolated containers."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import pipeline

UUID = '12345678-1234-1234-1234-123456789abc'
LICENSE = 'ACML-1.0'


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.model = folder / 'speaker.aivmx'
        self.model.write_bytes(b'local commercial model')
        self.sha = hashlib.sha256(self.model.read_bytes()).hexdigest()
        self.lock = folder / 'model-licenses.lock.json'
        self.lock.write_text(json.dumps({
            'allowed_licenses': [LICENSE, 'CC0-1.0'], 'denied_license_patterns': ['NC'],
            'approved_models': [{'uuid': UUID, 'sha256': self.sha, 'license': LICENSE}],
        }))
        self.speakers = [{'speaker_uuid': UUID, 'styles': [{'id': 42}]}]
        self.args = ['produce', '--model-file', str(self.model), '--model-uuid', UUID, '--model-license', LICENSE,
                     '--model-license-lock', str(self.lock), '--speaker', '42']

    def cli(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            code = pipeline.main(list(args))
        return code, output.getvalue()

    def test_three_phase_dry_run_never_executes_tools_or_opens_network(self):
        with mock.patch.object(pipeline.subprocess, 'run') as run, mock.patch.object(pipeline, 'acquire_public_asset') as acquire:
            for args in (['setup'], ['acquire', '--public-url', 'https://example.test/clip.mp4', '--out', 'assets/clip.mp4'], self.args):
                with self.subTest(phase=args[0]):
                    code, out = self.cli(*args, '--dry-run')
                    self.assertEqual(code, 0, out)
                    self.assertIn(args[0], out)
            run.assert_not_called()
            acquire.assert_not_called()

    def test_setup_invokes_only_the_locked_setup_task(self):
        with mock.patch.object(pipeline.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(self.cli('setup')[0], 0)
        self.assertEqual(run.call_args.args[0], ['mise', 'run', 'setup:conference-video'])

    def test_acquire_rejects_non_public_scheme_or_embedded_credentials(self):
        for url in ('file:///secret', 'https://user:token@example.test/clip', 'http://127.0.0.1/a'):
            with self.subTest(url=url):
                code, _ = self.cli('acquire', '--public-url', url, '--out', 'clip', '--dry-run')
                self.assertEqual(code, 2)

    def test_verify_host_model_binding_accepts_only_the_measured_locked_model(self):
        meta = pipeline.verify_host_model_binding(self.model, UUID, LICENSE, self.speakers, self.lock)
        self.assertEqual(meta, {'uuid': UUID, 'sha256': self.sha, 'license': LICENSE})

    def test_verify_host_model_binding_rejects_model_tamper_uuid_mismatch_and_nc(self):
        for name, uuid, license_id, speakers in [
            ('UUID mismatch', UUID, LICENSE, [{'speaker_uuid': 'another-uuid'}]),
            ('ACML-NC', UUID, 'ACML-NC-1.0', self.speakers),
            ('tampered bytes', UUID, LICENSE, self.speakers),
        ]:
            with self.subTest(case=name):
                if name == 'tampered bytes':
                    self.model.write_bytes(b'tampered model')
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
                    pipeline.verify_host_model_binding(self.model, uuid, license_id, speakers, self.lock)
                self.assertEqual(result.exception.code, 4)

    def inspect(self, *, worker_network='container:tts-id', model_source=None):
        def info(id, mode):
            return {'Id': id, 'Name': '/' + id, 'Config': {'User': '1000:1000'},
                    'HostConfig': {'NetworkMode': mode, 'CapDrop': ['ALL'], 'Privileged': False}}
        tts = info('tts-id', 'none')
        tts['Mounts'] = [{'Type': 'bind', 'Source': model_source or str(self.model),
                          'Destination': '/models/speaker.aivmx', 'RW': False}]
        return [tts, info('worker-id', worker_network)]

    def fake_docker(self, inspections, binding=None, container_sha=None):
        if binding is None:
            binding = {'uuid': UUID, 'license': LICENSE, 'style_id': 42, 'speaker_uuid': 'voice-uuid'}

        def run(cmd, **kwargs):
            self.assertEqual(cmd[0], 'docker')
            if cmd[1] == 'inspect':
                return subprocess.CompletedProcess(cmd, 0, json.dumps(inspections), '')
            if cmd[1] == 'start':
                return subprocess.CompletedProcess(cmd, 0, '', '')
            if 'sha256sum' in cmd:
                return subprocess.CompletedProcess(cmd, 0, (container_sha or self.sha) + '  /models/speaker.aivmx\n', '')
            if cmd[1:3] == ['exec', '-i']:
                self.assertIn('--isolated', cmd)
                self.assertIn('--model-meta', cmd)
                self.assertEqual(kwargs['input'], self.lock.read_bytes())
                return subprocess.CompletedProcess(cmd, 0)
            self.assertIn('worker-id', cmd)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(binding), '')
        return run

    def test_docker_hardening_failure_exits_3_before_start(self):
        with mock.patch.object(pipeline.subprocess, 'run', side_effect=self.fake_docker(self.inspect(worker_network='bridge'))) as run:
            code, out = self.cli(*self.args)
        self.assertEqual(code, 3, out)
        self.assertIn('NetworkMode', out)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ['inspect'])

    def test_produce_checks_bind_mount_and_live_style_before_worker_build(self):
        cases = [
            (self.inspect(), None, None, 0),
            (self.inspect(model_source=str(self.model.with_name('another.aivmx'))), None, None, 4),
            (self.inspect(), {'uuid': UUID, 'license': LICENSE, 'style_id': 7}, None, 4),
            (self.inspect(), {'uuid': UUID, 'license': 'ACML-NC-1.0', 'style_id': 42}, None, 4),
            (self.inspect(), {'uuid': 'not-the-model', 'license': LICENSE, 'style_id': 42}, None, 4),
            (self.inspect(), None, '0' * 64, 4),
        ]
        for inspections, binding, sha, wanted in cases:
            with self.subTest(binding=binding, sha=sha, mount=inspections[0]['Mounts']):
                with mock.patch.object(pipeline.subprocess, 'run', side_effect=self.fake_docker(inspections, binding, sha)) as run:
                    code, out = self.cli(*self.args)
                self.assertEqual(code, wanted, out)
                calls = [call.args[0] for call in run.call_args_list]
                self.assertEqual(any(cmd[1:3] == ['exec', '-i'] for cmd in calls), wanted == 0)

    def test_sandbox_create_dry_run_and_hardened_flow(self):
        work = self.model.parent / 'work'
        work.mkdir()
        base = [
            'sandbox', 'create',
            '--tts-image', 'local-tts:latest',
            '--worker-image', 'local-worker:latest',
            '--host-workdir', str(work),
            '--model-file', str(self.model),
            '--model-uuid', UUID,
            '--model-license', LICENSE,
            '--model-license-lock', str(self.lock),
        ]
        # dry-run never executes docker
        with mock.patch.object(pipeline.subprocess, 'run') as run:
            code, out = self.cli(*base, '--dry-run')
        self.assertEqual(code, 0, out)
        self.assertIn('--network none', out)
        self.assertIn('--cap-drop ALL', out)
        self.assertIn('no-new-privileges:true', out)
        run.assert_not_called()

        # unapproved license exits 4 before touching docker
        with mock.patch.object(pipeline.subprocess, 'run') as run:
            code, _ = self.cli(*base[:-4], '--model-license', 'ACML-NC-1.0', '--model-license-lock', str(self.lock))
        self.assertEqual(code, 4)
        run.assert_not_called()

        # missing workdir exits 2
        with mock.patch.object(pipeline.subprocess, 'run') as run:
            code, _ = self.cli('sandbox', 'create', '--tts-image', 'a', '--worker-image', 'b',
                               '--host-workdir', str(work / 'missing'), '--model-file', str(self.model),
                               '--model-uuid', UUID, '--model-license', LICENSE, '--model-license-lock', str(self.lock))
        self.assertEqual(code, 2)
        run.assert_not_called()

        # normal create invokes docker create x2 then inspect
        def ok_docker(cmd, **kwargs):
            if cmd[1] == 'inspect':
                return subprocess.CompletedProcess(cmd, 0, json.dumps(self.inspect()), '')
            return subprocess.CompletedProcess(cmd, 0, 'cid\n', '')

        with mock.patch.object(pipeline.subprocess, 'run', side_effect=ok_docker) as run:
            code, out = self.cli(*base, '--tts-entrypoint', '/opt/run', '--gpu')
        self.assertEqual(code, 0, out)
        subcmds = [c.args[0][1] for c in run.call_args_list]
        self.assertEqual(subcmds, ['create', 'create', 'inspect'])
        self.assertIn('--gpus', run.call_args_list[0].args[0])
        self.assertNotIn('--gpus', run.call_args_list[1].args[0])

        # preset supplies image/entrypoint/gpu without putting container paths on the shell command line
        preset_cmd = [
            'sandbox', 'create', '--tts-preset', 'voicevox-cpu',
            '--worker-image', 'local-worker:latest', '--host-workdir', str(work),
            '--model-file', str(self.model), '--model-uuid', UUID,
            '--model-license', LICENSE, '--model-license-lock', str(self.lock), '--dry-run',
        ]
        with mock.patch.object(pipeline.subprocess, 'run') as run:
            code, out = self.cli(*preset_cmd)
        self.assertEqual(code, 0, out)
        self.assertIn('--entrypoint /opt/voicevox_engine/run', out)
        self.assertIn('voicevox/voicevox_engine:cpu-latest', out)
        self.assertNotIn('--gpus', out)
        run.assert_not_called()

        with mock.patch.object(pipeline.subprocess, 'run') as run:
            code, out = self.cli(*preset_cmd[:3], 'aivisspeech-gpu', *preset_cmd[4:])
        self.assertEqual(code, 0, out)
        self.assertIn('--gpus all', out)
        self.assertNotIn('--entrypoint', out)
        run.assert_not_called()

        # omitting both --tts-image and --tts-preset exits 2
        with mock.patch.object(pipeline.subprocess, 'run') as run:
            code, _ = self.cli('sandbox', 'create', '--worker-image', 'w', '--host-workdir', str(work),
                               '--model-file', str(self.model), '--model-uuid', UUID,
                               '--model-license', LICENSE, '--model-license-lock', str(self.lock))
        self.assertEqual(code, 2)
        run.assert_not_called()

        # hardening failure after create rolls back ONLY created containers (worker then tts) and exits 3
        def bad_inspect(cmd, **kwargs):
            if cmd[1] == 'inspect':
                return subprocess.CompletedProcess(cmd, 0, json.dumps(self.inspect(worker_network='bridge')), '')
            return subprocess.CompletedProcess(cmd, 0, '', '')

        with mock.patch.object(pipeline.subprocess, 'run', side_effect=bad_inspect) as run:
            code, out = self.cli(*base)
        self.assertEqual(code, 3, out)
        self.assertEqual([c.args[0][1] for c in run.call_args_list], ['create', 'create', 'inspect', 'rm', 'rm'])

        # first create fails (e.g., pre-existing container name): must NOT delete pre-existing container
        with mock.patch.object(pipeline.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', 'Conflict')) as run:
            code, _ = self.cli(*base)
        self.assertEqual(code, 3)
        self.assertEqual([c.args[0][1] for c in run.call_args_list], ['create'])

        # second create fails: rolls back ONLY tts (not pre-existing worker); rollback timeout still returns exit 3
        def fail_second(cmd, **kwargs):
            if cmd[1] == 'create' and '--name' in cmd and cmd[cmd.index('--name') + 1] == 'worker':
                return subprocess.CompletedProcess(cmd, 1, '', 'Conflict')
            if cmd[1] == 'rm':
                raise subprocess.TimeoutExpired(cmd, 30)
            return subprocess.CompletedProcess(cmd, 0, 'cid', '')

        with mock.patch.object(pipeline.subprocess, 'run', side_effect=fail_second) as run:
            code, _ = self.cli(*base)
        self.assertEqual(code, 3)
        rm_calls = [c.args[0] for c in run.call_args_list if c.args[0][1] == 'rm']
        self.assertEqual(rm_calls, [['docker', 'rm', '-f', '--', 'tts']])

    def test_sandbox_create_rejects_injection_and_root_and_bad_paths(self):
        work = self.model.parent / 'work'
        work.mkdir()
        comma_dir = self.model.parent / 'a,readonly=false'
        comma_dir.mkdir()
        base = [
            'sandbox', 'create',
            '--tts-image', 'local-tts:latest',
            '--worker-image', 'local-worker:latest',
            '--host-workdir', str(work),
            '--model-file', str(self.model),
            '--model-uuid', UUID,
            '--model-license', LICENSE,
            '--model-license-lock', str(self.lock),
        ]
        for extra in (
            ['--tts-image=--env=BAD=1'],
            ['--worker-image=-v=/:/host'],
            ['--tts=-bad'],
            ['--host-workdir', str(comma_dir)],
            ['--model-dest', 'relative/path'],
            ['--model-dest', '/models/a,readonly=false'],
            ['--tts-entrypoint=--bad'],
        ):
            with self.subTest(extra=extra), mock.patch.object(pipeline.subprocess, 'run') as run:
                code, _ = self.cli(*base, *extra)
                self.assertEqual(code, 2)
                run.assert_not_called()

        with mock.patch.object(pipeline.os, 'getuid', return_value=0), \
             mock.patch.object(pipeline.subprocess, 'run') as run:
            code, _ = self.cli(*base)
        self.assertEqual(code, 3)
        run.assert_not_called()

    def test_sandbox_stop_and_status(self):
        with mock.patch.object(pipeline.subprocess, 'run') as run:
            code, out = self.cli('sandbox', 'stop', '--dry-run')
        self.assertEqual(code, 0, out)
        run.assert_not_called()

        with mock.patch.object(pipeline.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            code, _ = self.cli('sandbox', 'stop', '--tts', 't1', '--worker', 'w1')
        self.assertEqual(code, 0)
        self.assertEqual([c.args[0] for c in run.call_args_list], [
            ['docker', 'rm', '-f', '--', 'w1'],
            ['docker', 'rm', '-f', '--', 't1'],
        ])

        # one missing + one real error must NOT be hidden
        def mixed_rm(cmd, **kwargs):
            if cmd[-1] == 'w1':
                return subprocess.CompletedProcess(cmd, 1, '', 'Error: No such container: w1')
            return subprocess.CompletedProcess(cmd, 1, '', 'permission denied')

        with mock.patch.object(pipeline.subprocess, 'run', side_effect=mixed_rm):
            code, out = self.cli('sandbox', 'stop', '--tts', 't1', '--worker', 'w1')
        self.assertEqual(code, 1, out)

        with mock.patch.object(pipeline.shutil, 'which', return_value='/usr/bin/docker'), \
             mock.patch.dict(pipeline.os.environ, {'PIB_SANDBOX': '1'}), \
             mock.patch.object(pipeline.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', 'denied')):
            code, out = self.cli('sandbox', 'status')
        self.assertEqual(code, 2)
        self.assertIn('PIB_SANDBOX', out)
        self.assertIn('bwrap', out)

        # timeout on docker info returns clean exit 2 (no traceback)
        with mock.patch.object(pipeline.shutil, 'which', return_value='/usr/bin/docker'), \
             mock.patch.object(pipeline.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['docker'], 15)):
            code, _ = self.cli('sandbox', 'status')
        self.assertEqual(code, 2)

        # healthy status returns exit 0
        def healthy(cmd, **kwargs):
            if cmd[1] == 'info':
                return subprocess.CompletedProcess(cmd, 0, '29.10.1\n', '')
            return subprocess.CompletedProcess(cmd, 0, json.dumps(self.inspect()), '')

        with mock.patch.object(pipeline.shutil, 'which', return_value='/usr/bin/docker'), \
             mock.patch.object(pipeline.subprocess, 'run', side_effect=healthy):
            code, out = self.cli('sandbox', 'status')
        self.assertEqual(code, 0, out)
        self.assertIn('OK', out)
