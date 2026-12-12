const MODELS = new Set([
  "gemini-3.8-flash", "gemini-4-argon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon",
]);
export const MAX_IMAGES = 10;
export const MAX_BYTES = 4 * 1024 * 1024;
const DEFAULT_OVERHEAD_BYTES = 512 * 1024;
export const OMITTED = "[確認済みの画像を省略。再確認は元パスを read してください。]";
const OMITTED_BYTES = Buffer.byteLength(OMITTED, "utf8");
const KNOWN_ROLES = new Set(["system", "developer", "assistant", "tool", "user"]);
const isTarget = (model) => model?.provider === "github-copilot" && model.api === "openai-completions" && MODELS.has(model.id);
const size = (value) => Buffer.byteLength(JSON.stringify(value), "utf8");
const mib = (bytes) => `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;

// 生画像の寿命は「モデルが正常応答（stop / toolUse / length 等）を 1 回返すまで」の 1 ステップとする。
// stopReason が "error" / "aborted" の応答は未完了のため既読境界を進めず、後続の「続けて」でも上限内なら未読画像を救済する。
export function isCompletedAssistant(message) {
  return message?.role === "assistant" && message.stopReason !== "error" && message.stopReason !== "aborted";
}

export function findLastCompletedAssistant(messages) {
  for (let i = messages.length - 1; i >= 0; i--) {
    if (isCompletedAssistant(messages[i])) return i;
  }
  return -1;
}

function measureNonImageBytes(messages) {
  let bytes = 0;
  for (const message of messages) {
    if (!message || typeof message !== "object") {
      bytes += size(message);
      continue;
    }
    if (message.role === "bashExecution" && message.excludeFromContext) continue;
    if (!Array.isArray(message.content)) {
      bytes += size({ role: message.role, content: message.content, summary: message.summary, output: message.output, command: message.command });
      continue;
    }
    const content = message.content.map((part) => (part?.type === "image" ? null : part));
    bytes += size({ role: message.role, content, toolName: message.toolName, toolCallId: message.toolCallId });
  }
  return bytes;
}

export function planHistory(messages, overheadBytes = DEFAULT_OVERHEAD_BYTES) {
  const seenBoundary = findLastCompletedAssistant(messages);
  let lastUserAfterSeen = -1;
  for (let i = messages.length - 1; i > seenBoundary; i--) {
    if (messages[i]?.role === "user") {
      lastUserAfterSeen = i;
      break;
    }
  }

  const unread = [];
  const edited = new Map();
  let omitted = 0;

  const foldAt = (messageIndex, partIndex) => {
    const message = messages[messageIndex];
    const copy = edited.get(messageIndex) ?? { ...message, content: [...message.content] };
    copy.content[partIndex] = { type: "text", text: OMITTED };
    edited.set(messageIndex, copy);
    omitted++;
  };

  messages.forEach((message, messageIndex) => {
    if (!message || typeof message !== "object") return;
    if (message.role === "bashExecution" && message.excludeFromContext) return;
    if (!Array.isArray(message.content)) return;
    message.content.forEach((part, partIndex) => {
      if (part?.type !== "image") return;
      if (messageIndex <= seenBoundary) {
        foldAt(messageIndex, partIndex);
      } else {
        const url = `data:${part.mimeType};base64,${part.data}`;
        unread.push({ messageIndex, partIndex, url, bytes: Buffer.byteLength(url, "utf8") });
      }
    });
  });

  // 直前の試行が 11 枚添付や巨大画像で error/aborted になった後、利用者が新しい user メッセージでやり直したときに
  // 失敗試行の画像を引きずってセッションが永久停止（文鎮化）しないよう、上限超過時のみ lastUserAfterSeen より前の失敗試行画像を畳む。
  // 一方、上限内に収まる通常画像がタイムアウトした後の「続けて」では畳まず未読のまま救済する。
  if (unread.length > 0 && lastUserAfterSeen > seenBoundary) {
    let nonImage = 0;
    try {
      nonImage = measureNonImageBytes(messages) + omitted * OMITTED_BYTES;
    } catch {
      nonImage = 0;
    }
    const imageBudget = Math.max(0, MAX_BYTES - nonImage - overheadBytes);
    const unreadBytes = unread.reduce((sum, item) => sum + item.bytes, 0);
    if (unread.length > MAX_IMAGES || unreadBytes > imageBudget) {
      const kept = [];
      for (const item of unread) {
        if (item.messageIndex < lastUserAfterSeen) foldAt(item.messageIndex, item.partIndex);
        else kept.push(item);
      }
      unread.length = 0;
      unread.push(...kept);
    }
  }

  const urls = unread.map((item) => item.url);
  const projected = omitted ? messages.map((message, i) => edited.get(i) ?? message) : undefined;
  if (urls.length > MAX_IMAGES) {
    return {
      messages: projected,
      urls,
      omitted,
      reason: `未読の画像が ${urls.length} 枚あります（上限 ${MAX_IMAGES} 枚）。分割するか、Sol の新規セッションへ切り出してください。`,
    };
  }
  return {
    messages: projected,
    urls,
    omitted,
  };
}

export function isImageDataUrl(url) {
  if (typeof url !== "string") return false;
  const comma = url.indexOf(",");
  if (comma < 0 || !/^data:image\/[a-z0-9][a-z0-9.+-]*;base64$/i.test(url.slice(0, comma))) return false;
  const data = url.slice(comma + 1);
  if (!data.length || data.length % 4) return false;
  const padding = data.endsWith("==") ? 2 : data.endsWith("=") ? 1 : 0;
  return !/[^A-Za-z0-9+/]/.test(data.slice(0, data.length - padding));
}

export function outboundImages(messages) {
  const urls = [];
  for (const message of messages) {
    if (!KNOWN_ROLES.has(message?.role)) return;
    const content = message.content;
    if (typeof content === "string" || (content == null && message.role === "assistant")) continue;
    if (!Array.isArray(content)) return;
    for (const part of content) {
      if (part?.type === "text" && typeof part.text === "string") continue;
      if (message.role !== "user" || part?.type !== "image_url" || !isImageDataUrl(part.image_url?.url)) return;
      urls.push(part.image_url.url);
    }
  }
  return urls;
}

function notify(ctx, text, level) {
  if (ctx.hasUI) ctx.ui.notify(text, level);
  else console.error(text);
}

function stop(ctx, reason) {
  // Pi は provider フックの例外を捕まえるので、実際の送信を signal で中止する。
  ctx.abort();
  notify(ctx, `Copilot Gemini の画像ガード: ${reason}`, "error");
}

export default function copilotImageGuard(pi) {
  let pending;
  pi.on("session_start", () => {
    pending = undefined;
  });
  // 同じ要求を別の signal で再送する cache warming は、現在ターンの照合を通らない。
  pi.on("cache_warming_decision", (_event, ctx) => isTarget(ctx.model) ? { action: "stop" } : undefined);
  pi.on("context_with_system", (event, ctx) => {
    pending = undefined;
    if (!isTarget(ctx.model)) return;
    const { messages, ...plan } = planHistory(event.messages);
    pending = { id: ctx.model.id, signal: ctx.signal, ...plan };
    if (messages) return { messages };
  });
  pi.on("before_provider_request", (event, ctx) => {
    const payload = event.payload;
    // 親と別モデルの要約などには干渉しない。ここでは payload を書き換えない。
    if (!isTarget(ctx.model)) return;
    const modelId = payload?.model;
    const namedModel = typeof modelId === "string" && modelId.length > 0 && !/\s/u.test(modelId);
    if (namedModel && modelId !== ctx.model.id && !MODELS.has(modelId)) return;
    const plan = pending?.id === ctx.model.id && pending.signal === ctx.signal ? pending : undefined;
    pending = undefined;
    if (modelId !== ctx.model.id || !Array.isArray(payload.messages)) {
      stop(ctx, "想定した送信モデルまたは送信形式と一致しないため中止しました。");
      return;
    }
    if (plan?.reason) {
      stop(ctx, plan.reason);
      return;
    }
    const urls = outboundImages(payload.messages);
    if (!urls) {
      stop(ctx, "想定したメッセージ形式と一致しないため中止しました。");
      return;
    }
    const expected = plan?.urls;
    if (!expected || urls.length !== expected.length || !urls.every((url, i) => url === expected[i])) {
      stop(ctx, "送信画像を現在のコンテキストと照合できないため中止しました。新規セッションまたは Sol で試してください。");
      return;
    }
    let bytes;
    try {
      bytes = size(payload);
    } catch {
      stop(ctx, "送信サイズを確認できないため中止しました。");
      return;
    }
    // 画像 0 枚のリクエストは画像ガードで止めない（長文テキスト会話は Pi 本体の圧縮・リトライに任せる）。
    if (urls.length > MAX_IMAGES || (urls.length > 0 && bytes > MAX_BYTES)) {
      const imageBytes = urls.reduce((sum, url) => sum + Buffer.byteLength(url, "utf8"), 0);
      stop(ctx, `未読画像を含めると上限を超えます（画像 ${urls.length} 枚 / 全体 ${mib(bytes)} / 画像 ${mib(imageBytes)}、上限 ${MAX_IMAGES} 枚・4 MiB）。画像の分割・縮小、/compact、または Sol の新規セッションを使ってください。`);
      return;
    }
  });
}
