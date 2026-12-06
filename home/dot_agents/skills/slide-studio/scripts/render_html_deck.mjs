#!/usr/bin/env node
import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdir, readdir, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs, promisify } from 'node:util';
import { chromium } from 'playwright-core';
import { auditHtmlDom } from './audit_html_dom.mjs';

const aspects = new Map([['16:9', { width: 1280, height: 720 }], ['4:3', { width: 960, height: 720 }]]);
const exec = promisify(execFile);
const usage = 'Usage: node render_html_deck.mjs <deck.html> --out-dir <dir> [--aspect 16:9|4:3] [--dpr 2] [--cdp-url ws://...] [--skip-pdf] [--json]';

function cliArgs() {
  const { values, positionals } = parseArgs({ allowPositionals: true, options: {
    'out-dir': { type: 'string' }, aspect: { type: 'string' }, dpr: { type: 'string', default: '2' },
    'cdp-url': { type: 'string' }, 'skip-pdf': { type: 'boolean' }, json: { type: 'boolean' }, help: { type: 'boolean' },
  } });
  if (values.help) return null;
  if (positionals.length !== 1 || !values['out-dir']) throw new Error('Provide exactly one input HTML and --out-dir.');
  if (values.aspect && !aspects.has(values.aspect)) throw new Error('--aspect must be 16:9 or 4:3.');
  const dpr = Number(values.dpr);
  if (!Number.isFinite(dpr) || dpr <= 0) throw new Error('--dpr must be a positive number.');
  return { html: resolve(positionals[0]), outDir: resolve(values['out-dir']), aspect: values.aspect, dpr,
    cdpUrl: values['cdp-url'], skipPdf: values['skip-pdf'], json: values.json };
}

const japaneseFamily = /BIZ.*(?:Gothic|Mincho)|(?:Noto|Source Han|CJK).*(?:JP\b|Japanese)|Hiragino|Yu\s*Gothic|Meiryo|MS P?(?:Gothic|Mincho)|Osaka|IPA(?:ex|P)?(?:Gothic|Mincho)|Takao|HanaMin|ゴシック|明朝|メイリオ/iu;

async function checkPlatformFonts(context, page, targets, report) {
  if (!targets.length) return;
  const session = await context.newCDPSession(page);
  try {
    await session.send('DOM.enable');
    await session.send('CSS.enable');
    const { root } = await session.send('DOM.getDocument');
    const fontsFor = async selector => {
      const { nodeId } = await session.send('DOM.querySelector', { nodeId: root.nodeId, selector });
      if (!nodeId) return [];
      const { fonts } = await session.send('CSS.getPlatformFontsForNode', { nodeId });
      return fonts.filter(font => font.glyphCount > 0);
    };
    const usesJapanese = font => japaneseFamily.test(font.familyName) || japaneseFamily.test(font.postScriptName);
    const mixed = [];
    const observations = [];
    for (const target of targets) {
      const fonts = await fontsFor(target.selector);
      const observation = { slide: target.slide, slideId: target.slideId, target: target.target, fonts };
      observations.push(observation);
      if (fonts.some(usesJapanese) && fonts.some(font => !usesJapanese(font))) mixed.push({ target, observation });
    }
    if (mixed.length) {
      // CDP gives aggregate counts. Isolate Japanese runs for mixed-script nodes
      // so a legitimate Latin font does not mask or cause a Japanese fallback failure.
      const probeId = await page.evaluate(targets => {
        let id = 'slide-studio-font-probe';
        while (document.getElementById(id)) id += '-';
        const container = document.createElement('div');
        container.id = id;
        container.style.cssText = 'position:fixed;left:-100000px;top:0;white-space:nowrap;';
        for (const { japanese, lang, font } of targets) {
          const span = document.createElement('span');
          span.lang = lang || 'ja';
          span.style.font = font;
          span.textContent = japanese;
          container.append(span);
        }
        document.body.append(container);
        container.getBoundingClientRect();
        return id;
      }, mixed.map(({ target }) => target));
      try {
        await page.evaluate(() => document.fonts.ready);
        for (const [i, { observation }] of mixed.entries()) {
          observation.japaneseFonts = await fontsFor(`#${probeId} > :nth-child(${i + 1})`);
        }
      } finally {
        await page.evaluate(id => document.getElementById(id)?.remove(), probeId);
      }
    }
    report.fonts.push(...observations);
    for (const { slide, slideId, target, fonts, japaneseFonts = fonts } of observations) {
      if (!japaneseFonts.length || japaneseFonts.some(font => !usesJapanese(font))) {
        report.failures.push({ code: 'japanese-font', slide, slideId, target,
          detail: `Japanese glyphs rendered with: ${japaneseFonts.map(font => font.familyName).join(', ') || 'no drawable font'}` });
      }
    }
  } finally {
    await session.detach();
  }
}

async function exportPdf(page, settings, report, size) {
  const file = 'deck.pdf';
  const path = join(settings.outDir, file);
  await page.pdf({ path, preferCSSPageSize: true, printBackground: true,
    margin: { top: 0, right: 0, bottom: 0, left: 0 } });
  const { stdout } = await exec('pdfinfo', ['-f', '1', '-l', String(report.slideCount), path],
    { env: { ...process.env, LC_ALL: 'C' }, timeout: 10_000 });
  const pages = Number(stdout.match(/^Pages:\s+(\d+)$/m)?.[1]);
  if (!Number.isInteger(pages)) throw new Error('pdfinfo did not report a page count.');
  report.pdf = { file, pages };
  if (pages !== report.slideCount) {
    report.failures.push({ code: 'pdf-pages', detail: `Expected ${report.slideCount} pages, got ${pages}` });
  }
  const pageSizes = [...stdout.matchAll(/^Page\s+(\d+) size:\s+([\d.]+) x ([\d.]+) pts/gm)];
  if (pageSizes.length !== pages) {
    report.failures.push({ code: 'pdf-size', detail: `pdfinfo reported ${pageSizes.length} page size line(s) for ${pages} page(s)` });
  }
  for (const [, pageNumber, width, height] of pageSizes) {
    if (Number(width) !== size.width * 0.75 || Number(height) !== size.height * 0.75) {
      report.failures.push({ code: 'pdf-size', detail: `Page ${pageNumber}: got ${width}×${height}pt, expected ${size.width * 0.75}×${size.height * 0.75}pt` });
    }
  }
}

async function render(settings, report) {
  const browser = settings.cdpUrl ? await chromium.connectOverCDP(settings.cdpUrl) : await chromium.launch({ headless: true });
  try {
    let aspect = settings.aspect;
    let size = aspects.get(aspect || '16:9');
    const context = await browser.newContext({ viewport: size, deviceScaleFactor: settings.dpr });
    const page = await context.newPage();
    page.setDefaultTimeout(15_000);
    await page.goto(pathToFileURL(settings.html).href, { waitUntil: 'load' });
    const fontDir = process.env.SLIDE_STUDIO_FONT_DIR || join(process.cwd(), '.tmp', 'fonts', 'slide-studio');
    const bizReg = join(fontDir, 'BIZUDPGothic-Regular.ttf');
    const bizBold = join(fontDir, 'BIZUDPGothic-Bold.ttf');
    if (existsSync(bizReg) && existsSync(bizBold)) {
      await page.addStyleTag({
        content: [
          `@font-face { font-family: "BIZ UDPGothic"; font-weight: 400; font-style: normal; src: url("${pathToFileURL(bizReg).href}") format("truetype"); }`,
          `@font-face { font-family: "BIZ UDPGothic"; font-weight: 700; font-style: normal; src: url("${pathToFileURL(bizBold).href}") format("truetype"); }`,
        ].join('\n'),
      });
    }
    if (!aspect) {
      const measured = await page.evaluate(() => ({ declared: document.documentElement.dataset.aspect,
        width: document.querySelector('.slide')?.getBoundingClientRect().width }));
      aspect = aspects.has(measured.declared) ? measured.declared : measured.width === 960 ? '4:3' : '16:9';
      size = aspects.get(aspect);
      await page.setViewportSize(size);
    }
    report.aspect = aspect;
    await page.evaluate(async () => {
      for (const image of document.images) image.loading = 'eager';
      await document.fonts.ready;
    });
    await page.waitForFunction(() => [...document.images].every(image => image.complete));
    const { slideCount, failures, warnings, fontTargets } = JSON.parse(await page.evaluate(auditHtmlDom, size));
    report.slideCount = slideCount;
    report.failures.push(...failures);
    report.warnings.push(...warnings);
    await checkPlatformFonts(context, page, fontTargets, report);
    if (slideCount && !settings.skipPdf) await exportPdf(page, settings, report, size);
    const slides = page.locator('.slide');
    for (let index = 0; index < slideCount; index++) {
      const slide = slides.nth(index);
      if (!await slide.isVisible()) {
        report.failures.push({ code: 'missing-png', slide: index + 1, detail: 'Slide is hidden and cannot be rendered to PNG.' });
        continue;
      }
      const file = `slide-${String(index + 1).padStart(2, '0')}.png`;
      await slide.screenshot({ path: join(settings.outDir, file), animations: 'disabled',
        style: '.deck-nav { visibility: hidden !important; }' });
      report.pngs.push(file);
    }
  } finally {
    // Disconnecting a CDP client does not shut down the existing browser;
    // its owned context is disposed by Playwright on disconnect.
    await browser.close();
  }
}

async function main() {
  const settings = cliArgs();
  if (!settings) {
    console.log(usage);
    return 0;
  }
  await mkdir(settings.outDir, { recursive: true });
  if ((await readdir(settings.outDir)).length) throw new Error('--out-dir must be new or empty; existing outputs are not overwritten.');
  const report = { ok: false, aspect: settings.aspect || null, dpr: settings.dpr, slideCount: 0,
    failures: [], warnings: [], fonts: [], pdf: null, pngs: [] };
  try {
    await render(settings, report);
  } catch (error) {
    report.failures.push({ code: 'render-error', detail: error.message });
  }
  report.ok = report.failures.length === 0;
  const summary = JSON.stringify(report, null, 2);
  await writeFile(join(settings.outDir, 'report.json'), summary + '\n', { flag: 'wx' });
  if (!settings.json) console.error(`${report.ok ? 'PASS' : 'FAIL'}: ${report.slideCount} slides, ${report.failures.length} failure(s), ${report.warnings.length} warning(s).`);
  console.log(summary);
  return report.ok ? 0 : 1;
}

try {
  process.exitCode = await main();
} catch (error) {
  console.error(error.message);
  console.error(usage);
  process.exitCode = 1;
}
