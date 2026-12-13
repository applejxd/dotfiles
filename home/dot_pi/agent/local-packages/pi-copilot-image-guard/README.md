# Copilot Gemini の画像ガード

Copilot の Gemini で長時間セッション中に画像が蓄積し、送信上限超過・Prompt Cache 破棄・未読画像ロストを起こす問題を、Pi の送信直前に防ぐ。
標準の Pi で既定有効。自宅・会社で共通に配るが、既定モデルは変更しない。

## 対象と動作（Ephemeral Image Tail）

- `github-copilot` の `openai-completions` 経由で、Gemini 4 Neon・Carbon・Argon・Hydrogen と 3.8 Flash のみが対象。Sol、Claude、Google 直接 API、未確認の将来のモデル ID には触れない。
- **生画像の寿命＝1 正常応答（Ephemeral Tail）**: 送信用コピー（`context_with_system`）において、**「その画像が実際に到達し、後ろに正常完了した `assistant` 応答（`stopReason` が `error` / `aborted` 以外）が 1 つ以上存在する画像」** を無条件で固定テキスト `[確認済みの画像を省略。再確認は元パスを read してください。]` に畳む。元のセッション履歴は書き換えない。
  - **未読画像の完全保護と文鎮化防止（I1・I6）**: タイムアウト・エラー・中断（`stopReason: "error" | "aborted"`）の直後に利用者が「続けて」と送ったり、`custom` 通知や `system` パッチが挟まったりしても、合算が上限内に収まる限り未読画像は省略されず保護される。一方、直前の試行が 11 枚添付や複数枚並列 `read` の 4 MiB 超過（I4）で中断されたあとに利用者が新しい `user` メッセージ（「続けて」ややり直し）を送った場合は、セッションの永久停止（文鎮化）を防ぐため上限内に収まる最古の `user` 境界より前の未到達画像だけを **`[上限超過で送信中止された未到達の画像を省略（モデル未確認）。枚数を減らすか縮小して元パスを再 read してください。]`** に畳む。この未到達省略は「確認済み」と明確に区別され、後続の `assistant` 応答が完了したあとも「確認済み」へ書き換わらず永続固定される（未到達省略が行われた回復試行に限り `warning` 通知を出し、正常応答完了後は再送しない）。
  - **連続ツールループと Prompt Cache 不変性（I2・I3）**: 同一ターン内で何十枚連続で `read` しても、リクエストに乗る生画像は常に直近の未読ステップ分のみに抑えられる。また正常応答ごとのセグメント単位で決定論的に投影するため、確定済みプレフィックス（`OMITTED` / `OMITTED_UNSEEN` の区別を含む）が後続のテキスト増加や再試行で 1 バイトも揺れず、Prompt Cache が破壊されない（通常の確認済み省略では毎ステップの info 通知も出さない）。
  - **視覚記憶の維持**: 常設指示（`AGENTS.md`）により、画像を確認した直後の `assistant` 応答に 1〜3 行の視覚所見を残し、細部の再確認が必要なときだけ元パスを `read` し直す。
- **送信直前のハード上限検査（I4）**: `before_provider_request` は payload を加工せず、送信モデル、JSON と data URL の形式、計画した未読画像との完全一致、および **1 リクエスト最大 10 枚・送信 JSON 最大 4 MiB**（[VS Code の 5 MB 制限](https://github.com/microsoft/vscode/blob/ae7dce46/extensions/copilot/src/extension/prompts/node/panel/toolCalling.tsx)に対する安全マージン）を検査する。画像 0 枚のリクエストは 4 MiB 超過を理由に中止しない。未読画像だけで上限を超える場合や形式不整合時は実測値つきで `error` 通知を出して送信を中止する。
- 対象モデルの `cache warming`（キャッシュ維持のための別リクエスト）は止める。通常のキャッシュ利用は止めない。別の signal で再送され、現在のコンテキスト計画と照合できないため。

## 10 枚対策を Neon 以外にも入れる根拠

2026-11-27 確認。[VS Code の Copilot 実装](https://github.com/microsoft/vscode/pull/310437) は Gemini ファミリ全体に 10 枚のガードをかける。
[Copilot 経由での公開報告](https://github.com/orgs/community/discussions/211800) には、Argon と 3.8 Flash が対象として挙げられ、Argon では 11 枚で HTTP 400 が記録されている（Carbon・Neon・Hydrogen 個別の公開サーバ実測および後段で他拡張が送信 JSON を書き換える組み合わせは未検証）。

## 試験と形式検証

```bash
node --test test/agents/pi_stock/copilot_image_guard.test.mjs
PI_IMAGE_GUARD_TEST_PI=pi uv run --with pytest --no-project pytest test/test_pi_copilot_image_guard.py -q
```

1 行目は単体境界ケースに加え、8 種イベント深さ 4 全探索（4,680 列）・巨大画像 4 種深さ 3 全探索（84 列）と 250 本のランダム長時間トレース（Stateful PBT）で不変条件 I1〜I6 を検証する。2 行目は一時の `settings.json` に package を登録し、合成 PNG と模擬サーバで実 Pi プロセスを起動して検査する。

## 採用しなかった代替と撤去条件

- Pi 1.6.0 / [1.6.1 の `inputLimits`](https://github.com/earendil-works/pi/blob/v1.6.1/packages/coding-agent/docs/models.md#describe-model-input-and-caching) は、画像枚数の記述だけで送信を制限しない。
- [既製 `pi-image-budget` 0.2.0](https://github.com/Aaalice233/pi-image-budget/tree/742e9f0afd1e303117fa28c41c9ef50b9b7e3d66) は現在ターンの未読画像も削り、モデル別の無効化やサイズ超過中止を持たない。
- 先頭（最古）から 4 MiB 予算ギリギリまで残して削る旧方式は、テキスト増加のたびに先頭側の置換境界がズレて Prompt Cache を無効化し、エラー後の「続けて」で未読画像を失うため廃止した。
- Pi 本体・Copilot 側・既製品で同等の対策が入ったら撤去する（手順は `docs/spec/agent-config-generation.md` の「Copilot Gemini の画像ガード」を参照）。
