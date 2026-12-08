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
- 個人環境の機では、実装は `tachy start <slug>` で作った `ai/<slug>` worktree（`.tmp/worktrees/<slug>/`）で行い、検証・独立監査の後はローカルコミットに個別承認を求めない。`tachy finish` で PR 提出・3 OS CI 通過後に Squash Auto-Merge する（[ADR-0044](docs/adr/0044-github-app-auto-merge-and-3os-ci.md)。`main` / `develop` 直接コミットは hook で拒否）。保護パス（`.github/CODEOWNERS`）は PR Approve を待ち、`.github/workflows/**` は人手 push。
- `tachy promote`・`tachy init --apply`・`chezmoi apply` は人間専用。明示指示があるまで扱いも許可確認もせず「準備ができた」と報告する。
- 生成先（`~/.pi/agent/mcp.json` 等）は触らず source state（MCP は `home/.chezmoitemplates/pi-mcp-servers.toml`）を編集する。
- docs・コメント・コミットメッセージは日本語（Conventional Commits、件名 + 1〜3 行の要約）。
- 機能追加の前に既存の拡張・標準機能・設定を先に評価する。自作は最後の手段で、理由・維持費・撤去条件を記録し利用者承認を得る（[ADR-0031](docs/adr/0031-evaluate-existing-extensions-first.md)）。

## スキル（編集・運用の場面で読む）

- `dotfiles-conventions`: このリポジトリのファイルを編集・検証するときの規則（検証の限界・Windows 実機・chezmoi の作法・docs・試験の登録・`krun`）。
- `chezmoi-usage`: chezmoi 本体の知識と落とし穴（属性・特殊ファイル・scripts の実行条件と適用順序・テンプレート・`update` / `diff` の限界・`inconsistent state`）。
- `feature-orchestration`: `ai/*` worktree の起票・worker への委譲・並列実装・`tachy` による PR 提出・片付け。
- `pi-extension-dev`: pi の機能を足す・直すときの進め方（既存の拡張・設定の評価が先。自作は最後の手段）。
