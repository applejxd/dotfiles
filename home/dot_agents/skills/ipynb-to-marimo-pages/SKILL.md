---
name: ipynb-to-marimo-pages
description: "Jupyter notebook (.ipynb) を marimo notebook へ移行し、セル分割とMarkdown解説を整え、HTML化してGitHub Pagesへ公開する。「ipynbをmarimoにして」「marimoノートブックを公開したい」「marimo ノートブックのセルを整理して」「marimo の解説セルを整備して」「marimo の数式が正しく表示されない」と言われたときに使う。marimo以外のノートブック運用（nbconvert、Quarto、Jupyter Book）には使わない。"
disable-model-invocation: true
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(python3 ~/.agents/skills/ipynb-to-marimo-pages/scripts/*), Bash(uv run --with playwright python ~/.agents/skills/ipynb-to-marimo-pages/scripts/*), Bash(uv run marimo check *), Bash(uv run marimo convert *), Bash(uv run ruff *), Bash(uv run pre-commit *)
---

# ipynb → marimo → GitHub Pages 移行スキル

> `context: fork` は付けない（作業前の確認と有料 API 実行の合意が必要なため）。

Jupyter notebook を marimo へ移行し、解説セルを整えて静的 HTML として GitHub Pages 公開する手順。フェーズ 1〜5 は単独でも実行できる（例: フェーズ 3 の解説整備のみ）。数十冊規模の自動ビルド・鮮度検査は [references/large-scale-migration.md](references/large-scale-migration.md) を参照。

## 事前確認（勝手に決めない）

1. **実施フェーズ**: 1（`.ipynb` → `.py` 変換）/ 2（セル分割・Jupyter 依存除去）/ 3（Markdown 解説）/ 4（HTML 実行・生成）/ 5（GitHub Pages 公開）のどれか
2. **API コスト許容**: フェーズ 4 はノートブックを実行するため、有料 API 課金・モデル DL の可否
3. **フェーズ 3 の粒度と既存 Markdown**: 全コードセル 1 対 1 か意味単位か、既存 Markdown を書き換えてよいか

## フェーズ 1: 変換

```shell
uv run marimo convert notebook.ipynb -o notebook.py
uv run marimo check --strict notebook.py
```

- **原本 `.ipynb` は削除せず `legacy/` 等へ残す**（検証の唯一の基準）。
- **ファイル名とライブラリ名の衝突を確認する**（`sklearn.py`・`matplotlib.py` 等は自己 import になるためリネーム）。

## フェーズ 2: セル分割と Jupyter/Colab 依存除去

詳細は [references/marimo-cell-rules.md](references/marimo-cell-rules.md)。要点:

- **変数はノートブック全体で一意**（再代入は `multiple-definitions`）。`_` 接頭辞はセルを跨げない。出力見せたいセルは末尾を式にする。セル外共有クラスは `@app.class_definition`。
- `%magic` / `!pip` / `display(...)` / `google.colab` / `IPython.display` は除去または `pyproject.toml`・`mo.image`・`mo.Html` へ置換。動画・アニメーション・3D は headless 成立形（`to_jshtml()`・base64 GIF・offscreen + 静止画フォールバック）にし、seed・device・反復上限を明示する。

## フェーズ 3: Markdown 解説と KaTeX 数式

セル形式・テンプレートは [references/markdown-templates.md](references/markdown-templates.md)、数式全規則は [references/math-rendering.md](references/math-rendering.md)。

- `import marimo as mo` は `with app.setup:` に置き、Markdown セルは `@app.cell(hide_code=True)` + `def _():`（**`def _(mo):` は使わない** — Ruff `--fix` が `import marimo` を消す罠あり。[pitfalls.md](references/pitfalls.md)）。`mo.md(r"""...""")` 内に `"""` を書かない。
- `with app.setup:` は折りたたまれるため、共通ヘルパーはノート冒頭で解説する。記載値（単位・既定値・次元）は推測せず `.venv/` 実装で裏を取る。
- **KaTeX 4 規則**（`ruff` / `marimo check` は未検出）: ① ディスプレイ数式は `$$...$$` のみ（`\[...\]`・`equation`・`align` 不可、複数行は `aligned`）、② `$$` は開始・終了とも単独行、③ 行頭を「`+` 等の記号＋空白」にしない（リスト誤認）、④ 数式ブロック内を字下げしない（コードブロック誤認）。

```shell
python3 ~/.agents/skills/ipynb-to-marimo-pages/scripts/check-display-math.py notebooks
python3 ~/.agents/skills/ipynb-to-marimo-pages/scripts/verify-code-cells-unchanged.py
```

## フェーズ 4: HTML 化（要事前合意）

```shell
uv run marimo export html notebook.py -o site/notebook.html --force
```

- **最重要の罠**: `marimo export html` は**セル例外でも exit 0 で HTML を書き出す**。stdout と生成 HTML の両方で `"some cells failed to execute"`・`"MarimoExceptionRaisedError"`・`"Traceback (most recent call last)"` を検査し、1 つでも出たら出力を削除して失敗扱いにする（ビルド雛形: [references/build-site-example.py](references/build-site-example.py)）。
- PEP 723 インライン依存が無いノートブックに `--sandbox` を付けない。
- **HTML 内の日本語は `\uXXXX` エスケープされる**ため、検索は `grep-exported-html.py` を使う。KaTeX 実描画は Playwright で検証する（`uv run --with playwright` は作業ツリー外スクリプトのため確認が出たら承認する）:

```shell
python3 ~/.agents/skills/ipynb-to-marimo-pages/scripts/grep-exported-html.py site/*.html -- <検索語>
uv run --with playwright python ~/.agents/skills/ipynb-to-marimo-pages/scripts/audit-math-rendering.py --site site --notebooks notebooks
```

## フェーズ 5: GitHub Pages 公開と検証

- **実行はローカル・デプロイは CI**（CI に API キーを置かない）。デプロイ直前に ① `check-display-math.py`、② ソースと HTML の SHA-256 鮮度照合（manifest）、③ 例外マーカー・リンク切れ検査を入れる（雛形: [references/pages-workflow-example.yml](references/pages-workflow-example.yml)）。
- ワークフローの `paths:` に `notebooks/**` を含め、`site/imgs/` を gitignore する場合は CI で復元する。
- **コミット分割**: ノートブック本体の変更と `site/` HTML 再生成は別コミットに分ける。大規模移行やビルド基盤新設時は公開前に独立レビューを入れる。
- `ruff` と `marimo check --strict` は `mo` 未定義や実行時エラー・KaTeX 描画失敗を検出しないため、実行時確認は `marimo export html` ＋ `audit-math-rendering.py` まで通す。

## 参照（base: `~/.agents/skills/ipynb-to-marimo-pages/`）

- `references/`: `marimo-cell-rules.md` / `math-rendering.md` / `pitfalls.md` / `markdown-templates.md` / `large-scale-migration.md` / `build-site-example.py` / `pages-workflow-example.yml`
- `scripts/`: `verify-code-cells-unchanged.py` / `audit-markdown-coverage.py` / `grep-exported-html.py` / `check-display-math.py` / `audit-math-rendering.py`
