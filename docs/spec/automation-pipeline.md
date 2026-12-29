# main への自動統合と端末安全更新パイプライン

`ai/*` の PR は、3 OS CI と隔離スモークを通して `main` に統合する（[ADR-0049](../adr/0049-dotfiles-github-flow-single-main.md)）。端末への適用は統合と分離し、利用者が行うか、明示指示を受けたエージェントが本体 `main` で行う（[ADR-0050](../adr/0050-allow-agent-safe-update-with-hardened-boundary.md)）。

> **他のリポジトリ**: [ADR-0048](../adr/0048-tachy-v2-tiered-pipeline.md) の `tachy` は `fast`（CI）、`checked`（3 色検問＋CI）、`strict`（GitHub App＋CODEOWNERS）を選べる。この文書は `dotfiles` の strict 運用を扱う。会社機から `dotfiles` への書き込みは行わない。

インタラクティブな全体フロー図（経路フィルタ・ダーク/ライト切替付き単体 HTML）は **[automation-pipeline.html](automation-pipeline.html)** をブラウザで直接開いて参照できる。

## 全体構成（5 段階）

| 段階 | 入口・仕組み | 人手介入の要否 |
| --- | --- | --- |
| 1. 隔離 worktree 実装 | Git / T3 の `ai/*` worktree（`origin/main` 基点） → 実装 → `mise run verify:all` ＋ 独立 `reviewer` 監査 → ローカル commit | 計画合意のみ（ローカル自走） |
| 2. PR 提出 | `tachy pr`（専用 GitHub App `applejxd-dotfiles-ai`、`gitleaks` 走査＋`ai/*` 非強制 push＋Auto-Merge 予約） | 不要 |
| 3. 3 OS CI と権限境界 | `.github/workflows/ci.yml`（`policy`・`static`・`linux`・`windows`・`macos` → `ci-gate`）＋ `main` の Ruleset ＋ `.github/CODEOWNERS` | 通常パスは**無承認**／保護パスは通常の **PR Approve**／`.github/workflows/**` は**人手 push** |
| 4. 終了後の自動片付け | リモート: `delete_branch_on_merge` ＋ `cleanup-closed-ai-branch.yml` ／ ローカル: `tachy cleanup --worktrees` | 不要 |
| 5. 端末反映 | 本体 `main` で `mise run safe-update` | エージェントは利用者の明示指示がある場合のみ。失敗時は管理ファイルを自動で切り戻す |

## 隔離スモーク検査（`scripts/isolated_smoke.py`）

実機の `$HOME` や永続状態に一切触れず、使い捨てディレクトリに対して chezmoi の展開と主要設定の起動スモークを実行する。

```bash
# 隔離環境での init + 2 回 apply + 残差分 0 件 + 起動スモーク
mise run smoke:isolated
# または
uv run --no-project python scripts/isolated_smoke.py isolate

# 既存の展開先（実 $HOME など）への非破壊ヘルスチェックのみ
uv run --no-project python scripts/isolated_smoke.py check-dest "$HOME"
```

### 検証項目

1. `chezmoi init --force --no-tty`: `home/.chezmoi.toml.tmpl` がエラーなく描画されること。
2. 1 回目 `chezmoi apply --exclude scripts,externals --no-tty --force`: 全テンプレートと `modify_` スクリプトが完走すること。
3. `chezmoi diff --exclude scripts,externals`: **1 回目適用直後の残差分が 0 件**であること（初回作成と更新で出力がずれる非冪等な `modify_` を検出する）。
4. 2 回目 `chezmoi apply --exclude scripts,externals`: 再実行しても失敗しないこと。
5. 生成物の起動スモーク（`check-dest` 共通）:
   - Pi 設定 JSON 5 ファイル（`settings.json`・`mcp.json`・`compaction.json`・`pi-permission-system/config.json`・`subagent/config.json`）が構文正当な JSON オブジェクトであること。
   - `git config --file <dest>/.config/git/config --list` が成功すること。
   - `vim -Nu <dest>/.vimrc -es -c qa!` がローカル環境で成功し、かつ `SSH_CONNECTION` 設定時に `unnamedplus` が無効化されていること。
   - Windows: `pwsh -NoProfile` で `<dest>/.config/powershell/profile.ps1` がエラーなく読み込め、`.local/bin/krun.cmd --help` が成功すること。
   - Linux / macOS: `bash --norc` で `shellenv.sh`、`zsh -f` で `.zshenv` + `shellenv.sh` が読み込め、`.local/bin/krun --help` が成功すること。
   - Linux（Ubuntu 23.10+・`~/.t3` 存在時、advisory 検査 `t3-browser-apparmor`）: `/proc/sys/kernel/apparmor_restrict_unprivileged_userns` が `"1"` なのに `/etc/apparmor.d/t3-chrome-headless-shell` が不在のときは `status: "warning"` を返す。**`warning` は `ok: true` を維持し、自動ロールバックを発動させない**（`sudo` 不要の非破壊検知）。`chezmoi_safe_update.py` は出力 JSON と `state.json` の `last_attempt.warnings` へ記録し、`fleet_update.py` も更新成功のままサマリ表の `WARNINGS` 列・標準エラーの `[ADVISORY:<host>]`・JSON 出力の `warnings` へ伝搬する。

**見ない範囲**: `.chezmoiscripts/` の実実行（パッケージ導入・レジストリ・sudo）と `.chezmoiexternal` のネットワーク取得は除外している。スクリプト込みの初回導入検証は [Docker での cold start 検証](testing.md#docker-での-cold-start-検証) が担う。

## main への統合

`ci.yml` の Linux・Windows・macOS ジョブは pytest の後に、ランナーの一時領域を使って隔離スモークを実行する。結果は `ci-gate` に集約する（macOS ランナー未割り当て時の扱いは [CI 仕様](testing.md#3-os-の-github-actionsciyml-と-ci-gate)を参照）。

保護核の 73 パターンは [`.github/CODEOWNERS`](../../.github/CODEOWNERS) と [`scripts/ci_policy.py`](../../scripts/ci_policy.py) で一致させる。配布境界・実機更新処理・実行テンプレートと `modify_`・権限とパッケージ定義・Git/シェル起動設定・PATH 上の実行ファイルなどを含む。対象変更は CI に加え Code Owner の通常 PR Approve が必要となる。`.github/workflows/**` を含む変更の push は人が行う。

## 端末の安全更新と自動切り戻し（`scripts/chezmoi_safe_update.py`）

各端末（Windows / Ubuntu / WSL / macOS）の本体リポジトリのルートで実行する。
旧 `develop` など非 `main` ブランチの端末では、本体で `git switch main` してから `mise run safe-update` を実行する。

- `apply-main` の適用元は `~/.local/share/chezmoi`、適用先は `Path.home()` に固定する。POSIX では実 UID のホームと実パスが一致しない場合に拒否する。
- `.git` がディレクトリで、Git の管理ディレクトリと共通ディレクトリが一致し、現在のブランチが `main` の場合に限る。linked worktree と detached HEAD は拒否する。
- `GIT_*` 環境変数はすべて除去し、`GIT_NO_REPLACE_OBJECTS=1` のみ設定する。解決後の `origin` URL が信頼済みの `applejxd/dotfiles` を指すことを確認してから `git fetch origin main` を実行し、取得した `origin/main` へ fast-forward 可能なときだけ進む。
- CLI は `--dry-run`、`--exclude-scripts`、`-q` / `--quiet`、`--apply-timeout`（1〜3600 秒）だけを受け付ける。エージェントの [bash 許可形](agent-config-generation.md#permission-system-の設定) はその一部に限る。`status` / `rollback` の直接実行や `fleet-update` は人間向け。

隔離プレフライトは構成の破損を見つける検査であり、任意コードを封じ込めるセキュリティ境界ではない。適用を許す条件は [セキュリティ仕様](security.md#端末の反映と安全更新の境界) に置く。

```bash
# 隔離プレフライト → 本番 init/apply → 実機スモーク（失敗時は直前 SHA へ自動切り戻し）
# 標準エラー（stderr）へ日本語の N/M 進捗と apply のリアルタイム出力・無音時ハートビートを出す（--quiet で抑止）
mise run safe-update

# 事前確認のみ（実機 $HOME を変えずに隔離プレフライトと実行予定 scripts 一覧を表示）
mise run safe-update -- --dry-run

# scripts と externals を除外して管理ファイルを安全更新する
mise run safe-update -- --exclude-scripts

# 人間専用: 現在の記録（last_good_sha と直近の試行結果）を見る
uv run --no-project python scripts/chezmoi_safe_update.py status

# 直前の正常世代（または指定 SHA）へ管理ファイルを手動で切り戻す
uv run --no-project python scripts/chezmoi_safe_update.py rollback
uv run --no-project python scripts/chezmoi_safe_update.py rollback --to <commit-sha>
```

### 非対話実行と逐次進捗表示

- **Linux `apt` / `needrestart` の完全非対話化**: `home/.chezmoitemplates/apt-noninteractive.sh.tmpl` の `apt_get_noninteractive`（テンプレート系 Linux `apt` スクリプト共通、`run_once_after_130_shell.sh` は非テンプレート `.sh` のため同等ヘルパを直接定義）は、`sudo` の既定 `env_reset` に消されないよう **`sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 NEEDRESTART_MODE=l UCF_FORCE_CONFFOLD=1 apt-get -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold ...`** で実行する（注: `sudoers` で特定バイナリのみ許可する環境では `sudo env` が拒否され得る）。これにより、Ubuntu の `needrestart` 対話画面（サービス再起動確認 TUI）や `dpkg` / `ucf` の設定ファイル変更確認で停止するのを防ぎつつ、実行中サービス（`t3code` / `sshd` 等）の意図しない強制再起動も抑止する。`chezmoi_safe_update.py` 側でも `chezmoi init` / `apply` の子プロセス環境へ同じ既定変数を二重注入する。
- **日本語 N/M 逐次進捗出力（`stderr`）**: `chezmoi_safe_update.py`・`isolated_smoke.py`・`fleet_update.py` は、`stdout` の JSON / 表出力契約を維持したまま、`stderr` へ `[safe-update 1/6]`〜`[safe-update 6/6]`（`--dry-run` は `1/3`〜`3/3`、`rollback` は `1/4`〜`4/4`、`smoke` は `1/5`〜`5/5`、`fleet-update` は完了ごとの `1/N`〜`N/N`）の日本語進捗を即時出力する。`chezmoi init` / `apply` の標準出力・標準エラーもリアルタイムに `stderr` へ転送し、15 秒以上出力が途切れた場合は経過時間付きのハートビートを出して無言待機を防ぐ（機械処理で抑止したい場合は `--quiet` / `-q` を指定する）。
- **対話端末での事前 `sudo` 認証と keepalive**: Unix の対話端末で実行予定スクリプトに `sudo` を使用するものが含まれ、かつ `sudo -n true` が未認証の場合、本番適用とハートビート開始前に `safe-update` 自身が日本語案内を出して先に `sudo -v` を完了させる（認証失敗・キャンセル時は実機 `$HOME` に触れず `stage: "sudo_auth"`, `dest_untouched: true` で終了）。認証後は本番 `apply` 中の期限切れを防ぐため 45 秒間隔の `sudo -n true` keepalive を併用する（非 TTY や `--exclude-scripts`、Windows、または `sudo` を使わないスクリプトのみのときはスキップ）。

### 状態遷移と 2 段防御の不変条件

記録先は `~/.local/state/dotfiles-safe-update/state.json`（一時ファイル + `os.replace` によるアトミック更新、同ディレクトリの `update.lock` で二重起動を排他）。

1. **クリーン確認**: source リポジトリに未コミット変更がある場合は何もせず中止する。
2. **第 1 段（実機無傷の隔離プレフライト）**: 更新先 SHA と、異なる場合の更新前 `HEAD`（従来の `update` では `last_good_sha` 未記録時のみ更新前 `HEAD`）を一時 detached worktree で `isolated_smoke.py` に通す。不合格なら**実機 `$HOME` と source ブランチに一切触れず**終了コード 1 で止まる（注: プレフライトは `BW_SESSION` を遮断して走るため、Bitwarden テンプレート固有の展開は本番段でのみ評価される）。
3. **予定スクリプトの採取**: `chezmoi status --include scripts` から今回走る一覧を控え、source の `.chezmoiscripts/` のファイル名（chezmoi の命名規則）で「未実行」（`run_once_` / `run_onchange_`。`pending_scripts`）と「毎回実行」（`once_` / `onchange_` の無い `run_`。`always`）に分ける。毎回実行は実行履歴を持たず常に `R` で出るため、予定スクリプトの件数・一覧と `pending_scripts` には含めず、除外した件数だけを別に表示する（切り戻し時の JSON と `state.json` の `always_scripts` にだけ一覧を残す）。ただし sudo 判定と副作用警告の対象には毎回実行も含める。分類はファイル名を読むだけで、本番 apply 前に外部コマンドや待ちを足さない。名前から対応が取れないスクリプトは未実行として扱い、`status` 自体の取得失敗は `<unknown>` として安全側に警告する。
4. **既存 `chezmoi.toml` の退避と恒久 source からの本番適用**: 本番 `chezmoi init` 実行前に既存の `chezmoi.toml` が存在すれば、`~/.local/state/dotfiles-safe-update/last_chezmoi.toml.bak` へ原子的にバックアップを退避する（さらに `home/.chezmoi.toml.tmpl` 側でも既存 `[data]` を自動温存する）。また、`.chezmoi.workingTree` や `.chezmoi.sourceDir` を使うテンプレート（`ccd`・`chezmoi.toml` hooks 等）に使い捨てパスを焼き込まないよう、**本体 `source` ディレクトリ自身**を更新先 SHA に向けて `chezmoi init --force` → `chezmoi apply --no-tty --force`（注意: `--force` のため実機 `$HOME` 側の未 `re-add` 手動編集は上書きされる）を実行し、直後に実機 `$HOME` へ `check-dest` スモークを走らせる。
5. **成功時**: `last_good_sha`（および退避した場合は `last_chezmoi_config_backup`）をアトミック更新して終了コード 0 で完了する。
6. **第 2 段（失敗時の自動ファイル切り戻し）**: 本番 `apply`（タイムアウト・中断を含む）または実機 `check-dest` が失敗した場合、退避済みの `last_chezmoi.toml.bak` が構文正当な TOML であれば `chezmoi.toml` を原子的に復元した上で、本体 `source` を検証済みの更新前 `HEAD`（従来の `update` では記録済みなら `last_good_sha`）へ戻し、本体 `source` から `--exclude scripts,externals` で管理ファイル群を自動復元して終了コード 1 を返す（退避済み `chezmoi.toml` を復元できた場合は旧世代の `init` 再実行を省略して手動 `[data]` の上書きを防ぐ。退避ファイルが破損していた場合や復元に失敗した場合は例外でロールバック全体を中断せず、旧世代の `init` へフォールバックする）。手動 `rollback` 実行時も適用前に `last_chezmoi.toml.bak` を退避し、有効な既存 `chezmoi.toml` がある場合は旧世代 `init` による手動 `[data]` 消失を避けるため `init` を省略する（適用・スモーク失敗時は退避バックアップから復元する）。

### 自動では戻らない境界（chezmoi scripts・新規追加ファイル）

既存の管理ファイル（`~/.vimrc`・`~/.config/**`・`~/.pi/agent/**` 等）は上記の自動ロールバックで直前世代へ戻るが、**以下の変化は旧世代の単純再展開だけでは戻らない**。

- `run_once_` / `run_onchange_` / `run_` スクリプトが行った OS パッケージ導入・削除（apt / brew / winget / scoop / mise）、レジストリ変更、サービス再起動、システム設定変更
- `~/.config/chezmoi/chezmoistate.boltdb` に記録された `scriptState` / `entryState`
- 新しい世代でだけ追加された新規ターゲットファイル（旧世代の `.chezmoiremove` には載っていないため宛先に残る）
- `.chezmoiexternal` が初回取得した外部リポジトリ（`.zinit`・`.vim/colors/iceberg.vim` 等）

本番適用時に `run_*` スクリプトが予定されていた状態で失敗・切り戻しが起きた場合、CLI は JSON 出力の `side_effect_warning` と `pending_scripts`（未実行分）・`always_scripts`（毎回実行分）に該当スクリプト一覧を必ず明示する。

## 複数端末の一括安全更新と idle セッション再読込（`scripts/fleet_update.py`）

T3 Code にリンク済みの全環境を二重管理せずに自動発見し、各端末で `scripts/chezmoi_safe_update.py update` を並列実行した上で、更新成功端末の idle エージェントセッションだけを安全に再読込する**人間実行向け CLI**。他ホストにも適用するため、エージェントは実行しない。

```bash
# 対象ホスト一覧の事前確認（無破壊）
uv run --no-project python scripts/fleet_update.py discover

# 全ホストへ --dry-run（隔離プレフライトと pending_scripts 確認のみ）
uv run --no-project python scripts/fleet_update.py update --dry-run

# 全ホストを並列安全更新＋成功ホストの idle セッションを再読込
mise run fleet-update

# 特定ホストのみ／ブランチ一時指定／スクリプト込み／recycle 抑止
uv run --no-project python scripts/fleet_update.py update --host <name> --branch main --include-scripts --no-recycle
```

### ホスト自動発見と `hosts.toml` による上書き

1. **自機（`local`）**: 常に既定で含める（`--no-local` で除外可能）。
2. **T3 Code 自動発見（秘密ファイル非接触）**:
   - 第一候補: `t3 environment list --json`
   - フォールバック: `T3CODE_HOME/userdata/statev2.sqlite`（既定 `~/.t3/userdata/statev2.sqlite`）の `peer_environment_links` テーブルを **read-only（`mode=ro`）** で参照する（`secrets/` 配下には触れない）。
   - URL のホスト部とラベルから、Windows 上でラベルに `WSL` を含むリンクは `wsl`（`wsl.exe -l -q` からディストロを自動解決）、通常のホスト名・IP を持つリンクは `ssh` として分類する。リレー URL（`*.t3coderelay.com`・`*.t3.codes`・`*.trycloudflare.com`・`*.ngrok.io`・`*.ngrok-free.app`）のみや、ラベルに `WSL` を含まないループバック URL のみ（SSH トンネル等）で接続先を自動導出できないリンクは `skipped_unresolved` とし、`hosts.toml` での補完を案内する。
3. **任意設定ファイル（`~/.config/dotfiles-fleet/hosts.toml`、無くても動作）**:
   - `[defaults]` で `default_branch`・`exclude_scripts`・`recycle_idle`・`timeout`・`max_workers`・`repo_path` の既定値を指定できる。
   - `[[overrides]]` で `environment_id` / `label` / `match_name` 一致による接続先補完（`ssh_target` / `distro`）・無効化（`enabled = false`）・ブランチや `recycle_idle` の個別上書きができる。
   - `[[hosts]]` で T3 未導入の端末（Raspberry Pi 等）を静的に追加できる。

### 実行と `t3 environment recycle-idle` 連携

- リモート（`ssh` / `wsl`）では既定で `--exclude-scripts` を付与して管理ファイルのみを安全更新する（`--include-scripts` で解除、ローカルは既定で通常更新し `--exclude-scripts` で除外可能）。`ssh` には `-n`・`BatchMode=yes`・`ConnectTimeout=10` を付与し、ホスト名・ディストロ名・ブランチ・リポジトリパスは先頭ハイフンとシェルメタ文字を拒否する。
- 内側の `chezmoi_safe_update.py` には `--timeout` より短い `--apply-timeout`（自動ロールバック用の余裕を引いた値）を明示して渡す。万が一外側タイムアウト（終了コード `124`）で強制中断された場合は状態不明として表示するため、対象ホストで `chezmoi_safe_update.py status` を確認する。`--include-scripts` で長時間スクリプトを走らせる場合は `--timeout` を十分に広げる。
- `ssh` / `wsl` のリモート実行は POSIX シェル（`bash`）を前提とする。Windows ホストを SSH ピアとして自動発見した場合は `hosts.toml` の `[[overrides]]` で `enabled = false` または `wsl` へ上書きする。
- 更新成功ホスト（`--dry-run` / `--no-recycle` 以外）では、そのホスト自身で `t3 environment recycle-idle --json` を実行する。`t3` 未導入・旧版で未対応・サーバ未起動の場合も更新自体は失敗にせず、サマリに `unsupported` / `not_running` / `failed` として表示する。
- オフラインや失敗ホストがあっても他ホストは完走させ、1 台でも更新失敗があれば終了コード `1` を返す。

### 運用 FAQ・トラブルシューティング（`fleet-update`）

| 症状 | 原因 | 対応 |
| --- | --- | --- |
| リモート環境が `skipped_unresolved` になる、またはトンネル断で T3 リンクが `unreachable` になる | T3 Code のリンク環境を SSH forwarding のループバック URL（`http://127.0.0.1:<port>`）または T3 Connect 等のリレー URL（`*.t3coderelay.com`・`*.t3.codes` 等）のみで登録している | Tailscale Serve URL（`https://<host>.<tailnet>.ts.net`）でリンクし直すと `hosts.toml` なしで自動発見・双方向連携できる（[T3 Code のリモートアクセス](t3code-remote-access.md#手動で行うもの)）。リレー維持のまま対象に含める場合や除外する場合は `~/.config/dotfiles-fleet/hosts.toml` の `[[overrides]]` で `ssh_target` または `enabled = false` を指定する |
| `fleet-update` で `Permission denied` が出る（短縮名での手動 `ssh <host>` は通る） | `fleet-update` は T3 リンク URL 由来の FQDN（`<short-name>.<tailnet>.ts.net`）を宛先に使うため、`~/.ssh/config` の `Host` 行に短縮名しか書いていないと専用 `IdentityFile` や `IdentitiesOnly yes` が効かない | 下の例のように `~/.ssh/config` の `Host` 行へ短縮名と Tailscale FQDN をスペース区切りで併記する |
| 初回の `fleet-update` で `Host key verification failed` が出る | `fleet-update` は非対話（`BatchMode=yes`）で SSH 接続するため、未登録の FQDN に対するホスト鍵確認で失敗する | 初回のみ `ssh <short-name>.<tailnet>.ts.net true` を対話実行して `known_hosts` に登録する |
| `FAILED: script not found: ~/.local/share/chezmoi/scripts/chezmoi_safe_update.py` | リモート端末側の `~/.local/share/chezmoi` が `chezmoi_safe_update.py` 導入前の旧コミットで止まっている | 初回のみ `ssh <host> "git -C ~/.local/share/chezmoi pull --ff-only"` を実行してから `mise run fleet-update` を再実行する |

`~/.ssh/config` の記述例（短縮名と Tailscale FQDN のどちらでも同じ鍵と設定を適用する）:

```sshconfig
Host <short-name> <short-name>.<tailnet>.ts.net
    HostName <short-name>
    User <user>
    IdentityFile ~/.ssh/<key>
    IdentitiesOnly yes
```

[仕様一覧へ戻る](index.md)
