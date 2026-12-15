# conference-video（学会発表動画風の解説動画を作るスキル）

研究のリポジトリや論文から、3〜5 分の学会発表風の日本語解説動画（`video.mp4`・ナレーション・字幕・説明文）を作るスキル。
流れは、取材 → 構成案（`plan`）の承認 → 台本・映像設計 → 隔離環境での制作と 1 画面 DRAFT スタジオでの反復修正 → 最終版・公開前チェック → 最終動画（`video`）の承認。`slide-studio` の計画・テンプレート・依存とは独立している。

- **配布の場所**: `home/dot_agents/skills/conference-video/`（`chezmoi apply` で `~/.agents/skills/conference-video/` へ）。pi など、`~/.agents/skills` を読む CLI から使える。
- **正本は skill-lab**（個人のスキル開発用リポジトリの `skills/conference-video/`）。ここへは**複製**（vendor）で、このリポジトリでは編集しない。直すときは skill-lab 側で直して、取り込み直す。
- **取り込んだ版**: skill-lab のコミット `6cb0b42`（2026-12-15）の `skills/conference-video/` の追跡ファイル（94 件。`git archive` で取り出した）。実行時生成物（`.venv`・`node_modules`・`.ruff_cache`・`__pycache__` 等）は含めない。
- **v3.1 刷新による変更**: 旧 v2 の Manim・`pyproject.toml` / `uv.lock`・第三者コード同梱（`vendor/manim-skill/`）を廃止し、純 OSI の HyperFrames（Node.js 24+ / `package.json` + `package-lock.json`）と標準ライブラリの Python 3、5 スタイルパック、3 フェーズ分離・コンテナ物理隔離、1 画面 DRAFT スタジオ UI へ移行した。
- **v3.2 の変更**: 視覚の 3 原則（Hero `>= 64px` / Label `>= 40px` の 2 段構成と無音 1 秒動詞テストによるピクトグラム優先、`calm` / `math` 2 モードの光学中心レイアウト、全 5 テーマ共通の単一 OFL サンセリフ `"Lato", "Noto Sans CJK JP", sans-serif` 統一）を導入。あわせて `finish.py --theme` によるテーマ連動の紙面一体型 ASS 字幕（`ink` 文字＋`bg` 紙色縁）と文節優先折返し、`lint_composition.mjs` の 2 規則（`min-readable-size`・`one-voice-typography`）を追加した。

## 依存と契約

| 項目 | 内容 |
| --- | --- |
| 実行環境 | Node.js 24+（描画依存は `package.json` / `package-lock.json`: `hyperframes` `^0.10.40`・`playwright-core`・`katex`・`animejs`・`three`。GSAP・外部 CDN・テレメトリ禁止）、Playwright Chromium Headless Shell（`chrome-headless-shell`）、`ffmpeg` / `ffprobe`（必須フィルタ `loudnorm` / `sidechaincompress` / `aresample`、`ass` は任意）、日本語フォント、標準ライブラリの `python3`。`scripts/pipeline.py setup` と `scripts/preflight.py` が前提を案内する |
| 音声・ライセンス | オフラインの AivisSpeech / VOICEVOX 互換 ENGINE。モデルライセンスロック（`assets/model-licenses.lock.json`）で審査済みの商用可モデル（`ACML-1.0` / `CC0-1.0`）のみを許可し、`ACML-NC`・未登録・条件不明な話者は拒否する |
| 3 フェーズと物理隔離 | `setup`（依存取得）・`acquire`（公開素材の GET のみ）・`produce`（外部通信 0 バイト）を分離。`produce` は `tts`（`--network none`・`--cap-drop ALL`・非 root・実モデル RO マウント）と `worker`（`--network container:tts`・`--cap-drop ALL`・非 root）でネットワークを物理隔離し、`isolation_guard.py` で検証する |
| テーマと確認 UI | 5 スタイルパック（既定 `editorial-paper`、`blueprint`、`swiss-signal`、`studio-light`、ダーク opt-in の `obsidian-cinema`）。確認サーバ（`scripts/review_server.py`、`127.0.0.1` 限定）の 1 画面 DRAFT スタジオ（`draft.mp4` / `diff_reel.mp4` 切替・変更箇所ツアー・その場編集・`handoff.json`）で反復し、承認は `plan` と `video` の 2 点だけを確認サーバで記録する |
| 成果物の保存先 | スキルの外: `${CONF_VIDEO_HOME:-$HOME/.conference-video}/<slug>/`。利用者のリポジトリは読むだけで書かない。既存の成果物を許可なく上書き・削除しない |
| 出典 | 結果の数値・実動作動画は論文・実装・利用者が渡したものだけ。数値を作らない。第三者素材は画面・説明文・台帳（`assets.json`）の 3 か所に出典を残す（`references/attribution.md`） |

## このリポジトリでの扱い

- `home/.chezmoiignore.tmpl` で、実行時に作られるもの（`.venv`・`node_modules`・`.pytest_cache`・`.ruff_cache`・`.tmp`・`__pycache__`）を配布・取り込みの対象から外す（`slide-studio` と同じ扱い）。
- 旧 v2 で配備されていた Manim 資産（`pyproject.toml`・`uv.lock`・`vendor/`・`references/scene-patterns.md`・`tests/fake_manim.py`・`tests/test_vendor.py`）はソースから削除し、`home/.chezmoiremove` に列挙して、各端末の次回 `chezmoi apply` で配備済み残骸を片付ける。
- スキルの試験（`tests/`）は、スキルの中に置いたまま配布する（標準ライブラリの Python `unittest` と Node 組み込みテスト `node --test`、および手動 e2e。このリポジトリの `mise run verify` の対象ではない）。
- Python の整形・lint と Markdown lint は、上流（skill-lab）の書き方のまま無改変で保つため、このリポジトリの対象から外す（`pyproject.toml` の `extend-exclude` と `.markdownlint-cli2.jsonc` の `ignores`）。
- `SKILL.md` の frontmatter は上流（skill-lab）のまま `name` と `description` だけを保ち、自動選択の対象にする（`allowed-tools` なし・`context: fork` なし・`disable-model-invocation` なし）。理由は [スキルの frontmatter の方針](skill-frontmatter.md#手動起動disable-model-invocation)。

## 更新の手順

skill-lab 側で直してコミットし、このリポジトリで次を実行する（取り込むのは**コミット済みの版**だけ。未コミットの変更があると止まる）。

```bash
commit=$(git -C "$HOME/src/skill-lab" rev-parse HEAD)
python3 scripts/sync_skill_lab.py conference-video --commit "$commit" --check
python3 scripts/sync_skill_lab.py conference-video --commit "$commit"
```

実行時に生える `.venv` や `node_modules` は消さない。置き換えたら `ai/*` worktree でコミットし、PR を提出する（スキル自前の試験は、元リポジトリの `mise run test:conference-video` で保証する）。
シンボリックリンクにしない理由: skill-lab は、一部のマシンにしか無い作業用のリポジトリで、無いマシン（Pi・別の機）ではリンクが切れる。pi のサンドボックスも、作業ツリーの外の `~/src` を読めるとは限らない。
