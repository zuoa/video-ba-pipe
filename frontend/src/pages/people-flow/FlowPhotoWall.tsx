import { useEffect, useMemo, useRef, useState } from 'react';
import {
  CameraOutlined,
  ExportOutlined,
  ImportOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Segmented } from 'antd';
import { AppModal } from '@/components/common';
import { getDateLocale, tr, trf } from '@/i18n/tr';
import {
  getFlowEventCrop,
  getFlowEvents,
  type FlowCrossingEvent,
  type FlowDirectionFilter,
  type FlowWorkflow,
} from '@/services/people-flow';

const REFRESH_MS = 5000;
const WALL_LIMIT = 48;
const MAX_CACHED_CROPS = 240;
const TIMEZONE = 'Asia/Shanghai';

function useCropCache(events: FlowCrossingEvent[]) {
  const cacheRef = useRef<Map<string, string>>(new Map());
  const failedRef = useRef<Set<string>>(new Set());
  const inFlightRef = useRef<Set<string>>(new Set());
  const [, setVersion] = useState(0);

  useEffect(() => {
    const cache = cacheRef.current;
    const failed = failedRef.current;
    const inFlight = inFlightRef.current;
    return () => {
      cache.forEach((url) => URL.revokeObjectURL(url));
      cache.clear();
      failed.clear();
      inFlight.clear();
    };
  }, []);

  useEffect(() => {
    const missing = events.filter(
      (item) =>
        item.has_crop &&
        !cacheRef.current.has(item.event_id) &&
        !failedRef.current.has(item.event_id) &&
        !inFlightRef.current.has(item.event_id),
    );
    if (!missing.length) return;

    const controller = new AbortController();
    let active = true;
    let cursor = 0;

    async function worker() {
      while (active && cursor < missing.length) {
        const current = missing[cursor];
        cursor += 1;
        if (!current) break;
        const id = current.event_id;
        if (cacheRef.current.has(id) || failedRef.current.has(id) || inFlightRef.current.has(id)) {
          continue;
        }
        inFlightRef.current.add(id);
        try {
          const blob = await getFlowEventCrop(id, controller.signal);
          if (!active || controller.signal.aborted) return;
          if (!blob || !blob.size) {
            failedRef.current.add(id);
            continue;
          }
          const url = URL.createObjectURL(blob);
          const cache = cacheRef.current;
          cache.set(id, url);
          while (cache.size > MAX_CACHED_CROPS) {
            const oldestKey = cache.keys().next().value;
            if (!oldestKey) break;
            const oldestUrl = cache.get(oldestKey);
            if (oldestUrl) URL.revokeObjectURL(oldestUrl);
            cache.delete(oldestKey);
          }
          setVersion((v) => v + 1);
        } catch {
          if (!active || controller.signal.aborted) return;
          failedRef.current.add(id);
          setVersion((v) => v + 1);
        } finally {
          inFlightRef.current.delete(id);
        }
      }
    }

    const workers = Array.from({ length: Math.min(6, missing.length) }, () => worker());
    Promise.all(workers);

    return () => {
      active = false;
      controller.abort();
    };
  }, [events]);

  return {
    getUrl: (eventId: string) => cacheRef.current.get(eventId),
    isFailed: (eventId: string) => failedRef.current.has(eventId),
  };
}

export default function FlowPhotoWall({
  date,
  workflows,
  live,
  revision,
  numbers,
}: {
  date: string;
  workflows: FlowWorkflow[];
  live: boolean;
  revision: number;
  numbers: Intl.NumberFormat;
}) {
  const [direction, setDirection] = useState<FlowDirectionFilter>('all');
  const [state, setState] = useState<{
    key: string;
    events: FlowCrossingEvent[];
    total: number;
    error: boolean;
  }>();
  const [previewEvent, setPreviewEvent] = useState<FlowCrossingEvent | null>(null);

  const ids = useMemo(
    () => workflows.map((workflow) => workflow.id).sort((a, b) => a - b).join(','),
    [workflows],
  );
  const workflowMap = useMemo(
    () => new Map(workflows.map((workflow) => [workflow.id, workflow])),
    [workflows],
  );
  const requestKey = `${date}/${ids}/${direction}`;

  const locale = getDateLocale();
  const formatTime = useMemo(
    () =>
      new Intl.DateTimeFormat(locale, {
        timeZone: TIMEZONE,
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hourCycle: 'h23',
      }),
    [locale],
  );
  const formatDateTime = useMemo(
    () =>
      new Intl.DateTimeFormat(locale, {
        timeZone: TIMEZONE,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hourCycle: 'h23',
      }),
    [locale],
  );

  useEffect(() => {
    if (!ids) return;
    const controller = new AbortController();
    const workflowIds = ids.split(',').map(Number);
    let timer: number;

    async function refresh() {
      if (!live || !document.hidden) {
        try {
          const response = await getFlowEvents(
            date,
            workflowIds,
            {
              direction: direction === 'all' ? undefined : direction,
              limit: WALL_LIMIT,
            },
            controller.signal,
          );
          if (controller.signal.aborted) return;
          setState({
            key: requestKey,
            events: response.events,
            total: response.total,
            error: false,
          });
        } catch {
          if (controller.signal.aborted) return;
          setState((last) => ({
            key: requestKey,
            events: last?.key === requestKey ? last.events : [],
            total: last?.key === requestKey ? last.total : 0,
            error: true,
          }));
        }
      }
      if (live) timer = window.setTimeout(refresh, REFRESH_MS);
    }

    refresh();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [date, direction, ids, live, requestKey, revision]);

  const current = state?.key === requestKey ? state : undefined;
  const events = current?.events ?? [];
  const total = current?.total ?? 0;
  const loading = !!ids && !current;
  const crops = useCropCache(events);

  const countLabel = !ids
    ? ''
    : total > events.length
      ? trf('最新 __VAR0__ / __VAR1__', [numbers.format(events.length), numbers.format(total)])
      : trf('共 __VAR0__ 条', [numbers.format(total)]);

  const previewWorkflow = previewEvent ? workflowMap.get(previewEvent.workflow_id) : undefined;
  const previewUrl = previewEvent ? crops.getUrl(previewEvent.event_id) : undefined;

  return (
    <section className="people-flow__panel people-flow__wall" aria-busy={loading}>
      <div className="people-flow__panel-head">
        <div className="people-flow__wall-title">
          <h2>{tr('出入抓拍照片墙')}</h2>
          {countLabel && <span className="people-flow__panel-meta">{countLabel}</span>}
        </div>
        <Segmented
          aria-label={tr('抓拍方向筛选')}
          className="people-flow__wall-filter"
          size="small"
          value={direction}
          onChange={(value) => setDirection(value as FlowDirectionFilter)}
          options={[
            { label: tr('全部'), value: 'all' },
            { label: tr('进入'), value: 'in' },
            { label: tr('离开'), value: 'out' },
          ]}
        />
      </div>

      {current?.error && events.length > 0 && (
        <div className="people-flow__wall-error" role="status">
          {tr('抓拍列表刷新失败，正在显示上次记录')}
        </div>
      )}

      {!ids ? (
        <div className="people-flow__wall-empty">
          <CameraOutlined aria-hidden="true" />
          <span>{tr('选择编排查看出入抓拍')}</span>
        </div>
      ) : loading ? (
        <div className="people-flow__wall-grid" aria-label={tr('正在加载抓拍记录')}>
          {Array.from({ length: 8 }, (_, index) => (
            <div key={index} className="people-flow__capture people-flow__capture--skeleton" />
          ))}
        </div>
      ) : events.length === 0 ? (
        <div className="people-flow__wall-empty">
          <CameraOutlined aria-hidden="true" />
          <span>
            {current?.error
              ? tr('抓拍记录读取失败')
              : direction === 'in'
                ? tr('所选条件下暂无进入抓拍')
                : direction === 'out'
                  ? tr('所选条件下暂无离开抓拍')
                  : tr('暂无进出抓拍记录')}
          </span>
        </div>
      ) : (
        <div className="people-flow__wall-scroll">
          <div className="people-flow__wall-grid">
            {events.map((item) => {
              const isIn = item.direction === 'in';
              const directionLabel = isIn ? tr('进入') : tr('离开');
              const timeLabel = formatTime.format(item.occurred_at * 1000);
              const workflow = workflowMap.get(item.workflow_id);
              const cropUrl = crops.getUrl(item.event_id);
              const noImage = !item.has_crop || crops.isFailed(item.event_id);
              const gateLabel = item.gate_name || tr('未命名通道');
              const locationTip = [gateLabel, workflow?.source?.name || workflow?.name, timeLabel]
                .filter(Boolean)
                .join(' · ');

              return (
                <button
                  key={item.event_id}
                  type="button"
                  className={`people-flow__capture ${isIn ? 'is-in' : 'is-out'}`}
                  title={locationTip}
                  aria-label={`${directionLabel} · ${gateLabel} · ${timeLabel}`}
                  onClick={() => setPreviewEvent(item)}
                >
                  {cropUrl ? (
                    <img src={cropUrl} alt={`${directionLabel} · ${gateLabel}`} loading="lazy" />
                  ) : (
                    <div className="people-flow__capture-placeholder" aria-hidden="true">
                      <UserOutlined />
                      {noImage && <span>{tr('无抓拍')}</span>}
                    </div>
                  )}
                  <span className="people-flow__capture-badge">
                    {isIn ? <ImportOutlined /> : <ExportOutlined />}
                    {directionLabel}
                  </span>
                  <div className="people-flow__capture-meta">
                    <time>{timeLabel}</time>
                    <span>{gateLabel}</span>
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}

      <AppModal
        open={!!previewEvent}
        onCancel={() => setPreviewEvent(null)}
        footer={null}
        kind="media"
        size="sm"
        title={previewEvent ? `${previewEvent.direction === 'in' ? tr('进入') : tr('离开')} · ${previewEvent.gate_name}` : ''}
        description={previewEvent ? formatDateTime.format(previewEvent.occurred_at * 1000) : undefined}
      >
        {previewEvent && (
          <div className="people-flow__capture-detail">
            <div className="people-flow__capture-stage">
              {previewUrl ? (
                <img
                  src={previewUrl}
                  alt={`${previewEvent.direction === 'in' ? tr('进入') : tr('离开')} · ${previewEvent.gate_name}`}
                />
              ) : (
                <div className="people-flow__capture-placeholder">
                  <UserOutlined />
                  <span>{tr('该条穿越记录未保存目标截取图')}</span>
                </div>
              )}
            </div>
            <dl className="people-flow__capture-info">
              <div>
                <dt>{tr('方向')}</dt>
                <dd>
                  <span className={`people-flow__capture-pill ${previewEvent.direction === 'in' ? 'is-in' : 'is-out'}`}>
                    {previewEvent.direction === 'in' ? tr('进入') : tr('离开')}
                  </span>
                </dd>
              </div>
              <div>
                <dt>{tr('通道')}</dt>
                <dd>{previewEvent.gate_name || '—'}</dd>
              </div>
              <div>
                <dt>{tr('时间')}</dt>
                <dd>{formatDateTime.format(previewEvent.occurred_at * 1000)}</dd>
              </div>
              <div>
                <dt>{tr('编排 / 点位')}</dt>
                <dd>
                  {[previewWorkflow?.name, previewWorkflow?.source?.name].filter(Boolean).join(' · ') || '—'}
                </dd>
              </div>
              <div>
                <dt>{tr('追踪编号')}</dt>
                <dd>#{previewEvent.track_id}</dd>
              </div>
            </dl>
          </div>
        )}
      </AppModal>
    </section>
  );
}
