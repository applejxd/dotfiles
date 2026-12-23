# pi-subagents で委譲する: 既定は F（親が worktree を作る）

拡張 `pi-subagents`（`home/.chezmoitemplates/pi-stock-packages` で版固定）の運用方針。根拠は [ADR-0031](../../../../docs/adr/0031-evaluate-existing-extensions-first.md) と [stock package 評価](../../../../docs/research/agents/pi-stock-packages-evaluation-2026-11.md)。

## 既定（F）と規則

親が `git worktree add -b ai/<slug> .tmp/worktrees/<slug> origin/develop` で `ai/<slug>` worktree（`.tmp/worktrees/<slug>`）を作り、`subagent({ agent: "worker", task, cwd: "<worktree 絶対パス>", async: true, timeoutMs, options: { checkpointBeforeDeadlineMs } })` を案件ごとに呼ぶ（`worktree: true` は使わない）。契約の雛形は [worker-contract.md](worker-contract.md)。

1. **検査は親が 1 本ずつ**（`bg_run` で背景実行。子に全件検査を回させない）。
2. **`verify` が通るまで `review` に進まない**（review 修正後に verify が無効になったらやり直す）。
3. **同時実行の上限（安全弁）**: 最上位の背景 run は最大 6（`maxActiveAsyncRunsPerSession: 6`）、1 run 内の同時実行は最大 12（`globalConcurrencyLimit: 12`）、`parallel` は最大 16 タスク・6 並列（`parallel: { maxTasks: 16, concurrency: 6 }`）、入れ子は深さ 2（`maxSubagentDepth: 2`）、1 run 当たり起動数は最大 64（`maxSubagentSpawnsPerRun: 64`）。セッション累計（`maxSubagentSpawnsPerSession: 0`）は無制限。CPU 負荷（全件検査）が重ならないよう親が調整する。
4. **許可ツール**: 0.91.0 の 9 本（`subagent`・`subagent_agents`・`subagent_status`・`subagent_steer`・`subagent_resume`・`subagent_stop`・`subagent_wait`・`subagent_reply`・`subagent_workflow`）と、常時登録の `subagent_child_command`・`subagent_dismiss`、`subagent_launch`（`gate`・`acceptance.verify`・登録 workflow の `runs.host` は bash の規則の外。使わない運用）。予約・ミッション・agent 定義の編集・worktree 掃除などの稀用 10 本は個別の許可を置かず既定の確認（ask）に落とす。`subagents_enable`・`bg_wait`・`subagent_supervisor` は 0.91.0 で廃止された。

## 見送った案

- **N（拡張ネイティブ `worktree: true`）**: F で Git の枝・worktree と `tachy` の PR 統合がそのまま使えるため不採用。
- **Ralph ループ**: 既定の `/goal` で足りるため不採用（[評価](../../../../docs/research/agents/pi-stock-packages-evaluation-2026-11.md#ralph-wiggum-ループ系の評価と決定2026-11-09)）。
