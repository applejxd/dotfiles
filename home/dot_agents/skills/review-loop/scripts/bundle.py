#!/usr/bin/env python3
"""review-loop の入口バンドラーと版封印照合（決定的。標準ライブラリのみ）。

読み取り専用かつ shell・watchdog_diff 不可の独立 reviewer へ渡す
差分・増分・未追跡ファイル一覧・検証ログを `.tmp/review-loop/<run-id>/r<N>/` へ
梱包し、作業ツリーのコンテンツハッシュ（tree_hash）で候補版を封印する。

使い方:
    python3 bundle.py pack --run-dir ./.tmp/review-loop/<id> --round 1 --base HEAD \\
        [--scope path ...] [--verify-cmd "pytest -q" --verify-exit 0 --verify-log ./v.log]
    python3 bundle.py verify-seal --run-dir ./.tmp/review-loop/<id> [--round 1]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROUND_DIR_RE = re.compile(r"^r([1-9]\d*)$")
DEFAULT_MAX_TAIL_LINES = 80
DIFF_SAFE_FLAGS = ("--no-ext-diff", "--no-textconv", "--no-color")


class InputError(ValueError):
    """引数・入力ファイル・リポジトリ状態のエラー。"""


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError):
                reconfigure(encoding="utf-8", errors="replace")


def _git_bytes(
    repo: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    stdin_bytes: bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    cmd = ["git", "-c", "core.quotepath=false", *args]
    run_env = os.environ.copy()
    run_env.setdefault("GIT_OPTIONAL_LOCKS", "0")
    if env:
        run_env.update(env)
    proc = subprocess.run(
        cmd,
        cwd=repo,
        env=run_env,
        input=stdin_bytes,
        capture_output=True,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise InputError(f"git {' '.join(args)} が失敗しました: {detail}")
    return proc


def _git(
    repo: Path,
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = _git_bytes(repo, args, env=env, check=check)
    return subprocess.CompletedProcess(
        args=proc.args,
        returncode=proc.returncode,
        stdout=proc.stdout.decode("utf-8", errors="replace"),
        stderr=proc.stderr.decode("utf-8", errors="replace"),
    )


def _resolve_repo_root(repo: Path) -> Path:
    proc = _git(repo, ["rev-parse", "--show-toplevel"])
    return Path(proc.stdout.strip()).resolve()


def _resolve_commit(repo: Path, ref: str) -> str:
    if not ref or not ref.strip():
        raise InputError("--base が空です")
    proc = _git(repo, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    return proc.stdout.strip()


def _normalize_scope(repo_root: Path, raw_scope: list[str] | None) -> list[str]:
    if not raw_scope:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_scope:
        item = raw.strip()
        if not item:
            raise InputError("--scope に空のパスが含まれています")
        p = Path(item)
        if p.is_absolute():
            raise InputError(f"--scope はリポジトリ相対パスで指定してください: {raw!r}")
        resolved = (repo_root / p).resolve()
        try:
            rel = resolved.relative_to(repo_root)
        except ValueError as exc:
            raise InputError(f"--scope がリポジトリ外を指しています: {raw!r}") from exc
        posix = rel.as_posix()
        if posix == ".":
            continue
        if posix not in seen:
            seen.add(posix)
            out.append(posix)
    return sorted(out)


def _run_dir_rel_posix(repo_root: Path, run_dir: Path) -> str | None:
    try:
        rel = run_dir.resolve().relative_to(repo_root)
    except ValueError:
        return None
    posix = rel.as_posix()
    return None if posix == "." else posix


def _is_under_prefix(path_posix: str, prefix_posix: str | None) -> bool:
    if not prefix_posix:
        return False
    return path_posix == prefix_posix or path_posix.startswith(prefix_posix + "/")


def _path_exists_in_commit(repo_root: Path, commit_sha: str, rel_posix: str) -> bool:
    proc = _git(
        repo_root,
        ["cat-file", "-e", f"{commit_sha}:{rel_posix}"],
        check=False,
    )
    return proc.returncode == 0


def _snapshot_tree_hash(
    repo_root: Path,
    *,
    scope: list[str],
    base_sha: str,
    exclude_rel: str | None,
) -> str:
    """本物の .git/index に触れず、一時 index で対象範囲の作業ツリーを tree_hash 化する。"""
    # 実 index の tracked 一覧（.gitignore 該当でも強制 tracked 済みのファイルを落とさないため）
    ls_args = ["ls-files", "-z"]
    if scope:
        ls_args.extend(["--", *scope])
    tracked_raw = _git_bytes(repo_root, ls_args).stdout
    tracked_existing = [
        p
        for p in tracked_raw.decode("utf-8", errors="replace").split("\0")
        if p and not _is_under_prefix(p, exclude_rel) and (repo_root / p).exists()
    ]

    with tempfile.TemporaryDirectory(prefix="review-loop-idx-") as tmpdir:
        tmp_index = Path(tmpdir) / "index"
        env = {"GIT_INDEX_FILE": str(tmp_index)}
        if scope:
            existing: list[str] = []
            for rel in scope:
                if (repo_root / rel).exists():
                    existing.append(rel)
                elif not _path_exists_in_commit(repo_root, base_sha, rel):
                    head_check = _git(repo_root, ["rev-parse", "--verify", "HEAD"], check=False)
                    in_head = head_check.returncode == 0 and _path_exists_in_commit(
                        repo_root, head_check.stdout.strip(), rel
                    )
                    if not in_head:
                        raise InputError(f"--scope のパスが見つかりません: {rel}")
            if existing:
                _git(repo_root, ["add", "-A", "--", *existing], env=env)
        else:
            _git(repo_root, ["add", "-A", "--", "."], env=env)
        if tracked_existing:
            payload = ("\0".join(tracked_existing) + "\0").encode("utf-8")
            _git_bytes(
                repo_root,
                ["add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul"],
                env=env,
                stdin_bytes=payload,
            )
        if exclude_rel:
            _git(
                repo_root,
                ["rm", "-r", "--cached", "--ignore-unmatch", "--quiet", "--", exclude_rel],
                env=env,
                check=False,
            )
        return _git(repo_root, ["write-tree"], env=env).stdout.strip()


def _diff_pathspecs(scope: list[str], exclude_rel: str | None) -> list[str]:
    specs = list(scope) if scope else ["."]
    if exclude_rel:
        specs.append(f":(exclude){exclude_rel}")
    return specs


def _list_untracked(
    repo_root: Path,
    *,
    scope: list[str],
    exclude_rel: str | None,
) -> list[str]:
    args = ["ls-files", "--others", "--exclude-standard"]
    if scope:
        args.extend(["--", *scope])
    out = _git(repo_root, args).stdout
    files = [line for line in out.splitlines() if line and not _is_under_prefix(line, exclude_rel)]
    return sorted(files)


def _tree_exists(repo_root: Path, tree_hash: str) -> bool:
    proc = _git(repo_root, ["cat-file", "-e", f"{tree_hash}^{{tree}}"], check=False)
    return proc.returncode == 0


def _list_changed_tracked(
    repo_root: Path,
    *,
    base_sha: str,
    scope: list[str],
    exclude_rel: str | None,
) -> list[str]:
    specs = _diff_pathspecs(scope, exclude_rel)
    out = _git(
        repo_root,
        ["diff", *DIFF_SAFE_FLAGS, "--name-only", base_sha, "--", *specs],
    ).stdout
    return sorted({line for line in out.splitlines() if line})


def _read_tail_lines(path: Path, max_lines: int) -> str:
    if not path.is_file():
        raise InputError(f"--verify-log が見つかりません: {path}")
    with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        lines = fh.read().splitlines()
    if max_lines > 0 and len(lines) > max_lines:
        skipped = len(lines) - max_lines
        lines = [f"... ({skipped} lines omitted) ...", *lines[-max_lines:]]
    return ("\n".join(lines) + "\n") if lines else ""


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputError(f"JSON を読めません ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise InputError(f"JSON オブジェクトではありません: {path}")
    return data


def _require_str_key(data: dict[str, Any], key: str, path: Path) -> str:
    val = data.get(key)
    if not isinstance(val, str) or not val:
        raise InputError(f"{path} に必須キー {key}（空でない文字列）がありません")
    return val


def _find_round_numbers(run_dir: Path) -> list[int]:
    if not run_dir.is_dir():
        return []
    nums: list[int] = []
    for child in run_dir.iterdir():
        if not child.is_dir():
            continue
        m = ROUND_DIR_RE.match(child.name)
        if m and (child / "manifest.json").is_file():
            nums.append(int(m.group(1)))
    return sorted(nums)


def pack(
    *,
    repo: Path,
    run_dir: Path,
    round_num: int,
    base: str | None,
    scope: list[str] | None,
    verify_cmd: str | None,
    verify_exit: int | None,
    verify_log: Path | None,
    max_tail_lines: int = DEFAULT_MAX_TAIL_LINES,
) -> dict[str, Any]:
    if round_num < 1:
        raise InputError(f"--round は 1 以上の整数にしてください: {round_num}")
    if max_tail_lines < 1:
        raise InputError(f"--max-tail-lines は 1 以上にしてください: {max_tail_lines}")
    if (verify_log is not None or verify_cmd is not None) and verify_exit is None:
        raise InputError("--verify-log / --verify-cmd を使うときは --verify-exit を指定してください")

    # 失敗時に meta.json / r<N>/ を汚さないよう、外部ファイル入力を最初に検証する
    verify_tail: str | None = None
    if verify_exit is not None and verify_log is not None:
        verify_tail = _read_tail_lines(verify_log, max_tail_lines)

    repo_root = _resolve_repo_root(repo)
    run_dir_abs = run_dir if run_dir.is_absolute() else (Path.cwd() / run_dir)
    run_dir_abs = run_dir_abs.resolve()
    exclude_rel = _run_dir_rel_posix(repo_root, run_dir_abs)

    meta_path = run_dir_abs / "meta.json"
    if meta_path.is_file():
        meta = _load_json(meta_path)
        fixed_base = _require_str_key(meta, "base_sha", meta_path)
        fixed_scope = list(meta.get("scope", []))
        if base is not None:
            resolved_base = _resolve_commit(repo_root, base)
            if resolved_base != fixed_base:
                raise InputError(
                    f"比較基準 --base は初回に固定した {fixed_base[:8]} から変更できません"
                    f"（指定: {resolved_base[:8]}）"
                )
        base_sha = fixed_base
        if scope is not None:
            norm_scope = _normalize_scope(repo_root, scope)
            if norm_scope != fixed_scope:
                raise InputError(
                    f"--scope は初回に固定した {fixed_scope} から変更できません（指定: {norm_scope}）"
                )
        norm_scope = fixed_scope
    else:
        if base is None:
            raise InputError("初回ラウンド（meta.json なし）では --base が必須です")
        base_sha = _resolve_commit(repo_root, base)
        norm_scope = _normalize_scope(repo_root, scope)

    existing_rounds = _find_round_numbers(run_dir_abs)
    round_dir = run_dir_abs / f"r{round_num}"
    if (round_dir / "manifest.json").is_file():
        raise InputError(f"ラウンド {round_num} はすでに存在します（上書き不可）: {round_dir}")
    if existing_rounds and round_num <= existing_rounds[-1]:
        raise InputError(
            f"--round は前回 ({existing_rounds[-1]}) より大きくしてください: {round_num}"
        )

    prev_tree_hash: str | None = None
    if existing_rounds:
        prev_path = run_dir_abs / f"r{existing_rounds[-1]}" / "manifest.json"
        prev_manifest = _load_json(prev_path)
        prev_tree_hash = _require_str_key(prev_manifest, "tree_hash", prev_path)

    tree_hash = _snapshot_tree_hash(
        repo_root,
        scope=norm_scope,
        base_sha=base_sha,
        exclude_rel=exclude_rel,
    )

    specs = _diff_pathspecs(norm_scope, exclude_rel)
    base_patch_bytes = _git_bytes(
        repo_root,
        ["diff", *DIFF_SAFE_FLAGS, base_sha, "--", *specs],
    ).stdout
    changed_files = _list_changed_tracked(
        repo_root, base_sha=base_sha, scope=norm_scope, exclude_rel=exclude_rel
    )
    untracked_files = _list_untracked(repo_root, scope=norm_scope, exclude_rel=exclude_rel)

    delta_patch_bytes: bytes | None = None
    if prev_tree_hash is not None and _tree_exists(repo_root, prev_tree_hash):
        delta_patch_bytes = _git_bytes(
            repo_root,
            ["diff", *DIFF_SAFE_FLAGS, prev_tree_hash, tree_hash],
        ).stdout

    run_dir_abs.mkdir(parents=True, exist_ok=True)
    round_dir.mkdir(parents=True, exist_ok=True)
    _write_bytes(round_dir / "base.patch", base_patch_bytes)
    _write_text(
        round_dir / "untracked.txt",
        ("\n".join(untracked_files) + "\n") if untracked_files else "",
    )
    delta_rel: str | None = None
    delta_lines: int | None = None
    if delta_patch_bytes is not None:
        _write_bytes(round_dir / "delta.patch", delta_patch_bytes)
        delta_rel = f"r{round_num}/delta.patch"
        delta_lines = len(delta_patch_bytes.splitlines())

    verify_info: dict[str, Any] | None = None
    verify_log_rel: str | None = None
    if verify_exit is not None:
        if verify_tail is not None:
            _write_text(round_dir / "verify.log", verify_tail)
            verify_log_rel = f"r{round_num}/verify.log"
        verify_info = {
            "cmd": verify_cmd,
            "exit_code": verify_exit,
            "passed": verify_exit == 0,
            "log": verify_log_rel,
        }

    manifest: dict[str, Any] = {
        "round": round_num,
        "base_sha": base_sha,
        "tree_hash": tree_hash,
        "short_hash": tree_hash[:8],
        "prev_tree_hash": prev_tree_hash,
        "scope": norm_scope,
        "changed_files": changed_files,
        "untracked_files": untracked_files,
        "base_patch_lines": len(base_patch_bytes.splitlines()),
        "delta_patch_lines": delta_lines,
        "verify": verify_info,
        "files": {
            "base_patch": f"r{round_num}/base.patch",
            "delta_patch": delta_rel,
            "untracked": f"r{round_num}/untracked.txt",
            "verify_log": verify_log_rel,
        },
    }
    if not meta_path.is_file():
        _write_text(
            meta_path,
            json.dumps(
                {"base_sha": base_sha, "scope": norm_scope},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )
    _write_text(
        round_dir / "manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )
    return manifest


def verify_seal(
    *,
    repo: Path,
    run_dir: Path,
    round_num: int | None = None,
) -> dict[str, Any]:
    repo_root = _resolve_repo_root(repo)
    run_dir_abs = run_dir if run_dir.is_absolute() else (Path.cwd() / run_dir)
    run_dir_abs = run_dir_abs.resolve()
    exclude_rel = _run_dir_rel_posix(repo_root, run_dir_abs)

    if round_num is None:
        rounds = _find_round_numbers(run_dir_abs)
        if not rounds:
            raise InputError(f"封印済みラウンドが見つかりません: {run_dir_abs}")
        target_round = rounds[-1]
    else:
        if round_num < 1:
            raise InputError(f"--round は 1 以上の整数にしてください: {round_num}")
        target_round = round_num

    round_dir = run_dir_abs / f"r{target_round}"
    manifest_path = round_dir / "manifest.json"
    if not manifest_path.is_file():
        raise InputError(f"manifest.json が見つかりません: {manifest_path}")
    manifest = _load_json(manifest_path)

    base_sha = _require_str_key(manifest, "base_sha", manifest_path)
    sealed_tree = _require_str_key(manifest, "tree_hash", manifest_path)
    scope = list(manifest.get("scope", []))
    current_tree = _snapshot_tree_hash(
        repo_root,
        scope=scope,
        base_sha=base_sha,
        exclude_rel=exclude_rel,
    )

    tree_matches = current_tree == sealed_tree
    verify_info = manifest.get("verify")
    verify_passed = isinstance(verify_info, dict) and verify_info.get("passed") is True
    review_exists = (round_dir / "review.md").is_file()

    reasons: list[str] = []
    if not tree_matches:
        reasons.append(
            f"作業ツリーが封印時 ({sealed_tree[:8]}) から変化しています (現在: {current_tree[:8]})"
        )
    if not verify_passed:
        if verify_info is None:
            reasons.append("検証結果 (--verify-exit) が記録されていません")
        else:
            reasons.append(f"検証が失敗しています (exit_code={verify_info.get('exit_code')})")

    return {
        "ok": tree_matches and verify_passed,
        "round": target_round,
        "sealed_tree_hash": sealed_tree,
        "current_tree_hash": current_tree,
        "tree_matches": tree_matches,
        "verify_passed": verify_passed,
        "review_exists": review_exists,
        "reasons": reasons,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="review-loop の入口バンドラーと版封印照合")
    sub = p.add_subparsers(dest="cmd", required=True)

    pk = sub.add_parser("pack", help="ラウンドの差分・増分・検証ログを梱包して版ハッシュを封印する")
    pk.add_argument("--repo", type=Path, default=Path("."), help="対象 Git リポジトリ（既定: .）")
    pk.add_argument("--run-dir", type=Path, required=True, help="実行ディレクトリ (.tmp/review-loop/<id>)")
    pk.add_argument("--round", type=int, required=True, dest="round_num", help="ラウンド番号 (1〜)")
    pk.add_argument("--base", type=str, default=None, help="比較基準コミット（初回必須、2周目以降は省略可）")
    pk.add_argument("--scope", action="append", default=None, help="対象相対パス（複数指定可）")
    pk.add_argument("--verify-cmd", type=str, default=None, help="実行した検証コマンド")
    pk.add_argument("--verify-exit", type=int, default=None, help="検証コマンドの終了コード")
    pk.add_argument("--verify-log", type=Path, default=None, help="検証出力ログのパス")
    pk.add_argument(
        "--max-tail-lines",
        type=int,
        default=DEFAULT_MAX_TAIL_LINES,
        help=f"verify.log に残す末尾行数（既定: {DEFAULT_MAX_TAIL_LINES}）",
    )

    vs = sub.add_parser("verify-seal", help="現在の作業ツリーと封印済み版の完全一致・検証通過を照合する")
    vs.add_argument("--repo", type=Path, default=Path("."), help="対象 Git リポジトリ（既定: .）")
    vs.add_argument("--run-dir", type=Path, required=True, help="実行ディレクトリ (.tmp/review-loop/<id>)")
    vs.add_argument("--round", type=int, default=None, dest="round_num", help="照合するラウンド番号（省略時: 最新）")
    return p


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "pack":
            result = pack(
                repo=args.repo,
                run_dir=args.run_dir,
                round_num=args.round_num,
                base=args.base,
                scope=args.scope,
                verify_cmd=args.verify_cmd,
                verify_exit=args.verify_exit,
                verify_log=args.verify_log,
                max_tail_lines=args.max_tail_lines,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        result = verify_seal(
            repo=args.repo,
            run_dir=args.run_dir,
            round_num=args.round_num,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    except (InputError, OSError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
