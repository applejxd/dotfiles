# GitHub Merge Queue の制約調査と並列 PR 向け `strict: false`（Loose）方針の検討（2026-11）

観測日: 2026-11-30。並列 PR を Approve するだけで自動的に `develop` へ Squash Auto-Merge させる手段として、GitHub Merge Queue・個人リポジトリでの代替ワークフロー・`strict_required_status_checks_policy: false`（Loose モード）の仕様と実リポジトリの状態を一次資料・実測で調査し、採用方針を比較した記録。

> 本記録では根拠の種別を **【実測】**（実コマンド出力あり）・**【公式】**（GitHub Docs 一次資料）・**【推測】**（未実測の設計推論）で区別する。

## 1. 結論（要点）

- **個人アカウント所有リポジトリでは GitHub Merge Queue は利用不可**【公式＋実測】:
  - 【公式】GitHub Docs（[Managing a merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)）は、Merge Queue の利用可能範囲を「any public repository owned by an organization, or in private repositories owned by organizations using GitHub Enterprise Cloud」に限定している。
  - 【実測】`applejxd/dotfiles` は個人アカウント所有（`isInOrganization: false`, `owner.__typename: "User"`, `visibility: "PUBLIC"`, `mergeQueue(branch:"develop"): null`）。
- **Actions 時間制限の事実**【公式】: 公開（Public）リポジトリの標準 GitHub-hosted ランナーは、個人アカウント・無料 Organization いずれも無料・無制限（[Billing and usage](https://docs.github.com/en/actions/concepts/billing-and-usage)）。月 2,000 分枠が効くのは Private リポジトリのみ。
- **本リポジトリでの採用方針（Queue なし・Org 移管なし・`strict: false`）**:
  - 無料 Organization への移管方針は採らない（`chezmoi init applejxd` 短縮形、既存 GitHub App `installation_id` 再設定、全端末の `remote` 更新、移管前 1 週間以内に 100 クローン超または Actions 利用 100 回超の場合の旧リポ名 retired リスクを避ける）。
  - Ruleset `28273156` の `strict_required_status_checks_policy` を `false`（Loose モード）とする。
  - 残余リスクと安全網: Loose では複数 PR が論理的に干渉した場合にマージ後の `develop` 上の `push` CI（3 OS）で初めて赤になる可能性があるが、本番 `main` への反映前には `promote-main.yml`（3 OS 隔離スモーク＋承認）が挟まるため `main` へは波及しない。また【推測】Loose では他 PR マージに伴う `Update branch` の追加 push が不要になるため、保護パス PR で `dismiss_stale_reviews_on_push: true` により承認が失効する手戻りも構造上起きない（実機未実測）。
- **`tachy` CLI の対応**:
  - `tachy init` の既定を Loose（`--no-strict`: GitHub `strict_required_status_checks_policy: false` / Gitea `block_on_outdated_branch: false`）とし、厳格運用が必要なリポジトリは `--strict` で明示選択できるようにした。
  - 将来 Organization リポジトリ等で使う場合に備え、`tachy init --merge-queue`・`status`/`list` の `mergeQueueEntry` 表示・`finish` の `enqueuePullRequest` フォールバック・`doctor` の `merge_group` 検証も保持する。

## 2. 実リポジトリ実測と公式仕様の整理

### 2.1 `applejxd/dotfiles` の実測（2026-11-30）【実測】

リポジトリ種別・オーナー・公開状態:

```text
$ gh repo view applejxd/dotfiles --json owner,isInOrganization,visibility,isPrivate,mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed,deleteBranchOnMerge,defaultBranchRef
{"defaultBranchRef":{"name":"main"},"deleteBranchOnMerge":true,"isInOrganization":false,"isPrivate":false,"mergeCommitAllowed":true,"owner":{"id":"MDQ6VXNlcjk2Mzk1OTI=","login":"applejxd"},"rebaseMergeAllowed":true,"squashMergeAllowed":true,"visibility":"PUBLIC"}
```

GraphQL による `mergeQueue` と型スキーマ確認（`ai_pr_cli.py` の App 認証経由、読み取り専用）:

```text
query { repository(owner:"applejxd", name:"dotfiles") { isInOrganization owner { __typename login } autoMergeAllowed mergeQueue(branch:"develop") { id } } }
=> {"data":{"repository":{"isInOrganization":false,"owner":{"__typename":"User","login":"applejxd"},"autoMergeAllowed":true,"mergeQueue":null}}}

query { __type(name:"EnqueuePullRequestInput") { inputFields { name } } }
=> clientMutationId, pullRequestId, jump, expectedHeadOid

query { __type(name:"MergeQueueEntry") { fields { name } } }
=> baseCommit, enqueuedAt, enqueuer, estimatedTimeToMerge, headCommit, id, jump, mergeQueue, position, pullRequest, solo, state

query { __type(name:"MergeQueueEntryState") { enumValues { name } } }
=> QUEUED, AWAITING_CHECKS, MERGEABLE, UNMERGEABLE, LOCKED
```

現行 Ruleset `28273156` の取得結果（`GET /repos/applejxd/dotfiles/rulesets/28273156` 抜粋）:

```text
- id: 28273156 / name: protect-develop-ci-gate / target: refs/heads/develop / enforcement: active
- rules:
  - deletion
  - non_fast_forward
  - pull_request:
      required_approving_review_count=0, dismiss_stale_reviews_on_push=true,
      require_code_owner_review=true, require_last_push_approval=false,
      allowed_merge_methods=["squash"]
  - required_status_checks:
      strict_required_status_checks_policy=true, do_not_enforce_on_create=false,
      required_status_checks=[{"context":"ci-gate","integration_id":15368}]
```

### 2.2 GitHub Merge Queue 公式仕様の整理【公式】

- **利用可能条件**（[Managing a merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)）:
  - 「Pull request merge queues are available in any public repository owned by an organization, or in private repositories owned by organizations using GitHub Enterprise Cloud.」
  - ※ 個人アカウント所有リポジトリへの Ruleset API 投入テスト（HTTP 422 の実返却）は本番 Ruleset 変更を避けるため未実測だが、公式仕様により個人アカウント所有リポジトリは対象外。
- **Ruleset `merge_queue` パラメータスキーマ**（[REST API endpoints for rules](https://docs.github.com/en/rest/repos/rules)）:
  - `type: "merge_queue"`
  - `parameters`: `merge_method`（`MERGE` / `SQUASH` / `REBASE`）、`grouping_strategy`（`ALLGREEN` / `HEADGREEN`）、`check_response_timeout_minutes`（1..360）、`max_entries_to_build`（0..100）、`min_entries_to_merge`（0..100）、`max_entries_to_merge`（0..100）、`min_entries_to_merge_wait_minutes`。
- **`strict_required_status_checks_policy` との関係**（[Managing a merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue) / [Available rules for rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)）:
  - Merge Queue は最新 base＋先行キュー PR と合成した一時ブランチ（`gh-readonly-queue/<base>/...`）上で必須チェックを実行するため、PR 側の「Require branches to be up to date before merging（`strict: true`）」と同等の保護を PR 著者の手動更新なしで提供する。
  - Loose（`strict: false`）はマージ前に最新 base との同期を要求しないためビルド数が減る一方、他 PR との非互換な変更がマージ後のチェックで初めて検出される可能性がある。
- **`enablePullRequestAutoMerge` と `enqueuePullRequest`**（[Merging a pull request with a merge queue](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/merging-a-pull-request-with-a-merge-queue) / [Automatically merging a pull request](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request)）:
  - 必須条件未達成の PR は auto-merge 予約により条件達成時にキューへ自動投入される（リポジトリの `Allow auto-merge` が無効でも、Merge Queue 必須ブランチでは「Merge when ready」が動作する）。
  - 即座にキューへ投入する場合は GraphQL mutation `enqueuePullRequest`（`pullRequestId`, `expectedHeadOid`）を使う。
- **`merge_group` ワークフローイベント**（[Events that trigger workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)）:
  - `on: merge_group: types: [checks_requested]`。`GITHUB_REF` はグループごとに一意な一時 ref、`GITHUB_SHA` は merge group の SHA。

### 2.3 無料 Organization 移管の副作用と Actions 課金仕様【公式＋本リポジトリ確認】

- **Actions 無料枠**【公式】（[Billing and usage](https://docs.github.com/en/actions/concepts/billing-and-usage)）:
  - 「GitHub Actions usage is free for standard GitHub-hosted runners in public repositories, and for self-hosted runners.」
  - 月間無料枠（Free for organizations で 2,000 分/月）と有料プランでの Ruleset 制限が効くのは **Private リポジトリのみ**。
- **リポジトリ移管に伴う副作用**【公式】（[Transferring a repository](https://docs.github.com/en/repositories/creating-and-managing-repositories/transferring-a-repository)）＋【本リポジトリ確認】:
  1. **旧リポジトリ名の retired 条件**【公式】: 移管前 1 週間以内に 100 回超のクローンまたは 100 回超の GitHub Actions 利用がある場合（原文: *"had more than 100 clones or more than 100 uses of GitHub Actions in the week prior to the transfer"*）、GitHub は `OWNER/REPOSITORY-NAME` の組み合わせを永久に retire し、元のアカウントで同名リポジトリを再作成できなくなる。
  2. **リダイレクトの喪失リスク**【公式】: 旧 URL からのリダイレクトは、旧アカウント側で同名リポジトリまたはフォークを作成した瞬間に永久削除される。また GitHub Pages は移管時にリダイレクトされない。
  3. **`chezmoi init applejxd` 短縮形と固定参照**【本リポジトリ確認】: `scripts/ai_pr.py`・`README.md` バッジ・`test/test_bootstrap_scripts.py`・各端末の `git remote` へ `applejxd/dotfiles` が含まれている。
  4. **専用 GitHub App の再設定**【推測・未実測】: 個人アカウント側へインストール済みの `applejxd-dotfiles-ai` を Org 側へ再インストールし、`installation_id`（Bitwarden / `~/.config/dotfiles-ai/app.json`）を更新する必要が生じる。

## 3. 方式比較と選定理由

| 方式 | 変更コスト | 並列 PR の運用性 | 安全性・既知の制約 | 判定 |
| --- | --- | --- | --- | --- |
| **Queue なし＋`strict: false`（Loose）** | **最小**（Ruleset 1 項目のみ） | **最高**（Approve / CI 通過で即 Squash Auto-Merge、再 CI 待ちなし） | 論理競合時のみ `develop` 上の push CI が赤になるが、`main` は `promote-main.yml` で隔離保護。【推測】`Update branch` push が不要なため `dismiss_stale_reviews_on_push` で承認が剥がれない | **採用** |
| 個人アカウント＋自動シリアル `update-branch` ワークフロー | 中（Secrets 登録＋新規ワークフロー） | 中（1 本ずつ 3 OS CI を直列再実行） | 【公式】`GITHUB_TOKEN` は `pull_request` を approval-required に留めるため App 秘密鍵の Actions Secrets 登録が必要。【推測】`update-branch` で保護パスの Approve 失効や、`develop` に `.github/workflows/**` が入った直後の権限拒否の恐れあり（未実測） | 不採用（必要時のみ再検討） |
| 現状維持（`strict: true`＋手動 Update branch） | ゼロ | 低（並列 PR のたびに手動更新＋再 CI） | 常に最新 base と合成済みでマージ | 不採用 |
| 無料 Organization 移管＋GitHub Merge Queue | 最大（移管＋App 再設定＋全端末 remote 更新） | 高（投機的バッチで並列消化） | 個人 dotfiles に対して移行コストと副作用（`chezmoi init`・旧名 retired 条件）が過大 | **不採用（Org 移管方針なし）** |

## 4. 主な一次出典（確認日: 2026-11-30）

- GitHub Docs: [Managing a merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)
- GitHub Docs: [Merging a pull request with a merge queue](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/merging-a-pull-request-with-a-merge-queue)
- GitHub Docs: [Available rules for rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
- GitHub Docs: [REST API endpoints for rules](https://docs.github.com/en/rest/repos/rules)
- GitHub Docs: [Events that trigger workflows (`merge_group`)](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)
- GitHub Docs: [Triggering a workflow](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)
- GitHub Docs: [Transferring a repository](https://docs.github.com/en/repositories/creating-and-managing-repositories/transferring-a-repository)
- GitHub Docs: [Billing and usage (GitHub Actions)](https://docs.github.com/en/actions/concepts/billing-and-usage)
