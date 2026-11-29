# chezmoi init を前提にした設計を許容する

- **ステータス**: Accepted
- **日付**: 2026-11-14
- **決定者**: applejxd
- **結論**: `chezmoi.toml` でしか実現できない機能（`hooks`・`interpreters` など）は `chezmoi init` を前提にしてよい。ただし更新手順に `init` を含め、`init` を省いても壊れない形を保つ。

## コンテキスト

- 背景: [CHG-0008](../change/closed/0008-raspi-branching.md) では、`[data]` に置いた Raspberry Pi 判定が `chezmoi update` で更新されず実害が出たため、「`init` 前提にしない」を規約にしていた。
- 問題: `.chezmoiremove` 対象と同名の Git 管理外ディレクトリが source に残ると `inconsistent state` で `apply` が全体停止する。事前検査より前に動くのは `chezmoi.toml` の `hooks.read-source-state.pre` だけで、`init` なしでは有効化できない。
- 制約: `chezmoi update` 単体は設定を再生成しないため、他ホストへ行き渡るまでの安全性を保つ必要がある。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. `chezmoi.toml` 固有機能に限り `init` 前提を許容 | 残骸掃除フックや Python shim 解決を標準機能で組める | 更新時に `--init` が要る | 採用 |
| 2. `init` 依存を一律禁止し続ける | `chezmoi update` だけで常に挙動が揃う | `hooks` などの標準機能が使えない | 却下 |

## 決定事項

選択肢 1 を採用する。

1. `chezmoi.toml` でしか実現できない機能（`hooks`・`interpreters` 等）は `chezmoi init` を前提にしてよい。
2. 更新手順には `init` を含める（`chezmoi update --init` または `mise run safe-update`）。
3. `init` を忘れても壊れず黙って誤動作しない形にする（機能が効かないだけで既存の `apply` は通る）。前提にした理由を `docs/spec/` に書く（例: [source 側の残骸の掃除](../spec/structure.md#source-側の残骸の掃除)）。
4. 機械ごとの判定（Raspberry Pi・会社 PC 等）は引き続き `.chezmoitemplates/` へ置き、`apply` のたびに評価させる（`[data]` には置かない）。

## 決定の確認方法

- [x] `home/.chezmoi.toml.tmpl` の `hooks.read-source-state.pre` が残骸掃除を呼び、失敗時も `|| true` で `apply` を止めないこと
- [x] README と [安全更新仕様](../spec/automation-pipeline.md) の更新手順に `init` が含まれていること

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 設定ファイル経由でしか組めない標準機能（`hooks` 等）を活用できる |
| 悪い結果 | 他端末で 1 回 `init` を通すまで設定由来の新機能が効かない |
| 中立 | chezmoi 本体が `update` で自動再生成するようになったら本制約を見直す |

## 関連 ADR

- [ADR-0003](0003-require-python-311-for-agent-configuration.md): `[interpreters.py]` の設定
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): `init --force` を含む安全更新 CLI
