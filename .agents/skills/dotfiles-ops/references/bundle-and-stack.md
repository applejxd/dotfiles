# 束ねる・積み重ねる（複数の `ai/*` 枝の統合）

[リポジトリの worktree 運用](../../../../AGENTS.md#ai-worktree-の運用)を前提に、変更が複数・依存つきのときに使う。[pi の境界](pi-facts.md)・[子の起動と運用](pi-subagents.md)・[計画契約](plan-contract.md)も参照。

## 束ねる（複数の `ai/*` 枝を 1 つの PR で統合する）

2 件以上の独立した `ai/*` 枝を 1 本の Squash PR にまとめたいときに使う（[ADR-0044](../../../../docs/adr/0044-github-app-auto-merge-and-3os-ci.md)）。

1. **前提を確かめる**: 束ねる `ai/*` 枝がすべてコミット済みで、それぞれ単体で検査が通っている。担当ファイルが重なるものは、衝突しうるので順序を決める。
2. **束ね用の枝を切る**: `git worktree add -b ai/bundle-<名前> .tmp/worktrees/bundle-<名前> origin/develop`（worktree は `.tmp/worktrees/bundle-…/`）。
3. **各枝を束ね用へ取り込む**: `git -C <束ねの worktree の絶対パス> merge ai/<名前> -m "merge: ai/<名前> を取り込む"` を枝ごとに。`git -C <絶対パス> merge` は判定表で allow と確認済み。`cd … && git merge …` の連結は確認が出ることがあるので使わない。
   **衝突したら止めて利用者に報告する**（子に直させない。docs の索引・`scripts/verify.py` の同じ位置は、両方の行を残す）。
4. **束ねた先で全件検査**: `bg_run` で `mise run verify:all`（1 本だけ）。落ちたら、どの枝が原因かを切り分ける。
5. **1 本の PR として提出**: `tachy pr --cwd .tmp/worktrees/bundle-<…> --title "<Conventional Commits>" --body "<取り込んだ一覧と要約>"` で PR 提出・Auto-Merge を予約する。
6. **後始末**: 取り込んだ各枝の worktree は [worktree 運用の後始末](../../../../AGENTS.md#ai-worktree-の運用)（`clean -ndX` と `.tmp/keep/` 救出）を済ませたあと `git worktree remove .tmp/worktrees/<名前>` で消し、マージ後に `tachy cleanup --worktrees` を実行する。

1 件だけの統合は、`tachy pr` を直接使う（束ねない）。

## 積み重ね（依存する `ai/*` 枝）

B が、まだ `develop` に入っていない A の変更を要るとき、A の統合を待たずに B を進められる。**依存は宣言しない**（git の祖先関係から導く。宣言は古くなる）。

1. **起票**: A をコミットしたあと、`git worktree add -b ai/<B> .tmp/worktrees/<B> ai/<A>`（B は A の先頭から始まる）。
2. **A がさらに進んだら**: `git -C <B の worktree の絶対パス> merge ai/<A> -m "merge: ai/<A> を取り込む"`。B の worker が動いていないときに、**親が行う**。**衝突したら、止めて利用者に報告する**（子に直させない）。
3. **提出順**: A を先に `tachy pr` で統合し、A の Squash Merge 後に B へ `origin/develop` を取り込んでから B を `tachy pr` する（Ruleset は最新 base 必須）。
4. **全件検査**は B の worktree でも回せる（A の変更を含む。A が壊れていれば B も落ちる）。
