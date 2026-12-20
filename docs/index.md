# ドキュメント入口

Windows / Ubuntu / WSL / macOS の dotfiles と pi 設定（権限・MCP・スキル・サンドボックス）を chezmoi で管理するリポジトリの文書索引。
導入手順は [README](../README.md)、文書共通の用語は [用語集](spec/glossary.md) を参照する。

## カテゴリ別の入口

情報を役割と読み手で 4 分割している（[ADR-0010](adr/0010-exploratory-spec-driven-docs.md)）。

| カテゴリ | 答える問い | 主な読み手 | 入口 |
| --- | --- | --- | --- |
| 仕様・運用 | 今どうなっているか | 利用者（俯瞰） | [仕様・運用一覧](spec/index.md) |
| 探索・変更案件 | いま何を進めているか | 利用者 | [活動中・終了案件](change/index.md) |
| 設計判断（ADR） | なぜその選択をしたか | エージェント | [現行 ADR 一覧](adr/index.md) |
| 調査記録 | いつ何を観測したか | 利用者 | [調査記録一覧](research/index.md) |

## 目的から探す

### 導入・日常運用

| 目的 | 文書 |
| --- | --- |
| リポジトリ構成・chezmoi スクリプト順を知る | [プロジェクト構造](spec/structure.md) |
| `inconsistent state` の source 側残骸を掃除する | [source 側の残骸の掃除](spec/structure.md#source-側の残骸の掃除) |
| chezmoi スクリプトが作るキャッシュ・状態を知る | [スクリプトが作るキャッシュ・状態](spec/script-artifacts.md) |
| mise・pi・Herdr を導入・更新する | [CLI の導入と管理](spec/cli-management.md) |
| シェルの起動契約・マシン固有設定・`pi-t3` を知る | [シェル](spec/shell.md) |
| C++ 単一実行（`runcpp`）・VS Code 設定を知る | [開発環境](spec/dev-environment.md) |
| Raspberry Pi / WSL / Windows 固有の仕様を見る | [Raspberry Pi](spec/platform-raspberry-pi.md)・[WSL](spec/platform-wsl.md)・[Windows 管理者権限](spec/windows-admin.md)・[Windows 設定](spec/windows-settings.md) |
| T3 Code を Tailscale / 会社 PC でリモート接続する・設定を探す | [T3 Code のリモートアクセス](spec/t3code-remote-access.md)（[設定の入口](spec/t3code-remote-access.md#t3-code-の設定の入口)） |
| sops + age を導入・復旧する | [秘密情報の管理セットアップ](spec/sops-age.md) |
| エラーを切り分ける・スクリプトを再実行する | [トラブルシューティング](spec/troubleshooting.md)・[導入と適用](spec/troubleshooting-bootstrap.md) |
| 一時対処と撤去条件を確認する | [一時対処の一覧](spec/temporary-workarounds.md) |

### 開発・検証・PR 自動統合

| 目的 | 文書 |
| --- | --- |
| 開発環境を準備して検証する（`verify` / `verify:all`） | [開発ガイド](spec/development.md) |
| `tachy` による `ai/*` PR 統合・`main` 昇格・安全更新を知る | [全体パイプライン仕様](spec/automation-pipeline.md)（[仕様図 HTML](spec/automation-pipeline.html)） |
| 3 OS CI・Docker cold start・PowerShell テストを知る | [テストと検証の仕組み](spec/testing.md) |
| chezmoi 本体の落とし穴を調べる | [dotfiles-ops の chezmoi 参照資料](../.agents/skills/dotfiles-ops/references/chezmoi.md) |

### pi・MCP・スキル・安全性

| 目的 | 文書 |
| --- | --- |
| pi の設定生成・所有権・権限ポリシーを知る | [pi の設定の生成と所有権](spec/agent-config-generation.md) |
| pi のスラッシュコマンドを調べる | [pi のスラッシュコマンドの早見](spec/pi-commands.md) |
| MCP サーバ（`websearch`・`webfetch`・AgentCore）を設定する | [MCP サーバの設定](spec/mcp-servers.md)・[Web 検索](spec/web-search.md) |
| 予備ハーネス Claude Code の設定を見る | [Claude Code の設定](spec/claude-code.md)・[ADR-0037](adr/0037-retire-custom-profile-and-other-harnesses.md) |
| スキル（`imozuru`・`away-shift`・`sdd-docs`・frontmatter）を見る | [スキル frontmatter](spec/skill-frontmatter.md)・[imozuru](spec/imozuru.md)・[away-shift](spec/away-shift.md) |
| 秘密情報の保護方針と実行境界を知る | [セキュリティ](spec/security.md)・[サンドボックス総覧](spec/sandbox/index.md) |
| pi の実行囲い（`pib`・`/sandbox`）や専用 WSL2 隔離を使う | [pi-sandbox-runner](spec/sandbox/pi-sandbox-runner.md)・[隔離 GPU サンドボックス](spec/sandbox/wsl-sandbox.md) |

## 運用ルール

- **重複を避ける**: 同じ説明を 2 か所に書かず正本へリンクする。活動中の案件は [案件の索引](change/index.md) が正本。
- **配置の判断**: 未決着の複数候補は `change/`、実測や観測は `research/`、設計理由は `adr/`、現在の動き方は `spec/` へ置く。
- **セッション限りの状態は書かない**: 作業途中の復帰記録は `session-ops`（`session_recall.py`）や圧縮が担い、`docs/` に固定パスを書かない。
- **旧自作基盤の復元**: 2026-11-12 に撤去した旧 custom プロファイル・`pis`・kcage 等の文書はタグ `archive/custom-harness-2026-11-12` に残っている（[ADR-0037](adr/0037-retire-custom-profile-and-other-harnesses.md)）。
