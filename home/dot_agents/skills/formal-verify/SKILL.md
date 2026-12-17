---
name: formal-verify
description: "真偽で書ける性質（不変条件・同値・整合・境界安全など）と組み合わせ・順序・境界の探索を要し、純粋ロジックへ切出せる問題について、①設計・実装・改修時点の予防、または②レビュー・デバッグで反例や回帰が2回以上反復したときの打破として発火（例: 状態遷移・並行/再試行/キャンセル・認可/決定表・グラフ・境界値/unsafe・重要アルゴリズム）。小スコープ全探索・Stateful PBT・SMT(Z3/cvc5)・仕様モデル(Quint/TLA+/Alloy)・コード検証(CrossHair/Kani/CBMC)・演繹証明(Dafny/Verus/Lean 4)へ最適ルーティングし、実コード適合と空虚証明防止まで通す。仕様未確定・見た目や命名など定性指摘・外部環境依存・単純な文言/CRUD変更には使わない。"
---

# 形式的検証（formal-verify）

**設計・実装・改修**または**レビュー・修正で反例・回帰が2回以上反復**したときに使う。分野名ではなく**3条件**（真偽で書ける性質／組合せ・順序・境界の探索／純粋ロジックへ切出可）で判定（仕様未確定・定性・外部依存・単純CRUDは免除、`references/routing-and-guide.md`）。

## 1. バグ・レーダー（最大6行）

着手前提示・**L1即実行**：潜む事故／L1保証範囲（Breadth×Fidelity）／L2・L3昇格案（曖昧点は2〜3問確認）。

## 2. 構造別ルーティング

`python3 ~/.agents/skills/formal-verify/scripts/verify_gate.py probe` で確認。無断導入不可（`uv run --with`/`npx`可。未導入はL1完走＋未保証境界・上位案提示）：

1. **順序・並行・再試行・キャンセル** → Python BFS＋PBT（`Hypothesis`/`fast-check`）｜L2: **Quint**/**TLA+**/**P**（`references/recipes-model-and-smt.md`）
2. **決定表・認可・新旧同値** → **SMT**（`z3-solver`/`cvc5`: `Old!=New`・穴・死にルール）
3. **グラフ・DAG・RBAC** → Z3関係制約＋PBT｜L2: **Alloy** 6
4. **実コード境界・`unsafe`** → **CrossHair**+PBT｜Rust:**Kani**｜C:**CBMC**（`--unwinding-assertions`）（`references/recipes-code-and-proof.md`）
5. **任意サイズ $\forall N$ 正当性** → $N\le 6$ 全探索＋差分検査｜L3: **Dafny**/**Verus**/**Lean 4**（3回未収束はL1反例確認）

## 3. 4鉄則

1. **スキップ禁止**: 自己判断で通常テストへ下げない（明示不要のみLv0、遠慮はL1）。
2. **独立仕様**: 純粋関数化し、分岐を写さずオラクル・同値・保存則・冪等性を検査。
3. **Canary監査**: 到達・合格・**変異FAIL**を `verify_gate.py audit`（Lean `#print axioms`・Dafny矛盾警告）で確認。
4. **実コード直結&Spec-Lock**: 差分PBT・回帰を`test/`へ残す。**失敗後 `assume` 緩和厳禁**。`[保証済み範囲]`/`[未保証の境界]` 明記。
