# slide-studio（スライド作成スキル）

発表・提案・報告用のスライドを、白基調・見やすさ最優先で設計し、HTML（既定・単一 HTML + PDF/PNG）・Typst（数式・学術組版）・PPTX（編集・提出必須時、指定テンプレートまたは内蔵 3 テーマ）の 3 モードで仕上げるスキル。
旧 `powerpoint-studio` を統合・置換した（2026-12）。

- **配布の場所**: `home/dot_agents/skills/slide-studio/`（`chezmoi apply` で `~/.agents/skills/slide-studio/` へ）。pi など、`~/.agents/skills` を読む CLI から使える。
- **正本は skill-lab**（個人のスキル開発用リポジトリの `skills/slide-studio/`）。ここへは**複製**（vendor）で、このリポジトリでは編集しない。直すときは skill-lab 側で直して、取り込み直す。
- **取り込んだ版**: skill-lab のコミット `a13f79a`（2026-12-06）の追跡ファイル（37 件。`git archive` で取得）。

## 契約と依存

| 項目 | 内容 |
| --- | --- |
| 出力モード | 形式不問は HTML（単一 HTML + PDF/PNG）、厳密な数式・定理中心は Typst（Touying 0.8.0）、PowerPoint の編集・提出が必須なら PPTX（指定テンプレート準拠または内蔵 3 テーマ `formal` / `casual` / `technical`） |
| 実行環境 | 計画検証は標準ライブラリの `python3`。モード別に必要なランタイムだけを使う（HTML: `node` + `playwright-core`、Typst: `typst` CLI、PPTX: `python-pptx` / SVG 変換時の `typst`・確認時の LibreOffice） |
| 品質ゲート | `SKILL.md` の 4 層アンチスロップ契約 + `validate_plan.py` / `validate_themes.py` / モード別検査スクリプト + 全頁 PNG の目視・別視点監査 |

## このリポジトリでの扱い

- `home/.chezmoiignore.tmpl` で、実行時に作られるもの（`.venv`・`node_modules`・`.pytest_cache`・`.ruff_cache`・`.tmp`・`__pycache__`）を配布・取り込みの対象から外す。
- 旧 `powerpoint-studio` はソースから削除し、`home/.chezmoiremove` に `.agents/skills/powerpoint-studio` を追記して、各端末の次回 `chezmoi apply` で配備済み残骸を片付ける。
- Python の整形・lint は、上流（skill-lab）の書き方のまま保つため、このリポジトリの `ruff` の対象から外す（`pyproject.toml` の `extend-exclude`）。
- スキルの試験（`tests/`）はスキルの中に置いたまま配布する（このリポジトリの `mise run verify` の対象ではない）。
- 手動起動（`disable-model-invocation: true`）は chezmoi 側の配布設定。`scripts/sync_skill_lab.py` が取り込み時に自動適用し、`--check` も適用後の内容を比較する。理由は [スキルの frontmatter の方針](skill-frontmatter.md#手動起動disable-model-invocation)。

## 更新の手順

skill-lab 側で直してコミットし、このリポジトリで次を実行する（取り込むのは**コミット済みの版**だけ。未コミットの変更があると止まる）。

```bash
commit=$(git -C "$HOME/src/skill-lab" rev-parse HEAD)
python3 scripts/sync_skill_lab.py slide-studio --commit "$commit" --check
python3 scripts/sync_skill_lab.py slide-studio --commit "$commit"
```

実行時に生える `.venv` や `node_modules` は消さない。置き換えたら feature ブランチでコミットする。
シンボリックリンクにしない理由は [conference-video](conference-video.md) の同名の節と同じ。
