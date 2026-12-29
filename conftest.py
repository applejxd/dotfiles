"""リポジトリ全体の pytest 共通前提。

開発者の実機に `core.hooksPath` や `commit.gpgSign` が適用されていても、
使い捨てリポジトリを作る各テストがホストの global / system Git 設定や外部 `GIT_*` 環境変数に
引きずられないように遮断する。`test/` 配下だけでなくスキル同梱テストにも適用する。
"""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def isolate_host_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
