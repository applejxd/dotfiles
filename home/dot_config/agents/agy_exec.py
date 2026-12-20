#!/usr/bin/env python3
"""pi-subagents の `external-cli` から Antigravity CLI (`agy`) を 1 回だけ、読み取り専用で呼ぶ薄い変換。

標準入力 (pi-subagents が組み立てた生のプロンプト) を agy の stream-json 入力 1 行に包んで渡し、
出力の NDJSON から最終回答 (`result.response`) だけを標準出力へ出す。agy の `-p` / `--print` は標準入力を読まないので、この変換が要る。
see docs/spec/cli-management.md#agy-を-pi-subagents-から呼ぶ

- 終了コード: 0 = 回答あり / 1 = agy の失敗・回答が空 / 2 = 使い方の誤り・agy が見つからない
- 権限: 書き込み・コマンド・MCP・URL の取得 (`read_url` / `execute_url`) を explicit deny にして呼ぶ。
  非対話の agy は、許可の無い操作を自動拒否する (確認できないため。作業ツリーの外の読み取りも同じで、実行全体が空の出力で終わる)。
  deny を明示しておけば、既定の挙動や mode の変更に左右されない。deny は allow・ask より優先される。
  ウェブ検索 (`search_web`) は deny の対象外で、通る (実測)。
- 作業ツリー (cwd) が `$HOME` かその親のときは呼ばない。agy の「ワークスペース」は cwd で、広いと配下の秘密も読めてしまう。
- 受け付ける引数は `--model` と `--effort` だけ (agent の定義側から選ぶ)。権限に関わる引数は通さない。
- pi-subagents の `external-cli` は pi の囲い (pib) の外で動く。agy を守るのは、ここで渡す deny だけ。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# 子の agy に渡す設定 (`--settings` はその実行だけに効き、保存しない)。agentMode "" は default (変更の確認あり) を明示する。
SETTINGS = {
    "agentMode": "",
    "permissions": {
        "deny": [
            "write_file(*)",
            "command(*)",
            "mcp(*)",
            "read_url(*)",
            "execute_url(*)",
        ],
    },
}
STDERR_TAIL_CHARS = 4000


def inside(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
    except ValueError:
        return False
    return True


def find_agy() -> list[str] | None:
    """公式インストーラーの既定の置き場所を先に見て、無ければ PATH を探す。

    Windows の `shutil.which` は cwd を先に探す (Python の版による) ので、PATH で見つけたものが作業ツリーの中なら捨てる
    (作業ツリーに置かれた偽の `agy.exe` を、囲いの外で動かさない)。
    """
    home = Path.home()
    candidates = [home / ".local" / "bin" / "agy"]
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.insert(0, Path(local_app_data) / "agy" / "bin" / "agy.exe")
    for path in candidates:
        if path.is_file():
            return [str(path)]
    found = shutil.which("agy")
    if found and not inside(Path(found), Path.cwd()):
        return [found]
    return None


def unsafe_cwd(cwd: Path, home: Path) -> bool:
    """cwd が `$HOME` か、その親 (ルート含む) なら True。agy のワークスペースが秘密のある場所を含んでしまう。"""
    cwd, home = cwd.resolve(), home.resolve()
    return home == cwd or cwd in home.parents


def build_command(agy: list[str], model: str | None, effort: str | None) -> list[str]:
    command = [
        *agy,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--no-server",
        "--settings",
        json.dumps(SETTINGS, separators=(",", ":")),
    ]
    if model:
        command += ["--model", model]
    if effort:
        command += ["--effort", effort]
    return command


def user_event(prompt: str) -> str:
    """agy の stream-json 入力の 1 行。ASCII だけにして、標準入力の文字コード (Windows の既定) に依らない。"""
    return json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"


def final_result(stdout: str) -> dict | None:
    """NDJSON の最後の result イベント。JSON でない行 (警告など) は読み飛ばす。"""
    found = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("event") == "result" and isinstance(event.get("result"), dict):
            found = event["result"]
    return found


def tail(text: str) -> str:
    text = text.strip()
    return text[-STDERR_TAIL_CHARS:]


def failure_reason(returncode: int, result: dict | None, response: str) -> str | None:
    """成功なら None。agy は、許可の無い操作を自動拒否して回答が空のまま終了コード 0 で終わることがある。"""
    if returncode != 0:
        return f"agy の終了コード {returncode}"
    if result is None:
        return "result イベントが無い"
    if result.get("status") != "SUCCESS":
        return f"status={result.get('status')!r} error={result.get('error')!r}"
    if not response.strip():
        return "回答が空 (許可の無い操作が自動拒否された可能性。stderr を見る)"
    return None


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--model", help="agy の --model へそのまま渡す")
    parser.add_argument("--effort", help="agy の --effort へそのまま渡す")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, agy: list[str] | None = None) -> int:
    if hasattr(sys.stderr, "reconfigure"):  # Windows の既定の文字コードでも、日本語の診断で落ちない
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args(sys.argv[1:] if argv is None else argv)
    prompt = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    if not prompt.strip():
        print("agy_exec: 標準入力のプロンプトが空", file=sys.stderr)
        return 2
    if unsafe_cwd(Path.cwd(), Path.home()):
        print("agy_exec: 作業ディレクトリが $HOME かその親。プロジェクトのディレクトリで呼ぶ", file=sys.stderr)
        return 2
    agy = agy or find_agy()
    if agy is None:
        print("agy_exec: agy が見つからない (PATH と既定の置き場所を探した)", file=sys.stderr)
        return 2

    done = subprocess.run(
        build_command(agy, args.model, args.effort),
        input=user_event(prompt).encode("ascii"),
        capture_output=True,
        check=False,
    )
    stdout = done.stdout.decode("utf-8", errors="replace")
    stderr = done.stderr.decode("utf-8", errors="replace")

    result = final_result(stdout)
    response = (result or {}).get("response") or ""
    reason = failure_reason(done.returncode, result, response)
    if reason:
        print(f"agy_exec: 失敗: {reason}", file=sys.stderr)
        if tail(stderr):
            print(tail(stderr), file=sys.stderr)
        return 1

    if tail(stderr):
        print(tail(stderr), file=sys.stderr)
    sys.stdout.buffer.write(response.rstrip().encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
