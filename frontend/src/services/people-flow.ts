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

export interface FlowSummary {
  day_start: number;
  end: number;
  updated_at: number;
  hours: Array<FlowCounts & { start: number }>;
  gates: Array<FlowCounts & { workflow_id: number; source_id: number; node_id: string; gate_id: string; gate_name: string }>;
  previous: FlowCounts;
}

export interface FlowSettings {
  title: string;
  can_edit: boolean;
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

export function updateFlowSettings(title: string) {
  return request<FlowSettings>('/api/people-flow/settings', {
    method: 'PUT',
    data: { title },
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

export function getFlowEvents(
  date: string,
  workflowIds: number[],
  options: { direction?: FlowDirection; limit?: number },
  signal: AbortSignal,
) {
  const params = new URLSearchParams({ date });
  workflowIds.forEach((id) => params.append('workflow_id', String(id)));
  if (options.direction) params.set('direction', options.direction);
  if (options.limit) params.set('limit', String(options.limit));
  return request<FlowEventsResponse>('/api/people-flow/events', { params, signal });
}

export function getFlowEventCrop(eventId: string, signal?: AbortSignal) {
  return request<Blob>(`/api/people-flow/events/${encodeURIComponent(eventId)}/crop`, {
    responseType: 'blob',
    signal,
  });
}

export function getFlowEventFrame(eventId: string, signal?: AbortSignal) {
  return request<Blob>(`/api/people-flow/events/${encodeURIComponent(eventId)}/frame`, {
    responseType: 'blob',
    signal,
  });
}
