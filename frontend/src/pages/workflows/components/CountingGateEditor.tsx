import { tr, trf } from '@/i18n/tr';
import React, { useEffect, useRef, useState } from 'react';
import { Alert, Input, Space, Spin } from 'antd';
import { AppButton as Button, AppEmptyState, AppModal } from '@/components/common';
import { captureFrame } from '@/services/api';
import './CountingGateEditor.css';

type Point = [number, number];
export interface CountingGate {
  gate_id: string;
  name: string;
  start: Point;
  end: Point;
}

interface Props {
  sourceId?: number;
  regions: { polygon?: unknown[]; points?: unknown[] }[];
  initialGates: CountingGate[];
  onSave: (gates: CountingGate[]) => void;
  onClose: () => void;
}

const colors = { gate: '#f2b449', selected: '#6ee7df', roi: '#f5f7fb', contrast: '#18222b' };
const clamp = (value: number) => Math.max(0, Math.min(1, value));

function drawOverlay(
  canvas: HTMLCanvasElement,
  gates: CountingGate[],
  regions: Props['regions'],
  active: string | undefined,
  firstPoint: Point | undefined,
) {
  const context = canvas.getContext('2d');
  if (!context) return;
  const { width, height } = canvas;
  const scale = Math.max(1, width / Math.max(canvas.clientWidth, 1));
  const project = ([x, y]: Point): Point => [x * width, y * height];
  const drawSegment = (start: Point, end: Point) => {
    context.beginPath();
    context.moveTo(...start);
    context.lineTo(...end);
    context.stroke();
  };
  const drawPoint = (point: Point, color: string) => {
    context.fillStyle = color;
    context.beginPath();
    context.arc(...point, 5 * scale, 0, Math.PI * 2);
    context.fill();
    context.strokeStyle = colors.contrast;
    context.lineWidth = scale;
    context.stroke();
  };

  context.clearRect(0, 0, width, height);
  context.strokeStyle = colors.roi;
  context.lineWidth = scale;
  context.setLineDash([5 * scale, 4 * scale]);
  for (const region of regions) {
    const points = (region.polygon || region.points || []).flatMap((point): Point[] => {
      if (Array.isArray(point) && point.length >= 2) return [[Number(point[0]), Number(point[1])]];
      if (point && typeof point === 'object' && 'x' in point && 'y' in point) {
        return [project([Number(point.x), Number(point.y)])];
      }
      return [];
    });
    if (points.length < 3 || points.some(point => !point.every(Number.isFinite))) continue;
    context.beginPath();
    context.moveTo(...points[0]);
    points.slice(1).forEach(point => context.lineTo(...point));
    context.closePath();
    context.stroke();
  }
  context.setLineDash([]);
  for (const gate of gates) {
    const start = project(gate.start);
    const end = project(gate.end);
    const dx = end[0] - start[0];
    const dy = end[1] - start[1];
    const length = Math.hypot(dx, dy);
    if (length === 0) continue;
    const color = gate.gate_id === active ? colors.selected : colors.gate;
    context.strokeStyle = colors.contrast;
    context.lineWidth = 5 * scale;
    drawSegment(start, end);
    context.strokeStyle = color;
    context.lineWidth = 3 * scale;
    drawSegment(start, end);

    const midpoint: Point = [(start[0] + end[0]) / 2, (start[1] + end[1]) / 2];
    const normal: Point = [-dy / length, dx / length];
    const arrowEnd: Point = [
      midpoint[0] + normal[0] * 27 * scale,
      midpoint[1] + normal[1] * 27 * scale,
    ];
    drawSegment(midpoint, arrowEnd);
    context.fillStyle = color;
    context.beginPath();
    context.moveTo(...arrowEnd);
    context.lineTo(arrowEnd[0] - (normal[0] * 9 + normal[1] * 5) * scale,
      arrowEnd[1] - (normal[1] * 9 - normal[0] * 5) * scale);
    context.lineTo(arrowEnd[0] - (normal[0] * 9 - normal[1] * 5) * scale,
      arrowEnd[1] - (normal[1] * 9 + normal[0] * 5) * scale);
    context.fill();
    drawPoint(start, color);
    drawPoint(end, color);
  }
  if (firstPoint) drawPoint(project(firstPoint), colors.selected);
}

export default function CountingGateEditor({ sourceId, regions, initialGates, onSave, onClose }: Props) {
  const [gates, setGates] = useState(initialGates);
  const [active, setActive] = useState<string | undefined>(initialGates[0]?.gate_id);
  const [adding, setAdding] = useState(initialGates.length === 0);
  const [firstPoint, setFirstPoint] = useState<Point>();
  const [image, setImage] = useState('');
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const dragging = useRef<{ gateId: string; endpoint: 'start' | 'end' }>();

  useEffect(() => {
    if (!sourceId) return;
    let current = true;
    setLoading(true);
    setError(false);
    captureFrame(sourceId).then(response => {
      if (!current) return;
      if (response?.success && response.image) setImage(response.image);
      else setError(true);
    }).catch(() => {
      if (current) setError(true);
    }).finally(() => {
      if (current) setLoading(false);
    });
    return () => { current = false; };
  }, [sourceId, refresh]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !size.width) return;
    const paint = () => drawOverlay(canvas, gates, regions, active, firstPoint);
    paint();
    const observer = new ResizeObserver(paint);
    observer.observe(canvas);
    return () => observer.disconnect();
  }, [gates, regions, active, firstPoint, size]);

  const pointerPosition = (event: React.PointerEvent<HTMLCanvasElement>): Point => {
    const rect = event.currentTarget.getBoundingClientRect();
    return [clamp((event.clientX - rect.left) / rect.width), clamp((event.clientY - rect.top) / rect.height)];
  };

  const onPointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (event.button !== 0) return;
    const point = pointerPosition(event);
    if (adding) {
      if (!firstPoint) {
        setFirstPoint(point);
        return;
      }
      if (firstPoint[0] === point[0] && firstPoint[1] === point[1]) return;
      const gateId = globalThis.crypto?.randomUUID?.()
        ?? `gate-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
      setGates(current => [...current, {
        gate_id: gateId,
        name: trf("计数线 __VAR0__", [current.length + 1]),
        start: firstPoint,
        end: point,
      }]);
      setActive(gateId);
      setFirstPoint(undefined);
      setAdding(false);
      return;
    }
    const { clientWidth, clientHeight } = event.currentTarget;
    const gate = gates.find(item => item.gate_id === active);
    if (!gate) return;
    const endpoint = (['start', 'end'] as const).find(key => Math.hypot(
      (gate[key][0] - point[0]) * clientWidth,
      (gate[key][1] - point[1]) * clientHeight,
    ) <= 14);
    if (!endpoint) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    dragging.current = { gateId: gate.gate_id, endpoint };
  };

  const onPointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragging.current;
    if (!drag) return;
    const point = pointerPosition(event);
    setGates(current => current.map(gate => gate.gate_id === drag.gateId
      ? { ...gate, [drag.endpoint]: point }
      : gate));
  };

  const valid = gates.length > 0 && gates.every(gate => gate.name.trim()
    && (gate.start[0] !== gate.end[0] || gate.start[1] !== gate.end[1]));

  return (
    <AppModal
      open
      kind="form"
      size="xl"
      title={tr("绘制客流计数线")}
      description={tr("选择计数线后可拖动端点。箭头指向进入方向。")}
      width={960}
      onCancel={onClose}
      onOk={() => onSave(gates.map(gate => ({ ...gate, name: gate.name.trim() })))}
      okButtonProps={{ disabled: !valid }}
      okText={tr("保存计数线")}
      cancelText={tr("取消")}
    >
      <div className="counting-gate-editor">
        <Space wrap className="counting-gate-toolbar">
          <Button size="small" onClick={() => { setAdding(!adding); setFirstPoint(undefined); }} disabled={!size.width}>
            {adding ? tr("取消绘制") : tr("添加计数线")}
          </Button>
          <Button size="small" loading={loading} onClick={() => setRefresh(value => value + 1)} disabled={!sourceId}>
            {tr("刷新画面")}
          </Button>
        </Space>
        <div className={image ? 'counting-gate-preview' : 'counting-gate-preview counting-gate-preview-empty'}>
          {loading && !image && <Spin />}
          {image && (
            <>
              <img src={image} alt={tr("摄像头画面")} onLoad={event => {
                setSize({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight });
              }} />
              <canvas
                ref={canvasRef}
                width={size.width}
                height={size.height}
                aria-label={tr("计数线和检测范围预览")}
                className={adding ? 'counting-gate-drawing' : ''}
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={() => { dragging.current = undefined; }}
                onLostPointerCapture={() => { dragging.current = undefined; }}
              />
            </>
          )}
          {!sourceId && <AppEmptyState compact title={tr("请先选择视频源")} />}
          {error && !image && <AppEmptyState compact title={tr("加载视频帧失败，请检查视频源是否正在运行")} />}
        </div>
        {error && image && <Alert type="warning" message={tr("画面刷新失败，当前显示上一次截图")} />}
        <p className="counting-gate-instructions">
          {adding ? (firstPoint ? tr("点击画面确定终点。") : tr("点击画面确定起点。"))
            : tr("选择计数线后可拖动端点。箭头指向进入方向。")}
          {' '}{regions.length > 0 ? tr("白色虚线表示检测范围。") : tr("检测范围为整个画面。")}
        </p>
        <div className="counting-gate-list">
          {gates.map(gate => (
            <div key={gate.gate_id} className="counting-gate-row">
              <Button
                size="small"
                type={active === gate.gate_id ? 'primary' : 'default'}
                aria-pressed={active === gate.gate_id}
                onClick={() => { setActive(gate.gate_id); setAdding(false); setFirstPoint(undefined); }}
              >{tr("选择")}</Button>
              <Input size="small" maxLength={100} aria-label={tr("计数线名称")} value={gate.name} onChange={event => {
                const name = event.target.value;
                setGates(current => current.map(item => item.gate_id === gate.gate_id ? { ...item, name } : item));
              }} />
              <Button size="small" onClick={() => {
                setGates(current => current.map(item => item.gate_id === gate.gate_id
                  ? { ...item, start: item.end, end: item.start }
                  : item));
              }}>{tr("反转方向")}</Button>
              <Button size="small" danger onClick={() => {
                setGates(current => current.filter(item => item.gate_id !== gate.gate_id));
                if (active === gate.gate_id) setActive(undefined);
              }}>{tr("删除")}</Button>
            </div>
          ))}
        </div>
      </div>
    </AppModal>
  );
}
