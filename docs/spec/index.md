# 仕様・運用

現在有効な構成・セットアップ・運用手順を領域別にまとめる。
読み手は利用者（エージェントが実装した機能や運用ルールを俯瞰する正本。[ADR-0010](../adr/0010-exploratory-spec-driven-docs.md)）。

[ドキュメント一覧へ戻る](../index.md)

## 環境・OS・シェル

| 文書 | 内容 |
| --- | --- |
| [プロジェクト構造](structure.md) | ディレクトリ構成、chezmoi スクリプト順序、残骸掃除フック、対応 OS |
| [CLI の導入と管理](cli-management.md) | mise による CLI 管理、pi の導入と更新、家の機だけの AI CLI（`agy`・`codex`・`copilot`）、Herdr、external 取得 |
| [シェル](shell.md) | 起動契約、`drypi` / `superpi`、`pi-t3`、マシン固有設定、zsh・PowerShell プロファイル |
| [開発環境](dev-environment.md) | C++ 単一ファイル実行（`runcpp`）、VS Code 拡張、`code-exam` |
| [Windows の管理者権限](windows-admin.md) | 管理者作業を 1 回の UAC に集約する仕組み（`309_admin`・winget scope） |
| [Windows の設定](windows-settings.md) | 電源・Tailscale・7-Zip・広告抑止・シェル既定値・Windows Terminal |
| [WSL](platform-wsl.md) | WSL の時刻同期、リモート SSH（Tailscale） |
| [Raspberry Pi への導入](platform-raspberry-pi.md) | ヘッドレス 64bit Pi 向け分岐（ruby プレビルド・clang・OOM 対策・GUI 削除） |
| [Tailscale の導入](tailscale.md) | macOS / Linux への Tailscale 導入（`applejxd` 限定・未ログイン） |
| [T3 Code のリモートアクセス](t3code-remote-access.md) | T3 Code の設定の入口（リンク集）、Windows / WSL の固定ポート（3773/3776）と Tailscale Serve（4433/8443） |

## 開発・CI・セキュリティ

| 文書 | 内容 |
| --- | --- |
| [開発ガイド](development.md) | 環境準備、検証選択（`verify` / `verify:all`）、Windows 検証、ブランチ運用、`krun` |
| [main への自動統合と端末安全更新パイプライン](automation-pipeline.md) | `tachy` による `ai/*` 統合、3 OS 隔離スモークと `ci-gate`、端末の自動切り戻し（[仕様図 HTML](automation-pipeline.html)） |
| [決定論的 3 色信号機検問（`merge_gate.py`）](merge-gate.md) | GitHub Flow（単一 `main`）＋ T3 Code 標準 MCP の出口 2 扉検問（🟢/🟡/🔴、会社 PC・自宅共通）と `tachy` 段階縮退の仕様 |
| [テストと検証の仕組み](testing.md) | 3 OS CI、Windows / PowerShell テスト、Docker cold start ハーネス |
| [セキュリティ](security.md) | Bitwarden / sops による秘密保護対象、SSH 鍵・HF login、実行境界の原則 |
| [秘密情報の管理セットアップ（sops + age）](sops-age.md) | age 鍵の作成・バックアップ・設定・復旧手順 |
| [スクリプトが作るキャッシュ・状態](script-artifacts.md) | chezmoi スクリプトが作るキャッシュ・状態・印の OS 別一覧 |

## pi・エージェント・スキル・サンドボックス

| 文書 | 内容 |
| --- | --- |
| [pi の設定の生成と所有権](agent-config-generation.md) | pi 設定ファイルの構成、所有権、`permission-system`・package・圧縮・子エージェント設定 |
| [pi のスラッシュコマンドの早見](pi-commands.md) | 組み込み・package・prompt template のコマンド一覧（実物照合テスト付き） |
| [MCP サーバの設定](mcp-servers.md) | `pi-mcp-servers.toml` からの生成、`websearch`・`xsearch`・`webfetch`・AgentCore Web Search |
| [Web 検索（自作の MCP `websearch` と核）](web-search.md) | 家の機向け自作 MCP `websearch`（検索鎖・論文 fallback・X 投稿 FxTwitter 取得・鍵・秘匿/SSRF 対策） |
| [X 検索・取得（自作の MCP `xsearch`）](xsearch.md) | 家の機向け自作 MCP `xsearch`（Grok Build + FxTwitter バイラル検索・投稿/スレッド取得・`~/.grok` 保護） |
| [Claude Code（予備のハーネス）の設定](claude-code.md) | pi と非共有の静的設定・権限写し・会社 PC 限定 MCP（試験対象外） |
| [サンドボックス（総覧）](sandbox/index.md) | 実行隔離の層構成と撤去した旧来の囲い |
| [pi-sandbox-runner（pi のコマンド実行を包む囲い）](sandbox/pi-sandbox-runner.md) | Linux/WSL 専用 `shellPath` 囲い（`pib`・`runner.toml`・`/sandbox` 切替） |
| [隔離 GPU サンドボックス（WSL2）](sandbox/wsl-sandbox.md) | 専用 WSL2 ディストロ + Docker + Tailscale SSH の手動構築スクリプト |
| [スキルの frontmatter の方針](skill-frontmatter.md) | `allowed-tools`、`context: fork`、手動起動、Orca 除外、委譲の型 |
| [imozuru（調べものスキル）](imozuru.md) | 原文保存型リサーチスキルの配布・書き込み制限・接続固定・上流パッチ管理 |
| [experiment-runner（離席中モードの設計・実測）](away-shift.md) | 離席中に専用 worktree の子へ検証を反復させる運用設計・実測リハーサル・制約 |
| [formal-verify（形式的検証＆保証ラダー）](verification-skills.md) | 構造 3 条件による予防・反復打破ルーティング（全探索・SMT・モデル検査・コード検証・演繹証明）と空虚証明防止ゲート |
| [test-design（テスト設計と検出力監査）](test-design.md) | 回帰の検出実証・外部境界の確認・証拠に基づく剪定・高速化 |
| [math-studio（数学・数理物理の研究・読解・検証・PDF 執筆スキル）](math-studio.md) | 推論を縛らない超薄型コア＋オンデマンド参照 4 枚（読解・長期研究・選択的 Lean 4 補助・日本語 LuaLaTeX PDF 解説） |
| [arxiv-paper-ja（arXiv 論文を日本語 PDF に全文和訳するスキル）](arxiv-paper-ja.md) | `skill-lab` 複製スキルの取得・ライセンス抽出・PDF/TeX 検証・配布除外 |
| [experiment-runner（統計実験ループと離席中 worktree 監督スキル）](experiment-runner.md) | `skill-lab` 複製スキルの `exp.py`・`away_guard.py` 同期・配布除外・回帰試験 |
| [sdd-docs（探索型 SDD の文書を整える）](sdd-docs.md) | `skill-lab` 正本からの配布手順と予備 Claude Code 版との区別 |
| [video-studio（無音でも伝わる解説・デモ動画を作るスキル）](video-studio.md) | `skill-lab` 複製スキル（旧 `conference-video` 置換）の依存・成果物・配布除外 |
| [readme-writer（README を作る・直す・点検する）](readme-writer.md) | `skill-lab` 複製スキルの事実抽出・実在検査・配布範囲 |
| [slide-studio（スライド作成スキル）](slide-studio.md) | `skill-lab` 複製スキル（HTML / Typst / PPTX 3 モード・旧 `powerpoint-studio` 置換）の依存・配布除外 |

## トラブルシュート・一時対処・用語

| 文書 | 内容 |
| --- | --- |
| [トラブルシューティング](troubleshooting.md) | 症状から対象 OS・CLI・対応先を引く逆引き索引 |
| [トラブルシューティング: 導入と適用](troubleshooting-bootstrap.md) | スクリプト再実行、Python・Bitwarden・mise・APT・pi 導入障害の対処 |
| [一時対処の一覧](temporary-workarounds.md) | 上流不具合の一時対処と撤去条件（コード側は `TEMP-REMOVE` で検索） |
| [用語集](glossary.md) | 囲い・許可の種類、秘密情報、適用と検証の段階 |

## 運用

- ファイル名は `kebab-case-topic.md`（連番なし）。現在の姿だけを書き、古い記述は置換する。
- 意思決定の根拠は [ADR](../adr/index.md)、探索計画は [案件](../change/index.md)、実測記録は [調査記録](../research/index.md) へリンクする。
- 意図した契約と実装が食い違う場合は、食い違いのまま記録する。実装を変えたら同じコミットで仕様も更新する。
