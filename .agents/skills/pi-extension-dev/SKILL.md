---
name: pi-extension-dev
description: "pi の機能を足す・変える・直すときの進め方。最初に pi 本体の標準機能・設定と、すでに入れている package で足りるかを見て、足りなければ公開の package を探して評価し (保守・利用実績・権限・版固定)、skill + CLI や MCP で足りるかを判断する。自作は最後の手段で、理由・維持費・撤去条件を記録して利用者が承認したときだけ (ADR-0031)。直すときは、症状の切り分け → 公式の Issue などを先に検索 → 再現 → 原因の確定 → 修理の順。「pi の拡張を作って」「pi に〇〇の機能を足したい」「pi で〇〇ができる拡張はある？」「拡張の不具合を直して」「pi の仕様を調べて」で使う。pi を使うだけの質問や、他のリポジトリの拡張には使わない。"
---

# pi-extension-dev

pi の機能を足す・変えるときは、**既存の拡張・設定の評価が先で、自作は最後の手段**（[ADR-0031](../../../docs/adr/0031-evaluate-existing-extensions-first.md)）。仕組みの正本は `docs/` にある。

## 原則

1. **作る前に探す**: ① pi 標準機能・設定 → ② 導入済み package の設定・機能 → ③ 公開 package の評価・導入 → ④ skill + CLI / MCP → ⑤ 自作。**探した記録なしに自作を提案しない。**
2. **pi 本体の理解が先**: 導入版の公式 docs・型定義・ソースで確かめる（手順: [pi-spec-guide.md](references/pi-spec-guide.md)）。`docs/research/agents/` の過去実測を参照するときは版・日付を照合する。仕様調査だけの依頼はここで終えてよい。
3. **導入は評価・固定・隔離**: 保守・利用実績・権限範囲を評価し、版固定（`npm:<名前>@<版>`）＋権限方針と一緒に入れ、初回は使い捨て環境で試す。
4. **自作は例外・最小**: ①〜④で満たせない理由・維持費・撤去条件を記録し、**利用者の明示承認**を得てから作る。提案には必ず「作らない案」を含める。
5. **事実と推測を分け、試験で固定する**: TUI・実モデル・Windows 等は未確認と明記。skip 件数は必ず報告する。

## 進め方（足す・変える）

1. **要望整理**: 目的・利用場面・成功条件・非目的を明確化（曖昧なら確認）。
2. **調査・評価**: [public-research.md](references/public-research.md) の順序で探索し、取得は**実行しない形**（閲覧・`npm pack` 展開のみ。導入決定まで `install` しない）。
3. **導入（既存で足りる場合）**: `home/.chezmoitemplates/pi-stock-packages` に版固定で 1 行追加 → `pi-permission-policy.json` に権限追加 → 初回試用 → `docs/` 更新。権限が広い・外部送信を伴う場合は段 4 で事前承認を取る。
4. **提案（承認待ち）**: [proposal-template.md](references/proposal-template.md) に沿って 1 回で提示し承認を待つ（案 A: 既存導入 / 案 B: 設定・スキル・MCP 代替 / 案 C: 自作（A・B で足りるなら出さない）、維持費・撤去法・操作変化・供給網リスク）。
5. **自作（最小・承認後のみ）**: `home/dot_pi/agent/local-packages/<名前>/` に pi package 形式で置き、`pi-stock-packages` に `./local-packages/<名前>` を追加（[決定](../../../docs/spec/agent-config-generation.md#自作の拡張の置き場)）。拡張点範囲を自動試験で固定し、ADR-0031 の例外一覧へ追記する。

## 不具合を直すとき

[repair-guide.md](references/repair-guide.md) に従う（症状切り分け → 公式 Issue・変更履歴を先行検索 → 再現 → 原因確定 → 修理・変異確認）。まず該当 package の Issue・更新・設定を確かめ、直せなければ版変更・入れ替え・撤去を選択肢にする。機能追加と不具合修理が混ざっているときは修理を先に行う。

## 終わるとき（共通）

- 導入・実測・自作の結果を `docs/`（[stock package 評価](../../../docs/research/agents/pi-stock-packages-evaluation-2026-11.md)・`docs/research/agents/`・ADR-0031）へ記録する。
- 新しい修理パターンは [repair-guide.md](references/repair-guide.md) へ還流し、`chezmoi apply` の要否と実機確認・未確認項目を利用者へ伝える。
