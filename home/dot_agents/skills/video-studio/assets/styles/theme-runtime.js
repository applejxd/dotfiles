import { clamp01, drawOpticalFinish, holdThenMove, lerp, planCameraKeyframes } from './primitives.js';

export * from './primitives.js';

export function resolveTheme(themesManifest, { requestedTheme, allowDark } = {}) {
  const id = requestedTheme ?? themesManifest.default_theme;
  if (!Object.hasOwn(themesManifest.themes, id)) throw new Error(`Unknown theme: ${id}`);
  const theme = themesManifest.themes[id];
  if (theme.opt_in_only && allowDark !== true) throw new Error(`Theme ${id} requires allowDark: true`);
  return theme;
}

export function computeFrameFromSamples(cumSamples, fps = 30) {
  if (!Number.isSafeInteger(cumSamples) || cumSamples < 0 || !Number.isSafeInteger(fps) || fps <= 0) {
    throw new RangeError('Expected nonnegative integer samples and positive integer fps');
  }
  // Match Python round() at half frames, without floating-point ties or overflow.
  const scaled = BigInt(cumSamples) * BigInt(fps);
  const frames = scaled / 48000n;
  const remainder = scaled % 48000n;
  return Number(frames + (remainder > 24000n || (remainder === 24000n && frames % 2n === 1n) ? 1n : 0n));
}

export function findActiveBeat(frame, beats) {
  return beats.find(({ start_frame, end_frame }) => start_frame <= frame && frame < end_frame);
}

export function interpolateCamera(from, to, progress, ease = (t) => t) {
  const t = ease(clamp01(progress));
  return { x: lerp(from.x, to.x, t), y: lerp(from.y, to.y, t), zoom: lerp(from.zoom, to.zoom, t) };
}

function circle(ctx, x, y, radius) {
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, Math.PI * 2);
}

export function drawThemedNode(ctx, { id, palette, allow_glow }, x, y, radius, color = palette.accent1) {
  ctx.save();
  ctx.fillStyle = color;
  ctx.strokeStyle = palette.ink;
  ctx.lineWidth = 3;
  switch (id) {
    case 'editorial-paper':
      circle(ctx, x + 3, y + 2, radius);
      ctx.fill();
      circle(ctx, x, y, radius);
      ctx.stroke();
      break;
    case 'swiss-signal':
      ctx.fillRect(x - radius, y - radius, 2 * radius, 2 * radius);
      break;
    case 'blueprint':
      ctx.strokeStyle = color;
      circle(ctx, x, y, radius * 0.62);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(x - radius, y);
      ctx.lineTo(x + radius, y);
      ctx.moveTo(x, y - radius);
      ctx.lineTo(x, y + radius);
      ctx.stroke();
      break;
    case 'studio-light': {
      ctx.globalAlpha = 0.18;
      ctx.fillStyle = palette.ink;
      ctx.beginPath();
      ctx.ellipse(x + radius * 0.22, y + radius * 0.92, radius, radius * 0.22, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1;
      const finish = ctx.createRadialGradient(x - radius * 0.3, y - radius * 0.4, 0, x, y, radius);
      finish.addColorStop(0, palette.bg);
      finish.addColorStop(0.65, color);
      finish.addColorStop(1, palette.axis);
      ctx.fillStyle = finish;
      circle(ctx, x, y, radius);
      ctx.fill();
      break;
    }
    case 'obsidian-cinema':
      if (allow_glow) {
        ctx.globalCompositeOperation = 'lighter';
        ctx.shadowColor = color;
        ctx.shadowBlur = 24;
      }
      circle(ctx, x, y, radius * 0.64);
      ctx.fill();
      break;
    default:
      ctx.restore();
      throw new Error(`Unknown node style: ${id}`);
  }
  ctx.restore();
}

function drawGrid(ctx, width, height, theme) {
  const { id, palette } = theme;
  ctx.strokeStyle = palette.grid;
  ctx.lineWidth = 1;
  ctx.beginPath();
  if (id === 'blueprint' || id === 'swiss-signal') {
    const step = id === 'blueprint' ? 48 : (width - 192) / 12;
    for (let x = 96; x <= width - 96; x += step) {
      ctx.moveTo(x, 96);
      ctx.lineTo(x, height - 96);
    }
  }
  const row = { 'editorial-paper': 120, blueprint: 48, 'swiss-signal': 0, 'studio-light': 0, 'obsidian-cinema': 0 }[id];
  for (let y = row; row && y < height; y += row) {
    ctx.moveTo(96, y);
    ctx.lineTo(width - 96, y);
  }
  ctx.stroke();
}

export function createReferenceStage(canvas, id, motion) {
  const { width, height } = canvas;
  const ctx = canvas.getContext('2d');
  const css = getComputedStyle(canvas);
  const palette = Object.fromEntries(['bg', 'ink', 'muted', 'accent1', 'accent2', 'grid', 'axis']
    .map((key) => [key, css.getPropertyValue(`--${key}`).trim()]));
  const theme = { id, palette, allow_glow: id === 'obsidian-cinema' };
  const centerX = width / 2;
  const centerY = parseFloat(css.getPropertyValue('--stage-center-calm')) || 475;
  const font = css.getPropertyValue('--font-voice').trim() || '"Lato", "Noto Sans CJK JP", sans-serif';
  const span = width * 0.26;
  const stations = ['INPUT', 'TRANSFORM', 'OUTPUT'].map((label, index) => ({ label, x: centerX + (index - 1) * span }));
  const move = (motion.transition_s - motion.hold_s) / 2;
  const holds = [motion.hold_s, motion.hold_s * 2 + move];
  const cameraFrames = [{ at: 0, x: centerX - motion.pan_px, y: centerY },
    { at: holds[0], move, x: centerX, y: centerY, zoom: motion.zoom, ease: motion.ease },
    { at: holds[1], move, x: centerX + motion.pan_px, y: centerY, zoom: 1, ease: motion.ease }];

  return (time) => {
    const travel = holds.reduce((sum, hold) => sum + holdThenMove(time, { hold, move, ease: motion.ease }), 0);
    const activeX = stations[0].x + span * travel;
    const camera = planCameraKeyframes(time, cameraFrames);
    ctx.fillStyle = palette.bg;
    ctx.fillRect(0, 0, width, height);
    drawGrid(ctx, width, height, theme);
    ctx.save();
    ctx.translate(centerX, centerY);
    ctx.scale(camera.zoom, camera.zoom);
    ctx.translate(-camera.x, -camera.y);
    for (let i = 0; i < stations.length - 1; i++) {
      const a = stations[i].x + 48, b = stations[i + 1].x - 48;
      ctx.strokeStyle = palette.axis;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(a, centerY);
      ctx.lineTo(b, centerY);
      ctx.lineTo(b - 14, centerY - 10);
      ctx.moveTo(b, centerY);
      ctx.lineTo(b - 14, centerY + 10);
      ctx.stroke();
      if (activeX > a) {
        ctx.strokeStyle = palette.accent1;
        ctx.lineWidth = 5;
        ctx.beginPath();
        ctx.moveTo(a, centerY);
        ctx.lineTo(Math.min(activeX, b), centerY);
        ctx.stroke();
      }
    }
    ctx.font = `500 44px ${font}`;
    ctx.textAlign = 'center';
    for (const { label, x } of stations) {
      ctx.strokeStyle = palette.axis;
      ctx.lineWidth = 3;
      circle(ctx, x, centerY, 38);
      ctx.stroke();
      ctx.fillStyle = palette.ink;
      ctx.fillText(label, x, centerY + 104);
    }
    drawThemedNode(ctx, theme, activeX, centerY, 28, palette.accent2);
    ctx.restore();
    drawOpticalFinish(ctx, width, height, palette);
  };
}
