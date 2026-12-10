"""BoT-SORT style single-camera tracker with appearance re-identification."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import math
from typing import Any, Deque, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from app.user_scripts.common import tracker as tracker_common
from app.user_scripts.common.byte_tracker import (
    AdaptiveStepEstimator,
    KalmanFilterXYAH,
    xyah_to_xyxy,
    xyxy_to_xyah,
)
from app.user_scripts.common.tracker import (
    BaseTracker,
    IdAllocator,
    ParsedDetection,
    Track,
    append_history,
    assign_cost_matrix,
    box_iou,
    box_normalized_distance,
    confirmed_tracks,
    mark_missed,
    new_track,
    normalize_label_filter,
    pairwise_iou,
    parse_detections,
    resolve_timestamp,
)


BACKEND_BOTSORT_REID = 'botsort_reid'
_DEFAULT_RECOVERY_CONTINUITY_RATIO = 1.5


@dataclass
class TrackAppearance:
    ema: np.ndarray
    gallery: Deque[np.ndarray] = field(default_factory=deque)
    update_count: int = 1
    provisional: bool = False


@dataclass
class LostTrack:
    track: Track
    appearance: TrackAppearance
    lost_at: float

    @property
    def feature(self) -> np.ndarray:
        return self.appearance.ema


def _feature(det: ParsedDetection) -> Optional[np.ndarray]:
    value = det.payload.pop('_reid_embedding', None)
    if value is None:
        return None
    vector = np.asarray(value, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vector))
    if not np.isfinite(norm) or norm <= 1e-12:
        return None
    vector = vector / norm
    return vector if np.all(np.isfinite(vector)) else None


def _assign_cost(cost: np.ndarray, invalid_cost: float = 1e5):
    return assign_cost_matrix(cost, invalid_cost=invalid_cost)


def _peer_max_ious(detections: Sequence[ParsedDetection]) -> List[float]:
    count = len(detections)
    if count <= 1:
        return [0.0] * count
    boxes = [det.box for det in detections]
    iou_mat = pairwise_iou(boxes, boxes)
    np.fill_diagonal(iou_mat, 0.0)
    return iou_mat.max(axis=1).tolist()


def _aspect_ratio_ok(box: Sequence[float]) -> bool:
    width = max(1.0, float(box[2]) - float(box[0]))
    height = max(0.0, float(box[3]) - float(box[1]))
    ratio = height / width
    return 0.8 <= ratio <= 5.5


class BoTSortReIdTracker(BaseTracker):
    backend = BACKEND_BOTSORT_REID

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
        appearance_threshold: float = 0.75,
        appearance_reject_threshold: Optional[float] = None,
        proximity_threshold: float = 0.2,
        reid_memory_seconds: float = 300.0,
        feature_ema_alpha: float = 0.9,
        feature_gallery_size: int = 8,
        occlusion_iou_thresh: float = 0.35,
        feature_update_min_conf: float = 0.55,
        max_center_dist_ratio: float = 0.0,
    ) -> None:
        self.max_misses = max(1, int(max_misses))
        self.min_hits = max(1, int(min_hits))
        self.max_tracks = max(1, int(max_tracks))
        self.history_size = max(1, int(history_size))
        self.label_filter = normalize_label_filter(['person'] if label_filter is None else label_filter)
        self.track_high_thresh = float(track_high_thresh)
        self.track_low_thresh = float(track_low_thresh)
        self.new_track_thresh = float(new_track_thresh)
        self.match_thresh = float(match_thresh)
        self.proximity_threshold = float(proximity_threshold)
        self.appearance_threshold = float(appearance_threshold)
        if appearance_reject_threshold is None or appearance_reject_threshold == '':
            self.appearance_reject_threshold = max(0.35, self.appearance_threshold - 0.20)
        else:
            self.appearance_reject_threshold = min(
                self.appearance_threshold, max(0.0, float(appearance_reject_threshold))
            )
        self.reid_memory_seconds = max(0.0, float(reid_memory_seconds))
        self.feature_ema_alpha = min(0.999, max(0.0, float(feature_ema_alpha)))
        self.feature_gallery_size = max(1, int(feature_gallery_size))
        self.occlusion_iou_thresh = min(1.0, max(0.0, float(occlusion_iou_thresh)))
        self.feature_update_min_conf = min(1.0, max(0.0, float(feature_update_min_conf)))
        self.max_center_dist_ratio = max(0.0, float(max_center_dist_ratio or 0.0))

        self.tracks: List[Track] = []
        self.lost: Dict[int, LostTrack] = {}
        self._appearances: Dict[int, TrackAppearance] = {}
        self._kf = KalmanFilterXYAH()
        self._kf_state: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
        self._step_estimator = AdaptiveStepEstimator()
        self._ids = IdAllocator()
        self._frame_index = 0
        self._seen_track_ids: set[int] = set()
        self._session_degraded_frames = 0
        self._session_reactivations = 0
        self._session_occlusion_recoveries = 0
        self._last_metrics: Dict[str, Any] = {}

    @property
    def features(self) -> Dict[int, np.ndarray]:
        """Backward-compatible mapping of track_id -> L2-normalized EMA vector."""
        return {tid: app.ema for tid, app in self._appearances.items()}

    def get_track_appearance(self, track_id: int) -> Optional[TrackAppearance]:
        """Return the internal TrackAppearance for an active track, if available."""
        return self._appearances.get(int(track_id))

    def last_frame_metrics(self) -> Dict[str, Any]:
        return dict(self._last_metrics)

    def reset(self) -> None:
        self.tracks = []
        self.lost = {}
        self._appearances = {}
        self._kf_state = {}
        self._step_estimator.reset()
        self._ids.reset()
        self._frame_index = 0
        self._seen_track_ids.clear()
        self._session_degraded_frames = 0
        self._session_reactivations = 0
        self._session_occlusion_recoveries = 0
        self._last_metrics = {}

    def _apply_camera_motion(self, camera_motion: Optional[Any]) -> None:
        """Persistently warp Kalman state and track boxes so multi-frame motion accumulates."""
        if camera_motion is None:
            return
        matrix: Optional[np.ndarray] = None
        dx = 0.0
        dy = 0.0
        if isinstance(camera_motion, np.ndarray) and camera_motion.shape == (2, 3):
            matrix = camera_motion.astype(np.float64, copy=False)
            if not np.all(np.isfinite(matrix)):
                return
        elif isinstance(camera_motion, (list, tuple)) and len(camera_motion) == 2 and isinstance(camera_motion[0], (list, tuple, np.ndarray)):
            candidate = np.asarray(camera_motion, dtype=np.float64)
            if candidate.shape == (2, 3) and np.all(np.isfinite(candidate)):
                matrix = candidate
            else:
                return
        elif isinstance(camera_motion, (list, tuple, np.ndarray)) and len(camera_motion) >= 2:
            dx = float(camera_motion[0])
            dy = float(camera_motion[1])
            if not (math.isfinite(dx) and math.isfinite(dy)):
                return
            if dx == 0.0 and dy == 0.0:
                return
        else:
            return

        for track in self.tracks:
            state = self._kf_state.get(track.track_id)
            if state is None:
                state = self._kf.initiate(xyxy_to_xyah(track.box))
            mean = state[0].copy()
            cov = state[1]
            if matrix is not None:
                linear = matrix[:, :2]
                trans = matrix[:, 2]
                scale = math.hypot(float(matrix[0, 0]), float(matrix[1, 0]))
                scale = min(2.0, max(0.5, scale))
                new_xy = linear @ mean[:2] + trans
                new_vel = linear @ mean[4:6]
                mean[0] = float(new_xy[0])
                mean[1] = float(new_xy[1])
                mean[3] = max(1.0, float(mean[3]) * scale)
                mean[4] = float(new_vel[0])
                mean[5] = float(new_vel[1])
                mean[7] = float(mean[7]) * scale
                track.box = xyah_to_xyxy(mean)
            else:
                mean[0] += dx
                mean[1] += dy
                track.box = [
                    track.box[0] + dx,
                    track.box[1] + dy,
                    track.box[2] + dx,
                    track.box[3] + dy,
                ]
            self._kf_state[track.track_id] = (mean, cov)

    def _predict(self, dt: float = 1.0) -> None:
        for track in self.tracks:
            state = self._kf_state.get(track.track_id)
            if state is None:
                state = self._kf.initiate(xyxy_to_xyah(track.box))
            self._kf_state[track.track_id] = self._kf.predict(state[0], state[1], dt)

    def _predicted_box(self, track: Track) -> List[float]:
        state = self._kf_state.get(track.track_id)
        return xyah_to_xyxy(state[0]) if state is not None else list(track.box)

    def _is_clean_for_feature_update(self, det: ParsedDetection, peer_max_iou: float) -> bool:
        min_conf = max(self.track_high_thresh, self.feature_update_min_conf)
        if det.score < min_conf:
            return False
        if peer_max_iou > self.occlusion_iou_thresh:
            return False
        return _aspect_ratio_ok(det.box)

    def _update_feature(
        self,
        track_id: int,
        value: Optional[np.ndarray],
        *,
        is_clean: bool = True,
    ) -> None:
        if value is None:
            return
        feat = np.asarray(value, dtype=np.float32)
        current = self._appearances.get(track_id)
        if current is None or current.ema.shape != feat.shape:
            gallery: Deque[np.ndarray] = deque([feat], maxlen=self.feature_gallery_size)
            self._appearances[track_id] = TrackAppearance(
                ema=feat,
                gallery=gallery,
                update_count=1,
                provisional=not is_clean,
            )
            return
        if not is_clean:
            return
        if current.provisional:
            current.ema = feat
            current.gallery.clear()
            current.gallery.append(feat)
            current.update_count = 1
            current.provisional = False
            return
        alpha = min(self.feature_ema_alpha, 0.7) if current.update_count < 3 else self.feature_ema_alpha
        blended = alpha * current.ema + (1.0 - alpha) * feat
        norm = float(np.linalg.norm(blended))
        if norm > 1e-12 and np.isfinite(norm):
            current.ema = np.asarray(blended / norm, dtype=np.float32)
        current.update_count += 1
        if (
            len(current.gallery) == 0
            or float(np.dot(feat, current.gallery[-1])) < 0.96
            or current.update_count % 2 == 0
        ):
            current.gallery.append(feat)

    @staticmethod
    def _appearance_similarity(
        appearance: Optional[TrackAppearance],
        feature: Optional[np.ndarray],
        *,
        mode: str = 'active',
    ) -> Tuple[Optional[float], Optional[float]]:
        if appearance is None or feature is None or appearance.ema.shape != feature.shape:
            return None, None
        ema_sim = max(-1.0, min(1.0, float(np.dot(appearance.ema, feature))))
        gallery_max = max(
            (max(-1.0, min(1.0, float(np.dot(item, feature)))) for item in appearance.gallery),
            default=ema_sim,
        )
        if mode == 'lost':
            return 0.4 * ema_sim + 0.6 * gallery_max, ema_sim
        return max(ema_sim, gallery_max), ema_sim

    @staticmethod
    def _batch_appearance_similarity(
        appearances: Sequence[Optional[TrackAppearance]],
        det_features: Sequence[Optional[np.ndarray]],
        *,
        mode: str = 'active',
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Compute (sim_matrix, ema_matrix) of shape (R, C) via a single BLAS GEMM.

        Entries where either appearance or detection feature is missing / mismatched are NaN.
        """
        num_rows = len(appearances)
        num_cols = len(det_features)
        sim_mat = np.full((num_rows, num_cols), np.nan, dtype=np.float64)
        ema_mat = np.full((num_rows, num_cols), np.nan, dtype=np.float64)
        if num_rows == 0 or num_cols == 0:
            return sim_mat, ema_mat

        # Group detection features by shape (typically a single embedding dim, e.g. (512,)).
        det_by_shape: Dict[Tuple[int, ...], List[int]] = {}
        for col, feat in enumerate(det_features):
            if feat is not None:
                det_by_shape.setdefault(feat.shape, []).append(col)
        if not det_by_shape:
            return sim_mat, ema_mat

        for shape, cols in det_by_shape.items():
            ema_rows: List[int] = []
            ema_vecs: List[np.ndarray] = []
            gal_row_idx: List[int] = []
            gal_vecs: List[np.ndarray] = []
            for row, app in enumerate(appearances):
                if app is None or app.ema.shape != shape:
                    continue
                ema_rows.append(row)
                ema_vecs.append(app.ema)
                for item in app.gallery:
                    if item.shape == shape:
                        gal_row_idx.append(row)
                        gal_vecs.append(item)
            if not ema_rows:
                continue

            det_mat = np.stack([det_features[c] for c in cols], axis=0).astype(np.float32, copy=False)
            ema_mat_f32 = np.stack(ema_vecs, axis=0).astype(np.float32, copy=False)
            ema_sims = np.clip(ema_mat_f32 @ det_mat.T, -1.0, 1.0).astype(np.float64, copy=False)

            row_arr = np.asarray(ema_rows, dtype=np.intp)
            col_arr = np.asarray(cols, dtype=np.intp)
            ema_mat[np.ix_(row_arr, col_arr)] = ema_sims

            if gal_vecs:
                gal_mat_f32 = np.stack(gal_vecs, axis=0).astype(np.float32, copy=False)
                gal_sims = np.clip(gal_mat_f32 @ det_mat.T, -1.0, 1.0).astype(np.float64, copy=False)
                row_to_local = {r: idx for idx, r in enumerate(ema_rows)}
                local_gal_idx = np.asarray([row_to_local[r] for r in gal_row_idx], dtype=np.intp)
                gal_max = np.full_like(ema_sims, -np.inf)
                np.maximum.at(gal_max, local_gal_idx, gal_sims)
                has_gal = np.isfinite(gal_max)
                gal_effective = np.where(has_gal, gal_max, ema_sims)
            else:
                gal_effective = ema_sims

            if mode == 'lost':
                combined = 0.4 * ema_sims + 0.6 * gal_effective
            else:
                combined = np.maximum(ema_sims, gal_effective)
            sim_mat[np.ix_(row_arr, col_arr)] = combined

        return sim_mat, ema_mat

    @staticmethod
    def _annotate(track: Track, status: str, method: str, score: Optional[float] = None, **extra):
        attributes = dict(track.payload.get('attributes') or {})
        attributes.update({
            'reid_status': status,
            'association_method': method,
            'reidentified': status == 'reactivated',
        })
        if score is not None:
            attributes['appearance_score'] = float(score)
        attributes.update(extra)
        track.payload['attributes'] = attributes

    def _commit(
        self,
        track: Track,
        det: ParsedDetection,
        timestamp: float,
        feature: Optional[np.ndarray],
        method: str,
        score: Optional[float] = None,
        status: str = 'matched',
        *,
        is_clean: bool = True,
        reset_kf: bool = False,
        reset_segment: bool = False,
        extra_attrs: Optional[Dict[str, Any]] = None,
    ) -> None:
        ineligible_reason = det.payload.pop('_reid_rejected_reason', None)
        if reset_segment:
            track.history.clear()
            track.box_history.clear()
            track.segment_start_ts = float(timestamp)
        track.box = list(det.box)
        track.label = det.label
        track.confidence = det.score
        track.payload = dict(det.payload)
        track.hits += 1
        track.misses = 0
        track.age += 1
        track.last_seen_ts = float(timestamp)
        append_history(track, timestamp, self.history_size)
        state = None if reset_kf or reset_segment else self._kf_state.get(track.track_id)
        measurement = xyxy_to_xyah(det.box)
        self._kf_state[track.track_id] = (
            self._kf.update(state[0], state[1], measurement)
            if state is not None else self._kf.initiate(measurement)
        )
        self._update_feature(track.track_id, feature, is_clean=is_clean)
        extras = dict(extra_attrs or {})
        if reset_segment:
            extras['trajectory_discontinuity'] = True
        if ineligible_reason and status not in ('reactivated', 'recovered'):
            self._annotate(
                track, 'not_eligible', method, score,
                reid_ineligible_reason=str(ineligible_reason),
                **extras,
            )
        else:
            self._annotate(track, status, method, score, **extras)

    def _recovery_is_continuous(self, track: Track, box: Sequence[float]) -> bool:
        # Use the last observed box because a drifted prediction can overlap a distant detection.
        limit = max(_DEFAULT_RECOVERY_CONTINUITY_RATIO, self.max_center_dist_ratio)
        distance = box_normalized_distance(track.box, box)
        return distance is not None and distance <= limit

    def _match_active(
        self,
        tracks: Sequence[Track],
        detections: Sequence[ParsedDetection],
        det_features: Sequence[Optional[np.ndarray]],
        det_clean: Sequence[bool],
        timestamp: float,
        metrics: Dict[str, Any],
    ):
        if not tracks or not detections:
            return list(range(len(tracks))), list(range(len(detections)))
        invalid = 1e5
        num_tracks = len(tracks)
        num_dets = len(detections)
        cost = np.full((num_tracks, num_dets), invalid, dtype=np.float64)
        pred_boxes = [self._predicted_box(track) for track in tracks]
        det_boxes = [det.box for det in detections]
        iou_mat = pairwise_iou(pred_boxes, det_boxes)
        appearances = [self._appearances.get(track.track_id) for track in tracks]
        sim_mat, _ = self._batch_appearance_similarity(appearances, det_features, mode='active')

        sim_cache: Dict[Tuple[int, int], float] = {}
        min_iou = max(self.proximity_threshold, 1.0 - self.match_thresh)
        for row, track in enumerate(tracks):
            t_label = track.label
            pred_box = pred_boxes[row]
            for col, det in enumerate(detections):
                if t_label != det.label:
                    continue
                iou = float(iou_mat[row, col])
                sim_val = sim_mat[row, col]
                similarity = None if math.isnan(sim_val) else float(sim_val)
                if similarity is not None:
                    sim_cache[(row, col)] = similarity
                if iou >= min_iou:
                    if similarity is not None and similarity < self.appearance_reject_threshold:
                        metrics['rejected_overlaps'] += 1
                        continue
                    iou_dist = 1.0 - iou
                    if similarity is None:
                        cost[row, col] = iou_dist
                    else:
                        emb_dist = max(0.0, 1.0 - similarity)
                        emb_dist_gated = 0.5 * emb_dist if similarity >= self.appearance_threshold else 1.0
                        cost[row, col] = min(iou_dist, emb_dist_gated)
                elif self.max_center_dist_ratio > 0.0:
                    norm_dist = box_normalized_distance(pred_box, det.box)
                    if norm_dist is None or norm_dist > self.max_center_dist_ratio:
                        continue
                    if similarity is not None and similarity < self.appearance_reject_threshold:
                        continue
                    dist_cost = norm_dist / self.max_center_dist_ratio
                    if similarity is None:
                        cost[row, col] = 1.0 + dist_cost
                    else:
                        cost[row, col] = 1.0 + 0.5 * dist_cost + 0.5 * max(0.0, 1.0 - similarity)

        matches, unmatched_tracks, unmatched_dets = _assign_cost(cost)
        for track_idx, det_idx in matches:
            feature = det_features[det_idx]
            similarity = sim_cache.get((track_idx, det_idx))
            method = 'appearance_iou' if similarity is not None else 'motion_iou'
            if similarity is not None:
                metrics['appearance_matches'] += 1
            else:
                metrics['motion_matches'] += 1
            self._commit(
                tracks[track_idx],
                detections[det_idx],
                timestamp,
                feature,
                method,
                similarity,
                is_clean=det_clean[det_idx],
            )
        return unmatched_tracks, unmatched_dets

    def _match_low(
        self,
        tracks: Sequence[Track],
        detections: Sequence[ParsedDetection],
        timestamp: float,
        metrics: Dict[str, Any],
    ):
        if not tracks or not detections:
            return list(range(len(tracks))), list(range(len(detections)))
        invalid = 1e5
        pred_boxes = [self._predicted_box(track) for track in tracks]
        det_boxes = [det.box for det in detections]
        iou_mat = pairwise_iou(pred_boxes, det_boxes)
        cost = np.full((len(tracks), len(detections)), invalid, dtype=np.float64)
        for row, track in enumerate(tracks):
            t_label = track.label
            for col, det in enumerate(detections):
                if t_label == det.label and iou_mat[row, col] >= 0.5:
                    cost[row, col] = 1.0 - float(iou_mat[row, col])
        matches, unmatched_tracks, unmatched_dets = _assign_cost(cost)
        for track_idx, det_idx in matches:
            metrics['low_score_matches'] += 1
            self._commit(
                tracks[track_idx],
                detections[det_idx],
                timestamp,
                None,
                'low_score_iou',
                None,
                is_clean=False,
            )
        return unmatched_tracks, unmatched_dets

    def _match_unconfirmed(
        self,
        tracks: Sequence[Track],
        detections: Sequence[ParsedDetection],
        det_features: Sequence[Optional[np.ndarray]],
        det_clean: Sequence[bool],
        timestamp: float,
        metrics: Dict[str, Any],
    ):
        if not tracks or not detections:
            return list(range(len(tracks))), list(range(len(detections)))
        invalid = 1e5
        pred_boxes = [self._predicted_box(track) for track in tracks]
        det_boxes = [det.box for det in detections]
        iou_mat = pairwise_iou(pred_boxes, det_boxes)
        appearances = [self._appearances.get(track.track_id) for track in tracks]
        sim_mat, _ = self._batch_appearance_similarity(appearances, det_features, mode='active')

        cost = np.full((len(tracks), len(detections)), invalid, dtype=np.float64)
        sim_cache: Dict[Tuple[int, int], float] = {}
        for row, track in enumerate(tracks):
            t_label = track.label
            for col, det in enumerate(detections):
                if t_label != det.label:
                    continue
                iou = float(iou_mat[row, col])
                if iou < 0.3:
                    continue
                sim_val = sim_mat[row, col]
                if not math.isnan(sim_val):
                    similarity = float(sim_val)
                    if similarity < self.appearance_reject_threshold:
                        metrics['rejected_overlaps'] += 1
                        continue
                    sim_cache[(row, col)] = similarity
                cost[row, col] = 1.0 - iou
        matches, unmatched_tracks, unmatched_dets = _assign_cost(cost)
        for track_idx, det_idx in matches:
            feature = det_features[det_idx]
            similarity = sim_cache.get((track_idx, det_idx))
            method = 'appearance_iou' if similarity is not None else 'motion_iou'
            if similarity is not None:
                metrics['appearance_matches'] += 1
            else:
                metrics['motion_matches'] += 1
            self._commit(
                tracks[track_idx],
                detections[det_idx],
                timestamp,
                feature,
                method,
                similarity,
                is_clean=det_clean[det_idx],
            )
        return unmatched_tracks, unmatched_dets

    def _expire_lost(self, timestamp: float) -> None:
        expired = [
            track_id for track_id, item in self.lost.items()
            if timestamp - item.lost_at > self.reid_memory_seconds
        ]
        for track_id in expired:
            self.lost.pop(track_id, None)
            self._appearances.pop(track_id, None)
        if len(self.lost) > self.max_tracks:
            oldest = sorted(self.lost.values(), key=lambda item: item.lost_at)
            for item in oldest[:len(self.lost) - self.max_tracks]:
                self.lost.pop(item.track.track_id, None)
                self._appearances.pop(item.track.track_id, None)

    def _reassociate(
        self,
        candidate_tracks: Sequence[Track],
        detections: Sequence[ParsedDetection],
        det_features: Sequence[Optional[np.ndarray]],
        det_clean: Sequence[bool],
        timestamp: float,
        metrics: Dict[str, Any],
    ):
        """Unified Stage 4: recover occluded/jumped confirmed tracks and reactivate lost gallery."""
        lost_items = list(self.lost.values())
        num_live = len(candidate_tracks)
        num_rows = num_live + len(lost_items)
        if num_rows == 0 or not detections:
            return set(), list(range(len(detections)))

        invalid = 1e5
        min_iou = max(self.proximity_threshold, 1.0 - self.match_thresh)
        cost = np.full((num_rows, len(detections)), invalid, dtype=np.float64)
        match_kind: Dict[Tuple[int, int], Tuple[str, Optional[float]]] = {}

        if num_live > 0:
            live_apps = [self._appearances.get(track.track_id) for track in candidate_tracks]
            live_sim, live_ema = self._batch_appearance_similarity(live_apps, det_features, mode='active')
            live_pred_boxes = [self._predicted_box(track) for track in candidate_tracks]
            det_boxes = [det.box for det in detections]
            live_iou = pairwise_iou(live_pred_boxes, det_boxes)

            for row, track in enumerate(candidate_tracks):
                t_label = track.label
                for col, det in enumerate(detections):
                    if t_label != det.label:
                        continue
                    sim_val = live_sim[row, col]
                    ema_val = live_ema[row, col]
                    similarity = None if math.isnan(sim_val) else float(sim_val)
                    ema_sim = None if math.isnan(ema_val) else float(ema_val)
                    if (
                        similarity is not None
                        and similarity >= self.appearance_threshold
                        and (track.misses < 3 or (ema_sim is not None and ema_sim >= self.appearance_reject_threshold))
                        and (track.misses > 0 or self._recovery_is_continuous(track, det.box))
                    ):
                        # Slight tie-break preference over lost gallery when similarity is identical.
                        cost[row, col] = max(0.0, (1.0 - similarity) - 1e-4)
                        match_kind[(row, col)] = ('occlusion_recovery', similarity)
                        continue
                    if track.misses > 0:
                        iou = float(live_iou[row, col])
                        if iou >= min_iou:
                            if similarity is not None and similarity < self.appearance_reject_threshold:
                                metrics['rejected_overlaps'] += 1
                                continue
                            cost[row, col] = 1.0 + (1.0 - iou)
                            match_kind[(row, col)] = ('motion_recovery', similarity)

        if lost_items:
            lost_sig = tuple(
                (item.track.track_id, id(item.appearance.ema), len(item.appearance.gallery))
                for item in lost_items
            )
            cached_lost = getattr(self, '_lost_gemm_cache', None)
            if cached_lost is None or cached_lost[0] != lost_sig:
                by_shape: Dict[Tuple[int, ...], Tuple[np.ndarray, np.ndarray, Optional[np.ndarray], Optional[np.ndarray]]] = {}
                shape_groups: Dict[Tuple[int, ...], List[int]] = {}
                for offset, item in enumerate(lost_items):
                    shape_groups.setdefault(item.appearance.ema.shape, []).append(offset)
                for shape, offsets in shape_groups.items():
                    ema_mat_f32 = np.stack(
                        [lost_items[o].appearance.ema for o in offsets], axis=0
                    ).astype(np.float32, copy=False)
                    gal_local: List[int] = []
                    gal_vecs: List[np.ndarray] = []
                    for local_i, o in enumerate(offsets):
                        for gv in lost_items[o].appearance.gallery:
                            if gv.shape == shape:
                                gal_local.append(local_i)
                                gal_vecs.append(gv)
                    if gal_vecs:
                        gal_mat_f32 = np.stack(gal_vecs, axis=0).astype(np.float32, copy=False)
                        gal_idx_arr = np.asarray(gal_local, dtype=np.intp)
                    else:
                        gal_mat_f32 = None
                        gal_idx_arr = None
                    by_shape[shape] = (
                        np.asarray(offsets, dtype=np.intp),
                        ema_mat_f32,
                        gal_mat_f32,
                        gal_idx_arr,
                    )
                cached_lost = (lost_sig, by_shape)
                self._lost_gemm_cache = cached_lost

            _, lost_by_shape = cached_lost
            det_by_shape: Dict[Tuple[int, ...], List[int]] = {}
            for col, feat in enumerate(det_features):
                if feat is not None:
                    det_by_shape.setdefault(feat.shape, []).append(col)

            for shape, cols in det_by_shape.items():
                entry_pack = lost_by_shape.get(shape)
                if entry_pack is None:
                    continue
                offset_arr, ema_mat_f32, gal_mat_f32, gal_idx_arr = entry_pack
                det_mat = np.stack([det_features[c] for c in cols], axis=0).astype(np.float32, copy=False)
                ema_sims = np.clip(ema_mat_f32 @ det_mat.T, -1.0, 1.0)
                if gal_mat_f32 is not None and gal_idx_arr is not None:
                    gal_sims = np.clip(gal_mat_f32 @ det_mat.T, -1.0, 1.0)
                    gal_max = np.full_like(ema_sims, -np.inf)
                    np.maximum.at(gal_max, gal_idx_arr, gal_sims)
                    gal_eff = np.where(np.isfinite(gal_max), gal_max, ema_sims)
                else:
                    gal_eff = ema_sims
                combined = 0.4 * ema_sims + 0.6 * gal_eff
                qualifying = (
                    (combined >= self.appearance_threshold)
                    & (ema_sims >= self.appearance_reject_threshold)
                )
                q_rows, q_cols = np.nonzero(qualifying)
                for idx in range(q_rows.size):
                    local_r = int(q_rows[idx])
                    local_c = int(q_cols[idx])
                    offset = int(offset_arr[local_r])
                    col = cols[local_c]
                    if lost_items[offset].track.label != detections[col].label:
                        continue
                    similarity = float(combined[local_r, local_c])
                    row = num_live + offset
                    cost[row, col] = max(0.0, 1.0 - similarity)
                    match_kind[(row, col)] = ('reactivation', similarity)

        matches, _, unmatched_dets = _assign_cost(cost)
        recovered_track_ids = set()
        for row, det_idx in matches:
            kind, score = match_kind[(row, det_idx)]
            det = detections[det_idx]
            feat = det_features[det_idx]
            if row < num_live:
                track = candidate_tracks[row]
                prev_misses = track.misses
                reset_segment = not self._recovery_is_continuous(track, det.box)
                recovered_track_ids.add(track.track_id)
                if kind == 'occlusion_recovery':
                    metrics['occlusion_recoveries'] += 1
                    self._session_occlusion_recoveries += 1
                    self._commit(
                        track,
                        det,
                        timestamp,
                        feat,
                        'appearance_occlusion_recovery',
                        score,
                        status='recovered',
                        is_clean=det_clean[det_idx],
                        reset_kf=(prev_misses >= 3 or prev_misses == 0),
                        reset_segment=reset_segment,
                        extra_attrs={'occluded_misses': int(prev_misses)},
                    )
                else:
                    if score is not None:
                        metrics['appearance_matches'] += 1
                    else:
                        metrics['motion_matches'] += 1
                    self._commit(
                        track,
                        det,
                        timestamp,
                        feat,
                        'appearance_iou' if score is not None else 'motion_iou',
                        score,
                        status='matched',
                        is_clean=det_clean[det_idx],
                        reset_segment=reset_segment,
                    )
            else:
                item = lost_items[row - num_live]
                track = item.track
                self.lost.pop(track.track_id, None)
                self._appearances[track.track_id] = item.appearance
                self.tracks.append(track)
                # Reset discontinuous pre-absence trajectory segment before committing re-entry.
                track.history.clear()
                track.box_history.clear()
                track.segment_start_ts = float(timestamp)
                track.reentry_count += 1
                track.last_reactivated_ts = float(timestamp)
                metrics['reactivations'] += 1
                self._session_reactivations += 1
                self._commit(
                    track,
                    det,
                    timestamp,
                    feat,
                    'appearance_reactivation',
                    score,
                    status='reactivated',
                    is_clean=det_clean[det_idx],
                    reset_kf=True,
                    extra_attrs={'lost_seconds': max(0.0, float(timestamp) - item.lost_at)},
                )
        return recovered_track_ids, unmatched_dets

    def _start(
        self,
        det: ParsedDetection,
        timestamp: float,
        feature: Optional[np.ndarray],
        degraded_reason: Optional[str] = None,
        *,
        is_clean: bool = True,
    ) -> None:
        ineligible_reason = det.payload.pop('_reid_rejected_reason', None)
        live_ids = {item.track_id for item in self.tracks} | set(self.lost)
        track = new_track(
            self._ids.allocate(live_ids=live_ids), det, timestamp, self.history_size
        )
        self.tracks.append(track)
        self._seen_track_ids.add(track.track_id)
        self._kf_state[track.track_id] = self._kf.initiate(xyxy_to_xyah(det.box))
        self._update_feature(track.track_id, feature, is_clean=is_clean)
        if degraded_reason:
            self._annotate(track, 'degraded', 'new', degradation_reason=degraded_reason)
        elif ineligible_reason:
            self._annotate(
                track, 'not_eligible', 'new',
                reid_ineligible_reason=str(ineligible_reason),
            )
        else:
            self._annotate(track, 'new', 'new')

    def update(
        self,
        detections: Optional[Iterable[Dict[str, Any]]] = None,
        timestamp: Optional[float] = None,
        degraded_reason: Optional[str] = None,
        camera_motion: Optional[Any] = None,
    ) -> List[Track]:
        self._frame_index += 1
        ts = resolve_timestamp(timestamp, self._frame_index)
        if degraded_reason:
            self._session_degraded_frames += 1

        metrics: Dict[str, Any] = {
            'active_tracks': 0,
            'confirmed_tracks': 0,
            'occluded_tracks': 0,
            'lost_gallery_size': 0,
            'appearance_matches': 0,
            'motion_matches': 0,
            'low_score_matches': 0,
            'occlusion_recoveries': 0,
            'reactivations': 0,
            'rejected_overlaps': 0,
            'new_tracks': 0,
            'degraded': bool(degraded_reason),
            'degraded_reason': degraded_reason,
        }

        self._expire_lost(ts)
        self._apply_camera_motion(camera_motion)
        step_dt = self._step_estimator.step(ts)
        self._predict(step_dt)

        raw = []
        for detection in detections or []:
            item = dict(detection)
            item.pop('track_id', None)  # this backend owns the identity domain
            raw.append(item)
        parsed = parse_detections(raw, self.label_filter)
        parsed_features = [_feature(det) for det in parsed]

        high_indexes = [idx for idx, det in enumerate(parsed) if det.score >= self.track_high_thresh]
        low_indexes = [
            idx for idx, det in enumerate(parsed)
            if self.track_low_thresh <= det.score < self.track_high_thresh
        ]
        high = [parsed[idx] for idx in high_indexes]
        high_features = [parsed_features[idx] for idx in high_indexes]
        high_peer_ious = _peer_max_ious(high)
        high_clean = [
            self._is_clean_for_feature_update(det, high_peer_ious[i])
            for i, det in enumerate(high)
        ]
        low = [parsed[idx] for idx in low_indexes]

        confirmed_active = [t for t in self.tracks if t.hits >= self.min_hits and t.misses == 0]
        confirmed_occluded = [t for t in self.tracks if t.hits >= self.min_hits and t.misses > 0]
        unconfirmed = [t for t in self.tracks if t.hits < self.min_hits]

        # Stage 1: Confirmed active tracks vs high-score detections.
        unmatched_active_idx, unmatched_high_idx = self._match_active(
            confirmed_active, high, high_features, high_clean, ts, metrics
        )

        # Stage 2: Remaining confirmed active tracks vs low-score detections (motion only).
        remaining_active = [confirmed_active[idx] for idx in unmatched_active_idx]
        unmatched_low_track_idx, _ = self._match_low(remaining_active, low, ts, metrics)
        still_unmatched_active = [remaining_active[idx] for idx in unmatched_low_track_idx]

        # Stage 3: Unconfirmed tracks vs remaining high-score detections.
        rem_high = [high[idx] for idx in unmatched_high_idx]
        rem_high_features = [high_features[idx] for idx in unmatched_high_idx]
        rem_high_clean = [high_clean[idx] for idx in unmatched_high_idx]
        unmatched_unconf_idx, rem_high_idx_after_s3 = self._match_unconfirmed(
            unconfirmed, rem_high, rem_high_features, rem_high_clean, ts, metrics
        )
        for idx in unmatched_unconf_idx:
            track = unconfirmed[idx]
            mark_missed(track)
            if track.misses >= 2:
                if track in self.tracks:
                    self.tracks.remove(track)
                self._kf_state.pop(track.track_id, None)
                self._appearances.pop(track.track_id, None)

        # Stage 4: Unified occlusion recovery (confirmed_occluded + unmatched active) & lost reactivation.
        s4_dets = [rem_high[idx] for idx in rem_high_idx_after_s3]
        s4_features = [rem_high_features[idx] for idx in rem_high_idx_after_s3]
        s4_clean = [rem_high_clean[idx] for idx in rem_high_idx_after_s3]
        s4_candidates = list(confirmed_occluded) + list(still_unmatched_active)
        recovered_ids, remaining_s4_det_idx = self._reassociate(
            s4_candidates, s4_dets, s4_features, s4_clean, ts, metrics
        )

        # Stage 5: Age unmatched confirmed tracks, promote expired tracks to lost, spawn new tracks.
        for track in s4_candidates:
            if track.track_id in recovered_ids:
                continue
            mark_missed(track)
            if track.misses >= self.max_misses:
                if track in self.tracks:
                    self.tracks.remove(track)
                self._kf_state.pop(track.track_id, None)
                appearance = self._appearances.get(track.track_id)
                if appearance is not None and self.reid_memory_seconds > 0:
                    self.lost[track.track_id] = LostTrack(track, appearance, ts)
                else:
                    self._appearances.pop(track.track_id, None)

        for idx in remaining_s4_det_idx:
            if s4_dets[idx].score >= self.new_track_thresh:
                self._start(
                    s4_dets[idx],
                    ts,
                    s4_features[idx],
                    degraded_reason,
                    is_clean=s4_clean[idx],
                )
                metrics['new_tracks'] += 1

        if degraded_reason:
            for track in self.tracks:
                if track.misses == 0:
                    self._annotate(
                        track, 'degraded',
                        (track.payload.get('attributes') or {}).get('association_method', 'motion_iou'),
                        degradation_reason=degraded_reason,
                    )

        if len(self.tracks) > self.max_tracks:
            keep = sorted(self.tracks, key=lambda item: (item.misses, -item.last_seen_ts))[:self.max_tracks]
            keep_ids = {item.track_id for item in keep}
            for track in self.tracks:
                if track.track_id not in keep_ids:
                    self._kf_state.pop(track.track_id, None)
                    self._appearances.pop(track.track_id, None)
            self.tracks = keep

        visible = confirmed_tracks(self.tracks, self.min_hits)
        metrics['active_tracks'] = len(self.tracks)
        metrics['confirmed_tracks'] = len(visible)
        metrics['occluded_tracks'] = sum(
            1 for item in self.tracks if item.hits >= self.min_hits and item.misses > 0
        )
        metrics['lost_gallery_size'] = len(self.lost)
        metrics['session_frames'] = self._frame_index
        metrics['session_degraded_frames'] = self._session_degraded_frames
        metrics['session_reactivations'] = self._session_reactivations
        metrics['session_occlusion_recoveries'] = self._session_occlusion_recoveries
        metrics['session_unique_tracks'] = len(self._seen_track_ids)
        self._last_metrics = metrics
        return visible

    def handle_scene_cut(self, timestamp: float) -> None:
        """Discard motion state while preserving appearance identities."""
        ts = float(timestamp)
        for track in list(self.tracks):
            appearance = self._appearances.get(track.track_id)
            if appearance is not None and self.reid_memory_seconds > 0:
                self.lost[track.track_id] = LostTrack(track, appearance, ts)
        self.tracks = []
        self._kf_state = {}
        self._step_estimator.reset()
