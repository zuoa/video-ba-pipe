import { useEffect, useMemo, useRef, useState } from 'react';
import { tr } from '@/i18n/tr';
import type { FlowCounts } from '@/services/people-flow';

export interface FlowPoint extends FlowCounts {
  hour: number;
  occupancy: number;
  new_visitors?: number;
  cumulative_uv?: number;
}

type ChartMode = 'flow' | 'occupancy' | 'uv' | 'bars';

const LEFT = 48;
const RIGHT = 14;
const TOP = 13;
const BOTTOM = 32;

export function hourLabel(hour: number) {
  return `${String(hour).padStart(2, '0')}:00`;
}

function tickStep(maximum: number) {
  const target = Math.max(1, maximum / 5);
  const magnitude = 10 ** Math.floor(Math.log10(target));
  const step = [1, 2, 2.5, 5, 10].find((value) => value * magnitude >= target) ?? 10;
  return Math.ceil(step * magnitude);
}

export default function FlowChart({ points, mode, label, numbers }: {
  points: FlowPoint[];
  mode: ChartMode;
  label: string;
  numbers: Intl.NumberFormat;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [hover, setHover] = useState<number | null>(null);
  const [focus, setFocus] = useState<number | null>(null);
  const { firstHour, lastHour, visiblePoints } = useMemo(() => {
    // Expand the default daytime window to include all hours with recorded activity.
    const traffic = points.filter(
      (point) => point.in_count || point.out_count || point.new_visitors || point.cumulative_uv,
    );
    const first = traffic[0]?.hour ?? 8;
    const last = traffic[traffic.length - 1]?.hour ?? 20;
    const firstHour = Math.min(8, 2 * Math.floor(first / 2));
    const lastHour = Math.min(23, Math.max(20, 2 * Math.ceil(last / 2)));
    return { firstHour, lastHour, visiblePoints: points.slice(firstHour, lastHour + 1) };
  }, [points]);
  const active = visiblePoints[hover ?? focus ?? -1];
  const occupancy = mode === 'occupancy';
  const uvMode = mode === 'uv';
  const plotWidth = Math.max(0, size.width - LEFT - RIGHT);
  const spacing = plotWidth / (lastHour - firstHour + 1);
  const activeX = active ? LEFT + spacing * (active.hour - firstHour + 0.5) : 0;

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
    if (!canvas || !spacing || !size.height) return;
    const { width, height } = size;
    const pixelRatio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * pixelRatio);
    canvas.height = Math.round(height * pixelRatio);
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(pixelRatio, pixelRatio);

    const css = getComputedStyle(canvas);
    const axisColor = css.getPropertyValue('--flow-text-secondary').trim();
    const gridColor = css.getPropertyValue('--flow-line').trim();
    const axisLineColor = css.getPropertyValue('--flow-axis').trim();
    const bottom = height - BOTTOM;
    const maximum = Math.max(
      0,
      ...points.map((point) =>
        uvMode
          ? Math.max(point.new_visitors ?? 0, point.cumulative_uv ?? 0)
          : occupancy
            ? point.occupancy
            : Math.max(point.in_count, point.out_count),
      ),
    );
    const step = tickStep(maximum);
    const topValue = Math.max(3 * step, Math.ceil(maximum / step) * step);
    const x = (hour: number) => LEFT + spacing * (hour - firstHour + 0.5);
    const y = (value: number) => bottom - (value / topValue) * (bottom - TOP);
    ctx.font = '13px Arial, sans-serif';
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
    const labelStep = spacing * 2 >= 54 ? 2 : spacing * 3 >= 54 ? 3 : spacing * 4 >= 44 ? 4 : 6;
    for (let hour = firstHour; hour <= lastHour; hour += labelStep) {
      ctx.fillText(hourLabel(hour), x(hour), bottom + 16);
    }

    if (active) {
      ctx.strokeStyle = axisLineColor;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(activeX, TOP);
      ctx.lineTo(activeX, bottom);
      ctx.stroke();
    }
    ctx.setLineDash([]);
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';

    if (uvMode) {
      if (visiblePoints.length) {
        const barInk = css.getPropertyValue('--flow-uv-bar').trim() || '#8bd5c5';
        const lineInk = css.getPropertyValue('--flow-uv').trim() || '#0f9f8a';
        const barWidth = Math.min(22, spacing * 0.44);
        ctx.fillStyle = barInk;
        for (const point of visiblePoints) {
          const val = point.new_visitors ?? 0;
          const barTop = y(val);
          if (barTop >= bottom) continue;
          ctx.beginPath();
          if (ctx.roundRect) {
            ctx.roundRect(x(point.hour) - barWidth / 2, barTop, barWidth, bottom - barTop, [4, 4, 0, 0]);
          } else {
            ctx.rect(x(point.hour) - barWidth / 2, barTop, barWidth, bottom - barTop);
          }
          ctx.fill();
        }

        ctx.beginPath();
        visiblePoints.forEach((point, index) => {
          const val = point.cumulative_uv ?? 0;
          if (index === 0) ctx.moveTo(x(point.hour), y(val));
          else {
            const previous = visiblePoints[index - 1];
            const prevVal = previous.cumulative_uv ?? 0;
            const middle = (x(previous.hour) + x(point.hour)) / 2;
            ctx.bezierCurveTo(middle, y(prevVal), middle, y(val), x(point.hour), y(val));
          }
        });
        ctx.strokeStyle = lineInk;
        ctx.lineWidth = 2.5;
        ctx.stroke();
        ctx.lineTo(x(visiblePoints[visiblePoints.length - 1].hour), bottom);
        ctx.lineTo(x(visiblePoints[0].hour), bottom);
        ctx.closePath();
        const shade = ctx.createLinearGradient(0, TOP, 0, bottom);
        shade.addColorStop(0, `${lineInk}33`);
        shade.addColorStop(1, `${lineInk}08`);
        ctx.fillStyle = shade;
        ctx.fill();

        ctx.fillStyle = lineInk;
        for (const point of visiblePoints) {
          const val = point.cumulative_uv ?? 0;
          ctx.beginPath();
          ctx.arc(x(point.hour), y(val), point === active ? 5 : 3.9, 0, Math.PI * 2);
          ctx.fill();
          ctx.strokeStyle = '#ffffff';
          ctx.lineWidth = 1.4;
          ctx.stroke();
        }
      }
      return;
    }

    const series = occupancy
      ? [{ field: 'occupancy', color: '--flow-occupancy' }] as const
      : [{ field: 'in_count', color: '--flow-in' }, { field: 'out_count', color: '--flow-out' }] as const;

    for (const { field, color } of series) {
      const ink = css.getPropertyValue(color).trim();
      ctx.fillStyle = ink;
      if (mode === 'bars') {
        const barWidth = Math.min(17, spacing * 0.36);
        const shift = field === 'in_count' ? -barWidth - 2 : 2;
        for (const point of visiblePoints) {
          const barTop = y(point[field]);
          if (barTop >= bottom) continue;
          ctx.beginPath();
          if (ctx.roundRect) ctx.roundRect(x(point.hour) + shift, barTop, barWidth, bottom - barTop, [3, 3, 0, 0]);
          else ctx.rect(x(point.hour) + shift, barTop, barWidth, bottom - barTop);
          ctx.fill();
        }
        continue;
      }
      if (!visiblePoints.length) continue;

      ctx.beginPath();
      visiblePoints.forEach((point, index) => {
        if (index === 0) ctx.moveTo(x(point.hour), y(point[field]));
        else {
          const previous = visiblePoints[index - 1];
          const middle = (x(previous.hour) + x(point.hour)) / 2;
          ctx.bezierCurveTo(middle, y(previous[field]), middle, y(point[field]), x(point.hour), y(point[field]));
        }
      });
      ctx.strokeStyle = ink;
      ctx.lineWidth = 2.5;
      ctx.stroke();
      ctx.lineTo(x(visiblePoints[visiblePoints.length - 1].hour), bottom);
      ctx.lineTo(x(visiblePoints[0].hour), bottom);
      ctx.closePath();
      const shade = ctx.createLinearGradient(0, TOP, 0, bottom);
      shade.addColorStop(0, `${ink}47`);
      shade.addColorStop(1, `${ink}12`);
      ctx.fillStyle = shade;
      ctx.fill();

      ctx.fillStyle = ink;
      for (const point of visiblePoints) {
        ctx.beginPath();
        ctx.arc(x(point.hour), y(point[field]), point === active ? 5 : 3.9, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }
    }
  }, [size, spacing, active, activeX, mode, points, visiblePoints, firstHour, lastHour, occupancy, uvMode, numbers]);

  return (
    <div
      className="people-flow__chart"
      tabIndex={visiblePoints.length ? 0 : undefined}
      aria-label={label}
      onPointerMove={(event) => {
        const x = event.clientX - event.currentTarget.getBoundingClientRect().left;
        const index = Math.floor((x - LEFT) / spacing);
        setHover(visiblePoints[index] ? index : null);
      }}
      onPointerLeave={() => setHover(null)}
      onFocus={() => setFocus(visiblePoints.length - 1)}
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
          setFocus((index) => Math.max(0, Math.min(visiblePoints.length - 1, (index ?? 0) + offset)));
        }
      }}
    >
      <canvas ref={canvasRef} aria-hidden="true" />
      {active && (
        <div className="people-flow__chart-tooltip" role="status" style={{ left: Math.min(Math.max(6, activeX + 10), Math.max(6, size.width - 176)) }}>
          <strong>{hourLabel(active.hour)} – {hourLabel(active.hour + 1)}</strong>
          {uvMode ? (
            <>
              <span><i className="people-flow__dot is-uv-bar" />{tr('新增独立访客')} <b>{numbers.format(active.new_visitors ?? 0)}</b></span>
              <span><i className="people-flow__dot is-uv" />{tr('当日累计 UV')} <b>{numbers.format(active.cumulative_uv ?? 0)}</b></span>
            </>
          ) : occupancy ? (
            <span><i className="people-flow__dot is-occupancy" />{tr('估算在场')} <b>{numbers.format(active.occupancy)}</b></span>
          ) : (
            <>
              <span><i className="people-flow__dot is-in" />{tr('进入')} <b>{numbers.format(active.in_count)}</b></span>
              <span><i className="people-flow__dot is-out" />{tr('离开')} <b>{numbers.format(active.out_count)}</b></span>
            </>
          )}
        </div>
      )}
    </div>
  );
}
