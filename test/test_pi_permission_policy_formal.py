"""pi-permission-system の後勝ち glob を純 Python の有限オートマトンで検査する。

[保証済み範囲] JSON の対象面ごと・単一照合値の全長について、到達不能規則、後勝ちで実効する
緩和の組、直接指定された git push と chezmoi apply/update の許可境界。パス面の ASCII 大小文字も検査。
[未保証の境界] 実拡張との同値、複数のパス別名、Unicode 大小文字、他の層、シェル分解・正規化。
危険な rm の対象判定は別の cc-safety-net 層の契約であり、この JSON の bash 面では保証しない。
照合仕様の出典: @gotgenes/pi-permission-system 46.1.0 の src/policy/wildcard-matcher.ts・rule.ts。
bash 面では glob をコマンド文字列として扱い、HOME の展開はパス面のモデルだけで行う。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from functools import cache
from itertools import product
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "home/.chezmoitemplates/pi-permission-policy.json"

SURFACES = (
    "bash",
    "path",
    "path_write",
    "external_directory",
    "external_directory_read",
    "read",
    "find",
    "grep",
    "ls",
)
PATH_FOLD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ\\", "abcdefghijklmnopqrstuvwxyz/")


def _normalized(pattern, folded, *, path_surface=True):
    # 照合面に渡る文字列をモデル化する。実マシンに依存しない仮想 HOME を使う。
    if path_surface:
        pattern = re.sub(r"^(?:~|\$HOME|\$\{HOME\})(?=[/\\]|$)", "/formal-home/home", pattern)
    pattern = re.sub(r"\*+", "*", pattern)
    return pattern.translate(PATH_FOLD) if folded else pattern


def _automaton(patterns):
    """各規則の NFA の直和を、ビット集合の遷移と初期状態・受理位置にする。"""
    literal = defaultdict(int)
    start = stars = single = optional = 0
    accept = []
    offset = 0
    regions = []
    for pattern in patterns:
        start |= 1 << offset
        for char_index, char in enumerate(pattern):
            at = 1 << (offset + char_index)
            if char == "*":
                stars |= at
            elif char == "?":
                single |= at
            else:
                literal[char] |= at
        if pattern.endswith(" *"):
            optional |= 1 << (offset + len(pattern) - 2)
        accept.append(1 << (offset + len(pattern)))
        regions.append((accept[-1] << 1) - (1 << offset))
        offset += len(pattern) + 1

    def closure(states):
        # star の 0 文字遷移。連続 star を正規化済みなので次の位置を 1 回足せばよい。
        states |= (states & stars) << 1
        return states | ((states & optional) << 2)  # 末尾 ' *' は空文字でも受理

    def wildcard_step(states):
        return (states & stars) | ((states & single) << 1)

    return closure(start), accept, regions, literal, closure, wildcard_step


def _match_classes(required, patterns, *, find_uncovered=False):
    """NFA を遅延 DFA 化し、必須受理下で到達可能な受理集合を返す。

    glob のリテラルにない文字は、どれも wildcard だけにマッチするため 1 クラスに集約できる。
    """
    initial, accept, regions, literal, closure, wildcard_step = _automaton((*required, *patterns))
    regions = regions[: len(required)]
    needs = sum(accept[: len(required)])
    bits = tuple(accept[len(required) :])
    accepting = sum(bits)
    todo = deque([initial])
    visited = {initial}
    matches = set()
    literal_edges = (*literal.values(), 0)
    query_states = sum(regions)
    frontier = defaultdict(set)
    frontier[initial & query_states].add(initial & ~query_states)
    while todo:
        states = todo.popleft()
        if find_uncovered and states & ~query_states not in frontier[states & query_states]:
            continue
        if states & needs == needs:
            matched = states & accepting
            if find_uncovered and not matched:
                return bits, {0}
            matches.add(matched)
        on_any = wildcard_step(states)
        for on_literal in {states & edges for edges in literal_edges}:
            following = closure(on_any | (on_literal << 1))
            if following in visited or not all(following & region for region in regions):
                continue
            visited.add(following)
            if find_uncovered:
                # 必須側が同じで禁止側の状態が多い場合、少ない側に無い反例は追加できない。
                blockers = following & ~query_states
                row = frontier[following & query_states]
                if any(old & blockers == old for old in row):
                    continue
                row.difference_update({old for old in row if old & blockers == blockers})
                row.add(blockers)
            todo.append(following)
    return bits, matches


@cache
def _fixed_prefix(pattern):
    return re.split(r"[*?]", pattern.removesuffix(" *"), maxsplit=1)[0]


def _overlap_candidate(subject, other):
    # 異なる文字で始まる言語は交わらない。ここでは非交差を証明できる場合だけ枝刈りする。
    p, q = _fixed_prefix(subject), _fixed_prefix(other)
    return p.startswith(q) or q.startswith(p)


@cache
def _literal_witness_match(pattern):
    # 非包含の早期 witness 専用。包含や緩和の結論は NFA の到達可能集合から求める。
    core = pattern.removesuffix(" *")
    tokens = {"*": ".*", "?": "."}
    return re.compile(
        "".join(tokens.get(ch, re.escape(ch)) for ch in core)
        + ("(?: .*)?" if core != pattern else ""),
        re.DOTALL,
    ).fullmatch


def _live_witness(subject, later):
    for middle in ("", "a", "/formal/", " --formal"):
        candidate = subject.replace("*", middle).replace("?", "a")
        if _literal_witness_match(subject)(candidate) and not any(
            _literal_witness_match(p)(candidate) for p in later
        ):
            return True
    return False


@cache
def _pair_relation(subject, other):
    """other が subject と交差するか、subject を完全包含するか。"""
    if not _overlap_candidate(subject, other):
        return False, False
    if "*" not in subject and "?" not in subject:
        accepts = bool(_literal_witness_match(other)(subject))
        return accepts, accepts
    bits, masks = _match_classes((subject,), (other,))
    return bits[0] in masks, 0 not in masks


def _winning_and_overrides(rules, folded=False, *, path_surface=True):
    entries = tuple(
        (name, _normalized(name, folded, path_surface=path_surface), action)
        for name, action in rules.items()
    )
    return _analyze(entries)


@cache
def _analyze(entries):
    """各規則の言語を起点に、後続規則の和集合による包含と、先行する制限との交差を調べる。"""
    names, patterns, actions = zip(*entries, strict=True)
    unknown = set(actions) - {"allow", "ask", "deny"}
    assert not unknown, unknown
    dead, overrides = set(), set()
    for i, (name, subject) in enumerate(zip(names, patterns, strict=True)):
        earlier = tuple(
            j
            for j in range(i)
            if actions[i] == "allow"
            and actions[j] != "allow"
            and _pair_relation(subject, patterns[j])[0]
        )
        tail = tuple(p for p in patterns[i + 1 :] if _overlap_candidate(subject, p))
        if not earlier and _live_witness(subject, tail):
            continue
        later = []
        for p in tail:
            overlaps, covers = _pair_relation(subject, p)
            if covers:
                dead.add(name)
                break
            if overlaps:
                later.append(p)
        if name in dead:
            continue
        if (
            not _live_witness(subject, later)
            and 0 not in _match_classes((subject,), tuple(later), find_uncovered=True)[1]
        ):
            dead.add(name)
            continue
        for j in earlier:
            restrict = patterns[j]
            relevant = tuple(p for p in later if _pair_relation(restrict, p)[0])
            required = (subject, restrict)
            if any(
                0 not in _match_classes(required, (p,), find_uncovered=True)[1] for p in relevant
            ):
                continue  # 交差部分を単独で再遮断する後続規則
            if not relevant or 0 in _match_classes(required, relevant, find_uncovered=True)[1]:
                overrides.add((names[j], name))
    return frozenset(dead), frozenset(overrides)


DRY_RUN = {
    command + suffix
    for command, suffix in product(
        (
            "chezmoi apply --dry-run",
            "chezmoi apply -n",
            "chezmoi --dry-run apply",
            "chezmoi -n apply",
        ),
        ("", " --verbose", " -v"),
    )
}
DANGEROUS_FAMILIES = ("chezmoi *apply*", "chezmoi *update*", "git push *")


def _assert_command_boundary(rules):
    reached = set()
    for subject in DANGEROUS_FAMILIES:
        policy = [
            (name, normalized, action)
            for name, action in rules.items()
            if _overlap_candidate(
                subject, normalized := _normalized(name, False, path_surface=False)
            )
        ]
        safe = tuple(sorted(DRY_RUN)) if subject == "chezmoi *apply*" else ()
        stop = len(policy)
        bits, matches = _match_classes((subject,), (*[norm for _, norm, _ in policy], *safe))
        by_bit = dict(zip(bits[:stop], policy, strict=True))
        boundary = sum(bits[stop:])
        for mask in matches:
            winner = (mask & ~boundary).bit_length()
            name, _, action = by_bit[1 << (winner - 1)] if winner else ("既定 ask", "", "ask")
            if mask & boundary:
                assert action == "allow", ("dry-run の許可", name, action)
                reached.add(mask & boundary)
            else:
                assert action != "allow", ("人間専用コマンドを allow", subject, name)
    assert len(reached) == len(DRY_RUN)


# docs/spec/agent-config-generation.md#permission-system-の設定 に明示された許可だけを組にする。
SAFE_UPDATE = {
    "mise run safe-update" + args
    for args in (
        "",
        " -- --dry-run",
        " -- --exclude-scripts",
        " -- --dry-run --exclude-scripts",
        " -- --exclude-scripts --dry-run",
    )
}
CONFIG_READ = ("--get *", "--list*", "-l*", "--get-all *", "--get-regexp *")
QUALIFIED_GIT_ALLOWS = {
    *(f"git -C * config {arg}" for arg in CONFIG_READ),
    "git -C * worktree remove *.tmp/worktrees/*",
}
GIT_ASK_AFTER_ALLOW = tuple(
    f"git -C * {suffix}"
    for suffix in (
        "rebase*",
        "flow integrate*",
        "flow finish*",
        "flow * finish*",
        "filter-branch*",
        "update-ref -d*",
        "reflog expire*",
    )
)
GIT_DENY_AFTER_ASK = tuple(
    f"git -C * {suffix}"
    for suffix in (
        "config * config *",
        "config *config --*",
        "config *config -l*",
        "config *--no-*",
        "config *worktree remove*",
        "worktree remove* config *",
        "commit *--no-verify*",
        "commit -n *",
        "commit * -n *",
        "-c *core.hooksPath*",
        "-c *core.hookspath*",
    )
)
EXAMPLES = ("example", "sample", "template", "schema", "dist")
T3_SECRET_ROOT = "~/.t3/userdata/secrets/"
T3_PUBLIC_SUFFIXES = (*EXAMPLES, "pem", "key")
T3_ALIAS_RULES = ("*/.t3/userdata/secrets/files/../*", "*/.t3/userdata/secrets/files/*/../*")
ENV_EXAMPLES = {f"{stem}.{suffix}" for stem, suffix in product(("*.env", "*.env.*"), EXAMPLES)}
DEV_EXAMPLES = {
    f"{stem}.{suffix}" for stem, suffix in product(("*/.dev.vars", "*/.dev.vars.*"), EXAMPLES)
}
KEY_FIXTURES = {
    ext: {f"*/{folder}/*.{ext}" for folder in ("test", "tests", "fixtures", "testdata")}
    for ext in ("pem", "key")
}

PUBLIC_PATH_RULES = ENV_EXAMPLES | DEV_EXAMPLES | KEY_FIXTURES["pem"] | KEY_FIXTURES["key"]

ALLOW_EXCEPTIONS = {
    "bash": {
        *(("chezmoi *apply*", cmd) for cmd in DRY_RUN),
        *(("mise*safe-update*", cmd) for cmd in SAFE_UPDATE),
        *(
            ("git worktree remove*", "git worktree remove *.tmp/worktrees/*"),
            ("git -C * worktree remove*", "git -C * worktree remove *.tmp/worktrees/*"),
        ),
        *product(
            ("git config*", "git config*user.name*", "git config*user.email*"),
            (f"git config {arg}" for arg in CONFIG_READ),
        ),
        *product(
            ("git -C * config *", "git -C * config *user.name*", "git -C * config *user.email*"),
            (f"git -C * config {arg}" for arg in CONFIG_READ),
        ),
        # ラッパーの字面を引数に含む場合まで単一文字列モデルでは交差する。
        # 文書化済みの Git 許可だけを対象にし、実行経路の包括的な保証とはみなさない。
        *product(
            ("*executable_khron *", "*executable_pib-handoff *", "*python* *bin/pib-handoff *"),
            QUALIFIED_GIT_ALLOWS
            | {"git worktree remove *.tmp/worktrees/*"}
            | {f"git config {arg}" for arg in CONFIG_READ},
        ),
    },
    "path": {
        # * は区切りも跨ぐため、明示された sample と fixture の同士にも交差がある。
        *product(("*.env.*",), PUBLIC_PATH_RULES),
        # 正規化前の別名を任意の文字列として照合するモデル上の交差。実 HOME の
        # 秘密ルートの再遮断は別契約であり、下の順序と action の直接検査を省かない。
        *product(T3_ALIAS_RULES, PUBLIC_PATH_RULES),
        *product(("*/.dev.vars.*",), DEV_EXAMPLES | KEY_FIXTURES["pem"] | KEY_FIXTURES["key"]),
        *((f"*.{ext}", allow) for ext, allows in KEY_FIXTURES.items() for allow in allows),
    },
    "external_directory": {("*", "/tmp/*"), ("*", "~/AppData/Local/Temp/*")},
    "external_directory_read": {
        ("~/.pi/agent/sessions/*", "~/.pi/agent/sessions/*/subagent-artifacts/*_output.md"),
        ("~/.pi/agent/sessions/*", "~/.pi/agent/sessions/*/subagent-artifacts/outputs/*"),
    },
}


def _assert_live(surface, rules, *, folded=False):
    dead, _ = _winning_and_overrides(rules, folded, path_surface=surface != "bash")
    assert not dead, ("到達不能規則", sorted(dead))


def _assert_allowed_exceptions(surface, rules, *, folded=False):
    _, overrides = _winning_and_overrides(rules, folded, path_surface=surface != "bash")
    allowed = ALLOW_EXCEPTIONS.get(surface, set())
    extra_count, missing_count = len(overrides - allowed), len(allowed - overrides)
    assert extra_count == missing_count == 0, (
        "緩和規則",
        surface,
        "ASCII 折り畳み" if folded else "大小文字を区別",
        "未承認件数",
        extra_count,
        "未到達の例外件数",
        missing_count,
    )


def _assert_git_guard_priority(rules):
    rank = {pattern: i for i, pattern in enumerate(rules)}
    for allow in QUALIFIED_GIT_ALLOWS:
        assert rules.get(allow) == "allow", ("正規の Git 許可", allow)
    last_allow = max(rank[allow] for allow in QUALIFIED_GIT_ALLOWS)
    for guard in GIT_ASK_AFTER_ALLOW:
        assert rules.get(guard) == "ask" and rank[guard] > last_allow, ("Git ask の優先", guard)
    last_ask = max(rank[guard] for guard in GIT_ASK_AFTER_ALLOW)
    for guard in GIT_DENY_AFTER_ASK:
        assert rules.get(guard) == "deny" and rank[guard] > last_ask, ("Git deny の優先", guard)
    # 直接指定だけをここで検査する。前置指定付きは判定表の cc-safety-net 側で検査する。
    direct = "git push*"
    assert rules.get(direct) == "deny" and rank[direct] > last_allow, "直接の push を拒否"
    for later, action in rules.items():
        if rank[later] > rank[direct] and action != "deny":
            assert not _pair_relation(direct, later)[0], ("直接の push 拒否の優先", later)


def _assert_t3_reblocks_public_suffixes(rules, suffixes=T3_PUBLIC_SUFFIXES):
    ranks = {pattern: i for i, pattern in enumerate(rules)}
    assert len(PUBLIC_PATH_RULES) == 28 and len(T3_PUBLIC_SUFFIXES) == 7
    for allow in PUBLIC_PATH_RULES:
        assert rules.get(allow) == "allow", ("公開例外", allow)
    for suffix in suffixes:
        deny = T3_SECRET_ROOT + "*." + suffix
        assert rules.get(deny) == "deny", ("秘密ルートの再遮断", suffix)
        assert all(ranks[deny] > ranks[allow] for allow in PUBLIC_PATH_RULES), (
            "再遮断の順序",
            suffix,
        )


def _read_policy():
    def without_duplicates(entries):
        result = dict(entries)
        assert len(result) == len(entries), "JSON の重複キーは先行規則を消す"
        return result

    raw = json.loads(POLICY.read_text(encoding="utf-8"), object_pairs_hook=without_duplicates)[
        "permission"
    ]
    return {
        surface: {
            glob: action if isinstance(action, str) else action["action"]
            for glob, action in raw[surface].items()
        }
        for surface in SURFACES
    }


def test_formal_permission_automaton_semantics():
    # a* は単一の後続規則には含まれず、後続 2 規則の和集合には含まれる。
    assert _winning_and_overrides({"a*": "deny", "a": "ask", "a?*": "allow"}) == (
        {"a*"},
        {("a*", "a?*")},
    )
    assert _winning_and_overrides({"git *": "deny", "git": "allow"}) == (set(), {("git *", "git")})
    assert _winning_and_overrides({"a[*]": "allow", "ab": "deny"}) == (set(), set())
    assert _winning_and_overrides({"~/FILE": "allow", "/formal-home/home/file": "deny"}, True) == (
        {"~/FILE"},
        set(),
    )
    assert _normalized("~/FILE", False, path_surface=False) == "~/FILE"


def test_formal_permission_nfa_against_independent_regex():
    # 期待値側は本体のコンパイル・正規化を使わない。曖昧な正規表現生成も避け、一対ずつ明記する。
    cases = (
        ("*", r".*"),
        ("a", r"a"),
        ("ab", r"ab"),
        ("?b", r".b"),
        ("*a*", r".*a.*"),
        ("a?*", r"a..*"),
        ("a *", r"a(?: .*)?"),
        ("*/a*", r".*/a.*"),
        ("*? *b", r".*. .*b"),
        ("b/*a *", r"b/.*a(?: .*)?"),
    )
    patterns, expressions = zip(*cases, strict=True)
    regexes = tuple(re.compile(expr, re.DOTALL).fullmatch for expr in expressions)
    initial, bits, _, literal, closure, wildcard_step = _automaton(patterns)
    alphabet = "ab/ x"  # x はどの glob にもリテラルとして出ない同値クラス。
    signatures = set()
    count = 0
    stack = [("", initial)]
    while stack:
        text, states = stack.pop()
        oracle = tuple(bool(match(text)) for match in regexes)
        assert tuple(bool(states & bit) for bit in bits) == oracle, (text, oracle)
        signatures.add(oracle)
        count += 1
        if len(text) < 7:
            wild = wildcard_step(states)
            stack.extend(
                (text + ch, closure(wild | ((states & literal.get(ch, 0)) << 1))) for ch in alphabet
            )
    assert count == sum(len(alphabet) ** i for i in range(8)) == 97_656
    assert len(signatures) > 10

    # 枝刈りの有無の比較に加え、全入力の独立オラクルが観測した受理集合にも一致させる。
    for a, b, c, d in product(range(len(patterns)), repeat=4):
        required, blockers = (patterns[a], patterns[b]), (patterns[c], patterns[d])
        masks, exact = _match_classes(required, blockers)
        expected = {
            masks[0] * sig[c] + masks[1] * sig[d] for sig in signatures if sig[a] and sig[b]
        }
        pruned = _match_classes(required, blockers, find_uncovered=True)[1]
        assert exact == expected and (0 in pruned) == (0 in expected), (
            required,
            blockers,
            expected,
            exact,
        )


def _assert_canaries(check, mutants):
    """壊した版ごとに、予定した違反 (見出しと対象) で落ちることを確かめる。"""
    for name, (violation, mutant) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            check(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")


def test_formal_permission_reachability_and_canary():
    policy = _read_policy()

    def spec(candidate):
        for surface, rules in candidate.items():
            for folded in (False,) if surface == "bash" else (False, True):
                _assert_live(surface, rules, folded=folded)

    assert len(policy["bash"]) > 1 and len(policy["path"]) > 1
    spec(policy)
    mutant = {**policy, "bash": {"git push --force": "deny", **policy["bash"]}}
    _assert_canaries(
        spec, {"後続の deny に完全包含される規則": (r"到達不能規則.*git push --force", mutant)}
    )


def test_formal_permission_command_boundary_and_canary():
    rules = _read_policy()["bash"]
    assert rules["chezmoi apply --dry-run"] == "allow"
    _assert_command_boundary(rules)
    _assert_canaries(
        _assert_command_boundary,
        {
            "人間専用コマンドの allow": (
                r"人間専用コマンドを allow.*chezmoi apply",
                {**rules, "chezmoi apply": "allow"},
            )
        },
    )


def _assert_unapproved_allow_canary(name, surface, added, restricted):
    """実規則に allow を末尾追加し、例外表を変えずに未承認の緩和として落ちることを確かめる。"""
    rules = _read_policy()[surface]
    assert rules[restricted] != "allow" and added not in rules
    mutant = {**rules, added: "allow"}
    _, overrides = _winning_and_overrides(mutant, path_surface=surface != "bash")
    allowed = ALLOW_EXCEPTIONS[surface]
    unapproved = overrides - allowed
    assert (restricted, added) in unapproved, unapproved
    assert {allow for _, allow in unapproved} == {added}, unapproved
    assert not allowed - overrides, allowed - overrides
    violation = rf"緩和規則', '{surface}'.*'未承認件数', [1-9]"
    _assert_canaries(lambda p: _assert_allowed_exceptions(surface, p), {name: (violation, mutant)})


def test_formal_permission_allowlist_canary():
    rules = _read_policy()["external_directory"]
    assert rules["*"] == "ask" and rules["/tmp/*"] == "allow"
    _assert_allowed_exceptions("external_directory", rules)
    _assert_unapproved_allow_canary(
        "未承認の外部パスを allow", "external_directory", "/formal-canary/*", "*"
    )


def test_formal_permission_bash_allowlist_canary():
    # 正常系 (未承認の緩和が無いこと) は test_formal_permission_no_unapproved_overrides[bash]。
    # 旧「架空の制限コマンドに許可を足す」(架空 2 規則) は、実規則の deny と交差する allow に置き換えた。
    assert _read_policy()["bash"]["git push*"] == "deny"
    _assert_unapproved_allow_canary(
        "実規則の deny を緩める allow を足す", "bash", "git push formal-canary", "git push*"
    )


def test_formal_permission_t3_reblock_and_canaries():
    rules = _read_policy()["path"]
    deny = T3_SECRET_ROOT + "*.pem"
    assert deny in rules and "*.env.example" in rules
    _assert_t3_reblocks_public_suffixes(rules)
    without = {pattern: action for pattern, action in rules.items() if pattern != deny}
    _assert_canaries(
        _assert_t3_reblocks_public_suffixes,
        {
            "再遮断を削る": (r"秘密ルートの再遮断', 'pem'", without),
            "再遮断を先頭へ移す": (r"再遮断の順序', 'pem'", {deny: rules[deny], **without}),
        },
    )


def test_formal_permission_t3_bin_deny_is_disjoint_from_public_suffixes():
    # 非交差なら deny の位置に依存しない。実 HOME の規則の存在も独立に固定する。
    rules = _read_policy()["path"]
    assert rules.get(T3_SECRET_ROOT + "*.bin") == "deny"
    for folded in (False, True):
        assert all(
            not _pair_relation("*.bin", _normalized(pattern, folded))[0]
            for pattern in PUBLIC_PATH_RULES
        )


def test_formal_permission_git_guard_priority_and_canaries():
    rules = _read_policy()["bash"]
    guard = "git -C * commit *--no-verify*"
    other = {pattern: action for pattern, action in rules.items() if pattern != guard}
    config_deny = "git -C * config *worktree remove*"
    reordered = {}
    for pattern, action in rules.items():
        if pattern == GIT_ASK_AFTER_ALLOW[0]:
            reordered[config_deny] = rules[config_deny]
        if pattern != config_deny:
            reordered[pattern] = action
    assert rules[guard] == "deny" and rules["git -C * config --get *"] == "allow"
    _assert_git_guard_priority(rules)
    mutants = {
        "拒否が許可より先行する": (
            r"Git deny の優先.*commit \*--no-verify\*",
            {guard: rules[guard], **other},
        ),
        "設定変更の拒否を ask より前へ戻す": (
            r"Git deny の優先.*config \*worktree remove\*",
            reordered,
        ),
        "直接の push の拒否を削る": (
            "直接の push を拒否",
            {p: a for p, a in rules.items() if p != "git push*"},
        ),
    }
    assert len(mutants) == 3
    _assert_canaries(_assert_git_guard_priority, mutants)


@pytest.mark.parametrize("surface", SURFACES)
def test_formal_permission_no_unapproved_overrides(surface):
    rules = _read_policy()[surface]
    for folded in (False,) if surface == "bash" else (False, True):
        _assert_allowed_exceptions(surface, rules, folded=folded)
