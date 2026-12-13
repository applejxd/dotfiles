# X 検索・取得（自作の MCP `xsearch`）

X（Twitter）の投稿バイラル検索と単一投稿・スレッド取得を提供する自宅機専用の自作 MCP サーバ `xsearch`（ツール `x_search` / `x_post` / `x_thread`）。
コード本体は標準ライブラリのみの Python（`home/dot_config/agents/xsearch/{core,mcp_server}.py`）で、既存 `websearch` と同列に配備する。自作例外の根拠は [ADR-0031](../adr/0031-evaluate-existing-extensions-first.md)。

## 配る範囲

**個人用（`is-work` でない機、つまり `applejxd`）だけに配る**（`websearch` と同じ境界）。
会社 PC（`is-work == true`）には `home/.chezmoiignore.tmpl` でファイルを配らず、`pi-mcp-servers.toml` でも宣言しない（会社 PC は `agentcore-websearch` + `webfetch` のみを維持）。

## 構成とハイブリッド設計

| 場所 | 役割 |
| --- | --- |
| `home/dot_config/agents/xsearch/core.py`（配備先 `~/.config/agents/xsearch/core.py`） | 核。Grok Build CLI 封じ込め呼び出し・Snowflake ID 検証・FxTwitter 並列ハイドレート・スパム除外・バズ指標ソート・TTL キャッシュ・排他ロック・SSRF 防御 |
| `home/dot_config/agents/xsearch/mcp_server.py` | MCP サーバ（stdio）。ツール `x_search` / `x_post` / `x_thread`。`grok` 未導入または `~/.grok/auth.json` 不在の機では `x_search` を `tools/list` から隠して FxTwitter 読み取り専用で動く |
| `test/test_xsearch.py` | 通信・外部実行なしの単体テスト（Snowflake 検証・連結 JSON パース・封じ込め引数・ハイドレート/404 除外/フォールバック・キャッシュ・SSRF・MCP 露出切替） |

### 役割分担（Grok Build CLI + FxTwitter）

1. **発見（検索）＝ Grok Build CLI（`grok`、X Subscription 枠）**:
   - `XAI_API_KEY` を環境から外して従量 API 誤使用を防ぎ、`~/.grok/auth.json` の X Subscription 枠で `grok-4.7-build-fast`（`--reasoning-effort low`、`--max-turns 3`、`--output-format json`）を呼ぶ。
   - **安全封じ込め**: 空の一時ディレクトリを `--cwd` に指定し、`--disable-web-search`・`--no-memory`・`--no-subagents`・`--no-plan`・`--disallowed-tools`（ローカルツール一式）・`--deny`（`Bash(*)` / `Edit(*)` / `Write(*)` / `Read(*)` / `Grep(*)` / `WebFetch(*)` / `MCPTool(*)`）を併用する（`--tools x_search` は上流仕様上ホストツール名として認識されずローカルツールが残るため使わない）。
   - **`--json-schema` は使わない**: 連結 JSON によるリトライ上限エラーを避け、プロンプト指定＋連結 JSON / コードフェンス対応パーサで受ける。
   - **Snowflake ID 検証**: `(int(post_id) >> 22) + 1288834974657` で UTC 時刻を復元し、`created_at` と大きく乖離するモデル捏造 ID を機械除外する。
2. **確定・詳細化（ハイドレート）＝ FxTwitter 公開 API（`https://api.fxtwitter.com`）**:
   - 発見した候補 `post_id` を最大 4 並列（タイムアウト 5 秒・公開 IP 検証＋固定接続）でハイドレートし、404 除外・原文上書き・確定エンゲージメント（`likes` / `retweets` / `bookmarks` / `quotes` / `replies` / `views` / `author.followers`）・`community_note`・引用元全文を付与する。
   - FxTwitter 障害時（429 / 5xx / タイムアウト）は `warnings` に記録し、Grok 取得分（Snowflake 検証済み）だけで継続する。
3. **単一投稿・スレッド深掘り（`x_post` / `x_thread`）**:
   - Grok を起動せず FxTwitter だけで完結（Grok 枠消費 0）。なお、URL 単発読み取りは既存の `websearch` の `fetch_page` 側でも `x.com` / `twitter.com` の `/status/<id>` を自動ルーティングする（[Web 検索](web-search.md#mcp-サーバ)）。

## MCP 登録と権限・秘密保護

- **登録**: `home/.chezmoitemplates/pi-mcp-servers.toml` に `id = "xsearch"`・**`pi_exposure = "deferred"`** で宣言（普段のツール一覧を汚さず、必要時だけ `tool_search` で読み込む。`researcher` 等の子エージェントへも既定では渡さない）。
- **権限**: `pi-permission-policy.json` の `mcp` で `"xsearch": "allow"`（読み取り専用）。
- **秘密保護**: `~/.grok`（`auth.json` 等）を `pi-permission-policy.json` の `path` deny および `home/dot_config/pi-sandbox/runner.toml` の `hide.dirs` に追加し、`XAI_API_KEY` を `runner.toml` の `env.unset` に追加した。
- **運用ガード**: 検索キャッシュ TTL 20 分（`~/.cache/xsearch/`、Windows は `%LOCALAPPDATA%\xsearch`）、プロセス内 `Semaphore(1)` + OS ファイルロック（POSIX は `fcntl.flock`、Windows は `msvcrt.locking(LK_NBLCK)` の最大 60 秒待機）による Grok 直列化（`auth.json` リフレッシュ競合防止）、55 秒ハードタイムアウト（プロセスグループ終了）、`websearch/core.py` と同等のクエリ秘匿検査（Grok `xai-` 鍵・代入秘密・40 字超トークン判定・`169.254.*` / `*.internal` / `*.local` 等を動的 import 不在時でも内蔵保証）。

## 前提の導入・認証（手動・必要な端末のみ）

`x_search` を使う Linux / WSL 機では手動で Grok Build CLI を導入・認証する（`chezmoi apply` では自動導入しない）。未導入の端末でも `x_post` / `x_thread` は FxTwitter のみで動作する。

```bash
curl -fsSL https://x.ai/cli/install.sh | bash
grok login --device-auth
```

## 撤去条件（ADR-0031）

X 公式または信頼できる OSS の標準 MCP が従量 API 課金なし・同等の安全封じ込めと FxTwitter 相当の確定数値付きで提供された場合、この自作 MCP を置き換える。
