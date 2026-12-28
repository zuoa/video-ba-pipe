/**
 * 行人 ReID 页面优化（Issue #9）—— 真实组件 SSR 渲染与多视口 CSS 级联回归测试
 *
 * 覆盖：
 *  1. 主题令牌（appTheme.components.Alert / appPalette）与源码集成落点校验
 *  2. 真实挂载 React + Ant Design ConfigProvider(appTheme) + StyleProvider(cssinjs) SSR 渲染：
 *     - 四类语义态 Alert（仅标题 / 长无空格描述 / 带操作按钮 / closable）
 *     - /reid-models 模型卡片任务 Alert 渲染片段（真实调用 getVisibleImportJobs 覆盖 AC1 / AC2 / AC3 / 最新失败）
 *     - 另一处含 Alert 页面（system-settings）的 Alert 形态
 *  3. 提取 @ant-design/cssinjs 运行时 CSS，与 global.css、pages/reid-models/index.css 合并，
 *     按真实浏览器级联规则（:root 变量解析、:where() 零特异性、选择器特异性、@media 视口匹配）
 *     在桌面端（1440px）与窄屏（390px）下计算并断言最终生效样式。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const ReactDOMServer = require('react-dom/server');
const { Alert, Button, Card, ConfigProvider, Descriptions, Input, Select, Space } = require('antd');
const { StyleProvider, createCache, extractStyle } = require('@ant-design/cssinjs');

const srcDir = path.resolve(__dirname, '../src');
const read = (relative) => fs.readFileSync(path.join(srcDir, relative), 'utf8');

const themeSource = read('theme/index.ts');
const globalCss = read('global.css');
const pageCss = read('pages/reid-models/index.css');
const pageTsx = read('pages/reid-models/index.tsx');
const importJobsSource = read('pages/reid-models/importJobs.ts');
const systemSettingsTsx = read('pages/system-settings/index.tsx');
const licenseCardTsx = read('pages/system-settings/LicenseSettingsCard.tsx');

function loadTsModule(source) {
  const transpiled = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const modExports = {};
  vm.runInNewContext(transpiled, {
    exports: modExports,
    module: { exports: modExports },
  });
  return modExports;
}

// ============================================================================
// 一、基础主题令牌与页面源码集成检查
// ============================================================================
const { appTheme, appPalette } = loadTsModule(themeSource);
const { getVisibleImportJobs } = loadTsModule(importJobsSource);

assert.ok(appTheme?.components?.Alert, 'appTheme.components.Alert 未配置');
assert.equal(typeof getVisibleImportJobs, 'function', 'getVisibleImportJobs 应正常导出');

const alertTokens = appTheme.components.Alert;
const semanticPairs = [
  ['Success', 'success', 'success'],
  ['Info', 'info', 'info'],
  ['Warning', 'warning', 'warning'],
  ['Error', 'danger', 'error'],
];
for (const [suffix, paletteKey] of semanticPairs) {
  assert.equal(alertTokens[`color${suffix}`], appPalette[paletteKey], `Alert.color${suffix} 应引用 appPalette.${paletteKey}`);
  assert.equal(alertTokens[`color${suffix}Bg`], appPalette[`${paletteKey}Soft`], `Alert.color${suffix}Bg 应引用 appPalette.${paletteKey}Soft`);
  assert.equal(alertTokens[`color${suffix}Border`], appPalette[`${paletteKey}Border`], `Alert.color${suffix}Border 应引用 appPalette.${paletteKey}Border`);
  assert.ok(appPalette[`${paletteKey}Border`].startsWith('rgba('), `appPalette.${paletteKey}Border 应为低对比 rgba 语义边框`);
}
assert.equal(alertTokens.colorText, appPalette.ink, 'Alert.colorText 应为 appPalette.ink');
assert.equal(alertTokens.colorTextHeading, appPalette.ink, 'Alert.colorTextHeading 应为 appPalette.ink');
assert.equal(alertTokens.borderRadiusLG, 12, 'Alert.borderRadiusLG 应为 12');

for (const token of ['--app-info-border', '--app-success-border', '--app-warning-border', '--app-danger-border']) {
  assert.ok(new RegExp(`${token}\\s*:`).test(globalCss), `global.css 缺少令牌定义：${token}`);
}

// 页面源码集成与反内联间距校验
assert.match(pageTsx, /import\s*\{[^}]*getVisibleImportJobs[^}]*\}\s*from\s*'\.\/importJobs'/, 'index.tsx 应从 ./importJobs 引入 getVisibleImportJobs');
assert.match(pageTsx, /\{getVisibleImportJobs\(bundle\)\.map\(\(job\)\s*=>/, '模型卡片应使用 getVisibleImportJobs(bundle) 渲染导入任务');
assert.ok(!/\(bundle\.import_jobs\s*\|\|\s*\[\]\)\.map\(/.test(pageTsx), '模型卡片不得再全量遍历 bundle.import_jobs 渲染 Alert');
assert.match(pageTsx, /const activeJobIds = bundles\.flatMap\(\(bundle\) => bundle\.import_jobs \|\| \[\]\)/, '轮询逻辑应继续读取完整 bundle.import_jobs');
assert.match(pageTsx, /bundle\.import_jobs\.some\(\(job\) => ids\.has\(job\.id\) && !isActiveImport\(job\)\)/, '轮询结束判断应继续基于完整 import_jobs');

// 确认 index.tsx 中所有 <Alert> 均无内联 style={{ margin... }}
const alertJsxTags = pageTsx.match(/<Alert\b[\s\S]*?\/>/g) || [];
assert.ok(alertJsxTags.length >= 7, `预期 reid-models/index.tsx 至少包含 7 处 <Alert>，实际找到 ${alertJsxTags.length}`);
for (const tag of alertJsxTags) {
  assert.ok(!/style=\{\{\s*margin/i.test(tag), `发现 <Alert> 仍包含内联 margin 样式：${tag}`);
}
assert.equal(
  alertJsxTags.filter((tag) => tag.includes('className="reid-page__alert"')).length,
  4,
  '页面顶部 4 处 Alert 应统一使用 className="reid-page__alert"',
);
assert.ok(
  alertJsxTags.some((tag) => tag.includes('className="reid-model-card__job-alert"')),
  '任务 Alert 应使用 className="reid-model-card__job-alert"',
);
assert.match(pageTsx, /className="reid-toolbar__search"/, '搜索框应使用 className="reid-toolbar__search"');
assert.match(pageTsx, /className="reid-toolbar__filter"/, '状态筛选应使用 className="reid-toolbar__filter"');
assert.ok(!/style=\{\{\s*width:\s*260\s*\}\}/.test(pageTsx), '搜索框不应再使用内联固定宽度 260');
assert.ok(!/style=\{\{\s*width:\s*152\s*\}\}/.test(pageTsx), '状态筛选不应再使用内联固定宽度 152');
assert.match(
  pageTsx,
  /<Descriptions\s+size="small"\s+column=\{\{\s*xs:\s*1,\s*sm:\s*2\s*\}\}\s+className="reid-model-card__meta">/,
  '模型卡片 Descriptions 应配置响应式 column={{ xs: 1, sm: 2 }}',
);

// 确认 system-settings 页面确实包含多种语义 Alert 形态
assert.match(systemSettingsTsx, /className="system-settings-alert"/, 'system-settings 应包含 system-settings-alert');
assert.match(licenseCardTsx, /type=\{licensed\s*\?\s*'success'\s*:\s*'warning'\}/, 'LicenseSettingsCard 应包含 success/warning Alert');

// ============================================================================
// 二、轻量 HTML DOM 解析器 + 浏览器标准 CSS 级联引擎
// ============================================================================
const VOID_TAGS = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr', 'path', 'circle', 'rect', 'line', 'polygon', 'polyline', 'ellipse']);

function parseHtml(html) {
  const root = { tag: '#root', attrs: {}, classes: [], children: [], parent: null, text: '' };
  const stack = [root];
  const tokenRe = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9:-]+)\s*>|<([a-zA-Z0-9:-]+)((?:\s+[^<>]*?)?)(\/?)\s*>|([^<]+)/g;
  let match;
  while ((match = tokenRe.exec(html)) !== null) {
    if (match[0].startsWith('<!--')) continue;
    if (match[1]) {
      const closing = match[1].toLowerCase();
      for (let i = stack.length - 1; i > 0; i -= 1) {
        if (stack[i].tag === closing) {
          stack.length = i;
          break;
        }
      }
      continue;
    }
    if (match[2]) {
      const tag = match[2].toLowerCase();
      const attrSource = match[3] || '';
      const selfClosing = Boolean(match[4]) || VOID_TAGS.has(tag);
      const attrs = {};
      const attrRe = /([a-zA-Z0-9_:@-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>/]+)))?/g;
      let am;
      while ((am = attrRe.exec(attrSource)) !== null) {
        attrs[am[1].toLowerCase()] = am[2] ?? am[3] ?? am[4] ?? '';
      }
      const classes = (attrs.class || '').trim().split(/\s+/).filter(Boolean);
      const node = { tag, attrs, classes, children: [], parent: stack[stack.length - 1], text: '' };
      stack[stack.length - 1].children.push(node);
      if (!selfClosing) {
        stack.push(node);
      }
      continue;
    }
    if (match[5]) {
      stack[stack.length - 1].text += match[5];
    }
  }
  return root;
}

function getTextContent(node) {
  return (node.text || '') + node.children.map(getTextContent).join('');
}

function queryAll(root, predicate) {
  const result = [];
  const walk = (node) => {
    for (const child of node.children) {
      if (predicate(child)) result.push(child);
      walk(child);
    }
  };
  walk(root);
  return result;
}

function queryByClass(root, className) {
  return queryAll(root, (node) => node.classes.includes(className));
}

function queryByTestId(root, testId) {
  const matches = queryAll(root, (node) => node.attrs['data-testid'] === testId);
  assert.equal(matches.length, 1, `应恰好存在 1 个 data-testid="${testId}" 节点，实际找到 ${matches.length}`);
  return matches[0];
}

// ---------- CSS 解析（含 @media 嵌套与 :root 变量提取） ----------
function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

function splitTopLevel(input, delimiter) {
  const parts = [];
  let depthParen = 0;
  let depthBracket = 0;
  let quote = '';
  let current = '';
  for (let i = 0; i < input.length; i += 1) {
    const ch = input[i];
    if (quote) {
      current += ch;
      if (ch === quote && input[i - 1] !== '\\') quote = '';
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === '(') depthParen += 1;
    else if (ch === ')') depthParen -= 1;
    else if (ch === '[') depthBracket += 1;
    else if (ch === ']') depthBracket -= 1;

    if (ch === delimiter && depthParen === 0 && depthBracket === 0) {
      if (current.trim()) parts.push(current.trim());
      current = '';
    } else {
      current += ch;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

function parseDeclarations(block) {
  const declarations = [];
  for (const item of splitTopLevel(block, ';')) {
    const colon = item.indexOf(':');
    if (colon <= 0) continue;
    const prop = item.slice(0, colon).trim().toLowerCase();
    let rawValue = item.slice(colon + 1).trim();
    let important = false;
    if (/!important\s*$/i.test(rawValue)) {
      important = true;
      rawValue = rawValue.replace(/!important\s*$/i, '').trim();
    }
    declarations.push({ prop, value: rawValue, important });
  }
  return declarations;
}

function parseStylesheet(css, sourceOrderStart = 0) {
  const text = stripComments(css);
  const rules = [];
  const customProps = {};
  let order = sourceOrderStart;

  function parseBlock(str, start, end, mediaConditions) {
    let i = start;
    while (i < end) {
      while (i < end && /\s/.test(str[i])) i += 1;
      if (i >= end) break;

      // 查找下一个 '{' 或 ';'
      let braceIdx = -1;
      let semiIdx = -1;
      let quote = '';
      for (let j = i; j < end; j += 1) {
        const ch = str[j];
        if (quote) {
          if (ch === quote && str[j - 1] !== '\\') quote = '';
          continue;
        }
        if (ch === '"' || ch === "'") {
          quote = ch;
          continue;
        }
        if (ch === '{') {
          braceIdx = j;
          break;
        }
        if (ch === ';') {
          semiIdx = j;
          break;
        }
      }

      if (semiIdx !== -1 && (braceIdx === -1 || semiIdx < braceIdx)) {
        i = semiIdx + 1;
        continue;
      }
      if (braceIdx === -1) break;

      const prelude = str.slice(i, braceIdx).trim();
      // 匹配对应的 '}'
      let depth = 1;
      let k = braceIdx + 1;
      quote = '';
      while (k < end && depth > 0) {
        const ch = str[k];
        if (quote) {
          if (ch === quote && str[k - 1] !== '\\') quote = '';
        } else if (ch === '"' || ch === "'") {
          quote = ch;
        } else if (ch === '{') {
          depth += 1;
        } else if (ch === '}') {
          depth -= 1;
        }
        k += 1;
      }
      const bodyStart = braceIdx + 1;
      const bodyEnd = k - 1;

      if (prelude.startsWith('@media')) {
        const cond = prelude.slice('@media'.length).trim();
        parseBlock(str, bodyStart, bodyEnd, [...mediaConditions, cond]);
      } else if (prelude.startsWith('@')) {
        // 跳过 @keyframes / @font-face / @layer 等非普通选择器块
      } else {
        const decls = parseDeclarations(str.slice(bodyStart, bodyEnd));
        const selectors = splitTopLevel(prelude, ',');
        for (const sel of selectors) {
          if (sel === ':root' && mediaConditions.length === 0) {
            for (const d of decls) {
              if (d.prop.startsWith('--')) customProps[d.prop] = d.value;
            }
          }
          rules.push({
            selector: sel,
            declarations: decls,
            media: mediaConditions,
            order: order++,
          });
        }
      }
      i = k;
    }
  }

  parseBlock(text, 0, text.length, []);
  return { rules, customProps, nextOrder: order };
}

function matchesMediaCondition(condition, viewportWidth) {
  const branches = splitTopLevel(condition, ',');
  return branches.some((branch) => {
    if (/prefers-reduced-motion\s*:\s*reduce/i.test(branch)) return false;
    const parts = branch.split(/\band\b/i).map((p) => p.trim()).filter(Boolean);
    for (const part of parts) {
      const maxMatch = part.match(/^\(\s*max-width\s*:\s*([0-9.]+)px\s*\)$/i);
      if (maxMatch) {
        if (!(viewportWidth <= Number(maxMatch[1]))) return false;
        continue;
      }
      const minMatch = part.match(/^\(\s*min-width\s*:\s*([0-9.]+)px\s*\)$/i);
      if (minMatch) {
        if (!(viewportWidth >= Number(minMatch[1]))) return false;
        continue;
      }
      if (/^(all|screen)$/i.test(part)) continue;
      // 其他未知媒体特征保守返回 false
      return false;
    }
    return true;
  });
}

// ---------- CSS 选择器匹配与特异性计算 ----------
const DYNAMIC_OR_PSEUDO_ELEMENT_RE = /::|:(hover|focus|focus-visible|focus-within|active|visited|disabled|checked|first-child|last-child|nth-child)/i;

function parseCompoundTokens(compound) {
  const tokens = [];
  let i = 0;
  const len = compound.length;
  while (i < len) {
    const ch = compound[i];
    if (ch === '*') {
      tokens.push({ type: 'universal' });
      i += 1;
      continue;
    }
    if (ch === '#' || ch === '.') {
      let j = i + 1;
      while (j < len && /[a-zA-Z0-9_-]/.test(compound[j])) j += 1;
      tokens.push({ type: ch === '#' ? 'id' : 'class', name: compound.slice(i + 1, j) });
      i = j;
      continue;
    }
    if (ch === '[') {
      let j = i + 1;
      let quote = '';
      while (j < len) {
        if (quote) {
          if (compound[j] === quote && compound[j - 1] !== '\\') quote = '';
        } else if (compound[j] === '"' || compound[j] === "'") {
          quote = compound[j];
        } else if (compound[j] === ']') {
          break;
        }
        j += 1;
      }
      tokens.push({ type: 'attr', raw: compound.slice(i + 1, j).trim() });
      i = j + 1;
      continue;
    }
    if (ch === ':') {
      if (compound[i + 1] === ':') {
        return null; // 伪元素不匹配元素本身
      }
      let j = i + 1;
      while (j < len && /[a-zA-Z0-9_-]/.test(compound[j])) j += 1;
      const name = compound.slice(i + 1, j).toLowerCase();
      if (compound[j] === '(') {
        let depth = 1;
        let k = j + 1;
        while (k < len && depth > 0) {
          if (compound[k] === '(') depth += 1;
          else if (compound[k] === ')') depth -= 1;
          k += 1;
        }
        const arg = compound.slice(j + 1, k - 1).trim();
        tokens.push({ type: 'pseudo-fn', name, arg });
        i = k;
        continue;
      }
      tokens.push({ type: 'pseudo', name });
      i = j;
      continue;
    }
    if (/[a-zA-Z]/.test(ch)) {
      let j = i + 1;
      while (j < len && /[a-zA-Z0-9_-]/.test(compound[j])) j += 1;
      tokens.push({ type: 'tag', name: compound.slice(i, j).toLowerCase() });
      i = j;
      continue;
    }
    return null;
  }
  return tokens;
}

function matchAttrToken(node, raw) {
  const m = raw.match(/^([a-zA-Z0-9_:-]+)(?:\s*(\^=|\$=|\*=|\|=|~=|=)\s*(?:"([^"]*)"|'([^']*)'|([^\s]+)))?$/);
  if (!m) return false;
  const name = m[1].toLowerCase();
  const op = m[2];
  const expected = m[3] ?? m[4] ?? m[5] ?? '';
  if (!(name in node.attrs)) return false;
  if (!op) return true;
  const actual = node.attrs[name];
  if (op === '=') return actual === expected;
  if (op === '^=') return actual.startsWith(expected);
  if (op === '$=') return actual.endsWith(expected);
  if (op === '*=') return actual.includes(expected);
  if (op === '~=') return actual.split(/\s+/).includes(expected);
  if (op === '|=') return actual === expected || actual.startsWith(`${expected}-`);
  return false;
}

function addSpec(a, b) {
  return [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
}

function compareSpec(a, b) {
  if (a[0] !== b[0]) return a[0] - b[0];
  if (a[1] !== b[1]) return a[1] - b[1];
  return a[2] - b[2];
}

function maxSpec(list) {
  return list.reduce((best, cur) => (compareSpec(cur, best) > 0 ? cur : best), [0, 0, 0]);
}

function matchCompound(node, compoundStr) {
  if (!node || node.tag === '#root') return null;
  const tokens = parseCompoundTokens(compoundStr);
  if (!tokens || tokens.length === 0) return null;
  let spec = [0, 0, 0];

  for (const tok of tokens) {
    if (tok.type === 'universal') continue;
    if (tok.type === 'tag') {
      if (node.tag !== tok.name) return null;
      spec = addSpec(spec, [0, 0, 1]);
    } else if (tok.type === 'id') {
      if (node.attrs.id !== tok.name) return null;
      spec = addSpec(spec, [1, 0, 0]);
    } else if (tok.type === 'class') {
      if (!node.classes.includes(tok.name)) return null;
      spec = addSpec(spec, [0, 1, 0]);
    } else if (tok.type === 'attr') {
      if (!matchAttrToken(node, tok.raw)) return null;
      spec = addSpec(spec, [0, 1, 0]);
    } else if (tok.type === 'pseudo') {
      if (tok.name === 'root') return null;
      if (tok.name === 'disabled') {
        if (!('disabled' in node.attrs)) return null;
        spec = addSpec(spec, [0, 1, 0]);
      } else {
        // 静态渲染态下不匹配 :hover / :focus / :active 等动态伪类
        return null;
      }
    } else if (tok.type === 'pseudo-fn') {
      const args = splitTopLevel(tok.arg, ',');
      if (tok.name === 'where') {
        const matchedAny = args.some((sub) => matchComplexSelector(node, sub) !== null);
        if (!matchedAny) return null;
        // CSS Selectors Level 4: :where() 始终贡献 0 特异性
      } else if (tok.name === 'is') {
        const matchedSpecs = args.map((sub) => matchComplexSelector(node, sub)).filter(Boolean);
        if (matchedSpecs.length === 0) return null;
        spec = addSpec(spec, maxSpec(matchedSpecs));
      } else if (tok.name === 'not') {
        const matchedAny = args.some((sub) => matchComplexSelector(node, sub) !== null);
        if (matchedAny) return null;
        const argSpecs = args.map((sub) => computeSelectorSpecificity(sub));
        spec = addSpec(spec, maxSpec(argSpecs));
      } else {
        return null;
      }
    }
  }
  return spec;
}

function splitComplexSelector(selector) {
  const parts = [];
  let depthParen = 0;
  let depthBracket = 0;
  let quote = '';
  let current = '';
  let pendingCombinator = null;

  const flush = () => {
    if (current.trim()) {
      parts.push({ combinator: pendingCombinator, compound: current.trim() });
      current = '';
      pendingCombinator = null;
    }
  };

  const trimmed = selector.trim();
  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i];
    if (quote) {
      current += ch;
      if (ch === quote && trimmed[i - 1] !== '\\') quote = '';
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === '(') depthParen += 1;
    else if (ch === ')') depthParen -= 1;
    else if (ch === '[') depthBracket += 1;
    else if (ch === ']') depthBracket -= 1;

    if (depthParen === 0 && depthBracket === 0) {
      if (ch === '>' || ch === '+' || ch === '~') {
        flush();
        pendingCombinator = ch;
        continue;
      }
      if (/\s/.test(ch)) {
        if (current.trim()) {
          flush();
          pendingCombinator = ' ';
        }
        continue;
      }
    }
    current += ch;
  }
  flush();
  return parts;
}

function computeSelectorSpecificity(selector) {
  const parts = splitComplexSelector(selector);
  let total = [0, 0, 0];
  for (const part of parts) {
    const tokens = parseCompoundTokens(part.compound);
    if (!tokens) return [0, 0, 0];
    for (const tok of tokens) {
      if (tok.type === 'id') total = addSpec(total, [1, 0, 0]);
      else if (tok.type === 'class' || tok.type === 'attr' || tok.type === 'pseudo') total = addSpec(total, [0, 1, 0]);
      else if (tok.type === 'tag') total = addSpec(total, [0, 0, 1]);
      else if (tok.type === 'pseudo-fn' && tok.name !== 'where') {
        total = addSpec(total, maxSpec(splitTopLevel(tok.arg, ',').map(computeSelectorSpecificity)));
      }
    }
  }
  return total;
}

function matchComplexSelector(node, selector) {
  if (DYNAMIC_OR_PSEUDO_ELEMENT_RE.test(selector) && !/:not\(/i.test(selector)) {
    return null;
  }
  const parts = splitComplexSelector(selector);
  if (parts.length === 0) return null;

  function matchFrom(targetNode, idx) {
    const compoundSpec = matchCompound(targetNode, parts[idx].compound);
    if (!compoundSpec) return null;
    if (idx === 0) return compoundSpec;

    const comb = parts[idx].combinator;
    if (comb === '>') {
      const parentSpec = matchFrom(targetNode.parent, idx - 1);
      return parentSpec ? addSpec(compoundSpec, parentSpec) : null;
    }
    if (comb === ' ') {
      let ancestor = targetNode.parent;
      while (ancestor && ancestor.tag !== '#root') {
        const ancSpec = matchFrom(ancestor, idx - 1);
        if (ancSpec) return addSpec(compoundSpec, ancSpec);
        ancestor = ancestor.parent;
      }
      return null;
    }
    if (comb === '+' || comb === '~') {
      if (!targetNode.parent) return null;
      const siblings = targetNode.parent.children;
      const pos = siblings.indexOf(targetNode);
      if (comb === '+') {
        if (pos <= 0) return null;
        const prevSpec = matchFrom(siblings[pos - 1], idx - 1);
        return prevSpec ? addSpec(compoundSpec, prevSpec) : null;
      }
      for (let s = pos - 1; s >= 0; s -= 1) {
        const sibSpec = matchFrom(siblings[s], idx - 1);
        if (sibSpec) return addSpec(compoundSpec, sibSpec);
      }
      return null;
    }
    return null;
  }

  return matchFrom(node, parts.length - 1);
}

// ---------- 变量展开、简写展开与颜色归一化 ----------
function resolveVars(value, customProps, depth = 0) {
  if (!value || !value.includes('var(') || depth > 8) return value;
  return value.replace(/var\(\s*(--[a-zA-Z0-9_-]+)\s*(?:,\s*([^)]+))?\)/g, (_, name, fallback) => {
    const resolved = customProps[name];
    if (resolved !== undefined) return resolveVars(resolved, customProps, depth + 1);
    return fallback ? resolveVars(fallback.trim(), customProps, depth + 1) : '';
  });
}

function expandDeclaration(prop, resolvedValue) {
  const expanded = [[prop, resolvedValue]];
  if (prop === 'background') {
    const colorMatch = resolvedValue.match(/(#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|transparent)/);
    if (colorMatch) {
      expanded.push(['background-color', colorMatch[1]]);
    }
  } else if (prop === 'border') {
    if (resolvedValue === '0' || resolvedValue === 'none') {
      expanded.push(['border-width', '0'], ['border-style', 'none']);
    } else {
      const widthMatch = resolvedValue.match(/\b([0-9.]+px|0)\b/);
      const styleMatch = resolvedValue.match(/\b(solid|dashed|dotted|double|none)\b/);
      const colorMatch = resolvedValue.match(/(#[0-9a-fA-F]{3,8}|rgba?\([^)]+\)|transparent)/);
      if (widthMatch) expanded.push(['border-width', widthMatch[1]]);
      if (styleMatch) expanded.push(['border-style', styleMatch[1]]);
      if (colorMatch) expanded.push(['border-color', colorMatch[1]]);
    }
  } else if (prop === 'word-wrap') {
    expanded.push(['overflow-wrap', resolvedValue]);
  }
  return expanded;
}

const INHERITED_PROPS = new Set(['color', 'overflow-wrap', 'word-break', 'line-height', 'font-size', 'font-family']);

function computeStyles(node, rules, customProps, viewportWidth) {
  const activeRules = rules.filter(
    (rule) => rule.media.every((cond) => matchesMediaCondition(cond, viewportWidth)),
  );

  function computeOwn(target) {
    const winners = new Map();
    for (const rule of activeRules) {
      const spec = matchComplexSelector(target, rule.selector);
      if (!spec) continue;
      for (const decl of rule.declarations) {
        const resolved = resolveVars(decl.value, customProps).trim();
        for (const [prop, val] of expandDeclaration(decl.prop, resolved)) {
          const candidate = { value: val, important: decl.important, spec, order: rule.order };
          const current = winners.get(prop);
          if (!current) {
            winners.set(prop, candidate);
            continue;
          }
          if (candidate.important !== current.important) {
            if (candidate.important) winners.set(prop, candidate);
            continue;
          }
          const specCmp = compareSpec(candidate.spec, current.spec);
          if (specCmp > 0 || (specCmp === 0 && candidate.order >= current.order)) {
            winners.set(prop, candidate);
          }
        }
      }
    }
    const result = {};
    for (const [k, v] of winners.entries()) result[k] = v.value;
    return result;
  }

  const chain = [];
  let cur = node;
  while (cur && cur.tag !== '#root') {
    chain.unshift(cur);
    cur = cur.parent;
  }

  const computed = {};
  for (let i = 0; i < chain.length; i += 1) {
    const own = computeOwn(chain[i]);
    if (i < chain.length - 1) {
      for (const [k, v] of Object.entries(own)) {
        if (INHERITED_PROPS.has(k)) computed[k] = v;
      }
    } else {
      Object.assign(computed, own);
    }
  }
  return computed;
}

function normalizeColor(raw) {
  if (!raw) return '';
  const value = raw.trim().toLowerCase();
  const hex6 = value.match(/^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/);
  if (hex6) {
    return `rgba(${parseInt(hex6[1], 16)}, ${parseInt(hex6[2], 16)}, ${parseInt(hex6[3], 16)}, 1)`;
  }
  const hex3 = value.match(/^#([0-9a-f])([0-9a-f])([0-9a-f])$/);
  if (hex3) {
    return `rgba(${parseInt(hex3[1] + hex3[1], 16)}, ${parseInt(hex3[2] + hex3[2], 16)}, ${parseInt(hex3[3] + hex3[3], 16)}, 1)`;
  }
  const rgb = value.match(/^rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)(?:\s*,\s*([0-9.]+))?\s*\)$/);
  if (rgb) {
    const alpha = rgb[4] !== undefined ? Number(rgb[4]) : 1;
    return `rgba(${Number(rgb[1])}, ${Number(rgb[2])}, ${Number(rgb[3])}, ${alpha})`;
  }
  return value;
}

function assertColorEqual(actual, expected, message) {
  assert.equal(
    normalizeColor(actual),
    normalizeColor(expected),
    `${message}（实际: ${actual}，预期: ${expected}）`,
  );
}

// ============================================================================
// 三、真实 SSR 渲染：四类语义态 Alert + /reid-models 卡片 + system-settings 形态
// ============================================================================
const LONG_UNBROKEN_ERROR = 'https://huggingface.co/organization/reid-osnet-x1-0/resolve/main/osnet_x1_0_msmt17_very_long_artifact_filename_without_any_spaces_for_narrow_viewport_wrap_verification_20261228.onnx';

function makeJob(overrides) {
  return {
    id: 1,
    bundle_id: 10,
    artifact_id: null,
    is_default_install: false,
    is_catalog_install: true,
    status: 'completed',
    progress: 100,
    error: null,
    created_at: '2026-12-28T08:00:00Z',
    updated_at: '2026-12-28T08:00:00Z',
    ...overrides,
  };
}

function renderCardJobAlerts(bundle) {
  return getVisibleImportJobs(bundle).map((job) => React.createElement(Alert, {
    key: job.id,
    className: 'reid-model-card__job-alert',
    showIcon: true,
    type: job.status === 'failed' ? 'error' : job.status === 'completed' ? 'success' : 'info',
    message: `下载任务 #${job.id} · ${job.status === 'failed' ? '下载失败' : job.status === 'completed' ? '试运行通过' : `下载中 ${job.progress}%`}`,
    description: job.error || undefined,
  }));
}

// AC1: 历史失败 + 最新成功 -> 仅渲染 1 个 success Alert
const ac1Bundle = {
  validation_status: 'passed',
  validated_at: '2026-12-28T09:05:00Z',
  import_jobs: [
    makeJob({ id: 101, status: 'failed', error: '历史网络超时错误不应再显示', updated_at: '2026-12-28T08:00:00Z' }),
    makeJob({ id: 102, status: 'completed', artifact_id: 501, updated_at: '2026-12-28T09:00:00Z' }),
  ],
};

// AC2a: 进行中任务 + 历史失败 -> 仅渲染 info Alert
const ac2ActiveBundle = {
  validation_status: 'failed',
  validated_at: '2026-12-28T08:05:00Z',
  import_jobs: [
    makeJob({ id: 201, status: 'failed', error: '旧失败错误应被进行中任务屏蔽', updated_at: '2026-12-28T08:00:00Z' }),
    makeJob({ id: 202, status: 'running', progress: 65, updated_at: '2026-12-28T09:10:00Z' }),
  ],
};

// AC3: 历史失败后通过上传/检查校验通过 -> 渲染 0 个任务 Alert
const ac3ValidatedBundle = {
  validation_status: 'passed',
  validated_at: '2026-12-28T09:30:00Z',
  import_jobs: [
    makeJob({ id: 301, status: 'failed', error: '过时导入失败应被校验通过屏蔽', updated_at: '2026-12-28T09:00:00Z' }),
  ],
};

// AC2b: 最新任务失败且未被更新的成功校验覆盖 -> 仅渲染 1 个最新 error Alert（带长无空格错误）
const ac2LatestFailedBundle = {
  validation_status: 'failed',
  validated_at: '2026-12-28T09:15:00Z',
  import_jobs: [
    makeJob({ id: 401, status: 'failed', error: '更早历史失败不应显示', updated_at: '2026-12-28T08:00:00Z' }),
    makeJob({ id: 402, status: 'failed', error: LONG_UNBROKEN_ERROR, updated_at: '2026-12-28T09:15:00Z' }),
  ],
};

const cssinjsCache = createCache();
const renderedHtml = ReactDOMServer.renderToStaticMarkup(
  React.createElement(
    StyleProvider,
    { cache: cssinjsCache },
    React.createElement(
      ConfigProvider,
      { theme: appTheme },
      React.createElement(
        'div',
        { className: 'app-shell' },
        // A. 四类语义态 Alert（仅标题 / 带长无空格描述 / 带操作按钮 / closable）
        React.createElement(
          'section',
          { 'data-testid': 'standalone-alerts' },
          React.createElement('div', { 'data-testid': 'alert-success-title-only' },
            React.createElement(Alert, { type: 'success', showIcon: true, closable: true, message: '模型检查通过' }),
          ),
          React.createElement('div', { 'data-testid': 'alert-success-full' },
            React.createElement(Alert, {
              type: 'success',
              showIcon: true,
              closable: true,
              message: '试运行通过',
              description: LONG_UNBROKEN_ERROR,
              action: React.createElement(Button, { size: 'small' }, '查看'),
            }),
          ),
          React.createElement('div', { 'data-testid': 'alert-info-full' },
            React.createElement(Alert, {
              type: 'info',
              showIcon: true,
              closable: true,
              message: '下载中 65%',
              description: LONG_UNBROKEN_ERROR,
              action: React.createElement(Button, { size: 'small' }, '取消'),
            }),
          ),
          React.createElement('div', { 'data-testid': 'alert-warning-full' },
            React.createElement(Alert, {
              type: 'warning',
              showIcon: true,
              closable: true,
              message: '无法确认 ReID 推理环境',
              description: LONG_UNBROKEN_ERROR,
              action: React.createElement(Button, { size: 'small' }, '重试'),
            }),
          ),
          React.createElement('div', { 'data-testid': 'alert-error-full' },
            React.createElement(Alert, {
              type: 'error',
              showIcon: true,
              closable: true,
              message: '加载模型包失败',
              description: LONG_UNBROKEN_ERROR,
              action: React.createElement(Button, { size: 'small' }, '重试'),
            }),
          ),
        ),

        // B. /reid-models 页面核心结构（步骤条、顶部 Alert、工具栏、四组卡片场景）
        React.createElement(
          'div',
          { className: 'reid-page', 'data-testid': 'reid-page' },
          React.createElement(
            'ol',
            { className: 'reid-page__steps', 'data-testid': 'reid-steps' },
            React.createElement('li', null, React.createElement('span', null, '1'), React.createElement('div', null, React.createElement('strong', null, '添加模型'))),
            React.createElement('li', null, React.createElement('span', null, '2'), React.createElement('div', null, React.createElement('strong', null, '检查可用'))),
            React.createElement('li', null, React.createElement('span', null, '3'), React.createElement('div', null, React.createElement('strong', null, '用于追踪'))),
          ),
          React.createElement(
            'div',
            { 'data-testid': 'reid-page-top-alert' },
            React.createElement(Alert, {
              className: 'reid-page__alert',
              showIcon: true,
              type: 'warning',
              message: '当前设备还没有可用的 ReID 推理环境',
              description: LONG_UNBROKEN_ERROR,
              action: React.createElement(Button, { size: 'small' }, '重试'),
            }),
          ),
          React.createElement(
            'div',
            { className: 'app-toolbar reid-toolbar', 'data-testid': 'reid-toolbar' },
            React.createElement(
              Space,
              { size: 10, wrap: true },
              React.createElement(Input, {
                className: 'reid-toolbar__search',
                placeholder: '搜索模型名称、备注或文件名',
                value: '',
              }),
              React.createElement(Select, {
                className: 'reid-toolbar__filter',
                value: 'all',
                options: [{ value: 'all', label: '全部校验状态' }],
              }),
            ),
          ),
          React.createElement(
            'div',
            { 'data-testid': 'card-ac1' },
            React.createElement(
              Card,
              { className: 'reid-model-card', title: 'AC1 模型包' },
              React.createElement(
                Descriptions,
                { size: 'small', column: { xs: 1, sm: 2 }, className: 'reid-model-card__meta' },
                React.createElement(Descriptions.Item, { label: '最近验证' }, 'onnxruntime-cuda · 12.3ms · 2026-12-28 09:05:00'),
              ),
              ...renderCardJobAlerts(ac1Bundle),
            ),
          ),
          React.createElement(
            'div',
            { 'data-testid': 'card-ac2-active' },
            React.createElement(
              Card,
              { className: 'reid-model-card', title: 'AC2 进行中模型包' },
              ...renderCardJobAlerts(ac2ActiveBundle),
            ),
          ),
          React.createElement(
            'div',
            { 'data-testid': 'card-ac3-validated' },
            React.createElement(
              Card,
              { className: 'reid-model-card', title: 'AC3 已校验模型包' },
              ...renderCardJobAlerts(ac3ValidatedBundle),
            ),
          ),
          React.createElement(
            'div',
            { 'data-testid': 'card-ac2-failed' },
            React.createElement(
              Card,
              { className: 'reid-model-card', title: 'AC2 最新失败模型包' },
              React.createElement(Alert, {
                className: 'reid-model-card__alert',
                showIcon: true,
                type: 'warning',
                message: '当前设备还不能使用这个模型',
                description: LONG_UNBROKEN_ERROR,
              }),
              ...renderCardJobAlerts(ac2LatestFailedBundle),
            ),
          ),
        ),

        // C. 另一处含 Alert 页面（system-settings）的 Alert 形态
        React.createElement(
          'div',
          { className: 'system-settings-page', 'data-testid': 'system-settings-alerts' },
          React.createElement('div', { 'data-testid': 'sys-alert-info' },
            React.createElement(Alert, {
              type: 'info',
              showIcon: true,
              className: 'system-settings-alert',
              message: '运行策略由系统设置统一管理',
              description: '保留期对新事件立即生效；默认后端和商用门禁对下一次加载的人脸模型实例生效。',
            }),
          ),
          React.createElement('div', { 'data-testid': 'sys-alert-warning' },
            React.createElement(Alert, {
              type: 'warning',
              showIcon: true,
              className: 'system-settings-alert',
              message: '仍需在启动环境中提供生物数据密钥',
              description: LONG_UNBROKEN_ERROR,
            }),
          ),
          React.createElement('div', { 'data-testid': 'sys-alert-success' },
            React.createElement(Alert, {
              type: 'success',
              showIcon: true,
              className: 'system-settings-alert',
              message: '当前解码全部帧',
              description: '解码后的画面按分析帧率送入编排。',
            }),
          ),
          React.createElement('div', { 'data-testid': 'sys-alert-error' },
            React.createElement(Alert, {
              type: 'error',
              showIcon: true,
              className: 'system-settings-alert',
              message: '配置校验失败',
              description: LONG_UNBROKEN_ERROR,
            }),
          ),
        ),
      ),
    ),
  ),
);

const antdRuntimeCss = extractStyle(cssinjsCache, true);
assert.ok(antdRuntimeCss.includes('.ant-alert-success'), 'extractStyle 应提取到真实的 .ant-alert-success 运行时样式');

// 合并三层真实样式表（按浏览器真实加载顺序：AntD cssinjs -> global.css -> page index.css）
const parsedAntd = parseStylesheet(antdRuntimeCss, 0);
const parsedGlobal = parseStylesheet(globalCss, parsedAntd.nextOrder);
const parsedPage = parseStylesheet(pageCss, parsedGlobal.nextOrder);
const allRules = [...parsedAntd.rules, ...parsedGlobal.rules, ...parsedPage.rules];
const customProps = { ...parsedAntd.customProps, ...parsedGlobal.customProps, ...parsedPage.customProps };

const dom = parseHtml(renderedHtml);

// ============================================================================
// 四、真实渲染 DOM 断言（AC1 / AC2 / AC3 / 最新失败）
// ============================================================================
// AC1：历史失败 + 最新成功 -> 仅渲染 1 个 .ant-alert-success，0 个 .ant-alert-error
const cardAc1 = queryByTestId(dom, 'card-ac1');
const ac1JobAlerts = queryByClass(cardAc1, 'reid-model-card__job-alert');
assert.equal(ac1JobAlerts.length, 1, 'AC1：历史失败+最新成功应仅渲染 1 个任务 Alert');
assert.ok(ac1JobAlerts[0].classes.includes('ant-alert-success'), 'AC1：唯一渲染的任务 Alert 应为 .ant-alert-success');
assert.equal(queryByClass(cardAc1, 'ant-alert-error').length, 0, 'AC1：不得渲染历史失败的 .ant-alert-error');
assert.ok(!getTextContent(cardAc1).includes('历史网络超时错误不应再显示'), 'AC1：DOM 中不应出现历史失败文案');

// AC2a：进行中任务 + 历史失败 -> 仅渲染 .ant-alert-info，0 个 .ant-alert-error
const cardAc2Active = queryByTestId(dom, 'card-ac2-active');
const ac2ActiveAlerts = queryByClass(cardAc2Active, 'reid-model-card__job-alert');
assert.equal(ac2ActiveAlerts.length, 1, 'AC2：进行中任务场景应仅渲染 1 个进行中 Alert');
assert.ok(ac2ActiveAlerts[0].classes.includes('ant-alert-info'), 'AC2：进行中任务 Alert 应为 .ant-alert-info');
assert.equal(queryByClass(cardAc2Active, 'ant-alert-error').length, 0, 'AC2：进行中任务应屏蔽历史 .ant-alert-error');
assert.ok(!getTextContent(cardAc2Active).includes('旧失败错误应被进行中任务屏蔽'), 'AC2：DOM 中不应出现旧失败文案');

// AC3：失败后校验通过且 validated_at >= 失败时间 -> 0 个任务 Alert
const cardAc3 = queryByTestId(dom, 'card-ac3-validated');
assert.equal(queryByClass(cardAc3, 'reid-model-card__job-alert').length, 0, 'AC3：校验通过后应隐藏过时导入失败，渲染 0 个任务 Alert');
assert.ok(!getTextContent(cardAc3).includes('过时导入失败应被校验通过屏蔽'), 'AC3：DOM 中不应出现过时导入失败文案');

// AC2b：最新失败 -> 仅渲染 1 个最新 .ant-alert-error
const cardAc2Failed = queryByTestId(dom, 'card-ac2-failed');
const ac2FailedJobAlerts = queryByClass(cardAc2Failed, 'reid-model-card__job-alert');
assert.equal(ac2FailedJobAlerts.length, 1, 'AC2：多条历史失败场景应仅渲染最新 1 条失败 Alert');
assert.ok(ac2FailedJobAlerts[0].classes.includes('ant-alert-error'), 'AC2：最新失败任务 Alert 应为 .ant-alert-error');
assert.ok(getTextContent(ac2FailedJobAlerts[0]).includes(LONG_UNBROKEN_ERROR), 'AC2：应渲染最新失败错误文案');
assert.ok(!getTextContent(cardAc2Failed).includes('更早历史失败不应显示'), 'AC2：不应叠加渲染更早历史失败');

// ============================================================================
// 五、多视口（1440px 桌面端 & 390px 窄屏）真实 CSS 级联断言
// ============================================================================
const EXPECTED_SEMANTICS = {
  success: {
    bg: appPalette.successSoft,
    border: appPalette.successBorder,
    icon: appPalette.success,
  },
  info: {
    bg: appPalette.infoSoft,
    border: appPalette.infoBorder,
    icon: appPalette.info,
  },
  warning: {
    bg: appPalette.warningSoft,
    border: appPalette.warningBorder,
    icon: appPalette.warning,
  },
  error: {
    bg: appPalette.dangerSoft,
    border: appPalette.dangerBorder,
    icon: appPalette.danger,
  },
};

function assertAlertCascade(alertNode, semanticType, viewportWidth, label) {
  const expected = EXPECTED_SEMANTICS[semanticType];
  const style = computeStyles(alertNode, allRules, customProps, viewportWidth);

  assertColorEqual(style['background-color'], expected.bg, `[${viewportWidth}px] ${label} 背景色`);
  assertColorEqual(style['border-color'], expected.border, `[${viewportWidth}px] ${label} 边框色`);
  assert.equal(style['border-width'], '1px', `[${viewportWidth}px] ${label} 边框宽度应为 1px`);
  assert.equal(style['border-style'], 'solid', `[${viewportWidth}px] ${label} 边框样式应为 solid`);
  assert.equal(style['border-radius'], '12px', `[${viewportWidth}px] ${label} 圆角应为 12px`);
  assert.equal(style['box-shadow'], 'none', `[${viewportWidth}px] ${label} 阴影应为 none`);

  const iconNode = queryByClass(alertNode, 'ant-alert-icon')[0];
  assert.ok(iconNode, `[${viewportWidth}px] ${label} 应包含 .ant-alert-icon`);
  const iconStyle = computeStyles(iconNode, allRules, customProps, viewportWidth);
  assertColorEqual(iconStyle.color, expected.icon, `[${viewportWidth}px] ${label} 图标颜色`);
  assert.equal(iconStyle['flex-shrink'], '0', `[${viewportWidth}px] ${label} .ant-alert-icon flex-shrink 应为 0`);

  const contentNode = queryByClass(alertNode, 'ant-alert-content')[0];
  assert.ok(contentNode, `[${viewportWidth}px] ${label} 应包含 .ant-alert-content`);
  const contentStyle = computeStyles(contentNode, allRules, customProps, viewportWidth);
  assert.equal(contentStyle['min-width'], '0', `[${viewportWidth}px] ${label} .ant-alert-content min-width 应为 0`);
  assert.equal(contentStyle['overflow-wrap'], 'anywhere', `[${viewportWidth}px] ${label} .ant-alert-content overflow-wrap 应为 anywhere`);

  const messageNode = queryByClass(alertNode, 'ant-alert-message')[0];
  assert.ok(messageNode, `[${viewportWidth}px] ${label} 应包含 .ant-alert-message`);
  const messageStyle = computeStyles(messageNode, allRules, customProps, viewportWidth);
  assertColorEqual(messageStyle.color, appPalette.ink, `[${viewportWidth}px] ${label} 主文案色应为 #14202b`);
  assert.equal(messageStyle['min-width'], '0', `[${viewportWidth}px] ${label} .ant-alert-message min-width 应为 0`);
  assert.equal(messageStyle['overflow-wrap'], 'anywhere', `[${viewportWidth}px] ${label} .ant-alert-message overflow-wrap 应为 anywhere`);

  const descriptionNode = queryByClass(alertNode, 'ant-alert-description')[0];
  if (descriptionNode) {
    const descStyle = computeStyles(descriptionNode, allRules, customProps, viewportWidth);
    assertColorEqual(descStyle.color, appPalette.inkSecondary, `[${viewportWidth}px] ${label} 描述文案色应为 #465866`);
    assert.equal(descStyle['min-width'], '0', `[${viewportWidth}px] ${label} .ant-alert-description min-width 应为 0`);
    assert.equal(descStyle['overflow-wrap'], 'anywhere', `[${viewportWidth}px] ${label} .ant-alert-description overflow-wrap 应为 anywhere`);
  }

  const actionNode = queryByClass(alertNode, 'ant-alert-action')[0];
  if (actionNode) {
    const actionStyle = computeStyles(actionNode, allRules, customProps, viewportWidth);
    assert.equal(actionStyle['flex-shrink'], '0', `[${viewportWidth}px] ${label} .ant-alert-action flex-shrink 应为 0`);
  }
}

for (const viewportWidth of [1440, 390]) {
  // 1) 四类独立语义态 Alert（含仅标题与完整带描述/操作按钮形态）
  assertAlertCascade(queryByClass(queryByTestId(dom, 'alert-success-title-only'), 'ant-alert')[0], 'success', viewportWidth, '独立 success(仅标题)');
  assertAlertCascade(queryByClass(queryByTestId(dom, 'alert-success-full'), 'ant-alert')[0], 'success', viewportWidth, '独立 success(含描述与按钮)');
  assertAlertCascade(queryByClass(queryByTestId(dom, 'alert-info-full'), 'ant-alert')[0], 'info', viewportWidth, '独立 info(含描述与按钮)');
  assertAlertCascade(queryByClass(queryByTestId(dom, 'alert-warning-full'), 'ant-alert')[0], 'warning', viewportWidth, '独立 warning(含描述与按钮)');
  assertAlertCascade(queryByClass(queryByTestId(dom, 'alert-error-full'), 'ant-alert')[0], 'error', viewportWidth, '独立 error(含描述与按钮)');

  // 2) /reid-models 页面顶部 Alert 与卡片内 Alert（success / info / warning / error）
  const topAlert = queryByClass(queryByTestId(dom, 'reid-page-top-alert'), 'ant-alert')[0];
  assertAlertCascade(topAlert, 'warning', viewportWidth, 'reid-page 顶部 warning Alert');
  assert.equal(computeStyles(topAlert, allRules, customProps, viewportWidth)['margin-bottom'], '16px', `[${viewportWidth}px] .reid-page__alert 底部间距应为 16px`);

  assertAlertCascade(ac1JobAlerts[0], 'success', viewportWidth, 'reid-model-card AC1 success 任务 Alert');
  assert.equal(computeStyles(ac1JobAlerts[0], allRules, customProps, viewportWidth)['margin-top'], '8px', `[${viewportWidth}px] .reid-model-card__job-alert 顶部间距应为 8px`);

  assertAlertCascade(ac2ActiveAlerts[0], 'info', viewportWidth, 'reid-model-card AC2 info 任务 Alert');
  assertAlertCascade(ac2FailedJobAlerts[0], 'error', viewportWidth, 'reid-model-card AC2 error 任务 Alert');

  const cardWarningAlert = queryByClass(cardAc2Failed, 'reid-model-card__alert')[0];
  assertAlertCascade(cardWarningAlert, 'warning', viewportWidth, 'reid-model-card warning 提示 Alert');
  assert.equal(computeStyles(cardWarningAlert, allRules, customProps, viewportWidth)['margin-bottom'], '12px', `[${viewportWidth}px] .reid-model-card__alert 底部间距应为 12px`);

  // 3) system-settings 页面四类 Alert 形态
  assertAlertCascade(queryByClass(queryByTestId(dom, 'sys-alert-info'), 'ant-alert')[0], 'info', viewportWidth, 'system-settings info Alert');
  assertAlertCascade(queryByClass(queryByTestId(dom, 'sys-alert-warning'), 'ant-alert')[0], 'warning', viewportWidth, 'system-settings warning Alert');
  assertAlertCascade(queryByClass(queryByTestId(dom, 'sys-alert-success'), 'ant-alert')[0], 'success', viewportWidth, 'system-settings success Alert');
  assertAlertCascade(queryByClass(queryByTestId(dom, 'sys-alert-error'), 'ant-alert')[0], 'error', viewportWidth, 'system-settings error Alert');

  // 4) 模型卡片内 Descriptions 元数据防挤压保护
  const descContentNode = queryByClass(cardAc1, 'ant-descriptions-item-content')[0];
  assert.ok(descContentNode, `[${viewportWidth}px] 卡片内应渲染 .ant-descriptions-item-content`);
  const descContentStyle = computeStyles(descContentNode, allRules, customProps, viewportWidth);
  assert.equal(descContentStyle['min-width'], '0', `[${viewportWidth}px] .reid-model-card__meta .ant-descriptions-item-content min-width 应为 0`);
  assert.equal(descContentStyle['overflow-wrap'], 'anywhere', `[${viewportWidth}px] .reid-model-card__meta .ant-descriptions-item-content overflow-wrap 应为 anywhere`);
}

// 5) 桌面端（1440px）与窄屏（390px）响应式断点切换断言
const stepsNode = queryByTestId(dom, 'reid-steps');
const toolbarNode = queryByTestId(dom, 'reid-toolbar');
const toolbarSpace = queryByClass(toolbarNode, 'ant-space')[0];
const toolbarSpaceItems = queryByClass(toolbarNode, 'ant-space-item');
const searchNode = queryByClass(toolbarNode, 'reid-toolbar__search')[0];
const filterNode = queryByClass(toolbarNode, 'reid-toolbar__filter')[0];

assert.ok(toolbarSpace && toolbarSpaceItems.length >= 2 && searchNode && filterNode, '工具栏应完整渲染 Space / search / filter 控件');

// 桌面端 1440px
assert.equal(
  computeStyles(stepsNode, allRules, customProps, 1440)['grid-template-columns'],
  'repeat(3, minmax(0, 1fr))',
  '桌面端（1440px）.reid-page__steps 应为 3 列网格',
);
assert.equal(
  computeStyles(searchNode, allRules, customProps, 1440).width,
  '260px',
  '桌面端（1440px）.reid-toolbar__search 宽度应为 260px',
);
assert.equal(
  computeStyles(searchNode, allRules, customProps, 1440)['max-width'],
  '100%',
  '桌面端（1440px）.reid-toolbar__search 应设置 max-width: 100%',
);
assert.equal(
  computeStyles(filterNode, allRules, customProps, 1440).width,
  '152px',
  '桌面端（1440px）.reid-toolbar__filter 宽度应为 152px',
);
assert.equal(
  computeStyles(filterNode, allRules, customProps, 1440)['max-width'],
  '100%',
  '桌面端（1440px）.reid-toolbar__filter 应设置 max-width: 100%',
);

// 窄屏 390px
assert.equal(
  computeStyles(stepsNode, allRules, customProps, 390)['grid-template-columns'],
  '1fr',
  '窄屏（390px）.reid-page__steps 应自动切换为单列 1fr',
);
assert.equal(
  computeStyles(toolbarSpace, allRules, customProps, 390).width,
  '100%',
  '窄屏（390px）.reid-toolbar .ant-space 宽度应为 100%',
);
for (const item of toolbarSpaceItems) {
  assert.equal(
    computeStyles(item, allRules, customProps, 390).width,
    '100%',
    '窄屏（390px）.reid-toolbar .ant-space-item 宽度应为 100%',
  );
}
assert.equal(
  computeStyles(searchNode, allRules, customProps, 390).width,
  '100%',
  '窄屏（390px）.reid-toolbar__search 宽度应自动切换为 100%',
);
assert.equal(
  computeStyles(filterNode, allRules, customProps, 390).width,
  '100%',
  '窄屏（390px）.reid-toolbar__filter 宽度应自动切换为 100%',
);

console.log('ReID SSR Alert & multi-viewport (1440px / 390px) CSS cascade regression checks passed!');
