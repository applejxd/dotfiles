# 3 OS 隔離スモーク＋人承認で main へ昇格し、端末更新は自動ファイル切り戻し CLI で守る

- **ステータス**: Accepted
- **日付**: 2026-11-28（2026-11-29 全項目実測完了）
- **決定者**: applejxd
- **結論**: `develop` → `main` 昇格は手動トリガー＋3 OS 隔離スモーク全通＋オーナー承認で行う。端末更新は `scripts/chezmoi_safe_update.py`（`mise run safe-update`）で隔離プレフライト後に適用し、失敗時は直前正常 SHA へ管理ファイルを自動切り戻して scripts 副作用を明示警告する。

> **部分改定（2026-12-23）**: [ADR-0049](0049-dotfiles-github-flow-single-main.md) で昇格を廃止し、3 OS 隔離スモークを PR の CI に移した。端末の安全更新と切り戻しは引き続き有効。以下の本文は決定当時の記録。
>
> **部分改定（2026-12-22）**: `main` 昇格の手動起動口（`tachy promote` → `mise run promote`）を [ADR-0048](0048-tachy-v2-tiered-pipeline.md) で分離した。
> 3 OS 隔離スモーク＋オーナー承認による昇格と端末安全更新の決定は有効。以下の本文は決定当時のまま残している。

## コンテキスト

- 背景: [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md) で `ai/*` → `develop` の自動統合が稼働したが、多端末が参照する `main` の昇格ゲートと適用失敗時の復旧手段が無かった。
- 問題: `chezmoi update --init` は実機 `$HOME` を直接書き換えるため、環境依存の `modify_` や構文破損で稼働中環境を壊し得る。また `run_*` スクリプトの外部副作用はファイル再展開だけでは戻らない。
- 制約: Windows ネイティブ・Ubuntu/WSL・macOS で共通の手順を保ち、`.github/workflows/promote-main.yml` 自体の変更は人手 push とする。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 手動起動＋3 OS 隔離スモーク＋人承認昇格 ＆ 自動切り戻し CLI | 実機破壊を 2 段で防ぎ、OS 共通で運用できる | 昇格開始と承認に 1 回ずつ人操作が要る | 採用 |
| 2. `develop` 通過後に無承認で `main` 自動昇格 | 人手がゼロになる | 全端末が参照する `main` まで無承認で波及する | 却下 |
| 3. 手動 `rollback` コマンドのみ提供 | 実装が単純 | 適用失敗直後に壊れた設定が一時残る | 却下 |
| 4. OS スナップショット（Btrfs/復元ポイント）依存 | OS パッケージ変更も戻せる場合がある | 3 OS 共通で前提にできず維持費が過大 | 却下 |

## 決定事項

選択肢 1 を採用する。詳細仕様は [全体パイプライン仕様](../spec/automation-pipeline.md) を参照。

1. 隔離スモーク（`scripts/isolated_smoke.py`）: 使い捨て環境へ `chezmoi init --force` → `apply --exclude scripts,externals` → 残差分 0 件確認 → 2 回目 `apply` → Pi JSON・gitconfig・Vim・各 OS シェル・`krun` の起動スモークを実行する。
2. `main` 昇格（`.github/workflows/promote-main.yml`）: `tachy promote` または GitHub Actions UI の `workflow_dispatch` で起動し、3 OS で `isolated_smoke.py` が全通した後、Environment `protected-path-approval` のオーナー承認を経て `main` を更新する。
3. 端末の安全更新（`scripts/chezmoi_safe_update.py`）: ① 一時 detached worktree で隔離プレフライトを行い、不合格なら実機無傷で停止する。② 本番適用とロールバックは恒久の本体 `source` から行い、一時パスがテンプレートへ焼き込まれないようにする。③ 適用と実 `$HOME` スモーク成功時のみ `last_good_sha` をアトミック更新する。④ 失敗時は `last_good_sha` へ管理ファイルを自動復元し、予定されていた `run_*` スクリプトの外部副作用が戻らない旨を明示警告する。
4. 保護境界: 上記 2 スクリプトと試験は `.github/CODEOWNERS` の保護対象に含める。

## 決定の確認方法

- [x] `scripts/isolated_smoke.py` の残差分 0 件・起動スモークが単体・CI で通ること（`test/test_isolated_smoke.py`）
- [x] `scripts/chezmoi_safe_update.py` の正常更新・プレフライト阻止・自動切り戻し＋副作用警告・手動 rollback・排他ロックが通ること（`test/test_chezmoi_safe_update.py`・Windows 実機確認済み）
- [x] `.github/workflows/promote-main.yml` で 3 OS 隔離スモーク → オーナー承認 → 昇格経路が通ること（2026-11-29 `dry_run=true` 実測済み）

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | `main` 昇格前の 3 OS 実展開検証と、端末適用失敗時の自動ファイル復旧が揃う |
| 悪い結果 | `promote-main.yml` の変更は人手 push が要り、`run_*` の外部副作用は手動復旧が残る |
| 中立 | 日常更新の推奨入口として `mise run safe-update` が加わる |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 標準ライブラリのみの自作 CLI 2 本の維持費・撤去条件
- [ADR-0038](0038-allow-chezmoi-init-dependency.md): `init --force` を含む更新経路の前提
- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): 前段の `ai/*` → `develop` 自動統合基盤
