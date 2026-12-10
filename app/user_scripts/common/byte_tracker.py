"""ByteTrack: Kalman prediction plus two-stage high/low-score association."""

from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from app.user_scripts.common.tracker import (
    BACKEND_BYTETRACK,
    BaseTracker,
    IdAllocator,
    ParsedDetection,
    Track,
    associate_class_aware,
    confirmed_tracks,
    find_track,
    mark_matched,
    mark_missed,
    new_track,
    normalize_label_filter,
    parse_detections,
    prune_tracks,
    resolve_timestamp,
    split_passthrough,
)


class KalmanFilterXYAH:
    """Constant-velocity Kalman filter on (center x, center y, aspect, height)."""

    _UPDATE_MAT = np.eye(4, 8, dtype=np.float64)

    def __init__(self) -> None:
        self._std_weight_position = 1.0 / 20.0
        self._std_weight_velocity = 1.0 / 160.0

    @staticmethod
    def _motion_mat(dt: float) -> np.ndarray:
        mat = np.eye(8, dtype=np.float64)
        mat[0, 4] = dt
        mat[1, 5] = dt
        mat[2, 6] = dt
        mat[3, 7] = dt
        return mat

    def initiate(self, measurement: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        mean = np.empty(8, dtype=np.float64)
        mean[:4] = measurement
        mean[4:] = 0.0
        h = max(1e-3, float(measurement[3]))
        p = 2.0 * self._std_weight_position * h
        v = 10.0 * self._std_weight_velocity * h
        covariance = np.diag([p * p, p * p, 1e-4, p * p, v * v, v * v, 1e-10, v * v])
        return mean, covariance

    def predict(
        self,
        mean: np.ndarray,
        covariance: np.ndarray,
        dt: float = 1.0,
    ) -> Tuple[np.ndarray, np.ndarray]:
        step = max(1e-3, float(dt)) if math.isfinite(dt) else 1.0
        h = max(1e-3, float(mean[3]))
        new_mean = mean.copy()
        new_mean[:4] += step * mean[4:]

        # Exploits F = [[I, dt*I], [0, I]] block structure directly without 8x8 matmuls.
        p00 = covariance[:4, :4]
        p01 = covariance[:4, 4:]
        p10 = covariance[4:, :4]
        p11 = covariance[4:, 4:]
        new_cov = np.empty((8, 8), dtype=np.float64)
        new_cov[:4, :4] = p00 + step * (p01 + p10) + (step * step) * p11
        new_cov[:4, 4:] = p01 + step * p11
        new_cov[4:, :4] = p10 + step * p11
        new_cov[4:, 4:] = p11

        p_var = (self._std_weight_position * h) ** 2 * step
        v_var = (self._std_weight_velocity * h) ** 2 * step
        new_cov[0, 0] += p_var
        new_cov[1, 1] += p_var
        new_cov[2, 2] += 1e-4 * step
        new_cov[3, 3] += p_var
        new_cov[4, 4] += v_var
        new_cov[5, 5] += v_var
        new_cov[6, 6] += 1e-10 * step
        new_cov[7, 7] += v_var
        return new_mean, new_cov

    def update(
        self,
        mean: np.ndarray,
        covariance: np.ndarray,
        measurement: np.ndarray,
    ) -> Tuple[np.ndarray, np.ndarray]:
        projected_mean, projected_cov = self.project(mean, covariance)
        # H = [I_4 | 0_4] => covariance @ H.T == covariance[:, :4]
        kalman_gain = np.linalg.solve(projected_cov.T, covariance[:, :4].T).T
        innovation = measurement - projected_mean
        new_mean = mean + kalman_gain @ innovation
        new_cov = covariance - kalman_gain @ projected_cov @ kalman_gain.T
        return new_mean, new_cov

    @property
    def _update_mat(self) -> np.ndarray:
        return self._UPDATE_MAT

    def project(self, mean: np.ndarray, covariance: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        h = max(1e-3, float(mean[3]))
        p_var = (self._std_weight_position * h) ** 2
        projected_mean = mean[:4].copy()
        projected_cov = covariance[:4, :4].copy()
        projected_cov[0, 0] += p_var
        projected_cov[1, 1] += p_var
        projected_cov[2, 2] += 1e-2
        projected_cov[3, 3] += p_var
        return projected_mean, projected_cov


def xyxy_to_xyah(box: Sequence[float]) -> np.ndarray:
    x1, y1, x2, y2 = [float(v) for v in box[:4]]
    width = max(1e-6, x2 - x1)
    height = max(1e-6, y2 - y1)
    return np.array([x1 + width / 2.0, y1 + height / 2.0, width / height, height], dtype=np.float64)


def xyah_to_xyxy(xyah: Sequence[float]) -> List[float]:
    cx, cy, aspect, height = [float(v) for v in xyah[:4]]
    height = max(1e-6, height)
    width = max(1e-6, aspect * height)
    return [cx - width / 2.0, cy - height / 2.0, cx + width / 2.0, cy + height / 2.0]


class AdaptiveStepEstimator:
    """Convert raw sample timestamps into a bounded relative Kalman step dt."""

    def __init__(self, min_step: float = 0.25, max_step: float = 4.0) -> None:
        self.min_step = float(min_step)
        self.max_step = float(max_step)
        self._last_timestamp: Optional[float] = None
        self._nominal_dt: Optional[float] = None

    def reset(self) -> None:
        self._last_timestamp = None
        self._nominal_dt = None

    def step(self, timestamp: float) -> float:
        ts = float(timestamp)
        if self._last_timestamp is None:
            self._last_timestamp = ts
            return 1.0
        delta = ts - self._last_timestamp
        self._last_timestamp = ts
        if not math.isfinite(delta) or delta <= 0.0:
            return 1.0
        if self._nominal_dt is None:
            self._nominal_dt = delta
            return 1.0
        rel = delta / self._nominal_dt
        if 0.5 <= rel <= 2.0:
            self._nominal_dt = 0.85 * self._nominal_dt + 0.15 * delta
        return max(self.min_step, min(self.max_step, rel))


class ByteTracker(BaseTracker):
    backend = BACKEND_BYTETRACK

    def __init__(
        self,
        max_misses: int = 30,
        min_hits: int = 1,
        max_tracks: int = 256,
        history_size: int = 32,
        label_filter: Optional[Sequence[Any]] = None,
        track_high_thresh: float = 0.5,
        track_low_thresh: float = 0.1,
        new_track_thresh: float = 0.6,
        match_thresh: float = 0.8,
        max_center_dist_ratio: float = 0.0,
    ) -> None:
        self.max_misses = max(1, int(max_misses))
        self.min_hits = max(1, int(min_hits))
        self.max_tracks = max(1, int(max_tracks))
        self.history_size = max(0, int(history_size))
        self.label_filter = normalize_label_filter(label_filter)
        self.track_high_thresh = float(track_high_thresh)
        self.track_low_thresh = float(track_low_thresh)
        self.new_track_thresh = float(new_track_thresh)
        # ByteTrack original thresholds are costs on (1 - IoU).
        self.match_thresh = float(match_thresh)
        self.high_iou_thresh = max(0.0, 1.0 - self.match_thresh)
        self.low_iou_thresh = 0.5
        self.unconfirmed_iou_thresh = 0.3
        self.max_center_dist_ratio = max(0.0, float(max_center_dist_ratio or 0.0))
        self.tracks: List[Track] = []
        self._ids = IdAllocator()
        self._kf = KalmanFilterXYAH()
        self._kf_state: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
        self._step_estimator = AdaptiveStepEstimator()
        self._frame_index = 0

    def reset(self) -> None:
        self.tracks = []
        self._ids.reset()
        self._kf_state = {}
        self._step_estimator.reset()
        self._frame_index = 0

    def update(
        self,
        detections: Optional[Iterable[Dict[str, Any]]] = None,
        timestamp: Optional[float] = None,
    ) -> List[Track]:
        self._frame_index += 1
        ts = resolve_timestamp(timestamp, self._frame_index)
        step_dt = self._step_estimator.step(ts)
        self._predict_all(step_dt)
        parsed = parse_detections(detections, self.label_filter)
        owned, fresh = split_passthrough(parsed)
        matched_ids = set()

        for det in owned:
            existing = find_track(self.tracks, det.track_id)
            if existing is not None and id(existing) not in matched_ids:
                self._commit_match(existing, det, ts)
                matched_ids.add(id(existing))
                continue
            started = self._start_track(det, ts, preferred_id=det.track_id)
            matched_ids.add(id(started))

        remaining_tracks = [track for track in self.tracks if id(track) not in matched_ids]
        high_dets = [det for det in fresh if det.score >= self.track_high_thresh]
        low_dets = [
            det for det in fresh
            if self.track_low_thresh <= det.score < self.track_high_thresh
        ]

        confirmed = [track for track in remaining_tracks if track.hits >= self.min_hits]
        unconfirmed = [track for track in remaining_tracks if track.hits < self.min_hits]

        leftover_high, leftover_confirmed = self._associate(
            confirmed, high_dets, self.high_iou_thresh, ts, matched_ids,
            max_center_dist_ratio=self.max_center_dist_ratio,
        )
        _leftover_low, leftover_confirmed = self._associate(
            leftover_confirmed, low_dets, self.low_iou_thresh, ts, matched_ids
        )
        leftover_high, leftover_unconfirmed = self._associate(
            unconfirmed, leftover_high, self.unconfirmed_iou_thresh, ts, matched_ids,
            max_center_dist_ratio=self.max_center_dist_ratio,
        )

        for track in leftover_confirmed + leftover_unconfirmed:
            if id(track) not in matched_ids:
                mark_missed(track)

        for det in leftover_high:
            if det.score >= self.new_track_thresh:
                self._start_track(det, ts)

        self.tracks = prune_tracks(self.tracks, self.max_misses, self.max_tracks)
        alive_ids = {track.track_id for track in self.tracks}
        self._kf_state = {
            track_id: state for track_id, state in self._kf_state.items() if track_id in alive_ids
        }
        return confirmed_tracks(self.tracks, self.min_hits)

    def _predict_all(self, dt: float) -> None:
        for track in self.tracks:
            state = self._kf_state.get(track.track_id)
            if state is None:
                mean, cov = self._kf.initiate(xyxy_to_xyah(track.box))
            else:
                mean, cov = state
            mean, cov = self._kf.predict(mean, cov, dt)
            self._kf_state[track.track_id] = (mean, cov)

    def _predicted_box(self, track: Track) -> List[float]:
        state = self._kf_state.get(track.track_id)
        if state is None:
            return list(track.box)
        return xyah_to_xyxy(state[0])

    def _associate(
        self,
        tracks: List[Track],
        detections: List[ParsedDetection],
        iou_threshold: float,
        timestamp: float,
        matched_ids: set,
        max_center_dist_ratio: float = 0.0,
    ) -> Tuple[List[ParsedDetection], List[Track]]:
        if not tracks or not detections:
            return detections, tracks
        matches, unmatched_track_idx, unmatched_det_idx = associate_class_aware(
            tracks,
            detections,
            iou_threshold,
            box_fn=self._predicted_box,
            max_center_dist_ratio=max_center_dist_ratio,
        )
        for track_idx, det_idx in matches:
            track = tracks[track_idx]
            self._commit_match(track, detections[det_idx], timestamp)
            matched_ids.add(id(track))
        leftover_dets = [detections[idx] for idx in unmatched_det_idx]
        leftover_tracks = [tracks[idx] for idx in unmatched_track_idx]
        return leftover_dets, leftover_tracks

    def _commit_match(self, track: Track, det: ParsedDetection, timestamp: float) -> None:
        mark_matched(track, det, timestamp, self.history_size)
        measurement = xyxy_to_xyah(det.box)
        state = self._kf_state.get(track.track_id)
        if state is None:
            mean, cov = self._kf.initiate(measurement)
        else:
            mean, cov = self._kf.update(state[0], state[1], measurement)
        self._kf_state[track.track_id] = (mean, cov)

    def _start_track(
        self,
        det: ParsedDetection,
        timestamp: float,
        preferred_id: Optional[int] = None,
    ) -> Track:
        live_ids = {item.track_id for item in self.tracks}
        track = new_track(self._ids.allocate(preferred_id, live_ids), det, timestamp, self.history_size)
        self.tracks.append(track)
        self._kf_state[track.track_id] = self._kf.initiate(xyxy_to_xyah(det.box))
        return track
