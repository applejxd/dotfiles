# 探索・変更案件

いま取り組んでいる変更案件と、終了した案件の記録を管理する。
読み手は利用者（現在の作業計画と探索状況を俯瞰する入口。[ADR-0010](../adr/0010-exploratory-spec-driven-docs.md)）。

[ドキュメント一覧へ戻る](../index.md)

## 活動中

`docs/change/` 直下には原則として現在進行中・保留中の案件だけを置く（例外の残置は「終了」節を参照）。

| # | 目的 | 状態 | 最大の未解決点 | 次の確認 | 更新日 |
| --- | --- | --- | --- | --- | --- |
| [0021](0021-windows-admin-consolidation.md) | Windows の管理者権限作業を 1 回の UAC に集約する | In progress | クリーンな Windows 11 実機での UAC 承認通し検証（段 6）が未実施 | クリーン実機で `chezmoi apply` を通し UAC 回数と初回導入を実測 | 2026-10-18 |
| [0022](0022-windows11-settings-review.md) | Windows 11 の設定見直しと体験改善 | In progress | 9 段中 7 段完了。scoop の `gow` と通常 WSL ディストロ配置が保留 | PowerShell 履歴の再集計と WSL 配置方針の決定 | 2026-10-17 |
| [0068](0068-fast-pr-landing-command.md) | 全 repo 共通の高速 PR（着地コマンド 1 本）を実装・検証する | In progress | 段 1〜6 は実装済み（段 6 と push 先のガードは未適用）。GitHub 実機と T3 の push のガード通過の実機確認、ADR-0047 の Accepted と未決 Q3〜Q7 が未承認 | push・PR 提出と `chezmoi apply`、機ごとの `config.local` へ許可リストを追記して実機確認 | 2026-12-20 |
| [0069](0069-tachy-v2.md) | PR パイプラインを 3 ティア設定の `tachy v2` へ統一し v1 を全廃する | In progress | 段 0（ADR-0048 起票）・段 1（`promote` 分離・`gitea_sandbox.py` 移設）・段 2（`fast`＋`checked` コア）は完了。段 3（`strict`: GitHub App 認証・CODEOWNERS 検問・Auto-Merge 予約・`init --tier strict`）は実装済みで、親の独立監査と実機での `tachy_cli.py pr` 実証が未了（`tachy/` は 5,985 行・試験 820 件。独立監査 3 回分を修正済みで再監査待ち）。段 4（一括切替・v1 撤去）は未実施。`scripts/ai_pr.py` 撤去は `ci.yml` の人手更新と同期するため後続 | 段 3 を独立監査のうえ `develop` へ着地させ、`dotfiles` の実 PR 1 本を App 名義で `develop` へ着地して実証したあと、段 4 へ進む | 2026-12-23 |

## 保留

| # | 目的 | 保留理由 | 再開条件 | 更新日 |
| --- | --- | --- | --- | --- |

## 終了

終了した案件（`Done` / `Abandoned`）は削除せず `docs/change/closed/` へ移して保存する（例外: `0047-gitflow.md` は `home/dot_config/mise/config.toml.tmpl` のコメント参照を保つため直下に残置）。

| # | 目的 | 結果 | 終了日 | 現行仕様 / ADR |
| --- | --- | --- | --- | --- |
| [0067](closed/0067-github-app-auto-merge-and-3os-ci.md) | 3 OS CI・GitHub App Auto-Merge・隔離スモーク昇格・端末安全更新の自動化 | 採用・全段実測完了 | 2026-11-29 | [全体パイプライン仕様](../spec/automation-pipeline.md)・[ADR-0044](../adr/0044-github-app-auto-merge-and-3os-ci.md)・[ADR-0045](../adr/0045-stage3-smoke-promotion-and-safe-update.md) |
| [0066](closed/0066-pi-sandbox-boundary.md) | pi のツール単位 sandbox の境界決定と実装 | 採用・配備済み（`/sandbox` 切替へ発展） | 2026-11-29 | [pi-sandbox-runner](../spec/sandbox/pi-sandbox-runner.md)・[ADR-0036](../adr/0036-pi-sandbox-shell-wrap-and-tool-policy.md)・[ADR-0040](../adr/0040-pi-sandbox-session-toggle.md) |
| [0051](closed/0051-verification-tiers.md) | `verify` / `verify:all` の段階化・fail-fast・並列度とスタンプ改善 | 採用・運用定着済み | 2026-11-29 | [検証の方針と選択実行](../spec/development.md#検証の方針と選択実行) |
| [0047](0047-gitflow.md) | `main` / `develop` / 機能ブランチの 3 層モデル導入 | ブランチ階層定着後、`ai/*` PR 自動統合へ移行（外部参照保持のため直下残置） | 2026-11-29 | [開発ガイドのブランチモデル](../spec/development.md#ブランチモデルai-pr--develop-auto-merge)・[ADR-0044](../adr/0044-github-app-auto-merge-and-3os-ci.md) |
| [0065](closed/0065-agent-stack-freeze.md) | 旧エージェント基盤の凍結と公式既定 pi への切替 | 完了（その後 ADR-0037 で撤去） | 2026-11-09 | [ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md) |
| [0048](closed/0048-ansible-system-layer.md) | Linux システム層の Ansible 移行評価 | 見送り（行数不変・`--check` 制約。keepalive のみ採用） | 2026-10-29 | [実測](../research/chezmoi/ansible-trial-121.md) |
| [0028](closed/0028-verification-speed-and-delegation.md) | 全件検証の高速化と子エージェント委譲の整備 | 採用（並列化・`verify.py`・CI・委譲指示） | 2026-10-22 | [検証の方針と選択実行](../spec/development.md#検証の方針と選択実行) |
| [0008](closed/0008-raspi-branching.md) | Raspberry Pi（64bit / ヘッドレス）への自動分岐対応 | 採用・実機適用済み（`.chezmoitemplates/is-raspi`） | 2026-09-26 | [Raspberry Pi への導入](../spec/platform-raspberry-pi.md#raspberry-pi) |

## 運用

- ファイル名は `NNNN-kebab-case.md`（4 桁ゼロ埋め。ADR とは別の連番空間、欠番は正常）。
- 状態は `Exploring` / `Planned` / `In progress` / `Done` / `Paused` / `Abandoned` のいずれかを既定値そのまま書く。
- 終了時は「終了結果」（採用・見送り・反映先・移管先）と冒頭の注記を足し、`git mv` で `closed/` へ移して相対リンクと索引を更新する（[ADR-0010](../adr/0010-exploratory-spec-driven-docs.md)。例外: `0047-gitflow.md` は外部設定コメント参照を保つため直下に残置）。
- 観測の生データは [調査記録](../research/index.md)、設計理由は [ADR](../adr/index.md)、現行動作は [仕様・運用](../spec/index.md) に置く。
- テンプレートは `home/dot_agents/skills/sdd-docs/references/change-template.md` を参照する。
