#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

const manifest = JSON.parse(readFileSync(new URL('../assets/styles/themes.json', import.meta.url), 'utf8'));
const voidTags = new Set('area base br col embed hr img input link meta param source track wbr'.split(' '));
const htmlTokens = /<!--[^]*?(?:-->|$)|<![^>]*>|<(script|style|title|textarea)(?=[\s>])(?:"[^"]*"|'[^']*'|[^'"<>])*?>[^]*?<\/\1\s*>|<\/?[a-z][\w:-]*(?:"[^"]*"|'[^']*'|[^'"<>])*?>|[^<]+|</gi;
const attrsPattern = /([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
const cssComments = /\/\*[^]*?\*\//g;
const scriptTokens = /"(?:\\[^]|[^"\\])*"|'(?:\\[^]|[^'\\])*'|`(?:\\[^]|[^`\\])*`|\/\*[^]*?\*\/|\/\/[^\r\n]*/g;
const stripJsComments = text => text.replace(scriptTokens, match => match.startsWith('/') ? ' ' : match);
const attributes = opening => [...opening.matchAll(attrsPattern)].map(
  ([, key, double, single, bare]) => [key.toLowerCase(), decodeEntities(double ?? single ?? bare ?? '')],
);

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
const vendoredCopyRoots = [
  resolve(skillRoot, 'assets/styles'),
  resolve(skillRoot, 'lib/katex'),
  resolve(skillRoot, 'node_modules/katex/dist'),
  resolve(skillRoot, 'node_modules/three/build'),
  resolve(skillRoot, 'node_modules/animejs'),
];
let cachedVendorDigests = null;
function vendorDigests() {
  if (cachedVendorDigests) return cachedVendorDigests;
  cachedVendorDigests = new Set();
  const walk = dir => {
    if (!existsSync(dir)) return;
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const p = join(dir, entry.name);
      if (entry.isDirectory()) walk(p);
      else if (entry.isFile() && /\.(?:m?js|css)$/i.test(entry.name)) {
        cachedVendorDigests.add(createHash('sha256').update(readFileSync(p)).digest('hex'));
      }
    }
  };
  for (const root of vendoredCopyRoots) walk(root);
  return cachedVendorDigests;
}
const isVendoredPath = fullPath => vendoredDirs.some(dir => fullPath === dir || fullPath.startsWith(`${dir}/`));
const isVendoredBuffer = bytes => vendorDigests().has(createHash('sha256').update(bytes).digest('hex'));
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
      const text = decodeEntities(part);
      source.push(text);
      if (stack.length) {
        stack.at(-1).text += text;
        stack.at(-1).content.push(text);
      }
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
    const entries = attributes(opening.slice(tagMatch[0].length, -1));
    const attrs = Object.fromEntries([...entries].reverse()); // HTML keeps the first duplicate attribute.
    for (const [key, value] of entries) {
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
    // Match the common implied end tags that change list membership and replica scope.
    const list = /^(?:ul|ol|menu)$/;
    if (tag === 'li') {
      const previous = stack.findLastIndex(node => node.tag === 'li');
      if (previous > stack.findLastIndex(node => list.test(node.tag))) stack.length = previous;
    }
    if (/^(?:address|article|aside|blockquote|details|dialog|div|dl|fieldset|figcaption|figure|footer|form|h[1-6]|header|hgroup|hr|li|main|menu|nav|ol|p|pre|search|section|table|ul)$/.test(tag)) {
      const previous = stack.findLastIndex(node => /^(?:p|button|table|td|th)$/.test(node.tag));
      if (stack[previous]?.tag === 'p') stack.length = previous;
    }
    const parent = stack.at(-1);
    const node = { tag, attrs, parent, classes: (attrs.class ?? '').split(/\s+/), text: '', content: [] };
    nodes.push(node);
    if (parent) parent.content.push(node);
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
        const bytes = readFileSync(fullPath);
        const raw = bytes.toString('utf8');
        const clean = kind === 'js' ? stripJsComments(raw) : raw.replace(cssComments, ' ');
        const dir = dirname(fullPath);
        externalQueue.push(...(kind === 'js' ? extractJsLocalImports(clean, dir) : extractCssLocalImports(clean, dir)));
        if (isVendoredBuffer(bytes)) continue;
        (kind === 'js' ? scripts : css).push(clean);
        source.push(clean);
        netSource.push(clean);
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
const disallowedFontFamily = /(?:^|[\s,'",])(?:georgia|times(?:\s+new\s+roman)?|garamond|palatino|cambria|didot|bodoni|mincho|yu\s*mincho|hiragino\s+mincho|noto\s+serif|source\s+han\s+serif|dejavu\s+serif|liberation\s+serif|ipa(?:ex|p)?mincho|ui-serif|arial|helvetica|jetbrains\s+mono|fira\s+code|consolas|courier(?:\s+new)?|menlo|monaco|sf\s+mono|source\s+code\s+pro|dejavu\s+sans\s+mono)(?=$|[\s,'",;])|明朝|(?<![\w-])serif(?![\w-])/i;
const monoFamily = /(?<![\w-])(?:ui-monospace|monospace|noto\s+sans\s+mono)(?![\w-])/i;
const codeTag = /^(?:pre|code|kbd|samp)$/i;
const uiReplicaAttr = 'data-ui-replica';
const zoomAttr = 'data-camera-zoom';
const declaresReplica = node => Object.hasOwn(node.attrs, uiReplicaAttr);
const isReplica = node => declaresReplica(node) && !isStageBackgroundNode(node);
const isUiCode = node => codeTag.test(node.tag) || node.classes.includes('vs-ui-code') || Object.hasOwn(node.attrs, 'data-ui-code');

function replicaAncestor(node) {
  for (let cursor = node; cursor; cursor = cursor.parent) if (isReplica(cursor)) return cursor;
  return null;
}

const cssNumber = String.raw`(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?`;
const decimalNumber = new RegExp(`^\\+?${cssNumber}$`, 'i');

function declaredZoom(value) {
  const raw = value?.trim();
  const num = decimalNumber.test(raw) ? Number(raw) : NaN;
  return Number.isFinite(num) && 1 < num && num <= 4 ? num : 1;
}

function replicaZoom(node) {
  for (; node; node = node.parent) {
    if (isReplica(node) && Object.hasOwn(node.attrs, zoomAttr)) return declaredZoom(node.attrs[zoomAttr]);
  }
  return 1;
}

// Only simple descendant/child selectors can lower the floor. In particular, a sibling
// combinator or a selector-list pseudo-class must not move the styled text outside the replica.
function replicaSelector(selector) {
  const tokens = selector.match(/\[[\w-]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[\w.-]+))?\]|[.#][\w-]+|[a-z][\w-]*|\*|\s*>\s*|\s+/gi) ?? [];
  if (tokens.join('') !== selector || !tokens[0]?.startsWith('[') ||
    selectorAttribute(tokens[0])[0] !== uiReplicaAttr) return null;
  const compounds = [[]];
  for (const token of tokens) {
    if (/^[\s>]/.test(token)) {
      if (!compounds.at(-1).length) return null;
      compounds.push([]);
    } else {
      compounds.at(-1).push(token);
    }
  }
  if (!compounds.at(-1).length) return null;
  return { root: compounds[0], target: compounds.at(-1) };
}

function selectorAttribute(token) {
  const [name, exact] = token.slice(1, -1).split(/\s*=\s*/, 2);
  return [name.toLowerCase(), exact?.replace(/^['"]|['"]$/g, '')];
}

function selectorZoom(scope, replicas) {
  if (!scope) return 1;
  const matching = replicas.filter(node => scope.root.every(atom => {
    if (atom.startsWith('.')) return node.classes.includes(atom.slice(1));
    if (atom.startsWith('#')) return node.attrs.id === atom.slice(1);
    if (!atom.startsWith('[')) return false;
    const [name, value] = selectorAttribute(atom);
    return Object.hasOwn(node.attrs, name) && (value === undefined || node.attrs[name] === value);
  }));
  const zooms = matching.map(replicaZoom);
  if (zooms.length) return Math.min(...zooms);
  const exactZoom = scope.root.filter(atom => atom.startsWith('[')).map(selectorAttribute)
    .find(([name, value]) => name === zoomAttr && value !== undefined);
  return declaredZoom(exactZoom?.[1]);
}

function isUiCodeSelector(scope) {
  if (!scope) return false;
  const [first] = scope.target;
  return codeTag.test(first) || scope.target.some(atom => atom === '.vs-ui-code' ||
    (atom.startsWith('[') && selectorAttribute(atom)[0] === 'data-ui-code'));
}

const heavyWeight = value => decimalNumber.test(value) && Number(value) >= 800;
const canvasFontAssign = /\.font\s*=\s*([^;\r\n}]+)/g;
const jsStringLiteral = /'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"|`((?:\\.|[^`\\])*)`/g;

function hasExemptAncestor(node, idPattern, classPattern = idPattern) {
  for (let cur = node; cur; cur = cur.parent) {
    if (idPattern && idPattern.test(cur.attrs.id ?? '')) return true;
    if (cur.classes.some(token => classPattern.test(token))) return true;
  }
  return false;
}

const pxValue = new RegExp(String.raw`(?<![\w./-])(${cssNumber})\s*px\b`, 'gi');
const pxLineHeight = new RegExp(String.raw`\s*\/\s*${cssNumber}\s*px\b`, 'gi');
const pxAttribute = new RegExp(`^(${cssNumber})(?:px)?$`, 'i');
const belowFloor = (px, zoom) => px > 0 && (px < 16 || px * zoom < minReadablePx);

function pxBelowMin(value, zoom = 1) {
  const withoutLineHeight = value.replace(pxLineHeight, '');
  return [...withoutLineHeight.matchAll(pxValue)].some(([, raw]) => belowFloor(Number(raw), zoom));
}

function fontShorthandHasHeavyWeight(value) {
  const [size] = value.matchAll(pxValue);
  return size !== undefined && value.slice(0, size.index).trim().split(/\s+/).some(heavyWeight);
}

const badFont = (value, allowMono = false) => disallowedFontFamily.test(value) || (!allowMono && monoFamily.test(value));

function typographyViolations(styles, inline, nodes, scripts, variables, add) {
  let tooSmall = false;
  let badVoice = false;

  const checkDecls = (decls, exemptSmall, exemptVoice, zoom, allowMono) => {
    for (const [prop, raw] of decls) {
      const value = substituteVariables(raw, variables);
      if (!exemptSmall && (prop === 'font-size' || prop === 'font') && pxBelowMin(value, zoom)) {
        tooSmall = true;
      }
      if (!exemptVoice) {
        if ((prop === 'font-family' || prop === 'font') && badFont(value, allowMono)) badVoice = true;
        if (prop === 'font-weight' && heavyWeight(value.trim())) badVoice = true;
        if (prop === 'font' && fontShorthandHasHeavyWeight(value)) badVoice = true;
      }
    }
  };

  const replicas = nodes.filter(isReplica);
  for (const [selectors, decls] of styles) for (const selector of selectors) {
    const scope = replicaSelector(selector);
    checkDecls(decls, smallTextExemptSelector.test(selector), katexSelector.test(selector),
      selectorZoom(scope, replicas), isUiCodeSelector(scope));
  }

  const smallIdPattern = /^(?:credit|attribution|source-credit|sr-only)$/i;
  const smallClassPattern = /^(?:credit|attribution|source-credit|sr-only|katex[\w-]*)$/i;
  const katexClassPattern = /^katex[\w-]*$/i;
  for (const node of nodes) {
    const exemptSmall = hasExemptAncestor(node, smallIdPattern, smallClassPattern);
    const exemptVoice = hasExemptAncestor(node, null, katexClassPattern);
    const zoom = replicaZoom(node);
    const allowMono = isUiCode(node) && replicaAncestor(node) !== null;
    checkDecls(inline.get(node) ?? [], exemptSmall, exemptVoice, zoom, allowMono);
    if (!exemptSmall && node.attrs['font-size']) {
      const val = substituteVariables(node.attrs['font-size'], variables).trim();
      if (belowFloor(Number(val.match(pxAttribute)?.[1]), zoom)) tooSmall = true;
    }
    if (!exemptVoice) {
      if (node.attrs['font-family'] && badFont(substituteVariables(node.attrs['font-family'], variables), allowMono)) {
        badVoice = true;
      }
      if (node.attrs['font-weight'] && heavyWeight(substituteVariables(node.attrs['font-weight'], variables).trim())) {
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
        if (badFont(spec) || fontShorthandHasHeavyWeight(spec)) badVoice = true;
      }
    }
  }

  if (tooSmall) {
    add('min-readable-size', 'Use at least 24px for stage text; bounded UI with declared zoom needs at least 16px raw and 24px effective.');
  }
  if (badVoice) {
    add('one-voice-typography', 'Use the shared sans-serif voice below weight 800; mono is reserved for code-like targets in bounded UI replicas.');
  }
}

const hasClass = (node, pattern) => node.classes.some(token => pattern.test(token));
const textBlockTag = /^(?:p|span|label|figcaption|blockquote|pre|text|h[1-6])$/;
const codeBlockTag = /^(?:pre|code)$/;
const phrasingTag = /^(?:a|b|br|em|i|kbd|label|mark|q|s|samp|small|span|strong|sub|sup|time|u|var|wbr)$/;

function flowText(node, includeCode, includeBlocks) {
  return node.content.map(part => {
    if (typeof part === 'string') return part;
    if (part.tag === 'br') return '\n';
    if (codeBlockTag.test(part.tag) && !includeCode) return ' ';
    return includeBlocks || phrasingTag.test(part.tag) ? flowText(part, includeCode, includeBlocks) : ' ';
  }).join('');
}

function hasSlideGrammar(nodes, styles, dark) {
  const layoutClass = /^(?:math-card|kpi-grid|card-grid)$/i;
  if (styles.some(([selectors]) => selectors.some(selector =>
    /\.(?:math-card|kpi-grid|card-grid)(?![\w-])/i.test(selector) ||
    (/\.nav-pills(?![\w-])/i.test(selector) && !replicaSelector(selector))))) return true;
  let outsideBoxes = 0;
  for (const node of nodes) {
    if ((declaresReplica(node) && isStageBackgroundNode(node)) || hasClass(node, layoutClass) ||
      (node.tag === 'header' && node.attrs.id === 'hud')) return true;
    const inReplica = replicaAncestor(node) !== null;
    const list = /^(?:ul|ol|menu)$/.test(node.tag);
    if (inReplica) {
      if (list && node.content.filter(child => child.tag === 'li').length > 6) return true;
    } else {
      if (list || node.tag === 'nav' || hasClass(node, /^nav-pills$/i)) return true;
      if (hasClass(node, /^(?:card|box)$/i) && (++outsideBoxes > 1 || (dark && hasClass(node, /^card$/i)))) return true;
    }
    const code = inReplica && codeBlockTag.test(node.tag);
    const text = inReplica ? flowText(node, code, code || textBlockTag.test(node.tag)) :
      textBlockTag.test(node.tag) ? node.text : node.directText;
    if ([...(code ? text.trim() : text.trim().replace(/\s+/g, ' '))].length > (code ? 180 : 120)) return true;
  }
  return false;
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

  if (hasSlideGrammar(nodes, styles, theme.opt_in_only || declaredDark)) {
    add('video-grammar-no-slides', 'No slide grids or HUD; menus and multiple cards need a bounded UI replica (lists max 6 items). Keep text blocks short.');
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
