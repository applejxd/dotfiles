# 調査記録

特定時点の実測・比較・上流調査を保存する。
現行ルールは [仕様・運用](../spec/index.md)、採用した設計判断は [ADR](../adr/index.md)、総合判断は [探索・変更案件](../change/index.md) が正本（[ADR-0010](../adr/0010-exploratory-spec-driven-docs.md)）。

[ドキュメント一覧へ戻る](../index.md)

## 一覧

### リポジトリ全体

| 文書 | 日付 | 要点 |
| --- | --- | --- |
| [リポジトリのモジュール性](repository-modularity.md) | 2026-11-22 | エージェント設定生成・マルチ OS 配布境界の診断と変更候補比較 |

### pi・エージェント

| 文書 | 日付 | 要点 |
| --- | --- | --- |
| [test-design の設計調査](agents/test-design-design-2026-12.md) | 2026-12-29 | 公開 18 系統と過去セッションを比較し、故障検出の実証・剪定・高速化の基準を設計 |
| [`fast` ティアの楽観マージ・事後自動修復と `bundle` 解体の検討記録](agents/optimistic-merge-and-auto-repair-2026-12.md) | 2026-12-25 | 現行 `fast` がすでに楽観マージに近いこと、`bundle` との責務差、A 改良版での暫定運用と将来の自動修復ガード・PoC 条件を整理 |
| [GitHub ホストの macOS ランナーの割り当て失敗（abandoned）と ci-gate の扱い](agents/ci-macos-runner-abandoned-2026-12.md) | 2026-12-21 | 直近 50 run で macOS は動けば全成功（中央値 1.8 分）、3 run 以上が 15 分待っても割り当てられず見放された（連続することもある）。`ci-gate` は `macos` の `abandoned` だけ未検証で通す |
| [pi-subagents 0.91.0 への追従（9 ツール化と Pi 1.10 の MCP 起動失敗の修正）](agents/pi-subagents-0-91-migration-2026-12.md) | 2026-12-21 | #3489 は未マージで #3506 が 0.91.0 に入ったこと、破壊的変更の対応表、影響が無いと確認した範囲、未確認 |
| [PR の CI を「何を待てば緑と言えるか」の実測（Gitea 28.5.0 の実 Runner と GitHub の読み取り）](agents/ci-wait-target-measurement-2026-12.md) | 2026-12-20 | `needs` の後続 job の context は先行完了後に現れるためチェック単位は早まる。run 単位（`head_sha`・全イベント）で待てば保護なし repo も判定でき、保護あり repo の導出名は実発行名と一致 |
| [コンテキスト圧縮・常駐引き算・planner 委譲の一次調査と 21 ラン発火実測](agents/context-strategy-and-planner-2026-12.md) | 2026-12-13 | 40 モデル閾値と親移行の形式検証（10,962 件）・未使用 2 拡張撤去・`planner`/`/plan` 発火実測（20/20 一致） |
| [予防的・形式的検証スキル formal-verify の一次調査と複数モデル実測監査](agents/formal-verify-design-2026-12.md) | 2026-12-10 | 公開スキル・論文調査と 3 モデル比較で Z3/Quint/Kani/Dafny ルーティング・Canary 0/3→3/3・誤発火 0/3 を確認 |
| [multi-lens-brainstorm スキルの発動境界とスキル有無の行動比較実測](agents/multi-lens-brainstorm-audit-2026-12.md) | 2026-12-09 | 3 モデル 9 ランでルーティング 27/27 一致・スキルなしでの並列発散 0/3→3/3 を確認 |
| [verify-behavior における未開示情報露出と被写体スケールの Ablation 実測](agents/verify-behavior-blindspots-2026-12.md) | 2026-12-09 | UI 死角 2 件を 3 モデル 24 ランで検証し本文 2 文追記のみ `KEEP`（被写体検品 1/3→3/3）と判定 |
| [創作向けスキルの作成指針と展示文の新旧比較](agents/skill-authoring-creative-comparison-2026-12.md) | 2026-12-27 | 2 モデルの匿名評価で各 8 組中 7 組は新版が首位。確定指定を守っても観察への導きが弱い反例あり |
| [グローバル AGENTS.md 各節と監査スキルの複数モデル Ablation 実測](agents/instruction-ablation-audit-2026-12.md) | 2026-12-17 | E1（63 ラン）全 6 節 `KEEP`・E2（36 ラン）出発点固着/サンクコスト統合の改善（1/3→3/3）・冗長圧縮と膠着診断共通化の非劣化・暴発 0/3 を確認 |
| [子エージェントの安全境界実測（Windows / WSL の T0・doctor・`delegate_task`）](agents/subagent-safety-boundary-t0-2026-12.md) | 2026-12-01 | Windows 背景 `worker` の T0 5 項目全拒否と、`delegate_task` の境界差分（`external_directory: deny`・`pib` 非継承）を実測 |
| [GitHub Merge Queue 制約と並列 PR 向け `strict: false`（Loose）方針](agents/merge-queue-and-strict-policy-2026-11.md) | 2026-11-30 | 個人リポジトリの Merge Queue 制約と無料 Org 移管副作用を比較し、`strict: false` 採用を判断 |
| [CODEOWNERS 0 承認ゲートと AI PR パイプライン実測](agents/codeowners-ai-pr-pipeline-2026-11.md) | 2026-11-28 | GitHub Ruleset・Gitea v28.4.0 実機検証と先行事例・攻撃対策整理 |
| [Tailscale 越しの GitHub App Manifest 初回登録手順](agents/github-app-manifest-tailscale-setup-2026-11.md) | 2026-11-27 | `tailscale serve` 経由でモバイルから秘密鍵を直保存した手順と実測 |
| [pstack 由来の汎用スキル 5 本の初回発火測定](agents/pstack-skill-trigger-2026-11.md) | 2026-11-26 | 候補 5 本で正例 15/15・誤発火 0/6・競合例 3/3 を測定 |
| [Markdown 文書の書き方の調査](agents/markdown-writing-best-practices-2026-11.md) | 2026-11-24 | `docs/` の読みにくさ実測と表・強調・文章・構造・Mermaid の指針 |
| [スキルを書き換えるときの原則](agents/skill-authoring-principles-2026-11.md) | 2026-11-23 | 簡潔さ・段階的読込・単一責任・Diátaxis の適用原則 |
| [worktree の運用の記録](agents/worktree-lifecycle-2026-11.md) | 2026-11-23 | worktree 削除時の未管理ファイル消失対策と置き場評価 |
| [pi ハーネスの最適化の監査](agents/harness-optimization-audit-2026-11.md) | 2026-11-18 | 固定部分約 3 万トークン（約 9.5%）の規模・手動起動 9 本と Orca 除外の判断 |
| [過去セッションの引き継ぎ（session-recall）の評価](agents/session-recall-evaluation-2026-11.md) | 2026-11-18 | 既存拡張 6 件が cwd 固定不可のため skill + CLI 化（13.7 MB → 2.1%） |
| [権限の方針の経緯・実測・決め直しの根拠](agents/permission-policy-rationale-2026-11.md) | 2026-11-18 | `agent-config-generation.md` から分離した許可リスト・systemd・`nohup` 等の根拠 |
| [会社 PC のページ取得（URL 指定）の評価](agents/web-fetch-evaluation-2026-11.md) | 2026-11-17 | プロキシ環境向けに既製 `mcp-server-fetch` 採用と偽プロキシ実測 |
| [ask の自動判定（LLM 判定役）の評価](agents/ask-auto-judge-evaluation-2026-11.md) | 2026-11-15 | 審査ログ 80 件の内訳（効く範囲約 12%）・不採用判断と `pi-permission-explain` 導入 |
| [Fence を pi のシェルの先に置く実測と起動遅延](agents/fence-latency-2026-11.md) | 2026-11-12 | `shellPath` 実測（Fence 約 0.25〜1.0 秒 vs 素の `bwrap` 約 16 ms） |
| [pi の sandbox 拡張と GPU: 実機の比較](agents/pi-gpu-sandbox-2026-11.md) | 2026-11-12 | bubblewrap/Docker 系拡張 5 種の GPU・秘密・worktree 実測（後継は ADR-0036） |
| [子エージェントの権限（`permission:`）の実測](agents/subagent-permission-frontmatter-2026-11.md) | 2026-11-10 | `external_directory: deny` 単一値が作業ツリー外アクセスを即拒否する実測 |
| [長い文脈は要らない（論文）と圧縮の方針](agents/long-context-compaction-paper-2026-11.md) | 2026-11-09 | 論文要点と 104 セッション集計に基づく 70 万トークン brief 圧縮方針 |
| [stock の pi の package の評価](agents/pi-stock-packages-evaluation-2026-11.md) | 2026-11-09 | 導入 package 群・Ralph ループ見送り・btw・tok/s 表示の評価記録 |
| [圧縮の失敗の調査](agents/pi-compaction-failure-survey.md) | 2026-11-02 | pi 1.4.0 での圧縮失敗・要約長（3.7〜5.9 万字）実測と対策 |
| [web 検索スキル仕様の実測・経緯](agents/web-search-spec-notes.md) | 2026-10-26 | 検索プロバイダ・無料枠・鍵同期の実測メモ（`web-search.md` から移設） |
| [imozuru 仕様の経緯・実測・レビュー記録](agents/imozuru-spec-notes.md) | 2026-10-25 | 取り込み・調査・3 回のレビュー指摘と対応記録 |
| [検索・モデルのデータの扱いの裏取り](agents/web-search-data-handling.md) | 2026-10-24 | Bedrock・AgentCore・Brave・Copilot の公式データ保持ポリシー確認 |
| [pi の公開拡張の調査と不利益](agents/pi-public-extensions-survey.md) | 2026-10-22 | 月間 DL 上位 150 件の分類と worktree 隔離先行例の比較 |

### テスト

| 文書 | 日付 | 要点 |
| --- | --- | --- |
| [撤去後の試験を減らす価値があるかの実測](testing/test-reduction-2026-11.md) | 2026-11-12 | 約 1,550 件の時間配分と重複削減時の変異検出力低下（5〜17%）による維持判断 |
| [開発ガイドの実測メモ](testing/development-timing-notes.md) | 2026-10-31 | pre-commit hook・全件検証・Windows Sandbox の所要時間実測 |
| [testing 仕様の実測メモ](testing/testing-spec-notes.md) | 2026-10-22 | 素の runner 近似環境での全件実行実測メモ |
| [Docker の cold start 検証で直した障害](testing/docker-cold-start-fixes.md) | 2026-10 | tmpfs・Python shim・Pi 注入など cold start 解決済み 9 件の記録 |
| [Raspberry Pi 4 がメモリ切れで固まった件](testing/raspi-oom-ssh-freeze.md) | 2026-10 | gitleaks ソースビルド時の OOM 経過と zram / earlyoom 導入後確認 |

### シェル

| 文書 | 日付 | 要点 |
| --- | --- | --- |
| [ssh の RedirectionGuard による junction 遮断](shell/redirectionguard-ssh-2026-11.md) | 2026-11-25 | sshd 下で scoop shim と uv Python junction が止まる再現と対処 |
| [PowerShell が遅い原因分析と対策](shell/powershell-slow-2026-11.md) | 2026-11-25 | ConPTY 実測による OnIdle（676→364 ms）・oh-my-posh（146→48 ms）改善 |
| [bash/zsh 機能の PowerShell 取り込み調査](shell/powershell-linux-parity-2026-11.md) | 2026-11-25 | 機能洗い出し・起動増分（約 +40 ms）・コマンド優先度・補完と制約 |
| [PowerShell プロファイルの起動時間](shell/powershell-profile-startup.md) | 2026-10 | pwsh 1420→510 ms の中央値実測と cmdlet 初回コスト分析 |
| [zsh の起動時間](shell/zsh-startup-time.md) | 2026-10-18 | WSL2 で 0.37〜0.40 s → 0.24〜0.25 s への短縮区間別実測 |
| [Windows PowerShell 5.1 / 7 実機確認](shell/windows-powershell-live-check.md) | 2026-10-05 | 引数欠落・`finally` 挙動・非対話プロファイルの実機観測 |
| [非対話シェルで mise の shims を使う](shell/mise-shims-resolution.md) | 2026-10-03 | shims 先頭配置での `mise.toml` 追従と約 40 ms/回のコスト実測 |
| [zeno と zsh-autosuggestions の連携](shell/zeno-autosuggestions-integration.md) | 2026-05-13 | widget 競合の原因・ロード順・回避策 |
| [シェル・VS Code まわりの経緯メモ](shell/structure-shell-notes.md) | 2026-10 | 起動契約の不採用案・`code-exam`・拡張スクリプト廃止経緯 |

### chezmoi の導入・移行

| 文書 | 日付 | 要点 |
| --- | --- | --- |
| [sudo スクリプトを Ansible に寄せる評価](chezmoi/ansible-for-sudo-scripts.md) | 2026-10-29 | Linux の sudo 使用箇所棚卸しと Ansible 適用範囲の評価 |
| [121_ubuntu の Ansible 試作実測](chezmoi/ansible-trial-121.md) | 2026-10-29 | Docker 試作で行数不変・`--check` 失敗・真偽値型罠を実測（見送り根拠） |
| [専用 WSL2 の時刻同期の実測](chezmoi/wsl-sandbox-time-sync.md) | 2026-10-19 | 時刻ズレ実測と原因分析・構築記録 |
| [過去の実装に依存する処理の棚卸し](chezmoi/legacy-cleanup-inventory.md) | 2026-10-18 | 移行・掃除コードの「消せる条件」一覧 |
| [Windows 設定の実測・経緯メモ](chezmoi/structure-windows-notes.md) | 2026-10〜11 | WSL・GPU・sudo・PATH 降格・7-Zip・Sandbox 障害等の実測集 |
| [WSL の時刻同期と SSH の実測メモ](chezmoi/structure-wsl-time-and-ssh-notes.md) | 2026-10 | 時刻同期の未確認事項と SSH 層別・LAN IP 実測 |
| [導入・適用の障害の観測記録](chezmoi/bootstrap-observations.md) | 2026-10 | mise npm ツール欠損・GitHub CLI APT 鍵失効の観測 |
| [Raspberry Pi 向け導入の観測メモ](chezmoi/structure-raspi-notes.md) | 2026-10-05 | clang 標準ヘッダ探索の観測メモ |
| [セキュリティ仕様の経緯メモ](chezmoi/security-spec-notes.md) | 2026-10 | chezmoi 本体の age 暗号化廃止の経緯 |
| [再実行の印（retry marker）の置き場記録](chezmoi/rerun-scripts-notes.md) | 2026-10 | 印を sandbox から書けない場所へ置いた理由と旧置き場廃止 |

## 運用

- ファイル名は `kebab-case-topic.md`（連番なし）。1 記録 = 1 つの問いとし、同じ問いの再測定は日付つきの節を追記する。
- 過去の観測・結論は書き換えない。追記で育った記録も分割せず、既存の見出し文言も変えない（案件・仕様・コードが節名で参照しているため）。覆った結論は冒頭に `> **後続の観測**: …` または `> **現行の仕様**: …` を添える。
- 観測日・対象の版・一次情報の URL・実行コマンドと出力を必ず残し、推測は「推測」と明示する。
- テンプレートは `home/dot_agents/skills/sdd-docs/references/research-template.md`（図表中心は `research-report.html.tpl`）を使う。
