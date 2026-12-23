r"""CODEOWNERS の読み取りと保護パス判定。標準ライブラリのみ。

`strict` ティアは、PR の変更ファイルが CODEOWNERS の保護パス（Code Owner の Approve が要るパス）に当たるかを、
**信頼済みの base コミット**（fetch 直後の `FETCH_HEAD`）の CODEOWNERS だけで判定する。作業ブランチの CODEOWNERS は信頼しない
（PR 自身が保護を外して通ろうとするのを防ぐ）。

- 置き場所は GitHub と同じ優先順 `.github/CODEOWNERS` ＞ `CODEOWNERS` ＞ `docs/CODEOWNERS`（最初に見つかった 1 つ）。
  `git ls-tree` で通常ファイル（blob）であることを確かめてから `git show` で読む（symlink・submodule は拒否）。
- 一致規則は GitHub に合わせる: 最後に一致した行が勝つ。オーナーの無い行は「オーナーなし」で保護を外す。大文字小文字は区別する。
  `!`・`[ ]`・`\` エスケープ（先頭の `\#` を含む）は GitHub が CODEOWNERS で解釈しない（公式の「Syntax exceptions」）ため、
  曖昧さを避けて FlowError にする。単一の `*`・`?` を含む末尾の名前は `/` を越えず、その階層の名前だけに一致する
  （`docs/*` は `docs/a.md` に当たり、`docs/build-app/troubleshooting.md` には当たらない）。`docs/` と `docs/**` は再帰で一致する。
- 大文字小文字すり抜け: 区別しない一致なら保護パスに当たるが、区別する一致では当たらないパス（例: `Home/.chezmoiscripts/x.sh`）。
  大文字小文字を区別しないチェックアウト（Windows・macOS）では保護パスと同じファイルになりうるため、呼び出し側が停止させる。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .common import FlowError, GitRunner

CODEOWNERS_CANDIDATES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
MAX_CODEOWNERS_BYTES = 3 * 1024 * 1024  # GitHub の上限（3 MB）


@dataclass(frozen=True)
class Rule:
    pattern: str
    owners: tuple[str, ...]
    cased: re.Pattern[str]
    folded: re.Pattern[str]


@dataclass(frozen=True)
class Classification:
    """protected: 保護パス（オーナーあり）に当たる変更パス / case_evasion: 大文字小文字すり抜けの候補。"""

    protected: tuple[str, ...]
    case_evasion: tuple[str, ...]


def _translate(body: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if body.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif body.startswith("/**", i) and i + 3 == len(body):
            out.append("/.*")
            i += 3
        elif body.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def _compile(pattern: str, flags: int) -> re.Pattern[str]:
    anchored = pattern.startswith("/")
    dir_only = pattern.endswith("/")
    body = pattern.strip("/")
    if not body:
        raise FlowError(f"CODEOWNERS のパターンが空です: {pattern!r}")
    if "/" in body:
        anchored = True  # gitignore と同じく、中間にスラッシュがあれば根から数える
    prefix = "" if anchored else "(?:.*/)?"
    last = body.rsplit("/", 1)[-1]
    if dir_only:
        tail = "/.*"
    elif last != "**" and ("*" in last or "?" in last):
        tail = ""  # 末尾の名前が単一の `*`・`?` を含むなら、その階層の名前だけに一致する（配下には及ばない）
    else:
        tail = "(?:/.*)?"
    return re.compile(f"^{prefix}{_translate(body)}{tail}$", flags | re.DOTALL)


def parse_codeowners(text: str) -> list[Rule]:
    """CODEOWNERS の本文を規則の列にする。解釈できない構文は FlowError（fail-closed）。"""
    rules: list[Rule] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = re.sub(r"\s+#.*$", "", raw.strip())  # 行末コメント: 空白に続く `#` 以降はオーナーではない
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        pattern, owners = parts[0], tuple(parts[1:])
        if pattern.startswith("!") or "[" in pattern or "]" in pattern or "\\" in pattern:
            raise FlowError(
                f"CODEOWNERS の {number} 行目の構文（`!`・`[ ]`・`\\`。先頭の `\\#` を含む）は GitHub が解釈しないため、"
                "判定できません（fail-closed）")
        rules.append(Rule(pattern, owners, _compile(pattern, 0), _compile(pattern, re.IGNORECASE)))
    return rules


def has_owner_rule(text: str) -> bool:
    """CODEOWNERS の本文に、所有者を持つ規則が 1 件以上あるか（解釈できない構文は FlowError）。"""
    return any(rule.owners for rule in parse_codeowners(text))


def owned_paths(text: str, paths: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """各パスに最後に一致した規則の所有者（一致なし・所有者なしは空）。構文が解釈できなければ FlowError。"""
    rules = parse_codeowners(text)
    out: dict[str, tuple[str, ...]] = {}
    for path in paths:
        last = next((r for r in reversed(rules) if r.cased.match(path)), None)
        out[path] = last.owners if last is not None else ()
    return out


def classify(rules: Sequence[Rule], paths: Iterable[str]) -> Classification:
    """変更パスを、保護パス（最後に一致した行がオーナーを持つ）と大文字小文字すり抜けの候補に分ける。"""
    protected: list[str] = []
    evasion: list[str] = []
    for path in sorted(set(paths)):
        cased = next((r for r in reversed(rules) if r.cased.match(path)), None)
        folded = next((r for r in reversed(rules) if r.folded.match(path)), None)
        is_protected = cased is not None and bool(cased.owners)
        if is_protected:
            protected.append(path)
        elif folded is not None and folded.owners:
            evasion.append(path)
    return Classification(tuple(protected), tuple(evasion))


def read_codeowners(git: GitRunner, cwd: str | None, sha: str) -> tuple[str, str]:
    """信頼済みのコミット（sha）の CODEOWNERS を (パス, 本文) で返す。無い・通常ファイルでない・大きすぎる・読めないなら FlowError。"""
    for rel in CODEOWNERS_CANDIDATES:
        tree = git(["ls-tree", "-z", "-l", sha, "--", rel], cwd=cwd)
        if tree.returncode != 0:
            raise FlowError(f"base の {rel} を調べられません（取得エラーのため停止します）")
        entries = [e for e in tree.stdout.split("\0") if e]
        if not entries:
            continue
        meta, _, path = entries[0].partition("\t")
        fields = meta.split()
        if len(entries) != 1 or path != rel or len(fields) != 4 or fields[1] != "blob" or fields[0] not in ("100644", "100755"):
            raise FlowError(f"base の {rel} が通常のファイルではありません（symlink・submodule など）。CODEOWNERS として読みません")
        if fields[3].isdigit() and int(fields[3]) > MAX_CODEOWNERS_BYTES:
            raise FlowError(f"base の {rel} が大きすぎます（GitHub の上限 3 MB）")
        shown = git(["show", f"{sha}:{rel}"], cwd=cwd)
        if shown.returncode != 0:
            raise FlowError(f"base の {rel} を読めません")
        return rel, shown.stdout
    raise FlowError("base に CODEOWNERS（.github/CODEOWNERS・CODEOWNERS・docs/CODEOWNERS）がありません。"
                    "strict ティアは保護パスを判定できないため停止します（`tachy init --tier strict --emit-only` で雛形を作れます）")


def changed_paths(git: GitRunner, cwd: str | None, merge_base: str, head: str) -> tuple[str, ...]:
    """merge-base から head までに変更されたパス（改名は旧・新の両方）。取得できなければ FlowError。"""
    res = git(["-c", "core.quotepath=false", "diff", "--name-only", "-z", "--no-renames", f"{merge_base}", head, "--"], cwd=cwd)
    if res.returncode != 0:
        raise FlowError("変更ファイルの一覧（git diff）を取得できません")
    return tuple(p for p in res.stdout.split("\0") if p)


def classify_at(git: GitRunner, cwd: str | None, base_sha: str, paths: Iterable[str]) -> tuple[str, Classification]:
    """信頼済みの base コミットの CODEOWNERS で paths を判定する。戻り値: (CODEOWNERS のパス, 判定)。"""
    rel, text = read_codeowners(git, cwd, base_sha)
    return rel, classify(parse_codeowners(text), paths)
