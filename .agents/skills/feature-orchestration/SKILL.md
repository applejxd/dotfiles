---
name: feature-orchestration
description: "ai/* worktree を起票して worker に実装を切り出し、検証・監査後に tachy で PR 提出・Auto-Merge・片付けまで進める手順。「worker に任せて」「並列で進めて」「feature を切って実装して」「PR を出して統合して」「片付けて」で使う。調査・レビュー・計画だけの委譲 (scout / reviewer / oracle) や、単発の小さな変更には使わない。"
---

# `ai/*` の実装と PR 統合（起票 → worker → 確認 → `tachy` → 片付け）

独立した実装を `worker` に切り出し、`tachy`（専用 GitHub App CLI）と 3 OS CI の `ci-gate`・`.github/CODEOWNERS` 0 承認ゲートを通して `develop` へ Squash Auto-Merge する手順（[ADR-0044](../../../docs/adr/0044-github-app-auto-merge-and-3os-ci.md)）。
詳細は資料を参照: [pi-facts.md](references/pi-facts.md)（権限・子の事実）・[worker-contract.md](references/worker-contract.md)（依頼契約）・[bundle-and-stack.md](references/bundle-and-stack.md)（束ねる・積み重ねる）・[pi-subagents.md](references/pi-subagents.md)（起動と運用）・[plan-contract.md](references/plan-contract.md)（計画契約）。

委譲の可否・並列条件・利用者の禁止優先は、グローバル指示（`agent-instructions-stock.md`）に従う。調査・レビュー・計画だけなら worktree を切らない。

## 工程

1. **起票**: `tachy start <slug>`（英小文字・数字・`.`・`_`・`-`）で `develop` 基点の `ai/<slug>` と `.tmp/worktrees/<slug>/` を作成。未統合の `ai/<A>` に依存する B は `--from-ref ai/<A>`（[積み重ね](references/bundle-and-stack.md)）。共有ファイル（docs 索引・`scripts/verify.py`・`pi-mcp-servers.toml`）の書き手は 1 人か親に限定する。
2. **依頼**: worktree 作成**後**に契約を `<worktree>/.tmp/keep/plan/<slug>.md` へ書き（[worker-contract.md](references/worker-contract.md)）、`subagent({ agent: "worker", cwd: "<worktree 絶対パス>", async: true, options: { timeoutMs, checkpointBeforeDeadlineMs }, task: "契約 .tmp/keep/plan/<slug>.md を読み…" })` で起動する。監査が必要な変更は子にコミットさせない。権限・境界を緩める変更は反例テストで失敗を確認してから直し、前後を `reviewer` に見せる。
3. **確認と監査**: 完了通知で再開し、**子の自己申告を信じず親が同じ検査を再実行する**。影響のある変更・複数ファイル変更は、コミット前に新しいコンテキストの読み取り専用 `reviewer` に監査させる（要件・差分ファイル・検査結果と未検証事項を渡し、実装者の自己評価は渡さない）。`git diff --stat` で担当外変更を確認し、`git add -A` 後の `git diff --cached --numstat` で hook による意図しない空化がないか見る。
4. **登録漏れ・全件検査**: 新規テストは `scripts/verify.py` に登録し `pytest test/test_verify.py -q`（2 秒）で確認。docs 変更時は `lint_docs.py`・`check_refs.py`（日付は `date '+%F %H:%M'` で確認）。その後 `bg_run` で `mise run verify:all` を **1 本ずつ** 回す（並列実行すると負荷で時間依存試験が落ちる）。
5. **コミット・PR 提出**: `commit` スキルの形式でローカルコミット後、まず `tachy finish --cwd .tmp/worktrees/<slug> --title "<Conventional Commits>" --summary "<1〜3行要約>" --dry-run` で差分と `.github/workflows/**` 非含有を確認し、`--dry-run` を外して本実行する。PR 作成後は `link_pull_request` で紐づけ、T3 Code 環境（`watch_pull_request` が使えるトップレベルスレッド）では続けて `watch_pull_request(url: <PR URL>, until: "merged")` を呼んでターンを終える（各 wake 後も継続するため再呼び出し不要。子エージェントからは呼ばない）。非 T3 環境は PR URL を報告し、必要なら `tachy status` で確認する。
   - **通常 PR（CODEOWNERS 非一致）**: `ci-gate` 通過後に 0 Approve で自動 Squash Merge。マージ完了の wake で工程 6 の後始末と完了報告を行う。
   - **保護パス PR（CODEOWNERS 一致）**: `ci-gate` 通過後に Ruleset がブロックし `@applejxd` へレビュー要求。PR URL を報告して待機する（T3 環境では watch を維持したまま待機）。
   - **Approve 後・競合発生の wake**: 自動再開し、コンフリクト解消や再チェック対応が必要なら自動追従して再 `tachy finish`、問題なければマージ完了まで見届ける。
   - **CI 失敗時の自動修正**: `ci_logs`（または `gh run view --log-failed`）で原因特定し、同一 `ai/*` 枝で修正 → 検査 → 独立レビュー → 再 `tachy finish`。自動修正は **最大 2 ラウンド** まで。インフラ障害・flaky が明らかな場合の `ci_rerun` は **最大 1 回** まで（本物の失敗は原因修正）。
   - **`.github/workflows/**` 変更**: 入口と App 権限の両方で拒否されるため人手 push を案内する。
   - **`main` 昇格・実機反映**: `tachy promote`・`chezmoi apply`・`mise run safe-update` は利用者の明示指示があるまで実行しない。
6. **後始末**: worktree 削除前に `git -C <worktree 絶対パス> clean -ndX` を確認し、残したい資料があれば `.tmp/keep/` から本体へ写す。マージ後に `tachy cleanup --verify` を実行する（未マージ close 枝を手動確認後に消すときは `--branch ai/<slug> --allow-squashed`）。PR 提出や承認待ち報告まで済めば（T3 環境では watch を張ってターンを終えた後）、別件の独立作業へ進んでよい。

## 落とし穴

- **worktree の中で完結**: 本体と他 worktree は作業ツリー外で ask（子は拒否）。参照は `git show develop:<パス>`・`git show ai/<slug>:<パス>`、子へ渡す資料は worktree 内へ写す。
- **実機反映は `chezmoi apply`**（未 push がある間の `chezmoi update` は rebase を起こす）。sudo 必須スクリプトで止まる環境では `chezmoi apply --exclude=scripts` を使う。
- **App 秘密鍵を読まない**: `~/.config/dotfiles-ai`・`~/.config/ai-pr` は deny。PR 操作は必ず `tachy` 経由。
- **base 追従**: Ruleset は最新 `develop` を要求する。遅れたら worktree 内で `git fetch origin develop && git rebase origin/develop`（または `merge`）してから再検査・再 `tachy finish`。
