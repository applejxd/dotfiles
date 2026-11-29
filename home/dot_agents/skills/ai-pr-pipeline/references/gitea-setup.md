# Gitea セットアップ手順（`ai-pr-pipeline`、Gitea v28.0.0+ / 推奨 v28.4.0+）

自前ホストの Gitea（OSS 版 v28.0.0 以上、`block_on_codeowner_reviews` 対応）で、CODEOWNERS 0 承認ゲート＋Squash Auto-Merge＋`pre-receive` hook を導入する手順。

## 1. 1 度きり共通設定（Gitea インスタンス単位で初回のみ）

1. **専用 Bot アカウント（`ai-bot`）を作成**:
   - 人間アカウントで PR を立てると「PR 作成者＝唯一 CODEOWNER」のルールが自動免除されるため、必ず専用アカウントを分ける。
   - 管理者コマンドまたは Web 管理画面で非管理者ユーザー `ai-bot` を作成し、Scoped PAT（`write:repository`, `write:issue`, `write:user`）を発行する。
2. **`gitea-runner`（v5.x、旧 `act_runner`）を稼働**:
   - テスト対象 OS に応じて `gitea-runner` を登録（Linux は Docker 実行、Windows/macOS は信頼済み自前リポ専用として `:host` 実行）。
3. **プロファイル設定 `~/.config/ai-pr/profiles.json` に Gitea 接続を登録**（mode 600）:

   ```json
   {
     "gitea": {
       "base_url": "https://gitea.example.internal",
       "bot_user": "ai-bot",
       "token": "<PAT または token_file を使う>",
       "token_file": "~/.config/ai-pr/gitea-bot.token"
     }
   }
   ```

   - `token` を直書きする代わりに `token_file`（mode 600）に置く方式を推奨。
   - サブパス配置の Gitea（例: `https://host/gitea`）は現在未対応（ホスト直下配置を前提）。
   - **既知の制約**: 人間が `develop` へ workflow 変更を push したあと、Bot が `develop` を `ai/*` 枝へマージして再 push すると、`oldrev..newrev` 差分に workflow が含まれ hook に拒否される場合がある（その場合は新しい `ai/*` 枝を切り直すか人間が push する）。
   - 複数 Gitea ホストがある場合は `"hosts": { "gitea.example.internal": { ... } }` 形式でホスト別に定義できる。
4. **サーバ側 `pre-receive` hook テンプレートを準備**:
   - `assets/pre-receive-block-workflows.sh` を Gitea サーバ側へ用意する。
   - `app.ini` の `[security] DISABLE_GIT_HOOKS = true` のまま、サーバ管理者が直接 `<repo>.git/hooks/pre-receive.d/block-workflows`（`chmod +x`）へ配置する運用が安全。
   - 任意で Gitea v28+ の **Scoped Workflows** を使い、必須 CI ワークフロー自体を Bot に書込権限のない中央リポジトリへ隔離できる。

## 2. リポジトリ別設定（新規リポごと）

### 2.1 Collaborator 追加・リポジトリ設定

- `ai-bot` を対象リポジトリの **Write Collaborator** に追加する（Admin にしない）。
- リポジトリ設定で Squash マージのみ許可＋自動ブランチ削除を有効にする（v28.4.0 ではマージ方式の強制はリポジトリ単位。ブランチ単位強制は v29 Merge Queue で対応予定）：

  ```bash
  curl -fsS -X PATCH "${GITEA_URL}/api/v1/repos/${OWNER}/${REPO}" \
    -H "Authorization: token ${OWNER_TOKEN}" \
    -H "Content-Type: application/json" \
    -d '{
      "allow_merge_commits": false,
      "allow_rebase": false,
      "allow_rebase_explicit": false,
      "allow_fast_forward_only_merge": false,
      "allow_squash_merge": true,
      "default_merge_style": "squash",
      "default_delete_branch_after_merge": true
    }'
  ```

### 2.2 サーバ側 `pre-receive` hook を配置

対象リポジトリの bare ディレクトリへ `assets/pre-receive-block-workflows.sh` を配置する（`BOT_USER` が `ai-bot` 以外ならスクリプト先頭を合わせる）：

```bash
cp pre-receive-block-workflows.sh "/data/git/repositories/${OWNER}/${REPO}.git/hooks/pre-receive.d/block-workflows"
chmod 755 "/data/git/repositories/${OWNER}/${REPO}.git/hooks/pre-receive.d/block-workflows"
```

### 2.3 ルート `CODEOWNERS` を配置（最優先パス・Go 正規表現）

- `assets/codeowners.gitea.example` をベースに **ルート `CODEOWNERS`** を作成する。
- **重要（GitHub との非互換点）**:
  - 探索順は `CODEOWNERS` → `docs/CODEOWNERS` → `.gitea/CODEOWNERS`（GitHub と逆）。必ずルートに置くか、`(docs/|\.gitea/)?CODEOWNERS @owner` で全 3 候補を保護する。
  - v28.4.0 の文法は **Go 正規表現**（`.` は `\.` とエスケープ、`protected/.*` のように書く。末尾 `/` のみの `/docs/` はマッチしない）。
  - 一致した **全ルールそれぞれから 1 名以上の Approve（AND）** が必要。

### 2.4 Branch Protection を設定（人間が実行）

`ci-gate` 等の必須ステータスチェックを必ず指定する（**必須チェック未設定だと Auto-Merge が CI 完了前に即マージする**仕様のため必須）：

```bash
curl -fsS -X POST "${GITEA_URL}/api/v1/repos/${OWNER}/${REPO}/branch_protections" \
  -H "Authorization: token ${OWNER_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{
    "branch_name": "develop",
    "rule_name": "develop",
    "enable_push": false,
    "enable_push_whitelist": false,
    "enable_status_check": true,
    "status_check_contexts": ["ci-gate"],
    "required_approvals": 0,
    "block_on_codeowner_reviews": true,
    "dismiss_stale_approvals": true,
    "block_on_outdated_branch": false,
    "block_admin_merge_override": true
  }'
```

- 既定は `block_on_outdated_branch: false`（Loose: 並列 PR を手動更新なしで即マージ）。厳格運用したい場合は `true`（`tachy init --strict`）にする。
- **注意**: `block_on_official_review_requests` は Approve なしのコメントやリクエスト解除で抜けるため使わず、必ず `block_on_codeowner_reviews`（v28.0.0+）を使う。
- `Protected file patterns` は `ai/**` に貼ると v28.4.0 ではマージ後の自動ブランチ削除までブロックされるため、workflow 保護には `pre-receive` hook を使う。

## 3. 導入直後の疎通スモーク

1. Bot による `.gitea/workflows/**` push が `pre-receive hook declined` で拒否され、人間 push は通ること。
2. 通常パス PR が `ci-gate` 成功後に 0 Approve で自動 Squash Merge ＆ 枝自動削除されること。
3. 保護パス編集・削除 PR が `ci-gate` 成功後もブロック（Bot 直接マージ HTTP 405）され、人間 Approve 後に自動 Squash Merge されること。
4. Approve 後に Bot が追加 push すると `dismiss_stale_approvals` で再ブロックされること。
