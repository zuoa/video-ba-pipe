import { tr, trf } from '@/i18n/tr';
import React, { useState, useEffect, useCallback } from 'react';
import {
  Form,
  Input,
  InputNumber,
  Switch,
  Select,
  Divider,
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
  ControlOutlined,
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
import { AppModal, useAppConfirm } from '@/components/common';
import './SourceForm.css';

const { Option } = Select;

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
  const confirmAction = useAppConfirm();

  const isEdit = !!editingSource;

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

  // 当弹窗打开或 editingSource 变化时，回填表单数据
  useEffect(() => {
    if (visible && editingSource) {
      const type = inferSourceType(editingSource);
      const cfg = editingSource.source_config || {};
      setSourceType(type);
      setStreamInfo(null);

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
    } else if (visible && !editingSource) {
      form.resetFields();
      setStreamInfo(null);
      setSourceType('rtsp');
      setVideoFiles([]);
      setLocalDevices([]);
      setDevicesError(null);
    }
  }, [visible, editingSource, form, loadVideoFiles, loadLocalDevices]);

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
      form.resetFields();
      setStreamInfo(null);
    } catch (error) {
      // Validation or submit failed
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = () => {
    form.resetFields();
    setStreamInfo(null);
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

  const isNetworkStream = sourceType === 'rtsp' || sourceType === 'http_flv' || sourceType === 'hls';
  const networkUrlPlaceholder =
    sourceType === 'rtsp'
      ? 'rtsp://192.168.1.100:554/stream'
      : sourceType === 'hls'
        ? 'http://192.168.1.100:8080/live/stream.m3u8'
        : 'http://192.168.1.100:8080/live/stream.flv';

  return (
    <AppModal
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
        initialValues={{
          enabled: true,
          source_type: 'rtsp',
          source_decode_width: 640,
          source_decode_height: 360,
          source_fps: 5,
          decode_keyframes_only: 'inherit',
          v4l2_pixel_format: 'auto',
          v4l2_capture_backend: 'auto',
          v4l2_sync_dv_timings: true,
        }}
      >
        {/* 基本信息 */}
        <div className="form-section">
          <div className="form-section-header">
            <InfoCircleOutlined className="section-icon" />
            <span className="section-title">{tr('基本信息')}</span>
          </div>

          <div className="form-section-content">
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

        {/* 视频源配置 */}
        <div className="form-section">
          <div className="form-section-header">
            <VideoCameraOutlined className="section-icon" />
            <span className="section-title">{tr('视频源配置')}</span>
          </div>

          <div className="form-section-content">
            <Form.Item
              label={tr('源类型')}
              name="source_type"
              initialValue="rtsp"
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
                  <div
                    style={{
                      border: '1px solid #d9d9d9',
                      borderRadius: '6px',
                      maxHeight: '220px',
                      overflowY: 'auto',
                    }}
                  >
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
                            style={{
                              cursor: 'pointer',
                              padding: '8px 12px',
                              borderBottom: '1px solid #f0f0f0',
                              backgroundColor: isSelected ? '#e6f7ff' : 'transparent',
                            }}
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
                              avatar={<UsbOutlined style={{ fontSize: 18, color: '#1890ff' }} />}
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
                    <div style={{ border: '1px solid #d9d9d9', borderRadius: '6px', maxHeight: '200px', overflowY: 'auto' }}>
                      <List
                        size="small"
                        loading={loadingFiles}
                        dataSource={videoFiles}
                        renderItem={(item: any) => (
                          <List.Item
                            style={{
                              cursor: 'pointer',
                              padding: '8px 12px',
                              borderBottom: '1px solid #f0f0f0',
                              backgroundColor: watchedSourceUrl === item.path ? '#e6f7ff' : 'transparent',
                            }}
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
                              avatar={<FileOutlined style={{ fontSize: '20px', color: '#1890ff' }} />}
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
              <div className="stream-info">
                <InfoCircleOutlined style={{ color: '#1890ff', marginRight: 8 }} />
                <div className="stream-info-content">
                  <span className="stream-info-label">
                    {sourceType === 'v4l2' ? tr('检测到设备信息') : tr('检测到流信息')}
                  </span>
                  <span className="stream-info-value">
                    {streamInfo.interface_type ? `[${streamInfo.interface_type}] ` : ''}
                    {streamInfo.resolution}
                    {streamInfo.fps > 0 ? ` · ${streamInfo.fps} FPS` : ''}
                  </span>
                </div>
                {streamInfo.width > 0 && streamInfo.height > 0 && (
                  <Button
                    size="small"
                    onClick={() =>
                      form.setFieldsValue({
                        source_decode_width: streamInfo.width,
                        source_decode_height: streamInfo.height,
                        source_fps: Math.min(Math.max(streamInfo.fps || 5, 1), 30),
                      })
                    }
                  >
                    {tr('应用检测参数')}
                  </Button>
                )}
              </div>
            )}

            <Divider orientation="left" plain>
              <Space>
                <SettingOutlined />
                {sourceType === 'v4l2' ? tr('输出分析参数') : tr('解码参数')}
              </Space>
            </Divider>

            <div className="decode-params">
              <Form.Item
                label={tr('解码宽度')}
                name="source_decode_width"
                rules={[{ required: true, message: tr('请输入解码宽度') }]}
                extra="px"
              >
                <InputNumber min={160} max={4096} style={{ width: '100%' }} />
              </Form.Item>

              <Form.Item
                label={tr('解码高度')}
                name="source_decode_height"
                rules={[{ required: true, message: tr('请输入解码高度') }]}
                extra="px"
              >
                <InputNumber min={90} max={2160} style={{ width: '100%' }} />
              </Form.Item>

              <Form.Item
                label={tr('解码帧率')}
                name="source_fps"
                rules={[{ required: true, message: tr('请输入解码帧率') }]}
                extra="fps"
              >
                <InputNumber min={1} max={60} style={{ width: '100%' }} />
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

            <div className="form-tips">
              <InfoCircleOutlined className="tips-icon" />
              <div className="tips-content">
                <div className="tips-title">{tr('提示：')}</div>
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
              </div>
            </div>
          </div>
        </div>

        {/* 控制 */}
        <div className="form-section">
          <div className="form-section-header">
            <ControlOutlined className="section-icon" />
            <span className="section-title">{tr('控制')}</span>
          </div>

          <div className="form-section-content">
            <div className="control-items">
              <Form.Item
                label={tr('启用')}
                name="enabled"
                valuePropName="checked"
                extra={tr('是否激活')}
              >
                <Switch />
              </Form.Item>

              <Form.Item
                label={tr('运行状态')}
                extra={tr('运行状态由轮转调度器自动维护；“启用”仅表示允许该视频源参与调度。')}
              >
                <Tag color={editingSource?.status === 'RUNNING' ? 'green' : 'default'}>
                  {editingSource?.status || 'STOPPED'}
                </Tag>
              </Form.Item>
            </div>
          </div>
        </div>
      </Form>
    </AppModal>
  );
};

export default SourceForm;
