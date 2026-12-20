# 旧 custom プロファイルと pi 以外のハーネスを撤去し、Claude Code は静的設定のみ予備として持つ

- **ステータス**: Accepted
- **日付**: 2026-11-12（2026-11-18 Claude Code 予備設定を追加）
- **決定者**: applejxd
- **結論**: 自作ハーネス（旧 custom プロファイル・`pis`・kcage・PR ビューア）と他 AI CLI の設定生成・hook・導入自動化をすべて撤去し、pi の公式既定＋公開 package 構成に一本化する。Claude Code だけは予備として pi と非共有の静的な標準設定のみを chezmoi で配る。

## 統合元の旧 ADR

| 旧 ADR | 日付 | 元の決定 | 統合後の扱い |
| --- | --- | --- | --- |
| ADR-0001〜0009・0012〜0019・0021〜0028・0030・0034 | 2026-09〜11 | 旧自作基盤・各 CLI 生成・凍結・試験省略（タグへ退避済み） | すべて撤去済み |
| ADR-0020 | 2026-10-25 | 環境変数の許可リスト拒否と `env-check` スキルへの集約 | 判定器は撤去済み。`env-check` スキルと pi 権限ポリシーへ引き継ぎ |
| ADR-0037 | 2026-11-12 | 旧 custom プロファイルと pi 以外のハーネスを撤去する | 本 ADR の主決定として維持 |
| ADR-0041 | 2026-11-18 | Claude Code を予備として静的設定だけ chezmoi 管理する | 本 ADR の予備ハーネス節へ統合 |

## コンテキスト

- 背景: 2026-11-10 から公式 pi＋人気拡張（stock）で安定運用でき、旧 custom プロファイルへ戻す機会が無かった。
- 問題: 使わない自作基盤と 5 CLI 向け設定生成が、全試験 13,593 件の約 84%（11,471 件）と docs 約 250 ファイルを占め、保守と全件検証（約 12 分）を圧迫していた。
- 制約: pi が使えない日の予備として Claude Code だけは最低限の規約・権限・会社 PC 用 MCP を持ちたいが、単一ソースの生成器や試験維持には戻さない。

## 検討した選択肢

| 選択肢 | 利点 | 欠点 | 判断 |
| --- | --- | --- | --- |
| 1. 旧基盤と他 CLI 生成を撤去し、Claude Code のみ非共有の静的設定で管理 | 試験が約 1/8・32 秒に短縮され、予備手段も残る | Claude Code 設定は手動追随・試験対象外になる | 採用 |
| 2. 凍結のまま全コードと試験を保持 | いつでも戻せる | 変更のたびに凍結分類・除外規則の保守が要る | 却下 |
| 3. Claude Code も含め一切管理しない | 管理対象がさらに減る | 予備利用時に権限や会社 PC の MCP が揃わない | 却下 |

## 決定事項

選択肢 1 を採用する。

### 1. 撤去対象と復元先

- 撤去: 旧 custom プロファイル（フルガード・自作 pi 拡張群・作業台帳・PR ビューア）、自作隔離（`pis`・`ocs`・kcage・broker・Envoy）、他 CLI（Codex・Copilot CLI・Gemini CLI・OpenCode・oh-my-pi）の設定生成・hook・導入自動化、`common.toml.tmpl`。
- 残すもの: pi の stock 設定・`pib` 囲い（[ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md)）・`~/.agents/skills`（`env-check` 含む）・検索 MCP・`scripts/verify.py`。
- 復元先: 注釈つきタグ `archive/custom-harness-2026-11-12`（`3447682d`）および `archive/agent-stack-2026-11-08`（`86de89dd`）。未統合のローカル枝 13 本はローカル退避バンドル `.tmp/keep/archive/frozen-branches-2026-11-12.bundle`（当該 PC のみ）へ退避済み。
- 配備済み各機の扱い: 旧 custom の `~/.config/pi`・`~/.local/bin/{pis,ocs,kcage,envoy}` 等は `.chezmoiremove` で掃除する。`kcage` 導入済みの機は実行ファイル削除前に `kcage uninstall` を実行する。他 CLI の資格情報と同居するディレクトリ（`~/.codex`・`~/.copilot`・`~/.gemini`・`~/.config/opencode`）は自動削除しない。
- 例外（2026-12-20 追記）: 家の機の Codex は、導入（2026-12-19）に加えて `~/.codex/config.toml` の一部の項目だけを `modify_` で管理し、`~/.codex/AGENTS.md`（pi と共有する汎用の節だけ）と `~/.codex/rules/` も配る。利用者の明示依頼による。範囲・維持費・撤去条件は [cli-management.md#codex-の設定](../spec/cli-management.md#codex-の設定)。
- 例外（2026-12-20 追記）: 家の機の `~/.gemini/GEMINI.md`（Gemini CLI・agy の指示）も、pi と共有する汎用の節から生成して配る。利用者の明示依頼による。範囲・撤去条件は [cli-management.md#geminimd指示](../spec/cli-management.md#geminimd指示)。

### 2. 予備ハーネス Claude Code の扱い（旧 ADR-0041）

- 配る範囲: `claude` が PATH にある機のみ。導入は自動化せず、試験の対象外とする。
- 管理する 6 項目: `~/.claude/CLAUDE.md`（最低限の指示）、`~/.claude/settings.json` の `permissions.deny` / `ask`（会社 PC は MCP 2 件の `allow` も。chezmoi の `modify-template` で他キーや Orca hook を温存）、`commands/stepback.md`、スキル `commit` / `sdd-docs` の独立複製、会社 PC（`is-work`）限定 `~/.claude.json` の `mcpServers` 2 件（`private_` で 0600 維持）。
- 制約: pi とは共有・自動同期しない。詳細と限界は [Claude Code 仕様](../spec/claude-code.md) を参照。

### 3. 設計原則として引き継ぐ教訓

- 信頼の境界は「戻せるか」「ホスト外へ出るか」「機械検証できるか」の 3 問で引き、遮断 → 抑止 → 回復 → 受容の順に割り当てる。
- 保守費は部品数ではなく部品間の接続で増える。既存の囲いや拡張の穴を自作で埋めない。
- 隔離の技術的知見: 制限付き Incus でも `proxy` デバイス作成可なら脱出経路になる。`git fetch <bundle>` は `fetch.fsckObjects=true` でも fsck しないため取り込み後に `git fsck --strict` が要る。WSL2 は全ディストロが VM と loopback を共有し隔離境界にならない。
- 環境変数の診断は一覧出力を禁止し、許可リストと秘匿出力を備えた `env-check` スキルへ集約する（旧 ADR-0020 の方針を pi 権限ポリシーで継続）。

## 決定の確認方法

- [x] 全件試験が 13,593 件から約 1,600 件へ縮小し、約 32〜40 秒で完走すること
- [x] 退避タグ `archive/custom-harness-2026-11-12` が origin に push 済みであること
- [x] `claude doctor` で生成済み Claude Code 設定の構文エラーが無いことを確認済みであること

## 結果

| 種類 | 内容 |
| --- | --- |
| 良い結果 | 全件検証が約 12 分から約 40 秒へ短縮し、設定源の重複と保守費が激減した |
| 悪い結果 | 他 CLI の自動保護は無くなり、Claude Code 設定は試験対象外のため手動確認が要る |
| 中立 | 残った約 1,550 件の試験は重複削減で変異検出力が落ちるため維持する（[実測](../research/testing/test-reduction-2026-11.md)） |

## 関連 ADR

- [ADR-0031](0031-evaluate-existing-extensions-first.md): 既存評価優先の原則と自作の条件
- [ADR-0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md): pi のコマンド実行囲い
