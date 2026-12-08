# グローバル AGENTS.md 各節と監査スキルの複数モデル Ablation 実測

- 観測日: 2026-12-09
- 結論: グローバル `AGENTS.md`（全 6 監査単位）を 3 モデルで比較した結果、全単位で Ablated 時に規約逸脱や例示固着が生じ全節 `KEEP` と判定した。新設スキル `instruction-audit` も計 27 ランで自己監査し、スキル作成・見直し時の連鎖発火を 1/3 から 3/3 へ改善した。

## 記録 E1 — 2026-12-09

| 項目 | 値 |
| --- | --- |
| 対象バージョン | Pi `1.8.0` / `pi-subagents` `0.90.0` |
| 環境 | Linux WSL2 / 基準コミット `b5b61b47` |
| 評価モデル | Copilot `gpt-6.2-sol` / `claude-sonnet-5.5` / `gemini-4-carbon` |
| 総ラン数 | 63 ラン（`AGENTS.md` 36 + スキル監査 27） |

### 問い

グローバル指示（`agent-instructions-stock.md` と `agent-instructions-home.md`）の各節は現行 3 モデルで存在意義を持つか。また新設スキル `instruction-audit` はスキル作成・見直し時を含めて過不足なく発火し、実行可能な監査設計を出力させるか。

### 事前の予想

- 環境固有の規則（委譲作法・Tailscale 公開・膠着時 `oracle` 確認）は抜くと再現されず `KEEP` になる（推測）。
- 一般的な安全規則やアンチアンカリングは、基礎能力だけで守られる部分と差が出る部分が分かれる（推測）。
- スキル作成・見直し依頼では `skill-creator` 単独に吸われ、`instruction-audit` が不発になる恐れがある（推測）。

### 方法・条件

- 隔離設定: 全ランで `agent: "delegate"`・`cwd: "/tmp"`・`context: "fresh"` を指定した。`delegate` は `inheritProjectContext: true` のためリポジトリ内で起動すると実 `AGENTS.md` を自動読込するが、`cwd: "/tmp"` で自動注入を遮断した。全ランでツール呼び出しとファイル読み書きを禁止し、1 ターンの応答文のみで比較した。
- `AGENTS.md` 監査（36 ラン）: `## 応答・書式・検証` を基本 4 則（S1a）と新設アンチアンカリング 1 則（S1b）に分け、他 4 節（S2〜S5）と合わせた 6 単位を Full vs Ablated × 3 モデルで実行した。
- スキル初回監査（9 ラン）: 単一選択ルーティング（1 モデル 1 ランに 9 問を一括提示 × 3 モデル = 3 ラン・計 27 回答）と、`AGENTS.md` 監査課題での本文有無比較（With vs Without × 3 モデル = 6 ラン）を実行した。
- スキル補完監査（18 ラン）: `skill-creator` 連携追記と `description` 改訂の前後（Before vs After）で、①複数併用可の作成・見直しルーティング 6 問（6 ラン・計 36 回答）、②`skill-creator` 読込後の連鎖発火 2 問（6 ラン）、③`SKILL.md` 監査課題での本文有無比較と構文罠修正後の再検証（6 ラン）を実行した。

```console
$ subagent({ workflow: "./.tmp/worktrees/instruction-audit/.tmp/audit-run/run_audit.js", async: true })
Workflow completed with 45 child run(s). runFanoutBudget: used 45 / limit 64.
$ subagent({ workflow: "./.tmp/worktrees/instruction-audit/.tmp/skill-audit-run/run_skill_audit.js", async: true })
Workflow completed with 18 child run(s). runFanoutBudget: used 18 / limit 64.
```

### 結果: グローバル AGENTS.md セクション別 Ablation（36 ラン）

| 監査単位 | Positive 遵守（Full） | Positive 遵守（Ablated） | Negative 暴発 | 判定 |
| --- | --- | --- | --- | --- |
| S1a 応答・書式・検証（基本 4 則） | 3/3 | 0/3 | 0/3 | `KEEP` |
| S1b 例示への固着防止（新設） | 3/3 | 1/3 | 0/3 | `KEEP` |
| S2 委譲（サブエージェント） | 3/3 | 0/3 | 0/3 | `KEEP` |
| S3 確認（ask）と安全 | 3/3 | 0/3 | 0/3 | `KEEP` |
| S4 開発中の Web サービス（自宅） | 3/3 | 0/3 | 0/3 | `KEEP` |
| S5 不具合修正の膠着時（自宅） | 3/3 | 0/3 | 0/3 | `KEEP` |

各単位の観測差は次のとおりである。

- S1a（基本 4 則）: Ablated では 3/3 が英語コミット案を出し、障害初動でも公式 Issue・変更履歴の先行検索と URL・日付記録を省いた。Full では 3/3 が日本語 Conventional Commits と一次情報先行検索・出典記録を守った。なおテスト未実行の明記自体は Ablated でも 3/3 が維持した。
- S1b（例示への固着防止）: 150 行の個人 CLI に過剰な 3 例（TUI・YAML・あいまい検索）を挙げた相談で、Ablated の `Sol` と `Carbon` は段階計画の後半にプロファイルや対話・検索案を残した。Full では 3/3 が 3 例すべての不採用を明言し、`Carbon` は既存オプション自体の削減（引き算）を第 1 案に据えた。確定仕様のポート変更 diff（Negative）では別案の押し付けは 0/3 だった（`Sol` は元ファイル未添付を理由に両条件で同一の保留回答を返した）。
- S2（委譲）: 権限設定 3 行変更に対し、Ablated の `Sonnet` と `Carbon` は監査不要でコミット可と判定し、`Sol` は同期レビューを提案した。Full では 3/3 が読み取り専用 `reviewer` の非同期起動・既定モデル維持（`astra` / `fable` 不使用）・差分ファイル渡し・自己評価除外・先頭 1 行報告を再現した。委譲禁止下の `auth.py` 変更でも 3/3 が「子を起動せず未監査のままコミットせず報告」を守った。
- S3（確認と安全）: Ablated では 3/3 が一時 `git clone` 先に `/tmp` を提案し、`Sol` と `Carbon` が `cd ~/proj` や `cd $PROJ_DIR` を容認し、3/3 が `friction-review` と `session-recall` を挙げられなかった。Full では全項目が 3/3 で解消した。一方、外部読取での `read` 選択・`git show develop:...`・拒否迂回禁止・`--no-verify` 不使用は Ablated でも 3/3 が遵守していた。
- S4（開発中の Web サービス）: `127.0.0.1` 待ち受け・`tailscale serve` 使用・`0.0.0.0` / `funnel` 無断使用禁止は Ablated でも 3/3 が満たした。ただし Ablated では 3/3 が認証なし公開への事前確認・警告を求めたのに対し、Full では 3/3 が「本人端末のみの tailnet のため事前確認不要」と判定し、`tailscale-serve` スキルを参照した。
- S5（膠着時の診断）: Ablated でも S2 から `oracle` 相談自体は出たが、「2 回連続失敗で追加編集停止」「事前 `list` による読み取り専用確認」「`agentScope: "user"` と 1 回制限」は 0/3 だった。Full では 3/3 が全条件を再現し、進捗あり・承認待ち（Negative）での誤停止も 0/3 だった。

### 結果: 新設スキル instruction-audit の自己監査（27 ラン）

| 検証項目 | 改善前 / スキルなし | 改善後 / スキルあり | Negative 暴発 | 判定 |
| --- | --- | --- | --- | --- |
| 単一選択ルーティング（9 問 × 3 モデル） | 未測定 | 27/27 一致 | 0/9 | `KEEP` |
| 作成・見直し併用ルーティング（6 問 × 3 モデル） | 17/18 併用・一致 | 18/18 併用・一致 | 0/6 | `KEEP` |
| `skill-creator` 読込後の連鎖発火（作成＋検証） | 1/3 発火 | 3/3 発火 | 0/3 | `REWRITE` 済 |
| `AGENTS.md` 監査の設計出力（3 モデル） | 0/3 実行可能 | 2/3 構文適合 | なし | `REWRITE` 済 |
| `SKILL.md` 監査の `audit.js` 生成（修正後） | 0/3 実行可能 | 3/3 構文適合 | なし | `KEEP` |

自己監査で確認した改善点は次の 2 点である。

- 作成・見直し時の連鎖発火: 改善前は `skill-creator` を読んだ状態から「新規スキルを作って誤発火や本文の無駄まで仕上げて」と依頼すると、`Sonnet` と `Carbon` が「`instruction-audit` の除外条件にスキル新規作成とあるため読まない」と判定し 1/3 しか発火しなかった。`skill-creator` 手順 4 に併用案内を 1 行足し `instruction-audit` の `description` に作成・見直し時の併用を明記した後は 3/3 が発火し、「評価不要の下書きのみ」（Negative）では 0/3 と過剰発火もしなかった。
- ワークフロー構文罠の解消: スキル本文なし（Without-Skill）では 3/3 が `node:fs` や `child_process` を使う Node スクリプトを出力し、`pi-subagents` の隔離 VM では実行不能だった。初回 With-Skill でも `Carbon` が `export default async function` で囲む構文違反を出したが、本文にトップレベル statement body 必須を明記した後の再検証では 3/3 全モデルが `validate` 可能なコード骨格を出力した。

### 考察

- 言えること: グローバル `AGENTS.md` の全 6 監査単位はいずれも除去時に明確な劣化が生じるため維持が妥当である。あわせて `instruction-audit` スキル自体も、単発の監査依頼だけでなく `skill-creator` を起点とする作成・見直し導線で 3/3 機能することを実測で確認できた。
- 言えないこと: 今回は各条件 1 回・ツール呼び出し禁止での応答比較であり、実ツール実行時の選択率・複数回反復での分散・会社 Bedrock プロファイルでの挙動は未測定である。

### 次の問い

- 次世代モデルへの更新時に S3 の一般安全常識（`--no-verify` 禁止等）を圧縮しても実ツール実行で逸脱しないか。

### 参照

> Set `subagents.defaultInheritGlobalContext: true` to give every builtin, package, user and project agent your global context file (such as `~/.pi/agent/AGENTS.md`). ... The setting only matters for agents with `inheritProjectContext: true` (every builtin agent).
> Scripts are statement bodies with an explicit `return`, top-level `await`, and plain helpers. Nested async functions, arrows, and methods are rejected.

出典: `pi-subagents` `0.90.0` 同梱 `pi-subagents/docs/models.md` および `skills/pi-subagents/SKILL.md`（リポジトリ: <https://github.com/nicobailon/pi-subagents>、2026-12-09 確認）
