import assert from "node:assert/strict";
import test from "node:test";
import guard from "../../../home/dot_pi/agent/local-packages/pi-copilot-image-guard/src/index.js";

const ids = ["gemini-3.8-flash", "gemini-4-argon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon"];
const model = (id = ids.at(-1), provider = "github-copilot", api = "openai-completions") => ({ id, provider, api });
const image = (n, size = 12) => ({ type: "image", mimeType: "image/png", data: Buffer.alloc(size, n).toString("base64") });
const message = (role, ...parts) => ({ role, content: parts });
const url = (part) => `data:${part.mimeType};base64,${part.data}`;
const wireImage = (part) => ({ type: "image_url", image_url: { url: url(part) } });
const outbound = (id, messages) => ({
  model: id,
  messages: messages
    .filter((m) => !(m.role === "bashExecution" && m.excludeFromContext))
    .map((m) => {
      if (m.role === "bashExecution") {
        return { role: "user", content: [{ type: "text", text: `Ran \`${m.command}\`\n${m.output ?? ""}` }] };
      }
      if (m.role === "branchSummary" || m.role === "compactionSummary") {
        return { role: "user", content: [{ type: "text", text: m.summary ?? "" }] };
      }
      if (m.role === "assistant") {
        // OpenAI completions では toolCall は tool_calls フィールドに変換され、content には text のみ残る。
        const parts = Array.isArray(m.content) ? m.content : [];
        const textParts = parts.filter((part) => part.type === "text");
        const toolCalls = parts
          .filter((part) => part.type === "toolCall")
          .map((part) => ({
            id: part.id,
            type: "function",
            function: { name: part.name, arguments: JSON.stringify(part.arguments ?? {}) },
          }));
        return toolCalls.length > 0
          ? { role: "assistant", content: textParts.length ? textParts : null, tool_calls: toolCalls }
          : message("assistant", ...textParts);
      }
      const role = m.role === "toolResult" || m.role === "custom" ? "user" : m.role;
      const content = typeof m.content === "string"
        ? [{ type: "text", text: m.content }]
        : (m.content ?? []).map((part) => (part.type === "image" ? wireImage(part) : part));
      return message(role, ...content);
    }),
  tools: [{ type: "function", function: { name: "test" } }],
});
const custom = (customType, content, extra = {}) => ({ role: "custom", customType, content, display: true, ...extra });
const images = (payload) => payload.messages.flatMap((m) => (Array.isArray(m.content) ? m.content : []).filter((part) => part.type === "image_url").map((part) => part.image_url.url));
const many = (n) => Array.from({ length: n }, (_, i) => image(i + 1));

function hooks(selected = model()) {
  const handlers = new Map();
  guard({ on: (event, handler) => handlers.set(event, handler) });
  const controller = new AbortController();
  const notices = [];
  const ctx = { model: selected, signal: controller.signal, abort: () => controller.abort(), hasUI: true, ui: { notify: (...args) => notices.push(args) } };
  const project = (messages) => handlers.get("context_with_system")({ messages }, ctx)?.messages ?? messages;
  const request = (payload) => handlers.get("before_provider_request")({ payload }, ctx);
  const run = (messages) => {
    const payload = outbound(ctx.model.id, project(messages));
    assert.equal(request(payload), undefined, "送信直前は検査のみ");
    return payload;
  };
  const cacheWarming = () => handlers.get("cache_warming_decision")({ action: "warm" }, ctx);
  const sessionStart = () => handlers.get("session_start")({ type: "session_start", reason: "new" }, ctx);
  return { ctx, notices, project, request, run, cacheWarming, sessionStart };
}

for (const id of ids) {
  test(`${id}: 今回とツールの画像を保護し、履歴の最古から減らす`, () => {
    const { ctx, notices, run, cacheWarming } = hooks(model(id));
    assert.deepEqual(cacheWarming(), { action: "stop" });
    const old = many(9);
    const latest = [image(10), image(11)];
    const transcript = [message("user", ...old), message("assistant"), message("user", latest[0]), message("toolResult", latest[1])];
    const before = structuredClone(transcript);
    const sent = run(transcript);
    assert.deepEqual(images(sent), [...old.slice(1), ...latest].map(url));
    assert.deepEqual(transcript, before);
    assert.equal(1, sent.tools.length);
    assert.equal(ctx.signal.aborted, false);
    assert.match(notices[0][0], /1 枚省略/);
  });
}

test("ちょうど 10 枚なら変更しない", () => {
  const { ctx, project, request } = hooks();
  const transcript = [message("user", ...many(10))];
  assert.equal(project(transcript), transcript);
  assert.equal(request(outbound(ctx.model.id, transcript)), undefined);
  assert.equal(ctx.signal.aborted, false);
});

test("現在ターンの入力＋ツール画像が 11 枚なら中止する", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [message("user", ...many(10)), message("toolResult", image(11))];
  assert.equal(11, images(run(transcript)).length);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /11 枚/);
});

test("少数の大画像: 過去の画像だけ除き、現在の画像だけで超過なら中止", () => {
  const a = hooks();
  const transcript = [message("user", image(1, 2_000_000)), message("user", image(2, 2_000_000))];
  const sent = a.run(transcript);
  assert.deepEqual(images(sent), [url(transcript[1].content[0])]);
  assert.ok(Buffer.byteLength(JSON.stringify(sent)) <= 4 * 1024 * 1024);
  assert.equal(a.ctx.signal.aborted, false);
  const b = hooks();
  const large = [message("user", image(1, 3_200_000))];
  assert.equal(1, images(b.run(large)).length);
  assert.equal(b.ctx.signal.aborted, true);
});

test("同じ『続けて』が履歴にあってもネイティブの role を使って現在を保護する", () => {
  const { ctx, run } = hooks();
  const repeated = message("user", { type: "text", text: "continue" });
  const transcript = [repeated, message("toolResult", ...many(10)), repeated, message("toolResult", image(11))];
  assert.deepEqual(images(run(transcript)), [...many(10).slice(1), image(11)].map(url));
  assert.equal(ctx.signal.aborted, false);
});

test("長いテキスト履歴があるとき、画像単体が 3.5 MiB 未満でも全体 4 MiB に収まるよう過去画像を削る", () => {
  const { ctx, notices, run } = hooks();
  const longText = { type: "text", text: "a".repeat(2_000_000) };
  const transcript = [
    message("user", longText, image(1, 1_000_000), image(2, 1_000_000)),
    message("assistant", { type: "text", text: "ok" }),
    message("user", { type: "text", text: "続けて" }),
  ];
  const sent = run(transcript);
  assert.ok(Buffer.byteLength(JSON.stringify(sent), "utf8") <= 4 * 1024 * 1024);
  assert.equal(ctx.signal.aborted, false);
  assert.ok(images(sent).length < 2);
  assert.match(notices[0][0], /省略/);
});

test("長いテキスト履歴が 4 MiB 超で画像 0 枚のときは画像ガードで止めない", () => {
  const { ctx, notices, run } = hooks();
  const hugeText = { type: "text", text: "a".repeat(4_500_000) };
  const transcript = [
    message("user", hugeText, image(1, 100_000)),
    message("assistant", { type: "text", text: "ok" }),
    message("user", { type: "text", text: "続けて" }),
  ];
  const sent = run(transcript);
  assert.deepEqual(images(sent), []);
  assert.equal(ctx.signal.aborted, false);
  assert.match(notices[0][0], /1 枚省略/);
});

test("テキストだけで 4 MiB 超かつ元々画像 0 枚のときも止めない", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [message("user", { type: "text", text: "a".repeat(4_500_000) })];
  run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(notices, []);
});

test("長いテキスト履歴 + 現在ターンの画像 1 枚で 4 MiB 超のときは詳細つきで中止する", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("user", { type: "text", text: "a".repeat(2_600_000) }, image(1, 500_000)),
    message("assistant", { type: "text", text: "ok" }),
    message("user", { type: "text", text: "見て" }, image(2, 1_500_000)),
  ];
  const sent = run(transcript);
  assert.deepEqual(images(sent), [url(transcript[2].content[1])]);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /画像 1 枚/);
  assert.match(notices[0][0], /全体 \d+\.\d{2} MiB/);
  assert.match(notices[0][0], /画像 \d+\.\d{2} MiB/);
});

test("非画像の長文送信の直後は余地を既定値に戻し、次の画像を不要に削らない", () => {
  const { ctx, notices, run } = hooks();
  // 1 回目: 大きなテキスト（3 MiB）、画像なし
  run([message("user", { type: "text", text: "x".repeat(3_000_000) })]);
  assert.equal(ctx.signal.aborted, false);
  // 2 回目: 小さな会話 + 過去画像 1 枚 + 現在画像 1 枚（合計 ~2 MiB << 4 MiB）
  const transcript = [
    message("user", image(1, 700_000)),
    message("assistant", { type: "text", text: "ok" }),
    message("user", image(2, 700_000)),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), [url(transcript[0].content[0]), url(transcript[2].content[0])]);
  assert.deepEqual(notices, []);
});

test("toolResult.details 等の送信されないメタデータで過去画像を過剰に削らない", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("user", image(1, 500_000)),
    { role: "toolResult", toolName: "read", toolCallId: "call_1", content: [{ type: "text", text: "ok" }], details: { raw: "z".repeat(3_000_000) } },
    message("user", image(2, 500_000)),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), [url(transcript[0].content[0]), url(transcript[2].content[0])]);
  assert.deepEqual(notices, []);
});

test("観測したツール定義等のオーバーヘッドが既定 512 KiB を超えるとき、次回見積もりに反映して過去画像を削る", () => {
  const bigTools = [{ type: "function", function: { name: "t", description: "x".repeat(700_000) } }];
  const transcript = [
    message("user", { type: "text", text: "a".repeat(2_000_000) }, image(1, 600_000)),
    message("assistant", { type: "text", text: "ok" }),
    message("user", { type: "text", text: "見て" }, image(2, 600_000)),
  ];
  // 対照群: 観測前（既定 512 KiB）では画像合計 ~1.6 MB <= 残予算 ~1.67 MB のため過去画像を削らず、
  // ツール 0.7 MB を足した実送信が ~4.3 MB > 4 MiB で中止になる。
  const cold = hooks();
  const coldPayload = { ...outbound(cold.ctx.model.id, cold.project(transcript)), tools: bigTools };
  assert.equal(cold.request(coldPayload), undefined);
  assert.equal(cold.ctx.signal.aborted, true);
  assert.equal(images(coldPayload).length, 2);

  // 観測後: 1 回目の送信でツール定義のオーバーヘッドを観測したインスタンスでは、
  // 同じ transcript でも過去画像を削って 4 MiB 以下で送信できる。
  const warm = hooks();
  const basePayload = (msgs) => ({ ...outbound(warm.ctx.model.id, msgs), tools: bigTools });
  assert.equal(warm.request(basePayload(warm.project([message("user", { type: "text", text: "hi" })]))), undefined);
  assert.equal(warm.ctx.signal.aborted, false);
  const warmPayload = basePayload(warm.project(transcript));
  assert.equal(warm.request(warmPayload), undefined);
  assert.equal(warm.ctx.signal.aborted, false);
  assert.deepEqual(images(warmPayload), [url(transcript[2].content[1])]);
  assert.ok(Buffer.byteLength(JSON.stringify(warmPayload), "utf8") <= 4 * 1024 * 1024);

  // session_start で観測済みのオーバーヘッドをリセットする
  warm.sessionStart();
  const afterReset = basePayload(warm.project(transcript));
  assert.equal(warm.request(afterReset), undefined);
  assert.equal(warm.ctx.signal.aborted, true);
});

for (const kind of ["追加", "欠落", "置換", "順序変更"]) {
  test(`予算内でも別処理による画像の${kind}を検出して中止`, () => {
    const { ctx, notices, project, request } = hooks();
    const text = { type: "text", text: "current" };
    const original = [image(1), image(2)];
    const changed = { 追加: [image(99), ...original], 欠落: [], 置換: [image(99), original[1]], 順序変更: [...original].reverse() }[kind];
    project([message("user", text, ...original)]);
    const payload = outbound(ctx.model.id, [message("user", text, ...changed)]);
    const before = structuredClone(payload);
    assert.equal(request(payload), undefined);
    assert.equal(ctx.signal.aborted, true);
    assert.deepEqual(payload, before);
    assert.match(notices[0][0], /照合できない/);
  });
}

test("送信側の偽の user 境界で、現在の画像を履歴と見なして削らない", () => {
  const { ctx, project, request } = hooks();
  const old = image(99);
  const current = { type: "text", text: "current" };
  project([message("user", old), message("user", current), message("toolResult", ...many(10))]);
  const payload = outbound(ctx.model.id, [message("user", current, old), message("user", current), message("user", ...many(10))]);
  assert.equal(request(payload), undefined);
  assert.equal(ctx.signal.aborted, true);
  assert.equal(images(payload).length, 11);
});

for (const [kind, messages] of [
  ["非配列", { data: "oversized" }],
  ["content が単一画像オブジェクト", [{ role: "user", content: wireImage(image(1)) }]],
  ["未知の画像形式", [{ role: "user", content: [{ type: "input_image", image_url: url(image(1)) }] }]],
  ["空のメッセージ", [null]],
]) {
  test(`対象モデルの想定外の形式は中止: ${kind}`, () => {
    const { ctx, notices, request } = hooks();
    assert.equal(request({ model: ctx.model.id, messages }), undefined);
    assert.equal(ctx.signal.aborted, true);
    assert.match(notices[0][0], /形式/);
  });
}

test("画像ゼロの計画は通すが、計画のない画像ゼロの要求は中止", () => {
  const { ctx, notices, project, request } = hooks();
  const textOnly = [message("user", { type: "text", text: "plain" })];
  project(textOnly);
  const payload = outbound(ctx.model.id, textOnly);
  assert.equal(request(payload), undefined);
  assert.equal(ctx.signal.aborted, false);
  assert.equal(request(payload), undefined);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /照合できない/);
});

for (const [mimeType, data] of [["image/png", "%%%%"], ["image/png", "AA=A"], ["text/plain", "AA=="], ["image/png", ""], ["image/png", "A=="]]) {
  test(`計画と一致しても不正な data URL なら停止: ${mimeType} ${JSON.stringify(data)}`, () => {
    const { ctx, notices, run } = hooks();
    run([message("user", { type: "image", mimeType, data })]);
    assert.equal(ctx.signal.aborted, true);
    assert.match(notices[0][0], /形式/);
  });
}

test("対象同士でコンテキストと送信のモデルが異なれば停止", () => {
  const { ctx, notices, project, request } = hooks();
  const transcript = [message("user", ...many(11))];
  project(transcript);
  assert.equal(request(outbound("gemini-4-carbon", transcript)), undefined);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /送信モデル/);
});

for (const invalidModelId of ["", " \t", " gemini-4-neon "]) {
  test(`不正な送信モデル ID は対象外扱いせず停止: ${JSON.stringify(invalidModelId)}`, () => {
    const { ctx, notices, project, request } = hooks();
    const transcript = [message("user", image(1))];
    project(transcript);
    assert.equal(request(outbound(invalidModelId, transcript)), undefined);
    assert.equal(ctx.signal.aborted, true);
    assert.match(notices[0][0], /送信モデル/);
  });
}

test("対象外モデルのサブリクエストには非干渉、スナップショットは使い回さない", () => {
  const { ctx, project, request } = hooks();
  const transcript = [message("user", ...many(10)), message("user", image(11))];
  const planned = project(transcript);
  assert.equal(request(outbound("gpt-6.2-sol", transcript)), undefined);
  assert.equal(ctx.signal.aborted, false);
  assert.equal(request(outbound(ctx.model.id, planned)), undefined);
  assert.equal(ctx.signal.aborted, false);
  assert.equal(request(outbound(ctx.model.id, planned)), undefined);
  assert.equal(ctx.signal.aborted, true);
});

test("非対象: 対象外モデルはカスタム再開ターンでも無干渉", () => {
  const candidate = model("gpt-6.2-sol");
  const { ctx, notices, project, request } = hooks(candidate);
  const transcript = [
    message("user", { type: "text", text: "old" }),
    message("toolResult", ...many(10)),
    message("assistant", { type: "text", text: "done" }),
    custom("subagent-notify", "child finished"),
    message("toolResult", image(11)),
  ];
  assert.equal(project(transcript), transcript);
  assert.equal(request(outbound(candidate.id, transcript)), undefined);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(notices, []);
});

test("前ターン完了後に subagent-notify 等の custom メッセージで自動再開したとき、前ターンの toolResult 画像を過去画像として省略する（ケース A: 10枚+1枚）", () => {
  const { ctx, notices, run } = hooks();
  const prevImages = many(10);
  const resumedImage = image(11);
  const transcript = [
    message("user", { type: "text", text: "read screenshots" }),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", ...prevImages),
    message("assistant", { type: "text", text: "spawned subagent" }),
    custom("subagent-notify", "Subagent finished."),
    message("assistant", { type: "toolCall", id: "call_2", name: "read", arguments: {} }),
    message("toolResult", resumedImage),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), [...prevImages.slice(1), resumedImage].map(url));
  assert.match(notices[0][0], /1 枚省略/);
});

test("前ターン完了後に長文履歴＋大画像ありで background-job の custom 通知再開しても、前ターン画像を省略して 4 MiB 超中止を回避する（ケース A: 予算超過回避）", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("user", { type: "text", text: "a".repeat(2_800_000) }),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", image(1, 900_000)),
    message("assistant", { type: "text", text: "waiting for background job" }),
    custom("background-job", "bg1 exited with code 0"),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), []);
  assert.match(notices[0][0], /1 枚省略/);
});

test("assistant 応答と再開 custom の間に mid-conversation system メッセージが挟まっても、新ターン境界を正しく認識する", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("system", { type: "text", text: "base prompt" }),
    message("user", { type: "text", text: "a".repeat(2_800_000) }),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", image(1, 900_000)),
    message("assistant", { type: "text", text: "done" }),
    { role: "system", content: "", toolsAdded: [{ name: "extra" }] },
    custom("subagent-notify", "finished"),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), []);
  assert.match(notices[0][0], /1 枚省略/);
});

test("再開ターン内で新しく read した toolResult 画像は現在ターン画像として保護され、11 枚なら中止する", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("user", { type: "text", text: "first turn" }),
    message("toolResult", image(1)),
    message("assistant", { type: "text", text: "done" }),
    custom("subagent-notify", "child finished"),
    message("assistant", { type: "toolCall", id: "call_2", name: "read", arguments: {} }),
    message("toolResult", ...many(11)),
  ];
  assert.equal(images(run(transcript)).length, 12);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /現在ターンだけで画像が 11 枚/);
});

test("toolResult 画像の直後に assistant 応答なしで custom が割り込んだ場合は未読画像を保護する（ケース B）", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("user", { type: "text", text: "a".repeat(2_600_000) }),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", image(1, 1_500_000)),
    custom("background-job", "bg1 exited while toolResult is still unread"),
  ];
  // モデルがまだ見ていない toolResult の画像は過去扱いにして削らず、4 MiB 超なら保護したまま中止する。
  const sent = run(transcript);
  assert.equal(images(sent).length, 1);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /上限を超えます/);
});

test("toolResult 画像 10 枚の直後に assistant 応答なしで custom が割り込み、直前に別ターンの画像がある場合は前ターンだけ削り未読 10 枚は守る（ケース B 複合）", () => {
  const { ctx, notices, run } = hooks();
  const oldImg = image(99);
  const unreadImages = many(10);
  const transcript = [
    message("user", oldImg),
    message("assistant", { type: "text", text: "seen" }),
    message("user", { type: "text", text: "read 10" }),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", ...unreadImages),
    custom("background-job", "steered notice before model saw toolResult"),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), unreadImages.map(url));
  assert.match(notices[0][0], /1 枚省略/);
});

test("連続した custom メッセージ（例: display:false 契約 + 画像付き custom）でも再開後の画像は現在ターンとして保護する（ケース C / E）", () => {
  const { ctx, notices, run } = hooks();
  const prevImages = many(10);
  const customImage = image(11);
  const transcript = [
    message("user", ...prevImages),
    message("assistant", { type: "text", text: "done" }),
    custom("plan-mode-contract", "contract text", { display: false }),
    custom("subagent-notify", [{ type: "text", text: "with image" }, customImage]),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), [...prevImages.slice(1), customImage].map(url));
  assert.match(notices[0][0], /1 枚省略/);
});

test("連続した custom メッセージ（1 件目に画像、2 件目にテキスト）でも 1 件目の未読画像を保護する（ケース C / E）", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("user", { type: "text", text: "old" }),
    message("assistant", { type: "text", text: "done" }),
    custom("first-wake", [{ type: "text", text: "img1" }, image(1, 2_000_000)]),
    custom("second-wake", "follow-up text notice"),
  ];
  // 2 件目の custom は直前が assistant ではない（1 件目の custom）ので境界を後ろへ進めず、1 件目の画像も未読として保護される。
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), [url(transcript[2].content[1])]);
  assert.deepEqual(notices, []);
});

test("stopReason が error / aborted の assistant の直後に custom が来ても、未読の toolResult 画像を過去扱いにしない", () => {
  for (const stopReason of ["error", "aborted"]) {
    const { ctx, notices, run } = hooks();
    const transcript = [
      message("user", { type: "text", text: "a".repeat(2_600_000) }),
      message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
      message("toolResult", image(1, 1_500_000)),
      { role: "assistant", content: [], stopReason },
      custom("subagent-notify", "resumed after aborted assistant"),
    ];
    const sent = run(transcript);
    assert.equal(images(sent).length, 1);
    assert.equal(ctx.signal.aborted, true);
    assert.match(notices[0][0], /上限を超えます/);
  }
});

test("user メッセージが 0 件で custom のみの履歴でも壊れず、前ターン完了後の custom だけ境界を進める（ケース C: lastUser === -1）", () => {
  const { ctx, notices, run } = hooks();
  const prevImages = many(10);
  const latestImage = image(11);
  const transcript = [
    custom("scheduled-wake", [{ type: "text", text: "turn1" }, ...prevImages]),
    message("assistant", { type: "text", text: "done" }),
    custom("subagent-notify", [{ type: "text", text: "turn2" }, latestImage]),
  ];
  const sent = run(transcript);
  assert.equal(ctx.signal.aborted, false);
  assert.deepEqual(images(sent), [...prevImages.slice(1), latestImage].map(url));
  assert.match(notices[0][0], /1 枚省略/);
});

test("user メッセージが 0 件かつ単一 custom に 11 枚ある場合は現在ターン超過として中止する（ケース C: lastUser === -1）", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    custom("scheduled-wake", many(11)),
  ];
  assert.equal(images(run(transcript)).length, 11);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /現在ターンだけで画像が 11 枚/);
});

test("同一ターン内の複数 tool_call ラウンドでは、現在ターン開始以降の全画像を保護する（ケース D）", () => {
  const { ctx, notices, run } = hooks();
  const transcript = [
    message("user", image(1)),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", ...many(5)),
    message("assistant", { type: "toolCall", id: "call_2", name: "read", arguments: {} }),
    message("toolResult", ...many(5).map((_, i) => image(20 + i))),
  ];
  assert.equal(images(run(transcript)).length, 11);
  assert.equal(ctx.signal.aborted, true);
  assert.match(notices[0][0], /現在ターンだけで画像が 11 枚/);
});

test("excludeFromContext:true の bashExecution は送信されないため境界を動かさず、後続 custom は透過して境界になり、excludeFromContext:false は完了後の新ターン境界になる（ケース E）", () => {
  const ignoredBash = {
    role: "bashExecution",
    command: "ls",
    output: "ok",
    exitCode: 0,
    cancelled: false,
    truncated: false,
    excludeFromContext: true,
  };
  // A: excludeFromContext:true の bashExecution 単体では境界が進まず、前ターンの大きな画像は保護されたまま中止される。
  const a = hooks();
  const transcriptA = [
    message("user", { type: "text", text: "a".repeat(2_600_000) }),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", image(1, 1_500_000)),
    message("assistant", { type: "text", text: "done" }),
    ignoredBash,
  ];
  const sentA = a.run(transcriptA);
  assert.equal(images(sentA).length, 1);
  assert.equal(a.ctx.signal.aborted, true);
  assert.match(a.notices[0][0], /上限を超えます/);

  // B: assistant と custom の間に excludeFromContext:true の bashExecution が挟まっても透過して境界が進む。
  const b = hooks();
  const transcriptB = [
    message("user", { type: "text", text: "a".repeat(2_800_000) }),
    message("assistant", { type: "toolCall", id: "call_1", name: "read", arguments: {} }),
    message("toolResult", image(1, 900_000)),
    message("assistant", { type: "text", text: "done" }),
    ignoredBash,
    custom("subagent-notify", "resumed after !! command"),
  ];
  const sentB = b.run(transcriptB);
  assert.equal(b.ctx.signal.aborted, false);
  assert.deepEqual(images(sentB), []);
  assert.match(b.notices[0][0], /1 枚省略/);

  // C: excludeFromContext:false の bashExecution は assistant 完了後の新ターン境界になる。
  const c = hooks();
  const includedBash = { ...ignoredBash, excludeFromContext: false };
  const transcriptC = [
    message("user", { type: "text", text: "a".repeat(2_800_000) }),
    message("toolResult", image(1, 900_000)),
    message("assistant", { type: "text", text: "done" }),
    includedBash,
  ];
  const sentC = c.run(transcriptC);
  assert.equal(c.ctx.signal.aborted, false);
  assert.deepEqual(images(sentC), []);
  assert.match(c.notices[0][0], /1 枚省略/);
});

for (const candidate of [model("gpt-6.2-sol"), model("claude-opus-5.5"), model("gemini-next"), model(ids.at(-1), "google"), model(ids.at(-1), "github-copilot", "openai-responses")]) {
  test(`非対象: ${candidate.provider}/${candidate.id} (${candidate.api})`, () => {
    const { ctx, notices, project, request, cacheWarming } = hooks(candidate);
    assert.equal(cacheWarming(), undefined);
    const transcript = [message("user", ...many(11))];
    assert.equal(project(transcript), transcript);
    assert.equal(request(outbound(candidate.id, transcript)), undefined);
    assert.equal(ctx.signal.aborted, false);
    assert.deepEqual(notices, []);
  });
}
