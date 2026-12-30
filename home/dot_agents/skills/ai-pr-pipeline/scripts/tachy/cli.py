"""tachy v2 の CLI（正式 7 動詞）。標準ライブラリのみ。

  tachy init      オンボーディング（最小 CI・設定ファイル・サーバ保護・Gitea repo 作成）
  tachy pr        push → PR 作成 → 検問 → CI が緑になったら squash マージ（--fix・bundle 対応）
  tachy bundle land <id>   bundle/<id> に取り込み済みの子 PR をまとめて既定の枝へ着地
  tachy check     merge_gate.py（3 色検問）の stamp-verify / record-review / pre-open / pre-merge を透過実行
  tachy doctor    接続・認証・解決されたティアと設定元・ゲート・CI・保護状態の診断
  tachy status    現在ブランチの PR と CI の状態
  tachy cleanup   マージ済みの作業ブランチ（と --worktrees で worktree）を消す

後方互換は持たない（旧 finish / submit / start / promote / bootstrap / issues / ship-tree / list / check-auth は無い）。
全パーサで `allow_abbrev=False`（オプションの前方一致による取り違えを防ぐ）。

終了コード: 0=成功 / 1=エラー / 2=使い方 / 3=待機タイムアウト / 4=CI 失敗・PR クローズ / 5=CI が無い / 10=🟡黄 / 20=🔴赤
`check` は merge_gate.py の終了コード（0 / 10 / 20）をそのまま返す。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from typing import Any

from .auth import DEFAULT_TOKEN_FILE
from .common import EXIT_ERROR, FlowError, redact, require_branch, require_remote
from .config import TIERS
from .context import build_context
from .contract import error_payload
from .forge import redact_json
from .gate import load_merge_gate
from .onboard import cmd_init
from .pipeline import _emit, _say, cmd_bundle_land, cmd_cleanup, cmd_doctor, cmd_pr, cmd_status

VERBS = ("init", "pr", "bundle", "check", "doctor", "status", "cleanup")
CHECK_COMMANDS = ("stamp-verify", "record-review", "pre-open", "pre-merge")


def _common(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    """全動詞で使える接続先オプション。動詞の前後どちらにも書けるよう、動詞側は既定値を抑止する。"""
    def d(value: Any) -> Any:
        return argparse.SUPPRESS if suppress else value

    parser.add_argument("--forge", choices=("auto", "gitea", "github"), default=d("auto"),
                        help="forge（既定 auto: origin のホストが github.com なら GitHub、それ以外は Gitea）")
    parser.add_argument("--url", default=d(None), help="Gitea の URL（既定: GITEA_URL、無ければ origin の http(s) URL から推論）")
    parser.add_argument("--repo", default=d(None), help="owner/repo（既定: origin から推論）")
    parser.add_argument("--remote", default=d("origin"), help="対象 remote（既定 origin）")
    parser.add_argument("--cwd", default=d(None), help="git 操作の作業ディレクトリ（既定: カレント）")
    parser.add_argument("--token-file", default=d(None), help=f"Gitea のトークンファイル（既定: GITEA_TOKEN_FILE か {DEFAULT_TOKEN_FILE}）")


def _nonnegative(value: str) -> int:
    count = int(value)
    if count < 0:
        raise argparse.ArgumentTypeError("0 以上を指定してください")
    return count


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tachy", allow_abbrev=False,
        description="3 ティア（fast / checked / strict）対応の PR パイプライン。CI が緑になってからだけ取り込む")
    _common(p, suppress=False)
    sub = p.add_subparsers(dest="command", required=True, metavar="{" + ",".join(VERBS) + "}")

    def verb(name: str, help_text: str, *, common: bool = True) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_text, allow_abbrev=False)
        if common:
            _common(sp, suppress=True)
        return sp

    pi = verb("init", "オンボーディング（最小 CI・設定ファイル・サーバ保護・Gitea repo 作成）")
    pi.add_argument("--tier", choices=TIERS, help="守りの硬さ（既定: 環境変数 TACHY_DEFAULT_TIER ＞ ~/.config/tachy/config.toml ＞ fast）")
    pi.add_argument("--create", action="store_true", help="（Gitea）repo を作成し、カレントの git repo を初回 push する（冪等）")
    pi.add_argument("--local", action="store_true", help="checked の設定を repo 内でなく ~/.config/tachy/repos.toml に書く")
    pi.add_argument("--no-auto-merge", action="store_true", help="checked の設定に auto_merge = false を書く（サーバ設定にも触れない）")
    pi.add_argument("--peer-review", action="store_true", help="checked の設定に require_peer_review = true を書く")
    mode = pi.add_mutually_exclusive_group()
    mode.add_argument("--emit-only", action="store_true", help="生成だけ行い、コミット・push・リモート操作をしない（strict の既定）")
    mode.add_argument("--apply", action="store_true", help="コミット・push・サーバ側の適用まで行う（strict は人間の TTY 端末専用）")
    pi.add_argument("--force", action="store_true", help="既存の設定ファイルを置き換える")
    pi.add_argument("--check", action="append", metavar="NAME",
                    help="サーバ保護の必須チェック名を手動で明示する（glob 可・複数指定可。matrix など導出できないとき）")
    pi.add_argument("--name", help="--create: repo 名（既定: カレントディレクトリ名）")
    pi.add_argument("--owner", help="--create: 所有者（既定: トークンのユーザー。別名なら Org として作成）")
    pi.add_argument("--branch", help="default branch（既定: origin/HEAD か現在のブランチ）")
    pi.add_argument("--public", action="store_true", help="--create: 公開 repo にする（既定は private）")
    pi.add_argument("--runs-on", default="ubuntu-latest", help="最小 CI の runs-on（Runner のラベル。既定 ubuntu-latest）")
    pi.add_argument("--app-profile", help="strict: GitHub App のプロファイル名（~/.config/<名前>/{app.json,app.pem}。既定 dotfiles-ai）")
    pi.add_argument("--branch-prefix", help="strict: 作業ブランチの接頭辞（既定 ai/）")
    pi.add_argument("--code-owner", help="strict: CODEOWNERS の所有者（@user か @org/team。既定: origin の owner）")

    pp = verb("pr", "push → PR 作成 → 検問 → CI が緑になったら squash マージ（→ 待機）")
    pp.add_argument("--head", help="作業ブランチ（既定: 現在のブランチ）")
    pp.add_argument("--base", help="取り込み先（既定: 設定の base_branch ＞ repo の default branch。`bundle/<id>` なら bundle へ）")
    pp.add_argument("--title", help="PR タイトル（既定: 最新コミットの件名）")
    pp.add_argument("--body", help="PR 本文（既定: 最新コミットの本文）")
    pp.add_argument("--no-push", action="store_true", help="push を省略する（push 済みのとき）")
    pp.add_argument("--no-auto-merge", action="store_true",
                    help="マージしない（checked は ci_policy と workflow の有無に従って CI を待つ）")
    pp.add_argument("--mode", choices=("auto", "server", "client"), default="auto",
                    help="着地方式。server=保護＋サーバ側の自動マージ予約、client=run の完了を待って HEAD を指定してマージ、"
                         "auto=server を試し、使えなければ client（既定）。GitHub と検問ありのティアは常に client")
    pp.add_argument("--fix", action="store_true", help="CI が無ければ、言語を検出した最小 CI を足してから着地する（client のとき）")
    pp.add_argument("--runs-on", default="ubuntu-latest", help="--fix が生成する CI の runs-on（既定 ubuntu-latest）")
    pp.add_argument("--open-on-yellow", action="store_true",
                    help="checked: pre-open が 🟡 でも PR 作成まで進む（同僚レビュー必須だけなら指定不要）")
    pp.add_argument("--dry-run", action="store_true", help="push・PR 作成・マージをせず、解決した設定と検問だけを示す")
    pp.add_argument("--json", action="store_true", help="結果を JSON で標準出力に、経過を標準エラーに出す")
    pp.add_argument("--grace", type=float, default=30.0, help="client: run が 1 件も現れなければ CI なしとみなすまでの秒（既定 30）")
    pp.add_argument("--wait", type=float, default=0, metavar="SEC",
                    help="マージ・失敗が確定するまで最大 SEC 秒待つ（client は待たないと着地できないため、未指定なら 1800 秒）")
    pp.add_argument("--interval", type=float, default=5.0, help="待機中のポーリング間隔秒（既定 5）")

    pb = verb("bundle", "子の PR を bundle/<id> にまとめ、重い CI を 1 回にして既定の枝へ着地する", common=False)
    pbs = pb.add_subparsers(dest="bundle_command", required=True, metavar="{land}")
    pl = pbs.add_parser("land", help="bundle/<id> に取り込み済みの PR をまとめて、既定の枝へ着地する（子は `pr --base bundle/<id>`）",
                        allow_abbrev=False)
    _common(pl, suppress=True)
    pl.add_argument("id", help="bundle の名前（`x` か `bundle/x`）")
    pl.add_argument("--title", help="PR タイトル（既定: 最初の PR の題 ほか N 件）")
    pl.add_argument("--body", help="PR 本文（既定: 取り込み済みの PR の一覧と、集約した `Closes #N`）")
    pl.add_argument("--dry-run", action="store_true", help="PR を作らず、まとめる内容だけ表示する")
    pl.add_argument("--grace", type=float, default=30.0, help="run が 1 件も現れなければ CI なしとみなすまでの秒（既定 30）")
    pl.add_argument("--wait", type=float, default=0, metavar="SEC",
                    help="マージ・失敗が確定するまで最大 SEC 秒待つ（bundle の着地は常に client のため、未指定なら 1800 秒）")
    pl.add_argument("--interval", type=float, default=5.0, help="待機中のポーリング間隔秒（既定 5）")

    pc = verb("check", "merge_gate.py（3 色検問）を透過実行する（終了コード 0 / 10 / 20 をそのまま返す）", common=False)
    pc.add_argument("check_command", choices=CHECK_COMMANDS, help="merge_gate.py のサブコマンド")
    pc.add_argument("rest", nargs=argparse.REMAINDER, help="merge_gate.py へそのまま渡す引数（例: --cwd . --expected-head-sha <sha>）")

    pd = verb("doctor", "接続・認証・解決されたティアと設定元・ゲート・CI・保護状態を診断する")
    pd.add_argument("--json", action="store_true", help="構造化 JSON で出力する")

    ps = verb("status", "現在ブランチの PR と CI の状態を表示する")
    ps.add_argument("--head")
    ps.add_argument("--base")
    ps.add_argument("--json", action="store_true", help="Approve ゲートと次の手を JSON で出力する")
    ps.add_argument("--expect-sha", help="照合する提出済みの完全な SHA（既定: ローカルの対象枝の先端）")
    for flag in ("--reruns-used", "--fix-rounds-used", "--base-updates-used"):
        ps.add_argument(flag, type=_nonnegative, default=0)

    pk = verb("cleanup", "マージ済みの作業ブランチ（と --worktrees で worktree）を消す")
    pk.add_argument("--base", help="取り込み先（既定: 設定の base_branch ＞ repo の default branch）")
    pk.add_argument("--dry-run", action="store_true", help="消さずに対象だけ表示する")
    pk.add_argument("--worktrees", action="store_true",
                    help="マージ済みブランチの worktree も消す（未コミットの変更が無く、T3 管理でないものだけ）")
    pk.add_argument("--no-switch", action="store_true", help="現在のブランチがマージ済みでも base へ切り替えない")
    pk.add_argument("--json", action="store_true", help="枝ごとの片付け結果を JSON で出力する")
    return p


def validate_args(args: argparse.Namespace) -> None:
    """CLI 引数のブランチ名・remote 名を、設定ファイル・forge の応答と同じ検証に通す（git の引数として使う前に拒否する）。"""
    for attr in ("base", "head", "branch"):
        value = getattr(args, attr, None)
        if value is not None:
            require_branch(value, f"--{attr}")
    if getattr(args, "remote", None) is not None:
        require_remote(args.remote)


def cmd_check(args: argparse.Namespace) -> int:
    """merge_gate.py へ委譲し、終了コード（0 / 10 / 20）を透過返却する。"""
    rest = list(args.rest)
    if rest and rest[0] == "--":
        rest.pop(0)
    if getattr(args, "cwd", None) and "--cwd" not in rest:
        rest = ["--cwd", args.cwd, *rest]
    return int(load_merge_gate().main([args.check_command, *rest]))


def main(
    argv: Sequence[str] | None = None, *, context_factory: Callable[..., Any] | None = None, env: dict[str, str] | None = None,
) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    factory = context_factory or build_context
    ctx: Any = None
    original_log = None
    json_result = args.command in ("pr", "status", "cleanup") and args.json
    try:
        if args.command == "check":
            return cmd_check(args)
        validate_args(args)
        if args.command == "init":
            return cmd_init(args, context_factory=factory, env=env)
        if args.command == "doctor":
            ctx = build_context(args, connect=False, env=env) if context_factory is None else factory(args, connect=False)
            return cmd_doctor(ctx, args)
        # `pr` / `bundle land` は環境・remote の事前検査後に認証を初期化する。
        ctx = build_context(args, connect=False) if args.command in ("pr", "bundle") and context_factory is None else factory(args)
        if args.command in ("pr", "bundle"):
            ctx.result.clear()
        if json_result:
            original_log, ctx.log = ctx.log, _say
        if args.command == "bundle":
            return cmd_bundle_land(ctx, args)
        handler = {"pr": cmd_pr, "status": cmd_status, "cleanup": cmd_cleanup}[args.command]
        code = handler(ctx, args)
        if args.command == "pr" and json_result:
            _emit(ctx, ctx.result, exit_code=code)
        return code
    except FlowError as e:
        # 認証アダプタが知るトークン・JWT は、エラー文面に混ざっていても伏せ字にする（念のための最後の防壁）
        secrets = list(getattr(getattr(ctx, "auth", None), "known_secrets", []) or [])
        if args.command == "doctor" and args.json:
            # repo や設定の解決が診断前に失敗しても、JSON の呼び出し規約を維持する。
            print(json.dumps(redact_json({"auth_source": None, "auth_status": "error", "remediation": "対象 repo と設定を確認してください",
                                          "problems": [str(e)], "hints": []}, secrets), ensure_ascii=False, indent=2))
            return EXIT_ERROR
        print(f"[tachy] エラー: {redact(str(e), secrets)}", file=sys.stderr)
        if json_result:
            extra = {"platform": getattr(ctx, "kind", "unknown")}
            if args.command == "pr":
                extra.update(getattr(ctx, "result", {}))
            elif args.command == "cleanup":
                extra.update(events=[], next_actor="human", next_action="stop")
            reason = FlowError(str(e), "CLEANUP_ERROR") if args.command == "cleanup" else e
            payload = error_payload(reason, command=args.command, phase=args.command, extra=extra)
            print(json.dumps(redact_json(payload, secrets), ensure_ascii=False, indent=2))
        return EXIT_ERROR
    finally:
        if original_log is not None:
            ctx.log = original_log
        close = getattr(getattr(ctx, "auth", None), "close", None)
        if callable(close):
            close()  # 一時の GIT_ASKPASS（スクリプトとトークンのファイル）を確実に消す


if __name__ == "__main__":
    sys.exit(main())
