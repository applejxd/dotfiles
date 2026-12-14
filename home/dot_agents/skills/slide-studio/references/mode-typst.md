# Typst モード：数式・論証のある発表

厳密な数式や定理が主目的なら Typst `0.15.1` と Touying `0.8.0` を選ぶ。成果物は単一 `.typ`、ベクター PDF、ページ別 PNG。
生成ソースにテーマのトークンと組版テンプレートを含めるため、別のディレクトリに移動してもレンダラーでコンパイルできる。フォントと固定バージョンの Typst パッケージは別途必要。Beamer は対象外。

| 比率 | PDF のページ寸法 | 確認 PNG（既定 144 ppi） |
| --- | --- | --- |
| `16:9`（`16-9`） | 約 841.89 × 473.56 pt | 1684 × 947 px |
| `4:3`（`4-3`） | 約 793.70 × 595.28 pt | 1587 × 1191 px |

## 実行

前提は Python 3、`uv`、PDF 検査用の Poppler（`pdfinfo` と `pdftotext`）、日本語ゴシック体（`BIZ UDPGothic` または `Noto Sans CJK JP` 等）の Regular / Bold。
`typst==0.15.2` は Typst 本体 `0.15.1` を内蔵するため、グローバル CLI は不要。
リポジトリルートで次を実行する。キャッシュは作業ツリー内に置く。オフラインでは `TYPST_PACKAGE_CACHE_PATH` に事前取得済みのパッケージキャッシュ、`SLIDE_STUDIO_FONT_DIR` に共通フォントディレクトリ（既定 `.tmp/fonts/slide-studio`）を指定する。

```sh
skill="$PWD/skills/slide-studio"
export UV_CACHE_DIR="$PWD/.tmp/uv-cache"
export TYPST_PACKAGE_CACHE_PATH="$PWD/.tmp/typst-cache"
python3 "$skill/scripts/validate_plan.py" deck-plan.json --json
python3 "$skill/scripts/build_typst_deck.py" deck.json --output deck.typ
uv run --no-project --with typst==0.15.2 python3 "$skill/scripts/render_typst_deck.py" deck.typ --out-dir rendered --json
```

出力 `.typ` は新規ファイル、`--out-dir` は新規または空のディレクトリにする。既存の成果物は上書きしない。
レンダラーは自分で生成・確認した `.typ` ソースに使う。任意の手書き `.typ` の内容を静的検証するスクリプトではない。

本文候補は `BIZ UDPGothic` → `Noto Sans CJK JP` → `Hiragino Sans` → `Yu Gothic`（全 3 モード統一の `BIZ UDPGothic` を先頭）。Typst は使わない候補でも未導入なら警告するため、レンダラーが `typst.Fonts(font_paths=...)` で確認した Regular / Bold の両ウェイトがある書体だけを `sys.inputs` 経由で組版に渡す。候補がなければコンパイルは失敗する。警告を事後に除外する処理はしない。
数式は `("New Computer Modern Math", ..fonts)` とし、実行環境に実在する本文候補のみを数式内日本語フォールバックに使う（未導入フォントによる警告を防ぐ）。`cjk-spacer:0.2.1` を適用する。

## 描画入力

従来の描画用 `deck.json` と計画情報を含む単一正本の両方を読める。正本は `validate_plan.py` で直接検査でき、Typst 出力は `notes` と `pptx_overrides` を含まない。`slides[].title` には原則として短い主張を入れる。

```json
{
  "meta": {"title":"総和の導出", "language":"ja", "theme":"formal", "aspect_ratio":"16:9"},
  "slides": [{
    "id":"sum", "title":"総和を閉じた式で表せる", "section":"結果",
    "blocks":[
      {"type":"math", "body":"sum_(i=1)^n i = frac(n(n+1), 2)", "label":"eq-sum", "caption":"式 1　総和"},
      {"type":"theorem", "kind":"定理", "title":"等差数列の和", "body":"初項と末項の平均に項数を掛ける。"}
    ]
  }]
}
```

`meta.theme` は [テーマ正本](../assets/themes.json) の 3 種のみ。`language` には `ja` や `en-US` などの言語タグを使う。`subtitle` / `author` / `date` は任意のデッキ情報で、表紙は自動追加しない。
各スライドの `id` は一意。`kind` は `"content"`（既定）または `"title"`（専用表紙レイアウト。任意の `eyebrow`、`subtitle`、`meta_items` を指定可、`blocks` は指定不可）。`section` は任意。`technical` では `tabs`（文字列配列）で上端のタブ帯、`active_tab`（0 起点、既定 0）で選択タブを指定できる。タブ未指定時は `section` を使う。

| ブロックの `type` | フィールド |
| --- | --- |
| `paragraph` | `text`（文字列）、任意の `role: "caption"`（指定時は `#studio-caption` の 13.5pt・`muted` 色） |
| `bullets` | `items`（文字列配列、3〜5 項目を目安） |
| `table` | `headers`、列数を揃えた `rows`、任意の `caption`、`numeric_columns`（数値列添字配列）、`highlight_row`（行添字）。添字は 0 起点。本文が 5 行以上ならコンパクト表示 |
| `compare` | `columns` 2〜3 列（`title`、`items` 1〜5 件、任意の `label` / `highlight`）、任意の `caption` |
| `flow` | `steps` 2〜5 段（`title`、`items` 1〜4 件、任意の `step`〔既定 `01`, `02`…〕 / `highlight`）、任意の `caption` |
| `stat_hero` | `stats` 1〜3 件（`value`、分母や条件を示す `label`、任意の `highlight`）、任意の `items`（1〜4 件）または `summary`、任意の `caption` |
| `kpi` | `label`、`value`（文字列または数値）、任意の `boxless: true` |
| `bar_chart` | `label`、任意の `unit`、`items[{label, value, highlight}]`（0 基点・強調は最大 1 本・ベクター横棒グラフ） |
| `svg` | `svg`（ホワイトリスト検証済みインライン SVG。`var(--token)` は選択テーマ色へ自動解決）、任意の `label` / `caption` |
| `two_column` | `left`、`right`（ブロック配列。列内の `two_column` は不可）。任意の `boxless: true` で列内 KPI の面を除く |
| `math` | `body`（Typst 数式の中身。純粋な数学記号・識別子のみで書き、日本語の条件や変数定義は `caption` や下の箇条書きへ出す）、任意の `label`（指定時は右端に式番号 `(1)` を自動付与） / `caption` |
| `theorem` | `kind`（定理・補題など）、任意の `title`、`body`（文字列） |
| `code` | `body`（改行を含む文字列）、任意の `lang`（表示する言語名） |

`compare` / `flow` / `stat_hero` は塗り面のない横組み。スライド全体で強調は 1 箇所まで。

`math.body` は `$` の外枠を付けずに書き、式中の和文や予約語（`std`・`pdf` 等）を文字として出すときは `"日本語"`・`"std"` のように引用する。埋め込みコード、バッククォート（raw）、コメント、ファイル読み込み、Unicode エスケープは不可。
ほかの入力は文字列として扱い、生のマークアップを解釈しない。絵文字は使わない。数値の単位は表頭に置き、本文では `0.33 s` のように数値と単位を非分割にする。

## 機械検査とレビュー

- `config-common(breakable: false, clip: false, detect-overflow: auto)` と下余白 48 pt で、過密スライドを別ページに分裂させず溢れを検出する。`overflow` は `page` / `slide` を見て分割・圧縮する。余白や最小文字サイズを縮めて通さない。
- エラーとすべてのコンパイル警告を `report.json` の `failures` に記録する。同一診断は PDF / PNG で重複表示しない。`--json` では同じ報告を標準出力にも出す。終了 0 は FAIL なし、1 は違反または実行失敗。警告付きの PDF / PNG は修正確認用で、納品しない。
- `pdfinfo` は全ページの寸法（±1 pt）とページ数を、`pdftotext` は各ページのテキスト抽出を検査する。PNG 枚数は PDF ページ数および生成ソースのスライド数と照合する。`--ppi` は PNG 解像度のみを変更する。`--skip-pdf` では PDF とその検査を省く（納品時は指定しない）。
- コードは列内でも利用可能幅を実測する。`Code line exceeds available width` が出たら、長い行を短くするか分ける。それ以外の固定幅レイアウト内部の横溢れは目視で確認する。
- 全頁 PNG の一覧と原寸を別チェックリストで確認する。和文太字と数式内の和文、和文と欧文のアキ、表の線・数字の整列・単位、下段の安全帯に加え、未定義の記号・変数を含む数式がないか（定義する余白がなければ数式を使わない）、出典の正しさや機械検査で捉えきれない欠字・重なりを確認する。
