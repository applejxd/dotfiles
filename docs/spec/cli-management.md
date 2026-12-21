# CLI の導入と管理

mise で入れる CLI、pi の導入と更新、家の機だけの AI CLI（`agy`・`codex`）と codex の設定（config の部分管理・AGENTS.md・rules）、agy を pi-subagents から呼ぶ子エージェント、GEMINI.md（指示）、Herdr の管理。pi の設定は [pi の設定の生成と所有権](agent-config-generation.md)。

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

- **グローバル宣言する理由**: `tachy finish`（`home/dot_agents/skills/ai-pr-pipeline/scripts/ai_pr_cli.py`）は dotfiles 以外の任意リポジトリでも push 前に `gitleaks` で履歴の秘密を走査します。chezmoi リポジトリ直下の `mise.toml` にだけ宣言していると、mise の shim が存在する環境で別リポジトリから `tachy finish` を実行した際に「`No version is set for shim: gitleaks`」で失敗するためです。
- **リポジトリ直下 `mise.toml` との整合**: dotfiles リポジトリ直下の `mise.toml` でも同じ固定版（`8.28.0`）を維持します（GitHub Actions CI の `jdx/mise-action` やクローン直後の環境でグローバル設定に依存せず再現するため）。版を上げるときは両方を揃えて更新します（`test/test_chezmoi_templates.py` で一致を検証）。

### git flow（git-flow-next）

`github:gittower/git-flow-next` は、利用者が feature の起票・クローズを行う `git flow` の実体です（[CHG-0047](../change/0047-gitflow.md)。AI の `gitflow_*` 操作は CHG-0050 で撤去）。Linux / WSL / Windows に入れます（macOS は未確認なので入れない。Windows は 2026-11-21 に導入と `git flow init --help` の実行を確認した）。

- **版とチェックサムを固定しています**。公式の Releases の `checksums.txt` の値を `platforms.<os>-<arch>.checksum` に写します（`linux-x64`・`linux-arm64`・`windows-x64`）。上げるときは、`git-flow` が `.git/config` に書く設定の意味が変わりうるので、`scripts/gitflow-setup.sh` と動作を見直す
- **Windows**（2026-11-21 に確認）: `windows-x64` の zip（`git-flow.exe`）を mise が入れ、`git flow` として動く。入るのは `chezmoi apply`（`313_mise` が `mise install` と `reshim`。設定の hash が変わると走る）のあと。`config.toml.tmpl` では、Windows は先頭の `[tools]` と末尾のこのブロックだけが描画される（途中は `ne windows` の中）ので、宣言は末尾に置いている。`git flow init --preset=classic --defaults` と、`scripts/gitflow-setup.sh`（共有の `.gitflow` の取り込み）、`git flow feature start … --worktree` は、使い捨ての clone で動いた
- 実体は `git-flow` 1 つ。PATH にあれば `git flow` として動く。利用者が自分のシェルで実行する（bash の `git flow` の拒否は撤去した）
- リポジトリごとの設定は `.gitflow`（共有）。新しい clone では `git flow config sync` で有効にする。設定は、サンドボックスの外で、利用者が一度だけ行う（`.git/config` を書くため）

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
- Claude Code・Copilot CLI・OpenCode・oh-my-pi は導入しません（[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）。すでに入っているものは触りません。
  設定を管理するのは Claude Code だけで、予備のハーネスとして、`claude` が PATH にある機に標準の設定だけを配る（[Claude Code の設定](claude-code.md)・[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）。

## 家の機だけの AI CLI

Google の Antigravity CLI（`agy`）と OpenAI の Codex CLI（`codex`）は、**家の機（`is-work` が `false`）だけ**に、それぞれの公式インストーラーで導入します（利用者の明示依頼。2026-12-19）。
公式の手順は [agy: Get started](https://antigravity.google/docs/getting-started/)・[codex: README](https://github.com/openai/codex)（どちらも 2026-12-19 確認）。会社 PC（`is-work` が `true`）と macOS には導入しません。

| OS | スクリプト（1 本で 2 つ） | agy の導入先 | codex の導入先 |
| --- | --- | --- | --- |
| Ubuntu / WSL | `100_linux/run_after_128_home_agent_cli.sh.tmpl`（`install.sh`） | `~/.local/bin/agy` | `~/.local/bin/codex`（実体は `~/.codex/packages/standalone/`） |
| Windows | `300_windows/310_packages/run_after_316_home_agent_cli.ps1.tmpl`（`install.ps1`） | `%LOCALAPPDATA%\agy\bin\agy.exe` | `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe`（実体は `~\.codex\packages\standalone\`） |

インストーラーの URL は、agy が `https://antigravity.google/cli/install.{sh,ps1}`、codex が `https://chatgpt.com/codex/install.{sh,ps1}`。CLI を足すときは、各スクリプトの一覧（Linux は末尾の `install_cli`、Windows は `$clis`）へ 1 行足す。

- **導入済みなら何もしません**（PATH 上にその名前がある、または既定の場所にある）。npm や Homebrew など別の手段で入れたものも触りません。ただし WSL が足す Windows 側の PATH（`/mnt/...`）にある shim（npm 版 codex など）は、Linux では動かないので導入済みと数えません。
- **更新は chezmoi では行いません。** 版もチェックサムも固定しません（取得物の検証は各インストーラーが行う）。agy は自身が裏で更新する、と公式インストーラーが案内しています。codex の更新手段は確認していません。
- **`run_after_`（毎回）にしています。** `run_once_` / `run_onchange_` だと、失敗を `0` で終えた回が成功として記録され、次の apply で走り直さないためです。pi（`126`）のような再実行の印は、導入済み判定が毎回効くので要りません。
- **失敗しても apply は止めません。** 外部インストーラーの一時的な不調で後続のスクリプトを巻き添えにしないため、警告を出して `0` で終え、次の apply で入っていなければ導入し直します。**片方が失敗しても、もう片方は続けます。** インストーラー自身の通信には期限が無いので、取得は 300 秒、実行は 10 分で打ち切ります（Linux は `timeout 600`、Windows は `-TimeoutSec 300` と `WaitForExit`）。Linux は出力を失敗したときだけ見せます。
- **インストーラーは取得し切ってから実行します**（`curl | sh`・`Invoke-Expression` へ流さない）。途中で切れた本体を実行しないためで、Windows は子の PowerShell で実行して終了コードで成否を見ます。入力は端末から切り離し（Linux は `</dev/null`）、codex の最後の質問「Start Codex now?」は `CODEX_NON_INTERACTIVE=1` で出さない。
- **rc ファイルは触らせません。** **agy のインストーラーは、`~/.local/bin` が既に PATH にあっても、既存の rc ファイル（`~/.bashrc`・`~/.zshrc`・`~/.profile`・`~/.bash_profile`・`~/.zprofile`）の末尾へ `export PATH=...`（「Added by Antigravity CLI installer」）を追記します**（2026-12-19 に、rc を先に置いた使い捨ての `HOME` で実測。rc の無い空の `HOME` では起きないので、最初の測定では見落とした）。これらは chezmoi の管理下なので、触られると次の `chezmoi apply` が「最後に書いた状態から変わっている」と判断して止まりうる。そのため:
  - **Linux**: agy だけ、`HOME` を使い捨てにして公式の `install.sh` を実行し（`-d` で本体の出力先を指定）、取り出した本体を本物の `~/.local/bin` へ置きます。Unix 版 `install.sh` は、`agy install` のスイッチ `--skip-path` を渡せないためです。`~/.cache/antigravity` も本物の `HOME` に残りません（rc の無い使い捨ての `HOME` で実測すると、インストーラーが `HOME` に残したのは空の `.cache/antigravity/staging` だけで、rc 以外に失われる設定は無かった）。
  - **Windows**: `install.ps1` は未知の引数を `agy.exe install` へ渡すので、`--skip-path --skip-aliases`（PATH の追記と、PowerShell プロファイルの別名の掃除を止める。`agy install --help` の記述）を渡します。PATH は下の `Add-UserPathEntry` が保証します。
  - **codex**: PATH に `~/.local/bin` が無いときだけ、rc へ追記します（公式 `install.sh` の `add_to_path`）。Linux は `~/.local/bin` を先に PATH へ通して実行するので、追記されません（同じ実測で、codex は rc に触れなかった）。
  - **agy が実行時に自己更新するとき**に rc を書き換えるかは、確認していません。`chezmoi diff` に rc が出たら、まずこれを疑います。
- **Windows の PATH**: 導入後に `env-path.ps1` の `Add-UserPathEntry` で既定の配置先を User PATH に保証します（[Windows の PATH の扱い](#windows-の-path-の扱い)）。失敗しても警告だけで次の CLI へ進みます。codex の公式 `install.ps1` は User PATH を `SetEnvironmentVariable` で書き、REG_EXPAND_SZ を REG_SZ へ降格させうるので、その直しも兼ねます。
- 認証と `agy` の設定は管理しません（初回に利用者が行う）。ただし指示 `~/.gemini/GEMINI.md` は生成します（[GEMINI.md](#geminimd指示)）。**codex の設定（`~/.codex/config.toml`）は一部だけ管理します**（[codex の設定](#codex-の設定)）。codex の `~/.codex/skills/*` の旧配布の掃除（`.chezmoiremove`）は、家の機ではそのまま残ります（`~/.codex/packages/` とは別の場所）。会社 PC と macOS は `.codex` ごと無視する（[codex の設定](#codex-の設定)）ので、この掃除も働きません（そこには Codex を入れていない。旧配布の残りがあれば手で消す）。
- **ADR-0037 との関係**: [ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md) は、他 AI CLI（Codex を含む）の導入自動化を撤去しました。この 2 つはその例外で、利用者が家の機だけに明示的に求めたものです。公式インストーラーへ委譲し、版・チェックサムを持たないので維持費は小さい（[ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)）。**撤去条件**: 使わなくなったとき。2 本のスクリプトと試験（`test/test_home_agent_cli.py`）、この節を消す（導入済みのものは残る）。codex の設定の部分管理も、同じ例外の 2 件目として下の節に撤去条件を書いた（2026-12-20、利用者の明示依頼）。
- **検証の範囲**（2026-12-19）:
  - **Linux**: 実インストーラーで、rc ファイル 6 つ（上の 5 つと `.zshenv`）を先に置いた使い捨ての `HOME` に 2 つとも導入し、rc が 1 つも変わらないこと、再実行で「導入済み」になること、`agy --version` が 1.6.1 を返すことを確認した。codex（0.179.0）は導入時に公式インストーラー自身が `--version` で検証済み。`codex --version` の単体実行は未確認。
  - **Windows**: PowerShell 5.1 で構文解析し、取得失敗の経路（警告・片方の失敗後も次へ進む・一時ファイルの残骸なし）を確かめた。さらに、ダミーのインストーラーで、成功・失敗の終了コード・期限超過（子プロセスを止める）・空白を含む一時パス・agy 型と codex 型への引数の渡し方を確かめた。
  - **未実行**: Windows の実インストーラーによる導入（`.exe` の配置と User PATH の更新、`--skip-path` が PATH の追記を実際に止めること）。実機の `chezmoi apply` で確かめる。
  - **既知の限界**（独立監査の P2。実害が小さいため許容）: Windows の期限超過は直接の子（子の PowerShell）だけを `Kill()` するので、孫（`agy.exe install` など）が残りうる。子の PowerShell は入力を切り離していない（現行の公式 2 本は質問しないが、将来 `Read-Host` が入ると期限まで待つ。その場合は `-NonInteractive` を足す）。

## codex の設定

家の機の `~/.codex/` のうち、次の 3 つを chezmoi が管理します（2026-12-20、利用者の明示依頼）。いずれも Linux / Windows の家の機だけで、会社 PC と macOS は `.chezmoiignore.tmpl` で `.codex` ごと除外します。

| 対象 | 置き場（source） | 渡し方 |
| --- | --- | --- |
| `config.toml` | `home/dot_codex/modify_private_config.toml.py.tmpl` | 管理する項目だけを置き換える（下の「管理する項目」） |
| `AGENTS.md` | `home/dot_codex/AGENTS.md.tmpl` | 全体を生成する（[AGENTS.md](#agentsmd指示)） |
| `rules/*.rules` | `home/dot_codex/rules/` | 5 ファイルをそのまま配る（[rules](#rules実行規則)） |

以降の「管理する項目」から「検証」までは `config.toml` の説明です。
`home/dot_codex/modify_private_config.toml.py.tmpl`（`modify_`。Linux / Windows の家の機だけ。会社 PC と macOS は `.chezmoiignore.tmpl` で `.codex` ごと除外）。
Codex はこのファイルへ自分でも書く（`[projects."<パス>"]` の信頼・`[tui]` の案内の既読など）ので、全体は配らず、標準入力の現状を変換します。

**きっかけ**: Codex で `approval_policy = "untrusted"` が廃止され（[公式 PR #39630](https://github.com/openai/codex/pull/39630)。2026-08-20 に merge）、公式ドキュメントは「残すと起動できなくなりうる」と案内している。旧世代の配布（`chezmoi-managed` ブロック）が置いた設定が、そのまま残っていた。
Windows の実機の `codex.exe` 0.179.0 に旧設定を渡すと `approval_policy = "untrusted" is no longer supported; remove this setting` で `failed to load configuration`（終了コード 1）、新設定では終了コード 0（`codex features list`。2026-12-20、使い捨ての `CODEX_HOME` で実測）。

### 管理する項目

| 区分 | 項目 | 値・扱い | 理由 |
| --- | --- | --- | --- |
| トップレベル | `approval_policy` | `on-request` | `untrusted` は廃止、`on-failure` は非推奨。`on-request` + `read-only` が公式の移行先 |
| 同 | `sandbox_mode` | `read-only` | 最も安全。必要なときだけ緩める |
| 同 | `web_search` | `live` | 最新情報を取る |
| 同 | `model_reasoning_effort` | `medium` | |
| テーブル（木ごと） | `[shell_environment_policy]` と `.filters` | `inherit = "core"`。`PATH`・`HOME`・`USER` だけを通し、`AWS_*`・`AZURE_*`・`*TOKEN*`・`*SECRET*`・`*KEY*` は除く | 旧 `include_only` / `exclude`（互換のため残るが、新規は `filters`）から移した。`filters` は [公式 PR #34590](https://github.com/openai/codex/pull/34590) で入り、0.146.0 の変更に含まれる（Linux の 0.146.1 でも読み込めた） |
| 同 | `[analytics]` | `enabled = false` | |
| 同 | `[windows]` | Windows の機だけ `sandbox = "elevated"`。ほかの OS では消す | Windows 専用の設定 |
| 除去 | `personality` | 消す | 廃止済みの互換設定で、`friendly` / `pragmatic` はもう何も選ばない |
| 同 | `[features]` の `multi_agent` | 消す（`[features]` が空になれば見出しも消す） | stable で既定が有効（0.179.0 では deprecated の旗）。`features = { multi_agent = true, goals = false }` のように 2 キー以上のインラインテーブルで書かれたものは対象外で、そのまま残る（無害） |

- **管理しないもの**: 上の項目以外（`model`・`[projects]`・`[tui]`・`[mcp_servers]` など）は、どこにあっても一字も変えない。認証（`auth.json`）・履歴・`hooks.json`・`skills/`（Codex は `~/.agents/skills/` も読むので pi と共有する。[PR #10437](https://github.com/openai/codex/pull/10437)）も管理しない。`AGENTS.md` と `rules/` は別に管理する（下の 2 節）。
- **置き換え方**: 管理する項目は、旧世代・今世代の `# chezmoi-managed:start/end` と `:tables:start/end` の中でも外でも（点付きキー・インラインテーブルの書き方でも）取り除き、先頭の管理ブロックとテーブルの管理ブロックに 1 つずつ作り直す。
- **コメント**: 管理の対象外のコメントは消さない（出力の前に、入力と出力で同じ行が同じ数あることを確かめる）。コメントが直上に連なる表は、そのコメントと一緒に動く。取り除く表（管理する表・空になる `[features]`）に付いていたコメントは、次に残す表の前（無ければ末尾）へまとめて移す。マーカーの間のコメントだけは、毎回作り直すので消える。
  旧世代は Codex が書いた表（`[projects]` など）を管理ブロックの中に抱えていたので、それは残して外へ出す。**マーカーの間は毎回作り直す**ので、手で書き換えない（変えたい値は script の `TOP_BLOCK` / `TABLES_BLOCK` を直す）。`shell_environment_policy` 以下は木ごと管理するので、利用者が足した子の表（`set` など）も置き換わる。
- **環境変数の絞り込みの同値**: 公式ソース（[`codex-rs/protocol/src/shell_environment.rs`](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/shell_environment.rs)、2026-12-20 確認）の `populate_env` は、`inherit`（手順 1）→ 既定の除外（手順 2。`ignore_default_excludes` が false のときだけ）→ `exclude`（手順 3）→ `set`（手順 4）→ `include_only`（手順 5）の順に絞る。`filters` の include / exclude がこの `include_only` / `exclude` に入ることは、PR #34590 の説明（旧 2 配列を受け付け続けたまま、キー付きの形を足す）からの推測で、変換コードと実行時の環境変数の観測は**未確認**。
  旧設定から引き継いだ点（**未確認の懸念**）: `inherit = "core"` の後に `PATH`・`HOME`・`USER` だけを残すので、Windows では `SystemRoot`・`ComSpec`・`TEMP` などの core の変数も落ちる（`PATHEXT` は足される）。`HOME`・`USER` は Windows では通常定義されない。ソースの読みからの推測で、実機のコマンドで困った記録は無い。困ったら Windows だけ許可リストを広げる。
- **出典**（2026-12-20 確認）: [Configuration Reference](https://learn.chatgpt.com/docs/config-file/config-reference)（`approval_policy` は `on-request | never | granular`・`untrusted` は unsupported・`personality` は deprecated・`features.multi_agent` は stable で既定が有効・`shell_environment_policy.filters`）、[Agent approvals & security](https://learn.chatgpt.com/docs/agent-approvals-security)（`untrusted` からの移行手順）。
- **変えるとき**: `TOP_BLOCK` / `TABLES_BLOCK` の値と、`test/test_codex_config_modify.py` の `EXPECTED_*`（検査側の仕様。script の定数とは別に持つ）を一緒に直す。
- **壊さない保証**: 出力する前に、(1) 管理する設定が入る (2) 管理の対象外の内容が入力と同じ (3) TOML として読める、を確かめ、満たさなければ非ゼロで止まる（`chezmoi apply` がこのファイルの変換でエラーになる）。入力が壊れた TOML のときも同じ。何度流しても同じ結果で、apply のたびに差分は出ない。
  代償として、壊れた TOML では `chezmoi apply` 全体がこのファイルの変換で止まる（兄弟の `modify_` には、壊れた入力を無変更で返すものもある）。Codex 自身も壊れた TOML では起動しないので、気づける側に倒した。UTF-8 でない入力はトレースバックで止まる。
- **文字コード**: 標準入出力を UTF-8 に固定する（[modify スクリプトの文字コード](agent-config-generation.md#modify-スクリプトの文字コード)）。Windows の出力は改行が CRLF になるが、Codex は読める。
- **検証**（2026-12-20）: `test/test_codex_config_modify.py` が、旧世代の実機の設定（Linux・Windows）の移行・小スコープの全探索（前置きの全部分集合・表 3 個までの全組み合わせ・乱択。管理値・対象外の内容とコメントの保存・冪等性）・実装を壊した版で検査が落ちること・子プロセスの cp932 環境を見る。
  chezmoi が `.codex/config.toml` の `modify_` として扱い、出力が直接実行と一致することは、使い捨ての source / dest で `chezmoi cat` により確認した。Codex 本体は、Linux の 0.146.1 と Windows の 0.179.0 の両方が新設定を読み込めた（`codex features list`）。
  **未実行**: 実機の `chezmoi apply`（人間専用）。Windows の `modify_` を実際の `py -3` で動かすこと。
- **ADR-0037 との関係・撤去条件**: [ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md) は他 CLI の設定生成を撤去した。これはその例外で、利用者が明示的に求めた（[ADR-0031](../adr/0031-evaluate-existing-extensions-first.md) の「自作は明示承認つきの例外」）。
  標準機能の評価: Codex 本体に、設定の一部だけを外から差し込む標準の仕組みは無い（システムの `/etc/codex/config.toml` は root が要り、Windows に同等が無い。プロファイルは `--profile` を付けたときだけ重なる）。維持費: 約 300 行の自己完結の script と、その試験で、追従する上流は Codex の設定項目の廃止・改名。
  **撤去条件**: Codex を使わなくなったとき、または Codex が設定の部分上書きを標準で持ったとき。`home/dot_codex/`・`.chezmoiignore.tmpl` の `.codex` の節・`test/test_codex_config_modify.py`・`test/test_codex_instructions.py`・この節を消す（配備済みの `config.toml`・`AGENTS.md`・`rules/` は残る）。

### AGENTS.md（指示）

`~/.codex/AGENTS.md` は、Codex が起動のたびに最初に読む全体の指示です（[公式](https://learn.chatgpt.com/docs/agent-configuration/agents-md)、2026-12-20 確認。Codex の家に `AGENTS.override.md` があれば、そちらが先に使われる）。Codex は書き込まないので、`modify_` ではなく全体を生成します。

- **内容**: pi と共有する汎用の節（`home/.chezmoitemplates/agent-instructions-common.md`。応答・書式・検証・コミットの規約）と、家の機の節（`agent-instructions-home.md`。`is-work` が false のときだけ。tailnet だけに公開する指示）。pi の AGENTS.md（`agent-instructions-stock.md`）も同じ共通の節を取り込むので、汎用の好みの変更は 1 か所で済む。
- **共有しないもの**: 委譲（`subagent`・`oracle` など）・膠着時の診断・権限の回避の禁止・ハンドオフ札は pi の道具と権限の仕組みを前提にするので、Codex へは出さない。共通の節に pi の道具名（`read`・`toolCall`）が少し混ざるが、読み替えで足りるので、pi の出力を変えないことを優先して残した。
- **pi の出力は不変**: 切り出しの前後で、pi の `AGENTS.md` を 4 通り（Linux・Windows × 家・会社）描画してバイト単位で同一であることを確かめた（2026-12-20）。試験は、共通の節が 1 回だけ、委譲より前に出ることを見る。
- **旧ファイルの置き換え**: 実機の旧版（Linux 約 3 KB・Windows 約 11 KB）は、撤去済みの自作基盤（`agent-workflow` スキル・child-context の印。[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）を前提にしていて、機ごとに内容も食い違っていた。`chezmoi apply` で置き換わり、旧内容は残らない。
- **上限**: Codex は global と project の AGENTS.md を合わせて 32 KiB（`project_doc_max_bytes` の既定）で切る。生成物はそれより十分小さく、試験が上限未満を見る。
- **変えるとき**: 汎用の好みは `agent-instructions-common.md` に書く（pi にも効く）。Codex だけに効かせたい指示は `AGENTS.md.tmpl` に足す。

### rules（実行規則）

`~/.codex/rules/*.rules` は、コマンドごとに許可・確認・禁止を決める規則です（Starlark の `prefix_rule`。[公式](https://learn.chatgpt.com/docs/agent-configuration/rules)、2026-12-20 確認。公式は experimental と明記）。`home/dot_codex/rules/` の 5 ファイル（`git`・`gh`・`docker`・`python`・`text_filters`）を、そのまま配ります（LF・実行権限なし。Windows の checkout が CRLF になって `.rules` が変わらないよう、`.gitattributes` で `eol=lf` に固定した。なお旧設定の Windows 実機の `.rules` は CRLF で、Codex 0.179.0 は読めていた）。

- **`allow` は「サンドボックスの外で承認なしに実行」**: 読み取りだけに見えても、引数で別のコマンドを起動できるものは `allow` にしない。旧設定にあった `rg`（`--pre` で任意のコマンドを起動）と `awk`（`system()`）の許可は外した。読み取りだけなら、規則が無くてもサンドボックスの中でそのまま動く。
- **強めた点**: `git push -f` も禁止にした（旧設定は `--force` と `--force-with-lease` だけで、`-f` は確認止まりだった）。
- **直した点**: `python.rules` の撤去済みのハーネス（Claude Code・Copilot CLI・Gemini CLI）の記述を、pi の権限方針への参照に直した。ほかの規則の判定は変えていない。
- **限界（承知のうえ）**: 規則は先頭一致なので、`git -C <dir> push --force`・`git push origin --force` のように語順が違うものや、`git diff --output=<file>`・`git log --output=<file>` のような引数での書き込み、`docker image prune` など `system prune` 以外の掃除は止められない。それらは承認の方針（`on-request` + `read-only`）と承認の画面が受け持つ。
- **`default.rules` には触らない**: Codex が承認の画面の「次から確認しない」で書く `default.rules` は利用者のものなので、`exact_` を使わず、このリポジトリでも持たない。
- **検証**（2026-12-20）: `test/test_codex_instructions.py` が、(1) 配る規則の一覧（パターンと判定）を固定し、一覧に無い規則・`allow` に足してはいけない命令（`rg`・`awk`・シェル・`uv` など）を検出する、(2) `match` / `not_match` の例を Python で評価し直す、(3) 複数の規則に合うとき最も厳しい判定が勝つことを見る。実機の Codex（Linux の 0.146.1・Windows の 0.179.0）の `execpolicy check` に全ての `match` の例（79 件）を通し、どちらも評価結果と一致することを確認した（試験の外。再現は `codex execpolicy check --rules <file> -- <命令>`）。
- **撤去条件**: Codex を使わなくなったとき、または規則を Codex の標準の設定へ移すとき。`home/dot_codex/` の該当部分・`test/test_codex_instructions.py`・この節を消す。

## agy を pi-subagents から呼ぶ

家の機の pi から、子エージェント `agy-exec` として Antigravity CLI（`agy`）に**読み取り専用の分析**を 1 回だけ頼めます（2026-12-20。利用者の依頼。2 案のうち、薄い変換スクリプトを挟む案を選択）。
pi-subagents（`external-cli`）には、既製のアダプタが `codex-exec`・`claude-code`・`cursor-agent` しか無く、agy 用は無い。汎用の `command` の形（標準入力にプロンプト、標準出力が子の出力）で呼ぶ（pi-subagents 同梱の `docs/agents.md`「Command-runner agents as typed steps」。0.90.0 で確認）。

| 対象 | 置き場（source） | 配る先 |
| --- | --- | --- |
| agent 定義 | `home/dot_pi/agent/agents/agy-exec.md.tmpl` | `~/.pi/agent/agents/agy-exec.md`（`homeDir` を差し込む） |
| 変換スクリプト | `home/dot_config/agents/agy_exec.py` | `~/.config/agents/agy_exec.py` |
| 呼ぶ条件の指示（pi だけ） | `home/.chezmoitemplates/agent-instructions-home-pi.md` | `~/.pi/agent/AGENTS.md` の末尾（家の機の Linux / Windows だけ） |

agent 定義と変換スクリプトは、家の機（`is-work` が `false`）の Linux / Windows だけに配ります（agy を入れる範囲と同じ。会社 PC と macOS は `.chezmoiignore.tmpl` で除外）。呼ぶ条件の指示は除外ではなく、`home/dot_pi/agent/AGENTS.md.tmpl` の中で、同じ範囲（`is-work` でない・`darwin` でない）だけに足します。

**仕組み**: agent 定義は `uv run --no-project --quiet <homeDir>/.config/agents/agy_exec.py` を起動する（検索の MCP と同じ形。`uv` は Linux / Windows とも入っている）。
スクリプトは、標準入力のプロンプトを agy の stream-json 入力 1 行（`{"event":"user","message":{"content":…}}`）に包み、`agy --input-format stream-json --output-format stream-json --no-server --settings <deny>` を呼び、出力の最後の `result` イベントの `response` だけを標準出力へ出す。
agy の `-p` / `--print` は標準入力を読まず、`--print` の直後に別のフラグを置くとそれをプロンプトと取り違える（実測）ので、この変換が要る。

**権限**（実測は agy 1.6.1・Linux。2026-12-20）:

- 非対話の agy は、確認が要る操作（許可も拒否も書いていないもの）を自動拒否する（stderr に `headless mode cannot prompt` と出す）。**作業ツリーの外の読み取りも同じ**で、実測では、その 1 回の拒否で**実行全体が空の出力**になった（終了コード 0）。変換スクリプトはこれを成功にせず、終了コード 1 で止める。
- さらに、書き込み・コマンド・MCP・URL の取得を **explicit deny** にして渡す（`write_file(*)` `command(*)` `mcp(*)` `read_url(*)` `execute_url(*)`、`agentMode` は default）。deny は allow・ask より優先される（公式 [Permissions](https://antigravity.google/docs/permissions/)）ので、agy の既定の mode が将来 `auto` に変わっても、書き込みとコマンドは通らない。
  `--settings` はその実行だけに効き、保存しない（`agy --help`）。受け付ける引数は `--model` と `--effort` だけで、`--dangerously-skip-permissions` や `--mode` などは変換スクリプトが拒否する。
- **実測した拒否**: ファイルの作成・既存ファイルの編集（`edit_file`）・削除（`rm`）・改名（`mv`）・`touch` は、どれも拒否され、ファイルは変わらなかった。作業ツリー内のファイルの読み取りは通った。
- **通る経路（実測）**: ウェブ検索（`search_web`）は deny の対象外で、通る（`example.com` のタイトルも検索経由で取れた）。`read_url` / `execute_url` の deny は、別のツール（ページ取得・ブラウザ）の備えで、**その経路は実測していない**。`mcp(*)` も、MCP サーバーを設定していないので未実測。agent の本文に、検索へ秘密を入れない旨を書いた。
- **作業ツリーの範囲**: agy の「ワークスペース」は cwd で、広いと配下の秘密も読める。変換スクリプトは、cwd が `$HOME` かその親（ルート含む）のときは、agy を起動せずに終了コード 2 で止める。それ以外の広い場所（`~/.ssh` を含む `$HOME` 直下のプロジェクトなど）は防げないので、プロジェクトのディレクトリで呼ぶ。
- **pi の囲い（pib）の外で動く。** `external-cli` は pi 本体の側で起動され、bash の囲い（[pi-sandbox-runner](sandbox/pi-sandbox-runner.md)）を通らず、pi-permission-system の判定も受けない。agy を縛るのは、上の deny と agy 自身の権限だけ。agy は `~/.gemini` の認証を使う。
- **改変から守る**: 変換スクリプトは、deny の唯一の置き場なので、保護パスにした。`.github/CODEOWNERS`・`scripts/ci_policy.py`（無承認の自動統合の対象外）に、変換スクリプトと `test/test_agy_exec.py` を足し、pi-permission-policy の `path_write` で `~/.config/agents/agy_exec.py` への書き込みを拒否した（agent 定義 `agents/` は元から保護パス）。
- **agy の探し方**: 公式インストーラーの既定の置き場所（Linux は `~/.local/bin/agy`、Windows は `%LOCALAPPDATA%\agy\bin\agy.exe`）を先に見て、無ければ PATH を探す。PATH で見つけたものが cwd の中なら捨てる（Windows の `shutil.which` は cwd を先に探しうる。作業ツリーに置かれた偽の `agy.exe` を、囲いの外で動かさない）。

**使い方**: 利用者が「agy」「Antigravity」「Neon」のいずれかを**名指しして**、読み取り専用の別視点（分析・計画・レビュー）を頼んだときだけ、親が `subagent({ agent: "agy-exec", task: "…", async: true })` で呼ぶ（2026-12-22。利用者の依頼: コマンドを覚えず自然文で呼びたい）。
0.91.0 では、親のプロンプトに agent の一覧が載らない（`advertise` の廃止。`docs/agents.md`「Parent discovery」）ので、呼ぶ条件は `home/.chezmoitemplates/agent-instructions-home-pi.md` の指示に書いた。Codex・Gemini と共有する `agent-instructions-home.md` には入れない（pi 固有のツール名が漏れる）。
agent 定義を配る範囲と同じ家の機の Linux / Windows だけに、`AGENTS.md.tmpl` が出す。名指しの無い計画は、従来どおり `planner`（Carbon）へ行く（明示された別視点に `planner` は重ねない）。委譲の禁止・必須の独立監査（`reviewer`）・膠着時の診断（`oracle`）は `agy-exec` で代替しない。
指示は、親に起動前の cwd の確認と、参照先を cwd 配下に限ること（`..` で外へ出ない。外部の資料は共有してよい要約だけを `task` に入れ、満たせなければ起動せず報告）も求める。agy は作業ツリー外の読み取りが 1 回拒否されると実行全体が空になるため（上の権限の節）。
非同期だけで、モデル上書き・steer・resume・ネストは使えない（pi-subagents の `external-cli` の制約）。
**モデルは Neon に固定**した（`agy-exec.md.tmpl` の `args` の `"--model", "gemini-4-neon-high"`。ID は `agy models` の一覧から。2026-12-22 に `gemini-4-neon-{low,medium,high,xhigh}` を確認）。ラインナップが変わって ID が合わなくなったら、`agy models` を見て、この 1 行（と `test/test_agy_exec.py` の `AGY_MODEL`）を直す。
名前ベースの自動解決（`agy models` から最新世代の Neon を選ぶ）は見送った。出力に能力の階層の情報が無く、追随できるのは世代番号・段階名の変更までで、コードネームの改名には追随できない。1 回 約 3.8 秒かかり、deny の唯一の置き場の `agy_exec.py`（保護パス）にコマンド実行を足すことにもなるため、維持費が見合わない。
agy の利用枠（Gemini の週・5 時間の枠）を使い、会話が `~/.gemini/antigravity-cli/` に残る。

**検証**（2026-12-20）:

- `test/test_agy_exec.py`（2026-12-20 に 23 件。2026-12-22 にモデル固定の検査を 1 件足した）: agy の代役の子プロセスで、入出力（日本語・引用符・改行）・deny の内容・権限を緩める引数の拒否・失敗の 4 経路（status 異常・回答が空・result なし・終了コード非 0）・cwd が `$HOME` のときの拒否・agy の探し方（既定の置き場所が先、cwd の中の偽物は捨てる）を確かめる。agent 定義は、実機の chezmoi で `\` や `'` を含む homeDir で描画し、YAML として読み直す。
- `test/test_chezmoi_templates.py`: 除外の行と、実機の chezmoi（`managed`）の結果。Windows の `!` の戻しが、会社の機で除外を打ち消さないことを含む（変異で落ちることを確認）。
- 実機（Linux）: 実際の agy を変換スクリプト経由で呼び、日本語の応答・拒否・読み取りを確認した。さらに pi-subagents の `subagent({ agent: "agy-exec" })`（project agent として置いた同じ定義）で、非同期の run が最後まで走り、回答を受け取った。
- **未確認**: 固定した ID が agy から消えたとき、agy が明示的に失敗するのか、黙って別のモデルへ落ちるのか。指示（自然文での発火）が実機の pi で期待どおり `agy-exec` を呼ぶか（"Neon に〜させて" を親が Neon のときも別の窓への依頼として扱う指示を入れたが、発火の実測はしていない）。
- **未実行**: Windows の実機（`uv run` からの起動・`agy.exe` の探索。`agy.exe` は PATH に無いときだけ `%LOCALAPPDATA%\agy\bin\agy.exe` を見る）。実機の `chezmoi apply` 後に確かめる。

**限界**:

- 読み取り専用だけ（書き込み版は作らない。必要になったら `--mode accept-edits` と、許可するコマンドの範囲を決めて足す）。読み取り専用の分析では、`git diff` なども使えないので、差分はファイルで渡す。
- agy の出力形式（stream-json の `result.status` / `result.response`）は agy 側の仕様で、版が変わると壊れる。壊れたときは、空の回答にせず終了コード 1 と stderr で止まる。
- pi-subagents は `external-cli` の標準出力の**末尾 64 KiB** だけを回答として使う。回答が 64 KiB を超えると先頭が切れる（pi-subagents の `external-cli-runner.js`）。
- workspace や利用者の agy 設定にある MCP サーバー・hook を、agy が**起動する**こと自体を、deny が止めるかは未確認（`mcp(*)` は呼び出しの拒否）。`--settings` が既存の設定を置き換えるか併合するかも未確認のまま。自分の `~/.gemini` の MCP は 0 件。

**維持費と撤去条件**（[ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)。自作の仕組みは最後の手段）:

- 評価した代案: pi-subagents に組み込みアダプタを足してもらう（上流への依頼。時間がかかり、安全の記録の設計も上流のもの）。当面は薄い変換（約 180 行）で足りるので、自作とした。
- 維持費: agy の stream-json の形式変更への追従、`--settings` の権限構文の変更への追従。pi-subagents の `external-cli` の仕様変更（引数・環境変数の扱い）の確認。
- 撤去条件: pi-subagents が agy のアダプタを持ったとき、または agy を使わなくなったとき。`home/dot_pi/agent/agents/agy-exec.md.tmpl`・`home/dot_config/agents/agy_exec.py`・`home/.chezmoitemplates/agent-instructions-home-pi.md` と `AGENTS.md.tmpl` のその include・`.chezmoiignore.tmpl` の該当行・試験（`test/test_agy_exec.py`・`test_chezmoi_templates.py` の該当・`test_pi_stock_config.py` の agy の節の試験）（`test/test_agy_exec.py` と `test_chezmoi_templates.py` の該当）・`scripts/verify.py` の規則・保護パス（`.github/CODEOWNERS`・`scripts/ci_policy.py`・`test/test_ci_policy.py`・pi-permission-policy の `path_write` と `permission_cases.json`）・この節を消す。

## GEMINI.md（指示）

家の機の `~/.gemini/GEMINI.md`（Gemini CLI と agy が読む全体の指示）を、`home/dot_gemini/GEMINI.md.tmpl` から**全体を生成**します（2026-12-20、利用者の明示依頼）。Linux / Windows の家の機だけで、会社 PC と macOS は `.chezmoiignore.tmpl` で `.gemini` ごと除外します（`~/.gemini` は認証 `oauth_creds.json`・履歴・会話と同居するので、`GEMINI.md` 以外は配らない）。

- **内容**: [codex の `AGENTS.md`](#agentsmd指示) と同じ。pi と共有する汎用の節（`home/.chezmoitemplates/agent-instructions-common.md`）と、家の機の節（`agent-instructions-home.md`。`is-work` が false のときだけ）。委譲・膠着時の診断・ハンドオフ札など pi 固有の指示は出さない。約 5.6 KB。
- **agy が読むこと**: 2026-12-20 に実機（agy 1.6.1・Linux）で、旧 `GEMINI.md` の記憶（`train_clock` の 3 行）を、モデルが参照できた（観測。中身の申告はモデル自身のもの）。内蔵の docs（`agy-customizations/docs/rules.md`）は、ディレクトリごとの `GEMINI.md` / `AGENTS.md` の探索と、**1 ファイル 24,000 バイト・全体の常時ルール 20,000 トークン**の上限を書く。`~/.gemini/GEMINI.md` を全体の指示として読むことは、この docs には書かれていない（上の観測だけが根拠）。生成物は上限より十分小さく、試験が 24,000 バイト未満を見る。
- **旧ファイルの置き換え**: Linux の実機の旧版（408 バイト）は、Gemini CLI の `save_memory` が書いた「Gemini Added Memories」（`train_clock` の 3 行。2025-08）だけだった。**`chezmoi apply` で置き換わり、旧内容は残らない**（利用者が了承。2026-12-20）。Windows には `GEMINI.md` が無い。以後、Gemini CLI が記憶を書き足しても、次の `apply` で消える。残したい指示は `agent-instructions-*.md` か `GEMINI.md.tmpl` に書く。
- **変えるとき**: 汎用の好みは `agent-instructions-common.md`（pi・Codex にも効く）。Gemini / agy だけに効かせたい指示は `GEMINI.md.tmpl` に足す。
- **検証**（2026-12-20）: `test/test_gemini_instructions.py`（共通の節が 1 回・家の機の節は家だけ・pi 固有の語が無い・24,000 バイト未満）と、`test/test_chezmoi_templates.py` の実機の chezmoi による配布範囲の試験（Linux / Windows × 家・会社・macOS）。**未実行**: 実機の `chezmoi apply`。
- **撤去条件**: agy と Gemini CLI を使わなくなったとき。`home/dot_gemini/`・`.chezmoiignore.tmpl` の `.gemini` の行・`test/test_gemini_instructions.py`・`scripts/verify.py` の規則・この節を消す。維持費は小さい（共通の節の変更が自動で反映される）。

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
