# math-studio（数学・数理物理の研究・読解・検証・PDF 執筆スキル）

数学・数理物理・幾何・最適化・量子計算などの論文・教科書読解、独自研究、選択的な Lean 4 補助・記号検算、および正しさと理解しやすさを両立した日本語解説・論文 PDF の作成を支援する汎用スキル。

- **配布の場所**: `home/dot_agents/skills/math-studio/`（`chezmoi apply` で `~/.agents/skills/math-studio/` へ配備）。
- **棲み分け**: arXiv 論文の全文忠実和訳は [arxiv-paper-ja](arxiv-paper-ja.md)、ソフトウェア仕様・プログラム検証は [formal-verify](verification-skills.md) が担う。

## 設計方針

強い推論モデルの思考手順や文章テンプレートを固定せず、「誤った確信の検出・選択的な検証資産の蓄積・理解の順序への再構成」に絞る超薄型コア（`SKILL.md` 本文 1,200 文字以内）＋ オンデマンド参照 4 枚の構成を採る。

| ファイル | 役割 |
| --- | --- |
| `SKILL.md` | 発火条件、自律性、必須 4 原則（仮定を隠さない・命題 ID による対応維持・選択的検証・再現可能な導出）、成果物確認 |
| `references/reading.md` | 原典差分管理、照合確度（本文直接確認〜未確認）、規約正本（`CONVENTIONS.md`）、ブラックボックス予約と段階的深掘り |
| `references/research.md` | 長期ワークスペース構成、短い現在状態索引（`LEDGER.md`）、命題 ID 対応表、再現環境、独立経路・変異検査を含む記号計算（`verify/*.py`） |
| `references/lean-assist.md` | Level A（完全形式化）／Level B（仮定付き構造形式化）の実戦分担、抽象型パズル撤退基準、Translation Gap 逆翻訳、全主定理 `#print axioms` 監査、共有 Mathlib 運用、Stage 0 縮退と昇格同期 |
| `references/exposition.md` | 発見・証明・理解の 3 順序分離、導出チェックリスト、大規模添字計算の表現基準、理論物理 6 大落とし穴、LuaLaTeX 組版と全ページ概観＋代表ページ目視、独立 2 観点レビュー |

## Lean 4 共有環境と縮退運用

- **標準再検証（Stage 1）**: 案件ごとに Mathlib を二重取得せず、`elan` で導入した Lean 4 とビルド済みキャッシュを持つ共有プロジェクト（例: `~/.cache/math-studio/lean_mathlib`）に対し、`lake --dir <共有環境> env lean <対象.lean>` で単体検証する。実際に使われるのは共有環境側の toolchain と Mathlib のため、案件側 `lean-toolchain` と共有環境 toolchain の一致を確認し、実行時の `lean --version` と共有環境の Mathlib commit SHA を `LEDGER.md` に記録する（共有環境が更新され SHA が食い違った場合は再検証と公理監査を再取得する）。
- **未導入環境（Stage 0）**: `lean` / `lake` 未導入の環境では無断導入せず、`.lean` ドラフトと再検査手順だけを残して未検証と明記し、`verify/*.py` と解析的導出で裏付け範囲を示す。
- **MCP（`lean-lsp-mcp` 等）**: 補題検索や proof state 確認の探索加速用途として任意導入とし、最終的な証拠の成立条件には含めない。

## 検証

- frontmatter・本文長上限（1,200 文字以内、`test_consolidated_skill_entry_bodies_are_at_most_1200_characters`）・自動起動・pre-commit カバレッジ: `test/agents/test_skill_frontmatter.py`（`CONSOLIDATED_SKILLS` 登録済み）。
- 導入前の設計レビューおよび 3 題材パイロット（多視点幾何・一般相対論・2D CFT のノート作成と Lean 4 / Python 検算 / LuaLaTeX PDF ビルド）で得られた実戦フィードバックを 4 枚の参照資料へ反映している。
