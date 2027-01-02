# pib-bridge（ローカル・サンドボックス Step 0 PoC）

pi の `read` / `write` / `edit` / `grep` / `find` / `ls` / `bash` と `!` を、起動時に 1 件へ固定した linked worktree の `pib --t3-strict` 内だけで実行する。**PoC 専用**で、通常の pi・`pi-t3`・`PIB_SANDBOX` の既定は変えない（`pi-stock-packages` に載せないので、通常の pi は読み込まない）。

使う起動は 2 つで、セッションの扱いだけが違う。

| 起動 | セッション | 誰が起動条件を固定するか |
| --- | --- | --- |
| Step 0（下の「起動」） | 保存しない（`--no-session`） | 起動する人 |
| T3 専用の使い捨て隔離ワーカー（[`pi-sandboxed`](../../../../../docs/spec/sandbox/pi-sandbox-runner.md#t3-専用の使い捨て隔離ワーカーpi-sandboxed)） | 予約した 1 本だけに保存（`PIB_BRIDGE_SESSION_FILE`） | 起動ラッパー |

## 前提（脅威モデル）

Step 0 の PoC は**強制の仕組みではない**。守るのは、隔離内で動くモデルとコマンドからのホストだけで、次は信頼する。

- pi を起動する人（管理者）。
- 起動時のホスト側の設定と環境。`PI_CODING_AGENT_DIR`（中の `auth.json` などの実体を含む）・cwd・`TMPDIR` は、対象の作業ツリーの外の専用の場所にする。`JITI_FS_CACHE=0`（拡張の変換キャッシュを使わない）も付けることを勧める。

pi は認証・設定・変換キャッシュ・`cwd/.pi` を拡張より前に扱うので、起動時の環境の誤りは拡張からは防げない。拡張の起動時の検査は、指定の誤りを一部見つける補助で、境界ではない。

Step 1（T3 のサーバの起動器）では、これを前提にせず起動器が固定する（[pi-sandbox-runner の有効化の条件](../../../../../docs/spec/sandbox/pi-sandbox-runner.md)）。

## 起動

Step 0 の手順。T3 から使うときは `pi-sandboxed` が起動条件を組み立てるので、手で指定しない。

**RPC モード（`--mode rpc`）だけで使う。** TUI は、拡張の再読込に失敗すると標準の描画（`edit` の差分の下見）がホストのファイルを読むため。RPC 以外の起動では、拡張は全操作を拒否して終了を求める。

PoC 専用の pi の設定ディレクトリを作り、`settings.json` の `shellPath` を実行を拒否するものにする。拡張が読み込めなくなった場合（再読込の失敗など）も、`!` がホストのシェルで動かないようにするためで、この値でなければ拡張は全操作を拒否する。

```bash
mkdir -p /使い捨て/agent /使い捨て/tmp && echo '{"shellPath": "/usr/bin/false"}' > /使い捨て/agent/settings.json
cd /使い捨て/agent   # pi の cwd は、必ず対象の作業ツリーの外にする

PI_CODING_AGENT_DIR=/使い捨て/agent \
TMPDIR=/使い捨て/tmp JITI_FS_CACHE=0 \
PIB_BRIDGE_WORKTREE=/絶対パス/linked-worktree \
PIB_BRIDGE_PIB="$HOME/.local/bin/pib" \
pi --mode rpc --no-extensions --no-builtin-tools --no-approve --no-mcp --exclude-tools 'mcp__*' \
   --no-skills --no-prompt-templates --no-context-files --no-session \
   --extension "$HOME/.pi/agent/local-packages/pib-bridge/src/pib-bridge.ts"
```

- ホストの pi が実行・読み書きする場所（`pib`・この拡張・pi の cwd・設定ディレクトリ）は、すべて対象の作業ツリーの外にして、リンクを含まないパスで指定する。中にあると、隔離内から中身やリンクを書き換えて、ホストで実行・変更させられる。拡張は違反を拒否するが、pi は拡張を読み込む前に `cwd/.pi` を改名するので、cwd は起動する側で守る。
- セッションは保存しない（`--no-session`）。保存先の途中のリンクを隔離内から向け替えられると、ホストの書き込み先が変わるため。`PIB_BRIDGE_SESSION_FILE` の無い起動で保存すると、拡張は全操作を拒否して終了を求める。
- `PIB_BRIDGE_SESSION_FILE`（`pi-sandboxed` が指定する）があるときは、専用プロファイル（`PI_CODING_AGENT_DIR`）の隣の `sessions/` に予約した 1 本への保存だけを許し、`new_session`・`switch_session`・`fork`・`clone` を取り消す。保存先が違う・置き換えられた・cwd がツリー内、のいずれかで、全操作を拒否して終了を求める。拡張の「ツリー内」は正規のパスで判定する。作業ツリーの場所は `pi-sandboxed` が T3 管理下の `~/.t3/worktrees/` 配下に限るので、この指定を手で付けて起動しない（手動の worktree は既存の `pib` を使う）。
- この設定ディレクトリには通常の pi の認証が無いので、モデルの認証はそこで別に用意する。
- `PIB_BRIDGE_PYTEST_ZIP`（任意）: `scripts/pib_poc/build_pytest_zip.py` で作った ZIP を `/fixtures/1` として渡す。
- 設定が無い・不正なら、7 ツールと `!` はすべて失敗する（標準のツールやシェルへ戻さない）。
- 起動の引数を省くと、pi の他のツールや拡張が隔離の外で動く。この拡張は 7 ツール以外の呼び出しを拒否するが、他の拡張が host で行う処理までは止められない。

## 動き

| 部品 | 役割 |
| --- | --- |
| `src/isolation.ts` | `pib --t3-strict` を 1 回ずつ直列に起動し、ready 行をバイト単位で照合する。欠落・不正・起動の期限超過・`125`・起動失敗は隔離エラー。実行の期限は ready から数える。中断と期限超過は子孫の消滅まで確かめ、確認できなければ以後を拒否する |
| `src/pib-bridge.ts` | ツールと `!` の登録 |
| `executor.py` | 隔離内でファイル操作を行う（`/fixtures/0`） |

## 制限

- UTF-8 のテキストだけ。出力は末尾の 50 KB 弱、検索は走査件数に上限がある。画像は読めない。
- `!` の出力は、終了後にまとめて表示する（逐次表示すると、大きい出力を pi がホストの一時ファイルへ書くため）。
- `.git` は空の読み取り専用になるので、隔離内で Git は使えない。
- コマンドがツリー内にハードリンク・特殊ファイル・入れ子の `.git` を作ると、以後の呼び出しはすべて拒否される（ホスト側で取り除くまで）。
- ホストの絶対パスは使えない（ツリーの根からの相対で指定する）。
- 終了や子孫の消滅を確認できない実行があると、その pi のプロセスでは以後の実行を拒否する（pi を起動し直す）。
- pi が `session_shutdown` を出さずに強制終了した場合、実行中の隔離内コマンドは終わるまで残り得る（未対策）。

試験: `uv run --with pytest --no-project pytest test/test_pib_bridge.py -q`。実機の測定: `uv run --no-project python scripts/pib_poc/poc.py --pi <dist/cli.js>`（起動ラッパーは `--launcher`）。
理由・維持費・撤去条件は [ADR-0031](../../../../../docs/adr/0031-evaluate-existing-extensions-first.md)。
