import { tr, trf } from '@/i18n/tr';
import React from 'react';
import { Table, Space, Tag, Tooltip } from 'antd';
import Button from '@/components/common/AppButton';
import {
  EditOutlined,
  DeleteOutlined,
  CameraOutlined,
  VideoCameraOutlined,
  ReloadOutlined,
  PlayCircleOutlined,
  BellOutlined,
  PlusOutlined,
} from '@ant-design/icons';
import { AppEmptyState, StatusBadge, SwitchBadge } from '@/components/common';
import './SourceTable.css';

export interface SourceTableProps {
  sources: any[];
  totalCount: number;
  hasActiveFilters: boolean;
  onClearFilters: () => void;
  onCreate: () => void;
  loading: boolean;
  onEdit: (source: any) => void;
  onDelete: (id: number) => void;
  onPreview: (source: any) => void;
  onLivePreview: (source: any) => void;
  webrtcEnabled: boolean;
  onRefreshStatus: (source: any) => void;
  refreshingId: number | null;
  onStartNow: (source: any) => void;
  startingId: number | null;
  onToggleEnabled: (source: any, nextEnabled: boolean) => void;
  togglingId: number | null;
  onViewAlerts: (source: any) => void;
}

const getSourceTypeMeta = (typeKey: string): { label: string; color: string } => {
  switch (typeKey) {
    case 'rtsp':
      return { label: 'RTSP', color: 'blue' };
    case 'v4l2':
      return { label: tr("本地设备"), color: 'purple' };
    case 'http_flv':
      return { label: 'HTTP-FLV', color: 'geekblue' };
    case 'hls':
      return { label: 'HLS', color: 'cyan' };
    case 'file':
      return { label: tr("本地文件"), color: 'default' };
    default:
      return { label: typeKey.toUpperCase(), color: 'default' };
  }
};

const SourceTable: React.FC<SourceTableProps> = ({
  sources,
  totalCount,
  hasActiveFilters,
  onClearFilters,
  onCreate,
  loading,
  onEdit,
  onDelete,
  onPreview,
  onLivePreview,
  webrtcEnabled,
  onRefreshStatus,
  refreshingId,
  onStartNow,
  startingId,
  onToggleEnabled,
  togglingId,
  onViewAlerts,
}) => {
  const columns = [
    {
      title: 'ID',
      dataIndex: 'id',
      key: 'id',
      width: 68,
      render: (id: number) => (
        <span className="id-badge">{id}</span>
      ),
    },
    {
      title: tr("视频通道"),
      dataIndex: 'name',
      key: 'name',
      width: 340,
      render: (name: string, record: any) => {
        const typeKey = String(record.source_type || 'rtsp').toLowerCase();
        const typeMeta = getSourceTypeMeta(typeKey);
        const resolution = record.source_decode_width && record.source_decode_height
          ? `${record.source_decode_width}×${record.source_decode_height}`
          : '';
        const fpsLabel = record.source_fps ? `${record.source_fps} FPS` : '';
        const techMeta = [record.source_code, resolution, fpsLabel].filter(Boolean).join(' · ');

        return (
          <div className="name-cell">
            <div className="name-icon" aria-hidden="true">
              <VideoCameraOutlined />
            </div>
            <div className="name-content">
              <div className="name-text-row">
                <Tooltip title={name} mouseEnterDelay={0.5}>
                  <span className="name-text">{name || tr("未命名")}</span>
                </Tooltip>
                <Tag color={typeMeta.color} className="source-type-tag">
                  {typeMeta.label}
                </Tag>
                {record.license_runtime_allowed === false ? (
                  <Tooltip title={tr("该视频源超出当前授权运行范围，配置会保留但不会启动分析")}>
                    <Tag color="default">{tr("未获运行授权")}</Tag>
                  </Tooltip>
                ) : null}
              </div>
              <Tooltip title={techMeta || record.buffer_name} mouseEnterDelay={0.5}>
                <div className="name-code">{techMeta || record.buffer_name}</div>
              </Tooltip>
            </div>
          </div>
        );
      },
    },
    {
      title: tr("运行状态"),
      dataIndex: 'status',
      key: 'status',
      width: 158,
      render: (status: string, record: any) => (
        <Space size={6}>
          <StatusBadge status={status} size="small" />
          <Tooltip title={tr("重新探测状态")}>
            <Button
              variant="text"
              tone="info"
              iconOnly
              size="small"
              icon={<ReloadOutlined />}
              loading={refreshingId === record.id}
              aria-label={trf("探测 __VAR0__ 状态", [record.name || `#${record.id}`])}
              onClick={() => onRefreshStatus(record)}
            />
          </Tooltip>
        </Space>
      ),
    },
    {
      title: tr("启用"),
      dataIndex: 'enabled',
      key: 'enabled',
      width: 120,
      render: (enabled: boolean, record: any) => (
        <SwitchBadge
          checked={Boolean(enabled)}
          onChange={(nextChecked) => onToggleEnabled(record, nextChecked)}
          loading={togglingId === record.id}
          checkedText={tr("启用")}
          uncheckedText={tr("禁用")}
          size="small"
          ariaLabel={trf("切换 __VAR0__ 启用状态", [record.name || `#${record.id}`])}
        />
      ),
    },
    {
      title: tr("画面预览"),
      key: 'preview',
      width: 210,
      render: (_: any, record: any) => {
        const typeKey = String(record.source_type || 'rtsp').toLowerCase();
        const isV4l2 = typeKey === 'v4l2' || record.webrtc_preview_supported === false;
        const canLivePreview = webrtcEnabled && !isV4l2;
        const isStreamActive = String(record.status || '').toUpperCase() === 'RUNNING';
        return (
          <Space size={6} wrap>
            <Tooltip
              title={
                isV4l2
                  ? tr("本地直连设备不支持 WebRTC 实时预览，请使用「最新检测帧」")
                  : !webrtcEnabled
                    ? tr("未启用 WebRTC 实时预览，请在系统配置中开启 MediaMTX")
                    : tr("WebRTC 实时画面（按需拉流）")
              }
            >
              <Button
                size="small"
                variant="outline"
                tone={canLivePreview && isStreamActive ? 'success' : 'neutral'}
                icon={<VideoCameraOutlined />}
                onClick={() => onLivePreview(record)}
                disabled={!canLivePreview}
                className="live-preview-btn"
              >
                <span>{tr("实时预览")}</span>
                {canLivePreview && isStreamActive ? (
                  <span className="live-signal-dot" aria-hidden="true" />
                ) : null}
              </Button>
            </Tooltip>
            <Tooltip title={tr("查看最新算法检测帧")}>
              <Button
                size="small"
                variant="text"
                tone="info"
                icon={<CameraOutlined />}
                onClick={() => onPreview(record)}
              >
                {tr("检测帧")}
              </Button>
            </Tooltip>
          </Space>
        );
      },
    },
    {
      title: tr("操作"),
      key: 'action',
      width: 260,
      render: (_: any, record: any) => {
        const normalizedStatus = String(record.status || '').toUpperCase();
        const canStartNow = Boolean(
          record.enabled
          && record.license_runtime_allowed !== false
          && normalizedStatus !== 'STARTING'
          && normalizedStatus !== 'RUNNING',
        );

        return (
          <Space size={6} wrap>
            {canStartNow ? (
              <Tooltip title={tr("优先处理该视频源，不等待普通启动队列")}>
                <Button
                  size="small"
                  variant="outline"
                  tone="success"
                  icon={<PlayCircleOutlined />}
                  onClick={() => onStartNow(record)}
                  loading={startingId === record.id}
                >
                  {tr("立即启动")}
                </Button>
              </Tooltip>
            ) : null}
            <Button
              size="small"
              variant="text"
              tone="info"
              icon={<EditOutlined />}
              onClick={() => onEdit(record)}
            >
              {tr("编辑")}
            </Button>
            <Tooltip title={tr("查看该通道告警记录")}>
              <Button
                size="small"
                variant="text"
                tone="neutral"
                iconOnly
                icon={<BellOutlined />}
                aria-label={trf("查看 __VAR0__ 告警记录", [record.name || `#${record.id}`])}
                onClick={() => onViewAlerts(record)}
              />
            </Tooltip>
            <Button
              size="small"
              variant="text"
              tone="danger"
              icon={<DeleteOutlined />}
              onClick={() => onDelete(record.id)}
            >
              {tr("删除")}
            </Button>
          </Space>
        );
      },
    },
  ];

  return (
    <div className="source-table-wrapper">
      <Table
        dataSource={sources}
        columns={columns}
        rowKey="id"
        loading={loading}
        scroll={{ x: 1080 }}
        pagination={
          sources.length > 10
            ? {
                pageSize: 10,
                showSizeChanger: true,
                showQuickJumper: true,
                showTotal: (total) => trf("共 __VAR0__ 条", [total]),
              }
            : false
        }
        locale={{
          emptyText: (
            <AppEmptyState
              compact
              title={
                hasActiveFilters
                  ? tr("没有符合条件的视频源")
                  : tr("暂无视频源")
              }
              description={
                hasActiveFilters
                  ? tr("请调整搜索关键词或状态筛选条件。")
                  : totalCount === 0
                    ? tr("添加 RTSP、本地采集设备或 ONVIF 摄像头后即可开始分析。")
                    : tr("当前列表为空。")
              }
              action={
                hasActiveFilters ? (
                  <Button onClick={onClearFilters}>{tr("清空筛选")}</Button>
                ) : (
                  <Button variant="solid" icon={<PlusOutlined />} onClick={onCreate}>
                    {tr("添加视频源")}
                  </Button>
                )
              }
            />
          ),
        }}
        className="source-table"
      />
    </div>
  );
};

export default SourceTable;
