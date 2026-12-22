# tachy の CLI と運用手順

GitHub と Gitea（v28.0.0 以上、推奨 v28.4.0+）のリポジトリへ、**「通常変更は必須 CI 通過で 0 Approve 自動 Squash Merge、保護対象（権限・ポリシー・指示ファイル等）だけ人間の通常 PR Approve を必須、CI ワークフロー定義は AI からの push をサーバ側で物理拒否」** のパイプラインを導入・運用するスキル。

各リポジトリへ独自スクリプトは複製しない。リポジトリ側に置くのは **テスト CI** と **（保護対象があるリポのみ）`CODEOWNERS` 1 ファイル** だけにし、PR 提出は同梱の汎用 CLI（`scripts/ai_pr_cli.py`）に集約する。

## 同梱ファイル（段階的に読む）

表と本文の `scripts/`・`assets/` はスキルのルートからのパス。

| パス | いつ読む・使うか |
| --- | --- |
| `scripts/merge_gate.py` | GitHub Flow（単一 `main`）＋ T3 Code MCP 向けの決定論的 3 色検問 CLI（`stamp-verify` / `record-review` / `pre-open` / `pre-merge`、標準ライブラリのみ・Python 3.11+） |
| [`references/t3-github-flow.md`](t3-github-flow.md) | **新規リポ・会社 PC（専用 Bot 不可）で T3 Code 標準 MCP ＋ `merge_gate.py` 2 扉運用を行うときに最初に読む** |
| `scripts/ai_pr_cli.py` | GitHub / Gitea 両対応の汎用 CLI（`tachy` の本体：`detect` / `doctor` / `issues` / `list` / `status` / `init` / `bootstrap` / `start` / `submit` (`finish`) / `ship-tree` / `cleanup` / `promote`）。標準ライブラリのみ（Python 3.11+、段階縮退予定） |
| `scripts/surprise_gate.py` | Reasoning-blind「驚きカード」独立判定器（元依頼文＋`git diff --no-ext-diff` のみをランダムノンス隔離で別モデル判定・fail-closed・`off`/`observe`/`enforce`） |
| `test/helpers/gitea_sandbox.py`（dotfiles リポジトリの作業ツリー内。スキルには配備しない） | ローカル Docker 上で専用 Gitea を無人起動（`up`）・既存リポへ並列 remote 接続（`attach`）・全境界 E2E スモーク（`smoke`）・片付け（`down`）するハーネス CLI |
| [`references/issue-driven-workflow.md`](issue-driven-workflow.md) | **「`ai:ready` を消化して」「Issue `#N` を進めて」と言われたときに読む**（3 レーン HOTL 指針・重複着手防止・Refusal 原則・サマリ報告） |
| [`references/gitea-parallel-sandbox.md`](gitea-parallel-sandbox.md) | **ローカル/検証用 Docker Gitea を立ち上げてスモークまたは並列リモート運用するときに必ず最初に読む**（人間への操作要求ゼロで自律完走する手順） |
| [`references/github-setup.md`](github-setup.md) | 本番 GitHub 向けセットアップ（1 度きり App 準備・Ruleset JSON・`.github/CODEOWNERS`・`codeowners/errors` CI チェック・疎通確認） |
| [`references/gitea-setup.md`](gitea-setup.md) | 本番 Gitea v28.4.0+ 向けセットアップ（既存共用サーバへの Bot 作成・`pre-receive` hook・Branch Protection・Scoped Workflows） |
| `assets/pre-receive-block-workflows.sh` | Gitea サーバ側 `hooks/pre-receive.d/block-workflows` のテンプレート |
| `assets/ci.python-uv.gitea.yml` | Gitea `wsl-latest` ランナー向け標準 Python/`uv` CI ワークフロー正本（`--emit-ci python-uv` で `.gitea/workflows/ci.yml` へ出力） |
| `assets/codeowners.github.example` | GitHub 用 `.github/CODEOWNERS` テンプレート（最優先パス＋全候補パス保護） |
| `assets/codeowners.gitea.example` | Gitea 用ルート `CODEOWNERS` テンプレート（Go 正規表現＋全候補パス保護） |
| `assets/codeowners.goalposts.github.example` | GitHub 用「全リポ共通ゴールポスト 4 種」`CODEOWNERS` テンプレート（`tachy init --goalposts` 相当） |
| `assets/codeowners.goalposts.gitea.example` | Gitea 用「全リポ共通ゴールポスト 4 種」`CODEOWNERS` テンプレート（Go 正規表現） |

## 守るべき不変条件（6 ルール）

1. **AI アカウント分離**: 人間の認証を AI に渡さない。GitHub は専用 App（`contents: write` / `pull_requests: write` / `metadata: read` のみ）、Gitea は専用 Bot アカウント（Write Collaborator のみ）。
2. **専用ブランチ系列**: AI の更新は `ai/<slug>` からの PR のみ（`ai_pr_cli.py` がブランチ名・非強制 push・`gitleaks` を入口で強制）。
3. **保護ブランチへの直 push 禁止**: Ruleset / Branch Protection で直接 push・非 FF・削除をサーバ側で禁止し、必須ステータスチェックを登録する。
4. **workflow 定義の物理保護**: `.github/workflows/**` は App の `workflows` 権限なし、`.gitea/workflows/**` はサーバ側 `pre-receive` hook で AI の push 自体を拒否（変更は人間が push）。
5. **通常変更は無承認 Auto-Merge**: `required_approvals: 0` ＋ 必須 CI 通過で自動 Squash Merge ＋ マージ後ブランチ自動削除。
6. **保護パスだけ通常の PR Approve 必須**: ベースブランチの `CODEOWNERS` に保護パス＋**全 `CODEOWNERS` 候補パス自身**（必要に応じて `AGENTS.md` / `CLAUDE.md` も）を記載し、`Dismiss stale approvals` を有効にする。

> **重要（fail-open 防御）**: GitHub・Gitea とも `CODEOWNERS` の構文エラー行や不存在ユーザーは黙ってスキップ（fail-open）される。GitHub では必ず CI で `GET /repos/{owner}/{repo}/codeowners/errors` の 0 件を検査し、GitHub と Gitea で単一の `CODEOWNERS` ファイルを共有しないこと。

### 本番リモートとローカル専用 Gitea（並列リモート・スモーク）の境界

- **本番の既存リモート（GitHub / 共用 Gitea）**: 下のセットアップ手順に従い、`tachy init --apply` や workflow push は人間に委ねる。
- **エージェントがローカル Docker で立ち上げる専用 Gitea（E2E スモークや、メインの GitHub `origin` と並走させる検証用第 2 リモート `gitea`）**: 人間にユーザー作成・トークン設定・`tachy init --apply` を要求してはならない。必ず [`references/gitea-parallel-sandbox.md`](gitea-parallel-sandbox.md) と `test/helpers/gitea_sandbox.py`（`smoke` / `up` + `attach` / `down`）を使い、`.tmp/` 内の一時プロファイルで 100% 無人完走すること。
- **GitHub との `CODEOWNERS` 共存**: GitHub（`.github/CODEOWNERS`）と Gitea を同一リポで並列運用するときは、Gitea 用を `.gitea/CODEOWNERS` に分離し、ルート `CODEOWNERS` と `docs/CODEOWNERS` を置かない（`tachy init --remote gitea` は自動で `.gitea/CODEOWNERS` を選択する）。
- **Issue 駆動の 3 レーン原則（[`references/issue-driven-workflow.md`](issue-driven-workflow.md)。`tachy` の repo 向けの旧手順。標準は T3 の MCP が使えるときの [SKILL.md](../SKILL.md#issue-の消化t3-の-mcp-が使えるときだけ)）**:
  - **ラベルなし Issue は既定で不活性**（雑メモを書けるようコード変更・PR 作成は一切行わない）。発注スイッチは **`ai:ready` ラベル** またはセッションからの明示 `#N` 指定のみ。
  - 「`ai:ready` を消化して」と言われたら `tachy issues --json` で未着手キューを取り、**WIP 上限最大 3 件**で実行する。**仕様が曖昧・workflow 変更が必要・公開リポで作成者（`author`）がオーナー以外** の Issue は無理に実装せず `needs-human` に振り分け（Refusal 原則）、最後に **「完了 / 要確認 / 失敗」のサマリ 1 通だけ** を返す。

## 進め方（本番リモートへのセットアップ手順）

クロスプラットフォーム入口コマンド **`tachy`**（Linux / macOS / WSL / Windows Git Bash: `~/.local/bin/tachy`、Windows PowerShell / cmd: `~/.local/bin/tachy.cmd`）が全 OS で使える。

1. **対象リポジトリの判別と現状診断**:

   ```bash
   tachy detect
   tachy doctor
   ```

   `platform`（`github` / `gitea`）、`owner/repo`、既定ベースブランチ、認証・リポ設定・CODEOWNERS・保護ルールの有無を確認する。
2. **1 度きり共通設定の確認**:
   - GitHub なら [`references/github-setup.md`](github-setup.md)、Gitea なら [`references/gitea-setup.md`](gitea-setup.md) を読み、専用 App / Bot の認証設定（`~/.config/ai-pr/profiles.json`）を整える。
3. **リポジトリ別設定の適用（AI と人間の 0→1 境界分離）**:
   - **新規リポ向け remote 非依存生成（AI 可・`ask` 0 回）**: `tachy init --emit-only --platform gitea --owner <user> [--goalposts] --emit-ci python-uv`
     - `git remote` / `git config` / `profiles.json` に一切触れず `CODEOWNERS` と `.gitea/workflows/ci.yml` のみを生成（既存ファイルは `--force` 無しなら保護）。AI はこの出力とローカル `<base>` コミットまでを承認待ちゼロで完結できる。
   - **新規 Gitea 0→1 一括開通（人間端末 TTY 専用・AI は deny）**: `tachy bootstrap [--yes]`
     - `$GHQ_ROOT/<host>/<owner>/<repo>` ＋ `profiles.json` の `hosts` から `origin` URL を安全に推論・登録し、人間 TTY 確認（短縮 `y` または実制御端末付き `--yes`）を通過した場合のみ `GITEA_OWNER_TOKEN` 未指定時に `git credential fill` へフォールバック。空リポ作成（HTTP 404 時）→ **Branch Protection 適用前に** `<base>` 初回非強制 push → Actions/Squash 設定・Bot Collaborator 追加・Branch Protection 適用まで冪等に 1 コマンド完結する（`--dry-run` は資格情報・外部変更ゼロ）。
   - **既存 remote 向けの確認・生成・適用**:
     - `tachy init --dry-run`（確認のみ）
     - `tachy init [--owner <user>] [--protect <path>...]`（既存 remote 向けローカル生成・AI 可）
     - `tachy init --apply`（人間端末 TTY 専用・AI は deny。短縮 `y` 確認対応、Gitea は人間 TTY 通過後の `git credential fill` フォールバック対応）
   - Gitea サーバ側 `pre-receive` hook はインスタンス側で配置する（GitHub の CI ワークフロー＋`codeowners/errors` チェックは人間が push）。
   - **独立 `reviewer` 監査時のスキル仕様参照**: 読み取り専用サブエージェント（`reviewer` 等）は `external_directory: deny` により `~/.agents/skills/` を直接参照できない。権限設定を緩めず、監査に必要な仕様抜粋・差分は親が worktree 内の `.tmp/review/` へ書き出して渡す。
4. **疎通スモーク（導入直後に 1 回だけ必須）**:
   - 通常パス PR（0 Approve で Auto-Merge）、保護パス編集 PR（ブロック → 人間 Approve で Auto-Merge）、保護パス削除 PR（ブロック）、workflow push 拒否の 4 点を確かめる。
   - **注意**: GitHub の `required_approving_review_count: 0` では GraphQL の `reviewDecision` が `null` になるが、実マージ判定（Ruleset）は確実にブロックする。`reviewDecision` でゲート判定しないこと。

## 日常の PR 運用（全リポジトリ共通 `tachy`）

セットアップ済みの任意のリポジトリで以下を使う：

```bash
# 0. （Issue 起点の場合）発注済み ai:ready ラベルの未着手キューを確認
tachy issues --json    # ローカル枝・open PR・develop 統合済み PR は自動除外される

# 1. 専用 worktree と ai/<slug> ブランチを作成（--issue <N> で仕様を .tmp/keep/issue-<N>.md に保存）
tachy start <slug>
tachy start --issue <N>

# 2. 進行中の枝・worktree・open PR や現在枝の差分・承認待ち・CI 状態を確認（読み取り専用）
tachy list             # --all で通常ブランチの open PR も含める / --json で JSON 出力
tachy status           # --branch <name> 指定可 / --json で JSON 出力

# 3. 実装・テスト・独立レビュー・ローカルコミット後、提出前のドライラン確認
tachy finish --cwd .tmp/worktrees/<slug> --title "feat: ..." --summary "..." --dry-run

# 4. 秘密スキャン + （任意）驚きカード判定 + 非強制 push + PR 作成 + Squash Auto-Merge 予約（submit / finish 同義）
#    --issue 紐付け時は default_branch 宛てなら Closes #<N>、中間ブランチ宛てなら Refs #<N> を自動付与
tachy finish --cwd .tmp/worktrees/<slug> --title "feat: ..." --summary "..." --strict-issue

# 4b. 高速開発ゲート（リポジトリ単位の標準プロファイル + 5 点実機プローブ + 影運用集計）
#     - 標準プロファイル初期化（ゴールポスト 4 種 + tachy.sandboxProfile + tachy.surpriseMode 単調非弱体化）:
#       tachy init --profile <sterile|raw-data|daemon|scheduled> [--surprise observe|enforce] [--emit-templates]
#       ※ raw-data は tachy ship-tree / tachy finish --reconstruct-tree を無条件で fail-closed ロック（解除・弱体化はホスト端末で `git config --local --unset tachy.sandboxProfile` / `tachy.surpriseMode` を実行）
#       ※ ホスト Opt-In 台帳 (~/.config/pi-sandbox/opt-in-repos.txt) 登録は人間端末 TTY 専用: tachy init --profile <...> --opt-in-sandbox
#     - Opt-In 前の 5 点実機プローブ（定型秘密・pib 実機隔離・任意テスト dry-run・CODEOWNERS 4種・台帳整合）:
#       tachy doctor --sandbox [--test-cmd "<cmd>"] [--json]
#     - 影運用 observe -> enforce 昇格判定集計:
#       tachy status --metrics [--json]
#     - ホスト側 ref 監視 (systemd.path 等) からの無人公開（信頼境界: ホスト側から --surprise-mode とホスト原本 --intent-file を明示渡し）:
tachy ship-tree --cwd .tmp/worktrees/<slug> --if-changed --surprise-mode enforce --intent-file /abs/path/to/repo/.tmp/keep/issue-N.md

# 5. マージ後の安全な片付け（PR 終端状態と先端 SHA を照合し、ベースブランチを ff-only 同期）
tachy cleanup --verify

# 6. main 昇格（人間端末 TTY 専用・AI は deny）: 3 OS 隔離スモーク → 承認 → main 更新
tachy promote          # テストのみなら tachy promote --dry-run
```

- 既定プロファイルは `~/.config/ai-pr/profiles.json`（GitHub は既存の `~/.config/dotfiles-ai/app.json` にもフォールバック可能）。
- **Git remote の決定規則（`--remote` / 複数 remote 時の fail-closed）**:
  - 単一 remote のリポジトリでは指定不要（`origin` 以外の名前でも自動採用）。
  - 複数 remote（例: `origin` + `upstream`、`github` + `gitea`）があるリポジトリでは暗黙の `origin` 決め打ちを行わず、`--remote <name>`（サブコマンド前後どちらでも指定可）またはリポジトリ設定 `git config --local tachy.remote <name>` が無ければエラーで停止する。
  - `tachy start <slug> [--remote <name>]` は選択した remote を `branch.ai/<slug>.tachyRemote` に記録するため、その枝上での `tachy status` / `tachy finish` / `tachy cleanup --branch ai/<slug>` は同じ remote を自動引き継ぎし、`tachy cleanup` も別 remote に紐付く枝を誤って削除しない。
- **PR 作成後の監視（T3 Code 環境）**: `tachy finish` 後に `link_pull_request`、続けてトップレベルスレッドから `watch_pull_request(url: <PR URL>, until: "merged")` を呼んでターンを終える（各 wake 後も継続するため再呼び出し不要。子エージェントからは呼ばない）。非 T3 環境は PR URL を報告し、必要なら `tachy status` で確認する。
  - **CI 失敗の wake**: `ci_logs` で原因特定して自動修正（下の 2 ラウンド上限に従う）。
  - **保護パスで CI 通過・Approve 待ちの wake**: PR URL を報告し、watch を維持したまま待機する。
  - **Approve 後・競合発生の wake**: 自動再開し、コンフリクト解消や再チェック対応が必要なら自動追従して再 `tachy finish`、問題なければマージ完了まで見届ける。
  - **マージ完了の wake**: 必要なら `tachy cleanup --verify` で後始末して完了報告する。
- CI が落ちたときの自動修正は **最大 2 ラウンド** で止め、原因が絞れない・workflow 変更が必要・仕様判断が必要なら人間に返す。
- PR 本文には「変更の意図・検証コマンドと結果・未確認事項」を簡潔に含める。

## 根拠・実測記録

GitHub・Gitea v28.4.0 の実機実測および先行事例（Stripe / Spotify / Shopify / GitLab / GitHub `gh-aw`）の詳細は、配布元リポジトリの `docs/research/agents/codeowners-ai-pr-pipeline-2026-11.md` を参照。
