# pi-sandbox-runner（pi のコマンド実行を包む囲い）

pi の `shellPath`（pi のシェル）に差す囲い。pi が実行するコマンド（bash ツール・`bg_run`・利用者の `!`・子エージェントの bash）を、bwrap の内側で動かす。見える範囲は許可リスト型で、GPU は通す。
採用の判断は [ADR-0036](../../adr/0036-pi-sandbox-shell-wrap-and-tool-policy.md)（旧 ADR-0035 の拡張方式を置き換えた）、実測は [調査記録（Fence と bwrap）](../../research/agents/fence-latency-2026-11.md)・[調査記録（拡張の比較）](../../research/agents/pi-gpu-sandbox-2026-11.md)。Linux（Ubuntu / WSL）専用。

## 位置づけ

- **コマンドの実行は `bwrap` で包み、組み込みファイルツールは `pi-sandbox-toggle` と権限ポリシーで同じ境界を強制する。** pi 本体・LLM の認証・拡張・MCP は外側で動く（信頼するコード）。ファイルの道具（`read`・`write`・`edit`・`grep`・`find`・`ls`）は `bwrap` の外で動くため、`pi-sandbox-toggle` の `tool_call` 境界ガード（Linux カーネル準拠のセグメント単位 symlink 解決で未作成ターゲットの dangling symlink も展開し、`runner.toml` + `runner.local.toml` の `visible` / `hide` / `.git` 保護を強制）と `pi-permission-system` の `path` / `path_write` 拒否で守る。
- 守る対象は、外部の文章に指示された、敵対的でないモデルの危険な操作（うっかりを含む）。悪意のあるコードやモデルは範囲外（環境ごとの隔離の領分。ADR-0027）。
- 旧来の `pis`（pi 全体を Fence で包む）は撤去した（ADR-0037）。docker・compose を内側で使う開発は扱わない（docker を塞ぐ）。

### 隔離の層（どこに境界を引くか）

判断の層（`pi-permission-system`・`cc-safety-net`・`pi-sandbox-toggle`）の下に、実行の隔離が 4 通りある。

| 層 | 何を包むか | LLM の認証 | 例 |
| --- | --- | --- | --- |
| a. pi ごと | pi のプロセス全体 | 内側 | Docker（`pi-less-yolo`）、旧 `pis`（撤去） |
| **b. コマンドの実行だけ（同じホスト）** | pi が起動するシェル。パスはホストのまま | 外側 | **この囲い（`pib`）** |
| c. ツールを別環境へ | ツールの実行先（別の OS・ファイルシステム） | 外側 | `ssh.ts`（公式の例）、Gondolin |
| d. 環境ごと | エージェントも docker も環境の中 | 環境ごと | 専用 WSL・Incus・devcontainer（ADR-0027 の P3） |

```text
pi 本体・LLM 認証・拡張・MCP（外側）
 ├ 組み込みファイルツール境界ガード: pi-sandbox-toggle（PIB_SANDBOX 有効中のみ。symlink / dangling symlink 展開 + visible / hide / .git 保護）
 ├ 判断: pi-permission-system（path / path_write deny + authorizerChain: ["pi-sandbox"]）/ cc-safety-net
 ├ ファイルの道具（read / write / edit / grep / find / ls）→ bwrap の外だが上の境界ガード + path / path_write deny で拒否
 └ コマンドの実行（bash ツール・bg_run・利用者の !・子エージェントの bash）
     → shellPath = pib-shell → pi-sandbox-runner → bwrap（カーネルの namespace）→ bash -c <コマンド>
```

### 起動の選択肢（隔離の強さと手軽さ）

| 起動 | 層 | 守り・手軽さ |
| --- | --- | --- |
| `pi` | 判断だけ | 隔離なし。ホストの認証が見える。docker・Windows 側の実行ファイルも使える |
| `pi-t3`（T3 Code / Linux） | 判断だけ（既定 OFF・台帳 / 明示 opt-in で b） | `PIB_SANDBOX=0` / `off` / `false` は常に `off`（緊急退避口）、`1` / `on` / `true` は常に `1`、`offline` は `offline`。未指定（空）のときはホスト非 Git 台帳 `~/.config/pi-sandbox/opt-in-repos.txt` に現在ディレクトリまたは Git 本体ルート（linked worktree は `git rev-parse --git-common-dir` 解決）が `realpath` 一致したときだけ `PIB_SANDBOX=1` で起動し、未一致・不在・エラー時は既定 `off`（既存スレッドや定期ジョブを妨げない）。有効化時は層 b（物理隔離 + P0 + `pi-sandbox` authorizer による境界内 `ask` 0 回）が効く。未知の値は終了コード 2 で拒否 |
| T3 Code + `pi-sandboxed` | ツールだけを `pib --t3-strict` | [使い捨ての隔離ワーカー](#t3-専用の使い捨て隔離ワーカーpi-sandboxed)。pi の 7 ツールと `!` だけが動き、通信もホームも見えない。再開・委譲・MCP は非対応 |
| `pib` | b | 作業ツリーだけ書き込み可。ホーム・`/mnt`・`/tmp` は空で覆い、設定に書いた所だけ見せる。秘密を隠す・docker 遮断・環境変数のトークンを消す。GPU 可。通信は開いている |
| `pib --offline` | b | `pib` に加えて、通信を丸ごと遮断する（強い設定）。ネットワークが要る作業は、`pib` か `pi` で行う |
| `pi -e <ssh.ts> --ssh root@host:/work` | c | read・write・edit・bash が環境の中で動く。GPU・compose は環境が持つ。環境の準備が要る（[調査記録](../../research/agents/pi-gpu-sandbox-2026-11.md#sshts-によるツール委譲の試験)） |

`pib --help`（日本語の使い方。**pi のヘルプを上書きする**。pi のヘルプは `pi --help`。先頭に置いたときだけ。配備が壊れていても読める）と `pib [--offline] --status`（読み取り専用の診断。囲いが使える状態か、いま効いている設定を見せる）がある。

強さは、起動時に選ぶほか、**セッションの途中でも `/sandbox` で切り替えられる**（[実行中の切り替え](#実行中の切り替え)。[ADR-0040](../../adr/0040-pi-sandbox-session-toggle.md)）。囲いの外が要る作業（`gh`・`git push`・docker・Windows 側の実行ファイル）は、`/sandbox off` か、`pi`（囲いなし）・別のターミナルで行う。エージェントが囲いの外を要求できる昇格の仕組みは作らない（切り替えは利用者が打つ `/sandbox` だけ）。

## 部品

| 部品 | 置き場（source state） | 配備先 |
| --- | --- | --- |
| 囲い（runner） | `home/dot_local/bin/executable_pi-sandbox-runner` | `~/.local/bin/pi-sandbox-runner` |
| シェル（pi の `shellPath`） | `home/dot_local/bin/executable_pib-shell` | `~/.local/bin/pib-shell` |
| 起動 | `home/dot_local/bin/executable_pib` | `~/.local/bin/pib` |
| T3 用の隔離ワーカーの起動ラッパー | `home/dot_local/bin/executable_pi-sandboxed` | `~/.local/bin/pi-sandboxed` |
| 隔離ワーカーの拡張（PoC と共用） | `home/dot_pi/agent/local-packages/pib-bridge/` | `~/.pi/agent/local-packages/pib-bridge/` |
| ホスト専用ゲート | `home/dot_local/bin/executable_pib-handoff` | `~/.local/bin/pib-handoff` |
| ホスト専用ゲートの短縮入口 | `home/dot_local/bin/executable_khron` | `~/.local/bin/khron` |
| ゲート設定（共有） | `home/dot_config/pi-sandbox/handoff.toml` | `~/.config/pi-sandbox/handoff.toml`（chezmoi 管理） |
| ゲート設定（マシン固有） | `home/dot_config/pi-sandbox/handoff.local.toml.example`（見本） | `~/.config/pi-sandbox/handoff.local.toml`（chezmoi 管理外） |
| `shellPath` の設定 | `home/.chezmoitemplates/modify_pi_stock_settings.py.tmpl`（`home/dot_pi/agent/modify_settings.json.py.tmpl` が呼ぶ） | `~/.pi/agent/settings.json` の `shellPath`（Linux だけ。利用者が別の値を書いていれば保つ） |
| 設定（共有） | `home/dot_config/pi-sandbox/runner.toml` | `~/.config/pi-sandbox/runner.toml`（chezmoi 管理。apply で上書きされる） |
| 設定（このマシンだけ） | `home/dot_config/pi-sandbox/runner.local.toml.example`（見本） | `~/.config/pi-sandbox/runner.local.toml`（**chezmoi の管理外**。見本をコピーして作る。任意） |
| 実行中の切り替え（`/sandbox`） | `home/dot_pi/agent/local-packages/pi-sandbox-toggle/`（pi の package。`pi-stock-packages` が Linux だけに入れる） | `~/.pi/agent/local-packages/pi-sandbox-toggle/` |
| 実機の確認 | `scripts/pi_sandbox_selftest.py` | `python3 scripts/pi_sandbox_selftest.py`（リポジトリ直下で実行） |
| 試験 | `test/test_pi_sandbox_runner.py`・`test/test_pib_handoff.py`・`test/test_pib_bridge.py` | — |

Linux 以外へは配らない（`.chezmoiignore.tmpl`）。囲い自体は pi の拡張で包まない（`@yuru7/pi-sandbox` を外した。[ADR-0036](../../adr/0036-pi-sandbox-shell-wrap-and-tool-policy.md)）。囲いの切り替えだけは、ローカルの拡張が行う（[実行中の切り替え](#実行中の切り替え)）。

## T3 サーバ向けの強制隔離入口

`pib --t3-strict` は、T3 のサーバ管理ポリシー（B4）がローカルツールの実行器を起動するための Linux 専用入口。通常の `pib` と異なり、Pi・認証・ホストの設定や MCP は起動しない。`pi-t3` の既定 OFF と既存の手動切替は変えない。入口そのものは呼び出し元の認証や権限付与をしない。

```text
/usr/bin/python3 -I -S /absolute/managed/bin/pib --t3-strict --worktree /resolved/worktree \
    --fixture /managed/executor.py --fixture /resolved/input.json \
    -- /usr/bin/python3 -I /fixtures/0 /fixtures/1
```

- **サーバから渡すもの**: サーバが登録・権限を検証した linked worktree の正規の絶対パス。必要な fixture は 1 ファイルずつ、配備済みの `pib` とシステム Python を固定して argv で渡す。モデル入力の `cwd`・環境・設定からこのポリシーを組み立てず、実行器の入口には `/work` の編集可能なコードを使わない。サーバは実行中そのツリーのホスト側書き手を排他し、管理用のファイル記述子やソケットを標準入出力に渡さない。
- **隔離の範囲**: `/work` だけが永続書き込み可能。fixture は順に `/fixtures/0` などへ読み取り専用で渡し、元パスや親は見せない。入力の symlink・ハードリンク・別マウント、入れ子の Git 領域・特殊ファイルを拒否する。ツリー内の symlink はマウント空間内でのみ解決し、ツリー根の `.git` は空の読み取り専用ファイルで覆う。共有 Git 管理領域はマウントしない。`git diff` など管理領域を使う処理はサーバ側の検収経路に分ける。
- **復旧**: ツリー内にハードリンク・特殊ファイル・入れ子の Git 領域が残ると次回起動も拒否する。成果を維持しながらサーバ・人間側で状態を確認し、不要物を除くかクリーンな作業ツリーを割り当てる。隔離レベルを下げて再試行しない。
- **実行資産**: 信頼済み OS の `/usr/{bin,lib,lib64,include,share}` のうち実在するものだけを読み取り専用で渡す。ここに別プロジェクトのデータを配置しない。システム実行資産配下のサブマウントは空で覆い、覆えなければ起動しない。環境をクリアし、ネットワーク・PID を分離する。マウント元のメタデータを出さないため `/proc` を公開しない。専用 `/tmp` は起動ごとに独立し、子プロセス間だけで共有して終了時に消える。`HOME` も同じ tmpfs 上。GPU デバイス・ホストキャッシュは渡さない。
- **起動結果**: stdout の最初の 1 行を制御フレームに使う。bwrap が必須の名前空間を作成し、隔離内でマウントを確認した後に限り `{"status":"ready"}` を出して実行する。`ready` は隔離成立であり、実行器固有の初期化成功ではない。以後の stdout は実行器のもの。起動前の失敗は `{"status":"error","reasonCode":"…","detail":"…","retryable":false}` と終了コード `125`。フレームが欠ける場合もサーバは失敗扱いとし、通常 `pib` や非隔離実行へ戻さない。`--t3-strict` は最初の引数に固定し、順序を誤った場合も通常 `pib` を起動しない。stderr はサーバ診断用とし、生ログをモデルに転送しない。

**先行配布の境界**: この入口は未有効化で配布し、通常セッションのグローバル権限ポリシーは変更しない。既存の通常 Pi・T3 に対して、この入口が強制境界になったとは扱わない。この入口を使う拡張（`pib-bridge`）を読み込むのは、PoC 専用の起動と、下の使い捨て隔離ワーカー（`pi-sandboxed`）だけで、通常の pi は読み込まない（[ADR-0031](../../adr/0031-evaluate-existing-extensions-first.md) の「期限付き PoC」）。

**有効化の条件**: B4 結合時に、実機で以下を確認してから強制ワーカーを有効化する。

1. bash・組み込みファイルツール・間接実行・サブプロセスを隔離内に閉じ、任意のホスト MCP 経由のアクセスも遮断する。
2. `cwd` ではなくサーバ確定の作業ツリー実体を使い、共有 `.git`・兄弟 worktree・symlink を含む境界を上位スコープで緩和できない。子・孫・再開・再試行にも同じ強制ポリシーを適用する。
3. 共用の `/tmp` を公開せず、隔離セッション専用領域に限定する。
4. 委譲元・対象登録・権限・循環・返却範囲をサーバで検証し、拒否は構造化して即時に返す。非隔離の直読みや無限再試行へ戻さない。
5. 起動器は pi を起動する**前に**、ホスト側の設定・認証・一時ディレクトリ・cwd を対象の作業ツリーの外へ固定し、`JITI_FS_CACHE=0` を付ける。pi は拡張より前にこれらを扱うので、拡張側の事後の検査に頼らない。非強制の PoC（`pib-bridge`）は、起動する人とこの環境を信頼する前提。

通常スレッドは既定 `300000ms` を維持し、同一要求の再試行で期限を延長しない。隔離ワーカーの `ask` は転送せず、即時拒否して不足観測を構造化して返す。これらも B4 結合時に確認する。

## T3 専用の使い捨て隔離ワーカー（pi-sandboxed）

`pi-sandboxed` は、T3 Code の Pi の provider インスタンスに実行ファイルとして指定する、Linux 専用の起動ラッパー。pi の 7 ツールと `!` を、[`pib-bridge`](../../../home/dot_pi/agent/local-packages/pib-bridge/README.md) 経由で [`pib --t3-strict`](#t3-サーバ向けの強制隔離入口) の隔離内に閉じる。対象は**使い捨ての隔離ワーカー**だけで、T3 Code は 1 行も変えない。既存の `pi-t3`・通常の pi・`PIB_SANDBOX` の既定は変えない。

### 強制境界（B4）との違い

これは**サーバ管理の強制境界ではない**。B4 を置き換えず、B4 の有効化の条件（上）も満たさない。

| 項目 | `pi-sandboxed` | B4（未実装） |
| --- | --- | --- |
| 起動条件を決める人 | 利用者が T3 の設定でラッパーを指定する（戻せば通常の pi） | T3 サーバが管理ポリシーで固定する |
| 信頼する相手 | ホストの管理者・利用者が置いた設定とリンク・T3 サーバ・起動する人・専用プロファイル。守るのは隔離内のモデルとコマンドからのホスト | 起動器だけ。下位の設定は緩められない |
| 作業ツリー | T3 管理下の `~/.t3/worktrees/` 配下限定で、根の `.git` が通常ファイルかを検査する（Git への登録は確かめない） | サーバが登録と権限を検証する |
| 再開・子・孫 | 非対応。T3 の MCP（委譲の道具）を渡さない | 同じポリシーを適用する |

### 受け付ける起動

argv は次の表と**完全一致**だけを受け付ける。それ以外（`--session`・`--session-dir`・`--fork`・`update`・重複・並べ替え・値の欠落・未知の指定）は、理由を stderr に出して終了コード `2`。pi の PATH 探索や、通常の pi への切り替えはしない。

| 受け取る argv | 動き |
| --- | --- |
| `--version` | 固定の pi の版を返す |
| `auth check --provider P --json --no-refresh` | 専用プロファイルで確認する。`P` は英小文字・数字で始まる `[a-z0-9._-]`（64 文字まで） |
| `--mode rpc --no-session --offline` と、`--no-approve` を足した形、`--no-extensions --no-tools` を足した形 | probe。拡張もツールも無い pi |
| `--mode rpc [--approve または --no-approve] --extension E` | 新規の本番 RPC |

- `E` は T3 が注入する MCP 拡張だけ。`T3_PI_MCP_EXTENSION_PATH` と完全一致し、`~/.t3/caches/pi-t3-mcp-extension.ts`（T3 の既定の置き場）の通常ファイルであることを確かめたうえで、**読み込まずに引数ごと捨てる**。`T3CODE_HOME` を変えた構成は受け付けない。
- pi に渡す argv は組み立て直す。共通は `--mode rpc --no-approve --no-extensions --no-mcp --no-skills --no-prompt-templates --no-context-files --no-themes`。probe は `--offline --no-session --no-tools` を足し、本番は `--no-builtin-tools --exclude-tools 'mcp__*' --extension <配備した pib-bridge.ts> --session <予約した JSONL>` を足す。
- 環境変数は空から組み立てる。渡すのは `HOME`・`PI_CODING_AGENT_DIR`・`TMPDIR`（いずれも専用）、`JITI_FS_CACHE=0`、`PATH=/usr/bin:/bin`。本番だけ `PIB_BRIDGE_WORKTREE`・`PIB_BRIDGE_PIB`・`PIB_BRIDGE_SESSION_FILE` を足す。T3 の MCP の URL とトークン、`NODE_OPTIONS`・`BASH_ENV`・任意の `PI_*` などは渡らない。
- node と pi は固定の場所から解決する: `~/.local/share/pi-node/current/bin/node`、無ければ `~/.local/share/mise/installs/node/latest/bin/node`。pi は `~/.pi/agent/install/current-version` の版の実体。解決できなければ終了コード `2`。
- 本番の作業ツリーは、**T3 管理下の `~/.t3/worktrees/<プロジェクト>/<名前>` に限る**（手動の worktree は既存の `pib` を使う）。起動した cwd（`PWD` は使わない）がこの 2 階層下で、根に通常ファイルの `.git` があることを確かめる（linked worktree の形。Git への登録は検証しない）。置き場そのもの、プロジェクトの階層、ツリーの中のディレクトリ、置き場の外を指すリンクでは起動しない。
- ラッパー・node・pi・専用ルートがこの置き場の中にあれば起動しない（本番の起動は `pib` と拡張も同じ）。任意のパス同士の重なりは調べない。これらは置き場の外の既定の場所に置き、利用者や管理者が自分で張ったリンクとマウントは信頼する。作業ツリーに対する `pib --t3-strict` のマウントの検査が拒否するのは、対象自身とその配下のマウントだけ。
- pi がホストで読み込むもの（release の実体、拡張の `pib-bridge.ts`・`isolation.ts`・`executor.py`・`package.json`）は、導入先やパッケージの外を指すリンクを受け付けない。

### 専用ルート

`~/.local/state/pi-sandboxed/`（0700）。親から 1 段ずつ `O_NOFOLLOW` で開き、リンクや、専用ルート以下に 0700 でないディレクトリがあれば起動しない。

上の階層（`/`・`/home`・`~`・`~/.local`・`~/.local/state`）は、他の利用者が中身を置き換えられないことを確かめる。

| 上の階層の状態 | 扱い |
| --- | --- |
| root の持ち物で sticky（`/tmp` など） | 通す（持ち主しか改名・削除できない。sticky の例外はこれだけ） |
| 自分か root の持ち物で、グループ・他者が書けない | 通す |
| 自分の持ち物で、グループは書けて他者は書けず（`0775` など）、そのグループが自分だけの主グループ（user private group）、ACL が無い | 通す（umask `002` の既定。WSL の Ubuntu など） |
| 上のどれでもない（他者が書ける `o+w`（自分の持ち物は sticky 付きでも）、共有のグループが書ける、ACL 付きでグループが書ける、他の利用者の持ち物など） | 起動しない |

user private group は、主グループで、同じ GID のグループの登録がすべて利用者名であり、他の構成員も、それを主グループにする他の利用者もいないこと。列挙を無効にした LDAP などの利用者は、この確認で見えない。

| 場所 | 中身 |
| --- | --- |
| `agent/` | 専用プロファイル。`settings.json`（無ければ作る。0600 でなければ起動しない）の `shellPath` は `/usr/bin/false` でなければ起動しない。モデルの認証はここに置く |
| `home/` | `HOME` |
| `sessions/` | 本番の起動ごとに、空の JSONL（0600）を 1 本だけ排他で作る |
| `runs/<ID>/` | 起動ごと（probe・版・認証の確認も）の空の `cwd/` と `tmp/` |

`sessions/` と `runs/` は自動で消さず、起動のたびに増える（動いているセッションが無いときに、人が消してよい）。

### 予約した 1 本の永続セッション

T3 は `get_state.sessionFile` を必要とするので、`pib-bridge` は `PIB_BRIDGE_SESSION_FILE` があるときだけ、その 1 本への保存を許す（解除するスイッチは無い）。

- 起動ラッパーは、予約した直後に、自分の 0600 の通常ファイルであることを確かめる。
- 拡張は起動時に、専用プロファイルの隣の `sessions/` 直下の、ハードリンクの無い自分の通常ファイル（0600）で、作業ツリーの外であることを確かめる。
- `session_start` と、各実行を起動する直前（直列の待ち行列から取り出した後）に、RPC モード・`getSessionFile()` の完全一致・ファイルが元の実体のまま・`getCwd()` が作業ツリーの外・拒否用の `shellPath` を確かめる。一度でも崩れたら、拡張を再読込してもそのプロセスでは戻らず、通知して pi に終了を求める。最初に確かめたファイルの実体もプロセスに残すので、再読込で置き換え後のファイルを基準にしない。
- `new_session`・`switch_session`・`fork`・`clone` は取り消す（`session_before_switch` / `session_before_fork`）。
- `PIB_BRIDGE_SESSION_FILE` が無い起動は、これまでどおり `--no-session` だけを許す。

### 使い方

1. `chezmoi apply` のあと、`~/.local/bin/pi-sandboxed --version` を 1 回実行する（専用ルートを 0700 で作る。祖先の権限で止まったら、上の「専用ルート」の表を確かめる）。
2. `PI_CODING_AGENT_DIR=~/.local/state/pi-sandboxed/agent pi auth login <provider>` で、専用プロファイルを認証する（通常の pi の認証は使わない）。
3. T3 Code の設定で Pi の provider インスタンスを足し、実行ファイルに `~/.local/bin/pi-sandboxed`、launch args は空にする。スレッドは worktree モードで作る（`~/.t3/worktrees/` の外、本体のチェックアウト、手動の worktree では起動しない。`T3CODE_HOME` を変えた構成も非対応）。

### 限界

- 確認したのは、実物の pi 1.12.0 を起動ラッパー経由で RPC から直接動かした範囲（`scripts/pib_poc/poc.py --launcher`。代役モデル、外部通信なし、WSL2、2027-01-02）。**T3 Code との実際の結合と、実際のモデルの認証は未確認**。`~/.t3/worktrees/<プロジェクト>/<名前>` という階層は、この機の T3 の worktree で観察したもので、T3 の仕様としては未確認（違えば終了コード `2`）。
- T3 のスレッドの再開・分岐は非対応。許可表に無い argv は終了コード `2` で止まる（安全側）。T3 が再開時などに実際に渡す形は、結合していないので未確認。
- T3 の MCP のツール、スキル、`AGENTS.md` などのプロジェクトの指示は読み込まれない。
- 隔離内は通信できず、作業ツリーの Git の管理情報も渡らないので Git の操作はできない（[`--t3-strict` の範囲](#t3-サーバ向けの強制隔離入口)）。commit や push は別の経路で行う。

### 再評価と B4 への移行

2027-03 の全体再評価（[ADR-0031](../../adr/0031-evaluate-existing-extensions-first.md)）で、存続・撤去・B4 への移行を決める。次のどれかが起きたら、許可表を広げず、B4 への移行を先に検討する。

- セッションの再開・分岐、子・孫への委譲、または隔離ワーカーから T3 の MCP を使う必要が出た。
- 信頼の前提が成り立たない使い方をする（無人の運用、第三者の入力を流すジョブ、共有の機）。
- T3 か pi の起動の形の変化への追従が繰り返し必要になった。

<!-- 過去の ADR・変更記録から参照される旧アンカーを維持する。 -->
<!-- markdownlint-disable-next-line MD033 -->
<a name="ホスト側-1-語ゲートpib-handoff--ph"></a>

## ホスト側 1 語ゲート（pib-handoff / khron）

`khron` の名前は Khronometric gravity の khronon に由来する。
利用者が囲いの**外**の端末で打つ短い入口。人間の判断が要る手順を 1 ターン 1 札に絞り、生データは AI に渡さない。囲いの印がある起動は、ヘルプも含め終了コード 2 で断る（環境変数による誤操作防止の fail-fast であり、秘密保護自体は `bwrap` の `hide` とホスト側権限の `deny` が担う）。

| コマンド | 役割 |
| --- | --- |
| `khron` / `khron status` | 現在のプロファイル・登録名を表示。実データパスは出さない |
| `khron view [対象]` | 登録コマンドの無毒化済み stdout をリポジトリ直下の `.tmp/inbox/` に投函 |
| `khron check [対象]` | 実データで試運転し、行数・幅を制限したログと結果を利用者の端末に表示 |
| `khron ship [--pr] [--remote <名>] [--base <枝>] [--dry-run]` | `ai/*` は `tachy pr --json`、通常リポジトリは Git で提出（`--pr` で PR 作成）。chezmoi の通常ブランチからは提出しない |
| `khron apply [--chezmoi] [--branch <ai/枝>] [--dry-run]` | 主 worktree で片付け、ゲートを通過した場合だけ chezmoi の安全更新と状態確認を行う |

`khron ship` は dotfiles への提出前に chezmoi の `is-work` を確認する。会社プロファイルや判定不能時は提出しない。
`ai/*` では JSON 契約を検証し、作業ツリー根の `.tmp/inbox/tachy-pr.json` に結果を保存する。

`khron apply` は候補枝があるとき、または対象枝を指定されたときに `tachy cleanup --worktrees --json` を実行する。不正な JSON、cleanup の失敗、または任意の枝の `error` で停止する。
`ai/*` 内からはその枝、`--branch` 指定時は指定された枝の `done` が必要。対象枝を指定しない主 worktree からは、他の枝の `deferred` だけでは止めない。
`--dry-run` は片付けの試算だけを実行し、`mise run safe-update` と `pib --status` は予定を表示する。

- **設定**: `handoff.toml` は共有の既定、`handoff.local.toml` は利用者のホスト固有設定（試験・調査時は `PI_HANDOFF_CONFIG` で基準パスを差し替え可）。同名プロファイルはローカルが上書きし、`views` / `checks` は項目名でマージする。実パス（`path`・`data`・`out_dir`）はローカルにだけ書く。作業ツリー（リンクされた worktree なら本体も）との `path` 一致を最優先し、次に主リポジトリ名（単独リポジトリなら作業ツリー名）で照合する（worktree の末尾 slug 名では照合しない）。`view` / `check` は既定・単一の項目を省略でき、`<プロファイル>:<項目>` で同一リポジトリ内の別プロファイル・項目を明示できる（無関係なリポジトリからは実行できない）。
- **試運転の囲い**: `bwrap --unshare-net` でネットワーク名前空間を分離する。ホスト `/` を丸ごと bind せず、直下のエントリを読み取り専用で重ねる。共有の一時領域・ホームを空で覆い、`runner.toml` と追記の `visible.read` / `visible.write`、作業ツリー（`.tmp/` を含む）と検証済みの Git 管理領域はすべて `--ro-bind`。追加マウントのないルート直下も末尾の `--remount-ro /` で書けなくする。実データは `/data` に `--ro-bind`、`/out` は通常 RAM 上の `tmpfs`。`check` の `out_dir` を指定するなら、runner のマスク領域（ホーム、`/tmp`、`/mnt` など）そのものではなく配下にあり、作業ツリー・可視・秘密・制御・システム領域と交差しない既存ディレクトリに限り、`/out` に書き込み可で重ねる。マスク領域外は通常の囲いからも読み取れるため指定できない。`check` の出力キャプチャは定数メモリの行リングバッファで行い、長大な進捗ログでも途中停止せず完走させる。
- **受け渡しと受容する限界**: `view` は出力量（既定上限 256 KiB、`max_inbox_bytes` で最大 100 MiB）・時間を制限し、空・不正な UTF-8 / JSON・子の失敗を拒否する。サブディレクトリから起動した場合も、投函先は常にその作業ツリー根（`repo.work`）の `.tmp/inbox/` になり、`O_NOFOLLOW` と `dir_fd` で辿って単独の通常ファイルにだけ原子的に置き換える。AI へ生ログや `check` の出力を渡さない。**受容する前提**: 内容の無毒化は登録コマンドの責任であり、作業ツリー内のスクリプトやパッケージを `view` / `check` に登録する場合は AI がそのコードを編集できるため、人間が必要に応じて差分（`git diff`）を確認した上で実行するか、作業ツリー外の固定ツールを指定する（`/run` 配下のホスト IPC ソケットや `/proc/self/mountinfo` も登録コマンドからは見える前提とする）。
- **秘密と信頼境界**: 既定パスの `handoff.local.toml` は runner の `hide.files` と権限の `path` deny で隠し、AI の直接・パス修飾・主要シェル/Python 経由の `khron` / `pib-handoff` 呼び出し（`executable_*` を含む）は `bash` deny（`env` 等の汎用ラッパー経由は床の `ask`）で止める。`ship` / `apply` が直接呼ぶのは作業ツリー内の `PATH` を除いて解決したホスト CLI に限り、`ship` では `GIT_*`・`MISE_*` 環境変数の除去と `MISE_IGNORED_CONFIG_PATHS` で作業ツリーの `mise.toml` 読込も抑止する。ローカル Git 設定の事前検査（`core.hooksPath`・`core.sshCommand`・`core.fsmonitor`・`core.askPass`・`core.gitProxy`・`credential.*`・`protocol.ext.allow`・`gpg.*.program`）および通常 push 時のローカル `.git/hooks/pre-push`・未コミット `.pre-commit-config.yaml` 拒否は多層防御であり、既存のグローバル保護 `pre-push` hook から追跡済み `.pre-commit-config.yaml` への委譲自体は維持するため、利用者が信頼するリポジトリで使う。マウントや投函と同時に悪意あるホストプロセスがパスを付け替える場合までは保証しない。

## 仕組み

### 呼び出し

pi は、シェルを `<shellPath> -c <コマンド>` で起動する（`shellPath` は `settings.json` の設定。pi の bash ツール・`bg_run`（`pi-background`）・利用者の bash（`!`）・子エージェントの bash が、同じ経路を通る。実測は下の「導入と確認」）。

```text
pib-shell -c <コマンド>
  PIB_SANDBOX が空 / 0 / off → /bin/bash -c <コマンド>（普段の pi・明示 OFF。`PIB_ORIG_PATH` があれば元の PATH を渡す）
  PIB_SANDBOX = 1 / on      → pi-sandbox-runner -c <コマンド>
  PIB_SANDBOX = offline     → pi-sandbox-runner --offline -c <コマンド>
  上記以外の値              → 終了コード 2 で拒否（素の bash へ落とさない = fail-closed）
```

`pib`（常時 ON）および `pi-t3`（既定 OFF・opt-in）が `PIB_SANDBOX` を正規化して pi を exec する。`PIB_SANDBOX` の値解釈（`"" | "0" | "off"` = OFF、`"1" | "on"` = ON、`"offline"` = OFFLINE、ASCII 大文字小文字無視・その他はエラー）は `pi-t3`・`pib-shell`・`pi-sandbox-runner`・`pib-handoff`・`pi-sandbox-toggle` で完全に統一している。囲いを通す指定なのに runner が無い場合も、`pib-shell` は素の bash へ落とさず失敗終了する。

**プロジェクト `.pi/` 経由の脱獄・次回起動汚染封鎖**:

- **起動時検査**: `pib`・`pi-t3`（囲い有効時）・`pi-sandbox-toggle` は、`cwd` から親方向（`$HOME` 未満）のプロジェクト `.pi` 設定を検証する。`.pi` 自体の symlink、`.pi/packages`、`.pi/extensions` 自体または配下の symlink・特殊ファイル（上限 4,096 要素の再帰走査）、`.pi/settings.json` および `.pi/extensions/pi-permission-system/config{.local,}.json` の symlink・読めない／非 object JSON、`.pi/settings.json` による `shellPath`（配備 `pib-shell` 以外）・`shellCommandPrefix`・`extensions`・`packages`・`authorizerChain`・`defaultProjectTrust`・`npmCommand`・`selfUpdateCommand` の上書き、ならびに `.pi/extensions/pi-permission-system/config{.local,}.json` による `authorizerChain`・`shellTools` 上書きは、プロジェクト信頼の有無に依らず常に fail-closed で拒否する。一方、①非 symlink のプロジェクト拡張（`.pi/extensions/` 配下の通常ファイル・サブディレクトリ。上限 4,096 要素・symlink 全面禁止のため、`node_modules/.bin/*` 等の symlink や大規模依存ツリーを持つ拡張は配置できない）および `config{.local,}.json` の非 `mcp` 面における `allow` ルールは `${PI_CODING_AGENT_DIR:-~/.pi/agent}/trust.json` で信頼済み（直接 `true`、または明示 `false` 無しで `pi-worktree-trust` と同じ双方向検証を通った信頼済み `<mainRepo>` の正規 Git worktree 内）のプロジェクトに限り許可し（未信頼プロジェクトでは `trust.json` で許可可能である旨を示して fail-closed で拒否）、②`.pi/mcp.json`（非 symlink 通常ファイルかつ既知キー allowlist 内）は全サーバがホスト任意コマンド実行・ホスト環境変数展開を伴わない HTTP/HTTPS `url` 型（`command` 無し、`headers` / `oauth` に先頭 `!` コマンドや `$` 変数展開無し、プロジェクトで禁止された `auth` 無し）または override（`enabled` / `exposure` / `toolExposure` のみ）であれば無条件で許可、有効な `stdio` `command` や `!cmd` / `$VAR` を含む場合は同じく信頼済みのときだけ許可する（通常の `.pi/skills/` 利用、Pi が読まない根の `.mcp.json` の存在、および未信頼プロジェクトでの `deny`/`ask` や `mcp` 面 `allow` 定義は妨げない）。
- **自己書き換え防止と受容する残余境界**: 作業ディレクトリ内の実在する `.pi` ディレクトリ自体と `.pi/settings.json`・`.pi/mcp.json`・`.pi/extensions`・`.pi/packages`・`.mcp.json` は、`git.protect` の値に依らず常に `bwrap` 内で `--ro-bind` により読み取り専用化し（`.pi` 自体をマウントポイント化することで `mv .pi .pi_bak` 退避と直下新規作成も物理封鎖し、実在する非 symlink の `.pi/skills` ディレクトリのみ `--bind` で書き込み可に戻す）、さらに組み込みファイルツール（`write` / `edit`）に対しては `pi-sandbox-toggle`（P0）と `pi-permission-policy.json`（`path_write` deny: `*/.pi`・`*/.pi/{settings.json,mcp.json,extensions,extensions/*,packages,packages/*}`・`*/.mcp.json`）で未作成時を含め作成・編集・退避を禁止する（`.pi`・`.pi/extensions`・各設定ファイルの symlink 拒否により別名ファイル経由の P0 / `path_write` 迂回も防ぐ。リポジトリ自身の `.pi/extensions/pi-permission-system/config.json` 変更は人間が行う）。**受容する残余境界**: `.pi` ディレクトリ自体が最初から不在のリポジトリ（信頼済み `<mainRepo>` から信頼を継承した新規 worktree を含む）では `.git/hooks` 不在時と同様カーネルの事前 `--ro-bind` を張れないため、未信頼プロジェクトでの新規作成は `defaultProjectTrust: "ask"` と上記の起動時検査で次回起動時に拒否し、信頼済みプロジェクトでの `.pi/settings.json` 禁止キー・`.pi/packages`・`authorizerChain`/`shellTools` も起動時検査で拒否する一方、`.pi` 不在の信頼済みプロジェクトにおいて囲い内 `bash` が `path_write` 抽出を通らない形で `.pi/{mcp.json,extensions/**}` を新規作成した場合、次回起動時にホスト側 Pi プロセスで MCP `stdio` または任意拡張コードとして実行されうる（敵対的でないモデルの誤操作防止（[位置づけ](#位置づけ)）の範囲外として P0・`path_write` deny に委ねる。撤去・強化条件: Pi 本体がプロジェクト別拡張・MCP の内容承認ハッシュまたはサンドボックス実行対応を導入したとき）。

囲いを作る前の実行は、作業ツリーや mise/venv の改ざんを受けないよう書き換え不能な場所へ固定する。

- **runner 起動**: `pib-shell` は `#!/bin/bash -p`（`BASH_ENV`・環境関数を無視）で、`/usr/bin/dirname`・`/usr/bin/readlink` を絶対パスで呼び、システムの `/usr/bin/python3 -I -S` で `pi-sandbox-runner` を起動する。
- **bwrap 探索**: runner は `PATH` を使わず `/usr/bin/bwrap`・`/bin/bwrap`・`/usr/local/bin/bwrap` から探す。
- **pi 側の `PATH` 整理**: `pib` は pi 本体に渡す `PATH` から作業ディレクトリ内・相対・空・実体に `:` を含む要素を除き、残す要素も実体パスへ正規化する。除いた結果が空になると `execvpe` が作業ディレクトリの `pi` を実行するため、`pi` は整えた `PATH` から自分で探して絶対パスで起動し、見つからなければ起動しない。元の `PATH` は `PIB_ORIG_PATH` で runner へ渡し、囲い内のコマンドへ `--setenv` で復元する（運び役変数は渡さない）。
- **限界**: 作業ツリー外でエージェントが書ける `PATH` 要素（例: `~/go/bin`）は除かない。`path_write` 対象外は `external_directory` の確認（非 YOLO）に委ねる。

### bwrap の引数（並びはコードに固定。設定では変えられない）

後から重ねた mount が勝つので、並びが意味を持つ。

| 順 | 引数 | 内容 |
| --- | --- | --- |
| 1 | `--die-with-parent --new-session --unshare-pid` | 親が死ねば終わる。端末の入力の注入（TIOCSTI）を防ぐ。PID の名前空間を分ける |
| 2 | `--ro-bind / /`、`--dev /dev`、`--proc /proc` | ルートを読み取り専用で重ね、`/dev` と `/proc` を作り直す |
| 3 | `--tmpfs` で、`/tmp`・`/var/tmp`・`/mnt`・`/media`・`/run/user`・**ホーム**を空にする | ホストと共有しない場所。tmux・X11・ssh-agent のソケット、Windows のドライブ、docker のソケット、ホームの履歴・鍵を見せない。無い場所は覆えない（読み取り専用のルートに作れない）ので飛ばす |
| 4 | `visible.read`（`--ro-bind`）、`visible.write`（`--bind`） | 設定に書いた所だけを、覆ったホームなどの上に重ねる。無い場所は飛ばす。ホームそのものとその親は書けない（エラー）。書いたパスの途中がシンボリックリンクなら（例: `~/papers -> /data/papers`）、実体を重ね、覆われて消えたリンクも `--symlink` で作り直す。リンクの先がまた覆った場所（`/mnt` など）の中なら、その先のリンクも作る。覆っていない場所のリンクは、ルートの重ねに残る。リンクかどうかは実際のリンクで判定し（`.` や `//` は整える）、`..` を含むパスは設定の検証でエラー |
| 5 | `--bind <作業ディレクトリ>` | pi を起動した場所（cwd）だけを書き込み可にする。ホームを含む場所（`/`・ホーム・その親）では起動しない |
| 6 | worktree の git ディレクトリを `--bind` | 作業ディレクトリが git の worktree のとき、共有の `.git` と worktree の領域（下の「git」） |
| 7 | `--chdir <作業ディレクトリ>` | |
| 8 | GPU のデバイスを `--dev-bind` | `gpu.devices`。`auto` は `/dev/dxg`・`/dev/nvidia*` のうち存在するもの。`--dev /dev` の**後**に置く（前だと隠れる。通常の `--bind` は nodev でデバイスを開けない） |
| 9 | 書き込み可で渡る git ディレクトリの**存在する** `hooks`・`config`・`config.worktree`（`git.protect` 有効時）と、作業ディレクトリ内の**存在する** `.pi`・`.pi/{settings.json,mcp.json,extensions,packages}`・`.mcp.json`（常時）を `--ro-bind` し、実在する非 symlink の `.pi/skills` のみ `--bind` で書き込み可に戻す | `git.protect` / 常時制御保護 |
| 10 | 隠す場所（`hide.dirs` / `hide.files` + **ワークスペース内の定型秘密自動マスク**）: ディレクトリは `--tmpfs`、ファイルは `--ro-bind /dev/null` | **`visible` および作業ディレクトリ `--bind` の後**なので、見せた場所の中の秘密（例: `~/.config/git/credentials`）も、個別設定を書いていない任意のリポジトリ内の `.env` / `.cloudflare` 等も自動で隠せる。作業ディレクトリの自動走査は VCS・巨大キャッシュディレクトリ（`.git`・`.hg`・`.svn`・`.venv`・`venv`・`node_modules`・`target`・`__pycache__`・`.mypy_cache`・`.pytest_cache`・`.ruff_cache`・`.tox`・`.nox`・`.next`・`.nuxt`・`.svelte-kit`・`.turbo`・`.parcel-cache`・`.gradle`）と symlink ディレクトリ追跡を除いた上限ガード（50,000 件・深さ 24。上限超過時はマスク漏れ防止のため `RunnerError` で fail-closed 停止、走査不能ディレクトリは stderr に警告）付き BFS で行い、外部・壊れた symlink は絶対にマウントせず、親 `--tmpfs` 配下の子マウントは省いて `bwrap` の `ENOENT` 失敗を防ぐ |
| 11 | `/run/user/<uid>` を空にし、`/run/docker.sock`・`/var/run/docker.sock` を `/dev/null` で覆う | `docker.block` |
| 12 | `--unshare-net`（`--offline` のときだけ）、`--unsetenv <名前>`、`--setenv MISE_STATE_DIR /tmp/pib-mise-state`、`--setenv MISE_TRUSTED_CONFIG_PATHS <work>`（既存値があればコロン連結） | `env.unset` の名前と、`env.unset_patterns` の型に当たるいまの環境変数。`mise` の状態（信頼の記録）をホームの外の使い捨ての場所へ向けつつ、作業ディレクトリの `mise.toml` で `mise` shim が `not trusted` 終了しないよう内側にだけ信頼パスを渡す |
| 13 | `--`、`/bin/bash -c <コマンド>` | |

ホームは空の tmpfs なので、内側から `~/…` に書いても成功するが、外へは届かない（コマンドは終わると消える）。

### git

- 作業ディレクトリが通常のリポジトリなら、`.git` は作業ディレクトリの中にある。9 で `hooks`・`config` を読み取り専用にする。
- **worktree**（`.git` がファイル）は、`gitdir:` の先を信じない（エージェントが書き換えられるため）。git が worktree の登録時に書く **back-reference**（`<gitdir>/gitdir` が、この作業ディレクトリの `.git` を指す）と、`commondir`（`<共有 .git>/worktrees/<名前>` の形）が揃うときだけ、共有の `.git` と worktree の領域を書き込み可で渡す。揃わなければ渡さず、標準エラーに理由を出す（git は動かないが、他の場所は見えない）。
  - **共有の `.git` は、gitdir の位置から決める**: gitdir は `<共有 .git>/worktrees/<名前>` の**直接の子**でなければならず、`commondir` の値は、その位置と一致するかの確認にだけ使う（`commondir` を書き換えて別の git ディレクトリへ向けられない）。
  - **登録情報がエージェントの書ける場所（作業ディレクトリ・書き込み可の `visible`）にあるものは、形が揃っても信じない。** gitdir のディレクトリだけでなく、読む 2 つのファイル（`gitdir`・`commondir`）の実体（リンク先を含む）も調べる。そこに `.git`・`gitdir`・`commondir` を作って自己証明すれば、形の検証を通せるため（祖先に `HEAD` と `objects` がある場所を、共有の `.git` に見せかけて書き込み可にされる）。
  - 共有の `.git` が作業ディレクトリを含む場合も渡さない。
- pi は、**リポジトリの根か、worktree の根**で起動する。サブディレクトリで起動すると、親の `.git` は渡らない。サブモジュール（back-reference が無い）も渡らない。

### ワークスペース内の定型秘密自動マスク（Zero-Config Workspace Secret Rules）

リポジトリごとに設定を追加しなくても、`bwrap`（`bash` 経路における実在対象の `--tmpfs` / `--ro-bind /dev/null` 物理マスク）と `pi-sandbox-toggle` の P0 境界ガード（未作成 `.env` への新規書き込み・直接パス指定・秘密名を対象にする `find` / `grep` の glob パターンの即拒否）、および `pi-permission-policy.json` の `path` deny で次の対象を保護する。なお `bwrap` の外で動く組み込み `grep` / `find` / `ls` に `path="."` と汎用パターンを渡した根起点走査は `.gitignore` 対象外のファイル名・本文を返しうる既知の限界がある（物理マスクは `bwrap` 内の `bash` が担う）。

- **秘密ディレクトリ（任意階層・配下すべて遮断）**: `.cloudflare`・`.aws`・`.gnupg`
- **秘密ファイル（任意階層）**:
  - `.env`・`.env.*`、`.dev.vars`・`.dev.vars.*`（ただし末尾が `.example`・`.sample`・`.template`・`.schema`・`.dist` のテンプレートは読み書き可）
  - `.env.json`・`credentials.json`・`client_secret*.json`・`*service-account*.json`・`.netrc`・`_netrc`・`.npmrc`・`.pypirc`・`*.kdbx`・`*.p12`・`*.pfx`
  - `*.pem`・`*.key`（ただしワークスペース相対の親ディレクトリセグメントに `tests`・`test`・`fixtures`・`testdata` を含むテスト用ダミー鍵は除外。P0 では symlink 解決後の実体パスも照合するため、`tests/` 内からの symlink 迂回も遮断する）

## 設定（`runner.toml`）

既定では、利用者の階層（`$XDG_CONFIG_HOME/pi-sandbox/runner.toml`、無ければ `~/.config/pi-sandbox/runner.toml`）だけを読む。**作業ツリーは探さない**（エージェントが書き換えられるため）。`PI_SANDBOX_RUNNER_CONFIG` で場所を変えたときは、その場所を読む（試験・調査用。信頼できる利用者が指定する前提）。

```toml
version = 1
[gpu]
devices = ["auto"]          # "auto" か /dev/ 以下の絶対パス。無効にするなら []
[visible]                   # 許可リスト: ホーム・/mnt・/tmp・/run/user は空で覆われ、ここに書いた所だけが見える
read  = ["~/.local/share/mise", "~/.gitconfig", "~/.config/git/config"]   # 読み取り専用。~/.config/git は丸ごと見せない
write = ["~/.cache/uv", "~/.npm", "~/.cache/huggingface/hub"]            # 書き込み可（標準のキャッシュ。huggingface は全体にしない）
[hide]                      # visible の中や下の秘密をさらに隠す（hide が勝つ）
dirs  = ["~/.ssh", "~/.config/gh"]   # 空の tmpfs で覆う
files = ["~/.netrc", "~/.git-credentials", "~/.config/git/credentials"]   # /dev/null で覆う
[env]
unset = ["GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"]   # 内側へ渡さない環境変数（拒否リスト）
unset_patterns = ["*_TOKEN", "*_KEY", "*_SECRET", "*PASSWORD*", "BW_*"]   # 名前の型（* と ? だけ。大文字小文字を区別しない）
[docker]
block = true                # compose を内側で使うときだけ false
[git]
protect = true
```

- 設定にするのは、リストとオン・オフだけ。任意の追加引数（`extra_args`）は作らない（抜け道になる）。
- **このマシンだけの追記（`runner.local.toml`）**: `runner.toml` と**同じ場所**に置く任意のファイルで、共有設定に**足す**。chezmoi の管理外なので、`chezmoi apply` で消えず、`chezmoi diff` にも出ない。見本（`runner.local.toml.example`）をコピーして作る。
  - 書けるのは `[hide] dirs` / `files`、`[visible] read` / `write`、`[env] unset`・`unset_patterns`。リストは共有設定の**後ろ**に足し、重複は 1 つにする。`version` は省略できる（書くなら 1）。**データセットなど、このマシンだけの見せたい場所は、ここに足す**（例: `read = ["/mnt/d/datasets"]`）。共有の `hide` は後から勝つので、見せた場所の中の秘密は隠れたまま。
  - **共有設定を緩めるものは書けない**: `[gpu]`（デバイスの公開）・`[docker]`・`[git]`（共有側の `block = true`・`protect = true` を、このマシンだけ false にする抜け道）があれば、起動しない。共有のエントリを消すこともできない。
  - 検証は共有設定と同じ規則。**エントリがあるのに読めない**（壊れたシンボリックリンク・ディレクトリ・権限・UTF-8 でない・構文エラー）ときは、fail-closed（下）。無視するのは、エントリ自体が無いときだけ。有効なシンボリックリンクはたどる。
  - 反映は、次にコマンドを実行したとき（runner は毎回読む）。`chezmoi apply` は要らない。
  - 場所は、共有設定の場所の隣の `runner.local.toml`。作業ツリーは探さない。
- **検証は厳格**: `version = 1`（整数。`true`・`1.0` は不可）が必須。未知のキー・型の誤り・`gpu.devices` の `/dev/` 以外（`/dev/` 自体・末尾の `/`・`//` を含む）・`hide`・`visible` の相対パスや `/`・`~/` そのもの・`..` を含むパス・`env.unset` が環境変数の名前でないものは、エラー。起動時には、`visible` がホームかその親を指す、作業ディレクトリがホームを含む、もエラー。
- **fail-closed**: 設定（共有・このマシンだけの追記のどちらも）が読めない（UTF-8 でない場合を含む）・壊れている、共有設定が無い、使い方が違う（`-c <コマンド>` 以外）、作業ディレクトリが広すぎるときは、bwrap を起動せず終了コード 2。エラーは `pi-sandbox-runner:` で始める。bwrap が無いときは 127。
- 環境変数（試験・調査用）: `PI_SANDBOX_RUNNER_CONFIG`（設定の場所）、`PI_SANDBOX_RUNNER_DRYRUN=1`（exec せずに最終の引数を JSON で出す）。`PIB_SANDBOX`（`pib` が立てる。`1` か `offline`）。

## 実行中の切り替え

`/sandbox`（ローカルの pi の package `pi-sandbox-toggle`。Linux だけ。判断は [ADR-0040](../../adr/0040-pi-sandbox-session-toggle.md)）で、セッションの途中でコマンド実行の囲い（`PIB_SANDBOX`）を切り替え、あわせて組み込みファイルツール境界ガード（P0）と範囲限定の権限連動（P1）を行う。

無条件の全体 `auto-approve` は常時化しない（`/sandbox off` で自動解除できず、囲いの外まで自動承認になるため）。代わりに `@gotgenes/pi-permission-system` の `authorizerChain: ["pi-sandbox"]` リンクを使い、**囲いが試し実行で確認済みの間だけ**作業領域内の通常開発操作（編集・ビルド・`pytest`・`python3 -m unittest`・`ruff`・`mypy`・`git status`・`git diff` 等、ラッパーやクォート済みヒアドキュメント・非実在パス引数を含む）を `ask` 0 回で通し、実在する外部パスの `ask` は自動拒否、明示 `ask`（`gh pr create`・`ssh`・`git rebase` 等）は確認のまま維持する。全体の `auto-approve` が別途必要なときだけ `/permission-system:auto-approve on|off`（または `/permission-system` モーダル）を手動で切り替える。

| 入力 | 動き |
| --- | --- |
| `/sandbox` | 囲いなし → `on`、囲いあり（`on`・`offline`）→ `off` のトグル |
| `/sandbox on` | 囲いあり（通信は開いている） |
| `/sandbox offline` | 囲いあり（通信を遮断） |
| `/sandbox off` | 確認を出し、ターンの切れ目を待ってから囲いを外す |
| `/sandbox status` | シェル隔離・通信状態（online/offline）・組み込みツール制限・承認状態の 4 軸と、試し実行による実効確認を表示する |

フッターに `sandbox: on` / `offline` / `off` を常に出す（起動時に囲いが効いていると確かめられなかったときは `（効いていない）` を併記する）。

### 仕組み

- pi は、コマンドを起動するたびに、pi プロセスの環境変数を読む（bash ツール: `dist/core/tools/bash.js` の `env ?? getShellEnv()`、`bg_run`: `pi-background` の `{...process.env}`。pi 1.5.0）。`pib-shell` は `PIB_SANDBOX` が立っているときだけ囲う。拡張は、pi プロセスの `process.env.PIB_SANDBOX` を書き換えるだけで、囲い自体は変えない（`bg_run`・`!`・子の bash も一緒に切り替わる）。
- **組み込みファイルツール境界ガード（P0）**: `pi-stock-packages` で `pi-sandbox-toggle` を `pi-permission-system` より前に読み込み、`PIB_SANDBOX` が `1` または `offline` の間は `read`・`write`・`edit`・`grep`・`find`・`ls` の `tool_call` を検査する。`pi-sandbox-runner --policy-json` から `runner.toml` + `runner.local.toml` の合成境界を取得してキャッシュし、Linux カーネル（`path_lookupat`）と同じセグメント単位の `lstat` + `readlink` で末端が未作成（`ENOENT`）の dangling symlink まで展開した到達先を判定する。`/proc` のプロセス秘密・経路（`/proc/self/environ`・`/proc/<pid>/{environ,cmdline,mem,maps,root,cwd,fd}` 等）と `hide` は読み書きとも拒否、`write` / `edit` は作業ディレクトリ内（`.git/{config,config.worktree,hooks}` および `.git/modules/**/{config,config.worktree,hooks}` を除く）以外をすべて拒否、`read` / `grep` / `find` / `ls` は作業ディレクトリ・`visible`・Pi ハーネス公開資産（`extensions/*/logs` 等を除く）以外のマスク領域（ホーム・ホスト `/tmp`・`/mnt` 等）を拒否する。設定取得に失敗した場合は fail-closed で拒否する。
- **範囲限定の `authorizerChain` 連動（P1）**: `modify_pi_permission_config.py.tmpl` が Linux の生成 `config.json` にだけ `"authorizerChain": ["pi-sandbox"]` を注入し、`pi-sandbox-toggle` が `permissions:ready` でリンクを登録する。リンクは `mode !== "off"` かつ試し実行（probe）確認済みの間だけ動作し（`off`・未検証・手動 `/sandbox` 切替実行中は常に `defer`）、① `bash` 面の合成フロア（危険な `GIT_*`/`LD_*` 等を含まない `env`、サブコマンド化けを起こさない安全コマンド対象の `xargs`/`find -exec`/`fd -x`、位置引数・`$` を含まない静的 `bash -c` / `sh -c`、クォート外の真のヒアドキュメント）は内側コマンドを剥がして `query.checkPermission("bash", ...)` で再照合し、外部パスを含まず内側が `allow` なら `allow`、`deny` なら `deny`、明示 `ask` や動的展開なら `defer` を返す、② `external_directory*` 面は上流の `nothing-on-disk` ライセンス付き非実在パス引数だけ `allow`（`hide` 該当を除く）とし、`external_directory*` で明示 `allow` されていない実在外部パス（未許可の `/usr/include/*` や `/etc/*` 等を含む）の `ask` は確認を出さず即 `deny` を返す（見せたいデータセット等は `runner.local.toml` の `visible` と必要に応じた権限設定を使う）。上流の `encloseInDelegationEnvelope` により `path` / `path_write` 面の `allow` は構造上も排除される。
- **一度に 1 つ**: 切り替えの途中（確認・idle 待ち・試し実行）に別の `/sandbox` が割り込むと状態と表示が食い違うため、実行中は次の `/sandbox`（`status` を含む）を断る。**起動時の確認と `authorize` の同期**: `authorize` は起動直後の確認（`waitForIdle` を呼ばない）の完了だけを待ち、手動 `/sandbox` 実行中（`/sandbox off` の `waitForIdle` 待機中を含む）はデッドロック防止のため待たずに即 `defer` を返す。
- 囲いを入れるとき: ① `settings.json` の実効の `shellPath` が `pib-shell` の絶対パスそのもの（`~/` の略記は可）で、`HOME` が正規の絶対パスであること（`pib` と同じ規則）を確かめる。② 環境変数を書き換える。③ pi の bash と同じ経路で試し実行し、囲いの内側の印（runner が内側だけに設定する `MISE_STATE_DIR=/tmp/pib-mise-state`）が見えることを確かめる。見えなければ（runner・bwrap・設定が使えない、作業ディレクトリが広すぎる、など）環境変数を元に戻す。
- 囲いを外すとき: 確認を出し（UI が無ければ外さない）、**ターンの切れ目まで待ってから** `PIB_SANDBOX` を消し、`pi-sandbox` authorizer も即座に `defer` へ戻す。全体の `auto-approve` を別途有効にしていた場合は `/permission-system:auto-approve off` で手動解除する旨を通知する。
- **起動時の確認**: 初回起動時（`reason === "startup"`）に `PIB_SANDBOX` が立っていれば、実効の `shellPath` と試し実行で囲いが効いているかを確認する。確かめられなければエラーを通知し、フッターに `（効いていない）` を残して `pi-sandbox` authorizer も無効（`defer`）に保つ。`/reload` では同一プロセスで直前に検証済みのモードと `shellPath` が一致するときだけ検証済み状態を引き継ぐ。
- **`pi-permission-system` の設定ファイルは書き換えない**: 実行時に `config.json` / `config.local.json` へ書き込むことはしない（`authorizerChain` の有無を読むのみ）。
- `pib-shell` は、囲いなしのとき `PIB_ORIG_PATH`（`pib` が保存した元の PATH）を渡す。`pib` で起動して囲いを外しても、venv の `bin` が見える（囲いの中と同じ）。

### 安全上の扱い

- **切り替えは、利用者が打った `/sandbox` だけ。** モデルが呼べる道具は登録しない（試験で固定）。pi プロセスの環境変数は、囲いの内側のコマンドから触れない。
- **拡張のファイル・制御ファイル・`.git` 制御・シェル起動ファイルは `path_write` で拒否する**（`~/.pi/agent/local-packages`・`~/.pi/agent/extensions` 配下の `config.json` / `config.local.json`・`~/.config/pi-sandbox`・`~/.local/bin`・`~/.pi/agent/settings.json`・`*/.git/{config,config.worktree,hooks}`・`~/.bashrc` / `~/.zshrc` 等・`~/.config/shell`）。囲いの外の pi 本体やホストのシェル・git で実行されるコードや設定なので、ファイルの道具で書き換えられると囲いや権限を緩められる。これらの明示 `path_write` deny（および symlink 別名解決での deny）は `test/test_pi_permission_decisions.py` で固定している。
- **全体の自動承認（`auto-approve`）は手動管理**: 範囲限定の `pi-sandbox` authorizer とは別に利用者が `/permission-system:auto-approve on` を入れていた場合、`/sandbox off` を実行しても全体 `auto-approve` は自動解除されない（公開 API が無い）。囲いを外す前に `/permission-system:auto-approve off` で切る。`pib` 自身も `--auto-approve` を自動付与しない。

### 限界

- **素の `pi` から入れた囲いは、`pib` より弱い。** `pib` の起動時の検査（`--no-approve`・`PATH` の整理・`HOME` と制御ファイルの検査）を通らない。プロジェクトの `.pi/settings.json` が `shellPath` を書き換えても、切り替えの時点の確認だけで、その後は検知しない。確実に守る作業は `pib` で起動する。
- 切り替えは**次のコマンドから**。すでに動いている背景ジョブ・子エージェントは、起動時の状態のまま（子は起動時の環境変数を引き継ぐ）。
- 状態は pi プロセス単位で、保存しない。`/new`・`/resume`・`/reload` でも引き継がれ、pi を終えると、起動時の状態に戻る。
- 全体の `auto-approve` の現在の状態は `/sandbox status` には直接表示されない（外部拡張から参照する公開 API が無いため）。確認には `/permission-system:auto-approve status` またはステータスバーの `auto-approve` 表示を使う。
- 試験（`test/test_pi_sandbox_toggle.py`）は、node と pi 本体の代役（および `~/.pi/agent/npm` に `@gotgenes/pi-permission-system` が入っている環境では本物の判定エンジン。CI など未配備環境では実エンジン結合部は未検証）で行う（試験の範囲: 切り替えの順序・試し実行の失敗・起動時の確認・排他制御・`shellPath` と `HOME` の検査・組み込みファイルツールの symlink / dangling symlink / `/proc` 境界・`pi-sandbox` authorizer 判定）。実際の pi 本体プロセス全体・TUI 画面操作は未検証。

### 実機で確かめる項目（未確認）

`chezmoi apply` のあと:

1. `pib` で起動し、`/sandbox status`（`sandbox: on`・内側で動く確認・`auto-approve` 案内）。起動時に `yoloMode` の `no longer read` 警告が出ないこと。
2. `/sandbox`（確認 → `sandbox: off`）。そのあと、`!echo $MISE_STATE_DIR` が空、`bg_run` も囲いなし。
3. もう一度 `/sandbox`（`on`）。`!echo $MISE_STATE_DIR` が `/tmp/pib-mise-state`、`bg_run` も内側。
4. 素の `pi` で起動し、`/sandbox status`（`off`）。`/sandbox on` のあと、`pib` と同じく囲いの内側になる。
5. `/sandbox offline` で、通信が遮断される。
6. 自動承認が必要な場面で `/permission-system:auto-approve on` → `/permission-system:auto-approve off` が独立して機能すること。

## 導入と確認

1. `chezmoi apply` で、上の部品が配備され、`~/.pi/agent/settings.json` に `shellPath`（`~/.local/bin/pib-shell`）が入る（Linux だけ。利用者が別の値を書いていれば保つ）。`shellPath` は全セッション共通の設定だが、`PIB_SANDBOX` が無いときは素の bash なので、普段の `pi` は変わらない。
2. **`pib` で起動する**（`pib --offline` は通信なし）。囲いが効かない状態では**起動しない**。黙って囲いなしで動き、守られているつもりになるのを避けるため。
   - runner・`pib-shell`・設定・bwrap のどれかが無い。
   - 利用者の `settings.json` の `shellPath` が、配備した `pib-shell` の**絶対パスそのもの**（`~/` の略記は可）でない。**別名（シンボリックリンク）は認めない**: 作業ツリーの中のリンクを、囲いの内側から別のシェルへ付け替えられる（pi は値を realpath にせず、そのパスを実行する）。
   - `HOME` と `PI_CODING_AGENT_DIR`（`~`・`~/` の略記は展開して判定）が、**正規の絶対パス**（`.`・`..`・連続する `/`・末尾の `/`・先頭の `//` を含まない）でない。pi は設定のパスを、文字列だけで整える（Node の `join`。`~//x` はホームの下の `x`、`link/../x` は `link` の親の `x`）。OS は、シンボリックリンクを辿ってから `..` を解く。この違いで、pib が検査する設定と pi が読む設定が別になりうる（既定の設定ディレクトリは `HOME/.pi/agent` なので、`HOME` も同じ）。`pib` は pi の解釈を再現せず、**食い違いようのない表記だけを受け付ける**（相対パス・`file://` も不可）。
   - `/usr/bin/python3` が無い（runner は書き換えられないシステムの Python で動かす）。
   - 置き場のディレクトリ（`~/.local/bin`・`~/.config/pi-sandbox`・`~/.pi/agent`・`~/.pi/agent/bin`・`~/.pi/agent/local-packages`・`~/.pi/agent/extensions`）と、制御ファイル（`pi-sandbox-runner`・`pib-shell`・`pib-handoff`・`khron`・`runner.toml`・`runner.local.toml`・`handoff.toml`・`handoff.local.toml`・`~/.pi/agent/settings.json`・`pi-sandbox-toggle`・`pi-permission-system/config.json` / `config.local.json`・pi が直接実行する管理済みの `bin/fd`・`bin/rg`・`bin/pi`）が、リンクなどで既定の位置の外を指している（ファイルの道具の拒否は名前に付くので、リンク先を直接指されると効かない。`runner` 自体は設定のリンクを読めるが、`pib` は起動しない）。
   - `--approve` / `-a` が引数にある。`pib` は pi を**常に `--no-approve` で起動する**。プロジェクトの `.pi/settings.json` は利用者の設定に勝ち、`shellPath` を上書きできる。起動時の作業ディレクトリを検査するだけでは、セッションの再開（`--session`）や `/resume` で別のディレクトリのセッションへ移ったときに、その設定を検査できない。`--no-approve` は、実行時（runtime）に、プロジェクトの `.pi/` の設定・拡張・MCP を読まない（pi の project trust の仕様で、コマンドラインの指定が最優先。実測: 作業ツリーの `shellPath` が、`--no-approve` なしでは効き、ありでは無視された）。**起動時の例外**: セッション保存先の `sessionDir` だけは、信頼の判断より前に読まれる（pi 同梱の文書 security.md の「Understand project trust」）。これは `shellPath` に影響しない。runtime は別の設定管理を、プロジェクトを信頼しない状態で作る（pi 1.5.0 のソースで確認）。**代償**: `pib` の実行では、プロジェクトの `.pi/` の設定（例: データセットを読み取り専用にする権限の設定）が効かない。そういう作業は `pi` で行うか、見せたい場所を `runner.local.toml` の `visible` に足す。
   - 早期の警告として、作業ツリーの `.pi/settings.json` に `shellPath` のキーがあり値が `pib-shell` の絶対パスそのものでない（`null`・`false`・`0` も含む）、または読めない（壊れた JSON・オブジェクトでない・ディレクトリ・不正な文字コード。BOM は pi と同じく取り除いて読む）場合も、起動しない。保証は `--no-approve` が担い、この検査は起動時の作業ディレクトリの誤りを早く知らせるもの。
3. **`pib --status` で、4 軸の状態といま効いている設定を確かめる**（`pi-sandbox-runner [--offline] --status` が本体で、`pib` は配備の検査と「シェル隔離・通信状態（online/offline）・組み込みツール制限・承認状態」の 4 軸要約を足して呼ぶ。bwrap は起動しない）。表示するのは、4 軸の状態・設定の場所・このマシンの追記の有無・通信（開いている／遮断）・GPU・作業ディレクトリ（`.git` を渡せない理由、ホームを含む場所では起動できない理由を含む）・見える場所（読み取り専用／書き込み可）・隠す場所・消す環境変数。`visible` / `hide` の無い場所は黙って飛ばされるので、**存在の印**を付ける: `✓` ある、`-` この PC に無い（共有の既定。入れていない道具が多いので警告しない）、`✗` **このマシンの追記なのに無い**（綴りの誤り。`hide` の綴りの誤りは、秘密を隠せないので特に注意）。使える状態なら終了コード 0、使えないなら 2（理由を列挙する）。runner が、この場所・この設定では起動できないと答えたとき（作業ディレクトリがホームかその親、`visible` がホームを指す、など）も、一覧は出したうえで 2 を返し、`pib --status` の見出しは「使えない」になる。
4. `python3 scripts/pi_sandbox_selftest.py` で、書き込み・見えない場所（ホームの一般ファイル・履歴の `/dev/null` 空化・Windows のドライブ・共有の `/tmp` とソケット）・秘密の隠蔽・git の認証・環境変数・docker・worktree の git・`--offline`・GPU の CUDA カーネルに加え、ダミーファイルによる組み込みツール境界（P0: symlink / dangling symlink 含む）と範囲限定 `ask` ゼロ連動（P1）を確かめる（確認できない項目は SKIP、skip は未検証）。
5. pi を通した確認（2026-11-12、WSL2、pi 1.5.0）: 作業ツリーの `.pi/settings.json` に `shellPath` を置き、`PIB_SANDBOX=1` で `pi -p` を動かした。次の 4 つが、同じ囲いを通った（内側では `/mnt/c` が見えず、`MISE_STATE_DIR` が設定される）。
   - bash ツール（`/mnt/c` のエントリ数 0。ホストでは 19。作業ツリーに書け、`git status` が動く）。
   - `bg_run`（同じく 0）。
   - 利用者の bash（`!` と同じ経路。RPC の `bash`）。TUI での `!` は未確認。
   - 子エージェント（`worker`）の bash（`printenv MISE_STATE_DIR` が `/tmp/pib-mise-state`。ホストでは空。子の返答に基づく）。

## 認証情報の扱い

ホームは空で覆われ、見えるのは `visible` に書いた所だけ。そのうえで `hide` が後から勝つ。観測は 2026-11-12、WSL2。

| 認証情報 | 囲いの内側 | 確認 |
| --- | --- | --- |
| pi の LLM 認証（`~/.pi/agent/auth.json` など） | 見えない。pi 本体は外側で動くので使える | 設計（ホームは覆われる） |
| gh（`~/.config/gh`） | 見えない。内側の `gh auth status` は「未ログイン」 | 実測 |
| git の push（https。`credential.helper = store`） | `~/.git-credentials` は見えず、`~/.config/git/credentials` は `hide` で隠す。内側の `git credential fill` は認証を見つけない（終了コード 128。ホストでは 0） | 実測 |
| ssh 鍵（`~/.ssh`）・ssh-agent | 見えない。agent のソケットは `/tmp`・`/run/user` が空で、`SSH_AUTH_SOCK` も消す | 設計・自己確認 |
| aws・gcloud・kube・docker の設定 | 見えない（ホームは覆われ、`hide` にも入れてある） | 設計（この機は aws CLI が無く、動作は未確認） |
| 環境変数のトークン（`GH_TOKEN`・`GITHUB_TOKEN`・`AWS_*`・`ANTHROPIC_API_KEY`・`BW_SESSION`・`HF_TOKEN`・検索の API キー・`SOPS_AGE_KEY` など。一覧は `runner.toml` の `[env]`） | `env.unset` の一覧の名前と、`unset_patterns` の型（`*_TOKEN`・`*_KEY`・`*_SECRET`・`*PASSWORD*`・`BW_*`）に当たる名前は消える。**どちらにも当たらない名前は渡る**（拒否リスト） | 自己確認（`GH_TOKEN`） |
| シェル履歴・Windows のドライブ | 見えない | 自己確認 |

- **見えないのはコマンドの内側だけ**: pi のプロセス内ツール（`read`・`write`・`edit`・`grep`・`find`・`ls`）は `bwrap` の外にあるため、`pi-sandbox-toggle` の境界ガードと `pi-permission-system` のパス拒否で守る。
  - **実測と対策（2026-11-12 / 2026-12-12 強化）**: `path` deny を `runner.toml` の `hide` と同一集合に固定（試験でずれ検出）し、囲い・pi の制御ファイル・`*/.git/{config,config.worktree,hooks}`・シェル起動ファイル（`~/.bashrc` / `~/.zshrc` / `~/.config/shell` 等）を `path_write` deny にした（[設定](../agent-config-generation.md#permission-system-の設定)）。さらに `PIB_SANDBOX` 有効中は `pi-sandbox-toggle` が `pi-sandbox-runner --policy-json`（`runner.local.toml` の `visible` / `hide` を含む）を読み、末端未作成の dangling symlink も展開して作業領域外・秘密・`.git` 制御領域を拒否する。
  - **残る限界**: ① 素の `pi`（`PIB_SANDBOX` 無し）では `runner.local.toml` の `hide` は参照されない（共有 `runner.toml` 分の `path` deny のみ効く）。② 保護は既定パス固定のため、環境変数で既定外へ変えた設定では `pib` が起動しない。③ ファイルツール実行直前の symlink 付け替え競合（TOCTOU）は OS カーネル名前空間の外であるため防げない（悪意ある並列プロセスは脅威モデル外）。
- **通信は開いている**ので、内側から見えるものは外へ出せる。見える範囲を絞ることで、持ち出せるものを減らす。通信を使わない作業は `pib --offline`。
- **gh・git push・issue / PR の投稿は、内側では認証がなく失敗する。** 利用者が打つ `!gh ...` も囲いの内側なので失敗する。外側が要るときは、`pi` か別のターミナルで行う。`git push` は権限ポリシーで deny され、囲いの内側でも認証が無い（なお `gh` 変更系の `ask` は確認であり防御には数えない）。

## 保証しないこと・限界

- **コマンドの実行だけを包む。** ファイルの道具（`read`・`write`・`edit`）・pi 本体・拡張・MCP サーバーは外側で動く。MCP で GitHub などへ書き込めるものを入れると、囲いの外から書き込める。
- **`/sandbox off` の間は、囲いが無い**（フッターに `sandbox: off`）。切り替えは、利用者の操作。
- **ルートは読み取り専用で見える。** 覆うのは、ホーム・`/tmp`・`/var/tmp`・`/mnt`・`/media`・`/run/user` だけ。それ以外の場所（`/etc`・`/opt`・`/srv`・他のユーザーのホームなど）は読める（書けない）。他のユーザーのホームは、ファイルの権限が守る。
- **通信は無制限**（`--offline` で全遮断。ドメインの許可リストは作らない）。
- **環境変数は拒否リスト。** `env.unset` の名前にも `unset_patterns` の型にも当たらない名前（型に合わない独自の名前など）は渡る。型で消した変数が内側で要るときは、コマンドの前に `VAR=値` を付ける（このマシンだけの追記では、共有の型を外せない）。型は、名前の中の `_TOKEN` などにも当たるので、秘密でない変数が巻き込まれることがある（例: `DOTFILES_RESYNC_HF_TOKEN`。`chezmoi apply` は囲いの外で行うので影響しない）。`--status` に、いま型に当たる変数の名前（値は出さない）が出る。
- **docker を塞ぐので、compose は内側で使えない。** docker 経由で書き込み制限を破れるため（[実測](../../research/agents/pi-gpu-sandbox-2026-11.md#発見)）。塞ぐのは `/run/user` と、`/run/docker.sock`・`/var/run/docker.sock` だけ。ほかの場所のソケット（rootful の podman・containerd など）と、ネットワーク越しの `DOCKER_HOST`（tcp）は塞げない。**ローカル TTS（VOICEVOX ENGINE など）を `pib` から使いたい場合**は、Docker ソケットを内側へ通さず、ホスト側（別端末または `/sandbox off`）で `127.0.0.1:50021` に待ち受けるコンテナを起動しておき、通常の `pib`（`--offline` なし＝ネットワーク名前空間は共有）から `http://127.0.0.1:50021` へ接続する。`pib --offline` ではループバックも含めて遮断される。
- **Playwright の導入済みブラウザ（`~/.cache/ms-playwright`）は `visible.read` で読み取り専用に見せる**（`~/.cache` 全体は見せない）。`chrome-headless-shell` 等の実行バイナリなので `visible.write` には入れず、`pi-permission-policy.json` の `path_write` でも書き込みを拒否する。
- **`/mnt` を覆うので、Windows 側の実行ファイル（`powershell.exe`・`code` など）は内側で呼べない。** `PATH` に `/mnt/c/...` があっても、内側では存在しない。
- **WSL2 の名前解決は、`/mnt/wsl/resolv.conf` だけを見せて保つ。** WSL2 では `/etc/resolv.conf` がそのファイルへのリンクで、`/mnt` を覆うと内側の名前解決が壊れる（npm・pip・curl が `EAI_AGAIN`。2026-11-12 の配備後の確認で発見。`uv` はキャッシュで動くため、先の確認では見つからなかった）。共有設定の `visible.read` に、そのファイル 1 つだけを書いてある（`/mnt/wsl` 全体や Windows のドライブは見せない）。自己確認に「名前解決が内側でも動く」がある。
- **GPU のデバイスをさらす**ため、内側のコードにドライバの入口が開く（攻撃面は広がる。推測）。GPU の使用を制限する機能はない。
- **標準のキャッシュは書き込み可**（`visible.write`）。ホストが後で使う成果物（wheel・hook の環境・モデル）を、内側から差し替えられる。Hugging Face は、認証（`token`・`stored_tokens`）が同居するので、`hub`・`datasets` の下だけにし、認証は `hide` にも入れてある。
- **git の保護は限定的**:
  - 覆えるのは**既存**の `hooks`・`config`・`config.worktree` だけ。`hooks` が無いリポジトリや、`extensions.worktreeConfig` が有効で `config.worktree` がまだ無いリポジトリでは、内側から新規に作れる（ホストの git が後で実行・解釈する）。
  - `core.hooksPath` が作業ツリーの中を指すときは、その先は書き込み可。`info/`・`modules/`・ネストしたリポジトリ・サブモジュールは対象外。
  - 作業ツリーの外の `.git`（サブディレクトリで起動したとき）は渡らない。
- 隠したファイルは、内側から開くと権限エラーになる（空のファイルには見えない）。
- `mise` の状態（信頼の記録）は、コマンドごとの使い捨て（`/tmp/pib-mise-state`）。新しい worktree の信頼は、毎回やり直す。`mise install` は内側ではできない（`~/.local/share/mise` は読み取り専用）。
- `pib` の中で、さらに `pib` や `pi` を起動すると、入れ子の bwrap になる（動くかは未確認）。
- **抽象 UNIX ソケット（X11 の `@/tmp/.X11-unix/X0` など）は、パスを覆っても届きうる**（ネットワークの名前空間を分けていないため）。`pib --offline` は `--unshare-net` で名前空間を分けるので、届かない。通常の `pib` では未確認。
- 検証してから bwrap が mount するまでの間（パス名で渡すため）の競合は、実 bwrap での再現を確かめていない。
- 守るのは「うっかり」と、外部の文章に指示された非敵対的なモデルまで。悪意のあるコードは範囲外。

## 試験

- `uv run --with pytest --no-project pytest test/test_pi_sandbox_runner.py -q`: 設定の検証（このマシンだけの追記の併合・緩める指定の拒否を含む）・引数の組み立て（許可リスト型の並び・worktree の git の検証・hide が visible に勝つ・環境変数・`--offline`）・CLI の fail-closed・`pib` の起動の検査（`shellPath`・プロジェクトの上書き）・`pib-shell`（素の bash・runner への委譲・runner が無いときに素の bash へ落ちない）・実際の bwrap（使える環境だけ）での見える範囲・書き込み・隠蔽・git・環境変数・通信の遮断。CLI と実 bwrap の試験は Linux 以外では skip する（runner は `os.getuid()` と bwrap を使う）。
- `python3 scripts/pi_sandbox_selftest.py`: 実機の確認（上の「導入と確認」）。
- `uv run --with pytest --no-project pytest test/test_pi_sandbox_toggle.py -q`: `/sandbox`（[実行中の切り替え](#実行中の切り替え)）を node で動かす。node と TypeScript の型の除去（`--experimental-strip-types`）が要る（無ければ・Linux 以外は skip）。
