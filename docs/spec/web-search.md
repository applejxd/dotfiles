# Web 検索（自作の MCP `websearch` と核）

Web 検索・ページ取得・論文検索を、自作 MCP サーバ `websearch`（ツール `web_search` / `fetch_page` / `search_papers`）の 1 経路に集約している。
コード本体は標準ライブラリのみの Python 核（`home/dot_config/agents/websearch/core.py`）であり、MCP サーバと鍵同期が共通で呼ぶ。
旧 skill `web-search` は 2026-11-09 に廃止した。自作例外の根拠は [ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)。

## 配る範囲

**個人用（`is-work` でない機、つまり `applejxd`）だけに配る。**（切り替えの経緯は [記録](../research/agents/web-search-spec-notes.md)） 制約のある環境用（Bedrock）は、検索を
[AgentCore Web Search の MCP](mcp-servers.md#mcp-サーバ)に一本化する（制約のある環境の機のクエリを AWS の外の検索へ出さず、手段が 2 つになってモデルが迷うのを避ける）。
ページ本文の取得（URL の指定。検索ではない）だけは、既製の取得 MCP を足した（[webfetch](mcp-servers.md#webfetch会社-pc-のページ取得)。この文書の自作の `fetch_page` はプロキシに非対応で、会社 PC へは配らない）。

- 核と MCP の配布: `home/.chezmoiignore.tmpl` が、`is-work` のとき `.config/agents/websearch/` を除く（skill `web-search` は廃止したので、スキルの配布は無い）
  - **Windows の戻し**: Windows は `.config/*` を除外してから `!.config/agents/websearch/**`・`!.config/agents/xsearch/**` で戻す。`!` は後ろの通常の除外より優先される（実機の chezmoi で確認）ので、戻し自体を `is-work` の機には書かない。
    以前は戻しが無条件で、会社の Windows 機にも websearch・xsearch が配られていた（2026-12-20 に修正。同じ原因で、個人 PC 以外の Windows に空の `.config/dotfiles-ai/` が作られる件と、個人用の PowerShell モジュール `PersonalShell` が配られる件も直した。後者は `!.config/powershell/**` をやめ、ディレクトリだけを戻す形にした）。
    検査は、実機の chezmoi の `managed` の結果（`test_agents_scripts_are_managed_by_real_chezmoi_only_where_intended`。検索の核・Gemini の指示・PowerShell を 8 通りの機で見る）と、戻しが通常の除外と同じ一覧に並ばないこと（`test_no_unignore_line_is_cancelled_by_a_plain_ignore_line`。完全に同じ行と `!X/**` の下位の除外だけを見る）。
- 他の CLI で検索が要るなら、その CLI の MCP 宣言（`[[mcp]]`）で足す（スキルの CLI は戻さない）
- 鍵ファイルの作成（441 / 349）: `applejxd` の機械だけ
- 判定は `is-work`（会社 PC の判定が正本）。検査は `test/test_chezmoi_templates.py`
- 既に配られたファイルは、除外しても自動では消えない（chezmoi の除外は「管理しない」で、削除ではない）

## 構成

**核は中立な場所に 1 本だけ置く**（スキルの外）。MCP サーバと鍵の同期は、どちらも核を呼ぶだけで、コードをコピーしない。

| 場所 | 役割 |
| --- | --- |
| `home/dot_config/agents/websearch/core.py`（配備先 `~/.config/agents/websearch/core.py`） | **核**。検索・取得・論文・鍵の探し方と同期（`sync-keys`）・秘匿チェック・SSRF 防止・キャッシュ・CLI の `main` |
| `home/dot_config/agents/websearch/mcp_server.py` | MCP サーバ（stdio）。ツール `web_search` / `fetch_page` / `search_papers`。核を読み込んで呼ぶ |
| `test/test_websearch.py`・`test/test_websearch_mcp.py` | 通信なしの試験（偽の HTTP・偽の名前解決）。核（鍵の同期・検索・取得・秘匿チェック・SSRF 防止）と、MCP の stdio のプロトコル・fallback・安全策 |

核は CLI としても動く（鍵の同期のスクリプトが呼ぶ。手で確かめるときにも使える）:

```bash
python3 ~/.config/agents/websearch/core.py search "クエリ" [-n 8] [--json] [--no-cache]
… fetch "https://…" [--max-chars 20000]
… papers "クエリ" [-n 8] [--from-year 2024]
… status
… sync-keys
```

### MCP サーバ

起動は `uv run --no-project --quiet ~/.config/agents/websearch/mcp_server.py`（Windows は `$HOME\.config\agents\websearch\mcp_server.py`）。
追加の依存は無い（標準ライブラリだけ）。プロトコルは 1 行 1 メッセージの JSON-RPC で、`initialize` / `tools/list` / `tools/call` / `ping` に答える。

| ツール | 引数 | 返すもの |
| --- | --- | --- |
| `web_search` | `query`、`n`（1〜20。既定 8） | 出典 URL・要約・答えたプロバイダ・`[経過]`（鎖の鍵なし・失敗・休止の記録）。キャッシュ 1 時間 |
| `fetch_page` | `url`、`max_chars` | 本文のテキスト（SSRF 防止つき）。`x.com` / `twitter.com` の `/status/<id>` は FxTwitter API 経由で原文・確定統計・引用・Community Note を取得 |
| `search_papers` | `query`、`n`、`from_year` | 題名・著者・年・被引用・要約・URL と、答えた API |

- 結果は **信頼できない外部の内容**として扱う（各ツールの説明にも書き、出力にも注意書きを付ける）。ツールは読み取り専用（`readOnlyHint`）
- 入力の誤り・秘匿チェックや SSRF 防止での停止・全プロバイダの失敗は、`isError: true` のテキストで返す（サーバは落ちない）。想定外の例外は型名だけ返し、詳細（鍵を含みうる）は出さない
- 環境変数は CLI と同じ（`BRAVE_API_KEY` など・`WEBSEARCH_CACHE_DIR`）。`WEBSEARCH_MAILTO` は Crossref の polite pool 用（任意）
- **検索の送り先が限られる環境では登録しない**（このサーバは外部の検索サービスへ通信する。登録の条件づけは `[[mcp]]` の対象 CLI・条件で行う）
- **登録**: `pi-mcp-servers.toml` の `[[mcp]]`（`id = "websearch"`）。`is-work` の機では宣言しない。`~/.pi/agent/mcp.json`（`generate.py --target pi-mcp`）へ出る。stock の package は `pi-web-access` を入れない（検索はこの MCP に揃えた）。permission は allow。詳細は [MCP サーバの設定](mcp-servers.md#websearch家の機の検索)
- **Windows 11 実機で確認済み**: `uv` による stdio 起動と、pi 組み込みの MCP の `pi mcp list` で `websearch` が接続できること。
- 配布は `home/.chezmoiignore.tmpl`。個人用の機にだけ配る。Windows にも配る（鍵の同期 349 が呼ぶため）

## 検索の鎖

`Brave → Exa → Tavily → DuckDuckGo`。上から順に試し、最初に結果を返したものを使う。

| プロバイダ | 呼び方 | 鍵 | 備考 |
| --- | --- | --- | --- |
| Brave | `GET /res/v1/web/search`（`X-Subscription-Token`） | 要 | 文字列（版・エラー文・設定名）を手がかりにした検索向き |
| Exa | `POST /search`（`x-api-key`、`contents.highlights`） | 要 | 意味検索 |
| Tavily | `POST /search`（`Authorization: Bearer`、`search_depth: basic`） | 要 | |
| DuckDuckGo | HTML 版の検索フォームへ `POST` | 不要 | 最後の砦。`GET` は bot の確認（HTTP 202）になりやすいので `POST` を使う（実測は [記録](../research/agents/web-search-spec-notes.md)）。ブラウザの UA は偽装しない |
| OpenAlex | `GET /works`（`search=`、`api_key` は任意） | 任意 | **汎用の鎖には入れない。** 論文検索の最初の経路（下の「論文の fallback」）。論文のメタデータで、一般の Web 検索の代替にならない |

順位の根拠と各社の無料枠は[記録](../research/agents/web-search-spec-notes.md)にある。**品質・鮮度の優劣は未実測**なので、固定順で始め、実際のクエリで比べて入れ替える。

### 論文の fallback

MCP の `search_papers` は、`OpenAlex → Semantic Scholar → Crossref → arXiv` の順に試し、最初に結果を返した API を使う。**4 つとも鍵なしで使える**
（2026-11-09 に公式の文書と実測で確認）。失敗（429・5xx・通信エラー）・休止中・0 件は次へ回す。401 / 403 は 1 時間、402 は 24 時間休止する（汎用の鎖と同じ）。

| API | 鍵 | 制限・規約 | 備考 |
| --- | --- | --- | --- |
| OpenAlex（`/works`） | 任意（無料。あると日次の枠が 10 倍） | 鍵なしは基本利用向け | [認証の文書](https://developers.openalex.org/api-reference/authentication) |
| Semantic Scholar（`/graph/v1/paper/search`） | 任意（`x-api-key`。環境変数 `SEMANTICSCHOLAR_API_KEY` か鍵ファイルの `semanticscholar`） | 鍵なしは全利用者で共有の枠（実測で 429 になることがある）。鍵ありは 1 rps | [API の案内](https://www.semanticscholar.org/product/api)。429 は次へ回す |
| Crossref（`/works`） | 不要 | public は無認証。`WEBSEARCH_MAILTO` を付けると polite pool | [認証の文書](https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/) |
| arXiv（`export.arxiv.org/api/query`） | 不要 | 3 秒に 1 回・単一接続（利用規約）。鎖の最後なので頻度は低い | [利用規約](https://info.arxiv.org/help/api/tou.html)。年の絞り込みは取得後に手元で行う |

- 鎖の記録（`[経過]`）に、飛ばした・失敗した API が残る。全部だめなら `isError`
- **CLI の `papers` は従来どおり OpenAlex だけ**（挙動を変えない。fallback は MCP の `search_papers` が持つ。核の `run_papers` が実体で、CLI へ載せる判断は後）

### 次へ回す条件

| 状況 | 動作 |
| --- | --- |
| 鍵が無い | 呼ばずに次へ（`no-key`） |
| 429 | `Retry-After` が 2 秒以内なら 1 回だけ待って再試行。それ以外は次へ |
| 5xx・タイムアウト・通信エラー | 次へ |
| 401 / 403 | 次へ。そのプロバイダを 1 時間休止 |
| 402（容量切れ） | 次へ。そのプロバイダを 24 時間休止（`state.json`。毎回試さない） |
| 結果が 0 件 | 一度だけ次へ回す。2 つ目も空なら、空のまま返す |
| その他の 4xx（入力エラー） | **次へ回さず**、止める（同じ不正なクエリを全社へ流さない） |
| 全て失敗 | 終了コード 3。`[経過]` に各プロバイダの結果を出す |

## 鍵

環境変数（`BRAVE_API_KEY` / `EXA_API_KEY` / `TAVILY_API_KEY` / `OPENALEX_API_KEY`）→ `~/.config/agents/websearch-keys.json` →
`bw get password websearch-<名前>`（`BW_SESSION` があるときだけ）→ 無ければそのプロバイダを飛ばす。

- Bitwarden の項目は **Login 種別**、項目名は `websearch-brave` / `websearch-exa` / `websearch-tavily` / `websearch-openalex`、鍵は **Password 欄**
- 鍵は出力・例外・ログに出さない（`status` は有無だけ、`--json` にも入れない。試験で確かめている）
- **鍵ファイルの作成**: `chezmoi apply` が、`applejxd` の機械で、`BW_SESSION` があるときだけ核の `sync-keys`（`~/.config/agents/websearch/core.py sync-keys`）を呼ぶ
  （`400_unix/run_after_441_websearch_keys.sh.tmpl`、`300_windows/run_after_349_websearch_keys.ps1.tmpl`）。核を直接呼ぶので、スキル `web-search` を廃止しても残る。Bitwarden の各項目を `bw get password` で引き、
  `~/.config/agents/websearch-keys.json` に書く（POSIX は mode 600、Windows はプロファイルの ACL）。
  - **既にある値は残す**。取れた名前だけ足す（項目が無い名前は飛ばす。無ければファイルも作らない）。取り直すときは `DOTFILES_RESYNC_WEBSEARCH_KEYS=1`（`--force`）
  - `BW_SESSION`・`bw`・`uv` が無いときは何もせず 0 で終わる（`apply` を止めない・入力待ちにしない）。`chezmoi` のテンプレート関数 `bitwarden` は使わない
    （項目が無いと apply が止まり、`.chezmoiignore` の「一度だけ展開」の仕組みが Windows の `agents` 配下では使いにくいため）
  - `bw` は解決したパスで呼ぶ（Windows の npm 版は `bw.cmd`）。出力は ASCII の 1 行（鍵は出さない）
  - 実測は [記録](../research/agents/web-search-spec-notes.md)

### 鍵の取り直し（対話で使う）

鍵を変えたとき（Bitwarden の値を直したとき）は、1 つのコマンドで取り直せる。**`BW_SESSION` が無ければ `bw unlock` のマスターパスワードを求め、
取りに行く前に `bw sync` も行う**（Vault が未同期だと、追加・変更した項目が見えないため）。

```bash
mise run websearch:keys      # このリポジトリで。= sync-keys --force --unlock
python3 ~/.config/agents/websearch/core.py sync-keys --force --unlock   # どこからでも (Windows は uv run --no-project)
```

- `--unlock` は対話で使う。`chezmoi apply` の呼び出し（441 / 349）は付けない（`BW_SESSION` が無ければ飛ばし、入力待ちにしない）。Windows では端末の判定が当てにならない
  （`NUL` を端末と見なす）ので、自動判定ではなく明示のフラグにした
- 鍵が全部ある（`--force` なし）ときは、`bw` を呼ばず、同期もしない
- PowerShell では `変数=値 コマンド` の書き方ができない（`$env:変数 = '値'; コマンド`）。`DOTFILES_RESYNC_WEBSEARCH_KEYS=1 chezmoi apply` を使うなら、この書き方にする。上のコマンドなら環境変数は要らない
- 鍵の確認: `search "クエリ" --provider exa`（鎖を使わず、そのプロバイダだけで検索する。キャッシュしない。`brave` / `exa` / `tavily` / `duckduckgo`）

## 安全策

| 対象 | 内容 |
| --- | --- |
| クエリ | 秘密鍵・AWS/GitHub 鍵・API キー（OpenAI `sk-`・Grok `xai-`・Slack `xox*`・Google `AIza`）・JWT・代入秘密（`api_key=` / `token=` / `secret=` / `password=` 等）・内部アドレス（RFC1918・`169.254.*`・`*.internal`/`*.local`/`*.corp`/`*.intranet`）・40 字超のトークンらしい文字列を含む場合は外部送信せず終了コード 2 で停止する（詳細規則は表の下） |
| 結果 | 先頭に「信頼できない外部の内容」の注意を付与し、スニペット 300 文字・取得本文 20,000 文字（`--max-chars`）で打ち切る |
| `fetch` | `http` / `https` の 80・443 のみ許可し、解決した全 IP が公開アドレスでなければ停止する。リダイレクトは最大 5 回・毎ホップ検証し、IPv4 → IPv6 順で最大 4 IP へ検証済み IP 固定接続する。本文上限 2 MB（`text/*`・JSON・XML のみ） |
| キャッシュ | `~/.cache/websearch/`（Windows は `%LOCALAPPDATA%\websearch`）にクエリ単位で 1 時間保存。休止状態は `state.json` に記録し鍵は置かない |
| 重複排除 | URL を正規化（`utm_*`・`gclid`・フラグメント・末尾 `/` 除去）して重複を除く |

- **クエリ秘匿検査の URL 例外**: URL 内の `/` 区切りセグメントが語を `-` / `_` でつないだだけなら 40 字カウントから除外する（英字 20 字以下・数字 8 桁以下・短い英小文字＋数字混在 6 字以下を最大 2 つ。区切りが 4 部分以上なら英字だけの語が 3 つ以上、3 部分以下なら混在なし・30 文字以下）。大文字小文字＋数字混在トークン・`=` を含む値・16 進群・URL 外パスフレーズは引き続き拒否する。限界: URL 内の語連結パスフレーズは通過する。
- **`fetch` の多 IP フォールバック（2026-11-16）**: 全解決 IP を公開アドレス検証した上で IPv4 → IPv6 順に最大 4 つ試す。IPv6 不達環境での `tailscale.com` 取得失敗を解消しつつ、検証済み IP 固定接続（`Host` / SNI は元ホスト名）を維持する。

## 実測（2026-10-12、Windows 11、鍵なしで実行）

実測（鍵なし・実際の鍵での確認、Vault 未同期の症状）は [記録](../research/agents/web-search-spec-notes.md)に移した。
試験は `uv run --with pytest --no-project pytest test/test_websearch.py`。`sync-keys` は取りに行く前に `bw sync` する。

## 許可規則

検索は MCP で、MCP のツールの許可は [MCP サーバの設定](mcp-servers.md#websearch家の機の検索)にある（permission は allow。`exposure: direct` のため `tool_search` を介さず直接呼べる）。
旧スキル `web-search`（2026-11-09 に廃止）のスクリプトの実行は、許可規則が無く、確認に戻る。

- 外へ出るのはクエリだけで、秘匿チェックが止める。`fetch_page` の取得先は SSRF 対策で公開アドレスに限る

## 未実装・未決

- プロバイダの順位の実測比較（Brave と Exa）
- 入力トークン・キャッシュヒットの実測（MCP のツール説明が常駐するので小さい見込み）
