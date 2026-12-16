# 動画専用のコンポジション文法

[ひな形](../assets/SPEC.template.md) から作業フォルダ直下に `SPEC.md` を作る。`LOOK:` に解像度、fps、テーマの HEX、線幅・余白 `px`、
影・発光とカメラ移動量・倍率を記録し、`BANNED:` にその作品で禁止する表現を書く。
[5 テーマ](../assets/styles/themes.json) の `DESIGN.md` / `tokens.css` / `motion.js` / `stage.html` は参照用。既定は `editorial-paper`、`obsidian-cinema` は明示 opt-in。

## Hard Floor — 画面に出す事実、読める画、再現できる時間

- **無音でも追える。** 初見で主役の変化を追えるよう一度に見せる情報を絞り、視覚と字幕だけで結論まで伝える。数値・文言・操作結果を原典に結び付け、比喩や再構築を実録画と取り違えさせない。
- **1920×1080 の実効サイズで測る。** 通常文字は 24px 以上。Hero（64px 以上）と主要 Label（40px 以上）を出発点にし、はみ出すなら縮めず情報を減らすかビートを分ける。
  クレジット・`sr-only`・KaTeX は linter の例外だが、クレジットは画面上で読めることを確認する。
- **光学中心と書体を揃える。** `--caption-top: 900px` より下は字幕用。数式なしは `y = 60..890px`、光学中心 `y = 475px`。
  数式ありのみ図 `y = 48..680px` と式 `y = 700..880px`。式はローカル KaTeX で枠なし・同時に 1 式、待機スロットは `opacity: 0`。
  通常の書体は `"Lato", "Noto Sans CJK JP", sans-serif`、ウェイト `500〜600`、数値は `tabular-nums`。明朝・未導入書体・ウェイト `800` 以上は使わない。
  ASS 字幕はテーマの `ink` と `bg`、`Bold=0, Shadow=0`、文節優先折返し。HTML/JS で二重に作らない。
- **絶対時刻で描く。** `data-no-timeline` と `hf-seek` の `event.detail.time` から再計算する。ビートの境界は `timestamps.json` の `[start_frame,end_frame)`。
  発話や操作の開始から固定秒数で移動し、読解中は静止する。区間尺割合、タイマー、時計、`Math.random`、GSAP、外部 CDN・通信を使わない。
  linter は静的検査であり、MP4 描画と TTS の外部通信は `produce` の物理隔離で遮断する。紫×シアン発光は禁止、ライトテーマでネオンは使わない。

### 動画用 UI の境界とボケないズーム

- アプリをそのまま縮小せず、価値が分かる最少の操作と結果を、**ステージの一部**の `[data-ui-replica]` に原典どおり組み直す。
  `html` / `body` / `main` / `canvas` / `svg`、`#root` / `#stage` / `.stage`、コンポジションやシーンのルートにはこの属性を付けない（ただし静的検査は宣言属性を見るため、実際の画面占有率や実ズーム挙動は Lookdev と無音目視 QA で確かめる）。
- ナビ・リスト・複数カードは有界 UI だけ。各リストの直接の `<li>` は 6 個まで、テキストブロックは 120 文字まで（`pre` / `code` は 180 文字まで）。`.math-card` / `.kpi-grid` / `.card-grid` と `header#hud` は内外とも禁止。
  等幅はレプリカ内の `code`, `pre`, `kbd`, `samp`, `.vs-ui-code`, `[data-ui-code]` に限る。CSS も `[data-ui-replica]` で始まる対象規則に閉じる。
- `実効 px = 素の文字 px × 配置倍率 × カメラズーム`。たとえば倍率 1 の 18px × 2 = 36px。配置倍率が 0.6 なら 21.6px に落ちるため、レイアウトから直す。
  linter の例外は `data-camera-zoom` で有限の `1 < Z <= 4` を宣言した有界 UI 内の **素で 16px 以上かつ `px × Z >= 24`**。読ませる間の最小倍率を宣言する。
  CSS は `[data-ui-replica][data-camera-zoom] .control` などに閉じる。倍率がセレクタに明記されないときは、該当レプリカの最小宣言値を使う。グローバル規則の小文字は不可。
- 読解面を 2D 正対に保ち、CSS `zoom` または高解像度で組んだ論理サイズを使う。低解像度の面を `transform: scale` だけで拡大しない。
  `measureStageBox` で transform 前の矩形を測り、`planCameraKeyframes` / `applyCrispCamera` で追い、静止中の位置と倍率をスナップする。静止画を原寸で見て文字を確認する。

## Open Ceiling — 3 領域を横断して演出する

| 領域 | 選択の手掛かり |
| --- | --- |
| コンセプト・ステージ | Three.js / Canvas / GLSL の SDF などで、変化や空間関係を見せる。`hash01` / `hashVec3` で要素 ID と配置を固定し、シェーダ uniform は `hf-seek` の秒から毎回代入する。桁の違うスケールは `logLerp` でつなぐ。 |
| 動画用 UI 再構築デモ | 操作箇所だけ残し、`smoothScrollOffset` で減衰スクロール、`computeCursorState` と `drawCursorAndRipple` で移動とクリックを同期する。高 DPI の実画面は必要なところだけ併用する。 |
| 図解・数式解説 | 比較や因果が主役。SVG・Canvas・実動画・数式を適宜混ぜ、同じ関係を説明する図と式をむやみに重ねない。 |

[`primitives.js`](../assets/styles/primitives.js)（`theme-runtime.js` からも参照可）と [`primitives.css`](../assets/styles/primitives.css) は任意の部品。
`at` 順のカメラ・スクロール・カーソルの最初の点を初期状態とし、次の点の `at` でそこへの固定秒の移動を始める。移動を重ねずホールドを取る。
`holdThenMove` で視線を置いてから動かす。強調は **ソリッド枠 `.vs-focus-ring`**（ぼかし 0px）と **左からのマーカー `.vs-marker-wipe`**（`--vs-marker-progress`）を使い分け、必要なら周囲を `.vs-dim` で落とす。
`drawOpticalFinish` の決定論ディザと周辺減光は控えめに、`portalTransition` は視線が次の空間へ続く場合に使う。

ビートの切り替えは位置・形・色・運動方向のどれかを引き継ぐ **マッチカット** または連続カメラを基本にする。
3 領域を 1 本の動画で組み合わせるときは、ブツ切りの暗転ではなく次の接続を優先する。
- **コンセプト空間 → 省ノイズ UI デモ**: 空間ダイブの中心コアや収束フレーム `(cx, cy)` をそのまま `portalTransition` の開口中心にして UI シェルを展開する。暗色オープニング（`obsidian-cinema`）から明色本編（`editorial-paper` 等）へ切り替える場合は、`lint_composition.mjs` に `--allow-dark-theme` を渡し、`timestamps.json` の暗色区間キューに `"theme": "obsidian-cinema"` を付けて ASS 字幕のコントラストも同期させる。
- **省ノイズ UI デモ → 動きあり図解・数式解説**: 拡大中の注目カードから `1.0x` へ引き戻しつつ、着目した指標やノードの位置・色を引き継いで状態遷移フロー・比較グラフ・枠なし KaTeX 数式（`y = 700..880px`）を固定秒イージングで展開する。
プリミティブも 5 テーマの状態遷移フローも完成テンプレートではない。核心 1 シーンで無音の伝わり方を確かめ、作品ごとに構図・器・遷移を選ぶ。
