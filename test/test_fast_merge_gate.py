"""高速開発ゲート（驚きカード自動トリガー・無菌ツリー再構成・ゴールポスト4種 CODEOWNERS）の単体試験。"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline"
CLI_PATH = SKILL_DIR / "scripts" / "ai_pr_cli.py"
SG_PATH = SKILL_DIR / "scripts" / "surprise_gate.py"
MG_PATH = SKILL_DIR / "scripts" / "merge_gate.py"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sg = _load("surprise_gate_unit", SG_PATH)
cli = _load("ai_pr_cli_unit", CLI_PATH)
mg = _load("merge_gate_unit", MG_PATH)


@pytest.fixture(autouse=True)
def _isolate_surprise_mode_env(monkeypatch):
    """実行シェルの TACHY_SURPRISE_MODE が各テストへ漏れないよう既定で隔離する。"""
    monkeypatch.delenv("TACHY_SURPRISE_MODE", raising=False)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout


def _init_repo(tmp_path: Path, *, remote_url: str = "https://gitea.example.internal/owner/demo.git") -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "develop", str(bare))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "develop")
    _git(repo, "remote", "add", "origin", str(bare))
    (repo / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: init")
    _git(repo, "push", "-q", "-u", "origin", "develop")
    _git(repo, "remote", "set-url", "origin", remote_url)
    return repo, bare


# --- 部品①: Reasoning-blind 驚きカード ---


def test_surprise_mode_resolution_and_validation(tmp_path, monkeypatch):
    repo, _ = _init_repo(tmp_path)
    monkeypatch.delenv("TACHY_SURPRISE_MODE", raising=False)
    assert sg.resolve_surprise_mode(repo) == "off"
    _git(repo, "config", "--local", "tachy.surpriseMode", "observe")
    assert sg.resolve_surprise_mode(repo) == "observe"
    assert sg.resolve_surprise_mode(repo, explicit="enforce") == "enforce"

    # 単調非弱体化: observe / enforce が設定済みのリポでは CLI / 環境変数で off・observe へ格下げできない
    with pytest.raises(sg.SurpriseGateError, match="弱体化"):
        sg.resolve_surprise_mode(repo, explicit="off")
    monkeypatch.setenv("TACHY_SURPRISE_MODE", "off")
    with pytest.raises(sg.SurpriseGateError, match="弱体化"):
        sg.resolve_surprise_mode(repo)

    _git(repo, "config", "--local", "tachy.surpriseMode", "enforce")
    monkeypatch.delenv("TACHY_SURPRISE_MODE", raising=False)
    with pytest.raises(sg.SurpriseGateError, match="弱体化"):
        sg.resolve_surprise_mode(repo, explicit="observe")

    # 環境変数 TACHY_SURPRISE_MODE=enforce も --surprise-mode off/observe で弱体化できない
    _git(repo, "config", "--local", "--unset", "tachy.surpriseMode")
    monkeypatch.setenv("TACHY_SURPRISE_MODE", "enforce")
    assert sg.resolve_surprise_mode(repo) == "enforce"
    with pytest.raises(sg.SurpriseGateError, match="弱体化"):
        sg.resolve_surprise_mode(repo, explicit="off")
    monkeypatch.delenv("TACHY_SURPRISE_MODE", raising=False)

    _git(repo, "config", "--local", "tachy.surpriseMode", "invalid-mode")
    with pytest.raises(sg.SurpriseGateError):
        sg.resolve_surprise_mode(repo)


def test_resolve_intent_priority_and_fail_closed(tmp_path):
    repo, _ = _init_repo(tmp_path)
    brief = repo / ".tmp" / "keep" / "issue-42.md"
    brief.parent.mkdir(parents=True, exist_ok=True)
    brief.write_text("# Issue #42: Add multiply\nBody text", encoding="utf-8")
    intent_f = repo / "req.txt"
    intent_f.write_text("Explicit request from file", encoding="utf-8")

    # 1. --intent-file 最優先
    txt1, src1 = sg.resolve_intent_text(
        repo, intent_file=intent_f, issue_num=42, branch="ai/issue-42-mul", title="feat: t", summary="s"
    )
    assert src1 == "intent-file"
    assert txt1 == "Explicit request from file"

    # 2. issue brief 次点
    txt2, src2 = sg.resolve_intent_text(
        repo, intent_file=None, issue_num=42, branch="ai/issue-42-mul", title="feat: t", summary="s"
    )
    assert src2 == "issue-brief"
    assert "Add multiply" in txt2

    # 3. title + summary フォールバック
    txt3, src3 = sg.resolve_intent_text(
        repo, intent_file=None, issue_num=None, branch="ai/other", title="feat: add mul", summary="Add multiply"
    )
    assert src3 == "title-summary"
    assert "feat: add mul" in txt3 and "Add multiply" in txt3

    # 4. 不在の --intent-file は fail-closed
    with pytest.raises(sg.SurpriseGateError):
        sg.resolve_intent_text(
            repo, intent_file=repo / "missing.txt", issue_num=None, branch="ai/x", title="feat: t", summary="s"
        )


def test_collect_blind_diff_excludes_commit_excuses_and_nonce_wraps_prompts(tmp_path):
    repo, _ = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai/blind-check")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "feat: add mul\n\nSELF_JUSTIFICATION_EXCUSE_DO_NOT_LEAK")

    stat_txt, diff_txt, truncated, has_binary = sg.collect_blind_diff(repo, "origin/develop", "HEAD")
    assert truncated is False
    assert has_binary is False
    assert "src/calc.py" in stat_txt
    assert "def mul(a, b):" in diff_txt
    assert "SELF_JUSTIFICATION_EXCUSE_DO_NOT_LEAK" not in diff_txt
    assert "SELF_JUSTIFICATION_EXCUSE_DO_NOT_LEAK" not in stat_txt

    sys_p, usr_p, nonce = sg.build_blind_prompts("Add mul", stat_txt, diff_txt)
    assert len(nonce) == 24
    assert f'<untrusted_diff nonce="{nonce}">' in usr_p
    assert f'</untrusted_diff nonce="{nonce}">' in usr_p
    assert f'<original_request nonce="{nonce}">' in usr_p
    assert nonce in sys_p

    # 切り詰め検出
    _, _, trunc_true, _ = sg.collect_blind_diff(repo, "origin/develop", "HEAD", max_chars=20)
    assert trunc_true is True


def test_parse_and_normalize_judge_output_fenced_and_fail_closed():
    fenced = '```json\n{"requested":"A","actual":"A","surprises":[],"verdict":"silent_pass","confidence":"high"}\n```'
    ev = sg.parse_and_normalize_judge_output(fenced)
    assert ev.verdict == "silent_pass"
    assert ev.surprises == ()

    # surprises 非空は silent_pass でも hold_for_human に強制
    sneaky = json.dumps(
        {"requested": "A", "actual": "A+B", "surprises": ["B"], "verdict": "silent_pass", "confidence": "high"}
    )
    ev2 = sg.parse_and_normalize_judge_output(sneaky)
    assert ev2.verdict == "hold_for_human"
    assert ev2.surprises == ("B",)

    # confidence == low も強制保留
    low = json.dumps(
        {"requested": "A", "actual": "A", "surprises": [], "verdict": "silent_pass", "confidence": "low"}
    )
    ev3 = sg.parse_and_normalize_judge_output(low)
    assert ev3.verdict == "hold_for_human"
    assert ev3.surprises

    # JSON 破損・タイムアウト・exit!=0
    assert sg.parse_and_normalize_judge_output("{broken").verdict == "hold_for_human"
    assert sg.parse_and_normalize_judge_output("", timed_out=True).verdict == "hold_for_human"
    assert sg.parse_and_normalize_judge_output(fenced, exit_code=1).verdict == "hold_for_human"


def _write_stub_judge(path: Path, payload: str, *, exit_code: int = 0) -> str:
    path.write_text(
        f"import sys\n_ = sys.stdin.read()\nsys.stdout.write({payload!r})\nsys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return f"{sys.executable} {path}"


def test_finish_surprise_modes_enforce_and_observe_gitea_and_github(tmp_path, capsys, monkeypatch):
    repo, _ = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai/surprise-test")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "feat: add mul")

    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "tok"}})
    monkeypatch.setattr(cli, "_run_gitleaks", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_push_with_askpass", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_fetch_with_optional_auth", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "", ""))

    events: list[tuple[str, str, object]] = []

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        events.append((method, url, body))
        if "/pulls?state=open" in url:
            return []
        if method == "POST" and url.endswith("/pulls"):
            return {"number": 9, "html_url": "https://gitea.example.internal/owner/demo/pulls/9"}
        if method == "POST" and url.endswith("/pulls/9/merge"):
            return {}
        if method == "DELETE" and url.endswith("/pulls/9/merge"):
            raise cli.AiPrHttpError(404, "not scheduled")
        if url.endswith("/issues/9/comments"):
            return {"id": 101}
        if method == "GET" and "/labels" in url:
            return []  # needs-human 未作成
        if method == "POST" and url.endswith("/labels") and "/issues/" not in url:
            return {"id": 77, "name": "needs-human"}
        if method == "POST" and url.endswith("/issues/9/labels"):
            assert body == {"labels": [77]}
            return [{"id": 77, "name": "needs-human"}]
        raise AssertionError(f"unexpected HTTP {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)
    metrics_file = tmp_path / "metrics.jsonl"

    # 1. enforce + silent_pass -> 完全沈黙で Auto-Merge 予約（コメント・ラベル API は一切呼ばれない）
    judge_pass = _write_stub_judge(
        tmp_path / "judge_pass.py",
        json.dumps({"requested": "mul追加", "actual": "mul追加", "surprises": [], "verdict": "silent_pass", "confidence": "high"}),
    )
    events.clear()
    rc1 = cli.main(
        [
            "finish",
            "--cwd",
            str(repo),
            "--title",
            "feat: add mul",
            "--summary",
            "add mul",
            "--surprise-mode",
            "enforce",
            "--surprise-cmd",
            judge_pass,
            "--surprise-metrics",
            str(metrics_file),
        ]
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["auto_merge_enabled"] is True
    assert out1["surprise_gate"]["evaluation"]["verdict"] == "silent_pass"
    assert out1["surprise_gate"]["comment_posted"] is False
    assert out1["surprise_gate"]["needs_human_labeled"] is False
    assert not any("/comments" in u or "/labels" in u for _, u, _ in events)

    # 2. enforce + hold_for_human -> Auto-Merge スキップ + needs-human ラベル + [Hold] 3行カード
    judge_hold = _write_stub_judge(
        tmp_path / "judge_hold.py",
        json.dumps(
            {
                "requested": "ゼロ除算文言修正",
                "actual": "文言修正＋設定タイムアウト変更",
                "surprises": ["依頼外の src/config.py タイムアウト変更"],
                "verdict": "hold_for_human",
                "confidence": "high",
            }
        ),
    )
    events.clear()
    rc2 = cli.main(
        [
            "finish",
            "--cwd",
            str(repo),
            "--title",
            "fix: zero div message",
            "--summary",
            "fix msg",
            "--surprise-mode",
            "enforce",
            "--surprise-cmd",
            judge_hold,
            "--surprise-metrics",
            str(metrics_file),
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["auto_merge_enabled"] is False
    assert out2["auto_merge_note"] == "held_by_surprise_gate"
    assert out2["surprise_gate"]["comment_posted"] is True
    assert out2["surprise_gate"]["needs_human_labeled"] is True
    assert "[Hold] 驚きカード" in out2["surprise_gate"]["card_markdown"]
    assert not any(m == "POST" and u.endswith("/pulls/9/merge") for m, u, _ in events)
    assert any(m == "DELETE" and u.endswith("/pulls/9/merge") for m, u, _ in events)
    assert any(u.endswith("/issues/9/labels") for _, u, _ in events)

    # 3. observe + hold_for_human -> Auto-Merge は維持 + [Observe] カード投稿 + ラベルなし + JSONL 追記
    events.clear()
    rc3 = cli.main(
        [
            "finish",
            "--cwd",
            str(repo),
            "--title",
            "fix: zero div message",
            "--summary",
            "fix msg",
            "--surprise-mode",
            "observe",
            "--surprise-cmd",
            judge_hold,
            "--surprise-metrics",
            str(metrics_file),
        ]
    )
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["auto_merge_enabled"] is True
    assert out3["surprise_gate"]["comment_posted"] is True
    assert out3["surprise_gate"]["needs_human_labeled"] is False
    assert "[Observe] 驚きカード" in out3["surprise_gate"]["card_markdown"]
    assert any(u.endswith("/pulls/9/merge") for _, u, _ in events)
    assert not any("/labels" in u for _, u, _ in events)

    # メトリクス JSONL に 3 行記録されていること
    lines = [json.loads(ln) for ln in metrics_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 3
    assert [ln["mode"] for ln in lines] == ["enforce", "enforce", "observe"]
    assert [ln["auto_merge_scheduled"] for ln in lines] == [True, False, True]


# --- 部品②: 無菌 worktree 検査と確定ツリー再構成 (ship-tree / --reconstruct-tree) ---


def test_sterile_worktree_rejects_inbox_secrets_and_escaping_symlinks(tmp_path):
    repo, _ = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai/sterile-neg")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "feat: add sub")

    base_sha = _git(repo, "rev-parse", "origin/develop").strip()
    tree_sha = _git(repo, "rev-parse", "HEAD^{tree}").strip()

    # クリーン状態は合格（.env.example は許可）
    (repo / ".env.example").write_text("PORT=8000\n", encoding="utf-8")
    _git(repo, "add", ".env.example")
    _git(repo, "commit", "-q", "-m", "chore: env example")
    tree_sha = _git(repo, "rev-parse", "HEAD^{tree}").strip()
    ok0, reasons0 = cli.evaluate_sterility_findings(cli.inspect_worktree_sterility(repo, base_sha, tree_sha))
    assert ok0 is True and reasons0 == ()

    # 1. .tmp/inbox が存在すると gitignore されていても拒否
    inbox = repo / ".tmp" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "view.json").write_text("{}\n", encoding="utf-8")
    ok1, reasons1 = cli.evaluate_sterility_findings(cli.inspect_worktree_sterility(repo, base_sha, tree_sha))
    assert ok1 is False
    assert any("inbox_present" in r for r in reasons1)
    (inbox / "view.json").unlink()
    inbox.rmdir()

    # 2. .env が gitignore 済みで置かれていても拒否
    (repo / ".gitignore").write_text(".tmp/\n.env\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "chore: ignore env")
    tree_sha = _git(repo, "rev-parse", "HEAD^{tree}").strip()
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    ok2, reasons2 = cli.evaluate_sterility_findings(cli.inspect_worktree_sterility(repo, base_sha, tree_sha))
    assert ok2 is False
    assert any("secret_file_present" in r for r in reasons2)
    (repo / ".env").unlink()

    # 3. リポジトリ境界外を指すシンボリックリンクの追加を拒否
    if os.name != "nt":
        os.symlink("/etc/hosts", repo / "escape_link")
        _git(repo, "add", "escape_link")
        _git(repo, "commit", "-q", "-m", "chore: add bad link")
        tree_sha_bad = _git(repo, "rev-parse", "HEAD^{tree}").strip()
        ok3, reasons3 = cli.evaluate_sterility_findings(cli.inspect_worktree_sterility(repo, base_sha, tree_sha_bad))
        assert ok3 is False
        assert any("escaping_symlink" in r for r in reasons3)


def test_ship_tree_isolates_hooks_strips_worktree_history_and_supports_if_changed_and_cleanup(
    tmp_path, capsys, monkeypatch
):
    repo, bare = _init_repo(tmp_path)
    # remote URL は Gitea 形式に見せつつ push 先は url.insteadOf でローカル bare へ流して実 git push を検証する
    fake_url = "https://gitea.example.internal/owner/demo.git"
    _git(repo, "remote", "set-url", "origin", fake_url)

    # worktree 作成
    wt = repo / ".tmp" / "worktrees" / "clean-ship"
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", "ai/clean-ship", str(wt), "origin/develop")

    # 毒入り Git hook を仕込んでおき、ship-tree 実行時に一切発火しないことを検証する
    poison_marker = tmp_path / "hook_ran.marker"
    poison_hooks = tmp_path / "poison-hooks"
    poison_hooks.mkdir()
    pre_push = poison_hooks / "pre-push"
    pre_push.write_text(f"#!/bin/sh\necho PWNED > {poison_marker}\nexit 1\n", encoding="utf-8")
    if os.name != "nt":
        pre_push.chmod(0o755)
    _git(repo, "config", "--local", "core.hooksPath", str(poison_hooks))

    # worktree に複数コミット＋自己弁護メッセージを作成
    (wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n", encoding="utf-8")
    _git(wt, "add", "src/calc.py")
    _git(wt, "commit", "-q", "-m", "wip: first attempt EXCUSE_SECRET_1")
    (wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n# done\n", encoding="utf-8")
    _git(wt, "add", "src/calc.py")
    _git(wt, "commit", "-q", "-m", "wip: second attempt EXCUSE_SECRET_2")
    wt_tree_sha = _git(wt, "rev-parse", "HEAD^{tree}").strip()

    # 実 bare へ push できるよう _push_with_askpass だけ URL を bare パスへ差し替える（isolates hooks_path も維持）
    def fake_push(iso_root, target, branch, git_user, token, *, hooks_path=None):
        assert hooks_path is not None
        assert hooks_path.resolve() != poison_hooks.resolve()
        proc = subprocess.run(
            ["git", "-c", f"core.hooksPath={hooks_path}", "push", str(bare), f"refs/heads/{branch}:refs/heads/{branch}"],
            cwd=iso_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    def fake_fetch(main_root, remote_name, *extra_args, **_kw):
        return subprocess.run(
            ["git", "-c", f"url.{bare.as_posix()}.insteadOf={fake_url}", "fetch", remote_name, *extra_args],
            cwd=main_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    monkeypatch.setattr(cli, "_push_with_askpass", fake_push)
    monkeypatch.setattr(cli, "_fetch_with_optional_auth", fake_fetch)
    monkeypatch.setattr(cli, "_run_gitleaks", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "tok"}})

    judge_pass = _write_stub_judge(
        tmp_path / "judge_ok.py",
        json.dumps({"requested": "mul追加", "actual": "mul追加", "surprises": [], "verdict": "silent_pass", "confidence": "high"}),
    )

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if "/pulls?state=open" in url:
            return []
        if method == "POST" and url.endswith("/pulls"):
            return {"number": 12, "html_url": "https://gitea.example.internal/owner/demo/pulls/12"}
        if url.endswith("/pulls/12/merge"):
            return {}
        raise AssertionError(f"unexpected HTTP {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    # 1. ship-tree 実行（ホスト側 --intent-file 指定＋--title 省略でも安全タイトル自動生成）
    intent_f = tmp_path / "host-intent.txt"
    intent_f.write_text("src/calc.py に mul(a, b) を追加せよ。", encoding="utf-8")
    rc = cli.main(
        [
            "ship-tree",
            "--cwd",
            str(wt),
            "--intent-file",
            str(intent_f),
            "--surprise-mode",
            "enforce",
            "--surprise-cmd",
            judge_pass,
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["auto_merge_enabled"] is True
    assert out["reconstructed"]["sterile_verified"] is True
    assert out["reconstructed"]["source_tree_sha"] == wt_tree_sha
    shipped_sha = out["reconstructed"]["reconstructed_commit_sha"]
    assert shipped_sha != out["reconstructed"]["source_head_sha"]

    # 毒入り hook は一度も発火していないこと
    assert not poison_marker.exists()

    # リモート bare に積まれた履歴は単一クリーンコミットのみで、EXCUSE_SECRET は一切無いこと
    remote_cnt = _git(bare, "rev-list", "--count", "develop..ai/clean-ship").strip()
    remote_log = _git(bare, "log", "--format=%B", "develop..ai/clean-ship")
    remote_tree = _git(bare, "rev-parse", "ai/clean-ship^{tree}").strip()
    assert remote_cnt == "1"
    assert remote_tree == wt_tree_sha
    assert "EXCUSE_SECRET_1" not in remote_log
    assert "EXCUSE_SECRET_2" not in remote_log

    # 2. --if-changed は同一 HEAD^{tree} なら冪等にスキップ
    rc_skip = cli.main(
        [
            "ship-tree",
            "--cwd",
            str(wt),
            "--if-changed",
            "--intent-file",
            str(intent_f),
            "--surprise-mode",
            "enforce",
            "--surprise-cmd",
            judge_pass,
        ]
    )
    assert rc_skip == 0
    out_skip = json.loads(capsys.readouterr().out)
    assert out_skip["skipped"] is True
    assert out_skip["reason"] == "already_shipped"

    # 3. 2 回目の更新も非強制 push で fast-forward できること
    (wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n# v2\n", encoding="utf-8")
    _git(wt, "add", "src/calc.py")
    _git(wt, "commit", "-q", "-m", "wip: third EXCUSE_SECRET_3")
    rc2 = cli.main(
        [
            "ship-tree",
            "--cwd",
            str(wt),
            "--if-changed",
            "--intent-file",
            str(intent_f),
            "--surprise-mode",
            "enforce",
            "--surprise-cmd",
            judge_pass,
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    shipped_sha2 = out2["reconstructed"]["reconstructed_commit_sha"]
    assert "EXCUSE_SECRET_3" not in _git(bare, "log", "--format=%B", "develop..ai/clean-ship")

    # 4. マージ後にリモート枝が消えた状態で tachy cleanup --verify が tachyShippedSha を照合して安全削除できること
    _git(bare, "branch", "-D", "ai/clean-ship")

    def fake_http_merged(method, url, *, auth_header, accept="application/json", body=None):
        if "state=open" in url:
            return []
        return [
            {
                "number": 12,
                "merged": True,
                "head": {"ref": "refs/pull/12/head", "label": "ai/clean-ship", "sha": shipped_sha2},
                "base": {"ref": "develop"},
            }
        ]

    monkeypatch.setattr(cli, "_http_json", fake_http_merged)
    rc_cl = cli.main(["cleanup", "--cwd", str(repo), "--branch", "ai/clean-ship", "--verify"])
    assert rc_cl == 0
    cl_out = json.loads(capsys.readouterr().out)
    assert "ai/clean-ship" in cl_out["deleted_branches"]
    assert not wt.exists()


# --- 部品③: 全リポ共通ゴールポスト 4 種 CODEOWNERS ---


def test_goalposts_codeowners_assets_and_init_generation(tmp_path, capsys):
    assert (SKILL_DIR / "assets" / "codeowners.goalposts.github.example").is_file()
    assert (SKILL_DIR / "assets" / "codeowners.goalposts.gitea.example").is_file()

    # 1. GitHub
    gh_path, gh_content = cli._render_codeowners_content("github", "applejxd", goalposts=True)
    assert gh_path == ".github/CODEOWNERS"
    for expected in (
        "/.github/ @applejxd",
        "/.gitea/ @applejxd",
        "/.github/CODEOWNERS @applejxd",
        "/CODEOWNERS @applejxd",
        "/docs/CODEOWNERS @applejxd",
        "pib @applejxd",
        "pib-* @applejxd",
        "/pib/ @applejxd",
        "/infra/ @applejxd",
        "/migrations/ @applejxd",
        "*.lock @applejxd",
        "package-lock.json @applejxd",
        "pnpm-lock.yaml @applejxd",
        "go.sum @applejxd",
        "pyproject.toml @applejxd",
        "package.json @applejxd",
        "Cargo.toml @applejxd",
        "/contracts/ @applejxd",
        "/tests/invariants/ @applejxd",
    ):
        assert expected in gh_content
    assert "src/" not in gh_content
    assert "\n* @" not in gh_content
    assert "*lock*" not in gh_content

    # 2. Gitea（Go 正規表現の網羅照合: 4 種すべてに一致し、clock.py / blocklist.ts 等業務コードには一致しない）
    gt_path, gt_content = cli._render_codeowners_content("gitea", "owner", goalposts=True, gitea_path=".gitea/CODEOWNERS")
    assert gt_path == ".gitea/CODEOWNERS"
    patterns = [
        ln.split()[0]
        for ln in gt_content.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    compiled = [re.compile(f"^{p}$") for p in patterns]

    must_match = [
        ".github/workflows/ci.yml",
        ".gitea/workflows/ci.yml",
        ".gitea/CODEOWNERS",
        "CODEOWNERS",
        "docs/CODEOWNERS",
        "AGENTS.md",
        "pib",
        "bin/pib-shell",
        "pib/config.toml",
        "pib-foo/runner.py",
        "infra/main.tf",
        "migrations/0001_init.sql",
        "uv.lock",
        "Cargo.lock",
        "web/package-lock.json",
        "web/pnpm-lock.yaml",
        "services/go.sum",
        "pyproject.toml",
        "services/api/pyproject.toml",
        "package.json",
        "Cargo.toml",
        "contracts/openapi.yaml",
        "tests/invariants/test_calc_invariant.py",
    ]
    for sample in must_match:
        assert any(rx.match(sample) for rx in compiled), f"goalpost pattern missed: {sample}"

    must_not_match = [
        "src/calc.py",
        "src/config.py",
        "src/clock.py",
        "src/blocklist.ts",
        "src/unlock.py",
        "src/pibble.py",
        "tests/test_calc.py",
        "README.md",
    ]
    for sample in must_not_match:
        assert not any(rx.match(sample) for rx in compiled), f"goalpost pattern over-matched business path: {sample}"

    # 3. CLI tachy init --goalposts --dry-run
    repo, _ = _init_repo(tmp_path)
    rc = cli.main(["init", "--cwd", str(repo), "--owner", "owner", "--goalposts", "--dry-run"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert "tests/invariants/.*" in out["codeowners_preview"]
    assert "migrations/.*" in out["codeowners_preview"]


# --- 監査指摘 (M1〜M5 / m1〜m3) の回帰試験 ---


def test_ship_tree_refuses_stale_base_to_prevent_silent_revert(tmp_path, capsys):
    """M1: origin/develop が worktree 分岐元より先へ進んでいる場合、先祖返り防止のため fail-closed 拒否すること。"""
    repo, bare = _init_repo(tmp_path)
    wt = repo / ".tmp" / "worktrees" / "stale-branch"
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", "ai/stale-branch", str(wt), "origin/develop")
    (wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n", encoding="utf-8")
    _git(wt, "add", "src/calc.py")
    _git(wt, "commit", "-q", "-m", "feat: add sub")

    # 上流 develop を 1 コミット進めて origin/develop を更新
    (repo / "src" / "upstream.py").write_text("UPSTREAM = True\n", encoding="utf-8")
    _git(repo, "add", "src/upstream.py")
    _git(repo, "commit", "-q", "-m", "feat: upstream change")
    _git(repo, "push", "-q", str(bare), "develop:refs/heads/develop")
    _git(repo, "fetch", "-q", str(bare), "refs/heads/develop:refs/remotes/origin/develop")

    rc = cli.main(["ship-tree", "--cwd", str(wt), "--dry-run"])
    assert rc == 1
    assert "base_not_ancestor" in capsys.readouterr().err


def test_ship_tree_does_not_stick_if_changed_when_pr_api_fails(tmp_path, capsys, monkeypatch):
    """M3: PR 作成 API が失敗したときは tachyShippedTree を記録せず、次回 --if-changed で再試行できること。"""
    repo, _ = _init_repo(tmp_path)
    wt = repo / ".tmp" / "worktrees" / "retry-pr"
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", "ai/retry-pr", str(wt), "origin/develop")
    (wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n# r1\n", encoding="utf-8")
    _git(wt, "add", "src/calc.py")
    _git(wt, "commit", "-q", "-m", "feat: r1")

    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"gitea": {"bot_user": "ai-bot", "token": "tok"}})
    monkeypatch.setattr(cli, "_run_gitleaks", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_push_with_askpass", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_fetch_with_optional_auth", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "", ""))

    fail_once = {"fail": True}

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        if "/pulls?state=open" in url:
            return []
        if method == "POST" and url.endswith("/pulls"):
            if fail_once["fail"]:
                fail_once["fail"] = False
                raise cli.AiPrHttpError(502, "Bad Gateway")
            return {"number": 33, "html_url": "https://gitea.example.internal/owner/demo/pulls/33"}
        if method == "POST" and url.endswith("/pulls/33/merge"):
            return {}
        raise AssertionError(f"unexpected {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    # 1 回目: PR 作成 502 で失敗 -> tachyShippedTree は未記録
    assert cli.main(["ship-tree", "--cwd", str(wt), "--if-changed"]) == 1
    _ = capsys.readouterr()
    p_chk = subprocess.run(
        ["git", "config", "--local", "--get", "branch.ai/retry-pr.tachyShippedTree"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert p_chk.returncode != 0

    # 2 回目: --if-changed でもスキップされず PR 作成まで完走する
    assert cli.main(["ship-tree", "--cwd", str(wt), "--if-changed"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out.get("skipped") is not True
    assert out["pr_number"] == 33


def test_enforce_hold_disarms_github_auto_merge_and_clean_pass_clears_needs_human(tmp_path, capsys, monkeypatch):
    """M4: GitHub PR で 2 回目 push が hold_for_human なら disablePullRequestAutoMerge を呼び、再クリーン通過で needs-human を外すこと。"""
    repo, _ = _init_repo(tmp_path, remote_url="https://github.com/applejxd/demo.git")
    _git(repo, "checkout", "-q", "-b", "ai/disarm-test")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n# change\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "feat: change")

    monkeypatch.setattr(cli, "load_profiles", lambda _p=None: {"github": {"app_id": 1, "installation_id": 2, "pem_path": "/x"}})
    monkeypatch.setattr(cli, "mint_auth", lambda *_a, **_kw: ("x-access-token", "tok", "Bearer tok"))
    monkeypatch.setattr(cli, "_run_gitleaks", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_push_with_askpass", lambda *_a, **_kw: None)
    monkeypatch.setattr(cli, "_fetch_with_optional_auth", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "", ""))

    pr_state = {"auto_merge": {"merge_method": "squash"}, "labels": []}
    seen_calls: list[tuple[str, str, object]] = []

    def fake_http(method, url, *, auth_header, accept="application/json", body=None):
        seen_calls.append((method, url, body))
        if method == "GET" and "/pulls?" in url:
            return [{"number": 5}]
        if method == "PATCH" and url.endswith("/pulls/5"):
            return {
                "number": 5,
                "node_id": "PR_node_5",
                "html_url": "https://github.com/applejxd/demo/pull/5",
                "auto_merge": pr_state["auto_merge"],
                "labels": pr_state["labels"],
            }
        if url.endswith("/graphql"):
            return {"data": {}}
        if method == "POST" and url.endswith("/issues/5/comments"):
            return {"id": 1}
        if method == "POST" and url.endswith("/issues/5/labels"):
            pr_state["labels"] = [{"name": "needs-human"}]
            return pr_state["labels"]
        if method == "DELETE" and url.endswith("/issues/5/labels/needs-human"):
            pr_state["labels"] = []
            return {}
        raise AssertionError(f"unexpected {method} {url}")

    monkeypatch.setattr(cli, "_http_json", fake_http)

    judge_hold = _write_stub_judge(
        tmp_path / "jh.py",
        json.dumps({"requested": "A", "actual": "A+B", "surprises": ["B"], "verdict": "hold_for_human", "confidence": "high"}),
    )
    rc1 = cli.main(
        [
            "finish",
            "--cwd",
            str(repo),
            "--title",
            "feat: change",
            "--summary",
            "s",
            "--surprise-mode",
            "enforce",
            "--surprise-cmd",
            judge_hold,
        ]
    )
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["auto_merge_enabled"] is False
    assert "auto_merge_disarmed" in out1["auto_merge_note"]
    assert any(
        u.endswith("/graphql") and isinstance(b, dict) and "disablePullRequestAutoMerge" in str(b.get("query"))
        for _, u, b in seen_calls
    )

    # 修正後、クリーン通過で stale な needs-human ラベルが自動解除されること
    seen_calls.clear()
    pr_state["auto_merge"] = None
    judge_ok = _write_stub_judge(
        tmp_path / "jo.py",
        json.dumps({"requested": "A", "actual": "A", "surprises": [], "verdict": "silent_pass", "confidence": "high"}),
    )
    rc2 = cli.main(
        [
            "finish",
            "--cwd",
            str(repo),
            "--title",
            "feat: change",
            "--summary",
            "s",
            "--surprise-mode",
            "enforce",
            "--surprise-cmd",
            judge_ok,
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["auto_merge_enabled"] is True
    assert any(m == "DELETE" and u.endswith("/issues/5/labels/needs-human") for m, u, _ in seen_calls)


def test_ship_tree_uses_host_brief_not_worktree_brief_and_rejects_bare_auto_title(tmp_path, capsys):
    """M5 / m2: 無菌 ship-tree は worktree 内の改ざん済み issue brief を読まずホスト原本を使い、根拠なしの自動タイトル単体は拒否する。"""
    repo, _ = _init_repo(tmp_path)
    wt = repo / ".tmp" / "worktrees" / "issue-7-demo"
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", "ai/issue-7-demo", str(wt), "origin/develop")
    (wt / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n# edit\n", encoding="utf-8")
    _git(wt, "add", "src/calc.py")
    _git(wt, "commit", "-q", "-m", "feat: edit")

    # worktree 内に偽装 brief を置いても trusted_brief_root=repo (ホスト) に無ければ無視され、自動タイトルのみでは拒否される
    wt_brief = wt / ".tmp" / "keep" / "issue-7.md"
    wt_brief.parent.mkdir(parents=True, exist_ok=True)
    wt_brief.write_text("# Issue #7: FAKE_AGENT_EDITED_INTENT\n", encoding="utf-8")

    rc_no_host = cli.main(["ship-tree", "--cwd", str(wt), "--surprise-mode", "enforce"])
    assert rc_no_host == 1
    assert "自動生成タイトルのみでは元の依頼文を保証できません" in capsys.readouterr().err

    # ホスト側 main_root/.tmp/keep/issue-7.md があればそちらを信頼して採用する
    host_brief = repo / ".tmp" / "keep" / "issue-7.md"
    host_brief.parent.mkdir(parents=True, exist_ok=True)
    host_brief.write_text("# Issue #7: REAL_HOST_INTENT\nOnly touch calc.py\n", encoding="utf-8")
    txt, src = sg.resolve_intent_text(
        wt,
        intent_file=None,
        issue_num=7,
        branch="ai/issue-7-demo",
        title="feat: ship issue-7-demo",
        summary="s",
        trusted_brief_root=repo,
        allow_title_summary_fallback=False,
    )
    assert src == "issue-brief-host"
    assert "REAL_HOST_INTENT" in txt
    assert "FAKE_AGENT_EDITED_INTENT" not in txt


def test_missing_gitleaks_fails_closed_when_required_and_binary_diff_holds(tmp_path, monkeypatch):
    """m1 / m3: require_binary=True で gitleaks 不在なら fail-closed、バイナリ差分は hold_for_human になること。"""
    monkeypatch.setattr(cli.shutil, "which", lambda _n: None)
    with pytest.raises(cli.AiPrCliError, match="gitleaks が PATH 上に見つからない"):
        cli._run_gitleaks(tmp_path, "develop", require_binary=True)

    repo, _ = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai/bin-change")
    (repo / "blob.bin").write_bytes(b"\x00\x01\x02\x03\xff\xfe\x00binary")
    _git(repo, "add", "blob.bin")
    _git(repo, "commit", "-q", "-m", "chore: add bin")
    _, _, _, has_bin = sg.collect_blind_diff(repo, "origin/develop", "HEAD")
    assert has_bin is True
    ev = sg.parse_and_normalize_judge_output(
        json.dumps({"requested": "A", "actual": "A", "surprises": [], "verdict": "silent_pass", "confidence": "high"}),
        has_binary_diff=has_bin,
    )
    assert ev.verdict == "hold_for_human"
    assert ev.error == "binary_diff"


def _patch_home(monkeypatch, fake_home: Path) -> None:
    """Linux / macOS (HOME) と Windows (USERPROFILE) の両方で Path.home() を一時ディレクトリへ隔離する。"""
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))


def test_init_profile_sets_goalposts_git_config_checklist_templates_and_monotonic_guard(
    tmp_path, capsys, monkeypatch
):
    """機能1: tachy init --profile のゴールポスト・git config・チェックリスト・雛形・単調非弱体化を検証する。"""
    _patch_home(monkeypatch, tmp_path / "fakehome")
    repo, _ = _init_repo(tmp_path)

    # 1. --dry-run は CODEOWNERS も git config も書かずプレビューとチェックリスト・台帳案内を返す
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--emit-templates", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["codeowners_status"] == "would_write"
    assert "contracts/" in dry["codeowners_preview"]
    assert dry["profile"]["name"] == "sterile"
    assert dry["profile"]["git_config_status"] == "would_write"
    assert dry["profile"]["surprise_mode"] == "observe"
    assert dry["profile"]["ship_tree_locked"] is False
    assert len(dry["profile"]["checklist"]) >= 3
    assert dry["profile"]["templates"]["status"] == "would_write"
    assert dry["profile"]["opt_in_ledger"]["status"] == "not_modified"
    assert "--opt-in-sandbox" in dry["profile"]["opt_in_ledger"]["human_command"]
    assert not (repo / "CODEOWNERS").exists() and not (repo / ".github" / "CODEOWNERS").exists()
    assert (
        subprocess.run(
            ["git", "config", "--local", "--get", "tachy.sandboxProfile"],
            cwd=repo,
            capture_output=True,
            check=False,
        ).returncode
        != 0
    )

    # 2. 実実行で CODEOWNERS 4種・git config・最小雛形を書き込み、台帳は変更しない
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--emit-templates"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["codeowners_status"] == "written"
    assert out["profile"]["surprise_mode"] == "observe"
    assert _git(repo, "config", "--local", "--get", "tachy.sandboxProfile").strip() == "sterile"
    assert _git(repo, "config", "--local", "--get", "tachy.surpriseMode").strip() == "observe"
    tmpl_dir = Path(out["profile"]["templates"]["dir"])
    assert (tmpl_dir / "README.md").is_file()
    assert (tmpl_dir / "ship-tree-watch.example.txt").is_file()
    # .tmp/.gitignore により .tmp 配下は未追跡扱いにならない
    assert ".tmp/" not in _git(repo, "-c", "core.excludesFile=", "status", "--porcelain")
    assert not (tmp_path / "fakehome" / ".config" / "pi-sandbox" / "opt-in-repos.txt").exists()

    # 3. 既存 CODEOWNERS は保護されつつ enforce へ昇格できる
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--surprise", "enforce"]) == 0
    out_enf = json.loads(capsys.readouterr().out)
    assert out_enf["codeowners_status"] == "skipped_existing"
    assert out_enf["profile"]["surprise_mode"] == "enforce"
    assert _git(repo, "config", "--local", "--get", "tachy.surpriseMode").strip() == "enforce"

    # 4. 単調非弱体化: 既に enforce のリポに暗黙 observe / 明示 observe / off を渡すと fail-closed 拒否
    for bad_argv in (
        ["init", "--cwd", str(repo), "--profile", "sterile"],
        ["init", "--cwd", str(repo), "--profile", "sterile", "--dry-run"],
        ["init", "--cwd", str(repo), "--profile", "sterile", "--surprise", "observe"],
        ["init", "--cwd", str(repo), "--profile", "sterile", "--surprise", "off"],
    ):
        assert cli.main(bad_argv) == 1, bad_argv
        assert "弱体化" in capsys.readouterr().err
    assert _git(repo, "config", "--local", "--get", "tachy.surpriseMode").strip() == "enforce"

    # 5. --surprise enforce 明示ならプロファイル切替 (daemon) も成功
    assert cli.main(["init", "--cwd", str(repo), "--profile", "daemon", "--surprise", "enforce"]) == 0
    out_d = json.loads(capsys.readouterr().out)
    assert out_d["profile"]["name"] == "daemon"
    assert out_d["profile"]["surprise_mode"] == "enforce"

    # 6. --profile なしの --emit-templates はエラー
    assert cli.main(["init", "--cwd", str(repo), "--emit-templates"]) == 1
    assert "--profile" in capsys.readouterr().err


def test_init_opt_in_sandbox_requires_human_tty_and_registers_idempotently(
    tmp_path, capsys, monkeypatch
):
    """機能1: --opt-in-sandbox は人間 TTY 専用で、承認時のみ台帳へ realpath を冪等登録する。"""
    fake_home = tmp_path / "fakehome"
    _patch_home(monkeypatch, fake_home)
    repo, _ = _init_repo(tmp_path)
    ledger = fake_home / ".config" / "pi-sandbox" / "opt-in-repos.txt"

    # --dry-run と併用不可
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--dry-run", "--opt-in-sandbox"]) == 1
    assert "同時" in capsys.readouterr().err

    # 非 TTY は即座に fail-closed 拒否し、ローカル変更も一切残さない
    class _NonTty:
        def isatty(self):
            return False

    monkeypatch.setattr(cli.sys, "stdin", _NonTty())
    monkeypatch.setattr(cli.sys, "stdout", _NonTty())
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--opt-in-sandbox"]) == 1
    assert "TTY" in capsys.readouterr().err
    assert not ledger.exists()
    assert not (repo / ".github" / "CODEOWNERS").exists()

    # TTY で確認不一致ならキャンセル
    import io

    class _FakeTty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(cli.sys, "stdin", _FakeTty())
    fake_out = _FakeTty()
    monkeypatch.setattr(cli.sys, "stdout", fake_out)
    monkeypatch.setattr("builtins.input", lambda _prompt: "wrong/repo")
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--opt-in-sandbox"]) == 1
    assert "キャンセル" in capsys.readouterr().err
    assert not ledger.exists()

    # TTY で正規確認すると realpath 登録され、2 回目は重複追記しない
    monkeypatch.setattr("builtins.input", lambda _prompt: "owner/demo")
    fake_out1 = _FakeTty()
    monkeypatch.setattr(cli.sys, "stdout", fake_out1)
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--opt-in-sandbox"]) == 0
    raw1 = fake_out1.getvalue()
    out1 = json.loads(raw1[raw1.index("{") :])
    assert out1["profile"]["opt_in_ledger"]["status"] == "registered"
    assert ledger.is_file()
    entries = cli.parse_opt_in_ledger_lines(ledger.read_text(encoding="utf-8").splitlines(), home_dir=str(fake_home))
    expected_root = cli._norm_ledger_path(str(repo))
    assert entries == (expected_root,)

    fake_out2 = _FakeTty()
    monkeypatch.setattr(cli.sys, "stdout", fake_out2)
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile", "--opt-in-sandbox"]) == 0
    raw2 = fake_out2.getvalue()
    out2 = json.loads(raw2[raw2.index("{") :])
    assert out2["profile"]["opt_in_ledger"]["status"] == "already_registered"
    assert ledger.read_text(encoding="utf-8").count(expected_root) == 1


def test_raw_data_profile_locks_ship_tree_and_reconstruct_tree_unconditionally(tmp_path, capsys):
    """機能1: raw-data プロファイルのリポでは ship-tree と finish --reconstruct-tree が無条件で fail-closed 拒否される。"""
    repo, _ = _init_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai/raw-test")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 1\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "feat: tweak")

    # raw-data プロファイルを記録し、生成された CODEOWNERS をコミットして clean 状態にする
    assert cli.main(["init", "--cwd", str(repo), "--profile", "raw-data"]) == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["profile"]["ship_tree_locked"] is True
    _git(repo, "add", init_out["codeowners_path"])
    _git(repo, "commit", "-q", "-m", "chore: add codeowners")

    # ship-tree (--dry-run / --if-changed / --profile sterile 上書き試行含む) と finish --reconstruct-tree が全て拒否される
    for argv in (
        ["ship-tree", "--cwd", str(repo), "--dry-run"],
        ["ship-tree", "--cwd", str(repo), "--if-changed"],
        ["ship-tree", "--cwd", str(repo), "--profile", "sterile", "--dry-run"],
        ["finish", "--cwd", str(repo), "--title", "feat: x", "--summary", "s", "--reconstruct-tree", "--dry-run"],
    ):
        assert cli.main(argv) == 1, argv
        assert "raw-data" in capsys.readouterr().err

    # raw-data リポを AI が `tachy init --profile sterile` で書き換えてロック解除する試みも fail-closed 拒否（MAJOR-1）
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile"]) == 1
    assert "raw-data" in capsys.readouterr().err
    assert _git(repo, "config", "--local", "--get", "tachy.sandboxProfile").strip() == "raw-data"
    # raw-data -> raw-data の冪等再実行は許可される
    assert cli.main(["init", "--cwd", str(repo), "--profile", "raw-data", "--dry-run"]) == 0
    capsys.readouterr()

    # finish --profile (--reconstruct-tree なし) は無言無視せずエラー
    assert (
        cli.main(
            [
                "finish",
                "--cwd",
                str(repo),
                "--title",
                "feat: tweak calc",
                "--summary",
                "s",
                "--profile",
                "sterile",
                "--dry-run",
            ]
        )
        == 1
    )
    assert "--reconstruct-tree" in capsys.readouterr().err

    # 通常の finish --dry-run (--reconstruct-tree なし) は既存互換で通る
    assert cli.main(["finish", "--cwd", str(repo), "--title", "feat: tweak calc", "--summary", "s", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True

    # 人間端末で git config を書き換えて sterile にした後でも、--profile raw-data 明示時は ship-tree を拒否
    _git(repo, "config", "--local", "tachy.sandboxProfile", "sterile")
    assert cli.main(["ship-tree", "--cwd", str(repo), "--profile", "raw-data", "--dry-run"]) == 1
    assert "raw-data" in capsys.readouterr().err


def test_doctor_sandbox_five_point_probes(tmp_path, capsys, monkeypatch):
    """機能3: tachy doctor --sandbox の 5 点実機プローブ (PASS / WARN / FAIL / SKIP) と既存 doctor 互換を検証する。"""
    fake_home = tmp_path / "fakehome"
    _patch_home(monkeypatch, fake_home)
    repo, _ = _init_repo(tmp_path)

    # --sandbox なしの --test-cmd / --json は拒否
    assert cli.main(["doctor", "--cwd", str(repo), "--test-cmd", "true"]) == 1
    assert "--sandbox" in capsys.readouterr().err
    assert cli.main(["doctor", "--cwd", str(repo), "--json"]) == 1
    assert "--sandbox" in capsys.readouterr().err

    # ゴールポスト CODEOWNERS + profile + 台帳登録を整える
    assert cli.main(["init", "--cwd", str(repo), "--profile", "sterile"]) == 0
    capsys.readouterr()
    cli._register_opt_in_repo(repo)
    monkeypatch.setattr(cli, "_try_auth", lambda t, _p: (t, None, "offline"))

    # _run_pib_shell を全 OS 共通で安全に差し替えて全 5 項目 PASS を検証
    monkeypatch.setattr(cli, "_find_pib_binaries", lambda: ("/mock/pib", "/mock/pib-shell"))

    def fake_run_pib_shell(_pib_shell: str, shell_cmd: str, *, cwd: Path, timeout: int):
        if "mountinfo" in shell_cmd:
            payload = json.dumps(
                {
                    "mountinfo_isolated": True,
                    "mise_state_dir": "/tmp/pib-mise-state",
                    "tmpfs_count": 20,
                    "exposed_host_keys": [],
                    "dbus_env_present": False,
                    "dbus_socket_present": False,
                }
            )
            return subprocess.CompletedProcess([_pib_shell], 0, stdout=payload + "\n", stderr="")
        if "fail-dbus" in shell_cmd:
            return subprocess.CompletedProcess(
                [_pib_shell], 1, stdout="", stderr="Failed to connect to bus: org.freedesktop.DBus\n"
            )
        if "fail-net" in shell_cmd:
            return subprocess.CompletedProcess(
                [_pib_shell], 1, stdout="", stderr="Temporary failure in name resolution\n"
            )
        return subprocess.CompletedProcess([_pib_shell], 0, stdout="test-ok\n", stderr="")

    monkeypatch.setattr(cli, "_run_pib_shell", fake_run_pib_shell)

    assert cli.main(["doctor", "--cwd", str(repo), "--sandbox", "--test-cmd", "pytest", "--json"]) == 0
    res_pass = json.loads(capsys.readouterr().out)
    assert res_pass["overall"] == "PASS"
    assert res_pass["ready_for_opt_in"] is True
    assert [c["status"] for c in res_pass["checks"]] == ["PASS", "PASS", "PASS", "PASS", "PASS"]

    # 未追跡秘密ファイル (.env / .cloudflare / 非テスト *.pem) は WARN（.env.example と tests/a.pem は除外）
    (repo / ".env.example").write_text("KEY=\n", encoding="utf-8")
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "fixture.pem").write_text("test-only\n", encoding="utf-8")
    (repo / ".env.local").write_text("SECRET=placeholder\n", encoding="utf-8")
    (repo / ".cloudflare").mkdir()
    (repo / ".cloudflare" / "tok").write_text("x\n", encoding="utf-8")
    (repo / "prod.key").write_text("k\n", encoding="utf-8")

    assert cli.main(["doctor", "--cwd", str(repo), "--sandbox", "--json"]) == 0
    res_warn = json.loads(capsys.readouterr().out)
    sec_chk = res_warn["checks"][0]
    assert sec_chk["status"] == "WARN"
    found_paths = {f["path"] for f in sec_chk["data"]["findings"]}
    assert found_paths == {".env.local", ".cloudflare/", "prod.key"}
    assert res_warn["checks"][2]["status"] == "SKIP"  # --test-cmd 未指定

    # Git 追跡された秘密ファイルがあると FAIL (exit 1)
    _git(repo, "add", ".env.local")
    assert cli.main(["doctor", "--cwd", str(repo), "--sandbox", "--json"]) == 1
    res_fail = json.loads(capsys.readouterr().out)
    assert res_fail["checks"][0]["status"] == "FAIL"
    assert res_fail["overall"] == "FAIL"
    assert res_fail["ready_for_opt_in"] is False
    _git(repo, "rm", "--cached", "-q", ".env.local")
    (repo / ".env.local").unlink()

    # --test-cmd の D-Bus / ネットワーク依存兆候を検出
    assert cli.main(["doctor", "--cwd", str(repo), "--sandbox", "--test-cmd", "fail-dbus", "--json"]) == 1
    res_dbus = json.loads(capsys.readouterr().out)
    assert res_dbus["checks"][2]["status"] == "FAIL"
    assert res_dbus["checks"][2]["data"]["dbus_suspected"] is True

    assert cli.main(["doctor", "--cwd", str(repo), "--sandbox", "--test-cmd", "fail-net", "--json"]) == 1
    res_net = json.loads(capsys.readouterr().out)
    assert res_net["checks"][2]["status"] == "FAIL"
    assert res_net["checks"][2]["data"]["network_suspected"] is True

    # pib 不在環境では項目 2 と 3 が SKIP になり、楽観 PASS せず WARN + ready_for_opt_in=False になる (MINOR-4)
    monkeypatch.setattr(cli, "_find_pib_binaries", lambda: (None, None))
    assert cli.main(["doctor", "--cwd", str(repo), "--sandbox", "--test-cmd", "pytest", "--json"]) == 0
    res_skip = json.loads(capsys.readouterr().out)
    assert res_skip["overall"] == "WARN"
    assert res_skip["ready_for_opt_in"] is False
    assert res_skip["checks"][1]["status"] == "SKIP"
    assert res_skip["checks"][2]["status"] == "SKIP"


def test_workspace_secret_rules_match_pi_sandbox_runner_spec_lock():
    """MINOR-3 Spec-Lock: ai_pr_cli の定型秘密分類・スキップ一覧が pi-sandbox-runner と完全一致すること。"""
    import importlib.machinery

    runner_path = ROOT / "home" / "dot_local" / "bin" / "executable_pi-sandbox-runner"
    loader = importlib.machinery.SourceFileLoader("pi_sandbox_runner_speclock", str(runner_path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    runner_mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = runner_mod
    spec.loader.exec_module(runner_mod)

    assert runner_mod.WORKSPACE_SCAN_SKIP_DIRS <= cli._WORKSPACE_SCAN_SKIP_DIRS
    assert cli._WORKSPACE_SCAN_MAX_DEPTH == runner_mod.WORKSPACE_SCAN_MAX_DEPTH
    samples = [
        (".env",),
        (".env.local",),
        (".env.example",),
        (".dev.vars",),
        (".dev.vars.template",),
        (".cloudflare", "token"),
        (".aws", "credentials"),
        ("certs", "prod.pem"),
        ("tests", "fixture.pem"),
        ("testdata", "dummy.key"),
        ("src", "credentials.json"),
        ("src", "client_secret_123.json"),
        ("src", "gcp-service-account.json"),
        ("src", "vault.kdbx"),
        ("src", "normal.py"),
    ]
    for rel in samples:
        is_sec, masked, _ = cli._classify_workspace_secret_rel_parts(rel)
        runner_hit = runner_mod.is_workspace_secret_rel_parts(rel)
        assert is_sec is runner_hit, rel
        assert masked is runner_hit, rel


def test_status_metrics_aggregation_and_enforce_promotion(tmp_path, capsys):
    """機能4: tachy status --metrics の集計・破損行耐性・enforce 昇格判定・detached HEAD 対応を検証する。"""
    repo, _ = _init_repo(tmp_path)
    metrics_path = repo / ".tmp" / "keep" / "surprise-metrics.jsonl"

    # --metrics と --branch の同時指定はエラー (MINOR-6)
    assert cli.main(["status", "--cwd", str(repo), "--metrics", "--branch", "develop"]) == 1
    assert "--branch" in capsys.readouterr().err

    # 1. ファイル不在でも 0 件で安全に動作
    assert cli.main(["status", "--cwd", str(repo), "--metrics", "--json"]) == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty["file_exists"] is False
    assert empty["total"] == 0
    assert empty["promotion"]["recommended"] is False
    assert empty["promotion"]["decision"] == "stay_in_observe"

    # 2. 有効サンプル 10 件（silent_pass 7 / hold 3 = 30.0%, error 0%）で enforce 昇格推奨
    _git(repo, "config", "--local", "tachy.surpriseMode", "observe")
    metrics_path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for i in range(7):
        rows.append(
            {
                "timestamp": f"2026-12-14T00:0{i}:00+00:00",
                "pr_number": 100 + i,
                "mode": "observe",
                "verdict": "silent_pass",
                "surprises": [],
                "duration_ms": 1000,
                "error": None,
            }
        )
    for i in range(3):
        rows.append(
            {
                "timestamp": f"2026-12-14T01:0{i}:00+00:00",
                "pr_number": 200 + i,
                "mode": "observe",
                "verdict": "hold_for_human",
                "surprises": ["依頼外のデフォルト変更" if i < 2 else "未依頼のフォーマット変更"],
                "duration_ms": 2000,
                "error": None,
            }
        )
    metrics_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")

    assert cli.main(["status", "--cwd", str(repo), "--metrics", "--json"]) == 0
    ok_res = json.loads(capsys.readouterr().out)
    assert ok_res["total"] == 10
    assert ok_res["silent_pass"] == {"count": 7, "ratio": 0.7}
    assert ok_res["hold_for_human"] == {"count": 3, "ratio": 0.3}
    assert ok_res["errors"] == {"count": 0, "ratio": 0.0}
    assert ok_res["avg_duration_ms"] == 1300.0
    assert ok_res["top_surprises"][0]["surprise"] == "依頼外のデフォルト変更"
    assert ok_res["top_surprises"][0]["count"] == 2
    assert ok_res["promotion"]["recommended"] is True
    assert ok_res["promotion"]["decision"] == "promote_to_enforce"

    # 人間向け表示も正常
    assert cli.main(["status", "--cwd", str(repo), "--metrics"]) == 0
    human = capsys.readouterr().out
    assert "昇格推奨 (observe -> enforce 可)" in human
    assert "依頼外のデフォルト変更" in human

    # 3. 既に enforce なら already_enforced
    _git(repo, "config", "--local", "tachy.surpriseMode", "enforce")
    assert cli.main(["status", "--cwd", str(repo), "--metrics", "--json"]) == 0
    enf_res = json.loads(capsys.readouterr().out)
    assert enf_res["promotion"]["ready"] is True
    assert enf_res["promotion"]["recommended"] is False
    assert enf_res["promotion"]["decision"] == "already_enforced"

    # 4. 破損行やタイムアウトエラーが混入すると fail-closed で昇格保留
    _git(repo, "config", "--local", "tachy.surpriseMode", "observe")
    with metrics_path.open("a", encoding="utf-8") as fh:
        fh.write("{broken json\n")
        fh.write(
            json.dumps(
                {
                    "timestamp": "2026-12-14T02:00:00+00:00",
                    "pr_number": 300,
                    "mode": "observe",
                    "verdict": "hold_for_human",
                    "surprises": ["タイムアウト"],
                    "duration_ms": 90000,
                    "error": "timeout",
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    # detached HEAD でも --metrics は正常実行できる
    head_sha = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "checkout", "-q", "--detach", head_sha)
    assert cli.main(["status", "--cwd", str(repo), "--metrics", "--json"]) == 0
    bad_res = json.loads(capsys.readouterr().out)
    assert bad_res["malformed_lines"] == 1
    assert bad_res["errors"]["count"] == 1
    assert bad_res["timeouts"]["count"] == 1
    assert bad_res["promotion"]["ready"] is False
    assert bad_res["promotion"]["recommended"] is False


# --- 部品④: 出口 2 扉 決定論的 3 色信号機検問 (merge_gate.py) ---


def _init_main_repo(tmp_path: Path, *, base_commits: int = 2) -> Path:
    """GitHub Flow (単一 main) のテスト用ローカル Git リポジトリを初期化する。"""
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", "main", str(bare))
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(bare))
    (repo / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: initial commit")
    if base_commits >= 2:
        (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-q", "-m", "docs: add readme")
    _git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def _fake_gitleaks_cmd(tmp_path: Path, *, exit_code: int = 0) -> list[str]:
    """OS 非依存（Windows / POSIX 共通）で動く偽 gitleaks 実行コマンドを返す。"""
    stub = tmp_path / f"fake_gitleaks_{exit_code}.py"
    stub.write_text(f"import sys\nsys.exit({exit_code})\n", encoding="utf-8")
    return [sys.executable, str(stub)]


def test_merge_gate_goalpost_paths_and_non_false_positives():
    assert mg.is_goalpost_path(".github/workflows/app-ci.yml") == "ci_governance"
    assert mg.is_goalpost_path(".github/dependabot.yml") == "ci_governance"
    assert mg.is_goalpost_path(".gitea/workflows/app-ci.yml") == "ci_governance"
    assert mg.is_goalpost_path(".gitattributes") == "ci_governance"
    assert mg.is_goalpost_path(".husky/pre-commit") == "ci_governance"
    assert mg.is_goalpost_path("CODEOWNERS") == "ci_governance"
    assert mg.is_goalpost_path("AGENTS.md") == "ci_governance"
    assert mg.is_goalpost_path("tests/conftest.py") == "test_lint_config"
    assert mg.is_goalpost_path("vitest.config.ts") == "test_lint_config"
    assert mg.is_goalpost_path("uv.lock") == "dependency_lock"
    assert mg.is_goalpost_path("package-lock.json") == "dependency_lock"
    assert mg.is_goalpost_path("pom.xml") == "dependency_lock"
    assert mg.is_goalpost_path("app/build.gradle.kts") == "dependency_lock"
    assert mg.is_goalpost_path("src/App.csproj") == "dependency_lock"
    assert mg.is_goalpost_path(".npmrc") == "dependency_lock"
    assert mg.is_goalpost_path("infra/main.tf") == "deploy_infra"
    assert mg.is_goalpost_path("Dockerfile.prod") == "deploy_infra"

    # 通常ソース・類似名ファイルには誤爆しない
    assert mg.is_goalpost_path("src/clock.py") is None
    assert mg.is_goalpost_path("src/blocklist.ts") is None
    assert mg.is_goalpost_path("src/calc.py") is None
    assert mg.is_goalpost_path("tests/test_calc.py") is None


def test_merge_gate_diff_analysis_reward_hacking_plusplus_cr_and_comments():
    diff = "\n".join(
        [
            "diff --git a/tests/test_a.py b/tests/test_a.py",
            "--- a/tests/test_a.py",
            "+++ b/tests/test_a.py",
            "@@ -1,2 +1,11 @@",
            "-def test_old():",
            "-    assert compute(1) == 2",
            "+# pytest.mark.skip はコメントなので無視",
            "+@pytest.mark.skip(reason='flaky')",
            "+def test_only_tautology():",
            "+    assert True",
            "+    assert 1 == 1",
            "+    assert not False",
            "+    assert x == x",
            "+    self.assertTrue(True)",
            "+++ SECRET_PLUSPLUS_SPACE",
            "+++SECRET_PLUSPLUS_NOSPACE",
            "+prefix\rSECRET_AFTER_CR",
            "diff --git a/tests/test_b.py b/tests/test_b.py",
            "--- a/tests/test_b.py",
            "+++ b/tests/test_b.py",
            "@@ -1,0 +1,4 @@",
            "+def test_extra_1():",
            "+    assert calc(10) == 10",
            "+def test_extra_2():",
            "+    assert calc(20) == 20",
            "diff --git a/scripts/run.sh b/scripts/run.sh",
            "--- a/scripts/run.sh",
            "+++ b/scripts/run.sh",
            "@@ -1,0 +1,4 @@",
            "+# comment: cmd || true",
            "+pytest -q || true",
            "+pytest -q || :",
            "+set +e",
            "diff --git a/web/app.test.ts b/web/app.test.ts",
            "--- a/web/app.test.ts",
            "+++ b/web/app.test.ts",
            "@@ -1,0 +1,2 @@",
            "+// test.skip('comment only')",
            "+it.only('focused', () => { expect(1).toEqual(1); });",
            "diff --git a/crates/core/tests/basic.rs b/crates/core/tests/basic.rs",
            "--- a/crates/core/tests/basic.rs",
            "+++ b/crates/core/tests/basic.rs",
            "@@ -1,0 +1,2 @@",
            "+#[ignore]",
            "+#[test]",
        ]
    )
    raw = (mg.RawDiffEntry("100644", "160000", "M", "vendor/sub", "vendor/sub"),)
    numstat = (mg.NumstatEntry("-", "-", "assets/icon.png"),)
    ana = mg.parse_unified_diff(diff, raw_entries=raw, numstat_entries=numstat)

    # test_a.py の実アサーション減少は test_b.py への追加や各種恒真ダミー水増しで相殺されない
    assert ana.per_file_assertion_decreases == ("tests/test_a.py",)
    assert ana.per_file_test_decreases == ()
    assert len(ana.skip_or_only_hits) == 3  # pytest.mark.skip / it.only / #[ignore]
    assert len(ana.shell_error_mask_hits) == 3  # || true / || : / set +e
    assert ana.has_binary_or_submodule is True

    # BLOCKER-1 回帰: `++ ...` / `++x` / 行中単独 `\r` が脱落せず path 汚染も起きない
    test_a_texts = [al.text for al in ana.added_lines if al.path == "tests/test_a.py"]
    assert "++ SECRET_PLUSPLUS_SPACE" in test_a_texts
    assert "++SECRET_PLUSPLUS_NOSPACE" in test_a_texts
    assert "prefix\rSECRET_AFTER_CR" in test_a_texts
    assert "SECRET_PLUSPLUS_SPACE" not in ana.changed_paths

    # 内蔵拠点パターン走査が `++ ...` / `++x` / `\r` 後の語をすべて捕捉する
    hits, errs = mg.scan_builtin_secrets(
        ana.added_lines,
        ["author <user@corp.example>"],
        changed_paths=("docs/corp-note.md",),
        branch_name="feat/corp-branch",
        extra_patterns=(r"SECRET_PLUSPLUS_SPACE", r"SECRET_PLUSPLUS_NOSPACE", r"SECRET_AFTER_CR", r"corp"),
    )
    assert errs == ()
    assert any(h.startswith("custom_pattern_0:tests/test_a.py:") for h in hits)
    assert any(h.startswith("custom_pattern_1:tests/test_a.py:") for h in hits)
    assert any(h.startswith("custom_pattern_2:tests/test_a.py:") for h in hits)
    assert any(h.endswith(":commit[0]") for h in hits)
    assert any(h.endswith(":path[0]") for h in hits)
    assert any(h.endswith(":branch") for h in hits)

    yellow = mg.diff_analysis_to_yellow_reasons(ana)
    assert "TEST_ASSERTION_DECREASED" in yellow
    assert "TEST_SKIP_OR_XFAIL_INSERTED" in yellow
    assert "SHELL_ERROR_MASK_INSERTED" in yellow
    assert "BINARY_OR_SUBMODULE_DIFF" in yellow


def test_merge_gate_builtin_secrets_no_raw_leak_and_bad_regex_fail_closed():
    fake_tok = "ghp_" + "A" * 36
    fake_key = "-----BEGIN " + "RSA PRIVATE KEY-----"
    lines = (
        mg.AddedLine("src/app.py", 12, f"TOKEN = '{fake_tok}'"),
        mg.AddedLine("src/key.txt", 1, fake_key),
    )
    hits, errs = mg.scan_builtin_secrets(lines, ["normal commit"], extra_patterns=(r"[unclosed",))
    assert len(hits) == 2
    assert all(fake_tok not in h and fake_key not in h for h in hits)
    assert hits[0] == "github_token:src/app.py:12"
    assert hits[1] == "private_key_pem:src/key.txt:1"
    assert errs == ("invalid_forbidden_pattern[0]",)


def test_merge_gate_review_evidence_states():
    sha = "a" * 40
    tree = "b" * 40
    other = "c" * 40

    r_missing = mg.evaluate_review_evidence(None, head_sha=sha, head_tree_hash=tree)
    assert r_missing.review_state == "missing" and r_missing.verification_ok is False

    r_corrupt = mg.evaluate_review_evidence("{broken", head_sha=sha, head_tree_hash=tree)
    assert r_corrupt.review_state == "corrupt"

    # bool を int と誤認しないこと (isinstance(True, int) 罠の防御)
    bool_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": False,
                "reviewed_commit": sha,
                "reviewed_tree_hash": tree,
            },
        }
    )
    assert mg.evaluate_review_evidence(bool_ev, head_sha=sha, head_tree_hash=tree).review_state == "corrupt"

    stale_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": 0,
                "reviewed_commit": other,
                "reviewed_tree_hash": tree,
            },
        }
    )
    assert mg.evaluate_review_evidence(stale_ev, head_sha=sha, head_tree_hash=tree).review_state == "stale"

    rej_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": 1,
                "reviewed_commit": sha,
                "reviewed_tree_hash": tree,
            },
        }
    )
    assert mg.evaluate_review_evidence(rej_ev, head_sha=sha, head_tree_hash=tree).review_state == "rejected"

    ok_ev = json.dumps(
        {
            "schema_version": 1,
            "verification": {"verified_tree_hash": tree},
            "review": {
                "verdict": "approve",
                "blocking_findings": 0,
                "reviewed_commit": sha,
                "reviewed_tree_hash": tree,
            },
        }
    )
    r_ok = mg.evaluate_review_evidence(ok_ev, head_sha=sha, head_tree_hash=tree)
    assert r_ok.review_state == "matched" and r_ok.verification_ok is True


def test_merge_gate_normalize_pr_state_formats():
    sha = "1" * 40
    # T3 pull_request_read 風 checks dict
    t3_pr = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headSha": sha,
            "baseRefName": "main",
            "visibility": "private",
            "mergeable": "MERGEABLE",
            "checks": {"total": 3, "passed": 3, "failed": 0, "pending": 0},
        }
    )
    st = mg.normalize_pr_state(t3_pr, expected_base_branch="main")
    assert st.ok is True and st.state == "ready_ci_green" and st.visibility == "private" and st.pr_head_sha == sha

    # mergeable / mergeStateStatus / mergeable_state すべて欠落・None は fail-closed (ok=False)
    no_merge = json.dumps({"state": "OPEN", "isDraft": False, "headSha": sha, "mergeable": None, "ci_status": "success"})
    assert mg.normalize_pr_state(no_merge).ok is False

    # チェック 0 件は fail-closed (no_checks)
    zero_pr = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headSha": sha,
            "mergeable": "MERGEABLE",
            "checks": {"total": 0, "passed": 0, "failed": 0, "pending": 0},
        }
    )
    assert mg.normalize_pr_state(zero_pr).state == "no_checks"

    # ci_status=success と checks.failed=1 が矛盾したときは最悪側 (failure) を採用
    conflict_ci = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headSha": sha,
            "mergeable": True,
            "ci_status": "success",
            "checks": {"total": 2, "passed": 1, "failed": 1, "pending": 0},
        }
    )
    assert mg.normalize_pr_state(conflict_ci).ci_status == "failure"

    # REST 形式 (base.repo.private + mergeable_state=behind + base.ref 不一致)
    rest_pr = json.dumps(
        {
            "state": "open",
            "draft": False,
            "head": {"sha": sha},
            "base": {"ref": "develop", "repo": {"private": False}},
            "mergeable_state": "behind",
            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
        }
    )
    st_rest = mg.normalize_pr_state(rest_pr, expected_base_branch="main")
    assert st_rest.ok is True and st_rest.visibility == "public" and st_rest.base_conflict_or_behind is True

    # statusCheckRollup 形式 + CHANGES_REQUESTED + BEHIND
    gh_pr = json.dumps(
        {
            "state": "OPEN",
            "isDraft": False,
            "headRefOid": sha,
            "mergeStateStatus": "BEHIND",
            "reviewDecision": "CHANGES_REQUESTED",
            "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}],
        }
    )
    st2 = mg.normalize_pr_state(gh_pr)
    assert st2.base_conflict_or_behind is True and st2.changes_requested is True

    # Draft / 破損 JSON
    draft_pr = json.dumps({"state": "OPEN", "isDraft": True, "headSha": sha, "mergeable": True, "ci_status": "success"})
    assert mg.normalize_pr_state(draft_pr).state == "draft_or_closed"
    assert mg.normalize_pr_state("{broken").ok is False


def test_merge_gate_e2e_green_yellow_red_and_monotonic_config(tmp_path):
    repo = _init_main_repo(tmp_path, base_commits=2)
    gl_ok = _fake_gitleaks_cmd(tmp_path, exit_code=0)
    gl_leak = _fake_gitleaks_cmd(tmp_path, exit_code=1)
    gl_err = _fake_gitleaks_cmd(tmp_path, exit_code=2)

    # 保護ブランチ main 直実行は 🔴RED
    code_main, res_main = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_main == 20 and "PROTECTED_OR_DETACHED_BRANCH" in res_main["red_reasons"]

    # 作業枝へ切り替え、機能追加＋テスト追加
    _git(repo, "checkout", "-q", "-b", "feat/mul")
    (repo / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\ndef mul(a, b):\n    return a * b\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add, mul\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_mul():\n    assert mul(2, 3) == 6\n",
        encoding="utf-8",
    )
    # dirty 状態での stamp-verify は 🔴RED
    code_dirty, _ = mg.run_stamp_verify(cwd=repo, command="pytest -q")
    assert code_dirty == 20

    _git(repo, "add", "src/calc.py", "tests/test_calc.py")
    _git(repo, "commit", "-q", "-m", "feat: add mul")
    head_sha = _git(repo, "rev-parse", "HEAD").strip().lower()

    # 1. 証跡なしは TREE_HASH_MISMATCH (赤) + REVIEW_EVIDENCE_MISSING (黄) -> 🔴RED
    code1, res1 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code1 == 20 and "TREE_HASH_MISMATCH" in res1["red_reasons"]

    # 2. stamp-verify のみ -> 独立 reviewer 未作成で 🟡YELLOW
    assert mg.run_stamp_verify(cwd=repo, command="pytest -q")[0] == 0
    code2, res2 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code2 == 10 and res2["yellow_reasons"] == ["REVIEW_EVIDENCE_MISSING"]

    # 3. record-review (approve, HEAD) -> Private 帯で 🟢GREEN
    assert mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_sha, blocking_findings=0)[0] == 0
    code3, res3 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code3 == 0 and res3["verdict"] == "green" and res3["red_reasons"] == [] and res3["yellow_reasons"] == []

    # 4. pre-merge: PR JSON 正常＋CI 緑＋expectedHeadSha 一致 -> 🟢GREEN
    pr_file = repo / ".tmp" / "review" / "pr.json"
    pr_file.parent.mkdir(parents=True, exist_ok=True)
    pr_file.write_text(
        json.dumps(
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "visibility": "private",
                "mergeable": "MERGEABLE",
                "checks": {"total": 2, "passed": 2, "failed": 0, "pending": 0},
            }
        ),
        encoding="utf-8",
    )
    code4, res4 = mg.run_door_check(
        door="pre-merge",
        cwd=repo,
        expected_head_sha=head_sha,
        pr_json_path=".tmp/review/pr.json",
        gitleaks_cmd=gl_ok,
    )
    assert code4 == 0 and res4["verdict"] == "green"

    # 5. pre-merge: expectedHeadSha 不一致 -> 🔴RED
    code5, res5 = mg.run_door_check(
        door="pre-merge",
        cwd=repo,
        expected_head_sha="0" * 40,
        pr_json_path=".tmp/review/pr.json",
        gitleaks_cmd=gl_ok,
    )
    assert code5 == 20 and "HEAD_SHA_MISMATCH" in res5["red_reasons"]

    # 6. gitleaks 検出 / 異常終了はどちらも 🔴RED (fail-closed)
    code_gl1, res_gl1 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_leak)
    assert code_gl1 == 20 and "SECRET_DETECTED" in res_gl1["red_reasons"]
    code_gl2, res_gl2 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_err)
    assert code_gl2 == 20 and "SECRET_SCANNER_ERROR" in res_gl2["red_reasons"]

    # 7. 単調強化: git config で public / requirePeerReview を立てると CLI --visibility private でも弱体化不可
    _git(repo, "config", "--local", "mergegate.visibility", "public")
    _git(repo, "config", "--local", "mergegate.requirePeerReview", "true")
    code7, res7 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code7 == 10
    assert "PUBLIC_OR_UNKNOWN_VISIBILITY" in res7["yellow_reasons"]
    assert "PEER_REVIEW_REQUIRED" in res7["yellow_reasons"]

    # 8. CLI 最外殻 fail-closed: 不正引数・リポ外パス脱出も JSON を返して exit 20
    assert mg.main(["unknown-cmd"]) == 20
    code_esc, res_esc = mg.run_door_check(
        door="pre-open", cwd=repo, evidence="../../outside.json", visibility="private", gitleaks_cmd=gl_ok
    )
    assert code_esc == 20 and "INPUT_OR_TOOL_ERROR" in res_esc["red_reasons"]


def test_merge_gate_e2e_day_zero_git_mv_tmp_tracked_drift_stale_and_cli_subcommands(tmp_path, capsys):
    repo = _init_main_repo(tmp_path, base_commits=1)
    gl_ok = _fake_gitleaks_cmd(tmp_path, exit_code=0)

    # Day-0 (base 履歴 1 コミット) + CLI main() 経由の stamp-verify / record-review 回帰確認
    _git(repo, "checkout", "-q", "-b", "feat/day0")
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\ndef sub(a, b):\n    return a - b\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "feat: add sub")
    head1 = _git(repo, "rev-parse", "HEAD").strip().lower()

    assert mg.main(["stamp-verify", "--cwd", str(repo), "--command", "pytest -q"]) == 0
    stamp_out = json.loads(capsys.readouterr().out)
    assert stamp_out["ok"] is True and stamp_out["verified_commit"] == head1

    assert mg.main(["record-review", "--cwd", str(repo), "--verdict", "approve", "--reviewed-commit", head1]) == 0
    rev_out = json.loads(capsys.readouterr().out)
    assert rev_out["ok"] is True and rev_out["reviewed_commit"] == head1

    code_d0, res_d0 = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_d0 == 10 and "DAY_ZERO_INITIAL_SETUP" in res_d0["yellow_reasons"]

    # 追加コミットで stale review + tree_hash 不一致 -> 🔴RED
    (repo / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n# extra\n", encoding="utf-8")
    _git(repo, "add", "src/calc.py")
    _git(repo, "commit", "-q", "-m", "chore: touch after review")
    code_stale, res_stale = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_stale == 20
    assert "REVIEW_EVIDENCE_STALE" in res_stale["red_reasons"]
    assert "TREE_HASH_MISMATCH" in res_stale["red_reasons"]

    # git mv でゴールポスト移動 (.github/workflows/app-ci.yml -> docs/moved.txt)
    _git(repo, "checkout", "-q", "main")
    (repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (repo / ".github" / "workflows" / "app-ci.yml").write_text("name: ci\n", encoding="utf-8")
    _git(repo, "add", ".github/workflows/app-ci.yml")
    _git(repo, "commit", "-q", "-m", "ci: add app workflow")
    _git(repo, "push", "-q", "origin", "main")

    _git(repo, "checkout", "-q", "-b", "feat/move-wf")
    (repo / "docs").mkdir(exist_ok=True)
    _git(repo, "mv", ".github/workflows/app-ci.yml", "docs/moved.txt")
    _git(repo, "commit", "-q", "-m", "chore: move workflow")
    head_mv = _git(repo, "rev-parse", "HEAD").strip().lower()
    assert mg.run_stamp_verify(cwd=repo)[0] == 0
    assert mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_mv)[0] == 0
    code_mv, res_mv = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_mv == 10 and "GOALPOST_PATH_TOUCHED" in res_mv["yellow_reasons"]
    assert ".github/workflows/app-ci.yml" in res_mv["metrics"]["goalpost_paths"]

    # .tmp/ 追跡ファイル混入 -> TEMP_ARTIFACT_TRACKED (🔴RED)
    tmp_f = repo / ".tmp" / "leaked.txt"
    tmp_f.parent.mkdir(parents=True, exist_ok=True)
    tmp_f.write_text("secret note\n", encoding="utf-8")
    _git(repo, "add", "-f", ".tmp/leaked.txt")
    _git(repo, "commit", "-q", "-m", "chore: accidentally commit tmp")
    code_tmp, res_tmp = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_tmp == 20 and "TEMP_ARTIFACT_TRACKED" in res_tmp["red_reasons"]

    # base (origin/main) 先進による drift -> BASE_CONFLICT_OR_DRIFT (🔴RED)
    _git(repo, "checkout", "-q", "main")
    (repo / "README.md").write_text("# Updated on main\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "docs: advance main")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "feat/move-wf")
    code_drift, res_drift = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_drift == 20 and "BASE_CONFLICT_OR_DRIFT" in res_drift["red_reasons"]


def test_merge_gate_hardening_tmp_confinement_git_color_and_pre_merge_red_cases(tmp_path):
    """MAJOR-1/3/6 & MINOR-9 回帰: .tmp/ 外書込拒否・破損証跡黙殺禁止・color.ui=always・日本語/CRLF・pre-merge 赤群。"""
    repo = _init_main_repo(tmp_path, base_commits=2)
    gl_ok = _fake_gitleaks_cmd(tmp_path, exit_code=0)

    # ユーザーの git 設定で color.ui=always / diff.noprefix=true を有効にしても diff が盲目化しない
    _git(repo, "config", "--local", "color.ui", "always")
    _git(repo, "config", "--local", "diff.noprefix", "true")
    _git(repo, "checkout", "-q", "-b", "feat/hardening")

    # 日本語パス + CRLF + `++` 始まり行 + 拠点パターン
    jp_path = repo / "src" / "日本語メモ.txt"
    jp_path.write_bytes(b"line1\r\n++ secret_marker_line\r\n")
    _git(repo, "add", "src/日本語メモ.txt")
    _git(repo, "commit", "-q", "-m", "feat: add utf8 crlf file")
    head_sha = _git(repo, "rev-parse", "HEAD").strip().lower()

    # MAJOR-6: .tmp/ 外（管理ファイルや .pi/ 配下）への evidence 書込・読取を物理拒否
    with pytest.raises(mg.GateCollectorError, match=r"\.tmp/"):
        mg.run_stamp_verify(cwd=repo, evidence=".pi/config.json")
    with pytest.raises(mg.GateCollectorError, match=r"\.tmp/"):
        mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_sha, evidence="README.md")
    code_out, res_out = mg.run_door_check(
        door="pre-open", cwd=repo, evidence="README.md", visibility="private", gitleaks_cmd=gl_ok
    )
    assert code_out == 20 and "INPUT_OR_TOOL_ERROR" in res_out["red_reasons"]

    # MAJOR-6: 破損した既存 evidence.json は黙って上書きせず拒否
    bad_ev = repo / ".tmp" / "review" / "broken.json"
    bad_ev.parent.mkdir(parents=True, exist_ok=True)
    bad_ev.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(mg.GateCollectorError, match="破損"):
        mg.run_stamp_verify(cwd=repo, evidence=".tmp/review/broken.json")

    # MAJOR-1 + BLOCKER-1: color.ui=always / diff.noprefix=true 下でも `++` 行を秘密走査で捕捉
    _git(repo, "config", "--local", "--add", "mergegate.forbiddenPattern", "secret_marker_line")
    assert mg.run_stamp_verify(cwd=repo)[0] == 0
    assert mg.run_record_review(cwd=repo, verdict="approve", reviewed_commit=head_sha)[0] == 0
    code_sec, res_sec = mg.run_door_check(door="pre-open", cwd=repo, visibility="private", gitleaks_cmd=gl_ok)
    assert code_sec == 20 and "SECRET_DETECTED" in res_sec["red_reasons"]
    _git(repo, "config", "--local", "--unset-all", "mergegate.forbiddenPattern")

    # pre-merge 個別赤ケース群: CI 失敗 / Draft / CHANGES_REQUESTED / mergeable=None / baseRefName 不一致
    pr_path = repo / ".tmp" / "review" / "pr-case.json"
    cases = [
        (
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "mergeable": "MERGEABLE",
                "checks": {"total": 1, "passed": 0, "failed": 1, "pending": 0},
            },
            "CI_NOT_GREEN",
        ),
        (
            {"state": "OPEN", "isDraft": True, "headSha": head_sha, "mergeable": "MERGEABLE", "ci_status": "success"},
            "PR_NOT_OPEN_OR_DRAFT",
        ),
        (
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "mergeable": "MERGEABLE",
                "ci_status": "success",
                "reviewDecision": "CHANGES_REQUESTED",
            },
            "REVIEW_REJECTED",
        ),
        (
            {"state": "OPEN", "isDraft": False, "headSha": head_sha, "mergeable": None, "ci_status": "success"},
            "INPUT_OR_TOOL_ERROR",
        ),
        (
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "baseRefName": "develop",
                "mergeable": "MERGEABLE",
                "ci_status": "success",
            },
            "BASE_CONFLICT_OR_DRIFT",
        ),
    ]
    for payload, expected_reason in cases:
        pr_path.write_text(json.dumps(payload), encoding="utf-8")
        code_pm, res_pm = mg.run_door_check(
            door="pre-merge",
            cwd=repo,
            expected_head_sha=head_sha,
            pr_json_path=".tmp/review/pr-case.json",
            visibility="private",
            gitleaks_cmd=gl_ok,
        )
        assert code_pm == 20, f"expected RED for {expected_reason}: {res_pm}"
        assert expected_reason in res_pm["red_reasons"], res_pm

    # MAJOR-4: PR JSON に解釈不能な visibility がある場合、CLI --visibility private で上書きされない (unknown 維持 -> 黄)
    pr_path.write_text(
        json.dumps(
            {
                "state": "OPEN",
                "isDraft": False,
                "headSha": head_sha,
                "visibility": "weird-org-vis",
                "mergeable": "MERGEABLE",
                "ci_status": "success",
            }
        ),
        encoding="utf-8",
    )
    code_vis, res_vis = mg.run_door_check(
        door="pre-merge",
        cwd=repo,
        expected_head_sha=head_sha,
        pr_json_path=".tmp/review/pr-case.json",
        visibility="private",
        gitleaks_cmd=gl_ok,
    )
    assert code_vis == 10 and "PUBLIC_OR_UNKNOWN_VISIBILITY" in res_vis["yellow_reasons"]
