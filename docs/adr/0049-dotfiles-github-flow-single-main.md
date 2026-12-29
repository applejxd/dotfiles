# dotfiles は GitHub Flow の main 1 本に統一する

- **ステータス**: Accepted
- **日付**: 2026-12-23
- **決定者**: applejxd
- **結論**: `dotfiles` の統合先と端末更新元を `main` 1 本にする。昇格時に実施していた 3 OS 隔離スモークは PR の必須 CI に移す。

> **部分改定（2026-12-29）**: 保護核の範囲と端末反映の実行条件を [ADR-0050](0050-allow-agent-safe-update-with-hardened-boundary.md) で改めた。
> それ以外の決定は有効。以下の本文は決定当時のまま残している。

## コンテキスト

- `ai/*` PR の 3 OS CI と、昇格時の 3 OS 隔離スモークが別のワークフローに分かれていた。
- 昇格用 Environment のオーナー承認は、保護核の外にある変更に対する最後の人手確認でもあった。
- 今回の変更は `dotfiles` 専用であり、他リポジトリには git-flow の利用者がいる。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| `main` と `develop` の 2 段 | まとめて昇格承認 | 昇格用 CI と手動手順が残る | 却下 |
| `main` 1 本に検査を集約 | PR で検証と承認が完結 | 保護核と Ruleset の切替が必要 | 採用 |

## 決定事項

- `develop` を廃止する。`.github/tachy.toml` の対象は `main` とし、新規 `ai/*` worktree は `origin/main` から作る。リポジトリ専用の git-flow 初期化も廃止する。
- `promote-main.yml`、`scripts/promote_main.py`、`mise run promote`、`mise*promote*` などの専用権限規則を撤去する。旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` も CI 参照と同時に撤去する。
- `.github/workflows/ci.yml` の Linux・Windows・macOS の pytest 後に `scripts/isolated_smoke.py isolate` を実行する。各ジョブの結果は引き続き `ci-gate` が集約する。
- 昇格時の承認に代え、配布境界の `home/.chezmoiignore.tmpl` と実機更新・切り戻しの `scripts/chezmoi_safe_update.py` を保護核へ戻す。`.github/CODEOWNERS` と `scripts/ci_policy.py` は同じ 38 パターンを持つ。
- 各端末への適用は人が実行する。`mise run safe-update` の隔離プレフライトと自動ファイル切り戻しは維持する。
- 他リポジトリの `base_branch = "develop"`、`--base develop`、`develop` の保護は `tachy v2` と `merge_gate.py` で引き続き扱う。

### 移行の境界

`.github/workflows/**` の変更は人が push する。利用者は `main` を対象に `ci-gate` 必須・Code Owner 承認・直接 push 制限が有効であることを確認し、移行後に旧ブランチと Environment を整理する。既存 clone の追跡先も `main` に合わせる。リポジトリの差分だけでこれらの操作は行われない。

## 決定の確認方法

- [ ] `main` 宛ての PR で 3 OS のスモークを実行し、`ci-gate` が合否を集約する。
- [ ] 自動テストで保護核の双方向一致と大小文字変更の検出を確かめる。
- [ ] `main` の実効 Ruleset と、保護パスを含む PR の承認待ちを確認する。

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 端末の更新元と PR の統合先が同じ |
| 悪い結果 | PR の各 OS の検査時間が増える |
| 中立 | 端末での安全更新と切り戻しは従来どおり |

## 関連 ADR

- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): App による自動統合と `ci-gate`。
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): 端末の安全更新を維持。
- [ADR-0048](0048-tachy-v2-tiered-pipeline.md): `tachy v2` の 3 ティアを維持。
