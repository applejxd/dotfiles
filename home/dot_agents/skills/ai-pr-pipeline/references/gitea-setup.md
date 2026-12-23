# Gitea セットアップ手順

## 認証と CI

1. Gitea Actions と Runner を用意し、`pull_request` で実際の検査が走るようにする。
2. 人間が Scoped PAT（Personal Access Token、個人用アクセストークン）を発行する。`tachy` が使う認証は `GITEA_TOKEN`、`--token-file`、`GITEA_TOKEN_FILE`、既定の `~/.config/gitea-flow/token` で指定できる。トークンを本文・ログ・Git に出さない。保護を操作する場合は対象リポジトリの管理者権限が別途必要。
3. `tachy doctor --forge gitea --json` で接続先・権限・保護を確認する。

## 新規リポジトリ

AI は `tachy init --forge gitea --tier fast --emit-only` で最小 CI を準備する。リポジトリ作成と初回 push が必要なら、接続先と所有者を確認した人間が `tachy init --forge gitea --tier fast --create --apply` を実行する。既に保護があるリポジトリでは、保護を弱めず PR 経由で設定を導入する。

日常の提出は [fast の運用](gitea-flow.md) を参照。Gitea の保護名は実際の Runner が発行した名前を確認する。matrix などで自動導出できないときは人間が `init --apply --check '<名前>'` で明示するか、`pr --mode client` を使う。
