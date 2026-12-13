#!/usr/bin/env node
import { existsSync, readFileSync, statSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

const manifest = JSON.parse(readFileSync(new URL('../assets/styles/themes.json', import.meta.url), 'utf8'));
const voidTags = new Set('area base br col embed hr img input link meta param source track wbr'.split(' '));
const htmlTokens = /<!--[^]*?(?:-->|$)|<![^>]*>|<(script|style|title|textarea)(?=[\s>])(?:"[^"]*"|'[^']*'|[^'"<>])*?>[^]*?<\/\1\s*>|<\/?[a-z][\w:-]*(?:"[^"]*"|'[^']*'|[^'"<>])*?>|[^<]+|</gi;
const attrsPattern = /([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
const cssComments = /\/\*[^]*?\*\//g;
const scriptTokens = /"(?:\\[^]|[^"\\])*"|'(?:\\[^]|[^'\\])*'|`(?:\\[^]|[^`\\])*`|\/\*[^]*?\*\/|\/\/[^\r\n]*/g;
const stripJsComments = text => text.replace(scriptTokens, match => match.startsWith('/') ? ' ' : match);
const attributes = opening => Object.fromEntries([...opening.matchAll(attrsPattern)].map(
  ([, key, double, single, bare]) => [key.toLowerCase(), decodeEntities(double ?? single ?? bare ?? '')],
));

function decodeEntities(text) {
  const named = { colon: ':', sol: '/', amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', Tab: '\t', NewLine: '\n' };
  return text.replace(/&(?:#(x[0-9a-f]+|[0-9]+);?|([a-z]+);)/gi, (whole, numeric, name) => {
    if (!numeric) return Object.hasOwn(named, name) ? named[name] : whole;
    const code = /^x/i.test(numeric) ? parseInt(numeric.slice(1), 16) : Number(numeric);
    return code <= 0x10ffff ? String.fromCodePoint(code) : '\ufffd';
  });
}

const skillRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const vendoredDirs = [
  resolve(skillRoot, 'assets/styles'),
  resolve(skillRoot, 'lib/katex'),
  resolve(skillRoot, 'node_modules'),
];
const isVendoredPath = fullPath => vendoredDirs.some(dir => fullPath === dir || fullPath.startsWith(`${dir}/`));
const xmlNamespaceUris = /https?:\/\/www\.w3\.org\/(?:2000\/svg|1999\/xlink|1998\/Math\/MathML)(?=[^/\w-]|$)/gi;

function extractJsLocalImports(code, fromDir) {
  const refs = [];
  const patterns = [
    /\b(?:import|export)\s+(?:[^'";]*?\bfrom\s*)?(['"])(\.[^'"]+)\1/g,
    /\bimport\s*\(\s*(['"])(\.[^'"]+)\1\s*\)/g,
  ];
  for (const re of patterns) {
    for (const [, , spec] of code.matchAll(re)) refs.push({ kind: 'js', fullPath: resolve(fromDir, spec.split(/[?#]/)[0]) });
  }
  return refs;
}

function extractCssLocalImports(code, fromDir) {
  const refs = [];
  for (const m of code.matchAll(/@import\s+(?:url\(\s*(['"]?)([^'")\s]+)\1\s*\)|(['"])([^'"]+)\3)/gi)) {
    const spec = (m[2] ?? m[4] ?? '').trim();
    if (spec && !/^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(spec)) {
      refs.push({ kind: 'css', fullPath: resolve(fromDir, spec.split(/[?#]/)[0]) });
    }
  }
  return refs;
}

function parseComposition(html, baseDir = null) {
  const nodes = [], stack = [], scripts = [], css = [], source = [], netSource = [], externalQueue = [];
  for (const [part] of html.matchAll(htmlTokens)) {
    if (part.startsWith('<!')) continue;
    const tagMatch = part.match(/^<(\/?)([a-z][\w:-]*)(?=[\s/>])/i);
    if (!tagMatch) {
      source.push(decodeEntities(part));
      if (stack.length) stack.at(-1).text += decodeEntities(part);
      continue;
    }
    const [, end, rawTag] = tagMatch;
    const tag = rawTag.toLowerCase();
    if (end) {
      const idx = stack.findLastIndex(node => node.tag === tag);
      if (idx !== -1) stack.length = idx;
      continue;
    }
    const opening = part.match(/^<(?:"[^"]*"|'[^']*'|[^'"<>])*?>/)[0];
    const attrs = attributes(opening.slice(tagMatch[0].length, -1));
    for (const [key, value] of Object.entries(attrs)) {
      const clean = key.startsWith('on') ? stripJsComments(value) : key === 'style' ? value.replace(cssComments, ' ')
        : value.replace(/[\t\r\n]/g, '');
      const entry = `${key}="${clean}"`;
      source.push(entry);
      if (!/^xmlns(?::|$)/i.test(key)) netSource.push(entry);
    }
    if (baseDir && tag === 'script' && attrs.src && !/^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(attrs.src.trim())) {
      externalQueue.push({ kind: 'js', fullPath: resolve(baseDir, attrs.src.split(/[?#]/)[0]) });
    }
    if (baseDir && tag === 'link' && attrs.href && /\bstylesheet\b/i.test(attrs.rel ?? '') &&
      !/^(?:[a-z][a-z0-9+.-]*:|\/\/)/i.test(attrs.href.trim())) {
      externalQueue.push({ kind: 'css', fullPath: resolve(baseDir, attrs.href.split(/[?#]/)[0]) });
    }
    const node = { tag, attrs, parent: stack.at(-1), classes: (attrs.class ?? '').split(/\s+/), text: '' };
    nodes.push(node);
    if (tag === 'script' || tag === 'style') {
      const code = part.slice(opening.length, Math.max(opening.length, part.lastIndexOf('</')));
      const clean = tag === 'script' ? stripJsComments(code) : code.replace(cssComments, ' ');
      (tag === 'script' ? scripts : css).push(clean);
      source.push(clean);
      netSource.push(clean);
      if (baseDir) {
        externalQueue.push(...(tag === 'script' ? extractJsLocalImports(clean, baseDir) : extractCssLocalImports(clean, baseDir)));
      }
    } else if (tag !== 'title' && tag !== 'textarea' && !voidTags.has(tag) && !opening.endsWith('/>')) {
      stack.push(node);
    }
  }
  // Load referenced local JS/CSS files (excluding skill-vendored themes/KaTeX/node_modules) so rules cannot be bypassed.
  if (baseDir) {
    const visited = new Set();
    while (externalQueue.length) {
      const { kind, fullPath } = externalQueue.shift();
      if (!fullPath || visited.has(fullPath) || isVendoredPath(fullPath) || !existsSync(fullPath)) continue;
      try {
        if (!statSync(fullPath).isFile()) continue;
        visited.add(fullPath);
        const raw = readFileSync(fullPath, 'utf8');
        const clean = kind === 'js' ? stripJsComments(raw) : raw.replace(cssComments, ' ');
        (kind === 'js' ? scripts : css).push(clean);
        source.push(clean);
        netSource.push(clean);
        const dir = dirname(fullPath);
        externalQueue.push(...(kind === 'js' ? extractJsLocalImports(clean, dir) : extractCssLocalImports(clean, dir)));
      } catch {
        // Ignore unreadable paths; missing assets fail at render time.
      }
    }
  }
  for (const node of nodes) node.directText = node.text;
  for (const node of [...nodes].reverse()) if (node.parent) node.parent.text += ` ${node.text}`;
  const sanitizedNet = netSource.join('\n').replace(xmlNamespaceUris, '');
  return { nodes, scripts, css: css.join('\n'), source: source.join('\n'), netSource: sanitizedNet };
}

const declarations = text => [...text.matchAll(/([\w-]+)\s*:\s*([^;}]+)/g)]
  .map(([, property, value]) => [property.toLowerCase(), value.replace(/\s*!important\s*$/i, '').trim()]);
const nameColors = { black: '#000', navy: '#000080', midnightblue: '#191970', darkblue: '#00008b',
  darkslategray: '#2f4f4f', darkslategrey: '#2f4f4f', maroon: '#800000', purple: '#800080',
  darkgreen: '#006400', gray: '#808080', grey: '#808080', rebeccapurple: '#663399', teal: '#008080' };
const hexColor = /#(?:[\da-f]{8}|[\da-f]{6}|[\da-f]{4}|[\da-f]{3})(?![\da-f\w-])/gi;

function substituteVariables(value, variables, depth = 0) {
  if (depth === 8) return value;
  return value.replace(/var\(\s*(--[\w-]+)\s*(?:,\s*([^)]*))?\)/gi,
    (_, key, fallback) => substituteVariables(variables.get(key) ?? fallback ?? '', variables, depth + 1));
}

function darkness(value, theme) {
  const noUrls = value.replace(/url\([^)]*\)/gi, '');
  const colors = [...(noUrls.match(hexColor) ?? []), ...(noUrls.match(/\b(?:rgba?|hsla?)\([^)]*\)/gi) ?? []),
    ...Object.keys(nameColors).filter(name => new RegExp(`\\b${name}\\b`, 'i').test(noUrls)).map(name => nameColors[name])];
  return colors.some(color => {
    let rgb, alpha = 1;
    if (color.startsWith('#')) {
      const hex = color.slice(1).toLowerCase();
      const pairs = hex.length <= 4 ? [...hex].map(n => n + n) : hex.match(/../g);
      rgb = pairs.slice(0, 3).map(n => parseInt(n, 16) / 255);
      const normalized = pairs.join('');
      if (theme.id === 'blueprint' && normalized.startsWith('0d2b52')) return false;
      if (pairs.length === 4) alpha = parseInt(pairs[3], 16) / 255;
    } else {
      const parts = color.slice(color.indexOf('(') + 1, -1).split(/[\s,\/]+/).filter(Boolean);
      if (parts.length < 3) return false;
      if (/^hsl/i.test(color)) {
        const [hue, saturation, lightness] = parts.map(parseFloat);
        const unit = parts[0].endsWith('turn') ? 360 : parts[0].endsWith('grad') ? 0.9
          : parts[0].endsWith('rad') ? 180 / Math.PI : 1;
        const h = ((hue * unit % 360) + 360) % 360 / 30;
        const l = lightness / 100;
        const chroma = saturation / 100 * Math.min(l, 1 - l);
        rgb = [0, 8, 4].map(n => {
          const k = (n + h) % 12;
          return l - chroma * Math.max(-1, Math.min(k - 3, 9 - k, 1));
        });
      } else {
        rgb = parts.slice(0, 3).map(p => parseFloat(p) / (p.endsWith('%') ? 100 : 255));
      }
      if (parts[3]) alpha = parseFloat(parts[3]) / (parts[3].endsWith('%') ? 100 : 1);
    }
    if (theme.id === 'blueprint' &&
      Math.abs(rgb[0] * 255 - 13) <= 1.5 && Math.abs(rgb[1] * 255 - 43) <= 1.5 && Math.abs(rgb[2] * 255 - 82) <= 1.5) {
      return false;
    }
    const opacity = Math.max(0, Math.min(1, alpha));
    const linear = rgb.map(n => opacity * Math.max(0, Math.min(1, n)) + (1 - opacity))
      .map(n => n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4);
    return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722 < 0.20;
  });
}

function isStageBackgroundSelector(selector) {
  const target = selector.trim().split(/[\s>+~]+/).at(-1) ?? '';
  return /^(?:html|body|:root|#root|main|canvas|svg|#stage|\.stage|\[data-no-timeline\]|\[data-composition-id[^\]]*\]|\[data-scene[^\]]*\])$/i.test(target) ||
    /^(?:html|body|main|canvas|svg)(?:[.#\[][\w='"~|^$*-]+\]?)*$/i.test(target);
}

function isStageBackgroundNode(node) {
  return /^(?:html|body|main|canvas|svg)$/.test(node.tag) ||
    node.attrs.id === 'root' || node.attrs.id === 'stage' ||
    node.classes.includes('stage') ||
    Object.hasOwn(node.attrs, 'data-no-timeline') ||
    Object.hasOwn(node.attrs, 'data-composition-id') ||
    Object.hasOwn(node.attrs, 'data-scene');
}

function hasDarkCanvasOrSvgBackdrop(nodes, scripts, inline, variables, theme) {
  // Tie each fillRect(0, 0, ...) to its immediately preceding fillStyle assignment so light-theme ink draws pass.
  const canvasOps = /\bfillStyle\s*=\s*(?:(['"])([^'"]+)\1|([^;\r\n}]+))|\bfillRect\s*\(\s*0\s*,\s*0\s*,\s*([^,)]+)\s*,\s*([^)]+)\)/g;
  const isStageExtent = expr => {
    const t = expr.trim();
    const num = Number(t);
    if (Number.isFinite(num)) return num >= 540;
    return /\b(?:width|height|W|H|innerWidth|innerHeight|clientWidth|clientHeight)\b/i.test(t);
  };
  for (const code of scripts) {
    let lastFill = null;
    for (const m of code.matchAll(canvasOps)) {
      if (m[2] !== undefined || m[3] !== undefined) {
        lastFill = m[2] ?? null; // Reset on non-literal assignment (e.g. theme variable) so prior literals do not leak.
      } else if (m[4] !== undefined && lastFill && isStageExtent(m[4]) && isStageExtent(m[5])) {
        if (darkness(substituteVariables(lastFill, variables), theme)) return true;
      }
    }
  }
  const bigDim = (val, minPx) => {
    if (!val) return false;
    const trimmed = val.trim();
    if (trimmed === '100%') return true;
    const num = parseFloat(trimmed);
    return Number.isFinite(num) && num >= minPx;
  };
  for (const node of nodes) {
    if (node.tag !== 'rect') continue;
    if (!bigDim(node.attrs.width, 960) || !bigDim(node.attrs.height, 540)) continue;
    const fillInline = (inline.get(node) ?? []).find(([k]) => k === 'fill')?.[1];
    const fill = fillInline ?? node.attrs.fill ?? '';
    if (fill && darkness(substituteVariables(fill, variables), theme)) return true;
  }
  return false;
}

const minReadablePx = 24;
const smallTextExemptSelector = /(?:^|[\s>+~])(?:[a-z][\w-]*)?(?:[.#](?:credit|attribution|source-credit|sr-only)|\.katex(?:[\w-]*))(?=$|[\s>+~.:#\[])/i;
const katexSelector = /(?:^|[\s>+~])(?:[a-z][\w-]*)?\.katex(?:[\w-]*)(?=$|[\s>+~.:#\[])/i;
const disallowedFontFamily = /(?:^|[\s,'",])(?:georgia|times(?:\s+new\s+roman)?|garamond|palatino|cambria|didot|bodoni|mincho|yu\s*mincho|hiragino\s+mincho|noto\s+serif|source\s+han\s+serif|dejavu\s+serif|liberation\s+serif|ipa(?:ex|p)?mincho|ui-serif|arial|helvetica|jetbrains\s+mono|fira\s+code|consolas|courier(?:\s+new)?|menlo|monaco|sf\s+mono|source\s+code\s+pro|dejavu\s+sans\s+mono|noto\s+sans\s+mono|ui-monospace)(?=$|[\s,'",;])|(?<![\w-])(?:(?<!sans-)serif|monospace)(?![\w-])/i;
const heavyNumericWeight = /^(?:8\d\d|9\d\d|1000)$/;
const canvasFontAssign = /\.font\s*=\s*([^;\r\n}]+)/g;
const jsStringLiteral = /'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"|`((?:\\.|[^`\\])*)`/g;

function hasExemptAncestor(node, idPattern, classPattern = idPattern) {
  for (let cur = node; cur; cur = cur.parent) {
    if (idPattern && idPattern.test(cur.attrs.id ?? '')) return true;
    if (cur.classes.some(token => classPattern.test(token))) return true;
  }
  return false;
}

function pxBelowMin(value, minPx = minReadablePx) {
  const withoutLineHeight = value.replace(/\s*\/\s*\d+(?:\.\d+)?\s*px\b/gi, '');
  for (const [, raw] of withoutLineHeight.matchAll(/(?<![\w./-])(\d+(?:\.\d+)?)\s*px\b/gi)) {
    const px = Number(raw);
    if (px > 0 && px < minPx) return true;
  }
  return false;
}

function fontShorthandHasHeavyWeight(value) {
  return /(?:^|[\s,'"])(?:8\d\d|9\d\d|1000)\s+\d+(?:\.\d+)?\s*px\b/i.test(value);
}

function typographyViolations(styles, inline, nodes, scripts, variables, add) {
  let tooSmall = false;
  let badVoice = false;

  const checkDecls = (decls, exemptSmall, exemptVoice) => {
    for (const [prop, raw] of decls) {
      const value = substituteVariables(raw, variables);
      if (!exemptSmall && (prop === 'font-size' || prop === 'font') && pxBelowMin(value)) {
        tooSmall = true;
      }
      if (!exemptVoice) {
        if ((prop === 'font-family' || prop === 'font') && disallowedFontFamily.test(value)) badVoice = true;
        if (prop === 'font-weight' && heavyNumericWeight.test(value.trim())) badVoice = true;
        if (prop === 'font' && fontShorthandHasHeavyWeight(value)) badVoice = true;
      }
    }
  };

  for (const [selectors, decls] of styles) {
    const exemptSmall = selectors.length > 0 && selectors.every(sel => smallTextExemptSelector.test(sel));
    const exemptVoice = selectors.length > 0 && selectors.every(sel => katexSelector.test(sel));
    checkDecls(decls, exemptSmall, exemptVoice);
  }

  const smallIdPattern = /^(?:credit|attribution|source-credit|sr-only)$/i;
  const smallClassPattern = /^(?:credit|attribution|source-credit|sr-only|katex[\w-]*)$/i;
  const katexClassPattern = /^katex[\w-]*$/i;
  for (const node of nodes) {
    const exemptSmall = hasExemptAncestor(node, smallIdPattern, smallClassPattern);
    const exemptVoice = hasExemptAncestor(node, null, katexClassPattern);
    checkDecls(inline.get(node) ?? [], exemptSmall, exemptVoice);
    if (!exemptSmall && node.attrs['font-size']) {
      const val = substituteVariables(node.attrs['font-size'], variables).trim();
      const num = /^\d+(?:\.\d+)?(?:px)?$/i.test(val) ? parseFloat(val) : NaN;
      if (Number.isFinite(num) && num > 0 && num < minReadablePx) tooSmall = true;
    }
    if (!exemptVoice) {
      if (node.attrs['font-family'] && disallowedFontFamily.test(substituteVariables(node.attrs['font-family'], variables))) {
        badVoice = true;
      }
      if (node.attrs['font-weight'] && heavyNumericWeight.test(substituteVariables(node.attrs['font-weight'], variables).trim())) {
        badVoice = true;
      }
    }
  }

  for (const code of scripts) {
    for (const [, rhs] of code.matchAll(canvasFontAssign)) {
      for (const m of rhs.matchAll(jsStringLiteral)) {
        const spec = m[1] ?? m[2] ?? m[3] ?? '';
        if (!spec) continue;
        if (pxBelowMin(spec)) tooSmall = true;
        if (disallowedFontFamily.test(spec) || fontShorthandHasHeavyWeight(spec)) badVoice = true;
      }
    }
  }

  if (tooSmall) {
    add('min-readable-size', 'Text under 24px is prohibited on 1080p stages (except explicit credit/attribution).');
  }
  if (badVoice) {
    add('one-voice-typography', 'Use the shared sans-serif voice at moderate weight (<=700); avoid serif/monospace/uninstalled fonts or 800+ weight.');
  }
}

function visualViolations({ nodes, css, scripts }, theme, allowDark, add) {
  const styles = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selectors, content]) =>
    [selectors.trim().split(/\s*,\s*/), declarations(content)]);
  const inline = new Map(nodes.map(node => [node, declarations((node.attrs.style ?? '').replace(cssComments, ' '))]));
  const rawRules = [...styles.flatMap(([, decls]) => decls), ...[...inline.values()].flat()];
  const variables = new Map([['--bg', theme.palette.bg], ...rawRules.filter(([key]) => key.startsWith('--'))]);
  const rules = rawRules.map(([key, value]) => [key, substituteVariables(value, variables)]);
  const declaredDark = nodes.some(({ attrs }) => [attrs['data-theme'], attrs['data-composition-id']].includes('obsidian-cinema'));
  const hasDarkCssBackdrop = styles.some(([selectors, decls]) => {
    const stageTarget = selectors.some(isStageBackgroundSelector);
    return decls.some(([key, value]) => {
      const resolved = substituteVariables(value, variables);
      if (/^--(?:bg|background)[\w-]*$/.test(key)) return darkness(resolved, theme);
      return stageTarget && /^background(?:-color|-image)?$/.test(key) && darkness(resolved, theme);
    });
  }) || [...inline.entries()].some(([node, decls]) => {
    const stageTarget = isStageBackgroundNode(node);
    return decls.some(([key, value]) => {
      const resolved = substituteVariables(value, variables);
      if (/^--(?:bg|background)[\w-]*$/.test(key)) return darkness(resolved, theme);
      return stageTarget && /^background(?:-color|-image)?$/.test(key) && darkness(resolved, theme);
    });
  });
  if (!allowDark && (theme.opt_in_only || declaredDark || hasDarkCssBackdrop ||
    hasDarkCanvasOrSvgBackdrop(nodes, scripts, inline, variables, theme))) {
    add('anti-dark-slop', 'Dark background requires --allow-dark-theme.');
  }
  const purple = /#(?:6366f1|7c3aed|8b5cf6|a855f7)(?![\da-f])/i;
  const cyan = /#(?:06b6d4|22d3ee|38bdf8)(?![\da-f])/i;
  if (rules.some(([, value]) => value.split(/(?=\blinear-gradient\s*\()/i).some(
    part => /^linear-gradient\s*\(/i.test(part) && purple.test(part) && cyan.test(part),
  ))) add('anti-dark-slop', 'Purple–cyan linear gradients are prohibited.');
  const zeroPair = /(?:^|\s|,)0(?:px)?\s+0(?:px)?\s+/i;
  if (theme.polarity === 'light' && !theme.allow_glow && rules.some(([prop, value]) =>
    (prop === 'box-shadow' && [...value.matchAll(/(?:^|\s|,)0(?:px)?\s+0(?:px)?\s+(\d+(?:\.\d+)?)px/gi)]
      .some(([, blur]) => Number(blur) >= 12)) ||
    (/^(?:filter|backdrop-filter)$/.test(prop) && [...value.matchAll(/drop-shadow\(([^)]*)\)/gi)]
      .some(([, shadow]) => zeroPair.test(shadow))),
  )) add('anti-dark-slop', 'This light theme disallows glow/neon shadows.');

  const hasClass = (node, pattern) => node.classes.some(token => pattern.test(token));
  const textBlock = node => /^(?:p|span|label|figcaption|blockquote|pre|text|h[1-6])$/.test(node.tag) ? node.text : node.directText;
  const layoutClass = /^(?:math-card|kpi-grid|card-grid|nav-pills)$/i;
  const layoutSelector = /\.(?:math-card|kpi-grid|card-grid|nav-pills)(?![\w-])/i;
  const boxes = nodes.filter(node => hasClass(node, /^(card|box)$/i));
  const darkCard = (theme.opt_in_only || declaredDark) && boxes.some(node => hasClass(node, /^card$/i));
  if (styles.some(([selectors]) => selectors.some(selector => layoutSelector.test(selector))) ||
    nodes.some(node => hasClass(node, layoutClass) || /^(nav|ul|ol)$/.test(node.tag) ||
      (node.tag === 'header' && node.attrs.id === 'hud')) ||
    darkCard || boxes.length > 1 ||
    nodes.some(node => [...textBlock(node).trim().replace(/\s+/g, ' ')].length > 120)) {
    add('video-grammar-no-slides', 'No card grids, HUD/navigation, lists, or text blocks over 120 characters.');
  }

  // Match authored element/class/id/attribute selectors, including descendant/combinator prefixes.
  const matches = (node, selector) => {
    const parts = selector.trim().split(/\s+(?![^[]*\])/);
    return matchParts(node, parts.filter(part => part !== '>'));
  };
  function matchParts(node, parts) {
    if (!node || !parts.length) return false;
    const last = parts.at(-1);
    const atoms = last.match(/^[a-z][\w-]*|\*|[.#][\w-]+|\[[^\]]+\]/gi) ?? [];
    if (!atoms.length || atoms.join('') !== last) return false;
    if (!atoms.every(atom => {
      const key = atom.slice(1);
      if (atom.startsWith('.')) return node.classes.includes(key);
      if (atom.startsWith('#')) return node.attrs.id === key;
      if (atom.startsWith('[')) {
        const [attr, value] = key.slice(0, -1).split('=');
        return Object.hasOwn(node.attrs, attr) && (value === undefined || node.attrs[attr] === value.replace(/^['"]|['"]$/g, ''));
      }
      return atom === '*' || atom.toLowerCase() === node.tag;
    })) return false;
    if (parts.length === 1) return true;
    for (let parent = node.parent; parent; parent = parent.parent) if (matchParts(parent, parts.slice(0, -1))) return true;
    return false;
  }
  const cssFor = node => styles.flatMap(([selectors, decls]) =>
    selectors.some(selector => matches(node, selector)) ? decls : []);
  const isBox = node => hasClass(node, /^(?:katex-box|float-math|math-card)$/i);
  const formulas = new Set(nodes.filter(isBox));
  let unresolved = 0;
  const formulaCalls = /\bkatex\s*\.\s*render\s*\(/g;
  for (const code of scripts) for (const call of code.matchAll(formulaCalls)) {
    const args = code.slice(call.index + call[0].length).match(
      /^\s*(?:"(?:\\[^]|[^"\\])*"|'(?:\\[^]|[^'\\])*'|`(?:\\[^]|[^`\\])*`)\s*,\s*document\s*\.\s*(getElementById|querySelector)\s*\(\s*(['"])([\w#-]+)\2\s*\)/,
    );
    const id = args && (args[1] === 'getElementById' ? args[3] : args[3].startsWith('#') && args[3].slice(1));
    const node = id && nodes.find(node => node.attrs.id === id);
    if (node) formulas.add(node);
    else unresolved++;
  }
  const inactive = node => {
    for (let slot = node; slot; slot = slot.parent) {
      if (!Object.hasOwn(slot.attrs, 'data-slot') && !slot.classes.includes('float-math')) continue;
      const own = inline.get(slot).filter(([prop]) => prop === 'opacity');
      const published = [...cssFor(slot).filter(([prop]) => prop === 'opacity'), ...own];
      if (published.length && published.every(([, value]) => /^(?:0+(?:\.0+)?|\.0+)%?$/.test(value))) return true;
    }
    return false;
  };
  const framed = [...formulas].some(node => {
    for (let box = node; box; box = box.parent) {
      if (box.classes.includes('math-card') || [...cssFor(box), ...inline.get(box)].some(([prop, value]) =>
        /^border(?:-(?:top|right|bottom|left|width|style))?$/.test(prop) &&
        !/^(?:none|hidden|0+(?:px)?)(?:\s|$)/i.test(value))) return true;
      if (box.tag === 'main' || box.tag === 'body') break;
    }
    return false;
  });
  if (framed || unresolved > 1 || [...formulas].filter(node => !inactive(node)).length > 1) {
    add('single-frameless-math', 'Only one active, frameless math formula is allowed.');
  }
  typographyViolations(styles, inline, nodes, scripts, variables, add);
}

const segmentProgress = /\b(?:segProgress|beatProgress|sceneProgress|cueProgress|lineProgress)\b/;
const durationField = /\bduration_(?:s|frames)\b/;
const member = String.raw`(?:(?:\?\.)?\[[^\]]+\]|(?:\?\.|\.)\s*[\w$]+)`;
const reference = String.raw`[\w$]+(?:\s*${member})*`;
const ungroupedDivisor = new RegExp(String.raw`^\s*[+-]?\s*${reference}`);
const sectionSpan = new RegExp(String.raw`\bend_(s|frame)\b(?:['"]\s*\])?[\s)]*-[\s(]*(?:${reference}\s*(?:\?\.|\.|\[\s*['"]))?\bstart_\1\b`);
const captionName = /(?:^|[\s_:-])(?:subtitles?|jimaku|telop|closed-caption|subtitle-bar|caption-bar)(?=$|[\s_:-])/i;
const captionText = /\bsubtitles\s*(?:\?\.)?\s*\[(?:[^\[\]]|\[[^\[\]]*\])*\]\s*(?:(?:\?\.|\.)\s*(?:text|subtitle)\b|(?:\?\.)?\s*\[\s*['"](?:text|subtitle)['"]\s*\])/;
const divisionTokens = new RegExp(`${scriptTokens.source}|\\/(?:=)?`, 'g');

function divisor(code) {
  if (!/^\s*\(/.test(code)) return code.match(ungroupedDivisor)?.[0] ?? '';
  // Stop at the matching paren so '(2) + cue.duration_s' is still a fixed divisor.
  let depth = 0;
  for (const match of code.matchAll(/"(?:\\[^]|[^"\\])*"|'(?:\\[^]|[^'\\])*'|`(?:\\[^]|[^`\\])*`|[()]/g)) {
    if (match[0] === '(') depth++;
    else if (match[0] === ')' && --depth === 0) return code.slice(0, match.index + 1);
  }
  return '';
}

function usesSectionMotion(scripts) {
  if (scripts.some(code => segmentProgress.test(code))) return true;
  // Propagate through local aliases, including aliases declared in an imported script.
  const assignments = [];
  for (const code of scripts) {
    // Keep the two sides of a wrapped subtraction in the same assignment.
    const joined = code.replace(/([(+*/?:.-])[ \t]*\r?\n\s*|\r?\n\s*(?=[+*/?.)-])/g, '$1 ');
    for (const m of joined.matchAll(/\b([A-Za-z_$][\w$]*)\s*=(?!=|>)/g)) {
      const rhs = joined.slice(m.index + m[0].length).trimStart();
      assignments.push([m[1], rhs.split(/[;,\r\n]/, 1)[0]]);
    }
    for (const [, keys] of code.matchAll(/\b(?:const|let|var)\s+\{([^{}]+)\}\s*=/g)) {
      for (const [, field, name] of keys.matchAll(/\b(duration_(?:s|frames))\s*:\s*([\w$]+)/g)) {
        assignments.push([name, field]);
      }
    }
  }
  const aliases = new Set();
  const usesSpan = expression => durationField.test(expression) || sectionSpan.test(expression) ||
    (expression.match(/[A-Za-z_$][\w$]*/g) ?? []).some(word => aliases.has(word));
  let size;
  do {
    size = aliases.size;
    for (const [name, rhs] of assignments) if (!aliases.has(name) && usesSpan(rhs)) aliases.add(name);
  } while (aliases.size !== size);
  return scripts.some(code => [...code.matchAll(divisionTokens)].some(match =>
    (match[0] === '/' || match[0] === '/=') && usesSpan(divisor(code.slice(match.index + match[0].length)))));
}

function reviewViolations({ nodes, scripts }, add) {
  const js = [...scripts, ...nodes.flatMap(({ attrs }) => Object.entries(attrs)
    .filter(([key]) => key.startsWith('on')).map(([, value]) => stripJsComments(value)))];
  if (usesSectionMotion(js)) {
    add('fixed-time-motion', 'Animate by elapsed seconds and fixed durations, not progress through a section.');
  }
  if (nodes.some(({ tag, attrs }) => tag === 'track' || (tag !== 'figcaption' && Object.entries(attrs).some(
    ([key, value]) => captionName.test(key) || ((key === 'class' || key === 'id' || key.startsWith('data-')) && captionName.test(value)),
  ))) || js.some(code => captionText.test(code))) {
    add('no-handwritten-captions', 'Captions are generated from narration by finish.py, not drawn in the composition.');
  }
}

export function lintComposition(html, spec, theme, allowDark = false, options = {}) {
  const composition = parseComposition(html, options.baseDir ?? null);
  const { nodes, source, netSource } = composition;
  const violations = [];
  const add = (ruleId, message) => violations.push({ ruleId, message });
  if (/\b(?:gsap|ScrollTrigger|SplitText)\b/i.test(source)) add('no-gsap', 'GSAP and its plugins are prohibited.');
  if (/https?:\/\/|\/\/cdn\.|(?:["'`(=]|^)\s*\/\/[^/\s]|\bfetch\s*\(|\bXMLHttpRequest\b|\bnew\s+WebSocket\s*\(/im.test(netSource)) {
    add('no-external-network', 'External URLs and browser network APIs are prohibited.');
  }
  if (!nodes.some(node => Object.hasOwn(node.attrs, 'data-no-timeline')) ||
    /\b(?:(?:requestAnimationFrame|setInterval|setTimeout)|Date\s*\.\s*now|Math\s*\.\s*random)\s*\(/.test(source)) {
    add('require-deterministic-seek', 'Use data-no-timeline and deterministic hf-seek, not timers, clock or randomness.');
  }
  visualViolations(composition, theme, allowDark, add);
  reviewViolations(composition, add);
  const look = spec.split(/\r?\n/).find(line => /^\s*LOOK:/.test(line)) ?? '';
  if (!/#[\da-f]{3,6}(?![\w-])/i.test(look) || !/\d(?:\.\d+)?\s*px\b/i.test(look) ||
    !/^[\t ]*BANNED:[\t ]*\S/m.test(spec)) {
    add('require-spec-numbers', 'SPEC.md needs a LOOK: line with HEX and numeric px plus a non-empty BANNED: line.');
  }
  return violations;
}

function main() {
  try {
    const { values } = parseArgs({ options: {
      html: { type: 'string' }, spec: { type: 'string' }, theme: { type: 'string' },
      'allow-dark-theme': { type: 'boolean' }, json: { type: 'boolean' },
    } });
    if (!values.html || !values.spec) throw new Error('--html and --spec are required.');
    const id = values.theme ?? manifest.default_theme;
    if (!Object.hasOwn(manifest.themes, id)) throw new Error(`Unknown theme: ${id}`);
    const violations = lintComposition(readFileSync(values.html, 'utf8'), readFileSync(values.spec, 'utf8'),
      manifest.themes[id], values['allow-dark-theme'], { baseDir: dirname(resolve(values.html)) });
    if (values.json) console.log(JSON.stringify({ ok: !violations.length, violations }));
    else if (!violations.length) console.log('Composition lint: OK');
    else for (const { ruleId, message } of violations) console.error(`${ruleId}: ${message}`);
    return violations.length ? 1 : 0;
  } catch (error) {
    console.error(error.message);
    return 2;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) process.exitCode = main();
