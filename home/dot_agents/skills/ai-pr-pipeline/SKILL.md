---
name: ai-pr-pipeline
description: "個人の Gitea・GitHub リポジトリで、CI が緑になってからだけ変更を取り込む高速 PR 運用（着地コマンド gitea_flow.py）を回す。PR を出して CI を待ちマージする、CI の無い repo に最小 CI を足す、マージ済みの枝を片付ける、ai:ready の Issue を消化する、が対象。保護を張れない repo と GitHub は CI の完了を待つ方式へ自動で切り替える。専用 App / Bot 運用の repo（dotfiles など）は旧経路の tachy CLI（CODEOWNERS 0 承認ゲート・Auto-Merge・workflow 改ざん防御・専用 Docker Gitea の無人立ち上げ＆スモーク・複数 remote 併用）、会社 PC・組織の GitHub は T3 MCP＋3 色検問を使う。「PR を出して」「CI が通ったら取り込んで」「CI を足して PR を出して」「ai:ready を消化して」「Issue #N を tachy で進めて」「AI の自動マージ環境をセットアップして」「Gitea に PR パイプラインを入れて」「ローカル Gitea でスモークテストして」「tachy の使い方」「ai-pr-pipeline」で使う。単発の既存 Issue/PR 操作（コメント・ラベル等）は github-operations を使う。"
---

# ai-pr-pipeline

**振り分け（ADR-0047）**: 個人の repo（Gitea・GitHub。Bot・`CODEOWNERS` を使わない）は、着地コマンド `scripts/gitea_flow.py`（`pr` で CI が緑になってから着地、`pr --fix` で CI の無い repo にも対応、`cleanup`・`issues`）と [`references/gitea-flow.md`](references/gitea-flow.md) を使う。会社 PC・組織の GitHub repo は、組織の規則に従って下の T3 MCP＋`merge_gate.py`。`dotfiles` と専用 App / Bot 運用の repo は、下の `tachy`。第三者の repo と remote なしは対象外。

会社 PC・組織の GitHub repo（専用 Bot 不可・単一 `main` の GitHub Flow）では **T3 Code 標準 MCP ＋ 決定論的 3 色検問 `scripts/merge_gate.py`** を第一選択とし、実行前に [`references/t3-github-flow.md`](references/t3-github-flow.md) を読む。既存の専用 App / Bot 運用リポジトリ（`dotfiles`・Gitea 並列検証等）では引き続き `tachy` を使い、実行前に [`references/cli-and-ops.md`](references/cli-and-ops.md) を読む（`tachy` は段階縮退対象、後方互換維持）。

| 入口 | 用途 |
| --- | --- |
| `merge_gate.py stamp-verify` / `record-review` | クリーンな `HEAD^{tree}` の検証印と独立 `reviewer` 証跡を `.tmp/review/evidence.json` へ原子記録 |
| `merge_gate.py pre-open` / `pre-merge` | 出口 2 扉の決定論 3 色検問（🟢緑 `0` / 🟡黄 `10` / 🔴赤 `20`、fail-closed・会社 PC 含む全 OS 対応） |
| `tachy detect` / `doctor` / `doctor --sandbox` | 対象リモートの判別・診断 / 隔離 Opt-In 前 5 点実機プローブ |
| `init --emit-only` / `init` / `init --profile <...>` | remote 非依存の `CODEOWNERS`+CI 生成（AI 可・`ask` 0 回） / ローカル初期化 / 標準プロファイル初期化 |
| `bootstrap` | 専用 App / Bot 運用の経路で、新規 Gitea を 0→1 開通（remote 推論→空リポ作成→初回 push→保護適用・人間 TTY 専用）。個人の Gitea repo は `gitea_flow.py create` |
| `issues --json` | `ai:ready` の未着手キュー |
| `start <slug>` / `start --issue <N>` | `ai/<slug>` の worktree 作成 |
| `list` / `status` / `status --metrics` | 進行中の枝・PR・CI の確認 / 驚きゲート影運用集計と `enforce` 昇格判定 |
| `finish --dry-run` / `finish` (`submit`) | 事前確認 / 秘密走査・驚きカード自動判定・非強制 push・PR・自動マージ予約 |
| `ship-tree` | 無菌 `pib` worktree の `HEAD^{tree}` だけを再構成して自動公開（`systemd.path` 監視対応） |
| `cleanup --verify` | マージ後の片付け |
| `promote` | main 昇格（人間専用） |

## 安全境界

- **GitHub Flow ＋ T3 MCP ＋ `merge_gate.py`（標準経路）**: 公開前（`pre-open`）と着地前（`pre-merge`）で必ず `merge_gate.py` を実行し、🔴赤（`exit 20`）では `pull_request_create` / `pull_request_merge` を呼ばず自動停止する。🟢緑（`exit 0`）では理由 0 件を 1 行示して、🟡黄（`exit 10`）では理由要約 1〜3 行を示して利用者に会話で確認してから、書込 MCP へ進む（`pull_request_create` / `pull_request_merge` はグローバル `allow` で権限の確認は出ない。ADR-0047 §2。push 先は全 repo 共通の pre-push ガードが止める）。
- **既存 `tachy` 経路（専用 App / Bot 運用リポ・`dotfiles`）**: 専用 App / Bot の最小権限を使い、人間の認証は渡さない。AI は `ai/*` PR のみ。保護枝への直 push・非 FF・削除はサーバで禁止する。
- 必須 CI 通過で 0 承認 Squash Merge。ただし保護パスと全 `CODEOWNERS` 候補パスには人間の Approve が要る。古い承認は無効化し、GitHub の CI で `codeowners/errors` 0 件を確認する。
- （専用 App / Bot 運用の経路の話。個人の Gitea repo は `gitea_flow.py create` から AI が実行し、`tachy bootstrap` は要らない）workflow push はサーバで AI を拒否。本番の `bootstrap` / `init --apply` と workflow push は人間に委ねる（新規 Gitea は AI が `init --emit-only --emit-ci python-uv` 〜ローカル初回コミットまで `ask` 0 回で終え、人間が最後に `tachy bootstrap` 1 行を実行する）。専用 Docker Gitea は下の隔離手順で無人実行する。
- 独立 `reviewer` は `external_directory: deny` で `~/.agents/skills/` を直接読めない。監査でスキル仕様を参照させる場合は権限を緩めず、必要な抜粋を worktree 内の `.tmp/review/` へ置いて渡す。

## 読む手順

- **個人の repo（Gitea・GitHub。Bot なし）で CI が通った変更だけ取り込む**: [高速 PR 運用](references/gitea-flow.md)。
- **会社 PC・組織の repo・単一 `main`**: [GitHub Flow ＋ T3 MCP ＋ 3 色検問](references/t3-github-flow.md)。
- 既存 `tachy` 本番セットアップ: [GitHub](references/github-setup.md) / [Gitea](references/gitea-setup.md)。`CODEOWNERS` は共用しない。
- ローカル Docker・並列 remote・E2E: [Gitea 専用環境](references/gitea-parallel-sandbox.md) を最初に読む。
- `ai:ready` または明示 `#N` のみ着手: [Issue 駆動の手順](references/issue-driven-workflow.md)。
