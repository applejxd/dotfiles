# pi-sandbox-toggle（ローカル）

pi のコマンド実行の囲い（`pib`）の切り替え `/sandbox` と、組み込みファイルツール境界ガード・権限連携を担うローカル拡張。Linux（Ubuntu / WSL）専用。

```text
/sandbox            囲いなし → 囲いあり（on）、囲いあり → 囲いなし（off）の切り替え
/sandbox on         囲いあり（通信は開いている）
/sandbox offline    囲いあり（通信を遮断）
/sandbox off        囲いなし（確認が出る）
/sandbox status     シェル隔離・通信状態・組み込みツール制限・承認状態の確認
```

- **組み込みファイルツール境界ガード（P0）**: `PIB_SANDBOX` 有効中は、`bwrap` の外で動く `read` / `write` / `edit` / `grep` / `find` / `ls` に対し、Linux カーネル準拠のセグメント単位 symlink 解決（未作成ターゲットへの dangling symlink も展開）で作業ディレクトリ・`visible`・`hide`・`/proc`（`environ` / `root` / `fd` 等を拒否）・`.git` 制御領域（`modules` 含む）の境界を強制する。
- **範囲限定の権限連携（P1）**: 無条件の全体 `auto-approve` は常時化しない。`@gotgenes/pi-permission-system` の `authorizerChain: ["pi-sandbox"]` リンクとして、囲いが検証済みの間だけ作業領域内の合成 `bash` フロア（安全な `env`・位置引数/`$` 無しの静的 `bash -c`・安全コマンド対象の `find -exec` / `xargs`・クォート外の真のヒアドキュメント等、内側コマンドがポリシー `allow` のもの）と非実在パス引数（`nothing-on-disk`）の `ask` を自動許可する。一方、`external_directory*` で明示 `allow` されていない実在外部パス（未許可の `/usr/include/*` 等を含む）の `ask` は確認を出さず拒否し、明示 `ask`（`gh pr create`・`ssh` 等）は確認のまま残す。
- 全体の `auto-approve` が別途必要な場合のみ `/permission-system:auto-approve on|off`（または `/permission-system` モーダル）を手動で切り替える。
- 仕組み・安全上の扱い・限界・撤去の条件は [docs/spec/sandbox/pi-sandbox-runner.md](../../../../../docs/spec/sandbox/pi-sandbox-runner.md#実行中の切り替え) と [ADR-0040](../../../../../docs/adr/0040-pi-sandbox-session-toggle.md)。
- 試験: `uv run --with pytest --no-project pytest test/test_pi_sandbox_toggle.py -q`
