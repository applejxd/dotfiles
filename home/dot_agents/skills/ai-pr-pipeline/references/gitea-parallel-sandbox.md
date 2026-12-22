# 専用 Gitea の無人 Docker 立ち上げ・並列リモート運用・全自動スモーク（エージェント自律実行用）

**重要（エージェントへの行動指針）**:
利用者が「Gitea を立ち上げてスモークして」「GitHub と並行してローカル/検証用 Gitea リモートを用意して」と依頼したとき、**エージェント自身で管理するローカル Docker Gitea に対しては、人間への手動操作依頼（Web 初期設定・ユーザー作成・`tachy init --apply` 依頼・`~/.config/ai-pr/profiles.json` 手動編集）を出さず、dotfiles リポジトリの `test/helpers/gitea_sandbox.py`（スキルには配備されない。作業ツリーのルートで実行する） で 100% 無人完走すること。**

- 本番の既存リモート（GitHub 本番リポや共用 Gitea 本番サーバ）に対する保護変更だけが人間専用（`tachy init --apply` deny）。
- エージェントがローカル `127.0.0.1` に立ち上げた専用 Gitea は、すべての状態ファイルを作業ツリー内 `.tmp/` に閉じ込めることで権限確認（`ask` / `deny`）に一切引っかからず自律制御できる。

---

## 1. ユーザ作成・初期セットアップでハマる 5 つの罠（`gitea_sandbox.py` で吸収済み）

手書きの `docker run` / `docker exec` で Gitea を組むと以下の罠で失敗しやすい。直接 CLI を叩く場合も必ずこの規則を守る：

1. **Web インストーラ待ちで API / CLI が失敗する**:
   - コンテナ起動時に `-e GITEA__security__INSTALL_LOCK=true`（＋ `SECRET_KEY` / `INTERNAL_TOKEN`）を渡さないと DB 初期化前の Install 画面状態になり、API も `gitea admin` も失敗する。
2. **`docker exec` の `root` 実行拒否**:
   - 公式イメージで `docker exec <name> gitea admin ...` をそのまま呼ぶと `Gitea is not supposed to be run as root` で落ちる。必ず **`-u git --config /data/gitea/conf/app.ini`**（rootless イメージなら `-u 1000 --config /etc/gitea/app.ini`）を指定する。
3. **人間オーナー役（`--admin`）の初回パスワード変更ロック**:
   - `--admin` 作成時は `--password <pw>` に加えて **`--must-change-password=false` が必須**。付け忘れると「初回パスワード変更未完了」扱いになり、発行したトークンや API が HTTP `403` で弾かれる。
4. **Bot 役（`--user-type Bot`、Gitea v28+）の排他フラグ**:
   - `--user-type Bot` にはパスワード概念が無いため、`--password`・`--random-password`・`--must-change-password` を **1 つでも付けるとエラー終了**する。作成後に `gitea admin user generate-access-token --username ai-bot --scopes "write:repository,write:issue,write:user" --raw` で PAT を取得する。
5. **メイン remote（GitHub）との `CODEOWNERS` 衝突**:
   - GitHub（`.gitignore` 記法）と Gitea（Go 正規表現）は文法も探索順（Gitea は `CODEOWNERS` → `docs/CODEOWNERS` → `.gitea/CODEOWNERS`）も非互換。
   - メインが GitHub のリポジトリで Gitea を第 2 リモートとして並列運用するときは、**GitHub 用は `.github/CODEOWNERS`、Gitea 用は `.gitea/CODEOWNERS` に分離配置**し、ルート `CODEOWNERS` と `docs/CODEOWNERS` を置かないことで両方を無干渉に共存させる（`tachy init --remote gitea` は `.github/CODEOWNERS` があると自動で `.gitea/CODEOWNERS` を選ぶ）。

---

## 2. パターン A：1 コマンド全自動 E2E スモーク（使い捨て検証）

`origin`（GitHub メイン想定）＋ `gitea`（並列第 2 リモート）のデュアルリモート環境を一時構築し、以下 5 段階を **ランナー不要（Commit Status API 模擬）・人間操作ゼロ** で一気に検証して片付ける：

1. 複数 remote 時の `--remote` 未指定 fail-closed 停止確認
2. `tachy doctor --remote gitea` 全項目パス確認
3. `ai-bot` による `.gitea/workflows/` 直 push が `pre-receive` hook で物理拒否されること
4. 通常パス変更 PR が `tachy start --remote gitea` → `tachy finish` → CI 成功通知後に **0 Approve で自動 Squash Merge** され `tachy cleanup --verify` で片付くこと
5. 保護パス変更 PR が CI 成功後も CODEOWNERS 未承認でブロック（Bot 直接マージも拒否）され、**`owner` Approve 直後に自動 Squash Merge** されること

```bash
# dotfiles リポジトリの作業ツリーのルートで実行する（一時リポジトリは --work-dir 配下に自動生成。対象リポジトリは不要）
python3 test/helpers/gitea_sandbox.py smoke \
  --work-dir .tmp/gitea-smoke
```

（Windows で `python3` が Store スタブの場合は `py -3` または `uv run --no-project python` を使う。失敗時に調査したい場合は `--keep-on-failure` を付ける）

---

## 3. パターン B：既存の GitHub リポジトリに「並列 Gitea リモート」を立ち上げて使う

メインの `origin`（GitHub 等）を維持したまま、ローカル Docker 上に専用 Gitea を立ち上げて第 2 リモート `gitea` として並走させる手順：

```bash
# 実行場所の整理: ヘルパー gitea_sandbox.py は dotfiles リポジトリの作業ツリーにある（スキルには配備されない）。
# 並列 Gitea を足す対象リポジトリ（TARGET）は別のディレクトリ。ヘルパーは絶対パスで呼び、
# 状態ファイルは TARGET の .tmp/ に置く（TARGET で作業するエージェントの囲いの内側に閉じる）。
DOTFILES=/path/to/dotfiles      # test/helpers/gitea_sandbox.py を含む dotfiles の作業ツリー
TARGET=/path/to/target-repo     # 第 2 リモート `gitea` を並走させる対象リポジトリ
STATE="$TARGET/.tmp/gitea-sandbox"
cd "$TARGET"                    # 以降のコマンドはすべて TARGET を作業ディレクトリにして実行する

# 1. 専用 Gitea コンテナを無人起動（owner / ai-bot / $STATE/profiles.json を自動生成）
#    ランナー不在のローカル検証コンテナ全体で Actions を切るなら `--disable-actions` を付与可能
python3 "$DOTFILES/test/helpers/gitea_sandbox.py" up \
  --state-dir "$STATE" \
  --container tachy-gitea-dev

# 2. TARGET に第 2 リモート `gitea` を追加し、初回設定を 1 コマンドで完結させる
#    - `--cwd "$TARGET"`: 対象は dotfiles ではなく TARGET（`--cwd` の既定はカレントなので、TARGET で実行すれば `.` と同じ）
#    - `--init-profile {sterile,raw-data,daemon,scheduled}`:
#        ベース枝へゴールポスト 4 種の `.gitea/CODEOWNERS` を初期配置・コミット → `gitea` 登録＆push →
#        pre-receive hook・Branch Protection 適用 → ローカル `tachy.sandboxProfile` / `tachy.surpriseMode`
#        （任意 `--surprise {off,observe,enforce}`、未指定時 `observe`、単調非弱体化を強制）まで一括整合する
#    - `--disable-actions`:
#        Gitea リポジトリ設定 API で `has_actions: false` を設定する。ランナー不在のローカル Gitea で
#        リポジトリに `.gitea/workflows/*.yml` が既にある場合の Actions `pending` と Commit Status API の
#        衝突による Auto-Merge 停止を防ぐ
python3 "$DOTFILES/test/helpers/gitea_sandbox.py" attach \
  --state-dir "$STATE" \
  --cwd "$TARGET" \
  --remote gitea \
  --base develop \
  --init-profile sterile \
  --disable-actions

# 3. 診断と日常の tachy 操作（対象は TARGET。`--cwd "$TARGET"` を明示するか、TARGET で実行する。
#    --profiles で TARGET/.tmp 内のプロファイルを渡し、--remote gitea を指定）
GITEA_OWNER_TOKEN="$(cat "$STATE/owner.token")" \
  tachy --profiles "$STATE/profiles.json" doctor --cwd "$TARGET" --remote gitea

tachy --profiles "$STATE/profiles.json" start my-task --cwd "$TARGET" --remote gitea
# （worktree 内での実装・コミット後、worktree には gitea が記録済みなのでそのまま提出可能）
tachy --profiles "$STATE/profiles.json" finish \
  --cwd "$TARGET/.tmp/worktrees/my-task" \
  --title "feat: ..." \
  --summary "..."

# 4. 使い終えたらコンテナと一時プロファイルを削除（必要なら TARGET で `git remote remove gitea`）
python3 "$DOTFILES/test/helpers/gitea_sandbox.py" down \
  --state-dir "$STATE"
```

- **ポイント**:
  - `~/.config/ai-pr/`（pi の `path` deny 保護対象）を一切触らず、`--profiles "$STATE/profiles.json"`（`$TARGET/.tmp/gitea-sandbox/profiles.json`）で完結するため、エージェントは 1 回も権限プロンプトを出さずに並列 Gitea リモートを運用できる。
  - `--init-profile` なし（従来どおり `.gitea/CODEOWNERS` を事前にコミットしてから `attach` のみ実行）もそのまま後方互換で使える。
  - `--init-profile` は初回配置時にベースブランチへ `.gitea/CODEOWNERS` を単独コミットする。未配置リポではベースブランチをチェックアウトした本体リポジトリ（linked worktree から呼ぶ場合は `--cwd <本体ルート>`）で実行すること。`block-protected-branch` 等の `pre-commit` hook でベース枝への直コミットを禁止しているリポジトリでは hook を迂回せずロールバック停止するため、先に PR 経由等で `.gitea/CODEOWNERS` をベース枝へ配置してから `--init-profile` を再実行する（配置済みなら自動で `skipped_existing` になり他ブランチ上でもそのまま完走する）。
  - `--init-profile` は `tachy` と同じ単調非弱体化ルール（既存の `tachy.sandboxProfile=raw-data` からの変更拒否、`tachy.surpriseMode` の `enforce -> observe/off`・`observe -> off` 格下げ拒否）を副作用の前に fail-closed で検証する。`enforce` 維持で再実行する場合は `--surprise enforce` を明示する。
