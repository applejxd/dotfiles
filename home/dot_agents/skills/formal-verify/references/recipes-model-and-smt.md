# 直接探索・モデル差分・SMT のレシピ

一時の検証スクリプトは作業ツリー直下の `.tmp/formal-verify/` に置く。
残す価値のある軽い網羅検査と反例の回帰テストだけを `test/`（または `tests/`）へ移し、`.tmp/formal-verify/` は消す。

## 1. 本番の遷移関数を直接探索する（BFS）

状態を値（ハッシュできるもの）にできる遷移関数は、本番のものをそのまま呼ぶ。
次の例の `jobs.step(state, event)` は、対象の本番コードに読み替える。

```python
from collections import deque
from copy import deepcopy
from dataclasses import astuple, replace

from jobs import INIT, step  # 本番の遷移関数

EVENTS = ("enqueue", "start", "fail", "retry_timer", "cancel")
MAX_DEPTH = 6


class SpecViolation(Exception):
    """仕様違反。TypeError などの実行の失敗と区別する。"""


def require(condition, detail):
    """python -O でも消えない確認（assert は消える）。"""
    if not condition:
        raise SystemExit(f"検証失敗: {detail}")


def check(state, event, nxt, trace):
    # 期待値は仕様から書く（本番の分岐を写さない）。遷移の前後を比べる
    if type(nxt.cancelled) is not bool:  # 0 == False は重複排除で混ざるので、先に型を確かめる
        raise SpecViolation(f"cancelled が真偽値でない: {trace} -> {nxt}")
    if event == "cancel" and not nxt.cancelled:
        raise SpecViolation(f"取消が反映されない: {trace} -> {nxt}")
    if state.cancelled and not nxt.cancelled:
        raise SpecViolation(f"取消が失われる: {trace} -> {nxt}")
    if event != "cancel" and not state.cancelled and nxt.cancelled:
        raise SpecViolation(f"取消していないのに取消済み: {trace} -> {nxt}")
    if nxt.cancelled and nxt.phase == "running":
        raise SpecViolation(f"取消後の実行: {trace} -> {nxt}")


def explore(step_fn):
    """深さ MAX_DEPTH まで探索し、(状態の数, 検査した辺の数) を返す。"""
    queue = deque([(INIT, ())])
    seen = {astuple(INIT)}  # 全フィールドをキーにする（== が無視する項目も落とさない）
    edge_count = 0
    while queue:
        state, trace = queue.popleft()
        if len(trace) == MAX_DEPTH:
            continue
        for event in EVENTS:
            nxt = step_fn(deepcopy(state), event)  # 入力を書き換える実装でも、遷移前の値を残す
            edge_count += 1
            check(state, event, nxt, (*trace, event))  # 重複排除より先に、全辺を検査する
            if astuple(nxt) not in seen:
                seen.add(astuple(nxt))
                queue.append((nxt, (*trace, event)))
    return len(seen), edge_count


def replay(step_fn, events):
    """操作列を初期状態から順に実行して検査し、通った状態の列を返す。"""
    states = [INIT]
    for i, event in enumerate(events):
        states.append(step_fn(deepcopy(states[-1]), event))
        check(states[-2], event, states[-1], events[: i + 1])
    return states


def ignore_cancel(state, event):
    """変異: 再試行待ちの取消だけを無視する（本番を包み、写しは作らない）。"""
    if state.phase == "retry_wait" and event == "cancel":
        return state
    return step(state, event)


def revive_on_timer(state, event):
    """変異: 取消済みのジョブをタイマーで復活させる。"""
    if state.cancelled and event == "retry_timer":
        return replace(state, cancelled=False, phase="running")
    return step(state, event)


# 辺の検査は初期状態を見ないので、ここで確かめる
require(astuple(INIT) == ("idle", False) and type(INIT.cancelled) is bool, "初期状態が仕様と違う")
state_count, edge_count = explore(step)  # 本番の合格
print(f"深さ {MAX_DEPTH}: 状態 {state_count}、辺 {edge_count}")
# 到達: 狙う競合の操作列が上限内にあり、本番で実際にその状態を通る
RACE = ("enqueue", "start", "fail", "cancel", "retry_timer")
require(len(RACE) <= MAX_DEPTH, "競合の操作列が探索の上限を超える")
before_cancel = replay(step, RACE)[3]  # 4 手目の取消の直前
require(before_cancel.phase == "retry_wait" and not before_cancel.cancelled, "再試行待ちの取消に未到達")

for expected, mutant in (("取消が反映されない", ignore_cancel), ("取消が失われる", revive_on_timer)):
    try:
        explore(mutant)
    except SpecViolation as violation:  # これ以外の例外は、検出に数えず失敗させる
        require(expected in str(violation), f"狙いと違う違反: {violation}")
    else:
        raise SystemExit(f"変異を検出できない（仕様が空虚）: {expected}")
```

- 述語は本番の仕様に合わせて書き直す。取消のように「以後ずっと」の性質は、遷移の前後を比べて書く。遷移後の値だけを見ると、値を戻して復活する欠陥を見逃す。
- 到達は、狙う競合の操作列を上限内で実際に再生して確かめる。重複排除した辺をつなぐと、短い別経路の辺が混ざり、上限を超える経路まで到達済みに見える。
- この例の前提は、遷移が状態とイベントだけで決まり、状態の違いがすべてキーの違いになること。前提が崩れる対象には、この形をそのまま使わない。
- 探索が並べるのはイベントの順序だけで、1 イベントは不可分とみなす。本番の 1 イベントの途中に、検査する性質に影響する別の処理が割り込めるなら（`await`、別プロセス、弱い DB 分離レベルなど）、割り込み点でイベントを分けて探索するか、その割り込みは未保証と報告する。
- `step` には状態の写しを渡す。そのまま渡すと、入力をその場で書き換える実装で遷移前後が同じ値に見え、違反を見逃す。
- 状態の重複排除は、到達する状態を調べるためのもので、全操作列の網羅ではない。
- 重複排除のキーには、遷移と述語に影響する値をすべて入れる（`==` が無視するフィールド、時計・キャッシュ・オブジェクトの内部状態も）。漏れがあると、違う状態が同じとみなされて上限内の違反を見逃す。保証できなければ重複排除をやめ、次節のように操作列を列挙する。
- 報告には、深さ・イベントの種類・状態の数・辺の数を実測で書く。

## 2. 独立モデルとの差分（conformance）

本番を直接の述語で検査しにくいときは、仕様から書いた素朴なモデルと本番に、同じ操作列を流して比べる。
モデルは本番の分岐を写さない。
生成直後の状態も比べ、到達と狙った変異の検出も同じ比較で確かめる。

```python
from itertools import product

from jobs import BoundedQueue  # 本番（容量 2 の FIFO）

OPS = ("push_a", "push_b", "pop")
MAX_LENGTH = 4


class Mismatch(Exception):
    """仕様モデルとの不一致。実行の失敗と区別する。"""


def require(condition, detail):
    if not condition:
        raise SystemExit(f"検証失敗: {detail}")


def model_apply(items, op):
    """仕様: 容量 2 の FIFO。(次の状態, 戻り値) を返す。"""
    if op == "pop":
        return (items[1:], items[0]) if items else ((), None)
    if len(items) == 2:
        return items, False
    return (*items, op[-1]), True


def same(actual, expected, ops):
    if type(actual) is not type(expected) or actual != expected:  # 型も契約に含む（1 と True を区別する）
        raise Mismatch(f"{ops}: 本番 {actual!r} / 仕様 {expected!r}")


def compare(make_queue):
    """長さ 0〜MAX_LENGTH の全操作列を流し、本番で通った (操作前の状態, 操作) を返す。"""
    reached = set()
    for length in range(MAX_LENGTH + 1):
        for ops in product(OPS, repeat=length):  # 重複排除なし
            real, items = make_queue(), ()
            same(real.snapshot(), items, ())  # 生成直後も比べる
            for i, op in enumerate(ops):
                reached.add((real.snapshot(), op))
                items, expected = model_apply(items, op)
                same(real.apply(op), expected, ops[: i + 1])
                same(real.snapshot(), items, ops[: i + 1])
    return reached


class AcceptsOverflow(BoundedQueue):
    """変異: 満杯への投入を成功と答える。"""

    def apply(self, op):
        if op != "pop" and len(self.snapshot()) == 2:
            return True
        return super().apply(op)


reached = compare(BoundedQueue)  # 本番の合格
require((("a", "b"), "push_a") in reached, "満杯への投入に未到達")
require(((), "pop") in reached, "空からの取出しに未到達")
try:
    compare(AcceptsOverflow)
except Mismatch as mismatch:
    require("本番 True / 仕様 False" in str(mismatch), f"狙いと違う不一致: {mismatch}")
else:
    raise SystemExit("変異を検出できない（比較が空虚）")
```

- 操作列は長さに指数で増える。上限を下げるか、状態機械 PBT（Hypothesis の `RuleBasedStateMachine`、fast-check の `fc.commands`）に替える。道具が利用先の依存になければ、合意を取る。
- 状態機械 PBT は乱択である。反例が出なくても証明ではなく、探索したサンプルの合格として報告する。
- 重要な操作の組（例: キャンセル後の再試行）が実際に流れたことを数え、到達を確認する。

## 3. SMT（Z3 など）の反例と定義域

条件式・決定表・リファクタの新旧同値は、反例を探す形にする。
`unsat`・`sat`・`unknown` を区別する。

```python
from z3 import And, Bool, Int, Not, Solver, sat, unknown, unsat

age = Int("age")
member = Bool("member")
domain = And(age >= 0, age <= 150)  # 仕様の定義域


def expect(label, wanted, *constraints):
    solver = Solver()
    solver.set("timeout", 10_000)
    solver.add(*constraints)
    result = solver.check()
    if result != wanted:
        if result == unknown:  # 証明にも反例にも数えない
            detail = solver.reason_unknown()
        else:
            detail = solver.model() if result == sat else "充足する入力がない"
        raise SystemExit(f"{label}: {result}（期待 {wanted}）: {detail}")


old = And(age >= 18, member)
new = And(member, Not(age < 18))
mutated = And(member, age > 18)  # 境界を 1 つずらした変異

expect("定義域が空でない", sat, domain)  # 空なら後の unsat は空虚
expect("重要な分岐に到達", sat, domain, old)
expect("新旧が定義域内で一致", unsat, domain, old != new)
expect("変異を検出", sat, domain, old != mutated)
```

調べる性質の例:

1. **新旧同値**: `domain ∧ (old ≠ new)` が `unsat`。`sat` なら model が食い違う入力。
2. **完全性・無矛盾**: `domain ∧ ¬(allow ∨ deny)` が `unsat`（穴がない）。`domain ∧ allow ∧ deny` が `unsat`（衝突がない）。
3. **発火しないルール**: `domain ∧ 先行ルールがすべて偽 ∧ ルール i が真` を調べる。`sat` ならルール i は発火でき、`unsat` なら定義域内で発火しない（死にルール）。

- 定義域の制約は仕様から書く。制約を増やすほど `unsat` は簡単になるので、後から足して通さない。
- `sat` の model は本番の関数にも入れて再現する。
- 式が本番コードの手書きの写しなら、`unsat` は式どうしの一致でしかない（モデル単独の保証）。本番には、境界値と model を含む入力の差分検査で接続する。
- `unknown`・タイムアウトは未解決として報告する。

## 4. 仕様モデル検査（選択肢）

主体数・非同期メッセージ・関係構造で手書きの探索が煩雑になるときは、Quint・TLA+（TLC）・Alloy などが選択肢になる。
このスキルはこれらのコマンドを実証していないので、利用先の版の公式文書で確認し、導入は合意を取る。

- 到達の確認は、反例の中身が目的の状態であることを読む。終了コードが非 0 というだけでは、構文エラーや起動失敗と区別できない。
- ランダムなシミュレーションの合格を、有界の網羅検証の合格と混同しない。
- 前提（Alloy の `fact` など）で不正な状態を定義域から消すと、その扱いは未検査になる。
- モデルだけの結果を、本番の保証にしない。
