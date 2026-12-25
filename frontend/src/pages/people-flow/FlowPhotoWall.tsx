import { useEffect, useMemo, useRef, useState } from 'react';
import {
  CameraOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Segmented, Spin } from 'antd';
import { AppButton, AppEmptyState, AppModal, StatusBadge } from '@/components/common';
import './modals.css';
import { getDateLocale, tr, trf } from '@/i18n/tr';
import {
  getFlowEventCrop,
  getFlowEventFrame,
  getFlowEvents,
  type FlowCrossingEvent,
  type FlowDirectionFilter,
  type FlowFrameOverlay,
  type FlowFramePoint,
  type FlowWorkflow,
} from '@/services/people-flow';
import { useFlowWallEvents } from './useFlowWallEvents';

const EMPTY_EVENTS: FlowCrossingEvent[] = [];
const EMPTY_TIMELINE = { key: '', events: EMPTY_EVENTS, loading: false };
const MAX_CACHED_CROPS = 240;
const MAX_CACHED_FRAMES = 24;
const TIMEZONE = 'Asia/Shanghai';
const TRAJECTORY_ARROW_INTERVAL = 8;
type FlowFrameSize = { width: number; height: number };

function toSvgPoints(points: FlowFramePoint[]) {
  return points.map(([x, y]) => `${x.toFixed(3)},${y.toFixed(3)}`).join(' ');
}

export function useCropCache(events: FlowCrossingEvent[]) {
  const cacheRef = useRef<Map<string, string>>(new Map());
  const failedRef = useRef<Set<string>>(new Set());
  const [, setVersion] = useState(0);

  useEffect(() => {
    const cache = cacheRef.current;
    const failed = failedRef.current;
    return () => {
      cache.forEach((url) => URL.revokeObjectURL(url));
      cache.clear();
      failed.clear();
    };
  }, []);

  useEffect(() => {
    const requestedIds = new Set(events.filter(({ has_crop }) => has_crop).map(({ event_id }) => event_id));
    const missing = [...requestedIds].filter(
      (id) => !cacheRef.current.has(id) && !failedRef.current.has(id),
    );
    if (!missing.length) return;

    const controller = new AbortController();
    let active = true;
    let cursor = 0;

    async function worker() {
      while (active && cursor < missing.length) {
        const id = missing[cursor];
        cursor += 1;
        try {
          const blob = await getFlowEventCrop(id, controller.signal);
          if (!active || controller.signal.aborted) return;
          if (!blob || !blob.size) {
            failedRef.current.add(id);
            setVersion((v) => v + 1);
            continue;
          }
          const url = URL.createObjectURL(blob);
          const cache = cacheRef.current;
          cache.set(id, url);
          while (cache.size > MAX_CACHED_CROPS) {
            const oldestKey = [...cache.keys()].find((key) => !requestedIds.has(key));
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

function useVisibleWallCards(events: FlowCrossingEvent[]) {
  const gridRef = useRef<HTMLDivElement>(null);
  const [visibleIds, setVisibleIds] = useState<Set<string>>(() => new Set());
  const eventIds = useMemo(() => events.map(({ event_id }) => event_id).join('\n'), [events]);

  useEffect(() => {
    const grid = gridRef.current;
    if (!grid) return;
    const cards = grid.querySelectorAll<HTMLElement>('[data-event-id]');
    let active = true;
    const visible = new Set<string>();
    const observer = new IntersectionObserver((entries) => {
      if (!active) return;
      entries.forEach(({ target, isIntersecting }) => {
        const id = target.getAttribute('data-event-id');
        if (!id) return;
        if (isIntersecting) visible.add(id);
        else visible.delete(id);
      });
      const next = new Set(visible);
      setVisibleIds((previous) => previous.size === next.size && [...next].every((id) => previous.has(id)) ? previous : next);
    }, { rootMargin: '160px 0px' });
    cards.forEach((card) => observer.observe(card));
    return () => {
      active = false;
      observer.disconnect();
    };
  }, [eventIds]);

  return { gridRef, visibleIds };
}

function useEventFrame(event: FlowCrossingEvent | null) {
  const cacheRef = useRef<Map<string, { url: string; overlay?: FlowFrameOverlay }>>(new Map());
  const failedRef = useRef<Set<string>>(new Set());
  const [loadingId, setLoadingId] = useState<string | null>(null);
  const [, setVersion] = useState(0);

  useEffect(() => {
    const cache = cacheRef.current;
    const failed = failedRef.current;
    return () => {
      cache.forEach(({ url }) => URL.revokeObjectURL(url));
      cache.clear();
      failed.clear();
    };
  }, []);

  const eventId = event?.has_frame ? event.event_id : null;

  useEffect(() => {
    if (!eventId) {
      setLoadingId(null);
      return;
    }
    if (cacheRef.current.has(eventId) || failedRef.current.has(eventId)) {
      setLoadingId(null);
      return;
    }

    const controller = new AbortController();
    let active = true;
    setLoadingId(eventId);

    getFlowEventFrame(eventId, controller.signal)
      .then(({ blob, overlay }) => {
        if (!active || controller.signal.aborted) return;
        if (!blob || !blob.size) {
          failedRef.current.add(eventId);
        } else {
          const url = URL.createObjectURL(blob);
          const cache = cacheRef.current;
          cache.set(eventId, { url, overlay });
          while (cache.size > MAX_CACHED_FRAMES) {
            const oldestKey = cache.keys().next().value;
            if (!oldestKey) break;
            const oldestFrame = cache.get(oldestKey);
            if (oldestFrame) URL.revokeObjectURL(oldestFrame.url);
            cache.delete(oldestKey);
          }
        }
        setVersion((v) => v + 1);
      })
      .catch(() => {
        if (!active || controller.signal.aborted) return;
        failedRef.current.add(eventId);
        setVersion((v) => v + 1);
      })
      .finally(() => {
        if (active) {
          setLoadingId((current) => (current === eventId ? null : current));
        }
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [eventId]);

  const frame = eventId ? cacheRef.current.get(eventId) : undefined;
  return {
    url: frame?.url,
    overlay: frame?.overlay,
    loading: Boolean(eventId && !frame && loadingId === eventId),
  };
}

function FrameOverlay({ overlay }: { overlay: FlowFrameOverlay }) {
  const svgRef = useRef<SVGSVGElement>(null);
  const [frameSize, setFrameSize] = useState<FlowFrameSize | null>(null);

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setFrameSize(width > 0 && height > 0 ? { width, height } : null);
    });
    observer.observe(svg);
    return () => observer.disconnect();
  }, []);

  if (!frameSize) {
    return <svg ref={svgRef} className="people-flow__frame-overlay" aria-hidden="true" />;
  }

  const toFramePoint = ([x, y]: FlowFramePoint): FlowFramePoint => [x * frameSize.width, y * frameSize.height];
  const trajectory = overlay.trajectory.map(toFramePoint);
  const arrows = [];
  for (let index = 0; index < trajectory.length; index += TRAJECTORY_ARROW_INTERVAL) {
    const point = trajectory[index];
    const previous = trajectory[index - 1] ?? point;
    const next = trajectory[index + 1] ?? point;
    const [x, y] = point;
    let dx = next[0] - previous[0];
    let dy = next[1] - previous[1];
    if (dx === 0 && dy === 0) {
      // At a U-turn, the adjacent samples can coincide. Use the outgoing segment.
      dx = next[0] - x;
      dy = next[1] - y;
      if (dx === 0 && dy === 0) continue;
    }
    const angle = (Math.atan2(dy, dx) * 180) / Math.PI;
    arrows.push(
      <path
        className="people-flow__frame-arrow"
        key={index}
        transform={`translate(${x} ${y}) rotate(${angle})`}
        d="M -1 -4 L 6 0 L -1 4"
      />,
    );
  }

  return (
    <svg ref={svgRef} className="people-flow__frame-overlay" aria-hidden="true">
      <polyline className="people-flow__frame-gate" points={toSvgPoints(overlay.gate.map(toFramePoint))} />
      <polyline className="people-flow__frame-track" points={toSvgPoints(trajectory)} />
      {arrows}
      {trajectory.map(([x, y], index) => (
        <circle className="people-flow__frame-point" key={index} cx={x} cy={y} r={2} />
      ))}
    </svg>
  );
}

export function formatVisitorCode(seq?: number | null, visitorId?: string | null) {
  if (seq != null && Number.isFinite(seq) && seq > 0) {
    return `#V${String(seq).padStart(4, '0')}`;
  }
  if (visitorId) {
    return `#${visitorId.slice(-6).toUpperCase()}`;
  }
  return '—';
}

function getVisitorBadge(item: FlowCrossingEvent): {
  label: string;
  tone: 'success' | 'warning' | 'info' | 'muted';
  title: string;
} | null {
  if (item.visitor_id) {
    const seq = item.visit_seq ?? 1;
    const code = formatVisitorCode(item.visitor_seq, item.visitor_id);
    const sim =
      item.dedup_similarity != null && Number.isFinite(item.dedup_similarity)
        ? trf('相似度 __VAR0__%', [String(Math.round(item.dedup_similarity * 100))])
        : null;
    if (seq <= 1) {
      return {
        label: tr('首次'),
        tone: 'success',
        title: [code, tr('首次到访'), sim].filter(Boolean).join(' · '),
      };
    }
    return {
      label: `x${seq}`,
      tone: 'warning',
      title: [code, trf('第 __VAR0__ 次到访', [String(seq)]), sim].filter(Boolean).join(' · '),
    };
  }
  if (item.dedup_status === 'pending') {
    return {
      label: tr('去重中'),
      tone: 'info',
      title: tr('正在异步提取特征并执行去重'),
    };
  }
  if (item.dedup_status === 'skipped_low_quality') {
    return {
      label: tr('画质不足'),
      tone: 'muted',
      title: tr('行人框过小或模糊，未计入去重特征库'),
    };
  }
  return null;
}

export function FlowCaptureCard({ item, workflow, timeLabel, cropUrl, cropFailed, onSelect, actionLabel }: {
  item: FlowCrossingEvent;
  workflow?: FlowWorkflow;
  timeLabel: string;
  cropUrl?: string;
  cropFailed: boolean;
  onSelect?: (event: FlowCrossingEvent) => void;
  actionLabel?: string;
}) {
  const isIn = item.direction === 'in';
  const directionLabel = isIn ? tr('进入') : tr('离开');
  const gateLabel = item.gate_name || tr('未命名通道');
  const visitorBadge = getVisitorBadge(item);
  const locationTip = [
    actionLabel,
    gateLabel,
    workflow?.source?.name || workflow?.name,
    timeLabel,
    visitorBadge?.title,
  ].filter(Boolean).join(' · ');
  const Tile = onSelect ? 'button' : 'article';

  return (
    <Tile
      type={onSelect ? 'button' : undefined}
      data-event-id={item.event_id}
      className={`people-flow__capture ${isIn ? 'is-in' : 'is-out'}`}
      title={locationTip}
      aria-label={[actionLabel, directionLabel, gateLabel, timeLabel].filter(Boolean).join(' · ')}
      onClick={onSelect ? () => onSelect(item) : undefined}
    >
      {cropUrl ? (
        <img src={cropUrl} alt={`${directionLabel} · ${gateLabel}`} loading="lazy" />
      ) : !item.has_crop || cropFailed ? (
        <AppEmptyState
          compact
          className="people-flow__capture-empty"
          image={<UserOutlined />}
          title={tr('无抓拍')}
        />
      ) : (
        <span className="people-flow__capture-loading" aria-hidden="true">
          <Spin size="small" />
        </span>
      )}
      <span className="people-flow__capture-badges">
        <StatusBadge
          status={isIn ? 'FLOW_IN' : 'FLOW_OUT'}
          tone={isIn ? 'info' : 'success'}
          size="small"
          showIcon={false}
          text={directionLabel}
        />
        {visitorBadge && (
          <span className="people-flow__capture-visitor-tag" title={visitorBadge.title}>
            <StatusBadge
              status="VISITOR_STATE"
              tone={visitorBadge.tone}
              size="small"
              showIcon={false}
              text={visitorBadge.label}
            />
          </span>
        )}
      </span>
      <span className="people-flow__capture-meta">
        <time>{timeLabel}</time>
        <span>{gateLabel}</span>
      </span>
    </Tile>
  );
}

function useVisitorTimeline(date: string, ids: string, visitorId: string | null | undefined) {
  const [timeline, setTimeline] = useState<{
    key: string;
    events: FlowCrossingEvent[];
    loading: boolean;
  }>(EMPTY_TIMELINE);

  const key = visitorId && ids ? `${date}/${ids}/${visitorId}` : '';

  useEffect(() => {
    if (!key || !visitorId || !ids) {
      setTimeline(EMPTY_TIMELINE);
      return;
    }
    const controller = new AbortController();
    const workflowIds = ids.split(',').map(Number);
    setTimeline({ key, events: [], loading: true });

    getFlowEvents(
      date,
      workflowIds,
      { visitorId, limit: 100 },
      controller.signal,
    )
      .then((res) => {
        if (controller.signal.aborted) return;
        setTimeline({ key, events: res.events || [], loading: false });
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setTimeline({ key, events: [], loading: false });
      });

    return () => controller.abort();
  }, [date, ids, key, visitorId]);

  return timeline.key === key ? timeline : EMPTY_TIMELINE;
}

export default function FlowPhotoWall({
  date,
  workflows,
  live,
  revision,
  numbers,
  dedupEnabled = false,
}: {
  date: string;
  workflows: FlowWorkflow[];
  live: boolean;
  revision: number;
  numbers: Intl.NumberFormat;
  dedupEnabled?: boolean;
}) {
  const [direction, setDirection] = useState<FlowDirectionFilter>('all');
  const [onlyUnique, setOnlyUnique] = useState(false);
  const [previewEvent, setPreviewEvent] = useState<FlowCrossingEvent | null>(null);

  useEffect(() => {
    if (!dedupEnabled && onlyUnique) {
      setOnlyUnique(false);
    }
  }, [dedupEnabled, onlyUnique]);

  const ids = useMemo(
    () => workflows.map((workflow) => workflow.id).sort((a, b) => a - b).join(','),
    [workflows],
  );
  const workflowMap = useMemo(
    () => new Map(workflows.map((workflow) => [workflow.id, workflow])),
    [workflows],
  );
  const effectiveOnlyUnique = dedupEnabled && onlyUnique;
  const effectiveDirection = effectiveOnlyUnique ? 'in' : direction;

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

  const { current, loadMore } = useFlowWallEvents(date, ids, effectiveDirection, effectiveOnlyUnique, live, revision);
  const events = current?.events ?? EMPTY_EVENTS;
  const total = current?.total ?? 0;
  const loading = !!ids && !current;
  const loadingMore = current?.moreStatus === 'loading';
  const canAutoLoadMore = current?.hasMore && !current.moreStatus;
  const loadMoreFooterRef = useRef<HTMLDivElement>(null);
  const { gridRef, visibleIds } = useVisibleWallCards(events);

  useEffect(() => {
    const footer = loadMoreFooterRef.current;
    if (!canAutoLoadMore || !footer) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) loadMore();
    }, { rootMargin: '0px 0px 240px' });
    observer.observe(footer);
    return () => observer.disconnect();
  }, [canAutoLoadMore, loadMore]);

  const visitorTimeline = useVisitorTimeline(date, ids, previewEvent?.visitor_id);
  const cachedEvents = useMemo(() => [
    ...events.filter(({ event_id }) => visibleIds.has(event_id)),
    ...(previewEvent ? [previewEvent] : EMPTY_EVENTS),
    ...visitorTimeline.events,
  ], [events, previewEvent, visibleIds, visitorTimeline.events]);
  const crops = useCropCache(cachedEvents);

  const countLabel = !current
    ? ''
    : total > events.length
      ? trf('已显示 __VAR0__ / __VAR1__ 条', [numbers.format(events.length), numbers.format(total)])
      : trf('共 __VAR0__ 条', [numbers.format(total)]);

  const previewWorkflow = previewEvent ? workflowMap.get(previewEvent.workflow_id) : undefined;
  const previewCropUrl = previewEvent ? crops.getUrl(previewEvent.event_id) : undefined;
  const previewFrame = useEventFrame(previewEvent);
  const previewBbox = previewEvent?.bbox && previewEvent.bbox.length === 4 ? previewEvent.bbox : null;
  const previewDirectionClass = previewEvent?.direction === 'in' ? 'is-in' : 'is-out';

  return (
    <section className="people-flow__panel people-flow__wall" aria-busy={loading || loadingMore}>
      <div className="people-flow__panel-head">
        <div className="people-flow__wall-title">
          <h2>{tr('客流记录')}</h2>
          {countLabel && <span className="people-flow__panel-meta">{countLabel}</span>}
        </div>
        <div className="people-flow__wall-controls">
          {dedupEnabled && (
            <Segmented
              aria-label={tr('访客去重筛选')}
              className="people-flow__wall-filter"
              size="small"
              value={effectiveOnlyUnique ? 'unique' : 'all'}
              onChange={(value) => setOnlyUnique(value === 'unique')}
              options={[
                { label: tr('全部记录'), value: 'all' },
                { label: tr('仅看首次进入'), value: 'unique' },
              ]}
            />
          )}
          <Segmented
            aria-label={tr('方向筛选')}
            className="people-flow__wall-filter"
            size="small"
            value={effectiveDirection}
            disabled={effectiveOnlyUnique}
            onChange={(value) => setDirection(value as FlowDirectionFilter)}
            options={[
              { label: tr('全部'), value: 'all' },
              { label: tr('进入'), value: 'in' },
              { label: tr('离开'), value: 'out' },
            ]}
          />
        </div>
      </div>

      {current?.refreshFailed && events.length > 0 && (
        <div className="people-flow__wall-error" role="status">
          {tr('客流记录刷新失败，正在显示上次记录')}
        </div>
      )}

      {!ids ? (
        <div className="people-flow__wall-empty">
          <CameraOutlined aria-hidden="true" />
          <span>{tr('暂无客流记录')}</span>
        </div>
      ) : loading ? (
        <div className="people-flow__wall-grid" aria-label={tr('正在加载客流记录')}>
          {Array.from({ length: 8 }, (_, index) => (
            <div key={index} className="people-flow__capture people-flow__capture--skeleton" />
          ))}
        </div>
      ) : events.length === 0 ? (
        <div className="people-flow__wall-empty">
          <CameraOutlined aria-hidden="true" />
          <span>
            {current?.refreshFailed
              ? tr('客流记录读取失败')
              : effectiveOnlyUnique
                ? tr('暂无可用的首次进入抓拍')
                : effectiveDirection === 'in'
                  ? tr('所选条件下暂无进入记录')
                  : effectiveDirection === 'out'
                    ? tr('所选条件下暂无离开记录')
                    : tr('暂无客流记录')}
          </span>
        </div>
      ) : (
        <div className="people-flow__wall-grid" ref={gridRef}>
          {events.map((item) => (
            <FlowCaptureCard
              key={item.event_id}
              item={item}
              workflow={workflowMap.get(item.workflow_id)}
              timeLabel={formatTime.format(item.occurred_at * 1000)}
              cropUrl={crops.getUrl(item.event_id)}
              cropFailed={crops.isFailed(item.event_id)}
              onSelect={setPreviewEvent}
            />
          ))}
        </div>
      )}

      {current?.hasMore && (
        <div className="people-flow__wall-footer" ref={loadMoreFooterRef}>
          {current.moreStatus === 'failed' && (
            <span role="status">{tr('更多客流记录加载失败，请重试')}</span>
          )}
          <AppButton variant="outline" tone="info" loading={loadingMore} onClick={loadMore}>
            {tr('加载更多')}
          </AppButton>
        </div>
      )}

      <AppModal
        open={!!previewEvent}
        onCancel={() => setPreviewEvent(null)}
        footer={null}
        kind="media"
        size="lg"
        title={previewEvent ? `${previewEvent.direction === 'in' ? tr('进入') : tr('离开')} · ${previewEvent.gate_name || tr('未命名通道')}` : ''}
        description={previewEvent ? formatDateTime.format(previewEvent.occurred_at * 1000) : undefined}
      >
        {previewEvent && (
          <div className="people-flow__capture-detail">
            <div
              className={`people-flow__capture-stage${
                (previewEvent.has_frame
                  ? !previewFrame.url && !previewFrame.loading && !previewCropUrl
                  : !previewCropUrl)
                  ? ' is-empty'
                  : ''
              }`}
            >
              {previewEvent.has_frame ? (
                previewFrame.url ? (
                  <div className="people-flow__frame-canvas">
                    <img
                      src={previewFrame.url}
                      alt={`${previewEvent.direction === 'in' ? tr('进入') : tr('离开')} · ${previewEvent.gate_name || tr('未命名通道')}`}
                    />
                    {previewBbox && (
                      <div
                        className={`people-flow__frame-bbox ${previewDirectionClass}`}
                        aria-hidden="true"
                        style={{
                          left: `${previewBbox[0] * 100}%`,
                          top: `${previewBbox[1] * 100}%`,
                          width: `${(previewBbox[2] - previewBbox[0]) * 100}%`,
                          height: `${(previewBbox[3] - previewBbox[1]) * 100}%`,
                        }}
                      />
                    )}
                    {previewFrame.overlay ? (
                      <FrameOverlay overlay={previewFrame.overlay} />
                    ) : null}
                  </div>
                ) : previewFrame.loading ? (
                  <div className="people-flow__frame-loading">
                    <Spin />
                    <span>{tr('正在加载原帧大图')}</span>
                  </div>
                ) : previewCropUrl ? (
                  <>
                    <img
                      src={previewCropUrl}
                      alt={`${previewEvent.direction === 'in' ? tr('进入') : tr('离开')} · ${previewEvent.gate_name || tr('未命名通道')}`}
                    />
                    <span className="people-flow__stage-note">{tr('原帧大图加载失败，当前显示目标小图')}</span>
                  </>
                ) : (
                  <AppEmptyState compact title={tr('原帧大图加载失败')} />
                )
              ) : previewCropUrl ? (
                <>
                  <img
                    src={previewCropUrl}
                    alt={`${previewEvent.direction === 'in' ? tr('进入') : tr('离开')} · ${previewEvent.gate_name || tr('未命名通道')}`}
                  />
                  <span className="people-flow__stage-note">{tr('历史记录仅保存目标小图')}</span>
                </>
              ) : (
                <AppEmptyState compact title={tr('该条客流记录未保存抓拍图像')} />
              )}
            </div>
            {previewFrame.overlay ? (
              <div className="people-flow__frame-legend">
                <span className="people-flow__frame-legend-gate">{tr('绊线')}</span>
                <span className="people-flow__frame-legend-track">{tr('行人轨迹')}</span>
                <span className="people-flow__frame-legend-direction">
                  {previewEvent.direction === 'in' ? tr('进入方向') : tr('离开方向')}
                </span>
              </div>
            ) : null}
            <dl className="people-flow__capture-info">
              <div>
                <dt>{tr('方向')}</dt>
                <dd>
                  <StatusBadge
                    status={previewEvent.direction === 'in' ? 'FLOW_IN' : 'FLOW_OUT'}
                    tone={previewEvent.direction === 'in' ? 'info' : 'success'}
                    size="small"
                    showIcon={false}
                    text={previewEvent.direction === 'in' ? tr('进入') : tr('离开')}
                  />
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
              {(previewEvent.visitor_id || previewEvent.dedup_status) && (
                <>
                  <div>
                    <dt>{tr('访客编号')}</dt>
                    <dd>{formatVisitorCode(previewEvent.visitor_seq, previewEvent.visitor_id)}</dd>
                  </div>
                  <div>
                    <dt>{tr('去重结果')}</dt>
                    <dd>
                      {previewEvent.visitor_id ? (
                        [
                          (previewEvent.visit_seq ?? 1) <= 1
                            ? tr('首次到访')
                            : trf('第 __VAR0__ 次到访', [String(previewEvent.visit_seq)]),
                          previewEvent.dedup_similarity != null
                            ? trf('相似度 __VAR0__%', [
                                String(Math.round(previewEvent.dedup_similarity * 100)),
                              ])
                            : null,
                        ]
                          .filter(Boolean)
                          .join(' · ')
                      ) : previewEvent.dedup_status === 'pending' ? (
                        tr('去重处理中')
                      ) : previewEvent.dedup_status === 'skipped_low_quality' ? (
                        tr('画质不足（未归并）')
                      ) : (
                        '—'
                      )}
                    </dd>
                  </div>
                </>
              )}
            </dl>
            {previewEvent.visitor_id && (
              <div className="people-flow__visitor-timeline">
                <div className="people-flow__visitor-timeline-head">
                  <strong>
                    {tr('同日关联抓拍')} · {formatVisitorCode(previewEvent.visitor_seq, previewEvent.visitor_id)}
                  </strong>
                  <span>
                    {visitorTimeline.loading
                      ? tr('正在加载…')
                      : trf('共 __VAR0__ 条', [String(visitorTimeline.events.length)])}
                  </span>
                </div>
                {visitorTimeline.loading ? (
                  <div className="people-flow__visitor-timeline-loading">
                    <Spin size="small" />
                  </div>
                ) : visitorTimeline.events.length > 0 ? (
                  <div className="people-flow__visitor-timeline-strip">
                    {visitorTimeline.events.map((rel) => {
                      const relIsIn = rel.direction === 'in';
                      const relUrl = crops.getUrl(rel.event_id);
                      const isCurrent = rel.event_id === previewEvent.event_id;
                      return (
                        <button
                          key={rel.event_id}
                          type="button"
                          className={`people-flow__timeline-item ${relIsIn ? 'is-in' : 'is-out'}${isCurrent ? ' is-current' : ''}`}
                          onClick={() => setPreviewEvent(rel)}
                        >
                          <div className="people-flow__timeline-thumb">
                            {relUrl ? (
                              <img src={relUrl} alt={rel.gate_name || tr('未命名通道')} />
                            ) : (
                              <UserOutlined />
                            )}
                            <span className="people-flow__timeline-dir-wrap">
                              <StatusBadge
                                status={relIsIn ? 'FLOW_IN' : 'FLOW_OUT'}
                                tone={relIsIn ? 'info' : 'success'}
                                size="small"
                                showIcon={false}
                                text={relIsIn ? tr('进') : tr('出')}
                              />
                            </span>
                          </div>
                          <time>{formatTime.format(rel.occurred_at * 1000)}</time>
                          <span title={rel.gate_name || tr('未命名通道')}>
                            {rel.gate_name || tr('未命名通道')}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            )}
          </div>
        )}
      </AppModal>
    </section>
  );
}
