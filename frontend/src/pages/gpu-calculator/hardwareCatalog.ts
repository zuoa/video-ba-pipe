/**
 * GPU / 边缘算力硬件选型目录（统一 Dense 稠密算力口径）
 *
 * 零 React / DOM 依赖，可供前端页面与 Node.js 无头单测直接加载。
 *
 * 数据口径说明：
 * 1. 所有 FP16 / INT8 算力均采用 Dense（稠密）峰值，严禁混入 NVIDIA 2:4 Sparsity 翻倍数值或 FP4 宣传值。
 * 2. FP16 口径统一采用 Tensor Core FP32 累加稠密算力（数据中心卡全速；GeForce RTX 30/40/50 消费级卡为硬件 1/2 速率，notes 中同步备注 FP16 累加峰值）。
 * 3. 解码能力面向硬件选型模拟换算，按官方解码矩阵（NVDEC / Jetson NVDEC / RKMPP）与架构代际稳态并发能力核定 1080p@30fps 基线：
 *    - 数据中心单芯卡对齐系统 app/core/hw_decode_budget.py 保守基线（5th Gen 25 路/引擎、Turing 4th Gen 19 路/引擎）；
 *    - 多芯 A16 按官方 4×2=8 路 NVDEC 逐芯汇总（单芯 36 路 / 整卡 144 路，即 18 路/引擎）；
 *    - 消费级 RTX 50 系列按第 6 代 NVDEC 核定 28 路/引擎（RTX 5090/5080 双引擎 56 路、RTX 5070 Ti/5070 单引擎 28 路）。
 *    上述选型稳态基线区别于后端 app/core/hw_decode_budget.py 的运行时准入软启动初值（后端对消费级与 A16 采用更保守的初始槽位，实际运行中由 NVML 解码利用率闸门自适应升档突破初值）。
 */

export type HardwareCategory = 'datacenter' | 'consumer' | 'edge';

export type VideoCodec = 'h264' | 'h265' | 'av1';

export type DecodeEngineType = 'nvdec' | 'jetson_nvdec' | 'rkmpp';

export type DecodeBackendType = 'ffmpeg_nvdec' | 'jetson_gst' | 'rk_mpp';

export interface CodecMaxResolution {
  maxWidth: number;
  maxHeight: number;
}

export interface ProjectCodecPipelineSpec {
  codec: VideoCodec;
  /** 当前项目端到端视频链路是否支持该编码（探测 + Worker + 解码后端） */
  supported: boolean;
  /** app/core/video_probe.py 是否支持探测并标准化该编码 */
  probeSupported: boolean;
  /** app/decoder_worker.py --input-format 及解码任务编排是否接受该编码 */
  workerSupported: boolean;
  /** 当前项目 CPU 软解链路是否可接入该编码（探测失败发生在软解兜底之前） */
  softwareDecodeSupported: boolean;
  /** 各平台默认硬解后端在当前项目中的编码接入状态 */
  backendSupport: Record<DecodeBackendType, boolean>;
  /** 中文链路状态或阻塞原因说明 */
  reason: string;
  /** 英文链路状态或阻塞原因说明 */
  reasonEn: string;
  /** 中文处理建议 */
  suggestion: string;
  /** 英文处理建议 */
  suggestionEn: string;
}

/**
 * 当前项目视频接入链路对各编码格式的真实兼容矩阵（独立于芯片物理硬解规格）。
 * 核对依据：
 * - app/core/video_probe.py（仅放行 h264 / h265 / mjpeg，拒绝 AV1）
 * - app/decoder_worker.py --input-format（choices 仅含 h264 / h265 / mjpeg / raw）
 * - 各平台解码后端（ffmpeg_nvdec / jetson_gst / rk_mpp）
 */
export const PROJECT_PIPELINE_CODEC_MATRIX: Record<VideoCodec, ProjectCodecPipelineSpec> = {
  h264: {
    codec: 'h264',
    supported: true,
    probeSupported: true,
    workerSupported: true,
    softwareDecodeSupported: true,
    backendSupport: {
      ffmpeg_nvdec: true,
      jetson_gst: true,
      rk_mpp: true,
    },
    reason:
      '当前项目视频链路已完整支持 H.264：app/core/video_probe.py 编码探测、app/decoder_worker.py 输入格式参数及 ffmpeg_nvdec / jetson_gst / rk_mpp 与 CPU 软解后端均可正常接入。',
    reasonEn:
      'H.264 is fully supported across the current project pipeline, including app/core/video_probe.py probing, app/decoder_worker.py ingestion, ffmpeg_nvdec / jetson_gst / rk_mpp backends, and CPU software decode.',
    suggestion: '可直接按推荐卡数与所选解码模式落地部署。',
    suggestionEn: 'Ready to deploy directly with the recommended card count and decode mode.',
  },
  h265: {
    codec: 'h265',
    supported: true,
    probeSupported: true,
    workerSupported: true,
    softwareDecodeSupported: true,
    backendSupport: {
      ffmpeg_nvdec: true,
      jetson_gst: true,
      rk_mpp: true,
    },
    reason:
      '当前项目视频链路已完整支持 H.265/HEVC：app/core/video_probe.py 编码探测、app/decoder_worker.py 输入格式参数及 ffmpeg_nvdec / jetson_gst / rk_mpp 与 CPU 软解后端均可正常接入。',
    reasonEn:
      'H.265/HEVC is fully supported across the current project pipeline, including app/core/video_probe.py probing, app/decoder_worker.py ingestion, ffmpeg_nvdec / jetson_gst / rk_mpp backends, and CPU software decode.',
    suggestion: '可直接按推荐卡数与所选解码模式落地部署。',
    suggestionEn: 'Ready to deploy directly with the recommended card count and decode mode.',
  },
  av1: {
    codec: 'av1',
    supported: false,
    probeSupported: false,
    workerSupported: false,
    softwareDecodeSupported: false,
    backendSupport: {
      ffmpeg_nvdec: false,
      jetson_gst: false,
      rk_mpp: false,
    },
    reason:
      '当前项目视频链路尚未接入 AV1：app/core/video_probe.py 编码探测仅放行 H.264 / H.265 / MJPEG，app/decoder_worker.py 输入格式参数（--input-format）及各平台解码后端（ffmpeg_nvdec / jetson_gst / rk_mpp）均未支持 AV1；且编码探测失败发生在 CPU 软解兜底之前，当前版本无法启动该视频链路（理论吞吐、卡数与软解核数仅作芯片能力换算参考）。',
    reasonEn:
      'AV1 is not yet integrated into the current project video pipeline: app/core/video_probe.py codec probing only accepts H.264 / H.265 / MJPEG, and app/decoder_worker.py (--input-format) plus platform decode backends (ffmpeg_nvdec / jetson_gst / rk_mpp) do not support AV1. Because codec probing fails before CPU software fallback can start, AV1 streams cannot run in the current codebase (theoretical throughput, card counts, and CPU fallback figures are retained for hardware sizing reference only).',
    suggestion:
      '如需在当前项目直接部署，请将摄像头或流媒体网关转码/切换为 H.265 或 H.264；若需原生接入 AV1，须先扩展 video_probe.py、decoder_worker.py 及对应平台解码器。',
    suggestionEn:
      'Switch cameras or transcode at the media gateway to H.265/H.264 for immediate deployment, or extend video_probe.py, decoder_worker.py, and platform decoders to enable native AV1 ingestion.',
  },
};

export interface DecodeEngineSpec {
  /** 硬件解码引擎架构类型 */
  type: DecodeEngineType;
  /** 该硬件平台在本系统中的默认解码后端 */
  defaultBackend: DecodeBackendType;
  /** 默认解码后端是否支持仅关键帧硬解跳帧 */
  supportsKeyframeHardwareDecode: boolean;
  /** 单卡/单板物理硬件解码引擎数量 */
  decoderCount: number;
  /** 解码引擎世代或架构标识 */
  generation: string;
  /** 面向展示的规格描述 */
  specText: string;
  /** 英文展示的规格描述（缺省回退 specText） */
  specTextEn?: string;
  /** 当前项目默认解码后端对各视频编码格式的接入支持状态（区别于芯片物理硬解能力） */
  pipelineCodecSupport: Record<VideoCodec, boolean>;
}

export interface PerChipHardwareSpec {
  /** 单颗独立 GPU 显存容量（GB） */
  vramGB: number;
  /** 单颗独立 GPU 稠密（Dense）FP16 峰值算力（TFLOPS） */
  fp16Tflops: number;
  /** 单颗独立 GPU 稠密（Dense）INT8 峰值算力（TOPS） */
  int8Tops: number;
  /** 单颗独立 GPU 硬件解码引擎数量 */
  decoderCount: number;
  /** 单颗独立 GPU 在 1080p@30fps 基准下的硬件解码并发路数 */
  decodeCapacity1080p30: Record<VideoCodec, number>;
}

export interface HardwareSpec {
  id: string;
  name: string;
  /** 英文硬件名称（缺省回退 name） */
  nameEn?: string;
  vendor: 'NVIDIA' | 'Rockchip';
  category: HardwareCategory;
  architecture: string;
  /** 显存或边缘统一内存总容量（GB） */
  vramGB: number;
  /** 是否为 CPU/GPU/NPU 共享的统一内存（Jetson 与 RK3588 为 true） */
  isUnifiedMemory: boolean;
  /** 统一稠密（Dense）FP16 Tensor Core / NPU 峰值算力（TFLOPS）；Jetson Orin 仅计纯 GPU 峰值 */
  fp16Tflops: number;
  /** 统一稠密（Dense）INT8 Tensor Core / NPU 峰值算力（TOPS）；Jetson Orin 仅计纯 GPU 峰值，不含 NVDLA */
  int8Tops: number;
  /** 板载独立 NVDLA 深度学习加速器稠密 INT8 峰值（TOPS，仅展示参考；默认 TensorRT GPU 工作流不计入） */
  dlaInt8DenseTops?: number;
  /** 单卡物理独立 GPU 芯片数量（默认 1；如 A16 为 4 颗独立 GA107 GPU） */
  chipCount?: number;
  /** 多芯片板卡的单颗独立芯片规格（显存、算力与解码按单颗先扣工作区并取整，再汇总整卡） */
  perChipSpec?: PerChipHardwareSpec;
  /** 独立硬件解码引擎规格 */
  decodeEngine: DecodeEngineSpec;
  /** 当前项目视频链路对该硬件默认解码后端的编码接入支持矩阵（区别于芯片物理硬解能力 codecSupport） */
  pipelineCodecSupport: Record<VideoCodec, boolean>;
  /** 硬件解码器对各视频编码格式的原生支持矩阵 */
  codecSupport: Record<VideoCodec, boolean>;
  /** 硬件解码器对各视频编码格式支持的单路最大宽高上限（不支持硬解时严格为 null） */
  decodeMaxResolution: Record<VideoCodec, CodecMaxResolution | null>;
  /** 1080p@30fps 基准下的单卡硬件解码并发路数（不支持硬解的格式严格为 0） */
  decodeCapacity1080p30: Record<VideoCodec, number>;
  /** 典型热设计功耗 / 整板满载功耗（W） */
  tdpWatts: number;
  /** 官方稀疏标称值或特殊规格说明（便于对比核对） */
  sparseSpecNote?: string;
  /** 英文官方稀疏标称值或特殊规格说明 */
  sparseSpecNoteEn?: string;
  /** 中文部署场景与口径备注 */
  notes: string;
  /** 英文部署场景与口径备注 */
  notesEn: string;
}

export interface ComputeSpecMetadata {
  methodology: 'dense';
  fp16Basis: string;
  fp16BasisEn: string;
  int8Basis: string;
  int8BasisEn: string;
  decodeBasis: string;
  decodeBasisEn: string;
  sources: readonly string[];
  updatedAt: string;
}

export const COMPUTE_SPEC_METADATA: ComputeSpecMetadata = {
  methodology: 'dense',
  fp16Basis:
    '全部采用 Dense（稠密）FP16 Tensor Core / NPU 独立峰值，剥离 2:4 稀疏翻倍口径；消费级 GeForce 统一采用与数据中心同精度的 FP32 累加稠密值（备注列同时标明 FP16 累加峰值）；Jetson Orin 系列严格采用 NVIDIA 官方纯 GPU FP16 独立峰值（不含板载 NVDLA）。',
  fp16BasisEn:
    'All FP16 figures use Dense Tensor Core / NPU independent peaks without 2:4 sparsity doubling; GeForce cards use FP32-accumulate Dense throughput for parity with datacenter GPUs (FP16-accumulate peaks noted); Jetson Orin modules use official GPU-only FP16 Dense peaks excluding NVDLA.',
  int8Basis:
    '全部采用 Dense（稠密）INT8 独立峰值（TOPS），不含 2:4 稀疏翻倍口径及 RTX 50 系列 FP4 宣传值；Jetson Orin 系列严格区分纯 GPU Tensor Core 稠密峰值与板载 NVDLA 深度学习加速器算力，默认 TensorRT GPU 工作流不将 DLA TOPS 混入可用算力预算；多芯片板卡（如 A16 4×16GB）按单颗 GPU 逐颗独立核算。',
  int8BasisEn:
    'All INT8 figures use Dense independent TOPS without 2:4 sparsity doubling or RTX 50 FP4 marketing peaks; Jetson Orin separates GPU-only Dense Tensor Core peaks from NVDLA accelerators (DLA is excluded by default unless explicitly offloaded); multi-chip boards like A16 (4×16GB) are evaluated per individual GPU chip.',
  decodeBasis:
    '视频解码实行“芯片物理硬解规格”与“当前项目视频链路兼容性”双层独立口径核算：第一层面向硬件选型模拟换算，按官方解码矩阵（NVDEC / Jetson NVDEC / RKMPP）与编解码格式（H.264 / H.265 / AV1）校验单路最大硬解宽高上限（如 Hopper/Ampere/Ada/Turing 与 Jetson AGX/NX 的 H.264 4096×4096、Blackwell 全格式 8192×8192、Jetson Orin Nano 全格式 4096×4096、RK3588 H.264/H.265 7680×4320 与 AV1 4096×2304），再按架构代际稳态并发能力核定 1080p30 基线（数据中心单芯卡对齐系统 hw_decode_budget 保守基线：5th Gen 25 路/引擎、Turing 4th Gen 19 路/引擎；多芯 A16 按官方 4×2=8 路 NVDEC 逐芯汇总为单芯 36 路 / 整卡 144 路，即 18 路/引擎；消费级 RTX 50 系列按第 6 代 NVDEC 核定 28 路/引擎，其中 RTX 5090/5080 双引擎 56 路、RTX 5070 Ti/5070 单引擎 28 路；仅关键帧模式下，系统默认后端仅 rk_mpp 支持在硬解前跳过非关键帧并应用负载与解码表面折减，NVIDIA 默认 ffmpeg_nvdec（app/core/decoder/nv.py 使用 *_cuvid 解码器，上游解码回调仍提交非关键帧且输出帧率过滤发生在硬解之后）与 Jetson 默认 jetson_gst（nvv4l2decoder）均按全帧硬解负载与完整解码表面核算，仅保留低频关键帧抽帧对 AI 推理算力的折减，其余平台仅在显式选择可在硬解前过滤非关键帧的后端策略时应用折减）。该选型稳态基线区别于后端 app/core/hw_decode_budget.py 的运行时准入软启动初值（后端对消费级与 A16 采用更保守的初始槽位，实际运行中由 NVML 解码利用率闸门自适应升档突破初值）。第二层按项目真实链路（app/core/video_probe.py 探测、app/decoder_worker.py 输入格式参数与各平台解码后端）校验可落地性，目前 H.264/H.265 可直接部署，AV1 保留芯片理论换算与软解核数参考但排除出可部署推荐。',
  decodeBasisEn:
    'Video decoding uses a two-layer model separating physical chip hardware specs from current project pipeline compatibility: Layer 1 targets hardware sizing simulation by validating single-stream dimensions against official decode engines (NVDEC / Jetson NVDEC / RKMPP) per codec (e.g., 4096×4096 for H.264 on Turing/Ampere/Hopper/Ada and Jetson AGX/NX, 8192×8192 across codecs on Blackwell, 4096×4096 across codecs on Jetson Orin Nano, and 7680×4320 H.264/H.265 / 4096×2304 AV1 on RK3588) and rating 1080p30 steady-state concurrency by engine generation—single-chip datacenter GPUs align with the conservative hw_decode_budget baseline (25 streams/engine for 5th Gen, 19 streams/engine for Turing 4th Gen), multi-chip A16 aggregates official 4×2=8 NVDEC engines across chips (36 per chip / 144 total, 18 streams/engine), and consumer RTX 50 cards use 6th-Gen NVDEC at 28 streams/engine (56 on dual-engine RTX 5090/5080, 28 on single-engine RTX 5070 Ti/5070); under keyframe-only mode with default platform backends, only rk_mpp skips non-keyframes prior to hardware decode (applying load and decode-surface reduction), whereas default NVIDIA ffmpeg_nvdec (app/core/decoder/nv.py uses *_cuvid decoders where upstream decode callbacks still submit non-keyframes and output FPS filtering happens after hardware decode) and Jetson jetson_gst (nvv4l2decoder) are budgeted at full-frame decode load and full decode surface memory while retaining AI inference FPS reduction—other platforms apply hardware decode reduction only when explicitly selecting a pre-decode skip-frame backend policy. This sizing steady-state baseline is distinct from the runtime soft-start admission seeds in app/core/hw_decode_budget.py, where consumer cards and A16 start with more conservative initial slots and adaptively scale up past the initial seed via the NVML decode-utilization gate. Layer 2 verifies end-to-end project pipeline support (app/core/video_probe.py, app/decoder_worker.py, and platform backends)—H.264/H.265 are deployable today, while AV1 retains theoretical hardware sizing and CPU fallback estimates but is excluded from deployable recommendations.',
  sources: [
    'NVIDIA Data Center & GeForce Architecture Whitepapers (Turing / Ampere / Ada Lovelace / Hopper / Blackwell)',
    'NVIDIA Video Encode and Decode GPU Support Matrix',
    'NVIDIA Video Codec SDK 13.0 — NVDEC Video Decoder API Programming Guide',
    'NVIDIA Jetson Orin Series Modules Datasheet (Super Mode GPU-Only vs NVDLA Breakdown)',
    'Rockchip RK3588 Technical Reference Manual & RKNPU v2 Specification',
  ],
  updatedAt: '2026-04',
};

export const HARDWARE_CATALOG: readonly HardwareSpec[] = [
  // ======================== 数据中心 GPU (11 款) ========================
  {
    id: 'h200',
    name: 'NVIDIA H200 SXM 141GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Hopper',
    vramGB: 141,
    isUnifiedMemory: false,
    fp16Tflops: 989.5,
    int8Tops: 1979,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 7,
      generation: '5th Gen NVDEC',
      specText: '7x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: false },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: null,
    },
    decodeCapacity1080p30: { h264: 175, h265: 210, av1: 0 },
    tdpWatts: 700,
    sparseSpecNote: '官方 2:4 Sparse 标称 1979 TFLOPS FP16 / 3958 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 1979 TFLOPS FP16 / 3958 TOPS INT8, normalized to Dense basis.',
    notes: '旗舰超大显存推理/大模型卡，7 路 NVDEC 支撑超高密 H.264/H.265 视频流，但不支持 AV1 硬解。',
    notesEn: 'Flagship 141GB HBM3e datacenter GPU with 7x NVDEC for ultra-dense H.264/H.265 streams; no hardware AV1 decode.',
  },
  {
    id: 'h100',
    name: 'NVIDIA H100 PCIe 80GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Hopper',
    vramGB: 80,
    isUnifiedMemory: false,
    fp16Tflops: 756.5,
    int8Tops: 1513,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 7,
      generation: '5th Gen NVDEC',
      specText: '7x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: false },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: null,
    },
    decodeCapacity1080p30: { h264: 175, h265: 210, av1: 0 },
    tdpWatts: 350,
    sparseSpecNote: 'PCIe 版官方 Sparse 1513 FP16 / 3026 INT8（SXM 版 Dense 为 989.5 FP16 / 700W）',
    sparseSpecNoteEn: 'PCIe edition official 2:4 Sparse is 1513 TFLOPS FP16 / 3026 TOPS INT8 (SXM Dense is 989.5 FP16 at 700W).',
    notes: '适合百路以上复杂多模型串联或 VLM 视觉大模型场景，7 路 NVDEC 吞吐极高，但不支持 AV1 硬解。',
    notesEn: 'High-throughput Hopper PCIe card ideal for 100+ multi-model or VLM pipelines with 7x NVDEC; no hardware AV1 decode.',
  },
  {
    id: 'l40s',
    name: 'NVIDIA L40S 48GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ada Lovelace',
    vramGB: 48,
    isUnifiedMemory: false,
    fp16Tflops: 366.5,
    int8Tops: 733,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 3,
      generation: '5th Gen NVDEC',
      specText: '3x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 75, h265: 90, av1: 90 },
    tdpWatts: 350,
    sparseSpecNote: '官方 2:4 Sparse 标称 733 TFLOPS FP16 / 1466 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 733 TFLOPS FP16 / 1466 TOPS INT8, normalized to Dense basis.',
    notes: '全能数据中心推理主力卡，48GB 显存 + 3 路全格式 NVDEC（含 AV1），兼顾高密解码与重型多模型。',
    notesEn: 'All-round Ada datacenter card with 48GB VRAM and 3x full-codec NVDEC (including AV1) for heavy multi-model workloads.',
  },
  {
    id: 'l40',
    name: 'NVIDIA L40 48GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ada Lovelace',
    vramGB: 48,
    isUnifiedMemory: false,
    fp16Tflops: 181,
    int8Tops: 362,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 3,
      generation: '5th Gen NVDEC',
      specText: '3x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 75, h265: 90, av1: 90 },
    tdpWatts: 300,
    sparseSpecNote: '官方 2:4 Sparse 标称 362 TFLOPS FP16 / 724 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 362 TFLOPS FP16 / 724 TOPS INT8, normalized to Dense basis.',
    notes: '48GB 大显存与 3 路 Ada NVDEC（支持 AV1），适合大分辨率视频分析与多算法驻留。',
    notesEn: '48GB VRAM with 3x Ada NVDEC (AV1 capable), well suited for high-resolution streams and multi-algorithm residency.',
  },
  {
    id: 'a100',
    name: 'NVIDIA A100 PCIe 80GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ampere',
    vramGB: 80,
    isUnifiedMemory: false,
    fp16Tflops: 312,
    int8Tops: 624,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 5,
      generation: '5th Gen NVDEC',
      specText: '5x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: false },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: null,
    },
    decodeCapacity1080p30: { h264: 125, h265: 150, av1: 0 },
    tdpWatts: 300,
    sparseSpecNote: '官方 2:4 Sparse 标称 624 TFLOPS FP16 / 1248 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 624 TFLOPS FP16 / 1248 TOPS INT8, normalized to Dense basis.',
    notes: '经典中心端重算力卡，5 路 NVDEC 可承载百路以上 H.264/H.265，但 GA100 芯片不支持 AV1 硬解。',
    notesEn: 'Proven datacenter compute workhorse with 5x NVDEC for 100+ H.264/H.265 streams; GA100 lacks hardware AV1 decode.',
  },
  {
    id: 'a40',
    name: 'NVIDIA A40 48GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ampere',
    vramGB: 48,
    isUnifiedMemory: false,
    fp16Tflops: 149.7,
    int8Tops: 299.3,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 2,
      generation: '5th Gen NVDEC',
      specText: '2x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 50, h265: 60, av1: 50 },
    tdpWatts: 300,
    sparseSpecNote: '官方 2:4 Sparse 标称 299.3 TFLOPS FP16 / 598.7 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 299.3 TFLOPS FP16 / 598.7 TOPS INT8, normalized to Dense basis.',
    notes: 'GA102 架构支持 H.264/H.265/AV1 硬解，48GB 显存充裕，适合模型多但路数在 50 路以内的中等规模集群。',
    notesEn: 'GA102 card with 48GB VRAM and 2x NVDEC supporting H.264/H.265/AV1, suited for model-heavy ~50-stream deployments.',
  },
  {
    id: 'a30',
    name: 'NVIDIA A30 24GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ampere',
    vramGB: 24,
    isUnifiedMemory: false,
    fp16Tflops: 165,
    int8Tops: 330,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 4,
      generation: '5th Gen NVDEC',
      specText: '4x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: false },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: null,
    },
    decodeCapacity1080p30: { h264: 100, h265: 120, av1: 0 },
    tdpWatts: 165,
    sparseSpecNote: '官方 2:4 Sparse 标称 330 TFLOPS FP16 / 661 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 330 TFLOPS FP16 / 661 TOPS INT8, normalized to Dense basis.',
    notes: '165W 功耗下提供 4 路 NVDEC 与 165 TFLOPS 稠密算力，H.264/H.265 能效出色，但 GA100 不支持 AV1 硬解。',
    notesEn: '165W card pairing 4x NVDEC with 165 Dense TFLOPS for efficient H.264/H.265 analytics; GA100 lacks hardware AV1 decode.',
  },
  {
    id: 'a10',
    name: 'NVIDIA A10 24GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ampere',
    vramGB: 24,
    isUnifiedMemory: false,
    fp16Tflops: 125,
    int8Tops: 250,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 2,
      generation: '5th Gen NVDEC',
      specText: '2x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 50, h265: 60, av1: 50 },
    tdpWatts: 150,
    sparseSpecNote: '官方 2:4 Sparse 标称 250 TFLOPS FP16 / 500 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 250 TFLOPS FP16 / 500 TOPS INT8, normalized to Dense basis.',
    notes: '单槽 150W 经典视频分析卡，2 路 NVDEC 原生支持 AV1，适合 32-50 路 1080p 中等密度园区部署。',
    notesEn: 'Single-slot 150W inference card with 2x NVDEC (AV1 supported), balanced for 32-50 1080p campus streams.',
  },
  {
    id: 'l4',
    name: 'NVIDIA L4 24GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ada Lovelace',
    vramGB: 24,
    isUnifiedMemory: false,
    fp16Tflops: 121,
    int8Tops: 242.5,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 4,
      generation: '5th Gen NVDEC',
      specText: '4x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 100, h265: 120, av1: 120 },
    tdpWatts: 72,
    sparseSpecNote: '官方 2:4 Sparse 标称 242 TFLOPS FP16 / 485 TOPS INT8，已折算为 Dense 稠密口径',
    sparseSpecNoteEn: 'Official 2:4 Sparse rating is 242 TFLOPS FP16 / 485 TOPS INT8, normalized to Dense basis.',
    notes: '视频分析高性价比标杆：仅 72W 半高单槽功耗即提供 4 路 Ada NVDEC（含 AV1）与 24GB 显存，单卡可稳定承载百路级视频。',
    notesEn: 'Video analytics efficiency benchmark: 72W low-profile card packing 4x Ada NVDEC (AV1 ready) and 24GB VRAM for ~100 streams.',
  },
  {
    id: 'a16',
    name: 'NVIDIA A16 64GB (4×16GB)',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Ampere',
    vramGB: 64,
    isUnifiedMemory: false,
    fp16Tflops: 71.2,
    int8Tops: 142.4,
    chipCount: 4,
    perChipSpec: {
      vramGB: 16,
      fp16Tflops: 17.8,
      int8Tops: 35.6,
      decoderCount: 2,
      decodeCapacity1080p30: { h264: 36, h265: 40, av1: 30 },
    },
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 8,
      generation: '5th Gen NVDEC',
      specText: '8x NVDEC (4x GPU × 2 NVDEC)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 144, h265: 160, av1: 120 },
    tdpWatts: 250,
    sparseSpecNote: '4 颗独立 GA107 GPU（每颗 16GB / 17.8 TFLOPS FP16 / 35.6 TOPS INT8 / 2×NVDEC），逐颗独立扣工作区与显存后汇总整卡容量',
    sparseSpecNoteEn: '4 independent GA107 GPUs (16GB / 17.8 TFLOPS FP16 / 35.6 TOPS INT8 / 2x NVDEC each); workspace and VRAM are evaluated per chip before totaling.',
    notes: '超高解码密度专用卡，按官方矩阵 4×2=8 路 NVDEC 逐芯核算（单芯 36 路 / 整卡 144 路 1080p30 H.264，区别于后端软启动保守初值）；单模型工作区必须小于单颗 16GB 可用显存并开启多 GPU 调度。',
    notesEn: 'High-density decode card sized by official 4×2=8 NVDEC per chip (36/chip, 144 total 1080p30 H.264, distinct from conservative runtime soft-start seeds); each 16GB GA107 chip must independently fit the model workspace under multi-GPU scheduling.',
  },
  {
    id: 't4',
    name: 'NVIDIA T4 16GB',
    vendor: 'NVIDIA',
    category: 'datacenter',
    architecture: 'Turing',
    vramGB: 16,
    isUnifiedMemory: false,
    fp16Tflops: 65,
    int8Tops: 130,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 2,
      generation: '4th Gen NVDEC',
      specText: '2x NVDEC (4th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: false },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: null,
    },
    decodeCapacity1080p30: { h264: 38, h265: 44, av1: 0 },
    tdpWatts: 70,
    sparseSpecNote: 'Turing 架构无 2:4 稀疏特性，标称 65 TFLOPS FP16 / 130 TOPS INT8 即为 Dense 稠密算力',
    sparseSpecNoteEn: 'Turing lacks 2:4 sparsity; rated 65 TFLOPS FP16 / 130 TOPS INT8 are native Dense peaks.',
    notes: '存量机房常见 70W 低功耗卡，适合 16-36 路 H.264/H.265 轻量检测；不支持 AV1 硬解，新建项目建议优先评估 L4。',
    notesEn: 'Legacy 70W inference card suited for 16-36 H.264/H.265 streams; lacks AV1 decode—consider L4 for new builds.',
  },

  // ======================== 消费级 GPU (9 款) ========================
  {
    id: 'rtx5090',
    name: 'NVIDIA RTX 5090 32GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Blackwell',
    vramGB: 32,
    isUnifiedMemory: false,
    fp16Tflops: 209.5,
    int8Tops: 838,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 2,
      generation: '6th Gen NVDEC',
      specText: '2x NVDEC (6th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 8192, maxHeight: 8192 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 56, h265: 64, av1: 64 },
    tdpWatts: 575,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=209.5（FP16 累加 Dense=419）；INT8 Dense=838（Sparse=1676）；官方 3352 AI TOPS 为 FP4 Sparse',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=209.5 (FP16-accum Dense=419); INT8 Dense=838 (Sparse=1676); official 3352 AI TOPS is FP4 Sparse.',
    notes: '消费级旗舰，按官方双路第 6 代 NVDEC（28 路/引擎、整卡 56 路 1080p30 H.264）与 32GB GDDR7 核定选型基线，显著缓解单卡解码短板，但 575W 功耗与散热要求高。',
    notesEn: 'Consumer flagship sized on official dual 6th-Gen NVDEC (28 streams/engine, 56 total 1080p30 H.264) and 32GB GDDR7, alleviating single-NVDEC limits while demanding heavy 575W cooling.',
  },
  {
    id: 'rtx5080',
    name: 'NVIDIA RTX 5080 16GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Blackwell',
    vramGB: 16,
    isUnifiedMemory: false,
    fp16Tflops: 112.6,
    int8Tops: 450.4,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 2,
      generation: '6th Gen NVDEC',
      specText: '2x NVDEC (6th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 8192, maxHeight: 8192 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 56, h265: 64, av1: 64 },
    tdpWatts: 360,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=112.6（FP16 累加 Dense=225.2）；INT8 Dense=450.4（官方 1801 AI TOPS 为 FP4 Sparse）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=112.6 (FP16-accum Dense=225.2); INT8 Dense=450.4 (official 1801 AI TOPS is FP4 Sparse).',
    notes: '按官方双路第 6 代 NVDEC（28 路/引擎、整卡 56 路 1080p30 H.264，支持 AV1/4:2:2）核定选型基线，解码并发较 RTX 40 系列翻倍，适合 32-56 路工作站级部署。',
    notesEn: 'Sized on official dual 6th-Gen NVDEC (28 streams/engine, 56 total 1080p30 H.264, AV1/4:2:2 capable), doubling decode capacity over RTX 40 cards for 32-56 stream workstations.',
  },
  {
    id: 'rtx5070ti',
    name: 'NVIDIA RTX 5070 Ti 16GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Blackwell',
    vramGB: 16,
    isUnifiedMemory: false,
    fp16Tflops: 87.8,
    int8Tops: 351.2,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: '6th Gen NVDEC',
      specText: '1x NVDEC (6th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 8192, maxHeight: 8192 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 28, h265: 32, av1: 32 },
    tdpWatts: 300,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=87.8（FP16 累加 Dense=175.6）；INT8 Dense=351.2（官方 1406 AI TOPS 为 FP4 Sparse）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=87.8 (FP16-accum Dense=175.6); INT8 Dense=351.2 (official 1406 AI TOPS is FP4 Sparse).',
    notes: '16GB 显存且 AI 算力充沛，但仅单路 NVDEC；超过 ~30 路全帧硬解时易触发解码瓶颈，需配合硬解前跳帧后端或 CPU 软解兜底。',
    notesEn: '16GB VRAM with strong AI compute, limited by 1x NVDEC (~28-32 1080p30 streams); pair with a pre-decode skip-frame backend or CPU fallback at higher counts.',
  },
  {
    id: 'rtx5070',
    name: 'NVIDIA RTX 5070 12GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Blackwell',
    vramGB: 12,
    isUnifiedMemory: false,
    fp16Tflops: 61.7,
    int8Tops: 246.8,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: '6th Gen NVDEC',
      specText: '1x NVDEC (6th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 8192, maxHeight: 8192 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 28, h265: 32, av1: 32 },
    tdpWatts: 250,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=61.7（FP16 累加 Dense=123.4）；INT8 Dense=246.8（官方 988 AI TOPS 为 FP4 Sparse）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=61.7 (FP16-accum Dense=123.4); INT8 Dense=246.8 (official 988 AI TOPS is FP4 Sparse).',
    notes: '入门 Blackwell 显卡，12GB 显存 + 单路第 6 代 NVDEC，适合 16-28 路单模型/双模型中小型点位。',
    notesEn: 'Entry Blackwell card with 12GB VRAM and 1x 6th-Gen NVDEC, suited for 16-28 stream small-to-medium sites.',
  },
  {
    id: 'rtx4090',
    name: 'NVIDIA RTX 4090 24GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Ada Lovelace',
    vramGB: 24,
    isUnifiedMemory: false,
    fp16Tflops: 165.2,
    int8Tops: 660.6,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: '5th Gen NVDEC',
      specText: '1x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 25, h265: 30, av1: 30 },
    tdpWatts: 450,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=165.2（FP16 累加 Dense=330.3）；INT8 Dense=660.6（Sparse=1321 TOPS）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=165.2 (FP16-accum Dense=330.3); INT8 Dense=660.6 (Sparse=1321 TOPS).',
    notes: 'AI 算力极强但仅配 1 路 NVDEC，高路数全帧接入时极易成为解码木桶短板；高路数场景需配合硬解前跳帧后端或 CPU 软解兜底。',
    notesEn: 'Massive AI compute paired with only 1x NVDEC—high stream counts quickly hit decode bottlenecks unless paired with a pre-decode skip-frame backend or CPU fallback.',
  },
  {
    id: 'rtx4080super',
    name: 'NVIDIA RTX 4080 Super 16GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Ada Lovelace',
    vramGB: 16,
    isUnifiedMemory: false,
    fp16Tflops: 104.4,
    int8Tops: 417.8,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: '5th Gen NVDEC',
      specText: '1x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 25, h265: 30, av1: 30 },
    tdpWatts: 320,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=104.4（FP16 累加 Dense=208.9）；INT8 Dense=417.8（Sparse=836 TOPS）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=104.4 (FP16-accum Dense=208.9); INT8 Dense=417.8 (Sparse=836 TOPS).',
    notes: '单卡 16GB 显存 + 单路 Ada NVDEC，适合 16-25 路重型模型或高帧率分析工作站。',
    notesEn: '16GB VRAM with 1x Ada NVDEC, well matched for 16-25 heavy-model or high-FPS workstation pipelines.',
  },
  {
    id: 'rtx4070tisuper',
    name: 'NVIDIA RTX 4070 Ti Super 16GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Ada Lovelace',
    vramGB: 16,
    isUnifiedMemory: false,
    fp16Tflops: 88.2,
    int8Tops: 352.8,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: '5th Gen NVDEC',
      specText: '1x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 25, h265: 30, av1: 30 },
    tdpWatts: 285,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=88.2（FP16 累加 Dense=176.4）；INT8 Dense=352.8（Sparse=706 TOPS）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=88.2 (FP16-accum Dense=176.4); INT8 Dense=352.8 (Sparse=706 TOPS).',
    notes: '16GB 显存甜点消费级方案，支持 AV1 硬解，适合 16-25 路中大型 YOLO 模型私有化部署。',
    notesEn: 'Sweet-spot 16GB consumer card with AV1 decode, suitable for 16-25 stream medium/large YOLO on-prem deployments.',
  },
  {
    id: 'rtx4060ti16g',
    name: 'NVIDIA RTX 4060 Ti 16GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Ada Lovelace',
    vramGB: 16,
    isUnifiedMemory: false,
    fp16Tflops: 44.1,
    int8Tops: 176.5,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: '5th Gen NVDEC',
      specText: '1x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 25, h265: 30, av1: 30 },
    tdpWatts: 165,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=44.1（FP16 累加 Dense=88.3）；INT8 Dense=176.5（Sparse=353 TOPS）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=44.1 (FP16-accum Dense=88.3); INT8 Dense=176.5 (Sparse=353 TOPS).',
    notes: '165W 低功耗 + 16GB 显存 + 完整第 5 代 NVDEC（含 AV1），是 8-24 路低预算单机极具性价比的选择。',
    notesEn: 'Cost-effective 165W card with 16GB VRAM and full 5th-Gen NVDEC (AV1), ideal for 8-24 stream budget servers.',
  },
  {
    id: 'rtx3090',
    name: 'NVIDIA RTX 3090 24GB',
    vendor: 'NVIDIA',
    category: 'consumer',
    architecture: 'Ampere',
    vramGB: 24,
    isUnifiedMemory: false,
    fp16Tflops: 71.0,
    int8Tops: 284.0,
    decodeEngine: {
      type: 'nvdec',
      defaultBackend: 'ffmpeg_nvdec',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: '5th Gen NVDEC',
      specText: '1x NVDEC (5th Gen)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 24, h265: 28, av1: 24 },
    tdpWatts: 350,
    sparseSpecNote: 'FP16 按 FP32 累加 Dense=71.0（FP16 累加 Dense=142.0）；INT8 Dense=284.0（Sparse=568 TOPS）',
    sparseSpecNoteEn: 'FP16 FP32-accum Dense=71.0 (FP16-accum Dense=142.0); INT8 Dense=284.0 (Sparse=568 TOPS).',
    notes: '存量 24GB 大显存消费卡，支持 H.264/H.265/AV1 硬解，但 350W 功耗较高且仅单路 NVDEC。',
    notesEn: 'Legacy 24GB consumer card with AV1 hardware decode, limited by 1x NVDEC and 350W power draw.',
  },

  // ======================== 边缘平台 (4 款) ========================
  {
    id: 'jetson_agx_orin_64g',
    name: 'NVIDIA Jetson AGX Orin 64GB',
    vendor: 'NVIDIA',
    category: 'edge',
    architecture: 'Ampere (Orin SoC)',
    vramGB: 64,
    isUnifiedMemory: true,
    fp16Tflops: 42.5,
    int8Tops: 85,
    dlaInt8DenseTops: 52.5,
    decodeEngine: {
      type: 'jetson_nvdec',
      defaultBackend: 'jetson_gst',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 2,
      generation: 'Orin NVDEC',
      specText: '2x Jetson NVDEC (Orin)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 16, h265: 18, av1: 16 },
    tdpWatts: 60,
    sparseSpecNote: '纯 GPU Dense 峰值 42.5 TFLOPS FP16 / 85 TOPS INT8（官方 GPU Sparse 85 / 170）；另板载 2×NVDLA（105 Sparse / 52.5 Dense INT8 TOPS，整板标称 275 Sparse TOPS），默认不计入 GPU 预算',
    sparseSpecNoteEn: 'GPU-only Dense peaks: 42.5 TFLOPS FP16 / 85 TOPS INT8 (GPU Sparse 85 / 170); onboard 2x NVDLA adds 105 Sparse / 52.5 Dense INT8 TOPS (275 Sparse TOPS total) and is excluded from the GPU budget by default.',
    notes: '旗舰边缘盒子（64GB 统一内存，60W MAXN），按纯 GPU Tensor Core 独立峰值核算（2×NVDLA 单列不混算）；内置双路 Orin NVDEC 适配 jetson_gst 与 TensorRT。',
    notesEn: 'Flagship 60W edge module (64GB unified memory) rated on GPU-only Dense peaks (2x NVDLA 52.5 Dense INT8 TOPS listed separately, excluded by default); dual Orin NVDEC runs jetson_gst + TensorRT.',
  },
  {
    id: 'jetson_orin_nx_super_16g',
    name: 'NVIDIA Jetson Orin NX Super 16GB',
    vendor: 'NVIDIA',
    category: 'edge',
    architecture: 'Ampere (Orin SoC)',
    vramGB: 16,
    isUnifiedMemory: true,
    fp16Tflops: 19,
    int8Tops: 38,
    dlaInt8DenseTops: 40.5,
    decodeEngine: {
      type: 'jetson_nvdec',
      defaultBackend: 'jetson_gst',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: 'Orin NVDEC',
      specText: '1x Jetson NVDEC (Orin)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 8192, maxHeight: 8192 },
      av1: { maxWidth: 8192, maxHeight: 8192 },
    },
    decodeCapacity1080p30: { h264: 11, h265: 18, av1: 16 },
    tdpWatts: 40,
    sparseSpecNote: '官方 Super 模式纯 GPU Dense 峰值 19 TFLOPS FP16 / 38 TOPS INT8（GPU Sparse 38 / 76）；整板标称 157 Sparse INT8 TOPS 含 2×NVDLA 约 81 Sparse / 40.5 Dense INT8 TOPS，默认不计入 GPU 预算',
    sparseSpecNoteEn: 'Official Super mode GPU-only Dense peaks: 19 TFLOPS FP16 / 38 TOPS INT8 (GPU Sparse 38 / 76); total 157 Sparse INT8 TOPS includes ~81 Sparse / 40.5 Dense INT8 TOPS from 2x NVDLA, excluded from the GPU budget by default.',
    notes: '主流边缘 AI 盒子（16GB 统一内存，40W Super 模式），按纯 GPU 独立峰值核算（2×NVDLA 需显式拆分部署方可用），部署时需一并计入本地 RingBuffer 与 CMA 内存。',
    notesEn: 'Mainstream 40W edge box (16GB unified memory, Super mode) rated on GPU-only Dense peaks (2x NVDLA ~40.5 Dense INT8 TOPS excluded by default); account for local RingBuffer and CMA headroom.',
  },
  {
    id: 'jetson_orin_nano_super_8g',
    name: 'NVIDIA Jetson Orin Nano Super 8GB',
    vendor: 'NVIDIA',
    category: 'edge',
    architecture: 'Ampere (Orin SoC)',
    vramGB: 8,
    isUnifiedMemory: true,
    fp16Tflops: 16.5,
    int8Tops: 33.5,
    dlaInt8DenseTops: 0,
    decodeEngine: {
      type: 'jetson_nvdec',
      defaultBackend: 'jetson_gst',
      supportsKeyframeHardwareDecode: false,
      decoderCount: 1,
      generation: 'Orin NVDEC',
      specText: '1x Jetson NVDEC (无硬件编码器)',
      specTextEn: '1x Jetson NVDEC (No HW Encoder)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 4096, maxHeight: 4096 },
      h265: { maxWidth: 4096, maxHeight: 4096 },
      av1: { maxWidth: 4096, maxHeight: 4096 },
    },
    decodeCapacity1080p30: { h264: 11, h265: 11, av1: 11 },
    tdpWatts: 25,
    sparseSpecNote: '官方 Super 模式纯 GPU Dense 峰值 16.5 TFLOPS FP16 / 33.5 TOPS INT8（由官方 33 Sparse FP16 / 67 Sparse INT8 折半）；该型号无板载 NVDLA',
    sparseSpecNoteEn: 'Official Super mode GPU-only Dense peaks: 16.5 TFLOPS FP16 / 33.5 TOPS INT8 (halved from 33 Sparse FP16 / 67 Sparse INT8); no onboard NVDLA.',
    notes: '轻量 25W 边缘节点（无 NVDLA、无 NVENC 硬编），具备 1 路 NVDEC 硬解，8GB 统一内存含 OS/CMA 与本地 RingBuffer，建议 4-8 路 INT8 轻量部署。',
    notesEn: 'Compact 25W edge node (no NVDLA, no NVENC) with 1x NVDEC; 8GB unified memory shares OS, CMA, and local RingBuffer—best for 4-8 INT8 streams.',
  },
  {
    id: 'rk3588',
    name: 'Rockchip RK3588 (16GB 边缘盒子)',
    nameEn: 'Rockchip RK3588 (16GB Edge Box)',
    vendor: 'Rockchip',
    category: 'edge',
    architecture: 'ARM + RKNPU v2 (3-Core)',
    vramGB: 16,
    isUnifiedMemory: true,
    fp16Tflops: 3.0,
    int8Tops: 6.0,
    decodeEngine: {
      type: 'rkmpp',
      defaultBackend: 'rk_mpp',
      supportsKeyframeHardwareDecode: true,
      decoderCount: 1,
      generation: 'RKMPP VPU',
      specText: 'RKMPP VPU (8K60 H.265 / 8K30 H.264 / 4K60 AV1)',
      pipelineCodecSupport: { h264: true, h265: true, av1: false },
    },
    pipelineCodecSupport: { h264: true, h265: true, av1: false },
    codecSupport: { h264: true, h265: true, av1: true },
    decodeMaxResolution: {
      h264: { maxWidth: 7680, maxHeight: 4320 },
      h265: { maxWidth: 7680, maxHeight: 4320 },
      av1: { maxWidth: 4096, maxHeight: 2304 },
    },
    decodeCapacity1080p30: { h264: 16, h265: 24, av1: 8 },
    tdpWatts: 15,
    sparseSpecNote: '三核 RKNPU v2 原生 6 TOPS Dense INT8 / 3 TFLOPS Dense FP16（无稀疏翻倍）；另有 8GB 内存版本',
    sparseSpecNoteEn: 'Tri-core RKNPU v2 native 6 TOPS Dense INT8 / 3 TFLOPS Dense FP16 (no sparsity doubling); an 8GB RAM variant is also available.',
    notes: '15W 国产低功耗边缘方案，VPU 硬解强于 NPU 算力；推荐 RKNN INT8 + YOLO11n/s 低抽帧，并开启 RGA 硬件缩放。',
    notesEn: '15W ARM edge platform whose RKMPP VPU outpaces NPU compute; prefer RKNN INT8 with YOLO11n/s and RGA hardware scaling.',
  },
];

export function getHardwareById(id: string): HardwareSpec | undefined {
  return HARDWARE_CATALOG.find((item) => item.id === id);
}
