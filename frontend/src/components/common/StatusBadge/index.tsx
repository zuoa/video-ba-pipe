import { tr } from '@/i18n/tr';
import React from 'react';
import type { SemanticTone } from '../AppButton';
import './index.css';

const getStatusLabels = (): Record<string, string> => ({
  STARTING: tr("启动中"),
  RUNNING: tr("检测中"),
  DRAINING: tr("排空中"),
  STOPPED: tr("等待中"),
  ERROR: tr("异常"),
  ACTIVE: tr("运行中"),
  INACTIVE: tr("已停用"),
  ENABLED: tr("已启用"),
  DISABLED: tr("已禁用"),
});

const ANIMATED_STATUSES = new Set(['STARTING', 'RUNNING', 'DRAINING', 'ERROR']);
const STATUS_TONES: Record<string, SemanticTone | 'muted'> = {
  RUNNING: 'success',
  STARTING: 'info',
  DRAINING: 'warning',
  STOPPED: 'muted',
  ERROR: 'danger',
  ACTIVE: 'success',
  INACTIVE: 'muted',
  ENABLED: 'success',
  DISABLED: 'muted',
};

export interface StatusBadgeProps {
  status?: string;
  text?: string;
  size?: 'small' | 'default' | 'large';
  tone?: SemanticTone | 'muted';
  showIcon?: boolean;
}

const StatusBadge: React.FC<StatusBadgeProps> = ({
  status,
  text,
  size = 'default',
  tone,
  showIcon = true,
}) => {
  // status 在「仅用 tone+text」的场景（如健康汇总）可能不传，这里兜底，避免 toLowerCase 抛错导致整页白屏
  const safeStatus = String(status || 'unknown').toUpperCase();
  const statusLabels = getStatusLabels();
  const displayText = text || statusLabels[safeStatus] || status || '';
  const resolvedTone = tone ?? STATUS_TONES[safeStatus] ?? 'muted';

  return (
    <span
      className={`status-badge status-badge-${size} status-badge--${resolvedTone} status-badge-${safeStatus.toLowerCase()} ${ANIMATED_STATUSES.has(safeStatus) ? 'status-animated' : ''}`}
    >
      {showIcon ? <span className="status-icon" aria-hidden="true" /> : null}
      {displayText}
    </span>
  );
};

export default StatusBadge;
