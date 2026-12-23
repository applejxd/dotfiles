# 開発ガイド

このリポジトリを変更するときの環境準備・検証・ブランチ運用・一時領域の手順。
常時の 3 コマンドは [AGENTS.md](../../AGENTS.md#検証)、テスト入口は [test/README.md](../../test/README.md)、Docker / Actions の契約は [テストと検証の仕組み](testing.md)、dotfiles の編集は [README の「設定ファイルの編集」](../../README.md#設定ファイルの編集) を参照。

## 目次

| 目的 | 節 |
| --- | --- |
| クローン直後の準備 | [環境の準備](#環境の準備) |
| 変更に応じた検証・テンプレート検査 | [変更の種類ごとの検証](#変更の種類ごとの検証) / [検証の方針と選択実行](#検証の方針と選択実行) / [テンプレートの検査](#テンプレートの検査) |
| Windows / Docker の実機検証 | [Windows 実機での検証](#windows-実機での検証) / [Docker での初回導入検証](#新しい機械での初回導入を-docker-で検証する) |
| chezmoi スクリプト・sudo 制御 | [スクリプトを追加するとき](#スクリプトを追加するとき) / [sudo 無しモード](#sudo-無しモード) / [スクリプトの無効化](#スクリプトの無効化) |
| PR・Auto-Merge・main 昇格 | [ブランチモデル](#ブランチモデルai-pr--develop-auto-merge) / [作業ツリーの一時領域（`.tmp/`）](#作業ツリーの一時領域tmp) |

## 環境の準備

クローンした直後に一度だけ行う。

```bash
# mise がインストール済みの場合
mise trust
mise install

# mise が未インストールの場合（chezmoi apply が導入する）
chezmoi apply

# mise が uv を提供し、uv が pyproject.toml に従って Python 3.13 以上を選ぶ
uv sync                    # 依存関係のインストール
# chezmoi apply 後は共通 core.hooksPath ディスパッチャが自動で .pre-commit-config.yaml を実行する。
# リポジトリ固有の .git/hooks にも明示設置したい場合は global config を一時無効化して実行する:
GIT_CONFIG_GLOBAL=/dev/null uv run pre-commit install  # Unix (commit / push 両方入る)
# PowerShell: $env:GIT_CONFIG_GLOBAL='NUL'; uv run pre-commit install; Remove-Item Env:GIT_CONFIG_GLOBAL
```

版は `mise.toml` と `uv.lock` で固定している。以後は `git commit` のたびに速い hook が、
`git push` のたびに重い hook と検証の印の警告が走る
([hook の stage の分け方](#hook-の-stage-の分け方))。
すでに install 済みの環境では上記と同じく `GIT_CONFIG_GLOBAL` を一時無効化して `uv run pre-commit install` を実行すれば pre-push も更新できる。

Windows native と WSL で同じ worktree を共有する場合、mise が
`UV_PROJECT_ENVIRONMENT` を切り替え、Windows は `.venv-windows`、
Unix は `.venv` を使う。OS の異なる Python 仮想環境を上書きしない。

### gitleaks はプレビルドを使う

pre-commit の gitleaks フックは、公式リポジトリ（`language: golang`）ではなく
`mise exec -- gitleaks` を呼ぶローカルフックにしている。版は `mise.toml`（および
全リポジトリ向けに揃えている `home/dot_config/mise/config.toml.tmpl`）の `gitleaks` で固定する。

公式フックは、初回にフック環境を作るとき gitleaks を**ソースからビルド**するので、RAM の小さい
Raspberry Pi 4 ではメモリが尽きて SSH も応答しなくなる
（[記録](../research/testing/raspi-oom-ssh-freeze.md)）。mise なら GitHub Releases のバイナリを落とすだけで済む。
フックの id は `gitleaks` のままなので、`SKIP=gitleaks` はそのまま使える。

## 変更の種類ごとの検証

コマンドは [dotfiles-ops の検証表](../../.agents/skills/dotfiles-ops/SKILL.md#検証) と [AGENTS.md の検証](../../AGENTS.md#検証) にある。

| 変更したもの | 検証表の行 | 補足 |
| --- | --- | --- |
| すべて | 全体（lint / secret scan） | コミット時にも自動で走る |
| `*.tmpl` | テンプレート | [テンプレートの検査](#テンプレートの検査) |
| `.chezmoiignore.tmpl` / `.chezmoi.toml.tmpl` / `.chezmoiexternal.toml.tmpl` | chezmoi の展開範囲 | apply の最初に読まれ、壊れると apply 全体が止まる |
| `scripts/agents/`、pi の設定（`home/dot_pi/`・`pi-*` の共有テンプレート）、スキル | pi の設定・agent 関連 | |
| `*.sh` | シェル | `*.sh.tmpl` はテンプレートの検査が拾う |
| `*.ps1` / `*.ps1.tmpl`、`home/dot_config/powershell/`、`300_windows/`、`home/dot_local/bin/*.cmd` | Windows 資産 | 加えて [Windows 実機での検証](#windows-実機での検証) |
| `docs/` | docs の索引整合 | |
| `home/` 全般 | 展開結果 | エージェントの sandbox の外で実行する |
| `.chezmoiscripts/`、`.chezmoi.toml.tmpl`、`.chezmoitemplates/` | — | [Docker での初回導入の検証](#新しい機械での初回導入を-docker-で検証する) |

### 検証の方針と選択実行

方針: 日常は変更に応じた選択実行、全件はコミット前に 1 回。全件は段に分けて回す（[CHG-0051](../change/closed/0051-verification-tiers.md)）。

- **T0**（数秒〜数十秒の安い検査）: pre-commit の全件（commit 段と pre-push 段）、shellcheck、試験の登録ずれの検査（`test/test_verify.py`）
- **T1**: 変更に当たる試験（規則・試験が読むファイル・試験ファイル自身。`verify:all` でも先に回す）
- **T2**: 残りの全件。T0 と T1 の試験（pre-push の hook が走らせる `test_raspi_detection` を含む）を `--ignore` した補集合。補集合が空なら省く

全件は約 1,600 件で、6 並列で約 40 秒（2026-11-12 実測）。撤去（[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）の前は約 1.4 万件・12 分だった。

前の段で失敗したら次の段を始めない（`--keep-going` で続行）。並列度の既定はコア数の半分で、`VERIFY_JOBS` や `--jobs` で変えられる。
`nice` で低優先度にする。全件の印は、開始時の作業ツリーを記録し、終わりに同じ状態のときだけ書く（開始と終了の 2 点の比較で、実行中に編集して元に戻す変更は見つけられないので、検証中は編集しない）。実測は
[開発ガイドの実測メモ](../research/testing/development-timing-notes.md)。
CI の範囲は [テストと検証の仕組み](testing.md#いつ回すか)。
**試験は実行者の環境（環境変数・入っているツール・ネットワーク）に依存させない。** `pib` の囲いの内側でも外でも通す。
実行者の変数（`WEBSEARCH_*`、`GH_CONFIG_DIR` など）は試験側で遮断し、必要な値は各試験で設定する。`skip` は必要なツールが無い・起動できないと明確に判定できる場合だけ、理由つきで使う（sandbox かどうかで判定しない）。
**「いつ・何を回すか」の選択規則の正本はこの節**で、Docker ハーネスの契約は testing.md が正本。

```text
python3 scripts/verify.py [--changed | --all] [--dry-run] [--list]
```

- `--changed`（既定。`mise run verify`）: 変更したパスを、**統合先（git-flow の startpoint → develop → main → master の順に存在するもの）との merge-base** から数える（commit 済みの差分 ∪ 作業ツリーの差分 ∪ 未追跡）。
  commit 後でも、対象が選ばれる。上の表に当たる試験・検査だけを実行する。この表を自動化したもの
  - 先頭に `基準: <統合先> との merge-base <OID>、対象 N 件` を常に 1 行表示する
  - 基準を決められないときは、HEAD 基準に落とさず「基準を決められません」と表示して**終了コード 2**
  - 対象 0 件は、HEAD が基準と同一なら「変更なし (基準と同一)」（exit 0）。commit があるのに 0 件なら警告つき
- `--all`（`mise run verify:all`）: 全件（コミット前に 1 回。変更に当たる試験を先に回す）
- `--dry-run`: 実行せずコマンドを列挙する
- `--list`: 変更パスごとの対応を表示する

次の変更は**全件にフォールバック**する。影響範囲を規則で絞れず、絞ると見逃すため。

- どの規則にも当たらない変更
- 横断的に効く設定（`pyproject.toml`、`.pre-commit-config.yaml`、`mise.toml` など）

`pre-push` hook に**全件検証は入れない**。待ち時間が `--no-verify` を誘い、`AGENTS.md` の
「長時間実行スクリプトは追加しない」とも合わない。入れるのは下記の速い hook と印の警告だけ。

#### hook の stage の分け方

速いものは commit、重いものと検証の印の警告は push に置く。`.pre-commit-config.yaml` は
`default_stages: [pre-commit]` を既定にし、push に回す hook だけ `stages: [pre-push]` を付ける
(`stages` を省くと全 stage で走り、push でも二重に走るため)。
`default_install_hook_types` で 1 回の `pre-commit install`（`core.hooksPath` 適用済み環境では `GIT_CONFIG_GLOBAL` 一時無効化付き、または共通ディスパッチャの `hook-impl` 自動フォールバック）で両方の hook が効く。

| stage | hook |
| --- | --- |
| commit | gitleaks・YAML・ruff・frontmatter・`pi-mcp-servers-local`・docs の索引・`staged-emptied-files`・`powershell-utf8-bom`（`scripts/check_ps1_bom.py`）・`block-protected-branch-commit`（`scripts/check_protected_branch.py`、実 `git commit` 時のみ `main`/`develop` 直コミット拒否）・`verify-stamp`・空白・Markdown lint など（速いもの） |
| push | `lint-templates-local` (テンプレートの描画 lint)、`raspi-regression-local` (Raspberry Pi の回帰テスト)、`verify-stamp-push` (印の警告)、`gitleaks-prepush` (push する範囲の全履歴の秘密検出。`scripts/gitleaks_prepush.py`) |

hook ごとの所要時間は [開発ガイドの実測メモ](../research/testing/development-timing-notes.md)。

- 理由: commit のたびに 10 秒以上待たせると `--no-verify` を誘う。push は回数が少なく、
  まとめて検査する場所に向く（利用者の判断）
- 選択実行 (`verify.py --changed`) は `pre-commit run --files` を使うため commit の stage だけを走らせる。
  push 側の `lint-templates-local` は `LINT_TEMPLATES` として別に走り、回帰テストは
  `test_raspi_detection` の選択で走る。全件 (`--all`) は `--hook-stage pre-push` の呼び出しで push の hook も走らせる
- 構造は `test/test_verify.py` の `test_pre_commit_config_splits_stages` が守る

#### 部分コミットで pre-commit が落ちるとき

コミットを複数に分けるとき、pre-commit は未ステージの変更を一時的に退避するが、
**未追跡ファイルは退避されない**。たとえば索引を変更したが、索引に載る新規の docs を
このコミットに含めないときは、「索引に載っていない」と `lint-docs-local` が落とす。
その docs を `.tmp/` へ一時的に退避してからコミットし、後で戻す（`--no-verify` は使わない）。
同じ理由で、`pre-commit run --all-files` は未追跡の新規ファイルを検査しない。
新規ファイルは `--files <パス>` でも回す。

#### ステージの空ファイル検査

`staged-emptied-files` hook（`scripts/check_staged_drop.py`）は、HEAD で 20 行以上あった既存ファイルが、
ステージ後に空（0 バイト・空白と改行だけ）になっていると**コミットを止める**。
出力の「ファイルが空になっています: パス（HEAD では N 行）」を読み、内容を戻して（`git show HEAD:パス` で確認）再コミットする。
消したいなら削除の形にする。限界: 20 行未満のファイルと、空ではない大幅な減少は止めない（80% 以上減ると警告だけ出す）。

#### コミット前の検証の印

`verify.py --all`（`--changed` が全件に落ちた場合を含む）が成功すると、そのときの作業ツリーの内容
（HEAD + 変更 + 未追跡。`.gitignore` は効く）を印として残す。コミット時に `verify-stamp` hook
（`scripts/verify_stamp.py check`）がステージ済みの内容と照合し、一致しなければ**警告を出すだけで
コミットは通す**（終了コードは常に 0）。push 時には `verify-stamp-push` hook
（`check-push`）が、pre-commit が渡す `PRE_COMMIT_FROM_REF` と `PRE_COMMIT_TO_REF`（push する範囲）の
変更 (`git diff --raw` の追加・変更。削除は除く) を同じ仕組みで照合し、「push するコミット」として警告する
（常に 0）。FROM が無い・全ゼロ（新しいブランチ）のときは、`origin/develop`（あれば。gitflow の feature の親）、無ければ `origin/main` との merge-base から見る。
それも無ければ何も言わない。

- 残すもの: `{version, head, created, entries: {パス: [mode, blob]}}` の JSON。実 index・refs・作業ツリーは
  変えず、一時 index に `add -A` して作る
- 置き場: `git rev-parse --git-path` が指す `.git/` 配下（worktree ごと）。`verify-stamp.json`（印）、
  `verify-stamp.log`（警告の記録）
- 照合: ステージ済みの追加・変更の各パスで (mode, blob) を印と比べる。削除は見ない。部分コミットでは、
  ステージしたパスだけが一致すればよい。印が無いときも警告する
- 警告しない場合: 不一致のパスを `verify.py` の `plan()` に通し、全件にならない（選択実行で足りる。
  docs だけの変更など）とき。`plan()` を読み込めなかったときは全件扱いで警告する
- 強制しない理由: 全件の待ち時間が `--no-verify` を誘う（`pre-push` に全件を入れない判断と同じ。
  [0028](../change/closed/0028-verification-speed-and-delegation.md)）
- 記録の見方: `verify-stamp.log` は 1 行 1 件の JSONL（`{"at", "result": "no-stamp" | "mismatch",
  "count"}`）。`wc -l` で警告の回数、`result` で印が無かったのか内容が違ったのかが分かる
- 強制に進める条件: 記録で「全件検証を回し忘れたコミット」が頻発したとき。そのときは hook を
  失敗させる（終了コード 1）形に変える案件で決める（push 側の警告は実装済み）

#### 全件検査の排他

`python3 scripts/verify.py --all`（`mise run verify:all`）は、`git rev-parse --git-common-dir` 直下の `verify-all.lock` に `flock` を取り、
**同じリポジトリの全 worktree・全会話で 1 本だけ**動く。取れなければ待つ（30 秒ごとに保持者を表示）。

- 待ちの上限: `VERIFY_LOCK_TIMEOUT`（既定 1800 秒。0 は待たない）。超えたら終了コード 3
- 解放: OS が行う（`kill -9` でも残らない）
- 取らない: `--dry-run`・`--list`・`--changed`。git でない・ロックを開けないときは、警告して続行する
- Windows は `msvcrt` を使い、ロック保持者情報は別ファイルに記録する（Windows 実機 `verify:all` 通過確認済み）
- 理由: 複数の会話から同時に回すと負荷が上がり、時間に依存する試験が落ちた（実測）
- 実装: `scripts/verify.py` の `acquire_all_lock`

### テンプレートの検査

`identify` は `*.tmpl` に一切タグを付けないため、`check-toml` / ruff /
shellcheck はテンプレートを素通りする（導入時点で sh 14 / py 8 / toml 4 の
ファイルが素通りしていた）。`scripts/lint_templates.py` は
`chezmoi execute-template` で描画し、**描画後の拡張子**で既存の linter へ
振り分ける。

分岐の両側を通すため、ファイルごとに描画コンテキストを変える。

| 軸 | 決め方 |
| --- | --- |
| OS | `home/.chezmoiscripts/` のディレクトリ規約（`100_linux/` なら linux だけ） |
| username | `.chezmoi.username` を参照するファイルだけ `applejxd` と別ユーザの 2 通り |
| Raspberry Pi | `is-raspi` / `is_raspi` を参照するファイルだけ、判定なしと Pi 扱いの 2 通り |
| ヘッドレス Linux | `is-headless` を参照するファイルだけ、`headless=False` / `True` の 2 通り |

`--skip-secrets` を付けるので Bitwarden は呼ばれない。秘密を使うテンプレートは
chezmoi が `skip template` を返し、検査対象から外れる。

対象外:

- `.ps1.tmpl` — PSScriptAnalyzer（pwsh 本体）が要る
- `.zsh.tmpl` — shellcheck が zsh をサポートしない
- `home/.chezmoitemplates/**` — 単体では描画できない（modify script の共通ラッパーは
  `test/agents/test_modifier_wrappers.py` が呼び出し側ごと検査する）。ただし、後述の modify script の文字コードの検査は、ここにも及ぶ
- `.chezmoi.toml.tmpl` — `execute-template --init` が要る（`test_chezmoi_templates.py` が検査する）
- `.chezmoiignore.tmpl` — 描画結果に対応する linter が無い（同上）

描画とは別に、`lint_templates.py` は `modify_*.py.tmpl`（共有テンプレートを含む）のソースを見て、`sys.stdin` / `sys.stdout` を text で使うのに
UTF-8 への固定（`sys.stdin.reconfigure(encoding="utf-8")` など）が無いものを落とす。日本語 Windows（cp932）で `UnicodeEncodeError` になる不具合の再発を止める。
規則と理由は [modify スクリプトの文字コード](agent-config-generation.md#modify-スクリプトの文字コード)。
旧版が cp932 で書いたファイルを読めるかは、ソースの形では分からないので、実行の試験 `test_modify_legacy_cp932.py` が見る。
実行する経路は上の検査と同じ（`mise run verify` の `templates`、pre-push の `lint-templates-local`、`test_lint_templates.py` が CI の `pytest test/` で回す）。

### 新しい機械での初回導入を Docker で検証する

素の Ubuntu コンテナで `chezmoi init` / `apply` が人手なしで通るかを
`mise run e2e` で試す。毎回は回さず、上の表の最終行のようなきっかけで回す。
サービス・モード・回すきっかけ・判定の読み方は
[テストと検証の仕組み](testing.md#docker-での-cold-start-検証) が正本。

## Windows 実機での検証

次を変更したら **Windows の PowerShell で**検証する。WSL / Linux では実行できない。

- `home/**/*.ps1` / `*.ps1.tmpl`、`home/dot_config/powershell/`
- `home/.chezmoiscripts/300_windows/`
- `home/dot_local/bin/*.cmd`

```powershell
chezmoi apply
mise run verify
```

`verify.py` は Windows で `test_powershell_interactive.py` が選ばれたときだけ
`uv run` に `--with pywinpty` を足す。Windows 11 実機で対話テスト全 15 件の通過を確認済み。
Windows 資産が検査対象のとき、`注意: Windows 実機では未検証` は非 Windows での実行時だけ表示する。

`test_powershell_interactive.py` は**適用済みの実プロファイル**を PowerShell 7 と
Windows PowerShell 5.1 の ConPTY セッションで読み込み、プロンプト到達後の状態を
検査する。だから先に `chezmoi apply` が要る。`pywinpty` はその ConPTY を Python から
扱うための依存で、Rust ビルドの Windows 専用パッケージ。WSL / Linux では
**依存解決の時点でビルドに失敗する**。

| 環境 | 実行できる範囲 |
| --- | --- |
| Windows (pwsh) | 静的 + 対話 |
| GitHub Actions（`windows.yml`） | 静的と agent 設定のテスト。対話は回さない（[範囲](testing.md#windows-の-github-actions)） |
| WSL / Linux | 静的のみ（`uv run --with pytest --no-project pytest test/test_windows_assets.py -q`） |

対話テストは `os.name != "nt"` で全件 skip するため、WSL で失敗が 0 件でも
Windows 側は未検証である。静的テストが拾えるのは
UTF-8 BOM、winget の記法、プロファイルの字面までで、次は拾えない。

- 起動エラーと OnIdle ジョブのエラー（どちらもコンソールに出ない）
- 対話時だけ実行するブロック（PSReadLine / oh-my-posh（streaming・Enter のハンドラ）/ PSFzf の仮のキーバインド / ZLocation、
  `pbcopy` などの補助関数）
- oh-my-posh の init をキャッシュすると pure テーマが既定の powerline へ戻る問題、
  `mise activate` の PATH 重複、`Ctrl+d` の既定バインドが端末を閉じる問題

実機で回せない場合は「Windows 未検証」と明記する。

### Windows Sandbox でのクリーン導入の検証

まっさらな Windows に README の第 1 フェーズ相当（`winget install` → `chezmoi init applejxd --apply`
の 1 回）だけで導入でき、`pi` などが新しいシェルで起動するかを、使い捨ての Windows Sandbox で確かめる
（`scripts/windows/sandbox/guest.ps1` は `init --apply` を 1 回だけ実行する）。
README の第 2 フェーズ（`bw login` → `BW_SESSION` → 再度の `init` / `apply`）で入る
Bitwarden 由来のファイルは検証の対象外。
実機の環境（古い winget 版 node、PATH の残り）に影響されない。
Windows 実機での選択検査とは別で、クリーンな Sandbox での初回 MSI の UAC は未確認。

**実行ポリシーの抜けを検出できない**（既知の限界）。`launch.ps1` が `-ExecutionPolicy Bypass` で
`guest.ps1` を起動すると、子の `chezmoi` にも `PSExecutionPolicyPreference=Bypass` が引き継がれる
。README の `Set-ExecutionPolicy` の行は、`Restricted` のままだと `chezmoi` が `.ps1` の
run スクリプトを実行できないために必要だが、この検証はその行が無くても通る。

```powershell
# ホストの PowerShell で（Sandbox の有効化と再起動が済んでいること）
pwsh scripts/windows/sandbox/launch.ps1
```

- 有効化: 管理者の PowerShell で `Enable-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -All` を実行して再起動する（Windows 11 Pro / Enterprise）
- 結果: `.tmp/sandbox-result/summary.txt`（コマンドの有無・版・`pi --version`・PASS/FAIL）と `transcript.log`（全出力）
- 取得元は GitHub の `applejxd/dotfiles`（push 済みの内容）。ローカルの未 push の変更は検証されない
- Sandbox のユーザーは `WDAGUtilityAccount` で `applejxd` ではないため、個人用の分岐（Bitwarden など）は通らない。管理者の作業（309）は UAC なしで走る
- 所要時間は約 1 時間。Python 3.12 のインストーラーだけで約 20 分かかる（固まっているわけではない。Python 3.13 の追加後は未測定で、さらに伸びる）。途中経過は `chezmoi-apply.log`（UTF-16）と `winget-*.log` に随時出る。検証が終わると Sandbox は自動で終了する（起動中は `launch.ps1` が止める）
- Sandbox では `msstore` ソースが Rest API エラーになるため、`guest.ps1` が外している
- 制約のある環境の機のプロキシや制限は再現しない。WSL の機能有効化は再起動が要るので、警告で終わる想定
- **この機（2026-11-23）では、Windows Sandbox 自体が起動しなかった**。Start メニューからの設定なしの起動も `0x8007271D`（`WSAEACCES`）で失敗し、`.wsb` は番号なしの `System.Exception` で失敗した。VM が作られる前の失敗で、RDP で接続中でも、切断中でも同じ。`wsb list` / `wsb start` も WSL からの呼び出しで約 30 秒で `Cancelled` になる。再起動・アプリのデータの初期化・機能の再インストールでも直らず、上流の既知の報告（26H2・26300.x。`microsoft/Windows-Sandbox` の #141 など）と症状が近い。Sandbox が使えるかは、先に Start メニューから設定なしで起動して確かめる（[実測と出典](../research/chezmoi/structure-windows-notes.md#windows-sandbox-の-wsbexe-を-wsl-から動かした実測)）

## スクリプトを追加するとき

1. `home/.chezmoiscripts/` の OS 別ディレクトリにスクリプトを追加する
2. 既存の番号体系に合わせて、実行順を表す 3 桁の番号をファイル名に付ける
   （規約は [自動実行スクリプト](structure.md#自動実行スクリプト)）
3. OS 分岐・chezmoi データ・秘密情報が要るときだけ `.tmpl` を付ける

### テンプレート変数

よく使う chezmoi の組み込み変数:

- `{{ .chezmoi.os }}` - OS名 (`windows` / `linux` / `darwin`)
- `{{ .chezmoi.homeDir }}` - ホームディレクトリパス
- `{{ .chezmoi.sourceDir }}` - ソースディレクトリパス

### sudo パスワード

sudo のパスワードはどこにも保存せず、スクリプトが実行時に端末で尋ねる。
`.chezmoi.toml.tmpl` には入力を求める処理が無いので、`chezmoi init` では尋ねられない。

| OS | 取り方 |
| --- | --- |
| macOS（`200_mac/` の 202 / 205 / 210 / 250） | 共有テンプレート `sudo-keepalive.sh.tmpl` の `start_sudo_keepalive` で `sudo -v` を延長する。202 で Touch ID（`pam_tid.so`）も有効化する（詳細は表の下） |
| Linux（`111` / `120` / `121` / `123` / `125`） | 同じ `start_sudo_keepalive` で `apt-get install` 中の期限切れを防ぐ（`121` は OS 全体・ドライバの一括更新を避けるため `apt-get upgrade` を実行しない）。`125` は sudo 無しモード時スキップ、`130` は先頭 `sudo -v` のみ |

- **macOS の Homebrew と Touch ID**: `brew` は起動のたびに `sudo --reset-timestamp` で認証キャッシュを消す仕様であり（[Homebrew/brew#17905](https://github.com/Homebrew/brew/issues/17905)、2024-07-30）、sudo が要る cask ごとに再認証が走り keepalive も止まる。そのため `202` が `/etc/pam.d/sudo_local` へ `pam_tid.so` を追加し Touch ID で通せるようにする（macOS 14 以降、`sudo_local.template` 不在時はスキップ、SSH/tmux 下はパスワードのまま）。

どちらも、パスワードは sudo 自身が尋ね、スクリプトの変数には持たない。Homebrew は
公式の無人導入（`NONINTERACTIVE=1`）で入れ、パスワードを送り込まない。

**環境変数からは読まない。** `export SUDO_PASSWORD=...` は効かないうえ、そのシェルから
起動した AI CLI などの子プロセスへパスワードが引き継がれるので使わない。

### sudo 無しモード

root 権限が無い機械・共有サーバ・`apt` や `/etc` の変更を避けたい機械でも `chezmoi apply` / `update` を通すためのモード。
Linux / WSL のみ。macOS と Windows は対象外。

```bash
# マシン固定で切り替え（会社 Linux 機では初回 init 時も対話で選択できる）
chezmoi init --prompt

# 1 回限り環境変数で上書きする（[data] no_sudo が未設定のとき。設定済みの機では [data] が優先されるため上の chezmoi init --prompt を使う）
CHEZMOI_NO_SUDO=1 chezmoi apply     # sudo 無しモードを強制 ON
CHEZMOI_NO_SUDO=0 chezmoi apply     # 会社機の既定 no-sudo を一時解除
```

判定は `home/.chezmoitemplates/no-sudo` が単一ソースで、`apply` のたびに次の優先順で評価する（`is-headless` と同一順序）。

1. `[data]` の `no_sudo`（`true` / `false`）が明示されていれば最優先（`chezmoi init --prompt` で対話設定可能）
2. 環境変数 `CHEZMOI_NO_SUDO`（`0` / `false` / `no` は無効、それ以外の非空は有効）
3. `sudo` が PATH に無ければ有効
4. 会社機（`is-work == "true"`）は未 `init` でも既定で有効（安全側デフォルト）

| 対象 | 有効時の挙動 |
| --- | --- |
| `100_linux/110_native/`、`120_wsl.sh`、`121_ubuntu.sh`、`123_tailscale.sh`、`130_shell.sh` | `.chezmoiignore.tmpl` で除外（全部 apt / `/etc` / `chsh` が要る） |
| `125_mise.sh` | `sudo -v` と Python ビルド用の apt を飛ばし、mise 本体とツールはユーザ領域へ入れる |

除外したスクリプトは `run_once_` の記録が残らないので、sudo が使える設定（`no_sudo = false`）へ切り替えた次の
`apply` で走る。apt 依存のツール（ビルド用パッケージ、bubblewrap など）は自動では入らない。
管理者に入れてもらうか、専用機で `chezmoi init --prompt` から `no_sudo = false` を選んで `apply` する。

#### 会社機の対話設定（`chezmoi init --prompt`）

`.chezmoi.toml.tmpl` は会社機（`is-work == "true"`）のみで `prompt*Once` を呼び出す（自宅機は 0 問のまま）。

- Linux かつ `sudo` あり（または既存 `no_sudo` あり）: `no_sudo`（`promptBoolOnce`、初回既定 `true`）
- 全 OS: `work_pi_profile`（`promptChoiceOnce`: `copilot` / `bedrock`、初回既定 `copilot`）
- 全 OS: `pushguard_allow`（`promptStringOnce`。push してよい GitHub の org を、空白かカンマ区切りで答える。`<org>` は `github.com/<org>/` に、`<host>/<owner>` はそのまま許可リストにする。[push 先のガード](security.md#全リポジトリ共通の-git-hook)の許可リストで、`config.tmpl` が git の `[pushguard] allow` へ展開する。org 名を公開リポジトリに書かないための置き場）。空欄は保存せず、次の端末からの `chezmoi init` でまた尋ねる。答えが無い間は、ネットワーク宛の push はすべて拒否される。`mise run safe-update` は質問しないため、既存の会社機は、端末で `chezmoi init` を 1 回実行して答える（`chezmoi apply` は別に要る）

一度設定した値は `[data]` に保存され、2 回目以降の `chezmoi init` や `mise run safe-update`（`--no-tty --promptDefaults`）では質問せずに維持される。非対話実行（`stdinIsATTY == false`）で未設定のまま呼ばれた場合もプロンプトを飛ばし安全側既定値で完了する。再設定したいときだけ `chezmoi init --prompt` を実行する（現在値がデフォルト表示されるため、変えない項目は Enter でそのまま維持できる）。

### スクリプトの無効化

一時的に全スクリプトを除外する場合：

```bash
chezmoi apply --exclude=scripts
```

恒久的に無効化する場合は、対象ファイルの `run_` 属性を外すか削除する。
`.tmpl` は実行属性ではないため、拡張子だけを外しても無効化されない。

## ブランチモデル（`ai/*` PR + `develop` Auto-Merge）

`main`（リリース・他マシンの更新先）・`develop`（日常統合）・`ai/<slug>`（専用 worktree）の 3 層で運用する（[ADR-0044](../adr/0044-github-app-auto-merge-and-3os-ci.md)）。
全体の流れとインタラクティブ仕様図は [全体パイプライン仕様](automation-pipeline.md)（[仕様図 HTML](automation-pipeline.html)）を参照。
なお会社プロファイル（`is-work` が `true`）の環境からは、勤務先情報の混入を防ぐため `applejxd/dotfiles` への Issue・PR 作成や push は行わない（個人環境からのみ提出する）。

### `develop` への統合（専用 GitHub App + 3 OS `ci-gate`）

| 段階 | 入口・仕組み | 備考 |
| --- | --- | --- |
| 1. 起票 | `git worktree add -b ai/<slug> .tmp/worktrees/<slug> origin/develop` | `.tmp/worktrees/<slug>` と `ai/<slug>` を作成。`develop`/`main` への直接コミット禁止 |
| 2. 提出 | `tachy pr --dry-run` → `tachy pr` | 専用 App（`applejxd-dotfiles-ai`、`contents: write` / `pull_requests: write` / `metadata: read` のみ・bypass 対象外）が `gitleaks`・非強制 push・PR 作成・Squash Auto-Merge を実行。生の `git push` / `gh pr merge` は使わない |
| 3. ゲート | `.github/workflows/ci.yml` + Ruleset `28273156` + `.github/CODEOWNERS` | `main`/`develop` push と全 PR で実行。通常変更は 3 OS CI＋`ci-gate` 通過後に 0 Approve で自動統合。保護パス（正本は `.github/CODEOWNERS`）は通常の PR Approve 待ち（Approve 直後に自動統合）。`.github/workflows/**` は App に権限が無いためサーバ側で物理拒否（人手 push） |
| 4. CI 修正 | `ci_logs` で原因特定 → 同一枝で再 `tachy pr` | 自動修正は最大 2 ラウンド。原因が絞れない・保護/workflow 変更・仕様判断が必要なら停止して報告 |
| 5. 片付け | `tachy cleanup --worktrees` | リモートは GitHub 設定＋`cleanup-closed-ai-branch.yml` で削除。ローカルはマージ済みの先端 SHA を照合して対象枝と worktree を削除。ベース枝を `ff-only` で同期し、保護枝・未マージ・dirty な worktree は残す。先に `--dry-run` で確認 |
| 6. 端末反映 | 利用者が `mise run safe-update` または `chezmoi apply` | 統合と端末反映は分離。AI は利用者の明示指示なしに適用しない |

### `main` への昇格と旧 `git flow` について

- **`main` 昇格**: 人間端末の `mise run promote`（`scripts/promote_main.py`）から起動する `.github/workflows/promote-main.yml` で 3 OS 隔離スモーク（`scripts/isolated_smoke.py`）を通し、オーナー承認を経て更新する（[ADR-0045](../adr/0045-stage3-smoke-promotion-and-safe-update.md)）。各端末の反映は `mise run safe-update` を使う。
- **旧 `git flow` の扱い**: ローカルの `git flow feature finish` による `develop` 直統合は廃止（誤実行防止の `ask` ガードは維持）。旧 `feature/*` 枝から移行する場合は `git worktree add -b ai/<slug> .tmp/worktrees/<slug> origin/develop` で作った `ai/*` 枝へ `git cherry-pick` して PR 化する。共有 `.gitflow` と `home/dot_config/git/config.tmpl` の `[gitflow] worktreePath = .tmp/worktrees/{{ branch }}` は他リポジトリ互換・作業ツリー外出力防止のため維持する。
- **worktree 運用上の制約**: linked worktree 内から操作すると本体は作業ツリー外になるため、worktree 内で完結させ本体参照は `git show develop:<パス>` を使う。検証スタンプは worktree ごとに独立する。

## 作業ツリーの一時領域（`.tmp/`）

`.tmp/` は git の管理外の使い捨ての置き場で、**掃除が無いと溜まる**（実測で 1 か月に 31 GB）。自動の掃除（`tmp:clean`）は、撤去した自作ハーネスのセッション置き場のためのものだったので、撤去した。
次は手で消してよい: `pytest-of-*`・`tools-ext-*`・`uv-tools/`、使い終えた `worktrees/<名前>`（`git worktree remove .tmp/worktrees/<名前>`）、古い `research/`・`subagents/` の成果物。
`keep/`（取り込み待ちの成果）は、取り込むまで消さない。

`pyproject.toml` の `tmp_path_retention_count = 1`・`tmp_path_retention_policy = "failed"` で、pytest が落ちたテストの分だけ残す。

### 補助スクリプトの短い入口（`krun`）

利用者に実行してもらう使い捨ての補助スクリプト（実機確認・掃除など）は `.tmp/keep/<話題>/` に置く。
長い `sh <絶対パス>` を打たせないため、**`krun <話題> [引数]`** で実行する（`~/.local/bin/krun`。本体は `home/dot_local/bin/executable_krun`、Windows 入口は `home/dot_local/bin/krun.cmd`）。

- 入口は `<話題>/run.sh`。無ければ、その話題の唯一の `*.sh`。話題名は一意な部分一致でよい（曖昧なら実行せず候補を出す）
- **忘れても辛くないように**: `krun` だけで使い方と話題の一覧（入口の先頭のコメントの 1 行目を説明として出す。新しい順）。`krun --help` で詳細な日本語ヘルプを出す。zsh の Tab 補完（`~/.local/share/zsh/site-functions/_krun` が `krun --complete` を呼ぶ。実機の見え方は未確認）。AI が利用者へ実行をお願いするときは、必ずこの形で示す（[AGENTS.md](../../AGENTS.md)）
- `krun -n <話題>`（または `krun --dry-run <話題>`）は実行せず、入口のパスと先頭のコメントだけを見る。実行するときは、実際のパスを必ず先に表示する
- 置き場: `$KRUN_ROOT`（未設定時は互換の `$PK_ROOT`）→ カレントから上へ探した `.tmp/keep` → `~/.local/share/chezmoi/.tmp/keep`
- 守り: 置き場の外を指すシンボリックリンクの入口・`..` や `/` を含む話題名を拒否する。**スクリプトの中身を信頼してよいという保証ではない**（AI が書いたものを利用者が実行する、という信頼の前提は従来の `sh <パス>` と同じ。不安なときは `-n` で先頭のコメントを読む）
- 対象: Linux・macOS・WSL・Windows（`sh` と Python 3 が要る）。Windows では `krun.cmd`（`-X utf8` 付き。`py -3` が起動できなければ `WindowsApps` を除く `python.exe` にフォールバック）経由で `~/.local/bin/krun` を呼び、`executable_krun` 本体が PATH に `sh` が無ければ Git for Windows の `sh.exe` を補完して MSYS 互換パスで `subprocess.call` 実行する（PowerShell 対話/非対話・cmd・Git Bash のすべてで同じ入口）。Tab 補完は PowerShell には無い。試験は `test/test_krun.py`（CI 互換シムとして `test/test_pk.py` を維持）と `test/test_powershell_functions.py`
