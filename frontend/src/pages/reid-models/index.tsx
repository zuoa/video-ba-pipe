import { getDateLocale, tr, trf } from '@/i18n/tr';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert, Card, Col, Collapse, Descriptions, Form, Input, InputNumber,
  List, Row, Segmented, Select, Space, Spin, Switch, Tag, Tooltip, Upload, message,
} from 'antd';
import {
  CloudDownloadOutlined, DeleteOutlined, EditOutlined, IdcardOutlined, InboxOutlined, PlusOutlined,
  ReloadOutlined, SearchOutlined, UploadOutlined,
} from '@ant-design/icons';
import Button from '@/components/common/AppButton';
import { AppEmptyState, AppModal, AppToolbar, PageHeader, useAppConfirm } from '@/components/common';
import {
  ReIdCatalogModel,
  ReIdImportJob,
  ReIdModelArtifact,
  ReIdModelBundle,
  ReIdRuntimeStatus,
  createReIdModelBundle,
  deleteReIdModelArtifact,
  deleteReIdModelBundle,
  getReIdModelBundles,
  getReIdModelCatalog,
  getReIdImportJob,
  getReIdRuntime,
  importReIdModelArtifact,
  installReIdCatalogModel,
  updateReIdModelArtifact,
  updateReIdModelBundle,
  uploadReIdModelArtifact,
  validateReIdModelBundle,
} from '@/services/api';
import './index.css';

type SourceMode = 'upload' | 'huggingface';

const DEFAULT_MODEL = {
  version: 'v1.0',
  input_size: '256x128',
  embedding_dimension: 512,
  default_similarity_threshold: 0.75,
  preprocess_preset: 'imagenet',
  input_color: 'rgb',
  runtime: 'auto',
};

const RUNTIMES = [
  { value: 'onnxruntime', label: 'ONNX Runtime' },
  { value: 'onnxruntime-cuda', label: 'ONNX Runtime CUDA' },
  { value: 'onnxruntime-cann', label: 'ONNX Runtime CANN (Ascend NPU)' },
  { value: 'onnxruntime-openvino', label: 'ONNX Runtime OpenVINO' },
  { value: 'onnxruntime-coreml', label: 'ONNX Runtime CoreML' },
  { value: 'onnxruntime-dml', label: 'ONNX Runtime DirectML' },
  { value: 'tensorrt', label: 'TensorRT' },
  { value: 'torchscript', label: 'TorchScript' },
  { value: 'rknn', label: 'RKNNLite (Rockchip NPU)' },
];

const ONNX_COMPATIBLE_RUNTIMES = new Set([
  'onnxruntime',
  'onnxruntime-cuda',
  'onnxruntime-cann',
  'onnxruntime-openvino',
  'onnxruntime-coreml',
  'onnxruntime-dml',
  'tensorrt',
]);

const getRuntimeOptions = () => [
  { value: 'auto', label: tr("按文件格式自动选择") },
  ...RUNTIMES,
];

function runtimeFromFilename(filename: string): string | null {
  const extension = filename.trim().toLowerCase().split('.').pop();
  if (extension === 'onnx') return 'onnxruntime';
  if (extension === 'engine' || extension === 'plan') return 'tensorrt';
  if (extension === 'pt' || extension === 'pth') return 'torchscript';
  if (extension === 'rknn') return 'rknn';
  return null;
}

function selectedRuntime(filename: string, requested?: string): string | null {
  const inferred = runtimeFromFilename(filename);
  if (!inferred) return null;
  if (!requested || requested === 'auto') return inferred;
  if (inferred === 'onnxruntime' && ONNX_COMPATIBLE_RUNTIMES.has(requested)) return requested;
  return inferred === requested ? requested : null;
}

function preprocessFor(values: Record<string, any>) {
  const preset = values.preprocess_preset || 'imagenet';
  const mean = preset === 'unit' || preset === 'raw'
    ? [0, 0, 0] : [123.675, 116.28, 103.53];
  const std = preset === 'unit' ? [255, 255, 255]
    : preset === 'raw' ? [1, 1, 1] : [58.395, 57.12, 57.375];
  return {
    input_layout: 'nchw', input_dtype: 'float32',
    color: values.input_color || 'rgb', mean, std,
  };
}

function batchMetadata(values: Record<string, any>) {
  const batchSize = Number(values.batch_size || 1);
  return values.dynamic_batch
    ? { batch_size: batchSize, dynamic_batch: true }
    : { batch_size: batchSize, fixed_batch: true };
}

function errorText(error: any, fallback: string) {
  return error?.response?.data?.error || error?.data?.error || error?.message || fallback;
}

function isActiveImport(job: ReIdImportJob) {
  return job.status === 'pending' || job.status === 'running' || job.status === 'validating';
}

function importStatus(job: ReIdImportJob) {
  switch (job.status) {
    case 'pending': return tr("等待下载");
    case 'validating': return tr("正在试运行");
    case 'completed': return job.is_catalog_install ? tr("试运行通过") : tr("已完成");
    case 'failed': return job.artifact_id ? tr("检查失败") : tr("下载失败");
    default: return trf("下载中 __VAR0__%", [job.progress]);
  }
}

function platformLabel(capabilities: ReIdRuntimeStatus['capabilities']) {
  const platform = capabilities.is_rockchip ? capabilities.rockchip_soc?.toUpperCase() || 'Rockchip'
    : capabilities.is_jetson ? 'Jetson'
    : capabilities.available_runtimes.includes('onnxruntime-cann') ? 'Ascend NPU'
    : capabilities.available_runtimes.some((name) => name === 'tensorrt' || name === 'onnxruntime-cuda') ? 'NVIDIA'
    : capabilities.available_runtimes.includes('onnxruntime-openvino') ? 'Intel OpenVINO'
    : capabilities.system === 'Darwin' ? 'macOS'
    : capabilities.system;
  return [platform, capabilities.machine].filter(Boolean).join(' · ');
}

const CATALOG_PROFILES = {
  lightweight: () => tr("轻量模型，优先用于 CPU 和多路视频。"),
  generalization: () => tr("通用模型，适合光照变化较大的机位。"),
  transformer: () => tr("大型 Transformer，适合有 GPU 的设备评估。"),
};

interface RecommendedModelsProps {
  models: ReIdCatalogModel[];
  bundles: ReIdModelBundle[];
  runtime: ReIdRuntimeStatus | null;
  loadingBundles: boolean;
  pending: ReadonlySet<string>;
  onInstall: (id: string) => void;
}

const RecommendedModels = ({
  models, bundles, runtime, loadingBundles, pending, onInstall,
}: RecommendedModelsProps) => (
  <section className="reid-catalog" aria-labelledby="reid-catalog-title">
    <div className="reid-catalog__header">
      <h2 id="reid-catalog-title">{tr("推荐模型")}</h2>
      <span className="reid-muted">
        {runtime
          ? trf("推理 Worker：__VAR0__", [platformLabel(runtime.capabilities)])
          : tr("等待确认推理 Worker 平台")}
      </span>
    </div>
    <div className="reid-catalog__grid">
      {models.map((model) => {
        const bundle = bundles.find((item) => item.contract_id === model.contract_id);
        const job = bundle?.import_jobs.find((item) => item.is_catalog_install);
        const active = job && isActiveImport(job);
        const match = runtime?.catalog?.[model.id];
        const readiness = runtime?.bundles.find((item) => item.bundle_id === bundle?.id);
        const artifact = bundle?.artifacts.find((item) => item.id === readiness?.artifact_id);
        const isRockchip = runtime?.capabilities.is_rockchip;
        const installed = artifact?.validation_status === 'passed'
          && artifact.validation_runtime === readiness?.runtime
          && (!isRockchip || readiness?.runtime === 'rknn');
        const runtimeName = installed ? readiness?.runtime : match?.runtime;
        const runtimeLabel = runtimeName === 'onnxruntime' ? 'ONNX Runtime CPU'
          : RUNTIMES.find((item) => item.value === runtimeName)?.label || runtimeName;
        const fileSize = installed ? artifact.file_size : match?.file_size;
        const retryValidation = Boolean(job?.artifact_id && bundle?.artifacts.some((item) => item.id === job.artifact_id));
        const downloadLabel = job?.status === 'failed'
          ? retryValidation ? tr("重试试运行") : tr("重试下载")
          : runtimeName === 'rknn' ? tr("安装 RKNN 并检查") : tr("下载并检查");

        return (
          <Card key={model.id} size="small" className="reid-catalog__model">
            <Space wrap size={6} className="reid-catalog__name">
              <strong>{model.name}</strong>
              {model.is_default ? <Tag color="blue">{tr("系统默认模型")}</Tag> : null}
            </Space>
            <p className="reid-model-card__desc">{CATALOG_PROFILES[model.profile]()}</p>
            <div className="reid-mono">
              {model.input_size} · {model.embedding_dimension}D
              {fileSize ? ` · ${+(fileSize / 1e6).toFixed(1)} MB` : null}
            </div>
            <div className="reid-catalog__runtime" aria-live="polite">
              {active ? <Tag color="processing">{importStatus(job)}</Tag>
                : bundle && !bundle.enabled ? <Tag>{tr("已停用")}</Tag>
                : installed ? <Tag color="success">{tr("检查通过")} · {runtimeLabel}</Tag>
                : runtimeLabel ? <Tooltip title={match?.filename}><Tag color="blue">{runtimeLabel}</Tag></Tooltip>
                : match?.error ? (
                  <Tooltip title={match.error}>
                    <Tag>{isRockchip ? tr("当前芯片无可用 RKNN 制品") : tr("当前平台无可下载制品")}</Tag>
                  </Tooltip>
                ) : null}
            </div>
            <div className="reid-catalog__actions">
              <a href={model.source_url} target="_blank" rel="noreferrer">{tr("模型来源")}</a>
              {installed ? null : (
                <Button size="small" type="primary" icon={<CloudDownloadOutlined />}
                  loading={pending.has(model.id)}
                  disabled={loadingBundles || !match?.runtime || active || bundle?.enabled === false}
                  onClick={() => onInstall(model.id)}>
                  {downloadLabel}
                </Button>
              )}
            </div>
          </Card>
        );
      })}
    </div>
  </section>
);

async function attachArtifact(
  bundleId: number,
  mode: SourceMode,
  file: File | null,
  values: Record<string, any>,
) {
  const filename = mode === 'upload' ? file?.name || '' : String(values.filename || '');
  const runtime = selectedRuntime(filename, values.runtime);
  if (!runtime) throw new Error(tr("文件格式与推理方式不匹配；支持 .onnx、TorchScript .pt/.pth、.rknn"));
  const metadata = batchMetadata(values);
  if (mode === 'upload') {
    if (!file) throw new Error(tr("请选择模型文件"));
    const data = new FormData();
    data.append('file', file);
    data.append('runtime', runtime);
    data.append('architecture', values.architecture || 'any');
    data.append('device', values.device || 'any');
    data.append('metadata', JSON.stringify(metadata));
    if (values.upload_sha256) data.append('sha256', String(values.upload_sha256));
    await uploadReIdModelArtifact(bundleId, data);
  } else {
    await importReIdModelArtifact(bundleId, {
      type: 'huggingface', repo_id: values.repo_id, filename,
      revision: values.revision, sha256: values.sha256,
      use_mirror: values.use_mirror, runtime,
      architecture: values.architecture || 'any',
      device: values.device || 'any', metadata,
    });
  }
}

interface ModelSourceFieldsProps {
  mode: SourceMode;
  onModeChange: (mode: SourceMode) => void;
  file: File | null;
  onFileChange: (file: File | null) => void;
  error: string;
}

const ModelSourceFields: React.FC<ModelSourceFieldsProps> = ({
  mode, onModeChange, file, onFileChange, error,
}) => (
  <div className="reid-source-fields">
    <Segmented
      block
      value={mode}
      options={[
        { value: 'upload', label: <><UploadOutlined /> {tr("上传文件")}</> },
        { value: 'huggingface', label: <><CloudDownloadOutlined /> {tr("Hugging Face 下载")}</> },
      ]}
      onChange={(value) => onModeChange(value as SourceMode)}
    />
    {mode === 'upload' ? (
      <div className="reid-source-fields__upload">
        <Upload.Dragger
          accept=".onnx,.engine,.plan,.pt,.pth,.rknn"
          maxCount={1}
          fileList={file ? [{ uid: 'selected-model', name: file.name, status: 'done' }] : []}
          beforeUpload={(selected) => { onFileChange(selected); return false; }}
          onRemove={() => { onFileChange(null); return true; }}
        >
          <p className="ant-upload-drag-icon"><InboxOutlined /></p>
          <p className="ant-upload-text">{tr("点击选择或拖入行人模型文件")}</p>
          <p className="ant-upload-hint">{tr("支持 .onnx、TorchScript .pt/.pth、.rknn")}</p>
        </Upload.Dragger>
      </div>
    ) : (
      <div className="reid-source-fields__remote">
        <Form.Item name="repo_id" label={tr("模型仓库")} rules={[{ required: true, message: tr("请输入仓库，例如 organization/repository") }]}>
          <Input placeholder="organization/repository" />
        </Form.Item>
        <Form.Item name="filename" label={tr("模型文件路径")} rules={[{ required: true, message: tr("请输入仓库中的模型文件路径") }]}>
          <Input placeholder="models/person-reid.onnx" />
        </Form.Item>
        <Row gutter={12}>
          <Col xs={24} sm={12}>
            <Form.Item name="revision" label={tr("固定版本")} rules={[{ required: true, message: tr("请输入 commit SHA 或固定 tag") }]}>
              <Input placeholder={tr("commit SHA 或固定 tag")} />
            </Form.Item>
          </Col>
          <Col xs={24} sm={12}>
            <Form.Item name="sha256" label={tr("文件 SHA-256")} rules={[{ required: true, pattern: /^[0-9a-fA-F]{64}$/, message: tr("请输入 64 位 SHA-256") }]}>
              <Input placeholder={tr("64 位校验值")} />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="use_mirror" label={tr("使用国内镜像")} valuePropName="checked"><Switch /></Form.Item>
      </div>
    )}
    {error ? <Alert type="error" showIcon message={error} /> : null}
  </div>
);

const ReIdModelsPage: React.FC = () => {
  const [bundles, setBundles] = useState<ReIdModelBundle[]>([]);
  const [catalog, setCatalog] = useState<ReIdCatalogModel[]>([]);
  const [catalogError, setCatalogError] = useState('');
  const [pendingInstalls, setPendingInstalls] = useState<ReadonlySet<string>>(() => new Set());
  const bundleRevision = useRef(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [runtime, setRuntime] = useState<ReIdRuntimeStatus | null>(null);
  const [runtimeError, setRuntimeError] = useState('');
  const [validatingId, setValidatingId] = useState<number | null>(null);
  const [mutatingArtifactId, setMutatingArtifactId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [createSourceMode, setCreateSourceMode] = useState<SourceMode>('upload');
  const [createFile, setCreateFile] = useState<File | null>(null);
  const [createFileError, setCreateFileError] = useState('');
  const [editingBundle, setEditingBundle] = useState<ReIdModelBundle | null>(null);
  const [artifactBundle, setArtifactBundle] = useState<ReIdModelBundle | null>(null);
  const [artifactSourceMode, setArtifactSourceMode] = useState<SourceMode>('upload');
  const [artifactFile, setArtifactFile] = useState<File | null>(null);
  const [artifactFileError, setArtifactFileError] = useState('');
  const [createForm] = Form.useForm();
  const [editForm] = Form.useForm();
  const [artifactForm] = Form.useForm();
  const confirmAction = useAppConfirm();

  const closeCreate = () => {
    setCreateOpen(false);
    setCreateFile(null);
    setCreateFileError('');
    setCreateSourceMode('upload');
    createForm.resetFields();
  };

  const openEdit = (bundle: ReIdModelBundle) => {
    setEditingBundle(bundle);
    editForm.setFieldsValue({
      description: bundle.description || '',
      default_similarity_threshold: bundle.default_similarity_threshold,
      enabled: bundle.enabled,
      license_name: bundle.license_name || '',
      license_url: bundle.license_url || '',
      commercial_use_allowed: bundle.commercial_use_allowed,
    });
  };

  const closeEdit = () => {
    setEditingBundle(null);
    editForm.resetFields();
  };

  const openArtifact = (bundle: ReIdModelBundle) => {
    setArtifactBundle(bundle);
    setArtifactFile(null);
    setArtifactFileError('');
    setArtifactSourceMode('upload');
    artifactForm.resetFields();
  };

  const closeArtifact = () => {
    setArtifactBundle(null);
    setArtifactFile(null);
    setArtifactFileError('');
    artifactForm.resetFields();
  };

  const replaceBundleInState = useCallback((updated?: ReIdModelBundle | null) => {
    if (!updated) return;
    bundleRevision.current += 1;
    setBundles((prev) => prev.some((item) => item.id === updated.id)
      ? prev.map((item) => (item.id === updated.id ? updated : item))
      : [updated, ...prev]);
  }, []);

  const load = useCallback(async (background = false) => {
    const revision = ++bundleRevision.current;
    if (!background) setLoading(true);
    try {
      const result = await getReIdModelBundles();
      if (revision !== bundleRevision.current) return;
      setBundles(result.bundles || []);
      setLoadError('');
      return result.bundles;
    } catch (error: any) {
      if (!background) setLoadError(errorText(error, tr("加载 ReID 模型失败")));
    } finally {
      if (!background) setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const loadCatalog = useCallback(async () => {
    try {
      const result = await getReIdModelCatalog();
      setCatalog(result.models || []);
      setCatalogError('');
    } catch (error) {
      setCatalogError(errorText(error, tr("加载推荐模型失败")));
    }
  }, []);

  useEffect(() => { void loadCatalog(); }, [loadCatalog]);

  const loadRuntime = useCallback(async () => {
    try {
      const result = await getReIdRuntime();
      setRuntime(result);
      setRuntimeError('');
    } catch (error: any) {
      setRuntime(null);
      setRuntimeError(errorText(error, tr("无法读取推理 Worker 运行状态")));
    }
  }, []);

  useEffect(() => { loadRuntime(); }, [loadRuntime]);

  const activeJobIds = bundles.flatMap((bundle) => bundle.import_jobs || [])
    .filter(isActiveImport).map((job) => job.id).sort((a, b) => a - b).join(',');

  useEffect(() => {
    if (!activeJobIds) return;
    const ids = new Set(activeJobIds.split(',').map(Number));
    let stopped = false;
    let timer: number;
    const poll = async () => {
      const results = await Promise.all([...ids].map((id) => getReIdImportJob(id).catch(() => null)));
      if (stopped) return;
      const refreshed = await load(true);
      if (stopped) return;
      if (results.some((result) => result && !isActiveImport(result.job)) || refreshed?.some(
        (bundle) => bundle.import_jobs.some((job) => ids.has(job.id) && !isActiveImport(job)),
      )) void loadRuntime();
      timer = window.setTimeout(poll, 2000);
    };
    timer = window.setTimeout(poll, 2000);
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [activeJobIds, load, loadRuntime]);

  const installCatalogModel = async (id: string) => {
    setPendingInstalls((previous) => new Set(previous).add(id));
    try {
      const result = await installReIdCatalogModel(id);
      replaceBundleInState(result.bundle);
      if (result.job) message.success(tr("模型任务已提交"));
      else void loadRuntime();
    } catch (error) {
      message.error(errorText(error, tr("无法提交模型任务")));
    } finally {
      setPendingInstalls((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
    }
  };

  const validateBundle = async (bundle: ReIdModelBundle) => {
    setValidatingId(bundle.id);
    try {
      const result = await validateReIdModelBundle(bundle.id);
      message.success(trf("__VAR0__ 试运行通过：__VAR1__ · __VAR2__D", [bundle.name, result.runtime, result.embedding_dimension]));
      if (result.bundle) {
        replaceBundleInState(result.bundle);
      } else {
        await load();
      }
      void loadRuntime();
    } catch (error: any) {
      const updated = error?.response?.data?.bundle || error?.data?.bundle;
      if (updated) {
        replaceBundleInState(updated);
      } else {
        await load();
      }
      message.error(errorText(error, tr("试运行失败")));
    } finally {
      setValidatingId(null);
    }
  };

  const submitEdit = async () => {
    if (!editingBundle) return;
    let values: any;
    try {
      values = await editForm.validateFields();
    } catch { return; }
    setSaving(true);
    try {
      const res = await updateReIdModelBundle(editingBundle.id, {
        description: values.description ?? '',
        default_similarity_threshold: values.default_similarity_threshold,
        enabled: Boolean(values.enabled),
        license_name: values.license_name || null,
        license_url: values.license_url || null,
        commercial_use_allowed: Boolean(values.commercial_use_allowed),
      });
      replaceBundleInState(res.bundle);
      closeEdit();
      message.success(tr("模型包设置已更新"));
      void loadRuntime();
    } catch (error: any) {
      message.error(errorText(error, tr("更新模型包失败")));
    } finally {
      setSaving(false);
    }
  };

  const toggleArtifactEnabled = async (bundle: ReIdModelBundle, artifact: ReIdModelArtifact, enabled: boolean) => {
    setMutatingArtifactId(artifact.id);
    try {
      const res = await updateReIdModelArtifact(bundle.id, artifact.id, { enabled });
      replaceBundleInState(res.bundle);
      message.success(enabled ? tr("已启用模型文件") : tr("已停用模型文件"));
      void loadRuntime();
    } catch (error: any) {
      message.error(errorText(error, tr("更新模型文件状态失败")));
    } finally {
      setMutatingArtifactId(null);
    }
  };

  const removeArtifact = (bundle: ReIdModelBundle, artifact: ReIdModelArtifact) => {
    confirmAction({
      title: tr("删除模型文件"),
      objectName: artifact.filename,
      description: tr("将删除该平台制品文件；若模型包没有其他可用制品，绑定它的追踪算法将降级运行。"),
      onConfirm: async () => {
        setMutatingArtifactId(artifact.id);
        try {
          const res = await deleteReIdModelArtifact(bundle.id, artifact.id);
          replaceBundleInState(res.bundle);
          message.success(tr("模型文件已删除"));
          void loadRuntime();
        } catch (error: any) {
          message.error(errorText(error, tr("删除模型文件失败")));
        } finally {
          setMutatingArtifactId(null);
        }
      },
    });
  };

  const confirmDeleteBundle = (bundle: ReIdModelBundle) => {
    const algoRefs = bundle.referenced_by?.algorithms || [];
    const wfRefs = bundle.referenced_by?.workflows || [];
    const refCount = bundle.reference_count ?? (algoRefs.length + wfRefs.length);
    const refParts: string[] = [];
    if (algoRefs.length) {
      refParts.push(trf("算法：__VAR0__", [algoRefs.map((item) => item.name).join('、')]));
    }
    if (wfRefs.length) {
      refParts.push(trf("工作流：__VAR0__", [wfRefs.map((item) => item.name).join('、')]));
    }
    confirmAction({
      title: refCount > 0 ? tr("强制删除已引用的行人模型") : tr("删除行人模型"),
      objectName: bundle.name,
      description: refCount > 0
        ? trf("当前模型包正被 __VAR0__ 处引用（__VAR1__）。强制删除后，相关追踪节点将降级为纯运动跟踪。", [refCount, refParts.join('；')])
        : tr("该模型的全部文件会一并删除，使用它的跟踪算法将降级运行。"),
      onConfirm: async () => {
        try {
          await deleteReIdModelBundle(bundle.id, refCount > 0);
          message.success(tr("模型包已删除"));
          await load();
          void loadRuntime();
        } catch (error: any) {
          message.error(errorText(error, tr("删除模型包失败")));
        }
      },
    });
  };

  const createBundle = async () => {
    let values: any;
    try {
      await createForm.validateFields();
      values = { ...DEFAULT_MODEL, ...createForm.getFieldsValue(true) };
    } catch { return; }
    if (createSourceMode === 'upload' && !createFile) {
      setCreateFileError(tr("请先选择模型文件"));
      return;
    }
    const filename = createSourceMode === 'upload' ? createFile?.name || '' : values.filename || '';
    if (!selectedRuntime(filename, values.runtime)) {
      setCreateFileError(tr("文件格式与推理方式不匹配；支持 .onnx、TorchScript .pt/.pth、.rknn"));
      return;
    }
    if (createSourceMode === 'upload' && createFile && createFile.size > 1024 * 1024 * 1024) {
      setCreateFileError(tr("模型文件不能超过 1 GB"));
      return;
    }
    setCreateFileError('');
    setSaving(true);
    let createdBundle: ReIdModelBundle | null = null;
    try {
      const result = await createReIdModelBundle({
        name: values.name,
        version: values.version || 'v1.0',
        input_size: values.input_size || '256x128',
        embedding_dimension: values.embedding_dimension || 512,
        default_similarity_threshold: values.default_similarity_threshold ?? 0.75,
        license_name: values.license_name,
        license_url: values.license_url,
        commercial_use_allowed: Boolean(values.commercial_use_allowed),
        preprocess: preprocessFor(values),
      });
      createdBundle = result.bundle;
      await attachArtifact(createdBundle.id, createSourceMode, createFile, values);
      closeCreate();
      await load();
      if (createSourceMode === 'upload') {
        message.success(tr("模型已上传，正在检查是否可用"));
        void validateBundle(createdBundle);
      } else {
        message.success(tr("下载已开始，进度会显示在模型卡片中"));
      }
    } catch (error: any) {
      if (createdBundle) {
        closeCreate();
        await load();
        message.error(trf("模型包已建立，但文件未添加成功：__VAR0__", [errorText(error, tr("请在模型卡片中重试"))]));
      } else {
        message.error(errorText(error, tr("添加模型失败")));
      }
    } finally {
      setSaving(false);
    }
  };

  const submitArtifact = async () => {
    if (!artifactBundle) return;
    let values: any;
    try { values = await artifactForm.validateFields(); } catch { return; }
    if (artifactSourceMode === 'upload' && !artifactFile) {
      setArtifactFileError(tr("请先选择模型文件"));
      return;
    }
    const filename = artifactSourceMode === 'upload' ? artifactFile?.name || '' : values.filename || '';
    if (!selectedRuntime(filename, values.runtime)) {
      setArtifactFileError(tr("文件格式与推理方式不匹配；支持 .onnx、TorchScript .pt/.pth、.rknn"));
      return;
    }
    if (artifactSourceMode === 'upload' && artifactFile && artifactFile.size > 1024 * 1024 * 1024) {
      setArtifactFileError(tr("模型文件不能超过 1 GB"));
      return;
    }
    setArtifactFileError('');
    setSaving(true);
    try {
      await attachArtifact(artifactBundle.id, artifactSourceMode, artifactFile, values);
      closeArtifact();
      await load();
      if (artifactSourceMode === 'upload') {
        message.success(tr("模型文件已上传，正在检查是否可用"));
        void validateBundle(artifactBundle);
      } else {
        message.success(tr("下载已开始，进度会显示在模型卡片中"));
      }
    } catch (error: any) {
      message.error(errorText(error, tr("添加模型文件失败")));
    } finally {
      setSaving(false);
    }
  };

  const [searchText, setSearchText] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('all');
  const runtimeOptions = getRuntimeOptions();
  const filteredBundles = useMemo(() => {
    const query = searchText.trim().toLowerCase();
    return bundles.filter((bundle) => {
      const validationStatus = bundle.validation_status || 'unvalidated';
      if (statusFilter !== 'all' && validationStatus !== statusFilter) return false;
      if (query) {
        const haystack = [
          bundle.name,
          bundle.description,
          ...bundle.artifacts.map((a) => `${a.filename} ${a.runtime}`),
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        if (!haystack.includes(query)) return false;
      }
      return true;
    });
  }, [bundles, searchText, statusFilter]);
  const hasActiveFilters = Boolean(searchText.trim() || statusFilter !== 'all');

  return (
    <div className="reid-page">
      <PageHeader
        icon={<IdcardOutlined />}
        eyebrow="PERSON RE-IDENTIFICATION"
        title={tr("行人 ReID")}
        subtitle={tr("添加行人模型，确认能运行后，在目标追踪算法中选择它。")}
        count={bundles.length}
        countLabel={tr("个行人模型")}
        extra={<Button variant="solid" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>{tr("添加模型")}</Button>}
      />
      <ol className="reid-page__steps" aria-label={tr("使用步骤")}>
        <li><span>1</span><div><strong>{tr("添加模型")}</strong><small>{tr("下载推荐模型或上传文件")}</small></div></li>
        <li><span>2</span><div><strong>{tr("检查可用")}</strong><small>{tr("系统会在当前设备上试运行")}</small></div></li>
        <li><span>3</span><div><strong>{tr("用于追踪")}</strong><small>{tr("在目标追踪算法中选择模型")}</small></div></li>
      </ol>
      {loadError ? <Alert style={{ marginBottom: 20 }} showIcon type="error"
        message={tr("加载模型包失败")} description={loadError}
        action={<Button size="small" onClick={() => load()}>{tr("重试")}</Button>} /> : null}
      {runtimeError ? <Alert style={{ marginBottom: 20 }} showIcon type="warning"
        message={tr("无法确认 ReID 推理环境")} description={runtimeError}
        action={<Button size="small" onClick={loadRuntime}>{tr("重试")}</Button>} /> : null}
      {runtime && !runtime.capabilities.available_runtimes?.length ? (
        <Alert style={{ marginBottom: 20 }} showIcon type="warning"
          message={tr("当前设备还没有可用的 ReID 推理环境")}
          description={tr("可以先添加模型文件，随后安装对应的推理运行时再检查。")} />
      ) : null}
      {catalogError ? <Alert style={{ marginBottom: 16 }} showIcon type="error"
        message={tr("加载推荐模型失败")} description={catalogError}
        action={<Button size="small" onClick={loadCatalog}>{tr("重试")}</Button>} /> : null}
      {catalog.length ? (
        <RecommendedModels models={catalog} bundles={bundles} runtime={runtime}
          loadingBundles={loading} pending={pendingInstalls} onInstall={installCatalogModel} />
      ) : null}

      <AppToolbar
        className="reid-toolbar"
        summary={
          hasActiveFilters
            ? trf("显示 __VAR0__ / __VAR1__ 个模型包", [filteredBundles.length, bundles.length])
            : trf("共 __VAR0__ 个模型包", [bundles.length])
        }
        actions={
          <Space size={8}>
            {hasActiveFilters ? (
              <Button
                variant="text"
                onClick={() => {
                  setSearchText('');
                  setStatusFilter('all');
                }}
              >
                {tr("清空筛选")}
              </Button>
            ) : null}
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
              {tr("刷新")}
            </Button>
          </Space>
        }
      >
        <Space size={10} wrap>
          <Input
            allowClear
            prefix={<SearchOutlined />}
            aria-label={tr("搜索行人模型")}
            placeholder={tr("搜索模型名称、备注或文件名")}
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
            style={{ width: 260 }}
          />
          <Select
            aria-label={tr("按校验状态筛选")}
            value={statusFilter}
            onChange={setStatusFilter}
            style={{ width: 152 }}
            options={[
              { value: 'all', label: tr("全部校验状态") },
              { value: 'passed', label: tr("检查通过") },
              { value: 'unvalidated', label: tr("待检查") },
              { value: 'failed', label: tr("检查失败") },
            ]}
          />
        </Space>
      </AppToolbar>

      {loading && bundles.length === 0 ? (
        <div className="reid-loading-state">
          <Spin size="large" />
        </div>
      ) : filteredBundles.length === 0 ? (
        <AppEmptyState
          title={hasActiveFilters ? tr("没有符合条件的行人模型") : tr("暂无行人 ReID 模型")}
          description={
            hasActiveFilters
              ? tr("调整搜索关键词或校验状态筛选后重试。")
              : tr("可从上方推荐模型一键安装，或手动上传 ONNX / TensorRT / RKNN 特征模型。")
          }
          action={
            hasActiveFilters ? (
              <Button onClick={() => { setSearchText(''); setStatusFilter('all'); }}>
                {tr("清空筛选")}
              </Button>
            ) : (
              <Button variant="solid" icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
                {tr("添加模型")}
              </Button>
            )
          }
        />
      ) : (
      <Row gutter={[16, 16]}>
        {filteredBundles.map((bundle) => {
          const readiness = runtime?.bundles.find((item) => item.bundle_id === bundle.id);
          const validationStatus = bundle.validation_status || 'unvalidated';
          const catalogImportActive = bundle.import_jobs.some((job) => job.is_catalog_install && isActiveImport(job));
          const runtimeIssue = !readiness?.runtime ? readiness?.error
            : bundle.is_default && validationStatus === 'passed' ? readiness.default_error : undefined;
          const refCount = bundle.reference_count ?? 0;
          const algoRefs = bundle.referenced_by?.algorithms || [];
          const wfRefs = bundle.referenced_by?.workflows || [];
          const refTooltip = [
            algoRefs.length ? trf("算法：__VAR0__", [algoRefs.map((r) => r.name).join('、')]) : '',
            wfRefs.length ? trf("工作流：__VAR0__", [wfRefs.map((r) => r.name).join('、')]) : '',
          ].filter(Boolean).join('；');
          return (
            <Col xs={24} xl={12} key={bundle.id}>
            <Card className="reid-model-card"
              loading={loading}
              title={<Space wrap size={6}>
                <span>{bundle.name}</span>
                {bundle.is_default ? <Tag color="blue">{tr("系统默认模型")}</Tag> : null}
                {!bundle.enabled ? <Tag>{tr("已停用")}</Tag> : null}
                <Tag color={validationStatus === 'passed' ? 'success' : validationStatus === 'failed' ? 'error' : 'default'}>
                  {validationStatus === 'passed'
                    ? tr("检查通过")
                    : validationStatus === 'failed'
                      ? tr("检查失败")
                      : bundle.artifacts.length ? tr("待检查") : tr("待添加文件")}
                </Tag>
                {refCount > 0 ? (
                  <Tooltip title={refTooltip}>
                    <Tag color="processing">{trf("已引用 __VAR0__ 处", [refCount])}</Tag>
                  </Tooltip>
                ) : null}
              </Space>}
              extra={<Space wrap size={6}>
                <Button size="small" disabled={catalogImportActive || !bundle.artifacts.some((a) => a.enabled) || !bundle.enabled}
                  loading={validatingId === bundle.id}
                  onClick={() => validateBundle(bundle)}>{tr("检查模型")}</Button>
                <Button size="small" tone="info" icon={<EditOutlined />} onClick={() => openEdit(bundle)}>
                  {tr("编辑")}
                </Button>
                <Button size="small" icon={<UploadOutlined />} onClick={() => openArtifact(bundle)}>
                  {bundle.artifacts.length ? tr("添加设备版本") : tr("上传模型文件")}
                </Button>
                <Button size="small" tone="danger" onClick={() => confirmDeleteBundle(bundle)}>{tr("删除")}</Button>
              </Space>}
            >
              {bundle.description ? (
                <p className="reid-model-card__desc">{bundle.description}</p>
              ) : null}
              {runtimeIssue && bundle.artifacts.length ? (
                <Alert style={{ marginBottom: 12 }} showIcon type="warning"
                  message={tr("当前设备还不能使用这个模型")} description={runtimeIssue} />
              ) : null}
              {validationStatus === 'failed' && bundle.validation_error ? (
                <Alert style={{ marginBottom: 12 }} showIcon type="error"
                  message={tr("最近一次模型检查未通过")} description={bundle.validation_error} />
              ) : null}
              <Descriptions size="small" column={2} className="reid-model-card__meta">
                <Descriptions.Item label={tr("模型规格")}>
                  <span className="reid-mono">{bundle.input_size} · {bundle.embedding_dimension}D</span>
                </Descriptions.Item>
                <Descriptions.Item label={tr("默认阈值")}>
                  <span className="reid-mono">{Number(bundle.default_similarity_threshold ?? 0.75).toFixed(2)}</span>
                </Descriptions.Item>
                <Descriptions.Item label={tr("模型文件")}>
                  <span className="reid-mono">{bundle.artifacts.length} {tr("个")}</span>
                </Descriptions.Item>
                <Descriptions.Item label={tr("最近验证")}>
                  {bundle.validated_at ? (
                    <span className="reid-mono">
                      {bundle.validation_runtime || '-'}
                      {bundle.last_inference_ms != null ? ` · ${Number(bundle.last_inference_ms).toFixed(1)}ms` : ''}
                      {' · '}
                      {new Date(bundle.validated_at).toLocaleString(getDateLocale())}
                    </span>
                  ) : (
                    <span className="reid-muted">{tr("尚未验证")}</span>
                  )}
                </Descriptions.Item>
              </Descriptions>
              <List
                size="small"
                className="reid-artifact-list"
                locale={{ emptyText: tr("还没有模型文件。点击“上传模型文件”继续。") }}
                dataSource={bundle.artifacts}
                renderItem={(item) => (
                  <List.Item
                    actions={[
                      <Tooltip key="toggle" title={item.enabled ? tr("停用此平台制品") : tr("启用此平台制品")}>
                        <Switch
                          size="small"
                          checked={item.enabled}
                          loading={mutatingArtifactId === item.id}
                          onChange={(checked) => toggleArtifactEnabled(bundle, item, checked)}
                        />
                      </Tooltip>,
                      <Tooltip key="delete" title={tr("删除此模型文件")}>
                        <Button
                          size="small"
                          variant="text"
                          tone="danger"
                          iconOnly
                          icon={<DeleteOutlined />}
                          aria-label={tr("删除此模型文件")}
                          disabled={mutatingArtifactId === item.id}
                          onClick={() => removeArtifact(bundle, item)}
                        />
                      </Tooltip>,
                    ]}
                  >
                    <Space wrap size={6}>
                      <Tag color={item.enabled ? 'blue' : 'default'}>
                        {RUNTIMES.find((runtimeOption) => runtimeOption.value === item.runtime)?.label || item.runtime}
                      </Tag>
                      <span className="reid-artifact-list__filename">{item.filename}</span>
                      {item.device !== 'any' ? <Tag>{item.device}</Tag> : null}
                      {item.validation_status === 'passed' ? (
                        <Tag color="success">
                          {item.last_inference_ms != null
                            ? trf("通过 · __VAR0__ms", [Number(item.last_inference_ms).toFixed(1)])
                            : tr("通过")}
                        </Tag>
                      ) : item.validation_status === 'failed' ? (
                        <Tooltip title={item.validation_error || tr("校验失败")}>
                          <Tag color="error">{tr("失败")}</Tag>
                        </Tooltip>
                      ) : (
                        <Tag>{tr("待检查")}</Tag>
                      )}
                    </Space>
                  </List.Item>
                )}
              />
              {(bundle.import_jobs || []).map((job) => (
                <Alert key={job.id} style={{ marginTop: 8 }} showIcon
                  type={job.status === 'failed' ? 'error' : job.status === 'completed' ? 'success' : 'info'}
                  message={trf("下载任务 #__VAR0__ · __VAR1__", [
                    job.id,
                    importStatus(job),
                  ])}
                  description={job.error || undefined} />
              ))}
            </Card>
            </Col>
          );
        })}
      </Row>
      )}

      <AppModal
        kind="form"
        size="md"
        title={tr("添加行人 ReID 模型")}
        description={tr("上传或下载行人 ReID 特征模型并完成校验")}
        open={createOpen}
        onCancel={closeCreate}
        onOk={createBundle}
        okText={createSourceMode === 'upload' ? tr("添加并检查") : tr("开始下载")}
        cancelText={tr("取消")}
        cancelButtonProps={{ disabled: saving }}
        confirmLoading={saving}
        maskClosable={false}
        closable={!saving}
        keyboard={!saving}
        destroyOnClose
      >
        <p className="reid-modal__intro">{tr("给模型起个名字，再添加行人 ReID 特征模型文件。普通目标检测模型不能用于这里；模型有特殊参数时再展开高级设置。")}</p>
        <Form form={createForm} layout="vertical" initialValues={DEFAULT_MODEL}>
          <Form.Item name="name" label={tr("模型名称")} rules={[{ required: true, message: tr("请输入模型名称") }]}>
            <Input placeholder={tr("例如：门口行人模型")} maxLength={80} />
          </Form.Item>
          <ModelSourceFields
            mode={createSourceMode}
            onModeChange={(mode) => { setCreateSourceMode(mode); setCreateFile(null); setCreateFileError(''); createForm.setFieldValue('sha256', undefined); }}
            file={createFile}
            onFileChange={(selected) => { setCreateFile(selected); setCreateFileError(''); }}
            error={createFileError}
          />
          <Collapse className="reid-modal__advanced" ghost items={[{
            key: 'settings', label: tr("模型规格与授权（高级设置）"), forceRender: true,
            children: <>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item name="input_size" label={tr("输入尺寸（高×宽）")} rules={[{ pattern: /^\d+[xX]\d+$/, message: tr("例如 256x128") }]}>
                    <Input placeholder="256x128" />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="embedding_dimension" label={tr("输出维度")}>
                    <InputNumber min={32} max={4096} style={{ width: '100%' }} />
                  </Form.Item>
                </Col>
              </Row>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item name="preprocess_preset" label={tr("输入归一化")}>
                    <Select options={[
                      { value: 'imagenet', label: tr("常见 ImageNet 标准化") },
                      { value: 'unit', label: tr("像素缩放到 0–1") },
                      { value: 'raw', label: tr("使用原始像素值") },
                    ]} />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="input_color" label={tr("输入颜色顺序")}>
                    <Select options={[{ value: 'rgb', label: 'RGB' }, { value: 'bgr', label: 'BGR' }]} />
                  </Form.Item>
                </Col>
              </Row>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item name="default_similarity_threshold" label={tr("相似度阈值")}>
                    <InputNumber min={0} max={1} step={0.01} style={{ width: '100%' }} />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="runtime" label={tr("推理方式")}>
                    <Select options={runtimeOptions} />
                  </Form.Item>
                </Col>
              </Row>
              <Form.Item name="version" label={tr("模型版本")}><Input placeholder="v1.0" /></Form.Item>
              <Row gutter={12}>
                <Col xs={24} sm={12}><Form.Item name="license_name" label={tr("许可证名称")}><Input /></Form.Item></Col>
                <Col xs={24} sm={12}><Form.Item name="license_url" label={tr("许可证链接")} rules={[{ type: 'url', message: tr("请输入完整链接") }]}><Input /></Form.Item></Col>
              </Row>
              <Form.Item name="commercial_use_allowed" label={tr("已确认允许商用")} valuePropName="checked"><Switch /></Form.Item>
            </>,
          }]} />
        </Form>
      </AppModal>

      <AppModal
        kind="form"
        size="md"
        title={trf("为“__VAR0__”添加模型文件", [artifactBundle?.name || ''])}
        description={tr("为当前逻辑模型包追加目标硬件平台的推理制品")}
        open={!!artifactBundle}
        onCancel={closeArtifact}
        onOk={submitArtifact}
        okText={artifactSourceMode === 'upload' ? tr("上传并检查") : tr("开始下载")}
        cancelText={tr("取消")}
        cancelButtonProps={{ disabled: saving }}
        confirmLoading={saving}
        maskClosable={false}
        closable={!saving}
        keyboard={!saving}
        destroyOnClose
      >
        <p className="reid-modal__intro">{tr("如果是另一台设备使用的版本，请确保它由同一个源模型导出，且输入尺寸和输出维度相同。")}</p>
        <Form form={artifactForm} layout="vertical" initialValues={{ runtime: 'auto', architecture: 'any', device: 'any', batch_size: 1, dynamic_batch: false }}>
          <ModelSourceFields
            mode={artifactSourceMode}
            onModeChange={(mode) => { setArtifactSourceMode(mode); setArtifactFile(null); setArtifactFileError(''); artifactForm.setFieldsValue({ sha256: undefined, upload_sha256: undefined }); }}
            file={artifactFile}
            onFileChange={(selected) => { setArtifactFile(selected); setArtifactFileError(''); }}
            error={artifactFileError}
          />
          <Collapse className="reid-modal__advanced" ghost items={[{
            key: 'settings', label: tr("设备与批处理设置（高级设置）"), forceRender: true,
            children: <>
          <Form.Item name="runtime" label={tr("推理方式")}><Select options={runtimeOptions} /></Form.Item>
              <Row gutter={12}>
                <Col xs={24} sm={12}><Form.Item name="architecture" label={tr("处理器架构")}><Input placeholder="any" /></Form.Item></Col>
                <Col xs={24} sm={12}><Form.Item name="device" label={tr("设备标签")}><Input placeholder="any" /></Form.Item></Col>
              </Row>
              {artifactSourceMode === 'upload' ? <Form.Item name="upload_sha256" label={tr("文件 SHA-256（可选）")} rules={[{ pattern: /^[0-9a-fA-F]{64}$/, message: tr("请输入 64 位 SHA-256") }]}><Input /></Form.Item> : null}
              <Row gutter={12}>
                <Col xs={24} sm={12}><Form.Item name="batch_size" label={tr("批大小")}><InputNumber min={1} max={256} style={{ width: '100%' }} /></Form.Item></Col>
                <Col xs={24} sm={12}><Form.Item name="dynamic_batch" label={tr("支持动态批处理")} valuePropName="checked"><Switch /></Form.Item></Col>
              </Row>
            </>,
          }]} />
        </Form>
      </AppModal>
      <AppModal
        kind="form"
        size="sm"
        title={trf("编辑模型包：__VAR0__", [editingBundle?.name || ''])}
        description={tr("调整模型包说明、默认相似度阈值与启用状态")}
        open={!!editingBundle}
        onCancel={closeEdit}
        onOk={submitEdit}
        okText={tr("保存设置")}
        cancelText={tr("取消")}
        cancelButtonProps={{ disabled: saving }}
        confirmLoading={saving}
        maskClosable={false}
        closable={!saving}
        keyboard={!saving}
        destroyOnClose
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="description" label={tr("备注说明")}>
            <Input.TextArea rows={2} maxLength={300} placeholder={tr("记录适用场景、导出精度或训练来源")} />
          </Form.Item>
          <Row gutter={12}>
            <Col xs={24} sm={12}>
              <Form.Item name="default_similarity_threshold" label={tr("默认相似度阈值")}>
                <InputNumber min={0} max={1} step={0.01} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item name="enabled" label={tr("启用模型包")} valuePropName="checked">
                <Switch />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={12}>
            <Col xs={24} sm={12}>
              <Form.Item name="license_name" label={tr("许可证名称")}>
                <Input />
              </Form.Item>
            </Col>
            <Col xs={24} sm={12}>
              <Form.Item
                name="license_url"
                label={tr("许可证链接")}
                rules={[{ type: 'url', message: tr("请输入完整链接") }]}
              >
                <Input />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item name="commercial_use_allowed" label={tr("已确认允许商用")} valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </AppModal>
    </div>
  );
};

export default ReIdModelsPage;
