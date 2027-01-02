"""chezmoi 配備境界を、隔離した実 chezmoi と独立した配備仕様で照合する。

[保証済み範囲] 336 プロファイルで追跡済み source の配備と明示削除の非衝突、個人用・仕事用・
T3・Windows の配備境界を検査。OS/WSL、headless（明示と raspi 由来）、no-sudo は代表パスの
独立表に照合し、全 distinct ignore 出力を実 chezmoi managed に照合する。
[未保証の境界] 実機判定・Bitwarden の個別ファイルの初回展開と解錠、外部取得先や submodule 内容、
実機パス上の symlink と apply。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from itertools import product
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / "home"
IGNORE = HOME / ".chezmoiignore.tmpl"
REMOVE = HOME / ".chezmoiremove"

WORK_EXCLUDED = (
    ".config/agents/websearch",
    ".config/agents/xsearch",
    ".agents/skills/imozuru",
    ".codex",
    ".gemini",
)
USERNAME_EXCLUDED = (
    ".config/git/user",
    ".config/sops/age/keys.txt",
    ".config/dotfiles-ai",
    ".config/powershell/modules/PersonalShell",
    ".agents/skills/imozuru/scripts/fetch_youtube.py",
    ".vscode-server",
)
FIRST_DEPLOY = (
    ".config/git/user",
    ".config/sops/age/keys.txt",
    ".config/dotfiles-ai/app.json",
    ".config/dotfiles-ai/app.pem",
)
WIN_RESTORED = {
    ".config/agents",
    ".config/agents/agentcore_websearch_mcp.py",
    ".config/agents/env_check.py",
    ".config/git",
    ".config/git/hooks",
    ".config/mise",
    ".config/mise/config.toml",
    ".config/powershell",
}


@dataclass(frozen=True)
class Profile:
    os: str
    wsl: bool
    work: bool
    personal_name: bool
    headless: bool | None
    raspi: bool
    no_sudo: bool
    claude: bool
    first_deploy: str


def _profiles():
    deploy = ("locked", "first", "existing")
    # WSL と非 Linux は ignore の headless 分岐を使わない。Linux では明示値と raspi 由来を区別。
    platforms = (
        *(
            ("linux", False, headless, raspi, no_sudo)
            for headless, raspi, no_sudo in product((False, True), repeat=3)
        ),
        *(("linux", True, False, False, no_sudo) for no_sudo in (False, True)),
        ("linux", False, None, True, False),
        ("linux", False, None, True, True),
        ("darwin", False, False, False, False),
        ("windows", False, False, False, False),
    )
    return [
        Profile(os_name, wsl, work, name, headless, raspi, no_sudo, claude, first)
        for (os_name, wsl, headless, raspi, no_sudo), work, name, claude, first in product(
            platforms, (False, True), (False, True), (False, True), deploy
        )
    ]


def _lines(text):
    return tuple(
        line for line in (raw.partition("#")[0].strip() for raw in text.splitlines()) if line
    )


def _under(path, prefix):
    return path == prefix or path.startswith(prefix + "/")


@pytest.fixture(scope="module")
def deploy_model(tmp_path_factory):
    exe = shutil.which("chezmoi")
    assert exe, "配備境界の照合には CI と同じ chezmoi が必要"
    root = tmp_path_factory.mktemp("deploy-formal")
    source, dest = root / "source", root / "dest"
    dest.mkdir()
    root_config = root / "chezmoi.toml"
    root_config.touch()
    args = [
        exe,
        "-S",
        str(source),
        "-D",
        str(dest),
        "-c",
        str(root_config),
        "--refresh-externals=never",
        "--no-tty",
    ]
    raw_entries = (
        subprocess.check_output(["git", "ls-files", "-sz", "--", "home/"], cwd=ROOT)
        .decode()
        .split("\0")
    )
    for entry in filter(None, raw_entries):
        metadata, raw = entry.split("\t", 1)
        rel = Path(raw).relative_to("home")
        if (
            metadata.startswith("160000 ")
            or rel.name.startswith(".chezmoi")
            or rel.parts[0] == ".chezmoitemplates"
        ):
            continue
        candidate = source / rel
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.touch()
    # 実データは複製しない。テンプレートの分岐に必要な共有判定だけをコピーする。
    templates = source / ".chezmoitemplates"
    templates.mkdir()
    for name in ("is-work", "is-headless", "is-raspi", "no-sudo"):
        shutil.copyfile(HOME / ".chezmoitemplates" / name, templates / name)
    empty = root / "fresh"
    existing = root / "existing"
    empty.mkdir()
    for name in (*FIRST_DEPLOY, ".t3/userdata/settings.json"):
        file = existing / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    no_cli, with_cli = root / "no-cli", root / "with-cli"
    no_cli.mkdir()
    with_cli.mkdir()
    claude = with_cli / ("claude.exe" if os.name == "nt" else "claude")
    claude.touch(mode=0o755)  # lookPath の検査だけ。起動しない。

    profiles = _profiles()
    rendered = {}
    for has_cli, unlocked in product((False, True), repeat=2):
        group = [
            p for p in profiles if p.claude == has_cli and (p.first_deploy != "locked") == unlocked
        ]
        contexts = []
        for p in group:
            data = {
                "work": p.work,
                "is_raspi": p.raspi,
                "no_sudo": p.no_sudo,
                "chezmoi": {
                    "os": p.os,
                    "username": "applejxd" if p.personal_name else "tester",
                    "kernel": {"osrelease": "microsoft" if p.wsl else "native"},
                    "homeDir": str(existing if p.first_deploy == "existing" else empty),
                },
            }
            if p.headless is not None:
                data["headless"] = p.headless
            contexts.append(data)
        env = {
            **os.environ,
            "PATH": str(with_cli if has_cli else no_cli),
            "BW_SESSION": "dummy" if unlocked else "",
        }
        env.pop("CHEZMOI_HEADLESS", None)
        template = (
            "{{ range " + json.dumps(json.dumps(contexts)) + ' | fromJson }}{{ printf "%c" 30 }}'
        )
        template += IGNORE.read_text(encoding="utf-8") + "{{ end }}"
        result = subprocess.run(
            [*args, "execute-template"],
            input=template,
            env=env,
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=15,
        )
        before, *outputs = result.stdout.split("\x1e")
        assert not before.strip()
        rendered.update(zip(group, map(_lines, outputs), strict=True))
    assert len(rendered) == len(profiles) == 336

    # 各プロセスへ別々の ignore をデータとして渡し、隔離 source の同一ファイルを同時に書き換えない。
    (source / ".chezmoiignore.tmpl").write_text(
        '{{ if hasKey . "formalIgnore" }}{{ .formalIgnore }}{{ end }}\n', encoding="utf-8"
    )

    def real_managed(patterns, kinds="dirs,files,symlinks,scripts"):
        # 削除規則を混ぜる前の集合。処理済みの remove を観測して衝突判定を空虚にしない。
        payload = json.dumps({"formalIgnore": "\n".join(patterns)})
        result = subprocess.run(
            [*args, "--override-data", payload, "managed", f"--include={kinds}", "-0"],
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=15,
        )
        return frozenset(
            path.replace("\\", "/").rstrip("/") for path in result.stdout.split("\0") if path
        )

    source_paths = real_managed(())
    dirs = real_managed((), "dirs")

    @cache
    def matching(pattern):
        # この台帳の doublestar の部分集合: 区切りを跨ぐのは独立成分 ** だけ。
        assert not set(pattern) & set("?[]{}\\"), ("未知の ignore 書式", pattern)
        regex = []
        parts = pattern.split("/")
        for i, part in enumerate(parts):
            if part == "**":
                regex.append("(?:[^/]+/)*" if i < len(parts) - 1 else ".*")
            else:
                assert "**" not in part, ("未知の doublestar 書式", pattern)
                regex.append(
                    re.escape(part).replace(r"\*", "[^/]*") + ("/" if i < len(parts) - 1 else "")
                )
        match = re.compile("".join(regex)).fullmatch
        return {
            p
            for p in source_paths
            if match(p) or (p in dirs and pattern.endswith("/") and p == pattern[:-1])
        }

    parents = {p: {parent.as_posix() for parent in Path(p).parents} & dirs for p in source_paths}

    @cache
    def managed(patterns):
        included = set().union(*(matching(p[1:]) for p in patterns if p.startswith("!")))
        excluded = set().union(*(matching(p) for p in patterns if not p.startswith("!")))
        ignored = excluded - included
        return frozenset(p for p in source_paths - ignored if not parents[p] & ignored)

    # 同じ ignore 出力は一度だけ、異なる出力は全件とも実物と突き合わせる。
    distinct = sorted(set(rendered.values()))
    with ThreadPoolExecutor(max_workers=4) as executor:
        for patterns, expected in zip(distinct, executor.map(real_managed, distinct), strict=True):
            got = managed(patterns)
            if got != expected:
                profile = next(p for p, rules in rendered.items() if rules == patterns)
                pytest.fail(
                    f"独立評価器の差分: {profile}, 余分={sorted(got - expected)}, 不足={sorted(expected - got)}"
                )

    logging.getLogger(__name__).info(
        "chezmoi managed との照合: %d プロファイル・%d distinct", len(rendered), len(distinct)
    )
    return rendered, managed


def _platform_contract(p):
    """docs/spec/platform-raspberry-pi.md と docs/spec/development.md の代表パス判定。"""
    linux = p.os == "linux"
    unix = p.os != "windows"
    native = linux and not p.wsl
    headless = native and (p.raspi if p.headless is None else p.headless)
    scripts = ".chezmoiscripts/100_linux/"
    return {
        ".local/bin/tachy.cmd": not unix,
        ".zshrc": unix,
        ".config/shell/osxenv.sh": p.os == "darwin",
        ".local/bin/pib-shell": linux,
        # macOS では未使用のまま配布する既知仕様。see docs/research/repository-modularity.md
        ".config/shell/wslenv.sh": p.wsl or p.os == "darwin",
        ".config/i3/config": unix and not headless,
        scripts + "110_native/111_microsoft.sh": native and not headless and not p.no_sudo,
        scripts + "120_wsl.sh": p.wsl and not p.no_sudo,
        **{
            scripts + name: linux and not p.no_sudo
            for name in ("121_ubuntu.sh", "123_tailscale.sh", "130_shell.sh")
        },
    }


def _assert_boundaries(removals, model):
    rendered, observe = model
    # 現行 remove は全行リテラル。将来 glob を足した場合は黙って文字列扱いせず検査を更新する。
    assert removals and not any(set(path) & set("*?[]{}") or "{{" in path for path in removals), (
        removals
    )
    source = observe(())
    assert len(source) > 500 and ".vimrc" in source
    removed = {path for path in source if any(_under(path, remove) for remove in removals)}
    personal = {
        path for path in source if any(_under(path, prefix) for prefix in USERNAME_EXCLUDED)
    }
    home_only = {path for path in source if any(_under(path, prefix) for prefix in WORK_EXCLUDED)}
    for profile, patterns in rendered.items():
        managed = observe(patterns)
        assert ".vimrc" in managed, ("通常配備の witness", profile)
        # ディレクトリの再帰削除も衝突扱い。宛先に全候補が存在する最悪条件を検査する。
        assert not managed & removed, (
            "remove と managed の衝突",
            profile,
            sorted(managed & removed),
        )
        excluded = (home_only if profile.work else set()) | (
            set() if profile.personal_name else personal
        )
        assert not managed & excluded, ("個人専用の配備", profile, sorted(managed & excluded))
        assert not (
            profile.os == "darwin"
            and any(_under(p, ".codex") or _under(p, ".gemini") for p in managed)
        ), (
            "darwin の CLI 除外",
            profile,
        )
        for path, should_deploy in _platform_contract(profile).items():
            assert path in source and (path in managed) is should_deploy, (
                "OS とプロファイルの配備",
                profile,
                path,
                should_deploy,
            )
        assert (".claude.json" in managed) is (profile.work and profile.claude), (
            "Claude の分岐",
            profile,
        )
        assert (".t3/userdata/settings.json" in managed) is (profile.first_deploy == "existing"), (
            "T3 の既存判定",
            profile,
        )

        for rule in patterns:
            if not rule.startswith("!"):
                continue
            target = rule[1:].removesuffix("/**").rstrip("/")
            assert not set(target) & set("*?[]{}"), ("未知の戻し書式", rule)
            restored = {
                path
                for path in source
                if (_under(path, target) if rule.endswith("/**") else path == target)
            }
            assert restored <= managed, (
                "戻しが打ち消された",
                profile,
                rule,
                sorted(restored - managed),
            )
        if profile.os == "windows":
            assert managed >= WIN_RESTORED, ("Windows の配備戻し", profile, WIN_RESTORED - managed)
            # 削除専用の戻しであり、現在は source が無いこと自体が正しい。
            assert "!.config/ai-pr/" in patterns and ".config/ai-pr" in removals


def test_formal_chezmoi_deploy_boundaries_and_canaries(deploy_model):
    removals = _lines(REMOVE.read_text(encoding="utf-8"))
    rendered, observe = deploy_model

    def change_profile(select, mutate):
        chosen = next(p for p in rendered if select(p))
        changed = mutate(rendered[chosen])
        assert changed != rendered[chosen], chosen
        return removals, ({**rendered, chosen: changed}, observe)

    native = Profile("linux", False, False, False, False, False, False, True, "locked")
    windows = Profile("windows", False, False, True, False, False, False, False, "locked")
    # 壊した版ごとに、破れるはずの契約（違反の見出しと対象パス）を対にする。
    mutants = {
        "配備対象の .vimrc を削除にも列挙": (
            r"remove と managed の衝突.*\.vimrc",
            ((*removals, ".vimrc"), deploy_model),
        ),
        "ユーザー名による個人資産の除外を外す": (
            r"個人専用の配備.*fetch_youtube\.py",
            change_profile(
                lambda p: p == native,
                lambda rules: tuple(
                    r for r in rules if r != ".agents/skills/imozuru/scripts/fetch_youtube.py"
                ),
            ),
        ),
        "仕事機への個人用検索の除外を外す": (
            r"個人専用の配備.*\.config/agents/websearch/",
            change_profile(
                lambda p: (
                    p == Profile("linux", False, True, False, False, False, False, True, "locked")
                ),
                lambda rules: tuple(
                    r for r in rules if not r.startswith(".config/agents/websearch/")
                ),
            ),
        ),
        "Claude MCP を仕事機以外へ配る": (
            "Claude の分岐",
            change_profile(
                lambda p: p == native,
                lambda rules: tuple(r for r in rules if r != ".claude.json"),
            ),
        ),
        "T3 が未導入でも userdata を作る": (
            "T3 の既存判定",
            change_profile(
                lambda p: p == native,
                lambda rules: tuple(r for r in rules if r not in {".t3", ".t3/**"}),
            ),
        ),
        "Windows の配備戻しを忘れる": (
            r"Windows の配備戻し.*\.config/mise/config\.toml",
            change_profile(
                lambda p: p == windows,
                lambda rules: (
                    *(r for r in rules if r != "!.config/mise/config.toml"),
                    ".config/mise/config.toml",
                ),
            ),
        ),
    }
    assert ".vimrc" in observe(()) and len(rendered) == 336
    _assert_boundaries(removals, deploy_model)
    assert len(mutants) == 6
    for name, (violation, cases) in mutants.items():
        with pytest.raises(AssertionError, match=violation):
            _assert_boundaries(*cases)
            pytest.fail(f"壊した版が検査を通過した: {name}")
