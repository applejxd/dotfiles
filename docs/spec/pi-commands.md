# pi のスラッシュコマンドの早見

pi で、**いま実在する**スラッシュコマンドの早見。撤去した自作ハーネス（`pis`）だけにあったコマンド（`/agents`・`/bypass`・`/orchestrate`・`/pending`・`/board`・`/worktrees`・`/work`・`/delegate-stats`）は、無い。

- 確認の日と版: 2026-11-15。pi 1.5.2（`test/test_pi_commands_doc.py` の 6 件が、この版で全て通った。skip なし）、package の版は `home/.chezmoitemplates/pi-stock-packages`（2026-11-30 に差し替えた `pi-workspace-history@0.5.3` 分は tarball 精査で確認済み、実機導入後のテスト照合は未確認）。
- 実機で見るには、pi の入力欄で `/` を打つ（補完に出る）。
- **この表は試験で実物と突き合わせる**（`test/test_pi_commands_doc.py`。pi と package が入った機でだけ回る）。pi か package を更新して
  コマンドが増減すると試験が落ちるので、この表を直す。

## pi 本体の組み込み（24 件）

| コマンド | 内容 |
| --- | --- |
| `/settings` | 設定メニューを開く |
| `/model` | モデルを選ぶ（`<provider/model>`） |
| `/scoped-models` | `Ctrl+P` で巡回するモデルを、有効・無効にする |
| `/thinking` | 思考レベルを設定する |
| `/tree` | セッションの木を辿る（分岐の切り替え） |
| `/fork` | 前の利用者のメッセージから、新しい分岐を作る |
| `/clone` | 今の位置でセッションを複製する |
| `/new` | 新しいセッションを始める |
| `/resume` | 別のセッションを再開する |
| `/session` | セッションの情報と統計を見る |
| `/name` | セッションの表示名を付ける |
| `/compact` | 文脈を手動で圧縮する |
| `/reload` | キーバインド・拡張・skill・prompt・テーマ・文脈ファイルを再読み込みする |
| `/export` | セッションを書き出す（既定は HTML） |
| `/import` | JSONL のセッションを取り込む |
| `/share` | セッションを共有する |
| `/copy` | 直前のエージェントのメッセージを、クリップボードへコピーする |
| `/changelog` | 変更履歴を見る |
| `/hotkeys` | キーボードショートカットの一覧を見る |
| `/trust` | プロジェクトの信頼の判断を、次回以降のために保存する |
| `/login` | プロバイダの認証を設定する |
| `/logout` | 認証を外す |
| `/bug` | pi の開発者へ不具合を報告する |
| `/quit` | 終了する |

## pi 本体に同梱の拡張のコマンド

pi 本体が組み込みで読み込む拡張（`dist/extensions/`）が登録する。MCP の設定は [mcp-servers.md](mcp-servers.md)。

| コマンド | 内容 |
| --- | --- |
| `/mcp` | MCP サーバーの管理（サインイン・再接続・有効と無効・`exposure` の変更） |
| `/llama` | llama.cpp の router のモデルを管理する |

## package のコマンド

どれも `home/.chezmoitemplates/pi-stock-packages` の package が登録する。設定とツールの扱いは
[agent-config-generation.md](agent-config-generation.md#追加の-4-つの-packagebackgroundplan-modegoalrewind)・
[permission-system の設定](agent-config-generation.md#permission-system-の設定)。

| package | コマンド | 内容 |
| --- | --- | --- |
| `pi-subagents` | `/run` | 子エージェント 1 つを workflow として実行する（`/run <agent> [task] [--bg] [--fork]`） |
| | `/subagents` | 子の管理（メタデータ・モデル・思考レベル・prompt の確認と更新） |
| | `/subagents-fleet` | 稼働中の子の一覧（**fleet**）と inspector を開く。子の一覧・文字起こし・steer・停止 |
| | `/subagents-steer`・`/subagents-stop`・`/subagents-detach` | 動いている子へ指示する・止める・前景の子を切り離す |
| | `/subagents-doctor`・`/subagents-guide` | 診断を見る・同梱の手引きを見る |
| | `/subagents-models`・`/subagents-profiles`・`/subagents-load-profile`・`/subagents-generate-profiles`・`/subagents-check-profile`・`/subagents-refresh-provider-models` | モデルの割り当て・プロファイルの一覧・読み込み・生成・確認・カタログの更新 |
| | `/subagents-refine`・`/subagents-watchdog`・`/subagent-cost` | 子の改善案の生成・watchdog の表示と切り替え・親と子の費用 |
| | `/prompt-workflow` | prompt template を、pi-subagents の workflow として実行する |
| `pi-background` | `/bg` | 背景ジョブの直近の出力を見る |
| `@narumitw/pi-plan-mode` | `/plan` | 計画モード（読み取り専用で計画を作り、承認してから実装する） |
| `@narumitw/pi-goal` | `/goal` | 目的を、完了まで自走で続ける（`/goal [--tokens 100k] <目的>`） |
| `@narumitw/pi-btw` | `/btw` | 本体の会話に足さず、別のスレッドで質問する |
| `pi-show-token-rate` | `/token-rate` | ステータス行の TPS・TTFT を出す・隠す |
| `pi-workspace-history` | `/undo`・`/redo`・`/diff`・`/checkpoint`・`/history-status` | 直前の操作のファイルと会話を戻す・やり直す・変更差分を見る・手動スナップショットを保存する・履歴の状態を見る（組み込み `/tree` にもファイル復元を連動させる） |
| `@thgilciffart/pi-compaction` | `/compaction-settings` | 圧縮の設定メニューを開く（`show` で有効な方針を見る） |
| `@gotgenes/pi-permission-system` | `/permission-system` | 確認・ログ設定と auto-approve（セッション単位）の切り替え（`45.0.0` で `/permission-system:auto-approve` を追加、`46.1.0` でトグル保存先を `config.local.json` へ分離） |
| `@juicesharp/rpiv-todo` | `/todos` | 今のブランチの todo を、状態ごとに見る |
| `cc-safety-net` | `/cc-safety-net` | CC Safety Net の操作（ブロックの説明・規則・統合・診断） |

## このリポジトリが配るローカル package のコマンド

`home/dot_pi/agent/local-packages/`（`pi-stock-packages` の `./local-packages/...`）が登録する。

| コマンド | 内容 |
| --- | --- |
| `/sandbox` | コマンド実行の囲い（`pib`）をセッションの途中で切り替え、4 軸の状態（シェル隔離・通信・組み込みツール制限・承認）を確認する（`/sandbox [on\|offline\|off\|status]`。引数なしは `on` と `off` のトグル。Linux だけ。境界内の通常操作は `authorizerChain: pi-sandbox` で連動し、全体 `auto-approve` は常時化しない。[仕様](sandbox/pi-sandbox-runner.md#実行中の切り替え)） |

## package が同梱する prompt template

`pi-subagents` の `prompts/`。子エージェントを使う定型の進め方で、呼ぶと取りまとめ役の指示になる。

| コマンド | 内容 |
| --- | --- |
| `/council` | 助言役を集めた会議（親が仲介）を開き、決定のメモを書く |
| `/gather-context-and-clarify` | 子に文脈を集めさせてから、確認の質問をする |
| `/parallel-research` | 子を並列に動かして調べる |
| `/parallel-review` | 子を並列に動かしてレビューする |
| `/parallel-cleanup` | 子を並列に動かして掃除の観点でレビューする |
| `/review-loop` | `pi-subagents` 同梱のレビュー・修正の反復。既定は 3 ラウンド |

### 同名のレビュー手順の使い分け

- `/review-loop` は同梱の prompt template。複数の `reviewer` が並列に読み、`worker` が修正する。
- `/skill:review-loop` は [このリポジトリのスキル](../../home/dot_agents/skills/review-loop/SKILL.md)。親が修正し、指摘台帳で収束を判定する。既定は 5 ラウンド。
- コマンド名は衝突しないが、用途は重なる。この構成では `reviewer` は shell を使えず、`watchdog_diff` も拒否される。差分を親から渡す手順がある `/skill:review-loop` を使う。同梱版を明示して使う場合も、親が差分ファイルと基準を渡す。

## このリポジトリが配る prompt template

`home/dot_pi/agent/prompts/`（静的なファイル。仕組みは
[プロンプトテンプレート](agent-config-generation.md#プロンプトテンプレートfleetstepback)）。Windows には配らない。

| コマンド | 内容 |
| --- | --- |
| `/fleet <依頼>` | 独立した実装を別 worktree で並列に進める。条件に合う単独の実装も委譲できる |
| `/stepback [質問]` | 質問（省略時は直前の質問と回答）を一段抽象化した問いに先に答えてから、答え直す |
