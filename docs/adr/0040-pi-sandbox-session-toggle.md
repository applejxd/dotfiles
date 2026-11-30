# pi の囲いと YOLO をセッション途中で `/sandbox` で切り替える

- **ステータス**: Accepted（2026-12-01 改定: `@gotgenes/pi-permission-system` `45.0.0` でファイル設定 `yoloMode` が廃止されたことに伴い、YOLO 連動を撤去し囲い切替へ専念）
- **日付**: 2026-11-15（2026-12-01 部分改定）
- **決定者**: applejxd
- **結論**: Linux/WSL 専用ローカル拡張 `pi-sandbox-toggle` で `/sandbox [on|offline|off|status]` を提供し、利用者の明示コマンドだけでコマンド実行の囲い（`PIB_SANDBOX`）を切り替える。モデルから呼べるツールは登録しない。権限の自動承認（`auto-approve`）とは連動せず、必要時は利用者が `/permission-system:auto-approve` で別途切り替える。

> **部分改定（2026-12-01）**: `@gotgenes/pi-permission-system` `45.0.0`（`#1118`）でファイル設定 `yoloMode` が廃止され、セッション単位・メモリ内のみの `auto-approve` へ移行し、`46.0.0`（`#1126`）で旧設定ファイル（`pi-permissions.jsonc`）の読み込みも廃止された。46.1.0 の実装精査の結果、(1) 外部拡張から `AutoApproval` を操作・参照する公開 API やイベントは存在せず、`pi.sendUserMessage` で `/permission-system:auto-approve` を代行送信する経路も pi 1.6.1 `docs/extensions.md` の仕様上ストリーミング中は `deliverAs` 必須・コマンドハンドラ完了を同期待機する仕組みが無いため安全な切替順序（先解除）を保証できない、(2) `registerAuthorizer`（`authorizerChain`）は bounded-delegation envelope で `path` / `external_directory` の `allow` が `defer` され `auto-approve` を再現できず、`config.json` への `authorizerChain` 追加も要る、(3) `pib` で `--auto-approve` を自動付与すると `/sandbox off` で自動解除できず囲いなしの `auto-approve` 状態を作り得るため不採用とした。これにより本 ADR の決定事項 3（YOLO 連動・`PROTECTED_PATHS` 検査・起動時 YOLO 同期・`projectYoloProblem`）を撤去し、`/sandbox` は囲い（`PIB_SANDBOX`）の切替・probe 検証・ステータス表示・`auto-approve` 手動操作の案内へ専念する（案 A）。決定事項 1・2・4 の中核（コマンド入口・probe 検証・排他・`path_write` 保護）は引き続き有効。以下の本文は当初決定の記録を保持しつつ、撤去・変更点を注記する。

## コンテキスト

- 背景: [ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md) では囲いの強さを起動時（`pi` / `pib` / `pib --offline`）に固定しており、文脈を保ったまま囲いを入切できなかった。
- 事実: pi はコマンド起動ごとに `process.env` を読むため、拡張が `PIB_SANDBOX` を書き換えると再起動せず次のコマンドから囲いが切り替わる（pi 1.5.0 で実測）。
- 制約: 既存の公開 package は bash ツール限定で `bg_run`・`!`・GPU を満たさない。`pi-permission-system` の `yoloMode` は外部 API が無く設定ファイルの書き換えが必要になる。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. ローカル拡張が `PIB_SANDBOX` と `yoloMode` を連動切替 | `bg_run`・`!`・子の bash まで一括切替でき GPU も通る | 上流の挙動 4 点に追従が要る | 採用 |
| 2. 公開の実行中切替 package | 自作コードが無い | bash ツール限定で GPU 非対応のため ADR-0036 の問題が戻る | 却下 |
| 3. 別ターミナルから状態ファイルを書き換える | pi 拡張が不要 | pi の中から切り替えられず状態ファイルの保護規則が要る | 却下 |

## 決定事項

選択肢 1 を採用する。[ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md) の「強さは起動時に選ぶ」を部分改定し、「昇格機構を作らない」は維持する。

1. コマンド入口: `home/dot_pi/agent/local-packages/pi-sandbox-toggle` で `/sandbox [on|offline|off|status]` を配る（Linux 専用。引数なしはトグル）。モデルが呼べるツールは登録せず、外すときは確認を出す。
2. 有効化時の検証: `shellPath` が配備先の `pib-shell` であることを検査し、環境変数更新後に試し実行して囲いが効いている印を確認する。失敗時は元に戻す。
3. ~~YOLO 連動の安全順序~~（2026-12-01 撤去）: 当初は `config.json` の `yoloMode` を連動切替していたが、45.0.0 での `yoloMode` 廃止に伴い撤去。囲いの切替では権限設定ファイルを読み書きせず、`/sandbox` の出力で `/permission-system:auto-approve on|off`（または `/permission-system`）による手動切替を案内する。なお囲い・権限設定の制御ファイル（`config.local.json` を含む 10 パス）の明示 `path_write` deny は `test/test_pi_permission_decisions.py` で引き続き固定する。
4. 排他と保護: 切替中の多重起動を断る。`pib-shell` は囲いなし時も元の `PATH` を渡す。`~/.pi/agent/local-packages` を `path_write` deny に含める。

維持費と撤去条件は [ADR-0031](0031-evaluate-existing-extensions-first.md) に記録した。詳細仕様は [pi-sandbox-runner 仕様の「実行中の切り替え」](../spec/sandbox/pi-sandbox-runner.md#実行中の切り替え) を参照。

## 決定の確認方法

- [x] モデル向けツールを登録していないことを単体試験で固定する（`test/test_pi_sandbox_toggle.py`）
- [x] `path_write` で `~/.pi/agent/local-packages` が拒否されることを権限試験で固定する
- [x] `PIB_SANDBOX` の書換で RPC 実行の囲いが切り替わることを実測済み

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 文脈を捨てずに囲いを入切でき、46.1.0 追従後は設定ファイル競合や複数 pi 同時起動時の YOLO 共有干渉も解消され実装が簡素化された |
| 悪い結果 | 素の `pi` からの有効化は `pib` より弱い。確認の自動承認が必要な場合は `/permission-system:auto-approve` を別途操作する手間が生じる |
| 中立 | 既に起動済みの背景ジョブや子エージェントには起動時の囲い状態が残る |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): ローカル拡張としての維持費・撤去条件
- [ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md): 本 ADR が部分改定した囲い本体の方針
