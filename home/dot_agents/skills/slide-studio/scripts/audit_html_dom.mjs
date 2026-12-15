// Runs in the page: geometry uses unscaled CSS pixels, not raster pixels.
export function auditHtmlDom({ width, height }) {
  const failures = [];
  const warnings = [];
  const fontTargets = [];
  const slides = [...document.querySelectorAll('.slide')];
  const clips = new Set(['hidden', 'clip', 'auto', 'scroll']);
  const creamColors = [[244, 241, 234], [245, 245, 220], [250, 240, 230], [250, 235, 215], [255, 248, 225]];
  const colors = new Map();
  const pixel = document.createElement('canvas');
  pixel.width = pixel.height = 1;
  const pixelContext = pixel.getContext('2d', { willReadFrequently: true });
  const rgba = color => {
    if (!colors.has(color)) {
      pixelContext.clearRect(0, 0, 1, 1);
      pixelContext.fillStyle = 'transparent';
      pixelContext.fillStyle = color;
      pixelContext.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = pixelContext.getImageData(0, 0, 1, 1).data;
      colors.set(color, [r, g, b, a / 255]);
    }
    return colors.get(color);
  };
  const luminance = color => color.slice(0, 3).reduce((sum, channel, index) => {
    const value = channel / 255;
    return sum + [0.2126, 0.7152, 0.0722][index] *
      (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
  }, 0);
  function background(el) {
    let color = [0, 0, 0];
    let remaining = 1;
    for (let ancestor = el; ancestor && remaining > 0; ancestor = ancestor.parentElement) {
      const [r, g, b, alpha] = rgba(getComputedStyle(ancestor).backgroundColor);
      color = color.map((value, i) => value + remaining * alpha * [r, g, b][i]);
      remaining *= 1 - alpha;
    }
    return color.map(value => value + remaining * 255);
  }
  const describe = el => `${el.localName}${el.id ? `#${el.id}` : ''}${[...el.classList].map(cls => `.${cls}`).join('')}`;
  const selector = el => {
    const parts = [];
    for (let node = el; node.parentElement; node = node.parentElement) {
      parts.unshift(`:nth-child(${[...node.parentElement.children].indexOf(node) + 1})`);
    }
    return `:root > ${parts.join(' > ')}`;
  };
  const outside = (rect, bounds, x = true, y = true) =>
    (x && (rect.left < bounds.left - 1 || rect.right > bounds.right + 1)) ||
    (y && (rect.top < bounds.top - 1 || rect.bottom > bounds.bottom + 1));
  const nonempty = rect => rect.width > 0 && rect.height > 0;
  const directText = el => [...el.childNodes].filter(node => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
  const range = document.createRange();
  const textRects = nodes => nodes.flatMap(node => {
    range.selectNodeContents(node);
    return [...range.getClientRects()].filter(nonempty);
  });
  const visible = (el, style) => style.display === 'contents'
    ? style.visibility === 'visible' && !el.parentElement?.closest('[hidden]')
    : el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  const hasEmoji = text => /\p{Emoji_Presentation}(?!\uFE0E)|\p{Extended_Pictographic}\uFE0F|[0-9#*]\uFE0F?\u20E3/u.test(text) ||
    /(?=[^©®™↔↕↖↗↘↙↩↪])(?=\p{Emoji})\p{Extended_Pictographic}(?!\uFE0E)/u.test(text);
  const svgGradients = new Set(['linearGradient', 'radialGradient']);

  // CDP counts .notdef as a painted glyph. Compare its raster with the same font's
  // rendering of an unassigned code point instead of treating glyphCount as coverage.
  const glyphCanvas = document.createElement('canvas');
  glyphCanvas.width = 96;
  glyphCanvas.height = 72;
  const glyphContext = glyphCanvas.getContext('2d', { willReadFrequently: true });
  const glyphCache = new Map();
  function missingGlyphs(text, style, lang) {
    const font = `${style.fontStyle} ${style.fontWeight} 48px ${style.fontFamily}`;
    const key = `${font}/${lang}`;
    glyphContext.font = font;
    glyphContext.lang = lang || 'ja';
    const raster = char => {
      glyphContext.clearRect(0, 0, 96, 72);
      glyphContext.fillText(char, 4, 50);
      return glyphContext.getImageData(0, 0, 96, 72).data;
    };
    if (!glyphCache.has(key)) {
      glyphCache.set(key, { baseline: raster('\u{10FFFF}'), width: glyphContext.measureText('\u{10FFFF}').width, missing: new Map() });
    }
    const { baseline, width, missing } = glyphCache.get(key);
    return [...new Set(text)].filter(char => {
      if (!missing.has(char)) {
        missing.set(char, glyphContext.measureText(char).width === width &&
          raster(char).every((value, i) => value === baseline[i]));
      }
      return missing.get(char);
    });
  }

  function auditSvg(svg, fail, pageScale) {
    if (svg.matches('.chart svg[aria-hidden="true"]') || !visible(svg, getComputedStyle(svg))) return;
    const drawing = el => el.closest('svg') === svg && !el.closest('defs, marker') && visible(el, getComputedStyle(el));
    const painted = el => {
      const s = getComputedStyle(el);
      return (s.fill !== 'none' && Number(s.fillOpacity) > 0 && rgba(s.fill)[3] > 0) ||
        (s.stroke !== 'none' && Number(s.strokeOpacity) > 0 && parseFloat(s.strokeWidth) > 0 && rgba(s.stroke)[3] > 0);
    };
    const boxes = [...svg.querySelectorAll('rect')].filter(el => drawing(el) && painted(el)).flatMap(el => {
      const rect = el.getBoundingClientRect();
      return rect.width >= 30 && rect.height >= 22 ? [rect] : [];
    }).sort((a, b) => a.width * a.height - b.width * b.height);
    for (const text of svg.querySelectorAll('text')) {
      if (!drawing(text) || !text.textContent.trim() ||
          !(painted(text) || [...text.querySelectorAll('tspan')].some(span => drawing(span) && painted(span)))) continue;
      const rect = text.getBoundingClientRect();
      if (!nonempty(rect)) continue;
      const ctm = typeof text.getScreenCTM === 'function' ? text.getScreenCTM() : null;
      const scale = ctm ? Math.hypot(ctm.a, ctm.b) / pageScale : 1;
      const size = parseFloat(getComputedStyle(text).fontSize) * scale;
      if (size < 15.5 && !text.closest('[data-role="caption"], [data-role="source"], [data-role="note"]')) {
        fail('svg-small-text', text, `SVG text renders at ${size.toFixed(1)}px; use at least 15.5px`);
      }
      const x = (rect.left + rect.right) / 2;
      const y = (rect.top + rect.bottom) / 2;
      const box = boxes.find(candidate => x >= candidate.left && x <= candidate.right && y >= candidate.top && y <= candidate.bottom);
      if (box && (rect.left < box.left - 6 || rect.right > box.right + 6 ||
                  rect.top < box.top - 5 || rect.bottom > box.bottom + 5)) {
        fail('svg-box-overflow', text, 'SVG text exceeds the smallest enclosing rect by more than 6px horizontally or 5px vertically');
      }
    }
    const markerSpan = (computedValue, attrValue, strokeWidth) => {
      const value = computedValue && computedValue !== 'none' ? computedValue : attrValue;
      if (!value || value === 'none') return 0;
      const match = /url\(\s*["']?#([^"')]+)["']?\s*\)/u.exec(value);
      if (!match) return 0;
      const marker = svg.querySelector(`marker[id="${CSS.escape(match[1])}"]`) || document.getElementById(match[1]);
      if (!marker || marker.localName !== 'marker') return 0;
      const rawWidth = parseFloat(marker.getAttribute('markerWidth') || '3');
      if (!Number.isFinite(rawWidth) || rawWidth <= 0) return 0;
      const units = marker.getAttribute('markerUnits') || 'strokeWidth';
      let effectiveWidth = rawWidth;
      const vbAttr = marker.getAttribute('viewBox');
      if (vbAttr) {
        const vb = vbAttr.trim().split(/[\s,]+/u).map(Number);
        if (vb.length === 4 && vb[2] > 0) {
          let shapeWidth = 0;
          for (const child of marker.querySelectorAll('path, polygon, polyline, rect, circle, ellipse, line')) {
            if (typeof child.getBBox === 'function') {
              try {
                const bb = child.getBBox();
                if (bb.width > shapeWidth) shapeWidth = bb.width;
              } catch {}
            }
          }
          if (shapeWidth > 0 && shapeWidth < vb[2]) {
            effectiveWidth = rawWidth * (shapeWidth / vb[2]);
          }
        }
      }
      return units === 'userSpaceOnUse' ? effectiveWidth : effectiveWidth * (strokeWidth || 1);
    };
    for (const geom of svg.querySelectorAll('line, path, polyline')) {
      if (!drawing(geom) || !painted(geom) || typeof geom.getTotalLength !== 'function') continue;
      const style = getComputedStyle(geom);
      const sw = parseFloat(style.strokeWidth) || 1;
      const mStart = markerSpan(style.markerStart, geom.getAttribute('marker-start'), sw);
      const mEnd = markerSpan(style.markerEnd, geom.getAttribute('marker-end'), sw);
      const totalMarker = mStart + mEnd;
      if (totalMarker <= 0) continue;
      const length = geom.getTotalLength();
      if (length < totalMarker + Math.max(sw * 2, 4)) {
        fail('svg-cramped-marker', geom, `SVG connector length ${length.toFixed(1)} is too short for marker span ${totalMarker.toFixed(1)}`);
      }
    }
  }

  if (!slides.length) failures.push({ code: 'no-slides', detail: 'No .slide elements found' });
  for (const [index, slide] of slides.entries()) {
    const slideId = slide.id || null;
    const fail = (code, el, detail) => failures.push({ code, slide: index + 1, slideId, target: describe(el), detail });
    const bounds = slide.getBoundingClientRect();
    const pageScale = bounds.width / width || 1;
    for (const svg of slide.querySelectorAll('svg')) auditSvg(svg, fail, pageScale);
    for (const bar of slide.querySelectorAll('.slide-tabbar')) {
      if (!visible(bar, getComputedStyle(bar))) continue;
      const tabs = [...bar.querySelectorAll(':scope > .slide-tab')].filter(tab => visible(tab, getComputedStyle(tab)));
      const firstTop = tabs[0]?.getBoundingClientRect().top;
      const wraps = tabs.some(tab => {
        range.selectNodeContents(tab);
        const lines = [...range.getClientRects()].filter(nonempty);
        return tab.getBoundingClientRect().top > firstTop + 1 || lines.some(line => line.top > lines[0].top + 2);
      });
      if (wraps) fail('tabbar-wrap', bar, 'Keep the section tabs and their labels on one row');
    }
    if (Math.abs(bounds.width - width) > 1 || Math.abs(bounds.height - height) > 1) {
      fail('slide-size', slide, `Expected ${width}×${height}px, got ${bounds.width}×${bounds.height}px`);
    }
    const slideColor = background(slide);
    if (luminance(slideColor) < 0.75) fail('dark-background', slide, `Slide background RGB: ${slideColor.map(Math.round).join(', ')}`);
    if (creamColors.some(cream => cream.every((channel, i) => Math.abs(channel - slideColor[i]) <= 4))) {
      fail('cream-background', slide, `Slide background RGB: ${slideColor.map(Math.round).join(', ')}`);
    }
    const headingSelector = 'h1, h2, h3, h4, h5, h6, [role="heading"]';
    const heading = slide.querySelector(headingSelector)?.getBoundingClientRect();
    const entries = [];
    for (const el of [slide, ...slide.querySelectorAll('*')]) {
      if (svgGradients.has(el.localName)) fail('gradient', el, 'SVG gradient');
      const style = getComputedStyle(el);
      if (!visible(el, style)) continue;
      const rect = el.getBoundingClientRect();
      const nodes = directText(el);
      const text = nodes.map(node => node.textContent).join('');
      const isHeading = el.matches(headingSelector);
      const ornament = Boolean(el.closest('[aria-hidden="true"], [data-decoration]'));
      const painted = rgba(style.backgroundColor)[3] > 0;
      const shortTitleLine = (w, h) => w >= 16 && w <= bounds.width * 0.35 && h >= 1 && h <= 10 && w > h * 5;
      const sideBar = (w, h) => w >= 1 && w <= 14 && h >= 40 && h > w * 5;
      const drawing = [['element', style], ...['::before', '::after'].map(pseudo => [pseudo, getComputedStyle(el, pseudo)])];
      for (const [part, drawn] of drawing) {
        if (part !== 'element' && (drawn.content === 'none' || drawn.content === 'normal')) continue;
        if (drawn.backdropFilter !== 'none') fail('backdrop-filter', el, part);
        if (drawn.boxShadow !== 'none') fail('box-shadow', el, part);
        if (drawn.filter !== 'none') fail('filter', el, part);
        if (/gradient\(/iu.test(drawn.backgroundImage)) fail('gradient', el, part);
        if (hasEmoji(part === 'element' ? text : drawn.content)) fail('emoji', el, 'Use a labeled graphic, not an emoji icon');
        if (part !== 'element' && rgba(drawn.backgroundColor)[3] > 0) {
          const w = parseFloat(drawn.width);
          const h = parseFloat(drawn.height);
          if (isHeading && part === '::after' && shortTitleLine(w, h)) fail('title-decoration', el, part);
          if (sideBar(w, h)) fail('side-decoration', el, part);
        }
      }
      if (isHeading && (style.textDecorationLine.includes('underline') || parseFloat(style.borderBottomWidth) > 0)) {
        fail('title-decoration', el, 'Title underline');
      }
      if ((ornament || el.matches('div, hr, span')) && !el.textContent.trim()) {
        if ((painted || el.matches('hr')) && heading && shortTitleLine(rect.width, rect.height) &&
            rect.top >= heading.bottom - 1 && rect.top <= heading.bottom + 40) {
          fail('title-decoration', el, 'Short line directly below the title');
        }
        if (painted && sideBar(rect.width, rect.height)) fail('side-decoration', el, 'Narrow vertical color strip');
      }
      const borderLeft = parseFloat(style.borderLeftWidth);
      const borderRight = parseFloat(style.borderRightWidth);
      if ((borderLeft >= 3 && !borderRight && rgba(style.borderLeftColor)[3] > 0) ||
          (borderRight >= 3 && !borderLeft && rgba(style.borderRightColor)[3] > 0)) {
        if (rect.height >= 40) fail('side-decoration', el, 'One-sided vertical border');
      }
      if (ornament) continue;
      if (el.matches('p, li') && el.textContent.trim() && style.textAlign === 'center') {
        fail('centered-body', el, 'Left-align body text and bullets');
      }
      if (el.matches('img') && !el.naturalWidth) fail('image-load', el, 'Image did not load');
      const lang = el.closest('[lang]')?.lang || document.documentElement.lang;
      const script = /^(zh|ko)(-|$)/i.test(lang) ? /[\p{Script=Hiragana}\p{Script=Katakana}]/gu
        : /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/gu;
      const japanese = text.match(script)?.join('');
      const textBoxes = textRects(nodes);
      if (japanese && textBoxes.length) {
        fontTargets.push({ slide: index + 1, slideId, target: describe(el), selector: selector(el), japanese,
          font: style.font || `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`, lang });
        const missing = missingGlyphs(japanese, style, lang);
        if (missing.length) fail('japanese-glyph', el, `Missing glyphs: ${missing.join(' ')}`);
      }
      const media = el.matches('img, svg, canvas, video, iframe, object');
      entries.push({ el, style, rect, textBoxes, content: textBoxes.length > 0 || media });
    }

    for (const entry of entries) {
      const { el, style, rect, textBoxes } = entry;
      // Phase 1 is only a cheap candidate filter; phase 2 checks painted geometry.
      const x = clips.has(style.overflowX) && el.scrollWidth > el.clientWidth + 1;
      const y = clips.has(style.overflowY) && el.scrollHeight > el.clientHeight + 1;
      if (x || y) {
        const left = rect.left + el.clientLeft;
        const top = rect.top + el.clientTop;
        const client = { left, top, right: left + el.clientWidth, bottom: top + el.clientHeight };
        const offender = entries.find(child => el.contains(child.el) && (child === entry ? textBoxes :
          [child.rect, ...child.textBoxes]).some(box => nonempty(box) && outside(box, client, x, y)));
        if (offender) fail('overflow', el, `Clips ${describe(offender.el)} on ${x && y ? 'x and y' : x ? 'x' : 'y'}`);
      }
      if (el !== slide && [rect, ...textBoxes].some(box => nonempty(box) && outside(box, bounds))) {
        fail('outside-slide', el, 'Visible content exceeds the slide by more than 1px');
      }
    }

    const content = entries.filter(entry => entry.content);
    const contentParents = new Set();
    for (const { el } of content) {
      for (let parent = el.parentElement; parent && parent !== slide; parent = parent.parentElement) contentParents.add(parent);
    }
    const boxes = content.flatMap(({ el, rect, textBoxes }) => {
      const rects = !contentParents.has(el) && nonempty(rect) ? [rect, ...textBoxes] : textBoxes;
      if (rects.some(box => box.bottom > bounds.bottom - 47)) fail('footer-safety-band', el, 'Keep the last 48px clear');
      return rects.map(box => ({ el, box }));
    }).sort((a, b) => a.box.top - b.box.top);
    const overlaps = new Set();
    for (const [i, a] of boxes.entries()) {
      for (let j = i + 1; j < boxes.length && boxes[j].box.top < a.box.bottom - 3; j++) {
        const b = boxes[j];
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        if (Math.min(a.box.right, b.box.right) - Math.max(a.box.left, b.box.left) > 3 &&
            Math.min(a.box.bottom, b.box.bottom) - Math.max(a.box.top, b.box.top) > 3) {
          const key = [selector(a.el), selector(b.el)].sort().join('|');
          if (!overlaps.has(key)) fail('overlap', a.el, `Intersects ${describe(b.el)} by more than 3px in both axes`);
          overlaps.add(key);
        }
      }
    }
    const lastContent = boxes.reduce((bottom, { box }) => Math.max(bottom, box.bottom), bounds.top);
    if (!slide.classList.contains('slide-title') && bounds.bottom - lastContent > 0.4 * height) {
      warnings.push({ code: 'large-empty-area', slide: index + 1, slideId, detail: 'More than 40% of the height below content is empty' });
    }
  }
  return JSON.stringify({ failures, warnings, fontTargets, slideCount: slides.length });
}
