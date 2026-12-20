# 決定論的 3 色信号機検問（`merge_gate.py`）仕様

GitHub Flow（単一 `main`）＋ T3 Code 標準 MCP 運用において、公開前（`pre-open`）および着地前（`pre-merge`）の出口 2 扉を fail-closed で検査する独立 Python CLI `home/dot_agents/skills/ai-pr-pipeline/scripts/merge_gate.py`（配備先 `~/.agents/skills/ai-pr-pipeline/scripts/merge_gate.py`）の正本仕様（設計根拠: [ADR-0046](../adr/0046-github-flow-t3-mcp-and-three-color-merge-gate.md)）。

## 設計原則と配置

- **依存ゼロ・全 OS 共通**: Python 3.11+ 標準ライブラリのみで構成し、自宅（Private / Public）と会社 PC（専用 Bot・`CODEOWNERS`・Branch Protection 変更不可）の双方で `chezmoi apply` のみで即稼働する。
- **無確認実行（`ask` 0 回）と `.tmp/` 閉域化**: `pi-permission-policy.json` の `commandEffects`（`-c`/`-m` 無しの `python3` / `py -3`）と `external_directory_read`（`~/.agents/skills/*`）により、ワークスペース内 `.tmp/` 相対パス引数のみで実行できる。無確認 `read` 扱いからの管理ファイル上書きを防ぐため、`--evidence` の読み書きと `--pr-json` の読取は `<repo>/.tmp/` 配下のみに物理限定し、既存の破損証跡ファイルも黙殺・上書きしない。書込系 T3 MCP（`pull_request_create` / `pull_request_merge`）は 2026-12-20 から グローバル `allow`（[ADR-0047](../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md) §2。それまでは `ask`）で、意図しない push は全 repo 共通の `pre-push` のガードが止める（[security.md](security.md#全リポジトリ共通の-git-hook)）。
- **不純層と純粋層の分離**: `git` / `gitleaks` / `.tmp/` ファイル I/O を担う Collector 層と、外部副作用ゼロの純粋判定層 6 関数（`parse_unified_diff`・`diff_analysis_to_yellow_reasons`・`scan_builtin_secrets`・`evaluate_review_evidence`・`normalize_pr_state`・`evaluate_gate`）を分離し、純粋判定層を `formal-verify` 全数探索・変異 Canary 監査に直結させる。

## サブコマンドと終了コード契約

| サブコマンド | 役割 | 正常・判定終了コード |
| --- | --- | --- |
| `stamp-verify` | クリーンな `HEAD^{tree}` の検証印を `.tmp/review/evidence.json` へ原子的記録（dirty / `.tmp/` 追跡時は拒否） | `0`（記録成功） / `20`（拒否・異常） |
| `record-review` | 独立 `reviewer` の監査結果（`approve` / `block`、`blocking_findings`、`reviewed_commit`、`reviewed_tree_hash`）を原子的記録 | `0`（記録成功） / `20`（拒否・異常） |
| `pre-open` | 扉 1（公開前検問）。`pull_request_create` 呼出直前に実行 | `0`（🟢 GREEN） / `10`（🟡 YELLOW） / `20`（🔴 RED） |
| `pre-merge` | 扉 2（着地前検問）。`pull_request_read` 結果を `--pr-json` で渡し、`pull_request_merge` 呼出直前に実行 | `0`（🟢 GREEN） / `10`（🟡 YELLOW） / `20`（🔴 RED） |

CLI 引数不正・リポジトリ外パス（`..` 脱出）・JSON 破損・未捕捉例外はすべて最外殻で捕捉し、標準出力に厳格 JSON を出した上で終了コード `20`（🔴 RED）で停止する。

## 3 色信号機判定表（優先順位 `🔴 RED > 🟡 YELLOW > 🟢 GREEN`）

全項目を短絡せず評価し、`red_reasons` が 1 件以上なら `red` (`20`)、`red_reasons` が空で `yellow_reasons` が 1 件以上なら `yellow` (`10`)、両方空のときのみ `green` (`0`) を返す。

| 色 | 理由コード | 発火条件（`[両]`=両扉、`[M]`=`pre-merge` 専用） |
| --- | --- | --- |
| 🔴 赤 | `INPUT_OR_TOOL_ERROR` | `[両]` 引数不正・Git リポ外・`base_ref` 解決不能・`git` 失敗・diff 整合異常・`.tmp/` 外パス指定・`--pr-json` パース失敗・`mergeable`/`mergeStateStatus`/`mergeable_state` 欠落または未計算・不正正規表現・未知列挙値 |
| 🔴 赤 | `PROTECTED_OR_DETACHED_BRANCH` | `[両]` detached `HEAD`、または `main` / `master` / `develop` / `base_ref` 同名ブランチでの直接実行 |
| 🔴 赤 | `WORKTREE_DIRTY` / `TEMP_ARTIFACT_TRACKED` / `EMPTY_DIFF` | `[両]` 未コミット変更・未追跡ファイル残存（`.tmp/` 除く）、`.tmp/` 追跡/ステージ混入、変更ファイル 0 件 |
| 🔴 赤 | `SECRET_DETECTED` / `SECRET_SCANNER_ERROR` | `[両]` `gitleaks` 検出・未導入・異常終了（`mise` 未 trust のみ `MISE_IGNORED_CONFIG_PATHS` で 1 回再試行、HEAD 側の `.gitleaks.toml` 変更時は base 側設定を固定適用）、または内蔵秘密/拠点パターン一致（追加行・コミット作者/メール/本文・変更パス・ブランチ名） |
| 🔴 赤 | `BASE_CONFLICT_OR_DRIFT` | `[両]` `merge_base != base_sha`、`[M]` PR の `mergeable` 競合・`mergeStateStatus in {"DIRTY", "BEHIND", "UNKNOWN"}`・`mergeable_state in {"dirty", "behind", "unknown"}`・PR `baseRefName`/`base.ref` 不一致 |
| 🔴 赤 | `TREE_HASH_MISMATCH` | `[両]` `evidence.json` の `verified_tree_hash` 未記録・不正、または現在の `HEAD^{tree}` と不一致 |
| 🔴 赤 | `HEAD_SHA_MISMATCH` | `[両]` `--expected-head-sha` 指定時の `HEAD` 不一致、`[M]` `expected_head_sha` 未指定または `local HEAD == expected == PR headSha` の不一致 |
| 🔴 赤 | `PR_NOT_OPEN_OR_DRAFT` / `CI_NOT_GREEN` | `[M]` PR が `OPEN` 以外または Draft、CI 集約状態が `success` 以外（複数ソース矛盾時は最悪側採用・チェック 0 件 `no_checks` も fail-closed で赤） |
| 🔴 赤 | `REVIEW_EVIDENCE_CORRUPT` / `REVIEW_REJECTED` / `REVIEW_EVIDENCE_STALE` | `[両]` 証跡 JSON 破損、`verdict != "approve"` または `blocking_findings > 0`（`[M]` の `CHANGES_REQUESTED` 含む）、`reviewed_commit != HEAD` または `reviewed_tree_hash != HEAD^{tree}` |
| 🟡 黄 | `PUBLIC_OR_UNKNOWN_VISIBILITY` | `[両]` `visibility` が `private` 以外（`public` / `internal` / `unknown`、複数ソースの最悪側採用） |
| 🟡 黄 | `GOALPOST_PATH_TOUCHED` | `[両]` 変更パス（リネーム元・先双方）がゴールポスト保護パスに一致 |
| 🟡 黄 | `TEST_SKIP_OR_XFAIL_INSERTED` / `SHELL_ERROR_MASK_INSERTED` | `[両]` 非コメント追加行にテストスキップ/絞り込み、または `\|\| true` / `\|\| :` / `set +e` / `continue-on-error: true` を挿入 |
| 🟡 黄 | `TEST_COUNT_DECREASED` / `TEST_ASSERTION_DECREASED` | `[両]` ファイル単位で `added_tests < removed_tests` または実アサーション純減（`assert True` / `assert 1 == 1` / `assert x == x` / `self.assertTrue(True)` / `expect(1).toEqual(1)` 等の恒真ダミーは加算除外） |
| 🟡 黄 | `BINARY_OR_SUBMODULE_DIFF` | `[両]` バイナリ変更（`numstat` の `-\t-`）または submodule (`160000`) 変更を含む |
| 🟡 黄 | `DAY_ZERO_INITIAL_SETUP` / `PEER_REVIEW_REQUIRED` | `[両]` `base_ref` 履歴 1 コミット以下または `--day-zero`、`--require-peer-review` または `mergegate.requirePeerReview=true` |
| 🟡 黄 | `REVIEW_EVIDENCE_MISSING` | `[両]` 独立 `reviewer` 証跡が未作成（`stale`/`rejected`/`corrupt` は赤） |

## ゴールポスト・Reward Hacking・秘密スキャン契約

1. **Diff 取得とハンク状態管理**: `git -c core.quotepath=false -c color.ui=never -c diff.noprefix=false -c diff.mnemonicPrefix=false diff --no-ext-diff --no-color --no-textconv --no-renames --src-prefix=a/ --dst-prefix=b/ --unified=0 <merge_base>..<head_sha>` と `--raw --no-abbrev --no-renames -z`・`--numstat --no-renames -z` を併用する。出力は `bytes` で受けて `\n` のみで行分割し、ハンク残行数（`old_rem` / `new_rem`）を追跡することで、ハンク内の `++ ...` 行や行中単独 `\r` による脱落・パス汚染を防止する。また `numstat` に非バイナリ追加行があるのにパーサ抽出が 0 行の場合は `DIFF_PARSE_INCONSISTENT`（🔴赤）とする。
2. **ゴールポスト保護パス（4 分類・実装一致）**:
   - CI・統治: `.github/{workflows,actions}/**`, `.github/dependabot.{yml,yaml}`, `.gitea/workflows/**`, `.circleci/**`, `.gitlab-ci.yml`, `.gitattributes`, `.githooks/**`, `.husky/**`, `Jenkinsfile`, 全 `CODEOWNERS` 候補（`.github/CODEOWNERS`, `CODEOWNERS`, `docs/CODEOWNERS`, `.gitea/CODEOWNERS`）, `AGENTS.md`, `CLAUDE.md`, `.pi/**`, `.claude/**`, `.mcp.json`, `.cc-safety-net/**`, `pib`, `pib/**`, `pib-*`, `.gitleaks.toml`, `.gitleaksignore`
   - テスト・Linter・タスク設定: `pytest.ini`, `**/conftest.py`, `tox.ini`, `noxfile.py`, `.coveragerc`, `{vitest,jest,playwright,cypress,eslint}.config.*`, `tsconfig*.json`, `biome.json` / `biome.jsonc`, `.eslintrc*`, `.prettierrc*`, `ruff.toml`, `.ruff.toml`, `.flake8`, `mypy.ini`, `.mypy.ini`, `.pre-commit-config.yaml`, `Makefile`, `justfile`, `Taskfile.yml`, `mise.toml`, `.mise.toml`, `scripts/verify*.py`, `scripts/ci_policy.py`
   - 依存・ロック（厳密名一致）: `pyproject.toml`, `uv.lock`, `poetry.lock`, `Pipfile`, `Pipfile.lock`, `requirements*.txt`, `setup.{py,cfg}`, `package.json`, `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, `bun.lockb`, `Cargo.{toml,lock}`, `go.{mod,sum}`, `Gemfile`, `Gemfile.lock`, `composer.{json,lock}`, `pom.xml`, `build.gradle` / `build.gradle.kts`, `*.csproj`, `.npmrc`, `.yarnrc*`
   - 配備・インフラ: `Dockerfile*`, `Containerfile*`, `{docker-compose,compose}*.{yml,yaml}`, `infra/**`, `terraform/**`, `*.tf`, `k8s/**`, `helm/**`, `migrations/**`, `alembic/**`, `prisma/migrations/**`
3. **単調強化のローカル設定**: `git config --local mergegate.visibility public`・`mergegate.requirePeerReview true`・`mergegate.forbiddenPattern <正規表現>` は CLI 引数から弱体化できない（AI からの `git config` 書込は `pi-permission-policy.json` で `deny`）。`forbiddenPattern` の登録件数は出力の `metrics.forbidden_patterns_configured` に明示される。
4. **内蔵秘密スキャン**: GitHub / GitLab / Slack / AWS / GCP / PEM 秘密鍵 / 認証付き URL ＋ `forbiddenPattern` を、追加行・コミット作者/コミッタ/本文・変更パス・ブランチ名の 4 対象へ適用し、出力 JSON には生文字列を一切出さず `ルールID:位置` のみ記録する。

## 出力 JSON スキーマと証跡契約

- **証跡ファイル（`.tmp/review/evidence.json`、`<repo>/.tmp/` 配下限定）**: `schema_version: 1`（厳密 `int`）、`verification.{verified_commit, verified_tree_hash, command, recorded_at}`、`review.{verdict, blocking_findings, reviewed_commit, reviewed_tree_hash, summary, recorded_at}` を原子的（一時ファイル＋`os.replace`）に保存する。既存ファイルが破損している場合は上書きせず拒否する。
- **検問出力 JSON**: `schema_version`, `door`, `verdict`, `badge`, `exit_code`, `head_sha`, `head_tree_hash`, `expected_head_sha`, `base_ref`, `base_sha`, `merge_base_sha`, `visibility`, `require_peer_review`, `is_day_zero`, `red_reasons`, `yellow_reasons`, `summary_ja`, `metrics` を UTF-8 で標準出力へ返す。

## 検証と保証範囲

- **形式検証（`test/test_fast_merge_gate_formal.py`）**:
  - `evaluate_gate`（空間 A1-core）: 全 34,560 状態の独立オラクル全数探索（I1 全域性・I2 単調性・I3 赤 fail-closed・I4 黄人間承認・I5 最小特権緑＋全 6 到達 Witness・I7 扉間単調強化）＋ 6 種変異 Canary 監査。
  - `evaluate_gate`（空間 A1-integrity）: `branch_ok` / `worktree_clean` / `temp_artifact_tracked` / `has_changes` / `tool_errors` / 未知列挙値の個別軸展開 全 1,024 状態＋ 5 種変異 Canary 監査。
  - `parse_unified_diff`（空間 A2 実パーサ直結）: 全 432 実 unified diff の独立オラクル検査（I6 恒真ダミー水増し相殺耐性・ハンク `++` 境界・`|| :` 検知）＋ 4 種変異 Canary 監査。
- **単体・実 Git E2E 試験（`test/test_fast_merge_gate.py`）**: Diff 正規表現・コメント除外・`++` 行/単独 `\r`・`color.ui=always`/`diff.noprefix=true`・`git mv`・内蔵秘密・`.tmp/` 閉域化・証跡状態・PR JSON 複数形式（`pre-merge` 個別赤ケース含む）・単調設定強化・最外殻 fail-closed を全 OS 共通（`pytest.skip` 0 件）で検証。
- **信頼境界・未保証の境界**:
  - **証跡・PR JSON の真正性（Phase 1 の信頼境界）**: `.tmp/review/evidence.json`（`stamp-verify` / `record-review`）と `--pr-json` はエージェントによる自己申告ファイルであり、テスト実実行・独立 `reviewer` 実行・リモート PR 状態の真正性を暗号学的には保証しない。Phase 1 では 🟡 の会話での利用者の確認（書込系 T3 MCP のグローバル `ask` による 1 タップ承認は 2026-12-20 に `allow` へ移した。ADR-0047 §2）と、サーバ側の保護・CI が最終的な信頼境界を担う。
  - **未カバー言語・外部 API 変更**: テスト定義・アサーションの行解析は Python / JS / TS / Go / Rust / Pester が対象（bats / JUnit / RSpec 等は対象外）。また T3 Code / GitHub API の応答仕様変更や人間の誤承認は静的形式検証の対象外であり、Phase 2 の実運用観測で継続検証する。
