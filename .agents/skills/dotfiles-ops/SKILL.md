---
name: dotfiles-ops
description: "この chezmoi dotfiles リポジトリのファイル編集・検証、テンプレート（*.tmpl / modify_）、スクリプト属性・実行順、.chezmoiignore / .chezmoiremove の競合、pi-permission-policy.json の変更・検査、ai/* worktree の並列実装と束ね、pi 拡張の評価・修理を扱う。「テンプレートを直して」「inconsistent state が出る」「このパスを許可してよい？」「worktree を束ねて」「pi の拡張を見直して」で使う。他のリポジトリの編集には使わない。"
---

# dotfiles の編集と運用

- **編集**: [規約](references/repository-rules.md)・[chezmoi の作法](references/chezmoi.md)。source state を編集する。
- **worktree**: [運用](../../../AGENTS.md#ai-worktree-の運用)・[依頼契約](references/worker-contract.md)・[束ね](references/bundle-and-stack.md)。
- **pi 拡張**: [評価と修理](references/pi-extensions.md)。

## 検証

[選択規則](../../../docs/spec/development.md#検証の方針と選択実行)。Windows の `python3` は `py -3` または `uv run --no-project python`。

| 対象 | コマンド |
| --- | --- |
| pi の設定・agent 関連 | `uv run --with pytest --with pytest-xdist --with pyyaml --no-project pytest test/agents/ -q -n 4 --dist worksteal` |
| Windows 資産（静的） | `uv run --with pytest --no-project pytest test/test_windows_assets.py -q` |
| chezmoi の展開範囲 | `uv run --with pytest --no-project pytest test/test_chezmoi_templates.py -q` |
| シェル | `git ls-files '*.sh' \| xargs mise exec shellcheck -- shellcheck` |
| テンプレート | `mise exec -- python3 scripts/lint_templates.py` |
| docs の索引整合 | `mise exec -- python3 home/dot_agents/skills/sdd-docs/scripts/lint_docs.py` |
| 展開結果 | `chezmoi diff`（sandbox 内では不可） |

## 権限ポリシーを変えるとき

`home/.chezmoitemplates/pi-permission-policy.json` の編集前に[手順](references/permission-policy.md)を読み、通常例・拒否例を判定表で検証する。
