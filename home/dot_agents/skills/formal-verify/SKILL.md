---
name: formal-verify
description: "状態遷移・並行/再試行/キャンセル・複雑な認可/決定表・グラフ整合・境界値/unsafe・重要アルゴリズムを『設計・実装・改修する時点』で発火し、バグ発生前に小スコープ全探索・Stateful PBT・SMT(Z3/cvc5)・仕様モデル(Quint/TLA+/Alloy)・コード検証(CrossHair/Kani/CBMC)・演繹証明(Dafny/Verus/Lean 4)へ最適ルーティングして実コード適合と空虚証明防止まで通す。単純な文言・見た目・定型CRUD変更には使わない。"
---

# 予防的・形式的検証（formal-verify）

壊れやすいロジックを**作る・変える時点**で機械検証を通す。単純な文言・見た目・定数・CRUDは免除。

## 1. バグ・レーダー（最大6行）

実装前に提示し **L1は即実行**（`references/routing-and-guide.md`）：**潜む事故**／**L1保証範囲**（Breadth×Fidelity）／**L2・L3昇格案**（曖昧点は2〜3問確認）。

## 2. 構造別ルーティング

`verify_gate.py probe`（`~/.agents/skills/formal-verify/scripts/`）で確認。無断導入禁止（`uv run --with`/`npx` 可。未導入はL1完走＋未保証境界と上位案を提示）：

1. **順序・並行・再試行・キャンセル** → Python BFS＋PBT（`Hypothesis`/`fast-check`）｜L2: **Quint**/**TLA+**/**P**（`references/recipes-model-and-smt.md`）
2. **決定表・認可・新旧同値** → **SMT**（`z3-solver`/`cvc5`: `Old!=New`・穴・死にルール）
3. **グラフ・DAG・RBAC** → Z3関係制約＋PBT｜L2: **Alloy** 6
4. **実コード境界・`unsafe`** → **CrossHair**+PBT｜Rust:**Kani**｜C:**CBMC**（`--unwinding-assertions`）（`references/recipes-code-and-proof.md`）
5. **任意サイズ $\forall N$ 正当性** → $N\le 6$ 全探索＋差分検査｜L3: **Dafny**/**Verus**/**Lean 4**（3回未収束はL1反例確認）

## 3. 4鉄則

1. **スキップ禁止**: 自己判断で通常テストに下げない（明示不要のみ引用でLv0。遠慮はL1実行）。
2. **独立仕様**: 純粋関数に分離し、分岐を写さずオラクル・同値・保存則・冪等性を検査。
3. **Canary 監査**: 到達・本実装合格・**同一仕様で変異FAIL**を `verify_gate.py audit`（Lean `#print axioms`・Dafny `--warn-contradictory-assumptions`）で確認。
4. **実コード直結 & Spec-Lock**: 差分PBT・回帰テストを `test/` に残す。**失敗後の `assume` 緩和厳禁**。`[保証済み範囲]`・`[未保証の境界]` を明記。
