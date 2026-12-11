# 実コード直接検証・演繹証明レシピと空虚防止フラグ（L2 / L3）

## 1. Python 純粋関数の記号実行・契約検証（CrossHair）

整数境界・文字列スライス・複雑な数値分岐を持つ純粋 Python 関数に対し、Z3 バックエンドで反例入力を探索する。

```bash
# 契約が 0 件のままサイレント通過する罠を防ぐため、対象確認とセットで回す
uv run --with crosshair-tool --no-project crosshair check path/to/target.py --report_all
# リファクタ前後の関数挙動差分を直接探索する場合:
uv run --with crosshair-tool --no-project crosshair diffbehavior mod:old_fn mod:new_fn
```

- **注意**: C 拡張（NumPy 等）や外部 I/O を含む関数は対象外。反例が出ない場合もループ展開上限内の有界結果として扱い、`Hypothesis` と併用する。

## 2. Rust `Kani` / C・C++ `CBMC`（有界モデル検査・メモリ安全）

インデックス計算・ビット演算・`unsafe` スライス切り出し・整数オーバーフローを実コード上で網羅検査する。

- **Rust (`Kani`)**:

  ```bash
  # 導入済み確認後 (未導入時は無断 install せず L1 網羅テスト完走 + 下記コマンドを提案)
  cargo kani --harness proof_ring_bounds --concrete-playback=print
  ```

  - **空虚防止**: `kani::assume(...)` を書きすぎて到達経路が 0 になる罠を防ぐため、`kani::cover!(...)` マクロで重要分岐（例: wrap-around 発生時）が `SATISFIED` になることを必ず同時確認する。
- **C / C++ (`CBMC`)**:

  ```bash
  cbmc target.c --function parse_packet --bounds-check --pointer-check --signed-overflow-check --unwind 16 --unwinding-assertions
  ```

  - **必須フラグ**: `--unwinding-assertions` を省くと、ループ展開上限を超えた経路が黙って切り捨てられて偽の `VERIFICATION SUCCESSFUL` になるため必ず付ける。

## 3. Dafny（アルゴリズム無界正当性 $\forall N$ の第一選択・L3）

任意サイズ $\forall N$ のソート・区間スケジューリング・木/グラフ操作・プロトコル不変条件の完全証明に適する。

```bash
dafny verify .tmp/formal-verify/Spec.dfy --warn-contradictory-assumptions --warn-redundant-assumptions
dafny audit .tmp/formal-verify/Spec.dfy
```

- **空虚防止の必須チェック**:
  1. `ensures` 節が関数の返り値と実質的に結合していること（`ensures true` や実装未接続の補助補題だけで終わらせない）。
  2. `--warn-contradictory-assumptions` で前提矛盾による Vacuous Pass が 0 件であること。
  3. 実装中の不等号や DP 遷移を 1 箇所壊した変異ファイル `Spec_mutant.dfy` が確実に検証失敗すること（Canary Kill）。
  4. 本番コードが Python / TS / Rust 等の別言語である場合、Dafny の証明だけで本番コードの証明とみなさず、Differential Testing で本番関数と Dafny 仕様（または厳密オラクル）を接続し、その境界を報告する。

## 4. Verus（Rust 無界機能証明） / Lean 4（数学・定理証明）

- **Verus（Rust）**:
  - `#[verifier::external_body]` や `assume(false)` を残したまま完了としない。変異注入で `ensures` が確実に落ちることを確認する。
- **Lean 4**:
  - `sorry`・`admit`・`native_decide`・未承認 `axiom` によるカーネル迂回を防ぐため、証明末尾に `#print axioms <定理名>` を出力してファイルへ保存し、必ず機械監査を通す。Windows では `python3` の代わりに `py -3` または `uv run --no-project python` を使う。

    ```bash
    lake env lean .tmp/formal-verify/Proof.lean > .tmp/formal-verify/axioms.txt; P=$?
    lake env lean .tmp/formal-verify/Proof_mutant.lean >/dev/null 2>&1; C=$?
    python3 ~/.agents/skills/formal-verify/scripts/verify_gate.py audit \
      --witness-exit "$W" --pass-exit "$P" --canary-exit "$C" \
      --lean-axioms-file .tmp/formal-verify/axioms.txt
    ```

  - 許容される標準公理は `propext`・`Classical.choice`・`Quot.sound` のみ（`sorryAx` 等が 1 つでも含まれれば `verify_gate.py` が `REJECTED` を返す）。

## 5. 3-Turn サーキットブレーカー（証明ループ麻痺の防止）

Dafny / Verus / Lean 4 のループ不変条件や補題調整が **3 回連続で収束しない場合**、そのまま証明スクリプトを当て推量でいじり続けることを止める：

1. 即座に L1（Z3 / 小スコープ全探索 / PBT）で **「そもそも証明しようとしている命題に反例（境界バグ）が存在しないか」** を検査する（偽命題は永遠に証明できないため）。
2. 反例が見つかれば実装または仕様のバグとして修正する。反例が無く純粋に補助補題が難しい場合は、L1/L2 の保証結果を確定させた上で詰まっている補題を明示して利用者に判断を仰ぐ。
