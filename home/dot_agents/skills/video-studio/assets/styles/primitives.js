export const clamp01 = x => Math.max(0, Math.min(1, x));
export const lerp = (a, b, t) => a + (b - a) * t;
export const invLerp = (a, b, v) => a === b ? 0 : (v - a) / (b - a);

export function hash01(id, seed = 0) {
  const key = String(id);
  let bits = 0x811c9dc5 ^ seed;
  for (let i = 0; i < key.length; i++) bits = Math.imul(bits ^ key.charCodeAt(i), 0x01000193);
  // Avalanche nearby IDs before mapping the unsigned 32-bit result to [0, 1).
  bits = Math.imul(bits ^ (bits >>> 16), 0x85ebca6b);
  bits = Math.imul(bits ^ (bits >>> 13), 0xc2b2ae35);
  return ((bits ^ (bits >>> 16)) >>> 0) / 0x100000000;
}

export const hashSigned = (id, seed = 0) => hash01(id, seed) * 2 - 1;
export const hashVec3 = (id, seed = 0) => ({
  x: hashSigned(id, seed ^ 0x9e3779b9),
  y: hashSigned(id, seed ^ 0x85ebca6b),
  z: hashSigned(id, seed ^ 0xc2b2ae35),
});

export function logLerp(from, to, t) {
  if (!(from > 0 && to > 0)) throw new RangeError('Log interpolation requires positive endpoints.');
  return from * Math.pow(to / from, clamp01(t));
}

export const easeOutCubic = t => 1 - (1 - clamp01(t)) ** 3;
export const easeInOutCubic = t => t < 0.5 ? 4 * clamp01(t) ** 3 : 1 - 4 * (1 - clamp01(t)) ** 3;
export const easeOutQuint = t => 1 - (1 - clamp01(t)) ** 5;
export const easeOutExpo = t => t <= 0 ? 0 : t >= 1 ? 1 : 1 - 2 ** (-10 * t);

// Direct overshoot helper; passing springSettle as windowProgress `ease` clamps values above 1.
export function springSettle(t, { damping = 0.82, frequency = 1.6 } = {}) {
  if (t <= 0) return 0;
  if (t >= 1) return 1;
  const envelope = (1 - t) ** 2 * Math.exp(-damping * 6 * t);
  return 1 - envelope * Math.cos(2 * Math.PI * frequency * t);
}

export function windowProgress(time, startS, fixedDurationS, ease = easeOutCubic) {
  if (!Number.isFinite(fixedDurationS) || fixedDurationS <= 0) throw new RangeError('Expected positive fixed duration in seconds.');
  if (time <= startS) return 0;
  if (time >= startS + fixedDurationS) return 1;
  return clamp01(ease(clamp01((time - startS) / fixedDurationS)));
}

export function holdThenMove(time, { start = 0, hold = 0.24, move = 0.65, ease = easeOutCubic } = {}) {
  return windowProgress(time, start + hold, move, ease);
}

export function measureStageBox(el, stageEl) {
  const offset = node => {
    let x = 0, y = 0;
    for (let cur = node; cur; cur = cur.offsetParent) {
      x += cur.offsetLeft;
      y += cur.offsetTop;
      if (cur !== node) {
        x += cur.clientLeft ?? 0;
        y += cur.clientTop ?? 0;
      }
    }
    return { x, y };
  };
  const origin = offset(stageEl);
  const stageOffset = offset(el);
  const x = stageOffset.x - origin.x, y = stageOffset.y - origin.y;
  const { offsetWidth: width, offsetHeight: height } = el;
  return { x, y, width, height, cx: x + width / 2, cy: y + height / 2 };
}

// Lists are ordered by `at`, with the first entry establishing the initial state.
// Each later entry starts a move from its predecessor (`move: 0` jumps immediately).
function motionSegment(time, stops, move, ease) {
  const index = Math.max(0, stops.findLastIndex(stop => time >= stop.at));
  const to = stops[index], from = stops[index - 1] ?? to;
  const seconds = to.move ?? move;
  const instant = seconds === 0;
  const progress = index === 0 || instant ? 1 : windowProgress(time, to.at, seconds, to.ease ?? ease);
  return { from, to, progress, moving: index > 0 && !instant && time < to.at + seconds };
}

export function planCameraKeyframes(time, keyframes) {
  if (!keyframes.length) return { x: 0, y: 0, zoom: 1, moving: false };
  const { from, to, progress, moving } = motionSegment(time, keyframes, 0.65, easeInOutCubic);
  if (!moving) return { x: Math.round(to.x * 2) / 2, y: Math.round(to.y * 2) / 2,
    zoom: Math.round((to.zoom ?? 1) * 10000) / 10000, moving };
  const zoom = (to.logZoom ? logLerp : lerp)(from.zoom ?? 1, to.zoom ?? 1, progress);
  return { x: lerp(from.x, to.x, progress), y: lerp(from.y, to.y, progress), zoom, moving };
}

export function applyCrispCamera(stageEl, contentEl, camera, { width = 1920, height = 1080 } = {}) {
  const origin = measureStageBox(contentEl, stageEl);
  const snap = camera.moving ? v => v : Math.round;
  // The target is stage-local, while scale is applied around the content's own origin.
  const x = snap(width / 2 - origin.x - (camera.x - origin.x) * camera.zoom);
  const y = snap(height / 2 - origin.y - (camera.y - origin.y) * camera.zoom);
  contentEl.style.transformOrigin = '0 0';
  contentEl.style.transform = `translate(${x}px, ${y}px) scale(${camera.zoom})`;
}

export function smoothScrollOffset(time, stops) {
  if (!stops.length) return 0;
  const { from, to, progress } = motionSegment(time, stops, 0.6, easeInOutCubic);
  return lerp(from.offset, to.offset, progress);
}

export function computeCursorState(time, steps) {
  if (!steps.length || time < steps[0].at) return { x: 0, y: 0, pressed: false, rippleProgress: 0, visible: false };
  const { from, to, progress } = motionSegment(time, steps, 0.45, easeOutCubic);
  let click;
  for (const step of steps) {
    if (step.at <= time && step.clickAt != null && step.clickAt <= time && (!click || step.clickAt >= click.clickAt)) click = step;
  }
  const clickAge = click ? time - click.clickAt : Infinity;
  const duration = click?.clickDuration ?? 0.42;
  return { x: lerp(from.x, to.x, progress), y: lerp(from.y, to.y, progress),
    pressed: clickAge < duration * 0.3, rippleProgress: clickAge < duration ? clickAge / duration : 0, visible: true };
}

export function drawCursorAndRipple(ctx, { x, y, pressed, rippleProgress, visible }, palette, { size = 28 } = {}) {
  if (!visible) return;
  ctx.save();
  if (pressed || rippleProgress > 0) {
    ctx.globalAlpha = (1 - rippleProgress) * 0.8;
    ctx.strokeStyle = palette.accent2;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.arc(x, y, size * lerp(0.25, 1.45, easeOutCubic(rippleProgress)), 0, 2 * Math.PI);
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
  ctx.translate(x, y);
  const s = pressed ? size * 0.9 : size;
  ctx.beginPath();
  ctx.moveTo(0, 0);
  ctx.lineTo(s * 0.22, s);
  ctx.lineTo(s * 0.46, s * 0.7);
  ctx.lineTo(s * 0.83, s * 0.64);
  ctx.closePath();
  ctx.fillStyle = palette.ink;
  ctx.strokeStyle = palette.bg;
  ctx.lineWidth = 2;
  ctx.lineJoin = 'round';
  ctx.fill();
  ctx.stroke();
  ctx.restore();
}

export function portalTransition(time, { start = 0, duration = 0.6, ease = easeInOutCubic } = {}) {
  const progress = windowProgress(time, start, duration, ease);
  return { progress, exitScale: lerp(1, 1.1, progress), enterScale: lerp(0.94, 1, progress),
    clipRadiusPx: Math.hypot(960, 540) * progress, opacity: progress };
}

export function drawOpticalFinish(ctx, width, height, palette, { vignette = 0.06, seed = 1, edgeColor = '#000000' } = {}) {
  if (width < 1 || height < 1) return;
  ctx.save();
  const x = width / 2, y = height / 2;
  const edge = ctx.createRadialGradient(x, y, Math.min(x, y) * 0.6, x, y, Math.hypot(x, y));
  edge.addColorStop(0, 'transparent');
  edge.addColorStop(1, edgeColor);
  ctx.globalAlpha = clamp01(vignette);
  ctx.fillStyle = edge;
  ctx.fillRect(0, 0, width, height);
  ctx.globalAlpha = 0.09;
  for (const color of [palette.ink, palette.bg]) {
    ctx.fillStyle = color;
    const salt = color === palette.ink ? 0 : 1;
    for (let i = 0; i < 384; i++) {
      const x = Math.floor(hash01(i, seed ^ salt) * Math.floor(width));
      const y = Math.floor(hash01(i, seed ^ salt ^ 0x9e3779b9) * Math.floor(height));
      ctx.fillRect(x, y, 1, 1);
    }
  }
  ctx.restore();
}
