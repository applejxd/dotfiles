---
name: experiment-runner
description: "①複数 seed の測定と信頼区間の比較でベンチマークを改善する統計実験ループ（exp.py）、または②利用者の離席中に専用 git worktree の子エージェントに検証・実験を反復させて枝とレポートを残す無人シフト監督（away_guard.py）。「スコアを上げたい」「複数 seed で変更の効果を測って」は①、「離席するので戻るまで検証して」「留守中に実験を回して」は②。単発測定・本番監視には使わず、在席中の依頼を無人シフトに切り替えない。"
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(uv run --no-project python ~/.agents/skills/experiment-runner/scripts/away_guard.py *), Bash(python3 ~/.agents/skills/experiment-runner/scripts/away_guard.py *), Bash(timeout *)
---

# 実験の実行と監督

Windows では `python3` の代わりに `py -3` または `uv run --no-project python` を使う。

## ① 在席中のベンチマーク改善

[実験ループ](references/benchmark-loop.md)に従い、`python3 ~/.agents/skills/experiment-runner/scripts/exp.py` で基準と変更後を複数 seed で測る。仮説は 1 回に 1 つ、採否は `compare` の信頼区間などで判断し、調整と検証のデータ・予算を分けて記録する。[設定](references/config.md)と[統計の限界](references/stats.md)も参照。

## ② 離席中の worktree 無人反復

**離席中の実行を明示依頼されたときだけ** [無人シフト手順](references/away-worktree.md)を読む。①から勝手に②へ昇格しない。目標・戻る時刻・子を起動できることを確認し、`python3 ~/.agents/skills/experiment-runner/scripts/away_guard.py` で準備する。親は本体を変えず、専用 worktree に子を 1 体ずつ起動し、再検証・停止判定・事後監査を行う。子の作業は専用 worktree 内のみで、push・外部書き込み・グローバル環境変更は禁止。復帰時は打ち切り、枝とレポートを渡す。`context: fork` は付けない。
