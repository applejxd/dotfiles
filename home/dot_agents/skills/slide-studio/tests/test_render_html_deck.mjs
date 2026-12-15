import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const render = join(root, 'scripts', 'render_html_deck.mjs');
const build = join(root, 'scripts', 'build_html_deck.py');
const keepArtifacts = process.env.SLIDE_STUDIO_KEEP_TEST_ARTIFACTS === '1';

async function directory(t) {
  const temp = join(root, '.tmp');
  await mkdir(temp, { recursive: true });
  const dir = await mkdtemp(join(temp, 'render-'));
  if (keepArtifacts) t.diagnostic(`Artifacts: ${dir}`);
  else t.after(() => rm(dir, { recursive: true, force: true }));
  return dir;
}

function run(command, args) {
  return spawnSync(command, args, { encoding: 'utf8', timeout: 45_000 });
}

async function buildDeck(dir, theme = 'formal', aspect = '16:9') {
  const slideMeta = theme === 'technical'
    ? { tabs: ['受付時間', '比較'], active_tab: 0 }
    : { section: '1. 受付時間の記録' };
  const deck = {
    meta: { title: '受付時間の記録', language: 'ja', theme, aspect_ratio: aspect },
    slides: [
      { id: '受付', ...slideMeta, title: '午後は受付時間が短縮しました', blocks: [
        { type: 'two_column', left: [{ type: 'kpi', label: '午後の受付', value: '12 分' }], right: [
          { type: 'bullets', items: ['午後の受付は午前より短い', '同じ窓口で測定した比較です'] },
        ] },
        { type: 'table', caption: '表 1　窓口での記録', headers: ['時間帯', '所要時間 (分)'], rows: [['午前', 18], ['午後', 12]], numeric_columns: [1], highlight_row: 1 },
      ] },
      { id: '比較', title: '窓口の所要時間を比較しました', blocks: [
        { type: 'bar_chart', label: '図 1　窓口の記録 (分)', items: [{ label: '午前', value: 18 }, { label: '午後', value: 12, highlight: true }] },
      ] },
    ],
  };
  const source = join(dir, 'deck.json');
  const html = join(dir, 'deck.html');
  await writeFile(source, JSON.stringify(deck));
  const result = run('python3', [build, source, '--output', html]);
  assert.equal(result.status, 0, result.stderr);
  return html;
}

async function renderReport(html, out, args = [], status = 0) {
  const result = run(process.execPath, [render, html, '--out-dir', out, '--json', ...args]);
  assert.equal(result.status, status, result.stderr + result.stdout);
  const report = JSON.parse(result.stdout);
  assert.deepEqual(JSON.parse(await readFile(join(out, 'report.json'), 'utf8')), report);
  assert.equal(report.ok, status === 0);
  return report;
}

for (const theme of ['formal', 'casual', 'technical']) {
  for (const [aspect, width, points] of [['16:9', 1280, 960], ['4:3', 960, 720]]) {
    test(`render_html_deck ${theme} ${aspect}: vector PDF, PNGs, clean DOM and Japanese fonts`, async t => {
      const dir = await directory(t);
      const html = await buildDeck(dir, theme, aspect);
      const out = join(dir, 'out');
      const report = await renderReport(html, out, ['--aspect', aspect]);
      assert.deepEqual(report.failures, []);
      assert.equal(report.slideCount, 2);
      assert.equal(report.pdf.pages, 2);
      assert(report.fonts.some(node => node.slide === 1 && node.fonts.some(font => font.glyphCount > 0)));
      assert(report.fonts.some(node => node.slide === 2 && node.fonts.some(font => font.glyphCount > 0)));
      const pdf = join(out, 'deck.pdf');
      const info = run('pdfinfo', [pdf]);
      assert.equal(info.status, 0, info.stderr);
      assert.match(info.stdout, /^Pages:\s+2$/m);
      assert.match(info.stdout, new RegExp(`^Page size:\\s+${points} x 540 pts`, 'm'));
      const text = run('pdftotext', [pdf, '-']);
      assert.equal(text.status, 0, text.stderr);
      assert.match(text.stdout, /窓口の所要時間を比較しました/u);
      for (const name of ['slide-01.png', 'slide-02.png']) {
        const png = await readFile(join(out, name));
        assert.equal(png.toString('ascii', 1, 4), 'PNG');
        assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [width * 2, 720 * 2]);
      }
    });
  }
}

test('build_html_deck keyboard moves forward and backward without changing print flow', async t => {
  const html = await buildDeck(await directory(t));
  const { chromium } = await import('playwright-core');
  const browser = await chromium.launch({ headless: true });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
  await page.goto(pathToFileURL(html).href);
  for (const [key, top] of [['ArrowRight', 720], ['ArrowLeft', 0], ['End', 720], ['Home', 0], ['Space', 720]]) {
    await page.keyboard.press(key);
    assert.equal(await page.evaluate(() => scrollY), top, key);
  }
  await page.emulateMedia({ media: 'print' });
  assert.equal(await page.locator('.deck-nav').isVisible(), false);
  assert.equal(await page.locator('.slide').count(), 2);
});

const mutations = [
  ['overflow', '<div style="height:24px;overflow:hidden"><p>日本語の文章です<br>二行目が収まりません</p></div>'],
  ['overflow', '<p style="width:80px;overflow:hidden;white-space:nowrap">親矩形ではなくテキストの範囲が幅を超えます</p>', '', 'direct text range'],
  ['outside-slide', '<p style="position:absolute;left:-30px">左にはみ出します</p>'],
  ['overlap', '<div style="position:relative;height:100px"><p style="position:absolute;inset:0">第一の内容</p><p style="position:absolute;inset:1px">第二の内容</p></div>'],
  ['footer-safety-band', '<p style="position:absolute;bottom:2px">最下段に侵入しています</p>'],
  ['dark-background', '', '.slide { background-color: #111827; }'],
  ['cream-background', '', '.slide { background-color: rgb(244, 241, 234); }'],
  ['emoji', '<p>🧪 実験</p>'],
  ['emoji', '<p>⚠ 注意事項</p>', '', 'text-default warning icon'],
  ['backdrop-filter', '<div aria-hidden="true" style="backdrop-filter:blur(4px);height:20px"></div>'],
  ['box-shadow', '<p style="box-shadow:0 0 2px black">影がある</p>'],
  ['filter', '<p style="filter:blur(2px)">フィルターがある</p>'],
  ['gradient', '<p style="background:linear-gradient(white, pink)">グラデーションがある</p>'],
  ['centered-body', '<p style="text-align:center">本文を中央に置きました</p>'],
  ['title-decoration', '<div aria-hidden="true" style="width:84px;height:4px;background:blue"></div>'],
  ['side-decoration', '<div aria-hidden="true" style="position:absolute;inset:4px auto 4px 0;width:6px;background:blue"></div>'],
  ['japanese-font', '<p style="font-family: \'Noto Sans CJK SC\'">日本語で発表します</p>'],
  ['japanese-glyph', '<p>通常の日本語と未収録文字 \u{3134A}</p>'],
];

for (const [code, markup, css = '', detail = ''] of mutations) {
  test(`render_html_deck reports ${code}${detail ? ` (${detail})` : ''} and returns 1`, async t => {
    const dir = await directory(t);
    const html = await buildDeck(dir);
    let source = await readFile(html, 'utf8');
    source = source.replace('</h2>', '</h2>' + markup).replace('</style>', css + '</style>');
    assert(source.includes(markup));
    await writeFile(html, source);
    const out = join(dir, 'out');
    const report = await renderReport(html, out, ['--skip-pdf', '--dpr', '1'], 1);
    assert(report.failures.some(fail => fail.code === code && fail.slide === 1), JSON.stringify(report.failures));
    assert.equal(report.pdf, null);
    assert.deepEqual((await readdir(out)).sort(), ['report.json', 'slide-01.png', 'slide-02.png']);
  });
}

test('render_html_deck ignores scroll candidates with no visible overflow and textual symbols', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir);
  const source = (await readFile(html, 'utf8')).replace('</h2>', `</h2>
    <div style="height:24px;overflow:hidden"><div style="visibility:hidden;height:500px">隠された文章</div></div>
    <p>© 2026 年 — 1 → 2</p>`);
  await writeFile(html, source);
  const report = await renderReport(html, join(dir, 'out'), ['--skip-pdf']);
  assert.deepEqual(report.failures, []);
});

test('render_html_deck accepts legitimate mixed-script text and infers 4:3', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir, 'technical', '4:3');
  const source = (await readFile(html, 'utf8')).replace('</h2>', '</h2><p style="font-family: \'DejaVu Sans\',\'Noto Sans CJK JP\'">Service team が観測しました</p>');
  await writeFile(html, source);
  const report = await renderReport(html, join(dir, 'out'), ['--skip-pdf']);
  assert.equal(report.aspect, '4:3');
  assert(report.fonts.some(node => node.japaneseFonts?.length === 1 && node.fonts.length >= 2));
});

test('render_html_deck reports PDF page count mismatch', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir);
  const source = (await readFile(html, 'utf8')).replace('</style>', '@media print { .slide:last-child { display: none; } }</style>');
  await writeFile(html, source);
  const report = await renderReport(html, join(dir, 'out'), [], 1);
  assert.equal(report.pdf.pages, 1);
  assert(report.failures.some(failure => failure.code === 'pdf-pages'));
});

test('render_html_deck reports wrong printed paper size even with a correct canvas', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir);
  const source = (await readFile(html, 'utf8')).replace('@page { size: 1280px 720px;', '@page { size: 1300px 740px;');
  await writeFile(html, source);
  const report = await renderReport(html, join(dir, 'out'), [], 1);
  assert.equal(report.pdf.pages, 2);
  assert.equal(report.failures.filter(failure => failure.code === 'pdf-size').length, 2);
});

test('render_html_deck fails when a slide is hidden and PNG output is missing', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir);
  const source = (await readFile(html, 'utf8')).replace('</style>', '.slide:last-child { visibility: hidden; }</style>');
  await writeFile(html, source);
  const report = await renderReport(html, join(dir, 'out'), ['--skip-pdf', '--dpr', '1'], 1);
  assert(report.failures.some(failure => failure.code === 'missing-png' && failure.slide === 2));
});

test('render_html_deck renders safe inline svg diagrams cleanly through DOM and PDF checks', async t => {
  const dir = await directory(t);
  const deck = {
    meta: { title: '境界図の検証', language: 'ja', theme: 'technical', aspect_ratio: '16:9' },
    slides: [{
      id: 'diagram',
      tabs: ['概要', '境界'],
      active_tab: 1,
      title: '隔離境界と包含関係を図示する',
      blocks: [{
        type: 'svg',
        label: '図 1　境界と包含',
        svg: '<svg viewBox="0 0 1120 320" xmlns="http://www.w3.org/2000/svg">'
          + '<rect x="10" y="10" width="1100" height="300" rx="8" fill="var(--mainSoft)" stroke="var(--main)" stroke-width="2"/>'
          + '<rect x="40" y="70" width="420" height="180" rx="6" fill="var(--base)" stroke="var(--accentFill)" stroke-width="2"/>'
          + '<text x="60" y="130" font-size="22" fill="var(--ink)">隔離された実行境界</text></svg>',
      }],
    }],
  };
  const jsonPath = join(dir, 'svg-deck.json');
  const html = join(dir, 'svg-deck.html');
  await writeFile(jsonPath, JSON.stringify(deck));
  assert.equal(run('python3', [build, jsonPath, '--output', html]).status, 0);
  const report = await renderReport(html, join(dir, 'out-svg'));
  assert.equal(report.ok, true);
  assert.equal(report.pdf.pages, 1);
  assert.deepEqual(report.failures, []);
});

test('render_html_deck renders boxless compare, flow, stat_hero and compact tables', async t => {
  const dir = await directory(t);
  const entries = [{ label: '基準', title: '午前', items: ['同じ窓口で測った'] },
    { label: '実測', title: '午後', items: ['待ち時間が短縮した'], highlight: true }];
  const table = count => ({ type: 'table', headers: ['回', '時刻'], rows: Array.from({ length: count }, (_, i) => [i, 12]) });
  const deck = {
    meta: { title: '観測', language: 'ja', theme: 'technical', aspect_ratio: '4:3' },
    slides: [
      { id: 'compare', title: '同じ窓口を比較する', pptx_overrides: { title: 'PPTX 専用' },
        blocks: [{ type: 'compare', columns: entries, caption: '図 1　測定条件' }] },
      { id: 'flow', title: '測定の手順', blocks: [{ type: 'flow', steps: [
        { title: '準備', items: ['窓口を開く'] }, { step: '観測', title: '測定', items: ['所要時間を記録'] },
      ] }] },
      { id: 'stat', title: '記録した時間', blocks: [{ type: 'stat_hero', stats: [
        { value: '12 分', label: '午後の中央値', highlight: true }, { value: 18, label: '午前の中央値' },
      ], items: ['同じ窓口で計測した'] }] },
      { id: 'short-table', title: '通常の表', blocks: [table(4)] },
      { id: 'compact-table', title: 'コンパクトな表', blocks: [table(6)] },
    ],
  };
  const source = join(dir, 'open.json');
  const html = join(dir, 'open.html');
  await writeFile(source, JSON.stringify(deck));
  const result = run('python3', [build, source, '--output', html]);
  assert.equal(result.status, 0, result.stderr);
  const report = await renderReport(html, join(dir, 'out-open'), ['--skip-pdf']);
  assert.deepEqual(report.failures, []);
  const { chromium } = await import('playwright-core');
  const browser = await chromium.launch({ headless: true });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 960, height: 720 } });
  await page.goto(pathToFileURL(html).href);
  assert.equal(await page.locator('#compare h2').textContent(), '同じ窓口を比較する');
  assert.equal(await page.locator('#compare .compare-group h3').first().evaluate(el => getComputedStyle(el).textWrap), 'balance');
  assert.equal(await page.locator('.flow-arrow[aria-hidden="true"]').textContent(), '→');
  assert.deepEqual(await page.locator('.flow .group-label').allTextContents(), ['01', '観測']);
  assert.equal(await page.locator('.hero-value').first().evaluate(el => getComputedStyle(el).fontSize), '56px');
  assert.equal(await page.locator('#compact-table table').getAttribute('class'), 'compact-table');
  const verticalPadding = el => parseFloat(getComputedStyle(el).paddingTop);
  assert(await page.locator('#compact-table td').first().evaluate(verticalPadding) <
         await page.locator('#short-table td').first().evaluate(verticalPadding));
  for (const selector of ['.compare-group', '.flow-group', '.hero-stat']) {
    const [main, second] = await page.locator(selector).evaluateAll(els => els.map(el => {
      const s = getComputedStyle(el);
      return [s.backgroundColor, s.borderTopWidth, s.borderRightWidth, s.borderBottomWidth, s.borderLeftWidth];
    }));
    assert.deepEqual(main, ['rgba(0, 0, 0, 0)', '3px', '0px', '0px', '0px']);
    assert.deepEqual(second, ['rgba(0, 0, 0, 0)', '3px', '0px', '0px', selector === '.flow-group' ? '0px' : '1px']);
  }
});

test('render_html_deck rejects wrapped tab rows and labels', async t => {
  for (const css of ['.slide-tabbar { flex-wrap: wrap; width: 175px; padding-inline: 0; } .slide-tab { min-width: 90px; }',
    '.slide-tab:first-child { width: 60px; padding-inline: 5px; }']) {
    const dir = await directory(t);
    const html = await buildDeck(dir, 'technical');
    const source = (await readFile(html, 'utf8')).replace('受付時間</span>', '窓口の待ち時間</span>');
    await writeFile(html, source.replace('</style>', css + '</style>'));
    const report = await renderReport(html, join(dir, 'out-tabs'), ['--skip-pdf'], 1);
    assert(report.failures.some(fail => fail.code === 'tabbar-wrap' && fail.slide === 1), JSON.stringify(report.failures));
  }
});

test('render_html_deck reports visible small SVG labels and overflow against the smallest enclosing box', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir);
  const svg = `<svg width="600" height="170" viewBox="0 0 600 170">
    <rect x="0" y="0" width="600" height="164"/>
    <rect x="32" y="22" width="88" height="48"/>
    <text id="wide" x="76" y="51" text-anchor="middle" style="font-size:18px">An overlong label</text>
    <text id="small" x="30" y="112" style="font-size:15px">Small label</text>
    <text id="minimum" x="166" y="112" style="font-size:15.5px">At the threshold</text>
    <g data-role="caption"><text x="30" y="142" style="font-size:12px">Source note</text></g>
    <g opacity="0"><text x="4" y="44" style="font-size:10px">Invisible label</text></g>
    <text x="4" y="44" font-size="10" fill="none">Unpainted label</text>
  </svg><svg width="300" height="80" viewBox="0 0 600 160">
    <text id="scaled-small" x="30" y="60" style="font-size:18px">Scaled down to 9px</text>
  </svg><div class="chart"><svg width="120" height="20" aria-hidden="true">
    <text y="15" style="font-size:12px">Decorative chart SVG</text></svg></div>`;
  const source = (await readFile(html, 'utf8')).replace('id="比較">', `id="比較">${svg}`);
  await writeFile(html, source);
  const report = await renderReport(html, join(dir, 'out-svg-audit'), ['--skip-pdf'], 1);
  assert.deepEqual(report.failures.filter(failure => failure.code.startsWith('svg-'))
    .map(({ code, target }) => [code, target]).sort(), [
    ['svg-box-overflow', 'text#wide'], ['svg-small-text', 'text#scaled-small'], ['svg-small-text', 'text#small'],
  ]);
});

test('render_html_deck reports cramped SVG marker arrows and accepts spaced arrows', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir);
  const svg = [
    '<svg viewBox="0 0 400 120" style="width:400px;height:120px">',
    '<defs><marker id="arr" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" fill="#1b365d"/></marker></defs>',
    '<line id="cramped" x1="20" y1="40" x2="48" y2="40" stroke="#1b365d" stroke-width="2" marker-start="url(#arr)" marker-end="url(#arr)"/>',
    '<line id="spaced" x1="20" y1="80" x2="140" y2="80" stroke="#1b365d" stroke-width="2" marker-start="url(#arr)" marker-end="url(#arr)"/>',
    '</svg>',
  ].join('');
  const source = (await readFile(html, 'utf8')).replace('id="比較">', `id="比較">${svg}`);
  await writeFile(html, source);
  const report = await renderReport(html, join(dir, 'out-svg-marker'), ['--skip-pdf'], 1);
  assert.deepEqual(report.failures.filter(failure => failure.code.startsWith('svg-'))
    .map(({ code, target }) => [code, target]), [
    ['svg-cramped-marker', 'line#cramped'],
  ]);
});

test('render_html_deck renders dedicated title slide across all three themes without DOM violations', async t => {
  for (const theme of ['formal', 'casual', 'technical']) {
    const dir = await directory(t);
    const deck = {
      meta: { title: '表紙テスト', language: 'ja', theme, aspect_ratio: '16:9' },
      slides: [{
        id: 'cover',
        kind: 'title',
        eyebrow: '技術発表',
        title: 'コーディングエージェントのハーネス論',
        subtitle: '公開研究の理論的限界と 3 層分離への収束',
        meta_items: ['公開一次研究 × 実運用知見', '2026-12-04'],
      }],
    };
    const jsonPath = join(dir, 'title-deck.json');
    const html = join(dir, 'title-deck.html');
    await writeFile(jsonPath, JSON.stringify(deck));
    assert.equal(run('python3', [build, jsonPath, '--output', html]).status, 0);
    const report = await renderReport(html, join(dir, `out-${theme}`));
    assert.equal(report.ok, true, `${theme}: ${JSON.stringify(report.failures)}`);
    assert.equal(report.pdf.pages, 1);
    assert.deepEqual(report.failures, []);
  }
});

test('render_html_deck refuses non-empty --out-dir without modifying existing files', async t => {
  const dir = await directory(t);
  const html = await buildDeck(dir);
  const out = join(dir, 'non-empty');
  await mkdir(out, { recursive: true });
  await writeFile(join(out, 'keep.txt'), 'keep');
  const result = run(process.execPath, [render, html, '--out-dir', out, '--skip-pdf']);
  assert.equal(result.status, 1);
  assert.equal(await readFile(join(out, 'keep.txt'), 'utf8'), 'keep');
});
