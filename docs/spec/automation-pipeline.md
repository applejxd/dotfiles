# main への自動統合と端末安全更新パイプライン

`ai/*` の PR は、3 OS CI と隔離スモークを通して `main` に統合する（[ADR-0049](../adr/0049-dotfiles-github-flow-single-main.md)）。端末への適用は統合と分離し、利用者が行うか、明示指示を受けたエージェントが本体 `main` で行う（[ADR-0050](../adr/0050-allow-agent-safe-update-with-hardened-boundary.md)）。

> **他のリポジトリ**: この文書は `dotfiles` の strict 運用を扱う。他のリポジトリは `tachy` のティアから選ぶ（[ADR-0048](../adr/0048-tachy-v2-tiered-pipeline.md)）。会社機から `dotfiles` への書き込みは行わない。

## 全体構成（5 段階）

| 段階 | 入口・仕組み | 人の操作 |
| --- | --- | --- |
| 1. 隔離 worktree で実装 | `origin/main` 基点の `ai/*` worktree → `mise run verify:all` ＋ 独立監査 → ローカル commit | 計画合意のみ |
| 2. PR 提出 | `tachy pr`（専用 GitHub App が `gitleaks` 走査・非強制 push・Auto-Merge 予約） | 不要 |
| 3. CI と権限境界 | `ci.yml` の `ci-gate` ＋ `main` の Ruleset ＋ `.github/CODEOWNERS` | 通常パスは**無承認**／保護パスは **PR Approve**／`.github/workflows/**` は**人手 push** |
| 4. 片付け | リモートは GitHub の自動削除と `cleanup-closed-ai-branch.yml`、ローカルは `tachy cleanup --worktrees` | 不要 |
| 5. 端末反映 | 本体 `main` で `mise run safe-update` | エージェントは利用者の明示指示がある場合のみ |

提出・片付けのコマンドと CI 失敗時の扱いは [開発ガイドのブランチモデル](development.md#ブランチモデルgithub-flow) を参照。

## 隔離スモーク検査（`scripts/isolated_smoke.py`）

実機の `$HOME` に触れず、使い捨てディレクトリで chezmoi の `init` → 1 回目の `apply` → 残差分 0 件の確認 → 2 回目の `apply` → 生成物の起動スモークを実行する。CI と安全更新のプレフライトが使う。検査項目の正本は [スクリプト](../../scripts/isolated_smoke.py)。

```bash
mise run smoke:isolated
# 既存の展開先（実 $HOME など）への非破壊ヘルスチェックのみ
uv run --no-project python scripts/isolated_smoke.py check-dest "$HOME"
```

- **見ない範囲**: `.chezmoiscripts/` の実実行（パッケージ導入・レジストリ・sudo）と `.chezmoiexternal` のネットワーク取得は除外する。スクリプト込みの初回導入は [Docker での cold start 検証](testing.md#docker-での-cold-start-検証) が担う。
- **advisory 警告**: `warning`（`t3-browser-apparmor`）は `ok: true` のままで、自動切り戻しを発動させない。`safe-update` は出力 JSON と `state.json` に、`fleet-update` はサマリ表の `WARNINGS` 列・標準エラー・JSON 出力に残す（対処は [AppArmor 設定](t3code-remote-access.md#linux非-wslubuntu-2310の-apparmor-設定)）。

## main への統合

CI の Linux・Windows・macOS ジョブは pytest の後に隔離スモークを実行し、結果を `ci-gate` に集約する（macOS ランナー未割り当て時の扱いは [CI 仕様](testing.md#3-os-の-github-actionsciyml-と-ci-gate)を参照）。

保護核の 73 パターンは [`.github/CODEOWNERS`](../../.github/CODEOWNERS) と [`scripts/ci_policy.py`](../../scripts/ci_policy.py) で一致させる。対象の変更は CI に加え Code Owner の通常 PR Approve が必要となる。`.github/workflows/**` を含む変更の push は人が行う。

## 端末の安全更新と自動切り戻し（`scripts/chezmoi_safe_update.py`）

各端末の本体リポジトリのルートで実行する。旧 `develop` など非 `main` ブランチの端末は、`git switch main` してから実行する。

```bash
# 隔離プレフライト → 本番 init/apply → 実機スモーク（失敗時は自動切り戻し）
mise run safe-update
# 事前確認のみ（実機 $HOME は変えず、隔離プレフライトと実行予定 scripts を表示）
mise run safe-update -- --dry-run
# scripts と externals を除外して管理ファイルだけ更新
mise run safe-update -- --exclude-scripts

# 人間専用: 記録（last_good_sha と直近の試行結果）の確認と手動の切り戻し
uv run --no-project python scripts/chezmoi_safe_update.py status
uv run --no-project python scripts/chezmoi_safe_update.py rollback                    # last_good_sha へ
uv run --no-project python scripts/chezmoi_safe_update.py rollback --to <commit-sha>
```

### 適用できる条件と承認

- `mise run safe-update`（`apply-main`）の適用元は本体 checkout の `main`、適用先は `Path.home()` に固定する（POSIX では実 UID のホームと実パスが一致しなければ拒否する）。linked worktree・detached HEAD・非 `main` は拒否し、信頼済み `origin` から取得した `origin/main` へ fast-forward できるときだけ進む（[ADR-0050](../adr/0050-allow-agent-safe-update-with-hardened-boundary.md)）。
- エージェントは利用者の明示指示がある場合だけ、引数なしか `--dry-run` / `--exclude-scripts` の組合せで実行する（[bash 許可形](agent-config-generation.md#permission-system-の設定)）。`status` / `rollback` の直接実行と `fleet-update` は人間向け。
- 隔離プレフライトは構成の破損を見つける検査であり、セキュリティ境界ではない。適用を許す条件は [セキュリティ仕様](security.md#端末の反映と安全更新の境界) に置く。
- 本番の `chezmoi init` / `apply` は `--no-tty` で進むが、配下の scripts には `sudo -v` を呼ぶものがある。Unix の対話端末で `sudo` を使うスクリプトがあり未認証なら、適用前に `sudo -v` を求め、認証できなければ実機に触れず終了する（非対話端末では事前認証をしない）。
- Linux の `apt` スクリプトは非対話で実行し、`needrestart` の画面表示と自動再起動を抑止する（スクリプトが明示する再起動は実行される）。`sudo env` を使うため、sudoers で特定のバイナリだけを許す環境では拒否され得る。
- 進捗は標準エラーに出す（標準出力の JSON や表の形は変えない）。抑止は `--quiet`。

### 状態遷移と 2 段防御の不変条件

記録先は `~/.local/state/dotfiles-safe-update/`（`state.json`、`chezmoi.toml` の退避 `last_chezmoi.toml.bak`、二重起動を防ぐ `update.lock`）。

1. source リポジトリに未コミット変更があれば、何もせず中止する。
2. **第 1 段（実機無傷の隔離プレフライト）**: 更新先 SHA（切り戻し候補が未検証ならそれも）を一時 worktree で隔離スモークに通す。更新先が不合格なら、実機 `$HOME` と source ブランチに触れず終了コード 1 で止まる。プレフライトは `BW_SESSION` を遮断するため、Bitwarden テンプレート固有の展開は本番段でだけ評価される。
3. 既存の `chezmoi.toml` を退避し、本体 source を更新先に向けて `init` / `apply` する（使い捨てパスをテンプレートへ焼き込まないため）。`--force` のため、`re-add` していない `$HOME` 側の手動編集は上書きされる。直後に実機へ `check-dest` を実行する。
4. 成功したら `last_good_sha` を更新する。
5. **第 2 段（自動ファイル切り戻し）**: 本番適用（タイムアウト・中断を含む）か実機の `check-dest` が失敗したら、退避した `chezmoi.toml` の復元を試み、切り戻し先（`apply-main` は更新前 `HEAD`、従来の `update` は記録があれば `last_good_sha`）の管理ファイルを scripts・externals を除いて再適用し、終了コード 1 を返す。

切り戻しには次の限界がある。**終了コード 1 は復旧済みを意味しない**ので、JSON の `rolled_back` と `config_restored` を確認する。

- 再適用の前の `init` は、設定を復元できた場合と `update --no-init` では省く。退避が無い・壊れている・書き戻せない場合は、切り戻し先の `init` を実行するため、手動の `[data]` が元どおりになる保証はない。
- 切り戻し候補がプレフライトで不合格でも本番適用には進む。その適用が失敗した場合は、設定の復元を試みて source を戻すが、管理ファイルは再適用しない。

手動の `rollback` も管理ファイルだけを戻し、有効な既存の `chezmoi.toml` は `init` で作り直さない（手動の `[data]` を保つ。失敗時は退避からの復元を試みる）。

### 自動では戻らない境界（chezmoi scripts・新規追加ファイル）

切り戻しに成功すると既存の管理ファイルは直前世代へ戻るが、**次の変化は旧世代の再展開だけでは戻らない**。

- `run_once_` / `run_onchange_` / `run_` スクリプトが行った OS パッケージの導入・削除、レジストリ変更、サービス再起動、システム設定変更
- `~/.config/chezmoi/chezmoistate.boltdb` に記録された `scriptState` / `entryState`
- 新しい世代でだけ追加されたターゲットファイル（旧世代の `.chezmoiremove` に載っていないため宛先に残る）
- `.chezmoiexternal` が初回取得した外部リポジトリ

`run_*` が予定されていた状態で失敗・切り戻しが起きると、CLI は JSON 出力の `side_effect_warning`・`pending_scripts`（未実行分）・`always_scripts`（毎回実行分）で該当スクリプトを示す。

`pending_scripts` は走るスクリプトの全件ではない。毎回実行の `run_` は含まず（sudo 判定と副作用警告の対象には含む）、`--dry-run` は一覧の取得に失敗しても空を返すため、`pending_scripts_known` も確認する。

## 複数端末の一括安全更新と idle セッション再読込（`scripts/fleet_update.py`）

T3 Code にリンク済みの環境を自動発見し、各端末で安全更新を並列実行して、成功した端末の idle エージェントセッションを再読込する**人間実行向け CLI**。他ホストにも適用するため、エージェントは実行しない。

```bash
# 対象ホストの事前確認（無破壊）
uv run --no-project python scripts/fleet_update.py discover
# 全ホストへ --dry-run（隔離プレフライトと pending_scripts の確認のみ）
uv run --no-project python scripts/fleet_update.py update --dry-run
# 全ホストを並列安全更新＋成功ホストの idle セッションを再読込
mise run fleet-update
# 特定ホストのみ／ブランチ一時指定／スクリプト込み／recycle 抑止
uv run --no-project python scripts/fleet_update.py update --host <name> --branch main --include-scripts --no-recycle
# 自動追加の local を除外する／自機でも scripts を実行しない
uv run --no-project python scripts/fleet_update.py update --no-local
uv run --no-project python scripts/fleet_update.py update --exclude-scripts
```

- **対象**: 自機と、T3 Code の接続済み環境（秘密ファイルには触れずに発見する）。接続先を導けないリンク（リレー URL のみ、SSH トンネルのループバック URL のみなど）は `skipped_unresolved` になる。
- **上書き**: 任意の `~/.config/dotfiles-fleet/hosts.toml`（無くても動く）。`[defaults]` で既定値、`[[overrides]]` で接続先の補完・無効化・個別設定、`[[hosts]]` で T3 未導入の端末を追加する。指定できるキーは [スクリプト](../../scripts/fleet_update.py) を参照。
- **スクリプトの扱い**: リモート（`ssh` / `wsl`）は既定で `--exclude-scripts` を付けて管理ファイルだけを更新する（`--include-scripts` で解除）。自機は既定で scripts も実行する。
- **自機の除外**: `--no-local` が除くのは自動で追加する `local` だけで、`hosts.toml` に `kind = "local"` の `[[hosts]]` があれば対象に残る。
- **入口の違い**: 各端末で呼ぶのは本体 `main` に限定した `apply-main` ではなく、人間向けの `update`（`--branch` を指定できる）。
- **前提**: リモート実行は POSIX シェル（`bash`）を使う。SSH ピアとして発見された Windows ホストは、`[[overrides]]` で `enabled = false` か `wsl` にする。
- **タイムアウト**: 外側の `--timeout` で中断された端末（そのホストの更新プロセスが終了コード `124`）は状態不明になるため、対象ホストで `chezmoi_safe_update.py status` を確認する。内側の `--apply-timeout` は切り戻しの時間を残すためのもので、外側で中断された場合の復旧は保証しない。`--include-scripts` で長いスクリプトを走らせる場合は `--timeout` を広げる。
- **再読込と終了コード**: 更新に成功した端末では `t3 environment recycle-idle --json` を実行する（`--dry-run` / `--no-recycle` と、`hosts.toml` の `recycle_idle = false` では省く）。`t3` の未対応・未起動は更新失敗にしない。失敗した端末があっても他は完走し、1 台でも更新に失敗すれば終了コード `1` を返す。

### 運用 FAQ・トラブルシューティング（`fleet-update`）

| 症状 | 原因 | 対応 |
| --- | --- | --- |
| リモート環境が `skipped_unresolved` になる、またはトンネル断で T3 リンクが `unreachable` になる | T3 Code のリンク環境を SSH forwarding のループバック URL（`http://127.0.0.1:<port>`）または T3 Connect 等のリレー URL（`*.t3coderelay.com`・`*.t3.codes` 等）のみで登録している | Tailscale Serve URL（`https://<host>.<tailnet>.ts.net`）でリンクし直すと `hosts.toml` なしで自動発見・双方向連携できる（[T3 Code のリモートアクセス](t3code-remote-access.md#手動で行うもの)）。リレー維持のまま対象に含める場合や除外する場合は `~/.config/dotfiles-fleet/hosts.toml` の `[[overrides]]` で `ssh_target` または `enabled = false` を指定する |
| `fleet-update` で `Permission denied` が出る（短縮名での手動 `ssh <host>` は通る） | `fleet-update` は T3 リンク URL 由来の FQDN（`<short-name>.<tailnet>.ts.net`）を宛先に使うため、`~/.ssh/config` の `Host` 行に短縮名しか書いていないと専用 `IdentityFile` や `IdentitiesOnly yes` が効かない | 下の例のように `~/.ssh/config` の `Host` 行へ短縮名と Tailscale FQDN をスペース区切りで併記する |
| 初回の `fleet-update` で `Host key verification failed` が出る | `fleet-update` は非対話（`BatchMode=yes`）で SSH 接続するため、未登録の FQDN に対するホスト鍵確認で失敗する | 初回のみ `ssh <short-name>.<tailnet>.ts.net true` を対話実行して `known_hosts` に登録する |
| `FAILED: script not found: ~/.local/share/chezmoi/scripts/chezmoi_safe_update.py` | リモート端末側の `~/.local/share/chezmoi` が `chezmoi_safe_update.py` 導入前の旧コミットで止まっている | 初回のみ `ssh <host> "git -C ~/.local/share/chezmoi pull --ff-only"` を実行してから `mise run fleet-update` を再実行する |

`~/.ssh/config` の記述例（短縮名と Tailscale FQDN のどちらでも同じ鍵と設定を適用する）:

```sshconfig
Host <short-name> <short-name>.<tailnet>.ts.net
    HostName <short-name>
    User <user>
    IdentityFile ~/.ssh/<key>
    IdentitiesOnly yes
```

[仕様一覧へ戻る](index.md)
