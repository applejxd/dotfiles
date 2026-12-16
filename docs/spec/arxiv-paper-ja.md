# arxiv-paper-ja（arXiv 論文を日本語 PDF に全文和訳するスキル）

arXiv 論文・技術ノートの全文和訳を、数式・図表・引用を保った日本語 PDF として作るスキル。
TeX ソース取得・ライセンス抽出（`scripts/fetch_arxiv_source.py`）と、PDF・ログ・TeX ソース検証（`scripts/validate_pdf.py`）を標準ライブラリだけの Python 3 スクリプトで行う。

- **配布の場所**: `home/dot_agents/skills/arxiv-paper-ja/`（`chezmoi apply` で `~/.agents/skills/arxiv-paper-ja/` へ）。pi など、`~/.agents/skills` を読む CLI から使える。
- **正本は skill-lab**（個人のスキル開発用リポジトリの `skills/arxiv-paper-ja/`）。ここへは**複製**（vendor）で、このリポジトリでは編集しない。直すときは skill-lab 側で直して、取り込み直す。
- **取り込んだ版**: skill-lab のコミット `39280ca`（2026-12-16）の追跡ファイル（13 件。`git archive` で取得）。
- **主な機能**: URL・クエリ付き URL からの arXiv ID 抽出、`abs.html` からの原著ライセンス自動抽出（`license.json`）、tar/単一 `.tex.gz`/PDF 応答の安全展開（メンバー数・展開サイズ上限付き）、`--tex` による `\input` 展開後の環境均衡・`\text{...}`/`\mbox{...}` 英語機能語残存検査。

## 契約と依存

| 項目 | 内容 |
| --- | --- |
| 実行環境 | 標準ライブラリの `python3`（スクリプトは `python3 ~/.agents/skills/arxiv-paper-ja/scripts/*.py` で実行）、組版・確認用に `latexmk`・LuaLaTeX（`luatexja-fontspec`）・`pdfinfo` / `pdftotext` / `mutool` |
| 利用範囲の 3 区分 | 私的利用（既定・非 CC でも全文翻訳）、公開可能（CC 系など再配布可ライセンスを満たす場合）、許諾確認が必要（公開指定かつ再配布不可）を `references/licensing.md` に従って判定し、PDF 1 ページ目と作業記録へ記す |
| 品質ゲート | `validate_pdf.py main-ja.pdf --log main-ja.log --tex main-ja.tex` に加えて代表ページの画像化目視 |

## このリポジトリでの扱い

- `home/.chezmoiignore.tmpl` で、テスト実行時に作られる作業領域（`.pytest_cache`・`.ruff_cache`・`.tmp`・`__pycache__`）を配布・取り込みの対象から外す。
- スキルの試験（`tests/test_arxiv_paper_ja.py`、標準ライブラリ `unittest`）は、スキルの中に置いたまま配布する（このリポジトリの `mise run verify` の対象ではない）。
- Python の整形・lint と Markdown lint は、上流（skill-lab）の書き方のまま無改変で保つため、このリポジトリの対象から外す（`pyproject.toml` の `extend-exclude` と `.markdownlint-cli2.jsonc` の `ignores`）。
- 同期ファイル名は `skill-lab` の `git archive` と一致させ（`scripts/fetch_arxiv_source.py`・`scripts/validate_pdf.py`）、`SKILL.md` の呼び出し方（`python3 ~/.agents/skills/...`）と既存 4 スキルの方針に揃える。
- `SKILL.md` の frontmatter は上流（skill-lab）のまま無改変で保ち、自動選択の対象にする（`disable-model-invocation` なし）。理由は [スキルの frontmatter の方針](skill-frontmatter.md#手動起動disable-model-invocation)。

## 更新の手順

skill-lab 側で直してコミットし、このリポジトリで次を実行する（取り込むのは**コミット済みの版**だけ。未コミットの変更があると止まる）。

```bash
commit=$(git -C "$HOME/src/skill-lab" rev-parse HEAD)
python3 scripts/sync_skill_lab.py arxiv-paper-ja --commit "$commit" --check
python3 scripts/sync_skill_lab.py arxiv-paper-ja --commit "$commit"
python3 scripts/sync_skill_lab.py arxiv-paper-ja --commit "$commit" --check
```

置き換えたら `ai/*` worktree でコミットし、PR を提出する。シンボリックリンクにしない理由は [video-studio](video-studio.md) の同名の節と同じ。
