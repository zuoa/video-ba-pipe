import { useEffect, useRef, useState } from 'react';
import { tr } from '@/i18n/tr';
import type { FlowCounts } from '@/services/people-flow';

export interface FlowPoint extends FlowCounts {
  hour: number;
  occupancy: number;
}

type ChartMode = 'flow' | 'occupancy' | 'bars';

const LEFT = 49;
const RIGHT = 13;
const TOP = 16;
const BOTTOM = 30;

export function hourLabel(hour: number) {
  return `${String(hour).padStart(2, '0')}:00`;
}

function tickStep(maximum: number) {
  const target = Math.max(1, maximum / 4);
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
  const active = points[hover ?? focus ?? -1];
  const occupancy = mode === 'occupancy';
  const plotWidth = Math.max(0, size.width - LEFT - RIGHT);
  const spacing = plotWidth / 24;
  const activeX = active ? LEFT + spacing * (active.hour + 0.5) : 0;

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
    const axisColor = css.getPropertyValue('--app-text-muted').trim();
    const gridColor = css.getPropertyValue('--app-line-soft').trim();
    const bottom = height - BOTTOM;
    const maximum = Math.max(0, ...points.map((point) => occupancy ? point.occupancy : Math.max(point.in_count, point.out_count)));
    const step = tickStep(maximum);
    const topValue = Math.max(4 * step, Math.ceil(maximum / step) * step);
    const x = (hour: number) => LEFT + spacing * (hour + 0.5);
    const y = (value: number) => bottom - (value / topValue) * (bottom - TOP);
    ctx.font = '11px SFMono-Regular, Consolas, monospace';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'right';

    for (let value = 0; value <= topValue; value += step) {
      ctx.strokeStyle = gridColor;
      ctx.setLineDash(value === 0 ? [] : [3, 3]);
      ctx.beginPath();
      ctx.moveTo(LEFT, y(value));
      ctx.lineTo(width - RIGHT, y(value));
      ctx.stroke();
      ctx.fillStyle = axisColor;
      const compact = value < 10000 ? numbers.format(value) : `${value / 1000}k`;
      ctx.fillText(compact, LEFT - 8, y(value));
    }
    ctx.textAlign = 'center';
    const labelStep = width < 370 ? 6 : width < 580 ? 4 : 3;
    for (let hour = 0; hour < 24; hour += labelStep) {
      ctx.fillText(hourLabel(hour), Math.max(LEFT + 10, x(hour)), bottom + 16);
    }

    if (active) {
      ctx.fillStyle = css.getPropertyValue('--app-info-soft').trim();
      ctx.fillRect(activeX - spacing / 2, TOP, spacing, bottom - TOP);
    }
    ctx.setLineDash([]);
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    const series = occupancy
      ? [{ field: 'occupancy', color: '--flow-occupancy' }] as const
      : [{ field: 'in_count', color: '--flow-in' }, { field: 'out_count', color: '--flow-out' }] as const;

    for (const { field, color } of series) {
      const ink = css.getPropertyValue(color).trim();
      ctx.fillStyle = ink;
      if (mode === 'bars') {
        const barWidth = Math.min(12, spacing * 0.32);
        const shift = field === 'in_count' ? -barWidth - 1 : 1;
        for (const point of points) {
          const barTop = y(point[field]);
          ctx.fillRect(x(point.hour) + shift, barTop, barWidth, bottom - barTop);
        }
        continue;
      }
      if (!points.length) continue;

      ctx.beginPath();
      points.forEach((point, index) => {
        if (index === 0) ctx.moveTo(x(point.hour), y(point[field]));
        else ctx.lineTo(x(point.hour), y(point[field]));
      });
      ctx.strokeStyle = ink;
      ctx.lineWidth = 2.5;
      ctx.stroke();
      ctx.lineTo(x(points[points.length - 1].hour), bottom);
      ctx.lineTo(x(points[0].hour), bottom);
      ctx.closePath();
      const shade = ctx.createLinearGradient(0, TOP, 0, bottom);
      shade.addColorStop(0, `${ink}30`);
      shade.addColorStop(1, `${ink}06`);
      ctx.fillStyle = shade;
      ctx.fill();

      ctx.fillStyle = ink;
      for (const point of points) {
        ctx.beginPath();
        ctx.arc(x(point.hour), y(point[field]), point === active ? 4.5 : 2, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }, [size, spacing, active, activeX, mode, points, occupancy, numbers]);

  return (
    <div
      className="people-flow__chart"
      tabIndex={points.length ? 0 : undefined}
      aria-label={label}
      onPointerMove={(event) => {
        const x = event.clientX - event.currentTarget.getBoundingClientRect().left;
        const index = Math.floor((x - LEFT) / spacing);
        setHover(points[index] ? index : null);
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
      {active && (
        <div className="people-flow__chart-tooltip" role="status" style={{ left: Math.min(Math.max(6, activeX + 10), Math.max(6, size.width - 158)) }}>
          <strong>{hourLabel(active.hour)} – {hourLabel(active.hour + 1)}</strong>
          {occupancy ? (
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
