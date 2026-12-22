options => {
  const {sourceDocument = null, sourceStylesheets = {}, textGroups = {}} = options || {};
  const visual = window.visualViewport;
  const view = {width: Math.round(visual?.width || innerWidth), height: Math.round(visual?.height || innerHeight),
                left: visual?.offsetLeft || 0, top: visual?.offsetTop || 0};
  const selector = el => {
    if (el === document.body) return 'body';
    if (el.id) return '#' + CSS.escape(el.id);
    const parts = [];
    for (let n = el; n && n !== document.body; n = n.parentElement) {
      const siblings = [...n.parentElement.children].filter(s => s.tagName === n.tagName);
      parts.unshift(n.tagName.toLowerCase() + ':nth-of-type(' + (siblings.indexOf(n) + 1) + ')');
    }
    return 'body > ' + parts.join(' > ');
  };
  const counts = new Map();
  const rules = [], cssWarnings = [];
  const walkRules = (list, sheet, conditions = []) => {
    for (const rule of list) {
      if (rule instanceof CSSMediaRule) {
        if (matchMedia(rule.conditionText).matches) walkRules(rule.cssRules, sheet, [...conditions, rule.conditionText]);
      } else if (rule instanceof CSSSupportsRule) {
        if (CSS.supports(rule.conditionText)) walkRules(rule.cssRules, sheet, [...conditions, '@supports ' + rule.conditionText]);
      } else if (rule instanceof CSSStyleRule) {
        const properties = [...rule.style].filter(p => /^(width|height|min-|max-|padding|margin|overflow|white-space|word-break|overflow-wrap|box-sizing|display|position|top|bottom|left|right|z-index|transform|flex|font-size|grid-template-columns)/.test(p));
        const declarations = properties.map(p => p + ': ' + rule.style.getPropertyValue(p) + (rule.style.getPropertyPriority(p) ? ' !important' : '') + ';').join(' ');
        if (declarations) rules.push({selector: rule.selectorText, declarations, stylesheet: sheet, conditions});
      } else if (rule.cssRules) {
        cssWarnings.push('Skipped conditional/layer group: ' + rule.constructor.name);
      }
    }
  };
  for (const sheet of document.styleSheets) {
    if (sheet.disabled || (sheet.media.mediaText && !matchMedia(sheet.media.mediaText).matches)) continue;
    try { walkRules(sheet.cssRules, sheet.href ?
      (sourceStylesheets[new URL(sheet.href).pathname] || new URL(sheet.href).pathname.split('/').pop()) : (sourceDocument || 'inline')); }
    catch (error) { cssWarnings.push('Unreadable stylesheet: ' + (sheet.href || 'inline')); }
  }
  const cssEvidenceCache = new WeakMap();
  const cssEvidence = el => {
    if (cssEvidenceCache.has(el)) return cssEvidenceCache.get(el);
    const computed = getComputedStyle(el);
    const computed_style = Object.fromEntries(['width', 'height', 'min-width', 'max-width', 'box-sizing', 'white-space',
      'overflow-x', 'overflow-y', 'position', 'top', 'bottom', 'left', 'right', 'z-index'].map(k => [k, computed.getPropertyValue(k)]));
    const matched_rules = rules.filter(rule => { try { return el.matches(rule.selector); } catch { return false; } }).slice(-8);
    if (el.getAttribute('style')) matched_rules.push({selector: 'element.style', declarations: el.getAttribute('style'), conditions: []});
    const result = {computed_style, matched_rules};
    cssEvidenceCache.set(el, result);
    return result;
  };
  for (const el of document.querySelectorAll('[id]')) counts.set(el.id, (counts.get(el.id) || 0) + 1);
  const grouped = new Map();
  for (const [group, query] of Object.entries(textGroups)) {
    for (const el of document.querySelectorAll(query)) grouped.set(el, [...(grouped.get(el) || []), group]);
  }
  const elements = [...new Set([...document.querySelectorAll('[id], [data-testid], button, a, input, select, textarea, h1, h2, h3, p, label, [role="button"], [onclick]'), ...grouped.keys()])];
  const nodes = [];
  for (const el of elements) {
    const style = getComputedStyle(el), r = el.getBoundingClientRect();
    if (!el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) || !r.width || !r.height) continue;
    const path = selector(el), unique = el.id && counts.get(el.id) === 1;
    const clickable = el.matches('button, a[href], input, select, textarea, [role=button], [onclick]') && !el.disabled;
    const centerX = r.x + r.width / 2, centerY = r.y + r.height / 2;
    const inViewport = centerX >= view.left && centerY >= view.top &&
      centerX < view.left + view.width && centerY < view.top + view.height;
    const hit = clickable && inViewport ? document.elementFromPoint(centerX, centerY) : null;
    const blocked = clickable && inViewport && (!hit || (hit !== el && !el.contains(hit)));
    const clipsX = ['hidden', 'clip'].includes(style.overflowX);
    const clipsY = ['hidden', 'clip'].includes(style.overflowY);
    const text = (el.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 500);
    // Leaf text only: containers with child layouts need a richer clipping model.
    const clipped = !!text && el.children.length === 0 &&
      ((clipsX && el.scrollWidth > el.clientWidth + 1) || (clipsY && el.scrollHeight > el.clientHeight + 1));
    const ancestor_evidence = [];
    for (let parent = el.parentElement; parent && ancestor_evidence.length < 5; parent = parent.parentElement) {
      const box = parent.getBoundingClientRect();
      ancestor_evidence.push({selector: selector(parent),
        rect: {x: box.x-view.left, y: box.y-view.top, width: box.width, height: box.height},
        ...cssEvidence(parent)});
      if (parent === document.body) break;
    }
    const range = document.createRange();
    if (grouped.has(el)) range.selectNodeContents(el);
    nodes.push({key: unique ? el.id : path, match: unique ? 'id' : 'structural-path', dom_id: el.id,
      classes: [...el.classList], selector: path, type: el.tagName, text,
      rect: {x: r.x-view.left, y: r.y-view.top, width: r.width, height: r.height}, visible: true,
      clickable, text_clipped: clipped, occluded: blocked, occlusion_observed: clickable && inViewport,
      ...(grouped.has(el) ? {text_groups:grouped.get(el), text_rects:[...range.getClientRects()].map(box =>
        ({x:box.x-view.left,y:box.y-view.top,width:box.width,height:box.height}))} : {}),
      occluder: blocked && hit ? selector(hit) : null,
      ...cssEvidence(el), ancestor_evidence,
      occluder_evidence: blocked && hit ? {selector: selector(hit), ...cssEvidence(hit)} : null,
      metrics: {scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
        scrollHeight: el.scrollHeight, clientHeight: el.clientHeight,
        overflowX: style.overflowX, overflowY: style.overflowY, textOverflow: style.textOverflow}});
  }
  return {nodes, css_warnings: [...new Set(cssWarnings)], document_width: document.documentElement.scrollWidth,
    viewport: {width: view.width, height: view.height}, layout_viewport: {width:innerWidth,height:innerHeight},
    visual_viewport: {offset_left:view.left,offset_top:view.top,scale:visual?.scale || 1}, page: location.pathname,
    scroll: {x: scrollX, y: scrollY}};
}
