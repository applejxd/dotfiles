import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { deflateSync } from 'node:zlib';

import { chromium } from 'playwright-core';

const root = fileURLToPath(new URL('../', import.meta.url));
const serverScript = join(root, 'scripts', 'review_server.py');

function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) {
    c ^= buf[i];
    for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (0xedb88320 & -(c & 1));
  }
  return (c ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(data.length, 0);
  head.write(type, 4, 4, 'ascii');
  const body = Buffer.concat([head.subarray(4), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body), 0);
  return Buffer.concat([head, data, crc]);
}

function solidPng(width, height, rgb) {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // RGB
  const row = Buffer.alloc(1 + width * 3);
  for (let x = 0; x < width; x++) {
    row[1 + x * 3] = rgb[0];
    row[1 + x * 3 + 1] = rgb[1];
    row[1 + x * 3 + 2] = rgb[2];
  }
  const raw = Buffer.concat(Array.from({ length: height }, () => row));
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', deflateSync(raw)),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

async function startReviewServer(t, aspect = '16:9') {
  const tempRoot = join(root, '.tmp');
  await mkdir(tempRoot, { recursive: true });
  const dir = await mkdtemp(join(tempRoot, 'review-inv-'));
  const rendered = join(dir, 'rendered');
  const stateDir = join(dir, 'state');
  await mkdir(rendered, { recursive: true });

  const [w, h] = aspect === '4:3' ? [120, 90] : [160, 90];
  await writeFile(join(rendered, 'slide-01.png'), solidPng(w, h, [245, 248, 255]));
  await writeFile(join(rendered, 'slide-02.png'), solidPng(w, h, [255, 246, 240]));
  await writeFile(join(rendered, 'slide-03.png'), solidPng(w, h, [240, 253, 244]));
  await writeFile(join(rendered, 'slide-04.png'), solidPng(w, h, [248, 245, 255]));
  const deckPath = join(dir, 'deck.json');
  await writeFile(deckPath, JSON.stringify({
    meta: { title: '不変条件テスト', language: 'ja', theme: 'formal', aspect_ratio: aspect },
    slides: [
      { id: 's1', title: '1 枚目', blocks: [{ type: 'bullets', items: ['最初の内容'] }] },
      { id: 's2', title: '2 枚目', blocks: [{ type: 'bullets', items: ['次の内容'] }] },
      { id: 's3', title: '3 枚目', blocks: [{ type: 'bullets', items: ['3 枚目'] }] },
      { id: 's4', title: '4 枚目', blocks: [{ type: 'bullets', items: ['未先読み検証用'] }] },
    ],
  }));

  const proc = spawn('python3', [
    serverScript,
    '--deck', deckPath,
    '--rendered', rendered,
    '--state-dir', stateDir,
    '--port', '0',
  ], { stdio: ['ignore', 'pipe', 'pipe'] });

  t.after(async () => {
    proc.kill('SIGTERM');
    await new Promise((resolve) => proc.once('exit', resolve));
    await rm(dir, { recursive: true, force: true });
  });

  const url = await new Promise((resolve, reject) => {
    let buf = '';
    const timer = setTimeout(() => reject(new Error(`review_server start timeout: ${buf}`)), 10_000);
    proc.stdout.on('data', (chunk) => {
      buf += chunk.toString('utf8');
      const m = buf.match(/REVIEW_READY\s+(http:\/\/\S+)/);
      if (m) {
        clearTimeout(timer);
        resolve(m[1]);
      }
    });
    proc.stderr.on('data', (chunk) => { buf += chunk.toString('utf8'); });
    proc.once('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`review_server exited early (${code}): ${buf}`));
    });
  });

  return { url };
}

test('review UI layout invariants hold during image-loading transitions across viewports', async (t) => {
  const { url } = await startReviewServer(t, '16:9');
  const browser = await chromium.launch();
  t.after(() => browser.close());

  const viewports = [
    { name: 'iphone-compact', width: 390, height: 664, checkAboveFold: true },
    { name: 'iphone-se', width: 375, height: 667, checkAboveFold: true },
    { name: 'desktop', width: 1280, height: 800, checkAboveFold: false },
  ];

  for (const vp of viewports) {
    const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height } });
    const page = await context.newPage();

    // Hold image responses on demand so we deterministically observe S_loading (naturalWidth === 0).
    let holdImages = false;
    const heldReleases = [];
    await page.route('**/images/**', async (route) => {
      if (holdImages) {
        await new Promise((resolve) => heldReleases.push(resolve));
      }
      await route.continue();
    });

    await page.addInitScript(() => {
      window.__cls = 0;
      window.__clsEntries = [];
      new PerformanceObserver((list) => {
        for (const entry of list.getEntries()) {
          if (!entry.hadRecentInput) {
            window.__cls += entry.value;
            window.__clsEntries.push({
              value: Number(entry.value.toFixed(4)),
              sources: (entry.sources || []).map((s) => s.node ? `${s.node.tagName}#${s.node.id}.${s.node.className}` : 'null'),
            });
          }
        }
      }).observe({ type: 'layout-shift', buffered: true });
    });

    await page.goto(url, { waitUntil: 'networkidle' });
    await page.waitForSelector('.slide-img');
    await page.waitForFunction(() => {
      const img = document.querySelector('.slide-img');
      return Boolean(img && img.complete && img.naturalWidth > 0);
    });

    const measure = () => page.evaluate(() => {
      const wrap = document.getElementById('image-wrap').getBoundingClientRect();
      const verdict = document.querySelector('.verdict-card').getBoundingClientRect();
      return {
        wrapHeight: Math.round(wrap.height),
        verdictTop: Math.round(verdict.top),
        verdictBottom: Math.round(verdict.bottom),
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        cls: window.__cls,
        clsEntries: window.__clsEntries,
      };
    });

    const baseline = await measure();
    assert.ok(baseline.wrapHeight > 120, `${vp.name}: baseline wrapHeight too small (${baseline.wrapHeight})`);
    assert.ok(baseline.scrollWidth <= baseline.innerWidth, `${vp.name}: horizontal overflow at baseline`);
    if (vp.checkAboveFold) {
      assert.ok(
        baseline.verdictBottom <= vp.height,
        `${vp.name}: verdict bottom (${baseline.verdictBottom}) exceeds viewport (${vp.height})`,
      );
    }

    // Hold subsequent image responses, jump to an unpreloaded slide (P04) to force S_loading.
    holdImages = true;
    await page.locator('#filmstrip .thumb').nth(3).click();
    await page.waitForFunction(() => document.getElementById('slide-pos').textContent.startsWith('P04/'));
    // Wait two animation frames so any transient collapse would actually lay out.
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

    const loading = await measure();
    assert.ok(
      Math.abs(loading.wrapHeight - baseline.wrapHeight) <= 1,
      `${vp.name}: stage height collapsed during unpreloaded page transition (${baseline.wrapHeight}px -> ${loading.wrapHeight}px)`,
    );
    assert.ok(
      Math.abs(loading.verdictTop - baseline.verdictTop) <= 1,
      `${vp.name}: verdict card jumped during page transition (${baseline.verdictTop}px -> ${loading.verdictTop}px)`,
    );
    assert.ok(loading.scrollWidth <= loading.innerWidth, `${vp.name}: horizontal overflow while loading`);

    // Release held image requests and verify post-load stability + zero CLS.
    holdImages = false;
    while (heldReleases.length > 0) heldReleases.shift()();
    await page.waitForFunction(() => {
      const img = document.querySelector('.slide-img');
      return Boolean(img && img.complete && img.naturalWidth > 0);
    });
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

    const loaded = await measure();
    assert.ok(
      Math.abs(loaded.wrapHeight - baseline.wrapHeight) <= 1,
      `${vp.name}: stage height changed after load (${baseline.wrapHeight}px -> ${loaded.wrapHeight}px)`,
    );
    assert.ok(loaded.cls <= 0.001, `${vp.name}: unexpected CLS=${loaded.cls} entries=${JSON.stringify(loaded.clsEntries)}`);

    await context.close();
  }
});

test('review UI reserves 4:3 aspect ratio without layout shift while loading', async (t) => {
  const { url } = await startReviewServer(t, '4:3');
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const context = await browser.newContext({ viewport: { width: 390, height: 664 } });
  const page = await context.newPage();

  let holdImages = false;
  const held = [];
  await page.route('**/images/**', async (route) => {
    if (holdImages) await new Promise((r) => held.push(r));
    await route.continue();
  });

  await page.goto(url, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => {
    const img = document.querySelector('.slide-img');
    return Boolean(img && img.complete && img.naturalWidth > 0);
  });
  const baseH = await page.evaluate(() => Math.round(document.getElementById('image-wrap').getBoundingClientRect().height));
  holdImages = true;
  await page.locator('#filmstrip .thumb').nth(3).click();
  await page.waitForFunction(() => document.getElementById('slide-pos').textContent.startsWith('P04/'));
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  const loadH = await page.evaluate(() => Math.round(document.getElementById('image-wrap').getBoundingClientRect().height));
  holdImages = false;
  while (held.length > 0) held.shift()();
  assert.ok(Math.abs(loadH - baseH) <= 1, `4:3 stage height shifted during load (${baseH}px -> ${loadH}px)`);
  await context.close();
});

test('review UI recovers from aborted image fetch on re-tap, avoids duplicate requests, and preserves filmstrip DOM', async (t) => {
  const { url } = await startReviewServer(t, '16:9');
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await context.newPage();

  const reqCounts = new Map();
  page.on('request', (req) => {
    const u = new URL(req.url());
    if (u.pathname.startsWith('/images/')) {
      reqCounts.set(u.pathname, (reqCounts.get(u.pathname) || 0) + 1);
    }
  });

  await page.goto(url, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => {
    const img = document.querySelector('.slide-img');
    return Boolean(img && img.dataset.loadedUrl && img.naturalWidth > 0);
  });

  // 1) Initial load should not double-fetch slide-01.png.
  assert.equal(reqCounts.get('/images/current/slide-01.png'), 1, 'slide-01.png should be fetched once');

  // 2) Transient network abort on unpreloaded slide-04 must show error state (not stay stuck as loaded) and recover on re-tap.
  await page.route('**/images/current/slide-04.png*', (route) => route.abort());
  await page.locator('#filmstrip .thumb').nth(3).click();
  await page.waitForFunction(() => document.querySelector('.img-frame')?.classList.contains('is-error'));
  const stuckLoaded = await page.evaluate(() => document.querySelector('.slide-img')?.dataset.loadedUrl || '');
  assert.equal(stuckLoaded, '', 'failed slide load must clear loadedUrl so re-tap can retry');

  await page.unroute('**/images/current/slide-04.png*');
  await page.locator('#filmstrip .thumb').nth(3).click();
  await page.waitForFunction(() => {
    const img = document.querySelector('.slide-img');
    const frame = document.querySelector('.img-frame');
    return Boolean(img?.dataset.loadedUrl?.includes('slide-04.png') && !frame?.classList.contains('is-error') && img.naturalWidth > 0);
  });

  // 3) Filmstrip button DOM nodes must be reused across navigation/state updates (no tap-dropping rebuilds).
  const sameBtn = await page.evaluate(async () => {
    const btn3 = document.querySelectorAll('#filmstrip .thumb')[2];
    btn3.click();
    await new Promise((r) => setTimeout(r, 150));
    return document.querySelectorAll('#filmstrip .thumb')[2] === btn3;
  });
  assert.equal(sameBtn, true, 'filmstrip buttons should be reused in place');

  // 4) Deck-wide feedback scope tab works without page-bound limitation.
  await page.locator('#scope-deck-btn').click();
  await page.locator('#note-input').fill('P01 と P02 のトーンを揃える');
  await page.locator('#add-note-btn').click();
  await page.waitForFunction(() => document.querySelector('#notes-list')?.textContent?.includes('P01 と P02 のトーンを揃える'));
  await page.waitForFunction(() => document.querySelector('#scope-deck-btn')?.textContent?.includes('未1'));
  await page.locator('#scope-slide-btn').click();

  // 5) Versioned image responses cache only when version matches bytes; stale ?v= and API stay no-store.
  const imgCacheCtl = await page.evaluate(async () => {
    const st = await (await fetch('/api/state')).json();
    const imgRes = await fetch(st.slides[0].image_url);
    const staleUrl = st.slides[0].image_url.replace(/\?v=[^&]+/, '?v=stale0000000');
    const staleRes = await fetch(staleUrl);
    const apiRes = await fetch('/api/rev');
    return {
      img: imgRes.headers.get('cache-control'),
      stale: staleRes.headers.get('cache-control'),
      api: apiRes.headers.get('cache-control'),
    };
  });
  assert.match(imgCacheCtl.img || '', /private,\s*max-age=3600/);
  assert.equal(imgCacheCtl.stale, 'no-store');
  assert.equal(imgCacheCtl.api, 'no-store');

  await context.close();
});

test('review UI cancels stale image responses on rapid round-trip and flags corrupt PNG decode failure', async (t) => {
  const { url } = await startReviewServer(t, '16:9');
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await context.newPage();

  await page.goto(url, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => document.querySelector('.slide-img')?.dataset.loadedUrl?.includes('slide-01.png'));

  // 1) Round-trip race: P01 -> P04 (held) -> P01, then release P04; image must stay on slide-01.png!
  let releaseP04;
  const p04Held = new Promise((r) => { releaseP04 = r; });
  let sawP04 = false;
  await page.route('**/images/current/slide-04.png*', async (route) => {
    sawP04 = true;
    await p04Held;
    await route.continue();
  });
  await page.locator('#filmstrip .thumb').nth(3).click();
  await page.waitForFunction(() => document.getElementById('slide-pos').textContent.startsWith('P04/'));
  // Return to P01 before P04 resolves
  await page.locator('#filmstrip .thumb').nth(0).click();
  await page.waitForFunction(() => document.getElementById('slide-pos').textContent.startsWith('P01/'));
  releaseP04();
  await page.waitForTimeout(250);
  const afterRace = await page.evaluate(() => ({
    pos: document.getElementById('slide-pos').textContent,
    loadedUrl: document.querySelector('.slide-img')?.dataset.loadedUrl || '',
    hasError: document.querySelector('.img-frame')?.classList.contains('is-error'),
  }));
  assert.equal(sawP04, true);
  assert.ok(afterRace.pos.startsWith('P01/'));
  assert.ok(afterRace.loadedUrl.includes('slide-01.png'), `stale P04 overwrote P01: ${afterRace.loadedUrl}`);
  assert.equal(afterRace.hasError, false);
  await page.unroute('**/images/current/slide-04.png*');

  // 2) Corrupt HTTP 200 PNG body must trigger decode failure -> error state, and recover on re-tap.
  await page.route('**/images/current/slide-03.png*', (route) =>
    route.fulfill({ status: 200, contentType: 'image/png', body: Buffer.from('not-a-valid-png') }),
  );
  await page.locator('#filmstrip .thumb').nth(2).click();
  await page.waitForFunction(() => document.querySelector('.img-frame')?.classList.contains('is-error'));
  const badLoaded = await page.evaluate(() => document.querySelector('.slide-img')?.dataset.loadedUrl || '');
  assert.equal(badLoaded, '', 'corrupt PNG decode failure must not mark loadedUrl');

  await page.unroute('**/images/current/slide-03.png*');
  await page.locator('#filmstrip .thumb').nth(2).click();
  await page.waitForFunction(() => {
    const img = document.querySelector('.slide-img');
    const frame = document.querySelector('.img-frame');
    return Boolean(img?.dataset.loadedUrl?.includes('slide-03.png') && !frame?.classList.contains('is-error') && img.naturalWidth > 0);
  });

  await context.close();
});
