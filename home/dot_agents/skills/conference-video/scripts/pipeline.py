#!/usr/bin/env python3
"""制作の setup / 公開素材 acquire / 物理隔離 produce を分離する。"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

import isolation_guard as guard

ROOT = Path(__file__).resolve().parents[3]
SKILL_DIR = Path(__file__).resolve().parents[1]

# Probe from the actual worker netns, not a published host port or a supplied API fixture.
_PROBE_SPEAKER = '''
import json, sys
sys.path.insert(0, sys.argv[1])
from isolation_guard import enforce_isolation
from voicevox_engine import Engine

enforce_isolation()
engine = Engine(sys.argv[2], timeout=10, connect_timeout=2)
try:
    engine.wait_ready(20)
    print(json.dumps(engine.speaker_license_info(int(sys.argv[3]))))
except (RuntimeError, ValueError, OSError) as exc:
    print(f"TTS ENGINE: {exc}", file=sys.stderr)
    sys.exit(2)
'''

# Pass the same lock bytes the host validated. The worker does not need the host lock's path.
_RUN_BUILD = '''
from pathlib import Path
import subprocess, sys, tempfile

with tempfile.TemporaryDirectory(prefix="conference-video-license-") as temp:
    lock = Path(temp) / "model-licenses.lock.json"
    lock.write_bytes(sys.stdin.buffer.read())
    sys.exit(subprocess.call([sys.executable, *sys.argv[1:], "--model-license-lock", str(lock)]))
'''


class PhaseError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _sha256(path: Path) -> str:
    with path.open('rb') as model:
        return hashlib.file_digest(model, 'sha256').hexdigest()


def _locked_model(model_file: Path, expected_uuid: str, expected_license: str, lock_path: Path) -> dict:
    try:
        meta = {'uuid': expected_uuid, 'sha256': _sha256(model_file), 'license': expected_license}
    except OSError as e:
        raise PhaseError(4, f'実モデルを読めない: {e}') from e
    if reasons := guard.check_model_license(meta, lock_path):
        raise PhaseError(4, '\n'.join(reasons))
    return meta


def verify_host_model_binding(model_file: Path, expected_uuid: str, expected_license: str,
                              api_speakers: list[dict], lock_path: Path) -> dict:
    """実測ハッシュと API モデル/話者をロックで検査。違反は SystemExit(4)。"""
    def matches(speaker):
        if not isinstance(speaker, dict):
            return False
        styles = speaker.get('styles', [])
        ids = [speaker.get(key) for key in ('uuid', 'model_uuid', 'speaker_uuid', 'style_id')]
        if isinstance(styles, list):
            ids.extend(style.get(key) for style in styles if isinstance(style, dict) for key in ('id', 'uuid', 'model_uuid'))
        return expected_uuid in ids and ('license' not in speaker or speaker['license'] == expected_license)

    try:
        meta = _locked_model(model_file, expected_uuid, expected_license, lock_path)
        if not isinstance(api_speakers, list) or not any(matches(speaker) for speaker in api_speakers):
            raise PhaseError(4, f'API 話者とモデル UUID / ライセンスが一致しない: {expected_uuid}')
        return meta
    except PhaseError as e:
        print(f'モデルライセンス違反: {e}', file=sys.stderr)
        raise SystemExit(guard.EXIT_LICENSE_VIOLATION) from e


def _public_url(url: str, resolve_dns=False) -> None:
    parts = urlsplit(url)
    host = parts.hostname
    if (parts.scheme not in ('http', 'https') or not host or parts.username is not None or parts.password is not None
            or host.casefold().rstrip('.') == 'localhost' or host.casefold().rstrip('.').endswith(('.localhost', '.local'))):
        raise ValueError('認証なしの公開 HTTP(S) URL が必要')
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        addresses = (ipaddress.ip_address(addr[4][0]) for addr in socket.getaddrinfo(host, parts.port, type=socket.SOCK_STREAM)) if resolve_dns else ()
    else:
        addresses = (ip,)
    if any(not ip.is_global or ip.is_multicast for ip in addresses):
        raise ValueError('公開インターネット以外の取得先は禁止')


class _PublicRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _public_url(newurl, resolve_dns=True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def acquire_public_asset(url: str, out: Path) -> None:
    """公開素材だけを GET する。既存の素材は上書きしない。"""
    _public_url(url, resolve_dns=True)
    if out.exists():
        raise FileExistsError(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    opener = build_opener(ProxyHandler({}), _PublicRedirect())
    with tempfile.TemporaryDirectory(prefix='.acquire-', dir=out.parent) as temp:
        staged = Path(temp) / 'asset'
        with opener.open(url, timeout=30) as source, staged.open('wb') as dest:
            shutil.copyfileobj(source, dest)
        os.link(staged, out)


def _docker(args: list[str], failure: int) -> str:
    try:
        result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=45)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PhaseError(failure, f'docker {args[0]}: {e}') from e
    if result.returncode:
        code = result.returncode if result.returncode in (3, 4) and args[0] == 'exec' and failure == 2 else failure
        raise PhaseError(code, result.stderr.strip() or f'docker {args[0]} exit {result.returncode}')
    return result.stdout


def _inspect(tts: str, worker: str) -> tuple[dict, dict]:
    try:
        tts_info, worker_info = json.loads(_docker(['inspect', '--type', 'container', '--', tts, worker], 3))
    except (ValueError, TypeError, RecursionError) as e:
        raise PhaseError(3, f'docker inspect が読めない: {e}') from e
    if reasons := guard.check_docker_inspect_hardening(tts_info, worker_info):
        raise PhaseError(3, '\n'.join(reasons))
    for info in (tts_info, worker_info):
        if not isinstance(info.get('Id'), str) or not info['Id'] or info['Id'].startswith('-'):
            raise PhaseError(3, 'docker inspect のコンテナ ID が不正')
    return tts_info, worker_info


def _model_mount(tts: dict, model_file: Path) -> str:
    mounts = tts.get('Mounts')
    if isinstance(mounts, list):
        for mount in mounts:
            if (isinstance(mount, dict) and mount.get('Type') == 'bind' and mount.get('RW') is False
                    and isinstance(mount.get('Source'), str) and Path(mount['Source']).resolve() == model_file.resolve()
                    and isinstance(mount.get('Destination'), str) and PurePosixPath(mount['Destination']).is_absolute()):
                return mount['Destination']
    raise PhaseError(4, '実モデルファイルを tts に読み取り専用で bind mount する必要がある')


def produce(args) -> int:
    tts, worker = _inspect(args.tts, args.worker)
    model_dest = _model_mount(tts, args.model_file)
    with tempfile.TemporaryDirectory(prefix='conference-video-license-') as tmp:
        lock = Path(tmp) / 'model-licenses.lock.json'
        try:
            lock_bytes = args.model_license_lock.read_bytes()
            lock.write_bytes(lock_bytes)
        except OSError as e:
            raise PhaseError(4, f'モデルロックが読めない: {e}') from e
        _locked_model(args.model_file, args.model_uuid, args.model_license, lock)
        _docker(['start', tts['Id']], 3)
        _docker(['start', worker['Id']], 3)
        scripts = PurePosixPath(args.skill_dir) / 'scripts'
        engine_url = f'http://127.0.0.1:{args.tts_port}'
        env = ['-e', 'NO_PROXY=*', '-e', 'no_proxy=*']
        probe = _docker(['exec', *env, worker['Id'], 'python3', '-c', _PROBE_SPEAKER,
                         str(scripts), engine_url, str(args.speaker)], 2)
        try:
            binding = json.loads(probe)
        except (ValueError, RecursionError) as e:
            raise PhaseError(4, f'API のモデル束縛が読めない: {e}') from e
        if (not isinstance(binding, dict) or binding.get('style_id') != args.speaker
                or binding.get('uuid') != args.model_uuid or binding.get('license') != args.model_license):
            raise PhaseError(4, '選択した API スタイルとモデル UUID / ライセンスが一致しない')
        meta = verify_host_model_binding(args.model_file, args.model_uuid, args.model_license, [binding], lock)
        mounted_sha = _docker(['exec', tts['Id'], 'sha256sum', '--', model_dest], 4).split()
        if not mounted_sha or mounted_sha[0] != meta['sha256']:
            raise PhaseError(4, 'コンテナの実モデル SHA-256 がホストと一致しない')
        command = ['docker', 'exec', '-i', *env, worker['Id'], 'python3', '-c', _RUN_BUILD, str(scripts / 'build.py'),
                   '--workdir', args.workdir, '--isolated', '--model-meta', json.dumps(meta),
                   '--engine-url', engine_url, '--speaker', str(args.speaker), '--theme', args.theme]
        for flag in ('sfx', 'allow_dark_theme', 'no_browser_gpu', 'full'):
            if getattr(args, flag):
                command.append('--' + flag.replace('_', '-'))
        code = subprocess.run(command, input=lock_bytes).returncode
        return code if code in range(5) else 1


_CONTAINER_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
_IMAGE_REF_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/:@-]*$')
TTS_PRESETS: dict[str, dict[str, object]] = {
    'voicevox-cpu': {'image': 'voicevox/voicevox_engine:cpu-latest', 'entrypoint': '/opt/voicevox_engine/run', 'gpu': False},
    'voicevox-gpu': {'image': 'voicevox/voicevox_engine:nvidia-latest', 'entrypoint': '/opt/voicevox_engine/run', 'gpu': True},
    'aivisspeech-cpu': {'image': 'ghcr.io/aivis-project/aivisspeech-engine:cpu-latest', 'entrypoint': None, 'gpu': False},
    'aivisspeech-gpu': {'image': 'ghcr.io/aivis-project/aivisspeech-engine:nvidia-latest', 'entrypoint': None, 'gpu': True},
}


def _validate_container_name(name: str, flag: str) -> str:
    if not isinstance(name, str) or not _CONTAINER_NAME_RE.fullmatch(name):
        raise PhaseError(2, f'{flag} のコンテナ名が不正: {name!r}')
    return name


def _validate_image_ref(image: str, flag: str) -> str:
    if not isinstance(image, str) or not _IMAGE_REF_RE.fullmatch(image):
        raise PhaseError(2, f'{flag} のイメージ名が不正: {image!r}')
    return image


def _validate_mount_path(path_str: str, label: str) -> str:
    if not path_str or any(ch in path_str for ch in (',', '\n', '\r', '\x00')):
        raise PhaseError(2, f'{label} にカンマや制御文字を含められない: {path_str!r}')
    return path_str


def _safe_docker_rm(names: list[str], *, ignore_missing: bool = False) -> None:
    for name in names:
        try:
            result = subprocess.run(['docker', 'rm', '-f', '--', name], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise PhaseError(1, f'docker rm {name}: {e}') from e
        if result.returncode != 0:
            if ignore_missing and 'No such container' in result.stderr:
                continue
            raise PhaseError(1, result.stderr.strip() or f'docker rm {name} exit {result.returncode}')


def _container_user() -> str:
    if hasattr(os, 'getuid') and hasattr(os, 'getgid'):
        uid, gid = os.getuid(), os.getgid()
        if uid == 0:
            raise PhaseError(3, 'root UID では隔離サンドボックスを起動できない')
        return f'{uid}:{gid}'
    raise PhaseError(3, '非 root の UID:GID を取得できない')


def _ensure_writable_dir(path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_dir():
        raise PhaseError(2, f'作業ディレクトリが存在しない: {path}')
    if not os.access(resolved, os.W_OK | os.X_OK):
        raise PhaseError(2, f'作業ディレクトリに現ユーザーの書き込み権限が無い: {path}')
    return resolved


def _sandbox_create_commands(args, user: str, host_workdir: Path) -> tuple[list[str], list[str]]:
    preset = TTS_PRESETS.get(args.tts_preset) if getattr(args, 'tts_preset', None) else None
    raw_tts_image = args.tts_image or (preset['image'] if preset else None)
    if not raw_tts_image:
        raise PhaseError(2, '--tts-image または --tts-preset の指定が必要')
    raw_entrypoint = args.tts_entrypoint if args.tts_entrypoint is not None else (preset['entrypoint'] if preset else None)
    use_gpu = bool(args.gpu or (preset and preset['gpu']))

    tts_name = _validate_container_name(args.tts, '--tts')
    worker_name = _validate_container_name(args.worker, '--worker')
    tts_image = _validate_image_ref(str(raw_tts_image), '--tts-image')
    worker_image = _validate_image_ref(args.worker_image, '--worker-image')
    model_src = _validate_mount_path(str(args.model_file.resolve()), '--model-file')
    model_dest = args.model_dest or f'/models/{args.model_file.resolve().name}'
    if not PurePosixPath(model_dest).is_absolute():
        raise PhaseError(2, '--model-dest はコンテナ内絶対パスが必要')
    _validate_mount_path(model_dest, '--model-dest')
    skill_src = _validate_mount_path(str(SKILL_DIR.resolve()), 'skill dir')
    work_src = _validate_mount_path(str(host_workdir), '--host-workdir')

    tts_cmd = [
        'create', '--name', tts_name,
        '--network', 'none',
        '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges:true',
        '--user', user,
        '--mount', f'type=bind,source={model_src},destination={model_dest},readonly',
    ]
    if use_gpu:
        tts_cmd.extend(['--gpus', 'all'])
    if raw_entrypoint is not None:
        ep = str(raw_entrypoint)
        if not ep or ep.startswith('-') or any(c in ep for c in '\n\r\x00'):
            raise PhaseError(2, f'--tts-entrypoint が不正: {ep!r}')
        tts_cmd.extend(['--entrypoint', ep])
    tts_cmd.append(tts_image)
    if args.tts_args:
        try:
            extra = json.loads(args.tts_args)
        except (ValueError, RecursionError) as e:
            raise PhaseError(2, f'--tts-args の JSON が不正: {e}') from e
        if not isinstance(extra, list) or not all(isinstance(x, str) for x in extra):
            raise PhaseError(2, '--tts-args は文字列配列 JSON が必要')
        tts_cmd.extend(extra)
    else:
        tts_cmd.extend(['--host', '127.0.0.1', '--port', str(args.tts_port)])

    worker_cmd = [
        'create', '--name', worker_name,
        '--network', f'container:{tts_name}',
        '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges:true',
        '--user', user,
        '--mount', f'type=bind,source={skill_src},destination=/skill,readonly',
        '--mount', f'type=bind,source={work_src},destination=/work',
        worker_image, 'sleep', 'infinity',
    ]
    return tts_cmd, worker_cmd


def sandbox_status(args) -> int:
    _validate_container_name(args.tts, '--tts')
    _validate_container_name(args.worker, '--worker')
    pib = os.environ.get('PIB_SANDBOX')
    print(f'PIB_SANDBOX: {pib or "(未設定)"}')
    if shutil.which('docker') is None:
        print('docker: 未検出')
        return 2
    try:
        probe = subprocess.run(['docker', 'info', '--format', '{{.ServerVersion}}'], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f'docker: 接続不可 ({e})')
        return 2
    if probe.returncode != 0:
        hint = '（PIB_SANDBOX 有効中は bwrap により Docker ソケットが意図的に隠蔽されます）' if pib and pib.lower() not in ('0', 'off') else ''
        print(f'docker: 接続不可 {hint}'.strip())
        return 2
    print(f'docker: 利用可能 (server {probe.stdout.strip()})')
    try:
        _inspect(args.tts, args.worker)
        print(f'sandbox: OK ({args.tts} / {args.worker} は硬化検査に合格)')
        return 0
    except PhaseError as e:
        print(f'sandbox: 未準備または違反 ({e})')
        return e.code


def sandbox_create(args) -> int:
    host_workdir = _ensure_writable_dir(args.host_workdir)
    _locked_model(args.model_file, args.model_uuid, args.model_license, args.model_license_lock)
    user = _container_user()
    tts_cmd, worker_cmd = _sandbox_create_commands(args, user, host_workdir)
    if args.dry_run:
        print('sandbox create (dry-run):')
        print('  docker ' + ' '.join(tts_cmd))
        print('  docker ' + ' '.join(worker_cmd))
        return 0
    if args.replace:
        _safe_docker_rm([args.worker, args.tts], ignore_missing=True)
    created: list[str] = []
    try:
        _docker(tts_cmd, 3)
        created.append(args.tts)
        _docker(worker_cmd, 3)
        created.append(args.worker)
        _inspect(args.tts, args.worker)
    except PhaseError:
        for name in reversed(created):
            try:
                subprocess.run(['docker', 'rm', '-f', '--', name], capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                pass
        raise
    print(f'sandbox create: OK ({args.tts} / {args.worker}, user={user})')
    return 0


def sandbox_stop(args) -> int:
    _validate_container_name(args.tts, '--tts')
    _validate_container_name(args.worker, '--worker')
    if args.dry_run:
        print(f'sandbox stop (dry-run): docker rm -f -- {args.worker}; docker rm -f -- {args.tts}')
        return 0
    _safe_docker_rm([args.worker, args.tts], ignore_missing=True)
    print(f'sandbox stop: OK ({args.tts} / {args.worker})')
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    phases = ap.add_subparsers(dest='phase', required=True)
    setup = phases.add_parser('setup', help='ロックされた Node 依存と Headless Shell を準備')
    acquire = phases.add_parser('acquire', help='利用条件を確認した公開素材を 1 件だけ取得')
    acquire.add_argument('--public-url', required=True)
    acquire.add_argument('--out', type=Path, required=True)
    prod = phases.add_parser('produce', help='事前作成済み tts / worker で隔離制作')
    prod.add_argument('--tts', default='tts')
    prod.add_argument('--worker', default='worker')
    prod.add_argument('--model-file', type=Path, required=True, help='tts に読み取り専用マウントしたホスト実モデル')
    prod.add_argument('--model-uuid', required=True)
    prod.add_argument('--model-license', required=True)
    prod.add_argument('--model-license-lock', type=Path, default=guard.MODEL_LICENSE_LOCK)
    prod.add_argument('--speaker', type=int, required=True, help='選択する API スタイル ID')
    prod.add_argument('--tts-port', type=int, default=50021)
    prod.add_argument('--skill-dir', default='/skill', help='worker から見たスキルディレクトリ')
    prod.add_argument('--workdir', default='/work', help='worker から見た作業フォルダ')
    prod.add_argument('--theme', default='editorial-paper')
    for flag in ('sfx', 'allow-dark-theme', 'no-browser-gpu', 'full'):
        prod.add_argument('--' + flag, action='store_true')

    sb = phases.add_parser('sandbox', help='隔離 tts / worker コンテナの作成・状態確認・停止')
    sb_sub = sb.add_subparsers(dest='sandbox_action', required=True)
    sb_create = sb_sub.add_parser('create', help='硬化設定済み tts / worker コンテナを作成・検査する')
    sb_create.add_argument('--tts', default='tts')
    sb_create.add_argument('--worker', default='worker')
    sb_create.add_argument('--tts-preset', choices=tuple(TTS_PRESETS), help='既定の TTS ランナー設定（コンテナ内パスを CLI 引数に出さず指定）')
    sb_create.add_argument('--tts-image', help='ローカル取得済みの TTS ENGINE イメージ（--tts-preset 省略時は必須）')
    sb_create.add_argument('--worker-image', required=True, help='ローカル取得済みの worker イメージ')
    sb_create.add_argument('--host-workdir', type=Path, required=True, help='worker の /work に bind する作業フォルダ')
    sb_create.add_argument('--model-file', type=Path, required=True, help='承認済み実モデルファイル')
    sb_create.add_argument('--model-uuid', required=True)
    sb_create.add_argument('--model-license', required=True)
    sb_create.add_argument('--model-license-lock', type=Path, default=guard.MODEL_LICENSE_LOCK)
    sb_create.add_argument('--model-dest', help='tts コンテナ内のマウント先絶対パス（既定 /models/<ファイル名>）')
    sb_create.add_argument('--tts-port', type=int, default=50021)
    sb_create.add_argument('--tts-entrypoint', help='tts コンテナの明示エントリポイント（gosu 回避等）')
    sb_create.add_argument('--tts-args', help='tts コンテナへ渡す引数 JSON 配列（既定は --host 127.0.0.1 --port <port>）')
    sb_create.add_argument('--gpu', action='store_true', help='tts コンテナに GPU を割り当てる')
    sb_create.add_argument('--replace', action='store_true', help='同名の既存コンテナを消してから作り直す')
    sb_create.add_argument('--dry-run', action='store_true')

    sb_stop = sb_sub.add_parser('stop', help='隔離 tts / worker コンテナを停止・削除する')
    sb_stop.add_argument('--tts', default='tts')
    sb_stop.add_argument('--worker', default='worker')
    sb_stop.add_argument('--dry-run', action='store_true')

    sb_status = sb_sub.add_parser('status', help='Docker / PIB_SANDBOX / コンテナ硬化状態を確認する')
    sb_status.add_argument('--tts', default='tts')
    sb_status.add_argument('--worker', default='worker')

    for phase in (setup, acquire, prod):
        phase.add_argument('--dry-run', action='store_true')
    args = ap.parse_args(argv)
    try:
        if args.phase == 'setup':
            if args.dry_run:
                print('setup: mise run setup:conference-video')
                return 0
            return 0 if subprocess.run(['mise', 'run', 'setup:conference-video'], cwd=ROOT).returncode == 0 else 1
        if args.phase == 'acquire':
            _public_url(args.public_url)
            if args.dry_run:
                print(f'acquire: 公開素材 GET → {args.out}')
                return 0
            acquire_public_asset(args.public_url, args.out)
            return 0
        if args.phase == 'sandbox':
            if args.sandbox_action == 'create':
                if not (1 <= args.tts_port <= 65535):
                    raise ValueError('--tts-port は 1..65535 が必要')
                return sandbox_create(args)
            if args.sandbox_action == 'stop':
                return sandbox_stop(args)
            return sandbox_status(args)
        if not (1 <= args.tts_port <= 65535) or args.speaker < 0 or not all(
                PurePosixPath(path).is_absolute() for path in (args.skill_dir, args.workdir)):
            raise ValueError('ポート / スタイル ID / worker 内の絶対パスを確認する')
        if args.dry_run:
            print('produce: docker inspect → 実モデル・API 束縛検査 → worker build --isolated')
            return 0
        return produce(args)
    except SystemExit as error:
        return error.code
    except PhaseError as e:
        print(f'{args.phase}: {e}', file=sys.stderr)
        return e.code
    except (OSError, ValueError) as e:
        print(f'{args.phase}: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
