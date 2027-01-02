# GitHub・Gitea における CODEOWNERS 0 承認ゲートと AI PR パイプラインの先行事例調査・実測（2026-11）

観測日: 2026-11-28。GitHub と Gitea（v28.4.0 / `29-dev`）で「通常変更は 0 Approve で自動 Squash Merge、保護パスのみ人間の通常 PR Approve を必須、workflow 定義は AI からの push をサーバ側で物理拒否」を実現できるかを、一次資料調査と実機実験の両面で確かめた記録。あわせて AI 駆動開発での大量 PR・自動審査・自動マージの先行事例を整理した。

## 1. 結論（要点）

- **GitHub・Gitea とも実機で全ケース合格**: `required_approvals: 0` ＋ `CODEOWNERS` レビュー必須 ＋ 分離アカウント（GitHub App / Gitea Bot）＋ Auto-Merge の組み合わせで、**通常変更の 0 承認自動統合・保護パス編集のブロック・保護パス純粋削除のブロック・人間 PR Approve 後の Auto-Merge 発火**が実機で成立した。
- **承認 UX の改善**: GitHub Environment（Actions デプロイ承認画面）と異なり、通常の PR Approve 画面で完結するため、iOS GitHub アプリや Gitea PR 画面から 1 タップで承認できる。
- **先行事例との整合**: 最小権限の専用 App/Bot、決定論的な提出 CLI（推論と git 操作・資格情報の分離）、CI 修正 2 ラウンド上限、`.github/workflows/**` の人手 push 分離は、Stripe Minions / Spotify Honk / Shopify Dispatch / GitHub `gh-aw` 等の 2026 年プラクティスと一致する。
- **必須の補強点**: GitHub / Gitea とも `CODEOWNERS` の構文エラー・不存在ユーザーは **fail-open**（黙って素通り）するため、CI での構文検査（GitHub は `GET /repos/{owner}/{repo}/codeowners/errors`）と全候補パス（ルート・`docs/`・`.github/`・`.gitea/`）自身の保護が必須。

## 2. GitHub 実機実測（`applejxd/dotfiles` 一時ブランチ `exp/codeowners-base`）

### 実験条件（2026-11-28）

- 対象: 個人アカウント所有の Public リポジトリ `applejxd/dotfiles` に一時ブランチ `exp/codeowners-base`（`2ae891b9`）と一時 Ruleset `exp-codeowners-zero-approval`（ID `28320270`）を作成（本番 `develop` / `main` は無変更、実験後に Ruleset・ブランチ・実験 PR を全削除）。
- Ruleset 設定: `required_approving_review_count: 0`, `require_code_owner_review: true`, `dismiss_stale_reviews_on_push: true`, `allowed_merge_methods: ["squash"]`, `bypass_actors: []`, 必須ステータスチェック `policy`（GitHub Actions `integration_id: 15368`）。
- `.github/CODEOWNERS`（`exp/codeowners-base`、末尾 `*` なし）:
  - `/.github/CODEOWNERS @applejxd`
  - `/CODEOWNERS @applejxd`
  - `/docs/CODEOWNERS @applejxd`
  - `/docs/exp-codeowners/protected/ @applejxd`
- `gh api repos/applejxd/dotfiles/codeowners/errors?ref=exp/codeowners-base`: エラー 0 件を確認。
- PR 作成主体: 専用 GitHub App `applejxd-dotfiles-ai`（`app[bot]`、bypass なし）。

### 実測結果

| ケース | PR | 変更内容 | 観測結果 | 判定 |
| --- | --- | --- | --- | --- |
| Case A-1（通常編集・手動 Squash） | #38 | `docs/exp-codeowners/normal/file.txt` 編集 | `mergeable_state: clean`、レビュー要求 0 件。App からの `PUT /pulls/38/merge` が 0 Approve で成功（`41901e3f`） | 合格 |
| Case A-2（通常編集・Auto-Merge） | #41 | `docs/exp-codeowners/normal/file.txt` 編集 | 起票直後に Auto-Merge 予約成功 → `policy` 通過後 約 22 秒で 0 Approve のまま自動 Squash Merge ＆ 枝自動削除 | 合格 |
| Case B（保護パス編集） | #39 | `docs/exp-codeowners/protected/file.txt` 編集 | `policy` 通過後も `mergeable_state: blocked`（`@applejxd` へレビュー要求）。App からの直接マージは HTTP 405（`Waiting on code owner review from applejxd.`）で拒否。人間 `@applejxd` の PR Approve 後に Auto-Merge 自動発火・枝自動削除 | 合格 |
| Case C（保護パス純粋削除） | #40 | `docs/exp-codeowners/protected/file.txt` 削除のみ | `policy` 通過後も `mergeable_state: blocked`（`@applejxd` へレビュー要求）。App からの直接マージは HTTP 405（`Waiting on code owner review from applejxd.`）で拒否 | 合格 |

- **観測上の注意**: `required_approving_review_count: 0` の場合、GraphQL の `pullRequest.reviewDecision` は保護パス PR でも `null` を返した（一次資料の報告どおり）。外部スクリプトで `reviewDecision` をゲート判定に使ってはならない（実マージ判定の Ruleset 側は確実にブロックする）。
- **追記（2027-01-01）**: `tachy status` がこの値だけを読んでいたため、[PR #229](https://github.com/applejxd/dotfiles/pull/229) の承認待ちを `READY_TO_MERGE` と案内した。新しい HEAD への push 後の timeline には、取り下げ後のレビュー再依頼が無い。現在は `mergeStateStatus` と最新レビューも読む（[判定表](../../../home/dot_agents/skills/ai-pr-pipeline/references/cli-and-ops.md#機械判定用-json)）。同じ事象の外部報告: [atlantis#7321](https://github.com/runatlantis/atlantis/issues/7321)、[hive#12953](https://github.com/hivecommons/hive/issues/12953)。
- **未実測（GitHub 側）**: Approve 後の追加コミットによる `dismiss_stale_reviews_on_push` の実測は GitHub では省略し、一次公式ドキュメントと Gitea 実機側で確認した。

## 3. Gitea v28.4.0 実機実測（Docker 一時コンテナ）

### 実験条件（2026-11-28）

- イメージ: `docker.gitea.com/gitea:28.4.0`（`/api/v1/version` = `28.4.0`）、一時コンテナ `dotfiles-gitea-exp-v2840` を WSL Ubuntu の Docker で起動し終了後に削除。
- アカウント分離: 管理者人間 `owner` と、Write Collaborator 専用非管理者 `ai-bot` を分離作成。
- リポジトリ設定: Squash のみ許可（`allow_squash_merge: true`・他マージ方式 `false`）、`default_delete_branch_after_merge: true`。
- ルート `CODEOWNERS`（Go 正規表現）:
  - `(docs/|\.gitea/)?CODEOWNERS @owner`
  - `protected/.* @owner`
- Branch Protection（`develop`）: `enable_push: false`, `enable_status_check: true`（`status_check_contexts: ["ci-gate"]`）, `required_approvals: 0`, `block_on_codeowner_reviews: true`, `dismiss_stale_approvals: true`, `block_admin_merge_override: true`。
- サーバ側 hook: `hooks/pre-receive.d/block-workflows` を配置し、`GITEA_PUSHER_NAME == "ai-bot"` かつ `.gitea/workflows/` または `.github/workflows/` を変更する push を `exit 1` で拒否。

### 実測結果

| ケース | 検証内容 | 実測結果 | 判定 |
| --- | --- | --- | --- |
| Case 0（権限境界） | `ai-bot` の `.gitea/workflows/evil.yml` push / `develop` 直 push、`owner` の workflow push | `ai-bot` の workflow push は `pre-receive hook declined`（`DENIED: ai-bot`）で拒否、`develop` 直 push も拒否。`owner` の workflow push は通過 | 合格 |
| Case A（通常パス 0 承認） | PR #1 通常編集＋Auto-Merge 予約（HTTP 201） | `ci-gate` 通過前は `merged: false` → `ci-gate: success` 送信後に 0 Approve で自動 Squash Merge ＆ 枝自動削除 | 合格 |
| Case B（保護パス編集） | PR #2 保護編集＋Auto-Merge 予約（HTTP 201） | `ci-gate: success` 後も `merged: false`（Bot 直接マージは HTTP 405）→ `owner` の `APPROVED`（HTTP 200）直後に自動 Squash Merge ＆ 枝自動削除 | 合格 |
| Case C（保護パス純粋削除） | PR #3 保護削除のみ＋Auto-Merge 予約（HTTP 201） | `ci-gate: success` 後も `merged: false`（Bot 直接マージは HTTP 405） | 合格 |
| Case D（Approve 後追加 push） | PR #4 `owner` Approve → `ai-bot` 追加コミット push | `dismiss_stale_approvals` により既存承認が失効し、再 Auto-Merge 予約後も未マージ・Bot 直接マージは HTTP 405 | 合格 |

## 4. GitHub vs Gitea の `CODEOWNERS` 非互換点（設計時の必須制約）

| 観点 | GitHub（Rulesets） | Gitea `v28.4.0`（括弧内は `29-dev`） |
| --- | --- | --- |
| 探索優先順 | `.github/CODEOWNERS` → `CODEOWNERS` → `docs/CODEOWNERS` | `CODEOWNERS` → `docs/CODEOWNERS` → `.gitea/CODEOWNERS`（逆順） |
| パターン記法 | `.gitignore` 風（`!`・`[ ]`・`\#` 不可） | Go 正規表現（`29-dev` は先頭 `*` / `/*` のみ glob、ただし `*` が `/` を横断） |
| 複数一致の評価 | 後勝ち（last match wins） | 一致した全ルール AND（`29-dev` の `[Section]` 内のみ後勝ち） |
| PR 作成者＝唯一オーナー | 自己承認不可でデッドロック（Admin バイパスで手動マージ要） | 自動免除（人間アカウントで PR を立てると素通りするため Bot 分離必須） |
| 構文エラー・不存在ユーザー | fail-open（行スキップ／無オーナー化、3 MB 超も無視） | パーサ・不存在ユーザーは fail-open（I/O 失敗・サイズ超過・全体 2 秒タイムアウトは fail-closed） |
| workflow 改ざん物理拒否 | App に `workflows` 権限を付けない（Public でも有効） | サーバ側 `hooks/pre-receive.d/`（補助で Scoped Workflows） |
| プラン制限 | 個人 Public は Free で可、個人 Private は Pro 以上 | OSS 版（v28.0.0+）で無料 |

**設計上の帰結**: 単一の `CODEOWNERS` ファイルを GitHub と Gitea で共有してはならない（記法・評価順・優先パスが衝突し fail-open で無保護になる）。同一リポで両対応するなら `.github/CODEOWNERS` と `.gitea/CODEOWNERS` に分離し、両側で全候補パス自身を保護する。

## 5. AI 駆動 PR 大量作成・審査・自動マージの先行事例（2025〜2026）

| 事例・ツール | 出典・日付 | 主な実装・教訓 |
| --- | --- | --- |
| **Stripe Minions** | [Part 1](https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents) (2026-02-09) / [Part 2](https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents-part-2) (2026-02-19) | 週 1,300+ PR マージ（人間レビュー前提）。Blueprints で LLM 推論と決定論処理（lint・テスト・push・PR）を分離。CI 自動修正は最大 2 ラウンドで打ち切り |
| **Spotify Honk** | [Part 3](https://engineering.atspotify.com/2025/12/feedback-loops-background-coding-agents-part-3) (2025-12-09) | 1,500+ PR マージ。push は外側インフラへ分離。決定論 Verifier＋LLM-as-a-Judge でスコープ逸脱・テスト改ざんを約 25% で拒否 |
| **Shopify Dispatch** | [Shopify Engineering](https://shopify.engineering/building-an-agentic-harness-that-outlasts-the-model) (2026-07-29) | 資格情報・Git・ストレージは決定論コードが所有。別モデル Verifier＋実統合テスト（Test Oracle）なしの AI 指摘は偽陽性で信頼を壊す |
| **GitLab MR Risk Labeler** | [MR !172](https://gitlab.com/components/agents-and-flows/gitlab-merge-request/-/merge_requests/172) (2026-11-20) / [Handbook](https://handbook.gitlab.com/handbook/engineering/architecture/non-linear-productivity/mr-risk-labeler/) | Low / Medium / High の 3 層格付け、`mode: test`（shadow）→ `mode: live` で段階導入。ルール定義改変は High＋リプレイ評価必須 |
| **GitHub `gh-aw` / Stacked PRs** | [gh-aw](https://github.github.com/gh-aw/introduction/architecture/) / [Stacked PRs GA](https://github.blog/changelog/2026-10-06-stacked-pull-requests-generally-available/) (2026-10-06) | SafeOutputs（推論 read-only／書き込み別境界）。Native Stacked PRs（`gh stack` は worktree 対応・リベース時も未変更承認維持） |
| **実攻撃 `hackerbot-claw` / Comment and Control** | [StepSecurity](https://www.stepsecurity.io/blog/hackerbot-claw-github-actions-exploitation) (2026-03-01) / [Lyrie](https://lyrie.ai/research/research/2026-05-10-03-deepdive-comment-and-control-ai-agent-cicd-credential-theft) (2026-05-09) | `pull_request_target` 併用と **`CLAUDE.md` / 指示ファイル差し替え**によるプロンプトインジェクションで複数 OSS が侵害。公開・外部 PR があるリポでは指示ファイルも保護対象にすべき |
| **大量 PR の詰まり・品質劣化** | [O'Reilly Radar](https://www.oreilly.com/radar/agentic-code-review/) (2026-06-26) / [INNOMIZE 900 PR 実録](https://innomizetech.com/blog/merge-queue-for-ai-coding-agents) (2026-11-20) / [Trunk](https://trunk.io/blog/merge-fast-or-merge-cheap-fine-tuning-merge-queues-to-handle-an-increase-in-prs-f) (2025-06-13) | テストが薄いリポへの自動マージ・意図欠落 PR・Stacked PR × Squash 競合が典型的な失敗モード。1 日数十 PR 超になったら GitHub / Gitea v29 Merge Queue へ移行（`bors-ng` / `homu` は廃止済み） |

## 6. 主な一次出典（確認日: 2026-11-26〜28）

- GitHub Docs: [About code owners](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-code-owners) / [Available rules for rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) / [Automatically merging a pull request](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request) / [Securely using pull_request_target](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)
- GitHub 事例・検証: [Haven-AI#2705](https://github.com/d-hinders/Haven-AI/issues/2705) / [community#208718](https://github.com/orgs/community/discussions/208718) / [github/docs#45265](https://github.com/github/docs/issues/45265) / [Proofline CODEOWNERS errors](https://proofline.sh/learn/codeowners-errors-before-requiring-review/) / [Socket Actions Hardening](https://socket.dev/blog/hardening-github-actions-against-insider-threats)
- Gitea Docs / 一次ソース: [Protected branches](https://docs.gitea.com/usage/access-control/protected-branches/) / [Code Owners (v28.4.0)](https://docs.gitea.com/usage/repository/code-owners/) / [Code Owners (29-dev)](https://docs.gitea.com/next/usage/repository/code-owners/) / [Scoped Workflows](https://docs.gitea.com/usage/actions/scoped-workflows/) / [Gitea Runner](https://docs.gitea.com/runner/installation/binary/) / `go-gitea/gitea` [v28.0.0](https://github.com/go-gitea/gitea/releases/tag/v28.0.0) / [PR #34995](https://github.com/go-gitea/gitea/pull/34995) / [PR #40243](https://github.com/go-gitea/gitea/pull/40243) / [PR #40431](https://github.com/go-gitea/gitea/pull/40431)
