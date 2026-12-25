#!/usr/bin/env node
/**
 * Static compliance guard for modal and drawer standardization (DESIGN.md).
 *
 * Verifies:
 * 1. Outside common primitives & /alert-wall, no raw <Modal / <Drawer or Modal.confirm usages.
 * 2. All overlay TSX files AND their transitively imported child components:
 *    - Do not import Button/Empty/Drawer/Modal from antd across ALL import statements.
 *    - Do not pass custom closeIcon, legacy pill/badge/fallback classes, or raw div error blocks.
 *    - Do not embed banned hardcoded hex colors (outside explicit non-UI data defaults).
 * 3. All dedicated overlay CSS files (auto-discovered from the overlay import graph + explicit list)
 *    AND shared page CSS rule blocks targeting overlay components (e.g. FlowCaptureCard, CascadeEditor drawer):
 *    - Do not override .ant-modal-* / .ant-drawer-* shells.
 *    - Do not use prefers-color-scheme: dark.
 *    - Do not reintroduce banned legacy hex colors.
 * 4. Every var(--app-*) across frontend/src is defined in global.css (excluding component-local vars).
 * 5. Built-in regression self-tests verify the guard catches every previously missed pattern.
 */
const fs = require('node:fs');
const path = require('node:path');

const srcDir = path.resolve(__dirname, '../src');
const globalCssPath = path.join(srcDir, 'global.css');
const globalCss = fs.readFileSync(globalCssPath, 'utf8');

const definedVars = new Set(
  [...globalCss.matchAll(/(--app-[a-zA-Z0-9_-]+)\s*:/g)].map((m) => m[1]),
);
const LOCAL_VARS = new Set([
  '--app-modal-accent',
  '--app-drawer-accent',
  '--app-button-bg',
  '--app-button-border',
  '--app-button-color',
  '--app-button-hover-border',
  '--app-button-soft-bg',
  '--app-button-solid-bg',
  '--app-button-solid-hover',
]);

// Dedicated CSS files owned by overlays or nested components rendered inside overlays
const EXPLICIT_OVERLAY_CSS_FILES = [
  'components/common/ImagePreview/index.css',
  'components/ChangePasswordModal.css',
  'components/PasswordStrengthIndicator.css',
  'components/external-api/DetectionResponseContract.css',
  'pages/algorithms/components/TestModal.css',
  'pages/video-sources/components/SourceForm.css',
  'pages/video-sources/components/ImportSourcesModal.css',
  'pages/video-sources/components/OnvifScanModal.css',
  'pages/video-sources/components/WebRtcPreviewModal.css',
  'pages/video-sources/components/DetectionFrameModal.css',
  'pages/workflows/components/WorkflowForm.css',
  'pages/workflows/components/CopyWorkflowModal.css',
  'pages/workflows/components/VideoSourceSelector.css',
  'pages/workflows/components/TestResultModal.css',
  'pages/workflows/components/ROIDrawer.css',
  'pages/workflows/components/CountingGateEditor.css',
  'pages/workflows/components/BatchConfigDrawer.css',
  'pages/workflows/components/TimeScheduleEditor.css',
  'pages/workflows/components/WorkflowDebugLogModal.css',
  'pages/workflows/components/TemplateTransferModal.css',
  'pages/alerts/components/AlertDetailModal.css',
  'pages/scripts/components/ValidationModal.css',
  'pages/scripts/components/TemplateLibrary.css',
  'pages/model-management/components/QuickSetupModal.css',
  'pages/face-galleries/components/FaceModelSetupWizard.css',
  'pages/people-flow/modals.css',
];

// Shared page stylesheets that contain rules directly styling overlay content
const SHARED_OVERLAY_CSS_SCOPES = {
  'pages/people-flow/index.css': [
    /\.people-flow__capture\b/,
    /\.people-flow__capture-(?:empty|loading|badges|badge|visitor|placeholder|meta)\b/,
    /\.people-flow__capture--skeleton\b/,
  ],
  'pages/algorithms/wizard/index.css': [
    /\.combination-diagnosis\b/,
    /\.combination-context-(?:card|row|detail)\b/,
    /\.combination-predicate-result\b/,
    /\.cascade-preview-result/,
    /\.cascade-node-(?:reason|errors)\b/,
    /\.cascade-preview-summary\b/,
  ],
};

const BANNED_HEX = [
  '#1890ff',
  '#1677ff',
  '#52c41a',
  '#ff4d4f',
  '#faad14',
  '#722ed1',
  '#cf1322',
  '#fff7e6',
  '#fff1f0',
  '#e6f7ff',
  '#f9f0ff',
  '#10b981',
  '#0f766e',
  '#faf8f4',
  '#ebe2d6',
  '#f5f5f5',
  '#fafafa',
  '#d9d9d9',
  '#dce6f5',
  '#f6f9fe',
  '#101728',
  '#5b677b',
  '#101927',
  '#247cff',
  '#20bfb0',
  '#edf3fb',
];

// Additional off-palette hexes previously leaked inside nested/shared overlay components
const NESTED_OVERLAY_BANNED_HEX = [
  ...BANNED_HEX,
  '#142031',
  '#889db9',
  '#eff4fb',
  '#e3ecf8',
  '#0b5d4e',
  '#8f4700',
  '#39475e',
  '#edf1f5',
  '#526176',
  '#334155',
  '#64748b',
  '#475569',
  '#d6e4ff',
  '#f8faff',
  '#e6edff',
  '#1d39c4',
  '#8c8c8c',
  '#bfbfbf',
];

const SHELL_OVERRIDE_RE = /\.ant-(modal|drawer)-(header|content|body|footer)\b/;
const BANNED_OVERLAY_CLASSES_RE =
  /\b(alertDetail__typePill|alertDetail__videoFallback|people-flow__capture-pill|people-flow__dedup-dot|people-flow__capture-badge|people-flow__capture-visitor|people-flow__capture-placeholder|people-flow__timeline-dir|node-skipped-badge)\b(?!-)/;
const RAW_CUSTOM_ERROR_DIV_RE =
  /<div\b[^>]*className=["'][^"']*\b(cascade-node-errors|validation-error|node-error|workflow-debug-modal__notice)(?=["'\s])/;
const LITERAL_RGB_RE = /\brgba?\s*\(/i;

// Controlled non-UI data defaults (e.g. <input type="color"> output detection box default color, canvas drawing fills)
const ALLOWED_TSX_HEX_LINE_PATTERNS = {
  'pages/algorithms/wizard/CascadeEditor.tsx': [
    /color:\s*(?:legacy\.output\?\.color\s*\|\|\s*)?['"]#ff4d4f['"]/,
    /type="color"\s+value=\{selectedNode\.color\s*\|\|\s*['"]#ff4d4f['"]\}/,
  ],
};
const ALLOWED_TSX_RGB_LINE_PATTERNS = {
  'pages/workflows/components/ROIDrawer.tsx': [
    /\{\s*fill:\s*['"]rgba\(/,
    /drawPolygon\(/,
  ],
};

function walk(dir, visit) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith('.umi')) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, visit);
    else visit(full);
  }
}

function resolveLocalImport(fromFile, spec) {
  let base;
  if (spec.startsWith('@/')) {
    base = path.join(srcDir, spec.slice(2));
  } else if (spec.startsWith('.')) {
    base = path.resolve(path.dirname(fromFile), spec);
  } else {
    return null;
  }
  const candidates = [
    base,
    `${base}.tsx`,
    `${base}.ts`,
    `${base}.css`,
    path.join(base, 'index.tsx'),
    path.join(base, 'index.ts'),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return candidate;
    }
  }
  return null;
}

function extractCssBlocks(cssText) {
  const cleaned = cssText.replace(/\/\*[\s\S]*?\*\//g, '');
  const blocks = [];
  let i = 0;
  const len = cleaned.length;

  function parseChunk(start, end) {
    let cursor = start;
    while (cursor < end) {
      const openIdx = cleaned.indexOf('{', cursor);
      if (openIdx === -1 || openIdx >= end) break;
      const header = cleaned.slice(cursor, openIdx).trim();
      let depth = 1;
      let j = openIdx + 1;
      while (j < end && depth > 0) {
        if (cleaned[j] === '{') depth += 1;
        else if (cleaned[j] === '}') depth -= 1;
        j += 1;
      }
      const body = cleaned.slice(openIdx + 1, j - 1);
      if (/^@(?:media|supports|layer|container)\b/i.test(header)) {
        parseChunk(openIdx + 1, j - 1);
      } else if (header && !header.startsWith('@keyframes')) {
        blocks.push({ selector: header, body });
      }
      cursor = j;
    }
  }

  parseChunk(0, len);
  return blocks;
}

function checkOverlayTsx(rel, text, issues) {
  // Check ALL antd named imports (not just the first import statement)
  for (const m of text.matchAll(/import\s+(type\s+)?\{([^}]+)\}\s*from\s*['"]antd['"]/gs)) {
    if (m[1]) continue; // skip `import type { ... } from 'antd'`
    const imported = m[2]
      .split(',')
      .map((s) => s.trim().replace(/^type\s+/, '').split(/\s+as\s+/)[0].trim())
      .filter(Boolean);
    const forbidden = imported.filter((name) =>
      ['Button', 'Empty', 'Drawer', 'Modal'].includes(name),
    );
    if (forbidden.length > 0) {
      issues.push(`${rel}: forbidden antd imports in overlay component: ${forbidden.join(', ')}`);
    }
  }

  // Check subpath antd component imports
  for (const m of text.matchAll(/from\s*['"]antd\/(?:es|lib)\/(button|empty|drawer|modal)['"]/gi)) {
    issues.push(`${rel}: forbidden antd subpath import antd/.../${m[1]}`);
  }

  if (/closeIcon\s*=/.test(text)) {
    issues.push(`${rel}: custom closeIcon prop detected in overlay component`);
  }
  if (/alertTypeConfig\.(color|bgColor|borderColor)/.test(text)) {
    issues.push(`${rel}: legacy alertTypeConfig hex color usage detected in overlay component`);
  }
  const bannedClassMatch = text.match(BANNED_OVERLAY_CLASSES_RE);
  if (bannedClassMatch) {
    issues.push(`${rel}: banned legacy custom pill/badge/placeholder class "${bannedClassMatch[0]}" detected`);
  }
  const rawErrorDivMatch = text.match(RAW_CUSTOM_ERROR_DIV_RE);
  if (rawErrorDivMatch) {
    issues.push(`${rel}: custom <div className="${rawErrorDivMatch[1]}"> detected (use AntD Alert)`);
  }

  // Check banned hardcoded hex color literals and rgb/rgba literals in overlay TSX
  const allowedLinePatterns = ALLOWED_TSX_HEX_LINE_PATTERNS[rel] || [];
  const allowedRgbLinePatterns = ALLOWED_TSX_RGB_LINE_PATTERNS[rel] || [];
  const lines = text.split('\n');
  lines.forEach((line, idx) => {
    const trimmed = line.trim();
    if (trimmed.startsWith('//') || trimmed.startsWith('*')) return;
    if (!allowedLinePatterns.some((re) => re.test(line))) {
      const lowerLine = line.toLowerCase();
      for (const hex of BANNED_HEX) {
        if (new RegExp(`${hex}\\b`, 'i').test(lowerLine)) {
          issues.push(`${rel}:${idx + 1}: banned hardcoded hex color ${hex} in overlay TSX`);
        }
      }
    }
    if (!allowedRgbLinePatterns.some((re) => re.test(line)) && LITERAL_RGB_RE.test(line)) {
      issues.push(`${rel}:${idx + 1}: hardcoded rgb()/rgba() color detected in overlay TSX (use --app-* tokens)`);
    }
  });
}

function checkDedicatedCss(
  rel,
  text,
  issues,
  bannedHexList = NESTED_OVERLAY_BANNED_HEX,
  checkRgb = true,
) {
  const cleaned = text.replace(/\/\*[\s\S]*?\*\//g, '');
  if (/prefers-color-scheme\s*:\s*dark/i.test(cleaned)) {
    issues.push(`${rel}: contains prefers-color-scheme: dark rule`);
  }
  const lower = cleaned.toLowerCase();
  for (const hex of bannedHexList) {
    if (new RegExp(`${hex}\\b`, 'i').test(lower)) {
      issues.push(`${rel}: contains legacy hardcoded hex color ${hex}`);
    }
  }
  if (checkRgb && LITERAL_RGB_RE.test(cleaned)) {
    issues.push(`${rel}: contains hardcoded rgb()/rgba() color (use --app-* tokens with color-mix())`);
  }
}

function checkScopedSharedCss(rel, text, selectorPatterns, issues) {
  const blocks = extractCssBlocks(text);
  for (const { selector, body } of blocks) {
    if (!selectorPatterns.some((re) => re.test(selector))) continue;
    const lowerBody = body.toLowerCase();
    for (const hex of NESTED_OVERLAY_BANNED_HEX) {
      if (new RegExp(`${hex}\\b`, 'i').test(lowerBody)) {
        issues.push(
          `${rel}: overlay-scoped selector "${selector.replace(/\s+/g, ' ')}" contains legacy hex color ${hex}`,
        );
      }
    }
    if (LITERAL_RGB_RE.test(body)) {
      issues.push(
        `${rel}: overlay-scoped selector "${selector.replace(/\s+/g, ' ')}" contains hardcoded rgb()/rgba() color`,
      );
    }
  }
}

function runSelfTests() {
  const cases = [
    {
      name: 'catches second antd import statement importing Button',
      run: () => {
        const issues = [];
        checkOverlayTsx(
          'sample/NestedModalChild.tsx',
          `import { Spin } from 'antd';\nimport { Button } from 'antd';\nexport const X = () => <Button />;`,
          issues,
        );
        return issues.some((i) => i.includes('forbidden antd imports') && i.includes('Button'));
      },
    },
    {
      name: 'catches FlowCaptureCard legacy capture-badge / capture-visitor / capture-placeholder classes',
      run: () => {
        const issues = [];
        checkOverlayTsx(
          'pages/people-flow/FlowPhotoWall.tsx',
          `<span className="people-flow__capture-badge">进入</span><span className="people-flow__capture-visitor is-first">首次</span>`,
          issues,
        );
        return issues.some((i) => i.includes('people-flow__capture-badge'));
      },
    },
    {
      name: 'catches CascadeEditor custom div.cascade-node-errors error container (while allowing Alert + errors-list)',
      run: () => {
        const badIssues = [];
        checkOverlayTsx(
          'pages/algorithms/wizard/CascadeEditor.tsx',
          `<div className="cascade-node-errors">err</div>`,
          badIssues,
        );
        const goodIssues = [];
        checkOverlayTsx(
          'pages/algorithms/wizard/CascadeEditor.tsx',
          `<Alert className="cascade-node-errors" type="error" message={<div className="cascade-node-errors-list"><div>err</div></div>} />`,
          goodIssues,
        );
        return badIssues.some((i) => i.includes('cascade-node-errors')) && goodIssues.length === 0;
      },
    },
    {
      name: 'catches hardcoded hex color literals in overlay TSX',
      run: () => {
        const issues = [];
        checkOverlayTsx(
          'pages/sample/DemoModal.tsx',
          `<div style={{ borderColor: '#d9d9d9', color: '#1890ff' }} />`,
          issues,
        );
        return issues.some((i) => i.includes('#d9d9d9')) && issues.some((i) => i.includes('#1890ff'));
      },
    },
    {
      name: 'catches TimeScheduleEditor legacy #d9d9d9 and off-palette blue-gray hexes',
      run: () => {
        const issues = [];
        checkDedicatedCss(
          'pages/workflows/components/TimeScheduleEditor.css',
          `.time-schedule-separator { border-block: 1px solid #d9d9d9; } .time-schedule-day-label { color: #1d39c4; }`,
          issues,
        );
        return issues.some((i) => i.includes('#d9d9d9')) && issues.some((i) => i.includes('#1d39c4'));
      },
    },
    {
      name: 'catches shared people-flow/index.css capture card hardcoded colors',
      run: () => {
        const issues = [];
        checkScopedSharedCss(
          'pages/people-flow/index.css',
          `.people-flow__capture { background: #142031; } .people-flow__capture-visitor.is-first { color: #0b5d4e; }`,
          SHARED_OVERLAY_CSS_SCOPES['pages/people-flow/index.css'],
          issues,
        );
        return issues.some((i) => i.includes('#142031')) && issues.some((i) => i.includes('#0b5d4e'));
      },
    },
    {
      name: 'catches shared wizard/index.css drawer error & context hardcoded colors',
      run: () => {
        const issues = [];
        checkScopedSharedCss(
          'pages/algorithms/wizard/index.css',
          `.cascade-node-errors { background: #fff1f0; color: #cf1322; } .combination-context-row { border-bottom: 1px solid #edf1f5; color: #526176; }`,
          SHARED_OVERLAY_CSS_SCOPES['pages/algorithms/wizard/index.css'],
          issues,
        );
        return (
          issues.some((i) => i.includes('#fff1f0')) &&
          issues.some((i) => i.includes('#cf1322')) &&
          issues.some((i) => i.includes('#edf1f5'))
        );
      },
    },
    {
      name: 'catches ValidationModal custom div.validation-error (while allowing AntD Alert)',
      run: () => {
        const badIssues = [];
        checkOverlayTsx(
          'pages/scripts/components/ValidationModal.tsx',
          `<div className="validation-error">syntax error</div>`,
          badIssues,
        );
        const goodIssues = [];
        checkOverlayTsx(
          'pages/scripts/components/ValidationModal.tsx',
          `<Alert className="validation-item-alert" type="error" showIcon message="syntax error" />`,
          goodIssues,
        );
        return badIssues.some((i) => i.includes('validation-error')) && goodIssues.length === 0;
      },
    },
    {
      name: 'catches hardcoded rgb()/rgba() in dedicated overlay CSS (while allowing color-mix with --app-* tokens)',
      run: () => {
        const badRgbaIssues = [];
        checkDedicatedCss(
          'pages/workflows/components/CopyWorkflowModal.css',
          `.copy-activation-option { border: 1px solid rgba(47, 107, 79, 0.25); }`,
          badRgbaIssues,
        );
        const badRgbIssues = [];
        checkDedicatedCss(
          'pages/workflows/components/WorkflowDebugLogModal.css',
          `.workflow-debug-log-row--warning { background: rgb(180 83 9 / 4%); }`,
          badRgbIssues,
        );
        const goodIssues = [];
        checkDedicatedCss(
          'pages/workflows/components/CopyWorkflowModal.css',
          `.copy-activation-option { border: 1px solid color-mix(in srgb, var(--app-success) 25%, transparent); }`,
          goodIssues,
        );
        return (
          badRgbaIssues.some((i) => i.includes('rgb()/rgba()')) &&
          badRgbIssues.some((i) => i.includes('rgb()/rgba()')) &&
          goodIssues.length === 0
        );
      },
    },
    {
      name: 'catches TestResultModal legacy node-skipped-badge custom status pill',
      run: () => {
        const issues = [];
        checkOverlayTsx(
          'pages/workflows/components/TestResultModal.tsx',
          `<div className="node-skipped-badge">跳过</div>`,
          issues,
        );
        return issues.some((i) => i.includes('node-skipped-badge'));
      },
    },
    {
      name: 'catches hardcoded rgb()/rgba() in overlay-scoped shared CSS',
      run: () => {
        const issues = [];
        checkScopedSharedCss(
          'pages/people-flow/index.css',
          `.people-flow__capture { box-shadow: 0 2px 6px rgba(11, 23, 34, 0.2); }`,
          SHARED_OVERLAY_CSS_SCOPES['pages/people-flow/index.css'],
          issues,
        );
        return issues.some((i) => i.includes('rgb()/rgba()'));
      },
    },
  ];

  const failed = cases.filter((c) => !c.run());
  if (failed.length > 0) {
    console.error(
      'Modal standardization self-tests failed:\n' +
        failed.map((c) => `  - ${c.name}`).join('\n'),
    );
    process.exit(1);
  }
  return cases.length;
}

const problems = [];
const overlayRootFiles = [];

walk(srcDir, (file) => {
  const rel = path.relative(srcDir, file).replace(/\\/g, '/');
  if (!/\.(tsx?|css)$/.test(rel)) return;
  const text = fs.readFileSync(file, 'utf8');

  // Undefined --app-* CSS variables anywhere in frontend/src
  for (const m of text.matchAll(/var\((--app-[a-zA-Z0-9_-]+)/g)) {
    const varName = m[1];
    if (!definedVars.has(varName) && !LOCAL_VARS.has(varName)) {
      problems.push(`${rel}: undefined CSS variable ${varName}`);
    }
  }

  const isCommon = rel.startsWith('components/common/');
  const isAlertWall = rel.startsWith('pages/alert-wall/');

  if (rel.endsWith('.tsx') && !isCommon && !isAlertWall) {
    if (/<(Modal|Drawer)\b/.test(text)) {
      problems.push(`${rel}: raw <Modal> or <Drawer> detected (use AppModal/AppDrawer)`);
    }
    if (/Modal\.(confirm|info|warning|error|success)\s*\(/.test(text)) {
      problems.push(`${rel}: direct Modal.confirm() detected (use useAppConfirm)`);
    }
    if (/<(AppModal|AppDrawer)\b/.test(text)) {
      overlayRootFiles.push(file);
    }
  }

  if (rel.endsWith('.css') && !isCommon && !isAlertWall && rel !== 'global.css') {
    if (SHELL_OVERRIDE_RE.test(text)) {
      problems.push(`${rel}: overrides shared .ant-modal-* or .ant-drawer-* shell`);
    }
  }
});

// Recursively discover nested child TSX components and dedicated CSS files imported by overlays
const overlayTsxSet = new Set();
const discoveredCssSet = new Set();
const queue = [...overlayRootFiles];

const SKIP_PREFIXES = [
  'components/common/',
  'pages/alert-wall/',
  'services/',
  'i18n/',
  'utils/',
  'hooks/',
  'types/',
];

while (queue.length > 0) {
  const current = queue.shift();
  const rel = path.relative(srcDir, current).replace(/\\/g, '/');
  if (SKIP_PREFIXES.some((prefix) => rel.startsWith(prefix))) continue;
  if (overlayTsxSet.has(current)) continue;
  overlayTsxSet.add(current);

  const text = fs.readFileSync(current, 'utf8');
  const importRe = /(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]/g;
  for (const m of text.matchAll(importRe)) {
    const target = resolveLocalImport(current, m[1]);
    if (!target) continue;
    const tRel = path.relative(srcDir, target).replace(/\\/g, '/');
    if (SKIP_PREFIXES.some((prefix) => tRel.startsWith(prefix))) continue;
    if (target.endsWith('.css')) {
      discoveredCssSet.add(tRel);
    } else if (target.endsWith('.tsx')) {
      queue.push(target);
    }
  }
}

// Validate every overlay TSX file and nested child component
for (const file of [...overlayTsxSet].sort()) {
  const rel = path.relative(srcDir, file).replace(/\\/g, '/');
  const text = fs.readFileSync(file, 'utf8');
  checkOverlayTsx(rel, text, problems);
}

// Combine explicit dedicated overlay CSS files + discovered component CSS (excluding page-level index.css handled by scoped checks)
const dedicatedCssFiles = new Set(EXPLICIT_OVERLAY_CSS_FILES);
for (const rel of discoveredCssSet) {
  if (!rel.endsWith('/index.css')) {
    dedicatedCssFiles.add(rel);
  }
}

for (const rel of [...dedicatedCssFiles].sort()) {
  const full = path.join(srcDir, rel);
  if (!fs.existsSync(full)) {
    problems.push(`${rel}: expected modal/drawer CSS file not found`);
    continue;
  }
  const text = fs.readFileSync(full, 'utf8');
  // For Table CSS imported by page components that also host inline modals, check BANNED_HEX strictly
  const isPageHostTableCss = /Table\.css$/.test(rel);
  checkDedicatedCss(
    rel,
    text,
    problems,
    isPageHostTableCss ? BANNED_HEX : NESTED_OVERLAY_BANNED_HEX,
    !isPageHostTableCss,
  );
}

// Validate overlay-scoped rules inside shared page stylesheets
for (const [rel, selectorPatterns] of Object.entries(SHARED_OVERLAY_CSS_SCOPES)) {
  const full = path.join(srcDir, rel);
  if (!fs.existsSync(full)) {
    problems.push(`${rel}: expected shared stylesheet not found`);
    continue;
  }
  const text = fs.readFileSync(full, 'utf8');
  checkScopedSharedCss(rel, text, selectorPatterns, problems);
}

const selfTestCount = runSelfTests();

if (problems.length > 0) {
  console.error(
    'Modal standardization static checks failed:\n' +
      problems.map((p) => `  - ${p}`).join('\n'),
  );
  process.exit(1);
}

console.log(
  `Modal standardization static checks passed (` +
    `${overlayTsxSet.size} overlay/nested TSX files, ` +
    `${dedicatedCssFiles.size} dedicated overlay CSS files, ` +
    `${Object.keys(SHARED_OVERLAY_CSS_SCOPES).length} shared CSS overlay scopes, ` +
    `${selfTestCount} regression self-tests verified).`,
);
