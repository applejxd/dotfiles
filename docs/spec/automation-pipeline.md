# 全自動統合・main 昇格・端末安全更新パイプライン

計画合意後の `ai/*` 実装・3 OS `ci-gate`・無承認 Squash Auto-Merge・自動片付け（[ADR-0044](../adr/0044-github-app-auto-merge-and-3os-ci.md)）と、3 OS 隔離スモークによる `develop` → `main` 昇格および端末の自動ファイル切り戻し更新（[ADR-0045](../adr/0045-stage3-smoke-promotion-and-safe-update.md)）の全体仕様。

> **一般リポジトリ・会社 PC 向けの標準経路（2026-12-18 追加）**: 専用 Bot や `CODEOWNERS` / Branch Protection 変更を要しない新規リポジトリ・会社 PC では、GitHub Flow（単一 `main`）＋ T3 Code 標準 MCP ＋ [決定論的 3 色信号機検問（`merge_gate.py`）](merge-gate.md)（[ADR-0046](../adr/0046-github-flow-t3-mcp-and-three-color-merge-gate.md)）を標準とし、本ページの `tachy` 経路は `dotfiles` 等の後方互換を維持しつつ 4 段階で縮退する。

インタラクティブな全体フロー図（経路フィルタ・ダーク/ライト切替付き単体 HTML）は **[automation-pipeline.html](automation-pipeline.html)** をブラウザで直接開いて参照できる。

## 全体構成（5 段階）

| 段階 | 入口・仕組み | 人手介入の要否 |
| --- | --- | --- |
| 1. 隔離 worktree 実装 | `tachy start <slug>` → 実装 → `mise run verify:all` ＋ 独立 `reviewer` 監査 → ローカル commit | 計画合意のみ（ローカル自走） |
| 2. PR 提出 | `tachy finish`（専用 GitHub App `applejxd-dotfiles-ai`、`gitleaks` 走査＋`ai/*` 非強制 push＋Auto-Merge 予約） | 不要 |
| 3. 3 OS CI と権限境界 | `.github/workflows/ci.yml`（`policy`・`static`・`linux`・`windows`・`macos` → `ci-gate`）＋ Ruleset `28273156` ＋ `.github/CODEOWNERS` | 通常パスは**無承認**／保護パスは通常の **PR Approve**／`.github/workflows/**` は**人手 push** |
| 4. 終了後の自動片付け | リモート: `delete_branch_on_merge` ＋ `cleanup-closed-ai-branch.yml` ／ ローカル: `tachy cleanup --verify` | 不要 |
| 5. `main` 昇格と端末反映 | 昇格: `.github/workflows/promote-main.yml`（`mise run promote` で手動起動 → 3 OS `isolated_smoke.py` → 人承認 → `main` 更新） ／ 端末: `mise run safe-update`（`scripts/chezmoi_safe_update.py`） | 昇格開始・承認と端末実行は人操作（失敗時のファイル切り戻しは自動） |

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

## `develop` → `main` 昇格（`promote-main.yml`）

他端末の更新先である `main` は、日常統合ブランチ `develop` から以下のゲートを通して昇格させる。

1. 人間端末から `mise run promote`（確認のみは `mise run promote -- --dry-run`。実昇格・dry-run とも `applejxd/dotfiles` の手入力確認を毎回求め、省略手段は設けない）または GitHub Actions UI の `promote-main` を `workflow_dispatch` で起動する。`mise run promote` は `scripts/promote_main.py`（`applejxd/dotfiles` 固定・人間 TTY 専用・起動前に `develop` と `main` の差分コミット数と件名を表示）を呼ぶ。従来の `tachy promote` も Phase 4（[CHG-0069](../change/0069-tachy-v2.md)）まで併記して残る。
2. `ubuntu-24.04`・`windows-2025`・`macos-latest` の 3 OS で、`develop` 先端に対する既存テストと `scripts/isolated_smoke.py isolate` を並列実行する。
3. 3 OS すべてが成功した場合のみ、Environment `protected-path-approval`（`deployment: false`）でオーナー承認待ちに入る。
4. 承認後、`main` を検証済みの `develop` SHA へ更新する（Fast-Forward 優先、不可時は merge commit）。

> `.github/workflows/promote-main.yml` 自体は `.github/workflows/**` 配下のため、専用 GitHub App からは push できない（変更時は利用者が人手で push する。初回昇格後に `dry_run=true` で 3 OS 隔離スモーク＋承認ゲートまで実測済み）。

## 端末の安全更新と自動切り戻し（`scripts/chezmoi_safe_update.py`）

各端末（Windows / Ubuntu / WSL / macOS）で dotfiles を取り込んで適用するときの安全な入口。

```bash
# 隔離プレフライト → 本番 init/apply → 実機スモーク（失敗時は直前 SHA へ自動切り戻し）
# 標準エラー（stderr）へ日本語の N/M 進捗と apply のリアルタイム出力・無音時ハートビートを出す（--quiet で抑止）
mise run safe-update

# 事前確認のみ（実機 $HOME を変えずに隔離プレフライトと実行予定 scripts 一覧を表示）
uv run --no-project python scripts/chezmoi_safe_update.py update --dry-run

# スクリプトを実行せず管理ファイルだけ安全更新する
uv run --no-project python scripts/chezmoi_safe_update.py update --exclude-scripts

# 現在の記録（last_good_sha と直近の試行結果）を見る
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
2. **第 1 段（実機無傷の隔離プレフライト）**: 更新先 SHA（および `last_good_sha` 未記録の初回実行時は切り戻し候補の現在 HEAD）を一時 detached worktree で `isolated_smoke.py` に通す。不合格なら**実機 `$HOME` と source ブランチに一切触れず**終了コード 1 で止まる（注: プレフライトは `BW_SESSION` を遮断して走るため、Bitwarden テンプレート固有の展開は本番段でのみ評価される）。
3. **予定スクリプトの採取**: `chezmoi status --include scripts` から今回走る `run_` / `run_once_` / `run_onchange_` の一覧を控える（取得失敗時は `<unknown>` として安全側に警告する）。
4. **既存 `chezmoi.toml` の退避と恒久 source からの本番適用**: 本番 `chezmoi init` 実行前に既存の `chezmoi.toml` が存在すれば、`~/.local/state/dotfiles-safe-update/last_chezmoi.toml.bak` へ原子的にバックアップを退避する（さらに `home/.chezmoi.toml.tmpl` 側でも既存 `[data]` を自動温存する）。また、`.chezmoi.workingTree` や `.chezmoi.sourceDir` を使うテンプレート（`ccd`・`chezmoi.toml` hooks 等）に使い捨てパスを焼き込まないよう、**本体 `source` ディレクトリ自身**を更新先 SHA に向けて `chezmoi init --force` → `chezmoi apply --no-tty --force`（注意: `--force` のため実機 `$HOME` 側の未 `re-add` 手動編集は上書きされる）を実行し、直後に実機 `$HOME` へ `check-dest` スモークを走らせる。
5. **成功時**: `last_good_sha`（および退避した場合は `last_chezmoi_config_backup`）をアトミック更新して終了コード 0 で完了する。
6. **第 2 段（失敗時の自動ファイル切り戻し）**: 本番 `apply`（タイムアウト・中断を含む）または実機 `check-dest` が失敗した場合、退避済みの `last_chezmoi.toml.bak` が構文正当な TOML であれば `chezmoi.toml` を原子的に復元した上で、本体 `source` を直前の正常 SHA（`last_good_sha`、未記録なら事前検証済みの更新前 `HEAD`）へ戻し、本体 `source` から `--exclude scripts,externals` で管理ファイル群を自動復元して終了コード 1 を返す（退避済み `chezmoi.toml` を復元できた場合は旧世代の `init` 再実行を省略して手動 `[data]` の上書きを防ぐ。退避ファイルが破損していた場合や復元に失敗した場合は例外でロールバック全体を中断せず、旧世代の `init` へフォールバックする）。手動 `rollback` 実行時も適用前に `last_chezmoi.toml.bak` を退避し、有効な既存 `chezmoi.toml` がある場合は旧世代 `init` による手動 `[data]` 消失を避けるため `init` を省略する（適用・スモーク失敗時は退避バックアップから復元する）。

### 自動では戻らない境界（chezmoi scripts・新規追加ファイル）

既存の管理ファイル（`~/.vimrc`・`~/.config/**`・`~/.pi/agent/**` 等）は上記の自動ロールバックで直前世代へ戻るが、**以下の変化は旧世代の単純再展開だけでは戻らない**。

- `run_once_` / `run_onchange_` / `run_` スクリプトが行った OS パッケージ導入・削除（apt / brew / winget / scoop / mise）、レジストリ変更、サービス再起動、システム設定変更
- `~/.config/chezmoi/chezmoistate.boltdb` に記録された `scriptState` / `entryState`
- 新しい世代でだけ追加された新規ターゲットファイル（旧世代の `.chezmoiremove` には載っていないため宛先に残る）
- `.chezmoiexternal` が初回取得した外部リポジトリ（`.zinit`・`.vim/colors/iceberg.vim` 等）

本番適用時に `run_*` スクリプトが予定されていた状態で失敗・切り戻しが起きた場合、CLI は JSON 出力の `side_effect_warning` と `pending_scripts` に該当スクリプト一覧を必ず明示する。

## 複数端末の一括安全更新と idle セッション再読込（`scripts/fleet_update.py`）

T3 Code にリンク済みの全環境を二重管理せずに自動発見し、各端末で `scripts/chezmoi_safe_update.py update` を並列実行した上で、更新成功端末の idle エージェントセッションだけを安全に再読込する**人間実行向け CLI**。AI エージェントの `chezmoi` / `~/.pi/agent/**` 権限境界は一切変更しない。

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
