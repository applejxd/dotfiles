"""pib-bridge の隔離内ファイル操作ヘルパー。

``/usr/bin/python3 -I -S -B /fixtures/0`` で起動し、stdin の JSON 1 件 ``{"op": ..., "args": {...}}`` を処理して
``{"ok": true, "text": ...}`` か ``{"ok": false, "error": ...}`` を 1 行で返す。パス解決・探索・置換はすべて隔離内の
``/work`` に閉じる。境界そのものは ``pib --t3-strict`` が担い、ここの検査は衛生策。UTF-8 テキストだけを扱う。
see docs/adr/0031-evaluate-existing-extensions-first.md の「例外として残す自作の一覧」
"""

import itertools
import json
import os
import re
import stat
import sys

ROOT = "/work"
MAX_REQUEST = 8 * 1024 * 1024
MAX_FILE = 10 * 1024 * 1024
MAX_GREP_FILE = 1024 * 1024
MAX_OUTPUT = 50 * 1024
MAX_LINE = 500
MAX_SCAN = 20000


class Refused(Exception):
    pass


def resolve(path):
    if not isinstance(path, str) or not path or "\0" in path:
        raise Refused("path は空でない文字列で指定する")
    real = os.path.realpath(path if os.path.isabs(path) else os.path.join(ROOT, path))
    if real != ROOT and not real.startswith(ROOT + "/"):
        raise Refused(f"作業ツリー ({ROOT}) の外は扱えない: {path}")
    return real


def count(value, default, maximum):
    if value is None:
        return default
    if not isinstance(value, int | float) or isinstance(value, bool) or value < 1:
        raise Refused("offset と limit は 1 以上の数にする")
    return min(int(value), maximum)


def read_bytes(real, maximum):
    # O_NONBLOCK: 同じ実行の中で作られた FIFO を開いても止まらない
    fd = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise Refused("通常ファイルではない")
        data = handle.read(maximum + 1)
    if len(data) > maximum:
        raise Refused(f"ファイルが大きすぎる (上限 {maximum} バイト)")
    return data


def read_text(real, maximum=MAX_FILE):
    data = read_bytes(real, maximum)
    if b"\0" in data:
        raise Refused("UTF-8 のテキストではない (バイナリ)")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Refused("UTF-8 のテキストではない") from error


def write_text(real, text):
    data = text.encode("utf-8")
    fd = os.open(real, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o666)
    with os.fdopen(fd, "wb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise Refused("通常ファイルではない")
        handle.truncate(0)
        handle.write(data)
    return len(data)


def capped(lines, notices=()):
    """出力の上限。超えた分は捨て、打ち切りを末尾に書く。"""
    kept, size, notes = [], 0, list(notices)
    for line in lines:
        size += len(line.encode("utf-8", "surrogateescape")) + 1
        if size > MAX_OUTPUT:
            notes.append(f"出力の上限 {MAX_OUTPUT} バイトで打ち切った")
            break
        kept.append(line)
    return "\n".join(kept + [f"[{note}]" for note in notes])


def op_read(args):
    lines = read_text(resolve(args.get("path"))).split("\n")
    if lines[-1] == "":
        lines.pop()
    offset = count(args.get("offset"), 1, sys.maxsize)
    limit = count(args.get("limit"), 2000, 2000)
    if offset > max(len(lines), 1):
        raise Refused(f"offset {offset} はファイルの行数 {len(lines)} を超えている")
    kept, size = [], 0
    for line in lines[offset - 1 : offset - 1 + limit]:
        size += len(line.encode("utf-8")) + 1
        if size > MAX_OUTPUT:
            break
        kept.append(line)
    after = offset + len(kept)
    if not kept and lines:
        return f"[{offset} 行目が出力の上限 {MAX_OUTPUT} バイトを超える。bash で分割して読む]"
    if after <= len(lines):
        kept.append(f"[残り {len(lines) - after + 1} 行。offset={after} で続きを読む]")
    return "\n".join(kept)


def op_write(args):
    content = args.get("content")
    if not isinstance(content, str):
        raise Refused("content は文字列にする")
    real = resolve(args.get("path"))
    os.makedirs(os.path.dirname(real), exist_ok=True)
    return f"{args['path']} に {write_text(real, content)} バイトを書いた"


def op_edit(args):
    edits = args.get("edits")
    if not isinstance(edits, list) or not edits:
        raise Refused("edits は 1 件以上の配列にする")
    real = resolve(args.get("path"))
    text = read_text(real)
    spans = []
    for number, edit in enumerate(edits, 1):
        old = edit.get("oldText") if isinstance(edit, dict) else None
        new = edit.get("newText") if isinstance(edit, dict) else None
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise Refused(f"edits[{number}] は空でない oldText と newText の組にする")
        start = text.find(old)
        if start < 0:
            raise Refused(f"edits[{number}] の oldText が見つからない (完全一致が必要)")
        if text.find(old, start + 1) >= 0:
            raise Refused(f"edits[{number}] の oldText が一意でない")
        spans.append((start, start + len(old), new))
    spans.sort()
    if any(left[1] > right[0] for left, right in itertools.pairwise(spans)):
        raise Refused("edits の範囲が重なっている")
    for start, end, new in reversed(spans):
        text = text[:start] + new + text[end:]
    if len(text.encode("utf-8")) > MAX_FILE:
        raise Refused("置換後のファイルが大きすぎる")
    write_text(real, text)
    return f"{args['path']} の {len(spans)} か所を置換した"


def glob_regex(pattern):
    """``**`` は階層をまたぎ、``*`` と ``?`` は 1 階層に閉じる。``/`` の無いパターンは名前に当てる。"""
    if not isinstance(pattern, str) or not pattern:
        raise Refused("pattern は空でない文字列にする")
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] in "*?":
            out.append("[^/]*" if pattern[i] == "*" else "[^/]")
            i += 1
        elif pattern[i] == "[" and (end := pattern.find("]", i + 2)) > 0:
            body = pattern[i + 1 : end].replace("\\", "\\\\")
            out.append("[" + ("^" + body[1:] if body.startswith("!") else body) + "]")
            i = end + 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    regex = re.compile("".join(out) + r"\Z", re.S)
    return lambda rel: bool(regex.match(rel if "/" in pattern else rel.rsplit("/", 1)[-1]))


def scan(path, maximum):
    """``path`` の項目を最大 ``maximum`` 件だけ読み、名前順の一覧と、残りがあるかを返す。"""
    with os.scandir(path) as entries:
        found = list(itertools.islice(entries, maximum + 1))
    return sorted(found[:maximum], key=lambda entry: entry.name), len(found) > maximum


def walk(base, notices):
    """(相対パス, 実パス, ディレクトリか) を名前順に返す。リンクは辿らず、.git は数えない。"""
    stack, left = [base], MAX_SCAN
    while stack:
        # 上限は読み取る時点で効かせる (巨大なディレクトリを全部読んでから捨てない)
        ordered, cut = scan(stack.pop(), left)
        left -= len(ordered)
        below = []
        for entry in ordered:
            if entry.name == ".git":
                continue
            is_dir = entry.is_dir(follow_symlinks=False)
            yield os.path.relpath(entry.path, base), entry.path, is_dir
            if is_dir:
                below.append(entry.path)
        if cut:
            notices.append(f"探索の上限 {MAX_SCAN} 件で打ち切った")
            return
        stack.extend(reversed(below))


def op_grep(args):
    pattern = args.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise Refused("pattern は空でない文字列にする")
    flags = re.IGNORECASE if args.get("ignoreCase") else 0
    try:
        regex = re.compile(re.escape(pattern) if args.get("literal") else pattern, flags)
    except re.error as error:
        raise Refused(f"正規表現が不正: {error}") from error
    matches = glob_regex(args["glob"]) if args.get("glob") else None
    limit = count(args.get("limit"), 100, 1000)
    base = resolve(args.get("path") or ".")
    notices, found = [], []
    if os.path.isdir(base):
        files = ((rel, real) for rel, real, is_dir in walk(base, notices) if not is_dir)
    else:
        files = [(os.path.basename(base), base)]
    for rel, real in files:
        if matches and not matches(rel):
            continue
        try:
            text = read_text(real, MAX_GREP_FILE)
        except (Refused, OSError):
            continue  # バイナリ・巨大・リンク・読めないものは検索しない
        for number, line in enumerate(text.split("\n"), 1):
            if regex.search(line):
                if len(found) == limit:
                    return capped(found, [*notices, f"一致の上限 {limit} 件で打ち切った"])
                found.append(f"{rel}:{number}: {line[:MAX_LINE]}")
    return capped(found or ["一致なし"], notices)


def op_find(args):
    matches = glob_regex(args.get("pattern"))
    limit = count(args.get("limit"), 1000, 1000)
    notices, found = [], []
    for rel, _, is_dir in walk(resolve(args.get("path") or "."), notices):
        if matches(rel):
            if len(found) == limit:
                notices.append(f"件数の上限 {limit} で打ち切った")
                break
            found.append(rel + ("/" if is_dir else ""))
    return capped(found or ["一致なし"], notices)


def op_ls(args):
    limit = count(args.get("limit"), 500, 500)
    entries, cut = scan(resolve(args.get("path") or "."), limit)
    names = sorted((e.name + ("/" if e.is_dir(follow_symlinks=False) else "") for e in entries), key=str.casefold)
    notices = [f"件数の上限 {limit} で打ち切った"] if cut else []
    return capped(names or ["(空)"], notices)


OPS = {"read": op_read, "write": op_write, "edit": op_edit, "grep": op_grep, "find": op_find, "ls": op_ls}


def handle(raw):
    try:
        if len(raw) > MAX_REQUEST:
            raise Refused("要求が大きすぎる")
        request = json.loads(raw)
        op, args = request["op"], request["args"]
        if op not in OPS or not isinstance(args, dict):
            raise Refused("未知の操作")
        return {"ok": True, "text": OPS[op](args)}
    except Refused as error:
        return {"ok": False, "error": str(error)}
    except Exception as error:  # 失敗は常に 1 行の JSON で返す
        return {"ok": False, "error": f"{type(error).__name__}: {error}"}


if __name__ == "__main__":
    print(json.dumps(handle(sys.stdin.buffer.read(MAX_REQUEST + 1))))
