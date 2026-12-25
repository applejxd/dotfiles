# GitHub Flow（単一 `main`）＋ T3 Code 標準 MCP ＋ 決定論的 3 色検問（`merge_gate.py`）

自宅（Private / Public）と会社 PC（Org 制約：専用 Bot 不可・`CODEOWNERS` / Branch Protection 変更不可）の双方で、新規リポジトリへの導入コストゼロ・GitHub Flow 1 本で大量 PR を安全に回す標準運用手順（配布元リポジトリの `docs/adr/0046-github-flow-t3-mcp-and-three-color-merge-gate.md`・`docs/spec/merge-gate.md` を参照）。

> **T3 と checked の検問**: `tachy pr` の checked は公開前検問を必ず行い、CI を待つ場合は着地前検問も行う。組織規則で T3 の forge 操作が必要なときは `tachy check` で検問を通し、組織指定の手段で提出する。`dotfiles` には個人機からのみ `strict` の `tachy pr`（App 名義）を使う。

手動マージ（`auto_merge = false` または `--no-auto-merge`）の checked では、既定の `ci_policy = "auto"` で workflow を検出できなければ、`tachy pr` は `pre-open` → push → PR 提出で正常終了する。workflow があれば従来どおり CI を待ち、`pre-merge` まで実行する。`pre-open` の黄理由が `PEER_REVIEW_REQUIRED` だけなら PR を出せるが、同僚 Approve を省くものではない。他の黄理由は通常どおり停止する。以下は T3 の forge 操作で CI を待つ場合の流れ。

## 全体フロー（出口 2 扉の 3 色信号機検問）

| 段階 | 実行内容 | 使用ツール |
| --- | --- | --- |
| 1. 作業枝実装・検証 | `main` 起点の作業枝（または T3 worktree）で実装・テスト通過・ローカルコミット | `git` / プロジェクトの検証コマンド |
| 2. 検証ツリー印・独立監査 | クリーンな `HEAD^{tree}` に検証印を打ち、独立 `reviewer`（`context: "fresh"`）の監査結果を記録 | `merge_gate.py stamp-verify` / `record-review` |
| 3. **扉 1: 公開前検問（`pre-open`）** | 秘密・`base` ズレ・`tree_hash`・Reward Hacking（`.skip` / `\|\| true` / テスト・アサーション減 / ゴールポスト）を決定論判定 | `merge_gate.py pre-open` |
| 4. PR 作成・CI 監視 | 🔴赤なら停止。🟢緑 / 🟡黄なら 3 色バッジと理由 1〜3 行を提示して PR 作成→監視 | `pull_request_create` / `link_pull_request` / `watch_pull_request` / `ci_logs` |
| 5. **扉 2: 着地前検問（`pre-merge`）** | `pull_request_read` の結果を `.tmp/review/pr.json` へ保存し、`expectedHeadSha`・CI 全緑・競合なし・証跡一致を最終判定 | `pull_request_read` → `merge_gate.py pre-merge` |
| 6. マージ実行 | 🔴赤なら停止。🟢緑 / 🟡黄ならバッジと理由を提示し、`expectedHeadSha` 付きでマージ | `pull_request_merge` |

## コマンド手順（全 OS・会社 PC 共通、`ask` 0 回で実行可）

Linux / macOS / WSL は `python3`、Windows は `py -3` を使う。`--evidence` と `--pr-json` は `<repo>/.tmp/` 配下の相対パスのみ指定できる。

```bash
# 0. リモート base の最新状態を取得し、対象リポの実可視性を確認する（未確認のまま --visibility private を渡さない）
git fetch origin main
gh repo view --json visibility

# 1. ローカル検証通過＋コミット確定後、クリーンな HEAD^{tree} に検証印を記録
tachy check stamp-verify \
  --command "pytest -q"

# 2. 独立 reviewer（fresh context）監査完了後、対象コミット SHA を明示して結果を記録
tachy check record-review \
  --verdict approve \
  --reviewed-commit <検証済みHEADの40桁SHA> \
  --blocking-findings 0 \
  --summary "独立監査通過"

# 3. 扉 1: 公開前検問（PR 作成直前。--visibility は手順 0 で実測した値のみ指定、未確認時は省略して unknown=黄 扱い）
tachy check pre-open \
  --base-ref origin/main \
  --visibility <private|public|internal>

# 4. PR 作成（pull_request_create）→ 監視（watch_pull_request）→ pull_request_read で最新状態を取得し、
#    応答 JSON（または gh pr view <N> --json state,isDraft,headRefOid,baseRefName,mergeable,mergeStateStatus,reviewDecision,statusCheckRollup）を
#    write ツールまたはリダイレクトで .tmp/review/pr.json へ保存し、リモート base も再 fetch する
git fetch origin main

# 5. 扉 2: 着地前検問（PR マージ直前。--expected-head-sha には pull_request_merge に渡すのと同一の headSha を明示指定）
tachy check pre-merge \
  --base-ref origin/main \
  --pr-json .tmp/review/pr.json \
  --expected-head-sha <pull_request_mergeへ渡すheadSha>
```

## 3 色信号機の行動規約

| 判定 | 終了コード | エージェントの行動 |
| --- | --- | --- |
| **🟢 GREEN** | `0` | 理由 0 件であることを 1 行提示し、次の T3 MCP（`pull_request_create` / `pull_request_merge`）へ進む |
| **🟡 YELLOW** | `10` | 人間 1 タップ承認・同僚レビュー待ち。`yellow_reasons` を 1〜3 行で明示し、利用者に会話で承認を得てから書込 MCP へ進む（`pull_request_create` / `pull_request_merge` はグローバル `allow` のため、権限の確認は出ない）。会社 Org で同僚レビュー必須（`PEER_REVIEW_REQUIRED`）の場合は同僚 Approve を待つ |
| **🔴 RED** | `20` | **自動停止**。`pull_request_create` / `pull_request_merge` を呼ばず、`red_reasons` に従ってローカル修正（`base` 追従・秘密除去・再検証・再レビュー）へ戻る |

## 運用上の禁止事項と注意点

- **コード変更での `REVIEW_EVIDENCE_MISSING` 丸投げ禁止**: 独立 `reviewer` 監査が委譲禁止されている場合や数行の純粋文書修正を除き、未監査のまま人間承認へ流さない。
- **独立 `reviewer` への証跡共有**: `reviewer` は `external_directory: deny` のため `~/.agents/skills/` を直接読めない。監査に検問 JSON を渡す場合は `.tmp/review/` 内に保存してそのパスを渡す。
- **単調強化のリポ設定（任意）**: 会社 Org や公開リポジトリでは、`git config --local mergegate.requirePeerReview true` や `git config --local mergegate.visibility public`、`git config --local --add mergegate.forbiddenPattern '<正規表現>'` を人間端末で設定しておくと、CLI 引数から弱体化できない（AI からの `git config` 書込は `pi-permission-policy.json` で `deny`）。
- **CI 失敗時の自動修正上限**: 既存方針と同じく最大 2 ラウンドで止め、原因が絞れない・workflow 変更が必要・仕様判断が必要なら人間へ返す。
