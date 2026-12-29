# pi と権限の事実（運用の前提。確かめ済み）

権限の正本は [権限の方針](../../../../docs/spec/agent-config-generation.md#permission-system-の設定)。食い違ったら正本と審査ログが優先。経緯は [worktree の運用の記録](../../../../docs/research/agents/worktree-lifecycle-2026-11.md)。

## 親の操作

| 操作 | 判定 |
| --- | --- |
| `tachy`（`pr` / `status` / `cleanup` / `doctor`） | 確認なし（`tachy init --apply` は拒否） |
| `git commit`（`ai/*` の worktree でも） | 確認なし |
| `git push*`・`sudo *` | 拒否 |
| `gh` の変更系 | 確認（5 分未応答で拒否。YOLO 切り前提） |
| `chezmoi apply` / `chezmoi update` | 拒否（`apply` の完全一致の `--dry-run` / `-n` 形を除く。隔離適用検証は `mise run smoke:isolated`） |
| `mise run safe-update` | 引数なしまたは `--` に続く `--dry-run` / `--exclude-scripts` の完全一致 5 形を許可。実行は利用者の明示指示があるときだけ本体 `main` で行う |
| `mise run fleet-update`・更新 Python スクリプト直接呼出し | 拒否 |
| `git config` / `git -C <dir> config` | 書き込みは拒否。`user.name` / `user.email` だけ確認。読み取り（`--get`・`--list` 等）は確認なし |
| `git worktree remove` | `.tmp/worktrees/` 配下で `--force`・`-f`・`..` 無しなら確認なし。ほかは確認 |
| `git reset --hard`・`git checkout -- <path>`・`git restore`・`git clean -f`・`git branch -D` | 拒否（cc-safety-net） |
| `git -C <絶対パス> merge` | 確認なし（`cd … && git merge …` の連結は確認。`git rebase*` は ask） |
| `python3 ~/.agents/skills/…/*.py` | 確認なし（`uv run …`・`node …` は作業ツリー外パスで確認になりうる） |

Windows では `python3` の代わりに `py -3` または `uv run --no-project python` を使う。

## 子（worker・reviewer・scout・oracle）

- 起動は `subagent({ agent, task, cwd, async: true, timeoutMs, options: { checkpointBeforeDeadlineMs } })`。モデルは役割ごとの設定に任せる（`reviewer` は別系統・読み取り専用・shell なし）。
- 前景の子には権限確認機構が載らないため `forceTopLevelAsync: true` で背景固定。同時数は安全弁として 6（[pi-subagents.md](pi-subagents.md) 項目 3）。並列度は CPU と親の確認コストで決める。
- **作業ツリー外の読み書きは確認なしで即拒否**（`external_directory: deny`）。資料は worktree 内のファイルで渡す。
- 子の `subagent_stop` はサブプロセスを止めないため、契約で `timeout` を付けさせる。
- 確認が出たかの正本は審査ログ（`~/.pi/agent/extensions/pi-permission-system/logs/pi-permission-system-permission-review.jsonl`）。直接読取は `deny` のため確認は `session-ops` スキル（`friction_scan.py --approvals`）を使う。

## 反映の注意

- 実機への生 `chezmoi apply` / `update` と複数端末の反映は人間専用。隔離検証は `mise run smoke:isolated` を使う。`safe-update` の明示指示が無ければ反映せず、準備完了だけを報告する。
- 人間が実機で `chezmoi apply` する際、sudo が要るスクリプトが止まる場合は `chezmoi apply --exclude=scripts`。
- `chezmoi update` は `git pull --autostash --rebase` を固定実行するため、未 push コミットがある間は使わない（詳細: [chezmoi の落とし穴](pitfalls.md)）。
