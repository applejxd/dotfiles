#!/usr/bin/env python3
"""テーマ音響をオフラインで合成する。キューは秒リストまたは timestamps.json。"""

from __future__ import annotations

import argparse
from array import array
from fractions import Fraction
import json
from math import exp, isfinite, sin, tanh, tau
from pathlib import Path
from random import Random
import sys
import wave

from wavutil import FPS_30, SAMPLE_RATE_48K


def _seconds_to_samples(seconds) -> int:
    if type(seconds) not in (int, float) or not isfinite(seconds) or seconds < 0:
        raise ValueError(f"秒は非負の有限数が必要: {seconds!r}")
    return round(seconds * SAMPLE_RATE_48K)


def _cue_samples(path: Path | None, length: int) -> list[int]:
    if path is None:
        return list(range(0, length, 2 * SAMPLE_RATE_48K))
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        samples = [_seconds_to_samples(t) for t in data]
    elif isinstance(data, dict) and isinstance(data.get("subtitles"), list):
        fps = data.get("fps", FPS_30)
        if type(fps) is not int or fps <= 0:
            raise ValueError("fps は正の整数が必要")
        samples = []
        for row in data["subtitles"]:
            if not isinstance(row, dict):
                raise ValueError("subtitles の各行はオブジェクトが必要")
            if "start_frame" not in row:
                samples.append(_seconds_to_samples(row.get("start_s")))
                continue
            frame = row["start_frame"]
            if type(frame) is not int or frame < 0:
                raise ValueError("start_frame は非負整数が必要")
            samples.append(round(Fraction(frame * SAMPLE_RATE_48K, fps)))
    else:
        raise ValueError("--cues は秒の配列か timestamps.json が必要")
    return sorted(s for s in samples if s < length)


def _cue_waveform(preset: str) -> array:
    rng = Random(37)
    hit = array("f")
    seconds = 0.30 if preset == "light" else 0.65
    previous_noise = 0.0
    for n in range(round(SAMPLE_RATE_48K * seconds)):
        t = n / SAMPLE_RATE_48K
        if preset == "light":
            # Dry marimba modes, then a short paper stroke and type click.
            marimba = 0.36 * sin(tau * 523.25 * t + 0.12) * exp(-26 * t)
            marimba += 0.10 * sin(tau * 2093 * t) * exp(-85 * t)
            paper = click = 0.0
            if 0.012 <= t < 0.10:
                p = (t - 0.012) / 0.088
                previous_noise = 0.64 * previous_noise + 0.36 * rng.uniform(-1, 1)
                paper = 0.22 * previous_noise * sin(tau * p / 2) ** 2
            if t >= 0.089:
                dt = t - 0.089
                click = 0.15 * sin(tau * 3100 * dt) * exp(-430 * dt)
            value = marimba + paper + click
        else:
            # Slight downward pitch sweep into the bass fundamental.
            phase = tau * (49 * t + 0.7 * (1 - exp(-27 * t)))
            value = 0.44 * (sin(phase + 0.10) + 0.16 * sin(2 * phase)) * exp(-9 * t)
        hit.append(value * min(1.0, (seconds - t) * 70))
    return hit


def synthesize_sound(preset: str, length: int, channels: int, cues: list[int], out: Path) -> None:
    hit = _cue_waveform(preset)
    start = end = 0  # Slice of cues whose tails overlap each sample.
    gains = (1.0,) if channels == 1 else (1.0, 0.84)
    with wave.open(str(out), "wb") as w:
        w.setparams((channels, 2, SAMPLE_RATE_48K, length, "NONE", "not compressed"))
        for base in range(0, length, 4096):
            block = array("h")
            for i in range(base, min(base + 4096, length)):
                while end < len(cues) and cues[end] <= i:
                    end += 1
                while start < end and i - cues[start] >= len(hit):
                    start += 1
                value = sum(hit[i - cues[j]] for j in range(start, end)) if start < end else 0.0
                if preset == "dark":
                    t = i / SAMPLE_RATE_48K
                    fade = min(1.0, 5 * t, 5 * (length - 1 - i) / SAMPLE_RATE_48K)
                    value += fade * (0.055 * sin(tau * 55 * t) + 0.035 * sin(tau * 82.4 * t + sin(tau * 0.3 * t)))
                block.extend(round(30000 * tanh(value * gain)) for gain in gains)
            if sys.byteorder == "big":
                block.byteswap()
            w.writeframesraw(block.tobytes())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=("light", "dark"), required=True)
    parser.add_argument("--duration", required=True, type=float, help="出力秒数")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cues", type=Path, help="timestamps.json またはキュー時刻（秒）の JSON 配列")
    parser.add_argument("--channels", type=int, choices=(1, 2), default=1)
    args = parser.parse_args(argv)
    try:
        length = _seconds_to_samples(args.duration)
        if not 0 < length <= (0xFFFFFFFF - 36) // (2 * args.channels):
            raise ValueError("長さが PCM WAV の範囲外")
        cues = _cue_samples(args.cues, length)
        synthesize_sound(args.preset, length, args.channels, cues, args.out)
    except (OSError, ValueError, OverflowError, RecursionError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
