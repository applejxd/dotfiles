# Chezmoi Dotfiles

chezmoi で Windows / Ubuntu / WSL / macOS の dotfiles を管理する個人用リポジトリ。
`home/` 配下が source state で、それ以外は導入・生成・検証用。詳細は [docs/index.md](docs/index.md)。

## 検証

- `mise run verify`（日常。変更に応じた選択実行）
- `mise run verify:all`（コミット前に 1 回。全件。`main` への統合前にも回す）
- `uv run pre-commit run --all-files`（lint / secret scan）

対象別のコマンドと選択規則は [docs/spec/development.md](docs/spec/development.md)。`*.tmpl` は pre-commit が素通りするので `lint_templates.py` も要る。

## 常に守ること

- 公開リポジトリ。私物の環境以外の具体（勤務先・組織の情報）と秘密は、コード・docs・コミットのどこにも書かない。
- **会社プロファイルの機（`chezmoi execute-template '{{ includeTemplate "is-work" . }}'` が `true`、または `~/.pi/agent/AGENTS.md` に「自宅の機だけの指示」が無い環境）では、この `applejxd/dotfiles` に対する Issue・PR の作成・push（`tachy finish` / `submit`・`gh pr/issue create`・`pull_request_create`・`create_issue` 等）を行わない**（ローカルでの切り分けや変更案の提示までに留め、PR・Issue 化は個人環境で行う）。
- `mise run promote`（`scripts/promote_main.py`）・`tachy promote`・`tachy bootstrap`・`tachy init --apply`・`chezmoi apply` は人間専用。明示指示があるまで扱いも許可確認もせず「準備ができた」と報告する。
- **`pi-t3` の `PIB_SANDBOX` 未指定時デフォルトは `off`（opt-in）を不変条件とする**: 利用者の明示承認なしに全スレッド既定 ON へ変更しない（`gh`・`ssh`・`systemctl --user`・Docker・`tachy finish` を使う定期ジョブ・既存スレッドを破壊するため）。
- **PR 作成は `tachy finish`（ボット名義）のみ**: `mcp__t3-code__pull_request_create` は本人名義 PR になり `CODEOWNERS` 保護パスで自己 Approve 不可となるため使わない。
- 生成先（`~/.pi/agent/mcp.json` 等）は触らず source state（MCP は `home/.chezmoitemplates/pi-mcp-servers.toml`）を編集する。
- docs・コメント・コミットメッセージは日本語（Conventional Commits、件名 + 1〜3 行の要約）。`.ps1` / `.ps1.tmpl` は UTF-8 BOM、拡張子なしの `executable_*` は LF、`.cmd` は CRLF。非 Windows で `pytest.skip` される新規テストは増やさない。
- 機能追加の前に標準機能・設定や既存の拡張を評価する。自作は最後の手段で、理由・維持費・撤去条件を記録し利用者の明示承認を得る（[ADR-0031](docs/adr/0031-evaluate-existing-extensions-first.md)）。

## `ai/*` worktree の運用

1. 個人環境の機では `tachy start <slug>` で `develop` を基点に `ai/<slug>` と `.tmp/worktrees/<slug>/` を作り、その worktree 内だけで実装する。`main` / `develop` 直接コミットは hook で拒否。
2. 委譲する場合は契約を worktree 内の `.tmp/keep/plan/<slug>.md` に置き、絶対パスを `cwd` に指定して `worker` を非同期起動する（1 worktree 1 書き手、共有ファイルも担当を一人に絞る）。監査が必要なら子にコミットさせない。
3. 親が検査を再実行し、影響のある差分は独立監査してからローカルコミットする（個別承認は不要）。`tachy finish --dry-run` で提出対象を確認後、`tachy finish` で PR 提出・`watch_pull_request(until: "merged")` で 3 OS CI 通過と Squash Auto-Merge を監視する（CI 失敗時の自動修正は最大 2 ラウンド上限、base 遅延時は `git fetch origin develop` で追従。詳細: [ADR-0044](docs/adr/0044-github-app-auto-merge-and-3os-ci.md) / `ai-pr-pipeline`）。保護パス（`.github/CODEOWNERS`）は PR Approve を待ち、`.github/workflows/**` は人手 push。
4. マージ後は `git -C <worktree の絶対パス> clean -ndX` で消える資料を確かめ、必要なものを `.tmp/keep/` から退避して `tachy cleanup --verify` で片付ける。

## スキル（編集・運用の場面で読む）

- [dotfiles-ops](.agents/skills/dotfiles-ops/SKILL.md): 編集・検証、chezmoi の作法、権限ポリシー、worktree の委譲契約と並列統合、pi 拡張の評価・修理。
