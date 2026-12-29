import React, { useMemo, useState, useCallback } from 'react';
import {
  Alert,
  Input,
  InputNumber,
  Radio,
  Select,
  Slider,
  Space,
  Switch,
  Tooltip,
} from 'antd';
import {
  CalculatorOutlined,
  CheckCircleOutlined,
  CloseCircleOutlined,
  CloudServerOutlined,
  ControlOutlined,
  DatabaseOutlined,
  DesktopOutlined,
  DownOutlined,
  ExperimentOutlined,
  HddOutlined,
  InfoCircleOutlined,
  ReloadOutlined,
  RightOutlined,
  SearchOutlined,
  ThunderboltOutlined,
  VideoCameraOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import {
  AppButton,
  AppEmptyState,
  AppToolbar,
  PageHeader,
  StatusBadge,
} from '@/components/common';
import type { SemanticTone } from '@/components/common';
import { getPreferredLanguage } from '@/i18n/locale';
import { tr, trf } from '@/i18n/tr';
import {
  COMPUTE_SPEC_METADATA,
  type HardwareCategory,
  type VideoCodec,
} from './hardwareCatalog';
import {
  CPU_CORES_PER_1080P30_DECODE,
  DEFAULT_CALCULATION_INPUT,
  MODEL_PRESETS,
  RESOLUTION_PRESETS,
  SCENARIO_PRESETS,
  calculateGpuRequirements,
  type BottleneckType,
  type CalculationInput,
  type ComputePrecision,
  type DecodeMode,
  type HardwareEvaluation,
  type KeyframeDecodeBackendPolicy,
  type RecommendationItem,
  type ShmPixelFormat,
} from './calculator';
import './index.css';

type CategoryFilter = 'all' | HardwareCategory;
type SortBy = 'cards' | 'maxStreams' | 'tdp' | 'compute' | 'decode';

const INPUT_SIZE_OPTIONS = [320, 416, 512, 640, 960, 1280] as const;

const CODEC_LABELS: Record<VideoCodec, string> = {
  h264: 'H.264',
  h265: 'H.265',
  av1: 'AV1',
};

function isPresetMatched(current: CalculationInput, target: CalculationInput): boolean {
  return (
    current.targetStreams === target.targetStreams &&
    current.width === target.width &&
    current.height === target.height &&
    current.streamFps === target.streamFps &&
    current.codec === target.codec &&
    current.modelId === target.modelId &&
    current.inputSize === target.inputSize &&
    current.inferFps === target.inferFps &&
    current.modelMultiplier === target.modelMultiplier &&
    current.precision === target.precision &&
    current.decodeMode === target.decodeMode &&
    current.gopSeconds === target.gopSeconds &&
    current.decodeComplexity === target.decodeComplexity &&
    current.computeUtilization === target.computeUtilization &&
    current.batchEfficiency === target.batchEfficiency &&
    current.postProcessOverhead === target.postProcessOverhead &&
    current.vramSafetyRatio === target.vramSafetyRatio &&
    current.ringBufferSlots === target.ringBufferSlots &&
    (current.shmPixelFormat ?? 'nv12') === (target.shmPixelFormat ?? 'nv12') &&
    (current.keyframeDecodeBackendPolicy ?? 'platform_default') ===
      (target.keyframeDecodeBackendPolicy ?? 'platform_default')
  );
}

function getHardwareDisplayName(
  hw: HardwareEvaluation['hardware'],
  isEnglish: boolean,
): string {
  return isEnglish ? (hw.nameEn ?? hw.name) : hw.name;
}

function getDecodeSpecText(
  hw: HardwareEvaluation['hardware'],
  isEnglish: boolean,
): string {
  return isEnglish
    ? (hw.decodeEngine.specTextEn ?? hw.decodeEngine.specText)
    : hw.decodeEngine.specText;
}

function getCategoryLabel(category: HardwareCategory): string {
  switch (category) {
    case 'datacenter':
      return tr('数据中心');
    case 'consumer':
      return tr('消费级');
    case 'edge':
      return tr('边缘平台');
  }
}

function getBottleneckMeta(
  bottleneck: BottleneckType,
  codec: VideoCodec,
): { label: string; tone: SemanticTone | 'muted' } {
  switch (bottleneck) {
    case 'ai':
      return { label: tr('AI 算力瓶颈'), tone: 'info' };
    case 'decode':
      return { label: tr('视频解码瓶颈'), tone: 'warning' };
    case 'vram':
      return { label: tr('显存容量瓶颈'), tone: 'warning' };
    case 'unsupported_codec':
      return {
        label: trf('不支持 __VAR0__ 硬解', [CODEC_LABELS[codec]]),
        tone: 'danger',
      };
    case 'unsupported_resolution':
      return {
        label: trf('超 __VAR0__ 硬解尺寸上限', [CODEC_LABELS[codec]]),
        tone: 'danger',
      };
    case 'unsupported_precision':
      return { label: tr('不支持所选精度'), tone: 'danger' };
    case 'insufficient_frame_supply':
      return { label: tr('帧率超供给上限'), tone: 'danger' };
    case 'pipeline_unsupported_codec':
      return {
        label: trf('当前项目未接入 __VAR0__', [CODEC_LABELS[codec]]),
        tone: 'danger',
      };
  }
}

function getDecodeModeLabel(mode: DecodeMode): string {
  switch (mode) {
    case 'hardware_full':
      return tr('全帧硬解');
    case 'hardware_keyframe':
      return tr('仅关键帧硬解');
    case 'cpu_software':
      return tr('纯 CPU 软解');
  }
}

function getRecommendationMeta(tier: RecommendationItem['tier']): {
  title: string;
  eyebrow: string;
} {
  switch (tier) {
    case 'balanced':
      return {
        title: tr('综合均衡推荐'),
        eyebrow: 'BALANCED PICK',
      };
    case 'powerEfficient':
      return {
        title: tr('高能效比推荐'),
        eyebrow: 'LOWEST POWER',
      };
    case 'highDensity':
      return {
        title: tr('高密最少卡数推荐'),
        eyebrow: 'HIGHEST DENSITY',
      };
  }
}

function formatLoadPercent(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return '—';
  return `${value.toFixed(1)}%`;
}

function getLoadBarTone(percent: number | null): 'ok' | 'warn' | 'danger' {
  if (percent === null) return 'ok';
  if (percent > 100) return 'danger';
  if (percent >= 80) return 'warn';
  return 'ok';
}

export default function GpuCalculatorPage() {
  const isEnglish = getPreferredLanguage() === 'en-US';

  const [input, setInput] = useState<CalculationInput>(() => ({
    ...DEFAULT_CALCULATION_INPUT,
  }));
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilter>('all');
  const [searchKeyword, setSearchKeyword] = useState('');
  const [compatibleOnly, setCompatibleOnly] = useState(false);
  const [sortBy, setSortBy] = useState<SortBy>('cards');
  const [expandedIds, setExpandedIds] = useState<string[]>([]);
  const [showGlobalFormulas, setShowGlobalFormulas] = useState(false);

  const updateInput = useCallback(
    <K extends keyof CalculationInput>(key: K, value: CalculationInput[K]) => {
      setInput((prev) => ({
        ...prev,
        [key]: value,
      }));
    },
    [],
  );

  const handleReset = useCallback(() => {
    setInput({ ...DEFAULT_CALCULATION_INPUT });
  }, []);

  const handleApplyPreset = useCallback((presetInput: CalculationInput) => {
    setInput({ ...presetInput });
  }, []);

  const handleClearFilters = useCallback(() => {
    setCategoryFilter('all');
    setSearchKeyword('');
    setCompatibleOnly(false);
    setSortBy('cards');
  }, []);

  const toggleExpandRow = useCallback((hardwareId: string) => {
    setExpandedIds((prev) =>
      prev.includes(hardwareId)
        ? prev.filter((id) => id !== hardwareId)
        : [...prev, hardwareId],
    );
  }, []);

  const focusHardwareRow = useCallback((hardwareId: string) => {
    setCategoryFilter('all');
    setSearchKeyword('');
    setCompatibleOnly(false);
    setExpandedIds((prev) => (prev.includes(hardwareId) ? prev : [...prev, hardwareId]));
    if (typeof document !== 'undefined') {
      const target = document.getElementById(`gpu-calc-row-${hardwareId}`);
      if (target && typeof target.scrollIntoView === 'function') {
        target.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }
  }, []);

  const result = useMemo(() => calculateGpuRequirements(input), [input]);
  const { normalizedInput, model, summary, evaluations, recommendations, formulaBreakdown } =
    result;
  const keyframeBackendPolicy: KeyframeDecodeBackendPolicy =
    normalizedInput.keyframeDecodeBackendPolicy ?? 'platform_default';
  const isSkipFrameBackendPolicy = keyframeBackendPolicy === 'skip_frame_capable';

  const activePresetId = useMemo(() => {
    const matched = SCENARIO_PRESETS.find((preset) =>
      isPresetMatched(normalizedInput, preset.input),
    );
    return matched?.id ?? null;
  }, [normalizedInput]);

  const currentResolutionId = useMemo(() => {
    const found = RESOLUTION_PRESETS.find(
      (item) => item.width === normalizedInput.width && item.height === normalizedInput.height,
    );
    return found?.id ?? 'custom';
  }, [normalizedInput.width, normalizedInput.height]);

  const categoryCounts = useMemo(() => {
    const counts: Record<CategoryFilter, number> = {
      all: evaluations.length,
      datacenter: 0,
      consumer: 0,
      edge: 0,
    };
    for (const item of evaluations) {
      counts[item.hardware.category] += 1;
    }
    return counts;
  }, [evaluations]);

  const filteredEvaluations = useMemo(() => {
    const keyword = searchKeyword.trim().toLowerCase();
    const list = evaluations.filter((item) => {
      if (categoryFilter !== 'all' && item.hardware.category !== categoryFilter) {
        return false;
      }
      if (compatibleOnly && !item.supported) {
        return false;
      }
      if (keyword) {
        const haystack = [
          item.hardware.name,
          item.hardware.nameEn ?? '',
          item.hardware.architecture,
          item.hardware.vendor,
          item.hardware.decodeEngine.specText,
          item.hardware.decodeEngine.specTextEn ?? '',
          item.hardware.notes,
          item.hardware.notesEn,
        ]
          .join(' ')
          .toLowerCase();
        if (!haystack.includes(keyword)) {
          return false;
        }
      }
      return true;
    });

    const sorted = [...list].sort((a, b) => {
      if (a.supported !== b.supported) return a.supported ? -1 : 1;
      const aCards = a.supported
        ? a.recommendedCards
        : a.hardwareSupported
          ? a.theoreticalCards
          : null;
      const bCards = b.supported
        ? b.recommendedCards
        : b.hardwareSupported
          ? b.theoreticalCards
          : null;
      const aTdp = a.supported
        ? a.totalTdpWatts
        : a.hardwareSupported
          ? a.theoreticalTotalTdpWatts
          : null;
      const bTdp = b.supported
        ? b.totalTdpWatts
        : b.hardwareSupported
          ? b.theoreticalTotalTdpWatts
          : null;

      switch (sortBy) {
        case 'maxStreams': {
          const diff = b.effectiveMaxStreams - a.effectiveMaxStreams;
          if (diff !== 0) return diff;
          return (aTdp ?? Infinity) - (bTdp ?? Infinity);
        }
        case 'tdp': {
          const diff = (aTdp ?? Infinity) - (bTdp ?? Infinity);
          if (diff !== 0) return diff;
          const cardsDiff = (aCards ?? Infinity) - (bCards ?? Infinity);
          if (cardsDiff !== 0) return cardsDiff;
          return b.effectiveMaxStreams - a.effectiveMaxStreams;
        }
        case 'compute': {
          const aComp = normalizedInput.precision === 'int8' ? a.hardware.int8Tops : a.hardware.fp16Tflops;
          const bComp = normalizedInput.precision === 'int8' ? b.hardware.int8Tops : b.hardware.fp16Tflops;
          return bComp - aComp;
        }
        case 'decode': {
          const aDec = a.hardware.decodeCapacity1080p30[normalizedInput.codec];
          const bDec = b.hardware.decodeCapacity1080p30[normalizedInput.codec];
          if (bDec !== aDec) return bDec - aDec;
          return b.effectiveMaxStreams - a.effectiveMaxStreams;
        }
        case 'cards':
        default: {
          const cardsDiff = (aCards ?? Infinity) - (bCards ?? Infinity);
          if (cardsDiff !== 0) return cardsDiff;
          const tdpDiff = (aTdp ?? Infinity) - (bTdp ?? Infinity);
          if (tdpDiff !== 0) return tdpDiff;
          return b.effectiveMaxStreams - a.effectiveMaxStreams;
        }
      }
    });

    return sorted;
  }, [
    evaluations,
    categoryFilter,
    compatibleOnly,
    searchKeyword,
    sortBy,
    normalizedInput.precision,
    normalizedInput.codec,
  ]);

  const hasActiveFilters =
    categoryFilter !== 'all' || searchKeyword.trim().length > 0 || compatibleOnly || sortBy !== 'cards';

  const recommendationList = useMemo(
    () =>
      [
        { tier: 'balanced' as const, item: recommendations.balanced },
        { tier: 'powerEfficient' as const, item: recommendations.powerEfficient },
        { tier: 'highDensity' as const, item: recommendations.highDensity },
      ],
    [recommendations],
  );

  const renderHardwareDetailPanel = (ev: HardwareEvaluation) => {
    const hw = ev.hardware;
    const hwDisplayName = getHardwareDisplayName(hw, isEnglish);
    const decodeSpecText = getDecodeSpecText(hw, isEnglish);
    const sparseSpecNote = isEnglish
      ? (hw.sparseSpecNoteEn ?? hw.sparseSpecNote)
      : hw.sparseSpecNote;
    const shm = summary.hostSharedMemory;
    const codecLabel = CODEC_LABELS[normalizedInput.codec];
    const conflict = ev.frameSupplyConflict;
    const isMultiChip = ev.vram.chipCount > 1;
    const perChipReserveGB = Math.round((ev.vram.osReserveGB / ev.vram.chipCount) * 100) / 100;
    const perChipVramMaxStreams =
      ev.vram.chipCount > 0 ? Math.floor(ev.vram.maxStreams / ev.vram.chipCount) : ev.vram.maxStreams;
    const nonShmPerStreamGB = Math.max(0, ev.vram.perStreamGB - ev.vram.ringBufferPerStreamGB);
    const shmFormatLabel = shm.pixelFormat.toUpperCase();
    const perCardStreams =
      ev.supported && ev.recommendedCards
        ? (normalizedInput.targetStreams / ev.recommendedCards).toFixed(1)
        : null;
    const activeBottleneck =
      ev.bottleneck === 'pipeline_unsupported_codec'
        ? ev.theoreticalBottleneck
        : ev.bottleneck;

    const renderDecodeNote = () => {
      const pipelinePrefix = !ev.pipelineSupported
        ? trf(
            '【当前项目未接入 __VAR0__】video_probe / decoder_worker / 各平台解码器在软解兜底前即拒绝该格式，以下硬解与软解数据仅作芯片理论换算参考。',
            [codecLabel],
          )
        : '';
      const keyframeFallbackPrefix = ev.decode.keyframeFallbackToFullFrame
        ? ev.decode.defaultBackend === 'ffmpeg_nvdec'
          ? tr('默认 ffmpeg_nvdec (CUVID) 硬解前不过滤非关键帧，已按全帧硬解负载与完整解码表面核算。')
          : tr('默认 jetson_gst (nvv4l2decoder) 不支持仅关键帧跳帧硬解，已按全帧硬解负载与完整解码表面核算。')
        : '';
      const withPrefixes = (baseNote: string) =>
        [pipelinePrefix, keyframeFallbackPrefix, baseNote]
          .filter(Boolean)
          .join(isEnglish ? ' ' : '');

      if (ev.decode.mode === 'cpu_software') {
        if (conflict) {
          return withPrefixes(
            trf(
              '按每等效 1080p30 需 __VAR0__ 核核算，宿主机需预留 __VAR1__ 核 CPU 负责软解；但目标推理频率（__VAR2__ FPS）高于视频源供给上限（__VAR3__ FPS），已暂停部署建议。',
              [
                CPU_CORES_PER_1080P30_DECODE[normalizedInput.codec],
                ev.decode.requiredCpuCores,
                conflict.requestedInferFps,
                conflict.maxAvailableFps,
              ],
            ),
          );
        }
        return withPrefixes(
          trf('按每等效 1080p30 需 __VAR0__ 核核算，宿主机需预留 __VAR1__ 核 CPU 负责软解。', [
            CPU_CORES_PER_1080P30_DECODE[normalizedInput.codec],
            ev.decode.requiredCpuCores,
          ]),
        );
      }
      if (ev.decode.codecUnsupported) {
        if (conflict) {
          return withPrefixes(
            trf(
              '不支持 __VAR0__ 硬解（改走纯 CPU 软解全帧约 __VAR1__ 核），且当前存在帧率供给冲突，须先调整抽帧频率或解码模式。',
              [codecLabel, ev.decode.fallbackCpuCores],
            ),
          );
        }
        if (ev.decode.minCardsWithoutDecodeBottleneck !== null) {
          return withPrefixes(
            trf(
              '不支持 __VAR0__ 硬解；若改走纯 CPU 软解（全帧约 __VAR1__ 核），受 AI 与内存限制仍至少需 __VAR2__ 卡。',
              [codecLabel, ev.decode.fallbackCpuCores, ev.decode.minCardsWithoutDecodeBottleneck],
            ),
          );
        }
        return withPrefixes(
          trf(
            '不支持 __VAR0__ 硬解（改走纯 CPU 软解全帧约 __VAR1__ 核），且当前硬件在 AI 或显存维度亦无法加载目标模型配置。',
            [codecLabel, ev.decode.fallbackCpuCores],
          ),
        );
      }
      if (ev.decode.resolutionUnsupported) {
        const maxResText = ev.decode.maxCodecResolution
          ? `${ev.decode.maxCodecResolution.maxWidth}×${ev.decode.maxCodecResolution.maxHeight}`
          : '—';
        if (conflict) {
          return withPrefixes(
            trf(
              '单路输入 __VAR0__×__VAR1__ 超出 __VAR2__ 硬解上限 __VAR3__（增加 GPU 卡数也无法硬解；改走纯 CPU 软解全帧约 __VAR4__ 核），且当前存在帧率供给冲突，须先调整抽帧频率或解码模式。',
              [
                normalizedInput.width,
                normalizedInput.height,
                codecLabel,
                maxResText,
                ev.decode.fallbackCpuCores,
              ],
            ),
          );
        }
        if (ev.decode.minCardsWithoutDecodeBottleneck !== null) {
          return withPrefixes(
            trf(
              '单路输入 __VAR0__×__VAR1__ 超出 __VAR2__ 硬解上限 __VAR3__（增加 GPU 卡数也无法硬解）；若改走纯 CPU 软解（全帧约 __VAR4__ 核），受 AI 与内存限制仍至少需 __VAR5__ 卡。',
              [
                normalizedInput.width,
                normalizedInput.height,
                codecLabel,
                maxResText,
                ev.decode.fallbackCpuCores,
                ev.decode.minCardsWithoutDecodeBottleneck,
              ],
            ),
          );
        }
        return withPrefixes(
          trf(
            '单路输入 __VAR0__×__VAR1__ 超出 __VAR2__ 硬解上限 __VAR3__（增加 GPU 卡数也无法硬解；改走纯 CPU 软解全帧约 __VAR4__ 核），且当前硬件在 AI 或显存维度亦无法加载目标模型配置。',
            [
              normalizedInput.width,
              normalizedInput.height,
              codecLabel,
              maxResText,
              ev.decode.fallbackCpuCores,
            ],
          ),
        );
      }
      if (
        ev.decode.overflowStreamsOnSingleCard > 0 ||
        ev.decode.cpuFallbackStreamsAtMinCards > 0
      ) {
        if (
          ev.decode.canSingleCardWithCpuFallback ||
          (!ev.pipelineSupported && ev.decode.theoreticalCanSingleCardWithCpuFallback)
        ) {
          return withPrefixes(
            ev.decode.fallbackUsesKeyframeSoftwareDecode
              ? trf(
                  '单卡 AI 与内存均可承载全部 __VAR0__ 路，受硬解引擎与显存共同约束，合计 __VAR1__ 路可采用仅关键帧 CPU 软解兜底（约 __VAR2__ 核，无需增卡；若溢出路改走纯 CPU 全帧软解对照约需 __VAR3__ 核）。',
                  [
                    normalizedInput.targetStreams,
                    ev.decode.overflowStreamsOnSingleCard,
                    ev.decode.fallbackCpuCores,
                    ev.decode.fullFrameFallbackCpuCores,
                  ],
                )
              : trf(
                  '单卡 AI 与内存均可承载全部 __VAR0__ 路，受硬解引擎与显存共同约束，合计 __VAR1__ 路可由约 __VAR2__ 核 CPU 软解兜底（无需增卡）。',
                  [
                    normalizedInput.targetStreams,
                    ev.decode.overflowStreamsOnSingleCard,
                    ev.decode.fallbackCpuCores,
                  ],
                ),
          );
        }
        if (ev.decode.minCardsWithoutDecodeBottleneck === null) {
          if (conflict) {
            return withPrefixes(
              ev.decode.fallbackUsesKeyframeSoftwareDecode
                ? trf(
                    '单卡视角超出硬解 __VAR0__ 路（仅关键帧软解约 __VAR1__ 核 / 纯 CPU 全帧软解对照约 __VAR2__ 核），当前存在帧率供给冲突，已暂停卡数与软解兜底建议。',
                    [
                      ev.decode.overflowStreamsOnSingleCard,
                      ev.decode.fallbackCpuCores,
                      ev.decode.fullFrameFallbackCpuCores,
                    ],
                  )
                : trf(
                    '单卡视角超出硬解 __VAR0__ 路（对应软解约 __VAR1__ 核），当前存在帧率供给冲突，已暂停卡数与软解兜底建议。',
                    [ev.decode.overflowStreamsOnSingleCard, ev.decode.fallbackCpuCores],
                  ),
            );
          }
          return withPrefixes(
            ev.decode.fallbackUsesKeyframeSoftwareDecode
              ? trf(
                  '单卡视角超出硬解 __VAR0__ 路（仅关键帧软解约 __VAR1__ 核 / 纯 CPU 全帧软解对照约 __VAR2__ 核），但当前硬件在 AI 或显存维度无法加载目标模型配置，无法仅靠 CPU 软解兜底。',
                  [
                    ev.decode.overflowStreamsOnSingleCard,
                    ev.decode.fallbackCpuCores,
                    ev.decode.fullFrameFallbackCpuCores,
                  ],
                )
              : trf(
                  '单卡视角超出硬解 __VAR0__ 路（对应软解约 __VAR1__ 核），但当前硬件在 AI 或显存维度无法加载目标模型配置，无法仅靠 CPU 软解兜底。',
                  [ev.decode.overflowStreamsOnSingleCard, ev.decode.fallbackCpuCores],
                ),
          );
        }
        if (ev.decode.cpuFallbackCoresAtMinCards === 0) {
          return withPrefixes(
            ev.decode.fallbackUsesKeyframeSoftwareDecode
              ? trf(
                  '单卡视角超出硬解 __VAR0__ 路（仅关键帧软解约 __VAR1__ 核 / 纯 CPU 全帧软解对照约 __VAR2__ 核）；受 AI / 显存剩余瓶颈限制至少需 __VAR3__ 卡（多卡硬解总容量已覆盖全部路数，按建议多卡部署无需软解）。',
                  [
                    ev.decode.overflowStreamsOnSingleCard,
                    ev.decode.fallbackCpuCores,
                    ev.decode.fullFrameFallbackCpuCores,
                    ev.decode.minCardsWithoutDecodeBottleneck,
                  ],
                )
              : trf(
                  '单卡视角超出硬解 __VAR0__ 路（对应软解约 __VAR1__ 核）；受 AI / 显存剩余瓶颈限制至少需 __VAR2__ 卡（多卡硬解总容量已覆盖全部路数，按建议多卡部署无需软解）。',
                  [
                    ev.decode.overflowStreamsOnSingleCard,
                    ev.decode.fallbackCpuCores,
                    ev.decode.minCardsWithoutDecodeBottleneck,
                  ],
                ),
          );
        }
        if (ev.decode.overflowStreamsOnSingleCard === 0) {
          return withPrefixes(
            ev.decode.fallbackUsesKeyframeSoftwareDecode
              ? trf(
                  '总解码负载 __VAR0__ 等效 1080p30，单卡硬解负载率 __VAR1__；按建议卡数全硬解无需软解，若改用最低 __VAR2__ 卡混合方案，受硬解引擎与显存共同约束合计软解 __VAR3__ 路（仅关键帧软解约 __VAR4__ 核 / 纯 CPU 全帧软解对照约 __VAR5__ 核）。',
                  [
                    ev.decode.totalEquivLoad.toFixed(1),
                    formatLoadPercent(ev.decode.singleCardLoadPercent),
                    ev.decode.minCardsWithoutDecodeBottleneck,
                    ev.decode.cpuFallbackStreamsAtMinCards,
                    ev.decode.cpuFallbackCoresAtMinCards,
                    ev.decode.fullFrameCpuFallbackCoresAtMinCards,
                  ],
                )
              : trf(
                  '总解码负载 __VAR0__ 等效 1080p30，单卡硬解负载率 __VAR1__；按建议卡数全硬解无需软解，若改用最低 __VAR2__ 卡混合方案，受硬解引擎与显存共同约束合计软解 __VAR3__ 路（约 __VAR4__ 核 CPU）。',
                  [
                    ev.decode.totalEquivLoad.toFixed(1),
                    formatLoadPercent(ev.decode.singleCardLoadPercent),
                    ev.decode.minCardsWithoutDecodeBottleneck,
                    ev.decode.cpuFallbackStreamsAtMinCards,
                    ev.decode.cpuFallbackCoresAtMinCards,
                  ],
                ),
          );
        }
        return withPrefixes(
          ev.decode.fallbackUsesKeyframeSoftwareDecode
            ? trf(
                '单卡视角超出硬解 __VAR0__ 路（仅关键帧软解约 __VAR1__ 核 / 纯 CPU 全帧软解对照约 __VAR2__ 核）；受 AI / 显存剩余瓶颈限制至少需 __VAR3__ 卡，该最低卡数下受硬解引擎与显存共同约束合计软解 __VAR4__ 路（仅关键帧软解约 __VAR5__ 核 / 纯 CPU 全帧软解对照约 __VAR6__ 核，无法单卡兜底）。',
                [
                  ev.decode.overflowStreamsOnSingleCard,
                  ev.decode.fallbackCpuCores,
                  ev.decode.fullFrameFallbackCpuCores,
                  ev.decode.minCardsWithoutDecodeBottleneck,
                  ev.decode.cpuFallbackStreamsAtMinCards,
                  ev.decode.cpuFallbackCoresAtMinCards,
                  ev.decode.fullFrameCpuFallbackCoresAtMinCards,
                ],
              )
            : trf(
                '单卡视角超出硬解 __VAR0__ 路（对应软解约 __VAR1__ 核）；受 AI / 显存剩余瓶颈限制至少需 __VAR2__ 卡，该最低卡数下受硬解引擎与显存共同约束合计软解 __VAR3__ 路（约 __VAR4__ 核 CPU，无法单卡兜底）。',
                [
                  ev.decode.overflowStreamsOnSingleCard,
                  ev.decode.fallbackCpuCores,
                  ev.decode.minCardsWithoutDecodeBottleneck,
                  ev.decode.cpuFallbackStreamsAtMinCards,
                  ev.decode.cpuFallbackCoresAtMinCards,
                ],
              ),
        );
      }
      if (conflict) {
        return withPrefixes(
          conflict.kind === 'keyframe_rate_exceeded'
            ? trf(
                '总解码负载 __VAR0__ 等效 1080p30，单卡硬解负载率 __VAR1__，无需软解溢出；但当前关键帧供给率（__VAR2__ FPS）低于目标推理频率（__VAR3__ FPS），已暂停该硬件部署建议。',
                [
                  ev.decode.totalEquivLoad.toFixed(1),
                  formatLoadPercent(ev.decode.singleCardLoadPercent),
                  conflict.maxAvailableFps,
                  conflict.requestedInferFps,
                ],
              )
            : trf(
                '总解码负载 __VAR0__ 等效 1080p30，单卡硬解负载率 __VAR1__，无需软解溢出；但当前视频源帧率（__VAR2__ FPS）低于目标推理频率（__VAR3__ FPS），已暂停该硬件部署建议。',
                [
                  ev.decode.totalEquivLoad.toFixed(1),
                  formatLoadPercent(ev.decode.singleCardLoadPercent),
                  conflict.maxAvailableFps,
                  conflict.requestedInferFps,
                ],
              ),
        );
      }
      return withPrefixes(
        trf('总解码负载 __VAR0__ 等效 1080p30，单卡硬解负载率 __VAR1__，无需 CPU 软解兜底。', [
          ev.decode.totalEquivLoad.toFixed(1),
          formatLoadPercent(ev.decode.singleCardLoadPercent),
        ]),
      );
    };

    return (
      <div className="gpu-calc-detail">
        <div className="gpu-calc-detail__header">
          <div className="gpu-calc-detail__title-group">
            <span className="gpu-calc-detail__eyebrow">FORMULA BREAKDOWN</span>
            <h4 className="gpu-calc-detail__title">
              {trf('__VAR0__ — 四维度代入核算明细', [hwDisplayName])}
            </h4>
          </div>
          {sparseSpecNote ? (
            <span className="gpu-calc-detail__sparse-note">
              <InfoCircleOutlined aria-hidden="true" />
              <span>{sparseSpecNote}</span>
            </span>
          ) : null}
        </div>

        <div className="gpu-calc-detail__grid">
          {/* 1. AI 推理 */}
          <div
            className={`gpu-calc-detail__card ${activeBottleneck === 'ai' ? 'is-bottleneck' : ''}`}
          >
            <div className="gpu-calc-detail__card-head">
              <span className="gpu-calc-detail__step-tag">01 · AI</span>
              <span className="gpu-calc-detail__card-title">
                {tr('AI 推理算力核算')}
              </span>
            </div>
            <div className="gpu-calc-detail__formula">
              {trf('单帧算力 = __VAR0__ × (__VAR1__/640)² × __VAR2__ = __VAR3__ GFLOPs', [
                model.gflopsAt640,
                normalizedInput.inputSize,
                normalizedInput.modelMultiplier,
                ev.ai.frameGflops.toFixed(2),
              ])}
            </div>
            <div className="gpu-calc-detail__formula">
              {trf('可用算力 = __VAR0__ __VAR1__ × __VAR2__% = __VAR3__ __VAR1__', [
                ev.ai.rawCompute,
                ev.ai.unit,
                (summary.effectiveComputeEfficiency * 100).toFixed(1),
                ev.ai.availableCompute.toFixed(2),
              ])}
            </div>
            <div className="gpu-calc-detail__result">
              <span>{tr('单卡 AI 上限')}</span>
              <strong>
                {trf('__VAR0__ 路（需 __VAR1__ 卡）', [
                  ev.ai.maxStreams,
                  ev.ai.cardsRequired ?? '—',
                ])}
              </strong>
            </div>
            <p className="gpu-calc-detail__note">
              {trf('业务总需求 __VAR0__ __VAR1__（单路 __VAR2__ __VAR1__），单卡负载率 __VAR3__。', [
                ev.ai.totalDemand.toFixed(2),
                ev.ai.unit,
                ev.ai.perStreamDemand.toFixed(4),
                formatLoadPercent(ev.ai.singleCardLoadPercent),
              ])}
            </p>
          </div>

          {/* 2. 视频解码 */}
          <div
            className={`gpu-calc-detail__card ${
              activeBottleneck === 'decode' ||
              ev.bottleneck === 'unsupported_codec' ||
              ev.bottleneck === 'unsupported_resolution' ||
              ev.bottleneck === 'pipeline_unsupported_codec' ||
              ev.bottleneck === 'insufficient_frame_supply'
                ? 'is-bottleneck'
                : ''
            }`}
          >
            <div className="gpu-calc-detail__card-head">
              <span className="gpu-calc-detail__step-tag">02 · DECODE</span>
              <span className="gpu-calc-detail__card-title">
                {tr('视频解码通道核算')}
              </span>
            </div>
            <div className="gpu-calc-detail__formula">
              {normalizedInput.decodeMode === 'hardware_keyframe' &&
              !ev.decode.keyframeFallbackToFullFrame
                ? trf('单路等效 = __VAR0__ × 关键帧系数 __VAR1__ = __VAR2__ × 1080p30', [
                    summary.fullFrameEquivPerStream.toFixed(3),
                    ev.decode.effectiveKeyframeLoadFactor.toFixed(3),
                    ev.decode.equivLoadPerStream.toFixed(3),
                  ])
                : ev.decode.keyframeFallbackToFullFrame
                  ? trf(
                      '单路等效（按全帧核算）= (__VAR0__×__VAR1__ / 1080p) × (__VAR2__/30) × __VAR3__ = __VAR4__ × 1080p30',
                      [
                        normalizedInput.width,
                        normalizedInput.height,
                        normalizedInput.streamFps,
                        normalizedInput.decodeComplexity.toFixed(2),
                        ev.decode.equivLoadPerStream.toFixed(3),
                      ],
                    )
                  : trf('单路等效 = (__VAR0__×__VAR1__ / 1080p) × (__VAR2__/30) × __VAR3__ = __VAR4__', [
                      normalizedInput.width,
                      normalizedInput.height,
                      normalizedInput.streamFps,
                      normalizedInput.decodeComplexity.toFixed(2),
                      ev.decode.equivLoadPerStream.toFixed(3),
                    ])}
            </div>
            <div className="gpu-calc-detail__formula">
              {normalizedInput.decodeMode === 'cpu_software'
                ? trf('当前为纯 CPU 软解模式：__VAR0__ 全量软解估算需 __VAR1__ 物理核', [
                    codecLabel,
                    ev.decode.requiredCpuCores,
                  ])
                : ev.decode.codecUnsupported
                  ? trf('__VAR0__ 不支持 __VAR1__ 硬解（基准 = 0）', [
                      decodeSpecText,
                      codecLabel,
                    ])
                  : ev.decode.resolutionUnsupported
                    ? ev.decode.maxCodecResolution
                      ? trf(
                          '__VAR0__ 的 __VAR1__ 单路硬解上限为 __VAR2__×__VAR3__，当前输入 __VAR4__×__VAR5__ 超限（不可硬解）',
                          [
                            decodeSpecText,
                            codecLabel,
                            ev.decode.maxCodecResolution.maxWidth,
                            ev.decode.maxCodecResolution.maxHeight,
                            normalizedInput.width,
                            normalizedInput.height,
                          ],
                        )
                      : trf('__VAR0__ 的 __VAR1__ 单路硬解尺寸超限（当前 __VAR2__×__VAR3__）', [
                          decodeSpecText,
                          codecLabel,
                          normalizedInput.width,
                          normalizedInput.height,
                        ])
                    : trf('硬解基线 = __VAR0__（__VAR1__：__VAR2__ 路 1080p30）', [
                        decodeSpecText,
                        codecLabel,
                        ev.decode.capacity1080p30,
                      ])}
            </div>
            <div className="gpu-calc-detail__result">
              <span>{tr('单卡解码上限')}</span>
              <strong
                className={
                  ev.decode.codecUnsupported || ev.decode.resolutionUnsupported
                    ? 'gpu-calc-detail__danger'
                    : undefined
                }
              >
                {ev.decode.mode === 'cpu_software'
                  ? tr('不限（CPU 软解）')
                  : ev.decode.codecUnsupported
                    ? tr('不支持硬解')
                    : ev.decode.resolutionUnsupported
                      ? tr('超硬解尺寸上限')
                      : trf('__VAR0__ 路（需 __VAR1__ 卡）', [
                          ev.decode.maxStreams ?? 0,
                          ev.decode.cardsRequired ?? '—',
                        ])}
              </strong>
            </div>
            <p className="gpu-calc-detail__note">{renderDecodeNote()}</p>
          </div>

          {/* 3. 显存 / 统一内存 */}
          <div
            className={`gpu-calc-detail__card ${activeBottleneck === 'vram' ? 'is-bottleneck' : ''}`}
          >
            <div className="gpu-calc-detail__card-head">
              <span className="gpu-calc-detail__step-tag">03 · MEMORY</span>
              <span className="gpu-calc-detail__card-title">
                {isMultiChip
                  ? tr('多芯显存容量核算')
                  : ev.vram.isUnifiedMemory
                    ? tr('统一内存容量核算')
                    : tr('显存容量核算')}
              </span>
            </div>
            <div className="gpu-calc-detail__formula">
              {isMultiChip
                ? trf('单芯可用 = __VAR0__ GB × __VAR1__% - __VAR2__ GB = __VAR3__ GB（共 __VAR4__ 颗独立 GPU）', [
                    ev.vram.perChipTotalGB,
                    Math.round(normalizedInput.vramSafetyRatio * 100),
                    perChipReserveGB,
                    ev.vram.perChipUsableGB.toFixed(2),
                    ev.vram.chipCount,
                  ])
                : ev.vram.isUnifiedMemory
                  ? trf('可用内存 = __VAR0__ GB × __VAR1__% - 基础系统预留 __VAR2__ GB = __VAR3__ GB', [
                      ev.vram.totalGB,
                      Math.round(normalizedInput.vramSafetyRatio * 100),
                      ev.vram.osReserveGB,
                      ev.vram.usableGB.toFixed(2),
                    ])
                  : trf('可用容量 = __VAR0__ GB × __VAR1__% - 系统预留 __VAR2__ GB = __VAR3__ GB', [
                      ev.vram.totalGB,
                      Math.round(normalizedInput.vramSafetyRatio * 100),
                      ev.vram.osReserveGB,
                      ev.vram.usableGB.toFixed(2),
                    ])}
            </div>
            <div className="gpu-calc-detail__formula">
              {isMultiChip
                ? !ev.vram.modelFitsSingleChip
                  ? trf('单芯工作区 __VAR0__ GB ≥ 单芯可用 __VAR1__ GB → 无法加载模型（0 路/芯）', [
                      ev.vram.modelWorkspaceGB.toFixed(2),
                      ev.vram.perChipUsableGB.toFixed(2),
                    ])
                  : trf('单芯工作区 __VAR0__ GB + 单路 __VAR1__ GB → 单芯 __VAR2__ 路 × __VAR3__ 芯 = __VAR4__ 路', [
                      ev.vram.modelWorkspaceGB.toFixed(2),
                      ev.vram.perStreamGB.toFixed(3),
                      perChipVramMaxStreams,
                      ev.vram.chipCount,
                      ev.vram.maxStreams,
                    ])
                : ev.vram.isUnifiedMemory
                  ? trf('单路占用 = 解码/张量 __VAR0__ GB + RingBuffer(__VAR1__) __VAR2__ GB = __VAR3__ GB/路（工作区 __VAR4__ GB）', [
                      nonShmPerStreamGB.toFixed(3),
                      shmFormatLabel,
                      ev.vram.ringBufferPerStreamGB.toFixed(3),
                      ev.vram.perStreamGB.toFixed(3),
                      ev.vram.modelWorkspaceGB.toFixed(2),
                    ])
                  : !ev.vram.modelFitsSingleChip
                    ? trf('模型工作区 __VAR0__ GB ≥ 单卡可用 __VAR1__ GB → 显存不足以加载模型', [
                        ev.vram.modelWorkspaceGB.toFixed(2),
                        ev.vram.perChipUsableGB.toFixed(2),
                      ])
                    : trf('占用模型 = 工作区 __VAR0__ GB + 单路 __VAR1__ GB × __VAR2__ 路 = __VAR3__ GB', [
                        ev.vram.modelWorkspaceGB.toFixed(2),
                        ev.vram.perStreamGB.toFixed(3),
                        normalizedInput.targetStreams,
                        ev.vram.totalRequiredGB.toFixed(2),
                      ])}
            </div>
            {ev.vram.isUnifiedMemory ? (
              <div className="gpu-calc-detail__formula">
                {ev.vram.perCardAssignedStreams !== null &&
                ev.vram.perCardRequiredGB !== null &&
                ev.vram.perCardShmGB !== null
                  ? trf('按建议分摊每台 __VAR0__ 路：单台总占 __VAR1__ GB（含本地 RingBuffer __VAR2__ GB / 可用 __VAR3__ GB）', [
                      ev.vram.perCardAssignedStreams,
                      ev.vram.perCardRequiredGB.toFixed(2),
                      ev.vram.perCardShmGB.toFixed(2),
                      ev.vram.usableGB.toFixed(2),
                    ])
                  : trf('单台运行全量 __VAR0__ 路需 __VAR1__ GB（含本地 RingBuffer __VAR2__ GB），单台可用仅 __VAR3__ GB', [
                      normalizedInput.targetStreams,
                      ev.vram.totalRequiredGB.toFixed(2),
                      (ev.vram.ringBufferPerStreamGB * normalizedInput.targetStreams).toFixed(2),
                      ev.vram.usableGB.toFixed(2),
                    ])}
              </div>
            ) : null}
            <div className="gpu-calc-detail__result">
              <span>{isMultiChip ? tr('整卡内存上限') : tr('单卡内存上限')}</span>
              <strong className={!ev.vram.modelFitsSingleChip ? 'gpu-calc-detail__danger' : undefined}>
                {!ev.vram.modelFitsSingleChip
                  ? isMultiChip
                    ? tr('单芯装不下模型')
                    : tr('显存不足加载模型')
                  : isMultiChip
                    ? trf('__VAR0__ 路（__VAR1__ 芯汇总，需 __VAR2__ 卡）', [
                        ev.vram.maxStreams,
                        ev.vram.chipCount,
                        ev.vram.cardsRequired ?? '—',
                      ])
                    : trf('__VAR0__ 路（需 __VAR1__ 卡）', [
                        ev.vram.maxStreams,
                        ev.vram.cardsRequired ?? '—',
                      ])}
              </strong>
            </div>
            <p
              className={`gpu-calc-detail__note ${
                !ev.vram.modelFitsSingleChip ? 'is-danger' : ''
              }`}
            >
              {isMultiChip && !ev.vram.modelFitsSingleChip
                ? tr(
                    '单颗芯片可用显存不足以加载模型工作区（多芯显存不互通），即使整卡总显存更大也无法部署当前配置。',
                  )
                : isMultiChip
                  ? trf(
                      '多芯片板卡按单颗 GPU 独立扣除模型工作区与 __VAR0__ GB 驱动上下文后汇总；宿主机 /dev/shm（__VAR1__ GiB）另行单列预算。',
                      [perChipReserveGB, shm.recommendedGB.toFixed(2)],
                    )
                  : ev.vram.isUnifiedMemory
                    ? !ev.vram.modelFitsSingleChip
                      ? tr(
                          '单台设备扣除基础系统预留后的可用统一内存不足以加载模型工作区，请降低模型规格或倍率。',
                        )
                      : trf(
                          '基础预留 __VAR0__ GB 仅覆盖 OS/容器/Worker/CMA；本地 RingBuffer（__VAR1__ × __VAR2__ 槽含 25% 余量）已计入单路内存，避免高槽位低估边缘内存。',
                          [ev.vram.osReserveGB, shmFormatLabel, shm.ringBufferSlots],
                        )
                    : !ev.vram.modelFitsSingleChip
                      ? tr('单卡扣除驱动预留后的可用显存不足以加载模型工作区，请降低模型规格或倍率。')
                      : trf(
                          '独立显卡已扣除 0.8 GB CUDA/TensorRT 驱动上下文并计入硬解显存表面；RingBuffer 共享内存（__VAR0__ 建议 __VAR1__ GiB）属于宿主机 /dev/shm 单列预算。',
                          [shmFormatLabel, shm.recommendedGB.toFixed(2)],
                        )}
            </p>
          </div>

          {/* 4. 木桶短板决策 & 宿主机 RingBuffer */}
          <div className="gpu-calc-detail__card">
            <div className="gpu-calc-detail__card-head">
              <span className="gpu-calc-detail__step-tag">04 · DECISION</span>
              <span className="gpu-calc-detail__card-title">
                {tr('木桶短板决策与共享内存')}
              </span>
            </div>
            <div className="gpu-calc-detail__formula">
              {ev.supported && ev.recommendedCards
                ? trf('单卡上限 = min(AI __VAR0__, 解码 __VAR1__, 显存 __VAR2__) = __VAR3__ 路 → ⌈__VAR4__/__VAR3__⌉ = __VAR5__ 卡', [
                    ev.ai.maxStreams,
                    ev.decode.maxStreams === null ? '∞' : ev.decode.maxStreams,
                    ev.vram.maxStreams,
                    ev.effectiveMaxStreams,
                    normalizedInput.targetStreams,
                    ev.recommendedCards,
                  ])
                : conflict
                  ? trf('理论单卡上限 __VAR0__ 路，但推理频率 __VAR1__ FPS 超出供给上限 __VAR2__ FPS，已暂停部署推荐。', [
                      ev.effectiveMaxStreams,
                      conflict.requestedInferFps,
                      conflict.maxAvailableFps,
                    ])
                  : !ev.pipelineSupported && ev.hardwareSupported && ev.theoreticalCards !== null
                    ? trf(
                        '芯片理论上限 = min(AI __VAR0__, 解码 __VAR1__, 显存 __VAR2__) = __VAR3__ 路 → 理论 ⌈__VAR4__/__VAR3__⌉ = __VAR5__ 卡（总功耗 __VAR6__W）；当前项目视频链路未接入 __VAR7__，已排除出可部署推荐。',
                        [
                          ev.ai.maxStreams,
                          ev.decode.maxStreams === null ? '∞' : ev.decode.maxStreams,
                          ev.vram.maxStreams,
                          ev.effectiveMaxStreams,
                          normalizedInput.targetStreams,
                          ev.theoreticalCards,
                          ev.theoreticalTotalTdpWatts,
                          codecLabel,
                        ],
                      )
                    : !ev.pipelineSupported
                      ? trf('芯片规格无法承载当前配置，且当前项目视频链路尚未接入 __VAR0__。', [
                          codecLabel,
                        ])
                      : tr('存在不可用短板，当前参数组合下无法完成单卡部署。')}
            </div>
            <div className="gpu-calc-detail__formula">
              {ev.vram.isUnifiedMemory
                ? trf('本地 RingBuffer（__VAR0__ · __VAR1__ 槽）= 单路 __VAR2__ GiB（已计入内存维度；全局 NV12 __VAR3__ / BGR24 __VAR4__ GiB）', [
                    shmFormatLabel,
                    shm.ringBufferSlots,
                    shm.perStreamRecommendedGB.toFixed(3),
                    shm.nv12RecommendedGB.toFixed(2),
                    shm.bgr24RecommendedGB.toFixed(2),
                  ])
                : trf('宿主机 /dev/shm 单列预算（__VAR0__ · __VAR1__ 槽）= __VAR2__ GiB（NV12 __VAR3__ / BGR24 __VAR4__ GiB）', [
                    shmFormatLabel,
                    shm.ringBufferSlots,
                    shm.recommendedGB.toFixed(2),
                    shm.nv12RecommendedGB.toFixed(2),
                    shm.bgr24RecommendedGB.toFixed(2),
                  ])}
            </div>
            <div className="gpu-calc-detail__result">
              <span>{!ev.pipelineSupported ? tr('理论分摊 / 接入状态') : tr('分摊后单卡负载')}</span>
              <strong className={!ev.pipelineSupported ? 'gpu-calc-detail__danger' : undefined}>
                {perCardStreams !== null
                  ? trf('__VAR0__ 路/卡（冗余 __VAR1__%）', [
                      perCardStreams,
                      (ev.headroomPercent ?? 0).toFixed(1),
                    ])
                  : !ev.pipelineSupported && ev.hardwareSupported && ev.theoreticalCards !== null
                    ? trf('理论 __VAR0__ 路/卡（__VAR1__W · 冗余 __VAR2__%）· 当前项目无法接入', [
                        (normalizedInput.targetStreams / ev.theoreticalCards).toFixed(1),
                        ev.theoreticalTotalTdpWatts,
                        (ev.theoreticalHeadroomPercent ?? 0).toFixed(1),
                      ])
                    : !ev.pipelineSupported
                      ? tr('当前项目无法接入')
                      : tr('不可用')}
              </strong>
            </div>
            <p className="gpu-calc-detail__note">
              {isEnglish ? hw.notesEn : hw.notes}
            </p>
          </div>
        </div>
      </div>
    );
  };

  return (
    <div className="app-page gpu-calc-page">
      <PageHeader
        icon={<CalculatorOutlined />}
        eyebrow="COMPUTE & DECODE SIZING"
        title={tr('算力选型计算器')}
        subtitle={tr(
          '基于统一 Dense 稠密算力、独立视频硬解引擎与显存三维度木桶短板，实时评估数据中心 GPU、消费级显卡与边缘平台承载能力',
        )}
        count={summary.supportedCount}
        countLabel={trf('款可用 / 共 __VAR0__ 款', [evaluations.length])}
        extra={
          <Space size={10} wrap>
            <StatusBadge
              tone="info"
              showIcon={false}
              text={tr('统一 Dense 稠密算力口径')}
            />
            <AppButton
              variant="outline"
              tone="neutral"
              icon={<ReloadOutlined />}
              onClick={handleReset}
            >
              {tr('重置默认参数')}
            </AppButton>
          </Space>
        }
      />

      {/* 场景快捷预设区 */}
      <section className="gpu-calc-section" aria-label={tr('场景快捷预设')}>
        <div className="gpu-calc-section__head">
          <div>
            <span className="gpu-calc-eyebrow">SCENARIO PRESETS</span>
            <h2 className="gpu-calc-section__title">{tr('典型部署场景快捷预设')}</h2>
          </div>
          <span className="gpu-calc-section__hint">
            {tr('点击场景卡片一键代入业务参数，也可在下方按实际项目微调')}
          </span>
        </div>

        <div className="gpu-calc-presets" role="group" aria-label={tr('部署场景预设列表')}>
          {SCENARIO_PRESETS.map((preset) => {
            const active = activePresetId === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                className={`gpu-calc-preset-card ${active ? 'is-active' : ''}`}
                aria-pressed={active}
                onClick={() => handleApplyPreset(preset.input)}
              >
                <div className="gpu-calc-preset-card__top">
                  <span className="gpu-calc-preset-card__name">
                    {isEnglish ? preset.nameEn : preset.name}
                  </span>
                  {active ? (
                    <span className="gpu-calc-preset-card__active-tag">
                      {tr('当前匹配')}
                    </span>
                  ) : null}
                </div>
                <div className="gpu-calc-preset-card__meta">
                  <span>{trf('__VAR0__ 路', [preset.input.targetStreams])}</span>
                  <span>{CODEC_LABELS[preset.input.codec]}</span>
                  <span>{preset.input.precision.toUpperCase()}</span>
                  <span>{getDecodeModeLabel(preset.input.decodeMode)}</span>
                </div>
                <p className="gpu-calc-preset-card__desc">
                  {isEnglish ? preset.descriptionEn : preset.description}
                </p>
              </button>
            );
          })}
        </div>
      </section>

      {/* 参数配置面板（四分组） */}
      <section className="gpu-calc-section" aria-label={tr('业务参数配置')}>
        <div className="gpu-calc-section__head">
          <div>
            <span className="gpu-calc-eyebrow">WORKLOAD PARAMETERS</span>
            <h2 className="gpu-calc-section__title">{tr('业务负载与工程参数配置')}</h2>
          </div>
          <span className="gpu-calc-section__hint">
            {tr('所有参数变更即时触发三维度重算与推荐排序')}
          </span>
        </div>

        <div className="gpu-calc-config-grid">
          {/* 分组 1：基础视频流参数 */}
          <div className="gpu-calc-panel">
            <div className="gpu-calc-panel__head">
              <div className="gpu-calc-panel__icon" aria-hidden="true">
                <VideoCameraOutlined />
              </div>
              <div>
                <h3 className="gpu-calc-panel__title">{tr('基础视频流参数')}</h3>
                <p className="gpu-calc-panel__desc">
                  {tr('决定像素吞吐率与各硬件解码通道的格式兼容性')}
                </p>
              </div>
            </div>

            <div className="gpu-calc-form-grid">
              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-target-streams">
                  {tr('目标并发路数')}
                </label>
                <InputNumber
                  id="calc-target-streams"
                  min={1}
                  max={10000}
                  step={1}
                  value={normalizedInput.targetStreams}
                  onChange={(val) => updateInput('targetStreams', Number(val ?? 1))}
                  suffix={tr('路')}
                  style={{ width: '100%' }}
                />
              </div>

              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-stream-fps">
                  {tr('视频源帧率 (FPS)')}
                </label>
                <InputNumber
                  id="calc-stream-fps"
                  min={1}
                  max={120}
                  step={1}
                  value={normalizedInput.streamFps}
                  onChange={(val) => updateInput('streamFps', Number(val ?? 25))}
                  suffix="FPS"
                  style={{ width: '100%' }}
                />
              </div>

              <div className="gpu-calc-field gpu-calc-field--full">
                <label className="gpu-calc-field__label" htmlFor="calc-resolution-preset">
                  {tr('视频流分辨率')}
                </label>
                <div className="gpu-calc-resolution-row">
                  <Select
                    id="calc-resolution-preset"
                    value={currentResolutionId}
                    onChange={(presetId) => {
                      const found = RESOLUTION_PRESETS.find((r) => r.id === presetId);
                      if (found) {
                        setInput((prev) => ({
                          ...prev,
                          width: found.width,
                          height: found.height,
                        }));
                      }
                    }}
                    options={[
                      ...RESOLUTION_PRESETS.map((r) => ({ value: r.id, label: r.label })),
                      { value: 'custom', label: tr('自定义分辨率') },
                    ]}
                  />
                  <div className="gpu-calc-resolution-custom">
                    <InputNumber
                      aria-label={tr('分辨率宽度')}
                      min={320}
                      max={7680}
                      step={16}
                      value={normalizedInput.width}
                      onChange={(val) => updateInput('width', Number(val ?? 1920))}
                    />
                    <span className="gpu-calc-resolution-sep" aria-hidden="true">
                      ×
                    </span>
                    <InputNumber
                      aria-label={tr('分辨率高度')}
                      min={240}
                      max={4320}
                      step={16}
                      value={normalizedInput.height}
                      onChange={(val) => updateInput('height', Number(val ?? 1080))}
                    />
                  </div>
                </div>
              </div>

              <div className="gpu-calc-field gpu-calc-field--full">
                <span className="gpu-calc-field__label">{tr('视频编码格式')}</span>
                <Radio.Group
                  className="gpu-calc-radio-group"
                  optionType="button"
                  buttonStyle="solid"
                  value={normalizedInput.codec}
                  onChange={(e) => updateInput('codec', e.target.value as VideoCodec)}
                  options={[
                    { label: 'H.264 (AVC)', value: 'h264' },
                    { label: 'H.265 (HEVC)', value: 'h265' },
                    { label: 'AV1', value: 'av1' },
                  ]}
                />
                {normalizedInput.codec === 'av1' ? (
                  <span className="gpu-calc-field__hint is-warning">
                    {tr('注意：H200 / H100 / A100 / A30 / T4 缺少 AV1 硬解引擎，硬解模式下将标记为不支持。')}
                  </span>
                ) : null}
                {!summary.pipelineCompatibility.supported ? (
                  <span className="gpu-calc-field__hint is-danger" role="alert">
                    {trf(
                      '项目链路提示：当前项目视频链路（video_probe / decoder_worker / 各平台解码器）尚未接入 __VAR0__，已排除出可部署推荐；下方仅保留芯片理论吞吐、理论卡数与软解核数换算供规划参考。',
                      [CODEC_LABELS[normalizedInput.codec]],
                    )}
                  </span>
                ) : null}
                {normalizedInput.decodeMode !== 'cpu_software' &&
                normalizedInput.codec === 'h264' &&
                (normalizedInput.width > 4096 || normalizedInput.height > 4096) ? (
                  <span className="gpu-calc-field__hint is-warning">
                    {tr(
                      '注意：Turing / Ampere / Ada / Hopper 及 Jetson Orin 的 H.264 单路硬解上限为 4096×4096，8K H.264 仅 RTX 50 (Blackwell) 或 RK3588 (≤7680×4320) 支持硬解。',
                    )}
                  </span>
                ) : null}
              </div>
            </div>
          </div>

          {/* 分组 2：AI 模型与推理参数 */}
          <div className="gpu-calc-panel">
            <div className="gpu-calc-panel__head">
              <div className="gpu-calc-panel__icon" aria-hidden="true">
                <ExperimentOutlined />
              </div>
              <div>
                <h3 className="gpu-calc-panel__title">{tr('AI 模型与推理参数')}</h3>
                <p className="gpu-calc-panel__desc">
                  {tr('按单帧 GFLOPs、推理输入边长、抽帧频率与量化精度核算 Dense 算力')}
                </p>
              </div>
            </div>

            <div className="gpu-calc-form-grid">
              <div className="gpu-calc-field gpu-calc-field--full">
                <label className="gpu-calc-field__label" htmlFor="calc-model-preset">
                  {tr('AI 检测 / 编排模型')}
                </label>
                <Select
                  id="calc-model-preset"
                  value={normalizedInput.modelId}
                  onChange={(val) => updateInput('modelId', val)}
                  options={MODEL_PRESETS.map((item) => ({
                    value: item.id,
                    label: isEnglish ? item.nameEn : item.name,
                  }))}
                />
                <span className="gpu-calc-field__hint">
                  {isEnglish ? model.descriptionEn : model.description}
                </span>
              </div>

              {normalizedInput.modelId === 'custom' ? (
                <div className="gpu-calc-field gpu-calc-field--full">
                  <label className="gpu-calc-field__label" htmlFor="calc-custom-gflops">
                    {tr('自定义单帧计算量（640×640 基准）')}
                  </label>
                  <InputNumber
                    id="calc-custom-gflops"
                    min={0.5}
                    max={2000}
                    step={1}
                    value={normalizedInput.customGflops}
                    onChange={(val) => updateInput('customGflops', Number(val ?? 50))}
                    suffix="GFLOPs"
                    style={{ width: '100%' }}
                  />
                </div>
              ) : null}

              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-input-size">
                  {tr('推理输入边长')}
                </label>
                <Select
                  id="calc-input-size"
                  value={
                    INPUT_SIZE_OPTIONS.includes(
                      normalizedInput.inputSize as (typeof INPUT_SIZE_OPTIONS)[number],
                    )
                      ? normalizedInput.inputSize
                      : undefined
                  }
                  placeholder={`${normalizedInput.inputSize}×${normalizedInput.inputSize}`}
                  onChange={(val) => updateInput('inputSize', Number(val))}
                  options={INPUT_SIZE_OPTIONS.map((size) => ({
                    value: size,
                    label: `${size}×${size} px`,
                  }))}
                />
              </div>

              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-infer-fps">
                  {tr('每路抽帧推理 FPS')}
                </label>
                <InputNumber
                  id="calc-infer-fps"
                  min={0.1}
                  max={120}
                  step={0.5}
                  value={normalizedInput.inferFps}
                  onChange={(val) => updateInput('inferFps', Number(val ?? 5))}
                  suffix="FPS"
                  style={{ width: '100%' }}
                />
              </div>

              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-model-multiplier">
                  {tr('每路串联/并行模型倍率')}
                </label>
                <InputNumber
                  id="calc-model-multiplier"
                  min={1}
                  max={20}
                  step={0.5}
                  value={normalizedInput.modelMultiplier}
                  onChange={(val) => updateInput('modelMultiplier', Number(val ?? 1))}
                  suffix="×"
                  style={{ width: '100%' }}
                />
              </div>

              <div className="gpu-calc-field">
                <span className="gpu-calc-field__label">{tr('推理量化精度')}</span>
                <Radio.Group
                  className="gpu-calc-radio-group"
                  optionType="button"
                  buttonStyle="solid"
                  value={normalizedInput.precision}
                  onChange={(e) => updateInput('precision', e.target.value as ComputePrecision)}
                  options={[
                    { label: 'FP16 (TFLOPS)', value: 'fp16' },
                    { label: 'INT8 (TOPS)', value: 'int8' },
                  ]}
                />
              </div>
            </div>
          </div>

          {/* 分组 3：视频解码策略 */}
          <div className="gpu-calc-panel">
            <div className="gpu-calc-panel__head">
              <div className="gpu-calc-panel__icon" aria-hidden="true">
                <DesktopOutlined />
              </div>
              <div>
                <h3 className="gpu-calc-panel__title">{tr('视频解码策略')}</h3>
                <p className="gpu-calc-panel__desc">
                  {tr('独立核算硬解引擎并发通道，支持低频关键帧抽帧与 CPU 软解策略')}
                </p>
              </div>
            </div>

            <div className="gpu-calc-form-grid">
              <div className="gpu-calc-field gpu-calc-field--full">
                <span className="gpu-calc-field__label">{tr('解码执行方式')}</span>
                <Radio.Group
                  className="gpu-calc-radio-group gpu-calc-radio-group--wrap"
                  optionType="button"
                  buttonStyle="solid"
                  value={normalizedInput.decodeMode}
                  onChange={(e) => updateInput('decodeMode', e.target.value as DecodeMode)}
                  options={[
                    { label: tr('全帧硬解'), value: 'hardware_full' },
                    { label: tr('仅关键帧硬解'), value: 'hardware_keyframe' },
                    { label: tr('纯 CPU 软解'), value: 'cpu_software' },
                  ]}
                />
              </div>

              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-gop-seconds">
                  {tr('关键帧间隔 GOP（秒）')}
                </label>
                <InputNumber
                  id="calc-gop-seconds"
                  min={0.25}
                  max={30}
                  step={0.5}
                  disabled={normalizedInput.decodeMode !== 'hardware_keyframe'}
                  value={normalizedInput.gopSeconds}
                  onChange={(val) => updateInput('gopSeconds', Number(val ?? 2))}
                  suffix={tr('秒')}
                  style={{ width: '100%' }}
                />
              </div>

              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-decode-complexity">
                  {tr('码流编码复杂度')}
                </label>
                <Select
                  id="calc-decode-complexity"
                  value={normalizedInput.decodeComplexity}
                  onChange={(val) => updateInput('decodeComplexity', Number(val))}
                  options={[
                    { value: 0.8, label: tr('0.8×（低码率静态画面）') },
                    { value: 1.0, label: tr('1.0×（标准安防码流）') },
                    { value: 1.2, label: tr('1.2×（高码率复杂运动）') },
                  ]}
                />
              </div>

              {normalizedInput.decodeMode === 'hardware_keyframe' ? (
                <div className="gpu-calc-field gpu-calc-field--full">
                  <label className="gpu-calc-field__label" htmlFor="calc-keyframe-backend-policy">
                    {tr('关键帧硬解后端策略')}
                  </label>
                  <Select<KeyframeDecodeBackendPolicy>
                    id="calc-keyframe-backend-policy"
                    value={keyframeBackendPolicy}
                    onChange={(val) => updateInput('keyframeDecodeBackendPolicy', val)}
                    options={[
                      {
                        value: 'platform_default',
                        label: tr('按系统默认后端（CUVID / Jetson 全帧硬解，RKMPP 跳帧）'),
                      },
                      {
                        value: 'skip_frame_capable',
                        label: tr('指定硬解前过滤非关键帧后端（全平台启用跳帧折减）'),
                      },
                    ]}
                  />
                </div>
              ) : null}

              <div className="gpu-calc-field gpu-calc-field--full">
                <div className="gpu-calc-inline-metric">
                  <span>{tr('当前单路等效解码负载')}</span>
                  <strong className="gpu-calc-mono">
                    {trf('__VAR0__ × 1080p30', [summary.decodeEquivPerStream.toFixed(3)])}
                  </strong>
                  {normalizedInput.decodeMode === 'hardware_keyframe' ? (
                    !isSkipFrameBackendPolicy &&
                    summary.skipFrameDecodeEquivPerStream !== null ? (
                      <span className="gpu-calc-inline-metric__sub">
                        {trf(
                          '（默认 CUVID / Jetson 全帧核算；硬解前跳帧后端如 RKMPP 折算系数 __VAR0__% → __VAR1__ × 1080p30）',
                          [
                            (summary.keyframeLoadFactor * 100).toFixed(1),
                            summary.skipFrameDecodeEquivPerStream.toFixed(3),
                          ],
                        )}
                      </span>
                    ) : (
                      <span className="gpu-calc-inline-metric__sub">
                        {trf('（硬解前跳帧折算系数 __VAR0__%，较全帧下降 __VAR1__%）', [
                          (summary.keyframeLoadFactor * 100).toFixed(1),
                          ((1 - summary.keyframeLoadFactor) * 100).toFixed(1),
                        ])}
                      </span>
                    )
                  ) : normalizedInput.decodeMode === 'cpu_software' ? (
                    <span className="gpu-calc-inline-metric__sub">
                      {trf('（不占 GPU 硬解引擎，约需 __VAR0__ 物理核 CPU）', [
                        summary.softwareDecodeTotalCpuCores,
                      ])}
                    </span>
                  ) : null}
                </div>
                {normalizedInput.decodeMode === 'hardware_keyframe' ? (
                  <span className="gpu-calc-field__hint is-warning">
                    {!isSkipFrameBackendPolicy
                      ? tr(
                          '后端能力提示：系统默认 ffmpeg_nvdec（CUVID 解码回调仍提交非关键帧，帧率过滤在硬解之后）与 Jetson jetson_gst（nvv4l2decoder）均按全帧硬解负载与完整解码表面核算（单独保留低频抽帧对 AI 推理算力的折减），默认仅 RKMPP (rk_mpp) 支持硬解前跳帧。',
                        )
                      : tr(
                          '后端能力提示：当前按支持硬解前过滤非关键帧的解码后端核算，所有兼容平台均启用关键帧解码负载与 0.55× 解码表面显存折减。',
                        )}
                  </span>
                ) : null}
                {summary.frameSupplyConflict ? (
                  <span
                    className="gpu-calc-field__hint is-warning gpu-calc-conflict-inline"
                    role="alert"
                  >
                    <WarningOutlined aria-hidden="true" />
                    <span>
                      {isEnglish
                        ? `${summary.frameSupplyConflict.reasonEn} ${summary.frameSupplyConflict.suggestionEn}`
                        : `${summary.frameSupplyConflict.reason} ${summary.frameSupplyConflict.suggestion}`}
                    </span>
                  </span>
                ) : summary.partialFrameSupplyConflict ? (
                  <span
                    className="gpu-calc-field__hint is-warning gpu-calc-conflict-inline"
                    role="status"
                  >
                    <WarningOutlined aria-hidden="true" />
                    <span>
                      {trf(
                        '局部后端帧供给冲突（__VAR0__ 款）：默认策略下支持硬解前跳帧的 RKMPP 后端关键帧供给上限为 __VAR1__ FPS（低于请求的 __VAR2__ FPS），已标记超限；按全帧硬解核算的 NVIDIA CUVID 与 Jetson 平台按视频源帧率 __VAR3__ FPS 校验，仍可正常推荐。',
                        [
                          summary.frameSupplyConflictCount,
                          summary.partialFrameSupplyConflict.maxAvailableFps,
                          summary.partialFrameSupplyConflict.requestedInferFps,
                          summary.partialFrameSupplyConflict.streamFps,
                        ],
                      )}
                    </span>
                  </span>
                ) : null}
              </div>
            </div>
          </div>

          {/* 分组 4：工程效率与共享内存系数 */}
          <div className="gpu-calc-panel">
            <div className="gpu-calc-panel__head">
              <div className="gpu-calc-panel__icon" aria-hidden="true">
                <ControlOutlined />
              </div>
              <div>
                <h3 className="gpu-calc-panel__title">{tr('工程效率与共享内存系数')}</h3>
                <p className="gpu-calc-panel__desc">
                  {tr('贴合生产环境的算力折损、显存安全水位与 RingBuffer 缓冲深度')}
                </p>
              </div>
            </div>

            <div className="gpu-calc-sliders">
              <div className="gpu-calc-slider-row">
                <div className="gpu-calc-slider-row__head">
                  <span>{tr('算力有效利用率')}</span>
                  <strong className="gpu-calc-mono">
                    {Math.round(normalizedInput.computeUtilization * 100)}%
                  </strong>
                </div>
                <Slider
                  min={20}
                  max={95}
                  step={5}
                  value={Math.round(normalizedInput.computeUtilization * 100)}
                  onChange={(val) => updateInput('computeUtilization', val / 100)}
                />
              </div>

              <div className="gpu-calc-slider-row">
                <div className="gpu-calc-slider-row__head">
                  <span>{tr('多路 Batch 并行效率')}</span>
                  <strong className="gpu-calc-mono">
                    {Math.round(normalizedInput.batchEfficiency * 100)}%
                  </strong>
                </div>
                <Slider
                  min={30}
                  max={100}
                  step={5}
                  value={Math.round(normalizedInput.batchEfficiency * 100)}
                  onChange={(val) => updateInput('batchEfficiency', val / 100)}
                />
              </div>

              <div className="gpu-calc-slider-row">
                <div className="gpu-calc-slider-row__head">
                  <span>{tr('前后处理开销占比')}</span>
                  <strong className="gpu-calc-mono">
                    {Math.round(normalizedInput.postProcessOverhead * 100)}%
                  </strong>
                </div>
                <Slider
                  min={0}
                  max={50}
                  step={5}
                  value={Math.round(normalizedInput.postProcessOverhead * 100)}
                  onChange={(val) => updateInput('postProcessOverhead', val / 100)}
                />
              </div>

              <div className="gpu-calc-slider-row">
                <div className="gpu-calc-slider-row__head">
                  <span>{tr('显存 / 内存安全水位上限')}</span>
                  <strong className="gpu-calc-mono">
                    {Math.round(normalizedInput.vramSafetyRatio * 100)}%
                  </strong>
                </div>
                <Slider
                  min={50}
                  max={95}
                  step={5}
                  value={Math.round(normalizedInput.vramSafetyRatio * 100)}
                  onChange={(val) => updateInput('vramSafetyRatio', val / 100)}
                />
              </div>
            </div>

            <div className="gpu-calc-panel__shm-grid">
              <div className="gpu-calc-field">
                <label className="gpu-calc-field__label" htmlFor="calc-ringbuffer-slots">
                  {tr('RingBuffer 缓冲槽位数（帧）')}
                </label>
                <InputNumber
                  id="calc-ringbuffer-slots"
                  min={1}
                  max={1800}
                  step={5}
                  value={normalizedInput.ringBufferSlots}
                  onChange={(val) => updateInput('ringBufferSlots', Number(val ?? 30))}
                  suffix={tr('帧')}
                  style={{ width: '100%' }}
                />
              </div>

              <div className="gpu-calc-field">
                <span className="gpu-calc-field__label">{tr('RingBuffer 像素格式')}</span>
                <Radio.Group
                  className="gpu-calc-radio-group"
                  optionType="button"
                  buttonStyle="solid"
                  value={normalizedInput.shmPixelFormat ?? 'nv12'}
                  onChange={(e) => updateInput('shmPixelFormat', e.target.value as ShmPixelFormat)}
                  options={[
                    { label: tr('NV12 (1.5B/px)'), value: 'nv12' },
                    { label: tr('BGR24 (3B/px)'), value: 'bgr24' },
                  ]}
                />
              </div>
            </div>

            <div className="gpu-calc-inline-metric">
              <span>{tr('综合有效算力系数')}</span>
              <strong className="gpu-calc-mono">
                {(summary.effectiveComputeEfficiency * 100).toFixed(1)}%
              </strong>
              <span className="gpu-calc-inline-metric__sub">
                {trf('· 单路 RingBuffer(__VAR0__) 约 __VAR1__ GiB（含 25% 余量）', [
                  summary.hostSharedMemory.pixelFormat.toUpperCase(),
                  summary.hostSharedMemory.perStreamRecommendedGB.toFixed(3),
                ])}
              </span>
            </div>
          </div>
        </div>
      </section>

      {/* 全局负载摘要条（深色结构锚点） */}
      <section className="gpu-calc-section" aria-label={tr('全局业务负载摘要与选型推荐')}>
        <div className="gpu-calc-summary-strip">
          <div className="gpu-calc-summary-strip__item">
            <span className="gpu-calc-summary-strip__eyebrow">TOTAL AI DEMAND</span>
            <div className="gpu-calc-summary-strip__label">{tr('AI 推理总算力需求')}</div>
            <div className="gpu-calc-summary-strip__value">
              <span className="gpu-calc-mono">{summary.totalAiDemand.toFixed(2)}</span>
              <span className="gpu-calc-summary-strip__unit">{summary.aiUnit}</span>
            </div>
            <div className="gpu-calc-summary-strip__sub">
              {trf('单帧 __VAR0__ GFLOPs · 单路 __VAR1__ __VAR2__', [
                summary.frameGflops.toFixed(1),
                summary.aiPerStreamDemand.toFixed(3),
                summary.aiUnit,
              ])}
            </div>
          </div>

          <div className="gpu-calc-summary-strip__item">
            <span className="gpu-calc-summary-strip__eyebrow">DECODE EQUIVALENT</span>
            <div className="gpu-calc-summary-strip__label">{tr('等效 1080p30 解码总负载')}</div>
            <div className="gpu-calc-summary-strip__value">
              <span className="gpu-calc-mono">{summary.totalDecodeEquiv1080p30.toFixed(1)}</span>
              <span className="gpu-calc-summary-strip__unit">{tr('等效路')}</span>
            </div>
            <div className="gpu-calc-summary-strip__sub">
              {normalizedInput.decodeMode === 'hardware_keyframe'
                ? !isSkipFrameBackendPolicy &&
                  summary.skipFrameTotalDecodeEquiv1080p30 !== null
                  ? trf(
                      '__VAR0__ · 默认全帧 __VAR1__×/路 · 硬解前跳帧后端（RKMPP）折算 __VAR2__% 后 __VAR3__ 等效路',
                      [
                        CODEC_LABELS[normalizedInput.codec],
                        summary.decodeEquivPerStream.toFixed(2),
                        (summary.keyframeLoadFactor * 100).toFixed(1),
                        summary.skipFrameTotalDecodeEquiv1080p30.toFixed(1),
                      ],
                    )
                  : trf('__VAR0__ · 硬解前跳帧 · 单路 __VAR1__×（较全帧下降 __VAR2__%）', [
                      CODEC_LABELS[normalizedInput.codec],
                      summary.decodeEquivPerStream.toFixed(2),
                      ((1 - summary.keyframeLoadFactor) * 100).toFixed(1),
                    ])
                : trf('__VAR0__ · __VAR1__ · 单路 __VAR2__×', [
                    CODEC_LABELS[normalizedInput.codec],
                    getDecodeModeLabel(normalizedInput.decodeMode),
                    summary.decodeEquivPerStream.toFixed(2),
                  ])}
            </div>
          </div>

          <div className="gpu-calc-summary-strip__item">
            <span className="gpu-calc-summary-strip__eyebrow">CPU FALLBACK REF</span>
            <div className="gpu-calc-summary-strip__label">{tr('全量软解 CPU 核数参考')}</div>
            <div className="gpu-calc-summary-strip__value">
              <span className="gpu-calc-mono">{summary.softwareDecodeTotalCpuCores}</span>
              <span className="gpu-calc-summary-strip__unit">{tr('物理核')}</span>
            </div>
            <div className="gpu-calc-summary-strip__sub">
              {normalizedInput.decodeMode === 'cpu_software'
                ? tr('当前已切换为纯 CPU 软解模式，宿主机须预留对应核心')
                : normalizedInput.decodeMode === 'hardware_keyframe' &&
                    summary.keyframeSoftwareDecodeTotalCpuCores !== null
                  ? trf(
                      '切换纯 CPU 软解按全帧核算；若仅解关键帧 (-skip_frame nokey) 约需 __VAR0__ 核',
                      [summary.keyframeSoftwareDecodeTotalCpuCores],
                    )
                  : tr('硬件解码不足或缺少格式硬解时的宿主机软解参考基线')}
            </div>
          </div>

          <div className="gpu-calc-summary-strip__item">
            <span className="gpu-calc-summary-strip__eyebrow">RINGBUFFER /DEV/SHM</span>
            <div className="gpu-calc-summary-strip__label">{tr('RingBuffer 共享内存建议容量')}</div>
            <div className="gpu-calc-summary-strip__value">
              <span className="gpu-calc-mono">
                {summary.hostSharedMemory.recommendedGB.toFixed(2)}
              </span>
              <span className="gpu-calc-summary-strip__unit">GiB</span>
            </div>
            <div className="gpu-calc-summary-strip__sub">
              {summary.hostSharedMemory.pixelFormat === 'nv12'
                ? trf('当前 NV12 (1.5B/px，含 25% 余量) · BGR24 参考 __VAR0__ GiB', [
                    summary.hostSharedMemory.bgr24RecommendedGB.toFixed(2),
                  ])
                : trf('当前 BGR24 (3B/px，含 25% 余量) · 默认 NV12 参考 __VAR0__ GiB', [
                    summary.hostSharedMemory.nv12RecommendedGB.toFixed(2),
                  ])}
            </div>
          </div>
        </div>

        {/* 当前项目视频链路未接入当前编码格式警告 */}
        {!summary.pipelineCompatibility.supported ? (
          <Alert
            className="gpu-calc-conflict-alert"
            type="error"
            showIcon
            message={trf(
              '当前项目视频链路尚未接入 __VAR0__：已排除出可部署推荐（保留 __VAR1__ 款芯片理论换算参考）',
              [
                CODEC_LABELS[normalizedInput.codec],
                summary.pipelineCompatibility.theoreticalHardwareCount,
              ],
            )}
            description={
              <div className="gpu-calc-conflict-alert__body">
                <p>
                  {isEnglish
                    ? summary.pipelineCompatibility.reasonEn
                    : summary.pipelineCompatibility.reason}
                </p>
                <p className="gpu-calc-conflict-alert__suggestion">
                  {isEnglish
                    ? summary.pipelineCompatibility.suggestionEn
                    : summary.pipelineCompatibility.suggestion}
                </p>
              </div>
            }
          />
        ) : null}

        {/* 帧率供给冲突全局警告 */}
        {summary.frameSupplyConflict ? (
          <Alert
            className="gpu-calc-conflict-alert"
            type="warning"
            showIcon
            message={tr('帧率供给不足：已暂停可行选型推荐')}
            description={
              <div className="gpu-calc-conflict-alert__body">
                <p>
                  {isEnglish
                    ? summary.frameSupplyConflict.reasonEn
                    : summary.frameSupplyConflict.reason}
                </p>
                <p className="gpu-calc-conflict-alert__suggestion">
                  {isEnglish
                    ? summary.frameSupplyConflict.suggestionEn
                    : summary.frameSupplyConflict.suggestion}
                </p>
              </div>
            }
          />
        ) : summary.partialFrameSupplyConflict ? (
          <Alert
            className="gpu-calc-conflict-alert"
            type="info"
            showIcon
            message={trf(
              '部分后端关键帧供给不足（__VAR0__ 款已标记超限）：默认按全帧硬解核算的 NVIDIA CUVID 与 Jetson 平台仍正常输出可行推荐',
              [summary.frameSupplyConflictCount],
            )}
            description={
              <div className="gpu-calc-conflict-alert__body">
                <p>
                  {trf(
                    '默认策略下支持硬解前跳帧的 RKMPP 后端在 GOP=__VAR0__s 下每路仅供给 __VAR1__ FPS 新关键帧，低于请求的 __VAR2__ FPS 推理频率，已在对比表中标记超限；按全帧硬解核算的 NVIDIA CUVID 与 Jetson 平台按视频源帧率上限 __VAR3__ FPS 校验，正常参与下方推荐。',
                    [
                      summary.partialFrameSupplyConflict.gopSeconds,
                      summary.partialFrameSupplyConflict.maxAvailableFps,
                      summary.partialFrameSupplyConflict.requestedInferFps,
                      summary.partialFrameSupplyConflict.streamFps,
                    ],
                  )}
                </p>
                <p className="gpu-calc-conflict-alert__suggestion">
                  {isEnglish
                    ? summary.partialFrameSupplyConflict.suggestionEn
                    : summary.partialFrameSupplyConflict.suggestion}
                </p>
              </div>
            }
          />
        ) : null}

        {/* 三类智能选型推荐卡 */}
        <div className="gpu-calc-recommendations">
          {recommendationList.map(({ tier, item }) => {
            const meta = getRecommendationMeta(tier);
            if (!item) {
              const conflict = summary.frameSupplyConflict;
              const pipelineBlocked = !summary.pipelineCompatibility.supported;
              return (
                <div key={tier} className="gpu-calc-rec-card gpu-calc-rec-card--empty">
                  <div className="gpu-calc-rec-card__head">
                    <div>
                      <span className="gpu-calc-eyebrow">{meta.eyebrow}</span>
                      <h3 className="gpu-calc-rec-card__title">{meta.title}</h3>
                    </div>
                    <StatusBadge
                      tone={conflict ? 'warning' : 'danger'}
                      showIcon={false}
                      text={
                        conflict
                          ? tr('参数冲突·已暂停')
                          : pipelineBlocked
                            ? tr('当前项目无法接入')
                            : tr('暂无可用方案')
                      }
                    />
                  </div>
                  <p className="gpu-calc-rec-card__reason">
                    {conflict
                      ? isEnglish
                        ? `${conflict.reasonEn} ${conflict.suggestionEn}`
                        : `${conflict.reason} ${conflict.suggestion}`
                      : pipelineBlocked
                        ? trf(
                            '当前项目视频链路在编码探测阶段（软解兜底之前）即拒绝 __VAR0__，因此不输出可部署推荐（芯片理论可承载 __VAR1__ 款）；请在下方硬件对比表中查看芯片理论吞吐、理论卡数与 CPU 软解换算参考。',
                            [
                              CODEC_LABELS[normalizedInput.codec],
                              summary.pipelineCompatibility.theoreticalHardwareCount,
                            ],
                          )
                        : tr(
                            '当前参数组合下暂无满足全部三维度的硬件，建议切换量化精度、编码格式或开启关键帧抽帧。',
                          )}
                  </p>
                </div>
              );
            }

            const ev = item.evaluation;
            const bottleneckMeta = getBottleneckMeta(ev.bottleneck, normalizedInput.codec);

            return (
              <div
                key={tier}
                className={`gpu-calc-rec-card gpu-calc-rec-card--${tier}`}
              >
                <div className="gpu-calc-rec-card__head">
                  <div>
                    <span className="gpu-calc-eyebrow">{meta.eyebrow}</span>
                    <h3 className="gpu-calc-rec-card__title">{meta.title}</h3>
                  </div>
                  <StatusBadge
                    size="small"
                    tone={bottleneckMeta.tone}
                    showIcon={false}
                    text={bottleneckMeta.label}
                  />
                </div>

                <div className="gpu-calc-rec-card__hw-row">
                  <strong className="gpu-calc-rec-card__hw-name">
                    {getHardwareDisplayName(ev.hardware, isEnglish)}
                  </strong>
                  <span className="gpu-calc-chip">
                    {getCategoryLabel(ev.hardware.category)}
                  </span>
                </div>

                <div className="gpu-calc-rec-card__metrics">
                  <div className="gpu-calc-rec-card__metric">
                    <span>{tr('建议卡数')}</span>
                    <strong className="gpu-calc-mono">
                      {trf('__VAR0__ 卡', [ev.recommendedCards])}
                    </strong>
                  </div>
                  <div className="gpu-calc-rec-card__metric">
                    <span>{tr('单卡上限')}</span>
                    <strong className="gpu-calc-mono">
                      {trf('__VAR0__ 路', [ev.effectiveMaxStreams])}
                    </strong>
                  </div>
                  <div className="gpu-calc-rec-card__metric">
                    <span>{tr('总功耗')}</span>
                    <strong className="gpu-calc-mono">{ev.totalTdpWatts} W</strong>
                  </div>
                  <div className="gpu-calc-rec-card__metric">
                    <span>{tr('单路功耗')}</span>
                    <strong className="gpu-calc-mono">{ev.wattsPerStream} W</strong>
                  </div>
                </div>

                <p className="gpu-calc-rec-card__reason">
                  {isEnglish ? item.reasonEn : item.reason}
                </p>

                <div className="gpu-calc-rec-card__footer">
                  <AppButton
                    variant="text"
                    tone="info"
                    size="small"
                    onClick={() => focusHardwareRow(ev.hardware.id)}
                  >
                    {tr('查看公式拆解')}
                  </AppButton>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* 硬件对比筛选工具栏与主表 */}
      <section className="gpu-calc-section" aria-label={tr('硬件算力与解码对比表')}>
        <div className="gpu-calc-section__head">
          <div>
            <span className="gpu-calc-eyebrow">HARDWARE COMPARISON MATRIX</span>
            <h2 className="gpu-calc-section__title">{tr('硬件三维度承载能力对比')}</h2>
          </div>
          <span className="gpu-calc-section__hint">
            {tr('点击任意硬件行可展开 AI 推理、视频解码、显存与共享内存四步代入公式明细')}
          </span>
        </div>

        <AppToolbar
          className="gpu-calc-toolbar"
          summary={
            <span className="gpu-calc-mono">
              {trf('显示 __VAR0__ / __VAR1__ 款硬件', [
                filteredEvaluations.length,
                evaluations.length,
              ])}
            </span>
          }
          actions={
            <Space size={8} wrap>
              <Select<SortBy>
                className="gpu-calc-sort-select"
                aria-label={tr('排序方式')}
                value={sortBy}
                onChange={setSortBy}
                options={[
                  { value: 'cards', label: tr('按建议卡数（从少到多）') },
                  { value: 'maxStreams', label: tr('按单卡承载上限（从高到低）') },
                  { value: 'tdp', label: tr('按总功耗（从低到高）') },
                  { value: 'compute', label: tr('按 Dense 算力（从高到低）') },
                  { value: 'decode', label: tr('按硬解能力（从高到低）') },
                ]}
              />
              {hasActiveFilters ? (
                <AppButton variant="outline" tone="neutral" onClick={handleClearFilters}>
                  {tr('清空筛选')}
                </AppButton>
              ) : null}
            </Space>
          }
        >
          <div className="gpu-calc-toolbar__filters">
            <Radio.Group
              className="gpu-calc-category-tabs"
              optionType="button"
              buttonStyle="solid"
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value as CategoryFilter)}
              options={[
                { label: trf('全部 (__VAR0__)', [categoryCounts.all]), value: 'all' },
                {
                  label: trf('数据中心 (__VAR0__)', [categoryCounts.datacenter]),
                  value: 'datacenter',
                },
                {
                  label: trf('消费级 (__VAR0__)', [categoryCounts.consumer]),
                  value: 'consumer',
                },
                {
                  label: trf('边缘平台 (__VAR0__)', [categoryCounts.edge]),
                  value: 'edge',
                },
              ]}
            />

            <Input
              className="gpu-calc-search-input"
              allowClear
              prefix={<SearchOutlined aria-hidden="true" />}
              placeholder={tr('搜索型号、架构、NVDEC / RKMPP')}
              value={searchKeyword}
              onChange={(e) => setSearchKeyword(e.target.value)}
            />

            <label className="gpu-calc-toggle-filter">
              <Switch checked={compatibleOnly} onChange={setCompatibleOnly} size="small" />
              <span>{tr('仅显示兼容硬件')}</span>
            </label>
          </div>
        </AppToolbar>

        {filteredEvaluations.length === 0 ? (
          <div className="gpu-calc-table-card">
            <AppEmptyState
              title={tr('未找到匹配的硬件方案')}
              description={tr('请尝试切换硬件分类、清空搜索关键词或关闭“仅显示兼容硬件”开关。')}
              action={
                <AppButton variant="outline" tone="neutral" onClick={handleClearFilters}>
                  {tr('重置筛选条件')}
                </AppButton>
              }
            />
          </div>
        ) : (
          <div className="gpu-calc-table-card">
            <div className="gpu-calc-table-scroll">
              <table className="gpu-calc-table">
                <thead>
                  <tr>
                    <th className="col-hw">{tr('硬件型号与架构')}</th>
                    <th className="col-vram">{tr('显存 / 内存')}</th>
                    <th className="col-compute">
                      {trf('Dense 算力 (__VAR0__)', [normalizedInput.precision.toUpperCase()])}
                    </th>
                    <th className="col-decode-spec">{tr('硬解引擎与格式支持')}</th>
                    <th className="col-dimensions">{tr('三维度单卡承载（短板高亮）')}</th>
                    <th className="col-bottleneck">{tr('主导瓶颈')}</th>
                    <th className="col-cards">{tr('建议卡数 / 总功耗')}</th>
                    <th className="col-cpu">{tr('CPU 软解兜底')}</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredEvaluations.map((ev) => {
                    const hw = ev.hardware;
                    const hwDisplayName = getHardwareDisplayName(hw, isEnglish);
                    const decodeSpecText = getDecodeSpecText(hw, isEnglish);
                    const expanded = expandedIds.includes(hw.id);
                    const bottleneckMeta = getBottleneckMeta(ev.bottleneck, normalizedInput.codec);
                    const activeRowBottleneck =
                      ev.bottleneck === 'pipeline_unsupported_codec'
                        ? ev.theoreticalBottleneck
                        : ev.bottleneck;
                    const primaryCompute =
                      normalizedInput.precision === 'int8'
                        ? `${hw.int8Tops} TOPS`
                        : `${hw.fp16Tflops} TFLOPS`;
                    const secondaryCompute =
                      normalizedInput.precision === 'int8'
                        ? `FP16 ${hw.fp16Tflops} TFLOPS`
                        : `INT8 ${hw.int8Tops} TOPS`;

                    return (
                      <React.Fragment key={hw.id}>
                        <tr
                          id={`gpu-calc-row-${hw.id}`}
                          className={`gpu-calc-row ${expanded ? 'is-expanded' : ''} ${
                            !ev.supported ? 'is-unsupported' : ''
                          }`}
                          onClick={() => toggleExpandRow(hw.id)}
                        >
                          <td className="col-hw">
                            <div className="gpu-calc-hw-cell">
                              <button
                                type="button"
                                className="gpu-calc-expand-btn"
                                aria-expanded={expanded}
                                aria-label={
                                  expanded
                                    ? trf('收起 __VAR0__ 计算明细', [hwDisplayName])
                                    : trf('展开 __VAR0__ 计算明细', [hwDisplayName])
                                }
                                onClick={(e) => {
                                  e.stopPropagation();
                                  toggleExpandRow(hw.id);
                                }}
                              >
                                {expanded ? <DownOutlined /> : <RightOutlined />}
                              </button>
                              <div className="gpu-calc-hw-cell__info">
                                <div className="gpu-calc-hw-cell__name-row">
                                  <span className="gpu-calc-hw-cell__name">{hwDisplayName}</span>
                                </div>
                                <div className="gpu-calc-hw-cell__meta">
                                  <span className={`gpu-calc-cat-tag is-${hw.category}`}>
                                    {getCategoryLabel(hw.category)}
                                  </span>
                                  <span>{hw.architecture}</span>
                                  <span className="gpu-calc-mono">{hw.tdpWatts}W TDP</span>
                                </div>
                              </div>
                            </div>
                          </td>

                          <td className="col-vram">
                            <div className="gpu-calc-vram-cell">
                              <strong className="gpu-calc-mono">{hw.vramGB} GB</strong>
                              <span className="gpu-calc-cell-sub">
                                {ev.vram.chipCount > 1
                                  ? trf('__VAR0__×__VAR1__GB 独立多芯', [
                                      ev.vram.chipCount,
                                      ev.vram.perChipTotalGB,
                                    ])
                                  : hw.isUnifiedMemory
                                    ? tr('统一内存（含 SHM）')
                                    : tr('独立显存')}
                              </span>
                            </div>
                          </td>

                          <td className="col-compute">
                            <div className="gpu-calc-compute-cell">
                              <strong className="gpu-calc-mono">{primaryCompute}</strong>
                              <span className="gpu-calc-cell-sub gpu-calc-mono">
                                {secondaryCompute}
                              </span>
                            </div>
                          </td>

                          <td className="col-decode-spec">
                            <div className="gpu-calc-decode-spec">
                              <span className="gpu-calc-decode-spec__engine">
                                {decodeSpecText}
                              </span>
                              <div className="gpu-calc-codec-list">
                                {(['h264', 'h265', 'av1'] as const).map((codec) => {
                                  const supportedCodec = hw.codecSupport[codec];
                                  const cap = hw.decodeCapacity1080p30[codec];
                                  const maxRes = hw.decodeMaxResolution?.[codec] ?? null;
                                  const isSelectedCodec = normalizedInput.codec === codec;
                                  const pipelineCodecOk = hw.pipelineCodecSupport[codec];
                                  const pipelineCodecText = pipelineCodecOk
                                    ? tr('当前项目链路已接入')
                                    : tr('当前项目链路未接入');
                                  return (
                                    <Tooltip
                                      key={codec}
                                      title={
                                        supportedCodec
                                          ? maxRes
                                            ? trf(
                                                '__VAR0__ 1080p30 芯片硬解基线：__VAR1__ 路（单路硬解上限 __VAR2__×__VAR3__）；__VAR4__',
                                                [
                                                  CODEC_LABELS[codec],
                                                  cap,
                                                  maxRes.maxWidth,
                                                  maxRes.maxHeight,
                                                  pipelineCodecText,
                                                ],
                                              )
                                            : trf(
                                                '__VAR0__ 1080p30 芯片硬解基线：__VAR1__ 路；__VAR2__',
                                                [CODEC_LABELS[codec], cap, pipelineCodecText],
                                              )
                                          : trf('芯片不支持 __VAR0__ 硬件解码；__VAR1__', [
                                              CODEC_LABELS[codec],
                                              pipelineCodecText,
                                            ])
                                      }
                                    >
                                      <span
                                        className={`gpu-calc-codec-pill ${
                                          supportedCodec ? 'is-supported' : 'is-missing'
                                        } ${isSelectedCodec ? 'is-selected' : ''}`}
                                      >
                                        {supportedCodec ? (
                                          <CheckCircleOutlined aria-hidden="true" />
                                        ) : (
                                          <CloseCircleOutlined aria-hidden="true" />
                                        )}
                                        <span>{CODEC_LABELS[codec]}</span>
                                        {supportedCodec ? (
                                          <span className="gpu-calc-mono">{cap}</span>
                                        ) : null}
                                      </span>
                                    </Tooltip>
                                  );
                                })}
                              </div>
                              {!ev.pipelineSupported ? (
                                <span className="gpu-calc-field__hint is-danger">
                                  {hw.codecSupport[normalizedInput.codec]
                                    ? trf('芯片支持 __VAR0__ 硬解 · 当前项目无法接入', [
                                        CODEC_LABELS[normalizedInput.codec],
                                      ])
                                    : trf('芯片无 __VAR0__ 硬解 · 当前项目亦未接入', [
                                        CODEC_LABELS[normalizedInput.codec],
                                      ])}
                                </span>
                              ) : null}
                              {ev.decode.resolutionUnsupported ? (
                                <span className="gpu-calc-field__hint is-warning">
                                  {ev.decode.maxCodecResolution
                                    ? trf(
                                        '输入 __VAR0__×__VAR1__ 超出 __VAR2__ 硬解上限 __VAR3__×__VAR4__',
                                        [
                                          normalizedInput.width,
                                          normalizedInput.height,
                                          CODEC_LABELS[normalizedInput.codec],
                                          ev.decode.maxCodecResolution.maxWidth,
                                          ev.decode.maxCodecResolution.maxHeight,
                                        ],
                                      )
                                    : trf('输入 __VAR0__×__VAR1__ 超出 __VAR2__ 硬解尺寸上限', [
                                        normalizedInput.width,
                                        normalizedInput.height,
                                        CODEC_LABELS[normalizedInput.codec],
                                      ])}
                                </span>
                              ) : null}
                              {ev.decode.keyframeFallbackToFullFrame ? (
                                <span className="gpu-calc-field__hint is-warning">
                                  {ev.decode.defaultBackend === 'ffmpeg_nvdec'
                                    ? tr('默认 ffmpeg_nvdec (CUVID) 硬解前不过滤非关键帧，已按全帧硬解与完整表面核算')
                                    : tr('默认 jetson_gst 不支持关键帧跳帧，已按全帧硬解与完整表面核算')}
                                </span>
                              ) : null}
                            </div>
                          </td>

                          <td className="col-dimensions">
                            <div className="gpu-calc-dims">
                              {/* AI 维度 */}
                              <div
                                className={`gpu-calc-dim-row ${
                                  activeRowBottleneck === 'ai' ? 'is-bottleneck' : ''
                                }`}
                              >
                                <span className="gpu-calc-dim-row__label">AI</span>
                                <div className="gpu-calc-dim-row__bar">
                                  <span
                                    className={`gpu-calc-dim-row__fill is-${getLoadBarTone(
                                      ev.ai.singleCardLoadPercent,
                                    )}`}
                                    style={{
                                      width: `${Math.min(100, ev.ai.singleCardLoadPercent ?? 0)}%`,
                                    }}
                                  />
                                </div>
                                <span className="gpu-calc-dim-row__val gpu-calc-mono">
                                  {trf('__VAR0__ 路', [ev.ai.maxStreams])}
                                </span>
                              </div>

                              {/* 解码维度 */}
                              <Tooltip
                                title={
                                  ev.decode.resolutionUnsupported && ev.decode.maxCodecResolution
                                    ? trf(
                                        '输入 __VAR0__×__VAR1__ 超出 __VAR2__ 硬解上限 __VAR3__×__VAR4__',
                                        [
                                          normalizedInput.width,
                                          normalizedInput.height,
                                          CODEC_LABELS[normalizedInput.codec],
                                          ev.decode.maxCodecResolution.maxWidth,
                                          ev.decode.maxCodecResolution.maxHeight,
                                        ],
                                      )
                                    : ev.decode.keyframeFallbackToFullFrame
                                      ? ev.decode.defaultBackend === 'ffmpeg_nvdec'
                                        ? tr('默认 ffmpeg_nvdec (CUVID) 硬解前不过滤非关键帧，已按全帧硬解负载与完整解码表面核算')
                                        : tr('jetson_gst 默认不支持仅关键帧跳帧硬解，已按全帧硬解负载与完整解码表面核算')
                                      : undefined
                                }
                              >
                                <div
                                  className={`gpu-calc-dim-row ${
                                    activeRowBottleneck === 'decode' ||
                                    ev.bottleneck === 'unsupported_codec' ||
                                    ev.bottleneck === 'unsupported_resolution'
                                      ? 'is-bottleneck'
                                      : ''
                                  }`}
                                >
                                  <span className="gpu-calc-dim-row__label">{tr('解码')}</span>
                                  <div className="gpu-calc-dim-row__bar">
                                    <span
                                      className={`gpu-calc-dim-row__fill is-${
                                        ev.decode.codecUnsupported ||
                                        ev.decode.resolutionUnsupported
                                          ? 'danger'
                                          : getLoadBarTone(ev.decode.singleCardLoadPercent)
                                      }`}
                                      style={{
                                        width:
                                          ev.decode.codecUnsupported ||
                                          ev.decode.resolutionUnsupported
                                            ? '100%'
                                            : ev.decode.mode === 'cpu_software'
                                              ? '0%'
                                              : `${Math.min(
                                                  100,
                                                  ev.decode.singleCardLoadPercent ?? 0,
                                                )}%`,
                                      }}
                                    />
                                  </div>
                                  <span className="gpu-calc-dim-row__val gpu-calc-mono">
                                    {ev.decode.mode === 'cpu_software'
                                      ? tr('CPU 软解')
                                      : ev.decode.codecUnsupported
                                        ? tr('不支持')
                                        : ev.decode.resolutionUnsupported
                                          ? tr('尺寸超限')
                                          : trf('__VAR0__ 路', [ev.decode.maxStreams ?? 0])}
                                  </span>
                                </div>
                              </Tooltip>

                              {/* 显存维度 */}
                              <div
                                className={`gpu-calc-dim-row ${
                                  activeRowBottleneck === 'vram' ? 'is-bottleneck' : ''
                                }`}
                              >
                                <span className="gpu-calc-dim-row__label">{tr('显存')}</span>
                                <div className="gpu-calc-dim-row__bar">
                                  <span
                                    className={`gpu-calc-dim-row__fill is-${getLoadBarTone(
                                      ev.vram.singleCardLoadPercent,
                                    )}`}
                                    style={{
                                      width: `${Math.min(100, ev.vram.singleCardLoadPercent ?? 0)}%`,
                                    }}
                                  />
                                </div>
                                <span className="gpu-calc-dim-row__val gpu-calc-mono">
                                  {trf('__VAR0__ 路', [ev.vram.maxStreams])}
                                </span>
                              </div>
                            </div>
                          </td>

                          <td className="col-bottleneck">
                            <StatusBadge
                              size="small"
                              tone={bottleneckMeta.tone}
                              showIcon={false}
                              text={bottleneckMeta.label}
                            />
                          </td>

                          <td className="col-cards">
                            {ev.supported && ev.recommendedCards !== null ? (
                              <div className="gpu-calc-cards-cell">
                                <div className="gpu-calc-cards-cell__top">
                                  <strong className="gpu-calc-cards-cell__num gpu-calc-mono">
                                    {trf('__VAR0__ 卡', [ev.recommendedCards])}
                                  </strong>
                                  <span className="gpu-calc-cards-cell__cap gpu-calc-mono">
                                    {trf('单卡 __VAR0__ 路', [ev.effectiveMaxStreams])}
                                  </span>
                                </div>
                                <div className="gpu-calc-cell-sub gpu-calc-mono">
                                  {trf('__VAR0__W · 冗余 __VAR1__%', [
                                    ev.totalTdpWatts,
                                    (ev.headroomPercent ?? 0).toFixed(0),
                                  ])}
                                </div>
                              </div>
                            ) : ev.bottleneck === 'insufficient_frame_supply' &&
                              ev.frameSupplyConflict &&
                              ev.hardwareSupported &&
                              ev.theoreticalCards !== null ? (
                              <div className="gpu-calc-cards-cell">
                                <span className="gpu-calc-unsupported-text">
                                  {tr('不可用')}
                                </span>
                                <div className="gpu-calc-cell-sub gpu-calc-mono">
                                  {trf('请求 __VAR0__ FPS > 供给上限 __VAR1__ FPS', [
                                    ev.frameSupplyConflict.requestedInferFps,
                                    ev.frameSupplyConflict.maxAvailableFps,
                                  ])}
                                </div>
                              </div>
                            ) : !ev.pipelineSupported &&
                              ev.hardwareSupported &&
                              ev.theoreticalCards !== null ? (
                              <div className="gpu-calc-cards-cell">
                                <span className="gpu-calc-unsupported-text">
                                  {tr('当前项目无法接入')}
                                </span>
                                <div className="gpu-calc-cell-sub gpu-calc-mono">
                                  {trf('理论 __VAR0__ 卡 · 单卡 __VAR1__ 路 · __VAR2__W', [
                                    ev.theoreticalCards,
                                    ev.effectiveMaxStreams,
                                    ev.theoreticalTotalTdpWatts,
                                  ])}
                                </div>
                              </div>
                            ) : !ev.pipelineSupported ? (
                              <div className="gpu-calc-cards-cell">
                                <span className="gpu-calc-unsupported-text">
                                  {tr('当前项目无法接入')}
                                </span>
                                <div className="gpu-calc-cell-sub">
                                  {tr('芯片规格亦不满足')}
                                </div>
                              </div>
                            ) : (
                              <span className="gpu-calc-unsupported-text">{tr('不可用')}</span>
                            )}
                          </td>

                          <td className="col-cpu">
                            {!ev.pipelineSupported ? (
                              ev.decode.mode === 'cpu_software' ? (
                                <div className="gpu-calc-cpu-cell is-danger">
                                  <strong className="gpu-calc-mono">
                                    {trf('理论 __VAR0__ 核（全量软解）', [
                                      ev.decode.requiredCpuCores,
                                    ])}
                                  </strong>
                                  <span className="gpu-calc-cell-sub">
                                    {tr('当前项目无法接入（探测在软解前拒绝）')}
                                  </span>
                                </div>
                              ) : ev.decode.codecUnsupported || ev.decode.resolutionUnsupported ? (
                                <div className="gpu-calc-cpu-cell is-danger">
                                  <strong className="gpu-calc-mono">
                                    {trf('理论全帧约 __VAR0__ 核', [ev.decode.fallbackCpuCores])}
                                  </strong>
                                  <span className="gpu-calc-cell-sub">
                                    {ev.decode.minCardsWithoutDecodeBottleneck !== null
                                      ? trf(
                                          '当前项目无法接入（探测在软解前拒绝）· 理论软解至少 __VAR0__ 卡',
                                          [ev.decode.minCardsWithoutDecodeBottleneck],
                                        )
                                      : tr('当前项目无法接入（探测在软解前拒绝）')}
                                  </span>
                                </div>
                              ) : ev.decode.overflowStreamsOnSingleCard > 0 ||
                                ev.decode.cpuFallbackStreamsAtMinCards > 0 ? (
                                ev.decode.theoreticalCanSingleCardWithCpuFallback ? (
                                  <div className="gpu-calc-cpu-cell is-danger">
                                    <strong className="gpu-calc-mono">
                                      {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                        ? trf('理论单卡 +__VAR0__ 核（关键帧软解）', [
                                            ev.decode.fallbackCpuCores,
                                          ])
                                        : trf('理论单卡 +__VAR0__ 核', [
                                            ev.decode.fallbackCpuCores,
                                          ])}
                                    </strong>
                                    <span className="gpu-calc-cell-sub">
                                      {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                        ? trf(
                                            '理论软解 __VAR0__ 路（全帧 __VAR1__ 核）· 当前项目无法接入（探测在软解前拒绝）',
                                            [
                                              ev.decode.overflowStreamsOnSingleCard,
                                              ev.decode.fullFrameFallbackCpuCores,
                                            ],
                                          )
                                        : trf(
                                            '理论溢出 __VAR0__ 路 · 当前项目无法接入（探测在软解前拒绝）',
                                            [ev.decode.overflowStreamsOnSingleCard],
                                          )}
                                    </span>
                                  </div>
                                ) : ev.decode.minCardsWithoutDecodeBottleneck !== null &&
                                  ev.decode.cpuFallbackCoresAtMinCards > 0 ? (
                                  <div className="gpu-calc-cpu-cell is-danger">
                                    <strong className="gpu-calc-mono">
                                      {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                        ? trf('理论 __VAR0__ 卡 +__VAR1__ 核（关键帧软解）', [
                                            ev.decode.minCardsWithoutDecodeBottleneck,
                                            ev.decode.cpuFallbackCoresAtMinCards,
                                          ])
                                        : trf('理论 __VAR0__ 卡 +__VAR1__ 核', [
                                            ev.decode.minCardsWithoutDecodeBottleneck,
                                            ev.decode.cpuFallbackCoresAtMinCards,
                                          ])}
                                    </strong>
                                    <span className="gpu-calc-cell-sub">
                                      {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                        ? trf(
                                            '理论软解 __VAR0__ 路（全帧 __VAR1__ 核）· 当前项目无法接入（探测在软解前拒绝）',
                                            [
                                              ev.decode.cpuFallbackStreamsAtMinCards,
                                              ev.decode.fullFrameCpuFallbackCoresAtMinCards,
                                            ],
                                          )
                                        : trf(
                                            '理论软解 __VAR0__ 路 · 当前项目无法接入（探测在软解前拒绝）',
                                            [ev.decode.cpuFallbackStreamsAtMinCards],
                                          )}
                                    </span>
                                  </div>
                                ) : (
                                  <div className="gpu-calc-cpu-cell is-danger">
                                    <strong className="gpu-calc-mono">
                                      {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                        ? trf(
                                            '理论溢出 __VAR0__ 路（关键帧 __VAR1__ / 全帧 __VAR2__ 核）',
                                            [
                                              ev.decode.overflowStreamsOnSingleCard,
                                              ev.decode.fallbackCpuCores,
                                              ev.decode.fullFrameFallbackCpuCores,
                                            ],
                                          )
                                        : trf('理论溢出 __VAR0__ 路（约 __VAR1__ 核）', [
                                            ev.decode.overflowStreamsOnSingleCard,
                                            ev.decode.fallbackCpuCores,
                                          ])}
                                    </strong>
                                    <span className="gpu-calc-cell-sub">
                                      {tr('当前项目无法接入（探测在软解前拒绝）')}
                                    </span>
                                  </div>
                                )
                              ) : (
                                <div className="gpu-calc-cpu-cell is-neutral">
                                  <strong className="gpu-calc-mono">
                                    {trf('全量软解参考 __VAR0__ 核', [
                                      summary.softwareDecodeTotalCpuCores,
                                    ])}
                                  </strong>
                                  <span className="gpu-calc-cell-sub">
                                    {tr('当前项目无法接入（探测在软解前拒绝）')}
                                  </span>
                                </div>
                              )
                            ) : ev.decode.mode === 'cpu_software' ? (
                              <div className="gpu-calc-cpu-cell is-warn">
                                <strong className="gpu-calc-mono">
                                  {trf('__VAR0__ 核', [ev.decode.requiredCpuCores])}
                                </strong>
                                <span className="gpu-calc-cell-sub">{tr('全量软解')}</span>
                              </div>
                            ) : ev.decode.codecUnsupported || ev.decode.resolutionUnsupported ? (
                              <div className="gpu-calc-cpu-cell is-danger">
                                <strong className="gpu-calc-mono">
                                  {trf('全帧约 __VAR0__ 核', [ev.decode.fallbackCpuCores])}
                                </strong>
                                <span className="gpu-calc-cell-sub">
                                  {ev.decode.minCardsWithoutDecodeBottleneck !== null
                                    ? trf('改走纯 CPU 软解 · 至少 __VAR0__ 卡', [
                                        ev.decode.minCardsWithoutDecodeBottleneck,
                                      ])
                                    : tr('改走纯 CPU 软解')}
                                </span>
                              </div>
                            ) : ev.decode.overflowStreamsOnSingleCard > 0 ||
                              ev.decode.cpuFallbackStreamsAtMinCards > 0 ? (
                              ev.decode.canSingleCardWithCpuFallback ? (
                                <div className="gpu-calc-cpu-cell is-warn">
                                  <strong className="gpu-calc-mono">
                                    {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                      ? trf('单卡 +__VAR0__ 核（关键帧软解）', [
                                          ev.decode.fallbackCpuCores,
                                        ])
                                      : trf('单卡 +__VAR0__ 核', [ev.decode.fallbackCpuCores])}
                                  </strong>
                                  <span className="gpu-calc-cell-sub">
                                    {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                      ? trf('合计软解 __VAR0__ 路 · 全帧对照 __VAR1__ 核', [
                                          ev.decode.overflowStreamsOnSingleCard,
                                          ev.decode.fullFrameFallbackCpuCores,
                                        ])
                                      : trf('可单卡兜底（合计软解 __VAR0__ 路）', [
                                          ev.decode.overflowStreamsOnSingleCard,
                                        ])}
                                  </span>
                                </div>
                              ) : ev.decode.minCardsWithoutDecodeBottleneck === null ? (
                                <div className="gpu-calc-cpu-cell is-danger">
                                  <strong className="gpu-calc-mono">{tr('不可单卡兜底')}</strong>
                                  <span className="gpu-calc-cell-sub">
                                    {ev.frameSupplyConflict
                                      ? tr('参数冲突已暂停')
                                      : ev.decode.fallbackUsesKeyframeSoftwareDecode
                                        ? trf(
                                            '单卡溢出 __VAR0__ 路（关键帧软解 __VAR1__ 核 / 全帧 __VAR2__ 核）',
                                            [
                                              ev.decode.overflowStreamsOnSingleCard,
                                              ev.decode.fallbackCpuCores,
                                              ev.decode.fullFrameFallbackCpuCores,
                                            ],
                                          )
                                        : trf('单卡溢出 __VAR0__ 路（约 __VAR1__ 核）', [
                                            ev.decode.overflowStreamsOnSingleCard,
                                            ev.decode.fallbackCpuCores,
                                          ])}
                                  </span>
                                </div>
                              ) : ev.decode.cpuFallbackCoresAtMinCards === 0 ? (
                                <div className="gpu-calc-cpu-cell is-neutral">
                                  <strong>{tr('按建议卡数无需软解')}</strong>
                                  <span className="gpu-calc-cell-sub">
                                    {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                      ? trf(
                                          '至少 __VAR0__ 卡 · 单卡溢出 __VAR1__ 路（关键帧 __VAR2__ / 全帧 __VAR3__ 核）',
                                          [
                                            ev.decode.minCardsWithoutDecodeBottleneck,
                                            ev.decode.overflowStreamsOnSingleCard,
                                            ev.decode.fallbackCpuCores,
                                            ev.decode.fullFrameFallbackCpuCores,
                                          ],
                                        )
                                      : trf('至少 __VAR0__ 卡 · 单卡溢出 __VAR1__ 路', [
                                          ev.decode.minCardsWithoutDecodeBottleneck,
                                          ev.decode.overflowStreamsOnSingleCard,
                                        ])}
                                  </span>
                                </div>
                              ) : (
                                <div className="gpu-calc-cpu-cell is-warn">
                                  <strong className="gpu-calc-mono">
                                    {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                      ? trf('__VAR0__ 卡 +__VAR1__ 核（关键帧软解）', [
                                          ev.decode.minCardsWithoutDecodeBottleneck,
                                          ev.decode.cpuFallbackCoresAtMinCards,
                                        ])
                                      : trf('__VAR0__ 卡 +__VAR1__ 核', [
                                          ev.decode.minCardsWithoutDecodeBottleneck,
                                          ev.decode.cpuFallbackCoresAtMinCards,
                                        ])}
                                  </strong>
                                  <span className="gpu-calc-cell-sub">
                                    {ev.decode.fallbackUsesKeyframeSoftwareDecode
                                      ? trf('合计软解 __VAR0__ 路 · 全帧对照 __VAR1__ 核', [
                                          ev.decode.cpuFallbackStreamsAtMinCards,
                                          ev.decode.fullFrameCpuFallbackCoresAtMinCards,
                                        ])
                                      : trf('合计软解 __VAR0__ 路（硬解与显存共同约束）', [
                                          ev.decode.cpuFallbackStreamsAtMinCards,
                                        ])}
                                  </span>
                                </div>
                              )
                            ) : (
                              <span className="gpu-calc-cell-sub">{tr('无需软解')}</span>
                            )}
                          </td>
                        </tr>

                        {expanded ? (
                          <tr className="gpu-calc-detail-row">
                            <td colSpan={8}>{renderHardwareDetailPanel(ev)}</td>
                          </tr>
                        ) : null}
                      </React.Fragment>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      {/* 全局核算公式与口径说明 */}
      <section className="gpu-calc-section" aria-label={tr('算力与视频解码核算口径说明')}>
        <div className="gpu-calc-section__head">
          <div>
            <span className="gpu-calc-eyebrow">METHODOLOGY & FORMULA GUIDE</span>
            <h2 className="gpu-calc-section__title">{tr('算力与视频解码核算口径说明')}</h2>
          </div>
          <AppButton
            variant="outline"
            tone="info"
            size="small"
            onClick={() => setShowGlobalFormulas((prev) => !prev)}
          >
            {showGlobalFormulas ? tr('收起六步通用公式') : tr('展开六步通用公式')}
          </AppButton>
        </div>

        {showGlobalFormulas ? (
          <div className="gpu-calc-formula-list">
            {formulaBreakdown.map((step) => {
              const stepResult = isEnglish ? step.resultEn : step.result;
              const stepUnit = isEnglish ? step.unitEn : step.unit;
              return (
                <div key={step.id} className="gpu-calc-formula-card">
                  <div className="gpu-calc-formula-card__head">
                    <h3 className="gpu-calc-formula-card__title">
                      {isEnglish ? step.titleEn : step.title}
                    </h3>
                    <span className="gpu-calc-formula-card__result gpu-calc-mono">
                      {stepUnit ? `${stepResult} ${stepUnit}` : stepResult}
                    </span>
                  </div>
                  <div className="gpu-calc-formula-card__expr">
                    {isEnglish ? step.formulaEn : step.formula}
                  </div>
                  <div className="gpu-calc-formula-card__sub">
                    {isEnglish ? step.substitutionEn : step.substitution}
                  </div>
                  <p className="gpu-calc-formula-card__note">
                    {isEnglish ? step.noteEn : step.note}
                  </p>
                </div>
              );
            })}
          </div>
        ) : null}

        <div className="gpu-calc-methodology-grid">
          <div className="gpu-calc-method-card">
            <div className="gpu-calc-method-card__head">
              <ThunderboltOutlined aria-hidden="true" />
              <h3>{tr('统一 Dense（稠密）算力口径')}</h3>
            </div>
            <p>{isEnglish ? COMPUTE_SPEC_METADATA.fp16BasisEn : COMPUTE_SPEC_METADATA.fp16Basis}</p>
            <p>{isEnglish ? COMPUTE_SPEC_METADATA.int8BasisEn : COMPUTE_SPEC_METADATA.int8Basis}</p>
          </div>

          <div className="gpu-calc-method-card">
            <div className="gpu-calc-method-card__head">
              <CloudServerOutlined aria-hidden="true" />
              <h3>{tr('独立硬件解码引擎核算')}</h3>
            </div>
            <p>{isEnglish ? COMPUTE_SPEC_METADATA.decodeBasisEn : COMPUTE_SPEC_METADATA.decodeBasis}</p>
            <p>
              {tr(
                '视频解码不折算为浮点 TFLOPS，而是按 1080p@30fps 像素速率换算等效并发路数；不同编码格式（H.264 / H.265 / AV1）分别校验硬件解码器支持状态。',
              )}
            </p>
          </div>

          <div className="gpu-calc-method-card">
            <div className="gpu-calc-method-card__head">
              <WarningOutlined aria-hidden="true" />
              <h3>{tr('单 NVDEC 消费卡软硬协同策略')}</h3>
            </div>
            <p>
              {tr(
                'RTX 4090 / 4080 Super / 4070 Ti Super / 5070 Ti 等单 NVDEC 显卡具备强大 AI 算力，但 1080p30 全帧硬解上限约 25–32 路，高路数场景易成为木桶短板。',
              )}
            </p>
            <p>
              {tr(
                '工程上需配合“硬解前过滤非关键帧的解码链路”（适合低频巡检）或“超出路数由宿主机 CPU 软解兜底”释放 GPU 推理算力，避免单纯为了解码而盲目堆卡；默认 CUVID 链路硬解前仍处理全帧，仅降低 AI 推理频率。',
              )}
            </p>
          </div>

          <div className="gpu-calc-method-card">
            <div className="gpu-calc-method-card__head">
              <DatabaseOutlined aria-hidden="true" />
              <h3>{tr('边缘统一内存与宿主机共享内存预留')}</h3>
            </div>
            <p>
              {tr(
                'Jetson Orin 与 RK3588 采用 CPU/GPU/NPU 统一内存，Linux 系统、推理 Worker 与硬件解码 CMA 共享物理内存，核算时已扣除 2.0–6.0 GB 基础预留并将本地 RingBuffer 直接计入单路内存预算。',
              )}
            </p>
            <p>
              {tr(
                '容器化部署时请同步按上方 RingBuffer 建议容量配置 Docker shm_size（默认 NV12 路径约占 BGR24 一半），防止高路数写入 /dev/shm 触发总线错误。',
              )}
            </p>
          </div>
        </div>

        <Alert
          className="gpu-calc-sources-alert"
          type="info"
          showIcon
          icon={<HddOutlined />}
          message={trf('硬件参数参考来源（口径核定：__VAR0__）', [
            COMPUTE_SPEC_METADATA.updatedAt,
          ])}
          description={
            <ul className="gpu-calc-sources-list">
              {COMPUTE_SPEC_METADATA.sources.map((src) => (
                <li key={src}>{src}</li>
              ))}
            </ul>
          }
        />
      </section>
    </div>
  );
}
