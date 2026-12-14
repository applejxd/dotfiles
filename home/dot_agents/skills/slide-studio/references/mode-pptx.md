# PPTX モード：PowerPoint のテンプレートに準拠

指定 `.pptx` があればそれを使う。未指定なら `assets/pptx/{formal,casual,technical}.pptx` から選ぶ。どちらも同じ充填経路で、編集可能なネイティブ `.pptx` を生成する。HTML への無断置換やテンプレートの書体・配色の上書きはしない。

## 実行

```sh
skill="$PWD/skills/slide-studio"
export PYTHONDONTWRITEBYTECODE=1 UV_CACHE_DIR="$PWD/.tmp/uv-cache"
pptx_python() { uv run --no-project --with python-pptx==1.0.2 --with lxml==6.2.1 python3 "$@"; }
python3 "$skill/scripts/validate_plan.py" deck-plan.json --json

# 指定テンプレートを棚卸しし、そのマスター・レイアウト・書体に準拠する。
pptx_python "$skill/scripts/inspect_pptx_template.py" supplied.pptx
pptx_python "$skill/scripts/build_pptx_deck.py" deck.json --template supplied.pptx --output deck.pptx
pptx_python "$skill/scripts/validate_pptx_deck.py" deck.pptx --template supplied.pptx --json

# ひな形がない場合（meta.theme が formal の例）。出力先は別の新規ファイルにする。
pptx_python "$skill/scripts/build_pptx_deck.py" deck.json --output formal-deck.pptx
pptx_python "$skill/scripts/validate_pptx_deck.py" formal-deck.pptx --template "$skill/assets/pptx/formal.pptx" --json
```

棚卸し JSON では、寸法、全マスターとそのレイアウト、プレースホルダーの `idx` と型、各テーマの major/minor 書体を確認する。和文は `<a:ea>` が空なら `script="Jpan"` を参照する。タイトルと本文（または表紙の副題）のあるレイアウトを用意する。標準名 `Title Slide` / `Title and Content` を優先し、別名ではレイアウトの種類とプレースホルダー型を使う。`idx` は配列位置ではない。内蔵は単一マスターで、両レイアウトの `idx=0` は `TITLE`、`idx=1` は順に `SUBTITLE` / `BODY`。

元テンプレートの寸法とマスター・レイアウト・テーマを保持し、既存サンプルスライドは出力に持ち込まない。**内蔵は 16:9 固定（12192000 × 6858000 EMU）**。4:3 には 4:3 の `--template` が必要。`meta.aspect_ratio` を指定したときに実寸と不一致ならエラーとし、スライドを勝手に拡縮しない。指定テンプレートでは比率を省略して実寸を継承してもよい。

## 入力とテーマ

従来の描画用 `deck.json` に加え、計画項目を同居させた単一正本を直接読める。表示する短い主張は `slides[].title`。PPTX だけに必要な見出し等の短縮は `slides[].pptx_overrides`（`title`, `section`, `eyebrow`, `subtitle`, `meta_items` のみ。本文 `blocks` の分岐複製は不可）に指定する。計画の `role` や `claim` は描画されない。HTML/Typst とは別のテンプレートを使う場合、PPTX の `--template` で明示する。

```json
{
  "meta": {"title":"窓口の待ち時間", "language":"ja", "theme":"formal", "aspect_ratio":"16:9"},
  "slides": [
    {"id":"cover", "kind":"title", "title":"窓口の待ち時間", "subtitle":"時間帯ごとの観測結果"},
    {"id":"wait", "title":"午後は待ち時間が短い", "notes":"同じ窓口で測った点を説明する。", "blocks":[
      {"type":"paragraph", "text":"午前と午後の差は 6 min でした。"},
      {"type":"bar_chart", "label":"待ち時間 (min)", "items":[
        {"label":"午前", "value":18}, {"label":"午後", "value":12, "highlight":true}
      ]}
    ]}
  ]
}
```

`id` は一意、`kind` は `content`（既定）または `title`。`title` スライドでは `blocks` の代わりに `eyebrow`, `subtitle`, `meta_items`（文字列配列）を任意で副題領域に入れる。本文には `section`、または `tabs`（文字列配列）と `active_tab`（0 起点）が指定でき、`technical` では Light UI 風タブとして示す。単一正本で PPTX 用 `section` と共用の `tabs` を両方指定した場合、PPTX は `section` を使う。`notes` は話者ノートの文字列。レイアウトにスライド番号のプレースホルダーがあれば番号フィールドを充填する。

| ブロック | フィールド |
| --- | --- |
| `paragraph` | `text`、任意の `role: "caption"`（指定時は 14pt・`muted` 色の出典/注記スタイル） |
| `bullets` | `items`（文字列配列） |
| `table` | `headers`, `rows`、任意の `caption`, `numeric_columns`, `highlight_row`。添字は 0 起点。縦罫線なし、文字左・数値列右。本文 5 行以上は上下マージンと行高を詰め、15pt にする |
| `compare` | `columns` 2〜3 列（`title`、`items` 1〜5 件、任意の `label` / `highlight`）、任意の `caption` |
| `flow` | `steps` 2〜5 段（`title`、`items` 1〜4 件、任意の `step`〔既定 `01`, `02`…〕 / `highlight`）、任意の `caption` |
| `stat_hero` | `stats` 1〜3 件（`value`、分母や条件を示す `label`、任意の `highlight`）、任意の `items`（1〜4 件）または `summary`、任意の `caption`。数値は 36pt 太字 |
| `kpi` | `label`, `value`（文字列または数値）、任意の `boxless: true` |
| `bar_chart` | `label`, `items`（`label`, 非負の `value`, 任意の `highlight` は最大 1 件）。0 基点・直接値ラベル・強調のみ AccentFill |
| `image` | `path`, `alt`（必須）、任意の `caption`, `max_height_in`（0.8〜5.0 in、既定 3.0）。PNG またはベースライン/プログレッシブ JPEG（64×64px 以上・EXIF 回転適用済み画像）を縦横比維持で中央配置し、`alt` を図形 `descr` に設定。`path` は `deck.json` 基準の相対または絶対パス（信頼できない入力には使わない） |
| `svg` | `svg`（HTML・Typst と共通のホワイトリスト検証済みインライン SVG）、任意の `label` / `caption`, `alt`, `max_height_in`（0.8〜5.0 in、既定 3.6）。`var(--token)` を内蔵テーマまたは指定テンプレートの色へ自動解決し、ビルド時に高精細 PNG（192ppi・`BIZ UDPGothic`）へ変換して埋め込む（`typst==0.15.2` が必要） |
| `two_column` | `left`, `right` のブロック配列（入れ子の `two_column` は不可）。任意の `boxless: true` で列内 KPI の面を除く |

`compare` / `flow` / `stat_hero` は編集可能なネイティブテキストだけで描画する（外枠や空の装飾図形なし、強調列は文字色、矢印もテキスト）。章内の同型主構造は 2 枚続けるまで、スライド全体で強調は 1 箇所まで。

一般的な数値と単位の間は NBSP に変換する（例 `6 min`）。未知の単位は入力で NBSP を入れる。絵文字と不正制御文字は入力時に拒否する。複合ブロックは本文プレースホルダーの領域を使い、収まらないときは情報を削るかスライドを分ける。プレーンテキスト（`paragraph`［`role: "caption"` を含む］ / `bullets` のみ）のスライドはテンプレート既定書体サイズを継承する（`caption` は明示 14pt）ため静的溢れ検査の対象外であり、PNG 目視で必ず確認する。XML によるフォント縮小はしない。

内蔵テーマは [テーマ正本](../assets/themes.json) の Base / Main / Accent と共通書体から生成する。`formal` は上端 3px のネイビー線、`casual` は淡面と角丸、`technical` はスレートネイビーの骨格とタブを使う。Accent は図表の焦点だけに絞る。内蔵既定書体は和文 `BIZ UDPGothic`（HTML・Typst と統一）・欧文 `Segoe UI`・等幅 `Consolas`。フォントは埋め込まないため、見え方は OS・Office の書体の有無に依存する（指定テンプレート使用時は元テンプレートの書体を維持する）。配布資産を再生成する場合は `generate_builtin_templates.py --out-dir <新規または空のディレクトリ>` を使い、既存資産を無断で上書きしない。

## 検証と納品

- 終了 0 は検出した FAIL がないことを示し、1 は違反または検証エラー。ZIP の CRC・フォルダエントリ、`[Content_Types].xml` の全パート解決、埋め込み PNG/JPEG のヘッダ整合（`broken-image`）、図形 ID の 32bit 符号付き範囲・一意性（`shape-id`）、必須パート・XML・内部 Relationship とプレゼンテーションの要素順、言語・`noAutofit`、`docProps/` の旧サンプル文言・サムネイル残存、Hard Floor を検査する。`language: "ja"` ではスライド・表セル・番号・ノート・マスター `otherStyle` の text-run プロパティを `ja-JP` に統一する。
- `--template` は寸法、マスター・レイアウト・テーマ定義（言語・`noAutofit` の規定変更を除く）と旧サンプル固有文言を比較する。追加の残存語句は `--forbid-text "旧プロジェクト名"` を必要な数だけ指定する。意図した新文言が旧文言と一致する場合は、検出根拠を確認してサンプルを除いたクリーンなひな形を使う。
- 静的 Hard Floor 検査は暗色・クリーム地の背景、タイトル直下の短い装飾線、片側カラーバー、絵文字などを検出する。画像中の模様・文字、複雑なグループや実描画でしか分からないはみ出し・重なり・改行・書体代替、根拠の正しさは別視点で確認する。静的 FAIL 0 件だけで視覚合格としない。
- `--render-dir <新規または空のディレクトリ>` を付けると静的検証後に LibreOffice (`soffice`) で PDF、`pdftoppm` で確認用 PNG を出力する。`soffice` が PATH にないときも静的検査は実行し、描画未実施を明示する。静的検査のみでは `soffice` は不要。JSON は `soffice_available` と `real_powerpoint_verified: false` を報告する。
- 利用可能なら全頁 PNG を一覧と原寸で別視点レビューする。納品時は「静的検査 FAIL 0 件、LibreOffice PNG 変換未実施、Windows / macOS PowerPoint 実機未確認」のように、実施した検査と未確認事項を分けて報告する。
