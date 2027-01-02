# 一時対処の一覧

上流（外部ソフトウェア・プラットフォーム）の不具合を避けるために入れた、**いずれ消す**対処の台帳。
一時対処はここに 1 件ずつ登録し、撤去の条件を必ず書く。

## 約束

- コード側の対象（スクリプト・設定・テスト）には `TEMP-REMOVE` を付ける。
  棚卸しは `grep -rn TEMP-REMOVE .`（`.git` を除く）で一覧できる
- 一時対処を足したら、この文書に行と小節を足す。詳細（原因・出典・実測・撤去手順）は小節が正本で、
  コードのコメントは `TEMP-REMOVE` とこの文書への参照だけにする
- 上流が直ったか、不要になったら、コード・テスト・この文書の行と小節を全て消す

## 一覧

| 項目 | 対象 | 撤去の条件 |
| --- | --- | --- |
| [pwsh 7.6.x の更新通知クラッシュ](#pwsh-76x-の更新通知クラッシュ) | `300_windows/run_after_351_pwsh_update_check_off.ps1` | 修正版の pwsh が出て、通知が出ても落ちないと確認できたとき |
| [pi-permission-system の cd 先の誤判定](#pi-permission-system-の-cd-先の誤判定) | `agent-instructions-stock.md` の「確認（ask）」の 1 行（`cd` は絶対パスで書く） | `@gotgenes/pi-permission-system` の修正版が出て、再実験で `cd ~/…` の誤判定が消えたと確認できたとき |
| [tree-sitter-bash の == による改行の飲み込み](#tree-sitter-bash-の--による改行の飲み込み) | `pi-permission-policy.json` の `==` / `=~` の `deny` 4 件と判定表の例 | `tree-sitter-bash` #381 が直った版が拡張に入り、再実験で次の行が独立して判定されるとき |
| [T3 Code の idle 中の完了通知の欠落](#t3-code-の-idle-中の完了通知の欠落) | `agent-instructions-stock.md` の「委譲の作法」の例外 1 項目（同じターンで `subagent_wait`） | 上流の修正を含む T3 Code で、ターンを閉じた子スレッドが完了通知で再開すると実機で確認できたとき |
| [mise の補完登録による compinit の二重実行](#mise-の補完登録による-compinit-の二重実行) | `dot_zshrc.tmpl` の `ZINIT[ZCOMPDUMP_PATH]` | jdx/mise#18253 を含む版の mise に上げ、分離なしでログインしても `.zcompdump` が作り直されないと確認できたとき |

## pwsh 7.6.x の更新通知クラッシュ

PowerShell 7.6.6 は、新版（7.6.7）の更新通知を出すときに `PadRight` の幅が負になり、起動直後に落ちます
（`totalWidth ('-10') must be a non-negative value`）。日本語・中国語ロケールで起きます。落ちると
chezmoi の `.ps1` も走らず、プロファイルも読まれません。

`351_pwsh_update_check_off` が User の環境変数 `POWERSHELL_UPDATECHECK=Off` を設定します（冪等）。
これは更新通知だけを止め、pwsh の更新は止めません。起動済みのプロセスには効かないため、
Zed などは完全に再起動します。既に落ちる PC では、`powershell.exe`（5.1）で `setx POWERSHELL_UPDATECHECK Off` を
1 回実行してから `chezmoi apply` します。

- 出典（2026-10-21 取得）: <https://github.com/PowerShell/PowerShell/issues/28131>（ja-JP の報告と回避策）、
  [#28235](https://github.com/PowerShell/PowerShell/issues/28235)、
  [#28239](https://github.com/PowerShell/PowerShell/issues/28239)
- 実測: 家の PC（ja-JP、pwsh 7.6.6）で、`setx` 後に起動できることを確認。chezmoi スクリプトとしては Windows 実機で未検証
- 反例・未確認: 修正された版は未確認（7.6.7 のソースにも同じ計算が残るという報告が #28237 にある）
- **撤去**: `home/.chezmoiscripts/300_windows/run_after_351_pwsh_update_check_off.ps1`、
  `test_windows_assets.py` の `test_pwsh_update_check_is_disabled`、この小節と一覧の行を削除する。
  各 PC に残る User 環境変数は `[Environment]::SetEnvironmentVariable('POWERSHELL_UPDATECHECK', $null, 'User')` で消す

## pi-permission-system の cd 先の誤判定

`@gotgenes/pi-permission-system` 42.0.0（および 46.1.0 時点でも未修正を確認）は、`cd` の行き先を `~`（`cd ~/…`）や変数（`cd "$DIR"`・`cd $W`）で書くと、
行き先を「不明」として扱い、後続の相対パスをセッションの cwd に結合して判定します。結果は 2 つです。

- **誤った確認（ask）**: cwd に結合した実在しないパスが、作業ツリーの外と判定される。
  `cd ~/<プロジェクト>/docs && ls ../README.md` は、`<プロジェクトの 1 つ上>/README.md` について確認が出る
- **判定の見落とし**: 相対パスが `path` 規則の候補から落ちる。絶対パスで書いた deny（`~/.pi/agent/auth.json` など）は、
  `cd ~/.pi/agent && cat auth.json` では適用されない可能性がある。`cd` の行き先自体は外部ディレクトリとして確認が出るが、
  YOLO が入っていると自動承認になる。pib の囲い（`runner.toml` の `hide`）が同じ秘密を隠す設計だが、囲いが効いているかは未確認（囲いの内側の実測は [pi-sandbox-runner の確認](sandbox/pi-sandbox-runner.md#導入と確認)にあるが、`cd` の経路そのものを検証したものではない）。
  名前だけの規則（`*.env` など）は、候補に残った表記（`.env`・`./config.env`）には適用されるが、
  素の名前（`config.env`）は候補から落ちる

対処は、`agent-instructions-stock.md` の「確認（ask）」に「`cd` は絶対パスで書く（または `git -C`）」の 1 行を足したことだけです。
パッケージは改造しません。配備先 `~/.pi/agent/npm/` は書き込みが deny で、版を上げると上書きされ、維持費が見合わないため
（[ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)）。

- 分類: `cd ~/…` は上流がバグと認めている（修正は PR で提案済み・未マージ）。`cd "$VAR"` は上流の docs が
  「意図して解決しないもの（deliberately does not resolve）」と書く現行の仕様で、修正の予定は出典から読み取れない
- 出典（2026-11-14 取得）:
  [#1083](https://github.com/gotgenes/pi-packages/issues/1083)（2026-10-24 起票、11/1 に `bug`、open）、
  [PR #1084](https://github.com/gotgenes/pi-packages/pull/1084)（open・未マージ。コメント 0 件）、
  同じ症状の報告 [perrin4869/dotfiles#6857](https://github.com/perrin4869/dotfiles/issues/6857)、
  拡張の docs の configuration.md の「What it deliberately does not resolve」。2026-10-28 時点の npm 最新は 42.0.0。2026-12-01 に `46.1.0` の tarball でも未修正を確認
- 実測（2026-12-01、`46.1.0` tarball の `BashProgram.parseSync` によるオフライン実測。`posixPathFlavor` / `win32PathFlavor`）:

  | コマンド | `posixPathFlavor` (`cwd=/home/user/repo`) | `win32PathFlavor` (`cwd=C:\Users\user\repo`) | 判定 |
  | --- | --- | --- | --- |
  | `cd ~/.local/share/chezmoi/docs && ls ../README.md` | `/home/user/README.md` (`read`, `unlocated: "unknown-base"`) | `c:\users\...\docs` (`not-verbatim`) + `c:\users\user\readme.md` (`read`, `unlocated: "unknown-base"`) | **未修正**（#1083 / PR #1084 未取り込み。`cd ~/.pi/agent && cat auth.json` でも `pathRuleCandidates()` は `['~/.pi/agent']` のみで `auth.json` が落ちる） |
  | `cd /tmp/uvp && echo hi > pyproject.toml` | `/tmp/uvp` (`read`) + `/tmp/uvp/pyproject.toml` (`write`, `not-verbatim`) | `/tmp/uvp` (`read`) + `c:\users\user\repo\pyproject.toml` (`write`, `unlocated: "unknown-base"`) | **Windows で継続**（`win32PathFlavor` では MSYS 非マウント `/tmp/...` が `unknown-base` 扱いになり後続相対パスが cwd 結合される） |
  | `cd docs && ls ../README.md` | `externalAccesses: []` | `externalAccesses: []` | 正常（作業ツリー内として外部アクセスなし） |
  | `cd sub && npm test` | `externalAccesses: []`, `suggestBashPattern`: `cd sub*` / `npm test*` | `externalAccesses: []`, `suggestBashPattern`: `cd sub*` / `npm test*` | 正常（42.1.0 #1095 の `cd` arity=2 修正が効き、`cd *` ではなく `cd sub*` を提案） |

- 実測（2026-11-14、YOLO を切った実際のゲート。cwd はプロジェクトの根）:

  | 条件 | コマンド（要点） | 結果 |
  | --- | --- | --- |
  | A | `cd <絶対パス>/docs && ls ../README.md` | 実行された |
  | B | `cd ~/…/docs && ls ../README.md` | 確認が出た（対象は実在しない `…/README.md`） |
  | C | `cd ~/…/docs && ls index.md` | 実行された（素の名前は判定の入力から落ちるため、外部とも判定されない） |
  | D | `cd <絶対パス>/docs && ls ~/.config/opencode` | 確認が出た（`cd` ではなく別のパスが原因） |
  | E | `W=<絶対パス>/docs; cd $W && ls ../README.md` | 確認が出た（B と同じ誤ったパス） |

- 実測（オフライン）: 下の再実験で、`cd <絶対パス> && cat auth.json` の候補は `[<絶対パス>, 'auth.json']`、
  `cd ~/.pi/agent && cat auth.json` の候補は `['~/.pi/agent']` だけだった。
  `cd ~/…/home` の後は、`.env`・`./config.env` は候補に残り、`config.env`・`index.md`（素の名前）は落ちた
- 反例・未確認: A・C は実行されたことだけを見た（確認が出なかったかは、レビューログで未確認）。
  deny が実際に効かないかは、ゲート全体では実行していない（候補から落ちるところまで）。
  Windows・macOS など他の機械での挙動は未確認

### 再実験

拡張の内部 API を読み込むだけで、コマンドは実行しない（版が変わって動かなければ、実際のゲートで確かめる）。

```js
// node repro.mjs（YOLO の状態に関係なく動く）
const H = process.env.HOME;
const root = `${H}/.pi/agent/npm/node_modules/@gotgenes/pi-permission-system/`;
const { createJiti } = await import(`${H}/.pi/agent/npm/node_modules/jiti/lib/jiti.mjs`);
const jiti = createJiti(root + "src/index.ts", { interopDefault: true, alias: { "#src": root + "src" } });
const { BashProgram } = await jiti.import(root + "src/access-intent/bash/program.ts");
const { PathNormalizer } = await jiti.import(root + "src/path/path-normalizer.ts");
const { posixPathFlavor } = await jiti.import(root + "src/path/path-flavor.ts");
const norm = new PathNormalizer(posixPathFlavor, process.cwd());
for (const c of [`cd ${H}/.pi/agent && cat auth.json`, "cd ~/.pi/agent && cat auth.json"]) {
  const p = await BashProgram.parse(c, norm);
  console.log(c, "→", p.pathRuleCandidates().map((x) => x.token));
}
```

直った印は、2 行目の候補に `auth.json` が載ること。実際のゲートでは、`cd ~/<プロジェクト>/docs && ls ../README.md` が確認なしで実行されること。

- **撤去**: 上流の CHANGELOG に #1083 の修正が入った版が出たら、その版を `pi-stock-packages` で上げて、上の再実験で直ったことを確かめる。
  その後、次を消す。
  - `home/.chezmoitemplates/agent-instructions-stock.md` の `TEMP-REMOVE` の行。ただし `cd "$VAR"` は上流の仕様として残る
    （確認が出るだけで誤りではない）ので、行ごと消すか `$VAR` の注意だけに縮めるかは、そのとき利用者に確認する
  - `test/test_pi_stock_config.py` の `test_stock_agents_md_asks_for_absolute_cd_until_upstream_fix`
  - `agent-config-generation.md` の「確認で待たせない方針」④の括弧書き
  - この小節と一覧の行

## T3 Code の idle 中の完了通知の欠落

T3 Code 配下の Pi の子スレッドで、`reviewer` などの Pi ネイティブの子を起動してターンを閉じると、
完了通知が届かず、子の結果を受け取れないことがあります。

- 出典（2027-01-01 取得）: [t3code PR #52911](https://github.com/pingdotgg/t3code/pull/52911)（2026-12-10 マージ）。
  委譲された Pi の子がターンを閉じると、完了通知の前に T3 が Pi のプロセスを終了する不具合を直したもの。
  直した後も、通知が 5 秒の猶予に間に合わなければ旧挙動が残ると、PR 本文に書かれている
- 利用中の T3 Code（`0.1.18` 系）にこの修正が入っているかは**未確認**。手元の欠落が同じ原因かも未確認
- 対処: T3 Code のツールがあるセッションでは、ターンを閉じず同じターン内で `subagent_wait` を呼ぶ。
  [`forceTopLevelAsync`](agent-config-generation.md#pi-subagents-の設定) は外さない（前景の子には権限確認機構が載らない）
- 併せて、監査の `reviewer` が終わらず親が待ち続けないように、実行期限（`timeoutMs: 900000`、暫定 15 分）と
  やり直し 1 回までの上限を指示に置いた。`subagent_wait` の戻り値を待つ期限とは別で、これも指示であり強制ではない
- 実測（2027-01-01、T3 配下の子スレッド、`pi-subagents@0.91.0`、`reviewer` 1 件）:
  子の質問で待機が一度戻り、返信の直後の待機も「attention required」ですぐ戻った。呼び直すと完了まで待て、
  同じターン内に完了通知で最終報告を受け取れた。`subagent_wait` の戻り値は要約と結果ファイルの場所だけで、
  `subagent_status` の `view: "transcript"` では最終報告の本文も読めた。ターンを閉じた場合の欠落は、この回では再現していない
- 限界: 指示であり強制ではない。待つ間、親は別の作業へ移れない。`bg_run` など、子以外の背景の通知は対象外（未確認）
- **撤去**: 上の修正を含む版の T3 Code で、子スレッドに `reviewer` を起動させてターンを閉じ、
  完了通知で再開して結果を受け取ることを確認する（完了が速い子と遅い子の両方）。その後、次を消す
  （「監査の実行期限」の項目は自動では消さず、残すかをそのとき見直す）。
  - `home/.chezmoitemplates/agent-instructions-stock.md` の `TEMP-REMOVE` の例外の項目
  - `test/test_pi_stock_config.py` の `test_stock_agents_md_waits_in_turn_under_t3_until_upstream_fix`
  - `agent-config-generation.md` の「常設の委譲の指示」の例外の記述
  - この小節と一覧の行

## mise の補完登録による compinit の二重実行

mise 2026.12.15 の `hook-env`（`mise activate zsh` が呼ぶ）は、ツールの補完を登録する前に
`compdef` が無ければ `compinit -i` をその場で走らせます。`.zshrc` はほかに zinit の遅延読み込み
（`wait'0b'` の `zicompinit`）でも `compinit` を走らせます。両方が既定の `~/.zcompdump` を使うと、
fpath の中身が違うため毎回互いに作り直し、2 回ともフル実行になります。最初のプロンプトが遅れ、
直後の打鍵もしばらく反映されません（SSH で WSL に入ったときに目立ちました）。

対処は、zinit 側のダンプを `ZINIT[ZCOMPDUMP_PATH]`（zinit の設定項目）で `${ZDOTDIR:-$HOME}/.zcompdump-zinit` に
分けることです。`compinit` は 2 回走りますが、補完ファイルの構成が変わらない通常のログインでは、どちらも
キャッシュを読むだけになります（初回や補完を足したときは作り直します）。mise の動きは変えません。
一時対処の間は、機ごとに設定した zinit のダンプの場所もこの値で上書きします。
`run_onchange_after_020_zinit_completions.sh` は、同じ `ZDOTDIR` で実行すれば両方のダンプを消します。

- 出典（2027-01-02 取得）: [jdx/mise#18253](https://github.com/jdx/mise/pull/18253)（2027-01-02 マージ。`mise activate` の補完登録を
  明示指定だけにする）。同日の最新リリース v2027.1.1 には含まれない。
  [zinit の README](https://github.com/zdharma-continuum/zinit#customizing-paths) の `ZINIT[ZCOMPDUMP_PATH]`
- 実測（2027-01-02、WSL2、mise 2026.12.15。擬似端末で対話ログインした中央値。対処は一時の `ZDOTDIR` で再現）:

  | 項目 | 対処前 | 対処後 |
  | --- | --- | --- |
  | 最初のプロンプト | 707 ms | 313 ms |
  | プロンプトの 0.1 s 後に打った 1 文字が出るまで | 431 ms | 38 ms |
  | ダンプが作り直されたログイン | 14/14 回 | 0/14 回 |

  最初の precmd 後の補完の登録（2026 件）と mise のツール補完の関数は、対処前と一致した
- `zsh -i -c exit` では遅延読み込みが走らないので、この遅さは測れません（同じ機で約 0.2 s でした）
- 選ばなかった案
  - mise の読み込み前に何もしない `compdef` と空の `_comps` を置く: 49 ms 速い（264 ms）が、mise が空の退避値を
    保持して、後の解除処理が本物の補完を消しうる。zinit の遅延読み込みが動かない場合に仮の定義が残る
  - `experimental = false`: mise 全体の設定を変える
  - 上流のリリースを待つ: それまで遅いまま
- **撤去**: #18253 を含む版へ mise を上げたあと、次を消して対話ログインを 2 回行い、2 回目で
  `~/.zcompdump` の更新時刻が変わらないことを確かめる。各機に残る `.zcompdump-zinit` は消してよい
  - `home/dot_zshrc.tmpl` の `TEMP-REMOVE` の行と `ZINIT` の 2 行
  - `test/test_shell_startup.py` の `test_zshrc_gives_zinit_a_compdump_apart_from_mise`
  - `shell.md` の「zsh の起動時間」の該当の項
  - この小節と一覧の行

## tree-sitter-bash の == による改行の飲み込み

`tree-sitter-bash` は、コマンドの引数の `==` / `=~` で行が終わると、改行を越えて後ろを引数の正規表現として読みます。
`@gotgenes/pi-permission-system` はこの構文木でコマンドを分解するため、次の行の `deny` が効かなくなります。

- 出典（2026-12-31 取得。#381 は 2026-12-12 起票）:
  [tree-sitter-bash #381](https://github.com/tree-sitter/tree-sitter-bash/issues/381)（open）、
  修正案の [PR #380](https://github.com/tree-sitter/tree-sitter-bash/pull/380)（マージされずに close）
- 実測（`46.1.0`・`tree-sitter-bash` 0.25.1。判定エンジンに渡しただけで実行していない）: `echo ==` + 改行の後の
  `git push`・`sudo`・`chezmoi apply`・`git commit --no-verify` が `allow`。`echo ---`・`echo '=='` なら `deny` のまま
- 対処と限界は [permission-system の設定](agent-config-generation.md#permission-system-の設定)の「`==` / `=~` で行を終える形の `deny`」。
  エージェント指示の「区切りの出力」の行は、上流が直った後も書き方の約束として残してよい
- **撤去**: 修正版の `tree-sitter-bash` を含む拡張の版へ上げ、判定表の `echo ==` + 改行の例を、ガードの 4 件を外しても
  `deny`（次の行の規則）になると確認する。その後、ガードの 4 件・誤爆を記録した例・この小節と一覧の行・仕様の該当の項を消す
