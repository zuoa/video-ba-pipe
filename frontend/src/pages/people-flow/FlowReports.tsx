import { useMemo } from 'react';
import { getDateLocale, tr, trf } from '@/i18n/tr';
import type { FlowSummary, FlowWorkflow } from '@/services/people-flow';
import { hourLabel, type FlowPoint } from './FlowChart';

const GATE_COLORS = ['#2b83fc', '#26c1b4', '#8b6bf4', '#ffab4b', '#4781a2', '#bc6b85'];

export function FlowTrendInsights({ summary, entryPeak, entered, numbers, percentChange }: {
  summary?: FlowSummary;
  entryPeak?: Pick<FlowPoint, 'hour' | 'in_count'>;
  entered: number;
  numbers: Intl.NumberFormat;
  percentChange: Intl.NumberFormat;
}) {
  const reportTime = useMemo(() => new Intl.DateTimeFormat(numbers.resolvedOptions().locale, {
    timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }), [numbers]);
  const elapsed = summary ? summary.end - summary.day_start : 0;
  const endLabel = elapsed >= 86400 ? '24:00' : summary ? reportTime.format(summary.end * 1000) : '';
  const peakEnd = entryPeak && (elapsed < (entryPeak.hour + 1) * 3600 ? endLabel : hourLabel(entryPeak.hour + 1));
  const lastWeek = summary?.previous_week?.in_count;
  const change = lastWeek === undefined ? '—' : lastWeek === 0
    ? tr('上周同期为 0')
    : percentChange.format((entered - lastWeek) / lastWeek);

  return (
    <dl className="people-flow__trend-insights">
      <div>
        <dt>{tr('入场高峰')}</dt>
        <dd>
          <strong>{entryPeak ? `${hourLabel(entryPeak.hour)} – ${peakEnd}` : '—'}</strong>
          {entryPeak ? <span>{numbers.format(entryPeak.in_count)} {tr('人次')}</span> : summary && <span>{tr('暂无入场记录')}</span>}
        </dd>
      </div>
      <div>
        <dt>{tr('上周同期入场对比')}{endLabel && <span>{`00:00 – ${endLabel}`}</span>}</dt>
        <dd>
          <strong>{change}</strong>
          {lastWeek !== undefined ? (
            <span>{trf('本期 __VAR0__ · 上周 __VAR1__ 人次', [numbers.format(entered), numbers.format(lastWeek)])}</span>
          ) : summary && <span>{tr('上周同期数据暂不可用')}</span>}
        </dd>
      </div>
    </dl>
  );
}

export function GateDistribution({ gates, workflows, entered, numbers }: {
  gates: FlowSummary['gates'];
  workflows: FlowWorkflow[];
  entered?: number;
  numbers: Intl.NumberFormat;
}) {
  const records = useMemo(() => {
    const workflowById = new Map(workflows.map((workflow) => [workflow.id, workflow]));
    let angle = 0;
    return [...gates].sort((a, b) => b.in_count - a.in_count || b.out_count - a.out_count).map((gate, index) => {
      const share = entered ? gate.in_count / entered : 0;
      const color = GATE_COLORS[index % GATE_COLORS.length];
      const workflow = workflowById.get(gate.workflow_id);
      const source = workflow?.source?.id === gate.source_id ? workflow.source.name : trf('视频源 #__VAR0__', [gate.source_id]);
      const arc = `${color} ${angle}turn ${Math.min(1, angle + share)}turn`;
      angle += share;
      return { ...gate, color, share, arc, origin: [workflow?.name, source].filter(Boolean).join(' · ') };
    });
  }, [gates, workflows, entered]);
  const percentage = new Intl.NumberFormat(getDateLocale(), { style: 'percent', maximumFractionDigits: 1 });

  return (
    <section className="people-flow__panel people-flow__distribution">
      <div className="people-flow__panel-head"><h2>{tr('各入口客流分布')}</h2></div>
      <div className="people-flow__distribution-content">
        <div className="people-flow__ring" style={entered ? { background: `conic-gradient(${records.map((gate) => gate.arc).join(', ')})` } : undefined}>
          <div><strong>{entered === undefined ? '—' : numbers.format(entered)}</strong><span>{tr('总进入人次')}</span></div>
        </div>
        {records.length ? (
          <ul className="people-flow__gates">
            {records.map((gate) => (
              <li key={JSON.stringify([gate.workflow_id, gate.source_id, gate.node_id, gate.gate_id])}>
                <i className="people-flow__dot" style={{ background: gate.color }} />
                <div><strong title={gate.gate_name || gate.gate_id}>{gate.gate_name || gate.gate_id}</strong><small title={gate.origin}>{gate.origin}</small></div>
                <b className="people-flow__gate-count">
                  <span>{numbers.format(gate.in_count)} <small>{tr('人次')}</small></span>
                  {gate.unique_visitors != null && (
                    <em
                      className="people-flow__gate-uv"
                      title={tr('单点位独立访客数（跨点位去重后全局 UV 可能小于各点位 UV 之和）')}
                    >
                      UV {numbers.format(gate.unique_visitors)}
                    </em>
                  )}
                </b>
                <span>{percentage.format(gate.share)}</span>
              </li>
            ))}
          </ul>
        ) : <p className="people-flow__no-gates">{tr('暂无入口计数')}</p>}
      </div>
    </section>
  );
}
