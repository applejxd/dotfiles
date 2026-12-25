---
name: ai-pr-pipeline
description: "GitHub / Gitea の PR を tachy v2 で提出し、指定された検問と CI を通ってから取り込む。fast（CI）、checked（3 色検問＋CI）、strict（GitHub App＋CODEOWNERS）の 3 ティアを扱う。「PR を出して」「CI が通ったら取り込んで」「CI を足して」「複数 Issue を bundle でまとめて」「Gitea のパイプラインをセットアップして」「tachy の使い方」で使う。単発の Issue/PR 操作は github-operations、設計相談だけの依頼には使わない。"
---

# AI PR パイプライン — tachy v2

GitHub / Gitea のどちらも `tachy` を使う。組織の認証・承認・公開ルールを優先し、会社プロファイルの機では `applejxd/dotfiles` に Issue 作成・PR 作成・push をしない。

| ティア | 守り | 着地 |
| --- | --- | --- |
| `fast`（既定） | CI の緑 | Gitea は安全に保護を設定できるときだけサーバ予約。設定できなければ client が CI を待つ。GitHub は client |
| `checked` | 3 色検問＋CI。必要なら同僚レビュー | 通常は client。手動マージで CI を使わない repo は公開前検問を通して PR 提出まで |
| `strict` | GitHub App、CODEOWNERS、必須チェック。`dotfiles` はこのティア | App 名義で Squash Auto-Merge を予約。保護パスには Code Owner の承認が必要 |

設定は **リポジトリの `.github/tachy.toml` ＞ 機の `~/.config/tachy/repos.toml` の一致エントリ ＞ 機既定**。機既定は `TACHY_DEFAULT_TIER` ＞ `~/.config/tachy/config.toml` ＞ `fast`。資格情報のパスをリポジトリにコミットしない。`doctor --json` で適用ティアと設定元を確認する。

| 動詞 | 用途 |
| --- | --- |
| `init` | 設定・最小 CI の準備。AI は `--emit-only`、`--apply` は人間に渡す |
| `pr` | 現在枝を提出・着地。`--dry-run` で事前確認。個人の非 strict は原則 `--wait 900`、`dotfiles` は `tachy pr` |
| `bundle land <id>` | 子を `pr --base bundle/<id>` で揃えた後、fast でまとめて着地 |
| `check` | `merge_gate.py` の検問を単独実行する |
| `doctor` | 認証・ティア・設定元・CI と保護を診断する |
| `status` | 対象 PR の CI・承認・マージ状態を確認する |
| `cleanup --worktrees` | マージ済みのローカル枝・対象 worktree を片付ける。先に `--dry-run` |

1. 作業枝・worktree は Git または T3 で作る。`dotfiles` は `origin/main` 基点の `ai/*`。
2. ローカル検証・独立監査・コミット後、`tachy pr --dry-run`。赤では公開しない。黄は原則停止するが、checked の公開前検問で同僚レビュー必須だけが理由なら PR を出して承認を待つ。
3. 提出した PR をリンクする。T3 で監視を引き継ぐときは `watch_pull_request` を使い、保護パスの承認は人間を待つ。`.github/workflows/**` は `dotfiles` の App では送らない。
4. マージ後は `.tmp/keep/` の必要物を退避してから片付ける。GitHub の作業ブランチ自動削除が無効なら `pr` / `doctor` が設定先を案内する。App の導入・保護設定変更は人間が実行する。

独立 reviewer は `external_directory: deny` を維持し、親が `.tmp/review/` に渡した資料だけを読む。

- [コマンドと運用](references/cli-and-ops.md)・[Gitea/GitHub の fast](references/gitea-flow.md)
- [GitHub App 導入](references/github-setup.md)・[Gitea 導入](references/gitea-setup.md)・[ローカル E2E](references/gitea-parallel-sandbox.md)
- [T3 と checked の検問](references/t3-github-flow.md)・[Issue 起点](references/issue-driven-workflow.md)・[並列実装](references/use-cases.md)
