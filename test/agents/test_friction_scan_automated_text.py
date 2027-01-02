"""friction_scan.py が、自動生成の発話を手戻り (user_cue) に数えないことの試験。合成のログだけを使う。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "home/dot_agents/skills/session-ops/scripts"


def _load():
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("friction_scan", SCRIPTS / "friction_scan.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _message(role, content, stamp="2026-10-25T01:00:00.000Z", **extra):
    return {"type": "message", "timestamp": stamp, "message": {"role": role, "content": content, **extra}}


def _assistant_turn(provider, model, calls, *, stamp="2026-12-06T01:00:00.000Z"):
    return _message("assistant", calls, stamp=stamp, provider=provider, model=model)


def _write(directory: Path, events, name="a.jsonl") -> Path:
    path = directory / name
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8")
    return path


# --- 自動生成の発話を手戻り (user_cue) に数えない ---

# どれも本文に CUES の語を含め、除外が外れると件数に現れるようにする
_NOTICE_ID = "command%3Amcp%3A0000%3Adelegate-task%3A1111"
_NODE = f"Delegated task node:delegated-task:{_NOTICE_ID}"
_CHILD_THREAD = "in child thread thread:delegated-task:x"
# 質問待ちの通知の定型文 (ID と JSON は可変)
_BLOCKED_USE = (
    'is blocked on a question. Use t3_pending_request with {"environmentId":"e","threadId":"t","requestId":"r"} '
    "for both actions. Read it with action read. If still pending, answer with action respond when the answer "
    "follows from the task or the user's instructions. Otherwise ask the user first."
)
_BLOCKED_WAIT = (
    "is blocked on a question and cannot continue until it is answered. Read it with t3_pending_request action "
    "read, threadId thread:t, and requestId runtime-request:r. Answer it with action respond when the answer "
    "follows from the task or the user's instructions; otherwise ask the user, then answer it. If it is no "
    "longer pending, it was answered or dismissed."
)
AUTOMATED_TEXTS = (
    f'Delegated task "監査" [completed] {_CHILD_THREAD} (…a44e): 違う点はありません',
    'Delegated task "[委譲] "引用" の調査" [failed] (…2420): 面倒な失敗です',
    'Delegated task "監査 (2 回目)" [cancelled] (…2420): やり直してください',
    f"{_NODE} (調査: コスト (再)) {_CHILD_THREAD} [completed]\n\n待ってください",
    f"{_NODE} (棚卸し (Phase 0)) [failed]:\n結論: やり直してください",
    f"{_NODE} {_BLOCKED_USE}\n\n大丈夫?",
    f"{_NODE} {_BLOCKED_WAIT}\n\n待って",
    '[T3 Code: scheduled task "scheduled-task:0000" sent this prompt, not the user typing in this chat.]\n\n不満を集計して',
    '[T3 Code: the agent in T3 thread "mcp:0000" on linked environment "1111" sent this message, not the user.]\n\n違う',
    "[T3 Code: this message came through T3 Code's tools, not from the user typing in this chat.]\n\n戻して",
)
INITIAL_TASK_TEXT = "Task: 独立監査の修正確認（読み取り専用）。違う点を報告する"
_FORK_PREAMBLE = (
    "You are a delegated subagent running from a fork of the parent session. "
    "Treat the inherited conversation as reference-only context, not a live thread to continue. "
    "Do not continue or answer prior messages as if they are waiting for a reply. "
    "Your sole job is to execute the task below and return a focused result for that task using your tools."
)
FOLLOWUP_TASK_TEXTS = (
    "Task: You are reviving a previous subagent conversation.\n\nOriginal run: r1\nOriginal agent: worker"
    "\n\nFollow-up:\nやり直して",
    f"Task: {_FORK_PREAMBLE}\n\nTask:\nやり直して",
    "Task: The prior run ended from a provider/transport abort after useful progress. "
    "Continue from the current files and transcript. Do not restart. "
    "Fix any validation failure or write the required report. Finish with final output. 面倒",
)
# 子の後続の発話で、定型の一部だけを引用した訂正
FOLLOWUP_HUMAN_TEXTS = (
    "Task: いったん戻して",
    "Task: You are reviving a previous subagent conversation という文が違う",
    "Task: You are reviving a previous subagent conversation.\n\nOriginal run: ここが違う\nOriginal agent: x",
    "Task: You are a delegated subagent running from a fork という説明は違う",
    "Task: The prior run ended from a provider/transport abort と出るのはなんで？",
)
# 自動通知の一部だけを引用した訂正や、見出しが似ているだけの発話は数える
HUMAN_TEXTS = (
    "だから厳しすぎだって、そうじゃなくて緩めて",
    "そうではなくて別の方針にして",
    "やり直して",
    'Delegated task "監査" [completed] と出たのに結果がないのはなんで？',
    f'Delegated task "監査" [completed] {_CHILD_THREAD} の次が違う',
    'Delegated task "監査" [completed] in child thread thread: の次が違う',
    f"{_NODE} (監査) の通知が違う",
    f"{_NODE} (監査) [completed] と違う",
    f"{_NODE} is blocked on a question って出るのはなんで？",
    f"{_NODE} is blocked on a question. Use t3_pend までしか出ないのはなんで？",
    f"{_NODE} is blocked on a question and cannot continue until と出るのはなんで？",
    f"{_NODE} is blocked on a question. Use t3_pending_request with {{ の続きが違う",
    f"{_NODE} is blocked on a question and cannot continue until it is answered. Read it with "
    "t3_pending_request まで出て止まるのはなんで？",
    f"{_NODE} is blocked on a question. Use t3_pending_request with {{ までで切れている。"
    "「Otherwise ask the user first.」より前の出力がないのはなんで？",
    f"{_NODE} is blocked on a question. Use t3_pending_request with {{}} の後ろが違う。Otherwise ask the user first.",
    f"{_NODE} is blocked on a question and cannot continue until it is answered. Read it with "
    "t3_pending_request の後ろが違う。If it is no longer pending, it was answered or dismissed.",
    "Delegated task の通知が多すぎる",
    '[T3 Code: scheduled task "監査" の設定が違う',
    "[T3 Code: this message came through T3 Code's tools という表示が違う",
    "[T3 Code: の表示が違う",
    "さっきの Task: の書き方は違う",
)

# 定型文の一部を自分の言葉に置き換えた (または途中で切った) 訂正も数える
HUMAN_TEXTS += (
    f"{_NODE} " + _BLOCKED_USE.replace('{"environmentId":"e","threadId":"t","requestId":"r"}', "{ の後ろが違う"),
    f"{_NODE} " + _BLOCKED_WAIT.replace("thread:t, and requestId runtime-request:r.", "の後ろが違う"),
    f"{_NODE} " + _BLOCKED_USE.split(" the user's instructions")[0] + " まで出て止まるのはなんで？",
    f"{_NODE} " + _BLOCKED_WAIT.split(" If it is no longer pending")[0] + " まで出て止まるのはなんで？",
)

# 定型の可変部分 (ID・JSON) に人が書き込んだ訂正も数える
HUMAN_TEXTS += (
    f"{_NODE} " + _BLOCKED_USE.replace('"requestId":"r"}', '"requestId":"r" ←ここが違う}'),
    f"{_NODE} " + _BLOCKED_USE.replace('"requestId":"r"', '"requestId":"ここが違う"'),
    f"{_NODE} " + _BLOCKED_WAIT.replace("thread:t, and", "ここが違う, and"),
    f"{_NODE} " + _BLOCKED_WAIT.replace("runtime-request:r.", "ここが違う。."),
    '[T3 Code: scheduled task "ここが違う" sent this prompt, not the user typing in this chat.]',
    f'Delegated task "監査" [completed] {_CHILD_THREAD} (…ここが違う): なんで',
    'Delegated task "監査" [completed] in child thread thread:ここが違う (…a44e):',
    '[T3 Code: scheduled task "scheduled-task:0000" の設定が違う',
    f"{_NODE} " + _BLOCKED_WAIT.replace("runtime-request:r.", "runtime-request:r. の後ろが違う。"),
)


def _events_session(tmp_path: Path, turns) -> Path:
    """`turns` は user 発話の文字列か、assistant の応答を表す None の並び。"""
    events = [
        _assistant_turn("github-copilot", "gemini-4-neon", [])
        if t is None
        else _message("user", [{"type": "text", "text": t}])
        for t in turns
    ]
    return _write(tmp_path, events)


def _cue_counts(scan, path: Path, *, is_child: bool, since: str = "") -> tuple[int, ...]:
    """(report の発話数, 抜粋数, report 内 models の手戻り数, 単独の models の発話数, 同 手戻り数)。"""
    report = scan.scan_session(path, since, is_child=is_child)

    def total(result, key):
        return sum(b[key] for b in result.get("models", {}).values())

    alone = scan.scan_models_session(path, since, is_child=is_child)
    return (
        report["metrics"].get("user_turns", 0),
        len(report["excerpts"]),
        total(report["models_session"], "cued_user_turns"),
        total(alone, "user_turns"),
        total(alone, "cued_user_turns"),
    )


NOT_COUNTED, COUNTED_ONCE = (0, 0, 0, 0, 0), (1, 1, 1, 1, 1)


@pytest.mark.parametrize("is_child", [False, True])
@pytest.mark.parametrize("text", AUTOMATED_TEXTS)
def test_t3_automated_messages_are_not_user_cues(tmp_path, text, is_child):
    scan = _load()
    assert scan.CUES.search(text)
    path = _events_session(tmp_path, [None, text])
    assert _cue_counts(scan, path, is_child=is_child) == NOT_COUNTED


@pytest.mark.parametrize("is_child", [False, True])
@pytest.mark.parametrize("text", HUMAN_TEXTS)
def test_human_corrections_are_still_user_cues(tmp_path, text, is_child):
    scan = _load()
    path = _events_session(tmp_path, [None, text])
    assert _cue_counts(scan, path, is_child=is_child) == COUNTED_ONCE


def test_initial_subagent_task_is_excluded_only_in_child_sessions(tmp_path):
    scan = _load()
    path = _events_session(tmp_path, [INITIAL_TASK_TEXT, None])
    assert _cue_counts(scan, path, is_child=True) == NOT_COUNTED
    # 親の会話で人が「Task:」と書いた訂正は数える
    assert _cue_counts(scan, path, is_child=False) == COUNTED_ONCE


@pytest.mark.parametrize("text", FOLLOWUP_TASK_TEXTS)
def test_generated_followup_tasks_are_excluded_in_child_sessions(tmp_path, text):
    scan = _load()
    path = _events_session(tmp_path, [INITIAL_TASK_TEXT, None, text])
    assert _cue_counts(scan, path, is_child=True) == NOT_COUNTED


@pytest.mark.parametrize("replied_first", [False, True])
@pytest.mark.parametrize("text", FOLLOWUP_HUMAN_TEXTS)
def test_later_task_correction_in_child_session_is_counted(tmp_path, text, replied_first):
    scan = _load()
    turns = [INITIAL_TASK_TEXT, None, text] if replied_first else [INITIAL_TASK_TEXT, text, None]
    assert _cue_counts(scan, _events_session(tmp_path, turns), is_child=True) == COUNTED_ONCE


def test_user_turn_before_since_window_keeps_later_task_correction(tmp_path):
    scan = _load()
    events = [
        _message("user", [{"type": "text", "text": INITIAL_TASK_TEXT}], stamp="2026-10-01T00:00:00.000Z"),
        _message("user", [{"type": "text", "text": "Task: いったん戻して"}], stamp="2026-12-07T00:00:00.000Z"),
        _assistant_turn("github-copilot", "gemini-4-neon", [], stamp="2026-12-07T00:01:00.000Z"),
    ]
    path = _write(tmp_path, events)
    assert _cue_counts(scan, path, is_child=True, since="2026-12-01") == COUNTED_ONCE


def test_broken_record_before_since_window_is_skipped(tmp_path):
    scan = _load()
    events = [
        {"type": "message", "timestamp": "2026-10-01T00:00:00.000Z", "message": "broken"},
        _message("user", [{"type": "text", "text": "やり直して"}], stamp="2026-12-07T00:00:00.000Z"),
        _assistant_turn("github-copilot", "gemini-4-neon", [], stamp="2026-12-07T00:01:00.000Z"),
    ]
    path = _write(tmp_path, events)
    assert _cue_counts(scan, path, is_child=False, since="2026-12-01") == COUNTED_ONCE


@pytest.mark.parametrize(
    "unit",
    ['x" [completed] (…', 'x" [completed] in child thread thread:y (…'],
)
def test_notice_pattern_does_not_blow_up_on_unclosed_headers(unit):
    import time

    scan = _load()
    text = 'Delegated task "' + unit * 8_000
    t0 = time.monotonic()
    assert not scan.is_automated_user_text(text)
    assert time.monotonic() - t0 < 1.0


def test_dotdot_in_session_path_keeps_parent_kind(tmp_path):
    scan = _load()
    root = tmp_path / "sessions"
    parent = root / "--p--" / ".." / "--p--" / "parent.jsonl"
    assert scan.is_child_session_path(parent, root) is False
    assert scan.is_child_session_path(root / "--p--" / "parent" / "uuid" / "run-0" / "session.jsonl", root) is True
    assert scan.is_child_session_path(root / "--p--" / "parent" / "fork.jsonl", root) is True


def test_relative_session_path_matches_absolute_root(tmp_path, monkeypatch):
    scan = _load()
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "sessions"
    assert scan.is_child_session_path(Path("sessions/--p--/parent/fork.jsonl"), root) is True
    assert scan.is_child_session_path(Path("sessions/--p--/parent.jsonl"), root) is False


def test_cli_passes_child_kind_from_session_paths(tmp_path, capsys):
    """通常の report と --models が、パスから親子を判定して除外へ渡す。"""
    scan = _load()
    root = tmp_path / "sessions"
    child_dir = root / "--p--" / "parent" / "uuid" / "run-0"
    child_dir.mkdir(parents=True)
    events = [
        _message("user", [{"type": "text", "text": INITIAL_TASK_TEXT}]),
        _assistant_turn("github-copilot", "gemini-4-neon", []),
    ]
    _write(root / "--p--", events, name="parent.jsonl")
    _write(child_dir, events, name="session.jsonl")
    common = ["--root", str(root), "--settings", "none"]

    assert scan.main([*common, "--models", "--json"]) == 0
    (bucket,) = json.loads(capsys.readouterr().out)["models"].values()
    assert (bucket["user_turns"], bucket["cued_user_turns"]) == (1, 1)  # 親の 1 件だけ

    for extra, expected in (([], 1), (["--session", str(child_dir / "session.jsonl")], 0)):
        out_dir = tmp_path / f"out{expected}"
        assert scan.main([*common, *extra, "--out", str(out_dir)]) == 0
        report = json.loads(next(out_dir.iterdir()).joinpath("report.json").read_text(encoding="utf-8"))
        (bucket,) = report["models"]["models"].values()
        assert (bucket["cued_user_turns"], len(report["excerpts"])) == (expected, expected)
