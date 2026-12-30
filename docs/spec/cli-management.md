# CLI の導入と管理

mise で入れる CLI、Pi の導入と更新、家の機だけの AI CLI と実行先、GEMINI.md（指示と T3 Code での委譲）、Herdr の管理。pi の設定は [pi の設定の生成と所有権](agent-config-generation.md)。

## mise による CLI 管理

本体の宣言は `home/dot_config/mise/config.toml.tmpl` に集約します。
GitHub CLI は全 OS 共通で `gh = "latest"` を宣言し、aqua の `cli/cli` から導入します。
Windows 用設定には Unix 専用ツールや設定を含めません。
Unix の uv も同じ mise 設定で導入します。uv の重複導入を持っていた `000_unix/010_tools` は廃止しました。
pi は、Linux / WSL / macOS では公式のインストーラーで導入し、Windows では `314_agent_cli` が公式 GitHub Releases の単体バイナリ zip を `mise` 非経由で導入します
（[pi の導入](#pi-の導入)・[Windows の pi](#windows-の-pi)）。

`gh` の更新はホームディレクトリで `mise upgrade gh` を実行します。
Ubuntu の `121_ubuntu` では GitHub CLI 用の APT リポジトリ・鍵の登録と
`apt install gh` を行いません。Git 本体の APT 導入は維持します。
既存の APT 版や登録済みリポジトリ・鍵、認証設定は自動削除しません。
移行後は `mise which gh` と `command -v gh` / `Get-Command gh` を比較し、
mise の実体または shim が選ばれることを確認してください。

AWS CLI（`aws-cli`、aqua の `aws/aws-cli`）は Unix で `applejxd` 以外のユーザーにだけ宣言します。

`ruff` と `oxlint` は Unix で宣言します（pre-commit の lint と、編集後の整形に使う）。

ツールごとの導入コマンドは持たず、設定配備後にホームディレクトリを基準として
**引数なしの `mise install`** を実行します。

| 環境 | mise の一括導入 | 後続の設定 |
| --- | --- | --- |
| Linux / WSL | OS 依存パッケージの後、`100_linux/125_mise`（`https://mise.run`） | `100_linux/126_agent_cli`（pi） |
| macOS | Homebrew の後、`200_mac/225_mise`（`https://mise.run`） | `200_mac/226_agent_cli`（pi） |
| Windows | 設定配備後に `310_packages/313_mise`（`https://mise.run/powershell` で `~/.local/bin/{mise,mise-shim}.exe` を導入し旧 WinGet 版を撤去） | `310_packages/314_agent_cli`（公式単体バイナリ版 pi の導入と旧 npm / mise 版の撤去） |

mise の各スクリプトは `run_onchange_after_` とし、設定テンプレートのハッシュを
含めます。ツール宣言が変われば一括導入が再実行されます。

### Windows の mise の導入と更新

Windows の `mise` 本体は、Linux / macOS と同じく公式インストーラ（`https://mise.run/powershell`）を使って `313_mise` が `%USERPROFILE%\.local\bin\mise.exe` および `%USERPROFILE%\.local\bin\mise-shim.exe` へ揃えて導入します（`310_winget` では入れません）。

- **WinGet 版（`jdx.mise`）を使わない理由**: WinGet パッケージは環境によって `mise-shim.exe` が欠落して既定の `windows_shim_mode = "exe"` から `.cmd` バッチ shim へフォールバックし（`cmd.exe` 多段起動・パイプ孤児化の原因）、さらに `mise self-update` が無効化され実行中ロック（`0x8A150052`）で更新も失敗しやすいためです。公式インストーラ版は GitHub Releases の `SHASUMS256.txt` 照合付きで `mise.exe` と軽量ネイティブランチャー `mise-shim.exe`（約 270 KB）を隣り合わせに配置し、実行中でも旧バイナリのリネーム退避で更新できます。
- **導入・更新の流れ（`313_mise`）**:
  1. 旧方式で入った WinGet 版 `jdx.mise` が残っていれば `winget uninstall --id jdx.mise --exact` で撤去します（実行中ロック等で非 0 の場合は `Write-Warning` で手動撤去手順を案内して続行します。旧 WinGet 版が残ったままの間は、手動撤去が完了するまで新しいシェルで WinGet Links 側の旧 `mise` が先に解決されえます）。
  2. `~/.local/bin/mise.exe` または `~/.local/bin/mise-shim.exe` が未配置なら `https://mise.run/powershell`（`MISE_INSTALL_PATH` 指定、`MISE_INSTALL_MODIFY_PATH=0`）を実行し、両方揃っていれば `mise.exe self-update --yes` を実行します（`self-update` 失敗時は警告のみで続行）。
  3. `env-path.ps1` の `Add-UserPathEntry` で `%USERPROFILE%\.local\bin` を User PATH に追記保証し（既に展開済みパスで登録されていても重複追記しない。`profile.ps1` でも `Get-CachedInitScript` の探索より前に `~/.local/bin` を通す）、`mise install` と `mise reshim --force`（純正 `exe` モードで `.exe` shim へ再生成）を実行します。後続の `314_agent_cli` も `Use-MiseNode` 冒頭で `Update-PathFromEnvironment` を呼ぶため、同一 `chezmoi apply` 内で新しく追加された `~/.local/bin/mise.exe` を即座に解決できます。

### Windows の PATH の扱い

PATH を読み直す・永続化する処理は、`home/.chezmoitemplates/powershell/env-path.ps1` の共通関数を
`includeTemplate` で取り込んで使います（309 / 313 / 314 / 343 / 346）。手書きの複製をこれ以上増やさないでください。

| 関数 | 役割 |
| --- | --- |
| `Update-PathFromEnvironment` | レジストリの Machine → User と現在の順に並べて、このプロセスの PATH を更新する（重複は先頭だけ残す） |
| `Add-UserPathEntry` | User の PATH へ永続的に追記する。既にあれば追記しない。レジストリへ REG_EXPAND_SZ で直接書き、`WM_SETTINGCHANGE` を送る。既に REG_SZ へ降格している場合は、追記が無くても同じ値を REG_EXPAND_SZ で書き直す |

- `[Environment]::SetEnvironmentVariable` と `setx` で PATH を書かない。REG_EXPAND_SZ を REG_SZ に降格させ、
  PATH 内の `%USERPROFILE%` などが展開されなくなるという報告がある。
  試験でこの書き方の再導入を止めている（`test_env_path_template_writes_user_path_as_expand_string`）
- GUI の環境変数エディタは 1 変数 2047 文字までで、超えた PATH は末尾が無警告で切れるという報告がある。
  PATH を長くしすぎない。長さを根本から減らす手段は、ツールごとの PATH 追加をまとめる shim ディレクトリ（mise の shims など）へ寄せること
- 上の報告の出典（URL・取得日）、Zed の統合ターミナルの報告、未確認・未検証の事項は [記録](../research/chezmoi/structure-windows-notes.md)

### Windows の node / uv / fzf / jq

Windows でも `node` / `uv` / `fzf` / `jq` は mise が管理します（`310_winget` からは外しました）。
winget 版 node は `run_once_` で初回の版のまま残り、PATH 上で mise 版より先に解決されて
pi の導入（Node.js 22.19 以上が必要）が失敗したためです。`314_agent_cli` は `mise where node`
の場所を PATH の先頭に置いてから npm を実行します。winget（`310_winget`）に残るのは
Git・Python 3.12（chezmoi が要る）・Python 3.13（`.python-version`。ssh の uv 用）と GUI アプリです（`mise` 自体も `313_mise` が公式インストーラで入れます）。既に winget 版が入っている PC は
`winget uninstall OpenJS.NodeJS astral-sh.uv junegunn.fzf jqlang.jq` で外せます。
mise の node（zip 版）の npm の global prefix は node の版付きフォルダなので、そのままだと npm で入れる CLI（opencode）は PATH に出ず、版を上げると消えます（Sandbox で確認）。`314` は `NPM_CONFIG_PREFIX=%APPDATA%\npm` を設定してから npm を実行し、そのフォルダを User PATH に保証します。

### Windows のシェル補助ツール

PowerShell の補助（[bash/zsh と PowerShell の対応](shell.md#bashzsh-と-powershell-の対応)）が使う道具を、Windows でも入れる（2026-11-25）。
`bat`（`cat`・fzf の Ctrl+t のプレビュー）・`eza`（`ll` / `lt`・chpwd の一覧・fzf の Alt+C のプレビュー）・`ripgrep`（fzf の既定のコマンド）・`yazi`（`y`）は mise
（`config.toml.tmpl` の Windows の `[tools]`）、`yt-dlp`（`audio-dl` / `video-dl`）は個人 PC だけ mise、`zstd`（`zpack` / `zunpack`）は mise の registry に無いので scoop（`311_scoop`）、
`posh-git`（git の Tab 補完だけ。プロンプトは oh-my-posh のまま）は PSGallery（`310_winget`）。どの補助も、道具が無い機では標準の機能へ落ちる（`ll` は `Get-ChildItem`、`cat` は `Get-Content`）。
mise で入れる 5 つが、Windows で入ることは、使い捨ての `MISE_DATA_DIR` へ `mise install` して確かめた（2026-11-25。`gwq`（go バックエンド）・`tmux`・`neovim`・`deno`・`btop` などは入れない）。
実際の配備（`313_mise`）は未実行。

### chezmoi 本体

README の公式インストーラ（`get.chezmoi.io`、Windows は winget）は初回の
bootstrap だけに使います。以降は mise が `chezmoi = "latest"` で管理を引き継ぎ
（`config.toml.tmpl`）、`chezmoi apply` 後は mise 版が使われるため、
`~/.local/bin` のコピーは残さなくてよいです。

**snap 版は使いません。** snap の confinement 下では
pi の囲い（`pib`）の内側で
起動できず、`chezmoi apply` が失敗します（実測）。
既に snap 版が入っている場合は `sudo snap remove chezmoi` で外します。
`/snap/bin` は PATH で mise の shim より前に来るため、**消さないと
mise 管理版が使われません**。削除後は `hash -r` を実行します。

### mise の settings

`[settings]` に置いている宣言と、その理由です。
`config.toml.tmpl` 側のコメントは参照だけに留めています。

| 設定 | 対象 | 理由 |
| --- | --- | --- |
| `experimental = true` | 全 OS | task runner を使うため（Windows も含め `[settings]` を共通出力。Windows の shim は `313_mise` が `mise-shim.exe` を同梱導入するため既定の `windows_shim_mode = "exe"` がそのまま使われる） |
| `sops.age_key_file` | 全 OS | API キーの復号先を固定するため（Windows も共通出力） |
| `[settings.python] compile = true` | Windows・raspi 以外 | プリコンパイル済みバイナリは Tkinter を含まないため。[参照](https://www.python.jp/install/ubuntu/index.html) |
| `[settings.ruby] compile = false` | Windows 以外の raspi のみ | [ruby はプレビルドで入れる](platform-raspberry-pi.md#ruby-はプレビルドで入れる)を参照 |

**`all_compile` は使いません。** この設定は「**全言語で**プリコンパイル済み
バイナリを使わない」という意味で、Tkinter という目的に対して範囲が広すぎます。
以前は `all_compile = true` を置いていたため node と ruby までソースビルドに
なっていました。mise 側も `all_compile` の自動既定を非推奨化しており、
2027.8.0 で削除予定です。

### WSL の miserc.toml（Windows 側設定の除外）

WSL 環境限定で `home/dot_config/mise/miserc.toml`（展開先 `~/.config/mise/miserc.toml`）を配置し、`ignored_config_paths = ["/mnt"]` を設定します（`.chezmoiignore.tmpl` で WSL 以外の OS / 非 WSL Linux では除外）。

- **目的**: Windows 側セッションから `wsl.exe` を呼ぶと cwd が `/mnt/c/Users/<user>/...` を継承し、WSL 側 `mise` が祖先探索で未信頼の Windows 用設定（`/mnt/c/Users/<user>/.config/mise/config.toml`）や `/mnt/*` 配下の未信頼 `mise.toml` を拾ってしまいます。その結果、`mise activate` 時には `mise WARN ... is not trusted` が stderr に出力され、shim（`python3` 等）や `mise` 本体の実行は `mise ERROR error parsing config file: ...`（2 行目が `are not trusted`）で `exit 1` 失敗します。WSL 側の mise 管理を WSL 内の設定だけで完結させるため、Windows マウント配下（`/mnt`）を探索対象から外します。
- **`config.toml` の `[settings]` ではなく `miserc.toml` に置く理由**: `ignored_config_paths` はどの設定ファイルを読むかを決めるブートストラップ段階の設定であり、`~/.config/mise/config.toml` の `[settings]` に書いても無視されます（mise 2026.11.14 で実測確認済み）。`~/.config/mise/miserc.toml` に置くことで、ログインシェル・非対話シェル・シェル非経由の直接 `mise`/shim 呼び出しのすべてに効きます。
- **WSL 側で Windows 用設定を `mise trust` しない理由**: Windows 用設定を信頼すると子階層扱いとなり、WSL 側で固定しているツール版（例: `fzf = "0.53.0"` が Windows 側の `latest` に上書き）や Windows 専用ツール宣言が WSL 側へ混入するためです。
- **一時解除**: 例外的に `/mnt/...` 配下のプロジェクト `mise.toml` を WSL 側 `mise` で読み込みたい場合は、そのコマンド実行時に `MISE_IGNORED_CONFIG_PATHS=""` を指定すると上書きできます。

### npm backend で入れているもの

| ツール | 理由 |
| --- | --- |
| `npm:@bitwarden/cli` | snap 版が動作しなくなったため。bw 不在でも `apply` は完走し、その `apply` 中に入ります。[セキュリティ](security.md#bitwarden連携) |

### gitleaks

`gitleaks = "8.28.0"`（aqua の `gitleaks/gitleaks` プレビルドバイナリ）を、個人/会社を問わず **全 OS（Linux / WSL・Windows・macOS）** 共通の先頭 `[tools]` ブロックに固定版で宣言します。

- **グローバル宣言する理由**: `tachy pr` の strict ティアや checked の検問は対象リポジトリで `gitleaks` で履歴の秘密を走査します。chezmoi リポジトリ直下の `mise.toml` にだけ宣言していると、mise の shim が存在する環境で別リポジトリから `tachy pr` を実行した際に「`No version is set for shim: gitleaks`」で失敗するためです。
- **リポジトリ直下 `mise.toml` との整合**: dotfiles リポジトリ直下の `mise.toml` でも同じ固定版（`8.28.0`）を維持します（GitHub Actions CI の `jdx/mise-action` やクローン直後の環境でグローバル設定に依存せず再現するため）。版を上げるときは両方を揃えて更新します（`test/test_chezmoi_templates.py` で一致を検証）。

### git flow（git-flow-next）

`github:gittower/git-flow-next` は、利用者が feature の起票・クローズを行う `git flow` の実体です（[CHG-0047](../change/0047-gitflow.md)。AI の `gitflow_*` 操作は CHG-0050 で撤去）。Linux / WSL / Windows に入れます（macOS は未確認なので入れない。Windows は 2026-11-21 に導入と `git flow init --help` の実行を確認した）。

- **版とチェックサムを固定しています**。公式の Releases の `checksums.txt` の値を `platforms.<os>-<arch>.checksum` に写します（`linux-x64`・`linux-arm64`・`windows-x64`）。上げるときは、`git-flow` が `.git/config` に書く設定の意味が変わりうるので、git-flow を利用するリポジトリで動作を見直す
- **Windows**（2026-11-21 に確認）: `windows-x64` の zip（`git-flow.exe`）を mise が入れ、`git flow` として動く。入るのは `chezmoi apply`（`313_mise` が `mise install` と `reshim`。設定の hash が変わると走る）のあと。`config.toml.tmpl` では、Windows は先頭の `[tools]` と末尾のこのブロックだけが描画される（途中は `ne windows` の中）ので、宣言は末尾に置いている。`git flow init --preset=classic --defaults` と、共有設定の取り込み、`git flow feature start … --worktree` は、使い捨ての clone で動いた
- 実体は `git-flow` 1 つ。PATH にあれば `git flow` として動く。利用者が自分のシェルで実行する（bash の `git flow` の拒否は撤去した）
- git-flow を利用する別リポジトリでは、リポジトリごとの設定は `.gitflow`（共有）。`dotfiles` には共有 git-flow 設定を置かない。新しい clone では `git flow config sync` で有効にする。設定は、サンドボックスの外で、利用者が一度だけ行う（`.git/config` を書くため）

### Gitea CLI（`gt`）

Gitea 公式 CLI `gt`（`[tools."http:gt"]`、`bin = "gt"`）は、T3 Code 標準の Forgejo / Gitea ドライバやコマンドラインから Gitea の PR 閲覧・操作を行う公式 CLI です。

- **対象範囲**: 全プロファイル（自宅機・会社機とも）の **全 OS（Linux / WSL・Windows・macOS）** に宣言します。
- **配布元（公式 `dl.gitea.com`）とチェックサムの固定**: `gitea.com/gitea/cli/releases/download/*`（`forgejo:gitea/cli`）は `*.r2.cloudflarestorage.com` へ 303 リダイレクトされプロキシ環境で遮断されうるため、公式 README・公式インストーラ（`https://gitea.com/gitea/cli` / `https://docs.gitea.com/cli/installation/`、2026-12-11 確認）が案内する正規配布先 `https://dl.gitea.com/gitea-cli/<version>/`（リダイレクトなしの `200 OK` 配信）を `http` バックエンドで直接指定します。`version = "2.0.0"` と公式 `checksums.txt` の SHA-256 を 6 プラットフォーム（`linux-x64`・`linux-arm64`・`macos-x64`・`macos-arm64`・`windows-x64`・`windows-arm64`）分固定します。更新時は `home/dot_config/mise/config.toml.tmpl` の版・URL・チェックサムを更新して `chezmoi apply` で反映します（`gt upgrade` は mise 管理とずれるため使わない）。
- **T3 Code サーバーからの PATH 解決**: Linux / WSL / macOS はログインシェル経由、Windows は User PATH の `mise\shims` から解決されるため、`systemd` や `service.env` の追加設定は不要です。
- **初回認証と資格情報の扱い（chezmoi 管理外）**:
  - macOS・Windows は既定の OS keyring（`gt auth login --host https://<gitea-host>`。LAN 内の平文 HTTP インスタンスでは `http://<gitea-host>:<port>`）を使います。
  - WSL・ヘッドレス Linux は keyring が無い環境では `--credential-store file` を指定します（`gt auth login --host https://<gitea-host> --credential-store file`）。
  - 設定と資格情報の保存先は Linux / WSL が `~/.config/gitea-cli`、Windows が `~/AppData/Local/gitea-cli`（Roaming ではなく Local。Windows・WSL 実機の `gt config path` で確認済み）、macOS が `~/Library/Application Support/gitea-cli`（`internal/settings/store.go` で確認、macOS 実機は未実測）です（`--credential-store file` 時は `<config-dir>/credentials/*.json` にトークンを保存）。いずれも chezmoi 管理外とし、Pi 権限ポリシー（`path` deny）および `pi-sandbox-runner`（`hide.dirs`）で読み書きを禁止しています。

### Windows の pi

Windows の pi は、`314_agent_cli`（`home/.chezmoiscripts/300_windows/310_packages/run_onchange_after_314_agent_cli.ps1.tmpl`）が
公式 GitHub Releases のビルド済み単体バイナリ（`pi-windows-{x64,arm64}.zip`。bun 製、Node.js 不要）を
**SHA-256 検証付きで `%LOCALAPPDATA%\Programs\pi\current` へ展開**し、User PATH の `mise\shims` より前へ配置します。
あわせて `~/.local/bin/pi-self-update.ps1` を配布し、`~/.pi/agent/settings.json`（Windows のみ）に Pi 公式の **`selfUpdateCommand`** を設定することで、**`pi update`（および T3 Code のワンクリック更新が実行する `pi update --self`）** からそのまま公式リリースの最新単体バイナリ＋同梱 `SHA256SUMS` 検証で自己更新できます。`314_agent_cli` は既存導入版が基準版以上ならダウングレードせず維持します。

- **`mise`（`aqua:earendil-works/pi`）から独立させた理由**: `mise\shims\pi.cmd` を経由すると、
  未 `mise trust` のフォルダ（新規 worktree・別ホスト新規プロジェクト等）で T3 Code 等が `pi` を起動した瞬間に
  `mise ERROR Config files ... are not trusted` で `exit 1` 即死するため。単体バイナリ `pi.exe` を
  `mise\shims` より前の User PATH へ直接置くことで、未 trust フォルダでも確実に起動し、子プロセス（`bash` 等）は
  従来どおり `mise\shims` でプロジェクトの `mise.toml` に従える
- **公式 `install.ps1` を採らない理由**: `https://pi.dev/install.ps1` は Node.js 22.19+ 依存の managed install
  （`pi.cmd` が PATH 上の `node` を呼ぶため `mise\shims\node` を踏む経路が残る）であり、さらに未導入 PATH 追加時に
  `Read-Host` で対話入力を要求するため非対話 `chezmoi apply` に適さない。単体バイナリ zip なら Node 不要・非対話完結
- バイナリ版は `process.argv[1]` が仮想パス（`B:/~BUN/root/pi.exe`）で、CLI ファイルではない。
  `subagents` はこれを子の引数に渡さないようにした（`childArgs`、試験あり）
- **旧方式からの移行**: 旧 npm 版（`%APPDATA%\npm\node_modules\@earendil-works\pi-coding-agent`）および
  旧 mise 管理版（`aqua:earendil-works/pi` とその shim）が残っていれば、`314_agent_cli` が自動で撤去する
  （旧 `pi.exe` が実行中でロックされている場合は警告を出し、User PATH 順序で `%LOCALAPPDATA%\Programs\pi\current` を優先させる）。
  なお既に起動中の T3 Code やターミナルには新しい User PATH が届かないため、初回移行後はアプリ・シェルを再起動する
- 固定した版は、Linux / WSL の `pi --version` と適宜揃える
- 導入・起動の実測と未確認事項は [記録](../research/chezmoi/structure-windows-notes.md)

#### Linux / WSL / macOS と Windows の違い

公式インストーラーの pi は Node 製で、実行時に PATH 上の `node` を使う。

| 観点 | Linux / WSL / macOS | Windows |
| --- | --- | --- |
| pi の実体 | Node 製。launcher が `~/.pi/agent/install/releases/<版>/node_modules/.bin/pi` を実行する | 公式 GitHub Releases の bun 製単体バイナリ（node 不要、`%LOCALAPPDATA%\Programs\pi\current\pi.exe`） |
| 実行時の node / shim 回避 | T3 Code からは `~/.local/bin/pi-t3` が `$HOME` 基準の実体 `node` で直接 `exec`（`mise/shims/node` を回避） | `pi.exe` を `mise\shims` より前の User PATH に配置し、T3 Code の `settings.json` でも `.cmd` を介さず単体 `%LOCALAPPDATA%\Programs\pi\current\pi.exe` を直接指定（手動互換用 `%USERPROFILE%\.local\bin\pi-t3.cmd` も併用配置） |
| PATH の作り方 | `shellenv.sh` が mise の shims を先頭に置く（zsh は `.zshenv`、bash は `.bash_profile`）。優先順位は 1 本 | レジストリは Machine → User の順。`%LOCALAPPDATA%\Programs\pi\current` を `mise\shims` より前へ配置 |
| 導入時の確認入力 | `/dev/tty` が開けなければ飛ばす。node が無ければ失敗にして次の apply で再実行 | 非対話で zip 取得・SHA-256 検証・展開・起動確認まで完結 |
| bash | OS 標準 | Git Bash が必要 |
| 更新 | `pi update` | `pi update`（T3 Code ワンクリック更新含む。`settings.json` の `selfUpdateCommand` → `~/.local/bin/pi-self-update.ps1` で公式 `SHA256SUMS` 検証・実行中 `.exe` 退避差し替え。初期導入は `314_agent_cli`） |

## pi の導入

Linux / WSL / macOS の pi は**公式のインストーラー**（`pi.dev/install.sh`）で導入します（本体は `~/.pi/agent/install`、入口は `~/bin/pi`。更新は `pi update`）。
導入処理の本体は `home/.chezmoitemplates/agent-cli-install.sh.tmpl`（Unix 共通）と、
それを `template` で取り込む OS 別スクリプト（`100_linux/126_agent_cli`・`200_mac/226_agent_cli`）です。
Windows の pi は `314_agent_cli` が公式単体バイナリを導入します（[Windows の pi](#windows-の-pi)）。

- pi は mise の Node.js が入っていないと入れません（インストーラーが Node.js の導入を端末で聞くため。次の apply で走り直す）。
- スクリプトは `run_onchange_after_` で、**既に PATH 上にある pi には触りません**。ただし mise の shim（`~/.local/share/mise/shims/` 配下）は導入済みと数えません
  （shim が公式版より先に PATH で見つかり起動を横取りする。経緯は [AI CLI が mise に global default version を指定しろと言う](troubleshooting-bootstrap.md#ai-cli-が-mise-に-global-default-version-を指定しろと言う)）。
- 導入に失敗した回は再実行の印（`~/.local/share/dotfiles/retry/agent-cli-failed`）を書き直すので、次の apply でも走り直します
  （[スクリプトを走らせ直す](troubleshooting-bootstrap.md#スクリプトを走らせ直す)）。毎回ダウンロードしないので apply が遅くなりません。
- Claude Code・OpenCode・oh-my-pi は導入しません（[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）。すでに入っているものは触りません。
  `claude` が PATH にある機への標準設定の配布は継続します（[Claude Code の設定](claude-code.md)）。自宅機での実行先は次節に従います。

## 家の機だけの AI CLI

Google Antigravity CLI（`agy`）、OpenAI Codex CLI（`codex`）、GitHub Copilot CLI（`copilot`）は、家の機（`is-work` が `false`）の Ubuntu / WSL と Windows だけに導入します。会社 PC と macOS には導入しません。

### 自宅機での実行先

ローカル実行は Pi に一本化し、Copilot / Codex のモデルも Pi を経由して権限・スキル・MCP を統一します。`agy` だけは例外としてローカル実行できます。
Gitea リポジトリとローカル環境に依存する作業は、ローカルの Pi で扱います。`tachy pr` による提出と Auto-Merge の予約も、ローカルの Pi で行います。

GitHub リポジトリでクラウド実行するときは次を使い分けます。

| CLI | 起動 | 前提 |
| --- | --- | --- |
| Codex | `codex --cloud` / `codex exec --cloud` | 対象ブランチを事前に push |
| Copilot | `gh agent-task create` | 認証済みの Copilot 利用アカウント |
| Antigravity | `agy --remote-agent` | ローカル実行も可 |

コマンドは [Codex のリリース 0.174.0](https://github.com/openai/codex/releases/tag/rust-v0.174.0)・[0.175.0](https://github.com/openai/codex/releases/tag/rust-v0.175.0)、[Antigravity のリモート実行](https://antigravity.google/docs/learn/working-remotely/)を参照（2026-12-30 確認）。

#### Copilot のクラウド実行と fork 運用

標準の投入手段は `gh agent-task create --repo github.com/<owner>/<repo> --base main '<指示>'` です。認証済みなら完全非対話で投入でき、`copilot sessions list --remote --json` で追跡できます。対話型の `copilot --cloud` は別の入口（Cloud Sandboxes）で、起動は未実測です。

`uniune0611` の利用枠で `applejxd` の公開リポジトリを扱うときは、対象で許可された fork を使います。

1. `gh repo sync uniune0611/<fork>` で fork の `main` を同期します。
2. `gh agent-task create` の対象に fork を指定します。ドラフト PR の宛先は、元リポジトリではなく fork 自身の `main` です。
3. 通常の公開リポジトリでは、fork の成果ブランチから元リポジトリの `main` へ fork PR（cross-repo PR）を出します。`dotfiles` など `strict` / `tachy` 管理のリポジトリでは、ローカルの `ai/*` 枝へ成果を `git fetch` と `git merge --ff-only FETCH_HEAD` で取り込み、既存の `tachy pr` の手順に合流します。

ローカルから `uniune0611` へ push する場合は、機ごとの `~/.config/git/config.local` の `pushguard.allow` に `github.com/uniune0611/` の登録が必要です（実測）。fork からの fetch だけなら、この登録は不要です。[共通 Git hook の仕様](security.md#全リポジトリ共通の-git-hook)を参照してください。

**2026-12-30 の実測**:

- ドラフト PR を生成し、セッションは所有者一致の公開リポジトリで 2 分 04 秒、コラボレータ招待なしの fork で 2 分 13 秒で完了しました。fork 内の PR 宛先は `main` でした。
- 所有者が異なり、元リポジトリに読み取り権限しかない構成では、ジョブ作成が HTTP `401 Unauthorized` で拒否されました。write コラボレータ付与時の成否は未確認です。
- `gh repo sync` は成功しましたが、同期前後で fork の `main` は同一 SHA でした。コミットが進む同期は未確認です。
- 元リポジトリのローカル clone への `git fetch` と `git merge --ff-only` は、clone を除いて計 0.63 秒で成功しました。元リポジトリへの cross-repo PR の作成と実マージは未確認です。

公式資料（2026-12-30 確認）: [クラウドエージェントの CLI からの起動](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/cloud-agent/use-cloud-agent-from-cli)、[Cloud Sandboxes](https://docs.github.com/en/copilot/concepts/security-governance-and-network-settings/about-cloud-sandboxes)、[gh repo sync](https://cli.github.com/manual/gh_repo_sync)。

### 導入と更新

| OS | スクリプト | agy / codex | copilot |
| --- | --- | --- | --- |
| Ubuntu / WSL | `100_linux/run_after_128_home_agent_cli.sh.tmpl` | `~/.local/bin` | `~/.local/bin/copilot` |
| Windows | `300_windows/310_packages/run_after_316_home_agent_cli.ps1.tmpl` | 公式 `install.ps1` の既定先 | WinGet が管理 |

agy は `https://antigravity.google/cli/install.{sh,ps1}`、codex は `https://chatgpt.com/codex/install.{sh,ps1}` を使います。
Copilot は [公式手順](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/install-copilot-cli)（2026-12-30 確認）に従い、Linux では `https://gh.io/copilot-install`、Windows では WinGet の `GitHub.Copilot` を使います。

- **導入済みなら何もしません**（PATH 上にその名前がある、または既定の場所にある）。npm や Homebrew など別の手段で入れたものも触りません。ただし WSL が足す Windows 側の PATH（`/mnt/...`）にある shim（npm 版 codex など）は、Linux では動かないので導入済みと数えません。
- **更新は chezmoi では行いません。** 版もチェックサムも固定しません（取得物の検証は各インストーラーが行う）。agy は自身が裏で更新する、と公式インストーラーが案内しています。codex の更新手段は確認していません。
- **`run_after_`（毎回）にしています。** `run_once_` / `run_onchange_` だと、失敗を `0` で終えた回が成功として記録され、次の apply で走り直さないためです。pi（`126`）のような再実行の印は、導入済み判定が毎回効くので要りません。
- **失敗しても apply や他の CLI は止めません。** 警告を出し、次の apply で入っていなければ再試行します。外部スクリプトの取得は 300 秒、実行は WinGet を含め 10 分で打ち切ります。Linux はインストーラーの出力を失敗時だけ見せます。
- **インストーラーは取得し切ってから実行します**（`curl | sh`・`Invoke-Expression` へ流さない）。途中で切れた本体を実行しないためで、Windows は子の PowerShell で実行して終了コードで成否を見ます。入力は端末から切り離し（Linux は `</dev/null`）、codex の最後の質問「Start Codex now?」は `CODEX_NON_INTERACTIVE=1` で出さない。
- **rc ファイルは触らせません。** **agy のインストーラーは、`~/.local/bin` が既に PATH にあっても、既存の rc ファイル（`~/.bashrc`・`~/.zshrc`・`~/.profile`・`~/.bash_profile`・`~/.zprofile`）の末尾へ `export PATH=...`（「Added by Antigravity CLI installer」）を追記します**（2026-12-19 に、rc を先に置いた使い捨ての `HOME` で実測。rc の無い空の `HOME` では起きないので、最初の測定では見落とした）。これらは chezmoi の管理下なので、触られると次の `chezmoi apply` が「最後に書いた状態から変わっている」と判断して止まりうる。そのため:
  - **Linux**: agy だけ、`HOME` を使い捨てにして公式の `install.sh` を実行し（`-d` で本体の出力先を指定）、取り出した本体を本物の `~/.local/bin` へ置きます。Unix 版 `install.sh` は、`agy install` のスイッチ `--skip-path` を渡せないためです。`~/.cache/antigravity` も本物の `HOME` に残りません（rc の無い使い捨ての `HOME` で実測すると、インストーラーが `HOME` に残したのは空の `.cache/antigravity/staging` だけで、rc 以外に失われる設定は無かった）。
  - **Windows**: `install.ps1` は未知の引数を `agy.exe install` へ渡すので、`--skip-path --skip-aliases`（PATH の追記と、PowerShell プロファイルの別名の掃除を止める。`agy install --help` の記述）を渡します。PATH は下の `Add-UserPathEntry` が保証します。
  - **codex**: PATH に `~/.local/bin` が無いときだけ、rc へ追記します（公式 `install.sh` の `add_to_path`）。Linux は `~/.local/bin` を先に PATH へ通して実行するので、追記されません（同じ実測で、codex は rc に触れなかった）。
  - **copilot（Linux）**: `PREFIX` を `~/.local` に固定します。公式 `install.sh` は配置後に `command -v copilot` が成功すれば rc の変更を尋ねません。`~/.local/bin` は先に PATH に通してあります。
  - **agy が実行時に自己更新するとき**に rc を書き換えるかは、確認していません。`chezmoi diff` に rc が出たら、まずこれを疑います。
- **Windows の PATH**: 導入後に `env-path.ps1` の `Add-UserPathEntry` で既定の配置先を User PATH に保証します（[Windows の PATH の扱い](#windows-の-path-の扱い)）。失敗しても警告だけで次の CLI へ進みます。codex の公式 `install.ps1` は User PATH を `SetEnvironmentVariable` で書き、REG_EXPAND_SZ を REG_SZ へ降格させうるので、その直しも兼ねます。
- **Windows の Copilot**: 配置と PATH は WinGet に任せます。`--no-upgrade` 付きで未導入時だけ実行し、導入後にプロセスの PATH を読み直します。更新は利用者が `winget upgrade --id GitHub.Copilot --exact` で行います。Linux で公式スクリプトから入れた版は、利用者が同じ公式スクリプトで更新します。
- **認証と設定**: 認証やローカルの Copilot 設定・hooks は配りません。Codex は [codex の設定](#codex-の設定)を参照。agy の指示は [GEMINI.md](#geminimd指示) を生成します。
- **維持と撤去**: 家の機の 3 CLI の導入は [ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md) に対する明示依頼の例外です。公式手段に委ね、版・チェックサムを持たず、上流の導入手順が変わった場合だけ追従します。使わなくなった CLI は導入スクリプトと対応する試験から外します。既存のバイナリは自動削除しません。
- **新設した Copilot 導入の検証範囲**: Linux は偽のインストーラーで再導入の抑止と失敗時の継続を検査します。Windows は描画したスクリプトの静的検査までです。この導入検証では実インストーラーを動かしていません。クラウド側の実測は [Copilot のクラウド実行と fork 運用](#copilot-のクラウド実行と-fork-運用)を参照してください。
- **検証の範囲**（2026-12-19）:
  - **Linux**: 実インストーラーで、rc ファイル 6 つ（上の 5 つと `.zshenv`）を先に置いた使い捨ての `HOME` に 2 つとも導入し、rc が 1 つも変わらないこと、再実行で「導入済み」になること、`agy --version` が 1.6.1 を返すことを確認した。codex（0.179.0）は導入時に公式インストーラー自身が `--version` で検証済み。`codex --version` の単体実行は未確認。
  - **Windows**: PowerShell 5.1 で構文解析し、取得失敗の経路（警告・片方の失敗後も次へ進む・一時ファイルの残骸なし）を確かめた。さらに、ダミーのインストーラーで、成功・失敗の終了コード・期限超過（子プロセスを止める）・空白を含む一時パス・agy 型と codex 型への引数の渡し方を確かめた。
  - **未実行**: Windows の実インストーラーによる導入（`.exe` の配置と User PATH の更新、`--skip-path` が PATH の追記を実際に止めること）。実機の `chezmoi apply` で確かめる。
  - **既知の限界**（独立監査の P2。実害が小さいため許容）: Windows の期限超過は直接の子（子の PowerShell）だけを `Kill()` するので、孫（`agy.exe install` など）が残りうる。子の PowerShell は入力を切り離していない（現行の公式 2 本は質問しないが、将来 `Read-Host` が入ると期限まで待つ。その場合は `-NonInteractive` を足す）。

## codex の設定

ローカル用の `config.toml` の部分管理と、`AGENTS.md`・`rules/` の配布は終了しました。Codex CLI はクラウド実行の入口として残します。
配布済みファイルは各機に残し、認証・履歴・利用者設定・導入済みバイナリは変更も削除もしません。既存の `.chezmoiremove` に列挙済みの旧配布スキルだけは、従来どおり自宅の Linux / Windows で削除対象です。

## GEMINI.md（指示）

家の機の `~/.gemini/GEMINI.md`（Gemini CLI と agy が読む全体の指示）を、`home/dot_gemini/GEMINI.md.tmpl` から**全体を生成**します（2026-12-20、利用者の明示依頼）。指示とスキル発見設定は Linux / Windows の家の機だけに配り、会社 PC と macOS は `.chezmoiignore.tmpl` で `.gemini` ごと除外します。認証 `oauth_creds.json`・履歴・会話は同じディレクトリにありますが、配布対象ではありません。

- **内容**: Pi と共有する汎用指示と家の機向け指示に加え、家の機だけ `## 自宅機での実行先` と `## T3 Code での委譲と役割分担` を足す。この節では agy の役割とモデルを定め、監査資料とスレッドの扱いは[共通指示](agent-config-generation.md#ファイル構成)に従う。pi 固有の指示は出さない。
- **agy と MCP の範囲**: agy は自宅機でのみ使う。[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md) に従い、自作 MCP は Pi に集約し、agy には追加しない。X 検索は `xsearch`、ウェブ検索は `websearch` が使える Pi 環境（例: WSL）に委譲する。
- **T3 Code での委譲**: agy の利用枠を節約するため、MCP を使う作業に限らず調査・実装・テスト・レビューを `delegate_task` で Pi に積極的に委譲する。`delegate_task` が使えない単独の CLI 実行には影響しない。Antigravity の親（Neon。利用枠不足・障害時のフォールバック親は Pi / `gpt-6.2-sol`）は判断と結果の統合を担う。目的と範囲が決まった実装・テスト・探索は Pi / GitHub Copilot 枠の Sonnet 5.6、未確定の設計整理・壁打ちと実装と別系統の独立監査は Sol を優先する。Codex 枠の Astra は膠着時の診断にだけ Pi 経由で使う（`openai-codex/gpt-6.3-astra`、`thinking: "high"`）。各役割のモデル ID と思考設定は `GEMINI.md.tmpl` に置く。
- **agy が読むこと**: 2026-12-20 に実機（agy 1.6.1・Linux）で、旧 `GEMINI.md` の記憶（`train_clock` の 3 行）を、モデルが参照できた（観測。中身の申告はモデル自身のもの）。内蔵の docs（`agy-customizations/docs/rules.md`）は、ディレクトリごとの `GEMINI.md` / `AGENTS.md` の探索と、**1 ファイル 24,000 バイト・全体の常時ルール 20,000 トークン**の上限を書く。`~/.gemini/GEMINI.md` を全体の指示として読むことは、この docs には書かれていない（上の観測だけが根拠）。生成物は上限より十分小さく、試験が 24,000 バイト未満を見る。
- **旧ファイルの置き換え**: Linux の実機の旧版（408 バイト）は、Gemini CLI の `save_memory` が書いた「Gemini Added Memories」（`train_clock` の 3 行。2025-08）だけだった。**`chezmoi apply` で置き換わり、旧内容は残らない**（利用者が了承。2026-12-20）。Windows には `GEMINI.md` が無い。以後、Gemini CLI が記憶を書き足しても、次の `apply` で消える。残したい指示は `agent-instructions-*.md` か `GEMINI.md.tmpl` に書く。
- **変えるとき**: 汎用の好みは `agent-instructions-common.md`（Pi にも効く）。Gemini / agy だけに効かせたい指示は `GEMINI.md.tmpl` に足す。
- **検証**: `test/test_gemini_instructions.py` は、共通の節が 1 回、家の節と agy 固有の T3 Code 委譲指示・モデル ID は家の機だけに出ることを確認する。pi 固有の語がないこと、24,000 バイト未満で末尾改行が 1 個であることも確認する。`test/test_chezmoi_templates.py` は、実際の chezmoi で Linux / Windows / macOS の配布範囲を確認する。**試験の範囲外**: 実環境での `chezmoi apply` と T3 Code 上でのモデル起動。
- **撤去条件**: agy と Gemini CLI を使わなくなったとき。`home/dot_gemini/`・`.chezmoiignore.tmpl` の `.gemini` の行・`test/test_gemini_instructions.py`・`scripts/verify.py` の規則・この節を消す。維持費は小さい（共通の節の変更が自動で反映される）。

**Antigravity のスキル発見**: `~/.gemini/config/skills.json` の `entries` から、共通スキルの `multi-lens-brainstorm` だけを登録する。

- **出典と観測範囲**: 本機の `agy` 1.6.1 の内蔵文書（`agy-customizations/SKILL.md`・`agy-customizations/docs/json_configs.md`）と T3 Code 上の `antigravity-acp` セッションの実測では、`~/.agents/skills/` は既定で探索されず、グローバル設定先は `~/.gemini/config/` だった（2026-12-25 観測）。一方、公式の [Customization discovery](https://antigravity.google/docs/customization-discovery/) は `~/.agents/skills/` も既定の探索対象に挙げている（2026-12-25 確認）。
- **パス**: `~` の展開には版や環境による差が報告されている。`home/dot_gemini/config/skills.json.tmpl` の `joinPath .chezmoi.homeDir ".agents/skills"` で OS ごとの絶対パスを生成する。
- **絞り込みの範囲**: `include_only` は、その `entries` エントリ内だけを絞り込む。将来の版で `~/.agents/skills/` の既定探索が有効になっても、既定探索自体は抑制しない。
- **既存設定の扱い**: 配布先の `~/.gemini/config/skills.json` は全体を生成するため、利用者が同ファイルに追加した独自エントリも上書きされる。
- **検証**: `test/test_gemini_instructions.py` が `home/dot_gemini/config/skills.json.tmpl` を Linux / Windows のホームパスで描画し、JSON の構造・絶対パス・対象スキルの実在を確認する。`test/test_chezmoi_templates.py` は Linux / Windows の家の機だけに配ることを確認する。agy 実環境での発見と委譲の起動は試験の範囲外。
- **撤去条件**: agy でこのスキルを使わなくなったとき、または標準のスキル探索で同じ範囲に絞れるとき。`home/dot_gemini/config/skills.json.tmpl` と配布先の設定、対応する試験と記述を外し、共通スキルや認証・履歴は残す。

## Herdr の管理

Herdr は `home/dot_config/mise/config.toml.tmpl` の `herdr = "latest"` で管理します。
mise の aqua backend が公式 GitHub Releases のバイナリをユーザースコープへ取得します。
Linux / WSL と Windows native にのみ展開し、macOS は従来どおり自動導入しません。
Windows の `.config/mise/config.toml` は `.chezmoiignore.tmpl` の除外例外とし、
gh とともに宣言します。

Linux では `125`、Windows では `313` の `mise install` で Herdr も導入します。
agent の統合（`herdr integration install` と、`herdr --skill` から生成する skill）は、pi 以外の AI CLI の設定を書くため行いません
（[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）。必要なら利用者が手で実行します。

本体の更新はホームディレクトリで `mise upgrade herdr` を実行します。mise の管理情報と実体が
食い違うため、`herdr update` は使いません。

初回適用後に `herdr` が見つからない場合は、新しいターミナルを開いてください。
Windows ARM64 では、Herdr 公式の x86_64 ビルドが Windows のエミュレーション上で動作します。

### 旧インストーラー版からの移行

旧インストーラーの `~/.local/bin/herdr`（Linux / WSL）や
`%LOCALAPPDATA%\Programs\Herdr\bin\herdr.exe`（Windows）は自動削除しません。
移行後は新しいターミナルで `mise which herdr` と、Linux なら `command -v herdr`、
PowerShell なら `Get-Command herdr` を確認し、mise の実体または shim が選ばれる
ことを確認してください。旧版が選ばれる場合は、Herdr を終了してから旧バイナリだけを
削除するか、mise の shim が先に見つかるよう PATH を整理します。
Herdr のユーザーデータ・設定は削除しません。

## 外部（external）の取得

`chezmoi apply` が `home/.chezmoiexternal.toml.tmpl` で取得するものの扱い。

各項目は**パスがまだ無いときだけ宣言します**（`stat` で判定）。chezmoi 2.72 の
git-repo external には次の挙動があり、既に clone 済みの機械を壊すためです。

- 記録の無いパスが既にあると、`refreshPeriod` に関係なく初回の apply で
  `git pull` を実行する
- pull に失敗すると記録が残らず、apply のたびに失敗する
  （`bash-it update` の後は detached HEAD なので必ず失敗する）
- 同じパスにファイルがあると削除してから pull し、失敗する
  （rupa/z の既定のデータファイル `~/.z` が消える）
- Git 管理でないディレクトリだと、外側のリポジトリで pull が走る

このため chezmoi は取得後の更新をしません。更新は各ツールに任せます
（zinit は `mise run dotfiles-update`、bash-it は `bash-it update`、tpm は tmux の
prefix + U）。取り直すときはパスを消してから `chezmoi apply --refresh-externals` します
（`--refresh-externals` が無いと clone 済みの記録で飛ばされる。
[external が取得されない](troubleshooting-bootstrap.md#apply-しても-zinit-などの-external-が取得されない)）。
新しい機械では apply に git とネットワークが要り、取得に失敗すると apply が
エラーになります。
