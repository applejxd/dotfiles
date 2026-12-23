# GitHub セットアップ手順

個人の `fast` / `checked` は既存のユーザー認証と CI を使う。`strict` の GitHub App 導入は管理者が行う。App の権限は `contents: write`・`pull_requests: write`・`metadata: read`。保護のバイパスと workflows の書き込み権限を与えない。

1. 管理者が対象リポジトリに App をインストールする。秘密鍵と App 設定は `~/.config/<app_profile>/{app.json,app.pem}` に置き、Git やログに出さない。
2. ローカルで `tachy init --tier strict --emit-only --app-profile <名前>` を実行する。`.github/tachy.toml` と `.github/CODEOWNERS` を確認し、保護適用前に対象 base で CODEOWNERS と CI を利用可能にする。
3. 人間端末で `tachy init --tier strict --apply --check <必須チェック名>` を実行し、表示されたリポジトリ名・対象枝を確認する。`--check` は省略できない。`gh` の権限不足時は、GitHub Settings の Rulesets から管理者が適用する。
4. `tachy doctor --json`、次いで別 worktree の `tachy pr --dry-run` で診断する。保護パスを含む PR は Code Owner の承認が必要。

既存保護を弱めない。`dotfiles` 自身の運用は [全体パイプライン仕様](../../../../../docs/spec/automation-pipeline.md) を参照。
