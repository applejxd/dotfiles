# アーキテクチャ決定記録（ADR）

このリポジトリで現在生きている設計判断と、その根拠を少数精鋭で記録する。
読み手は主にエージェント（過去の制約や設計理由を誤読せず参照するため）。

[ドキュメント一覧へ戻る](../index.md)

## 現行の決定（エージェントの入口）

置き換えられていない現行の決定だけを 1 行ずつ並べる。実装や変更の前にここを確認する。

| # | 題 | 守ること |
| --- | --- | --- |
| [0003](0003-require-python-311-for-agent-configuration.md) | agent 設定生成に Python 3.11 以上 | 標準の `tomllib` を前提とし `tomli` を同梱・導入しない。Unix は固定 shim で 3.11+ を確保する |
| [0010](0010-exploratory-spec-driven-docs.md) | docs は役割と読み手で分け、終了案件は `closed/` へ | 案件・調査・ADR・仕様の 4 分割を維持し、終了案件は削除せず `change/closed/` へ移す |
| [0031](0031-evaluate-existing-extensions-first.md) | 既存の評価を先に、自作は最後の手段 | 標準 → 既存 package → 公開 package → skill/MCP の順に評価し、自作は理由・維持費・撤去条件・承認が揃う例外のみ |
| [0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md) | pi の sandbox は `shellPath` の囲いとパス判定に分ける | コマンド実行は素の `bwrap` 1 部品（許可リスト型）で囲い、ファイル操作は `pi-permission-system` で守る |
| [0037](0037-retire-custom-profile-and-other-harnesses.md) | 旧自作基盤・他ハーネスを撤去し、Claude Code は静的設定のみ | pi の stock 構成に一本化する。Claude Code は pi と非共有の静的設定のみ配り、試験対象外とする |
| [0038](0038-allow-chezmoi-init-dependency.md) | `chezmoi init` 前提の設計を許容 | `hooks` など設定ファイル固有の機能は `init` 前提でよい。更新手順に `init` を含め、省いても壊さない |
| [0040](0040-pi-sandbox-session-toggle.md) | `/sandbox` で囲いをセッション途中で切替 | 切替は利用者の `/sandbox` のみ（ツール未登録）。組み込みファイルツール境界ガードと `authorizerChain: ["pi-sandbox"]` の範囲限定連動を担い、全体 `auto-approve` は常時化しない（2026-12-12 改定） |
| [0043](0043-delegate-bounded-implementation-to-a-single-worker.md) | 常設指示で子起動を授権し、条件適合なら 1 件から委譲 | 上限は現実的な安全弁（同時 6・深さ 2 等）に絞り安全は外側権限（`external_directory: deny`）で担保する。高影響変更はコミット前に独立 `reviewer` 監査 |
| [0044](0044-github-app-auto-merge-and-3os-ci.md) | PR は専用 GitHub App + 3 OS CI + CODEOWNERS で Auto-Merge する | `tachy` から `ai/*` PR を立て、通常変更は `ci-gate` 通過後に 0 承認 Squash Auto-Merge、保護パスは通常の PR Approve（統合先は 0049 で `main`、保護パスの範囲は 0048〜0050 で改定） |
| [0045](0045-stage3-smoke-promotion-and-safe-update.md) | 端末更新は隔離プレフライトと自動ファイル切り戻しで守る | `mise run safe-update` のプレフライトと、失敗時の管理ファイル自動切り戻し（`run_*` の外部副作用は戻らない）。昇格は 0049 で廃止し、3 OS 隔離スモークは PR の CI に移した。更新入口は 0050 で改定 |
| [0046](0046-github-flow-t3-mcp-and-three-color-merge-gate.md) | GitHub Flow＋T3 Code MCP＋決定論 3 色検問と `tachy` 段階縮退 | 決定論 3 色検問（`merge_gate.py`）のコア仕様を定める（Gitea 方針・`ask` は 0047、縮退方針は 0048 で改定） |
| [0047](0047-fast-pr-conformance-contract-and-single-skill-ssot.md) | 高速 PR は「着地コマンド 1 本」を全 repo の既定にし、サーバ側保護は自動の追加強化とする | 全 repo の段 0/1 着地契約・push 先ガード・T3 Issue 消化・bundle を定める（CLI 名と 3 経路統合は 0048 で改定） |
| [0048](0048-tachy-v2-tiered-pipeline.md) | PR パイプラインを 3 ティア設定の `tachy v2` に統一し、v1 と分散スクリプトを全廃する | 全 repo を単一 CLI `tachy`（`fast` / `checked` / `strict`）と `.github/tachy.toml` 2 層設定へ統一し、v1 を一括全廃。`dotfiles` の保護核は 0049 で改定 |
| [0049](0049-dotfiles-github-flow-single-main.md) | dotfiles は GitHub Flow の main 1 本に統一する | 昇格を廃止し、3 OS 隔離スモークを PR の CI に集約。保護核と端末反映は 0050 で改定 |
| [0050](0050-allow-agent-safe-update-with-hardened-boundary.md) | 安全更新は本体 main に限り明示指示時に許可する | 保護核を拡充し、端末反映の入口を `safe-update` に限定する |

## 全 ADR 一覧

| # | タイトル | ステータス | 日付 | 統合元・備考 |
| --- | --- | --- | --- | --- |
| [0003](0003-require-python-311-for-agent-configuration.md) | agent 設定生成に Python 3.11 以上を要求する | Accepted | 2026-09-01 | Unix shim 補足を統合 |
| [0010](0010-exploratory-spec-driven-docs.md) | docs は情報の役割と読み手で分け、終了案件は `closed/` へ移す | Accepted | 2026-09-19 | 旧 0011・0032 を統合 |
| [0031](0031-evaluate-existing-extensions-first.md) | pi の機能は既存の評価を先にし、自作は最後の手段にする | Accepted | 2026-11-09 | 旧 0016 を置換、旧 0042（`pi-t3`）を統合 |
| [0036](0036-pi-sandbox-shell-wrap-and-tool-policy.md) | pi の sandbox はコマンド実行を `shellPath` の囲い 1 つに、ファイル操作をパス判定に分ける | Accepted | 2026-11-12 | 旧 0035 を置換、切替は 0040 で部分改定 |
| [0037](0037-retire-custom-profile-and-other-harnesses.md) | 旧 custom プロファイルと pi 以外のハーネスを撤去し、Claude Code は静的設定のみ予備として持つ | Accepted | 2026-11-12 | 旧 0020・0041 と撤去済み旧 ADR 群を統合 |
| [0038](0038-allow-chezmoi-init-dependency.md) | `chezmoi init` を前提にした設計を許容する | Accepted | 2026-11-14 | CHG-0008 の禁止方針を改定 |
| [0039](0039-merge-to-develop.md) | `develop` への統合は merge、rebase は feature の追従だけ（旧方針） | Superseded by ADR-0044 | 2026-11-14 | 外部参照保持のため残置 |
| [0040](0040-pi-sandbox-session-toggle.md) | pi の囲いと YOLO をセッション途中で `/sandbox` で切り替える | Accepted | 2026-11-15 | 0036 の部分改定（2026-12-12 ファイル境界＋範囲限定連動を追加） |
| [0043](0043-delegate-bounded-implementation-to-a-single-worker.md) | サブエージェントは常設指示で授権し、条件を満たす実装は 1 件でも委譲する | Accepted | 2026-11-26 | 旧 0033 を統合（2026-12-01 実行上限を安全弁へ改定） |
| [0044](0044-github-app-auto-merge-and-3os-ci.md) | `develop` 統合を GitHub App + 3 OS CI + CODEOWNERS 0 承認 Auto-Merge へ移行する | Accepted | 2026-11-27 | 0039 を置換、CODEOWNERS・`tachy` へ同期。統合先は 0049 が改定 |
| [0045](0045-stage3-smoke-promotion-and-safe-update.md) | 3 OS 隔離スモーク＋人承認で `main` へ昇格し、端末更新は自動ファイル切り戻し CLI で守る | Accepted | 2026-11-28 | 端末の安全更新は有効。0049 が昇格を廃止 |
| [0046](0046-github-flow-t3-mcp-and-three-color-merge-gate.md) | GitHub Flow（単一 `main`）＋ T3 Code 標準 MCP ＋ 決定論的 3 色検問へ移行し、`tachy` を段階縮退する | Accepted | 2026-12-18 | 第 1 弾着地、`tachy` 後方互換維持、0047 が 2 点を部分改定 |
| [0047](0047-fast-pr-conformance-contract-and-single-skill-ssot.md) | 高速 PR は「着地コマンド 1 本」を全 repo の既定にし、サーバ側保護は自動の追加強化とする | Accepted | 2026-12-20 | 0046 の Gitea 方針・`ask` 維持を改める。0048 が CLI 統一と改名（Q7）を改定 |
| [0048](0048-tachy-v2-tiered-pipeline.md) | PR パイプラインを 3 ティア設定の tachy v2 に統一し、v1 と分散スクリプトを全廃する | Accepted | 2026-12-22 | `tachy v2`（3 ティア）は有効。0049 が昇格と保護核を改定 |
| [0049](0049-dotfiles-github-flow-single-main.md) | dotfiles は GitHub Flow の main 1 本に統一する | Accepted | 2026-12-23 | 0045・0048 を部分改定。0050 が保護核と端末反映を改定 |
| [0050](0050-allow-agent-safe-update-with-hardened-boundary.md) | 安全更新は本体 main に限り明示指示時に許可する | Accepted | 2026-12-29 | 0049 の保護核と端末反映を部分改定 |

撤去した旧 ADR 群（0001・0002・0004〜0009・0012〜0019・0021〜0028・0030・0034）の本文はタグ `archive/custom-harness-2026-11-12` から参照できる。また本整理で他 ADR へ統合した旧 ADR 7 本（0011・0020・0032・0033・0035・0041・0042）の統合前原文は `git log -p -- docs/adr/<旧ファイル名>` で参照できる。

## 運用

- ファイル名は `NNNN-kebab-case-title.md`（4 桁ゼロ埋め、連番）。新規追加時はこの索引にも 1 行足す。
- ステータスは `Proposed` / `Accepted` / `Deprecated` / `Superseded by ADR-NNNN`。
- 決定全体を覆すときは新規 ADR を起こして旧 ADR を `Superseded by ADR-NNNN` にする。一部のみ改めるときは下の「部分改定の書き方」に従う。
- テンプレートは `home/dot_agents/skills/sdd-docs/references/adr-template.md` を参照する。

### 部分改定の書き方

決定の一部だけを改め、残りが有効な場合は、旧 ADR を `Accepted` のまま残し、メタデータの直後に改定案内（日付・改めた範囲・後継 ADR リンク・残りは有効である旨）を置く。決定を変えない補足や前提変化の注記も同じ位置に置く。

```text
> **部分改定（YYYY-MM-DD）**: <改めた範囲> を <後継 ADR へのリンク> で改めた。
> それ以外の決定は有効。以下の本文は決定当時のまま残している。
```
