---
name: conference-video
description: "研究のリポジトリや論文から、3〜5 分の学会発表風の日本語解説動画を作る。動機・手法を HyperFrames の動画で見せ、結果は論文の数値と録画済みの実動作、音声はオフラインの AivisSpeech / VOICEVOX 互換 ENGINE を使う。『学会動画を作って』『論文解説動画』『この研究の紹介動画』で使う。静止スライド・PowerPoint、数学の定理だけの解説、全文翻訳、公開・投稿、英語ナレーションには使わない。"
---

# conference-video

研究を、**動くスライドではなく動画**で説明する。取材 → 構成案の承認 → 台本・映像設計 →
DRAFT を見ながら修正 → 最終版 → 公開前チェック → 最終動画の承認。
`slide-studio` の計画・テンプレート・依存とは独立している。

## 契約

- 作業先は `${CONF_VIDEO_HOME:-$HOME/.conference-video}/<slug>/` (`<slug>` は短い kebab-case)。
  利用者のリポジトリは読むだけ。既存の成果物は許可なしに上書き・削除しない。
  `SKILL_DIR` はこの `SKILL.md` のあるフォルダ。確認を頼むファイルは **絶対パス**で伝える。
- 正本は `brief.md`、`narration.txt`、`SPEC.md`、`composition.html`、任意の `scenes/*.html`、
  素材・辞書・指摘・承認。成果物は `voiceover.wav`、`timestamps.json`、`draft.mp4`、`video.mp4`、
  `description.txt`、利用可能なら `subtitles.ass`。`build.json` はツールが `state_store` 経由で書く。
- 数値や実動作は捏造しない。論文の節・図・表、実装のパスと行、利用者の録画など原典をメモする。
  結果が足りなければ提供を求める。生成画像を実写として扱わない。
- **承認は `plan` (構成案・着手の許可) と `video` (最終動画) の 2 点だけ**。確認サーバで取り、
  会話・質問ツールで代行しない。台本・読み・素材・下書きは見る・直す作業状態で、承認項目ではない。
- 第三者素材は [出典ポリシー](references/attribution.md) に従い、画面・説明文・台帳の 3 か所に出典を残す。
  TTS はロック済み商用可モデルと話者条件を検査し、末尾と説明文にクレジットを入れる。

## 0. 3 フェーズは混ぜない

| フェーズ | すること | 外部通信 |
| --- | --- | --- |
| `setup` | Node 24+、ロック済み HyperFrames 0.10.40+、Playwright Chromium Headless Shell、ffmpeg/ffprobe、日本語フォント、TTS / worker イメージの準備 | 依存の取得だけ |
| `acquire` | 許可を確認した公開素材をローカルへ取得 | 認証なしの公開 HTTP(S) GET のみ。資料や台本を送らない |
| `produce` | モデル束縛を確認し、台本・素材・描画・仕上げをローカルで処理 | **外部通信 0 バイト**。ネットワークを物理隔離 |

```bash
python3 "$SKILL_DIR/scripts/pipeline.py" setup
python3 "$SKILL_DIR/scripts/preflight.py" --skip-tts
python3 "$SKILL_DIR/scripts/pipeline.py" acquire --public-url "$PUBLIC_ASSET_URL" --out "$WORK/assets/clip.mp4"
```

各フェーズ名の後に `--dry-run` を付ければ、起動・取得・制作をせず予定だけ表示する。
`preflight.py` は `loudnorm` / `sidechaincompress` / `aresample` を必須、`ass` を任意とする。
`libass` がなければ字幕は自動で省略できる。DRAFT 表示・末尾クレジットは `drawtext` でも描ける。
ブラウザは `--browser-path` → `PUPPETEER_EXECUTABLE_PATH` → リポジトリの `.tmp/browsers/conference-video`
→ スキルの同名キャッシュ → Playwright 共通キャッシュ。明示パスが不正なら次を探さない。
Chrome for Testing の自動導入、GSAP、外部 CDN、テレメトリを使わない。実描画のブラウザは
必ず `chrome-headless-shell`。権限や隔離の失敗を回避するため別のブラウザやクラウド TTS に切り替えない。

## 1. 取材・構成案・素材

1. [構成の指針](references/storyline.md) を読み、README、論文、渡された動画を読む。SDD の `docs/` が
   あれば索引から `spec`・`adr`・`research`・`change` をたどり、事実・判断・実測・未確定事項を区別する。
2. 資料から分かることは既定値を示して確認だけする。聴衆、尺、主張、未公開事項、素材の許可、話者と読みを
   **1 回 4 問まで、推奨を先頭にした選択肢つき**で尋ねる。質問できなければ質問を返して止まる。
   [取材メモ](assets/brief.template.md) を `brief.md` に写し、回答と判断を残す。
3. 冒頭 15〜25 秒で **全体の概要図**を出し、理論部でも同じ図を育てる。動機は応用の具体素材
   (実写・短い動画)、続けて課題 → 提案・理論 → 結果 (実動作と原典の数値) → まとめと出典。各部の尺、
   要点 1 行、使う素材と出典を `brief.md` に記録する。概要図の使用許可も聞く。使えなければ自作する。
4. 「構成案」タブで `plan` の承認を得る。下のゲートが通るまで台本を書かず、合成・描画・素材取得に進まない。
5. 公開素材の候補 (出典、ライセンス、使う場面) を確認し、`acquire` で取得する。利用者提供の非公開素材は
   ローカルのまま扱い、外部へ出さない。`assets_ledger.py init assets.json` と `add` / `set` で台帳を更新する。
   台帳には作者・取得日、引用なら書誌・図番号や秒範囲も記録。「確認済み」を優先し「仮」は最終版に使わない。

### 確認サーバと承認ゲート

```bash
python3 "$SKILL_DIR/scripts/review_server.py" --workdir "$WORK"
python3 "$SKILL_DIR/scripts/review_server.py" --workdir "$WORK" --summary
python3 "$SKILL_DIR/scripts/review_server.py" --workdir "$WORK" --summary --require plan
```

- サーバは 127.0.0.1 だけで待ち受け、`REVIEW_READY <URL>` を出す。この URL と作業先の絶対パスを伝える。
  同じフォルダは同じ URL。`--summary` が停止中なら起動し直す。別プロセスとポートがぶつかる場合は `--port`。
- 画面で handoff を確定すると stdout に `REVIEW_HANDOFF #<seq> <handoff.json>` が出る（`bg_run` の `wake_on="REVIEW_READY|REVIEW_HANDOFF"` で自動再開できる。休止後の復帰には任意の `--webhook-url-file` で外部 webhook 通知も可能）。
- 台本・読み・素材・動画・指摘のタブを使う。ファイル版と一緒に承認が記録されるため、`approvals.json` を
  直接書いたり `status` だけを見たりしない。構成案変更は「承認後に変更あり」、最終動画変更は「古い」。
- `--require plan` の終了コード 0 で着手。未承認・要修正・読めないときは理由を示して待つ。最終報告は
  `--require plan,video` が 0 の場合だけ。ハッシュや人の確認が古ければ、見直しと再承認を依頼する。

## 2. 台本と 48 kHz 同期

`narration.txt` は `subtitles:` の下に `- ` で 1 行 1 文（任意で `- [#<cue_id>] 本文` とインライン読み `{表記|よみ}` を使える）。
`speech.derive_cue()` が表示用字幕（`subtitle`）と TTS 入力（`spoken`）を 1 箇所から単一導出する。冒頭の 1〜2 行を概要図と同期し、
数値の出典は行番号と一緒に別メモへ。音声のために字幕の正式名称を読み仮名へ変えない。
数式は読み上げられる言い方にする。[台本の書き方](references/narration-style.md) と [読み辞書](references/yomi.md) を守る。

- 辞書は既定 < ユーザー共通 < 動画ごと。`yomi.py candidates` で英字の未登録語を候補にし、
  `yomi.py set` または「読み」タブで修正。JSON を手で編集しない。`readings.py` と `yomi.py audition` は
  隔離内で、行や語の試聴と確認に使える。候補は合成に使わず、最終版の前に解消する。
- `narration_check.py narration.txt --target-sec 240 --show-spoken` で尺と読み上げ文を確認する。
  下書きの間だけ `--allow-candidates` が使える。行キャッシュで変更のあった行を再合成する。
- `timestamps.json` の `start_frame` / `end_frame` は、48 kHz モノラル PCM の累積サンプル前方和から
  算出した 30fps CFR 境界。時間はフレームの半開区間で扱い、`duration_s` は報告用の実測尺として使う。
  行が変われば以後のビート境界も比較する。

## 3. 動画専用の文法・5 スタイルパック

[動画専用文法](references/composition-grammar.md) を読み、[SPEC ひな形](assets/SPEC.template.md) から
`SPEC.md` を作る。`LOOK:` に具体的な色 HEX と線幅・余白 `px`、fps・カメラ・グローの値、`BANNED:` に禁止事項を書く。
`assets/styles/<id>/` の `DESIGN.md` / `tokens.css` / `motion.js` / `stage.html` を 1 組で参照する。

| テーマ | 見せ方 |
| --- | --- |
| `editorial-paper` **(既定)** | 暖紙 `#F4F1EA`、墨、コバルトと朱。版ずれ、線と余白。グローなし |
| `blueprint` | 製図の紺 `#0D2B52`、方眼、プロッタの走査 |
| `swiss-signal` | スイス印刷、赤と黒、タイポグラフィの切り替え |
| `studio-light` | 明るいスタジオの立体感、ドリーと落ち影 |
| `obsidian-cinema` | 暗室の光学映像。必要な理由を SPEC に記録して `--theme obsidian-cinema --allow-dark-theme` を明示 |

- **視覚の 3 原則**（詳細は [動画専用文法](references/composition-grammar.md)）:
  1. **文は音声へ、画面は「無音 1 秒で動詞が伝わる」2 段だけ** — 文字は Hero（`>= 64px`）/ Label（`>= 40px`）のみ（出典・クレジット除外）。無音 1 秒で意味が通らない装飾点群や抽象波形・四隅メタ・軸注釈・長文スライドカード・2 カラム・上部 HUD は置かず、導入・コンセプト・状態変化ほど抽象映像を避けて **ピクトグラム的な具象シルエットの状態遷移**（機器・鍵・遮断→開錠・配信など）を積極的に選ぶ。表現は **実物素材・ピクトグラム的具象シルエット／トポロジー図・図ゼロの Hero 文字** の 3 択に絞る。
  2. **文字は縮めない。一律の棚を作らず光学中心で組む** — 下部字幕帯（`y >= 900px`）だけを確保し、数式なし（`calm`）は `y = 60..890px`（光学中心 `y = 475px`）全面を使う。数式あり（`math`）のみ図 `y = 48..680px`＋式 `y = 700..880px` で合成重心を揃える。収まらなければ縮めず段組み変更かビート分割。図と重複する数式は出さない。
  3. **紙・墨・声まで 1 系統（One Editorial Voice）** — 数式（KaTeX）以外は全テーマ共通の単一 OFL サンセリフ（`"Lato", "Noto Sans CJK JP", sans-serif`・ウェイト `500〜600`・数値揃え `tabular-nums`）で揃え、明朝・等幅・`800` 超の極太を混ぜない。`finish.py` の ASS 字幕も `--theme` 連動の `ink` 文字＋`bg` 紙色縁（`Bold=0`）＋文節優先折返しで一体化する。
- **動きと字幕**: 演出は **発話開始＋固定の実時間（秒）＋静止ホールド** を原則とし、ビート総尺割合（`segProgress` 等）で伸縮させない。HTML/JS 内に字幕を二重手書きしない（`lint_composition.mjs` が検出）。紫×シアン発光は禁止（ダーク opt-in でも解除しない）。
- Canvas 2D・SVG・HTML を使う。数式はローカル KaTeX で**枠なし・同時に 1 式**。待機スロットは `opacity: 0`。
  実動画は取得済みのローカルファイルを使い、映っている間は縮小しても読める出典を隣に出す。
- 1920×1080 / 30fps。ルートに `data-composition-id`、`data-no-timeline`、`data-width` / `data-height`、
  `data-start="0"`、`data-duration` を指定。`hf-seek` の `event.detail.time` だけから画を再計算する。
  タイマー・時計・乱数・外部通信に頼らない。ローカル素材・モジュールは作業フォルダにそろえる。
- `composition.html` 単独では `data-scene="intro" data-lines="1-2"` のようにシーンを順に並べ、シーク時に切り替える。
  単一シーンなら全行。独立した `scenes/*.html` はファイル名の昇順で結合し、各ルートの `data-lines` で台本に対応させる。
  シーン数と台本行数が等しければ `data-lines` を省いて各シーン 1 行にできる。範囲は 1 始まり、連続で重複なし。
  `data-duration` は単独ファイルなら全シーンの終点、独立シーンならその尺以上にする。切り出し範囲は合成後の CFR 境界から決める。
- 動的に選ぶローカル素材や CSV は、参照する HTML のスクリプトで `const DEPENDS = ["./data.csv", "./figures"];` と
  宣言する。`composition.html` の依存は全シーンで共有。独立シーンの指紋にはその HTML と参照素材が入る。

## 4. 隔離制作と下書き

ホストに検証済みイメージを用意し、`pipeline.py sandbox create`（または同等の `docker create`）で次の **起動前状態**を用意する。ダウンロードは `setup` で済ませる。
`sandbox create` は作業フォルダの書き込み権限・モデルライセンスロック・`docker inspect` 硬化検査を一括で強制し、失敗時は自動破棄する。`--tts-preset`（`voicevox-cpu` / `voicevox-gpu` / `aivisspeech-cpu` / `aivisspeech-gpu`）を使うとコンテナ内絶対パスをシェル引数に出さずに指定できる。状態確認は `sandbox status`、終了時は `sandbox stop`。

```bash
python3 "$SKILL_DIR/scripts/pipeline.py" sandbox create \
  --tts-preset aivisspeech-gpu --worker-image "$WORKER_IMAGE" --host-workdir "$WORK" \
  --model-file "$MODEL_FILE" --model-uuid "$MODEL_UUID" --model-license ACML-1.0 \
  --model-license-lock "$LOCK" --replace
```

- `tts`: `--network none --cap-drop ALL --user <非 root UID:GID>`、公開ポートなし。
  審査済みの実モデルを ENGINE のモデルディレクトリに **ファイル単位の読み取り専用 bind mount** で置く。
  ENGINE の `/speakers` とモデル API で、選択スタイルがそのモデルの UUID・ライセンスに結び付いている必要がある。
- `worker`: `--network container:tts --cap-drop ALL --user <非 root UID:GID>`、公開ポートなし。別名なら `container:<tts 名>`。
  `python3`、Node 依存、Headless Shell、ffmpeg とフォントを導入済みにする。`/skill` にスキル、`/work` にセッションを置き、
  コンテナを維持するプロセスを設定する。リポジトリと別の配置なら `--skill-dir` を指定し、ブラウザのパスをコンテナに設定する。
  コンテナには Docker ソケットやホストの通信プロキシをマウントしない。信頼済みローカルイメージでのみ実行する。
- ロックの `approved_models` には審査済みの実 UUID、実ファイルの SHA-256、`ACML-1.0` または `CC0-1.0` が必要。
  同梱 [ロック](assets/model-licenses.lock.json) は承認モデルを含まない。`ACML-NC`・未登録・条件不明な話者では制作しない。
  VOICEVOX 互換コマンドも同じ。既定の VOICEVOX 話者は商用モデルとして自動承認されない。

```bash
python3 "$SKILL_DIR/scripts/pipeline.py" produce --model-file "$MODEL_FILE" \
  --model-uuid "$MODEL_UUID" --model-license ACML-1.0 --model-license-lock "$LOCK" \
  --speaker "$STYLE_ID" --sfx --no-browser-gpu
```

`produce` は live `docker inspect` を起動前に検査し、ホスト実モデルをハッシュ・ロック照合する。
起動後に worker 内で NIC=`lo`・非ループバック経路なし・`CapEff=0`・非 root を確認し、ENGINE にループバック接続する。
API のスタイル束縛とコンテナ内モデルのハッシュが一致した場合だけ `build.py --isolated` に進む。

`build.py` は入力を全件確認 → 音声合成 → 任意の手続き型 SFX → リント → 指紋比較 → 描画 →
結合 → `finish.py --draft` → `diff_reel.py`（変更シーンおよび `open`/`proposed` 指摘区間だけを上下診断帯つきで繋いだ `diff_reel.mp4` と `diff_manifest.json` を自動生成）。
リント・描画失敗で前の下書きを壊さない。指紋は SPEC・共通 HTML・選択テーマ・
対象シーン・依存素材・該当タイムスタンプ行。`--full` で全描画、`--rerender <シーン名> ...` で指定画だけ強制する
(`--rerender` は隔離 worker 内でモデル情報を渡して `build.py` を直接実行する場合)。
字幕候補の確定を待たずに DRAFT を作り、利用者は確認サーバの **DRAFT 1 画面スタジオ**（sticky 動画・`draft.mp4`/`diff_reel.mp4` 切替・変更箇所ツアー・一時停止セリフのその場編集/分割/行追加/クイック辞書・「修正を確定」→ `handoff.json` ＋短文コピー）で反復する。`video.mp4` には触れない。
`review_sheet.py --notes` と `handoff.py --workdir "$WORK" --summary` で修正依頼を拾い、直した指摘は **`review_sheet.py --propose ID... --proposal "要約"`** で `proposed`（人間確認待ち）にする。CLI `--fix` は権限境界で拒否され、`fixed` 確定は確認画面の「直った ✓」からのみ行える。

## 5. QA・仕上げ・最終承認

- 最終版の前に指摘を修正し、読み候補を解消し、仮素材を差し替える。隔離 `produce --full` で最新の音声と映像を作る。
- **全ビートから 8 枚以上**のコンタクトシートで、視線、文字、数式の同時表示、クレジット・フレーム境界を目視 QA する。
  合成前の画は隔離 worker 内の `node "$SKILL_DIR/scripts/render_hyperframes.mjs" --dir "$WORK" --stills-at 0,0.5,2 --stills-dir "$WORK/qa"` で採る。
  独立シーンでは `--composition scenes/<name>.html` を指定。静止画キャプチャ経路は `page.route` で `file:` / `data:` 以外の要求をブロックし、
  MP4 本描画の外部遮断は `lint_composition.mjs`（静的禁止）と `produce` コンテナ物理隔離（`--network none` / `container:tts`）で担保する。
  仕上げ映像は `ffmpeg -ss` でフレームを取り、字幕・クレジットを再確認。`ffprobe` で尺、1920×1080、30fps CFR と音声を確認する。
- worker 内で `isolation_guard.py` を通し、**そのビルドの** `draft_silent.mp4` を `video_silent.mp4` として用いる。
  既存の最終入力・出力の置換は利用者が許可した場合だけ。DRAFT 表示入りの `draft.mp4` を公開しない。

```bash
python3 "$SKILL_DIR/scripts/isolation_guard.py" &&
  python3 "$SKILL_DIR/scripts/finish.py" --workdir "$WORK" --final --theme "${THEME:-editorial-paper}" \
  --credit "AivisSpeech: $SPEAKER_NAME (ACML-1.0)" --title "$TITLE" --assets assets.json --sfx sfx.wav
python3 "$SKILL_DIR/scripts/release_check.py" --workdir "$WORK"
```

`--sfx` / `--assets` は使った場合のみ指定。`finish` は -16 LUFS、任意 BGM のダッキング、
`sfx.wav` のミックス (既定ゲイン 0.35)、末尾のクレジットと説明文を作る。
字幕は `--subs-mode auto|ass|none`。`ass` 明示で libass がなければ停止、`none` でも末尾クレジットは残す。
`--credit` は `VOICEVOX:話者名` でも可。公開前の機械チェックに通らず `--final` が止まったら先に原因を直す。

「動画」タブで対象が `video.mp4` であることを確かめ、人が (1) 出典表示、(2) 権利者の条件、(3) 読みの聞き取り、
(4) 原典の数値を確認し、最終を承認する。リリース状態は `release_check.py` と `--summary --require plan,video` を使用。
利用者に最終ファイルの絶対パスと未検証事項を伝える。公開・投稿は行わない。

| 終了コード | v3 制作での扱い |
| --- | --- |
| `0` | 成功 |
| `1` | リント・描画・結合・検査の失敗。古い成果物で先へ進まない |
| `2` | 引数・入力・環境または承認前提の不備、ENGINE 接続不可 |
| `3` | 物理隔離違反。起動条件・NIC・経路・権限を確認し、迂回しない |
| `4` | ライセンスロック、実モデルまたは API 束縛の拒否。別モデルへ黙って切り替えない |

回帰検証は `mise run test:conference-video` (標準ライブラリの Python、Node 組み込みテスト、実 ffmpeg、
Headless Shell 導入環境で実描画)。評価ケースは `evals/`。単体試験と、実モデル・聴き取りを含む品質評価を分けて報告する。
