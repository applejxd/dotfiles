# 出典・確かめた版

取得日: 2026-11-14。文書は `twpayne/chezmoi`（<https://www.chezmoi.io/>）と GitHub Releases（v2.68.0〜v2.74.1）、ソースは v2.67.0・v2.74.1 タグを確認。

## 確かめた版

- 隔離実測（`[実測]`）は v2.67.0 のバイナリで実施（`mise` では `chezmoi = "latest"` を採用しているため、実機の版は `chezmoi --version` で確認する）。

## 運用に効く版ごとの差分（v2.67.0 以降）

| 版 | 変更 |
| --- | --- |
| v2.68.0 | `add --new`・`re-add --re-encrypt`。`.chezmoi.sourceFile` が常に相対パス |
| v2.69.2 | `unmanaged` に `--include` / `--exclude` |
| v2.69.4 | **`.ps1` の既定 interpreter が `pwsh` 優先**（無ければ Windows は `powershell`） |
| v2.70.1 | 設定ファイルの未知フィールドを検出。`.chezmoi.rawHomeDir` |
| v2.71.0 | `--error-on-conflict`・`init --revision` / `--tag` |
| v2.72.0 | `shellQuote`・`debugf`・セキュリティ修正（`..` パス拒否等） |
| v2.73.0 | `push` コマンドを追加（v2.73.1 で `shellQuote` 二重バックスラッシュ修正） |
| v2.74.0 | **非推奨だった `remove` コマンドを撤去** |
| v2.74.1 | `init --apply` が確実に apply を実行し設定データを再読込 |

## 未確認事項

- `chezmoi:template:encoding=utf-8-bom` の `.ps1.tmpl` 実測描画結果（公式文書のみ確認）。
- Windows 実機での `pwsh` / `powershell` 自動選択と symlink・昇格の挙動。
