---
name: github-operations
description: "GitHub の issue・PR・Projects v2 を gh CLI で管理する。作成・編集・コメント・状態変更・Project フィールド更新と、そのための対象確認に使う。「issue を作って」「PR にコメントして」「issue を閉じて」「Project のステータスを変えて」で使う。公開 OSS の実装・互換性・修正された版の調査や、調査結果の docs への記録（sdd-docs の領分）には使わない。"
---

# github-operations skill

> **fork しない（`context: fork` / `agent` を付けない）。** 不足情報の質問・実行前の承認・
> 親会話の参照が要るため。

操作はすべて `gh` の直接呼び出しで行う（書き込みをスクリプトに包まない。権限層がコマンドを見て判定できるようにするため）。T3 Code 環境で組み込みの `pull_request_*` / `ci_logs` / `ci_rerun` 等が使える場面ではそちらを優先し、Projects v2 や `gh` 固有操作・CLI 指定時に本スキルを使う。`gh <cmd> --help` に無い注意点だけを記す。

個人の Gitea・GitHub repo（Bot なし）で、変更を CI が緑になってから取り込む（PR 作成・待機・マージ・枝の削除）ときは、この手順ではなく `ai-pr-pipeline` の着地コマンド `gitea_flow.py pr` を使う（確認なし）。以下の `gh pr create` の確認と 3 色検問は、会社 PC・組織の repo 向け。

## 書き込み前（権限確認との分担）

- 権限の正本は `home/.chezmoitemplates/pi-permission-policy.json`（変更系 `gh` は ask、token 取得・ラベル変更・保護規則操作は deny）。拒否時は迂回せず報告して止まり、`gh auth refresh` が必要な場合は利用者に案内する。
- **PR 作成・マージ前の決定論 3 色検問**: 作業枝の PR 作成（`gh pr create` / `pull_request_create`）やマージ（`gh pr merge` / `pull_request_merge`）の前段では、可能な限り `~/.agents/skills/ai-pr-pipeline/scripts/merge_gate.py`（`pre-open` / `pre-merge`、手順: `ai-pr-pipeline` スキルの `references/t3-github-flow.md`）を実行し、🔴赤（`exit 20`）なら操作を止めてローカル修正へ戻り、🟡黄 / 🟢緑なら判定バッジと理由要約を添えて実行する。
- 対象 repo・本文・公開先・変更項目を**会話に示してから**そのまま `gh` を実行する（確認画面には `--body-file` の本文が出ないため先に示す。変更系が allow / 自動承認の環境と分かっているときだけ会話で承認を取る）。
- 破壊的操作（close / delete / archive）は利用者が会話で明示したときだけ行う。事前状態を取得して示し、変更後は読み戻して確認する。

## 失敗を避ける規則

- repo / host を明示する（`--repo OWNER/REPO`、`GH_HOST`）。作業ディレクトリの remote に依存しない。
  PR 作成時は base / head と fork 側を確認する
- REST の取得で `-f` / `-F` を使う場合は `--method GET` を明示する（付けると既定が POST になる）。
  GraphQL はこの規則の対象外で、読み取りには query を使う
- `--paginate` / `--limit` / GraphQL の cursor で打ち切られた結果を「全件」と報告しない。
  件数が上限に達したら続きを取得するか、途中までと明記する
- 読み取りのレート制限は応答（待ち時間）に従って待つ
- 書き込みがタイムアウトしたら成否を決めつけず、読み直してから判断する
- bulk は対象ごとの成否を記録し、部分成功のあとに全件を無条件に再実行しない
- 403 / 404 を「存在しない」と決めつけない（権限・scope・private の可能性がある）

## Projects v2

1. ID 解決（読み取りのみ）: `~/.agents/skills/github-operations/scripts/resolve-project.sh <owner> <project-number>`
   → `project_id` / 各 field の `id` と `options` / `iterations` を JSON で返す。
   応答が想定と違う（totalCount 欠落・取得数不足・未対応の Iteration の形など）ときは失敗する。
   入力 JSON の形は gh のヘルプとソースからの推定で、実 API では未検証
   Project の number と owner を会話内に保持する
2. item 追加: `gh project item-add <number> --owner <owner> --url <issue-url> --format json`
   → 戻り値の `id` が item ID
3. field 更新: `gh project item-edit --project-id <PID> --id <ITEM_ID> --field-id <FID> <値フラグ>`
   （フラグは `gh project item-edit --help`）。bulk や item-edit で足りない場合は `gh api graphql` の mutation

落とし穴と GraphQL 例は `~/.agents/skills/github-operations/references/gh-projects-cli.md`、典型手順は `references/workflows.md`。

## 検証チェック（skill 開発者向け）

- `uv run --with pytest --with pyyaml --no-project pytest test/agents/ -q`
- `mise exec shellcheck -- shellcheck home/dot_agents/skills/github-operations/scripts/executable_resolve-project.sh`
