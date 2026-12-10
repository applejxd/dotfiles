# 自宅の機だけの指示

## 開発中の Web サービス

- `tailscale status` が成功する機では `tailscale serve status` で使用中の HTTPS ポートを確認し、上書きしない（競合時は `--https=8443` 等）。アプリは `127.0.0.1` で待ち受け、`tailscale serve --bg <ポート>` で **tailnet 内だけに公開**し、`status` で URL を確認する。
- `0.0.0.0` と `tailscale funnel` は利用者明示時のみ。tailnet 端末は本人所有のみのため、事前の確認・警告は要らない。WSL に CLI が無ければ `/mnt/c/Program Files/Tailscale/tailscale.exe` を呼び、疎通確認は Windows 側の `curl.exe` で行う。
- 終了時は出したコマンドの末尾に `off` を付けて解除する。`tailscale serve reset` は `status` で他の公開が無いと確認したときだけ使う。

## 複雑な不具合の修正が膠着したとき

- **膠着の判断**: 同じ失敗に対する修正を 2 回試しても原因を絞る新しい証拠が得られなければ追加編集を止める（仮説を一つ潰せたなら進捗。承認待ち・長時間実行・外部待ちは膠着とみなさない）。
- **独立した診断**: 委譲が禁止されていなければ、`subagent({ action: "list", options: { agentScope: "user", capabilities: true } })` で `oracle` が読み取り専用の Pi の子（ツールは `read`・`grep`・`find`・`ls` の範囲のみ）と確認できなければ起動しない。確認を通った場合だけ `oracle` を 1 回だけ起動する（`async: true`、`options.agentScope: "user"`、`options.context: "fresh"`、モデル未指定）。再現手順・期待値と実測・否定した仮説と根拠・関連ファイルを渡し（事実と推測を分離）、別仮説と仮説を区別できる最小の実験を求める。
- **再開と停止**: 親がその実験を行い、原因を絞れたら修正して元の再現手順や回帰テストで確認する。絞れないか独立診断できなければ、編集を重ねず試したことと未解決点を報告して止める。
