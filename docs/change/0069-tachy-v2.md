# CHG-0069: PR パイプラインを 3 ティア設定の tachy v2 へ統一し v1 を全廃する

- **状態**: In progress
- **更新日**: 2026-12-23
- **基準**: [ADR-0048](../adr/0048-tachy-v2-tiered-pipeline.md)（Accepted）、`develop` の `0c0ae27e`

## 要約

- 結論: 分散している 4 系統の PR スクリプト（計 14,919 行）を、3 ティア（`fast` / `checked` / `strict`）設定対応の単一 CLI `tachy`（v2）へ統一する。Phase 0（ADR-0048 と本案件の起票）と Phase 1（周辺分離）は完了し、Phase 2（`fast`＋`checked` コアの構築）を進めている。
- いまの判断: 後方互換は持たず、`gitea_flow.py`＋`flow_client.py` を核に隣で v2 を構築し、Phase 4 で 1 回の一括切替 PR により v1 を全廃する。repo 内設定パスは `.github/tachy.toml`、`dotfiles` の `CODEOWNERS` は最小核（29 パターン前後）へ絞る。
- 次の一手: Phase 2 の実装（`tachy_cli.py`＋`tachy/`、2 層設定、`merge_gate.py` 統合、`init`）を独立監査のうえ `develop` へ着地させ、その後 Phase 3（`strict`・App 認証）へ進む。旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去は `.github/workflows/ci.yml` の人手更新と同期して行う（段 4）。

## 目的と非目的

- 目的: リポジトリの性質に応じてオンボーディング時にガード強度（`fast` / `checked` / `strict`）を設定できる単一 PR パイプラインを配備し、旧 `tachy`（v1）と分散スクリプトを全廃する。
- 非目的: v1 コマンド（`finish` / `start` / `bootstrap` / `surprise_gate` / `ship-tree` / `issues`）の後方互換維持。`dotfiles` の `develop` / `main` 2 段昇格や `safe-update` 自体の廃止。

## 実施計画

| 段 | 解決したいこと | 内容 | 状態 |
| --- | --- | --- | --- |
| 0 | 統合設計と廃止範囲を固定する | ADR-0048 と本案件を起票し、ADR-0044/0046/0047 へ改定案内を足す | 完了 |
| 1 | パイプライン外の責務を先に分離する | `scripts/promote_main.py`＋`mise run promote` 分離、`gitea_sandbox.py` の `test/helpers/` 移設。旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去は `ci.yml` 更新（人手 push）と同期するため本段では見送り | 完了 |
| 2 | v1 を壊さず v2 の `fast`＋`checked` コアを作る | `tachy_cli.py` と `tachy/` パッケージ新設、2 層設定（`.github/tachy.toml` / `~/.config/tachy/repos.toml` / 既定）、`merge_gate.py` 統合、`init` 実装 | 進行中 |
| 3 | `strict`（App 認証・`CODEOWNERS`）を実装し実機実証する | `GitHubAppAuth`・Auto-Merge 予約・保護パス判定・`init --tier strict`・`.github/tachy.toml` 追加。`tachy_cli.py pr` で `dotfiles` 実 PR 1 本を着地 | 未着手 |
| 4 | 入口を一括総入れ替えし v1 と分散資産を全廃する | `executable_tachy` / `tachy.cmd` / `executable_pib-handoff` / `check_protected_branch.py` 切替、v1・`gitea_flow`・`surprise_gate`・旧 Gitea Bot 設定撤去と `.chezmoiremove` 登録、権限ポリシー・`CODEOWNERS`（最小核）・`ci_policy.py`・スキル・`AGENTS.md` 一括更新 | 未着手 |

状態: 未着手 / 進行中 / 完了 / 保留 / 見送り / 消滅

## 現在地

- 2026-12-22 に現状の分散行数を実測した: `gitea_flow.py`＋`flow_*.py` 1,985 行、`merge_gate.py` 1,936 行、`ai_pr_cli.py` 7,805 行、`surprise_gate.py` 1,101 行、`gitea_sandbox.py` 1,370 行、`scripts/ai_pr.py` 722 行（計 14,919 行）。
- 2026-12-22 に `develop` 直近 150 コミットで `.github/CODEOWNERS`（66 パターン）のヒット率を実測した: 現行 101/150 件（67.3%）、最小核 28 パターンで 71/150 件（47.3%、30 件減）。
- `executable_pib-handoff`（`ph`）と `scripts/check_protected_branch.py` が旧 `tachy` 動詞を直接呼んでいることを確認済み（段 4 で同時切替する）。
- 2026-12-23 に段 2 の成果物を実測した: `tachy_cli.py` 15 行＋`tachy/` 13 ファイル 3,979 行（計 3,994 行、標準ライブラリのみ）。ADR-0048 の見積もり 2,600〜2,900 行を約 38% 超過したのは、`flow_*.py` の整理移植に加え `init`（設定書き出し・Gitea repo 作成）と 3 色検問の統合を持つため。試験は `test/test_tachy_v2_config.py`（109 件）と `test/test_tachy_v2_cli.py`（239 件）の計 348 件で、`verify.py` の `ai-pr-pipeline` 規則に `test_tachy_v2*` を登録した。

## 未解決点

| 未解決点 | 再開条件 |
| --- | --- |
| 旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去: `.github/workflows/ci.yml`（L154・L217・L274）が `test/test_ai_pr.py` を直接参照し、`.github/workflows/**` は人手 push 必須のため Phase 1 では実施しない。撤去時は `.github/CODEOWNERS`（L55・L71）・`scripts/verify.py` の「CI ポリシーと ai-pr 入口」規則・`ci_policy.py` の参照も同時に整理する | 利用者が `ci.yml` から `test/test_ai_pr.py` 参照を外す人手 push と同じ PR 系列（段 4 の一括切替を想定）で撤去する |
| `.github/workflows/ci.yml` の Windows / macOS の明示テスト一覧に `test/test_promote_main.py` が無い（`ci.yml` は人手 push 必須のため段 1 では変更しない。`ubuntu` は `pytest test/` 全件で拾われる想定） | `ci.yml` の人手更新時に、`test/test_ai_pr.py` を外すのと同時に Windows / macOS の明示一覧へ `test/test_promote_main.py` を足す（非 Windows の skip なしで全 OS 共通に通る試験） |
| 段 2 の実測は完了（3,994 行・348 件）。`verify.py` の選択実行は既存の `ai-pr-pipeline` 規則へ `test_tachy_v2*` を足す粒度で十分とした。総行数の圧縮目標（5,000 行未満）は段 4 の v1 撤去後に再計測する | 段 4 完了時に `tachy/`＋`merge_gate.py` の総行数を実測する |
| `checked` ティアでの `bundle land`: 3 色検問はローカルの HEAD を対象にし、`bundle/<id>` はサーバ上の枝のため集約検問を実装していない（現状は fail-closed で拒否。子 PR は各自 pre-open / pre-merge を通過する） | 集約検問が要る運用が出たとき、bundle をローカルへ fetch して検問する案を検討する。それまでは `checked` ティアでの `bundle land` は未対応として、通常の `tachy pr` を使う |
| `fast` の server 予約方式（Gitea の `--mode server`・既定）の契約境界: 予約後は CLI が切れてもサーバが自動マージする（ADR-0047 の段 1 の設計）ため、待機中の base ポリシー変更は止められない。予約の直前に最新の base を fetch して設定の単調非弱体化を再確認し、その時点の設定をサーバへ委ねる | 待機中の変更まで止めたい運用では `--mode client` かサーバ側の保護変更を使う。client 方式へ一本化するかは段 4 の完了時に再検討する |
| `tachy init` の `strict` は `--emit-only` の雛形生成までで、`--apply`（TTY 必須）は Phase 3 の fail-closed。`GitHubAppAuth` と `codeowners` ゲートも差し替え口のみ | 段 3 で実装する |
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

- 段 2（2026-12-23）: `home/dot_agents/skills/ai-pr-pipeline/scripts/` に `tachy_cli.py`（`100755`・`tachy.cli.main()` を呼ぶ薄い入口）と `tachy/`（`common`・`config`・`forge`・`auth`・`gate`・`protect`・`workflow`・`bundle`・`tidy`・`onboard`・`context`・`pipeline`・`cli` の 13 モジュール）を新設した。`gitea_flow.py`・`flow_*.py`・`ai_pr_cli.py`・`merge_gate.py` ほか入口・権限ポリシー・`CODEOWNERS`・`workflows` は無改修で、`tachy/` は旧モジュールを import しない（段 4 でそのまま削除できる）。`merge_gate.py` だけは `gate.py` が同ディレクトリから無改修で import する。正式 7 動詞（`init`・`pr`・`bundle land`・`check`・`doctor`・`status`・`cleanup`）のみを実装し、全パーサで `allow_abbrev=False` とした。2 層設定は標準 `tomllib` で読み、未知キー・型違い・未知の enum 値・空文字列・不正なブランチ名・壊れた TOML をすべて `FlowError` で止める。`checked` は `pre-open`（🔴 20 停止・🟡 10 停止〔`--open-on-yellow` は PR 作成まで〕・🟢 通過）と `pre-merge`（🔴 20・🟡 10 は自動マージせず停止、🟢 は `auto_merge` が真ならマージ、偽なら省略して正常終了）を実装し、サーバ側の自動マージ予約は使わない（`pre-merge` を飛ばさないため）。移植時に、yamllint の truthy 規則で `"on":` と引用符つきで書かれた workflow の `on:` を v1 の最小解析が読めず「CI なし」と誤判定する不具合を見つけ、`tachy/workflow.py` で直した（v1 は無改修のまま）。
- 段 1（2026-12-22。独立監査 BLOCK を受けた修正を含む）: `scripts/promote_main.py`・`test/test_promote_main.py`・`mise.toml` の `promote` タスク・`pi-permission-policy.json` と判定表・`scripts/verify.py` の規則を追加。`gitea_sandbox.py` は `git mv` で `test/helpers/` へ移し、内部のスキルディレクトリ参照をリポジトリルート基準へ直した。`gh` は `github.com` ホスト固定（`GH_HOST` 誤爆防止）、差分概要は型を厳格検証し、`unicodedata` のカテゴリ C*・Zl・Zp と ANSI エスケープ列を無害化する。旧 `tachy promote` と同じく確認省略フラグ（`--no-confirm`）は設けず、実昇格・dry-run とも `applejxd/dotfiles` の手入力確認を毎回求める。`scripts/promote_main.py` は `CODEOWNERS`・`ci_policy.py`・`test_ci_policy.py` の保護パスへ追加した。権限ポリシーは `mise*promote*`（引用符・タブ・`.exe`・パス修飾含む）・行頭またはパス修飾付きの `python*` / `py` / `uv`・`bash -c` 経由・直接起動の実行形だけを `deny` し（行頭 `*` を置かずコミットメッセージ中の語に誤爆させない）、閲覧系（`mise tasks info` / `graph`）とテスト・`git add`・コミットメッセージは通す。この `deny` は誤操作抑止の層で、最終防壁は TTY＋リポジトリ名入力確認と Actions の Environment 承認である。検証は `pytest`・実エンジン権限判定・`lint_templates.py`・`lint_docs.py`・`pre-commit` で実施する。
- 段 0（2026-12-22）: `docs/adr/0048-tachy-v2-tiered-pipeline.md`・`docs/change/0069-tachy-v2.md`・索引・旧 ADR 改定案内を作成。検証は `lint_docs.py` と `mise run verify:all` で実施する。

## 重要な更新

| 日付 | 更新 | 理由 |
| --- | --- | --- |
| 2026-12-23 | 段 2 を実装: `tachy_cli.py`＋`tachy/`（`fast`＋`checked` コア、2 層設定、`merge_gate.py` 統合、`init`）と試験 348 件を追加し、段 1 を完了へ更新 | v1 を壊さずに v2 のコアを隣で構築し、段 3（`strict`）と段 4（一括切替）の土台にするため |
| 2026-12-23 | 段 2 の 5 回目の独立監査を受け修正: remote の照合に scheme（http / https）を追加、`apply_protection` に `preserve_stricter` を足して書き込み直前に取り直した保護にも弱体化チェック、bundle の先端不一致時は期待 SHA を条件にできない DELETE をやめて枝を残して停止、server 予約の直前にも base ポリシーを再評価し契約境界を明記 | 取得 URL のスキーム違い・読み取りと書き込みの間の厳格化・並行更新した先端の削除・server 予約の予約時点の確認を、段 2 で塞ぐため |
| 2026-12-23 | 段 2 の 4 回目の独立監査（BLOCK）を受け修正: git の取得 URL と `pushurl` の全件を操作先と照合（正規化ポート・パス接頭辞を含む）、自動マージ直前に base を fetch し直して設定の単調非弱体化を再評価、通常の Gitea `pr` の自動保護が既存の厳しい保護（承認数・追従必須など）を弱体化させないよう `GateUnavailable` で見送り、GitHub の `merge_pinned` からの無条件なリモート枝削除を廃止 | 待機中の base 設定の厳格化・pushurl の差し替え・保護の上書き・未マージ先端の削除を段 2 で塞ぐため |
| 2026-12-23 | 段 2 の 3 回目の独立監査（BLOCK）を受け修正: `merge_gate` へ渡す比較元を SHA ではなく完全修飾の追跡 ref（`refs/remotes/<remote>/<base>`、fetch で SHA 一致を確認）に直し（`merge_gate` は ref 名から base ブランチ名も導くため SHA だと `pre-merge` が必ず落ちる）、実 `merge_gate.py` で `pre-open`・`pre-merge` の両方が 🟢 になる試験を追加、git の取得元と API の操作先の同一性照合、`visibility` 文字列（internal）の優先、`ensure_branch` 競合時の先端確認、`base.repo.full_name` の必須化、`total_count` の型検証、`checked` の `bundle land` 案内の是正 | 実物の検問との接続バグと、取得元・操作先の食い違いを段 2 で塞ぐため |
| 2026-12-23 | 段 2 の 2 回目の独立監査（BLOCK: P1 7・P2 3）を受け修正: base の fetch 失敗は停止し最新 SHA の `.github/tachy.toml` だけを信頼、`init` は書き換え前の実効設定で保護適用を判定、新規 bundle の初回子 PR は検証済みの既定の枝 SHA を比較元にして検問後に作成、PR の宛先・作業ブランチ・repo を作成・待機・予約・マージ直前に照合、レビュー状態のホワイトリスト検証、JSON デコード後のトークン伏せ字化、run ID 一意性と `total_count` の厳格検証、gate なしの `require_peer_review` を拒否、repo 設定の親経路 symlink・種別検査、`init` の対象ブランチの一元解決、`pre-open` への可視性の受け渡し | 検問の比較元の古さ・宛先の改変・認証情報の漏えい・レビュー拒否の取りこぼしを、段 2 の時点で塞ぐため |
| 2026-12-23 | 段 2 の独立監査（BLOCK: P1 7・P2 3）を受け修正: strict/checked の不変条件と base 設定からの格下げ禁止、`init` の保護適用を実効設定で判定、`pre-open` に公開内容（SHA・宛先・題・本文）を渡し bundle の枝作成を検問後へ、`pre-merge` の PR 状態の fail-closed 化とレビュー状態の受け渡し、PAT の別オリジン redirect 拒否と本文の伏せ字化、symlink 追跡拒否と原子的書き込み、`token_path` の repo 内指定禁止、`runs_for` の全ページ化、ブランチ・remote 名の共通検証と `--` | 検問と公開内容のずれ・設定の自己弱体化・認証情報の漏えい・CI 失敗の見落としを段 2 の時点で塞ぐため |
| 2026-12-22 | 段 1 を実装: `scripts/promote_main.py`＋`mise run promote`（人間 TTY 専用・`mise *promote*` 等の `deny` 追加、既存 `tachy *promote*` は段 4 まで残す）と、`gitea_sandbox.py` の `test/helpers/` 移設（`.chezmoiremove` 登録・参照先更新）。旧 `scripts/ai_pr.py` の撤去は `ci.yml` が直接参照し人手 push が要るため同期して後続へ見送り | パイプライン外の責務を v2 構築前に分離しつつ、保護パス `.github/workflows/**` を AI が変更しない原則を守るため |
| 2026-12-22 | 案件を起票し ADR-0048 を作成 | 3 ティア単一パイプライン `tachy v2` と後方互換なしの v1 全廃計画を固定するため |
