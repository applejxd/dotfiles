# tachy の CLI と運用手順

通常は `tachy` を PATH から呼ぶ。作業ツリーの未配備版を検証するときは `python3 home/dot_agents/skills/ai-pr-pipeline/scripts/tachy_cli.py --help` を使う。Python 3.11 以上が必要。

## 日常の PR 運用

1. 作業枝は Git / T3 の worktree で作る。`dotfiles` は `git worktree add -b ai/<slug> .tmp/worktrees/<slug> origin/main`。
2. ローカル検証・独立レビュー後にコミットし、`tachy pr --dry-run` で base・head・ゲートを確認する。複数 remote では `--remote` を明示する（既定は `origin`）。
3. `tachy pr --title "feat: 件名" --body "要約と検証結果"` で提出する。待機・監視の引き継ぎ・Approve の条件は [提出後の監視と着地](../SKILL.md#提出後の監視と着地) に従う。`tachy status` は状態の確認に使える。
4. マージ後は必要な資料を退避し、`tachy cleanup --worktrees --dry-run` → `tachy cleanup --worktrees`。保護枝、未マージ、対象範囲外の枝を消さない。worktree を指定した場合でも未退避の無視ファイルを事前に `git clean -ndX` で確認する。

`dotfiles` の保護パスでは人間の通常 PR 承認を待つ。App は `.github/workflows/` を送らない。PR は `main` に直接統合する。端末の安全更新は人間が行う。

## checked の手動マージと CI

`auto_merge = false` または `pr --no-auto-merge` では、自動マージせず PR を残す。`ci_policy` は repo 設定またはローカル repo 設定に書く。

| `ci_policy` | checked の手動マージ時の動作 |
| --- | --- |
| `auto`（既定） | push / pull_request で動く workflow があれば CI を待ち、`pre-merge` まで実行する。無ければ `pre-open` → push → PR 提出で終了する。`--fix` は従来どおり最小 CI を追加する。 |
| `required` | CI を省略しない。対象 workflow が無ければ提出前に停止する（終了コード `5`）。 |
| `disabled` | `tier = "checked"` かつ設定の `auto_merge = false` の場合のみ指定可能。workflow の有無にかかわらず `pre-open` → push → PR 提出で終了する。CI を追加する `--fix` は実行しない。 |

CI 待機のない提出では PR 番号・URL・検問した SHA を表示するので、人間が PR の差分を確認してマージを判断する。公開前の黄理由が同僚レビュー必須（`PEER_REVIEW_REQUIRED`）だけなら、同僚がレビューできるよう `--open-on-yellow` なしで提出する。自動マージ有効時はその場で承認待ち（終了コード `10`）になり、マージしない。他の黄理由がある場合は原則停止する（`--open-on-yellow` なら提出のみ）。

CI 必須の自動マージや fast / strict の動作は変わらない。信頼済み base 設定より `ci_policy` を弱める変更（`required` → `auto` → `disabled` の方向）は、作業枝でそのまま適用できない。

## 初期化と診断

- `tachy doctor --json` で認証・ティア・設定元・`ci_policy`・CI と保護を確認する。
- GitHub で `Automatically delete head branches` が無効なら、`pr` / `doctor` が Settings の URL を案内する。管理者権限が確認できれば `gh api` の有効化コマンドも案内するが、自動では設定を変更しない。
- `tachy init --tier checked --emit-only --no-auto-merge` は、checked の設定を生成する。コミット・push は行わない。機だけで有効化する場合は `--local` を使う。
- `tachy init --tier strict --emit-only` は、GitHub 向けの設定・CODEOWNERS を準備する。既存の CI や保護を勝手に置き換えない。
- `--apply` は人間に引き継ぐ。保護に必要な CI や CODEOWNERS が対象枝に存在することを確認してから適用する。

`init` / `pr --fix` の最小 CI を超えて CI の検査・テストを追加・拡充するときは、`test-design` で設計する（探索を要する純粋ロジックの網羅検証は `formal-verify`）。
