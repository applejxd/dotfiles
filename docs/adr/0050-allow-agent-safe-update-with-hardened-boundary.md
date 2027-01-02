# 安全更新は本体 main に限り明示指示時に許可する

- **ステータス**: Accepted
- **日付**: 2026-12-29
- **決定者**: applejxd
- **結論**: 配布される実行経路の保護核を広げ、利用者が明示指示した場合に限りエージェントに本体 `main` の `mise run safe-update` を許可する。

> **補足（2026-12-30）**: [PR #216](https://github.com/applejxd/dotfiles/pull/216) で Codex の設定・指示・実行規則の配布を終了し（CLI の導入は続ける）、`home/dot_codex/modify_private_config.toml.py.tmpl` を削除すると同時に保護核から外した。現行の保護核は 73 パターン（以下の 74 は決定当時の値）で、保護の方針は変えていない。現行値の正本は `.github/CODEOWNERS`。

## コンテキスト

- [ADR-0049](0049-dotfiles-github-flow-single-main.md) では、端末への適用を人間専用とした。
- 端末反映では、テンプレート、`modify_`、Git hooks、起動設定などもホストで実行される。一部は保護核の外にあった。
- 従来の `update` は実機運用と隔離試験で共用しており、適用元・宛先・対象 SHA を選べる。複数端末更新もこの入口を使う。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 端末反映は引き続き人間専用 | 実行条件が単純 | 明示された単一端末更新も委任不可 | 却下 |
| 既存の `update` を許可 | 実装追加が少ない | 任意の適用元・宛先・SHA を選べる | 却下 |
| 保護核を拡充し `apply-main` だけを公開 | 配布元と適用範囲を制約 | 保護パスの審査が増える | 採用 |

## 決定事項

- `.github/CODEOWNERS` と `scripts/ci_policy.py` を同じ 74 パターンにする。更新処理、配布時・起動時の実行面、`.chezmoiremove`、`home/dot_config/agents/`、zsh 補完 `_krun` を含む。一般の文書・スキル・プロンプト・テスト・`AGENTS.md` は保護対象に加えない。
- `mise run safe-update` を `apply-main` に固定する。既定の本体 checkout、実ユーザーのホーム、信頼済み `origin` に限定し、適用元と宛先の CLI 指定を持たない。linked worktree と非 `main` は拒否し、今回の fetch で取得した `origin/main` に fast-forward 可能な場合だけ進む。
  `origin` の URL は `github.com/applejxd/dotfiles` の正規形式だけを許可し、SSH のホスト別名などは拒否する（fail-closed）。
- 自動切り戻し候補を更新前の `HEAD` に固定する。従来の `update` / `rollback` / `status` は互換性のため残すが、エージェントからの直接呼出しは拒否する。
- エージェントは利用者の明示指示がある場合のみ実行する。許可形は引数なしと `--dry-run` / `--exclude-scripts` の組合せに限る。生の `chezmoi apply` / `update`、`mise run fleet-update`、`tachy init --apply` の人間専用は維持する。

隔離プレフライトは構成破損を見つける検査であり、セキュリティ境界ではない。端末上の mise・Git・chezmoi とその既存設定を信頼する。受容する残余は次のとおり（運用条件は [セキュリティ仕様](../spec/security.md#端末の反映と安全更新の境界)）。

- 保護核の外にある `*.tmpl` は、適用時に評価され得る。
- 低頻度の起動設定 `dot_vimrc`、`dot_tmux.conf`、`dot_gdbinit`、`dot_latexmkrc`、`dot_xsession*`、`AppData/Roaming/Keyhac/` は保護核に含めない。
- `PATH`、`XDG_CONFIG_HOME`、`mise.local.toml`、gitignore 対象によるローカルの上書きは、保護核やクリーン判定では検出できない。
- `chezmoi init`、`mise exec -- chezmoi apply`、実行ファイルのフルパス指定は従来の bash 許可判定の限界であり、許可された更新手段ではない。
- `mise run 'fleet-*'` のようなタスク名グロブや引用符によるタスク名の分割は、シェルの文字列照合では防ぎきれない。`mise trust` 済みの作業ツリー内での `mise.toml` の差し替えも検出しない。

## 決定の確認方法

- [ ] CODEOWNERS と CI ポリシーのパターンを双方向に比較し、大文字小文字違いも検出する。
- [ ] 一時 Git リポジトリで本体 `main` の成功、linked worktree、非 `main`、異なる更新元の拒否を確認する。
- [ ] CLI の許可外の引数を拒否し、Git 環境変数の差し替えが子プロセスに届かないことを確認する。
- [ ] bash の許可形と拒否形を `test/agents/pi_stock/permission_cases.json` に置き、実エンジンで評価する。

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 明示された単一端末更新を委任できる |
| 悪い結果 | 実行パスの追加時に保護核の見直しが要る |
| 中立 | 隔離プレフライトと管理ファイルの切り戻しを維持 |

## 関連 ADR

- [ADR-0049](0049-dotfiles-github-flow-single-main.md): 統合先と端末更新元を `main` に統一する。
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): 安全更新と自動ファイル切り戻しの基本設計。
