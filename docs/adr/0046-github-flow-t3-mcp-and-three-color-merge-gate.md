# GitHub Flow（単一 main）＋ T3 Code 標準 MCP ＋ 決定論的 3 色検問へ移行し、tachy を段階縮退する

- **ステータス**: Accepted（2026-12-20 に [ADR-0047](0047-fast-pr-conformance-contract-and-single-skill-ssot.md) が Gitea 方針と `ask` 維持を改め、2026-12-22 に [ADR-0048](0048-tachy-v2-tiered-pipeline.md) が `tachy` 段階縮退を一括総入れ替えへ改めた）
- **日付**: 2026-12-18
- **決定者**: applejxd
- **結論**: 一般リポジトリおよび会社 PC（専用 Bot・保護規則変更不可）では、GitHub Flow（単一 `main`）＋ T3 Code 標準 MCP ＋ 独立 Python CLI `merge_gate.py`（出口 2 扉の決定論的 3 色信号機検問・標準ライブラリのみ）を標準とする。自作 Pi 拡張は増やさず現行権限ポリシーを維持し、約 1.1 万行に肥大した `tachy` 群は後方互換を保ったまま 4 段階で縮退・解体する。

> **部分改定（2026-12-22）**: `tachy` の 4 段階後方互換縮退を「後方互換なしの `tachy v2` 一括総入れ替え（3 色検問は `checked` ティアへ統合）」へ [ADR-0048](0048-tachy-v2-tiered-pipeline.md) で改めた。
> `merge_gate.py` の決定論的 3 色検問コアの仕様は有効。以下の本文は決定当時のまま残している。

## コンテキスト

- 背景: [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md) で導入した `tachy` 基盤は、`ai_pr_cli.py`（7,805 行）・`gitea_sandbox.py`（1,370 行）・`surprise_gate.py`（1,101 行）および参照文書群を合わせて約 10,881 行まで肥大化した。
- 問題:
  - 会社 Org リポジトリでは専用 GitHub App / Bot の追加や `CODEOWNERS`・Branch Protection の変更ができず、`tachy` 基盤をそのまま導入できない。
  - LLM ベースの驚きゲート（`surprise_gate.py`）は非決定論・レイテンシ増・モデルコスト増を伴い、テスト削除や `.skip` / `|| true` 挿入といった Reward Hacking の機械検知には決定論的な Diff 検問の方が堅牢である。
  - 一方、T3 Code 標準 MCP（`pull_request_create` / `pull_request_read` / `pull_request_list` / `pull_request_merge` / `watch_pull_request` / `ci_logs` / `ci_rerun`）は導入コストゼロで利用でき、`pi-permission-policy.json` でも読取・監視系 9 本が既にグローバル `allow`、書込系がグローバル `ask` として整備済みである。
- 制約:
  - [ADR-0031](0031-evaluate-existing-extensions-first.md) に従い、探索順 4（`skill + CLI`）で満たせる要件に自作 Pi 拡張を増やさない（例外枠 9 件を維持し、会社 Windows での拡張内 `git` 子プロセス負荷も避ける）。
  - 第 1 弾では既存 `tachy` および `dotfiles` の `develop` / `main` 2 段運用・ボット名義 PR 運用を破壊せず 100% 後方互換を維持する。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 作らない案（T3 MCP の `ask` ＋ Skill 文章のみ） | 追加コード 0 行 | `tree_hash`・`expectedHeadSha`・テスト削除・`.skip` 挿入が目視依存になり fail-closed にならない | 却下 |
| 2. 自作 Pi 拡張 `tool_call` フック（`local-packages/pi-merge-gate`） | MCP 呼出直前に強制介入できる | ADR-0031 例外増（10 件到達）・会社 Windows での拡張内 `git`/`gitleaks` 負荷・Pi 内部 API 追従費が高い | 却下（将来 Phase の `authorizerChain` 余地のみ残す） |
| 3. 独立 Python CLI `merge_gate.py`（標準ライブラリのみ）＋ 現行 `pi-permission-policy.json` ＋ Skill 規約 | `chezmoi apply` のみで全 OS・会社 PC 稼働、外部依存ゼロ、純粋関数コアの全数形式検証が可能、保護パス変更 0 件で着地可 | 証跡 JSON・`--pr-json` は Phase 1 では自己申告であり、書込 MCP のグローバル `ask`（人間 1 タップ確認）が最終担保となる | 採用 |

## 決定事項

選択肢 3 を採用し、以下の 4 点を定める。詳細仕様は [決定論的 3 色信号機検問（`merge_gate.py`）](../spec/merge-gate.md) を参照する。

### 1. 出口 2 扉（公開前・着地前）の決定論的 3 色信号機検問

- `home/dot_agents/skills/ai-pr-pipeline/scripts/merge_gate.py`（Python 3.11+ 標準ライブラリのみ）を配備し、公開前（`pre-open`）と着地前（`pre-merge`）の 2 扉で `🔴赤 (exit 20) > 🟡黄 (exit 10) > 🟢緑 (exit 0)` を単調・fail-closed に判定する。
- **🔴 赤（自動停止）**: 秘密/拠点パターン検知（`gitleaks` ＋ 内蔵二重防御、`HEAD` 側の `.gitleaks.toml` allowlist 改ざんは base 設定固定で無効化）・`gitleaks` 異常終了・`base` ズレ/競合/PR `baseRefName` 不一致・`mergeable` 未計算/欠落・未検証 `tree_hash`・`expectedHeadSha` 不一致・`pre-merge` での CI 非緑またはチェック 0 件・Draft/非 Open・独立 `reviewer` 証跡の `stale` / `rejected` / `corrupt`・保護ブランチ直実行・dirty worktree・`.tmp/` 追跡・`.tmp/` 外への証跡/PR JSON パス指定・ツール/入力異常。
- **🟡 黄（人間 1 タップ承認・同僚レビュー待ち）**: Public / Internal / 不明可視性・ゴールポスト変更（CI/統治・テスト/Linter 設定・依存ロック・配備/インフラ）・ファイル単位のテスト数減少または実アサーション減少（`assert True` / `assert 1 == 1` / `assert x == x` / `expect(1).toEqual(1)` 等の恒真ダミーは加算除外）・`.skip`/`.only`/`pytest.mark.skip`/`|| true`/`|| :`/`set +e` 挿入・バイナリ/submodule 変更・Day-0 初回導入・会社 Org の同僚レビュー必須（`requirePeerReview`）・独立 `reviewer` 証跡未作成（`missing`）。
- **🟢 緑（自動着地可）**: Private 帯かつ上記赤・黄条件がすべて非該当で、`verified_tree_hash == HEAD^{tree}` かつ独立 `reviewer` 証跡一致（`reviewed_commit == HEAD`）、`pre-merge` では加えて `expectedHeadSha` 一致と CI 全緑を満たす場合のみ。
- **信頼境界（Phase 1）**: `.tmp/review/evidence.json` および `--pr-json` は Phase 1 ではエージェントによる自己申告ファイルであり、独立 `reviewer` 実行や PR 状態の真正性を暗号学的には保証しない。最終的な安全境界は、書込系 T3 MCP（`pull_request_create` / `pull_request_merge`）のグローバル `ask` による人間 1 タップ確認が担う。

### 2. 現行権限ポリシーの維持（第 1 弾は差分 0 行）

- グローバル `home/.chezmoitemplates/pi-permission-policy.json` では読取・監視系 T3 MCP 9 本が既に `allow`、書込系（`pull_request_create` / `pull_request_merge` 等）が `ask`、スキル配下 Python CLI の `python3` / `py -3` 実行が `commandEffects`＋`external_directory_read` で `allow` 済みのため、第 1 弾ではポリシーを変更しない。
- `dotfiles` プロジェクト直下の `.pi/extensions/pi-permission-system/config.json`（`t3-code:pull_request_create: deny`）も、`dotfiles` 自身の移行が完了するまで維持する。

### 3. `tachy` 4 段階縮退・解体ロードマップ

| フェーズ | 実施内容 | 次フェーズへの Go / No-Go 基準 |
| --- | --- | --- |
| Phase 1（本 ADR 時点） | `merge_gate.py`・形式検証（34,560＋1,024＋432 状態全数探索＋15 種変異 Canary）・仕様・Skill を着地。既存 `tachy` は無変更で後方互換維持 | 全数探索＋Canary `VERIFIED`、3 OS `ci-gate` 全通、隔離スモーク通過 |
| Phase 2（影運用・標準切替） | 新規リポと会社 PC で「単一 `main` ＋ T3 MCP ＋ `merge_gate.py`」を標準運用。既存 `tachy` リポでも任意影運用で比較 | 実運用 PR 20 件以上（会社 PC / Private 10 件以上）で 🔴赤見逃し 0 件、🟢緑事後重大回帰 0 件、🟡黄偽陽性率 15% 以下 |
| Phase 3（機能縮退） | 既存個人リポを単一 `main`＋T3 MCP へ移行。`surprise_gate.py`・`ship-tree`・過剰プロファイルを凍結/撤去し、`gitea_sandbox.py` 存廃と `dotfiles` 単一 `main` 化を確定 | 全個人リポで旧機能依存ゼロ、Gitea 方針と `dotfiles` ブランチ方針の確定 |
| Phase 4（完全解体） | `ai_pr_cli.py`・`executable_tachy`・`tachy.cmd`・`tachy` 専用 `deny` 規則を撤去し `.chezmoiremove` 登録 | 残存が `merge_gate.py` と端末安全更新 CLI のみとなり約 1 万行の保守負債を解消 |

### 4. `dotfiles` リポジトリ自身のブランチ方針

| 選択肢 | 概要 | 判断 |
| --- | --- | --- |
| 1. 段階収束案 | Phase 1〜2 は現行 `develop`/`main` 2 段＋ボット名義 PR（[ADR-0044](0044-github-app-auto-merge-and-3os-ci.md)・[ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md)）を維持し、Phase 3 で「単一 `main` ＋ PR CI 内隔離スモーク統合 ＋ 安定タグ参照」への移行可否を再評価する | 採用 |
| 2. 2 段恒久維持案 | 一般リポのみ単一 `main` とし、`dotfiles` は恒久的に `develop`/`main` を維持する | 次点（Phase 3 で再比較） |
| 3. 即時単一 `main`＋本人名義 MCP 切替 | 第 1 弾で即時切替する（Public リポの `CODEOWNERS` 自己 Approve 不可で詰む） | 却下 |

### 5. ADR-0031 準拠の記録（理由・維持費・撤去条件）

- **位置付け**: [ADR-0031](0031-evaluate-existing-extensions-first.md) の探索順 4（`skill + CLI`）および既存例外「運用 CLI 群（`tachy` 等）」の段階置換先であり、自作 Pi 拡張は追加しない。
- **維持費**: 単一 Python ファイル（`merge_gate.py`、標準ライブラリのみ、約 1,940 行）＋既存 `test/test_fast_merge_gate*.py` 内の単体・形式検証テスト。Phase 4 完了時には旧 `tachy` 群（約 10,881 行）を撤去し、保守対象を約 80% 純減させる。
- **撤去条件**: T3 Code 本体または GitHub 側が、専用 Bot / Ruleset 変更なしで同等の決定論的 3 色 Diff 検問・証跡照合・fail-closed 停止を標準提供したとき。
- **承認扱い**: 第 1 弾（Phase 1）は既存例外枠内のスキル CLI 追加として着地し、将来の Phase 3/4（`tachy` 縮退・解体や `dotfiles` 単一 `main` 化）および任意 `authorizerChain` 導入は別途利用者の明示承認を経て進める。

## 決定の確認方法

- [x] `home/.chezmoitemplates/pi-permission-policy.json` の現行 T3 MCP 権限（読取・監視系 `allow` / 書込系 `ask`）を実エンジン試験 `test/test_pi_permission_decisions.py` で確認した
- [x] `merge_gate.py` の純粋判定コアに対し、空間 A1-core（34,560 状態＋6 変異）・空間 A1-integrity（1,024 状態＋5 変異）・空間 A2 実 diff パーサ（432 実 diff＋4 変異）の独立オラクル全数探索と計 15 種変異 Canary 監査が `VERIFIED` になること（`test/test_fast_merge_gate_formal.py`）
- [x] Diff 解析（`++` 行・単独 `\r`・`color.ui=always`・恒真ダミー・`|| :`）・秘密二重防御・`.tmp/` 閉域化・証跡状態遷移・PR JSON 複数形式・単調設定強化・CLI fail-closed が単体および実 Git E2E 試験で全 OS 共通通過すること（`test/test_fast_merge_gate.py`）
- [ ] Phase 2 の実運用 PR 20 件以上で 🔴赤見逃し 0 件・🟡黄偽陽性率 15% 以下を計測する

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 会社 PC・自宅の双方で専用 Bot・Ruleset 変更なしに単一 `main`＋T3 MCP の決定論的 3 色検問を即導入でき、`tachy` 約 1.1 万行を安全に解体する道筋が立つ |
| 悪い結果 | Phase 1〜2 の間は一般リポ（単一 `main`＋`merge_gate.py`）と `dotfiles`（`develop`/`main`＋`tachy`）の 2 系統が並存する |
| 中立 | Phase 1 では書込 MCP のグローバル `ask` を維持するため完全無確認自動マージにはならず、将来の `authorizerChain` 導入可否は Phase 2 実測後に判断する |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 自作 Pi 拡張を増やさず探索順 4（`skill + CLI`）を採用する根拠
- [ADR-0043](0043-delegate-bounded-implementation-to-a-single-worker.md): 独立 `reviewer` 監査の証跡を検問条件へ組み込む前提
- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): 段階縮退対象となる既存 `tachy`＋GitHub App 基盤（Phase 1〜2 は後方互換維持）
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): `dotfiles` 自身の 3 OS 隔離スモーク昇格と端末安全更新の前提
