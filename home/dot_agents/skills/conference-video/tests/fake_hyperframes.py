#!/usr/bin/env python3
"""build のレンダラ差し替え。引数を記録し、指定 CFR 範囲の小さな実 MP4 を作る。"""

import argparse
import json
from pathlib import Path
import subprocess
import sys


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ('dir', 'composition', 'out', 'theme', 'fps', 'quality', 'workers', 'browser-path'):
        p.add_argument(f'--{key}')
    p.add_argument('--start-frame', type=int, required=True)
    p.add_argument('--end-frame', type=int, required=True)
    for key in ('allow-dark-theme', 'no-browser-gpu', 'gpu'):
        p.add_argument(f'--{key}', action='store_true')
    args = p.parse_args()
    root = Path(args.dir)
    with (root / 'hyperframes-calls.jsonl').open('a', encoding='utf-8') as log:
        print(json.dumps({'html': args.composition, 'start': args.start_frame, 'end': args.end_frame}), file=log)
    if 'FAKE_RENDER_FAIL' in (root / args.composition).read_text(encoding='utf-8'):
        print('simulated render failure', file=sys.stderr)
        return 1
    frames = args.end_frame - args.start_frame
    return subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=0x203060:size=320x180:rate={args.fps}',
                           '-frames:v', str(frames), '-c:v', 'libx264', '-pix_fmt', 'yuv420p', args.out]).returncode


if __name__ == '__main__':
    sys.exit(main())
