"""push 先のガード（共通 pre-push フックの `pushguard` と同じ判定）の Python 版。標準ライブラリのみ。

`strict`（GitHub App 名義）は、認証つきの `git push` / `git fetch` に `core.hooksPath` の隔離を掛け、作業ツリー由来の
未レビューのフックに Installation Token を渡さない。その代わり、共通 pre-push フックが行う push 先ガード
（global・system の git config の `pushguard.allow`）を、信頼済みのこのプロセスが直接実行する。
判定は `home/dot_config/git/hooks/executable_pre-push` の `pushguard()` と同じ（スキーム・userinfo を外し、scp 形式を
`host/path` にし、小文字化して末尾の `/` と `.git` を落とした値が、許可プレフィックスで始まること）。
"""
from __future__ import annotations

import re

from .common import FlowError, GitRunner, run_git

_LOOPBACK_RE = re.compile(r"(localhost|127\.0\.0\.1|\[::1\])(:[0-9]*)?/.*")
_WIN_DRIVE_RE = re.compile(r"[A-Za-z]:[\\/].*")
_AMBIGUOUS_URL_RE = re.compile(r"[%\\#?]|\.\.")
# ! は対話 bash で履歴展開が起き、ダブルクォートだけでは保護できない。
_UNSAFE_HINT_RE = re.compile(r'[\x00-\x20\x7f;"$`!]')


def normalize_push_url(url: str, *, windows: bool = False) -> str | None:
    """正規化した `host/path/`。ネットワークを通らない宛先（ローカル・file://・ループバック）は None（対象外）。

    判定や許可設定へのコピペが安全にできない文字を含むときは FlowError（拒否側に倒す）。
    """
    if url.startswith(("/", "./", "../", "file://")):
        return None
    if windows and _WIN_DRIVE_RE.fullmatch(url):
        return None
    if _AMBIGUOUS_URL_RE.search(url):
        raise FlowError("push 先 URL に判定できない文字が含まれます（pushguard）")
    if "://" in url:
        rest = url.split("://", 1)[1]
        authority, _, path = rest.partition("/")
        host = authority.rsplit('@', 1)[-1]
    elif ":" in url:
        host, _, path = url.partition(":")
        host = host.rsplit('@', 1)[-1]
    else:
        return None  # ':' を含まない文字列は、git がローカルのパスとして扱う
    if _UNSAFE_HINT_RE.search(url):
        raise FlowError("push 先 URL に判定できない文字が含まれます（pushguard）")
    norm = f"{host}/{path}".lower().removesuffix("/")
    if "/" in norm:
        norm = norm.removesuffix(".git")
    norm += "/"
    if not host or "://" in norm:
        raise FlowError("push 先 URL のホストまたはパスを判定できません（pushguard）")
    if _LOOPBACK_RE.fullmatch(norm):
        return None
    return norm


def allowed_prefixes(git: GitRunner = run_git, cwd: str | None = None) -> list[str]:
    """global・system の git config の `pushguard.allow`（include を含む。repo 側の .git/config と -c は読まない）。"""
    res = git(["config", "--show-scope", "--includes", "--get-all", "pushguard.allow"], cwd=cwd)
    entries: list[str] = []
    for line in res.stdout.splitlines() if res.returncode == 0 else []:
        scope, _, value = line.partition("\t")
        if scope in ("global", "system") and value.strip():
            entry = value.strip().lower()
            entry = entry.split("://", 1)[-1]
            entries.append(entry.rstrip("/") + "/")
    return entries


def _allow_hint(norm: str) -> str:
    host, _, path = norm.partition("/")
    owner, _, _ = path.partition("/")
    owner_prefix = f"{host}/{owner + '/' if owner else ''}"
    command = 'git config --file "$HOME/.config/git/config.local" --add pushguard.allow'
    lines = ["保有する範囲なら、必要な方だけ追加してください。",
             f'  アカウント／Org 全体: {command} "{owner_prefix}"']
    if norm != owner_prefix:
        lines.append(f'  このリポジトリだけ: {command} "{norm}"')
    lines += ["  直接編集するなら ~/.config/git/config.local に追記:", "[pushguard]", f"    allow = {owner_prefix}",
              "  確認: git config --show-scope --includes --get-all pushguard.allow",
              "  会社の機は chezmoi init --prompt でも登録できます。"]
    return "\n".join(lines)


def check_push_url(url: str, git: GitRunner = run_git, cwd: str | None = None, *, windows: bool = False) -> None:
    """push 先が許可プレフィックスに無ければ FlowError。許可リストが空なら、ネットワーク宛の push はすべて拒否する。"""
    norm = normalize_push_url(url, windows=windows)
    if norm is None:
        return
    allowed = allowed_prefixes(git, cwd)
    if not allowed:
        raise FlowError(f"push 先 '{norm}' を判定する許可リスト（git config pushguard.allow）が未設定です\n" + _allow_hint(norm))
    if not any(norm.startswith(prefix) for prefix in allowed):
        raise FlowError(f"push 先 '{norm}' は、保有する範囲（git config pushguard.allow）にありません\n" + _allow_hint(norm))


def check_remote_push_urls(remote: str, git: GitRunner = run_git, cwd: str | None = None, *, windows: bool = False) -> None:
    """remote の push 先 URL（`pushurl` を含め全件）をすべて検査する。取得できなければ FlowError。"""
    res = git(["remote", "get-url", "--push", "--all", "--", remote], cwd=cwd)
    urls = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()] if res.returncode == 0 else []
    if not urls:
        raise FlowError(f"remote '{remote}' の push 先 URL を取得できないため、push を行いません（pushguard）")
    for url in urls:
        check_push_url(url, git, cwd, windows=windows)
