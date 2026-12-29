/**
 * 算力选型计算器（Issue #11）—— 无头代码级回归测试
 *
 * 覆盖：
 *  1. hardwareCatalog.ts：统一 Dense 稠密算力口径、硬件覆盖完整性、编解码/解码能力字段自洽性
 *  2. calculator.ts：AI 推理算力、视频解码（全帧硬解 / 仅关键帧 / CPU 软解）、显存与共享内存、
 *     三维度木桶短板卡数取整、帧供给冲突、推荐排序
 *  3. 路由与真实组件 SSR 渲染：.umirc.ts 路由注册、Header 入口、页面结构与 --app-* 令牌合规
 *
 * 全部为纯 Node 断言，不依赖浏览器、外网或真实 GPU。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const util = require('node:util');
const ts = require('typescript');
const React = require('react');
const ReactDOMServer = require('react-dom/server');

const srcDir = path.resolve(__dirname, '../src');
const read = (relative) => fs.readFileSync(path.join(srcDir, relative), 'utf8');

// ---------------------------------------------------------------------------
// TypeScript 模块加载器（支持 @/ 别名、相对路径与 CSS 桩）
// ---------------------------------------------------------------------------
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
  if (target.endsWith('.css') || target.endsWith('.less')) return {};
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
  factory(mod.exports, mod, (child) => loadModule(child, target), React);
  return mod.exports;
}

const entry = path.join(srcDir, '__test_entry__.ts');
const catalog = loadModule('./pages/gpu-calculator/hardwareCatalog.ts', entry);
const calc = loadModule('./pages/gpu-calculator/calculator.ts', entry);

const {
  HARDWARE_CATALOG,
  COMPUTE_SPEC_METADATA,
  PROJECT_PIPELINE_CODEC_MATRIX,
  getHardwareById,
} = catalog;
const {
  CPU_CORES_PER_1080P30_DECODE,
  DEFAULT_CALCULATION_INPUT,
  MODEL_PRESETS,
  SCENARIO_PRESETS,
  calculateGpuRequirements,
  computeKeyframeLoadFactor,
  detectFrameSupplyConflict,
  estimateHostSharedMemory,
  estimateSoftwareDecodeCpuCores,
  evaluateHardware,
  normalizeCalculationInput,
  resolveModelPreset,
} = calc;

const CODECS = ['h264', 'h265', 'av1'];
const byId = (id) => {
  const hw = getHardwareById(id);
  assert.ok(hw, `硬件目录缺少 ${id}`);
  return hw;
};
const evalHw = (id, input) => evaluateHardware(byId(id), input);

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

const near = (actual, expected, tolerance, label) => {
  assert.ok(
    Math.abs(actual - expected) <= tolerance,
    `${label} 期望约 ${expected}（±${tolerance}），实际 ${actual}`,
  );
};

// ===========================================================================
// 一、硬件目录：统一 Dense 口径与覆盖完整性（AC2）
// ===========================================================================
test('目录口径元数据显式声明 Dense 稠密算力并附来源', () => {
  assert.equal(COMPUTE_SPEC_METADATA.methodology, 'dense');
  for (const key of ['fp16Basis', 'fp16BasisEn', 'int8Basis', 'int8BasisEn', 'decodeBasis', 'decodeBasisEn']) {
    assert.ok(COMPUTE_SPEC_METADATA[key] && COMPUTE_SPEC_METADATA[key].length > 20, `${key} 说明过短或缺失`);
  }
  assert.ok(COMPUTE_SPEC_METADATA.sources.length >= 3, '应至少列出 3 个硬件参数参考来源');
  assert.match(COMPUTE_SPEC_METADATA.updatedAt, /^\d{4}-\d{2}$/);
  assert.match(COMPUTE_SPEC_METADATA.fp16Basis, /Dense/);
  assert.match(COMPUTE_SPEC_METADATA.decodeBasis, /NVDEC/);
  assert.match(COMPUTE_SPEC_METADATA.decodeBasis, /RKMPP/);
});

test('目录覆盖数据中心 / 新一代消费级 / 边缘平台全部要求型号', () => {
  const expected = {
    datacenter: ['h200', 'h100', 'l40s', 'l40', 'a100', 'a30', 'a40', 'a10', 'l4', 'a16', 't4'],
    consumer: [
      'rtx5090', 'rtx5080', 'rtx5070ti', 'rtx5070',
      'rtx4090', 'rtx4080super', 'rtx4070tisuper', 'rtx4060ti16g', 'rtx3090',
    ],
    edge: ['jetson_agx_orin_64g', 'jetson_orin_nx_super_16g', 'jetson_orin_nano_super_8g', 'rk3588'],
  };
  for (const [category, ids] of Object.entries(expected)) {
    const actual = HARDWARE_CATALOG.filter((hw) => hw.category === category).map((hw) => hw.id);
    for (const id of ids) {
      assert.ok(actual.includes(id), `${category} 分类缺少 ${id}`);
    }
  }
  assert.equal(HARDWARE_CATALOG.length, 24, '目录应恰好包含 24 款硬件');
  const ids = HARDWARE_CATALOG.map((hw) => hw.id);
  assert.equal(new Set(ids).size, ids.length, '硬件 id 必须唯一');
});

test('每款硬件字段完整且数值合理', () => {
  for (const hw of HARDWARE_CATALOG) {
    assert.ok(hw.name && hw.architecture && hw.notes && hw.notesEn, `${hw.id} 缺少展示字段`);
    assert.ok(['NVIDIA', 'Rockchip'].includes(hw.vendor), `${hw.id} vendor 非法`);
    assert.ok(hw.vramGB > 0, `${hw.id} 显存必须为正`);
    assert.ok(hw.fp16Tflops > 0 && hw.int8Tops > 0, `${hw.id} 算力必须为正`);
    assert.ok(hw.tdpWatts > 0, `${hw.id} 功耗必须为正`);
    assert.ok(hw.decodeEngine && hw.decodeEngine.decoderCount >= 1, `${hw.id} 缺少解码引擎规格`);
    assert.ok(hw.decodeEngine.specText, `${hw.id} 缺少解码规格描述`);
    for (const codec of CODECS) {
      assert.equal(typeof hw.codecSupport[codec], 'boolean', `${hw.id}.codecSupport.${codec} 缺失`);
      assert.equal(typeof hw.decodeCapacity1080p30[codec], 'number', `${hw.id}.decodeCapacity1080p30.${codec} 缺失`);
      const maxRes = hw.decodeMaxResolution[codec];
      if (hw.codecSupport[codec]) {
        assert.ok(hw.decodeCapacity1080p30[codec] > 0, `${hw.id} 支持 ${codec} 硬解但并发基线为 0`);
        assert.ok(maxRes && maxRes.maxWidth > 0 && maxRes.maxHeight > 0, `${hw.id}.${codec} 缺少单路硬解尺寸上限`);
      } else {
        assert.equal(hw.decodeCapacity1080p30[codec], 0, `${hw.id} 不支持 ${codec} 硬解时并发基线必须为 0`);
        assert.equal(maxRes, null, `${hw.id} 不支持 ${codec} 硬解时尺寸上限必须为 null`);
      }
    }
  }
});

test('AV1 硬解支持矩阵符合官方解码矩阵', () => {
  for (const id of ['h200', 'h100', 'a100', 'a30', 't4']) {
    assert.equal(byId(id).codecSupport.av1, false, `${id} 不应声明 AV1 硬解`);
    assert.equal(byId(id).decodeCapacity1080p30.av1, 0, `${id} AV1 并发基线必须为 0`);
  }
  for (const id of ['l40s', 'l40', 'l4', 'rtx4090', 'rtx5090', 'jetson_agx_orin_64g', 'rk3588']) {
    assert.equal(byId(id).codecSupport.av1, true, `${id} 应支持 AV1 硬解`);
    assert.ok(byId(id).decodeCapacity1080p30.av1 > 0, `${id} AV1 并发基线应大于 0`);
  }
});

test('目录分层记录芯片硬解能力与当前项目视频链路兼容性', () => {
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.h264.supported, true);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.h265.supported, true);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.supported, false);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.probeSupported, false);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.workerSupported, false);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.softwareDecodeSupported, false);

  assert.equal(byId('rk3588').codecSupport.av1, true, 'RK3588 芯片物理支持 AV1 硬解');
  assert.equal(byId('t4').codecSupport.av1, false, 'T4 芯片物理不支持 AV1 硬解');

  for (const hw of HARDWARE_CATALOG) {
    assert.equal(hw.pipelineCodecSupport.h264, true, `${hw.id} 项目链路应支持 H.264`);
    assert.equal(hw.pipelineCodecSupport.h265, true, `${hw.id} 项目链路应支持 H.265`);
    assert.equal(hw.pipelineCodecSupport.av1, false, `${hw.id} 项目链路应标记不支持 AV1`);
    assert.deepEqual(
      hw.decodeEngine.pipelineCodecSupport,
      hw.pipelineCodecSupport,
      `${hw.id} decodeEngine 与硬件层 pipelineCodecSupport 应保持一致`,
    );
  }
});

test('解码后端与关键帧跳帧能力按平台区分', () => {
  for (const hw of HARDWARE_CATALOG) {
    if (hw.decodeEngine.type === 'jetson_nvdec') {
      assert.equal(hw.decodeEngine.defaultBackend, 'jetson_gst', `${hw.id} Jetson 默认后端应为 jetson_gst`);
      assert.equal(hw.decodeEngine.supportsKeyframeHardwareDecode, false, `${hw.id} jetson_gst 不支持仅关键帧硬解`);
      assert.equal(hw.isUnifiedMemory, true, `${hw.id} 应为统一内存`);
    } else if (hw.decodeEngine.type === 'rkmpp') {
      assert.equal(hw.decodeEngine.defaultBackend, 'rk_mpp', `${hw.id} 默认后端应为 rk_mpp`);
      assert.equal(hw.decodeEngine.supportsKeyframeHardwareDecode, true, `${hw.id} rk_mpp 应支持硬解前关键帧跳帧`);
      assert.equal(hw.isUnifiedMemory, true, `${hw.id} 应为统一内存`);
    } else {
      assert.equal(hw.decodeEngine.defaultBackend, 'ffmpeg_nvdec', `${hw.id} 默认后端应为 ffmpeg_nvdec`);
      assert.equal(
        hw.decodeEngine.supportsKeyframeHardwareDecode,
        false,
        `${hw.id} 默认 ffmpeg_nvdec (CUVID) 硬解前不过滤非关键帧，应标为 false`,
      );
      assert.equal(hw.isUnifiedMemory, false, `${hw.id} 独立显卡不应标记为统一内存`);
    }
  }
});

test('多芯片板卡 A16 单芯规格与整卡汇总自洽', () => {
  const a16 = byId('a16');
  assert.equal(a16.chipCount, 4);
  assert.ok(a16.perChipSpec, 'A16 应提供单芯规格');
  assert.equal(a16.perChipSpec.vramGB * 4, a16.vramGB, '单芯显存 × 芯片数应等于整卡显存');
  near(a16.perChipSpec.fp16Tflops * 4, a16.fp16Tflops, 0.05, 'A16 FP16 汇总');
  near(a16.perChipSpec.int8Tops * 4, a16.int8Tops, 0.05, 'A16 INT8 汇总');
  for (const codec of CODECS) {
    assert.equal(
      a16.perChipSpec.decodeCapacity1080p30[codec] * 4,
      a16.decodeCapacity1080p30[codec],
      `A16 ${codec} 解码并发汇总`,
    );
  }
});

test('NVDEC 代际标注符合官方矩阵（Ada 为 5th Gen、Blackwell 为 6th Gen）', () => {
  const adaIds = ['l40s', 'l40', 'l4', 'rtx4090', 'rtx4080super', 'rtx4070tisuper', 'rtx4060ti16g'];
  for (const id of adaIds) {
    const hw = byId(id);
    assert.equal(hw.architecture, 'Ada Lovelace', `${id} 架构应为 Ada Lovelace`);
    assert.equal(hw.decodeEngine.generation, '5th Gen NVDEC', `${id} 应标注 5th Gen NVDEC`);
    assert.match(hw.decodeEngine.specText, /5th Gen/, `${id} specText 应包含 5th Gen`);
  }

  const blackwellIds = ['rtx5090', 'rtx5080', 'rtx5070ti', 'rtx5070'];
  for (const id of blackwellIds) {
    const hw = byId(id);
    assert.equal(hw.architecture, 'Blackwell', `${id} 架构应为 Blackwell`);
    assert.equal(hw.decodeEngine.generation, '6th Gen NVDEC', `${id} 应标注 6th Gen NVDEC`);
    assert.match(hw.decodeEngine.specText, /6th Gen/, `${id} specText 应包含 6th Gen`);
  }
});

test('Dense 口径数值不混入稀疏翻倍', () => {
  for (const hw of HARDWARE_CATALOG) {
    const ratio = hw.int8Tops / hw.fp16Tflops;
    assert.ok(ratio > 1.5 && ratio < 4.5, `${hw.id} INT8/FP16 比值异常（${ratio.toFixed(2)}），疑似混入稀疏或 FP4 口径`);
  }
  near(byId('h100').fp16Tflops, 756.5, 1, 'H100 Dense FP16');
  assert.ok(byId('h100').fp16Tflops < 1000, 'H100 FP16 不得使用稀疏翻倍口径');
});

// ===========================================================================
// 二、输入归一化与模型预设
// ===========================================================================
test('非法与越界输入被安全归一化', () => {
  const normalized = normalizeCalculationInput({
    targetStreams: -5,
    width: 10,
    height: 99999,
    streamFps: 0,
    codec: 'vp9',
    modelId: 'not-exist',
    precision: 'fp8',
    decodeMode: 'magic',
    inferFps: -1,
    computeUtilization: 5,
    batchEfficiency: 0,
    postProcessOverhead: 9,
    vramSafetyRatio: 0.1,
    ringBufferSlots: 0,
    shmPixelFormat: 'yuv420',
    keyframeDecodeBackendPolicy: 'unknown',
  });
  assert.equal(normalized.targetStreams, 1);
  assert.equal(normalized.width, 320);
  assert.equal(normalized.height, 4320);
  assert.equal(normalized.streamFps, 1);
  assert.equal(normalized.codec, DEFAULT_CALCULATION_INPUT.codec);
  assert.equal(normalized.modelId, DEFAULT_CALCULATION_INPUT.modelId);
  assert.equal(normalized.precision, 'fp16');
  assert.equal(normalized.decodeMode, 'hardware_full');
  assert.equal(normalized.inferFps, 0.1);
  assert.equal(normalized.computeUtilization, 0.95);
  assert.equal(normalized.batchEfficiency, 0.3);
  assert.equal(normalized.postProcessOverhead, 0.5);
  assert.equal(normalized.vramSafetyRatio, 0.5);
  assert.equal(normalized.ringBufferSlots, 1);
  assert.equal(normalized.shmPixelFormat, 'nv12');
  assert.equal(normalized.keyframeDecodeBackendPolicy, 'platform_default');

  const fallback = normalizeCalculationInput(undefined);
  assert.deepEqual(fallback, DEFAULT_CALCULATION_INPUT);
});

test('模型预设覆盖 YOLO11 / YOLOv8 / 自定义并按 GFLOPs 换算', () => {
  const families = new Set(MODEL_PRESETS.map((item) => item.family));
  for (const family of ['yolo11', 'yolov8', 'custom']) {
    assert.ok(families.has(family), `缺少模型族 ${family}`);
  }
  const yolo11s = resolveModelPreset(normalizeCalculationInput({ modelId: 'yolo11s' }));
  assert.equal(yolo11s.gflopsAt640, 21.5);
  const yolov8s = resolveModelPreset(normalizeCalculationInput({ modelId: 'yolov8s' }));
  assert.equal(yolov8s.gflopsAt640, 28.6);
  assert.ok(yolov8s.gflopsAt640 > yolo11s.gflopsAt640, '同档位 YOLOv8 计算量应高于 YOLO11');

  const custom = resolveModelPreset(normalizeCalculationInput({ modelId: 'custom', customGflops: 120 }));
  assert.equal(custom.gflopsAt640, 120);
  assert.ok(custom.baseVramGB >= 0.5 && custom.baseVramGB <= 6, '自定义模型工作区显存应在合理区间');
});

// ===========================================================================
// 三、AI 推理算力维度（手工核算对拍）
// ===========================================================================
test('默认场景 AI 算力需求与单卡可用算力符合手工公式', () => {
  const input = normalizeCalculationInput({});
  const result = calculateGpuRequirements(input);
  // 单帧 21.5 GFLOPs × (640/640)² × 1 = 21.5；单路 = 21.5 × 5 / 1000 = 0.1075 TFLOPS
  assert.equal(result.summary.frameGflops, 21.5);
  assert.equal(result.summary.aiPerStreamDemand, 0.1075);
  assert.equal(result.summary.totalAiDemand, 3.44);
  // 有效系数 = 0.70 × 0.85 × (1 - 0.10) = 0.5355
  assert.equal(result.summary.effectiveComputeEfficiency, 0.5355);

  const t4 = result.evaluations.find((item) => item.hardware.id === 't4');
  // T4 Dense FP16 = 65 TFLOPS → 可用 65 × 0.5355 = 34.8075 → ⌊34.8075 / 0.1075⌋ = 323 路
  near(t4.ai.availableCompute, 65 * 0.5355, 0.01, 'T4 可用算力');
  assert.equal(t4.ai.maxStreams, Math.floor((65 * 0.5355) / 0.1075));
  assert.equal(t4.ai.maxStreams, 323);
  assert.equal(t4.ai.unit, 'TFLOPS');
});

test('推理输入尺寸、模型倍率与 INT8 精度驱动算力重算', () => {
  const base = evalHw('t4', { modelId: 'yolo11s', inputSize: 640, inferFps: 5, modelMultiplier: 1, precision: 'fp16' });
  const bigger = evalHw('t4', { modelId: 'yolo11s', inputSize: 1280, inferFps: 5, modelMultiplier: 1, precision: 'fp16' });
  near(bigger.ai.frameGflops, base.ai.frameGflops * 4, 0.01, '1280 输入单帧算力');
  assert.ok(bigger.ai.maxStreams < base.ai.maxStreams, '更大输入尺寸应降低单卡承载路数');

  const doubled = evalHw('t4', { modelId: 'yolo11s', inputSize: 640, inferFps: 5, modelMultiplier: 2, precision: 'fp16' });
  near(doubled.ai.frameGflops, base.ai.frameGflops * 2, 0.01, '模型倍率翻倍');
  assert.ok(doubled.ai.maxStreams < base.ai.maxStreams);

  const int8 = evalHw('t4', { modelId: 'yolo11s', inputSize: 640, inferFps: 5, modelMultiplier: 1, precision: 'int8' });
  assert.equal(int8.ai.unit, 'TOPS');
  assert.equal(int8.ai.rawCompute, byId('t4').int8Tops);
  assert.ok(int8.ai.maxStreams > base.ai.maxStreams, 'INT8 应比 FP16 承载更多路数');
});

test('模型倍率与显存工作区联动（模型越大显存占用越高）', () => {
  const small = evalHw('rtx4090', { modelId: 'yolo11n' });
  const large = evalHw('rtx4090', { modelId: 'yolo11x' });
  assert.ok(large.vram.modelWorkspaceGB > small.vram.modelWorkspaceGB, '大模型工作区显存应更高');
  assert.ok(large.vram.maxStreams < small.vram.maxStreams, '大模型显存维度承载路数应更低');
});

// ===========================================================================
// 四、视频解码维度（AC3）
// ===========================================================================
test('全帧硬解按像素速率换算等效 1080p30 路数', () => {
  const r = calculateGpuRequirements({ width: 1920, height: 1080, streamFps: 25, decodeComplexity: 1.0, decodeMode: 'hardware_full' });
  near(r.summary.fullFrameEquivPerStream, 25 / 30, 0.001, '1080p25 单路等效');
  assert.equal(r.summary.keyframeLoadFactor, 1);

  const uhd = calculateGpuRequirements({ width: 3840, height: 2160, streamFps: 30, decodeComplexity: 1.0, decodeMode: 'hardware_full' });
  near(uhd.summary.fullFrameEquivPerStream, 4, 0.001, '4K30 单路等效');

  const complex = calculateGpuRequirements({ width: 1920, height: 1080, streamFps: 25, decodeComplexity: 1.2, decodeMode: 'hardware_full' });
  near(complex.summary.fullFrameEquivPerStream, (25 / 30) * 1.2, 0.001, '高码率复杂度系数');

  const t4 = evalHw('t4', { width: 1920, height: 1080, streamFps: 25, codec: 'h264', decodeComplexity: 1.0, decodeMode: 'hardware_full' });
  // T4 H.264 基线 38 路 → ⌊38 / 0.8333⌋ = 45
  assert.equal(t4.decode.capacity1080p30, 38);
  assert.equal(t4.decode.maxStreams, 45);
  assert.equal(t4.decode.codecUnsupported, false);
  assert.equal(t4.decode.resolutionUnsupported, false);
});

test('H.264 / H.265 / AV1 按硬件解码矩阵分别校验', () => {
  const t4Av1 = evalHw('t4', { codec: 'av1', decodeMode: 'hardware_full' });
  assert.equal(t4Av1.decode.codecUnsupported, true);
  assert.equal(t4Av1.decode.maxStreams, 0);
  assert.equal(t4Av1.supported, false);
  assert.equal(t4Av1.bottleneck, 'unsupported_codec');
  assert.ok(t4Av1.decode.fullFrameFallbackCpuCores > 0, '不支持硬解时应给出全量软解核数');
  assert.equal(t4Av1.recommendedCards, null);

  const t4H265 = evalHw('t4', { codec: 'h265', decodeMode: 'hardware_full' });
  assert.equal(t4H265.decode.codecUnsupported, false);
  assert.equal(t4H265.decode.capacity1080p30, 44);

  for (const hw of HARDWARE_CATALOG) {
    assert.ok(
      hw.decodeCapacity1080p30.h265 >= hw.decodeCapacity1080p30.h264,
      `${hw.id} H.265 基线不应低于 H.264`,
    );
  }
});

test('单路分辨率超出硬解上限时判定为不可硬解（增卡无法解决）', () => {
  const uhd = { width: 7680, height: 4320, streamFps: 25, codec: 'h264', decodeMode: 'hardware_full' };
  const ada = evalHw('rtx4090', uhd);
  assert.equal(ada.decode.resolutionUnsupported, true, 'Ada H.264 上限 4096×4096，8K 应超限');
  assert.equal(ada.supported, false);
  assert.equal(ada.bottleneck, 'unsupported_resolution');

  const blackwell = evalHw('rtx5090', uhd);
  assert.equal(blackwell.decode.resolutionUnsupported, false, 'Blackwell H.264 上限 8192×8192，应可硬解');

  const rockchip = evalHw('rk3588', uhd);
  assert.equal(rockchip.decode.resolutionUnsupported, false, 'RK3588 H.264 上限 7680×4320，应可硬解');

  const rockchipAv1 = evalHw('rk3588', { ...uhd, codec: 'av1' });
  assert.equal(rockchipAv1.decode.resolutionUnsupported, true, 'RK3588 AV1 上限 4096×2304，8K 应超限');
});

test('仅关键帧硬解按 GOP 折减且随 GOP 缩短单调上升', () => {
  near(computeKeyframeLoadFactor(25, 5, 2), 0.04 + 0.96 * ((0.5 / 25) * 1.35), 1e-9, 'GOP=2s 折算系数');
  near(computeKeyframeLoadFactor(25, 5, 0.25), 0.04 + 0.96 * ((4 / 25) * 1.35), 1e-9, 'GOP=0.25s 折算系数');
  assert.equal(computeKeyframeLoadFactor(4, 1, 0.25), 1, '关键帧率等于源帧率时应收敛为全帧负载');

  let previous = 0;
  for (const gop of [30, 10, 4, 2, 1, 0.5, 0.25]) {
    const factor = computeKeyframeLoadFactor(25, 2, gop);
    assert.ok(factor >= 0.04 && factor <= 1, `折算系数越界：${factor}`);
    assert.ok(factor > previous, `GOP 缩短应提高负载系数（gop=${gop}）`);
    previous = factor;
  }
});

test('仅关键帧模式默认仅 rk_mpp 跳帧，ffmpeg_nvdec (CUVID) 与 jetson_gst 按全帧核算；显式指定策略后全平台跳帧', () => {
  const keyframeInput = { decodeMode: 'hardware_keyframe', gopSeconds: 2, streamFps: 25, inferFps: 0.5, codec: 'h264' };
  const fullInput = { ...keyframeInput, decodeMode: 'hardware_full' };

  // 默认 platform_default：ffmpeg_nvdec 与 jetson_gst 均按全帧硬解核算，仅 rk_mpp 跳帧折减
  const ada = evalHw('rtx4090', keyframeInput);
  const adaFull = evalHw('rtx4090', fullInput);
  assert.equal(ada.decode.defaultBackend, 'ffmpeg_nvdec');
  assert.equal(ada.decode.keyframeHardwareSupported, false);
  assert.equal(ada.decode.keyframeFallbackToFullFrame, true);
  assert.equal(ada.decode.effectiveKeyframeLoadFactor, 1, '默认 CUVID 应按全帧硬解核算');
  near(ada.decode.equivLoadPerStream, 25 / 30, 0.001, '默认 CUVID 单路等效应为全帧');
  assert.equal(ada.decode.maxStreams, adaFull.decode.maxStreams, '默认 CUVID 关键帧模式硬解上限应与全帧一致');

  const rockchip = evalHw('rk3588', keyframeInput);
  const rockchipFull = evalHw('rk3588', fullInput);
  assert.equal(rockchip.decode.defaultBackend, 'rk_mpp');
  assert.equal(rockchip.decode.keyframeHardwareSupported, true);
  assert.equal(rockchip.decode.keyframeFallbackToFullFrame, false);
  assert.ok(rockchip.decode.effectiveKeyframeLoadFactor < 1, 'rk_mpp 默认应应用关键帧折减');
  assert.ok(rockchip.decode.maxStreams > rockchipFull.decode.maxStreams, 'rk_mpp 关键帧折减应提高硬解承载路数');

  const jetson = evalHw('jetson_orin_nx_super_16g', keyframeInput);
  assert.equal(jetson.decode.defaultBackend, 'jetson_gst');
  assert.equal(jetson.decode.keyframeHardwareSupported, false);
  assert.equal(jetson.decode.keyframeFallbackToFullFrame, true);
  assert.equal(jetson.decode.effectiveKeyframeLoadFactor, 1, 'jetson_gst 不支持跳帧，应按全帧核算');
  near(jetson.decode.equivLoadPerStream, 25 / 30, 0.001, 'Jetson 关键帧模式单路等效应为全帧');

  // 显式指定 skip_frame_capable：所有平台启用跳帧折减
  for (const id of ['rtx4090', 'jetson_orin_nx_super_16g', 'rk3588']) {
    const override = evalHw(id, {
      ...keyframeInput,
      keyframeDecodeBackendPolicy: 'skip_frame_capable',
    });
    const full = evalHw(id, fullInput);
    assert.equal(override.decode.keyframeHardwareSupported, true, `${id} 指定跳帧策略后应启用硬解跳帧`);
    assert.equal(override.decode.keyframeFallbackToFullFrame, false, `${id} 指定跳帧策略后不应回退全帧`);
    assert.ok(override.decode.effectiveKeyframeLoadFactor < 1, `${id} 指定跳帧策略后应折减解码负载`);
    assert.ok(override.decode.maxStreams > full.decode.maxStreams, `${id} 指定跳帧策略后硬解上限应高于全帧`);
  }
});

test('128 路关键帧预设（keyframe_patrol_128ch）回归：RTX 4090 默认 CUVID 全帧核算与切换跳帧策略', () => {
  const preset = SCENARIO_PRESETS.find((item) => item.id === 'keyframe_patrol_128ch');
  assert.ok(preset, '缺少 128 路关键帧预设 keyframe_patrol_128ch');

  // 默认 platform_default 策略：RTX 4090 按全帧硬解核算（30 / (25/30) = 36 路，4 卡），溢出 92 路可单卡关键帧 CPU 软解兜底（5 核 / 全帧对照 66 核）
  const defaultResult = calculateGpuRequirements(preset.input);
  assert.equal(defaultResult.normalizedInput.keyframeDecodeBackendPolicy, 'platform_default');
  near(defaultResult.summary.decodeEquivPerStream, 25 / 30, 0.001, '默认策略摘要单路等效负载应为全帧');
  assert.ok(
    defaultResult.summary.skipFrameDecodeEquivPerStream !== null &&
      defaultResult.summary.skipFrameDecodeEquivPerStream < defaultResult.summary.decodeEquivPerStream,
    '摘要应并列提供硬解前跳帧后端折减后单路负载',
  );
  assert.ok(
    defaultResult.summary.skipFrameTotalDecodeEquiv1080p30 !== null &&
      defaultResult.summary.skipFrameTotalDecodeEquiv1080p30 < defaultResult.summary.totalDecodeEquiv1080p30,
    '摘要应并列提供硬解前跳帧后端折减后总负载',
  );

  const rtx4090 = defaultResult.evaluations.find((item) => item.hardware.id === 'rtx4090');
  assert.ok(rtx4090, '结果应包含 rtx4090');
  assert.equal(rtx4090.decode.keyframeHardwareSupported, false);
  assert.equal(rtx4090.decode.keyframeFallbackToFullFrame, true);
  assert.equal(rtx4090.decode.effectiveKeyframeLoadFactor, 1);
  assert.equal(rtx4090.decode.maxStreams, 36, '默认 CUVID 全帧硬解下 RTX 4090 单卡 H.265 解码上限应为 36 路');
  assert.equal(rtx4090.vram.maxStreams, 122, '默认 CUVID 完整表面下 RTX 4090 单卡显存上限应为 122 路');
  assert.equal(rtx4090.bottleneck, 'decode', '默认策略下 RTX 4090 主导瓶颈应为视频解码');
  assert.equal(rtx4090.recommendedCards, 4, '128 / 36 向上取整应需 4 卡');
  assert.equal(rtx4090.decode.canSingleCardWithCpuFallback, true, '单卡 AI 与混合显存充足时应支持单卡 CPU 软解兜底');
  assert.equal(rtx4090.decode.overflowStreamsOnSingleCard, 92, '单卡溢出路数应为 128 - 36 = 92 路');
  assert.equal(rtx4090.decode.fallbackUsesKeyframeSoftwareDecode, true);
  assert.equal(rtx4090.decode.fallbackCpuCores, 5, '92 路溢出关键帧软解应估算为 5 核');
  assert.equal(rtx4090.decode.fullFrameFallbackCpuCores, 66, '92 路溢出全帧软解对照应估算为 66 核');

  // 切换至 skip_frame_capable 策略：启用硬解前跳帧折减，RTX 4090 解码上限升至 546 路、1 卡即可覆盖
  const skipFrameResult = calculateGpuRequirements({
    ...preset.input,
    keyframeDecodeBackendPolicy: 'skip_frame_capable',
  });
  assert.ok(
    skipFrameResult.summary.totalDecodeEquiv1080p30 < defaultResult.summary.totalDecodeEquiv1080p30,
    '指定跳帧后端策略后摘要总解码负载应明显下降',
  );
  const rtx4090Skip = skipFrameResult.evaluations.find((item) => item.hardware.id === 'rtx4090');
  assert.ok(rtx4090Skip, '结果应包含 rtx4090');
  assert.equal(rtx4090Skip.decode.keyframeHardwareSupported, true);
  assert.equal(rtx4090Skip.decode.keyframeFallbackToFullFrame, false);
  assert.equal(rtx4090Skip.decode.maxStreams, 546, '启用硬解前跳帧策略后 RTX 4090 解码上限应为 546 路');
  assert.equal(rtx4090Skip.recommendedCards, 1, '启用硬解前跳帧策略后 RTX 4090 应仅需 1 卡');
});

test('纯 CPU 软解模式不占用硬解通道且不限制 GPU 卡数', () => {
  const sw = calculateGpuRequirements({ decodeMode: 'cpu_software', codec: 'h264', streamFps: 25, width: 1920, height: 1080 });
  const expectedCores = Math.ceil(32 * (25 / 30) * CPU_CORES_PER_1080P30_DECODE.h264);
  assert.equal(sw.summary.softwareDecodeTotalCpuCores, expectedCores);
  for (const evaluation of sw.evaluations) {
    assert.equal(evaluation.decode.maxStreams, null, `${evaluation.hardware.id} 软解模式不应限制硬解路数`);
    assert.equal(evaluation.decode.cardsRequired, null);
    assert.equal(evaluation.decode.requiredCpuCores, expectedCores);
    assert.notEqual(evaluation.bottleneck, 'decode', `${evaluation.hardware.id} 软解模式瓶颈不应为解码`);
    assert.equal(evaluation.decode.codecUnsupported, false, '软解模式不应因缺少硬解引擎判为不支持');
  }
  assert.ok(sw.summary.supportedCount > 0);
});

test('CPU 软解核数按编码格式区分（H.264 < H.265 < AV1）', () => {
  assert.ok(CPU_CORES_PER_1080P30_DECODE.h264 < CPU_CORES_PER_1080P30_DECODE.h265);
  assert.ok(CPU_CORES_PER_1080P30_DECODE.h265 < CPU_CORES_PER_1080P30_DECODE.av1);
  assert.equal(estimateSoftwareDecodeCpuCores(0, 1, 'h264'), 0);
  assert.equal(estimateSoftwareDecodeCpuCores(10, 0, 'h264'), 0);
  assert.equal(estimateSoftwareDecodeCpuCores(10, 1, 'h264'), 5);
  assert.equal(estimateSoftwareDecodeCpuCores(10, 1, 'av1'), 12);
});

test('单 NVDEC 消费卡高路数场景识别解码短板并给出 CPU 软解兜底', () => {
  const evaluation = evalHw('rtx4090', {
    targetStreams: 64,
    width: 1920,
    height: 1080,
    streamFps: 25,
    codec: 'h264',
    decodeComplexity: 1.0,
    decodeMode: 'hardware_full',
    modelId: 'yolo11n',
    inferFps: 2,
  });
  // 单 NVDEC：H.264 基线 25 路 → ⌊25 / 0.8333⌋ = 30 路
  assert.equal(evaluation.decode.capacity1080p30, 25);
  assert.equal(evaluation.decode.maxStreams, 30);
  assert.ok(evaluation.ai.maxStreams >= 64, '该场景 AI 算力应足以单卡承载');
  assert.ok(evaluation.vram.maxStreams >= 64, '该场景显存应足以单卡承载');
  assert.equal(evaluation.bottleneck, 'decode', '解码应成为主导瓶颈');
  assert.equal(evaluation.effectiveMaxStreams, 30);
  assert.equal(evaluation.recommendedCards, 3, '建议卡数 = ⌈64 / 30⌉ = 3');
  assert.equal(evaluation.decode.canSingleCardWithCpuFallback, true, '单卡 AI/显存可承载时应支持 CPU 兜底');
  assert.equal(evaluation.decode.overflowStreamsOnSingleCard, 34, '单卡溢出 = 64 - 30 = 34 路');
  assert.equal(
    evaluation.decode.fallbackCpuCores,
    Math.ceil(34 * (25 / 30) * CPU_CORES_PER_1080P30_DECODE.h264),
    '溢出软解核数应按溢出等效负载估算',
  );
  assert.equal(evaluation.decode.minCardsWithoutDecodeBottleneck, 1);
  assert.equal(evaluation.decode.requiredCpuCores, 0, '按建议多卡全硬解部署时不应再要求 CPU 兜底');
});

test('边缘盒子轻量巡检预设切换 AV1：保留 RK3588 理论吞吐与软解核数并排除出可部署推荐', () => {
  const edgePreset = SCENARIO_PRESETS.find((item) => item.id === 'edge_box_8ch');
  assert.ok(edgePreset, '缺少边缘盒子轻量巡检预设 edge_box_8ch');

  const result = calculateGpuRequirements({
    ...edgePreset.input,
    codec: 'av1',
  });

  assert.equal(result.summary.pipelineCompatibility.codec, 'av1');
  assert.equal(result.summary.pipelineCompatibility.supported, false);
  assert.equal(result.summary.pipelineCompatibility.probeSupported, false);
  assert.equal(result.summary.pipelineCompatibility.workerSupported, false);
  assert.ok(result.summary.pipelineCompatibility.theoreticalHardwareCount > 0, '应保留芯片理论可承载型号统计');
  assert.equal(result.summary.supportedCount, 0, '当前项目未接入 AV1，可部署硬件数必须为 0');

  const expectedSwCores = Math.ceil(8 * (25 / 30) * CPU_CORES_PER_1080P30_DECODE.av1);
  assert.equal(result.summary.softwareDecodeTotalCpuCores, expectedSwCores, '应保留全量 AV1 软解核数参考');

  const rk3588 = result.evaluations.find((item) => item.hardware.id === 'rk3588');
  assert.ok(rk3588, '结果应包含 RK3588');
  assert.equal(rk3588.decode.maxStreams, 9, 'RK3588 8 路 1080p30 AV1 按 25fps 折算理论承载应为 9 路');
  assert.equal(rk3588.effectiveMaxStreams, 9, 'RK3588 理论单卡承载上限应保留为 9 路');
  assert.equal(rk3588.theoreticalCards, 1, 'RK3588 理论所需卡数应保留为 1');
  assert.equal(rk3588.theoreticalTotalTdpWatts, 15, 'RK3588 理论总功耗应保留为 15W');
  assert.equal(rk3588.hardwareSupported, true, 'RK3588 芯片物理能力可承载该负载');
  assert.equal(rk3588.theoreticalBottleneck, 'decode');
  assert.equal(rk3588.pipelineSupported, false, '当前项目视频链路尚未接入 AV1');
  assert.equal(rk3588.supported, false, '当前项目无法接入时不得标记为可部署');
  assert.equal(rk3588.bottleneck, 'pipeline_unsupported_codec');
  assert.equal(rk3588.recommendedCards, null, '不可接入方案不得输出可部署建议卡数');
  assert.equal(rk3588.totalTdpWatts, null);
  assert.equal(rk3588.decode.fallbackCpuCores, 0);
  assert.equal(rk3588.decode.fullFrameFallbackCpuCores, 0);

  const t4 = result.evaluations.find((item) => item.hardware.id === 't4');
  assert.ok(t4, '结果应包含 T4');
  assert.equal(t4.hardwareSupported, false);
  assert.equal(t4.pipelineSupported, false);
  assert.equal(t4.supported, false);
  assert.equal(t4.bottleneck, 'unsupported_codec');
  assert.equal(t4.theoreticalCards, null);
  assert.equal(t4.decode.fullFrameFallbackCpuCores, expectedSwCores, '缺少硬解的卡应保留全帧软解核数');

  assert.equal(result.recommendations.balanced, null, 'AV1 场景不得输出综合均衡可部署推荐');
  assert.equal(result.recommendations.powerEfficient, null, 'AV1 场景绝不可将 RK3588 列为最低功耗可部署推荐');
  assert.equal(result.recommendations.highDensity, null, 'AV1 场景不得输出高密可部署推荐');
});

test('纯 CPU 软解模式切换 AV1：保留理论卡数与软解核数但因探测在软解前拒绝保持不可接入', () => {
  const result = calculateGpuRequirements({
    targetStreams: 16,
    width: 1920,
    height: 1080,
    streamFps: 25,
    codec: 'av1',
    decodeMode: 'cpu_software',
    modelId: 'yolo11n',
    inferFps: 2,
    precision: 'int8',
  });

  const expectedCores = Math.ceil(16 * (25 / 30) * CPU_CORES_PER_1080P30_DECODE.av1);
  assert.equal(result.summary.pipelineCompatibility.supported, false);
  assert.equal(result.summary.pipelineCompatibility.softwareDecodeSupported, false);
  assert.equal(result.summary.softwareDecodeTotalCpuCores, expectedCores);
  assert.equal(result.summary.supportedCount, 0, '探测失败发生在软解兜底前，软解模式亦不可部署 AV1');
  assert.equal(result.recommendations.balanced, null);
  assert.equal(result.recommendations.powerEfficient, null);
  assert.equal(result.recommendations.highDensity, null);

  for (const id of ['rk3588', 't4', 'l4']) {
    const ev = result.evaluations.find((item) => item.hardware.id === id);
    assert.ok(ev, `缺少 ${id}`);
    assert.equal(ev.decode.maxStreams, null);
    assert.equal(ev.decode.requiredCpuCores, expectedCores, `${id} 应保留 AV1 软解所需物理核数`);
    assert.equal(ev.hardwareSupported, true, `${id} 在软解模式下芯片理论应可承载`);
    assert.ok(ev.theoreticalCards !== null && ev.theoreticalCards >= 1, `${id} 应保留理论卡数`);
    assert.equal(ev.theoreticalTotalTdpWatts, ev.theoreticalCards * ev.hardware.tdpWatts);
    assert.equal(ev.pipelineSupported, false);
    assert.equal(ev.supported, false);
    assert.equal(ev.recommendedCards, null);
    assert.equal(ev.bottleneck, 'pipeline_unsupported_codec');
  }
});

test('帧供给冲突：推理频率超出源帧率或关键帧供给时暂停推荐', () => {
  const overStream = normalizeCalculationInput({ streamFps: 25, inferFps: 30, decodeMode: 'hardware_full' });
  const conflictA = detectFrameSupplyConflict(overStream);
  assert.ok(conflictA, '推理 FPS 超出源帧率应报冲突');
  assert.equal(conflictA.kind, 'stream_fps_exceeded');
  assert.equal(conflictA.maxAvailableFps, 25);

  const keyframe = normalizeCalculationInput({ streamFps: 25, inferFps: 5, gopSeconds: 2, decodeMode: 'hardware_keyframe' });
  const conflictB = detectFrameSupplyConflict(keyframe);
  assert.ok(conflictB, '关键帧供给不足应报冲突');
  assert.equal(conflictB.kind, 'keyframe_rate_exceeded');
  assert.equal(conflictB.maxAvailableFps, 0.5);

  assert.equal(detectFrameSupplyConflict(normalizeCalculationInput({ streamFps: 25, inferFps: 5, gopSeconds: 2 })), null);

  const result = calculateGpuRequirements({ streamFps: 25, inferFps: 30 });
  assert.ok(result.summary.frameSupplyConflict);
  for (const evaluation of result.evaluations) {
    assert.equal(evaluation.supported, false, `${evaluation.hardware.id} 帧供给冲突时不应判为可用`);
    assert.equal(evaluation.recommendedCards, null);
  }
  assert.equal(result.recommendations.balanced, null, '冲突时应暂停推荐');
  assert.equal(result.recommendations.highDensity, null);
  assert.equal(result.recommendations.powerEfficient, null);
});

test('分后端帧供给冲突：默认策略下仅 RKMPP 冲突，NVIDIA CUVID 与 Jetson 按全帧正常推荐；切换跳帧策略后全局冲突', () => {
  const result = calculateGpuRequirements({
    targetStreams: 8,
    decodeMode: 'hardware_keyframe',
  });

  // 25 FPS / 2s GOP / 5 FPS 推理：默认策略下仅 rk_mpp 启用硬解前跳帧（0.5 FPS < 5 FPS）触发关键帧供给冲突
  const rk3588 = result.evaluations.find((item) => item.hardware.id === 'rk3588');
  assert.ok(rk3588, '结果缺少 rk3588');
  assert.ok(rk3588.frameSupplyConflict, 'rk3588 默认启用跳帧应触发单硬件帧供给冲突');
  assert.equal(rk3588.frameSupplyConflict.kind, 'keyframe_rate_exceeded');
  assert.equal(rk3588.frameSupplyConflict.maxAvailableFps, 0.5);
  assert.equal(rk3588.bottleneck, 'insufficient_frame_supply');
  assert.equal(rk3588.supported, false);
  assert.equal(rk3588.recommendedCards, null);

  // NVIDIA 默认 ffmpeg_nvdec (CUVID) 与 Jetson jetson_gst 均按全帧解码（源帧率上限 25 FPS >= 5 FPS），无冲突且可单卡承载
  for (const id of ['rtx4090', 't4', 'jetson_orin_nx_super_16g']) {
    const ev = result.evaluations.find((item) => item.hardware.id === id);
    assert.ok(ev, `结果缺少 ${id}`);
    assert.equal(ev.frameSupplyConflict, null, `${id} 按全帧解码不应触发关键帧供给冲突`);
    assert.equal(ev.decode.keyframeFallbackToFullFrame, true);
    assert.equal(ev.supported, true);
    assert.equal(ev.recommendedCards, 1);
  }
  const orinNx = result.evaluations.find((item) => item.hardware.id === 'jetson_orin_nx_super_16g');
  assert.equal(orinNx.decode.maxStreams, 13, 'Orin NX 11/(25/30)=13.2 应承载 13 路硬解');

  assert.equal(result.summary.frameSupplyConflict, null, '存在可用全帧后端时不应触发全局冲突暂停');
  assert.ok(result.summary.partialFrameSupplyConflict, '应记录局部后端帧供给冲突');
  assert.equal(result.summary.partialFrameSupplyConflict.kind, 'keyframe_rate_exceeded');
  assert.equal(result.summary.frameSupplyConflictCount, 1, '默认策略下仅 rk3588 触发局部帧供给冲突');
  assert.ok(result.recommendations.balanced, '三类推荐应保留可行全帧后端方案');
  assert.equal(result.recommendations.balanced.evaluation.decode.keyframeFallbackToFullFrame, true);
  assert.ok(result.recommendations.powerEfficient);
  assert.equal(result.recommendations.powerEfficient.evaluation.decode.keyframeFallbackToFullFrame, true);
  assert.ok(result.recommendations.highDensity);
  assert.equal(result.recommendations.highDensity.evaluation.decode.keyframeFallbackToFullFrame, true);

  // 切换至 skip_frame_capable：全部硬件后端均启用硬解前跳帧，触发全局关键帧供给冲突并暂停推荐
  const globalConflict = calculateGpuRequirements({
    targetStreams: 8,
    decodeMode: 'hardware_keyframe',
    keyframeDecodeBackendPolicy: 'skip_frame_capable',
  });
  assert.ok(globalConflict.summary.frameSupplyConflict, '全平台跳帧策略下 5 FPS > 0.5 FPS 应触发全局冲突');
  assert.equal(globalConflict.summary.frameSupplyConflict.kind, 'keyframe_rate_exceeded');
  assert.equal(globalConflict.summary.partialFrameSupplyConflict, null);
  assert.equal(globalConflict.summary.supportedCount, 0);
  assert.equal(globalConflict.recommendations.balanced, null);
  assert.equal(globalConflict.recommendations.powerEfficient, null);
  assert.equal(globalConflict.recommendations.highDensity, null);
});

test('浮点取整边界：解码、AI 算力、显存与 CPU 软解核数精确覆盖恰好满载与略超容量', () => {
  // 1) 视频解码：57 路 1080p25 H.264 全帧硬解、复杂度 0.8 下 T4 38 / ((25/30)*0.8) 数学恰好 57
  const t4ExactDecode = evalHw('t4', {
    targetStreams: 57,
    width: 1920,
    height: 1080,
    streamFps: 25,
    codec: 'h264',
    decodeComplexity: 0.8,
    decodeMode: 'hardware_full',
  });
  assert.equal(t4ExactDecode.decode.maxStreams, 57, 'T4 恰好满载时硬解上限应精确为 57 路');
  assert.equal(t4ExactDecode.recommendedCards, 1, '恰好 57 路时应仅需 1 张 T4');
  assert.equal(t4ExactDecode.decode.overflowStreamsOnSingleCard, 0, '恰好满载时不应产生单卡溢出路数');
  assert.equal(t4ExactDecode.decode.fallbackCpuCores, 0, '恰好满载时不应提示软解核数');

  const t4OverStreams = evalHw('t4', {
    targetStreams: 58,
    width: 1920,
    height: 1080,
    streamFps: 25,
    codec: 'h264',
    decodeComplexity: 0.8,
    decodeMode: 'hardware_full',
  });
  assert.equal(t4OverStreams.decode.maxStreams, 57);
  assert.equal(t4OverStreams.recommendedCards, 2, '58 路超出 57 路单卡上限应严格进位为 2 卡');

  const t4OverFps = evalHw('t4', {
    targetStreams: 57,
    width: 1920,
    height: 1080,
    streamFps: 25.01,
    codec: 'h264',
    decodeComplexity: 0.8,
    decodeMode: 'hardware_full',
  });
  assert.equal(t4OverFps.decode.maxStreams, 56, 'streamFps=25.01 略超容量时应降为 56 路');
  assert.equal(t4OverFps.recommendedCards, 2, 'streamFps=25.01 时 57 路应严格进位为 2 卡');

  // 2) AI 算力：T4 FP16=65，有效系数 0.6×0.8×(1-0.1)=0.432，可用 28.08 / (60×9/1000=0.54) 数学恰好 52
  const aiBase = {
    modelId: 'custom',
    customGflops: 60,
    inputSize: 640,
    modelMultiplier: 1,
    inferFps: 9,
    precision: 'fp16',
    computeUtilization: 0.6,
    batchEfficiency: 0.8,
    postProcessOverhead: 0.1,
    decodeMode: 'cpu_software',
  };
  const t4ExactAi = evalHw('t4', { ...aiBase, targetStreams: 52 });
  assert.equal(t4ExactAi.ai.maxStreams, 52, 'AI 算力恰好满载时应精确为 52 路（不受 IEEE-754 51.99999999999999 误截断）');
  assert.equal(t4ExactAi.recommendedCards, 1);

  const t4OverAiStreams = evalHw('t4', { ...aiBase, targetStreams: 53 });
  assert.equal(t4OverAiStreams.recommendedCards, 2, 'AI 略超 1 路应进位为 2 卡');

  const t4OverAiFps = evalHw('t4', { ...aiBase, targetStreams: 52, inferFps: 9.01 });
  assert.equal(t4OverAiFps.ai.maxStreams, 51, 'inferFps=9.01 略超容量应降至 51 路');
  assert.equal(t4OverAiFps.recommendedCards, 2);

  // 3) 显存容量：RTX 5070 12GB × 0.7 - 0.8 = 7.6GB，yolov8s 工作区 1.0GB，剩余 6.6GB / (0.125 + 0.04 = 0.165) 数学恰好 40
  const vramBase = {
    modelId: 'yolov8s',
    inputSize: 640,
    modelMultiplier: 1,
    precision: 'fp16',
    width: 1920,
    height: 1080,
    streamFps: 10,
    inferFps: 1,
    codec: 'h264',
    decodeMode: 'hardware_full',
    vramSafetyRatio: 0.7,
  };
  const rtxExactVram = evalHw('rtx5070', { ...vramBase, targetStreams: 40 });
  assert.equal(rtxExactVram.vram.maxStreams, 40, '显存恰好满载时应精确为 40 路（不受 IEEE-754 39.99999999999999 误截断）');
  assert.equal(rtxExactVram.bottleneck, 'vram');
  assert.equal(rtxExactVram.recommendedCards, 1);

  const rtxOverVramStreams = evalHw('rtx5070', { ...vramBase, targetStreams: 41 });
  assert.equal(rtxOverVramStreams.recommendedCards, 2, '显存略超 1 路应进位为 2 卡');

  const rtxOverVramRatio = evalHw('rtx5070', { ...vramBase, targetStreams: 40, vramSafetyRatio: 0.69 });
  assert.ok(rtxOverVramRatio.vram.maxStreams < 40, '安全水位下调至 69% 时显存上限应低于 40 路');
  assert.equal(rtxOverVramRatio.recommendedCards, 2);

  // 4) CPU 软解核数：6 × (25/30) × 0.8 × 0.5 数学恰好 2.0；复杂度 0.81 略超应进位为 3
  assert.equal(estimateSoftwareDecodeCpuCores(6, (25 / 30) * 0.8, 'h264'), 2);
  assert.equal(estimateSoftwareDecodeCpuCores(6, (25 / 30) * 0.81, 'h264'), 3);
});

// ===========================================================================
// 五、显存 / 统一内存与共享内存（AC4）
// ===========================================================================
test('独立显卡与边缘统一内存的显存预算模型区分正确', () => {
  const discrete = evalHw('t4', {});
  assert.equal(discrete.vram.isUnifiedMemory, false);
  assert.equal(discrete.vram.ringBufferPerStreamGB, 0, '独立显卡 RingBuffer 应单列宿主机预算');
  // 16GB × 0.85 - 0.8GB 驱动上下文 = 12.8GB
  assert.equal(discrete.vram.perChipUsableGB, 12.8);
  assert.equal(discrete.vram.osReserveGB, 0.8);

  const edge = evalHw('jetson_orin_nano_super_8g', {});
  assert.equal(edge.vram.isUnifiedMemory, true);
  assert.ok(edge.vram.ringBufferPerStreamGB > 0, '统一内存设备应将本地 RingBuffer 计入单路内存');
  // 8GB × 0.2 = 1.6 → 夹取到下限 2.0GB
  assert.equal(edge.vram.osReserveGB, 2);
  assert.equal(edge.vram.perChipUsableGB, 4.8);

  const agx = evalHw('jetson_agx_orin_64g', {});
  assert.equal(agx.vram.osReserveGB, 6, '64GB 统一内存基础预留应封顶 6GB');
});

test('RingBuffer 共享内存按 NV12 / BGR24 与 1.25 余量核算', () => {
  const input = normalizeCalculationInput({ width: 1920, height: 1080, ringBufferSlots: 30, targetStreams: 32 });
  const shm = estimateHostSharedMemory(input);
  const frameNv12 = 1920 * 1080 * 1.5;
  assert.equal(shm.frameSizeBytesNv12, frameNv12);
  assert.equal(shm.frameSizeBytesBgr24, frameNv12 * 2);
  assert.equal(shm.pixelFormat, 'nv12');
  assert.equal(shm.bytesPerPixel, 1.5);
  assert.equal(shm.safetyMarginRatio, 1.25);
  near(shm.perStreamRawGB, (frameNv12 * 30) / 1024 ** 3, 0.001, 'NV12 单路原始占用');
  near(shm.recommendedGB, (frameNv12 * 30 * 32 * 1.25) / 1024 ** 3, 0.01, 'NV12 全局建议容量');
  near(shm.bgr24RecommendedGB, shm.nv12RecommendedGB * 2, 0.02, 'BGR24 应为 NV12 的 2 倍');

  const bgr = estimateHostSharedMemory(normalizeCalculationInput({ shmPixelFormat: 'bgr24' }));
  assert.equal(bgr.pixelFormat, 'bgr24');
  assert.equal(bgr.bytesPerPixel, 3);
  near(bgr.recommendedGB, shm.bgr24RecommendedGB, 0.01, '切换像素格式后建议容量应与 BGR24 参考一致');

  const moreSlots = estimateHostSharedMemory(normalizeCalculationInput({ ringBufferSlots: 60 }));
  near(moreSlots.recommendedGB, shm.recommendedGB * 2, 0.02, '槽位翻倍应使共享内存翻倍');
});

test('单颗芯片装不下模型时判定为显存不可用（多芯不互通）', () => {
  const evaluation = evalHw('a16', {
    modelId: 'yolo11x',
    modelMultiplier: 8,
    inputSize: 1280,
    precision: 'fp16',
    targetStreams: 8,
  });
  assert.equal(evaluation.vram.chipCount, 4);
  assert.equal(evaluation.vram.perChipTotalGB, 16);
  assert.equal(evaluation.vram.modelFitsSingleChip, false, '单颗 16GB 芯片应装不下放大后的模型工作区');
  assert.equal(evaluation.vram.maxStreams, 0);
  assert.equal(evaluation.supported, false);
  assert.equal(evaluation.recommendedCards, null);
});

test('多芯片板卡逐颗独立取整后再汇总', () => {
  const evaluation = evalHw('a16', {});
  assert.equal(evaluation.vram.chipCount, 4);
  // 单芯 H.264 基线 36 路 → ⌊36 / 0.8333⌋ = 43 → × 4 芯 = 172
  assert.equal(evaluation.decode.maxStreams, 43 * 4);
  assert.equal(evaluation.ai.maxStreams % 4, 0, 'AI 承载路数应为芯片数整数倍');
  assert.equal(evaluation.vram.maxStreams % 4, 0, '显存承载路数应为芯片数整数倍');
});

// ===========================================================================
// 六、三维度木桶短板与推荐排序（AC4）
// ===========================================================================
test('建议卡数由三维度木桶短板向上取整决定', () => {
  const result = calculateGpuRequirements({});
  for (const evaluation of result.evaluations) {
    const dims = [evaluation.ai.maxStreams, evaluation.vram.maxStreams];
    if (evaluation.decode.maxStreams !== null) dims.push(evaluation.decode.maxStreams);
    const expectedMax = Math.min(...dims);
    assert.equal(evaluation.effectiveMaxStreams, expectedMax, `${evaluation.hardware.id} 单卡承载应为三维度最小值`);
    if (evaluation.supported) {
      assert.equal(
        evaluation.recommendedCards,
        Math.ceil(result.normalizedInput.targetStreams / expectedMax),
        `${evaluation.hardware.id} 建议卡数应向上取整`,
      );
      assert.ok(['ai', 'decode', 'vram'].includes(evaluation.bottleneck));
      assert.equal(evaluation.totalTdpWatts, evaluation.recommendedCards * evaluation.hardware.tdpWatts);
      assert.ok(evaluation.headroomPercent >= 0 && evaluation.headroomPercent < 100);
    } else {
      assert.equal(evaluation.recommendedCards, null);
    }
  }
  assert.equal(result.summary.supportedCount + result.summary.unsupportedCount, HARDWARE_CATALOG.length);
});

test('参数变更实时驱动承载路数与推荐方案变化', () => {
  const light = calculateGpuRequirements({ targetStreams: 8, modelId: 'yolo11n', inferFps: 2, precision: 'int8' });
  const heavy = calculateGpuRequirements({ targetStreams: 128, modelId: 'yolo11x', inferFps: 10, precision: 'fp16' });
  const lightCaps = light.evaluations.map((item) => item.effectiveMaxStreams);
  const heavyCaps = heavy.evaluations.map((item) => item.effectiveMaxStreams);
  assert.notDeepEqual(lightCaps, heavyCaps, '负载变化应改变单卡承载能力');
  assert.ok(
    (heavy.recommendations.highDensity?.evaluation.recommendedCards ?? 0)
      >= (light.recommendations.highDensity?.evaluation.recommendedCards ?? 0),
    '重负载不应减少所需卡数',
  );
});

test('推荐方案满足各自排序语义且均来自可用硬件', () => {
  for (const scenario of SCENARIO_PRESETS) {
    const result = calculateGpuRequirements(scenario.input);
    const eligible = result.evaluations.filter((item) => item.supported && item.recommendedCards !== null);
    if (eligible.length === 0) {
      assert.equal(result.recommendations.balanced, null, `${scenario.id} 无可用方案时应返回空推荐`);
      continue;
    }
    const { balanced, powerEfficient, highDensity } = result.recommendations;
    for (const item of [balanced, powerEfficient, highDensity]) {
      assert.ok(item, `${scenario.id} 应给出三类推荐`);
      assert.equal(item.evaluation.supported, true);
      assert.ok(item.reason && item.reasonEn, '推荐理由需中英双语文案');
      assert.ok(eligible.includes(item.evaluation));
    }
    const minCards = Math.min(...eligible.map((item) => item.recommendedCards));
    const minTdp = Math.min(...eligible.map((item) => item.totalTdpWatts));
    assert.equal(highDensity.evaluation.recommendedCards, minCards, `${scenario.id} 高密推荐应取最少卡数`);
    assert.equal(powerEfficient.evaluation.totalTdpWatts, minTdp, `${scenario.id} 高能效推荐应取最低总功耗`);
    assert.ok(balanced.evaluation.recommendedCards >= minCards);
  }
});

test('评估结果按可用优先、卡数升序排序', () => {
  const result = calculateGpuRequirements({ targetStreams: 64 });
  let seenUnsupported = false;
  let previousCards = 0;
  for (const evaluation of result.evaluations) {
    if (!evaluation.supported) {
      seenUnsupported = true;
      continue;
    }
    assert.equal(seenUnsupported, false, '不可用硬件应排在可用硬件之后');
    assert.ok(evaluation.recommendedCards >= previousCards, '可用硬件应按建议卡数升序');
    previousCards = evaluation.recommendedCards;
  }
});

test('场景预设参数合法且覆盖边缘 / 关键帧 / 4K 多模型场景', () => {
  const ids = SCENARIO_PRESETS.map((item) => item.id);
  assert.ok(ids.includes('edge_box_8ch'));
  assert.ok(ids.includes('keyframe_patrol_128ch'));
  assert.ok(ids.includes('uhd_4k_multimodel_16ch'));
  for (const preset of SCENARIO_PRESETS) {
    assert.ok(preset.name && preset.nameEn && preset.description && preset.descriptionEn, `${preset.id} 缺少中英文文案`);
    const normalized = normalizeCalculationInput(preset.input);
    assert.deepEqual(normalized, preset.input, `${preset.id} 预设参数必须已归一化`);
  }
  const keyframePreset = SCENARIO_PRESETS.find((item) => item.id === 'keyframe_patrol_128ch');
  assert.equal(keyframePreset.input.decodeMode, 'hardware_keyframe');
  const uhdPreset = SCENARIO_PRESETS.find((item) => item.id === 'uhd_4k_multimodel_16ch');
  assert.equal(uhdPreset.input.width, 3840);
  assert.ok(uhdPreset.input.modelMultiplier > 1);
});

test('公式拆解输出六步透明公式明细', () => {
  const result = calculateGpuRequirements({});
  assert.deepEqual(
    result.formulaBreakdown.map((step) => step.id),
    ['ai_demand', 'compute_efficiency', 'decode_load', 'vram_budget', 'bottleneck_rule', 'host_shm'],
  );
  for (const step of result.formulaBreakdown) {
    assert.ok(step.title && step.titleEn, `${step.id} 缺少中英文标题`);
    assert.ok(step.formula && step.substitution && step.result, `${step.id} 缺少公式 / 代入 / 结果`);
    assert.ok(step.note && step.noteEn, `${step.id} 缺少中英文说明`);
  }
});

test('每款硬件均输出三维度明细与宿主机共享内存参考', () => {
  const result = calculateGpuRequirements({ targetStreams: 16 });
  assert.ok(result.summary.hostSharedMemory.recommendedGB > 0);
  for (const evaluation of result.evaluations) {
    assert.ok(evaluation.ai.perStreamDemand >= 0);
    assert.ok(evaluation.decode.equivLoadPerStream > 0);
    assert.ok(evaluation.vram.perStreamGB >= 0);
    assert.ok(Number.isFinite(evaluation.decode.fallbackCpuCores));
    assert.ok(Number.isFinite(evaluation.decode.fullFrameFallbackCpuCores));
  }
});

// ===========================================================================
// 七、路由注册与真实组件 SSR 渲染（AC1 / AC5）
// ===========================================================================

// 页面 SSR 渲染辅助：显式指定语言，避免受宿主 Node navigator 默认语言影响，并断言零控制台告警
function renderPage(language) {
  const pageModule = loadModule('./pages/gpu-calculator/index.tsx', entry);
  assert.equal(typeof pageModule.default, 'function', '页面应导出默认组件');
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const originalWarn = console.warn;
  const originalError = console.error;
  const capturedLogs = [];
  const capture = (level) => (...args) => {
    capturedLogs.push({ level, text: util.format(...args), args });
  };
  Object.defineProperty(globalThis, 'navigator', {
    value: { language, languages: [language] },
    configurable: true,
    writable: true,
  });
  console.warn = capture('warn');
  console.error = capture('error');
  let html = '';
  try {
    html = ReactDOMServer.renderToStaticMarkup(React.createElement(pageModule.default));
  } finally {
    console.warn = originalWarn;
    console.error = originalError;
    if (descriptor) {
      Object.defineProperty(globalThis, 'navigator', descriptor);
    } else {
      delete globalThis.navigator;
    }
  }
  const warningLogs = [];
  for (const log of capturedLogs) {
    if (/deprecated|Warning:/i.test(log.text)) {
      warningLogs.push(`[console.${log.level}] ${log.text}`);
    } else if (log.level === 'error') {
      originalError(...log.args);
    } else {
      originalWarn(...log.args);
    }
  }
  assert.deepEqual(
    warningLogs,
    [],
    `页面 SSR 渲染（${language}）不应输出 React / Ant Design 废弃或 Warning 告警：\n${warningLogs.join('\n')}`,
  );
  return html;
}

const umircSource = read('../.umirc.ts');
const headerSource = read('components/Header.tsx');
const pageTsx = read('pages/gpu-calculator/index.tsx');
const pageCss = read('pages/gpu-calculator/index.css');

test('.umirc.ts 注册 /gpu-calculator 路由并兼容历史路径', () => {
  assert.match(umircSource, /path:\s*'\/gpu-calculator'/, '缺少 /gpu-calculator 路由');
  assert.match(umircSource, /component:\s*'\.\/gpu-calculator'/, '路由组件应指向 ./gpu-calculator');
  assert.match(
    umircSource,
    /path:\s*'\/admin\/gpu-calculator'[\s\S]{0,80}redirect:\s*'\/gpu-calculator'/,
    '历史路径应重定向到新路由',
  );
});

test('顶栏入口指向 /gpu-calculator 且使用站内路由', () => {
  assert.match(headerSource, /<Link[\s\S]{0,200}to="\/gpu-calculator"/, '顶栏应使用 Link 跳转到 /gpu-calculator');
  const linkBlock = headerSource.match(/<Link[\s\S]{0,400}to="\/gpu-calculator"[\s\S]{0,400}?<\/Link>/);
  assert.ok(linkBlock, '未找到算力计算器入口');
  assert.ok(!/target="_blank"/.test(linkBlock[0]), '入口不应再以新窗口打开（否则激活态失效）');
  assert.match(headerSource, /isActive\('\/gpu-calculator'\)/, '应计算激活态');
});

test('页面样式仅使用 --app-* 令牌且覆盖多断点响应式', () => {
  assert.ok(!/#[0-9a-fA-F]{3,8}\b/.test(pageCss), 'index.css 不得出现硬编码十六进制颜色');
  assert.ok(!/\brgba?\(|\bhsla?\(/.test(pageCss), 'index.css 不得出现硬编码 rgb/hsl 颜色');
  const tokenCount = (pageCss.match(/var\(--app-/g) || []).length;
  assert.ok(tokenCount >= 100, `--app-* 令牌引用过少（${tokenCount}）`);
  for (const breakpoint of ['1240px', '1024px', '768px', '576px']) {
    assert.ok(pageCss.includes(`max-width: ${breakpoint}`), `缺少 ${breakpoint} 响应式断点`);
  }
});

test('页面复用 DESIGN.md 规定的共享组件', () => {
  for (const component of ['PageHeader', 'AppToolbar', 'AppButton', 'StatusBadge']) {
    assert.match(pageTsx, new RegExp(`\\b${component}\\b`), `页面应复用共享组件 ${component}`);
  }
  assert.match(pageTsx, /from '@\/components\/common'/, '应从 @/components/common 引入共享组件');
  assert.match(pageTsx, /from '@\/i18n\/tr'/, '文案应通过 i18n tr/trf 处理');
});

test('页面 SSR 渲染出完整结构（24 款硬件行、预设、推荐与口径说明）', () => {
  const html = renderPage('zh-CN');

  assert.match(html, /gpu-calc-page/, '缺少页面根容器');
  assert.match(html, /算力选型计算器/, '缺少页面标题');
  for (const section of ['场景快捷预设', '业务参数配置', '全局业务负载摘要与选型推荐', '硬件算力与解码对比表', '算力与视频解码核算口径说明']) {
    assert.ok(html.includes(section), `缺少区块：${section}`);
  }
  for (const hw of HARDWARE_CATALOG) {
    assert.ok(html.includes(`id="gpu-calc-row-${hw.id}"`), `对比表缺少硬件行：${hw.id}`);
  }
  assert.equal((html.match(/id="gpu-calc-row-/g) || []).length, HARDWARE_CATALOG.length);
  assert.match(html, /aria-label="部署场景预设列表"/);
  assert.match(html, /gpu-calc-table/, '缺少对比主表');
  assert.ok(html.includes('统一 Dense'), '应显式标注 Dense 稠密算力口径');
  assert.ok(html.includes('NVDEC') && html.includes('RKMPP'), '应说明独立硬件解码引擎口径');
  assert.ok(html.includes('RingBuffer'), '应给出宿主机共享内存参考');
});

test('页面英文渲染完成国际化（整页 HTML、元数据与公式英文输出零中文字符残留）', () => {
  const html = renderPage('en-US');
  assert.match(html, /GPU Capacity Calculator/, '英文环境应渲染英文标题');
  for (const section of ['Scenario Presets', 'Workload Parameters', 'Workload Summary &amp; Recommendations', 'Hardware Compute &amp; Decode Comparison']) {
    assert.ok(html.includes(section), `英文环境缺少区块：${section}`);
  }
  assert.ok(!html.includes('算力选型计算器'), '英文环境不应残留中文标题');
  assert.ok(html.includes('Dense'), '英文环境仍应标注 Dense 口径');
  assert.ok(html.includes('Rockchip RK3588 (16GB Edge Box)'), '英文环境应使用 RK3588 英文名称');
  assert.ok(html.includes('No HW Encoder'), '英文环境应使用 Jetson Orin Nano 英文硬解规格');

  const cjkRegex = /[\u3400-\u9fff]/;
  const htmlCjkMatches = html.match(/[\u3400-\u9fff]+/g) || [];
  assert.deepEqual(
    htmlCjkMatches,
    [],
    `en-US SSR 渲染 HTML 不得残留任何中文字符：${[...new Set(htmlCjkMatches)].join(', ')}`,
  );

  // 校验 COMPUTE_SPEC_METADATA 英文口径说明零中文残留
  for (const field of ['fp16BasisEn', 'int8BasisEn', 'decodeBasisEn']) {
    assert.ok(!cjkRegex.test(COMPUTE_SPEC_METADATA[field]), `COMPUTE_SPEC_METADATA.${field} 不得含中文`);
  }
  for (const source of COMPUTE_SPEC_METADATA.sources) {
    assert.ok(!cjkRegex.test(source), `COMPUTE_SPEC_METADATA.sources 不得含中文：${source}`);
  }

  // 校验目录所有硬件英文展示字段零中文残留
  for (const hw of HARDWARE_CATALOG) {
    const displayNameEn = hw.nameEn ?? hw.name;
    const specTextEn = hw.decodeEngine.specTextEn ?? hw.decodeEngine.specText;
    const sparseNoteEn = hw.sparseSpecNoteEn ?? hw.sparseSpecNote ?? '';
    assert.ok(!cjkRegex.test(displayNameEn), `${hw.id} 英文名称残留中文：${displayNameEn}`);
    assert.ok(!cjkRegex.test(specTextEn), `${hw.id} 英文硬解规格残留中文：${specTextEn}`);
    assert.ok(!cjkRegex.test(sparseNoteEn), `${hw.id} 英文稀疏口径备注残留中文：${sparseNoteEn}`);
    assert.ok(!cjkRegex.test(hw.notesEn), `${hw.id}.notesEn 残留中文：${hw.notesEn}`);
  }

  // 校验 formulaBreakdown 在默认、关键帧双策略、局部帧供给冲突、全局帧供给冲突、AV1 场景下的英文输出零中文残留
  const keyframePreset = SCENARIO_PRESETS.find((item) => item.id === 'keyframe_patrol_128ch');
  const formulaScenarios = [
    {},
    { ...(keyframePreset ? keyframePreset.input : { decodeMode: 'hardware_keyframe', inferFps: 0.5 }) },
    {
      ...(keyframePreset ? keyframePreset.input : { decodeMode: 'hardware_keyframe', inferFps: 0.5 }),
      keyframeDecodeBackendPolicy: 'skip_frame_capable',
    },
    { targetStreams: 8, decodeMode: 'hardware_keyframe' },
    { streamFps: 25, inferFps: 30 },
    { codec: 'av1', targetStreams: 8 },
  ];
  for (const scenario of formulaScenarios) {
    const res = calculateGpuRequirements(scenario);
    for (const step of res.formulaBreakdown) {
      for (const field of ['titleEn', 'formulaEn', 'substitutionEn', 'resultEn', 'unitEn', 'noteEn']) {
        assert.ok(
          !cjkRegex.test(step[field] ?? ''),
          `formulaBreakdown[${step.id}].${field} 在场景 ${JSON.stringify(scenario)} 下残留中文：${step[field]}`,
        );
      }
    }
  }
});

// ===========================================================================
// 汇总
// ===========================================================================
for (const failure of failures) {
  console.error(`✗ ${failure.name}`);
  console.error(`  ${failure.error && failure.error.message}`);
}
console.log(`\n算力计算器单测：通过 ${passed} 项，失败 ${failures.length} 项`);
if (failures.length > 0) {
  process.exit(1);
}
