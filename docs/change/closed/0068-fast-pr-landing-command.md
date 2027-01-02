# CHG-0068: 全 repo 共通の高速 PR（着地コマンド 1 本）を実装・検証する

- **状態**: Done
- **更新日**: 2027-01-02
- **基準**: [ADR-0047](../../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)（Accepted）、Gitea 28.4.0 の使い捨て環境、`develop` の 6cacec6e

> この文書は当時の記録。着地の入口は `gitea_flow.py` から `tachy` v2（[ADR-0048](../../adr/0048-tachy-v2-tiered-pipeline.md)）に置き換え、旧実装は撤去した。
> 途中の「現在地」「未解決点」「次の調査」は当時のもので、終了時の仕分けは[終了結果](#終了結果)を見る。

## 要約

- 結論: 着地コマンド（`gitea_flow.py`）は段 1〜7 を実装し、主な経路を Gitea・GitHub の実機で確認した（範囲は「実施計画」の表）。段 8（波の実運用）は一部だけの実測。実装の後継は [CHG-0069](../0069-tachy-v2.md) の `tachy` v2。
- いまの判断: 本案件は終了する。未確認の項目は完了扱いにせず、[終了結果](#終了結果)で「CHG-0069 へ移管」「旧実装廃止により不要」「別途確認」に仕分けた。
- 次の一手: なし（残件は移管先と別途確認の条件を見る）。

## 目的と非目的

- 目的: CI が通った変更だけが、AI の 1 コマンドで人手 0 のまま取り込まれる運用を、全 repo の既定にする。
- 非目的: AI の権限分離。サーバ側の権限強化。第三者の repo と remote なしの repo。`dotfiles` 自身の運用変更（ADR-0046 の Phase 3 で再評価）。

## 実施計画

| 段 | 解決したいこと | 内容 | 状態 |
| --- | --- | --- | --- |
| 1 | Gitea で保護済みの repo を 1 コマンドで着地させる | `gitea_flow.py` の取り込み・単体・E2E・`verify` 登録 | 完了 |
| 2 | 保護を張れない repo でも CI を待ってマージする | client 方式（`pr --mode`）: 対象 HEAD の run を全イベントで数え、すべて成功したら確認した HEAD を指定して squash マージし、枝を消す。auto は server を試して使えなければ client に切り替える。仕様は[実測記録](../../research/agents/ci-wait-target-measurement-2026-12.md)の 5.2 | 完了（Gitea で実機確認） |
| 3 | CI 未整備の repo が設定 0 で緑になる | `pr --fix`: 言語（python-uv・python-pip・node・go・rust）を検出した最小 CI を、同じ PR の 1 コミットとして足す。検出できなければ何も足さず止まる。CI 準備 PR と機能 PR の分割と、実発行名の採用は、client 方式で要らなくなったので見送り | 完了（Gitea・node で実機確認。他の言語は構文検査のみ） |
| 4 | GitHub の repo を同じ入口で扱う | `gh api` 経由で `pr`・`status`・`cleanup`・`doctor`。保護・予約は使わず常に client。認証は `gh` を再利用 | 完了（GitHub の実機で確認） |
| 5 | 後片付けと Issue 起点を人手 0 にする | `cleanup`（マージ済みの枝・worktree。T3 管理は触らない）。Issue は T3 のスレッドで登録・分配する（`create_issue` を `allow`、スキルに手順。コマンドの `issues` と定期タスクは作らない・撤去） | `cleanup` は完了、T3 での Issue 消化は NAS の Gitea で実機確認済み（GitHub は未確認） |
| 6 | 確認なしで通る権限にする | 権限（着地コマンドは既定の `allow` で通ると実エンジンで確認し、判定表に `allow` 13 件（bundle の 3 件を含む）と連結の `ask` 1 件を固定。T3 の `pull_request_create/merge` を `allow` にし、条件として全 repo 共通の `pre-push` に push 先のガードを足した）、スキル説明文（forge 非依存の既定を先頭に、`tachy` を旧経路と明記）、自宅機の指示 `agent-instructions-home.md` のポインタ（会社 PC には出さない） | 完了（2026-12-20 に適用）。T3 の push は Full access でガードを通って止まり、Full access 未満ではガードが飛ばされる（実測）。T3 fork に fail closed の修正を入れた（fork の `stable` に取り込み済み・独立レビュー済み。次の定期リリースで配置するまでは、Full access の常用で受容） |
| 7 | 重いテストを PR ごとではなくまとまりごとに 1 回にする | `pr --base bundle/<id>`（bundle を作り、保護も予約も使わず client で着地）と `bundle land <id>`（取り込み済みの PR の `Closes #N` を集約し、bundle → 既定の枝を着地）。実装は `flow_bundle.py` と `gitea_flow.py` | 完了（NAS の本番 Gitea で実機。GitHub は単体試験のみ） |
| 8 | 大きな作業（新規構築・大きな更新・溜まった Issue のまとめ実装）を、同じ型で回せるようにし、スキルの説明文を実際の言い方に合わせる | `references/use-cases.md`（場面の選び方、親の計画の型: 受け入れ条件つきの Issue・波・bundle・赤のときの扱い）と、`SKILL.md` の説明文の言い方の整理。新しいコマンドは作らない | 進行中（文書・説明文・発火の机上確認は完了。波の実運用は Rust の 1 件を実測し、第 3 波は進行中） |

状態: 未着手 / 進行中 / 完了 / 保留 / 見送り / 消滅

## 現在地

- 段 1〜5 の実装直後の確認（2026-12-20。終了前の要約から移した）: 着地コマンド（`gitea_flow.py`）は、段 1〜5 を実装した。Gitea は使い捨て環境（28.5.0・実 Runner）で、client 着地・`--fix`・auto の切り替え・`cleanup` が通る。GitHub は使い捨て private repo で、`--fix`（python-pip）・PR 作成・run の待機・HEAD 固定の squash マージ・枝の削除・赤 CI での停止（終了コード 4、マージなし）・`status`・`cleanup` が通ることを実機で確認した（2026-12-20。ラベル作成は `issues` と共に撤去した）。実機で見つけた不具合（`--fix` の CI コミットの件名が PR の題と履歴になる）は、既定の題・本文を CI コミットの前の先端から読むよう直した。`issues`（ラベル付き Issue の列挙と、枝・PR による着手済み判定）も実機で確認したが、Issue の消化は T3 のスレッドで行う方針（2026-12-20、ADR-0047 §4）にしたため、`issues` は撤去した。
- 段 1 は、使い捨て Gitea 28.4.0 の E2E 31 項目（Runner なし・server 経路）で確認済み。段 2〜5 は、撤去前の単体 119 件（Python 3.14.6・3.11.13・素の `python3`）と、使い捨て Gitea 28.5.0＋実 Runner の E2E 24 項目で確認した（2026-12-20。のち C8 の `issues` 3 項目は撤去し、21 項目）。実 Runner の E2E は、1 回目に C8 の `issues` が空を返す実バグ（Gitea の Issue は `pull_request: null` を持つ）を見つけ、修正後に 24/24 になった。`on:` の読み取りは、PyYAML との無作為照合 6 万件・壊れた入力 5 万件で、不一致 0・停止なし。
- 実装済みの挙動（段 1）: 保護が無い repo では `pr` が先に `protect` を適用する。この CLI が自動設定した必須チェック名が満たせなくなったときは差分で張り直し、明示した名前は書き換えない。予約に失敗したら終了コード 1 で返す。ssh の `origin` から owner/repo を導出する。
- 段 2 の調査（2026-12-20）: 待ち対象は、チェック単位ではなく **run 単位**（`head_sha` で全イベントの run を列挙し、全部が完了して成功系）にする。`needs` の後続 job の context は先行完了後に現れるため、チェック単位では早まってマージする（Gitea 28.5.0 の実 Runner と GitHub の既存 run の両方で確認）。保護あり repo では現行の `pr --wait` が正しく動き、必須チェックの導出名は実 Runner の発行名と一致した。詳細は[実測記録](../../research/agents/ci-wait-target-measurement-2026-12.md)。
- 本番 Gitea での実測（2026-12-21、この機。`mise run safe-update` で反映した配備先を使用）: NAS の本番 Gitea に使い捨て repo を作り、`doctor`・`create`・`pr --fix`（python-pip の最小 CI を追加）を通した。1 本目は生成 CI が赤（試験用 `pyproject.toml` に `py-modules` が無く、`pip install .` が失敗。手元で再現して確認）で、**マージされずに終了コード 4 で止まった**。修正を足して `pr` を再実行すると、既存の PR を再利用し、緑を確認して HEAD 固定で squash マージした。2 本目は `main` に CI がある状態で、サーバ側の経路（保護の適用 → 自動マージ予約 → マージ）が通った。どちらも、リモートの枝は消え、`cleanup` が通った。PR の題は作業コミットの件名どおり。本番 Runner は `ubuntu-latest` の job を完走した（docker・host のモードは未確認）。保護された `main` への直 push の拒否は、この機では試していない（使い捨て Gitea の E2E では確認済み）。
- 会社機の許可リスト（2026-12-20）: 会社の機は `chezmoi init` の質問（`pushguard_allow`。org を空白かカンマ区切りで答える）で、push 先ガードの許可リストを設定できる。`config.tmpl` が検証して `[pushguard] allow` へ展開する。空欄は保存せず、次の端末からの `chezmoi init` で再び尋ねる。試験は、疑似端末で初回の質問・維持・答え直し・空欄・型違いの既存値と、非対話（`--promptDefaults` 無しを含む）で入力待ちにならないことを確かめ、展開の検証 8 件を通した。変異（質問を外す・既定値の引数を外す・質問の条件 `stdinIsATTY` を外す）で、それぞれ落ちることを確認した。既定値の引数を外すと、端末では `--promptDefaults` でも入力待ちで止まる（実測）。会社の機での実動作は未確認。
- T3 での Issue 消化の一巡（2026-12-21、NAS の Gitea の使い捨て repo。T3 のプロジェクト登録 `t3_project_create` は承認が要る）: `create_issue` でラベルなしの Issue を 2 件（別ファイル）登録し、`t3_thread_launch`（worktree・基点 `origin/main`）で子スレッドを 2 本起動した。子は親の Full access を継承し、`link_issue`・実装・`Closes #N`・`gitea_flow.py pr --wait 900` を独りで進め、2 本とも約 1 分でサーバ側の自動マージにより着地し、Issue は PR のマージで閉じた。T3 の `read_issue` の `closesIssue` は、閉じても `false` だった。`create_issue` はラベルを自動で作らず、無いラベルを指定すると失敗する（ラベルは使わない運用にした）。
- bundle マージ（2026-12-21）: `pr --base bundle/<id>` と `bundle land <id>` を実装した。単体 38 件（変異 12 種で落ちることを確認）。NAS の本番 Gitea の使い捨て repo で実測した。(1) `main` に重い CI（`main` 向けの PR だけ）を足してから、子 2 本 → bundle → `main`: 子の PR では軽い CI の 1 件だけが動き、bundle → `main` では軽い CI と重い CI の 2 件が動いて着地し、`main` は 1 コミット増え、枝は bundle も含めて消えた（修正前の server 方式）。(2) 独立監査の指摘（server 方式は保護の必須チェックに入っていない重い CI を待たない。着地済みの id の再利用で別の Issue を閉じうる）を直し、`bundle land` を常に client 方式にして、再び実測した。重い CI だけが赤の子を入れると、`bundle land` は終了コード 4 でマージせずに止まり、直す子を足して再実行すると、既存の PR を再利用して 2 件の run の成功を確認してから squash した。題は `feat: c1 を追加する ほか 2 件（bundle/…）`、`main` に入ったのは 1 コミット。着地済みの id（`20261221-b`）で子の PR を出すと、終了コード 1 で止まり、作りかけの空の枝は消えて残らない（2 回続けても同じ）ことも実測した。再利用した PR の本文の更新は、実機では PATCH の成功（終了コード 0）までで、本文の中身の確認は単体試験のみ。Issue の閉鎖の実測は、Issue が既に閉じていたため無く、本文への集約までを確認した。
- 使用場面の整理（2026-12-21）: 利用者の 3 場面（まっさらな新規構築、大きな更新を Issue 単位に分けた一括実装、既存 Issue のまとめ実装）は、仕組み（Issue → 子スレッド → bundle）が同じで、違いは「先に何を作るか・依存をどの順に流すか・波が何回か」と整理した。`use-cases.md` に、親の計画の型（受け入れ条件つきの Issue、同じ波は互いに独立、依存は次の波、波ごとに短命の bundle、長命のリリース枝は作らない）と、詰まったときの扱いを書いた。実測済みなのは、独立な 2 件の並列と bundle（Gitea）だけで、波を連続して回す運用と赤の子の扱いは型のみ（文書に明記）。説明文は、「高速 PR で」「新規プロジェクトを Issue に分けて並列で構築して」「溜まっている Issue をまとめて片付けて」「bundle でまとめて」などを足し、Issue 消化の旧い言い方（`ai:ready` を消化して）を外した。説明文の長さは 714 字（上限 1024）。
- 場面 A・B の初回の実測（2026-12-21、Rust の `retro-slam`、NAS の Gitea）: 親（別プロバイダのオーケストレータ）が 17 件の Issue を登録し、子（`pi`・`claude-sonnet-5.5`、worktree）へ分配して、波ごとの bundle で着地させた。記録時点で 14 件が `main` に着地して閉じ、第 3 波（#15〜#17。#15 を先に `main` へ直接、#16・#17 は bundle の予定）が進行中。NAS の `main`（`1b86b83`）と、開いている Issue（#15〜#17 だけ）を、記録時に確認した。第 1 波は、子 5 本が軽い CI で bundle へ、親が `bundle land`（重い CI 込みの 2 ジョブが緑、2 分 25 秒）。予定外は、Runner の既定イメージに `cargo` が無く、最初の波の PR が赤になったこと（初期コミットから潜んでいた CI の問題。親が `main` へ修正 PR を入れ、子の枝へ取り込み直して再着地した）、子の権限確認（`~/.cargo/registry` などの外部読み取りで、読んだ範囲で 10 件前後。親が応答）、1 本の子が Issue を読むためにトークンをシェルの引数に載せようとして親が拒否したこと、遅い子（#14 の E2E、約 66 分）で先に終わった 2 件が約 54 分・約 37 分待ったこと。反映: `use-cases.md` に実測と、言語ごとの Runner の注意（Rust・C/C++・Python）と、骨組みの CI を実 Runner で緑にしてから波を始める手順を足した。権限は、開発ツールの置き場（`~/.cargo/{bin,registry,git}`・`~/.rustup/toolchains`・mise・uv の処理系・C/C++ のヘッダとライブラリ）の読取を `allow` にし、Cargo の認証情報は `path` 面で `deny` にした（判定表に 52 件。Cargo の認証情報は囲いの隠すファイル `runner.toml` の `hide.files` にも足した。[仕様](../../spec/agent-config-generation.md)）。変数をコマンドにする形（`time $BIN`）の確認は、別の規則で、今回は変更していない。
- 説明文の発火の実測（2026-12-21、机上）: `instruction-ops` の段階 A の手順（素の `delegate`、`/tmp` 起点、依頼ごとに独立して読むスキルを選ぶ）で、説明文の前後（`old`・`new`）を、`gpt-6.2-sol` と `claude-sonnet-5.5` の 2 モデルで比べた。隣接する 7 スキルの説明文を並べ、依頼は 2 ラウンド（15 件・14 件）。第 1 ラウンド（易しい依頼）は、前後とも全問正解で差が出なかった。第 2 ラウンド（際どい依頼）は、`old` が「大きなシステムをゼロから作る。骨組みを作ってから、機能ごとに並列で実装」を 2 モデルとも取りこぼし（正例 5/6）、`new` は 2 モデルとも 6/6。競合例（`github-operations`・`sdd-docs`・`review-loop`）と対象外は、前後とも全問正解で、誤発火は 0 件。独立監査（P1）で、除外句「1 ファイルの修正や設計相談だけの依頼には使わない」が場面 D（1 件の変更）と衝突しうると指摘されたため、「コードを変えない設計相談だけの依頼には使わない」に直し（712 字）、場面 D の依頼（「この 1 ファイルの修正を PR にして」）と対象外（「PR は要らないので、この 1 ファイルのバグだけ直して」）を足して、`new` だけを再測定した。2 モデルとも、第 1 ラウンド 15/15、第 2 ラウンド 16/16（正例 7/7・競合例 4/4・対象外 5/5）で、誤発火は 0 件。限界: 取りこぼした依頼は `new` の説明文を知った上で書いたため `new` 寄りに偏る。モデルは 2 種・各 1 回で、`gemini-4-carbon` はこの機の pi に未登録で使えなかった。正例は 6 件と少なく、7 スキルを並べて読ませる机上の比較で、実際のスレッドで説明文以外の指示に影響される場合は見ていない。

## 未解決点

| 未解決点 | 再開条件 |
| --- | --- |
| Gitea の squash マージのコミット本文が空（題に `(#N)` が付くだけ。PR の本文は残る。2026-12-21、本番 NAS で観察。GitHub は PR の本文が入る見込みだが未確認）。履歴の見た目だけの問題 | 要るなら、`merge_pinned` の Gitea 側の要求に `MergeMessageField` で PR の本文を渡す（小さな変更） |
| `--fix` が python-pip の repo に生成する `pip install .` は、インストール可能でない構成（flat-layout で複数モジュール、など）では赤になる（2026-12-21、本番 NAS で観察）。赤で止まるので安全側で、AI が直す前提 | 利用者が不便に感じたとき。`pyproject.toml` があっても `[build-system]`・パッケージ指定が無ければ `pip install -r` 系に落とす案がある |
| NAS 本番 Runner の、matrix 付き job が発行するチェック名と、docker・host のどちらのモードか（単純な job のチェック名の一致と、生成 CI〈python-pip〉の完走は 2026-12-21 に実測済み） | NAS の使い捨て repo に matrix 付き CI を置いて 1 本通す。モードは Runner の設定（dockers 側）で確かめる |
| `--fix` が CI コミットを足した後に push・PR 作成が失敗した再実行で、PR の題が CI コミットの件名になる（先端が CI コミットのまま、CI が既にあるため `apply_fix` は何もしない）。独立レビューの P2 で、頻度が低く `--title` で回避できるため受容 | 直すなら、先端が `--fix` の CI コミットなら 1 つ前の件名・本文を読む。必要になったら対応する |
| reusable workflow・`workflow_run`・再実行・同一 HEAD の cancel で、「全 run 完了＋3 秒増えない」が成り立つか | 使い捨て Gitea と GitHub の使い捨て repo で観測する |
| 生成 CI の python-uv・go・rust の実動作（node は Gitea の実 Runner、python-pip は GitHub のホスト Runner と NAS の Runner で確認。rust は NAS の Runner に `cargo` が無いことを `retro-slam` で実測しており、`--fix` の Rust は赤になると思われるが未実測。C/C++ は `--fix` が検出しない） | 各言語の道具を入れた使い捨て Runner で `--fix` を通す |
| `on:` 読み取り（約 170 行）と状態ファイルの撤去 | client 着地の直後に実発行名で保護を張る方式へ変える案。直 push 拒否の利点は保てる（推測・未実装） |
| 囲い（`pib`）の中での認証 | 囲いを有効にした環境で `doctor` を実行する |
| `watch_pull_request`・`pull_request_read` の Gitea 動作 | Gitea プロジェクトのスレッドから実行する |
| 説明文の言い方の発火のうち、3 モデル目と、実際のスレッドでの発火（2 モデルの机上は 2026-12-21 に実測済み。現在地を参照） | 異系統の 3 モデル目が使えるようになったとき、または別 repo のスレッドで利用者が実際の言い方で頼んだときに、選んだ経路を観測する |
| 場面 A・B は Rust の 1 件を実測済み（第 3 波は進行中）。残り: 実装が赤になった子の扱い、5 件を超える波、GitHub の repo、C/C++ と uv の Runner | 第 3 波の完走を記録する。ほかは、利用者が実際に頼んだとき |
| T3 が注入する指示とスキル入口の優先関係 | 別 repo のスレッドで AI の選ぶ経路を観測する |
| 権限確認の件数（開発ツールの読取許可の効果を含む） | `friction_scan.py --approvals` で測る。同じ並列運用（Rust）で、許可の反映後に子の確認が減るかを見る |
| bundle の残り: GitHub での実機、使い捨て Gitea の E2E（`gitea_flow_e2e_runner.py`）への追加、オーケストレータによる単位決めと締めの実運用（親の手順は SKILL.md の「Issue の消化」6）、T3 の子スレッド経由での赤の bundle の復旧（手動の `pr`・`bundle land` では実測済み）、Gitea の squash 本文が空になる件の影響（bundle の本文は PR に残り、履歴には題だけ入る） | 利用者が bundle を使い始めたとき。`dotfiles` は対象外（`develop` が束ね役） |
| 着地コマンドの改名（名前に Gitea が残る。当初案は `ship`） | **Phase 3〜4 まで据え置く**（利用者の決定、2026-12-20）。旧方式（`tachy`）を撤去できる見込みが立ったときに、`tachy` の名前を引き継ぐか別名かを決める。スキル・自宅用の指示・権限の判定表・試験・docs を一括で書き換える。トークンの置き場 `~/.config/gitea-flow/` は dockers との約束なので変えない |
| T3 での Issue 消化の残りの確認: GitHub の repo での一巡、Full access 未満の子スレッド（`pull_request_create` は fork.2 で失敗することを確認済み。子が `gitea_flow.py` で通せるかは未実施）、5 件を超える分配、同じファイルを触る Issue の順次起動。`create_issue` はラベルを自動で作らない（ラベルなしで運用する）。`list_issues` にラベルで絞る引数は無い（返り値の `labels` で選ぶ） | 使い捨ての GitHub repo（利用者がブラウザで作る）で 1 回通す。Full access 未満の子でも通す |

## 次の調査・実験

- Windows 実機での動作（POSIX の権限警告は Windows では出さない設計）を、CI の Windows ジョブで確かめる。

## 実装・検証

- 単体: `python3 -m unittest discover -s test -p 'test_gitea_flow*.py'`。E2E（2 本）の手順は [gitea-flow.md](../../../home/dot_agents/skills/ai-pr-pipeline/references/gitea-flow.md) の「検証」に従う。

## 重要な更新

| 日付 | 更新 | 理由 |
| --- | --- | --- |
| 2026-12-20 | 案件を作成 | ADR-0047 の実装の進捗を ADR から分けるため |
| 2026-12-20 | 段 2 の調査を完了 | 待ち対象を run 単位に決めるため。保護あり repo の導出名の一致も確認 |
| 2026-12-20 | Issue の消化を T3 のスレッドに一本化し、`issues` を撤去 | 利用者の決定（T3 の機能でやる。T3 を使わない場合は消化しない）。`create_issue` を `allow`、スキルに「Issue の消化」、ADR-0047 §4 を改定、定期タスクは作らない |
| 2026-12-20 | 段 6 を実装 | 利用者の指示。権限は規則を足さず判定表で固定、説明文とポインタを足した。発火ルーティングは未実測 |
| 2026-12-20 | T3 の `pull_request_create/merge` を `allow` にし、push 先のガードを足す | 利用者の決定（意図しない push を塞げれば許容。自宅は自分の保有しない repo、会社は会社の org でない repo への push を止める）。🟡 の人間の関門は会話での確認に移した |
| 2026-12-21 | 本番 NAS で一巡を実測し、スキルの Issue 消化の手順を直した | 利用者の「昇格の前に、ここで回るか確認したい」。サーバ側経路まで通った。`list_issues` にラベルの引数が無いことを手順へ反映した。T3 での Issue 消化の実機は、`t3_project_create` の承認が無回答で未実施 |
| 2026-12-21 | T3 での Issue 消化の一巡を実測し、ラベルを使わない手順にした | 利用者の指示。NAS の Gitea で 2 件を並列に着地。`create_issue` がラベルを自動で作らないため、ラベル必須を外した |
| 2026-12-21 | bundle マージを実装し、NAS の本番 Gitea で実測した | 利用者の「やれる？」。重い CI を bundle → 既定の枝の 1 回にまとめられるようにした。新しい構文は `bundle land` の 1 つ |
| 2026-12-21 | 使用場面と親の計画の型（`use-cases.md`）を足し、説明文の言い方を整理 | 利用者の指示（新規構築・大きな更新・Issue のまとめ実装の整理）。発火は 2 モデルの机上で、`old` が取りこぼした場面 A の依頼を `new` が拾うことを確認 |
| 2026-12-21 | 場面 A・B の初回の実測を記録し、開発ツールの読取許可を足した | 利用者の指示（実測の反映と、Rust・C/C++・Python を考慮した権限の見直し）。第 3 波は進行中 |
| 2026-12-21 | T3 fork.2 を配置し、Full access 未満の `pull_request_create` が push せず失敗することを実機で確認した | 利用者が `t3 update` で切り替え（稼働中のサーバが fork.2 になったことを `ps` で確認）。ADR-0047・`security.md` の「配置まで穴が残る」を更新 |

## 終了結果

### 採用したもの

- 「CI が通った変更だけを 1 コマンドで取り込む」方式と bundle マージ。現在は `tachy` v2 の `pr` / `bundle land` が担う（[ai-pr-pipeline](../../../home/dot_agents/skills/ai-pr-pipeline/SKILL.md)）。

### 撤回・見送ったもの

| 項目 | いつ | 理由 |
| --- | --- | --- |
| `issues` コマンドと定期タスク | 2026-12-20 | Issue の消化は T3 のスレッドで行う（ADR-0047 §4） |
| `gitea_flow.py`・`flow_*.py` | 2026-12-23 | `tachy` v2 へ統一した（[ADR-0048](../../adr/0048-tachy-v2-tiered-pipeline.md)） |

### 反映先

- 仕様・手順: [ai-pr-pipeline](../../../home/dot_agents/skills/ai-pr-pipeline/SKILL.md)・[use-cases](../../../home/dot_agents/skills/ai-pr-pipeline/references/use-cases.md)
- 決定: [ADR-0047](../../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md)・[ADR-0048](../../adr/0048-tachy-v2-tiered-pipeline.md)
- 観測: [CI 待機対象の実測](../../research/agents/ci-wait-target-measurement-2026-12.md)

### 残件の仕分け

2027-01-02 に、「実施計画」「現在地」「未解決点」「次の調査・実験」と旧「要約」に残っていた項目を仕分けた。いずれも**今回の仕分けで新たに確認した実機動作はない**。
旧索引の「ADR-0047 の Accepted と未決 Q3〜Q7 が未承認」は古い記述で、2026-12-20 に Accepted 済み（Q7 は ADR-0048 が改定）。

#### CHG-0069 へ移管

| 残件 | 移管先 |
| --- | --- |
| 会社の機の確認（`chezmoi init` の `pushguard_allow`、`pre-push` の push 先ガード、T3 経由の PR 作成。利用者が会社側のリポジトリで行い、この `dotfiles` へは提出しない） | [CHG-0069](../0069-tachy-v2.md#未解決点) の会社 PC 実機確認に統合 |

#### 旧実装廃止により不要

| 残件 | 理由 |
| --- | --- |
| 着地コマンドの改名（名前に Gitea が残る） | `tachy` への統一（ADR-0048）で解消 |
| 旧スキル説明文の 3 モデル目の発火測定と実スレッド観測 | 説明文を `tachy` v2 向けに書き換え、測定対象が無い（新しい説明文の発火は未測定） |

#### 別途確認

活動中の案件では追わない未確認事項。右の条件が来たときに確認し直す。コードの記述は 2027-01-02 に `tachy` を読んで確かめたもので、実機の再測定はしていない。

| 残件 | 再開条件・現状 |
| --- | --- |
| Gitea の squash マージのコミット本文が空（`tachy` の `merge_pinned` も本文を渡さない）。GitHub の squash 本文に PR の本文が入るかも未確認 | 履歴の本文が要るとき |
| `--fix` の python-pip が `pip install .` を生成する（`tachy/onboard.py` に残る） | 利用者が不便を感じたとき |
| `--fix` 後の再実行で PR の題が CI コミットの件名になる | 再実行で起きたとき（`tachy` での再現は未確認） |
| 生成 CI の python-uv・go・rust の実動作 | 各言語の道具がある Runner で `pr --fix` を通す |
| Runner の matrix job のチェック名と docker / host モード、本番 Gitea で保護した `main` への直 push 拒否 | NAS の使い捨て repo で確かめる |
| reusable workflow・`workflow_run`・再実行・同一 HEAD の cancel での待機 | 使い捨て repo で観測する |
| `on:` 読み取りと状態ファイルをやめ、実発行名で保護を張る案（`tachy/workflow.py` と `tachy/protect.py` に両方残る） | 読み取りの保守が負担になったとき |
| 囲い（`pib`）の中での認証 | 囲いを有効にした環境で `tachy doctor` を実行する |
| Gitea の `watch_pull_request`・`pull_request_read`（別環境の親の監視では自動起床しなかった。[CHG-0069](../0069-tachy-v2.md#重要な更新) の 2026-12-29） | 同じ環境の Gitea プロジェクトから実行する |
| T3 が注入する指示とスキル入口の優先関係、権限確認の件数 | 別 repo のスレッドで観測し、`friction_scan.py --approvals` で測る |
| `retro-slam` の第 3 波の完走（記録なし）と、赤の子・5 件超の波・GitHub の repo・C/C++ と uv の Runner | 完走の記録が得られたとき、または利用者が実際に依頼したとき |
| bundle の GitHub 実機、E2E への追加（`gitea_flow_e2e_runner.py` に無い）、単位決めと締めの実運用、赤の bundle の復旧、再利用した bundle PR の本文の実反映、bundle マージによる Issue の実閉鎖 | bundle を使うとき |
| T3 の Issue 消化の GitHub での一巡、Full access 未満の子、5 件超の分配、同一ファイルの順次起動 | 使い捨ての GitHub repo を用意できたとき |
| POSIX の権限警告を Windows で出さないことの確認 | Windows の CI か実機で認証まわりを触るとき |
