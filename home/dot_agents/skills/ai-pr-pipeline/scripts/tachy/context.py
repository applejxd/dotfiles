"""コマンドの実行文脈（接続先・認証・設定・検問）をまとめる。標準ライブラリのみ。

`build_context` が、remote から接続先を決め、2 層設定を解決し、ティアに応じた認証・検問のアダプタを組む。
試験は同じシグネチャの工場関数を差し込んで、偽の API・検問で動かす。
"""
from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .auth import AuthAdapter, make_auth
from .common import GitRunner, run_git
from .config import TachyConfig, load_config
from .forge import ForgeClient, Target, detect_forge, resolve_create_target, resolve_target
from .gate import Gate, make_gate


@dataclass
class Context:
    kind: str
    target: Target
    api: Any
    fc: ForgeClient | None
    config: TachyConfig
    auth: AuthAdapter
    gate: Gate
    root: Path | None
    git: GitRunner = run_git
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    log: Callable[[str], None] = field(default=print)
    result: dict[str, Any] = field(default_factory=dict)

    def connect(self) -> None:
        self.api = self.auth.make_api(self.kind, self.target.base_url)
        self.fc = ForgeClient(self.kind, self.api, self.target.owner, self.target.repo)


def git_toplevel(cwd: str | None, git: GitRunner = run_git) -> Path | None:
    res: subprocess.CompletedProcess = git(["rev-parse", "--show-toplevel"], cwd=cwd)
    return Path(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip() else None


def build_context(
    args: Any, *, connect: bool = True, create: bool = False, env: dict[str, str] | None = None, git: GitRunner = run_git,
) -> Context:
    """connect=False のときは API を作らない（doctor が設定だけを先に表示するため）。create=True は repo がまだ無い `init --create`。"""
    env = dict(os.environ) if env is None else env
    root = git_toplevel(args.cwd, git)
    kind = detect_forge(forge=args.forge, url=args.url, remote=args.remote, cwd=args.cwd, env=env, git=git)
    if create:
        target = resolve_create_target(
            url=args.url, owner=getattr(args, "owner", None), name=getattr(args, "name", None), remote=args.remote, cwd=args.cwd,
            env=env, git=git)
    else:
        target = resolve_target(kind, url=args.url, repo=args.repo, remote=args.remote, cwd=args.cwd, env=env, git=git)
    config = load_config(root, target.slugs, env=env)
    auth = make_auth(config, token_file=args.token_file, env=env, repository=target.repo)
    gate = make_gate(config, git)
    ctx = Context(kind, target, None, None, config, auth, gate, root, git)
    if connect:
        ctx.connect()
    return ctx
