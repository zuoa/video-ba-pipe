/**
 * GPU / 边缘算力三维度木桶瓶颈核算引擎
 *
 * 零 React / DOM 依赖的纯 TypeScript 计算模块，独立核算：
 * 1. AI 推理算力（统一 Dense FP16 / INT8 口径）
 * 2. 视频解码负载（独立硬解引擎 NVDEC / Jetson NVDEC / RKMPP，支持全帧硬解 / 仅关键帧硬解 / 纯 CPU 软解及溢出软解核数兜底）
 * 3. 显存 / 统一内存容量 & 宿主机 /dev/shm RingBuffer 共享内存参考
 *
 * 最终按三维度木桶短板确定单卡承载路数、所需卡数与主导瓶颈，并生成三类选型推荐与结构化公式拆解。
 */

import {
  HARDWARE_CATALOG,
  PROJECT_PIPELINE_CODEC_MATRIX,
  type CodecMaxResolution,
  type DecodeBackendType,
  type HardwareSpec,
  type VideoCodec,
} from './hardwareCatalog';

export type ComputePrecision = 'fp16' | 'int8';

export type DecodeMode = 'hardware_full' | 'hardware_keyframe' | 'cpu_software';

export type KeyframeDecodeBackendPolicy = 'platform_default' | 'skip_frame_capable';

export type ShmPixelFormat = 'nv12' | 'bgr24';

export type BottleneckType =
  | 'ai'
  | 'decode'
  | 'vram'
  | 'unsupported_codec'
  | 'unsupported_resolution'
  | 'unsupported_precision'
  | 'insufficient_frame_supply'
  | 'pipeline_unsupported_codec';

export type FrameSupplyConflictKind = 'keyframe_rate_exceeded' | 'stream_fps_exceeded';

export interface FrameSupplyConflict {
  kind: FrameSupplyConflictKind;
  requestedInferFps: number;
  maxAvailableFps: number;
  streamFps: number;
  gopSeconds: number;
  decodeMode: DecodeMode;
  reason: string;
  reasonEn: string;
  suggestion: string;
  suggestionEn: string;
}

export type ModelFamily = 'yolo11' | 'yolov8' | 'cascade' | 'custom';

export interface ModelPreset {
  id: string;
  name: string;
  nameEn: string;
  family: ModelFamily;
  /** 640×640 输入下的标准单帧计算量（GFLOPs） */
  gflopsAt640: number;
  /** 单模型基础工作区显存占用（GB，含权重、TensorRT/RKNN 引擎与运行时上下文） */
  baseVramGB: number;
  /** 每路视频在 640×640 下的推理激活与张量缓冲显存（GB） */
  perStreamTensorVramGB: number;
  description: string;
  descriptionEn: string;
}

export interface ResolutionPreset {
  id: string;
  label: string;
  width: number;
  height: number;
}

export interface CalculationInput {
  /** 目标并发视频路数 */
  targetStreams: number;
  /** 视频流解码分辨率宽度（px） */
  width: number;
  /** 视频流解码分辨率高度（px） */
  height: number;
  /** 视频源原始帧率（FPS） */
  streamFps: number;
  /** 视频流编码格式 */
  codec: VideoCodec;
  /** AI 模型预设 ID（或 'custom'） */
  modelId: string;
  /** 自定义模型在 640×640 下的 GFLOPs（当 modelId === 'custom' 时生效） */
  customGflops: number;
  /** AI 模型推理输入边长（px，如 640 / 960 / 1280） */
  inputSize: number;
  /** 每路 AI 推理频率（FPS） */
  inferFps: number;
  /** 每路串联/并行运行的模型数量倍率 */
  modelMultiplier: number;
  /** 推理量化精度 */
  precision: ComputePrecision;
  /** 视频解码策略 */
  decodeMode: DecodeMode;
  /** 关键帧间隔 GOP（秒，仅 hardware_keyframe 模式生效） */
  gopSeconds: number;
  /** 码流编码复杂度系数（0.8 低码率 / 1.0 标准 / 1.2 高码率复杂场景） */
  decodeComplexity: number;
  /** GPU/NPU 算力有效利用率（0.2 ~ 0.95） */
  computeUtilization: number;
  /** 多路 Batch 并行效率（0.3 ~ 1.0） */
  batchEfficiency: number;
  /** 后处理与前处理开销占比（0 ~ 0.5，如 0.10 表示 10% 开销） */
  postProcessOverhead: number;
  /** 显存 / 统一内存安全可用比例上限（0.5 ~ 0.95） */
  vramSafetyRatio: number;
  /** 宿主机 RingBuffer 每路缓存帧槽位数（fps × 缓冲秒数） */
  ringBufferSlots: number;
  /** RingBuffer 帧像素格式（对齐系统默认 VIDEO_FRAME_PIXEL_FORMAT='nv12'） */
  shmPixelFormat?: ShmPixelFormat;
  /** 仅关键帧硬解模式下的解码后端策略（默认 platform_default：按各平台真实默认后端判定是否应用关键帧折减） */
  keyframeDecodeBackendPolicy?: KeyframeDecodeBackendPolicy;
}

export interface ScenarioPreset {
  id: string;
  name: string;
  nameEn: string;
  description: string;
  descriptionEn: string;
  input: CalculationInput;
}

export interface AiDimensionResult {
  unit: 'TFLOPS' | 'TOPS';
  rawCompute: number;
  availableCompute: number;
  frameGflops: number;
  perStreamDemand: number;
  totalDemand: number;
  maxStreams: number;
  cardsRequired: number | null;
  singleCardLoadPercent: number | null;
  perCardLoadPercent: number | null;
  precisionUnsupported: boolean;
}

export interface DecodeDimensionResult {
  mode: DecodeMode;
  codec: VideoCodec;
  codecUnsupported: boolean;
  /** 当前项目视频链路（探测 / worker / 当前解码模式后端）是否可接入该编码 */
  pipelineCodecSupported: boolean;
  /** 当前项目视频链路是否不支持接入该编码（!pipelineCodecSupported） */
  pipelineCodecUnsupported: boolean;
  /** 该硬件对当前视频编码支持的单路最大硬解宽高上限（不支持硬解时为 null） */
  maxCodecResolution: CodecMaxResolution | null;
  /** 硬解模式下输入分辨率是否超出该硬件对应编码格式的单路最大宽高上限 */
  resolutionUnsupported: boolean;
  /** 硬件平台默认解码后端 */
  defaultBackend: DecodeBackendType;
  /** 当前策略下该硬件是否支持仅关键帧硬解跳帧 */
  keyframeHardwareSupported: boolean;
  /** 处于 hardware_keyframe 模式且因默认后端不支持跳帧而回退按全帧核算 */
  keyframeFallbackToFullFrame: boolean;
  /** 混合兜底软解是否采用仅关键帧软解折减（硬件支持格式与尺寸、处于仅关键帧模式且宿主机关键帧软解无帧供给冲突时为 true） */
  fallbackUsesKeyframeSoftwareDecode: boolean;
  /** 该硬件实际生效的关键帧负载折算系数（未启用或回退全帧时为 1） */
  effectiveKeyframeLoadFactor: number;
  capacity1080p30: number;
  equivLoadPerStream: number;
  totalEquivLoad: number;
  /** 纯 CPU 软解模式下为 null（不限制 GPU 卡数）；硬件不支持该编码或尺寸超限时为 0 */
  maxStreams: number | null;
  cardsRequired: number | null;
  singleCardLoadPercent: number | null;
  perCardLoadPercent: number | null;
  /** 单卡承载全部目标路数时，超出硬解能力（或 1 卡混合可行时的实际软解路数 / 全量软解路数） */
  overflowStreamsOnSingleCard: number;
  /** 针对 overflowStreamsOnSingleCard 估算的宿主机 CPU 软解兜底物理核数（混合关键帧兜底时按关键帧折减，其余按全帧） */
  fallbackCpuCores: number;
  /** 针对 overflowStreamsOnSingleCard 始终按全帧负载估算的纯 CPU 全帧软解物理核数 */
  fullFrameFallbackCpuCores: number;
  /** 按建议卡数部署后，宿主机仍需承担的 CPU 软解物理核数（硬解满足时为 0） */
  requiredCpuCores: number;
  /** 芯片硬件理论视角下，单卡是否可通过 CPU 软解溢出路数完成全部目标路数（不受项目链路未接入阻断） */
  theoreticalCanSingleCardWithCpuFallback: boolean;
  /** 单卡在当前项目中是否可实际通过 CPU 软解溢出路数完成全部目标路数（!pipelineSupported 时必为 false） */
  canSingleCardWithCpuFallback: boolean;
  /** 剥离硬解限制后，满足 AI 算力与逐芯片混合/软解内存约束所需的最低卡数 */
  minCardsWithoutDecodeBottleneck: number | null;
  /** 按 minCardsWithoutDecodeBottleneck 张卡逐芯片分配后，实际需由 CPU 软解兜底的总路数 */
  cpuFallbackStreamsAtMinCards: number;
  /** 按 minCardsWithoutDecodeBottleneck 张卡逐芯片分配后，实际软解总路数所需的 CPU 核数（混合关键帧兜底时按关键帧折减，其余按全帧） */
  cpuFallbackCoresAtMinCards: number;
  /** 按 minCardsWithoutDecodeBottleneck 张卡逐芯片分配后，实际软解总路数始终按全帧负载估算的纯 CPU 全帧软解核数 */
  fullFrameCpuFallbackCoresAtMinCards: number;
}

export interface VramDimensionResult {
  totalGB: number;
  isUnifiedMemory: boolean;
  /** 单卡独立 GPU 芯片数量（默认 1；A16 为 4） */
  chipCount: number;
  /** 单颗独立 GPU 显存总容量（GB） */
  perChipTotalGB: number;
  /** 单颗独立 GPU 扣除安全比例与系统/驱动预留后的可用显存（GB） */
  perChipUsableGB: number;
  /** 单颗独立 GPU 可用显存是否足够加载完整模型工作区 */
  modelFitsSingleChip: boolean;
  /** OS/容器/进程/CMA（或独立显卡驱动上下文）基础预留（GB；不含统一内存 RingBuffer 槽位） */
  osReserveGB: number;
  usableGB: number;
  modelWorkspaceGB: number;
  /** 单路本地 RingBuffer 共享内存开销（统一内存设备按当前像素格式与 1.25 余量计入；独立显卡为 0） */
  ringBufferPerStreamGB: number;
  perStreamGB: number;
  totalRequiredGB: number;
  maxStreams: number;
  cardsRequired: number | null;
  singleCardLoadPercent: number | null;
  perCardLoadPercent: number | null;
  /** 按建议卡数部署时，单台/单卡实际分配的峰值整数路数 */
  perCardAssignedStreams: number | null;
  /** 按 perCardAssignedStreams 核算的单台/单卡总显存/内存需求（GB） */
  perCardRequiredGB: number | null;
  /** 按 perCardAssignedStreams 核算的单台本地 RingBuffer 共享内存占用（统一内存设备有效，独立显卡为 0） */
  perCardShmGB: number | null;
}

export interface HardwareEvaluation {
  hardware: HardwareSpec;
  /** 芯片在所选精度、硬解格式/尺寸或软解模式下三维度理论单卡容量 effectiveMaxStreams > 0 */
  hardwareSupported: boolean;
  /** 当前编码在全局探测/worker 及当前解码模式对应后端中均可接入 */
  pipelineSupported: boolean;
  /** 该硬件按实际采用的解码方式校验出的帧供给冲突（回退全帧的后端仅校验源帧率上限） */
  frameSupplyConflict: FrameSupplyConflict | null;
  supported: boolean;
  bottleneck: BottleneckType;
  /** 芯片三维度理论短板（精度/硬解格式/硬解尺寸本身不支持时为 null） */
  theoreticalBottleneck: 'ai' | 'decode' | 'vram' | null;
  effectiveMaxStreams: number;
  /** 芯片理论所需卡数（当 hardwareSupported === true 时保留，即便项目链路未接入或帧供给冲突也供换算参考） */
  theoreticalCards: number | null;
  /** 芯片理论总功耗（W） */
  theoreticalTotalTdpWatts: number | null;
  /** 芯片理论单路功耗（W/路） */
  theoreticalWattsPerStream: number | null;
  /** 芯片理论路数冗余率（%） */
  theoreticalHeadroomPercent: number | null;
  recommendedCards: number | null;
  totalTdpWatts: number | null;
  wattsPerStream: number | null;
  totalVramGB: number | null;
  /** 按建议卡数部署后的路数冗余率（%） */
  headroomPercent: number | null;
  ai: AiDimensionResult;
  decode: DecodeDimensionResult;
  vram: VramDimensionResult;
}

export interface HostSharedMemoryEstimate {
  width: number;
  height: number;
  ringBufferSlots: number;
  targetStreams: number;
  safetyMarginRatio: number;
  /** 当前选择的 RingBuffer 像素格式（默认 nv12） */
  pixelFormat: ShmPixelFormat;
  /** 当前像素格式的每像素字节数（nv12=1.5, bgr24=3） */
  bytesPerPixel: number;
  /** 当前像素格式单帧字节数 */
  frameSizeBytes: number;
  /** NV12 单帧字节数（1.5 bytes/px） */
  frameSizeBytesNv12: number;
  /** BGR24 单帧字节数（3 bytes/px，保留向后兼容） */
  frameSizeBytesBgr24: number;
  /** 当前像素格式单帧体积（MB） */
  frameSizeMB: number;
  /** 当前像素格式单路原始帧占用（MB） */
  perStreamMB: number;
  /** 当前像素格式单路原始帧占用（GiB） */
  perStreamRawGB: number;
  /** 当前像素格式单路含 1.25 安全余量占用（GiB） */
  perStreamRecommendedGB: number;
  /** 当前像素格式全局原始帧总占用（MB） */
  rawTotalMB: number;
  /** 当前像素格式全局原始帧总占用（GiB） */
  rawTotalGB: number;
  /** 当前像素格式全局含 1.25 余量建议容量（MB） */
  recommendedMB: number;
  /** 当前像素格式全局含 1.25 余量建议容量（GiB） */
  recommendedGB: number;
  /** NV12 单路原始帧占用（GiB） */
  nv12PerStreamRawGB: number;
  /** NV12 单路含 1.25 安全余量占用（GiB） */
  nv12PerStreamRecommendedGB: number;
  /** NV12 全局原始帧总占用（GiB） */
  nv12RawTotalGB: number;
  /** 本系统默认 NV12 像素格式（1.5 bytes/px）的参考共享内存建议值（GiB） */
  nv12RecommendedGB: number;
  /** BGR24 单路原始帧占用（GiB） */
  bgr24PerStreamRawGB: number;
  /** BGR24 单路含 1.25 安全余量占用（GiB） */
  bgr24PerStreamRecommendedGB: number;
  /** BGR24 全局原始帧总占用（GiB） */
  bgr24RawTotalGB: number;
  /** BGR24 全局含 1.25 安全余量建议容量（GiB） */
  bgr24RecommendedGB: number;
}

export interface FormulaStep {
  id: string;
  title: string;
  titleEn: string;
  formula: string;
  formulaEn: string;
  substitution: string;
  substitutionEn: string;
  result: string;
  resultEn: string;
  unit: string;
  unitEn: string;
  note: string;
  noteEn: string;
}

export interface RecommendationItem {
  tier: 'balanced' | 'powerEfficient' | 'highDensity';
  evaluation: HardwareEvaluation;
  reason: string;
  reasonEn: string;
}

export interface CalculationRecommendations {
  balanced: RecommendationItem | null;
  powerEfficient: RecommendationItem | null;
  highDensity: RecommendationItem | null;
}

export interface PipelineCompatibilityStatus {
  codec: VideoCodec;
  supported: boolean;
  probeSupported: boolean;
  workerSupported: boolean;
  softwareDecodeSupported: boolean;
  backendSupport: Record<DecodeBackendType, boolean>;
  /** 当前参数下芯片物理能力可承载（hardwareSupported === true）的硬件数量 */
  theoreticalHardwareCount: number;
  reason: string;
  reasonEn: string;
  suggestion: string;
  suggestionEn: string;
}

export interface CalculationSummary {
  targetStreams: number;
  aiUnit: 'TFLOPS' | 'TOPS';
  frameGflops: number;
  aiPerStreamDemand: number;
  totalAiDemand: number;
  effectiveComputeEfficiency: number;
  resolutionRatio: number;
  pixelRateRatio: number;
  fullFrameEquivPerStream: number;
  keyframeLoadFactor: number;
  /** 仅关键帧模式下按硬解前跳帧/关键帧软解折减后的单路等效 1080p30 负载（其他模式为 null） */
  skipFrameDecodeEquivPerStream: number | null;
  /** 仅关键帧模式下按硬解前跳帧/关键帧软解折减后的总等效 1080p30 负载（其他模式为 null） */
  skipFrameTotalDecodeEquiv1080p30: number | null;
  decodeEquivPerStream: number;
  totalDecodeEquiv1080p30: number;
  /** 全量纯 CPU 全帧软解参考物理核数（始终按全帧负载计算，与切换至 cpu_software 模式完全一致） */
  softwareDecodeTotalCpuCores: number;
  /** 仅关键帧硬解模式下全量仅关键帧软解参考物理核数（其他模式下为 null） */
  keyframeSoftwareDecodeTotalCpuCores: number | null;
  hostSharedMemory: HostSharedMemoryEstimate;
  /** 仅当所有适用硬件后端均发生帧供给冲突时置为非空（用于决定是否暂停全部推荐） */
  frameSupplyConflict: FrameSupplyConflict | null;
  /** 仅当部分后端（如支持跳帧的 NVDEC / RKMPP）发生帧供给冲突、而回退全帧后端无冲突时记录冲突对象，否则为 null */
  partialFrameSupplyConflict: FrameSupplyConflict | null;
  /** 发生帧供给冲突的硬件条目数量 */
  frameSupplyConflictCount: number;
  pipelineCompatibility: PipelineCompatibilityStatus;
  supportedCount: number;
  unsupportedCount: number;
}

export interface CalculationResult {
  normalizedInput: CalculationInput;
  model: ModelPreset;
  summary: CalculationSummary;
  evaluations: HardwareEvaluation[];
  recommendations: CalculationRecommendations;
  formulaBreakdown: FormulaStep[];
}

export const RESOLUTION_PRESETS: readonly ResolutionPreset[] = [
  { id: '720p', label: '1280×720 (720p HD)', width: 1280, height: 720 },
  { id: '1080p', label: '1920×1080 (1080p FHD)', width: 1920, height: 1080 },
  { id: '1440p', label: '2560×1440 (2K QHD)', width: 2560, height: 1440 },
  { id: '4k', label: '3840×2160 (4K UHD)', width: 3840, height: 2160 },
];

export const MODEL_PRESETS: readonly ModelPreset[] = [
  {
    id: 'yolo11n',
    name: 'YOLO11n (6.5 GFLOPs)',
    nameEn: 'YOLO11n (6.5 GFLOPs)',
    family: 'yolo11',
    gflopsAt640: 6.5,
    baseVramGB: 0.55,
    perStreamTensorVramGB: 0.025,
    description: '新一代超轻量检测模型，适合边缘盒子与百路高密接入',
    descriptionEn: 'Ultra-lightweight detector ideal for edge boxes and high-density streams',
  },
  {
    id: 'yolo11s',
    name: 'YOLO11s (21.5 GFLOPs)',
    nameEn: 'YOLO11s (21.5 GFLOPs)',
    family: 'yolo11',
    gflopsAt640: 21.5,
    baseVramGB: 0.9,
    perStreamTensorVramGB: 0.04,
    description: '精度与速度最均衡的主力检测模型，推荐默认选型',
    descriptionEn: 'Balanced accuracy-to-speed workhorse recommended as default',
  },
  {
    id: 'yolo11m',
    name: 'YOLO11m (68.0 GFLOPs)',
    nameEn: 'YOLO11m (68.0 GFLOPs)',
    family: 'yolo11',
    gflopsAt640: 68.0,
    baseVramGB: 1.5,
    perStreamTensorVramGB: 0.06,
    description: '中等规模高精度检测模型，适合远距离小目标与复杂工业场景',
    descriptionEn: 'Medium-scale high-accuracy model for small targets and complex scenes',
  },
  {
    id: 'yolo11l',
    name: 'YOLO11l (86.9 GFLOPs)',
    nameEn: 'YOLO11l (86.9 GFLOPs)',
    family: 'yolo11',
    gflopsAt640: 86.9,
    baseVramGB: 1.9,
    perStreamTensorVramGB: 0.075,
    description: '大型检测模型，兼顾高召回率与较优参数效率',
    descriptionEn: 'Large detector balancing high recall with parameter efficiency',
  },
  {
    id: 'yolo11x',
    name: 'YOLO11x (194.9 GFLOPs)',
    nameEn: 'YOLO11x (194.9 GFLOPs)',
    family: 'yolo11',
    gflopsAt640: 194.9,
    baseVramGB: 2.8,
    perStreamTensorVramGB: 0.1,
    description: '超大型检测模型，面向极致精度要求的中心端算力卡',
    descriptionEn: 'Extra-large detector targeting maximum accuracy on datacenter GPUs',
  },
  {
    id: 'yolov8n',
    name: 'YOLOv8n (8.7 GFLOPs)',
    nameEn: 'YOLOv8n (8.7 GFLOPs)',
    family: 'yolov8',
    gflopsAt640: 8.7,
    baseVramGB: 0.6,
    perStreamTensorVramGB: 0.025,
    description: '经典超轻量检测模型，广泛兼容 RKNN / TensorRT 存量权重',
    descriptionEn: 'Classic nano detector widely deployed across RKNN and TensorRT',
  },
  {
    id: 'yolov8s',
    name: 'YOLOv8s (28.6 GFLOPs)',
    nameEn: 'YOLOv8s (28.6 GFLOPs)',
    family: 'yolov8',
    gflopsAt640: 28.6,
    baseVramGB: 1.0,
    perStreamTensorVramGB: 0.04,
    description: '经典轻量检测模型，适合通用安防与周界入侵检测',
    descriptionEn: 'Classic small detector for general security and perimeter analytics',
  },
  {
    id: 'yolov8m',
    name: 'YOLOv8m (78.9 GFLOPs)',
    nameEn: 'YOLOv8m (78.9 GFLOPs)',
    family: 'yolov8',
    gflopsAt640: 78.9,
    baseVramGB: 1.6,
    perStreamTensorVramGB: 0.065,
    description: '经典中等规模检测模型，适合多类别细粒度目标识别',
    descriptionEn: 'Classic medium detector for multi-class fine-grained recognition',
  },
  {
    id: 'yolov8l',
    name: 'YOLOv8l (165.2 GFLOPs)',
    nameEn: 'YOLOv8l (165.2 GFLOPs)',
    family: 'yolov8',
    gflopsAt640: 165.2,
    baseVramGB: 2.4,
    perStreamTensorVramGB: 0.085,
    description: '大型 YOLOv8 模型，算力消耗显著高于 YOLO11l',
    descriptionEn: 'Large YOLOv8 detector with notably higher compute demand than YOLO11l',
  },
  {
    id: 'yolov8x',
    name: 'YOLOv8x (257.8 GFLOPs)',
    nameEn: 'YOLOv8x (257.8 GFLOPs)',
    family: 'yolov8',
    gflopsAt640: 257.8,
    baseVramGB: 3.2,
    perStreamTensorVramGB: 0.11,
    description: '超大型 YOLOv8 模型，适合低路数高精度质检与复核',
    descriptionEn: 'Extra-large YOLOv8 detector for low-stream precision inspection',
  },
  {
    id: 'cascade_det_cls',
    name: '多模型串联：检测 + 二级属性分类 (36.0 GFLOPs)',
    nameEn: 'Multi-Model Cascade: Detection + Secondary Classifier (36.0 GFLOPs)',
    family: 'cascade',
    gflopsAt640: 36.0,
    baseVramGB: 1.4,
    perStreamTensorVramGB: 0.055,
    description: '典型工地/工厂两阶段编排（如 YOLO11s 人体检测 + 安全帽/工服分类）',
    descriptionEn: 'Typical two-stage workflow (e.g. YOLO11s person detection + PPE attribute classifier)',
  },
  {
    id: 'cascade_reid_face',
    name: '多模型串联：目标/人脸检测 + ReID/特征提取 (95.0 GFLOPs)',
    nameEn: 'Multi-Model Cascade: Detection + ReID / Face Embedding (95.0 GFLOPs)',
    family: 'cascade',
    gflopsAt640: 95.0,
    baseVramGB: 2.5,
    perStreamTensorVramGB: 0.085,
    description: '典型客流追踪与人脸识别多模型工作流（检测 + OSNet ReID + 人脸特征）',
    descriptionEn: 'Multi-model pipeline combining detection, OSNet ReID, and face feature extraction',
  },
  {
    id: 'custom',
    name: '自定义模型 (Custom GFLOPs)',
    nameEn: 'Custom Model (Custom GFLOPs)',
    family: 'custom',
    gflopsAt640: 50.0,
    baseVramGB: 1.5,
    perStreamTensorVramGB: 0.05,
    description: '手动填写模型在 640×640 输入分辨率下的单帧 GFLOPs',
    descriptionEn: 'Enter custom single-frame GFLOPs measured at 640×640 input size',
  },
];

export const DEFAULT_CALCULATION_INPUT: CalculationInput = {
  targetStreams: 32,
  width: 1920,
  height: 1080,
  streamFps: 25,
  codec: 'h264',
  modelId: 'yolo11s',
  customGflops: 50,
  inputSize: 640,
  inferFps: 5,
  modelMultiplier: 1,
  precision: 'fp16',
  decodeMode: 'hardware_full',
  gopSeconds: 2,
  decodeComplexity: 1.0,
  computeUtilization: 0.70,
  batchEfficiency: 0.85,
  postProcessOverhead: 0.10,
  vramSafetyRatio: 0.85,
  ringBufferSlots: 30,
  shmPixelFormat: 'nv12',
  keyframeDecodeBackendPolicy: 'platform_default',
};

export const SCENARIO_PRESETS: readonly ScenarioPreset[] = [
  {
    id: 'edge_box_8ch',
    name: '边缘盒子轻量巡检 (8 路)',
    nameEn: 'Edge Box Light Patrol (8 ch)',
    description: '8 路 1080p25 H.265 + YOLO11n INT8 @ 2fps 全帧硬解，适配 RK3588 / Jetson Orin Nano/NX',
    descriptionEn: '8x 1080p25 H.265 with YOLO11n INT8 @ 2fps full hardware decode for RK3588 / Jetson Orin',
    input: {
      ...DEFAULT_CALCULATION_INPUT,
      targetStreams: 8,
      width: 1920,
      height: 1080,
      streamFps: 25,
      codec: 'h265',
      modelId: 'yolo11n',
      inputSize: 640,
      inferFps: 2,
      modelMultiplier: 1,
      precision: 'int8',
      decodeMode: 'hardware_full',
      ringBufferSlots: 15,
    },
  },
  {
    id: 'campus_standard_32ch',
    name: '园区/工厂标准安防 (32 路)',
    nameEn: 'Campus / Factory Standard Security (32 ch)',
    description: '32 路 1080p25 H.264 + YOLO11s FP16 @ 5fps 全帧硬解，典型单机中密分析场景',
    descriptionEn: '32x 1080p25 H.264 with YOLO11s FP16 @ 5fps full hardware decode for standard sites',
    input: {
      ...DEFAULT_CALCULATION_INPUT,
      targetStreams: 32,
      width: 1920,
      height: 1080,
      streamFps: 25,
      codec: 'h264',
      modelId: 'yolo11s',
      inputSize: 640,
      inferFps: 5,
      modelMultiplier: 1,
      precision: 'fp16',
      decodeMode: 'hardware_full',
      ringBufferSlots: 30,
    },
  },
  {
    id: 'high_density_64ch',
    name: '高密解码瓶颈场景 (64 路)',
    nameEn: 'High-Density Decode Bottleneck (64 ch)',
    description: '64 路 1080p30 H.264 + YOLO11s FP16 @ 3fps 全帧硬解，直观对比单 NVDEC 消费卡与多 NVDEC 数据中心卡',
    descriptionEn: '64x 1080p30 H.264 with YOLO11s FP16 @ 3fps contrasting single-NVDEC consumer cards vs multi-NVDEC datacenter GPUs',
    input: {
      ...DEFAULT_CALCULATION_INPUT,
      targetStreams: 64,
      width: 1920,
      height: 1080,
      streamFps: 30,
      codec: 'h264',
      modelId: 'yolo11s',
      inputSize: 640,
      inferFps: 3,
      modelMultiplier: 1,
      precision: 'fp16',
      decodeMode: 'hardware_full',
      ringBufferSlots: 30,
    },
  },
  {
    id: 'keyframe_patrol_128ch',
    name: '百路级低频关键帧抽帧 (128 路)',
    nameEn: '128-Stream Keyframe Patrol',
    description: '128 路 1080p25 H.265 + YOLO11s INT8 @ 0.5fps（GOP=2s），低频关键帧抽帧大幅降低 AI 推理算力；默认 CUVID / Jetson 硬解仍按全帧核算，仅硬解前跳帧后端（如 RKMPP）或溢出 CPU 关键帧软解折减解码压力',
    descriptionEn: '128x 1080p25 H.265 with YOLO11s INT8 @ 0.5fps (2s GOP): low-rate keyframe sampling slashes AI compute; default CUVID / Jetson hardware decode is still sized at full-frame load, with decode reduction applied only on pre-decode skip-frame backends (e.g. RKMPP) or CPU keyframe software fallback',
    input: {
      ...DEFAULT_CALCULATION_INPUT,
      targetStreams: 128,
      width: 1920,
      height: 1080,
      streamFps: 25,
      codec: 'h265',
      modelId: 'yolo11s',
      inputSize: 640,
      inferFps: 0.5,
      modelMultiplier: 1,
      precision: 'int8',
      decodeMode: 'hardware_keyframe',
      gopSeconds: 2,
      ringBufferSlots: 10,
    },
  },
  {
    id: 'uhd_4k_multimodel_16ch',
    name: '4K 超清多模型串联 (16 路)',
    nameEn: '4K Multi-Model Cascade (16 ch)',
    description: '16 路 4K@25fps H.265 + 2×YOLO11m (960px) FP16 @ 5fps，重点检验大显存与 4K 解码压力',
    descriptionEn: '16x 4K@25fps H.265 with 2x YOLO11m (960px) FP16 @ 5fps stressing VRAM and 4K hardware decode',
    input: {
      ...DEFAULT_CALCULATION_INPUT,
      targetStreams: 16,
      width: 3840,
      height: 2160,
      streamFps: 25,
      codec: 'h265',
      modelId: 'yolo11m',
      inputSize: 960,
      inferFps: 5,
      modelMultiplier: 2,
      precision: 'fp16',
      decodeMode: 'hardware_full',
      ringBufferSlots: 20,
    },
  },
];

/** 每 1.0 等效 1080p30 路数进行 CPU 软件解码（含色彩转换与余量）所需的物理 CPU 核数 */
export const CPU_CORES_PER_1080P30_DECODE: Record<VideoCodec, number> = {
  h264: 0.5,
  h265: 0.85,
  av1: 1.2,
};

/** RingBuffer 共享内存各像素格式每像素字节数（系统默认 NV12 = 1.5 bytes/px） */
export const SHM_BYTES_PER_PIXEL: Record<ShmPixelFormat, number> = {
  nv12: 1.5,
  bgr24: 3,
};

/** 1080p30 单路硬件解码默认显存表面缓冲（GB，对齐 env.example HW_DECODE_NV_VRAM_PER_INSTANCE_MB=128） */
const HW_DECODE_VRAM_1080P_GB = 0.125;

/** 边缘统一内存设备在纯软解时的单路 1080p 帧缓冲内存（GB） */
const UNIFIED_SW_DECODE_MEM_1080P_GB = 0.08;

/** 宿主机 /dev/shm RingBuffer 共享内存安全余量系数（含元数据头、seqlock 与系统波动） */
const HOST_SHM_SAFETY_MARGIN = 1.25;

const BYTES_PER_MB = 1024 * 1024;
const BYTES_PER_GB = 1024 * 1024 * 1024;

const FLOAT_INT_REL_EPSILON = 1e-11;
const FLOAT_INT_ABS_EPSILON = 1e-12;

function clamp(value: number, min: number, max: number, fallback: number): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(min, value));
}

function roundTo(value: number, digits: number): number {
  const factor = 10 ** digits;
  return Math.round(value * factor) / factor;
}

/**
 * 将距离整数在 IEEE-754 浮点舍入残差范围内的值吸附到最近整数，
 * 避免如 56.99999999999999 向下取整为 56 或 2.0000000000000004 向上取整为 3。
 */
function snapNearInteger(value: number): number {
  if (!Number.isFinite(value)) return value;
  const nearest = Math.round(value);
  const tolerance = Math.max(FLOAT_INT_ABS_EPSILON, Math.abs(nearest) * FLOAT_INT_REL_EPSILON);
  return Math.abs(value - nearest) <= tolerance ? nearest : value;
}

function floorCapacity(quotient: number): number {
  if (!Number.isFinite(quotient) || quotient <= 0) return 0;
  return Math.max(0, Math.floor(snapNearInteger(quotient)));
}

function ceilDemand(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 0;
  return Math.max(0, Math.ceil(snapNearInteger(value)));
}

/** 精确整数除法向上取整，用于整数目标路数除以整数单卡上限 */
function ceilIntegerDiv(numerator: number, denominator: number): number {
  if (
    !Number.isFinite(numerator) ||
    !Number.isFinite(denominator) ||
    numerator <= 0 ||
    denominator <= 0
  ) {
    return 0;
  }
  const n = Math.trunc(numerator);
  const d = Math.trunc(denominator);
  return Math.floor((n + d - 1) / d);
}

export function normalizeCalculationInput(
  raw: Partial<CalculationInput> | undefined,
): CalculationInput {
  const merged = { ...DEFAULT_CALCULATION_INPUT, ...(raw ?? {}) };
  const validCodec: VideoCodec =
    merged.codec === 'h264' || merged.codec === 'h265' || merged.codec === 'av1'
      ? merged.codec
      : DEFAULT_CALCULATION_INPUT.codec;
  const validPrecision: ComputePrecision =
    merged.precision === 'fp16' || merged.precision === 'int8'
      ? merged.precision
      : DEFAULT_CALCULATION_INPUT.precision;
  const validDecodeMode: DecodeMode =
    merged.decodeMode === 'hardware_full' ||
    merged.decodeMode === 'hardware_keyframe' ||
    merged.decodeMode === 'cpu_software'
      ? merged.decodeMode
      : DEFAULT_CALCULATION_INPUT.decodeMode;
  const validShmPixelFormat: ShmPixelFormat =
    merged.shmPixelFormat === 'bgr24' || merged.shmPixelFormat === 'nv12'
      ? merged.shmPixelFormat
      : 'nv12';
  const validKeyframeDecodeBackendPolicy: KeyframeDecodeBackendPolicy =
    merged.keyframeDecodeBackendPolicy === 'skip_frame_capable'
      ? 'skip_frame_capable'
      : 'platform_default';

  const modelExists = MODEL_PRESETS.some((item) => item.id === merged.modelId);

  return {
    targetStreams: Math.round(clamp(merged.targetStreams, 1, 10000, DEFAULT_CALCULATION_INPUT.targetStreams)),
    width: Math.round(clamp(merged.width, 320, 7680, DEFAULT_CALCULATION_INPUT.width)),
    height: Math.round(clamp(merged.height, 240, 4320, DEFAULT_CALCULATION_INPUT.height)),
    streamFps: clamp(merged.streamFps, 1, 120, DEFAULT_CALCULATION_INPUT.streamFps),
    codec: validCodec,
    modelId: modelExists ? merged.modelId : DEFAULT_CALCULATION_INPUT.modelId,
    customGflops: clamp(merged.customGflops, 0.5, 2000, DEFAULT_CALCULATION_INPUT.customGflops),
    inputSize: Math.round(clamp(merged.inputSize, 160, 2048, DEFAULT_CALCULATION_INPUT.inputSize)),
    inferFps: clamp(merged.inferFps, 0.1, 120, DEFAULT_CALCULATION_INPUT.inferFps),
    modelMultiplier: clamp(merged.modelMultiplier, 1, 20, DEFAULT_CALCULATION_INPUT.modelMultiplier),
    precision: validPrecision,
    decodeMode: validDecodeMode,
    gopSeconds: clamp(merged.gopSeconds, 0.25, 30, DEFAULT_CALCULATION_INPUT.gopSeconds),
    decodeComplexity: clamp(merged.decodeComplexity, 0.5, 2.0, DEFAULT_CALCULATION_INPUT.decodeComplexity),
    computeUtilization: clamp(merged.computeUtilization, 0.2, 0.95, DEFAULT_CALCULATION_INPUT.computeUtilization),
    batchEfficiency: clamp(merged.batchEfficiency, 0.3, 1.0, DEFAULT_CALCULATION_INPUT.batchEfficiency),
    postProcessOverhead: clamp(merged.postProcessOverhead, 0, 0.5, DEFAULT_CALCULATION_INPUT.postProcessOverhead),
    vramSafetyRatio: clamp(merged.vramSafetyRatio, 0.5, 0.95, DEFAULT_CALCULATION_INPUT.vramSafetyRatio),
    ringBufferSlots: Math.round(clamp(merged.ringBufferSlots, 1, 1800, DEFAULT_CALCULATION_INPUT.ringBufferSlots)),
    shmPixelFormat: validShmPixelFormat,
    keyframeDecodeBackendPolicy: validKeyframeDecodeBackendPolicy,
  };
}

export function resolveModelPreset(input: CalculationInput): ModelPreset {
  const preset =
    MODEL_PRESETS.find((item) => item.id === input.modelId) ?? MODEL_PRESETS[1];
  if (preset.id !== 'custom') {
    return preset;
  }
  const gflops = input.customGflops;
  // 自定义模型按 GFLOPs 合理估算基础工作区显存与单路张量显存
  const estimatedBaseVram = roundTo(clamp(0.45 + Math.sqrt(gflops) * 0.14, 0.5, 6.0, 1.5), 2);
  const estimatedPerStreamVram = roundTo(clamp(0.02 + gflops * 0.0005, 0.02, 0.2, 0.05), 3);
  return {
    ...preset,
    gflopsAt640: gflops,
    baseVramGB: estimatedBaseVram,
    perStreamTensorVramGB: estimatedPerStreamVram,
  };
}

export interface DetectFrameSupplyConflictOptions {
  /** 硬件实际采用的解码方式（缺省使用 input.decodeMode） */
  effectiveDecodeMode?: DecodeMode;
}

/**
 * 校验目标推理频率是否超出有效新帧供给上限：
 * 1. 当实际生效解码方式不为 hardware_keyframe 时，仅校验 inferFps > streamFps + 1e-6（视频源帧率上限）；
 * 2. 仅当实际生效解码方式为 hardware_keyframe（-skip_frame nokey）时，校验 Math.min(streamFps, 1 / gopSeconds)。
 * 上述冲突无法通过增加 GPU 卡数补足缺失的新帧，需提示调整参数。
 */
export function detectFrameSupplyConflict(
  input: CalculationInput,
  options?: DetectFrameSupplyConflictOptions,
): FrameSupplyConflict | null {
  const epsilon = 1e-6;
  const effectiveDecodeMode: DecodeMode = options?.effectiveDecodeMode ?? input.decodeMode;
  const keyframeFps = 1 / Math.max(0.25, input.gopSeconds);

  if (effectiveDecodeMode === 'hardware_keyframe') {
    const maxAvailable = Math.min(input.streamFps, keyframeFps);
    if (input.inferFps > maxAvailable + epsilon) {
      const maxAvailableRounded = roundTo(maxAvailable, 3);
      if (input.streamFps <= keyframeFps + epsilon && input.inferFps > input.streamFps + epsilon) {
        return {
          kind: 'stream_fps_exceeded',
          requestedInferFps: input.inferFps,
          maxAvailableFps: maxAvailableRounded,
          streamFps: input.streamFps,
          gopSeconds: input.gopSeconds,
          decodeMode: effectiveDecodeMode,
          reason: `目标推理频率（${input.inferFps} FPS）高于视频源原始帧率（${input.streamFps} FPS），单路最多仅能供给 ${maxAvailableRounded} FPS 新帧；增加 GPU 卡数无法补足缺失的新帧。`,
          reasonEn: `Requested inference rate (${input.inferFps} FPS) exceeds source stream FPS (${input.streamFps} FPS), capping new frames at ${maxAvailableRounded} FPS per stream; adding GPUs cannot create missing frames.`,
          suggestion: `请将每路推理频率降至 ≤ ${maxAvailableRounded} FPS，或提高视频源采集帧率。`,
          suggestionEn: `Lower inference FPS to ≤ ${maxAvailableRounded} FPS or increase the source stream frame rate.`,
        };
      }

      const maxGopForTarget = roundTo(1 / Math.max(0.1, input.inferFps), 2);
      return {
        kind: 'keyframe_rate_exceeded',
        requestedInferFps: input.inferFps,
        maxAvailableFps: maxAvailableRounded,
        streamFps: input.streamFps,
        gopSeconds: input.gopSeconds,
        decodeMode: effectiveDecodeMode,
        reason: `仅关键帧硬解模式（-skip_frame nokey）下，GOP=${input.gopSeconds}s 每路仅产出 ${maxAvailableRounded} FPS 新关键帧，低于请求的 ${input.inferFps} FPS 推理频率；增加 GPU 卡数无法补足缺失的新帧。`,
        reasonEn: `Under keyframe-only decode (-skip_frame nokey), a ${input.gopSeconds}s GOP yields only ${maxAvailableRounded} new frames/sec per stream, below the requested ${input.inferFps} FPS; adding GPUs cannot synthesize missing keyframes.`,
        suggestion: `请将推理频率降至 ≤ ${maxAvailableRounded} FPS、将摄像头 GOP 缩短至 ≤ ${maxGopForTarget}s，或切换为“全帧硬解”模式。`,
        suggestionEn: `Lower inference FPS to ≤ ${maxAvailableRounded} FPS, shorten camera GOP to ≤ ${maxGopForTarget}s, or switch to Full Hardware Decode.`,
      };
    }
    return null;
  }

  if (input.inferFps > input.streamFps + epsilon) {
    const maxAvailableRounded = roundTo(input.streamFps, 3);
    return {
      kind: 'stream_fps_exceeded',
      requestedInferFps: input.inferFps,
      maxAvailableFps: maxAvailableRounded,
      streamFps: input.streamFps,
      gopSeconds: input.gopSeconds,
      decodeMode: effectiveDecodeMode,
      reason: `目标推理频率（${input.inferFps} FPS）高于视频源原始帧率（${input.streamFps} FPS），单路最多仅能供给 ${maxAvailableRounded} FPS 新帧；增加 GPU 卡数无法补足缺失的新帧。`,
      reasonEn: `Requested inference rate (${input.inferFps} FPS) exceeds source stream FPS (${input.streamFps} FPS), capping new frames at ${maxAvailableRounded} FPS per stream; adding GPUs cannot create missing frames.`,
      suggestion: `请将每路推理频率降至 ≤ ${maxAvailableRounded} FPS，或提高视频源采集帧率。`,
      suggestionEn: `Lower inference FPS to ≤ ${maxAvailableRounded} FPS or increase the source stream frame rate.`,
    };
  }

  return null;
}

/**
 * 计算仅关键帧硬解模式下相对全帧硬解的负载系数（范围 [0.04, 1.0]）。
 * - 对应 -skip_frame nokey 仅解码关键帧的物理吞吐，随 GOP 缩短（I 帧变密）单调上升；
 * - 含 0.04 基础解码上下文开销，防止并发路数脱离硬件会话现实；
 * - 当关键帧率接近源帧率时平滑收敛至 1.0（全帧负载）。
 */
export function computeKeyframeLoadFactor(
  streamFps: number,
  _inferFps: number,
  gopSeconds: number,
): number {
  const safeStreamFps = Math.max(1, streamFps);
  const safeGop = Math.max(0.25, gopSeconds);
  const keyframeFps = Math.min(safeStreamFps, 1 / safeGop);
  // I 帧帧内解码码率密度高于 P/B 帧，引入 1.35x 单帧权重并在接近全帧时封顶 1.0
  const frameLoadRatio = Math.min(1, (keyframeFps / safeStreamFps) * 1.35);
  return Math.min(1, 0.04 + 0.96 * frameLoadRatio);
}

/**
 * 估算若干路视频改用宿主机 CPU 软解所需的物理 CPU 核数（近整数边界校正后向上取整）。
 */
export function estimateSoftwareDecodeCpuCores(
  streams: number,
  equivLoadPerStream: number,
  codec: VideoCodec,
): number {
  if (streams <= 0 || equivLoadPerStream <= 0) return 0;
  const coresPerEquiv = CPU_CORES_PER_1080P30_DECODE[codec];
  return ceilDemand(streams * equivLoadPerStream * coresPerEquiv);
}

/**
 * 估算 RingBuffer 共享内存容量（对齐系统默认 NV12 1.5 bytes/px，同时输出 BGR24 3 bytes/px 与 1.25 安全余量明细）。
 */
export function estimateHostSharedMemory(
  input: CalculationInput,
): HostSharedMemoryEstimate {
  const pixelFormat: ShmPixelFormat =
    input.shmPixelFormat === 'bgr24' ? 'bgr24' : 'nv12';
  const bytesPerPixel = SHM_BYTES_PER_PIXEL[pixelFormat];

  const frameSizeBytesNv12 = input.width * input.height * SHM_BYTES_PER_PIXEL.nv12;
  const frameSizeBytesBgr24 = input.width * input.height * SHM_BYTES_PER_PIXEL.bgr24;
  const frameSizeBytes = input.width * input.height * bytesPerPixel;

  const activePerStreamRawBytes = frameSizeBytes * input.ringBufferSlots;
  const activePerStreamRecBytes = activePerStreamRawBytes * HOST_SHM_SAFETY_MARGIN;
  const activeRawTotalBytes = activePerStreamRawBytes * input.targetStreams;
  const activeRecommendedBytes = activeRawTotalBytes * HOST_SHM_SAFETY_MARGIN;

  const nv12PerStreamRawBytes = frameSizeBytesNv12 * input.ringBufferSlots;
  const nv12PerStreamRecBytes = nv12PerStreamRawBytes * HOST_SHM_SAFETY_MARGIN;
  const nv12RawTotalBytes = nv12PerStreamRawBytes * input.targetStreams;
  const nv12RecommendedBytes = nv12RawTotalBytes * HOST_SHM_SAFETY_MARGIN;

  const bgr24PerStreamRawBytes = frameSizeBytesBgr24 * input.ringBufferSlots;
  const bgr24PerStreamRecBytes = bgr24PerStreamRawBytes * HOST_SHM_SAFETY_MARGIN;
  const bgr24RawTotalBytes = bgr24PerStreamRawBytes * input.targetStreams;
  const bgr24RecommendedBytes = bgr24RawTotalBytes * HOST_SHM_SAFETY_MARGIN;

  return {
    width: input.width,
    height: input.height,
    ringBufferSlots: input.ringBufferSlots,
    targetStreams: input.targetStreams,
    safetyMarginRatio: HOST_SHM_SAFETY_MARGIN,
    pixelFormat,
    bytesPerPixel,
    frameSizeBytes,
    frameSizeBytesNv12,
    frameSizeBytesBgr24,
    frameSizeMB: roundTo(frameSizeBytes / BYTES_PER_MB, 2),
    perStreamMB: roundTo(activePerStreamRawBytes / BYTES_PER_MB, 1),
    perStreamRawGB: roundTo(activePerStreamRawBytes / BYTES_PER_GB, 3),
    perStreamRecommendedGB: roundTo(activePerStreamRecBytes / BYTES_PER_GB, 3),
    rawTotalMB: roundTo(activeRawTotalBytes / BYTES_PER_MB, 1),
    rawTotalGB: roundTo(activeRawTotalBytes / BYTES_PER_GB, 2),
    recommendedMB: roundTo(activeRecommendedBytes / BYTES_PER_MB, 1),
    recommendedGB: roundTo(activeRecommendedBytes / BYTES_PER_GB, 2),
    nv12PerStreamRawGB: roundTo(nv12PerStreamRawBytes / BYTES_PER_GB, 3),
    nv12PerStreamRecommendedGB: roundTo(nv12PerStreamRecBytes / BYTES_PER_GB, 3),
    nv12RawTotalGB: roundTo(nv12RawTotalBytes / BYTES_PER_GB, 2),
    nv12RecommendedGB: roundTo(nv12RecommendedBytes / BYTES_PER_GB, 2),
    bgr24PerStreamRawGB: roundTo(bgr24PerStreamRawBytes / BYTES_PER_GB, 3),
    bgr24PerStreamRecommendedGB: roundTo(bgr24PerStreamRecBytes / BYTES_PER_GB, 3),
    bgr24RawTotalGB: roundTo(bgr24RawTotalBytes / BYTES_PER_GB, 2),
    bgr24RecommendedGB: roundTo(bgr24RecommendedBytes / BYTES_PER_GB, 2),
  };
}

function computeOsReserveGB(hw: HardwareSpec): number {
  if (!hw.isUnifiedMemory) {
    // 独立显卡每颗 GPU 预留 CUDA / TensorRT 上下文与驱动开销
    return 0.8;
  }
  // 边缘统一内存仅预留 Linux OS、容器、Python Worker 进程与 CMA 基础空间（不含本地 RingBuffer 帧槽位）
  return roundTo(Math.min(6.0, Math.max(2.0, hw.vramGB * 0.2)), 2);
}

interface SingleChipHybridSpec {
  perChipAiMaxStreams: number;
  perChipDecodeMaxStreams: number;
  perChipVramMaxStreams: number;
  perChipUsableGB: number;
  modelWorkspaceGB: number;
  hwPerStreamVramGBRaw: number;
  swPerStreamVramGBRaw: number;
  canHardwareDecode: boolean;
}

interface HybridAllocationResult {
  feasible: boolean;
  totalHwStreams: number;
  totalSwStreams: number;
}

/**
 * 校验单颗芯片承担 n 路视频时的 AI 算力、硬解引擎与混合显存/内存约束，
 * 返回该芯片在满足全部约束下可转为硬解的路数 hwStreams 与剩余软解路数 swStreams。
 */
function evaluateSingleChipHybridAllocation(
  n: number,
  spec: SingleChipHybridSpec,
): { feasible: boolean; hwStreams: number; swStreams: number } {
  if (n <= 0) {
    return { feasible: true, hwStreams: 0, swStreams: 0 };
  }
  if (n > spec.perChipAiMaxStreams) {
    return { feasible: false, hwStreams: 0, swStreams: 0 };
  }
  const memTolerance = Math.max(
    FLOAT_INT_ABS_EPSILON,
    spec.perChipUsableGB * FLOAT_INT_REL_EPSILON,
  );
  if (!spec.canHardwareDecode) {
    const swMem = spec.modelWorkspaceGB + n * spec.swPerStreamVramGBRaw;
    if (swMem > spec.perChipUsableGB + memTolerance) {
      return { feasible: false, hwStreams: 0, swStreams: 0 };
    }
    return { feasible: true, hwStreams: 0, swStreams: n };
  }

  if (spec.hwPerStreamVramGBRaw >= spec.swPerStreamVramGBRaw) {
    const baseSwMem = spec.modelWorkspaceGB + n * spec.swPerStreamVramGBRaw;
    if (baseSwMem > spec.perChipUsableGB + memTolerance) {
      return { feasible: false, hwStreams: 0, swStreams: 0 };
    }
    const remMem = Math.max(0, spec.perChipUsableGB - baseSwMem);
    const extraHwMem = spec.hwPerStreamVramGBRaw - spec.swPerStreamVramGBRaw;
    const hwStreams = Math.max(
      0,
      extraHwMem > FLOAT_INT_ABS_EPSILON
        ? Math.min(
            n,
            spec.perChipDecodeMaxStreams,
            floorCapacity(remMem / extraHwMem),
          )
        : Math.min(n, spec.perChipDecodeMaxStreams),
    );
    return { feasible: true, hwStreams, swStreams: n - hwStreams };
  }

  // 硬解单路显存小于软解缓冲（例如统一内存启用关键帧硬解表面折减）：优先分配硬解，剩余走软解并校验总内存
  const hwStreams = Math.max(
    0,
    Math.min(n, spec.perChipDecodeMaxStreams, spec.perChipVramMaxStreams),
  );
  const swStreams = n - hwStreams;
  const totalMem =
    spec.modelWorkspaceGB +
    hwStreams * spec.hwPerStreamVramGBRaw +
    swStreams * spec.swPerStreamVramGBRaw;
  if (totalMem > spec.perChipUsableGB + memTolerance) {
    return { feasible: false, hwStreams: 0, swStreams: 0 };
  }
  return { feasible: true, hwStreams, swStreams };
}

/**
 * 在给定卡数 cards 下，将 targetStreams 均匀拆分为每颗独立芯片的整数路数，
 * 逐芯片计算实际可转为硬解的路数与必须走 CPU 软解兜底的路数并汇总。
 */
function allocateHybridDecodeAcrossCards(
  cards: number,
  chipCount: number,
  targetStreams: number,
  spec: SingleChipHybridSpec,
): HybridAllocationResult {
  if (cards <= 0 || chipCount <= 0) {
    return { feasible: false, totalHwStreams: 0, totalSwStreams: 0 };
  }
  const totalChips = cards * chipCount;
  const baseStreams = Math.floor(targetStreams / totalChips);
  const remainderChips = targetStreams % totalChips;
  const lowChips = totalChips - remainderChips;

  let totalHwStreams = 0;
  let totalSwStreams = 0;

  if (remainderChips > 0) {
    const highAlloc = evaluateSingleChipHybridAllocation(baseStreams + 1, spec);
    if (!highAlloc.feasible) {
      return { feasible: false, totalHwStreams: 0, totalSwStreams: 0 };
    }
    totalHwStreams += highAlloc.hwStreams * remainderChips;
    totalSwStreams += highAlloc.swStreams * remainderChips;
  }

  if (lowChips > 0 && baseStreams > 0) {
    const lowAlloc = evaluateSingleChipHybridAllocation(baseStreams, spec);
    if (!lowAlloc.feasible) {
      return { feasible: false, totalHwStreams: 0, totalSwStreams: 0 };
    }
    totalHwStreams += lowAlloc.hwStreams * lowChips;
    totalSwStreams += lowAlloc.swStreams * lowChips;
  }

  return { feasible: true, totalHwStreams, totalSwStreams };
}

function pickBottleneck(
  candidates: Array<{ key: 'ai' | 'decode' | 'vram'; maxStreams: number; loadPercent: number }>,
): 'ai' | 'decode' | 'vram' {
  let chosen = candidates[0];
  for (let i = 1; i < candidates.length; i += 1) {
    const current = candidates[i];
    if (
      current.maxStreams < chosen.maxStreams ||
      (current.maxStreams === chosen.maxStreams && current.loadPercent > chosen.loadPercent)
    ) {
      chosen = current;
    }
  }
  return chosen.key;
}

export function evaluateHardware(
  hw: HardwareSpec,
  rawInput: Partial<CalculationInput> | CalculationInput,
): HardwareEvaluation {
  const input = normalizeCalculationInput(rawInput);
  const model = resolveModelPreset(input);

  // 先确定该硬件实际采用的解码方式（如 Jetson 默认 jetson_gst 不支持跳帧，回退全帧解码），
  // 再按实际生效解码方式校验帧供给上限，避免将回退全帧的后端误判为关键帧供给不足。
  const keyframeHardwareSupported =
    hw.decodeEngine.supportsKeyframeHardwareDecode ||
    input.keyframeDecodeBackendPolicy === 'skip_frame_capable';
  const applyKeyframeReduction =
    input.decodeMode === 'hardware_keyframe' && keyframeHardwareSupported;
  const keyframeFallbackToFullFrame =
    input.decodeMode === 'hardware_keyframe' && !keyframeHardwareSupported;
  const effectiveDecodeMode: DecodeMode = keyframeFallbackToFullFrame
    ? 'hardware_full'
    : input.decodeMode;
  const hwFrameSupplyConflict = detectFrameSupplyConflict(input, {
    effectiveDecodeMode,
  });

  const chipCount = hw.chipCount && hw.chipCount > 1 ? Math.floor(hw.chipCount) : 1;
  const isMultiChip = chipCount > 1;

  // ---------- 1. AI 推理维度（多芯片板卡逐颗独立取整后再汇总） ----------
  const aiUnit: 'TFLOPS' | 'TOPS' = input.precision === 'int8' ? 'TOPS' : 'TFLOPS';
  const effectiveComputeEfficiency =
    input.computeUtilization * input.batchEfficiency * (1 - input.postProcessOverhead);
  const frameGflops =
    model.gflopsAt640 * Math.pow(input.inputSize / 640, 2) * input.modelMultiplier;
  const aiPerStreamDemand = (frameGflops * input.inferFps) / 1000;
  const totalAiDemand = aiPerStreamDemand * input.targetStreams;

  const rawCompute = input.precision === 'int8' ? hw.int8Tops : hw.fp16Tflops;
  const perChipRawCompute = isMultiChip
    ? input.precision === 'int8'
      ? (hw.perChipSpec?.int8Tops ?? hw.int8Tops / chipCount)
      : (hw.perChipSpec?.fp16Tflops ?? hw.fp16Tflops / chipCount)
    : rawCompute;
  const precisionUnsupported = rawCompute <= 0 || perChipRawCompute <= 0;
  const availableCompute = precisionUnsupported ? 0 : rawCompute * effectiveComputeEfficiency;
  const perChipAvailableCompute = precisionUnsupported
    ? 0
    : perChipRawCompute * effectiveComputeEfficiency;
  const perChipAiMaxStreams =
    precisionUnsupported || aiPerStreamDemand <= 0
      ? 0
      : floorCapacity(perChipAvailableCompute / aiPerStreamDemand);
  const aiMaxStreams = perChipAiMaxStreams * chipCount;
  const aiCardsRequired =
    aiMaxStreams > 0 ? ceilIntegerDiv(input.targetStreams, aiMaxStreams) : null;
  const aiSingleCardLoadPercent =
    availableCompute > 0 ? roundTo((totalAiDemand / availableCompute) * 100, 1) : null;

  // ---------- 2. 视频解码维度（多芯片板卡逐颗独立取整后再汇总；按平台默认后端校验关键帧硬解能力） ----------
  const resolutionRatio = (input.width * input.height) / (1920 * 1080);
  const pixelRateRatio = resolutionRatio * (input.streamFps / 30);
  const fullFrameEquivPerStream = pixelRateRatio * input.decodeComplexity;
  const theoreticalKeyframeLoadFactor =
    input.decodeMode === 'hardware_keyframe'
      ? computeKeyframeLoadFactor(input.streamFps, input.inferFps, input.gopSeconds)
      : 1;
  const keyframeEquivPerStream = fullFrameEquivPerStream * theoreticalKeyframeLoadFactor;
  const effectiveKeyframeLoadFactor = applyKeyframeReduction ? theoreticalKeyframeLoadFactor : 1;
  const decodeEquivPerStream = applyKeyframeReduction
    ? keyframeEquivPerStream
    : fullFrameEquivPerStream;
  const totalDecodeEquivLoad = decodeEquivPerStream * input.targetStreams;

  const isHardwareDecodeMode = input.decodeMode !== 'cpu_software';
  const pipelineSpec = PROJECT_PIPELINE_CODEC_MATRIX[input.codec];
  const globalPipelineIngestSupported =
    pipelineSpec.probeSupported && pipelineSpec.workerSupported;
  const hwPipelineBackendSupported =
    typeof hw.pipelineCodecSupport?.[input.codec] === 'boolean'
      ? hw.pipelineCodecSupport[input.codec]
      : typeof hw.decodeEngine.pipelineCodecSupport?.[input.codec] === 'boolean'
        ? hw.decodeEngine.pipelineCodecSupport[input.codec]
        : pipelineSpec.backendSupport[hw.decodeEngine.defaultBackend];
  const pipelineCodecSupported = isHardwareDecodeMode
    ? globalPipelineIngestSupported && hwPipelineBackendSupported
    : globalPipelineIngestSupported && pipelineSpec.softwareDecodeSupported;
  const pipelineCodecUnsupported = !pipelineCodecSupported;
  const pipelineSupported = pipelineCodecSupported;

  const hwSupportsCodec = hw.codecSupport[input.codec] && hw.decodeCapacity1080p30[input.codec] > 0;
  const codecUnsupported = isHardwareDecodeMode && !hwSupportsCodec;
  const maxCodecResolution = hw.decodeMaxResolution?.[input.codec] ?? null;
  const resolutionUnsupported =
    isHardwareDecodeMode &&
    hwSupportsCodec &&
    (maxCodecResolution === null ||
      input.width > maxCodecResolution.maxWidth ||
      input.height > maxCodecResolution.maxHeight);
  const hwDecodeEligible = isHardwareDecodeMode && hwSupportsCodec && !resolutionUnsupported;
  const keyframeSoftwareFrameSupplyConflict =
    input.decodeMode === 'hardware_keyframe'
      ? detectFrameSupplyConflict(input, { effectiveDecodeMode: 'hardware_keyframe' })
      : null;
  const fallbackUsesKeyframeSoftwareDecode =
    hwDecodeEligible &&
    input.decodeMode === 'hardware_keyframe' &&
    keyframeSoftwareFrameSupplyConflict === null;

  const capacity1080p30 = hwSupportsCodec ? hw.decodeCapacity1080p30[input.codec] : 0;
  const perChipDecodeCapacity = !hwSupportsCodec
    ? 0
    : isMultiChip
      ? (hw.perChipSpec?.decodeCapacity1080p30[input.codec] ??
          hw.decodeCapacity1080p30[input.codec] / chipCount)
      : capacity1080p30;

  let perChipDecodeMaxStreams: number | null;
  let decodeMaxStreams: number | null;
  let decodeCardsRequired: number | null;
  let decodeSingleCardLoadPercent: number | null;
  let overflowStreamsOnSingleCard: number;
  let fallbackCpuCores: number;
  let fullFrameFallbackCpuCores: number;

  if (!isHardwareDecodeMode) {
    // 纯 CPU 软解：不占用 GPU 硬解资源，全部路数按全帧负载计入 CPU 核数
    perChipDecodeMaxStreams = null;
    decodeMaxStreams = null;
    decodeCardsRequired = null;
    decodeSingleCardLoadPercent = null;
    overflowStreamsOnSingleCard = input.targetStreams;
    fullFrameFallbackCpuCores = estimateSoftwareDecodeCpuCores(
      input.targetStreams,
      fullFrameEquivPerStream,
      input.codec,
    );
    fallbackCpuCores = fullFrameFallbackCpuCores;
  } else if (codecUnsupported || resolutionUnsupported) {
    // 硬件不支持该编码或单路分辨率超过硬解上限：禁止计算硬解并发，统一按全帧负载估算纯 CPU 软解核数
    perChipDecodeMaxStreams = 0;
    decodeMaxStreams = 0;
    decodeCardsRequired = null;
    decodeSingleCardLoadPercent = null;
    overflowStreamsOnSingleCard = input.targetStreams;
    fullFrameFallbackCpuCores = estimateSoftwareDecodeCpuCores(
      input.targetStreams,
      fullFrameEquivPerStream,
      input.codec,
    );
    fallbackCpuCores = fullFrameFallbackCpuCores;
  } else {
    perChipDecodeMaxStreams = floorCapacity(perChipDecodeCapacity / decodeEquivPerStream);
    decodeMaxStreams = perChipDecodeMaxStreams * chipCount;
    decodeCardsRequired =
      decodeMaxStreams > 0 ? ceilIntegerDiv(input.targetStreams, decodeMaxStreams) : null;
    decodeSingleCardLoadPercent =
      capacity1080p30 > 0 ? roundTo((totalDecodeEquivLoad / capacity1080p30) * 100, 1) : null;
    overflowStreamsOnSingleCard = Math.max(0, input.targetStreams - decodeMaxStreams);
    fullFrameFallbackCpuCores = estimateSoftwareDecodeCpuCores(
      overflowStreamsOnSingleCard,
      fullFrameEquivPerStream,
      input.codec,
    );
    fallbackCpuCores = fallbackUsesKeyframeSoftwareDecode
      ? estimateSoftwareDecodeCpuCores(
          overflowStreamsOnSingleCard,
          keyframeEquivPerStream,
          input.codec,
        )
      : fullFrameFallbackCpuCores;
  }

  // ---------- 3. 显存 / 统一内存维度（逐颗独立扣工作区；统一内存计入本地 RingBuffer） ----------
  const perChipTotalGB = isMultiChip
    ? (hw.perChipSpec?.vramGB ?? hw.vramGB / chipCount)
    : hw.vramGB;
  const perChipOsReserveGB = computeOsReserveGB(hw);
  const osReserveGB = roundTo(perChipOsReserveGB * chipCount, 2);
  const perChipUsableGB = Math.max(
    0,
    roundTo(perChipTotalGB * input.vramSafetyRatio - perChipOsReserveGB, 2),
  );
  const usableGB = roundTo(perChipUsableGB * chipCount, 2);

  const precisionVramFactor = input.precision === 'int8' ? 0.75 : 1.0;
  const inputSizeWorkspaceFactor = Math.max(0.75, Math.min(2.5, (input.inputSize / 640) * 0.5 + 0.5));
  const modelWorkspaceGB = roundTo(
    model.baseVramGB * input.modelMultiplier * precisionVramFactor * inputSizeWorkspaceFactor,
    2,
  );

  const keyframeSurfaceFactor = applyKeyframeReduction ? 0.55 : 1.0;
  const hwDecodeSurfacePerStreamGB = HW_DECODE_VRAM_1080P_GB * resolutionRatio * keyframeSurfaceFactor;
  const swDecodeSurfacePerStreamGB = hw.isUnifiedMemory
    ? UNIFIED_SW_DECODE_MEM_1080P_GB * resolutionRatio
    : 0;
  const activeDecodeSurfacePerStreamGB = hwDecodeEligible
    ? hwDecodeSurfacePerStreamGB
    : swDecodeSurfacePerStreamGB;

  const inferTensorPerStreamGB =
    model.perStreamTensorVramGB *
    input.modelMultiplier *
    Math.pow(input.inputSize / 640, 2) *
    precisionVramFactor;

  const shmBytesPerPixel = SHM_BYTES_PER_PIXEL[input.shmPixelFormat ?? 'nv12'];
  const ringBufferPerStreamGBRaw = hw.isUnifiedMemory
    ? (input.width * input.height * shmBytesPerPixel * input.ringBufferSlots * HOST_SHM_SAFETY_MARGIN) /
      BYTES_PER_GB
    : 0;
  const ringBufferPerStreamGB = roundTo(ringBufferPerStreamGBRaw, 3);

  const hwPerStreamVramGBRaw =
    hwDecodeSurfacePerStreamGB + inferTensorPerStreamGB + ringBufferPerStreamGBRaw;
  const swPerStreamVramGBRaw =
    swDecodeSurfacePerStreamGB + inferTensorPerStreamGB + ringBufferPerStreamGBRaw;
  const perStreamVramGBRaw =
    activeDecodeSurfacePerStreamGB + inferTensorPerStreamGB + ringBufferPerStreamGBRaw;
  const perStreamVramGB = roundTo(perStreamVramGBRaw, 3);

  const perChipRemainingVramGB = roundTo(perChipUsableGB - modelWorkspaceGB, 6);
  const modelFitsSingleChip = perChipRemainingVramGB > 0;
  const perChipVramMaxStreams =
    perChipRemainingVramGB <= 0 || perStreamVramGBRaw <= 0
      ? 0
      : floorCapacity(perChipRemainingVramGB / perStreamVramGBRaw);
  const vramMaxStreams = perChipVramMaxStreams * chipCount;
  const vramCardsRequired =
    vramMaxStreams > 0 ? ceilIntegerDiv(input.targetStreams, vramMaxStreams) : null;

  const activeChipsOnSingleCard = Math.min(chipCount, input.targetStreams);
  const singleCardPerChipPeakStreams = ceilIntegerDiv(input.targetStreams, chipCount);
  const totalRequiredVramGB = roundTo(
    activeChipsOnSingleCard * modelWorkspaceGB + perStreamVramGBRaw * input.targetStreams,
    2,
  );
  const vramSingleCardLoadPercent =
    perChipUsableGB > 0
      ? roundTo(
          ((modelWorkspaceGB + singleCardPerChipPeakStreams * perStreamVramGBRaw) /
            perChipUsableGB) *
            100,
          1,
        )
      : null;

  // ---------- 3.5 混合硬解+软解兜底逐芯片整数分配与最低卡数搜索 ----------
  const hybridSpec: SingleChipHybridSpec = {
    perChipAiMaxStreams,
    perChipDecodeMaxStreams: perChipDecodeMaxStreams ?? 0,
    perChipVramMaxStreams,
    perChipUsableGB,
    modelWorkspaceGB,
    hwPerStreamVramGBRaw,
    swPerStreamVramGBRaw,
    canHardwareDecode: hwDecodeEligible,
  };

  let theoreticalCanSingleCardWithCpuFallback = false;
  let minCardsWithoutDecodeBottleneck: number | null = null;
  let cpuFallbackStreamsAtMinCards = 0;
  let cpuFallbackCoresAtMinCards = 0;
  let fullFrameCpuFallbackCoresAtMinCards = 0;

  if (
    !hwFrameSupplyConflict &&
    !precisionUnsupported &&
    modelFitsSingleChip &&
    perChipAiMaxStreams > 0
  ) {
    const singleCardAlloc = allocateHybridDecodeAcrossCards(
      1,
      chipCount,
      input.targetStreams,
      hybridSpec,
    );

    if (
      hwDecodeEligible &&
      singleCardAlloc.feasible &&
      singleCardAlloc.totalSwStreams > 0
    ) {
      theoreticalCanSingleCardWithCpuFallback = true;
      overflowStreamsOnSingleCard = singleCardAlloc.totalSwStreams;
      fullFrameFallbackCpuCores = estimateSoftwareDecodeCpuCores(
        singleCardAlloc.totalSwStreams,
        fullFrameEquivPerStream,
        input.codec,
      );
      fallbackCpuCores = fallbackUsesKeyframeSoftwareDecode
        ? estimateSoftwareDecodeCpuCores(
            singleCardAlloc.totalSwStreams,
            keyframeEquivPerStream,
            input.codec,
          )
        : fullFrameFallbackCpuCores;
    }

    // 校验单颗芯片至少可承载 1 路后再二分搜索满足逐芯片约束的最小卡数
    const oneStreamPerChipCheck = evaluateSingleChipHybridAllocation(1, hybridSpec);
    if (oneStreamPerChipCheck.feasible) {
      if (singleCardAlloc.feasible) {
        minCardsWithoutDecodeBottleneck = 1;
        cpuFallbackStreamsAtMinCards = singleCardAlloc.totalSwStreams;
      } else {
        let low = 2;
        let high = Math.max(2, ceilIntegerDiv(input.targetStreams, chipCount));
        while (low < high) {
          const mid = Math.floor((low + high) / 2);
          const midAlloc = allocateHybridDecodeAcrossCards(
            mid,
            chipCount,
            input.targetStreams,
            hybridSpec,
          );
          if (midAlloc.feasible) {
            high = mid;
          } else {
            low = mid + 1;
          }
        }
        const minAlloc = allocateHybridDecodeAcrossCards(
          low,
          chipCount,
          input.targetStreams,
          hybridSpec,
        );
        if (minAlloc.feasible) {
          minCardsWithoutDecodeBottleneck = low;
          cpuFallbackStreamsAtMinCards = minAlloc.totalSwStreams;
        }
      }

      if (minCardsWithoutDecodeBottleneck !== null) {
        fullFrameCpuFallbackCoresAtMinCards = estimateSoftwareDecodeCpuCores(
          cpuFallbackStreamsAtMinCards,
          fullFrameEquivPerStream,
          input.codec,
        );
        cpuFallbackCoresAtMinCards = fallbackUsesKeyframeSoftwareDecode
          ? estimateSoftwareDecodeCpuCores(
              cpuFallbackStreamsAtMinCards,
              keyframeEquivPerStream,
              input.codec,
            )
          : fullFrameCpuFallbackCoresAtMinCards;
      }
    }
  }

  // 当项目视频链路未接入当前编码时，探测失败发生在软解兜底之前，无法在当前项目启动单卡软解兜底
  const canSingleCardWithCpuFallback = pipelineSupported && theoreticalCanSingleCardWithCpuFallback;

  // ---------- 4. 木桶短板综合判定（含硬件规格、帧率供给冲突与项目链路分层校验） ----------
  let hardwareSupported = false;
  let supported = false;
  let bottleneck: BottleneckType;
  let theoreticalBottleneck: 'ai' | 'decode' | 'vram' | null = null;
  let effectiveMaxStreams = 0;
  let theoreticalCards: number | null = null;
  let recommendedCards: number | null = null;

  if (precisionUnsupported) {
    bottleneck = 'unsupported_precision';
  } else if (codecUnsupported) {
    bottleneck = 'unsupported_codec';
  } else if (resolutionUnsupported) {
    bottleneck = 'unsupported_resolution';
  } else {
    const candidates: Array<{
      key: 'ai' | 'decode' | 'vram';
      maxStreams: number;
      loadPercent: number;
    }> = [
      {
        key: 'ai',
        maxStreams: aiMaxStreams,
        loadPercent: aiSingleCardLoadPercent ?? Number.POSITIVE_INFINITY,
      },
      {
        key: 'vram',
        maxStreams: vramMaxStreams,
        loadPercent: vramSingleCardLoadPercent ?? Number.POSITIVE_INFINITY,
      },
    ];
    if (decodeMaxStreams !== null) {
      candidates.push({
        key: 'decode',
        maxStreams: decodeMaxStreams,
        loadPercent: decodeSingleCardLoadPercent ?? Number.POSITIVE_INFINITY,
      });
    }

    theoreticalBottleneck = pickBottleneck(candidates);
    effectiveMaxStreams = Math.min(...candidates.map((item) => item.maxStreams));
    hardwareSupported = effectiveMaxStreams > 0;

    if (hardwareSupported) {
      theoreticalCards = ceilIntegerDiv(input.targetStreams, effectiveMaxStreams);
      if (hwFrameSupplyConflict) {
        // 保留理论单卡承载容量与理论卡数供参考，但因帧供给不足标记为不可部署并暂停推荐
        bottleneck = 'insufficient_frame_supply';
        supported = false;
        recommendedCards = null;
      } else if (!pipelineSupported) {
        // 芯片本身可理论承载，但当前项目视频链路尚未接入该编码：保留理论换算，排除出可部署推荐
        bottleneck = 'pipeline_unsupported_codec';
        supported = false;
        recommendedCards = null;
      } else {
        bottleneck = theoreticalBottleneck;
        supported = true;
        recommendedCards = theoreticalCards;
      }
    } else {
      bottleneck = theoreticalBottleneck;
    }
  }

  const theoreticalTotalTdpWatts =
    hardwareSupported && theoreticalCards !== null ? theoreticalCards * hw.tdpWatts : null;
  const theoreticalWattsPerStream =
    theoreticalTotalTdpWatts !== null
      ? roundTo(theoreticalTotalTdpWatts / input.targetStreams, 2)
      : null;
  const theoreticalHeadroomPercent =
    hardwareSupported && theoreticalCards !== null && effectiveMaxStreams > 0
      ? roundTo(
          ((theoreticalCards * effectiveMaxStreams - input.targetStreams) /
            (theoreticalCards * effectiveMaxStreams)) *
            100,
          1,
        )
      : null;

  // 按推荐卡数分摊后的单台/单卡峰值整数路数、负载率与功耗
  const perCardAssignedStreams =
    supported && recommendedCards ? ceilIntegerDiv(input.targetStreams, recommendedCards) : null;
  const perChipAssignedStreams =
    perCardAssignedStreams !== null ? ceilIntegerDiv(perCardAssignedStreams, chipCount) : null;
  const activeChipsPerCard =
    perCardAssignedStreams !== null ? Math.min(chipCount, perCardAssignedStreams) : null;

  const aiPerCardLoadPercent =
    perChipAssignedStreams !== null && perChipAvailableCompute > 0
      ? roundTo(((perChipAssignedStreams * aiPerStreamDemand) / perChipAvailableCompute) * 100, 1)
      : null;
  const decodePerCardLoadPercent =
    perChipAssignedStreams !== null && isHardwareDecodeMode && perChipDecodeCapacity > 0
      ? roundTo(((perChipAssignedStreams * decodeEquivPerStream) / perChipDecodeCapacity) * 100, 1)
      : null;
  const perCardRequiredGB =
    perCardAssignedStreams !== null && activeChipsPerCard !== null
      ? roundTo(
          activeChipsPerCard * modelWorkspaceGB + perCardAssignedStreams * perStreamVramGBRaw,
          2,
        )
      : null;
  const perCardShmGB =
    perCardAssignedStreams !== null
      ? roundTo(perCardAssignedStreams * ringBufferPerStreamGBRaw, 2)
      : null;
  const vramPerCardLoadPercent =
    perChipAssignedStreams !== null && perChipUsableGB > 0
      ? roundTo(
          ((modelWorkspaceGB + perChipAssignedStreams * perStreamVramGBRaw) / perChipUsableGB) *
            100,
          1,
        )
      : null;

  const requiredCpuCores =
    !isHardwareDecodeMode || codecUnsupported || resolutionUnsupported
      ? fullFrameFallbackCpuCores
      : 0;

  const totalTdpWatts =
    supported && recommendedCards !== null ? recommendedCards * hw.tdpWatts : null;
  const wattsPerStream =
    totalTdpWatts !== null ? roundTo(totalTdpWatts / input.targetStreams, 2) : null;
  const totalVramGB =
    supported && recommendedCards !== null ? recommendedCards * hw.vramGB : null;
  const headroomPercent =
    supported && recommendedCards !== null && effectiveMaxStreams > 0
      ? roundTo(
          ((recommendedCards * effectiveMaxStreams - input.targetStreams) /
            (recommendedCards * effectiveMaxStreams)) *
            100,
          1,
        )
      : null;

  return {
    hardware: hw,
    hardwareSupported,
    pipelineSupported,
    frameSupplyConflict: hwFrameSupplyConflict,
    supported,
    bottleneck,
    theoreticalBottleneck,
    effectiveMaxStreams,
    theoreticalCards,
    theoreticalTotalTdpWatts,
    theoreticalWattsPerStream,
    theoreticalHeadroomPercent,
    recommendedCards,
    totalTdpWatts,
    wattsPerStream,
    totalVramGB,
    headroomPercent,
    ai: {
      unit: aiUnit,
      rawCompute,
      availableCompute: roundTo(availableCompute, 2),
      frameGflops: roundTo(frameGflops, 2),
      perStreamDemand: roundTo(aiPerStreamDemand, 4),
      totalDemand: roundTo(totalAiDemand, 3),
      maxStreams: aiMaxStreams,
      cardsRequired: aiCardsRequired,
      singleCardLoadPercent: aiSingleCardLoadPercent,
      perCardLoadPercent: aiPerCardLoadPercent,
      precisionUnsupported,
    },
    decode: {
      mode: input.decodeMode,
      codec: input.codec,
      codecUnsupported,
      pipelineCodecSupported,
      pipelineCodecUnsupported,
      maxCodecResolution,
      resolutionUnsupported,
      defaultBackend: hw.decodeEngine.defaultBackend,
      keyframeHardwareSupported,
      keyframeFallbackToFullFrame,
      fallbackUsesKeyframeSoftwareDecode,
      effectiveKeyframeLoadFactor: roundTo(effectiveKeyframeLoadFactor, 4),
      capacity1080p30,
      equivLoadPerStream: roundTo(decodeEquivPerStream, 3),
      totalEquivLoad: roundTo(totalDecodeEquivLoad, 2),
      maxStreams: decodeMaxStreams,
      cardsRequired: decodeCardsRequired,
      singleCardLoadPercent: decodeSingleCardLoadPercent,
      perCardLoadPercent: decodePerCardLoadPercent,
      overflowStreamsOnSingleCard,
      fallbackCpuCores,
      fullFrameFallbackCpuCores,
      requiredCpuCores,
      theoreticalCanSingleCardWithCpuFallback,
      canSingleCardWithCpuFallback,
      minCardsWithoutDecodeBottleneck,
      cpuFallbackStreamsAtMinCards,
      cpuFallbackCoresAtMinCards,
      fullFrameCpuFallbackCoresAtMinCards,
    },
    vram: {
      totalGB: hw.vramGB,
      isUnifiedMemory: hw.isUnifiedMemory,
      chipCount,
      perChipTotalGB,
      perChipUsableGB,
      modelFitsSingleChip,
      osReserveGB,
      usableGB,
      modelWorkspaceGB,
      ringBufferPerStreamGB,
      perStreamGB: perStreamVramGB,
      totalRequiredGB: totalRequiredVramGB,
      maxStreams: vramMaxStreams,
      cardsRequired: vramCardsRequired,
      singleCardLoadPercent: vramSingleCardLoadPercent,
      perCardLoadPercent: vramPerCardLoadPercent,
      perCardAssignedStreams,
      perCardRequiredGB,
      perCardShmGB,
    },
  };
}

function compareEvaluations(a: HardwareEvaluation, b: HardwareEvaluation): number {
  if (a.supported !== b.supported) return a.supported ? -1 : 1;
  if (a.supported && b.supported) {
    const cardsDiff = (a.recommendedCards ?? Infinity) - (b.recommendedCards ?? Infinity);
    if (cardsDiff !== 0) return cardsDiff;
    const tdpDiff = (a.totalTdpWatts ?? Infinity) - (b.totalTdpWatts ?? Infinity);
    if (tdpDiff !== 0) return tdpDiff;
    return b.effectiveMaxStreams - a.effectiveMaxStreams;
  }
  if (a.hardwareSupported !== b.hardwareSupported) {
    return a.hardwareSupported ? -1 : 1;
  }
  if (a.hardwareSupported && b.hardwareSupported) {
    const cardsDiff = (a.theoreticalCards ?? Infinity) - (b.theoreticalCards ?? Infinity);
    if (cardsDiff !== 0) return cardsDiff;
    const tdpDiff =
      (a.theoreticalTotalTdpWatts ?? Infinity) - (b.theoreticalTotalTdpWatts ?? Infinity);
    if (tdpDiff !== 0) return tdpDiff;
    const capDiff = b.effectiveMaxStreams - a.effectiveMaxStreams;
    if (capDiff !== 0) return capDiff;
  }
  return b.hardware.fp16Tflops - a.hardware.fp16Tflops;
}

function buildRecommendations(
  evaluations: readonly HardwareEvaluation[],
  targetStreams: number,
): CalculationRecommendations {
  const eligible = evaluations.filter(
    (item) => item.supported && item.recommendedCards !== null && item.totalTdpWatts !== null,
  );
  if (eligible.length === 0) {
    return {
      balanced: null,
      powerEfficient: null,
      highDensity: null,
    };
  }

  // 1. 高能效低功耗：总 TDP 最低优先，其次卡数最少、单卡承载更高
  const powerEfficientEval = [...eligible].sort((a, b) => {
    const tdpDiff = (a.totalTdpWatts as number) - (b.totalTdpWatts as number);
    if (tdpDiff !== 0) return tdpDiff;
    const cardsDiff = (a.recommendedCards as number) - (b.recommendedCards as number);
    if (cardsDiff !== 0) return cardsDiff;
    return b.effectiveMaxStreams - a.effectiveMaxStreams;
  })[0];

  // 2. 高密最少卡数：推荐卡数最少优先，其次单卡能力最强、总功耗更低
  const highDensityEval = [...eligible].sort((a, b) => {
    const cardsDiff = (a.recommendedCards as number) - (b.recommendedCards as number);
    if (cardsDiff !== 0) return cardsDiff;
    const capDiff = b.effectiveMaxStreams - a.effectiveMaxStreams;
    if (capDiff !== 0) return capDiff;
    return (a.totalTdpWatts as number) - (b.totalTdpWatts as number);
  })[0];

  // 3. 综合均衡首选：在卡数、总功耗与合理利用率区间（50%~85%）之间取加权最优，避免过度超配或堆卡过多
  const minCards = Math.min(...eligible.map((item) => item.recommendedCards as number));
  const minTdp = Math.min(...eligible.map((item) => item.totalTdpWatts as number));

  const balancedEval = [...eligible].sort((a, b) => {
    const score = (item: HardwareEvaluation): number => {
      const cardsRatio = (item.recommendedCards as number) / Math.max(1, minCards);
      const tdpRatio = (item.totalTdpWatts as number) / Math.max(1, minTdp);
      const utilization = targetStreams / ((item.recommendedCards as number) * item.effectiveMaxStreams);
      // 理想负载落在 0.55 ~ 0.85 区间；过度冗余（如小需求配超大卡）或紧贴 99% 边界轻微加罚
      const utilizationPenalty =
        utilization < 0.55 ? (0.55 - utilization) * 1.4 : utilization > 0.92 ? (utilization - 0.92) * 1.2 : 0;
      const singleCardBonus = item.recommendedCards === 1 ? -0.15 : 0;
      return 0.48 * cardsRatio + 0.37 * tdpRatio + 0.25 * utilizationPenalty + singleCardBonus;
    };
    const diff = score(a) - score(b);
    if (Math.abs(diff) > 1e-6) return diff;
    return compareEvaluations(a, b);
  })[0];

  return {
    balanced: {
      tier: 'balanced',
      evaluation: balancedEval,
      reason: `需 ${balancedEval.recommendedCards} 卡（单卡承载 ${balancedEval.effectiveMaxStreams} 路），总功耗 ${balancedEval.totalTdpWatts}W，卡数、功耗与冗余余量综合最均衡。`,
      reasonEn: `Requires ${balancedEval.recommendedCards} card(s) (${balancedEval.effectiveMaxStreams} streams/card) at ${balancedEval.totalTdpWatts}W total TDP, offering the best balance of card count, power, and headroom.`,
    },
    powerEfficient: {
      tier: 'powerEfficient',
      evaluation: powerEfficientEval,
      reason: `总功耗仅 ${powerEfficientEval.totalTdpWatts}W（约 ${powerEfficientEval.wattsPerStream} W/路），需 ${powerEfficientEval.recommendedCards} 卡，适合长期 7×24 运行控制电费与散热成本。`,
      reasonEn: `Lowest total power at ${powerEfficientEval.totalTdpWatts}W (${powerEfficientEval.wattsPerStream} W/stream) with ${powerEfficientEval.recommendedCards} card(s), ideal for 24/7 power-constrained sites.`,
    },
    highDensity: {
      tier: 'highDensity',
      evaluation: highDensityEval,
      reason: `仅需 ${highDensityEval.recommendedCards} 卡（单卡最高可承载 ${highDensityEval.effectiveMaxStreams} 路），最大限度节省服务器 PCIe 槽位与机柜空间。`,
      reasonEn: `Minimum card count of ${highDensityEval.recommendedCards} (up to ${highDensityEval.effectiveMaxStreams} streams/card), saving PCIe slots and rack density.`,
    },
  };
}

function buildFormulaBreakdown(
  input: CalculationInput,
  model: ModelPreset,
  summary: CalculationSummary,
): FormulaStep[] {
  const aiUnit = summary.aiUnit;
  const shm = summary.hostSharedMemory;
  const codecUpper = input.codec.toUpperCase();
  const totalHardwareCount = summary.supportedCount + summary.unsupportedCount;
  const pipelineBlocked = !summary.pipelineCompatibility.supported;
  const pipelineDecodeNoteZh = pipelineBlocked
    ? `【分层提示】当前项目视频链路尚未接入 ${codecUpper}（app/core/video_probe.py 探测、app/decoder_worker.py 与各平台解码后端均未支持，且探测失败发生在软解兜底之前）；以下硬解容量与软解核数仅保留作芯片能力理论换算参考。`
    : `【分层提示】芯片硬解容量与当前项目视频链路（video_probe.py / decoder_worker.py / 平台解码后端）兼容性分层校验，当前 ${codecUpper} 链路已贯通。`;
  const pipelineDecodeNoteEn = pipelineBlocked
    ? `[Layered Note] ${codecUpper} is not yet integrated in the current project video pipeline (unsupported by app/core/video_probe.py, app/decoder_worker.py, and platform decode backends, failing before CPU fallback); hardware decode capacity and CPU fallback estimates are retained for theoretical hardware sizing only.`
    : `[Layered Note] Physical chip decode specs and current project video pipeline compatibility (video_probe.py / decoder_worker.py / platform backends) are evaluated separately; ${codecUpper} is fully integrated.`;

  const isSkipFramePolicy = input.keyframeDecodeBackendPolicy === 'skip_frame_capable';

  const decodeFormula =
    input.decodeMode === 'cpu_software'
      ? '单路等效 1080p30 = (W×H / 1920×1080) × (源FPS / 30) × 复杂度；全量走 CPU 软解'
      : input.decodeMode === 'hardware_keyframe'
        ? isSkipFramePolicy
          ? '单路等效 1080p30 = 全帧等效 × 关键帧折算系数(GOP, 源FPS)（硬解前跳帧后端）'
          : '默认 CUVID / Jetson 按全帧等效 = (W×H / 1920×1080) × (源FPS / 30) × 复杂度；仅 rk_mpp 与溢出关键帧软解乘关键帧折算系数'
        : '单路等效 1080p30 = (W×H / 1920×1080) × (源FPS / 30) × 复杂度';

  const decodeFormulaEn =
    input.decodeMode === 'cpu_software'
      ? 'Per-stream 1080p30 equiv = (W×H / 1920×1080) × (Stream FPS / 30) × Complexity; full CPU software decode'
      : input.decodeMode === 'hardware_keyframe'
        ? isSkipFramePolicy
          ? 'Per-stream 1080p30 equiv = Full-frame equiv × Keyframe load factor(GOP, Stream FPS) (pre-decode skip-frame backend)'
          : 'Default CUVID / Jetson uses full-frame equiv = (W×H / 1920×1080) × (Stream FPS / 30) × Complexity; only rk_mpp & keyframe CPU fallback multiply by keyframe load factor'
        : 'Per-stream 1080p30 equiv = (W×H / 1920×1080) × (Stream FPS / 30) × Complexity';

  const decodeSubstitution =
    input.decodeMode === 'hardware_keyframe'
      ? isSkipFramePolicy
        ? `${summary.fullFrameEquivPerStream.toFixed(3)} × ${summary.keyframeLoadFactor.toFixed(3)} × ${input.targetStreams} 路`
        : `全帧 ${summary.resolutionRatio.toFixed(2)} × (${input.streamFps}/30) × ${input.decodeComplexity.toFixed(2)} × ${input.targetStreams} 路（rk_mpp / 关键帧软解折减后：${summary.fullFrameEquivPerStream.toFixed(3)} × ${summary.keyframeLoadFactor.toFixed(3)} × ${input.targetStreams} = ${(summary.skipFrameTotalDecodeEquiv1080p30 ?? 0).toFixed(1)}）`
      : `${summary.resolutionRatio.toFixed(2)} × (${input.streamFps}/30) × ${input.decodeComplexity.toFixed(2)} × ${input.targetStreams} 路`;

  const decodeSubstitutionEn =
    input.decodeMode === 'hardware_keyframe'
      ? isSkipFramePolicy
        ? `${summary.fullFrameEquivPerStream.toFixed(3)} × ${summary.keyframeLoadFactor.toFixed(3)} × ${input.targetStreams} streams`
        : `Full-frame ${summary.resolutionRatio.toFixed(2)} × (${input.streamFps}/30) × ${input.decodeComplexity.toFixed(2)} × ${input.targetStreams} streams (rk_mpp / keyframe SW reduced: ${summary.fullFrameEquivPerStream.toFixed(3)} × ${summary.keyframeLoadFactor.toFixed(3)} × ${input.targetStreams} = ${(summary.skipFrameTotalDecodeEquiv1080p30 ?? 0).toFixed(1)})`
      : `${summary.resolutionRatio.toFixed(2)} × (${input.streamFps}/30) × ${input.decodeComplexity.toFixed(2)} × ${input.targetStreams} streams`;

  const bottleneckSubstitution = summary.frameSupplyConflict
    ? `全部适用后端触发帧供给冲突：请求 ${input.inferFps} FPS > 上限 ${summary.frameSupplyConflict.maxAvailableFps} FPS，暂停可行推荐`
    : pipelineBlocked
      ? `项目视频链路尚未接入 ${codecUpper}：芯片理论可承载 ${summary.pipelineCompatibility.theoreticalHardwareCount} / ${totalHardwareCount} 款（保留理论换算，已排除出可部署推荐）`
      : summary.partialFrameSupplyConflict
        ? `部分后端触发关键帧供给冲突（${summary.frameSupplyConflictCount} 款：请求 ${input.inferFps} FPS > 关键帧上限 ${summary.partialFrameSupplyConflict.maxAvailableFps} FPS）；默认全帧解码后端按源帧率上限 ${input.streamFps} FPS 校验，目标 ${input.targetStreams} 路`
        : `目标 ${input.targetStreams} 路；纯 CPU 软解模式下硬解不限制 GPU 卡数`;

  const bottleneckSubstitutionEn = summary.frameSupplyConflict
    ? `All applicable backends hit a frame supply conflict: requested ${input.inferFps} FPS > limit ${summary.frameSupplyConflict.maxAvailableFps} FPS; recommendations paused`
    : pipelineBlocked
      ? `${codecUpper} is not yet integrated in the project video pipeline: ${summary.pipelineCompatibility.theoreticalHardwareCount} / ${totalHardwareCount} models theoretically capable (sizing retained, excluded from deployable recommendations)`
      : summary.partialFrameSupplyConflict
        ? `Partial backend keyframe supply conflict (${summary.frameSupplyConflictCount} model(s): requested ${input.inferFps} FPS > keyframe limit ${summary.partialFrameSupplyConflict.maxAvailableFps} FPS); default full-frame backends validate against ${input.streamFps} FPS source rate for ${input.targetStreams} streams`
        : `Target ${input.targetStreams} streams; hardware decode does not constrain GPU count in pure CPU software decode mode`;

  const bottleneckResult = pipelineBlocked
    ? `0 / ${totalHardwareCount} 可部署（理论 ${summary.pipelineCompatibility.theoreticalHardwareCount} 款）`
    : `${summary.supportedCount} / ${totalHardwareCount} 款可用`;

  const bottleneckResultEn = pipelineBlocked
    ? `0 / ${totalHardwareCount} deployable (${summary.pipelineCompatibility.theoreticalHardwareCount} theoretical)`
    : `${summary.supportedCount} / ${totalHardwareCount} deployable`;

  const bottleneckNote = pipelineBlocked
    ? `已将芯片物理能力与当前项目链路分层：芯片理论单卡承载、理论卡数、理论功耗与软解核数完整保留，但因当前项目 video_probe.py / decoder_worker.py / 解码后端均未接入 ${codecUpper}，所有方案均标记为不可接入并排除出可部署推荐。`
    : summary.partialFrameSupplyConflict
      ? `帧供给按各硬件实际生效的解码方式分别校验：支持硬解前关键帧跳帧的后端（默认仅 rk_mpp，共 ${summary.frameSupplyConflictCount} 款）受关键帧率 ${summary.partialFrameSupplyConflict.maxAvailableFps} FPS 上限约束标记为不可部署；按全帧硬解核算的默认后端（NVIDIA ffmpeg_nvdec (CUVID) 与 Jetson jetson_gst）按源帧率上限 ${input.streamFps} FPS 校验，仍可正常参与推荐。`
      : '任一维度不满足（如单颗显存装不下模型、缺少编码格式硬解、单路分辨率超出硬解最大宽高上限、推理频率超出该后端实际有效帧供给上限，或当前项目视频链路未接入该编码）时标记为不可部署并说明精确原因。';

  const bottleneckNoteEn = pipelineBlocked
    ? `Physical chip sizing and current project pipeline compatibility are layered: theoretical per-card capacity, card counts, power, and CPU fallback remain visible, while all entries are excluded from deployable recommendations because ${codecUpper} is not yet supported in video_probe.py / decoder_worker.py / decode backends.`
    : summary.partialFrameSupplyConflict
      ? `Frame supply is checked per hardware backend's effective decode mode: pre-decode skip-frame backends (default rk_mpp only, ${summary.frameSupplyConflictCount} model(s)) are capped at ${summary.partialFrameSupplyConflict.maxAvailableFps} keyframe FPS and excluded, while default full-frame backends (NVIDIA ffmpeg_nvdec (CUVID) and Jetson jetson_gst) validate against the ${input.streamFps} FPS source rate and remain eligible for recommendations.`
      : 'Hardware failing per-chip model residency, codec support, per-codec max hardware decode resolution, per-backend effective frame supply checks, or project video pipeline codec support is flagged as non-deployable with the exact blocker.';

  return [
    {
      id: 'ai_demand',
      title: '步骤 1：AI 推理算力需求（Dense 稠密口径）',
      titleEn: 'Step 1: AI Inference Demand (Dense Basis)',
      formula: '单路需求 = [基线 GFLOPs × (输入尺寸 / 640)² × 模型倍率 × 推理 FPS] / 1000',
      formulaEn:
        'Per-stream demand = [Baseline GFLOPs × (Input Size / 640)² × Model Multiplier × Infer FPS] / 1000',
      substitution: `[${model.gflopsAt640} × (${input.inputSize}/640)² × ${input.modelMultiplier} × ${input.inferFps}] / 1000 × ${input.targetStreams} 路`,
      substitutionEn: `[${model.gflopsAt640} × (${input.inputSize}/640)² × ${input.modelMultiplier} × ${input.inferFps}] / 1000 × ${input.targetStreams} streams`,
      result: `${summary.totalAiDemand.toFixed(2)}`,
      resultEn: `${summary.totalAiDemand.toFixed(2)}`,
      unit: aiUnit,
      unitEn: aiUnit,
      note: `单帧有效算力 ${summary.frameGflops.toFixed(2)} GFLOPs，单路需求 ${summary.aiPerStreamDemand.toFixed(4)} ${aiUnit}。`,
      noteEn: `Effective frame compute is ${summary.frameGflops.toFixed(2)} GFLOPs (${summary.aiPerStreamDemand.toFixed(4)} ${aiUnit}/stream).`,
    },
    {
      id: 'compute_efficiency',
      title: '步骤 2：单卡有效算力折算系数',
      titleEn: 'Step 2: Effective Compute Efficiency',
      formula: '有效系数 = 算力利用率 × Batch 并行效率 × (1 - 后处理开销)',
      formulaEn:
        'Effective factor = Compute Utilization × Batch Efficiency × (1 - Post-Process Overhead)',
      substitution: `${Math.round(input.computeUtilization * 100)}% × ${Math.round(input.batchEfficiency * 100)}% × (1 - ${Math.round(input.postProcessOverhead * 100)}%)`,
      substitutionEn: `${Math.round(input.computeUtilization * 100)}% × ${Math.round(input.batchEfficiency * 100)}% × (1 - ${Math.round(input.postProcessOverhead * 100)}%)`,
      result: `${(summary.effectiveComputeEfficiency * 100).toFixed(1)}%`,
      resultEn: `${(summary.effectiveComputeEfficiency * 100).toFixed(1)}%`,
      unit: '',
      unitEn: '',
      note: `单卡可用 AI 算力 = 硬件 Dense ${input.precision.toUpperCase()} 峰值 × ${(summary.effectiveComputeEfficiency * 100).toFixed(1)}%。`,
      noteEn: `Usable per-card compute = Hardware Dense ${input.precision.toUpperCase()} peak × ${(summary.effectiveComputeEfficiency * 100).toFixed(1)}%.`,
    },
    {
      id: 'decode_load',
      title: '步骤 3：独立视频解码负载与 CPU 兜底',
      titleEn: 'Step 3: Video Decode Load & CPU Fallback',
      formula: decodeFormula,
      formulaEn: decodeFormulaEn,
      substitution: decodeSubstitution,
      substitutionEn: decodeSubstitutionEn,
      result: `${summary.totalDecodeEquiv1080p30.toFixed(1)}`,
      resultEn: `${summary.totalDecodeEquiv1080p30.toFixed(1)}`,
      unit: '等效 1080p30',
      unitEn: '1080p30 equiv',
      note:
        isSkipFramePolicy
          ? `硬解通道独立于 AI 算力核算，且先校验单路分辨率是否满足各架构及编码格式的最大硬解宽高上限（如 Ada/Ampere/Hopper/Turing H.264 上限 4096×4096，Blackwell 8192×8192，RK3588 H.264/H.265 7680×4320）；当前已显式指定支持硬解前跳帧的解码后端策略，所有兼容平台在仅关键帧模式下均应用负载与 0.55× 硬解表面折减。按每等效路 ${CPU_CORES_PER_1080P30_DECODE[input.codec]} 核核算：全量纯 CPU 全帧软解约需 ${summary.softwareDecodeTotalCpuCores} 核${summary.keyframeSoftwareDecodeTotalCpuCores !== null ? `（若混合兜底采用宿主机 ffmpeg_sw 仅关键帧软解，全量参考约 ${summary.keyframeSoftwareDecodeTotalCpuCores} 核；格式或分辨率不兼容时改走纯 CPU 软解统一按全帧 ${summary.softwareDecodeTotalCpuCores} 核预算）` : ''}。${pipelineDecodeNoteZh}`
          : `硬解通道独立于 AI 算力核算，且先校验单路分辨率是否满足各架构及编码格式的最大硬解宽高上限（如 Ada/Ampere/Hopper/Turing H.264 上限 4096×4096，Blackwell 8192×8192，Jetson Orin Nano 4096×4096，RK3588 H.264/H.265 7680×4320）；仅关键帧模式下默认后端仅 rk_mpp 支持硬解前跳过非关键帧并应用负载与 0.55× 硬解表面折减，NVIDIA 默认 ffmpeg_nvdec（CUVID，app/core/decoder/nv.py）与 Jetson 默认 jetson_gst（nvv4l2decoder）均按全帧硬解负载与完整硬解表面显存核算（仅保留低频关键帧抽帧对 AI 推理算力的折减；溢出至宿主机 ffmpeg_sw 软解且无关键帧供给冲突时可按 -skip_frame nokey 折减软解核数）。按每等效路 ${CPU_CORES_PER_1080P30_DECODE[input.codec]} 核核算：全量纯 CPU 全帧软解约需 ${summary.softwareDecodeTotalCpuCores} 核${summary.keyframeSoftwareDecodeTotalCpuCores !== null ? `（宿主机 ffmpeg_sw 溢出关键帧软解全量参考约 ${summary.keyframeSoftwareDecodeTotalCpuCores} 核；格式或分辨率不兼容时改走纯 CPU 软解统一按全帧 ${summary.softwareDecodeTotalCpuCores} 核预算）` : ''}。${pipelineDecodeNoteZh}`,
      noteEn:
        isSkipFramePolicy
          ? `Hardware decode is modeled separately from AI compute after validating single-stream dimensions against each architecture's per-codec max resolution (e.g., 4096×4096 for H.264 on Turing/Ampere/Hopper/Ada vs 8192×8192 on Blackwell, and 7680×4320 on RK3588 H.264/H.265); pre-decode skip-frame backend override is active, applying load and 0.55x surface reduction across compatible platforms in keyframe mode. At ${CPU_CORES_PER_1080P30_DECODE[input.codec]} core/1080p30, full-frame pure CPU software decode requires ${summary.softwareDecodeTotalCpuCores} cores${summary.keyframeSoftwareDecodeTotalCpuCores !== null ? ` (host ffmpeg_sw keyframe-only software decode reference: ${summary.keyframeSoftwareDecodeTotalCpuCores} cores; codec- or resolution-incompatible cards always budget full-frame ${summary.softwareDecodeTotalCpuCores} cores)` : ''}. ${pipelineDecodeNoteEn}`
          : `Hardware decode is modeled separately from AI compute after validating single-stream dimensions against each architecture's per-codec max resolution (e.g., 4096×4096 for H.264 on Turing/Ampere/Hopper/Ada vs 8192×8192 on Blackwell, 4096×4096 on Orin Nano, and 7680×4320 on RK3588 H.264/H.265); under default platform backends in keyframe mode, only rk_mpp skips non-keyframes prior to hardware decode (applying load and 0.55x surface reduction), whereas default NVIDIA ffmpeg_nvdec (CUVID in app/core/decoder/nv.py) and Jetson jetson_gst (nvv4l2decoder) are budgeted at full-frame decode load and full surface memory while retaining AI inference FPS reduction (overflow to host ffmpeg_sw software decode still applies -skip_frame nokey when keyframe supply is sufficient). At ${CPU_CORES_PER_1080P30_DECODE[input.codec]} core/1080p30, full-frame pure CPU software decode requires ${summary.softwareDecodeTotalCpuCores} cores${summary.keyframeSoftwareDecodeTotalCpuCores !== null ? ` (host ffmpeg_sw keyframe-only fallback reference: ${summary.keyframeSoftwareDecodeTotalCpuCores} cores; codec- or resolution-incompatible cards always budget full-frame ${summary.softwareDecodeTotalCpuCores} cores)` : ''}. ${pipelineDecodeNoteEn}`,
    },
    {
      id: 'vram_budget',
      title: '步骤 4：显存 / 统一内存预算模型',
      titleEn: 'Step 4: VRAM / Unified Memory Budget',
      formula: '单颗可用 = 单颗总容量 × 安全系数 - 基础预留；单颗路数 = ⌊(单颗可用 - 模型工作区) / 单路综合开销⌋',
      formulaEn:
        'Per-chip usable = Per-chip total × Safety Ratio - Reserve; Per-chip max streams = ⌊(Per-chip usable - Model Workspace) / Per-stream memory⌋',
      substitution: `安全上限 ${Math.round(input.vramSafetyRatio * 100)}%，独立 GPU 单颗预留 0.8GB（多芯卡逐颗独立核算）；统一内存基础预留 2~6GB 并计入本地 RingBuffer（${shm.pixelFormat.toUpperCase()} 单路 ${shm.perStreamRecommendedGB.toFixed(3)} GiB）`,
      substitutionEn: `Safety ratio ${Math.round(input.vramSafetyRatio * 100)}%, discrete GPU reserve 0.8GB/chip (evaluated per chip on multi-GPU boards); unified memory reserves 2–6GB + local RingBuffer (${shm.pixelFormat.toUpperCase()} ${shm.perStreamRecommendedGB.toFixed(3)} GiB/stream)`,
      result: `${model.baseVramGB} GB 基线`,
      resultEn: `${model.baseVramGB} GB base`,
      unit: '',
      unitEn: '',
      note: '多芯片板卡（如 A16 4×16GB）先逐颗扣除完整模型工作区并取整再汇总；边缘统一内存设备（Jetson Orin / RK3588）的本地 RingBuffer 直接计入单路内存预算。',
      noteEn: 'Multi-chip cards (e.g. A16 4×16GB) subtract the full model workspace per chip before totaling; unified-memory edge boards include local RingBuffer directly in per-stream memory.',
    },
    {
      id: 'bottleneck_rule',
      title: '步骤 5：三维度木桶短板、帧供给与链路兼容性校验',
      titleEn: 'Step 5: Three-Dimension Bottleneck, Frame Supply & Pipeline Check',
      formula: '单卡承载 = 芯片数 × min(单颗 AI, 单颗硬解, 单颗显存)；理论卡数 = ⌈目标路数 / 单卡承载⌉；可部署需同时通过链路校验',
      formulaEn:
        'Per-card capacity = Chips × min(Per-chip AI, Per-chip Decode, Per-chip VRAM); Theoretical cards = ⌈Target Streams / Per-card capacity⌉; Deployable also requires per-backend frame supply & pipeline checks',
      substitution: bottleneckSubstitution,
      substitutionEn: bottleneckSubstitutionEn,
      result: bottleneckResult,
      resultEn: bottleneckResultEn,
      unit: '',
      unitEn: '',
      note: bottleneckNote,
      noteEn: bottleneckNoteEn,
    },
    {
      id: 'host_shm',
      title: '步骤 6：RingBuffer 共享内存预算（NV12 / BGR24）',
      titleEn: 'Step 6: RingBuffer Shared Memory Budget (NV12 / BGR24)',
      formula: `建议 /dev/shm = 宽 × 高 × ${shm.bytesPerPixel}(${shm.pixelFormat.toUpperCase()}) × 缓存槽位数 × 目标路数 × 1.25 安全余量`,
      formulaEn: `Recommended /dev/shm = W × H × ${shm.bytesPerPixel}(${shm.pixelFormat.toUpperCase()}) × RingBuffer Slots × Target Streams × 1.25 safety margin`,
      substitution: `${shm.width} × ${shm.height} × ${shm.bytesPerPixel} × ${shm.ringBufferSlots} 槽 × ${shm.targetStreams} 路 × ${shm.safetyMarginRatio}`,
      substitutionEn: `${shm.width} × ${shm.height} × ${shm.bytesPerPixel} × ${shm.ringBufferSlots} slots × ${shm.targetStreams} streams × ${shm.safetyMarginRatio}`,
      result: `${shm.recommendedGB.toFixed(2)} GiB`,
      resultEn: `${shm.recommendedGB.toFixed(2)} GiB`,
      unit: `(${shm.pixelFormat.toUpperCase()} · ${shm.recommendedMB.toFixed(0)} MiB)`,
      unitEn: `(${shm.pixelFormat.toUpperCase()} · ${shm.recommendedMB.toFixed(0)} MiB)`,
      note: `当前 ${shm.pixelFormat.toUpperCase()} 单路原始帧 ${shm.perStreamRawGB.toFixed(3)} GiB（含 1.25 余量 ${shm.perStreamRecommendedGB.toFixed(3)} GiB）；对照：NV12 全局 ${shm.nv12RecommendedGB.toFixed(2)} GiB / BGR24 全局 ${shm.bgr24RecommendedGB.toFixed(2)} GiB。独立显卡单列宿主机预算，统一内存边缘设备已直接计入设备内存。`,
      noteEn: `Active ${shm.pixelFormat.toUpperCase()} uses ${shm.perStreamRawGB.toFixed(3)} GiB raw (${shm.perStreamRecommendedGB.toFixed(3)} GiB w/ 1.25x margin) per stream; totals: NV12 ${shm.nv12RecommendedGB.toFixed(2)} GiB / BGR24 ${shm.bgr24RecommendedGB.toFixed(2)} GiB. Discrete GPUs budget this on host /dev/shm while unified-memory edge boards include it in device memory.`,
    },
  ];
}

export function calculateGpuRequirements(
  rawInput?: Partial<CalculationInput>,
  catalog: readonly HardwareSpec[] = HARDWARE_CATALOG,
): CalculationResult {
  const normalizedInput = normalizeCalculationInput(rawInput);
  const model = resolveModelPreset(normalizedInput);

  const evaluations = catalog
    .map((hw) => evaluateHardware(hw, normalizedInput))
    .sort(compareEvaluations);

  const aiUnit: 'TFLOPS' | 'TOPS' = normalizedInput.precision === 'int8' ? 'TOPS' : 'TFLOPS';
  const effectiveComputeEfficiency =
    normalizedInput.computeUtilization *
    normalizedInput.batchEfficiency *
    (1 - normalizedInput.postProcessOverhead);
  const frameGflops =
    model.gflopsAt640 *
    Math.pow(normalizedInput.inputSize / 640, 2) *
    normalizedInput.modelMultiplier;
  const aiPerStreamDemand = (frameGflops * normalizedInput.inferFps) / 1000;
  const totalAiDemand = aiPerStreamDemand * normalizedInput.targetStreams;

  const resolutionRatio = (normalizedInput.width * normalizedInput.height) / (1920 * 1080);
  const pixelRateRatio = resolutionRatio * (normalizedInput.streamFps / 30);
  const fullFrameEquivPerStream = pixelRateRatio * normalizedInput.decodeComplexity;
  const keyframeLoadFactor =
    normalizedInput.decodeMode === 'hardware_keyframe'
      ? computeKeyframeLoadFactor(
          normalizedInput.streamFps,
          normalizedInput.inferFps,
          normalizedInput.gopSeconds,
        )
      : 1;
  const skipFrameDecodeEquivPerStreamRaw =
    normalizedInput.decodeMode === 'hardware_keyframe'
      ? fullFrameEquivPerStream * keyframeLoadFactor
      : null;
  const skipFrameTotalDecodeEquiv1080p30Raw =
    skipFrameDecodeEquivPerStreamRaw !== null
      ? skipFrameDecodeEquivPerStreamRaw * normalizedInput.targetStreams
      : null;
  const applySummaryKeyframeReduction =
    normalizedInput.decodeMode === 'hardware_keyframe' &&
    normalizedInput.keyframeDecodeBackendPolicy === 'skip_frame_capable';
  const decodeEquivPerStream =
    applySummaryKeyframeReduction && skipFrameDecodeEquivPerStreamRaw !== null
      ? skipFrameDecodeEquivPerStreamRaw
      : fullFrameEquivPerStream;
  const totalDecodeEquiv1080p30 = decodeEquivPerStream * normalizedInput.targetStreams;

  const softwareDecodeTotalCpuCores = estimateSoftwareDecodeCpuCores(
    normalizedInput.targetStreams,
    fullFrameEquivPerStream,
    normalizedInput.codec,
  );
  const keyframeSoftwareDecodeTotalCpuCores =
    skipFrameDecodeEquivPerStreamRaw !== null
      ? estimateSoftwareDecodeCpuCores(
          normalizedInput.targetStreams,
          skipFrameDecodeEquivPerStreamRaw,
          normalizedInput.codec,
        )
      : null;

  const hostSharedMemory = estimateHostSharedMemory(normalizedInput);
  const conflictedEvaluations = evaluations.filter((item) => item.frameSupplyConflict !== null);
  const frameSupplyConflictCount = conflictedEvaluations.length;
  const hardwareSupportedEvaluations = evaluations.filter((item) => item.hardwareSupported);
  const allEvaluationsConflicted =
    evaluations.length > 0 && frameSupplyConflictCount === evaluations.length;
  const allHardwareSupportedConflicted =
    hardwareSupportedEvaluations.length > 0 &&
    hardwareSupportedEvaluations.every((item) => item.frameSupplyConflict !== null);
  const isGlobalFrameSupplyConflict =
    allEvaluationsConflicted || allHardwareSupportedConflicted;
  const frameSupplyConflict = isGlobalFrameSupplyConflict
    ? (hardwareSupportedEvaluations.find((item) => item.frameSupplyConflict !== null)
        ?.frameSupplyConflict ??
        conflictedEvaluations[0]?.frameSupplyConflict ??
        detectFrameSupplyConflict(normalizedInput))
    : null;
  const partialFrameSupplyConflict =
    !isGlobalFrameSupplyConflict && frameSupplyConflictCount > 0
      ? conflictedEvaluations[0].frameSupplyConflict
      : null;

  const pipelineSpec = PROJECT_PIPELINE_CODEC_MATRIX[normalizedInput.codec];
  const theoreticalHardwareCount = hardwareSupportedEvaluations.length;
  const pipelineCompatibility: PipelineCompatibilityStatus = {
    codec: pipelineSpec.codec,
    supported: pipelineSpec.supported,
    probeSupported: pipelineSpec.probeSupported,
    workerSupported: pipelineSpec.workerSupported,
    softwareDecodeSupported: pipelineSpec.softwareDecodeSupported,
    backendSupport: { ...pipelineSpec.backendSupport },
    theoreticalHardwareCount,
    reason: pipelineSpec.reason,
    reasonEn: pipelineSpec.reasonEn,
    suggestion: pipelineSpec.suggestion,
    suggestionEn: pipelineSpec.suggestionEn,
  };
  const supportedCount = evaluations.filter((item) => item.supported).length;
  const unsupportedCount = evaluations.length - supportedCount;

  const summary: CalculationSummary = {
    targetStreams: normalizedInput.targetStreams,
    aiUnit,
    frameGflops: roundTo(frameGflops, 2),
    aiPerStreamDemand: roundTo(aiPerStreamDemand, 4),
    totalAiDemand: roundTo(totalAiDemand, 3),
    effectiveComputeEfficiency: roundTo(effectiveComputeEfficiency, 4),
    resolutionRatio: roundTo(resolutionRatio, 3),
    pixelRateRatio: roundTo(pixelRateRatio, 3),
    fullFrameEquivPerStream: roundTo(fullFrameEquivPerStream, 3),
    keyframeLoadFactor: roundTo(keyframeLoadFactor, 4),
    skipFrameDecodeEquivPerStream:
      skipFrameDecodeEquivPerStreamRaw !== null
        ? roundTo(skipFrameDecodeEquivPerStreamRaw, 3)
        : null,
    skipFrameTotalDecodeEquiv1080p30:
      skipFrameTotalDecodeEquiv1080p30Raw !== null
        ? roundTo(skipFrameTotalDecodeEquiv1080p30Raw, 2)
        : null,
    decodeEquivPerStream: roundTo(decodeEquivPerStream, 3),
    totalDecodeEquiv1080p30: roundTo(totalDecodeEquiv1080p30, 2),
    softwareDecodeTotalCpuCores,
    keyframeSoftwareDecodeTotalCpuCores,
    hostSharedMemory,
    frameSupplyConflict,
    partialFrameSupplyConflict,
    frameSupplyConflictCount,
    pipelineCompatibility,
    supportedCount,
    unsupportedCount,
  };

  const recommendations = buildRecommendations(evaluations, normalizedInput.targetStreams);
  const formulaBreakdown = buildFormulaBreakdown(normalizedInput, model, summary);

  return {
    normalizedInput,
    model,
    summary,
    evaluations,
    recommendations,
    formulaBreakdown,
  };
}
