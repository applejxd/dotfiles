---
name: video-studio
description: "研究論文・OSS・プロダクト・設計ドキュメントから、無音でも字幕と映像だけで意味が通り、音声付きならフレーム同期する 1〜5 分の日本語動画を作る。『プロダクトデモ動画』『機能紹介動画』『ローンチ動画』『コンセプトムービー』『学会動画』『論文解説動画』『図解解説動画』で使う。静止スライド・PowerPoint は slide-studio。全文翻訳、公開・投稿、英語ナレーションには使わない。"
---

# video-studio

**無音再生でも、字幕と視覚演出だけで意味が 100% 通る**ように作る。音ありでは 48 kHz のローカル TTS と字幕が 30fps CFR でフレーム同期する。
BGM ビート同期は追わない。既存の手続き型 `--sfx` は任意。

事実の正確さ、視認性の算数、ズームの鮮明さ、物理隔離、決定論シークは **Hard Floor**。
機械で確かめられる境界はツールで守り、事実と実画の鮮明さは原典・静止画・実物で照合する。
構成、UI の器、空間・シェーダ表現は **Open Ceiling**。固定テンプレートで縛らず、伝達課題に合わせて組み立てる。
`slide-studio` の計画・テンプレート・依存とは独立している。

## 契約

- 作業先は `${VIDEO_STUDIO_HOME:-${CONF_VIDEO_HOME:-$HOME/.video-studio}}/<slug>/` (`<slug>` は短い kebab-case)。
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
`libass` がなければ `auto` で焼き込みを省略できるが、無音で意味が通る納品条件は変えない。
DRAFT 表示・末尾クレジットは `drawtext` でも描ける。
ブラウザは `--browser-path` → `PUPPETEER_EXECUTABLE_PATH` → リポジトリ、スキルの `.tmp/browsers/video-studio`
→ リポジトリ、スキルの旧 `.tmp/browsers/conference-video` → Playwright 共通キャッシュ。明示パスが不正なら次を探さない。
Chrome for Testing の自動導入、GSAP、外部 CDN、テレメトリを使わない。実描画のブラウザは
必ず `chrome-headless-shell`。権限や隔離の失敗を回避するため別のブラウザやクラウド TTS に切り替えない。

## 1. 取材・脱アンカリング・構成案

1. [構成の指針](references/storyline.md) を読み、README、論文、渡された動画を読む。SDD の `docs/` が
   あれば索引から `spec`・`adr`・`research`・`change` をたどり、事実・判断・実測・未確定事項を区別する。
2. 資料から分かることは既定値を示して確認だけする。聴衆、尺、主張、未公開事項、素材の許可、話者と読みを
   **1 回 4 問まで、推奨を先頭にした選択肢つき**で尋ねる。質問できなければ質問を返して止まる。
   [取材メモ](assets/brief.template.md) を `brief.md` に写し、回答と判断を残す。
3. **脱アンカリング（De-anchoring）**: 具体案（「画面をスクロールで見せて」など）や生キャプチャを上限にせず、
   「誰に、何の変化・価値を伝えるか」へ戻す。角度の異なる **3 つの演出コンセプト**を提示し、
   各案の主役・伝達の仕組み・リスク、採用理由、構成と尺、原典・素材の候補を `brief.md` に残す。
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

## 2. 核心 1 シーンの先行試作（Lookdev）と台本

`plan` 通過後、全編を描く前に、最小の `SPEC.md`（§3）と隔離環境（§4）を用意して一番の見せ場だけを **5〜10 秒** 試作する。
視線の行き先、文字サイズ・ズーム鮮明度、動きの強度と読み終えるまでの静止時間を、無音の実物で見てもらう。
描画は隔離内で行い、試作のパス・反応・全編に反映する変更を `brief.md` と `SPEC.md` に残す。
Lookdev はフィードバックの工程であり、承認項目やロックを増やさない。

`narration.txt` は `subtitles:` の下に `- ` で 1 行 1 文（任意で `- [#<cue_id>] 本文` とインライン読み `{表記|よみ}` を使える）。
`speech.derive_cue()` が表示用字幕（`subtitle`）と TTS 入力（`spoken`）を 1 箇所から単一導出する。
字幕と画面の変化を同じ順にし、数値の出典は行番号と一緒に別メモへ。音声のために字幕の正式名称を読み仮名へ変えない。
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

- **Hard Floor**: 通常文字は 24px 以上（主役 64px・主要ラベル 40px 以上目安）。字幕帯 `y >= 900px` を空け、
  数式なしは光学中心 `y = 475px`、数式ありは図 `y = 48..680px`＋枠なしローカル KaTeX 1 式 `y = 700..880px`。
  書体を OFL サンセリフで揃え、読解面は 2D 正対・静止中にスナップ。紫×シアン発光と HTML/JS での手書き字幕は禁止。
  画面の動きは発話開始＋固定の実時間（秒）＋静止ホールドで決め、ビート総尺の割合で伸縮させない。
- **Open Ceiling**: 3 領域を横断してよい。① コンセプト・ステージ（Canvas / Three.js / GLSL で時間から描く）、
  ② 動画用 UI 再構築デモ（`[data-ui-replica]`）、③ 図解・数式解説（SVG / HTML / KaTeX）。
  UI は実際の文言・値・挙動を照合し、必要な操作だけを大きく再構築する。ズームと等幅の例外は有界 UI に限る。
  実動画を使うなら取得済みのローカル素材を使い、映っている間は読める出典を隣に出す。
- [`primitives.js`](assets/styles/primitives.js) / [`primitives.css`](assets/styles/primitives.css) は任意の低レベル部品。
  固定秒の減衰移動、読解ホールド、カメラ・スクロール・カーソル、強調と光学仕上げに使い、構図をコピーしない。
- 1920×1080 / 30fps。ルートに `data-composition-id`、`data-no-timeline`、`data-width` / `data-height`、
  `data-start="0"`、`data-duration` を指定。`hf-seek` の `event.detail.time` だけから画を再計算する。
  タイマー・時計・乱数・外部通信に頼らない。ローカル素材・モジュールは作業フォルダにそろえる。
- `composition.html` の連続空間、カメラ移動、前後の形・色・運動を引き継ぐマッチカットを基本にする。
  シーンを分けるなら意味の大きな章や実動画の挿入など、分割に利点がある単位だけ。`data-scene="intro" data-lines="1-2"` の
  ように対応づける（単一シーンなら全行）。独立 `scenes/*.html` はファイル名の昇順で結合し、各ルートに `data-lines` を書く。
  範囲は 1 始まり、連続で重複なし。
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
- DRAFT を頭から無音で見て、字幕と画の順序だけで各主張と操作結果が伝わるか確認する。
  **全ビートから 8 枚以上**のコンタクトシートで、視線、静止時のズーム鮮明度、数式、クレジット・フレーム境界を目視 QA する。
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

回帰検証は `mise run test:video-studio` (標準ライブラリの Python、Node 組み込みテスト、実 ffmpeg、
Headless Shell 導入環境で実描画)。評価ケースは `evals/`。単体試験と、実モデル・聴き取りを含む品質評価を分けて報告する。
