# 高速 PR 運用（`gitea_flow.py`。Gitea・GitHub）

「CI が通った変更だけ取り込む」運用を、人手・ブラウザ操作ゼロで回す。AI が repo のディレクトリで実行する。
判断の理由は配布元リポジトリの `docs/adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md`（Accepted）にある。
ファイル名は Gitea 専用だった頃の名残で、GitHub も同じ入口で扱う（ADR-0047 の Q7: 改名は将来の予定で、当面はこの名前）。
`tachy`（Bot・`CODEOWNERS`・`pre-receive`）は使わない。専用 Bot 運用の既存 repo は [`gitea-setup.md`](gitea-setup.md) を読む。

## 流れ（従来との比較）

手段の凡例は、コマンド（シェルで実行）・T3 MCP（T3 Code のツール）・サーバ（Gitea・GitHub が自動で行う）。`ask` は人間の 1 タップ。
権限の判定は、現行ポリシーを実エンジンに通した結果（2026-12-20）。`（計画）` は未実装で、ADR-0047 の提案段階。

### 初回（repo ごと）

| ステップ | 従来 A: `tachy` | 新案 |
| --- | --- | --- |
| トークン | 人間が Bot の PAT を作る | Gitea は dockers の `gitea-token`（コマンド・1 回）。GitHub は `gh` の認証をそのまま使う |
| repo 作成・初回 push | 人間が TTY で `tachy bootstrap` | Gitea は `create`（コマンド・AI）。GitHub は `gh repo create` |
| CI・保護 | 人間が TTY で `init --apply`、Bot・`CODEOWNERS`・フック | CI が無ければ `pr --fix` が言語を検出した最小 CI を足す。Gitea で保護を張れるなら、2 回目以降の `pr` が保護を自動適用する |

### 変更ごと

| ステップ | 従来 A: `tachy`（Gitea・`dotfiles`） | 従来 B: ADR-0046（GitHub） | 新案 |
| --- | --- | --- | --- |
| 作業枝 | `tachy start`（コマンド） | `git` か T3 の worktree | `git` か T3 の worktree |
| 実装・テスト・コミット | コマンド | コマンド | コマンド |
| 公開前の検査 | 秘密走査＋驚きゲート（LLM） | `merge_gate.py` 3 本＋独立 `reviewer` | なし |
| push・PR・マージ | `tachy finish`（コマンド）。保護パスは人間が Approve | `pull_request_create`・`pull_request_merge`（T3 MCP・各 `ask`） | `pr`（コマンド 1 本。着地方式は下の「着地方式」。同じ PR は再実行で続きから） |
| CI の実行 | サーバ | サーバ | サーバ |
| 待機 | `watch_pull_request`（T3 MCP） | `watch_pull_request`・`ci_logs`（T3 MCP） | `pr --wait`（client は待機そのものが着地）。T3 の `watch_pull_request` は Gitea での動作が未確認 |
| T3 への紐付け | `link_pull_request`（T3 MCP） | 作成時に自動 | `link_pull_request`（T3 MCP） |
| 後片付け | `tachy cleanup --verify`（コマンド） | 手動か T3 | `cleanup`（コマンド）。T3 管理の worktree は `storageCleanup` が自動で消す（`cleanup` も触らない） |

- 人間が触る回数は、従来 B が 1 PR あたり `ask` 2 回、従来 A が通常 0 回（初回の TTY と保護パスの Approve を除く）、新案が 0 回。
- 保護を張れない repo（GitHub Free の private など）でも動く。コマンドが対象 HEAD の run がすべて成功するのを待ち、その HEAD を指定してマージする（client）。
- Issue ラベルを起点にした自動化は、定期タスク 1 本が T3 のプロジェクトごとの経路へ振り分けて巡回する案。コマンド側の部品（`issues`）は実装済み。タスクの登録（`schedule_task` は現行で `ask`）は未実施。

## 使い方

接続先と repo は `origin` の URL から導出する。ホストが `github.com` なら GitHub、それ以外は Gitea（`--forge` で上書き。`GITEA_URL` / `--url` を渡すと Gitea）。ssh の remote（`ssh://[user@]host[:port]/owner/repo` と `[user@]host:owner/repo`）では owner/repo は導出でき、Gitea の URL だけ `GITEA_URL`（または `--url`）が要る。ローカルパスの remote は ssh とみなさない。
Linux / macOS / WSL は `python3`、Windows は `py -3` を使う（PowerShell では下の `$G` を `$G = "$HOME\.agents\skills\ai-pr-pipeline\scripts\gitea_flow.py"` にし、`py -3 $G pr --wait 900` のように呼ぶ）。

```bash
G=~/.agents/skills/ai-pr-pipeline/scripts/gitea_flow.py
python3 $G doctor          # 接続・認証・権限の診断（準拠の判定は計画）
python3 $G create          # （Gitea）repo を作成し、カレントの git repo を初回 push（冪等・既定 private）
python3 $G protect         # （Gitea）保護ブランチ＋必須チェックを冪等に適用
python3 $G pr --wait 900   # push → PR → CI が緑になったら squash マージ → 結果待ち
python3 $G pr --fix        # CI が無ければ、言語を検出した最小 CI を足してから同じ PR で着地
python3 $G status          # 現在ブランチの PR と CI の状態
python3 $G cleanup         # マージ済みの作業ブランチを消す（--worktrees で worktree も。--dry-run で確認）
python3 $G issues          # ラベル ai:ready の open な Issue を、着手済みかどうかつきで列挙（--json、--init-labels）
```

### 着地方式（`pr --mode`）

| 方式 | 仕組み | 使う場面 |
| --- | --- | --- |
| server | 保護（必須チェック・直 push 禁止）を確認・適用し、「チェック成功で自動 squash マージ」をサーバに予約する。コマンドが終わっても予約は残る | Gitea で保護を張れる repo |
| client | 対象 HEAD の run（イベントを問わず全部）がすべて成功するのを待ち、成功なら確認した HEAD を指定して squash マージし、枝を消す | 保護を張れない repo（管理者でない＝保護を読めない・チェック名を導出できない・予約できない）と GitHub |
| auto（既定） | server を試み、使えなければ client に切り替える（理由を表示）。GitHub は常に client | 通常はこれ |

- client が「run 単位」で待つ理由: `needs` を持つ後続 job のチェックは先行 job の完了後に現れるので、チェック単位の「いま見えているものが全部緑」は早すぎる。run は最後の job まで完了にならない（実測: 配布元リポジトリの `docs/research/agents/ci-wait-target-measurement-2026-12.md`）。
- client の判定: 失敗（`cancelled`・`action_required`・結論なしを含む成功系以外）は即座に確定する。緑は「全 run が完了し、3 秒間 run が増えない」で確定する。`--grace`（既定 30 秒）以内に run が 1 件も現れなければ CI なしで、マージせず終了コード 5。
- client は、待機中に PR の HEAD が変わったら旧 HEAD の結果を捨てて待ち直し、確認した HEAD 以外はマージしない。push 直後は PR の HEAD が追いつくまで待ち、古い HEAD の失敗を今回の結果と取り違えない。マージが 409 を返しても PR の HEAD が変わっていなければ（競合など）待ち直さず、本文つきで終了コード 1 にする。待機は `--wait`（未指定なら 1800 秒）。タイムアウトしても PR は残り、もう一度 `pr` を実行すると同じ PR の続きから待つ。
- client で CI が作業ツリーに無い（`push` か `pull_request` で動く workflow が無い）ときは、push も PR 作成もせず終了コード 5 で止まる。`--fix` を付けると、検出した言語の最小 CI を `.gitea/workflows/ci.yml`（GitHub は `.github/workflows/ci.yml`）へ 1 コミットで足し、同じ PR で着地する。言語を検出できないとき、また node で lint・build・test の script が 1 つも無いとき（install だけの「緑の形をした無検査」になる）は、何も足さずに止まる。
- `--fix` の対応は python-uv / python-pip / node / go / rust。言語を検出できない repo には何も足さず止まる（空の検査は「緑の形をした無検査」になるため）。`--runs-on` で Runner のラベルを合わせる（既定 `ubuntu-latest`）。生成した CI はそのリポジトリの検査だけを走らせ、検査を減らして緑にしないこと。
- GitHub に保護・自動マージは使わない（Free の private では使えない）。マージ後の枝は API で消す。`gh pr merge --auto` は必須チェックの無い repo で即マージするので使わない。

### server の詳細

- 新規サービスの立ち上げは「`create` → CI を含めて `main` へ初回 push → `protect`」。`create` は origin が無ければ追加して `main` を push する（`--owner` に別名を渡すと Org 配下に作る。`--no-push` で作成のみ）。
- `protect` は、`.gitea/workflows/`（無ければ `.github/workflows/`）の、`on:` に `pull_request` を含む全 job から、必須チェック名 `<workflow名> / <job名> (pull_request)` を導出する。`on:` はコメントやネストを除いて構造として読む。`name:` が無い workflow は workflow 部分を `*`（glob）にする。matrix 付き job は導出できないため `--check` で明示する（`pr` の auto は、導出できないとき client に切り替える）。
- 必須チェックが 1 つも無いと CI なしで自動マージされるので、workflow が無い repo では `protect` が拒否する。先に CI を `main` へ push してから実行する（保護後は直 push できない）。
- 適用する保護は 4 点: `main` への直 push 禁止、必須ステータスチェック、承認 0 件、管理者の上書き禁止（`block_admin_merge_override`）。加えて squash のみ・マージ後ブランチ削除。
- `pr` は、base に有効な必須チェックの保護が無ければ、マージの前に `protect` を自動適用する。workflow が無い・管理者でない・チェック名を導出できないときは、auto なら client に切り替える（`--mode server` なら止まる）。
- 保護がある repo では、必須チェック名が現行の workflow の導出名と合わないとき、この CLI が自動設定した名前だけを差分で張り直す。記録は `~/.config/gitea-flow/state/`（repo・枝ごとに 1 ファイル。名前だけで秘密は入れない。`GITEA_FLOW_STATE` で場所を変えられる。囲いの中などで書けなければ記録せず、張り直しは行わない）で、`protect` が導出名を実際に書いたときだけ追記し、`--check` で明示した名前は外す。記録にない名前（明示した `--check`・他の CI・由来が分からないもの）は、導出名と違っても書き換えず警告だけにする。名前を導出できない matrix や、workflow の一覧を取得できないときは既存の設定を信頼する。自動設定した名前を発行する workflow が無くなった（削除を含む）ときは、待ち続けずに止まる。
- 予約に失敗したら、auto は client に切り替える（`--mode server` は終了コード 1。`--no-automerge` では予約もしない）。
- PR 自体が CI の名前（workflow 名・job 名）を変えると、server では base の導出名の必須チェックが満たされず着地できない。CI の改名は、改名だけの PR にして `protect` を更新するか、`--mode client` で着地する。

### `cleanup` と `issues`

- `cleanup`: 手元のブランチのうち、「その head の PR が merged で、PR の head と手元の先頭が同じ」ものだけを消す（squash マージは `git branch --merged` で検出できないため forge の PR が正本）。未 push のコミットがある枝・PR が無い枝・未マージの枝は残す。現在のブランチがマージ済みなら、未コミットの変更が無いときに base へ切り替え、`git pull --ff-only` で更新してから消す（`--no-switch` で切り替えない）。`--worktrees` は、マージ済みブランチの worktree を、未コミットの変更が無く、`.tmp/keep/`（gitignore される計画・レビュー資料の置き場）に実ファイルが無く、主 worktree でも T3 管理（パスに `/.t3/` を含む）でもないものに限って消す。`--dry-run` は何も変えない。
- `issues`: ラベル（既定 `ai:ready`）の付いた open な Issue（PR は除く）を列挙し、`ai/<N>-…` か `ai/issue-<N>-…` の枝、または枝名・題名・本文が `#N` を指す open な PR があれば着手済みとして示す（二重着手の回避）。未着手には枝名の候補 `ai/<N>-<slug>` を付ける。`--init-labels` でラベルを作る（巡回する repo にだけ使う）。
- 定期タスクの巡回は、登録した repo ごとに `issues --json` を実行し、未着手の Issue だけを 1 件ずつ、T3 のそのプロジェクトのスレッドで実装させ、`pr --wait` で着地させる、という手順を想定する。タスクの登録は別承認（権限ポリシーの変更と同じ段）で、未実施。

- 終了コード: 0=マージ / 1=エラー（予約失敗を含む）/ 3=待機タイムアウト / 4=CI 失敗・PR クローズ / 5=CI なし。長い待機は `bg_run` で実行する。
- push は git を通るため、全 repo 共通の `pre-push` ガードの対象になる。push 先が許可リスト（`git config pushguard.allow`）に無いと `[pushguard] 拒否` で止まる。個人の機の既定は自分の GitHub だけなので、NAS の Gitea へ着地するには、利用者がその機の `~/.config/git/config.local` に `[pushguard]` の `allow = http://<ホスト>:<ポート>/` を足す（会社の機は、`chezmoi init` の質問で会社の org を答えるか、同様に足す）。許可リストは AI からは書けない（配布元リポジトリの `docs/spec/security.md` の「全リポジトリ共通の Git hook」）。
- トークンは標準出力・標準エラー・引数・ログに出さない（Gitea の push は環境変数経由のヘッダで渡す。GitHub は `gh` と git の認証に任せ、トークンを扱わない）。

## 準拠の契約

契約は 2 段。段 0（全 repo）は、CI が実在すること・CI が緑になってからマージして枝を消すこと・AI が手順を知って止まらないこと。
段 1（張れる forge）は、直 push 拒否・必須チェック・承認 0 件で管理者の上書き禁止・サーバ側の自動マージ予約。
詳細は ADR-0047 §1。現行の `doctor` は接続・権限の診断だけで、準拠の判定は計画。

## 2 つのリポジトリをつなぐ契約

Gitea の起動・Runner・トークン発行は dockers リポジトリ（NAS・コンテナの中身）、Gitea・GitHub の API を叩く作業はこのスキルが持つ。

| 項目 | 内容 | 正本 |
| --- | --- | --- |
| 接続先 | `origin` の http(s) URL から導出。ssh は owner/repo だけ導出し、URL は `GITEA_URL` | dockers の Gitea 設定 |
| トークン | `GITEA_TOKEN`、無ければ `--token-file` / `GITEA_TOKEN_FILE` / `~/.config/gitea-flow/token`（0600） | dockers の `nas-ops gitea-token` が発行・保存 |
| Runner のラベル | NAS: `ubuntu-latest`・`ubuntu-22.04`・`python-3.12`・`node-22`。WSL: `wsl-latest`・`wsl-python-3.12`・`wsl-node-22` | dockers の `stacks/gitea-runner/config.yaml`・`config.wsl.yaml` |

- 囲い（`pib`）の中でも認証できるよう、`~/.config/gitea-flow` はサンドボックスの `hide` に加えない（隠すと CLI が読めない）。囲いの中で渡す方法の確認は未検証。
- トークンのスコープは `write:repository,write:issue,write:user` のみ（admin 系は発行不可。`write:user` は repo 作成に必須）。
- workflow の `runs-on` は、実際に動く Runner のラベルに合わせる。合わないジョブは永久に待機し、必須チェックが満たされず PR がマージされない。
- 標準 CI 雛形 `assets/ci.python-uv.gitea.yml` の `runs-on` は `wsl-latest`（WSL の Runner 向け）。NAS の Runner で動かすときは NAS のラベルへ書き換える。

## 検証

```bash
# 単体（偽サーバ・一時 git repo。標準ライブラリのみ。PyYAML があれば生成 CI の YAML 検査と、`on:` の照合も走る）
python3 -m unittest discover -s test -p 'test_gitea_flow*.py' -q

# E2E 1: 使い捨てローカル Gitea（Runner なし。CI 結果は Commit Status API で模擬）。server の経路。本番には触れない
S=.tmp/gitea-flow-e2e/sandbox
python3 ~/.agents/skills/ai-pr-pipeline/scripts/gitea_sandbox.py up --state-dir $S --container gitea-flow-e2e --disable-actions
python3 test/gitea_flow_e2e.py --state-dir $S              # 31 項目。予約は初回の pr で成立させ、以降はマージ API を再発行しない
python3 test/gitea_flow_e2e.py --state-dir $S --control    # 対照: 保護なしだと素通りすることを示す（検証が空虚でない証拠）
python3 ~/.agents/skills/ai-pr-pipeline/scripts/gitea_sandbox.py down --state-dir $S

# E2E 2: 使い捨て Gitea 28.5.0 と実 Runner（host モード）。client・--fix・auto の切り替え・cleanup・issues（要 docker・ネットワーク）
S=.tmp/gitea-flow-e2e-r/sandbox
python3 ~/.agents/skills/ai-pr-pipeline/scripts/gitea_sandbox.py up --state-dir $S --container gitea-flow-e2e-r --image docker.gitea.com/gitea:28.5.0
python3 test/gitea_flow_e2e_runner.py --state-dir $S       # 24 項目。Runner の起動（node・npm 入りの派生イメージをその場で作る）と後始末まで
python3 ~/.agents/skills/ai-pr-pipeline/scripts/gitea_sandbox.py down --state-dir $S
```

## 未検証

- GitHub での `pr`・`cleanup`・`issues` の実機（読み取りの GET は実在の repo で確認済み。書き込み系は偽の応答での単体試験のみ）。
- client の判定が崩れうる形: reusable workflow（`uses:`）・`workflow_run`・再実行・同一 HEAD の `cancel-in-progress`。
- NAS 本番 Runner（実 Runner での確認は使い捨て Gitea の host モードのみ）。matrix 付きの job が発行するチェック名。
- 別 repo のスレッドで、権限確認なしに `doctor` が通ること。
- T3 Code の Forgejo ドライバでの Issue 読取と `watch_pull_request`。
- 囲い（`pib`）の中での認証、Windows 実機での動作（POSIX の権限警告は Windows では出さない設計）。
- 定期タスクによる Issue 巡回（`issues` の部品のみ。登録は未実施）。
