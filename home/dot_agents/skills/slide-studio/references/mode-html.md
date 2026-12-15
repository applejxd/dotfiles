# HTML モード：単一 HTML と配布用 PDF

## 作成するもの

1 スライドは `.slide` の `<section>` 1 枚。CSS・キーボード操作・棒グラフの SVG をインラインにし、外部 CDN なしで開ける。
画像化した HTML を PDF に貼るのではなく、Chromium の印刷機能で文字や SVG をベクター PDF にする。使用フォントは開く環境に必要（HTML に同梱しない）。

| 比率 | ブラウザの CSS px | PDF のページ寸法 | 確認 PNG（既定 DPR 2） |
| --- | --- | --- | --- |
| `16:9` | 1280 × 720 | 960 × 540 pt | 2560 × 1440 |
| `4:3` | 960 × 720 | 720 × 540 pt | 1920 × 1440 |

## 実行

前提は Python 3、Node.js 20 以上、`pdfinfo`（Poppler、PDF 書き出し時）、日本語フォントの Regular / Bold（例：Noto Sans CJK JP）。
リポジトリルートで次を実行する。独立配置では `skill` とキャッシュのパスを調整する。

```sh
skill="$PWD/skills/slide-studio"
export PLAYWRIGHT_BROWSERS_PATH="$PWD/.tmp/browsers/slide-studio"
(cd "$skill" && npm install && ./node_modules/.bin/playwright-core install --only-shell chromium)
python3 "$skill/scripts/validate_plan.py" deck-plan.json --json
python3 "$skill/scripts/build_html_deck.py" deck.json --output deck.html
node "$skill/scripts/render_html_deck.mjs" deck.html --out-dir rendered --aspect 16:9 --json
```

`deck.json` は描画用だけでも、計画項目を同居させた単一正本でもよい。単一正本は `validate_plan.py deck.json --json` で直接検査でき、HTML は `notes` と `pptx_overrides` を表示・埋め込みしない（`meta.show_page_numbers: true` 指定時は上端に `P01` 等の頁番号を表示）。`slides[].title` には原則として短い主張を入れる。出力 HTML は新規、`--out-dir` は新規または空のディレクトリにする。

```json
{
  "meta": {"title":"窓口の待ち時間", "language":"ja", "theme":"formal", "aspect_ratio":"16:9"},
  "slides": [{
    "id":"wait", "title":"午後は待ち時間が短い",
    "blocks":[
      {"type":"paragraph", "text":"同じ窓口で時間帯ごとに測定しました。"},
      {"type":"bar_chart", "label":"図 1　待ち時間（分）", "items":[
        {"label":"午前", "value":18}, {"label":"午後", "value":12, "highlight":true}
      ]}
    ]
  }]
}
```

| ブロックの `type` | フィールド |
| --- | --- |
| `paragraph` | `text`（文字列）、任意の `role: "caption"`（指定時は 18px・`muted` 色の出典/注記スタイル） |
| `bullets` | `items`（文字列の配列。圧縮して 3〜5 項目を目安） |
| `table` | `headers`、列数を揃えた `rows`、任意の `caption`、`numeric_columns`（数値列の添字配列）、`highlight_row`（行添字）。添字は 0 起点。本文が 5 行以上なら上下余白と文字を少し詰める |
| `compare` | `columns` 2〜3 列。各列は `title`、`items`（1〜5 件）、任意の `label`、`highlight`。上端線と 1px の列間線のみ、外枠・背景面なし |
| `flow` | `steps` 2〜5 段。各段は `title`、`items`（1〜4 件）、任意の `step`（既定 `01`, `02`…）、`highlight`。上端線と段間の矢印のみ |
| `stat_hero` | `stats` 1〜3 件（`value`、分母や条件を示す `label`、任意の `highlight`）。任意の `items`（1〜4 件）または `summary`。外枠なしで数値を大きく示す |
| `bar_chart` | `label` と `items`（`label`, `value` は非負数、任意の `highlight` は最大 1 件）。0 基点・値を直接表示 |
| `svg` | インラインベクター図解（空間配置・包含・矢印遷移が本質である図のみ。棒グラフ・表・箇条書きの代替として箱 `svg` を使わない）。`svg`（`viewBox` 必須。許可要素は `svg, g, rect, circle, ellipse, line, polyline, polygon, path, text, tspan, defs, marker, title, desc`。コメント/CDATA/PI/DOCTYPE・`<script>`・`on*`・`href`・`filter`・グラデ・外部 `url(...)` を禁止し、検証済み XML を再直列化して埋め込む）と任意の `label`。色はテーマ CSS 変数（`var(--main)`, `var(--mainSoft)`, `var(--accentFill)` 等）を使い、引用・注記を除く `<text>` は実表示 `16px` 以上（`16:9` 基準）・箱 `<rect>` からの文字あふれ 0 件とする |
| `kpi` | `label` と `value`（文字列または数値）、任意の `boxless: true` |
| `two_column` | 上記ブロックを並べた `left`, `right` 配列（列内の `two_column` は不可）。任意の `boxless: true` で淡面・外枠と列内 KPI の面を除く |

`compare` / `flow` / `stat_hero` は任意の `caption` を持てる。スライド全体で強調（`highlight` / `highlight_row`）は高々 1 箇所とし、同じ視覚署名（`compare`/`flow` の `open_columns`、`svg` の `diagram` 等）の 3 枚連続は既定でリズム警告（`validate_plan.py --strict` 指定時は FAIL）とする。物理的な収まりと実表示最小字級は DOM 検査と PDF/PNG 出力で検証する。

各スライドの `id` は一意。`kind` は `"content"`（既定）または `"title"`（専用表紙レイアウト）。`kind: "title"` では `title` に加え任意の `eyebrow`、`subtitle`、`meta_items`（文字列配列）を指定でき、`blocks` は指定不可。
`meta.theme` は [テーマ正本](../assets/themes.json) の 3 種のみ。`aspect_ratio` は `16:9` または `4:3`。`language` には `ja` などの言語タグを使う。
素の HTML や任意の CSS は貼り込まず、構造化ブロックを使う（図解のみ上記ホワイトリスト検証を通したインライン `svg` ブロックを許可）。表の単位はヘッダーに置き、`0.33 s` のように NBSP で結ぶと数値と単位が割れない。

ブラウザで開き、→ / Space で次へ、← で前へ、Home / End で先頭 / 末尾へ移る。印刷には操作ヒントを出さない。

## 生成結果を検査する

- CLI は 1 ブラウザで DOM・CDP フォント検査、`deck.pdf`、`slide-01.png` 以降、`report.json` まで実行する。標準出力は JSON、終了 0 は FAIL なし、1 は違反または実行失敗。
- `--aspect` を省略すると生成 HTML の比率から決める。`--dpr` は PNG の倍率のみ（既定 2）、`--skip-pdf` では PDF とページ数検査を省く。納品用 PDF では指定しない。
- `--cdp-url ws://…` は起動済み Chromium に接続する任意経路（現時点では自動テスト未検証）。接続先から入力 HTML を同じローカルパスで読める必要がある。通常はローカル Headless Shell を使う。
- `overflow` / `outside-slide`: 矩形をスライド内に収める。FIX は超過文字の圧縮・ページ分割・カラム構成見直し。
- `overlap` / `footer-safety-band`: 報告の `slide` / `target` を見て配置を修正し、下端 48px をクリアに保つ。
- 色・装飾違反（暗色、クリーム地、影、グラデーション、細い装飾線など）は、ベース CSS とテーマの構造で置き換える。
- `japanese-font` / `japanese-glyph`: `fonts` に記録した実描画ファミリを確認。和文対応フォントおよび必要なウェイトを整備して同じ環境で再実行する。必要な固有名詞を無断で置換しない。
- `pdf-pages` / `pdf-size`: `.slide` と PDF が 1 対 1 であること、`@page` 寸法・末尾の改ページが一致していることを確認する。
- 空きの警告は FAIL ではない。文字を足さず、一覧のリズムや図表の大きさで調整する。

- `svg-small-text`: SVG の可視 `<text>` の計算済み字級が 15.5px 未満。出典・注記には `data-role="caption"` / `source` / `note` を付ける。通常のラベルは 16px 以上を目安にする。
- `svg-box-overflow`: SVG の可視 `<text>` が、その中心を含む最小の背景 `<rect>`（30×22px 以上）の左右 6px・上下 5px を超えてはみ出す。
- `svg-cramped-marker`: `marker-start` / `marker-end` を持つ `<line>` / `<path>` / `<polyline>` の実長がマーカー幅合計より短く矢印が潰れている。線長を広げるか `markerWidth` を調整する（`marker-mid` や図形マーカーは対象外）。
- `tabbar-wrap`: タブ帯の段落ち、またはタブラベルの折り返し。ラベルを短く保つ。

小見出し（`h1`, `h3`, `.title-sub`）は `text-wrap: balance` で揃え、本文スライド見出し（`h2`）は全幅で自然に折り返す。投影向けの基準字級（本文 26px・表/比較/手順 24px・注記 18px）を採用しているため、旧字級でギリギリ収まっていた過去デッキを再ビルドする場合は溢れの再確認を行う。1〜2 文字の孤立改行や内容の伝わり方は全ページ PNG の一覧・原寸目視および独立監査で確認し、修正後は空の出力先で再実行する。
1 頁ずつ実寸・話者ノート・タグ付き指摘・Before/After 比較で確認する場合は `python3 "$skill/scripts/review_server.py" --deck deck.json --rendered rendered --state-dir .tmp/review` を使う（HTML だけでなく Typst / PPTX のレンダリング PNG ディレクトリにもそのまま使える）。`--summary` で指摘要約のみ取得、リバースプロキシ経由時は `--allow-origin https://host:port` を明示指定する。画面で引き継ぎを確定すると stdout に `REVIEW_HANDOFF #<seq> <path>` が出る（`bg_run` の `wake_on="REVIEW_READY|REVIEW_HANDOFF"` で自動再開可能。休止後の復帰には任意の `--webhook-url-file` で `https://` または loopback `http://` へ JSON 要約を POST できる）。
