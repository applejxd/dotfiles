# chezmoi スクリプトが作るキャッシュ・状態・一時ファイル

`home/.chezmoiscripts/` のスクリプト（と、それが取り込む `home/.chezmoitemplates/`）が**自分のコードで直接作る**
キャッシュ・状態ファイル・再実行の印・一時ファイル・バックアップの一覧。消すときに何が起きるかを知るための表で、
OS ごとに分けた。スクリプトの順序と役割は [プロジェクト構造](structure.md#自動実行スクリプト) を参照。

## 範囲

- **含める**: スクリプトのコードが直接作るもの。キャッシュを作り直させる・消す操作も、区別して載せる
- **含めない**: winget / Chocolatey / Scoop / apt / Homebrew / mise / npm / uv など、外部ツールが自分で作るキャッシュやダウンロード。
  chezmoi 自身の状態（`scriptState`）。chezmoi が配るだけの通常の管理対象ファイル
- 根拠はスクリプトの読解（2026-10-10）。実機で確かめていない挙動は「未確認」「推測」と書く
- **`run_once_` / `run_onchange_` は chezmoi の状態で再実行が決まる。** ここの「消すと再実行される」は、
  スクリプトの実行条件に依存し、ファイルを消しただけでは走り直さないものがある

## 再実行の印の仕組み

`run_onchange_` のスクリプトは、描画結果が前回と同じなら走らない。失敗しても次の apply で走り直したいもの
（pi の導入 `126` / `226`、`210_osx`）は、
失敗した回に印のファイルを書き直し、スクリプトの描画結果を変える。症状からの手順は
[スクリプトを走らせ直す](troubleshooting-bootstrap.md#スクリプトを走らせ直す)。

- 印は `~/.local/share/dotfiles/retry/` の下に置く（順に `agent-cli-failed` / `osx-failed`）。スクリプトには印の**更新時刻だけ**を埋め込む。中身を埋め込まないのは、
  書き換えられたときにスクリプトへコードが入らないため。実装は `home/.chezmoitemplates/retry-marker.sh.tmpl`
- 成功した回は印に触れないので、その後は走り直さない
- 更新時刻は秒単位で埋め込まれる。前回の印と同じ秒のうちにまた失敗すると描画が変わらず、成功として
  記録されてしまう。そこで、書き直す前の時刻が前回の印の時刻以前なら、更新時刻を前回 + 1 秒に進める
- 印を置けないときは、警告して**スクリプトを非ゼロで終える**。0 で終えると成功として記録され、次の apply
  でも走らないため。置けないのは次のときで、どれも手で片付けるまで毎回止まる
  - 印の場所にディレクトリなどファイル以外がある
  - 親の経路（`~/.local` から `~/.local/share/dotfiles/retry` まで）のどれかが symlink か、ディレクトリでない。
    symlink を追うと別の場所へ書き、既存のファイルを書き潰しうるので、書く前に止める
- 置き場は、pi の囲い（`pib`）の内側から書けない場所にする。印は apply（ホスト）が書くので、
  囲いの内側から書けると印を `~/.bashrc` への symlink に差し替えてホストの apply に書き潰させられる。
  同じ理由で、印は同じディレクトリの一時ファイルから `mv` で差し替え、既存の symlink を追わない。
  囲いの外で動くプロセス（`pib` を通さない `pi`）からは、この置き場でも守れない。
  背景は [記録](../research/chezmoi/rerun-scripts-notes.md)

## 共通（Ubuntu / WSL / macOS）

`000_unix/` と `400_unix/`、取り込まれるテンプレートは Linux と macOS の両方で動く。

| 作るスクリプト | 作られるもの | 種類 | 後始末・消すと |
| --- | --- | --- | --- |
| `retry-marker.sh.tmpl`（`210_osx`・`agent-cli-install.sh.tmpl` 経由の `126` / `226`） | `~/.local/share/dotfiles/retry/{osx-failed,agent-cli-failed}` | 再実行の印（失敗理由を 1 行） | 成功しても自動では消えない。消すと次の apply で 1 回走り直す（[仕組み](#再実行の印の仕組み)。コードからの推測）。印の差し替え用に同じ場所へ一時ファイル `.retry.XXXXXX` を作り、`mv -f` で置き換える（異常終了時に残りうる。推測） |
| `000_unix/run_before_005_python.sh.tmpl` | `~/.local/bin/chezmoi-python3`（実体の Python への symlink） | 状態（`ln -sfn` で毎回張り直す） | 消すと次の apply で張り直す。その前の `modify_` スクリプトが一時的に失敗しうる |
| 同上 | `mktemp` の一時ファイル（uv のインストーラ） | 一時 | uv も Python も無いときだけ。使い終えたら `rm -f`（`trap` なし） |
| `400_unix/run_after_440_authorized_keys.sh.tmpl` | `~/.ssh/`（700）・`~/.ssh/authorized_keys`（600） | 生成物（追記のみ） | 消すと鍵認証が効かなくなる。次の apply（`BW_SESSION` あり）で戻す。[仕様](security.md#ssh-公開鍵の-authorized_keys-への追加) |
| `400_unix/run_after_442_hf_login.sh.tmpl` | `~/.cache/huggingface/token`（と `stored_tokens`。保存先は `HF_TOKEN_PATH` 等で変わる。作るのは `uvx hf auth login`） | 生成物（認証情報。スクリプト自身は書かない） | 消すと未ログインに戻り、次の apply（`BW_SESSION` あり）でログインし直す。[仕様](security.md#hugging-face-のトークンの-login) |
| `modify_json.py.tmpl`（`modify_*.json.py.tmpl` が使う。全 OS） | 一時ディレクトリ内の `pi-mcp-servers.toml`（描画済みの内容） | 一時 | `with tempfile.TemporaryDirectory()` で自動削除 |
| `dot_codex/modify_private_config.toml.py.tmpl`（Linux・Windows の家の機） | `~/.codex/config.toml`（管理する項目だけを置き換え、Codex が書いた表・利用者のキーは温存。POSIX は `0600`。一時ファイルは作らない） | 生成物（`modify_private_` スクリプト） | 家の機（`is-work` が false）の Linux / Windows だけ。会社 PC と macOS は `.chezmoiignore.tmpl` で `.codex` ごと除外。出力が検査に通らないとき（壊れた TOML など）は非ゼロで止まり、ファイルは書き換えない。[仕様](cli-management.md#codex-の設定) |
| `dot_gemini/GEMINI.md.tmpl`（Linux・Windows の家の機） | `~/.gemini/GEMINI.md`（全体を生成。Gemini CLI が書いた記憶の節は、次の apply で消える） | 生成物 | 同じ範囲（家の機の Linux / Windows だけ。`.gemini` ごと除外する）。pi と共有する汎用の節と家の機の節だけ。[仕様](cli-management.md#geminimd指示) |
| `dot_codex/AGENTS.md.tmpl`・`dot_codex/rules/*.rules`（Linux・Windows の家の機） | `~/.codex/AGENTS.md`（全体を生成）・`~/.codex/rules/{git,gh,docker,python,text_filters}.rules`（そのまま配る。`default.rules` は触らない） | 生成物・配布物 | 同じ範囲（家の機の Linux / Windows だけ）。AGENTS.md は pi と共有する汎用の節（`agent-instructions-common.md`）と家の機の節だけ。[仕様](cli-management.md#codex-の設定) |
| `dot_t3/userdata/modify_private_settings.json.py.tmpl`（全 OS） | `~/.t3/userdata/settings.json`（基本セット 4 項目だけを部分マージ。既存キーと秘密系セクションは温存。POSIX は `0600`） | 生成物（`modify_private_` スクリプト。一時ファイルは作らない） | `~/.t3/userdata` がある機（自宅・会社・全 OS）だけ適用。未導入機は `.chezmoiignore.tmpl` で `.t3` ごと除外。T3 サーバーは自動リロードする設計のため再起動不要。[仕様](t3code-remote-access.md#t3-code-サーバー設定の部分マージ) |

## Ubuntu / WSL

| 作るスクリプト | 作られるもの | 種類 | 条件・後始末・消すと |
| --- | --- | --- | --- |
| `100_linux/run_once_after_122_font_cica.sh` | `~/.local/share/fonts/Cica/*.ttf` と、`fc-cache -fv` で更新するフォントキャッシュ | 生成物・キャッシュ（外部コマンドに作らせる） | fontconfig があり Cica が未導入のとき。ダウンロード用の `mktemp -d` は `trap` で削除する。フォントキャッシュは再生成できる |
| `100_linux/run_once_after_120_wsl.sh.tmpl` | `/etc/wsl.conf` と、内容が変わるときの退避 `/etc/wsl.conf.bak.<日時>.<乱数>`。比較用の `mktemp` は `trap` で削除 | 生成物（`sudo install`）・バックアップ | 消すと systemd の有効化などが失われる。退避は世代を消さないので増える（不要なら手で消す） |
| `100_linux/run_once_after_121_ubuntu.sh.tmpl` | `/etc/default/zramswap`・`/etc/sysctl.d/99-zram.conf`・`/etc/default/earlyoom` | 生成物（`sudo tee`） | Raspberry Pi のみ。消すと zram と earlyoom の設定が既定に戻る |
| 同上 | `/etc/apparmor.d/t3-chrome-headless-shell`（権限 `0644`、`root:root`）と配置用の `mktemp` 一時ファイル（配置後に削除、失敗時も削除） | 生成物（`sudo install` + `apparmor_parser -r`）・一時 | `kernel.apparmor_restrict_unprivileged_userns = 1` かつ `/etc/apparmor.d` 存在・未配置の Ubuntu 23.10+ マシンのみ。既存ファイルは上書きしない。AppArmor ランタイム無効環境では即時ロードを飛ばす。戻し方: `sudo apparmor_parser -R /etc/apparmor.d/t3-chrome-headless-shell && sudo rm -f /etc/apparmor.d/t3-chrome-headless-shell`（`run_once_` のため自動再作成はされない。再配置は `sudo t3 browser setup --base-dir ~/.t3`）。[仕様](t3code-remote-access.md#linux非-wslubuntu-2310の-apparmor-設定) |
| `100_linux/run_once_after_123_tailscale.sh.tmpl` | `/usr/share/keyrings/tailscale-archive-keyring.gpg`・`/etc/apt/sources.list.d/tailscale.list` | 生成物（`sudo install`。内容が変わったときだけ更新） | `applejxd` かつ WSL 以外（Raspberry Pi を含む）。消すと apt が tailscale を更新できない |
| `100_linux/run_after_128_home_agent_cli.sh.tmpl` | `mktemp -d` の一時ディレクトリ（インストーラー・出力ログ・agy 用の使い捨ての `HOME`。`trap` で削除）。最終的に作られるのは、agy の `~/.local/bin/agy` と、codex の `~/.local/bin/codex`（symlink）・`~/.codex/packages/standalone/`（本体・版ごと） | 一時・生成物（外部インストーラーに作らせる） | 家の機（`is-work` が false）で、その名前が PATH に無いものだけ（WSL の `/mnt/` 側の shim は数えない）。`run_after_` なので失敗しても毎回再試行。片方の失敗でもう片方は止めない。agy を使い捨ての `HOME` で動かすのは、既存の rc ファイルへ追記されるのを避けるため。消すと次の apply で入れ直す。[仕様](cli-management.md#家の機だけの-ai-cli) |
| `100_linux/run_after_127_t3code_service_env.sh.tmpl` | `~/.t3/service.env`（`T3CODE_PORT`・`T3CODE_HOST` の 2 行だけ。ほかの行は残す）と、書き換え用の `mktemp` の一時ファイル（`trap` で削除） | 生成物（無いときは権限 600 で作る） | WSL で、`~/.t3` があるとき（自宅・会社 PC を問わない）。消すと次の apply で 2 行を書き直す。サービスは再起動しない。[仕様](t3code-remote-access.md#chezmoi-が整えるもの) |
| `100_linux/110_native/run_once_after_111_microsoft.sh.tmpl` | `/usr/share/keyrings/microsoft.gpg`・`/etc/apt/sources.list.d/vscode.list` | 生成物 | Raspberry Pi 以外。`vscode.sources` があるときは `vscode.list` を作らない |

## macOS

共通の表のほかに、`200_mac/` が直接作るものは次だけ。

| 作るスクリプト | 作られるもの | 種類 | 条件・後始末 |
| --- | --- | --- | --- |
| `200_mac/run_once_after_210_osx.sh.tmpl` | `~/.iterm2_shell_integration.zsh` | 生成物（公式インストーラを `curl \| bash` で実行して作らせる） | 未存在のときだけ。残る。`run_once_` なので消しても自動では戻らない。インストーラの挙動は未確認 |

`sudo-keepalive.sh.tmpl`（macOS の `205` / `210` / `250`、Linux の `111` / `120` / `121` / `123` / `125`）はファイルを作らず、バックグラウンドのサブシェルで `sudo` を延命し、
`trap EXIT` で止める。

## Windows

| 作るスクリプト | 作られるもの | 種類 | 条件・後始末・消すと |
| --- | --- | --- | --- |
| `300_windows/run_after_348_authorized_keys.ps1.tmpl` | `%ProgramData%\dotfiles\admin-authorized-keys.fp` | 状態（処理済みの鍵の指紋を追記。Users は読み取りのみ） | 管理者グループの利用者のとき。残る。消すと次の apply で UAC を出し、`administrators_authorized_keys` へ再同期する（`DOTFILES_RESYNC_ADMIN_KEY=1` でも強制）。[仕様](security.md#ssh-公開鍵の-authorized_keys-への追加) |
| 同上 | `%ProgramData%\ssh\administrators_authorized_keys`・`~\.ssh\authorized_keys` | 生成物（追記のみ） | 消すと鍵認証が効かなくなる。指紋の記録が残っていると管理者側は再作成されないので、記録とあわせて消す |
| 同上・`310_packages/run_once_before_309_admin.ps1.tmpl` | `%TEMP%\chezmoi-348-<guid>.log`・`%TEMP%\chezmoi-309-<guid>.log` | 一時（昇格した子のログ） | 昇格するときだけ。`finally` で削除 |
| `300_windows/run_once_after_330_font.ps1` | `~\RictyDiminished-for-Powerline.ttf`・`~\Cica.zip`・`~\Cica\` | 一時（ダウンロードと展開先） | フォントが未導入のとき。使い終えたら削除。途中で失敗すると残りうる（`Remove-Item` が末尾にあるため。推測） |
| `300_windows/310_packages/run_once_after_315_keypirinha_extensions.ps1` | `%APPDATA%\Keypirinha\InstalledPackages\*.keypirinha-package.download` と、成果の `*.keypirinha-package` | 一時・生成物 | 未導入のものだけ。`.download` は `Move-Item` で本体へ置き、`finally` で削除。既存ファイルは上書きしない |
| `300_windows/310_packages/run_after_316_home_agent_cli.ps1.tmpl` | `%TEMP%\{agy,codex}-install-<PID>.ps1`（公式インストーラー。`finally` で削除）。インストーラーは agy の `%LOCALAPPDATA%\agy\bin\agy.exe`・`%LOCALAPPDATA%\antigravity\staging\`と、codex の `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\`（junction）・`~\.codex\packages\standalone\` を作る。User PATH に両方の配置先を追記する（agy には `--skip-path --skip-aliases` を渡し、インストーラー側の PATH 追記と別名の掃除は止める） | 一時・生成物・状態（レジストリの User PATH） | 家の機（`is-work` が false）のみ。`.exe` が既定の場所にある間は、PATH の保証だけを毎回行う（既にあれば書かない）。[仕様](cli-management.md#家の機だけの-ai-cli) |
| `300_windows/run_after_345_powershell_profile.ps1.tmpl` | `MyDocuments` の実体の下の `PowerShell\profile.ps1`・`WindowsPowerShell\profile.ps1` | 生成物（OneDrive の既知フォルダー移動時だけ置く、BOM 付きのローダー） | 内容が違うときだけ上書き |
| `300_windows/run_after_352_hf_login.ps1.tmpl` | `~\.cache\huggingface\token`（と `stored_tokens`。保存先は `HF_TOKEN_PATH` 等で変わる。作るのは `uvx hf auth login`） | 生成物（認証情報。スクリプト自身は書かない） | 消すと未ログインに戻り、次の apply（`BW_SESSION` あり）でログインし直す。実トークンでの動作は未検証。[仕様](security.md#hugging-face-のトークンの-login) |
| `300_windows/run_after_353_t3code_port.ps1` | ユーザー環境変数 `T3CODE_PORT=3773`（レジストリの `HKCU:\Environment`） | 状態（違うときだけ書く） | 自宅・会社 PC を問わない。消すと次の apply で戻す。Windows 版 T3 Code の次の起動から効く。[仕様](t3code-remote-access.md#chezmoi-が整えるもの) |
| `300_windows/run_after_354_t3code_wsl_serve.ps1.tmpl` | Tailscale の Serve の設定（https 8443 → `http://127.0.0.1:3776`）。ファイルは作らず、Tailscale の状態に保存される | 状態（`tailscale serve --bg`） | 家の機（`is-work` が false）のみ。使われている 8443 は上書きしない。Tailscale の再導入・`serve reset` で消え、次の apply で戻す。[仕様](t3code-remote-access.md#chezmoi-が整えるもの) |
| `300_windows/run_after_355_wsl_autostart.ps1` | Windows タスクスケジューラのタスク `DotfilesWslAutostart`（ユーザーログオン 15 秒後に `conhost.exe --headless wsl.exe -- true`）。ファイルは作らない | 状態（スケジュールタスク、`Interactive` / `Limited`） | 全 Windows 機。`wsl.exe` 不在・ディストロ 0 件・確認失敗時は登録せず警告のみ。戻し方: `Unregister-ScheduledTask -TaskName DotfilesWslAutostart -Confirm:$false`（次の apply で再登録される）。[仕様](platform-wsl.md#wsl-の永続化とログオン時自動起動) |

`320_regkey/` と `331_power`（毎回走る `run_after_`）はレジストリと `powercfg` の設定だけで、ファイルを作らない。

## 消す側（既存のキャッシュ・残骸を削除する）

| OS | スクリプト | 消すもの | 消すとどうなるか |
| --- | --- | --- | --- |
| Linux・macOS | `000_unix/run_onchange_after_020_zinit_completions.sh` | `${ZDOTDIR:-$HOME}/.zcompdump` と `.zcompdump.*`・`.zcompdump-*`（補完のダンプ。キャッシュ） | 次回のシェル起動で `compinit` が作り直す |
| Linux・macOS | 同上 | `~/.zinit/completions/` のうち ohmyzsh 由来の symlink | zinit が自動導入した補完リンクが消える |
| Linux | `100_linux/run_once_after_121_ubuntu.sh.tmpl` | `/etc/apt/sources.list.d/vscode.list`（`vscode.sources` と重複するとき） | apt の重複警告が消える |
| Linux | 同上 | `$HOME` 直下の `デスクトップ` `ダウンロード` `テンプレート` `公開` `ドキュメント` `ミュージック` `ピクチャ` `ビデオ`（**空のときだけ** `rmdir`） | `xdg-user-dirs-update` が英語名を作った直後に、日本語名の空フォルダを消す。中身があれば警告を出して残す |
| Windows | `300_windows/run_once_after_344_cleanup_agents_pycache.ps1` | `~\.config\agents\__pycache__` | 古い pyc が消える。Python が再生成する |

## modify_ スクリプトの一時ファイル

`modify_*.json.py.tmpl` は `modify_json.py.tmpl` を共有し、一時ディレクトリを自動で消す（共通の表を参照）。
このとき `scripts/agents/generate.py` を子プロセスで起動する。`-B`（`.pyc` を書かない）を付けていないので、
`scripts/agents/` に `__pycache__` ができる可能性がある（推測。`.gitignore` で git の管理外）。

## 確かめていないこと

- `retry-marker.sh.tmpl` の印を消したときの再実行は、コードからの推測で、実機では確かめていない
- Windows の指紋の記録（`.fp`）を消したときの挙動は、昇格なしの試験でだけ確かめた
- `is-raspi`・`powershell/profile-loader.ps1`・Keypirinha の `modify_*.ini` は精読していない（検索では該当なし）
