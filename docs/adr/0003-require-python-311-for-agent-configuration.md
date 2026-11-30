# agent 設定生成に Python 3.11 以上を要求する

- **ステータス**: Accepted
- **日付**: 2026-09-01（2026-09-26 実装補足）
- **決定者**: applejxd
- **結論**: agent 設定生成（`scripts/agents/generate.py`）と modify スクリプトは Python 3.11 以上と標準の `tomllib` を前提にし、`tomli` への fallback と vendoring を行わない。

## コンテキスト

- 背景: `scripts/agents/generate.py` と chezmoi の `modify_*.py.tmpl` は TOML を読む。chezmoi はプロジェクトの uv 環境ではなく、設定された Python インタプリタでテンプレートと modify スクリプトを実行する。
- 問題: Python 3.10 以下の環境で外部パッケージ `tomli` の fallback を保つと、導入時に手動の `pip install tomli` が要る。
- 制約: Windows の導入は Python 3.12 を先に入れ、開発環境も Python 3.13 以上を要求している。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. Python 3.11 以上を必須化 | 標準ライブラリだけで完結する | 3.10 以下の環境は Python 更新が要る | 採用 |
| 2. `tomli` をリポジトリに同梱 | 古い Python でも動く | 上流の更新・脆弱性の保守が増える | 却下 |
| 3. 不足時に `pip install tomli` | 既存の fallback を維持できる | 実行時にネットワークと副作用を持つ | 却下 |

## 決定事項

選択肢 1 を採用する。具体的な規則は次のとおり。

1. 設定生成と modify スクリプトは Python 3.11 以上を要求し、標準の `tomllib` で TOML を読む。`tomli` の導入や vendoring は行わない。
2. Windows の chezmoi Python インタプリタは `py -3` を使い、導入済みの最新 Python 3 を選ぶ。Windows の初回導入では Python 3.12 を chezmoi より先に入れる。
3. Unix の `home/.chezmoi.toml.tmpl` は `python3.14` から `python3.11` の順に探す。PATH 上に見つからない環境（Ubuntu 22.04 など）では固定パスの shim `~/.local/bin/chezmoi-python3` を指す。
4. `home/.chezmoiscripts/000_unix/run_before_005_python.sh.tmpl` がファイル適用より先に Python 3.11 以上を確保し、shim を実体へ張り直す。無ければユーザ領域へ uv を入れて `uv python install` する（sudo 不要・失敗しても apply は止めない）。
5. 設定側と用意する側はどちらも `.chezmoi.homeDir` を基準にし、一致を `test/agents/test_python_requirement.py` で固定する。

## 決定の確認方法

- [x] `generate.py` に `tomli` fallback が無いこと
- [x] Windows の chezmoi インタプリタが `py -3` を使うこと
- [x] Unix の shim パスが `.chezmoi.toml.tmpl` と `run_before_005_python.sh.tmpl` で一致すること（`test/agents/test_python_requirement.py`）
- [x] Docker の cold start 検証で初回導入が通ること（残差分 16 件から 1 件へ改善）

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | `pip install tomli` が不要になり、標準ライブラリのみの境界が明確になる |
| 悪い結果 | Python 3.10 以下だけの既存環境では Python の更新か uv 導入が要る |
| 中立 | Windows の初回導入手順に Python 3.12 の前提が残る |

## 関連 ADR

- [ADR-0038](0038-allow-chezmoi-init-dependency.md): `[interpreters.py]` など `chezmoi init` に依存する設定の許容方針
