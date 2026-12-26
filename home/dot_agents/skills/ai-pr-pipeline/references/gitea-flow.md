# 高速 PR 運用（fast ティア）

個人の GitHub / Gitea リポジトリでは、検証とコミット後に `tachy pr --mode client --wait 900` を実行する（[監視と着地](../SKILL.md#提出後の監視と着地)）。`auto` で実行主体が環境によって変わらないよう、通常運用では client を明示する。既存のサーバ予約を使う運用は下表のとおり。

`--dry-run` は push・PR 作成・マージを行わない。`--fix` は CI が無いときだけ、検出した言語の実検査を含む最小 CI を作業枝へ足す。

## 着地方式

| `--mode` | 対象 | 挙動 |
| --- | --- | --- |
| `auto`（既定） | GitHub / Gitea | Gitea は必須チェックを確認できればサーバ予約。そうでなければ client |
| `server` | Gitea | 保護を確認できないと停止。予約後はサーバが必須チェックを待つ |
| `client` | GitHub / Gitea | 現在の PR HEAD の CI run を待ち、検証した SHA を指定して squash |

client は CI 無し・失敗・タイムアウトではマージしない。`--no-auto-merge` は PR 作成で止める。server 予約済みの場合、CLI の終了やタイムアウト後も予約は残る。待機中までポリシーの変更を確認したい場合は client を選ぶ。

## bundle

子ごとに worktree を作り、`tachy pr --base bundle/<id> --wait 900` で提出する。子の着地が揃ってから親が `tachy bundle land <id> --wait 900` を実行する。重い検査を base 宛ての PR で動かす構成でも、子の検査を空にしない。Issue を閉じる記述は最終 PR の本文で確認する。

## 検証

使い捨て Gitea の検証は [ローカル E2E](gitea-parallel-sandbox.md)。単体試験は `test/test_tachy_v2_cli.py`・`test/test_tachy_v2_config.py`・`test/test_tachy_v2_strict.py`。
