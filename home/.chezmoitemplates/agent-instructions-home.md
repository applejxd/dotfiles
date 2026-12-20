# 自宅の機だけの指示

## 開発中の Web サービス

- `tailscale status` が成功する機では `tailscale serve status` で使用中の HTTPS ポートを確認し、上書きしない（競合時は `--https=8443` 等）。アプリは `127.0.0.1` で待ち受け、`tailscale serve --bg <ポート>` で **tailnet 内だけに公開**し、`status` で URL を確認する。
- `0.0.0.0` と `tailscale funnel` は利用者明示時のみ。tailnet 端末は本人所有のみのため、事前の確認・警告は要らない。WSL に CLI が無ければ `/mnt/c/Program Files/Tailscale/tailscale.exe` を呼び、疎通確認は Windows 側の `curl.exe` で行う。
- 終了時は出したコマンドの末尾に `off` を付けて解除する。`tailscale serve reset` は `status` で他の公開が無いと確認したときだけ使う。

## 個人の repo で変更を取り込むとき

- 個人の Gitea・GitHub の repo は、`python3 ~/.agents/skills/ai-pr-pipeline/scripts/gitea_flow.py pr --wait 900` で、push・PR 作成・CI が緑になるまでの待機・squash マージ・枝の削除までを 1 回で行う。手順は `ai-pr-pipeline` スキルの先頭の振り分けと `references/gitea-flow.md` に従う。確認は要らない。
- `dotfiles` と専用 Bot 運用の repo だけは、従来どおり `tachy finish` を使う。
