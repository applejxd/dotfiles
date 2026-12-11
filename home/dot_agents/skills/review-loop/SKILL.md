---
name: review-loop
description: "レビュー→修正→再レビューを、累積の未解決 BLOCKER / MAJOR がゼロになるまで繰り返して（既定の上限 5 ラウンド。停滞・検証失敗・判断待ちでも止める）、変更やユーザ指定箇所の品質を収束させる。MINOR / NIT は残ることがある。「レビューして直して」「指摘が無くなるまで直して」「ループで改善して」「プロジェクト全体をレビューして修正して」「この差分を納得いくまで磨いて」と言われたときに使う。レビュー役はサブエージェントに任せ、実装役と分離する。1 回だけ見てほしい・指摘一覧だけ欲しい場合や、linter の機械的な修正だけで済む場合には使わない。"
allowed-tools: Read, Edit, Write, Bash, Grep, Glob
---

# review-loop

レビューと修正を分業させ、**未解決の BLOCKER・MAJOR が無くなるか、それ以上良くならなくなるまで**反復する（収束定義: [convergence.md](references/convergence.md)）。同じコンテキストで自作自演レビューをすると「直したつもり」を追認してしまうため、レビューは毎回独立したサブエージェント（`reviewer`）に任せ、修正は親が行う。

> `context: fork` は付けない（親自身がサブエージェントを起動して反復するため）。

## 使わない場面

- linter の機械的な指摘を直すだけ → 既存の linter / formatter を直接実行する
- 1 回だけ指摘一覧が欲しい → `reviewer` サブエージェント単体（脆弱性観点なら観点を明示して渡す）

## レビュー役の起動（pi）

```text
subagent({ agent: "reviewer", async: true, cwd: "<作業ツリー>",
           task: "<references/review-prompt.md を埋めた依頼文>",
           options: { timeoutMs: 900000, checkpointBeforeDeadlineMs: 120000 } })
```

- `reviewer` は読み取り専用で shell 不可・`watchdog_diff` も方針で deny のため、親が `git diff <base>` と未追跡ファイル一覧を `.tmp/review-loop/<run-id>/` のファイルへ書き出してパスを渡す（小規模なら依頼文へ貼ってもよい）。
- `async: true` で起動して応答を終え、完了通知で再開する（`sleep` やポーリングはしない）。
- `reviewer` が P0 / P1 / P2 で返した場合は、下の重大度表（BLOCKER / MAJOR / MINOR / NIT）へ分類し直す。テスト / lint 実行と修正は親が行う。

## 手順

### 1. スコープと比較基準 `<base>` を固定する

ユーザ指定が無ければ上から最初に見つかった対象を使う。

1. ユーザ指定のパス・機能・全体 → **現状レビュー**（`<base>` = 開始時 `HEAD`。対象ファイルの現在の内容全体を読む）
2. `git diff` / `git diff --staged` に出る変更 → **差分レビュー**（`<base>` = `HEAD`）
3. 作業ブランチが既定ブランチと異なる → **差分レビュー**（`<base>` = `git merge-base <既定ブランチ> HEAD`）

- **比較基準 `<base>` は初回に固定しループ中は変えない。** 差分は `git diff <base>`（未コミットを含む）＋ `git ls-files --others --exclude-standard` で取る（`git diff <base>...HEAD` は未コミットを含まないので使わない）。
- 変更 50 ファイル超や全体レビューはディレクトリ・レイヤ単位に分割し、1 ラウンド概ね 1500 行以内に抑える。
- 開始時に「対象・種別・`<base>`・収束条件（`references/convergence.md`）・上限: 5 ラウンド」を宣言する。

### 2. 作業ディレクトリを用意する

前回の記録を誤読しないよう実行ごとに専用ディレクトリを作る（`.tmp/` は作業ツリー内の使い捨て領域。最終レポートは会話に出す）。

```bash
RUN_ID="$(date +%Y%m%d-%H%M%S)"
mkdir -p "./.tmp/review-loop/${RUN_ID}"
```

記録は `round-<N>.md`・累積台帳 `ledger.md`・判定用 `rounds.jsonl`（形式: `references/convergence.md`）に分ける。

### 3. ラウンドを回す

1. **レビュー（`reviewer`）**: 対象パス・`<base>`・差分または現状ファイル・関係する `AGENTS.md` 規約・累積台帳 `ledger.md`・出力形式（[review-prompt.md](references/review-prompt.md)）を渡す。**前ラウンドの指摘を必ず渡し**、「修正した」「見送った」項目は作業ツリーで実解消を確認させる（再掲なしを解消の根拠にしない）。実装者の自己評価や修正意図は渡さない。
2. **分類と記録**: 指摘を重大度（`BLOCKER`: 破損・データ喪失・脆弱性 / `MAJOR`: 仕様漏れ・設計無理 / `MINOR`: 可読性・重複 / `NIT`: 好み）・`cause_class`・`introduced_by_fix` に分類し `round-<N>.md` と `rounds.jsonl` に記録する。
3. **修正（親）**: BLOCKER → MAJOR → MINOR の順に、**1 ラウンド 1 関心事**で直す。見送りは未解決のまま。「誤検知」「リスク受容」は根拠を記録したものだけ（リスク受容の BLOCKER / MAJOR はユーザ承認が必要）。修正した指摘は次の独立レビューまで「修正確認済み」にしない。
4. **検証（親）**: 変更範囲をカバーする最小のテスト / lint / ビルドを実行し、`round-<N>.md` に結果を残す。落ちたらそのラウンド内で直し、直せなければ止めて報告する。
5. **収束・step back 判定**:

   Windows では `python3` の代わりに `py -3` または `uv run --no-project python` を使う。

   ```bash
   python3 ~/.agents/skills/review-loop/scripts/converge.py check ./.tmp/review-loop/<run-id>/rounds.jsonl
   ```

   - `continue`: 次のラウンドへ
   - `converged`: 終了
   - `stepback`: パッチを当てず [stepback.md](references/stepback.md) の手順へ移る（原因クラス分類 → 転換案比較 → 決定ログ → 新 run-id で現状レビュー）
   - `stop`: 終了して報告（トリガー T1〜T7 の意味は `converge.py explain`）

### 4. 終了条件と報告

いずれかで終了し、**終了理由・ラウンド推移・修正内容・未解決/リスク受容・検証結果・残課題**を報告する。

- **収束**: [convergence.md](references/convergence.md) の 4 条件を満たす（累積未解決 BLOCKER/MAJOR ゼロ＋最終編集後の独立レビュー済み＋検証通過）
- **リスク受容で終了**: 未解決はないがリスク受容の BLOCKER/MAJOR が残る（「収束」と呼ばない）
- **上限到達 / 検証失敗 / 判断待ち / 2 回の step back でも未収束**: 止めて報告する。自動承認モードでも「判断待ち」は勝手に決めずに報告する

## 制約

- レビューと修正を同一コンテキストで兼ねない（必ず独立した `reviewer`）。
- ループ中はコミットしない（比較基準 `<base>` を固定するため。コミットはループ外でリポジトリの規約と承認ルールに従う）。
- 前ラウンドの指摘引き継ぎと検証を省かない。
