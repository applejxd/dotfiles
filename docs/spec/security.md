# セキュリティ機能

## 概要

この文書は**何を守り、なぜその方式にしたか**を定義する。導入・復旧の手順は各リンク先に置く。

| 知りたいこと | 参照先 |
| --- | --- |
| 新しい機械での初回導入（2 フェーズ bootstrap） | [README](../../README.md#初期化と適用2-フェーズ-bootstrap) |
| age 鍵の作成・バックアップ・復旧 | [秘密情報の管理セットアップ（sops + age）](sops-age.md) |
| `bw` が見つからない・復号できないとき | [トラブルシューティング](troubleshooting.md) |

### 目次

- [秘密情報の管理](#秘密情報の管理)（[保護対象と置き場所](#保護対象と置き場所) / [SSH 公開鍵の追加](#ssh-公開鍵の-authorized_keys-への追加) / [Hugging Face login](#hugging-face-のトークンの-login) / [脅威と守らないもの](#脅威と守らないもの)）
- [Bitwarden連携](#bitwarden連携)（[age 秘密鍵の扱い](#age-秘密鍵の扱い) / [廃止した仕組み](#廃止した仕組み-chezmoi-本体の-age-暗号化)）
- [全リポジトリ共通の Git hook](#全リポジトリ共通の-git-hook)
- [AI エージェントの実行境界（Ubuntu / WSL）](#ai-エージェントの実行境界ubuntu--wsl)（[何を守り、何を守らないか](#何を守り何を守らないか) / [端末の反映と安全更新の境界](#端末の反映と安全更新の境界)）

## 秘密情報の管理

公開リポジトリに秘密を置かずに dotfiles を共有するため、秘密は Bitwarden と
sops (age) に置き、リポジトリにはそれを引くテンプレートと暗号文だけを置く。

### 保護対象と置き場所

| 秘密 | 置き場所 | 展開先 |
| --- | --- | --- |
| Git の `user.name` / `user.email` | Bitwarden の Login 項目 `gitconfig`（Username と、カスタムフィールド `email`） | `~/.config/git/user` |
| sops 用の age 秘密鍵 | Bitwarden の Secure Note `SOPS age identity personal`（ノートに鍵の行） | `~/.config/sops/age/keys.txt`（mode 600） |
| 専用 GitHub App（`applejxd-dotfiles-ai`）の設定と秘密鍵 | Bitwarden の Secure Note `dotfiles-ai-github-app`（ノートに PEM 本文、カスタムフィールド `app_id`・`installation_id`） | `~/.config/dotfiles-ai/app.json`・`~/.config/dotfiles-ai/app.pem`（mode 600、初回のみ展開） |
| Web 検索の API キー（Brave・Exa・Tavily・OpenAlex） | Bitwarden の Login 項目 `websearch-<名前>`（Password 欄） | `~/.config/agents/websearch-keys.json`（`apply` が核の `sync-keys` で作る。[仕様](web-search.md#鍵)） |
| Hugging Face のアクセストークン | Bitwarden の Login 項目 `huggingface-token`（Password 欄） | `~/.cache/huggingface/token`（`apply` が `uvx hf auth login` で作らせる。[仕様](#hugging-face-のトークンの-login)） |
| プロジェクトの API キー | 各プロジェクトの `.env.json`（sops で暗号化してコミット） | ファイルには出さない。mise がプロジェクト内でだけ環境変数に載せる |
| sudo パスワード | どこにも保存しない | スクリプトの `sudo -v` が実行時に尋ねる（`home/.chezmoitemplates/sudo-keepalive.sh.tmpl` を使うスクリプトと、短い `130` の先頭の `sudo -v`。変数に持たない） |

Bitwarden 由来のファイルを展開するのは、ユーザ名が `applejxd` の機械だけ。
それ以外のユーザでは `.chezmoiignore.tmpl` が外す。

- Git の user 情報と GitHub App の鍵（`~/.config/dotfiles-ai/`）は、Bitwarden を使える個人機で初回のみ展開する。`pib` と権限ポリシーで鍵の直接読み書きを拒否する。
- Gitea の平文 PAT は chezmoi で配備しない。未移行機に残る旧認証先は適用時に削除し、それまでは隠蔽を維持する。
- age 秘密鍵は Ubuntu / WSL / macOS だけ。Windows native では `.config/*` の除外に
  入ったままにしている（Windows で sops を使っていないため）

Windows は `.config/*` を丸ごと除外しているので、`.chezmoiignore.tmpl` は
`!.config/git/` で**ディレクトリだけ**を戻している。`!.config/git/**` で中身まで
戻すと、「一度だけ展開する」除外が打ち消され、`apply` のたびに Bitwarden を引く
（`!` の取り消しはすべての除外より優先される）。

### Gitea の認証

`tachy` は認証済みの `gt`（gitea-cli）を T3 Code の PR / Issue 監視と共用する。`tachy` の既定経路は `gt api` を呼び、トークン値を取得・保持しない。

- **発行と操作:** 人間が Gitea で操作主体の資格情報を発行し、`gt` にログインする。通常は本人、分離が必要なら専用ボットを `GITEA_CLI_USER` で選択する。Git の HTTP(S) 認証にも同じアカウントを設定する。
- **最小スコープ:** `tachy` に使う PAT（個人用アクセストークン）は `read:user` と `write:repository`。保護の変更には別途 repo の管理者権限が必要。監視等の他用途は必要なスコープを個別に確認する。
- **保管:** OS キーリングを標準とする。`~/.config/gitea-cli` と Windows / macOS の対応する設定先は、権限ポリシーでエージェントによる直接読み書きを拒否する。明示 PAT 指定は E2E や個別上書き用で、既存の `gitea-flow/token` は `gt` が使えない場合だけ参照する。
- **更新・失効:** 人間が `gt auth login --host <URL>` で更新し、Gitea 側で古い PAT を失効させる。漏えい時は先に失効させる。コマンドと診断は [Gitea セットアップ手順](../../home/dot_agents/skills/ai-pr-pipeline/references/gitea-setup.md) を参照する。

### SSH 公開鍵の authorized_keys への追加

`applejxd` の機械で、`hostname` と同名の Bitwarden の **SSH 鍵項目**（種別 SSH key）があるとき、その
**公開鍵だけ**を `~/.ssh/authorized_keys` へ追加する。スクリプトは
`400_unix/run_after_440_authorized_keys.sh.tmpl`（Ubuntu / WSL / macOS）と
`300_windows/run_after_348_authorized_keys.ps1.tmpl`（Windows）で、`apply` のたびに走る。

| 条件 | 動作 |
| --- | --- |
| `bw` が無い・`BW_SESSION` が未設定・ロック中 | 何もしない（apply を入力待ちにしない）。有効にするには `export BW_SESSION="$(bw unlock --raw)" && chezmoi apply`（PowerShell は `$env:BW_SESSION = (bw unlock --raw)`） |
| 項目の名前が hostname と（大文字小文字を無視して）一致する SSH 鍵が 0 件・2 件以上 | 何もしない。ちょうど 1 件のときだけ使う |
| `publicKey` が無い・形式が違う | 何もしない（`ssh-ed25519` / `ssh-rsa` / `ecdsa-sha2-*` / `sk-*` の 1 行だけ受け付ける） |
| 鍵の本体（種類 + base64）が既にある | 何もしない（コメントが違っても重複させない） |
| それ以外 | 末尾へ `種類 base64 hostname` を追記する。既存の行は書き換えず、削除もしない |

- hostname は `chezmoi` の `.chezmoi.hostname`（最初の `.` まで）。FQDN で項目を作った場合は一致しない
- 秘密鍵は読まない。`bw list items` の JSON は変数の中だけに置き、ファイルにもログにも出さない
- Unix では `~/.ssh` を 700、`authorized_keys` を 600 にする。Windows は BOM なしの UTF-8 で追記する
- **Windows で管理者グループの利用者**は、既定の `sshd_config` が `%ProgramData%\ssh\administrators_authorized_keys` を使い `~/.ssh/authorized_keys` を読まない。
  そのため `348` はそちらにも追記する。ACL は SYSTEM と Administrators のみ（sshd の StrictModes の要件）で通常権限は中身を読めないので、
  処理済みの鍵の指紋（`SHA256:`、`ssh-keygen -l` と同じ形式）を `%ProgramData%\dotfiles\admin-authorized-keys.fp`（Users は読み取りのみ）に残し、
  **指紋が新しいときだけ UAC を 1 回出す**（初回・鍵の差し替え。通常の apply は UAC なし）。昇格子は 309 と同じ SHA-256 照合つきのブートストラップで、
  検証した 1 行だけを受け取り、ACL を絞ってから重複を判定して追記する。記録は UAC を省くための高速化で、実ファイルとの一致は見ない
  （管理者側のファイルを消したときは `DOTFILES_RESYNC_ADMIN_KEY=1` で記録を無視して再同期する）。古い鍵は消さない
- `bw` の SSH 鍵項目（種別 5）の JSON が `sshKey.publicKey` を持つことは、`bw` 2026.9.1 のバイナリ内の定義でのみ確認した。
  実際の項目での動作は未確認

#### macOS の SSH サーバ（リモートログイン）

`200_mac/run_once_after_250_defaults.sh.tmpl` が、リモートログインを有効にする（既に有効なら何もしない）。
公開鍵は上の `440` が足す。**パスワード認証の無効化など `sshd_config` の締め付けは、ここでは行わない**（macOS の既定のまま）。

- 判定は `launchctl print system/com.openssh.sshd`。有効にする手段は、まず `systemsetup -setremotelogin on`
- `systemsetup` は、実行元のターミナルに**フルディスクアクセスが無いと失敗する**（`Turning Remote Login on or off requires Full Disk Access privileges`。
  [Alan Siu、2020-09-02](https://www.alansiu.net/2020/09/02/scripting-ssh-off-on-without-needing-a-pppc-tcc-profile/)）。
  失敗したときは、回避策として `launchctl load -w /System/Library/LaunchDaemons/ssh.plist` で daemon を直接読み込む（同記事）。
  この場合、システム設定の「リモートログイン」のスイッチの表示が、再起動まで追従しないことがある（同記事のコメント。この仕組みでの実機の確認は未実施）
- どちらも失敗したら警告だけ出して続ける（`run_once_` なので再実行はされない。手動: システム設定 > 一般 > 共有 > リモートログイン）

### Hugging Face のトークンの login

`applejxd` の機械で、Bitwarden の Login 項目 `huggingface-token` の Password 欄にあるトークンを使い、`uvx hf auth login --token …` を実行する。
スクリプトは `400_unix/run_after_442_hf_login.sh.tmpl`（Ubuntu / WSL / macOS）と
`300_windows/run_after_352_hf_login.ps1.tmpl`（Windows）で、`apply` のたびに走る（ログイン済みなら何もしない）。

**Bitwarden の項目**（トークンはこの形で保存する）:

| 欄 | 値 |
| --- | --- |
| 種別 | Login |
| 名前 | `huggingface-token`（完全一致。大文字小文字は無視。`huggingface-token-old` のような部分一致の別項目は数えない） |
| ユーザー名 | 任意（Hugging Face のユーザー名。スクリプトは読まない） |
| パスワード | アクセストークン（`hf_` で始まる User Access Token）。前後の空白と改行は落とす |
| URI | 任意（`https://huggingface.co`） |
| メモ | 任意（トークンの名前・権限・作成日・期限の控え） |

- トークンは [Hugging Face の設定画面](https://huggingface.co/settings/tokens)で作る。権限は用途に絞る（モデルやデータの取得だけなら Read）。
  組織のトークン（`api_org_…`）は `hf` が拒否する
- Secure Note や SSH 鍵など Login 以外の種別は数えない。同名の Login が 2 件以上あるときは曖昧なので使わない（1 件に減らす）
- **通常ログインの項目とは分ける**。Hugging Face のアカウントのログイン（名前 `huggingface` など。Password はアカウントのパスワード）とは別の項目にする。
  スクリプトは名前が `huggingface-token` と完全に一致する項目だけを見るので、通常ログインの項目は読まない。
  カスタムフィールドで 1 項目にまとめる方式は採らない（アカウントのパスワードと同じ JSON を読むことになり、既存の項目名を決めておく必要もある。トークンの入れ替えも独立してできる）

| 条件 | 動作 |
| --- | --- |
| 保存先（`HF_TOKEN_PATH` → `HF_HOME` → `XDG_CACHE_HOME` → `~/.cache/huggingface/token`）に空でないファイルがある | 何もしない（ログイン済み。`bw` も呼ばない） |
| `bw`・`uvx`（Unix は `jq` も）が無い・`BW_SESSION` が未設定・ロック中 | 何もしない（apply を入力待ちにしない）。有効にするには `export BW_SESSION="$(bw unlock --raw)" && chezmoi apply`（PowerShell は `$env:BW_SESSION = (bw unlock --raw)`） |
| 名前が `huggingface-token` の Login 項目が 0 件・2 件以上 | 何もしない |
| Password 欄が `hf_` + 英数字の形ではない | 何もしない |
| それ以外 | `bw sync` の後に `uvx hf auth login --token <トークン>` を実行する。失敗しても apply は止めない（出力に含まれうるトークンは `***` に伏せる） |

- トークンを取り直す（Bitwarden 側で差し替えた）ときは `DOTFILES_RESYNC_HF_TOKEN=1 chezmoi apply`（PowerShell は `$env:DOTFILES_RESYNC_HF_TOKEN = '1'`）
- 保存は `hf` に任せる。スクリプトはトークンをファイルにもログにも書かない。`--add-to-git-credential` は付けない
  （平文の `~/.git-credentials` を作らせない。git で Hub を直接使うなら、手元で `hf auth login --add-to-git-credential` を打つ）
- **ログイン済みの判定を自前で持つ理由**: `hf auth login --token` は、ログイン済みでも毎回 Hub へ通信して保存し直す
  （`--force` の「ログイン済みならやめる」は、トークンを渡さない対話のログインだけに効く。huggingface_hub 1.7.1 の `login()`）。
  そのため保存先のファイルを見て、通信せずに判断する
- `hf` は PyPI の `hf`（Hugging Face, Inc. が出している公式のパッケージ。`huggingface_hub` と同じ版に固定されている。2026-11-03 の `uvx hf` は 2.4.0）。
  `uvx` は版を固定しないので、ログインのたびに新しい版を解決する
- **受容している点**: `hf auth login` の入口は `--token` 引数だけ（標準入力・環境変数の口が無い。2.4.0 の `--help`）。
  そのため、ログインの数秒のあいだ、トークンが同じ機械の他のプロセスから見える（`ps`・タスクマネージャ）。個人の機械の前提
- 実測（2026-11-03、Ubuntu）: 架空のトークンで `uvx hf auth login --token …` は `Invalid user token.` で終了コード 1、何も保存しない
- Windows 版は、WSL から呼ぶ Windows PowerShell 5.1（2026-11-03）で、偽物の `bw`・`uvx`（`.cmd`）を使って確かめた:
  成功・失敗（トークンを伏せて出す）・`bw` が標準エラーに警告を出しても止まらない・ログイン済み・`DOTFILES_RESYNC_HF_TOKEN=1`。
  この確認で、Stop のまま `2>$null` や `2>&1 | Out-String` を使うと、PowerShell 5.1 は標準エラーの 1 行で例外にして止まり、
  Out-String が作る ErrorRecord の体裁はトークンを途中省略して伏せ字を漏らすことが分かった。
  そのため外部コマンドは `Invoke-Native`（呼ぶ間だけ Continue、出力は行の文字列）を通す
- **未検証**: 本物のトークンでのログイン、実際の Bitwarden の項目との組み合わせ、Windows での `uvx hf` の実行
- **エージェントの読み取り拒否**: `~/.cache/huggingface/token` と `stored_tokens` は、permission-system の規則と囲い（`pib`）の `hide` に入れてある

### 脅威と守らないもの

| 防ぐ | 防がない |
| --- | --- |
| 公開リポジトリからの個人情報・鍵の流出 | 侵害済みの PC からの読み出し（隔離する仕組みではない） |
| 平文 `.env` の誤コミットと放置 | プロジェクト内で起動した子プロセスへの API キーの継承。**pi や他のエージェント CLI をプロジェクト内で起動すると、それらにも API キーが渡る** |
| AI エージェントによる age 鍵の読み出し（`~/.config/sops/age` を permission-system の規則と囲い（`pib`）で拒否。2026-11-22 に規則を足した） | エージェント以外のプロセス（利用者のシェルなど）による読み出し |

### ツールの役割

| ツール | 役割 |
| --- | --- |
| SOPS + age | API キーの暗号化 |
| mise | プロジェクト入退場時の自動ロード・アンロード |
| Bitwarden Password Manager | age 秘密鍵と Git の user 情報の保管 |
| chezmoi | 新しい環境で Bitwarden から秘密を展開する |

Bitwarden Secrets Manager の `bws` は使用しない。

## Bitwarden連携

- **`bw` は事前に入れなくてよい。** `chezmoi apply` の途中で Windows は Winget
  （`Bitwarden.CLI`）、Unix は mise（`npm:@bitwarden/cli`、個人用ユーザのみ）が入れる。
  Ubuntu の snap 版は動作しないため使わない
- **そのため新しい機械では 2 フェーズになる。** 1 回目の `apply` の時点では
  `bw` もセッションも無く、Bitwarden 由来のファイルは飛ばされる。`bw` が入った後に
  `BW_SESSION` を渡して 2 回目の `apply` をすると展開される。
  Docker 上でスタブの `bw` を使って流れを検証している
  （[bootstrap モード](testing.md#bootstrap-モード)）
- **`BW_SESSION` が無い間は展開しない。** セッションが無いと chezmoi が
  `bw unlock` を走らせ、未ログインの環境では `You are not logged in.` で
  `chezmoi apply` 全体が止まる。飛ばして次回に回すほうが安全
- **一度展開したら二度と評価しない。** 展開先が既にあれば `.chezmoiignore.tmpl`
  が外す。毎回 Bitwarden を引くと、`chezmoi diff` や日常の `apply` のたびに
  アンロックが要る。代わりに、Bitwarden 側の値を変えても自動では反映されない
- **`private_user.tmpl` は `bw` が PATH に無ければ空を描画する。** セッションだけ
  あって `bw` が無い状況でもテンプレート評価で止まらない
- **`bitwarden.unlock = "auto"`** は `bw` がある状態で `chezmoi init` したときだけ
  `chezmoi.toml` に入る。`BW_SESSION` が無いときに chezmoi が自分でアンロックし、
  終了時に再ロックする設定だが、上の除外があるため今のテンプレートでは
  セッション無しで Bitwarden を引く経路は無い
- **項目は名前で引く。** 同じ名前の項目が 2 つあるとテンプレート評価が失敗する

### age 秘密鍵の扱い

- **SOPS 用の age 秘密鍵を、同じ age 鍵で chezmoi 暗号化しない。** 復号に要る鍵が
  暗号化ファイルの中にある循環になる。そのため Bitwarden テンプレートから生成する
- **展開先は `private_` 接頭辞で置く。** chezmoi が秘密ファイルとして扱い、mode 600 になる
- **鍵そのものは画面にもログにも出さない。** 鍵の確認は公開鍵（`age1...`）を
  再計算して比べる。手順は [秘密情報の管理セットアップ（sops + age）](sops-age.md)

### 廃止した仕組み: chezmoi 本体の age 暗号化

chezmoi 本体の age 暗号化（`~/.config/chezmoi/key.txt` と `.chezmoi.toml.tmpl` の `encryption = "age"`）は使わない。
既存マシンに `~/.config/chezmoi/key.txt` が残っていても `chezmoi apply` は削除しないので、不要であれば手動で削除する。
廃止の経緯は [セキュリティ仕様の経緯メモ](../research/chezmoi/security-spec-notes.md)。

## 全リポジトリ共通の Git hook

`pre-commit install` 未実施のスクラッチ・新規リポジトリでも秘密混入を防ぐため、`~/.config/git/config` の `core.hooksPath = ~/.config/git/hooks` で共通ディスパッチャ（`home/dot_config/git/hooks/`）を配備する（Windows も `.chezmoiignore.tmpl` の `!.config/git/hooks/**` で配布）。

- **`pre-commit`**: ① 秘密・鍵ファイル名（`.env` / `.env.*` / `*.env` / `*.pem` / `*.key` / `*.p12` / `*.pfx` / `.netrc` / `.pypirc` / SSH 秘密鍵。`*.example`・`*.sample`・`*.template`・`*.dist`・`*.schema` 接尾辞は除外）のステージ拒否、② 追加行のマージコンフリクトマーカー（`<<<<<<<` / `>>>>>>>`）検出、③ `gitleaks` 導入時はステージ差分の秘密スキャン（未 `mise trust` ディレクトリで shim が落ちないよう `mise which gitleaks` 等で実体バイナリを解決）。
- **`commit-msg`**: AI ツールの典型共同著者タグ・noreply メール・宣伝フッターの混入拒否（人間の `Co-Authored-By` は通す）。
- **`pre-push`（push 先のガード。[ADR-0047](../adr/0047-fast-pr-conformance-contract-and-single-skill-ssot.md) §2）**: 意図しない repo への push（他人の repo、会社と私物の取り違え）を止める。CI の品質ゲートとは別の関門である。
  - 判定: git が渡す push 先 URL（`$2`。`pushInsteadOf` の書き換え後。試験で確認）の持ち主が、global・system の git 設定（`~/.config/git/config` と、それが include する `config.local`）の `pushguard.allow` に無ければ拒否する。`git config --show-scope` で scope が `global`・`system` のものだけを読む（`--global` は、実機にある空の `~/.gitconfig` を優先して XDG 側を読まないため使わない。実測）。値は `<host>/<owner>/`（host 全体は `<host>/`。スキームは無視、大文字小文字は区別しない。SSH の host 別名は、URL に書かれた別名のまま足す）。repo 側の設定（`.git/config`）と、`-c`・`GIT_CONFIG_COUNT` で足した許可リストは読まない。
  - 置き場: 個人の機は `github.com/applejxd/` を既定で持つ（`config.tmpl`）。NAS の Gitea や会社の org など公開リポジトリに書けない値は、機ごとの `~/.config/git/config.local` の `[pushguard]` に足す（[置き場の一覧](shell.md#マシン固有の設定の置き場)）。会社の機は既定を持たず、足すまでネットワーク宛の push はすべて拒否する。会社の機は、`chezmoi init` の質問（[data] `pushguard_allow`。[会社機の対話設定](development.md#会社機の対話設定chezmoi-init---prompt)）でも足せる。答えは `config.tmpl` が検証して `allow` へ展開し、形の違うものと host 全体は捨てる。`chezmoi.toml` は AI の書き込みを path で止めていない。展開は人間専用の生 `chezmoi apply` または明示指示を受けた安全更新を通る（受容）。`config.local` と `hooks/` への AI の書き込みは、既存の `path_write` deny が止める。
  - 対象外・拒否側: ローカルのパス（`:` を含まない相対のパスを含む）・`file://`・ループバック（`localhost`・`127.0.0.1`・`[::1]`。使い捨ての Gitea などへの push を止めない）は対象外。userinfo（`evil@host`）・scp 形式・ポートの違い・前方一致（`applejxd-evil`）・ホスト偽装・`..`・`%`・バックスラッシュ・`#`・`?`（authority の偽装）は、正規化して照合するか、判定せず拒否する（判定表は `test/test_git_global_hooks.py`）。
  - 残余（受容）: 利用者の `git push --no-verify`（AI は方針で止まる）、repo 側の `core.hooksPath` による共通フックの上書き（Husky など）、`pull_request_merge` の `repository` 引数による他 repo の API マージ（push ではなく、権限エンジンは MCP を名前単位でしか判定しない。最後は使うトークンの権限）。T3 の `pull_request_create` の push は git の CLI で行われ、**Full access のスレッドではこのフックを通って止まる**（2026-12-20、T3 0.1.17-fork.1・provider pi で実測）。**Full access 未満（`auto-accept-edits`）のスレッドでは、承認の質問（push 先は表示されない）の後にフックが実行されず、保有しない宛先にも push できた**（実測。原因は、pi の MCP クライアントが承認の質問を出せず、T3 がフックを無効にして push する仕様）。T3 fork に、承認を求められないとき push せず失敗させる修正を入れた（2026-12-20、fork の `stable` に取り込み済み。`0.1.17-fork.2` として配置し、2026-12-21 に実機で確認した: Full access 未満の `pull_request_create` は、push も PR 作成もせず失敗する）。Full access の経路は変わらない。
- **ローカル hook と `.pre-commit-config.yaml` へのチェイン委譲**: `core.hooksPath` 単独では各リポジトリの `.git/hooks/` が無視され、`pre-commit install` も `core.hooksPath` 設定下では拒否されるため、クライアント/サーバー標準 21 種のディスパッチャを用意して `<git-dir>/hooks/<hook>`（worktree では `<git-common-dir>/hooks/<hook>` も）へ `exec` 委譲し、`pre-commit` / `pre-push` でローカル hook 未設置かつ `.pre-commit-config.yaml` がある場合は `pre-commit hook-impl` へ自動フォールバックする（`pre-commit` 未導入時は警告を出して続行。明示インストールしたい場合は Unix: `GIT_CONFIG_GLOBAL=/dev/null uv run pre-commit install`、PowerShell: `$env:GIT_CONFIG_GLOBAL='NUL'; uv run pre-commit install; Remove-Item Env:GIT_CONFIG_GLOBAL`）。なお Husky v9 等のリポジトリローカル `core.hooksPath` が設定されているリポジトリでは Git の仕様上ローカル設定が優先される（既知の限界）。
- **改ざん・回避防止**: `~/.config/git/hooks` は `runner.toml` の `visible.read` と `pi-permission-policy.json` の `path_write` deny に入れ、AI による `git commit --no-verify` / `-n`（メッセージ本文に `' -n '` を含む場合は `-F <file>` を使う）および `git -c core.hooksPath=...` の回避も `pi-permission-policy.json` と `cc-safety-net` で止める（`git config` 書き込み自体は既存の `git config*` deny でブロック済み。Git の parse-options 省略形 `--no-veri` 等や環境変数 `GIT_CONFIG_COUNT` / `--config-env` 経由のオーバーライドは未網羅の残余リスクとして受容）。ブランチ保護や `.ps1` BOM などリポジトリ固有の規約は共通 hook には入れず、各リポジトリの `.pre-commit-config.yaml` に置く。

## AI エージェントの実行境界（Ubuntu / WSL）

pi の実行境界は、判断の層（`pi-permission-system`・`cc-safety-net`）と、コマンドの実行だけを bwrap で包む囲い（`pib`）の 2 つ。
構成の全体は [サンドボックス（総覧）](sandbox/index.md)、囲いの仕様は [pi-sandbox-runner](sandbox/pi-sandbox-runner.md)。ここでは要点だけを書く。
旧来の自作の境界（`pis`・Fence・認証ブローカー・OpenCode の `ocs`）は撤去した（[ADR-0037](../adr/0037-retire-custom-profile-and-other-harnesses.md)）。

- **最優先**: 本物の認証情報（`~/.ssh`・`~/.aws`・トークン）を、エージェントが実行するコマンドから隠す。囲いは読み取りを許可リスト型にする
- **次に**: 書き込める範囲を作業ツリーと必要な場所に絞る
- **守らないこと**: 内側で許された操作の中身の妥当性（認証済みの操作の範囲は PAT・IAM・ブランチ保護が決める）、ワークスペースの中（`.env` など）
- pi 本体・LLM の認証・拡張・MCP は囲いの外で動く（信頼するコード）。ファイルの道具（`read`・`write`・`edit`）は囲いの外で、権限の層がパスで判定する
- 権限の判定（permission-system・cc-safety-net）は境界ではなく、うっかり防止。**列挙型の規則では任意コード実行の権限境界を作れない**

### 何を守り、何を守らないか

囲いの守る・守らないは [pi-sandbox-runner の限界](sandbox/pi-sandbox-runner.md#保証しないこと限界) のとおり。
permission 規則のうち**ワークスペース内を対象とするものは「ツール操作上の禁止」にすぎない**。
`read` / `edit` ツールは止まるが、囲いの外の shell からは同じ対象へ届く。誤操作の抑止にはなるが、任意コードに対する保護ではない。

### プロジェクトごとの追加の許可

囲いの内側に見せる場所は、利用者が `~/.config/pi-sandbox/runner.local.toml` に足す（[導入と確認](sandbox/pi-sandbox-runner.md#導入と確認)）。
プロジェクトの `.pi/` に置いた設定は、`pib` では読まない（`--no-approve`）。

**承認は取らない。** 精査していないリポジトリが自分で境界を広げることは、非目的にしている。

### 受容しているリスク

- 未コミット・未追跡・ignored のファイルは失いうる
- ローカルの Git 履歴も失いうる（`.git` は書き込み可能領域の中）
- 信頼済みリモートへ push 済みの内容は、**ローカルの破壊だけでは**失われない（復旧にはリモート側の保持と可用性が要る）

### 端末の反映と安全更新の境界

**端末反映はコードをホスト権限で動かす操作である。** 生の `chezmoi apply` / `update`、複数端末の `mise run fleet-update`、リモート保護を変える `tachy init --apply` は人間専用とする。

エージェントが `mise run safe-update` を使える条件は [ADR-0050](../adr/0050-allow-agent-safe-update-with-hardened-boundary.md) に従う。

- **配布元**: `.github/CODEOWNERS` の保護核は `main` への統合前に Code Owner が審査する。`.chezmoiscripts/`、`.chezmoiremove`、mise タスク、実行テンプレート、シェル起動設定、Git hooks、ランチャー、`home/dot_config/agents/`、zsh 補完 `_krun` が対象に入る。
- **実行入口**: `apply-main` は既定の本体のクリーンな `main` から、信頼済みの `origin` を今回 fetch して fast-forward 可能な更新だけを適用する。POSIX は実 UID のホームとの一致を検証する。任意の source、宛先、対象 SHA は指定できない。
  `origin` の URL は `github.com/applejxd/dotfiles` の正規形式だけを許可する。SSH のホスト別名など、許可リストにない URL では停止する（fail-closed）。
- **実行の意思**: 利用者の明示指示が必要。シェルの許可判定は明示指示を検証しない。指示がなければ準備完了だけを報告する。

隔離プレフライトは構成の破損を検出するものであり、セキュリティ境界ではない。`modify_` やテンプレートの実行もあるため、未審査の作業コピーには使わない。端末上の既存設定とツールチェーンは信頼済みであることが前提となる。

次の残余リスクを受容する。

- 保護核の外にある `*.tmpl` は適用時に評価され得る。
- 低頻度の起動設定 `dot_vimrc`、`dot_tmux.conf`、`dot_gdbinit`、`dot_latexmkrc`、`dot_xsession*`、`AppData/Roaming/Keyhac/` は保護核に含めない。
- `PATH`、`XDG_CONFIG_HOME`、`mise.local.toml`、gitignore 対象によるローカルの上書きは、保護核やクリーン判定では検出できない。
- 従来の bash 許可判定では `chezmoi init`、`mise exec -- chezmoi apply`、実行ファイルのフルパス指定を網羅しない。これらはエージェントの許可された更新手段ではない。
- シェルの文字列照合では `mise run 'fleet-*'` のようなタスク名グロブや引用符によるタスク名の分割を防ぎきれない。`mise trust` 済みの作業ツリー内での `mise.toml` の差し替えも検出しない。

> **`chezmoi diff` を最初の審査に使わないこと。** テンプレートを評価するため
> `output` 関数が外部コマンドを実行する。`git diff` も外部 diff・textconv・
> pager の設定次第で外部プログラムを起動し、その設定は作業コピー側から
> 変更できる。
>
> 1. まずテンプレートを評価せず、データとして読む
> 2. テンプレートと参照先の審査が済んでから `chezmoi diff` を使う

**未審査の作業コピーを開くときは、project trust（作業先の `.pi/` の拡張・MCP・設定を読むかの確認）に従うこと。**
素の `pi` は信頼の確認が出るので、精査するまで許可しない。`pib` は作業先の `.pi/` を常に読まない（`--no-approve`）。

## セキュリティ要件

- Bitwardenマスターパスワードの安全な管理
- age鍵の適切な保管（秘密鍵は Bitwarden の Secure Note に保存）
- 定期的なパスワード・キーのローテーション
- `BW_SESSION`環境変数の取り扱いに注意（展開が済んだら `unset BW_SESSION` してよい）
- API プロバイダ側でも、プロジェクトごとに API キーと利用上限を分ける
