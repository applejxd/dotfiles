# Dotfiles

[![ci](https://github.com/applejxd/dotfiles/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/applejxd/dotfiles/actions/workflows/ci.yml?query=branch%3Adevelop)

Windows / Ubuntu / WSL / macOS の開発環境と pi 設定を chezmoi で管理する個人用 dotfiles リポジトリ。

## 構成の要点

| 観点 | 仕組み | 詳細 |
| --- | --- | --- |
| 対応 OS | Windows / Ubuntu / WSL / macOS（Raspberry Pi 64bit は自動分岐） | [プロジェクト構造](docs/spec/structure.md) |
| ツール管理 | OS パッケージ + mise（`gh`・`uv`・`node` など）+ pi | [CLI の導入と管理](docs/spec/cli-management.md) |
| 秘密情報 | Bitwarden CLI（初回展開）+ sops (age) | [セキュリティ](docs/spec/security.md) |
| AI 実行境界 | pi 権限ポリシー（T3 Code MCP 含む）+ Linux/WSL サンドボックス（`pib`） | [pi の設定](docs/spec/agent-config-generation.md)・[pi-sandbox-runner](docs/spec/sandbox/pi-sandbox-runner.md) |
| 検証・更新 | 3 OS CI（`ci-gate`）・`CODEOWNERS` 0 承認ゲート・`tachy` CLI・安全更新（`mise run safe-update`） | [全体パイプライン仕様](docs/spec/automation-pipeline.md)（[仕様図 HTML](docs/spec/automation-pipeline.html)） |

## クイックスタート

### chezmoi を入れる

```bash
# Ubuntu / WSL (公式インストーラ。sudo 不要)
sh -c "$(curl -fsLS get.chezmoi.io)" -- -b "$HOME/.local/bin"

# macOS
brew install chezmoi
```

> snap 版は使わない。導入済みなら `sudo snap remove chezmoi && hash -r` で外す。以降は mise が管理を引き継ぐ（[chezmoi 本体](docs/spec/cli-management.md#chezmoi-本体)）。

```powershell
# Windows (PowerShell。Python 3.11 以上が必要。ADR-0003)
winget install --id Python.Python.3.12 --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
winget install --id Git.Git --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
winget install --id twpayne.chezmoi --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned   # Restricted のままだと chezmoi が .ps1 を実行できない
```

Windows の Python 3.11 要件の根拠は [ADR-0003](docs/adr/0003-require-python-311-for-agent-configuration.md)。

### 初期化と適用（2 フェーズ bootstrap）

Bitwarden CLI（`bw`）は 1 回目の `chezmoi apply` で入るため、秘密の展開は 2 回目で行う。
対象は個人用ユーザの機械のみで、展開済みファイルは 2 回目以降に再評価しない（[Bitwarden 連携](docs/spec/security.md#bitwarden連携)）。

| 展開する秘密 | 対象 OS | 展開先 |
| --- | --- | --- |
| Git の `user.name` / `email` | 全 OS | `~/.config/git/user` |
| 専用 GitHub App の鍵・設定 | 全 OS | `~/.config/dotfiles-ai/{app.json,app.pem}` |
| sops の age 秘密鍵 | Ubuntu / WSL / macOS | `~/.config/sops/age/keys.txt` |

```bash
# フェーズ 1: bw 不在のまま初期化・適用（ここでツール一式が入る）
# 非個人機 (is-work) では対話でマシン固有設定（Linux の no_sudo・Pi の work_pi_profile）を尋ねる
chezmoi init applejxd
chezmoi apply

# フェーズ 2: セッションを渡して Bitwarden 由来のファイルを初回展開（個人機のみ）
bw login
export BW_SESSION="$(bw unlock --raw)"   # PowerShell: $env:BW_SESSION = bw unlock --raw
chezmoi init applejxd
chezmoi apply
```

- **マシン固有設定の対話設定・再変更（`chezmoi init --prompt`）**:
  - 共有サーバや `sudo` 制限機を含む非個人機（`is-work`）では、初回 `chezmoi init` 時に Linux の **`no_sudo`**（既定 `true` = `sudo` を使う初期構築をスキップ）と Pi の **`work_pi_profile`**（`copilot` / `bedrock`、既定 `copilot`）を対話で選択できる（個人機では質問なし）。
  - 設定した値は `chezmoi.toml` の `[data]` に保存され、以後の `mise run safe-update` や `chezmoi init` でも保持される。後から変えたいときは **`chezmoi init --prompt`**（そのまま反映するなら **`chezmoi init --prompt --apply`**）を実行する（現在値が既定になるため、変えない項目は Enter で維持できる）。
- Raspberry Pi (64bit / ヘッドレス) も同じ手順で `apply` のたびに自動判定する（`chezmoi init` は不要、32bit armhf は対象外）。確認は `chezmoi execute-template '{{ includeTemplate "is-raspi" . }}'`（[Raspberry Pi](docs/spec/platform-raspberry-pi.md#raspberry-pi)）。
- age 鍵の復旧確認は [秘密情報の管理セットアップ](docs/spec/sops-age.md#8-新しい-pcwsl-環境で復旧する)。

## 日常の操作

### 更新

```bash
# 全 OS 共通（推奨）: 隔離プレフライト → init/apply → 実機スモーク（失敗時は直前世代へ管理ファイルを自動切り戻し）
mise run safe-update

# 直接更新（--init で chezmoi.toml の hooks 等も再生成）
chezmoi update --init
```

| 目的 | コマンド | 対象 OS |
| --- | --- | --- |
| 管理ファイルだけ安全更新（scripts 除外） | `uv run --no-project python scripts/chezmoi_safe_update.py update --exclude-scripts` | 全 OS |
| マシン固有設定（`no_sudo` / `work_pi_profile`）の対話再設定 | `chezmoi init --prompt`（反映込み `chezmoi init --prompt --apply`） | 全 OS（非個人機） |
| 直前正常世代へ管理ファイルを戻す | `uv run --no-project python scripts/chezmoi_safe_update.py rollback` | 全 OS |
| `ai/*` PR の起票・確認・提出・片付け / 診断 | `tachy start` / `tachy list` / `tachy status` / `tachy finish` / `tachy cleanup --verify` / `tachy doctor` | 全 OS |
| `develop` → `main` 昇格ワークフロー起動（人間専用） | `tachy promote`（確認のみ `tachy promote --dry-run`） | 全 OS |
| zinit 管理の zsh プラグイン・zeno キャッシュ更新 | `mise run dotfiles-update` | Linux / WSL / macOS のみ |
| 変更に応じた検証 / 全件検証 | `mise run verify` / `mise run verify:all` | 全 OS |

`safe-update` が自動で戻せない範囲（`run_*` スクリプトの副作用など）は
[端末の安全更新と自動切り戻し](docs/spec/automation-pipeline.md#端末の安全更新と自動切り戻しscriptschezmoi_safe_updatepy) を参照。

### 設定ファイルの編集

```bash
chezmoi edit ~/.bashrc   # source 側を編集（推奨）
chezmoi add ~/.bashrc    # 実ファイルの変更を取り込む
chezmoi re-add           # 管理対象ファイルの差分をまとめて取り込む
chezmoi diff             # 変更の確認（囲いの外で実行）
chezmoi apply            # 適用
```

検証・`tachy` による `ai/*` PR の自動統合（通常変更 0 承認・保護パスは `.github/CODEOWNERS` で通常 PR Approve）・`main` 昇格の手順は [開発ガイド](docs/spec/development.md) と
[全体パイプライン仕様](docs/spec/automation-pipeline.md)。
他リポジトリ（GitHub / Gitea）への横展開は `ai-pr-pipeline` スキルと `tachy init` を使う。

### pi の起動（Ubuntu / WSL）

```bash
pib         # 囲い（bwrap）の内側で pi を起動
pi          # 通常起動（確認は permission-system が行う）
```

- 囲いの仕組み・`pib --status`・`/sandbox` での切替は [pi-sandbox-runner](docs/spec/sandbox/pi-sandbox-runner.md)。
- 権限ポリシー・T3 Code MCP 権限・設定の所有権は [pi の設定の生成と所有権](docs/spec/agent-config-generation.md)。
- スラッシュコマンド早見は [pi の独自コマンド](docs/spec/pi-commands.md)。

## 安全上の注意

- **`chezmoi apply` / `mise run safe-update` は境界の外で、人間が実行する。**
  `chezmoi diff` もテンプレートが外部コマンドを実行するため、最初の審査に使わない（[`chezmoi apply` は人間が行う](docs/spec/security.md#chezmoi-apply-は人間が行う)）。
- 境界が守る範囲・守らない範囲は [何を守り、何を守らないか](docs/spec/security.md#何を守り何を守らないか)。

## 困ったとき（早見表）

| やりたいこと・症状 | 対処・参照先 |
| --- | --- |
| `chezmoi apply` / `update` が途中で止まった | [トラブルシューティング](docs/spec/troubleshooting.md)（症状から逆引き） |
| scripts を飛ばして設定ファイルだけ反映したい | `chezmoi apply --exclude=scripts`（[スクリプトの無効化](docs/spec/development.md#スクリプトの無効化)） |
| sudo が使えない Linux / WSL で適用したい | `CHEZMOI_NO_SUDO=1 chezmoi apply`（[sudo 無しモード](docs/spec/development.md#sudo-無しモード)） |
| 「zinit が無い」と出る | `chezmoi apply --refresh-externals`（[external が取得されない](docs/spec/troubleshooting-bootstrap.md#apply-しても-zinit-などの-external-が取得されない)） |
| PC ごとの設定（プロキシ・データセット等）を分けたい | [マシン固有の設定の置き場](docs/spec/shell.md#マシン固有の設定の置き場) |
| pi の確認（YOLO・権限・データセット読取・Bedrock/Copilot 切替） | `/permission-system`・[pi の設定の生成と所有権](docs/spec/agent-config-generation.md) |
| 外出先から WSL に SSH / Windows・WSL の T3 Code を使いたい | [リモートから WSL へ SSH する](docs/spec/platform-wsl.md#リモートから-wsl-へ-ssh-する)・[T3 Code のリモートアクセス](docs/spec/t3code-remote-access.md) |

## ドキュメント

- 全体索引: [ドキュメント一覧](docs/index.md)（[目的から探す](docs/index.md#目的から探す)）
- 仕様・運用一覧: [docs/spec/index.md](docs/spec/index.md)
- テストの入口: [test/README.md](test/README.md)
- ライセンス: [MIT License](LICENSE.txt)
