# CHG-0069: PR パイプラインを 3 ティア設定の tachy v2 へ統一し v1 を全廃する

- **状態**: In progress
- **更新日**: 2026-12-22
- **基準**: [ADR-0048](../adr/0048-tachy-v2-tiered-pipeline.md)（Accepted）、`develop` の `0c0ae27e`

## 要約

- 結論: 分散している 4 系統の PR スクリプト（計 14,919 行）を、3 ティア（`fast` / `checked` / `strict`）設定対応の単一 CLI `tachy`（v2）へ統一する。Phase 0（ADR-0048 と本案件の起票）は完了し、Phase 1（周辺分離）を進めている。
- いまの判断: 後方互換は持たず、`gitea_flow.py`＋`flow_client.py` を核に隣で v2 を構築し、Phase 4 で 1 回の一括切替 PR により v1 を全廃する。repo 内設定パスは `.github/tachy.toml`、`dotfiles` の `CODEOWNERS` は最小核（29 パターン前後）へ絞る。
- 次の一手: Phase 1 の実装（`promote` の `mise` 分離・`gitea_sandbox.py` の `test/` 移設）を `develop` へ着地させ、旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去は `.github/workflows/ci.yml` の人手更新と同期して行う。その後 Phase 2 へ進む。

## 目的と非目的

- 目的: リポジトリの性質に応じてオンボーディング時にガード強度（`fast` / `checked` / `strict`）を設定できる単一 PR パイプラインを配備し、旧 `tachy`（v1）と分散スクリプトを全廃する。
- 非目的: v1 コマンド（`finish` / `start` / `bootstrap` / `surprise_gate` / `ship-tree` / `issues`）の後方互換維持。`dotfiles` の `develop` / `main` 2 段昇格や `safe-update` 自体の廃止。

## 実施計画

| 段 | 解決したいこと | 内容 | 状態 |
| --- | --- | --- | --- |
| 0 | 統合設計と廃止範囲を固定する | ADR-0048 と本案件を起票し、ADR-0044/0046/0047 へ改定案内を足す | 完了 |
| 1 | パイプライン外の責務を先に分離する | `scripts/promote_main.py`＋`mise run promote` 分離、`gitea_sandbox.py` の `test/helpers/` 移設。旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去は `ci.yml` 更新（人手 push）と同期するため本段では見送り | 進行中 |
| 2 | v1 を壊さず v2 の `fast`＋`checked` コアを作る | `tachy_cli.py` と `tachy/` パッケージ新設、2 層設定（`.github/tachy.toml` / `~/.config/tachy/repos.toml` / 既定）、`merge_gate.py` 統合、`init` 実装 | 未着手 |
| 3 | `strict`（App 認証・`CODEOWNERS`）を実装し実機実証する | `GitHubAppAuth`・Auto-Merge 予約・保護パス判定・`init --tier strict`・`.github/tachy.toml` 追加。`tachy_cli.py pr` で `dotfiles` 実 PR 1 本を着地 | 未着手 |
| 4 | 入口を一括総入れ替えし v1 と分散資産を全廃する | `executable_tachy` / `tachy.cmd` / `executable_pib-handoff` / `check_protected_branch.py` 切替、v1・`gitea_flow`・`surprise_gate`・旧 Gitea Bot 設定撤去と `.chezmoiremove` 登録、権限ポリシー・`CODEOWNERS`（最小核）・`ci_policy.py`・スキル・`AGENTS.md` 一括更新 | 未着手 |

状態: 未着手 / 進行中 / 完了 / 保留 / 見送り / 消滅

## 現在地

- 2026-12-22 に現状の分散行数を実測した: `gitea_flow.py`＋`flow_*.py` 1,985 行、`merge_gate.py` 1,936 行、`ai_pr_cli.py` 7,805 行、`surprise_gate.py` 1,101 行、`gitea_sandbox.py` 1,370 行、`scripts/ai_pr.py` 722 行（計 14,919 行）。
- 2026-12-22 に `develop` 直近 150 コミットで `.github/CODEOWNERS`（66 パターン）のヒット率を実測した: 現行 101/150 件（67.3%）、最小核 28 パターンで 71/150 件（47.3%、30 件減）。
- `executable_pib-handoff`（`ph`）と `scripts/check_protected_branch.py` が旧 `tachy` 動詞を直接呼んでいることを確認済み（段 4 で同時切替する）。

## 未解決点

| 未解決点 | 再開条件 |
| --- | --- |
| 旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去: `.github/workflows/ci.yml`（L154・L217・L274）が `test/test_ai_pr.py` を直接参照し、`.github/workflows/**` は人手 push 必須のため Phase 1 では実施しない。撤去時は `.github/CODEOWNERS`（L55・L71）・`scripts/verify.py` の「CI ポリシーと ai-pr 入口」規則・`ci_policy.py` の参照も同時に整理する | 利用者が `ci.yml` から `test/test_ai_pr.py` 参照を外す人手 push と同じ PR 系列（段 4 の一括切替を想定）で撤去する |
| `.github/workflows/ci.yml` の Windows / macOS の明示テスト一覧に `test/test_promote_main.py` が無い（`ci.yml` は人手 push 必須のため段 1 では変更しない。`ubuntu` は `pytest test/` 全件で拾われる想定） | `ci.yml` の人手更新時に、`test/test_ai_pr.py` を外すのと同時に Windows / macOS の明示一覧へ `test/test_promote_main.py` を足す（非 Windows の skip なしで全 OS 共通に通る試験） |
| 段 2 以降の `tachy/` パッケージ実測行数と `verify.py` の選択実行ルール粒度 | 段 2 実装時に実測して決める |
| 会社 PC（Windows）での `tachy check` / `tachy pr`（`checked` ティア、`auto_merge = false`）実機確認 | 段 4 完了・`main` 昇格後に会社 PC で確認する |
| `CHG-0068` の未完項目（会社機確認・`retro-slam` 第 3 波記録等）の移管またはクローズ時期 | 段 4 完了時に残項目を整理して `CHG-0068` を `closed/` へ移す |

## 次の調査・実験

- 段 1 で洗い出した `scripts/ai_pr.py` と `test/test_ai_pr.py` への外部参照: `.github/workflows/ci.yml`（L154・L217・L274）、`.github/CODEOWNERS`（L55・L71）、`scripts/verify.py`（「CI ポリシーと ai-pr 入口」規則）。撤去時にこの 3 系統を同時に更新して漏れを防ぐ。

## 評価基準

- 必須: 段 3 完了時点で v1 を壊さずに `tachy_cli.py pr` で `dotfiles` の実 PR 1 本を App 名義で `develop` へ着地できること。
- 必須: 段 4 の一括切替後に `mise run verify:all`・実エンジン権限判定テスト・`merge_gate.py` の全数形式検証・Gitea E2E が全通すること。
- 望ましい: PR 関連スクリプト総行数を 14,919 行から 5,000 行未満へ圧縮し、スキル先頭の 3 経路振り分けを廃止すること。

## 仕様への変更案

| 変更対象 | 変更（1 句） | 適用結果 |
| --- | --- | --- |
| `home/dot_agents/skills/ai-pr-pipeline/SKILL.md` | 3 経路振り分けを廃止し `tachy`（3 ティア）へ統一 | 未適用 |
| `home/.chezmoitemplates/pi-permission-policy.json` | 旧 `tachy` 規則を掃除し `tachy *init*--apply*` と `mise *promote*` の `deny` に整理 | 未適用 |
| `.github/CODEOWNERS`・`scripts/ci_policy.py` | 保護パスを最小核（29 パターン前後。段 1 で `scripts/promote_main.py` を追加済み）へ絞り `.github/tachy.toml` と `tachy/` を追加 | 未適用 |
| `home/.chezmoiremove` | 撤去する旧スクリプトと旧 Gitea Bot 設定ファイルを登録 | 未適用 |

## 実装・検証

- 段 1（2026-12-22。独立監査 BLOCK を受けた修正を含む）: `scripts/promote_main.py`・`test/test_promote_main.py`・`mise.toml` の `promote` タスク・`pi-permission-policy.json` と判定表・`scripts/verify.py` の規則を追加。`gitea_sandbox.py` は `git mv` で `test/helpers/` へ移し、内部のスキルディレクトリ参照をリポジトリルート基準へ直した。`gh` は `github.com` ホスト固定（`GH_HOST` 誤爆防止）、差分概要は型を厳格検証し、`unicodedata` のカテゴリ C*・Zl・Zp と ANSI エスケープ列を無害化する。旧 `tachy promote` と同じく確認省略フラグ（`--no-confirm`）は設けず、実昇格・dry-run とも `applejxd/dotfiles` の手入力確認を毎回求める。`scripts/promote_main.py` は `CODEOWNERS`・`ci_policy.py`・`test_ci_policy.py` の保護パスへ追加した。権限ポリシーは `mise*promote*`（引用符・タブ・`.exe`・パス修飾含む）・行頭またはパス修飾付きの `python*` / `py` / `uv`・`bash -c` 経由・直接起動の実行形だけを `deny` し（行頭 `*` を置かずコミットメッセージ中の語に誤爆させない）、閲覧系（`mise tasks info` / `graph`）とテスト・`git add`・コミットメッセージは通す。この `deny` は誤操作抑止の層で、最終防壁は TTY＋リポジトリ名入力確認と Actions の Environment 承認である。検証は `pytest`・実エンジン権限判定・`lint_templates.py`・`lint_docs.py`・`pre-commit` で実施する。
- 段 0（2026-12-22）: `docs/adr/0048-tachy-v2-tiered-pipeline.md`・`docs/change/0069-tachy-v2.md`・索引・旧 ADR 改定案内を作成。検証は `lint_docs.py` と `mise run verify:all` で実施する。

## 重要な更新

| 日付 | 更新 | 理由 |
| --- | --- | --- |
| 2026-12-22 | 段 1 を実装: `scripts/promote_main.py`＋`mise run promote`（人間 TTY 専用・`mise *promote*` 等の `deny` 追加、既存 `tachy *promote*` は段 4 まで残す）と、`gitea_sandbox.py` の `test/helpers/` 移設（`.chezmoiremove` 登録・参照先更新）。旧 `scripts/ai_pr.py` の撤去は `ci.yml` が直接参照し人手 push が要るため同期して後続へ見送り | パイプライン外の責務を v2 構築前に分離しつつ、保護パス `.github/workflows/**` を AI が変更しない原則を守るため |
| 2026-12-22 | 案件を起票し ADR-0048 を作成 | 3 ティア単一パイプライン `tachy v2` と後方互換なしの v1 全廃計画を固定するため |
