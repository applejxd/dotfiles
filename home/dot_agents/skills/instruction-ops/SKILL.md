---
name: instruction-ops
description: "AGENTS.md や SKILL.md の新規作成・整理、スキルの description 改善、会話で得た知見の追記提案を行う。既定は差分提案まで、反映は明示依頼時のみ。複数モデルのクリーンな delegate で Full vs Ablated と発火ルーティングを実測し KEEP / PRUNE / REWRITE を判定する。「AGENTS.md を整理して」「この知見を指示に残したい」「スキルを作って」「スキルが発想を縛っていないか調べて」「誤発火や不要な段落を調べて」で使う。仕様・ADR は sdd-docs、README は readme-writer、過去ログの引き継ぎ・摩擦集計は session-ops、コード差分の反復レビューは review-loop。"
allowed-tools: Read, Write, Edit, Grep, Glob, Bash(uv run pre-commit run --files *)
---

# 指示・スキルの作成と監査

1. **`AGENTS.md` の新規作成・整理**: [再構成の手順](references/rebuild.md)で調べ、利用者への質問を通して草稿を作る。他ツール固有の指示ファイルは新設しない。
2. **会話の知見を追記**: [会話からの追記](references/append-from-conversation.md)に従い、繰り返し必要な規則と一時的な知見を分けて差分だけ提案する。
3. **`SKILL.md` の作成・改稿、発火条件の改善**: [スキルの設計と作成](references/skill-authoring.md)を読む。創作・探索を含む設計や、スキルが発想を縛る原因の点検には[方向と自由度の設計](references/creative-design.md)も使う。
4. **実測監査**: [Ablation・ルーティング監査](references/ablation-audit.md)の汚染防止 4 原則に従う。クリーンな `delegate` で正例・負例を比較し、`AGENTS.md` は節単位、`SKILL.md` は発火と本文を別々に判定する。

既定は差分・監査結果の提案まで。利用者の明示依頼なしに対象ファイルへ書き込まない（共通指示「合意したルールの記録」が適用される反映は、その条件の範囲で依頼に含む）。会話の文脈・利用者確認・監査の比較が必要なので `context: fork` は付けない。
