---
name: ai-pr-pipeline
description: "GitHub / Gitea の PR を tachy v2 で提出し、指定された検問と CI を通ってから取り込む。fast（CI）、checked（3 色検問＋CI）、strict（GitHub App＋CODEOWNERS）の 3 ティアを扱う。「PR を出して」「CI が通ったら取り込んで」「CI を足して」「複数 Issue を bundle でまとめて」「Gitea のパイプラインをセットアップして」「tachy の使い方」で使う。単発の Issue/PR 操作は github-operations、設計相談だけの依頼には使わない。"
---

# AI PR パイプライン — tachy v2

GitHub / Gitea のどちらも `tachy` を使う。組織の認証・承認・公開ルールを優先し、会社プロファイルの機では `applejxd/dotfiles` に Issue 作成・PR 作成・push をしない。

| ティア | 守り | 着地 |
| --- | --- | --- |
| `fast`（既定） | CI の緑 | 通常は client に固定。Gitea で意図してサーバ予約を選んだ場合はサーバのみ |
| `checked` | 3 色検問＋CI。必要なら同僚レビュー | 自動マージは client のみ。手動マージで CI を使わない repo は公開前検問を通して PR 提出まで |
| `strict` | GitHub App、CODEOWNERS、必須チェック。`dotfiles` はこのティア | App 名義で Squash Auto-Merge を予約。保護パスには Code Owner の承認が必要 |

設定は **リポジトリの `.github/tachy.toml` ＞ 機の `~/.config/tachy/repos.toml` の一致エントリ ＞ 機既定**。機既定は `TACHY_DEFAULT_TIER` ＞ `~/.config/tachy/config.toml` ＞ `fast`。資格情報のパスをリポジトリにコミットしない。`doctor --json` で適用ティアと設定元を確認する。

| 動詞 | 用途 |
| --- | --- |
| `init` | 設定・最小 CI の準備。AI は `--emit-only`、`--apply` は人間に渡す |
| `pr` | 現在枝を提出・着地。`--dry-run` で事前確認。個人 repo では原則 `--wait 900`、通常の `fast` は `--mode client` を追加 |
| `bundle land <id>` | 子を `pr --base bundle/<id>` で揃えた後、fast でまとめて着地 |
| `check` | `merge_gate.py` の検問を単独実行する |
| `doctor` | 認証・ティア・設定元・CI と保護を診断する |
| `status` | 対象 PR の CI・承認・マージ状態を確認する |
| `cleanup --worktrees` | マージ済みのローカル枝・対象 worktree を片付ける。先に `--dry-run` |

1. 作業枝・worktree は Git または T3 で作る。`dotfiles` は `origin/main` 基点の `ai/*`。
2. ローカル検証・独立監査・コミット後、`tachy pr --dry-run`。赤では公開しない。黄は原則停止するが、checked の公開前検問で同僚レビュー必須だけが理由なら PR を出して承認を待つ。
3. 提出した PR をリンクし、[提出後の監視と着地](#提出後の監視と着地)に従う。`.github/workflows/**` は `dotfiles` の App では送らない。
4. マージ後は `.tmp/keep/` の必要物を退避してから片付ける。GitHub の作業ブランチ自動削除が無効なら `pr` / `doctor` が設定先を案内する。App の導入・保護設定変更は人間が実行する。

## 提出後の監視と着地

- **マージ主体は 1 つ**: `strict` は GitHub の Auto-Merge、`fast` / `checked` の client 自動着地は稼働中の `tachy pr --wait` だけに任せる。Gitea でサーバ予約済みの場合はサーバだけに任せ、手動マージ設定なら自動マージしない。別のマージ操作を重ねない。
- **監視担当は 1 人**: `tachy pr --wait` が監視中は別の監視を始めない。未マージで終了したら親または担当 1 人が引き継ぎ、GitHub の PR は T3 の `watch_pull_request`、使えない環境では forge の監視手段で見届ける。client 着地を再開するなら、別監視を止めてから `tachy pr --wait` に戻す。
- **Gitea など GitHub 以外の forge**: `watch_pull_request` 単独の自動起床に頼らず、提出時は `tachy pr --wait 900` で CI 完了を見届けることを優先する。未完了で戻ったら、引き継いだ担当が対象リポジトリで `tachy status` を確認し、着地は最新の `origin/main` でも照合する。
- **Approve は CI の後**: `strict` の保護パスでは `--wait` でも `status: "awaiting-approval"`・終了コード `0` で即終了する。監視担当が `tachy` の結果 JSON の `head_sha`（提出・検証済み SHA）と最新 PR HEAD の一致、および同じ SHA の全必須 CI 成功を確認してから、人間へ GitHub の Approve を頼む。HEAD が変わったら再検証し、CI 未到着を成功と見なさない。
- **CI 失敗の切り分け**: `ci_logs` で原因を確認する（T3 外では forge の同等機能）。0 ステップの `cancelled` など確認できたランナー障害は `ci_rerun` で再試行する（PR あたり最大 2 回）。コード・テスト起因なら基準や上限を緩めず修正・再検証して再提出する（PR あたり最大 2 ラウンド）。原因不明、上限到達、または人間の判断・権限が必要なら、自動対応を止めて状況を報告する。

独立 reviewer は `external_directory: deny` を維持し、親が `.tmp/review/` に渡した資料だけを読む。

- [コマンドと運用](references/cli-and-ops.md)・[Gitea/GitHub の fast](references/gitea-flow.md)
- [GitHub App 導入](references/github-setup.md)・[Gitea 導入](references/gitea-setup.md)・[ローカル E2E](references/gitea-parallel-sandbox.md)
- [T3 と checked の検問](references/t3-github-flow.md)・[Issue 起点](references/issue-driven-workflow.md)・[並列実装](references/use-cases.md)
