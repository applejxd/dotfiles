---
name: away-shift
description: "ユーザ離席中（日中の外出・夜間など）に、専用の git worktree（枝つき）で子エージェントに検証・実験を反復させ、戻ってきたときに枝とレポートを渡す。利用者は離席と戻りの時刻を言うだけで、準備（worktree・期限・子への指示）は全自動。worktree の中ではコミットとローカルな依存の変更を自由にさせ、外への書き込み・グローバルな環境変更・push は止める。「離席するので試しておいて」「出かけている間に検証しておいて」「戻るまでに調べておいて」「留守中に実験を回して」と言われたときに使う。親が監督し（期限・再検証・記録・停止）、サイクルごとに新しい子を起動する。子を起動する手段（subagent）が無い環境では開始しない。ユーザが在席していて即座に応答できる作業や、本体の作業ツリーを直接変える作業には使わない。"
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(uv run --no-project python ~/.agents/skills/away-shift/scripts/*), Bash(python3 ~/.agents/skills/away-shift/scripts/*), Bash(timeout *)
---

# away-shift

ユーザ離席中に**専用 worktree（枝 `feature/away-<run_id>`、`.tmp/worktrees/away-<run_id>/`）**で子エージェント（`worker`）に検証・実験を反復させ、復帰時に枝とレポートを渡す。利用者が入力するのは**戻る時刻**と**目標**の 2 点だけ。

> `context: fork` は付けない（親が離席時間をまたいでサイクル監督・利用者復帰の観測を担うため）。

## 前提と役割

- **親（本体作業ツリー）**: 準備・サイクル起動・**再検証**・記録・期限管理・停止・レポートのみ（本体の作業ツリーは変えない）。引き継ぎは worktree 内の `.tmp/away/` で行う（子から本体 `.tmp/` は作業ツリー外で拒否される）。
- **子（専用 worktree）**: サイクルごとに新しい `worker` を 1 体だけ起動。worktree 内でのコミット・ローカル依存変更（`uv add` / `uv sync` / ローカル `npm install`）は自由。外への書き込み・グローバル環境変更（`pip install` / `uv tool install` / `npm -g` / `mise use -g` / `brew` 等）・`push`・外部サービス書き込みは禁止。
- **無人実行の罠**: 確認（ask）は 5 分で自動拒否されるため、確認になる操作を計画に入れない（詳細: [references/stock-pi.md](references/stock-pi.md)・[references/unattended.md](references/unattended.md)）。`subagent stop` は子のサブプロセスを止めないため、子のコマンドには `timeout` を付け、停止時に `audit --kill` で掃除する。
- **前提条件**: 本体の `.tmp/` が `.gitignore` で無視されていること。`subagent` が使えない・リポジトリ根にいない・在席対話で済む作業には使わない。スクリプトは確認が出ない `python3 ~/.agents/skills/away-shift/scripts/away_guard.py …` で呼ぶ。

## 手順

### 1. 聞き取りと準備

不足分だけ聞く（① **戻る時刻** `07:30` / `17:00` / `6h` 等、② **目標** 1 行。検証可能な形でなければ自分で言い換えてレポートに明記）。リポジトリ根で実行する:

```bash
python3 ~/.agents/skills/away-shift/scripts/away_guard.py prepare --goal "<目標>" --deadline "<戻る時刻>"
```

出力の `run_id` と `worktree` を `todo` に記録し、利用者へ枝名・worktree・期限を 3 行で伝えて開始する。

### 2. サイクルを回す（親）

**各サイクル先頭で必ず `check` を実行する**:

```bash
python3 ~/.agents/skills/away-shift/scripts/away_guard.py check <run_id>
```

終了コード 3 なら手順 3（停止）へ。0 なら出力の `WORKTREE`・`CHILD_TIMEOUT_MS`・`CHILD_CHECKPOINT_MS` を使って次を回す。

1. **仮説を書く（1 サイクル = 1 仮説）**: `<worktree>/.tmp/away/cycle-<N>-task.md` に仮説・確かめ方（前の申し送りは `.tmp/away/notes.md`）・成功判定・時間上限（`timeout` 必須）・`N` を書く（長い処理の分割は [references/experiment-design.md](references/experiment-design.md)）。
2. **子を起動（1 体のみ）**:

   ```text
   subagent({ agent: "worker", cwd: "<WORKTREE>", async: true,
              options: { timeoutMs: <CHILD_TIMEOUT_MS>, checkpointBeforeDeadlineMs: <CHILD_CHECKPOINT_MS> },
              task: "サイクル <N> を担当する。.tmp/away/brief-common.md と .tmp/away/cycle-<N>-task.md（cwd からの相対パス）を読み、その指示どおりに実行してコミットまで行う。" })
   ```

   起動したら応答を終えて完了通知を待つ。
3. **再検証と記録**: 通知で再開したら、**子の自己申告を信じず**親が worktree で判定コマンドを再実行（`cd <WORKTREE> && timeout 5m <コマンド>`）し、`git -C <WORKTREE> log --oneline -3` / `status --short`・`cycle-<N>.md`・`notes.md` を確認する。結果を `<repo>/.tmp/away-shift/<run_id>/work/note.md` に書いて登録する:

   ```bash
   python3 ~/.agents/skills/away-shift/scripts/away_guard.py log <run_id> --note-file note.md
   ```

   子の主張と再検証が食い違ったら再検証を正として明記する。失敗・タイムアウト・拒否された操作は同じ形で繰り返さず、1 回だけ仮説を作り直すか次へ進む。

### 3. 停止・復帰対応

次のいずれかに当たったら新サイクルを始めない（ユーザが戻ってメッセージを送ってきた場合は即座に打ち切る）:
期限到達 / 予備時間不足（残 15 分未満・子割当 3 分未満） / `STOP` ファイル（`.tmp/away-shift/<run_id>/STOP` またはリポジトリ直下 `STOP`） / 最大サイクル（既定 20） / 目標達成（親再検証済み） / 3 サイクル連続で新情報なし / 承認が必要な操作が必須と判明。

1. 実行中の子があれば `subagent({ action: "stop", id })`。
2. 監査と掃除:

   ```bash
   python3 ~/.agents/skills/away-shift/scripts/away_guard.py audit <run_id> --kill --write
   ```

   終了コード 4（本体が変更されていた）は**違反**としてレポート先頭に明記する。
3. `.tmp/away-shift/<run_id>/report.md` を書き、会話にも出す（目標・結論 1〜3 行・枝とコミット一覧・親再検証済みの結果・詰まった点/拒否された操作・次に利用者が判断すること・監査結果・停止理由）。証跡（`cycles/`・`state.json`・`report.md`・`audit.md`）は消さない。

詳細: [stock-pi.md](references/stock-pi.md)・[child-brief.md](references/child-brief.md)・[resume.md](references/resume.md)・[unattended.md](references/unattended.md)・[experiment-design.md](references/experiment-design.md)。
