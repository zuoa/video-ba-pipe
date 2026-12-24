import { tr } from '@/i18n/tr';
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Row, Col, message, Space, Select, Spin } from 'antd';
import { useLocation, useNavigate } from 'umi';
import Button from '@/components/common/AppButton';
import { ArrowLeftOutlined, ExperimentOutlined, ReloadOutlined } from '@ant-design/icons';
import { getVideoSources, getWorkflows, getWorkflowTestResults } from '@/services/api';
import { AppToolbar, PageHeader } from '@/components/common';
import { Alert, Task, Workflow } from '../alerts/types';
import AlertCard from '../alerts/components/AlertCard';
import AlertDetailModal from '../alerts/components/AlertDetailModal';
import PaginationBar from '../alerts/components/PaginationBar';
import EmptyState from '../alerts/components/EmptyState';
import './index.css';

const parseTestResultsStateFromSearch = (search: string) => {
  const query = new URLSearchParams(search);
  const rawFrom = query.get('from') || '';
  return {
    returnSearch: rawFrom.startsWith('?') ? rawFrom : '',
    workflowId: query.get('workflow_id') || undefined,
    mediaType: query.get('media_type') || undefined,
    timeRange: query.get('time_range') || '7d',
  };
};

const buildTestResultsSearch = (
  workflowId: string | undefined,
  mediaType: string | undefined,
  timeRange: string,
  returnSearch: string,
) => {
  const params = new URLSearchParams();
  if (workflowId) params.set('workflow_id', workflowId);
  if (mediaType) params.set('media_type', mediaType);
  if (timeRange && timeRange !== '7d') params.set('time_range', timeRange);
  if (returnSearch) params.set('from', returnSearch);
  return params.toString() ? `?${params.toString()}` : '';
};

const WorkflowTestResultsPage: React.FC = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const initialState = useMemo(() => parseTestResultsStateFromSearch(location.search), []);
  const lastSyncedSearchRef = useRef(location.search);

  const [returnSearch, setReturnSearch] = useState(initialState.returnSearch);
  const [records, setRecords] = useState<Alert[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [workflows, setWorkflows] = useState<Workflow[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [workflowId, setWorkflowId] = useState<string | undefined>(initialState.workflowId);
  const [mediaType, setMediaType] = useState<string | undefined>(initialState.mediaType);
  const [timeRange, setTimeRange] = useState<string>(initialState.timeRange);
  const [detailVisible, setDetailVisible] = useState(false);
  const [selectedRecordIndex, setSelectedRecordIndex] = useState(0);

  const [pagination, setPagination] = useState({
    page: 1,
    per_page: 20,
    total: 0,
  });

  useEffect(() => {
    if (location.search === lastSyncedSearchRef.current) return;
    const next = parseTestResultsStateFromSearch(location.search);
    const canonical = buildTestResultsSearch(
      next.workflowId,
      next.mediaType,
      next.timeRange,
      next.returnSearch,
    );
    lastSyncedSearchRef.current = canonical;
    setReturnSearch(next.returnSearch);
    setWorkflowId(next.workflowId);
    setMediaType(next.mediaType);
    setTimeRange(next.timeRange);
    setPagination((prev) => ({ ...prev, page: 1 }));
    if (canonical !== location.search) {
      navigate(`${location.pathname}${canonical}`, { replace: true });
    }
  }, [location.pathname, location.search, navigate]);

  useEffect(() => {
    const nextSearch = buildTestResultsSearch(workflowId, mediaType, timeRange, returnSearch);
    if (nextSearch !== lastSyncedSearchRef.current) {
      lastSyncedSearchRef.current = nextSearch;
      navigate(`${location.pathname}${nextSearch}`, { replace: true });
    }
  }, [workflowId, mediaType, timeRange, returnSearch, location.pathname, navigate]);

  const formatLocalDateTime = (date: Date) => {
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  };

  const buildTimeRangeParams = useCallback(() => {
    if (!timeRange || timeRange === 'all') {
      return {};
    }

    const now = new Date();
    let startTime = new Date(now.getTime() - 7 * 24 * 60 * 60 * 1000);

    if (timeRange === '24h') {
      startTime = new Date(now.getTime() - 24 * 60 * 60 * 1000);
    } else if (timeRange === '30d') {
      startTime = new Date(now.getTime() - 30 * 24 * 60 * 60 * 1000);
    }

    return {
      start_time: formatLocalDateTime(startTime),
      end_time: formatLocalDateTime(now),
    };
  }, [timeRange]);

  const loadBaseData = useCallback(async () => {
    try {
      const [taskData, workflowData] = await Promise.all([
        getVideoSources(),
        getWorkflows(),
      ]);
      setTasks(taskData || []);
      setWorkflows(workflowData || []);
    } catch (error: any) {
      message.error(tr("加载测试结果基础数据失败: ") + error.message);
    }
  }, []);

  const loadRecords = useCallback(async (options?: { silent?: boolean }) => {
    const silent = Boolean(options?.silent);
    if (!silent) {
      setRefreshing(true);
    }
    try {
      const params: any = {
        page: pagination.page,
        per_page: pagination.per_page,
        ...buildTimeRangeParams(),
      };

      if (workflowId) {
        params.workflow_id = workflowId;
      }

      if (mediaType) {
        params.media_type = mediaType;
      }

      const response = await getWorkflowTestResults(params);

      const normalized: Alert[] = (response.data || []).map((item: any) => ({
        ...item,
        alert_type: item.success ? item.alert_type : 'error',
      }));

      setRecords(normalized);
      setPagination(prev => ({
        ...prev,
        total: response.pagination?.total || 0,
        page: response.pagination?.page || 1,
        per_page: response.pagination?.per_page || 20,
      }));
    } catch (error: any) {
      if (!silent) {
        message.error(tr("加载测试结果失败: ") + error.message);
        setRecords([]);
      }
    } finally {
      setLoading(false);
      if (!silent) {
        setRefreshing(false);
      }
    }
  }, [pagination.page, pagination.per_page, workflowId, mediaType, buildTimeRangeParams]);

  useEffect(() => {
    loadBaseData();
  }, [loadBaseData]);

  useEffect(() => {
    loadRecords();
  }, [loadRecords]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        loadRecords({ silent: true });
      }
    }, 30000);

    return () => window.clearInterval(timer);
  }, [loadRecords]);

  const showDetail = (recordId: number) => {
    const index = records.findIndex(a => a.id === recordId);
    if (index !== -1) {
      setSelectedRecordIndex(index);
      setDetailVisible(true);
    }
  };

  const handleNavigate = (direction: 'prev' | 'next') => {
    if (direction === 'prev' && selectedRecordIndex > 0) {
      setSelectedRecordIndex(selectedRecordIndex - 1);
    } else if (direction === 'next' && selectedRecordIndex < records.length - 1) {
      setSelectedRecordIndex(selectedRecordIndex + 1);
    }
  };

  const hasActiveFilters = Boolean(workflowId || mediaType || timeRange !== '7d');
  const clearFilters = () => {
    setWorkflowId(undefined);
    setMediaType(undefined);
    setTimeRange('7d');
    setPagination(prev => ({ ...prev, page: 1 }));
  };

  const selectedRecord = records[selectedRecordIndex];
  const needsPagination = pagination.total > pagination.per_page;

  return (
    <div className="workflow-test-results-page">
      <PageHeader
        icon={<ExperimentOutlined />}
        eyebrow="TEST RUNS"
        title={tr("编排测试结果")}
        subtitle={tr("测试数据独立存储，不计入告警中心统计")}
        count={pagination.total}
        countLabel={tr("条测试记录")}
        extra={(
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(`/workflows${returnSearch}`)}>
            {tr("返回算法编排")}
          </Button>
        )}
      />

      <AppToolbar
        className="workflow-test-filter-toolbar"
        actions={(
          <Space size={8}>
            {hasActiveFilters ? (
              <Button variant="text" onClick={clearFilters}>
                {tr("清空筛选")}
              </Button>
            ) : null}
            <Button
              icon={<ReloadOutlined />}
              loading={refreshing}
              onClick={() => loadRecords()}
            >
              {tr("刷新")}
            </Button>
          </Space>
        )}
      >
        <Space size="middle" wrap>
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            aria-label={tr("筛选工作流")}
            placeholder={tr("筛选工作流")}
            style={{ width: 220 }}
            value={workflowId}
            onChange={(value) => {
              setWorkflowId(value);
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            options={workflows.map(w => ({ label: w.name, value: String(w.id) }))}
          />

          <Select
            allowClear
            aria-label={tr("输入类型")}
            placeholder={tr("输入类型")}
            style={{ width: 160 }}
            value={mediaType}
            onChange={(value) => {
              setMediaType(value);
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            options={[
              { label: tr("图片测试"), value: 'image' },
              { label: tr("视频测试"), value: 'video' },
            ]}
          />

          <Select
            aria-label={tr("时间范围")}
            style={{ width: 160 }}
            value={timeRange}
            onChange={(value) => {
              setTimeRange(value);
              setPagination(prev => ({ ...prev, page: 1 }));
            }}
            options={[
              { label: tr("近24小时"), value: '24h' },
              { label: tr("近7天"), value: '7d' },
              { label: tr("近30天"), value: '30d' },
              { label: tr("全部时间"), value: 'all' },
            ]}
          />
        </Space>
      </AppToolbar>

      {needsPagination && (
        <PaginationBar
          current={pagination.page}
          pageSize={pagination.per_page}
          total={pagination.total}
          onChange={(page, pageSize) => {
            setPagination(prev => ({ ...prev, page, per_page: pageSize || prev.per_page }));
          }}
          position="top"
        />
      )}

      {loading && records.length === 0 ? (
        <div className="workflow-test-loading">
          <Spin size="large" />
        </div>
      ) : records.length === 0 ? (
        <EmptyState type="testResults" onRefresh={() => loadRecords()} />
      ) : (
        <Row gutter={[16, 16]}>
          {records.map(record => (
            <Col key={record.id} xs={24} sm={12} lg={8} xl={6}>
              <AlertCard
                alert={record}
                task={tasks.find(t => t.id === record.task_id)}
                onClick={() => showDetail(record.id)}
              />
            </Col>
          ))}
        </Row>
      )}

      {needsPagination && (
        <PaginationBar
          current={pagination.page}
          pageSize={pagination.per_page}
          total={pagination.total}
          onChange={(page, pageSize) => {
            setPagination(prev => ({ ...prev, page, per_page: pageSize || prev.per_page }));
          }}
          position="bottom"
        />
      )}

      <AlertDetailModal
        visible={detailVisible}
        alert={selectedRecord || null}
        tasks={tasks}
        currentIndex={selectedRecordIndex}
        total={records.length}
        onClose={() => setDetailVisible(false)}
        onNavigate={handleNavigate}
      />
    </div>
  );
};

export default WorkflowTestResultsPage;
