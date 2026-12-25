import { tr } from '@/i18n/tr';
import React, { useState, useEffect, useRef } from 'react';
import { Spin, Tooltip } from 'antd';
import { ReloadOutlined, CameraOutlined } from '@ant-design/icons';
import { AppButton, AppEmptyState, AppModal, StatusBadge } from '@/components/common';
import './DetectionFrameModal.css';

export interface DetectionFrameModalProps {
  open: boolean;
  sourceCode?: string;
  name?: string;
  onClose: () => void;
}

const AUTO_REFRESH_MS = 4000;

const DetectionFrameModal: React.FC<DetectionFrameModalProps> = ({ open, sourceCode, name, onClose }) => {
  const [refreshKey, setRefreshKey] = useState(0);
  const [phase, setPhase] = useState<'loading' | 'detection' | 'fallback' | 'error'>('loading');
  const triedFallbackRef = useRef(false);

  const primarySrc = sourceCode
    ? `/api/image/detection_snapshots/${sourceCode}.jpg?t=${refreshKey}`
    : '';
  const fallbackSrc = sourceCode
    ? `/api/image/snapshots/${sourceCode}.jpg?t=${refreshKey}`
    : '';

  const refresh = () => {
    triedFallbackRef.current = false;
    setPhase('loading');
    setRefreshKey((k) => k + 1);
  };

  useEffect(() => {
    if (open) {
      refresh();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, sourceCode]);

  useEffect(() => {
    if (!open) return;
    const timer = setInterval(() => {
      triedFallbackRef.current = false;
      setRefreshKey((k) => k + 1);
      setPhase('loading');
    }, AUTO_REFRESH_MS);
    return () => clearInterval(timer);
  }, [open]);

  const handlePrimaryError = () => {
    if (!triedFallbackRef.current) {
      triedFallbackRef.current = true;
      setPhase('fallback');
    } else {
      setPhase('error');
    }
  };

  const src = phase === 'fallback' ? fallbackSrc : primarySrc;

  return (
    <AppModal
      open={open}
      onCancel={onClose}
      footer={null}
      kind="media"
      size="xl"
      centered
      width="min(1200px, calc(100vw - 40px))"
      className="detection-frame-modal"
      title={
        <span className="df-title">
          <CameraOutlined />
          <span>{tr("最新检测帧")}{name ? ` · ${name}` : ''}</span>
        </span>
      }
      description={tr("每 4 秒自动刷新检测快照，无检测结果时自动回退至原始画面")}
    >
      <div className="df-container">
        <div className="df-toolbar">
          <div className="df-info">
            {phase === 'detection' && (
              <StatusBadge status="RUNNING" tone="success" size="small" text={tr("检测帧")} />
            )}
            {phase === 'fallback' && (
              <StatusBadge status="DRAINING" tone="warning" size="small" text={tr("暂无检测 · 显示原始画面")} />
            )}
            {phase === 'loading' && (
              <StatusBadge status="STARTING" tone="info" size="small" text={tr("加载中…")} />
            )}
            {phase === 'error' && (
              <StatusBadge status="ERROR" tone="danger" size="small" text={tr("画面不可用")} />
            )}
          </div>
          <Tooltip title={tr("立即刷新")}>
            <AppButton
              size="small"
              variant="outline"
              tone="info"
              icon={<ReloadOutlined />}
              onClick={refresh}
              className="df-refresh-btn"
            >
              {tr("刷新")}
            </AppButton>
          </Tooltip>
        </div>

        <div className={`df-image-wrapper ${phase === 'error' ? 'df-image-wrapper--empty' : ''}`}>
          {phase === 'error' ? (
            <AppEmptyState
              compact
              title={tr("无法加载画面")}
              description={tr("请确认视频源在线且检测任务已生成快照")}
              action={
                <AppButton
                  size="small"
                  variant="outline"
                  tone="info"
                  icon={<ReloadOutlined />}
                  onClick={refresh}
                >
                  {tr("重试")}
                </AppButton>
              }
            />
          ) : (
            <img
              key={src}
              src={src}
              alt={tr("最新检测帧")}
              className={`df-image ${phase === 'loading' ? 'loading' : ''}`}
              style={{ display: phase === 'loading' ? 'none' : 'block' }}
              onLoad={() => {
                if (phase !== 'fallback') setPhase('detection');
                else setPhase('fallback');
              }}
              onError={phase === 'fallback' ? () => setPhase('error') : handlePrimaryError}
            />
          )}
          {phase === 'loading' && (
            <div className="df-loading">
              <Spin size="large" tip={tr("加载中...")}>
                <div className="df-loading__placeholder" />
              </Spin>
            </div>
          )}
        </div>
      </div>
    </AppModal>
  );
};

export default DetectionFrameModal;
