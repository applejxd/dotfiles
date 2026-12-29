# test-design（テスト設計と検出力監査）

`test-design` は、変更で壊れると困る契約から検査を選ぶ配布スキルである。
回帰の検出実証、外部境界の確認、既存検査の剪定と高速化を担う。

[ドキュメント一覧へ戻る](../index.md) · [設計調査](../research/agents/test-design-design-2026-12.md)

## 構成と責務

正本は `home/dot_agents/skills/test-design/` に置く。入口から目的別に参照先を 1 本選ぶ。

| ファイル | 責務 |
| --- | --- |
| [`SKILL.md`](../../home/dot_agents/skills/test-design/SKILL.md) | 入口の 5 問、2 経路、4 鉄則。本文 1,200 字以内 |
| [`references/verify-design.md`](../../home/dot_agents/skills/test-design/references/verify-design.md) | 検証設計、重複回避、接続契約、証拠と未確認の報告 |
| [`references/audit-and-speed.md`](../../home/dot_agents/skills/test-design/references/audit-and-speed.md) | 実行枠の分離、検出力監査、証拠に基づく削除 |

共通指示には、検査の偽装と無断弱体化の禁止、同じ故障の重複回避、スキル選択だけを置く。

## 適用境界

[`tachy` の最小 CI](../../home/dot_agents/skills/ai-pr-pipeline/references/cli-and-ops.md#初期化と診断)を超えて CI の検査・テストを追加・拡充するときは、`test-design` で設計する。

[formal-verify](verification-skills.md) は、真偽条件と探索対象を切り出せる純粋ロジックの網羅検査・証明を担う。
3 条件をすべて満たす設計や、レビュー・デバッグで同種の反例が 2 回以上出た問題は `formal-verify` へ渡す。
`test-design` では接続契約、実環境の観測、独立した代表例と過去反例を扱う。

差分レビューを反復するなら `review-loop`、多 seed の統計実験なら `experiment-runner` を使う。
仕様未確定や、見た目・命名だけの定性判断には使わない。

## 安全と維持費

- 故障検出を実証し、期待値・モデル・フェイクを検査対象と独立にする。
- 合格の件数・時間を、変更契約・証拠・未確認の報告と併記する。代替環境の成功は実物の成功ではない。
- 速度改善は実行枠の分離から行う。仕様の消滅か代替の検出証拠がなければ、既存検査を残す。
- 第 1 版ではスクリプト・独自 Hook・権限宣言を持たない。道具は故障に応じて利用先の既存規約内で選ぶ。
- 維持対象は入口と参照 2 本、選択検証・構造テスト。公開スキル単独導入の不採用と自作方針は [ADR-0031](../adr/0031-evaluate-existing-extensions-first.md) に沿い利用者承認（2026-12-29）済み。実測で固有の効果がなければ縮小・撤去を検討する。
- 過去故障の遡及確認（CI・スイート全体の見直し時のみ、`audit-and-speed.md`）も、維持費に見合う検出力の改善が実測で得られなければ撤去対象とする。
