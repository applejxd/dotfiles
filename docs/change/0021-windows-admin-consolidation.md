# CHG-0021: Windows の chezmoi セットアップを整え、管理者権限の作業を 1 回の UAC に集約する

- **状態**: In progress
- **更新日**: 2026-10-18
- **基準**: Windows 11 Pro 実機（applejxd）、chezmoi v2.73.0、`bw` 2026.9.1、コミット `a21d1aa`

## 要約

- 結論: 管理者権限が要る作業を `309_admin` に集約し、実装・単体試験・docs 反映まで完了した。
- いまの判断: 段 1〜5 は完了済み。残る段 6（クリーンな Windows 11 実機での UAC 承認通し検証）を待つ。
- 次の一手: クリーンな Windows 11 実機を用意したタイミングで `chezmoi apply` を通し、UAC 回数と未確認項目を確定する。

## 目的と非目的

- 目的: Windows 11 のクリーン導入で、管理者権限の作業を chezmoi スクリプトが出す UAC 1 回に集約する。通常ユーザ実行・別アカウント昇格時の非汚染・冪等性・`applejxd` 向け RDP/OpenSSH Server/SSH 鍵設定まで揃える。
- 非目的: `310_winget` に残る個別インストーラ自身が発する UAC の制御（user scope 前提。[仕様](../spec/windows-admin.md#winget-パッケージの-user--machine-の振り分け)）。

## 実施計画

| 段 | 解決したいこと | 内容 | 状態 |
| --- | --- | --- | --- |
| 1 | Chocolatey の昇格実行と別ユーザ取得 | winget 経由へ移行し Keypirinha 拡張を通常権限へ分離 | 完了 |
| 2 | 複数スクリプトで UAC が分散 | `309_admin` に集約（不足時のみ昇格・SHA-256 照合・再判定） | 完了（実機 UAC 未検証） |
| 3 | UAC を出す winget パッケージの把握 | scope 棚卸しで machine 版 11 件と Python Launcher を 309 へ移動 | 完了 |
| 4 | RDP / OpenSSH Server の有効化 | `applejxd` 向けに 309 へ追加（Domain/Private のみ開放） | 完了（実機 UAC 未検証） |
| 5 | 周辺の不具合と鍵登録 | Explorer・oh-my-posh テーマ・Bitwarden SSH 鍵登録を修正 | 完了 |
| 6 | クリーン実機での UAC 通し確認 | クリーンな Windows 11 で初回適用と再実行を実測 | 未着手 |

状態: 未着手 / 進行中 / 完了 / 保留 / 見送り / 消滅

## 現在地

- 段 1〜5 の実装・試験・仕様（[Windows の管理者権限](../spec/windows-admin.md#管理者権限の集約)・[SSH 公開鍵追加](../spec/security.md#ssh-公開鍵の-authorized_keys-への追加)）は完了している。
- 2026-10-18 に `309_admin` へ `GpuPowerLimit`（heimdall の RTX 3070 向け 150 W タスク）を追加し、実機 UAC で登録と再判定を確認した。
- 2026-10-13 に Windows の `node`/`uv`/`fzf`/`jq` を mise 管理へ移し、Windows Sandbox のクリーン検証も導入した（ただし Sandbox は管理者ユーザのため UAC 経路は未検証）。

## 未解決点

| 未解決点 | 再開条件 |
| --- | --- |
| クリーン実機での UAC 承認通し実行（同一・別管理者アカウント） | 段 6。クリーンな Windows 11 実機を用意できたとき |
| Python Launcher と Orca の導入時 UAC 有無 | 段 6 の初回導入で実測し、必要なら 309/310 を調整する |
| 管理者グループ利用者の `administrators_authorized_keys` 実機疎通 | 段 6 で鍵認証と StrictModes/ACL を実測する |
| sshd 既定シェル（MSI 版 pwsh 7）の `--force` と ssh ログイン疎通 | 段 6 で別クライアントから `ssh` 確認する |
| Bitwarden SSH 鍵項目 JSON（`sshKey.publicKey`）の実データ確認 | 実データ項目で適用を試すとき |
| 昇格先アカウントで `winget` が使えない場合（明示エラー停止・代替経路なし） | 別アカウントで昇格する運用が現実になったとき |
| OpenSSH Server のパスワード認証無効化 | 利用者が `PasswordAuthentication no` を求めたとき |

## 次の調査・実験

- クリーンな Windows 11 で `chezmoi apply` を通し、UAC が 1 回だけ出ることと 2 回目が no-op になることを確かめる。
- 別管理者アカウント昇格時に元ユーザのホームへ 309 由来のファイルが増えないことを確かめる。

## 評価基準

- 必須: 不足時のみ UAC が 1 回出て、導入済みなら出ない。失敗時は成功扱いせず再実行できる。
- 必須: 昇格子は許可リスト外キーと実行前の改ざんを拒否し、ユーザプロファイルへ書かない。RDP/sshd は Public を開かない。
- 望ましい: `310_winget` の個別パッケージが UAC を出さない。

## 候補比較

| 候補 | 扱い | 要点 |
| --- | --- | --- |
| A. 各スクリプトが自前昇格（従来） | 見送り | UAC が複数回出て昇格先の扱いも不統一 |
| B. `309_admin` に集約し不足時のみ 1 回昇格 | 採用 | UAC が 1 回に収まり通常権限側で判定できる |
| C. 常駐昇格ヘルパーへタスク送信 | 見送り | 通常権限から任意管理者コマンドを実行する抜け穴になる |
| D. winget 全件を 309 へ移動 | 見送り | user アプリを管理者導入し Store 版も昇格導入できない |
| E. Python Launcher を 309 へ移動 | 検証中 | `launcher.msi` の scope 未宣言のため段 6 で実測 |
| F. Orca を 309 へ移動 | 保留 | NSIS の per-user 既定想定のため 310 に残し段 6 で確認 |

### 候補 B: `309_admin` 集約

- 根拠: UAC を 1 回に抑え、SHA-256 照合・許可リスト・ログと終了コードの検査を入れられる。
- 不利な点・反証: 昇格前の temp 差し替えは OS 構造上防げない（chezmoi 公式昇格パターンと同じ前提）。
- 未検証: クリーン実機で UAC 承認を通した初回導入（段 6）。

## 仕様への変更案

| 変更対象 | 変更 | 適用結果 |
| --- | --- | --- |
| `docs/spec/windows-admin.md` | 309 の集約構造と winget scope 振り分けを記録 | 適用済み |
| `docs/spec/security.md` | SSH 公開鍵の `authorized_keys` 追加条件を記録 | 適用済み |

## 実装・検証

- 実装: `home/.chezmoiscripts/300_windows/310_packages/run_once_before_309_admin.ps1.tmpl`、`run_once_after_315_keypirinha_extensions.ps1`、`300_windows/run_after_348_authorized_keys.ps1.tmpl`、`400_unix/run_after_440_authorized_keys.sh.tmpl`。
- 検証: スペース・`'`・日本語パスを含む昇格なし子起動、`test/test_windows_assets.py`、`test/test_authorized_keys.py`、および実機での `GpuPowerLimit` UAC 登録と再判定を通過。

## 重要な更新

| 日付 | 更新 | 理由 |
| --- | --- | --- |
| 2026-10-18 | `309_admin` に `GpuPowerLimit` を追加し実機 UAC 確認 | heimdall の RTX 3070 電力上限 150 W を永続化するため |
| 2026-10-13 | Windows の `node`/`uv`/`fzf`/`jq` を mise へ移行・Sandbox 検証追加 | winget 旧 node との競合解消とクリーン導入検証のため |
| 2026-10-10 | `309_admin` 集約・winget scope 振り分け・oh-my-posh テーマ修正 | UAC 分散と MSIX テーマ未検出の解消 |
| 2026-10-10 | 案件起票 | Windows 11 クリーン導入時の権限・導入不具合の整理 |
