# pi の囲いと YOLO をセッション途中で `/sandbox` で切り替える

- **ステータス**: Accepted（要改定: `@gotgenes/pi-permission-system` `45.0.0` でファイル設定 `yoloMode` が廃止されたため、YOLO 連動部は別タスクで追従予定。2026-12-01 追記）
- **日付**: 2026-11-15
- **決定者**: applejxd
- **結論**: Linux/WSL 専用ローカル拡張 `pi-sandbox-toggle` で `/sandbox [on|offline|off|status]` を提供し、利用者の明示コマンドだけで囲いと `yoloMode` を連動切替する。モデルから呼べるツールは登録しない。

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
3. YOLO 連動の安全順序: 入れるときは「囲い → YOLO」、外すときは「YOLO → 囲い（ターンの切れ目待ち）」。YOLO を入れるのは制御ファイル 9 件の `path_write` が実効方針で明示 deny だと `checkPermission` で確かめられたときだけ。起動時にも囲い状態へ揃え、前回の YOLO を持ち越さない。
4. 排他と保護: 切替中の多重起動を断る。`pib-shell` は囲いなし時も元の `PATH` を渡す。`~/.pi/agent/local-packages` を `path_write` deny に含める。

維持費と撤去条件は [ADR-0031](0031-evaluate-existing-extensions-first.md) に記録した。詳細仕様は [pi-sandbox-runner 仕様の「実行中の切り替え」](../spec/sandbox/pi-sandbox-runner.md#実行中の切り替え) を参照。

## 決定の確認方法

- [x] モデル向けツールを登録していないことを単体試験で固定する（`test/test_pi_sandbox_toggle.py`）
- [x] `path_write` で `~/.pi/agent/local-packages` が拒否されることを権限試験で固定する
- [x] `PIB_SANDBOX` の書換で RPC 実行の囲いが切り替わることを実測済み

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 文脈を捨てずに囲いを入切でき、囲い中は YOLO 連動で確認の手間が減る |
| 悪い結果 | `yoloMode` は設定ファイル共有のため複数 pi 同時起動時に干渉し得る。素の `pi` からの有効化は `pib` より弱い |
| 中立 | 既に起動済みの背景ジョブや子エージェントには起動時の囲い状態が残る |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): ローカル拡張としての維持費・撤去条件
- [ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md): 本 ADR が部分改定した囲い本体の方針
