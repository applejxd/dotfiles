# PR パイプラインを 3 ティア設定の tachy v2 に統一し、v1 と分散スクリプトを全廃する

- **ステータス**: Accepted
- **日付**: 2026-12-22
- **決定者**: applejxd（2026-12-22 承認）
- **結論**: 全リポジトリの PR 着地・検問・オンボーディングを単一 CLI `tachy`（v2）へ統一し、守りの硬さを `fast` / `checked` / `strict` の 3 ティアで切り替える。後方互換は持たず、旧 `tachy`（v1）と分散スクリプトを一括総入れ替えで全廃し、`dotfiles` の `CODEOWNERS` は権限・隔離・CI の核へ絞る。

> **部分改定（2026-12-23）**: [ADR-0049](0049-dotfiles-github-flow-single-main.md) で `dotfiles` は `main` 1 本に移行し、昇格入口と旧 CI 互換スクリプトを廃止した。保護核は 38 パターンとなる。他リポジトリと `tachy v2` の 3 ティアの決定は有効。以下の本文は決定当時の記録。

本 ADR は [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md) の `tachy` 実装・保護パス範囲、[ADR-0046](0046-github-flow-t3-mcp-and-three-color-merge-gate.md) の段階縮退計画、[ADR-0047](0047-fast-pr-conformance-contract-and-single-skill-ssot.md) の改名保留（Q7）と 3 経路振り分けを改める。実装の進捗は [CHG-0069](../change/0069-tachy-v2.md) が持つ。

## コンテキスト

- 背景: リポジトリの性質（個人ツール・会社 Org・`dotfiles` 等の権限基盤）に応じてガードの強さを柔軟に変えたい。一方でコマンドやスクリプトが分散する状態は望ましくなく、初期オンボーディング時に 1 つのパイプラインへ守りの硬さを設定できる構成を理想とする。
- 問題 1（分散と肥大）: 2026-12-22 時点で PR 関連スクリプトが 4 系統・計 14,919 行に分散している。`gitea_flow.py` と `flow_*.py`（1,985 行）、`merge_gate.py`（1,936 行）、`tachy` 群の `ai_pr_cli.py`（7,805 行）・`surprise_gate.py`（1,101 行）・`gitea_sandbox.py`（1,370 行）、`dotfiles` 内の旧 `scripts/ai_pr.py`（722 行）である。
- 問題 2（振り分けの認知負荷）: スキル先頭と個人用 `AGENTS.md` で「個人 repo は `gitea_flow.py`」「会社は T3 MCP ＋ `merge_gate.py`」「`dotfiles` は `tachy`」の 3 分岐を維持している。
- 問題 3（`dotfiles` の過剰 Approve）: 現行 `.github/CODEOWNERS`（66 パターン）は `develop` 直近 150 コミットのうち 101 件（67.3%）で承認待ちを発生させている。上位には `scripts/verify*.py`（34 件）・`test/agents/pi_stock/permission_cases.json`（30 件）・`home/.chezmoiignore.tmpl`（27 件）が並び、通常機能やスキル同期の巻き添えが大きい。
- 制約: GitHub は PR 作成者本人の自己 Approve を許さないため、`CODEOWNERS` 必須レビューと 0 承認 Auto-Merge を両立する `strict` ティアには専用 App / Bot 名義の提出が要る。また [ADR-0031](0031-evaluate-existing-extensions-first.md) により、自作 CLI の統合には理由・維持費・撤去条件・明示承認が要る。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 現行 3 系統並存のまま v1 を部分縮小 | 短期の変更量が最小 | コマンド分散と 3 経路振り分けが解消しない | 却下 |
| 2. 新コマンド名（`ship` 等）で新設し段階移行 | 過去 ADR の `tachy` 用法と完全に切れる | 移行中に 2 コマンドが並存し、全 OS ラッパと権限ポリシーを二重管理する | 却下 |
| 3. 隣に `tachy v2` を新設し、後方互換なしで一括総入れ替え | 全 OS ラッパと権限枠を活かし、v1/v2 並存期間を 0 にできる | 旧 ADR に v1 用法が残るため、スキル・`AGENTS.md` の一括更新が要る | 採用 |

## 決定事項

選択肢 3 を採用し、以下の 5 点を定める。

### 1. 単一パイプラインと 3 ティアの守りの硬さ

全リポジトリで同じ入口 `tachy` を使い、ガードの強度は「提出主体（認証アダプタ）」と「検問（ゲートアダプタ）」の差し替えで表現する。`ai_pr_cli.py`（v1）は土台にせず、`gitea_flow.py`＋`flow_client.py` を核にした新パッケージ `home/dot_agents/skills/ai-pr-pipeline/scripts/tachy/` と `tachy_cli.py`（Python 3.11+ 標準ライブラリのみ）を隣で構築する。`merge_gate.py` は純粋判定コアと形式検証を壊さずモジュールとして再利用する。

| ティア | 想定する repo | 提出主体（認証） | ローカル検問 | サーバ保護・最終防壁 | 人間介入 |
| --- | --- | --- | --- | --- | --- |
| `fast`（個人既定） | 個人ツール・実験・通常アプリ（Gitea / GitHub） | 本人（`gh` / PAT） | 最小（保護枝拒否・全 run 緑待ち・HEAD 固定マージ） | 張れる forge で自動適用（直 push 禁止・必須 CI・0 承認・管理者上書き禁止）。張れない forge は client 待機 | 0 回 |
| `checked`（会社既定） | 公開個人 repo・中重要度アプリ・会社 / 組織 repo | 本人（`gh` / PAT。会社は T3 MCP 併用可） | `merge_gate.py` の 3 色検問を自動実行（🔴停止・🟡確認/停止・🟢自動着地） | client のみ。会社 Org はサーバ設定を触らず `auto_merge = false` | 🟢 0 回 / 🟡 1 回 |
| `strict`（最高強度） | `dotfiles`・インフラ・権限基盤 | 専用 App / Bot（`workflows` 権限なし・bypass 対象外） | 秘密走査・`CODEOWNERS` 保護パス検知 | サーバ側 Ruleset ＋ `CODEOWNERS`（通常は 0 承認 Auto-Merge、保護パスのみ人間 Approve） | 通常 0 回 / 保護パスのみ 1 回 |

### 2. 2 層設定とオンボーディング（`tachy init`）

ADR-0047 の「大半の個人 repo は設定ファイル 0」と「重要 repo の明示的な強度固定」を両立するため、設定解決を 2 層にする。優先順は「① repo 内 `.github/tachy.toml` ＞ ② ローカル `~/.config/tachy/repos.toml` ＞ ③ 機プロファイル既定（個人機 `fast`、会社機 `checked` かつ `auto_merge = false`）」とする。

- `tachy init [--tier fast|checked|strict] [--create] [--emit-only | --apply]` でオンボーディングを行う。
- `fast` のオンボーディング（最小 CI 生成・サーバ保護適用）は従来どおり確認 0 で完結し、設定ファイルを置かない。
- `strict` の repo では `.github/tachy.toml` を置き、そのファイル自身を `.github/CODEOWNERS` に含めてティア格下げを防ぐ。さらに `strict` のサーバ側初期適用（`tachy init --apply`）は人間 TTY 専用とし、`pi-permission-policy.json` で `deny` を維持する。

### 3. 7 動詞への集約と責務の分離

後方互換は持たず、正式サブコマンドを `init`・`pr`・`bundle`・`check`・`doctor`・`status`・`cleanup` の 7 動詞へ集約する。再肥大化を防ぐため、パイプライン外の責務は切り離す。

- `dotfiles` 固有の `develop` → `main` 昇格（旧 `tachy promote`）: `scripts/promote_main.py` と `mise run promote` へ分離する（`pi-permission-policy.json` の人間専用 `deny` も `mise *promote*` へ移す）。
- E2E 用ローカル Gitea 起動器（`gitea_sandbox.py`）: `test/` 配下へ移設する。
- 廃止対象: `ai_pr_cli.py`、`surprise_gate.py`、旧 `gitea_flow.py` / `flow_*.py`、`home/dot_config/ai-pr/` の旧 Gitea Bot テンプレート、`finish` / `submit` / `start` / `bootstrap` / `issues` / `ship-tree` / `list` / `check-auth`、および不要な `pi-permission-policy.json` の旧 `deny` 規則（`bootstrap`・`--surprise-*`・`--opt-in-sandbox`）。配備済みの廃止ファイルは `home/.chezmoiremove` へ登録する。`scripts/ai_pr.py` と `test/test_ai_pr.py` は、変更できない CI workflow の直接参照があるため人手更新まで残す。
- `executable_pib-handoff`（`ph`）と `scripts/check_protected_branch.py` は切替時に v2 動詞へ同期する。

### 4. `dotfiles` の `CODEOWNERS` を最小核へ縮小する

直近 150 コミットのシミュレーション結果（現行 66 パターンで 67.3%、初期試算の最小核 28 パターンで 47.3%、巻き添え 30 件削減。その後、新設パスおよび Phase 4 監査で復元した 5 パスを加えて最終 37 パターンとした）に基づき、`dotfiles` の `.github/CODEOWNERS` を権限境界・実行コード注入・CI 乗っ取りに直結する最小核へ絞る。大文字小文字すり抜け検知を行う `scripts/ci_policy.py` と `test/test_ci_policy.py` も同期更新する。

- 残す核（37 パターン）: CODEOWNERS 全候補（3）、CI・tachy 設定・gitleaks（5）、CI ポリシー・秘密検査・昇格（3）、権限・MCP・サンドボックス・Pi 拡張・ハンドオフ（13）、App 鍵・Git hooks・chezmoiscripts（3）、tachy の入口・本体・検問コア（5）、ホストで実行される設定とエージェント定義（5）。正本は [CODEOWNERS](../../.github/CODEOWNERS) と [CI ポリシー](../../scripts/ci_policy.py)。双方を例外なく一致させる。
- 監査で、ホストでコマンドを実行する `home/.chezmoi.toml.tmpl`、Pi の `packages` / `shellPath` を生成する 2 テンプレート、`home/dot_pi/agent/agents/`、人間の push 時に実行される `.pre-commit-config.yaml` の 5 パスを保護核に戻した。
- 外す対象: `test/**`、`scripts/verify*.py`、`home/.chezmoiignore.tmpl`、`scripts/chezmoi_safe_update.py`、`scripts/isolated_smoke.py`、`scripts/lint_templates.py`、`mise.toml` 等。テスト骨抜きは `ci_policy.py` の JUnit 下限検査（`min_passed` / `max_skipped`）と 3 色検問、端末破損は `isolated_smoke.py` と `main` 昇格の人間承認で補う。

### 5. ADR-0031 の記録（理由・維持費・撤去条件）

- 位置付け: [ADR-0031](0031-evaluate-existing-extensions-first.md) の探索順 4（`skill + CLI`）であり、既存の分散スクリプト 4 系統（計 14,919 行）を 1 系統へ統合・圧縮する。自作 Pi 拡張は増やさない。
- 維持費: 標準ライブラリのみの `tachy_cli.py`＋`tachy/` パッケージ（見積もり 2,600〜2,900 行、未実測）と既存 `merge_gate.py`（1,936 行）。旧 4 系統の撤去により総行数を約 1/3 へ削減する見込み。
- 撤去条件: T3 Code 本体または公式 forge CLI（`gh` / `gt`）が、認証主体切替・3 色検問・オンボーディング・forge 横断の単一着地を標準で満たしたとき。
- 承認: 2026-12-22 の利用者の明示承認をもって本 ADR を Accepted とする。

## 決定の確認方法

- [ ] `tachy init` / `pr` / `bundle` / `check` / `doctor` / `status` / `cleanup` の単体テストおよび 2 層設定解決の試験が全 OS 共通で通る
- [x] `merge_gate.py` の既存全数形式検証（34,560＋1,024＋432 状態＋15 種変異 Canary）が Phase 4 の Linux 検証で `VERIFIED` を維持した。
- [ ] Gitea E2E（31 項目・実 Runner 21 項目）が移設後の `gitea_sandbox.py` と `tachy v2` で通る
- [x] `dotfiles` 自身で `tachy_cli.py doctor` / `pr` を実証し、`strict` の App 名義で [PR #178](https://github.com/applejxd/dotfiles/pull/178) が `develop`（`db78f430`）に着地した。
- [x] Phase 4 の作業ツリーで v1 入口・分散スクリプトを撤去し、pi-permission-system と cc-safety-net の実エンジン判定を検証した。
- [ ] 一括切替 PR が `verify:all` と 3 OS CI を通って着地する。
- [ ] `mise run safe-update` 反映後、展開先に旧ファイルが残らず、`tachy doctor`・`tachy pr`・`mise run promote` が実機で動く

## 結果

Phase 4 の実装時点: `tachy_cli.py` 15 行＋`tachy/` 6,000 行＋`merge_gate.py` 1,936 行＝7,951 行（`wc -l`）。圧縮目標 5,000 行未満には届いていない。

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 全リポジトリで単一 CLI `tachy` と 3 ティア設定に統一され、約 1 万行の旧負債とスキルの 3 分岐が消滅する |
| 良い結果 | `dotfiles` の巻き添え Approve が実測ベースで約 3 割減る見込み |
| 悪い結果 | 後方互換を持たないため、切替時に `executable_pib-handoff`・スキル・`AGENTS.md`・権限ポリシーを同時に更新する必要がある |
| 悪い結果 | `dotfiles` の `CODEOWNERS` から `verify.py`・`.chezmoiignore.tmpl`・`mise.toml` を外すため、テスト差し替え・ignore 追加・タスク変更を `develop` 時点で人手阻止しない。`ci_policy.py` の JUnit 下限検査と `main` 昇格の人間承認で補う前提で受容する |
| 中立 | 過去 ADR（0044・0046・0047）には旧 `tachy` や `gitea_flow.py` の記述が残るため、各 ADR 冒頭に部分改定案内を置き現行入口を `tachy v2` に寄せる |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 自作 CLI 統合の理由・維持費・撤去条件の根拠
- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): `dotfiles` の GitHub App＋`CODEOWNERS` 方式（入口と保護パス範囲を本 ADR で更新）
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): `main` 昇格と端末安全更新（`promote` の起動口を `mise run promote` へ分離）
- [ADR-0046](0046-github-flow-t3-mcp-and-three-color-merge-gate.md): 3 色検問 `merge_gate.py` の設計（v2 の `checked` ティアへ統合し、段階縮退を一括置換へ改定）
- [ADR-0047](0047-fast-pr-conformance-contract-and-single-skill-ssot.md): 高速 PR の着地契約と bundle（v2 の `fast` ティアの核とし、改名保留 Q7 を決着）
