/**
 * 算力选型计算器（Issue #11）—— QA 独立补充回归测试
 *
 * 定位：与 scripts/test-gpu-calculator.cjs 互补，聚焦
 *  1. 三维度木桶短板 / 卡数取整 / 主导瓶颈的**跨参数不变式**（AC4）
 *  2. 参数单调性（路数、帧率、推理频率、GOP）（AC2）
 *  3. 极端与非法输入的数值健壮性（不产生 NaN / Infinity / 负数）
 *  4. 硬解格式 / 尺寸 / 关键帧跳帧 / CPU 软解兜底的边界判定（AC3）
 *  5. 推荐档位语义与帧供给冲突下的推荐暂停（AC2 / AC4）
 *  6. 宿主机共享内存口径（NV12 vs BGR24、1.25 安全余量）（AC4）
 *
 * 全部为纯 Node 断言，不依赖浏览器、外网或真实 GPU。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

const srcDir = path.resolve(__dirname, '../src');
const moduleCache = new Map();

function resolveFile(base) {
  if (fs.existsSync(base) && fs.statSync(base).isFile()) return base;
  for (const ext of ['.ts', '.tsx', '.js', '.jsx', '/index.ts', '/index.tsx']) {
    const candidate = base + ext;
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate;
  }
  return null;
}

function loadModule(request, fromFile) {
  if (request.endsWith('.css') || request.endsWith('.less')) return {};
  let target;
  if (request.startsWith('@/')) {
    target = resolveFile(path.join(srcDir, request.slice(2)));
  } else if (request.startsWith('.')) {
    target = resolveFile(path.resolve(path.dirname(fromFile), request));
  } else {
    return require(request);
  }
  if (!target) throw new Error(`无法解析模块 ${request}（来自 ${fromFile}）`);
  if (moduleCache.has(target)) return moduleCache.get(target).exports;
  const mod = { exports: {} };
  moduleCache.set(target, mod);
  const transpiled = ts.transpileModule(fs.readFileSync(target, 'utf8'), {
    compilerOptions: {
      target: ts.ScriptTarget.ES2020,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
  }).outputText;
  const factory = new Function('exports', 'module', 'require', 'React', transpiled);
  factory(mod.exports, mod, (child) => loadModule(child, target), require('react'));
  return mod.exports;
}

const entry = path.join(srcDir, '__qa_entry__.ts');
const catalog = loadModule('./pages/gpu-calculator/hardwareCatalog.ts', entry);
const calc = loadModule('./pages/gpu-calculator/calculator.ts', entry);

const { HARDWARE_CATALOG, getHardwareById } = catalog;
const {
  DEFAULT_CALCULATION_INPUT,
  SCENARIO_PRESETS,
  CPU_CORES_PER_1080P30_DECODE,
  SHM_BYTES_PER_PIXEL,
  calculateGpuRequirements,
  computeKeyframeLoadFactor,
  detectFrameSupplyConflict,
  estimateHostSharedMemory,
  estimateSoftwareDecodeCpuCores,
  evaluateHardware,
  normalizeCalculationInput,
} = calc;

const CODECS = ['h264', 'h265', 'av1'];
const byId = (id) => {
  const hw = getHardwareById(id);
  assert.ok(hw, `硬件目录缺少 ${id}`);
  return hw;
};

let passed = 0;
const failures = [];
function test(name, fn) {
  try {
    fn();
    passed += 1;
  } catch (error) {
    failures.push({ name, error });
  }
}

const isFiniteNumber = (value) => typeof value === 'number' && Number.isFinite(value);

/** 递归校验结果对象中不存在 NaN / Infinity / 负容量 */
function assertNumericallySane(value, pathLabel) {
  if (typeof value === 'number') {
    assert.ok(isFiniteNumber(value), `${pathLabel} 出现非有限数值：${value}`);
    return;
  }
  if (Array.isArray(value)) {
    value.forEach((item, idx) => assertNumericallySane(item, `${pathLabel}[${idx}]`));
    return;
  }
  if (value && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      assertNumericallySane(child, `${pathLabel}.${key}`);
    }
  }
}

// 多组参数矩阵：覆盖三种解码模式、三种编码、两种精度、边缘与数据中心典型场景
const PARAM_MATRIX = [];
for (const decodeMode of ['hardware_full', 'hardware_keyframe', 'cpu_software']) {
  for (const codec of CODECS) {
    for (const precision of ['fp16', 'int8']) {
      PARAM_MATRIX.push({
        ...DEFAULT_CALCULATION_INPUT,
        decodeMode,
        codec,
        precision,
        targetStreams: 24,
      });
    }
  }
}
PARAM_MATRIX.push(
  { ...DEFAULT_CALCULATION_INPUT, targetStreams: 4, width: 1280, height: 720, streamFps: 15, inferFps: 2 },
  { ...DEFAULT_CALCULATION_INPUT, targetStreams: 64, width: 3840, height: 2160, streamFps: 30, inferFps: 10 },
  { ...DEFAULT_CALCULATION_INPUT, targetStreams: 16, decodeMode: 'hardware_keyframe', gopSeconds: 1, inferFps: 1 },
  { ...DEFAULT_CALCULATION_INPUT, targetStreams: 8, modelId: 'custom', customGflops: 180, modelMultiplier: 3 },
  { ...DEFAULT_CALCULATION_INPUT, targetStreams: 100, inferFps: 25, streamFps: 25 },
);

// ===========================================================================
// 一、木桶短板 / 卡数取整 / 主导瓶颈 跨参数不变式（AC4）
// ===========================================================================
test('所有参数组合下 effectiveMaxStreams 恒等于三维度木桶短板最小值', () => {
  for (const input of PARAM_MATRIX) {
    for (const hw of HARDWARE_CATALOG) {
      const ev = evaluateHardware(hw, input);
      const label = `${hw.id} / ${input.decodeMode} / ${input.codec} / ${input.precision}`;
      if (
        ev.bottleneck === 'unsupported_precision' ||
        ev.bottleneck === 'unsupported_codec' ||
        ev.bottleneck === 'unsupported_resolution'
      ) {
        assert.equal(ev.effectiveMaxStreams, 0, `${label} 规格不支持时单卡上限应为 0`);
        continue;
      }
      const dims = [ev.ai.maxStreams, ev.vram.maxStreams];
      if (ev.decode.maxStreams !== null) dims.push(ev.decode.maxStreams);
      const expected = Math.min(...dims);
      assert.equal(ev.effectiveMaxStreams, expected, `${label} 木桶短板取值不一致`);
    }
  }
});

test('可用硬件的建议卡数恒为 ceil(目标路数 / 单卡上限) 且容量充足', () => {
  for (const input of PARAM_MATRIX) {
    for (const hw of HARDWARE_CATALOG) {
      const ev = evaluateHardware(hw, input);
      if (!ev.supported) {
        assert.equal(ev.recommendedCards, null, `${hw.id} 不可部署时不应给出建议卡数`);
        continue;
      }
      assert.ok(ev.effectiveMaxStreams > 0, `${hw.id} 可用硬件单卡上限应 > 0`);
      assert.equal(
        ev.recommendedCards,
        Math.ceil(input.targetStreams / ev.effectiveMaxStreams),
        `${hw.id} 建议卡数未按短板向上取整`,
      );
      assert.ok(
        ev.recommendedCards * ev.effectiveMaxStreams >= input.targetStreams,
        `${hw.id} 建议卡数容量不足以覆盖目标路数`,
      );
      assert.ok(
        (ev.recommendedCards - 1) * ev.effectiveMaxStreams < input.targetStreams,
        `${hw.id} 建议卡数存在冗余（少一张卡也应可行）`,
      );
    }
  }
});

test('可部署硬件的主导瓶颈必为 ai / decode / vram 之一且与理论短板一致', () => {
  for (const input of PARAM_MATRIX) {
    for (const hw of HARDWARE_CATALOG) {
      const ev = evaluateHardware(hw, input);
      if (!ev.supported) continue;
      assert.ok(['ai', 'decode', 'vram'].includes(ev.bottleneck), `${hw.id} 主导瓶颈取值非法：${ev.bottleneck}`);
      assert.equal(ev.bottleneck, ev.theoreticalBottleneck, `${hw.id} 主导瓶颈与理论短板不一致`);
    }
  }
});

test('不可部署硬件保留理论卡数但不进入推荐（链路未接入 / 帧供给冲突）', () => {
  const av1 = calculateGpuRequirements({ ...DEFAULT_CALCULATION_INPUT, codec: 'av1', targetStreams: 16 });
  assert.equal(av1.summary.pipelineCompatibility.supported, false);
  for (const ev of av1.evaluations) {
    assert.equal(ev.supported, false, `${ev.hardware.id} AV1 未接入链路却被判为可部署`);
    assert.equal(ev.recommendedCards, null);
  }
  assert.equal(av1.recommendations.balanced, null);
  assert.equal(av1.recommendations.powerEfficient, null);
  assert.equal(av1.recommendations.highDensity, null);

  const conflict = calculateGpuRequirements({ ...DEFAULT_CALCULATION_INPUT, inferFps: 60, streamFps: 25 });
  assert.ok(conflict.summary.frameSupplyConflict, '推理频率高于源帧率应触发帧供给冲突');
  for (const ev of conflict.evaluations) {
    assert.equal(ev.supported, false);
    assert.equal(ev.recommendedCards, null);
  }
});

test('部分后端帧供给冲突不变式：默认仅 RKMPP 冲突，回退全帧后端不冲突且正常参与推荐', () => {
  const partial = calculateGpuRequirements({
    ...DEFAULT_CALCULATION_INPUT,
    targetStreams: 8,
    decodeMode: 'hardware_keyframe',
  });
  assert.equal(partial.summary.frameSupplyConflict, null, '存在可回退全帧后端时不应触发全局暂停');
  assert.ok(partial.summary.partialFrameSupplyConflict, '应暴露局部后端冲突摘要');
  assert.equal(partial.summary.frameSupplyConflictCount, 1, '默认策略下仅 rk3588 触发局部帧供给冲突');
  for (const ev of partial.evaluations) {
    if (ev.decode.keyframeFallbackToFullFrame) {
      assert.equal(ev.frameSupplyConflict, null, `${ev.hardware.id} 回退全帧不应受关键帧率限制`);
    } else {
      assert.equal(ev.hardware.id, 'rk3588', '默认策略下仅 rk3588 启用硬解前跳帧并触发冲突');
      assert.ok(ev.frameSupplyConflict, `${ev.hardware.id} 支持跳帧应受关键帧率限制`);
      assert.equal(ev.bottleneck, 'insufficient_frame_supply');
      assert.equal(ev.supported, false);
      assert.equal(ev.recommendedCards, null);
    }
  }
  assert.ok(partial.recommendations.balanced, '应输出回退全帧后端的可行推荐');
  assert.equal(partial.recommendations.balanced.evaluation.decode.keyframeFallbackToFullFrame, true);

  // 显式启用全平台硬解前跳帧策略后，应转为全局关键帧供给冲突并暂停推荐
  const globalConflict = calculateGpuRequirements({
    ...DEFAULT_CALCULATION_INPUT,
    targetStreams: 8,
    decodeMode: 'hardware_keyframe',
    keyframeDecodeBackendPolicy: 'skip_frame_capable',
  });
  assert.ok(globalConflict.summary.frameSupplyConflict, '全平台跳帧策略下应触发全局关键帧供给冲突');
  assert.equal(globalConflict.summary.supportedCount, 0);
  assert.equal(globalConflict.recommendations.balanced, null);
});

// ===========================================================================
// 二、参数单调性（AC2：参数变更实时驱动结果）
// ===========================================================================
test('目标路数增加时每款硬件的建议卡数单调不减', () => {
  for (const targetStreams of [4, 16, 32, 64, 128, 256]) {
    const result = calculateGpuRequirements({ ...DEFAULT_CALCULATION_INPUT, targetStreams });
    for (const ev of result.evaluations) {
      if (!ev.supported) continue;
      assert.ok(
        ev.recommendedCards * ev.effectiveMaxStreams >= targetStreams,
        `${ev.hardware.id} 在 ${targetStreams} 路下容量不足`,
      );
    }
  }
  const caps = {};
  for (const targetStreams of [8, 64]) {
    const result = calculateGpuRequirements({ ...DEFAULT_CALCULATION_INPUT, targetStreams });
    result.evaluations.forEach((ev) => {
      caps[ev.hardware.id] = caps[ev.hardware.id] || [];
      caps[ev.hardware.id].push(ev.effectiveMaxStreams);
    });
  }
  for (const [id, [low, high]] of Object.entries(caps)) {
    assert.equal(low, high, `${id} 单卡承载上限不应随目标路数变化`);
  }
});

test('源帧率升高时全帧硬解单卡解码上限单调不增', () => {
  const fpsList = [10, 15, 25, 30, 60];
  for (const hw of HARDWARE_CATALOG) {
    let previous = Number.POSITIVE_INFINITY;
    for (const streamFps of fpsList) {
      const ev = evaluateHardware(hw, {
        ...DEFAULT_CALCULATION_INPUT,
        streamFps,
        inferFps: 1,
        decodeMode: 'hardware_full',
      });
      if (ev.decode.maxStreams === null) continue;
      assert.ok(
        ev.decode.maxStreams <= previous,
        `${hw.id} 在 ${streamFps}fps 下解码上限 ${ev.decode.maxStreams} 反而高于更低帧率 ${previous}`,
      );
      previous = ev.decode.maxStreams;
    }
  }
});

test('推理频率升高时 AI 单卡上限单调不增', () => {
  for (const hw of HARDWARE_CATALOG) {
    let previous = Number.POSITIVE_INFINITY;
    for (const inferFps of [1, 2, 5, 10, 20]) {
      const ev = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, inferFps, streamFps: 30 });
      assert.ok(
        ev.ai.maxStreams <= previous,
        `${hw.id} 在推理 ${inferFps}fps 下 AI 上限 ${ev.ai.maxStreams} 反而升高`,
      );
      previous = ev.ai.maxStreams;
    }
  }
});

test('关键帧负载系数落在 [0.04, 1] 且随 GOP 缩短单调上升', () => {
  let previous = 0;
  for (const gopSeconds of [30, 10, 4, 2, 1, 0.5, 0.25]) {
    const factor = computeKeyframeLoadFactor(25, 2, gopSeconds);
    assert.ok(factor >= 0.04 && factor <= 1, `GOP=${gopSeconds}s 系数越界：${factor}`);
    assert.ok(factor >= previous - 1e-9, `GOP 缩短后系数应不降：GOP=${gopSeconds}s → ${factor}`);
    previous = factor;
  }
  // 关键帧率达到源帧率（1/GOP >= streamFps）时应收敛到全帧负载
  assert.equal(computeKeyframeLoadFactor(4, 2, 0.25), 1);
  // 关键帧率低于源帧率时必须严格小于 1（否则等于未折减）
  assert.ok(computeKeyframeLoadFactor(25, 2, 0.25) < 1);
});

// ===========================================================================
// 三、解码维度边界（AC3）
// ===========================================================================
test('缺少 AV1 硬解引擎的卡型在 AV1 下硬解上限为 0 且标记格式不支持', () => {
  for (const id of ['h200', 'h100', 'a100', 'a30', 't4']) {
    const hw = byId(id);
    assert.equal(hw.codecSupport.av1, false, `${id} 目录中 AV1 硬解支持标记错误`);
    assert.equal(hw.decodeCapacity1080p30.av1, 0, `${id} AV1 硬解基线应为 0`);
    assert.equal(hw.decodeMaxResolution.av1, null, `${id} AV1 硬解尺寸上限应为 null`);
    const ev = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, codec: 'av1', decodeMode: 'hardware_full' });
    assert.equal(ev.decode.codecUnsupported, true, `${id} 应标记 AV1 硬解不支持`);
    assert.equal(ev.decode.maxStreams, 0, `${id} AV1 硬解上限应为 0`);
    assert.equal(ev.supported, false, `${id} AV1 不应进入可部署推荐`);
  }
});

test('单路分辨率超出硬解尺寸上限时增卡无法解决且改走软解可恢复', () => {
  const hw = byId('t4');
  const over = evaluateHardware(hw, {
    ...DEFAULT_CALCULATION_INPUT,
    width: 7680,
    height: 4320,
    codec: 'h264',
    decodeMode: 'hardware_full',
    targetStreams: 64,
  });
  assert.equal(over.decode.resolutionUnsupported, true, 'T4 8K H.264 应判定超硬解尺寸上限');
  assert.equal(over.decode.maxStreams, 0);
  assert.equal(over.supported, false);

  const sw = evaluateHardware(hw, {
    ...DEFAULT_CALCULATION_INPUT,
    width: 7680,
    height: 4320,
    codec: 'h264',
    decodeMode: 'cpu_software',
    targetStreams: 64,
  });
  assert.equal(sw.decode.maxStreams, null, '纯 CPU 软解模式不应限制 GPU 卡数');
  assert.ok(sw.decode.requiredCpuCores > 0, '纯 CPU 软解应给出宿主机核数估算');
});

test('关键帧硬解默认仅 rk_mpp 生效，ffmpeg_nvdec (CUVID) 与 jetson_gst 回退全帧；显式策略可全平台启用', () => {
  const base = { ...DEFAULT_CALCULATION_INPUT, decodeMode: 'hardware_keyframe', gopSeconds: 2, inferFps: 0.5 };
  const rtx = evaluateHardware(byId('rtx4090'), base);
  const jetson = evaluateHardware(byId('jetson_agx_orin_64g'), base);
  const rk = evaluateHardware(byId('rk3588'), base);

  assert.equal(rtx.decode.keyframeHardwareSupported, false);
  assert.equal(rtx.decode.keyframeFallbackToFullFrame, true);
  assert.equal(rtx.decode.effectiveKeyframeLoadFactor, 1, '默认 CUVID 应按全帧硬解核算');

  assert.equal(jetson.decode.keyframeHardwareSupported, false);
  assert.equal(jetson.decode.keyframeFallbackToFullFrame, true);
  assert.equal(jetson.decode.effectiveKeyframeLoadFactor, 1, 'Jetson 回退全帧后系数应为 1');

  assert.equal(rk.decode.keyframeHardwareSupported, true);
  assert.equal(rk.decode.keyframeFallbackToFullFrame, false);
  assert.ok(rk.decode.effectiveKeyframeLoadFactor < 1, 'RKMPP 关键帧模式应折减负载');

  for (const id of ['rtx4090', 'jetson_agx_orin_64g', 'rk3588']) {
    const override = evaluateHardware(byId(id), {
      ...base,
      keyframeDecodeBackendPolicy: 'skip_frame_capable',
    });
    assert.equal(override.decode.keyframeHardwareSupported, true);
    assert.equal(override.decode.keyframeFallbackToFullFrame, false);
    assert.ok(override.decode.effectiveKeyframeLoadFactor < 1, `${id} 指定跳帧策略后应折减负载`);
  }
});

test('128 路关键帧预设（keyframe_patrol_128ch）精确回归：RTX 4090 默认 CUVID 与跳帧策略对比', () => {
  const preset = SCENARIO_PRESETS.find((item) => item.id === 'keyframe_patrol_128ch');
  assert.ok(preset, '缺少 128 路关键帧预设 keyframe_patrol_128ch');

  const defaultResult = calculateGpuRequirements(preset.input);
  const rtx4090 = defaultResult.evaluations.find((ev) => ev.hardware.id === 'rtx4090');
  assert.ok(rtx4090, '结果缺少 rtx4090');
  assert.equal(rtx4090.decode.maxStreams, 36);
  assert.equal(rtx4090.vram.maxStreams, 122);
  assert.equal(rtx4090.bottleneck, 'decode');
  assert.equal(rtx4090.recommendedCards, 4);
  assert.equal(rtx4090.decode.canSingleCardWithCpuFallback, true);
  assert.equal(rtx4090.decode.overflowStreamsOnSingleCard, 92);
  assert.equal(rtx4090.decode.fallbackCpuCores, 5);
  assert.equal(rtx4090.decode.fullFrameFallbackCpuCores, 66);

  const skipFrameResult = calculateGpuRequirements({
    ...preset.input,
    keyframeDecodeBackendPolicy: 'skip_frame_capable',
  });
  const rtx4090Skip = skipFrameResult.evaluations.find((ev) => ev.hardware.id === 'rtx4090');
  assert.ok(rtx4090Skip, '结果缺少 rtx4090');
  assert.equal(rtx4090Skip.decode.maxStreams, 546);
  assert.equal(rtx4090Skip.recommendedCards, 1);
});

test('CPU 软解核数按编码区分且向上取整', () => {
  const cores = (codec) => estimateSoftwareDecodeCpuCores(10, 1, codec);
  assert.equal(cores('h264'), Math.ceil(10 * CPU_CORES_PER_1080P30_DECODE.h264));
  assert.ok(cores('h264') < cores('h265') && cores('h265') < cores('av1'));
  assert.equal(estimateSoftwareDecodeCpuCores(0, 1, 'h264'), 0);
  assert.equal(estimateSoftwareDecodeCpuCores(10, 0, 'h264'), 0);
  const fractional = estimateSoftwareDecodeCpuCores(1, 0.3, 'h264');
  assert.equal(fractional, Math.ceil(0.3 * CPU_CORES_PER_1080P30_DECODE.h264));
});

// ===========================================================================
// 四、数值健壮性与非法输入
// ===========================================================================
test('极端参数下全量结果不出现 NaN / Infinity', () => {
  const result = calculateGpuRequirements({
    targetStreams: 10000,
    width: 7680,
    height: 4320,
    streamFps: 120,
    inferFps: 120,
    modelMultiplier: 20,
    customGflops: 2000,
    inputSize: 2048,
    ringBufferSlots: 1800,
    gopSeconds: 0.25,
    decodeComplexity: 2,
  });
  assertNumericallySane(result.summary, 'summary');
  assertNumericallySane(result.evaluations, 'evaluations');
});

test('非法与越界输入被安全归一化且不抛异常', () => {
  const dirty = normalizeCalculationInput({
    targetStreams: -5,
    width: NaN,
    height: Infinity,
    streamFps: 'abc',
    codec: 'vp9',
    modelId: 'not-exist',
    customGflops: -1,
    inputSize: 1e9,
    inferFps: -3,
    modelMultiplier: 0,
    precision: 'fp4',
    decodeMode: 'magic',
    gopSeconds: -1,
    decodeComplexity: 99,
    computeUtilization: 5,
    batchEfficiency: -2,
    postProcessOverhead: 9,
    vramSafetyRatio: 0,
    ringBufferSlots: -10,
    shmPixelFormat: 'rgb',
    keyframeDecodeBackendPolicy: 'weird',
  });
  assert.equal(dirty.targetStreams, 1);
  assert.equal(dirty.codec, DEFAULT_CALCULATION_INPUT.codec);
  assert.equal(dirty.precision, DEFAULT_CALCULATION_INPUT.precision);
  assert.equal(dirty.decodeMode, DEFAULT_CALCULATION_INPUT.decodeMode);
  assert.equal(dirty.modelId, DEFAULT_CALCULATION_INPUT.modelId);
  assert.equal(dirty.shmPixelFormat, 'nv12');
  assert.equal(dirty.keyframeDecodeBackendPolicy, 'platform_default');
  assert.ok(Number.isFinite(dirty.width) && dirty.width >= 320 && dirty.width <= 7680);
  assert.ok(Number.isFinite(dirty.height) && dirty.height >= 240 && dirty.height <= 4320);
  assert.ok(dirty.inferFps >= 0.1 && dirty.inferFps <= 120);
  assert.ok(dirty.computeUtilization >= 0.2 && dirty.computeUtilization <= 0.95);
  assert.ok(dirty.ringBufferSlots >= 1);

  // 空输入与 undefined 不应抛异常
  assert.doesNotThrow(() => normalizeCalculationInput(undefined));
  assert.doesNotThrow(() => calculateGpuRequirements(undefined));
});

test('帧供给冲突判定：等于上限不冲突，超出即冲突', () => {
  const eq = normalizeCalculationInput({ ...DEFAULT_CALCULATION_INPUT, inferFps: 25, streamFps: 25 });
  assert.equal(detectFrameSupplyConflict(eq), null);
  const over = normalizeCalculationInput({ ...DEFAULT_CALCULATION_INPUT, inferFps: 25.5, streamFps: 25 });
  assert.equal(detectFrameSupplyConflict(over).kind, 'stream_fps_exceeded');

  const keyEq = normalizeCalculationInput({
    ...DEFAULT_CALCULATION_INPUT,
    decodeMode: 'hardware_keyframe',
    gopSeconds: 2,
    inferFps: 0.5,
    streamFps: 25,
  });
  assert.equal(detectFrameSupplyConflict(keyEq), null);
  const keyOver = normalizeCalculationInput({ ...keyEq, inferFps: 1 });
  assert.equal(detectFrameSupplyConflict(keyOver).kind, 'keyframe_rate_exceeded');

  // 纯 CPU 软解模式同样受源帧率约束
  const sw = normalizeCalculationInput({
    ...DEFAULT_CALCULATION_INPUT,
    decodeMode: 'cpu_software',
    inferFps: 30,
    streamFps: 25,
  });
  assert.equal(detectFrameSupplyConflict(sw).kind, 'stream_fps_exceeded');
});

// ===========================================================================
// 五、宿主机共享内存口径（AC4）
// ===========================================================================
test('NV12 / BGR24 共享内存按像素字节数与 1.25 安全余量核算', () => {
  const base = { ...DEFAULT_CALCULATION_INPUT, width: 1920, height: 1080, ringBufferSlots: 30, targetStreams: 10 };
  const nv12 = estimateHostSharedMemory(normalizeCalculationInput({ ...base, shmPixelFormat: 'nv12' }));
  const bgr = estimateHostSharedMemory(normalizeCalculationInput({ ...base, shmPixelFormat: 'bgr24' }));

  assert.equal(nv12.bytesPerPixel, SHM_BYTES_PER_PIXEL.nv12);
  assert.equal(bgr.bytesPerPixel, SHM_BYTES_PER_PIXEL.bgr24);
  assert.equal(nv12.frameSizeBytes, 1920 * 1080 * 1.5);
  assert.equal(bgr.frameSizeBytes, 1920 * 1080 * 3);
  assert.equal(nv12.safetyMarginRatio, 1.25);

  const rawNv12 = (1920 * 1080 * 1.5 * 30 * 10) / 1024 ** 3;
  assert.ok(Math.abs(nv12.rawTotalGB - rawNv12) < 0.02, `NV12 原始总量应为 ${rawNv12}`);
  assert.ok(Math.abs(nv12.recommendedGB - rawNv12 * 1.25) < 0.02, '推荐值应含 1.25 安全余量');
  assert.ok(Math.abs(bgr.rawTotalGB - rawNv12 * 2) < 0.05, 'BGR24 应为 NV12 的 2 倍');
});

// ===========================================================================
// 六、推荐档位语义（AC2 / AC4）
// ===========================================================================
test('三类推荐均来自可部署硬件且满足各自排序语义', () => {
  const result = calculateGpuRequirements({ ...DEFAULT_CALCULATION_INPUT, targetStreams: 48 });
  const eligible = result.evaluations.filter((ev) => ev.supported && ev.recommendedCards !== null);
  assert.ok(eligible.length > 0, '默认场景应存在可部署硬件');

  const { balanced, powerEfficient, highDensity } = result.recommendations;
  for (const [tier, item] of Object.entries({ balanced, powerEfficient, highDensity })) {
    assert.ok(item, `${tier} 推荐不应为空`);
    assert.equal(item.evaluation.supported, true, `${tier} 推荐必须来自可部署硬件`);
    assert.ok(item.reason && item.reasonEn, `${tier} 推荐需同时给出中英文理由`);
  }

  const minCards = Math.min(...eligible.map((ev) => ev.recommendedCards));
  const minTdp = Math.min(...eligible.map((ev) => ev.totalTdpWatts));
  assert.equal(highDensity.evaluation.recommendedCards, minCards, '高密推荐应为最少卡数');
  assert.equal(powerEfficient.evaluation.totalTdpWatts, minTdp, '高能效推荐应为最低总功耗');
});

test('推荐结果随参数变更而更新（切换编码 / 解码模式 / 关键帧后端策略）', () => {
  const full = calculateGpuRequirements({ ...DEFAULT_CALCULATION_INPUT, targetStreams: 64 });
  const keyframeDefault = calculateGpuRequirements({
    ...DEFAULT_CALCULATION_INPUT,
    targetStreams: 64,
    decodeMode: 'hardware_keyframe',
    gopSeconds: 2,
    inferFps: 0.5,
  });
  const keyframeSkipCapable = calculateGpuRequirements({
    ...DEFAULT_CALCULATION_INPUT,
    targetStreams: 64,
    decodeMode: 'hardware_keyframe',
    gopSeconds: 2,
    inferFps: 0.5,
    keyframeDecodeBackendPolicy: 'skip_frame_capable',
  });
  const software = calculateGpuRequirements({
    ...DEFAULT_CALCULATION_INPUT,
    targetStreams: 64,
    decodeMode: 'cpu_software',
  });

  assert.equal(
    keyframeDefault.summary.totalDecodeEquiv1080p30,
    full.summary.totalDecodeEquiv1080p30,
    '默认策略下摘要主负载应保持默认全帧等效负载',
  );
  assert.ok(
    keyframeDefault.summary.skipFrameTotalDecodeEquiv1080p30 < full.summary.totalDecodeEquiv1080p30,
    '默认策略下摘要应同步暴露折减后的硬解前跳帧等效负载',
  );
  assert.ok(
    full.summary.totalDecodeEquiv1080p30 > keyframeSkipCapable.summary.totalDecodeEquiv1080p30,
    '显式指定硬解前跳帧后端策略后总解码等效负载应显著下降',
  );
  assert.equal(software.summary.keyframeSoftwareDecodeTotalCpuCores, null);
  assert.ok(software.summary.softwareDecodeTotalCpuCores > 0);
  for (const ev of software.evaluations) {
    assert.equal(ev.decode.maxStreams, null, '纯 CPU 软解模式解码维度不应限制卡数');
  }
});

// ===========================================================================
// 七、后端历史入口兼容（AC1，静态契约）
// ===========================================================================
test('webapp.py 历史入口改为 302 重定向且不再渲染旧模板', () => {
  const webapp = fs.readFileSync(path.resolve(__dirname, '../../app/web/webapp.py'), 'utf8');
  assert.ok(
    /@app\.route\('\/admin\/gpu-calculator'\)\s*\n\s*def admin_gpu_calculator\(\):\s*\n\s*return redirect\(/.test(webapp),
    '/admin/gpu-calculator 应返回 redirect(...)',
  );
  assert.ok(!/render_template\('gpu_benchmark\.html'\)/.test(webapp), '不应再渲染已废弃的 gpu_benchmark.html');
  assert.ok(webapp.includes('/gpu-calculator'), '重定向目标应为 /gpu-calculator');
});

// ---------------------------------------------------------------------------
const total = passed + failures.length;
if (failures.length === 0) {
  console.log(`算力计算器 QA 补充单测：通过 ${passed} 项，失败 0 项`);
  process.exit(0);
}
console.log(`算力计算器 QA 补充单测：通过 ${passed} 项，失败 ${failures.length} 项（共 ${total} 项）`);
for (const { name, error } of failures) {
  console.log(`\n[FAIL] ${name}\n  ${error && error.message ? error.message : error}`);
}
process.exit(1);
