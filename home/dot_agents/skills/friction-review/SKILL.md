---
name: friction-review
description: "これまでのセッションログから、利用者の不満・摩擦(訂正の頻発、二重承認、ツールのエラーの繰り返し、承認の拒否・時間切れ、手間)を洗い出し、解決する新機能・改善を優先度つきで提案する。「不満点を洗い出して」「使いにくいところを調べて」「摩擦を調べて」「friction review」「ユーザ体験の改善案を出して」で使う。「askが多い」「確認が出すぎる」「許可に足すべき?」で、確認(ask)の件数を数えるときも使う(`--approvals`)。pi の権限設定には阻まれず、確認なしで動く(スクリプトの中の読み取りは権限の判定の対象外)。単発の不具合の調査(oss-research)、規約の追記(agents-md)、案件の記録(sdd-docs)、コード・差分のレビュー(review-loop)には使わない。"
---

# friction-review

セッションログ（`~/.pi/agent/sessions/`）と審査ログを集計し、利用者の摩擦を事前に対策できる形にする。
出力は実行リポジトリの `.tmp/friction/<日付>/` にだけ置く（`.tmp/` が git 管理外か確認し、不可なら `--out` で repo 外を指定）。**ログには秘密や非公開の環境情報が入り得るため、リポジトリには一般化した結論だけを書く。**

## 手順（摩擦の洗い出し）

1. **集計（親）**: `python3 ~/.agents/skills/friction-review/scripts/friction_scan.py --since <YYYY-MM-DD>`（最新のみなら `--session latest`）で `.tmp/friction/<日付>/report.md` と `report.json` を出力する。
2. **分類（`scout`）**: **レポートだけ渡し生ログは渡さない。** 根拠（件数・抜粋）付きで、前提確認不足 / 承認・確認の流れ / ツール設計 / 指示衝突 / 速度・待ち / 理解のずれ / 偽陽性 に分類する。
3. **検証・提案（親）**: `report.md` で裏取りし、不足時のみ該当時刻のログを親が必要な範囲だけ読む。ツール定義 → 設定 → 指示の優先順で「効果 × 費用 × リスク」を比較する（**「何もしない」も選択肢**に含める）。
4. **判断と基準**: `ask` で採用案を尋ね、採用分は一般化した表現で `sdd-docs` に起票し、再計測用の指標件数を残す。

## 確認（ask）の結果の集計（`--approvals`）

```sh
python3 ~/.agents/skills/friction-review/scripts/friction_scan.py --approvals [--json] [--since 2026-10-01]
```

- **このスクリプトは確認なしで動く**（`python3 <スクリプト>` / Windows は `py -3 <スクリプト>` 内の読み取りは権限判定対象外）。一方、親が `read` / `grep` / `bash` で `~/.pi/agent/sessions/` や `extensions/*/logs` を直接読むと回避誘導付き `deny` になるため必ずスクリプトを通す。
- 既定で審査ログ（`~/.pi/agent/extensions/pi-permission-system/logs/pi-permission-system-permission-review.jsonl`）を読む（`--review-log <パス>`、`none` で無効）。規則単位は `<surface>:<matchedPattern>` で、`<surface>:*` が既定の ask に落ちた項目。
- **承認の件数・割合を許可追加の根拠にしない**（内容未確認で押されることがあるため、摩擦の大きさ把握に限る）。許可追加の判断は dotfiles リポジトリの `dotfiles-conventions`（「権限ポリシーを変えるとき」）と `docs/spec/agent-config-generation.md` に照合する。
- 規則あたり 20 件未満は統計判断には不足だが、1 日のログで「何が ask になったか」を見る用途には使える。報告には件数のみ載せ、コマンド文面は載せない。

## 注意

- 明示されていない不満を断定せず（「〜の可能性がある」）、偽陽性やログに残らない取りこぼしがある旨を明記する。出力・抜粋を公開リポジトリにそのまま貼らない。
