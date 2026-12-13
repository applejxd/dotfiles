import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

const skill = fileURLToPath(new URL('../', import.meta.url));
const validSpec = 'LOOK: #F4F1EA, 3 px\nBANNED: cards\n';
const stage = body => `<main data-no-timeline>${body}</main>`;

function check(t, html, { spec = validSpec, file, args = [] } = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'cv-lint-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = file ?? join(dir, 'composition.html');
  if (html !== undefined) writeFileSync(path, html);
  writeFileSync(join(dir, 'SPEC.md'), spec);
  const result = spawnSync(process.execPath, [join(skill, 'scripts/lint_composition.mjs'),
    '--html', path, '--spec', join(dir, 'SPEC.md'), '--json', ...args], { encoding: 'utf8' });
  assert.ifError(result.error);
  if (result.status === 2) return { code: 2, output: result.stderr };
  const output = JSON.parse(result.stdout);
  assert.equal(output.ok, result.status === 0, result.stderr);
  for (const violation of output.violations) assert.ok(violation.ruleId && violation.message);
  return { code: result.status, rules: output.violations.map(v => v.ruleId) };
}

test('Wave A editorial-paper stage passes', t => {
  assert.equal(check(t, undefined, { file: join(skill, 'assets/styles/editorial-paper/stage.html') }).code, 0);
});

const cases = {
  'no-gsap': ['<script src="./gsap.min.js"></script>', '<script>ScrollTrigger.create({})</script>', '<script>new SplitText(el)</script>'],
  'no-external-network': ['<link href="https://example.test/a">', '<script>fetch("./a")</script>',
    '<script>new WebSocket("wss://example.test")</script>', '<script>new XMLHttpRequest()</script>',
    '<img src="//other.example/a">', '<img src="https&#58;//example.test/a">'],
  'require-deterministic-seek': ['<script>window.requestAnimationFrame(render)</script>', '<script>setInterval(tick, 10)</script>',
    '<script>setTimeout(tick, 10)</script>', '<script>Date.now(); Math.random()</script>'],
  'anti-dark-slop': ['<style>body{background:#121212}</style>', '<style>body{--bg:#000;background:var(--bg)}</style>',
    '<style>body{background-color:rgb(8 8 8)}</style>', '<style>body{background: black}</style>',
    '<style>body{background:hsl(220 80% 6%)}</style>', '<style>body{background:rgba(0,0,0,.7)}</style>',
    '<style>main{--p:#8b5cf6;--c:#38bdf8;background:linear-gradient(120deg,var(--p),var(--c))}</style>',
    '<style>.mark{filter:drop-shadow(0 0 12px cyan)}</style>', '<i style="box-shadow:0 0 30px cyan"></i>'],
  'video-grammar-no-slides': ['<div class="math-card"></div>', '<i class=kpi-grid></i>', '<div class="card-grid"></div>',
    '<div class="card"></div><div class="box"></div>', '<div class="nav-pills"></div>', '<nav>Tabs</nav>',
    '<header id="hud"></header>', '<ul><li>A</li></ul>', '<ol><li>A</li></ol>', `<p>${'説'.repeat(121)}</p>`,
    `<p>${'説'.repeat(61)}<em>${'説'.repeat(60)}</em></p>`],
  'fixed-time-motion': ['<script>const segProgress = 0</script>', '<script>const beatProgress = 1</script>',
    '<script>x = sceneProgress + cueProgress + lineProgress</script>',
    '<script>const p = t / (end_s - start_s)</script>',
    '<script>p = frame / ((scene.end_frame - scene.start_frame) / 2)</script>',
    '<script>p = t / cue.duration_s</script>', '<script>p /= cue["duration_frames"]</script>',
    '<script>const span = cue.end_s - cue.start_s, a = span; p = t / (a || 1)</script>',
    '<script>const span =\n(cue.end_s\n- cue.start_s); p = t / span</script>',
    '<script>const {duration_frames: frameCount} = cue; p = frame / frameCount</script>'],
  'no-handwritten-captions': ['<video><track kind="subtitles" src="./tracks.vtt"></video>',
    '<div id="subtitle-bar"></div>', '<p class="mix closed-caption"></p>', '<p class="video_telop"></p>',
    '<p data-jimaku></p>', '<div data-role="caption-bar"></div>',
    '<script>ctx.fillText(timings.subtitles[i].text, 5, 5)</script>',
    '<script>el.textContent = subtitles[index[i]]["subtitle"]</script>'],
  'single-frameless-math': ['<i class="katex-box"></i><i class="float-math"></i>',
    '<i class="float-math" style="border:1px solid red"></i>',
    '<style>#formula{border:1px solid red}</style><i id="formula" class="float-math"></i>',
    '<div><script>katex.render("x", a); katex.render("y",b);</script></div>'],
};
for (const [rule, examples] of Object.entries(cases)) {
  test(`${rule} rejects its prohibited examples`, t => {
    for (const snippet of examples) {
      const report = check(t, stage(snippet));
      assert.equal(report.code, 1, snippet);
      assert.ok(report.rules.includes(rule), `${snippet}: ${report.rules}`);
    }
  });
}

test('data-no-timeline must be an attribute, not text or a comment', t => {
  for (const html of ['<!-- <main data-no-timeline> --><main>text</main>', '<main title="data-no-timeline"></main>']) {
    assert.deepEqual(check(t, html).rules, ['require-deterministic-seek']);
  }
});

test('direct long text in a stage is still a text block, unlike multiple short annotations', t => {
  assert.ok(check(t, stage('字'.repeat(121))).rules.includes('video-grammar-no-slides'));
  assert.equal(check(t, stage(`<svg><text>${'短'.repeat(61)}</text><text>${'字'.repeat(61)}</text></svg>`)).code, 0);
});

test('LOOK requires a HEX and a numeric px value; BANNED must be a line', t => {
  for (const spec of ['BANNED: cards', 'LOOK: color #1234567, 3px\nBANNED: a', 'LOOK: #FFF px\nBANNED: a', 'LOOK: #FFF 3px', 'LOOK: #FFF 3px\nBANNED: ']) {
    assert.deepEqual(check(t, stage(''), { spec }).rules, ['require-spec-numbers']);
  }
});

test('dark opt-in does not allow purple-cyan gradients or cards', t => {
  const options = { args: ['--theme', 'obsidian-cinema', '--allow-dark-theme'] };
  assert.equal(check(t, stage('<style>body{background:#02040A}</style>'), options).code, 0);
  const file = join(skill, 'assets/styles/obsidian-cinema/stage.html');
  assert.equal(check(t, undefined, { file, args: ['--theme', 'obsidian-cinema'] }).code, 1);
  assert.equal(check(t, undefined, { file }).code, 1);
  assert.equal(check(t, undefined, { file, ...options }).code, 0);
  assert.ok(check(t, stage('<style>main{background:linear-gradient(30deg, #7c3aed 10%, #22d3ee 95%)}</style>'), options).rules.includes('anti-dark-slop'));
  assert.ok(check(t, stage('<i class="card"></i>'), options).rules.includes('video-grammar-no-slides'));
});

test('an inactive frameless math slot is allowed, but not a framed slot', t => {
  const slots = '<i class="float-math" data-slot="a"></i><i class="float-math" data-slot="b" style="opacity: 0"></i>';
  assert.equal(check(t, stage(slots)).code, 0);
  assert.ok(check(t, stage(slots.replace('opacity: 0', 'opacity: 0; border: 1px solid'))).rules.includes('single-frameless-math'));
});

test('comments, local/data URLs, blueprint background and ordinary cast shadows are allowed', t => {
  const html = stage(`<!-- <nav>https://example.test</nav> --><img src="data:image/png;base64,AAAA//">
    <script>// fetch('https://example.test')
    /* gsap & setTimeout() */ const path = './motion.js';</script>
    <style>/* background: black */ main {background:#0D2B52;box-shadow:2px 3px 4px #111}</style>
    <i style="/* https://example.test */ color: black"></i>`);
  assert.equal(check(t, html, { args: ['--theme', 'blueprint'] }).code, 0);
  assert.equal(check(t, html).code, 1);
});

test('M-2/m-4: accent element backgrounds, blueprint rgba, SVG xmlns and text URLs are allowed', t => {
  const html = stage(`
    <style>
      .rule { background: #1D4ED8; height: 4px; }
      .stamp { background: #D9381E; color: #F4F1EA; }
      .ink { background-color: #14161F; width: 2px; }
    </style>
    <div class="rule"></div><div class="stamp">OK</div><div class="ink"></div>
    <svg xmlns="http://www.w3.org/2000/svg" width="200" height="80"><circle cx="40" cy="40" r="20" fill="#1D4ED8"/></svg>
    <p>Source: https://example.org/paper</p>
  `);
  assert.deepEqual(check(t, html), { code: 0, rules: [] });
  const bp = stage(`<style>main { background: rgba(13, 43, 82, 0.98); }</style>`);
  assert.equal(check(t, bp, { args: ['--theme', 'blueprint'] }).code, 0);
});

test('M-3: referenced local external JS/CSS and dark Canvas/SVG backdrops are linted', t => {
  const dir = mkdtempSync(join(tmpdir(), 'hf-lint-ext-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const specPath = join(dir, 'SPEC.md');
  writeFileSync(specPath, validSpec);

  // External JS with banned GSAP + fetch
  writeFileSync(join(dir, 'scene.js'), `window.gsap = true; fetch('https://evil.test/x');`);
  const htmlExt = join(dir, 'ext.html');
  writeFileSync(htmlExt, stage(`<script src="./scene.js"></script>`));
  const resExt = check(t, undefined, { file: htmlExt });
  assert.equal(resExt.code, 1);
  assert.ok(resExt.rules.includes('no-gsap'));
  assert.ok(resExt.rules.includes('no-external-network'));

  // Canvas dark full-screen backdrop
  const htmlCanvas = stage(`<canvas id="c" width="1920" height="1080"></canvas>
    <script>const ctx = c.getContext('2d'); ctx.fillStyle = '#07090F'; ctx.fillRect(0, 0, 1920, 1080);</script>`);
  assert.ok(check(t, htmlCanvas).rules.includes('anti-dark-slop'));
  assert.equal(check(t, htmlCanvas, { args: ['--theme', 'obsidian-cinema', '--allow-dark-theme'] }).code, 0);

  // SVG dark full-screen backdrop rect
  const htmlSvg = stage(`<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080">
    <rect width="1920" height="1080" fill="#0B0F1A"/></svg>`);
  assert.ok(check(t, htmlSvg).rules.includes('anti-dark-slop'));

  // P1-A: light paper backdrop fillRect followed by dark ink fillStyle must PASS
  const htmlLightCanvas = stage(`<canvas id="c" width="1920" height="1080"></canvas>
    <script>
      const ctx = c.getContext('2d');
      ctx.fillStyle = '#F4F1EA'; ctx.fillRect(0, 0, 1920, 1080);
      ctx.fillStyle = '#14161F'; ctx.fillRect(100, 100, 200, 20);
      ctx.fillStyle = '#1D4ED8'; ctx.fillText('OK', 100, 150);
    </script>`);
  assert.deepEqual(check(t, htmlLightCanvas), { code: 0, rules: [] });

  // P1-B: xlink:href / object data external URLs must still FAIL, while createElementNS SVG URI passes
  assert.ok(check(t, stage(`<svg><image xlink:href="https://cdn.example/a.png"/></svg>`)).rules.includes('no-external-network'));
  assert.ok(check(t, stage(`<object data="https://cdn.example/a.svg"></object>`)).rules.includes('no-external-network'));
  assert.deepEqual(check(t, stage(`<script>document.createElementNS('http://www.w3.org/2000/svg', 'svg');</script>`)), { code: 0, rules: [] });

  // P1-C: inline module imports, multi-line imports, unquoted CSS @import url(), and workdir assets/styles/* are all linted
  writeFileSync(join(dir, 'sub.js'), `import './deep.js';`);
  writeFileSync(join(dir, 'deep.js'), `export const x = window.gsap;`);
  const htmlInlineMod = join(dir, 'inline-mod.html');
  writeFileSync(htmlInlineMod, stage(`<script type="module">import './sub.js';</script>`));
  assert.ok(check(t, undefined, { file: htmlInlineMod }).rules.includes('no-gsap'));

  const htmlMultiLine = join(dir, 'multiline-mod.html');
  writeFileSync(htmlMultiLine, stage(`<script type="module">import {\n  x\n} from './deep.js';</script>`));
  assert.ok(check(t, undefined, { file: htmlMultiLine }).rules.includes('no-gsap'));

  writeFileSync(join(dir, 'dark.css'), `body { background: #000000; }`);
  const htmlCssImp = join(dir, 'css-imp.html');
  writeFileSync(htmlCssImp, stage(`<style>@import "./dark.css";</style>`));
  assert.ok(check(t, undefined, { file: htmlCssImp }).rules.includes('anti-dark-slop'));

  const htmlCssUnquoted = join(dir, 'css-unquoted.html');
  writeFileSync(htmlCssUnquoted, stage(`<style>@import url(./dark.css);</style>`));
  assert.ok(check(t, undefined, { file: htmlCssUnquoted }).rules.includes('anti-dark-slop'));

  mkdirSync(join(dir, 'assets/styles'), { recursive: true });
  writeFileSync(join(dir, 'assets/styles/evil.js'), `fetch('https://evil.test/steal');`);
  const htmlFakeVendor = join(dir, 'fake-vendor.html');
  writeFileSync(htmlFakeVendor, stage(`<script src="./assets/styles/evil.js"></script>`));
  assert.ok(check(t, undefined, { file: htmlFakeVendor }).rules.includes('no-external-network'));
});

test('fixed-time motion and handwritten captions lint referenced scripts and ignore comments', t => {
  const dir = mkdtempSync(join(tmpdir(), 'cv-review-lint-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const file = join(dir, 'composition.html');
  writeFileSync(file, stage('<script type="module" src="./scene.js"></script>'));
  writeFileSync(join(dir, 'scene.js'), `import { span } from './timing.js';
    const opacity = elapsed / span;
    label.textContent = subtitles[0].subtitle;`);
  writeFileSync(join(dir, 'timing.js'), `export const span = cue['end_s'] - cue['start_s'];`);
  assert.deepEqual(check(t, undefined, { file }).rules, ['fixed-time-motion', 'no-handwritten-captions']);
  writeFileSync(join(dir, 'scene.js'), `// const segProgress = elapsed / duration_s;
    /* label.textContent = subtitles[0].subtitle; */
    const opacity = elapsed / motion.transition_s; const stamp = subtitles[0].start_s;
    const offset = elapsed / (0.5) + cue.duration_s;`);
  assert.equal(check(t, undefined, { file }).code, 0);
});

test('fixed-time division and figure captions pass for all bundled themes', t => {
  const themes = JSON.parse(readFileSync(join(skill, 'assets/styles/themes.json'), 'utf8')).themes;
  for (const id of Object.keys(themes)) {
    const args = ['--theme', id, ...(themes[id].opt_in_only ? ['--allow-dark-theme'] : [])];
    assert.deepEqual(check(t, stage(`<figure><figcaption class="figcaption">Figure label</figcaption></figure>
      <!-- <track src="ignored.vtt"> --><script>const p = elapsed / 0.5;
      const q = elapsed / motion.transition_s; const bounds = cue.end_s - cue.start_s;</script>`), { args }),
    { code: 0, rules: [] }, id);
    assert.deepEqual(check(t, undefined, { file: join(skill, `assets/styles/${id}/stage.html`), args }),
      { code: 0, rules: [] }, id);
  }
});

test('min-readable-size rejects sub-24px text across CSS/inline/SVG/Canvas while exempting credit and KaTeX', t => {
  for (const bad of [
    '<style>.sub{font-size:14px}</style><p class="sub">tiny</p>',
    '<style>.sub{font:500 18px "Lato", sans-serif}</style>',
    '<style>:root{--sz:16px}.sub{font-size:var(--sz)}</style>',
    '<span style="font-size:20px">note</span>',
    '<svg><text font-size="16">axis</text></svg>',
    '<script>ctx.font = \'500 18px "Lato", sans-serif\';</script>',
    '<style>.credit-hero{font-size:14px}</style>',
    '<script>ctx.font = ok ? \'500 44px "Lato", sans-serif\' : \'500 16px "Lato", sans-serif\';</script>',
  ]) {
    assert.ok(check(t, stage(bad)).rules.includes('min-readable-size'), bad);
  }
  const okHtml = stage(`
    <style>
      .hero { font: 600 64px/20px "Lato", "Noto Sans CJK JP", sans-serif; }
      .label { font-size: 44px; font-weight: 500; }
      p.credit, #credit { font-size: 20px; }
      .credit { font-size: 18px; }
      .sr-only { font-size: 12px; }
      .katex .sizing { font-size: 14px; }
      .zero { font-size: 0px; }
    </style>
    <p id="credit" style="font-size:20px">VOICEVOX:四国めたん</p>
    <span class="katex"><span style="font-size:12px">x</span></span>
    <svg><text font-size="44">PAT</text></svg>
    <script>ctx.font = '500 44px "Lato", "Noto Sans CJK JP", sans-serif';</script>
  `);
  assert.deepEqual(check(t, okHtml), { code: 0, rules: [] });
});

test('one-voice-typography rejects serif/monospace/uninstalled fonts and 800+ weight while allowing KaTeX and Lato 500/600', t => {
  for (const bad of [
    '<style>.a{font-family:Georgia, serif}</style>',
    '<style>.a{font-family:Arial, sans-serif}</style>',
    '<style>.a{font-family:"JetBrains Mono", monospace}</style>',
    '<style>.a{font-family:"Noto Serif CJK JP", serif}</style>',
    '<style>.a{font-family:ui-serif}</style>',
    '<style>:root{--f:ui-monospace, monospace}.a{font-family:var(--f)}</style>',
    '<style>.a{font-weight:800}</style>',
    '<style>.a{font-weight:900}</style>',
    '<style>.a{font:800 52px "Lato", sans-serif}</style>',
    '<span style="font-family:monospace">x</span>',
    '<svg><text font-family="serif" font-size="48">X</text></svg>',
    '<svg><text font-weight="800" font-size="48">X</text></svg>',
    '<script>ctx.font = \'800 54px "Lato", sans-serif\';</script>',
    '<script>ctx.font = \'600 48px "JetBrains Mono", monospace\';</script>',
  ]) {
    assert.ok(check(t, stage(bad)).rules.includes('one-voice-typography'), bad);
  }
  const okHtml = stage(`
    <style>
      :root { --font-voice: "Lato", "Noto Sans CJK JP", sans-serif; }
      .a { font-family: var(--font-voice); font-weight: 600; font-size: 48px; font-variant-numeric: tabular-nums; }
      .b { font: 600 64px / 20px "Lato", sans-serif; }
      .katex { font-family: KaTeX_Main, "Times New Roman", serif; }
    </style>
    <span class="katex" style="font-family: serif">y</span>
    <script>ctx.font = '600 64px "Lato", "Noto Sans CJK JP", sans-serif';</script>
  `);
  assert.deepEqual(check(t, okHtml), { code: 0, rules: [] });
});

test('missing files and unknown CLI options exit 2', t => {
  assert.equal(check(t).code, 2);
  assert.equal(check(t, stage(''), { args: ['--bogus'] }).code, 2);
});
