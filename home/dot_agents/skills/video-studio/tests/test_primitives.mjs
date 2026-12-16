import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as p from '../assets/styles/primitives.js';
import * as runtime from '../assets/styles/theme-runtime.js';

const near = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-10, `${actual} != ${expected}`);
const linear = t => t;

test('numeric primitives clamp, interpolate, and distinguish logarithmic scale', () => {
  assert.deepEqual([-1, 0.3, 2].map(p.clamp01), [0, 0.3, 1]);
  assert.equal(p.lerp(10, 20, 1.5), 25);
  assert.equal(p.invLerp(20, 10, 17.5), 0.25);
  assert.equal(p.invLerp(2, 2, 9), 0);
  assert.equal(p.logLerp(1, 16, 0.5), 4);
  assert.equal(p.logLerp(1, 16, -1), 1);
  assert.equal(p.logLerp(16, 1, 2), 1);
  for (const [a, b] of [[0, 1], [1, -2], [NaN, 1]]) assert.throws(() => p.logLerp(a, b, 0.5), RangeError);
});

test('32-bit hashes are repeatable, seeded and bounded', () => {
  const ids = ['cell', 'セル', 123, ...Array.from({ length: 64 }, (_, i) => i)];
  const baseline = ids.map(id => p.hash01(id));
  assert.deepEqual(ids.map(id => p.hash01(id)), baseline);
  assert.notDeepEqual(ids.map(id => p.hash01(id, 1)), baseline);
  assert.ok(new Set(baseline).size > 60);
  for (const id of ids) {
    const unit = p.hash01(id, 14);
    assert.ok(unit >= 0 && unit < 1);
    assert.equal(p.hashSigned(id, 14), unit * 2 - 1);
    const vector = p.hashVec3(id, 14);
    assert.deepEqual(p.hashVec3(id, 14), vector);
    assert.notDeepEqual(p.hashVec3(id, 15), vector);
    assert.deepEqual(Object.keys(vector), ['x', 'y', 'z']);
    assert.ok(Object.values(vector).every(value => value >= -1 && value < 1));
    assert.equal(new Set(Object.values(vector)).size, 3);
  }
});

test('easing boundaries and spring settlement are exact', () => {
  for (const ease of [p.easeOutCubic, p.easeInOutCubic, p.easeOutQuint, p.easeOutExpo, p.springSettle]) {
    assert.equal(ease(-1), 0);
    assert.equal(ease(0), 0);
    assert.equal(ease(1), 1);
    assert.equal(ease(2), 1);
    assert.ok(Number.isFinite(ease(0.5)));
  }
  assert.equal(p.easeOutCubic(0.5), 0.875);
  assert.equal(p.easeInOutCubic(0.25), 0.0625);
  assert.equal(p.easeInOutCubic(0.75), 0.9375);
  assert.equal(p.easeOutQuint(0.5), 0.96875);
  assert.equal(p.easeOutExpo(0.5), 0.96875);
  near(p.springSettle(0.99999), 1);
  assert.notEqual(p.springSettle(0.2), p.springSettle(0.2, { damping: 0.5, frequency: 2 }));
});

test('fixed-time motion has exact hold and end boundaries', () => {
  assert.deepEqual([0, 1, 1.25, 2, 10].map(t => p.windowProgress(t, 1, 1, linear)), [0, 0, 0.25, 1, 1]);
  for (const duration of [0, -1, NaN, Infinity]) assert.throws(() => p.windowProgress(0, 0, duration), RangeError);
  const opts = { start: 1, hold: 0.25, move: 0.5, ease: linear };
  assert.deepEqual([0, 1.25, 1.5, 1.75, 4].map(t => p.holdThenMove(t, opts)), [0, 0, 0.5, 1, 1]);
  assert.equal(p.holdThenMove(0.2), 0);
  assert.equal(p.holdThenMove(4), 1);
  assert.equal(p.windowProgress(0.5, 0, 1, () => 1.3), 1);
});

test('measureStageBox uses untransformed offset-parent chains', () => {
  const wr = { offsetLeft: 85, offsetTop: 79 };
  const stage = { offsetLeft: 30, offsetTop: 25, offsetParent: wr, offsetWidth: 1920, offsetHeight: 1080 };
  const wrapper = { offsetLeft: 16, offsetTop: 17, clientLeft: 2, clientTop: 3, offsetParent: stage };
  const box = { offsetLeft: 10, offsetTop: 12, offsetWidth: 40, offsetHeight: 20, offsetParent: wrapper };
  assert.deepEqual(p.measureStageBox(box, stage), { x: 28, y: 32, width: 40, height: 20, cx: 48, cy: 42 });
  const skipsStage = { ...box, offsetLeft: 58, offsetTop: 57, offsetParent: wr };
  assert.deepEqual(p.measureStageBox(skipsStage, stage), p.measureStageBox(box, stage));
});

test('camera moves toward each keyframe for fixed seconds and snaps only while still', () => {
  const marks = [{ at: 0, x: 1.18, y: 2.71, zoom: 1.000012 },
    { at: 1, move: 0.5, x: 11.18, y: 22.71, zoom: 4.000048, logZoom: true, ease: linear },
    { at: 3, x: 20, y: 30 },
    { at: 5, move: 0, x: 40.4, y: 50.6, zoom: 2 }];
  assert.deepEqual(p.planCameraKeyframes(-1, marks), { x: 1, y: 2.5, zoom: 1, moving: false });
  assert.deepEqual(p.planCameraKeyframes(0.8, marks), p.planCameraKeyframes(-1, marks));
  const running = p.planCameraKeyframes(1.25, marks);
  near(running.x, 6.18);
  near(running.y, 12.71);
  near(running.zoom, 2.000024);
  assert.equal(running.moving, true);
  assert.deepEqual(p.planCameraKeyframes(1.5, marks), { x: 11, y: 22.5, zoom: 4, moving: false });
  assert.deepEqual(p.planCameraKeyframes(4.5, marks), { x: 20, y: 30, zoom: 1, moving: false });
  assert.deepEqual(p.planCameraKeyframes(5, marks), { x: 40.5, y: 50.5, zoom: 2, moving: false });
  assert.deepEqual(p.planCameraKeyframes(1.25, marks), running);
});

test('applyCrispCamera uses 2D transforms and snaps the still translation', () => {
  const stage = { offsetLeft: 0, offsetTop: 0 };
  const content = { offsetLeft: 2, offsetTop: 3, offsetParent: stage, style: {} };
  const camera = { x: 10.25, y: 15.125, zoom: 2, moving: false };
  const dimensions = { width: 100, height: 80 };
  p.applyCrispCamera(stage, content, camera, dimensions);
  assert.equal(content.style.transformOrigin, '0 0');
  assert.equal(content.style.transform, 'translate(32px, 13px) scale(2)');
  p.applyCrispCamera(stage, content, { ...camera, moving: true }, dimensions);
  assert.equal(content.style.transform, 'translate(31.5px, 12.75px) scale(2)');
});

test('scroll eases to a stop and does not drift through a hold', () => {
  const stops = [{ at: 0, offset: 0 }, { at: 1, offset: 320, move: 0.5 }, { at: 3, offset: 800, move: 1, ease: linear }];
  assert.deepEqual([0, 1, 1.125, 1.25, 1.5, 2.9, 3.25, 4].map(t => p.smoothScrollOffset(t, stops)),
    [0, 0, 20, 160, 320, 320, 440, 800]);
});

test('cursor seeks to positions and click windows without replaying prior frames', () => {
  const steps = [{ at: 0, x: 0, y: 10 },
    { at: 1, move: 0.5, x: 100, y: 30, clickAt: 1.5, clickDuration: 0.5, ease: linear }];
  assert.equal(p.computeCursorState(-1, steps).visible, false);
  assert.equal(p.computeCursorState(0, []).visible, false);
  assert.deepEqual(p.computeCursorState(1.25, steps), { x: 50, y: 20, visible: true, pressed: false, rippleProgress: 0 });
  assert.deepEqual(p.computeCursorState(1.5, steps), { x: 100, y: 30, visible: true, pressed: true, rippleProgress: 0 });
  assert.equal(p.computeCursorState(1.75, steps).rippleProgress, 0.5);
  assert.equal(p.computeCursorState(2, steps).pressed, false);
  assert.equal(p.computeCursorState(2, steps).rippleProgress, 0);
});

function canvasRecorder() {
  const calls = [];
  const gradient = { addColorStop: (...args) => calls.push(['addColorStop', ...args]) };
  const ctx = new Proxy({}, {
    get: (_, property) => (...args) => {
      calls.push([property, ...args]);
      if (property === 'createRadialGradient') return gradient;
    },
    set: (_, property, value) => (calls.push([property, value === gradient ? 'radial-gradient' : value]), true),
  });
  return { ctx, calls };
}
const palette = { ink: '#14161F', bg: '#F4F1EA', accent2: '#D9381E' };

test('drawCursorAndRipple scopes paint state and draws only a visible pointer', () => {
  const { ctx, calls } = canvasRecorder();
  p.drawCursorAndRipple(ctx, { visible: false }, palette);
  assert.deepEqual(calls, []);
  p.drawCursorAndRipple(ctx, { x: 5, y: 10, visible: true, pressed: true, rippleProgress: 0.5 }, palette);
  assert.deepEqual(calls.at(0), ['save']);
  assert.deepEqual(calls.at(-1), ['restore']);
  assert.ok(calls.some(([method, x, y]) => method === 'arc' && x === 5 && y === 10));
  assert.ok(calls.some(([property, color]) => property === 'strokeStyle' && color === palette.accent2));
  assert.ok(calls.some(([property, color]) => property === 'fillStyle' && color === palette.ink));
});

test('portalTransition reaches stable endpoints with monotone reveal', () => {
  const opts = { start: 1, duration: 0.5, ease: linear };
  const [before, mid, after] = [0, 1.25, 1.5].map(t => p.portalTransition(t, opts));
  assert.deepEqual([before.progress, mid.progress, after.progress], [0, 0.5, 1]);
  assert.deepEqual(p.portalTransition(10, opts), after);
  assert.equal(before.exitScale, 1);
  assert.equal(after.enterScale, 1);
  assert.equal(before.clipRadiusPx, 0);
  assert.ok(mid.clipRadiusPx > 0 && after.clipRadiusPx > mid.clipRadiusPx);
  assert.equal(before.opacity, 0);
  assert.equal(after.opacity, 1);
});

test('drawOpticalFinish is seeded, bounded to the stage and restores state', () => {
  const draw = seed => {
    const { ctx, calls } = canvasRecorder();
    p.drawOpticalFinish(ctx, 200, 100, palette, { seed });
    return calls;
  };
  const first = draw(5);
  assert.deepEqual(draw(5), first);
  assert.notDeepEqual(draw(6), first);
  assert.deepEqual(first.at(0), ['save']);
  assert.deepEqual(first.at(-1), ['restore']);
  assert.ok(first.some(([name]) => name === 'addColorStop'));
  for (const [, x, y, width, height] of first.filter(([name]) => name === 'fillRect')) {
    assert.ok(x >= 0 && y >= 0 && x + width <= 200 && y + height <= 100);
  }
});

test('theme-runtime re-exports primitives and draws the labelled flow deterministically in every theme', async t => {
  for (const name of Object.keys(p)) assert.equal(runtime[name], p[name], name);
  const manifest = JSON.parse(readFileSync(new URL('../assets/styles/themes.json', import.meta.url)));
  const originalStyleReader = globalThis.getComputedStyle;
  t.after(() => { globalThis.getComputedStyle = originalStyleReader; });
  for (const [id, theme] of Object.entries(manifest.themes)) {
    globalThis.getComputedStyle = () => ({ getPropertyValue: name => theme.palette[name.slice(2)] ?? '' });
    const { ctx, calls } = canvasRecorder();
    const { motion } = await import(`../assets/styles/${id}/motion.js`);
    const render = runtime.createReferenceStage({ width: 1920, height: 1080, getContext: () => ctx }, id, motion);
    render(0);
    const initial = calls.splice(0);
    assert.deepEqual(initial.filter(([op]) => op === 'fillText').map(([, label]) => label), ['INPUT', 'TRANSFORM', 'OUTPUT'], id);
    assert.ok(initial.some(([op, font]) => op === 'font' && /44px/.test(font)), id);
    render(0.5);
    assert.notDeepEqual(calls.splice(0), initial, id);
    render(4);
    const settled = calls.splice(0);
    render(5);
    assert.deepEqual(calls.splice(0), settled, id);
    render(0);
    assert.deepEqual(calls, initial, id);
  }
});
