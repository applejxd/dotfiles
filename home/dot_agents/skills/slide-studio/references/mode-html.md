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

`deck.json` は構成検査済みの `deck-plan.json` から結論と根拠を移した描画専用の JSON。
`slides[].title` には原則として `deck-plan.json` の `claim` を入れる。HTML の出力ファイルは新規、`--out-dir` は新規または空のディレクトリにする。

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
| `paragraph` | `text`（文字列）、任意の `role: "caption"`（指定時は 16px・`muted` 色の出典/注記スタイル） |
| `bullets` | `items`（文字列の配列。圧縮して 3〜5 項目を目安） |
| `table` | `headers`、列数を揃えた `rows`、任意の `caption`、`numeric_columns`（数値列の添字配列）、`highlight_row`（行添字）。添字は 0 起点 |
| `bar_chart` | `label` と `items`（`label`, `value` は非負数、任意の `highlight` は最大 1 件）。0 基点・値を直接表示 |
| `svg` | インラインベクター図解。`svg`（`viewBox` 必須。許可要素は `svg, g, rect, circle, ellipse, line, polyline, polygon, path, text, tspan, defs, marker, title, desc`。コメント/CDATA/PI/DOCTYPE・`<script>`・`on*`・`href`・`filter`・グラデ・外部 `url(...)` を禁止し、検証済み XML を再直列化して埋め込む）と任意の `label`。色はテーマ CSS 変数（`var(--main)`, `var(--mainSoft)`, `var(--accentFill)` 等）を使う |
| `kpi` | `label` と `value`（文字列または数値、数値と単位はまとめて記す） |
| `two_column` | 上記ブロックを並べた `left`, `right` 配列（列内の `two_column` は不可） |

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

DOM 検査はスクリーン描画を対象とする。テーマのテキスト色は静的検査で確認し、出典、最小サイズの妥当性、装飾の意味、最終印刷見えは目視で確認する。
全ページ PNG の一覧と原寸を別チェックリストで最大 2〜3 周見直し、修正後は空の出力先で再実行する。
