# pi の機能は既存の評価を先にし、自作は最後の手段にする

- **ステータス**: Accepted
- **日付**: 2026-11-09（2026-11-29 例外一覧同期）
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
| pi 実行囲い（`pib`・`pib-shell`・`pi-sandbox-runner`、[ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md)） | 拡張型は `bg_run`・`!` が抜け、既存 CLI は WSL で遅い | 3 スクリプト 約 1,043 行・試験 2,603 行。追従は `shellPath` 1 点 | pi 本体が同等 sandbox を標準搭載したとき | 2026-11-12 |
| 実行中切替 `/sandbox`（`local-packages/pi-sandbox-toggle`、[ADR-0040](0040-pi-sandbox-session-toggle.md)） | 公開拡張は bash ツール限定で GPU 非対応。標準切替が無い | 拡張 約 270 行・試験 約 460 行。追従は `shellPath`・`createLocalBashOperations` の 2 点 | pi 本体が実行中切替の sandbox を持ったとき | 2026-11-15（2026-12-01 簡素化） |
| `pi-permission-explain` フォーク（`local-packages/pi-permission-explain`） | `Ctrl+E` で説明表示時に未回答タイマーを止めたい | 約 443 行（上流 0.1.1 への改変 3 点） | 上流が同等修正を取り込んだとき | 2026-11-15 |
| `t3-usage-status`（`local-packages/t3-usage-status`） | T3 Code 入力欄バナーに費用・CH%・使用率を出す既製品が無い | 拡張 約 100 行・試験 約 300 行 | T3 Code 本体が費用・CH%・使用率を表示したとき | 2026-11-19 |
| `pi-copilot-image-guard`（`local-packages/pi-copilot-image-guard`） | Pi 設定だけでは枚数制限できず既製拡張は現在画像も省く | 拡張 1 ファイル・依存なし・単体/模擬試験 | Pi と Copilot 経路に同等対策が入ったとき | 2026-11-27 |
| T3 用ラッパー `pi-t3`（`home/dot_local/bin/executable_pi-t3`、旧 ADR-0042） | T3 の WSL サーバが `shellenv.sh` の任意変数を渡さない | スクリプト 12 行・試験 13 件（Linux/WSL 専用） | T3 上流（#16703 相当）が login shell 環境を取り込んだとき | 2026-11-22 |
| 運用 CLI 群（`tachy`・`scripts/ai_pr.py`・`isolated_smoke.py`・`chezmoi_safe_update.py`、[ADR-0044](0044-github-app-auto-merge-and-3os-ci.md)・[ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md)） | `gh` に App/Bot 認証＋保護検査入口が無く、chezmoi に隔離スモーク＋自動切り戻しが無い | Python 標準ライブラリのみ＋単体・状態遷移試験 | `gh` / pi / chezmoi 本体が同等機能を標準提供したとき | 2026-11-27〜29 |

### T3 用ラッパー `pi-t3`（旧 ADR-0042）の要点

- 方式: `#!/bin/bash -p` で `~/.config/shell/shellenv.sh`（`wslenv.sh`・`userenv.sh` 含む）を stderr へ逃がして読み込み、`exec pi "$@"` する（`set -e` なし、空/相対 `HOME` は読まない）。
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

### 今後の見直し条件

- 導入した公開 package で事故または事故寸前が起きたとき。
- 例外の自作が 3 件を超えたとき（既製品への置き換え可否を再評価する）。
  - 2026-11-18: 4 件時点で再評価し維持を決定した（[監査記録](../research/agents/harness-optimization-audit-2026-11.md)）。
  - 2026-11-29 時点: 8 件（2026-11-19 の `t3-usage-status` 追加以降の全体再評価は未実施・利用者判断待ち）。

## 関連 ADR

- [ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md): 実行囲いの最小自作
- [ADR-0037](0037-retire-custom-profile-and-other-harnesses.md): 旧自作基盤と他ハーネスの撤去
- [ADR-0040](0040-pi-sandbox-session-toggle.md): 実行中切替拡張の最小自作
- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): 運用 CLI（`tachy` / `ai_pr.py`）の根拠
- [ADR-0045](0045-stage3-smoke-promotion-and-safe-update.md): 安全更新 CLI の根拠
