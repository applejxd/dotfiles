# 使い捨て Gitea の E2E と並列リモート

`test/helpers/gitea_sandbox.py` は dotfiles のソースツリーでのみ使うテストヘルパー。Docker 上のループバック専用 Gitea にテストアカウントを作り、token と状態を作業ツリーの `.tmp/` に隔離する。本番認証情報は使わない。

## 自動スモーク

```bash
python3 test/helpers/gitea_sandbox.py smoke --work-dir .tmp/gitea-smoke --disable-actions
```

ダミーの `origin` と実コンテナの `gitea` を分け、Bot の workflow push 拒否・保護パスの未承認停止・承認後の着地・worktree 片付けを検査する。PR 作成と診断・片付けは v2 CLI を呼び、Gitea 固有の Bot 自動マージ予約はテスト側で API を呼ぶ。

## 個別試験

```bash
python3 test/helpers/gitea_sandbox.py up --state-dir .tmp/gitea-e2e --disable-actions
python3 test/gitea_flow_e2e.py --state-dir .tmp/gitea-e2e
python3 test/helpers/gitea_sandbox.py down --state-dir .tmp/gitea-e2e
```

実 Runner 付きは Actions を無効化せず `up` し、`test/gitea_flow_e2e_runner.py --state-dir .tmp/gitea-e2e` を実行する。第 2 remote を既存のテスト用 worktree に接続する場合は `attach --state-dir ... --cwd ... --remote gitea`。診断・提出には `--remote gitea` とテスト専用の `--token-file` を明示する。既存 origin を変更しない。
