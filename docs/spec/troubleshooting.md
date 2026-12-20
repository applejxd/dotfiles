# トラブルシューティング

症状から対応する項目を探す索引。本体は 2 つに分けている。

- [導入と適用](troubleshooting-bootstrap.md): `chezmoi apply` / `chezmoi update`、
  スクリプトの再実行、Python、Bitwarden、mise、APT、pi の導入
- pi の実行時の問題は、[pi の設定の生成と所有権](agent-config-generation.md)・[pi-sandbox-runner](sandbox/pi-sandbox-runner.md)・各 package の Issue から探す

## まず見るもの

```bash
chezmoi apply --verbose            # 実行するスクリプトの中身も表示する
chezmoi status --include=scripts   # 次の apply で走るスクリプト（R）
```

`chezmoi diff` / `chezmoi status` は、囲い（`pib`）の外で実行する。

## 症状から探す

| 症状 | 対象 | 対応先 |
| --- | --- | --- |
| 前提を揃えて `chezmoi apply` してもスクリプトが走らない | 全 OS | [スクリプトを走らせ直す](troubleshooting-bootstrap.md#スクリプトを走らせ直す) |
| 「一部の開発ツールを導入できませんでした」 | Linux / WSL | [ツール 1 個の失敗で apply を止めない](platform-raspberry-pi.md#ツール-1-個の失敗で-apply-を止めない) |
| 「zinit が無いためプラグインを読み込みません」、apply しても `~/.zinit` が空 | Linux / WSL / macOS | [apply しても zinit などの external が取得されない](troubleshooting-bootstrap.md#apply-しても-zinit-などの-external-が取得されない) |
| zsh の起動時に `wait ice received invalid suffix letter` | Linux / WSL / macOS | `chezmoi update` で dotfiles を最新にする（[zinit の遅延読み込みの順序](shell.md#zinit-の遅延読み込みの順序)） |
| `chezmoi: warning: config file template has changed, run chezmoi init` | 全 OS | [config file template has changed と警告される](troubleshooting-bootstrap.md#config-file-template-has-changed-と警告される) |
| sudo のパスワード入力で止まる | macOS | [sudo のパスワードで止まる](troubleshooting-bootstrap.md#sudo-のパスワードで止まる) |
| `No module named 'tomllib'`、`chezmoi-python3: no such file or directory` | Linux / WSL / macOS | [Unix で tomllib が無いと言われて apply が止まる](troubleshooting-bootstrap.md#unix-で-tomllib-が無いと言われて-apply-が止まる) |
| `tomllib` や Python のエラー | Windows | [Windows で tomllib や Python のエラーが出る](troubleshooting-bootstrap.md#windows-で-tomllib-や-python-のエラーが出る) |
| `You are not logged in.`、`error calling bitwarden`、`bw: command not found` | 全 OS | [chezmoi update が Bitwarden で止まる](troubleshooting-bootstrap.md#chezmoi-update-が-bitwarden-で止まる) |
| WSL にリモートから SSH できない（タイムアウト、`Connection refused`、`Permission denied`） | Windows + WSL（mirrored） | [リモートから WSL へ SSH する](platform-wsl.md#リモートから-wsl-へ-ssh-する)（[接続できないときの切り分け](platform-wsl.md#接続できないときの切り分け)） |
| T3 Code（Windows・WSL）が tailnet から届かない、`8443` の警告が出る。WSL backend が `Connecting to WSL` のまま、スマホに `The environment credential is invalid.` が出る | Windows + WSL（mirrored） | [症状と対応](t3code-remote-access.md#症状と対応)（[会社 PC](t3code-remote-access.md#会社-pctailscale-なし)） |
| T3 Code の `html_preview` やブラウザプレビュー（`chrome-headless-shell`）が AppArmor の userns 制限で失敗する | Ubuntu 23.10+ の非 WSL Linux | `sudo t3 browser setup --base-dir ~/.t3`（`sudo` で見つからない場合は `sudo "$(command -v t3)" browser setup --base-dir ~/.t3`）。詳細と確認方法: [AppArmor 設定](t3code-remote-access.md#linux非-wslubuntu-2310の-apparmor-設定) |
| `mise run fleet-update` で `skipped_unresolved`・`Permission denied`・`Host key verification failed`・`script not found: .../chezmoi_safe_update.py` が出る | 全 OS（T3 リンク環境 / SSH リモート） | [運用 FAQ・トラブルシューティング（`fleet-update`）](automation-pipeline.md#運用-faqトラブルシューティングfleet-update)（Tailscale Serve URL 登録・`~/.ssh/config` の FQDN 併記・初回 `known_hosts` 登録・旧世代端末の初回 `git pull`） |
| age 鍵が無い、sops で復号できない | 全 OS | [秘密情報の管理セットアップ: 鍵が見つからない](sops-age.md#鍵が展開されない) |
| `bw` などの npm 由来のツールが `Cannot find module` / `node: not found` | Linux / WSL / macOS | [mise の npm ツールが突然動かなくなる](troubleshooting-bootstrap.md#mise-の-npm-ツールが突然動かなくなる) |
| VS Code の拡張が入っていない | 全環境（Settings Sync で同期） | [VS Code の拡張が入っていない](troubleshooting-bootstrap.md#vs-code-の拡張が入っていない) |
| `apt update` が GitHub CLI の `NO_PUBKEY` を警告する | Ubuntu | [apt update が GitHub CLI の NO_PUBKEY を警告する](troubleshooting-bootstrap.md#apt-update-が-github-cli-の-no_pubkey-を警告する) |
| `apt update` が VS Code のソース二重登録を警告する | ネイティブ Linux | [apt update が VS Code のソース二重登録を警告する](troubleshooting-bootstrap.md#apt-update-が-vs-code-のソース二重登録を警告する) |
| `No version is set for shim`、`configuration invalid` | Linux / WSL / macOS の旧 AI CLI | [AI CLI が mise に global default version を指定しろと言う](troubleshooting-bootstrap.md#ai-cli-が-mise-に-global-default-version-を指定しろと言う) |
| `UnicodeEncodeError: 'cp932' codec can't encode character` で `modify_` スクリプトが落ちる、pi の設定が文字化けする | Windows（日本語） | [modify スクリプトの文字コード](agent-config-generation.md#modify-スクリプトの文字コード) |
| `UnicodeDecodeError: 'utf-8' codec can't decode byte` と `chezmoi: .pi/agent/….json: exit status 1` で `chezmoi apply` / `update` が止まる | Windows（日本語） | [旧版が書いた cp932 のファイルの移行](agent-config-generation.md#旧版が書いた-cp932-のファイルの移行) |
| ssh で `vim`・`ghq`・`7z` などが `Shim: Could not create process` で起動しない。`uv` が `Failed to inspect Python interpreter` と言う | Windows（scoop・uv） | [ssh では RedirectionGuard が junction を止める](shell.md#powershellプロファイル)（[調査記録](../research/shell/redirectionguard-ssh-2026-11.md)。scoop・uv は profile が対処済み（uv は ssh のとき `UV_PYTHON_PREFERENCE=only-system`。管理 Python で作った既存の `.venv` は作り直す）） |
| `pi --version` が `SyntaxError` などで落ちる、pi の導入（npm）が失敗する | Windows の pi | [Windows で pi が起動しない（古い node が先に見つかる）](troubleshooting-bootstrap.md#windows-で-pi-が起動しない古い-node-が先に見つかる) |
| RDP（iPhone 等）から切断してローカルへ戻った後、キーボードが US 配列（101/102）と誤認される（`@` が `[` になる、`GetKeyboardType(0)` が `4`・`0x04090409` が混入する等） | Windows（RDP・JIS 配列） | 現行セッションはサインアウト → 再サインイン（または再起動）で復旧。恒久対策は `309_admin` の [RDP 設定](windows-admin.md#個別の判断)（`Layout File = KBD106.DLL`・`IgnoreRemoteKeyboardLayout = 1`）と [入力言語の切替ホットキー](windows-settings.md#入力言語の切替ホットキー)（`Hotkey` / `Language Hotkey = 3`） |

[仕様・運用一覧へ戻る](index.md)
