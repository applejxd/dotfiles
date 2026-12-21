# GitHub ホストの macOS ランナーの割り当て失敗（abandoned）と ci-gate の扱い（2026-12）

観測日: 2026-12-21。`applejxd/dotfiles` の `ci.yml`（`macos` ジョブは `runs-on: macos-latest`、`timeout-minutes: 30`）で、PR が `macos` の失敗で止まることがあった。原因がテストなのかランナーなのかを、実行履歴から切り分ける。

> 根拠の種別は **【実測】**（`gh` で実行履歴・注釈・ログを読んだ。何も作成・変更していない）・**【推測】**。

## 1. 結論

- **止まった原因はテストではなく、ランナーの割り当て失敗**【実測】: ジョブは 15 分待っても runner を得られず、1 ステップも動かないまま見放された。注釈は「The job was not acquired by Runner of type hosted even after multiple attempts」と「Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times」。
- **動いたときの macOS は安定している**【実測】: 直近 50 回の `ci`（2026-12-17〜21）のうち、実際に動いた 46 回はすべて成功した。所要は中央値 1.8 分・最大 2.3 分。
- **割り当て失敗は、少なくとも約 6%**【実測】: 50 run 中 3 run が 15 分の待ちの末の見放し（12/17 に 2 run、12/21 に 1 run）。数えたのは各 run の**最新の試行**の結果なので、再実行で成功した run の最初の失敗は含まない（実際の失敗率はこれ以上）。12/21 の 1 run は、1 回目と再実行 2 回の計 3 試行（10:36〜11:24、約 50 分）が連続して同じ割り当て失敗だった。残る 1 回（12/20、0.8 分）は割り当て失敗ではなく、後続の push による取り消しで、`linux`・`static`・`windows` も含む全ジョブが `cancelled` だった。
- **`ci-gate` の入力では `abandoned` になる**【実測 1 回】: 12/21 の 1 回目で `needs.macos.result` は `abandoned` だった。GitHub 公式が挙げる値（success / failure / cancelled / skipped）には無い値で、2 回目以降の再実行の値は、ログを取れずに確認していない。
- **対応**: `ci-gate` が、`macos` の `abandoned` だけを未検証のまま通す（他のジョブ・他の結果は従来どおり厳密に `success`）。詳細は [testing.md](../../spec/testing.md#3-os-の-github-actionsciyml-と-ci-gate)。

## 2. 方法

1. `gh run list --workflow ci.yml --limit 50` で直近 50 回を取り、各 run の `macos` ジョブの結論・開始と完了の時刻を集計した。
2. 失敗したジョブは、チェックランの注釈（`check-runs/<id>/annotations`）と、`ci-gate` ジョブのログの `RES_MACOS` を読んだ。

## 3. 限界・未確認

- 混む時間帯や頻度の変化など、**混む理由は調べていない**。12/17 の 2 run は 24 分以内、12/21 は 3 試行が連続だった。独立の偶然より、容量の逼迫が続く時間帯がある、と見えるが、原因は不明【推測】。GitHub のステータスページに Actions の障害は出ていなかった（2026-12-21 09:24Z 更新、全項目 operational）。
- `needs.macos.result` が `abandoned` だったと直接確認したのは 12/21 の 1 回目だけ。12/17 の 2 run と、12/21 の再実行 2 回は、`ci-gate` のログを取れず未確認（注釈は同じ文面）。別の値（`failure`・`cancelled`）だった場合、許容は効かず PR は止まったままになる。次に起きたとき `RES_MACOS` を確かめて、この記録を更新する。
- 他リポジトリでも似た現象が観測されている（利用者の報告）。本記録は、このリポジトリの履歴だけにもとづく。
- この変更自体は、`ci-gate` が base 側のスクリプトで評価されるため、マージされるまで効かない（その PR 自身の macOS が割り当てられなければ、従来どおり止まる）。
- 割り当て失敗の PR は、macOS の検証を経ずに通る。取り込み後の `develop` への push でも macOS が割り当てられなければ、そこでも未検証になる。`main` への昇格（[ADR-0045](../../adr/0045-stage3-smoke-promotion-and-safe-update.md)）の 3 OS スモークが最終の確認になる。
