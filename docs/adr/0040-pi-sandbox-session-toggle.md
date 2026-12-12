# pi の囲いと YOLO をセッション途中で `/sandbox` で切り替える

- **ステータス**: Accepted（2026-12-01 改定で `yoloMode` 連動を撤去、2026-12-12 改定で組み込みファイルツール境界ガードと `authorizerChain: ["pi-sandbox"]` による範囲限定連動を追加）
- **日付**: 2026-11-15（2026-12-01・2026-12-12 部分改定）
- **決定者**: applejxd
- **結論**: Linux/WSL 専用ローカル拡張 `pi-sandbox-toggle` で `/sandbox [on|offline|off|status]` を提供し、① 利用者の明示コマンドだけでコマンド実行の囲い（`PIB_SANDBOX`）を切り替える（ツール未登録）、② `PIB_SANDBOX` 有効中は `bwrap` 外で動く組み込みファイルツール（`read`/`write`/`edit`/`grep`/`find`/`ls`）にもカーネル準拠 symlink 解決（dangling symlink 含む）で同一境界を強制する、③ 無条件の全体 `auto-approve` は常時化せず、`@gotgenes/pi-permission-system` の `authorizerChain: ["pi-sandbox"]` で検証済み囲い内の通常開発操作だけを `ask` ゼロにし外部実在パスは拒否する。

> **部分改定（2026-12-01 / 2026-12-12）**:
>
> - **2026-12-01**: `@gotgenes/pi-permission-system` `45.0.0`（`#1118`）でファイル設定 `yoloMode` が廃止されセッション単位の `auto-approve` へ移行し、`46.0.0`（`#1126`）で旧設定読込も廃止された。外部から `AutoApproval` を安全に連動解除する公開 API が無いため、無条件の `auto-approve` 連動（`pib --auto-approve` 自動付与や `sendUserMessage` 代行）は不採用とし `yoloMode` 書換えを撤去した。
> - **2026-12-12（P0・P1 最小整備）**: 実践投入に向け、全体 `auto-approve` を使わずに「外側の死角封鎖（P0）」と「境界内の通常開発 `ask` ゼロ化（P1）」を両立させた。(P0) `pi-sandbox-toggle` の `tool_call` で `pi-sandbox-runner --policy-json`（`runner.local.toml` 含む）を読み、未作成末端の dangling symlink まで展開して作業領域外・秘密・`.git` 制御領域を拒否する（あわせて `pi-permission-policy.json` の `path_write` deny に `*/.git/{config,config.worktree,hooks}` とシェル起動ファイルを追加）。(P1) Linux の生成 `config.json` にだけ `"authorizerChain": ["pi-sandbox"]` を注入し、probe 検証済みの囲い稼働中だけ、内側コマンドがポリシー `allow` かつ外部パスを含まない合成 `bash` フロア（`env`/`xargs`/`find -exec`/`bash -c`/クォート済み heredoc）と `nothing-on-disk` ライセンス付き非実在パス引数を `allow`、ホスト実在の外部パス `ask` を `deny`、明示 `ask`（`gh pr create`・`ssh` 等）を `defer` にする。`/sandbox off` や未検証時は常に `defer` を返し囲い外での無承認実行を起こさない。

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
3. 範囲限定の権限連動とファイルツール境界ガード（2026-12-01 旧 `yoloMode` 撤去、2026-12-12 再設計）: 設定ファイルを書き換える全体自動承認は行わず、① `PIB_SANDBOX` 有効中の組み込みファイルツール境界ガード（dangling symlink 展開・`runner.local.toml` 反映）と、② Linux 限定の `authorizerChain: ["pi-sandbox"]` による検証済み囲い内の合成 `bash` フロア・非実在パス引数の自動許可（および実在外部パス `ask` の自動拒否）を行う。囲い・権限・`.git`・シェル起動ファイルの明示 `path_write` deny は `test/test_pi_permission_decisions.py` で固定する。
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
