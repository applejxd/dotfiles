# pi-worktree-trust（ローカル）

信頼済み（`trust.json` で `decision: true`）の本体リポジトリから作成された Git worktree（T3 Code の `~/.t3/worktrees/…` 等）へ、Pi の `project_trust` を現在セッション限り（`remember: false`）で自動継承する。自宅・会社・全 OS 共通で配る。

## 対象と動作

- `pi.on("project_trust")` と `@earendil-works/pi-coding-agent` の `ProjectTrustStore` / `getAgentDir` を使う。
- 子プロセス（`git` 等）は一切起動せず、`node:fs` / `node:path` の読み取りだけで解決する。通常リポジトリや非 Git フォルダでは `ProjectTrustStore` も開かず `{ trusted: "undecided" }` を返す。
- **worktree 側の明示設定を最優先**: `event.cwd`（および `realpath` 正規化パス・その親ディレクトリ）に保存済みの決定（`true` / `false`）が既にある場合は何も介入せず `{ trusted: "undecided" }` を返し、拒否設定を上書きしない。
- **本体リポジトリの特定と検証**:
  1. `event.cwd`（`realpath` 解決済み）から親方向へ辿り、最初に見つかる `.git` が symlink でない通常ファイル（8 KiB 以下）かつ `gitdir: <gitdirPath>` 形式であることを確認する（通常の `.git` ディレクトリや symlink が先に見つかった場合はその場で打ち切る）。
  2. `<gitdirPath>` の実体 `<gitdirReal>` 配下の通常ファイル `commondir`（1 行目 trim）から `<commonGitDirReal>` を解決し、basename が `.git` の実在ディレクトリかつ `<gitdirReal>` が `<commonGitDirReal>/worktrees/<entry>` 直下であることを検証する（`<gitdirReal>/gitdir` が存在するときは逆リンク先が当該 worktree の `.git` と一致することも検証する）。
  3. `<commonGitDirReal>` の親ディレクトリ `<mainRepo>` に対し `store.getEntry(mainRepo)?.decision === true` のときだけ `{ trusted: "yes", remember: false }` を返す（`trust.json` を短命な worktree パスで肥大化させない）。
- API 不在・壊れたファイル・巨大ファイル・symlink ループ・例外発生時はすべて `{ trusted: "undecided" }` にフェイルクローズする。

方針・理由・撤去条件は [ADR-0031](../../../../../docs/adr/0031-evaluate-existing-extensions-first.md)（「例外として残す自作の一覧」）および [仕様書](../../../../../docs/spec/agent-config-generation.md#worktree-への-project-trust-継承) を参照。

## 試験

```bash
node --test test/agents/pi_stock/worktree_trust.test.mjs
uv run --with pytest --no-project pytest test/test_pi_worktree_trust.py -q
```

## 撤去

1. `home/.chezmoitemplates/pi-stock-packages` の `./local-packages/pi-worktree-trust` の 1 行を消す。
2. このディレクトリ（`home/dot_pi/agent/local-packages/pi-worktree-trust/`）を消し、`test/test_pi_worktree_trust.py`・`test/agents/pi_stock/worktree_trust.test.mjs`・`scripts/verify.py`・`test/test_pi_stock_config.py` の対応箇所も消す。
3. 配備済みの機を片付けるため、`home/.chezmoiremove` に `.pi/agent/local-packages/pi-worktree-trust` を足す。
