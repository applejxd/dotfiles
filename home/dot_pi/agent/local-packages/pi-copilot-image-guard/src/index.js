const MODELS = new Set([
  "gemini-3.8-flash", "gemini-4-argon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon",
]);
export const MAX_IMAGES = 10;
export const MAX_BYTES = 4 * 1024 * 1024;
const DEFAULT_OVERHEAD_BYTES = 512 * 1024;
export const OMITTED = "[確認済みの画像を省略。再確認は元パスを read してください。]";
export const OMITTED_UNSEEN = "[上限超過で送信中止された未到達の画像を省略（モデル未確認）。枚数を減らすか縮小して元パスを再 read してください。]";
const KNOWN_ROLES = new Set(["system", "developer", "assistant", "tool", "user"]);
const isTarget = (model) => model?.provider === "github-copilot" && model.api === "openai-completions" && MODELS.has(model.id);
const size = (value) => Buffer.byteLength(JSON.stringify(value), "utf8");
const mib = (bytes) => `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
const OMITTED_UNSEEN_DELTA = size({ type: "text", text: OMITTED_UNSEEN }) - size(null);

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

function imagePartBytes(part) {
  return Buffer.byteLength(`data:${part.mimeType};base64,`, "utf8") + Buffer.byteLength(String(part.data), "utf8");
}

function measureMessageNonImageBytes(message) {
  if (!message || typeof message !== "object") return size(message);
  if (message.role === "bashExecution" && message.excludeFromContext) return 0;
  if (!Array.isArray(message.content)) {
    return size({ role: message.role, content: message.content, summary: message.summary, output: message.output, command: message.command });
  }
  const content = message.content.map((part) => (part?.type === "image" ? null : part));
  return size({ role: message.role, content, toolName: message.toolName, toolCallId: message.toolCallId });
}

function measurePrefixNonImageBytes(messages, edited, end) {
  let bytes = 0;
  for (let i = 0; i < end; i++) {
    bytes += measureMessageNonImageBytes(edited.get(i) ?? messages[i]);
  }
  return bytes;
}

export function planHistory(messages, overheadBytes = DEFAULT_OVERHEAD_BYTES) {
  const edited = new Map();
  let omitted = 0;

  const foldAt = (messageIndex, partIndex, placeholder) => {
    const message = messages[messageIndex];
    const copy = edited.get(messageIndex) ?? { ...message, content: [...message.content] };
    copy.content[partIndex] = { type: "text", text: placeholder };
    edited.set(messageIndex, copy);
    omitted++;
  };

  // 正常完了した assistant 応答で履歴をセグメント分割し、各セグメントを時系列に評価する。
  // 上限超過で送信中止された未到達画像が後続 user メッセージで畳まれるときは OMITTED_UNSEEN を使い、
  // 後続の assistant 応答が完了しても「確認済み(OMITTED)」へ上書きせず OMITTED_UNSEEN のまま固定する
  // （モデルへの事実整合性と確定済みプレフィックスの Prompt Cache 不変性 I3 を両立）。
  const processSegment = (segStart, segEnd) => {
    const segImages = [];
    for (let i = segStart; i < segEnd; i++) {
      const message = messages[i];
      if (!message || typeof message !== "object") continue;
      if (message.role === "bashExecution" && message.excludeFromContext) continue;
      if (!Array.isArray(message.content)) continue;
      message.content.forEach((part, partIndex) => {
        if (part?.type !== "image") return;
        segImages.push({ messageIndex: i, partIndex, part });
      });
    }
    if (segImages.length === 0) return { kept: [], foldedUnseen: 0 };

    const firstImgIndex = segImages[0].messageIndex;
    const userBoundaries = [];
    for (let i = segStart; i < segEnd; i++) {
      if (i > firstImgIndex && messages[i]?.role === "user") {
        userBoundaries.push(i);
      }
    }
    // 後続 user 境界が無いセグメントでは超過省略が起き得ないため、文字列生成・サイズ計測を行わず即返す。
    if (userBoundaries.length === 0) return { kept: segImages, foldedUnseen: 0 };

    let baseNonImage = 0;
    try {
      baseNonImage = measurePrefixNonImageBytes(messages, edited, segEnd);
    } catch {
      baseNonImage = 0;
    }
    const baseBudget = Math.max(0, MAX_BYTES - baseNonImage - overheadBytes);
    const bytesByItem = segImages.map(({ part }) => imagePartBytes(part));
    const totalImageBytes = bytesByItem.reduce((sum, bytes) => sum + bytes, 0);
    // 上限内に収まる通常画像がタイムアウト等で失敗した後の「続けて」では畳まず未読のまま救済する。
    if (segImages.length <= MAX_IMAGES && totalImageBytes <= baseBudget) {
      return { kept: segImages, foldedUnseen: 0 };
    }

    // 上限超過時は最古の失敗試行から user 境界単位で OMITTED_UNSEEN へ畳み、
    // 上限内に収まる最も古い user 境界（いずれも収まらなければ最新 user 境界）を cutoff に選ぶ。
    let cutoff = userBoundaries.at(-1);
    for (const boundary of userBoundaries) {
      let keptCount = 0;
      let keptBytes = 0;
      let foldedCount = 0;
      for (let idx = 0; idx < segImages.length; idx++) {
        if (segImages[idx].messageIndex < boundary) foldedCount++;
        else {
          keptCount++;
          keptBytes += bytesByItem[idx];
        }
      }
      const budget = Math.max(0, MAX_BYTES - (baseNonImage + foldedCount * OMITTED_UNSEEN_DELTA) - overheadBytes);
      if (keptCount <= MAX_IMAGES && keptBytes <= budget) {
        cutoff = boundary;
        break;
      }
    }

    const kept = [];
    let foldedUnseen = 0;
    for (const item of segImages) {
      if (item.messageIndex < cutoff) {
        foldAt(item.messageIndex, item.partIndex, OMITTED_UNSEEN);
        foldedUnseen++;
      } else {
        kept.push(item);
      }
    }
    return { kept, foldedUnseen };
  };

  let segStart = 0;
  for (let i = 0; i < messages.length; i++) {
    if (!isCompletedAssistant(messages[i])) continue;
    const { kept } = processSegment(segStart, i);
    // 正常完了した assistant 応答へ実際に到達した画像だけを「確認済み」に畳む。
    for (const item of kept) {
      foldAt(item.messageIndex, item.partIndex, OMITTED);
    }
    const assistant = messages[i];
    if (Array.isArray(assistant.content)) {
      assistant.content.forEach((part, partIndex) => {
        if (part?.type === "image") foldAt(i, partIndex, OMITTED);
      });
    }
    segStart = i + 1;
  }

  const { kept: unread, foldedUnseen: omittedUnseen } = processSegment(segStart, messages.length);

  const urls = unread.map(({ part }) => `data:${part.mimeType};base64,${part.data}`);
  const projected = omitted ? messages.map((message, i) => edited.get(i) ?? message) : undefined;
  if (urls.length > MAX_IMAGES) {
    return {
      messages: projected,
      urls,
      omitted,
      omittedUnseen,
      reason: `未読の画像が ${urls.length} 枚あります（上限 ${MAX_IMAGES} 枚）。分割するか、Sol の新規セッションへ切り出してください。`,
    };
  }
  return {
    messages: projected,
    urls,
    omitted,
    omittedUnseen,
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
    if (plan?.omittedUnseen) {
      notify(
        ctx,
        `Copilot Gemini: 前回の上限超過で未到達だった画像 ${plan.omittedUnseen} 枚を未確認として省略しました（再確認は少数ずつ read してください）。`,
        "warning",
      );
    }
  });
}
