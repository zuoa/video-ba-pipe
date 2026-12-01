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

export function getFlowWorkflows(signal: AbortSignal) {
  return request<{ workflows: FlowWorkflow[] }>('/api/people-flow/workflows', { signal });
}

export function getFlowSummary(date: string, workflowIds: number[], signal: AbortSignal) {
  const params = new URLSearchParams({ date });
  workflowIds.forEach((id) => params.append('workflow_id', String(id)));
  return request<FlowSummary>('/api/people-flow/summary', { params, signal });
}
