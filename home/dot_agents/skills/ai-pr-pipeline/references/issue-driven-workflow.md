# Issue 起点の実装と提出

1. Issue の目的・非目的・合格条件を確定する。公開範囲や権限を変える判断は進める前に人間と合意する。
2. 発注済み Issue の一覧には forge または T3 の標準機能を使い、既存の枝・PR と重複しないことを確認する。専用 worktree と枝を Git / T3 で作る。
3. 実装・検証・独立レビュー後、`tachy pr --dry-run` で確認し、`tachy pr --body ...` へ Issue 番号と検証を記載する。既定枝に入る PR には `Closes #N`、中間枝には `Refs #N` を使う。
4. 複数 Issue は [並列実装](use-cases.md) を参照。承認待ち・CI 失敗・検問停止を成功扱いしない。
