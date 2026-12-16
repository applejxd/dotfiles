---
name: arxiv-paper-ja
description: "arXiv 論文・技術ノートの全文和訳を、数式・図表・引用を保った日本語 PDF として作るときに使う。arxiv.org の URL や arXiv ID を示した「全文を和訳」「日本語 PDF にして」が対象。TeX ソース取得、利用範囲（私的利用・公開）に応じたライセンス表示、訳語決定、分担翻訳と校閲、図表翻訳、LuaLaTeX の日本語組版、PDF 検証まで扱う。要旨・抜粋だけの翻訳、要約、既存の日本語 TeX の組版だけには使わない。"
compatibility: curl または Python 3、tar、latexmk、LuaLaTeX と luatexja-fontspec、pdftotext、pdfinfo、mutool を推奨。
---

# arXiv 論文の和訳 PDF 作成

着手前に [`~/.agents/skills/arxiv-paper-ja/references/workflow.md`](references/workflow.md) を読む。全文和訳 PDF・再ビルド可能な TeX と素材・用語集・作業記録を残す。

1. URL から arXiv ID を取り、スクリプトでメタデータ・ライセンス情報（`license.json`）・原稿を取得する。TeX を優先し、無いかビルド不能なときだけ PDF から抽出する。
2. [ライセンス](references/licensing.md)で私的利用（既定）・公開可能・許諾確認が必要の 3 区分を判定し、根拠と利用範囲を PDF の 1 ページ目と作業記録に記す。私的利用なら非 CC でも要約に替えず全文を訳す。再配布の許諾が不明なら公開用に進めない。
3. 論文を概観し、[訳し方と校閲](references/translation-guidelines.md)・[分野別訳語](references/terminology.md)を参照して用語集を先に確定する。数式・引用・ラベルを保持して全文を訳し、図表の文字も訳す。長文は[分担翻訳](references/parallel-translation.md)の手順で訳して校閲する。
4. [日本語組版](references/latex-typesetting.md)に従い、原則 LuaLaTeX でビルドする。PDF の抽出結果・ログと代表ページの画像を確認する。取得・ビルド・検証で詰まったら[トラブル対応](references/troubleshooting.md)を読む。

Windows では `python3` の代わりに `py -3` または `uv run --no-project python` を使う。

```bash
python3 ~/.agents/skills/arxiv-paper-ja/scripts/fetch_arxiv_source.py <URLまたはID> --output <出力先>
latexmk -lualatex -interaction=nonstopmode -halt-on-error main-ja.tex
python3 ~/.agents/skills/arxiv-paper-ja/scripts/validate_pdf.py main-ja.pdf --log main-ja.log --tex main-ja.tex
```
