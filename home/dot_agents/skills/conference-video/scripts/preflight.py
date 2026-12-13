#!/usr/bin/env python3
"""制作前の v3 環境確認。足りないものを一覧にする (0 = OK、1 = 不足)。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from isolation_guard import MODEL_LICENSE_LOCK, load_model_license_lock
from voicevox_engine import DEFAULT_URL, Engine, EngineUnavailable

SKILL = Path(__file__).resolve().parents[1]
RENDERER = SKILL / 'scripts/render_hyperframes.mjs'


def ffmpeg_filters() -> set[str]:
    try:
        result = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return set()
    return set(re.findall(r'^\s*[T.S.C]{3}\s+(\w+)\s+', result.stdout, re.M))


def check_ffmpeg() -> tuple[bool, str]:
    missing = [exe for exe in ('ffmpeg', 'ffprobe') if not shutil.which(exe)]
    if missing:
        return False, f"{', '.join(missing)} が無い (apt install ffmpeg)"
    required = {'loudnorm', 'sidechaincompress', 'aresample'}
    if missing_filters := required - ffmpeg_filters():
        return False, f"ffmpeg に必須フィルタが無い: {', '.join(sorted(missing_filters))}"
    return True, 'ffmpeg / ffprobe (loudnorm / sidechaincompress / aresample)'


def check_node() -> tuple[bool, str]:
    try:
        result = subprocess.run(['node', '--version'], capture_output=True, text=True, check=True)
        version = re.fullmatch(r'v(\d+)\.\d+\.\d+', result.stdout.strip())
        if version and int(version[1]) >= 24:
            return True, f'Node {version[0]}'
    except (OSError, subprocess.CalledProcessError):
        pass
    return False, 'Node 24 以上が必要 (mise install)'


def check_hyperframes() -> tuple[bool, str]:
    try:
        for name in ('package.json', 'package-lock.json'):
            if 'gsap' in (SKILL / name).read_text(encoding='utf-8').lower():
                return False, f'{name}: GSAP は禁止'
        data = json.loads((SKILL / 'node_modules/hyperframes/package.json').read_text(encoding='utf-8'))
        version = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:\+.+)?', data['version'])
        if (version and tuple(map(int, version.groups())) >= (0, 10, 40)
                and shutil.which(str(SKILL / 'node_modules/.bin/hyperframes'))):
            return True, f"hyperframes {data['version']} (local)"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return False, 'ローカル hyperframes >=0.10.40 が必要 (mise run setup:conference-video)'


def check_browser(path: str | None = None) -> tuple[bool, str]:
    cmd = ['node', str(RENDERER), '--check-browser']
    if path is not None:
        cmd += ['--browser-path', path]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as e:
        return False, f'chrome-headless-shell を検査できない: {e}'
    if result.returncode:
        return False, result.stderr.strip() or 'chrome-headless-shell を解決できない'
    return True, result.stdout.strip()


def check_font(name: str) -> tuple[bool, str]:
    try:
        result = subprocess.run(['fc-list', f':family={name}:lang=ja'], capture_output=True, text=True, check=True)
        if result.stdout.strip():
            return True, f'日本語フォント {name}'
    except (OSError, subprocess.CalledProcessError):
        pass
    return False, f'日本語フォント {name} を確認できない (apt install fontconfig fonts-noto-cjk)'


def check_engine(url: str) -> tuple[bool, str]:
    try:
        version = Engine(url, connect_timeout=2).version()
        if isinstance(version, str) and version:
            return True, f'TTS ENGINE {version} ({url})'
    except (EngineUnavailable, RuntimeError, ValueError) as e:
        return False, f'TTS ENGINE に接続できない ({url}): {e}'
    return False, f'TTS ENGINE /version が不正 ({url})'


def check_license_lock(path: Path) -> tuple[bool, str]:
    try:
        _, _, models = load_model_license_lock(path)
        return True, f'{path.name} (承認済みモデル {len(models)} 件)'
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as e:
        return False, f'{path.name}: {e}'


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine-url', default=DEFAULT_URL)
    parser.add_argument('--skip-tts', action='store_true')
    parser.add_argument('--browser-path')
    parser.add_argument('--font', default='Noto Sans CJK JP')
    parser.add_argument('--model-license-lock', type=Path, default=MODEL_LICENSE_LOCK)
    args = parser.parse_args(argv)
    results = [check_node(), check_hyperframes(), check_browser(args.browser_path), check_ffmpeg(),
               check_font(args.font), check_license_lock(args.model_license_lock)]
    if args.skip_tts:
        print('SKIP  TTS ENGINE (--skip-tts)')
    else:
        results.append(check_engine(args.engine_url))
    for ok, message in results:
        print(f'{"OK" if ok else "NG"}  {message}')
    print(f'optional  ass (libass): {"available" if "ass" in ffmpeg_filters() else "unavailable"}')
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == '__main__':
    sys.exit(main())
