import { getDateLocale, tr, trf } from '@/i18n/tr';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { history, useLocation } from '@umijs/max';
import { Alert, Card, Form, Input, InputNumber, Progress, Select, Switch, Tabs, Tag, Typography, message, Spin } from 'antd';
import type { FormInstance } from 'antd';
import Button from '@/components/common/AppButton';
import {
  ApiOutlined,
  ApartmentOutlined,
  DatabaseOutlined,
  DesktopOutlined,
  HddOutlined,
  KeyOutlined,
  NotificationOutlined,
  SafetyCertificateOutlined,
  SaveOutlined,
  SendOutlined,
  SettingOutlined,
  SyncOutlined,
  ThunderboltOutlined,
  VideoCameraOutlined,
  GlobalOutlined,
  CopyOutlined,
  DeleteOutlined,
  PlusOutlined,
  TeamOutlined,
} from '@ant-design/icons';
import { PageHeader, useAppConfirm } from '@/components/common';
import { LOGIN_PATH } from '@/utils/auth';
import { copyToClipboard } from '@/utils/clipboard';
import {
  getSourceRotationConfig,
  getVideoDecodeConfig,
  getSystemInfo,
  getInferenceResourceConfig,
  getFaceRecognitionConfig,
  getRecordingStorageConfig,
  getOpsNotificationConfig,
  getPublicMediaConfig,
  getMessageQueueConfig,
  getVlConfig,
  RecordingStorageUsage,
  InferenceResourceResponse,
  FaceRecognitionConfigResponse,
  PublicMediaConfig,
  AlertDeliveryStats,
  SourceRotationRuntimeStatus,
  SystemInfo,
  testOpsNotificationConfig,
  testMinioConfig,
  testObjectStorageConfig,
  testMessageQueueConfig,
  updateSourceRotationConfig,
  updateVideoDecodeConfig,
  updateInferenceResourceConfig,
  updateFaceRecognitionConfig,
  updateRecordingStorageConfig,
  updateOpsNotificationConfig,
  updatePublicMediaConfig,
  retryFailedAlertDeliveries,
  updateMessageQueueConfig,
  updateVlConfig,
} from '@/services/api';
import { getFlowDisplaySettings, updateFlowDisplaySettings } from '@/services/people-flow';
import ApiKeySettingsCard from './ApiKeySettingsCard';
import LicenseSettingsCard from './LicenseSettingsCard';
import './index.css';

const validateAndGetAllFields = async (form: FormInstance) => {
  await form.validateFields();
  // Tabs are rendered lazily. `true` includes values loaded before a tab's fields mount.
  return form.getFieldsValue(true);
};

type VideoDecodeFormValues = {
  decode_keyframes_only: boolean;
  analysis_fps_mode: 'default' | 'custom' | 'unlimited';
  analysis_fps_value?: number;
};

const NODE_ID_SOURCE_LABELS: Record<string, string> = {
  environment: tr("环境变量"),
  mac: tr("MAC 地址"),
  persistent_file: tr("持久化文件"),
  uuid: tr("自动 UUID"),
  hostname: tr("主机名回退"),
};

const EMPTY_HTTP_HEADERS: Array<{ name?: string; value?: string }> = [];
const GPU_POLICY_OPTIONS = [{ value: 'balanced', label: tr("预计显存占用最低") }];
const GPU_FAILURE_MODE_OPTIONS = [
  { value: 'reject', label: tr("拒绝新模型（推荐）") },
  { value: 'legacy', label: tr("降级为旧模式") },
];
const RKNN_PARALLEL_CORES_OPTIONS = [
  { value: 1, label: tr("1 核（串行）") },
  { value: 2, label: tr("2 核并行") },
  { value: 3, label: tr("3 核并行") },
];
const FACE_BACKEND_LABELS: Record<string, string> = {
  auto: tr("自动选择（推荐）"),
  onnxruntime: 'ONNX Runtime',
  tensorrt: 'TensorRT / CUDA',
  torchscript: 'TorchScript',
  rknn: 'RKNNLite',
};

const buildHttpReceiverPrompt = ({
  endpointUrl,
  nodeId,
  customHeaderNames,
  mediaDeliveryMode,
}: {
  endpointUrl: string;
  nodeId: string;
  customHeaderNames: string[];
  mediaDeliveryMode: string;
}) => {
  const isEnglish = getDateLocale() === 'en-US';
  const signatureInstruction = isEnglish
    ? `The HMAC-SHA256 verification protocol must match the sender exactly:
   - Read X-VideoBA-Node-Id, X-VideoBA-Timestamp, X-VideoBA-Nonce, X-VideoBA-Event-Id, X-VideoBA-Event-Type, X-VideoBA-Test, and X-VideoBA-Signature. Preserve the original string value of each header.
   - Read the raw HTTP request body bytes (raw_body) before parsing JSON. body_sha256 is the lowercase hexadecimal SHA256(raw_body).
   - X-VideoBA-Test must be the lowercase string true or false. canonical = node_id + "\\n" + timestamp + "\\n" + nonce + "\\n" + event_id + "\\n" + event_type + "\\n" + test_marker + "\\n" + body_sha256. event_type and test_marker are the original values of X-VideoBA-Event-Type and X-VideoBA-Test.
   - expected is the lowercase hexadecimal HMAC-SHA256(key=UTF8(<HMAC_SHARED_SECRET>), message=UTF8(canonical)).
   - X-VideoBA-Signature has the format sha256=<expected>. Compare signatures in constant time; do not use ordinary string comparison.
   - timestamp is Unix time in seconds and must be within 300 seconds of the server clock. nonce must be nonempty, cached for at least 10 minutes, and rejected with 409 if reused.
   - Verify the signature before recording the nonce so forged requests cannot fill the replay cache. Keep sender and receiver clocks synchronized.
   - X-VideoBA-Node-Id must equal the registered node ${nodeId || '<CURRENT_NODE_ID>'}. JSON node_id, event_id, and event_type must match their corresponding headers. X-VideoBA-Test must be true exactly when JSON test is the boolean true; otherwise it must be false. Reject any mismatch among duplicate fields. Never route on unverified headers. Return 401 for signature, timestamp, or node verification failures.`
    : `HMAC-SHA256 校验协议必须与发送端完全一致：
   - 读取 X-VideoBA-Node-Id、X-VideoBA-Timestamp、X-VideoBA-Nonce、X-VideoBA-Event-Id、X-VideoBA-Event-Type、X-VideoBA-Test 和 X-VideoBA-Signature；保留各请求头的原始字符串值。
   - 先读取未经重新序列化的原始 HTTP 请求体字节 raw_body，再解析 JSON；body_sha256 = SHA256(raw_body) 的小写十六进制。
   - X-VideoBA-Test 只允许小写 true 或 false。canonical = node_id + "\\n" + timestamp + "\\n" + nonce + "\\n" + event_id + "\\n" + event_type + "\\n" + test_marker + "\\n" + body_sha256，其中 event_type 和 test_marker 分别是 X-VideoBA-Event-Type、X-VideoBA-Test 的原始值。
   - expected = HMAC-SHA256(key=UTF8(<HMAC_SHARED_SECRET>), message=UTF8(canonical)) 的小写十六进制。
   - X-VideoBA-Signature 的格式为 sha256=<expected>；使用常量时间比较，禁止普通字符串比较。
   - timestamp 是 Unix 秒，只接受服务器当前时间前后 300 秒；nonce 必须非空并至少缓存 10 分钟，重复 nonce 返回 409。
   - 先完成签名校验，再登记 nonce，避免伪造请求占满防重放缓存；发送端和接收端都要同步系统时间。
   - X-VideoBA-Node-Id 必须等于已登记节点 ${nodeId || '<CURRENT_NODE_ID>'}；JSON 中的 node_id、event_id、event_type 必须分别等于对应请求头。JSON test 严格为布尔值 true 时 X-VideoBA-Test 必须为 true，否则必须为 false。任何重复字段不一致都要拒绝，不能用未核验的请求头分流。签名、时间戳或节点校验失败返回 401。`;
  const customHeaders = customHeaderNames.length > 0
    ? trf("还要校验这些自定义请求头（值从安全配置读取）：__VAR0__。", [customHeaderNames.map((name) => `${name}: <${name.toUpperCase().replace(/[^A-Z0-9]+/g, '_')}_VALUE>`).join('；')])
    : tr("没有额外的自定义请求头。");
  const commonExample = {
    event_id: 'box-01-42:alert-created',
    event_type: 'alert.created',
    test: false,
    source: 'video-ba-pipe',
    node_id: nodeId || 'box-01',
    external_alert_id: `${nodeId || 'box-01'}-42`,
    alert_id: 42,
    alert_type: 'person',
    alert_level: 'warning',
    alert_message: tr('检测到人员'),
  };
  const example = {
    ...commonExample,
    media_delivery_mode: mediaDeliveryMode,
    media: mediaDeliveryMode === 'minio'
      ? {
          status: 'uploading',
          storage: 'minio',
          bucket: 'alert-media',
          image: {
            kind: 'object_key',
            status: 'uploading',
            bucket: 'alert-media',
            object_key: `alerts/${nodeId || 'box-01'}/2026/12/24/${nodeId || 'box-01'}-42.jpg`,
            content_type: 'image/jpeg',
          },
          video: {
            kind: 'object_key',
            status: 'uploading',
            bucket: 'alert-media',
            object_key: `alerts/${nodeId || 'box-01'}/2026/12/24/${nodeId || 'box-01'}-42.mp4`,
            content_type: 'video/mp4',
          },
        }
      : {
          status: mediaDeliveryMode === 'object_storage' ? 'pending' : 'ready',
          image: mediaDeliveryMode === 'inline'
            ? { kind: 'inline', content_type: 'image/jpeg', encoding: 'base64', data: '<BASE64_DATA>' }
            : mediaDeliveryMode === 'url'
              ? { kind: 'url', url: 'https://video.example.com/api/alerts/image/42' }
              : null,
        },
  };
  const mediaContracts = {
    url: {
      media_delivery_mode: 'url',
      media: {
        status: 'ready',
        image: { kind: 'url', url: 'https://video.example.com/api/image/frames/alert.jpg' },
      },
    },
    inline: {
      media_delivery_mode: 'inline',
      media: {
        status: 'ready',
        image: {
          kind: 'inline',
          content_type: 'image/jpeg',
          encoding: 'base64',
          size_bytes: 123456,
          encoded_size_bytes: 164608,
          data: '<BASE64_DATA>',
        },
      },
    },
    object_storage_created: {
      event_type: 'alert.created',
      media_delivery_mode: 'object_storage',
      media: { status: 'pending', image: null },
    },
    object_storage_ready: {
      event_type: 'alert.media.ready',
      media_delivery_mode: 'object_storage',
      media: {
        status: 'ready',
        image: {
          kind: 'url',
          url: 'https://object-storage.example.com/signed/alert.jpg',
          object_key: 'alerts/box-01/42.jpg',
          expires_at: '2030-01-01T00:00:00',
        },
      },
    },
    minio: {
      event_type: 'alert.created',
      media_delivery_mode: 'minio',
      media: {
        status: 'uploading',
        storage: 'minio',
        bucket: 'alert-media',
        image: {
          kind: 'object_key',
          status: 'uploading',
          bucket: 'alert-media',
          object_key: 'alerts/box-01/2026/12/24/box-01-42.jpg',
          content_type: 'image/jpeg',
        },
        video: {
          kind: 'object_key',
          status: 'uploading',
          bucket: 'alert-media',
          object_key: 'alerts/box-01/2026/12/24/box-01-42.mp4',
          content_type: 'video/mp4',
        },
      },
    },
  };
  if (isEnglish) {
    return `Implement a VideoBA alert receiver API in the current project with these requirements:

1. Create POST ${endpointUrl || '<HTTP_ENDPOINT_URL>'} accepting Content-Type: application/json. Do not depend on redirects.
2. Every request must use the HMAC-SHA256 request signature defined below; do not send Authorization. Read the shared secret from an environment variable or secure configuration, shown here as <HMAC_SHARED_SECRET>. ${customHeaders}
3. ${signatureInstruction}
4. Route events only after both signature verification and header/JSON consistency checks succeed. Treat an event as a connectivity test only when event_type=system.test AND test=true. Reject mismatches; never classify by unsigned or unverified values.
5. Example request body:
${JSON.stringify(example, null, 2)}
6. The sender currently uses ${mediaDeliveryMode} for media delivery. The receiver must explicitly support all four branches based on media_delivery_mode and media.image.kind:
${JSON.stringify(mediaContracts, null, 2)}
   - inline: The image is already in media.image.data in this JSON request. Decode and save it only when encoding=base64 and content_type is an allowed image type. Verify the decoded byte count against size_bytes. Do not fetch from the sender using alert_image, alert_image_url, or a local relative path.
   - url: Fetch the image from media.image.url with connection/read timeouts, a response size limit, and SSRF protection. Do not treat the URL string as Base64.
   - object_storage: On alert.created with media.status=pending, persist the text alert first. Later associate alert.media.ready through external_alert_id, then process its media.image.url. Pending does not mean the image is missing.
   - minio: Only alert.created is sent, with pre-assigned bucket and object_key for media.image and optional media.video. The sender uploads image and video asynchronously to MinIO; treat initial status=uploading as in-progress and check object existence or MinIO webhook before reading.
   The media field is authoritative for media handling. Top-level local paths such as alert_image and alert_image_ori are compatibility metadata only; never build a sender URL from them. Return 422 and log the reason for unknown media_delivery_mode or kind. Other new optional fields may be ignored.
7. Make event_id unique and processing idempotent. A repeated event_id must return the original successful result or another 2xx, not a unique-constraint error. Use external_alert_id to associate created and media.ready events for the same alert.
8. Return a 2xx only after the event has been reliably accepted or persisted. Return 4xx for validation failures and 5xx for temporary failures. The sender retries every non-2xx response, timeout, and network error with at-least-once delivery semantics.
9. Production must use HTTPS. HMAC authenticates and protects integrity; it does not encrypt request content.
10. Provide a runnable implementation, dependency installation commands, environment variable examples, database schema/migrations, and automated tests for a valid event, duplicate event, test event, expired timestamp, reused nonce, modified body, modified event-type header, modified test-marker header, inconsistent duplicate fields, and invalid signature.`;
  }
  return `请在当前项目中实现 VideoBA 告警接收端 API，要求如下：

1. 创建 POST ${endpointUrl || '<HTTP_ENDPOINT_URL>'}，接收 Content-Type: application/json；不要依赖重定向。
2. 所有请求都必须使用下面定义的 HMAC-SHA256 请求签名，不发送 Authorization。共享密钥从环境变量或安全配置读取，示例中统一写作 <HMAC_SHARED_SECRET>。${customHeaders}
3. ${signatureInstruction}
4. 只有在验签及请求头/JSON 一致性校验全部成功后才能分流。仅当 event_type=system.test 且 test=true 时作为连通性测试；两者不一致时拒绝请求，不要按未签名或未核验的值分类。
5. 请求体示例：
${JSON.stringify(example, null, 2)}
6. 当前发送端选择的媒体模式是 ${mediaDeliveryMode}，但接收端必须按 media_delivery_mode 和 media.image.kind 明确实现以下四种协议分支：
${JSON.stringify(mediaContracts, null, 2)}
   - inline：图片已经随本次 JSON 请求放在 media.image.data 中。只在 encoding=base64 且 content_type 是允许的图片类型时解码并落盘；校验解码后的字节数与 size_bytes 一致。禁止再根据 alert_image、alert_image_url 或本地相对路径反向请求发送端。
   - url：从 media.image.url 获取图片；设置连接/读取超时、响应大小上限，并采取 SSRF 防护。不要把 URL 字符串当作 Base64。
   - object_storage：alert.created 且 media.status=pending 时先持久化文字告警；后续用 external_alert_id 关联 alert.media.ready，再处理其中 media.image.url。不要把 pending 当成图片丢失。
   - minio：仅发送一次 alert.created，并在 media.image 与可选 media.video 中携带预分配的 bucket 和 object_key。发送端后台异步直传 MinIO；收到 status=uploading 时请视为同步中，按需检查对象存在性或通过 MinIO Webhook 感知就绪。
   media 字段是媒体处理的权威来源；alert_image、alert_image_ori 等顶层本地路径只作为兼容元数据，接收端不得将其拼接成回源地址。未知 media_delivery_mode 或 kind 返回 422 并记录原因；其它新增可选字段可以忽略。
7. 使用 event_id 建立唯一约束并实现幂等；同一 event_id 再次到达应返回原成功结果或其它 2xx，而不是唯一约束错误。使用 external_alert_id 关联同一告警的 created 与 media.ready 事件。
8. 只有在事件已可靠接收或持久化后才返回任意 2xx。校验失败返回 4xx，临时故障返回 5xx；发送端会按至少一次语义重试所有非 2xx、超时和网络错误。
9. 生产环境必须使用 HTTPS；HMAC 提供真实性和完整性，但不加密请求内容。
10. 请给出可直接运行的实现、依赖安装命令、环境变量示例、数据库建表/迁移，以及测试正常事件、重复事件、测试事件、过期时间戳、重复 nonce、请求体被修改、事件类型头被修改、测试标记头被修改、重复字段不一致和签名失败的自动化测试。`;
};

function normalizeComparableValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(normalizeComparableValue);
  }
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
      .filter(([, entryValue]) => entryValue !== undefined)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([key, entryValue]) => [key, normalizeComparableValue(entryValue)]);
    return Object.fromEntries(entries);
  }
  return value;
}

function stableSerialize(value: unknown): string {
  return JSON.stringify(normalizeComparableValue(value));
}

const SystemSettingsPage: React.FC = () => {
  const confirmAction = useAppConfirm();
  const [vlForm] = Form.useForm();
  const [rotationForm] = Form.useForm();
  const [videoDecodeForm] = Form.useForm<VideoDecodeFormValues>();
  const [recordingForm] = Form.useForm();
  const [opsForm] = Form.useForm();
  const [publicMediaForm] = Form.useForm();
  const [inferenceForm] = Form.useForm();
  const [faceForm] = Form.useForm();
  const [messageQueueForm] = Form.useForm();
  const [flowDisplayForm] = Form.useForm<{ enabled: boolean }>();
  const [savedFlowDisplayEnabled, setSavedFlowDisplayEnabled] = useState<boolean | null>(null);
  const flowDisplayEnabled = Form.useWatch('enabled', flowDisplayForm);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [hasUnsavedChanges, setHasUnsavedChanges] = useState(false);
  const savedUnifiedSnapshotRef = useRef<string | null>(null);
  const navConfirmOpenRef = useRef(false);
  const [testingWebhook, setTestingWebhook] = useState(false);
  const [testingMq, setTestingMq] = useState(false);
  const [testingObjectStorage, setTestingObjectStorage] = useState(false);
  const [retryingDeliveries, setRetryingDeliveries] = useState(false);
  const location = useLocation();
  const VALID_TAB_KEYS = useMemo(
    () => new Set([
      'license', 'apiKeys', 'inference', 'videoDecode', 'rotation',
      'faceRecognition', 'vl', 'recording', 'publicMedia', 'flowDisplay',
      'messageQueue', 'ops',
    ]),
    [],
  );
  const lastSyncedTabSearchRef = useRef(location.search);
  const [activeTabKey, setActiveTabKey] = useState(() => {
    const requested = new URLSearchParams(location.search).get('tab') || '';
    return VALID_TAB_KEYS.has(requested) ? requested : 'inference';
  });

  useEffect(() => {
    if (location.search === lastSyncedTabSearchRef.current) return;
    const requested = new URLSearchParams(location.search).get('tab') || '';
    const nextTab = VALID_TAB_KEYS.has(requested) ? requested : 'inference';
    const params = new URLSearchParams(location.search);
    params.set('tab', nextTab);
    const canonical = `?${params.toString()}`;
    lastSyncedTabSearchRef.current = canonical;
    setActiveTabKey(nextTab);
    if (canonical !== location.search) {
      history.replace(`${location.pathname}${canonical}`);
    }
  }, [location.pathname, location.search, VALID_TAB_KEYS]);

  useEffect(() => {
    const params = new URLSearchParams(lastSyncedTabSearchRef.current);
    params.set('tab', activeTabKey);
    const nextSearch = `?${params.toString()}`;
    if (nextSearch !== lastSyncedTabSearchRef.current) {
      lastSyncedTabSearchRef.current = nextSearch;
      history.replace(`${location.pathname}${nextSearch}`);
    }
  }, [activeTabKey, location.pathname]);
  const [eligibleSourceCount, setEligibleSourceCount] = useState(0);
  const [configuredCandidateCount, setConfiguredCandidateCount] = useState(0);
  const [rotationFallbackRuntime, setRotationFallbackRuntime] = useState<SourceRotationRuntimeStatus | null>(null);
  const [rotationWorstRevisitSeconds, setRotationWorstRevisitSeconds] = useState(0);
  const [storageUsage, setStorageUsage] = useState<RecordingStorageUsage | null>(null);
  const [inferenceResource, setInferenceResource] = useState<InferenceResourceResponse | null>(null);
  const [faceRecognition, setFaceRecognition] = useState<FaceRecognitionConfigResponse | null>(null);
  const [publicMediaConfig, setPublicMediaConfig] = useState<PublicMediaConfig | null>(null);
  const [deliveryStats, setDeliveryStats] = useState<AlertDeliveryStats>({ pending: 0, processing: 0, retrying: 0, failed: 0 });
  const [systemInfo, setSystemInfo] = useState<SystemInfo | null>(null);
  const [videoDecodeConfigSource, setVideoDecodeConfigSource] = useState<'database' | 'environment'>('environment');
  const [defaultAnalysisFps, setDefaultAnalysisFps] = useState<number | null>(null);
  const recordingEnabled = Form.useWatch('recording_enabled', recordingForm) ?? false;
  const videoMaxGb = Form.useWatch('video_max_gb', recordingForm) ?? 20;
  const imageMaxGb = Form.useWatch('image_max_gb', recordingForm) ?? 10;
  const rotationEnabled = Form.useWatch('enabled', rotationForm) ?? false;
  const decodeKeyframesOnly = Form.useWatch('decode_keyframes_only', videoDecodeForm) ?? false;
  const analysisFpsMode = Form.useWatch('analysis_fps_mode', videoDecodeForm);
  const opsEnabled = Form.useWatch('enabled', opsForm) ?? false;
  const mediaSigningEnabled = Form.useWatch('sign_media_urls', publicMediaForm) ?? true;
  const mediaDeliveryMode = Form.useWatch('delivery_mode', publicMediaForm) ?? 'url';
  const alertGrowthEnabled = Form.useWatch('notify_alert_growth', opsForm) ?? true;
  const sharedInferenceEnabled = Form.useWatch('shared_inference_enabled', inferenceForm) ?? false;
  const rknnSharedEnabled = Form.useWatch('rknn_shared_enabled', inferenceForm) ?? false;
  const gpuSchedulingEnabled = Form.useWatch('gpu_scheduling_enabled', inferenceForm) ?? false;
  const inferenceAdmissionEnabled = Form.useWatch('inference_admission_enabled', inferenceForm) ?? false;
  const oomCircuitEnabled = Form.useWatch('oom_circuit_breaker_enabled', inferenceForm) ?? false;
  const messageQueueEnabled = Form.useWatch('enabled', messageQueueForm) ?? false;
  const messageQueueProvider = Form.useWatch('provider', messageQueueForm) ?? 'mqtt';
  const httpEndpointUrl = Form.useWatch(['http', 'endpoint_url'], messageQueueForm) ?? '';
  const httpCustomHeaders = Form.useWatch(['http', 'custom_headers'], messageQueueForm) ?? EMPTY_HTTP_HEADERS;
  const batchSize = Form.useWatch('batch_size', rotationForm) ?? 20;
  const dwellSeconds = Form.useWatch('dwell_seconds', rotationForm) ?? 30;
  const inferenceStatus = inferenceResource?.status;
  const workerOnline = inferenceStatus?.worker_online ?? false;
  const analysisSources = workerOnline ? inferenceStatus?.video_analysis ?? [] : [];
  const rotationRuntime = (
    workerOnline ? inferenceStatus?.source_rotation : rotationFallbackRuntime
  ) || rotationFallbackRuntime;
  const effectiveRotationConcurrency = Math.min(
    batchSize,
    eligibleSourceCount,
    rotationRuntime?.effective_concurrency ?? batchSize,
  );
  const estimatedBatches = eligibleSourceCount > 0
    ? Math.ceil(eligibleSourceCount / Math.max(1, effectiveRotationConcurrency))
    : 0;
  const estimatedBestRevisitSeconds = estimatedBatches * dwellSeconds;
  const estimatedP95RevisitSeconds = Math.ceil(estimatedBatches * (
    dwellSeconds
    + (rotationRuntime?.startup_p95_seconds || 0)
    + (rotationRuntime?.drain_p95_seconds || 0)
  ));
  const inferenceCapabilities = inferenceResource?.capabilities || {};
  const effectiveInference = inferenceStatus?.effective_config || inferenceResource?.effective_config;
  const sharedServiceRunning = inferenceStatus?.service_running ?? false;
  const inferenceMemory = inferenceStatus?.memory;
  const inferenceModels = inferenceStatus?.models || [];
  const inferenceGpus = inferenceStatus?.gpus || [];
  const gpuScheduler = inferenceStatus?.gpu_scheduler;
  const gpuOptions = (inferenceCapabilities.nvidia_gpus || inferenceGpus).map((gpu: any) => ({
    value: gpu.uuid,
    label: `GPU ${gpu.index} · ${gpu.name}`,
  }));
  const httpReceiverPrompt = useMemo(() => buildHttpReceiverPrompt({
    endpointUrl: httpEndpointUrl,
    nodeId: systemInfo?.node_id || '',
    customHeaderNames: (Array.isArray(httpCustomHeaders) ? httpCustomHeaders : [])
      .map((header: any) => String(header?.name || '').trim())
      .filter(Boolean),
    mediaDeliveryMode,
  }), [httpCustomHeaders, httpEndpointUrl, mediaDeliveryMode, systemInfo?.node_id]);

  const captureUnifiedSnapshot = useCallback(() => stableSerialize({
    inference: inferenceForm.getFieldsValue(true),
    faceRecognition: faceForm.getFieldsValue(true),
    videoDecode: videoDecodeForm.getFieldsValue(true),
    recording: recordingForm.getFieldsValue(true),
    publicMedia: publicMediaForm.getFieldsValue(true),
    messageQueue: messageQueueForm.getFieldsValue(true),
    ops: opsForm.getFieldsValue(true),
    rotation: rotationForm.getFieldsValue(true),
    vl: vlForm.getFieldsValue(true),
  }), [
    inferenceForm,
    faceForm,
    videoDecodeForm,
    recordingForm,
    publicMediaForm,
    messageQueueForm,
    opsForm,
    rotationForm,
    vlForm,
  ]);

  const recomputeUnifiedDirty = useCallback(() => {
    queueMicrotask(() => {
      if (savedUnifiedSnapshotRef.current === null) return;
      setHasUnsavedChanges(captureUnifiedSnapshot() !== savedUnifiedSnapshotRef.current);
    });
  }, [captureUnifiedSnapshot]);

  const loadConfig = async () => {
    setLoading(true);
    try {
      const [vlResponse, rotationResponse, videoDecodeResponse, recordingResponse, opsResponse, inferenceResponse, faceResponse, publicMediaResponse, messageQueueResponse, systemInfoResponse, flowDisplayResponse] = await Promise.all([
        getVlConfig(),
        getSourceRotationConfig(),
        getVideoDecodeConfig(),
        getRecordingStorageConfig(),
        getOpsNotificationConfig(),
        getInferenceResourceConfig(),
        getFaceRecognitionConfig(),
        getPublicMediaConfig(),
        getMessageQueueConfig(),
        getSystemInfo(),
        getFlowDisplaySettings(),
      ]);
      vlForm.setFieldsValue({
        enabled: vlResponse?.config?.enabled ?? false,
        base_url: vlResponse?.config?.base_url || '',
        model_name: vlResponse?.config?.model_name || '',
        api_key: vlResponse?.config?.api_key || '',
        timeout_seconds: vlResponse?.config?.timeout_seconds || 30,
      });
      rotationForm.setFieldsValue({
        enabled: rotationResponse?.config?.enabled ?? false,
        batch_size: rotationResponse?.config?.batch_size || 20,
        dwell_seconds: rotationResponse?.config?.dwell_seconds || 30,
      });
      setEligibleSourceCount(rotationResponse?.eligible_source_count || 0);
      setConfiguredCandidateCount(rotationResponse?.configured_candidate_count || 0);
      setRotationFallbackRuntime(rotationResponse?.runtime_status || null);
      setRotationWorstRevisitSeconds(rotationResponse?.estimated_revisit_seconds?.worst || 0);
      const analysisFps = videoDecodeResponse.config.analysis_target_fps;
      videoDecodeForm.setFieldsValue({
        decode_keyframes_only: videoDecodeResponse.config.decode_keyframes_only,
        analysis_fps_mode: analysisFps == null ? 'default' : analysisFps === 0 ? 'unlimited' : 'custom',
        analysis_fps_value: analysisFps && analysisFps > 0 ? analysisFps : undefined,
      });
      setDefaultAnalysisFps(videoDecodeResponse.default_analysis_target_fps ?? null);
      setVideoDecodeConfigSource(videoDecodeResponse.config_source);
      recordingForm.setFieldsValue(recordingResponse.config);
      setStorageUsage(recordingResponse.usage);
      opsForm.setFieldsValue(opsResponse.config);
      const inferenceConfig = { ...inferenceResponse.config };
      // Multi-GPU placement is implemented by the shared model service. Keep
      // older persisted configurations (GPU scheduling on, shared inference
      // off) consistent with the effective backend behavior.
      if (
        (inferenceConfig.gpu_scheduling_enabled && inferenceResponse.capabilities?.gpu_scheduling)
        || (inferenceConfig.rknn_shared_enabled && inferenceResponse.capabilities?.rknn_shared)
      ) {
        inferenceConfig.shared_inference_enabled = true;
      }
      inferenceForm.setFieldsValue(inferenceConfig);
      faceForm.setFieldsValue(faceResponse.config);
      setFaceRecognition(faceResponse);
      publicMediaForm.setFieldsValue(publicMediaResponse.config);
      setPublicMediaConfig(publicMediaResponse.config);
      setDeliveryStats(publicMediaResponse.delivery_stats || { pending: 0, processing: 0, retrying: 0, failed: 0 });
      setInferenceResource(inferenceResponse);
      messageQueueForm.setFieldsValue(messageQueueResponse.config);
      setSystemInfo(systemInfoResponse);
      flowDisplayForm.setFieldsValue(flowDisplayResponse);
      setSavedFlowDisplayEnabled(flowDisplayResponse.enabled);
      savedUnifiedSnapshotRef.current = captureUnifiedSnapshot();
      setHasUnsavedChanges(false);
    } catch (error: any) {
      message.error(trf("加载系统配置失败: __VAR0__", [error.message]));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadConfig();
  }, []);

  useEffect(() => {
    let active = true;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      getInferenceResourceConfig()
        .then((response) => {
          if (active) setInferenceResource(response);
        })
        .catch(() => undefined);
    }, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, []);

  const flowDisplayDirty =
    typeof flowDisplayEnabled === 'boolean'
    && savedFlowDisplayEnabled !== null
    && flowDisplayEnabled !== savedFlowDisplayEnabled;
  const isAnySettingsDirty = hasUnsavedChanges || flowDisplayDirty;

  useEffect(() => {
    if (!isAnySettingsDirty) return undefined;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [isAnySettingsDirty]);

  useEffect(() => {
    if (!isAnySettingsDirty) return undefined;
    let disposed = false;
    let unblock: (() => void) | null = null;
    let unlistenRetry: (() => void) | null = null;

    const registerBlocker = () => {
      if (disposed || unblock) return;
      unblock = (history as any).block((tx: { location: { pathname: string }; retry: () => void }) => {
        if (tx.location.pathname === LOGIN_PATH || !localStorage.getItem('token')) {
          unblock?.();
          unblock = null;
          tx.retry();
          return;
        }
        if (tx.location.pathname === location.pathname) {
          unblock?.();
          unblock = null;
          unlistenRetry?.();
          unlistenRetry = (history as any).listen(() => {
            unlistenRetry?.();
            unlistenRetry = null;
            registerBlocker();
          });
          tx.retry();
          return;
        }
        if (navConfirmOpenRef.current) return;
        navConfirmOpenRef.current = true;
        confirmAction({
          tone: 'warning',
          title: tr("放弃未保存的配置？"),
          description: tr("当前页面存在未保存的系统设置修改，离开后将丢失这些改动。"),
          confirmText: tr("放弃并离开"),
          cancelText: tr("留在此页"),
          onConfirm: () => {
            navConfirmOpenRef.current = false;
            unblock?.();
            unblock = null;
            tx.retry();
          },
        });
        // Allow reopening if user cancels the confirm dialog
        window.setTimeout(() => {
          navConfirmOpenRef.current = false;
        }, 300);
      });
    };

    registerBlocker();
    return () => {
      disposed = true;
      unlistenRetry?.();
      unlistenRetry = null;
      unblock?.();
      unblock = null;
    };
  }, [isAnySettingsDirty, location.pathname, confirmAction]);

  const handleSave = async () => {
    if (activeTabKey === 'flowDisplay') {
      if (typeof flowDisplayEnabled !== 'boolean' || flowDisplayEnabled === savedFlowDisplayEnabled) return;
      setSaving(true);
      try {
        const { enabled } = await updateFlowDisplaySettings(flowDisplayEnabled);
        flowDisplayForm.setFieldsValue({ enabled });
        setSavedFlowDisplayEnabled(enabled);
        message.success(tr("系统配置已保存"));
      } catch (error: any) {
        message.error(trf("保存失败: __VAR0__", [error.message]));
      } finally {
        setSaving(false);
      }
      return;
    }

    // 逐个校验，第一个出错的页签自动切过去，避免错误藏在其它页签里
    const sections = [
      { key: 'inference', validate: () => validateAndGetAllFields(inferenceForm) },
      { key: 'faceRecognition', validate: () => validateAndGetAllFields(faceForm) },
      { key: 'videoDecode', validate: () => validateAndGetAllFields(videoDecodeForm) },
      { key: 'recording', validate: () => validateAndGetAllFields(recordingForm) },
      { key: 'publicMedia', validate: () => validateAndGetAllFields(publicMediaForm) },
      { key: 'messageQueue', validate: () => validateAndGetAllFields(messageQueueForm) },
      { key: 'ops', validate: () => validateAndGetAllFields(opsForm) },
      { key: 'rotation', validate: () => validateAndGetAllFields(rotationForm) },
      { key: 'vl', validate: () => validateAndGetAllFields(vlForm) },
    ];
    const results = await Promise.allSettled(sections.map((section) => section.validate()));
    const firstErrorIndex = results.findIndex((result) => result.status === 'rejected');
    if (firstErrorIndex >= 0) {
      setActiveTabKey(sections[firstErrorIndex].key);
      message.error(tr("请完善当前页签中标红的必填项"));
      return;
    }
    const [
      inferenceValues,
      faceValues,
      videoDecodeValues,
      recordingValues,
      publicMediaValues,
      messageQueueValues,
      opsValues,
      rotationValues,
      vlValues,
    ] = results.map((result) => (result.status === 'fulfilled' ? result.value : undefined));
    try {
      setSaving(true);
      const { analysis_fps_mode, analysis_fps_value, decode_keyframes_only } = videoDecodeValues as VideoDecodeFormValues;
      const [, , , , , inferenceResponse, faceResponse] = await Promise.all([
        updateVlConfig(vlValues),
        updateSourceRotationConfig(rotationValues),
        updateVideoDecodeConfig({
          decode_keyframes_only,
          analysis_target_fps: analysis_fps_mode === 'unlimited'
            ? 0
            : analysis_fps_mode === 'custom' ? analysis_fps_value : null,
        }),
        updateRecordingStorageConfig(recordingValues),
        updateOpsNotificationConfig(opsValues),
        updateInferenceResourceConfig(inferenceValues),
        updateFaceRecognitionConfig(faceValues),
        updatePublicMediaConfig(publicMediaValues),
        updateMessageQueueConfig(messageQueueValues),
      ]);
      setInferenceResource(inferenceResponse);
      setFaceRecognition(faceResponse);
      setHasUnsavedChanges(false);
      message.success(tr("系统配置已保存"));
      await loadConfig();
    } catch (error: any) {
      if (error?.errorFields) {
        return;
      }
      message.error(trf("保存失败: __VAR0__", [error.message]));
    } finally {
      setSaving(false);
    }
  };

  const handleTestWebhook = async () => {
    try {
      const values = await opsForm.validateFields(['webhook_url', 'secret']);
      setTestingWebhook(true);
      await testOpsNotificationConfig({ ...opsForm.getFieldsValue(), ...values });
      message.success(tr("钉钉测试通知已发送"));
    } catch (error: any) {
      if (error?.errorFields) return;
      message.error(trf("测试通知失败: __VAR0__", [error.message]));
    } finally {
      setTestingWebhook(false);
    }
  };

  const handleTestMessageQueue = async () => {
    try {
      setTestingMq(true);
      const values = await messageQueueForm.validateFields();
      const response = await testMessageQueueConfig(values);
      if (response?.success) {
        message.success(response.message || tr("消息投递连接正常"));
      } else {
        message.error(response?.error || tr("测试连接失败"));
      }
    } catch (error: any) {
      message.error(trf("测试连接失败: __VAR0__", [error.message || error.error || tr("未知错误")]));
    } finally {
      setTestingMq(false);
    }
  };

  const handleCopyHttpPrompt = async () => {
    const copied = await copyToClipboard(httpReceiverPrompt);
    if (copied) {
      message.success(tr("接收端 Prompt 已复制"));
    } else {
      message.error(tr("复制失败，请手动选择并复制"));
    }
  };

  const handleTestObjectStorage = async () => {
    try {
      const values = await validateAndGetAllFields(publicMediaForm);
      setTestingObjectStorage(true);
      const response = values.delivery_mode === 'minio'
        ? await testMinioConfig(values)
        : await testObjectStorageConfig(values);
      message.success(response.message || (values.delivery_mode === 'minio' ? tr("MinIO 写入测试正常") : tr("对象存储连接正常")));
    } catch (error: any) {
      if (error?.errorFields) return;
      const modeLabel = mediaDeliveryMode === 'minio' ? 'MinIO' : tr("对象存储");
      message.error(trf("__VAR0__ 测试失败: __VAR1__", [modeLabel, error.message || error.error || tr("未知错误")]));
    } finally {
      setTestingObjectStorage(false);
    }
  };

  const handleRetryFailedDeliveries = async () => {
    try {
      setRetryingDeliveries(true);
      const response = await retryFailedAlertDeliveries();
      setDeliveryStats(response.delivery_stats);
      message.success(response.message);
    } catch (error: any) {
      message.error(trf("重新投递失败: __VAR0__", [error.message || error.error || tr("未知错误")]));
    } finally {
      setRetryingDeliveries(false);
    }
  };

  const settingsGroups = [
    {
      key: 'platform',
      title: tr("平台与授权"),
      items: [
        { key: 'license', label: tr("许可证"), icon: <SafetyCertificateOutlined />, instant: true },
        { key: 'apiKeys', label: 'API Key', icon: <KeyOutlined />, instant: true },
      ],
    },
    {
      key: 'inference',
      title: tr("推理与分析"),
      items: [
        { key: 'inference', label: tr("推理资源保护"), icon: <ThunderboltOutlined /> },
        { key: 'videoDecode', label: tr("视频解码"), icon: <VideoCameraOutlined /> },
        { key: 'rotation', label: tr("视频轮转"), icon: <SyncOutlined /> },
        { key: 'faceRecognition', label: tr("人脸识别"), icon: <TeamOutlined /> },
        { key: 'vl', label: tr("VL 核验"), icon: <SafetyCertificateOutlined /> },
      ],
    },
    {
      key: 'storage',
      title: tr("存储与展示"),
      items: [
        { key: 'recording', label: tr("录像与存储"), icon: <HddOutlined /> },
        { key: 'publicMedia', label: tr("告警媒体"), icon: <GlobalOutlined /> },
        { key: 'flowDisplay', label: tr("HDMI 客流大屏"), icon: <DesktopOutlined /> },
      ],
    },
    {
      key: 'notifications',
      title: tr("消息与通知"),
      items: [
        { key: 'messageQueue', label: tr("消息投递"), icon: <SendOutlined /> },
        { key: 'ops', label: tr("钉钉通知"), icon: <NotificationOutlined /> },
      ],
    },
  ];

  const isInstantSaveTab = ['apiKeys', 'license'].includes(activeTabKey);
  const showUnsavedBadge = !isInstantSaveTab && (activeTabKey === 'flowDisplay' ? flowDisplayDirty : hasUnsavedChanges);
  const saveScopeHint = isInstantSaveTab
    ? tr("本页操作即时生效")
    : activeTabKey === 'flowDisplay'
      ? tr("独立保存大屏开关")
      : tr("统一保存当前系统配置");

  return (
    <div className="system-settings-page">
      <PageHeader
        icon={<SettingOutlined />}
        eyebrow="SYSTEM CONTROL"
        title={tr("系统设置")}
        subtitle={tr("统一管理推理资源、人脸识别、录像存储、运维通知、视频轮转、API Key、VL 核验与消息投递配置。")}
        extra={(
          <div className="system-settings-save-bar">
            {showUnsavedBadge ? (
              <span className="system-settings-unsaved-badge" role="status">
                {tr("有未保存修改")}
              </span>
            ) : null}
            <span className="system-settings-save-hint">{saveScopeHint}</span>
            {!isInstantSaveTab ? (
              <Button
                variant="solid"
                icon={<SaveOutlined />}
                loading={saving}
                disabled={activeTabKey === 'flowDisplay' && !flowDisplayDirty}
                onClick={handleSave}
              >
                {tr("保存配置")}
              </Button>
            ) : null}
          </div>
        )}
      />

      {loading ? (
        <div className="system-settings-loading">
          <Spin size="large" />
        </div>
      ) : (
        <>
          <section className="node-identity-strip" aria-label={tr("当前系统节点身份")}>
            <div className="node-identity-primary">
              <span className="node-identity-icon" aria-hidden="true"><ApartmentOutlined /></span>
              <div>
                <span className="node-identity-eyebrow">{tr("当前系统节点")}</span>
                <Typography.Text
                  className="node-identity-value"
                  copyable={systemInfo?.node_id ? { text: systemInfo.node_id, tooltips: [tr("复制节点 ID"), tr("已复制")] } : false}
                >
                  {systemInfo?.node_id || tr("未获取")}
                </Typography.Text>
                <small>{tr("用于消息主题、告警来源标识和集群去重")}</small>
              </div>
            </div>
            <dl className="node-identity-meta">
              <div>
                <dt>{tr("身份来源")}</dt>
                <dd>{NODE_ID_SOURCE_LABELS[systemInfo?.node_id_source || ''] || systemInfo?.node_id_source || tr("未知")}</dd>
              </div>
              <div>
                <dt>{tr("主机名")}</dt>
                <dd title={systemInfo?.hostname}>{systemInfo?.hostname || tr("未知")}</dd>
              </div>
            </dl>
          </section>

          <div className="settings-workspace">
            <aside className="settings-workspace__nav" aria-label={tr("系统设置分类")}>
              {settingsGroups.map((group) => (
                <div key={group.key} className="settings-nav-group">
                  <div className="settings-nav-group__title">{group.title}</div>
                  <div className="settings-nav-group__items" role="tablist" aria-orientation="vertical">
                    {group.items.map((item) => {
                      const isActive = activeTabKey === item.key;
                      return (
                        <button
                          key={item.key}
                          type="button"
                          role="tab"
                          aria-selected={isActive}
                          className={`settings-nav-item ${isActive ? 'is-active' : ''}`}
                          onClick={() => setActiveTabKey(item.key)}
                        >
                          <span className="settings-nav-item__icon" aria-hidden="true">{item.icon}</span>
                          <span className="settings-nav-item__label">{item.label}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
            </aside>

            <div className="settings-workspace__content">
              <Tabs
                className="system-settings-tabs"
                activeKey={activeTabKey}
                onChange={setActiveTabKey}
                renderTabBar={() => <></>}
                items={[
            {
              key: 'license',
              label: (<span><SafetyCertificateOutlined /> {tr("许可证")}</span>),
              children: (
                <Card className="system-settings-card" title={<span><SafetyCertificateOutlined /> {tr("许可证与资源额度")}</span>}>
                  <LicenseSettingsCard />
                </Card>
              ),
            },
            {
              key: 'inference',
              label: (<span><SafetyCertificateOutlined /> {tr("推理资源保护")}</span>),
              children: (
                <Card
                  className="system-settings-card inference-resource-card"
                  title={<span><SafetyCertificateOutlined /> {tr("推理资源保护")}</span>}
                  extra={<span className="inference-config-source">{tr("自动兼容 ·")} {configSourceLabel(inferenceResource?.config_source)}</span>}
                >
                  <div className="inference-status-strip" aria-label={tr("推理资源运行状态")}>
                    <InferenceStatusMetric
                      label="Worker"
                      value={workerOnline ? tr("在线") : tr("离线")}
                      tone={workerOnline ? 'healthy' : 'danger'}
                      detail={inferenceStatus?.platform || inferenceCapabilities.platform || tr("未知平台")}
                    />
                    <InferenceStatusMetric
                      label={tr("共享服务")}
                      value={sharedServiceRunning ? tr("运行中") : tr("未运行")}
                      tone={sharedServiceRunning ? 'healthy' : sharedInferenceEnabled ? 'warning' : 'neutral'}
                      detail={effectiveInference?.shared_inference_enabled ? `PID ${inferenceStatus?.service_pid || '—'}` : tr("当前未生效")}
                    />
                    <InferenceStatusMetric
                      label={tr("共享模型")}
                      value={trf("__VAR0__ 个", [inferenceStatus?.model_count || 0])}
                      tone="neutral"
                      detail={trf("__VAR0__ 个引用", [inferenceModels.reduce((sum, model) => sum + (model.references || 0), 0)])}
                    />
                    {inferenceCapabilities.rknn_shared ? (
                      <InferenceStatusMetric
                        label={tr("RKNN 共享")}
                        value={effectiveInference?.rknn_shared_enabled
                          ? (effectiveInference.rknn_parallel_cores > 1
                            ? trf("__VAR0__ 核并行", [effectiveInference.rknn_parallel_cores])
                            : tr("单核串行"))
                          : tr("未启用")}
                        tone={effectiveInference?.rknn_shared_enabled ? 'healthy' : 'neutral'}
                        detail={effectiveInference?.rknn_shared_enabled ? tr("单进程调度 RKNN 模型") : tr("本地独立加载 RKNN")}
                      />
                    ) : (
                      <InferenceStatusMetric
                        label={tr("GPU 调度")}
                        value={effectiveInference?.gpu_scheduling_enabled ? trf("__VAR0__ 张卡", [inferenceGpus.length]) : tr("未启用")}
                        tone={gpuScheduler?.degraded_to_legacy ? 'warning' : effectiveInference?.gpu_scheduling_enabled ? 'healthy' : 'neutral'}
                        detail={gpuScheduler?.metrics_stale ? tr("NVML 指标已过期") : gpuScheduler?.degraded_to_legacy ? tr("已降级为旧模式") : tr("按预计显存动态选卡")}
                      />
                    )}
                    <InferenceStatusMetric
                      label={tr("内存余量")}
                      value={inferenceMemory ? formatMb(inferenceMemory.available_mb) : tr("暂无数据")}
                      tone={inferenceMemory && inferenceMemory.usage_percent >= 90 ? 'danger' : 'neutral'}
                      detail={inferenceMemory ? `Swap ${formatMb(inferenceMemory.swap_used_mb)}` : tr("等待 worker 心跳")}
                    />
                  </div>

                  <div className="inference-capability-row" aria-label={tr("平台推理能力")}>
                    <span>{tr("平台能力")}</span>
                    <CapabilityTag supported={Boolean(inferenceCapabilities.shared_ultralytics)}>{tr("Ultralytics 共享")}</CapabilityTag>
                    <CapabilityTag supported={Boolean(inferenceCapabilities.memory_admission)}>{tr("内存准入")}</CapabilityTag>
                    <CapabilityTag supported={Boolean(inferenceCapabilities.gpu_scheduling)}>{tr("多 GPU 调度")}</CapabilityTag>
                    <CapabilityTag supported={Boolean(inferenceCapabilities.oom_detection)}>{tr("OOM 检测")}</CapabilityTag>
                    <CapabilityTag supported={Boolean(inferenceCapabilities.rknn_shared)}>{tr("RKNN 共享")}</CapabilityTag>
                    {inferenceResource?.restart_required
                      ? <Tag color="red">{tr("需要重启 worker")}</Tag>
                      : inferenceResource?.config_pending
                        ? <Tag color="gold">{tr("等待 worker 应用")}</Tag>
                        : <Tag color="green">{tr("配置已生效")}</Tag>}
                  </div>

                  <Alert
                    type={inferenceStatus?.reconcile_error ? 'error' : !workerOnline ? 'warning' : inferenceResource?.config_pending ? 'info' : 'success'}
                    showIcon
                    className="system-settings-alert"
                    message={inferenceStatus?.reconcile_error
                      ? tr("共享推理服务应用失败")
                      : !workerOnline
                        ? tr("没有收到 worker 状态心跳")
                        : inferenceResource?.config_pending
                          ? tr("配置已保存，worker 正在自动应用")
                          : tr("推理资源保护配置已生效")}
                    description={tr("共享服务、RKNN 共享或 GPU 调度参数变化时会安全重建共享模型进程。开启 RKNN 共享后，RK3588 上的 RKNN 模型统一由单进程调度；ONNX 和直连 YOLO 仍按本地模型副本计算。")}
                  />

                  <Form form={inferenceForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <InferenceSectionTitle icon={<ThunderboltOutlined />} title={tr("多 GPU 动态调度")} description={tr("加载共享模型前按预计显存选择物理 GPU，并为冷启动预留容量")} />
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("启用 GPU 调度")} name="gpu_scheduling_enabled" valuePropName="checked" extra={tr("仅在 x86 Linux 且至少有两张可见 NVIDIA GPU 时生效；开启后会同时启用共享推理。")}>
                        <Switch
                          disabled={!inferenceCapabilities.gpu_scheduling}
                          onChange={(checked) => {
                            if (checked) inferenceForm.setFieldValue('shared_inference_enabled', true);
                          }}
                        />
                      </Form.Item>
                      <Form.Item label={tr("调度策略")} name="gpu_scheduling_policy">
                        <Select disabled={!gpuSchedulingEnabled} options={GPU_POLICY_OPTIONS} />
                      </Form.Item>
                      <Form.Item label={tr("允许使用的 GPU")} name="gpu_allowed_devices" extra={tr("留空表示使用全部可见 GPU。")}>
                        <Select mode="multiple" allowClear disabled={!gpuSchedulingEnabled} options={gpuOptions} placeholder={tr("全部可见 GPU")} />
                      </Form.Item>
                      <Form.Item label={tr("每卡保留显存（MB）")} name="gpu_memory_reserve_mb" rules={[{ required: gpuSchedulingEnabled, message: tr("请输入每卡保留显存") }]}>
                        <InputNumber min={0} max={1048576} precision={0} disabled={!gpuSchedulingEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("新模型预估显存（MB）")} name="gpu_new_model_default_mb" rules={[{ required: gpuSchedulingEnabled, message: tr("请输入新模型预估显存") }]}>
                        <InputNumber min={128} max={1048576} precision={0} disabled={!gpuSchedulingEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("模型显存余量（%）")} name="gpu_model_memory_margin_percent" rules={[{ required: gpuSchedulingEnabled, message: tr("请输入模型显存余量") }]}>
                        <InputNumber min={0} max={100} precision={1} disabled={!gpuSchedulingEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("OOM 卡冷却（秒）")} name="gpu_oom_cooldown_seconds" rules={[{ required: gpuSchedulingEnabled, message: tr("请输入 OOM 冷却时间") }]}>
                        <InputNumber min={1} max={86400} precision={0} disabled={!gpuSchedulingEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("NVML 失效策略")} name="gpu_failure_mode" extra={tr("推荐拒绝新模型，避免静默集中到 GPU 0。")}>
                        <Select disabled={!gpuSchedulingEnabled} options={GPU_FAILURE_MODE_OPTIONS} />
                      </Form.Item>
                      <Form.Item label={tr("NVML 快照有效期（秒）")} name="gpu_nvml_stale_seconds" rules={[{ required: gpuSchedulingEnabled, message: tr("请输入快照有效期") }]}>
                        <InputNumber min={1} max={3600} precision={0} disabled={!gpuSchedulingEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>

                    <InferenceSectionTitle icon={<ThunderboltOutlined />} title={tr("共享推理")} description={tr("相同模型只保留一份共享推理服务实例")} />
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("启用共享推理")} name="shared_inference_enabled" valuePropName="checked" extra={tr("GPU 调度与 RKNN 共享依赖共享推理；关闭共享推理会同时关闭两者。平台不支持时自动降级。")}>
                        <Switch
                          onChange={(checked) => {
                            if (!checked) {
                              inferenceForm.setFieldValue('gpu_scheduling_enabled', false);
                              inferenceForm.setFieldValue('rknn_shared_enabled', false);
                            }
                          }}
                        />
                      </Form.Item>
                      <Form.Item label={tr("请求队列长度")} name="queue_size" rules={[{ required: sharedInferenceEnabled, message: tr("请输入队列长度") }]}>
                        <InputNumber min={1} max={64} precision={0} disabled={!sharedInferenceEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("最大批量")} name="batch_max_size" rules={[{ required: sharedInferenceEnabled, message: tr("请输入最大批量") }]}>
                        <InputNumber min={1} max={64} precision={0} disabled={!sharedInferenceEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("批量等待（毫秒）")} name="batch_wait_ms" rules={[{ required: sharedInferenceEnabled, message: tr("请输入批量等待时间") }]}>
                        <InputNumber min={0} max={1000} precision={1} disabled={!sharedInferenceEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("请求超时（秒）")} name="request_timeout_seconds" rules={[{ required: sharedInferenceEnabled, message: tr("请输入请求超时") }]}>
                        <InputNumber min={1} max={1800} precision={1} disabled={!sharedInferenceEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("模型空闲回收（秒）")} name="model_idle_seconds" rules={[{ required: sharedInferenceEnabled, message: tr("请输入空闲回收时间") }]}>
                        <InputNumber min={10} max={86400} precision={0} disabled={!sharedInferenceEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>

                    <InferenceSectionTitle icon={<ThunderboltOutlined />} title={tr("RKNN 共享调度")} description={tr("在 RK3588 上通过单进程调度器统一复用 RKNN 模型，避免多进程并发调用原生驱动")} />
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("启用 RKNN 共享")} name="rknn_shared_enabled" valuePropName="checked" extra={tr("仅在 RK3588 上生效；开启后会同时启用共享推理，将 YOLO、OCR、人脸、ReID 与行人属性等 RKNN 模型统一交由单进程调度器运行。")}>
                        <Switch
                          disabled={!inferenceCapabilities.rknn_shared}
                          onChange={(checked) => {
                            if (checked) inferenceForm.setFieldValue('shared_inference_enabled', true);
                          }}
                        />
                      </Form.Item>
                      <Form.Item label={tr("NPU 并行核数")} name="rknn_parallel_cores" extra={tr("1 为单核串行；2～3 可将兼容的 YOLO 与 ReID 等请求分配到不同 NPU 核心并行。")}>
                        <Select disabled={!rknnSharedEnabled || !inferenceCapabilities.rknn_shared} options={RKNN_PARALLEL_CORES_OPTIONS} />
                      </Form.Item>
                    </div>

                    <InferenceSectionTitle icon={<HddOutlined />} title={tr("内存准入")} description={tr("在加载模型前保留系统安全水位，Swap 不计入可用容量")} />
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("启用内存准入")} name="inference_admission_enabled" valuePropName="checked">
                        <Switch />
                      </Form.Item>
                      <Form.Item label={tr("保留内存（MB）")} name="system_reserve_mb" rules={[{ required: inferenceAdmissionEnabled, message: tr("请输入保留内存") }]}>
                        <InputNumber min={256} max={1048576} precision={0} disabled={!inferenceAdmissionEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("保留内存比例（%）")} name="system_reserve_percent" extra={tr("MB 与比例取较大值。")} rules={[{ required: inferenceAdmissionEnabled, message: tr("请输入保留比例") }]}>
                        <InputNumber min={0} max={50} precision={1} disabled={!inferenceAdmissionEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("新模型预估（MB）")} name="new_model_default_mb" rules={[{ required: inferenceAdmissionEnabled, message: tr("请输入模型预估内存") }]}>
                        <InputNumber min={128} max={1048576} precision={0} disabled={!inferenceAdmissionEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("模型内存余量（%）")} name="model_memory_margin_percent" rules={[{ required: inferenceAdmissionEnabled, message: tr("请输入模型内存余量") }]}>
                        <InputNumber min={0} max={100} precision={1} disabled={!inferenceAdmissionEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>

                    <InferenceSectionTitle icon={<SafetyCertificateOutlined />} title={tr("OOM 熔断")} description={tr("模型或 source host 被系统终止后逐级退避，避免重启风暴")} />
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("启用 OOM 熔断")} name="oom_circuit_breaker_enabled" valuePropName="checked" extra={tr("非 Linux/cgroup 平台自动降级。")}>
                        <Switch />
                      </Form.Item>
                      <Form.Item label={tr("熔断失败次数")} name="oom_failure_threshold" rules={[{ required: oomCircuitEnabled, message: tr("请输入失败次数") }]}>
                        <InputNumber min={1} max={100} precision={0} disabled={!oomCircuitEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("熔断持续（秒）")} name="oom_circuit_open_seconds" rules={[{ required: oomCircuitEnabled, message: tr("请输入熔断时间") }]}>
                        <InputNumber min={30} max={86400} precision={0} disabled={!oomCircuitEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("稳定恢复（秒）")} name="oom_stable_reset_seconds" rules={[{ required: oomCircuitEnabled, message: tr("请输入恢复时间") }]}>
                        <InputNumber min={60} max={86400} precision={0} disabled={!oomCircuitEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("最大退避（秒）")} name="oom_restart_backoff_max_seconds" rules={[{ required: oomCircuitEnabled, message: tr("请输入最大退避时间") }]}>
                        <InputNumber min={30} max={86400} precision={0} disabled={!oomCircuitEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>
                  </Form>

                  {inferenceGpus.length > 0 ? (
                    <div className="inference-model-list" aria-label={tr("GPU 调度运行详情")}>
                      {inferenceGpus.map((gpu) => (
                        <div className="inference-model-row" key={gpu.uuid}>
                          <span className={`inference-model-dot ${gpu.cooldown_seconds > 0 ? '' : 'is-ready'}`} />
                          <strong>GPU {gpu.index} · {gpu.name}</strong>
                          <span>{tr("显存")} {formatMb(gpu.used_mb)} / {formatMb(gpu.total_mb)}</span>
                          <span>{tr("预留")} {formatMb(gpu.pending_reserved_mb)}</span>
                          <span>{gpu.assignment_count} {tr("个模型")}</span>
                          <span>{tr("利用率")} {gpu.utilization_percent ?? '—'}%</span>
                          <span>{gpu.cooldown_seconds > 0 ? trf("冷却 __VAR0__s", [gpu.cooldown_seconds.toFixed(0)]) : tr("可分配")}</span>
                        </div>
                      ))}
                    </div>
                  ) : null}

                  {inferenceModels.length > 0 ? (
                    <div className="inference-model-list" aria-label={tr("共享模型运行详情")}>
                      {inferenceModels.map((model, index) => (
                        <div className="inference-model-row" key={`${model.model_id ?? 'model'}-${model.pid ?? index}`}>
                          <span className={`inference-model-dot ${model.ready ? 'is-ready' : ''}`} />
                          <strong>{tr("模型")} {model.model_id ?? tr("未知")}</strong>
                          <span>{model.gpu_index === null || model.gpu_index === undefined ? model.device || tr("未绑卡") : `GPU ${model.gpu_index}`}</span>
                          <span>{tr("显存")} {formatMb(model.actual_gpu_mb ?? model.reserved_gpu_mb)}</span>
                          <span>PSS {formatMb(model.pss_mb)}</span>
                          <span>{model.references || 0} {tr("个引用")}</span>
                          <span>{tr("队列")} {model.queue_depth ?? '—'}</span>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </Card>
              ),
            },
            {
              key: 'faceRecognition',
              label: (<span><TeamOutlined /> {tr("人脸识别")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><TeamOutlined /> {tr("人脸识别运行策略")}</span>}
                  extra={(
                    <span className="inference-config-source">
                      {tr("来源：")}{faceRecognition?.config_source === 'database'
                        ? tr("系统配置")
                        : faceRecognition?.config_source === 'cache'
                          ? tr("上次有效配置")
                          : tr("内置默认值")}
                    </span>
                  )}
                >
                  <Alert
                    type="info"
                    showIcon
                    className="system-settings-alert"
                    message={tr("运行策略由系统设置统一管理")}
                    description={tr("保留期对新事件立即生效；默认后端和商用门禁对下一次加载的人脸模型实例生效。各工作流仍可显式覆盖默认后端。")}
                  />

                  <Form form={faceForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <div className="system-settings-form-grid">
                      <Form.Item
                        label={tr("全局默认推理后端")}
                        name="inference_backend"
                        extra={tr("推荐保持自动选择，以便同一配置在 RK、Jetson、x86 CPU/GPU 等架构间迁移。")}
                        rules={[{ required: true, message: tr("请选择默认推理后端") }]}
                      >
                        <Select
                          options={(faceRecognition?.available_backends || ['auto']).map((backend) => ({
                            value: backend,
                            label: FACE_BACKEND_LABELS[backend] || backend,
                          }))}
                        />
                      </Form.Item>
                      <Form.Item
                        label={tr("只允许已声明可商用的模型")}
                        name="require_commercial_models"
                        valuePropName="checked"
                        extra={tr("开启后，未勾选“许可证允许商用”的模型包会被拒绝加载。")}
                      >
                        <Switch checkedChildren={tr("强制")} unCheckedChildren={tr("不强制")} />
                      </Form.Item>
                      <Form.Item
                        label={tr("已识别事件保留（天）")}
                        name="known_retention_days"
                        extra={tr("设置为 0 时不再持久化新的已识别事件及抓拍。")}
                        rules={[{ required: true, message: tr("请输入保留天数") }]}
                      >
                        <InputNumber min={0} max={3650} precision={0} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item
                        label={tr("陌生人事件保留（天）")}
                        name="unknown_retention_days"
                        extra={tr("陌生人抓拍通常更敏感，建议使用更短的保留期；0 表示不持久化。")}
                        rules={[{ required: true, message: tr("请输入保留天数") }]}
                      >
                        <InputNumber min={0} max={3650} precision={0} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>
                  </Form>

                  <Alert
                    type="warning"
                    showIcon
                    className="system-settings-alert"
                    message={tr("仍需在启动环境中提供生物数据密钥")}
                    description={tr("数据目录、加密密钥和可信推理插件涉及卷挂载、密钥注入或 Python 模块加载，仍属于启动级配置；页面不会读取或回显密钥。")}
                  />
                </Card>
              ),
            },
            {
              key: 'videoDecode',
              label: (<span><VideoCameraOutlined /> {tr("视频解码")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><VideoCameraOutlined /> {tr("视频解码策略")}</span>}
                  extra={<span className="inference-config-source">{tr("来源：")}{videoDecodeConfigSource === 'database' ? tr("系统配置") : tr("环境变量默认值")}</span>}
                >
                  <Alert
                    type={decodeKeyframesOnly ? 'warning' : 'success'}
                    showIcon
                    className="system-settings-alert"
                    message={decodeKeyframesOnly ? tr("仅解码关键帧已开启") : tr("当前解码全部帧")}
                    description={decodeKeyframesOnly
                      ? tr("仅适合明确接受降低时间分辨率的场景；保存后，继承系统配置的视频源会在 5 秒内自动重启。")
                      : tr("解码后的画面按分析帧率送入编排。")}
                  />

                  <Form form={videoDecodeForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <Form.Item
                      label={tr("仅解码关键帧")}
                      name="decode_keyframes_only"
                      valuePropName="checked"
                      extra={tr("单个视频源中明确设置的开关优先于此全局配置；选择“继承系统配置”的视频源使用这里的值。")}
                    >
                      <Switch checkedChildren={tr("开启")} unCheckedChildren={tr("关闭")} />
                    </Form.Item>
                    <Form.Item
                      name="analysis_fps_mode"
                      label={tr("全局分析帧率上限")}
                      extra={tr("每路分析帧率受视频源自身的解码帧率约束。提高帧率会增加共享内存和推理负载。保存后，受影响的视频源逐路重启。")}
                    >
                      <Select options={[
                        {
                          value: 'default',
                          label: defaultAnalysisFps == null
                            ? tr("使用部署默认值")
                            : trf("使用部署默认值（__VAR0__ FPS）", [defaultAnalysisFps]),
                        },
                        { value: 'custom', label: tr("自定义上限") },
                        { value: 'unlimited', label: tr("不设全局上限，跟随视频源") },
                      ]} />
                    </Form.Item>
                    {analysisFpsMode === 'custom' ? (
                      <Form.Item
                        name="analysis_fps_value"
                        label={tr("分析帧率上限（FPS）")}
                        rules={[{ required: true, type: 'integer', min: 1, message: tr("请输入大于等于 1 的整数") }]}
                      >
                        <InputNumber min={1} precision={0} style={{ width: '100%' }} />
                      </Form.Item>
                    ) : null}
                  </Form>
                  {analysisSources.length > 0 ? (
                    <div className="system-settings-analysis-table">
                      <table>
                        <thead>
                          <tr>
                            <th scope="col">{tr("视频源")}</th>
                            <th scope="col">{tr("当前目标帧率")}</th>
                            <th scope="col">{tr("分析缓冲区")}</th>
                            <th scope="col">{tr("编排实际处理帧率")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {analysisSources.map((source) => (
                            <tr key={source.source_id}>
                              <th scope="row">{source.source_name}</th>
                              <td>{source.target_fps} FPS</td>
                              <td>{(source.buffer_bytes / 1048576).toFixed(1)} MiB</td>
                              <td>
                                {source.workflows.map((workflow) => (
                                  <div key={workflow.id}>{workflow.name} · {workflow.fps.toFixed(2)} FPS</div>
                                ))}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <Typography.Text type="secondary">{tr("等待视频源上报实际分析帧率")}</Typography.Text>
                  )}
                </Card>
              ),
            },
            {
              key: 'flowDisplay',
              label: (<span><DesktopOutlined aria-hidden="true" /> {tr("HDMI 客流大屏")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><DesktopOutlined aria-hidden="true" /> {tr("HDMI 客流大屏")}</span>}
                >
                  <Form form={flowDisplayForm} name="flow-display" layout="vertical">
                    <Form.Item
                      label={tr("启用 HDMI 客流大屏")}
                      name="enabled"
                      valuePropName="checked"
                      extra={tr("保存后，已部署的显示主机会在 HDMI 接入时启动客流大屏。关闭后退出大屏。")}
                    >
                      <Switch disabled={savedFlowDisplayEnabled === null || saving} />
                    </Form.Item>
                  </Form>
                </Card>
              ),
            },
            {
              key: 'recording',
              label: (<span><VideoCameraOutlined /> {tr("录像与存储")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><VideoCameraOutlined /> {tr("录像与存储保护")}</span>}
                >
                  <Alert
                    type={recordingEnabled ? 'warning' : 'success'}
                    showIcon
                    className="system-settings-alert"
                    message={recordingEnabled ? tr("录像已开启，会持续占用磁盘空间") : tr("录像默认关闭")}
                    description={tr("配置保存后 worker 会自动重建相关缓冲区。媒体目录超过上限时按最老文件优先覆盖；磁盘低于安全水位时会提前回收。")}
                  />

                  <Form form={recordingForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <div className="system-settings-form-grid">
                      <Form.Item
                        label={tr("启用告警录像")}
                        name="recording_enabled"
                        valuePropName="checked"
                        extra={tr("仅影响告警前后录像，告警图片仍会保存并受容量上限保护。")}
                      >
                        <Switch />
                      </Form.Item>

                      <Form.Item
                        label={tr("录像帧率（FPS）")}
                        name="recording_fps"
                        rules={[{ required: recordingEnabled, message: tr("请输入录像帧率") }]}
                      >
                        <InputNumber min={1} max={30} precision={0} disabled={!recordingEnabled} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("告警前录像（秒）")}
                        name="pre_alert_seconds"
                        rules={[{ required: recordingEnabled, message: tr("请输入告警前录像时长") }]}
                      >
                        <InputNumber min={0} max={300} precision={0} disabled={!recordingEnabled} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("告警后录像（秒）")}
                        name="post_alert_seconds"
                        rules={[{ required: recordingEnabled, message: tr("请输入告警后录像时长") }]}
                      >
                        <InputNumber min={0} max={300} precision={0} disabled={!recordingEnabled} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("录像目录上限（GB）")}
                        name="video_max_gb"
                        extra={tr("达到上限后回收到约 90%，避免频繁逐文件清理。")}
                        rules={[{ required: true, message: tr("请输入录像容量上限") }]}
                      >
                        <InputNumber min={1} max={4096} precision={1} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("自动停录像水位（%）")}
                        name="stop_recording_percent"
                        extra={tr("磁盘达到该使用率后，正在进行和后续录像都会停止。")}
                        rules={[{ required: true, message: tr("请输入自动停录像水位") }]}
                      >
                        <InputNumber min={1} max={98} precision={1} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("仅保留元数据水位（%）")}
                        name="metadata_only_percent"
                        dependencies={['stop_recording_percent']}
                        extra={tr("达到后不再写入告警图片、临时图片和录像。")}
                        rules={[
                          { required: true, message: tr("请输入仅保留元数据水位") },
                          ({ getFieldValue }) => ({
                            validator(_, value) {
                              if (Number(value) > Number(getFieldValue('stop_recording_percent'))) {
                                return Promise.resolve();
                              }
                              return Promise.reject(new Error(tr("必须高于自动停录像水位")));
                            },
                          }),
                        ]}
                      >
                        <InputNumber min={2} max={99} precision={1} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("图片目录上限（GB）")}
                        name="image_max_gb"
                        rules={[{ required: true, message: tr("请输入图片容量上限") }]}
                      >
                        <InputNumber min={1} max={4096} precision={1} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("告警图片保留（天）")}
                        name="image_retention_days"
                        extra={tr("0 表示不按天删除，仅在目录超限或磁盘空间不足时清理；大于 0 时，到期也会删除，即使目录未满。保存后从下一轮清理生效。")}
                        rules={[{ required: true, message: tr("请输入保留天数") }]}
                      >
                        <InputNumber min={0} max={3650} precision={0} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("告警录像保留（天）")}
                        name="video_retention_days"
                        extra={tr("0 表示不按天删除，仅在目录超限或磁盘空间不足时清理；大于 0 时，到期也会删除，即使目录未满。保存后从下一轮清理生效。")}
                        rules={[{ required: true, message: tr("请输入保留天数") }]}
                      >
                        <InputNumber min={0} max={3650} precision={0} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("最低剩余空间（GB）")}
                        name="min_free_gb"
                        extra={tr("低于该水位时，即使尚未达到目录上限，也会优先淘汰最老录像和图片。")}
                        rules={[{ required: true, message: tr("请输入最低剩余空间") }]}
                      >
                        <InputNumber min={1} max={4096} precision={1} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>
                  </Form>

                  {storageUsage ? (
                    <div className="storage-usage-panel" aria-label={tr("当前媒体存储用量")}>
                      <StorageUsageItem
                        label={tr("录像")}
                        usedBytes={storageUsage.video_bytes}
                        maxGb={videoMaxGb}
                      />
                      <StorageUsageItem
                        label={tr("图片")}
                        usedBytes={storageUsage.image_bytes}
                        maxGb={imageMaxGb}
                      />
                      <div className="storage-free-space">
                        <DatabaseOutlined />
                        {trf("磁盘使用率 __VAR0__%，剩余 __VAR1__ / __VAR2__", [storageUsage.disk_used_percent.toFixed(1), formatBytes(storageUsage.disk_free_bytes), formatBytes(storageUsage.disk_total_bytes)])}
                        <span className={`storage-pressure-badge storage-pressure-${storageUsage.pressure_level}`}>
                          {pressureLevelLabel(storageUsage.pressure_level)}
                        </span>
                      </div>
                    </div>
                  ) : null}
                </Card>
              ),
            },
            {
              key: 'publicMedia',
              label: (<span><GlobalOutlined /> {tr("告警媒体")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><GlobalOutlined /> {tr("告警媒体交付")}</span>}
                  extra={(mediaDeliveryMode === 'object_storage' || mediaDeliveryMode === 'minio') ? (
                    <Button icon={<ApiOutlined />} loading={testingObjectStorage} onClick={handleTestObjectStorage}>
                      {mediaDeliveryMode === 'minio' ? tr("测试 MinIO 写入") : tr("测试对象存储")}
                    </Button>
                  ) : undefined}
                >
                  <Alert
                    type="info"
                    showIcon
                    className="system-settings-alert"
                    message={tr("消息投递使用持久化异步任务")}
                    description={tr("URL 模式保持当前行为：录像走 Nginx 公开目录 /api/video/，告警导出 ZIP 走 /media/exports/，不再经过 API 进程，避免大文件 502。消息内嵌模式发送 Base64 标注图；对象存储模式先发文字告警，上传成功后再发送媒体就绪消息；MinIO 直传模式提前确定对象路径一次性发送告警消息，标注图与告警视频由后台独立通道异步直传中心 MinIO。")}
                  />

                  <Form form={publicMediaForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("媒体交付模式")} name="delivery_mode" rules={[{ required: true, message: tr("请选择媒体交付模式") }]}>
                        <Select options={[
                          { value: 'url', label: tr("盒子 URL（默认）") },
                          { value: 'inline', label: tr("消息内嵌图片") },
                          { value: 'object_storage', label: tr("S3 兼容对象存储") },
                          { value: 'minio', label: tr("MinIO 直传（图片 + 视频）") },
                        ]} />
                      </Form.Item>

                      {mediaDeliveryMode === 'url' ? (
                        <>
                          <Form.Item
                            className="system-settings-field-span-2"
                            label={tr("公共访问地址")}
                            name="public_base_url_override"
                            rules={[{ type: 'url', message: tr("请输入有效的 HTTP/HTTPS 地址") }]}
                            extra={trf("例如 https://video.example.com；留空时继承环境变量。当前生效：__VAR0__", [publicMediaConfig?.public_base_url || tr("仅相对路径")])}
                          >
                            <Input placeholder="https://video.example.com" />
                          </Form.Item>
                          <Form.Item label={tr("生成签名媒体 URL")} name="sign_media_urls" valuePropName="checked">
                            <Switch />
                          </Form.Item>
                          <Form.Item label={tr("链接有效期（小时）")} name="media_url_ttl_hours" rules={[{ required: mediaSigningEnabled, message: tr("请输入链接有效期") }]}>
                            <InputNumber min={1} max={720} precision={0} disabled={!mediaSigningEnabled} style={{ width: '100%' }} />
                          </Form.Item>
                        </>
                      ) : null}

                      {mediaDeliveryMode === 'inline' ? (
                        <>
                          <Form.Item label={tr("最大消息图片（字节）")} name={['inline', 'max_bytes']} rules={[{ required: true, message: tr("请输入大小上限") }]}>
                            <InputNumber min={32768} max={8388608} precision={0} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("图片最大边（像素）")} name={['inline', 'max_edge']} rules={[{ required: true, message: tr("请输入最大边") }]}>
                            <InputNumber min={320} max={4096} precision={0} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("JPEG 初始质量")} name={['inline', 'jpeg_quality']} rules={[{ required: true, message: tr("请输入图片质量") }]}>
                            <InputNumber min={30} max={95} precision={0} style={{ width: '100%' }} />
                          </Form.Item>
                        </>
                      ) : null}

                      {mediaDeliveryMode === 'object_storage' ? (
                        <>
                          <Form.Item className="system-settings-field-span-2" label="Endpoint" name={['object_storage', 'endpoint_url']} rules={[{ required: true, message: tr("请输入 Endpoint") }, { type: 'url', message: tr("请输入有效的 HTTP/HTTPS 地址") }]}>
                            <Input placeholder="https://s3.example.com" />
                          </Form.Item>
                          <Form.Item label="Region" name={['object_storage', 'region']}>
                            <Input placeholder={tr("us-east-1（可选）")} />
                          </Form.Item>
                          <Form.Item label="Bucket" name={['object_storage', 'bucket']} rules={[{ required: true, message: tr("请输入 Bucket") }]}>
                            <Input placeholder="video-alerts" />
                          </Form.Item>
                          <Form.Item label="Access Key ID" name={['object_storage', 'access_key_id']} rules={[{ required: true, message: tr("请输入 Access Key ID") }]}>
                            <Input autoComplete="off" />
                          </Form.Item>
                          <Form.Item
                            label="Secret Access Key"
                            name={['object_storage', 'secret_access_key']}
                            rules={[{ required: !publicMediaConfig?.object_storage?.secret_configured, message: tr("请输入 Secret Access Key") }]}
                            extra={publicMediaConfig?.object_storage?.secret_configured ? tr("已配置；留空保持原值") : tr("尚未配置")}
                          >
                            <Input.Password autoComplete="new-password" />
                          </Form.Item>
                          <Form.Item label={tr("对象前缀")} name={['object_storage', 'key_prefix']}>
                            <Input placeholder="alerts" />
                          </Form.Item>
                          <Form.Item label={tr("预签名有效期（小时）")} name={['object_storage', 'presigned_url_ttl_hours']} rules={[{ required: true, message: tr("请输入有效期") }]}>
                            <InputNumber min={1} max={168} precision={0} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("Path-style 寻址")} name={['object_storage', 'force_path_style']} valuePropName="checked">
                            <Switch />
                          </Form.Item>
                          <Form.Item label={tr("验证 TLS 证书")} name={['object_storage', 'verify_ssl']} valuePropName="checked">
                            <Switch />
                          </Form.Item>
                        </>
                      ) : null}

                      {mediaDeliveryMode === 'minio' ? (
                        <>
                          <Form.Item
                            className="system-settings-field-span-2"
                            label="MinIO Endpoint"
                            name={['minio', 'endpoint_url']}
                            rules={[{ required: true, message: tr("请输入 MinIO Endpoint") }, { type: 'url', message: tr("请输入有效的 HTTP/HTTPS 地址") }]}
                            extra={tr("支持 HTTP 或 HTTPS，例如 http://1.2.3.4:9000 或 https://minio.example.com")}
                          >
                            <Input placeholder="http://1.2.3.4:9000" />
                          </Form.Item>
                          <Form.Item label="Bucket" name={['minio', 'bucket']} rules={[{ required: true, message: tr("请输入 Bucket") }]}>
                            <Input placeholder="alert-media" />
                          </Form.Item>
                          <Form.Item label="Region" name={['minio', 'region']}>
                            <Input placeholder={tr("us-east-1（可选）")} />
                          </Form.Item>
                          <Form.Item label="Access Key ID" name={['minio', 'access_key_id']} rules={[{ required: true, message: tr("请输入 Access Key ID") }]}>
                            <Input autoComplete="off" />
                          </Form.Item>
                          <Form.Item
                            label="Secret Access Key"
                            name={['minio', 'secret_access_key']}
                            rules={[{ required: !publicMediaConfig?.minio?.secret_configured, message: tr("请输入 Secret Access Key") }]}
                            extra={publicMediaConfig?.minio?.secret_configured ? tr("已配置；留空保持原值") : tr("建议使用仅允许 PutObject 的只写凭证")}
                          >
                            <Input.Password autoComplete="new-password" />
                          </Form.Item>
                          <Form.Item label={tr("对象前缀")} name={['minio', 'key_prefix']}>
                            <Input placeholder="alerts" />
                          </Form.Item>
                          <Form.Item label={tr("上传超时（秒）")} name={['minio', 'upload_timeout_seconds']} rules={[{ required: true, message: tr("请输入上传超时") }]}>
                            <InputNumber min={10} max={1800} precision={0} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("Path-style 寻址")} name={['minio', 'force_path_style']} valuePropName="checked">
                            <Switch />
                          </Form.Item>
                          <Form.Item label={tr("验证 TLS 证书")} name={['minio', 'verify_ssl']} valuePropName="checked">
                            <Switch />
                          </Form.Item>
                        </>
                      ) : null}

                      <Form.Item label={tr("最大尝试次数")} name={['async_delivery', 'max_attempts']} rules={[{ required: true, message: tr("请输入最大尝试次数") }]}>
                        <InputNumber min={1} max={100} precision={0} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("初始退避（秒）")} name={['async_delivery', 'initial_backoff_seconds']} rules={[{ required: true, message: tr("请输入初始退避") }]}>
                        <InputNumber min={1} max={300} precision={0} style={{ width: '100%' }} />
                      </Form.Item>
                      <Form.Item label={tr("最大退避（秒）")} name={['async_delivery', 'max_backoff_seconds']} rules={[{ required: true, message: tr("请输入最大退避") }]}>
                        <InputNumber min={1} max={86400} precision={0} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>
                  </Form>

                  <div className="delivery-status-row" aria-label={tr("异步投递状态")}>
                    <Tag>{tr("待投递")} {deliveryStats.pending}</Tag>
                    <Tag color="processing">{tr("处理中")} {deliveryStats.processing}</Tag>
                    <Tag color="warning">{tr("重试中")} {deliveryStats.retrying}</Tag>
                    <Tag color={deliveryStats.failed ? 'error' : 'default'}>{tr("失败")} {deliveryStats.failed}</Tag>
                    <Button size="small" icon={<SyncOutlined />} loading={retryingDeliveries} disabled={!deliveryStats.failed} onClick={handleRetryFailedDeliveries}>
                      {tr("重试失败任务")}
                    </Button>
                  </div>
                </Card>
              ),
            },
            {
              key: 'messageQueue',
              label: (<span><ApiOutlined /> {tr("消息投递")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><ApiOutlined /> {tr("消息投递")}</span>}
                  extra={
                    <Button
                      icon={<ApiOutlined />}
                      loading={testingMq}
                      onClick={handleTestMessageQueue}
                      disabled={!messageQueueEnabled}
                    >
                      {messageQueueProvider === 'http' ? tr("发送测试事件") : tr("测试连接")}
                    </Button>
                  }
                >
                  <Alert
                    type={messageQueueEnabled ? 'info' : 'warning'}
                    showIcon
                    className="system-settings-alert"
                    message={messageQueueEnabled ? trf("__VAR0__ 预警投递已启用", [messageQueueProvider.toUpperCase()]) : tr("预警消息投递未启用")}
                    description={tr("系统每次只使用一个通道。MQTT 为默认通道，RabbitMQ 用于兼容现有消费端，HTTP 用于直接调用接收端 API。所有通道均复用持久化异步投递与失败重试。")}
                  />

                  <Form form={messageQueueForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("启用消息投递")} name="enabled" valuePropName="checked" extra={tr("关闭后不再连接或投递。")}>
                        <Switch />
                      </Form.Item>

                      <Form.Item
                        label={tr("投递通道")}
                        name="provider"
                        rules={[{ required: true, message: tr("请选择提供方") }]}
                      >
                        <Select
                          disabled={!messageQueueEnabled}
                          options={[
                            { value: 'mqtt', label: tr("MQTT（推荐）") },
                            { value: 'rabbitmq', label: tr("RabbitMQ（兼容）") },
                            { value: 'http', label: 'HTTP API' },
                          ]}
                        />
                      </Form.Item>

                      {messageQueueProvider === 'mqtt' ? (
                        <>
                          <Form.Item label={tr("Broker 主机")} name={['mqtt', 'host']} rules={[{ required: messageQueueEnabled, message: tr("请输入 Broker 主机") }]}>
                            <Input placeholder={tr("mqtt 或 10.0.4.15")} disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("端口")} name={['mqtt', 'port']} rules={[{ required: messageQueueEnabled, message: tr("请输入端口") }]}>
                            <InputNumber min={1} max={65535} precision={0} disabled={!messageQueueEnabled} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("用户名")} name={['mqtt', 'username']} extra={tr("外部 Broker 允许匿名时可以留空。")}>
                            <Input placeholder="video-ba" disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("密码")} name={['mqtt', 'password']} extra={tr("留空则保留已保存的密码。内置 Broker 首次部署可执行 docker compose exec mqtt cat /mosquitto/secrets/initial-password 获取随机密码。")}>
                            <Input.Password placeholder={tr("请输入密码")} disabled={!messageQueueEnabled} autoComplete="new-password" />
                          </Form.Item>
                          <Form.Item label={tr("主题前缀")} name={['mqtt', 'topic_prefix']} rules={[{ required: messageQueueEnabled, message: tr("请输入主题前缀") }]} extra={tr("实际主题：{前缀}/{node_id}/{alert_type}；不允许 + 和 #。")}>
                            <Input placeholder="video/alert" disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item
                            label={tr("投递客流穿越事件")}
                            name={['mqtt', 'publish_people_flow']}
                            valuePropName="checked"
                            extra={tr("逐条投递进出记录。抓拍图使用告警媒体设置。")}
                          >
                            <Switch disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("连接超时（秒）")} name={['mqtt', 'connection_timeout_seconds']} rules={[{ required: messageQueueEnabled, message: tr("请输入连接超时") }]}>
                            <InputNumber min={1} max={300} precision={0} disabled={!messageQueueEnabled} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("PUBACK 超时（秒）")} name={['mqtt', 'publish_timeout_seconds']} rules={[{ required: messageQueueEnabled, message: tr("请输入确认超时") }]}>
                            <InputNumber min={1} max={300} precision={0} disabled={!messageQueueEnabled} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("Keep Alive（秒）")} name={['mqtt', 'keepalive_seconds']} rules={[{ required: messageQueueEnabled, message: tr("请输入 Keep Alive") }]}>
                            <InputNumber min={5} max={3600} precision={0} disabled={!messageQueueEnabled} style={{ width: '100%' }} />
                          </Form.Item>
                        </>
                      ) : messageQueueProvider === 'rabbitmq' ? (
                        <>
                          <Form.Item label={tr("主机地址")} name={['rabbitmq', 'host']} rules={[{ required: messageQueueEnabled, message: tr("请输入主机地址") }]}>
                            <Input placeholder={tr("rabbitmq 或 10.0.4.15")} disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("端口")} name={['rabbitmq', 'port']} rules={[{ required: messageQueueEnabled, message: tr("请输入端口") }]}>
                            <InputNumber min={1} max={65535} precision={0} disabled={!messageQueueEnabled} style={{ width: '100%' }} />
                          </Form.Item>
                          <Form.Item label={tr("虚拟主机")} name={['rabbitmq', 'vhost']} rules={[{ required: messageQueueEnabled, message: tr("请输入虚拟主机") }]}>
                            <Input placeholder="/" disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("用户名")} name={['rabbitmq', 'username']} rules={[{ required: messageQueueEnabled, message: tr("请输入用户名") }]}>
                            <Input placeholder="admin" disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("密码")} name={['rabbitmq', 'password']} extra={tr("留空则保留已保存的密码。")}>
                            <Input.Password placeholder={tr("请输入密码")} disabled={!messageQueueEnabled} autoComplete="new-password" />
                          </Form.Item>
                          <Form.Item label={tr("交换机名称")} name={['rabbitmq', 'alert_exchange']} rules={[{ required: messageQueueEnabled, message: tr("请输入交换机名称") }]}>
                            <Input placeholder="video_alerts" disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("交换机类型")} name={['rabbitmq', 'exchange_type']} rules={[{ required: messageQueueEnabled, message: tr("请选择交换机类型") }]}>
                            <Select disabled={!messageQueueEnabled} options={[{ value: 'topic', label: tr("topic（按节点/类型订阅）") }, { value: 'direct', label: tr("direct（固定 routing key）") }]} />
                          </Form.Item>
                          <Form.Item label="Routing Key" name={['rabbitmq', 'alert_routing_key']} extra={tr("仅 direct 模式使用。")}>
                            <Input placeholder="alert" disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("队列名")} name={['rabbitmq', 'alert_queue']} extra={tr("生产者不声明队列，仅作消费端约定。")}>
                            <Input placeholder="video_alerts" disabled={!messageQueueEnabled} />
                          </Form.Item>
                          <Form.Item label={tr("连接超时（秒）")} name={['rabbitmq', 'connection_timeout_seconds']} rules={[{ required: messageQueueEnabled, message: tr("请输入连接超时") }]}>
                            <InputNumber min={1} max={300} precision={0} disabled={!messageQueueEnabled} style={{ width: '100%' }} />
                          </Form.Item>
                        </>
                      ) : (
                        <>
                          <Form.Item
                            className="system-settings-field-span-2"
                            label={tr("接收端 URL")}
                            name={['http', 'endpoint_url']}
                            rules={[
                              { required: messageQueueEnabled, message: tr("请输入接收端 URL") },
                              { type: 'url', message: tr("请输入有效的 HTTP/HTTPS 地址") },
                            ]}
                            extra={tr("告警和测试事件都会以 application/json POST 到该地址；不会跟随重定向。")}
                          >
                            <Input placeholder="https://receiver.example.com/api/v1/video-ba/events" disabled={!messageQueueEnabled} />
                          </Form.Item>

                          <Form.Item label={tr("请求超时（秒）")} name={['http', 'timeout_seconds']} rules={[{ required: messageQueueEnabled, message: tr("请输入请求超时") }]}>
                            <InputNumber min={1} max={300} precision={0} disabled={!messageQueueEnabled} style={{ width: '100%' }} />
                          </Form.Item>

                          <Form.Item
                            label={tr("HMAC-SHA256 共享密钥")}
                            name={['http', 'hmac_secret']}
                            rules={[
                              {
                                required: messageQueueEnabled && !messageQueueForm.getFieldValue(['http', 'hmac_secret_configured']),
                                message: tr("请输入 HMAC 共享密钥"),
                              },
                              { min: 16, message: tr("共享密钥至少需要 16 个字符") },
                            ]}
                            extra={tr("HTTP 投递固定使用 HMAC-SHA256。发送端和接收端配置相同密钥；密钥不会随请求发送，留空会保留已保存的值。生产环境建议使用至少 32 位随机字符串。")}
                          >
                            <Input.Password placeholder={tr("请输入至少 16 个字符的共享密钥")} disabled={!messageQueueEnabled} autoComplete="new-password" />
                          </Form.Item>

                          <Form.List name={['http', 'custom_headers']}>
                            {(fields, { add, remove }) => (
                              <div className="http-header-editor system-settings-field-span-2">
                                <div className="http-header-editor__heading">
                                  <div>
                                    <strong>{tr("自定义请求头")}</strong>
                                    <span>{tr("请求头值保存后全部脱敏；留空保留原值。")}</span>
                                  </div>
                                  <Button
                                    size="small"
                                    icon={<PlusOutlined />}
                                    onClick={() => add({ name: '', value: '' })}
                                    disabled={!messageQueueEnabled}
                                  >
                                    {tr("添加请求头")}
                                  </Button>
                                </div>
                                {fields.length === 0 ? (
                                  <div className="http-header-editor__empty">{tr("没有额外请求头")}</div>
                                ) : fields.map((field) => (
                                  <div className="http-header-editor__row" key={field.key}>
                                    <Form.Item
                                      {...field}
                                      key={`${field.key}-name`}
                                      name={[field.name, 'name']}
                                      rules={[{ required: true, message: tr("请输入请求头名称") }]}
                                    >
                                      <Input placeholder="X-API-Key" disabled={!messageQueueEnabled} />
                                    </Form.Item>
                                    <Form.Item {...field} key={`${field.key}-value`} name={[field.name, 'value']}>
                                      <Input.Password placeholder={tr("留空保留已保存值")} disabled={!messageQueueEnabled} autoComplete="new-password" />
                                    </Form.Item>
                                    <Button
                                      type="text"
                                      danger
                                      aria-label={tr("删除请求头")}
                                      icon={<DeleteOutlined />}
                                      onClick={() => remove(field.name)}
                                      disabled={!messageQueueEnabled}
                                    />
                                  </div>
                                ))}
                              </div>
                            )}
                          </Form.List>

                          <div className="http-prompt-card system-settings-field-span-2">
                            <div className="http-prompt-card__header">
                              <div>
                                <span className="http-prompt-card__eyebrow">RECEIVER CONTRACT</span>
                                <strong>{tr("Vibe Coding 接收端 Prompt")}</strong>
                              </div>
                              <Button size="small" icon={<CopyOutlined />} onClick={handleCopyHttpPrompt}>
                                {tr("复制 Prompt")}
                              </Button>
                            </div>
                            <Typography.Paragraph className="http-prompt-card__hint">
                              {tr("已根据当前 URL、鉴权、请求头和媒体模式生成，并包含 URL、Base64 内嵌、对象存储三种接收分支。HMAC Prompt 会说明签名原文、时钟窗口与防重放校验；所有密钥始终使用占位符。")}
                            </Typography.Paragraph>
                            <pre className="http-prompt-card__content">{httpReceiverPrompt}</pre>
                          </div>
                        </>
                      )}
                    </div>
                  </Form>
                </Card>
              ),
            },
            {
              key: 'ops',
              label: (<span><NotificationOutlined /> {tr("钉钉通知")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><NotificationOutlined /> {tr("钉钉运维通知")}</span>}
                  extra={
                    <Button
                      icon={<SendOutlined />}
                      loading={testingWebhook}
                      onClick={handleTestWebhook}
                    >
                      {tr("发送测试通知")}
                    </Button>
                  }
                >
                  <Alert
                    type={opsEnabled ? 'info' : 'warning'}
                    showIcon
                    className="system-settings-alert"
                    message={opsEnabled ? tr("运维通知已启用") : tr("运维通知未启用")}
                    description={tr("支持磁盘水位变化、媒体清理失败和滑动时间窗内告警量异常。相同事件按冷却时间去重，避免通知风暴。")}
                  />

                  <Form form={opsForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <div className="system-settings-form-grid">
                      <Form.Item label={tr("启用钉钉通知")} name="enabled" valuePropName="checked">
                        <Switch />
                      </Form.Item>

                      <Form.Item label={tr("磁盘水位通知")} name="notify_disk_pressure" valuePropName="checked">
                        <Switch disabled={!opsEnabled} />
                      </Form.Item>

                      <Form.Item label={tr("清理失败通知")} name="notify_cleanup_failure" valuePropName="checked">
                        <Switch disabled={!opsEnabled} />
                      </Form.Item>

                      <Form.Item label={tr("异常告警增长通知")} name="notify_alert_growth" valuePropName="checked">
                        <Switch disabled={!opsEnabled} />
                      </Form.Item>

                      <Form.Item
                        className="system-settings-field-span-2"
                        label={tr("钉钉机器人 Webhook")}
                        name="webhook_url"
                        rules={[
                          { required: opsEnabled, message: tr("启用通知时必须填写 Webhook") },
                          { type: 'url', message: tr("请输入有效的 HTTPS URL") },
                        ]}
                        extra={tr("仅接受钉钉官方 oapi.dingtalk.com/robot/send 地址；机器人关键词可设置为“VideoBA运维”。")}
                      >
                        <Input placeholder="https://oapi.dingtalk.com/robot/send?access_token=..." />
                      </Form.Item>

                      <Form.Item
                        className="system-settings-field-span-2"
                        label={tr("加签密钥（可选）")}
                        name="secret"
                        extra={tr("留空会保留已保存的密钥；建议在钉钉机器人安全设置中启用加签。")}
                      >
                        <Input.Password placeholder="SEC..." autoComplete="new-password" />
                      </Form.Item>

                      <Form.Item
                        label={tr("统计窗口（分钟）")}
                        name="alert_growth_window_minutes"
                        rules={[{ required: opsEnabled && alertGrowthEnabled, message: tr("请输入统计窗口") }]}
                      >
                        <InputNumber min={1} max={1440} precision={0} disabled={!opsEnabled || !alertGrowthEnabled} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("窗口告警阈值（条）")}
                        name="alert_growth_threshold"
                        rules={[{ required: opsEnabled && alertGrowthEnabled, message: tr("请输入告警阈值") }]}
                      >
                        <InputNumber min={1} max={1000000} precision={0} disabled={!opsEnabled || !alertGrowthEnabled} style={{ width: '100%' }} />
                      </Form.Item>

                      <Form.Item
                        label={tr("相同事件冷却（分钟）")}
                        name="cooldown_minutes"
                        rules={[{ required: opsEnabled, message: tr("请输入通知冷却时间") }]}
                      >
                        <InputNumber min={1} max={1440} precision={0} disabled={!opsEnabled} style={{ width: '100%' }} />
                      </Form.Item>
                    </div>
                  </Form>
                </Card>
              ),
            },
            {
              key: 'rotation',
              label: (<span><SyncOutlined /> {tr("视频轮转")}</span>),
              children: (
                <Card
                  className="system-settings-card"
                  title={<span><SyncOutlined /> {tr("视频轮转检测")}</span>}
                >
                  <Alert
                    type="warning"
                    showIcon
                    className="system-settings-alert"
                    message={tr("轮转会形成检测盲区")}
                    description={tr("只有已启用且绑定活动工作流的视频源参与。批次时长从首帧和工作流就绪后开始计算。")}
                  />

                  <Form form={rotationForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <Form.Item
                      label={tr("启用轮转检测")}
                      name="enabled"
                      valuePropName="checked"
                    >
                      <Switch />
                    </Form.Item>

                    <Form.Item
                      label={tr("每批检测路数")}
                      name="batch_size"
                      rules={[{ required: rotationEnabled, message: tr("请输入每批检测路数") }]}
                    >
                      <InputNumber min={1} precision={0} disabled={!rotationEnabled} style={{ width: '100%' }} />
                    </Form.Item>

                    <Form.Item
                      label={tr("单批检测时长（秒）")}
                      name="dwell_seconds"
                      extra={tr("最短 10 秒；RTSP 建链和模型加载时间不计入检测时长。")}
                      rules={[{ required: rotationEnabled, message: tr("请输入单批检测时长") }]}
                    >
                      <InputNumber min={10} precision={0} disabled={!rotationEnabled} style={{ width: '100%' }} />
                    </Form.Item>

                    <div className="rotation-estimate">
                      <span>{tr("授权后候选：")}{eligibleSourceCount} {tr("路")}</span>
                      <span>{tr("有效并发：")}{effectiveRotationConcurrency} {tr("路")}</span>
                      {configuredCandidateCount > eligibleSourceCount ? (
                        <span className="rotation-estimate-wide">
                          {tr("已配置候选")} {configuredCandidateCount} {tr("路，其中")} {configuredCandidateCount - eligibleSourceCount} {tr("路不在当前授权运行范围")}
                        </span>
                      ) : null}
                      <span>{tr("预计轮巡批次：")}{estimatedBatches} {tr("批")}</span>
                      <span>{tr("理论最短复访：")}{estimatedBestRevisitSeconds} {tr("秒")}</span>
                      <strong>
                        {tr("实测 P95 复访约")} {estimatedP95RevisitSeconds} {tr("秒")}
                        {rotationWorstRevisitSeconds > 0 ? trf(" · 保护上界 __VAR0__ 秒", [rotationWorstRevisitSeconds]) : ''}
                      </strong>
                      {rotationEnabled && workerOnline ? (
                        <div className="rotation-runtime-row">
                          <Tag color="green">{tr("检测")} {rotationRuntime?.running || 0}</Tag>
                          <Tag color="blue">{tr("启动")} {rotationRuntime?.starting || 0}</Tag>
                          <Tag>{tr("排队")} {rotationRuntime?.queued || 0}</Tag>
                          <Tag color="orange">{tr("排空")} {rotationRuntime?.draining || 0}</Tag>
                          {(rotationRuntime?.capacity_waiting || 0) > 0 ? (
                            <Tag color="gold">{tr("容量等待")} {rotationRuntime?.capacity_waiting}</Tag>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  </Form>
                </Card>
              ),
            },
            {
              key: 'apiKeys',
              label: (<span><KeyOutlined /> API Key</span>),
              children: (
                <Card className="system-settings-card" title={<span><KeyOutlined /> {tr("API Key 管理")}</span>}>
                  <ApiKeySettingsCard />
                </Card>
              ),
            },
            {
              key: 'vl',
              label: (<span><SafetyCertificateOutlined /> {tr("VL 核验")}</span>),
              children: (
                <Card className="system-settings-card" title={tr("视觉语言（VL）核验")}>
                  <Alert
                    type="info"
                    showIcon
                    className="system-settings-alert"
                    message={tr("用于告警输出节点的 VL 二次核验能力。")}
                  />

                  <Form form={vlForm} layout="vertical" onValuesChange={recomputeUnifiedDirty}>
                    <Form.Item
                      label={tr("启用全局 VL 服务")}
                      name="enabled"
                      valuePropName="checked"
                    >
                      <Switch />
                    </Form.Item>

                    <Form.Item
                      label="BASE URL"
                      name="base_url"
                      extra={tr("填写 OpenAI 兼容接口的基础地址，通常应包含 /v1。")}
                    >
                      <Input placeholder={tr("例如: https://your-host/v1")} />
                    </Form.Item>

                    <Form.Item
                      label="Model Name"
                      name="model_name"
                    >
                      <Input placeholder={tr("例如: gpt-4.1-mini")} />
                    </Form.Item>

                    <Form.Item
                      label="API Key"
                      name="api_key"
                    >
                      <Input.Password placeholder={tr("请输入调用密钥")} />
                    </Form.Item>

                    <Form.Item
                      label={tr("请求超时（秒）")}
                      name="timeout_seconds"
                    >
                      <InputNumber min={3} max={120} style={{ width: '100%' }} />
                    </Form.Item>
                  </Form>
                </Card>
              ),
            },
            ]}
          />
            </div>
          </div>
        </>
      )}
    </div>
  );
};

const GIB = 1024 ** 3;

function formatMb(value?: number | null): string {
  if (!Number.isFinite(value)) return '—';
  const numericValue = Number(value);
  return numericValue >= 1024
    ? `${(numericValue / 1024).toFixed(1)} GB`
    : `${numericValue.toFixed(0)} MB`;
}

function configSourceLabel(source?: string): string {
  if (source === 'database') return tr("数据库配置");
  if (source === 'environment_initialized') return tr("环境默认已入库");
  if (source === 'environment_fallback') return tr("数据库不可用，环境回退");
  return tr("环境默认");
}

interface InferenceStatusMetricProps {
  label: string;
  value: string;
  detail: string;
  tone: 'healthy' | 'warning' | 'danger' | 'neutral';
}

const InferenceStatusMetric: React.FC<InferenceStatusMetricProps> = ({ label, value, detail, tone }) => (
  <div className={`inference-status-metric inference-status-${tone}`}>
    <span>{label}</span>
    <strong>{value}</strong>
    <small>{detail}</small>
  </div>
);

const CapabilityTag: React.FC<{ supported: boolean; children: React.ReactNode }> = ({ supported, children }) => (
  <Tag color={supported ? 'cyan' : 'default'}>{children} · {supported ? tr("支持") : tr("未支持")}</Tag>
);

const InferenceSectionTitle: React.FC<{
  icon: React.ReactNode;
  title: string;
  description: string;
}> = ({ icon, title, description }) => (
  <div className="inference-section-title">
    <span>{icon}</span>
    <div>
      <strong>{title}</strong>
      <small>{description}</small>
    </div>
  </div>
);

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 GB';
  return `${(bytes / GIB).toFixed(1)} GB`;
}

function pressureLevelLabel(level: RecordingStorageUsage['pressure_level']): string {
  if (level === 'metadata_only') return tr("仅保留元数据");
  if (level === 'recording_stopped') return tr("录像已暂停");
  return tr("正常");
}

interface StorageUsageItemProps {
  label: string;
  usedBytes: number;
  maxGb: number;
}

const StorageUsageItem: React.FC<StorageUsageItemProps> = ({ label, usedBytes, maxGb }) => {
  const maxBytes = Math.max(1, maxGb) * GIB;
  const percent = Math.min(100, Math.round((usedBytes / maxBytes) * 100));
  return (
    <div className="storage-usage-item">
      <div className="storage-usage-label">
        <span>{label}</span>
        <strong>{formatBytes(usedBytes)} / {maxGb} GB</strong>
      </div>
      <Progress percent={percent} size="small" status={percent >= 90 ? 'exception' : 'normal'} />
    </div>
  );
};

export default SystemSettingsPage;
