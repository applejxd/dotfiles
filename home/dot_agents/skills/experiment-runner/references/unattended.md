# 無人実行で避けること

## 「承認が要るか」を判断基準にしない

1. **無人では `ask` が確認にならない**: pi の TUI・背景の子（親画面へ転送）は `promptTimeoutMs`（5 分）で自動拒否されサイクルが無駄になる。`auto-approve`（旧 `yoloMode`、`45.0.0` で `--auto-approve` / `/permission-system:auto-approve` に移行）では `ask` が自動承認される（`deny` のみ有効）。
2. **`ask` / `deny` に載っていない破壊的操作がある**: `docker run -v /:/host`、`uv tool install`、`mise use -g` など、権限ポリシーに無くても環境を変える操作は実在する。**止められていない = やってよい、ではない。**

## 3 つの禁止基準（該当すればやらない）

1. **不可逆か**: 本体の履歴変更・削除・履歴破壊（専用 worktree の枝へのコミットは枝ごと捨てられるので可）
2. **外部に見えるか**: リモート push・PR/issue 作成・外部サービス書き込み
3. **環境を変えるか**: グローバルなパッケージ導入・システム設定・常駐プロセス

迷ったらやらずにレポートへ「やりたかったこと」を書く。

## 代表的な禁止操作と代替

| 操作 | 基準 | 代替 |
| --- | --- | --- |
| `git push` / `gh pr create` / `gh issue *` | 外部 | しない。本文案は `.tmp/away/` か `report.md` に置く |
| 本体作業ツリーでの編集・`git add`/`commit` | 不可逆 | 専用 worktree の枝で行う |
| `git clean` / `reset --hard` / `branch -D` / `checkout --` / `restore` / `stash drop` | 不可逆 | 触らない |
| worktree 外への `rm` / `find -delete`、`docker rm/rmi/prune` | 不可逆 | 消さない |
| `sudo`、`git config`、`docker run --privileged / -v /:`、`cmake --install` | 環境 | 使わない（必要性をレポートに書く） |
| `apt` / `brew` / `pip install` / `pipx` / `uv tool install` / `npm -g` / `mise use -g` / `mise install` | 環境 | worktree 内で `uv add` / `uv sync` / `uv run --with` / `mise exec` |
| 長時間のバックグラウンド常駐 | 環境 | `timeout` で上限を付けサイクル内で完結させる |

## やってよいこと・秘密・子への注意

- **可**: 読み取り（`git diff/log/grep`・ドキュメント・`gh` 読み取り）、専用 worktree 内でのファイル編集・コミット・ローカル依存変更・既存テスト/lint 実行、親による `.tmp/away-shift/<run-id>/` と `<worktree>/.tmp/away/` への記録。
- **秘密**: `.env`・トークン・鍵の中身をログ・レポート・コミットに残さない（存在の有無のみ）。
- **子の制約（旧版の `stop` で実測。版は記録なし。0.91.0 の `subagent_stop` は未再測定）**: 停止は子のサブプロセスを止めないため `timeout`＋`audit --kill` が必須。子はスキル本文を読まないため制約は `brief-common.md` で渡す。子の自己申告は信じず、親が再検証し審査ログで確認有無を確かめる。
