import { request } from '@umijs/max';

export interface FlowCounts {
  in_count: number;
  out_count: number;
}

export interface FlowWorkflow {
  id: number;
  name: string;
  is_active: boolean;
  source: { id: number; name: string; source_code: string } | null;
}

export interface FlowDedupConfig {
  enabled: boolean;
  model_bundle_id: number | null;
  reid_backend: string;
  same_camera_threshold: number;
  cross_camera_threshold: number;
  min_crop_height: number;
  min_cross_camera_seconds: number;
  embedding_retention_days: number;
}

export interface FlowDedupRuntime {
  worker_alive: boolean;
  active_bundle_id: number | null;
  active_bundle_name: string | null;
  active_model_contract: string | null;
  active_backend: string | null;
  pending_count: number;
  recomputing_date: string | null;
  last_error: string | null;
  updated_at: number | null;
}

export interface FlowDedupHour {
  start: number;
  new_visitors: number;
  cumulative_uv: number;
}

export interface FlowDedupSummary {
  enabled: boolean;
  model_name: string | null;
  model_contract?: string | null;
  unique_visitors: number;
  deduped_in_count: number;
  repeat_entries: number;
  dedup_rate: number;
  coverage_rate: number;
  pending_count: number;
  low_quality_count: number;
  failed_count?: number;
  previous_unique_visitors: number;
  hours: FlowDedupHour[];
  daily_7d: Array<{ day_start: number; unique_visitors: number }>;
}

export interface FlowSummary {
  day_start: number;
  end: number;
  updated_at: number;
  hours: Array<FlowCounts & { start: number }>;
  peak_occupancy?: {
    count: number;
    hour_start: number | null;
    details_incomplete: boolean;
  };
  gates: Array<
    FlowCounts & {
      workflow_id: number;
      source_id: number;
      node_id: string;
      gate_id: string;
      gate_name: string;
      unique_visitors?: number;
    }
  >;
  previous: FlowCounts;
  previous_week?: FlowCounts | null;
  dedup?: FlowDedupSummary;
}

export type FlowTrendPeriod = 'day' | 'week' | 'month' | 'year';

export interface FlowTrendValues extends FlowCounts {
  occupancy: number;
  new_visitors?: number;
  cumulative_uv?: number;
}

export interface FlowTrendResponse {
  live: boolean;
  buckets: Array<{ start: number; end: number; values: FlowTrendValues | null }>;
}

export interface FlowSettings {
  title: string;
  can_edit: boolean;
  dedup?: FlowDedupConfig;
  dedup_runtime?: FlowDedupRuntime;
}

export interface FlowDedupRecomputeResponse {
  date: string;
  queued_events: number;
  status: string;
}

export interface FlowRegion {
  id: string;
  name: string;
  workflow_ids: number[];
}

export interface FlowRegionSettings {
  regions: FlowRegion[];
  version: string;
  configured: boolean;
  can_edit: boolean;
}

export type FlowRegionDraft = Omit<FlowRegion, 'id'> & { id?: string };

export type FlowDirection = 'in' | 'out';
export type FlowDirectionFilter = 'all' | FlowDirection;
export type FlowFramePoint = [number, number];

export interface FlowFrameOverlay {
  gate: [FlowFramePoint, FlowFramePoint];
  trajectory: FlowFramePoint[];
}

export interface FlowCrossingEvent {
  event_id: string;
  workflow_id: number;
  source_id: number;
  node_id: string;
  gate_id: string;
  gate_name: string;
  direction: FlowDirection;
  occurred_at: number;
  track_id: number;
  has_crop: boolean;
  has_frame: boolean;
  bbox?: [number, number, number, number] | null;
  visitor_id?: string | null;
  visitor_seq?: number | null;
  dedup_status?: string | null;
  dedup_similarity?: number | null;
  visit_seq?: number | null;
  visitor_in_count?: number | null;
}

export interface FlowEventsResponse {
  day_start: number;
  end: number;
  updated_at: number;
  total: number;
  events: FlowCrossingEvent[];
}

export function getFlowSettings(signal?: AbortSignal) {
  return request<FlowSettings>('/api/people-flow/settings', { signal });
}

export function getFlowDisplaySettings() {
  return request<{ enabled: boolean }>('/api/people-flow/display/settings');
}

export function updateFlowDisplaySettings(enabled: boolean) {
  return request<{ enabled: boolean }>('/api/people-flow/display/settings', {
    method: 'PUT',
    data: { enabled },
  });
}

export function updateFlowSettings(
  payload: string | { title?: string; dedup?: Partial<FlowDedupConfig> },
) {
  const data = typeof payload === 'string' ? { title: payload } : payload;
  return request<FlowSettings>('/api/people-flow/settings', {
    method: 'PUT',
    data,
  });
}

export function recomputeFlowDedup(date: string) {
  return request<FlowDedupRecomputeResponse>('/api/people-flow/dedup/recompute', {
    method: 'POST',
    data: { date },
  });
}

export function getFlowRegions(signal: AbortSignal) {
  return request<FlowRegionSettings>('/api/people-flow/regions', { signal });
}

export function updateFlowRegions(regions: FlowRegionDraft[], version: string) {
  return request<FlowRegionSettings>('/api/people-flow/regions', {
    method: 'PUT',
    data: { regions, version },
  });
}

export function getFlowWorkflows(signal: AbortSignal) {
  return request<{ workflows: FlowWorkflow[] }>('/api/people-flow/workflows', { signal });
}

export function getFlowSummary(date: string, workflowIds: number[], signal: AbortSignal) {
  const params = new URLSearchParams({ date });
  workflowIds.forEach((id) => params.append('workflow_id', String(id)));
  return request<FlowSummary>('/api/people-flow/summary', { params, signal });
}

export function getFlowTrend(
  date: string,
  workflowIds: number[],
  period: Exclude<FlowTrendPeriod, 'day'>,
  includeUnique: boolean,
  signal: AbortSignal,
) {
  const params = new URLSearchParams({ date, period });
  workflowIds.forEach((id) => params.append('workflow_id', String(id)));
  if (includeUnique) params.set('include_unique', 'true');
  return request<FlowTrendResponse>('/api/people-flow/trend', { params, signal });
}

export function getFlowEvents(
  date: string,
  workflowIds: number[],
  options: {
    direction?: FlowDirection;
    limit?: number;
    offset?: number;
    before?: Pick<FlowCrossingEvent, 'occurred_at' | 'event_id'>;
    onlyUnique?: boolean;
    visitorId?: string;
  },
  signal: AbortSignal,
) {
  const params = new URLSearchParams({ date });
  workflowIds.forEach((id) => params.append('workflow_id', String(id)));
  if (options.direction) params.set('direction', options.direction);
  if (options.limit) params.set('limit', String(options.limit));
  if (options.offset) params.set('offset', String(options.offset));
  if (options.before) {
    params.set('before_at', String(options.before.occurred_at));
    params.set('before_id', options.before.event_id);
  }
  if (options.onlyUnique) params.set('only_unique', 'true');
  if (options.visitorId) params.set('visitor_id', options.visitorId);
  return request<FlowEventsResponse>('/api/people-flow/events', { params, signal });
}

export function getFlowEventCrop(eventId: string, signal?: AbortSignal) {
  return request<Blob>(`/api/people-flow/events/${encodeURIComponent(eventId)}/crop`, {
    responseType: 'blob',
    signal,
  });
}

function isFramePoint(point: unknown): point is FlowFramePoint {
  return Array.isArray(point) && point.length === 2 && point.every(Number.isFinite);
}

function parseFrameOverlay(raw: unknown): FlowFrameOverlay | undefined {
  if (typeof raw !== 'string') return undefined;
  try {
    const overlay = JSON.parse(raw);
    if (
      Array.isArray(overlay?.gate) && overlay.gate.length === 2 && overlay.gate.every(isFramePoint) &&
      Array.isArray(overlay.trajectory) && overlay.trajectory.length >= 2 && overlay.trajectory.every(isFramePoint)
    ) {
      return overlay;
    }
  } catch {
    // The frame can still be viewed if overlay metadata is unavailable.
  }
  return undefined;
}

export async function getFlowEventFrame(eventId: string, signal?: AbortSignal) {
  const response = await request<Blob>(`/api/people-flow/events/${encodeURIComponent(eventId)}/frame`, {
    responseType: 'blob',
    getResponse: true,
    signal,
  });
  return { blob: response.data, overlay: parseFrameOverlay(response.headers['x-people-flow-overlay']) };
}
