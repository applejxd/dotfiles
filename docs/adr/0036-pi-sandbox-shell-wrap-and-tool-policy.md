# pi の sandbox はコマンド実行を shellPath の囲い 1 つに、ファイル操作をパス判定に分ける

- **ステータス**: Accepted
- **日付**: 2026-11-12（2026-11-15 実行中切替を ADR-0040 で拡張）
- **決定者**: applejxd
- **結論**: Linux/WSL の pi サンドボックスは、コマンド実行（bash・`bg_run`・`!`・子の bash）を `shellPath` の素の `bwrap` ラッパー 1 部品で囲い、ファイルツール（`read`・`write`・`edit`）は `pi-permission-system` のパス判定に任せる。

## 統合元の旧 ADR

| 旧 ADR | 日付 | 元の決定 | 統合後の扱い |
| --- | --- | --- | --- |
| ADR-0035 | 2026-11-12 | `@yuru7/pi-sandbox` の `runnerCommand` に GPU 対応 runner を差す | 拡張依存と抜け道のため廃止し、本 ADR で置き換え |
| ADR-0036 | 2026-11-12 | 拡張を外し `shellPath` に素の `bwrap` 囲いを差す | 本 ADR として維持 |

> **部分改定（2026-11-15 / 2026-12-12）**:
>
> - 2026-11-15: 起動時のみの強さ切替は [ADR-0040](0040-pi-sandbox-session-toggle.md) の `/sandbox` でセッション中にも切り替えられるよう改めた。
> - 2026-12-12: エージェントからの昇格機構を作らない原則を保ったまま、利用者がホスト側端末で叩く専用 1 語ゲート `pib-handoff` / `ph`（無毒化ビューの `.tmp/inbox/` 投函・逆転 RO `bwrap` 試運転・提出/反映）を追加した（[仕様](../spec/sandbox/pi-sandbox-runner.md#ホスト側-1-語ゲートpib-handoff--khron)）。

## コンテキスト

- 背景: 旧方式（ADR-0035、`@yuru7/pi-sandbox` + runner）では bash ツールしか包めず、`bg_run`・`!`・子エージェントが囲いの外に出た。また拒否リスト型のため履歴・`/mnt`・`/tmp` ソケットが見え、拡張内部の引数順序に依存していた（[CHG-0066](../change/closed/0066-pi-sandbox-boundary.md)）。
- 事実: pi の `shellPath` は bash・`bg_run`・`!`・子の bash のすべてが通る。1 コマンドの遅延は素の `bwrap` が約 16 ms、Fence が約 250 ms〜1 s（[実測](../research/agents/fence-latency-2026-11.md)）。
- 制約: GPU（`/dev/dxg`）を最優先で通し、認証情報（pi 本体・MCP・拡張）は囲いの外に残す。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. `shellPath` に素の `bwrap` 囲い＋ファイルは権限層 | 全コマンド経路を約 16 ms で囲え、上流依存が最小 | `write`/`edit` の保護は権限層に委ねる | 採用 |
| 2. 拡張型（旧 ADR-0035） | 拡張が `write`/`edit` を自前防護する | `bg_run`/`!` が抜け、拡張内部の引数順に依存 | 却下 |
| 3. `shellPath` に Fence を置く | 通信許可リストなど機能が多い | コマンド単位起動が想定外で遅く、WSL 調整が要る | 却下 |
| 4. pi プロセス全体を囲う | 範囲が最大 | 認証の持ち込み・戻しと拡張管理の運用費が重い | 却下 |

## 決定事項

選択肢 1 を採用する。守る対象は「外部文章の指示やうっかりによる危険操作」とし、悪意あるコードの隔離は専用環境（[WSL2 サンドボックス](../spec/sandbox/wsl-sandbox.md)）へ分ける。

### 責務の分担

| 対象 | 守り方 | 理由 |
| --- | --- | --- |
| bash・`bg_run`・`!`・子の bash | `bwrap` の囲い（OS 強制） | 任意コード実行のため文字列判定だけでは防げない |
| `read`・`write`・`edit` | `pi-permission-system` のパス判定 | パスが引数で渡り、`hide` と同集合の `path`/`path_write` deny で守れる |
| pi 本体・拡張・MCP | 囲わない（信頼するコード） | 認証情報を囲いの外に保つ |

### 設計原則

1. 入口の統一: Linux のみ pi の `shellPath` に `pib-shell` を設定し、`PIB_SANDBOX` が立っているときだけ `pi-sandbox-runner` が `bwrap` で包む（普段の `pi` は素通し）。
2. 許可リスト型の可視範囲: ホーム・`/mnt`・`/tmp`・`/run/user` を空で覆い、`runner.toml`（と個人の `runner.local.toml`）の `visible` だけを重ねる。`hide` が常に勝つ。通信は既定で開け、`pib --offline` で遮断する。
3. 信頼境界の固定: `pib` は常に `--no-approve` で起動し、作業ツリー内の `.pi/` 設定を読まない。`shellPath` は配備先の絶対パスのみ認め、worktree の git 登録も自己証明を防ぐ検証を通ったものだけ渡す。
4. 最小自作: 引数を組み立てる 1 部品に限る。既存の囲いの穴を自作で埋めず、昇格機構も作らない（[ADR-0031](0031-evaluate-existing-extensions-first.md)）。
5. 権限層との同期: `runner.toml` の `hide` と `pi-permission-policy.json` の `path` deny を一致させ、試験でずれを落とす。

詳細仕様は [pi-sandbox-runner 仕様](../spec/sandbox/pi-sandbox-runner.md) を参照。

## 決定の確認方法

- [x] bash・`bg_run`・利用者の bash（RPC）・子の bash がすべて同じ囲いを通ること
- [x] 実機の自己確認 `scripts/pi_sandbox_selftest.py`（GPU CUDA カーネル含む）が全件 PASS すること
- [x] `test/test_pi_sandbox_runner.py` で worktree 偽装・`shellPath` 差し替え・`hide` と `path` deny 一致を検証すること

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 全コマンド経路を約 16 ms で統一隔離でき、認証の写し・戻しや拡張内部依存が消える |
| 悪い結果 | 囲い内から Windows 実行ファイルや docker は呼べず、`pib` 実行時はプロジェクト `.pi/` が効かない |
| 中立 | 通信遮断は `--offline` オプション、環境変数の鍵削除は拒否リスト（`env.unset`）で運用する |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 最小自作の維持費・撤去条件
- [ADR-0040](0040-pi-sandbox-session-toggle.md): セッション中の `/sandbox` 切替による部分改定
