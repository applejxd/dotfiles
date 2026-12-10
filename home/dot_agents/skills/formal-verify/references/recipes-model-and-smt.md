# 状態機械・Stateful PBT・SMT・仕様モデリング実行レシピ（L1 / L2）

一時検証スクリプトは作業ツリー直下の `.tmp/formal-verify/` で実行し、リポジトリに残す価値のある軽量網羅検査・反例回帰テストだけを `test/`（または `tests/`）へ昇格させて `.tmp/formal-verify/` を消す。

## 1. Python 小スコープ BFS 全探索 ＋ 関数注入型 Canary（依存ゼロ・L1）

状態と遷移を純粋関数 `step(state, event)` に切り出し、同一の `check_model(step_fn)` に本実装と壊した変異版を渡す。

```python
from collections import deque
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / ".agents/skills/formal-verify/scripts"))
from verify_gate import audit_callable

EVENTS = ("enqueue", "start", "fail", "retry_timer", "cancel")

def check_queue_spec(step_fn):
    init = ("idle", 0, False)  # (status, running_count, cancelled)
    q = deque([(init, ())])
    visited = {init}
    while q:
        state, trace = q.popleft()
        status, running, cancelled = state
        assert running <= 1, f"二重実行反例: {trace} -> {state}"
        assert not (cancelled and status == "running"), f"キャンセル後復活反例: {trace} -> {state}"
        if len(trace) >= 6:
            continue
        for ev in EVENTS:
            nxt = step_fn(state, ev)
            if nxt not in visited:
                visited.add(nxt)
                q.append((nxt, (*trace, ev)))

# Witness: キャンセルと再試行が競合する状態へ実際に到達できることを確認
def witness_fn(step_fn):
    s = step_fn(step_fn(step_fn(("idle", 0, False), "enqueue"), "start"), "fail")
    return step_fn(s, "cancel")[2] is True

report = audit_callable(
    check_queue_spec,
    real_impl=real_step,  # 対象の本番遷移関数
    mutants={"missing_cancel_guard": buggy_step_without_cancel_check},  # ガードを抜いた変異版
    witness_fn=witness_fn,
)
assert report["ok"], report
```

## 2. 実コード接続: Stateful PBT（Hypothesis / fast-check）

抽象モデルと本番クラスを同時に動かし、全ステップで状態・戻り値が一致することを検証する（Differential Stateful Testing）。

- **Python (`Hypothesis`)**:

  ```bash
  uv run --with hypothesis --with pytest --no-project pytest .tmp/formal-verify/test_stateful.py -q
  ```

  `RuleBasedStateMachine` で `@rule` ごとに本番オブジェクトと素朴な辞書モデルの両方を更新し、`@invariant` で一致を `assert` する。
- **TypeScript (`fast-check`)**:
  既存プロジェクトに `fast-check` がある（または開発依存として合意済み）場合、`fc.commands([...])` と `fc.modelRun(() => ({ model, real }), cmds)`（非同期競合は `fc.scheduledModelRun`）で最小反例列を取得する。

## 3. SMT ソルバ（Z3 / cvc5）による同値性・未定義穴・死にルール検査

80 行の `if-elif` リファクタリングや権限ポリシー変更で「1 入力の取りこぼしも許さない」場合の標準レシピ：

```bash
uv run --with z3-solver --no-project python .tmp/formal-verify/check_policy.py
```

検査すべき 3 つの直交性質（仕様丸写しを避ける）：

1. **新旧同値性**: `s.add(domain_constraints); s.add(old_expr != new_expr)` → `unsat` なら全入力で完全一致、`sat` なら `s.model()` が食い違う具体的入力。
2. **完全性・無矛盾性**: `¬(allow_expr ∨ deny_expr)` が `unsat`（未定義穴なし）、`allow_expr ∧ deny_expr` が `unsat`（優先順位なしの衝突なし）。
3. **死にルール不在**: 各ルール $i$ について「先行ルール $1..i-1$ がすべて偽 かつ ルール $i$ が真」が `sat` であること（`unsat` なら永遠に発火しない死にルール）。
4. **Canary**: 新テーブルの 1 行の優先順や条件をわざと反転させた式で `old_expr != mutant_expr` が `sat` になることを必ず確認する。

## 4. Quint / TLA+ TLC / Alloy 6（L2 仕様モデル検査）

主体数・非同期メッセージ・ネットワーク分断・グラフ構造が絡み、手書き Python BFS では状態表現が煩雑になるときに昇格する。

- **Quint（Informal Systems、型付き・TS 風構文）**:

  ```bash
  # 1) Witness (正常完了に到達できるか: 否定不変条件 neverCompletes が破れて非0終了すれば到達成功 W=0 と正規化)
  npx -y @informalsystems/quint run .tmp/formal-verify/spec.qnt --invariant=neverCompletes && W=1 || W=0
  # 2) Pass / Verify (ランダム探索 run と Apalache 記号検証 verify を区別すること)
  npx -y @informalsystems/quint run .tmp/formal-verify/spec.qnt --invariant=safetyInv --max-steps=20
  # Apalache / Java 導入済み環境での有界網羅検証:
  npx -y @informalsystems/quint verify .tmp/formal-verify/spec.qnt --invariant=safetyInv --max-steps=12
  ```

  ※ `quint run`（シミュレーション）の通過を `quint verify`（網羅検証）の通過と混同して報告しないこと。
- **TLA+ TLC**:
  `java -jar tla2tools.jar -deadlock -config MC.cfg Spec.tla`（通常検査 `MC.cfg`・到達確認 `MC_sanity.cfg`・変異失敗確認 `MC_bug.cfg` の 3 点で確認する）。
- **Alloy 6 CLI**:
  グラフ・DAG・RBAC 関係制約に適用する。**注意**: `fact` で不正状態を定義域から消すとエラー処理が未検査になるため、検査対象は `pred` と `check` で書き、`run` で非空インスタンスの存在（Witness）を先に確認する。
