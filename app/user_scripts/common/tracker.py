"""Object-tracking contracts and shared helpers.

Backends implement the same update/reset protocol and emit Track objects.
Event filters (dwell, loiter, crossing) live in track_events and run inside the tracker node.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
import math
from typing import Any, Deque, Dict, Iterable, List, Optional, Protocol, Sequence, Tuple

import numpy as np

try:
    from scipy.optimize import linear_sum_assignment as _linear_sum_assignment
except Exception:  # pragma: no cover - optional
    _linear_sum_assignment = None


BACKEND_IOU = "iou"
BACKEND_BYTETRACK = "bytetrack"
BACKEND_BOTSORT_REID = "botsort_reid"
SUPPORTED_BACKENDS = (BACKEND_IOU, BACKEND_BYTETRACK, BACKEND_BOTSORT_REID)

DEFAULTS = {
    BACKEND_IOU: {
        "match_iou": 0.3,
        "max_misses": 3,
        "min_hits": 1,
        "max_tracks": 256,
        "history_size": 32,
        "max_center_dist_ratio": 0.0,
    },
    BACKEND_BYTETRACK: {
        "max_misses": 30,
        "min_hits": 1,
        "max_tracks": 256,
        "history_size": 32,
        "track_high_thresh": 0.5,
        "track_low_thresh": 0.1,
        "new_track_thresh": 0.6,
        "match_thresh": 0.8,
        "max_center_dist_ratio": 0.0,
    },
    BACKEND_BOTSORT_REID: {
        "max_misses": 30,
        "min_hits": 1,
        "max_tracks": 256,
        "history_size": 32,
        "track_high_thresh": 0.5,
        "track_low_thresh": 0.1,
        "new_track_thresh": 0.6,
        "match_thresh": 0.8,
        "appearance_threshold": 0.75,
        "appearance_reject_threshold": None,
        "proximity_threshold": 0.2,
        "reid_memory_seconds": 300.0,
        "feature_ema_alpha": 0.9,
        "feature_gallery_size": 8,
        "occlusion_iou_thresh": 0.35,
        "feature_update_min_conf": 0.55,
        "max_center_dist_ratio": 0.0,
    },
}


@dataclass
class Track:
    track_id: int
    box: List[float]
    label: str
    confidence: float
    hits: int = 1
    misses: int = 0
    age: int = 1
    last_seen_ts: float = 0.0
    first_seen_ts: float = 0.0
    segment_start_ts: float = 0.0
    reentry_count: int = 0
    last_reactivated_ts: Optional[float] = None
    history: Deque[Tuple[float, float, float]] = field(default_factory=deque)
    box_history: Deque[Tuple[float, List[float]]] = field(default_factory=deque)
    payload: Dict[str, Any] = field(default_factory=dict)

    def dwell_seconds(self) -> float:
        return max(0.0, float(self.last_seen_ts) - float(self.first_seen_ts))

    def continuous_dwell_seconds(self) -> float:
        start_ts = self.segment_start_ts if self.segment_start_ts > 0.0 else self.first_seen_ts
        return max(0.0, float(self.last_seen_ts) - float(start_ts))

    def to_detection(self, backend: str) -> Dict[str, Any]:
        detection = dict(self.payload)
        attributes = dict(detection.get("attributes") or {})
        attributes.update({
            "hits": self.hits,
            "misses": self.misses,
            "age": self.age,
            "backend": backend,
            "first_seen_ts": float(self.first_seen_ts),
            "last_seen_ts": float(self.last_seen_ts),
            "dwell_seconds": self.dwell_seconds(),
            "continuous_dwell_seconds": self.continuous_dwell_seconds(),
            "reentry_count": int(self.reentry_count),
        })
        attributes["history"] = [
            {"ts": float(ts), "cx": float(cx), "cy": float(cy)}
            for ts, cx, cy in self.history
        ]
        detection.update({
            "box": [float(v) for v in self.box[:4]],
            "label": self.label,
            "confidence": float(self.confidence),
            "track_id": int(self.track_id),
            "attributes": attributes,
        })
        if not detection.get("label_name"):
            detection["label_name"] = self.label
        return detection


@dataclass
class ParsedDetection:
    box: List[float]
    score: float
    label: str
    track_id: Optional[int]
    payload: Dict[str, Any]


class BaseTracker(ABC):
    backend: str = ""

    @abstractmethod
    def update(
        self,
        detections: Optional[Iterable[Dict[str, Any]]] = None,
        timestamp: Optional[float] = None,
    ) -> List[Track]:
        raise NotImplementedError

    @abstractmethod
    def reset(self) -> None:
        raise NotImplementedError


class Tracker(Protocol):
    backend: str

    def update(
        self,
        detections: Optional[Iterable[Dict[str, Any]]] = None,
        timestamp: Optional[float] = None,
    ) -> List[Track]:
        ...

    def reset(self) -> None:
        ...


def box_iou(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    ax1, ay1, ax2, ay2 = [float(v) for v in box_a[:4]]
    bx1, by1, bx2, by2 = [float(v) for v in box_b[:4]]
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    inter_w = max(0.0, ix2 - ix1)
    inter_h = max(0.0, iy2 - iy1)
    inter = inter_w * inter_h
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def pairwise_iou(track_boxes: Sequence[Sequence[float]], det_boxes: Sequence[Sequence[float]]) -> np.ndarray:
    n_tracks = len(track_boxes)
    n_dets = len(det_boxes)
    if n_tracks == 0 or n_dets == 0:
        return np.zeros((n_tracks, n_dets), dtype=np.float64)
    tb = np.asarray([[float(v) for v in b[:4]] for b in track_boxes], dtype=np.float64)
    db = np.asarray([[float(v) for v in b[:4]] for b in det_boxes], dtype=np.float64)
    ix1 = np.maximum(tb[:, None, 0], db[None, :, 0])
    iy1 = np.maximum(tb[:, None, 1], db[None, :, 1])
    ix2 = np.minimum(tb[:, None, 2], db[None, :, 2])
    iy2 = np.minimum(tb[:, None, 3], db[None, :, 3])
    inter = np.maximum(0.0, ix2 - ix1) * np.maximum(0.0, iy2 - iy1)
    area_a = np.maximum(0.0, tb[:, 2] - tb[:, 0]) * np.maximum(0.0, tb[:, 3] - tb[:, 1])
    area_b = np.maximum(0.0, db[:, 2] - db[:, 0]) * np.maximum(0.0, db[:, 3] - db[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    iou = np.zeros((n_tracks, n_dets), dtype=np.float64)
    valid = (inter > 0.0) & (union > 0.0)
    np.divide(inter, union, out=iou, where=valid)
    return iou


def assign_cost_matrix(cost: np.ndarray, invalid_cost: float = 1e5):
    """Solve linear assignment (Hungarian with greedy fallback) ignoring invalid_cost edges."""
    rows, cols = cost.shape
    if rows == 0 or cols == 0:
        return [], list(range(rows)), list(range(cols))
    if not np.any(cost < invalid_cost):
        return [], list(range(rows)), list(range(cols))
    matches: List[Tuple[int, int]] = []
    unmatched_rows = set(range(rows))
    unmatched_cols = set(range(cols))
    if _linear_sum_assignment is not None:
        assigned_rows, assigned_cols = _linear_sum_assignment(cost)
        for row, col in zip(assigned_rows.tolist(), assigned_cols.tolist()):
            if float(cost[row, col]) < invalid_cost:
                matches.append((int(row), int(col)))
                unmatched_rows.discard(int(row))
                unmatched_cols.discard(int(col))
    else:
        valid_r, valid_c = np.nonzero(cost < invalid_cost)
        if valid_r.size:
            order = np.argsort(cost[valid_r, valid_c])
            for idx in order.tolist():
                r = int(valid_r[idx])
                c = int(valid_c[idx])
                if r in unmatched_rows and c in unmatched_cols:
                    matches.append((r, c))
                    unmatched_rows.remove(r)
                    unmatched_cols.remove(c)
    return matches, sorted(unmatched_rows), sorted(unmatched_cols)


def box_normalized_distance(
    box_a: Sequence[float],
    box_b: Sequence[float],
    min_scale_ratio: float = 0.4,
    max_scale_ratio: float = 2.5,
) -> Optional[float]:
    """Center distance normalized by average box height with a scale sanity check."""
    ax1, ay1, ax2, ay2 = [float(v) for v in box_a[:4]]
    bx1, by1, bx2, by2 = [float(v) for v in box_b[:4]]
    ha = max(0.0, ay2 - ay1)
    hb = max(0.0, by2 - by1)
    if ha <= 1e-6 or hb <= 1e-6:
        return None
    ratio = ha / hb
    if ratio < min_scale_ratio or ratio > max_scale_ratio:
        return None
    acx, acy = (ax1 + ax2) / 2.0, (ay1 + ay2) / 2.0
    bcx, bcy = (bx1 + bx2) / 2.0, (by1 + by2) / 2.0
    avg_h = 0.5 * (ha + hb)
    return math.hypot(acx - bcx, acy - bcy) / avg_h


def associate_by_iou(
    track_boxes: Sequence[Sequence[float]],
    det_boxes: Sequence[Sequence[float]],
    iou_threshold: float,
    max_center_dist_ratio: float = 0.0,
):
    n_tracks = len(track_boxes)
    n_dets = len(det_boxes)
    if n_tracks == 0 or n_dets == 0:
        return [], list(range(n_tracks)), list(range(n_dets))

    tb = np.asarray([[float(v) for v in b[:4]] for b in track_boxes], dtype=np.float64)
    db = np.asarray([[float(v) for v in b[:4]] for b in det_boxes], dtype=np.float64)
    ix1 = np.maximum(tb[:, None, 0], db[None, :, 0])
    iy1 = np.maximum(tb[:, None, 1], db[None, :, 1])
    ix2 = np.minimum(tb[:, None, 2], db[None, :, 2])
    iy2 = np.minimum(tb[:, None, 3], db[None, :, 3])
    inter = np.maximum(0.0, ix2 - ix1) * np.maximum(0.0, iy2 - iy1)
    area_a = np.maximum(0.0, tb[:, 2] - tb[:, 0]) * np.maximum(0.0, tb[:, 3] - tb[:, 1])
    area_b = np.maximum(0.0, db[:, 2] - db[:, 0]) * np.maximum(0.0, db[:, 3] - db[:, 1])
    union = area_a[:, None] + area_b[None, :] - inter
    iou = np.zeros((n_tracks, n_dets), dtype=np.float64)
    np.divide(inter, union, out=iou, where=(inter > 0.0) & (union > 0.0))

    threshold = float(iou_threshold)
    dist_limit = max(0.0, float(max_center_dist_ratio or 0.0))
    invalid = 1e5
    cost = np.full((n_tracks, n_dets), invalid, dtype=np.float64)

    iou_ok = iou >= threshold
    cost[iou_ok] = 1.0 - iou[iou_ok]

    if dist_limit > 0.0:
        fallback_mask = ~iou_ok
        if np.any(fallback_mask):
            ha = np.maximum(0.0, tb[:, 3] - tb[:, 1])[:, None]
            hb = np.maximum(0.0, db[:, 3] - db[:, 1])[None, :]
            valid_h = fallback_mask & (ha > 1e-6) & (hb > 1e-6)
            if np.any(valid_h):
                ratio = np.divide(ha, hb, out=np.zeros_like(cost), where=valid_h)
                valid_scale = valid_h & (ratio >= 0.4) & (ratio <= 2.5)
                if np.any(valid_scale):
                    acx = 0.5 * (tb[:, 0] + tb[:, 2])[:, None]
                    acy = 0.5 * (tb[:, 1] + tb[:, 3])[:, None]
                    bcx = 0.5 * (db[:, 0] + db[:, 2])[None, :]
                    bcy = 0.5 * (db[:, 1] + db[:, 3])[None, :]
                    avg_h = 0.5 * (ha + hb)
                    norm_dist = np.divide(
                        np.hypot(acx - bcx, acy - bcy),
                        avg_h,
                        out=np.full_like(cost, invalid),
                        where=valid_scale,
                    )
                    dist_ok = valid_scale & (norm_dist <= dist_limit)
                    cost[dist_ok] = 1.0 + norm_dist[dist_ok] / dist_limit

    return assign_cost_matrix(cost, invalid)


def detection_label(det: Dict[str, Any]) -> str:
    label = det.get("label") or det.get("label_name") or det.get("class_name")
    if label is None and det.get("class") is not None:
        return str(det.get("class"))
    return str(label or "object")


def detection_score(det: Dict[str, Any]) -> float:
    if det.get("confidence") is not None:
        return float(det.get("confidence") or 0.0)
    if det.get("score") is not None:
        return float(det.get("score") or 0.0)
    return 0.0


def detection_box(det: Dict[str, Any]) -> Optional[List[float]]:
    box = det.get("box") or det.get("bbox")
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    try:
        x1, y1, x2, y2 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x1) and math.isfinite(y1) and math.isfinite(x2) and math.isfinite(y2)):
        return None
    if x2 <= x1 or y2 <= y1:
        return None
    return [x1, y1, x2, y2]


def parse_detection(det: Dict[str, Any]) -> Optional[ParsedDetection]:
    if not isinstance(det, dict):
        return None
    box = detection_box(det)
    if box is None:
        return None
    raw_track_id = det.get("track_id")
    track_id = None
    if raw_track_id is not None:
        try:
            track_id = int(raw_track_id)
        except (TypeError, ValueError):
            track_id = None
    return ParsedDetection(
        box=box,
        score=detection_score(det),
        label=detection_label(det),
        track_id=track_id,
        payload=dict(det),
    )


def filter_parsed(
    detections: Iterable[ParsedDetection],
    label_filter: Sequence[Any],
) -> List[ParsedDetection]:
    if not label_filter:
        return list(detections)
    allowed = {str(item) for item in label_filter}
    kept = []
    for det in detections:
        class_id = det.payload.get("class")
        if det.label in allowed or str(class_id) in allowed:
            kept.append(det)
            continue
        if class_id is not None and class_id in label_filter:
            kept.append(det)
    return kept


def normalize_label_filter(label_filter: Optional[Sequence[Any]] = None) -> List[str]:
    if not label_filter:
        return []
    if isinstance(label_filter, str):
        return [part.strip() for part in label_filter.split(",") if part.strip()]
    return [str(item).strip() for item in label_filter if str(item).strip()]


def parse_detections(
    detections: Optional[Iterable[Dict[str, Any]]],
    label_filter: Sequence[Any] = (),
) -> List[ParsedDetection]:
    parsed = []
    for det in detections or []:
        item = parse_detection(det)
        if item is not None:
            parsed.append(item)
    return filter_parsed(parsed, normalize_label_filter(label_filter))


def center_of(box: Sequence[float]) -> Tuple[float, float]:
    return (float(box[0]) + float(box[2])) / 2.0, (float(box[1]) + float(box[3])) / 2.0


def append_history(track: Track, timestamp: float, history_size: int) -> None:
    cx, cy = center_of(track.box)
    size = int(history_size)
    if not isinstance(track.history, deque) or track.history.maxlen != size:
        track.history = deque(track.history, maxlen=size)
    track.history.append((float(timestamp), cx, cy))
    if not isinstance(track.box_history, deque) or track.box_history.maxlen != size:
        track.box_history = deque(track.box_history, maxlen=size)
    track.box_history.append((float(timestamp), [float(v) for v in track.box[:4]]))


def new_track(
    track_id: int,
    det: ParsedDetection,
    timestamp: float,
    history_size: int,
) -> Track:
    track = Track(
        track_id=track_id,
        box=list(det.box),
        label=det.label,
        confidence=det.score,
        hits=1,
        misses=0,
        age=1,
        last_seen_ts=float(timestamp),
        first_seen_ts=float(timestamp),
        segment_start_ts=float(timestamp),
        history=deque(maxlen=int(history_size)),
        box_history=deque(maxlen=int(history_size)),
        payload=dict(det.payload),
    )
    append_history(track, timestamp, history_size)
    return track


def mark_matched(track: Track, det: ParsedDetection, timestamp: float, history_size: int) -> None:
    track.box = list(det.box)
    track.label = det.label
    track.confidence = det.score
    track.payload = dict(det.payload)
    track.hits += 1
    track.misses = 0
    track.age += 1
    track.last_seen_ts = float(timestamp)
    append_history(track, timestamp, history_size)


def mark_missed(track: Track) -> None:
    track.misses += 1
    track.age += 1


def prune_tracks(tracks: List[Track], max_misses: int, max_tracks: int) -> List[Track]:
    alive = [track for track in tracks if track.misses < int(max_misses)]
    overflow = len(alive) - int(max_tracks)
    if overflow <= 0:
        return alive
    ranked = sorted(
        alive,
        key=lambda track: (-track.misses, track.last_seen_ts, track.age),
    )
    drop_ids = {id(track) for track in ranked[:overflow]}
    return [track for track in alive if id(track) not in drop_ids]


def confirmed_tracks(tracks: Sequence[Track], min_hits: int) -> List[Track]:
    return [track for track in tracks if track.hits >= int(min_hits) and track.misses == 0]


def associate_class_aware(
    tracks: Sequence[Track],
    detections: Sequence[ParsedDetection],
    iou_threshold: float,
    box_fn=None,
    max_center_dist_ratio: float = 0.0,
):
    if box_fn is None:
        box_fn = lambda track: track.box

    matches: List[Tuple[int, int]] = []
    unmatched_tracks = set(range(len(tracks)))
    unmatched_dets = set(range(len(detections)))
    labels = {track.label for track in tracks} | {det.label for det in detections}

    for label in labels:
        track_indices = [idx for idx, track in enumerate(tracks) if track.label == label]
        det_indices = [idx for idx, det in enumerate(detections) if det.label == label]
        if not track_indices or not det_indices:
            continue
        local_matches, _, _ = associate_by_iou(
            [box_fn(tracks[idx]) for idx in track_indices],
            [detections[idx].box for idx in det_indices],
            iou_threshold,
            max_center_dist_ratio=max_center_dist_ratio,
        )
        for local_t, local_d in local_matches:
            track_idx = track_indices[local_t]
            det_idx = det_indices[local_d]
            matches.append((track_idx, det_idx))
            unmatched_tracks.discard(track_idx)
            unmatched_dets.discard(det_idx)

    return matches, sorted(unmatched_tracks), sorted(unmatched_dets)


class IdAllocator:
    def __init__(self) -> None:
        self.next_id = 1

    def allocate(
        self,
        preferred: Optional[int] = None,
        live_ids: Optional[Iterable[int]] = None,
    ) -> int:
        live = {int(item) for item in (live_ids or [])}
        if preferred is not None:
            preferred_id = int(preferred)
            if preferred_id > 0 and preferred_id not in live:
                self.next_id = max(self.next_id, preferred_id + 1)
                return preferred_id
        while self.next_id in live:
            self.next_id += 1
        track_id = self.next_id
        self.next_id += 1
        return track_id

    def reset(self) -> None:
        self.next_id = 1


def split_passthrough(detections: Sequence[ParsedDetection]) -> Tuple[List[ParsedDetection], List[ParsedDetection]]:
    owned: List[ParsedDetection] = []
    fresh: List[ParsedDetection] = []
    for det in detections:
        if det.track_id is None:
            fresh.append(det)
        else:
            owned.append(det)
    return owned, fresh


def find_track(tracks: Sequence[Track], track_id: Optional[int]) -> Optional[Track]:
    if track_id is None:
        return None
    for track in tracks:
        if track.track_id == track_id:
            return track
    return None


def resolve_timestamp(timestamp: Optional[float], fallback_age: int) -> float:
    if timestamp is None:
        return float(fallback_age)
    return float(timestamp)


def create_tracker(backend: str = BACKEND_IOU, **kwargs) -> BaseTracker:
    normalized = str(backend or BACKEND_IOU).strip().lower()
    if normalized in {"byte", "byte_track"}:
        normalized = BACKEND_BYTETRACK
    if normalized == BACKEND_IOU:
        from app.user_scripts.common.iou_tracker import IoUTracker

        defaults = DEFAULTS[BACKEND_IOU]
        return IoUTracker(
            match_iou=kwargs.get("match_iou", defaults["match_iou"]),
            max_misses=kwargs.get("max_misses", defaults["max_misses"]),
            min_hits=kwargs.get("min_hits", defaults["min_hits"]),
            max_tracks=kwargs.get("max_tracks", defaults["max_tracks"]),
            history_size=kwargs.get("history_size", defaults["history_size"]),
            label_filter=normalize_label_filter(kwargs.get("label_filter")),
            max_center_dist_ratio=kwargs.get("max_center_dist_ratio", defaults["max_center_dist_ratio"]),
        )
    if normalized == BACKEND_BYTETRACK:
        from app.user_scripts.common.byte_tracker import ByteTracker

        defaults = DEFAULTS[BACKEND_BYTETRACK]
        return ByteTracker(
            max_misses=kwargs.get("max_misses", defaults["max_misses"]),
            min_hits=kwargs.get("min_hits", defaults["min_hits"]),
            max_tracks=kwargs.get("max_tracks", defaults["max_tracks"]),
            history_size=kwargs.get("history_size", defaults["history_size"]),
            label_filter=normalize_label_filter(kwargs.get("label_filter")),
            track_high_thresh=kwargs.get("track_high_thresh", defaults["track_high_thresh"]),
            track_low_thresh=kwargs.get("track_low_thresh", defaults["track_low_thresh"]),
            new_track_thresh=kwargs.get("new_track_thresh", defaults["new_track_thresh"]),
            match_thresh=kwargs.get("match_thresh", defaults["match_thresh"]),
            max_center_dist_ratio=kwargs.get("max_center_dist_ratio", defaults["max_center_dist_ratio"]),
        )
    if normalized in {BACKEND_BOTSORT_REID, "botsort", "reid"}:
        from app.user_scripts.common.bot_sort_reid_tracker import BoTSortReIdTracker

        defaults = DEFAULTS[BACKEND_BOTSORT_REID]
        return BoTSortReIdTracker(
            max_misses=kwargs.get("max_misses", defaults["max_misses"]),
            min_hits=kwargs.get("min_hits", defaults["min_hits"]),
            max_tracks=kwargs.get("max_tracks", defaults["max_tracks"]),
            history_size=kwargs.get("history_size", defaults["history_size"]),
            label_filter=kwargs.get("label_filter"),
            track_high_thresh=kwargs.get("track_high_thresh", defaults["track_high_thresh"]),
            track_low_thresh=kwargs.get("track_low_thresh", defaults["track_low_thresh"]),
            new_track_thresh=kwargs.get("new_track_thresh", defaults["new_track_thresh"]),
            match_thresh=kwargs.get("match_thresh", defaults["match_thresh"]),
            appearance_threshold=kwargs.get("appearance_threshold", defaults["appearance_threshold"]),
            appearance_reject_threshold=kwargs.get(
                "appearance_reject_threshold", defaults["appearance_reject_threshold"]
            ),
            proximity_threshold=kwargs.get("proximity_threshold", defaults["proximity_threshold"]),
            reid_memory_seconds=kwargs.get("reid_memory_seconds", defaults["reid_memory_seconds"]),
            feature_ema_alpha=kwargs.get("feature_ema_alpha", defaults["feature_ema_alpha"]),
            feature_gallery_size=kwargs.get("feature_gallery_size", defaults["feature_gallery_size"]),
            occlusion_iou_thresh=kwargs.get("occlusion_iou_thresh", defaults["occlusion_iou_thresh"]),
            feature_update_min_conf=kwargs.get("feature_update_min_conf", defaults["feature_update_min_conf"]),
            max_center_dist_ratio=kwargs.get("max_center_dist_ratio", defaults["max_center_dist_ratio"]),
        )
    raise ValueError(f"未知跟踪后端: {backend}，可选 {SUPPORTED_BACKENDS}")
