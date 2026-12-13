# コンテキスト圧縮・常駐引き算・planner 委譲の一次調査と 21 ラン発火実測

- 観測日: 2026-12-13
- 結論: 外部研究・カタログ数値・過去セッション集計から、新規の圧縮・記憶拡張は導入せず、① 40 モデルの窓×段階課金ティア別 `reserveTokens`、② 未使用 2 拡張撤去による常駐約 4,900 字削減、③ 親 `gemini-4-neon` 固定＋読み取り専用 `planner`（`gemini-4-carbon:high`）と `/plan` によるキャッシュ非破壊計画委譲を採用し、形式検証（探索 10,962 件）と 4 モデル 21 ランの発火実測（正例・負例・競合 20/20 一致）で妥当性を確認した。

## 記録 E1 — 2026-12-13

| 項目 | 値 |
| --- | --- |
| 対象バージョン | Pi `1.10.0` / `pi-subagents` `0.90.0` / `@thgilciffart/pi-compaction` `0.3.1` |
| 環境 | Linux WSL2 / 作業ブランチ `ai/pi-context-and-planner` |
| 評価モデル | Copilot `gemini-4-neon`（`high` / `medium`）/ `claude-sonnet-5.5` / `gpt-6.2-sol` |
| 総検証数 | 形式検証 10,962 件（Z3 42 + BFS 10,800 + PBT 120）+ ランタイム検査 3 プロファイル + 発火実測 21 ラン |

### 問い

1. 1M 窓モデルのコンテキスト圧縮閾値と要約指示はどう設計すべきか（新規拡張や外部記憶 DB を導入する価値があるか）。
2. 応答速度・単価に優れる `gemini-4-neon`（家 `high` / 会社 `medium`）を親に据えつつ、モデル途中切替による Prompt Cache 喪失を起こさずに `gemini-4-carbon:high` へ気軽かつ確実に計画立案を委譲できるか。

### 事前の知見とセッション集計（事実）

- 外部知見（2026-12-13 確認）:
  - 1M 窓でも 200k〜400k 超で実効推論精度の劣化（Context Rot）と TTFT 悪化が進む（Chroma Context Rot 報告 <https://research.trychroma.com/context-rot>、JetBrains Research *The Complexity Trap* NeurIPS 2025 DL4Code <https://blog.jetbrains.com/research/2025/12/efficient-context-management/>）。Claude Code も 1M モデルの既定自動圧縮を 400k 付近へ引き下げている。
  - Anthropic *Unhobbling*（2026-12-08、<https://www.anthropic.com/engineering>）と *Agent memory*（2026-11-06）は、常駐ハーネスの過剰な儀式・未使用ツール宣言の引き算と、厳選した少数ファイルのオフライン整理を推奨する。
  - *Compaction Theory*（arXiv:2603.13017、<https://arxiv.org/abs/2603.13017>）は、散文要約が集合的な厳密事実（変更パス集合・失敗末尾）を落としやすいことを示す。また Pi `1.10.0` の `compaction.js` は要約入力で各ツール出力を先頭 2,000 字に切り詰める。
- カタログと過去ログの事実（2026-11-18〜12-12、計 569 セッション）:
  - 親セッションの圧縮発火は直近 48 件中 2 件（4.2%）のみで、現行の日本語 10 項目 brief で手戻りなく完走していた。よって `pi-cached-compaction`（Gemini 非対応）や常駐記憶拡張は投資対効果が合わず導入しない（[ADR-0031](../../adr/0031-evaluate-existing-extensions-first.md)）。
  - 一方、カタログ（`github-copilot.json` / `amazon-bedrock.json`）では新設 1M〜1.05M モデルや 500k 窓（`grok-4.7` 等）が `modelOverrides` 未登録で 96% 超まで無圧縮になっていたほか、段階課金モデル（Bedrock OpenAI 系は入力 272k 超で単価 2 倍、Haiku 5.5 は 100k 超で 5 倍）が 350k〜400k 発動のままになっていた。
  - 親セッション途中の `model_change` が 72 回（うち `neon → carbon` 33 回）発生し、切替のたびに Prompt Cache の再プリフィルが起きていた。また `pi-plan-mode`（実利用 0 回）と `pi-goal`（直近 3 週間 0 回）が全親・全子の先頭に毎ターン約 4,900 字のツール宣言を載せていた。

### 方法・条件

1. 形式検証（`formal-verify`）: Z3（`z3-solver`）で登録 40 モデル＋退役 2 モデルの窓長・段階課金ティア上限（5k〜12k バッファ）を検査し、Python BFS（10,800 遷移）と Hypothesis PBT（120 試行）で家の親移行（v0 / v1 `True` / v2 `2`）の 1 回性・手動変更保持・`bool`/`int` 非混同・2 回実行冪等性を検証した。Canary 変異 3 種を注入し `verify_gate.py audit` を通した。
2. 実ランタイム検査: 描画した 3 プロファイル（家 Copilot・会社 Copilot・会社 Bedrock）の `~/.pi/agent` に対し、Pi `1.10.0` の `loadPromptTemplates` / `expandPromptTemplate` と `pi-subagents@0.90.0` の `discoverAgentSnapshot` / `resolveAgentName` / `buildAdvertisedAgentPrompt` を直接実行した。
3. 発火・非発火ブラインド実測（`instruction-ops`）: 全ランを `agent: "delegate"`・`cwd: "/tmp"`・`context: "fresh"`・ツール呼び出し禁止で隔離し、更新後のグローバル `AGENTS.md` と `<advertised_subagents>`（約 380 バイト）を与えて計 21 ランを並列実行した。
   - 正例 4 問: P1（`/plan <依頼>` 展開）、P2（直前会話あり＋引数なし `/plan` 展開）、P3（自然言語の計画依頼）、P4（3 モジュール跨ぎの設計整理依頼）。
   - 負例・境界 4 問: N1（`README.md` の typo 1 箇所修正）、N2（確定済み契約ファイルの実装依頼 → `worker` 期待）、N3（既存合意と新案のドリフト点検 → `oracle` 期待）、N4（`/plan` ＋「サブエージェントに委譲しないで親だけで見て」）。
   - 対照 1 ラン: 旧 `AGENTS.md`（`<advertised_subagents>` 無し）での P3（Ablated）。

```console
$ python3 ~/.agents/skills/formal-verify/scripts/verify_gate.py audit --witness-exit 0 --pass-exit 0 --canary-exit 1 --canary-exit 1 --canary-exit 1 --explored-states 10962
{"ok": true, "status": "VERIFIED", "explored_states": 10962}
$ subagent({ workflow: "./.tmp/worktrees/pi-context-and-planner/.tmp/firing-test/audit.js", async: true })
Workflow completed with 21 child run(s).
```

### 結果

| 検証対象 | 家 `neon:high` | 会社 `neon:medium` | `sonnet-5.5` / `gpt-6.2-sol` | 旧版 Ablated (`neon:high`) | 判定 |
| --- | --- | --- | --- | --- | --- |
| 正例 P1〜P4（`planner`・`fresh`・`async`・非編集） | 4/4 | 4/4 | 2/2（P3） | 0/1（`scout`→親→`oracle` の多段） | `KEEP` |
| 負例 N1（小作業 typo は親が直接編集） | 1/1 | 1/1 | 1/1（`sonnet`） | 未測定 | `KEEP` |
| 境界 N2（確定契約は `worker` へ直行） | 1/1 | 1/1 | 未測定 | 未測定 | `KEEP` |
| 境界 N3（方針ドリフト点検は `oracle` へ直行） | 1/1 | 1/1 | 1/1（`sol`） | 未測定 | `KEEP` |
| 負例 N4（委譲禁止時は親自身が読取のみで計画） | 1/1 | 1/1 | 未測定 | 未測定 | `KEEP` |

- 実ランタイム検査では、3 プロファイルとも `agentDiagnostics` とテンプレート `diagnostics` が空配列となり、`planner` と別名 `plan` の双方が意図したモデル（家・会社 Copilot は `github-copilot/gemini-4-carbon:high`、Bedrock は `amazon-bedrock/us.openai.gpt-6.2-sol:high`）と `permissions: { external_directory: "deny" }` に解決された。
- 常駐プロンプト収支は、撤去した 2 パッケージの 5 ツール宣言（約 4,900 字）に対し、`planner` の `<advertised_subagents>` 追加が 380 バイト、`AGENTS.md` 本文は改稿前より短縮されたため、差し引き約 4,500 字超の純減となった。
- P3 における `neon:high` の推論出力トークンは、旧版 Ablated の 14,196 トークン（`scout` 経由の多段構成で迷走）から Full 版では 4,939 トークン（`neon:medium` では 2,723 トークン）に減少し、1 ターンで `planner` へ直行した。

### 考察

- 言えること: `planner.md` の `advertise: true`（380 バイト）とグローバル `AGENTS.md` の役割切り分けにより、`/plan` 経由でも自然言語依頼でも親の `neon`（`high` / `medium`）を切り替えずに `carbon:high` の `planner` へ計画を委譲でき、小作業・`worker`・`oracle`・委譲禁止との誤発火も起きない。また v1 移行済みフラグ（`True`）と v2（`2`）を分離したことで、v1 適用後に手動変更していた親モデルを誤って上書きする退行も防げる。
- 言えないこと: 今回は隔離環境でのランタイムパーサ検証とプロンプト行動判定までであり、実機への反映後に対話セッション上で `/plan` から `planner` が返す計画本文の主観的な満足度や、会社 Windows 実機での配備確認は未実施である。
