import { getDateLocale, tr, trf } from '@/i18n/tr';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Input, Select, Space, Spin, Switch, Tooltip, message } from 'antd';
import {
  CopyOutlined,
  DeleteOutlined,
  DownloadOutlined,
  PauseCircleOutlined,
  ReloadOutlined,
  WarningOutlined,
} from '@ant-design/icons';
import {
  AppButton,
  AppEmptyState,
  AppModal,
  StatusBadge,
  useAppConfirm,
} from '@/components/common';
import {
  clearWorkflowDebugLogs,
  downloadWorkflowDebugLogs,
  getWorkflowDebugLogs,
  stopWorkflowDebug,
  type WorkflowDebugLogEntry,
  type WorkflowDebugLogsResponse,
  type WorkflowDebugSessionSummary,
} from '@/services/api';
import './WorkflowDebugLogModal.css';

export interface WorkflowDebugLogModalProps {
  open: boolean;
  workflowId: number | null;
  workflowName?: string;
  onClose: () => void;
  onSessionChange?: (workflowId: number, session: WorkflowDebugSessionSummary) => void;
}

const DEFAULT_LIMIT = 500;
const MAX_LIMIT = 2000;
const AUTO_REFRESH_MS = 3000;

export function formatDebugDuration(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds || 0));
  const hrs = Math.floor(safe / 3600);
  const mins = Math.floor((safe % 3600) / 60);
  const secs = safe % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  if (hrs > 0) {
    return `${pad(hrs)}:${pad(mins)}:${pad(secs)}`;
  }
  return `${pad(mins)}:${pad(secs)}`;
}

export function computeLiveDurationSeconds(
  session: WorkflowDebugSessionSummary | null | undefined,
  nowMs: number,
): number {
  if (!session) return 0;
  if (session.status === 'recording' && typeof session.started_ts === 'number') {
    return Math.max(0, Math.floor(nowMs / 1000 - session.started_ts));
  }
  return Math.max(0, Math.floor(session.duration_seconds || 0));
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatDateTime(iso?: string | null): string {
  if (!iso) return '-';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(getDateLocale(), {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function formatEntryClock(ts?: string): string {
  if (!ts) return '--:--:--.---';
  const match = ts.match(/T(\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?)/);
  if (match) return match[1];
  return ts;
}

function getStopReasonLabel(reason?: string | null): string {
  switch (reason) {
    case 'manual':
      return tr("手动停止");
    case 'expired':
      return tr("超时自动停止");
    case 'deactivated':
      return tr("编排已停用");
    case 'max_size':
      return tr("达到日志容量上限");
    default:
      return '';
  }
}

const WorkflowDebugLogModal: React.FC<WorkflowDebugLogModalProps> = ({
  open,
  workflowId,
  workflowName,
  onClose,
  onSessionChange,
}) => {
  const confirmAction = useAppConfirm();
  const [loading, setLoading] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [data, setData] = useState<WorkflowDebugLogsResponse | null>(null);

  const [levelFilter, setLevelFilter] = useState<string>('ALL');
  const [nodeFilter, setNodeFilter] = useState<string | undefined>(undefined);
  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [limit, setLimit] = useState<number>(DEFAULT_LIMIT);
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const requestSeqRef = useRef(0);

  // 切换编排或重新打开弹窗时重置筛选
  useEffect(() => {
    if (open) {
      setLevelFilter('ALL');
      setNodeFilter(undefined);
      setSearchInput('');
      setDebouncedSearch('');
      setLimit(DEFAULT_LIMIT);
      setErrorText(null);
      setAutoRefresh(true);
    } else {
      setData(null);
    }
  }, [open, workflowId]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const fetchLogs = useCallback(
    async (silent = false) => {
      if (!open || workflowId == null) return;
      const seq = ++requestSeqRef.current;
      if (!silent) setLoading(true);
      setErrorText(null);
      try {
        const res = await getWorkflowDebugLogs(workflowId, {
          level: levelFilter === 'ALL' ? undefined : levelFilter,
          node_id: nodeFilter,
          q: debouncedSearch || undefined,
          limit,
          tail: true,
        });
        if (seq !== requestSeqRef.current) return;
        setData(res);
        if (res?.debug_session) {
          onSessionChange?.(workflowId, res.debug_session);
        }
      } catch (error: any) {
        if (seq !== requestSeqRef.current) return;
        setErrorText(error?.data?.error || error?.message || tr("加载调试日志失败，请重试"));
      } finally {
        if (seq === requestSeqRef.current && !silent) {
          setLoading(false);
        }
      }
    },
    [debouncedSearch, levelFilter, limit, nodeFilter, onSessionChange, open, workflowId],
  );

  useEffect(() => {
    void fetchLogs(false);
  }, [fetchLogs]);

  const session = data?.debug_session;
  const isRecording = session?.status === 'recording';

  // 录制中 1 秒更新时长显示
  useEffect(() => {
    if (!open || !isRecording) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [open, isRecording]);

  // 录制中可选自动刷新
  useEffect(() => {
    if (!open || !isRecording || !autoRefresh) return;
    const timer = window.setInterval(() => {
      void fetchLogs(true);
    }, AUTO_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [open, isRecording, autoRefresh, fetchLogs]);

  const handleStopDebug = async () => {
    if (workflowId == null) return;
    setStopping(true);
    try {
      const res = await stopWorkflowDebug(workflowId);
      message.success(tr("已停止调试模式"));
      if (res?.debug_session) {
        onSessionChange?.(workflowId, res.debug_session);
      }
      await fetchLogs(false);
    } catch (error: any) {
      message.error(error?.data?.error || error?.message || tr("停止调试失败"));
    } finally {
      setStopping(false);
    }
  };

  const handleDownload = async () => {
    if (workflowId == null) return;
    setDownloading(true);
    try {
      await downloadWorkflowDebugLogs(workflowId);
    } catch (error: any) {
      message.error(error?.message || tr("下载调试日志失败"));
    } finally {
      setDownloading(false);
    }
  };

  const handleCopy = async () => {
    const entries = data?.entries || [];
    if (!entries.length) {
      message.info(tr("当前没有可复制的日志"));
      return;
    }
    const text = entries
      .map((entry) => {
        const nodePart = entry.node_id ? ` [node=${entry.node_id}]` : '';
        return `${entry.ts} [${entry.level}]${nodePart} ${entry.message}`;
      })
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      message.success(trf("已复制 __VAR0__ 条日志", [entries.length]));
    } catch {
      message.error(tr("复制失败，请检查浏览器剪贴板权限"));
    }
  };

  const handleClear = () => {
    if (workflowId == null) return;
    confirmAction({
      tone: 'danger',
      title: tr("清空调试日志"),
      objectName: data?.workflow_name || workflowName || trf("编排 #__VAR0__", [workflowId]),
      description: tr("清空后将删除当前保存的调试日志文件，且无法恢复。"),
      confirmText: tr("清空日志"),
      onConfirm: async () => {
        setClearing(true);
        try {
          const res = await clearWorkflowDebugLogs(workflowId);
          message.success(tr("调试日志已清空"));
          if (res?.debug_session) {
            onSessionChange?.(workflowId, res.debug_session);
          }
          await fetchLogs(false);
        } catch (error: any) {
          message.error(error?.data?.error || error?.message || tr("清空调试日志失败"));
        } finally {
          setClearing(false);
        }
      },
    });
  };

  const resetFilters = () => {
    setLevelFilter('ALL');
    setNodeFilter(undefined);
    setSearchInput('');
    setDebouncedSearch('');
  };

  const hasActiveFilters = levelFilter !== 'ALL' || Boolean(nodeFilter) || Boolean(debouncedSearch);
  const levelCounts = data?.level_counts || {};
  const entries: WorkflowDebugLogEntry[] = data?.entries || [];
  const durationSeconds = computeLiveDurationSeconds(session, nowMs);
  const stopReasonText = getStopReasonLabel(session?.stop_reason);

  const levelChips = useMemo(
    () => [
      { key: 'ALL', label: tr("全部"), count: data?.total_entries ?? 0, tone: 'neutral' },
      { key: 'DEBUG', label: 'DEBUG', count: levelCounts.DEBUG ?? 0, tone: 'muted' },
      { key: 'INFO', label: 'INFO', count: levelCounts.INFO ?? 0, tone: 'info' },
      { key: 'WARNING', label: 'WARNING', count: levelCounts.WARNING ?? 0, tone: 'warning' },
      { key: 'ERROR', label: 'ERROR', count: levelCounts.ERROR ?? 0, tone: 'danger' },
    ],
    [data?.total_entries, levelCounts],
  );

  const displayTitle = data?.workflow_name || workflowName || (workflowId != null ? trf("编排 #__VAR0__", [workflowId]) : '');

  return (
    <AppModal
      open={open}
      kind="inspect"
      size="xl"
      bodyMode="scroll"
      title={tr("编排运行调试日志")}
      description={
        workflowId != null
          ? `${displayTitle} · #${workflowId}`
          : undefined
      }
      onCancel={onClose}
      footer={(
        <div className="workflow-debug-modal__footer">
          <div className="workflow-debug-modal__footer-meta">
            {data ? (
              <span>
                {trf("显示 __VAR0__ / __VAR1__ 条匹配日志（共 __VAR2__ 条）", [
                  data.returned_entries,
                  data.matched_entries,
                  data.total_entries,
                ])}
              </span>
            ) : null}
          </div>
          <Space size={8}>
            <AppButton onClick={onClose}>{tr("关闭")}</AppButton>
            {!isRecording && session?.has_logs ? (
              <AppButton
                tone="danger"
                variant="outline"
                icon={<DeleteOutlined />}
                loading={clearing}
                onClick={handleClear}
              >
                {tr("清空日志")}
              </AppButton>
            ) : null}
            <AppButton
              tone="info"
              variant="outline"
              icon={<DownloadOutlined />}
              loading={downloading}
              disabled={!session?.has_logs}
              onClick={handleDownload}
            >
              {tr("下载日志")}
            </AppButton>
            {isRecording ? (
              <AppButton
                tone="warning"
                variant="solid"
                icon={<PauseCircleOutlined />}
                loading={stopping}
                onClick={handleStopDebug}
              >
                {tr("停止调试")}
              </AppButton>
            ) : null}
          </Space>
        </div>
      )}
    >
      <div className="workflow-debug-modal">
        {/* 会话状态栏 */}
        <section className="workflow-debug-modal__meta" aria-label={tr("调试会话信息")}>
          <div className="workflow-debug-modal__meta-primary">
            {isRecording ? (
              <StatusBadge
                status="RUNNING"
                tone="warning"
                text={trf("调试录制中 · __VAR0__", [formatDebugDuration(durationSeconds)])}
              />
            ) : session?.status === 'stopped' ? (
              <StatusBadge
                status="STOPPED"
                tone="muted"
                text={stopReasonText ? `${tr("已停止")} · ${stopReasonText}` : tr("已停止")}
              />
            ) : (
              <StatusBadge status="STOPPED" tone="muted" text={tr("未开启调试")} />
            )}

            <div className="workflow-debug-modal__stats">
              <span>
                <label>{tr("开始时间")}</label>
                <strong>{formatDateTime(session?.started_at)}</strong>
              </span>
              {session?.stopped_at ? (
                <span>
                  <label>{tr("停止时间")}</label>
                  <strong>{formatDateTime(session.stopped_at)}</strong>
                </span>
              ) : null}
              <span>
                <label>{tr("持续时长")}</label>
                <strong>{formatDebugDuration(durationSeconds)}</strong>
              </span>
              <span>
                <label>{tr("日志大小")}</label>
                <strong>
                  {formatBytes(session?.file_size || 0)} / {formatBytes(session?.max_bytes || 0)}
                </strong>
              </span>
            </div>
          </div>

          {isRecording ? (
            <div className="workflow-debug-modal__live-toggle">
              <span>{tr("自动刷新 (3s)")}</span>
              <Switch
                size="small"
                checked={autoRefresh}
                onChange={setAutoRefresh}
                aria-label={tr("开启或关闭日志自动刷新")}
              />
            </div>
          ) : null}
        </section>

        {session?.truncated || session?.stop_reason === 'max_size' ? (
          <div className="workflow-debug-modal__notice" role="status">
            <WarningOutlined />
            <span>
              {tr("本次调试日志已达到容量上限并自动停止录制，如需继续排查请重新进入调试模式或下载当前日志。")}
            </span>
          </div>
        ) : null}

        {/* 筛选工具栏 */}
        <section className="workflow-debug-modal__toolbar" aria-label={tr("日志筛选")}>
          <div className="workflow-debug-modal__levels" role="group" aria-label={tr("按日志级别筛选")}>
            {levelChips.map((chip) => {
              const active = levelFilter === chip.key;
              return (
                <button
                  key={chip.key}
                  type="button"
                  className={`workflow-debug-level-chip workflow-debug-level-chip--${chip.tone} ${active ? 'is-active' : ''}`}
                  aria-pressed={active}
                  onClick={() => setLevelFilter(chip.key)}
                >
                  <span>{chip.label}</span>
                  <em>{chip.count}</em>
                </button>
              );
            })}
          </div>

          <div className="workflow-debug-modal__controls">
            <Select
              allowClear
              placeholder={tr("全部节点")}
              aria-label={tr("按节点筛选")}
              value={nodeFilter}
              onChange={(val) => setNodeFilter(val || undefined)}
              options={(data?.available_nodes || []).map((nid) => ({
                value: nid,
                label: nid,
              }))}
              className="workflow-debug-modal__node-select"
            />
            <Input.Search
              allowClear
              placeholder={tr("搜索日志内容、节点或 logger")}
              aria-label={tr("搜索调试日志")}
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              className="workflow-debug-modal__search"
            />
            <Tooltip title={tr("刷新日志")}>
              <AppButton
                size="small"
                icon={<ReloadOutlined />}
                loading={loading}
                onClick={() => void fetchLogs(false)}
              >
                {tr("刷新")}
              </AppButton>
            </Tooltip>
            <Tooltip title={tr("复制当前显示的日志")}>
              <AppButton
                size="small"
                icon={<CopyOutlined />}
                disabled={!entries.length}
                onClick={handleCopy}
              >
                {tr("复制")}
              </AppButton>
            </Tooltip>
          </div>
        </section>

        {/* 日志主体 */}
        <section className="workflow-debug-modal__log-container" aria-label={tr("运行日志内容")}>
          {errorText ? (
            <div className="workflow-debug-modal__state">
              <AppEmptyState
                compact
                title={tr("调试日志加载失败")}
                description={errorText}
                action={(
                  <AppButton tone="info" variant="outline" onClick={() => void fetchLogs(false)}>
                    {tr("重试加载")}
                  </AppButton>
                )}
              />
            </div>
          ) : loading && !data ? (
            <div className="workflow-debug-modal__loading">
              <Spin tip={tr("正在读取调试日志...")} />
            </div>
          ) : entries.length === 0 ? (
            <div className="workflow-debug-modal__state">
              {hasActiveFilters ? (
                <AppEmptyState
                  compact
                  title={tr("当前筛选条件下无匹配日志")}
                  description={tr("尝试切换日志级别、清空节点筛选或修改搜索关键词。")}
                  action={(
                    <AppButton variant="outline" onClick={resetFilters}>
                      {tr("清除筛选")}
                    </AppButton>
                  )}
                />
              ) : (
                <AppEmptyState
                  compact
                  title={isRecording ? tr("等待运行日志写入") : tr("暂无调试运行日志")}
                  description={
                    isRecording
                      ? tr("正在监听该编排的运行日志。如果长时间无日志，请确认绑定视频源处于运行状态，且未处于时间段节点休眠期。")
                      : tr("该编排本次调试期间未记录到日志，请确认视频源运行正常后重新进入调试模式。")
                  }
                  action={
                    isRecording ? (
                      <AppButton variant="outline" icon={<ReloadOutlined />} onClick={() => void fetchLogs(false)}>
                        {tr("手动刷新")}
                      </AppButton>
                    ) : undefined
                  }
                />
              )}
            </div>
          ) : (
            <>
              {data?.has_more ? (
                <div className="workflow-debug-modal__truncated-bar">
                  <span>
                    {trf("当前展示最新 __VAR0__ 条匹配记录（共 __VAR1__ 条）", [
                      entries.length,
                      data.matched_entries,
                    ])}
                  </span>
                  <Space size={8}>
                    {limit < MAX_LIMIT ? (
                      <AppButton
                        size="small"
                        variant="text"
                        tone="info"
                        onClick={() => setLimit(MAX_LIMIT)}
                      >
                        {trf("加载最新 __VAR0__ 条", [MAX_LIMIT])}
                      </AppButton>
                    ) : null}
                    <AppButton
                      size="small"
                      variant="text"
                      tone="info"
                      onClick={handleDownload}
                    >
                      {tr("下载完整日志")}
                    </AppButton>
                  </Space>
                </div>
              ) : null}

              <div className="workflow-debug-log-list" role="log" aria-live="off">
                {entries.map((entry, idx) => {
                  const lvl = (entry.level || 'INFO').toUpperCase();
                  return (
                    <div
                      key={`${entry.seq ?? idx}-${entry.ts}`}
                      className={`workflow-debug-log-row workflow-debug-log-row--${lvl.toLowerCase()}`}
                    >
                      <span className="workflow-debug-log-row__seq">
                        {entry.seq != null ? `#${entry.seq}` : ''}
                      </span>
                      <span className="workflow-debug-log-row__time" title={entry.ts}>
                        {formatEntryClock(entry.ts)}
                      </span>
                      <span className={`workflow-debug-log-row__level is-${lvl.toLowerCase()}`}>
                        {lvl}
                      </span>
                      {entry.node_id ? (
                        <span className="workflow-debug-log-row__node" title={entry.node_id}>
                          {entry.node_id}
                        </span>
                      ) : null}
                      <span className="workflow-debug-log-row__msg">{entry.message}</span>
                    </div>
                  );
                })}
              </div>
            </>
          )}
        </section>
      </div>
    </AppModal>
  );
};

export default WorkflowDebugLogModal;
