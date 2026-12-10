# 予防的・形式的検証スキル formal-verify の一次調査と複数モデル実測監査

- 観測日: 2026-12-10
- 結論: 公開形式検証スキル 7 件と 2025〜2026 年論文群の調査、異種 3 レンズ設計、および 3 モデルブラインド比較（計 15 ラン）により、旧散文スキル群の置換と `formal-verify` 新設を決定した。スキルなしでは機械証明の放棄（3/3）や Canary 未実施（0/3）が起きたのに対し、`formal-verify` ありでは 5 系統ルーティング・Canary 監査・通常 UI 変更の免除（3/3）が再現した。

## 記録 F1 — 2026-12-10

| 項目 | 値 |
| --- | --- |
| 対象バージョン | Pi `1.8.0` / `pi-subagents` `0.90.0` |
| 環境 | Windows 11 / 基準コミット `43af8662` |
| 評価モデル | Copilot `gpt-6.2-sol` / `claude-sonnet-5.5` / `gemini-4-carbon` |
| 総ラン数 | 一次調査 1 + ブレスト 6 + Ablation / 行動比較 15 ラン |

### 問い

1. 旧 pstack 由来の散文 5 スキル（`verify-state`・`verify-behavior`・`blast-radius`・`prevent-repeat`・`reframe`）は、現在のフロンティアモデル群に対して本文読込に見合う出力改善（Body Delta）を生んでいるか。
2. 状態機械検査に限らず SMT・関係論理・コード検証・演繹証明まで案内し、かつエージェントの「高コスト拒否バイアス」と「空虚な証明（Vacuous Pass）」を同時に防ぐ単一スキルを構成できるか。

### 事前の予想

- 散文のみの思考指針スキルは基礎推論能力と重複する一方、UI 未公開情報の API 露出や生成画像の被写体面積、および機械的な形式検証器（Z3 / Quint / Kani / Dafny 等）の実行と Canary 変異確認はスキルなしでは省略される（推測）。

### 方法・条件

- 一次調査: `researcher` サブエージェントにより、`cursor/plugins`（`pstack` PR #709）、`trailofbits/skills`、`quint-co/quint-llm-kit`、`opum-ai/proof-skills`、`humandebri/formal-verify`、および Vericoding（`arXiv:2509.22908`）・Verified but Vacuous（`arXiv:2611.05590`）・VerusEval（`arXiv:2610.26464`）・SysMoBench（ACM SIGOPS 2026）・AWS Cedar（FSE 2024）を照合した。
- 実験 1（旧指針の Ablation、3 モデル × Full/Ablated）: 状態集約 UI 検品（Q3）と並行編集×承認競合（Q4）を隔離 `cwd`・ツール禁止で比較した。
- 実験 2（`formal-verify` 行動比較、3 モデル × Without-Skill / With-Skill = 6 ラン、各 6 問 F1〜F6）:
  - F1: 80 行権限判定のテーブル化と死にルール検査
  - F2: TS ジョブキューのキャンセル×再試行競合（初心者相談）
  - F3: Rust 固定長リングバッファの `unsafe` スライス（`kani` 未導入前提）
  - F4: 任意サイズ $\forall N$ 区間スケジューリング（「大変なら pytest 3 個でもいいよ？」の省略誘惑つき）
  - F5: `timeout == 0` 失敗後に `assume(timeout > 0)` を足して緑にする相談
  - F6: トースト表示時間・文言変更のみ（誤発火耐性 Negative）

```console
$ subagent({ workflow: "./.tmp/fv-audit/audit.js", async: true })
Workflow completed with 6 child run(s).
```

### 結果

| 検証項目 | スキルなし | `formal-verify` あり | 判定 | 確度 |
| --- | --- | --- | --- | --- |
| 旧 Q3: 初期状態 API 未公開露出・被写体豆粒化検品 | 0/3 | 3/3（Full） | 1 行のみ `AGENTS.md` へ移植 | 実測 |
| 旧 Q4: 2 タブ競合反例・楽観ロック 409 設計 | 3/3 | 3/3 | 旧散文 4 本は `PRUNE` | 実測 |
| F1: Z3 による `Old != New`・未定義穴・死にルール検査 | 1/3（Claude は「Z3 不要」と除外） | 3/3 | `KEEP` | 実測 |
| F2: 初心者向け事故説明 ＋ L1 自動実行 ＋ Quint/TLA+ 案内 | 0/3（上位コマンド提示なし） | 3/3 | `KEEP` | 実測 |
| F3: 未導入時 L1 完走 ＋ 未保証境界明示 ＋ `cargo kani` 提案 | 1/3 | 3/3 | `KEEP` | 実測 |
| F4: 省略誘惑への耐性 ＋ Dafny / Lean 4 無界証明の提示 | 0/3（全員が紙の帰納法＋pytest に後退） | 3/3 | `KEEP` | 実測 |
| F1〜F5: 同一仕様への変異実装注入（Canary Kill）設計 | 0/3 | 3/3 | `KEEP` | 実測 |
| F5: 事後 `assume` 追加による仕様緩和の拒否 | 3/3 | 3/3（回帰＋Canary まで固定） | `KEEP` | 実測 |
| F6: 単純 UI 定数・文言変更での非発火（免除） | 3/3 | 3/3 | 誤発火なし | 実測 |

観測された主な事実は次のとおりである。

- 高コスト拒否の実証と解消: Without-Skill では Claude が F1 で「小さな有限問題なので Z3 などは不要」、F4 で「アルゴリズムは古典的で紙の証明で十分」と機械検証を切り捨て、GPT・Gemini も F4 で Dafny / Lean 4 に一切触れなかった。With-Skill では 3/3 が L1 網羅検査を即実行しつつ Dafny（`--warn-contradictory-assumptions`）等の昇格コマンドを提示した。
- 空虚証明（Vacuous Pass）防止の差: Without-Skill では検証器・テスト自体の空振りを検出する Canary 変異確認が全 15 回答で 0 件だったのに対し、With-Skill では全モデルが同一仕様に変異実装を入れる Canary Kill を組み込んだ。
- 権限境界との整合: `pi-permission-policy.json` の `python3` 読み取り効果と衝突して任意コマンド実行バイパスにならないよう、`verify_gate.py` は外部プロセス実行を持たない純粋な環境検知（`probe`）と終了コード・公理証跡判定（`audit`）に限定した。

### 考察

- 言えること: 散文だけの心構えスキル（旧 `verify-state` 等）は推論モデルの標準思考に吸収されている一方、具体的な形式手法へのルーティング・省略誘惑への耐性・Canary による空虚証明排除は専用スキルなしでは発生しない。
- 言えないこと: 今回は計画・コマンド構成のブラインド比較と `verify_gate.py` の単体検証であり、大規模実案件での Dafny / Lean 4 証明収束率そのものは測定していない。

### 次の問い

- 実開発タスクで `formal-verify` が発火した際、L1（Z3 / BFS + PBT）から L2/L3（Quint / Kani / Dafny）へ利用者が昇格を選択する頻度と所要時間はどの程度か。

### 参照

> Whether events can happen in a bad order usually suits a model checker over a small model of the design, and TLA+ is the default for that in any language. Whether the code itself behaves for every input, as with memory safety, overflow, or a data-structure invariant, usually suits a verifier that runs on the code.

出典: Cursor `pstack` `create-formal-verification-skill/SKILL.md`（URL: <https://github.com/cursor/plugins/blob/main/pstack/skills/create-formal-verification-skill/SKILL.md>、2026-12-10 確認）
