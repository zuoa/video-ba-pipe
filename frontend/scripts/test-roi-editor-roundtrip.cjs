const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const workflowDir = path.resolve(__dirname, '../src/pages/workflows');
const editor = ts.createSourceFile(
  'editor.tsx', fs.readFileSync(path.join(workflowDir, 'editor/index.tsx'), 'utf8'),
  ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX,
);

function findVariable(source, name) {
  let found;
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === name) {
      assert.equal(found, undefined, `Ambiguous variable ${name}`);
      found = node;
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(found, `Missing variable ${name}`);
  return found;
}

// Execute the editor's actual load/save callbacks, without mounting the page or
// reproducing its serialization logic in the test.
function editorMapper(name) {
  const callback = findVariable(editor, name).initializer.arguments[0];
  assert.ok(ts.isArrowFunction(callback));
  const source = ts.createPrinter().printNode(ts.EmitHint.Expression, callback, editor);
  const compiled = ts.transpileModule(`(${source})`, {
    compilerOptions: { target: ts.ScriptTarget.ES2020 },
  }).outputText;
  return vm.runInNewContext(compiled, {
    data: { is_template: false },
    algorithms: [],
    getAlgorithmDefaultConfidence: () => undefined,
    tr: (value) => value,
    console: { log() {} },
  });
}

const load = editorMapper('convertedNodes');
const save = editorMapper('saveNodes');
const registry = ts.createSourceFile(
  'nodes.tsx', fs.readFileSync(path.join(workflowDir, 'components/nodes/index.tsx'), 'utf8'),
  ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX,
);
const renderTypes = new Set(findVariable(registry, 'nodeTypes').initializer.properties
  .map((property) => property.name.getText(registry)));
const regions = ['post_filter', 'pre_mask', 'crop_infer'].map((mode, index) => ({
  name: `区域 ${index + 1}`, mode, anchor: 'bottom_center',
  polygon: [{ x: 0.1, y: 0.2 }, { x: 0.9, y: 0.2 }, { x: 0.5, y: 0.8 }],
}));
const plain = (value) => JSON.parse(JSON.stringify(value));
let count = 0;

for (const type of ['roi', 'roi_draw']) {
  for (const field of ['roiRegions', 'roi_regions']) {
    for (const reactFlowShape of [false, true]) {
      const stored = {
        id: 'entry-roi', type, name: '入口 ROI', x: 260, y: 160,
        data: { type, [field]: regions },
        ...(reactFlowShape ? { position: { x: 260, y: 160 } } : {}),
      };
      const loaded = load(stored);
      assert.equal(loaded.type, 'roi');
      assert.equal(loaded.data.type, 'roi');
      assert.ok(renderTypes.has(loaded.type), 'Loaded node must have a registered renderer');
      assert.deepEqual(plain(loaded.data.roiRegions), regions);
      const saved = save(loaded);
      assert.equal(saved.type, 'roi');
      assert.equal(saved.id, stored.id);
      assert.deepEqual(plain(saved.data.roiRegions), regions);
      assert.deepEqual(plain(save(load(saved)).data.roiRegions), regions);
      count += 1;
    }
  }
}

// An explicit empty list must remain cleared even if a stale legacy alias exists.
for (const position of [undefined, { x: 260, y: 160 }]) {
  const loaded = load({
    id: 'cleared-roi', type: 'roi_draw', position,
    data: { type: 'roi_draw', roiRegions: [], roi_regions: regions },
  });
  assert.deepEqual(plain(save(loaded).data.roiRegions), []);
  count += 1;
}

console.log(`${count} ROI editor load/save round-trip scenarios passed`);

const counterConfig = {
  event: 'line_count',
  counting_gates: [
    { gate_id: 'front', name: '入口', start: [0.8, 0.5], end: [0.2, 0.5] },
    { gate_id: 'rear', name: '后门', start: [0.3, 0.1], end: [0.6, 0.7] },
  ],
  backend: 'bytetrack',
  counting_alert_directions: [],
  disappear_seconds: 2,
  line_buffer_px: 6,
  region_cross_rois: [regions[0]],
};
const savedCounter = save(load({ id: 'counter', type: 'algorithm', dataId: 12, config: counterConfig }));
assert.deepEqual(plain(savedCounter.config), counterConfig);
assert.deepEqual(plain(load(savedCounter).data.config), counterConfig);
console.log('Counting gates, alert directions and tracker ROI survived the workflow round trip');

const ratioConfig = {
  function_name: 'height_ratio',
  denominator_input: 'input_a',
  input_a: { node_id: 'head', class_filter: [0] },
  input_b: { node_id: 'mouth', class_filter: [1] },
  operator: 'greater_than',
  threshold: 0.3,
};
const savedRatio = save(load({
  id: 'ratio',
  type: 'function',
  config: ratioConfig,
  data: { input_nodes: ['mouth', 'head'] },
}));
assert.deepEqual(plain(savedRatio.config), ratioConfig);
assert.deepEqual(plain(load(savedRatio).data.config), ratioConfig);
for (const referenceInput of ['input_a', 'input_b']) {
  const config = {
    ...ratioConfig,
    input_a: referenceInput === 'input_a' ? ratioConfig.input_a : ratioConfig.input_b,
    input_b: referenceInput === 'input_a' ? ratioConfig.input_b : ratioConfig.input_a,
    coverage_pairing: { reference_input: referenceInput, min_coverage: 0.85 },
  };
  const saved = save(load({ ...savedRatio, config }));
  assert.deepEqual(plain(saved.config), config);
  assert.deepEqual(plain(load(saved).data.config), config);
}
console.log('Function denominator, A/B bindings and optional coverage pairing survived the workflow round trip');

const roiUtilsSource = ts.transpileModule(
  fs.readFileSync(path.join(workflowDir, 'utils/roi.ts'), 'utf8'),
  { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS } },
).outputText;
const roiUtilsExports = {};
vm.runInNewContext(roiUtilsSource, { exports: roiUtilsExports, module: { exports: roiUtilsExports } });
const { findUpstreamVideoSourceNode } = roiUtilsExports;

const sourceNode = { id: 'source-1', type: 'videoSource', data: { type: 'videoSource', videoSourceId: 42 } };
const timeNode = { id: 'time-1', type: 'timeSchedule', data: { type: 'timeSchedule' } };
const roiNode = { id: 'roi-1', type: 'roi', data: { type: 'roi' } };
const otherSourceNode = { id: 'source-2', type: 'videoSource', data: { type: 'videoSource', videoSourceId: 99 } };

assert.equal(
  findUpstreamVideoSourceNode(
    'roi-1',
    [otherSourceNode, sourceNode, timeNode, roiNode],
    [{ id: 'e1', source: 'source-1', target: 'time-1' }, { id: 'e2', source: 'time-1', target: 'roi-1' }],
  )?.id,
  'source-1',
);
assert.equal(
  findUpstreamVideoSourceNode(
    'roi-1',
    [sourceNode, roiNode],
    [{ id: 'e1', source: 'source-1', target: 'roi-1' }],
  )?.id,
  'source-1',
);
assert.equal(
  findUpstreamVideoSourceNode(
    'roi-1',
    [sourceNode, timeNode, roiNode],
    [{ id: 'e1', source: 'time-1', target: 'roi-1' }],
  ),
  null,
);
assert.equal(
  findUpstreamVideoSourceNode(
    'roi-1',
    [timeNode, roiNode],
    [{ id: 'e1', source: 'roi-1', target: 'time-1' }, { id: 'e2', source: 'time-1', target: 'roi-1' }],
  ),
  null,
);
console.log('Upstream video source resolution for ROI nodes passed');
