"""scripts/promote_main.py（dotfiles の develop → main 昇格の起動口）の単体試験。

ネットワーク・gh は呼ばず、runner と TTY 判定をモックして全 OS 共通で検証する（skip しない）。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "promote_main.py"

_spec = importlib.util.spec_from_file_location("promote_main", SCRIPT)
assert _spec is not None and _spec.loader is not None
pm = importlib.util.module_from_spec(_spec)
sys.modules["promote_main"] = pm
_spec.loader.exec_module(pm)


class FakeRunner:
    """gh の呼び出しを記録し、argv ごとに応答を返す。"""

    def __init__(self, *, compare: dict | None = None, compare_rc: int = 0, dispatch_rc: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.compare = compare if compare is not None else {"ahead_by": 0, "behind_by": 0, "commits": []}
        self.compare_rc = compare_rc
        self.dispatch_rc = dispatch_rc

    def __call__(self, argv):
        self.calls.append(list(argv))
        if "api" in argv:
            return subprocess.CompletedProcess(argv, self.compare_rc, json.dumps(self.compare), "boom" if self.compare_rc else "")
        return subprocess.CompletedProcess(argv, self.dispatch_rc, "", "denied" if self.dispatch_rc else "")

    def dispatch_calls(self) -> list[list[str]]:
        return [c for c in self.calls if "workflow" in c]


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch) -> None:
    """人間端末を模す（pytest の capture が呼び出し中に sys.stdout を差し替えるため、判定関数ごと置き換える）。"""
    monkeypatch.setattr(pm, "_is_interactive", lambda: True)
    monkeypatch.setattr(pm.shutil, "which", lambda name: "/usr/bin/gh")


def _yes(_prompt: str) -> str:
    return "applejxd/dotfiles"


def _commits(*subjects: str) -> list[dict]:
    return [{"commit": {"message": f"{s}\n\n本文"}} for s in subjects]


@pytest.mark.parametrize("stdin_tty, stdout_tty", [(False, False), (True, False), (False, True)])
def test_non_tty_is_rejected_before_any_gh_call(monkeypatch, capsys, stdin_tty, stdout_tty):
    monkeypatch.setattr(pm.sys.stdin, "isatty", lambda: stdin_tty)
    monkeypatch.setattr(pm.sys.stdout, "isatty", lambda: stdout_tty)
    monkeypatch.setattr(pm.shutil, "which", lambda name: "/usr/bin/gh")
    runner = FakeRunner()
    rc = pm.run([], runner=runner, prompt_input=_yes)
    assert rc != 0
    assert "TTY" in capsys.readouterr().err
    assert runner.calls == []


@pytest.mark.parametrize(
    "bad",
    ["../x.yml", "a/b.yml", "a\\b.yml", "..\\x.yml", "x..yml", "-x.yml", "", "promote-main", "promote main.yml", "/etc/passwd"],
)
def test_workflow_must_be_a_plain_file_name(tty, capsys, bad):
    runner = FakeRunner()
    rc = pm.run([f"--workflow={bad}"], runner=runner, prompt_input=_yes)
    assert rc != 0
    assert "--workflow" in capsys.readouterr().err
    assert runner.calls == []


@pytest.mark.parametrize("ok", ["promote-main.yml", "promote_main.yaml", "a.b-c.yml"])
def test_validate_workflow_accepts_file_names(ok):
    assert pm.validate_workflow(ok) == ok


def test_no_confirm_option_does_not_exist(tty):
    """確認の省略手段は設けない（旧 tachy promote と同じく、毎回リポジトリ名の入力確認を求める）。"""
    runner = FakeRunner()
    with pytest.raises(SystemExit) as exc:
        pm.run(["--no-confirm"], runner=runner, prompt_input=_yes)
    assert exc.value.code != 0
    assert runner.calls == []
    assert "--no-confirm" not in pm.build_parser().format_help()


def test_abbreviated_options_are_rejected(tty):
    with pytest.raises(SystemExit) as exc:
        pm.run(["--dry"], runner=FakeRunner(), prompt_input=_yes)
    assert exc.value.code != 0


def test_summarize_diff_lists_count_fast_forward_and_subjects():
    # compare API は古い順で返す。新しい側を先に最大 10 件表示し、残りは件数で示す
    subjects = [f"feat: c{i}" for i in range(12)]
    runner = FakeRunner(compare={"ahead_by": 12, "behind_by": 0, "commits": _commits(*subjects)})
    text = pm.summarize_diff("gh", runner)
    assert "+12 commits" in text
    assert "fast-forward=可" in text
    assert "- feat: c11" in text and "- feat: c2" in text
    assert "feat: c1\n" not in text + "\n" and "- feat: c0" not in text
    assert "ほか 2 件" in text
    # GH_HOST による他ホスト誤爆を防ぐため、ホストを github.com に固定して厳密に渡す
    assert runner.calls == [["gh", "api", "--hostname", "github.com", "repos/applejxd/dotfiles/compare/main...develop"]]


def test_summarize_diff_reports_non_fast_forward():
    runner = FakeRunner(compare={"ahead_by": 1, "behind_by": 2, "commits": _commits("fix: x")})
    assert "fast-forward=不可" in pm.summarize_diff("gh", runner)


def test_summarize_diff_degrades_on_api_failure_and_bad_json():
    assert "失敗" in pm.summarize_diff("gh", FakeRunner(compare_rc=1))

    def bad(argv):
        return subprocess.CompletedProcess(argv, 0, "not json", "")

    assert "解釈できません" in pm.summarize_diff("gh", bad)


def test_summarize_diff_rejects_missing_or_mistyped_fields():
    """欠落・型違いを「+0 commits / fast-forward=可」と偽表示せず、解釈不能として返す。"""
    good_commits = _commits("feat: a")
    bad_payloads = [
        {},
        {"ahead_by": 1, "behind_by": 0},  # commits 欠落
        {"ahead_by": 1, "commits": good_commits},  # behind_by 欠落
        {"behind_by": 0, "commits": good_commits},  # ahead_by 欠落
        {"ahead_by": "1", "behind_by": 0, "commits": good_commits},  # 型違い（文字列）
        {"ahead_by": 1.5, "behind_by": 0, "commits": good_commits},  # 型違い（float）
        {"ahead_by": True, "behind_by": False, "commits": good_commits},  # bool は整数として扱わない
        {"ahead_by": 1, "behind_by": 0, "commits": None},
        {"ahead_by": 1, "behind_by": 0, "commits": {"a": 1}},
        {"ahead_by": -1, "behind_by": 0, "commits": []},
        {"ahead_by": 1, "behind_by": 0, "commits": ["x"]},  # 要素が dict でない
        {"ahead_by": 1, "behind_by": 0, "commits": [{"commit": {"message": 5}}]},
        [],
    ]
    for payload in bad_payloads:
        text = pm.summarize_diff("gh", FakeRunner(compare=payload))
        assert "解釈できませんでした" in text, payload
        assert "fast-forward" not in text, payload


def test_summarize_diff_sanitizes_control_characters_and_truncates():
    evil = "feat: ok\x1b[31mRED\x1b]0;title\x07\x00\x7f\u202eevil" + "x" * 300
    runner = FakeRunner(compare={"ahead_by": 1, "behind_by": 0, "commits": [{"commit": {"message": evil + "\n\n本文"}}]})
    text = pm.summarize_diff("gh", runner)
    assert not any(ord(ch) < 0x20 and ch != "\n" for ch in text)
    assert "\x1b" not in text and "\x07" not in text and "\x7f" not in text and "\u202e" not in text
    subject_line = text.splitlines()[1]
    assert len(subject_line.removeprefix("    - ")) <= pm.MAX_SUBJECT_LEN
    assert subject_line.endswith("…")


# カテゴリ C*（Cc・Cf・Cs・Co・Cn）と Zl・Zp に属する文字。ANSI CSI / OSC は列ごと除かれる
_UNSAFE_SAMPLES = [
    "\u2028",  # Zl 行区切り
    "\u2029",  # Zp 段落区切り
    "\u2060",  # Cf Word Joiner
    "\ufeff",  # Cf BOM / ZWNBSP
    "\u200b",  # Cf ゼロ幅スペース
    "\u202e",  # Cf 右から左への上書き
    "\u2066",  # Cf 方向分離
    "\x00",
    "\x1b",
    "\x7f",
    "\x85",  # C1 NEL
    "\x84",  # C1 IND
    "\ud800",  # Cs サロゲート
    "\ue000",  # Co 私用領域
    "\u0378",  # Cn 未割当
]


def _assert_clean(text: str) -> None:
    import unicodedata

    for ch in text:
        cat = unicodedata.category(ch)
        assert not cat.startswith("C") and cat not in ("Zl", "Zp"), f"残存: U+{ord(ch):04X} ({cat}) in {text!r}"


@pytest.mark.parametrize("bad", _UNSAFE_SAMPLES)
def test_sanitize_text_removes_every_unsafe_category(bad):
    out = pm.sanitize_text(f"a{bad}b")
    _assert_clean(out)
    assert out.replace(" ", "") == "ab"


def test_sanitize_text_strips_ansi_sequences_with_parameters():
    out = pm.sanitize_text("x\x1b[31;1mRED\x1b[0m y\x1b]0;evil title\x07z\x1b]8;;http://e\x1b\\link")
    assert "31" not in out and "evil" not in out and "http" not in out
    assert out.startswith("xRED") and "link" in out
    _assert_clean(out)


def test_subject_path_removes_unicode_line_and_format_characters():
    subject = "feat: a\u2028b\u2029c\u2060d\ufeffe\x1b[31mf\x1b[0m"
    runner = FakeRunner(compare={"ahead_by": 1, "behind_by": 0, "commits": [{"commit": {"message": subject + "\n\n本文"}}]})
    text = pm.summarize_diff("gh", runner)
    _assert_clean(text.replace("\n", ""))
    assert len(text.splitlines()) == 2, "件名内の U+2028/2029 で行が増えない"
    assert "[31m" not in text


def test_subject_cut_uses_git_newline_only_and_keeps_text_around_u2028():
    """件名の切り出しは `\\n` だけ。U+2028/2029 の前後の可視文字は同じ表示行に残る（splitlines() だと後半が落ちる）。"""
    for sep in ("\u2028", "\u2029"):
        runner = FakeRunner(
            compare={"ahead_by": 1, "behind_by": 0, "commits": [{"commit": {"message": f"before{sep}after\r\n\n本文"}}]}
        )
        text = pm.summarize_diff("gh", runner)
        assert text.splitlines()[1] == "    - before after", text
        assert "本文" not in text


def test_stderr_path_removes_unicode_line_and_format_characters():
    stderr = "boom\u2028x\u2029y\u2060z\ufeffw\x1b[31mred\x1b[0m"

    def bad(argv):
        return subprocess.CompletedProcess(argv, 1, "", stderr)

    out = pm.summarize_diff("gh", bad)
    _assert_clean(out)
    assert "[31m" not in out
    with pytest.raises(pm.PromoteError) as exc:
        pm.dispatch_workflow("gh", "promote-main.yml", False, bad)
    _assert_clean(str(exc.value))
    assert "[31m" not in str(exc.value)


def test_sanitize_text_keeps_plain_japanese_and_short_text():
    assert pm.sanitize_text("fix(promote): 件名は日本語でもそのまま") == "fix(promote): 件名は日本語でもそのまま"
    assert pm.sanitize_text("a\tb\nc") == "a b c"


def test_gh_stderr_is_sanitized_on_failure():
    def bad(argv):
        return subprocess.CompletedProcess(argv, 1, "", "boom\x1b[2Jclear")

    assert "\x1b" not in pm.summarize_diff("gh", bad)
    with pytest.raises(pm.PromoteError) as exc:
        pm.dispatch_workflow("gh", "promote-main.yml", False, bad)
    assert "\x1b" not in str(exc.value)


def test_dispatch_workflow_production_and_dry_run():
    r1 = FakeRunner()
    res = pm.dispatch_workflow("gh", "promote-main.yml", False, r1)
    assert r1.calls == [
        ["gh", "workflow", "run", "promote-main.yml", "-R", "github.com/applejxd/dotfiles", "--ref", "develop", "-f", "dry_run=false"]
    ]
    assert res["dispatched"] is True and res["dry_run"] is False and res["repo"] == "github.com/applejxd/dotfiles"
    r2 = FakeRunner()
    res = pm.dispatch_workflow("gh", "promote-main.yml", True, r2)
    assert r2.calls[0][-1] == "dry_run=true"
    assert res["dry_run"] is True


def test_dispatch_failure_raises():
    with pytest.raises(pm.PromoteError, match="失敗"):
        pm.dispatch_workflow("gh", "promote-main.yml", False, FakeRunner(dispatch_rc=1))


def test_run_dry_run_requires_confirmation_then_dispatches_once(tty, capsys):
    runner = FakeRunner(compare={"ahead_by": 1, "behind_by": 0, "commits": _commits("feat: a")})
    prompts: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return "applejxd/dotfiles"

    rc = pm.run(["--dry-run"], runner=runner, prompt_input=answer)
    assert len(prompts) == 1, "dry-run でも確認は必須"
    out = capsys.readouterr().out
    assert rc == 0
    assert "dry_run=true" in out and "feat: a" in out
    assert len(runner.dispatch_calls()) == 1
    assert runner.dispatch_calls()[0][-1] == "dry_run=true"


def test_run_production_requires_confirmation_and_dispatches(tty, capsys):
    runner = FakeRunner()
    prompts: list[str] = []

    def answer(prompt: str) -> str:
        prompts.append(prompt)
        return "applejxd/dotfiles"

    rc = pm.run([], runner=runner, prompt_input=answer)
    assert rc == 0
    assert prompts and "applejxd/dotfiles" in prompts[0]
    assert runner.dispatch_calls()[0][-1] == "dry_run=false"
    out = capsys.readouterr().out
    assert json.loads(out[out.index("{\n") :])["dispatched"] is True


def test_run_cancelled_when_confirmation_mismatches(tty, capsys):
    runner = FakeRunner()
    rc = pm.run([], runner=runner, prompt_input=lambda _p: "y")
    assert rc != 0
    assert "キャンセル" in capsys.readouterr().err
    assert runner.dispatch_calls() == []


def test_run_dry_run_is_also_cancelled_when_confirmation_mismatches(tty):
    runner = FakeRunner()
    assert pm.run(["--dry-run"], runner=runner, prompt_input=lambda _p: "") != 0
    assert runner.dispatch_calls() == []


def test_run_cancelled_on_eof(tty):
    def eof(_p: str) -> str:
        raise EOFError

    runner = FakeRunner()
    assert pm.run([], runner=runner, prompt_input=eof) != 0
    assert runner.dispatch_calls() == []


def test_run_fails_when_gh_missing(tty, monkeypatch, capsys):
    monkeypatch.setattr(pm.shutil, "which", lambda name: None)
    runner = FakeRunner()
    assert pm.run([], runner=runner, prompt_input=_yes) != 0
    assert "gh CLI" in capsys.readouterr().err
    assert runner.calls == []


def test_run_reports_dispatch_failure(tty, capsys):
    rc = pm.run([], runner=FakeRunner(dispatch_rc=1), prompt_input=_yes)
    assert rc != 0
    assert "失敗" in capsys.readouterr().err


def test_script_is_invoked_as_non_tty_subprocess_and_refuses():
    """実プロセスで非 TTY（パイプ）起動すると、gh に触れず非ゼロで拒否する。"""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        stdin=subprocess.DEVNULL,
        check=False,
    )
    assert proc.returncode != 0
    assert "TTY" in proc.stderr
