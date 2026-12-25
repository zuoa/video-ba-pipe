import { getDateLocale } from '@/i18n/tr';
import { tr, trf } from '@/i18n/tr';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from '@umijs/max';
import {
  Alert,
  Badge,
  Card,
  Col,
  Descriptions,
  Divider,
  Dropdown,
  Form,
  Input,
  InputNumber,
  List,
  Progress,
  Row,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Upload,
  message,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { UploadFile } from 'antd/es/upload/interface';
import {
  CloudServerOutlined,
  DeleteOutlined,
  EyeOutlined,
  ExperimentOutlined,
  FileImageOutlined,
  FileZipOutlined,
  FolderOpenOutlined,
  KeyOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  ScanOutlined,
  SearchOutlined,
  SettingOutlined,
  UploadOutlined,
  UserAddOutlined,
} from '@ant-design/icons';
import AppButton from '@/components/common/AppButton';
import { AppEmptyState, AppModal, PageHeader, useAppConfirm } from '@/components/common';
import FaceModelSetupWizard from './components/FaceModelSetupWizard';
import {
  calibrateFaceThresholds,
  createFaceGallery,
  createFaceImport,
  createFaceModelBundle,
  createFacePerson,
  deleteFaceGallery,
  deleteFacePerson,
  deleteFaceTemplate,
  getFaceGalleries,
  getFaceEvents,
  getFaceEventSnapshot,
  getFaceImport,
  getFaceModelBundles,
  getFacePersons,
  getFaceRuntime,
  generateFaceEncryptionKey,
  preflightFaceImport,
  updateFaceGallery,
  uploadFaceModelArtifact,
  uploadFaceTemplate,
  type FaceGallery,
  type FaceCalibrationResult,
  type FaceImportJob,
  type FaceImportPreflight,
  type FaceRecognitionEvent,
  type FaceModelBundle,
  type FacePerson,
  type FaceRuntimeStatus,
} from '@/services/api';
import './index.css';

const PLATFORM_STEPS = [
  { key: 'cpu', label: 'x86 CPU', backend: 'ONNX CPU' },
  { key: 'cuda', label: 'x86 CUDA', backend: 'ONNX CUDA / TorchScript' },
  { key: 'jetson', label: 'Jetson', backend: 'TRT / TorchScript' },
  { key: 'rk', label: 'RK3588', backend: 'RKNN' },
] as const;
const PERSON_PAGE_SIZE = 12;

function errorText(error: any, fallback: string) {
  return error?.response?.data?.error || error?.data?.error || error?.message || fallback;
}

function activePlatform(runtime?: FaceRuntimeStatus) {
  if (!runtime) return '';
  const caps = runtime?.capabilities;
  if (!caps) return 'cpu';
  if (caps.is_rockchip) return 'rk';
  if (caps.is_jetson) return 'jetson';
  if (caps.onnx_providers?.includes('CUDAExecutionProvider')) return 'cuda';
  return 'cpu';
}

function readableModelError(error?: string) {
  if (!error) return '';
  if (error.includes('模型包缺少当前平台可用的检测/特征制品组合')) {
    return tr("当前平台还没有成对的“检测模型 + 特征模型”文件。");
  }
  if (error.includes('未提供人脸推理后端')) {
    return tr("模型文件已上传，但当前服务缺少对应的推理环境。");
  }
  if (error.includes('商用')) {
    return tr("当前生产策略要求确认模型商用授权。");
  }
  return error;
}

const FaceGalleriesPage: React.FC = () => {
  const navigate = useNavigate();
  const [loading, setLoading] = useState(true);
  const [galleries, setGalleries] = useState<FaceGallery[]>([]);
  const [bundles, setBundles] = useState<FaceModelBundle[]>([]);
  const [persons, setPersons] = useState<FacePerson[]>([]);
  const [events, setEvents] = useState<FaceRecognitionEvent[]>([]);
  const [runtime, setRuntime] = useState<FaceRuntimeStatus>();
  const [selectedGalleryId, setSelectedGalleryId] = useState<number>();
  const [search, setSearch] = useState('');
  const [personPage, setPersonPage] = useState(1);
  const [personTotal, setPersonTotal] = useState(0);
  const [galleryModalOpen, setGalleryModalOpen] = useState(false);
  const [personModalOpen, setPersonModalOpen] = useState(false);
  const [bundleModalOpen, setBundleModalOpen] = useState(false);
  const [artifactModalOpen, setArtifactModalOpen] = useState(false);
  const [modelWizardOpen, setModelWizardOpen] = useState(false);
  const [repairBundle, setRepairBundle] = useState<FaceModelBundle>();
  const [activeTab, setActiveTab] = useState('galleries');
  const [templatePerson, setTemplatePerson] = useState<FacePerson>();
  const [templateFiles, setTemplateFiles] = useState<UploadFile[]>([]);
  const [artifactFiles, setArtifactFiles] = useState<UploadFile[]>([]);
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [importFiles, setImportFiles] = useState<UploadFile[]>([]);
  const [importPreflight, setImportPreflight] = useState<FaceImportPreflight>();
  const [importJob, setImportJob] = useState<FaceImportJob>();
  const [calibration, setCalibration] = useState<FaceCalibrationResult>();
  const [eventSnapshotUrl, setEventSnapshotUrl] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [generatingKey, setGeneratingKey] = useState(false);
  const [galleryForm] = Form.useForm();
  const [personForm] = Form.useForm();
  const [bundleForm] = Form.useForm();
  const [artifactForm] = Form.useForm();
  const confirmAction = useAppConfirm();

  const openModelWizard = (bundle?: FaceModelBundle) => {
    setRepairBundle(bundle);
    setModelWizardOpen(true);
  };

  const closeModelWizard = () => {
    setModelWizardOpen(false);
    setRepairBundle(undefined);
  };

  const openArtifactUpload = (bundleId?: number) => {
    setArtifactFiles([]);
    artifactForm.resetFields();
    if (bundleId) artifactForm.setFieldValue('bundle_id', bundleId);
    setArtifactModalOpen(true);
  };

  const selectedGallery = useMemo(
    () => galleries.find((item) => item.id === selectedGalleryId),
    [galleries, selectedGalleryId],
  );
  const readyBundles = useMemo(() => {
    const readyIds = new Set(
      (runtime?.bundles || []).filter((item) => item.ready).map((item) => item.bundle_id),
    );
    return bundles.filter((bundle) => readyIds.has(bundle.id));
  }, [bundles, runtime]);
  const importFinished = Boolean(
    importJob && ['completed', 'completed_with_errors', 'failed'].includes(importJob.status),
  );

  const openGalleryCreation = () => {
    if (!readyBundles.length) {
      setActiveTab('models');
      message.info(tr("请先完成一组当前平台可用的人脸模型，再创建人脸库。"));
      return;
    }
    galleryForm.resetFields();
    galleryForm.setFieldValue('model_bundle_id', readyBundles[0].id);
    setActiveTab('galleries');
    setGalleryModalOpen(true);
  };

  const openPersonCreation = () => {
    if (!selectedGallery) {
      openGalleryCreation();
      return;
    }
    setActiveTab('galleries');
    setPersonModalOpen(true);
  };

  const openFaceAlgorithmWizard = () => {
    if (!selectedGalleryId) {
      message.info(tr("请先创建并选择一个人脸库。"));
      openGalleryCreation();
      return;
    }
    navigate(`/algorithms/wizard?preset=face-recognition&gallery_id=${selectedGalleryId}`);
  };

  const openImportModal = () => {
    if (importFinished) {
      setImportJob(undefined);
      setImportPreflight(undefined);
      setImportFiles([]);
    }
    setImportModalOpen(true);
  };

  const handleGenerateEncryptionKey = async () => {
    setGeneratingKey(true);
    try {
      const response = await generateFaceEncryptionKey();
      setRuntime((current) => current
        ? { ...current, encryption_ready: response.encryption_ready }
        : current);
      message.success(response.created ? tr("生物数据密钥已生成并持久化") : tr("生物数据密钥已就绪"));
    } catch (error: any) {
      message.error(errorText(error, tr("生成生物数据密钥失败")));
    } finally {
      setGeneratingKey(false);
    }
  };

  const loadOverview = useCallback(async () => {
    setLoading(true);
    try {
      const [galleryResponse, bundleResponse, runtimeResponse] = await Promise.all([
        getFaceGalleries(),
        getFaceModelBundles(),
        getFaceRuntime(),
      ]);
      const nextGalleries = galleryResponse.galleries || [];
      setGalleries(nextGalleries);
      setBundles(bundleResponse.bundles || []);
      setRuntime(runtimeResponse);
      const readyBundleIds = new Set(
        (runtimeResponse.bundles || []).filter((item) => item.ready).map((item) => item.bundle_id),
      );
      if (!bundleResponse.bundles?.some((bundle) => readyBundleIds.has(bundle.id))) {
        setActiveTab('models');
      }
      setSelectedGalleryId((current) =>
        current && nextGalleries.some((item) => item.id === current)
          ? current
          : nextGalleries[0]?.id,
      );
    } catch (error: any) {
      message.error(errorText(error, tr("无法加载人脸库")));
    } finally {
      setLoading(false);
    }
  }, []);

  const loadPersons = useCallback(async () => {
    if (!selectedGalleryId) {
      setPersons([]);
      setPersonTotal(0);
      return;
    }
    try {
      const response = await getFacePersons(
        selectedGalleryId,
        search,
        personPage,
        PERSON_PAGE_SIZE,
      );
      setPersons(response.persons || []);
      setPersonTotal(response.pagination?.total || 0);
      if (response.pagination && response.pagination.page !== personPage) {
        setPersonPage(response.pagination.page);
      }
    } catch (error: any) {
      message.error(errorText(error, tr("无法加载人员")));
    }
  }, [personPage, search, selectedGalleryId]);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  useEffect(() => {
    const timer = window.setTimeout(() => void loadPersons(), 180);
    return () => window.clearTimeout(timer);
  }, [loadPersons]);

  const [eventsLoading, setEventsLoading] = useState(false);
  const [eventIdentityFilter, setEventIdentityFilter] = useState<string>('all');
  const eventsRequestSeqRef = useRef(0);

  const loadEvents = useCallback(async () => {
    const requestId = ++eventsRequestSeqRef.current;
    if (!selectedGalleryId) {
      setEvents([]);
      setEventsLoading(false);
      return;
    }
    setEventsLoading(true);
    try {
      const identityStatus = eventIdentityFilter === 'all' ? undefined : eventIdentityFilter;
      const response = await getFaceEvents(selectedGalleryId, identityStatus);
      if (requestId !== eventsRequestSeqRef.current) return;
      setEvents(response.events || []);
    } catch (error) {
      if (requestId !== eventsRequestSeqRef.current) return;
      setEvents([]);
      message.error(errorText(error, tr("无法加载识别事件")));
    } finally {
      if (requestId === eventsRequestSeqRef.current) {
        setEventsLoading(false);
      }
    }
  }, [selectedGalleryId, eventIdentityFilter]);

  useEffect(() => {
    void loadEvents();
  }, [loadEvents]);

  useEffect(() => {
    if (!importJob || ['completed', 'completed_with_errors', 'failed'].includes(importJob.status)) {
      return undefined;
    }
    const timer = window.setInterval(async () => {
      try {
        const response = await getFaceImport(importJob.id);
        setImportJob(response.job);
        if (['completed', 'completed_with_errors', 'failed'].includes(response.job.status)) {
          window.clearInterval(timer);
          await Promise.all([loadPersons(), loadOverview()]);
        }
      } catch (error: any) {
        window.clearInterval(timer);
        message.error(errorText(error, tr("无法获取导入进度")));
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [importJob?.id, importJob?.status, loadOverview, loadPersons]);

  const submitGallery = async () => {
    const values = await galleryForm.validateFields();
    setSaving(true);
    try {
      const response = await createFaceGallery(values);
      setGalleryModalOpen(false);
      galleryForm.resetFields();
      await loadOverview();
      setPersonPage(1);
      setSelectedGalleryId(response.gallery.id);
      setPersonModalOpen(true);
      message.success(tr("人脸库已创建，接下来添加第一位人员"));
    } catch (error: any) {
      message.error(errorText(error, tr("创建人脸库失败")));
    } finally {
      setSaving(false);
    }
  };

  const submitPerson = async () => {
    const values = await personForm.validateFields();
    setSaving(true);
    try {
      const response = await createFacePerson({ ...values, gallery_ids: [selectedGalleryId] });
      setPersonModalOpen(false);
      personForm.resetFields();
      await Promise.all([loadPersons(), loadOverview()]);
      setTemplatePerson(response.person);
      message.success(tr("人员已加入，接下来录入一张清晰正脸照片"));
    } catch (error: any) {
      message.error(errorText(error, tr("添加人员失败")));
    } finally {
      setSaving(false);
    }
  };

  const submitTemplate = async () => {
    const file = templateFiles[0]?.originFileObj;
    if (!templatePerson || !file) {
      message.warning(tr("请选择一张只包含单个人脸的照片"));
      return;
    }
    if (!runtime?.encryption_ready) {
      message.warning(tr("请先自动生成生物数据加密密钥，再录入人脸照片"));
      return;
    }
    setSaving(true);
    try {
      await uploadFaceTemplate(templatePerson.id, file, selectedGalleryId);
      setTemplatePerson(undefined);
      setTemplateFiles([]);
      await Promise.all([loadPersons(), loadOverview()]);
      message.success(tr("人脸照片已通过质量检查并加密录入"));
    } catch (error: any) {
      message.error(errorText(error, tr("人脸照片录入失败")));
    } finally {
      setSaving(false);
    }
  };

  const submitBundle = async () => {
    const values = await bundleForm.validateFields();
    setSaving(true);
    try {
      await createFaceModelBundle(values);
      setBundleModalOpen(false);
      bundleForm.resetFields();
      await loadOverview();
      message.success(tr("逻辑模型包已创建"));
    } catch (error: any) {
      message.error(errorText(error, tr("创建模型包失败")));
    } finally {
      setSaving(false);
    }
  };

  const submitArtifact = async () => {
    const values = await artifactForm.validateFields();
    const file = artifactFiles[0]?.originFileObj;
    if (!file) {
      message.warning(tr("请选择模型制品"));
      return;
    }
    const data = new FormData();
    data.append('file', file);
    data.append('role', values.role);
    data.append('runtime', values.runtime);
    data.append('architecture', values.architecture || 'any');
    data.append('device', values.device || 'any');
    data.append('metadata', values.metadata || '{}');
    setSaving(true);
    try {
      await uploadFaceModelArtifact(values.bundle_id, data);
      setArtifactModalOpen(false);
      setArtifactFiles([]);
      artifactForm.resetFields();
      await loadOverview();
      message.success(tr("平台模型制品已上传"));
    } catch (error: any) {
      message.error(errorText(error, tr("上传模型制品失败")));
    } finally {
      setSaving(false);
    }
  };

  const submitImport = async () => {
    const file = importFiles[0]?.originFileObj;
    if (!selectedGalleryId || !file) {
      message.warning(tr("请选择 ZIP 导入包"));
      return;
    }
    setSaving(true);
    try {
      if (!importPreflight?.success) {
        const response = await preflightFaceImport(file);
        setImportPreflight(response);
        message.success(trf("预检通过：__VAR0__ 人，__VAR1__ 张照片", [response.person_count, response.image_count]));
      } else {
        const response = await createFaceImport(selectedGalleryId, file);
        setImportJob(response.job);
        message.success(tr("导入任务已提交，可在此查看进度"));
      }
    } catch (error: any) {
      const payload = error?.response?.data || error?.data;
      if (payload?.errors) setImportPreflight(payload);
      message.error(errorText(error, tr("导入包检查失败")));
    } finally {
      setSaving(false);
    }
  };

  const runCalibration = async () => {
    if (!selectedGalleryId) return;
    setSaving(true);
    try {
      setCalibration(await calibrateFaceThresholds(selectedGalleryId));
    } catch (error: any) {
      message.error(errorText(error, tr("阈值评估失败")));
    } finally {
      setSaving(false);
    }
  };

  const applyCalibration = async () => {
    if (!calibration) return;
    setSaving(true);
    try {
      await updateFaceGallery(calibration.gallery_id, {
        low_threshold: calibration.suggested_low_threshold,
        high_threshold: calibration.suggested_high_threshold,
      });
      setCalibration(undefined);
      await loadOverview();
      message.success(tr("建议阈值已应用"));
    } catch (error: any) {
      message.error(errorText(error, tr("应用阈值失败")));
    } finally {
      setSaving(false);
    }
  };

  const previewEventSnapshot = async (event: FaceRecognitionEvent) => {
    try {
      const blob = await getFaceEventSnapshot(event.id);
      setEventSnapshotUrl(URL.createObjectURL(blob));
    } catch (error: any) {
      message.error(errorText(error, tr("无法读取加密抓拍")));
    }
  };

  const columns: ColumnsType<FacePerson> = [
    {
      title: tr("人员"),
      key: 'identity',
      render: (_, person) => (
        <div className="face-person-cell">
          <div className="face-person-cell__avatar">{person.name.slice(0, 1)}</div>
          <div>
            <strong>{person.name}</strong>
            <span>{person.person_code}</span>
          </div>
        </div>
      ),
    },
    {
      title: tr("模板质量"),
      key: 'templates',
      width: 220,
      render: (_, person) => {
        const ready = person.ready_template_count;
        const percent = Math.min(100, Math.round((ready / 3) * 100));
        return (
          <div className="template-health">
            <div><span>{ready} {tr("张可用")}</span><span>{tr("建议 3–5 张")}</span></div>
            <Progress percent={percent} showInfo={false} size="small" strokeColor="var(--app-success)" />
          </div>
        );
      },
    },
    {
      title: tr("状态"),
      dataIndex: 'enabled',
      width: 110,
      render: (enabled) => <Badge status={enabled ? 'success' : 'default'} text={enabled ? tr("启用") : tr("停用")} />,
    },
    {
      title: tr("操作"),
      key: 'actions',
      width: 190,
      render: (_, person) => (
        <Space size={4}>
          <AppButton
            size="small"
            tone="info"
            variant="text"
            icon={<FileImageOutlined />}
            onClick={() => setTemplatePerson(person)}
          >
            {tr("录入照片")}
          </AppButton>
          <Tooltip title={tr("删除人员及全部生物模板")}>
            <AppButton
              size="small"
              tone="danger"
              variant="text"
              iconOnly
              aria-label={trf("删除__VAR0__", [person.name])}
              icon={<DeleteOutlined />}
              onClick={() => confirmAction({
                title: tr("删除人员"),
                objectName: `${person.name}（${person.person_code}）`,
                description: tr("人员的全部加密照片和特征将一并删除，此操作无法恢复。"),
                onConfirm: async () => {
                  await deleteFacePerson(person.id);
                  await Promise.all([loadPersons(), loadOverview()]);
                  message.success(tr("人员已删除"));
                },
              })}
            />
          </Tooltip>
        </Space>
      ),
    },
  ];

  const galleryPanel = (
    <div className="face-workbench">
      <aside className="gallery-ledger" aria-label={tr("人脸库列表")}>
        <div className="gallery-ledger__heading">
          <div><span>{tr("人脸库")}</span><strong>{galleries.length}</strong></div>
          <AppButton
            iconOnly
            aria-label={tr("创建人脸库")}
            icon={<PlusOutlined />}
            onClick={openGalleryCreation}
          />
        </div>
        <div className="gallery-ledger__list">
          {galleries.map((gallery) => (
            <button
              type="button"
              key={gallery.id}
              className={`gallery-entry ${gallery.id === selectedGalleryId ? 'is-active' : ''}`}
              onClick={() => {
                setPersonPage(1);
                setSelectedGalleryId(gallery.id);
              }}
            >
              <span className="gallery-entry__icon"><FolderOpenOutlined /></span>
              <span className="gallery-entry__copy">
                <strong>{gallery.name}</strong>
                <small>{gallery.person_count} {tr("人 ·")} {gallery.template_count} {tr("模板")}</small>
              </span>
              <span className="gallery-entry__version">v{gallery.gallery_version}</span>
            </button>
          ))}
          {!galleries.length && (
            <AppEmptyState
              compact
              title={tr("暂无人脸库")}
              description={tr("先创建一个人脸库")}
            />
          )}
        </div>
      </aside>

      <section className="identity-ledger">
        {selectedGallery ? (
          <>
            <div className="identity-ledger__toolbar">
              <div>
                <span className="identity-ledger__eyebrow">{tr("当前名单")}</span>
                <h2>{selectedGallery.name}</h2>
                <Space size={6} wrap>
                  <Tag color={selectedGallery.enabled ? 'green' : 'default'}>{selectedGallery.enabled ? tr("识别中") : tr("已停用")}</Tag>
                  <Tag>{selectedGallery.model_bundle_name || tr("未配置模型")}</Tag>
                  <Tag>{tr("阈值")} {selectedGallery.low_threshold.toFixed(2)} / {selectedGallery.high_threshold.toFixed(2)}</Tag>
                </Space>
              </div>
              <Space wrap>
                <Input
                  allowClear
                  prefix={<SearchOutlined />}
                  placeholder={tr("姓名或人员编号")}
                  value={search}
                  onChange={(event) => {
                    setPersonPage(1);
                    setSearch(event.target.value);
                  }}
                  className="identity-search"
                />
                <Tooltip title={tr("使用库内同人/异人分数建议灰区和确认阈值")}>
                  <AppButton
                    iconOnly
                    aria-label={tr("评估识别阈值")}
                    icon={<ExperimentOutlined />}
                    loading={saving}
                    disabled={selectedGallery.template_count < 2}
                    onClick={() => void runCalibration()}
                  />
                </Tooltip>
                <AppButton
                  icon={<FileZipOutlined />}
                  onClick={openImportModal}
                  disabled={!selectedGallery.model_bundle_id}
                >
                  {tr("批量导入")}
                </AppButton>
                <AppButton
                  type="primary"
                  tone="info"
                  icon={<UserAddOutlined />}
                  onClick={() => setPersonModalOpen(true)}
                  disabled={!selectedGallery.model_bundle_id}
                >
                  {tr("添加人员")}
                </AppButton>
              </Space>
            </div>
            {!selectedGallery.model_bundle_id ? (
              <Alert
                type="warning"
                showIcon
                message={tr("当前人脸库尚未绑定逻辑模型包")}
                description={tr("绑定模型包后才能录入照片和生成跨平台特征。")}
              />
            ) : null}
            <Table
              rowKey="id"
              columns={columns}
              dataSource={persons}
              pagination={{
                current: personPage,
                pageSize: PERSON_PAGE_SIZE,
                total: personTotal,
                showSizeChanger: false,
                onChange: setPersonPage,
              }}
              locale={{
                emptyText: (
                  <AppEmptyState
                    compact
                    title={tr("名单为空")}
                    description={tr("名单为空，添加第一位人员")}
                  />
                ),
              }}
            />
            <div className="identity-ledger__danger">
              <span>{tr("删除名单不会删除同时属于其他名单的人员。")}</span>
              <AppButton
                tone="danger"
                variant="text"
                icon={<DeleteOutlined />}
                onClick={() => confirmAction({
                  title: tr("删除人脸库"),
                  objectName: selectedGallery.name,
                  description: tr("将删除该名单关系和识别配置，人员档案仍可由其他名单使用。"),
                  onConfirm: async () => {
                    await deleteFaceGallery(selectedGallery.id);
                    await loadOverview();
                    message.success(tr("人脸库已删除"));
                  },
                })}
              >
                {tr("删除人脸库")}
              </AppButton>
            </div>
          </>
        ) : (
          <AppEmptyState
            title={tr("未选择人脸库")}
            description={tr("选择或创建一个人脸库")}
            action={(
              <AppButton variant="solid" icon={<PlusOutlined />} onClick={openGalleryCreation}>
                {tr("创建人脸库")}
              </AppButton>
            )}
          />
        )}
      </section>
    </div>
  );

  const modelPanel = (
    <div className="face-model-grid">
      <div className="face-model-grid__toolbar">
        <div>
          <h2>{tr("人脸模型")}</h2>
          <p>{tr("先为当前设备上传一组检测与特征模型；需要跨平台时，再向同一模型包追加平台制品。")}</p>
        </div>
        <Space wrap>
          <Dropdown
            trigger={['click']}
            menu={{
              items: [
                { key: 'bundle', label: tr("只创建空模型包"), icon: <PlusOutlined /> },
                { key: 'artifact', label: tr("上传单个平台制品"), icon: <UploadOutlined />, disabled: !bundles.length },
              ],
              onClick: ({ key }) => {
                if (key === 'bundle') setBundleModalOpen(true);
                if (key === 'artifact') openArtifactUpload();
              },
            }}
          >
            <AppButton icon={<SettingOutlined />}>{tr("高级管理")}</AppButton>
          </Dropdown>
          <AppButton type="primary" tone="info" icon={<ScanOutlined />} onClick={() => openModelWizard()}>
            {tr("快速配置模型")}
          </AppButton>
        </Space>
      </div>
      {!bundles.length ? (
        <section className="face-model-onboarding">
          <div className="face-model-onboarding__lead">
            <span>{tr("从这里开始")}</span>
            <h3>{tr("三步完成人脸模型配置")}</h3>
            <p>{tr("无需理解 Runtime、架构和设备标签，向导会根据当前服务器自动填写。")}</p>
          </div>
          <ol>
            <li><span>1</span><div><strong>{tr("上传两个文件")}</strong><small>{tr("检测模型 + 特征模型")}</small></div></li>
            <li><span>2</span><div><strong>{tr("自动匹配平台")}</strong><small>CUDA / CPU / Jetson / RK3588</small></div></li>
            <li><span>3</span><div><strong>{tr("组合检查")}</strong><small>{tr("确认当前设备可以选中整套模型")}</small></div></li>
          </ol>
          <AppButton type="primary" tone="info" icon={<ScanOutlined />} onClick={() => openModelWizard()}>
            {tr("开始配置")}
          </AppButton>
        </section>
      ) : (
        <>
          {bundles.some((bundle) => !runtime?.bundles.find((item) => item.bundle_id === bundle.id)?.ready) ? (
            <Alert
              className="face-model-grid__alert"
              type="warning"
              showIcon
              message={tr("有模型尚未适配当前平台")}
              description={tr("模型必须同时具备当前平台可用的检测与特征文件。可在下方对应卡片中继续配置。")}
            />
          ) : null}
          <Row gutter={[16, 16]}>
            {bundles.map((bundle) => {
              const runtimeBundle = runtime?.bundles.find((item) => item.bundle_id === bundle.id);
              return (
                <Col xs={24} lg={12} key={bundle.id}>
                  <Card className="face-model-card">
                    <div className="face-model-card__title">
                      <div><strong>{bundle.name}</strong><span>{bundle.version}</span></div>
                      <Badge status={runtimeBundle?.ready ? 'success' : 'warning'} text={runtimeBundle?.ready ? runtimeBundle.backend : tr("配置未完成")} />
                    </div>
                    <Descriptions column={2} size="small">
                      <Descriptions.Item label={tr("契约")}>{bundle.contract_id}</Descriptions.Item>
                      <Descriptions.Item label={tr("特征")}>{bundle.embedding_dimension} {tr("维")}</Descriptions.Item>
                      <Descriptions.Item label={tr("授权")}>{bundle.commercial_use_allowed ? tr("允许商用") : tr("仅验证")}</Descriptions.Item>
                      <Descriptions.Item label={tr("制品")}>{bundle.artifacts.length} {tr("个")}</Descriptions.Item>
                    </Descriptions>
                    <Divider />
                    <Space size={[6, 6]} wrap>
                      {bundle.artifacts.length ? bundle.artifacts.map((artifact) => (
                        <Tag key={artifact.id} color={artifact.role === 'detection' ? 'cyan' : 'purple'}>
                          {artifact.runtime} · {artifact.role === 'detection' ? tr("检测") : tr("特征")}
                        </Tag>
                      )) : <span className="face-model-card__empty">{tr("尚未上传模型文件")}</span>}
                    </Space>
                    {runtimeBundle?.error ? (
                      <div className="face-model-card__recovery">
                        <p>{readableModelError(runtimeBundle.error)}</p>
                        <Space size={4} wrap>
                          <AppButton size="small" type="primary" tone="warning" onClick={() => openModelWizard(bundle)}>
                            {tr("继续配置")}
                          </AppButton>
                          <Tooltip title={runtimeBundle.error}>
                            <AppButton size="small" variant="text">{tr("查看技术详情")}</AppButton>
                          </Tooltip>
                        </Space>
                      </div>
                    ) : null}
                  </Card>
                </Col>
              );
            })}
          </Row>
        </>
      )}
    </div>
  );

  const renderLivenessStatus = (value?: string | null) => {
    const normalized = String(value || '').toLowerCase();
    if (normalized === 'passed' || normalized === 'live' || normalized === 'real') {
      return <Tag color="success">{tr("活体通过")}</Tag>;
    }
    if (normalized === 'failed' || normalized === 'spoof' || normalized === 'fake') {
      return <Tag color="error">{tr("活体未通过")}</Tag>;
    }
    if (normalized === 'pending' || normalized === 'running') {
      return <Tag color="processing">{tr("检测中")}</Tag>;
    }
    return <Tag>{tr("未检测")}</Tag>;
  };

  const eventPanel = (
    <Card className="face-event-ledger" variant="borderless">
      <div className="face-model-grid__toolbar">
        <div>
          <h2>{tr("最近识别事件")}</h2>
          <p>{tr("同一跟踪轨迹只记录一次确认结果；抓拍按名单保留策略自动清理。")}</p>
        </div>
        <Space size={8} wrap>
          <Tag>{selectedGallery?.name || tr("请选择人脸库")}</Tag>
          <Select
            aria-label={tr("按判定结果筛选")}
            value={eventIdentityFilter}
            onChange={setEventIdentityFilter}
            style={{ width: 132 }}
            options={[
              { value: 'all', label: tr("全部判定") },
              { value: 'known', label: tr("白名单") },
              { value: 'unknown', label: tr("陌生人") },
            ]}
          />
          <AppButton
            icon={<ReloadOutlined />}
            loading={eventsLoading}
            disabled={!selectedGalleryId}
            onClick={() => void loadEvents()}
          >
            {tr("刷新")}
          </AppButton>
        </Space>
      </div>
      <Table<FaceRecognitionEvent>
        rowKey="id"
        loading={eventsLoading}
        dataSource={events}
        scroll={{ x: 820 }}
        pagination={{ pageSize: 15, showSizeChanger: false }}
        columns={[
          {
            title: tr("时间"),
            dataIndex: 'occurred_at',
            width: 190,
            render: (value) => new Date(value).toLocaleString(getDateLocale()),
          },
          {
            title: tr("判定"),
            dataIndex: 'identity_status',
            width: 110,
            render: (value) => <Tag color={value === 'known' ? 'green' : 'orange'}>{value === 'known' ? tr("白名单") : tr("陌生人")}</Tag>,
          },
          {
            title: tr("人员"),
            key: 'person',
            render: (_, event) => event.person_name
              ? <span>{event.person_name} <small>{event.person_code}</small></span>
              : <span className="face-event-muted">{tr("未匹配")}</span>,
          },
          {
            title: tr("相似度 / 阈值"),
            key: 'score',
            width: 150,
            render: (_, event) => event.similarity == null
              ? '—'
              : `${event.similarity.toFixed(3)} / ${(event.threshold || 0).toFixed(3)}`,
          },
          {
            title: tr("推理路径"),
            dataIndex: 'inference_backend',
            width: 150,
            render: (value) => value || '—',
          },
          {
            title: tr("活体"),
            dataIndex: 'liveness_status',
            width: 108,
            render: (value) => renderLivenessStatus(value),
          },
          {
            title: tr("抓拍"),
            key: 'snapshot',
            width: 90,
            render: (_, event) => (
              <AppButton
                iconOnly
                variant="text"
                aria-label={tr("查看加密抓拍")}
                icon={<EyeOutlined />}
                disabled={!event.snapshot_path}
                onClick={() => void previewEventSnapshot(event)}
              />
            ),
          },
        ]}
        locale={{
          emptyText: (
            <AppEmptyState
              compact
              title={tr("暂无识别事件")}
              description={tr("当前名单暂无确认事件")}
            />
          ),
        }}
      />
    </Card>
  );

  return (
    <div className="face-page">
      <PageHeader
        icon={<ScanOutlined />}
        eyebrow="IDENTITY REGISTRY"
        title={tr("人脸识别")}
        subtitle={tr("维护加密名单、跨平台模型与人员录入质量")}
        count={galleries.reduce((total, item) => total + item.person_count, 0)}
        countLabel={tr("人次")}
      />

      <section className="runtime-rail" aria-label={tr("推理平台兼容状态")}>
        <div className="runtime-rail__lead">
          <CloudServerOutlined />
          <div><span>{tr("当前推理路径")}</span><strong>{runtime?.capabilities?.preferred_backend || tr("检测中")}</strong></div>
        </div>
        <div className="runtime-rail__steps">
          {PLATFORM_STEPS.map((step) => {
            const active = step.key === activePlatform(runtime);
            return (
              <div className={`runtime-step ${active ? 'is-active' : ''}`} key={step.key}>
                <span className="runtime-step__dot" />
                <div><strong>{step.label}</strong><small>{step.backend}</small></div>
              </div>
            );
          })}
        </div>
        <div className={`runtime-secret ${runtime?.encryption_ready ? 'is-ready' : ''}`} aria-live="polite">
          <SafetyCertificateOutlined />
          <span>{runtime ? (runtime.encryption_ready ? tr("生物数据密钥就绪") : tr("未配置加密密钥")) : tr("密钥状态检测中")}</span>
          {runtime && !runtime.encryption_ready ? (
            <Tooltip title={tr("生成 256 位密钥并保存到持久化数据目录，请随数据卷一起备份")}>
              <AppButton
                className="runtime-secret__action"
                tone="warning"
                icon={<KeyOutlined />}
                loading={generatingKey}
                aria-label={tr("自动生成生物数据加密密钥")}
                onClick={() => void handleGenerateEncryptionKey()}
              >
                {tr("自动生成")}
              </AppButton>
            </Tooltip>
          ) : null}
        </div>
      </section>

      {runtime?.capabilities?.plugin_errors?.length ? (
        <Alert
          className="face-runtime-error"
          type="error"
          showIcon
          message={tr("推理插件加载失败")}
          description={runtime.capabilities.plugin_errors.join('；')}
        />
      ) : null}

      {!loading ? (
        <section className="face-setup-path" aria-label={tr("人脸识别配置流程")}>
          <div className="face-setup-path__heading">
            <div>
              <span>{tr("配置流程")}</span>
              <strong>{tr("按顺序完成，系统会自动带你进入下一步")}</strong>
            </div>
            <AppButton
              size="small"
              variant="solid"
              tone="success"
              icon={<ExperimentOutlined />}
              disabled={!galleries.length}
              onClick={openFaceAlgorithmWizard}
            >
              {tr("配置人脸识别算法")}
            </AppButton>
          </div>
          <div className="face-setup-path__steps">
            {[
              {
                key: 'secret',
                title: tr("加密密钥"),
                hint: runtime?.encryption_ready ? tr("已就绪") : tr("保护生物数据"),
                done: Boolean(runtime?.encryption_ready),
                action: () => void handleGenerateEncryptionKey(),
              },
              {
                key: 'model',
                title: tr("当前平台模型"),
                hint: readyBundles.length ? trf("__VAR0__ 套可用", [readyBundles.length]) : tr("上传两个模型文件"),
                done: Boolean(readyBundles.length),
                action: () => setActiveTab('models'),
              },
              {
                key: 'gallery',
                title: tr("人脸库"),
                hint: galleries.length ? trf("__VAR0__ 个名单", [galleries.length]) : tr("绑定可用模型"),
                done: Boolean(galleries.length),
                action: openGalleryCreation,
              },
              {
                key: 'person',
                title: tr("人员与照片"),
                hint: galleries.some((gallery) => gallery.template_count > 0) ? tr("已有可用模板") : tr("建议每人 3–5 张"),
                done: galleries.some((gallery) => gallery.template_count > 0),
                action: openPersonCreation,
              },
              {
                key: 'algorithm',
                title: tr("配置算法"),
                hint: tr("在向导中绑定人脸库"),
                done: false,
                action: openFaceAlgorithmWizard,
              },
            ].map((item, index) => (
              <button
                type="button"
                key={item.key}
                className={item.done ? 'is-done' : ''}
                onClick={item.action}
              >
                <span>{item.done ? '✓' : index + 1}</span>
                <div><strong>{item.title}</strong><small>{item.hint}</small></div>
              </button>
            ))}
          </div>
        </section>
      ) : null}

      {loading ? (
        <div className="face-page__loading"><Spin size="large" /></div>
      ) : (
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
            { key: 'galleries', label: tr("人员与名单"), children: galleryPanel },
            { key: 'events', label: tr("识别事件"), children: eventPanel },
            { key: 'models', label: tr("跨平台模型"), children: modelPanel },
          ]}
        />
      )}

      <AppModal
        kind="form"
        size="md"
        title={tr("创建人脸库")}
        description={tr("绑定跨平台人脸模型并配置匹配阈值")}
        open={galleryModalOpen}
        onCancel={() => setGalleryModalOpen(false)}
        onOk={submitGallery}
        confirmLoading={saving}
        okText={tr("创建人脸库")}
      >
        <Form form={galleryForm} layout="vertical" initialValues={{ low_threshold: 0.5, high_threshold: 0.6, enabled: true }}>
          <Form.Item name="name" label={tr("名称")} rules={[{ required: true, message: tr("请输入人脸库名称") }]}><Input placeholder={tr("例如：园区员工")} /></Form.Item>
          <Form.Item name="description" label={tr("说明")}><Input.TextArea rows={2} placeholder={tr("这份名单在哪些场景使用")} /></Form.Item>
          <Form.Item name="model_bundle_id" label={tr("逻辑模型包")} rules={[{ required: true, message: tr("请选择模型包") }]}>
            <Select options={readyBundles.map((item) => ({ value: item.id, label: `${item.name} · ${item.version}` }))} />
          </Form.Item>
          <Row gutter={12}>
            <Col span={12}><Form.Item name="low_threshold" label={tr("低阈值")}><InputNumber min={0} max={1} step={0.01} /></Form.Item></Col>
            <Col span={12}><Form.Item name="high_threshold" label={tr("高阈值")}><InputNumber min={0} max={1} step={0.01} /></Form.Item></Col>
          </Row>
          <Form.Item name="enabled" label={tr("立即启用")} valuePropName="checked"><Switch /></Form.Item>
        </Form>
      </AppModal>

      <FaceModelSetupWizard
        open={modelWizardOpen}
        runtime={runtime}
        repairBundle={repairBundle}
        onCancel={closeModelWizard}
        onComplete={loadOverview}
        onCreateGallery={() => {
          closeModelWizard();
          openGalleryCreation();
        }}
      />

      <AppModal
        kind="form"
        size="sm"
        title={tr("添加人员")}
        description={tr("录入人员编号与姓名后即可上传人脸特征照片")}
        open={personModalOpen}
        onCancel={() => setPersonModalOpen(false)}
        onOk={submitPerson}
        confirmLoading={saving}
        okText={tr("添加人员")}
      >
        <Form form={personForm} layout="vertical" initialValues={{ enabled: true }}>
          <Form.Item name="person_code" label={tr("人员编号")} rules={[{ required: true, message: tr("请输入人员编号") }]}><Input placeholder={tr("例如：E-1042")} /></Form.Item>
          <Form.Item name="name" label={tr("姓名")} rules={[{ required: true, message: tr("请输入姓名") }]}><Input /></Form.Item>
          <Form.Item name="enabled" label={tr("参与识别")} valuePropName="checked"><Switch /></Form.Item>
        </Form>
      </AppModal>

      <AppModal
        kind="form"
        size="md"
        title={trf("录入人脸 · __VAR0__", [templatePerson?.name || ''])}
        description={tr("选择清晰正脸照片")}
        open={Boolean(templatePerson)}
        onCancel={() => { setTemplatePerson(undefined); setTemplateFiles([]); }}
        onOk={submitTemplate}
        confirmLoading={saving}
        okText={tr("检查并录入")}
      >
        {!runtime?.encryption_ready ? (
          <Alert
            type="warning"
            showIcon
            message={tr("录入前需要生物数据加密密钥")}
            description={<AppButton size="small" loading={generatingKey} onClick={() => void handleGenerateEncryptionKey()}>{tr("自动生成密钥")}</AppButton>}
          />
        ) : null}
        <Alert type="info" showIcon message={tr("选择清晰正脸照片")} description={tr("照片必须只包含一人，建议短边不低于 320px。服务会检查人脸尺寸、清晰度和曝光。")} />
        <Upload.Dragger accept="image/jpeg,image/png,image/webp" maxCount={1} fileList={templateFiles} beforeUpload={() => false} onChange={({ fileList }) => setTemplateFiles(fileList)}>
          <p className="ant-upload-drag-icon"><FileImageOutlined /></p>
          <p>{tr("拖入照片或点击选择")}</p>
        </Upload.Dragger>
        {templatePerson?.templates.length ? (
          <List
            className="template-list"
            size="small"
            header={tr("已录入模板")}
            dataSource={templatePerson.templates}
            renderItem={(template) => (
              <List.Item
                actions={[
                  <AppButton
                    key="delete"
                    tone="danger"
                    variant="text"
                    size="small"
                    onClick={() => confirmAction({
                      title: tr("删除人脸模板"),
                      objectName: `${templatePerson.name} · ${Math.round((template.quality_score || 0) * 100)}%`,
                      description: tr("删除后该特征模板将不再参与实时识别，无法恢复。"),
                      onConfirm: async () => {
                        try {
                          await deleteFaceTemplate(template.id);
                          message.success(tr("人脸模板已删除"));
                          await Promise.all([loadPersons(), loadOverview()]);
                        } catch (error) {
                          message.error(errorText(error, tr("删除模板失败")));
                        }
                      },
                    })}
                  >
                    {tr("删除")}
                  </AppButton>,
                ]}
              >
                {tr("质量")} {Math.round((template.quality_score || 0) * 100)}% · {template.inference_backend}
              </List.Item>
            )}
          />
        ) : null}
      </AppModal>

      <AppModal
        kind="form"
        size="md"
        title={tr("新建逻辑模型包")}
        description={tr("定义跨平台人脸模型的契约与输出维度")}
        open={bundleModalOpen}
        onCancel={() => setBundleModalOpen(false)}
        onOk={submitBundle}
        confirmLoading={saving}
        okText={tr("创建模型包")}
      >
        <Form form={bundleForm} layout="vertical" initialValues={{ version: 'v1.0', contract_id: 'arcface-mobilefacenet-512-v1', embedding_dimension: 512, input_size: '112x112', commercial_use_allowed: false }}>
          <Form.Item name="name" label={tr("名称")} rules={[{ required: true }]}><Input placeholder="RetinaFace + MobileFaceNet" /></Form.Item>
          <Row gutter={12}><Col span={12}><Form.Item name="version" label={tr("版本")} rules={[{ required: true }]}><Input /></Form.Item></Col><Col span={12}><Form.Item name="input_size" label={tr("特征输入")}><Input /></Form.Item></Col></Row>
          <Form.Item name="contract_id" label={tr("模型契约")} rules={[{ required: true }]}><Input /></Form.Item>
          <Form.Item name="embedding_dimension" label={tr("特征维度")}><InputNumber min={32} max={4096} /></Form.Item>
          <Form.Item name="license_name" label={tr("模型许可证")}><Input placeholder={tr("内部验证时也应记录权重来源")} /></Form.Item>
          <Form.Item name="commercial_use_allowed" label={tr("许可证允许商用")} valuePropName="checked"><Switch /></Form.Item>
        </Form>
      </AppModal>

      <AppModal
        kind="form"
        size="md"
        title={trf("批量导入 · __VAR0__", [galleries.find((item) => item.id === (importJob?.gallery_id || selectedGalleryId))?.name || ''])}
        open={importModalOpen}
        onCancel={() => {
          setImportModalOpen(false);
          if (importFinished) {
            setImportJob(undefined);
            setImportPreflight(undefined);
            setImportFiles([]);
          }
        }}
        onOk={submitImport}
        confirmLoading={saving}
        okText={importJob ? tr("导入已提交") : importPreflight?.success ? tr("开始导入") : tr("预检导入包")}
        okButtonProps={{ disabled: Boolean(importJob) }}
        cancelText={importJob ? tr("后台运行") : tr("取消")}
      >
        {importJob ? (
          <div className="face-import-progress">
            <Progress
              type="circle"
              percent={importJob.total_people
                ? Math.round((importJob.processed_people / importJob.total_people) * 100)
                : 0}
              status={importJob.status === 'failed' ? 'exception' : undefined}
            />
            <div>
              <strong>{importJob.status === 'processing' ? tr("正在生成加密人脸模板") : importJob.status}</strong>
              <p>{trf("已处理 __VAR0__ / __VAR1__ 人，成功 __VAR2__，失败 __VAR3__", [importJob.processed_people, importJob.total_people, importJob.succeeded_people, importJob.failed_people])}</p>
              {importJob.errors.slice(0, 4).map((item, index) => (
                <small key={`${item.row}-${index}`}>{item.person_code || trf("第 __VAR0__ 行", [item.row])}：{item.error || item.warning}</small>
              ))}
            </div>
          </div>
        ) : (
          <>
            <Alert
              type="info"
              showIcon
              message={tr("ZIP 内需要 manifest.csv 与 photos/ 目录")}
              description={tr("manifest.csv 至少包含 person_code,name；照片放在 photos/{person_code}/ 下，每人最多录入前 5 张。")}
            />
            <Upload.Dragger
              accept=".zip,application/zip"
              maxCount={1}
              fileList={importFiles}
              beforeUpload={() => false}
              onChange={({ fileList }) => {
                setImportFiles(fileList);
                setImportPreflight(undefined);
              }}
            >
              <p className="ant-upload-drag-icon"><FileZipOutlined /></p>
              <p>{tr("拖入批量导入 ZIP 或点击选择")}</p>
            </Upload.Dragger>
            {importPreflight ? (
              <Alert
                className="face-import-result"
                type={importPreflight.success ? 'success' : 'error'}
                showIcon
                message={importPreflight.success
                  ? trf("预检通过：__VAR0__ 人，__VAR1__ 张照片", [importPreflight.person_count, importPreflight.image_count])
                  : trf("预检发现 __VAR0__ 个问题", [importPreflight.errors.length])}
                description={importPreflight.errors.slice(0, 5).map((item) => trf("第 __VAR0__ 行：__VAR1__", [item.row || '?', item.error])).join('；') || undefined}
              />
            ) : null}
          </>
        )}
      </AppModal>

      <AppModal
        kind="inspect"
        size="md"
        title={tr("阈值离线评估")}
        description={tr("基于库内正负样本对估计推荐匹配阈值")}
        open={Boolean(calibration)}
        onCancel={() => setCalibration(undefined)}
        onOk={applyCalibration}
        confirmLoading={saving}
        okText={tr("应用建议阈值")}
      >
        {calibration ? (
          <>
            <Alert
              type="warning"
              showIcon
              message={tr("这是库内估计，不替代现场标定")}
              description={tr("上线前仍需使用目标摄像头、距离和光照下的独立正负样本验证 FPIR/FNIR。")}
            />
            <Descriptions className="face-calibration" bordered size="small" column={2}>
              <Descriptions.Item label={tr("建议低阈值")}>{calibration.suggested_low_threshold.toFixed(4)}</Descriptions.Item>
              <Descriptions.Item label={tr("建议高阈值")}>{calibration.suggested_high_threshold.toFixed(4)}</Descriptions.Item>
              <Descriptions.Item label={tr("估计 FPIR")}>{(calibration.measured_fpir * 100).toFixed(3)}%</Descriptions.Item>
              <Descriptions.Item label={tr("估计 FNIR")}>{calibration.measured_fnir == null ? tr("样本不足") : `${(calibration.measured_fnir * 100).toFixed(2)}%`}</Descriptions.Item>
              <Descriptions.Item label={tr("同人对")}>{calibration.genuine_pair_count}</Descriptions.Item>
              <Descriptions.Item label={tr("异人对")}>{calibration.impostor_pair_count}</Descriptions.Item>
            </Descriptions>
          </>
        ) : null}
      </AppModal>

      <AppModal
        kind="media"
        size="md"
        title={tr("加密事件抓拍")}
        open={Boolean(eventSnapshotUrl)}
        footer={null}
        onCancel={() => {
          if (eventSnapshotUrl) URL.revokeObjectURL(eventSnapshotUrl);
          setEventSnapshotUrl(undefined);
        }}
      >
        {eventSnapshotUrl ? <img className="face-event-snapshot" src={eventSnapshotUrl} alt={tr("人脸识别事件抓拍")} /> : null}
      </AppModal>

      <AppModal
        kind="form"
        size="md"
        title={tr("高级：上传单个平台制品")}
        open={artifactModalOpen}
        onCancel={() => setArtifactModalOpen(false)}
        onOk={submitArtifact}
        confirmLoading={saving}
        okText={tr("上传制品")}
      >
        <Form form={artifactForm} layout="vertical" initialValues={{ architecture: 'any', device: 'any', metadata: '{}', runtime: 'onnxruntime', role: 'detection' }}>
          <Form.Item name="bundle_id" label={tr("逻辑模型包")} rules={[{ required: true }]}><Select options={bundles.map((item) => ({ value: item.id, label: `${item.name} · ${item.version}` }))} /></Form.Item>
          <Row gutter={12}><Col span={12}><Form.Item name="role" label={tr("模型角色")}><Select options={[{ value: 'detection', label: tr("人脸检测") }, { value: 'embedding', label: tr("特征提取") }]} /></Form.Item></Col><Col span={12}><Form.Item name="runtime" label={tr("运行时")}><Select options={[{ value: 'onnxruntime', label: 'ONNX Runtime' }, { value: 'tensorrt', label: 'TensorRT EP' }, { value: 'torchscript', label: 'TorchScript' }, { value: 'rknn', label: 'RKNNLite' }]} /></Form.Item></Col></Row>
          <Row gutter={12}><Col span={12}><Form.Item name="architecture" label={tr("架构")}><Input placeholder="any / amd64 / arm64" /></Form.Item></Col><Col span={12}><Form.Item name="device" label={tr("设备")}><Input placeholder="any / cuda / rk3588" /></Form.Item></Col></Row>
          <Form.Item name="metadata" label={tr("输入输出元数据")} rules={[{ validator: async (_, value) => { try { JSON.parse(value || '{}'); } catch { throw new Error(tr("请输入有效 JSON")); } } }]}><Input.TextArea rows={4} /></Form.Item>
          <Upload accept=".onnx,.rknn,.pt,.pth" maxCount={1} fileList={artifactFiles} beforeUpload={() => false} onChange={({ fileList }) => setArtifactFiles(fileList)}><AppButton icon={<UploadOutlined />}>{tr("选择模型文件")}</AppButton></Upload>
        </Form>
      </AppModal>
    </div>
  );
};

export default FaceGalleriesPage;
