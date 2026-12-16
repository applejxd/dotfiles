#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { accessSync, constants, existsSync, globSync, mkdirSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, extname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { resolveTheme } from '../assets/styles/theme-runtime.js';

const skill = fileURLToPath(new URL('../', import.meta.url));
const repo = resolve(skill, '../..');
const manifest = JSON.parse(readFileSync(join(skill, 'assets/styles/themes.json'), 'utf8'));
const executable = process.platform === 'win32' ? 'chrome-headless-shell.exe' : 'chrome-headless-shell';

function isFile(path) {
  try { return statSync(path).isFile(); } catch { return false; }
}

function isShell(path) {
  try {
    accessSync(path, constants.X_OK);
    return basename(path) === executable && isFile(path);
  } catch { return false; }
}

export function resolveBrowser(browserPath, env = process.env) {
  const explicit = browserPath ?? env.PUPPETEER_EXECUTABLE_PATH;
  if (explicit !== undefined) {
    const path = resolve(explicit);
    if (!isShell(path)) throw new Error(`Not an executable ${executable}: ${explicit}`);
    return path;
  }
  const localPattern = `**/${executable}`;
  const caches = [
    [join(repo, '.tmp/browsers/video-studio'), localPattern],
    [join(skill, '.tmp/browsers/video-studio'), localPattern],
    [join(repo, '.tmp/browsers/conference-video'), localPattern],
    [join(skill, '.tmp/browsers/conference-video'), localPattern],
    [join(homedir(), '.cache/ms-playwright'), `chromium_headless_shell-*/**/${executable}`],
  ];
  for (const [cwd, pattern] of caches) {
    if (!existsSync(cwd)) continue;
    const matches = globSync(pattern, { cwd }).sort((a, b) => b.localeCompare(a, undefined, { numeric: true }));
    const found = matches.map(path => join(cwd, path)).find(isShell);
    if (found) return found;
  }
  throw new Error(`${executable} is missing; run mise run setup:video-studio or pass --browser-path.`);
}

const positiveInt = (value, label, min = 1) => {
  if (!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value)) || Number(value) < min) {
    throw new Error(`${label} requires an integer >= ${min}.`);
  }
  return Number(value);
};

function renderArgs(values) {
  if (!values.dir) throw new Error('--dir is required.');
  const dir = realpathSync(values.dir);
  const composition = values.composition ?? (isFile(join(dir, 'composition.html')) ? 'composition.html' : 'index.html');
  const requested = resolve(dir, composition);
  if (!isFile(requested)) throw new Error(`Composition file missing from --dir: ${composition}`);
  const source = realpathSync(requested);
  const local = relative(dir, source);
  if (local === '..' || local.startsWith(`..${sep}`) || isAbsolute(local)) {
    throw new Error(`Composition must be inside --dir: ${composition}`);
  }
  const fps = positiveInt(values.fps ?? '30', '--fps');
  const workers = positiveInt(values.workers ?? '4', '--workers');
  if (fps > 240) throw new Error('--fps must not exceed 240.');
  const stillMode = values['stills-at'] !== undefined || values['stills-dir'] !== undefined;
  if (stillMode) {
    const points = values['stills-at']?.split(',') ?? [];
    const times = points.map(Number);
    if (!values['stills-dir'] || !points.length || points.some(p => !p.trim()) ||
      times.some(t => !Number.isFinite(t) || t < 0)) throw new Error('--stills-at (seconds) and --stills-dir are required together.');
    if (values.out || values['start-frame'] !== undefined || values['end-frame'] !== undefined) {
      throw new Error('Still captures cannot be combined with MP4/range options.');
    }
    return { dir, source, times, stillDir: resolve(values['stills-dir']) };
  }
  if (!values.out || extname(values.out).toLowerCase() !== '.mp4') throw new Error('--out <mp4> is required.');
  if ((values['start-frame'] === undefined) !== (values['end-frame'] === undefined)) {
    throw new Error('--start-frame and --end-frame are required together.');
  }
  const start = values['start-frame'] === undefined ? undefined : positiveInt(values['start-frame'], '--start-frame', 0);
  const end = values['end-frame'] === undefined ? undefined : positiveInt(values['end-frame'], '--end-frame');
  if (end !== undefined && end <= start) throw new Error('--end-frame must exceed --start-frame.');
  const quality = values.quality ?? 'looks';
  if (!['draft', 'looks', 'delivery', 'standard', 'high'].includes(quality)) throw new Error(`Unknown quality: ${quality}`);
  return { dir, local, fps, workers, quality, start, end, out: resolve(values.out) };
}

async function captureStills({ source, times, stillDir }, browserPath, disableGpu) {
  const { chromium } = await import('playwright-core');
  // file: modules need explicit local access; requests to all other schemes are blocked.
  const browser = await chromium.launch({ executablePath: browserPath, args: [
    '--allow-file-access-from-files', ...(disableGpu ? ['--disable-gpu'] : []),
  ] });
  try {
    const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, serviceWorkers: 'block' });
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    page.on('requestfailed', req => errors.push(`Failed request: ${req.url()}`));
    await page.route('**/*', route => /^(?:file|data):/.test(route.request().url()) ? route.continue() : route.abort());
    await page.routeWebSocket('**/*', route => {
      errors.push(`Blocked WebSocket: ${route.url()}`);
      return route.close();
    });
    await page.goto(pathToFileURL(source).href, { waitUntil: 'load' });
    const dimensions = await page.locator('[data-no-timeline]').first().evaluate(root => ({
      width: Number(root.dataset.width || 1920), height: Number(root.dataset.height || 1080),
    }));
    await page.setViewportSize(dimensions);
    await page.evaluate(() => document.fonts.ready);
    mkdirSync(stillDir, { recursive: true });
    for (const [i, time] of times.entries()) {
      await page.evaluate(t => window.dispatchEvent(new CustomEvent('hf-seek', { detail: { time: t } })), time);
      if (errors.length) throw new Error(errors.join('\n'));
      await page.screenshot({ path: join(stillDir, `still-${String(i + 1).padStart(3, '0')}.png`) });
    }
  } finally { await browser.close(); }
}

async function main() {
  let values, options, browser;
  try {
    ({ values } = parseArgs({ options: {
      ...Object.fromEntries(['dir', 'out', 'theme', 'fps', 'quality', 'workers', 'browser-path', 'stills-at',
        'stills-dir', 'composition', 'start-frame', 'end-frame'].map(name => [name, { type: 'string' }])),
      ...Object.fromEntries(['allow-dark-theme', 'no-browser-gpu', 'gpu', 'check-browser'].map(name => [name, { type: 'boolean' }])),
    } }));
    if (!values['check-browser']) {
      const id = values.theme ?? manifest.default_theme;
      if (!Object.hasOwn(manifest.themes, id)) throw new Error(`Unknown theme: ${id}`);
      if (manifest.themes[id].opt_in_only && !values['allow-dark-theme']) {
        console.error(`Theme ${id} requires --allow-dark-theme.`);
        return 1;
      }
      resolveTheme(manifest, { requestedTheme: id, allowDark: values['allow-dark-theme'] });
      options = renderArgs(values);
    }
    browser = resolveBrowser(values['browser-path']);
    if (values['check-browser']) {
      console.log(browser);
      return 0;
    }
  } catch (error) {
    console.error(error.message);
    return 2;
  }
  if (options.times) {
    try { await captureStills(options, browser, values['no-browser-gpu']); }
    catch (error) { console.error(error.message); return 1; }
    return 0;
  }
  const bin = join(skill, 'node_modules/.bin/hyperframes');
  if (!isFile(bin)) {
    console.error('Local hyperframes is missing; run mise run setup:video-studio.');
    return 2;
  }
  const { dir, local, out, fps, quality, workers, start, end } = options;
  const result = spawnSync(bin, ['render', dir, '--composition', local, '--output', out,
    '--fps', String(fps), '--quality', quality, '--workers', String(workers), '--no-best-effort', '--refuse-outside-files',
    ...(start === undefined ? [] : ['--start', String(start / fps), '--end', String(end / fps)]),
    ...(values['no-browser-gpu'] ? ['--no-browser-gpu'] : []), ...(values.gpu ? ['--gpu'] : []),
  ], { cwd: dir, stdio: 'inherit', env: { ...process.env, HYPERFRAMES_NO_TELEMETRY: '1', DO_NOT_TRACK: '1',
    PUPPETEER_EXECUTABLE_PATH: browser, PUPPETEER_SKIP_DOWNLOAD: 'true' } });
  if (result.error) console.error(result.error.message);
  return result.status === 0 && isFile(out) ? 0 : 1;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) process.exitCode = await main();
