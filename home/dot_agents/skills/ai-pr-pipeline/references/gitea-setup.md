# Gitea セットアップ手順

## 認証と CI

`tachy` は `gt`（gitea-cli v2.0 以上）の認証を T3 Code の PR / Issue 監視と共用する。別の平文トークンを配備する必要はない。

1. 人間が `gt auth login --host <URL>` を実行し、保存先に OS キーリングを選ぶ。PAT（個人用アクセストークン）を使う場合、`tachy` の最小スコープは `read:user` と `write:repository`。Issue 監視など他用途のスコープは別途確認する。
2. HTTP(S) remote は `gt auth setup-git --host <URL>` で Git の認証も設定する。SSH remote の Git 操作は SSH 鍵を使う。
3. `tachy doctor --forge gitea --json` で `auth_status` が `ok`、`auth_source` が期待する `gt:<user>@<URL>` であることを確認する。保護を操作するには repo の管理者権限が別途必要。
4. Gitea Actions と Runner を用意し、`pull_request` で実際の検査が走るようにする。

通常は `gt` のアクティブなアカウントを使う。専用ボットに分ける場合は、ボットの資格情報で別途ログインし、`gt` の直接操作では `--user <bot>`、`tachy` では `GITEA_CLI_USER=<bot>` で選ぶ。Git の push / fetch もボットで統一するには、その repo で `gt auth setup-git --host <URL> --local --user <bot>` を実行する。`GITEA_CLI_USER` だけでは SSH 鍵や Git の既存設定は切り替わらない。

PAT の失効・漏えい時は人間が Gitea 側で失効させ、`gt auth login --host <URL>` で資格情報を入れ直す。期限による更新では、新しい資格情報で疎通を確認してから古い PAT を失効させる。トークンをチャット・ログ・Git に貼らない。

E2E や個別上書きは `GITEA_TOKEN`、`--token-file`、ローカルの `repos.toml` の `token_path`、`GITEA_TOKEN_FILE` の順で優先される。PAT も `GITEA_CLI_USER` も明示せず、`gt` の資格情報を使えない場合だけ、既存の `~/.config/gitea-flow/token` にフォールバックする。旧 `~/.config/ai-pr` は自動探索せず、ポリシーも緩和しない。平文 PAT の手渡しを通常の復旧手順にはしない。

## `tachy doctor` の結果別対処

| `auth_status` | 意味 | 対処 |
| --- | --- | --- |
| `ok` | API 認証・repo 到達に成功 | `auth_source` と `hints` を確認 |
| `not_configured` | 利用できる認証がない | `gt auth login --host <URL>` |
| `policy_denied` | 読み取り拒否、または隔離の可能性 | ホスト側か通常端末で確認 |
| `auth_rejected` | 資格情報・スコープが拒否された | 再ログインし、PAT のスコープを確認 |
| `scope_insufficient` | `gt` トークンに必須スコープがない | `write:repository` と `read:user`（または `write:user`）付きの PAT で `gt auth login --host <URL>` を再実行 |
| `repo_forbidden` | 認証は成功したが repo に届かない | repo 名・コラボレータ設定を確認 |
| `repo_no_push` | repo への push 権限がない | repo の管理者に書き込み権限を確認 |
| `connection_error` | 通信できない | URL・ネットワーク・TLS を確認 |
| `error` | その他の設定・API エラー | `problems` を確認 |

`gt` 経由では `doctor --json` の `gt.scopes` と `gt.verified` に、`gt auth status --verify` で取得したスコープと検証結果が出る。`all` / `write:all` は必須スコープを満たす。スコープが取得できない場合（古い Gitea など）は、API 疎通と repo 権限の結果で診断する。

HTTP(S) remote で Git の credential helper が未設定なら、`ok` でも `hints` に `gt auth setup-git` が出る。`doctor` は Git の push を試さない。

## 新規リポジトリ

AI は `tachy init --forge gitea --tier fast --emit-only` で最小 CI を準備する。リポジトリ作成と初回 push が必要なら、接続先と所有者を確認した人間が `tachy init --forge gitea --tier fast --create --apply` を実行する。既に保護があるリポジトリでは、保護を弱めず PR 経由で設定を導入する。

日常の提出は [fast の運用](gitea-flow.md) を参照。Gitea の保護名は実際の Runner が発行した名前を確認する。matrix などで自動導出できないときは人間が `init --apply --check '<名前>'` で明示するか、`pr --mode client` を使う。
