# Dotfiles

[![ci](https://github.com/applejxd/dotfiles/actions/workflows/ci.yml/badge.svg?branch=develop)](https://github.com/applejxd/dotfiles/actions/workflows/ci.yml?query=branch%3Adevelop)

chezmoi を使用した個人用 dotfiles 管理リポジトリ。Windows / Ubuntu / WSL / macOS に対応。

## 特徴

- **クロスプラットフォーム対応**: Windows / Ubuntu / WSL / macOS で動作（Raspberry Pi 64bit は自動分岐）
- **自動セットアップ**: OS 固有のパッケージ・mise 管理ツール・pi 設定を一括配備
- **セキュアな設定管理**: Bitwarden 連携・sops (age)・pi 権限ポリシーおよび Linux/WSL サンドボックス（`pib`）
- **検証・安全更新パイプライン**: 3 OS CI（`ci-gate`）と隔離スモーク＋自動ファイル切り戻し更新（`mise run safe-update`）

## クイックスタート

### インストール

```bash
# Ubuntu / WSL (公式インストーラ。sudo 不要)
sh -c "$(curl -fsLS get.chezmoi.io)" -- -b "$HOME/.local/bin"

# macOS
brew install chezmoi
```

> **snap 版は使わない。** 既に入っている場合は `sudo snap remove chezmoi` で外し、
> `hash -r` を実行する。上記は初回の bootstrap だけで、以降は mise が管理を
> 引き継ぐ（[chezmoi 本体](docs/spec/cli-management.md#chezmoi-本体)）。

```powershell
# Windows (PowerShell)
winget install --id Python.Python.3.12 --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
winget install --id Git.Git --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
winget install --id twpayne.chezmoi --exact --silent --disable-interactivity --accept-package-agreements --accept-source-agreements
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned   # Restricted のままだと chezmoi が .ps1 を実行できない
```

Windows では **Python 3.11 以上**が必要（`py -3` で最新の Python 3 を選ぶ。
[ADR-0003](docs/adr/0003-require-python-311-for-agent-configuration.md)）。

### 初期化と適用（2 フェーズ bootstrap）

Bitwarden CLI (`bw`) は事前インストール不要で、1 回目の `apply` 中に入る。
Bitwarden 由来のファイル（Git の user 情報、専用 GitHub App の鍵、sops の age 鍵）は
対象が個人用ユーザの機械のみで、初回のみ 2 回目の `apply` で展開される
（Windows native で入るのは Git の user 情報と専用 GitHub App の鍵。
[Bitwarden 連携](docs/spec/security.md#bitwarden連携)）。

```bash
# フェーズ 1: bw 不在のまま初期化・適用
chezmoi init applejxd     # Bitwarden 由来のファイルはスキップされる
chezmoi apply             # bw を含むツール一式がここで入る

# フェーズ 2: セッションを渡して Bitwarden 由来のファイルを反映
bw login
export BW_SESSION="$(bw unlock --raw)"   # PowerShell: $env:BW_SESSION = bw unlock --raw
chezmoi init applejxd     # bw がある状態で設定を作り直す (bitwarden.unlock="auto")
chezmoi apply
```

鍵の復旧条件と確認方法は [秘密情報の管理セットアップ](docs/spec/sops-age.md#8-新しい-pcwsl-環境で復旧する)。
`apply` で入るツール構成は [プロジェクト構造](docs/spec/structure.md) と
[CLI の導入と管理](docs/spec/cli-management.md) を参照。

### Raspberry Pi (64bit / ヘッドレス)

手順は Ubuntu / WSL と同じ。Raspberry Pi かどうかは `apply` のたびに自動判定される
（`chezmoi init` は不要）。32bit (armhf) は対象外。

```bash
chezmoi execute-template '{{ includeTemplate "is-raspi" . }}'   # true なら分岐が有効
```

詳細は [Raspberry Pi](docs/spec/platform-raspberry-pi.md#raspberry-pi)。

### 更新

```bash
# 安全更新（推奨・全 OS 共通）: 隔離プレフライト → init/apply → 実機スモーク（失敗時は直前世代へ管理ファイルを自動切り戻し）
mise run safe-update

# 直接更新（--init で chezmoi.toml の hooks 等も再生成）
chezmoi update --init
```

`mise run safe-update` の仕組みと自動では戻らない境界（`run_*` スクリプトの副作用など）は
[全体パイプライン仕様](docs/spec/automation-pipeline.md#端末の安全更新と自動切り戻しscriptschezmoi_safe_updatepy)。
zinit 管理のプラグイン（zeno.zsh など）も最新化する場合は `mise run dotfiles-update` を実行する。

## 基本的な使用方法

### 設定ファイルの編集

```bash
chezmoi edit ~/.bashrc   # chezmoi 経由での編集 (推奨)
chezmoi add ~/.bashrc    # 実ファイルを直接編集した場合の反映
chezmoi re-add           # 管理対象ファイルの変更をまとめて取り込む
chezmoi diff             # 変更の確認
chezmoi apply            # 適用
```

変更の検証・`ai/*` PR による `develop` 統合・`main` 昇格の全体フローは
[開発ガイド](docs/spec/development.md) および
[全体パイプライン仕様](docs/spec/automation-pipeline.md)（[仕様図 HTML](docs/spec/automation-pipeline.html)）を参照。

### 囲い付きの pi（Ubuntu / WSL）

```bash
pib         # 囲いの内側で pi を起動する（作業ディレクトリ以外の書き込み・秘密の読み取りを OS が止める）
pi          # 通常起動（囲いなし。確認は permission-system が行う）
```

- 起動のしかた・隠す場所と見せる場所・確かめ方（`pib --status`）と `/sandbox` での切替は
  [pi-sandbox-runner](docs/spec/sandbox/pi-sandbox-runner.md)。
- pi の設定の所有権・権限ポリシー（T3 Code MCP 含む）は
  [pi の設定の生成と所有権](docs/spec/agent-config-generation.md)、スラッシュコマンド早見は
  [pi の独自コマンド](docs/spec/pi-commands.md)。

## 安全上の注意

- **`chezmoi apply` / `mise run safe-update` は境界の外で、人間が実行する。**
  `chezmoi diff` を最初の審査に使わない（テンプレートが外部コマンドを実行する。
  [`chezmoi apply` は人間が行う](docs/spec/security.md#chezmoi-apply-は人間が行う)）。
- OS の境界が守るもの・守らないものは
  [何を守り、何を守らないか](docs/spec/security.md#何を守り何を守らないか)。

## ドキュメント

詳細な仕様、運用手順、ADR、調査記録は [ドキュメント一覧](docs/index.md) から、
目的別には [目的から探す](docs/index.md#目的から探す) から参照できます。
テストの入口は [test/README.md](test/README.md)。

## FAQ

### Q. `chezmoi apply` / `chezmoi update` が途中で止まった

A. [トラブルシューティング](docs/spec/troubleshooting.md) で症状から探す。

### Q. 依存関係のスクリプトを飛ばして設定ファイルだけ反映したい

A. `chezmoi apply --exclude=scripts` または `uv run --no-project python scripts/chezmoi_safe_update.py update --exclude-scripts` を使う
（[スクリプトの無効化](docs/spec/development.md#スクリプトの無効化)）。

### Q. sudo が使えない機械で apply / update したい

A. `CHEZMOI_NO_SUDO=1 chezmoi apply`（`update` も同じ）。Linux / WSL のみ。
root が要るスクリプトは飛ばし、sudo が使えるようになった次の apply で走る
（[sudo 無しモード](docs/spec/development.md#sudo-無しモード)）。

### Q. 「zinit が無いためプラグインを読み込みません」と出る

A. `chezmoi apply --refresh-externals` を実行する
（[external が取得されない](docs/spec/troubleshooting-bootstrap.md#apply-しても-zinit-などの-external-が取得されない)）。

### Q. PC ごとに違う設定（データセットの置き場・プロキシ・囲いの許可など）を分けて置きたい

A. 共有の設定は chezmoi で管理し、PC ごとの上書き・追加は管理外のローカルファイルに置く
（`~/.config/shell/userenv.sh`、`~/.config/git/config.local`、`~/.config/mise/conf.d/*.toml`、
`~/.config/pi-sandbox/runner.local.toml`、`~/.config/chezmoi/chezmoi.toml` の `[data]` など）。
一覧と反映タイミングは [マシン固有の設定の置き場](docs/spec/shell.md#マシン固有の設定の置き場)。

### Q. pi の確認（ask）や権限ポリシーを調整したい・データセットの読み取りを許可したい

A. 機械ごとの確認切替（YOLO など）は `/permission-system`（`apply` で戻らない）。
共有ポリシー・プロファイル切替（Bedrock / Copilot）・作業ツリー外の読み取り許可は
[pi の設定の生成と所有権](docs/spec/agent-config-generation.md) および
[AgentCore Web Search](docs/spec/mcp-servers.md#agentcore-web-search) を参照。

### Q. 外出先から WSL に SSH したい・Windows / WSL の T3 Code を使いたい

A. いずれも Windows 側の Tailscale Serve 経由で公開する。
手順と切り分けは [リモートから WSL へ SSH する](docs/spec/platform-wsl.md#リモートから-wsl-へ-ssh-する) と
[T3 Code のリモートアクセス](docs/spec/t3code-remote-access.md)。

## ライセンス

MIT License
