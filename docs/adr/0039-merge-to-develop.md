# develop への統合は merge、rebase は feature の追従だけ（旧方針）

- **ステータス**: Superseded by ADR-0044
- **日付**: 2026-11-14（2026-11-27 置き換え）
- **決定者**: applejxd
- **結論**: ローカル `git flow feature finish` 時代の統合方針。現在は [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md) の専用 GitHub App + 3 OS `ci-gate` + Squash Auto-Merge へ完全に置き換えた。

> **置き換え（2026-11-27）**: `develop` への統合は [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md) へ移行済み。この文書は外部参照と経緯保持のために残す。

## 旧決定の要約

- `feature/*` → `develop` と `develop` → `main` は `--no-ff` の merge とし、公開された履歴を書き換えない。
- rebase は未公開の feature 枝を最新 `develop` へ追従させるときだけ使い、`git rebase` の直接実行は ask のままにする。
- `chezmoi update` は `git pull --autostash --rebase` を固定実行し未 push の merge commit を作り直すため、未 push がある間は `chezmoi apply` を使う。

## 置き換えた理由

ローカルの `git flow` 運用では他 OS の検証と外部ゲートを強制できない。統合先を GitHub の Squash Auto-Merge に一本化したことで、ローカルの未 push マージコミット問題も解消した（[ADR-0044](0044-github-app-auto-merge-and-3os-ci.md)）。

## 関連 ADR

- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): 本 ADR を置き換えた現行の `develop` 統合方針
