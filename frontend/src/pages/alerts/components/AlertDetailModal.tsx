import { getDateLocale } from '@/i18n/tr';
import { tr, trf } from '@/i18n/tr';
import React, { useEffect, useState } from 'react';
import { Image, Space, Tag, Typography } from 'antd';
import Button from '@/components/common/AppButton';
import {
  LeftOutlined,
  RightOutlined,
  PlayCircleOutlined,
  FileImageOutlined,
  ApartmentOutlined,
  ClockCircleOutlined,
  DashboardOutlined,
  NumberOutlined,
  BarChartOutlined,
  LinkOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import { Alert, Task, DetectionImage, WindowStats, getAlertTypeConfig } from '../types';
import { buildAlertVideoUrls } from '@/utils/media';
import { AppEmptyState, AppModal, StatusBadge } from '@/components/common';
import type { SemanticTone } from '@/components/common/AppButton';
import './AlertDetailModal.css';

const { Text } = Typography;

const getAlertDetailTheme = (alertType: string): {
  tone: SemanticTone;
  accent: string;
  accentSoft: string;
} => {
  const lower = String(alertType || '').toLowerCase();
  if (lower === 'error' || lower === 'critical') {
    return {
      tone: 'danger',
      accent: 'var(--app-danger)',
      accentSoft: 'var(--app-danger-soft)',
    };
  }
  if (lower === 'warning' || lower === 'phone_detection_2stage') {
    return {
      tone: 'warning',
      accent: 'var(--app-warning)',
      accentSoft: 'var(--app-warning-soft)',
    };
  }
  return {
    tone: 'info',
    accent: 'var(--app-info)',
    accentSoft: 'var(--app-info-soft)',
  };
};

interface AlertDetailModalProps {
  visible: boolean;
  alert: Alert | null;
  tasks: Task[];
  currentIndex: number;
  total: number;
  onClose: () => void;
  onNavigate: (direction: 'prev' | 'next') => void;
}

type MediaItem =
  | {
      key: string;
      label: string;
      type: 'image';
      src: string;
      previewTitle: string;
    }
  | {
      key: string;
      label: string;
      type: 'video';
      srcCandidates: string[];
      rawPath: string;
    };

const safeParseJson = <T,>(value: string | T | undefined, fallback: T): T => {
  if (typeof value === 'string') {
    if (!value.trim()) return fallback;
    try {
      return JSON.parse(value) as T;
    } catch {
      return fallback;
    }
  }

  return value ?? fallback;
};

const formatDateTime = (value?: string) => {
  if (!value) return '-';

  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;

  return date.toLocaleString(getDateLocale(), { hour12: false });
};

const formatClockTime = (value?: string) => {
  if (!value) return '-';

  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;

  return date.toLocaleTimeString(getDateLocale(), { hour12: false });
};

const VideoPreview: React.FC<{
  title: string;
  candidates: string[];
  rawPath: string;
  compact?: boolean;
}> = ({ title, candidates, rawPath, compact = false }) => {
  const [activeIndex, setActiveIndex] = useState(0);
  const [failed, setFailed] = useState(false);
  const candidateKey = candidates.join('|');

  useEffect(() => {
    setActiveIndex(0);
    setFailed(false);
  }, [rawPath, candidateKey]);

  const currentSrc = candidates[activeIndex] || '';
  const hasAlternative = activeIndex < candidates.length - 1;

  const handleError = () => {
    if (hasAlternative) {
      setActiveIndex(prev => prev + 1);
      return;
    }

    setFailed(true);
  };

  const handleRetry = () => {
    setActiveIndex(0);
    setFailed(false);
  };

  if (!currentSrc) {
    return (
      <div className={`alertDetail__videoState ${compact ? 'is-compact' : ''}`}>
        <AppEmptyState
          compact
          title={trf("__VAR0__暂不可用", [title])}
          description={tr("未生成可播放的视频地址。")}
        />
      </div>
    );
  }

  if (failed) {
    return (
      <div className={`alertDetail__videoState ${compact ? 'is-compact' : ''}`}>
        <AppEmptyState
          compact
          title={trf("__VAR0__无法播放", [title])}
          description={
            <div className="alertDetail__videoStateDesc">
              <span>{tr("文件已返回，但浏览器无法解码该编码。告警录像需要 H.264。")}</span>
              {rawPath ? <span className="alertDetail__videoFallbackPath">{rawPath}</span> : null}
            </div>
          }
          action={
            <Space size={8} wrap>
              <Button size="small" variant="outline" tone="info" icon={<ReloadOutlined />} onClick={handleRetry}>
                {tr("重试")}
              </Button>
              <Button size="small" variant="text" tone="info" icon={<LinkOutlined />} href={currentSrc} target="_blank">
                {tr("新窗口打开")}
              </Button>
            </Space>
          }
        />
      </div>
    );
  }

  return (
    <div className="alertDetail__videoShell">
      <video controls preload="metadata" src={currentSrc} onError={handleError} />
      <div className="alertDetail__videoMeta">
        <span>{hasAlternative ? trf("正在尝试地址 __VAR0__/__VAR1__", [activeIndex + 1, candidates.length]) : tr("视频地址已就绪")}</span>
        <a href={currentSrc} target="_blank" rel="noreferrer">
          {tr("打开原视频")}
        </a>
      </div>
    </div>
  );
};

const AlertDetailModal: React.FC<AlertDetailModalProps> = ({
  visible,
  alert,
  tasks,
  currentIndex,
  total,
  onClose,
  onNavigate,
}) => {
  useEffect(() => {
    if (!visible) return undefined;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (document.querySelector('.ant-image-preview-wrap')) return;
      const target = event.target as HTMLElement | null;
      if (target) {
        if (target.isContentEditable) return;
        if (
          target.closest(
            'input, textarea, select, video, audio, button, a, [contenteditable="true"], [role="slider"]',
          )
        ) {
          return;
        }
      }
      if (event.key === 'ArrowLeft' && currentIndex > 0) {
        event.preventDefault();
        onNavigate('prev');
      } else if (event.key === 'ArrowRight' && currentIndex < total - 1) {
        event.preventDefault();
        onNavigate('next');
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [visible, currentIndex, total, onNavigate]);

  if (!alert) return null;

  const task = tasks.find(t => t.id === alert.task_id);
  const taskName = task?.name || trf("任务 #__VAR0__", [alert.task_id]);
  const alertTypeConfig = getAlertTypeConfig(alert.alert_type);
  const alertTheme = getAlertDetailTheme(alert.alert_type);
  const windowStats = safeParseJson<Partial<WindowStats> & {
    reid_summary?: {
      backend?: string;
      reid_status?: string;
      degraded_reason?: string | null;
      model_contract?: string | null;
      reactivated_count?: number;
      recovered_count?: number;
      track_ids?: number[];
    };
    tracking_summary?: Array<{
      node_id: string;
      node_name: string;
      backend?: string;
      unique_track_ids?: number;
      appearance_matches?: number;
      motion_matches?: number;
      occlusion_recoveries?: number;
      reactivations?: number;
      rejected_overlaps?: number;
      degraded_frames?: number;
      degraded_ratio?: number;
      avg_reid_inference_ms?: number | null;
    }>;
  }>(alert.window_stats, {});
  const detectionImages = safeParseJson<DetectionImage[]>(alert.detection_images, []);
  const hasWindowStats =
    typeof windowStats.detection_count === 'number'
    || typeof windowStats.total_count === 'number'
    || typeof windowStats.max_consecutive === 'number';
  const reidSummary = windowStats.reid_summary;
  const trackingSummaryList = Array.isArray(windowStats.tracking_summary) ? windowStats.tracking_summary : [];

  const computedRatio = typeof windowStats.detection_ratio === 'number'
    ? windowStats.detection_ratio * 100
    : ((windowStats.detection_count || 0) / Math.max(windowStats.total_count || 1, 1)) * 100;
  const ratioPercent = Number.isFinite(computedRatio) ? Math.min(100, Math.max(0, computedRatio)) : 0;

  const mediaItems: MediaItem[] = [];

  if (alert.alert_image_url || alert.alert_image) {
    mediaItems.push({
      key: 'alert-image',
      label: tr("告警截图"),
      type: 'image',
      src: alert.alert_image_url || `/api/image/frames/${alert.alert_image}`,
      previewTitle: tr("告警截图"),
    });
  }

  if (alert.alert_video_url || alert.alert_video) {
    mediaItems.push({
      key: 'alert-video',
      label: tr("告警视频"),
      type: 'video',
      srcCandidates: alert.alert_video_url ? [alert.alert_video_url] : buildAlertVideoUrls(alert.alert_video),
      rawPath: alert.alert_video,
    });
  }

  if (alert.alert_image_ori_url || alert.alert_image_ori) {
    mediaItems.push({
      key: 'origin-image',
      label: tr("原始画面"),
      type: 'image',
      src: alert.alert_image_ori_url || `/api/image/frames/${alert.alert_image_ori}`,
      previewTitle: tr("原始画面"),
    });
  }

  const [primaryMedia, ...secondaryMedia] = mediaItems;

  const metaItems = [
    {
      label: tr("告警时间"),
      value: formatDateTime(alert.alert_time),
      icon: <ClockCircleOutlined />,
    },
    {
      label: tr("检测帧数"),
      value: trf("__VAR0__ 帧", [alert.detection_count]),
      icon: <DashboardOutlined />,
    },
    {
      label: tr("记录编号"),
      value: `#${alert.id}`,
      icon: <NumberOutlined />,
    },
  ];

  const techItems = [
    trf("任务 #__VAR0__", [alert.task_id]),
    trf("类型编码 __VAR0__", [alert.alert_type]),
    alert.workflow_id ? trf("工作流 #__VAR0__", [alert.workflow_id]) : null,
  ].filter(Boolean) as string[];

  return (
    <AppModal
      open={visible}
      onCancel={onClose}
      footer={null}
      kind="detail"
      size="xl"
      bodyMode="scroll"
      className="alertDetailModal"
      title={
        <div className="alertDetailModal__toolbar">
          <div className="alertDetailModal__toolbarTitle">
            <div className="alertDetailModal__titleGroup">
              <span className="alertDetailModal__titleEyebrow">{tr("告警详情")}</span>
              <span className="alertDetailModal__titleMain">{taskName}</span>
            </div>
            <span className="alertDetailModal__position">
              {currentIndex + 1} / {total}
            </span>
          </div>
          <Space className="alertDetailModal__toolbarActions" size="small">
            <Button
              size="small"
              icon={<LeftOutlined />}
              onClick={() => onNavigate('prev')}
              disabled={currentIndex === 0}
            >
              {tr("上一条")}
            </Button>
            <Button
              size="small"
              icon={<RightOutlined />}
              onClick={() => onNavigate('next')}
              disabled={currentIndex === total - 1}
            >
              {tr("下一条")}
            </Button>
          </Space>
        </div>
      }
    >
      <div
        className="alertDetail"
        style={{
          ['--alert-accent' as string]: alertTheme.accent,
          ['--alert-accent-soft' as string]: alertTheme.accentSoft,
        }}
      >
        <section className="alertDetail__header">
          <div className="alertDetail__headerMain">
            <div className="alertDetail__headerTags">
              <StatusBadge
                status="ALERT_TYPE"
                tone={alertTheme.tone}
                size="small"
                showIcon={false}
                text={alertTypeConfig.label}
              />
              {alert.workflow_id && (
                <Tag icon={<ApartmentOutlined />} className="alertDetail__workflowTag">
                  {alert.workflow_name || trf("流程编排 #__VAR0__", [alert.workflow_id])}
                </Tag>
              )}
            </div>
            <p className="alertDetail__headerMessage">
              {alert.alert_message || tr("暂无告警说明")}
            </p>
          </div>

          <div className="alertDetail__headerMeta">
            {metaItems.map(item => (
              <div key={item.label} className="alertDetail__metaRow">
                <span className="alertDetail__metaIcon">{item.icon}</span>
                <span className="alertDetail__metaLabel">{item.label}</span>
                <span className="alertDetail__metaValue">{item.value}</span>
              </div>
            ))}
          </div>
        </section>

        {alert.review && <section className="alertDetail__panel" style={{ padding: 20 }}>
          <div className="alertDetail__panelHeader">
            <div className="alertDetail__panelTitle"><ClockCircleOutlined /><span>{tr("定时复核")}</span></div>
          </div>
          <p>{tr("结论")}: {{pending: tr('等待复核'), running: tr('复核中'), cleared: tr('已解除'), present: tr('问题仍存在'), failed: tr('无法判断')}[alert.review.status]}</p>
          <p>{tr("计划时间")}: {formatDateTime(alert.review.due_at)}　{tr("实际开始")}: {formatDateTime(alert.review.started_at || undefined)}</p>
          <p>{tr("完成时间")}: {formatDateTime(alert.review.completed_at || undefined)}
            {alert.review.started_at && `　${tr("排队延迟")}: ${Math.max(0, Math.round((new Date(alert.review.started_at).getTime() - new Date(alert.review.due_at).getTime()) / 1000))} ${tr("秒")}`}
          </p>
          <p>{tr("有效样本")}: {alert.review.sample_count}　{tr("末次目标数")}: {safeParseJson<{detection_count?: number}>(alert.review.detection_summary || undefined, {}).detection_count ?? '-'}　{alert.review.error || ''}</p>
          <Space wrap>
            {alert.review.image_url && <Image width={240} src={alert.review.image_url} alt={tr("复核标注图")} />}
            {alert.review.image_ori_url && <Image width={240} src={alert.review.image_ori_url} alt={tr("复核原图")} />}
          </Space>
        </section>}

        {primaryMedia && (
          <section className="alertDetail__panel">
            <div className="alertDetail__panelHeader">
              <div className="alertDetail__panelTitle">
                <PlayCircleOutlined />
                <span>{tr("现场画面")}</span>
              </div>
              <Text type="secondary">{tr("告警截图、录像与原始画面")}</Text>
            </div>

            <div className="alertDetail__mediaLayout">
              <div className="alertDetail__mediaStage">
                <div className="alertDetail__mediaStageLabel">{primaryMedia.label}</div>
                <div className="alertDetail__mediaStageBody">
                  {primaryMedia.type === 'image' ? (
                    <Image
                      src={primaryMedia.src}
                      alt={primaryMedia.label}
                      preview={{ title: primaryMedia.previewTitle }}
                    />
                  ) : (
                    <VideoPreview
                      title={primaryMedia.label}
                      candidates={primaryMedia.srcCandidates}
                      rawPath={primaryMedia.rawPath}
                    />
                  )}
                </div>
              </div>

              {secondaryMedia.length > 0 && (
                <div className="alertDetail__mediaRail">
                  {secondaryMedia.map(item => (
                    <div key={item.key} className="alertDetail__mediaCard">
                      <div className="alertDetail__mediaCardLabel">{item.label}</div>
                      <div className="alertDetail__mediaCardBody">
                        {item.type === 'image' ? (
                          <Image
                            src={item.src}
                            alt={item.label}
                            preview={{ title: item.previewTitle }}
                          />
                        ) : (
                          <VideoPreview
                            title={item.label}
                            candidates={item.srcCandidates}
                            rawPath={item.rawPath}
                            compact
                          />
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>
        )}

        {hasWindowStats && (
          <section className="alertDetail__panel">
            <div className="alertDetail__panelHeader">
              <div className="alertDetail__panelTitle">
                <BarChartOutlined />
                <span>{tr("窗口统计")}</span>
              </div>
              <Text type="secondary">{tr("时间窗口内的命中率与连续命中，辅助判断告警稳定性")}</Text>
            </div>

            <div className="alertDetail__statsGrid">
              <div className="alertDetail__statCard">
                <span className="alertDetail__statLabel">{tr("检测帧数")}</span>
                <strong className="alertDetail__statValue">
                  {windowStats.detection_count || 0}
                  <small> / {windowStats.total_count || 0}</small>
                </strong>
              </div>
              <div className="alertDetail__statCard">
                <span className="alertDetail__statLabel">{tr("检测比例")}</span>
                <strong className="alertDetail__statValue">{ratioPercent.toFixed(1)}%</strong>
              </div>
              <div className="alertDetail__statCard">
                <span className="alertDetail__statLabel">{tr("最大连续命中")}</span>
                <strong className="alertDetail__statValue">{windowStats.max_consecutive || 0}</strong>
              </div>
            </div>
          </section>
        )}

        {(reidSummary || trackingSummaryList.length > 0) && (
          <section className="alertDetail__panel">
            <div className="alertDetail__panelHeader">
              <div className="alertDetail__panelTitle">
                <BarChartOutlined />
                <span>{tr("追踪与 ReID 状态")}</span>
              </div>
              <Text type="secondary">{tr("记录告警或测试期间的外观重识别、重激活与降级遥测")}</Text>
            </div>

            {reidSummary && (
              <div style={{ marginBottom: trackingSummaryList.length > 0 ? 12 : 0 }}>
                <Space wrap size={6} style={{ marginBottom: 10 }}>
                  <Tag color="cyan">{reidSummary.backend || 'botsort_reid'}</Tag>
                  <Tag
                    color={
                      reidSummary.reid_status === 'degraded'
                        ? 'warning'
                        : reidSummary.reid_status === 'reactivated' || reidSummary.reid_status === 'recovered'
                          ? 'success'
                          : 'processing'
                    }
                  >
                    {reidSummary.reid_status === 'degraded'
                      ? tr("ReID 已降级")
                      : reidSummary.reid_status === 'reactivated'
                        ? tr("含离场重激活")
                        : reidSummary.reid_status === 'recovered'
                          ? tr("含遮挡恢复")
                          : tr("ReID 正常")}
                  </Tag>
                  {reidSummary.model_contract && <Tag>{reidSummary.model_contract}</Tag>}
                  {reidSummary.degraded_reason && (
                    <Tag color="warning">{trf("原因：__VAR0__", [reidSummary.degraded_reason])}</Tag>
                  )}
                </Space>
                <div className="alertDetail__statsGrid">
                  <div className="alertDetail__statCard">
                    <span className="alertDetail__statLabel">{tr("离场重激活")}</span>
                    <strong className="alertDetail__statValue">{reidSummary.reactivated_count || 0}</strong>
                  </div>
                  <div className="alertDetail__statCard">
                    <span className="alertDetail__statLabel">{tr("遮挡恢复")}</span>
                    <strong className="alertDetail__statValue">{reidSummary.recovered_count || 0}</strong>
                  </div>
                  <div className="alertDetail__statCard">
                    <span className="alertDetail__statLabel">{tr("涉及轨迹 ID")}</span>
                    <strong className="alertDetail__statValue">
                      {reidSummary.track_ids?.length ? reidSummary.track_ids.map((id) => `#${id}`).join(', ') : '-'}
                    </strong>
                  </div>
                </div>
              </div>
            )}

            {trackingSummaryList.map((item) => (
              <div key={item.node_id} style={{ marginTop: 8 }}>
                <Space wrap size={6} style={{ marginBottom: 8 }}>
                  <strong>{item.node_name}</strong>
                  {item.backend && <Tag color={item.backend === 'botsort_reid' ? 'cyan' : 'default'}>{item.backend}</Tag>}
                  {(item.degraded_frames || 0) > 0 && (
                    <Tag color="warning">
                      {trf("降级 __VAR0__% (__VAR1__ 帧)", [Math.round((item.degraded_ratio || 0) * 100), item.degraded_frames || 0])}
                    </Tag>
                  )}
                </Space>
                <div className="alertDetail__statsGrid">
                  <div className="alertDetail__statCard">
                    <span className="alertDetail__statLabel">{tr("唯一轨迹")}</span>
                    <strong className="alertDetail__statValue">{item.unique_track_ids || 0}</strong>
                  </div>
                  <div className="alertDetail__statCard">
                    <span className="alertDetail__statLabel">{tr("外观 / 运动匹配")}</span>
                    <strong className="alertDetail__statValue">
                      {item.appearance_matches || 0} / {item.motion_matches || 0}
                    </strong>
                  </div>
                  <div className="alertDetail__statCard">
                    <span className="alertDetail__statLabel">{tr("恢复 / 重激活 / 拒识")}</span>
                    <strong className="alertDetail__statValue">
                      {item.occlusion_recoveries || 0} / {item.reactivations || 0} / {item.rejected_overlaps || 0}
                    </strong>
                  </div>
                </div>
              </div>
            ))}
          </section>
        )}

        {detectionImages.length > 0 && (
          <section className="alertDetail__panel">
            <div className="alertDetail__panelHeader">
              <div className="alertDetail__panelTitle">
                <FileImageOutlined />
                <span>{tr("检测序列")}</span>
              </div>
              <Text type="secondary">{tr("按触发顺序查看时间窗口中的关键帧")}</Text>
            </div>

            <div className="alertDetail__sequenceGrid">
              {detectionImages.map((img, index) => (
                <div key={`${img.image_path}-${index}`} className="alertDetail__sequenceCard">
                  <div className="alertDetail__sequenceThumb">
                    <Image
                      src={img.image_url || `/api/image/frames/${img.image_path}`}
                      alt={trf("检测 __VAR0__", [index + 1])}
                      preview={{
                        title: trf("第 __VAR0__ 次检测", [index + 1]),
                      }}
                    />
                  </div>
                  <div className="alertDetail__sequenceMeta">
                    <span className="alertDetail__sequenceIndex">{tr("第")} {index + 1} {tr("次")}</span>
                    <span className="alertDetail__sequenceTime">
                      {formatClockTime(img.detection_time)}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        <footer className="alertDetail__footer">{techItems.join(' · ')}</footer>
      </div>
    </AppModal>
  );
};

export default AlertDetailModal;
