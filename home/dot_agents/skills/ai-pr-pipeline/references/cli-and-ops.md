# tachy の CLI と運用手順

通常は `tachy` を PATH から呼ぶ。作業ツリーの未配備版を検証するときは `python3 home/dot_agents/skills/ai-pr-pipeline/scripts/tachy_cli.py --help` を使う。Python 3.11 以上が必要。

## 日常の PR 運用

1. 作業枝は Git / T3 の worktree で作る。`dotfiles` は `git worktree add -b ai/<slug> .tmp/worktrees/<slug> origin/develop`。
2. ローカル検証・独立レビュー後にコミットし、`tachy pr --dry-run` で base・head・ゲートを確認する。複数 remote では `--remote` を明示する（既定は `origin`）。
3. `tachy pr --title "feat: 件名" --body "要約と検証結果"` で提出する。非 strict の個人環境では `--wait 900` で結果を待てる。strict の進捗は `tachy status` または T3 の PR 監視で追う。
4. マージ後は必要な資料を退避し、`tachy cleanup --worktrees --dry-run` → `tachy cleanup --worktrees`。保護枝、未マージ、対象範囲外の枝を消さない。worktree を指定した場合でも未退避の無視ファイルを事前に `git clean -ndX` で確認する。

`dotfiles` の保護パスでは人間の通常 PR 承認を待つ。App は `.github/workflows/` を送らない。`main` 昇格は人間が `mise run promote` で行う。

レビュー契約・判定に必要な資料は親が `.tmp/review/` にまとめる。reviewer は外部ディレクトリを直接読まない。

## 初期化と診断

- `tachy doctor --json` で認証・ティア・設定元・CI と保護を確認する。
- `tachy init --tier checked --emit-only --no-auto-merge` は、checked の設定を生成する。コミット・push は行わない。機だけで有効化する場合は `--local` を使う。
- `tachy init --tier strict --emit-only` は、GitHub 向けの設定・CODEOWNERS を準備する。既存の CI や保護を勝手に置き換えない。
- `--apply` は人間に引き継ぐ。保護に必要な CI や CODEOWNERS が対象枝に存在することを確認してから適用する。
