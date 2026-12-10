---
name: ipynb-to-marimo-pages
description: "Jupyter notebook (.ipynb) を marimo notebook へ移行し、セル分割とMarkdown解説を整え、HTML化してGitHub Pagesへ公開する。「ipynbをmarimoにして」「marimoノートブックを公開したい」「marimo ノートブックのセルを整理して」「marimo の解説セルを整備して」「marimo の数式が正しく表示されない」と言われたときに使う。marimo以外のノートブック運用（nbconvert、Quarto、Jupyter Book）には使わない。"
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(python3 ~/.agents/skills/ipynb-to-marimo-pages/scripts/*), Bash(uv run --with playwright python ~/.agents/skills/ipynb-to-marimo-pages/scripts/*), Bash(uv run marimo check *), Bash(uv run marimo convert *), Bash(uv run ruff *), Bash(uv run pre-commit *)
---

# ipynb → marimo → GitHub Pages 移行スキル

> `context: fork` は付けない（作業前の確認と有料 API 実行の合意が必要なため）。

着手前に [`~/.agents/skills/ipynb-to-marimo-pages/references/workflow.md`](references/workflow.md) を読む。対象フェーズ（単独可）、API 課金・モデル DL、解説の粒度・既存 Markdown の変更可否を確認する。

| フェーズ | 入口と参照先 |
| --- | --- |
| 1. 変換 | 原本を残し、`uv run marimo convert notebook.ipynb -o notebook.py` → `uv run marimo check --strict notebook.py` |
| 2. セル分割 | [セル規則](references/marimo-cell-rules.md)に従い、Jupyter / Colab 依存を除く |
| 3. 解説 | [Markdown 雛形](references/markdown-templates.md)・[KaTeX 規則](references/math-rendering.md)・[落とし穴](references/pitfalls.md)。数式とコードセル不変を検査 |
| 4. HTML 化 | 事前合意の上で `uv run marimo export html notebook.py -o site/notebook.html --force`。[ビルド雛形](references/build-site-example.py)でセル例外を検査（exit 0 でも失敗しうる） |
| 5. 公開 | ローカルで実行、CI で鮮度・例外・リンクを検査して配備。[Pages 雛形](references/pages-workflow-example.yml)を参照 |

検査は `python3 ~/.agents/skills/ipynb-to-marimo-pages/scripts/<名前>.py` で呼ぶ。フェーズ 3 は `check-display-math.py` / `verify-code-cells-unchanged.py`、フェーズ 4 は `grep-exported-html.py` / `audit-math-rendering.py`（後者は `uv run --with playwright python`）。

数十冊規模は[大規模移行](references/large-scale-migration.md)を参照。
