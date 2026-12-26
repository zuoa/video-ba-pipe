import { tr, trf } from '@/i18n/tr';
import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  Form,
  Input,
  InputNumber,
  Switch,
  Select,
  Collapse,
  Space,
  message,
  Upload,
  List,
  Tag,
  Progress,
  Alert,
} from 'antd';
import Button from '@/components/common/AppButton';
import {
  VideoCameraOutlined,
  ScanOutlined,
  InfoCircleOutlined,
  SettingOutlined,
  UploadOutlined,
  FileOutlined,
  DeleteOutlined,
  ReloadOutlined,
  UsbOutlined,
} from '@ant-design/icons';
import type { UploadProps } from 'antd';
import {
  detectStreamInfo,
  uploadVideoFile,
  getVideoFiles,
  deleteVideoFile,
  getLocalVideoDevices,
  type LocalVideoDevice,
  type VideoSourceType,
} from '@/services/api';
import { AppModal, StatusBadge, useAppConfirm } from '@/components/common';
import './SourceForm.css';

const { Option } = Select;

const DEFAULT_DECODE_WIDTH = 640;
const DEFAULT_DECODE_HEIGHT = 360;
const DEFAULT_SOURCE_FPS = 5;

const DECODE_WIDTH_MIN = 160;
const DECODE_WIDTH_MAX = 4096;
const DECODE_HEIGHT_MIN = 90;
const DECODE_HEIGHT_MAX = 2160;
const SOURCE_FPS_MIN = 1;
const SOURCE_FPS_MAX = 60;
const AUTO_APPLY_FPS_MAX = 30;

type DecodeRangeField = 'source_decode_width' | 'source_decode_height' | 'source_fps';

const DECODE_RANGE_FIELDS: DecodeRangeField[] = [
  'source_decode_width',
  'source_decode_height',
  'source_fps',
];

const ADVANCED_FIELD_NAMES = new Set([
  'source_decode_width',
  'source_decode_height',
  'source_fps',
  'decode_keyframes_only',
  'v4l2_pixel_format',
  'v4l2_capture_backend',
  'v4l2_sync_dv_timings',
]);

const formatMetricValue = (value: number | string | null | undefined) =>
  value === null || value === undefined || value === '' ? '--' : String(value);

const inferSourceType = (source: any): VideoSourceType => {
  const explicit = String(source?.source_type || '').toLowerCase();
  if (explicit === 'rtsp' || explicit === 'v4l2' || explicit === 'http_flv' || explicit === 'hls' || explicit === 'file') {
    return explicit;
  }
  const url = String(source?.source_url || '').trim();
  const lower = url.toLowerCase();
  if (url.startsWith('/dev/video') || url.startsWith('/dev/v4l/')) return 'v4l2';
  if (lower.startsWith('rtsp://') || lower.startsWith('rtsps://')) return 'rtsp';
  if (lower.endsWith('.m3u8') || lower.endsWith('.m3u')) return 'hls';
  if (lower.startsWith('http://') || lower.startsWith('https://')) return 'http_flv';
  return 'file';
};

const interfaceTagColor = (interfaceType?: string) => {
  if (interfaceType === 'HDMI-IN') return 'purple';
  if (interfaceType === 'MIPI-CSI') return 'cyan';
  if (interfaceType === 'USB') return 'blue';
  return 'default';
};

export interface SourceFormProps {
  visible: boolean;
  editingSource: any;
  onCancel: () => void;
  onSubmit: (values: any) => Promise<void>;
}

const SourceForm: React.FC<SourceFormProps> = ({
  visible,
  editingSource,
  onCancel,
  onSubmit,
}) => {
  const [form] = Form.useForm();
  const watchedSourceUrl = Form.useWatch('source_url', form);
  const watchedDecodeWidth = Form.useWatch('source_decode_width', form);
  const watchedDecodeHeight = Form.useWatch('source_decode_height', form);
  const watchedFps = Form.useWatch('source_fps', form);
  const watchedKeyframesOnly = Form.useWatch('decode_keyframes_only', form);
  const watchedV4l2PixelFormat = Form.useWatch('v4l2_pixel_format', form);
  const watchedV4l2CaptureBackend = Form.useWatch('v4l2_capture_backend', form);
  const watchedV4l2SyncDvTimings = Form.useWatch('v4l2_sync_dv_timings', form);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [detecting, setDetecting] = useState(false);
  const [streamInfo, setStreamInfo] = useState<any>(null);
  const [sourceType, setSourceType] = useState<VideoSourceType>('rtsp');
  const [videoFiles, setVideoFiles] = useState<any[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const [localDevices, setLocalDevices] = useState<LocalVideoDevice[]>([]);
  const [loadingDevices, setLoadingDevices] = useState(false);
  const [devicesError, setDevicesError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState(0);
  const [saving, setSaving] = useState(false);
  const scrollTimerRef = useRef<number | null>(null);
  const preservedDecodeValuesRef = useRef<Partial<Record<DecodeRangeField, number>>>({});
  const confirmAction = useAppConfirm();

  const isEdit = !!editingSource;

  const clearPreservedDecodeField = useCallback((field: DecodeRangeField) => {
    delete preservedDecodeValuesRef.current[field];
  }, []);

  const handleFormValuesChange = useCallback(
    (changedValues: Record<string, unknown>) => {
      for (const field of DECODE_RANGE_FIELDS) {
        if (Object.prototype.hasOwnProperty.call(changedValues, field)) {
          clearPreservedDecodeField(field);
        }
      }
    },
    [clearPreservedDecodeField],
  );

  const createDecodeRangeRule = useCallback(
    (field: DecodeRangeField, min: number, max: number, rangeMessage: string) => ({
      validator: (_: unknown, value: unknown) => {
        if (value === null || value === undefined || value === '') {
          return Promise.resolve();
        }
        const preserved = preservedDecodeValuesRef.current[field];
        if (
          preserved !== undefined
          && value === preserved
          && typeof value === 'number'
          && Number.isInteger(value)
          && value > 0
        ) {
          return Promise.resolve();
        }
        if (typeof value !== 'number' || Number.isNaN(value) || value < min || value > max) {
          return Promise.reject(new Error(rangeMessage));
        }
        return Promise.resolve();
      },
    }),
    [],
  );

  const clearScrollTimer = useCallback(() => {
    if (scrollTimerRef.current !== null) {
      window.clearTimeout(scrollTimerRef.current);
      scrollTimerRef.current = null;
    }
  }, []);

  useEffect(() => clearScrollTimer, [clearScrollTimer]);

  const loadVideoFiles = useCallback(async () => {
    setLoadingFiles(true);
    try {
      const result = await getVideoFiles();
      if (result.success) {
        setVideoFiles(result.data || []);
      }
    } catch (error: any) {
      console.error('加载视频文件列表失败:', error);
    } finally {
      setLoadingFiles(false);
    }
  }, []);

  const loadLocalDevices = useCallback(async () => {
    setLoadingDevices(true);
    setDevicesError(null);
    try {
      const result = await getLocalVideoDevices();
      if (result?.success) {
        setLocalDevices(result.devices || []);
      } else {
        setLocalDevices([]);
        setDevicesError(result?.error || tr('扫描本地采集节点失败'));
      }
    } catch (error: any) {
      setLocalDevices([]);
      setDevicesError(
        error?.response?.data?.error || tr('无法连接 Worker 扫描本地视频设备，可手动输入节点路径'),
      );
    } finally {
      setLoadingDevices(false);
    }
  }, []);

  // 当弹窗打开或 editingSource 变化时，回填表单数据并重置高级面板折叠状态
  useEffect(() => {
    clearScrollTimer();
    setAdvancedOpen(false);
    if (visible && editingSource) {
      const nextPreserved: Partial<Record<DecodeRangeField, number>> = {};
      for (const field of DECODE_RANGE_FIELDS) {
        const raw = editingSource[field];
        if (typeof raw === 'number' && Number.isInteger(raw) && raw > 0) {
          nextPreserved[field] = raw;
        }
      }
      preservedDecodeValuesRef.current = nextPreserved;

      const type = inferSourceType(editingSource);
      const cfg = editingSource.source_config || {};
      setSourceType(type);
      setStreamInfo(null);

      form.resetFields();
      form.setFieldsValue({
        source_code: editingSource.source_code,
        name: editingSource.name,
        source_type: type,
        source_url: editingSource.source_url,
        source_decode_width: editingSource.source_decode_width,
        source_decode_height: editingSource.source_decode_height,
        source_fps: editingSource.source_fps,
        decode_keyframes_only:
          editingSource.decode_keyframes_only == null
            ? 'inherit'
            : editingSource.decode_keyframes_only
              ? 'enabled'
              : 'disabled',
        enabled: editingSource.enabled !== undefined ? editingSource.enabled : true,
        v4l2_pixel_format: cfg.pixel_format || 'auto',
        v4l2_capture_backend: cfg.capture_backend || 'auto',
        v4l2_sync_dv_timings: cfg.sync_dv_timings !== undefined ? cfg.sync_dv_timings : true,
      });

      if (type === 'file') {
        loadVideoFiles();
      } else if (type === 'v4l2') {
        loadLocalDevices();
      }
    } else {
      preservedDecodeValuesRef.current = {};
      if (visible && !editingSource) {
        form.resetFields();
        setStreamInfo(null);
        setSourceType('rtsp');
        setVideoFiles([]);
        setLocalDevices([]);
        setDevicesError(null);
      }
    }
  }, [visible, editingSource, form, loadVideoFiles, loadLocalDevices, clearScrollTimer]);

  useEffect(() => {
    if (!visible) return;
    if (sourceType === 'file') {
      loadVideoFiles();
    } else if (sourceType === 'v4l2') {
      loadLocalDevices();
    }
  }, [sourceType, visible, loadVideoFiles, loadLocalDevices]);

  const handleDetect = async () => {
    const url = form.getFieldValue('source_url');
    if (!url) {
      message.warning(sourceType === 'v4l2' ? tr('请先选择或输入设备节点路径') : tr('请先输入源地址'));
      return;
    }

    setDetecting(true);
    try {
      const result = await detectStreamInfo(url, sourceType);
      if (result.success) {
        const hasSignal = result.width > 0 && result.height > 0;
        setStreamInfo({
          width: result.width,
          height: result.height,
          resolution: hasSignal ? `${result.width}x${result.height}` : tr('未锁定有效信号'),
          fps: result.fps || 0,
          interface_type: result.interface_type,
          driver: result.driver,
          card: result.card,
          signal_locked: result.signal_locked,
          warning: result.warning,
          supported_pixel_formats: result.supported_pixel_formats,
        });
        if (result.warning) {
          message.warning(result.warning);
        } else {
          message.success({
            content: sourceType === 'v4l2' ? tr('设备节点检测成功') : tr('流信息检测成功'),
            duration: 2,
          });
        }
      } else {
        message.error(result.error || tr('检测失败'));
        setStreamInfo(null);
      }
    } catch (error: any) {
      message.error(error?.response?.data?.error || tr('检测失败'));
      setStreamInfo(null);
    } finally {
      setDetecting(false);
    }
  };

  const revealAdvancedFieldError = useCallback(
    (error: any): boolean => {
      const errorFields: Array<{ name?: Array<string | number> }> = error?.errorFields || [];
      const firstAdvancedField = errorFields.find((field) => {
        const fieldName = Array.isArray(field?.name) ? String(field.name[0] ?? '') : '';
        return ADVANCED_FIELD_NAMES.has(fieldName);
      });
      if (!firstAdvancedField?.name) {
        return false;
      }
      setAdvancedOpen(true);
      clearScrollTimer();
      scrollTimerRef.current = window.setTimeout(() => {
        form.scrollToField(firstAdvancedField.name!, { block: 'nearest' });
        scrollTimerRef.current = null;
      }, 80);
      return true;
    },
    [clearScrollTimer, form],
  );

  const handleApplyDetectedParams = async () => {
    if (!streamInfo || !(streamInfo.width > 0 && streamInfo.height > 0)) {
      return;
    }
    const nextFps =
      streamInfo.fps > 0
        ? Math.min(Math.max(Math.round(streamInfo.fps), SOURCE_FPS_MIN), AUTO_APPLY_FPS_MAX)
        : DEFAULT_SOURCE_FPS;
    preservedDecodeValuesRef.current = {};
    form.setFieldsValue({
      source_decode_width: streamInfo.width,
      source_decode_height: streamInfo.height,
      source_fps: nextFps,
    });
    try {
      await form.validateFields([
        'source_decode_width',
        'source_decode_height',
        'source_fps',
      ]);
      message.success(tr('已应用检测参数'));
    } catch (error: any) {
      revealAdvancedFieldError(error);
    }
  };

  const handleSubmit = async () => {
    setSaving(true);
    try {
      const values = await form.validateFields();
      const {
        v4l2_pixel_format,
        v4l2_capture_backend,
        v4l2_sync_dv_timings,
        ...rest
      } = values;
      const keyframeMode = rest.decode_keyframes_only;
      const payload: any = {
        ...rest,
        source_type: sourceType,
        decode_keyframes_only:
          sourceType === 'v4l2'
            ? null
            : keyframeMode === 'inherit'
              ? null
              : keyframeMode === 'enabled',
      };
      if (sourceType === 'v4l2') {
        payload.source_config = {
          pixel_format: v4l2_pixel_format || 'auto',
          capture_backend: v4l2_capture_backend || 'auto',
          sync_dv_timings: v4l2_sync_dv_timings !== false,
        };
      }
      await onSubmit(payload);
      clearScrollTimer();
      preservedDecodeValuesRef.current = {};
      form.resetFields();
      setStreamInfo(null);
      setAdvancedOpen(false);
    } catch (error: any) {
      revealAdvancedFieldError(error);
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = () => {
    clearScrollTimer();
    preservedDecodeValuesRef.current = {};
    form.resetFields();
    setStreamInfo(null);
    setAdvancedOpen(false);
    setVideoFiles([]);
    setLocalDevices([]);
    setDevicesError(null);
    setSourceType('rtsp');
    onCancel();
  };

  const handleUpload: UploadProps['customRequest'] = async (options) => {
    const { file, onSuccess, onError } = options;
    setUploading(true);
    setUploadProgress(0);

    try {
      const result = await uploadVideoFile(file as File);
      if (result.success) {
        message.success(tr('视频上传成功'));
        setUploadProgress(100);
        form.setFieldValue('source_url', result.data.path);
        await loadVideoFiles();
        onSuccess?.(result);
      } else {
        message.error(result.error || tr('上传失败'));
        onError?.(new Error(result.error || tr('上传失败')));
      }
    } catch (error: any) {
      message.error(error.message || tr('上传失败'));
      onError?.(error);
    } finally {
      setUploading(false);
      setUploadProgress(0);
    }
  };

  const handleDeleteFile = async (filename: string) => {
    confirmAction({
      title: tr('删除视频文件'),
      objectName: filename,
      description: tr('正在使用该文件的视频源可能无法继续运行。'),
      onConfirm: async () => {
        try {
          const result = await deleteVideoFile(filename);
          if (result.success) {
            message.success(tr('视频文件已删除'));
            await loadVideoFiles();
          } else {
            message.error(result.error || tr('删除失败'));
          }
        } catch (error: any) {
          message.error(error.message || tr('删除失败'));
        }
      },
    });
  };

  const formatFileSize = (bytes: number) => {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(2) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
  };

  const handleSourceTypeChange = (value: VideoSourceType) => {
    setSourceType(value);
    setStreamInfo(null);
    form.setFieldValue('source_url', undefined);
  };

  const handleSelectLocalDevice = (device: LocalVideoDevice, useStablePath: boolean = false) => {
    const chosenPath = (useStablePath && device.by_path) ? device.by_path : device.path;
    form.setFieldValue('source_url', chosenPath);
    setStreamInfo({
      width: device.width,
      height: device.height,
      resolution: device.width > 0 && device.height > 0
        ? `${device.width}x${device.height}`
        : tr('未锁定有效信号'),
      fps: device.fps || 0,
      interface_type: device.interface_type,
      driver: device.driver,
      card: device.card,
      signal_locked: device.signal_locked,
      warning: device.warning,
      supported_pixel_formats: device.supported_pixel_formats,
    });
  };

  const handleAdvancedCollapseKeyDown = useCallback((event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== ' ' && event.code !== 'Space') {
      return;
    }
    if (event.altKey || event.ctrlKey || event.metaKey) {
      return;
    }
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    if (
      !target.matches('.ant-collapse-header[role="button"]')
      || target.parentElement !== event.currentTarget
      || target.getAttribute('aria-disabled') === 'true'
    ) {
      return;
    }
    event.preventDefault();
    if (event.repeat) {
      return;
    }
    setAdvancedOpen((prev) => !prev);
  }, []);

  const isNetworkStream = sourceType === 'rtsp' || sourceType === 'http_flv' || sourceType === 'hls';
  const networkUrlPlaceholder =
    sourceType === 'rtsp'
      ? 'rtsp://192.168.1.100:554/stream'
      : sourceType === 'hls'
        ? 'http://192.168.1.100:8080/live/stream.m3u8'
        : 'http://192.168.1.100:8080/live/stream.flv';

  const fallbackDecodeWidth = isEdit ? editingSource?.source_decode_width : DEFAULT_DECODE_WIDTH;
  const fallbackDecodeHeight = isEdit ? editingSource?.source_decode_height : DEFAULT_DECODE_HEIGHT;
  const fallbackSourceFps = isEdit ? editingSource?.source_fps : DEFAULT_SOURCE_FPS;
  const fallbackKeyframeMode = isEdit
    ? editingSource?.decode_keyframes_only == null
      ? 'inherit'
      : editingSource.decode_keyframes_only
        ? 'enabled'
        : 'disabled'
    : 'inherit';
  const fallbackV4l2PixelFormat = editingSource?.source_config?.pixel_format || 'auto';
  const fallbackV4l2CaptureBackend = editingSource?.source_config?.capture_backend || 'auto';
  const fallbackV4l2SyncDvTimings = editingSource?.source_config?.sync_dv_timings !== false;

  const summaryWidth =
    watchedDecodeWidth === undefined ? fallbackDecodeWidth : watchedDecodeWidth;
  const summaryHeight =
    watchedDecodeHeight === undefined ? fallbackDecodeHeight : watchedDecodeHeight;
  const summaryFps =
    watchedFps === undefined ? fallbackSourceFps : watchedFps;
  const summaryKeyframeMode =
    watchedKeyframesOnly === undefined ? fallbackKeyframeMode : watchedKeyframesOnly;
  const summaryPixelFormat =
    watchedV4l2PixelFormat === undefined ? fallbackV4l2PixelFormat : watchedV4l2PixelFormat;
  const summaryCaptureBackend =
    watchedV4l2CaptureBackend === undefined ? fallbackV4l2CaptureBackend : watchedV4l2CaptureBackend;
  const summarySyncDvTimings =
    watchedV4l2SyncDvTimings === undefined ? fallbackV4l2SyncDvTimings : watchedV4l2SyncDvTimings;

  const advancedSummaryParts = [
    `${formatMetricValue(summaryWidth)}×${formatMetricValue(summaryHeight)} @ ${formatMetricValue(summaryFps)}fps`,
  ];
  if (sourceType === 'v4l2') {
    advancedSummaryParts.push(String(summaryPixelFormat || 'auto').toUpperCase());
    if (summaryCaptureBackend === 'v4l2_mmap') {
      advancedSummaryParts.push('MMAP');
    } else if (summaryCaptureBackend === 'ffmpeg_v4l2') {
      advancedSummaryParts.push('FFmpeg');
    }
    if (summarySyncDvTimings === false) {
      advancedSummaryParts.push(tr('关闭时序同步'));
    }
  } else if (summaryKeyframeMode === 'enabled') {
    advancedSummaryParts.push(tr('仅关键帧'));
  } else if (summaryKeyframeMode === 'disabled') {
    advancedSummaryParts.push(tr('完整解码'));
  }
  const advancedSummaryText = advancedSummaryParts.join(' · ');

  return (
    <AppModal
      kind="form"
      title={isEdit ? tr('编辑视频源') : tr('添加视频源')}
      description={tr('配置输入地址、解码参数和调度状态')}
      open={visible}
      onCancel={handleCancel}
      onOk={handleSubmit}
      size="lg"
      okText={isEdit ? tr('保存视频源') : tr('添加视频源')}
      cancelText={tr('取消')}
      confirmLoading={saving}
      okButtonProps={{ disabled: saving }}
      cancelButtonProps={{ disabled: saving }}
      closable={!saving && !uploading}
      keyboard={!saving && !uploading}
      className="source-form-modal"
    >
      <Form
        form={form}
        layout="vertical"
        onValuesChange={handleFormValuesChange}
        initialValues={{
          enabled: true,
          source_type: 'rtsp',
          source_decode_width: DEFAULT_DECODE_WIDTH,
          source_decode_height: DEFAULT_DECODE_HEIGHT,
          source_fps: DEFAULT_SOURCE_FPS,
          decode_keyframes_only: 'inherit',
          v4l2_pixel_format: 'auto',
          v4l2_capture_backend: 'auto',
          v4l2_sync_dv_timings: true,
        }}
      >
        {/* 第 1 层：基本信息（2 列网格） */}
        <div className="form-section">
          <div className="form-section-header">
            <InfoCircleOutlined className="section-icon" />
            <span className="section-title">{tr('基本信息')}</span>
          </div>

          <div className="form-section-content basic-info-grid">
            <Form.Item
              label={tr('视频源编码')}
              name="source_code"
              rules={[{ required: true, message: tr('请输入视频源编码') }]}
              extra={tr('唯一标识符，例如: cam001 / hdmi0')}
            >
              <Input placeholder={tr('例如: cam001')} />
            </Form.Item>

            <Form.Item
              label={tr('视频源名称')}
              name="name"
              rules={[{ required: true, message: tr('请输入视频源名称') }]}
              extra={tr('显示名称，例如: 一号摄像头 / HDMI 输入')}
            >
              <Input placeholder={tr('例如: 一号摄像头')} />
            </Form.Item>
          </div>
        </div>

        {/* 第 2 层：视频源接入主区 */}
        <div className="form-section">
          <div className="form-section-header">
            <VideoCameraOutlined className="section-icon" />
            <span className="section-title">{tr('视频源配置')}</span>
          </div>

          <div className="form-section-content">
            <Form.Item
              label={tr('源类型')}
              name="source_type"
              rules={[{ required: true, message: tr('请选择源类型') }]}
            >
              <Select onChange={handleSourceTypeChange}>
                <Option value="rtsp">{tr('RTSP 流')}</Option>
                <Option value="v4l2">{tr('本地设备（HDMI-IN / MIPI / USB）')}</Option>
                <Option value="http_flv">{tr('HTTP-FLV 流')}</Option>
                <Option value="hls">{tr('HLS 流')}</Option>
                <Option value="file">{tr('本地文件')}</Option>
              </Select>
            </Form.Item>

            {isNetworkStream && (
              <Form.Item
                label={
                  sourceType === 'rtsp'
                    ? tr('RTSP 地址')
                    : sourceType === 'hls'
                      ? tr('HLS 地址')
                      : tr('HTTP-FLV 地址')
                }
                name="source_url"
                rules={[{ required: true, message: tr('请输入流地址') }]}
              >
                <Input
                  placeholder={networkUrlPlaceholder}
                  addonAfter={
                    <Button
                      type="link"
                      size="small"
                      icon={<ScanOutlined />}
                      onClick={handleDetect}
                      loading={detecting}
                      style={{ padding: '0 8px' }}
                    >
                      {tr('检测')}
                    </Button>
                  }
                />
              </Form.Item>
            )}

            {sourceType === 'v4l2' && (
              <>
                <Form.Item
                  label={tr('本地设备节点路径')}
                  name="source_url"
                  rules={[
                    { required: true, message: tr('请选择或输入本地采集设备节点路径') },
                    {
                      pattern: /^\/dev\/(?:video[0-9A-Za-z_-]+|v4l\/by-(?:path|id)\/[0-9A-Za-z._:@+-]+)$/,
                      message: tr('仅支持 /dev/video* 或 /dev/v4l/by-path/*、/dev/v4l/by-id/*'),
                    },
                  ]}
                  extra={tr('可从下方发现列表点击选择，也可直接手动输入 /dev/video0 或稳定路径 /dev/v4l/by-path/...')}
                >
                  <Input
                    placeholder="/dev/video0"
                    addonAfter={
                      <Button
                        type="link"
                        size="small"
                        icon={<ScanOutlined />}
                        onClick={handleDetect}
                        loading={detecting}
                        style={{ padding: '0 8px' }}
                      >
                        {tr('检测')}
                      </Button>
                    }
                  />
                </Form.Item>

                <Form.Item
                  label={
                    <Space size={8}>
                      <span>{tr('已发现的本地采集节点')}</span>
                      <Button
                        type="link"
                        size="small"
                        icon={<ReloadOutlined />}
                        loading={loadingDevices}
                        onClick={loadLocalDevices}
                        style={{ padding: 0 }}
                      >
                        {tr('刷新节点')}
                      </Button>
                    </Space>
                  }
                >
                  {devicesError && (
                    <Alert
                      type="warning"
                      showIcon
                      message={devicesError}
                      style={{ marginBottom: 8 }}
                    />
                  )}
                  <div className="source-picker-list">
                    <List
                      size="small"
                      loading={loadingDevices}
                      dataSource={localDevices}
                      locale={{
                        emptyText: tr('未自动发现 V4L2 采集节点（可在上方手动输入路径，如 /dev/video0）'),
                      }}
                      renderItem={(device) => {
                        const isSelected =
                          watchedSourceUrl === device.path
                          || (device.by_path && watchedSourceUrl === device.by_path);
                        const occupiedByOther =
                          device.in_use_by
                          && (!editingSource || device.in_use_by.id !== editingSource.id);
                        return (
                          <List.Item
                            className={`source-picker-item ${isSelected ? 'source-picker-item--selected' : ''}`}
                            onClick={() => handleSelectLocalDevice(device, false)}
                            actions={
                              device.by_path
                                ? [
                                    <Button
                                      key="stable"
                                      type="link"
                                      size="small"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        handleSelectLocalDevice(device, true);
                                      }}
                                    >
                                      {tr('用稳定路径')}
                                    </Button>,
                                  ]
                                : undefined
                            }
                          >
                            <List.Item.Meta
                              avatar={<UsbOutlined className="source-picker-icon" />}
                              title={
                                <Space size={6} wrap>
                                  <span style={{ fontWeight: 500, fontSize: 13 }}>{device.path}</span>
                                  <Tag color={interfaceTagColor(device.interface_type)}>
                                    {device.interface_type}
                                  </Tag>
                                  {device.is_mplane && <Tag>MPLANE</Tag>}
                                  {isSelected && <Tag color="blue">{tr('已选择')}</Tag>}
                                  {occupiedByOther && (
                                    <Tag color="orange">
                                      {trf('已被 __VAR0__ 占用', [device.in_use_by?.name || ''])}
                                    </Tag>
                                  )}
                                </Space>
                              }
                              description={
                                <span style={{ fontSize: 12 }}>
                                  {device.card || device.driver}
                                  {device.driver ? ` (${device.driver})` : ''}
                                  {' · '}
                                  {device.signal_locked === false
                                    ? tr('未锁定有效信号')
                                    : device.width > 0 && device.height > 0
                                      ? `${device.width}x${device.height}${device.fps ? `@${device.fps}fps` : ''}`
                                      : tr('待协商分辨率')}
                                </span>
                              }
                            />
                          </List.Item>
                        );
                      }}
                    />
                  </div>
                </Form.Item>
              </>
            )}

            {sourceType === 'file' && (
              <>
                <Form.Item
                  label={tr('视频文件')}
                  required
                  extra={tr('上传新文件或从列表中选择已有文件')}
                >
                  <Space direction="vertical" style={{ width: '100%' }}>
                    <Upload
                      customRequest={handleUpload}
                      showUploadList={false}
                      accept="video/*"
                      disabled={uploading}
                    >
                      <Button icon={<UploadOutlined />} loading={uploading}>
                        {uploading ? tr('上传中...') : tr('上传视频文件')}
                      </Button>
                    </Upload>
                    {uploading && uploadProgress > 0 && (
                      <Progress percent={uploadProgress} size="small" />
                    )}
                  </Space>
                </Form.Item>

                {videoFiles.length > 0 && (
                  <Form.Item label={tr('或选择已有文件')}>
                    <div className="source-picker-list">
                      <List
                        size="small"
                        loading={loadingFiles}
                        dataSource={videoFiles}
                        renderItem={(item: any) => (
                          <List.Item
                            className={`source-picker-item ${watchedSourceUrl === item.path ? 'source-picker-item--selected' : ''}`}
                            onClick={() => form.setFieldValue('source_url', item.path)}
                            actions={[
                              <Button
                                type="text"
                                size="small"
                                danger
                                icon={<DeleteOutlined />}
                                aria-label={trf('删除视频文件 __VAR0__', [item.filename])}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handleDeleteFile(item.filename);
                                }}
                              />,
                            ]}
                          >
                            <List.Item.Meta
                              avatar={<FileOutlined className="source-picker-icon" />}
                              title={
                                <Space>
                                  <span style={{ fontSize: '13px' }}>{item.filename}</span>
                                  {watchedSourceUrl === item.path && (
                                    <Tag color="blue">{tr('已选择')}</Tag>
                                  )}
                                </Space>
                              }
                              description={<span style={{ fontSize: '12px' }}>{formatFileSize(item.size)}</span>}
                            />
                          </List.Item>
                        )}
                      />
                    </div>
                  </Form.Item>
                )}

                <Form.Item
                  label={tr('文件路径')}
                  name="source_url"
                  rules={[{ required: true, message: tr('请选择或上传视频文件') }]}
                  hidden
                >
                  <Input />
                </Form.Item>
              </>
            )}

            {streamInfo && (
              <Alert
                type="info"
                showIcon
                className="source-stream-alert"
                message={sourceType === 'v4l2' ? tr('检测到设备信息') : tr('检测到流信息')}
                description={`${streamInfo.interface_type ? `[${streamInfo.interface_type}] ` : ''}${streamInfo.resolution}${streamInfo.fps > 0 ? ` · ${streamInfo.fps} FPS` : ''}`}
                action={
                  streamInfo.width > 0 && streamInfo.height > 0 ? (
                    <Button
                      size="small"
                      variant="outline"
                      tone="info"
                      onClick={handleApplyDetectedParams}
                    >
                      {tr('应用检测参数')}
                    </Button>
                  ) : undefined
                }
              />
            )}
          </div>
        </div>

        {/* 第 3 层：紧凑启用调度状态行 */}
        <div className="source-schedule-row">
          <div className="source-schedule-row__info">
            <div className="source-schedule-row__title-line">
              <span className="source-schedule-row__title">{tr('启用')}</span>
              {isEdit && (
                <span className="source-schedule-row__status">
                  <span className="source-schedule-row__status-label">{tr('运行状态')}</span>
                  <StatusBadge status={editingSource?.status || 'STOPPED'} size="small" />
                </span>
              )}
            </div>
            <div className="source-schedule-row__desc">
              {isEdit
                ? tr('运行状态由轮转调度器自动维护；“启用”仅表示允许该视频源参与调度。')
                : tr('开启后允许该视频源参与解码与工作流调度')}
            </div>
          </div>
          <div className="source-schedule-row__control">
            <Form.Item name="enabled" valuePropName="checked" noStyle>
              <Switch aria-label={tr('启用')} />
            </Form.Item>
          </div>
        </div>

        {/* 第 4 层：默认收起的高级配置折叠面板 */}
        <Collapse
          ghost
          activeKey={advancedOpen ? ['advanced'] : []}
          onChange={(keys) =>
            setAdvancedOpen(Array.isArray(keys) ? keys.includes('advanced') : Boolean(keys))
          }
          className="source-advanced-collapse"
          items={[
            {
              key: 'advanced',
              forceRender: true,
              onKeyDown: handleAdvancedCollapseKeyDown,
              label: (
                <div className="source-advanced-header">
                  <div className="source-advanced-header__main">
                    <SettingOutlined className="section-icon" aria-hidden="true" />
                    <span className="source-advanced-header__text">
                      <span className="source-advanced-header__title">{tr('高级配置')}</span>
                      <span className="source-advanced-header__subtitle">
                        {sourceType === 'v4l2'
                          ? tr('输出尺寸、像素格式与采集引擎')
                          : tr('解码尺寸、帧率与关键帧策略')}
                      </span>
                    </span>
                  </div>
                  <code className="source-advanced-summary">{advancedSummaryText}</code>
                </div>
              ),
              children: (
                <div className="source-advanced-body">
                  <div className="decode-params">
                    <Form.Item
                      label={tr('解码宽度')}
                      name="source_decode_width"
                      rules={[
                        { required: true, message: tr('请输入解码宽度') },
                        createDecodeRangeRule(
                          'source_decode_width',
                          DECODE_WIDTH_MIN,
                          DECODE_WIDTH_MAX,
                          trf('解码宽度需在 __VAR0__ - __VAR1__ px 之间', [
                            DECODE_WIDTH_MIN,
                            DECODE_WIDTH_MAX,
                          ]),
                        ),
                      ]}
                      extra="px"
                    >
                      <InputNumber
                        min={DECODE_WIDTH_MIN}
                        max={DECODE_WIDTH_MAX}
                        onInput={() => clearPreservedDecodeField('source_decode_width')}
                        onStep={() => clearPreservedDecodeField('source_decode_width')}
                        style={{ width: '100%' }}
                      />
                    </Form.Item>

                    <Form.Item
                      label={tr('解码高度')}
                      name="source_decode_height"
                      rules={[
                        { required: true, message: tr('请输入解码高度') },
                        createDecodeRangeRule(
                          'source_decode_height',
                          DECODE_HEIGHT_MIN,
                          DECODE_HEIGHT_MAX,
                          trf('解码高度需在 __VAR0__ - __VAR1__ px 之间', [
                            DECODE_HEIGHT_MIN,
                            DECODE_HEIGHT_MAX,
                          ]),
                        ),
                      ]}
                      extra="px"
                    >
                      <InputNumber
                        min={DECODE_HEIGHT_MIN}
                        max={DECODE_HEIGHT_MAX}
                        onInput={() => clearPreservedDecodeField('source_decode_height')}
                        onStep={() => clearPreservedDecodeField('source_decode_height')}
                        style={{ width: '100%' }}
                      />
                    </Form.Item>

                    <Form.Item
                      label={tr('解码帧率')}
                      name="source_fps"
                      rules={[
                        { required: true, message: tr('请输入解码帧率') },
                        createDecodeRangeRule(
                          'source_fps',
                          SOURCE_FPS_MIN,
                          SOURCE_FPS_MAX,
                          trf('解码帧率需在 __VAR0__ - __VAR1__ fps 之间', [
                            SOURCE_FPS_MIN,
                            SOURCE_FPS_MAX,
                          ]),
                        ),
                      ]}
                      extra="fps"
                    >
                      <InputNumber
                        min={SOURCE_FPS_MIN}
                        max={SOURCE_FPS_MAX}
                        onInput={() => clearPreservedDecodeField('source_fps')}
                        onStep={() => clearPreservedDecodeField('source_fps')}
                        style={{ width: '100%' }}
                      />
                    </Form.Item>
                  </div>

                  {sourceType !== 'v4l2' && (
                    <Form.Item
                      label={tr('仅解码关键帧')}
                      name="decode_keyframes_only"
                      extra={tr('默认继承系统设置（系统默认关闭）。RKMPP 开启后可能产生多 GOP 延迟。')}
                    >
                      <Select>
                        <Option value="inherit">{tr('继承系统设置')}</Option>
                        <Option value="disabled">{tr('关闭（完整解码）')}</Option>
                        <Option value="enabled">{tr('开启（仅关键帧）')}</Option>
                      </Select>
                    </Form.Item>
                  )}

                  {sourceType === 'v4l2' && (
                    <div className="decode-params">
                      <Form.Item
                        label={tr('输入像素格式')}
                        name="v4l2_pixel_format"
                        extra={tr('推荐自动，优先 NV12 零拷贝')}
                      >
                        <Select>
                          <Option value="auto">{tr('自动协商（推荐）')}</Option>
                          <Option value="nv12">NV12</Option>
                          <Option value="nv21">NV21</Option>
                          <Option value="yuyv">YUYV (4:2:2)</Option>
                          <Option value="uyvy">UYVY (4:2:2)</Option>
                          <Option value="bgr24">BGR24</Option>
                          <Option value="rgb24">RGB24</Option>
                          <Option value="nv16">NV16</Option>
                          <Option value="nv24">NV24</Option>
                          <Option value="mjpeg">MJPEG</Option>
                        </Select>
                      </Form.Item>

                      <Form.Item
                        label={tr('采集引擎')}
                        name="v4l2_capture_backend"
                        extra={tr('自动兼容 MPLANE 与 RKMPP')}
                      >
                        <Select>
                          <Option value="auto">{tr('自动选择（推荐）')}</Option>
                          <Option value="v4l2_mmap">{tr('原生 V4L2 mmap（零拷贝）')}</Option>
                          <Option value="ffmpeg_v4l2">FFmpeg V4L2</Option>
                        </Select>
                      </Form.Item>

                      <Form.Item
                        label={tr('HDMI 时序自动同步')}
                        name="v4l2_sync_dv_timings"
                        valuePropName="checked"
                        extra={tr('HDMI-IN 必开')}
                      >
                        <Switch />
                      </Form.Item>
                    </div>
                  )}

                  <Alert
                    type="info"
                    showIcon
                    className="form-tips-alert"
                    message={tr('提示：')}
                    description={
                      <div className="tips-list">
                        {sourceType === 'v4l2' ? (
                          <>
                            <div>{tr('• 本地直连设备直接通过 V4L2 零拷贝读取，实时画面请使用「最新检测帧」预览')}</div>
                            <div>{tr('• 同一物理设备节点同时只能被一个已启用的视频源独占采集')}</div>
                            <div>{tr('• 推荐使用 /dev/v4l/by-path/... 稳定路径，避免重启后设备编号漂移')}</div>
                          </>
                        ) : (
                          <>
                            <div>{tr('• 点击"检测"按钮可自动获取流信息')}</div>
                            <div>{tr('• 较低的分辨率和帧率能提高处理效率')}</div>
                            <div>{tr('• 默认配置: 640x360@5fps | 可按算力和检测精度需求调高')}</div>
                          </>
                        )}
                      </div>
                    }
                  />
                </div>
              ),
            },
          ]}
        />
      </Form>
    </AppModal>
  );
};

export default SourceForm;
