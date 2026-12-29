# dotfiles リポジトリの編集規約

リポジトリ直下 `AGENTS.md` の常時規則に加え、編集・検証の場面で要る規則。

検証コマンドは [dotfiles-ops の検証表](../SKILL.md#検証)。

## 検証結果の限界（見落としやすい不変条件）

- `*.tmpl` は pre-commit が素通りするため、編集時は必ず `scripts/lint_templates.py` も回す。
- `pre-commit run --all-files` は未追跡の新規ファイルを検査しない。新規ファイルは `uv run pre-commit run --files <パス>` で回し、秘密検出（gitleaks `--staged`）は `git add` 後に効く点に注意。
- sandbox 内の `chezmoi diff` は `~/` 不可視で全件「new file」になるため証拠にならない（sandbox 外で実行。worker は実行せず報告に書く）。
- worker は担当試験を優先し、`mise run verify:all` は親が 1 本ずつ回す。
- `*.ps1` / `*.ps1.tmpl`、`home/dot_config/powershell/`、`home/.chezmoiscripts/300_windows/` を触ったら Windows 実機の PowerShell で検証する（WSL では未検証）。詳細: [windows-verification.md](windows-verification.md)。

## `ai/*` worktree での作業（本体のパスへ出ない）

- cwd が `.tmp/worktrees/<slug>/` のとき、本体（`~/.local/share/chezmoi`）と他 worktree は作業ツリー外で `cd`・`ls`・`cat` に ask が出る。参照は `git show origin/main:<パス>`・`git diff origin/main...HEAD`・`git show ai/<slug>:<パス>` を使う。
- `cd` は worktree 内の絶対パスのみ（`cd ~/…`・`cd $VAR` は不可。[上流の不具合](../../../../docs/spec/temporary-workarounds.md#pi-permission-system-の-cd-先の誤判定)）。
- `.tmp/` は worktree と一緒に消える。再利用するものはコミット、残したい資料は `.tmp/keep/`、使い捨ては `.tmp/<話題>/` に置く（`TMPDIR` を本体や `/tmp` に一本化しない）。
- エージェントが本体を更新するのは、利用者が明示指示した `mise run safe-update` のみ。生の `chezmoi apply` / `update`、`mise run fleet-update`、`tachy init --apply` は人間専用。`ai/*` worktree では端末反映を行わず、PR の統合と本体 `main` での反映を分ける。

## chezmoi の作法

chezmoi 一般の知識と落とし穴は [chezmoi の使い方](chezmoi.md)。このリポジトリ固有の規則:

- `home/.chezmoiscripts/` の `run_once_` / `run_onchange_` / `run_after_` と 3 桁番号体系を崩さない。対話入力必須や長時間実行スクリプトは追加しない。
- シェルスクリプト先頭に `set -eu`。`.tmpl` は OS 分岐・chezmoi データ・秘密が必要なときだけ付け、変数確認は `{{- if and (hasKey . "var") .var }}`。
- `.ps1` / `.ps1.tmpl` の UTF-8 BOM（`powershell-utf8-bom` hook）と `SKILL.md` frontmatter（`skill-frontmatter-local` hook）は pre-commit で機械検査される。`:` や `#` を含む `description` は二重引用符で囲む。
- **コメントは「その行を編集するときに要る注記」だけ**。仕組み・判断・経緯・実測値は `docs/` を正本にし参照先だけ示す（`# see docs/spec/...`）。正本対応は [コメントの書き分け](../../../../docs/spec/agent-config-generation.md#コメントの書き分け)。
- 秘密は Bitwarden / sops + age。sudo パスワードは保存せず実行時に端末で尋ねる。
- `chezmoi init` 前提は可（[ADR-0038](../../../../docs/adr/0038-allow-chezmoi-init-dependency.md)。更新は `chezmoi update --init`）。ただしマシン判定は `.chezmoitemplates/` の共有テンプレートに置き `apply` ごとに評価させる（`[data]` は `init` 時のみ更新）。

## docs・README・試験・補助スクリプト

- 運用手順・コマンド追加時は `docs/` と `index.md` を更新。`README.md` は「最短で動かす」入口だけ（背景や詳細は `docs/` へ）。
- 新しい試験ファイルは `scripts/verify.py` の該当 `Rule` に登録し、`uv run --with pytest --with pyyaml --no-project pytest test/test_verify.py -q` で漏れを先に確認する。
- 利用者に実行してもらう補助スクリプトは `krun <話題> [引数]` で示す。規則は [krun-helper.md](krun-helper.md)。
- コミットメッセージは [AGENTS.md](../../../../AGENTS.md) とグローバル指示のコミット規則に従う。
- `AGENTS.md` は 45 行以内の平らな文書（常時規則を増やさず、編集時規則はこのスキルへ置く）。
