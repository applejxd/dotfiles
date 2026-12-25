# `fast` ティアの楽観マージ・事後自動修復と `bundle` 解体の検討記録（2026-12）

<!-- 現在の総合判断は docs/change/ の候補比較が正本。
     ここは「いつ何を観測・比較したか」を積む場所 -->

- 観測日: 2026-12-25
- 結論: 暫定は現行の実装を維持し、A 改良版（通常の `fast` は直接 `main` へマージし、重い統合試験を共有する変更だけ短い `bundle` にまとめる運用）で様子を見る。`bundle` 解体や `main` 赤の事後自動修復は、再 CI 渋滞と Runner 占有を実測したうえで必要性が立証されてから再検討する。

## 記録 E1 — 2026-12-25

| 項目 | 値 |
| --- | --- |
| 対象リポジトリ | `applejxd/dotfiles`（基準コミット `d782379c`） |
| 評価モデル | `openai-codex/gpt-6.3-astra`（読み取り専用設計相談） |
| 関連仕様・記録 | [ADR-0047](../../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)・[ADR-0048](../../adr/0048-tachy-v2-tiered-pipeline.md)・[Merge Queue 調査](merge-queue-and-strict-policy-2026-11.md) |

### 問い

並列エージェント開発で「Merge Queue を外し、緑の PR は即 `main` へマージして、赤くなった `main` は webhook 起動のエージェントが数分で自動修復する」手法（Julius / Theo 案）を `tachy` の `fast` ティアへ取り込み、現行の `bundle` 機構を解体すべきか。

### 事前の予想

`fast` 限定で楽観マージと事後自動修復へ振り切れば、`bundle` 機構を解体して構造を単純化できる可能性があると考えた。一方、赤い `main` からの連鎖汚染・修復エージェントのテスト弱体化・自宅 NAS での少数 Runner 飽和・webhook 維持費が懸念点だった。

### 方法・条件

- 比較対象: 案 A（現行 `bundle` 維持）、案 B（`bundle` 解体＋直接マージ＋事後自動修復）、案 C（PR は軽い CI で即マージし、重い CI は `main` 後に集約）、および案 A 改良版。
- 確認した現行資産: [ADR-0047](../../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)、[ADR-0048](../../adr/0048-tachy-v2-tiered-pipeline.md)、`home/dot_agents/skills/ai-pr-pipeline/references/use-cases.md`（§2・§5–6）、`tachy/protect.py`、`tachy/pipeline.py`、`tachy/bundle.py`、[T3 Code のリモートアクセス](../../spec/t3code-remote-access.md)。
- 実機変更・CI 実行は未実施（コード読解と公式仕様照合のみ）。

### 結果: 現行 `fast` と `bundle` の実態

| 観点 | 確認結果 | 確度 |
| --- | --- | --- |
| Gitea の base 追従設定 | `protect.py` は `block_on_outdated_branch: False` を設定 | 現行実装 |
| client 着地の挙動 | `pipeline.py` は PR HEAD の CI 成功で即マージ（最新 base 再 CI なし） | 現行実装 |
| `bundle` の責務 | 重い CI を波単位で集約し、統合失敗を `main` に漏らさない隔離 | 現行実装 |
| 17 Issue 実測の遅延要因 | 第 2 波 B の E2E 担当（約 66 分）に他 2 件が 54 分・37 分待機 | 実測（2026-12-21） |
| 17 Issue 実測の競合・再 CI 渋滞 | 記録上の競合なし（5 件超の並列・Runner 並列数は未測定） | 実測・未測定 |
| 2026-11 調査との差分 | 当時の `develop` 隔離は [ADR-0049](../../adr/0049-dotfiles-github-flow-single-main.md) で廃止済み | 現行仕様 |

### 結果: 選択肢の比較（個人規模 5〜20 PR/日・少数 Runner 前提）

| 観点 | A: 現行 `bundle` | B: 直接マージ＋自動修復 | C: 重い CI を `main` 後集約 | A 改良版（暫定採用） |
| --- | --- | --- | --- | --- |
| 個別 PR 着地 | 波の最後まで待機 | 速い | 速い | 独立変更は速い |
| 重い CI 負荷 | 原則 1 回/波 | 毎 PR なら高負荷 | 集約できれば低負荷 | 共有変更のみ集約 |
| 統合失敗の範囲 | `bundle` 内で隔離 | `main` に波及 | `main` に波及 | 共有変更は隔離 |
| 新規実装・保守 | なし | 起動・修復・停止制御 | 集約・緑判定・復旧制御 | なし（運用のみ） |

- A 改良版の方針: CLI に手を加えず、親の計画で「軽い CI で完結する変更は直接 `main` へ着地」「重い統合試験を共有し完了時刻が近い変更だけ短い `bundle`」「遅い E2E 担当は別枠へ分離」「`main` 赤時は新規分配を止めて既存親スレッドから復旧」を使い分ける。

### 結果: 将来「事後自動修復」を採用する場合の必須ガード案

対象は `fast` 全体ではなく、リポジトリ単位の明示 opt-in に限定する（`checked`・`strict` は対象外）。

| リスク | 最小限の対策 |
| --- | --- |
| 赤い `main` の連鎖 | 赤検出で新規分配と通常着地を停止し、復旧 PR のみ許可（1 repo 1 担当） |
| Gitea 予約済みマージの流入 | server 予約は CLI 終了後も残るため、停止保証には client 着地統一が要る |
| 緑判定の誤り | 最新 `main` SHA・対象 workflow・成功状態を照合し、実行中や skip を除外 |
| テスト弱体化（Reward Hacking） | 修復 PR は実装パスのみ許可し、テスト・CI・閾値変更を外部検問で禁止 |
| 無限修復ループ | 事故単位で修復 PR 1 本・修正最大 2 回とし、修復由来の赤で新規起票しない |
| 誤 revert | 単一原因コミット確定かつ副作用なし、revert PR の CI 緑のときのみ許可 |
| 環境障害の誤修復 | Runner 不足や通信断はコード修復と分離し、再実行は上限つきにする |

- `last-green` ref は最初から可変 ref を作らず、成功済み `main` CI の SHA 参照で代替する。
- webhook の起動経路は [ADR-0031](../../adr/0031-evaluate-existing-extensions-first.md) に従い、独自デーモン自作を最後にする。優先順は「既存親スレッド確認 → Actions の失敗通知 → T3 MCP `schedule_task`（`type: "webhook"`）疎通検証 → 独自実装」とする。
- 未確認: T3 Connect 不使用の構成（[T3 Code のリモートアクセス](../../spec/t3code-remote-access.md)）で、NAS 上の Gitea から T3 標準 webhook URL へ到達できるかは未確認である。

### 考察

- 言えること: 現行の `fast` はすでに楽観マージに近い設定であり、`bundle` は Merge Queue の代替ではなく重い CI の Runner 節約と隔離を担う。したがって「base 追従の要否」「重い CI の集約単位」「失敗の復旧位置」は独立した軸として扱うべきである。
- 言えること: 60 分の重い CI を 5 PR で個別実行すると 300 Runner 分（1 並列で 4 時間差）になる試算があり（推測）、少数 Runner の個人環境では `bundle` を一律解体すると余力を圧迫する恐れがある。
- 言えないこと: 5 件を超える並列数や、実際に `main` が赤くなる頻度、再 CI 渋滞の実測値はまだ得られていない。

### 次の問い（再開条件と最小 PoC）

以下の実測で「再 CI 渋滞」または「`main` 赤の復旧待ち」がボトルネックだと判明した場合に、自動修復や C 案の実装を再検討する。

1. コード変更なしの観測（次の 2〜3 波）: A 改良版で運用し、「軽い CI 緑から `main` 着地までの時間」「Runner 待ち・占有分」「base 更新による再 CI 回数」「`main` 赤の原因と復旧時間」「次の依存波の開始時刻」を記録する。
2. 隔離検証（必要時のみ）: 使い捨て Gitea リポジトリで単独緑・合成赤の 2 PR を用意し、通知・停止・手動復旧・重複通知・古い SHA・Runner 障害の挙動を確かめる（自動修復の書込権限は最後まで付けない）。
3. 採否基準: 「個別 PR が閉じる速さ」ではなく、「検証済み成果を次の作業へ渡せるまでの時間」と「Runner 占有量」で判断する。

### 参照

- X 投稿（Julius `@jullerino` / 引用元 Theo `@theo`、2026-12 確認）: [https://x.com/jullerino/status/2136177692064325817](https://x.com/jullerino/status/2136177692064325817)
- Gitea 公式ドキュメント（Webhooks・`status` イベント・HMAC 署名、2026-12-25 確認）: [https://docs.gitea.com/usage/repository/webhooks/](https://docs.gitea.com/usage/repository/webhooks/)
