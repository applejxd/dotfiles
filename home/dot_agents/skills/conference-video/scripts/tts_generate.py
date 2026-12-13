#!/usr/bin/env python3
"""台本(narration.txt)を VOICEVOX / AivisSpeech で音声化する。

入力は `subtitles:` の下の `- ` 行。出力:
- voiceover.wav: 全行を連結した 48 kHz・モノラル・16 bit PCM
- timestamps.json: 既存の秒単位時刻・読み・話者情報と、累積サンプルから求めた 30fps 境界

行ごとの音声は .tts-cache/ にキャッシュする。キャッシュの鍵は
テキスト・話者・速度・読み辞書・ENGINE の版（モデルをロックする場合は SHA-256 も含む）。

終了コード: 0 = 成功、2 = ENGINE・入力のエラー、3 = 隔離違反、4 = モデルライセンス違反。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation_guard  # noqa: E402
import narration_check  # noqa: E402
import yomi  # noqa: E402
from wavutil import (  # noqa: E402
    FPS_30, SAMPLE_RATE_48K, compute_cfr_frames, concat_wavs, ensure_pcm48k_mono, wav_info,
)
from voicevox_engine import (
    DEFAULT_URL,
    DOCKER_HINT,
    Engine,
    EngineUnavailable,
    phrase_lengths,
)  # noqa: E402

DEFAULT_SPEAKER = 2  # 四国めたん ノーマル(環境の話者一覧で確認する)


def cache_key(
    text: str, speaker: int, speed: float, dict_digest: str, version: str
) -> str:
    blob = json.dumps(
        {"t": text, "s": speaker, "v": speed, "d": dict_digest, "e": version},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def synth_line(
    engine: Engine, text: str, speaker: int, speed: float
) -> tuple[bytes, dict]:
    q = engine.audio_query(text, speaker)
    q["speedScale"] = speed
    wav = ensure_pcm48k_mono(engine.synthesis(q, speaker, output_sampling_rate=SAMPLE_RATE_48K))
    _, _, _, dur = wav_info(wav)
    t = float(q.get("prePhonemeLength", 0.0)) / speed
    phrases = []
    for kana, sec in phrase_lengths(q):
        sec /= speed
        phrases.append(
            {"text": kana, "start_s": round(t, 3), "end_s": round(min(t + sec, dur), 3)}
        )
        t += sec
    return wav, {"duration_s": dur, "phrases": phrases}


def removed_lines(prev: list[dict], now: list[dict]) -> list[int]:
    """前回より行数が減ったときの、削除された前回の行番号(1 始まり)。残った行が不変でも、旧映像の末尾が残る。"""
    return list(range(len(now) + 1, len(prev) + 1))


def changed_lines(prev: list[dict], now: list[dict], tol: float = 0.02) -> list[int]:
    """前回の timestamps と比べて、文・読み・長さ(tol 秒超)・行数が変わった行(1 始まり)。"""
    out = []
    for i, s in enumerate(now):
        if i >= len(prev):
            out.append(i + 1)
        elif (
            prev[i].get("text") != s["text"]
            or prev[i].get("spoken", s.get("spoken")) != s.get("spoken")
            or abs(prev[i].get("duration_s", -1) - s["duration_s"]) > tol
        ):
            out.append(i + 1)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--narration", default="narration.txt")
    ap.add_argument(
        "--workdir", default=".", help="出力とキャッシュの場所(既定: 現在のフォルダ)"
    )
    ap.add_argument("--engine-url", default=DEFAULT_URL)
    ap.add_argument(
        "--speaker",
        type=int,
        default=DEFAULT_SPEAKER,
        help="スタイル ID(/speakers で確認)",
    )
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument(
        "--yomi",
        nargs="*",
        default=None,
        help="読み辞書(JSON)。無指定なら 既定 < ユーザー共通 < workdir の yomi.json を合成",
    )
    ap.add_argument("--connect-timeout", type=float, default=5.0)
    ap.add_argument("--isolated", action="store_true", help="物理隔離とモデルライセンスを強制する")
    ap.add_argument("--model-license-lock", type=Path, help="モデルの許可ロック JSON ファイル")
    ap.add_argument("--model-meta", help="検証済みモデルの uuid / sha256 / license を持つ JSON オブジェクト")
    a = ap.parse_args(argv)

    if a.isolated:
        try:
            isolation_guard.enforce_isolation()
        except SystemExit as e:
            return e.code
    # ホスト側オーケストレータが実ファイルをハッシュし、API で選択話者とモデルの
    # UUID / license を束縛する。この CLI ではその採取済み情報と許可ロックを照合する。
    model_sha = None
    locked_model: dict | None = None
    if a.isolated or a.model_license_lock is not None or a.model_meta is not None:
        try:
            model = json.loads(a.model_meta or "null")
        except (ValueError, RecursionError) as e:
            print(f"モデルライセンス違反: --model-meta が不正: {e}", file=sys.stderr)
            return isolation_guard.EXIT_LICENSE_VIOLATION
        lock = a.model_license_lock or isolation_guard.MODEL_LICENSE_LOCK
        reasons = isolation_guard.check_model_license(model, lock)
        if reasons:
            print("モデルライセンス違反:\n  " + "\n  ".join(reasons), file=sys.stderr)
            return isolation_guard.EXIT_LICENSE_VIOLATION
        model_sha = model["sha256"]
        locked_model = model

    work = Path(a.workdir)
    cache = work / ".tts-cache"
    try:
        entries_all = yomi.resolve(a.yomi, work)
        if a.yomi is None:
            print("読み辞書(後のものが優先):")
            print("\n".join(yomi.describe_layers(work)))
        entries = yomi.confirmed(entries_all)  # 候補は未確認のため使わない
        cues = narration_check.parse_cues(a.narration, entries)
        pending = yomi.candidates_in(entries_all)
        if pending:
            print(
                f"注意: 候補 {len(pending)} 語は未確認のため辞書に使っていない: {', '.join(pending)}"
            )
    except (ValueError, FileNotFoundError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2

    engine = Engine(a.engine_url, connect_timeout=a.connect_timeout)
    try:
        version = engine.version()
        speaker_name = engine.speaker_name(a.speaker)
        if speaker_name is None:
            print(
                f"エラー: 話者 ID {a.speaker} が ENGINE に無い(/speakers で確認)",
                file=sys.stderr,
            )
            return 2

        if locked_model is not None:
            try:
                api_info = engine.speaker_license_info(a.speaker)
            except (KeyError, AttributeError, TypeError) as e:
                print(f"モデルライセンス違反: ENGINE の話者情報形式が不正: {e}", file=sys.stderr)
                return isolation_guard.EXIT_LICENSE_VIOLATION
            api_uuid = (api_info or {}).get("uuid") if isinstance(api_info, dict) else None
            api_license = (api_info or {}).get("license") if isinstance(api_info, dict) else None
            if api_uuid != locked_model["uuid"] or api_license != locked_model["license"]:
                print(
                    f"モデルライセンス違反: 話者 ID {a.speaker} の API モデル "
                    f"(uuid={api_uuid!r}, license={api_license!r}) がロック済みメタ "
                    f"(uuid={locked_model['uuid']!r}, license={locked_model['license']!r}) と一致しない",
                    file=sys.stderr,
                )
                return isolation_guard.EXIT_LICENSE_VIOLATION

        removed = yomi.prune_engine(
            engine, entries
        )  # 辞書に無いツールの登録を先に取り除く(空の辞書でも)
        registered = yomi.register(engine, entries, prune=False) if entries else 0

        words = yomi.engine_words(engine)  # 登録後の ENGINE の辞書を行ごとの鍵に使う
        print(
            f"{len(cues)} 行、話者 {speaker_name}({a.speaker})、速度 {a.speed}、"
            f"辞書 {len(entries)} 語(新規 {registered}、取り除いた {removed})、ENGINE {version}"
        )
        cache.mkdir(parents=True, exist_ok=True)
        wavs, metas, sample_counts, hits = [], [], [], 0
        cache_version = str(version) if model_sha is None else f"{version}:{model_sha}"
        for cue in cues:
            key = cache_key(
                cue.spoken,  # 整形規則が変われば、影響する行だけ再合成される
                a.speaker,
                a.speed,
                yomi.line_digest(words, cue.spoken),
                cache_version,
            )
            wp, mp = cache / f"{key}.wav", cache / f"{key}.json"
            if wp.is_file() and mp.is_file():
                wav = ensure_pcm48k_mono(wp.read_bytes())  # 旧 24 kHz キャッシュでも再合成しない
                meta = json.loads(mp.read_text(encoding="utf-8"))
                hits += 1
                tag = "cache"
            else:
                wav, meta = synth_line(engine, cue.spoken, a.speaker, a.speed)
                wp.write_bytes(wav)
                mp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                tag = "合成"
            with wave.open(io.BytesIO(wav)) as w:
                samples = w.getnframes()
            print(f"  [{cue.index}] {tag} {samples / SAMPLE_RATE_48K:.2f}s {cue.subtitle[:24]}")
            wavs.append(wav)
            metas.append(meta)
            sample_counts.append(samples)
    except EngineUnavailable as e:
        print(
            f"エラー: {e}\nENGINE を起動してから再実行する。例:\n  {DOCKER_HINT}",
            file=sys.stderr,
        )
        return 2
    except (RuntimeError, ValueError, OSError, wave.Error, EOFError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2

    work.mkdir(parents=True, exist_ok=True)
    tmp_wav = work / "voiceover.wav.tmp"
    tmp = work / "timestamps.json.tmp"
    try:
        concat_wavs(wavs, tmp_wav)
    except (RuntimeError, OSError, wave.Error) as e:
        tmp_wav.unlink(missing_ok=True)
        print(
            f"エラー: 音声を連結できない(既存の出力は変えていない): {e}",
            file=sys.stderr,
        )
        return 2
    prev = None
    try:
        prev = json.loads((work / "timestamps.json").read_text(encoding="utf-8"))[
            "subtitles"
        ]
    except (OSError, ValueError, KeyError):
        pass  # 初回、または前の結果が読めない
    frames = compute_cfr_frames(sample_counts)
    subs = []
    for cue, meta, timing in zip(cues, metas, frames):
        start = timing["start_s"]
        subs.append(
            {
                "index": timing["index"],
                "cue_id": cue.cue_id,
                "text": cue.subtitle,
                "subtitle": cue.subtitle,
                "spoken": cue.spoken,
                "raw_body": cue.raw_body,
                "start_s": round(start, 3),
                "end_s": round(timing["end_s"], 3),
                "duration_s": round(timing["duration_s"], 3),
                "samples": timing["samples"],
                "start_frame": timing["start_frame"],
                "end_frame": timing["end_frame"],
                "phrases": [
                    {
                        "text": p["text"],
                        "start_s": round(start + p["start_s"], 3),
                        "end_s": round(start + p["end_s"], 3),
                    }
                    for p in meta["phrases"]
                ],
            }
        )
    t = frames[-1]["end_s"]
    out = {
        "fps": FPS_30,
        "sample_rate": SAMPLE_RATE_48K,
        "total_duration_s": round(t, 3),
        "speaker": a.speaker,
        "speaker_name": speaker_name,
        "speed": a.speed,
        "engine_version": str(version),
        "subtitles": subs,
    }
    try:
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_wav, work / "voiceover.wav")
        os.replace(tmp, work / "timestamps.json")
    except OSError as e:
        tmp_wav.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
        print(f"エラー: 出力を書けない: {e}", file=sys.stderr)
        return 2
    print(
        f"完了: voiceover.wav + timestamps.json。合計 {t:.1f} 秒(キャッシュ {hits}/{len(cues)})"
    )
    if prev is not None:
        changed = changed_lines(prev, subs)
        removed = removed_lines(prev, subs)
        if removed:
            print(
                f"削除された行(前回の {', '.join(map(str, removed))} 行目): 行数が減りました"
                " → シーンの構成と結合順(concat.txt)を確認し、該当するシーンを外して再描画する"
            )
        if changed:
            print(
                f"時間が変わった行: {', '.join(map(str, changed))}"
                " → これらを含むシーンを再描画する(リンタ → 描画 → 結合 → finish --force)"
            )
        elif not removed:
            print("時間の変更なし(描画のやり直しは不要。finish --force だけでよい)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
