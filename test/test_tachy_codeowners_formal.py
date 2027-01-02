"""tachy の CODEOWNERS 照合と設定の非弱体化を、独立仕様で検査する。

[保証済み範囲] {a,b,/,.,*,?} の長さ 4 以下のパターンと有効パス、および再帰 glob の深さ 4 の代表入力。
照合単体の大小文字折り畳み、最終行・所有者なし・すり抜けの合成、非対応構文とコメント、
設定の全 36 行と遷移、付加軸単独の順序を検査する。
[未保証の境界] 任意長・Unicode の照合、GitHub サーバーとの完全同値、TOML 読み込みと forge との結合。
"""

from __future__ import annotations

import re
import sys
from dataclasses import replace
from itertools import product
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[1] / "home/dot_agents/skills"
sys.path.insert(0, str(SKILLS / "ai-pr-pipeline/scripts"))
from tachy import codeowners, config, pipeline  # noqa: E402
from tachy.common import FlowError  # noqa: E402


def _strings(alphabet, depth):
    return (
        "".join(chars)
        for length in range(1, depth + 1)
        for chars in product(alphabet, repeat=length)
    )


def _glob(pattern, value):
    """全消費で一致。正規表現ではなく、ワイルドカードが消費する長さを列挙する。"""
    if not pattern:
        return not value
    if pattern.startswith("**/"):
        return _glob(pattern[3:], value) or any(
            ch == "/" and _glob(pattern[3:], value[i + 1 :]) for i, ch in enumerate(value)
        )
    if pattern.startswith("**"):
        return any(_glob(pattern[2:], value[i:]) for i in range(len(value) + 1))
    first, rest = pattern[0], pattern[1:]
    if first == "*":
        return any(_glob(rest, value[i:]) for i in range(len(value.partition("/")[0]) + 1))
    return (
        bool(value)
        and (value[0] != "/" if first == "?" else first == value[0])
        and _glob(rest, value[1:])
    )


def _oracle(pattern, path):
    body = pattern.strip("/")
    parts = path.split("/")
    starts = (0,) if pattern.startswith("/") or "/" in body else range(len(parts))
    last = body.rsplit("/", 1)[-1]
    if pattern.endswith("/"):
        ends = range(1, len(parts))
    elif last == "**" or set(last).isdisjoint("*?"):
        ends = range(1, len(parts) + 1)
    else:
        ends = (len(parts),)
    return any(_glob(body, "/".join(parts[i:j])) for i in starts for j in ends if i < j)


def _check_globs(compile_glob):
    # 開始位置・末尾・再帰と大文字小文字の代表例を先に置き、変異は少ない照合で落とす。
    cases = (
        ("a/*", "a/b/a", False),
        ("/a", "b/a", False),
        ("a/", "a", False),
        ("a/**/b", "a/b", True),
        ("a/**/b", "a/a/a/b", True),
        ("a/**", "a/a/a/b", True),
        ("a/?", "a/b", True),
        ("a/?", "a/bb", False),
        (".a", ".b", False),
        ("a/", "a/b", True),
        ("a/", "b/a/a/b", True),
    )
    for pattern, path, expected in cases:
        assert _oracle(pattern, path) is expected, (pattern, path)
        assert bool(compile_glob(pattern, 0).match(path)) is expected, (
            "照合の不一致",
            pattern,
            path,
        )
        assert (
            compile_glob(pattern, re.IGNORECASE).match(path.upper()) is not None or not expected
        ), (
            "大小文字折り畳みの不一致",
            pattern,
            path,
        )

    pats = tuple(p for p in _strings("ab/.*?", 4) if p.strip("/"))
    paths = tuple(
        p
        for p in _strings("ab/.*?", 4)
        if all(part not in {"", ".", ".."} for part in p.split("/"))
    )
    assert len(pats) == 1550 and len(paths) > 700
    upper_paths = tuple(p.upper() for p in paths)
    for pattern in pats:
        cased = compile_glob(pattern, 0).match
        folded = compile_glob(pattern, re.IGNORECASE).match
        for path, upper in zip(paths, upper_paths, strict=True):
            expected = _oracle(pattern, path)
            assert bool(cased(path)) == expected, (pattern, path, expected)
            assert bool(folded(path)) == bool(folded(upper)) == expected, (
                pattern,
                path,
                upper,
                expected,
            )
            assert cased(upper) is None or folded(upper) is not None, (pattern, upper)


def test_formal_codeowners_globs():
    assert codeowners._compile("a/**/b", 0).match("a/b")
    _check_globs(codeowners._compile)
    # 壊した版ごとに、破れるはずの照合 (見出しと代表例) を対にする。
    mutants = {
        "単一 star が階層を越える": (
            r"照合の不一致', 'a/\*', 'a/b/a'",
            lambda p, flags: codeowners._compile(p.replace("/*", "/**"), flags),
        ),
        "根への固定を外す": (
            r"照合の不一致', '/a', 'b/a'",
            lambda p, flags: codeowners._compile(p.lstrip("/"), flags),
        ),
        "大小文字を折り畳まない": (
            r"大小文字折り畳みの不一致', 'a/\*\*/b', 'a/b'",
            lambda p, _flags: codeowners._compile(p, 0),
        ),
    }
    assert len(mutants) == 3
    for name, (violation, mutant) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            _check_globs(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")


def test_formal_codeowners_last_match():
    # owner なしは一致しない規則ではない。大小文字単調性は個々の照合であり、規則列の所有者集合ではない。
    rules = ("a/ @base", "/a/b", "/a/b @last", "/A/b")
    paths = ("a/b", "a/a", "A/b", "b/a/b")
    for selected in product(rules, repeat=3):
        text = "\n".join(selected)
        assert codeowners.owned_paths(text, paths) == {
            path: tuple(
                next(
                    (
                        rule.split()[1:]
                        for rule in reversed(selected)
                        if _oracle(rule.split()[0], path)
                    ),
                    (),
                )
            )
            for path in paths
        }, (selected, paths)


def _check_classification(classify):
    rules = (
        ("a/", ("@base", "@peer")),
        ("/a/b", ()),
        ("/A/b", ("@other",)),
        ("/b/a", ("@base",)),
    )
    paths = ("a/b", "a/B", "A/b", "A/B", "b/a", "a/a", "b/a/b", "b/b")
    reached = set()
    for selected in product(rules, repeat=3):
        for comments in (False, True):
            lines = ["# header", ""] if comments else []
            lines += [
                " ".join((glob, *owners)) + ("   # @comment" if comments else "")
                for glob, owners in selected
            ]

            def last(path, *, folded, selected=selected):
                matches = [
                    owners
                    for glob, owners in selected
                    if (_oracle(glob.lower(), path.lower()) if folded else _oracle(glob, path))
                ]
                return bool(matches and matches[-1])

            protected = tuple(path for path in sorted(paths) if last(path, folded=False))
            evasion = tuple(
                path for path in sorted(set(paths) - set(protected)) if last(path, folded=True)
            )
            observed = classify("\n".join(lines), (*paths, paths[0]))
            assert observed.protected == protected, (
                "保護対象の不一致",
                observed.protected,
                protected,
                selected,
                comments,
            )
            assert observed.case_evasion == evasion, (
                "すり抜け候補の不一致",
                observed.case_evasion,
                evasion,
                selected,
                comments,
            )
            if protected:
                reached.add("protected")
            if evasion:
                reached.add("evasion")
            if len(protected) + len(evasion) < len(paths):
                reached.add("unowned")
    assert reached == {"protected", "evasion", "unowned"}


def _classify(text, paths):
    return codeowners.classify(codeowners.parse_codeowners(text), paths)


def test_formal_codeowners_classification_and_canary():
    assert _classify("/a/b @base # @comment", ("A/b",)).case_evasion == ("A/b",)
    _check_classification(_classify)
    mutants = {
        "すり抜け候補を捨てる": (
            r"すり抜け候補の不一致', \(\), \(",
            lambda text, paths: replace(_classify(text, paths), case_evasion=()),
        ),
        "所有者なしを無視する": (
            "保護対象の不一致",
            lambda text, paths: codeowners.classify(
                [rule for rule in codeowners.parse_codeowners(text) if rule.owners],
                paths,
            ),
        ),
    }
    assert len(mutants) == 2
    # 壊した向きを代表入力で固定する（検出の取りこぼしと、所有者なしの行を無視した過剰な保護）。
    assert mutants["すり抜け候補を捨てる"][1]("/a/b @base", ("A/b",)).case_evasion == ()
    assert _classify("a/ @base\n/a/b", ("a/b",)).protected == ()
    assert mutants["所有者なしを無視する"][1]("a/ @base\n/a/b", ("a/b",)).protected == ("a/b",)
    for name, (violation, mutant) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            _check_classification(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")


@pytest.mark.parametrize("invalid", ("!a", "a[b", "a]b", r"a\b", r"\#a", "/"))
def test_formal_codeowners_parser_rejects_non_supported_syntax(invalid):
    valid = ("# hello", "/a/b @base", "/b/a @peer # コメント内の ! [ ] \\ は無視")
    assert tuple(rule.owners for rule in codeowners.parse_codeowners("\n".join(valid))) == (
        ("@base",),
        ("@peer",),
    )
    for i, owner in product(range(len(valid) + 1), ("", " @other")):
        with pytest.raises(FlowError):
            codeowners.parse_codeowners("\n".join((*valid[:i], invalid + owner, *valid[i:])))


TIERS = ("fast", "checked", "strict")
GATES = ("none", "three-color", "codeowners")
AUTH = ("user", "github-app")
ROWS = tuple(product(TIERS, GATES, AUTH, (False, True)))
# 設定の契約: fast は peer なし、checked は 3 色、strict は App + CODEOWNERS で peer なし。
VALID = {
    *(("fast", gate, auth, False) for gate, auth in product(GATES, AUTH)),
    *(("checked", "three-color", auth, peer) for auth, peer in product(AUTH, (False, True))),
    ("strict", "codeowners", "github-app", False),
}


def _cfg(row):
    tier, gate, auth, peer = row
    return config.TachyConfig(
        tier=tier,
        base_branch=None,
        auto_merge=False,
        require_peer_review=peer,
        gate=gate,
        auth_mode=auth,
        app_config=None,
        app_pem=None,
        token_path=None,
        source="repo",
    )


def _obligations(cfg):
    """強い設定は弱い設定の義務をすべて残す。診断の文章ではなく違反の有無と件数を照合する。"""
    return {
        "tier": set(TIERS[: TIERS.index(cfg.tier) + 1]),
        "gate": set(GATES[: GATES.index(cfg.gate) + 1]),
        "auth_mode": {"app"} if cfg.auth_mode == "github-app" else set(),
        "require_peer_review": {"peer"} if cfg.require_peer_review else set(),
        "ci_policy": {"disabled": set(), "auto": {"auto"}, "required": {"auto", "required"}}[
            cfg.ci_policy
        ],
        "auto_merge": set() if cfg.auto_merge else {"manual"},
        "branch_prefix": {cfg.branch_prefix} if cfg.branch_prefix else set(),
        "app_profile": {cfg.app_profile} if cfg.app_profile else set(),
    }


def _check_config(implementations):
    check, weakening = implementations
    accepted = set()
    for row in ROWS:
        try:
            check("形式検証", *row)
        except FlowError:
            continue
        accepted.add(row)
    assert accepted == VALID, ("設定の受理の不一致", accepted - VALID, VALID - accepted)
    assert len(ROWS) == 36 and len(VALID) == 11

    configs = tuple(map(_cfg, ROWS))
    optional = {
        "ci_policy": ("disabled", "auto", "required"),
        "auto_merge": (False, True),
        "branch_prefix": (None, "ai/", "test/"),
        "app_profile": (None, "app-a", "app-b"),
    }
    scopes = (
        configs,
        *(
            tuple(replace(_cfg(row), **{field: val}) for val in values)
            for row in ROWS
            if row in VALID
            for field, values in optional.items()
        ),
    )
    for scope in scopes:
        ge = {x: set() for x in scope}  # base -> 非弱体化で到達する先
        for base, current in product(scope, repeat=2):
            required = _obligations(base)
            retained = _obligations(current)
            expected = {field for field in required if required[field] - retained[field]}
            reasons = weakening(current, base)
            assert len(reasons) == len(expected), (
                "非弱体化の違反数の不一致",
                expected,
                reasons,
                base,
                current,
            )
            if not reasons:
                ge[base].add(current)
        for base, successors in ge.items():
            assert base in successors, ("反射律", base)
            for intermediate in successors:
                assert ge[intermediate] <= successors, ("推移律", base, intermediate)


def test_formal_tachy_config():
    assert pipeline.weakening(_cfg(ROWS[0]), _cfg(("strict", "codeowners", "github-app", False)))
    _check_config((config.check_invariants, pipeline.weakening))
    mutants = {
        "無効な行もすべて許す": (
            r"設定の受理の不一致', \{.*, set\(\)\)",  # 誤受理だけで、誤拒否は無い
            (lambda *_args: None, pipeline.weakening),
        ),
        "peer が外れても検出しない": (
            r"非弱体化の違反数の不一致', \{'require_peer_review'\}, \[\]",
            (
                config.check_invariants,
                lambda current, base: pipeline.weakening(
                    replace(current, require_peer_review=base.require_peer_review), base
                ),
            ),
        ),
    }
    assert len(mutants) == 2
    for name, (violation, mutant) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            _check_config(mutant)
            pytest.fail(f"壊した版が検査を通過した: {name}")
