# 会社の機だけの指示

## 個人用 dotfiles リポジトリへの Issue・PR 作成禁止

- 会社プロファイルの環境から、個人用公開リポジトリ `applejxd/dotfiles`（およびその chezmoi ソースツリー `~/.local/share/chezmoi`・worktree）に対して **Issue や Pull Request の作成・push（`tachy finish` / `tachy submit`、`gh pr create`、`gh issue create`、T3 Code の `pull_request_create` / `create_issue` 等を含む）を行わない**（勤務先環境の情報混入や会社端末からの公開リポジトリ書き込みを防ぐため。他リポジトリでの通常の業務作業は妨げない）。
- 会社環境で `dotfiles` の改善点・不具合を見つけた場合や変更を試作した場合は、リモートへの Issue 起票や PR 提出は行わず、原因・変更案（またはローカル検証結果）を会話で報告するに留める。
