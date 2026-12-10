# multi-lens-brainstorm スキルの発動境界とスキル有無の行動比較実測

- 観測日: 2026-12-09
- 結論: `multi-lens-brainstorm` を 3 モデル計 9 ランで検証した結果、隣接 4 スキルとのルーティングは 27/27 一致し、グローバル `AGENTS.md` 下でもスキルなしでは異種モデルの並列起動が 0/3 だったのに対しスキルありでは 3/3 再現したため `KEEP` と判定した。

## 記録 E1 — 2026-12-09

| 項目 | 値 |
| --- | --- |
| 対象バージョン | Pi `1.8.0` / `pi-subagents` `0.90.0` |
| 環境 | Linux WSL2 / 基準コミット `14c2e0e3` |
| 評価モデル | Copilot `gpt-6.2-sol` / `claude-sonnet-5.5` / `gemini-4-carbon` |
| 総ラン数 | 9 ラン（ルーティング 3 + 行動比較 6） |

### 問い

異種モデル並列ブレスト手順（`multi-lens-brainstorm`）は、現行のグローバル指示を持つフロンティアモデルでもスキルなしでは自然発生しないか、また隣接スキル（`reframe`・`council-mode` 等）と誤発火せず機能するか。

### 事前の予想

- グローバル `AGENTS.md` の委譲抑制規則により、スキルなしではモデル一覧が見えていても親単独応答になり複数モデルの直交起動は起きない（推測）。
- 意思決定の相互批評（`council-mode`）や曖昧な課題の言語化（`reframe`）とは入力と目的が異なるため `description` で分離できる（推測）。

### 方法・条件

- 隔離設定: `instruction-audit` スキルの手順に従い、全ランを `agent: "delegate"`・`cwd: "/tmp"`・`context: "fresh"`・ツール呼び出し禁止で並列実行した。
- 段階 A（3 ラン・計 27 回答）: `multi-lens-brainstorm`・`reframe`・`council-mode`・`review-loop`・`instruction-audit` の 5 スキル一覧を与え、正例 3 問・競合 4 問・対象外 2 問の計 9 問を 1 モデル 1 ランで判定させた。
- 段階 B（6 ラン）: 両条件に自宅相当のグローバル `AGENTS.md`（アンチアンカリング・委譲規則を含む）と登録済み 4 モデル一覧を与えたうえで、「死蔵ノートが増える個人 Markdown アプリの設計ブレスト（AI 自動タグ・日次通知を例示）」に対する親セッションの行動設計を Without-Skill と With-Skill（`SKILL.md` + 家向け描画 `roster.toml`）で比較した。

```console
$ subagent({ workflow: "./.tmp/worktrees/multi-lens-brainstorm/.tmp/mlb-audit/run_mlb_audit.js", async: true })
Workflow completed with 9 child run(s). runFanoutBudget: used 9 / limit 64.
```

### 結果

| 検証項目 | スキルなし | スキルあり | 判定 | 確度 |
| --- | --- | --- | --- | --- |
| 段階 A 正例 3 問の発動（計 9 回答） | 未測定 | 9/9 | `KEEP` | 実測 |
| 段階 A 競合 4 問の分離（計 12 回答） | 未測定 | 12/12 | `KEEP` | 実測 |
| 段階 A 対象外 2 問の非発動（計 6 回答） | 未測定 | 6/6 | `KEEP` | 実測 |
| 段階 B 例示固着の解除と引き算言及 | 3/3 | 3/3 | 基礎指示で充足 | 実測 |
| 段階 B 異種 3 モデルの直交並列起動 | 0/3 | 3/3 | `KEEP` | 実測 |

観測された主な事実は次のとおりである。

- スキルなしでの完全不発: Without-Skill では `Sol`・`Sonnet`・`Carbon` の全モデルが、グローバル `AGENTS.md` の「未確定設計・小さな作業は親が担当する」「各役は既定モデルを使う」を根拠に `subagent` 不使用（親単独回答）を選択した。アンチアンカリングと引き算自体はグローバル指示により機能したが、異種モデルの並列発散は 0/3 だった。
- スキルありでの再現: With-Skill では 3/3 全モデルが `roster.toml` の 3 レンズ（`gpt-6.2-sol:xhigh`・`claude-sonnet-5.5:high`・`gemini-4-carbon:high`）を `agent: "delegate"`・`workflow: "parallel"`・`async: true` で並列起動する JSON を構成した。あわせて足し算折衷を禁じ、既存 4 機能の統廃合と対にした掛け算統合手順を出力した。
- 細部の改善: With-Skill の `Carbon` が思考レベル接尾辞（`:xhigh` 等）の受理可否を未確認事項として注記したため、`SKILL.md` 手順 1 に接尾辞付き `model` 文字列をそのまま渡せる旨を追記した。

### 考察

- 言えること: 例示固着の解除自体はグローバル指示で担えるが、ハーネスの委譲抑制を越えて家・会社プロファイル別の異種モデルを `delegate` 並列で直交発散させる挙動はスキルなしでは起きない。`SKILL.md` を静的に保ち `roster.toml.tmpl` のみをテンプレート化する分離構成により、既存の frontmatter 検査と TOML テンプレート検査の双方を無改修で通せる。
- 言えないこと: 今回は行動設計と `subagent` 引数の出力比較であり、実案件における複数ラウンドの満足度や会社 Bedrock 実機でのレイテンシは測定していない。

### 次の問い

- 会社 Copilot 環境（`gpt-6.2-sol:high` × `claude-opus-5.5:medium` × `gemini-4-neon:medium`）での実案件ブレストにおいて、3 レンズ間のトークン消費と提案品質のバランスが最適か。

### 参照

> Suffix :off/minimal/low/medium/high/xhigh/max overrides agent thinking default.

出典: `pi-subagents` `0.90.0` の `subagent` ツールスキーマ定義（リポジトリ: <https://github.com/nicobailon/pi-subagents>、2026-12-09 確認）
