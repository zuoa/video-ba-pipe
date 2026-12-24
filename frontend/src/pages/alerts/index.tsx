import { tr, trf } from '@/i18n/tr';
import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { Spin, Table, Tag, message } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { BellOutlined, EyeOutlined, FolderOpenOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { history, useLocation } from '@umijs/max';
import { createAlertExport, getAlerts, getAlertTypes, getApiErrorMessage, getVideoSources, getWorkflows } from '@/services/api';
import { isUnauthorizedError } from '@/utils/auth';
import { PageHeader, useAppConfirm } from '@/components/common';
import Button from '@/components/common/AppButton';
import dayjs from 'dayjs';
import { ALERT_TYPE_CONFIG, Alert, Task, Workflow, AlertFilter, getAlertTypeConfig } from './types';
import { buildAlertQueryParams } from './query';
import AlertCard from './components/AlertCard';
import AlertDetailModal from './components/AlertDetailModal';
import PaginationBar from './components/PaginationBar';
import FilterBar, { type AlertViewMode } from './components/FilterBar';
import EmptyState from './components/EmptyState';
import RelativeTime from './components/RelativeTime';
import './index.css';

const ALLOWED_PAGE_SIZES = new Set([12, 20, 48, 100]);
const POSITIVE_INT_PATTERN = /^[1-9]\d*$/;
const VALID_PRESET_RANGES = new Set(['1h', '24h', '7d', '30d']);

const parsePositiveIntString = (raw: string | null): string | undefined => {
  const trimmed = raw?.trim();
  if (!trimmed || !POSITIVE_INT_PATTERN.test(trimmed)) return undefined;
  return trimmed;
};

const parsePositiveInt = (raw: string | null, fallback = 1): number => {
  const trimmed = raw?.trim();
  if (!trimmed || !POSITIVE_INT_PATTERN.test(trimmed)) return fallback;
  const parsed = Number(trimmed);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : fallback;
};

const parsePageSizeParam = (raw: string | null): number => {
  const trimmed = raw?.trim();
  if (!trimmed || !POSITIVE_INT_PATTERN.test(trimmed)) return 20;
  const parsed = Number(trimmed);
  if (Number.isInteger(parsed) && ALLOWED_PAGE_SIZES.has(parsed)) {
    return parsed;
  }
  return 20;
};

const parseCustomTimeRangeFromParams = (
  params: URLSearchParams,
): { start: string; end: string } | undefined => {
  const start = params.get('start_time')?.trim();
  const end = params.get('end_time')?.trim();
  if (!start || !end) return undefined;
  if (!dayjs(start).isValid() || !dayjs(end).isValid()) return undefined;
  return { start, end };
};

const parseAlertsStateFromSearch = (search: string) => {
  const params = new URLSearchParams(search);
  const customRange = parseCustomTimeRangeFromParams(params);
  const rawRange = params.get('time_range')?.trim() || undefined;
  const resolvedTimeRange = customRange
    ? 'custom'
    : rawRange && VALID_PRESET_RANGES.has(rawRange)
      ? rawRange
      : undefined;

  return {
    viewMode: (params.get('view') === 'list' ? 'list' : 'grid') as AlertViewMode,
    page: parsePositiveInt(params.get('page'), 1),
    per_page: parsePageSizeParam(params.get('per_page')),
    filter: {
      task_id: parsePositiveIntString(params.get('task_id')),
      workflow_id: parsePositiveIntString(params.get('workflow_id')),
      source_template_id: parsePositiveIntString(params.get('source_template_id')),
      alert_type: params.get('alert_type')?.trim() || undefined,
      time_range: resolvedTimeRange,
    } as AlertFilter,
    customTimeRange: customRange,
  };
};

const buildAlertsSearch = (
  filter: AlertFilter,
  customTimeRange: { start: string; end: string } | undefined,
  viewMode: AlertViewMode,
  page: number,
  perPage: number,
): string => {
  const params = new URLSearchParams();
  if (filter.task_id) params.set('task_id', filter.task_id);
  if (filter.workflow_id) params.set('workflow_id', filter.workflow_id);
  if (filter.source_template_id) params.set('source_template_id', filter.source_template_id);
  if (filter.alert_type) params.set('alert_type', filter.alert_type);
  if (filter.time_range === 'custom' && customTimeRange?.start && customTimeRange?.end) {
    params.set('time_range', 'custom');
    params.set('start_time', customTimeRange.start);
    params.set('end_time', customTimeRange.end);
  } else if (filter.time_range && filter.time_range !== 'custom') {
    params.set('time_range', filter.time_range);
  }
  if (viewMode === 'list') params.set('view', 'list');
  if (page > 1) params.set('page', String(page));
  if (perPage !== 20) params.set('per_page', String(perPage));
  return params.toString() ? `?${params.toString()}` : '';
};

const AlertsPage: React.FC = () => {
  const location = useLocation();
  const initialState = useMemo(() => parseAlertsStateFromSearch(location.search), []);
  const lastSyncedSearchRef = useRef(location.search);

  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [alertTypes, setAlertTypes] = useState<string[]>([]);

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const [viewMode, setViewMode] = useState<AlertViewMode>(initialState.viewMode);

  const [pagination, setPagination] = useState(() => ({
    page: initialState.page,
    per_page: initialState.per_page,
    total: 0,
  }));

  const [filter, setFilter] = useState<AlertFilter>(initialState.filter);
  const [customTimeRange, setCustomTimeRange] = useState<{ start: string; end: string } | undefined>(
    initialState.customTimeRange,
  );

  const [detailVisible, setDetailVisible] = useState(false);
  const [selectedAlertIndex, setSelectedAlertIndex] = useState(0);
  const [exporting, setExporting] = useState(false);
  const confirmAction = useAppConfirm();

  // Re-hydrate state when URL query changes externally (header links, browser back/forward)
  useEffect(() => {
    if (location.search === lastSyncedSearchRef.current) return;
    const next = parseAlertsStateFromSearch(location.search);
    const canonical = buildAlertsSearch(
      next.filter,
      next.customTimeRange,
      next.viewMode,
      next.page,
      next.per_page,
    );
    lastSyncedSearchRef.current = canonical;
    setFilter(next.filter);
    setCustomTimeRange(next.customTimeRange);
    setViewMode(next.viewMode);
    setPagination((prev) => ({
      ...prev,
      page: next.page,
      per_page: next.per_page,
    }));
    if (canonical !== location.search) {
      history.replace(`${location.pathname}${canonical}`);
    }
  }, [location.pathname, location.search]);

  // Sync user-initiated filter, view mode, page, and page size changes to URL
  useEffect(() => {
    const nextSearch = buildAlertsSearch(
      filter,
      customTimeRange,
      viewMode,
      pagination.page,
      pagination.per_page,
    );
    if (nextSearch !== lastSyncedSearchRef.current) {
      lastSyncedSearchRef.current = nextSearch;
      history.replace(`${location.pathname}${nextSearch}`);
    }
  }, [filter, customTimeRange, viewMode, pagination.page, pagination.per_page, location.pathname]);

  const loadTasks = useCallback(async () => {
    try {
      const data = await getVideoSources();
      setTasks(data || []);
    } catch (error: any) {
      if (!isUnauthorizedError(error)) {
        message.error(tr("加载任务列表失败: ") + error.message);
      }
    }
  }, []);

  const loadWorkflows = useCallback(async () => {
    try {
      const data = await getWorkflows();
      setWorkflows(data || []);
    } catch (error: any) {
      if (!isUnauthorizedError(error)) {
        message.error(tr("加载工作流列表失败: ") + error.message);
      }
    }
  }, []);

  const loadAlertTypes = useCallback(async () => {
    try {
      const types = await getAlertTypes();
      setAlertTypes(Array.isArray(types) ? types : []);
    } catch (error: any) {
      if (!isUnauthorizedError(error)) {
        message.error(tr("加载告警类型失败: ") + error.message);
      }
    }
  }, []);

  const loadAlerts = useCallback(async (options?: { silent?: boolean }) => {
    const silent = Boolean(options?.silent);
    if (!silent) {
      setRefreshing(true);
    }
    try {
      const params: AlertFilter = {
        page: pagination.page,
        per_page: pagination.per_page,
        ...buildAlertQueryParams(filter, customTimeRange),
      };

      const response = await getAlerts(params);
      const rows = response.data || [];
      const total = response.pagination?.total || 0;
      const responsePage = response.pagination?.page || pagination.page;
      const responsePerPage = response.pagination?.per_page || pagination.per_page;

      if (rows.length === 0 && total > 0 && responsePage > 1) {
        const clampedPage = Math.max(1, Math.ceil(total / responsePerPage));
        if (clampedPage !== pagination.page) {
          setPagination(prev => ({
            ...prev,
            total,
            page: clampedPage,
            per_page: responsePerPage,
          }));
          return;
        }
      }

      setAlerts(rows);
      setPagination(prev => ({
        ...prev,
        total,
        page: responsePage,
        per_page: responsePerPage,
      }));
    } catch (error: any) {
      if (!silent && !isUnauthorizedError(error)) {
        message.error(tr("加载告警列表失败: ") + error.message);
      }
      if (!silent) {
        setAlerts([]);
      }
    } finally {
      setLoading(false);
      if (!silent) {
        setRefreshing(false);
      }
    }
  }, [pagination.page, pagination.per_page, filter, customTimeRange]);

  useEffect(() => {
    loadTasks();
    loadWorkflows();
    loadAlertTypes();
  }, [loadTasks, loadWorkflows, loadAlertTypes]);

  useEffect(() => {
    loadAlerts();
  }, [loadAlerts]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        loadAlerts({ silent: true });
      }
    }, 30000);

    return () => window.clearInterval(timer);
  }, [loadAlerts]);

  const handleTaskChange = (value: string) => {
    setFilter(prev => ({ ...prev, task_id: value || undefined }));
    setPagination(prev => ({ ...prev, page: 1 }));
  };

  const handleWorkflowChange = (value: string) => {
    setFilter(prev => ({ ...prev, workflow_id: value || undefined }));
    setPagination(prev => ({ ...prev, page: 1 }));
  };

  const handleSourceTemplateChange = (value: string) => {
    setFilter(prev => ({ ...prev, source_template_id: value || undefined }));
    setPagination(prev => ({ ...prev, page: 1 }));
  };

  const handleAlertTypeChange = (value: string) => {
    setFilter(prev => ({ ...prev, alert_type: value || undefined }));
    setPagination(prev => ({ ...prev, page: 1 }));
  };

  const handleTimeRangeChange = (value: string, customRange?: { start: string; end: string }) => {
    setFilter(prev => ({ ...prev, time_range: value || undefined }));
    setCustomTimeRange(customRange);
    setPagination(prev => ({ ...prev, page: 1 }));
  };

  const handleClearAllFilters = () => {
    setFilter({});
    setCustomTimeRange(undefined);
    setPagination(prev => ({ ...prev, page: 1 }));
  };

  const handlePageChange = (page: number, pageSize?: number) => {
    setPagination(prev => ({
      ...prev,
      page,
      per_page: pageSize || prev.per_page,
    }));
  };

  const showDetail = (alertId: number) => {
    const index = alerts.findIndex(a => a.id === alertId);
    if (index !== -1) {
      setSelectedAlertIndex(index);
      setDetailVisible(true);
    }
  };

  const handleNavigate = (direction: 'prev' | 'next') => {
    if (direction === 'prev' && selectedAlertIndex > 0) {
      setSelectedAlertIndex(selectedAlertIndex - 1);
    } else if (direction === 'next' && selectedAlertIndex < alerts.length - 1) {
      setSelectedAlertIndex(selectedAlertIndex + 1);
    }
  };

  const selectedAlert = alerts[selectedAlertIndex];
  const tasksById = useMemo(
    () => new Map(tasks.map(task => [task.id, task])),
    [tasks],
  );
  const runtimeWorkflows = useMemo(
    () => workflows.filter(workflow => !workflow.is_template),
    [workflows],
  );
  const workflowTemplates = useMemo(
    () => workflows.filter(workflow => workflow.is_template),
    [workflows],
  );
  const hasActiveFilters = Boolean(
    filter.task_id
    || filter.workflow_id
    || filter.source_template_id
    || filter.alert_type
    || filter.time_range,
  );
  const needsPagination = pagination.total > pagination.per_page || pagination.page > 1;

  const goToExports = () => {
    const returnQuery = location.search ? `?from=${encodeURIComponent(location.search)}` : '';
    history.push(`/alerts/exports${returnQuery}`);
  };

  const handleExport = () => {
    if (!pagination.total) {
      message.warning(tr("当前筛选条件下没有可导出的告警记录"));
      return;
    }

    confirmAction({
      tone: 'info',
      title: tr("导出告警记录"),
      objectName: trf("__VAR0__ 条告警", [pagination.total]),
      description: tr("将按当前筛选导出 CSV 以及标注图、原图，打包为 ZIP，任务在后台执行。"),
      confirmText: tr("开始导出"),
      onConfirm: async () => {
        setExporting(true);
        try {
          await createAlertExport(buildAlertQueryParams(filter, customTimeRange) as Record<string, unknown>);
          message.success({
            content: (
              <span>
                {tr("导出进行中，可到")}
                <Button type="link" onClick={goToExports} style={{ padding: '0 4px' }}>
                  {tr("导出管理")}
                </Button>
                {tr("查看进度")}
              </span>
            ),
            duration: 5,
          });
        } catch (error: any) {
          if (isUnauthorizedError(error)) {
            return;
          }
          const apiMessage = getApiErrorMessage(error, tr("创建导出任务失败"));
          message.error(apiMessage);
          const status = error?.response?.status ?? error?.status;
          if (status === 409 || apiMessage.includes('正在进行')) {
            goToExports();
          }
        } finally {
          setExporting(false);
        }
      },
    });
  };

  const listColumns: ColumnsType<Alert> = [
    {
      title: tr("现场缩略图"),
      key: 'media',
      width: 112,
      render: (_: unknown, record) => {
        const src = record.alert_image_url || (record.alert_image ? `/api/image/frames/${record.alert_image}` : '');
        return src ? (
          <img
            src={src}
            alt={trf("告警 #__VAR0__ 画面", [record.id])}
            className="alerts-table-thumb"
            loading="lazy"
          />
        ) : (
          <div className="alerts-table-thumb alerts-table-thumb--empty">—</div>
        );
      },
    },
    {
      title: tr("告警类型与说明"),
      key: 'type',
      width: 280,
      render: (_: unknown, record) => {
        const lowerType = record.alert_type.toLowerCase();
        const cfg = getAlertTypeConfig(record.alert_type);
        const typeLabel = ALERT_TYPE_CONFIG[lowerType]?.label || record.alert_type.replace(/_/g, ' ');
        return (
          <div className="alerts-table-type-cell">
            <div className="alerts-table-type-row">
              <Tag
                style={{
                  color: cfg.color,
                  background: cfg.bgColor,
                  borderColor: cfg.borderColor,
                }}
              >
                {typeLabel}
              </Tag>
              {record.alert_video ? (
                <Tag icon={<PlayCircleOutlined />} color="default">{tr("有录像")}</Tag>
              ) : null}
            </div>
            <span className="alerts-table-message" title={record.alert_message}>
              {record.alert_message || tr("暂无告警说明")}
            </span>
          </div>
        );
      },
    },
    {
      title: tr("视频源"),
      key: 'task',
      width: 190,
      render: (_: unknown, record) => {
        const task = tasksById.get(record.task_id);
        return (
          <span className="alerts-table-source">
            {task?.name || trf("任务 #__VAR0__", [record.task_id])}
          </span>
        );
      },
    },
    {
      title: tr("算法编排"),
      key: 'workflow',
      width: 210,
      ellipsis: true,
      render: (_: unknown, record) =>
        record.workflow_name || (record.workflow_id ? trf("编排 #__VAR0__", [record.workflow_id]) : tr("未关联编排")),
    },
    {
      title: tr("发生时间"),
      dataIndex: 'alert_time',
      key: 'alert_time',
      width: 170,
      render: (time: string) => <RelativeTime time={time} showFullTime />,
    },
    {
      title: tr("检测帧"),
      dataIndex: 'detection_count',
      key: 'detection_count',
      width: 90,
      render: (count: number) => <span className="alerts-table-count">{count || 0}</span>,
    },
    {
      title: tr("操作"),
      key: 'action',
      width: 110,
      fixed: 'right',
      render: (_: unknown, record) => (
        <Button
          size="small"
          variant="text"
          tone="info"
          icon={<EyeOutlined />}
          onClick={() => showDetail(record.id)}
        >
          {tr("详情")}
        </Button>
      ),
    },
  ];

  return (
    <div className="alerts-page">
      <PageHeader
        icon={<BellOutlined />}
        eyebrow="EVENT LOG"
        title={tr("告警记录")}
        subtitle={tr("筛选、回溯并处置视频分析事件")}
        count={pagination.total}
        countLabel={tr("条告警")}
        extra={(
          <Button icon={<FolderOpenOutlined />} onClick={goToExports}>
            {tr("导出管理")}
          </Button>
        )}
      />

      <FilterBar
        tasks={tasks}
        workflows={runtimeWorkflows}
        workflowTemplates={workflowTemplates}
        alertTypes={alertTypes}
        selectedTask={filter.task_id}
        selectedWorkflow={filter.workflow_id}
        selectedSourceTemplate={filter.source_template_id}
        selectedAlertType={filter.alert_type}
        selectedTimeRange={filter.time_range}
        customTimeRange={customTimeRange}
        viewMode={viewMode}
        onViewModeChange={setViewMode}
        onTaskChange={handleTaskChange}
        onWorkflowChange={handleWorkflowChange}
        onSourceTemplateChange={handleSourceTemplateChange}
        onAlertTypeChange={handleAlertTypeChange}
        onTimeRangeChange={handleTimeRangeChange}
        onClearAll={handleClearAllFilters}
        onRefresh={() => loadAlerts()}
        onExport={handleExport}
        loading={refreshing}
        exporting={exporting}
        exportDisabled={pagination.total === 0}
      />

      {needsPagination && (
        <PaginationBar
          current={pagination.page}
          pageSize={pagination.per_page}
          total={pagination.total}
          onChange={handlePageChange}
          position="top"
        />
      )}

      {loading && alerts.length === 0 ? (
        <div className="alerts-loading-state">
          <Spin size="large" />
        </div>
      ) : alerts.length === 0 ? (
        <EmptyState
          type={hasActiveFilters ? 'search' : 'alerts'}
          onRefresh={() => loadAlerts()}
          onClearFilters={hasActiveFilters ? handleClearAllFilters : undefined}
        />
      ) : viewMode === 'list' ? (
        <div className="alerts-table-container">
          <Table
            rowKey="id"
            columns={listColumns}
            dataSource={alerts}
            loading={refreshing}
            pagination={false}
            scroll={{ x: 960 }}
            onRow={(record) => ({
              onClick: () => showDetail(record.id),
              style: { cursor: 'pointer' },
            })}
          />
        </div>
      ) : (
        <div className="alerts-grid">
          {alerts.map(alert => (
            <div key={alert.id} className="alerts-grid__item">
              <AlertCard
                alert={alert}
                task={tasksById.get(alert.task_id)}
                onClick={() => showDetail(alert.id)}
              />
            </div>
          ))}
        </div>
      )}

      {needsPagination && (
        <PaginationBar
          current={pagination.page}
          pageSize={pagination.per_page}
          total={pagination.total}
          onChange={handlePageChange}
          position="bottom"
        />
      )}

      <AlertDetailModal
        visible={detailVisible}
        alert={selectedAlert || null}
        tasks={tasks}
        currentIndex={selectedAlertIndex}
        total={alerts.length}
        onClose={() => setDetailVisible(false)}
        onNavigate={handleNavigate}
      />
    </div>
  );
};

export default AlertsPage;
