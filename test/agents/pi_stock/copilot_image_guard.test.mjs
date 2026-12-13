import assert from "node:assert/strict";
import test from "node:test";
import guard, {
  MAX_BYTES,
  MAX_IMAGES,
  OMITTED,
  OMITTED_UNSEEN,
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

test("11枚添付や巨大画像で aborted になった直後にやり直しても、失敗試行の画像を未到達扱いで畳んでセッション文鎮化を防ぐ", () => {
  // 1) 11枚で abort → 次ターンで 1枚に減らして再送 → 通る（旧11枚は OMITTED_UNSEEN であり「確認済み」にしない）
  const a = hooks();
  const afterTooMany = [
    message("user", ...many(11)),
    { role: "assistant", content: [], stopReason: "aborted" },
    message("user", { type: "text", text: "1枚に減らした" }, image(42)),
  ];
  const projectedA = a.project(afterTooMany);
  for (let i = 0; i < 11; i++) {
    assert.deepEqual(projectedA[0].content[i], { type: "text", text: OMITTED_UNSEEN });
  }
  const sentA = a.run(afterTooMany);
  assert.equal(a.ctx.signal.aborted, false);
  assert.deepEqual(images(sentA), [url(afterTooMany[2].content[1])]);
  assert.equal(a.notices.length, 1);
  assert.equal(a.notices[0][1], "warning");
  assert.match(a.notices[0][0], /未到達だった画像 11 枚/);

  // 2) 3.2MB 超過で abort → 次ターンで通常画像を送信 → 通る（旧巨大画像は OMITTED_UNSEEN）
  const b = hooks();
  const afterTooLarge = [
    message("user", image(90, 3_200_000)),
    { role: "assistant", content: [], stopReason: "aborted" },
    message("user", { type: "text", text: "縮小版" }, image(91, 100_000)),
  ];
  const projectedB = b.project(afterTooLarge);
  assert.deepEqual(projectedB[0].content[0], { type: "text", text: OMITTED_UNSEEN });
  const sentB = b.run(afterTooLarge);
  assert.equal(b.ctx.signal.aborted, false);
  assert.deepEqual(images(sentB), [url(afterTooLarge[2].content[1])]);
});

test("観測事象の回帰: 6枚並列 read で 4 MiB 超過 I4 拒否→次ターン『続けて』でも『確認済み』にせず未到達省略し、後続の正常応答後も未到達扱いを維持する", () => {
  const rawPngs = Array.from({ length: 6 }, (_, i) => image(100 + i, 650_000));
  const readCalls = rawPngs.map((_, i) => ({ type: "toolCall", id: `call_${i}`, name: "read", arguments: { path: `shot_${i}.png` } }));
  const readResults = rawPngs.map((img, i) => ({
    role: "toolResult",
    toolName: "read",
    toolCallId: `call_${i}`,
    content: [{ type: "text", text: `Read image file shot_${i}.png` }, img],
  }));

  // Turn 1: 6枚並列 read（base64 合計 ~5.2 MiB > 4 MiB）→ I4 で送信前拒否
  const t1 = hooks();
  const turn1 = [
    message("user", { type: "text", text: "6枚のスクリーンショットを検品して" }),
    { role: "assistant", stopReason: "toolUse", content: readCalls },
    ...readResults,
  ];
  const sent1 = t1.run(turn1);
  assert.equal(t1.ctx.signal.aborted, true);
  assert.equal(images(sent1).length, 6);
  assert.match(t1.notices[0][0], /画像 6 枚/);
  assert.match(t1.notices[0][0], /上限 10 枚・4 MiB/);

  // Turn 2: 利用者が「続けて」→ 文鎮化せず通過し、6枚は OMITTED ではなく OMITTED_UNSEEN になる
  const t2 = hooks();
  const turn2 = [
    ...turn1,
    { role: "assistant", stopReason: "aborted", content: [] },
    message("user", { type: "text", text: "続けて" }),
  ];
  const proj2 = t2.project(turn2);
  for (let i = 2; i < 8; i++) {
    assert.deepEqual(proj2[i].content[1], { type: "text", text: OMITTED_UNSEEN });
    assert.notEqual(proj2[i].content[1].text, OMITTED);
    assert.doesNotMatch(proj2[i].content[1].text, /確認済み/);
  }
  const sent2 = t2.run(turn2);
  assert.equal(t2.ctx.signal.aborted, false);
  assert.deepEqual(images(sent2), []);
  assert.equal(t2.notices.length, 1);
  assert.equal(t2.notices[0][1], "warning");
  assert.match(t2.notices[0][0], /未到達だった画像 6 枚/);

  // Turn 3: モデルが 2 枚ずつ再 read して正常応答完了 → 旧 6 枚は OMITTED_UNSEEN のまま不変（I3 維持）、新 2 枚のみ送信
  const t3 = hooks();
  const retryRead = [
    { role: "toolResult", toolName: "read", toolCallId: "retry_0", content: [{ type: "text", text: "shot_0.png" }, rawPngs[0]] },
    { role: "toolResult", toolName: "read", toolCallId: "retry_1", content: [{ type: "text", text: "shot_1.png" }, rawPngs[1]] },
  ];
  const turn3 = [
    ...turn2,
    {
      role: "assistant",
      stopReason: "toolUse",
      content: [
        { type: "text", text: "未到達だったため2枚ずつ読み直します" },
        { type: "toolCall", id: "retry_0", name: "read", arguments: { path: "shot_0.png" } },
        { type: "toolCall", id: "retry_1", name: "read", arguments: { path: "shot_1.png" } },
      ],
    },
    ...retryRead,
  ];
  const proj3 = t3.project(turn3);
  assert.deepEqual(proj3.slice(0, turn2.length), proj2, "Turn 2 のプレフィックス（OMITTED_UNSEEN を含む）が 1 バイトも変わらない");
  const sent3 = t3.run(turn3);
  assert.equal(t3.ctx.signal.aborted, false);
  assert.deepEqual(images(sent3), [url(rawPngs[0]), url(rawPngs[1])]);
  assert.deepEqual(t3.notices, [], "回復済みの後続ターンでは warning を再送しない");

  // Turn 4: 再 read した 2 枚に正常応答完了 → 旧 6 枚はなお OMITTED_UNSEEN、閲覧できた 2 枚だけが OMITTED（確認済み）になる
  const t4 = hooks();
  const turn4 = [
    ...turn3,
    { role: "assistant", stopReason: "stop", content: [{ type: "text", text: "shot_0/1 所見: 正常" }] },
    message("user", { type: "text", text: "残りも見て" }),
  ];
  const proj4 = t4.project(turn4);
  for (let i = 2; i < 8; i++) {
    assert.deepEqual(proj4[i].content[1], { type: "text", text: OMITTED_UNSEEN });
  }
  assert.deepEqual(proj4[11].content[1], { type: "text", text: OMITTED });
  assert.deepEqual(proj4[12].content[1], { type: "text", text: OMITTED });
  const sent4 = t4.run(turn4);
  assert.equal(t4.ctx.signal.aborted, false);
  assert.deepEqual(images(sent4), []);
  assert.deepEqual(t4.notices, []);
});

test("複数失敗試行の境界: I4 超過試行→1枚通常画像が一時エラー→『続けて』では、I4 超過分だけ未到達省略し通常画像は救済する", () => {
  const bigSix = Array.from({ length: 6 }, (_, i) => image(120 + i, 650_000));
  const smallOne = image(130, 300_000);
  const transcript = [
    message("user", { type: "text", text: "検品して" }),
    { role: "assistant", stopReason: "toolUse", content: [{ type: "toolCall", id: "c0", name: "read", arguments: {} }] },
    ...bigSix.map((img, i) => ({ role: "toolResult", toolName: "read", toolCallId: `c${i}`, content: [img] })),
    { role: "assistant", stopReason: "aborted", content: [] },
    message("user", { type: "text", text: "まず1枚だけ" }, smallOne),
    { role: "assistant", stopReason: "error", content: [] },
    message("user", { type: "text", text: "続けて" }),
  ];
  const h = hooks();
  const projected = h.project(transcript);
  for (let i = 2; i < 8; i++) {
    assert.deepEqual(projected[i].content[0], { type: "text", text: OMITTED_UNSEEN });
  }
  assert.deepEqual(projected[9].content[1], smallOne);
  const sent = h.run(transcript);
  assert.equal(h.ctx.signal.aborted, false);
  assert.deepEqual(images(sent), [url(smallOne)]);

  // 後続で正常応答完了したら、bigSix は OMITTED_UNSEEN のまま、smallOne は OMITTED に畳まれる
  const h2 = hooks();
  const afterDone = [
    ...transcript,
    { role: "assistant", stopReason: "stop", content: [{ type: "text", text: "1枚目所見" }] },
    message("user", { type: "text", text: "次" }),
  ];
  const proj2 = h2.project(afterDone);
  for (let i = 2; i < 8; i++) {
    assert.deepEqual(proj2[i].content[0], { type: "text", text: OMITTED_UNSEEN });
  }
  assert.deepEqual(proj2[9].content[1], { type: "text", text: OMITTED });
});

// --- Spec-Lock (formal-verify): 有界全探索 + Stateful PBT による不変条件 I1〜I6 検査 ---

test("Spec-Lock: 8種イベント深さ4全探索 (4,680列) + 巨大画像4種深さ3全探索 (84列) + 250本ランダム長時間トレースで不変条件 I1〜I6 をすべて満たす", () => {
  const bigUserImg = image(240, 3_000_000);
  const mediumPng = image(241, 650_000);
  const largeUserImg = image(242, 1_600_000);
  const hugeText = "x".repeat(2_600_000);
  const alphabet = [
    (id) => message("user", { type: "text", text: "u" }, image(id)),
    (_id) => message("user", { type: "text", text: "続けて" }),
    (id) => ({ role: "toolResult", toolName: "read", content: [image(id)] }),
    (id) => ({ role: "toolResult", toolName: "read", content: Array.from({ length: 11 }, (_, j) => image(id + j, 16)) }),
    (_id) => ({ role: "assistant", stopReason: "stop", content: [{ type: "text", text: "seen" }] }),
    (_id) => ({ role: "assistant", stopReason: "aborted", content: [] }),
    (_id) => custom("subagent-notify", "wake"),
    (id) => ({ role: "bashExecution", command: "ls", output: "ok", excludeFromContext: id % 2 === 0 }),
  ];

  const snapMessages = (arr) => arr.map((m) => (
    m && typeof m === "object"
      ? { ...m, ...(Array.isArray(m.content) ? { content: m.content.map((p) => (p && typeof p === "object" ? { ...p } : p)) } : {}) }
      : m
  ));

  function checkInvariants(seq, prevCompletedProj, prevStepProj) {
    const h = hooks();
    const snapshot = snapMessages(seq);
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
        const projPart = projected[i].content[p];
        if (seenLater) {
          assert.ok(
            projPart?.type === "text" && (projPart.text === OMITTED || projPart.text === OMITTED_UNSEEN),
            "I2: 完了済みセグメント内の画像は必ず OMITTED または OMITTED_UNSEEN に畳まれる",
          );
          // I6: 直前ステップ（この assistant を生成した入力）で未到達省略だった画像は、完了後も決して OMITTED に化けない
          if (isCompletedAssistant(seq.at(-1)) && prevStepProj && i < prevStepProj.length) {
            const beforePart = prevStepProj[i]?.content?.[p];
            if (beforePart?.type === "text" && beforePart.text === OMITTED_UNSEEN) {
              assert.deepEqual(projPart, { type: "text", text: OMITTED_UNSEEN }, "I6/I3: 未到達省略画像は正常応答完了後も OMITTED へ書き換わらない");
            } else if (beforePart?.type === "image") {
              assert.deepEqual(projPart, { type: "text", text: OMITTED }, "I6/I2: 実際に到達した画像だけが正常応答完了後に OMITTED になる");
            }
          }
        } else {
          allUnreadUrls.push(url(part));
          if (projPart?.type === "text") {
            assert.equal(projPart.text, OMITTED_UNSEEN, "I6: アクティブ末尾の未到達画像は決して『確認済み(OMITTED)』にならない");
          }
          if (i >= lastUserAfterSeen) {
            currentTurnUrls.push(url(part));
            assert.deepEqual(projPart, part, "I1: 最新試行の未読画像は絶対に失われない");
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

  function runDfs(ops, maxDepth) {
    function dfs(seq, prevCompletedProj, prevStepProj) {
      let currentProj = prevCompletedProj;
      let stepProj = prevStepProj;
      if (seq.length > 0) {
        const projected = checkInvariants(seq, prevCompletedProj, prevStepProj);
        stepProj = projected;
        if (isCompletedAssistant(seq.at(-1))) currentProj = snapMessages(projected);
      }
      if (seq.length === maxDepth) return;
      for (let a = 0; a < ops.length; a++) {
        seq.push(ops[a](seq.length * 20 + a + 1));
        dfs(seq, currentProj, stepProj);
        seq.pop();
      }
    }
    dfs([], null, null);
  }

  runDfs(alphabet, 4);
  // バイト上限超過（4 MiB）に特化した有界全探索（巨大画像・通常画像・「続けて」・正常応答）
  runDfs([
    (_id) => message("user", { type: "text", text: "big" }, bigUserImg),
    (id) => message("user", { type: "text", text: "small" }, image(id, 32)),
    (_id) => message("user", { type: "text", text: "続けて" }),
    (_id) => ({ role: "assistant", stopReason: "stop", content: [{ type: "text", text: "seen" }] }),
  ], 3);

  let seed = 0x9e3779b9;
  const rand = (n) => {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed % n;
  };
  for (let t = 0; t < 250; t++) {
    const seq = [];
    let completedProj = null;
    let stepProj = null;
    const steps = 1 + rand(20);
    for (let s = 0; s < steps; s++) {
      const k = rand(9);
      if (k === 0) seq.push(message("user", { type: "text", text: "u" }, rand(4) === 0 ? largeUserImg : image(s + 1, 32)));
      else if (k === 1) seq.push(message("user", { type: "text", text: rand(6) === 0 ? hugeText : "続けて" }));
      else if (k === 2) seq.push({ role: "toolResult", toolName: "read", content: Array.from({ length: 1 + rand(12) }, (_, j) => image(s * 20 + j + 1, 24)) });
      else if (k === 3) seq.push({ role: "toolResult", toolName: "read", content: [rand(4) === 0 ? mediumPng : image(s + 50, 24)] });
      else if (k === 4) seq.push({ role: "assistant", stopReason: "toolUse", content: [{ type: "toolCall", id: "c", name: "read", arguments: {} }] });
      else if (k === 5) seq.push({ role: "assistant", stopReason: "stop", content: [{ type: "text", text: "ok" }] });
      else if (k === 6) seq.push({ role: "assistant", stopReason: "error", content: [] });
      else if (k === 7) seq.push({ role: "assistant", stopReason: "aborted", content: [] });
      else seq.push(custom("wake", "resumed"));
      const projected = checkInvariants(seq, completedProj, stepProj);
      stepProj = projected;
      if (isCompletedAssistant(seq.at(-1))) completedProj = snapMessages(projected);
    }
  }
});
