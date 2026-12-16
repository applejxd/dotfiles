"""home/dot_agents/skills/review-loop/scripts/bundle.py: 入口バンドラーと版封印照合の試験。

NOTE: 3 OS CI（.github/workflows/ci.yml）および scripts/verify.py の選択実行規則は
本ファイル名（test_review_converge.py）を参照しているため、ワークフロー非変更のまま
全 OS で継続検証できるようファイル名を維持している。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "home" / "dot_agents" / "skills" / "review-loop" / "scripts" / "bundle.py"

_spec = importlib.util.spec_from_file_location("review_bundle_under_test", SCRIPT)
assert _spec and _spec.loader
bd = importlib.util.module_from_spec(_spec)
sys.modules["review_bundle_under_test"] = bd
_spec.loader.exec_module(bd)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.excludesFile", str(tmp_path / "empty_excludes"))
    (tmp_path / "empty_excludes").write_text("", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    (repo / "src" / "other.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _run_cli(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_pack_round1_collects_diff_untracked_and_preserves_real_index(tmp_path: Path):
    repo = _init_repo(tmp_path)
    # tracked の staged 変更・unstaged 変更・untracked 新規ファイル・.gitignore 対象を混ぜる
    (repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (repo / "skip.ignored").write_text("ignore me\n", encoding="utf-8")
    (repo / "src" / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    (repo / "src" / "other.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "src" / "new_mod.py").write_text("NEW = True\n", encoding="utf-8")

    staged_before = _git(repo, "diff", "--cached", "--name-only")
    vlog = tmp_path / "verify_raw.log"
    vlog.write_text("line1\n2 passed\n", encoding="utf-8")

    run_dir = repo / ".tmp" / "review-loop" / "run-01"
    manifest = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base="HEAD",
        scope=None,
        verify_cmd="pytest -q",
        verify_exit=0,
        verify_log=vlog,
    )

    # 本物の .git/index が変わっていないこと
    assert _git(repo, "diff", "--cached", "--name-only") == staged_before

    assert manifest["round"] == 1
    assert manifest["prev_tree_hash"] is None
    assert manifest["files"]["delta_patch"] is None
    assert manifest["changed_files"] == ["src/app.py", "src/other.py"]
    assert manifest["untracked_files"] == [".gitignore", "src/new_mod.py"]
    assert "skip.ignored" not in manifest["untracked_files"]
    # .gitignore に .tmp が無くても run_dir 自身は untracked に入らない
    assert not any(p.startswith(".tmp/") for p in manifest["untracked_files"])
    assert manifest["verify"] == {
        "cmd": "pytest -q",
        "exit_code": 0,
        "passed": True,
        "log": "r1/verify.log",
    }

    base_patch = (run_dir / "r1" / "base.patch").read_text(encoding="utf-8")
    assert "return 'hello'" in base_patch
    assert "VALUE = 2" in base_patch
    assert (run_dir / "r1" / "untracked.txt").read_text(encoding="utf-8") == (
        ".gitignore\nsrc/new_mod.py\n"
    )
    assert (run_dir / "r1" / "verify.log").read_text(encoding="utf-8") == "line1\n2 passed\n"

    # run_dir に追加ファイル（state.md 等）が増えても tree_hash が揺れない
    (run_dir / "state.md").write_text("- [ ] P1 R1-1 src/app.py:1\n", encoding="utf-8")
    seal = bd.verify_seal(repo=repo, run_dir=run_dir)
    assert seal["ok"] is True
    assert seal["tree_matches"] is True
    assert seal["verify_passed"] is True


def test_pack_round2_generates_delta_for_tracked_and_untracked_and_inherits_meta(tmp_path: Path):
    repo = _init_repo(tmp_path)
    (repo / "src" / "app.py").write_text("def greet():\n    return 'v1'\n", encoding="utf-8")
    (repo / "src" / "untracked.py").write_text("X = 1\n", encoding="utf-8")
    run_dir = repo / ".tmp" / "review-loop" / "run-02"

    m1 = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base="HEAD",
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )

    # R1 の後に tracked と untracked の両方を修正
    (repo / "src" / "app.py").write_text("def greet():\n    return 'v2'\n", encoding="utf-8")
    (repo / "src" / "untracked.py").write_text("X = 2\n", encoding="utf-8")

    # R2 は --base 省略で meta.json から継承される
    m2 = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=2,
        base=None,
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )

    assert m2["base_sha"] == m1["base_sha"]
    assert m2["prev_tree_hash"] == m1["tree_hash"]
    assert m2["tree_hash"] != m1["tree_hash"]
    assert m2["files"]["delta_patch"] == "r2/delta.patch"

    delta = (run_dir / "r2" / "delta.patch").read_text(encoding="utf-8")
    assert "-    return 'v1'" in delta and "+    return 'v2'" in delta
    assert "-X = 1" in delta and "+X = 2" in delta


def test_verify_seal_detects_post_seal_edits_and_failed_verify(tmp_path: Path):
    repo = _init_repo(tmp_path)
    run_dir = repo / ".tmp" / "review-loop" / "run-03"
    (repo / "src" / "app.py").write_text("def greet():\n    return 'fixed'\n", encoding="utf-8")

    bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base="HEAD",
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )
    assert bd.verify_seal(repo=repo, run_dir=run_dir)["ok"] is True

    # 封印後に編集が入ると不一致
    (repo / "src" / "app.py").write_text("def greet():\n    return 'tampered'\n", encoding="utf-8")
    res = bd.verify_seal(repo=repo, run_dir=run_dir)
    assert res["ok"] is False
    assert res["tree_matches"] is False
    assert res["verify_passed"] is True
    assert any("変化しています" in r for r in res["reasons"])

    # 元に戻せば再び一致
    (repo / "src" / "app.py").write_text("def greet():\n    return 'fixed'\n", encoding="utf-8")
    assert bd.verify_seal(repo=repo, run_dir=run_dir)["ok"] is True

    # 検証失敗（exit_code=1）のラウンドは ok=False
    bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=2,
        base=None,
        scope=None,
        verify_cmd="pytest",
        verify_exit=1,
        verify_log=None,
    )
    res2 = bd.verify_seal(repo=repo, run_dir=run_dir, round_num=2)
    assert res2["ok"] is False
    assert res2["tree_matches"] is True
    assert res2["verify_passed"] is False
    assert any("失敗しています" in r for r in res2["reasons"])

    # 検証結果未記録のラウンドも ok=False
    bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=3,
        base=None,
        scope=None,
        verify_cmd=None,
        verify_exit=None,
        verify_log=None,
    )
    res3 = bd.verify_seal(repo=repo, run_dir=run_dir)
    assert res3["round"] == 3
    assert res3["ok"] is False
    assert any("記録されていません" in r for r in res3["reasons"])


def test_scope_isolates_outside_edits_and_handles_deleted_tracked_file(tmp_path: Path):
    repo = _init_repo(tmp_path)
    run_dir = repo / ".tmp" / "review-loop" / "run-scope"
    (repo / "src" / "app.py").write_text("def greet():\n    return 'scoped'\n", encoding="utf-8")

    bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base="HEAD",
        scope=["src/app.py", "src/other.py"],
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )

    # スコープ外の README.md を編集しても版封印は壊れない
    (repo / "README.md").write_text("# modified outside scope\n", encoding="utf-8")
    assert bd.verify_seal(repo=repo, run_dir=run_dir)["ok"] is True

    # スコープ内の tracked ファイル削除も正常に pack・delta 出力できる
    (repo / "src" / "other.py").unlink()
    m2 = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=2,
        base=None,
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )
    assert "src/other.py" in m2["changed_files"]
    delta = (run_dir / "r2" / "delta.patch").read_text(encoding="utf-8")
    assert "deleted file mode" in delta
    assert bd.verify_seal(repo=repo, run_dir=run_dir)["ok"] is True


def test_verify_log_tail_truncation_and_non_ascii_paths(tmp_path: Path):
    repo = _init_repo(tmp_path)
    jp = repo / "src" / "日本語メモ.txt"
    jp.write_text("テスト\n", encoding="utf-8")
    vlog = tmp_path / "big.log"
    vlog.write_text("\n".join(f"line-{i}" for i in range(1, 21)) + "\n", encoding="utf-8")

    run_dir = repo / ".tmp" / "review-loop" / "run-jp"
    manifest = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base="HEAD",
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=vlog,
        max_tail_lines=5,
    )

    assert "src/日本語メモ.txt" in manifest["untracked_files"]
    tail = (run_dir / "r1" / "verify.log").read_text(encoding="utf-8").splitlines()
    assert tail[0] == "... (15 lines omitted) ..."
    assert tail[1:] == ["line-16", "line-17", "line-18", "line-19", "line-20"]


def test_invariants_reject_base_or_scope_drift_and_invalid_inputs(tmp_path: Path):
    repo = _init_repo(tmp_path)
    first_sha = _git(repo, "rev-parse", "HEAD")
    (repo / "README.md").write_text("# second\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "second")
    second_sha = _git(repo, "rev-parse", "HEAD")

    run_dir = repo / ".tmp" / "review-loop" / "run-inv"

    # 初回で --base 省略はエラー
    with pytest.raises(bd.InputError, match="--base"):
        bd.pack(
            repo=repo,
            run_dir=run_dir,
            round_num=1,
            base=None,
            scope=None,
            verify_cmd=None,
            verify_exit=None,
            verify_log=None,
        )

    # --verify-log のみで --verify-exit 無しはエラー
    vlog = tmp_path / "v.log"
    vlog.write_text("ok\n", encoding="utf-8")
    with pytest.raises(bd.InputError, match="--verify-exit"):
        bd.pack(
            repo=repo,
            run_dir=run_dir,
            round_num=1,
            base=first_sha,
            scope=None,
            verify_cmd=None,
            verify_exit=None,
            verify_log=vlog,
        )

    # 不正な --scope（絶対パス / リポジトリ外 / 存在しないパス）
    for bad_scope in ([str(tmp_path)], ["../outside"], ["no/such/file.py"], [""]):
        with pytest.raises(bd.InputError):
            bd.pack(
                repo=repo,
                run_dir=run_dir,
                round_num=1,
                base=first_sha,
                scope=bad_scope,
                verify_cmd=None,
                verify_exit=None,
                verify_log=None,
            )

    # 正常に R1 を作成
    bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base=first_sha,
        scope=["src"],
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )

    # 同じラウンド番号の上書き拒否
    with pytest.raises(bd.InputError, match="すでに存在します"):
        bd.pack(
            repo=repo,
            run_dir=run_dir,
            round_num=1,
            base=first_sha,
            scope=["src"],
            verify_cmd="pytest",
            verify_exit=0,
            verify_log=None,
        )

    # 2 周目で --base を変更すると拒否
    with pytest.raises(bd.InputError, match="変更できません"):
        bd.pack(
            repo=repo,
            run_dir=run_dir,
            round_num=2,
            base=second_sha,
            scope=None,
            verify_cmd="pytest",
            verify_exit=0,
            verify_log=None,
        )

    # 2 周目で --scope を変更すると拒否
    with pytest.raises(bd.InputError, match="--scope"):
        bd.pack(
            repo=repo,
            run_dir=run_dir,
            round_num=2,
            base=None,
            scope=["README.md"],
            verify_cmd="pytest",
            verify_exit=0,
            verify_log=None,
        )


def test_cli_exit_codes_for_pack_verify_seal_and_error(tmp_path: Path):
    repo = _init_repo(tmp_path)
    run_rel = ".tmp/review-loop/cli-run"

    p1 = _run_cli(
        repo,
        "pack",
        "--run-dir",
        run_rel,
        "--round",
        "1",
        "--base",
        "HEAD",
        "--verify-cmd",
        "pytest -q",
        "--verify-exit",
        "0",
    )
    assert p1.returncode == 0, p1.stderr
    out1 = json.loads(p1.stdout)
    assert out1["round"] == 1
    assert out1["verify"]["passed"] is True

    # 封印一致 → exit 0
    v1 = _run_cli(repo, "verify-seal", "--run-dir", run_rel)
    assert v1.returncode == 0
    assert json.loads(v1.stdout)["ok"] is True

    # 編集後 → exit 1
    (repo / "src" / "app.py").write_text("changed\n", encoding="utf-8")
    v2 = _run_cli(repo, "verify-seal", "--run-dir", run_rel)
    assert v2.returncode == 1
    assert json.loads(v2.stdout)["ok"] is False

    # 入力エラー → exit 2 + JSON error
    err = _run_cli(repo, "pack", "--run-dir", run_rel, "--round", "1", "--base", "HEAD")
    assert err.returncode == 2
    assert "error" in json.loads(err.stdout)


def test_pack_and_verify_seal_work_when_tmp_is_gitignored(tmp_path: Path):
    """リポジトリの .gitignore に .tmp/ が含まれる実運用環境でも失敗しない。"""
    repo = _init_repo(tmp_path)
    (repo / ".gitignore").write_text(".tmp/\n", encoding="utf-8")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-q", "-m", "ignore tmp")
    (repo / "src" / "app.py").write_text("def greet():\n    return 'ok'\n", encoding="utf-8")

    run_dir = repo / ".tmp" / "review-loop" / "run-ignored"
    m1 = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base="HEAD",
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )
    assert bd.verify_seal(repo=repo, run_dir=run_dir)["ok"] is True

    (repo / "src" / "app.py").write_text("def greet():\n    return 'ok2'\n", encoding="utf-8")
    m2 = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=2,
        base=None,
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )
    assert m2["prev_tree_hash"] == m1["tree_hash"]
    assert bd.verify_seal(repo=repo, run_dir=run_dir)["ok"] is True


def test_pack_preserves_crlf_and_tracks_gitignored_tracked_files_without_ext_diff(tmp_path: Path):
    """CRLF 保持・強制 tracked な ignore ファイルの封印・外部 diff/textconv の非実行を確認。"""
    repo = _init_repo(tmp_path)
    # 外部 diff と色付けが設定されていても実行・混入されないこと
    _git(repo, "config", "diff.external", "false")
    _git(repo, "config", "color.diff", "always")

    # .gitignore に一致するが git add -f で tracked 済みのファイル
    (repo / ".gitignore").write_text("*.secret-tracked\n", encoding="utf-8")
    forced = repo / "forced.secret-tracked"
    forced.write_bytes(b"v1\r\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "add", "-f", "forced.secret-tracked")
    _git(repo, "commit", "-q", "-m", "add forced tracked crlf file")

    # CRLF 変更と forced ファイル編集
    forced.write_bytes(b"v2\r\n")
    run_dir = repo / ".tmp" / "review-loop" / "run-edge"

    # --verify-log 不在エラー時に meta.json を残さないこと
    with pytest.raises(bd.InputError, match="--verify-log"):
        bd.pack(
            repo=repo,
            run_dir=run_dir,
            round_num=1,
            base="HEAD",
            scope=None,
            verify_cmd="pytest",
            verify_exit=0,
            verify_log=tmp_path / "missing.log",
        )
    assert not (run_dir / "meta.json").exists()

    m1 = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=1,
        base="HEAD",
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )
    raw_patch = (run_dir / "r1" / "base.patch").read_bytes()
    assert b"\r\n" in raw_patch
    assert b"\x1b[" not in raw_patch  # ANSI カラー混入なし
    assert bd.verify_seal(repo=repo, run_dir=run_dir)["ok"] is True

    # forced (ignore 対象だが tracked) を封印後に変更 → verify-seal が不一致を検知する
    forced.write_bytes(b"v3\r\n")
    seal = bd.verify_seal(repo=repo, run_dir=run_dir)
    assert seal["ok"] is False
    assert seal["tree_matches"] is False

    # R2 delta にも forced の変更が CRLF 付きで出る
    m2 = bd.pack(
        repo=repo,
        run_dir=run_dir,
        round_num=2,
        base=None,
        scope=None,
        verify_cmd="pytest",
        verify_exit=0,
        verify_log=None,
    )
    assert m2["tree_hash"] != m1["tree_hash"]
    delta_bytes = (run_dir / "r2" / "delta.patch").read_bytes()
    assert b"-v2\r\n" in delta_bytes and b"+v3\r\n" in delta_bytes


def test_corrupted_manifest_returns_exit_2_input_error(tmp_path: Path):
    """必須キー欠落の manifest.json でトレースバックにならず exit 2 を返す。"""
    repo = _init_repo(tmp_path)
    run_dir = repo / ".tmp" / "review-loop" / "run-broken"
    (run_dir / "r1").mkdir(parents=True)
    (run_dir / "r1" / "manifest.json").write_text("{}\n", encoding="utf-8")

    proc = _run_cli(repo, "verify-seal", "--run-dir", str(run_dir))
    assert proc.returncode == 2
    assert "error" in json.loads(proc.stdout)
