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


def normalize_push_url(url: str, *, windows: bool = False) -> str | None:
    """正規化した `host/path/`。ネットワークを通らない宛先（ローカル・file://・ループバック）は None（対象外）。

    判定できない文字（`%` `\\` `..` `#` `?`）を含むときは FlowError（拒否側に倒す）。
    """
    if url.startswith(("/", "./", "../", "file://")):
        return None
    if windows and _WIN_DRIVE_RE.fullmatch(url):
        return None
    if any(ch in url for ch in ("%", "\\", "#", "?")) or ".." in url:
        raise FlowError(f"push 先 {url!r} に判定できない文字（% \\ .. # ?）が含まれます（pushguard）")
    if "://" in url:
        rest = url.split("://", 1)[1]
        authority, _, path = rest.partition("/")
        norm = f"{authority.rsplit('@', 1)[-1]}/{path}"
    elif ":" in url:
        host, _, path = url.partition(":")
        norm = f"{host.rsplit('@', 1)[-1]}/{path}"
    else:
        return None  # ':' を含まない文字列は、git がローカルのパスとして扱う
    norm = norm.lower()
    if norm.endswith("/"):
        norm = norm[:-1]
    if norm.endswith(".git"):
        norm = norm[: -len(".git")]
    norm += "/"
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


def check_push_url(url: str, git: GitRunner = run_git, cwd: str | None = None, *, windows: bool = False) -> None:
    """push 先が許可プレフィックスに無ければ FlowError。許可リストが空なら、ネットワーク宛の push はすべて拒否する。"""
    norm = normalize_push_url(url, windows=windows)
    if norm is None:
        return
    allowed = allowed_prefixes(git, cwd)
    if not allowed:
        raise FlowError(f"push 先 '{url}' を判定する許可リスト（git config pushguard.allow）が未設定です。"
                        "利用者が ~/.config/git/config.local に [pushguard] allow = <host>/<owner>/ を足してください")
    if not any(norm.startswith(prefix) for prefix in allowed):
        raise FlowError(f"push 先 '{url}'（{norm}）は、保有する範囲（git config pushguard.allow）にありません")


def check_remote_push_urls(remote: str, git: GitRunner = run_git, cwd: str | None = None, *, windows: bool = False) -> None:
    """remote の push 先 URL（`pushurl` を含め全件）をすべて検査する。取得できなければ FlowError。"""
    res = git(["remote", "get-url", "--push", "--all", "--", remote], cwd=cwd)
    urls = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()] if res.returncode == 0 else []
    if not urls:
        raise FlowError(f"remote '{remote}' の push 先 URL を取得できないため、push を行いません（pushguard）")
    for url in urls:
        check_push_url(url, git, cwd, windows=windows)
