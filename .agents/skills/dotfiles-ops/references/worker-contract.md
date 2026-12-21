# worker への契約の雛形（stock の pi）

依頼は 2 段にする。worktree を作ってから**契約ファイル**（`<worktree>/.tmp/keep/plan/<名前>.md`）を書き、`subagent` の `task` にはパスと 1〜2 行の指示だけ渡す（大きな文章・JSON を直接入れない）。

```js
subagent({
  agent: "worker",
  cwd: "<worktree の絶対パス>",
  async: true,
  timeoutMs: 1800000,
  options: { checkpointBeforeDeadlineMs: 300000 },
  task: "契約 .tmp/keep/plan/<名前>.md（cwd からの相対パス）を読み、その指示どおりに実装する。"
})
```

## 契約に入れる項目

1. **担当範囲と読み取り制約**: 編集してよいファイルと禁止ファイル（共有ファイルは親か 1 人に限定）。**本体と他 worktree は子に読めない**（作業ツリー外は即拒否）ため、必要な資料は worktree 内に写して渡す。
2. **背景・事実・作ること**: 先に読むファイル、確かめ済みの事実、優先順位つきの成果物。未確認は「見込み」「未確認」と明記させる。
3. **検査**: 実行する担当コマンドと出力貼り付け指示。全件検査（`mise run verify:all`）は回させない。長時間コマンドには `timeout` を付けさせる。
4. **コミット**: 監査が必要なら「コミットしない」と明記。cc-safety-net 拒否コマンド（`git reset --hard`・`git checkout -- <path>`・`git restore`・`git clean -f`・`git branch -D`）や `git push` は使わせない。
5. **止まる条件と報告**: 契約外の判断・検査不能・権限拒否に当たったら迂回や再委譲をせず、途中差分と検査状況を親へ返す。結論を先頭 3 行以内＋変更ファイル＋検査出力＋未確認・申し送り。
6. **残すもの**: 再利用するスクリプトはコミット対象、残したい資料は `.tmp/keep/`（その他 `.tmp/<話題>/` は使い捨て）。

## 権限・終了の落とし穴

- 子の `subagent_stop` はサブプロセスを止めないため、長時間処理には `timeout -k 10 <秒> <cmd>` を付けさせる。
- **無人実行で確認（ask: 5 分待ち→拒否）が出ない書き方**: `env VAR=1 cmd` → `VAR=1 cmd`、`bash -c '…'` / `eval` → 直接書く、`nohup` は拒否されるので使わない。詳細: `experiment-runner/references/child-brief.md`。
- 子の自己申告は信じず、親が同じ検査を再実行する。確認の有無は審査ログ（`~/.pi/agent/extensions/pi-permission-system/logs/pi-permission-system-permission-review.jsonl`）が正。
