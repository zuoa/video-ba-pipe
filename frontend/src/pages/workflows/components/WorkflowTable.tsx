import { getDateLocale } from '@/i18n/tr';
import { tr, trf } from '@/i18n/tr';
import React, { useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { Dropdown, Input, Select, Space, Table, Tag } from 'antd';
import type { MenuProps } from 'antd';
import { useLocation, useNavigate } from 'umi';
import Button from '@/components/common/AppButton';
import AppEmptyState from '@/components/common/AppEmptyState';
import {
  ApartmentOutlined,
  BugOutlined,
  CloseOutlined,
  ControlOutlined,
  CopyOutlined,
  DeleteOutlined,
  EditOutlined,
  EllipsisOutlined,
  ExperimentOutlined,
  FileSearchOutlined,
  FileTextOutlined,
  ExportOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  VideoCameraOutlined,
} from '@ant-design/icons';
import { StatusBadge } from '@/components/common';
import type { VideoSource, Workflow } from '@/services/api';
import {
  computeLiveDurationSeconds,
  formatDebugDuration,
} from './WorkflowDebugLogModal';
import {
  defaultRuntimeFilters,
  filterRuntimeWorkflows,
  getWorkflowSourceId,
  hasActiveRuntimeFilters,
  parseOriginFilter,
  parseSourceFilter,
  parseStatusFilter,
  workflowMatchesSearch,
  type RuntimeWorkflowFilters,
} from '../utils/workflowList';
import './WorkflowTable.css';

const { Search } = Input;

type WorkflowViewTab = 'runtime' | 'templates';

export interface WorkflowTableProps {
  workflows: Workflow[];
  loading: boolean;
  videoSources: VideoSource[];
  onEdit: (workflow: Workflow) => void;
  onDelete: (id: number) => void;
  onActivate: (id: number) => void;
  onDeactivate: (id: number) => void;
  onCopy?: (workflow: Workflow) => void;
  onExport?: (workflow: Workflow) => void;
  onBatchActivate?: (ids: number[]) => void;
  onBatchDeactivate?: (ids: number[]) => void;
  onBatchDelete?: (ids: number[]) => void;
  onBatchConfig?: (workflows: Workflow[]) => void;
  onStartDebug?: (workflow: Workflow) => void;
  onStopDebug?: (workflow: Workflow) => void;
  onViewDebugLogs?: (workflow: Workflow) => void;
  debugLoadingId?: number | null;
}

const formatUpdatedAt = (date?: string | null) => {
  if (!date) return '-';
  return new Date(date).toLocaleString(getDateLocale(), {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
};

const parseWorkflowTableStateFromSearch = (search: string) => {
  const query = new URLSearchParams(search);
  return {
    activeTab: (query.get('view') === 'templates' ? 'templates' : 'runtime') as WorkflowViewTab,
    templateSearch: query.get('tq') || '',
    runtimeFilters: {
      search: query.get('q') || '',
      source: parseSourceFilter(query.get('source')),
      origin: parseOriginFilter(query.get('origin')),
      status: parseStatusFilter(query.get('status')),
    } as RuntimeWorkflowFilters,
  };
};

const buildWorkflowTableSearch = (
  activeTab: WorkflowViewTab,
  templateSearch: string,
  runtimeFilters: RuntimeWorkflowFilters,
) => {
  const params = new URLSearchParams();
  if (activeTab === 'templates') params.set('view', 'templates');
  if (templateSearch.trim()) params.set('tq', templateSearch.trim());
  if (runtimeFilters.search.trim()) params.set('q', runtimeFilters.search.trim());
  if (runtimeFilters.source !== 'all') params.set('source', runtimeFilters.source);
  if (runtimeFilters.origin !== 'all') params.set('origin', runtimeFilters.origin);
  if (runtimeFilters.status !== 'all') params.set('status', runtimeFilters.status);
  return params.toString() ? `?${params.toString()}` : '';
};

const WorkflowTable: React.FC<WorkflowTableProps> = ({
  workflows,
  loading,
  videoSources,
  onEdit,
  onDelete,
  onActivate,
  onDeactivate,
  onCopy,
  onExport,
  onBatchActivate,
  onBatchDeactivate,
  onBatchDelete,
  onBatchConfig,
  onStartDebug,
  onStopDebug,
  onViewDebugLogs,
  debugLoadingId,
}) => {
  const navigate = useNavigate();
  const location = useLocation();
  const initialState = useMemo(() => parseWorkflowTableStateFromSearch(location.search), []);
  const lastSyncedSearchRef = useRef(location.search);

  const [activeTab, setActiveTab] = useState<WorkflowViewTab>(initialState.activeTab);
  const [templateSearch, setTemplateSearch] = useState(initialState.templateSearch);
  const [runtimeFilters, setRuntimeFilters] = useState<RuntimeWorkflowFilters>(initialState.runtimeFilters);
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([]);
  const [templatePage, setTemplatePage] = useState(1);
  const [runtimePage, setRuntimePage] = useState(1);
  const [runtimePageSize, setRuntimePageSize] = useState(10);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const deferredTemplateSearch = useDeferredValue(templateSearch);
  const deferredRuntimeSearch = useDeferredValue(runtimeFilters.search);

  // Re-hydrate tab and filters when URL query changes externally
  useEffect(() => {
    if (location.search === lastSyncedSearchRef.current) return;
    const next = parseWorkflowTableStateFromSearch(location.search);
    const canonical = buildWorkflowTableSearch(
      next.activeTab,
      next.templateSearch,
      next.runtimeFilters,
    );
    lastSyncedSearchRef.current = canonical;
    setActiveTab(next.activeTab);
    setTemplateSearch(next.templateSearch);
    setRuntimeFilters(next.runtimeFilters);
    if (canonical !== location.search) {
      navigate(`${location.pathname}${canonical}`, { replace: true });
    }
  }, [location.pathname, location.search, navigate]);

  // Sync active tab and filters to URL so editor round-trips preserve context
  useEffect(() => {
    const nextSearch = buildWorkflowTableSearch(activeTab, templateSearch, runtimeFilters);
    if (nextSearch !== lastSyncedSearchRef.current) {
      lastSyncedSearchRef.current = nextSearch;
      navigate(`${location.pathname}${nextSearch}`, { replace: true });
    }
  }, [activeTab, templateSearch, runtimeFilters, location.pathname, navigate]);

  const openEditor = (workflowId: number) => {
    const returnQuery = location.search ? `?from=${encodeURIComponent(location.search)}` : '';
    navigate(`/workflows/editor/${workflowId}${returnQuery}`);
  };

  const hasRecordingDebug = useMemo(
    () => workflows.some((wf) => !wf.is_template && wf.debug_session?.status === 'recording'),
    [workflows],
  );

  useEffect(() => {
    if (!hasRecordingDebug) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [hasRecordingDebug]);

  const effectiveRuntimeFilters = useMemo(
    () => ({
      search: deferredRuntimeSearch,
      source: runtimeFilters.source,
      origin: runtimeFilters.origin,
      status: runtimeFilters.status,
    }),
    [
      deferredRuntimeSearch,
      runtimeFilters.origin,
      runtimeFilters.source,
      runtimeFilters.status,
    ],
  );

  const templates = useMemo(
    () => workflows.filter((workflow) => workflow.is_template),
    [workflows],
  );
  const runtimeWorkflows = useMemo(
    () => workflows.filter((workflow) => !workflow.is_template),
    [workflows],
  );
  const activeRuntimeCount = useMemo(
    () => runtimeWorkflows.filter((workflow) => workflow.is_active).length,
    [runtimeWorkflows],
  );
  const templateRows = useMemo(
    () => templates.filter((workflow) => workflowMatchesSearch(workflow, deferredTemplateSearch)),
    [deferredTemplateSearch, templates],
  );
  const runtimeRows = useMemo(
    () => filterRuntimeWorkflows(runtimeWorkflows, effectiveRuntimeFilters),
    [effectiveRuntimeFilters, runtimeWorkflows],
  );

  const sourcesById = useMemo(
    () => new Map(videoSources.map((source) => [Number(source.id), source])),
    [videoSources],
  );
  const templatesById = useMemo(
    () => new Map(templates.map((template) => [template.id, template])),
    [templates],
  );
  const templateUsageCounts = useMemo(() => {
    const counts = new Map<number, number>();
    runtimeWorkflows.forEach((workflow) => {
      if (workflow.source_template_id != null) {
        counts.set(workflow.source_template_id, (counts.get(workflow.source_template_id) || 0) + 1);
      }
    });
    return counts;
  }, [runtimeWorkflows]);

  const selectedWorkflows = useMemo(() => {
    const selectedIds = new Set(selectedRowKeys.map(Number));
    return runtimeWorkflows.filter((workflow) => selectedIds.has(workflow.id));
  }, [runtimeWorkflows, selectedRowKeys]);
  const selectableFilteredIds = useMemo(
    () => runtimeRows.map((workflow) => workflow.id),
    [runtimeRows],
  );
  const filtersActive = hasActiveRuntimeFilters(runtimeFilters);

  useEffect(() => {
    setTemplatePage(1);
  }, [deferredTemplateSearch]);

  useEffect(() => {
    setSelectedRowKeys([]);
    setRuntimePage(1);
  }, [deferredRuntimeSearch, runtimeFilters.origin, runtimeFilters.source, runtimeFilters.status]);

  const updateRuntimeFilter = <K extends keyof RuntimeWorkflowFilters>(
    key: K,
    value: RuntimeWorkflowFilters[K],
  ) => {
    setRuntimeFilters((current) => ({ ...current, [key]: value }));
  };

  const clearRuntimeFilters = () => setRuntimeFilters(defaultRuntimeFilters);

  const handleBatchActivate = () => {
    if (!selectedRowKeys.length) return;
    if (onBatchActivate) onBatchActivate(selectedRowKeys.map(Number));
    else selectedRowKeys.forEach((id) => onActivate(Number(id)));
    setSelectedRowKeys([]);
  };

  const handleBatchDeactivate = () => {
    if (!selectedRowKeys.length) return;
    if (onBatchDeactivate) onBatchDeactivate(selectedRowKeys.map(Number));
    else selectedRowKeys.forEach((id) => onDeactivate(Number(id)));
    setSelectedRowKeys([]);
  };

  const handleBatchDelete = () => {
    if (!selectedRowKeys.length) return;
    if (onBatchDelete) onBatchDelete(selectedRowKeys.map(Number));
    else selectedRowKeys.forEach((id) => onDelete(Number(id)));
    setSelectedRowKeys([]);
  };

  const getTemplateMenu = (record: Workflow): MenuProps => ({
    items: [
      { key: 'structure', icon: <ApartmentOutlined />, label: tr("编辑模板结构") },
      { key: 'details', icon: <EditOutlined />, label: tr("编辑基本信息") },
      ...(onExport
        ? [{ key: 'export', icon: <ExportOutlined />, label: tr("导出迁移包") }]
        : []),
      { type: 'divider' },
      { key: 'delete', icon: <DeleteOutlined />, label: tr("删除模板"), danger: true },
    ],
    onClick: ({ key }) => {
      if (key === 'structure') openEditor(record.id);
      if (key === 'details') onEdit(record);
      if (key === 'export') onExport?.(record);
      if (key === 'delete') onDelete(record.id);
    },
  });

  const getRuntimeMenu = (record: Workflow): MenuProps => {
    const isDebugging = record.debug_session?.status === 'recording';
    const hasDebugLogs = Boolean(record.debug_session?.has_logs);
    const items: MenuProps['items'] = [
      { key: 'details', icon: <EditOutlined />, label: tr("编辑基本信息") },
      record.is_active
        ? { key: 'deactivate', icon: <PauseCircleOutlined />, label: tr("停用编排") }
        : { key: 'activate', icon: <PlayCircleOutlined />, label: tr("激活编排") },
      { key: 'test-results', icon: <ExperimentOutlined />, label: tr("查看测试结果") },
      { type: 'divider' },
      isDebugging
        ? { key: 'stop-debug', icon: <PauseCircleOutlined />, label: tr("停止调试并查看日志") }
        : {
            key: 'start-debug',
            icon: <BugOutlined />,
            label: record.is_active ? tr("进入调试模式") : tr("进入调试模式（需先激活）"),
            disabled: !record.is_active,
          },
      ...(isDebugging || hasDebugLogs
        ? [{
            key: 'view-debug-logs',
            icon: <FileSearchOutlined />,
            label: isDebugging ? tr("查看实时调试日志") : tr("查看调试日志"),
          }]
        : []),
      { type: 'divider' },
      { key: 'delete', icon: <DeleteOutlined />, label: tr("删除编排"), danger: true },
    ];
    return {
      items,
      onClick: ({ key }) => {
        if (key === 'details') onEdit(record);
        if (key === 'activate') onActivate(record.id);
        if (key === 'deactivate') onDeactivate(record.id);
        if (key === 'test-results') {
          const params = new URLSearchParams({ workflow_id: String(record.id) });
          if (location.search) params.set('from', location.search);
          navigate(`/workflow-test-results?${params.toString()}`);
        }
        if (key === 'start-debug') onStartDebug?.(record);
        if (key === 'stop-debug') onStopDebug?.(record);
        if (key === 'view-debug-logs') onViewDebugLogs?.(record);
        if (key === 'delete') onDelete(record.id);
      },
    };
  };

  const templateColumns = [
    {
      title: tr("模板"),
      dataIndex: 'name',
      key: 'name',
      render: (name: string, record: Workflow) => (
        <div className="workflow-name-cell">
          <span className="workflow-name-cell__icon workflow-name-cell__icon--template"><FileTextOutlined /></span>
          <span className="workflow-name-cell__copy">
            <strong>{name || tr("未命名模板")}</strong>
            <span>{record.description || tr("暂无用途说明")}</span>
          </span>
        </div>
      ),
    },
    {
      title: tr("已生成编排"),
      key: 'usage_count',
      width: 150,
      render: (_: unknown, record: Workflow) => (
        <span className="template-usage"><strong>{templateUsageCounts.get(record.id) || 0}</strong> {tr("个")}</span>
      ),
    },
    {
      title: tr("更新时间"),
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 180,
      render: formatUpdatedAt,
    },
    {
      title: tr("操作"),
      key: 'action',
      width: 210,
      fixed: 'right' as const,
      render: (_: unknown, record: Workflow) => (
        <Space size={8}>
          <Button
            variant="outline"
            tone="info"
            size="small"
            icon={<CopyOutlined />}
            onClick={() => onCopy?.(record)}
            disabled={!onCopy}
          >
            {tr("应用到视频源")}
          </Button>
          <Dropdown menu={getTemplateMenu(record)} trigger={['click']} placement="bottomRight">
            <Button iconOnly size="small" icon={<EllipsisOutlined />} aria-label={trf("更多模板操作：__VAR0__", [record.name])} />
          </Dropdown>
        </Space>
      ),
    },
  ];

  const runtimeColumns = [
    {
      title: tr("运行编排"),
      dataIndex: 'name',
      key: 'name',
      width: 300,
      render: (name: string, record: Workflow) => (
        <div className="workflow-name-cell">
          <span className="workflow-name-cell__icon"><ApartmentOutlined /></span>
          <span className="workflow-name-cell__copy">
            <strong>{name || tr("未命名编排")}</strong>
            <span>{record.description || tr("暂无用途说明")}</span>
          </span>
        </div>
      ),
    },
    {
      title: tr("视频源"),
      key: 'video_source',
      width: 210,
      render: (_: unknown, record: Workflow) => {
        const sourceId = getWorkflowSourceId(record);
        const source = sourceId == null ? undefined : sourcesById.get(sourceId);
        if (sourceId == null) return <Tag>{tr("未绑定视频源")}</Tag>;
        if (!source) return <Tag color="warning">{tr("视频源不可用 · #")}{sourceId}</Tag>;
        return (
          <div className="source-cell">
            <VideoCameraOutlined />
            <span><strong>{source.name}</strong><small>{source.source_code}</small></span>
          </div>
        );
      },
    },
    {
      title: tr("创建来源"),
      key: 'source_template',
      width: 180,
      render: (_: unknown, record: Workflow) => record.source_template_id ? (
        <Tag color="geekblue">
          {record.source_template_name || templatesById.get(record.source_template_id)?.name || trf("模板 #__VAR0__", [record.source_template_id])}
        </Tag>
      ) : <span className="muted-cell">{tr("自主创建")}</span>,
    },
    {
      title: tr("状态"),
      dataIndex: 'is_active',
      key: 'is_active',
      width: 170,
      render: (isActive: boolean, record: Workflow) => {
        const debugSession = record.debug_session;
        const isDebugging = debugSession?.status === 'recording';
        const hasStoppedLogs = debugSession?.status === 'stopped' && debugSession.has_logs;
        const elapsedText = isDebugging
          ? formatDebugDuration(computeLiveDurationSeconds(debugSession, nowMs))
          : '';
        return (
          <div className="workflow-status-cell">
            <StatusBadge
              status={isActive ? 'ACTIVE' : 'INACTIVE'}
              size="small"
              text={isActive ? tr("运行中") : tr("已停用")}
            />
            {isDebugging ? (
              <button
                type="button"
                className="workflow-debug-status-trigger"
                onClick={() => onViewDebugLogs?.(record)}
                aria-label={trf("查看 __VAR0__ 的实时调试日志", [record.name])}
              >
                <StatusBadge
                  status="RUNNING"
                  tone="warning"
                  size="small"
                  text={trf("调试中 __VAR0__", [elapsedText])}
                />
              </button>
            ) : hasStoppedLogs ? (
              <button
                type="button"
                className="workflow-debug-log-link"
                onClick={() => onViewDebugLogs?.(record)}
              >
                <FileSearchOutlined />
                <span>{tr("上次调试日志")}</span>
              </button>
            ) : null}
          </div>
        );
      },
    },
    {
      title: tr("更新时间"),
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 180,
      render: formatUpdatedAt,
    },
    {
      title: tr("操作"),
      key: 'action',
      width: 210,
      fixed: 'right' as const,
      render: (_: unknown, record: Workflow) => {
        const isDebugging = record.debug_session?.status === 'recording';
        const isBusy = debugLoadingId === record.id;
        return (
          <Space size={8}>
            {isDebugging ? (
              <Button
                size="small"
                tone="warning"
                variant="outline"
                icon={<PauseCircleOutlined />}
                loading={isBusy}
                onClick={() => onStopDebug?.(record)}
              >
                {tr("停止调试")}
              </Button>
            ) : null}
            <Button
              size="small"
              variant="outline"
              tone="info"
              icon={<ApartmentOutlined />}
              onClick={() => openEditor(record.id)}
            >
              {tr("编排")}
            </Button>
            <Dropdown menu={getRuntimeMenu(record)} trigger={['click']} placement="bottomRight">
              <Button iconOnly size="small" icon={<EllipsisOutlined />} aria-label={trf("更多编排操作：__VAR0__", [record.name])} />
            </Dropdown>
          </Space>
        );
      },
    },
  ];

  const runtimeRowSelection = {
    selectedRowKeys,
    preserveSelectedRowKeys: false,
    onChange: setSelectedRowKeys,
  };

  const sourceLabel = runtimeFilters.source === 'unbound'
    ? tr("视频源：未绑定")
    : runtimeFilters.source.startsWith('source:')
      ? trf("视频源：__VAR0__", [sourcesById.get(Number(runtimeFilters.source.slice(7)))?.name || tr("已删除视频源")])
      : '';
  const originLabel = runtimeFilters.origin === 'direct'
    ? tr("来源：自主创建")
    : runtimeFilters.origin.startsWith('template:')
      ? trf("来源：__VAR0__", [templatesById.get(Number(runtimeFilters.origin.slice(9)))?.name || tr("已删除模板")])
      : '';

  return (
    <div className="workflow-workspace">
      <div className="workflow-view-switcher" role="tablist" aria-label={tr("算法编排视图")}>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'runtime'}
          className={`workflow-view-tab ${activeTab === 'runtime' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('runtime')}
        >
          <ApartmentOutlined aria-hidden="true" />
          <span className="workflow-view-tab__label">{tr("运行编排")}</span>
          <span className="workflow-view-tab__count">
            {activeRuntimeCount} / {runtimeWorkflows.length}
          </span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'templates'}
          className={`workflow-view-tab ${activeTab === 'templates' ? 'is-active' : ''}`}
          onClick={() => setActiveTab('templates')}
        >
          <FileTextOutlined aria-hidden="true" />
          <span className="workflow-view-tab__label">{tr("编排模板")}</span>
          <span className="workflow-view-tab__count">{templates.length}</span>
        </button>
      </div>

      {activeTab === 'runtime' ? (
        <section className="workflow-section workflow-section--runtime" role="tabpanel" aria-label={tr("运行编排")}>
          <div className="workflow-section__toolbar workflow-runtime-filters" role="search" aria-label={tr("筛选运行编排")}>
            <Search
              aria-label={tr("搜索运行编排")}
              allowClear
              placeholder={tr("搜索名称或描述")}
              value={runtimeFilters.search}
              onChange={(event) => updateRuntimeFilter('search', event.target.value)}
            />
            <Select
              aria-label={tr("按视频源筛选")}
              showSearch
              optionFilterProp="label"
              value={runtimeFilters.source}
              onChange={(value) => updateRuntimeFilter('source', value)}
              options={[
                { value: 'all', label: tr("全部视频源") },
                { value: 'unbound', label: tr("未绑定视频源") },
                ...videoSources.map((source) => ({ value: `source:${source.id}`, label: `${source.name} · ${source.source_code}` })),
              ]}
            />
            <Select
              aria-label={tr("按来源模板筛选")}
              showSearch
              optionFilterProp="label"
              value={runtimeFilters.origin}
              onChange={(value) => updateRuntimeFilter('origin', value)}
              options={[
                { value: 'all', label: tr("全部创建来源") },
                { value: 'direct', label: tr("自主创建") },
                ...templates.map((template) => ({ value: `template:${template.id}`, label: template.name })),
              ]}
            />
            <Select
              aria-label={tr("按运行状态筛选")}
              value={runtimeFilters.status}
              onChange={(value) => updateRuntimeFilter('status', value)}
              options={[
                { value: 'all', label: tr("全部运行状态") },
                { value: 'active', label: tr("运行中") },
                { value: 'inactive', label: tr("已停用") },
              ]}
            />
            <span className="workflow-results-summary">{tr("显示")} {runtimeRows.length} / {runtimeWorkflows.length} {tr("个编排")}</span>
          </div>

          {filtersActive ? (
            <div className="workflow-active-filters" aria-label={tr("当前筛选条件")}>
              <span>{tr("当前筛选")}</span>
              {runtimeFilters.search.trim() ? (
                <Tag closable onClose={() => updateRuntimeFilter('search', '')}>{tr("关键词：")}{runtimeFilters.search.trim()}</Tag>
              ) : null}
              {sourceLabel ? <Tag closable onClose={() => updateRuntimeFilter('source', 'all')}>{sourceLabel}</Tag> : null}
              {originLabel ? <Tag closable onClose={() => updateRuntimeFilter('origin', 'all')}>{originLabel}</Tag> : null}
              {runtimeFilters.status !== 'all' ? (
                <Tag closable onClose={() => updateRuntimeFilter('status', 'all')}>
                  {tr("状态：")}{runtimeFilters.status === 'active' ? tr("运行中") : tr("已停用")}
                </Tag>
              ) : null}
              <Button type="link" size="small" onClick={clearRuntimeFilters}>{tr("清除全部")}</Button>
            </div>
          ) : null}

          {selectedRowKeys.length > 0 ? (
            <div className="batch-action-bar" role="region" aria-label={tr("批量操作")}>
              <div className="batch-action-bar__selection">
                <span>{tr("已选择")} <strong>{selectedRowKeys.length}</strong> {tr("个编排")}</span>
                {selectedRowKeys.length < selectableFilteredIds.length ? (
                  <Button type="link" size="small" onClick={() => setSelectedRowKeys(selectableFilteredIds)}>
                    {tr("选择筛选出的全部")} {selectableFilteredIds.length} {tr("条")}
                  </Button>
                ) : <span className="batch-action-bar__all">{tr("已选择全部筛选结果")}</span>}
              </div>
              <Space size="small" wrap>
                {onBatchConfig ? <Button variant="solid" size="small" icon={<ControlOutlined />} onClick={() => onBatchConfig(selectedWorkflows)}>{tr("批量配置")}</Button> : null}
                <Button size="small" icon={<PlayCircleOutlined />} onClick={handleBatchActivate}>{tr("批量激活")}</Button>
                <Button size="small" icon={<PauseCircleOutlined />} onClick={handleBatchDeactivate}>{tr("批量停用")}</Button>
                <Button size="small" danger icon={<DeleteOutlined />} onClick={handleBatchDelete}>{tr("批量删除")}</Button>
                <Button size="small" icon={<CloseOutlined />} onClick={() => setSelectedRowKeys([])}>{tr("取消选择")}</Button>
              </Space>
            </div>
          ) : null}

          <Table
            dataSource={runtimeRows}
            columns={runtimeColumns}
            rowKey="id"
            loading={loading}
            rowSelection={runtimeRowSelection}
            scroll={{ x: 1120 }}
            pagination={runtimeRows.length > runtimePageSize ? {
              current: runtimePage,
              pageSize: runtimePageSize,
              showSizeChanger: true,
              showQuickJumper: true,
              showTotal: (total) => trf("共 __VAR0__ 个编排", [total]),
              onChange: (page, size) => {
                setRuntimePage(page);
                setRuntimePageSize(size);
              },
            } : false}
            locale={{
              emptyText: (
                <AppEmptyState
                  compact
                  title={filtersActive ? tr("没有符合条件的运行编排") : tr("暂无运行编排")}
                  description={filtersActive ? tr("调整筛选条件，或清除全部筛选后重试。") : tr("新建普通编排，或从模板应用到视频源。")}
                  action={filtersActive ? <Button onClick={clearRuntimeFilters}>{tr("清除全部筛选")}</Button> : undefined}
                />
              ),
            }}
            className="workflow-table workflow-runtime-table"
          />
        </section>
      ) : (
        <section className="workflow-section workflow-section--templates" role="tabpanel" aria-label={tr("编排模板")}>
          <div className="workflow-section__toolbar workflow-section__toolbar--simple">
            <Search
              aria-label={tr("搜索编排模板")}
              allowClear
              placeholder={tr("搜索模板名称或描述")}
              value={templateSearch}
              onChange={(event) => setTemplateSearch(event.target.value)}
            />
            <span className="workflow-template-hint">{tr("模板不绑定视频源且不会调度，可批量应用到不同视频源。")}</span>
            <span className="workflow-results-summary">{tr("显示")} {templateRows.length} / {templates.length} {tr("个模板")}</span>
          </div>

          <Table
            dataSource={templateRows}
            columns={templateColumns}
            rowKey="id"
            loading={loading}
            scroll={{ x: 860 }}
            pagination={templateRows.length > 10 ? {
              current: templatePage,
              pageSize: 10,
              showTotal: (total) => trf("共 __VAR0__ 个模板", [total]),
              onChange: setTemplatePage,
            } : false}
            locale={{
              emptyText: (
                <AppEmptyState
                  compact
                  title={templateSearch ? tr("没有匹配的编排模板") : tr("暂无编排模板")}
                  description={templateSearch ? tr("尝试其他关键词，或清除当前搜索。") : tr("新建算法编排时选择“编排模板”即可创建。")}
                  action={templateSearch ? <Button onClick={() => setTemplateSearch('')}>{tr("清除搜索")}</Button> : undefined}
                />
              ),
            }}
            className="workflow-table workflow-template-table"
          />
        </section>
      )}
    </div>
  );
};

export default WorkflowTable;
