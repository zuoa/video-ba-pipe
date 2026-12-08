import { useEffect, useRef, useState } from 'react';
import { getFlowEvents, type FlowCrossingEvent, type FlowDirectionFilter } from '@/services/people-flow';

const REFRESH_MS = 5000;
const PAGE_SIZE = 100;

type WallEvents = {
  key: string;
  events: FlowCrossingEvent[];
  total: number;
  hasMore: boolean;
  refreshFailed?: boolean;
  moreStatus?: 'loading' | 'failed';
  firstAppendedId?: string;
};

function isOlder(a: FlowCrossingEvent, b: FlowCrossingEvent) {
  return a.occurred_at < b.occurred_at || (a.occurred_at === b.occurred_at && a.event_id < b.event_id);
}

export function useFlowWallEvents(date: string, ids: string, direction: FlowDirectionFilter, onlyUnique: boolean, live: boolean, revision: number) {
  const key = `${date}/${ids}/${direction}/${onlyUnique}/${revision}`;
  const [state, setState] = useState<WallEvents>();
  const loadMoreRef = useRef<() => void>();

  useEffect(() => {
    if (!ids) return;
    const controller = new AbortController();
    const { signal } = controller;
    const workflowIds = ids.split(',').map(Number);
    let current: WallEvents = { key, events: [], total: 0, hasMore: false };
    let expanded = false;
    let refreshRequest: Promise<void> | undefined;
    let timer: number;
    setState(undefined);

    function fetchPage(before?: FlowCrossingEvent) {
      return getFlowEvents(date, workflowIds, {
        direction: direction === 'all' ? undefined : direction,
        onlyUnique,
        limit: PAGE_SIZE,
        before,
      }, signal);
    }

    function publish(next: Partial<WallEvents>) {
      if (signal.aborted) return;
      current = { ...current, ...next };
      setState(current);
    }

    async function reloadAll() {
      const first = await fetchPage();
      const events = [...first.events];
      let batch = first.events;
      while (!signal.aborted && batch.length === PAGE_SIZE && events.length < first.total) {
        const response = await fetchPage(batch[batch.length - 1]);
        batch = response.events;
        events.push(...batch);
      }
      return { events, total: first.total };
    }

    async function refresh() {
      try {
        const response = await fetchPage();
        if (signal.aborted) return;
        const events = [...response.events];
        const previousBoundary = current.events[Math.min(PAGE_SIZE, current.events.length) - 1];
        if (expanded && previousBoundary && events.length < response.total) {
          // Catch up if more than one page arrived between polls, then retain the loaded history.
          let batch = events;
          let boundary = batch[batch.length - 1];
          while (batch.length === PAGE_SIZE && isOlder(previousBoundary, boundary)) {
            const next = await fetchPage(boundary);
            if (signal.aborted) return;
            batch = next.events;
            events.push(...batch);
            boundary = events[events.length - 1];
          }
          if (boundary && batch.length === PAGE_SIZE) {
            const visitorIds = onlyUnique ? new Set(events.map(({ visitor_id }) => visitor_id)) : undefined;
            for (const item of current.events) {
              if (isOlder(item, boundary) && !visitorIds?.has(item.visitor_id)) events.push(item);
            }
          }
        }
        publish({ events, total: response.total, hasMore: events.length < response.total, refreshFailed: false });
      } catch {
        publish({ refreshFailed: true });
      }
    }

    async function poll() {
      if (current.moreStatus !== 'loading' && (!live || !document.hidden)) {
        refreshRequest = refresh();
        await refreshRequest;
        refreshRequest = undefined;
      }
      if (live && !signal.aborted) timer = window.setTimeout(poll, REFRESH_MS);
    }

    loadMoreRef.current = async () => {
      if (!current.hasMore || current.moreStatus === 'loading') return;
      publish({ moreStatus: 'loading' });
      await refreshRequest;
      const before = current.events[current.events.length - 1];
      if (signal.aborted || !before || !current.hasMore) {
        publish({ moreStatus: undefined });
        return;
      }
      try {
        const response = await fetchPage(before);
        if (signal.aborted) return;
        const visitorIds = onlyUnique ? new Set(response.events.map(({ visitor_id }) => visitor_id)) : undefined;
        const retained = visitorIds
          ? current.events.filter(({ visitor_id }) => !visitorIds.has(visitor_id))
          : current.events;
        let events = [...retained, ...response.events];
        let total = response.total;
        let firstAppendedId: string | undefined = response.events[0]?.event_id;
        if (response.events.length < PAGE_SIZE && events.length !== total) {
          // A crossing can be written late inside the loaded time range.
          const previousIds = new Set(current.events.map(({ event_id }) => event_id));
          ({ events, total } = await reloadAll());
          firstAppendedId = events.find(({ event_id }) => !previousIds.has(event_id))?.event_id;
        }
        expanded = true;
        publish({
          events,
          total,
          hasMore: events.length < total,
          moreStatus: undefined,
          firstAppendedId,
        });
      } catch {
        publish({ moreStatus: 'failed' });
      }
    };

    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      loadMoreRef.current = undefined;
    };
  }, [date, direction, ids, key, live, onlyUnique]);

  return {
    current: state?.key === key ? state : undefined,
    loadMore: () => loadMoreRef.current?.(),
  };
}
