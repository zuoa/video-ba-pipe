import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeftOutlined, CameraOutlined } from '@ant-design/icons';
import { Button, Pagination, Spin } from 'antd';
import { AppModal } from '@/components/common';
import { getDateLocale, tr, trf } from '@/i18n/tr';
import {
  getFlowEvents,
  type FlowCrossingEvent,
  type FlowEventsResponse,
  type FlowWorkflow,
} from '@/services/people-flow';
import { FlowCaptureCard, formatVisitorCode, useCropCache } from './FlowPhotoWall';

const PAGE_SIZE = 24;
const EMPTY_EVENTS: FlowCrossingEvent[] = [];

export default function FlowDedupGallery({ date, workflows, numbers, onClose }: {
  date: string;
  workflows: FlowWorkflow[];
  numbers: Intl.NumberFormat;
  onClose: () => void;
}) {
  const [representative, setRepresentative] = useState<FlowCrossingEvent>();
  const [visitorsPage, setVisitorsPage] = useState(1);
  const [recordsPage, setRecordsPage] = useState(1);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ key: string; visitorId?: string; data?: FlowEventsResponse }>();
  const titleRef = useRef<HTMLSpanElement>(null);
  const workflowMap = useMemo(() => new Map(workflows.map((workflow) => [workflow.id, workflow])), [workflows]);
  const workflowIds = useMemo(() => [...workflowMap.keys()], [workflowMap]);
  const locale = getDateLocale();
  const timeFormat = useMemo(() => new Intl.DateTimeFormat(locale, {
    timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }), [locale]);

  const visitorId = representative?.visitor_id || undefined;
  const page = visitorId ? recordsPage : visitorsPage;
  const setPage = visitorId ? setRecordsPage : setVisitorsPage;
  const requestKey = `${visitorId ?? ''}/${page}/${attempt}`;

  useEffect(() => {
    titleRef.current?.focus({ preventScroll: true });
  }, [visitorId]);

  useEffect(() => {
    const controller = new AbortController();
    getFlowEvents(
      date,
      workflowIds,
      {
        ...(visitorId ? { visitorId } : { onlyUnique: true, direction: 'in' }),
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      },
      controller.signal,
    ).then((data) => {
      if (controller.signal.aborted) return;
      const lastPage = Math.max(1, Math.ceil(data.total / PAGE_SIZE));
      if (page > lastPage) setPage(lastPage);
      setResult({ key: requestKey, visitorId, data });
    }).catch(() => {
      if (!controller.signal.aborted) setResult({ key: requestKey, visitorId });
    });
    return () => controller.abort();
  }, [date, page, requestKey, setPage, visitorId, workflowIds]);

  const current = result?.key === requestKey ? result : undefined;
  const events = current?.data?.events ?? EMPTY_EVENTS;
  const total = result && result.visitorId === visitorId ? result.data?.total : undefined;
  const crops = useCropCache(events);

  function showRecords(event: FlowCrossingEvent) {
    setRecordsPage(1);
    setRepresentative(event);
  }

  return (
    <AppModal
      open
      kind="media"
      size="xl"
      getContainer={false}
      onCancel={onClose}
      title={(
        <span ref={titleRef} tabIndex={-1}>
          {visitorId
            ? `${tr('同日关联抓拍')} · ${formatVisitorCode(representative?.visitor_seq, visitorId)}`
            : tr('去重进入抓拍')}
        </span>
      )}
      description={visitorId ? date : `${date} · ${tr('每位访客显示一张首次进入抓拍')}`}
      footer={total !== undefined && total > PAGE_SIZE ? (
        <Pagination current={page} total={total} pageSize={PAGE_SIZE} showSizeChanger={false} onChange={setPage} />
      ) : null}
    >
      <div className="people-flow__gallery" aria-busy={!current}>
        <div className="people-flow__gallery-toolbar">
          {visitorId && (
            <Button type="text" icon={<ArrowLeftOutlined />} onClick={() => setRepresentative(undefined)}>
              {tr('返回访客列表')}
            </Button>
          )}
          {total !== undefined && (
            <span className="people-flow__panel-meta">
              {visitorId ? trf('共 __VAR0__ 条', [numbers.format(total)]) : trf('共 __VAR0__ 位访客', [numbers.format(total)])}
            </span>
          )}
        </div>
        {!current ? (
          <div className="people-flow__wall-empty" role="status" aria-label={tr('正在加载…')}><Spin /></div>
        ) : !current.data ? (
          <div className="people-flow__wall-empty" role="status">
            <span>{tr('客流记录读取失败')}</span>
            <Button size="small" onClick={() => setAttempt((value) => value + 1)}>{tr('重试')}</Button>
          </div>
        ) : !events.length ? (
          <div className="people-flow__wall-empty" role="status">
            <CameraOutlined aria-hidden="true" />
            <span>{visitorId ? tr('暂无关联抓拍') : tr('暂无可查看的去重抓拍')}</span>
          </div>
        ) : (
          <div className="people-flow__wall-grid">
            {events.map((event) => (
              <FlowCaptureCard
                key={event.event_id}
                item={event}
                workflow={workflowMap.get(event.workflow_id)}
                timeLabel={timeFormat.format(event.occurred_at * 1000)}
                cropUrl={crops.getUrl(event.event_id)}
                cropFailed={crops.isFailed(event.event_id)}
                onSelect={visitorId ? undefined : showRecords}
                actionLabel={visitorId ? undefined : tr('查看关联抓拍')}
              />
            ))}
          </div>
        )}
      </div>
    </AppModal>
  );
}
