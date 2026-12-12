import assert from "node:assert/strict";
import test from "node:test";
import guard, {
  MAX_BYTES,
  MAX_IMAGES,
  OMITTED,
  isCompletedAssistant,
} from "../../../home/dot_pi/agent/local-packages/pi-copilot-image-guard/src/index.js";

const ids = ["gemini-3.8-flash", "gemini-4-argon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon"];
const model = (id = ids.at(-1), provider = "github-copilot", api = "openai-completions") => ({ id, provider, api });
const image = (n, size = 12) => ({ type: "image", mimeType: "image/png", data: Buffer.alloc(size, (n % 250) + 1).toString("base64") });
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
  test(`${id}: Ephemeral Tail — 正常 assistant 応答済みの画像は即座に畳み、未読画像のみを送る（省略通知スパムなし）`, () => {
    const { ctx, notices, run, cacheWarming } = hooks(model(id));
    assert.deepEqual(cacheWarming(), { action: "stop" });
    const seen = many(9);
    const unread = [image(10), image(11)];
    const transcript = [
      message("user", ...seen),
      message("assistant", { type: "text", text: "所見: レイアウト正常" }),
      message("user", unread[0]),
      message("toolResult", unread[1]),
    ];
    const before = structuredClone(transcript);
    const sent = run(transcript);
    assert.deepEqual(images(sent), unread.map(url));
    assert.deepEqual(transcript, before);
    assert.equal(ctx.signal.aborted, false);
    assert.deepEqual(notices, []);
  });
}

test("同一ターン内の連続 toolCall ループで合計 30 枚 read しても、確認済み画像は毎ステップ畳まれ直近未読画像のみ送信される", () => {
  const transcript = [message("user", { type: "text", text: "30枚のスライドを順番に検品して" })];
  for (let step = 1; step <= 30; step++) {
    transcript.push(message("assistant", { type: "text", text: `step ${step}` }, { type: "toolCall", id: `c_${step}`, name: "read", arguments: {} }));
    const currentImg = image(step, 400_000);
    transcript.push(message("toolResult", currentImg));

    const { ctx, notices, run } = hooks();
    const sent = run(transcript);
    assert.equal(ctx.signal.aborted, false);
    assert.deepEqual(images(sent), [url(currentImg)]);
    assert.deepEqual(notices, []);
  }
});

test("error / aborted 応答の直後に『続けて』や custom 通知が何件挟まっても、未読画像は消えずに保護される", () => {
  for (const stopReason of ["error", "aborted"]) {
    const { ctx, notices, run } = hooks();
    const seenImg = image(1, 500_000);
    const unreadImg = image(2, 500_000);
    const transcript = [
      message("user", seenImg),
      message("assistant", { type: "text", text: "1枚目確認済み" }),
      message("user", { type: "text", text: "これ対策できる？" }, unreadImg),
      { role: "assistant", content: [], stopReason },
      message("user", { type: "text", text: "続けて" }),
      custom("subagent-notify", "child finished"),
      message("user", { type: "text", text: "続けて" }),
    ];
    const sent = run(transcript);
    assert.equal(ctx.signal.aborted, false);
    assert.deepEqual(images(sent), [url(unreadImg)]);
    assert.deepEqual(notices, []);
  }
});

test("Prompt Cache プレフィックス不変性: 正常応答完了後のプレフィックスは、後続でテキストが何 MB 増えても 1 バイトも変化しない", () => {
  const { project } = hooks();
  const base = [
    message("user", image(1, 300_000)),
    message("assistant", { type: "text", text: "seen 1" }),
    message("toolResult", image(2, 300_000)),
    message("assistant", { type: "text", text: "seen 2" }),
  ];
  const baseProjected = structuredClone(project(base));
  const extended = [
    ...base,
    message("user", { type: "text", text: "x".repeat(3_500_000) }),
    message("toolResult", image(3, 100_000)),
  ];
  const extProjected = project(extended);
  assert.deepEqual(extProjected.slice(0, base.length), baseProjected);
});

test("未読画像がちょうど 10 枚なら変更せず通過し、11 枚なら過去画像を畳んだうえで中止する", () => {
  const ok = hooks();
  const ten = [message("user", ...many(10))];
  assert.equal(ok.project(ten), ten);
  assert.equal(ok.request(outbound(ok.ctx.model.id, ten)), undefined);
  assert.equal(ok.ctx.signal.aborted, false);

  const ng = hooks();
  const transcript = [
    message("user", image(99, 500_000)),
    message("assistant", { type: "text", text: "seen" }),
    message("user", ...many(10)),
    message("toolResult", image(11)),
  ];
  const projected = ng.project(transcript);
  assert.deepEqual(projected[0].content[0], { type: "text", text: OMITTED });
  const payload = outbound(ng.ctx.model.id, projected);
  assert.equal(images(payload).length, 11);
  ng.request(payload);
  assert.equal(ng.ctx.signal.aborted, true);
  assert.match(ng.notices[0][0], /未読の画像が 11 枚/);
});

test("長いテキスト履歴 + 未読画像 1 枚で全体 4 MiB 超のときは詳細つきで中止し、画像 0 枚なら 4 MiB 超でも止めない", () => {
  const a = hooks();
  const overWithUnread = [
    message("user", { type: "text", text: "a".repeat(2_800_000) }, image(1, 900_000)),
    message("assistant", { type: "text", text: "ok" }),
    message("user", { type: "text", text: "見て" }, image(2, 1_500_000)),
  ];
  const sentA = a.run(overWithUnread);
  assert.deepEqual(images(sentA), [url(overWithUnread[2].content[1])]);
  assert.equal(a.ctx.signal.aborted, true);
  assert.match(a.notices[0][0], /画像 1 枚/);
  assert.match(a.notices[0][0], /全体 \d+\.\d{2} MiB/);

  const b = hooks();
  const hugeTextNoUnread = [
    message("user", { type: "text", text: "a".repeat(4_500_000) }, image(1, 500_000)),
    message("assistant", { type: "text", text: "ok" }),
    message("user", { type: "text", text: "続けて" }),
  ];
  const sentB = b.run(hugeTextNoUnread);
  assert.deepEqual(images(sentB), []);
  assert.equal(b.ctx.signal.aborted, false);
});

for (const kind of ["追加", "欠落", "置換", "順序変更"]) {
  test(`予算内でも別処理による画像の${kind}を検出して中止`, () => {
    const { ctx, notices, project, request } = hooks();
    const text = { type: "text", text: "current" };
    const original = [image(1), image(2)];
    const changed = { 追加: [image(99), ...original], 欠落: [], 置換: [image(99), original[1]], 順序変更: [...original].reverse() }[kind];
    project([message("user", text, ...original)]);
    const payload = outbound(ctx.model.id, [message("user", text, ...changed)]);
    assert.equal(request(payload), undefined);
    assert.equal(ctx.signal.aborted, true);
    assert.match(notices[0][0], /照合できない/);
  });
}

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

for (const [mimeType, data] of [["image/png", "%%%%"], ["image/png", "AA=A"], ["text/plain", "AA=="], ["image/png", ""], ["image/png", "A=="]]) {
  test(`計画と一致しても不正な data URL なら停止: ${mimeType} ${JSON.stringify(data)}`, () => {
    const { ctx, notices, run } = hooks();
    run([message("user", { type: "image", mimeType, data })]);
    assert.equal(ctx.signal.aborted, true);
    assert.match(notices[0][0], /形式/);
  });
}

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
  const transcript = [message("user", ...many(10)), message("assistant", { type: "text", text: "ok" }), message("user", image(11))];
  const planned = project(transcript);
  assert.equal(request(outbound("gpt-6.2-sol", transcript)), undefined);
  assert.equal(ctx.signal.aborted, false);
  assert.equal(request(outbound(ctx.model.id, planned)), undefined);
  assert.equal(ctx.signal.aborted, false);
  assert.equal(request(outbound(ctx.model.id, planned)), undefined);
  assert.equal(ctx.signal.aborted, true);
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

test("11枚添付や巨大画像で aborted になった直後にやり直しても、失敗試行の画像を畳んでセッション文鎮化を防ぐ", () => {
  // 1) 11枚で abort → 次ターンで 1枚に減らして再送 → 通る
  const a = hooks();
  const afterTooMany = [
    message("user", ...many(11)),
    { role: "assistant", content: [], stopReason: "aborted" },
    message("user", { type: "text", text: "1枚に減らした" }, image(42)),
  ];
  const sentA = a.run(afterTooMany);
  assert.equal(a.ctx.signal.aborted, false);
  assert.deepEqual(images(sentA), [url(afterTooMany[2].content[1])]);

  // 2) 3.2MB 超過で abort → 次ターンで通常画像を送信 → 通る
  const b = hooks();
  const afterTooLarge = [
    message("user", image(90, 3_200_000)),
    { role: "assistant", content: [], stopReason: "aborted" },
    message("user", { type: "text", text: "縮小版" }, image(91, 100_000)),
  ];
  const sentB = b.run(afterTooLarge);
  assert.equal(b.ctx.signal.aborted, false);
  assert.deepEqual(images(sentB), [url(afterTooLarge[2].content[1])]);
});

// --- Spec-Lock (formal-verify): 有界全探索 + Stateful PBT による不変条件 I1〜I5 検査 ---

test("Spec-Lock: 7種イベント深さ4全探索 (2,800列) + 250本ランダム長時間トレースで不変条件 I1〜I5 をすべて満たす", () => {
  const alphabet = [
    (id) => message("user", { type: "text", text: "u" }, image(id)),
    (_id) => message("user", { type: "text", text: "続けて" }),
    (id) => ({ role: "toolResult", toolName: "read", content: [image(id)] }),
    (_id) => ({ role: "assistant", stopReason: "stop", content: [{ type: "text", text: "seen" }] }),
    (_id) => ({ role: "assistant", stopReason: "error", content: [] }),
    (_id) => custom("subagent-notify", "wake"),
    (id) => ({ role: "bashExecution", command: "ls", output: "ok", excludeFromContext: id % 2 === 0 }),
  ];

  function checkInvariants(seq, prevCompletedProj) {
    const h = hooks();
    const snapshot = structuredClone(seq);
    const projected = h.project(seq);
    assert.deepEqual(seq, snapshot, "I5: 入力配列を破壊しない");
    const payload = outbound(h.ctx.model.id, projected);
    h.request(payload);
    const sentUrls = images(payload);
    const wireBytes = Buffer.byteLength(JSON.stringify(payload), "utf8");

    let lastSeen = -1;
    seq.forEach((m, idx) => { if (isCompletedAssistant(m)) lastSeen = idx; });
    let lastUserAfterSeen = -1;
    for (let idx = seq.length - 1; idx > lastSeen; idx--) {
      if (seq[idx]?.role === "user") { lastUserAfterSeen = idx; break; }
    }

    const currentTurnUrls = [];
    const allUnreadUrls = [];
    for (let i = 0; i < seq.length; i++) {
      const m = seq[i];
      if (!m || (m.role === "bashExecution" && m.excludeFromContext) || !Array.isArray(m.content)) continue;
      const seenLater = i <= lastSeen;
      m.content.forEach((part, p) => {
        if (part?.type !== "image") return;
        if (seenLater) {
          assert.deepEqual(projected[i].content[p], { type: "text", text: OMITTED }, "I2: 既読画像は必ず畳まれる");
        } else {
          allUnreadUrls.push(url(part));
          if (i >= lastUserAfterSeen) {
            currentTurnUrls.push(url(part));
            assert.deepEqual(projected[i].content[p], part, "I1: 最新試行の未読画像は絶対に失われない");
          }
        }
      });
    }

    if (!h.ctx.signal.aborted) {
      assert.ok(sentUrls.length <= MAX_IMAGES, "I4: 送信画像枚数 <= 10");
      assert.deepEqual(sentUrls.slice(sentUrls.length - currentTurnUrls.length), currentTurnUrls, "I1: 最新試行の未読画像はすべて送信される");
      if (allUnreadUrls.length <= MAX_IMAGES && wireBytes < 3 * 1024 * 1024 && allUnreadUrls.every((u) => u.length < 500_000)) {
        assert.deepEqual(sentUrls, allUnreadUrls, "I1: 予算内のエラー後『続けて』では直前の未読画像もすべて救済される");
      }
      if (sentUrls.length > 0) assert.ok(wireBytes <= MAX_BYTES, "I4: 画像あり送信サイズ <= 4 MiB");
      if (prevCompletedProj) {
        assert.deepEqual(projected.slice(0, prevCompletedProj.length), prevCompletedProj, "I3: 正常完了済みプレフィックスは永久不変");
      }
      const h2 = hooks();
      assert.deepEqual(h2.project(projected), projected, "I5: 冪等性");
    } else {
      assert.ok(allUnreadUrls.length > MAX_IMAGES || (sentUrls.length > 0 && wireBytes > MAX_BYTES), "I4: 正当な超過時のみ中止");
    }
    return projected;
  }

  function dfs(seq, prevCompletedProj) {
    let currentProj = prevCompletedProj;
    if (seq.length > 0) {
      const projected = checkInvariants(seq, prevCompletedProj);
      if (isCompletedAssistant(seq.at(-1))) currentProj = structuredClone(projected);
    }
    if (seq.length === 4) return;
    for (let a = 0; a < alphabet.length; a++) {
      seq.push(alphabet[a](seq.length * 10 + a + 1));
      dfs(seq, currentProj);
      seq.pop();
    }
  }
  dfs([], null);

  let seed = 0x9e3779b9;
  const rand = (n) => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed % n;
  };
  for (let t = 0; t < 250; t++) {
    const seq = [];
    let completedProj = null;
    const steps = 1 + rand(20);
    for (let s = 0; s < steps; s++) {
      const k = rand(8);
      if (k === 0) seq.push(message("user", { type: "text", text: "u" }, image(s + 1, rand(4) === 0 ? 1_600_000 : 32)));
      else if (k === 1) seq.push(message("user", { type: "text", text: "x".repeat(rand(4) === 0 ? 2_600_000 : 8) }));
      else if (k === 2) seq.push({ role: "toolResult", toolName: "read", content: Array.from({ length: 1 + rand(12) }, (_, j) => image(s * 20 + j + 1, 24)) });
      else if (k === 3) seq.push({ role: "assistant", stopReason: "toolUse", content: [{ type: "toolCall", id: "c", name: "read", arguments: {} }] });
      else if (k === 4) seq.push({ role: "assistant", stopReason: "stop", content: [{ type: "text", text: "ok" }] });
      else if (k === 5) seq.push({ role: "assistant", stopReason: "error", content: [] });
      else if (k === 6) seq.push({ role: "assistant", stopReason: "aborted", content: [] });
      else seq.push(custom("wake", "resumed"));
      const projected = checkInvariants(seq, completedProj);
      if (isCompletedAssistant(seq.at(-1))) completedProj = structuredClone(projected);
    }
  }
});
