import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { cpSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

const skill = fileURLToPath(new URL('../', import.meta.url));
const cli = join(skill, 'scripts/render_hyperframes.mjs');

function project(t) {
  const dir = mkdtempSync(join(tmpdir(), 'cv-render-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  cpSync(join(skill, 'assets/styles'), join(dir, 'styles'), { recursive: true });
  const stage = readFileSync(join(skill, 'assets/styles/editorial-paper/stage.html'), 'utf8')
    .replace('./tokens.css', './styles/editorial-paper/tokens.css')
    .replace('../theme-runtime.js', './styles/theme-runtime.js')
    .replace('./motion.js', './styles/editorial-paper/motion.js')
    .replace('data-duration="4"', 'data-duration="1"');
  writeFileSync(join(dir, 'composition.html'), stage);
  return dir;
}

function run(dir, args, extraEnv = {}) {
  const result = spawnSync(process.execPath, [cli, '--dir', dir, ...args], {
    encoding: 'utf8', timeout: 90_000, env: { ...process.env, ...extraEnv },
  });
  assert.ifError(result.error);
  return result;
}

const details = r => r.stdout + r.stderr;

test('missing explicit browser fails immediately without falling back or downloading', t => {
  const dir = project(t);
  const missing = join(dir, 'absent-shell');
  const r = run(dir, ['--out', join(dir, 'out.mp4'), '--browser-path', missing]);
  assert.equal(r.status, 2, details(r));
  assert.match(r.stderr, /absent-shell/);
  assert.doesNotMatch(details(r), /download/i);
  const env = run(dir, ['--out', join(dir, 'out.mp4')], { PUPPETEER_EXECUTABLE_PATH: missing });
  assert.equal(env.status, 2, details(env));
  assert.match(env.stderr, /absent-shell/);
});

test('browser lookup prefers new repo and skill caches, then legacy caches, then the Playwright home cache', t => {
  const repo = mkdtempSync(join(tmpdir(), 'vs-browser-'));
  t.after(() => rmSync(repo, { recursive: true, force: true }));
  const localSkill = join(repo, 'skills/video-studio');
  const renderer = join(localSkill, 'scripts/render_hyperframes.mjs');
  mkdirSync(dirname(renderer), { recursive: true });
  cpSync(cli, renderer);
  cpSync(join(skill, 'package.json'), join(localSkill, 'package.json'));
  cpSync(join(skill, 'assets/styles'), join(localSkill, 'assets/styles'), { recursive: true });
  const home = join(repo, 'home');
  const env = { ...process.env, HOME: home, USERPROFILE: home };
  delete env.PUPPETEER_EXECUTABLE_PATH;
  const exe = process.platform === 'win32' ? 'chrome-headless-shell.exe' : 'chrome-headless-shell';
  const candidates = [
    join(repo, '.tmp/browsers/video-studio'), join(localSkill, '.tmp/browsers/video-studio'),
    join(repo, '.tmp/browsers/conference-video'), join(localSkill, '.tmp/browsers/conference-video'),
    join(home, '.cache/ms-playwright/chromium_headless_shell-1234'),
  ].map(root => join(root, 'platform', exe));
  for (const path of candidates) {
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, '', { mode: 0o755 });
  }
  const check = () => spawnSync(process.execPath, [renderer, '--check-browser'], { env, encoding: 'utf8' });
  for (const expected of candidates) {
    const r = check();
    assert.equal(r.status, 0, details(r));
    assert.equal(r.stdout.trim(), expected);
    rmSync(expected);
  }
  const missing = check();
  assert.equal(missing.status, 2, details(missing));
  assert.match(missing.stderr, /mise run setup:video-studio/);
});

test('obsidian-cinema requires opt-in before launching the browser', t => {
  const dir = project(t);
  const r = run(dir, ['--out', join(dir, 'out.mp4'), '--theme', 'obsidian-cinema']);
  assert.equal(r.status, 1, details(r));
  assert.match(r.stderr, /--allow-dark-theme/);
});

test('real shell renders 1920×1080 at 30 CFR and captures two distinct seek stills', async t => {
  const { resolveBrowser } = await import(cli);
  let browser;
  try { browser = resolveBrowser(); } catch (e) { return t.skip(e.message); }
  const dir = project(t);
  const out = join(dir, 'out.mp4');
  const args = ['--browser-path', browser, '--no-browser-gpu'];
  const r = run(dir, ['--out', out, '--workers', '1', ...args]);
  assert.equal(r.status, 0, details(r));
  const probe = spawnSync('ffprobe', ['-v', 'error', '-select_streams', 'v:0', '-show_entries',
    'stream=r_frame_rate,nb_frames,width,height', '-of', 'json', out], { encoding: 'utf8' });
  assert.ifError(probe.error);
  assert.equal(probe.status, 0, details(probe));
  assert.deepEqual(JSON.parse(probe.stdout).streams, [{ width: 1920, height: 1080, r_frame_rate: '30/1', nb_frames: '30' }]);
  const stills = join(dir, 'qa');
  const still = run(dir, ['--stills-at', '0,0.5', '--stills-dir', stills, ...args]);
  assert.equal(still.status, 0, details(still));
  const files = readdirSync(stills).filter(name => name.endsWith('.png'));
  assert.equal(files.length, 2);
  const images = files.map(name => readFileSync(join(stills, name)));
  for (const image of images) {
    assert.equal(image.readUInt32BE(16), 1920);
    assert.equal(image.readUInt32BE(20), 1080);
  }
  assert.notDeepEqual(images[0], images[1]);

  const range = join(dir, 'range.mp4');
  const ranged = run(dir, ['--out', range, '--workers', '1', '--start-frame', '7', '--end-frame', '19', ...args]);
  assert.equal(ranged.status, 0, details(ranged));
  assert.equal(spawnSync('ffprobe', ['-v', 'error', '-select_streams', 'v:0', '-show_entries',
    'stream=nb_frames', '-of', 'csv=p=0', range], { encoding: 'utf8' }).stdout.trim(), '12');
});

test('still capture aborts non-local page requests', async t => {
  const { resolveBrowser } = await import(cli);
  let browser;
  try { browser = resolveBrowser(); } catch (e) { return t.skip(e.message); }
  const dir = project(t);
  const html = join(dir, 'composition.html');
  writeFileSync(html, readFileSync(html, 'utf8').replace('</main>', '<img src="http://127.0.0.1:9/no.png"></main>'));
  const r = run(dir, ['--stills-at', '0', '--stills-dir', join(dir, 'qa'), '--browser-path', browser]);
  assert.equal(r.status, 1, details(r));
  assert.match(r.stderr, /Failed request: http:\/\/127\.0\.0\.1:9\/no\.png/);
});
