"""friction_scan.py (不満・摩擦の手がかりの集計) の試験。合成のログだけを使う。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "home/dot_agents/skills/session-ops/scripts"


def _load():
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("friction_scan", SCRIPTS / "friction_scan.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _message(role, content, stamp="2026-10-25T01:00:00.000Z", **extra):
    return {
        "type": "message",
        "timestamp": stamp,
        "message": {"role": role, "content": content, **extra},
    }


def _session(tmp_path: Path) -> Path:
    events = [
        _message("system", ""),
        _message(
            "user",
            [
                {
                    "type": "text",
                    "text": "ちょっと待って。token は ghp_" + "a" * 30 + " ではなく別です",
                }
            ],
        ),
        _message(
            "assistant",
            [
                {
                    "type": "toolCall",
                    "id": "1",
                    "name": "ask",
                    "arguments": {"questions": "コミットしてよいですか"},
                }
            ],
        ),
        _message(
            "assistant",
            [
                {
                    "type": "toolCall",
                    "id": "2",
                    "name": "guarded_bash",
                    "arguments": {"command": "git commit -m x"},
                }
            ],
        ),
        _message(
            "toolResult",
            [{"type": "text", "text": "not approved: 拒否された"}],
            toolName="guarded_bash",
            isError=True,
        ),
        _message(
            "toolResult",
            [{"type": "text", "text": "Invalid arguments 12"}],
            toolName="ask",
            isError=True,
        ),
        _message(
            "toolResult",
            [{"type": "text", "text": "Invalid arguments 34"}],
            toolName="ask",
            isError=True,
        ),
        _message(
            "toolResult",
            [{"type": "text", "text": "Invalid arguments 56"}],
            toolName="ask",
            isError=True,
        ),
        _message("user", [{"type": "text", "text": "普通の依頼です"}]),
    ]
    path = tmp_path / "s.jsonl"
    path.write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
    )
    return path


def test_metrics_and_excerpts(tmp_path):
    scan = _load()
    result = scan.scan_session(_session(tmp_path), "")
    m = result["metrics"]
    assert m["user_turns"] == 2
    assert m["tool_errors"] == 4
    assert m["not_approved"] == 1
    assert m["error_streaks"] == 1  # ask が 3 回続けて失敗
    assert result["errors_by_tool"] == {"guarded_bash": 1, "ask": 3}
    assert m["routing.publish_calls"] == 1
    assert m["routing.publish_after_ask"] == 1  # 直前の ask のあとの commit は二重承認の候補


def test_excerpt_is_redacted_and_only_cued_turns(tmp_path):
    scan = _load()
    result = scan.scan_session(_session(tmp_path), "")
    (excerpt,) = result["excerpts"]
    assert "ghp_" not in excerpt["text"] and "<token>" in excerpt["text"]
    assert excerpt["text"].startswith("ちょっと待って")


def test_merge_and_render_keep_no_raw_log(tmp_path):
    scan = _load()
    total = scan.merge([scan.scan_session(_session(tmp_path), "")])
    report = scan.render(total, 1, "")
    assert "二重承認の候補" in report and "ghp_" not in report


def test_since_filters_old_events(tmp_path):
    scan = _load()
    result = scan.scan_session(_session(tmp_path), "2026-12-01")
    assert result["metrics"].get("user_turns", 0) == 0


# --- 承認・拒否・時間切れの集計 (CHG-0054 段 1) ---


def _action_call(call_id, action):
    return _message(
        "assistant",
        [
            {
                "type": "toolCall",
                "id": call_id,
                "name": "guarded_action",
                "arguments": {"action": action, "params": {}},
            }
        ],
    )


def _result(call_id, tool, text, is_error=False, details=None):
    extra = {"toolCallId": call_id, "toolName": tool, "isError": is_error}
    if details is not None:
        extra["details"] = details
    return _message("toolResult", [{"type": "text", "text": text}], **extra)


def _write(tmp_path, events, name="a.jsonl"):
    path = tmp_path / name
    path.write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
    )
    return path


def _approval_events():
    return [
        _action_call("1", "git_commit"),
        _result("1", "guarded_action", "ok", details={"action": "git_commit", "auto": False}),
        _action_call("2", "git_commit"),
        _result(
            "2",
            "guarded_action",
            "ok",
            details={"action": "git_commit", "freeZone": {"free": True}},
        ),
        _action_call("3", "gitflow_feature_start"),
        _result(
            "3", "guarded_action", "ok", details={"action": "gitflow_feature_start", "auto": True}
        ),
        _action_call("4", "gitflow_feature_finish"),
        _result(
            "4",
            "guarded_action",
            "not approved: 利用者が拒否した。同じ操作をくり返さない",
            True,
            {},
        ),
        _action_call("5", "gitflow_feature_finish"),
        _result(
            "5",
            "guarded_action",
            "not approved: 確認が時間内に無かったので拒否した。再試行せず待つ",
            True,
            {},
        ),
        _action_call("6", "gitflow_feature_finish"),
        _result(
            "6",
            "guarded_action",
            "not approved: 確認が 5 分の時間切れになった。元の操作は未実行。",
            True,
            {},
        ),
        _action_call("7", "git_commit"),
        _result(
            "7",
            "guarded_action",
            "not approved: 元の操作は未実行。保留 abc に保存した。再試行しない",
            True,
            {},
        ),
        _action_call("8", "git_commit"),
        _result("8", "guarded_action", "ok", details={"action": "git_commit"}),
        _result("9", "guarded_bash", "not approved: 確認が時間内に無かったので拒否した。", True),
        _result("10", "guarded_read", "普通の結果"),
    ]


def test_approvals_categories_and_rule_fallback(tmp_path):
    scan = _load()
    table = scan.scan_approvals(_write(tmp_path, _approval_events()), "")
    assert table["guarded_action:git_commit"] == {
        "承認": 1,
        "確認なしで実行": 1,
        "保留に保存": 1,
        "不明": 1,
    }
    assert table["guarded_action:gitflow_feature_start"] == {"確認なしで実行": 1}
    assert table["guarded_action:gitflow_feature_finish"] == {"拒否": 1, "時間切れ": 2}
    assert table["guarded_bash"] == {"時間切れ": 1}  # 規則名が無い行はツール名で代替
    assert "guarded_read" not in table


def test_approvals_ignore_broken_lines_and_empty_log(tmp_path):
    scan = _load()
    path = tmp_path / "b.jsonl"
    path.write_text("{壊れた\n[]\n" + json.dumps(_message("user", "x")) + "\n", encoding="utf-8")
    assert scan.scan_approvals(path, "") == {}  # 1 行だけ、tool 名の無い結果は数えない
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert scan.scan_approvals(empty, "") == {}
    assert scan.merge_approvals([{}, {}])["rules"] == {}


def test_approvals_floor_marks_rules_below_20(tmp_path):
    scan = _load()
    events = []
    for i in range(20):
        events += [
            _action_call(f"x{i}", "git_commit"),
            _result(
                f"x{i}", "guarded_action", "ok", details={"action": "git_commit", "auto": False}
            ),
        ]
    events += [
        _action_call("y", "gh_issue_edit_body"),
        _result(
            "y", "guarded_action", "ok", details={"action": "gh_issue_edit_body", "auto": False}
        ),
    ]
    path = _write(tmp_path, events)
    total = scan.merge_approvals([scan.scan_approvals(path, ""), scan.scan_approvals(path, "")])
    rules = total["rules"]
    assert rules["guarded_action:git_commit"]["total"] == 40
    assert rules["guarded_action:git_commit"]["enough"] is True
    assert rules["guarded_action:gh_issue_edit_body"]["enough"] is False
    assert total["min_per_rule"] == 20
    text = scan.render_approvals(total)
    assert "下限未満" in text and "代替" in text
    assert "git commit" not in text


def test_approvals_cli_json(tmp_path, capsys):
    scan = _load()
    proj = tmp_path / "proj"
    proj.mkdir()
    _write(proj, _approval_events())
    assert scan.main(["--root", str(tmp_path), "--approvals", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["rules"]["guarded_action:gitflow_feature_finish"]["counts"]["時間切れ"] == 2


def test_report_includes_approvals_section(tmp_path):
    scan = _load()
    result = scan.scan_session(_write(tmp_path, _approval_events()), "")
    assert result["approvals"]["guarded_action:git_commit"]["承認"] == 1
    total = scan.merge([result])
    assert "承認" in scan.render(total, 1, "") and "guarded_action:git_commit" in scan.render(
        total, 1, ""
    )


def _review(event, resolution, surface, pattern, stamp="2026-11-13T01:00:00Z"):
    return {
        "timestamp": stamp,
        "stream": "review",
        "event": event,
        "resolution": resolution,
        "surface": surface,
        "matchedPattern": pattern,
        "command": "秘密を含みうる文面は読まない",
    }


def test_review_log_counts_by_surface_and_pattern(tmp_path):
    """審査ログ (pi-permission-system) を surface:matchedPattern の単位で数える。"""
    scan = _load()
    path = _write(
        tmp_path,
        [
            _review("permission_request.approved", "approved", "bash", "chezmoi *apply*"),
            _review("permission_request.approved", "approved_for_session", "bash", "chezmoi *apply*"),
            _review("permission_request.session_approved", "session_approved", "bash", "chezmoi *apply*"),
            _review("permission_request.denied", "denied_with_reason", "external_directory_read", "*"),
            _review("permission_request.denied", "confirmation_unavailable", "external_directory_read", "*"),
            _review("permission_request.blocked", "policy_denied", "path_write", "*.env"),
            _review("permission_request.infrastructure_auto_allowed", None, "read", "*"),
            _review("forwarded_permission.approved", "approved", "bash", "x"),
            _review("permission_request.approved", "approved", "bash", "old", stamp="2026-10-01T00:00:00Z"),
        ],
    )
    table = scan.scan_review_log(path, "2026-11-01")
    assert table["bash:chezmoi *apply*"] == {"承認": 2, "セッション承認で省略": 1}
    assert table["external_directory_read:*"] == {"拒否": 1, "時間切れ": 1}
    assert table["path_write:*.env"] == {"規則で拒否": 1}
    assert "bash:old" not in table and "bash:x" not in table and "read:*" not in table


def test_review_log_missing_or_broken_is_empty(tmp_path):
    scan = _load()
    assert scan.scan_review_log(tmp_path / "none.jsonl", "") == {}
    path = tmp_path / "broken.jsonl"
    path.write_text("not json\n", encoding="utf-8")
    assert scan.scan_review_log(path, "") == {}


def test_approvals_cli_reads_review_log(tmp_path, capsys):
    scan = _load()
    log = _write(tmp_path, [_review("permission_request.approved", "approved", "bash", "git config*")])
    assert scan.main(["--root", str(tmp_path / "none"), "--review-log", str(log), "--approvals", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rules"]["bash:git config*"]["counts"] == {"承認": 1}


# --- モデル別・subagent 役別の集計 (--models) ---


def _assistant_turn(
    provider: str,
    model: str,
    calls: list[dict],
    *,
    thinking: str | None = "high",
    stamp: str = "2026-12-06T01:00:00.000Z",
) -> dict:
    extra: dict = {"provider": provider, "model": model}
    if thinking is not None:
        extra["thinkingLevel"] = thinking
    return _message("assistant", calls, stamp=stamp, **extra)


def test_models_metrics_transitions_subagents_and_redaction(tmp_path):
    scan = _load()
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "subagents": {
                    "agentOverridesByProvider": {
                        "github-copilot": {
                            "reviewer": {"model": "github-copilot/claude-sonnet-5.5:high"},
                            "worker": {"model": "github-copilot/gpt-6.2-sol:xhigh"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    secret_token = "ghp_" + "Z" * 30
    parent_events = [
        {"type": "session", "version": 3, "id": "p1", "timestamp": "2026-12-06T00:00:00.000Z", "cwd": "/repo"},
        {"type": "thinking_level_change", "timestamp": "2026-12-06T00:00:01.000Z", "thinkingLevel": "medium"},
        _message("user", [{"type": "text", "text": "実装して"}], stamp="2026-12-06T00:01:00.000Z"),
        # Model A: 3 連続エラー + ユーザー訂正 + モデル切替
        _assistant_turn(
            "github-copilot",
            "gemini-4-neon",
            [
                {"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"command": "cmd1"}},
                {"type": "toolCall", "id": "c2", "name": "bash", "arguments": {"command": "cmd2"}},
                {"type": "toolCall", "id": "c3", "name": "bash", "arguments": {"command": "cmd3"}},
            ],
            thinking=None,  # thinking_level_change の medium が引き継がれること
            stamp="2026-12-06T00:02:00.000Z",
        ),
        _result("c1", "bash", f"fail 1 token={secret_token}", True),
        _result("c2", "bash", "fail 2", True),
        _result("c3", "bash", "fail 3", True),
        _message(
            "user",
            [{"type": "text", "text": f"ちょっと待って、そうじゃなくて別の方針にして ({secret_token})"}],
            stamp="2026-12-06T00:03:00.000Z",
        ),
        {
            "type": "model_change",
            "timestamp": "2026-12-06T00:04:00.000Z",
            "provider": "github-copilot",
            "modelId": "claude-sonnet-5.5",
        },
        # Model B: subagent 起動 (既定モデル解決 + 同一セッション再呼び出し + 並列起動 + エラー/完了通知)
        _assistant_turn(
            "github-copilot",
            "claude-sonnet-5.5",
            [
                {"type": "toolCall", "id": "s1", "name": "subagent", "arguments": {"agent": "reviewer", "task": "t1"}},
                {"type": "toolCall", "id": "s2", "name": "subagent", "arguments": {"agent": "reviewer", "task": "t2"}},
                {
                    "type": "toolCall",
                    "id": "s3",
                    "name": "subagent",
                    "arguments": {
                        "workflow": "parallel",
                        "args": {
                            "tasks": [
                                {"agent": "scout", "task": "a", "model": "github-copilot/gemini-4-flash:low"},
                                {"agent": "worker", "task": "b"},
                            ]
                        },
                    },
                },
                # 管理アクション (status) は subagent 起動数に数えないこと
                {"type": "toolCall", "id": "s4", "name": "subagent", "arguments": {"action": "status", "id": "x"}},
            ],
            thinking="high",
            stamp="2026-12-06T00:05:00.000Z",
        ),
        _result("s1", "subagent", "Async: reviewer [r1]\nDetached.", False),
        _result("s2", "subagent", "Launch error", True),
        _result("s3", "subagent", "Async: parallel [r2]\nDetached.", False),
        _result("s4", "subagent", "Status: running", False),
        # pi-subagents の自動通知 (user ロールに化けた <pi_subagents_notice> は人間の発話数・CUES に数えないこと)
        _message(
            "user",
            [
                {
                    "type": "text",
                    "text": (
                        '<pi_subagents_notice type="subagent-notify" origin="automated">\n'
                        "Background task completed: **reviewer**\n\n"
                        "ちょっと待って (子の本文中の語はユーザー発話に数えない)\n"
                        "</pi_subagents_notice>"
                    ),
                }
            ],
            stamp="2026-12-06T00:06:00.000Z",
        ),
        {
            "type": "custom_message",
            "customType": "subagent-notify",
            "timestamp": "2026-12-06T00:07:00.000Z",
            "content": "Background task failed: **worker**\n\nError: boom",
        },
        {
            "type": "custom_message",
            "customType": "subagent-notify",
            "timestamp": "2026-12-06T00:08:00.000Z",
            "content": "Background tasks completed (1): **scout**\n\n1. scout",
        },
    ]

    # 子セッション (良好完了セッション: ツール 12 回・エラー 0 回)
    child_calls = [
        {"type": "toolCall", "id": f"k{i}", "name": "read", "arguments": {"path": f"f{i}.py"}}
        for i in range(12)
    ]
    child_events = [
        {"type": "session", "version": 3, "id": "c1", "timestamp": "2026-12-06T01:00:00.000Z", "cwd": "/repo"},
        _assistant_turn("github-copilot", "gpt-6.2-sol", child_calls, thinking="xhigh"),
        *[_result(f"k{i}", "read", "ok", False) for i in range(12)],
    ]

    sessions_root = tmp_path / "sessions"
    proj_dir = sessions_root / "--repo--"
    proj_dir.mkdir(parents=True)
    _write(proj_dir, parent_events, name="2026-12-06_parent.jsonl")
    child_dir = proj_dir / "2026-12-06_parent" / "child-uuid" / "run-0"
    child_dir.mkdir(parents=True)
    _write(child_dir, child_events, name="session.jsonl")
    # subagent-artifacts 配下の jsonl があっても誤読しないこと
    art_dir = proj_dir / "subagent-artifacts"
    art_dir.mkdir(parents=True)
    _write(art_dir, child_events, name="ignored.jsonl")

    defaults = scan.load_subagent_defaults(settings)
    files = scan.discover_session_files(sessions_root)
    assert len(files) == 2

    merged = scan.merge_models(
        [
            scan.scan_models_session(
                p, "", defaults, is_child=scan.is_child_session_path(p, sessions_root)
            )
            for p in files
        ]
    )

    assert merged["session_counts"] == {"parent": 1, "child": 1, "total": 2}
    neon = merged["models"]["github-copilot/gemini-4-neon"]
    assert neon["sessions"] == 1 and neon["child_sessions"] == 0
    assert neon["thinking_levels"] == {"medium": 1}
    assert neon["tool_calls"] == 3 and neon["tool_errors"] == 3
    assert neon["error_streaks"] == 1
    assert neon["user_turns"] == 2 and neon["cued_user_turns"] == 1
    assert neon["switches_away"] == 1 and neon["switches_away_after_friction"] == 1
    assert neon["enough"] is False

    sonnet = merged["models"]["github-copilot/claude-sonnet-5.5"]
    assert sonnet["switches_to"] == 1
    assert sonnet["tool_calls"] == 4 and sonnet["tool_errors"] == 1
    assert sonnet["user_turns"] == 0  # 自動通知はユーザー発話に数えない

    sol = merged["models"]["github-copilot/gpt-6.2-sol"]
    assert sol["sessions"] == 0 and sol["child_sessions"] == 1
    assert sol["smooth_sessions"] == 1
    assert merged["examples"]["smooth_count"] == 1

    assert merged["model_transitions"] == [
        {
            "from": "github-copilot/gemini-4-neon",
            "to": "github-copilot/claude-sonnet-5.5",
            "count": 1,
            "after_friction": 1,
        }
    ]

    subs = merged["subagents"]
    rev = subs["reviewer@github-copilot/claude-sonnet-5.5:high"]
    assert rev["launches"] == 2
    assert rev["sessions"] == 1
    assert rev["repeat_launches"] == 1
    assert rev["completed"] == 1
    assert rev["tool_errors"] == 1
    assert rev["origins"] == {"configured": 2}

    wk = subs["worker@github-copilot/gpt-6.2-sol:xhigh"]
    assert wk["launches"] == 1 and wk["failed"] == 1 and wk["failure_rate"] == 1.0

    sc = subs["scout@github-copilot/gemini-4-flash:low"]
    assert sc["launches"] == 1 and sc["completed"] == 1 and sc["origins"] == {"explicit": 1}

    md = scan.render_models(merged, "2026-12-06")
    assert secret_token not in md
    assert secret_token not in json.dumps(merged, ensure_ascii=False)
    assert "<token>" in md or "<redacted>" in md
    assert "参考値 (少数)" in md


def test_models_cli_json_and_mutual_exclusion(tmp_path, capsys):
    scan = _load()
    proj = tmp_path / "--p--"
    proj.mkdir()
    _write(
        proj,
        [
            _assistant_turn(
                "github-copilot",
                "gemini-4-neon",
                [{"type": "toolCall", "id": "1", "name": "read", "arguments": {"path": "a"}}],
            ),
            _result("1", "read", "ok", False),
        ],
    )
    assert (
        scan.main(["--root", str(tmp_path), "--settings", "none", "--models", "--json"]) == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["models"]["github-copilot/gemini-4-neon"]["assistant_turns"] == 1

    assert scan.main(["--root", str(tmp_path), "--approvals", "--models"]) == 2
    capsys.readouterr()


def test_redaction_patterns_linear_time_and_report_integration(tmp_path):
    """MAJOR/MINOR 回帰: 巨大エラー出力で O(n^2) ハングせず、全秘密種別・U+2028・二重通知・通常 report 同梱を検証する。"""
    import time

    scan = _load()
    # 1. 秘密鍵・URL 資格情報・Bearer/Basic・AWS_SECRET_ACCESS_KEY=・メールの伏せ字（小文字 basic prose は非誤爆）
    sample = (
        "-----BEGIN OPENSSH PRIVATE KEY-----\nSECRETKEYBODY\n-----END OPENSSH PRIVATE KEY-----\n"
        "https://user:my_super_secret@example.com/api "
        "Authorization: Bearer abcdefghijklmnopqrstuv "
        "Authorization: Basic dXNlcjpwYXNzd29yZA== "
        "basic configuration_with_long_identifier "
        "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY "
        "mail is alice.bob@example.org"
    )
    redacted = scan.redact(sample)
    assert "basic configuration_with_long_identifier" in redacted
    for leaked in (
        "SECRETKEYBODY",
        "my_super_secret",
        "abcdefghijklmnopqrstuv",
        "dXNlcjpwYXNzd29yZA==",
        "wJalrXUtnFEMI",
        "alice.bob@example.org",
    ):
        assert leaked not in redacted, leaked

    # 2. @ を含まない 60,000 文字の連続語を含むエラーでも一瞬で終わること (O(n^2) 退行防止)
    huge_blob = "a" * 60_000
    t0 = time.monotonic()
    head = scan.error_head(huge_blob + "\nsecond line")
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, f"error_head took {elapsed:.2f}s"
    assert len(head) == 100

    # 3. U+2028 を含む行、同一 subagent 完了通知の二重記録、通常 report.md への models 同梱
    sessions_root = tmp_path / "sessions"
    proj = sessions_root / "--p--"
    proj.mkdir(parents=True)
    notice_body = "Background task completed: **scout**\n\nFound files."
    _write(
        proj,
        [
            _assistant_turn(
                "github-copilot",
                "gemini-4-neon",
                [{"type": "toolCall", "id": "s1", "name": "subagent", "arguments": {"agent": "scout", "task": "t"}}],
            ),
            _result("s1", "subagent", "Async: scout [r1]\nDetached.", False),
            {
                "type": "custom_message",
                "customType": "subagent-notify",
                "timestamp": "2026-12-06T01:01:00.000Z",
                "content": notice_body,
            },
            _message(
                "user",
                [{"type": "text", "text": f'<pi_subagents_notice type="subagent-notify">\n{notice_body}\n</pi_subagents_notice>'}],
                stamp="2026-12-06T01:01:01.000Z",
            ),
            # 同じ custom_message ソースから連続で届いた別の正当な通知は消えないこと
            _assistant_turn(
                "github-copilot",
                "gemini-4-neon",
                [
                    {"type": "toolCall", "id": "s2", "name": "subagent", "arguments": {"agent": "scout", "task": "t2"}},
                    {"type": "toolCall", "id": "s3", "name": "subagent", "arguments": {"agent": "scout", "task": "t3"}},
                ],
                stamp="2026-12-06T01:01:10.000Z",
            ),
            _result("s2", "subagent", "Async: scout [r2]\nDetached.", False),
            _result("s3", "subagent", "Async: scout [r3]\nDetached.", False),
            {
                "type": "custom_message",
                "customType": "subagent-notify",
                "timestamp": "2026-12-06T01:01:20.000Z",
                "content": notice_body,
            },
            {
                "type": "custom_message",
                "customType": "subagent-notify",
                "timestamp": "2026-12-06T01:01:21.000Z",
                "content": notice_body,
            },
            _message(
                "user",
                [{"type": "text", "text": "ちょっと待って\u2028改行セパレータ入りでも1行のJSONLとして読める"}],
                stamp="2026-12-06T01:02:00.000Z",
            ),
        ],
    )
    out_dir = tmp_path / "out"
    assert scan.main(["--root", str(sessions_root), "--settings", "none", "--out", str(out_dir)]) == 0
    report_dirs = list(out_dir.iterdir())
    assert len(report_dirs) == 1
    report_json = json.loads((report_dirs[0] / "report.json").read_text(encoding="utf-8"))
    report_md = (report_dirs[0] / "report.md").read_text(encoding="utf-8")
    assert "## モデル別・subagent 役別の集計" in report_md
    # 同一通知が custom_message と改行付き user ラッパーの両方にあった場合は 1 回、
    # 同一ソースの連続 2 件と合わせて completed == 3 かつ窓外バケットなし
    assert report_json["models"]["subagents"]["scout@github-copilot/gemini-4-neon"]["completed"] == 3
    assert not any("窓外起動" in k for k in report_json["models"]["subagents"])
    assert report_json["models"]["models"]["github-copilot/gemini-4-neon"]["cued_user_turns"] == 1


def test_workflow_launch_joins_its_completion_notice(tmp_path):
    """`subagent_workflow` の起動 (対話あり・なし) と、完了・失敗の通知 (`**workflow**`) が同じ行に集計される。
    検査だけの `validate: true` は数えず、同期で返った起動は起動時点で完了扱いになる。"""
    scan = _load()
    sessions_root = tmp_path / "sessions"
    proj = sessions_root / "--p--"
    proj.mkdir(parents=True)
    model = ("github-copilot", "gemini-4-neon")

    def wf_call(cid, **arguments):
        return {"type": "toolCall", "id": cid, "name": "subagent_workflow", "arguments": arguments}

    def notice(status, run_id, stamp):
        return {
            "type": "custom_message",
            "customType": "subagent-notify",
            "timestamp": stamp,
            "content": f"Background task {status}: **workflow**\n\nWorkflow run: {run_id}\n\nresult",
        }

    _write(
        proj,
        [
            _assistant_turn(*model, [wf_call("w1", name="review"), wf_call("w2", file="./b.js")]),
            _result("w1", "subagent_workflow", "Async workflow [r1]\n\nDetached. Completion wakes you."),
            _result("w2", "subagent_workflow", "Async workflow [r2]\n\nDetached non-interactive run: Pi auto-drains."),
            notice("completed", "r1", "2026-12-06T01:01:00.000Z"),
            notice("failed", "r2", "2026-12-06T01:02:00.000Z"),
            _assistant_turn(*model, [wf_call("w3", file="./c.js", validate=True)], stamp="2026-12-06T01:03:00.000Z"),
            _result("w3", "subagent_workflow", "valid", False),
            _assistant_turn(*model, [wf_call("w4", name="sync", **{"async": False})], stamp="2026-12-06T01:04:00.000Z"),
            # 同期で返った出力の本文に起動応答と同じ語が混じっても (行頭でなければ)、背景起動とは扱わない
            _result("w4", "subagent_workflow", "workflow finished: ok (the Async workflow [x] note is quoted)"),
        ],
    )
    out_dir = tmp_path / "out"
    assert scan.main(["--root", str(sessions_root), "--settings", "none", "--out", str(out_dir)]) == 0
    report_json = json.loads(next(out_dir.iterdir()).joinpath("report.json").read_text(encoding="utf-8"))
    subagents = report_json["models"]["subagents"]
    assert not any("窓外起動" in k for k in subagents)
    bucket = subagents["workflow@github-copilot/gemini-4-neon"]
    # 起動 3 件 (validate は除く)。通知で completed 1・failed 1、同期の 1 件は起動時点で completed
    assert (bucket["launches"], bucket["completed"], bucket["failed"]) == (3, 2, 1)


def test_extract_spawns_reads_pi_subagents_0_91_tool_shapes():
    """0.91 の `subagent` は `tasks` を最上位に持ち、workflow は独立ツール `subagent_workflow` になった。
    旧版 (0.90 以前) の過去ログの形も読み続ける。"""
    scan = _load()
    assert scan._extract_subagent_spawns({"agent": "worker", "task": "t", "model": "a/b"}) == [("worker", "a/b")]
    assert scan._extract_subagent_spawns(
        {"tasks": [{"agent": "scout", "task": "a", "model": "a/c"}, {"agent": "reviewer", "task": "b"}], "model": "a/b"}
    ) == [("scout", "a/c"), ("reviewer", "a/b")]
    # 旧版: workflow: "parallel" と action 付きの管理呼び出し
    assert scan._extract_subagent_spawns({"workflow": "parallel", "args": {"tasks": [{"agent": "scout", "task": "a"}]}}) == [
        ("scout", "")
    ]
    assert scan._extract_subagent_spawns({"action": "status", "id": "x"}) == []
    # workflow は完了通知の名前 (`**workflow**`) と同じキーで数える
    assert scan._extract_workflow_launch({"name": "review"}) == [("workflow", "")]
    assert scan._extract_workflow_launch({"file": "./a.js", "options": {"model": "a/b"}}) == [("workflow", "a/b")]
    assert scan._extract_workflow_launch({"script": "return 1;"}) == [("workflow", "")]
    assert scan._extract_workflow_launch({"file": "./a.js", "validate": True}) == []  # 検査だけで子は起きない
    assert "subagent_workflow" in scan.SUBAGENT_LAUNCH_TOOLS
