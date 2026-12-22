# Gitea セットアップ手順（`ai-pr-pipeline`、Gitea v28.0.0+ / 推奨 v28.4.0+）

自前ホストの既存共用 Gitea（OSS 版 v28.0.0 以上、`block_on_codeowner_reviews` 対応）で、CODEOWNERS 0 承認ゲート＋Squash Auto-Merge＋`pre-receive` hook を導入する手順。

> **ローカル検証・並列第 2 リモート用 Gitea を Docker で新しく立ち上げる場合**:
> この文書の人間向け手順（`~/.config/ai-pr/profiles.json` 編集や `tachy init --apply` 依頼）を使わず、[`gitea-parallel-sandbox.md`](gitea-parallel-sandbox.md) と `test/helpers/gitea_sandbox.py` で無人実行すること。

## 1. 1 度きり共通設定（Gitea インスタンス単位で初回のみ）

1. **専用 Bot アカウント（`ai-bot`）を作成**:
   - 人間アカウントで PR を立てると「PR 作成者＝唯一 CODEOWNER」のルールが自動免除されるため、必ず専用アカウントを分ける。
   - Gitea v28.0.0+ ではネイティブ Bot アカウント（`--user-type Bot`）を管理者 CLI で作成し、Scoped PAT（`write:repository,write:issue,write:user`）を発行する:

     ```bash
     gitea admin user create \
       --user-type Bot \
       --username ai-bot \
       --email ai-bot@example.invalid \
       --fullname "AI Bot"

     gitea admin user generate-access-token \
       --username ai-bot \
       --token-name tachy \
       --scopes "write:repository,write:issue,write:user" \
       --raw
     ```

   - **注意（v28.4.0 実測）**:
     - Docker コンテナに対して `docker exec` する場合は `root` 実行が拒否されるため、必ず `-u git`（rootless イメージは `-u 1000`）と `--config /data/gitea/conf/app.ini` を付けること。
     - `--user-type Bot` を指定したときに `--password`・`--random-password`・`--must-change-password` を併用するとエラーになるため渡さないこと（逆に `--admin` 人間ユーザーを CLI 作成するときは `--must-change-password=false` を付けないと API が HTTP 403 で弾かれる）。
   - 管理者がいない・CLI を使えない環境では、Web 管理画面から非管理者ユーザー `ai-bot` を作成して同スコープの PAT を発行してもよい。
2. **`gitea-runner`（v5.x、旧 `act_runner`）を稼働**:
   - テスト対象 OS に応じて `gitea-runner` を登録（Linux は Docker 実行、Windows/macOS は信頼済み自前リポ専用として `:host` 実行）。
   - **注意（QNAP 等の古い Linux カーネル 5.10 系＋非 privileged コンテナ実測）**:
     - QNAP NAS 等の 5.10 系カーネル上で非 privileged な `gitea-runner` コンテナを動かすと、`mise.run` 等の外部インストーラが実行する `tar` 展開が `Cannot change mode: Bad address` で失敗する場合がある。
     - 回避策: CI ワークフロー内で `mise.run` のような外部 `tar` 展開インストーラに依存せず、コンテナに事前同梱されたツール・最小スタブ・`pip` フォールバック等を使うこと。
3. **プロファイル設定 `~/.config/ai-pr/profiles.json` に Gitea 接続を登録**（mode 600）:

   ```json
   {
     "gitea": {
       "base_url": "https://<gitea-host>",
       "bot_user": "ai-bot",
       "token": "<PAT または token_file を使う>",
       "token_file": "~/.config/ai-pr/gitea-bot.token"
     }
   }
   ```

   - `token` を直書きする代わりに `token_file`（mode 600）に置く方式を推奨。
   - サブパス配置の Gitea（例: `https://<gitea-host>/gitea`）は現在未対応（ホスト直下配置を前提）。
   - **既知の制約**: 人間が `develop` へ workflow 変更を push したあと、Bot が `develop` を `ai/*` 枝へマージして再 push すると、`oldrev..newrev` 差分に workflow が含まれ hook に拒否される場合がある（その場合は新しい `ai/*` 枝を切り直すか人間が push する）。
   - 複数 Gitea ホストがある場合は `"hosts": { "<gitea-host>": { ... } }` 形式でホスト別に定義できる。
4. **サーバ側 `pre-receive` hook テンプレートを準備**:
   - `assets/pre-receive-block-workflows.sh` を Gitea サーバ側へ用意する。
   - `app.ini` の `[security] DISABLE_GIT_HOOKS = true` のまま、サーバ管理者が直接 `<repo>.git/hooks/pre-receive.d/block-workflows`（`chmod +x`）へ配置する運用が安全。
   - 任意で Gitea v28+ の **Scoped Workflows** を使い、必須 CI ワークフロー自体を Bot に書込権限のない中央リポジトリへ隔離できる。

## 2. リポジトリ別設定（新規リポごと）

### 2.0 推奨最短ルート（0→1 新規 Gitea リポ: AI ローカル完結 → 人間 `tachy bootstrap` 1 行）

remote 未登録の新規 Gitea リポジトリ（`$GHQ_ROOT/<host>/<owner>/<repo>` 配置）では、以下の 2 段階で承認待ちを最小化できる:

1. **AI がローカル準備を `ask` 0 回で完結**:

   ```bash
   tachy init --emit-only --platform gitea --owner <user> --goalposts --emit-ci python-uv
   # 生成された CODEOWNERS と .gitea/workflows/ci.yml を確認・検証してローカル <base>（main 等）へコミット
   ```

   - `--emit-only` は `git remote` / `git config` / `profiles.json` を一切参照しない。
   - `--emit-ci python-uv` は外部 Action（`uses:`）非依存の `wsl-latest` 向け標準 `.gitea/workflows/ci.yml`（`name: CI Gate` / ジョブ `ci-gate` → `commit_status.context` は `CI Gate / ci-gate (pull_request)`）を出力する。`uv sync --frozen`・Gitea `CODEOWNERS` 正規表現構文検査・`ruff check .`・`pytest`（0 件収集 exit 5 を偽成功させない）を実行する。
   - **`systemd` ユニットを含むリポの扱い**: `systemd-analyze verify` は未配備 `ExecStart=` パス不在や環境差で偽陽性失敗するため標準 `ci.yml` には組み込まない。ユニット定義の静的整合テスト（書式・必須キー・相対パス整合等）はリポジトリ側の `pytest` スイートに含めて検証する。
2. **人間が端末（TTY）から 1 行だけ実行**:

   ```bash
   tachy bootstrap          # 確認プロンプトで 'y' を入力（実制御端末なら --yes も可）
   ```

   - `$GHQ_ROOT/<host>/<owner>/<repo>` と `profiles.json` の `hosts`（ポート付きキー対応）から `origin` URL を安全に推論・登録する（未登録ホスト・同一ホスト複数ポートの曖昧候補・既存 `origin` 不一致は fail-closed で中止）。
   - 人間 TTY 確認を通過した実行に厳格限定して、`GITEA_OWNER_TOKEN` 未指定時は `git credential fill` へ自動フォールバックする（Bot アカウント混入・非 TTY 経路は拒否）。
   - リモート HTTP 404 なら `private: true` で空リポを作成 → **Branch Protection 適用前に** `<base>` を非強制 push → Actions 有効化・Squash のみ設定・`ai-bot` Write Collaborator 追加・Branch Protection 適用まで冪等に一括完結する（途中失敗時の再実行も安全）。
   - 完了後、未配置であればサーバ側 `pre-receive` hook（2.2）を配置し、`tachy doctor` で全 PASS を確認する。

> **既存 remote あり・手動 3 段階導入と Private リポの HTTP 403/404（正常挙動）**:
> 既に remote が作成済みのリポジトリで `tachy init --apply` を使う場合、Private リポでは `ai-bot` を Write Collaborator に追加する前の `tachy check-auth` / `tachy doctor` が `HTTP 403` または `HTTP 404` を返すのが**正常**（Bot がまだリポを見えないため）。
> サーバ側 `pre-receive` hook（2.2）を配置したうえで、次の **3 段階**で導入すること:
>
> 1. **`CODEOWNERS` と `.gitea/workflows/ci.yml` を人間がコミット・push**（2.3）
> 2. **初回 CI が緑になることと実発行の `commit_status.context` 名を確認**（2.3）
> 3. **人間端末から `tachy init --check '<workflow名> / <job名> (pull_request)' --apply` を実行**（2.1 の Collaborator 追加・リポ設定と 2.4 の Branch Protection を一括適用。`GITEA_OWNER_TOKEN` 未指定時は人間 TTY 確認後に `git credential fill` へフォールバック）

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

### 2.3 ルート `CODEOWNERS` と `.gitea/workflows/` を配置・初回 CI 確認（保護適用より先！）

> **導入順序の注意（デッドロック回避）**: Branch Protection（`tachy init --apply`）を先に適用すると、対象ブランチへの直接 push が禁止されて `CODEOWNERS` や `.gitea/workflows/` を入れにくくなる。必ず先に人間が `CODEOWNERS` と `.gitea/workflows/` をコミット・push し、初回 CI（例: `ci-gate`）が緑になることと発行される `commit_status.context` 名を確認してから 2.4 の Branch Protection を適用すること。

- `assets/codeowners.gitea.example`（または `tachy init --owner <user>`）をベースに **ルート `CODEOWNERS`**（メインが GitHub で `.github/CODEOWNERS` と共存させる並列リモート構成では **`.gitea/CODEOWNERS`**）を作成する。
- **重要（GitHub との非互換点）**:
  - 探索順は `CODEOWNERS` → `docs/CODEOWNERS` → `.gitea/CODEOWNERS`（GitHub と逆）。Gitea 単独リポはルート `CODEOWNERS`、GitHub 併用リポはルートと `docs/` に置かず `.gitea/CODEOWNERS` を使い、いずれの場合も `(docs/|\.gitea/)?CODEOWNERS @owner` で全 3 候補を保護する。
  - v28.4.0 の文法は **Go 正規表現**（`.` は `\.` とエスケープ、`protected/.*` のように書く。末尾 `/` のみの `/docs/` はマッチしない）。
  - 一致した **全ルールそれぞれから 1 名以上の Approve（AND）** が必要。

### 2.4 Branch Protection を設定（人間が実行）

必須ステータスチェックを必ず指定する（**必須チェック未設定だと Auto-Merge が CI 完了前に即マージする**仕様のため必須）。

- **Gitea Actions（v28.4.0+ / `gitea-runner` v5.x）の必須ステータスチェック名形式**:
  - Actions が `commit_status.context` に発行する名前は **`<workflow名> / <job名> (<event名>)`** 形式になる（例: ワークフロー名 `CI Gate`・ジョブ名 `ci-gate`・PR トリガなら `CI Gate / ci-gate (pull_request)`）。
  - 単純な `ci-gate` を指定すると完全一致せず Auto-Merge が発動しないため、必ず実発行名（または Gitea のワイルドカードパターン例: `* / ci-gate (pull_request)`）を指定する。
  - `tachy init --check "CI Gate / ci-gate (pull_request)" --apply` を使う場合は、`GITEA_OWNER_TOKEN` を実行時だけ環境変数で渡す。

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
    "status_check_contexts": ["CI Gate / ci-gate (pull_request)"],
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
- **補足（`tachy doctor` での診断）**: Bot を非 Admin の Write Collaborator に絞っている場合、`GET /branch_protections` は HTTP 403 を返すため `tachy doctor` は権限分離正常としてスキップ扱い（警告表示・全体 `ok: true`）になる。保護ルール自体まで検証したいときは `GITEA_OWNER_TOKEN=... tachy doctor` を実行する。

## 3. 導入直後の疎通スモーク

1. Bot による `.gitea/workflows/**` push が `pre-receive hook declined` で拒否され、人間 push は通ること。
2. 通常パス PR が `ci-gate` 成功後に 0 Approve で自動 Squash Merge ＆ 枝自動削除されること。
3. 保護パス編集・削除 PR が `ci-gate` 成功後もブロック（Bot 直接マージ HTTP 405）され、人間 Approve 後に自動 Squash Merge されること。
4. Approve 後に Bot が追加 push すると `dismiss_stale_approvals` で再ブロックされること。
