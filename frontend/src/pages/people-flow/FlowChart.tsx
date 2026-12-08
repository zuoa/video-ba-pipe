import { useEffect, useMemo, useRef, useState } from 'react';
import { tr } from '@/i18n/tr';
import type { FlowTrendPeriod, FlowTrendValues } from '@/services/people-flow';

export interface FlowPoint extends FlowTrendValues {
  hour: number;
}

export interface FlowChartBucket {
  label: string;
  title: string;
  values?: FlowTrendValues | null;
}

export type FlowTrendMetric = 'flow' | 'occupancy' | 'uv';
export type FlowChartType = 'line' | 'bars' | 'heatmap';

type Series = {
  field: keyof FlowTrendValues;
  label: string;
  tone: string;
  color: string;
};

const SERIES: Record<FlowTrendMetric, Series[]> = {
  flow: [
    { field: 'in_count', label: '进入人次', tone: 'is-in', color: '--flow-in' },
    { field: 'out_count', label: '离开人次', tone: 'is-out', color: '--flow-out' },
  ],
  occupancy: [{ field: 'occupancy', label: '估算在场', tone: 'is-occupancy', color: '--flow-occupancy' }],
  uv: [
    { field: 'new_visitors', label: '每小时首次进入', tone: 'is-in', color: '--flow-in' },
    { field: 'cumulative_uv', label: '当日累计去重进入', tone: 'is-uv', color: '--flow-uv' },
  ],
};

const PERIOD_SERIES: Record<FlowTrendMetric, Series[]> = {
  flow: SERIES.flow,
  occupancy: [{ ...SERIES.occupancy[0], label: '估算峰值在场' }],
  uv: [{ ...SERIES.uv[0], label: '按日去重进入' }],
};

const LEFT = 48;
const RIGHT = 14;
const TOP = 13;
const BOTTOM = 32;
const HEAT_LEVELS = [0, 1, 2, 3, 4, 5];

export function hourLabel(hour: number) {
  return `${String(hour).padStart(2, '0')}:00`;
}

function tickStep(maximum: number) {
  const target = Math.max(1, maximum / 5);
  const magnitude = 10 ** Math.floor(Math.log10(target));
  const step = [1, 2, 2.5, 5, 10].find((value) => value * magnitude >= target) ?? 10;
  return Math.ceil(step * magnitude);
}

function seriesMaximum(buckets: FlowChartBucket[], series: Series[]) {
  return Math.max(0, ...buckets.flatMap(({ values }) => series.map(({ field }) => values?.[field] ?? 0)));
}

export function FlowLegend({ metric, period }: { metric: FlowTrendMetric; period: FlowTrendPeriod }) {
  const series = period === 'day' ? SERIES[metric] : PERIOD_SERIES[metric];
  return (
    <div className="people-flow__legend">
      {series.map(({ field, label, tone }) => (
        <span key={field}><i className={`people-flow__dot ${tone}`} aria-hidden="true" />{tr(label)}</span>
      ))}
    </div>
  );
}

export function FlowHeatmap({ buckets, metric, period, numbers }: {
  buckets: FlowChartBucket[];
  metric: FlowTrendMetric;
  period: FlowTrendPeriod;
  numbers: Intl.NumberFormat;
}) {
  const series = period === 'day' ? SERIES[metric] : PERIOD_SERIES[metric];
  const maximum = seriesMaximum(buckets, series);
  const compact = useMemo(() => new Intl.NumberFormat(numbers.resolvedOptions().locale, {
    notation: 'compact',
    maximumFractionDigits: 1,
  }), [numbers]);
  const label = tr('分时客流热力图');

  return (
    <div className="people-flow__chart people-flow__heatmap">
      <div className="people-flow__heatmap-scroll" tabIndex={0} role="region" aria-label={label}>
        <table aria-label={label} style={{ minWidth: 112 + buckets.length * 28 }}>
          <thead>
            <tr>
              <td className="people-flow__heatmap-label" />
              {buckets.map(({ label: axisLabel, title }, index) => (
                <th key={index} scope="col" aria-label={title}>
                  {period === 'day' ? axisLabel.slice(0, 2) : axisLabel}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {series.map(({ field, label: seriesLabel }) => (
              <tr key={field}>
                <th scope="row" className="people-flow__heatmap-label">{tr(seriesLabel)}</th>
                {buckets.map(({ title, values }, index) => {
                  const value = values ? (values[field] ?? 0) : undefined;
                  const fullValue = value === undefined ? tr('暂无时段数据') : numbers.format(value);
                  const level = value === undefined ? undefined : maximum ? Math.ceil(value / maximum * 5) : 0;
                  return (
                    <td key={index} data-level={level} title={`${title} · ${fullValue}`} aria-label={fullValue}>
                      {value === undefined ? '—' : value >= 1000 ? compact.format(value) : fullValue}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {maximum > 0 && (
        <div className="people-flow__heatmap-scale">
          <span>{numbers.format(0)}</span>
          <div aria-hidden="true">{HEAT_LEVELS.map((level) => <i key={level} data-level={level} />)}</div>
          <span>{numbers.format(maximum)}</span>
        </div>
      )}
    </div>
  );
}

export default function FlowChart({ buckets, metric, period, type, label, numbers }: {
  buckets: FlowChartBucket[];
  metric: FlowTrendMetric;
  period: FlowTrendPeriod;
  type: Exclude<FlowChartType, 'heatmap'>;
  label: string;
  numbers: Intl.NumberFormat;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [hover, setHover] = useState<number | null>(null);
  const [focus, setFocus] = useState<number | null>(null);
  const series = period === 'day' ? SERIES[metric] : PERIOD_SERIES[metric];
  const maximum = useMemo(() => seriesMaximum(buckets, series), [buckets, series]);
  const points = useMemo(() => buckets.flatMap(({ values }, index) => values ? [{ index, values }] : []), [buckets]);
  const activeIndex = hover ?? focus ?? -1;
  const active = buckets[activeIndex];
  const plotWidth = Math.max(0, size.width - LEFT - RIGHT);
  const spacing = plotWidth / buckets.length;
  const activeX = active?.values ? LEFT + spacing * (activeIndex + 0.5) : 0;

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize({ width, height });
    });
    observer.observe(canvas);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !buckets.length || !spacing || !size.height) return;
    const { width, height } = size;
    const pixelRatio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * pixelRatio);
    canvas.height = Math.round(height * pixelRatio);
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(pixelRatio, pixelRatio);

    const css = getComputedStyle(canvas);
    const axisColor = css.getPropertyValue('--flow-text-secondary').trim();
    const gridColor = css.getPropertyValue('--app-line-soft').trim();
    const axisLineColor = css.getPropertyValue('--flow-axis').trim();
    const bottom = height - BOTTOM;
    const step = tickStep(maximum);
    const topValue = Math.max(3 * step, Math.ceil(maximum / step) * step);
    const x = (index: number) => LEFT + spacing * (index + 0.5);
    const y = (value: number) => bottom - (value / topValue) * (bottom - TOP);
    ctx.font = '12px SFMono-Regular, Consolas, monospace';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'right';

    for (let value = 0; value <= topValue; value += step) {
      ctx.strokeStyle = value === 0 ? axisLineColor : gridColor;
      ctx.setLineDash(value === 0 ? [] : [3, 3]);
      ctx.beginPath();
      ctx.moveTo(LEFT, y(value));
      ctx.lineTo(width - RIGHT, y(value));
      ctx.stroke();
      ctx.fillStyle = axisColor;
      const compact = value < 10000 ? numbers.format(value) : `${value / 1000}k`;
      ctx.fillText(compact, LEFT - 8, y(value));
    }
    ctx.setLineDash([]);
    ctx.strokeStyle = axisLineColor;
    ctx.beginPath();
    ctx.moveTo(LEFT, TOP);
    ctx.lineTo(LEFT, bottom);
    ctx.stroke();
    ctx.textAlign = 'center';
    const labelWidth = Math.max(...buckets.map((bucket) => ctx.measureText(bucket.label).width)) + 10;
    const labelStep = Math.max(1, Math.ceil(labelWidth / spacing));
    for (let index = 0; index < buckets.length; index += labelStep) {
      ctx.fillText(buckets[index].label, x(index), bottom + 16);
    }

    if (active?.values) {
      ctx.strokeStyle = axisLineColor;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(activeX, TOP);
      ctx.lineTo(activeX, bottom);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';

    for (const [seriesIndex, { field, color }] of series.entries()) {
      const ink = css.getPropertyValue(color).trim();
      const pointY = (point: (typeof points)[number]) => y(point.values[field] ?? 0);
      ctx.fillStyle = ink;
      if (type === 'bars') {
        const barWidth = Math.min(24, spacing * (series.length === 1 ? 0.58 : 0.35));
        const shift = (seriesIndex - (series.length - 1) / 2) * (barWidth + 2) - barWidth / 2;
        for (const point of points) {
          const barTop = pointY(point);
          if (barTop >= bottom) continue;
          ctx.beginPath();
          if (ctx.roundRect) ctx.roundRect(x(point.index) + shift, barTop, barWidth, bottom - barTop, [3, 3, 0, 0]);
          else ctx.rect(x(point.index) + shift, barTop, barWidth, bottom - barTop);
          ctx.fill();
        }
        continue;
      }
      if (!points.length) continue;

      ctx.beginPath();
      points.forEach((point, index) => {
        if (index === 0) ctx.moveTo(x(point.index), pointY(point));
        else {
          const previous = points[index - 1];
          const middle = (x(previous.index) + x(point.index)) / 2;
          ctx.bezierCurveTo(middle, pointY(previous), middle, pointY(point), x(point.index), pointY(point));
        }
      });
      ctx.strokeStyle = ink;
      ctx.lineWidth = 2.5;
      ctx.setLineDash(seriesIndex === 0 ? [] : [6, 3]);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.lineTo(x(points[points.length - 1].index), bottom);
      ctx.lineTo(x(points[0].index), bottom);
      ctx.closePath();
      const shade = ctx.createLinearGradient(0, TOP, 0, bottom);
      shade.addColorStop(0, `${ink}33`);
      shade.addColorStop(1, `${ink}08`);
      ctx.fillStyle = shade;
      ctx.fill();

      ctx.fillStyle = ink;
      for (const point of points) {
        ctx.beginPath();
        ctx.arc(x(point.index), pointY(point), point.index === activeIndex ? 5 : 3.9, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }
    }
  }, [size, spacing, active, activeIndex, activeX, type, series, maximum, points, buckets, numbers]);

  return (
    <div
      className="people-flow__chart"
      tabIndex={points.length ? 0 : undefined}
      aria-label={label}
      onPointerMove={(event) => {
        const x = event.clientX - event.currentTarget.getBoundingClientRect().left;
        const index = Math.floor((x - LEFT) / spacing);
        setHover(buckets[index]?.values ? index : null);
      }}
      onPointerLeave={() => setHover(null)}
      onFocus={() => setFocus(points.length - 1)}
      onBlur={() => setFocus(null)}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          setFocus(null);
          setHover(null);
        }
        if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
          event.preventDefault();
          setHover(null);
          const offset = event.key === 'ArrowLeft' ? -1 : 1;
          setFocus((index) => Math.max(0, Math.min(points.length - 1, (index ?? 0) + offset)));
        }
      }}
    >
      <canvas ref={canvasRef} aria-hidden="true" />
      {active?.values && (
        <div className="people-flow__chart-tooltip" role="status" style={{ left: Math.min(Math.max(6, activeX + 10), Math.max(6, size.width - 234)) }}>
          <strong>{active.title}</strong>
          {series.map(({ field, label: seriesLabel, tone }) => (
            <span key={field}>
              <i className={`people-flow__dot ${tone}`} aria-hidden="true" />{tr(seriesLabel)}
              <b>{numbers.format(active.values?.[field] ?? 0)}</b>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
