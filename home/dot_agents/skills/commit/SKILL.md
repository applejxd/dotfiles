---
name: commit
description: "Conventional Commits 形式のメッセージ作成と Git コミットを行う。「コミットして」「commit メッセージを作って」「変更をコミット」と言われたら必ず使う。push・PR の作成・履歴の書き換え（amend・rebase・reset）・ブランチ操作には使わない。"
allowed-tools: Read, Grep, Glob, Bash(git status:*), Bash(git diff:*), Bash(git log:*), Bash(git branch --show-current), Bash(git rev-parse --show-toplevel), Bash(git add:*), Bash(git restore --staged:*), Bash(git commit:*)
---

# Git コミットスキル

> `context: fork` は付けない（会話で決まった対象と制約を引き継ぐため）。

コミットの書式・差分確認・承認提示の手順を定める。承認の要否自体は利用者の指示・`AGENTS.md`・権限設定に従う。**リポジトリの `AGENTS.md` に規約があるときはそれを優先する**（以下の本文書式等は規約が無い場合の既定）。

## コンテキスト収集

補助スクリプトは使わず、直接実行して論理単位ごとに確認する（無関係な変更を混ぜない）:

- `git status --short --branch` / `git diff --cached` / `git diff` / `git diff HEAD`
- `git branch --show-current` / `git rev-parse --show-toplevel` / `git log --oneline -10`

コミット依頼時、ルートに `docs/change/` がある場合は、コミット前に活動中案件へ経緯を反映する（判断・除外条件: `references/docs-sync.md`）。

## 実行手順

1. **メッセージ作成**: Conventional Commits 形式で作成する（詳細: `references/conventional-commits-spec.md`）。メッセージ作成のみの依頼なら対象ファイルとメッセージ案を提示して終了する。
2. **ステージ前の確認**: `git diff --cached` と `git diff` の両方を確認する（`git diff HEAD` だけでは index が見えない）。次のいずれかなら add / 解除せず止めて選択肢とメッセージ案を一括で尋ねる（尋ねられない文脈では呼び出し元へ返す）:
   - 対象外のステージ済み変更、または対象外の変更が対象ファイルに混在している
   - 対象ファイルの index と作業ツリーの両方に差分がある（部分ステージの上書き防止）
3. **ステージ**: 問題なければ対象ファイルをパス明示でステージする（誤ステージは `git restore --staged -- <パス>`）。

   ```bash
   git add -- <対象ファイル...>
   ```

4. **承認提示（必要な場合のみ）**: チャット承認が要るときは [承認時の提示](#承認時の提示) の形でステージ内容とメッセージ全文を示す（承認不要なら追加で尋ねない）。
5. **コミット実行**: 直前に `git diff --cached --name-only` と `git diff --cached` が確定した対象・監査済み差分と一致するか確認する。`git add` と `&&` で連結せず単独で実行する（環境ごとの確認機構の差でコミット単体の確認が効かなくなるのを防ぐため）。

   ```bash
   git commit -m '<件名>' -m '<本文>'
   ```

6. **事後確認**: `git status --short` と `git log -1 --oneline` で確認する。

## スタイル規範（リポジトリ規約が無い場合の既定）

- **言語**: ① 明示指定 → ② ルート直下の `README*` に日本語が 1 文字でもあれば日本語 → ③ それ以外は英語。
- **件名**: 命令形・**72 文字以内**・文末ピリオドなし。事実のみを簡潔に書く。
- **定量主張**: 測定済みの数値のみ許可。未測定の見込み・推定（`~30% expected` 等）は禁止。
- **本文**: 件名の後に空行を置き、箇条書き（最大 5 項目、1 項目 1 行約 100 文字、全体約 120 語 / 400 文字以内）で「何を・なぜ・影響」を書く。詳細経緯は `docs/` や案件 ID への参照に留める。
- **PR Squash 運用（`tachy finish` 等）**: `ai/*` 等の作業ブランチ内の途中コミットは作業単位でよく、本文規約は統合時の PR タイトル・Squash 要約に適用する。

```text
<type>(<scope>): <subject>

- Motivation: <why>
- Change: <what>
- Impact: <effect>  # 測定済みのときのみ
```

## 承認時の提示

コミット 1 件につき 1 ブロック（リポジトリ・ブランチ・対象・メッセージ全文）で提示する。複数リポジトリ時は先頭に `計 <N> コミット / <M> リポジトリ` を置く（詳細: `references/approval-format.md`）。

## 禁止事項

- `git add .` / `git add -A` / `git commit -a` による無関係な変更の混入（`feature-orchestration` 等の工程が明示する場合を除く）
- 明示依頼のない `git commit --amend`、未測定の数値主張（hook 回避 `--no-verify` / `-n` と AI 共同著者タグ・生成ツール宣伝リンクは権限層および Git hook でも拒否される）
