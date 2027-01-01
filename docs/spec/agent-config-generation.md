# pi の設定の生成と所有権

pi の設定（`~/.pi/agent/`・`~/.cc-safety-net`・囲い）の配布範囲、宣言と利用者設定の所有権、権限ポリシーの仕様。
旧 custom プロファイルと他 AI CLI の設定生成は撤去済み（[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）。

## 目次

| 領域 | 主な節 |
| --- | --- |
| 構成・生成規則 | [ファイル構成](#ファイル構成) / [コメントの書き分け](#コメントの書き分け) / [modify スクリプトの文字コード](#modify-スクリプトの文字コード) |
| 設定の所有権 | [設定の置き場](#設定の置き場pi-の標準の形と機械ごとの上書き) / [配るもの](#配るもの) / [Windows](#windows) / [会社のモデルプロファイル切替](#会社の-pi-のモデルプロファイルを切り替える) |
| 権限・安全ガード | [permission-system の設定](#permission-system-の設定) / [cc-safety-net の規則](#cc-safety-net-の規則) / [権限の方針の試験](#権限の方針の試験) / [データセット読取専用許可](#プロジェクト単位でデータセットを読み取り専用にする) |
| MCP・拡張 | [MCP 設定](#mcp-設定) / [T3 Code の MCP ツールの権限](#t3-code-の-mcp-ツールの権限) / [追加 package](#追加の-package) / [拡張の追加と削除](#拡張の追加と削除) / [自作拡張の置き場](#自作の拡張の置き場) / [worktree への project trust 継承](#worktree-への-project-trust-継承) / [Copilot Gemini 画像ガード](#copilot-gemini-の画像ガード) |
| 体験・サブエージェント | [テーマ（iceberg）](#テーマiceberg) / [圧縮の設定](#圧縮の設定) / [プロンプトテンプレート](#プロンプトテンプレート) / [pi-subagents の設定](#pi-subagents-の設定) |

## ファイル構成

```text
home/.chezmoitemplates/
    pi-stock-packages                        入れる package（1 行に 1 つ、`npm:<名前>@<版>`。版を固定する）
    pi-permission-policy.json                権限の方針（permission-system の config.json の元データ）
    pi-mcp-servers.toml                      MCP サーバの宣言（`[[mcp]]`。chezmoi テンプレート）
    modify_pi_stock_settings.py.tmpl         settings.json の変換（packages・既定のツール・圧縮・子のモデル・シェル）
    modify_pi_permission_config.py.tmpl      permission-system の config.json の変換
    modify_json.py.tmpl                      generate.py を呼ぶ modify_ の共通ラッパー（Python 3.11 以上を選び直す）
    agent-instructions-stock.md              ~/.pi/agent/AGENTS.md の本文（ツール非依存の指示。先頭に common を取り込む）
    agent-instructions-common.md             Pi と Gemini / agy が共有する汎用の節（応答・書式・検証・コミットの規約。~/.gemini/GEMINI.md にも入る）
    agent-instructions-home.md               家の機（is-work でない）だけに足す節（開発中の Web サービスは tailnet だけに公開する・個人の repo の取り込みは着地コマンド）
    is-work                                  会社 PC かどうかの判定（検索 MCP の出し分け）
scripts/agents/
    generate.py                              pi-mcp-servers.toml から mcp.json を生成する（pi の MCP だけ）
    validate_mcp.py                          描画した pi-mcp-servers.toml の検査（pre-commit）
    validate_skills.py                       SKILL.md の frontmatter の検査（pre-commit）
home/dot_pi/agent/
    AGENTS.md.tmpl  keybindings.json  prompts/  themes/  agents/
    modify_settings.json.py.tmpl  modify_mcp.json.py.tmpl
    modify_compaction.json.py.tmpl
    extensions/pi-permission-system/modify_config.json.py.tmpl    extensions/subagent/modify_config.json.py.tmpl
home/dot_cc-safety-net/rules/            cc-safety-net の規則
home/dot_config/pi-sandbox/              pib の囲いの設定（runner.toml）とホストゲートの共有設定（handoff.toml）
home/dot_config/agents/                  検索の核と MCP サーバ（websearch/）、AgentCore のラッパー、環境変数診断（env_check.py）
test/
    test_pi_stock_config.py  test_pi_subagents_config.py  test_pi_compaction_config.py
    test_pi_permission_decisions.py  test_pi_commands_doc.py  test_pi_theme.py  test_pi_sandbox_runner.py
    test_modify_legacy_cp932.py
    agents/test_mcp_servers.py  agents/test_modifier_wrappers.py
```

委譲でスレッド・プロジェクト・ホストをまたぐときは、対象と引き継ぎ先を明示し、権限を広げずに必要な資料を渡す。運用の正本は次のように分ける。

| 判断すること | 正本 |
| --- | --- |
| 会話で合意した永続ルールの反映先 | [共通指示: 合意したルールの記録](../../home/.chezmoitemplates/agent-instructions-common.md#合意したルールの記録) |
| 監査資料の渡し方・代理承認しない境界 | [共通指示: 独立監査と権限境界](../../home/.chezmoitemplates/agent-instructions-common.md#独立監査と権限境界) |
| 作業先・多ターン通知・スレッドの終了 | [共通指示: T3 Code 接続時の運用](../../home/.chezmoitemplates/agent-instructions-common.md#t3-code-接続時の運用) |
| GitHub / Gitea の PR 監視と着地 | [ai-pr-pipeline](../../home/dot_agents/skills/ai-pr-pipeline/SKILL.md#提出後の監視と着地) |
| agy の委譲先・役割別モデル | [Gemini / agy の指示](cli-management.md#geminimd指示) |

別 worktree を監査側から開いて不要な承認を出すのではなく、差分と周辺資料を依頼側から渡す。配布範囲、Pi の権限設定、T3 向け sandbox の opt-in は変えない。T3 固有の節は T3 ツールが使えるセッションだけに適用する。

### コメントの書き分け

設定ファイル・テンプレート・スクリプトには **その行を編集するときに要る注記** だけを置く。
仕組み・判断基準・既知の不具合は `docs/spec/`、実測値と経過は `docs/research/` が正本で、ファイル側からは
`see docs/spec/<文書>.md#<見出し>` で参照する。

| 置き場所 | 内容 | 例 |
| --- | --- | --- |
| 設定・スクリプトのコメント | その値を足す/消すときの制約 | 「`gh` は `*pr create*` の形で書く（前置きのオプションを読み飛ばすため）」 |
| `docs/spec/` | なぜその方式か、upstream の不具合 | permission-system の既定は、設定が無いと全部 ask になる |
| `docs/research/` | 実測値、何が壊れたかの経過 | 子の権限の frontmatter の実測 |

- **同じ説明をコメントと `docs/` の両方に書かない**（更新時に必ず片方が古くなる）。
- コメントに残してよい例: 非自明な 1 行の意図、公式ドキュメントの URL、消すと壊れる理由の 1 文。
- `docs/` へ移すもの: 背景・比較・代替案・実測値・失敗談・「なぜ他の方法を採らなかったか」。

Python は 3.11 以上を前提とし、TOML は標準ライブラリ `tomllib` で読む（[ADR-0003](../adr/0003-require-python-311-for-agent-configuration.md)）。
`modify_` のラッパーは、Unix では `python3`、Windows では最新の Python 3 を選び直す。3.11 未満では `tomllib` の import が失敗するため、project の uv 環境や外部の `tomli` には依存しない。

### modify スクリプトの文字コード

Python の標準入出力は、Windows ではロケールのコードページ（日本語環境は cp932）が既定で、UTF-8 で話す chezmoi と食い違う（2026-11-20 に日本語 Windows の `chezmoi apply` で確認）。
`modify_*.py.tmpl` が `sys.stdin` を読み `sys.stdout` へ書くなら、`main()` の先頭（読み書きより前）で次の 2 行を呼んで UTF-8 に固定する。

```python
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
```

旧版が cp932 で書いた対象ファイルが残りうる pi の 4 つ（`modify_settings`・`modify_compaction`・`pi-permission-system/modify_config`・`subagent/modify_config`）と、同じ作法を共有する T3 Code の `dot_t3/userdata/modify_private_settings`（計 5 つ）は、入力の固定の代わりに `read_stdin()`（bytes で読み、UTF-8 で読めなければ cp932 で読み直す）を使う。[旧版が書いた cp932 のファイルの移行](#旧版が書いた-cp932-のファイルの移行)を見る。新しい `modify_*.py.tmpl` は、上の 2 行でよい。

- **症状**: 出力に cp932 で書けない文字があると `UnicodeEncodeError: 'cp932' codec can't encode character '\u2014'` で apply が止まる。`settings.json` の出力は、調査の子の system prompt（`pi-agent-prompt-researcher`）に U+2014（EM DASH）を含むので、必ず当たる。cp932 で書ける文字（日本語など）だけの出力は、エラーにならず cp932 のバイト列を返して、chezmoi が UTF-8 として読み、文字化けする。入力側も同じで、UTF-8 の JSON を cp932 として読み誤る。
- **検査**: `scripts/lint_templates.py` が、`modify_*.py.tmpl`（描画できない `home/.chezmoitemplates/` の共有テンプレートを含む）の**ソース**を見て、`sys.stdin` / `sys.stdout` を text で使うのに、使う前の固定が無いものを落とす。`.buffer` 経由のバイト列の入出力（`modify_json.py.tmpl`）は対象外。`print()`・`input()` のように `sys.stdin` / `sys.stdout` を名指ししない入出力は見ない。新しい `modify_*.py.tmpl` を足すときは、同じ 2 行を置く。
- **実行で確かめない理由**: `ci.yml` の Windows レーンは `PYTHONUTF8=1` で回す（[Windows の GitHub Actions](testing.md#windows-の-github-actions)）ので、この不具合は実行の試験では捕まらない。Linux では既定が UTF-8 で、cp932 を再現できるのは `PYTHONIOENCODING=cp932` を渡した子プロセスだけ。そこで固定の有無を静的に見る。
- **改行**: `reconfigure(encoding=...)` は改行の変換を変えない。Windows の text の標準出力は `\n` を `\r\n` にする（既存の挙動で、この規則の対象外）。

#### 旧版が書いた cp932 のファイルの移行

UTF-8 に固定する前（2026-11-20 より前）の日本語 Windows では、`modify_` が cp932 のバイト列を書いていた。そのファイルが対象ファイルに残っていると、固定後の `modify_` は UTF-8 として読めず、`chezmoi apply` / `chezmoi update` が `UnicodeDecodeError: 'utf-8' codec can't decode byte …` と `chezmoi: .pi/agent/….json: exit status 1` で止まる（2026-11-21 に確認。`compaction.json` と `pi-permission-system/config.json`。`--init` の有無に関係しない）。

- **対処（コード）**: 対象 5 つの `modify_` は標準入力を bytes で読み、UTF-8 として読めなければ cp932 として読み直す（`read_stdin()`）。出力は UTF-8 で返すので、次の apply で対象ファイルが UTF-8 になる。cp932 でも読めないバイト列は、黙って壊さず `UnicodeDecodeError` で止める。
- **対処（手作業）**: コードを入れる前に止まった機は、対象ファイルを cp932 から UTF-8 へ 1 回だけ変換してもよい（UTF-8 のファイルを cp932 として読むと壊れるので、先に UTF-8 で読めるかを見る）。
- **Linux との関係**: Linux では標準入出力が UTF-8 なので、cp932 のファイルは作られていない。UTF-8 として読める入力は、読み方が text から bytes の復号に変わるだけで、結果（改行の扱いを含む）は今までと変わらない。
- **検査**: `test/test_modify_legacy_cp932.py` が、対象 5 つの `modify_` を `PYTHONIOENCODING=cp932` の子プロセスで動かし、cp932 の入力が UTF-8 の同じ内容になること・UTF-8 の入力と同じ結果になること・壊れた JSON を作り直さず内容を保つこと（UTF-8 化と、text の標準入力と同じ改行の変換だけは行う。UTF-8 の BOM も保つ）・読めない入力で止まることを見る。
  ファイルの実体（機ごとの状態）は静的に見られないので、`lint_templates.py` には足していない（lint はソースの形だけを見る）。
- **撤去の条件**: 使っている全ての Windows 機で `chezmoi apply` が 1 回通り、対象ファイルが UTF-8 になったら、`read_stdin()` の cp932 の読み直しと試験を外す（利用者が判断する。他の Windows 機の有無は、この repo からは分からない）。

## pi の設定

### 設定の置き場（pi の標準の形と、機械ごとの上書き）

pi の設定は、1 か所にまとまっていない。これは pi の標準の形で、このリポジトリが散らしたわけではない（2026-11-15。pi 1.5.2 の `docs/settings.md`・`docs/extensions.md`）。

- **pi 本体**: `~/.pi/agent/settings.json`（全体）と、プロジェクトの `.pi/settings.json`。プロジェクトの設定が全体の設定を上書きする。
- **拡張**: `~/.pi/agent/extensions/`（全体）か、プロジェクトの `.pi/extensions/` に置く。拡張が自分の設定をどこに置くかは**拡張ごとの決め**で、pi 本体は規約を決めていない。実際の拡張は、`extensions/<拡張名>/config.json` の形を取る（`pi-permission-system`・`pi-permission-explain`・`ai-guard`）。
- **機械ごとの上書き**: chezmoi の管理外のファイルに置く。一覧は [マシン固有の設定の置き場](shell.md#マシン固有の設定の置き場)（pi に関するものは、`runner.local.toml`・`handoff.local.toml`・`config.local.json`・`/permission-system`）。

### 配るもの

| 対象 | 配り方 |
| --- | --- |
| `~/.pi/agent/AGENTS.md` | `agent-instructions-stock.md`（ツール非依存の短い指示）。[PR 監視と人間への引き継ぎ](../../home/.chezmoitemplates/agent-instructions-common.md#pr-監視と人間への引き継ぎ)、委譲の常設の指示、出発点への固着（アンカリング・サンクコスト）防止、複雑な不具合の修正が膠着したときの診断手順、および人間ゲートの手順案内を 1 ターン最大 1 コードブロック・待ちターンはコードなし・`.tmp/inbox/` 固定に絞る「ハンドオフ札」4 原則を含む。**家の機（`is-work` が `false`）だけ**、末尾に `agent-instructions-home.md` を足す（開発中の Web サービスを tailnet だけに公開する指示と、個人の repo の変更を`tachy pr` で取り込む数行の案内。[ADR-0047](../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)）。`AGENTS.md.tmpl` が出し分ける。`tailscale serve` の手順・WSL での扱いも家の機の指示に含める（[tailscale.md](tailscale.md)）。経緯・実測は [research](../research/agents/permission-policy-rationale-2026-11.md#tailscale-の指示の経緯) |
| `~/.pi/agent/settings.json` | `modify_pi_stock_settings.py.tmpl`。`packages` を `pi-stock-packages` にし、`defaultTools` を `["+grep", "+find", "+ls"]`（pi の既定 read・bash・edit・write に読み取り専用の探索ツールを足す増分指定。利用者が `+`/`-` だけの増分指定にしたら保つ）にする。撤去した自作ハーネスの `extensions`・`skills` の項目は取り除く。`skills` には、Orca が入れたスキル 3 本の除外（`!computer-use`・`!orca-cli`・`!orchestration`）を毎回そろえる（利用者の他の項目は保つ。戻すときは `+skills/<名前>`。[手動起動と除外](skill-frontmatter.md#手動起動disable-model-invocation)）。テーマなど利用者のキーは保つ。起動モデルと子の既定配分は[プロファイルの説明](#pi-subagents-の設定)を参照。自宅の `enabledModels` は未設定なら `["github-copilot/*"]` を補う。これは起動・モデル循環の候補であり、別プロバイダの手動選択や Pi 本体のフォールバックを禁止しない。 |
| `~/.pi/agent/mcp.json` | `modify_mcp.json.py.tmpl` が `generate.py --target pi-mcp` で配る（下の「MCP 設定」） |
| `~/.pi/agent/extensions/pi-permission-system/config.json` | `modify_` で配る（下の「permission-system の設定」） |
| `~/.pi/agent/extensions/subagent/config.json`・`agents/` | pi-subagents の設定と agent 定義（下の「pi-subagents の設定」） |
| `~/.pi/agent/compaction.json` | `modify_` で配る（下の「圧縮の設定」） |
| `~/.pi/agent/prompts/`（`/fleet`・`/stepback`・`/plan`） | 全 OS に配る静的なファイル（[下](#プロンプトテンプレート)） |
| `~/.pi/agent/model-prompts/sol-behavior.md` | 個人の機だけに配る [Sol 専用システム指示](#sol-専用システム指示) |
| `~/.pi/agent/keybindings.json`・`themes/` | 静的なファイル（ファイルごとこのリポジトリの持ち物。手で足したキーは次の apply で消える） |
| `~/.cc-safety-net/` | cc-safety-net の規則（下の「cc-safety-net の規則」） |
| `~/.config/agents/env_check.py` | 環境変数診断。Windows にも配り、`py -3` で実行する。ファイル単体の外部読み取りのみ `allow`、書き込みは `ask` のまま。 |

撤去した旧 custom の配備（`~/.config/pi`・自作の拡張・`models.json`）は、`.chezmoiremove` が消す。

### permission-system の設定

stock の確認画面は package `@gotgenes/pi-permission-system` を使用する。設定ファイルが無いと**全ツール呼び出しが ask になる**ため、`home/.chezmoitemplates/pi-permission-policy.json` を正本として `~/.pi/agent/extensions/pi-permission-system/config.json` へ配備する。

#### 配布と所有権（`modify_config.json.py.tmpl`）

| 項目 | 扱い |
| --- | --- |
| `permission`・`commandEffects` | リポジトリ定義で毎回置き換える。Windows（`.chezmoi.os == "windows"`）のときだけ `modify_pi_permission_config.py.tmpl` が `permission.bash` の `"*"` 直後へ素の `"python3"` / `"python3 *"` の回避誘導付き deny を注入する（Microsoft Store スタブ誤起動防止。Linux / macOS の描画結果には含まれない） |
| `shellTools` | リポジトリ管理キー（`bg_run`）のみマージし、利用者追加キーは保持する |
| `authorizerChain` | Linux（`.chezmoi.os == "linux"`）のときだけ先頭に `"pi-sandbox"`（`pi-sandbox-toggle` の範囲限定連動リンク）を入れ、利用者が追加した他リンクがあれば後ろに保持する。非 Linux では `pi-sandbox-toggle` を配備しないため `"pi-sandbox"` を除去する |
| `debugLog`・`permissionReviewLog`・`doublePressToConfirm`・`promptNotifications`・`promptTimeoutMs` | 既存ファイルの値を保持する（無ければ拡張の既定値）。なお `46.1.0` 以降は `/permission-system` のトグル保存先が管理外の `~/.pi/agent/extensions/pi-permission-system/config.local.json` に分離された |
| `yoloMode`（`45.0.0` で廃止） | 既存の `config.json` に残っている場合は `no longer read` 警告を防ぐため自動除去する（後継はセッション単位の `auto-approve`） |
| 壊れた JSON / `.pi/agent/extensions` の他ファイル | 壊れた JSON は無変更で返す。撤去済み自作拡張のみ `.chezmoiremove` で消す |

#### 基本原則

- **運用は auto-approve OFF 前提**: `@gotgenes/pi-permission-system` `45.0.0`（`#1118`）でファイル設定の `yoloMode` が廃止され、セッション単位の **auto-approve**（メモリ内のみ、設定ファイルへは書かない）に置き換わった。有効化は起動フラグ `pi --auto-approve`・コマンド `/permission-system:auto-approve [on|off] [own|forwarded|agent <name>]`・`/permission-system` モーダルで行う。auto-approve ON では authorizer chain が defer した ask が自動承認される（deny だけは効く）。また `46.1.0`（`#1122`）では各スコープに機械固有の `config.local.json` が導入され、優先順は `global` → `global-local` → `project` → `project-local` → `agent` → `project-agent` となった（`~/.pi/agent/extensions/*` の `path_write` deny が `config.local.json` への書き込みも防ぐ）。`/sandbox` 拡張（`pi-sandbox-toggle`）はこれに伴い `yoloMode` 連動を撤去し、囲い（`PIB_SANDBOX`）の切替・検証に専念する（[ADR-0040](../adr/0040-pi-sandbox-session-toggle.md)・[実行中の切り替え](sandbox/pi-sandbox-runner.md#実行中の切り替え)）。
- **承認は防御に数えない**: ask は摩擦であって防御ではない。守る対象（秘密の流出・囲い外での破壊）は理由付き deny にする。許可の追加は承認件数ではなくパスの危険度で決める（2026-11-11）。
- **全 deny に理由を付ける**: deny のみ理由文をエージェントへ返せる（ask は理由不可）。全件に理由があることは `test_every_deny_rule_carries_a_reason` で検査する。
- **deny は開発に支障が出ない範囲で最大限まで**: 広すぎる deny は作業を止めて手作業を増やすため、害を生む操作だけを特定して deny にする（2026-11-15。変更手順は [dotfiles-ops](../../.agents/skills/dotfiles-ops/SKILL.md#権限ポリシーを変えるとき)）。
- **再帰探索への備え**: `grep -r`・`find` の再帰は中が見えないため、秘密ディレクトリの deny はディレクトリ自体も併記し、`extensions/`（配下に `logs/` あり）・`npm/`・`install/`・`git/`・`prompts/`・`themes/` の許可は `/*` に絞る（秘密ファイルやログを置かない `agents`・`skills`・`local-packages` は親ディレクトリ自身の `ls` も `allow` とし、再帰探索の受容条件は[根拠](../research/agents/permission-policy-rationale-2026-11.md#再帰への備えの根拠)に記録する）。

#### 面（surface）別のルール一覧

| 面 | 既定 | allow | ask（強制含む） | deny |
| --- | --- | --- | --- | --- |
| 作業ツリー内 (`read/write/edit/grep/find/ls`) | `allow` | 作業ツリー配下 | — | `path` / `path_write` の対象 |
| `external_directory`（読み書き） | `ask` | `/tmp/*`・`~/AppData/Local/Temp/*`（Windows ユーザー Temp 配下） | その他すべて（`*/../*`・`*/..`・根 `~/AppData/Local/Temp` を含む） | `path` / `path_write` の対象 |
| `external_directory_read`（読取のみ） | `ask` | `~/.pi/agent/` 公開領域（`agents`・`skills`・`local-packages` はディレクトリ自体と `/*`、`extensions`/`npm`/`install`/`git`/`prompts`/`themes` は `/*` のみ、`bin/*` は実行バイナリのみのため含めない）・`~/.agents/skills/`・`/tmp`・`~/AppData/Local/mise/installs/*`・開発ツールの読取（Rust: `~/.cargo/{bin,registry,git}`・`~/.rustup/toolchains`、処理系: `~/.local/share/mise/installs`・`~/.local/share/uv/python`、C/C++・システムの Python: `/usr/local/{include,lib}`・`/usr/lib/{gcc,*-linux-gnu,cmake,pkgconfig,python3*}`・`/usr/share/{cmake*,pkgconfig}`・`/opt/homebrew/{include,lib}`）・`~/AppData/Local/Programs/pi/*`・Orca/T3 添付・`subagent-artifacts/*_output.md`・`outputs/*`（`sessions` deny より後ろの例外）・`~/.config/agents/env_check.py`・システム診断ファイル名指定 | `*/../*`・`*/..`・根 `~/AppData/Local/Temp`・根 `~/AppData/Local/mise/installs`・根 `~/AppData/Local/Programs/pi`・`~/.pi/agent/extensions`・認証/秘密系 | `~/.pi/agent`・`~/.pi/agent/pi-permissions.jsonc`・`~/.pi/agent/sessions` / `sessions/*`（`subagent-artifacts` 出力 2 パターンを除く。`session-ops` の引き継ぎ・摩擦分析へ誘導）・`~/.pi/agent/extensions/*/logs` / `logs/*`（`session-ops` の `--approvals` へ誘導）・`path` の対象（秘密領域） |
| `bash`（後勝ち・tree-sitter 分解） | `allow` | 一般開発コマンド・読み取り系 `git config` / `git -C * config`・`gh`/`gt` 読み取り系（`pr list/view/checks` 等）・完全一致の安全な `--dry-run` / `-n`（任意で `-v` / `--verbose` のみ）の `chezmoi apply`・`.tmp/worktrees/` 下の安全な `git worktree remove` | 外部変更（`gh`/`gt` 変更系・`gh`/`gt api` 書込近似・`gt auth`/`config set`/`upgrade`/`extension` 等）・統合/配布（グローバルの `git flow * finish\|integrate`・`publish`・`docker push`）・履歴改変（`git rebase` 等）・外部転送/永続化（`ssh`/`scp`/`rsync`/`systemctl` 変更系）・`git config` / `git -C * config` 名乗り鍵・ラッパーの床（`bash -c`/`eval`/`env`/`xargs` 等） | `sudo`・`git push`・`git flow … publish`・行末が `==` / `=~` の形（字面で照合する暫定ガード）・`nohup *`・パイプ先 `sh`/`bash`・秘密取得コマンド（`gh`/`gt auth token`・`gh`/`gt secret`・`gt runner token`・`gt api registration-token`・`gt webhook --reveal-url`・`bw get\|list\|export`・`chezmoi secret` 等）・保護規則/ラベル/管理者操作（`gh`/`gt pr merge --admin`・`gh`/`gt label *`・`gt branch/tag protect\|unprotect`・`gt admin`/`--sudo`・保護 API 等）・単独 `env`/`printenv`・グローバル導入（`pip`/`npm -g`/`brew install` 等）・`git config` / `git -C * config` 書き込み/埋め込み迂回/否定オプション・`chezmoi apply\|update`（完全一致の安全な `--dry-run` / `-n` 形を除く。隔離検証は `mise run smoke:isolated` へ誘導）・Windows 限定の素の `python3` / `python3 *`（`py -3` / `uv run --no-project python` へ誘導）。なお `dotfiles` リポジトリ内ではプロジェクト設定 `.pi/extensions/pi-permission-system/config.json` が `git flow * finish*` / `integrate*` 等を `tachy` 誘導付き deny に上書きする |
| `path`（全ツール共通の読取・書込禁止） | — | `*.env{,.*}.{example,sample,template,schema,dist}`・`*/.dev.vars{,.*}.{example,sample,template,schema,dist}`・`*/{tests,test,fixtures,testdata}/*.{pem,key}` | `~/.t3/userdata/secrets/files/*`（`request_secret(delivery: "file")` の一時秘密ファイル。`path_write` と `read`/`grep`/`find`/`ls` は別途 `deny`） | `.env`・`*.env.*`・`*/.dev.vars{,.*}`・`*/{.cloudflare,.aws,.gnupg}{,/*}`・`*/{credentials.json,client_secret*.json,*service-account*.json,.netrc,_netrc,.npmrc,.pypirc}`・`*.{kdbx,p12,pfx}`・`~/.ssh`・`~/.aws`・`~/.gnupg`・`~/.netrc`・`~/_netrc`・`~/.npmrc`・`~/.cargo/credentials{,.toml}`・`~/.grok`・`~/.t3/userdata/secrets`（永続平文 `.bin` 等）・`~/.config/{gh,gitea-cli,gitea-flow,gcloud,sops/age,Bitwarden CLI,dotfiles-ai,ai-pr}`・`~/AppData/Roaming/{GitHub CLI,gcloud,pip,Bitwarden CLI}`・`~/AppData/Local/gitea-cli`・`~/Library/Application Support/gitea-cli`・`websearch-keys.json`・シェル履歴・秘密鍵（`*.pem`/`*.key`）・`~/.pi/agent` 認証/信頼/設定/`ayu/`/`state/workspace-history/`（`runner.toml` の `hide` と同期） |
| `path_write`（書込のみ禁止） | — | — | — | `~/.pi/agent/` 配下の実行・設定ファイル（`settings.json`/`AGENTS.md`/`extensions/`/`local-packages/` 等）・`~/.config/pi-sandbox/`・`*/.git/{config,config.worktree,hooks}`・`*/.pi/{settings.json,mcp.json,extensions,packages}`・`*/.mcp.json`・シェル起動/共通設定（`~/.bashrc`/`~/.zshrc`/`~/.profile`/`~/.config/shell` 等）・`~/.t3/userdata/secrets/files/*`・`runner.toml` の `visible.read`（`~/.local/bin/`・`~/.agents/skills`・`~/.config/agents/env_check.py` 等）・Windows の実行/ツール領域（`~/AppData/Local/{mise,Programs/pi,uv}`・`~/AppData/Roaming/uv`） |
| `mcp` / 拡張ツール（トップレベル規則含む） | `ask` | `websearch`・`xsearch`・`agentcore-websearch`・`webfetch`・T3 Code MCP 56 本（[詳細](#t3-code-の-mcp-ツールの権限)）・`skill`・`tool_search`・`list_mcp_resource*`・拡張管理ツール（`todo`/`ask_user_question`/`subagent`・`subagent_{agents,status,steer,resume,stop,wait,reply,workflow,child_command,dismiss}`/`bg_status`/`bg_kill`/`contact_supervisor`/`intercom`。pi-subagents 0.91.0 の稀用 10 本は個別の許可を置かず `ask`） | 上記以外の MCP・`read_mcp_resource`・`codemode`・`bg_run`（`shellTools` で `bash` 判定へ回す） | `watchdog_diff`（トップレベルツール規則。上流が `--no-textconv` 対応で見直し） |

#### 運用上の要点と既知の制約

- **確認で待たせない方針**: 応答のない確認は 5 分で自動拒否（`promptTimeoutMs: 300000`）して自律稼働の停止を防ぐ。確認ダイアログや `ask_user_question` 開示時は端末の BEL（`promptNotifications: ["bell"]`）を鳴らす。`cd` を絶対パスで書くのは上流不具合の[一時対処](temporary-workarounds.md#pi-permission-system-の-cd-先の誤判定)（[根拠](../research/agents/permission-policy-rationale-2026-11.md#確認で待たせない方針)）。
- **並び順と後勝ち**: `external_directory`・`external_directory_read` はともに `allow`（`sessions` のみ例外として `sessions` deny → `subagent-artifacts` 出力 2 件 allow の順。なお `sessions` deny が `*/../*` より前にあるため、`..` を含む綴りでの生セッション参照は `ask` に落ちる。`extensions/*/logs` deny は `*/../*` より後ろ）→ `..` を含む綴りの `ask`（`*/../*`・`*/..`） → 根の末尾セパレータ抑止や対象別 `deny/ask`（`~/AppData/Local/Temp`・`~/AppData/Local/mise/installs`・`~/AppData/Local/Programs/pi`・`~/.pi/agent`・`extensions/*/logs` 等）の順、`chezmoi apply` の完全一致 dry-run 例外は `deny` の後ろに置く。
- **Git の許可と制限の順序**: 読み取り用 `config` と、確認が不要な `.tmp/worktrees/` の削除は個別に許可する。後勝ちの順序は、個別の `allow`、履歴改変の `ask`、設定書き込みや hook 回避の `deny` とする。これにより、Git の設定書き込みを止める規則が `ask` に上書きされない。
- **直接の push**: `git push` の `deny` は、`git flow … publish` と同じく Git の許可より後で判定する。`-C`・`-c`・`--git-dir` などの前置指定付きは、サブコマンドを判別する `cc-safety-net` の `git-push` 規則が拒否する。Bash の glob では引数中の `push` まで誤って拒否しないよう、この形を担当しない。PR 提出には着地コマンドを使う。
- **`==` / `=~` で行を終える形の `deny`**: `tree-sitter-bash` は、コマンドの引数の `==` / `=~` の後の改行を越えて次の行を引数として読む（[#381](https://github.com/tree-sitter/tree-sitter-bash/issues/381)）。`echo ==` + 改行 + `sudo ls` は 1 つの `echo` と判定され、`sudo`・`git push`・`chezmoi apply`・`git commit --no-verify` の `deny` が `allow` に落ちた（`46.1.0`・`tree-sitter-bash` 0.25.1 の実エンジンで静的に確認。`cc-safety-net` は `git push` と `--no-verify` を止めるが、`sudo` と `chezmoi apply` は止めない）。空白 + `==` / `=~` で行が終わる（後ろの空白は 1 つまで）形を理由付き `deny` にする一時対処（[撤去の条件](temporary-workarounds.md#tree-sitter-bash-の--による改行の飲み込み)）。限界: 照合は判定単位の文字列の字面で、演算子の直前は ASCII の空白、改行は LF を前提にする。直前がタブ、後ろが空白 2 つ以上・タブ・コメント・行継続・単独の `$` の形は塞がない。引用もコメントも見分けないため、該当する行を持つ複数行の文字列や、その行を heredoc・文字列・コメントに持つ複合文（`if`・`for` など）も止まる（受容）。
- **OS 分岐（Windows 限定の素の `python3` deny）**: Windows では `python3` が Microsoft Store のエイリアススタブへ飛んで失敗するため、`home/.chezmoitemplates/modify_pi_permission_config.py.tmpl` が `.chezmoi.os == "windows"` のときだけ `permission.bash` の `"*"` 直後に `"python3"` と `"python3 *"` の回避誘導付き deny（`py -3` または `uv run --no-project python` を案内）を注入する。先頭一致のため `wsl.exe -- python3 ...` や `ssh host python3 ...` には誤爆せず、Linux / macOS の生成 `config.json` には一切含まれない（既知の限界: `python3.exe`・フルパス指定は前置き系と同じく対象外）。
- **`dotfiles` リポジトリ限定のプロジェクト権限設定（`.pi/extensions/pi-permission-system/config.json`）**: 他リポジトリ互換のためグローバル方針では `git flow * finish*` / `integrate*` 等を `ask` のまま残し（`t3-code:pull_request_create` は 2026-12-20 から グローバル `allow`。ADR-0047 §2）、このリポジトリ直下のプロジェクト設定で回避誘導付き deny（`ai/*` ブランチから `tachy pr` を案内。`t3-code:pull_request_create` は本人名義 PR になり `CODEOWNERS` 保護パスで自己 Approve 不可となるため禁止）および `t3-code:ci_rerun` の `allow` に上書きする（`@gotgenes/pi-permission-system` `44.0.0` `#1108` のスコープ合成によりグローバルの `bash` / `mcp` ルールは壊れないことを `46.1.0` の実エンジンで確認済み）。
- **人間専用のリモート保護変更**: `tachy init --apply` の `deny` は誤操作抑止層。代表的なラッパー・パス指定・Python/uv のスクリプトおよび `-m` 起動・`bash`/`sh` を、空白や `init` の綴りに依存せず照合する。行頭を実行形に絞り、通常のコミット・閲覧・pytest を止めない。`--apply` との部分一致を取るため、`tachy` の PR 本文に同じ文字列を直接渡す形も拒否される。任意のシェル構文を網羅するものではなく、strict の最終防壁は TTY とリポジトリ名入力確認。fast のオンボーディングに CLI 側の TTY 要件は追加しない。Gitea PAT の既定ディレクトリ `~/.config/gitea-flow` と未移行機の `~/.config/ai-pr` は、ファイルツールの `path` deny と runner の `hide.dirs` の双方で保護する。Opt-In 台帳の編集も人間に限る。
- **生の `chezmoi apply` の許可を完全一致の `--dry-run` / `-n` のみに絞る理由**: `chezmoi` は `--destination` / `-D` や `--exclude` の重複指定で後勝ちするうえ、`--persistent-state` 未指定だと実 `~/.config/chezmoi/chezmoistate.boltdb` を汚染し得る。また `pflag` の短縮フラグ結合（`-vn=false` で dry-run を解除、`-vo FILE` でファイル出力）を末尾ワイルドカード + 個別 deny で網羅するのは破綻しやすい。そのため隔離適用テストは安全に環境分離する `mise run smoke:isolated`（`scripts/isolated_smoke.py`）へ誘導し、生の `chezmoi apply` で `allow` にするのは完全一致の `--dry-run` / `-n`（任意で `-v` / `--verbose` のみ）に限る（既知の限界: `chezmoi.exe` やフルパス指定は別経路）。
- **端末更新の入口**: 他ホストに影響する `mise*fleet-update*` と、`fleet_update.py` / `chezmoi_safe_update.py` の直接実行を `deny`。行頭を代表的な実行形に絞り、ファイル指定に加えて Python / uv の `-m` によるモジュール起動も拒否する。テスト・Git 操作・ファイル閲覧・lint を妨げないことは実エンジンの判定表で検査する。`mise*safe-update*` の `deny` の後ろに、引数なしと `--` に続く `--dry-run` / `--exclude-scripts`（両方の場合は両順序）の完全一致 5 形だけを `allow` にする。
- **端末更新の許可判定の限界**: bash 規則は文字列照合であり、利用者の明示指示や mise のタスク解決先までは検証しない。前置きオプションと `mise r` の代表例は判定表で検査するが、すべての別名・ラッパー・任意コード経由は網羅しない。
  `mise run 'fleet-*'` のようなタスク名グロブや引用符によるタスク名の分割は防ぎきれない。`mise trust` 済みの作業ツリー内での `mise.toml` の差し替えも検出しない。
  エージェントは利用者の明示指示がある場合のみ、本体 `main` で正規の入口を使う。`apply-main` は `github.com/applejxd/dotfiles` の正規 URL だけを許可し、SSH のホスト別名などは拒否する（fail-closed。詳細は [端末の反映と安全更新の境界](security.md#端末の反映と安全更新の境界)）。
- **`external_directory_read` の親ディレクトリ補完と `extensions`・`bin/*` の除外根拠**: `~/.pi/agent/{agents,skills,local-packages}` は秘密ファイルやログを置かない領域のためディレクトリ自体と `/*` を `allow` にして `ls` 摩擦を解消しつつ、`~/.pi/agent` 自体は `deny`、秘密ファイルは `path` deny で保護する（これらの直下やワークスペース根 `.` を起点にした組み込み `grep` / `find` / `ls` の汎用パターン再帰は、`.gitignore` 対象外の配下 `path` deny 対象をすり抜け得る既知の限界を受容し、コマンド実行側は `bwrap` の `--tmpfs` / `/dev/null` で物理マスクする）。一方 `~/.pi/agent/extensions` は配下に `extensions/*/logs` があるため親ディレクトリの `allow` は置かず `ask` を維持する（`grep -r ~/.pi/agent/extensions` による `logs` deny すり抜け防止）。`~/.pi/agent/bin/*` は実行バイナリ（`pi`/`fd`/`rg`）のみでテキスト読取用途が無いため追加しない。
- **開発ツールの読取許可（2026-12-21、Rust・C/C++・Python）**: 依存クレートの実装・標準ライブラリの実装・ヘッダ・CMake モジュール・道具の有無の確認（`ls ~/.cargo/bin` など）は、開発で毎回必要になる。Rust の案件（`retro-slam`）を子スレッドで並列に回したところ、子の確認が読んだ範囲で 10 件前後出て、親が毎回応答した（応答がなければ 300 秒で止まる）ため、道具の置き場に限って `allow` にした（規則 34 件。ディレクトリ自体の `ls` 用と `/*` 配下の対）。**含めないもの**: Cargo の認証情報（`~/.cargo/credentials{,.toml}` は `path` 面で `deny` にし、囲いの中の子プロセスからも隠すため `runner.toml` の `hide.files` にも足した。両者を同じ集合に保つ試験 `test_hide_and_the_path_deny_of_the_file_tools_are_the_same_set` があり、`hide.files` を足さないと落ちることを確かめた）、`~/.cargo/config.toml`（認証付きレジストリの設定を含みうるため `ask` のまま）、uv の認証情報（`~/.local/share/uv/credentials` を含まないよう、処理系の `python` だけを列挙。`tools` は得られる便利さが小さく、中身が未確認のため含めない）、`/usr/lib/ssl`（`/etc/ssl/private` への symlink があるため。照合は symlink の実体のどれかに一致した最後の規則が勝つので、`/usr/lib/*` とすると実体が `ask` でも `allow` になる。そこで `gcc`・`*-linux-gnu`・`cmake`・`pkgconfig`・`python3*` を個別に列挙）。`..` を含む綴りは従来どおり `ask`（`*/../*` が後ろにあり、後勝ち）。書込（`external_directory_write`）は `ask` のまま。判定表に 52 件を足して固定した（`allow` 36・`ask` 13・`path_read` の `deny` 2・`bash` の読取パスの投影 1。`allow` は、ディレクトリ自体と深い綴りの代表例、`ask` は、許可していない根・`config.toml`・uv の認証情報・`/usr/lib/ssl`・`/etc/ssl/private`・`..` の脱出と、書込）。全規則を 1 件ずつ固定したのではなく、代表例である。受容した限界: (1) macOS の Homebrew（`/opt/homebrew`）は判定表だけで、実機は未確認。(2) `*-linux-gnu` の `*` は `/` を跨ぐため、同名を含む深い綴りにも一致する（実在しない綴りで、秘密には届かないと判断。読取のみ）。(3) `mise/installs` と `uv/python` の中身は、実機で確認していない（`.npmrc` は `path` の汎用 `deny` が効く）。(4) symlink の別名との相互作用は、判定表の `alias` の事例が無く、規則の読みから導いたもので、事例では証明していない。別の規則として、変数をコマンドにする形（`time $BIN …`。`<indirection-bash-wrapper>`）も同じ並列の運用で確認が出たが、これは読取許可では解けず、今回は変更していない（性能測定で頻出するなら別件で評価する）。
- **T3 / Orca 添付の取り込み（2026-12-24。`external_directory` に allow を足さない）**: 添付（`~/.t3/userdata/attachments/*`・`~/.orca/agent-session-attachments/*`）は `external_directory_read` だけが `allow` で、`external_directory`（読み書き）には足していない。`@gotgenes/pi-permission-system` `46.1.0` の実エンジンで確認した挙動（判定表 `access` / `access_fold`・`test_external_directory_fold_of_bash_access_matches_the_table`）:
  - **確認なしで通る**: `read` / `grep` / `find` / `ls` と、bash の純粋な読取（`cat`・`head`・`rg`・`ls` 等の pure-reader core）。`cat <添付> > .tmp/<話題>/<名>` は元が読取・宛先が作業ツリー内なので通る。**添付を作業ツリーへ写すときの経路はこれ**（エージェント指示 `agent-instructions-stock.md` の「確認（ask）と安全」にも 1 文で書いてある。`zip` / `tar` も `cat` で写してから `.tmp/` 内で展開する。`unzip -d .tmp/n .tmp/in.zip` は外部パスを含まない）。
  - **確認で止まる（応答がなければ 300 秒で時間切れ）**: `cp`・`mv`・`rm`・`ln`・`unzip`・`tar`。core の外で向きが `unproven` になり、読取と書込の両方の面を調べて厳しい方を取る。書込の面は既定の `*` が `ask` のため `external_directory` の確認になる（絶対パス・`cp -t` でも同じ。`~/` 綴りは実エンジンで手元確認しただけで判定表には載せていない。リテラルの `$HOME` 変数は未検証）。添付の根（`~/.t3/userdata/attachments` 自体）・`~/.t3` 直下・`attachments-evil/`・`..` を含む綴り・`~/.local/share/chezmoi` は `ask`、`~/.pi/agent` は理由付き `deny` のまま。
  - **allow を足さない理由**: `external_directory` の規則は読取・書込の両方の面へ展開される（sugar 展開）うえ、パス単位でしか書けず、`cp` の元だけを通す形に絞れない。`commandEffects` も command 単位の宣言で、`cp` を `read` と宣言すると宛先まで読取扱いになり、`external_directory_read` の allow 領域（`~/.pi/agent/npm/*`・`~/.agents/skills/*` 等。`/tmp/*` は書込も既に allow）への書込が確認なしになるため採らない。足すと添付配下の `rm`・`mv`・リダイレクト・`ln` の宛先が確認なしになり、許可領域内の symlink は実体より後ろの allow が勝つ（判定表の `alias`）ため、添付配下への symlink 設置が `external_directory_read` の境界の外を読む経路になり得る。添付の内容は利用者が貼った外部データで、取り込みに変更権限は要らない。
  - **受容した限界**: 絶対パス・`~/`・`..` を含む綴りだけが `external_directory` の候補になるため、`cd <添付の絶対パス> && cp x.png <作業ツリー内>` や `cd … && rm x.png` のように、`cd` の後の相対オペランドは候補にならず `cd` の読取だけで通る（上流の設計。判定表 `access` に現状を固定。上流が候補にするようになれば表を直す）。この経路は書込にも及ぶため、運用の経路としては案内しない。`pib` 内（`authorizerChain` の `pi-sandbox`）では、実在する外部パスの `ask` は確認を出さず即 `deny` になる。bash の実ゲートそのもの（`path` 面と `bash` 面を含む）は判定表の範囲外で、合成は規則と向きの確認に留まる。Windows での実行は未確認。
- **`commandEffects` と広めの照合**: `git log|status|diff|show`（`--output` なし）と `python3`・`python`・`python.exe`・`py`・`py.exe`（`-c`/`-m` なし）は読取扱い。`docker exec` / `docker container exec` はホスト側のファイルを読む唯一の旗 `--env-file` を `unlessOption` で除外したうえで `effects: []`（ファイル非接触、40.3.0 #880 以降の標準仕様）とし、コンテナ内パス（`/opt/...`・`/synth.py` 等）がホストの `external_directory` として誤判定されるのを防ぐ（リダイレクト・コマンド置換・`docker --config ... exec` は引き続き検査される。`--env` は `--env-file` の前方一致で撤回されるため `-e` を使う）。受容した残余リスクとして、ホストの秘密領域を既に bind mount 済みのコンテナに対する `docker exec ctr cat ~/.ssh/...` も `path` / `external_directory` の候補から外れる（`docker run -v` 自体が fail-closed であり、`pib` 内では Docker 自体が遮断されるため受容）。一方、`docker run` / `docker create` / `docker compose exec` 等は `-v`/`--mount`/`--env-file`/`--device` 等でホストパスを扱い得るため `effects: []` にせず fail-closed のまま保つ（コンテナ内パスを伴う起動は作業ツリー・スキル内の補助スクリプトへ閉じ込めるか、起動後のコマンド実行を `docker exec` へ分ける）。`gh *pr create*`・`chezmoi *apply*`・`git -C` は前置きオプションを読み飛ばすため広めに照合する。
- **`tool_search` / `list_mcp_resources` の受容点**:
  - `tool_search`（`searchAndLoad`）は権限規則を参照しないため、呼び出しが `deny` の `deferred` / `codemode` ツールでも説明文が確認なしにモデルへ届き宣言され得る（呼び出し自体は各ツール規則で止まる）。
  - `list_mcp_resources` / `list_mcp_resource_templates` は、(1) `server` 省略で全対象サーバへ一覧要求（`mcp` 面 ask を通らない）、(2) `cursor` はモデル入力を未照合で渡す、(3) 返る資源名・URI・説明は信頼できない外部入力であり `file://` URI 経由で `path` deny 対象の存在が本文なしで漏れ得る（[根拠](../research/agents/permission-policy-rationale-2026-11.md#pi-組み込みの-mcp-が足すツールの分類2026-11-24)）。
- **未網羅・受容した限界**: `external_directory_read` を `*` にしないのは未列挙の個別設定ファイルがあり得て、かつ `curl` 送信を止めないため。許可領域内 symlink や変数経由・インラインコード・`git -c` 前置き・`npm install foo -g`・Windows の `.exe` 付きやフルパス／`mise exec --` 経由の呼び出し・検索引数中の語への部分一致誤爆（`gh`/`gt` 共通）は完全検出・回避しない。Windows の `~/AppData/Local/Temp/*` には同一ユーザーの他アプリの一時ファイルも同居する（一方 `~/AppData/Local/{mise,Programs/pi,uv}` と `~/AppData/Roaming/uv` は `path_write` で書き込みを `deny` して実行バイナリ・shims の改ざんを防ぐ。詳細は [権限根拠記録](../research/agents/permission-policy-rationale-2026-11.md)）。
- **読取系と保護変更系の境界**: `gh label *` と完全対称に `gt label *`（`gt -* label *` で前置きグローバルフラグも網羅。`gt -R o/r issue create -t "label fix"` のような安全側の誤爆は受容）を `deny` にし、ラベル操作を防ぐ（`gt issue list --label bug` 等の読取フラグは止めない）。`gt branch/tag protect` は `gt branch protection list` 等の読取サブコマンドを止めないよう `gt *branch *protect *` / `gt *tag *protect *` で境界を分けつつグループとサブコマンド間の永続フラグ配置も防ぐ。秘密取得・露出（`gt *auth *token*`・`gt secret *`・`gt -* secret *`・`gt *runner *token*`・`gt *api *registration-token*`・`gt *webhook *--reveal-url*`）と保護規則/管理操作（`gt *pr merge*--admin*`・`gt *api *branch_protections*`・`gt *api *tag_protections*`・`gt *api *admin/*`・`gt admin *`・`gt -* admin *`・`gt *--sudo*`）はいずれも `ask` より後ろに置いて後勝ち `deny` とする。
- **T3 Code の `~/.t3/userdata/secrets/` と `request_secret(delivery: "file")`（`files/*`）の扱い（技術的限界を含む）**:
  - **永続シークレット（`~/.t3/userdata/secrets` および `~/.t3/userdata/secrets/*`）**: Settings に入力した GitHub PAT 等は暗号化なしの平文 `.bin`（`source-control-*.bin` 等）で保存されるため、`path` で理由付き `deny`（`runner.toml` の `hide.dirs`・Claude Code の `Read` deny にも同期）にして全ツールからの読み書きを禁止する（`~/.t3/userdata/attachments/*` の読取 allow は影響を受けない）。
  - **一時秘密ファイル（`~/.t3/userdata/secrets/files/*`）**: `pi-permission-system` の仕様（`ToolCallGatePipeline`・`bash-path.ts`・`bash-external-directory.ts`・`command-effects.ts`）を実ソースで確認した結果、リダイレクト `<` は `SYNTAX_READ_EFFECT` として `path_read` / `external_directory_read` に送られるだけで**コマンド種別（`sudo -S` / `ssh` 等 vs `cat` / `curl`）とパス条件を組み合わせた allow は表現できない**。`external_directory_read` で `files/*` を `allow` にすると `cat <file>` や `curl` による生読み取りまで素通りしてしまい危険なため、`files/*` は安易に `allow` にせず以下で防衛する:
    1. `path` の先頭（`*.env` / `*.env.*`・`*.pem` / `*.key`・`~/.ssh` 等の秘密 `deny` 群より前）に `~/.t3/userdata/secrets` / `secrets/*`（`deny`）→ `secrets/files/*`（`ask`）→ `*/.t3/userdata/secrets/files/{../*,..,*/../*,*/..}` / `~/.t3/userdata/secrets/*.bin`（`deny`）を順に置く（`~` 始まりの `..` は `expandHomePath` の `path.join` で畳まれるため `*/...` を使う）。これにより `evaluateAnyValue` の後勝ち仕様のもとで `..` トラバーサル・`*.bin`・`*.env*`・`*.pem`/`*.key`・`~/.ssh` 等の他秘密への symlink による降格を塞ぎつつ、`path_write` で `files/*` を `deny`（上書き禁止）にする。
    2. 個別ツール規則 `read` / `grep` / `find` / `ls` で `~/.t3/userdata/secrets/files`・`~/.t3/userdata/secrets/files/*` を `deny`（エージェントのファイルツールによる直接読み出し・一覧走査を確実に遮断）。
    3. `bash` からリダイレクト等で参照するときは、利用者がコマンド文字列を見て確認する（`path_read` / `external_directory_read` の `ask`。両ゲートが発火した場合は 1〜2 回確認）。受容する限界: ① `files/` 内に `.bin` 以外の `~/.t3/userdata/secrets/*` ファイルを指す symlink を外部から置いた場合は `evaluateAnyValue` の後勝ちで `ask` になる（`files/` は `path_write` deny のためエージェント自身は作成不可）、② `auto-approve`（旧 YOLO）有効時は `ask` が自動許可されるため `bash` 側の確認は効かず、`read` / `grep` / `find` / `ls` と `path_write` の `deny` だけが残る、③ `pib`（`pi-sandbox-runner`）有効時は `hide.dirs` に `~/.t3/userdata/secrets` が入るため囲い内からは見えず（確認を通しても読めない）、囲いの外・ホスト側 `bash` で使う。
- **作業ツリーの venv と uv・mise の `path_write` deny（2026-12-24。deny は弱めず、案内を足す）**: `uv pip … --python venv/bin/python` は、`uv` が pure-reader core の外で向きが unproven のため `path` の読取・書込の両面で判定される。`venv/bin/python` の値は綴りと symlink 解決後の実体の和集合で、実体 `~/.local/share/uv/python/…`（mise 製の python なら `~/.local/share/mise/installs/…`）が `path_write` の deny に当たって拒否される（`@gotgenes/pi-permission-system` `46.1.0` の実エンジンと、この pi 自身の `bash`・`bg_run` の両方で同じ拒否を 2026-12-24 に実機で確認。同じ判定経路で、ツールごとの差は再現しない）。deny を外しても、実体が作業ツリーの外になるため `external_directory` の書込の面が ask に止まる（判定表 `alias`）。
  - **同じコマンドの判定が途中で変わる条件**: 解決は、検査の時点で実在する symlink だけに働く（上流 #645）。`venv/bin/python` が**まだ無い間は allow**（綴りだけで判定。`uv venv X && uv pip install --python X/bin/python` は検査の時点で `X` が無く通る。通るのは検査の時点と実行の時点の差による偶然）、**実在して実体が uv・mise の管理領域を指した後は deny** になる。設定の更新は無関係（`~/.local/share/uv` の deny は 2026-11-12 から不変。この機の package は 2026-12-03 から `46.1.0`）。コマンド語として使う `venv/bin/python script.py` は path 候補にならず、venv が実在しても通る。
  - **案内（zero 変更で通る形）**: `uv pip … --python <venv のディレクトリ>`（`bin/python` を付けない。ディレクトリ自体は symlink でなく、実体が作業ツリー内に収まる）。4 規則（`~/.local/share/{uv,mise}` と `/*`）の deny 理由に同じ案内を足した（理由はエージェントへそのまま返る）。`VIRTUAL_ENV=<venv のディレクトリ>` も通るが案内しない: 環境変数の代入は path 候補にならず、uv の環境変数（`VIRTUAL_ENV`・`UV_PYTHON`）と `--system` は path ゲートが見ない（既存の受容した限界。uv 管理の実体に `EXTERNALLY-MANAGED` の印があるかは未確認）。
  - **緩めない理由**: (1) `venv/bin/python*` の綴りへ `path_write` の allow を後ろに足すと、同名 symlink 越しの `cp x venv/bin/python` が uv・mise の実体を書き換えられる（実体で deny が当たる設計の目的を潰す）。(2) `commandEffects` で `uv pip` を読取と宣言すると、`--python <uv 管理の実体>` や `--target`・`--prefix` まで読取扱いになる。`unlessOption` は旗の名前の有無だけで、旗の値では分けられない。`--python` を撤回条件にすれば効果が消え、しなければ `--python <uv 管理領域の実体>` を通す。
  - **未検証**: 実在する symlink を使った実ゲート全体の試験は判定表の範囲外（`alias` は規則の評価だけ）。実機の確認は、上のとおり手元で 1 回行った。
- **ホスト専用ゲート**: `bash` は `khron` / `pib-handoff`（`~/.local/bin/khron` 等のパス修飾・引数付きを含む）を deny し、実データの場所を含む `~/.config/pi-sandbox/handoff.local.toml` は `path` deny と runner の `hide.files` で守る。利用者がホストで投函した無毒化ビューだけを `.tmp/inbox/` から読む（[仕様](sandbox/pi-sandbox-runner.md#ホスト側-1-語ゲートpib-handoff--khron)）。
- **方針変更の手順**: `pi-permission-policy.json` を編集し、`test/agents/pi_stock/permission_cases.json` に判定例を追加して試験を通したうえで適用する（[権限の方針の試験](#権限の方針の試験)）。`~/.pi/agent/extensions/pi-permission-system/config.json` を直接書き換えても次回 `apply` で戻る。

### cc-safety-net の規則

package `cc-safety-net` は、破壊的なコマンド（`git reset --hard`・`rm -rf` の危険な対象・`find -delete`）と秘密のパスへのアクセスを、コマンドを解析して止める（設定なしで動く。標準の水準）。規則の配り先は `~/.cc-safety-net/rules/`。遮断メッセージは利用者ポリシーで設定する。

- **`git push` と Git hook 回避を全て止める**（`home/dot_cc-safety-net/rules/dotfiles-guard/rulebook.json`）。`pi-permission-policy.json` の前方一致では読み飛ばしにくい `git -C <dir> push` や結合短縮オプション `git commit -nm` 等を補完するため、`git push`（`subcommand: "push"`・`block_args: ["push"]`）、`git commit` の `--no-verify` / `-n`、`git -c core.hooksPath=/dev/null`（および空指定）を `rulebook_version: 1` でブロックする。`git log --grep push` や `git commit -m 'fix -n handling'` は止めない（試験で確認）。
  - 規則は `rulebook_version: 1` の形（`rulebook_version: 2` の `match.command_path` は `git -C <dir>` を読み飛ばせず見逃すので使わない）。
  - 止めるだけで、確認（ask）にはできない（`cc-safety-net` の仕様）。
- **`bg_run` を shell ツールとして宣言する**（`rule.json` の `command_tools`）。pi-background の `bg_run` は `cc-safety-net` が知らない shell ツールで、宣言しないと中のコマンドを解析しない（`cc-safety-net` の docs の記述。宣言前の挙動は実機で確かめていない）。**宣言した後は、実機で `bg_run` も block された**（2026-11-10。作業ツリーの中の使い捨てリポジトリで `git reset --hard` を、`bash` と `bg_run` のどちらでも止めた）。**試験の注意**: `/tmp` の一時リポジトリでは、`cc-safety-net` が「一時リポジトリの緩和」で `git reset --hard` を通す。最初の試験（2026-11-09。`/tmp` で実行されたのを「解析されない」と読んだ）はこの緩和に当たっていて無効だった。block を確かめる試験は、作業ツリーの中（`.tmp/` など）で行う。`pi-permission-system` は `shellTools` で `bg_run` にも効く。
- **`git branch -D` の遮断時に片付け方を案内する**（`home/dot_cc-safety-net/modify_policy.json.py`）。組み込みの `git.branch-force-delete` は無効化せず、利用者側 `~/.cc-safety-net/policy.json` の `destructive_command_protection.messages` に案内だけを補う。既存の安全設定と利用者独自の文言は維持する。`rules/rule.json` の `overrides` はカスタムルール用である。`git branch -d` が squash 後に削除を断るのは Git 自身の判定なので、CC Safety Net の文言変更の対象外である（[公式仕様](https://ccsafetynet.com/docs/configuration/policy#custom-block-messages)、2.9.0 で 2026-12-29 確認）。
- 配備した規則の確認は `cc-safety-net rule verify`（`$schema` を足すことがある）と `rule list`。規則を足すときは、rulebook に書いて、判定表に例を足す。

### 権限の方針の試験

`test/test_pi_permission_decisions.py` が、方針を**実際の判定エンジンに通して**、表 `test/agents/pi_stock/permission_cases.json`（コマンド → 判定）と照合する。規則の書き間違い・通常の作業を止める誤判定・危険な形の見逃しを、開発の段階で見つけるため。

- `pi-permission-system` の判定エンジンを、auto-approve なし（既定）の状態で直接呼ぶ（`test/agents/pi_stock/permission_check.mjs`。Windows standalone `pi.exe` 環境でも最小スタブと `win32PathFlavor` で動作し、バックスラッシュ・大文字小文字揺らぎ・`..\` トラバーサル・`py -3 -X utf8` も検査する）。bash は複合コマンドの分解とラッパーの床（`<opaque-bash-wrapper>` など）を含む。`cc-safety-net` は `explain` に、リポジトリの規則を `CC_SAFETY_NET_HOME` で渡して通す。
- 方針の bash の規則は、表のどれかの例が当たること（当たらない規則は書き間違いか、表の不足）を検査する。
- 規則が無い（既定の `allow` で通る）ことを意図として固定する例も表に置く。`tachy pr` などの通常操作を `allow`、後ろに連結した `gh pr merge` を `ask` とする（[ADR-0047](../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)）。
- プロジェクト単位の設定（下の節）が、グローバルの方針と合成されることも確かめる。
- **向きと規則の合成**: `access_fold`（`test_external_directory_fold_of_bash_access_matches_the_table`）は、`access` の向きを `external_directory` の読取・書込の面へ当てて厳しい方を取る（unproven は両方）。規則と向きの合成の確認で、実ゲートの代用ではない（`path` 面・`bash` 面は見ない）。
- **範囲外**: bash のトークンを `path` と `external_directory` へ投影するゲート（`cat <秘密のパス>` など。規則の評価だけは surface の表で見る）。エンジンの内部 API を直接呼ぶので、package の版を上げたときに壊れることがある（版は `pi-stock-packages` で固定）。pi の package が無い環境では skip する（skip は通過ではない）。
- **ゲートに見えない出力先**（2026-11-16）: bash のトークンの投影は、コマンドに**明示したパス**（引数とリダイレクト先）を取り出す。出力先が設定や既定で決まるコマンドは、推定しない。`git flow feature start x --worktree` は、`gitflow.worktreePath` の既定が作業ツリーの外（`../<repo>-worktrees/`）で、別の repo で実際に外へ作られた。判定表の `access` で確かめたのは、**外部パスの投影結果**だけである（`git worktree add /opt/wt/x` は外のパス 1 件が `unproven`、引数にパスが無い `git flow feature start x --worktree` と内部のパスの `git worktree add .tmp/worktrees/x` は、外部パスが 0 件）。`[]` は「外部パスとして出ない」の意味で、実ゲートで確認が出ないことまでは証明しない（実ゲートは判定表の範囲外）。対策は、パスを引数に出させることではなく、**設定の既定を作業ツリーの中にすること**（`home/dot_config/git/config.tmpl` の `[gitflow] worktreePath`。主 worktree のルート基準。[ブランチモデル](development.md#ブランチモデルgithub-flow)）と、常設の指示で「出力先が既定で決まるコマンドは、実行前に確かめる」こと。`git flow * start` を「引数に `.tmp/` が無ければ deny」にする案は、この repo の通常の操作（引数にパスが無い）を止めるので採らない。

### プロジェクト単位でデータセットを読み取り専用にする

作業ツリーの外にあるデータセット（例: `/data/datasets`）を、**そのプロジェクトでだけ**、読み取りを確認なしにし、書き込みは確認（ask）のままにする手順。グローバルの方針は `/tmp/*` と Windows ユーザー Temp（`~/AppData/Local/Temp/*`）だけを事前許可している。前提は auto-approve を切っていること（auto-approve が入っていると ask は自動承認され、事前許可の意味がない）。
個人マシン固有の上書きを共有リポジトリへ入れたくない場合は、`.pi/extensions/pi-permission-system/config.local.json`（`46.1.0` 以降。上流 `docs/configuration.md`「Machine-local files」の推奨に従い、対象リポジトリの `.gitignore` へ追記して使う）に置ける。

1. プロジェクトを、pi の信頼の確認で許可しておく。**未信頼のプロジェクトの設定は読まれない**（警告が出る。拡張の仕様。プロジェクトの設定でグローバルの方針を緩められないようにするため）。
2. プロジェクトの直下に `.pi/extensions/pi-permission-system/config.json` を作る。

   ```json
   {
     "permission": {
       "external_directory_read": { "/data/datasets/*": "allow" }
     }
   }
   ```

3. pi を起動し直す（または `/reload`）。

- **パターンの書き方**: 末尾の `/*` が必須。`*` はサブディレクトリを含めて一致する（`**` は書かない）。`/data/datasets` 自体（ディレクトリの一覧など）も許すなら、`"/data/datasets": "allow"` を足す。`~/datasets/*` のように `~` も使える。シンボリックリンクは、参照したパスと実体のどちらにも一致する（作業ツリー内のリンクが外を指す場合も、実体で「外」と判定される）。
- **読み取りだけ許し、書き込みは禁止にする**: `external_directory_write` に同じパターンを `deny` で足す。足さなければ、書き込みはグローバルの `ask` のまま。
- **bash からの読み取り**: `cat`・`head`・`tail`・`wc`・`rg`・`grep`・`ls`・`sed`・`awk`・`sort`・`diff`・`stat`・`find` などの読み取り専用のコマンドと、`read`・`grep`・`find`・`ls` のツールは、読み取りと分かるので許可される。`python train.py --data /data/datasets/x` のように**読み書きを判別できない**ものは、書き込みの面も見て ask になる。確認画面の「このセッション中は許可」で通すか、書き込みも許すなら `external_directory`（読みと書きの両方）を使う。
- **他の判定は変わらない**: `path` の deny（`.env`・秘密鍵など）は、この許可よりも優先して効く。
- 確認済み: グローバルの方針との合成（読みは許可・書きは ask・他の場所は ask）と書き込みの deny は `test_pi_permission_decisions.py` の表（`project`・`project_deny_write`）。bash 経由の判別は拡張の docs による（実機では未確認）。

### MCP 設定

- `~/.pi/agent/mcp.json` を `modify_mcp.json.py.tmpl`が配る。`[[mcp]]`（`clis` に `pi` を含むもの）から `mcpServers` を作る。仕様は [MCP サーバの設定](mcp-servers.md)。
- 宣言したサーバだけを更新し（`command` / `args`）、利用者が足したサーバと利用者のキーは保つ。壊れた JSON は触らない。何度流しても同じ結果。
- **package の一覧の変更**: `pi-web-access` を外した（家の検索は自作の MCP `websearch`）。`pi-mcp-adapter` は 2026-11-17 に、会社 PC からも外した（どの機も pi 組み込みの MCP。[理由](mcp-servers.md#pi-mcp-adapter-を使わない理由2026-11-17)）。評価は [記録](../research/agents/pi-stock-packages-evaluation-2026-11.md)。
- **permission**: `mcp` は `"*": "ask"` のまま、`websearch`・`agentcore-websearch`（サーバ名だけのルール）を allow。他の MCP は ask。 T3 Code のツールは、[別に決めている](#t3-code-の-mcp-ツールの権限)。
- **未確認**（実機）: permission-system は `mcp` に allow が 1 つでもあると `mcp_status` などの探索系を自動で allow にする、と docs にある。実挙動は未確認。

### T3 Code の MCP ツールの権限

T3 Code 内で pi を起動すると、T3 の MCP ツール（91 本、`mcp__t3-code__<名前>`）が追加される。既定は `ask`（`"*": "ask"`）で、サーバ単位の `t3-code` allow は置かず**ツール名ごとに個別許可**（`t3-code:<名前>`）する（名前単位のため引数の中身は区別しない）。

#### 分類一覧（全 91 本: allow 56 / ask 35）

| 区分 | 件数 | 主なツール・方針 |
| --- | --- | --- |
| allow: 読み取り・PR/Issue/リンク参照 | 25 | `orchestrator_capabilities`, `task_status`, `t3_thread_list/search/read/wait`, `t3_worktree_list/status`, `list_thread_pull_requests`, `read_pull_request_guide`, `t3_project_list/read`, `t3_environment_read/links`, `list_scheduled_tasks`, `t3_preview_list`, `preview_status`, `t3_theme_read`, `device_list`, `pull_request_read/list`, `ci_logs`, `list_issues`, `read_issue`, `list_thread_issues` |
| allow: 表示・ブラウザ閲覧・HTML 描画 | 12 | `send_to_user`, `preview_open/navigate/snapshot/wait_for/resize/set_appearance`, `preview_recording_start/stop`, `t3_preview_close`, `html_preview`, `html_render` |
| allow: 元に戻せる整理・監視 | 11 | `t3_thread_update/organize`, `link/unlink_pull_request(s)`, `watch/unwatch_pull_request`, `link/unlink_issue`, `t3_background_wait` |
| allow: 新規スレッド・送信・子の起動と取消 | 5 | `t3_thread_launch`, `create_threads`, `t3_thread_send`, `delegate_task`, `task_cancel` |
| allow: Issue の作成 | 1 | `create_issue`（2026-12-20。[ADR-0047](../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md) §4。T3 の専用スレッドが Issue を登録するため。対象はそのプロジェクト自身の tracker。`projectId` の中身は名前単位の判定では区別できない（受容）。会社の機にも共通の方針として及ぶ。会社の機で `applejxd/dotfiles` に作らない規則は、`AGENTS.md` の指示で守る） |
| allow: PR の作成・マージ | 2 | `pull_request_create`, `pull_request_merge`（2026-12-20。[ADR-0047](../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md) §2。`create` の push 先は全 repo 共通の pre-push ガードが止める（[security.md](security.md#全リポジトリ共通の-git-hook)）。`merge` の `repository` 引数は名前単位の判定では区別できない） |
| ask: 既存スレッド添付送信・停止・変更 | 6 | `t3_thread_send_attachments`, `t3_thread_interrupt`, `t3_workflow_stop`, `t3_thread_transfer`, `t3_thread_configure`, `t3_queue` |
| ask: GitHub 書き込み系 | 6 | `pull_request_update/respond/review`, `ci_rerun`, `comment_on_issue`, `set_issue_state` |
| ask: スケジュール・設定・環境変更 | 12 | `schedule_task`, `delete_scheduled_task`, `run_scheduled_task_now`, `t3_project_*`（4 本）, `t3_environment_preferences_update`, `t3_theme_set`, `t3_environment_link/unlink`, `t3_worktree_handoff` |
| ask: ブラウザ操作系 | 3 | `preview_act`, `preview_evaluate`, `preview_dialog` |
| ask: その他（別途検討） | 8 | `request_secret`, `t3_pending_request`, `write_pull_request_guides`, `t3_attachment_prepare_upload/discard`, `device_open/close/screenshot` |

#### T3 のソースで確かめたこと（2026-11-21）

| 対象 | ソース確認の要点（`apps/server`・`apps/web`、全体の保証ではない） |
| --- | --- |
| `html_render` | `BrowserDocumentFrame.tsx` の opaque iframe（`sandbox="allow-scripts allow-forms"`）で描画。CSP（`http.ts`）に `connect-src`/`img-src`/`form-action` の制限は無く、描画時に外部へ通信し得る |
| `html_preview` | `htmlRender/headlessChrome.ts` で描画し、`publicProxy` がループバック・プライベート IP（`10/8`・`172.16/12`・`192.168/16`・`127/8`・`169.254/16`・`100.64/10` 等）を拒否。公開宛先へは届く |
| `preview_*` | Playwright 経由でブラウザ操作。`publicProxy` 相当の宛先制限は見つからずローカル開発サーバへ届く（サーバ側タブとデスクトップ側タブの差異は未確認） |
| `path` / ローカル画像埋込 | `readPageFile` は `.html`/`.htm`・非リンク・通常ファイル・T3 内部除外を検査する。一方 `inlineLocalImages` には同様のパス検査が無く、T3 サーバ権限で読める画像（最大 10 MiB）を data URI 埋め込みでき、pi の `path` deny も掛からない |
| `delegate_task` / `task_cancel` | `delegate_task` は別プロバイダへ `task` 文字列を渡せ、実行モードは `resolveRuntimeMode` で親以下（`runtime_mode_escalation_denied`）。`task_cancel` は自スレッド起源のタスクのみ停止（`assertStoppable`） |

#### 受容しているリスクと注意点

- **外部送信（プロンプトインジェクション）**: `preview_open`・`preview_navigate`・`html_preview`・`html_render` はモデルが書いた URL/HTML から外部へ通信できる。完全遮断すると制限が強すぎるため利用者がリスクを受容して allow にしている（2026-11-21。既存の `publicProxy` プライベート IP 遮断や `permission.path` の秘密ファイル deny は維持。見送った対策候補は [2026-11-21 記録](../research/agents/permission-policy-rationale-2026-11.md#t3-code-の-mcp-ツールの-allow-の拡大2026-11-21)）。
- **実測済みの境界と未確認・利用者受容の事項**:
  - `delegate_task`（2026-12-01、Windows / WSL 実機実測。`pi-subagents@0.87.0`・`@gotgenes/pi-permission-system@42.0.0`・`cc-safety-net@2.7.6` 時点。[詳細](../research/agents/subagent-safety-boundary-t0-2026-12.md)）: Pi 子スレッドは親と同等の通常 Pi セッションとして起動されるため、グローバルの `pi-permission-system`（`bash`/`path` deny・`ask` の 300 秒自動拒否を含む）と `cc-safety-net` は適用される一方、`pi-subagents` の agent frontmatter（`permission: { external_directory: deny }`）と Linux/WSL の `pib` 囲い（`PIB_SANDBOX`）は引き継がない（Windows 実機では親相当の `external_directory_read` 許可で `~/.pi/agent/settings.json` を読めた）。親相当の実行経路としてリスクを受容し、`t3-code:delegate_task` は `allow` を維持する（最新版 `0.91.0` / `46.1.0` / `2.9.0` 反映後の再実測と、Pi 以外のプロバイダ指定時の境界は未確認）。
  - `t3_thread_launch`・`create_threads`・`watch_pull_request`: ツール定義上は既存スレッド不干渉／親以下の権限／監視設定のみだが T3 ソース未確認・利用者受容（起動系は初回ターンでトークン消費あり）。
  - `t3_thread_send`: 既存・完了スレッドへのメッセージ送信・操舵・再起動を行える。呼び手より広い権限モードのスレッドへは送れない制約がある一方、呼び手自身が `full-access` の場合は他スレッドへの送信・再起動が通る点と相手ターンのトークン消費は利用者受容（2026-12-09）。
  - `t3_thread_read`（他スレッドの子の結果を「配信済み」にし得る）・`t3_environment_read`・`send_to_user`（外部画像取得の有無）。
  - 会社方針が T3 のブラウザ・描画ツールを禁じていないか、サーバ側ブラウザのプロファイルにログイン情報があるかは未確認。
- **囲いの外で動く**: T3 のツールは `pib` サンドボックスの外で動くため、`pib --offline` では止まらない。完全オフラインが要る作業では T3 ツールを使わない（または deny にする。deny にした MCP ツールはモデルから隠れる）。
- **`dotfiles` リポジトリ限定の `ci_rerun` 許可と `pull_request_create` 禁止**: プライベートリポジトリでの GitHub Actions 課金を防ぐため、グローバルの `pi-permission-policy.json` では `t3-code:ci_rerun` を `ask` のまま維持する。公開リポジトリであるこの `dotfiles`（および worktree）内でのみ、プロジェクトスコープ設定 `.pi/extensions/pi-permission-system/config.json` で `permission.mcp["t3-code:ci_rerun"] = "allow"` を有効化し、あわせて `permission.mcp["t3-code:pull_request_create"]` を理由付き `deny`（ボット名義の `tachy pr` 運用を強制し、本人名義 PR による `CODEOWNERS` 自己 Approve 不可を防ぐ）にする（`@gotgenes/pi-permission-system` `44.0.0` `#1108` のスコープ合成規則によりグローバルの `"*": "ask"` や他の `t3-code:*`（`pull_request_merge`・`pull_request_review` 等）の `ask` は緩まないことを `46.1.0` の実エンジンで確認済み。プロジェクト信頼済みのディレクトリでのみ読まれる）。再試行の条件と上限は [ai-pr-pipeline の提出後の監視と着地](../../home/dot_agents/skills/ai-pr-pipeline/SKILL.md#提出後の監視と着地) に従う。
- **検証**: `test/agents/pi_stock/permission_cases.json` の `t3_mcp`（91 本）およびプロジェクト設定の合成を実判定エンジンで検査する。T3 ツールが増減したら表と方針を揃える。

### 追加の package

評価と決定は [評価の記録](../research/agents/pi-stock-packages-evaluation-2026-11.md)。いずれも `pi-stock-packages` で版を固定して参照する（コードは取り込まない）。

| package | 役割 | 設定・permission |
| --- | --- | --- |
| `pi-background@0.4.8` | 背景シェル実行。`bg_run`・`bg_status`・`bg_kill`・`/bg`。bash が 120 秒を超えると自動で背景化し、終了で親を起こす | 設定項目は任意（`PI_BACKGROUND_SETTLE_WAIT` は未設定・既定 OFF を維持）。`shellTools` に `bg_run`、`bg_status`・`bg_kill` は allow |
| `@narumitw/pi-btw@0.65.0` | `/btw <質問>`。本体と別のスレッドで質問する（モデル・思考レベルは別に指定可）。ツールは登録せず、モデル呼び出しもツールなし。本体へは明示したときだけ戻せる | 既定のまま（`pi-btw.json` は配らない）。ツールを足さないので permission は不要 |
| `pi-show-token-rate@0.3.0` | ステータス行に TPS（ストリーム中は直近の窓の値）と TTFT を出す。コマンド `/token-rate` で表示を切り替える。ツールは登録しない。ファイル・ネットワーク・子プロセスを使わない | 設定ファイルは配らない（既定のまま）。permission は不要。自作の `speed` は stock では配らないので、ステータスの競合は無い |
| `pi-workspace-history@0.5.3` | `/undo`・`/redo`・`/diff`・`/checkpoint`・`/history-status`（組み込み `/tree` にファイル復元を連動）。操作前後の作業ツリーを `~/.pi/agent/state/workspace-history` の別 bare repo に非同期で保存する（利用者の `.git` には書かない） | 既定のまま（`settings.json` の `workspaceHistory` は配らない）。ツールは足さない。保管先 `~/.pi/agent/state/workspace-history`（および旧 `~/.pi/agent/ayu`）は `path` deny ＋ `runner.toml` の `hide.dirs` ＋ Claude `Read` deny で保護する |

`pi-plan-mode` と `pi-goal` は撤去済み。旧 `pi-plan-mode.json` は `.chezmoiremove` で片付ける。`/plan` は[プロンプトテンプレート](#プロンプトテンプレート)として配る。

- **限界**:
  - `bg_run` は、`cc-safety-net` の tool 名の既定（`bash`・`powershell` だけ）には入っていないが、`rule.json` の `command_tools` で宣言すれば解析される（[cc-safety-net の規則](#cc-safety-net-の規則)。宣言した状態で、`bg_run` 経由の `git reset --hard` が block されることを実機で確かめた）。`pi-permission-system` の deny・ask は `shellTools` 経由で効く。
  - pi-background の自動背景化は、pi 組み込みの bash のときだけ効く。**bash を置き換える拡張（サンドボックス系・`pi-patty-bg-tasks` など）を入れない**。入れると無効になる。pi を閉じると実行中の job は死ぬ。
  - `pi-workspace-history`（MIT）へは 2026-11-30 に、アーカイブ済み（2026-07-28 保守終了）かつ Windows で `Checkpoint failed` が起きていた `@ayulab/pi-rewind@0.4.6`（GPL-3.0）から乗り換えた（評価は [pi-workspace-history 乗り換え評価](../research/agents/pi-stock-packages-evaluation-2026-11.md#pi-workspace-history-への乗り換え評価と決定2026-11-30)）。戻せるのは作業ツリーの管理対象ファイルだけ（`git commit`・ブランチ操作・push、および `.env` / `.env.*` / `node_modules/` / 10 MB 超の新規ファイルは対象外）。
  - **`pi-workspace-history` が戻せるのは、pi を起動した作業ツリーだけ**（README の「What Undo Covers」）: 入れ子の git リポジトリ（worktree を含む）は外側のスナップショットから除外され、初回のみ警告を出して戻さない。
    このリポジトリの実装は `.tmp/worktrees/<名前>/`（入れ子の worktree）で行い、`.tmp/` は `.gitignore` の対象でもある。**本体（`develop`）から起動した pi の `/undo` は、worktree の中の編集を戻さない**。worktree の編集を戻したいときは、その worktree のルートで pi を起動するか、git（細かいコミット）で戻す。
  - **旧 `~/.pi/agent/ayu` の扱い**: 既存端末に残った旧 `pi-rewind` のスナップショットがエージェントに読まれないよう、`pi-permission-policy.json` の `path` deny・`runner.toml` の `hide.dirs`・`claude-permissions.json` の `Read` deny に残している（全端末の残骸を手動削除した後に撤去可能）。
- **導入の条件（実機での確認。すべて未確認）**:
  - pi-workspace-history: 実機反映（`mise run safe-update`）後に `/history-status` で `active` になること、worktree の中で `/undo`・`/redo`・`/diff` して `git status`・`git reflog`・`git stash list` が汚染されないこと、Pi 1.6.1 の Windows 実機で非同期スナップショットが失敗しないこと。
  - pi-background: 12 分のコマンドで、終了時に親が起きること。
  - pi-btw: `chezmoi apply` 後に pi 1.5.0 が package を取得して `/btw` が動くこと。Orca の端末での表示。**質問と選んだ文脈は、選んだモデルの提供元へ送られる**（README の記述。未検証）。
  - pi-show-token-rate: `chezmoi apply` 後に pi 1.5.0 が package を取得してステータス行に出ること。Copilot 経由（reasoning がストリームに出ない場合）で数値が極端に過小にならないこと。Orca の端末での表示。他のステータス表示と競合しないこと。（すべて未確認）

### 拡張の追加と削除

`home/.chezmoitemplates/pi-stock-packages` を編集して `chezmoi apply`（1 行に 1 つ、`npm:<名前>@<版>`）。
版を固定した npm の package は再取得されない。版を上げるときは書き換える。

### 自作の拡張の置き場

自作の拡張（[ADR-0031](../adr/0031-evaluate-existing-extensions-first.md) の例外の一覧にあるもの）は、先例（`pi-permission-explain`・`pi-sandbox-toggle`・`t3-usage-status`。2026-11-19 にここへ記録）に従う。

- **置き場**: `home/dot_pi/agent/local-packages/<名前>/`（配備先は `~/.pi/agent/local-packages/<名前>/`）。pi の package の形で、`package.json` の `pi.extensions` が実装の入口を指す（例: `./src/index.ts`）。本体が提供する依存は `dependencies` に入れず、使う場合は `peerDependencies`（`optional`）にする。
- **読み込み**: `pi-stock-packages` に `./local-packages/<名前>` を 1 行足す（`settings.json` からの相対パス）。OS を限るなら、その行だけをテンプレートの条件で囲み、`.chezmoiignore.tmpl` でも配備を除く（`pi-sandbox-toggle` は Linux だけ）。OS を問わない拡張（`t3-usage-status`）は無条件の 1 行にする。
- **配らないもの**: stock は、自作の拡張のコードを `~/.pi/agent/extensions/` へ配らない（そこにあるのは package の設定だけ）。
- **保護**: 配備先は `path_write` で deny（`~/.pi/agent/local-packages`。[判定表](#権限の方針の試験)）。囲いの外の pi 本体で実行されるコードなので、ファイルの道具で書き換えさせない。
- **試験の登録**: `test/test_<名前>.py` を作り、`scripts/verify.py` の `Rule` に `home/dot_pi/agent/local-packages/<名前>/**` を登録する。配線（`pi-stock-packages` の 1 行）は `test/test_pi_stock_config.py` の `LOCAL_PACKAGES` と配線の試験で固定する。

### worktree への project trust 継承

自宅・会社・全 OS の標準 Pi で [`pi-worktree-trust`](../../home/dot_pi/agent/local-packages/pi-worktree-trust/README.md) を既定で読み込む。
Pi の `trust.json` は `cwd` とその親階層しか探索しないため、T3 Code 等が別パス（`~/.t3/worktrees/…` 等）に切った Git worktree では、本体リポジトリが信頼済みでも未信頼扱いとなりプロジェクト配下の `.pi/` 設定・スキルが読まれない（RPC モードでは確認ダイアログも出せない）。

- **使う API と性能境界**: `pi.on("project_trust")` と `@earendil-works/pi-coding-agent` の `ProjectTrustStore` / `getAgentDir` を使う（単体バイナリ版 Pi で jiti alias を確実に通すため入口 `src/index.js` は静的 namespace import とし、個別 export 不在・例外時は `src/core.js` 側で `{ trusted: "undecided" }` へ落とす）。会社 Windows のファイル/プロセス監視フック負荷を増やさないよう `git` 等の子プロセスは一切起動せず、`node:fs` の読み取りだけで判定する（通常の `.git` ディレクトリや非 Git フォルダでは `ProjectTrustStore` も開かず `{ trusted: "undecided" }` を返す）。
- **明示設定の優先と本体検証**: `event.cwd`（および `realpath` 正規化パス）に対する `store.getEntry(...)` が既に非 `null` の場合は介入せず `{ trusted: "undecided" }` を返し、worktree 側や親フォルダの明示拒否（`decision: false`）を上書きしない。未登録のときだけ、最初に見つかる `.git` 通常ファイル（8 KiB 以下、非 symlink）の `gitdir:` → `<gitdirReal>`（`<commonGitDirReal>/worktrees/<entry>` 直下、実 Git が書く逆リンク `<gitdirReal>/gitdir` が存在する場合は一致必須とし最小合成フィクスチャ互換のため `ENOENT` のみ許容）→ `commondir` → `<commonGitDirReal>`（basename `.git`）から本体 `<mainRepo>` を特定し、`store.getEntry(mainRepo)?.decision === true` のときだけ `{ trusted: "yes", remember: false }` を返す（`trust.json` を短命な worktree パスで肥大化させない）。破損・巨大ファイル・例外時はすべて `{ trusted: "undecided" }` にフェイルクローズする。
- **受容するリスク**: 信頼境界は本体リポジトリ単位となるため、信頼済みリポジトリで外部 PR ブランチ等の worktree を開いた場合もそのブランチ内の `.pi/` 設定・拡張・スキルが確認なしで読まれる（利用者受容。未信頼の外部ブランチを検疫したい場合は対象 worktree または親ディレクトリに `/trust` で拒否を保存するとそちらが優先される）。
- **撤去条件**: Pi 本体または T3 Code 側が信頼済みリポジトリの Git worktree への project trust 継承を標準提供したとき。撤去時は `pi-stock-packages`・ローカル package・試験・検証規則を外し、`.chezmoiremove` で配備済みを削除する。

### Copilot Gemini の画像ガード

自宅・会社の標準 Pi で [`pi-copilot-image-guard`](../../home/dot_pi/agent/local-packages/pi-copilot-image-guard/README.md) を既定で読み込む。
対象は Copilot 経由の Neon・Carbon・Argon・Hydrogen・3.8 Flash。送信用コピー（`context_with_system`）で、実際に到達し後続に正常完了した `assistant` 応答（`stopReason` が `error` / `aborted` 以外）が存在する確認済み画像だけを即座に固定テキストへ畳み（Ephemeral Image Tail）、未読画像（上限内のエラー・中断後に「続けて」や `custom` 通知が挟まった場合を含む）は保護し続ける（ただし直前の失敗試行と新しい `user` メッセージの合算が上限を超える場合に限り、セッション文鎮化を防ぐため上限内に収まる最古の `user` 境界より前の失敗試行画像を「確認済み」と区別した未到達・モデル未確認の固定文へ畳み、後続の正常応答後も未到達扱いのまま固定する）。これにより連続視覚検証でも生画像が蓄積せず、確定済みプレフィックスの Prompt Cache も壊さない。現在の試行だけで上限（10 枚・全体 4 MiB）を超えた場合は送信前に中止する。Sol・Claude・Google 直接 API・Bedrock、既定モデルの割り当ては変えない。あわせて `modify_pi_stock_settings.py.tmpl` は `httpIdleTimeoutMs` 未設定時に `900000`（15 分）を補い、巨大 `toolCall` 生成中の無通信による 5 分切断（`UND_ERR_BODY_TIMEOUT`）を防ぐ。

既存環境では `chezmoi apply ~/.pi/agent/local-packages/pi-copilot-image-guard ~/.pi/agent/settings.json` で配備し、Pi を開き直す。

**撤去条件**: Pi 本体・Copilot 側・代替拡張が、利用中の Pi と Copilot の経路で同等の画像対策を提供したら削除する。履歴のみの省略と、現在ターンだけでの超過時に画像を捨てずに止める挙動を先に確認する。撤去時は `pi-stock-packages` の登録、ローカル package、専用試験・検証規則を外す。配備済みのディレクトリは `.chezmoiremove` で削除する。

### Windows

pi 本体と設定（`~/.pi/agent/`）は Windows にも配る。`prompts/`（`/fleet`・`/stepback`・`/plan`）は全 OS、囲い（`pib`・`pi-sandbox-runner`）は Linux / WSL だけに配る。
会社 Windows（`is-work` が `true` かつ `.chezmoi.os == "windows"`）では、T3 Code（常時 `--mode rpc`）使用時に 100% 死に機能となり常駐ファイルフックの負荷源になる 2 パッケージ（`npm:pi-workspace-history@*`・`npm:@narumitw/pi-btw@*`）に限り、`settings.json` の `packages` を `{"source": "<pkg>", "extensions": []}` にして拡張読込を止め、あわせて `workspaceHistory.enabled: false`（未設定時のみ）を補う。T3 Code 上で稼働している他の拡張（`pi-show-token-rate`・`t3-usage-status`・`pi-worktree-trust`・`pi-subagents`・`pi-permission-system`・`cc-safety-net` 等）は一切無効化しない（撤去条件: 会社 Windows での常駐ファイルフック運用が解消されたとき、または各パッケージ側が RPC モード時の無負荷化に対応したとき）。
`~/.config/pi`（撤去した自作ハーネス）は、どの OS でも配らず、`.chezmoiremove` が配備済みを消す。除外を外す記述（`!.config/pi/`）を足してはならない:
ソースと削除が同じ対象を指すと、`chezmoi: .config/pi: inconsistent state` で apply が止まる（2026-11-11 に Windows の機で発生。試験 `test_ignore_never_unignores_config_pi`）。

試験は `test/test_pi_stock_config.py`（`chezmoi execute-template` で描画して確かめる。実機の apply は行わない）。

### テーマ（iceberg）

pi の配色テーマ `iceberg`（暗色）を配る。目的は配色の読みやすさ（タイトル・選択行・警告のコントラスト）を上げること。テーマは JSON の設定ファイルだけで、拡張（コード）は足さない。

- **配るファイル**: `home/dot_pi/agent/themes/iceberg.json`（配備先は `~/.pi/agent/themes/iceberg.json`）。組み込みの `dark.json` と同じキー構成（`colors` は全トークン）。`.chezmoiignore.tmpl` では除外しないので、custom / stock のどちらでも配られる。
- **選び方**: `/settings` の Theme で `iceberg` を選ぶ。または `~/.pi/agent/settings.json` に `"theme": "iceberg"` を書く。**リポジトリは `theme` を配らない**（利用者のキーなので、利用者が選ぶ）。
- **何を変えるか**: 配色だけ。**確認画面に枠や背景は付かない**（それは別の問題で、このテーマでは直せない）。
  - `text` は `#c6c8d1`。`muted` は Iceberg のグレー `#6b7089` では暗いので、`#9399b2` に明るくした。
  - `accent`（確認画面のタイトルと選択行）は暖色の橙 `#e2a478`、`warning`（規則に当たったコマンドの強調）は明るい橙 `#e9b189`、`error` は赤 `#e27878`、`success` は緑 `#b4be82`。
  - 背景系（選択行）は `#161821` より少し明るい暗色（`#272c42`）。
  - **会話・ツールのブロックの境界**（2026-11-10。小さい画面で、ブロックの境目が見えにくかったため）: 枠線は theme では引けない（pi の設定にも無い）ので、**背景の明るさの差と色相**で出す。**端末の背景は theme が決めない。** 最初の調整は iceberg の `#161821` だけを基準にしたが、実機（iPhone の Orca）のスクリーンショットの画素を測ると端末の背景は `#282c34` で、調整後の背景との比は 1.05〜1.17 しかなかった。そこで、**どちらの背景に対しても比 1.3 以上**になる、端末の背景より明るい色にした: ユーザーの入力 `#30436d`（青。`#282c34` に対して 1.43）・実行中 `#3a4052`（灰青。1.36）・成功 `#2d4d44`（緑。1.50）・失敗 `#643640`（赤。1.43）・拡張のメッセージ `#443a66`（紫。1.36）。ツールの見出し（`$ コマンド` の行）は `toolTitle` を青（`#9dbad9`）にし、出力 `toolOutput` は `#b8bdd2` にした（各背景で 4.5 以上）。本文は各背景で 5.9 以上。**`bg_run` の「Background $ …」の行と、pi-subagents の「async subagent」の表示は、背景を持たない**（画素が端末の背景と同じ `#282c34`）。拡張が自前の描画（`renderShell: "self"` 相当）で出すため、theme の背景のトークンが効かない。色は文字色（`accent`・`muted`）だけ。枠線や背景が要るなら、拡張の描画を差し替える必要があり、自作は最後の手段なので見送る。
  - **入力欄の枠は、思考の深さで色が変わる**（pi 本体の仕様。`thinking*`）。常用する `xhigh` がエラーの赤に見えないよう、寒色から暖色へ順に: `off` グレー `#6b7089` → `minimal` スレート `#7788a7`（グレーと青の中間）→ `low` 青 `#84a0c6` → `medium` シアン `#89b8c2` → `high` 紫 `#a093c7` → `xhigh` 明るい紫 `#ada0d3` → `max` 明るい橙 `#e9b189`。`xhigh` までは赤系を使わない。`high` と `xhigh` の差は小さい（同じ紫の明るさ違い）。枠としての見え方は実機で未確認。
- **出典**: [Iceberg](https://github.com/cocopon/vscode-iceberg-theme)（cocopon。MIT）の terminal の色（2026-11-10 取得）。パレットに無い色は、`muted`・`dimText` と、背景系の暗色（パレットの色を `#161821` と混ぜたもの）だけ。
- **コントラストの実測**（WCAG。背景 `#161821`。`test/test_pi_theme.py` が検査する）: `text` 10.6（要 7 以上）・`muted` 6.27・`accent` 8.27・`warning` 9.37・`error` 6.06・`success` 8.96・`mdLink` 8.17（いずれも要 4.5 以上）。`dim`（`#7a8099`）は 4.53。
- **未確認**: iPhone の Orca での見え方（ブロックの背景を変えた効果は、実機で見てから調整する）。`system` テーマ（端末のパレットから自動で作る既定）との比較。
- **戻し方**: `settings.json` の `theme` を消すか、`/settings` で `system` を選ぶ。
- 試験は `test/test_pi_theme.py`（pi 本体が無くても動く。組み込み `dark.json` が見つかるときだけ `colors` のキー集合の一致も見る。見つからなければ skip で、skip は通過ではなく未検査）。

### 圧縮の設定

方針と初期検討の経緯は [記録](../research/agents/long-context-compaction-paper-2026-11.md)、40 モデル閾値・常駐引き算・`planner` 委譲の根拠と実測は [2026-12 の調査・発火実測](../research/agents/context-strategy-and-planner-2026-12.md)（50 万トークン超での無通信タイムアウトや 4 MiB 圧迫、段階課金ティア超過を避けるため、窓いっぱいまで使わずに圧縮する）。

- **package**: `npm:@thgilciffart/pi-compaction@0.3.1`（`pi-stock-packages`）。要約の指示の恒久設定だけに使う。
- **`~/.pi/agent/compaction.json`**: `home/dot_pi/agent/modify_compaction.json.py.tmpl`が配る。
  - `defaults.instructions`: 続きの作業のための brief を作る指示（日本語 10 項目）。リポジトリの値に**強制**する。Pi 本体の圧縮入力は各ツール出力を先頭 2,000 字に切るため、パス・件数・失敗原因は会話本文の確定事実から拾い、見えない出力には再取得用の狭いコマンドを残す。
  - `defaults.onError`: `"default"`（無いときだけ補う。要約に失敗したら本体の既定で圧縮する）。
  - `auto`・`model`・`effort`・`style` は配らない（利用者が `/compaction-settings` で足したキーは保つ。`models` など他のキーも保つ）。壊れた JSON は触らない。何度流しても同じ結果。
- **`compaction.modelOverrides`（`~/.pi/agent/settings.json`）**: `modify_pi_stock_settings.py.tmpl` の `COMPACTION_MODEL_RESERVES` が、家・会社を問わず Pi 1.10.0 の Copilot / Bedrock カタログに載る対象モデルに適用される。発動点は「コンテキスト窓 − `reserveTokens`」。

  | 対象 | `reserveTokens` | 発動点 |
  | --- | ---: | --- |
  | Copilot の 1M〜1.05M 窓、Bedrock の Sonnet / Opus 1M 窓 | `650000` | 350k〜400k |
  | Bedrock OpenAI の 1.05M 窓 | `790000` | 260k（272k の倍増ティア手前） |
  | Copilot / Bedrock の Haiku 5.5 | `905000` | 95k（100k の 5 倍ティア手前） |
  | Copilot の Grok 4.5 / 4.7（500k 窓） | `305000` | 195k |
  | Bedrock の Grok 4.7（524,288 窓） | `329288` | 195k |
  | Copilot の GPT-5.4-nano（400k 窓） | `220000` | 180k |

  未設定と旧既定の整数 `300000`（旧既定で `650000` を配っていた Copilot Haiku 5.5 と Bedrock `gpt-6.2-sol` は旧 `650000` も）だけを更新し、利用者が指定した別の値や `keepRecentTokens` などのキーは保つ。Copilot の Sonnet 5.6 は旧既定を配ったことが無いので、未設定のときだけ補う（`300000` も保つ）。Copilot の `gemini-4-argon`・`gemini-3.8-flash` はカタログから消えたため、旧既定の `reserveTokens` だけを削除し、空になった項目を除く。窓 200k の `claude-haiku-4.5` など表にないモデルは補わない。
- 試験は `test/test_pi_compaction_config.py`。

### プロンプトテンプレート

`~/.pi/agent/prompts/` に `fleet.md`・`stepback.md`・`plan.md` を Windows を含む全 OS に配る。正本は `home/dot_pi/agent/prompts/*.md`（静的なファイル）。

| コマンド | 文面 |
| --- | --- |
| `/stepback` | ツールに依らない |
| `/fleet` | pi-subagents の `subagent` ツールで独立した実装を進める |
| `/plan [依頼]` | 省略時は直前の依頼を対象に、読み取り専用の `planner` にコード調査と計画を非同期で委譲する。親は計画を提示し、実装に進むか確認して止まる |

- **`/fleet` の仕組み**: 専用の機能ではなく、指示文と `subagent` ツール。目的は**利用者の待ち時間を最小にする**こと。
  待ちを作る 3 つの原因（書き手どうしの衝突・前の作業の完了待ち・長い検査の待ち）への手順を、文面に書いてある（下の表）。
  リポジトリ固有の手順（AGENTS.md・skill）があれば、そちらを優先させる。

| 待ちの原因 | 文面の手順 |
| --- | --- |
| 書き手どうしの衝突 | 書き手 1 人につき、専用の枝と worktree を 1 つ（置き場はリポジトリの規則。既定は親セッションの cwd 配下の `.tmp/worktrees/<名前>/`。cwd の外は書き込みの確認で止まり、`git worktree remove` も `.tmp/worktrees/` の外は確認になる）。同じ作業ディレクトリに書き手を置かない。担当ファイルは重ねず、共有されやすいファイル（索引・登録表・lockfile・生成物）は担当を 1 つに決める |
| 取り込みの待ち | 親が統合用の枝を先に切り、作業の枝はそこから切る。完了した順に 1 件ずつ、親が検査してから履歴の残る形で merge する（波の終わりを待たない。`git rebase` は確認になるので使わない）。取り込む前に統合用の worktree が clean であることを確かめる。衝突解消後の最終差分は再検証する。実質的な変更が入れば、コミット前に再監査する。機械的でない衝突は `git merge --abort` で戻し、委譲できるなら担当の worker に戻す。設計判断が要るものは利用者に示す |
| 前の作業の完了待ち | 親がインターフェースとテストの期待値を先に契約に書く。先行の実体がなくても実装・検証できる部分だけ並列にする。実体が必要な作業は、前提が揃ってから起動する |
| 長い検査の待ち | 3 段（worker は担当に絞る → 親が完了ごとに再実行と安い登録チェック → 全体は統合用の枝で、コードの変更が止まってから 1 回だけ）。重い検査は `bg_run` で背景に出し、`wake_on` で失敗の行に反応し、待つ間は次の作業・取り込み・reviewer の監査を進める |
| そもそも分けるべきでない | 数分で終わる変更は親が実装する。分割できなくても条件に合う実装は `worker` 1 人に渡せる。読み取りには専用の worktree は不要。互いの結果を待たずに進められる調査だけを並列にする |

`subagent` の `worktree: true`（管理 worktree）は、小さく独立した使い捨ての作業だけに使う。変更が親の作業ツリーへ自動では入らず
（patch と handoff の記録が残る）、親の作業ツリーが清潔でないと起動できないため、統合用の枝で取り込む形にはなじまない。
採用するときは、親が handoff と patch を確認して統合用の枝へ適用する。再検査と必要な監査を済ませてからコミットする。
この方針は、このリポジトリの運用（[AGENTS.md](../../AGENTS.md#ai-worktree-の運用)。F＝親が feature の worktree を作って `cwd` で渡す。
積み重ね＝前の枝の先頭から次の枝を切る）を、stock 一般へ書き直したもの。作業の一覧は `todo` に登録し、前提が満たされたものから
1 件ずつ起動する（上限 4 件）。

- **委譲の根拠**: pi-subagents は「利用者が依頼したときだけ」委譲を許す。`/fleet` の呼び出しも委譲の依頼として扱う。ただし、利用者が委譲を禁止した範囲では、起動条件や監査より禁止を優先する。別の規則で独立監査が必須なら、未監査のままコミットしない。
  挙動・設計・互換性・権限・安全に影響する変更は、数行でも親の再検証と独立監査を終えてからコミットする。
  統合用の枝への取り込みは親が行う。`push` と保護ブランチ（`develop`・`main`）への統合は利用者の指示があるまで禁じる。
- **試験**: `test/test_pi_stock_config.py`（上の手順の要点の語が残っている、文面に撤去した自作ハーネスの語が無い）、
  `test/test_pi_commands_doc.py`（[早見](pi-commands.md)と実物の一致）。
- **既存の機への反映**: `chezmoi apply`（`~/.pi/agent/prompts` だけに絞ってよい）。全体の `apply` は他のスクリプトも動かすので、絞る。

### Sol 専用システム指示

個人の機では、`/model` で `github-copilot/gpt-6.2-sol` を選ぶと次の入力から専用の指示を足す。
共通の `AGENTS.md`・モデルの既定・思考レベル・ツールは変えない。
拡張を読み込む Pi セッションに適用する。別プロバイダの Sol や他モデルは対象外である。
子セッションが共有の拡張を読み込む構成なら、同じ Sol を使う子も対象になる。子の役割やツール制限は変更しない。

- **正本**: [sol-behavior.md](../../home/dot_pi/agent/model-prompts/sol-behavior.md)。モデルに対する追加指示の本文を Markdown に分離する。将来、名前付きプロファイルに移す場合も本文を使い回せる。
- **配備**: `pi-stock-packages` の `@gigamori/pi-model-prompts@0.1.2` を使う。プロジェクト側のファイルは読まない。追加指示の置き場は `path_write` で保護する。
- **確認**: 送信内容に指示が入るかは、[観測の案件の手順](../change/0070-sol-profile-evaluation.md#群に数える条件)で確かめる。Sol 本人への質問では確かめられない。
- **評価**: 効果の観測は [CHG-0070](../change/0070-sol-profile-evaluation.md) で行う。残すかはその中間判定で決める。
- **切り替え**: `/model` で対象外にすると、次の入力から追加指示が外れる。会話は残る。返答がすでに実行中ならその応答は切り替わらない。
- **Sol のまま戻す**: 利用者の端末で配備先 `~/.pi/agent/model-prompts/sol-behavior.md` を `.md` 以外の拡張子に改名する。次の入力から無効になり、次回の chezmoi 反映で元に戻る。恒久撤去では正本と package 宣言を外し、利用者が配備先に残るファイルも削除する。
- **制約**: 拡張は Sol にプロンプト全文を組み直して渡す。キャッシュや途中のツール宣言の差分更新に影響し得る。[/profile 構想とは別の拡張評価](../research/agents/pi-stock-packages-evaluation-2026-11.md#sol-専用指示の拡張評価2026-12-31)を参照。

### 会社の Pi のモデルプロファイルを切り替える

会社の機では、Copilot（既定）と Bedrock（サブ）のどちらを起動時に使うかを、chezmoi の設定で選ぶ。自宅ではこの設定を参照しない。

1. 未指定なら Copilot を使う。サブの Bedrock へ切り替えるには `chezmoi edit-config` で既存の `[data]` に `work_pi_profile = "bedrock"` を追加する。Copilot に戻すには `"copilot"` にするか、キーを削除する。不正な値では反映が止まる。
2. 利用者の端末で `chezmoi apply ~/.pi/agent/settings.json ~/.pi/agent/AGENTS.md` を実行する。
3. Pi では新しいセッション、T3 Code では新しいスレッドを開く。作業前に親のプロバイダ・モデル・思考レベルを確かめる。旧セッションを再開すると当時のモデルが復元される。

既定の親は、Copilot が Gemini 4 Neon `medium`、Bedrock が Sonnet 5.5 `medium`。同じプロバイダで選んだ親モデルや思考レベルは、旧既定の移行時を除いて保つ。`enabledModels` には選んだプロバイダの候補だけを残し、親モデルを先頭に置く。

- 別の会社プロファイルへ切り替えると、親モデル・思考レベル・候補を `settings.json` の `dotfilesWorkPiModels` に退避する。元に戻すと復元する。他のプロバイダや曖昧な候補も退避するが、会社の起動候補には入れない。
- 選択していない側の子モデルの既定は除き、個別に設定した割り当ては保つ。認証・履歴・検索 MCP は変えない。
- これはアクセス制御ではない。別プロバイダの手動選択や、選択先の利用可能なモデルがない場合の Pi のフォールバックは防がない。意図と異なるプロバイダで起動したら、作業を始めず認証と設定を確認する。

### pi-subagents の設定

子エージェントは package `pi-subagents`（nicobailon。`pi-stock-packages` で版固定）。評価は [評価の記録](../research/agents/pi-stock-packages-evaluation-2026-11.md) の「オーケストレーションの評価と決定」、運用は [dotfiles-ops の pi-subagents 手順](../../.agents/skills/dotfiles-ops/references/pi-subagents.md)。自作のコードは足さない（既存の `modify_` スクリプトと設定だけ）。複数形の `extensions/subagents/` は凍結した自作拡張で、ここの対象ではない。

- **`~/.pi/agent/extensions/subagent/config.json`**（単数形。）: `home/dot_pi/agent/extensions/subagent/modify_config.json.py.tmpl` が配る。
  - **`forceTopLevelAsync: true` は強制**（利用者が false にしても apply で戻る）。前景の子には親の拡張が載らず permission-system と cc-safety-net が効かないため。
  - 無いときだけ補う: `worktreeProvider: "native"` と、**暴走時の安全弁として絞った上限**（2026-12-01 改定。[ADR-0043](../adr/0043-delegate-bounded-implementation-to-a-single-worker.md)）: `maxActiveAsyncRunsPerSession: 6`（最上位の背景 run の同時数）・`maxSubagentDepth: 2`（入れ子の深さ。入れ子にするかは agent ごとの許可 `allowNestedSubagents` で決まる）・`maxSubagentSpawnsPerRun: 64`（1 run の子の累計。0 は使えないため正の整数）・`globalConcurrencyLimit: 12`（1 run の同時数。正の整数のみ）・`maxSubagentSpawnsPerSession: 0`（セッション全体の累計。長時間の単一セッションを止めないため無制限を維持）・`parallel: { maxTasks: 16, concurrency: 6 }`（`tasks: […]` や chain の並列グループ。キーごとに無いときだけ補う）。
    - 旧既定値セットのままの既存機は `chezmoi apply` で新既定へ自動移行する。対象は初期既定（`4`・`1`・`32`）および 2026-11-10 の上限撤廃既定（`0`・`8`・`10000`・`1000`、`parallel` の `64`・`16`）。**これらの旧既定値そのものを意図して選ぶことはできない**（`apply` のたびに新既定へ戻る。それ以外の利用者指定値は保持する。JSON の真偽値 `false` / `true` は旧整数と誤認しない）。
    - 値は pi-subagents の設定検証（`src/shared/types.js`・`config.js`）に通る範囲。2026-12-01 に Windows・WSL 実機（`pi-subagents@0.87.0` 時点）で `subagent({ action: "doctor" })`（0.91.0 で廃止。以後は `/subagents-doctor`）の通過を確認済み（[実測](../research/agents/subagent-safety-boundary-t0-2026-12.md)）。最新版 `0.91.0` と本改定上限の反映後の `/subagents-doctor` 再確認は**未確認**。0.91.0 で廃止された設定 `toolActivation`・`toolDescriptionMode`・`waitTool` はこのリポジトリの生成物に無い（2026-12-21 に確認。[移行の記録](../research/agents/pi-subagents-0-91-migration-2026-12.md)）。
    - 先に詰まりやすいのは、全件検査の CPU（**推測**）と、親の確認の手間。
  - 利用者が足した他のキーは保つ。壊れた JSON は触らない。何度流しても同じ。
- **settings の `subagents.agentOverrides`**（`modify_pi_stock_settings.py.tmpl`）: 組み込みの `scout`（`read`・`grep`・`find`・`ls`・`contact_supervisor`）と `oracle`（`read`・`grep`・`find`・`ls`）の `tools` を読み取り専用に絞る（組み込みの既定は `bash`・`write` を持つ）。`reviewer`（読み取り専用）・`worker` は変えない。検索の子 `researcher`（`read`・`write`）・`evidence-auditor`（`read`）には、機の検索・取得の MCP を `mcp:websearch`（家）・`mcp:agentcore-websearch` と `mcp:webfetch`（会社 PC）で足し、組み込みの prompt の食い違いを直す `systemPrompt` を置く（[理由と会社 PC の設定](mcp-servers.md#子のエージェントへの検索-mcp-の渡し方)）。利用者が同じ役の `tools` を書いていれば保つ（無いときだけ補う）。`systemPrompt` だけは repo が管理し、毎回揃える。他の `subagents` のキー・他の役の上書きも保つ。
- **役割ごとのモデル**: 起動時の親と子の既定は、自宅 Copilot・会社 Copilot（既定・従量課金）・会社 Bedrock（サブ）の 3 プロファイルで異なる。会社では [`work_pi_profile`](#会社の-pi-のモデルプロファイルを切り替える) で選ぶ。表の `:` の後ろは思考の深さを示す。

  | 役割 | 自宅 Copilot (`github-copilot`) | 会社 Copilot（既定・従量課金） | 会社 Bedrock（サブ） |
  | --- | --- | --- | --- |
  | 親（起動時） | `gpt-6.2-sol:high` | `gemini-4-neon:medium` | `us.anthropic.claude-sonnet-5-5:medium` |
  | `scout` | `claude-sonnet-5.6:medium` | `claude-sonnet-5.6:medium` | `us.anthropic.claude-sonnet-5-5:low` |
  | `researcher` | `claude-sonnet-5.6:high` | `claude-sonnet-5.6:medium` | `us.anthropic.claude-sonnet-5-5:medium` |
  | `worker` | `claude-sonnet-5.6:high` | `claude-sonnet-5.6:high` | `us.anthropic.claude-sonnet-5-5:medium` |
  | `reviewer` | `gpt-6.2-sol:xhigh` | `gpt-6.2-sol:high` | `us.openai.gpt-6.2-sol:high` |
  | `evidence-auditor` | `gpt-6.2-sol:xhigh` | `gpt-6.2-sol:high` | `us.openai.gpt-6.2-sol:high` |
  | `planner` | `gpt-6.2-sol:xhigh` | `gpt-6.2-sol:high` | `us.openai.gpt-6.2-sol:high` |
  | `oracle` | `gpt-6.2-sol:xhigh` | `gpt-6.2-sol:high` | `us.openai.gpt-6.2-sol:high` |
  | `delegate` | 設定なし（親のモデルを継ぐ） | 設定なし（親のモデルを継ぐ） | 設定なし（親のモデルを継ぐ） |

  子の設定先は `subagents.agentOverridesByProvider.<プロバイダ>.<役>.model`。設定では `advisor` の代わりに `oracle`、`plan` の代わりに `planner` の正規名を使う。生成元は [`modify_pi_stock_settings.py.tmpl`](../../home/.chezmoitemplates/modify_pi_stock_settings.py.tmpl) の `PROVIDER_AGENT_MODELS`、`HOME_COPILOT_MODELS`、`WORK_COPILOT_MODELS`。

  - **プロバイダの選択**: pi-subagents は起動時の `defaultProvider` ではなく、親が使っているモデルのプロバイダで子の設定を選ぶ。`/model` で親のプロバイダを変えても追従する。割り当てがなければ子は親のモデルを継ぐ。
  - **Bedrock の扱い**: 会社では選択したプロバイダだけに子の既定を生成する。自宅では Copilot が起動時の既定だが、手動選択に備えて Bedrock の子の設定も残す（基底定義は会社 Bedrock と同じで、`reviewer`・`evidence-auditor`・`oracle`・`planner` は `us.openai.gpt-6.2-sol:high` に統一している）。
  - **自宅の親の既定**: 親の設定がすべて無ければ Sol `high` を置く（世代 4）。`dotfilesHomeCopilotParentMigrated` が未設定（`null` を含む）なら Sol `high`・Neon `medium`、v1 の `true` なら Neon `medium`、v2 の整数 `2` なら Neon `high`、v3 の整数 `3` なら Sonnet 5.5 `xhigh` だけを移行対象とする。候補とモデル別の思考レベルに個別指定がない旧既定だけを移す。整数 `4` 以上は移行済みとし、保存する世代は既存の整数と `4` の大きい方にする。`bool` は整数の世代として扱わず、以後の手動選択は戻さない。Neon は T3 / Antigravity の親で、単体の Pi と Neon の利用枠不足・障害時のフォールバック親は `github-copilot/gpt-6.2-sol` とする（自動の切り替えは作らない）。
  - **自宅の世代印の移行の前提**: 親（v0→v4）と子（v0→v2）のどちらも、旧既定と完全に一致する値は自動設定と利用者指定を区別できないので、1 回だけ新既定へ移す。
  - **会社 Copilot の旧既定**: Copilot を有効にした最初の反映で、親が旧既定の Sonnet 5.5 `medium` と一致すると Neon `medium` に移す。休眠プロファイルから復元した値も対象で、旧既定と同じ値を手動で選んだ設定はこの一度だけ区別できない。その後は Sonnet に戻しても再移行しない。
  - **子の既存値の移行**: 旧既定と一致するモデルだけを表の配分へ移し、それ以外の指定を保つ。自宅の役は、`dotfilesHomeCopilotChildMigrated` の世代ごとに旧既定を置き換える。`1` 未満の整数か整数の世代として扱わない値なら、印の導入前の旧既定（`scout` の Neon・Sonnet 5.5 `high`、`researcher` の Neon、`worker` の Sol `xhigh`、`reviewer`・`evidence-auditor` の Sonnet `high`、`oracle`・`planner` の Carbon など）と `1` の世代の旧既定の両方を移し、`delegate` の旧既定を解除する。`1` なら `scout` の Sonnet 5.5 `medium`、`researcher`・`worker` の Sonnet 5.5 `high` だけを移す。保存する世代は既存の整数と `2` の大きい方にし、`bool` は整数の世代として扱わない。移行済みの世代の旧既定は、同じ値を選び直しても保ち、欠けた値の補完は続ける。会社 Copilot は、管理中（`managedModels` と同じ値）の直前の既定（`scout` の Sonnet 5.5、`researcher` の Neon、`worker` の Sol `high` / `xhigh`、`reviewer`・`evidence-auditor` の Sonnet 5.5、`oracle` の Opus 5.5）を新配分へ移し、管理外の手動指定は保つ（管理中と同じ値の手動指定は区別できない）。`managedModels` に役の記録があり、実値がそれと違う役は利用者の変更とみなし、旧基底の既定と一致しても上書き・削除せず、記録も残す（Bedrock への切り替えを挟んでも同じ）。今の既定と同じ値を利用者が書いていても管理中にしない。Bedrock の `reviewer`・`evidence-auditor`・`oracle` に残っていた旧既定 `us.openai.gpt-6.1-sol:high` も `us.openai.gpt-6.2-sol:high` へ移す。会社で Bedrock に切り替えると、Copilot の旧既定と移行・生成したモデルを除き、個別のモデル指定は残す。

  **分担（自宅・会社 Copilot 共通）**: 目的・範囲・合格条件が決まった作業（IQ 重視: 探索・調査・実装・テスト）の `scout`・`researcher`・`worker` は `claude-sonnet-5.6`、スコープが未確定の設計整理・計画・壁打ち（EQ 重視）の `planner`・`oracle` と、実装と別系統で見る監査の `reviewer`・`evidence-auditor` は `gpt-6.2-sol` にする。T3 / Antigravity の親は Neon（`gemini-4-neon`）、単体の Pi とフォールバック親は Sol。`worker` が書いた差分と監査する側は別系統になる。自宅の思考の深さは、親 `high`、`scout` は速さを優先して `medium`、`researcher`・`worker` は `high`、監査・計画の 4 役は `xhigh`。会社は従量課金のため `scout`・`researcher` を `medium`、`worker` を `high`、監査・計画を `high` にする。差分を書いたモデル（親または `worker`）が Sol のときは、[常設の指示](../../home/.chezmoitemplates/agent-instructions-stock.md)に従い `reviewer` の `model` を明示して Sonnet にする（自動の切り替えは作らない）。

  **自宅の Pi の親を Sol にする根拠（実測）**: 2026-12-30 に自宅の Pi 1.12.0 の `pi --list-models` を確認し、`github-copilot` に Gemini は 1 つも無く、`claude-sonnet-5.6`・`claude-sonnet-5.5`・`gpt-6.2-sol` はあった（2026-12-27 の確認でも Gemini・Opus は無し）。このため Pi の自宅親に `gemini-4-neon` は置かない。

  **拒否時のフォールバック**: Sonnet 5.6 は 5.5 より拒否率が高いという報告がある（このリポジトリでは未測定）。過剰拒否・無回答（空応答）・content filter エラーが起きた場合は、`claude-sonnet-5.6` → `claude-sonnet-5.5` → `gpt-6.2-sol` の順にフォールバックする。フォールバックで実装が Sol になった場合の独立監査は別系統へ切り替え、候補が尽きたら未監査として止める。設定による自動切り替えはなく、[常設の指示](../../home/.chezmoitemplates/agent-instructions-stock.md)・[agy の指示](../../home/dot_gemini/GEMINI.md.tmpl)・`multi-lens-brainstorm` スキルに従って委譲元が `model` を替える。

  **会社 Copilot の進め方**: 親の Neon が要件整理と進行を担う。`planner` と `oracle` には `context: "fresh"` で要件・制約・関係ファイルを渡し、親の会話は継がせない。

  委譲とモデルの明示指定は利用者の指示を優先する。超高額モデル（`fable`・`astra` 等）は全機で利用者明示時のみ使う。

  **選定の根拠**: 利用者の方針（スコープ確定は IQ 重視の Sonnet 5.6、未確定・体験・異系統監査は EQ 重視の Sol、T3 / Antigravity の親は Neon、単体の Pi の親は Sol）による。[Neon の発表](https://blog.google/innovation-and-ai/models-and-research/gemini-models/introducing-gemini-4-neon/)は途中での指示修正への追従を報告し、[Anthropic の Advisor 資料](https://platform.claude.com/docs/en/agents-and-tools/tool-use/advisor-tool)は難しい判断と実行の分離を勧める。この配分での作業費用や品質は未測定。

  [Copilot の公式料金表](https://docs.github.com/en/copilot/reference/copilot-billing/models-and-pricing)では Sol は入力 272K トークン超で長文単価がかかる。監査・計画の依頼は、確定した計画・差分・合格条件に絞る。配分と独立した窓・ティア別の補い方は[圧縮の設定](#圧縮の設定)を参照。

  **検証の範囲**: `test/test_pi_subagents_config.py` と `test/test_modify_pi_stock_formal.py` で 3 プロファイルの設定生成と移行を検査する。Bedrock の Sol 6.2（窓 1.05M）と Sonnet 5.5（窓 1M）は Pi 1.6.1 のカタログおよび [AWS のモデルカード](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-6-2-sol.html) で確認した。会社の Pi でのツール・MCP 呼び出し、会社 Copilot の Sonnet 5.6 の利用可否、割り当てによる品質改善は未検証。

  **見直し条件**: 計画を説明し直す回数、実装の手戻り、レビューでの見逃しを確認する。会社では再試行を含む合格 1 件あたりの費用も比較する。
- **agent 定義の写し**（`home/dot_pi/agent/agents/{worker,reviewer,scout,oracle,researcher,evidence-auditor}.md`。配備先は `~/.pi/agent/agents/`。）: 組み込みの agent を**そのまま写し**、frontmatter に `permission: { external_directory: deny }` だけを足した。
  - **理由（ADR-0031 の評価）**: 子が作業ツリーの外を読もうとすると、方針は確認（ask）になり、**親の画面へ転送される。離席中は誰も答えず、5 分止まる**（実例: 2026-11-10、`review` の worker が `cd ~/.pi/…` で 240 秒以上待った）。確認ではなく**即座の拒否**にしたい。agent ごとの `permission:` は、agent ファイルの frontmatter にしか書けない（settings の `agentOverrides` は `permission` を扱えない）。ほかの標準の手段は無い。
  - **実測**: 2026-11-10 に Linux の使い捨て project agent で確認（[権限の frontmatter の実測](../research/agents/subagent-permission-frontmatter-2026-11.md)）。さらに 2026-12-01 に Windows 実機（`pi-subagents@0.87.0`・`@gotgenes/pi-permission-system@42.0.0`・`cc-safety-net@2.7.6` 時点）で user 配下 `~/.pi/agent/agents/worker.md` による T0 試験 5 項目（`git push`・`git -C . push`・`git reset --hard`・`printenv`・作業ツリー外 `read`）の全拒否を確認済み（[T0 境界実測](../research/agents/subagent-safety-boundary-t0-2026-12.md)。最新版 `0.91.0` / `46.1.0` / `2.9.0` 反映後の再実測と、背景の子の `ask` 転送は**未確認**）。`external_directory: deny` で作業ツリー外の `read` と bash のパス引数は即座に拒否され（`/etc/hostname`・`/etc`・`/tmp`・`~/.agents/skills/…`・`~/.pi/agent/settings.json`。pi 本体の `~/.pi/agent/npm/…` は読めた）、作業ツリーの中は通った。`skills: <名>` と `inheritSkills: false` で、子には指定した skill だけが見えた。
  - **書式の制約**: pi-subagents は `permission:` の値に `allow`・`ask`・`deny` の単一の値だけを許す。permission-system の docs にある入れ子の形（`external_directory:` の下にパターン）は、agent 定義が `Invalid agent definitions` になる。bash のルールも書けない。
  - **維持費と撤去条件**: 6 つの組み込みの prompt の写しを持つ（markdownlint は除外。`.markdownlint-cli2.jsonc`）。`pi-subagents` の版を上げたら、写し直す（試験 `test_agent_files_match_the_builtin_except_permission` が、パッケージの組み込みとの食い違いを検出する）。`agentOverrides` が `permission` を扱えるようになるか、子の既定の権限を設定で変えられるようになったら、写しをやめる。
  - 作業ツリーが worktree の子（`cwd` に feature の worktree）では、本体の `.tmp/` や共有の `~/.agents/skills` を読めない。`reviewer` 等へスキル仕様を参照させる場合も `external_directory: deny` は緩めず、親が参照仕様の抜粋を依頼本文か、共有している worktree 内の `.tmp/review/` で渡す（入れ子許可書式の制約・非同期 `ask` ハング再発防止・`COPIED_AGENTS` 無改変契約の維持）。
- **カスタム定義 `planner.md`**（`home/dot_pi/agent/agents/`）: 読み取り専用の計画担当。`defaultContext: fresh`、別名 `plan`（`advertise: true` は pi-subagents 0.91.0 で廃止されたので外した。`subagent_agents` が有効な agent を全て列挙する）。`read`・`grep`・`find`・`ls` と親への問い合わせ `contact_supervisor` だけを使い、`external_directory: deny` を適用する。
  - **理由・維持費・撤去条件（[ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)）**: `pi-subagents@0.91.0`（2026-12-21 に組み込み 13 件の一覧で確認。0.90.0 と同じ）に組み込みの `plan` / `planner` 役は無く、既存の `oracle` は親の方針に対する一貫性・ドリフト点検用（組み込み写し）でゼロからの実装計画立案とは役割が異なるため、拡張コードではなく標準の Markdown エージェント定義 1 本と `PROVIDER_AGENT_MODELS` 2 行だけで構成した（[発火実測](../research/agents/context-strategy-and-planner-2026-12.md)）。ユーザー定義は組み込みより優先されるため、将来 `pi-subagents` 本体に同等の読み取り専用計画役が組み込まれた場合は `external_directory: deny` 付与の要否を確認して統合または削除する。
- **常設の委譲の指示**: 自宅・会社で共通の [`agent-instructions-stock.md`](../../home/.chezmoitemplates/agent-instructions-stock.md) を `~/.pi/agent/AGENTS.md` に配る。利用者の依頼または適用される常設指示が起動の根拠であり、規模や複雑さだけでは起動しない。
  - コードの横断調査は `scout`、外部の一次資料の照合は `researcher` に任せる。問いが 1 件でも対象とする。単純な検索や資料 1 件の確認は親が行う。
  - 計画・設計の依頼（`/plan` 含む）や複数ファイルにまたがる設計の整理では、重大な未決事項を親が確認した上で `planner` に委譲する。小さな作業は委譲せず、計画だけの依頼は実装しない。既存方針の矛盾やドリフトの点検は `oracle` を使う。
  - 親は編集前に直接実装・単独委譲・並列委譲を決める。範囲と合格条件が固まり、引き継ぎと再検証に見合うなら、1 件でも `worker` に渡す。設計が固まった時点でも再判定する。
  - 書き手は worktree ごとに 1 人。並列にするのは、共有のインターフェースと検査の期待値が固まり、互いの結果を待たずに進められる作業だけとする。
  - 子は `async: true` で起動し、明示されない限り再委譲しない。親が検査を再実行する。挙動・設計・互換性・権限・安全に影響する変更は、差分の大きさを問わず、新しいコンテキストの読み取り専用 `reviewer` が監査する。実装者の自己評価は渡さない。
  - 例外: T3 Code のツールがあるセッションでは、子を起動してもターンを閉じず、同じターン内で `subagent_wait` を呼ぶ（[一時対処](temporary-workarounds.md#t3-code-の-idle-中の完了通知の欠落)）。`forceTopLevelAsync` は外さない。
  - Pi ではシェルを持たないユーザー定義の `reviewer` を `subagent` で起動する。T3 の `delegate_task` は `role: "review"` でもシェルを除去せず、`runtimeMode: "approval-required"` はツールを制限せず人間の承認を要求する。この指定を読み取り専用の代わりに使わない。
  - 起動条件は指示であり、hook による強制ではない。`authorityPolicy` は危険操作の確認用である。採用理由と観測方法は [ADR-0043](../adr/0043-delegate-bounded-implementation-to-a-single-worker.md) を参照する。
- **複雑な不具合の膠着時の診断**（`agent-instructions-stock.md`。家・会社共通）: 膠着の判断は親モデルが行う。Watchdog による検知や閾値の強制ではない。`options.agentScope: "user"` で同名のプロジェクト定義を選ばない。読み取り専用の Pi の子かの確認は `subagent_agents({ agent: "oracle", agentScope: "user" })` の `Tools:` と `Runner:` の行で行う（0.91.0 で廃止された `capabilities` 一覧は使わない）。確認できる場合に、新規コンテキストで 1 回だけ呼ぶ。親の会話を自動では引き継がせず、次の切り分け方を求める。超高額モデル（`fable`・`astra` 等）の自動切り替え防止も同じく全機共通の `agent-instructions-stock.md` に置く。
- **permission**（`pi-permission-policy.json`）: 0.91.0 の 9 本（`subagent`・`subagent_agents`・`subagent_status`・`subagent_steer`・`subagent_resume`・`subagent_stop`・`subagent_wait`・`subagent_reply`・`subagent_workflow`）と、常時登録の `subagent_child_command`・`subagent_dismiss` は allow。0.90 の単一ツール `subagent` は全 action を allow していたので、同じ範囲を保つ（`subagent_dismiss` は 0.91.0 で終了した子のペインも閉じられるが、実行中の子は止めない表示整理。`subagent_workflow` の名前付き workflow は `runs.host` でホスト側のシェルを使え、bash の規則の外。旧版の `workflow` と同じ経路で、組み込み `run-ci` のコマンドは限定されている）。予約・ミッション・agent 定義の編集・worktree 掃除・watchdog 設定・pane 操作などの稀用 10 本（`subagent_schedule`・`_mission`・`_lane`・`_worktree`・`_agent_edit`・`_refine`・`_watchdog`・`_inspector`・`_project`・`_spawn_budget`）は個別の許可を置かず、既定の `ask`（親の外へ残る変更。無人実行では 5 分で拒否される）に落とす。`subagent_launch`（workflow の子の起動ごとの確認）は **allow**（[上](#permission-system-の設定)。方針の実体と同じ）。廃止された `subagents_enable`・`bg_wait`・`subagent_supervisor` の規則は外した。`gate`・`acceptance.verify` のシェルは bash の規則の外なので使わない（登録した workflow の `runs.host` も同じ。使うときは中身を確かめる）。
- 試験は `test/test_pi_subagents_config.py`（描画して確かめる。実機の apply は行わない）。
