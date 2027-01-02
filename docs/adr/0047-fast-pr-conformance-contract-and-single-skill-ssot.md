# 高速 PR は「着地コマンド 1 本」を全 repo の既定にし、サーバ側保護は自動の追加強化とする

- **ステータス**: Accepted
- **日付**: 2026-12-20
- **決定者**: applejxd（2026-12-20 承認）
- **結論**: 全 repo 共通の既定を、コマンド 1 本（push → PR → CI 待ち → squash マージ → 後片付け）にする。サーバ側の保護は前提にせず、張れる forge で自動適用する追加の強化とする。PR の経路に `ask` を置かない。手順・コード・試験は dotfiles の `ai-pr-pipeline` スキルに集約する。

> **部分改定（2026-12-22）**: コマンド名（Q7）と 3 経路振り分けを「単一 CLI `tachy`（v2）＋ 3 ティア設定」へ [ADR-0048](0048-tachy-v2-tiered-pipeline.md) で改めた。
> 段 0/1 の着地契約・push 先ガード・T3 Issue 消化・bundle の決定は `fast` ティアの基盤として有効。以下の本文は決定当時のまま残している。

着地コマンドは、当面 `gitea_flow.py pr`（Gitea と GitHub に対応）のままとする。名前に Gitea が残る点は将来改名する（時期・名称は未定。Q7）。実装の範囲と進捗は案件 [CHG-0068](../change/closed/0068-fast-pr-landing-command.md) が持つ。

[ADR-0046](0046-github-flow-t3-mcp-and-three-color-merge-gate.md) の標準経路は変えず、「Gitea は Phase 3 で確定」と「書込 MCP の `ask` を最終担保として維持」の 2 点を改める。最終担保の置き場が変わるため、部分改定ではなく新規 ADR とする。Accepted にしたら、0046 の冒頭へ部分改定の案内を足す。

## コンテキスト

- 背景: 要求は、CI が通った変更だけを AI が人手 0 で取り込むこと。目的は AI の変更ミスを CI で止めることで、権限分離ではない。利用者の方針は、安全より運用上の摩擦の少なさを優先する。
- 問題 1: 0046 は Gitea を先送りし、最終担保を `ask`（人間 1 タップ）に置いた。人手 0 と衝突する。
- 問題 2: 運用の正本が ADR-0044・0046、`tachy` の references、`t3-github-flow.md`、別 repo の README に分散し、AI がどれに従うか定まらない。
- 問題 3: 初版は「サーバ側保護を張れる repo だけ高速化」としたため、GitHub Free の private repo（所有 49 のうち 16）が対象外になり、`protect` の解除にも `ask` が残った。
- 実測: 別 repo で作った Gitea 用 CLI `gitea_flow.py` を取り込み、使い捨て Gitea 28.4.0 で E2E 31 項目が通った（2026-12-20、本 repo の作業ツリー）。保護なしの対照では直 push と CI なしマージが通った。
- 制約: GitHub Free の private repo では、ブランチ保護・ruleset・auto-merge が使えない（公式 Docs、2026-12-20 確認）。[ADR-0031](0031-evaluate-existing-extensions-first.md) により、自作には理由・維持費・撤去条件・明示承認が要る。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 0046 のまま（`ask` 維持・Gitea は `tachy`） | 実績あり | 人手 0 に反し、Bot・Org・TTY が要る | 却下 |
| 2. 保護を張れる repo だけ高速化（初版） | ゲートが強い | 16 repo が対象外。保護の操作に `ask` が残る | 却下 |
| 3. 着地コマンドを既定にし、保護は自動の追加強化 | 全 repo が設定 0・確認 0 | 保護のない repo では迂回できる | 採用 |
| 4. CI を待たずに全自動マージ | 最速 | 対照実験で CI なしマージが通った | 却下 |

## 決定事項

選択肢 3 を採用する。

### 1. 着地コマンドと 2 段の契約

着地コマンドは、`doctor`（診断）と `--fix`（不足の自動補完）を内蔵する。初回の実行時に暗黙で `--fix` を行い、人は設定しない。

| 段 | # | 条件 | 満たす手段 |
| --- | --- | --- | --- |
| 0（全 repo 必須） | 1 | CI が実在し、結果を返す | `--fix` が最小 CI を生成 |
| 0 | 2 | CI が緑になってから squash マージし、枝を消す | 着地コマンドが待って実行 |
| 0 | 3 | AI が手順を知り、実行が止まらない | スキルの入口・権限 |
| 1（張れる forge で自動） | 4 | 既定ブランチへの直 push が拒否される | `--fix` が保護を適用 |
| 1 | 5 | 必須チェックが 1 つ以上ある | 同上（CI の発行名から導出） |
| 1 | 6 | 承認 0 件で、管理者の上書きを許さない | 同上 |
| 1 | 7 | サーバ側で自動マージを予約できる | 着地コマンドが予約 |

- 段 1 が張れない repo（GitHub Free の private など）は、段 0 のコマンド内ゲートだけで動く（client 方式）。コマンドが対象 HEAD の workflow run をイベントを問わず全部数え、すべて成功してから、確認した HEAD を指定してマージする。チェック単位ではなく run 単位で数えるのは、`needs` の後続 job のチェックが先行 job の完了後に現れ、チェック単位では早まるため（[実測](../research/agents/ci-wait-target-measurement-2026-12.md)）。server 方式（保護＋予約）を張れる Gitea では、既定の auto がまず server を試し、使えなければ client に切り替える。
- 必須チェック名は workflow の `on:` を構造として読んで導出する（PyYAML との無作為照合 6 万件・壊れた入力 5 万件で、不一致 0・停止なし）。導出名を作れない（matrix）・名前が合わない・管理者でないときは、保護に頼らず client 方式で着地する。実発行名の採用は要らなくなった。
- 保護済みの repo では、この CLI が自動設定した名前だけを、満たせなくなったときに差分で張り直す。明示した名前・他の CI の名前は書き換えない。
- CI が未整備の既存 repo では、`--fix` が言語を検出した最小 CI を、機能 PR と同じ PR の 1 コミットとして足す。CI 準備 PR と機能 PR の分割はしない（client 方式は保護の導出名を先に確定させる必要が無いため）。言語を検出できない repo には何も足さず止まる（空の検査は緑の形をした無検査になる）。新規の空 repo は `create` で CI を含めて初回 push する（別扱い）。
- 適用範囲は自分が所有し書込できる repo のみ。第三者の repo と remote なしは除く。`dotfiles` 自身は本 ADR では触れず、0046 の Phase 3 で再評価する。
- 振り分けの正本はスキルの先頭に 1 つだけ置く。個人の repo は本契約、`dotfiles`・Bot 運用 repo は従来の `tachy`、それ以外は対象外とする。

### 2. 権限: PR の経路に `ask` を置かない

- 着地コマンドの全サブコマンド（`create`・`protect`・`pr` など）は確認なしにする。保護の解除も確認なしにする。保護は次の着地時に自動で張り直される。
- T3 MCP の `pull_request_create`・`pull_request_merge` も `allow` にする（2026-12-20、利用者の決定。共通ポリシーで会社 PC にも及ぶ）。本道では使わないが、T3 の指示で MCP の経路に入っても止めない。保護が張られる前の repo で MCP の即マージが通ることは受容する。条件は、意図しない push を全 repo 共通の `pre-push` ガード（次項）が止めること。`merge` は push ではなく、`repository` 引数で他 repo の PR も指せる（権限エンジンは MCP を名前単位でしか判定しない）。最後は使うトークンの権限に頼り、受容する。ADR-0046 の 🟡 は、書込 MCP の `ask` に代わり、会話での利用者の確認を人間の関門とする（`t3-github-flow.md` を更新）。
- 現行ポリシーは `bash` の既定が `allow` で、`gh`・`gt` の書込と保護変更だけが個別に `ask`・`deny` になっている。着地コマンドはその列挙外なので、全サブコマンドが確認なしで通る（実エンジンで測定、2026-12-20）。この状態を意図として判定表（`test/agents/pi_stock/permission_cases.json`）に固定した（`pr`・`--fix`・`--mode client|server`・`cleanup`・`issues`・`protect`・`create` など。後ろに `gh pr merge` を連結すると、その部分は `ask` のまま）。ポリシー本体の規則は足さない（既定の `allow` が正で、明示規則は後勝ちの並びを乱す）。
- 認証は repo ごとに作らない。forge と実行環境ごとに、認証済みの実行主体を再利用する（Gitea は `~/.config/gitea-flow/token`、GitHub は既存の `gh` 認証）。未配置の環境まで「設定 0」とは数えない。
- トークンの置き場 `~/.config/gitea-flow` は、ファイルの道具の `path` 拒否にも、サンドボックスの `hide` にも加えない。隠すと囲いの中の着地コマンドが認証できなくなり、摩擦が増えるため。
- **push 先のガード**: 利用者の方針は「意図しない push さえ塞げれば、PR の経路の `ask` は要らない」。自宅は自分の保有しない repo へ、会社は会社の org でない repo への push を止める。全 repo 共通の `pre-push`（`core.hooksPath` のディスパッチャ）が、git の渡す push 先 URL の持ち主を、global・system の設定の `pushguard.allow`（`<host>/<owner>/`）と照合して拒否する。個人の機は `github.com/applejxd/` を既定で持ち、NAS の Gitea や会社の org など公開 repo に書けない値は機ごとの `config.local` に置く（会社の機は、`chezmoi init` の質問でも答えられる）。会社の機は既定が空で、足すまでネットワーク宛の push はすべて拒否する。詳細と残余は [security.md](../spec/security.md#全リポジトリ共通の-git-hook)。
- 権限ポリシーの変更は別承認で行う（2026-12-20 に、T3 の `allow` を承認）。`gt`・`gh` の保護変更 `deny`（「AI から行わない」）とは方針が食い違う。

### 3. T3 は待機・紐付け・後始末を担う

着地コマンドの後は、次の順に T3 MCP を使う。いずれも現行ポリシーで `allow` である。

1. `link_pull_request`: PR を T3 の画面へ紐付ける。
2. `watch_pull_request`（merged まで）: マージで起こされる。`bg_run` の待機が要らない。
3. 起床後に `t3_thread_organize`: スレッドを settle・archive する。

- T3 管理の worktree は、既存の `storageCleanup`（マージ・settle で自動削除、[t3code-remote-access](../spec/t3code-remote-access.md)）に任せる。着地コマンド（`cleanup`）が片付けるのは T3 管理外の枝・worktree だけで、PR が merged かつ先頭が一致する枝に限る。
- Gitea で `watch_pull_request` が動かなければ、着地コマンドの `--wait` に切り替える。
- T3 が注入するスレッド指示は「forge CLI は使わない」とされる。スキルの入口で本契約を優先すると明記する。優先関係は実機で未確認。

### 4. Issue 起点: T3 のスレッドで登録・分配する（定期タスクは使わない）

- 2026-12-20 に改定した（当初案は、全 repo 共通の定期タスク 1 本が `ai:ready` を巡回する形）。利用者の決定は、「Issue の消化は T3 の機能でやる。T3 を使わない場合は、消化自体をやらない」。
- 専用スレッド（親）が、利用者と対話して依頼を固め、T3 の `create_issue` で Issue を登録し（ラベルは要らない。`create_issue` はラベルを自動で作らないため。2026-12-21）、`t3_thread_launch`（worktree）で 1 件ごとに子スレッドを起動する。子は `link_issue` で紐づけ、着地コマンドで着地し、`Closes #N` で Issue を閉じる。手順は `ai-pr-pipeline` スキルの「Issue の消化」。
- 登録の摩擦を消すため、`create_issue` を `allow` にした。対象はそのプロジェクト自身の tracker で、`pull_request_merge` の `repository` 引数と同様に、名前単位の判定では引数の中身を区別できない（受容）。
- 二重着手は、起動前に `t3_thread_list`（題の `#N`）と `read_issue`（紐づく PR）で確かめる。着地コマンドの `issues`（着手済み判定つきの列挙）は、T3 で足りるため撤去した。
- 重い CI は、bundle（短命の `bundle/<id>`）で 1 回にまとめられる（2026-12-21）。子の PR は `pr --base bundle/<id>`、締めは `bundle land <id>`。新しい構文は `bundle land` の 1 つだけで、既存の `pr` の `--base` を使う。`bundle land` は常に client 方式（保護の必須チェックに入っていない重い CI も待つため）。標準機能の評価: GitHub の merge queue は個人所有 repo では使えず、Gitea に同等の機能は無い。撤去の条件は、重い CI を分ける運用をやめたとき。
- 使用場面（新規構築、大きな更新、既存 Issue のまとめ実装）は、仕組みを増やさず、親の計画の型で分ける（2026-12-21）。Issue は受け入れ条件（CI で確かめられる試験）を持ち、同じ波の中は互いに独立にし、依存は次の波へ回す。波ごとに短命の bundle を作り、長命のリリース枝は作らない。型は `references/use-cases.md`。実測済みの範囲と未検証は同文書の 6 に書く。

### 5. 置き場（SSOT）

| 種類 | 置き場 |
| --- | --- |
| 入口 | `ai-pr-pipeline` の先頭の振り分けと、個人用 AGENTS.md の数行のポインタ |
| 手順・比較表・2 repo の契約 | `ai-pr-pipeline/references/gitea-flow.md` |
| コード・試験 | `ai-pr-pipeline/scripts/gitea_flow.py`・`test/test_gitea_flow.py`・`test/gitea_flow_e2e.py` |
| 現行仕様 | `docs/spec/`（Accepted 後に作成。手順は複製せずリンク） |

- 新しいスキルは作らず `ai-pr-pipeline` を拡張する。説明文の発火競合を避け、`merge_gate.py`・`gitea_sandbox.py` と同居させる。
- 説明文は「forge 非依存の既定」を先頭にし、`tachy` を旧経路と明記する。Gitea の `tachy` 経路は置き換え、撤去は 0046 の Phase 3・4 に従う。
- NAS・コンテナの中身は dockers、Gitea・GitHub の API は dotfiles が持つ。接続先・トークン・Runner ラベルの契約は `gitea-flow.md` の表を正本とし、ここには固定しない。

### 6. 見送った部品

| 案 | 却下の理由 | 再検討の条件 |
| --- | --- | --- |
| Bot・AI 用 Org | 権限分離は目的外。PAT 運用が摩擦 | 第三者が書込める repo を扱うとき |
| CODEOWNERS・承認ルール | 承認 0 件が前提。待ちが摩擦 | 人のレビューを要する repo を扱うとき |
| `pre-receive` の改ざん防止 | サーバ権限とフック配備が要る | AI の CI 書換え事故が実測されたとき |
| 驚きゲート（LLM 判定） | 非決定・遅い・コスト（0046） | 決定論で止まらない事故が続いたとき |
| 秘密走査の自前実装 | 既存の gitleaks を CI に載せれば足りる | CI に載せられない repo が出たとき |
| Issue キュー・`start` の自前実装、定期タスク | T3 のスレッド（`create_issue`・`t3_thread_launch`）で足りる。着地コマンドの `issues` も撤去した | T3 の外でも Issue を消化したくなったとき |
| マージ後の自前後片付け | ブランチ自動削除と T3 の `storageCleanup` で足りる | worktree の残骸が運用を妨げたとき |

### 7. ADR-0031 の記録（着地コマンド）

- 探索順 4 の評価: 導入済みの公式 `gt`（v2.0.0）は、PR 作成・`pr merge --auto --squash`・`pr checks --watch --required`・`branch protect --status-check --required-approvals 0` を持つ。GitHub は `gh` が同等を持つ。
- 不足: 管理者上書き禁止の指定（`gt` の `--help` に無い。実 API は未確認）、チェック名の導出、保護の自動適用、forge 横断の単一入口、CI 待ちからマージ・後片付けまでの一括実行。さらに `gt`・`gh` の PR 作成・マージは `ask`、保護変更は `deny` で、人手 0 に合わない。
- 維持費: 現行 1033 行（Gitea のみ）・標準ライブラリのみ・単体 68 件＋E2E 31 項目。GitHub 用・`--fix`・後片付けを足すと増える。
- 撤去条件: `gt`・`gh` が上の不足を標準で満たし、権限を外せるとき。
- 承認: 本 ADR の Accepted をもって明示承認とする。

## 決着した問い

2026-12-20 に、利用者が推奨どおりで承認した（Q7 のみ変更）。Q3・Q5 は実装と実機の確認で裏づけがある。

| 問い | 決定 | 根拠 |
| --- | --- | --- |
| Q3 テストのない repo | `--fix` が言語を検出し、lint・構文・ビルドだけの最小 CI を自動生成する。旧 Bot 用の雛形は流用しない | 設定 0。雛形は `CODEOWNERS`・`uv.lock`・pytest を前提にする。Gitea と GitHub の実機で確認済み |
| Q4 `dotfiles` 自身 | 本 ADR では触れず、0046 の Phase 3 で再評価する | 保護パスの人間 Approve が絡む |
| Q5 GitHub の private（Free） | 段 0 のコマンド内ゲートで対象にする。有料化は要らない | 保護と auto-merge は Free の private で使えない。実機で確認済み |
| Q6 CI 設定・テスト削除 | 止めない。事故が出たら足す | 検知を足すと摩擦が増える。推測で未検証 |
| Q7 着地コマンドの名前 | 当面は現行名 `gitea_flow.py pr` のまま。改名は行う意向で、時期・名称は未定（当初の推奨は `ship`） | 改名はスキル・自宅用の指示・権限の判定表・試験の書き換えを伴い、いまの効果は名前の見た目だけ |

## 決定の確認方法

実装の進捗は [CHG-0068](../change/closed/0068-fast-pr-landing-command.md) が持つ。ここには、決定が成り立つ条件だけを置く。

- [x] 使い捨て Gitea 28.4.0 で E2E 31 項目が通る: 直 push 拒否、CI 未報告・失敗でマージ不可、予約が初回の `pr` で成立して成功ステータスだけで自動 squash、`force_merge` 拒否、保護なしの repo や自動設定した必須チェック名が満たせなくなった repo で `pr` が保護を張り直す、明示した名前は書き換えない（2026-12-20）
- [x] 保護なしの対照で、直 push と CI なしマージが通る（2026-12-20、`--control`）
- [x] 単体 68 件が Python 3.11.13 と 3.14.6 で通る（2026-12-20）
- [x] 現行ポリシーを実エンジンに通すと、`gitea_flow.py` の全サブコマンドが `allow`（2026-12-20、本 repo の worktree で測定。`cleanup` を含む `allow` 10 件と、連結した `gh pr merge` の `ask` 1 件を判定表に固定し〈2026-12-21 に bundle の 3 件を足して `allow` 13 件〉、期待値を変えると落ちることも確認した）
- [x] 本番の Gitea で `doctor` が成功する（2026-12-21、NAS の本番 Gitea に対し、この機から接続・認証と、使い捨て repo の管理者権限・push 権限・Actions 有効を確認。dockers スレッドの報告と合う）
- [x] 実 Runner が発行するチェック名と、`protect` の導出名が一致する（2026-12-20、Gitea 28.5.0・host モード・`needs` の連鎖で一致し、E2E 相当の着地が通った。matrix・`actions/checkout` は未測定。NAS 本番 Runner では、2026-12-21 に単純な job（`CI / ci (pull_request)`）の導出名が実チェックと一致し、サーバ側の自動マージ予約まで通った。[実測記録](../research/agents/ci-wait-target-measurement-2026-12.md)）
- [x] push 先のガード: 判定表 46 件（許可・対象外・ループバック・偽装・判定不能）と、空の許可リスト・include・repo 側設定の無視・チェインの停止・`pushInsteadOf` 後の URL が `$2` に渡ること、実機の構成（空の `~/.gitconfig` と XDG の config）で許可リストが読めること、`-c` で足した許可は読まないことを試験した（2026-12-20、`test/test_git_global_hooks.py`。ガードを無効化すると 4 件が落ちることも確認した）
- [x] T3 の `pull_request_create` の push が、この `pre-push` を通る: **Full access のスレッドでは通り、ガードが止める。Full access 未満では通らず、ガードが飛ばされる**（2026-12-20、T3 0.1.17-fork.1・provider pi、ローカルの `git daemon` を使い、許可リスト外の宛先 `127.0.0.2` へ push して観測）。Full access では `The pre-push hook exited with status 1 (push_hook_failed)` で失敗し、bare repo に枝は届かなかった。`auto-accept-edits` では承認の質問（題名と本文だけで push 先は出ない）の後に push が成功し、枝が届いた（フックが実行されなかった）。原因は T3 の仕様で、pi の MCP クライアントは承認の質問を出せない（`capabilities: {}` で初期化）ため、T3 が `core.hooksPath=/dev/null` でフックを無効にして push する（fork のソース `handlers.ts` の `create("off")`。T3 の試験とユーザ文書にも明記。実機のバイナリに同じ分岐があることを文字列照合で確認し、観測とも整合）。ガードが効く条件は、Full access かつ default モード。fork の `handlers.ts` で、承認を求められないとき push せず失敗させる（fail closed。分岐 1 つ・約 10 行。Full access の経路は変えない）修正を入れる（2026-12-20、利用者の決定。fork の `stable` に取り込み済み（コミット `246b890000`、2026-12-20 に push）。独立レビューで P0・P1 なし、試験 49 件中 49 件 pass。リリース `v0.1.17-fork.2`（2026-12-20）に載り、2026-12-21 21:14 にこの機のサーバへ配置した。独自パッチの意図と撤去条件は、applejxd/t3code の fork-maintenance 文書に記録する）。**配置後の実機確認（2026-12-21、T3 0.1.17-fork.2・provider pi）**: `auto-accept-edits` の子スレッドで `pull_request_create` を 1 回呼ぶと、`This client cannot ask a person to approve this repository's push hooks. Nothing was pushed and no PR was opened. Push this branch from a terminal.` で失敗し、宛先（NAS の使い捨て repo）の `git ls-remote` に検証用の枝は無かった（push されていない）。承認の質問は 1 件出た（誰が答えたかは未確認）。Full access の経路は今回は再確認していない（fork の修正は、その経路を変えない）。
- [ ] 会社の機で org を設定して（`chezmoi init` の質問か `config.local`）着地できる
- [ ] 別 repo のスレッドで、権限確認なしに `doctor` が通る。T3 が注入する指示と、スキル入口の優先関係も確かめる
- [ ] サンドボックス（`pib`）の中で、トークンを渡さずに着地コマンドが認証できる
- [x] 保護を張れない repo で、client 方式の CI 待ちからマージまでが通る（2026-12-20、Gitea 28.5.0 の実 Runner。`needs` の連鎖で全 job の完了後にだけマージ・失敗は終了コード 4・run が現れない PR は終了コード 5・待機中に HEAD が変わると待ち直して新しい HEAD をマージ・matrix の base は auto が client に切り替え。[実測記録](../research/agents/ci-wait-target-measurement-2026-12.md)）
- [x] GitHub の実機で、client 方式の CI 待ちからマージ・枝の削除までが通る（2026-12-20、使い捨て private repo）。`--fix` で python-pip の最小 CI を足し、PR 作成、run の待機、HEAD を指定した squash マージ、枝の削除、`status`、`cleanup` を確認した。赤 CI の PR は終了コード 4 でマージされず、main の履歴も増えなかった。実機で、`--fix` の CI コミットが PR の題・本文になる不具合を見つけて直した
- [x] GitHub で `issues`（Issue がある場合の列挙と着手済み判定）が通った（2026-12-20、使い捨て repo。のち、T3 で足りるため撤去した。Issue #3 は「未着手 / 枝名: ai/3-bye」と出て、枝 `ai/3-bye` と `#3` を指す PR #4 を作ると「着手済み(branch:ai/3-bye, pr:#4)」になった。Issue の作成直後の 1 回目は空だった）
- [x] `--fix` が、未整備の repo に最小 CI を足して実 Runner で緑にし、次の PR で保護を自動適用して server 方式で着地する（2026-12-20、Gitea 28.5.0・node の repo。他の言語の生成 CI は構文検査のみ）
- [ ] `watch_pull_request`・`pull_request_read` が Gitea の PR で動く（Gitea プロジェクトのスレッドから実行する。GitHub のスレッドからは Gitea の PR を読めない）
- [x] T3 の専用スレッドで、`create_issue` の登録から、子スレッドの分配・`Closes #N` での閉鎖までが通る（2026-12-21、NAS の Gitea の使い捨て repo。Issue 2 件を並列に着地。GitHub の repo と Full access 未満の子スレッドは未確認）
- [ ] 権限確認の件数を測る（`friction_scan.py --approvals`。基準値は未設定）

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | トークンが配置済みなら、全 repo が確認 0 で 1 コマンドで着地まで進む |
| 悪い結果 | 保護のない repo のゲートはコマンド内にあり、MCP の即マージや手動操作で迂回できる（受容） |
| 悪い結果 | 必須チェックが弱い repo は通過しやすい。CI 設定の書換えは止められない（Q6。受容） |
| 悪い結果 | トークンを AI の読取から隠さないため、誤って文脈に出る余地が残る（受容。摩擦を増やさないため） |
| 悪い結果 | 自作の範囲が GitHub 用・`--fix`・後片付けへ広がり、維持費が増える |
| 悪い結果 | workflow の `on:` を自前で読むため、読み取り部の維持費がかかる（約 170 行）。これは server 方式の必須チェック名の導出にだけ使う。client 着地の直後に実発行名で保護を張る方式に変えれば撤去できる（未実装・推測。直 push 拒否の利点は保てる） |
| 悪い結果 | 確認なしの根拠が「列挙外」であることに依存し、`gt` の保護系 `deny` と非対称になる |
| 悪い結果 | `pull_request_merge` の `repository` 引数で他 repo の PR を API でマージできる。push ではなく、権限エンジンも名前単位の判定で区別できない（受容。トークンの権限に頼る） |
| 悪い結果 | push 先のガードは、`--no-verify`（利用者）・repo 側の `core.hooksPath`に効かない。T3 が Full access 未満のスレッドで承認を得られずフックを無効にして push する穴は、fork の修正（`0.1.17-fork.2`）で塞いだ（2026-12-21 に実機で確認）。許可リスト未設定の会社の機は、足すまで push できない |
| 中立 | `dotfiles` 自身は 0044・0046 のまま。`merge_gate.py` は任意の追加検問として残る |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 自作 CLI の承認・撤去条件の根拠（§7）
- [ADR-0044](0044-github-app-auto-merge-and-3os-ci.md): Bot・`CODEOWNERS` 方式。`dotfiles` 自身は維持
- [ADR-0046](0046-github-flow-t3-mcp-and-three-color-merge-gate.md): 改める対象（Gitea 方針・`ask` 維持）。標準経路は有効
