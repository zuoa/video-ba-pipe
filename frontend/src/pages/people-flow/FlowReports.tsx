import { useMemo } from 'react';
import { getDateLocale, tr, trf } from '@/i18n/tr';
import type { FlowSummary, FlowWorkflow } from '@/services/people-flow';
import { hourLabel } from './FlowChart';

const GATE_COLORS = ['#2b83fc', '#26c1b4', '#8b6bf4', '#ffab4b', '#4781a2', '#bc6b85'];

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

export function FlowHeatmap({ summary, dayStart, numbers }: { summary?: FlowSummary; dayStart: number; numbers: Intl.NumberFormat }) {
  const { days, hours } = useMemo(() => {
    const format = new Intl.DateTimeFormat(getDateLocale(), {
      timeZone: 'Asia/Shanghai', weekday: 'short',
    });
    const dateFormat = new Intl.DateTimeFormat(getDateLocale(), {
      timeZone: 'Asia/Shanghai', weekday: 'short', month: '2-digit', day: '2-digit',
    });
    const volumes = new Map(summary?.hours.map((hour) => [hour.start, hour.in_count + hour.out_count]));
    let firstHour = 8;
    for (const [timestamp, count] of volumes) {
      if (!count) continue;
      const localHour = ((timestamp - dayStart) / 3600 % 24 + 24) % 24;
      firstHour = Math.min(firstHour, Math.floor(localHour / 2) * 2);
    }
    const hours = Array.from({ length: (24 - firstHour) / 2 }, (_, index) => firstHour + index * 2);
    const days = Array.from({ length: 7 }, (_, index) => {
      const start = dayStart - (6 - index) * 86400;
      return {
        label: format.format(start * 1000),
        date: dateFormat.format(start * 1000),
        start,
        cells: hours.map((hour) => {
          const timestamp = start + hour * 3600;
          const count = (volumes.get(timestamp) ?? 0) + (volumes.get(timestamp + 3600) ?? 0);
          return { timestamp, count, available: !!summary && timestamp < summary.end };
        }),
      };
    });
    return { days, hours };
  }, [summary, dayStart]);
  const peak = Math.max(0, ...days.flatMap((day) => day.cells.map((cell) => cell.count)));

  return (
    <section className="people-flow__panel people-flow__heatmap">
      <div className="people-flow__panel-head"><h2>{tr('分时客流热力分析')}</h2><span className="people-flow__panel-meta">{tr('近 7 天')}</span></div>
      <div className="people-flow__heatmap-content">
        <div className="people-flow__heatmap-scroll">
          <table aria-label={tr('近 7 天每两小时进出总人次')}>
            <thead><tr><td />{hours.map((hour) => <th key={hour} scope="col">{hourLabel(hour)}</th>)}</tr></thead>
            <tbody>
              {days.map((day) => (
                <tr key={day.start}>
                  <th scope="row" title={day.date}>{day.label}</th>
                  {day.cells.map((cell, index) => {
                    const hour = hours[index];
                    const label = `${day.date} ${hourLabel(hour)} – ${hourLabel(hour + 2)} · ${cell.available ? numbers.format(cell.count) : '—'}`;
                    const level = peak ? Math.ceil(5 * cell.count / peak) : 0;
                    return <td key={cell.timestamp} aria-label={label} title={label} data-level={cell.available ? level : undefined} />;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="people-flow__heat-key" title={tr('进出人次')}>
          <span>{tr('高客流')}</span>
          <div>{[5, 4, 3, 2, 1, 0].map((level) => <i key={level} data-level={level} />)}</div>
          <span>{tr('低客流')}</span>
        </div>
      </div>
    </section>
  );
}
