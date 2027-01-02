---
name: sdd-docs
description: "SDD の docs（docs/change/・ADR・docs/research/・docs/spec/・索引）を作成・更新する（案件の終了を含む）。「ADR を作って」「案件を閉じて」「SDD の docs の書式を直して」などの依頼や、`/sdd-docs` 単発で使う。指示なしでは差分を反映し、docs 構成が無ければ作らずに尋ねる。README（readme-writer）、一般の文章の書式直し、セッションの復帰・引き継ぎや過去ログの調査には使わない。"
allowed-tools: Read, Edit, Write, Glob, Grep, Bash(python3 ~/.agents/skills/sdd-docs/scripts/*), Bash(py -3 -X utf8 ~/.agents/skills/sdd-docs/scripts/*), Bash(git mv *), Bash(git check-ignore *)
---

# sdd-docs スキル

セッションを跨いで残す知識を `docs/` へ移す。

> 文脈を失いかけているなら、先に今の文脈を引き継げる形で残す（ここは人が判断して `docs/` へ書く作業）。
> 復帰が必要なら、環境の指示と利用可能な手段を確かめ、標準の再開機能を優先する。
> pi で過去の判断の要約が必要なら、導入済みの場合に限り `session-ops` を使う。
> 生のセッションログは直接読まない。手段や根拠が足りなければ利用者に確認し、復帰後に共有すべき判断だけを文書化する。

| 相 | 対象 | いつ |
| --- | --- | --- |
| A2 | `docs/change/` の案件 | 共有すべき知識が生まれたとき |
| B | `docs/research/` `docs/adr/` `docs/spec/` と索引 | 任意。落ち着いたとき |

## 範囲を決める

- **頼まれたことだけをやる。** 「ADR を作って」なら ADR と `docs/adr/index.md` だけ
- **コミットの依頼は A2 を含む。** commit スキルの「コミット前の docs 反映」では関わる案件を更新し、B は書かない
- **読み取り専用の作業中は書かない**（レビューや「現状を教えて」）
- **指示なし（`/sdd-docs` 単発）** は `references/no-argument-mode.md` を読み、`docs_state.py status` で状態を調べてから動く

## 始める前に

前提の構成は `docs/index.md` と `docs/{change,adr,research,spec}/index.md`。

- **カテゴリ索引が 1 つも無い（`absent`）:** 作らず、状態と作る案を示して尋ねる（具体的な依頼でも指示なしでも同じ）。合意までは何も書かない（下の控えも取らない）
- **一部だけ在る（`partial`）:** 指示なしでは不足する索引だけ補う。具体的な依頼では、不足が 1 つでもあれば書く前に尋ねる

各 `index.md` 冒頭の規約と、対象のリポジトリの検証の表（`AGENTS.md` など）があれば、そちらを優先する。

書き込む前に、参照の切れの控えを取る（「仕上げ」で比べる）。

```bash
python3 ~/.agents/skills/sdd-docs/scripts/check_refs.py --save
```

- 控えは `.tmp/refs-before.txt`。commit しない
- `git check-ignore -q .tmp/refs-before.txt` で無視されないなら、リポジトリ外のパスを `--save` と `--baseline` の両方に渡す
- スクリプトは `python3 <パス>` の形でそのまま呼ぶ（変数・`uv run`・リダイレクトを使わない）。置き場所が違えばパスを読み替える。Windows は `py -3 -X utf8`

## 書く原則

- 書く前に [共通の Markdown ガイド](references/markdown-common.md) と [SDD 文書の書式](references/markdown-style.md) を読む
- 既存の文書は触る節だけ直す。一括で書き直さない
- 独自の呼称・略号は初出で 1 行説明する。表の「理由」欄を参照で埋めない
- 最初に一致した行き先で打ち切らない（1 つの結果が `research/` と案件の両方に要ることは多い）
- 未検証を不合格扱いしない。期待を確認済み扱いしない

## A2: 案件（`docs/change/`）の更新

案件は**現在の総合判断の正本**。起票・更新・終了のどれでも、節の配置と終了結果の書き方は `references/change-template.md` に従う。

1. 該当する案件を探す。無ければ雛形で起こして索引へ載せる
2. 候補比較（一覧表と、候補ごとの根拠・反証・未検証点）を更新する。扱いが変わったら理由も書く
3. 「要約」「現在地」「未解決点」を書き換える。保留には**再開条件**を必ず書く
4. 決定や方針が変わったら「重要な更新」へ 1 行足す。実測したら「実装・検証」へコマンドと結果を書く

**見送りを消さない。** 「なぜ採らなかったか」が無いと同じ検討をやり直す。

### 案件を終了するとき

1. 状態は既定値（`Exploring` / `Planned` / `In progress` / `Done` / `Paused` / `Abandoned`）そのまま書く。補足を付けると `lint_docs.py` が落とすので「終了結果」へ書く
2. 「終了結果」に、採用したもの・撤回や見送りと理由・反映先・移管した未完事項と移管先（無ければ「未起票」）を書く
3. 冒頭に「当時の記録。現在の仕様は `spec/...`」の注記を置く。食い違う本文は消さずに時点を添え、「終了結果」へ案内する
4. `git mv` で `docs/change/closed/` へ移し、相対リンクを 1 段深くする（`../` → `../../`）
5. 索引の行を「終了」へ移してリンクを `closed/` 付きにし、他ファイルの `see docs/change/NNNN-...` も `closed/` 付きへ直す

## B: 文書化

ADR・実測記録・仕様・索引のどれを書くときも、先に `references/docs-rules.md` を読む。

- `docs/adr/`: 設計判断。`references/adr-template.md` を使い、番号は最大値 + 1
- `docs/research/`: 実測の記録。過去の観測を書き換えない・消さない。雛形は `references/research-template.md`
- 図・画像・評価プロットが中心の実測は、`references/research-report.html.tpl` の HTML でもよい
- `docs/spec/`: 現在の動作と、操作・判断・復旧の契約。操作判断に要る値（上限など）・境界・理由は本文に書き、それ以外は原則として正本へリンクする
- 索引: 文書を足したら、その category の `index.md` の一覧に載せる

## 子エージェントに分担させるとき

担当する文書が重ならないように分け、`references/delegation.md` に従う。

## 仕上げ

```bash
python3 ~/.agents/skills/sdd-docs/scripts/lint_docs.py --docs docs
python3 ~/.agents/skills/sdd-docs/scripts/check_refs.py --baseline
```

対象のリポジトリの検査や pre-commit も回し、出力を根拠として示す。実行していないチェックの結果を書かない。

## やってはいけないこと

- `research/` の過去の節を書き換える・消す
- 終了した案件を削除する（`closed/` へ移す）
- 未検証を不合格として書く／期待を確認済みとして書く
- 子エージェントに本体の作業ツリーの `docs/` を直接書かせる・索引を書かせる
- 前提の構成が無いリポジトリで、尋ねずに `docs/` の構成を作る（指示なしのときも。指示なしの `partial` で不足する索引を補うのは除く）
- 確かめていないことを推測で書く（空のカテゴリは空のままにする）
- 指示なしのときに、書いたものをコミットする
- 文脈が逼迫しているのに、文脈の退避より先にここへ着手する
