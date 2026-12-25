import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AuditOutlined,
  DownloadOutlined,
  EyeOutlined,
  ReloadOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import { DatePicker, Descriptions, Input, message, Select, Space, Table, Tag, Tooltip } from 'antd';
import dayjs, { Dayjs } from 'dayjs';
import { history, useIntl, useLocation } from '@umijs/max';
import {
  AppEmptyState,
  AppModal,
  AppToolbar,
  PageHeader,
  StatusBadge,
} from '@/components/common';
import Button from '@/components/common/AppButton';
import { getDateLocale } from '@/i18n/tr';
import {
  AuditLogActionOption,
  AuditLogItem,
  exportAuditLogsCsv,
  getAuditLogs,
} from '@/services/api';
import './index.css';

const { RangePicker } = DatePicker;

const DEFAULT_PAGE_SIZE = 20;

interface AuditFilters {
  keyword: string;
  action: string;
  status: string;
  start: string;
  end: string;
  page: number;
  pageSize: number;
}

function parseFiltersFromSearch(search: string): AuditFilters {
  const params = new URLSearchParams(search);
  const page = Math.max(1, Number(params.get('page')) || 1);
  const pageSize = Math.min(100, Math.max(10, Number(params.get('page_size')) || DEFAULT_PAGE_SIZE));
  return {
    keyword: params.get('q') || '',
    action: params.get('action') || '',
    status: params.get('status') || '',
    start: params.get('start') || '',
    end: params.get('end') || '',
    page,
    pageSize,
  };
}

function buildSearchFromFilters(filters: AuditFilters): string {
  const params = new URLSearchParams();
  if (filters.keyword.trim()) params.set('q', filters.keyword.trim());
  if (filters.action) params.set('action', filters.action);
  if (filters.status) params.set('status', filters.status);
  if (filters.start) params.set('start', filters.start);
  if (filters.end) params.set('end', filters.end);
  if (filters.page > 1) params.set('page', String(filters.page));
  if (filters.pageSize !== DEFAULT_PAGE_SIZE) params.set('page_size', String(filters.pageSize));
  const qs = params.toString();
  return qs ? `?${qs}` : '';
}

export default function AuditLogsPage() {
  const intl = useIntl();
  const t = (id: string, values?: Record<string, any>) => intl.formatMessage({ id }, values);
  const location = useLocation();

  const filters = useMemo(() => parseFiltersFromSearch(location.search), [location.search]);
  const [keywordInput, setKeywordInput] = useState(filters.keyword);
  const [items, setItems] = useState<AuditLogItem[]>([]);
  const [actions, setActions] = useState<AuditLogActionOption[]>([]);
  const [total, setTotal] = useState(0);
  const [summary, setSummary] = useState({ total: 0, success: 0, failure: 0 });
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [selectedRecord, setSelectedRecord] = useState<AuditLogItem | null>(null);

  useEffect(() => {
    setKeywordInput(filters.keyword);
  }, [filters.keyword]);

  const updateFilters = useCallback(
    (patch: Partial<AuditFilters>) => {
      const next: AuditFilters = {
        ...filters,
        ...patch,
      };
      const nextSearch = buildSearchFromFilters(next);
      if (nextSearch !== location.search) {
        history.replace(`${location.pathname}${nextSearch}`);
      }
    },
    [filters, location.pathname, location.search],
  );

  const fetchLogs = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getAuditLogs({
        page: filters.page,
        page_size: filters.pageSize,
        keyword: filters.keyword || undefined,
        action: filters.action || undefined,
        status: filters.status || undefined,
        start_time: filters.start || undefined,
        end_time: filters.end || undefined,
      });
      if (data?.success) {
        setItems(data.items || []);
        setTotal(data.total || 0);
        setSummary(data.summary || { total: 0, success: 0, failure: 0 });
        if (Array.isArray(data.actions) && data.actions.length > 0) {
          setActions(data.actions);
        }
      }
    } catch {
      message.error(t('audit.loadFailed'));
    } finally {
      setLoading(false);
    }
  }, [filters]);

  useEffect(() => {
    fetchLogs();
  }, [fetchLogs]);

  const actionLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of actions) {
      map.set(item.code, intl.locale === 'en-US' ? item.label_en : item.label_zh);
    }
    return map;
  }, [actions, intl.locale]);

  const resolveActionLabel = (code: string) => actionLabelMap.get(code) || code;

  const hasActiveFilters = Boolean(
    filters.keyword || filters.action || filters.status || filters.start || filters.end,
  );

  const handleReset = () => {
    setKeywordInput('');
    updateFilters({
      keyword: '',
      action: '',
      status: '',
      start: '',
      end: '',
      page: 1,
    });
  };

  const handleRangeChange = (dates: [Dayjs | null, Dayjs | null] | null) => {
    if (!dates || (!dates[0] && !dates[1])) {
      updateFilters({ start: '', end: '', page: 1 });
      return;
    }
    updateFilters({
      start: dates[0] ? dates[0].startOf('day').toISOString() : '',
      end: dates[1] ? dates[1].endOf('day').toISOString() : '',
      page: 1,
    });
  };

  const handleExport = async () => {
    setExporting(true);
    try {
      await exportAuditLogsCsv({
        keyword: filters.keyword || undefined,
        action: filters.action || undefined,
        status: filters.status || undefined,
        start_time: filters.start || undefined,
        end_time: filters.end || undefined,
      });
      message.success(t('audit.exportSuccess'));
    } catch {
      message.error(t('audit.exportFailed'));
    } finally {
      setExporting(false);
    }
  };

  const rangeValue: [Dayjs, Dayjs] | null =
    filters.start && filters.end ? [dayjs(filters.start), dayjs(filters.end)] : null;

  const columns = [
    {
      title: t('audit.col.time'),
      dataIndex: 'created_at',
      width: 186,
      render: (value: string | null) => (
        <span className="audit-logs-page__mono">
          {value ? new Date(value).toLocaleString(getDateLocale()) : '-'}
        </span>
      ),
    },
    {
      title: t('audit.col.actor'),
      dataIndex: 'actor_username',
      width: 150,
      render: (username: string, record: AuditLogItem) => (
        <Space size={6} wrap>
          <span className="audit-logs-page__actor">{username || '-'}</span>
          {record.actor_role ? (
            <Tag>{record.actor_role === 'admin' ? t('audit.role.admin') : t('audit.role.user')}</Tag>
          ) : null}
        </Space>
      ),
    },
    {
      title: t('audit.col.action'),
      dataIndex: 'action',
      width: 170,
      render: (code: string) => (
        <span className="audit-logs-page__action">
          <strong>{resolveActionLabel(code)}</strong>
          <code>{code}</code>
        </span>
      ),
    },
    {
      title: t('audit.col.target'),
      dataIndex: 'target_name',
      ellipsis: { showTitle: false },
      render: (name: string, record: AuditLogItem) => {
        const display = name || record.target_id || '-';
        return (
          <Tooltip title={display}>
            <span className="audit-logs-page__target">{display}</span>
          </Tooltip>
        );
      },
    },
    {
      title: t('audit.col.status'),
      dataIndex: 'status',
      width: 110,
      render: (status: string) => (
        <StatusBadge
          status={status === 'success' ? 'ENABLED' : 'ERROR'}
          size="small"
          text={status === 'success' ? t('audit.status.success') : t('audit.status.failure')}
        />
      ),
    },
    {
      title: t('audit.col.ip'),
      dataIndex: 'client_ip',
      width: 145,
      render: (ip: string) => (
        <span className="audit-logs-page__mono">{ip || '-'}</span>
      ),
    },
    {
      title: t('audit.col.operations'),
      width: 100,
      render: (_: any, record: AuditLogItem) => (
        <Button
          variant="text"
          tone="info"
          size="small"
          icon={<EyeOutlined />}
          onClick={() => setSelectedRecord(record)}
        >
          {t('audit.detailAction')}
        </Button>
      ),
    },
  ];

  return (
    <div className="audit-logs-page">
      <PageHeader
        icon={<AuditOutlined />}
        eyebrow="SECURITY AUDIT"
        title={t('audit.title')}
        subtitle={t('audit.subtitle')}
        count={total}
        countLabel={t('audit.countLabel')}
        extra={(
          <Button
            variant="solid"
            icon={<DownloadOutlined />}
            loading={exporting}
            onClick={handleExport}
          >
            {t('audit.exportCsv')}
          </Button>
        )}
      />

      <AppToolbar
        className="audit-logs-page__toolbar"
        summary={(
          <div className="audit-logs-page__summary">
            <span>
              {t('audit.summaryTotal')}{' '}
              <strong className="audit-logs-page__mono">{summary.total}</strong>
            </span>
            <span className="audit-logs-page__summary-success">
              {t('audit.status.success')}{' '}
              <strong className="audit-logs-page__mono">{summary.success}</strong>
            </span>
            <span className="audit-logs-page__summary-failure">
              {t('audit.status.failure')}{' '}
              <strong className="audit-logs-page__mono">{summary.failure}</strong>
            </span>
          </div>
        )}
        actions={(
          <Space size={8}>
            {hasActiveFilters ? (
              <Button variant="outline" onClick={handleReset}>
                {t('audit.resetFilters')}
              </Button>
            ) : null}
            <Button
              variant="outline"
              icon={<ReloadOutlined />}
              onClick={fetchLogs}
              loading={loading}
              aria-label={t('audit.refresh')}
            >
              {t('audit.refresh')}
            </Button>
          </Space>
        )}
      >
        <Input
          allowClear
          className="audit-logs-page__search"
          prefix={<SearchOutlined />}
          placeholder={t('audit.searchPlaceholder')}
          value={keywordInput}
          onChange={(e) => {
            const val = e.target.value;
            setKeywordInput(val);
            if (!val) {
              updateFilters({ keyword: '', page: 1 });
            }
          }}
          onPressEnter={() => updateFilters({ keyword: keywordInput, page: 1 })}
        />

        <Select
          allowClear
          className="audit-logs-page__select"
          placeholder={t('audit.actionPlaceholder')}
          value={filters.action || undefined}
          onChange={(value) => updateFilters({ action: value || '', page: 1 })}
          options={actions.map((item) => ({
            value: item.code,
            label: intl.locale === 'en-US' ? item.label_en : item.label_zh,
          }))}
        />

        <Select
          allowClear
          className="audit-logs-page__status-select"
          placeholder={t('audit.statusPlaceholder')}
          value={filters.status || undefined}
          onChange={(value) => updateFilters({ status: value || '', page: 1 })}
          options={[
            { value: 'success', label: t('audit.status.success') },
            { value: 'failure', label: t('audit.status.failure') },
          ]}
        />

        <RangePicker
          value={rangeValue}
          onChange={handleRangeChange}
          allowClear
        />
      </AppToolbar>

      <Table
        columns={columns}
        dataSource={items}
        rowKey="id"
        loading={loading}
        scroll={{ x: 960 }}
        pagination={{
          current: filters.page,
          pageSize: filters.pageSize,
          total,
          showSizeChanger: true,
          pageSizeOptions: ['20', '50', '100'],
          showTotal: (count) => t('audit.paginationTotal', { count }),
          onChange: (page, pageSize) => updateFilters({ page, pageSize }),
        }}
        locale={{
          emptyText: (
            <AppEmptyState
              compact
              title={t('audit.emptyTitle')}
              description={hasActiveFilters ? t('audit.emptyFiltered') : t('audit.emptyDefault')}
            />
          ),
        }}
      />

      <AppModal
        kind="detail"
        size="md"
        open={Boolean(selectedRecord)}
        title={t('audit.detailTitle')}
        description={
          selectedRecord
            ? `${resolveActionLabel(selectedRecord.action)} · #${selectedRecord.id}`
            : undefined
        }
        onCancel={() => setSelectedRecord(null)}
        footer={[
          <Button key="close" onClick={() => setSelectedRecord(null)}>
            {t('audit.close')}
          </Button>,
        ]}
      >
        {selectedRecord ? (
          <div className="audit-logs-page__detail">
            <Descriptions column={1} bordered size="small">
              <Descriptions.Item label={t('audit.col.time')}>
                <span className="audit-logs-page__mono">
                  {selectedRecord.created_at
                    ? new Date(selectedRecord.created_at).toLocaleString(getDateLocale())
                    : '-'}
                </span>
              </Descriptions.Item>
              <Descriptions.Item label={t('audit.col.actor')}>
                {selectedRecord.actor_username}
                {selectedRecord.actor_role ? ` (${selectedRecord.actor_role})` : ''}
              </Descriptions.Item>
              <Descriptions.Item label={t('audit.col.action')}>
                {resolveActionLabel(selectedRecord.action)} (<code>{selectedRecord.action}</code>)
              </Descriptions.Item>
              <Descriptions.Item label={t('audit.col.status')}>
                <StatusBadge
                  status={selectedRecord.status === 'success' ? 'ENABLED' : 'ERROR'}
                  size="small"
                  text={
                    selectedRecord.status === 'success'
                      ? t('audit.status.success')
                      : t('audit.status.failure')
                  }
                />
              </Descriptions.Item>
              <Descriptions.Item label={t('audit.col.target')}>
                {[selectedRecord.target_type, selectedRecord.target_name || selectedRecord.target_id]
                  .filter(Boolean)
                  .join(' / ') || '-'}
              </Descriptions.Item>
              <Descriptions.Item label={t('audit.col.ip')}>
                <span className="audit-logs-page__mono">{selectedRecord.client_ip || '-'}</span>
              </Descriptions.Item>
              <Descriptions.Item label="User-Agent">
                <span className="audit-logs-page__ua">{selectedRecord.user_agent || '-'}</span>
              </Descriptions.Item>
            </Descriptions>

            <div className="audit-logs-page__detail-json">
              <div className="audit-logs-page__detail-json-label">{t('audit.detailPayload')}</div>
              <pre>{JSON.stringify(selectedRecord.details || {}, null, 2)}</pre>
            </div>
          </div>
        ) : null}
      </AppModal>
    </div>
  );
}
