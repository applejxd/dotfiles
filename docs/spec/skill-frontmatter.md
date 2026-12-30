# スキルの frontmatter の方針

スキルの `SKILL.md` の先頭（frontmatter）に、どのフィールドを書くか、`allowed-tools` と `context: fork` をどう扱うかの、今の方針。
CLI ごとの解釈の違い、`allowed-tools` の書き方、fork の基準、スキルごとの宣言と、委譲の型の割り当てを置く。
調べた経緯と実測は 記録 F1・F2・F3、親をオーケストレーターに寄せる設計は CHG-0045。

## pi の解釈

スキルは `~/.agents/skills` に置き、pi が読む（`home/dot_agents/skills/`。2026-11 に、pi が読まない `~/.claude/skills` から移した）。
ローカルの主ハーネスは Pi に絞った（[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）が、スキルの frontmatter は、他の CLI でも読めるよう、公開の標準の形のまま保つ。自宅機での例外は [CLI の導入と管理](cli-management.md#家の機だけの-ai-cli) を参照。

| フィールド | pi |
| --- | --- |
| `name`・`description` | 使う |
| `disable-model-invocation` | 解釈されるが、このリポジトリでは使わない（全スキルを自動選択の対象にする） |
| `allowed-tools`・`context: fork`・`agent`・`background` | 読み捨てる（宣言としては残す。pi の権限は `pi-permission-policy.json` が決める） |
| `license`・`compatibility`・`metadata` | 受け取るだけ |

未知のフィールドは、エラーなしで無視される。

## `allowed-tools` の方針

- **許可を足す宣言**で、制限ではない。pi は読み捨てる（上の表）。他の CLI で読まれたときの安全のため、権限の正本（`pi-permission-policy.json`）に**足してよい**範囲を狭く書く。
  deny > ask > allow の順は、スキルの許可があっても変わらない（ask と deny は、そのまま効く）
- **一括の `Bash` を書かない**。許可するのは、そのスキル自身のスクリプトを、実際に呼ぶ形（`Bash(python3 ~/.agents/skills/<名前>/scripts/* )`）で
- **利用者の合意を取る操作は、許可に含めない**（例: 有料 API を呼びうる `marimo export html`、GitHub への書き込み）。確認が残る
- ファイルのツールは、本文が実際に使うものだけ。一部のファイルだけなら `Edit(AGENTS.md)` の形（新規作成も、この形の編集の許可で足りる）
- 本文のコマンドが `$SKILL_DIR` などの変数を使うと、許可の型に一致しない（照合は、書かれた文字列に対して行われる）。許可したいときは、`~/.agents/skills/<名前>/...` の形で書く
- `Task` は 2.1.63 で `Agent` に改名され、古い名前は別名として動く。古い版との互換のため、`Task` のまま
- 付けないもの: `github-operations`（書き込みは確認が本質）・`session-ops`・`python-migration`・`dotfiles-ops`。足す必要が出たらパターンの一致試験と合わせて足す
- 副作用の確認: 本文が書くスクリプトの呼び出しが、許可の型に一致するかは機械的に試験できる（2026-10-28 に実施）。Claude Code は撤去したので、実機での確認はしない。許可から外れた操作は、確認が 1 回増えるだけで、動作は変わらない

## `context: fork` の基準

`context: fork` は、**本文（`$ARGUMENTS` 置換後）を、会話を見ない子の依頼文として渡す**。子は質問できず、子を作れず、背景の子は使えるツールが狭く、確認も出せない。
次の**全部**を満たすスキルだけに付ける。

1. 引数だけで始められる（起動前の会話を材料にしない）
2. 利用者への質問・承認・合意が要らない
3. サブエージェントや他のスキルを呼ばない
4. 子が確認なしでできる操作だけ（確認が要る操作・課金・外部への書き込みが無い）
5. 結果が要約で足りる（途中経過を利用者が見たいわけではない）

付ける場合の `agent` は、役割名（`general-purpose` など。省略は `general-purpose`）。編集と実行がある作業は、前景で待つ（`background: false`）。背景の子は使えるツールが狭く、編集が会話の巻き戻しの外になるため。

## スキルごとの宣言

| スキル | `context: fork` | 理由 | `allowed-tools` |
| --- | --- | --- | --- |
| `instruction-ops`・`review-loop`・`github-operations`・`ipynb-to-marimo-pages` | なし | 質問・承認・会話履歴・子の使用のどれかが本質 | 下の表 |
| `arxiv-paper-ja`・`slide-studio`・`video-studio`・`readme-writer`・`imozuru`・`sdd-docs` | なし | 子を使う・質問や承認が要る・会話の文脈が材料 | 下の表 |
| `dotfiles-ops` | なし | リポジトリ内の編集・権限方針・委譲契約の参照 | なし |
| `python-migration` | なし | 依存と toolkit の版の判断・実機検証が必要 | なし |
| `experiment-runner` | なし | ベンチマークの仮説・採否は会話が材料。離席中モードでは親が起動・停止・復帰を監督する | 下の表 |
| `session-ops` | なし | 引き継ぎ・摩擦分析の結果を親が使う。引き継ぎの読み取り範囲は cwd のリポジトリに固定 | なし |
| `multi-lens-brainstorm` | なし | 親がブリーフを作り、T3 Code / `pi-subagents` の子の案を統合 | なし |
| `math-studio` | なし | 数学・数理物理の読解・研究・選択的 Lean 4 検証・PDF 執筆（会話文脈と長期ワークスペースを扱い、重要成果物では任意で独立査読を子へ委譲） | なし |

`allowed-tools` を持つスキル:

| スキル | 内容 |
| --- | --- |
| `experiment-runner` | ファイル操作と、離席中モードの `away_guard.py`（`python3`・`uv run --no-project python`）・`timeout`。`exp.py` は宣言に足さない |
| `sdd-docs` | 自分のスクリプト（Windows の `py -3` を含む）・`git mv`・`git check-ignore` |
| `instruction-ops` | ファイル操作と `uv run pre-commit run --files` |
| `ipynb-to-marimo-pages` | 自分のスクリプト・`uv run marimo check`・`convert`・`ruff`・`pre-commit`（`export html` は含めない） |
| `review-loop` | 変更なし。テストの実行（対象リポジトリ依存）や `$SKILL_DIR` の変数を使うコマンドが、パターンに落とせないため（`slide-studio`・`video-studio` は `allowed-tools` なし） |

## 委譲の型（親をオーケストレーターに寄せる設計。案）

親は、利用者との対話・判断・委譲・承認・ToDo の管理に専念し、実作業は子へ任せる、という方向（利用者の方針、2026-10-28）。
スキルは、**工程**に分け、対話の工程は親、実行の工程は自己完結の依頼文で子に渡す。**型はスキルの排他的な分類ではなく、工程ごとの組み合わせ**で、割り当ては案。
実装の前に、各スキルを工程表（親の判断 → 子の成果物 → 役割・操作 → 次へ進む条件）へ展開して、実行する者の空白を探す（CHG-0045 の段 5。`review` の指摘）。
承認に結び付いた限定操作（`git commit`・GitHub への書き込み）は、子に実行する役割が無いので、親が実行する例外にする。

| 型 | 親の仕事 | 子の仕事 | スキル |
| --- | --- | --- | --- |
| A 丸ごと委譲 | 依頼文を渡して結果を受ける | 全部 | `session-ops` の摩擦分類（生ログではなく集計結果を渡す） |
| B 合意だけ親 | 費用・範囲などの合意を取る | 実行（合意は引数で受ける） | `ipynb-to-marimo-pages`・`python-migration` の実行の段 |
| C 文脈を渡して書かせる | 会話の決定事項を要約して依頼文に入れる | 文書・差分を作る | `sdd-docs`・`instruction-ops` の追記提案 |
| D 対話そのもの | 質問・承認 | 重い読み物・草稿・試験 | `instruction-ops` の新規作成・`github-operations`・`dotfiles-ops` |
| E 自分が指揮役 | 子の管理（再開・停止・利用者の復帰を扱う長寿命の制御を含む） | 翻訳・レビュー・検索・取得・独立した案出しなど | `arxiv-paper-ja`・`review-loop`・`experiment-runner` の離席中モード・`slide-studio`・`imozuru`・`multi-lens-brainstorm`（T3 Code / `pi-subagents`） |

例（工程への展開）: `instruction-ops` のスキル作成は D（聞き取り）→ C（草稿）→ E（比較試験の管理）→ C（修正）。`github-operations` は D（対象・意図の確認）→ 子（現状調査・本文の準備）→ 親側の承認つき操作 → 子（読み戻し）。

## 手動起動（`disable-model-invocation`）

配布する全スキルは、スキル名を覚えなくても自然文の依頼だけで自動選択されるよう、`disable-model-invocation: true` を付けない（2026-12-10。利用者の決定。2026-11-18 の [監査](../research/agents/harness-optimization-audit-2026-11.md) で一時的に手動起動へ分けていた 9 本 `conference-video`・`slide-studio`・`ipynb-to-marimo-pages`・`arxiv-paper-ja`・`cuda-version-migration`・`uv-migration`・`readme-writer`・`fix`・`agents-md` を、すべて自動選択へ戻した）。

- **理由**: スキル名を毎回記憶して `/skill:<名前>` を打つ手間のほうが、固定プロンプトの節約量（全体の 1% 未満）より大きいため。明示強制したいときは引き続き `/skill:<名前>` でも呼べる。
- **skill-lab からの複製**（`arxiv-paper-ja`・`experiment-runner`・`readme-writer`・`sdd-docs`・`slide-studio`・`video-studio`）も、上流の frontmatter を無改変のまま取り込む（`scripts/sync_skill_lab.py` による `disable-model-invocation` の注入は廃止した）。
- **Orca が入れたスキル 3 本**（`computer-use`・`orca-cli`・`orchestration`）は、引き続き設定 `skills` の `!名前` で除外する（`modify_pi_stock_settings.py.tmpl` が毎回そろえる。戻すときは `+skills/<名前>`）。`!名前` が自動検出した `~/.agents/skills/` のスキルに効くことは、pi 1.5.0 のソース（`package-manager.js`）の読解に加えて、`DefaultResourceLoader` を一時の `HOME` で実行して確かめた（2026-11-18。`skills: ["!computer-use", …]` で 3 本が読み込まれず、他は残る。`+skills/<名前>` は並びによらず復帰させ、`+<名前>`（`skills/` なし）は復帰させない）。配備した実機の起動は未確認。

## pi 向けの書き直し（2026-11-10〜11）

自作基盤の凍結（ADR-0030）のあと、skill を pi の運用に合わせた。

- **置き場**: 自作 skill は `home/dot_agents/skills/`（配備先 `~/.agents/skills/`）に置く（以前は `home/dot_claude/skills/`）。`~/.agents/skills` の読み取りと、`python3 ~/.agents/skills/…/*.py` の実行（`-c`・`-m` を除く。読み取り扱い）は、確認なしにしてある。`uv run`・`node` などは、作業ツリー外のパスだと確認になりうる（[権限の方針](agent-config-generation.md)）。
  - **repo 専用の skill と区別する**: このリポジトリの編集・運用専用の [dotfiles-ops](../../.agents/skills/dotfiles-ops/SKILL.md) は `.agents/skills/` に置き、配備しない。どの repo でも使う `session-ops`・`instruction-ops`・`python-migration`・`experiment-runner`・`math-studio` は `home/dot_agents/skills/` に置く。
- **パスの書き方**: `${CLAUDE_SKILL_DIR}` は展開されないので、`~/.agents/skills/<名前>/references/…` の形で書く。
- **子の呼び方**: `review-loop` と `experiment-runner` の在席中モードは、`reviewer`（`pi-subagents` の組み込み）に合わせた。実機での動作は未確認。
- **共通指示への移管**: コミットの書式・差分確認は `agent-instructions-stock.md`、Tailscale の公開手順は自宅機だけの `agent-instructions-home.md` に置く。廃止した配布スキルは `.chezmoiremove` で片付ける。予備 Claude Code 用の独立した `commit` は残す。
- **repo 内の委譲**: worktree の運用フローは [AGENTS.md](../../AGENTS.md#ai-worktree-の運用)、契約は [dotfiles-ops の参照資料](../../.agents/skills/dotfiles-ops/references/worker-contract.md)。
- **`github-operations`**: 本文・変更項目を会話に示してから、そのまま `gh` を実行する。承認は権限の確認（変更系の `gh` は ask）に任せ、会話では聞き直さない（承認が 2 回になるため。確認の画面には `--body-file` の本文が出ないので、本文は先に示す）。変更系が確認なしで通る環境と分かっているときだけ、会話で承認を得る。破壊的操作は、利用者が会話で明示したときだけ。
- **`agent-workflow`**: 自作基盤前提のスキルで、撤去した。
- **`python-migration`**: 依存移行の検査は `python3`（`uv run` は確認が出ることがある）。CUDA 拡張の由来確認は対象プロジェクトの Python 環境で実行する。

## `review-loop` の入口バンドラーと停止設計

`reviewer` 子エージェントは読み取り専用で shell・`watchdog_diff` 不可のため、標準ライブラリだけの `scripts/bundle.py` が入口（差分 `base.patch`・前ラウンドからの増分 `delta.patch`・未追跡一覧 `untracked.txt`・検証ログ `verify.log`）を梱包し、一時 Git index で計算した作業ツリーの `tree_hash` で候補版を封印する。
合格条件は `bundle.py verify-seal` が `ok: true`（作業ツリーの版一致と検証 pass 記録を機械照合）であり、かつその封印版に対する独立レビューで `state.md` の未解決 `P0 / P1` が 0・直近 `Merge verdict` が承認であること。
2 周目以降は修正検証モード（前回 `P0 / P1` 解消・回帰・残件有効性の 3 点のみ確認、新規 `P2` 禁止）とし、同一指摘の 2 連続未解消・修正起因回帰の 2 連続・上限到達（既定 4 ラウンド）の 3 サインで立ち止まって設計見直しまたはリスク受容を利用者へ仰ぐ。
旧来の出口判定スクリプト `scripts/converge.py` と `references/` 3 本（`convergence.md`・`review-prompt.md`・`stepback.md`）は撤去した（プロンプトテンプレート `/stepback` は維持）。
試験: `test/test_review_converge.py`（3 OS CI ワークフロー非変更のためファイル名維持）。

## `experiment-runner`

`~/.agents/skills/experiment-runner/` に配備する。在席中のベンチマーク改善と、明示依頼時のみ使う [離席中の worktree 運転](away-shift.md) を分ける。在席中モードでは標準ライブラリだけの CLI `scripts/exp.py` が、次を持つ。

- `run`: seed ごとに実行し、ledger（`.exp/ledger.jsonl`）へ 1 回 1 行で追記（失敗も記録。commit・dirty・差分のハッシュつき）
- `compare`: 差の 95% ブートストラップ区間・Cohen's d・Mann–Whitney の p 値。n < 5 の群があれば「判断できない」
- 検証用の分割の予算（`max_runs`）・排他ロック（`resources.lock`）。設定は `.agents/config/experiments.json`（[スキーマ](../../home/dot_agents/skills/experiment-runner/references/config.md)）
- pi では共通の `commandEffects` と `~/.agents/skills/` の外部読み取り許可が適用され、`exp.py` の個別許可は追加しない。
