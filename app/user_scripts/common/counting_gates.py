"""Geometry and state for directional pedestrian counters."""

from collections import deque
from dataclasses import dataclass
import json
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple
import uuid

EVENT_LINE_COUNT = "line_count"
DEFAULT_COUNTING_LABELS = ("person",)
ANCHOR_RATIOS = {
    "bottom_center": 1.0,
    "center": 0.5,
    "top_center": 0.0,
}
SUPPORTED_ANCHORS = ("bottom_center", "center", "top_center", "custom")
SUPPORTED_BUFFER_MODES = ("pixels", "height_ratio", "frame_ratio")
DEFAULT_BUFFER_MODE = "pixels"
DEFAULT_BUFFER_RATIO = 0.15
DEFAULT_MAX_STEP_HEIGHT_RATIO = 5.0
DEFAULT_REENTRY_COOLDOWN_SECONDS = 0.0
DEFAULT_MAX_CENTER_DIST_RATIO = 1.5
MAX_CROSSING_TRAJECTORY_POINTS = 32


def counting_labels(config: Optional[dict]) -> Tuple[str, ...]:
    raw = (config or {}).get("counting_labels", DEFAULT_COUNTING_LABELS)
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple, set)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    text = str(raw).strip()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if isinstance(parsed, list):
            return tuple(str(item).strip() for item in parsed if str(item).strip())
    return tuple(part.strip() for part in text.split(",") if part.strip())


def matches_counting_label(det: Dict[str, Any], labels: Sequence[str]) -> bool:
    if not labels:
        return True
    allowed = {str(item).strip().casefold() for item in labels if str(item).strip()}
    if not allowed:
        return True
    for key in ("label", "label_name", "class_name"):
        value = det.get(key)
        if value is not None and str(value).strip().casefold() in allowed:
            return True
    class_id = det.get("class")
    if class_id is not None and str(class_id).strip().casefold() in allowed:
        return True
    return False


def normalize_counting_gates(value):
    if not isinstance(value, list) or not value:
        raise ValueError("请至少绘制一条计数线")
    gates = []
    ids = set()
    for gate in value:
        if not isinstance(gate, dict):
            raise ValueError("计数线格式无效")
        gate_id = gate.get("gate_id")
        name = gate.get("name")
        if not isinstance(gate_id, str) or not gate_id.strip() or len(gate_id) > 64 or gate_id in ids:
            raise ValueError("计数线 ID 必须唯一且不超过 64 字符")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
            raise ValueError("计数线名称须为 1 至 100 字符")
        start = _normalized_point(gate.get("start"))
        end = _normalized_point(gate.get("end"))
        if start == end:
            raise ValueError("计数线的两个端点必须不同")
        ids.add(gate_id)
        gates.append({"gate_id": gate_id, "name": name.strip(), "start": start, "end": end})
    return gates


def _normalized_point(point):
    if not isinstance(point, (list, tuple)) or len(point) != 2:
        raise ValueError("计数线端点必须包含两个坐标")
    if any(type(value) not in (int, float) or not 0 <= value <= 1 for value in point):
        raise ValueError("计数线坐标须介于 0 和 1 之间")
    return tuple(float(value) for value in point)


def _is_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class LineCountSettings:
    gates: Tuple[dict, ...]
    gap: float
    buffer_px: float
    buffer_mode: str = DEFAULT_BUFFER_MODE
    buffer_ratio: float = DEFAULT_BUFFER_RATIO
    anchor: str = "bottom_center"
    anchor_y_ratio: float = 1.0
    max_step_height_ratio: float = DEFAULT_MAX_STEP_HEIGHT_RATIO
    reentry_cooldown_seconds: float = DEFAULT_REENTRY_COOLDOWN_SECONDS
    labels: Tuple[str, ...] = DEFAULT_COUNTING_LABELS
    max_center_dist_ratio: float = DEFAULT_MAX_CENTER_DIST_RATIO

    def __getitem__(self, index: int):
        # Preserve legacy 3-tuple indexing (gates, gap, buffer_px).
        return (self.gates, self.gap, self.buffer_px)[index]

    def __iter__(self):
        yield self.gates
        yield self.gap
        yield self.buffer_px


def line_settings(config: dict, *, allow_empty_gates: bool = False) -> LineCountSettings:
    gap = config.get("disappear_seconds")
    if gap is None:
        gap = 3
    buffer = config.get("line_buffer_px", 8)
    if not _is_number(gap) or not 0.1 <= gap <= 120:
        raise ValueError("穿越最大观测间隔须为 0.1 至 120 秒")
    if not _is_number(buffer) or not 0 < buffer <= 200:
        raise ValueError("计数线缓冲距离须大于 0 且不超过 200 像素")

    buffer_mode = str(config.get("line_buffer_mode") or DEFAULT_BUFFER_MODE).strip().lower()
    if buffer_mode not in SUPPORTED_BUFFER_MODES:
        raise ValueError(f"计数线缓冲模式无效，可选: {', '.join(SUPPORTED_BUFFER_MODES)}")

    buffer_ratio = config.get("line_buffer_ratio", DEFAULT_BUFFER_RATIO)
    if buffer_ratio is None or buffer_ratio == "":
        buffer_ratio = DEFAULT_BUFFER_RATIO
    if not _is_number(buffer_ratio) or not 0 < buffer_ratio <= 1.0:
        raise ValueError("计数线相对缓冲比例须大于 0 且不超过 1")

    anchor = str(config.get("anchor") or "bottom_center").strip().lower()
    if anchor not in SUPPORTED_ANCHORS:
        raise ValueError(f"参考锚点无效，可选: {', '.join(SUPPORTED_ANCHORS)}")
    if anchor == "custom":
        raw_ratio = config.get("anchor_y_ratio", 0.85)
        if not _is_number(raw_ratio) or not 0.0 <= raw_ratio <= 1.0:
            raise ValueError("自定义锚点垂直比例须介于 0 和 1 之间")
        anchor_y_ratio = float(raw_ratio)
    else:
        anchor_y_ratio = ANCHOR_RATIOS[anchor]

    max_step_ratio = config.get("max_step_height_ratio", DEFAULT_MAX_STEP_HEIGHT_RATIO)
    if max_step_ratio is None or max_step_ratio == "":
        max_step_ratio = DEFAULT_MAX_STEP_HEIGHT_RATIO
    if not _is_number(max_step_ratio) or not 0.0 <= max_step_ratio <= 50.0:
        raise ValueError("单步最大位移倍距须为 0 至 50")

    cooldown = config.get("reentry_cooldown_seconds", DEFAULT_REENTRY_COOLDOWN_SECONDS)
    if cooldown is None or cooldown == "":
        cooldown = DEFAULT_REENTRY_COOLDOWN_SECONDS
    if not _is_number(cooldown) or not 0.0 <= cooldown <= 300.0:
        raise ValueError("同门往返冷却时间须为 0 至 300 秒")

    max_center_dist = config.get("max_center_dist_ratio", DEFAULT_MAX_CENTER_DIST_RATIO)
    if max_center_dist is None or max_center_dist == "":
        max_center_dist = DEFAULT_MAX_CENTER_DIST_RATIO
    if not _is_number(max_center_dist) or not 0.0 <= max_center_dist <= 10.0:
        raise ValueError("低帧率续轨中心距倍距须为 0 至 10")

    raw_gates = config.get("counting_gates")
    gates = () if allow_empty_gates and raw_gates in (None, []) else tuple(normalize_counting_gates(raw_gates))
    return LineCountSettings(
        gates=gates,
        gap=float(gap),
        buffer_px=float(buffer),
        buffer_mode=buffer_mode,
        buffer_ratio=float(buffer_ratio),
        anchor=anchor,
        anchor_y_ratio=anchor_y_ratio,
        max_step_height_ratio=float(max_step_ratio),
        reentry_cooldown_seconds=float(cooldown),
        labels=counting_labels(config),
        max_center_dist_ratio=float(max_center_dist),
    )


def _coerce_settings(settings) -> LineCountSettings:
    if isinstance(settings, LineCountSettings):
        return settings
    gates, gap, buffer = settings
    return LineCountSettings(gates=tuple(gates), gap=float(gap), buffer_px=float(buffer))


def anchor_point(box: Sequence[float], y_ratio: float = 1.0) -> Optional[Tuple[float, float]]:
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    x1, y1, x2, y2 = box[:4]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (x1, y1, x2, y2)):
        return None
    return ((float(x1) + float(x2)) / 2.0, float(y1) + (float(y2) - float(y1)) * float(y_ratio))


def effective_buffer(settings: LineCountSettings, box: Sequence[float], width: float, height: float) -> float:
    if settings.buffer_mode == "height_ratio":
        box_h = max(1.0, float(box[3]) - float(box[1]))
        return max(2.0, box_h * settings.buffer_ratio)
    if settings.buffer_mode == "frame_ratio":
        return max(2.0, min(float(width), float(height)) * settings.buffer_ratio)
    return settings.buffer_px


def _is_step_jump(previous_point, point, max_step_px):
    return (
        previous_point is not None
        and max_step_px > 0.0
        and math.hypot(point[0] - previous_point[0], point[1] - previous_point[1]) > max_step_px
    )


@dataclass(frozen=True)
class CountingLine:
    gate_id: str
    name: str
    x: float
    y: float
    dx: float
    dy: float
    length: float

    @classmethod
    def from_gate(cls, gate, width, height):
        x, y = gate["start"]
        end_x, end_y = gate["end"]
        dx = (end_x - x) * width
        dy = (end_y - y) * height
        return cls(gate["gate_id"], gate["name"], x * width, y * height, dx, dy, math.hypot(dx, dy))

    def distance(self, point):
        if self.length <= 1e-9:
            return 0.0
        return (self.dx * (point[1] - self.y) - self.dy * (point[0] - self.x)) / self.length

    def contains_projection(self, point):
        if self.length <= 1e-9:
            return False
        projection = (point[0] - self.x) * self.dx + (point[1] - self.y) * self.dy
        return 0 <= projection <= self.length ** 2


@dataclass
class LineObservation:
    stable_side: int = 0
    pending_side: int = 0
    previous_point: Optional[Tuple[float, float]] = None
    previous_side: int = 0
    on_line_contact: bool = False
    last_crossed_ts: Optional[float] = None

    def update(
        self,
        line: CountingLine,
        point: Tuple[float, float],
        buffer: float,
        *,
        clock_ts: Optional[float] = None,
        max_step_px: float = 0.0,
        cooldown_seconds: float = 0.0,
    ) -> Optional[str]:
        distance = line.distance(point)
        side = 0 if abs(distance) < 1e-9 else (1 if distance > 0 else -1)

        if _is_step_jump(self.previous_point, point, max_step_px):
            # Re-anchor after an implausible jump without bridging a false crossing.
            self.pending_side = 0
            self.on_line_contact = False
            self.previous_point = point
            if side:
                self.previous_side = side
            self.stable_side = side if (side != 0 and abs(distance) >= buffer) else 0
            return None

        if self.previous_point is not None:
            if side == 0:
                self.on_line_contact |= line.contains_projection(point)
            elif self.previous_side and side != self.previous_side:
                if self.on_line_contact or self._intersects(line, point, distance):
                    self.pending_side = side
                else:
                    self.pending_side = 0
            if side:
                self.on_line_contact = False
        self.previous_point = point
        if side:
            self.previous_side = side

        if abs(distance) < buffer or side == 0:
            return None
        crossed = self.stable_side == -side and self.pending_side == side
        self.pending_side = 0
        if crossed:
            if (
                cooldown_seconds > 0.0
                and clock_ts is not None
                and self.last_crossed_ts is not None
                and (clock_ts - self.last_crossed_ts) < cooldown_seconds
            ):
                # Do not flip stable_side while suppressed by cooldown so jitter cannot double-count.
                return None
            self.stable_side = side
            if clock_ts is not None:
                self.last_crossed_ts = clock_ts
            return "in" if side > 0 else "out"
        self.stable_side = side
        return None

    def _intersects(self, line, point, distance):
        previous = self.previous_point
        previous_distance = line.distance(previous)
        if abs(previous_distance) < 1e-9:
            return line.contains_projection(previous)
        fraction = previous_distance / (previous_distance - distance)
        intersection = tuple(start + fraction * (end - start) for start, end in zip(previous, point))
        return line.contains_projection(intersection)


def _sample_sequence_for_track(
    is_new_track: bool,
    track_id: int,
    current_box: Sequence[float],
    clock_ts: float,
    gap: float,
    track_box_histories: Optional[Dict[int, Sequence[Tuple[float, Sequence[float]]]]],
) -> List[Tuple[float, Sequence[float]]]:
    if not is_new_track or not track_box_histories:
        return [(clock_ts, current_box)]
    raw_history = track_box_histories.get(track_id)
    if not isinstance(raw_history, (list, tuple, deque)) or len(raw_history) <= 1:
        return [(clock_ts, current_box)]
    samples: List[Tuple[float, Sequence[float]]] = []
    for entry in raw_history:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            continue
        hist_ts, hist_box = entry
        if not isinstance(hist_ts, (int, float)) or not math.isfinite(hist_ts):
            continue
        if hist_ts >= clock_ts or (clock_ts - hist_ts) > gap:
            continue
        samples.append((float(hist_ts), hist_box))
    samples.sort(key=lambda item: item[0])
    samples.append((clock_ts, current_box))
    return samples


def apply_line_count(
    detections,
    *,
    state,
    settings,
    timestamp,
    width,
    height,
    clock_timestamp=None,
    track_box_histories=None,
):
    resolved = _coerce_settings(settings)
    clock_ts = float(timestamp if clock_timestamp is None else clock_timestamp)
    records = state["tracks"]
    for track_id in list(records):
        if clock_ts - records[track_id]["last_seen_ts"] > resolved.gap:
            records.pop(track_id)
            state["gap_resets"] = state.get("gap_resets", 0) + 1
    lines = [(gate, CountingLine.from_gate(gate, width, height)) for gate in resolved.gates]
    emitted = []
    seen = set()
    for det in detections:
        track_id = det["track_id"]
        if track_id in seen:
            continue
        box = det.get("box")
        if anchor_point(box, resolved.anchor_y_ratio) is None:
            continue
        seen.add(track_id)
        det_attrs = det.get("attributes") or {}
        reactivated = bool(
            det_attrs.get("reidentified") or det_attrs.get("reid_status") == "reactivated"
        )
        is_new_track = track_id not in records
        if is_new_track:
            records[track_id] = {"lines": {}, "trajectory": deque(maxlen=MAX_CROSSING_TRAJECTORY_POINTS)}
        record = records[track_id]
        trajectory = record["trajectory"]
        if reactivated or det_attrs.get("trajectory_discontinuity"):
            # Re-anchor when the last observed position belongs to an earlier segment.
            record["lines"].clear()
            trajectory.clear()
            is_new_track = False
        record["last_seen_ts"] = clock_ts
        samples = _sample_sequence_for_track(
            is_new_track,
            track_id,
            box,
            clock_ts,
            resolved.gap,
            track_box_histories,
        )
        for sample_ts, sample_box in samples:
            point = anchor_point(sample_box, resolved.anchor_y_ratio)
            if point is None:
                continue
            buf = effective_buffer(resolved, sample_box, width, height)
            box_h = max(1.0, float(sample_box[3]) - float(sample_box[1]))
            max_step_px = box_h * resolved.max_step_height_ratio if resolved.max_step_height_ratio > 0 else 0.0
            if trajectory and _is_step_jump(trajectory[-1], point, max_step_px):
                trajectory.clear()
            trajectory.append(point)
            for gate, line in lines:
                observation = record["lines"].setdefault(line.gate_id, LineObservation())
                direction = observation.update(
                    line,
                    point,
                    buf,
                    clock_ts=sample_ts,
                    max_step_px=max_step_px,
                    cooldown_seconds=resolved.reentry_cooldown_seconds,
                )
                if direction:
                    emitted.append({
                        **det,
                        "_frame_overlay": {
                            "gate": (gate["start"], gate["end"]),
                            "trajectory": [
                                (round(x / width, 5), round(y / height, 5)) for x, y in trajectory
                            ],
                        },
                        "attributes": {
                            **det.get("attributes", {}),
                            "event": EVENT_LINE_COUNT,
                            "event_label": "客流穿越",
                            "event_id": uuid.uuid4().hex,
                            "gate_id": line.gate_id,
                            "gate_name": line.name,
                            "direction": direction,
                            "occurred_at": timestamp,
                        },
                    })
    return emitted
