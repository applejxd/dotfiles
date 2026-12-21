# pi-subagents 0.91.0 への追従（9 ツール化の破壊的変更と Pi 1.10 の MCP 起動失敗の修正、2026-12）

<!-- 現在の総合判断は docs/spec/agent-config-generation.md が正本。ここは「いつ何を観測したか」を積む場所 -->

- 観測日: 2026-12-21
- 結論: 上流 PR #3489（Pi 1.10 で子の built-in MCP が登録失敗する不具合の最初の修正案）は**マージされずにクローズ**され、同じ不具合は #3506 で直って `pi-subagents@0.91.0`（2026-12-20 公開）に入った。0.91.0 は破壊的変更（`subagent` ツールが 9 本に分割）を含むので、版ピンだけでなく権限・指示・スキル・試験を同時に追従した。
- 制約: 実機への `chezmoi apply` は人間専用のため行っていない。0.91.0 の実機での起動・`/subagents-doctor`・MCP 付きの子の起動は**未確認**（下の「未確認」）。

## 出典（取得日 2026-12-21）

| 出典 | 確認したこと |
| --- | --- |
| <https://registry.npmjs.org/pi-subagents/latest> | `latest` は `0.91.0`（tarball `pi-subagents-0.91.0.tgz`）。リポジトリの旧ピンは `0.90.0` |
| <https://api.github.com/repos/nicobailon/pi-subagents/pulls/3489> | `state: closed`・`merged_at: null`（2026-12-16 に作者が #3506 を採るとして閉じた） |
| <https://api.github.com/repos/nicobailon/pi-subagents/pulls/3506> | `merged_at: 2026-12-17T00:02:06Z`。選んだ MCP サーバーの名前空間を起動時の待機に渡す |
| <https://raw.githubusercontent.com/nicobailon/pi-subagents/main/CHANGELOG.md> | `[0.91.0] - 2026-12-20` の Fixed に「Pi 1.10 で built-in MCP が登録失敗する不具合を直した（#3506。最初の修正は #3489）」 |
| `npm pack pi-subagents@0.91.0` の `docs/tool-reference.md`・`docs/configuration.md`・`src/` | 9 ツールの項目、稀用ツール 12 本、`subagent_agents` の項目、未知の `options` キーの扱い |

## 破壊的変更と、このリポジトリの対応

| 0.91.0 の変更 | このリポジトリの対応 |
| --- | --- |
| `subagent` は起動だけ。`action` 付きの旧呼び出しは拒否される。状況・指示・再開・停止・待機・返信・workflow は独立した 8 ツール | `pi-permission-policy.json` に 9 本と、常時登録の `subagent_child_command`・`subagent_dismiss` を allow で足した。旧 `subagent` は全 action を allow していたので範囲は同じ。ただし `subagent_dismiss` は 0.91.0 で終了した子のペインも閉じられる（実行中の子は止めない表示整理）。`subagent_workflow` の名前付き workflow は `runs.host` でホスト側のシェルを使え、bash の規則の外（旧版の `workflow` と同じ経路。組み込み `run-ci` のコマンドは限定）。登録した workflow を使うときは中身を確かめる |
| 予約・ミッション・agent 定義の編集・worktree 掃除などは稀用 10 本の独立ツール（`tool_search` で読み込む） | 個別の許可を置かず既定の `ask` に落とす。親の外へ残る変更で、旧版では単一ツールの allow に隠れていた。試験は `permission_cases.json` の判定表に追加 |
| `subagents_enable`・`bg_wait`・`subagent_supervisor`・同梱の `pi-subagents` スキルを廃止 | 規則（`pi-permission-policy.json`）と `fleet.md` の記述を外した。`bg_wait` は pi-background 0.4.2 にも無いことを確認（`bg_status`・`bg_kill`・`bg_run` のみ） |
| `subagent_agents` の `capabilities` 一覧を廃止（`agent`・`search`・`agentScope`・`cwd` のみ） | `agent-instructions-stock.md` の膠着時の診断を `subagent_agents({ agent: "oracle", agentScope: "user" })` に変え、`Tools:` と `Runner:` の行で読み取り専用の Pi の子かを確かめる文面にした |
| `subagent({ workflow: "parallel", args: { tasks } })` は拒否。`tasks` は最上位、workflow は `subagent_workflow` | `multi-lens-brainstorm`・`instruction-ops/ablation-audit` の呼び出し例を `tasks` / `subagent_workflow({ file, validate })` に変えた |
| `subagent({ action: "models" })` を廃止（`/subagents-models` のみ） | `multi-lens-brainstorm` はシステム指示のモデル欄からプロバイダを読み、未知のモデルは起動エラーの近傍候補から選ぶ形にした |
| `context`・`timeoutMs` は `subagent` のトップレベル引数。`options` に入れると未知キーとして拒否される（`core-tools.js` の `LAUNCH` と `checkOptions`）。`agentScope`・`checkpointBeforeDeadlineMs` は `options` のまま有効 | `agent-instructions-stock.md`・`plan.md`・`dotfiles-ops`・`experiment-runner`・`review-loop` の起動例と試験を、`context: "fresh"`・`timeoutMs` をトップレベルへ移した形に変えた。独立レビュー指摘で判明（当初は `schemas.js` の `SubagentOptionProperties` だけを見て「変更不要」と誤認した）。`oracle` は既定が `fork` なので、エラー回避で `context` を省かない |
| 停止は `subagent_stop({ ids })` | `experiment-runner`・`dotfiles-ops`・`away-shift` の記述を変えた |
| agent の `advertise` を廃止（設定の上書きに書くとエラー。ファイルの frontmatter では未使用の項目） | `planner.md` から外し、試験を「`advertise` が無いこと」に変えた |
| 設定 `toolActivation`・`toolDescriptionMode`・`waitTool` を廃止（残ると設定の読み込みに失敗） | 生成物に無いことを確認（`modify_config.json.py.tmpl`・`modify_pi_stock_settings.py.tmpl`・試験を検索） |
| セッションログ上の launch が `subagent_workflow` に分かれる | `session-ops` の `friction_scan.py` が `subagent_workflow` も数える（`validate: true` は数えない）。workflow の完了通知は `**workflow**` を名乗るので、起動も同じ「workflow」の名前で数えて突き合わせる。非対話の起動応答は `Detached non-interactive run` なので、背景起動の目印に加えた。旧版の過去ログの形も読める |

## 影響が無いと確認したもの

- 組み込み agent の prompt: `agents/*.md`（`scout`・`oracle`・`reviewer`・`worker`・`researcher`・`evidence-auditor`・`delegate`）は 0.90.0 と 0.91.0 で差分なし。リポジトリの 6 つの写しは再同期が要らない。
- 外部 CLI agent（`agy-exec`）: `src/runs/shared/external-cli-*.js` が 0.90.0 と同一。
- slash コマンド 20 件と同梱 prompt の名前: 差分なし（`council.md`・`parallel-cleanup.md`・`review-loop.md` の本文のみ変更）。
- `options` 内の `agentScope`・`checkpointBeforeDeadlineMs` は 0.91.0 でも有効（`core-tools.js` の `LAUNCH_OPTION_KEYS`）。`context`・`timeoutMs` は無効になった（上の表）。

## 未確認

- 実機の `~/.pi/agent/extensions/subagent/config.json` に、廃止キー `toolActivation`・`toolDescriptionMode`・`waitTool` が残っていないか（残ると読み込みに失敗する。上流 `extension/config.js` の検証。生成元には無いが、実機は適用前に確かめる）。`settings.json` 側で同じ失敗になるかは確認していない。
- `friction_scan.py` の完了通知の突き合わせは、agent 名ごとの先入れ先出し（従来どおり）。同名の起動（workflow を含む）が複数あり、起動順と完了順が逆になると、モデル別の完了・失敗の帰属がずれうる。run ID での突き合わせは、診断用の集計に見合わないため見送った（独立レビューの指摘。必要になれば別案件）。
- 実機（Windows・WSL）への適用後の起動と `/subagents-doctor`。
- `mcp:` を選んだ子（`researcher`・`evidence-auditor`）が、Pi 1.10 で built-in MCP の接続中に起動できること（上流の修正の実機確認）。
- 稀用 10 本の `ask` が実運用で支障を出さないか（無人実行では 5 分で拒否されるため、使う場面が出たら個別に許可を足す）。
- 取得した changelog・PR の記述は一次資料の読み取りであり、ライブ環境での再現はしていない。
