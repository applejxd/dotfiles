# tachy の CLI と運用手順

通常は `tachy` を PATH から呼ぶ。作業ツリーの未配備版を検証するときは `python3 home/dot_agents/skills/ai-pr-pipeline/scripts/tachy_cli.py --help` を使う。Python 3.11 以上が必要。

## 日常の PR 運用

1. 作業枝は Git / T3 の worktree で作る。`dotfiles` は `git worktree add -b ai/<slug> .tmp/worktrees/<slug> origin/main`。
2. ローカル検証・独立レビュー後にコミットし、`tachy pr --dry-run` で base・head・ゲートを確認する。複数 remote では `--remote` を明示する（既定は `origin`）。
3. `tachy pr --title "feat: 件名" --body "要約と検証結果"` で提出する。待機・監視の引き継ぎ・Approve の条件は [提出後の監視と着地](../SKILL.md#提出後の監視と着地) に従う。`tachy status` は状態の確認に使える。
4. マージ後は必要な資料を退避し、`tachy cleanup --worktrees --dry-run` → `tachy cleanup --worktrees`。保護枝、未マージ、対象範囲外の枝を消さない。worktree を指定した場合でも未退避の無視ファイルを事前に `git clean -ndX` で確認する。

`dotfiles` の保護パスでは人間の通常 PR 承認を待つ。App は `.github/workflows/` を送らない。PR は `main` に直接統合する。端末の安全更新は人間が行う。

## 機械判定用 JSON

`--json` は stdout に JSON 1 件を出す。経過やエラーの説明は stderr に出す。
共通フィールドは `schema_version: 1`、`command`、`phase`、`platform`、`status`、`reason_code`、`next_actor`、`next_action`。

| コマンド | 主な追加フィールド | 終了コードの読み方 |
| --- | --- | --- |
| `pr --json` | `preflight`、提出後の `pr_url`・`head_sha` | 提出・検問・待機の結果 |
| `status --json` | `approve_gate`、対象 PR、照合 SHA、消費回数 | `0` は観測成功。次の手は JSON で読む。`1` は観測失敗・検証未確定 |
| `cleanup --json` | `events` | `0` は完了・見送り、`1` は失敗 |

`status --json --expect-sha <SHA>` には `pr --json` の提出・検証済み `head_sha` を渡す。
`approve_gate.expected_sha_source` は、明示指定なら `explicit`、省略なら `local`。省略時はローカルの対象枝を参照し、提出時の SHA の証明には使わない。

`approve_gate` は併せて `pr_state`・`sha_match`・`base_up_to_date`・`required_ci`・`review_decision`・`awaiting_approval` を返す。
`ready` は、SHA を明示指定し、PR が open、SHA 一致、最新 base を取り込み済み、必須 CI が緑、承認待ちの全条件を満たすときだけ `true`。
この結果は観測時点のもので、マージを実行したり予約したりしない。

`strict` は GitHub の実効 Ruleset の必須ステータスチェックと GitHub のレビュー判定を読む。必要なチェックが未到着なら緑にしない。

承認数 0 + Code Owner 必須の Ruleset では、承認待ちでも `reviewDecision` が空になる。CI が緑のときは次の組で判定する。

| GitHub の `mergeStateStatus` | 承認側の根拠 | 結果 |
| --- | --- | --- |
| `BLOCKED` | `REVIEW_REQUIRED`、または判定が空で未承認の保護パスがある | `AWAIT_APPROVAL` |
| `CLEAN` / `UNSTABLE` / `HAS_HOOKS` | `APPROVED`、または判定が空で保護パスがすべて現 HEAD で承認済み（保護パスなしを含む） | `READY_TO_MERGE` |
| 問わない | `CHANGES_REQUESTED`（判定が空でも最新レビューに変更要求がある場合を含む） | `REVIEW_CHANGES_REQUESTED` |
| 上記以外 | 食い違い・計算中・競合・照合できない承認（旧 HEAD、team・メールの持ち主） | 検証未確定 |

保護パスは、実効ルールが Code Owner の承認を求めるときの、信頼済み base の CODEOWNERS で持ち主のいる変更パス。
取り下げられた承認は数えない。承認を依頼する前に GitHub の `codeowners/errors` が空であることも確かめる。
Draft も含め、検証未確定は終了コード `1`（`status: "error"`、`approve_gate` なし）になる。承認は依頼せず、少し待って再実行し、続くなら PR のマージ欄を確認して理由を引き継ぐ。

他のティアは対象 SHA の workflow run を観測する。
GitHub API のフィールドは [PullRequest](https://docs.github.com/en/graphql/reference/pulls) と [チェックランの取得](https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference) を参照（2026-12-30 確認）。

### 再試行予算

回数は PR ごとに監視担当が記録して渡す。指定は 0 以上の整数で、既定は 0。`status` 自体は回数を保存・消費せず、再試行もしない。

| 消費済みの引数 | 上限 | 消費のタイミング |
| --- | --- | --- |
| `--reruns-used` | `RERUN_MAX = 2` | ランナー障害の再実行 1 回につき 1 |
| `--fix-rounds-used` | `FIX_MAX = 2` | 修正・再検証・再提出 1 ラウンドにつき 1 |
| `--base-updates-used` | `BASE_UPDATE_MAX = 2` | base 遅延の検知時に 1 |

`BASE_BEHIND` なら最新 base を取得し、履歴を書き換えない `git merge` だけで追従する。
追従後は検証し直して再提出する。rebase・強制 push・上限引き上げで進めない。

### 理由コード

| `status --json` の `reason_code` | 判定と次の手 |
| --- | --- |
| `MERGED_SHA_MATCH` | SHA が一致してマージ済み。片付ける |
| `HEAD_MOVED` / `PR_SHA_CHANGED` | マージ済み / open の SHA 不一致。停止 |
| `PR_CLOSED` / `NO_PR` | クローズで停止 / 未提出なので提出 |
| `BASE_BEHIND` / `BASE_UPDATE_LIMIT` | base に追従 / 上限で停止 |
| `RUNNER_CANCELLED` / `RUNNER_RETRY_LIMIT` | 原因を確認して CI 再実行 / 上限で停止 |
| `CODE_FAILED` / `CODE_FIX_LIMIT` | 原因を確認して修正・再提出 / 上限で停止 |
| `NO_CI` / `CI_PENDING` | CI 観測なしで停止 / CI 完了を待つ |
| `AWAIT_APPROVAL` / `REVIEW_CHANGES_REQUESTED` | `approve_gate.ready` が `true` の場合だけ人間に承認を依頼 / 変更要求で停止 |
| `READY_TO_MERGE` | 緑かつ承認済みか不要。`strict` で Auto-Merge 未予約ならエージェントが予約を確認し、必要なら再提出する。予約済みならサーバの着地を待つ |

`timed_out`・`startup_failure`・`stale` は `cancelled` ではなく `failed`（修正予算に余裕があれば `CODE_FAILED`）として扱う。

`pr` の preflight は `WORK_PROFILE_FORBIDDEN`、`SANDBOX_OFFLINE`、`REMOTE_MISMATCH`、`AUTH_UNAVAILABLE`、`BASE_BEHIND`、`WORKFLOWS_HUMAN_PUSH` を区別する。
`WORKFLOWS_HUMAN_PUSH` では `next_command` を人間へ渡す。確認済み SHA がリモートと一致する場合だけ `pr --no-push` で再開する。
提出・待機の理由は `OK`、`APPROVAL_REQUIRED`、`AUTO_MERGE_SCHEDULED`、`PR_CLOSED`、`HEAD_MOVED`、`CI_FAILED`、`NO_CI`、`TIMEOUT`、`GATE_RED`、`GATE_YELLOW`、`ERROR`。

### cleanup のイベント

`cleanup --worktrees --json` は `branch`・`outcome`・`reason_code`・`path`・`line` の配列を `events` に返す。
`branch` と `path` は該当しなければ `null`。`line` は `--json` なしと同じ文面。
枝の削除が完了したことは、対象 `branch` の `outcome: "done"` で確認する。

| `outcome` | イベントの `reason_code` |
| --- | --- |
| `done` | `OK` |
| `deferred` | `DRY_RUN`、`PR_NOT_MERGED`、`NO_PR`、`UNPUSHED_COMMITS` |
| `deferred` | `WORKTREE_IN_USE`、`PROTECTED_WORKTREE`、`DIRTY_WORKTREE`、`KEEP_FILES`、`SWITCH_DISABLED` |
| `error` | `BASE_MISSING`、`WORKTREE_REMOVE_FAILED`、`SWITCH_FAILED`、`BRANCH_DELETE_FAILED`、`BASE_PULL_FAILED` |

全体の `status` / `reason_code` は、失敗があれば `error` / `CLEANUP_ERROR`、見送りだけなら `deferred` / `CLEANUP_DEFERRED`、それ以外は `ok` / `OK`。
端末反映の `khron apply` は人間専用。対象枝を指定したとき、その枝のイベントがなければ `TARGET_NOT_CLEANED` で停止する。
片付けが未完了なら原因を解消してから再実行する。対象枝が片付け済みのときの再実行や、T3 管理 worktree の変更をマージ後に反映するときは、主 worktree から `--branch` なしで実行する。

## checked の手動マージと CI

`auto_merge = false` または `pr --no-auto-merge` では、自動マージせず PR を残す。`ci_policy` は repo 設定またはローカル repo 設定に書く。

| `ci_policy` | checked の手動マージ時の動作 |
| --- | --- |
| `auto`（既定） | push / pull_request で動く workflow があれば CI を待ち、`pre-merge` まで実行する。無ければ `pre-open` → push → PR 提出で終了する。`--fix` は従来どおり最小 CI を追加する。 |
| `required` | CI を省略しない。対象 workflow が無ければ提出前に停止する（終了コード `5`）。 |
| `disabled` | `tier = "checked"` かつ設定の `auto_merge = false` の場合のみ指定可能。workflow の有無にかかわらず `pre-open` → push → PR 提出で終了する。CI を追加する `--fix` は実行しない。 |

CI 待機のない提出では PR 番号・URL・検問した SHA を表示するので、人間が PR の差分を確認してマージを判断する。公開前の黄理由が同僚レビュー必須（`PEER_REVIEW_REQUIRED`）だけなら、同僚がレビューできるよう `--open-on-yellow` なしで提出する。自動マージ有効時はその場で承認待ち（終了コード `10`）になり、マージしない。他の黄理由がある場合は原則停止する（`--open-on-yellow` なら提出のみ）。

CI 必須の自動マージや fast / strict の動作は変わらない。信頼済み base 設定より `ci_policy` を弱める変更（`required` → `auto` → `disabled` の方向）は、作業枝でそのまま適用できない。

## 初期化と診断

- `tachy doctor --json` で認証・ティア・設定元・`ci_policy`・CI と保護を確認する。
- GitHub で `Automatically delete head branches` が無効なら、`pr` / `doctor` が Settings の URL を案内する。管理者権限が確認できれば `gh api` の有効化コマンドも案内するが、自動では設定を変更しない。
- `tachy init --tier checked --emit-only --no-auto-merge` は、checked の設定を生成する。コミット・push は行わない。機だけで有効化する場合は `--local` を使う。
- `tachy init --tier strict --emit-only` は、GitHub 向けの設定・CODEOWNERS を準備する。既存の CI や保護を勝手に置き換えない。
- `--apply` は人間に引き継ぐ。保護に必要な CI や CODEOWNERS が対象枝に存在することを確認してから適用する。

`init` / `pr --fix` の最小 CI を超えて CI の検査・テストを追加・拡充するときは、`test-design` で設計する（探索を要する純粋ロジックの網羅検証は `formal-verify`）。
