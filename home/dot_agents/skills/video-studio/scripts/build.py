#!/usr/bin/env python3
"""v3 下書きビルド: 入力確認 → 合成 → リント → 差分描画 → 結合 → finish --draft。"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from datetime import datetime
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit

import diff_reel
import finish
import isolation_guard
import narration_check
import preflight
import sound_synth
import state_store
import tts_generate
from wavutil import FPS_30, SAMPLE_RATE_48K, SAMPLES_PER_FRAME_30

SKILL = Path(__file__).resolve().parents[1]
LINTER = SKILL / 'scripts/lint_composition.mjs'
RENDERER = SKILL / 'scripts/render_hyperframes.mjs'
STYLES = SKILL / 'assets/styles'
SCENE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*\Z')
LITERAL = r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
MEDIA_FIELDS = frozenset({'src', 'href', 'poster', 'data-composition-src'})
MEDIA_SUFFIXES = frozenset('.mp4 .mov .webm .mkv .png .jpg .jpeg .gif .svg .webp .avif .wav .mp3 .ogg .woff .woff2 .ttf .otf .html .css .js .mjs'.split())


@dataclass(frozen=True)
class Scene:
    name: str
    html: str
    lines: str | None


class Source(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.scenes = []
        self.refs = set()
        self.root_lines = None
        self.code_tag = None

    def handle_starttag(self, tag, raw_attrs):
        attrs = dict(raw_attrs)
        if 'data-scene' in attrs:
            self.scenes.append((attrs['data-scene'], attrs.get('data-lines')))
        if 'data-no-timeline' in attrs:
            self.root_lines = attrs.get('data-lines')
        for name in MEDIA_FIELDS:
            if attrs.get(name):
                self.refs.add(attrs[name])
        if attrs.get('style'):
            self.refs.update(code_refs(attrs['style'], 'style'))
        if tag in ('script', 'style'):
            self.code_tag = tag

    def handle_endtag(self, tag):
        if self.code_tag == tag:
            self.code_tag = None

    def handle_data(self, data):
        if self.code_tag:
            self.refs.update(code_refs(data, self.code_tag))


def code_refs(code: str, kind: str) -> set[str]:
    if kind == 'style':
        code = re.sub(r'/\*.*?\*/', '', code, flags=re.S)
        return {value.strip(' \t\r\n\'"') for value in re.findall(r'\burl\(\s*([^)]*?)\s*\)', code, re.I)
                if value.strip()} | set(re.findall(r'''@import\s+["']([^"']+)["']''', code))
    code = re.sub(f'{LITERAL}|`(?:\\\\.|[^`\\\\])*`|/\\*.*?\\*/|//[^\\r\\n]*',
                  lambda m: ' ' if m[0].startswith('/') else m[0], code, flags=re.S)
    # Static module imports and literal paths used by JS drawing / asset loaders.
    values = (match[0][1:-1] for match in re.finditer(LITERAL, code))
    refs = {value for value in values if Path(re.split(r'[?#]', value, maxsplit=1)[0]).suffix.lower() in MEDIA_SUFFIXES}
    for match in re.finditer(rf'\bDEPENDS\s*=\s*(\[(?:\s|,|{LITERAL})*\])', code, flags=re.S):
        refs.update(ast.literal_eval(val[0]) for val in re.finditer(LITERAL, match[1]))
    return refs


def parse_source(path: Path) -> Source:
    doc = Source()
    doc.feed(path.read_text(encoding='utf-8'))
    doc.close()
    return doc


def discover_scenes(w: Path, sources: dict[str, Source]) -> list[Scene]:
    root = sources.get('composition.html')
    scene_files = sorted(p.relative_to(w).as_posix() for p in (w / 'scenes').glob('*.html'))
    if scene_files:
        scenes = [Scene(Path(name).stem, name, sources[name].root_lines) for name in scene_files if name in sources]
    elif root and root.scenes:
        scenes = [Scene(name or '', 'composition.html', lines) for name, lines in root.scenes]
    else:
        scenes = [Scene('composition', 'composition.html', root.root_lines if root else None)]
    names = [s.name for s in scenes]
    if any(not SCENE_ID.fullmatch(name) for name in names) or len({name.casefold() for name in names}) != len(names):
        raise ValueError('シーン ID は一意な英数字・ハイフン・アンダースコアが必要')
    return scenes


def local_ref(root: Path, base: Path, value: str) -> Path | None:
    uri = urlsplit(value)
    if uri.scheme or uri.netloc or not uri.path:
        return None  # External URLs are rejected by the composition linter, not input preflight.
    path = unquote(uri.path)
    candidate = (root / path.lstrip('/') if path.startswith('/') else base / path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f'作業フォルダ外の依存: {value}')
    return candidate


def dependencies(root: Path, entry: str, doc: Source, problems: list[str]) -> set[Path]:
    found = set()

    def visit(base, refs):
        for ref in sorted(refs):
            try:
                path = local_ref(root, base, ref)
                if path is None or path == root / 'timestamps.json' or path in found:
                    continue
                if not path.exists():
                    problems.append(f'素材・データが無い: {path.relative_to(root)} ({entry})')
                    continue
                found.add(path)
                if path.suffix.lower() in ('.html', '.css', '.js', '.mjs') and path.is_file():
                    nested = (parse_source(path).refs if path.suffix.lower() == '.html' else
                              code_refs(path.read_text(encoding='utf-8'), 'style' if path.suffix.lower() == '.css' else 'script'))
                    visit(path.parent, nested)
            except (OSError, ValueError, SyntaxError, RecursionError) as e:
                problems.append(f'依存を読めない: {entry}: {ref}: {e}')

    visit((root / entry).parent, doc.refs)
    return found


def validate_scene(key: str, entry) -> None:
    if not SCENE_ID.fullmatch(key) or not isinstance(entry, dict):
        raise ValueError('シーン名と辞書が必要')
    for name in ('fingerprint', 'mp4', 'rendered_at'):
        if not isinstance(entry.get(name), str):
            raise ValueError(f'{name} は文字列')
    lines = entry.get('lines')
    if not isinstance(lines, list) or not all(isinstance(row, dict) and isinstance(row.get('text'), str) for row in lines):
        raise ValueError('lines は台本行の配列')


def manifest_store(workdir: Path) -> state_store.Store:
    return state_store.Store(workdir / 'build.json', validate=validate_scene)


def file_hash(path: Path) -> str:
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def dependency_hash(path: Path, root: Path) -> str:
    if path.is_file():
        return file_hash(path)
    files = sorted(f for f in path.rglob('*') if f.is_file())
    if any(not f.resolve().is_relative_to(root) for f in files):
        raise ValueError(f'作業フォルダ外の依存: {path}')
    return digest([(f.relative_to(path).as_posix(), file_hash(f)) for f in files])


def scene_rows(timestamps: dict, scenes: list[Scene]) -> list[list[dict]]:
    if timestamps.get('fps') != FPS_30 or not isinstance(rows := timestamps.get('subtitles'), list) or not rows:
        raise ValueError('timestamps.json に fps=30 と台本行が必要')
    prior = 0
    for i, row in enumerate(rows):
        if (row['index'] != i or type(row['start_frame']) is not int or type(row['end_frame']) is not int
                or row['start_frame'] != prior or row['end_frame'] < prior or not isinstance(row['text'], str)):
            raise ValueError(f'timestamps.json の CFR 境界が不正: {i + 1} 行目')
        prior = row['end_frame']
    groups = []
    next_line = 1
    for scene in scenes:
        if scene.lines is None:
            if len(scenes) == 1:
                first, last = 1, len(rows)
            elif len(scenes) == len(rows):
                first = last = next_line
            else:
                raise ValueError(f'{scene.name}: 台本との対応を data-lines="1-3" 形式で指定する')
        else:
            match = re.fullmatch(r'([1-9]\d*)(?:\s*-\s*([1-9]\d*))?', scene.lines.strip())
            if not match:
                raise ValueError(f'{scene.name}: data-lines が不正: {scene.lines}')
            first, last = int(match[1]), int(match[2] or match[1])
        if not next_line == first <= last <= len(rows):
            raise ValueError(f'{scene.name}: data-lines は {next_line} 行目から連続する範囲が必要')
        part = rows[first - 1:last]
        if part[-1]['end_frame'] <= part[0]['start_frame']:
            raise ValueError(f'{scene.name}: 台本に合わせた描画区間が 0 フレーム')
        groups.append(part)
        next_line = last + 1
    if next_line != len(rows) + 1:
        raise ValueError(f'シーンに割り当てていない台本行がある: {next_line} 行目〜')
    return groups


def _gate(args) -> int:
    if args.isolated:
        try:
            isolation_guard.enforce_isolation()
        except SystemExit as error:
            return error.code
    if args.isolated or args.model_license_lock or args.model_meta:
        try:
            model = json.loads(args.model_meta or 'null')
            reasons = isolation_guard.check_model_license(model, args.model_license_lock or isolation_guard.MODEL_LICENSE_LOCK)
        except (ValueError, RecursionError) as e:
            reasons = [f'--model-meta が不正: {e}']
        if reasons:
            print('モデルライセンス違反:\n  ' + '\n  '.join(reasons), file=sys.stderr)
            return isolation_guard.EXIT_LICENSE_VIOLATION
    return 0


def _run_tts(args, w):
    argv = ['--workdir', str(w), '--narration', str(w / 'narration.txt'), '--connect-timeout', str(args.connect_timeout)]
    for name in ('engine_url', 'speaker', 'speed', 'model_license_lock', 'model_meta'):
        if (value := getattr(args, name)) is not None:
            argv += ['--' + name.replace('_', '-'), str(value)]
    if args.isolated:
        argv.append('--isolated')
    if args.yomi is not None:
        argv += ['--yomi', *args.yomi]
    return tts_generate.main(argv)


def _renderer_options(args, theme):
    options = ['--theme', theme, '--fps', str(FPS_30), '--quality', args.quality]
    for name in ('workers', 'browser_path'):
        if (value := getattr(args, name)) is not None:
            options += ['--' + name.replace('_', '-'), str(value)]
    for option in ('allow_dark_theme', 'no_browser_gpu', 'gpu'):
        if getattr(args, option):
            options.append('--' + option.replace('_', '-'))
    return options


def _run(cmd, w):
    result = subprocess.run(cmd, cwd=w, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-2000:] or f'終了コード {result.returncode}')
    return result.stdout


def _assert_cfr(path, frames, w):
    streams = json.loads(_run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                               'stream=r_frame_rate,nb_frames', '-of', 'json', str(path)], w))['streams']
    wanted = {'r_frame_rate': f'{FPS_30}/1', 'nb_frames': str(frames)}
    if streams != [wanted]:
        raise RuntimeError(f'{path.name}: {FPS_30}fps / {frames} フレームが必要、実測 {streams}')


def _render(w, scene, frames, options, render_cmd, out):
    start, end = frames
    if scene.html != 'composition.html':
        start, end = 0, end - start
    print(f'[render {scene.name}] {start}..{end}')
    _run([*render_cmd, '--dir', str(w), '--composition', scene.html, '--out', str(out),
          '--start-frame', str(start), '--end-frame', str(end), *options], w)
    _assert_cfr(out, end - start, w)


def _needed(out: Path, inputs: list[Path]) -> bool:
    return not out.is_file() or any(p.stat().st_mtime_ns > out.stat().st_mtime_ns for p in inputs)


def _assemble(w, staging, entries, paths, sfx, theme):
    concat = w / 'concat.draft.txt'
    silent = w / 'draft_silent.mp4'
    draft = w / 'draft.mp4'
    concat_text = ''.join(f"file '{p.relative_to(w).as_posix()}'\nduration {n / FPS_30:.9f}\n" for p, n in zip(paths, entries))
    concat_changed = not concat.is_file() or concat.read_text(encoding='utf-8') != concat_text
    join = concat_changed or _needed(silent, paths)
    if join:
        print('[concat]')
        staged_concat = staging / concat.name
        # This list is consumed from inside staging, while the cache lives beside it.
        staged_concat.write_text(concat_text.replace("file '", "file '../"), encoding='utf-8')
        staged_silent = staging / silent.name
        _run(['ffmpeg', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', str(staged_concat),
              '-map', '0:v:0', '-c', 'copy', str(staged_silent)], w)
        _assert_cfr(staged_silent, sum(entries), w)
    else:
        staged_silent = silent
    voice, times = w / 'voiceover.wav', w / 'timestamps.json'
    mix_version = digest([
        file_hash(voice),
        file_hash(times),
        file_hash(sfx) if sfx else None,
        theme,
        file_hash(STYLES / 'themes.json'),
        file_hash(Path(finish.__file__)),
    ])
    mix_stamp = w / '.build-scenes/draft-inputs.sha256'
    mix_changed = not mix_stamp.is_file() or mix_stamp.read_text(encoding='ascii').strip() != mix_version
    if join or mix_changed or _needed(draft, [silent]):
        print('[finish]')
        finish_args = ['--workdir', str(staging), '--draft', '--video', str(staged_silent),
                       '--voice', str(voice), '--timestamps', str(times), '--theme', theme]
        if sfx:
            finish_args += ['--sfx', str(sfx)]
        if finish.main(finish_args):
            raise RuntimeError('下書きの仕上げに失敗')
        if join:
            staged_concat.write_text(concat_text, encoding='utf-8')
            os.replace(staged_silent, silent)
            os.replace(staged_concat, concat)
        if (stage_ass := staging / 'subtitles.draft.ass').is_file():
            os.replace(stage_ass, w / stage_ass.name)
        os.replace(staging / draft.name, draft)
        staged_stamp = staging / mix_stamp.name
        staged_stamp.write_text(mix_version + '\n', encoding='ascii')
        os.replace(staged_stamp, mix_stamp)
    else:
        print('[finish] 変更なし (draft.mp4 を再利用)')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--workdir', default='.')
    for name in ('full', 'no-tts', 'sfx', 'isolated', 'allow-dark-theme', 'no-browser-gpu', 'gpu'):
        ap.add_argument('--' + name, action='store_true')
    ap.add_argument('--rerender', nargs='+', metavar='SCENE')
    ap.add_argument('--theme')
    ap.add_argument('--quality', choices=('draft', 'looks', 'delivery'), default='looks')
    ap.add_argument('--workers', type=int)
    ap.add_argument('--browser-path')
    ap.add_argument('--render-command', help='テスト用レンダラのコマンド (引数は render_hyperframes.mjs と同じ)')
    ap.add_argument('--engine-url')
    ap.add_argument('--speaker', type=int)
    ap.add_argument('--speed', type=float)
    ap.add_argument('--yomi', nargs='*')
    ap.add_argument('--connect-timeout', type=float, default=5.0)
    ap.add_argument('--model-license-lock', type=Path)
    ap.add_argument('--model-meta')
    args = ap.parse_args(argv)
    if code := _gate(args):
        return code

    w = Path(args.workdir).resolve()
    problems = []
    for name in ('SPEC.md', 'composition.html', 'narration.txt', *(
            ('timestamps.json', 'voiceover.wav') if args.no_tts else ())):
        if not (w / name).is_file():
            problems.append(f'{name} が無い')
    manifest = json.loads((STYLES / 'themes.json').read_text(encoding='utf-8'))
    theme = args.theme if args.theme is not None else manifest['default_theme']
    if theme not in manifest['themes']:
        problems.append(f'不明なテーマ: {theme}')
    if args.workers is not None and args.workers < 1:
        problems.append('--workers は正の整数が必要')
    checks = [preflight.check_node(), preflight.check_ffmpeg()]
    if args.render_command is not None:
        try:
            render_cmd = shlex.split(args.render_command)
            if not render_cmd or not shutil.which(render_cmd[0]):
                raise ValueError('実行ファイルが見つからない')
        except ValueError as e:
            problems.append(f'--render-command: {e}')
    else:
        render_cmd = ['node', str(RENDERER)]
        checks += [preflight.check_hyperframes(), preflight.check_browser(args.browser_path)]
    problems += [message for ok, message in checks if not ok]
    sources = {}
    for path in [w / 'composition.html', *sorted((w / 'scenes').glob('*.html'))]:
        if path.is_file():
            try:
                sources[path.relative_to(w).as_posix()] = parse_source(path)
            except (OSError, ValueError) as e:
                problems.append(f'{path.name}: {e}')
    refs = {name: dependencies(w, name, doc, problems) for name, doc in sources.items()}
    try:
        scenes = discover_scenes(w, sources)
        unknown = set(args.rerender or []) - {scene.name for scene in scenes}
        problems.extend(f'--rerender のシーンが無い: {name}' for name in sorted(unknown))
    except ValueError as e:
        problems.append(str(e))
    store = manifest_store(w)
    try:
        records = store.read().entries
    except (OSError, state_store.StoreError, RecursionError) as e:
        problems.append(f'build.json が壊れている: {e}')
    if problems:
        print('事前確認エラー:\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 2

    if not args.no_tts:
        print('[tts]')
        if code := _run_tts(args, w):
            return code
    times = w / 'timestamps.json'
    try:
        ts = json.loads(times.read_text(encoding='utf-8'))
        groups = scene_rows(ts, scenes)
        if args.no_tts:
            cues = narration_check.parse_cues(w / 'narration.txt')
            timing_items = [(row.get('cue_id'), row.get('subtitle', row['text']), row.get('raw_body', row['text']))
                            for row in ts['subtitles']]
            if timing_items != [(cue.cue_id, cue.subtitle, cue.raw_body) for cue in cues]:
                raise ValueError('narration.txt が timestamps.json と一致しない。--no-tts を外して再合成する')
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        print(f'台本と timestamps.json の対応を確認できない: {e}', file=sys.stderr)
        return 2

    options = _renderer_options(args, theme)
    try:
        with tempfile.TemporaryDirectory(prefix='.build-', dir=w) as temp:
            staging = Path(temp)
            sfx = None
            if args.sfx:
                print('[sound]')
                sfx = w / 'sfx.wav'
                preset = manifest['themes'][theme]['sound_preset']
                length = groups[-1][-1]['end_frame'] * SAMPLES_PER_FRAME_30 / SAMPLE_RATE_48K
                new_sfx = staging / sfx.name
                if sound_synth.main(['--preset', preset, '--duration', str(length), '--cues', str(times), '--out', str(new_sfx)]):
                    return 1
            print('[lint]')
            for name in sources:
                _run(['node', str(LINTER), '--html', name, '--spec', 'SPEC.md', '--theme', theme,
                      *(['--allow-dark-theme'] if args.allow_dark_theme else [])], w)

            common = [file_hash(w / name) for name in ('SPEC.md', 'composition.html')]
            common += [file_hash(STYLES / theme / name) for name in ('DESIGN.md', 'tokens.css', 'motion.js')]
            shared = refs['composition.html']
            fingerprints = {p: dependency_hash(p, w) for p in set().union(*refs.values())}
            paths, lengths = [], []
            has_prior_draft = (w / 'draft.mp4').is_file()
            changed_scenes = {}
            rendered = 0
            for scene, rows in zip(scenes, groups):
                frame_range = rows[0]['start_frame'], rows[-1]['end_frame']
                lengths.append(frame_range[1] - frame_range[0])
                deps = [(p.relative_to(w).as_posix(), fingerprints[p]) for p in sorted(shared | refs[scene.html])]
                fingerprint = digest([common, options, render_cmd, scene.name, scene.html, file_hash(w / scene.html), deps, rows])
                path = w / '.build-scenes' / f'{scene.name}.mp4'
                paths.append(path)
                old = records.get(scene.name)
                if (not args.full and scene.name not in (args.rerender or []) and path.is_file() and old
                        and old['fingerprint'] == fingerprint):
                    print(f'  {scene.name}: 再利用 (変更なし)')
                    continue
                staged = staging / path.name
                try:
                    _render(w, scene, frame_range, options, render_cmd, staged)
                except RuntimeError as e:
                    raise RuntimeError(f'{scene.name} の描画に失敗: {e}') from e
                path.parent.mkdir(exist_ok=True)
                # Invalidate first: if publish/store fails, this version cannot reuse the wrong MP4.
                if old is not None:
                    store.update(scene.name, old, None)
                os.replace(staged, path)
                store.update(scene.name, None, {'fingerprint': fingerprint, 'lines': rows,
                             'mp4': path.relative_to(w).as_posix(),
                             'rendered_at': datetime.now().astimezone().isoformat()})
                if has_prior_draft:
                    changed_scenes[scene.name] = rows
                rendered += 1
            if sfx and (not sfx.is_file() or file_hash(new_sfx) != file_hash(sfx)):
                os.replace(new_sfx, sfx)
            _assemble(w, staging, lengths, paths, sfx, theme)
            try:
                diff_reel.generate_diff_reel(w, changed_scenes, timestamps=ts)
            except (OSError, ValueError, RuntimeError, state_store.StoreError) as e:
                print(f'警告: 差分動画の作成を省略しました: {e}', file=sys.stderr)
    except (OSError, ValueError, RuntimeError, state_store.StoreError) as e:
        print(f'ビルド失敗: {e}', file=sys.stderr)
        return 1
    print(f'完了: {w / "draft.mp4"} (描画 {rendered} シーン、再利用 {len(scenes) - rendered} シーン)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
