# PR の CI を「何を待てば緑と言えるか」: Gitea 28.5.0 の実 Runner 実測と GitHub の読み取り調査（2026-12）

観測日: 2026-12-20。保護を張れない repo（GitHub の private など）でも「CI が緑になってからマージする」ために、待ち対象をチェック（status context）単位と run 単位のどちらにすべきかを、使い捨ての Gitea と実 Runner、および GitHub の既存 run の読み取りで調べた記録。

> 根拠の種別は **【実測】**（今回の使い捨て環境で観測）・**【読取】**（既存 repo の API 読み取りだけ。何も作成・変更していない）・**【公式】**（一次資料）・**【推測】** で区別する。

## 1. 結論

- **待ち対象は run 単位にする**【実測・読取】: 対象 HEAD の `head_sha` で run を列挙し（イベントは絞らない）、すべてが `completed` で、完了後も 3 秒 run が増えず、結論が成功系（`success` / `skipped` / `neutral`）だけなら緑とみなす。チェック単位の「いま見えているものが全部緑」は、`needs` を持つ後続 job が遅れて現れるため、早まってマージする。
- **保護あり repo は、いまの `pr --wait` のままで正しく動く**【実測】: 必須チェック名が実 Runner の発行名と一致し、失敗する CI ではマージされず（終了コード 4）、成功する CI では全 job の完了と同時にマージされた。
- **段 2（保護なし repo の CI 待ちマージ）は実装できる**。`on:` の自前読み取りは、この経路では要らない【実測にもとづく判断】。保護を張る側の必須名の導出は別問題で、実発行名の採用（CHG-0068 の段 3）で置き換えられるかは未確認【推測】。
- 覆る条件: GitHub での PR 実機（このリポジトリの private は workflow を 1 件も持たず、実機で再現していない）、reusable workflow・`workflow_run`・再実行・cancel の挙動を測ると変わりうる（6 章）。

## 2. 問いと予想

- 問い: 「CI が通った」を API で判定するとき、保護なし repo では何を数えれば、早すぎるマージと永久待機の両方を避けられるか。
- 事前の予想【推測】: GitHub は `needs` の後続 job を先行完了後に作るので、チェック単位では早まる。Gitea の Runner も同じなら run 単位が要る。NAS の本番では最初から全 context が pending で出ていたので、Gitea は違うかもしれない。

## 3. 環境と方法

| 項目 | 値 |
| --- | --- |
| Gitea | 28.5.0（本番 NAS と同じ版）。`gitea_sandbox.py up` の使い捨て、private repo |
| Runner | `docker.io/gitea/runner:5.2.4`、ラベル `ubuntu-latest:host`（host モード）。step は `run:` のみ（`actions/checkout` は使っていない） |
| 実験 | repo ごとに枝を切り、PR 作成直後から 0.25 秒間隔で `commits/{sha}/statuses`、`actions/runs?head_sha=`、`runs/{id}/jobs` を記録 |
| 読み取り | 本番 NAS の Gitea（24 repo）と `gh`（自分の 49 repo）。変更なし |
| 後始末 | コンテナ・状態ディレクトリは削除済み。スクリプトは再現手順としては残さない（本文の表で十分） |

## 4. 結果

### 4.1 Gitea 28.5.0（実 Runner）【実測】

| 実験 | 形 | 観測 |
| --- | --- | --- |
| E1 | 単一 job（`name:` 上書き） | context は `<workflow 名> / <job 名> (pull_request)`。PR 作成と同時（0.0 秒）に pending、run は queued → in_progress（約 2 秒）→ completed（約 5 秒） |
| E2 | `needs` の連鎖（A → B → ci-gate） | context は A が 0.0 秒、B が 4.7 秒、ci-gate が 11.1 秒に**先行完了後に現れた**。run は B・ci-gate の前に queued へ戻るが、最後の job まで completed にならない。合計 13 秒 |
| E2b | E2 に `concurrency`（NAS の mytv と同じ設定）を付加 | 同じく後続 context が遅れて現れた（0 → 9.4 → 15.6 秒）。concurrency は差の原因ではない |
| E3 | matrix（`name:` あり・なし） | `Test 3.11` / `Test 3.12`、名前なしは `u (a)` / `u (b)`。4 context が最初から全部出た |
| E4 | 失敗する job と、`needs` の後続（`if: always()` の ci-gate を含む） | run の結論は `failure`。後続 job は `skipped`、`if: always()` の ci-gate は `success`。combined は `failure` |
| E5 | `on: pull_request` に `paths` を付け、対象外の変更 | run も status も 0 件。combined は `pending`（総数 0）のまま |
| E6 | `on: push` のみ | PR 向けの run は無い。`push` イベントの run と `(push)` の context が head_sha に付く |
| E7 | 同じ PR へ再 push | 新しい head に新しい run が付く。旧 head の run は完了済みのまま残る |

### 4.2 保護あり repo での `pr --wait`（現行の `gitea_flow.py`）【実測】

| 実験 | 結果 |
| --- | --- |
| E8: `needs` 連鎖で `protect` → `pr --wait` | `protect` が導出した必須名 `Chain / Job A \| Job B \| ci-gate (pull_request)` は、実 Runner の発行名と一致。自動マージ予約は `scheduled`。15 秒で終了コード 0、マージ時刻は run の完了時刻と同じ |
| E9: 先頭 job が失敗する CI | 終了コード 4、`merged: false`。Job B は `skipped` |

- 保護あり repo の combined status は、必須 context を**最初から 3 件とも pending で返した**（E8・E9。保護なしの E2b は遅れて現れた）。仕組みは調べていない。NAS の mytv で 4 件が最初から pending だった観測【読取】とも合うが、mytv に保護があるかは確かめていない。

### 4.3 試作した待ち方（run 単位・head_sha・全イベント・完了後 3 秒の安定確認）【実測】

保護なしの状態で、待機関数だけを試した（マージはしていない）。

| 実験 | 形 | 判定 | 経過 |
| --- | --- | --- | --- |
| W1 | `needs` の連鎖 | ok | 16.9 秒。run は 1 件で、途中 queued に戻っても completed にならない |
| W2 | 2 workflow（速い・遅い） | ok | 18.0 秒。run 2 件。速い方が完了しても遅い方を待った |
| W3 | `paths` で対象外 | no-ci | grace 15 秒で run 0 件と判断して止まる |
| W4 | `on: push` のみ | ok | 4.2 秒。push の run は PR 作成の約 0.5 秒後に現れた（grace は 1 秒より大きく） |
| W5 | `on: [push, pull_request]` | ok | 12.3 秒。run 2 件（イベント別）。両方を待った |
| W6 | 先頭 job が失敗 | failed | 6.7 秒。run の結論 `failure` |

### 4.4 GitHub【読取・公式】

- 【読取】`applejxd/dotfiles` の PR（head `65ce13f9`）で `actions/runs?head_sha=` は 3 件を返した（`linux.yml` と `ci.yml` が `pull_request`、`windows.yml` が `push`。すべて completed・success）。1 workflow ファイルが 1 run で、イベントも混ざる。
- 【読取】`ci-gate`（`needs` 付き）の job は、run 開始から 2 分 47 秒後に作られた。run 全体の完了は 07:11:04 で、`ci-gate` の完了と一致する。つまり GitHub でも、チェック単位の「現にあるもの」は早まる。run 単位では完了まで `in_progress` のまま。
- 【公式】`GET /repos/{owner}/{repo}/actions/runs` は `head_sha`・`event`・`status` で絞れる（2026-12-20 取得、docs.github.com の REST「workflow runs」）。
- 【公式】GitHub Free の private repo は、Actions の無料枠が月 $12 相当（[Product usage included with each plan](https://docs.github.com/en/billing/reference/product-usage-included)、2026-12-20 取得）。保護・auto-merge が使えないことは別の既存記録（ADR-0047）に従う。
- 【公式・利用者報告】`gh pr merge --auto` は、必須チェックが無い repo では待たずに即マージする（[cli/cli#8792](https://github.com/cli/cli/issues/8792)、[lychee#2041](https://github.com/lycheeverse/lychee/issues/2041)）。保護の無い repo で `--auto` を CI 待ちの代わりにしてはいけない。

### 4.5 repo の CI 保有状況【読取】

| 対象 | 件数 |
| --- | --- |
| 所有 49 repo（GitHub、アーカイブ除く）のうち workflow あり | 14（`pull_request` で動くもの 10） |
| 同 private 16 件のうち workflow あり | 0 |
| NAS の Gitea 24 repo のうち workflow あり | 7（`.gitea/workflows` が 4、`.github/workflows` のみが 3。うち 2 件の run が cancelled なのを確認）。残り 17 は workflow なし |

NAS の件数は 2026-12-20 に `contents` API を再集計した値で、前回の中間報告（「16 件が CI なし」）を訂正する。

## 5. 考察と仕様案

### 5.1 言えること

- 保護なしでは、チェック単位は不安全（早まる）で、run 単位は GitHub・Gitea の両方で `needs` を 1 つの run に束ねて完了まで待てる。
- 判定は「run が 0 件のまま grace を超える」（CI なし）、「全 run が completed で成功系」（緑）、「いずれかが成功系以外」（赤）の 3 値で足りる。
- 保護あり repo では、既存の必須チェック方式が正しい。保護なし用の待ち方は保護の有無で分岐するだけで、重ねる必要はない。

### 5.2 段 2 の仕様案【推測を含む】

1. PR の現在の HEAD sha を取る。
2. 対象 HEAD の run を、イベントを絞らずに列挙する（GitHub は `gh api`、Gitea は API）。
3. `grace`（既定 20 秒。W4 の run 作成遅延は約 0.5 秒）を過ぎても 0 件なら「CI なし」。段 0 に違反するのでマージせず、`--fix`（段 3）へ誘導して止まる。
4. 全 run が `completed` になってから 3 秒間 run が増えないことを確認する。
5. `cancelled` を含め、成功系以外が 1 件でもあれば失敗で止まる（保守側に倒す。`concurrency` の `cancel-in-progress` で同じ HEAD の run が取り消される例は未測定）。
6. 緑なら、確認した HEAD を指定してマージする。Gitea は merge API の `head_commit_id`、GitHub は REST の `PUT /repos/{o}/{r}/pulls/{n}/merge` の `sha`（実装はこちら。`gh pr merge --match-head-commit` と同じ意味）。**どちらも実測していない**（実装時の最初の確認項目）。
7. 待機の途中で PR の HEAD が変わったら、旧 HEAD での結果を捨てて 1 から数え直す。

### 5.3 言えないこと

- GitHub での PR 作成から着地までの実機（private は workflow が無く、今回は読み取りのみ）。
- 保護あり repo で combined status が最初から必須 context を返す仕組み（Gitea の版による差の可能性もある）。

## 6. 測っていないこと（次の問い）

| 項目 | 理由・影響 |
| --- | --- |
| `uses:`（reusable workflow）・`workflow_run` | 呼び出し元 run と別に後から run が増えうる。「完了後 3 秒」の安定確認では拾えない可能性 |
| 再実行（re-run）・同一 HEAD の cancel | run の識別と結論の扱いが変わる |
| `needs` と matrix の組み合わせ、`actions/checkout` を使う job | 実 Runner のイメージと host モードの差。今回の step は `run:` のみ |
| NAS 本番 Runner のラベル構成 | 今回は同じ版の使い捨てで代替。本番 Runner の観測は読み取りで run のみ |
| GitHub の PR 実機 | 3 章のとおり未実施 |
| Windows 実機 | 未実施 |

### 参照

- Gitea API（[Lists all runs for a repository](https://docs.gitea.com/api/operations/get-workflow-runs/)）: `GET /repos/{owner}/{repo}/actions/runs`。実測では `head_sha`・`event` で絞れた。
- GitHub REST「Workflow runs」（<https://docs.github.com/en/rest/actions/workflow-runs>、2026-12-20 取得）: 「This endpoint will return up to 1,000 results for each search when using the following parameters: actor, branch, check_suite_id, created, event, head_sha, status.」
- 関連: [ADR-0047](../../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)、[CHG-0068](../../change/closed/0068-fast-pr-landing-command.md)
