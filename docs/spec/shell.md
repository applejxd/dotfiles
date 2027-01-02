# シェル

シェルの起動契約、マシン固有設定の置き場、zsh の起動高速化とプラグイン（zinit・fzf）、PowerShell プロファイルの仕様。全体の構成は [プロジェクト構造](structure.md)。

## 目次

| 領域 | 節 |
| --- | --- |
| 共通契約・pi 起動 | [シェルの起動契約](#シェルの起動契約) / [pi の特殊な起動 drypi と superpi](#pi-の特殊な起動-drypi-と-superpi) / [T3 Code の入口 pi-t3](#t3-code-から起動する-pi-の入口-pi-t3) |
| マシン固有設定 | [マシン固有の設定の置き場](#マシン固有の設定の置き場) |
| zsh・Unix | [zsh の起動時間](#zsh-の起動時間) / [シェルプラグインの取得](#シェルプラグインの取得) / [zinit の遅延読み込みの順序](#zinit-の遅延読み込みの順序) / [fzf の関数](#fzf-の関数) |
| Windows PowerShell | [bash/zsh と PowerShell の対応](#bashzsh-と-powershell-の対応) / [PowerShell プロファイル](#powershellプロファイル) |

## シェルの起動契約

シェルの主な利用者は AI エージェントである。エージェントは、シェルを非対話・非 TTY で起動する
（zsh なら `.zshenv` だけが読まれる）。そのため、どのファイルが
どの起動形態で読まれるかを次のとおり固定する。

| ファイル | 読まれる起動 | 置いてよいもの |
| --- | --- | --- |
| `.zshenv` | 全 zsh（対話・非対話を問わない） | PATH と環境変数だけ（例外は表の下） |
| `.bash_profile` | login bash（非対話の login を含む。`bash -lc` など） | PATH と環境変数だけ |
| `~/.config/shell/shellenv.sh` | `.zshenv` と `.bash_profile` から読まれる（素の `bash -c` や非 login の bash は読まない） | PATH と環境変数だけ |
| `.bashrc` のガード前 | 対話 bash と、`.bash_profile` から読まれる login bash（素の `bash -c` は読まない） | `mise activate` と ROS の `setup.bash`（PATH のため） |
| `.zshrc`（先頭の `[[ -o interactive ]] \|\| return 0` の後）、`.bashrc` のガード後、`shellrc.sh` | 対話シェル | alias・関数・キー設定・補完・プラグイン・出力 |
| `~/.local/bin/pi-t3` | T3 Code が pi を起動するとき（login シェルを通らない非対話の bash。Linux / WSL のみ） | `shellenv.sh` 読込・`PIB_SANDBOX` 正規化（既定 OFF、ホスト Opt-In 台帳 `~/.config/pi-sandbox/opt-in-repos.txt` または明示指定で ON、ON 時のみ `.pi` 検証）・実体 `node` での `pi` 起動。[詳細](#t3-code-から起動する-pi-の入口-pi-t3) |

`.zshenv` には環境変数のほかに例外が 1 つある。リポジトリ内にいる間 `TMPDIR` を
そのリポジトリの `.tmp` に向けるため、関数を 1 つ定義して `mkdir -p` を実行する
（出力はしない）。`TMPDIR` が既に `<repo>/.tmp/s/` の配下（pi のセッションの置き場。
CHG-0042）のときは、そのまま維持する（子の zsh が戻さない。試験は
`test_zshenv_tmpdir.py`）。`.tmp` が書き込めない、または自分の所有でない
（他のユーザーが先に作った）ときは、向けずに元の `TMPDIR` を保つ。 Windows の PowerShell は、`TEMP` / `TMP` で同じことをする（[リポジトリごとの TEMP](#仕組みと制約)）。継承した `TMPDIR` が
`<repo>/.tmp/s/` の配下のときは、親の pi が決めた値として、所有者を見ずに維持する。

`shellenv.sh` は mise の shims（`${MISE_DATA_DIR:-~/.local/share/mise}/shims`）を、
存在するときだけ PATH の先頭へ 1 回置く（継承した PATH に既にあれば先頭へ移す。venv の
`bin` が PATH にあればその直後）。非対話でも cwd の `mise.toml` の版で解決される。
版の再現性が要る操作（lint・ビルドなど）は shim ではなく `mise exec` を使う。
実測は[調査記録](../research/shell/mise-shims-resolution.md)。

WSL では `shellenv.sh` が `wslenv.sh` を読み、Windows 側のディレクトリ（`Windows` /
`System32`、PowerShell 5.1、PowerShell 7（`C:\Program Files\PowerShell\7` があるとき
だけ）、システム全体に入れた VS Code、Java）を PATH の先頭へ足す。ユーザー別に入れた
VS Code の `bin`（ユーザーが書き込める場所）は、Linux 側のコマンドを隠さないよう、
`shellenv.sh` が PATH の最後へ 1 つだけ置く（継承した PATH に先頭のものがあれば、除いてから）。`/etc/wsl.conf` の
`appendWindowsPath=false` で Windows の PATH は引き継がないため、`pwsh.exe` なども
ここで足したものしか名前で呼べない。入れ子のシェルで読み直しても重複しないよう、
PATH と `LD_LIBRARY_PATH`（`/usr/lib/wsl/lib`）は既にあれば足さない。足すための
補助関数は読み終えたら `unset -f` で消す（方針 1）。`DISPLAY` は WSLg か SSH の X11 転送が
決める（`wslenv.sh` は補わない）。VcXsrv を使うときは、`userenv.sh` に `DISPLAY` を自分で書く
（認証なしの TCP の X11 になるので、VcXsrv 側でアクセス制御を有効にする）。

`.zshrc` の冒頭は `/etc/zsh/zshrc` の読み込みも含む（`.zshenv` の `no_global_rcs`
で自動では読まれないため、対話のときだけ読む）。

方針:

1. 非対話でも読まれる起動ファイル（表の `.zshenv` / `.bash_profile` /
   `shellenv.sh`、`.bashrc` のガード前）には alias・関数・出力・キー設定を置かない
   （`TMPDIR` の例外を除く）。
2. 対話判定は zsh の `[[ -o interactive ]]`、bash の `$-` で行う。TTY の有無は
   表示用の補助にとどめ、環境変数を並べて「人間か」を推測する判定は採らない。
3. 標準コマンドの意味を変える alias（`cat=bat`、`ls=eza`、`diff=colordiff`、
   `vi` / `vim` / `agent` など）は対話 rc（`shellrc.sh`）だけに置く。
4. 呼び出し元が明示した `LC_ALL` / `LANG` / `EDITOR` / `VISUAL` は上書きしない。
   未設定のときだけ既定値を決める。自動実行は入力待ちで止まらないようにするが、
   `EDITOR=true` のように成功を偽装する値は採らない。
5. 関数内の失敗は `exit` ではなく `return` で抜ける（`ccd` / `jcd` / `cdf`）。
   `zpack` は既存の出力先を上書きせず、一時ファイル経由で成功したときだけ移す。
6. 大きい関数は `~/.config/shell/functions/` に分け、`shellrc.sh` の末尾で読み込む
   （`archive.sh`: `extract` / `zpack` / `zunpack`、`cpp.sh`: `runcpp`、`pi.sh`: `drypi` / `superpi`。
   `pi.sh` は、外部の `pi`（alias・関数ではない実行ファイル）が PATH にある機だけ定義する）。
   テンプレート機能が要らないので素の `.sh` にし、pre-commit の shellcheck を効かせる。
   読み込み元が `shellrc.sh` だけなので、対話シェル専用であることは変わらない。
   小さい関数は `shellrc.sh` に残す。zsh の `autoload` は bash で使えないので採らない。

Nix 化・`rm` の alias 差し替え・環境変数の列挙による人間判定は採らない（検討した記事との比較は [記録](../research/shell/structure-shell-notes.md)）。

検査は `test/test_shell_startup.py`（非対話 zsh / login bash の alias・環境変数・
出力、`.zshrc` の早期 return、`shellenv.sh` 単体、`functions/` の読み込み、`zpack`、
`runcpp`、`drypi`・`superpi`、`pi-t3`）。一時 HOME に描画結果を
置いて実行し、zinit・mise・fzf・ネットワークは使わない。実機の対話シェルの
起動（プロンプトまで）は検査しない。

## pi の特殊な起動 drypi と superpi

2026-11-20。外部の `pi`（alias・関数ではない実行ファイル）が PATH にある機だけ、対話シェルに 2 つの関数を定義する（`functions/pi.sh`。bash・zsh。Windows の PowerShell にも同名の関数がある: [対応表](#bashzsh-と-powershell-の対応)。`superpi` は Windows の `sudo`）。引数は pi へそのまま渡す。

| 名前 | 中身 |
| --- | --- |
| `drypi` | 起動した場所のまま、`pi --no-extensions --no-skills --no-prompt-templates --no-context-files --no-approve` を呼ぶ |
| `superpi` | `drypi` と同じ一覧に `--no-session --offline` を足し、`cd /` したサブシェルから `sudo env HOME=… PATH=… PI_CODING_AGENT_DIR=… pi …` で root として呼ぶ |

- **由来（dry mode）**: 2026-11-19（UTC）の @skirano のツイート（`https://x.com/skirano/status/2123524161192743060`。取得は 2026-11-20）。「サブエージェントのモデルは、モデルの上に載るものを全部切った dry mode で動かすと、速く効率よく動く」。添付の画像は、Codex の `codex exec -m <モデル> -s workspace-write -C <dir> -c 'mcp_servers={}' --disable plugins --disable apps … --disable browser_use … --disable skill_search … -- -`（標準入力から依頼を読む非対話の実行）。ツイートの主張（速く効率的になる）は未検証。
- **Codex から pi への対応**:

  | Codex | pi |
  | --- | --- |
  | `-c 'mcp_servers={}'`・`--disable plugins`・`apps`・`browser_use`・`computer_use`・`image_generation` など | `--no-extensions`（組み込みの MCP・`tool_search`・`codemode`、設定した package 由来の拡張も切る。`--no-mcp` はこれに含まれるので足さない） |
  | `--disable skill_search`・`skill_mcp_dependency_install` | `--no-skills` |
  | （対応なし） | `--no-prompt-templates`・`--no-context-files`（`AGENTS.md`・`CLAUDE.md`）・`--no-approve`（信頼の対象になる、プロジェクトの `.pi/` の設定・拡張・MCP を無視する。ただし、起動時の `sessionDir` の先読みは残る。出典は pi 1.5.2 同梱の `docs/security.md`） |
  | `-C <dir>` | 付けない（起動した場所のまま。利用者の指定） |
  | `-m <モデル>` | 付けない（既定のモデル。`drypi --model …` で指定できる） |
  | `-s workspace-write`（囲い） | 付けない（利用者の判断。下の注意） |
  | `exec … -- -`（非対話・標準入力） | 対話が既定。`drypi -p "依頼"` や、標準入力を渡す `drypi -p` で非対話にできる |

  残るもの: pi の既定のシステムプロンプト、ユーザー設定（`settings.json`。既定のモデル・`defaultTools`・テーマなど）、agent ディレクトリの `SYSTEM.md`・`APPEND_SYSTEM.md`（あれば。この機には無い）、組み込みの道具（read・bash・edit・write。設定の `defaultTools` で足した grep・find・ls は残るはずだが、未確認）。明示した `-e`・`--skill`・`--prompt-template` は、停止のフラグがあっても読み込まれる。
- **注意（権限の方針も囲いも効かない）**: 拡張を切るので、権限の拡張（`pi-permission-system`）の deny・ask が効かない（`.env` や鍵のパス・危険なコマンドの拒否も無い）。囲い（`pib`）も通さない（2026-11-20 の利用者の判断。`pib` 経由にする案もあったが、素の `pi` を選んだ）。囲いが要るときは `pib --no-extensions …` を直接使う。
- **`superpi` の注意**: root で、権限の方針も囲いも無く動く。
  - `cd /` はサブシェルの中だけで、呼んだシェルの作業ディレクトリは変わらない。
  - `HOME` と `PI_CODING_AGENT_DIR`（設定済みならそれ、無ければ `~/.pi/agent`）は、利用者のものを渡す（認証・設定を共有するため）。**root が `~/.pi/agent` に root 所有のファイルを作ると、あとで通常の pi が書けなくなる**。そのため、セッションを保存せず（`--no-session`）、起動時の自動の通信もしない（`--offline`）。認証の更新などで、root 所有のファイルが残りうる。直すには `sudo chown -R "$USER" ~/.pi/agent`。
  - sudo が落とす環境変数（プロキシ・`AWS_PROFILE` など）は渡さない。渡すのは `HOME`・`PATH`・`PI_CODING_AGENT_DIR` だけ（`TERM` は sudo が保つ）。必要なら `functions/pi.sh` の `env` に足す。
  - `PATH` を丸ごと root へ渡す（利用者の例と同じ。sudo の `secure_path` は使わない）。利用者が書き込める場所の実行ファイルを、root が実行しうる。**これは利用者の判断で変えない**（2026-11-22。`superpi` はシステム全体の更新・不具合対応を制限なしで行う用途で、固定の PATH にすると mise の node を使う pi が起動しない。この機で、固定の PATH では `node`・`rg`・`fd`・`uv` が見つからないことを確かめた）。
  - pi の実体は、外部の実行ファイルの絶対パス（bash は `type -P pi`、zsh は `whence -p pi`）。相対の `PATH` 要素で見つかったときは、`cd /` する前の作業ディレクトリで絶対にする。alias・関数の `pi` は使わない。`$HOME/.local/bin/pi` に固定しない（この機には無く、`~/.pi/agent/bin/pi` と `~/bin/pi` がある）。
  - sudo が無ければ `superpi: sudo が無い`、読み込んだあとで PATH から pi が消えたら `superpi: pi の実行ファイルが PATH に無い` と出して、sudo の前に失敗する。
- **ADR-0037 との関係**: 撤去したのは、pi 以外の CLI の起動関数と `agent` の別名。pi を起動する別名は対象外（`test_shellrc_defines_no_agent_alias_or_copilot_function` は、そのまま通る）。
- **既存の評価（ADR-0031）**: pi の標準のフラグだけで足りる。自作は関数 2 つ（約 20 行）で、拡張・package は足さない。pi 1.5.2 の `pi --help` と docs に、一括で切る profile のようなフラグは無い（2026-11-20 に確認）。あれば置き換える。
- **変え方**: 切る範囲は `_PI_DRY_ARGS`（`drypi` も `superpi` も共有）。試験は `test/test_shell_startup.py`（偽の `pi`・`sudo` を PATH に置いて、渡す引数・作業ディレクトリ・環境変数を、bash と zsh で確かめる。偽の sudo は環境を捨てるので、`HOME`・`PATH`・エージェントの置き場を明示して渡さないと、pi に届かない）。**未検証**: 実機の `sudo` と、実際の pi の起動（`--no-extensions` で、設定の package・権限の拡張・MCP が本当に読まれないこと）。

## T3 Code から起動する pi の入口 pi-t3

2026-11-22。T3 Code（WSL 内のサーバ）が起動する pi には、`userenv.sh` の変数（`HF_HOME` など）が届かない。そのため `~/.local/bin/pi-t3`（Linux / WSL のみ。`home/dot_local/bin/executable_pi-t3`）を足した。`shellenv.sh`（`wslenv.sh`・`userenv.sh` を含む）を読み、`PIB_SANDBOX` の正規化（既定 OFF、ホスト Opt-In 台帳 `~/.config/pi-sandbox/opt-in-repos.txt` 一致または明示指定時のみ ON としてプロジェクト `.pi` 設定の安全検証を実施）を通したうえで `pi` を `exec` する wrapper で、決めた理由と選ばなかった案は [ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)（旧 ADR-0042 を統合）。

- **原因**（t3code 側の調べ。この repo では未確認）: Windows のデスクトップは `wsl.exe --exec env PATH=… <t3> --bootstrap-fd 0` で WSL のサーバを起動し、login シェルを通らない。サーバが起動時に 1 回だけ `$SHELL -ilc` から取り込むのは `PATH`・`__MISE_DIFF`・`JAVA_HOME` だけ。Pi の起動・状態確認・text generation は、binary path（既定は `pi`）をシェルを介さず直接起動する。上の契約表のどの入口も通らないので、`shellenv.sh` が作る環境（`LC_ALL`・`LD_LIBRARY_PATH`・条件つきの `AWS_REGION`・`userenv.sh` の変数）が pi に届かない。
  出典（2026-11-22 取得）: [pingdotgg/t3code#16703](https://github.com/pingdotgg/t3code/issues/16703)（Open。WSL のサーバに、シェルのプロファイルで export した `NODE_EXTRA_CA_CERTS` が届かない、という報告。同じ原因）、[#12494](https://github.com/pingdotgg/t3code/pull/12494)（Closed。login シェルの全環境を取り込む案）。メンテナの見解と、直った版は未確認。
- **中身**: `#!/bin/bash -p`。`[ -r shellenv.sh ] && . shellenv.sh >&2 </dev/null` のあと、`PIB_SANDBOX` を次の優先順位で正規化する: (1) 明示 OFF（`0` / `off` / `false`）は常に `PIB_SANDBOX=off`（緊急退避口）、(2) 明示 ON（`1` / `on` / `true`）は常に `PIB_SANDBOX=1`、`offline` は `PIB_SANDBOX=offline`、(3) 未指定（空）のときはホスト非 Git Opt-In 台帳 `~/.config/pi-sandbox/opt-in-repos.txt`（1 行 1 絶対パス・`#` コメント/空行無視・`/` と `$HOME` 自身は無視）が存在する場合に限り、現在ディレクトリおよび Git 本体リポジトリルート（`git rev-parse --git-common-dir` / `--show-toplevel`）を `realpath` 照合して一致したときだけ `PIB_SANDBOX=1` とし、未一致・台帳不在・エラー時は従来の既定 `off`（他リポジトリ・定期ジョブへの副作用ゼロ）、(4) 未知の値は stderr に出して終了コード `2`（fail-closed）。囲い有効時（`PIB_SANDBOX != off`）のみ `cwd` から親方向（`$HOME` 未満）の `.pi/settings.json`・`.pi/extensions/`・`.pi/extensions/pi-permission-system/config{.local,}.json`・`.pi/mcp.json` 等を検証（symlink・`.pi/packages`・`.pi/settings.json` 禁止 8 キー・`authorizerChain`・`shellTools` 等は常に拒否し、非 symlink のプロジェクト `.pi/extensions/` と非 `mcp` 面 `allow`、およびコマンド/環境変数参照を含む `.pi/mcp.json` は `trust.json` および正規 Git worktree 信頼継承で信頼済みのプロジェクトのみ許可、非実行 HTTP/HTTPS `url` / override のみの `.pi/mcp.json` は無条件許可。[詳細](sandbox/pi-sandbox-runner.md#仕組み)）してから、公式マネージドインストールの pi（`${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/install/current-version` + `releases/<ver>/node_modules/.bin/pi`）があれば `$HOME` 基準で解決した実体 `node`（`pi-node` → `(cd "$HOME" && MISE_OFFLINE=1 mise which node)` → `installs/node/{global,latest}/bin/node`、WSL の `/mnt/*` と `*/mise/shims/*` は除外）で直接 `exec` し、失敗時のみ従来の `exec pi "$@"` にフォールバックする。
  - **脱 `mise/shims/node` と子プロセス互換の両立**: `shellenv.sh` が `PATH` 先頭へ押し上げる `mise/shims` は子プロセス（`bash` ツール等）向けにそのまま維持し、`MISE_IGNORED_CONFIG_PATHS` / `MISE_OFFLINE` も親環境へ漏らさない。これにより、未 `mise trust` フォルダでも Pi 本体は即死せず、trust 済みプロジェクトでは `mise.toml` の `node` 版指定や `[env]` が従来どおり効く。
  - **未 trust フォルダでの安全性**: Pi 本体は `defaultProjectTrust: "ask"`（既定）の非対話 / RPC モードでは未信頼フォルダの `.pi/settings.json`・`.pi/extensions`・`.pi/mcp.json`・`.agents/skills` 等を自動ロードしない（T3 の `snapshotForCwd` / `discoverPiCommandsForCwd` も `--approve` を付けずに起動）。なお Pi 仕様上、コンテキストファイル（`AGENTS.md` 等）の読み込みや `sessionDir` 参照は project trust 前でも行われる。
  - stdout・stdin は pi との RPC なので、読み込みの出力（`userenv.sh` が出すものを含む）は stderr へ回し、stdin は読み込みに渡さない（`userenv.sh` が stdin を読んでも、pi 向けの入力を消費しない）。
  - `-p` で、継承した `BASH_ENV`（読まれると stdout へ出しうる）と `SHELLOPTS`（`errexit` など）を無視する（`pib-shell` と同じ。サンドボックスのためではなく、stdout の契約を守るため）。
  - `HOME` が空・相対のときは、`shellenv.sh` を読まずマネージド起動も試行しない。
  - `set -e` は付けない（`userenv.sh` が非 0 を返しても、そこまでの変数で pi を起動する）。
  - `shellenv.sh` が無い機でも、何も足さずに pi を起動する。pi が PATH に無ければ、stdout に何も出さず 127 で終わる。
- **設定**: Linux / WSL および Windows で `~/.t3/userdata/settings.json` が存在する場合、`modify_private_settings.json.py.tmpl` が既存の `providerInstances.pi.config.binaryPath`（未設定 / `null` / 空 / `"pi"` / `"pi.exe"` / `"pi.cmd"` / `"pi-t3"` / `"pi-t3.cmd"`、および Windows の `pi-t3.cmd` 絶対パス・旧 `mise\shims\pi*`・旧 `mise\installs\aqua-earendil-works-pi\*` のときのみ）を Linux は `$HOME/.local/bin/pi-t3`、Windows は `.cmd`（`cmd.exe` 多段起動・孤児化）を介さない実在バイナリ `%LOCALAPPDATA%\Programs\pi\current\pi.exe`（単体未展開機では旧 `mise\installs\...\pi.exe`、どちらも不在なら無変更）の絶対パスへ自動補完する（利用者が独自パスを設定済みなら温存）。T3 の起動環境で `~/.local/bin` が PATH に入る保証は無い（この repo では `.profile` が足すが、zsh と、`.bash_profile` がある bash は読まない）ので、名前でなく絶対パスにする。
- **Windows 版 `pi-t3.cmd`（`home/dot_local/bin/pi-t3.cmd`）**: Windows では `.chezmoiignore.tmpl` で bash 版 `pi-t3` を除外し、コマンドラインや既存参照の手動互換用に CRLF バッチラッパー `%USERPROFILE%\.local\bin\pi-t3.cmd` も残す（T3 Code の `settings.json` 自体は上記通り `current\pi.exe` 実体を直接指す）。解決順は `%LOCALAPPDATA%\Programs\pi\current\pi.exe`（公式単体バイナリ最優先、`.exe` 直接起動で `call` による再展開なし）→ `%LOCALAPPDATA%\mise\installs\aqua-earendil-works-pi\<版>\pi.{exe,cmd}`（`dir /on` の辞書順末尾・同一版内は `pi.exe` 優先）→ `PATH` 上の `\mise\shims\` を除く `pi.exe` とし、`mise\shims\pi.cmd` の多段起動と未 `mise trust` フォルダでの即死を防ぐ（見つからない場合は stdout を汚さず stderr に出して exit `127`）。撤去条件: 全 Windows 機で `314_agent_cli` の単体 `pi.exe` 移行が完了し旧 `pi-t3.cmd` 手動参照が不要になったとき。検査は `test/test_windows_assets.py` と `test/test_chezmoi_templates.py`。

## zeno.zsh のソケットサーバ zeno-server-wrapper

2026-12-04。未 `mise trust` のフォルダ（例: WSL の `/mnt/c/...` 配下に未 trust の `.config/mise/config.toml` がある状態）で `zeno.zsh` の補完・スニペットを呼ぶと、5 秒後に `zeno: failed to start socket server` で失敗する問題への恒久対処。

- **原因**: `zeno-start-server` が起動する upstream の `bin/zeno-server` は `#!/usr/bin/env zsh` のため、非対話 zsh が `~/.zshenv` → `~/.config/shell/shellenv.sh` を再読込し、`PATH` 先頭へ押し上げられた `~/.local/share/mise/shims/deno` を実行して未 trust 設定で `exit 1` 即死する。
- **対策**: `home/dot_local/bin/executable_zeno-server-wrapper`（`#!/bin/bash -p`、Unix 専用）を配置し、`home/dot_config/shell/zeno.zsh` から `export ZENO_SERVER_BIN="${HOME}/.local/bin/zeno-server-wrapper"` で指定する。
  - ラッパーは `.zshenv` / `shellenv.sh` を再読込せず、`$HOME` 基準（`(cd "$HOME" && MISE_OFFLINE=1 mise which deno)` → `installs/deno/{global,latest}/bin/deno` → `PATH` 上の非 shim `deno`、`/mnt/*` と `*/mise/shims/*` は除外。いずれも解決できない場合のみ従来の `deno` にフォールバック）で実体 `deno` を解決して `src/server.ts` を直接 `exec` する。
  - `PATH` や `MISE_*` 環境変数を汚染しないため、シェルや子プロセスでの `mise/shims` によるプロジェクト設定解決には影響しない。
- **実測**（2026-11-22。この機は WSL2。`shellenv.sh` は `chezmoi verify` で source と一致）:

  | 項目 | 結果 |
  | --- | --- |
  | 出力 | `env -i … bash -c '. shellenv.sh'`（非対話・stdin なし）で stdout・stderr とも 0 B。`set -eu` 下でも同じ |
  | 所要時間 | `shellenv.sh` の読み込みは約 5 ms（`bash -c true` は 2 ms）。wrapper 全体は 6〜9 ms |
  | 冷えた経路 | `~/.cache/win_user` が無く、システム全体の VS Code も無い機だけ、`wslenv.sh` が `cmd.exe` を 1 回呼び、結果が非空ならキャッシュを書く。77〜97 ms（偽の HOME で再現） |
  | 増える変数 | `BROWSER`・`DefaultIMModule`・`EDITOR`・`GHQ_ROOT`・`GTK_IM_MODULE`・`HF_HOME`・`INFOPATH`・`LANG`・`LC_ALL`・`LD_LIBRARY_PATH`・`LIBGL_ALWAYS_INDIRECT`・`MANPATH`・`PATH`・`QT_IM_MODULE`・`VISUAL`・`XAUTHORITY`・`XMODIFIERS`。トークン・鍵・パスワードに見える名前は無い。`userenv.sh` が足すのは `HF_HOME` だけ |
  | PATH | T3 が取り込み済みの PATH に対して、新しい要素は 0。重複が 4 要素（texlive・`/usr/local/cuda/bin`・`~/bin`・`/snap/bin`）と、mise の shims が先頭へ移る |

- **限界・未確認**:
  - **bash では `shellenv.sh` は冪等でない**（snap・`~/bin`・CUDA・go・cabal・texlive は読むたびに足される。zsh は `.zshenv` の `typeset -U path` で PATH だけ畳まれる）。pi の起動のたびにサーバの環境から作り直すので、累積はせず、実害は軽微。wrapper には重複の除去を足さない。恒久策は、別件として `shellenv.sh` 側を冪等にすること。
  - **T3 のインスタンス環境変数との優先順位**（推論。実機では未確認）: T3 は、起動環境にインスタンス環境変数を上書きで合成し、その後で wrapper が `shellenv.sh` を読む。無条件に export する名前（`XAUTHORITY`・IME 系・`GHQ_ROOT`・`BROWSER`・`LIBGL_ALWAYS_INDIRECT`、条件を満たせば `JAVA_HOME`・`CLASSPATH`）は wrapper 側が勝ち、`${VAR:-既定}` の名前（`LC_ALL`・`LANG`・`EDITOR`・`VISUAL`。方針 4）は、すでに値があるインスタンス側が勝つ（ただし `userenv.sh` が同じ名前を再代入すると、最後に読まれる `userenv.sh` の値が、どちらにも勝つ）。同じ名前を両方に書く前に、実機で確かめる。
  - **範囲は Pi だけ**。T3 経由で Claude Code や Codex を使うときは、同様の wrapper が別に要る（今回は対象外）。
  - **T3 が wrapper を実際にどう起動するか**（`--version` の stdout の扱いなど）は未確認。次の「T3 での確認」で確かめる。
  - **信頼するもの**: wrapper は、T3 が pi を起動するたびに `~/.config/shell/{shellenv,wslenv,userenv}.sh` を実行し、読み込み後の PATH（`~/bin`・mise の shims が先頭側）で `pi` を探す。対話シェルや agent のシェルがすでに読むファイルだが、T3 の起動の経路にも、同じ信頼が及ぶ。これらは pi の `path_write` の deny に無い（既存の穴。別件）。wrapper 自身は `~/.local/bin`（deny 済み）にある。
- **T3 での確認**（利用者が行う）: Pi の状態確認（バージョン検出）が通る。1 ターン実行できる。pi に `HF_HOME` と `LC_ALL` を出力させる。text generation が通る。
- **検査**: `test/test_shell_startup.py` の `test_pi_t3_*`（偽の pi で、exec・引数と終了コードの素通し・stdout が pi のものだけ・`HF_HOME`/`LC_ALL`・出力の stderr への退避・stdin を渡さない・継承した `BASH_ENV`/`SHELLOPTS` の無視・`userenv.sh` が非 0 でも起動・`shellenv.sh` 無し・空/相対の `HOME`・読み込み後の PATH で pi を探す・pi が PATH に無いとき 127。WSL の機で `cmd.exe` を呼ばないよう、Windows のユーザー名のキャッシュを先に置く）、`test/test_chezmoi_templates.py` の `test_pi_t3_is_linux_only`。実際の T3 からの起動は検査しない。

## マシン固有の設定の置き場

マシンごとに違う値（データセットの置き場、プロキシなど）は、リポジトリに書かず次のどれかへ置く。

| 置き場 | 何を置くか | いつ読まれるか | 注意 |
| --- | --- | --- | --- |
| `~/.config/shell/userenv.sh`・`.bash`・`.zsh` | 環境変数・プロキシ。例: `export http_proxy=http://address:port` | シェルの起動ごと（`userenv.sh` は `shellenv.sh` が読む。T3 Code から起動する pi は `pi-t3` が読む） | chezmoi の管理外。同じ場所の `.example` から作る |
| `~/.config/mise/conf.d/*.toml` | `mise` の設定のマシン固有分 | `mise` が設定を読むとき | chezmoi の管理外。`[env]` は mise を有効化したシェルでしか効かない（**推測**。公式 docs では未確認） |
| `~/.config/chezmoi/chezmoi.toml` の `[data]` | chezmoi のテンプレートに渡すマシン固有の値（例: `work`・`is_raspi`・`no_sudo`・`pushguard_allow`・`no_proxy`・任意キー） | `chezmoi apply` のとき | chezmoi の管理外。値の使い道はテンプレートが決める。`chezmoi init`（`chezmoi update --init`・`mise run safe-update` を含む）で再生成しても、既存 `[data]` の任意キーは型を保ったまま自動温存される（`no_proxy` は 環境変数 `no_proxy` > 既存 `[data]` > 既定値 の優先順位）。ただし `http_proxy`・`https_proxy`・`all_proxy`（大文字小文字問わず）は認証情報を平文で残さないため温存せず除去する |
| `~/.config/git/config.local` | git の設定のマシン固有分 | git が設定を読むとき | chezmoi の管理外。`home/dot_config/git/config.tmpl` が、共有設定の後ろに `[include]` で読む（**共有設定を上書きもできる**。なお `[user]` は chezmoi 管理の `~/.config/git/user` に分離）。`[pushguard] allow = <host>/<owner>/` で、push 先のガードの許可リスト（NAS の Gitea・会社の org など公開 repo に書けない値）を足す（[詳細](security.md#全リポジトリ共通の-git-hook)） |
| `~/.config/pi-sandbox/runner.local.toml` | pi の囲い（`pib`）で、隠す場所の追記 | `pib` の囲いでコマンドを実行するたび | chezmoi の管理外。追記のみで、`[gpu]`・`[docker]`・`[git]` は書けない。同じ場所の `runner.local.toml.example` から作る（[設定](sandbox/pi-sandbox-runner.md#設定runnertoml)）。Linux / WSL のみ |
| `~/.config/pi-sandbox/handoff.local.toml` | ホストゲート `khron` 用のマシン固有プロファイル・実データパス | `khron status` / `view` / `check` の実行時 | 同じ場所の `handoff.local.toml.example` から作る。chezmoi 管理外、既定の AI からは不可視。Linux / WSL のみ |
| `~/.pi/agent/extensions/permission-explain/config.local.json` | pi の説明（`Ctrl+E`）に使うモデルの上書き（`model` だけ。`key` は書いても無視される）。同じ場所の `config.local.json.example` から作る | 拡張の起動時（`/reload` か pi の再起動） | chezmoi の管理外。リポジトリの `config.json`（`is-work` でモデルを切り替える）に重ねて読む。詳細は [ローカル版の記録](../research/agents/ask-auto-judge-evaluation-2026-11.md#ローカル版への切り替え2026-11-15) |
| `~/.pi/agent/extensions/pi-permission-system/config.local.json`（`/permission-system`） | `pi-permission-system` の機械固有の上書き・トグル保存先（`46.1.0` 以降） | 次のツール呼び出しから（`46.0.1` 以降） | chezmoi の管理外。`chezmoi apply` で戻らない。なお `auto-approve`（旧 `yoloMode`）は `45.0.0` でセッション単位（メモリ内のみ）へ移行しファイルへは保存しない（[permission-system の設定](agent-config-generation.md#permission-system-の設定)） |

**共通の約束**（共有の設定とマシン固有の設定を分ける）:

- 共有の設定（リポジトリ。chezmoi が管理し、`apply` で上書きされる）とは別に、マシン固有のファイルは **chezmoi の管理外**に置く。`chezmoi apply` で消えず、`chezmoi diff` にも出ない。
- chezmoi が管理するファイル（`~/.pi/agent/settings.json`・`~/.claude/CLAUDE.md` など）は直接編集しない。`apply` で作り直される。
  `~/.claude/settings.json` は、`permissions.deny` と `permissions.ask` だけを chezmoi が置き換える（ほかのキーは保つ。[Claude Code の設定](claude-code.md)）。

**sandbox の許可を足すファイル**（`agents/local.toml` の `[sandbox]`・`runner.local.toml`）は、さらに次を守る。

- **追記のみ**。共有のエントリを消したり、緩めたりしない（`[sandbox]` は緩めるキーを無視し、`runner.local.toml` は緩める指定があると起動しない）。
- 利用者の階層（`~/.config/…`）に置く。エージェントが書き換えられる作業ツリーの中には置かない。

git の `config.local` のように、共有設定を上書きできるものもある。

出典: `home/dot_config/shell/shellenv.sh.tmpl`（「User settings」の節が `userenv.sh` を読む）、
`home/dot_config/mise/config.toml.tmpl` の冒頭のコメント（`conf.d` の案内）。

## zsh の起動時間

現在は `zsh -i -c exit` で 0.24〜0.25 s（WSL2。改善前は 0.37〜0.40 s）。測定の記録は
[記録](../research/shell/zsh-startup-time.md)。
診断は `zmodload zsh/zprof` 後に `source ~/.zshrc; zprof`、区間ごとの時間は `EPOCHREALTIME` で測る。

効いた原因と対処:

- **未導入コマンドの `command -v` が約 10 ms**: PATH の `/mnt/*`（WSL の 9p）を走査するため。
  `.zshrc` は起動中だけ `/mnt/*` を PATH から外し、末尾で戻す（約 -60 ms）
- **`.zshenv` の shims 処理が約 40 ms**: 長い PATH に対する `${__p#*"…"}`（先頭 `*` の
  最短一致）が二次的に遅い。zsh では `path` 配列で処理する（`shellenv.sh`）。
  `.zshenv` は非対話の起動でも読まれるため全 zsh に効く
- **`mise activate zsh` の fork が約 30 ms**: 出力を `~/.cache/zsh/mise-activate.zsh` に
  キャッシュし、mise 本体が新しいときだけ作り直す。一時ファイルへ生成して成功時だけ
  `mv` で置き換え、失敗時は旧キャッシュを使う（旧キャッシュも無ければ直接 `eval`）
- **mise と zinit が `.zcompdump` を作り直し合う**: mise の補完登録も `compinit` を走らせるため、
  zinit 側のダンプを `~/.zcompdump-zinit` に分ける（一時対処。
  [一時対処の一覧](temporary-workarounds.md#mise-の補完登録による-compinit-の二重実行)）。
  遅延読み込みの遅さは `zsh -i -c exit` に出ないので、擬似端末で対話ログインして測る

残り: 初回 `_mise_hook`（約 40 ms、環境の確定に必要なため同期のまま）と zinit の
同期ロード（zeno・fast-syntax-highlighting・pure）。

## シェルプラグインの取得

シェルの rc が読み込むプラグインのうち、下の表の 5 項目は起動時ではなく
`chezmoi apply` が `home/.chezmoiexternal.toml.tmpl` で取得します。rc は存在する
ときだけ読み込み、無くてもシェルは起動します（zinit が無い場合は案内を 1 行出し、
`zinit` を何もしない関数にします）。

zinit が管理するプラグイン（`yuki-yano/zeno.zsh`、`zsh-users/zsh-completions`、
`Aloxaf/fzf-tab` など）は apply では取得しません。`home/dot_zshrc.tmpl` の
`zinit light` / `zinit snippet` に任せており、zinit が起動時に未取得のものを
取得します。

| 取得先 | 取得元 | 種類 |
| --- | --- | --- |
| `~/.z` | rupa/z | git-repo（`--depth 1`） |
| `~/.zinit/bin` | zdharma-continuum/zinit | git-repo |
| `~/.bash_it` | Bash-it/bash-it | git-repo（`--depth 1`） |
| `~/.tmux/plugins/tpm` | tmux-plugins/tpm | git-repo（`--depth 1`） |
| `~/.vim/colors/iceberg.vim` | cocopon/iceberg.vim | file |

Windows native では rc を配らないため、`iceberg.vim` 以外は対象外です。`~/.vimrc` は Windows にも
配り、`colorscheme iceberg` が読むので、`iceberg.vim` だけは Windows でも取得します（Git for Windows の vim は
`~/.vim/colors`、ネイティブ版の vim は `~/vimfiles` を見るため、`.vimrc` が `runtimepath` へ `~/.vim` を足します）。
Linux / WSL / Raspberry Pi / macOS では、表の 5 項目すべてを取得します。

## zinit の遅延読み込みの順序

`home/dot_zshrc.tmpl` は重いプラグインを `wait` ice で遅延読み込みし、
`wait'0a'` → `'0b'` → `'0c'` の順に読み込ませます。

- 末尾の文字に使えるのは `a` / `b` / `c` か、何も付けないかだけ。新しい zinit は
  それ以外（`wait'0e'` など）に「`wait ice received invalid suffix letter`」と警告する
- 同じ文字のプラグインは書いた順に読み込まれる。4 段目以降が要るときは文字を
  増やさず、同じ文字の中で並べる（ohmyzsh の `lib/git.zsh` や docker 関連は
  `'0c'` で fzf-tab の後に置いている）

## fzf の関数

`~/.config/shell/fzf.sh` は、fzf がある場合だけ `.bashrc` / `.zshrc` から
読み込まれる入口です。同じ階層の `fzf/` にある次の 3 ファイルを順に読み込みます。

| ファイル | 中身 |
| --- | --- |
| `fzf/core.sh` | `FZF_*` のオプションと、移動・汎用の関数（`xf` / `xg` / `xgw` / `v` / `sshf` / `fgg` など） |
| `fzf/git.sh` | git の関数（`fbr` / `fbrm` / `fshow` / `cdworktree` / `fadd`） |
| `fzf/tools.sh` | mise / Singularity / Homebrew の関数（Homebrew は `fcask` / `funcask`。`install` は `/usr/bin/install` を隠すので使わない） |

各ファイルの関数は、対応するコマンドがある場合だけ定義されます。Windows では
`.chezmoiignore` の `.config/*` によって `fzf/` ごと配られません。

## bash/zsh と PowerShell の対応

2026-11-25。Ubuntu（bash / zsh）にあって Windows の PowerShell に無かった機能のうち、PowerShell の標準の仕組みで自然に再現できるものを足した。
Linux 側の定義（`shellrc.sh`・`fzf/*.sh`・`functions/*.sh`・`.zshrc.d/`・`.zshenv`・zeno）は変えない。調査と実測は [記録](../research/shell/powershell-linux-parity-2026-11.md)。

### 対応表

| bash / zsh | PowerShell | 置き場・仕組み |
| --- | --- | --- |
| `up` / `upp` / `uppp`・`jcd`・`cleanup`・`sha1`・`wcc`・`fcr`・`search`・`y`（yazi） | 同名の関数 | モジュール `ShellShortcuts`。`search` は `find \| grep -n` の代わりに `Select-String`（`パス:行:内容`） |
| `ll` / `la` / `lla` / `lal` / `lt` / `ltl`（`ls=eza`） | 同名の関数。eza があれば eza、無ければ `Get-ChildItem` と、`.git` などを除く簡易の木 | `ShellShortcuts`。標準の `ls`（`Get-ChildItem`）は、パイプラインへオブジェクトを流すので上書きしない |
| `alias cat='bat --paging=never -p'` | `cat`。bat があり、オプション・パイプラインの入力が無いときだけ bat。それ以外は `Get-Content` | `interactive.ps1` が標準のエイリアスを外し、`ShellShortcuts` の `Invoke-ShellCat` を呼ぶ関数を定義 |
| `dirs -v` | `dirs`（`Get-Location -Stack`） | `interactive.ps1`（場所のスタックは SessionState ごとなので、モジュールに置けない） |
| `v`・`shellf`・`mise-select` | 同名の関数（`v` は `~/.viminfo` か `~/_viminfo`。`shellf` は入っているシェルから選ぶ） | `ShellShortcuts` |
| `fbr` / `fbrm` / `fshow` / `cdworktree` / `fadd` / `xgw` / `gwcode` | 同名の関数 | モジュール `ShellGit`。`fshow` は Enter で内容を見て、閉じると一覧へ戻る（Esc で終わる）。`fadd` は Ctrl-D で差分 |
| `extract` / `zpack` / `zunpack` | 同名の関数。GNU tar（Git for Windows）と bsdtar（Windows 標準）の両方で動く | `ShellArchive`。zstd は scoop。パイプを使わず tar に圧縮を任せる |
| `runcpp` | 同名の関数（フラグ・環境変数 `RUNCPP_*` は同じ） | `ShellCpp`。差は下の「差が出るもの」 |
| `drypi` / `superpi` | 同名の関数。`superpi` は Windows の `sudo` で、ドライブの根から起動 | `ShellPi`（[詳細](#pi-の特殊な起動-drypi-と-superpi)） |
| `krun` | `krun`（`~/.local/bin/krun.cmd` が Python 本体 `~/.local/bin/krun` を呼び、`sh` 未設定時は本体が Git for Windows の `sh.exe` を補完する） | `tachy` と同じ `.cmd` ラッパー配布（PowerShell 専用モジュールは不要） |
| `code-exam`・`audio-dl`・`video-dl`（個人 PC） | 同名の関数 | モジュール `PersonalShell`（個人 PC だけに配る。`.chezmoiignore.tmpl` は `!.config/powershell/` でディレクトリだけを戻す。`/**` で戻すと、この除外が打ち消される） |
| `setopt auto_cd` / `shopt -s autocd`・`cdpath=(.. ~)` | ディレクトリ名だけの入力で cd（カレント → 親 → `~` の順。`..`・`...`・`~`・`./x` も） | `CommandNotFoundAction`（`interactive.ps1`）。**入力された**コマンド（`CommandOrigin` が Runspace）の、**引数なしの 1 語**だけ（`build --help` は移動せず、通常のコマンドの未検出のエラー）。関数・スクリプトの中と、ファイルシステム以外の場所は何もしない |
| `chpwd()`（cd のたびに `ls`） | cd のたびに一覧（eza の格子、無ければ名前の格子）。標準出力が端末のときだけ | `LocationChangedAction`（PowerShell 6 以降） |
| `HISTSIZE`・`hist_ignore_space`・`hist_ignore_all_dups` | `-MaximumHistoryCount 100000`・先頭が空白の行は残さない・重複なし | PSReadLine（`interactive.ps1`）。秘密らしい語を含む行は、既定どおりメモリだけ |
| zsh-autosuggestions | 履歴からの候補を入力の右に薄く出す（右矢印・Ctrl+f・End で確定） | PSReadLine 2.1 以降（PowerShell 7）。5.1 は飛ばす |
| fast-syntax-highlighting | PSReadLine の色づけ | 標準 |
| fzf-tab・fzf の Alt+C | Tab の候補を fzf で絞る。Alt+C は fzf で cd（割り当てだけ確認。実際の選択画面は未確認） | PSFzf。**初めて押したときに** PSFzf を読み込む（`commands/fzf.ps1`）。Tab は、候補が 1 つならそのまま入り、複数なら fzf（確認済み） |
| zeno の snippet（`gs,` + Space） | 同じ定義で、Space で展開。`{{名前}}` は最初のものを消してカーソルを置く。`evaluate: true` は実行した出力で置き換える。Ctrl+x, Ctrl+s で fzf から選ぶ | `snippets.json`（zeno の YAML から chezmoi が生成）と `ShellSnippets` |
| compinit・zsh-completions・`_mise`・docker の補完 | gh・chezmoi・docker・mise・uv・uvx・rg・fd・herdr は各ツールの PowerShell 用の補完、git は posh-git、winget は公式、ssh/scp/sftp は `~/.ssh/config` の Host | `interactive.ps1` のスタブ。**初めて Tab を押したときに**生成してキャッシュする |
| `LESS`・`FZF_*`（`rg --files`・bat / eza のプレビュー） | 同じ値（fzf は cmd.exe で実行するので、道具が無いときは `\|\|` で標準のコマンドへ落ちる） | `interactive.ps1` |
| `.zshenv` の `TMPDIR`（リポジトリの `.tmp`） | `TEMP` / `TMP` | `profile.ps1.tmpl` の `Update-RepoLocalTemp`（非対話でも効く。下の「リポジトリごとの TEMP」） |

### 仕組みと制約

| 領域 | 仕組み・制約の要点 |
| --- | --- |
| 起動時間 | `.ps1` 1 本の dot-source に約 16〜20 ms かかるため、関数は `modules/<名前>/` へ分割して自動読み込みにする。起動で読むのは `commands/interactive.ps1` のみ（増加は中央値 約 +40 ms、[内訳](../research/shell/powershell-linux-parity-2026-11.md#起動時間の内訳)）。最上位で `Test-Path` / `Remove-Item` / `GetNewClosure()` を使わない |
| 外部実行ファイル優先 | 自動読み込みモジュールより PATH の実行ファイル（`cat.exe`）が先に解決されるため、`interactive.ps1` が薄い関数 `cat` を定義してモジュール関数を呼ぶ |
| 外部コマンド探索 | 初回 0.25 秒かかる `Get-Command` を使わず、.NET の `Find-Executable` を使う時点でだけ呼ぶ。場所スタックを使う `dirs` は SessionState の都合でグローバル関数にする |
| 補完スタブの遅延生成 | `Register-ArgumentCompleter -Native` だけ登録し、初回 Tab 時に `Get-CachedInitScript` で `%LOCALAPPDATA%\PowerShellProfileCache\completion-<名前>.ps1` を生成して横取り実行する（cobra 製 `gh`/`chezmoi` 対応） |
| snippet 生成 | `snippets.json.tmpl` が `home/dot_config/zeno/*.yml` から Windows 対応分を自動生成（二重管理なし）。Space ハンドラは直前の語が `,` 終端のときだけモジュールを読む |
| リポジトリごとの TEMP | `Update-RepoLocalTemp` が git リポジトリ内のみ `TEMP`/`TMP` を `<repo>\.tmp` へ向ける（`LocationChangedAction` で cd 追従、UNC・reparse point・`<repo>\.tmp\s\` は維持）。mise キャッシュ冷却防止のため未指定時は `MISE_CACHE_DIR` を元の TEMP 下に固定 |
| クロスプラットフォーム `krun` | Windows では `krun.cmd` から `~/.local/bin/krun` を呼び、本体側で `sh.exe` 探索・MSYS パス変換・`subprocess.call` による終了コード待機を行う（`os.execvp` は子を待たないため） |

### 差が出るもの

- **`runcpp`**: MinGW（scoop の `mingw-winlibs`）は AddressSanitizer / UBSan を持たないので、debug は警告と STL のデバッグモード（`-D_GLIBCXX_DEBUG`）だけ。sanitizer が使えるコンパイラなら足す（初回にコンパイルを 1 回試して覚える）。`ulimit -s` の代わりに、リンク時に `-Wl,--stack,1073741824`。標準入力は `<` が無いので、パイプで渡す（`Get-Content in.txt | runcpp a.cpp`）。キャッシュは `%LOCALAPPDATA%\runcpp`。
- **`extract`**: `.bz2` は `bzip2 -dk`（Linux の `-dc` は標準出力へ出すだけだった）。`.zip` は `unzip`（Git for Windows）、無ければ `Expand-Archive`。`.lzh` / `.arj` / `.7z` / `.rar` は `7z`。
- **`superpi`**: Windows には root が無いので、`sudo`（Windows 11 24H2 以降の組み込み）で昇格する。昇格しても同じユーザーなので `HOME` の受け渡しは要らない。`sudo` の既定は新しいウィンドウで起動する（`sudo config` で変える）。**この機では sudo を実行していない（実機の昇格は未検証）。**
- **fzf**: `FZF_DEFAULT_OPTS` は `--reverse --border` のまま（Linux の `--height 60%` は、Windows の fzf では未確認なので入れていない。[wiki](https://github.com/junegunn/fzf/wiki/Windows)）。

### 再現していないもの

| 機能 | 理由 |
| --- | --- |
| `fgg`・Ctrl+z（`fancy-ctrl-z`） | PowerShell に、ジョブの中断・再開（`fg`）が無い |
| 拡張子による suffix alias（`alias -s`） | 拡張子での起動は Windows の関連付けに委ねる。`extract` と `runcpp` は関数で呼べる |
| `auto_pushd`・`pushd_ignore_dups` | `cd` の意味を変える。標準の `cd -` / `cd +`（場所の履歴）で足りる |
| `share_history`・`hist_reduce_blanks` | PSReadLine は他のセッションの履歴を即時には取り込まない。空白の圧縮は無い |
| `diff=colordiff -u`・`hub alias` | `diff` は `Compare-Object` のエイリアス。colordiff・hub は Windows に無い |
| `EDITOR` / `VISUAL` | Git for Windows が、自前の vim を既定のエディタにする（`vim` 関数も同じ実体を呼ぶ） |
| zeno の補完（`kill`・`docker stop` の fzf 補完など） | 各ツールの補完スクリプト（docker・gh など）と PSFzf の Tab で足りる。シェルのパイプに依存した定義は移せない |
| zeno の snippet のうち ros2・tmux、`find,`・`grep,`・`relogin,` | Windows に無い道具・Unix のコマンド |
| ROS・Modules・iTerm2・NAS・bash-it・Cline の shell integration | Linux / macOS 専用。VS Code の統合は pwsh では自動で入る |
| singularity・Homebrew・`unmount` の fzf 関数 | Linux / macOS 専用 |

### 検査

- `test/test_windows_assets.py`: モジュールの manifest と実体の一致、起動で読むファイルが 1 つ、`Get-Command` を起動で呼ばない、`Update-RepoLocalTemp` の位置と形、snippet の生成元、道具の宣言（mise・scoop・PSGallery）、個人用モジュールを他の機へ配らない、`krun` の Windows 分岐と `krun.cmd`。
- `test/test_powershell_functions.py`（新規）: 各関数を、本物と同じ経路（`interactive.ps1` を読み、モジュールを自動読み込み）で実行する。外部の道具（fzf・gwq・pi・sudo・bat・eza）は PATH の先頭に置く偽物で、渡した引数・標準入力・終了コードを確かめる。tar は GNU と bsd の両方。補完のスタブ、`TEMP`、auto_cd（入力された場合と、スクリプトからの場合）。
- `test/test_powershell_interactive.py`: 実際の対話セッション（ConPTY）で、snippet の展開（`gs,` と `gcim,` に Space）・auto_cd + chpwd・Tab・キー割り当て・履歴・`TEMP`、5.1 では 7 専用の機能を飛ばして起動エラーが無いこと。配備前は、描画した profile を `PWSH_TEST_PROFILE` で渡して試せる。

## PowerShellプロファイル

設定の実体は `home/dot_config/powershell/` に置き、`$PROFILE`
（`Documents/PowerShell/` と `Documents/WindowsPowerShell/`）へは
それをdot-sourceするだけのローダーを配置します。

| パス | 役割 |
| --- | --- |
| `home/dot_config/powershell/profile.ps1.tmpl` | PowerShell 7 / 5.1 共通の本体 |
| `home/dot_config/powershell/cache.ps1` | init 出力のキャッシュ（`Get-CachedInitScript`）。本体がトップレベルで dot-source する |
| `home/dot_config/powershell/commands/*.ps1` | 用途別の関数（wsl、docker、fzf、pwgen、chocolatey）。fzf と chocolatey は、遅いモジュールを使うときまで読み込まない仮の定義も持つ |
| `home/dot_config/powershell/commands/interactive.ps1` | 対話だけで読む 1 ファイル。環境変数・履歴・auto_cd・chpwd・snippet のキー・補完のスタブ・`cat` / `dirs`・`PSModulePath` への `modules/` の追加（[対応表](#bashzsh-と-powershell-の対応)） |
| `home/dot_config/powershell/modules/<名前>/` | bash / zsh の関数に相当する小さなモジュール（`ShellShortcuts`・`ShellGit`・`ShellArchive`・`ShellCpp`・`ShellPi`・`ShellSnippets`、個人 PC だけ `PersonalShell`）。使うときに自動で読み込まれる |
| `home/dot_config/powershell/snippets.json.tmpl` | zeno の YAML から生成する snippet の定義 |
| `home/Documents/*/profile.ps1.tmpl` | `$PROFILE` から本体を呼ぶローダー |
| `home/.chezmoitemplates/powershell/profile-loader.ps1` | `$PROFILE` ローダーの本文。Documents 配下と `run_after_345` が共有する |
| `home/.chezmoitemplates/powershell/git-config-env.ps1` | プロファイルとScoopスクリプトで共有する `GIT_CONFIG_*` の正規化 |
| `home/.chezmoiscripts/300_windows/run_after_345_powershell_profile.ps1.tmpl` | `Documents` がリダイレクトされている場合のローダー再配置 |

### 設計上の要点（ファイル配置・起動高速化・SSH 対策）

| 項目 | 設計と理由 |
| --- | --- |
| `Documents` 外に実体を置く | OneDrive のフォルダーリダイレクト時も読まれるよう、実体を `~/.config/powershell/` に置き、ローダーだけ `MyDocuments` へ再配置する。パスは `{{ .chezmoi.homeDir }}` で埋め込む |
| UTF-8 BOM 必須 | PowerShell 5.1 は BOM なし `.ps1` を CP932 扱いし、日本語コメント直後の行を無警告で飲み込む。`powershell-utf8-bom` hook で強制し、[`test/test_git_global_hooks.py`](../../test/test_git_global_hooks.py) の `test_check_ps1_bom_rejects_missing_bom_and_skips_chezmoitemplates` で検出と対象外を確認する |
| トップレベル dot-source | 関数内で dot-source すると定義がローカルスコープに閉じる（`test_init_cache_is_dot_sourced_at_the_top_level` で強制） |
| 対話 / 非対話の分離 | `profile.ps1` は AllHosts のため、プロンプト・キーバインド・`commands/*.ps1` は対話時のみ実行する（`docker` の `dclean` 等は権限規則がコマンド名しか見ないため、非対話で定義すると権限規則を素通りする）。判定は stdio リダイレクトに加え起動引数（`-Command` / `-File` / `-EncodedCommand` / `-NonInteractive`、ただし `-NoExit` は対話）を見る。`*:Encoding = utf8` と Console エンコーディングは非対話でも設定する |
| 起動高速化（.NET API + キャッシュ） | 対話ブロック前は `Test-Path` / `Get-Command` 等の重い cmdlet を避け .NET API で書く。`mise activate` は `%LOCALAPPDATA%\PowerShellProfileCache` にキャッシュする（`oh-my-posh init` はセッション ID 依存のためキャッシュしない） |
| oh-my-posh テーマと streaming | `POSH_THEMES_PATH` に無ければ同梱 `~/.config/powershell/themes/pure.omp.json` を使う。pwsh 7 はテーマの `"streaming": 100` で常駐 `oh-my-posh serve` を使う（Enter→プロンプト 146→48 ms、[実測](../research/shell/powershell-slow-2026-11.md)。環境変数 `POSH_STREAMING` は効かない）。5.1・PSES・ISE は `POSH_DISABLE_STREAMING=1` で切る。Enter 後もパス表示行を残すため transient prompt は常に無効にする（v30+ は `$global:_ompTransientPrompt = $false`、非 streaming な旧版は Enter / Ctrl+c の oh-my-posh ハンドラを標準へ戻す）。`Set-PSReadLineOption -EditMode` は必ず init より前に置く |
| アイドル処理の最小化 | `PowerShell.OnIdle` は ZLocation 読込と `Register-FzfKeyHandler` に限定。PSFzf（Ctrl+t/r）と Chocolatey は初回使用時に遅延読込する |
| `ssh` は Git for Windows 同梱 | Windows 標準の OpenSSH は耐量子の鍵交換を持たない。`run_after_346_git_ssh_shim.ps1` が `~/.local/share/git-ssh-shim` に `ssh` / `scp` / `sftp` の中継 (scoop 同梱の shim。親を終えると子も終わる) だけを置き、`git-ssh-path.ps1` がそこを `PATH` の先頭に足す。alias ではなく `PATH` なのは、起動時にプロファイルを読んで `PATH` を組むアプリ (T3 Code など) が `ssh.exe` を直接起動するため。非対話でも足す。`Git\usr\bin` を足さないので `find.exe` / `sort.exe` は隠れず、`ssh-add` / `ssh-keygen` / `ssh-agent` は Windows 標準のまま。Git はマシン全体 (`%ProgramFiles%\Git`)、ユーザー単位 (`%LOCALAPPDATA%\Programs\Git`)、`PATH` の `git.exe` から分かる場所の順に探し、`ssh -Q kex` に耐量子方式があるものを使う。古ければ `winget upgrade Git.Git` の後に `chezmoi apply`。中継か中継先が無ければ何もしない。一度作った中継は apply では取り消さない (起動済みのシェルが `PATH` に持つため)。Git をアンインストールしたら、起動済みのシェルとアプリを起動し直す (それまで `ssh` は失敗する)。Git の `ssh` は Windows の `ssh-agent` を使わないので、戻すときはユーザー環境変数 `DOTFILES_GIT_SSH=0` を設定し、アプリを起動し直す。プロファイルを読まない起動 (cmd・`-NoProfile`) と絶対パス指定は切り替わらない |
| PATH の冪等更新と `%VAR%` 展開 | `mise activate` 後の重複を畳み、sshd 経由で未展開のまま渡る `%USERPROFILE%` 等を展開する |

#### SSH 経由（RedirectionGuard）の対処

`sshd` 配下は RedirectionGuard により非管理者の junction が遮断され、scoop の shim や uv 管理 Python が失敗する（[調査記録](../research/shell/redirectionguard-ssh-2026-11.md)）。

- **scoop の実体パス置換**: `SSH_CONNECTION` があるときだけ `scoop-path.ps1` が `apps/<app>/current/` を実体バージョンへ置換し、shim 指し先を shims 直前へ追加する。
- **`vim` は Git for Windows を直接呼ぶ**: 対話時の `vim` 関数が `%ProgramFiles%\Git\usr\bin\vim.exe` を呼ぶ（scoop `gow` の Vim 7.4 は `.vimrc` 非対応のため）。
- **uv のシステム Python 固定**: `SSH_CONNECTION` 時は未指定なら `UV_PYTHON_PREFERENCE=only-system` を設定する。
  このため、システムに `.python-version`（3.13）を満たす Python（winget の `Python.Python.3.13`）が要る。
  また uv は仮想環境（`.venv`）を最初に調べ、管理 Python 製（`pyvenv.cfg` の `home` が junction）のものが残っていると、
  システム Python を探す前に `os error 448` で止まるため、その `.venv` は作り直す（Windows の mise は `.venv-windows` を使うので、`.venv` は削除でよい）。
  `.venv-windows` も同じで、管理 Python 製（`home` が junction）だと、project モードの `uv run`（`mise run verify` が内部で呼ぶ `uv run pre-commit`）が ssh で `os error 448` になる。
  `--no-project` のタスク（`safe-update`・`smoke:isolated`・`fleet-update`）は影響しない。`.venv-windows` は、通常のシェルで `UV_PYTHON_PREFERENCE=only-system` を付けて `uv run` を 1 回流すと、システム Python 3.13 で作り直される。

起動時間の詳細計測は [PowerShell プロファイルの起動時間](../research/shell/powershell-profile-startup.md) を参照。
