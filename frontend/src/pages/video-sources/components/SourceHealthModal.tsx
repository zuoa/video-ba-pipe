import { getDateLocale } from '@/i18n/tr';
import { tr, trf } from '@/i18n/tr';
import React from 'react';
import { Descriptions, Space } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import AppModal from '@/components/common/AppModal';
import Button from '@/components/common/AppButton';
import { StatusBadge } from '@/components/common';
import type { SemanticTone } from '@/components/common/AppButton';

// 与后端 NO_FRAME_WARNING_THRESHOLD / NO_FRAME_CRITICAL_THRESHOLD 对齐（app/config.py）
const NO_FRAME_WARNING = 15;
const NO_FRAME_CRITICAL = 30;

export interface SourceHealthDetail {
  source_id?: number;
  name?: string;
  status?: string;
  enabled?: boolean;
  last_write_time?: number | null;
  time_since_last_frame?: number | null;
  consecutive_errors?: number;
  frame_count?: number;
  is_healthy?: boolean | null;
  health_state?: string;
  error?: string | null;
  probed_at?: number;
  _name?: string;
}

interface SourceHealthModalProps {
  open: boolean;
  detail: SourceHealthDetail | null;
  onClose: () => void;
  onRetry: () => void;
  retrying: boolean;
}

function frameColor(t: number | null | undefined): string {
  if (typeof t !== 'number') return 'inherit';
  if (t > NO_FRAME_CRITICAL) return 'var(--app-danger)';
  if (t > NO_FRAME_WARNING) return 'var(--app-warning)';
  return 'var(--app-success)';
}

function healthBadge(detail: SourceHealthDetail): {
  tone: SemanticTone | 'muted';
  text: string;
} {
  if (detail.is_healthy === true) return { tone: 'success', text: tr("健康") };
  if (detail.is_healthy === false) return { tone: 'danger', text: tr("异常") };
  if (detail.health_state === 'pending') return { tone: 'info', text: tr("启动中") };
  if (detail.health_state === 'inactive') return { tone: 'muted', text: tr("未运行") };
  return { tone: 'muted', text: tr("暂无数据") };
}

const SourceHealthModal: React.FC<SourceHealthModalProps> = ({
  open,
  detail,
  onClose,
  onRetry,
  retrying,
}) => {
  const t = detail?.time_since_last_frame;
  const color = frameColor(t);
  const health = detail ? healthBadge(detail) : null;

  return (
    <AppModal
      kind="detail"
      size="sm"
      title={tr("实时状态探测")}
      description={detail?._name || detail?.name}
      open={open}
      onCancel={onClose}
      footer={(
        <Space>
          <Button onClick={onClose}>{tr("关闭")}</Button>
          <Button
            type="primary"
            icon={<ReloadOutlined />}
            loading={retrying}
            onClick={onRetry}
          >
            {tr("重新探测")}
          </Button>
        </Space>
      )}
      maskClosable
    >
      {detail && (
        <Descriptions column={2} size="small" bordered colon={false}>
          <Descriptions.Item label={tr("综合健康")}>
            <StatusBadge
              tone={health?.tone}
              text={health?.text}
            />
          </Descriptions.Item>
          <Descriptions.Item label={tr("运行状态")}>
            <StatusBadge status={detail.status || 'UNKNOWN'} />
          </Descriptions.Item>
          <Descriptions.Item label={tr("距上一帧")} span={2}>
            <span style={{ color, fontWeight: 600 }}>
              {typeof t === 'number' ? trf("__VAR0__ 秒", [t.toFixed(1)]) : '—'}
            </span>
            <span style={{ color: 'var(--app-text-muted)', marginLeft: 8, fontSize: 12 }}>
              {trf("（>__VAR0__s 预警，>__VAR1__s 危险）", [NO_FRAME_WARNING, NO_FRAME_CRITICAL])}
            </span>
          </Descriptions.Item>
          <Descriptions.Item label={tr("累计帧数")}>
            {detail.frame_count ?? '—'}
          </Descriptions.Item>
          <Descriptions.Item label={tr("连续错误")}>
            {detail.consecutive_errors ?? '—'}
          </Descriptions.Item>
          <Descriptions.Item label={tr("启用")} span={2}>
            {detail.enabled ? tr("启用") : tr("禁用")}
          </Descriptions.Item>
          {detail.probed_at && (
            <Descriptions.Item label={tr("探测时间")} span={2}>
              {new Date(detail.probed_at * 1000).toLocaleString(getDateLocale())}
            </Descriptions.Item>
          )}
          {detail.error && (
            <Descriptions.Item label={tr("异常信息")} span={2}>
              <span style={{ color: 'var(--app-danger)' }}>{detail.error}</span>
            </Descriptions.Item>
          )}
        </Descriptions>
      )}
    </AppModal>
  );
};

export default SourceHealthModal;
