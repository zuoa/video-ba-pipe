import { useEffect, useMemo, useRef, useState } from 'react';
import { history, Link, useIntl, useModel, useSearchParams } from '@umijs/max';
import { Alert, Avatar, Button, DatePicker, Dropdown, message, Segmented, Select, Tooltip } from 'antd';
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  CalendarOutlined,
  CheckOutlined,
  CloseOutlined,
  DownOutlined,
  EditOutlined,
  ExportOutlined,
  FilterOutlined,
  IdcardOutlined,
  ImportOutlined,
  InfoCircleOutlined,
  ReloadOutlined,
  RightOutlined,
  RiseOutlined,
  SettingOutlined,
  TeamOutlined,
  UserOutlined,
} from '@ant-design/icons';
import dayjs from 'dayjs';
import LicenseBanner from '@/components/LicenseBanner';
import { getDateLocale, tr, trf } from '@/i18n/tr';
import {
  getFlowRegions,
  getFlowSettings,
  getFlowSummary,
  getFlowWorkflows,
  updateFlowSettings,
  type FlowDedupConfig,
  type FlowDedupRuntime,
  type FlowRegionSettings,
  type FlowSettings,
  type FlowSummary,
  type FlowWorkflow,
} from '@/services/people-flow';
import { clearAuthStorage, LOGIN_PATH } from '@/utils/auth';
import DedupSettingsModal from './DedupSettingsModal';
import FlowChart, { hourLabel, type FlowPoint } from './FlowChart';
import FlowDedupGallery from './FlowDedupGallery';
import FlowPhotoWall from './FlowPhotoWall';
import FlowRegionsModal from './FlowRegionsModal';
import { FlowHeatmap, GateDistribution } from './FlowReports';
import './index.css';

const EMPTY_GATES: FlowSummary['gates'] = [];
const REFRESH_MS = 5000;
const TIMEZONE = 'Asia/Shanghai';
const MAX_TITLE_LENGTH = 60;
const ALL_REGIONS = 'all';
const LEGACY_WORKFLOWS = 'legacy';

function todayInReportTimezone() {
  return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
}

function useSummary(date: string, selected: FlowWorkflow[], live: boolean, revision: number) {
  const [result, setResult] = useState<{ key: string; summary?: FlowSummary; error: boolean }>();
  const ids = useMemo(() => selected.map((workflow) => workflow.id).sort((a, b) => a - b).join(','), [selected]);
  const key = `${date}/${ids}`;

  useEffect(() => {
    if (!ids) return;
    const controller = new AbortController();
    const workflowIds = ids.split(',').map(Number);
    let timer: number;

    async function refresh() {
      if (!live || !document.hidden) {
        try {
          const summary = await getFlowSummary(date, workflowIds, controller.signal);
          if (controller.signal.aborted) return;
          setResult({ key, summary, error: false });
        } catch {
          if (controller.signal.aborted) return;
          setResult((last) => ({ key, summary: last?.key === key ? last.summary : undefined, error: true }));
        }
      }
      if (live) timer = window.setTimeout(refresh, REFRESH_MS);
    }

    refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [date, ids, key, live, revision]);

  return result?.key === key ? result : undefined;
}

function dailyMetrics(summary?: FlowSummary) {
  const points: FlowPoint[] = [];
  let entered = 0;
  let exited = 0;
  let peak = 0;
  let peakHour = 0;
  if (summary) {
    const counts = new Map(summary.hours.map((hour) => [hour.start, hour]));
    const dedupHours = new Map((summary.dedup?.hours ?? []).map((hour) => [hour.start, hour]));
    let lastCumulativeUv = 0;
    for (let hour = 0; hour < 24; hour += 1) {
      const start = summary.day_start + hour * 3600;
      if (start >= summary.end) break;
      const in_count = counts.get(start)?.in_count ?? 0;
      const out_count = counts.get(start)?.out_count ?? 0;
      entered += in_count;
      exited += out_count;
      const occupancy = Math.max(0, entered - exited);
      if (occupancy > peak) {
        peak = occupancy;
        peakHour = hour;
      }
      const uvBucket = dedupHours.get(start);
      const new_visitors = uvBucket?.new_visitors ?? 0;
      const cumulative_uv = uvBucket ? uvBucket.cumulative_uv : lastCumulativeUv;
      lastCumulativeUv = cumulative_uv;
      points.push({ hour, in_count, out_count, occupancy, new_visitors, cumulative_uv });
    }
  }
  return { points, entered, exited, peak, peakHour, occupancy: Math.max(0, entered - exited) };
}

function FlowLegend({ mode = 'flow' }: { mode?: 'flow' | 'occupancy' | 'uv' }) {
  return <div className="people-flow__legend">
    {mode === 'uv' ? <>
      <span><i className="people-flow__dot is-uv-bar" />{tr('每小时首次进入')}</span>
      <span><i className="people-flow__dot is-uv" />{tr('当日累计去重进入')}</span>
    </> : mode === 'occupancy' ? (
      <span><i className="people-flow__dot is-occupancy" />{tr('估算在场')}</span>
    ) : <>
      <span><i className="people-flow__dot is-in" />{tr('进入人次')}</span>
      <span><i className="people-flow__dot is-out" />{tr('离开人次')}</span>
    </>}
  </div>;
}

function AccountMenu() {
  const { initialState } = useModel('@@initialState');
  const { formatMessage } = useIntl();
  const user = initialState?.currentUser;
  return (
    <Dropdown trigger={['click']} menu={{ items: [
      { key: 'dashboard', label: <Link to="/dashboard">{tr('返回控制台')}</Link> },
      { key: 'workflows', label: <Link to="/workflows">{formatMessage({ id: 'nav.workflows' })}</Link> },
      { type: 'divider' },
      { key: 'logout', label: formatMessage({ id: 'nav.logout' }), onClick: () => {
        clearAuthStorage();
        history.replace(LOGIN_PATH);
      } },
    ] }}>
      <button className="people-flow__account" type="button" aria-haspopup="menu">
        <Avatar icon={<UserOutlined />} size={30} />
        <span>{user?.role === 'admin' ? tr('管理员') : user?.username || tr('账户')}</span>
        <DownOutlined className="people-flow__chevron" />
      </button>
    </Dropdown>
  );
}

function EditableTitle({
  customTitle,
  canEdit,
  onSave,
}: {
  customTitle: string;
  canEdit: boolean;
  onSave: (nextTitle: string) => Promise<void>;
}) {
  const defaultTitle = tr('智能客流监测');
  const displayTitle = customTitle || defaultTitle;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [saving, setSaving] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const previous = document.title;
    document.title = displayTitle;
    return () => {
      document.title = previous;
    };
  }, [displayTitle]);

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing]);

  function startEdit() {
    if (!canEdit) return;
    setDraft(customTitle || defaultTitle);
    setEditing(true);
  }

  function cancelEdit() {
    if (saving) return;
    setEditing(false);
  }

  async function submitEdit(event: React.FormEvent) {
    event.preventDefault();
    if (saving) return;
    const normalized = draft.trim().replace(/\s+/g, ' ');
    const nextValue = normalized === defaultTitle ? '' : normalized;
    if (nextValue === customTitle) {
      setEditing(false);
      return;
    }
    setSaving(true);
    try {
      await onSave(nextValue);
      setEditing(false);
    } finally {
      setSaving(false);
    }
  }

  if (editing) {
    return (
      <form className="people-flow__title people-flow__title-editor" onSubmit={submitEdit}>
        <input
          ref={inputRef}
          type="text"
          maxLength={MAX_TITLE_LENGTH}
          value={draft}
          disabled={saving}
          placeholder={defaultTitle}
          aria-label={tr('页面标题')}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.preventDefault();
              cancelEdit();
            }
          }}
        />
        <button
          type="submit"
          className="people-flow__title-action is-confirm"
          disabled={saving}
          aria-label={tr('保存标题')}
          title={tr('保存标题')}
        >
          <CheckOutlined />
        </button>
        <button
          type="button"
          className="people-flow__title-action"
          disabled={saving}
          aria-label={tr('取消编辑')}
          title={tr('取消编辑')}
          onClick={cancelEdit}
        >
          <CloseOutlined />
        </button>
      </form>
    );
  }

  return (
    <div className="people-flow__title">
      {canEdit ? (
        <button
          type="button"
          className="people-flow__title-trigger"
          title={tr('点击修改页面标题')}
          onClick={startEdit}
        >
          <h1>{displayTitle}</h1>
          <EditOutlined className="people-flow__title-icon" aria-hidden="true" />
        </button>
      ) : (
        <h1 title={displayTitle}>{displayTitle}</h1>
      )}
    </div>
  );
}

export default function PeopleFlowPage() {
  const { initialState } = useModel('@@initialState');
  const [search, setSearch] = useSearchParams();
  const [workflows, setWorkflows] = useState<FlowWorkflow[]>();
  const [workflowError, setWorkflowError] = useState(false);
  const [regionSettings, setRegionSettings] = useState<FlowRegionSettings>();
  const [regionError, setRegionError] = useState(false);
  const [editingRegions, setEditingRegions] = useState<FlowRegionSettings>();
  const regionRequest = useRef<AbortController>();
  const [customTitle, setCustomTitle] = useState('');
  const [canEditTitle, setCanEditTitle] = useState(initialState?.currentUser?.role === 'admin');
  const [dedupConfig, setDedupConfig] = useState<FlowDedupConfig>();
  const [dedupRuntime, setDedupRuntime] = useState<FlowDedupRuntime>();
  const [editingDedup, setEditingDedup] = useState(false);
  const [galleryScope, setGalleryScope] = useState<{ date: string; workflows: FlowWorkflow[] }>();
  const galleryTrigger = useRef<HTMLButtonElement>(null);
  const [revision, setRevision] = useState(0);
  const [today, setToday] = useState(todayInReportTimezone);
  const [selectedDate, setSelectedDate] = useState<string>();
  const [trend, setTrend] = useState<'flow' | 'occupancy' | 'uv'>('flow');
  const legacySelection = search.has('region') ? null : search.get('workflows');
  const userId = initialState?.currentUser?.id;
  const regionStorageKey = userId == null ? null : `people-flow:region:v1:${userId}`;
  const requestedRegion = useMemo(() => {
    const region = search.get('region');
    if (region) return region;
    try {
      return regionStorageKey ? window.localStorage.getItem(regionStorageKey) : null;
    } catch {
      return null;
    }
  }, [regionStorageKey, search]);
  const currentRegion = regionSettings?.regions.find(({ id }) => id === requestedRegion);
  const selectedRegion = legacySelection !== null ? LEGACY_WORKFLOWS : currentRegion?.id ?? ALL_REGIONS;
  const date = selectedDate ?? today;
  const live = date === today;
  const locale = getDateLocale();
  const numbers = useMemo(() => new Intl.NumberFormat(locale), [locale]);
  const formatChange = useMemo(() => new Intl.NumberFormat(locale, { style: 'percent', signDisplay: 'exceptZero', maximumFractionDigits: 1 }), [locale]);
  const formatRate = useMemo(() => new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 1 }), [locale]);

  useEffect(() => {
    const timer = window.setInterval(() => setToday(todayInReportTimezone()), REFRESH_MS);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    getFlowSettings(controller.signal)
      .then((settings) => {
        if (controller.signal.aborted) return;
        setCustomTitle(settings.title || '');
        setCanEditTitle(Boolean(settings.can_edit));
        if (settings.dedup) setDedupConfig(settings.dedup);
        if (settings.dedup_runtime) setDedupRuntime(settings.dedup_runtime);
      })
      .catch(() => {
        // Keep default title on transient error
      });
    return () => controller.abort();
  }, [revision]);

  useEffect(() => {
    const controller = new AbortController();
    getFlowWorkflows(controller.signal).then(({ workflows: available }) => {
      if (controller.signal.aborted) return;
      setWorkflows(available);
      setWorkflowError(false);
    }).catch(() => {
      if (!controller.signal.aborted) setWorkflowError(true);
    });
    return () => controller.abort();
  }, [revision]);

  useEffect(() => {
    const controller = new AbortController();
    regionRequest.current = controller;
    getFlowRegions(controller.signal).then((settings) => {
      if (controller.signal.aborted) return;
      setRegionSettings(settings);
      setRegionError(false);
    }).catch(() => {
      if (!controller.signal.aborted) setRegionError(true);
    });
    return () => controller.abort();
  }, [revision]);

  const selected = useMemo(() => {
    if (!workflows) return [];
    if (legacySelection === null && !regionSettings) return [];
    if (legacySelection === null && !regionSettings?.configured) return workflows;
    const ids = new Set(legacySelection !== null
      ? legacySelection.split(',').map(Number)
      : currentRegion?.workflow_ids ?? regionSettings?.regions.flatMap(({ workflow_ids }) => workflow_ids));
    return workflows.filter(({ id }) => ids.has(id));
  }, [workflows, legacySelection, regionSettings, currentRegion]);

  const result = useSummary(date, selected, live, revision);
  const summary = result?.summary;
  const dedup = summary?.dedup;
  const showDedup = Boolean(
    dedupConfig?.enabled ||
      dedup?.enabled ||
      (dedup?.unique_visitors ?? 0) > 0 ||
      (dedup?.pending_count ?? 0) > 0,
  );
  const metrics = useMemo(() => dailyMetrics(summary), [summary]);

  useEffect(() => {
    if (!showDedup && trend === 'uv') {
      setTrend('flow');
    }
  }, [showDedup, trend]);
  const filtersReady = Boolean(workflows && (regionSettings || legacySelection !== null));
  const loading = !workflowError && !regionError && !result?.error && (!filtersReady || (!!selected.length && !summary));
  const refreshedAt = summary ? new Intl.DateTimeFormat(locale, { timeZone: TIMEZONE, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(summary.updated_at * 1000) : '';

  function changeRegion(id: string) {
    if (id === LEGACY_WORKFLOWS) return;
    try {
      if (regionStorageKey) window.localStorage.setItem(regionStorageKey, id);
    } catch {
      // The URL still retains the selection when browser storage is unavailable.
    }
    const next = new URLSearchParams(search);
    next.delete('workflows');
    next.set('region', id);
    setSearch(next, { replace: true });
  }

  function saveRegions(saved: FlowRegionSettings) {
    regionRequest.current?.abort();
    setRegionSettings(saved);
    setRegionError(false);
    setEditingRegions(undefined);
    if (currentRegion && !saved.regions.some(({ id }) => id === currentRegion.id)) {
      changeRegion(ALL_REGIONS);
    }
  }

  function emptySelectionMessage() {
    if (!workflows?.length) return tr('暂无客流编排，请先在编排中配置双向客流计数线');
    if (legacySelection !== null) return tr('指定的客流编排已不可用，请选择区域');
    return tr('当前范围内暂无关联的客流编排');
  }

  async function saveTitle(nextTitle: string) {
    try {
      const saved = await updateFlowSettings({ title: nextTitle });
      setCustomTitle(saved.title || '');
      message.success(saved.title ? tr('页面标题已更新') : tr('已恢复默认标题'));
    } catch (error: any) {
      const detail = error?.response?.data?.error || tr('页面标题保存失败');
      message.error(detail);
      throw error;
    }
  }

  function handleDedupSaved(saved: FlowSettings) {
    if (saved.dedup) setDedupConfig(saved.dedup);
    if (saved.dedup_runtime) setDedupRuntime(saved.dedup_runtime);
    setEditingDedup(false);
    setRevision((value) => value + 1);
  }

  function comparison(value: number, previous?: number) {
    if (previous === undefined) return { detail: '—' };
    if (!previous) return { detail: value ? tr('前一日为 0') : formatChange.format(0) };
    return { detail: formatChange.format((value - previous) / previous), direction: Math.sign(value - previous) };
  }

  const uniqueEntries = dedup && (metrics.entered === 0 || dedup.deduped_in_count > 0)
    ? dedup.unique_visitors
    : undefined;
  const dedupUnavailable = Boolean(summary && metrics.entered > 0 && uniqueEntries === undefined);
  const coverage = dedup && metrics.entered > 0 ? formatRate.format(dedup.coverage_rate) : '—';
  const coverageTooltip = dedup
    ? [
        trf('已纳入去重统计 __VAR0__ / __VAR1__ 进入人次', [numbers.format(dedup.deduped_in_count), numbers.format(metrics.entered)]),
        dedup.pending_count > 0 ? trf('待处理 __VAR0__ 条', [numbers.format(dedup.pending_count)]) : null,
        dedup.low_quality_count > 0 ? trf('画质不足 __VAR0__ 条', [numbers.format(dedup.low_quality_count)]) : null,
        dedup.failed_count ? trf('处理失败 __VAR0__ 条', [numbers.format(dedup.failed_count)]) : null,
      ]
        .filter(Boolean)
        .join(' · ')
    : undefined;

  const cards: Array<{
    tone: string;
    icon: JSX.Element;
    title: string;
    value: number | undefined;
    unit: string;
    note: string;
    detail?: string;
    direction?: number;
    extra?: string;
    noteTooltip?: string;
    onClick?: () => void;
  }> = [
    { tone: 'is-in', icon: <ImportOutlined />, title: tr('原始进入人次'), value: metrics.entered, unit: tr('人次'),
      note: tr('较前一日同期'), ...comparison(metrics.entered, summary?.previous.in_count) },
    ...(showDedup
      ? [
          {
            tone: 'is-uv',
            icon: <IdcardOutlined />,
            title: tr('去重进入人数'),
            value: uniqueEntries,
            onClick: uniqueEntries ? () => setGalleryScope({ date, workflows: selected }) : undefined,
            unit: tr('人'),
            note: tr('去重覆盖率'),
            detail: coverage,
            noteTooltip: coverageTooltip,
            extra: dedupUnavailable
              ? tr('去重结果暂未生成')
              : dedup && trf('重复进入 __VAR0__ 人次', [numbers.format(dedup.repeat_entries)]),
          },
        ]
      : []),
    { tone: 'is-out', icon: <ExportOutlined />, title: tr('累计离开人数'), value: metrics.exited, unit: tr('人次'),
      note: tr('较前一日同期'), ...comparison(metrics.exited, summary?.previous.out_count) },
    { tone: 'is-occupancy', icon: <TeamOutlined />, title: live ? tr('当前在场人数') : tr('日末在场人数'), value: metrics.occupancy, unit: tr('人'),
      note: tr('净流入估算 · 日初按 0 计'), detail: undefined, direction: undefined },
    { tone: 'is-peak', icon: <RiseOutlined />, title: tr('峰值在场人数'), value: metrics.peak, unit: tr('人'),
      note: tr('峰值时段'), detail: metrics.peak > 0 ? `${hourLabel(metrics.peakHour)} – ${hourLabel(metrics.peakHour + 1)}` : '—', direction: undefined },
  ];

  return (
    <div className="people-flow">
      <header className="people-flow__header">
        <EditableTitle customTitle={customTitle} canEdit={canEditTitle} onSave={saveTitle} />
        <div className="people-flow__filters">
          <div className="people-flow__date">
            <CalendarOutlined aria-hidden="true" />
            <DatePicker
              aria-label={tr('统计日期')}
              allowClear={false}
              disabledDate={(day) => day.format('YYYY-MM-DD') > today}
              format={live ? `[${tr('今日')}] YYYY-MM-DD` : 'YYYY-MM-DD'}
              value={dayjs(date)}
              onChange={(day) => setSelectedDate(day && day.format('YYYY-MM-DD') !== today ? day.format('YYYY-MM-DD') : undefined)}
              showToday={false}
              presets={[{ label: tr('今日'), value: dayjs(today) }]}
              suffixIcon={<DownOutlined />}
              renderExtraFooter={() => 'UTC+8'}
            />
          </div>
          <div className="people-flow__region-controls">
            <Select
              aria-label={tr('统计区域')}
              className="people-flow__region-select"
              popupMatchSelectWidth={260}
              loading={!regionSettings && !regionError}
              disabled={!regionSettings}
              value={selectedRegion}
              onChange={changeRegion}
              options={[
                { value: ALL_REGIONS, label: tr('全部区域') },
                ...(legacySelection !== null ? [{ value: LEGACY_WORKFLOWS, label: tr('指定编排') }] : []),
                ...(regionSettings?.regions.map(({ id, name }) => ({ value: id, label: name })) ?? []),
              ]}
            />
            {regionSettings?.can_edit && (
              <Button
                className="people-flow__manage-regions"
                icon={<SettingOutlined />}
                disabled={!workflows}
                onClick={() => setEditingRegions(regionSettings)}
              >
                {tr('区域管理')}
              </Button>
            )}
            {canEditTitle && (
              <Button
                className={`people-flow__manage-regions people-flow__dedup-btn${dedupConfig?.enabled ? ' is-enabled' : ''}`}
                icon={<FilterOutlined />}
                onClick={() => setEditingDedup(true)}
              >
                {tr('去重设置')}
                {dedupConfig?.enabled && <i className="people-flow__dedup-btn-dot" aria-hidden="true" />}
              </Button>
            )}
          </div>
        </div>
        <button
          className={`people-flow__status${live && summary && !result?.error ? ' is-live' : ''}`}
          type="button"
          title={refreshedAt ? `${tr('立即刷新')} · ${refreshedAt} UTC+8` : tr('立即刷新')}
          onClick={() => setRevision((value) => value + 1)}
        >
          <i />{loading ? tr('正在读取客流…') : result?.error ? tr('更新失败') : live && summary ? tr('实时数据（5 秒刷新）') : live ? tr('今日') : tr('历史数据')}
          <ReloadOutlined className="people-flow__refresh" />
        </button>
        <AccountMenu />
      </header>

      <main className="people-flow__body">
        <LicenseBanner />
        {regionError && <Alert className="people-flow__notice" showIcon type="warning" message={tr('区域配置读取失败，请刷新重试')} />}
        {workflowError || result?.error ? (
          <Alert className="people-flow__notice" showIcon type="warning" message={workflowError ? tr('客流编排列表读取失败') : summary ? tr('客流更新失败，正在显示上次数据') : tr('客流统计加载失败')} />
        ) : filtersReady && !selected.length ? (
          <Alert className="people-flow__notice" showIcon type="info" message={emptySelectionMessage()} action={workflows?.length ? undefined : <Link to="/workflows">{tr('进入算法编排')}</Link>} />
        ) : null}

        <div className={`people-flow__metrics${showDedup ? ' is-five' : ''}`} aria-busy={loading}>
          {cards.map((card) => {
            const value = summary && card.value !== undefined ? numbers.format(card.value) : '—';
            return (
              <article key={card.title} className={`people-flow__metric ${card.tone}`}>
                <div className="people-flow__metric-icon" aria-hidden="true">{card.icon}</div>
                <div>
                  <h2>{card.title}</h2>
                  <div className="people-flow__metric-value">
                    {card.onClick ? (
                      <button
                        ref={galleryTrigger}
                        type="button"
                        className="people-flow__metric-drilldown"
                        aria-haspopup="dialog"
                        aria-label={`${tr('查看去重抓拍')} · ${value} ${card.unit}`}
                        title={tr('查看去重抓拍')}
                        onClick={card.onClick}
                      >
                        <strong>{value}</strong><RightOutlined aria-hidden="true" />
                      </button>
                    ) : <strong>{value}</strong>}
                    <span>{card.unit}</span>
                  </div>
                  <div className="people-flow__metric-note" title={card.tone === 'is-peak' ? tr('小时估算') : undefined}>
                    {card.note}
                    {card.detail && <b data-direction={card.direction}>
                      {card.direction === 1 && <ArrowUpOutlined />}
                      {card.direction === -1 && <ArrowDownOutlined />}
                      {card.detail}
                    </b>}
                    {card.noteTooltip && (
                      <Tooltip title={card.noteTooltip} trigger={['hover', 'focus']}>
                        <InfoCircleOutlined className="people-flow__metric-info" tabIndex={0} aria-label={card.noteTooltip} />
                      </Tooltip>
                    )}
                  </div>
                  {card.extra && <div className="people-flow__metric-sub">{card.extra}</div>}
                </div>
              </article>
            );
          })}
        </div>

        <div className="people-flow__analytics">
          <section className="people-flow__panel people-flow__trend" aria-busy={loading}>
            <div className="people-flow__panel-head">
              <h2>{tr('客流变化趋势')}</h2>
              <Segmented
                aria-label={tr('趋势指标')}
                value={trend}
                onChange={(value) => setTrend(value as 'flow' | 'occupancy' | 'uv')}
                options={[
                  { label: tr('进出客流'), value: 'flow' },
                  { label: tr('估算在场'), value: 'occupancy' },
                  ...(showDedup ? [{ label: tr('去重进入'), value: 'uv' }] : []),
                ]}
              />
            </div>
            <FlowLegend mode={trend} />
            {trend === 'uv' && dedupUnavailable ? (
              <div className="people-flow__chart people-flow__chart-empty" role="status">{tr('去重结果暂未生成')}</div>
            ) : (
              <FlowChart key={`${date}/${trend}`} points={metrics.points} mode={trend} numbers={numbers} label={tr('客流变化趋势，使用方向键查看各时段')} />
            )}
            <div className="people-flow__chart-foot">
              <InfoCircleOutlined />
              <span>
                {summary && !metrics.entered && !metrics.exited
                  ? tr('所选编排在这一天暂无穿越记录')
                  : trend === 'uv'
                    ? dedup?.model_name
                      ? trf('按自然日对所选点位的进入记录做 ReID 去重（__VAR0__）', [dedup.model_name])
                      : tr('按自然日对所选点位的进入记录做 ReID 去重')
                    : trend === 'occupancy'
                      ? tr('日初按 0 计，以累计净流入估算在场，最低为 0')
                      : tr('人次按计数线穿越记录累计')}
              </span>
            </div>
          </section>
          <div className="people-flow__reports">
            <GateDistribution gates={summary?.gates ?? EMPTY_GATES} workflows={selected} entered={summary ? metrics.entered : undefined} numbers={numbers} />
            <FlowHeatmap summary={summary} dayStart={summary?.day_start ?? Date.parse(`${date}T00:00:00+08:00`) / 1000} numbers={numbers} />
          </div>
        </div>

        <div className="people-flow__bottom">
          <FlowPhotoWall date={date} workflows={selected} live={live} revision={revision} numbers={numbers} dedupEnabled={showDedup} />
          <section className="people-flow__panel people-flow__hourly">
            <div className="people-flow__panel-head"><h2>{live ? tr('今日客流概况') : tr('当日客流概况')}</h2></div>
            <FlowLegend />
            <FlowChart key={date} points={metrics.points} mode="bars" numbers={numbers} label={tr('分时进出人次，使用方向键查看各时段')} />
          </section>
        </div>
      </main>
      {galleryScope && (
        <FlowDedupGallery
          {...galleryScope}
          numbers={numbers}
          onClose={() => {
            setGalleryScope(undefined);
            galleryTrigger.current?.focus();
          }}
        />
      )}
      {editingRegions && workflows && (
        <FlowRegionsModal
          settings={editingRegions}
          workflows={workflows}
          onCancel={() => setEditingRegions(undefined)}
          onSave={saveRegions}
        />
      )}
      {editingDedup && (
        <DedupSettingsModal
          date={date}
          config={dedupConfig}
          runtime={dedupRuntime}
          onCancel={() => setEditingDedup(false)}
          onSaved={handleDedupSaved}
          onRecomputed={() => setRevision((value) => value + 1)}
        />
      )}
    </div>
  );
}
