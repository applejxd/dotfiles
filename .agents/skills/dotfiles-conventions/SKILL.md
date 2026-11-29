---
name: dotfiles-conventions
description: "chezmoi の dotfiles リポジトリのファイルを編集する・検証するときの規則。*.tmpl・.chezmoiscripts・*.ps1・SKILL.md・docs・README・試験の登録・補助スクリプトの示し方・コミットメッセージを扱う。「このリポジトリのファイルを直して」「スクリプトやテンプレートを足して」「検証して」で使う。pi の権限ポリシー（pi-permission-policy.json）の allow・deny・ask の判断・変更・検証にも使う（「このパスを許可してよい？」「権限ポリシーを見直して」）。他のリポジトリには使わない。"
---

# dotfiles リポジトリの編集・検証の規則

リポジトリ直下 `AGENTS.md` の常時規則に加え、編集・検証の場面で要る規則。

## 検証

変更に応じて該当するものを実行する（選択規則は [検証の方針](../../../docs/spec/development.md#検証の方針と選択実行)）。

| 対象 | コマンド |
| --- | --- |
| pi の設定・agent 関連 | `uv run --with pytest --with pytest-xdist --with pyyaml --no-project pytest test/agents/ -q -n 4 --dist worksteal` |
| Windows 資産（静的） | `uv run --with pytest --no-project pytest test/test_windows_assets.py -q` |
| chezmoi の展開範囲 | `uv run --with pytest --no-project pytest test/test_chezmoi_templates.py -q` |
| シェルスクリプト | `git ls-files '*.sh' \| xargs mise exec shellcheck -- shellcheck` |
| テンプレート（描画して検査） | `mise exec -- python3 scripts/lint_templates.py` |
| docs の索引整合 | `mise exec -- python3 home/dot_agents/skills/sdd-docs/scripts/lint_docs.py` |
| 展開結果 | `chezmoi diff`（sandbox 内では不可） |

### 検証結果の限界（見落としやすい不変条件）

- `*.tmpl` は pre-commit が素通りするため、編集時は必ず `scripts/lint_templates.py` も回す。
- `pre-commit run --all-files` は未追跡の新規ファイルを検査しない。新規ファイルは `uv run pre-commit run --files <パス>` で回し、秘密検出（gitleaks `--staged`）は `git add` 後に効く点に注意。
- sandbox 内の `chezmoi diff` は `~/` 不可視で全件「new file」になるため証拠にならない（sandbox 外で実行。worker は実行せず報告に書く）。
- worker は担当試験を優先し、`mise run verify:all` は親が 1 本ずつ回す。
- `*.ps1` / `*.ps1.tmpl`、`home/dot_config/powershell/`、`home/.chezmoiscripts/300_windows/` を触ったら Windows 実機の PowerShell で検証する（WSL では未検証）。詳細: [references/windows-verification.md](references/windows-verification.md)。

## `ai/*` worktree での作業（本体のパスへ出ない）

- cwd が `.tmp/worktrees/<slug>/` のとき、本体（`~/.local/share/chezmoi`）と他 worktree は作業ツリー外で `cd`・`ls`・`cat` に ask が出る。参照は `git show develop:<パス>`・`git diff develop...HEAD`・`git show ai/<slug>:<パス>` を使う。
- `cd` は worktree 内の絶対パスのみ（`cd ~/…`・`cd $VAR` は不可。[上流の不具合](../../../docs/spec/temporary-workarounds.md#pi-permission-system-の-cd-先の誤判定)）。
- `.tmp/` は worktree と一緒に消える。再利用するものはコミット、残したい資料は `.tmp/keep/`、使い捨ては `.tmp/<話題>/` に置く（`TMPDIR` を本体や `/tmp` に一本化しない）。
- 本体へ触るのは、利用者が指示した `chezmoi apply` / `mise run safe-update` だけ。chezmoi のソースは本体（`develop`）なので、`ai/*` PR の統合と反映まで実機には反映されない。

## chezmoi の作法

chezmoi 一般の知識と落とし穴は [chezmoi-usage](../chezmoi-usage/SKILL.md)。このリポジトリ固有の規則:

- `home/.chezmoiscripts/` の `run_once_` / `run_onchange_` / `run_after_` と 3 桁番号体系を崩さない。対話入力必須や長時間実行スクリプトは追加しない。
- シェルスクリプト先頭に `set -eu`。`.tmpl` は OS 分岐・chezmoi データ・秘密が必要なときだけ付け、変数確認は `{{- if and (hasKey . "var") .var }}`。
- `.ps1` / `.ps1.tmpl` は UTF-8 BOM 付き（無いと PowerShell 5.1 が CP932 誤読し日本語コメントが次行を飲み込む）。
- `SKILL.md` frontmatter は `name` = ディレクトリ名、`:` や `#` を含む `description` は二重引用符で囲む（囲まないと黙って読み飛ばされる）。
- **コメントは「その行を編集するときに要る注記」だけ**。仕組み・判断・経緯・実測値は `docs/` を正本にし参照先だけ示す（`# see docs/spec/...`）。正本対応は [コメントの書き分け](../../../docs/spec/agent-config-generation.md#コメントの書き分け)。
- 秘密は Bitwarden / sops + age。sudo パスワードは保存せず実行時に端末で尋ねる。
- `chezmoi init` 前提は可（[ADR-0038](../../../docs/adr/0038-allow-chezmoi-init-dependency.md)。更新は `chezmoi update --init`）。ただしマシン判定は `.chezmoitemplates/` の共有テンプレートに置き `apply` ごとに評価させる（`[data]` は `init` 時のみ更新）。

## 権限ポリシーを変えるとき

対象は `home/.chezmoitemplates/pi-permission-policy.json`。**編集前に** [references/permission-policy.md](references/permission-policy.md) を読む。

## docs・README・試験・補助スクリプト

- 運用手順・コマンド追加時は `docs/` と `index.md` を更新。`README.md` は「最短で動かす」入口だけ（背景や詳細は `docs/` へ）。
- 新しい試験ファイルは `scripts/verify.py` の該当 `Rule` に登録し、`uv run --with pytest --with pyyaml --no-project pytest test/test_verify.py -q` で漏れを先に確認する。
- 利用者に実行してもらう補助スクリプトは `krun <話題> [引数]` で示す。規則は [references/krun-helper.md](references/krun-helper.md)。
- コミットメッセージは [AGENTS.md](../../../AGENTS.md) と `commit` スキルに従う。
- `AGENTS.md` は 45 行以内の平らな文書（常時規則を増やさず、編集時規則はこのスキルへ置く）。
