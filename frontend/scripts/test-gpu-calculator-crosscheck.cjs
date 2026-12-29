/**
 * 算力选型计算器（Issue #11）—— QA 独立交叉核验测试
 *
 * 与 scripts/test-gpu-calculator.cjs（Dev 单测）和 scripts/test-gpu-calculator-qa.cjs
 * （不变式 / 单调性）互补，聚焦"数据与真实系统事实是否一致"这一独立验证视角：
 *  1. 硬件目录内部自洽（编码支持矩阵、容量、尺寸上限、多芯片汇总）
 *  2. 目录声明与后端真实代码事实交叉核验（video_probe / decoder_worker / 各平台解码器 / hw_decode_budget）
 *  3. 计算引擎在效率系数、精度、算力强弱维度上的补充单调性
 *
 * 全部为纯 Node 断言（后端事实核验通过读取源码 + 调用后端纯函数），不依赖浏览器、外网或真实 GPU。
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const ts = require('typescript');

const repoRoot = path.resolve(__dirname, '../..');
const srcDir = path.resolve(__dirname, '../src');

const moduleCache = new Map();
function loadTsModule(relPath, fromDir = srcDir) {
  const target = path.resolve(fromDir, relPath.endsWith('.ts') ? relPath : `${relPath}.ts`);
  if (moduleCache.has(target)) return moduleCache.get(target).exports;
  const mod = { exports: {} };
  moduleCache.set(target, mod);
  const out = ts.transpileModule(fs.readFileSync(target, 'utf8'), {
    compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS },
  }).outputText;
  const localRequire = (request) => {
    if (request.startsWith('.')) return loadTsModule(request, path.dirname(target));
    return require(request);
  };
  new Function('exports', 'module', 'require', out)(mod.exports, mod, localRequire);
  return mod.exports;
}

const catalog = loadTsModule('pages/gpu-calculator/hardwareCatalog.ts');
const calc = loadTsModule('pages/gpu-calculator/calculator.ts');

const {
  COMPUTE_SPEC_METADATA,
  HARDWARE_CATALOG,
  PROJECT_PIPELINE_CODEC_MATRIX,
  getHardwareById,
} = catalog;
const { DEFAULT_CALCULATION_INPUT, evaluateHardware, estimateSoftwareDecodeCpuCores } = calc;

const CODECS = ['h264', 'h265', 'av1'];
const byId = (id) => {
  const hw = getHardwareById(id);
  assert.ok(hw, `硬件目录缺少 ${id}`);
  return hw;
};
const readRepoFile = (rel) => fs.readFileSync(path.join(repoRoot, rel), 'utf8');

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

// ===========================================================================
// 一、硬件目录内部自洽
// ===========================================================================
test('每款硬件的编码支持矩阵 / 1080p30 基线 / 单路尺寸上限三者严格一致', () => {
  for (const hw of HARDWARE_CATALOG) {
    for (const codec of CODECS) {
      const supported = hw.codecSupport[codec];
      const capacity = hw.decodeCapacity1080p30[codec];
      const maxRes = hw.decodeMaxResolution[codec];
      const label = `${hw.id}.${codec}`;
      if (supported) {
        assert.ok(Number.isInteger(capacity) && capacity > 0, `${label} 支持硬解但基线非正整数：${capacity}`);
        assert.ok(maxRes && maxRes.maxWidth > 0 && maxRes.maxHeight > 0, `${label} 支持硬解但缺少尺寸上限`);
      } else {
        assert.equal(capacity, 0, `${label} 不支持硬解时基线必须严格为 0`);
        assert.equal(maxRes, null, `${label} 不支持硬解时尺寸上限必须为 null`);
      }
    }
  }
});

test('H.265 硬解基线不低于 H.264，AV1 基线不高于 H.265', () => {
  for (const hw of HARDWARE_CATALOG) {
    const { h264, h265, av1 } = hw.decodeCapacity1080p30;
    assert.ok(h265 >= h264, `${hw.id} H.265 基线 ${h265} 低于 H.264 ${h264}`);
    assert.ok(av1 <= h265, `${hw.id} AV1 基线 ${av1} 高于 H.265 ${h265}`);
  }
});

test('硬件级 pipelineCodecSupport 与项目链路矩阵按默认后端一致', () => {
  for (const hw of HARDWARE_CATALOG) {
    const backend = hw.decodeEngine.defaultBackend;
    for (const codec of CODECS) {
      const expected = PROJECT_PIPELINE_CODEC_MATRIX[codec].backendSupport[backend];
      assert.equal(
        hw.pipelineCodecSupport[codec],
        expected,
        `${hw.id}.pipelineCodecSupport.${codec} 与矩阵 backendSupport.${backend} 不一致`,
      );
      assert.equal(
        hw.decodeEngine.pipelineCodecSupport[codec],
        expected,
        `${hw.id}.decodeEngine.pipelineCodecSupport.${codec} 与矩阵不一致`,
      );
    }
  }
});

test('多芯片板卡（A16）单芯规格与整卡汇总自洽', () => {
  for (const hw of HARDWARE_CATALOG) {
    if (!hw.perChipSpec) {
      assert.equal(hw.chipCount ?? 1, 1, `${hw.id} 未提供 perChipSpec 却声明多芯片`);
      continue;
    }
    const chips = hw.chipCount;
    assert.ok(Number.isInteger(chips) && chips > 1, `${hw.id} 多芯片数量异常：${chips}`);
    const per = hw.perChipSpec;
    assert.equal(Math.round(per.vramGB * chips), hw.vramGB, `${hw.id} 芯片数 × 单芯显存应等于整卡显存`);
    assert.ok(Math.abs(per.fp16Tflops * chips - hw.fp16Tflops) < 0.5, `${hw.id} FP16 整卡汇总不自洽`);
    assert.ok(Math.abs(per.int8Tops * chips - hw.int8Tops) < 0.5, `${hw.id} INT8 整卡汇总不自洽`);
    assert.equal(per.decoderCount * chips, hw.decodeEngine.decoderCount, `${hw.id} 解码引擎数汇总不自洽`);
    for (const codec of CODECS) {
      assert.equal(
        per.decodeCapacity1080p30[codec] * chips,
        hw.decodeCapacity1080p30[codec],
        `${hw.id}.${codec} 解码基线汇总不自洽`,
      );
    }
  }
});

test('内存类型标记与数值字段合理（边缘统一内存 / 独显独立显存）', () => {
  for (const hw of HARDWARE_CATALOG) {
    assert.equal(
      hw.isUnifiedMemory,
      hw.category === 'edge',
      `${hw.id} 统一内存标记应与边缘平台分类一致`,
    );
    for (const field of ['vramGB', 'fp16Tflops', 'int8Tops', 'tdpWatts']) {
      assert.ok(Number.isFinite(hw[field]) && hw[field] > 0, `${hw.id}.${field} 必须为正有限数：${hw[field]}`);
    }
    assert.ok(hw.int8Tops >= hw.fp16Tflops, `${hw.id} INT8 峰值不应低于 FP16 峰值`);
    assert.ok(hw.decodeEngine.decoderCount >= 1, `${hw.id} 解码引擎数应 ≥ 1`);
  }
});

test('AV1 硬解支持矩阵与官方解码矩阵抽查一致', () => {
  const noAv1 = ['h200', 'h100', 'a100', 'a30', 't4'];
  const withAv1 = [
    'l40s', 'l40', 'a40', 'a10', 'l4', 'a16',
    'rtx5090', 'rtx5080', 'rtx5070ti', 'rtx5070',
    'rtx4090', 'rtx4080super', 'rtx4070tisuper', 'rtx4060ti16g', 'rtx3090',
    'jetson_agx_orin_64g', 'jetson_orin_nx_super_16g', 'jetson_orin_nano_super_8g', 'rk3588',
  ];
  for (const id of noAv1) assert.equal(byId(id).codecSupport.av1, false, `${id} 不应支持 AV1 硬解`);
  for (const id of withAv1) assert.equal(byId(id).codecSupport.av1, true, `${id} 应支持 AV1 硬解`);
});

// ===========================================================================
// 二、目录声明 ↔ 后端真实代码事实交叉核验
// ===========================================================================
test('项目链路矩阵与 video_probe.py / decoder_worker.py 的真实编码白名单一致', () => {
  const probe = readRepoFile('app/core/video_probe.py');
  const worker = readRepoFile('app/decoder_worker.py');

  const probeMapBlock = probe.slice(probe.indexOf('h264'), probe.indexOf('return', probe.indexOf('h264')));
  assert.ok(!/av1/i.test(probeMapBlock), 'video_probe.py 编码映射表不应包含 AV1（若已接入请同步更新目录矩阵）');

  const inputFormatLine = worker
    .split('\n')
    .find((line) => line.includes('--input-format'));
  assert.ok(inputFormatLine, 'decoder_worker.py 应存在 --input-format 参数');
  const choicesLine = worker.split('\n').find((line) => line.includes("choices=['h264'"));
  assert.ok(choicesLine, 'decoder_worker.py --input-format choices 应可解析');
  assert.ok(!/av1/i.test(choicesLine), 'decoder_worker.py --input-format 不应包含 AV1');

  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.h264.supported, true);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.h265.supported, true);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.supported, false, 'AV1 未接入时矩阵必须标记为不可部署');
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.probeSupported, false);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.workerSupported, false);
  assert.equal(PROJECT_PIPELINE_CODEC_MATRIX.av1.softwareDecodeSupported, false);
});

test('关键帧跳帧能力声明与各平台解码器实现一致（默认仅 rk_mpp 硬解前跳帧，CUVID 与 jetson_gst 按全帧核算）', () => {
  const nv = readRepoFile('app/core/decoder/nv.py');
  const asyncDec = readRepoFile('app/core/decoder/async_dec.py');
  const rk = readRepoFile('app/core/decoder/rk.py');
  const jetson = readRepoFile('app/core/decoder/jetson.py');

  // NVIDIA 默认后端使用 *_cuvid 解码器，且 -vf fps 输出帧率过滤位于解码之后（output_args 紧随 _input_args）
  assert.match(nv, /_cuvid/, 'nv.py 应使用 *_cuvid 解码器');
  assert.ok(nv.includes('_output_fps_filter_args()'), 'nv.py 应通过 _output_fps_filter_args() 进行输出帧率过滤');
  const inputArgsPos = nv.indexOf('_input_args(');
  const outputArgsSpreadPos = nv.indexOf('*output_args');
  assert.ok(
    inputArgsPos > 0 && outputArgsSpreadPos > inputArgsPos,
    'nv.py 的 output_args（含 -vf 帧率过滤）应位于 _input_args 硬解输入之后',
  );
  assert.match(
    asyncDec,
    /def _output_fps_filter_args[\s\S]*?return \['-vf',\s*f'fps=\{fps_value\}'\]/,
    'async_dec.py 应通过 -vf fps=... 在解码后进行帧率过滤',
  );

  // RKMPP 后端使用 *_rkmpp 解码器并传入 -skip_frame nokey
  assert.match(rk, /h264_rkmpp/, 'rk.py 应使用 h264_rkmpp 解码器');
  assert.match(rk, /hevc_rkmpp/, 'rk.py 应使用 hevc_rkmpp 解码器');
  assert.match(rk, /'-skip_frame',\s*'nokey'/, 'rk.py 应实现 -skip_frame nokey');

  // Jetson 后端不实现 skip_frame
  assert.ok(!/skip_frame/.test(jetson), 'jetson.py 不应实现关键帧跳帧（目录声明 jetson_gst 按全帧核算）');

  for (const hw of HARDWARE_CATALOG) {
    const backend = hw.decodeEngine.defaultBackend;
    const expected = backend === 'rk_mpp';
    assert.equal(
      hw.decodeEngine.supportsKeyframeHardwareDecode,
      expected,
      `${hw.id}（${backend}）关键帧硬解能力声明与后端实现不一致`,
    );
  }
});

test('数据中心单芯片 NVDEC 卡的引擎数与后端 hw_decode_budget 查表一致', () => {
  const names = HARDWARE_CATALOG.filter(
    (hw) => hw.decodeEngine.type === 'nvdec' && (hw.chipCount ?? 1) === 1 && hw.category === 'datacenter',
  ).map((hw) => hw.name);
  const script = [
    'import json, sys',
    'sys.path.insert(0, ".")',
    'from app.core.hw_decode_budget import estimate_nvdec_engines, NVDEC_STREAMS_PER_ENGINE_1080P30',
    'names = json.loads(sys.argv[1])',
    'print(json.dumps({n: [estimate_nvdec_engines(n), NVDEC_STREAMS_PER_ENGINE_1080P30] for n in names}))',
  ].join('\n');
  const raw = execFileSync('python3', ['-c', script, JSON.stringify(names)], {
    cwd: repoRoot,
    encoding: 'utf8',
  });
  const backendTable = JSON.parse(raw);

  for (const hw of HARDWARE_CATALOG) {
    if (!Object.prototype.hasOwnProperty.call(backendTable, hw.name)) continue;
    const [engines, perEngine] = backendTable[hw.name];
    assert.equal(
      hw.decodeEngine.decoderCount,
      engines,
      `${hw.id} 目录引擎数 ${hw.decodeEngine.decoderCount} 与后端查表 ${engines} 不一致`,
    );
    assert.ok(
      hw.decodeCapacity1080p30.h264 <= engines * perEngine,
      `${hw.id} H.264 基线 ${hw.decodeCapacity1080p30.h264} 超过后端保守初值 ${engines * perEngine}`,
    );
  }
});

test('消费级与多芯片 NVDEC 卡遵循分代选型口径契约（区分后端软启动初值）', () => {
  const consumerAndMultiChip = HARDWARE_CATALOG.filter(
    (hw) => hw.decodeEngine.type === 'nvdec' && (hw.category !== 'datacenter' || (hw.chipCount ?? 1) > 1),
  );
  const names = consumerAndMultiChip.map((hw) => hw.name);
  const script = [
    'import json, sys',
    'sys.path.insert(0, ".")',
    'from app.core.hw_decode_budget import estimate_nvdec_engines, NVDEC_STREAMS_PER_ENGINE_1080P30',
    'names = json.loads(sys.argv[1])',
    'print(json.dumps({n: [estimate_nvdec_engines(n), NVDEC_STREAMS_PER_ENGINE_1080P30] for n in names}))',
  ].join('\n');
  const backendTable = JSON.parse(
    execFileSync('python3', ['-c', script, JSON.stringify(names)], { cwd: repoRoot, encoding: 'utf8' }),
  );

  const adaAmpereSingleNvdecIds = new Set([
    'rtx4090',
    'rtx4080super',
    'rtx4070tisuper',
    'rtx4060ti16g',
    'rtx3090',
  ]);
  const blackwellExpectedEngines = {
    rtx5090: 2,
    rtx5080: 2,
    rtx5070ti: 1,
    rtx5070: 1,
  };

  for (const hw of consumerAndMultiChip) {
    const entry = backendTable[hw.name];
    assert.ok(entry, `${hw.id} 未在后端 estimate_nvdec_engines 中查到结果`);
    const [backendEngines, backendPerEngine] = entry;
    assert.equal(backendPerEngine, 25, '后端 NVDEC_STREAMS_PER_ENGINE_1080P30 预期为 25 路/引擎');

    if (adaAmpereSingleNvdecIds.has(hw.id)) {
      const chips = hw.chipCount ?? 1;
      const perChipEngines = hw.perChipSpec ? hw.perChipSpec.decoderCount : hw.decodeEngine.decoderCount / chips;
      assert.equal(chips, 1, `${hw.id} 应为单芯片消费卡`);
      assert.equal(perChipEngines, 1, `${hw.id} 单芯 NVDEC 引擎数应为 1`);
      assert.equal(
        perChipEngines,
        backendEngines,
        `${hw.id} 单芯引擎数 ${perChipEngines} 应与后端 estimate_nvdec_engines 查表值 ${backendEngines} 严格一致`,
      );
      assert.ok(
        hw.decodeCapacity1080p30.h264 <= backendPerEngine,
        `${hw.id} H.264 1080p30 基线 ${hw.decodeCapacity1080p30.h264} 不应超过后端单引擎保守初值 ${backendPerEngine}`,
      );
    } else if (hw.id === 'a16') {
      assert.equal(hw.chipCount, 4, 'A16 物理芯片数应为 4');
      assert.ok(hw.perChipSpec, 'A16 必须提供 perChipSpec');
      assert.equal(hw.perChipSpec.decoderCount, 2, 'A16 单芯 NVDEC 引擎数按官方矩阵应为 2');
      assert.equal(hw.decodeEngine.decoderCount, 8, 'A16 整卡 NVDEC 引擎数应为 4 × 2 = 8');
      assert.equal(hw.perChipSpec.decodeCapacity1080p30.h264, 36, 'A16 单芯 H.264 基线应为 36 路');
      assert.equal(hw.decodeCapacity1080p30.h264, 144, 'A16 整卡 H.264 基线应为 4 × 36 = 144 路');
      const perPhysicalEngine = hw.perChipSpec.decodeCapacity1080p30.h264 / hw.perChipSpec.decoderCount;
      assert.equal(perPhysicalEngine, 18, 'A16 每颗物理 NVDEC 引擎 H.264 基线应为 18 路');
      assert.ok(
        perPhysicalEngine <= backendPerEngine,
        `A16 每物理引擎 H.264 基线 ${perPhysicalEngine} 不应超过后端单引擎初值 ${backendPerEngine}`,
      );
    } else if (Object.prototype.hasOwnProperty.call(blackwellExpectedEngines, hw.id)) {
      const expectedEngines = blackwellExpectedEngines[hw.id];
      assert.equal(hw.decodeEngine.generation, '6th Gen NVDEC', `${hw.id} 应标注 6th Gen NVDEC`);
      assert.equal(
        hw.decodeEngine.decoderCount,
        expectedEngines,
        `${hw.id} 物理 NVDEC 引擎数应为 ${expectedEngines}`,
      );
      const perPhysicalEngine = hw.decodeCapacity1080p30.h264 / hw.decodeEngine.decoderCount;
      assert.equal(perPhysicalEngine, 28, `${hw.id} 第 6 代 NVDEC 每物理引擎 H.264 基线应严格为 28 路`);
      assert.equal(
        hw.decodeCapacity1080p30.h264,
        expectedEngines * 28,
        `${hw.id} 整卡 H.264 基线应为 ${expectedEngines} × 28 = ${expectedEngines * 28} 路`,
      );
      assert.ok(
        perPhysicalEngine > backendPerEngine,
        `${hw.id} 第 6 代稳态选型口径（${perPhysicalEngine} 路/引擎）应高于后端跨代保守软启动初值（${backendPerEngine} 路/引擎）`,
      );
    } else {
      assert.fail(`发现未纳入分代硬解契约校验的消费级/多芯片 NVDEC 硬件：${hw.id}`);
    }
  }
});

test('COMPUTE_SPEC_METADATA 中英文解码口径说明显式区分选型基线与后端软启动初值', () => {
  const { decodeBasis, decodeBasisEn } = COMPUTE_SPEC_METADATA;
  assert.ok(typeof decodeBasis === 'string' && decodeBasis.length > 0, '缺少中文 decodeBasis 口径说明');
  assert.ok(typeof decodeBasisEn === 'string' && decodeBasisEn.length > 0, '缺少英文 decodeBasisEn 口径说明');

  // 中文口径说明：阐明选型模拟稳态基线与 hw_decode_budget 运行时软启动初值（NVML 动态/自适应升档）的区分
  assert.match(decodeBasis, /选型.*基线/, 'decodeBasis 应说明硬件选型模拟稳态基线');
  assert.match(decodeBasis, /hw_decode_budget/, 'decodeBasis 应点明 app/core/hw_decode_budget.py');
  assert.match(decodeBasis, /软启动/, 'decodeBasis 应说明后端运行时软启动初值');
  assert.match(decodeBasis, /NVML/, 'decodeBasis 应说明 NVML 解码利用率动态升档机制');
  assert.match(decodeBasis, /升档/, 'decodeBasis 应说明运行时自适应升档突破初值');
  assert.match(decodeBasis, /4×2=8|18 路\/引擎/, 'decodeBasis 应包含 A16 多芯硬解选型口径');
  assert.match(decodeBasis, /28 路\/引擎/, 'decodeBasis 应包含 RTX 50 第 6 代 28 路/引擎口径');

  // 英文口径说明：同步阐明选型模拟基线与 hw_decode_budget 运行时软启动初值及 NVML 动态升档的区分
  assert.match(decodeBasisEn, /sizing/i, 'decodeBasisEn 应说明 sizing 选型模拟基线');
  assert.match(decodeBasisEn, /hw_decode_budget/, 'decodeBasisEn 应点明 app/core/hw_decode_budget.py');
  assert.match(decodeBasisEn, /soft-start/i, 'decodeBasisEn 应说明 runtime soft-start admission seeds');
  assert.match(decodeBasisEn, /NVML/, 'decodeBasisEn 应说明 NVML decode-utilization gate');
  assert.match(decodeBasisEn, /scale up/i, 'decodeBasisEn 应说明运行时自适应升档机制');
  assert.match(decodeBasisEn, /4×2=8|18 streams\/engine/i, 'decodeBasisEn 应包含 A16 多芯硬解选型口径');
  assert.match(decodeBasisEn, /28 streams\/engine/i, 'decodeBasisEn 应包含 RTX 50 第 6 代 28 streams/engine 口径');
});

// ===========================================================================
// 三、计算引擎补充单调性
// ===========================================================================
test('算力有效利用率升高时 AI 单卡上限单调不减，前后处理开销升高时单调不增', () => {
  for (const hw of HARDWARE_CATALOG) {
    let prevUp = -1;
    for (const computeUtilization of [0.3, 0.5, 0.7, 0.9]) {
      const ev = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, computeUtilization });
      assert.ok(ev.ai.maxStreams >= prevUp, `${hw.id} 利用率 ${computeUtilization} 下 AI 上限反而下降`);
      prevUp = ev.ai.maxStreams;
    }
    let prevDown = Number.POSITIVE_INFINITY;
    for (const postProcessOverhead of [0, 0.1, 0.2, 0.4]) {
      const ev = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, postProcessOverhead });
      assert.ok(ev.ai.maxStreams <= prevDown, `${hw.id} 前后处理开销 ${postProcessOverhead} 下 AI 上限反而升高`);
      prevDown = ev.ai.maxStreams;
    }
  }
});

test('显存安全水位（可用容量占比）升高时显存维度单卡上限单调不减', () => {
  for (const hw of HARDWARE_CATALOG) {
    let previous = -1;
    for (const vramSafetyRatio of [0.5, 0.7, 0.85, 0.95]) {
      const ev = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, vramSafetyRatio });
      assert.ok(
        ev.vram.maxStreams >= previous,
        `${hw.id} 安全水位 ${vramSafetyRatio} 下显存上限 ${ev.vram.maxStreams} 反而低于 ${previous}`,
      );
      previous = ev.vram.maxStreams;
    }
    const low = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, vramSafetyRatio: 0.5 });
    const high = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, vramSafetyRatio: 0.95 });
    assert.ok(high.vram.usableGB >= low.vram.usableGB, `${hw.id} 安全水位升高后可用显存不应下降`);
  }
});

test('INT8 精度下 AI 单卡上限不低于 FP16（硬件支持 INT8 时）', () => {
  for (const hw of HARDWARE_CATALOG) {
    const fp16 = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, precision: 'fp16' });
    const int8 = evaluateHardware(hw, { ...DEFAULT_CALCULATION_INPUT, precision: 'int8' });
    if (int8.ai.precisionUnsupported) continue;
    assert.ok(
      int8.ai.maxStreams >= fp16.ai.maxStreams,
      `${hw.id} INT8 上限 ${int8.ai.maxStreams} 低于 FP16 ${fp16.ai.maxStreams}`,
    );
  }
});

test('同参数下算力更强的硬件 AI 单卡上限不低于更弱的硬件', () => {
  const pairs = [
    ['h100', 't4'],
    ['h200', 'a100'],
    ['rtx4090', 'rtx4060ti16g'],
    ['rtx5090', 'rtx3090'],
    ['jetson_agx_orin_64g', 'jetson_orin_nano_super_8g'],
  ];
  for (const [strongId, weakId] of pairs) {
    const strong = evaluateHardware(byId(strongId), DEFAULT_CALCULATION_INPUT);
    const weak = evaluateHardware(byId(weakId), DEFAULT_CALCULATION_INPUT);
    assert.ok(
      strong.ai.maxStreams >= weak.ai.maxStreams,
      `${strongId} AI 上限 ${strong.ai.maxStreams} 低于 ${weakId} ${weak.ai.maxStreams}`,
    );
  }
});

test('纯 CPU 软解核数随路数 / 分辨率 / 帧率单调不减', () => {
  assert.ok(estimateSoftwareDecodeCpuCores(32, 1, 'h264') >= estimateSoftwareDecodeCpuCores(16, 1, 'h264'));
  assert.ok(estimateSoftwareDecodeCpuCores(16, 2, 'h264') >= estimateSoftwareDecodeCpuCores(16, 1, 'h264'));
  const sd = evaluateHardware(byId('t4'), {
    ...DEFAULT_CALCULATION_INPUT,
    decodeMode: 'cpu_software',
    width: 1280,
    height: 720,
  });
  const fhd = evaluateHardware(byId('t4'), {
    ...DEFAULT_CALCULATION_INPUT,
    decodeMode: 'cpu_software',
    width: 1920,
    height: 1080,
  });
  assert.ok(fhd.decode.requiredCpuCores >= sd.decode.requiredCpuCores, '分辨率升高后软解核数不应下降');
  assert.equal(fhd.decode.maxStreams, null, '纯 CPU 软解模式不应限制 GPU 卡数');
});

// ---------------------------------------------------------------------------
const total = passed + failures.length;
if (failures.length === 0) {
  console.log(`算力计算器交叉核验单测：通过 ${passed} 项，失败 0 项`);
  process.exit(0);
}
console.log(`算力计算器交叉核验单测：通过 ${passed} 项，失败 ${failures.length} 项（共 ${total} 项）`);
for (const { name, error } of failures) {
  console.log(`\n[FAIL] ${name}\n  ${error && error.message ? error.message : error}`);
}
process.exit(1);
