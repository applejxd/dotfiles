# formal-verify（形式的検証＆保証ラダー）

真偽で書ける性質（不変条件・同値・整合・境界安全など）と組み合わせ・順序・境界の探索を要し、純粋ロジックへ切り出せる問題について、①**設計・実装・改修する時点の予防**、または②**レビュー・デバッグで反例や回帰が 2 回以上反復したときの打破**として発火し、網羅探索から厳密形式手法まで最適ルーティングする汎用スキル（`home/dot_agents/skills/formal-verify/`。例: 状態遷移・並行制御・複雑な認可/決定表・グラフ構造・境界値/`unsafe`・重要アルゴリズム）。特定分野ワードへのアンカリングを避け、構造 3 条件で適用可否を判定し、仕様未確定・定性指摘・外部環境依存・単純 CRUD を除外する。
旧 pstack 由来の散文 5 スキル（`verify-state`・`verify-behavior`・`blast-radius`・`prevent-repeat`・`reframe`）は、実測監査（[設計・監査記録](../research/agents/formal-verify-design-2026-12.md)）に基づき本スキルとグローバル `AGENTS.md` の視覚・未公開情報露出検品 1 行へ統合・置換した（2026-12-10。配備済みの旧 5 ディレクトリは `home/.chezmoiremove` で削除する）。

通常の検証設計・外部境界・テスト監査や高速化は [test-design](test-design.md) が担い、探索を要する純粋ロジックは本スキルが担う。

[ドキュメント一覧へ戻る](../index.md)

## 構成と責務

| ファイル | 役割 |
| --- | --- |
| `SKILL.md` | 入口（≤ 1,200 字）。単純 CRUD / 文言変更の免除判定、初心者向け「バグ・レーダー」提示、5 系統ルーティング、空虚証明・乖離・サボり防止の 4 鉄則 |
| `scripts/verify_gate.py` | 標準ライブラリのみの補助 CLI。`probe`（PATH 上の検証器・一時実行ランナー検知）と `audit`（Witness / Pass / Canary 終了コード・探索状態数・Lean 公理出力の機械検査）、および Python 検証スクリプト向け `audit_callable` を提供する |
| `references/routing-and-guide.md` | 網羅幅（Breadth T1〜T3）× 実コード一致度（Fidelity F1〜F3）の二軸モデル、初心者向け用語翻訳、詳細ルーティング表、反合理化テーブル |
| `references/recipes-model-and-smt.md` | Python 小スコープ BFS + `Hypothesis` / `fast-check` Stateful PBT / SMT（`z3-solver`・`cvc5`）同値・死にルール検査 / `Quint` / `TLA+` TLC / `Alloy 6` レシピ |
| `references/recipes-code-and-proof.md` | `CrossHair` / Rust `Kani` / C `CBMC`（`--unwinding-assertions` 必須）/ `Dafny` / `Verus` / `Lean 4`（`#print axioms` 監査）レシピと 3 回未収束サーキットブレーカー |

## 権限・安全境界

- **任意コマンド実行の非保持**: `pi-permission-policy.json` では `python3 <script>`（`-c` / `-m` なし）が読み取り効果として扱われるため、`verify_gate.py` は `subprocess` による外部コマンド実行を一切持たない。検証コマンド自体はエージェントが通常の `bash` ツールで実行し、既存の権限ポリシーに従う。
- **無断インストールの禁止**: 未導入の検証器（`Kani`・`Dafny`・`Lean 4` 等）が必要な場合でも、利用者の承認なしにシステム全体へ導入しない。追加導入不要の L1 検査（標準 Python BFS / `uv run --with` / `npx` 等）を先に完走させ、`[保証済み範囲]` と `[未保証の境界]` を分けて上位手法の導入・実行コマンドを提案する。
- **空虚証明（Vacuous Pass）と仕様弱体化（Spec 緩和）の禁止**: 単独の `exit 0` を合格とせず、①到達確認（Witness）、②本実装合格（Pass）、③同一仕様に変異実装を入れた失敗確認（Canary Kill）の 3 条件を要求する。実コードが落ちた後に `assume` 追加等で仕様側を弱める編集は禁じる。
