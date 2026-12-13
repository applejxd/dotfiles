# GitHub セットアップ手順（`ai-pr-pipeline`）

GitHub（個人 Public は Free で可、個人 Private は GitHub Pro 以上が必要）で、CODEOWNERS 0 承認ゲート＋Squash Auto-Merge を導入する手順。

## 1. 1 度きり共通設定（アカウント単位で初回のみ）

1. **専用 GitHub App を作成**（1 つ作れば全リポジトリで使い回せる）:
   - Repository permissions: `Contents: Read and write`, `Pull requests: Read and write`, `Metadata: Read-only`
   - **絶対に付与しない権限**: `Workflows`（`.github/workflows/**` への push をサーバ側で物理拒否するため）、`Administration`
   - 秘密鍵 PEM をダウンロードし、ローカルの保護領域（例: `~/.config/ai-pr/github-app.pem`、mode 600）へ保存（Bitwarden 等でバックアップ）。
2. **プロファイル設定 `~/.config/ai-pr/profiles.json` を作成**（mode 600、リポジトリにはコミットしない）:

   ```json
   {
     "github": {
       "app_id": 123456,
       "installation_id": 98765432,
       "pem_path": "~/.config/ai-pr/github-app.pem"
     }
   }
   ```

   - 既に `~/.config/dotfiles-ai/app.json` がある機では `profiles.json` 未作成でも自動フォールバックで読める。
   - 認証疎通確認: `tachy check-auth`（または `tachy doctor`）

## 2. リポジトリ別設定（新規リポごと）

### 2.1 App インストールとリポジトリ基本設定

- `https://github.com/settings/installations` から専用 GitHub App のインストール対象に対象リポジトリ（`<owner>/<repo>`）を追加する。
- **Public リポで App 未インストールを見分けるコツ**:
  - Public リポは App 未インストールでも `GET /repos/<owner>/<repo>` が公開メタデータを HTTP 200 で返すため、認証疎通だけ見ると成功に誤認しやすい。
  - インストール済み（書込以上の権限あり）なら `allow_squash_merge` が `true` / `false` で返るが、未インストール時（または権限不足時）は `null` になる。`tachy check-auth` はこの状態を検知して `"app_installed_suspected": false` と `"warning"` を出力し、`tachy doctor` も `allow-squash-merge` 等の `detail` に App 未インストールの可能性と `https://github.com/settings/installations` を明示する。
- リポジトリの Settings → General（`https://github.com/<owner>/<repo>/settings`）で次の 3 項目を有効にする:
  - `Allow squash merging`: ON
  - `Allow auto-merge`: ON
  - `Automatically delete head branches`: ON

### 2.2 `.github/CODEOWNERS` を配置（最優先パス）

- `assets/codeowners.github.example` をベースに `.github/CODEOWNERS` を作成する。
- **重要**:
  - 探索順は `.github/CODEOWNERS` → `CODEOWNERS` → `docs/CODEOWNERS` のため、必ず最優先の `.github/CODEOWNERS` に置き、3 候補すべて自身を `@owner` 所有にする。
  - **末尾に `*` を書かない**（書くと全 PR が承認待ちになり通常パスの 0 承認自動マージが止まる）。
  - 公開リポや外部 PR があるリポでは `AGENTS.md` / `CLAUDE.md` も保護対象に入れる（プロンプト汚染対策）。

### 2.3 Ruleset を作成（人間が実行）

`BASE_BRANCH`（例: `develop` または `main`）と `REQUIRED_CHECK`（必須 CI ジョブ名）を埋めて実行する。個人オーナー自身が PR を出す場合は `bypass_actors` に Repository Admin（`actor_id: 5`, `bypass_mode: "pull_request"`）を足して手動マージできるようにする（**App には `bypass` も `exempt` も絶対に付けない**）。

```bash
gh api -X POST "repos/${OWNER}/${REPO}/rulesets" --input - <<'EOF'
{
  "name": "protect-ai-pr-gate",
  "target": "branch",
  "enforcement": "active",
  "conditions": {
    "ref_name": { "include": ["refs/heads/develop"], "exclude": [] }
  },
  "bypass_actors": [
    { "actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "pull_request" }
  ],
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    {
      "type": "pull_request",
      "parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": true,
        "require_last_push_approval": false,
        "required_review_thread_resolution": false,
        "allowed_merge_methods": ["squash"]
      }
    },
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": false,
        "do_not_enforce_on_create": false,
        "required_status_checks": [
          { "context": "ci-gate", "integration_id": 15368 }
        ]
      }
    }
  ]
}
EOF
```

- 既定は `strict_required_status_checks_policy: false`（Loose: 並列 PR を最新ベース追従のたびに手動 Update branch せず即 Squash Auto-Merge）。厳格運用したい場合は `true`（`tachy init --strict`）にする。

#### Fine-grained PAT（`Administration` 権限なし）で HTTP 403 になる場合のブラウザ手動設定

`gh` にログイン中のトークン（Fine-grained PAT 等）へ `Administration: Read and write` を付けていない場合、`tachy init --apply` や上記 `gh api` は `HTTP 403`（`Resource not accessible by personal access token` 等）で失敗する（`tachy init --apply` はエラー時に以下の URL とチェックリストを自動で案内する）。その場合はトークン権限を広げず、ブラウザで次の 2 画面を 1 回だけ設定する:

1. **General 3 項目**（`https://github.com/<owner>/<repo>/settings` → Pull Requests）:
   - `Allow squash merging`: ON
   - `Allow auto-merge`: ON
   - `Automatically delete head branches`: ON
2. **Ruleset 5 項目**（`https://github.com/<owner>/<repo>/settings/rules` → New branch ruleset）:
   - **Name**: `protect-<base_branch>-ai-pr`（例: `protect-develop-ai-pr`）
   - **Enforcement status**: `Active`
   - **Target branches**: `Include default branch`（`develop` 等が default でない場合は `Include by pattern` で `refs/heads/<base_branch>`）
   - **Bypass list**: `Repository admin` を **`Pull request only`** で追加（**App は追加しない**）
   - **Rules**: `Restrict deletions` / `Block force pushes` / `Require a pull request before merging`（`Required approvals: 0`・`Require review from Code Owners` ON・`Dismiss stale pull request approvals when new commits are pushed` ON・`Allowed merge methods: Squash` のみ）＋ `Require status checks to pass`（必須チェック `<required_check>` を追加）

### 2.4 CI に `CODEOWNERS` 構文エラー 0 件チェックを組み込む（fail-open 防御）

GitHub は構文エラー行をサイレントにスキップするため、必須 CI ワークフロー（人間が push）に以下を組み込む：

```yaml
      - name: Verify CODEOWNERS syntax (zero errors)
        env:
          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          HEAD_SHA: ${{ github.event.pull_request.head.sha || github.sha }}
        run: |
          set -eu
          errs=$(gh api "repos/${GITHUB_REPOSITORY}/codeowners/errors?ref=${HEAD_SHA}" --jq '.errors | length')
          echo "CODEOWNERS errors: ${errs}"
          if [ "${errs}" != "0" ]; then
            gh api "repos/${GITHUB_REPOSITORY}/codeowners/errors?ref=${HEAD_SHA}"
            exit 1
          fi
```

## 3. 導入直後の疎通スモーク（必須）

1. **通常パス編集 PR**: `tachy finish` で作成 → CI 通過後に 0 Approve で自動 Squash Merge ＆ 枝自動削除されること。
2. **保護パス編集 PR**: CI 通過後も `blocked`（`Waiting on code owner review`）で止まり、人間が PR を Approve した直後に自動 Squash Merge されること。
3. **保護パス削除 PR**: 削除のみでも `blocked` で止まること。
4. **workflow 改ざん拒否**: `.github/workflows/**` 変更の `tachy finish` が入口・サーバの双方で拒否されること。
