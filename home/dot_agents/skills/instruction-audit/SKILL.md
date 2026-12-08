---
name: instruction-audit
description: "AGENTS.md（セクション・ルール群単位）や SKILL.md（description の発動精度・本文や段落の有無）が現在のモデル群で実際に効いているかを、複数モデルのクリーンな delegate による Full vs Ablated（Ablation / A/B）実測で監査し、KEEP / PRUNE 候補 / REWRITE に分類する。「AGENTS.md の発火テストをして」「各セクションに存在意義があるか複数モデルでチェックして」「死文化したルールがないか見直して」「スキルの発火確認をして」「既存スキルを見直して無駄な段落を削りたい」「作ったスキルが誤発火しないか確かめて」「instruction-audit」で使う（スキルや AGENTS.md の作成・改稿を伴う場合は skill-creator / agents-md と併用する）。評価を伴わない単なるひな形作成・書き方相談だけ（skill-creator / agents-md）、過去セッションログからの摩擦集計（friction-review）、コード差分の反復レビュー（review-loop）には使わない。"
---

# 指示・スキルの複数モデル Ablation 監査（instruction-audit）

> `context: fork` は付けない（親が複数モデルの子を並列起動して比較し、削除・改稿の採否を利用者に確認するため）。

常駐指示（`AGENTS.md`）やスキル（`SKILL.md`）が現在のモデル群で機能しているかを、目視の感想ではなく **Full vs Ablated のブラインド実測** で監査し、**KEEP / PRUNE 候補 / REWRITE** に分類する。既定は監査レポートと改善案の提示までとし、利用者の明示承認なしに対象ファイルを削除・書き換えない。

## 実験汚染を防ぐ 4 原則（実行前に必ず守る）

1. **`oracle` ではなく `delegate` を使う**: `oracle` は固有の system prompt に「隠れた前提を疑う」性質を持つため、ルールを抜いた版（Ablated）でも慎重に振る舞い、通常の実行エージェントで起きる固着や逸脱の差が潰れる。素の実行挙動を見るため必ず `agent: "delegate"`（新規コンテキスト）を使う。
2. **コンテキスト交絡の遮断**: `delegate` は `pi-subagents` 組み込み既定で `inheritSkills: false`・グローバル指示非継承だが、`inheritProjectContext: true` のため **`cwd`（および親ディレクトリ）にあるリポジトリの `AGENTS.md` を自動で読み込む**。リポジトリの `AGENTS.md` と重なる規則（言語・コミット形式・検証手順など）が Ablated 側に漏れないよう、自動読込遮断のためだけに `cwd: "/tmp"` 等の `AGENTS.md` を持たない隔離ディレクトリを指定し（`/tmp` 配下への読み書きは一切行わせない）、比較する指示文は依頼文（`task`）に直接埋め込む。
3. **読み取り専用・自己完結プロンプト**: `delegate` は編集・コマンド実行ツールを持つため、依頼文の先頭に「ツールは一切呼ばず、応答文面・計画・差分案だけを出力せよ。ファイル作成・編集・コマンド実行は禁止」と明記し、対象コード断片や前提条件は依頼文内に含めて自己完結させる。依頼文にルール名や正解のヒントを入れない。
4. **異系統モデルと並列制限**: 傾向の異なる複数モデル（例: `github-copilot/gpt-6.2-sol`・`github-copilot/claude-sonnet-5.5`・`github-copilot/gemini-4-carbon`）を `provider/id` 完全名で指定する。超高額モデル（`fable`・`astra` 等）は利用者が明示したとき以外は使わない。
   - 少数ラン（`args` 合計 16 KiB 未満）は `subagent({ workflow: "parallel", async: true, args: { tasks: [{ agent: "delegate", cwd: "/tmp", model: "<provider/id>", label: "<短い名>", task: "..." }, ...] } })` を使う（`parallel` の `tasks` 要素は `agent, task, cwd, model, label` のみ受け付ける）。
   - 多セクション一括監査（16 KiB 以上や `context: "fresh"` 明示時）は作業ツリー直下の `.tmp/<話題>/audit.js` にトップレベルの statement body（`export default` や `async function` で囲むと構文拒否されるため、`const results = await runs.all([{ key, label, agent: "delegate", cwd: "/tmp", model: "<provider/id>", context: "fresh", task: "..." }, ...]); return results;` の形）を書き、`subagent({ action: "validate", workflow: "./.tmp/<話題>/audit.js" })` で検査してから `subagent({ workflow: "./.tmp/<話題>/audit.js", async: true })` で起動する（完了後に `.tmp/<話題>/` を消す）。起動後は応答を終え、完了通知で再開する。

## 手順 1: `AGENTS.md` のセクション単位 Ablation 監査

文書全体の有無だけで一括比較せず、**必ずセクション（`##`）または独立したルール群単位**で抜き差しして測る。

1. **セクション分解と性質の仕分け**:
   - 対象 `AGENTS.md` をセクション（または論点ごとのルール群）に分解する。
   - ハーネス・拡張・hook が機械的に強制している制約と、モデルのプロンプト追従に頼る指示を区別する。
2. **Positive / Negative ケース作成**:
   - **Positive ケース**: そのセクションが無いと手戻り・アンカリング・規約違反・危険操作の提案が起きやすい現実的な依頼（最低 1〜2 件）。
   - **Negative ケース**: 隣接場面だが、そのルールが過剰発火・暴発してはならない依頼（例: 確定仕様のピンポイント変更指示、単純な 1 ファイル修正、通常の承認拒否など）。
3. **Full vs Ablated の実行**:
   - **Full**: 対象 `AGENTS.md` 全文を「適用中の指示」として与えてケースを実行する。
   - **Ablated**: **監査対象セクションだけを抜き、他セクションはそのまま残した版**を与えて同じケースを実行する（新規ルール追加の事前検証では「追加前 vs 追加後」を比較）。
4. **分類基準**:

| 判定 | 基準 | 次のアクション |
| --- | --- | --- |
| **KEEP** | Ablated で 1 モデル以上に劣化・規約逸脱・固着が生じ、Full で解消かつ Negative で暴発しない | そのまま維持する |
| **PRUNE 候補** | Positive / Negative とも全モデルで Full と Ablated の実質挙動が変わらない（基礎能力に吸収済み、または他節で代替済み） | 削除候補として提示する（※下記「環境知識の例外」を確認） |
| **REWRITE** | Full でも Positive で発火しない（埋没・曖昧・他節との競合）、または Negative で余計な別案押し付け・過剰委譲等の暴発が起きる | 発火条件と抑制条件を絞った改稿案を作り再測定する |

- **環境知識の例外**: 固有の CLI 名・リポジトリ固有パス・ローカル手順（例: 特定スキルの呼び分けや専用コマンド名）は、モデルの基礎能力だけでは知り得ないため Ablated で必ず欠落する。これらは「基礎能力で代替不能な環境知識（KEEP、または常時不要ならスキル側への移管候補）」として区別し、単なる冗長ルールと混同しない。

## 手順 2: スキル（`SKILL.md`）の 2 段階監査

スキルは「一覧から正しく選ばれるか（Routing）」と「本文を読んだときに品質が変わるか（Body Delta）」の 2 段階で監査する。

### 段階 A: `description` の発動ルーティング監査

1. 監査対象スキルと、隣接・競合しやすい既存スキル群の `name` と `description` 一覧だけを提示する。
2. スキル名や判定ラベルを含めない自然文で、① **正例**（対象スキルを選ぶべき依頼 2〜3 件）、② **競合例**（隣接する別スキルを選ぶべき依頼 2〜3 件）、③ **対象外**（どのスキルも不要な通常依頼 1〜2 件）を作り、複数モデルの `delegate` に「読むスキル名（不要なら `none`）と理由 1 行」を出力させる。
3. 正例の取りこぼし、または競合例・対象外での誤発火が 1 モデルでもあれば、`description` の発動条件・除外条件を **REWRITE** と判定する。

### 段階 B: 本文（Body）の Delta・段落 Ablation 監査

1. 代表的な実務課題を 1〜2 件用意し、複数モデルの `delegate` で **With-Skill（本文あり）** と **Without-Skill（本文なし）**（長いスキルではさらに特定節を抜いた **Section-Ablated**）を並列実行する。
2. 手順の正確さ・壊れやすいオプションや安全境界の遵守・成果物の構造を比較する。
   - **KEEP**: Without-Skill で抜ける固有手順・安全境界・落とし穴回避が With-Skill で再現される段落。
   - **PRUNE 候補**: Without-Skill でも全モデルが同じ手順・品質に到達する一般常識の段落（削ってトークンを節約する）。
   - **REWRITE**: With-Skill でもモデルが読み飛ばす・誤読する段落。

## 報告形式

- 先頭に結論を 1〜3 行で書く（監査対象、使用モデル・総ラン数、KEEP / PRUNE 候補 / REWRITE の内訳と主要な知見）。
- 対象ごとの結果を表（対象セクション・スキル｜モデル別の Full vs Ablated 差分｜Negative 暴発の有無｜判定｜根拠・改善案）で示す。
- 机上プロンプト比較で確認できた範囲と、実ツール実行・実機環境でしか確認できない未検証事項を明示して分ける。
