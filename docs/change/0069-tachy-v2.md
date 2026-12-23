# CHG-0069: PR パイプラインを 3 ティア設定の tachy v2 へ統一し v1 を全廃する

- **状態**: In progress
- **更新日**: 2026-12-23
- **基準**: [ADR-0048](../adr/0048-tachy-v2-tiered-pipeline.md)（Accepted）、`develop` の `0c0ae27e`

## 要約

- 結論: Phase 3 は [PR #178](https://github.com/applejxd/dotfiles/pull/178)（`db78f430`）で完了。実機で `tachy_cli.py doctor` と `pr` が通り、App 名義で `develop` に着地した。
- いまの判断: Phase 4 の一括切替を実装した。`tachy` v2 の 3 ティアへ統一し、分散スクリプト・旧 Gitea Bot 設定を撤去。`CODEOWNERS` と CI ポリシーは同じ 37 パターンに縮小した。
- 次の一手: 独立監査と検証の後に切替 PR を提出する。旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` は workflow の人手更新まで維持する。展開後の実機確認は別途行う。

## 目的と非目的

- 目的: リポジトリの性質に応じてオンボーディング時にガード強度（`fast` / `checked` / `strict`）を設定できる単一 PR パイプラインを配備し、旧 `tachy`（v1）と分散スクリプトを全廃する。
- 非目的: v1 コマンド（`finish` / `start` / `bootstrap` / `surprise_gate` / `ship-tree` / `issues`）の後方互換維持。`dotfiles` の `develop` / `main` 2 段昇格や `safe-update` 自体の廃止。

## 実施計画

| 段 | 解決したいこと | 内容 | 状態 |
| --- | --- | --- | --- |
| 0 | 統合設計と廃止範囲を固定する | ADR-0048 と本案件を起票し、ADR-0044/0046/0047 へ改定案内を足す | 完了 |
| 1 | パイプライン外の責務を先に分離する | `scripts/promote_main.py`＋`mise run promote` 分離、`gitea_sandbox.py` の `test/helpers/` 移設。旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去は `ci.yml` 更新（人手 push）と同期するため本段では見送り | 完了 |
| 2 | v1 を壊さず v2 の `fast`＋`checked` コアを作る | `tachy_cli.py` と `tachy/` パッケージ新設、2 層設定（`.github/tachy.toml` / `~/.config/tachy/repos.toml` / 既定）、`merge_gate.py` 統合、`init` 実装 | 完了 |
| 3 | `strict`（App 認証・`CODEOWNERS`）を実装し実機実証する | `GitHubAppAuth`・Auto-Merge 予約・保護パス判定・`init --tier strict`・`.github/tachy.toml` 追加。`tachy_cli.py pr` で `dotfiles` 実 PR 1 本を着地 | 完了 |
| 4 | 入口を一括総入れ替えし v1 と分散資産を全廃する | `executable_tachy` / `tachy.cmd` / `executable_pib-handoff` / `check_protected_branch.py` 切替、v1・`gitea_flow`・`surprise_gate`・旧 Gitea Bot 設定撤去と `.chezmoiremove` 登録、権限ポリシー・`CODEOWNERS`（最小核）・`ci_policy.py`・スキル・`AGENTS.md` 一括更新 | 実装済み・統合待ち |

状態: 未着手 / 進行中 / 完了 / 保留 / 見送り / 消滅

## 現在地

- 2026-12-22 に現状の分散行数を実測した: `gitea_flow.py`＋`flow_*.py` 1,985 行、`merge_gate.py` 1,936 行、`ai_pr_cli.py` 7,805 行、`surprise_gate.py` 1,101 行、`gitea_sandbox.py` 1,370 行、`scripts/ai_pr.py` 722 行（計 14,919 行）。
- 2026-12-22 に `develop` 直近 150 コミットで `.github/CODEOWNERS`（66 パターン）のヒット率を実測した: 現行 101/150 件（67.3%）、最小核 28 パターンで 71/150 件（47.3%、30 件減）。
- `executable_pib-handoff`（`ph`）と `scripts/check_protected_branch.py` を v2 の動詞と Git worktree 案内へ切り替えた。
- 2026-12-23 に段 2 の成果物を実測した: `tachy_cli.py` 15 行＋`tachy/` 13 ファイル 3,979 行（計 3,994 行、標準ライブラリのみ）。ADR-0048 の見積もり 2,600〜2,900 行を約 38% 超過したのは、`flow_*.py` の整理移植に加え `init`（設定書き出し・Gitea repo 作成）と 3 色検問の統合を持つため。試験は `test/test_tachy_v2_config.py`（109 件）と `test/test_tachy_v2_cli.py`（239 件）の計 348 件で、`verify.py` の `ai-pr-pipeline` 規則に `test_tachy_v2*` を登録した。
- 2026-12-23 に段 3（`strict` アダプタ）の成果物を実測した: `tachy_cli.py` 15 行＋`tachy/` 16 ファイル 5,985 行（`__init__.py` 6 行を含む。計 6,000 行、標準ライブラリのみ。段 2 の 3,979 行から +2,006 行。主な内訳は `auth.py` +410・`onboard.py` +440・`pipeline.py` +439・`forge.py` +152・`gate.py` +256・`config.py` +55・`common.py` +5・`tidy.py` +3、新設は `codeowners.py` 170・`pushguard.py` 83。3 回の独立監査の修正で +805 行）。試験は `test/test_tachy_v2_strict.py`（470 件）を足し、`test_tachy_v2_config.py`（111 件）・`test_tachy_v2_cli.py`（239 件）と合わせて 820 件。段 2 の「strict は一律拒否」スタブの試験は実動作の試験へ置き換えた。

## 未解決点

| 未解決点 | 再開条件 |
| --- | --- |
| 旧 `scripts/ai_pr.py` と `test/test_ai_pr.py` の撤去: `.github/workflows/ci.yml`（L154・L217・L274）が `test/test_ai_pr.py` を直接参照し、`.github/workflows/**` は人手 push 必須のため Phase 4 でも維持する。保護核からは除外済み。撤去時に `scripts/verify.py` の「CI ポリシーと ai-pr 入口」規則も整理する | 利用者が `ci.yml` から `test/test_ai_pr.py` 参照を外す人手 push と同じ PR 系列で撤去する |
| `.github/workflows/ci.yml` の Windows / macOS の明示テスト一覧に `test/test_promote_main.py` が無い（`ci.yml` は人手 push 必須のため段 1 では変更しない。`ubuntu` は `pytest test/` 全件で拾われる想定） | `ci.yml` の人手更新時に、`test/test_ai_pr.py` を外すのと同時に Windows / macOS の明示一覧へ `test/test_promote_main.py` を足す（非 Windows の skip なしで全 OS 共通に通る試験） |
| `wc -l` 実測は 7,951 行（`tachy_cli.py` 15＋`tachy/` 6,000＋`merge_gate.py` 1,936）。5,000 行未満の圧縮目標は未達 | 統合後に重複・削減候補を切り分ける |
| `checked` ティアでの `bundle land`: 3 色検問はローカルの HEAD を対象にし、`bundle/<id>` はサーバ上の枝のため集約検問を実装していない（現状は fail-closed で拒否。子 PR は各自 pre-open / pre-merge を通過する） | 集約検問が要る運用が出たとき、bundle をローカルへ fetch して検問する案を検討する。それまでは `checked` ティアでの `bundle land` は未対応として、通常の `tachy pr` を使う |
| `fast` の server 予約方式（Gitea の `--mode server`・既定）の契約境界: 予約後は CLI が切れてもサーバが自動マージする（ADR-0047 の段 1 の設計）ため、待機中の base ポリシー変更は止められない。予約の直前に最新の base を fetch して設定の単調非弱体化を再確認し、その時点の設定をサーバへ委ねる | 待機中の変更まで止めたい運用では `--mode client` かサーバ側の保護変更を使う。client 方式へ一本化するかは段 4 の完了時に再検討する |
| `strict` の制約: `bundle land`・`pr --fix` は未対応（`.github/workflows/**` は人手）、App 名義の push のため `https` の remote が必須（ssh は拒否）、`init --apply` は必須チェック名（`--check`）を必須とする（無いと Auto-Merge が CI を待たず即マージされるため）、`--wait` は保護パスに該当する PR では「Approve 待ち」を明示して正常終了する（Code Owner の Approve を無限に待たない） | 運用で必要になったとき個別に検討する |
| 会社 PC（Windows）での `tachy check` / `tachy pr`（`checked` ティア、`auto_merge = false`）実機確認 | 段 4 完了・`main` 昇格後に会社 PC で確認する |
| `CHG-0068` の未完項目（会社機確認・`retro-slam` 第 3 波記録等）の移管またはクローズ時期 | 段 4 完了時に残項目を整理して `CHG-0068` を `closed/` へ移す |

## 次の調査・実験

- CI 互換として残す `scripts/ai_pr.py` と `test/test_ai_pr.py` は、`.github/workflows/ci.yml` と `scripts/verify.py` の参照と同時に撤去する。

## 評価基準

- 必須: 段 3 完了時点で v1 を壊さずに `tachy_cli.py pr` で `dotfiles` の実 PR 1 本を App 名義で `develop` へ着地できること。
- 必須: 段 4 の一括切替後に `mise run verify:all`・実エンジン権限判定テスト・`merge_gate.py` の全数形式検証・Gitea E2E が全通すること。
- 望ましい: PR 関連スクリプト総行数を 14,919 行から 5,000 行未満へ圧縮し、スキル先頭の 3 経路振り分けを廃止すること。

## 仕様への変更案

| 変更対象 | 変更（1 句） | 適用結果 |
| --- | --- | --- |
| `home/dot_agents/skills/ai-pr-pipeline/SKILL.md` | 3 経路振り分けを廃止し `tachy`（3 ティア）へ統一 | Phase 4 で適用 |
| `home/.chezmoitemplates/pi-permission-policy.json` | v2 の `init --apply` を拒否。`mise run promote` の規則を維持 | Phase 4 で適用 |
| `.github/CODEOWNERS`・`scripts/ci_policy.py` | 保護パスを Option C の最小核（37 パターン）へ絞る | Phase 4 で同期更新 |
| `home/.chezmoiremove` | 旧スクリプトと旧 Gitea Bot 設定ディレクトリを登録 | Phase 4 で適用 |

## 実装・検証

- 段 4 の独立監査への修正: `init --apply` の引用・タブなどの実行形を拒否し、Gitea PAT の既定ディレクトリを権限と sandbox で同時に保護した。ホストで実行される設定とエージェント定義の 5 パスを保護核に戻し、`mise.toml` は ADR-0048 の判断どおり対象外にした。
- 段 4: POSIX / Windows の入口と `ph` を v2 へ切替。廃止スクリプトと旧認証ディレクトリを `.chezmoiremove` に登録し、配備・権限・検証選択を更新した。ローカル Gitea E2E は v2 を使うよう改修したが、Docker / Runner を使う実行は未確認。
- 段 3 の着地実証: PR #178、`db78f430`。実機 `tachy_cli.py doctor` / `pr` が通り、App 名義で `develop` に着地。

- 段 3（2026-12-23）: `strict` ティアを実動作にした（v1・`gitea_flow.py`・`flow_*.py`・`merge_gate.py`・入口・権限ポリシー・`SKILL.md`・`workflows` は無改修）。設定は `branch_prefix`（`ai/` など。`pr` で作業ブランチの接頭辞を強制）と `app_profile`（`^[a-z0-9][a-z0-9._-]*$`。実体は `~/.config/<app_profile>/{app.json,app.pem}` へ固定で解決し symlink を拒否）を足し、認証まわりは `[auth]` 表（`mode`・`app_profile` ほか）でも書けるようにした。`app_config`・`app_pem`・`token_path` は repo 内設定から指定できない（ローカル設定だけ。`..` と symlink は拒否）。`GitHubAppAuth` は `app.json`（`app_id`・`installation_id` を厳格検証）と `app.pem` から RS256 JWT（`iat = now - 60`・`exp = now + 540`・`iss`）を `openssl` 優先・`cryptography` フォールバックで署名し、`POST /app/installations/{id}/access_tokens` で Installation Token を発行する。API は `Authorization: Bearer`・同一オリジンのリダイレクトだけ・JSON デコード後も含めて JWT とトークンを伏せ字にする。git は一時 `GIT_ASKPASS`（`x-access-token`、トークンは 0600 のファイルから読み環境変数・引数・URL に載せない。`credential.helper` を空にして本人の資格情報を使わせない。ssh の remote は拒否。終了時と `atexit` で削除）で `<checked_sha>:refs/heads/<branch>` を非強制 push する。`ForgeClient.enable_github_automerge` は GraphQL `enablePullRequestAutoMerge`（SQUASH）で、`already enabled` は正常扱いにする。`CodeownersGate`（`gate = "codeowners"`）は保護枝・`branch_prefix`・dirty・`.tmp/` 追跡・空差分を拒否し、gitleaks（不在・異常終了は fail-closed）と内蔵パターンの二重防御で秘密を走査（題・本文を含む）し、信頼済み base の CODEOWNERS（`.github/CODEOWNERS` ＞ `CODEOWNERS` ＞ `docs/CODEOWNERS`。symlink・submodule は拒否）だけで保護パスと大文字小文字すり抜け（🔴停止）を判定する。`strict` の `pr` は標準出力を JSON の結果だけにし（経過は標準エラー）、`--dry-run` は push・PR 作成なしの構造化サマリ、実行は push → PR 作成/再利用 → Auto-Merge 予約（`auto_merge = true`）まで行う。`doctor`・`status`・`cleanup` も `strict` で動く（`doctor` は App 設定・トークン発行・repo 到達・CODEOWNERS・repo の Auto-Merge 許可を確認、`status` は保護パス該当と Auto-Merge 予約を表示）。`init --tier strict` は `--emit-only` で `.github/tachy.toml` と最小核 `.github/CODEOWNERS` を全部か無かで生成し、`--apply`（人間の TTY 必須・リポジトリ名の手入力確認）で本人のログイン済み `gh`（`github.com` 固定）から repo 設定と Ruleset（承認数 0・Code Owner 承認必須・push で古い承認を失効・Squash のみ・直 push 禁止・必須チェック・バイパスなし）を適用する。`dotfiles` 自身の `.github/tachy.toml`（`strict`・`base_branch = "develop"`・`branch_prefix = "ai/"`・`app_profile = "dotfiles-ai"`）を追加し、`CODEOWNERS`・`ci_policy.py`・`test_ci_policy.py` の保護パスに `/.github/tachy.toml`・`tachy_cli.py`・`tachy/` を足した（既存パターンは維持）。検証は `pytest`（820 件を含む 7 ファイル）・`gitleaks` 不在 PATH での `test_tachy_v2_strict.py`・`lint_templates.py`・`lint_docs.py`・`pre-commit` で実施する。
- 段 3 の独立監査（BLOCK: P0 1・P1 7・P2 4）への修正（2026-12-23）: ① 認証つき `git push` / `fetch` は `core.hooksPath` を空ディレクトリへ隔離し（共通 pre-push が作業ツリー由来の `.pre-commit-config.yaml` を動かして `GIT_ASKPASS` から Installation Token を取れないように）、共通フックが行う push 先ガード（`pushguard.allow`。global・system の設定のみ。許可リストが空ならネットワーク宛は拒否）を `tachy/pushguard.py` で直接実行する。② gitleaks は作業ツリーを持たない一時の bare リポジトリ（alternates 共有）へ隔離し、設定・除外を base コミットから固定、`--ignore-gitleaks-allow` で行内除外を無効にして `base_sha..checked_sha` を走査する（実 gitleaks 8.28.0 で、作業ブランチの `.gitleaksignore` と行内 `gitleaks:allow` を置いても検出されることを確認）。③ Auto-Merge 予約の前と `doctor` で `GET /rules/branches/{base}` の実効ルール（Code Owner 承認必須の `pull_request`・必須チェック 1 件以上・直 push 不可）を確認し、不足・取得失敗なら予約しない。④ 検問は照合済みの明示 `base_sha` / `checked_sha` を使い、予約直前に `head.sha == checked_sha` と（応答にあれば）`base.sha == base_sha` を照合する。⑤ `strict` の `gate` は `codeowners` のみ（`three-color` との併用は設定解決時に拒否）。⑥ 作業ブランチ由来（repo 内設定）の App は、信頼済み base の `.github/tachy.toml` との単調非弱体化（`auth_mode`・`app_profile` の格下げ禁止を追加）を通るまで署名・トークン発行をせず、それまでの base 取得は tachy が認証を足さない `git fetch` / `ls-remote`（本人の git 設定どおり）で行う。⑦ `cleanup` は取得元と操作先の一致・base 設定の照合を済ませてから動き、保護枝（`main`・`master`・`develop`・base・既定の枝）と `branch_prefix` 外の枝は消さない。⑧ `init --tier strict --apply` は対象枝名を確認プロンプトに出し、リモートの対象枝に所有者を持つ有効な CODEOWNERS があることを API で確かめてから、Ruleset 適用 → 再取得して効力を検証 → 最後に repo 設定（Auto-Merge 許可）の順で適用する。⑨ CODEOWNERS の単一 `*`・`?` は `/` を越えず、`\#` は非対応として拒否する。⑩ `CODEOWNERS` と `ci_policy.py` の双方向同期テストを追加（意図的な片側のみのエントリは明示リスト）。⑪ askpass の削除は失敗したパスの追跡を残して `atexit` でも再試行し、Windows 用は ASCII のみの `.cmd` から Python（UTF-8）へ委譲して非 ASCII の一時パスでも動く。⑫ `init --emit-only --force` の 2 ファイル書き込みは、失敗時に元のバイト列へ復元（新規なら削除）する。制約: 未信頼のあいだの base 取得は本人の git 認証に依存するため、本人が読めない private repo では、ローカル設定（`~/.config/tachy/repos.toml`）で `auth_mode = "github-app"` と `app_config` / `app_pem` を指定して信頼済みの層から始める。
- 段 3 の 2 回目の独立監査（BLOCK: P0 1・P1 7・P2 1）への修正（2026-12-23）: ① 認証つきの `git push` / `fetch` / `pull` は `--no-recurse-submodules` と `fetch.recurseSubmodules=false`・`push.recurseSubmodules=no`・`submodule.recurse=false` で、`.gitmodules` が指す別ホストへトークンつきで接続する経路を閉じ、`GIT_ASKPASS`（POSIX・Windows とも UTF-8 の `askpass.py` が本体）は Git が渡すプロンプトの URL を照合済みの対象ホスト（`https` のみ・ポートも一致）と照合して、一致しない要求にはトークンも名前も出さず失敗する。Installation Token の発行は `{"repositories": ["<対象 repo>"]}` で 1 repo に限定する（対象 repo 名が不正・不明なら発行しない）。② Auto-Merge の予約は GraphQL の `expectedHeadOid`（検問・push した先端）を必ず渡し、`verify_pr(require_base_sha=True)` が `base.sha` の欠落・空・不正を fail-closed で拒否する。③ 実効ルールの必須チェックは非空の `context` を持つこと（`[{}]` を拒否）。`init --apply` は再取得した Ruleset を完全に照合し（対象枝が `include` にあり `exclude` は空、`bypass_actors` が空、必須チェックの名前と発行元が一致）、さらに `GET /rules/branches/{base}` の実効ルールでも対象枝に効いていることを確かめてから最後に repo 設定を有効化する。`pr` / `doctor` は App トークン（`metadata: read`）で動き Ruleset の定義（`bypass_actors` など）を読めないため実効ルールだけを検証し、バイパス無しの検証は管理者権限の `init --apply` が担保する（`doctor` の出力にも明記）。④ base に `.github/tachy.toml` が無い初回導入では、作業ブランチが指す `app_profile` を無条件に信用せず、ローカル設定（`~/.config/tachy/repos.toml`）のこの repo のエントリが同じ `app_profile`（か `app_config` / `app_pem`）を明示するか、環境変数 `TACHY_ALLOW_BOOTSTRAP_APP=<app_profile>` で承認したときだけ署名・トークン発行を始める。⑤ `cleanup` は全ティアで、ローカル枝の削除・切替・pull の前に取得元と操作先の一致・信頼済み base の設定との単調非弱体化を確かめ、保護枝と、信頼済みの設定が定める `branch_prefix` 外の枝は消さない。⑥ 検問は最終の差分だけでなく `base_sha..checked_sha` の全コミットの差分（マージコミットは各親との差分）を内蔵パターンで走査し、gitleaks も `--log-opts="-m --full-history <base>..<head>"` でマージコミットを走査する（実 gitleaks 8.28.0 で、`-m` なしではマージにだけ混ぜて後続で消した秘密を見逃し、`-m` ありで検出することを確認）。⑦ `init --apply` は `GET /codeowners/errors?ref=<branch>` の `errors` が空であることと、取得した CODEOWNERS が `.github/CODEOWNERS` 自身と `.github/tachy.toml` の両方に所有者を付けていることを確かめる。⑧ `strict` と `require_peer_review = true` の組み合わせは設定解決時に拒否する（`codeowners` ゲートは同僚レビューを強制しないため）。⑨ `init --emit-only --force` の復元は `atomic_write_bytes`（原子的置換）で行い、復元・削除に失敗したらパスと元のエラーを `FlowError` で報告して手動復旧を案内する。運用上の注意: `dotfiles` 自身の初回導入 PR（base の `develop` にまだ `.github/tachy.toml` が無い）は、実機実証のときに `TACHY_ALLOW_BOOTSTRAP_APP=dotfiles-ai` を付けて実行する。
- 段 3 の 3 回目の独立監査（P1 6 点）への修正（2026-12-23）: ① base の設定を根拠に作業ブランチ指定の `app_profile` を信用してよいのは、base に `.github/tachy.toml` があり、`auth_mode = "github-app"` で同じ `app_profile` を名指しし、かつ取得した base 枝が設定上の `base_branch` か forge の既定の枝であるときだけにした（既定の枝に設定が無く別の枝だけが App 設定を持つ・既定の枝が `checked` で App 未指定などは、ローカル設定の一致か `TACHY_ALLOW_BOOTSTRAP_APP=<app_profile>` が無い限り署名前に停止する）。② `init --apply` は `.github/CODEOWNERS` の存在を必須にし（ルート・`docs/` だけの CODEOWNERS は、先に `.github/CODEOWNERS` を足されると無効になるため拒否）、`.github/CODEOWNERS`・`CODEOWNERS`・`docs/CODEOWNERS` と `.github/tachy.toml` の 4 パスすべてに所有者が付いていることを検証する。③ 内蔵パターンの走査は、diff を経由せず `base_sha..checked_sha` の新規 blob を `git rev-list --objects --filter=object:type=blob` と `cat-file` で直接読む（NUL を含みバイナリと判定されて diff に出ない blob や、途中のコミットで消えた blob も対象。2 MB を超える blob・読めない blob は走査しきれないので fail-closed で停止する）。④ `--wait` は `merged` を成功として返す前に `head.sha` が検問済みの SHA のままであることを確かめ、差し替わっていたら黙って成功にせず `head-moved`（終了コード 1）にする。契約: Auto-Merge の予約は `expectedHeadOid` で予約時点の HEAD を検問済みの SHA に固定する。予約後に別の主体が push した場合は、サーバ側 Ruleset（push による CI の再実行と `dismiss_stale_reviews_on_push`）が最終防壁になる。⑤ `init --apply` の Ruleset 再取得検証は、`pull_request` の `dismiss_stale_reviews_on_push` が true・`require_code_owner_review` が true・`required_approving_review_count` が 0、`non_fast_forward`・`deletion`・非空 `context` の `required_status_checks` をすべて照合し、欠ければ Auto-Merge を有効化しない。⑥ `push_branch()` は `--no-follow-tags` を必ず付け、`push.followTags=true` の環境でも検問していないタグを送らない（実 git の対照実験つき）。
- 段 2（2026-12-23）: `home/dot_agents/skills/ai-pr-pipeline/scripts/` に `tachy_cli.py`（`100755`・`tachy.cli.main()` を呼ぶ薄い入口）と `tachy/`（`common`・`config`・`forge`・`auth`・`gate`・`protect`・`workflow`・`bundle`・`tidy`・`onboard`・`context`・`pipeline`・`cli` の 13 モジュール）を新設した。`gitea_flow.py`・`flow_*.py`・`ai_pr_cli.py`・`merge_gate.py` ほか入口・権限ポリシー・`CODEOWNERS`・`workflows` は無改修で、`tachy/` は旧モジュールを import しない（段 4 でそのまま削除できる）。`merge_gate.py` だけは `gate.py` が同ディレクトリから無改修で import する。正式 7 動詞（`init`・`pr`・`bundle land`・`check`・`doctor`・`status`・`cleanup`）のみを実装し、全パーサで `allow_abbrev=False` とした。2 層設定は標準 `tomllib` で読み、未知キー・型違い・未知の enum 値・空文字列・不正なブランチ名・壊れた TOML をすべて `FlowError` で止める。`checked` は `pre-open`（🔴 20 停止・🟡 10 停止〔`--open-on-yellow` は PR 作成まで〕・🟢 通過）と `pre-merge`（🔴 20・🟡 10 は自動マージせず停止、🟢 は `auto_merge` が真ならマージ、偽なら省略して正常終了）を実装し、サーバ側の自動マージ予約は使わない（`pre-merge` を飛ばさないため）。移植時に、yamllint の truthy 規則で `"on":` と引用符つきで書かれた workflow の `on:` を v1 の最小解析が読めず「CI なし」と誤判定する不具合を見つけ、`tachy/workflow.py` で直した（v1 は無改修のまま）。
- 段 1（2026-12-22。独立監査 BLOCK を受けた修正を含む）: `scripts/promote_main.py`・`test/test_promote_main.py`・`mise.toml` の `promote` タスク・`pi-permission-policy.json` と判定表・`scripts/verify.py` の規則を追加。`gitea_sandbox.py` は `git mv` で `test/helpers/` へ移し、内部のスキルディレクトリ参照をリポジトリルート基準へ直した。`gh` は `github.com` ホスト固定（`GH_HOST` 誤爆防止）、差分概要は型を厳格検証し、`unicodedata` のカテゴリ C*・Zl・Zp と ANSI エスケープ列を無害化する。旧 `tachy promote` と同じく確認省略フラグ（`--no-confirm`）は設けず、実昇格・dry-run とも `applejxd/dotfiles` の手入力確認を毎回求める。`scripts/promote_main.py` は `CODEOWNERS`・`ci_policy.py`・`test_ci_policy.py` の保護パスへ追加した。権限ポリシーは `mise*promote*`（引用符・タブ・`.exe`・パス修飾含む）・行頭またはパス修飾付きの `python*` / `py` / `uv`・`bash -c` 経由・直接起動の実行形だけを `deny` し（行頭 `*` を置かずコミットメッセージ中の語に誤爆させない）、閲覧系（`mise tasks info` / `graph`）とテスト・`git add`・コミットメッセージは通す。この `deny` は誤操作抑止の層で、最終防壁は TTY＋リポジトリ名入力確認と Actions の Environment 承認である。検証は `pytest`・実エンジン権限判定・`lint_templates.py`・`lint_docs.py`・`pre-commit` で実施する。
- 段 0（2026-12-22）: `docs/adr/0048-tachy-v2-tiered-pipeline.md`・`docs/change/0069-tachy-v2.md`・索引・旧 ADR 改定案内を作成。検証は `lint_docs.py` と `mise run verify:all` で実施する。

## 重要な更新

| 日付 | 更新 | 理由 |
| --- | --- | --- |
| 2026-12-23 | 段 3 の実機実証が完了。段 4 の入口・ポリシー・保護核・文書を切替 | v2 を標準の提出入口にするため |
| 2026-12-23 | 段 3 を実装: `GitHubAppAuth`・Installation Token の API・`GIT_ASKPASS` push・GraphQL Auto-Merge・`CodeownersGate`・`strict` の `pr`/`doctor`/`status`/`cleanup`・`init --tier strict`・`dotfiles` の `.github/tachy.toml` と保護パスの追加（試験 470 件を新設。独立監査 3 回分の修正を含む）。段 2 を完了、段 3 を進行中（親の独立監査・実機実証待ち）へ更新 | `strict` を実動作にして段 3 の評価基準（`dotfiles` の実 PR を App 名義で着地）へ進めるため。秘密は repo 内設定から指定できない信頼境界・`gitleaks` 不在でも fail-closed・トークンを出力に出さない不変条件を、試験で固定した |
| 2026-12-23 | 段 2 を実装: `tachy_cli.py`＋`tachy/`（`fast`＋`checked` コア、2 層設定、`merge_gate.py` 統合、`init`）と試験 348 件を追加し、段 1 を完了へ更新 | v1 を壊さずに v2 のコアを隣で構築し、段 3（`strict`）と段 4（一括切替）の土台にするため |
| 2026-12-23 | 段 2 の 5 回目の独立監査を受け修正: remote の照合に scheme（http / https）を追加、`apply_protection` に `preserve_stricter` を足して書き込み直前に取り直した保護にも弱体化チェック、bundle の先端不一致時は期待 SHA を条件にできない DELETE をやめて枝を残して停止、server 予約の直前にも base ポリシーを再評価し契約境界を明記 | 取得 URL のスキーム違い・読み取りと書き込みの間の厳格化・並行更新した先端の削除・server 予約の予約時点の確認を、段 2 で塞ぐため |
| 2026-12-23 | 段 2 の 4 回目の独立監査（BLOCK）を受け修正: git の取得 URL と `pushurl` の全件を操作先と照合（正規化ポート・パス接頭辞を含む）、自動マージ直前に base を fetch し直して設定の単調非弱体化を再評価、通常の Gitea `pr` の自動保護が既存の厳しい保護（承認数・追従必須など）を弱体化させないよう `GateUnavailable` で見送り、GitHub の `merge_pinned` からの無条件なリモート枝削除を廃止 | 待機中の base 設定の厳格化・pushurl の差し替え・保護の上書き・未マージ先端の削除を段 2 で塞ぐため |
| 2026-12-23 | 段 2 の 3 回目の独立監査（BLOCK）を受け修正: `merge_gate` へ渡す比較元を SHA ではなく完全修飾の追跡 ref（`refs/remotes/<remote>/<base>`、fetch で SHA 一致を確認）に直し（`merge_gate` は ref 名から base ブランチ名も導くため SHA だと `pre-merge` が必ず落ちる）、実 `merge_gate.py` で `pre-open`・`pre-merge` の両方が 🟢 になる試験を追加、git の取得元と API の操作先の同一性照合、`visibility` 文字列（internal）の優先、`ensure_branch` 競合時の先端確認、`base.repo.full_name` の必須化、`total_count` の型検証、`checked` の `bundle land` 案内の是正 | 実物の検問との接続バグと、取得元・操作先の食い違いを段 2 で塞ぐため |
| 2026-12-23 | 段 2 の 2 回目の独立監査（BLOCK: P1 7・P2 3）を受け修正: base の fetch 失敗は停止し最新 SHA の `.github/tachy.toml` だけを信頼、`init` は書き換え前の実効設定で保護適用を判定、新規 bundle の初回子 PR は検証済みの既定の枝 SHA を比較元にして検問後に作成、PR の宛先・作業ブランチ・repo を作成・待機・予約・マージ直前に照合、レビュー状態のホワイトリスト検証、JSON デコード後のトークン伏せ字化、run ID 一意性と `total_count` の厳格検証、gate なしの `require_peer_review` を拒否、repo 設定の親経路 symlink・種別検査、`init` の対象ブランチの一元解決、`pre-open` への可視性の受け渡し | 検問の比較元の古さ・宛先の改変・認証情報の漏えい・レビュー拒否の取りこぼしを、段 2 の時点で塞ぐため |
| 2026-12-23 | 段 2 の独立監査（BLOCK: P1 7・P2 3）を受け修正: strict/checked の不変条件と base 設定からの格下げ禁止、`init` の保護適用を実効設定で判定、`pre-open` に公開内容（SHA・宛先・題・本文）を渡し bundle の枝作成を検問後へ、`pre-merge` の PR 状態の fail-closed 化とレビュー状態の受け渡し、PAT の別オリジン redirect 拒否と本文の伏せ字化、symlink 追跡拒否と原子的書き込み、`token_path` の repo 内指定禁止、`runs_for` の全ページ化、ブランチ・remote 名の共通検証と `--` | 検問と公開内容のずれ・設定の自己弱体化・認証情報の漏えい・CI 失敗の見落としを段 2 の時点で塞ぐため |
| 2026-12-22 | 段 1 を実装: `scripts/promote_main.py`＋`mise run promote`（人間 TTY 専用・`mise *promote*` 等の `deny` 追加、既存 `tachy *promote*` は段 4 まで残す）と、`gitea_sandbox.py` の `test/helpers/` 移設（`.chezmoiremove` 登録・参照先更新）。旧 `scripts/ai_pr.py` の撤去は `ci.yml` が直接参照し人手 push が要るため同期して後続へ見送り | パイプライン外の責務を v2 構築前に分離しつつ、保護パス `.github/workflows/**` を AI が変更しない原則を守るため |
| 2026-12-22 | 案件を起票し ADR-0048 を作成 | 3 ティア単一パイプライン `tachy v2` と後方互換なしの v1 全廃計画を固定するため |
