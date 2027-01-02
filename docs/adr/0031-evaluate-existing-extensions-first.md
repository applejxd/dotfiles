# pi の機能は既存の評価を先にし、自作は最後の手段にする

- **ステータス**: Accepted
- **日付**: 2026-11-09（2026-12-01 例外 8 件の再評価を実施・記録、2026-12-12 `pib` 囲いにホスト専用ゲート `ph` を統合記録）
- **決定者**: applejxd
- **結論**: 機能が要るときは標準機能・既存 package・公開 package・skill/MCP の順に評価し、自作は理由・維持費・撤去条件・利用者の明示承認が揃う例外に限る。AI の提案には「作らない案」を必ず含める。

## 統合元の旧 ADR

| 旧 ADR | 日付 | 元の決定 | 統合後の扱い |
| --- | --- | --- | --- |
| ADR-0016 | 2026-10 | 拡張は自作を基本にする（撤去済み） | 本 ADR で置き換え済み |
| ADR-0031 | 2026-11-09 | 既存評価を原則とし、自作を最後の手段にする | 本 ADR として維持 |
| ADR-0042 | 2026-11-22 | T3 Code 用 pi ラッパー `pi-t3` を最小自作として配備する | 自作例外の 1 件として本 ADR の例外一覧と仕様へ統合 |

## コンテキスト

- 背景: 過去の自作基盤（フルガード・`pis`・隔離環境・PR ビューアなど）は約 1,400 ファイルに肥大し、保守が本来の開発を圧迫した（[ADR-0037](0037-retire-custom-profile-and-other-harnesses.md) で撤去）。
- 問題: 「第三者のコードを使わない」と「安全に運用する」を混同し、AI が「堅牢にするには」に答えて例外網羅の自作へ誘導する構造になっていた。
- 制約: 公開 package には供給網リスクがある。版の固定・権限の確認・初回の使い捨て試用・実行時の網でリスクを下げる必要がある。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 既存評価を原則にし、自作は条件つきの例外にする | 保守対象が最小になり、上流追従に集中できる | 供給網リスクの対策と既製品の妥協が要る | 採用 |
| 2. 自作を基本にする（旧 ADR-0016） | 細部まで自前で制御できる | 保守が開発を圧迫し、自作のバグも自前で負う | 却下 |
| 3. 公開 package を無審査で導入する | 導入が速い | 供給網リスクと権限の逸脱を見落とす | 却下 |

## 決定事項

選択肢 1 を採用する。

### 1. 機能が要るときの探索順序

次の順に探し、探した記録なしに自作しない。

1. pi 本体の標準機能・設定（設定項目・キーバインド・テーマ・組み込み MCP）。
2. すでに入れている package の設定・機能。
3. 公開 package（拡張・スキル）を評価して導入する。
4. skill + CLI、または既製 MCP サーバで足りるか検討する。
5. 最小限の自作（下の 3 をすべて満たす場合のみ）。

### 2. 導入時の評価と対策

- 評価観点: 目的との適合、保守状況、利用実績、権限範囲（通信・ファイル・子プロセス・環境変数）、ライセンス、依存量を出典付きで記録する。
- 版の固定: `npm:<名前>@<版>` で固定し、`home/.chezmoitemplates/pi-stock-packages` で管理する。
- 初回試用と権限: 使い捨てディレクトリとダミー鍵で試し、`permission-system` の規則と併せて配備する。

### 3. 自作を許す条件（4 点すべて必須）

1. 探索順序 1〜4 で満たせない理由を記録した。
2. 維持費の見込み（規模・追従する上流・試験）と撤去条件を記録した。
3. 公式の拡張点だけを使う最小構成にした（pi 拡張はローカル package 形式）。
4. 利用者が明示的に承認した。

### 4. AI への常設ルール

- 提案には必ず「作らない案」（既存機能・設定・スキルで足りる案）を含める。
- 使用頻度と維持費を評価に入れ、例外を網羅する過剰設計へ進まない。

## 例外として残す自作の一覧

各自作部品の根拠・維持費・撤去条件を次に整理する。

| 自作部品 | 理由 | 維持費 | 撤去条件 | 承認日 |
| --- | --- | --- | --- | --- |
| 家の検索 MCP（`home/dot_config/agents/websearch/`） | 無料枠フォールバック・秘匿検査・SSRF 対策を揃えた既製 MCP が無い | 核＋MCP 層 約 1,655 行・試験 914 行 | 同等要件の既製 MCP が現れたとき | 2026-11-08 |
| pi 実行囲い・境界ゲート（`pib`・`pib-shell`・`pi-sandbox-runner`・`pib-handoff`・`ph`、[ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md)） | 拡張型は `bg_run`・`!` が抜け既存 CLI は WSL で遅い。ホスト越境ゲートも既製 runner（`mise`・`just` 等）には `runner.toml` 同期・逆転 RO `bwrap`・`O_NOFOLLOW` 投函・実パス秘匿が無く、新スキル化や即興ワンライナー案は引き算で却下 | 5 スクリプト 約 2,250 行・試験 約 3,590 行（`pi-sandbox-runner` の境界組み立てを共用）。追従は `shellPath` 1 点 | pi 本体が同等 sandbox とホスト境界ゲートを標準搭載したとき | 2026-11-12（2026-12-12 `ph` 追加） |
| 実行中切替 `/sandbox`（`local-packages/pi-sandbox-toggle`、[ADR-0040](0040-pi-sandbox-session-toggle.md)） | 公開拡張は bash ツール限定で GPU 非対応。標準切替も `bwrap` 連動のファイル境界・範囲限定 authorizer も無い | 拡張 2 ファイル（`index.ts`・`policy.ts`）＋単体/E2E 試験。追従は `shellPath`・`createLocalBashOperations`・`registerAuthorizer` の 3 点 | pi 本体が実行中切替の sandbox を持ったとき | 2026-11-15（2026-12-12 P0/P1 整備） |
| `pi-permission-explain` フォーク（`local-packages/pi-permission-explain`） | `Ctrl+E` で説明表示時に未回答タイマーを止めたい | 約 443 行（上流 0.1.1 への改変 3 点） | 上流が同等修正を取り込んだとき | 2026-11-15 |
| `t3-usage-status`（`local-packages/t3-usage-status`） | T3 Code 入力欄バナーに費用・CH%・使用率を出す既製品が無い | 拡張 約 100 行・試験 約 300 行 | T3 Code 本体が費用・CH%・使用率を表示したとき | 2026-11-19 |
| `pi-copilot-image-guard`（`local-packages/pi-copilot-image-guard`） | Pi 設定だけでは枚数制限できず既製拡張は現在画像も省く | 拡張 1 ファイル・依存なし・単体/模擬試験 | Pi と Copilot 経路に同等対策が入ったとき | 2026-11-27 |
| `pi-worktree-trust`（`local-packages/pi-worktree-trust`） | Pi 本体の `trust.json` は親階層探索のみで外部 Git worktree（`~/.t3/worktrees/…` 等）へ信頼を引き継げず、RPC モードでは対話確認も出せない | 拡張 2 ファイル・依存なし・子プロセス起動なし・Node 単体試験 | Pi 本体または T3 Code が信頼済みリポジトリの Git worktree への trust 継承を標準提供したとき | 2026-12-09 |
| T3 用ラッパー `pi-t3` / `pi-t3.cmd`（`home/dot_local/bin/executable_pi-t3`・`pi-t3.cmd`、旧 ADR-0042） | WSL サーバに `shellenv.sh` の任意変数が届かず、Windows では旧 `mise\shims` 経由の多段起動・未 trust 即死を避け単体 `pi.exe` へ直結するため | bash スクリプト＋CRLF バッチ各 1 ファイル・単体試験 | Linux は T3 上流（#16703 相当）が login shell 環境を取り込んだとき、Windows は全機の単体 `pi.exe` 移行完了時 | 2026-11-22（2026-12-08 Windows 追加） |
| 運用 CLI 群（`tachy`・`merge_gate.py`・`isolated_smoke.py`・`chezmoi_safe_update.py`、[ADR-0044](0044-github-app-auto-merge-and-3os-ci.md)・[ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md)・[ADR-0046](0046-github-flow-t3-mcp-and-three-color-merge-gate.md)） | `gh` に App/Bot 認証＋保護検査入口や決定論的 3 色検問が無く、chezmoi に隔離スモーク＋自動切り戻しが無い（`tachy` は `merge_gate.py` へ段階縮退予定） | Python 標準ライブラリのみ＋単体・状態遷移・形式検証試験 | `gh` / T3 Code / pi / chezmoi 本体が同等機能を標準提供したとき | 2026-11-27〜29（2026-12-18 `merge_gate.py` 追記） |

### 期限付き PoC: `pib-bridge`（サンドボックス Step 0、2027-01-02）

Pi の 7 ツール（`read`・`write`・`edit`・`grep`・`find`・`ls`・`bash`）と `!` を、`pib --t3-strict` の隔離内だけで実行できるかを確かめる試作（`local-packages/pib-bridge`）。通常の pi・`pi-t3`・`PIB_SANDBOX` の既定は変えず、`pib` 本体と T3 Code は変更しない。恒久の例外ではないので上の一覧と件数（9 件）には数えない。恒久化するときは 10 件目として数え、下の全体再評価を行う。

- **探索記録**: pi 本体に組み込みの隔離は無い。既存の `pib`（`shellPath`）は `bash`・`bg_run`・`!` だけを包み、`pi-sandbox-toggle` はホストで動くファイルツールをパス判定で止める。pi 公式の Gondolin 拡張例はツールを micro-VM へ回せるが、QEMU と追加の依存が要り、`--t3-strict` の境界（linked worktree の検証・共有 `.git` の遮蔽）は使えない。pi 全体をコンテナへ入れる方式は、認証の受け渡しを含む大きな切り替えになる。作らない案（現状の権限判定のまま）では、この問いに答えが出ない。
- **維持費**: 拡張約 500 行（TypeScript）とヘルパー約 280 行、PoC・試験 約 1,400 行。追従は pi の拡張 API（`registerTool`・`user_bash`・`getSettings`・組み込みツールの置き換え）と出力の上限、`pib --t3-strict` の ready 行。pytest ZIP の版と SHA-256 は固定で、更新は手動。
- **撤去条件**: 隔離の判定が次の段階（T3 のサーバ管理の実行器など）へ置き換わったとき、PoC が不採用になったとき、pi 本体が全ツールを含む隔離を標準で持ったとき。遅くとも 2027-03 の全体再評価で、恒久化か撤去かを決める。撤去は `local-packages/pib-bridge`・`scripts/pib_poc`・`test/test_pib_bridge.py`・`home/dot_local/bin/executable_pi-sandboxed` と、`verify.py`・`.chezmoiignore.tmpl`・[仕様](../spec/sandbox/pi-sandbox-runner.md)の記述を消す。
- **承認**: 利用者が Step 0 PoC の作成を承認した（2027-01-02）。恒久化は未承認。

#### T3 専用の使い捨て隔離ワーカー（案 A、2027-01-02）

上の PoC を T3 Code のスレッドから使えるようにする起動ラッパー `pi-sandboxed` を足し、`pib-bridge` に予約した 1 本だけの永続セッションを加える（[仕様](../spec/sandbox/pi-sandbox-runner.md#t3-専用の使い捨て隔離ワーカーpi-sandboxed)）。期限付き PoC の範囲のままで、例外の件数には数えない。

- **範囲**: 使い捨ての隔離ワーカーだけ。T3 Code のフォークは 0 行。セッションの再開・分岐・委譲は非対応。境界（argv の許可表・作業ツリーの外・T3 の MCP を渡さない）は緩めない。
- **作業ツリーは T3 管理下の `~/.t3/worktrees/` 配下限定**（手動の worktree は既存の `pib` を使う）。任意のパスを受け付けて、管理領域と重ならないことを一般に証明する方式は、マウントやリンクの構成ごとに抜けが残り、独立監査が通らなかったので削除した。
- **B4 との差**: サーバ管理の強制境界ではなく、ホストの設定（管理者と利用者が置くリンク・マウントを含む）・T3 サーバ・起動する人・専用プロファイルを信頼する。B4 の有効化の条件は満たさない。
- **探索記録**: pi と T3 Code には、起動の形を固定して隔離する設定が無い。T3 の launch args だけでは `--session`・環境変数・cwd を固定できない。作らない案（PoC の手動起動のまま）では、T3 のスレッドで使えない。T3 Code の改修と B4 は、上流への追従かサーバ側の実装が要る。
- **維持費**: 起動ラッパー約 390 行、拡張の追加約 180 行（TypeScript 全体で約 670 行）、試験・PoC の追加約 1,100 行。追従は T3 の起動の argv と MCP 拡張の置き場、pi の CLI 引数・マネージドインストールの配置・セッションのイベント。実物の pi での確認は `scripts/pib_poc/poc.py --launcher`。
- **撤去条件と移行**: 上の PoC の撤去条件に加え、2027-03 の全体再評価で存続・撤去・B4 への移行を決める。再開や委譲が必要になった・信頼の前提が崩れる使い方をする・起動の形への追従が繰り返し要る場合は、許可表を広げず B4 への移行を先に検討する。
- **承認**: 案 A の実装を依頼し、監査を受けて作業ツリーの置き場限定を追加で承認（2027-01-02）。恒久化は未承認。

### T3 用ラッパー `pi-t3`（旧 ADR-0042）の要点

- 方式: `#!/bin/bash -p` で `~/.config/shell/shellenv.sh`（`wslenv.sh`・`userenv.sh` 含む）を stderr へ逃がして読み込み、`PIB_SANDBOX` を正規化（既存スレッドや定期ジョブの `gh`/`git push`/`systemctl --user` 等を止めないよう未指定時は既定 `off` の opt-in 運用とし、明示 `1`/`on`/`offline` 時のみプロジェクト `.pi` 設定の安全検証を実施）したうえで、マネージド実体 `node` または `exec pi "$@"` で起動する（`set -e` なし、空/相対 `HOME` は読まない）。
- 却下案: `userenv.sh` のみ読込（`LC_ALL`/`AWS_REGION`/`LD_LIBRARY_PATH` が欠ける）、T3 インスタンス環境変数への静的複写（機ごとの二重管理）、t3code fork パッチ（上流追従費増）。
- 詳細仕様と実測: [シェルの `pi-t3` 節](../spec/shell.md#t3-code-から起動する-pi-の入口-pi-t3)。

### `t3-usage-status` の探索要約（2026-11-19）

- 調査範囲: pi 1.5.2 の RPC 仕様（`setFooter` は無効、`setStatus` のみバナー反映）、既存 `pi-show-token-rate@0.3.0`（TPS/TTFT のみ）、npm/pi.dev の約 220 件から 37 件を `npm pack` で精読。
- 結果: 最も近い `pi-context-stats@1.4.0` は CH% が status に出ず TUI でも二重表示になるため不採用。他候補も費用または最新 CH% が欠けていた。

## 決定の確認方法

- [x] スキル `pi-extension-dev` と `AGENTS.md` に既存評価優先の順序を反映した
- [x] `home/.chezmoitemplates/pi-stock-packages` で全公開 package の版を固定している
- [x] 例外として残す自作ごとに理由・維持費・撤去条件・承認日を記録した

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 保守対象が抑えられ、AI の提案が「既存活用・作らない案」優先になる |
| 悪い結果 | 公開 package の供給網リスクを版固定と権限で抑える運用が残る |
| 中立 | 既製品への置き換え可否を下の見直し条件で定期点検する |

### 例外 8 件の再評価（2026-12-01）

見直し条件（「例外の自作が 3 件を超えたとき」）に対し、2026-11-18（4 件時点）以来となる全 8 件の棚卸しを 2026-12-01 に実施した。現時点で撤去条件を満たした部品はなく、**全 8 件を維持**する（撤去候補は 0 件）。

| # | 自作部品 | 2026-12-01 の上流・既製品確認 | 判定 | 次期見直し条件 |
| --- | --- | --- | --- | --- |
| 1 | 家の検索 MCP（`home/dot_config/agents/websearch/`） | 無料枠フォールバック（Web 4 段・論文 4 段）＋秘匿検査＋SSRF 防止を単体で満たす既製 MCP は未確認。保守負荷は低く稼働中 | 維持 | 主要検索プロバイダの仕様破壊・無料枠終了、または同等要件の既製 MCP 出現時 |
| 2 | pi 実行囲い（`pib`・`pib-shell`・`pi-sandbox-runner`） | [Pi v1.7.0 リリース](https://github.com/earendil-works/pi/releases)（2026-11-27）および [README](https://github.com/earendil-works/pi) で「組み込みの権限・サンドボックス機構は持たない」方針が継続。`shellPath` 1 点追従のまま維持 | 維持 | Pi 本体が `bg_run`・`!`・子の bash・WSL GPU を含む標準 sandbox を搭載したとき |
| 3 | 実行中切替 `/sandbox`（`local-packages/pi-sandbox-toggle`） | Pi 本体に実行中切替 sandbox は未搭載。2026-12-01 に `yoloMode` 連動を撤去し、その後 P0（組み込みファイルツール境界・ワークスペース定型秘密ガード）と P1（`authorizerChain: ["pi-sandbox"]` 連動）を統合して維持（[ADR-0040](0040-pi-sandbox-session-toggle.md)） | 維持 | Pi 本体が実行中切替・ファイルツール境界連動の sandbox を持ったとき、または `pib` 撤去時 |
| 4 | `pi-permission-explain` フォーク（`local-packages/pi-permission-explain`） | 上流 [rkshrksh/pi-permission-explain](https://github.com/rkshrksh/pi-permission-explain)（npm `0.1.1`、2026-09-30 公開）は更新停止状態（計 2 コミット）で、タイマー停止・日本語化・`config.local.json` 上書きは未取り込み | 維持 | 上流または `@gotgenes/pi-permission-system` 本体の annotator seam が同等機能を取り込んだとき |
| 5 | `t3-usage-status`（`local-packages/t3-usage-status`） | T3 Code 本体には Usage 画面（`mod+u`）はあるが、入力欄バナーにセッションごとの CH%・費用・コンテキスト使用率を常時並べる機能は未統合（提案 [pingdotgg/t3code#40885](https://github.com/pingdotgg/t3code/pull/40885) は 2026-11-22 に Closed、かつ費用を含まない） | 維持 | T3 Code 本体が入力欄バナーでセッション単位の費用・CH%・コンテキスト使用率を表示したとき |
| 6 | `pi-copilot-image-guard`（`local-packages/pi-copilot-image-guard`） | [Pi v1.7.0](https://github.com/earendil-works/pi/releases) でもモデル側 `inputLimits` による送信前画像削減・中止は未搭載。既製 `Aaalice233/pi-image-budget`（現在ターン画像も削減・3 コミット）および `@lazco/pi-image-budget@0.1.1`（AGPL-3.0・現在ターン超過時の中止や Copilot Gemini 限定が無い）は要件と不整合 | 維持 | Pi 本体・Copilot 経路・MIT 等の既製拡張が、履歴のみ省略＋現在ターン超過中止をモデル限定で提供したとき |
| 7 | T3 用ラッパー `pi-t3`（`home/dot_local/bin/executable_pi-t3`） | T3 Code の login shell 環境補完 PR [pingdotgg/t3code#12494](https://github.com/pingdotgg/t3code/pull/12494) は Closed。PR [#21819](https://github.com/pingdotgg/t3code/pull/21819)（2026-10-19）記載のソース調査でも standalone server は `PATH` と `__MISE_DIFF` のみ取得で、`shellenv.sh` の任意変数は未継承。単一ファイル（`shellenv.sh` 読込・`PIB_SANDBOX` 正規化［既定 OFF、opt-in 時のみ `.pi` 検証］・実体 `node` 起動）で維持 | 維持 | T3 Code サーバが login shell の任意環境変数と標準 sandbox 起動を取り込むようになったとき |
| 8 | 運用 CLI 群（`tachy`・`isolated_smoke.py`・`chezmoi_safe_update.py`） | `gh`（App/Bot 認証＋CODEOWNERS 保護検査入口）および `chezmoi`（隔離スモーク＋自動切り戻し）に同等標準機能は未確認。標準ライブラリのみで稼働中 | 維持 | `gh` / pi / `chezmoi` 本体が同等の安全自動化ゲートを標準提供したとき |

- 規模の観測: 例外群のうち UI・ラッパー系（`pi-t3`・`t3-usage-status`・`pi-copilot-image-guard`・`pi-permission-explain`）は各 1〜2 ファイルで疎結合。維持費の中心は検索 MCP（`websearch` / `xsearch`）・`pib`（`pi-sandbox-toggle` の P0/P1 境界を含む）・運用 CLI 群の 3 系統であり、旧自作基盤（約 1,400 ファイル）のような肥大化は起きていない。
- 未確認の注記: T3 Code の最新 nightly における入力欄バナー表示や全環境変数継承の非公開変更、および npm 上の未発見の新規 `pi-package` までは網羅していない。

### 今後の見直し条件

- 導入した公開 package で事故または事故寸前が起きたとき。
- 例外の自作が 3 件を超えたとき（既製品への置き換え可否を再評価する）。
  - 2026-11-18: 4 件時点で再評価し維持を決定した（[監査記録](../research/agents/harness-optimization-audit-2026-11.md)）。
  - 2026-12-01: 8 件時点で全体再評価を実施し、全 8 件の維持を決定した（上の「例外 8 件の再評価（2026-12-01）」）。
  - 2026-12-09: `pi-worktree-trust` を 9 件目の例外として追加した（全体再評価は次の 10 件到達または定期トリガーで実施する）。
  - 2026-12-12: 既存の `pi 実行囲い`（ADR-0036）の人間側入口として `pib-handoff` / `ph` を統合した（新スキル作成は見送り、例外総数は 9 件を維持）。
- 次回の全体再評価トリガー: 例外が **10 件に達したとき**、または **前回評価（2026-12-01）から 3 か月経過したとき**（2027-03 目途）、または Pi / T3 Code のメジャー更新時。

## 関連 ADR

- [ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md): 実行囲いの最小自作
- [ADR-0037](0037-retire-custom-profile-and-other-harnesses.md): 旧自作基盤と他ハーネスの撤去
- [ADR-0040](0040-pi-sandbox-session-toggle.md): 実行中切替拡張の最小自作
- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): 運用 CLI（`tachy` / `ai_pr.py`）の根拠
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): 安全更新 CLI の根拠
