"""Minimal slide-wide invariants shared by the plan validator and builders:
1. One Focus (hard invariant): at most one highlighted element per slide.
2. Visual Variety (rhythm warning; error under --strict): avoid repeating the same visual signature 3 slides in a row.
"""

import sys


def blocks_in(value):
    return [block for block in value if isinstance(block, dict)] if isinstance(value, list) else []


def visual_signature(slide):
    if slide.get('kind') == 'title':
        return None
    if 'blocks' not in slide:
        visual = slide.get('visual')
        return 'diagram' if isinstance(visual, dict) and visual.get('type') == 'diagram' else None
    blocks = blocks_in(slide.get('blocks'))
    main = next((block for block in blocks if block.get('type') not in ('paragraph', 'bullets')), None)
    if main is None:
        return next((block['type'] for block in blocks if block.get('type') == 'bullets' or
                     (block.get('type') == 'paragraph' and block.get('role') != 'caption')), None)
    kind = main.get('type')
    if kind in ('compare', 'flow'):
        return 'open_columns'
    if kind == 'svg':
        return 'diagram'
    if kind == 'two_column':
        for side in ('left', 'right'):
            nested = next((sub for block in blocks_in(main.get(side)) if isinstance(sub := block.get('type'), str)
                           and sub not in ('paragraph', 'bullets')), None)
            if nested not in (None, ''):
                return f'two_column:{nested}'
    return kind if isinstance(kind, str) else None


def experience_errors(slides):
    if not isinstance(slides, list):
        return []
    errors = []
    for i, slide in enumerate(slides):
        if not isinstance(slide, dict):
            continue
        top = blocks_in(slide.get('blocks'))
        children = [child for block in top if block.get('type') == 'two_column'
                    for side in ('left', 'right') for child in blocks_in(block.get(side))]
        all_blocks = top + children
        highlights = sum(int(block.get('highlight') is True) + int(type(block.get('highlight_row')) is int)
                         for block in all_blocks)
        highlights += sum(entry.get('highlight') is True for block in all_blocks
                          for key in ('items', 'columns', 'steps', 'stats') for entry in blocks_in(block.get(key)))
        if highlights > 1:
            errors.append(f'/slides/{i}/blocks may highlight at most one element per slide')
    return errors


def experience_warnings(slides):
    if not isinstance(slides, list):
        return []
    warnings = []
    previous_sig, streak = None, 0
    for i, slide in enumerate(slides):
        if not isinstance(slide, dict):
            previous_sig, streak = None, 0
            continue
        at = f'/slides/{i}/blocks' if 'blocks' in slide else f'/slides/{i}/visual/type'
        sig = visual_signature(slide)
        streak = streak + 1 if sig is not None and sig == previous_sig else 1
        if streak >= 3:
            warnings.append(f'{at} repeats visual signature {sig!r} for three consecutive slides')
        previous_sig = sig
    return warnings


def require_experience(slides):
    errors = experience_errors(slides)
    if errors:
        raise ValueError('\n'.join(errors))
    for warning in experience_warnings(slides):
        print(f'Warning: {warning}', file=sys.stderr)
