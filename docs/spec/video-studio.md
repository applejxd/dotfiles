# video-studio（無音でも伝わる解説・デモ動画を作るスキル）

研究論文・OSS・プロダクト・設計ドキュメントから、無音再生でも字幕と視覚演出だけで意味が通り、音声付きでは 48 kHz のローカル TTS と字幕が 30fps CFR でフレーム同期する 1〜5 分の日本語動画（プロダクトデモ・機能紹介・コンセプト映像・学会発表・図解解説）を作るスキル。
旧 `conference-video` を刷新・改名した（2026-12）。流れは、取材・脱アンカリング（3 案比較） → 構成案（`plan`）の承認 → 核心 1 シーン先行試作（Lookdev）と台本・映像設計 → 隔離環境での制作と 1 画面 DRAFT スタジオでの反復修正 → 最終版・公開前チェック → 最終動画（`video`）の承認。`slide-studio` の計画・テンプレート・依存とは独立している。

- **配布の場所**: `home/dot_agents/skills/video-studio/`（`chezmoi apply` で `~/.agents/skills/video-studio/` へ）。pi など、`~/.agents/skills` を読む CLI から使える。
- **正本は skill-lab**（個人のスキル開発用リポジトリの `skills/video-studio/`）。ここへは**複製**（vendor）で、このリポジトリでは編集しない。直すときは skill-lab 側で直して、取り込み直す。
- **取り込んだ版**: skill-lab のコミット `0f47037`（2026-12-16）の追跡ファイル（97 件。`git archive` で取得）。
- **基盤アーキテクチャ**: 純 OSI の HyperFrames（Node.js 24+ / `package.json` + `package-lock.json`）と標準ライブラリの Python 3、5 スタイルパック、3 フェーズ分離・コンテナ物理隔離、1 画面 DRAFT スタジオ UI、テーマ連動の紙面一体型 ASS 字幕（キュー単位の `theme` 指定による明暗ハイブリッド切替を含む）と光学中心レイアウトを備える。
- **video-studio 刷新の変更**: 旧 `conference-video` から改名・拡張し、①取材時の脱アンカリング（角度の異なる 3 コンセプト比較）と `plan` 承認後の核心 1 シーン先行試作（Lookdev 5〜10 秒）、②コンセプト・ステージ / 動画用 UI 再構築デモ（`[data-ui-replica]`） / 図解・数式解説の 3 領域横断、③追加依存なしの職人プリミティブ（`assets/styles/primitives.js`・`primitives.css`）、④有界 UI スコープと無改変同梱ベンダー SHA-256 照合を備えたスマート Lint（`lint_composition.mjs`）、⑤旧環境変数（`CONF_VIDEO_HOME`）・旧ブラウザキャッシュ・確認サーバ ping（`conference-video-review`）の後方互換を導入した。

## 依存と契約

| 項目 | 内容 |
| --- | --- |
| 実行環境 | Node.js 24+（描画依存は `package.json` / `package-lock.json`: `hyperframes` `^0.10.40`・`playwright-core`・`katex`・`animejs`・`three`。GSAP・外部 CDN・テレメトリ禁止）、Playwright Chromium Headless Shell（`chrome-headless-shell`）、`ffmpeg` / `ffprobe`（必須フィルタ `loudnorm` / `sidechaincompress` / `aresample`、`ass` は任意）、日本語フォント、標準ライブラリの `python3`。`scripts/pipeline.py setup` と `scripts/preflight.py` が前提を案内する |
| 音声・ライセンス | オフラインの AivisSpeech / VOICEVOX 互換 ENGINE。モデルライセンスロック（`assets/model-licenses.lock.json`）で審査済みの商用可モデル（`ACML-1.0` / `CC0-1.0`）のみを許可し、`ACML-NC`・未登録・条件不明な話者は拒否する |
| 3 フェーズと物理隔離 | `setup`（依存取得）・`acquire`（認証なし公開素材の GET のみ）・`produce`（外部通信 0 バイト）を分離。`produce` は `tts`（`--network none`・`--cap-drop ALL`・非 root・実モデル RO マウント）と `worker`（`--network container:tts`・`--cap-drop ALL`・非 root）でネットワークを物理隔離し、`isolation_guard.py` で検証する |
| テーマ・プリミティブ・確認 UI | 5 スタイルパック（既定 `editorial-paper`、`blueprint`、`swiss-signal`、`studio-light`、ダーク opt-in の `obsidian-cinema`）と `primitives.js` / `primitives.css`。確認サーバ（`scripts/review_server.py`、`127.0.0.1` 限定）の 1 画面 DRAFT スタジオ（`draft.mp4` / `diff_reel.mp4` 切替・変更箇所ツアー・その場編集・`handoff.json`）で反復し、承認は `plan` と `video` の 2 点だけを確認サーバで記録する |
| 成果物の保存先 | スキルの外: `${VIDEO_STUDIO_HOME:-${CONF_VIDEO_HOME:-$HOME/.video-studio}}/<slug>/`。利用者のリポジトリは読むだけで書かない。既存の成果物を許可なく上書き・削除しない |
| 出典 | 結果の数値・実動作動画は論文・実装・利用者が渡したものだけ。数値を作らない。第三者素材は画面・説明文・台帳（`assets.json`）の 3 か所に出典を残す（`references/attribution.md`） |

## このリポジトリでの扱い

- `home/.chezmoiignore.tmpl` で、実行時に作られるもの（`.venv`・`node_modules`・`.pytest_cache`・`.ruff_cache`・`.tmp`・`__pycache__`）を配布・取り込みの対象から外す（`slide-studio` と同じ扱い）。
- 旧 `conference-video` はソースから削除し、`home/.chezmoiremove` に `.agents/skills/conference-video` を追記して、各端末の次回 `chezmoi apply` で配備済みディレクトリを片付ける。
- スキルの試験（`tests/`）は、スキルの中に置いたまま配布する（標準ライブラリの Python `unittest` と Node 組み込みテスト `node --test`、および手動 e2e。このリポジトリの `mise run verify` の対象ではない）。
- Python の整形・lint と Markdown lint は、上流（skill-lab）の書き方のまま無改変で保つため、このリポジトリの対象から外す（`pyproject.toml` の `extend-exclude` と `.markdownlint-cli2.jsonc` の `ignores`）。
- `SKILL.md` の frontmatter は上流（skill-lab）のまま `name` と `description` だけを保ち、自動選択の対象にする（`allowed-tools` なし・`context: fork` なし・`disable-model-invocation` なし）。理由は [スキルの frontmatter の方針](skill-frontmatter.md#手動起動disable-model-invocation)。

## 更新の手順

skill-lab 側で直してコミットし、このリポジトリで次を実行する（取り込むのは**コミット済みの版**だけ。未コミットの変更があると止まる）。

```bash
commit=$(git -C "$HOME/src/skill-lab" rev-parse HEAD)
python3 scripts/sync_skill_lab.py video-studio --commit "$commit" --check
python3 scripts/sync_skill_lab.py video-studio --commit "$commit"
```

実行時に生える `.venv` や `node_modules` は消さない。置き換えたら `ai/*` worktree でコミットし、PR を提出する（スキル自前の試験は、元リポジトリの `mise run test:video-studio` で保証する）。
シンボリックリンクにしない理由: skill-lab は、一部のマシンにしか無い作業用のリポジトリで、無いマシン（Pi・別の機）ではリンクが切れる。pi のサンドボックスも、作業ツリーの外の `~/src` を読めるとは限らない。
