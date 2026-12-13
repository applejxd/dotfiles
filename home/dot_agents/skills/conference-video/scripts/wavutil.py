"""wav の読み書きの小さな道具(標準ライブラリのみ)。"""

from __future__ import annotations

import io
import sys
import wave
from array import array
from fractions import Fraction
from pathlib import Path

SAMPLE_RATE_48K = 48000
FPS_30 = 30
SAMPLES_PER_FRAME_30 = SAMPLE_RATE_48K // FPS_30


def ensure_pcm48k_mono(raw_wav: bytes) -> bytes:
    """PCM WAV を 48 kHz・モノラル・16 bit に統一する(線形補間)。"""
    with wave.open(io.BytesIO(raw_wav)) as w:
        channels, width, rate, count = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        frames = w.readframes(count + 1)
    if rate <= 0 or len(frames) != count * channels * width:
        raise ValueError("PCM WAV のサンプリング周波数またはデータ長が不正")
    if (channels, width, rate) == (1, 2, SAMPLE_RATE_48K):
        return raw_wav

    if width == 1:  # WAV の 8 bit PCM だけ符号なし
        values = [(octet - 128) << 8 for octet in frames]
    elif width == 2:
        values = array("h", frames)
        if sys.byteorder == "big":
            values.byteswap()
    else:
        shift = 8 * (width - 2)
        values = [int.from_bytes(frames[i:i + width], "little", signed=True) >> shift
                  for i in range(0, len(frames), width)]
    if channels != 1:
        values = [sum(values[i:i + channels]) // channels for i in range(0, len(values), channels)]

    if rate == SAMPLE_RATE_48K:
        mono = array("h", values)
    else:
        size = round(Fraction(count * SAMPLE_RATE_48K, rate))
        mono = array("h")
        for n in range(size):
            i, rem = divmod(n * rate, SAMPLE_RATE_48K)
            a, b = values[i], values[min(i + 1, count - 1)]
            mono.append(a + ((b - a) * rem + SAMPLE_RATE_48K // 2) // SAMPLE_RATE_48K)
    if sys.byteorder == "big":
        mono.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, SAMPLE_RATE_48K, 0, "NONE", "not compressed"))
        w.writeframes(mono.tobytes())
    return buf.getvalue()


def compute_cfr_frames(
    sample_counts: list[int], fps: int = FPS_30, sample_rate: int = SAMPLE_RATE_48K
) -> list[dict]:
    """チャンク個別の長さでなく、累積サンプル数を丸めて CFR 境界を決める。"""
    if type(fps) is not int or fps <= 0 or type(sample_rate) is not int or sample_rate <= 0:
        raise ValueError("fps と sample_rate は正の整数が必要")
    chunks = []
    start = start_frame = 0
    for i, count in enumerate(sample_counts):
        if type(count) is not int or count < 0:
            raise ValueError("sample_counts は非負整数が必要")
        end = start + count
        end_frame = round(Fraction(end * fps, sample_rate))
        chunks.append({
            "index": i, "samples": count,
            "cum_start_samples": start, "cum_end_samples": end,
            "start_frame": start_frame, "end_frame": end_frame,
            "duration_frames": end_frame - start_frame,
            "start_s": start / sample_rate, "end_s": end / sample_rate,
            "duration_s": count / sample_rate,
        })
        start, start_frame = end, end_frame
    return chunks


def wav_info(data: bytes) -> tuple[int, int, int, float]:
    """(チャンネル数, バイト幅, サンプリング周波数, 秒)。"""
    with wave.open(io.BytesIO(data)) as w:
        return (
            w.getnchannels(),
            w.getsampwidth(),
            w.getframerate(),
            w.getnframes() / w.getframerate(),
        )


def silence_like(data: bytes, seconds: float) -> bytes:
    """data と同じ形式の無音の wav を返す。"""
    ch, width, rate, _ = wav_info(data)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x00" * (int(seconds * rate) * ch * width))
    return buf.getvalue()


def concat_wavs(parts: list[bytes], out: Path) -> None:
    """wav を連結して out に書く。形式が違えば RuntimeError(置き換えは呼び出し側)。"""
    params = None
    frames = []
    for data in parts:
        with wave.open(io.BytesIO(data)) as w:
            p = (w.getnchannels(), w.getsampwidth(), w.getframerate())
            if params is None:
                params = p
            elif p != params:
                raise RuntimeError(f"wav の形式が行ごとに違う: {params} と {p}")
            frames.append(w.readframes(w.getnframes()))
    with wave.open(str(out), "wb") as w:
        w.setnchannels(params[0])
        w.setsampwidth(params[1])
        w.setframerate(params[2])
        for f in frames:
            w.writeframes(f)
