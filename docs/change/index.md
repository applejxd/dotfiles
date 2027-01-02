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
| [0069](0069-tachy-v2.md) | PR パイプラインを 3 ティア設定の `tachy v2` へ統一 | In progress | 必須の Gitea E2E と、会社 PC・Gitea 認証の実機確認が未実施 | Gitea E2E の実行、会社 PC（会社側の検証 repo）で `tachy` と push 先ガード、`gt` 認証の `doctor` を確認 | 2027-01-02 |
| [0071](0071-ssh-pqc-migration.md) | SSH の耐量子化を段階的に導入する | In progress | 安定版の OS に OpenSSH 10.7 が無く耐量子署名は未達。Windows 標準は耐量子 KEX 非対応 | 2 台目の接続側 (Windows を含む) を確かめ、段ごとに承認を得てサーバ側を絞る | 2026-12-31 |

## 保留

| # | 目的 | 保留理由 | 再開条件 | 更新日 |
| --- | --- | --- | --- | --- |

## 終了

終了した案件（`Done` / `Abandoned`）は削除せず `docs/change/closed/` へ移して保存する（例外: `0047-gitflow.md` は `home/dot_config/mise/config.toml.tmpl` のコメント参照を保つため直下に残置）。

| # | 目的 | 結果 | 終了日 | 現行仕様 / ADR |
| --- | --- | --- | --- | --- |
| [0068](closed/0068-fast-pr-landing-command.md) | 全 repo 共通の高速 PR（着地コマンド 1 本）を実装・検証する | 実装完了し `tachy v2` に置換（未確認項目は移管・別途確認に仕分け） | 2027-01-02 | [ai-pr-pipeline](../../home/dot_agents/skills/ai-pr-pipeline/SKILL.md)・[ADR-0047](../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)・[ADR-0048](../adr/0048-tachy-v2-tiered-pipeline.md) |
| [0070](closed/0070-sol-profile-evaluation.md) | Sol 専用システム指示の早期デプロイを観測して判定する | 廃止（観測の開始前に利用者の判断で取り下げ） | 2027-01-01 | [モデル別の追加指示](../spec/agent-config-generation.md#モデル別の追加指示) |
| [0067](closed/0067-github-app-auto-merge-and-3os-ci.md) | 3 OS CI・GitHub App Auto-Merge・隔離スモーク昇格・端末安全更新の自動化 | 採用・全段実測完了 | 2026-11-29 | [全体パイプライン仕様](../spec/automation-pipeline.md)・[ADR-0044](../adr/0044-github-app-auto-merge-and-3os-ci.md)・[ADR-0045](../adr/0045-stage3-smoke-promotion-and-safe-update.md) |
| [0066](closed/0066-pi-sandbox-boundary.md) | pi のツール単位 sandbox の境界決定と実装 | 採用・配備済み（`/sandbox` 切替へ発展） | 2026-11-29 | [pi-sandbox-runner](../spec/sandbox/pi-sandbox-runner.md)・[ADR-0036](../adr/0036-pi-sandbox-shell-wrap-and-tool-policy.md)・[ADR-0040](../adr/0040-pi-sandbox-session-toggle.md) |
| [0051](closed/0051-verification-tiers.md) | `verify` / `verify:all` の段階化・fail-fast・並列度とスタンプ改善 | 採用・運用定着済み | 2026-11-29 | [検証の方針と選択実行](../spec/development.md#検証の方針と選択実行) |
| [0047](0047-gitflow.md) | `main` / `develop` / 機能ブランチの 3 層モデル導入 | ブランチ階層定着後、`ai/*` PR 自動統合へ移行（外部参照保持のため直下残置） | 2026-11-29 | [開発ガイドのブランチモデル](../spec/development.md#ブランチモデルgithub-flow)・[ADR-0044](../adr/0044-github-app-auto-merge-and-3os-ci.md) |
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
