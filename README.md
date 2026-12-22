# Dotfiles

[![ci](https://github.com/applejxd/dotfiles/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/applejxd/dotfiles/actions/workflows/ci.yml?query=branch%3Adevelop)

Windows / Ubuntu / WSL / macOS の開発環境と pi 設定を chezmoi で管理する個人用 dotfiles リポジトリです。

## 導入前に確認すること

- **個人機と非個人機（会社機等）の自動判定**: ユーザー名が `applejxd`（Windows は `DOMAIN\applejxd` を含む）なら個人機、それ以外は非個人機（`is-work = true`）として扱います。別ユーザー名の個人機で使う場合は、初回 `chezmoi init` の**前**に `~/.config/chezmoi/chezmoi.toml`（Windows は `%USERPROFILE%\.config\chezmoi\chezmoi.toml`）へ `[data]` と `work = false` を作成しておきます（`init` は既存の `[data]` をそのまま引き継ぎます）。
- **追跡ブランチ**: `chezmoi init applejxd` は安定版ブランチ `main` を追跡します（開発統合済みの `develop` を使う場合だけ `--branch develop` を付けます）。
- **プロキシ環境**: 初回導入のシェルで先に `http_proxy` / `https_proxy` / `no_proxy`（PowerShell は `$env:HTTP_PROXY` 等。`winget` は OS のシステムプロキシを使用）を設定してから進みます。`chezmoi.toml` には認証情報の平文保存を防ぐため `http_proxy` / `https_proxy` / `all_proxy` を残さず `no_proxy` のみ保存します。Unix の永続化は導入後に `~/.config/shell/userenv.sh.example` から `~/.config/shell/userenv.sh` を作って書きます（シェルを開き直す前に設定するか再 `export` してください。`sudo apt-get` は `sudo` が環境変数を落とすため必要に応じて apt 側にもプロキシを設定します。[マシン固有の設定の置き場](docs/spec/shell.md#マシン固有の設定の置き場)）。

## クイックスタート

### chezmoi を入れる

#### Ubuntu / WSL / Raspberry Pi 64bit / macOS

前提として `curl` と `git` が必要です（Debian 系で未導入なら `sudo apt-get update && sudo apt-get install -y curl git`、sudo 不可なら管理者へ依頼。macOS は `xcode-select --install` を実行し、ダイアログの完了を待ってから次へ進みます）。

```bash
# 公式インストーラ（sudo 不要）。同じシェルのまま次へ進めるよう PATH を通す
sh -c "$(curl -fsLS get.chezmoi.io)" -- -b "$HOME/.local/bin"
export PATH="$HOME/.local/bin:$PATH"
```

- Debian 系（Ubuntu / WSL / Raspberry Pi OS）では snap 版 chezmoi を使いません。導入済みなら `sudo snap remove chezmoi && hash -r` で外します（以降は mise が管理を引き継ぎます。[chezmoi 本体](docs/spec/cli-management.md#chezmoi-本体)）。
- macOS は Homebrew 未導入のまま進めて構いません（後続の `chezmoi apply` が自動導入します）。
- Raspberry Pi 64bit（ヘッドレス）は `apply` ごとに自動判定します（32bit armhf は対象外。[Raspberry Pi](docs/spec/platform-raspberry-pi.md#raspberry-pi)）。

#### Windows（PowerShell）

Python 3.11 以上と管理者権限（UAC）が必要です（[ADR-0003](docs/adr/0003-require-python-311-for-agent-configuration.md)）。`Restricted` のままだと chezmoi が `.ps1` スクリプトを実行できないため、先に実行ポリシーを設定します。

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
winget install --id Python.Python.3.12 --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
winget install --id Git.Git --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
winget install --id twpayne.chezmoi --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
```

- **ここで PowerShell を開き直してください**（`winget` が追加した `py`・`git`・`chezmoi` の PATH を反映させるため）。

### 初期化と適用（2 フェーズ bootstrap）

#### フェーズ 1: 初期化とツール一式の導入（全環境）

```bash
chezmoi init applejxd
chezmoi apply
```

- **非個人機（`is-work = true`）の対話設定**: 初回 `chezmoi init` 時に、マシン固有の 2 項目だけを対話で尋ねます（個人機では質問なし）。設定は `chezmoi.toml` の `[data]` に保存され、以後の更新でも維持されます。
  - Linux / WSL（`sudo` あり）: **`no_sudo`** — `sudo` を使う初期構築をスキップするか（既定 `true`。共有サーバやシステム変更禁止機はそのまま Enter、専用機は `n`）。なお `121_ubuntu` は意図しない一括更新を防ぐため `apt-get upgrade` を実行せず、`no_sudo = true` の機では `zsh` も自動導入しません。
  - 全 OS: **`work_pi_profile`** — Pi のプロバイダ構成（`copilot` / `bedrock`、既定 `copilot`）。
- **権限昇格**: Linux（`no_sudo = false` 時）と macOS は初回 `apply` 中に `sudo` パスワードを求められます。Windows は `309_admin` で UAC が 1 回だけ表示されます。
- **完了後にシェル（ターミナル）を開き直し**、次が通ればフェーズ 1 完了です（`mise`・`bw`・`zsh` 等の PATH とログインシェル変更を反映させるため）。

```bash
chezmoi --version
mise --version
pi --version
```

- **非個人機（会社機等）はここで導入完了です**（下のフェーズ 2 は実行しません）。
- Raspberry Pi の自動判定確認: `chezmoi execute-template '{{ includeTemplate "is-raspi" . }}'`

#### フェーズ 2: Bitwarden 由来の秘密ファイルを初回展開（個人機のみ）

フェーズ 1 の `chezmoi apply` で Bitwarden CLI（`bw`）が入るため、開き直したシェルでセッションを渡して秘密を初回展開します。展開済みファイルは 2 回目以降に再評価しません（[Bitwarden 連携](docs/spec/security.md#bitwarden連携)）。

| 展開する秘密 | 対象 OS | 展開先 |
| --- | --- | --- |
| Git の `user.name` / `email` | 全 OS | `~/.config/git/user` |
| 専用 GitHub App の鍵・設定 | 全 OS | `~/.config/dotfiles-ai/{app.json,app.pem}` |
| 自宅 Gitea 用 `tachy` 認証 | 全 OS | `~/.config/ai-pr/{profiles.json,gitea-bot.token}` |
| sops の age 秘密鍵 | Ubuntu / WSL / macOS | `~/.config/sops/age/keys.txt` |

```bash
# Ubuntu / WSL / macOS
bw login
export BW_SESSION="$(bw unlock --raw)"
chezmoi init applejxd
chezmoi apply
```

```powershell
# Windows (PowerShell)
bw login
$env:BW_SESSION = bw unlock --raw
chezmoi init applejxd
chezmoi apply
```

- age 鍵の復旧確認: [秘密情報の管理セットアップ](docs/spec/sops-age.md#8-新しい-pcwsl-環境で復旧する)

## 日常の操作

### 更新

リポジトリの `mise.toml` は `~/.local/share/chezmoi` にあるため、どのディレクトリからでも動く `-C` 指定で実行します（未 trust の初回だけ Unix は `mise trust ~/.local/share/chezmoi`、Windows PowerShell は `mise trust "$HOME\.local\share\chezmoi"` が必要です）。

```bash
# Ubuntu / WSL / macOS（推奨: 隔離プレフライト → init/apply → 実機スモーク。失敗時は直前世代へ管理ファイルを自動切り戻し）
mise -C ~/.local/share/chezmoi run safe-update

# 直接更新（--init で chezmoi.toml の hooks 等も再生成）
chezmoi update --init
```

```powershell
# Windows (PowerShell)
mise -C "$HOME\.local\share\chezmoi" run safe-update
```

| 目的 | コマンド（PowerShell では `~` を `"$HOME"` へ置き換え） | 対象 OS |
| --- | --- | --- |
| マシン固有設定（`no_sudo` / `work_pi_profile`）の対話再設定 | `chezmoi init --prompt`（反映込み `chezmoi init --prompt --apply`） | 全 OS（非個人機） |
| 管理ファイルだけ安全更新（scripts 除外） | `uv run --no-project python ~/.local/share/chezmoi/scripts/chezmoi_safe_update.py update --exclude-scripts` | 全 OS |
| 直前正常世代へ管理ファイルを戻す | `uv run --no-project python ~/.local/share/chezmoi/scripts/chezmoi_safe_update.py rollback` | 全 OS |
| T3 Code リンク済み全ホストを並列安全更新 | `mise -C ~/.local/share/chezmoi run fleet-update` | 全 OS |
| zinit 管理の zsh プラグイン・zeno キャッシュ更新 | `mise -C ~/.local/share/chezmoi run dotfiles-update` | Linux / WSL / macOS（zsh 導入済み） |
| web-search の API キーを Bitwarden から再同期 | `mise -C ~/.local/share/chezmoi run websearch:keys` | 全 OS（個人機） |

- `chezmoi init --prompt` では現在値が既定になるため、変えない項目は Enter でそのまま維持できます。
- Windows PowerShell はコマンド引数中の `~` を展開しないため、表中の `~/.local/share/chezmoi/...` は `"$HOME\.local\share\chezmoi\..."` と書いてください。また Python 実行には Microsoft Store スタブを避けるため `py -3` または `uv run --no-project python` を使います。
- `safe-update` が自動で戻せない範囲（`run_*` スクリプトの副作用など）は [端末の安全更新と自動切り戻し](docs/spec/automation-pipeline.md#端末の安全更新と自動切り戻しscriptschezmoi_safe_updatepy) を参照してください。

### 設定ファイルの編集

```bash
chezmoi edit ~/.bashrc   # source 側を編集（推奨）
chezmoi add ~/.bashrc    # 実ファイルの変更を取り込む
chezmoi re-add           # 管理対象ファイルの差分をまとめて取り込む
chezmoi diff             # 変更の確認（境界の外で実行）
chezmoi apply            # 適用
```

リポジトリ自身の検証（`mise run verify` / `mise run verify:all`）・`tachy` による `ai/*` PR の自動統合（通常変更 0 承認・保護パスは `.github/CODEOWNERS` で通常 PR Approve）・`main` 昇格（`mise run promote`）の手順は [開発ガイド](docs/spec/development.md) と [全体パイプライン仕様](docs/spec/automation-pipeline.md) を参照してください。

### pi の起動（Ubuntu / WSL）

```bash
pib         # 囲い（bwrap）の内側で pi を起動
pi          # 通常起動（確認は permission-system が行う）
```

- 囲いの仕組み・`pib --status`・`/sandbox` での切替: [pi-sandbox-runner](docs/spec/sandbox/pi-sandbox-runner.md)
- 権限ポリシー・T3 Code MCP 権限・設定の所有権: [pi の設定の生成と所有権](docs/spec/agent-config-generation.md)
- スラッシュコマンド早見: [pi の独自コマンド](docs/spec/pi-commands.md)

## 安全上の注意

- **`chezmoi apply` / `mise run safe-update` は境界の外で、人間が実行します。**
  `chezmoi diff` もテンプレートが外部コマンドを実行するため、最初の審査には使いません（[`chezmoi apply` は人間が行う](docs/spec/security.md#chezmoi-apply-は人間が行う)）。
- 境界が守る範囲・守らない範囲は [何を守り、何を守らないか](docs/spec/security.md#何を守り何を守らないか) を参照してください。

## 困ったとき（早見表）

| やりたいこと・症状 | 対処・参照先 |
| --- | --- |
| `chezmoi apply` / `update` が途中で止まった | [トラブルシューティング](docs/spec/troubleshooting.md)（症状から逆引き） |
| `sudo` を使うスクリプトを止めたい・切り替えたい | `chezmoi init --prompt`（未設定機の一時実行は `CHEZMOI_NO_SUDO=1 chezmoi apply`。[sudo 無しモード](docs/spec/development.md#sudo-無しモード)） |
| scripts を飛ばして設定ファイルだけ反映したい | `chezmoi apply --exclude=scripts`（[スクリプトの無効化](docs/spec/development.md#スクリプトの無効化)） |
| 「zinit が無い」と出る | `chezmoi apply --refresh-externals`（[external が取得されない](docs/spec/troubleshooting-bootstrap.md#apply-しても-zinit-などの-external-が取得されない)） |
| PC ごとの設定（プロキシ・データセット等）を分けたい | [マシン固有の設定の置き場](docs/spec/shell.md#マシン固有の設定の置き場) |
| pi の確認（YOLO・権限・データセット読取・Bedrock/Copilot 切替） | `/permission-system`・[pi の設定の生成と所有権](docs/spec/agent-config-generation.md) |
| 外出先から WSL に SSH / Windows・WSL の T3 Code を使いたい・T3 Code の設定を探したい | [リモートから WSL へ SSH する](docs/spec/platform-wsl.md#リモートから-wsl-へ-ssh-する)・[T3 Code の設定の入口](docs/spec/t3code-remote-access.md#t3-code-の設定の入口)（スマホから繋ぐ・設定・権限・繋がらないとき） |

## 構成の要点とドキュメント

| 観点 | 仕組み | 詳細 |
| --- | --- | --- |
| 対応 OS | Windows / Ubuntu / WSL / macOS（Raspberry Pi 64bit は自動分岐） | [プロジェクト構造](docs/spec/structure.md) |
| ツール管理 | OS パッケージ + mise（`gh`・`gt`・`uv`・`node` など）+ pi | [CLI の導入と管理](docs/spec/cli-management.md) |
| 秘密情報 | Bitwarden CLI（初回展開）+ sops (age) | [セキュリティ](docs/spec/security.md) |
| AI 実行境界 | pi 権限ポリシー（T3 Code MCP 含む）+ Linux/WSL サンドボックス（`pib`） | [pi の設定](docs/spec/agent-config-generation.md)・[pi-sandbox-runner](docs/spec/sandbox/pi-sandbox-runner.md) |
| 検証・更新 | 3 OS CI（`ci-gate`）・`CODEOWNERS` 0 承認ゲート・`tachy` CLI・安全更新（`mise run safe-update`） | [全体パイプライン仕様](docs/spec/automation-pipeline.md)（[仕様図 HTML](docs/spec/automation-pipeline.html)） |

- 全体索引: [ドキュメント一覧](docs/index.md)（[目的から探す](docs/index.md#目的から探す)）
- 仕様・運用一覧: [docs/spec/index.md](docs/spec/index.md)
- テストの入口: [test/README.md](test/README.md)
- ライセンス: [MIT License](LICENSE.txt)
