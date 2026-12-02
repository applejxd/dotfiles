# サブエージェントは常設指示で授権し、条件を満たす実装は 1 件でも委譲する

- **ステータス**: Accepted
- **日付**: 2026-11-26（2026-11-11 の常設授権決定を統合、2026-12-01 実行上限を現実的な安全弁へ部分改定）
- **決定者**: applejxd
- **結論**: 子エージェント（`pi-subagents`）の起動は `~/.pi/agent/AGENTS.md` の常設指示で授権し、実行上限は暴走時の安全弁として現実的な値に絞った上で、安全は外側の権限機構で担保する。実装・調査の委譲は並列件数ではなく、範囲・合格条件の明確さと引き継ぎ利点で 1 件から判断する。

> **部分改定（2026-12-01）**: 2026-11-10 当初の上限撤廃（`maxActiveAsyncRunsPerSession: 0`・`maxSubagentDepth: 8`・`maxSubagentSpawnsPerRun: 10000`・`globalConcurrencyLimit: 1000`・`parallel: { maxTasks: 64, concurrency: 16 }`）は暴走時の歯止めが弱いため、現実的な安全弁（`maxActiveAsyncRunsPerSession: 6`・`maxSubagentDepth: 2`・`maxSubagentSpawnsPerRun: 64`・`globalConcurrencyLimit: 12`・`parallel: { maxTasks: 16, concurrency: 6 }`、`maxSubagentSpawnsPerSession: 0` は長時間の単一セッションを止めないため維持）へ縮小した。旧既定値セットのままの既存機は `chezmoi apply` で新既定へ自動移行し、それ以外の利用者指定は保持する（意図的に旧既定値そのものを選んだ場合は `apply` のたびに新既定へ戻る制約がある）。常設指示による授権・1 件からの委譲判断・外側権限による安全担保の原則は変更しない。

## 統合元の旧 ADR

| 旧 ADR | 日付 | 元の決定 | 統合後の扱い |
| --- | --- | --- | --- |
| ADR-0033 | 2026-11-11 | 常設指示で子起動を授権し、数上限撤廃と外側権限で安全担保する（旧 Proposed） | ADR-0043 の Accepted 方針と一体運用のため本 ADR へ統合 |
| ADR-0043 | 2026-11-26 | 実装・調査の委譲条件を 1 件から判断する形へ改定する | 本 ADR の現行規則として維持 |

## コンテキスト

- 背景: `pi-subagents` は利用者の明示指示が無いと子を起動せず、既定の起動数・深さ上限が並列調査や独立監査の妨げになっていた。
- 問題: 当初（旧 ADR-0033）は独立実装 2 件以上を委譲条件としていたが、`feature-orchestration` は単独実装も対象であり条件が食い違っていた。
- 制約: 衝突する機能を複数エージェントへ分けると成功率が下がる報告（[CooperBench](https://arxiv.org/abs/2601.13295)、2026-01）があり、並列化は編集範囲と前提が固まった独立作業に限る必要がある。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 常設指示で授権＋作業の切り出しと利点で 1 件から判断 | 標準機能だけで維持コードが無く、単独・並列を使い分けられる | 起動判断と再検証を親が担う | 採用 |
| 2. 毎回利用者が明示指示する | 意図しない起動が無い | 調査や独立監査が都度依頼なしに回らない | 却下 |
| 3. 拡張・hook で子起動を強制する | 起動漏れが無い | 自作保守費が増え [ADR-0031](0031-evaluate-existing-extensions-first.md) に反する | 却下 |
| 4. 独立 2 件以上だけ委譲する | 条件が単純 | 有益な単独委譲（探索分離・実装と監査の分離）を逃す | 却下 |

## 決定事項

選択肢 1 を採用する。自宅・会社共通の常設指示（`home/.chezmoitemplates/agent-instructions-stock.md`）で運用する。

### 1. 委譲と監査の条件

- 単独実装: 目的・編集範囲・禁止事項・合格条件が固まった非小規模実装は、引き継ぎと再検証の利点が上回るなら 1 件でも `worker` へ委譲する。数分で済む修正や設計対話が残る作業は親が担当する。
- 並列実装: 担当範囲が重ならず前提とインターフェースが確定した作業だけを、1 worktree 1 書き手で並列起動する。
- 調査と意見: 横断調査は `scout`、複数一次資料の照合は `researcher`、設計判断の二番目の意見は `oracle` へ任せる。長い検証は `bg_run` を使う。
- 独立監査: 挙動・設計・互換性・権限・安全に影響する変更は、数行でもコミット前に新しいコンテキストの読み取り専用 `reviewer` に監査させる。親は子の自己申告を信じず同じ検査を再実行する。
- 禁止の優先: 利用者が委譲を禁止した範囲では起動しない。独立監査が必須の規則とぶつかる場合は未監査のままコミットせず報告する。

### 2. 実行上限と安全境界

- 実行上限: `home/dot_pi/agent/extensions/subagent/modify_config.json.py.tmpl` で現実的な安全弁（`maxActiveAsyncRunsPerSession: 6`・`maxSubagentDepth: 2`・`maxSubagentSpawnsPerRun: 64`・`globalConcurrencyLimit: 12`・`parallel: { maxTasks: 16, concurrency: 6 }`）を既定とし、1 セッション全体の長作業を止めないよう `maxSubagentSpawnsPerSession: 0` は維持する。旧既定値セット（初期の `4`・`1`・`32` および 2026-11-10 の `0`・`8`・`10000`・`1000`・`parallel` の `64`・`16`）のままなら `apply` で新既定へ自動移行し、それ以外の利用者による上書きは保持する（旧既定値そのものを意図して選ぶことはできない）。
- 安全境界: 子の agent 定義に `external_directory: deny` を置き、作業ツリー外へのアクセスを確認なしに即拒否する（[frontmatter 実測](../research/agents/subagent-permission-frontmatter-2026-11.md)・[Windows / WSL T0 境界実測](../research/agents/subagent-safety-boundary-t0-2026-12.md)）。承認必須操作（`push`・`chezmoi apply`・秘密扱い）は子に任せない。
- 役割とモデル: 監査・設計助言役（`reviewer`・`oracle`・`evidence-auditor`）は実装役と別系統モデルを割り当てる（詳細プロファイルは [pi の設定仕様](../spec/agent-config-generation.md)）。

## 決定の確認方法

- [x] 自宅用・会社用の描画に同じ常設委譲ルールが含まれることを試験で固定する（`test/test_pi_stock_config.py`）
- [x] `subagent/config.json` の上限設定と利用者値保持を試験で固定する（`test/test_pi_subagents_config.py`）
- [x] 子の `external_directory: deny` が作業ツリー外アクセスを即拒否することを実測済み
- [ ] 1〜2 週間、委譲条件に適合する案件の起動実績・手戻り件数・所要時間・権限失敗を観測し、必要なら起動条件の閾値を見直す（未観測）

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 標準設定と常設指示だけで並列調査・単独委譲・独立監査を自律運用できる |
| 悪い結果 | 複数並列時の調整は親の判断に依存し、旧既定値そのものを意図して固定したい場合は `apply` で新既定へ戻る |
| 中立 | 起動頻度や手戻りが悪化した場合は常設指示の除外条件と並列上限を調整する |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 既存拡張 `pi-subagents` の標準設定のみで実現する根拠
- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): 実装・独立監査に続く `ai/*` PR 自動統合パイプライン
