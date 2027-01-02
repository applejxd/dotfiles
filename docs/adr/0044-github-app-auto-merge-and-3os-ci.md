# develop 統合を GitHub App + 3 OS CI + CODEOWNERS 0 承認 Auto-Merge へ移行する

- **ステータス**: Accepted
- **日付**: 2026-11-27（2026-11-29 CODEOWNERS・`tachy` 運用へ更新）
- **決定者**: applejxd
- **結論**: `develop` への統合はローカル `git flow feature finish` をやめ、専用 GitHub App が汎用 CLI `tachy` から `ai/*` PR を立て、3 OS CI の `ci-gate` と `.github/CODEOWNERS` 0 承認ゲート通過後に Squash Auto-Merge する。

> **部分改定（2026-12-23）**: 統合先と片付けの更新対象を `develop` から `main` へ（`develop` は廃止）改めた（[ADR-0049](0049-dotfiles-github-flow-single-main.md)）。保護パスの範囲は ADR-0049 と [ADR-0050](0050-allow-agent-safe-update-with-hardened-boundary.md) でも改めた。現行の片付けの手順は [全体パイプライン仕様](../spec/automation-pipeline.md#全体構成5-段階)。
> それ以外の決定は有効。以下の本文は決定当時のまま残している。
>
> **部分改定（2026-12-22）**: `tachy` の実装（`ai_pr_cli.py` → `tachy v2`）と `.github/CODEOWNERS` の保護パス範囲（最小核へ縮小）を [ADR-0048](0048-tachy-v2-tiered-pipeline.md) で改めた。
> 専用 GitHub App による権限分離と 3 OS `ci-gate` の決定は有効。以下の本文は決定当時のまま残している。

## コンテキスト

- 背景: Windows ネイティブ・Ubuntu/WSL・macOS の 3 OS で dotfiles を開発しており、計画合意後の検証・統合・片付けを自動化したい。
- 問題: ローカル `git flow` 直統合では他 OS の検証と外部ゲートを強制できず、ローカルの glob 規則だけでは `git push` の危険引数を完全に塞げない。
- 制約: 個人公開リポジトリ（GitHub Free）では Merge Queue や Push rulesets が使えず、PR 作成者本人は自分の PR を Approve できない。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 専用 GitHub App + 3 OS `ci-gate` + CODEOWNERS 0 承認 Squash Auto-Merge | サーバ側で権限境界と 3 OS 検証を強制でき、通常変更は 0 承認で自動統合できる | 初回の App 登録と Ruleset 設定が要る | 採用 |
| 2. ローカル `git flow` 維持＋Windows 修正のみ | 変更量が最小 | 他 OS 検証とサーバ側ゲートを強制できない | 却下 |
| 3. Tailnet 内プライベート Git サーバ＋自宅実機ランナー | 非公開で実機を回せる | インフラと `$HOME` 隔離の維持費が重い | 却下 |
| 4. 開発環境を Linux 1 本へ集約 | OS 差が消える | Windows ネイティブ開発を続ける要件に反する | 却下 |
| 5. 本人名義の Fine-grained PAT | 発行が 1 分で済む | `Repository admin` バイパスを継承し得る | 却下 |

## 決定事項

選択肢 1 を採用し、旧方針 [ADR-0039](0039-merge-to-develop.md) を置き換える。

1. PR 提出入口: 作業枝を `ai/<slug>` に統一し、専用 GitHub App（`applejxd-dotfiles-ai`、`contents: write` / `pull_requests: write` / `metadata: read` のみ、bypass 対象外）が汎用 CLI `tachy`（`home/dot_agents/skills/ai-pr-pipeline/scripts/ai_pr_cli.py`）経由で `gitleaks` 走査・非強制 push・PR 作成・Squash Auto-Merge 予約を行う。
2. 信頼境界と保護パス: 真の境界はサーバ側に置く。`.github/workflows/**` は App に `workflows` 権限を与えず push 時に物理拒否する（人手 push）。保護パス（正本は `.github/CODEOWNERS`）は Ruleset `28273156`（`required_approving_review_count: 0`・`require_code_owner_review: true`）により通常の PR Approve 待ちにし、通常変更（docs・一般 dotfiles 等）は 3 OS `ci-gate` 通過後に 0 承認で自動統合する（実測: [CODEOWNERS 調査](../research/agents/codeowners-ai-pr-pipeline-2026-11.md)）。
3. 秘密鍵保護: `~/.config/dotfiles-ai` の App 秘密鍵は pi のファイルツールと `pib` 囲い内から読めないよう保護する。
4. 終了後の片付け: リモートは `delete_branch_on_merge` と未マージ close 時ワークフロー（`cleanup-closed-ai-branch.yml`）で削除する。ローカルは `tachy cleanup --verify` で `merged` かつ SHA 一致の枝だけ削除し `develop` を `ff-only` 更新する。

## 決定の確認方法

- [x] App トークンによる `.github/workflows/**` push が GitHub サーバ側で拒否されること（2026-11-28 実測）
- [x] App トークンによる `develop` 直接 push が Ruleset（`GH013`）で拒否されること（2026-11-28 実測）
- [x] 通常 PR が 3 OS `ci-gate` 通過後に 0 承認で Squash Auto-Merge され、枝と worktree が片付くこと（2026-11-28 実測）
- [x] 保護パス PR が通常テスト通過後にオーナー承認待ちとなり、Approve 後に自動統合されること（2026-11-28〜29 実測）
- [x] 未マージ close した `ai/*` PR のリモート枝が自動削除されること（2026-11-28 実測）

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | Windows / Linux / macOS のどこからでも 3 OS 検証・自動統合・片付けを同じ流れで回せる |
| 悪い結果 | `ai/*` PR の履歴が公開リポジトリに残り、App 秘密鍵の他端末配布（Bitwarden）が要る |
| 中立 | 統合先が GitHub Squash になったことで、未 push マージコミットと `chezmoi update` の衝突が解消した |
| 悪い結果（2026-12-21 追記） | GitHub ホストの macOS ランナーの割り当て失敗（直近 50 run のうち 3 run 以上。連続することもある）で PR が止まる。対応として、`ci-gate` は `macos` の `abandoned` だけを未検証のまま通す（[testing.md](../spec/testing.md#3-os-の-github-actionsciyml-と-ci-gate)、[実測](../research/agents/ci-macos-runner-abandoned-2026-12.md)）。この間、その PR の macOS 検証は省かれる |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 運用 CLI（`tachy` / `ai_pr.py`）の最小自作の根拠
- [ADR-0039](0039-merge-to-develop.md): 本 ADR で置き換えた旧 `develop` 統合方針
- [ADR-0043](0043-delegate-bounded-implementation-to-a-single-worker.md): PR 提出前の実装・独立監査の委譲方針
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): 後続の `main` 昇格と端末安全更新の方針
