# experiment-runner（統計実験ループと離席中 worktree 監督スキル）

①在席中のベンチマーク改善を行う複数 seed 統計実験ループ（`scripts/exp.py`）と、②利用者の離席中に専用 git worktree の子エージェントへ検証・実験を反復させる無人シフト監督（`scripts/away_guard.py`）を提供するスキル。
離席中モードの運用設計・実測リハーサル・stock pi の前提は [離席中モードの設計・実測](away-shift.md) を参照する。

- **配布の場所**: `home/dot_agents/skills/experiment-runner/`（`chezmoi apply` で `~/.agents/skills/experiment-runner/` へ）。pi など、`~/.agents/skills` を読む CLI から使える。
- **正本は skill-lab**（個人のスキル開発用リポジトリの `skills/experiment-runner/`）。ここへは**複製**（vendor）で、このリポジトリでは編集しない。直すときは skill-lab 側で直して、取り込み直す。
- **取り込んだ版**: skill-lab のコミット `3df2ad2`（2026-12-16）の追跡ファイル（18 件。`git archive` で取得）。
- **主な機能**:
  - `exp.py`: 複数 seed 実行と ledger（`.exp/ledger.jsonl`）記録、未指定 `{key}` プレースホルダの事前拒否（`{{` / `}}` エスケープ対応）、95% ブートストラップ信頼区間・Cohen's d・Mann–Whitney U 検定・共通 seed ペア比較（符号検定付き）・`--all-metrics` 全指標一括比較、検証分割の予算管理と排他ロック。
  - `away_guard.py`: 専用 worktree とブランチ準備（`prepare`）、期限・予備時間・最大サイクル・STOP ファイル判定（`check`）、サイクル記録（`log`）、本体無傷・プロセス事後監査（`audit`、削除済み worktree 許容・負値引数拒否）。

## 契約と依存

| 項目 | 内容 |
| --- | --- |
| 実行環境 | 標準ライブラリの `python3`（スクリプトは `python3 ~/.agents/skills/experiment-runner/scripts/*.py` で実行）。外部依存なし |
| モード分離 | 在席中のベンチマーク改善（①）から無断で離席中モード（②）へ昇格しない。②は利用者が離席と戻る時刻を明示したときだけ使う |
| 回帰試験 | 3 OS CI と `verify` はスキル内の `tests/test_exp.py` と `test/agents/test_away_guard.py` を実行 |

## このリポジトリでの扱い

- `home/.chezmoiignore.tmpl` で、テスト実行時に作られる作業領域（`.pytest_cache`・`.ruff_cache`・`.tmp`・`__pycache__`）を配布・取り込みの対象から外す。
- スキルの試験（`tests/`）と評価（`evals/`）は、スキルの中に置いたまま配布する。
- `test/agents/test_away_guard.py` には、配布除外と監査対象プロセスの終了シグナルの検査がある。
  終了シグナルの検査が正本に入った版を同期するまで、このリポジトリ側の試験を残す。
- Python の整形・lint と Markdown lint は、上流（skill-lab）の書き方のまま無改変で保つため、このリポジトリの対象から外す（`pyproject.toml` の `extend-exclude` と `.markdownlint-cli2.jsonc` の `ignores`）。
- 同期ファイル名は `skill-lab` の `git archive` と一致させ（`scripts/away_guard.py`・`scripts/exp.py`）、`SKILL.md` の呼び出し方（`python3 ~/.agents/skills/...`）と既存 4 スキルの方針に揃える。
- `SKILL.md` の frontmatter は上流（skill-lab）のまま無改変で保ち、自動選択の対象にする（`disable-model-invocation` なし）。理由は [スキルの frontmatter の方針](skill-frontmatter.md#手動起動disable-model-invocation)。

## 更新の手順

skill-lab 側で直してコミットし、このリポジトリで次を実行する（取り込むのは**コミット済みの版**だけ。未コミットの変更があると止まる）。

```bash
commit=$(git -C "$HOME/src/skill-lab" rev-parse HEAD)
python3 scripts/sync_skill_lab.py experiment-runner --commit "$commit" --check
python3 scripts/sync_skill_lab.py experiment-runner --commit "$commit"
python3 scripts/sync_skill_lab.py experiment-runner --commit "$commit" --check
```

置き換えたらスキル内の `tests/test_exp.py` が引き続き CI と `verify` の対象に入ることを確認する。
`test/agents/test_away_guard.py` も実行し、整合を確認してから `ai/*` worktree で PR を提出する。シンボリックリンクにしない理由は [video-studio](video-studio.md) の同名の節と同じ。
