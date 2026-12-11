"""Cross-workflow intra-day people-flow deduplication using multi-prototype ReID clustering."""

from __future__ import annotations

from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time as dt_time
import math
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import uuid

import cv2
import numpy as np
import peewee as pw

from app import logger
from app.core.people_counting import (
    HOUR_SECONDS,
    REPORT_TIMEZONE,
    bucket_start_for,
    parse_crossing_bbox,
    resolve_crossing_crop_path,
)
from app.core.people_flow_dedup_config import (
    PeopleFlowDedupConfig,
    get_people_flow_dedup_config,
    publish_dedup_recompute_signal,
    publish_people_flow_dedup_status,
    read_dedup_recompute_signal,
)
from app.core.reid_defaults import DEFAULT_REID_CONTRACT_ID
from app.core.reid_inference import (
    LocalReIdBackend,
    ReIdInferenceError,
    SharedReIdBackend,
    select_reid_artifact,
)


DEDUP_STATUS_PENDING = "pending"
DEDUP_STATUS_MATCHED = "matched"
DEDUP_STATUS_SKIPPED_LOW_QUALITY = "skipped_low_quality"
DEDUP_STATUS_FAILED = "failed"

PREFERRED_DEDUP_CONTRACT_IDS = (
    "builtin-osnet-ain-x1.0-msmt17-v1",
    DEFAULT_REID_CONTRACT_ID,
)

MAX_PROTOTYPES_PER_VISITOR = 4
EMA_ALPHA = 0.85
PROTOTYPE_DIVERSITY_MAX_SIM = 0.90
PROTOTYPE_UPDATE_MARGIN = 0.05
AMBIGUITY_TOP2_MARGIN = 0.03
MIN_PROTOTYPE_UPDATE_HEIGHT = 64
MIN_CROP_WIDTH = 20
MIN_ASPECT_RATIO = 0.8
MAX_ASPECT_RATIO = 5.5
MIN_LAPLACIAN_SHARPNESS = 20.0
MAX_CACHED_DAYS = 2


def day_key_and_start(timestamp: float) -> Tuple[str, int]:
    """Return (YYYY-MM-DD, midnight_unix_ts) in REPORT_TIMEZONE (UTC+8)."""
    dt = datetime.fromtimestamp(float(timestamp), REPORT_TIMEZONE)
    day_key = dt.strftime("%Y-%m-%d")
    day_start = int(datetime.combine(dt.date(), dt_time.min, REPORT_TIMEZONE).timestamp())
    return day_key, day_start


def encode_embedding_fp16(vector: Sequence[float] | np.ndarray) -> Optional[bytes]:
    """L2-normalize a vector and serialize it as compact little-endian float16 bytes."""
    if vector is None:
        return None
    arr = np.asarray(vector, dtype=np.float32).reshape(-1)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if not math.isfinite(norm) or norm <= 1e-12:
        return None
    normalized = arr / norm
    return np.ascontiguousarray(normalized, dtype="<f2").tobytes()


def decode_embedding_fp16(blob: Any, expected_dim: Optional[int] = None) -> Optional[np.ndarray]:
    """Decode little-endian float16 bytes back into an L2-normalized float32 vector."""
    if blob is None:
        return None
    if isinstance(blob, memoryview):
        raw = blob.tobytes()
    elif isinstance(blob, (bytes, bytearray)):
        raw = bytes(blob)
    else:
        return None
    if not raw or (len(raw) % 2) != 0:
        return None
    arr = np.frombuffer(raw, dtype="<f2").astype(np.float32)
    if expected_dim is not None and arr.size != int(expected_dim):
        return None
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if not math.isfinite(norm) or norm <= 1e-12:
        return None
    return arr / norm


def _aspect_ratio_ok(width: float, height: float) -> bool:
    if width <= 0.0 or height <= 0.0:
        return False
    ratio = height / width
    return MIN_ASPECT_RATIO <= ratio <= MAX_ASPECT_RATIO


def _crop_sharpness(crop_bgr: np.ndarray) -> float:
    if crop_bgr is None or crop_bgr.size == 0:
        return 0.0
    if crop_bgr.ndim == 3 and crop_bgr.shape[2] >= 3:
        gray = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2GRAY)
    else:
        gray = crop_bgr
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def evaluate_crop_quality(
    image_bgr: np.ndarray,
    pixel_box: Sequence[float],
    *,
    min_crop_height: int = 48,
    min_sharpness: float = MIN_LAPLACIAN_SHARPNESS,
) -> Tuple[bool, Optional[str], int]:
    """Check crop pixel geometry and blurriness before ReID inference."""
    if image_bgr is None or image_bgr.ndim < 2 or image_bgr.size == 0:
        return False, "missing_image", 0
    img_h, img_w = int(image_bgr.shape[0]), int(image_bgr.shape[1])
    x1 = max(0, min(img_w, int(round(float(pixel_box[0])))))
    y1 = max(0, min(img_h, int(round(float(pixel_box[1])))))
    x2 = max(0, min(img_w, int(round(float(pixel_box[2])))))
    y2 = max(0, min(img_h, int(round(float(pixel_box[3])))))
    box_w = x2 - x1
    box_h = y2 - y1
    if box_h < int(min_crop_height) or box_w < MIN_CROP_WIDTH:
        return False, "crop_too_small", box_h
    if not _aspect_ratio_ok(float(box_w), float(box_h)):
        return False, "invalid_aspect_ratio", box_h
    crop = image_bgr[y1:y2, x1:x2]
    if crop.size == 0:
        return False, "empty_crop", box_h
    if min_sharpness > 0.0 and _crop_sharpness(crop) < float(min_sharpness):
        return False, "too_blurry", box_h
    return True, None, box_h


def resolve_dedup_bundle(
    config: Optional[PeopleFlowDedupConfig] = None,
    *,
    capabilities: Optional[Dict[str, Any]] = None,
):
    """Resolve the single ReID model bundle & runtime used for global people-flow deduplication."""
    from app.core.database_models import ReIdModelBundle

    cfg = config or get_people_flow_dedup_config()
    database = ReIdModelBundle._meta.database
    if not database.table_exists(ReIdModelBundle._meta.table_name):
        raise ReIdInferenceError("ReID 模型表尚未初始化")

    if cfg.model_bundle_id is not None:
        bundle = ReIdModelBundle.get_or_none(ReIdModelBundle.id == cfg.model_bundle_id)
        if bundle is None:
            raise ReIdInferenceError(f"指定的去重 ReID 模型包不存在 (id={cfg.model_bundle_id})")
        if not bundle.enabled:
            raise ReIdInferenceError(f"指定的去重 ReID 模型包已禁用 ({bundle.name})")
        runtime_name, artifact, caps = select_reid_artifact(
            bundle,
            cfg.reid_backend,
            capabilities=capabilities,
            require_validated=False,
        )
        return bundle, runtime_name, artifact, caps

    enabled_bundles = list(
        ReIdModelBundle.select()
        .where(ReIdModelBundle.enabled == True)
        .order_by(ReIdModelBundle.id.asc())
    )
    if not enabled_bundles:
        raise ReIdInferenceError("尚未安装可用的 ReID 模型包，请前往 ReID 模型管理页面安装")

    priority_index = {contract_id: idx for idx, contract_id in enumerate(PREFERRED_DEDUP_CONTRACT_IDS)}
    ordered = sorted(
        enabled_bundles,
        key=lambda item: (priority_index.get(item.contract_id, len(priority_index)), item.id),
    )

    last_error: Optional[Exception] = None
    # Prefer validated artifacts first, then fall back to unvalidated-but-compatible artifacts.
    for require_validated in (True, False):
        for bundle in ordered:
            try:
                runtime_name, artifact, caps = select_reid_artifact(
                    bundle,
                    cfg.reid_backend,
                    capabilities=capabilities,
                    require_validated=require_validated,
                )
                return bundle, runtime_name, artifact, caps
            except ReIdInferenceError as exc:
                last_error = exc
                continue
    raise ReIdInferenceError(str(last_error) if last_error else "没有适配当前硬件的 ReID 模型制品")


@dataclass
class VisitorEntry:
    visitor_id: str
    visitor_seq: int
    ema: np.ndarray
    prototype_slots: Dict[int, np.ndarray] = field(default_factory=dict)  # slot_index 1..K -> vec
    seen_source_ids: Set[int] = field(default_factory=set)
    first_seen_at: float = 0.0
    last_seen_at: float = 0.0
    first_workflow_id: int = 0
    first_source_id: int = 0
    last_source_id: int = 0
    first_event_id: Optional[str] = None
    crossing_count: int = 0
    in_count: int = 0
    out_count: int = 0


@dataclass
class DedupDecision:
    visitor_id: str
    visitor_seq: int
    similarity: float
    is_new_visitor: bool
    matched_via_track: bool
    updated_slots: Dict[int, np.ndarray] = field(default_factory=dict)  # slot_index -> L2 vec


class DailyVisitorIndex:
    """Day-scoped in-memory FP32 multi-prototype gallery for exact cosine matching."""

    def __init__(self, day_key: str, day_start: int, model_contract: str, dimension: int = 512) -> None:
        self.day_key = day_key
        self.day_start = int(day_start)
        self.model_contract = str(model_contract)
        self.dimension = max(1, int(dimension))

        self._visitors: Dict[str, VisitorEntry] = {}
        self._visitor_indices: Dict[str, int] = {}
        self._index_to_visitor_id: List[str] = []
        self._next_seq: int = 1
        self._track_to_visitor: Dict[Tuple[int, str, int], str] = {}

        # Contiguous prototype matrix for fast BLAS dot-product search
        self._capacity = 64
        self._size = 0
        self._matrix = np.zeros((self._capacity, self.dimension), dtype=np.float32)
        self._row_visitor_idx = np.zeros((self._capacity,), dtype=np.int32)
        self._row_is_ema = np.zeros((self._capacity,), dtype=np.bool_)
        self._slot_to_row: Dict[Tuple[str, int], int] = {}

    @property
    def visitor_count(self) -> int:
        return len(self._visitors)

    def get_visitor(self, visitor_id: str) -> Optional[VisitorEntry]:
        return self._visitors.get(visitor_id)

    def bind_track(self, workflow_id: int, tracking_session_id: str, track_id: int, visitor_id: str) -> None:
        if tracking_session_id and track_id is not None:
            self._track_to_visitor[(int(workflow_id), str(tracking_session_id), int(track_id))] = visitor_id

    def lookup_track(self, workflow_id: int, tracking_session_id: str, track_id: int) -> Optional[str]:
        if not tracking_session_id or track_id is None:
            return None
        return self._track_to_visitor.get((int(workflow_id), str(tracking_session_id), int(track_id)))

    def _ensure_capacity(self, needed: int) -> None:
        if needed <= self._capacity:
            return
        new_cap = self._capacity
        while new_cap < needed:
            new_cap *= 2
        new_mat = np.zeros((new_cap, self.dimension), dtype=np.float32)
        new_mat[:self._size] = self._matrix[:self._size]
        new_vidx = np.zeros((new_cap,), dtype=np.int32)
        new_vidx[:self._size] = self._row_visitor_idx[:self._size]
        new_ema = np.zeros((new_cap,), dtype=np.bool_)
        new_ema[:self._size] = self._row_is_ema[:self._size]
        self._matrix = new_mat
        self._row_visitor_idx = new_vidx
        self._row_is_ema = new_ema
        self._capacity = new_cap

    def _upsert_matrix_row(self, visitor_id: str, slot_index: int, vector: np.ndarray) -> None:
        if vector.size != self.dimension:
            if self._size == 0 and len(self._visitors) <= 1:
                self.dimension = int(vector.size)
                self._matrix = np.zeros((self._capacity, self.dimension), dtype=np.float32)
            else:
                return
        key = (visitor_id, int(slot_index))
        existing_row = self._slot_to_row.get(key)
        if existing_row is not None:
            self._matrix[existing_row] = vector
            return
        self._ensure_capacity(self._size + 1)
        row = self._size
        self._size += 1
        self._matrix[row] = vector
        self._row_visitor_idx[row] = self._visitor_indices[visitor_id]
        self._row_is_ema[row] = (int(slot_index) == 0)
        self._slot_to_row[key] = row

    def _register_visitor(self, entry: VisitorEntry) -> None:
        vidx = len(self._index_to_visitor_id)
        self._index_to_visitor_id.append(entry.visitor_id)
        self._visitor_indices[entry.visitor_id] = vidx
        self._visitors[entry.visitor_id] = entry
        self._next_seq = max(self._next_seq, entry.visitor_seq + 1)
        self._upsert_matrix_row(entry.visitor_id, 0, entry.ema)
        for slot_idx, proto in sorted(entry.prototype_slots.items()):
            self._upsert_matrix_row(entry.visitor_id, slot_idx, proto)

    def _record_event_stats(
        self,
        entry: VisitorEntry,
        *,
        source_id: int,
        occurred_at: float,
        direction: str,
    ) -> None:
        entry.seen_source_ids.add(int(source_id))
        if occurred_at >= entry.last_seen_at:
            entry.last_seen_at = float(occurred_at)
            entry.last_source_id = int(source_id)
        if entry.first_seen_at <= 0.0 or occurred_at < entry.first_seen_at:
            entry.first_seen_at = float(occurred_at)
        entry.crossing_count += 1
        if direction == "in":
            entry.in_count += 1
        elif direction == "out":
            entry.out_count += 1

    def load_from_db(self) -> None:
        """Hydrate day's visitors, prototypes, and track bindings from the database."""
        from app.core.database_models import (
            PeopleCrossingEvent as Event,
            PeopleFlowVisitor as Visitor,
            PeopleFlowVisitorEmbedding as Embedding,
        )

        database = Visitor._meta.database
        if not database.table_exists(Visitor._meta.table_name):
            return

        visitors_by_id: Dict[str, Any] = {}
        max_seq = 0
        for row in (
            Visitor.select()
            .where(Visitor.day_start == self.day_start)
            .order_by(Visitor.visitor_seq.asc())
        ):
            max_seq = max(max_seq, int(row.visitor_seq))
            if row.model_contract == self.model_contract:
                visitors_by_id[row.visitor_id] = row
        self._next_seq = max(self._next_seq, max_seq + 1)

        if not visitors_by_id:
            return

        slots_by_visitor: Dict[str, Dict[int, np.ndarray]] = defaultdict(dict)
        sources_by_visitor: Dict[str, Set[int]] = defaultdict(set)
        if database.table_exists(Embedding._meta.table_name):
            for emb_row in Embedding.select().where(
                (Embedding.day_start == self.day_start)
                & (Embedding.model_contract == self.model_contract)
            ):
                vid = emb_row.visitor_id
                if vid not in visitors_by_id:
                    continue
                vec = decode_embedding_fp16(emb_row.embedding_fp16)
                if vec is None:
                    continue
                slots_by_visitor[vid][int(emb_row.slot_index)] = vec
                if emb_row.source_id is not None:
                    sources_by_visitor[vid].add(int(emb_row.source_id))

        for vid, row in visitors_by_id.items():
            slots = slots_by_visitor.get(vid)
            if not slots:
                continue
            ema = slots.get(0)
            if ema is None:
                first_slot = sorted(slots.keys())[0]
                ema = slots[first_slot]
            prototypes = {k: v for k, v in slots.items() if 1 <= k <= MAX_PROTOTYPES_PER_VISITOR}
            seen_sources = set(sources_by_visitor.get(vid, ()))
            seen_sources.add(int(row.first_source_id))
            seen_sources.add(int(row.last_source_id))
            entry = VisitorEntry(
                visitor_id=vid,
                visitor_seq=int(row.visitor_seq),
                ema=ema,
                prototype_slots=prototypes,
                seen_source_ids=seen_sources,
                first_seen_at=float(row.first_seen_at),
                last_seen_at=float(row.last_seen_at),
                first_workflow_id=int(row.first_workflow_id),
                first_source_id=int(row.first_source_id),
                last_source_id=int(row.last_source_id),
                first_event_id=row.first_event_id,
                crossing_count=int(row.crossing_count or 0),
                in_count=int(row.in_count or 0),
                out_count=int(row.out_count or 0),
            )
            self._register_visitor(entry)

        if database.table_exists(Event._meta.table_name):
            day_end = self.day_start + 24 * HOUR_SECONDS
            for ev in (
                Event.select(
                    Event.workflow_id,
                    Event.source_id,
                    Event.tracking_session_id,
                    Event.track_id,
                    Event.visitor_id,
                )
                .where(
                    (Event.occurred_at >= self.day_start)
                    & (Event.occurred_at < day_end)
                    & (Event.visitor_id.is_null(False))
                )
                .dicts()
                .iterator()
            ):
                vid = ev["visitor_id"]
                if vid in self._visitors:
                    self._visitors[vid].seen_source_ids.add(int(ev["source_id"]))
                    self.bind_track(
                        ev["workflow"],
                        ev["tracking_session_id"],
                        ev["track_id"],
                        vid,
                    )

    def _compute_candidate_scores(
        self,
        query: np.ndarray,
        min_score: float = 0.2,
    ) -> List[Tuple[str, float, float, float]]:
        """Return [(visitor_id, combined_score, max_proto_sim, ema_sim), ...] sorted descending."""
        if self._size == 0 or not self._visitors:
            return []
        if query.size != self.dimension:
            return []
        sims = np.clip(self._matrix[:self._size] @ query, -1.0, 1.0)
        num_visitors = len(self._index_to_visitor_id)
        ema_scores = np.full(num_visitors, -2.0, dtype=np.float32)
        proto_scores = np.full(num_visitors, -2.0, dtype=np.float32)

        vidxs = self._row_visitor_idx[:self._size]
        is_ema = self._row_is_ema[:self._size]
        ema_mask = is_ema
        if np.any(ema_mask):
            ema_scores[vidxs[ema_mask]] = sims[ema_mask]
        proto_mask = ~is_ema
        if np.any(proto_mask):
            np.maximum.at(proto_scores, vidxs[proto_mask], sims[proto_mask])

        # Fall back to EMA if a visitor has no separate prototype rows.
        proto_effective = np.where(proto_scores > -1.5, proto_scores, ema_scores)
        ema_effective = np.where(ema_scores > -1.5, ema_scores, proto_effective)
        combined = np.clip(0.65 * proto_effective + 0.35 * ema_effective, -1.0, 1.0)

        # Pre-filter candidates above floor BEFORE sorting so we never sort 10k+ non-matches.
        cand_indices = np.flatnonzero(combined >= float(min_score))
        if cand_indices.size == 0:
            return []
        if cand_indices.size > 1:
            cand_indices = cand_indices[np.argsort(combined[cand_indices])[::-1]]

        return [
            (
                self._index_to_visitor_id[idx],
                float(combined[idx]),
                float(proto_effective[idx]),
                float(ema_effective[idx]),
            )
            for idx in cand_indices.tolist()
        ]

    def assign(
        self,
        *,
        event_id: str,
        workflow_id: int,
        source_id: int,
        tracking_session_id: str,
        track_id: int,
        direction: str,
        occurred_at: float,
        embedding: Optional[np.ndarray],
        crop_height: int,
        from_track_ema: bool,
        config: PeopleFlowDedupConfig,
    ) -> Optional[DedupDecision]:
        """Assign an event to an existing visitor or mint a new visitor."""
        # Stage 1: Same-track fast path
        bound_vid = self.lookup_track(workflow_id, tracking_session_id, track_id)
        if bound_vid is not None and bound_vid in self._visitors:
            entry = self._visitors[bound_vid]
            self._record_event_stats(
                entry,
                source_id=source_id,
                occurred_at=occurred_at,
                direction=direction,
            )
            return DedupDecision(
                visitor_id=entry.visitor_id,
                visitor_seq=entry.visitor_seq,
                similarity=1.0,
                is_new_visitor=False,
                matched_via_track=True,
            )

        if embedding is None:
            return None

        query = np.asarray(embedding, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(query))
        if not math.isfinite(norm) or norm <= 1e-12:
            return None
        query = query / norm

        # Stage 3 & 4: Multi-prototype exact cosine search with camera-aware thresholds
        min_thresh = min(float(config.same_camera_threshold), float(config.cross_camera_threshold))
        candidates = self._compute_candidate_scores(query, min_score=min_thresh)
        passing: List[Tuple[VisitorEntry, float, float, float]] = []
        for vid, score, max_proto, _ema_sim in candidates:
            entry = self._visitors[vid]
            is_same_cam = int(source_id) in entry.seen_source_ids
            threshold = (
                config.same_camera_threshold
                if is_same_cam
                else config.cross_camera_threshold
            )
            if score < threshold:
                continue
            # Cross-camera temporal plausibility guard
            if (
                int(source_id) != entry.last_source_id
                and config.min_cross_camera_seconds > 0.0
                and abs(float(occurred_at) - entry.last_seen_at) < config.min_cross_camera_seconds
            ):
                continue
            passing.append((entry, score, max_proto, threshold))

        if passing:
            passing.sort(key=lambda item: item[1], reverse=True)
            best_entry, best_score, best_max_proto, applied_threshold = passing[0]
            top2_score = passing[1][1] if len(passing) > 1 else -1.0
            ambiguous = (len(passing) > 1) and ((best_score - top2_score) < AMBIGUITY_TOP2_MARGIN)

            updated_slots: Dict[int, np.ndarray] = {}
            high_quality = from_track_ema or int(crop_height) >= MIN_PROTOTYPE_UPDATE_HEIGHT
            if (
                high_quality
                and not ambiguous
                and best_score >= (applied_threshold + PROTOTYPE_UPDATE_MARGIN)
            ):
                new_ema = EMA_ALPHA * best_entry.ema + (1.0 - EMA_ALPHA) * query
                ema_norm = float(np.linalg.norm(new_ema))
                if math.isfinite(ema_norm) and ema_norm > 1e-12:
                    new_ema = new_ema / ema_norm
                    best_entry.ema = new_ema
                    self._upsert_matrix_row(best_entry.visitor_id, 0, new_ema)
                    updated_slots[0] = new_ema

                if (
                    len(best_entry.prototype_slots) < MAX_PROTOTYPES_PER_VISITOR
                    and best_max_proto < PROTOTYPE_DIVERSITY_MAX_SIM
                ):
                    next_slot = next(
                        slot
                        for slot in range(1, MAX_PROTOTYPES_PER_VISITOR + 2)
                        if slot not in best_entry.prototype_slots
                    )
                    best_entry.prototype_slots[next_slot] = query
                    self._upsert_matrix_row(best_entry.visitor_id, next_slot, query)
                    updated_slots[next_slot] = query

            self._record_event_stats(
                best_entry,
                source_id=source_id,
                occurred_at=occurred_at,
                direction=direction,
            )
            self.bind_track(workflow_id, tracking_session_id, track_id, best_entry.visitor_id)
            return DedupDecision(
                visitor_id=best_entry.visitor_id,
                visitor_seq=best_entry.visitor_seq,
                similarity=round(best_score, 4),
                is_new_visitor=False,
                matched_via_track=False,
                updated_slots=updated_slots,
            )

        # No match: mint a new daily visitor
        visitor_seq = self._next_seq
        self._next_seq += 1
        visitor_id = f"{self.day_key.replace('-', '')}_{uuid.uuid4().hex[:16]}"
        entry = VisitorEntry(
            visitor_id=visitor_id,
            visitor_seq=visitor_seq,
            ema=query.copy(),
            prototype_slots={1: query.copy()},
            seen_source_ids={int(source_id)},
            first_seen_at=float(occurred_at),
            last_seen_at=float(occurred_at),
            first_workflow_id=int(workflow_id),
            first_source_id=int(source_id),
            last_source_id=int(source_id),
            first_event_id=event_id,
            crossing_count=1,
            in_count=1 if direction == "in" else 0,
            out_count=1 if direction == "out" else 0,
        )
        self._register_visitor(entry)
        self.bind_track(workflow_id, tracking_session_id, track_id, visitor_id)
        return DedupDecision(
            visitor_id=visitor_id,
            visitor_seq=visitor_seq,
            similarity=1.0,
            is_new_visitor=True,
            matched_via_track=False,
            updated_slots={0: entry.ema, 1: entry.prototype_slots[1]},
        )


def recompute_dedup_for_date(
    selected_date: date,
    *,
    requested_by: str = "admin",
) -> int:
    """Clear a calendar day's dedup assignments and re-queue all crossing events chronologically."""
    from app.core.database_models import (
        PeopleCrossingEvent as Event,
        PeopleFlowVisitor as Visitor,
        PeopleFlowVisitorEmbedding as Embedding,
        PeopleFlowVisitorWorkflowDaily as VisitorDaily,
    )

    day_key = selected_date.isoformat()
    day_start = int(datetime.combine(selected_date, dt_time.min, REPORT_TIMEZONE).timestamp())
    day_end = day_start + 24 * HOUR_SECONDS

    database = Event._meta.database
    queued = 0
    with database.atomic():
        if database.table_exists(Embedding._meta.table_name):
            Embedding.delete().where(Embedding.day_start == day_start).execute()
        if database.table_exists(VisitorDaily._meta.table_name):
            VisitorDaily.delete().where(VisitorDaily.day_start == day_start).execute()
        if database.table_exists(Visitor._meta.table_name):
            Visitor.delete().where(Visitor.day_start == day_start).execute()
        if database.table_exists(Event._meta.table_name):
            queued = int(
                Event.update(
                    visitor_id=None,
                    dedup_status=DEDUP_STATUS_PENDING,
                    dedup_similarity=None,
                    dedup_model_contract=None,
                )
                .where((Event.occurred_at >= day_start) & (Event.occurred_at < day_end))
                .execute()
            )
    publish_dedup_recompute_signal(day_key, requested_by=requested_by)
    return queued


class PeopleFlowDedupWorker:
    """Single-writer daemon thread hosted in Orchestrator for cross-workflow ReID deduplication."""

    def __init__(
        self,
        *,
        shared_inference_enabled: bool = False,
        rknn_shared_enabled: bool = False,
        batch_size: int = 32,
        poll_interval: float = 0.5,
        status_publish_interval: float = 5.0,
        crop_base_dir: Optional[str] = None,
        backend_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._shared_inference_enabled = bool(shared_inference_enabled)
        self._rknn_shared_enabled = bool(rknn_shared_enabled)
        self._runtime_generation = 0
        self._batch_size = max(1, int(batch_size))
        self._poll_interval = max(0.05, float(poll_interval))
        self._status_publish_interval = max(0.5, float(status_publish_interval))
        self._crop_base_dir = crop_base_dir
        self._backend_factory = backend_factory

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._backend: Any = None
        self._active_bundle_id: Optional[int] = None
        self._active_bundle_name: Optional[str] = None
        self._active_contract: Optional[str] = None
        self._active_backend_name: Optional[str] = None
        self._active_dimension: int = 512
        self._backend_signature: Optional[Tuple[Any, ...]] = None
        self._backend_retry_at: float = 0.0
        self._last_error: Optional[str] = None
        self._last_recompute_ts: float = 0.0
        self._recomputing_date: Optional[str] = None
        self._last_status_publish_at: float = 0.0

        # Ordered LRU cache: (day_key, model_contract) -> DailyVisitorIndex
        self._day_indices: OrderedDict[Tuple[str, str], DailyVisitorIndex] = OrderedDict()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="people-flow-dedup-worker",
                daemon=True,
            )
            self._thread.start()
            logger.info("客流去重工作线程 PeopleFlowDedupWorker 已启动")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.1, float(timeout)))
        self._release_backend()
        logger.info("客流去重工作线程 PeopleFlowDedupWorker 已停止")

    def notify_inference_runtime_changed(self, effective_config: Any) -> None:
        shared_enabled = bool(getattr(effective_config, "shared_inference_enabled", False))
        rknn_shared_enabled = bool(getattr(effective_config, "rknn_shared_enabled", False))
        with self._lock:
            self._shared_inference_enabled = shared_enabled
            self._rknn_shared_enabled = rknn_shared_enabled
            self._runtime_generation += 1
            self._backend_signature = None
            self._backend_retry_at = 0.0
            logger.info(
                "客流去重工作线程同步推理配置: shared_inference_enabled=%s, rknn_shared_enabled=%s",
                shared_enabled,
                rknn_shared_enabled,
            )

    def evict_day_cache(self, day_key: Optional[str] = None) -> None:
        with self._lock:
            if day_key is None:
                self._day_indices.clear()
            else:
                for key in list(self._day_indices.keys()):
                    if key[0] == day_key:
                        self._day_indices.pop(key, None)

    def _release_backend(self) -> None:
        backend = None
        with self._lock:
            backend = self._backend
            self._backend = None
            self._backend_signature = None
        if backend is not None:
            try:
                backend.cleanup()
            except Exception as exc:
                logger.debug("释放客流去重 ReID 后端失败: %s", exc)

    def _ensure_backend(self, config: PeopleFlowDedupConfig) -> bool:
        try:
            bundle, runtime_name, artifact, _caps = resolve_dedup_bundle(config)
        except ReIdInferenceError as exc:
            self._last_error = str(exc)
            self._active_bundle_id = None
            self._active_bundle_name = None
            self._active_contract = None
            self._active_backend_name = None
            self._release_backend()
            return False

        with self._lock:
            shared = (
                self._rknn_shared_enabled
                if runtime_name == "rknn"
                else self._shared_inference_enabled
            )
            signature = (
                bundle.id,
                bundle.contract_id,
                artifact.id,
                runtime_name,
                shared,
                self._runtime_generation,
                int(config.min_crop_height),
            )
            if self._backend is not None and self._backend_signature == signature:
                self._last_error = None
                return True

        self._release_backend()
        backend_config = {
            "reid_min_box_height": int(config.min_crop_height),
            "reid_crop_expansion": 0.05,
        }
        try:
            if self._backend_factory is not None:
                backend = self._backend_factory(
                    bundle,
                    runtime_name,
                    backend_config,
                    shared_inference_enabled=shared,
                )
            elif shared:
                backend = SharedReIdBackend(bundle, runtime_name, backend_config, require_validated=False)
            else:
                backend = LocalReIdBackend(bundle, runtime_name, backend_config, require_validated=False)
        except Exception as exc:
            self._last_error = f"初始化去重 ReID 推理后端失败: {exc}"
            self._backend_retry_at = time.monotonic() + 5.0
            logger.warning("%s", self._last_error)
            return False

        with self._lock:
            self._backend = backend
            self._backend_signature = signature
            self._active_bundle_id = int(bundle.id)
            self._active_bundle_name = str(bundle.name)
            self._active_contract = str(bundle.contract_id)
            self._active_backend_name = str(runtime_name)
            self._active_dimension = int(bundle.embedding_dimension or 512)
            self._last_error = None
        return True

    def _get_day_index(self, day_key: str, day_start: int, model_contract: str) -> DailyVisitorIndex:
        cache_key = (day_key, model_contract)
        with self._lock:
            existing = self._day_indices.get(cache_key)
            if existing is not None:
                self._day_indices.move_to_end(cache_key)
                return existing

        index = DailyVisitorIndex(
            day_key=day_key,
            day_start=day_start,
            model_contract=model_contract,
            dimension=self._active_dimension,
        )
        index.load_from_db()

        with self._lock:
            self._day_indices[cache_key] = index
            self._day_indices.move_to_end(cache_key)
            while len(self._day_indices) > MAX_CACHED_DAYS:
                self._day_indices.popitem(last=False)
        return index

    def _check_recompute_signal(self) -> None:
        signal_data = read_dedup_recompute_signal()
        if not signal_data:
            return
        requested_at = float(signal_data.get("requested_at") or 0.0)
        day_key = str(signal_data.get("day_key") or "").strip()
        if requested_at > self._last_recompute_ts and day_key:
            self._last_recompute_ts = requested_at
            self._recomputing_date = day_key
            self.evict_day_cache(day_key)
            logger.info("客流去重工作线程收到重算信号: date=%s", day_key)

    def _extract_embeddings_for_events(
        self,
        events: List[dict],
        config: PeopleFlowDedupConfig,
    ) -> Tuple[Dict[str, Tuple[np.ndarray, int]], Dict[str, str]]:
        """Batch-extract embeddings from archived full frames or crops for events lacking a fast-path vector."""
        extracted: Dict[str, Tuple[np.ndarray, int]] = {}
        rejected: Dict[str, str] = {}

        # Group events sharing the same frame_path so each JPEG is decoded once.
        by_frame: Dict[str, List[dict]] = defaultdict(list)
        standalone_crops: List[dict] = []
        for ev in events:
            if ev.get("frame_path") and ev.get("crop_bbox"):
                by_frame[str(ev["frame_path"])].append(ev)
            elif ev.get("crop_path"):
                standalone_crops.append(ev)
            else:
                rejected[ev["event_id"]] = "missing_media"

        for frame_rel, frame_events in by_frame.items():
            path = resolve_crossing_crop_path(frame_rel, base_dir=self._crop_base_dir)
            if path is None or not path.is_file():
                for ev in frame_events:
                    rejected[ev["event_id"]] = "missing_frame_file"
                continue
            frame_bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if frame_bgr is None or frame_bgr.size == 0:
                for ev in frame_events:
                    rejected[ev["event_id"]] = "unreadable_frame"
                continue
            frame_h, frame_w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])

            valid_events: List[dict] = []
            valid_boxes: List[List[float]] = []
            valid_heights: List[int] = []
            for ev in frame_events:
                norm_box = parse_crossing_bbox(ev.get("crop_bbox"))
                if norm_box is None:
                    rejected[ev["event_id"]] = "invalid_bbox"
                    continue
                pixel_box = [
                    norm_box[0] * frame_w,
                    norm_box[1] * frame_h,
                    norm_box[2] * frame_w,
                    norm_box[3] * frame_h,
                ]
                ok, reason, box_h = evaluate_crop_quality(
                    frame_bgr,
                    pixel_box,
                    min_crop_height=config.min_crop_height,
                )
                if not ok:
                    rejected[ev["event_id"]] = reason or "low_quality"
                    continue
                valid_events.append(ev)
                valid_boxes.append(pixel_box)
                valid_heights.append(box_h)

            if not valid_events:
                continue

            frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            result = self._backend.infer(frame_rgb, valid_boxes)
            if not isinstance(result, dict) or not result.get("ok", True):
                err = (result or {}).get("error") if isinstance(result, dict) else "reid_infer_failed"
                raise ReIdInferenceError(str(err or "ReID 推理失败"))

            details_by_idx = {
                int(item["index"]): item.get("embedding")
                for item in (result.get("details") or [])
                if isinstance(item, dict) and "index" in item
            }
            for idx, ev in enumerate(valid_events):
                raw_vec = details_by_idx.get(idx)
                if raw_vec is None:
                    rejected[ev["event_id"]] = "reid_rejected"
                    continue
                vec = np.asarray(raw_vec, dtype=np.float32).reshape(-1)
                norm = float(np.linalg.norm(vec))
                if not math.isfinite(norm) or norm <= 1e-12:
                    rejected[ev["event_id"]] = "invalid_embedding"
                    continue
                extracted[ev["event_id"]] = (vec / norm, valid_heights[idx])

        for ev in standalone_crops:
            path = resolve_crossing_crop_path(str(ev["crop_path"]), base_dir=self._crop_base_dir)
            if path is None or not path.is_file():
                rejected[ev["event_id"]] = "missing_crop_file"
                continue
            crop_bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
            if crop_bgr is None or crop_bgr.size == 0:
                rejected[ev["event_id"]] = "unreadable_crop"
                continue
            ch, cw = int(crop_bgr.shape[0]), int(crop_bgr.shape[1])
            pixel_box = [0.0, 0.0, float(cw), float(ch)]
            ok, reason, box_h = evaluate_crop_quality(
                crop_bgr,
                pixel_box,
                min_crop_height=config.min_crop_height,
            )
            if not ok:
                rejected[ev["event_id"]] = reason or "low_quality"
                continue
            crop_rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
            result = self._backend.infer(crop_rgb, [pixel_box])
            details = result.get("details") if isinstance(result, dict) else None
            if not details or not details[0].get("embedding"):
                rejected[ev["event_id"]] = "reid_rejected"
                continue
            vec = np.asarray(details[0]["embedding"], dtype=np.float32).reshape(-1)
            norm = float(np.linalg.norm(vec))
            if not math.isfinite(norm) or norm <= 1e-12:
                rejected[ev["event_id"]] = "invalid_embedding"
                continue
            extracted[ev["event_id"]] = (vec / norm, box_h)

        return extracted, rejected

    def _persist_batch_decisions(
        self,
        decisions: List[Tuple[dict, DailyVisitorIndex, DedupDecision]],
        low_quality_ids: List[str],
        failed_ids: List[str],
    ) -> None:
        from app.core.database_models import (
            PeopleCrossingEvent as Event,
            PeopleFlowVisitor as Visitor,
            PeopleFlowVisitorEmbedding as Embedding,
            PeopleFlowVisitorWorkflowDaily as VisitorDaily,
        )

        database = Event._meta.database
        with database.atomic():
            if low_quality_ids:
                (
                    Event.update(
                        visitor_id=None,
                        dedup_status=DEDUP_STATUS_SKIPPED_LOW_QUALITY,
                        dedup_similarity=None,
                        dedup_model_contract=self._active_contract,
                        pending_embedding=None,
                        pending_embedding_contract=None,
                    )
                    .where(Event.event_id.in_(low_quality_ids))
                    .execute()
                )
            if failed_ids:
                (
                    Event.update(
                        visitor_id=None,
                        dedup_status=DEDUP_STATUS_FAILED,
                        dedup_similarity=None,
                        dedup_model_contract=self._active_contract,
                        pending_embedding=None,
                        pending_embedding_contract=None,
                    )
                    .where(Event.event_id.in_(failed_ids))
                    .execute()
                )

            touched_visitors: Dict[str, Tuple[DailyVisitorIndex, VisitorEntry]] = {}
            daily_deltas: Dict[Tuple[int, int, str], dict] = {}
            embedding_upserts: List[Tuple[str, int, int, str, int, bytes, int, float]] = []

            for ev, day_index, decision in decisions:
                (
                    Event.update(
                        visitor_id=decision.visitor_id,
                        dedup_status=DEDUP_STATUS_MATCHED,
                        dedup_similarity=float(decision.similarity),
                        dedup_model_contract=self._active_contract,
                        pending_embedding=None,
                        pending_embedding_contract=None,
                    )
                    .where(Event.event_id == ev["event_id"])
                    .execute()
                )
                entry = day_index.get_visitor(decision.visitor_id)
                if entry is not None:
                    touched_visitors[decision.visitor_id] = (day_index, entry)

                for slot_idx, vec in decision.updated_slots.items():
                    blob = encode_embedding_fp16(vec)
                    if blob is not None:
                        embedding_upserts.append((
                            decision.visitor_id,
                            day_index.day_start,
                            int(slot_idx),
                            day_index.model_contract,
                            int(vec.size),
                            blob,
                            int(ev["source_id"]),
                            float(ev["occurred_at"]),
                        ))

                key = (day_index.day_start, int(ev["workflow"]), decision.visitor_id)
                bucket = daily_deltas.get(key)
                is_in = ev["direction"] == "in"
                is_out = ev["direction"] == "out"
                ts = float(ev["occurred_at"])
                if bucket is None:
                    daily_deltas[key] = {
                        "in_count": 1 if is_in else 0,
                        "out_count": 1 if is_out else 0,
                        "first_in_at": ts if is_in else None,
                        "first_in_bucket": bucket_start_for(ts) if is_in else None,
                    }
                else:
                    if is_in:
                        bucket["in_count"] += 1
                        if bucket["first_in_at"] is None or ts < bucket["first_in_at"]:
                            bucket["first_in_at"] = ts
                            bucket["first_in_bucket"] = bucket_start_for(ts)
                    if is_out:
                        bucket["out_count"] += 1

            for visitor_id, (day_index, entry) in touched_visitors.items():
                Visitor.insert(
                    visitor_id=visitor_id,
                    day_key=day_index.day_key,
                    day_start=day_index.day_start,
                    visitor_seq=entry.visitor_seq,
                    model_contract=day_index.model_contract,
                    first_seen_at=entry.first_seen_at,
                    last_seen_at=entry.last_seen_at,
                    first_workflow_id=entry.first_workflow_id,
                    first_source_id=entry.first_source_id,
                    last_source_id=entry.last_source_id,
                    first_event_id=entry.first_event_id,
                    crossing_count=entry.crossing_count,
                    in_count=entry.in_count,
                    out_count=entry.out_count,
                ).on_conflict(
                    conflict_target=[Visitor.visitor_id],
                    update={
                        Visitor.last_seen_at: entry.last_seen_at,
                        Visitor.last_source_id: entry.last_source_id,
                        Visitor.crossing_count: entry.crossing_count,
                        Visitor.in_count: entry.in_count,
                        Visitor.out_count: entry.out_count,
                    },
                ).execute()

            for vid, day_start, slot_idx, contract, dim, blob, source_id, updated_at in embedding_upserts:
                Embedding.insert(
                    visitor=vid,
                    day_start=day_start,
                    slot_index=slot_idx,
                    model_contract=contract,
                    dimension=dim,
                    embedding_fp16=blob,
                    source_id=source_id,
                    updated_at=updated_at,
                ).on_conflict(
                    conflict_target=[Embedding.visitor, Embedding.slot_index],
                    update={
                        Embedding.embedding_fp16: blob,
                        Embedding.source_id: source_id,
                        Embedding.updated_at: updated_at,
                    },
                ).execute()

            for (day_start, workflow_id, vid), delta in daily_deltas.items():
                first_in_at = delta["first_in_at"]
                first_in_bucket = delta["first_in_bucket"]
                update_fields = {
                    VisitorDaily.in_count: VisitorDaily.in_count + delta["in_count"],
                    VisitorDaily.out_count: VisitorDaily.out_count + delta["out_count"],
                }
                if first_in_at is not None:
                    update_fields[VisitorDaily.first_in_at] = pw.Case(
                        None,
                        (
                            (VisitorDaily.first_in_at.is_null(True), first_in_at),
                            (VisitorDaily.first_in_at > first_in_at, first_in_at),
                        ),
                        VisitorDaily.first_in_at,
                    )
                    update_fields[VisitorDaily.first_in_bucket] = pw.Case(
                        None,
                        (
                            (VisitorDaily.first_in_at.is_null(True), first_in_bucket),
                            (VisitorDaily.first_in_at > first_in_at, first_in_bucket),
                        ),
                        VisitorDaily.first_in_bucket,
                    )
                VisitorDaily.insert(
                    day_start=day_start,
                    workflow=workflow_id,
                    visitor_id=vid,
                    first_in_at=first_in_at,
                    first_in_bucket=first_in_bucket,
                    in_count=delta["in_count"],
                    out_count=delta["out_count"],
                ).on_conflict(
                    conflict_target=[VisitorDaily.day_start, VisitorDaily.workflow, VisitorDaily.visitor_id],
                    update=update_fields,
                ).execute()

    def process_once(self) -> int:
        """Process up to one batch of pending crossing events. Returns count processed."""
        from app.core.database_models import PeopleCrossingEvent as Event

        self._check_recompute_signal()
        config = get_people_flow_dedup_config()
        database = Event._meta.database
        if not database.table_exists(Event._meta.table_name):
            return 0

        pending_rows = list(
            Event.select(
                Event.event_id,
                Event.workflow,
                Event.source_id,
                Event.node_id,
                Event.gate_id,
                Event.direction,
                Event.occurred_at,
                Event.tracking_session_id,
                Event.track_id,
                Event.crop_path,
                Event.frame_path,
                Event.crop_bbox,
                Event.pending_embedding,
                Event.pending_embedding_contract,
            )
            .where(Event.dedup_status == DEDUP_STATUS_PENDING)
            .order_by(Event.occurred_at.asc(), Event.event_id.asc())
            .limit(self._batch_size)
            .dicts()
        )

        if not pending_rows:
            self._recomputing_date = None
            if not config.enabled:
                self._release_backend()
            return 0

        # Allow draining explicitly queued recompute events even if enabled was briefly toggled,
        # provided a ReID model can be resolved.
        now_mono = time.monotonic()
        if now_mono < self._backend_retry_at:
            return 0
        if not self._ensure_backend(config):
            return 0

        contract = str(self._active_contract or "")
        fast_vectors: Dict[str, np.ndarray] = {}
        need_extraction: List[dict] = []

        # Pre-resolve day indices & separate track-bound or fast-path events from crop extraction.
        event_days: Dict[str, Tuple[str, int, DailyVisitorIndex]] = {}
        for ev in pending_rows:
            day_key, day_start = day_key_and_start(ev["occurred_at"])
            day_index = self._get_day_index(day_key, day_start, contract)
            event_days[ev["event_id"]] = (day_key, day_start, day_index)

            if day_index.lookup_track(ev["workflow"], ev["tracking_session_id"], ev["track_id"]) is not None:
                continue

            if (
                ev.get("pending_embedding") is not None
                and str(ev.get("pending_embedding_contract") or "") == contract
            ):
                decoded = decode_embedding_fp16(ev["pending_embedding"], expected_dim=self._active_dimension)
                if decoded is not None:
                    fast_vectors[ev["event_id"]] = decoded
                    continue

            need_extraction.append(ev)

        extracted: Dict[str, Tuple[np.ndarray, int]] = {}
        rejected: Dict[str, str] = {}
        if need_extraction:
            try:
                extracted, rejected = self._extract_embeddings_for_events(need_extraction, config)
            except Exception as exc:
                self._last_error = f"提取客流去重特征失败: {exc}"
                self._backend_retry_at = time.monotonic() + 5.0
                logger.warning("%s", self._last_error)
                return 0

        decisions: List[Tuple[dict, DailyVisitorIndex, DedupDecision]] = []
        low_quality_ids: List[str] = []
        failed_ids: List[str] = []

        for ev in pending_rows:
            eid = ev["event_id"]
            _day_key, _day_start, day_index = event_days[eid]

            if eid in fast_vectors:
                emb: Optional[np.ndarray] = fast_vectors[eid]
                crop_height = MIN_PROTOTYPE_UPDATE_HEIGHT
                from_track_ema = True
            elif eid in extracted:
                emb, crop_height = extracted[eid]
                from_track_ema = False
            else:
                emb = None
                crop_height = 0
                from_track_ema = False

            decision = day_index.assign(
                event_id=eid,
                workflow_id=int(ev["workflow"]),
                source_id=int(ev["source_id"]),
                tracking_session_id=str(ev["tracking_session_id"] or ""),
                track_id=int(ev["track_id"]),
                direction=str(ev["direction"]),
                occurred_at=float(ev["occurred_at"]),
                embedding=emb,
                crop_height=crop_height,
                from_track_ema=from_track_ema,
                config=config,
            )
            if decision is not None:
                decisions.append((ev, day_index, decision))
            elif eid in rejected:
                low_quality_ids.append(eid)
            else:
                failed_ids.append(eid)

        self._persist_batch_decisions(decisions, low_quality_ids, failed_ids)
        return len(pending_rows)

    def _publish_status(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_status_publish_at) < self._status_publish_interval:
            return
        self._last_status_publish_at = now
        pending_count = 0
        try:
            from app.core.database_models import PeopleCrossingEvent as Event

            if Event._meta.database.table_exists(Event._meta.table_name):
                pending_count = int(
                    Event.select(Event.event_id)
                    .where(Event.dedup_status == DEDUP_STATUS_PENDING)
                    .count()
                )
        except Exception:
            pending_count = 0

        publish_people_flow_dedup_status({
            "active_bundle_id": self._active_bundle_id,
            "active_bundle_name": self._active_bundle_name,
            "active_model_contract": self._active_contract,
            "active_backend": self._active_backend_name,
            "pending_count": pending_count,
            "recomputing_date": self._recomputing_date if pending_count > 0 else None,
            "last_error": self._last_error,
        })

    def _run_loop(self) -> None:
        from app.core.database_models import db

        while not self._stop_event.is_set():
            processed = 0
            try:
                if db.is_closed():
                    db.connect(reuse_if_open=True)
                processed = self.process_once()
                self._publish_status()
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("客流去重工作线程执行异常: %s", exc)
                self._publish_status(force=True)
                try:
                    if not db.is_closed():
                        db.close()
                except Exception:
                    pass
                self._stop_event.wait(min(5.0, max(1.0, self._poll_interval * 4)))
                continue

            if processed < self._batch_size:
                self._stop_event.wait(self._poll_interval)
