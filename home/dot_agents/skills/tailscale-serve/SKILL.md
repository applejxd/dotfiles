---
name: tailscale-serve
description: "開発中の Web サービス（開発サーバ・ダッシュボード・API の試作）を Tailscale の tailnet の中だけへ公開する・外す手順。`tailscale serve` の構文の確かめ方、WSL の機での Windows 側 `tailscale.exe`、既存の https ポートを上書きしない、公開の片付けを扱う。「tailnet に公開して」「tailscale serve で出して」「公開した URL を教えて」「公開を外して」で使う。インターネットへ出す `tailscale funnel` は利用者が明示したときだけなので、このスキルでは扱わない。"
---

# tailscale-serve

開発中の Web サービスを tailnet の中だけへ公開・解除する手順（方針は自宅の機の常時指示にある）。

## 手順

1. **利用可否の確認**: `tailscale status` が成功するか確かめる。使えない機や別範囲の指示があればそれに従う。
2. **待ち受けと公開**: アプリは `127.0.0.1` で待ち受け、`tailscale serve --bg <ポート>` で公開する（版で構文が違うため実行前に `tailscale serve --help` を確認）。`0.0.0.0` は LAN へ出るので明示時のみ。`100.x` への直接 bind は WSL mirrored で届かない実測（`docs/spec/platform-wsl.md`）があるため避ける。公開 URL は `tailscale serve status` で確認して伝える。
3. **WSL 環境**: WSL に `tailscale` CLI が無い場合は Windows 側の `/mnt/c/Program Files/Tailscale/tailscale.exe` を呼ぶ。WSL から自分の tailnet アドレスへは届かない実測があるため、疎通確認は Windows 側の `curl.exe` で行う。
4. **既存ポート保護**: 公開前に `tailscale serve status` を確認し、使用中の https ポート（443 等）を上書きしない（競合時は `--https=8443` 等の別ポートを使う）。Host ヘッダ検証があるアプリは公開 URL ホスト名を許可する。
5. **制限と片付け**: `tailscale funnel` は利用者明示時のみ。終了時は自分が出したコマンド末尾に `off` を付けて外す。`tailscale serve reset` は全公開を消すため、`status` で他の公開が無いと確認してから使う。
