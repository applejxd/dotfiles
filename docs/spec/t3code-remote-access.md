# T3 Code のリモートアクセス（Windows と WSL・Tailscale）

Windows 版と WSL の T3 Code を、Windows 側の Tailscale Serve だけで tailnet（利用者の Tailscale 網）へ出す。
ポートは固定し、chezmoi がその固定と Serve の公開を整える。UI の設定とペアリングは手動である。

- **ポートの固定は、自宅・会社 PC を問わず入れる**（WSL の `service.env`・Windows の `T3CODE_PORT`）
- **Tailscale Serve は、家の機（`is-work` が false）だけ**である。会社 PC は Tailscale を使わない
- 会社 PC は、Windows 版から WSL のサービスへ `http://127.0.0.1:3776/` で直接つなぐ。WSL backend は使わない（[会社 PC](#会社-pctailscale-なし)）

## T3 Code の設定の入口

T3 Code の設定は、目的ごとに別の文書へ置いている。ここは入口の一覧で、説明は書かず正本へリンクする。

| やりたいこと・困りごと | 見る場所 |
| --- | --- |
| スマホ（iPhone）の T3 Code から自宅 PC に繋ぐ | [ペアリング](#手動で行うもの)の表（Windows 版と WSL で手順が違う）・[構成](#構成) |
| WSL に繋ぐアドレスが `3776` でなく `8443` なのはなぜか。ポートと公開の仕組み | [構成](#構成)（固定ポート `3773` / `3776`、Tailscale Serve `4433` / `8443`） |
| スマホに `The environment credential is invalid.` が出る・繋がらない | [症状と対応](#症状と対応)・[確認](#確認)・[症状から逆引き](troubleshooting.md#症状から探す) |
| chezmoi が何を整えるか（ポート固定・Serve・設定ファイル） | [chezmoi が整えるもの](#chezmoi-が整えるもの)・スクリプトの成果物（[Windows](script-artifacts.md#windows)・[Ubuntu / WSL](script-artifacts.md#ubuntu--wsl)） |
| `~/.t3/userdata/settings.json` の既定（`storageCleanup`・`ghqCloneLayout`・Pi の起動経路など） | [T3 Code サーバー設定の部分マージ](#t3-code-サーバー設定の部分マージ) |
| `~/.t3/userdata/client-settings.json`（Desktop の LaTeX 数式表示） | [T3 Code Desktop クライアント設定の部分マージ](#t3-code-desktop-クライアント設定の部分マージ) |
| 会社 PC（Tailscale なし）で使う | [会社 PC](#会社-pctailscale-なし) |
| Ubuntu 23.10+ の非 WSL Linux でブラウザプレビューが失敗する | [AppArmor 設定](#linux非-wslubuntu-2310の-apparmor-設定) |
| 外出先から WSL に SSH する。WSL の常駐とログオン時自動起動 | [リモートから WSL へ SSH する](platform-wsl.md#リモートから-wsl-へ-ssh-する)・[WSL の永続化とログオン時自動起動](platform-wsl.md#wsl-の永続化とログオン時自動起動) |
| T3 Code の MCP ツールの権限・設定の所有権 | [T3 Code の MCP ツールの権限](agent-config-generation.md#t3-code-の-mcp-ツールの権限) |
| リンク環境（複数ホスト）をまとめて更新する・`fleet-update` が止まる | [運用 FAQ（`fleet-update`）](automation-pipeline.md#運用-faqトラブルシューティングfleet-update) |
| LAN に露出する範囲を知る | [限界](#限界) |

## 構成

iPhone などの端末は、tailnet 経由で Windows の Tailscale Serve に入る。Serve は https のポートごとに、別の T3 Code へ転送する。

```mermaid
flowchart TD
    phone["iPhone / iPad<br/>T3 Code + Tailscale"]
    subgraph win["Windows 11"]
        serve["Tailscale Serve<br/>https / MagicDNS"]
        desktop["T3 Code Desktop<br/>0.0.0.0:3773"]
        subgraph wsl["WSL Ubuntu (mirrored)"]
            server["T3 Code サービス<br/>127.0.0.1:3776"]
        end
    end
    phone -->|"tailnet"| serve
    serve -->|"https 4433"| desktop
    serve -->|"https 8443"| server
```

| 項目 | Windows | WSL |
| --- | --- | --- |
| T3 Code | Desktop（アプリ） | バックグラウンドサービス（`t3 service`） |
| HTTP ポート | `3773` | `3776` |
| 待ち受けるアドレス | `0.0.0.0`（Network access が ON） | `127.0.0.1` |
| tailnet の https | `4433` | `8443` |
| Tailscale | 使う | 使わない（`tailscaled` は止めたまま） |
| T3 Connect | 使わない | 使わない |

- Serve の公開は tailnet だけである。`tailscale funnel` は使わない
- WSL の待ち受けは `127.0.0.1` に限る。LAN には出さない
- **WSL の T3 Code にスマホから繋ぐアドレスが `3776` でなく `8443` なのは、** `3776` が WSL 内の `127.0.0.1` だけで待ち受けるアプリ側のポートで、スマホからは直接届かないためである。`8443` は Windows の Tailscale Serve が tailnet 内だけに TLS 付きで公開する入口で、`https://<Windows の MagicDNS 名>:8443/` を `http://127.0.0.1:3776` へ転送する。`4433` は Windows 版（`3773`）が使うので、WSL 用は `8443` に分けてある
- **Windows 版は LAN からも直接届く。** Network access が ON のため `0.0.0.0:3773` で待ち受ける。守っているのはペアリングコードだけである（[限界](#限界)）
- WSL の `127.0.0.1:3776` は、`.wslconfig` の `networkingMode=mirrored` で Windows から同じアドレスで届く
- **WSL の常駐**: 全 Windows 機で `.wslconfig` の `instanceIdleTimeout=-1` / `vmIdleTimeout=-1` とログオン時自動起動タスク `DotfilesWslAutostart` を設定しているため、Windows ログオン後に既定の WSL ディストロと `t3code.service` が自動で立ち上がり常駐する（[WSL の永続化とログオン時自動起動](platform-wsl.md#wsl-の永続化とログオン時自動起動)）
- Tailscale を WSL 側にも入れると、MTU やトンネルの二重化で通信が不安定になる。Windows 側だけにする（[Tailscale の WSL 2 の文書](https://tailscale.com/docs/install/windows/wsl2)）

## chezmoi が整えるもの

どれも冪等である。ポートの 2 本は全機に入り、Serve は家の機だけに入る。Serve の判定は `is-work`（[Web 検索の配る範囲](web-search.md#配る範囲) と同じ）である。

| 対象 | スクリプト | 内容 | 入る機 |
| --- | --- | --- | --- |
| T3 Code サーバー設定 `~/.t3/userdata/settings.json` | `dot_t3/userdata/modify_private_settings.json.py.tmpl` | 基本セット 4 項目（`storageCleanup` の 5 キー・`sidebarAutoSettleOnMerge`・`ghqCloneLayout`・`linkedEnvironmentsEnabled`）＋ Linux / WSL・Windows の既定 `providerInstances.pi.config.binaryPath` を Linux は `pi-t3`、Windows は `.cmd` を介さない単体 `Programs\pi\current\pi.exe` 絶対パスへ補完 ＋ 会社 Windows の未設定 `backgroundActivity` 定期 I/O 抑制（権限 `0600`） | `~/.t3/userdata` が存在する全機（自宅・会社・全 OS） |
| T3 Code Desktop クライアント設定 `~/.t3/userdata/client-settings.json` | `dot_t3/userdata/modify_private_client-settings.json.py.tmpl` | LaTeX 数式レンダリング `mathRenderingEnabled: true` を部分マージ（権限 `0600`） | `~/.t3/userdata` が存在する Desktop 利用機（Windows / macOS / GUI Linux。WSL・ヘッドレス Linux は未作成時は生成しない） |
| Ubuntu 23.10+ の T3 Code ブラウザ用 AppArmor プロファイル `/etc/apparmor.d/t3-chrome-headless-shell` | `100_linux/run_once_after_121_ubuntu.sh.tmpl` | `kernel.apparmor_restrict_unprivileged_userns = 1` かつ未配置のときに `t3 browser setup` 相当のプロファイルを配置・ロード（既存ファイルは温存） | 新規 Ubuntu 23.10+ マシン |
| WSL の `~/.t3/service.env` | `100_linux/run_after_127_t3code_service_env.sh.tmpl` | `T3CODE_PORT=3776` と `T3CODE_HOST=127.0.0.1` を書く | 全機の WSL |
| Windows のユーザー環境変数 | `300_windows/run_after_353_t3code_port.ps1` | `T3CODE_PORT=3773` を書く | 全機の Windows |
| Windows の Tailscale Serve | `300_windows/run_after_354_t3code_wsl_serve.ps1.tmpl` | https `8443` を `http://127.0.0.1:3776` へ公開する | 家の機だけ |

- **`service.env` は該当のキーだけを書き換える。** ほかの行とコメントは残す。ファイルが無ければ権限 `600` で作る。`~/.t3` が無ければ何もしない
- **`service.env` は、別のファイルを作って置き換える。** 一時ファイルは、同じ場所の本人だけが入れるディレクトリに置く。元の権限を引き継ぎ、symlink なら実体を書き換える
- **処理中に `service.env` が変わったら、書き換えない。** `t3 up` などが書き足した行を消さないためである。警告して終わり、次の `apply` でやり直す。ロックは無いので、読んでから置き換えるまでの短い間は競合しうる
- **WSL のサービスは自動で再起動しない。** 再起動は、実行中のエージェントの処理を止める。反映には `t3 service restart` を手で実行する
- **Serve は、現状を確認できたときだけ設定する。** `tailscale serve status` が失敗するか、壊れた出力を返したら、何も変えずに警告して終わる
- **Serve は、使われている https ポートを上書きしない。** `8443` が別の転送先（TCP の公開を含む）を指していれば、警告して終わる。置き換えるコマンドは警告に出る
- **Serve は、`8443` が funnel で公開されていたら何も変えない。** 同じ転送先でも「設定済み」とは見なさず、警告する
- **Serve の各呼び出しには時間の上限がある。** 現状の確認は 20 秒、設定は 60 秒である。tailnet の HTTPS 証明書が未許可だと、`tailscale serve` は有効化を待ち続けるためである
- **Tailscale が未導入・未ログインなら何もしない。** どの失敗でも `apply` は止めない（警告して 0 で終わる）
- **Windows の `T3CODE_PORT` は、環境が更新された起動元から Windows 版を開いたときに効く。** すでに起動しているシェルやランチャーから開くと、古い環境を引き継ぐ。再ログインすれば確実である
- **`DOTFILES_TAILSCALE_EXE` は試験用の入口である。** Serve のスクリプトが呼ぶ `tailscale.exe` を差し替える（PowerShell は `ProgramFiles` を起動時に上書きするので、それでは差し替えられない）

### T3 Code サーバー設定の部分マージ

`home/dot_t3/userdata/modify_private_settings.json.py.tmpl` が、全ホスト（自宅・会社・全 OS 共通）で揃えたい `~/.t3/userdata/settings.json` の基本セット 4 項目、Linux / WSL・Windows 環境の Pi 起動経路、および会社 Windows 環境の定期 I/O 抑制既定だけを安全に部分マージする。

| キー | 設定値 | 意図 |
| --- | --- | --- |
| `storageCleanup`（下記 5 キーのみ更新） | `worktreeOnDelete: true`、`worktreeOnMerge: true`、`worktreeSettledAfterDays: 0`、`worktreeUnchanged: true`、`worktreeKeepWhen: "uncommitted-changes"` | スレッド削除・マージ・settled 化で不要 worktree を自動掃除する（未コミット変更がある間は保持）。既存 `storageCleanup` 内の他キー（`logsAfterDays`・`browserArtifactsAfterDays` 等）は温存する |
| `sidebarAutoSettleOnMerge` | `true` | `develop` 向け Squash Merge でスレッドが自動的に settled になり、`worktreeSettledAfterDays: 0` が即座に効く前提を保証する |
| `ghqCloneLayout` | `true` | T3 Code からの clone 先を `~/src/<host>/<owner>/<repo>` に統一する |
| `linkedEnvironmentsEnabled` | `true` | 自宅・会社とも複数マシン連携を利用するため全機共通で有効化する |
| `providerInstances.pi.config.binaryPath`（Linux / WSL・Windows のみ・条件付き補完） | Linux: `<homeDir>/.local/bin/pi-t3`、Windows: 実在する `<localAppData>\Programs\pi\current\pi.exe`（単体版未展開機で旧 mise 実体が実在する間は semver 最大の `mise\installs\aqua-earendil-works-pi\<版>\pi.exe`。どちらも不在なら無変更） | 既存の `providerInstances.pi`（`driver == "pi"`）の `binaryPath` が未設定 / `null` / 空 / `"pi"` / `"pi.exe"` / `"pi.cmd"` / `"pi-t3"` / `"pi-t3.cmd"`、または Windows の `<homeDir>\.local\bin\pi-t3.cmd`・旧 `mise\shims\pi*`・旧 `mise\installs\aqua-earendil-works-pi\*` のときだけ補完する。Windows では `.cmd`（`shell: true` の `cmd.exe` 経由起動による子プロセス孤児化・パイプ保持）を避けて実在する `.exe` 実体を直接指定する。利用者が設定した独自絶対パスや他インスタンスは温存する（`providerInstances.pi` エントリ自体がまだ無い初期状態では作成しない） |
| `backgroundActivity`（会社 Windows のみ・未設定時の補完） | `schemaVersion: 1`、`profile: "custom"`、`baseProfile: "balanced"`、`overrides: { automaticGitFetchInterval: 0, providerHealthRefreshInterval: 900000 }` | 会社 Windows の常駐ファイルフック対策として、T3 の機能は何も殺さずに（`battery-saver` のバッテリー駆動時 `vcs-status` 停止は入れない）30 秒おきの裏 `git fetch` を止め、プロバイダヘルスチェックを 15 分間隔へ緩める。`backgroundActivity` / `backgroundActivityProfile` / `automaticGitFetchInterval` / `providerHealthRefreshInterval` のいずれかが既に設定されていれば温存する |

- **適用条件（未導入機を汚さない）**: `home/.chezmoiignore.tmpl` が `stat (joinPath .chezmoi.homeDir ".t3/userdata")` を検査し、`~/.t3/userdata` が存在しない機では `.t3` と `.t3/**` を丸ごと除外する（ファイル単体の除外では空の `.t3/userdata/` が作られてしまうため）。
- **権限の保護**: `settings.json` は秘密系セクションを含みうるため、`modify_private_` 属性を付けて POSIX 環境で `0600` を維持する（権限を広げない）。
- **温存するキー**: `providerInstances` の他インスタンス・利用者が設定した独自 `binaryPath`・`projectSettingsOverrides`・`favorites`・`worktreesDirectory`・`environmentIcon`・秘密系セクション（`cloudSpeechCredentials`・`sourceControlHosts`・`textGenerators`・`usageLimitSources`・`secretProviders`、伏せ字マーカー含む）・`storageCleanup` 内の他キーには一切触れない。
- **壊れた入力への防御**: JSON パース失敗またはルートがオブジェクト以外の場合は、元の内容を無変更でそのまま返す。空/空白入力なら基本セット 4 項目を生成する。`storageCleanup` が非オブジェクトだった場合は安全に dict 化して設定する。
- **再起動不要（設計前提・実機での自動リロードは未確認）**: T3 Code サーバーは `settings.json` を `fs.watch` して自動リロードし、自身の書き込みも毎回ディスクを読み直してマージ＋アトミック書込する設計のため、稼働中の `chezmoi apply` でも再起動不要とする（ただし T3 側の同時書き込みと完全には排他されないため、T3 の設定画面操作と同時に `apply` を走らせないこと）。

### T3 Code Desktop クライアント設定の部分マージ

`home/dot_t3/userdata/modify_private_client-settings.json.py.tmpl` が、T3 Code Desktop（Electron 版: Windows / macOS / GUI Linux）が読み書きする `~/.t3/userdata/client-settings.json`（`ClientSettingsSchema`）に LaTeX 数式レンダリング設定だけを安全に部分マージする（`mathRenderingEnabled` は `ServerSettings` ではなくクライアント設定のため `settings.json` 側に書いても効かない）。

| キー | 設定値 | 意図 |
| --- | --- | --- |
| `mathRenderingEnabled` | `true` | スレッドの送受信メッセージおよび Markdown プレビューで LaTeX 数式（`$…$`・`$$…$$`・`\(…\)`・`\[…\]`・`` ```math ``）の組版表示を有効化する（入力欄は TeX ソースのまま維持） |

- **部分マージにする理由**: Desktop アプリは UI から任意の設定を変更すると `ClientSettings` の全キーを展開したフラット JSON を `client-settings.json` へ書き戻すため、静的ファイルで配ると毎回上書き確認が発生する。`modify_private_` で既存キー（`language`・`fontSize*`・`browserProfiles`・`wordWrap` 等）をすべて温存したまま `mathRenderingEnabled: true` のみを更新する（旧ラッパー形式 `{"settings": {...}}` も保持して更新し、壊れた JSON や非オブジェクトは無変更で素通しする）。
- **適用範囲とクライアント種別の境界**:
  - `~/.t3/userdata` が存在しない未導入機は `.chezmoiignore.tmpl` で `.t3` ごと除外する。さらに Desktop アプリを使わない WSL およびヘッドレス Linux（`is-headless == "true"`）では、ファイル未作成（空入力）のときに空出力を返して不要なファイル作成を行わない。
  - **Web ブラウザ版**（`localStorage["t3code:client-settings:v1"]`）および **モバイルアプリ版**（アプリ内ストレージ `t3code.preferences`）はファイルベースではないため dotfiles 配布の対象外であり、各端末の `Settings → Appearance → Render math` で設定する。
- **反映タイミング**: Desktop アプリは起動時のハイドレーションで `client-settings.json` を読み込むため、`chezmoi apply` 後に Desktop アプリを再起動する（稼働中に UI 設定を操作するとメモリ上のスナップショットで上書きされ得るため、設定操作と同時に `apply` しない）。

### Linux（非 WSL、Ubuntu 23.10+）の AppArmor 設定

Ubuntu 23.10 以降（Ubuntu 24.04 LTS を含む）の非 WSL Linux マシンでは、`kernel.apparmor_restrict_unprivileged_userns = 1` が既定で有効になっており、専用プロファイルが無いと T3 Code の headless browser（`chrome-headless-shell`、`html_preview` やブラウザプレビューで使用）がサンドボックス作成でブロックされる。

- **新規構築機**: `home/.chezmoiscripts/100_linux/run_once_after_121_ubuntu.sh.tmpl` が `kernel.apparmor_restrict_unprivileged_userns = 1` かつ `/etc/apparmor.d` 存在・未配置を検知し、`/etc/apparmor.d/t3-chrome-headless-shell`（`0644`、`root:root`）を配置して `apparmor_parser -r` でロードする（既存ファイルは上書きしない。AppArmor ランタイム無効な Docker コンテナ等では配置のみまたは安全スキップし、`apply` を止めない）。なお、`fontconfig` や `fonts-liberation` 等の追加フォントパッケージはヘッドレス Pi や最小コンテナの cold start へ不要な依存を増やさないため `121_ubuntu` には含めず、フォント導入側（`122_font_cica` 等）に委ねている。
- **既存機・OS アップグレード後・イメージ復元後の初回セットアップ**: 次を 1 回実行する。

```sh
# 制限が有効かどうかを確認する（1 なら対象、ファイル不在や 0 なら対象外）
cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0

# T3 Code 公式コマンドで /etc/apparmor.d/t3-chrome-headless-shell を配置・ロードする
sudo t3 browser setup --base-dir ~/.t3
# sudo の secure_path で t3 が見つからない場合はフルパスを渡す
sudo "$(command -v t3)" browser setup --base-dir ~/.t3
```

- **更新で再発しない理由**: 配置されるプロファイルのパス指定は `/**/tools/chrome-headless-shell/*/*/chrome-headless-shell` のワイルドカード形式になっており、`<baseDir>`・`<platform>`・`<version>` の変化を吸収するため、T3 Code や `chrome-headless-shell` のアップデートでは再実行不要である。
- **漏れ検知**: `safe-update` / `fleet-update` の `check-dest`（`t3-browser-apparmor`）が、Linux かつ `~/.t3` 存在・`apparmor_restrict_unprivileged_userns = 1`・プロファイル不在を `sudo` なしで検知し、**ロールバックを発動させずに** `warning`（advisory）として上記コマンドを案内する。

## 手動で行うもの

chezmoi が触らない設定である。T3 Code が自分で管理するか、秘密を含むためである。

| 作業 | 場所 | 内容 |
| --- | --- | --- |
| WSL backend を切る | Windows 版の `Settings → Sharing & access` | ディストリビューションの選択を解除する。WSL のサービスと T3 home（`~/.t3`）を取り合うのを避ける |
| Network access と Tailscale HTTPS | 同上 | どちらも ON。Tailscale HTTPS のポートは `4433` |
| T3 Connect | 同上 | OFF |
| WSL サービスの再起動 | WSL | `t3 service restart`（`service.env` を変えたあと） |
| ペアリング | 各 T3 Code | 下の表。トークンを含む URL が出るので、利用者が実行する |

Windows 版の設定は `~/.t3/userdata/desktop-settings.json` に保存される（`serverExposureMode`・`tailscaleServeEnabled`・`tailscaleServePort`・`wslDistro`）。
アプリが書くので、chezmoi では管理しない。

| ペアリング | 手順 |
| --- | --- |
| Windows → iPhone | Windows 版の設定画面で、`https://<Windows の MagicDNS 名>:4433/` を使ってリンクを発行する |
| WSL → iPhone | WSL で `t3 pair` を実行し、URL の接続先だけを `https://<Windows の MagicDNS 名>:8443/` に差し替える。`--tailscale` は付けない |
| WSL → Windows 版 | WSL で `t3 pair` を実行し、Windows 版の `Settings → Environments → Add environment` に登録する。接続先は `http://127.0.0.1:3776/` |
| リモート Linux 機とのリンク環境（Tailscale） | SSH forwarding（`http://127.0.0.1:<port>`）ではなく、Tailscale Serve URL（`https://<host>.<tailnet>.ts.net`）でリンクする。トンネル断で `unreachable` にならず、`mise run fleet-update` でも `hosts.toml` なしで自動発見できる（[運用 FAQ](automation-pipeline.md#運用-faqトラブルシューティングfleet-update)） |

## 会社 PC（Tailscale なし）

Tailscale と Serve を使わず、WSL の T3 Code のサービスへ、Windows 版から WSL backend を使わずにつなぐ。

```mermaid
flowchart LR
    desktop["T3 Code Desktop<br/>(Windows)"] -->|"http://127.0.0.1:3776"| server["T3 Code サービス<br/>127.0.0.1:3776<br/>(WSL, mirrored)"]
```

| 手順 | 場所 | 内容 |
| --- | --- | --- |
| 1 | Windows | `chezmoi apply`（`T3CODE_PORT=3773` が入る。`.wslconfig` が変わったときは、`wsl --shutdown` で WSL を止めてから、WSL を起動し直す） |
| 2 | WSL | `curl -fsSL https://t3.codes/install.sh \| sh` → `t3 service install`（`~/.t3` ができる） |
| 3 | WSL | `chezmoi apply`（`service.env` に 3776・`127.0.0.1` が入る。`~/.t3` が無いうちは何もしない） |
| 4 | WSL | `t3 service restart`（実行中のエージェントの処理が止まる） |
| 5 | 下の[確認](#確認) | WSL で `127.0.0.1:3776` だけが、`t3code.service` のプロセスで LISTEN。Windows の `curl.exe` が届く |
| 6 | Windows 版 | WSL backend が OFF か確かめる（`Settings → Sharing & access` で distro の選択を解除）。WSL で `t3 pair` → `Settings → Environments → Add environment` に登録（接続先 `http://127.0.0.1:3776/`）。Windows 版 T3 Code は、更新した環境から起動し直す（古いシェルやランチャーから開くと、`T3CODE_PORT` が古いまま。再ログインで確実） |

- Windows 版の `Network access`・Tailscale HTTPS・T3 Connect は、**OFF であることを確かめる**（`Network access` が ON だと `0.0.0.0:3773` で LAN に出る。[限界](#限界)）。`apply` はこの設定を触らない
- **Tailscale は入らない**: 導入（`309_admin`・`350_tailscale`）は、ユーザー名が `applejxd` の機だけで、`is-work` では判定しない。会社 PC の別のユーザー名では入らない。個人のユーザー名のまま `work = true` で上書きした機は、この判定の対象外である（既存の仕様。この変更では変えない）
- **WSL backend を使わない理由（上流で報告された原因候補）**: [#13738](https://github.com/pingdotgg/t3code/issues/13738)（2026-09-26）によると、WSL backend は NAT モードで distro の IP へ接続する。通信を検査するセキュリティ製品などで、その IP へ Windows から届かない環境では、接続中のまま進まない。その報告の環境では、localhost への転送は届いた
- **前提**: Windows から WSL の `127.0.0.1` に届くこと（mirrored、または NAT の localhost 転送）。届かない環境では、この方式は使えない
- **未確認**: 会社 PC の実機のすべて

## 確認

### 全機（会社 PC を含む）

```powershell
# Windows の PowerShell
curl.exe http://127.0.0.1:3776/            # WSL のサービスに届くこと
Get-NetTCPConnection -State Listen -LocalPort 3773   # Network access が ON なら 0.0.0.0（下の限界を参照）
```

```sh
# WSL
ss -ltnp | grep 3776                       # 1 行だけ。127.0.0.1:3776 で、t3code.service の node
t3 status                                  # Local network が overridden · T3CODE_HOST=127.0.0.1
```

### 家の機だけ（Tailscale Serve）

```powershell
tailscale serve status                     # 4433 → 127.0.0.1:3773、8443 → 127.0.0.1:3776
curl.exe -s -o NUL -w "%{http_code}\n" https://<Windows の MagicDNS 名>:8443/
```

```sh
systemctl is-active tailscaled             # inactive（WSL には Tailscale を入れない）
```

## 症状と対応

| 症状 | 原因 | 対応 |
| --- | --- | --- |
| スマホに `The environment credential is invalid.` が出る | ペアリングコードは、発行したサーバーでしか使えない。別のマシンで `t3 pair` したコードを、別のサーバーのアドレスに入れると無効になる（実機で、別のホストで発行したコードを WSL 用の `8443` のアドレスに入れて起きた） | 繋ぎたいサーバーのマシン上で `t3 pair` を実行し直し、そのコードを使う。WSL の T3 Code なら **WSL 内**で実行し、`--tailscale` は付けない（[ペアリング](#手動で行うもの)） |
| `8443` の警告が出る | 別の転送先が先に `8443` を使っている | `tailscale serve status` で転送先を確かめ、不要なら警告のコマンドで置き換える |
| WSL の URL が 503 | サービスの起動直後 | 数秒後にやり直す。続くなら `~/.t3/userdata/logs/boot-service.log` を見る |
| WSL のポートが変わらない | `service.env` を変えただけで、サービスが古い設定のまま | `t3 service restart` |
| `127.0.0.1:3776` が Windows から届かない | WSL が止まっている、または mirrored でない | `wsl.exe -l -v` と `.wslconfig` を確かめる。常駐・ログオン自動起動は `.wslconfig`（`instanceIdleTimeout=-1` / `vmIdleTimeout=-1`）と `DotfilesWslAutostart` タスク（[WSL の永続化とログオン時自動起動](platform-wsl.md#wsl-の永続化とログオン時自動起動)） |
| WSL backend が `Connecting to WSL` のまま | 上流で報告された原因候補 #13738（[会社 PC](#会社-pctailscale-なし)。この repo の実機では未確認） | WSL backend を切り、`http://127.0.0.1:3776/` を `Add environment` に登録する |
| Windows の認証が通らない | Windows と WSL が同じポートを使い、WSL の localhost 転送と競合した（上流 #16826 の報告） | ポートを分ける（この構成の理由）。WSL backend も切る |
| Ubuntu 23.10+ の非 WSL Linux で `html_preview` やブラウザプレビュー（`chrome-headless-shell`）が失敗する | `kernel.apparmor_restrict_unprivileged_userns = 1` により非特権 userns がブロックされ、`/etc/apparmor.d/t3-chrome-headless-shell` が未配置 | `sudo t3 browser setup --base-dir ~/.t3`（`sudo` で見つからない場合は `sudo "$(command -v t3)" browser setup --base-dir ~/.t3`）を実行する（[AppArmor 設定](#linux非-wslubuntu-2310の-apparmor-設定)） |
| T3 リンク環境がトンネル断で `unreachable` になる／`fleet-update` で `skipped_unresolved` になる | リンク環境を SSH forwarding（ループバック URL）または T3 Connect リレー（`*.t3coderelay.com` 等）のみで登録している | Tailscale Serve URL（`https://<host>.<tailnet>.ts.net`）でリンクし直すか、`hosts.toml` の `[[overrides]]` で補完・無効化する（[運用 FAQ](automation-pipeline.md#運用-faqトラブルシューティングfleet-update)） |

## 限界

- **Windows 版の `3773` は、LAN から直接届く。** 2026-11-25 の実機で、`Get-NetTCPConnection` が `0.0.0.0:3773` の LISTEN を示した。Windows Defender ファイアウォールには、T3 Code（`t3 code (beta).exe`）の受信を許可する Private プロファイルの規則が 2 件あり、ネットワークも Private だった。LAN の端末は、ペアリングコードがあれば `3773` に届く
- **この設定は、その露出を変えない。** Network access と Tailscale HTTPS は T3 Code のアプリの設定で、`apply` は触らない。Network access を切っても Tailscale HTTPS が動くかは未確認である
- **対策の候補**（利用者の判断）: ネットワークを Public にする、規則の対象を Tailscale のアドレスに絞る、Network access を切って動作を確かめる
- **WSL 側は `127.0.0.1` だけである。** LAN へも tailnet へも、Windows の Serve を通らずには届かない

## 判断の理由

- **ポートの固定を会社 PC にも入れる理由**: 会社 PC でも、Windows 版から WSL のサービスへ直接つなぐのに、決まったポートが要る。Windows のデスクトップは既定の 3773 から空きを探すので、WSL のサービスが同じポートだと、認証を取り違える（上流 [#16826](https://github.com/pingdotgg/t3code/issues/16826)）。Serve だけを家の機に残すのは、会社 PC で Tailscale を使わないためである
- **公開の手段**: T3 Code の `t3 pair --tailscale` は、サーバのある機で `tailscale` を呼ぶ。WSL に Tailscale を入れない方針と合わない。Windows 側の `tailscale serve` を使う
- **自作を足さない理由**: 足したのは、既存の chezmoi スクリプトの型（`350_tailscale` と同じ）だけである（[ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)）
- **`service.env` を丸ごと配らない理由**: T3 Code の `t3 up` も、このファイルへ書く。丸ごと配ると、ほかのキーを消す
- **SSH の Serve（50022）との違い**: [WSL の SSH](platform-wsl.md#リモートから-wsl-へ-ssh-する) の Serve は手動のままである。T3 Code の Serve は、利用者の依頼で `apply` のたびに確かめる

## 出典と確認の状況

- **手順の出典**: 利用者が持ち込んだ手順書（ChatGPT の回答を Markdown にしたもの）。実機の確認は含まれない
- **T3 Code の文書**: [背景サービス](https://github.com/pingdotgg/t3code/blob/main/docs/user/background-service.md)と[リモートアクセス](https://github.com/pingdotgg/t3code/blob/main/docs/user/remote-access.md)。2026-11-25 に本文を取得した。`service.env` の書式と、`T3CODE_HOST` が `T3CODE_LAN` に優先することを確認した
- **実機で確かめた**: 2026-11-25、Windows 11 と WSL2（mirrored）の 1 台。WSL が `127.0.0.1:3776` で待ち受け、Windows の `curl.exe` で `4433` と `8443` が 200 だった
- **スクリプトの実行**: Serve のスクリプトは、偽の `tailscale.exe` で 10 経路（空き・空の出力・設定済み・別の転送先・TCP の公開・funnel・状態の取得失敗・壊れた出力・設定の失敗・未ログイン）を、Windows PowerShell 5.1 と pwsh 7 で実行した。実物の `tailscale` では 3 経路（設定済み・競合・未設定）を実行した。時間の上限は、止まらないプロセスで 3 秒の上限が効くことを両方で確かめた（偽の `tailscale.exe` の試験には入れていない）。WSL のスクリプトは、WSL（Ubuntu）で試験を実行した
- **未確認**: iPhone など別の端末からの接続。`chezmoi apply` を通した適用。Windows 版の再起動後に `T3CODE_PORT` が効くこと
