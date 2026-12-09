"""Workflow configuration, async persistence, hourly rollups, and retention for pedestrian crossings."""

from bisect import bisect_right
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from itertools import groupby
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import peewee as pw

from app.core.workflow_runtime import (
    extract_algorithm_id_from_node,
    extract_source_id_from_workflow_data,
    get_node_type,
    is_source_node,
)
from app.user_scripts.common.counting_gates import EVENT_LINE_COUNT, line_settings

logger = logging.getLogger(__name__)

HOUR_SECONDS = 3600
COUNTING_DIRECTIONS = frozenset(("in", "out"))
REPORT_TIMEZONE = timezone(timedelta(hours=8))
_SAFE_EVENT_ID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_EVENT_DB_FIELDS = (
    "event_id",
    "gate_id",
    "gate_name",
    "direction",
    "occurred_at",
    "tracking_session_id",
    "track_id",
    "crop_path",
    "frame_path",
    "crop_bbox",
    "visitor_id",
    "dedup_status",
    "dedup_similarity",
    "dedup_model_contract",
    "pending_embedding",
    "pending_embedding_contract",
)


def _crop_root(base_dir: Optional[str] = None) -> Path:
    if base_dir:
        return Path(base_dir)
    from app.config import PEOPLE_CROSSING_CROP_PATH
    return Path(PEOPLE_CROSSING_CROP_PATH)


def normalize_crossing_bbox(box, frame_shape) -> Optional[List[float]]:
    """Convert pixel [x1, y1, x2, y2] into normalized [0, 1] coordinates relative to frame_shape."""
    if not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    if not frame_shape or len(frame_shape) < 2:
        return None
    try:
        frame_h, frame_w = int(frame_shape[0]), int(frame_shape[1])
        x1, y1, x2, y2 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    except (TypeError, ValueError):
        return None
    if frame_w <= 0 or frame_h <= 0:
        return None
    if not all(math.isfinite(val) for val in (x1, y1, x2, y2)):
        return None
    left = max(0.0, min(float(frame_w), x1))
    top = max(0.0, min(float(frame_h), y1))
    right = max(0.0, min(float(frame_w), x2))
    bottom = max(0.0, min(float(frame_h), y2))
    if (right - left) < 4.0 or (bottom - top) < 4.0:
        return None
    return [
        round(left / float(frame_w), 5),
        round(top / float(frame_h), 5),
        round(right / float(frame_w), 5),
        round(bottom / float(frame_h), 5),
    ]


def parse_crossing_bbox(raw) -> Optional[List[float]]:
    """Parse a normalized [x1, y1, x2, y2] bbox from JSON text or sequence."""
    if raw is None:
        return None
    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return None
    if not isinstance(data, (list, tuple)) or len(data) < 4:
        return None
    try:
        coords = [float(data[i]) for i in range(4)]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(val) for val in coords):
        return None
    x1 = max(0.0, min(1.0, coords[0]))
    y1 = max(0.0, min(1.0, coords[1]))
    x2 = max(0.0, min(1.0, coords[2]))
    y2 = max(0.0, min(1.0, coords[3]))
    if x2 <= x1 or y2 <= y1:
        return None
    return [x1, y1, x2, y2]


def serialize_crossing_bbox(bbox) -> Optional[str]:
    """Serialize a normalized bbox into compact JSON for database storage."""
    parsed = parse_crossing_bbox(bbox)
    if parsed is None:
        return None
    return json.dumps([round(val, 5) for val in parsed], separators=(",", ":"))


def _serialize_crossing_overlay(overlay) -> Optional[str]:
    if not isinstance(overlay, dict):
        return None
    try:
        encoded = json.dumps(overlay, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        return None
    # The overlay travels in a response header alongside the original JPEG.
    return encoded if len(encoded) <= 2048 else None


def prepare_crossing_frame(frame_bgr, *, max_edge: int = 1280):
    """Return a bounded BGR copy of a crossing full frame suitable for JPEG archiving."""
    if frame_bgr is None:
        return None
    shape = getattr(frame_bgr, "shape", None)
    if not shape or len(shape) != 3 or shape[0] <= 0 or shape[1] <= 0 or shape[2] < 3:
        return None
    frame = frame_bgr[:, :, :3]
    frame_h, frame_w = int(shape[0]), int(shape[1])
    longest = max(frame_h, frame_w)
    if max_edge > 0 and longest > max_edge:
        try:
            import cv2
            scale = float(max_edge) / float(longest)
            new_w = max(1, int(round(frame_w * scale)))
            new_h = max(1, int(round(frame_h * scale)))
            return cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
        except Exception:
            pass
    return frame.copy()


def _write_crossing_jpeg(
    image_bgr,
    filename: str,
    occurred_at: Optional[float] = None,
    *,
    base_dir: Optional[str] = None,
    jpeg_quality: int = 82,
    log_label: str = "抓拍图像",
) -> Optional[str]:
    """Atomically encode and write a BGR image as JPEG under the crossing media root."""
    if image_bgr is None or not filename:
        return None
    try:
        import cv2
        ok, encoded = cv2.imencode(
            ".jpg",
            image_bgr,
            [int(cv2.IMWRITE_JPEG_QUALITY), max(30, min(95, int(jpeg_quality)))],
        )
        if not ok:
            return None
        payload = encoded.tobytes()
    except Exception as exc:
        logger.debug("编码客流穿越%s失败(%s): %s", log_label, filename, exc)
        return None

    ts = float(occurred_at) if isinstance(occurred_at, (int, float)) and math.isfinite(occurred_at) else time.time()
    day_folder = datetime.fromtimestamp(ts, REPORT_TIMEZONE).strftime("%Y%m%d")
    relative = Path(day_folder) / filename
    root = _crop_root(base_dir)
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(payload)
        os.replace(tmp_path, target)
    except Exception as exc:
        if fd >= 0:
            os.close(fd)
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        logger.warning("保存客流穿越%s失败(%s): %s", log_label, filename, exc)
        return None
    return relative.as_posix()


def extract_crossing_crop(
    frame_bgr,
    box,
    *,
    pad_x_ratio: float = 0.12,
    pad_y_ratio: float = 0.08,
    max_edge: int = 320,
):
    """Extract a padded, bounded BGR crop copy for a crossing detection."""
    if frame_bgr is None or not isinstance(box, (list, tuple)) or len(box) < 4:
        return None
    shape = getattr(frame_bgr, "shape", None)
    if not shape or len(shape) != 3 or shape[0] <= 0 or shape[1] <= 0 or shape[2] < 3:
        return None
    try:
        x1, y1, x2, y2 = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(val) for val in (x1, y1, x2, y2)):
        return None
    if x2 <= x1 or y2 <= y1:
        return None

    frame_h, frame_w = int(shape[0]), int(shape[1])
    pad_x = (x2 - x1) * max(0.0, float(pad_x_ratio))
    pad_y = (y2 - y1) * max(0.0, float(pad_y_ratio))
    left = max(0, int(math.floor(x1 - pad_x)))
    top = max(0, int(math.floor(y1 - pad_y)))
    right = min(frame_w, int(math.ceil(x2 + pad_x)))
    bottom = min(frame_h, int(math.ceil(y2 + pad_y)))
    if (right - left) < 4 or (bottom - top) < 4:
        return None

    crop = frame_bgr[top:bottom, left:right, :3]
    crop_h, crop_w = crop.shape[:2]
    longest = max(crop_h, crop_w)
    if max_edge > 0 and longest > max_edge:
        try:
            import cv2
            scale = float(max_edge) / float(longest)
            new_w = max(1, int(round(crop_w * scale)))
            new_h = max(1, int(round(crop_h * scale)))
            return cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_AREA)
        except Exception:
            pass
    return crop.copy()


def save_crossing_crop(
    crop_bgr,
    event_id: str,
    occurred_at: Optional[float] = None,
    *,
    base_dir: Optional[str] = None,
    jpeg_quality: int = 82,
) -> Optional[str]:
    """Atomically write a crossing crop JPEG and return its relative POSIX path."""
    if crop_bgr is None or not event_id:
        return None
    safe_id = _SAFE_EVENT_ID_RE.sub("_", str(event_id))[:64] or "crossing"
    return _write_crossing_jpeg(
        crop_bgr,
        f"{safe_id}.jpg",
        occurred_at,
        base_dir=base_dir,
        jpeg_quality=jpeg_quality,
        log_label="抓拍小图",
    )


def save_crossing_frame(
    frame_bgr,
    frame_key: str,
    occurred_at: Optional[float] = None,
    *,
    base_dir: Optional[str] = None,
    jpeg_quality: int = 82,
) -> Optional[str]:
    """Atomically write a crossing full-frame JPEG and return its relative POSIX path."""
    if frame_bgr is None or not frame_key:
        return None
    safe_key = _SAFE_EVENT_ID_RE.sub("_", str(frame_key))[:58] or "crossing"
    return _write_crossing_jpeg(
        frame_bgr,
        f"frame_{safe_key}.jpg",
        occurred_at,
        base_dir=base_dir,
        jpeg_quality=jpeg_quality,
        log_label="抓拍大图",
    )


def render_crossing_crop_jpeg(
    frame_file: Path,
    bbox,
    *,
    pad_x_ratio: float = 0.12,
    pad_y_ratio: float = 0.08,
    max_edge: int = 320,
    jpeg_quality: int = 82,
) -> Optional[bytes]:
    """Slice a target thumbnail JPEG on demand from a saved full-frame image and normalized bbox."""
    parsed = parse_crossing_bbox(bbox)
    if parsed is None or frame_file is None or not frame_file.is_file():
        return None
    try:
        import cv2
        frame_bgr = cv2.imread(str(frame_file), cv2.IMREAD_COLOR)
        if frame_bgr is None or frame_bgr.ndim != 3 or frame_bgr.shape[0] <= 0 or frame_bgr.shape[1] <= 0:
            return None
        frame_h, frame_w = frame_bgr.shape[:2]
        pixel_box = [
            parsed[0] * frame_w,
            parsed[1] * frame_h,
            parsed[2] * frame_w,
            parsed[3] * frame_h,
        ]
        crop_bgr = extract_crossing_crop(
            frame_bgr,
            pixel_box,
            pad_x_ratio=pad_x_ratio,
            pad_y_ratio=pad_y_ratio,
            max_edge=max_edge,
        )
        if crop_bgr is None:
            return None
        ok, encoded = cv2.imencode(
            ".jpg",
            crop_bgr,
            [int(cv2.IMWRITE_JPEG_QUALITY), max(30, min(95, int(jpeg_quality)))],
        )
        if not ok:
            return None
        return encoded.tobytes()
    except Exception as exc:
        logger.debug("从客流大图裁切小图失败(%s): %s", frame_file, exc)
        return None


def resolve_crossing_crop_path(crop_path: Optional[str], *, base_dir: Optional[str] = None) -> Optional[Path]:
    """Resolve a relative crop path strictly inside the crossing crop root."""
    if not crop_path:
        return None
    raw = str(crop_path).strip()
    if not raw or os.path.isabs(raw):
        return None
    root = _crop_root(base_dir).resolve()
    candidate = (root / raw).resolve()
    if candidate == root or root not in candidate.parents:
        return None
    return candidate


def find_crossing_snapshot(event) -> Tuple[Optional[Path], Optional[List[float]]]:
    crop = resolve_crossing_crop_path(event.crop_path)
    if crop is not None and crop.is_file():
        return crop, None
    frame = resolve_crossing_crop_path(event.frame_path)
    if frame is not None and frame.is_file():
        return frame, parse_crossing_bbox(event.crop_bbox)
    return None, None


def remove_crossing_crop(crop_path: Optional[str], *, base_dir: Optional[str] = None) -> bool:
    """Best-effort delete of a crossing crop and its empty parent date directory."""
    if not crop_path:
        return True
    root = _crop_root(base_dir).resolve()
    candidate = resolve_crossing_crop_path(crop_path, base_dir=base_dir)
    if candidate is None:
        return False
    try:
        candidate.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("删除客流穿越抓拍小图失败 %s: %s", candidate, exc)
        return False
    parent = candidate.parent
    if parent != root and root in parent.parents:
        try:
            parent.rmdir()
        except OSError:
            pass
    return True

TRACKER_ALGORITHM_SETTINGS = frozenset({
    "event", "cross_mode", "cross_direction", "min_dwell_seconds", "min_displace_px",
    "max_displace_px", "disappear_seconds", "backend", "counting_labels", "anchor",
    "anchor_y_ratio", "line_buffer_px", "line_buffer_mode", "line_buffer_ratio",
    "reentry_cooldown_seconds", "max_step_height_ratio", "max_center_dist_ratio",
    "reid_model_bundle_id", "appearance_threshold", "reid_memory_seconds", "track_low_thresh",
})


def is_object_tracker_script(script_path):
    return "object_tracker.py" in (script_path or "")


def merge_tracker_workflow_config(script_config, node_config):
    """Use algorithm settings once the workflow no longer owns a legacy counter."""
    config = {**script_config}
    config.pop("counting_gates", None)
    config.pop("counting_alert_directions", None)
    config.pop("region_cross_rois", None)
    # Earlier versions saved the entire counting configuration on the node.
    # Adopting algorithm settings removes the node's legacy event override.
    if node_config.get("event") == EVENT_LINE_COUNT:
        config.update(node_config)
    else:
        config.update({key: value for key, value in node_config.items() if key not in TRACKER_ALGORITHM_SETTINGS})
    return config


def workflow_counting_configs(nodes):
    """Resolve line counting for workflow validation and statistics queries."""
    from app.core.database_models import Algorithm

    algorithm_nodes = [node for node in nodes if get_node_type(node) == "algorithm"]
    ids_by_node = {node.get("id"): extract_algorithm_id_from_node(node) for node in algorithm_nodes}
    algorithm_ids = set(ids_by_node.values()) - {None}
    trackers = {}
    if algorithm_ids:
        trackers = {
            algorithm.id: algorithm.config_dict
            for algorithm in Algorithm.select(Algorithm.id, Algorithm.script_config).where(
                Algorithm.id.in_(algorithm_ids), Algorithm.script_path.contains("object_tracker.py"),
            )
        }

    configs = {}
    for node in algorithm_nodes:
        node_config = node.get("config") or {}
        if not isinstance(node_config, dict):
            node_config = {}
        node_id = node.get("id")
        algorithm_id = ids_by_node[node_id]
        if algorithm_id in trackers:
            node_config = merge_tracker_workflow_config(trackers[algorithm_id], node_config)
        if node_config.get("event") == EVENT_LINE_COUNT:
            configs[node_id] = node_config
    return configs


def bucket_start_for(timestamp: float) -> int:
    return int(math.floor(float(timestamp) / HOUR_SECONDS) * HOUR_SECONDS)


def counting_input_node(node_id, nodes, connections):
    incoming = [
        edge for edge in connections
        if (edge.get("to") or edge.get("to_node_id")) == node_id
    ]
    if len(incoming) == 1:
        edge = incoming[0]
        source_id = edge.get("from") or edge.get("from_node_id")
        if nodes.get(source_id) == "algorithm" and edge.get("condition") in (None, "", "always"):
            return source_id
    raise ValueError("双向客流计数须通过一条无条件连线连接直接上游检测算法")


def counting_alert_directions(config):
    if "counting_alert_directions" not in config:
        return COUNTING_DIRECTIONS
    directions = config["counting_alert_directions"]
    if not isinstance(directions, list) or any(direction not in ("in", "out") for direction in directions):
        raise ValueError("客流告警方向必须为进入（in）或离开（out）的列表")
    return frozenset(directions)


def validate_workflow_people_counting(workflow_data):
    if not isinstance(workflow_data, dict):
        return True, None
    nodes = [node for node in workflow_data.get("nodes") or [] if isinstance(node, dict)]
    connections = [edge for edge in workflow_data.get("connections") or [] if isinstance(edge, dict)]
    node_types = {node.get("id"): get_node_type(node) for node in nodes}
    unbound_source = (
        any(is_source_node(node) for node in nodes)
        and extract_source_id_from_workflow_data(workflow_data) is None
    )
    for node_id, config in workflow_counting_configs(nodes).items():
        try:
            line_settings(config, allow_empty_gates=unbound_source)
            counting_alert_directions(config)
            counting_input_node(node_id, node_types, connections)
        except ValueError as exc:
            return False, str(exc)
    return True, None


def _upsert_hourly_deltas(Hourly, workflow_id, source_id, node_id, inserted_rows: List[dict]) -> None:
    if not inserted_rows:
        return
    aggregates: Dict[Tuple[str, int], dict] = {}
    for row in inserted_rows:
        gate_id = row["gate_id"]
        occurred_at = float(row["occurred_at"])
        event_id = str(row["event_id"])
        bucket = bucket_start_for(occurred_at)
        key = (gate_id, bucket)
        agg = aggregates.get(key)
        if agg is None:
            agg = {
                "in_count": 0,
                "out_count": 0,
                "gate_name": row["gate_name"],
                "updated_at": occurred_at,
                "latest_event_id": event_id,
            }
            aggregates[key] = agg
        if row["direction"] == "in":
            agg["in_count"] += 1
        elif row["direction"] == "out":
            agg["out_count"] += 1
        if (occurred_at, event_id) >= (agg["updated_at"], agg["latest_event_id"]):
            agg["updated_at"] = occurred_at
            agg["latest_event_id"] = event_id
            agg["gate_name"] = row["gate_name"]

    for (gate_id, bucket), agg in aggregates.items():
        updated_at = agg["updated_at"]
        gate_name = agg["gate_name"]
        in_delta = agg["in_count"]
        out_delta = agg["out_count"]
        Hourly.insert(
            workflow=workflow_id,
            source_id=source_id,
            node_id=node_id,
            gate_id=gate_id,
            gate_name=gate_name,
            bucket_start=bucket,
            in_count=in_delta,
            out_count=out_delta,
            updated_at=updated_at,
        ).on_conflict(
            conflict_target=[
                Hourly.workflow,
                Hourly.source_id,
                Hourly.node_id,
                Hourly.gate_id,
                Hourly.bucket_start,
            ],
            update={
                Hourly.in_count: Hourly.in_count + in_delta,
                Hourly.out_count: Hourly.out_count + out_delta,
                Hourly.gate_name: pw.Case(
                    None,
                    ((Hourly.updated_at <= updated_at, gate_name),),
                    Hourly.gate_name,
                ),
                Hourly.updated_at: pw.Case(
                    None,
                    ((Hourly.updated_at <= updated_at, updated_at),),
                    Hourly.updated_at,
                ),
            },
        ).execute()


def persist_crossings(workflow_id, source_id, node_id, events, *, queue_mqtt_delivery=False) -> int:
    """Persist crossing detail rows idempotently and roll newly inserted rows into hourly buckets."""
    from app.core.database_models import PeopleCrossingEvent as Event
    from app.core.database_models import PeopleCrossingHourly as Hourly

    if not events:
        return 0

    rows = []
    seen_ids = set()
    for event in events:
        event_id = event["event_id"]
        if event_id in seen_ids:
            continue
        seen_ids.add(event_id)
        row = {field: event.get(field) for field in _EVENT_DB_FIELDS if field in event}
        row.setdefault("crop_path", None)
        row.setdefault("frame_path", None)
        if isinstance(row.get("crop_bbox"), (list, tuple)):
            row["crop_bbox"] = serialize_crossing_bbox(row["crop_bbox"])
        else:
            row.setdefault("crop_bbox", None)
        row["frame_overlay"] = (
            _serialize_crossing_overlay(event.get("_frame_overlay")) if row["frame_path"] else None
        )
        row.setdefault("visitor_id", None)
        row.setdefault("dedup_status", None)
        row.setdefault("dedup_similarity", None)
        row.setdefault("dedup_model_contract", None)
        row.setdefault("pending_embedding", None)
        row.setdefault("pending_embedding_contract", None)
        row.update({
            "workflow": workflow_id,
            "source_id": source_id,
            "node_id": node_id,
        })
        rows.append(row)

    database = Event._meta.database
    is_postgres = isinstance(database, pw.PostgresqlDatabase)
    has_hourly = database.table_exists(Hourly._meta.table_name)
    inserted_rows: List[dict] = []

    with database.atomic():
        for start in range(0, len(rows), 50):
            chunk = rows[start:start + 50]
            if is_postgres:
                returned = list(
                    Event.insert_many(chunk)
                    .on_conflict(action="nothing")
                    .returning(
                        Event.event_id,
                        Event.gate_id,
                        Event.gate_name,
                        Event.direction,
                        Event.occurred_at,
                    )
                    .dicts()
                )
                inserted_rows.extend(returned)
            else:
                chunk_ids = [row["event_id"] for row in chunk]
                existing_ids = {
                    item.event_id
                    for item in Event.select(Event.event_id).where(Event.event_id.in_(chunk_ids))
                }
                new_chunk = [row for row in chunk if row["event_id"] not in existing_ids]
                if new_chunk:
                    Event.insert_many(new_chunk).on_conflict(action="nothing").execute()
                    inserted_rows.extend(new_chunk)

        if has_hourly and inserted_rows:
            _upsert_hourly_deltas(Hourly, workflow_id, source_id, node_id, inserted_rows)

        if queue_mqtt_delivery and inserted_rows:
            from app.core.people_flow_delivery import enqueue_crossing_deliveries

            enqueue_crossing_deliveries([row["event_id"] for row in inserted_rows])

    return len(inserted_rows)


def backfill_hourly_crossings(batch_size: int = 1000) -> int:
    """Idempotently populate people_crossing_hourly from existing detail rows on schema upgrade."""
    from app.core.database_models import PeopleCrossingEvent as Event
    from app.core.database_models import PeopleCrossingHourly as Hourly

    database = Event._meta.database
    if not database.table_exists(Event._meta.table_name) or not database.table_exists(Hourly._meta.table_name):
        return 0

    grouped: Dict[Tuple[int, int, str], List[dict]] = defaultdict(list)
    total = 0
    for row in Event.select(
        Event.workflow_id,
        Event.source_id,
        Event.node_id,
        Event.event_id,
        Event.gate_id,
        Event.gate_name,
        Event.direction,
        Event.occurred_at,
    ).dicts().iterator():
        key = (row["workflow"], row["source_id"], row["node_id"])
        grouped[key].append(row)
        total += 1
        if len(grouped[key]) >= batch_size:
            _upsert_hourly_deltas(Hourly, key[0], key[1], key[2], grouped[key])
            grouped[key].clear()

    for (workflow_id, source_id, node_id), rows in grouped.items():
        if rows:
            _upsert_hourly_deltas(Hourly, workflow_id, source_id, node_id, rows)
    return total


def _accumulate_detail_slice(Event, workflow_id, node_id, slice_start, slice_end, source_id, totals):
    if slice_start >= slice_end:
        return
    conditions = (
        (Event.workflow == workflow_id)
        & (Event.node_id == node_id)
        & (Event.occurred_at >= slice_start)
        & (Event.occurred_at < slice_end)
    )
    if source_id is not None:
        conditions &= Event.source_id == source_id

    rows = list(
        Event.select(
            Event.source_id,
            Event.gate_id,
            pw.fn.SUM(pw.Case(None, ((Event.direction == "in", 1),), 0)).alias("in_count"),
            pw.fn.SUM(pw.Case(None, ((Event.direction == "out", 1),), 0)).alias("out_count"),
            pw.fn.MAX(Event.occurred_at).alias("max_ts"),
        )
        .where(conditions)
        .group_by(Event.source_id, Event.gate_id)
        .dicts()
    )
    for row in rows:
        key = (row["source_id"], row["gate_id"])
        max_ts = float(row["max_ts"])
        latest = (
            Event.select(Event.gate_name, Event.event_id)
            .where(
                conditions
                & (Event.source_id == row["source_id"])
                & (Event.gate_id == row["gate_id"])
                & (Event.occurred_at == max_ts)
            )
            .order_by(Event.event_id.desc())
            .limit(1)
            .first()
        )
        gate_name = latest.gate_name if latest is not None else ""
        entry = totals.get(key)
        if entry is None:
            totals[key] = {
                "source_id": row["source_id"],
                "gate_id": row["gate_id"],
                "gate_name": gate_name,
                "in_count": int(row["in_count"] or 0),
                "out_count": int(row["out_count"] or 0),
                "_latest_ts": max_ts,
            }
        else:
            entry["in_count"] += int(row["in_count"] or 0)
            entry["out_count"] += int(row["out_count"] or 0)
            if max_ts >= entry["_latest_ts"]:
                entry["_latest_ts"] = max_ts
                entry["gate_name"] = gate_name


def _accumulate_hourly_slice(Hourly, workflow_id, node_id, full_start, full_end, source_id, totals):
    if full_start >= full_end:
        return
    conditions = (
        (Hourly.workflow == workflow_id)
        & (Hourly.node_id == node_id)
        & (Hourly.bucket_start >= full_start)
        & (Hourly.bucket_start < full_end)
    )
    if source_id is not None:
        conditions &= Hourly.source_id == source_id

    rows = list(
        Hourly.select(
            Hourly.source_id,
            Hourly.gate_id,
            pw.fn.SUM(Hourly.in_count).alias("in_count"),
            pw.fn.SUM(Hourly.out_count).alias("out_count"),
            pw.fn.MAX(Hourly.updated_at).alias("max_ts"),
        )
        .where(conditions)
        .group_by(Hourly.source_id, Hourly.gate_id)
        .dicts()
    )
    for row in rows:
        key = (row["source_id"], row["gate_id"])
        max_ts = float(row["max_ts"] or 0.0)
        latest = (
            Hourly.select(Hourly.gate_name)
            .where(
                conditions
                & (Hourly.source_id == row["source_id"])
                & (Hourly.gate_id == row["gate_id"])
                & (Hourly.updated_at == max_ts)
            )
            .order_by(Hourly.bucket_start.desc())
            .limit(1)
            .first()
        )
        gate_name = latest.gate_name if latest is not None else ""
        entry = totals.get(key)
        if entry is None:
            totals[key] = {
                "source_id": row["source_id"],
                "gate_id": row["gate_id"],
                "gate_name": gate_name,
                "in_count": int(row["in_count"] or 0),
                "out_count": int(row["out_count"] or 0),
                "_latest_ts": max_ts,
            }
        else:
            entry["in_count"] += int(row["in_count"] or 0)
            entry["out_count"] += int(row["out_count"] or 0)
            if max_ts >= entry["_latest_ts"]:
                entry["_latest_ts"] = max_ts
                entry["gate_name"] = gate_name


def summarize_crossings(workflow_id, node_id, start, end, source_id=None):
    """Aggregate crossings over [start, end) using hourly rollups for whole hours and details for edges."""
    from app.core.database_models import PeopleCrossingEvent as Event
    from app.core.database_models import PeopleCrossingHourly as Hourly

    database = Event._meta.database
    has_hourly = database.table_exists(Hourly._meta.table_name)
    totals: Dict[Tuple[int, str], dict] = {}

    full_start = int(math.ceil(float(start) / HOUR_SECONDS) * HOUR_SECONDS)
    full_end = int(math.floor(float(end) / HOUR_SECONDS) * HOUR_SECONDS)

    if has_hourly and full_start < full_end:
        _accumulate_detail_slice(Event, workflow_id, node_id, start, full_start, source_id, totals)
        _accumulate_hourly_slice(Hourly, workflow_id, node_id, full_start, full_end, source_id, totals)
        _accumulate_detail_slice(Event, workflow_id, node_id, full_end, end, source_id, totals)
    else:
        _accumulate_detail_slice(Event, workflow_id, node_id, start, end, source_id, totals)

    return [
        {
            "source_id": item["source_id"],
            "gate_id": item["gate_id"],
            "gate_name": item["gate_name"],
            "in_count": item["in_count"],
            "out_count": item["out_count"],
        }
        for _, item in sorted(totals.items(), key=lambda pair: pair[0])
    ]


def _summarize_people_flow_dedup(
    workflow_ids,
    day_start: int,
    end: float,
    gates: Dict[Tuple[int, int, str, str], dict],
    total_in_count: int,
) -> dict:
    """Compute exact subset-preserving unique visitor (UV) metrics and hourly/7-day trends."""
    from app.core.database_models import (
        PeopleCrossingEvent as Event,
        PeopleFlowVisitorWorkflowDaily as VisitorDaily,
    )
    from app.core.people_flow_dedup_config import (
        get_people_flow_dedup_config,
        get_people_flow_dedup_status,
    )

    cfg = get_people_flow_dedup_config()
    runtime = get_people_flow_dedup_status()
    day_seconds = 24 * HOUR_SECONDS
    previous_start = day_start - day_seconds
    previous_end = end - day_seconds
    ids = list(workflow_ids or [])

    empty = {
        "enabled": bool(cfg.enabled),
        "model_name": runtime.get("active_bundle_name"),
        "model_contract": runtime.get("active_model_contract"),
        "unique_visitors": 0,
        "deduped_in_count": 0,
        "repeat_entries": 0,
        "dedup_rate": 0.0,
        "coverage_rate": 0.0,
        "pending_count": 0,
        "low_quality_count": 0,
        "failed_count": 0,
        "previous_unique_visitors": 0,
        "hours": [],
        "daily_7d": [],
    }
    if not ids:
        return empty

    database = Event._meta.database
    has_events = database.table_exists(Event._meta.table_name)
    has_daily = database.table_exists(VisitorDaily._meta.table_name)
    if not has_events and not has_daily:
        return empty

    def _day_uv_from_events(w_ids, start_ts, stop_ts):
        rows = list(
            Event.select(
                Event.visitor_id,
                pw.fn.MIN(Event.occurred_at).alias("first_in_at"),
                pw.fn.COUNT(Event.event_id).alias("in_count"),
            )
            .where(
                Event.workflow.in_(w_ids),
                Event.direction == "in",
                Event.visitor_id.is_null(False),
                Event.occurred_at >= start_ts,
                Event.occurred_at < stop_ts,
            )
            .group_by(Event.visitor_id)
            .dicts()
        )
        return rows

    def _day_uv_from_rollup(w_ids, d_start):
        if not has_daily:
            return []
        return list(
            VisitorDaily.select(
                VisitorDaily.visitor_id,
                pw.fn.MIN(VisitorDaily.first_in_at).alias("first_in_at"),
                pw.fn.SUM(VisitorDaily.in_count).alias("in_count"),
            )
            .where(
                VisitorDaily.day_start == d_start,
                VisitorDaily.workflow.in_(w_ids),
                VisitorDaily.in_count > 0,
            )
            .group_by(VisitorDaily.visitor_id)
            .dicts()
        )

    visitor_rows = _day_uv_from_events(ids, day_start, end) if has_events else []
    used_rollup_for_today = False
    if not visitor_rows and has_daily and end >= (day_start + day_seconds):
        visitor_rows = _day_uv_from_rollup(ids, day_start)
        used_rollup_for_today = bool(visitor_rows)

    unique_visitors = len(visitor_rows)
    deduped_in_count = sum(int(row.get("in_count") or 0) for row in visitor_rows)
    repeat_entries = max(0, deduped_in_count - unique_visitors)
    dedup_rate = round(repeat_entries / float(deduped_in_count), 4) if deduped_in_count > 0 else 0.0
    coverage_rate = round(min(1.0, deduped_in_count / float(total_in_count)), 4) if total_in_count > 0 else 0.0

    # Per-hour new visitors & cumulative UV for selected day
    hourly_new = defaultdict(int)
    for row in visitor_rows:
        first_at = row.get("first_in_at")
        if first_at is not None:
            hourly_new[bucket_start_for(float(first_at))] += 1

    hours_payload = []
    cumulative = 0
    for hour_idx in range(24):
        bucket = day_start + hour_idx * HOUR_SECONDS
        if bucket >= end:
            break
        added = int(hourly_new.get(bucket, 0))
        cumulative += added
        hours_payload.append({
            "start": bucket,
            "new_visitors": added,
            "cumulative_uv": cumulative,
        })

    # Status counts & per-gate UV (when detail events exist)
    pending_count = 0
    low_quality_count = 0
    failed_count = 0
    if has_events and not used_rollup_for_today:
        status_rows = (
            Event.select(
                Event.dedup_status,
                pw.fn.COUNT(Event.event_id).alias("cnt"),
            )
            .where(
                Event.workflow.in_(ids),
                Event.direction == "in",
                Event.occurred_at >= day_start,
                Event.occurred_at < end,
                Event.dedup_status.is_null(False),
            )
            .group_by(Event.dedup_status)
            .dicts()
        )
        for row in status_rows:
            st = row["dedup_status"]
            cnt = int(row["cnt"] or 0)
            if st == "pending":
                pending_count = cnt
            elif st == "skipped_low_quality":
                low_quality_count = cnt
            elif st == "failed":
                failed_count = cnt

        gate_uv_rows = (
            Event.select(
                Event.workflow,
                Event.source_id,
                Event.node_id,
                Event.gate_id,
                pw.fn.COUNT(pw.fn.DISTINCT(Event.visitor_id)).alias("uv"),
            )
            .where(
                Event.workflow.in_(ids),
                Event.direction == "in",
                Event.visitor_id.is_null(False),
                Event.occurred_at >= day_start,
                Event.occurred_at < end,
            )
            .group_by(Event.workflow, Event.source_id, Event.node_id, Event.gate_id)
            .dicts()
        )
        gate_uv_map = {
            (row["workflow"], row["source_id"], row["node_id"], row["gate_id"]): int(row["uv"] or 0)
            for row in gate_uv_rows
        }
        if gate_uv_map or cfg.enabled:
            for key, gate in gates.items():
                gate["unique_visitors"] = gate_uv_map.get(key, 0)

    # Previous day same-time-window UV
    prev_uv = 0
    if has_events:
        prev_rows = _day_uv_from_events(ids, previous_start, previous_end)
        prev_uv = len(prev_rows)
    if prev_uv == 0 and has_daily and previous_end >= (previous_start + day_seconds):
        prev_uv = len(_day_uv_from_rollup(ids, previous_start))

    # 7-day daily UV series
    daily_7d = []
    for offset in range(6, -1, -1):
        d_start = day_start - offset * day_seconds
        d_end = end if offset == 0 else d_start + day_seconds
        if offset == 0:
            uv_val = unique_visitors
        else:
            uv_val = len(_day_uv_from_rollup(ids, d_start)) if has_daily else 0
            if uv_val == 0 and has_events:
                uv_val = len(_day_uv_from_events(ids, d_start, d_end))
        daily_7d.append({
            "day_start": d_start,
            "unique_visitors": uv_val,
        })

    return {
        "enabled": bool(cfg.enabled),
        "model_name": runtime.get("active_bundle_name"),
        "model_contract": runtime.get("active_model_contract"),
        "unique_visitors": unique_visitors,
        "deduped_in_count": deduped_in_count,
        "repeat_entries": repeat_entries,
        "dedup_rate": dedup_rate,
        "coverage_rate": coverage_rate,
        "pending_count": pending_count,
        "low_quality_count": low_quality_count,
        "failed_count": failed_count,
        "previous_unique_visitors": prev_uv,
        "hours": hours_payload,
        "daily_7d": daily_7d,
    }


def _summarize_peak_occupancy(Event, workflow_ids, day_start, end, counts):
    entries = pw.fn.SUM(pw.Case(None, ((Event.direction == "in", 1),), 0))
    crossings = Event.select(
        Event.occurred_at, entries, pw.fn.COUNT(Event.event_id),
    ).where(
        Event.workflow.in_(workflow_ids), Event.occurred_at >= day_start, Event.occurred_at < end,
    ).group_by(Event.occurred_at).order_by(Event.occurred_at).tuples().iterator()

    hour_peaks = {}
    # Apply crossings with the same timestamp together, before checking for a new peak.
    for start, rows in groupby(crossings, lambda row: bucket_start_for(row[0])):
        entered = exited = peak = 0
        for _, in_count, total in rows:
            entered += in_count
            exited += total - in_count
            peak = max(peak, entered - exited)
        hour_peaks[start] = (entered, exited, peak)

    net = peak = 0
    peak_hour = None
    details_incomplete = False
    for start in sorted(bucket for bucket in counts if day_start <= bucket < end):
        entered = counts[start]["in_count"]
        exited = counts[start]["out_count"]
        detail_in, detail_out, hour_peak = hour_peaks.get(start, (0, 0, 0))
        if (detail_in, detail_out) != (entered, exited):
            details_incomplete = True
            hour_peak = entered - exited
        if net + hour_peak > peak:
            peak = net + hour_peak
            peak_hour = start
        net += entered - exited
    return {"count": peak, "hour_start": peak_hour, "details_incomplete": details_incomplete}


def summarize_people_flow(workflow_ids, day_start, end, *, include_dedup=True, include_peak=False):
    """Return hourly flow, gate totals, comparisons, and optionally the day's occupancy peak."""
    from app.core.database_models import PeopleCrossingEvent as Event
    from app.core.database_models import PeopleCrossingHourly as Hourly

    day_seconds = 24 * HOUR_SECONDS
    history_start = day_start - 6 * day_seconds
    previous_start = day_start - day_seconds
    previous_end = end - day_seconds
    week_start = day_start - 7 * day_seconds
    week_end = end - 7 * day_seconds
    counts = defaultdict(lambda: {"in_count": 0, "out_count": 0})
    gates = {}
    previous = {"in_count": 0, "out_count": 0}
    previous_week = {"in_count": 0, "out_count": 0}
    week_detail_start, week_detail_end = week_start, week_end
    week_boundary_count = 0

    def add_gate(row, in_count, out_count, timestamp):
        key = (row["workflow"], row["source_id"], row["node_id"], row["gate_id"])
        gate = gates.setdefault(key, {
            "workflow_id": key[0], "source_id": key[1], "node_id": key[2], "gate_id": key[3],
            "gate_name": "", "in_count": 0, "out_count": 0, "latest": -math.inf,
        })
        gate["in_count"] += in_count
        gate["out_count"] += out_count
        if timestamp >= gate["latest"]:
            gate["gate_name"] = row["gate_name"]
            gate["latest"] = timestamp

    def add_counts(target, in_count, out_count):
        target["in_count"] += in_count
        target["out_count"] += out_count

    def details(start, stop):
        return Event.select(
            Event.workflow, Event.source_id, Event.node_id, Event.gate_id, Event.gate_name,
            Event.occurred_at, Event.direction,
        ).where(
            Event.workflow.in_(workflow_ids), Event.occurred_at >= start, Event.occurred_at < stop,
        ).order_by(Event.occurred_at, Event.event_id).dicts().iterator()

    database = Event._meta.database
    if database.table_exists(Hourly._meta.table_name):
        full_end = bucket_start_for(end)
        previous_full_end = bucket_start_for(previous_end)
        week_detail_start = bucket_start_for(week_end)
        week_detail_end = week_detail_start + HOUR_SECONDS if week_detail_start < week_end else week_detail_start
        hourly = Hourly.select().where(Hourly.workflow.in_(workflow_ids))
        history = hourly.select(
            Hourly.bucket_start, pw.fn.SUM(Hourly.in_count).alias("in_count"),
            pw.fn.SUM(Hourly.out_count).alias("out_count"),
        ).where(
            ((Hourly.bucket_start >= history_start) & (Hourly.bucket_start < day_start))
            | ((Hourly.bucket_start >= week_start) & (Hourly.bucket_start < week_detail_end)),
        ).group_by(Hourly.bucket_start)
        for row in history.dicts().iterator():
            bucket = row["bucket_start"]
            in_count = int(row["in_count"])
            out_count = int(row["out_count"])
            if bucket < history_start:
                if bucket < week_detail_start:
                    add_counts(previous_week, in_count, out_count)
                else:
                    week_boundary_count = in_count + out_count
                continue
            add_counts(counts[bucket], in_count, out_count)
            if previous_start <= bucket < previous_full_end:
                add_counts(previous, in_count, out_count)

        for row in hourly.where(
            Hourly.bucket_start >= day_start, Hourly.bucket_start < full_end,
        ).dicts().iterator():
            add_counts(counts[row["bucket_start"]], row["in_count"], row["out_count"])
            add_gate(row, row["in_count"], row["out_count"], row["updated_at"])

        if previous_full_end < previous_end:
            for row in details(previous_full_end, previous_end):
                add_counts(previous, int(row["direction"] == "in"), int(row["direction"] == "out"))
        detail_start = full_end
    else:
        # Databases without the hourly projection still have crossing detail.
        detail_start = history_start

    if detail_start < end:
        for row in details(detail_start, end):
            timestamp = row["occurred_at"]
            in_count = int(row["direction"] == "in")
            out_count = int(row["direction"] == "out")
            add_counts(counts[bucket_start_for(timestamp)], in_count, out_count)
            if timestamp >= day_start:
                add_gate(row, in_count, out_count, timestamp)
            elif previous_start <= timestamp < previous_end:
                add_counts(previous, in_count, out_count)

    if week_detail_start < week_end:
        in_period = pw.fn.SUM(pw.Case(None, ((Event.occurred_at < week_end, 1),), 0)).alias("in_period")
        detail_counts = Event.select(Event.direction, in_period, pw.fn.COUNT(Event.event_id).alias("total")).where(
            Event.workflow.in_(workflow_ids),
            Event.occurred_at >= week_detail_start, Event.occurred_at < week_detail_end,
        ).group_by(Event.direction)
        detail_total = 0
        for row in detail_counts.dicts():
            previous_week[f'{row["direction"]}_count'] += int(row["in_period"])
            detail_total += int(row["total"])
        # Rollups retain full-hour totals after individual crossing times are purged.
        if detail_total < week_boundary_count:
            previous_week = None

    dedup_summary = None
    if include_dedup:
        total_day_in = sum(int(gate["in_count"]) for gate in gates.values())
        dedup_summary = _summarize_people_flow_dedup(workflow_ids, day_start, end, gates, total_day_in)

    for gate in gates.values():
        del gate["latest"]
    summary = {
        "hours": [{"start": start, **counts[start]} for start in sorted(counts)],
        "gates": [gates[key] for key in sorted(gates)],
        "previous": previous,
        "previous_week": previous_week,
        "dedup": dedup_summary,
    }
    if include_peak:
        summary["peak_occupancy"] = _summarize_peak_occupancy(Event, workflow_ids, day_start, end, counts)
    return summary


def summarize_people_flow_trend(workflow_ids, boundaries, end, *, include_unique=False):
    """Aggregate calendar intervals, estimating occupancy from hourly net flow within each day."""
    from app.core.database_models import (
        PeopleCrossingEvent as Event,
        PeopleCrossingHourly as Hourly,
        PeopleFlowVisitorWorkflowDaily as VisitorDaily,
    )

    start = boundaries[0]
    day_seconds = 24 * HOUR_SECONDS
    database = Event._meta.database
    values = [dict(in_count=0, out_count=0, occupancy=0) if bucket < end else None for bucket in boundaries[:-1]]
    if not workflow_ids or start >= end:
        return values

    def bucket_for(field, seconds):
        # All timestamps in these queries are at or after start. SQLite truncates positive casts.
        elapsed = (field - start) / float(seconds)
        ticks = elapsed.cast("INTEGER") if isinstance(database, pw.SqliteDatabase) else pw.fn.FLOOR(elapsed)
        return start + ticks * seconds

    has_details = database.table_exists(Event._meta.table_name)
    hourly_counts = {}
    detail_start = start
    if database.table_exists(Hourly._meta.table_name):
        detail_start = bucket_start_for(end)
        rollups = Hourly.select(
            Hourly.bucket_start, pw.fn.SUM(Hourly.in_count).alias("in_count"), pw.fn.SUM(Hourly.out_count).alias("out_count"),
        ).where(
            Hourly.workflow.in_(workflow_ids), Hourly.bucket_start >= start, Hourly.bucket_start < detail_start,
        ).group_by(Hourly.bucket_start)
        for row in rollups.dicts().iterator():
            hourly_counts[row["bucket_start"]] = [int(row["in_count"]), int(row["out_count"])]

    if has_details and detail_start < end:
        bucket = bucket_for(Event.occurred_at, HOUR_SECONDS)
        details = Event.select(bucket.alias("bucket_start"), Event.direction, pw.fn.COUNT(Event.event_id).alias("count")).where(
            Event.workflow.in_(workflow_ids), Event.occurred_at >= detail_start, Event.occurred_at < end,
        ).group_by(bucket, Event.direction)
        for row in details.dicts().iterator():
            counts = hourly_counts.setdefault(int(row["bucket_start"]), [0, 0])
            counts[0 if row["direction"] == "in" else 1] += int(row["count"])

    day = None
    net = 0
    for bucket, (entered, exited) in sorted(hourly_counts.items()):
        current_day = (bucket - start) // day_seconds
        if current_day != day:
            day, net = current_day, 0
        net += entered - exited
        totals = values[bisect_right(boundaries, bucket) - 1]
        totals["in_count"] += entered
        totals["out_count"] += exited
        totals["occupancy"] = max(totals["occupancy"], net)

    if include_unique:
        visitors = []
        if database.table_exists(VisitorDaily._meta.table_name):
            visitors.append(VisitorDaily.select(VisitorDaily.day_start.alias("start"), VisitorDaily.visitor_id).where(
                VisitorDaily.workflow.in_(workflow_ids), VisitorDaily.day_start >= start, VisitorDaily.day_start < end,
                VisitorDaily.in_count > 0, VisitorDaily.first_in_at < end,
            ))
        if has_details:
            visitors.append(Event.select(bucket_for(Event.occurred_at, day_seconds).alias("start"), Event.visitor_id).where(
                Event.workflow.in_(workflow_ids), Event.occurred_at >= start, Event.occurred_at < end,
                Event.direction == "in", Event.visitor_id.is_null(False),
            ))

        if visitors:
            # Count each visitor once per day across all selected workflows, including retained rollups.
            daily_visitors = (visitors[0].union(visitors[1]) if len(visitors) == 2 else visitors[0].distinct()).cte("daily_visitors")
            daily_counts = daily_visitors.select_from(
                daily_visitors.c.start, pw.fn.COUNT(daily_visitors.c.visitor_id).alias("count"),
            ).group_by(daily_visitors.c.start).bind(database)
            for row in daily_counts.dicts().iterator():
                totals = values[bisect_right(boundaries, int(row["start"])) - 1]
                totals["new_visitors"] = totals.get("new_visitors", 0) + int(row["count"])

    return values


def list_crossing_events(
    workflow_ids,
    start: float,
    end: float,
    *,
    direction: Optional[str] = None,
    limit: int = 36,
    offset: int = 0,
    only_unique: bool = False,
    visitor_id: Optional[str] = None,
    before: Optional[Tuple[float, str]] = None,
) -> Tuple[List[dict], int]:
    """Return a page of crossings (newest first, or chronological for visitor_id) and the full count."""
    from app.core.database_models import (
        PeopleCrossingEvent as Event,
        PeopleFlowVisitor as Visitor,
    )

    ids = list(workflow_ids or [])
    if not ids:
        return [], 0
    database = Event._meta.database
    if not database.table_exists(Event._meta.table_name):
        return [], 0

    conditions = (
        Event.workflow.in_(ids)
        & (Event.occurred_at >= float(start))
        & (Event.occurred_at < float(end))
    )
    if direction in ("in", "out"):
        conditions &= Event.direction == direction
    if visitor_id:
        conditions &= Event.visitor_id == str(visitor_id)

    clamped_limit = max(1, min(100, int(limit)))

    if only_unique and not visitor_id:
        unique_cond = conditions & Event.visitor_id.is_null(False)
        total = int(
            Event.select(pw.fn.COUNT(pw.fn.DISTINCT(Event.visitor_id)))
            .where(unique_cond)
            .scalar()
            or 0
        )
        if total == 0:
            return [], 0
        # Use window function (supported in SQLite 3.25+ and PostgreSQL) to select each visitor's first crossing.
        rn = pw.fn.ROW_NUMBER().over(
            partition_by=[Event.visitor_id],
            order_by=[Event.occurred_at.asc(), Event.event_id.asc()],
        ).alias("rn")
        ranked = (
            Event.select(
                Event.event_id,
                Event.workflow,
                Event.source_id,
                Event.node_id,
                Event.gate_id,
                Event.gate_name,
                Event.direction,
                Event.occurred_at,
                Event.track_id,
                Event.crop_path,
                Event.frame_path,
                Event.crop_bbox,
                Event.visitor_id,
                Event.dedup_status,
                Event.dedup_similarity,
                rn,
            )
            .where(unique_cond)
            .alias("ranked_crossings")
        )
        page_conditions = ranked.c.rn == 1
        if before is not None:
            # Select each visitor's representative before applying the page boundary.
            timestamp, event_id = before
            page_conditions &= (ranked.c.occurred_at < timestamp) | (
                (ranked.c.occurred_at == timestamp) & (ranked.c.event_id < event_id)
            )
        rows = list(
            Event.select(
                ranked.c.event_id,
                ranked.c.workflow_id.alias("workflow"),
                ranked.c.source_id,
                ranked.c.node_id,
                ranked.c.gate_id,
                ranked.c.gate_name,
                ranked.c.direction,
                ranked.c.occurred_at,
                ranked.c.track_id,
                ranked.c.crop_path,
                ranked.c.frame_path,
                ranked.c.crop_bbox,
                ranked.c.visitor_id,
                ranked.c.dedup_status,
                ranked.c.dedup_similarity,
            )
            .from_(ranked)
            .where(page_conditions)
            .order_by(ranked.c.occurred_at.desc(), ranked.c.event_id.desc())
            .limit(clamped_limit)
            .offset(offset)
            .dicts()
        )
    else:
        total = int(Event.select(Event.event_id).where(conditions).count())
        if total == 0:
            return [], 0
        page_conditions = conditions
        if before is not None:
            timestamp, event_id = before
            page_conditions &= (Event.occurred_at < timestamp) | (
                (Event.occurred_at == timestamp) & (Event.event_id < event_id)
            )
        order_clauses = (
            (Event.occurred_at.asc(), Event.event_id.asc())
            if visitor_id
            else (Event.occurred_at.desc(), Event.event_id.desc())
        )
        rows = list(
            Event.select(
                Event.event_id,
                Event.workflow,
                Event.source_id,
                Event.node_id,
                Event.gate_id,
                Event.gate_name,
                Event.direction,
                Event.occurred_at,
                Event.track_id,
                Event.crop_path,
                Event.frame_path,
                Event.crop_bbox,
                Event.visitor_id,
                Event.dedup_status,
                Event.dedup_similarity,
            )
            .where(page_conditions)
            .order_by(*order_clauses)
            .limit(clamped_limit)
            .offset(offset)
            .dicts()
        )

    # Batch-enrich visitor_seq, per-scope visit_seq, and visitor_in_count.
    visitor_ids = {row["visitor_id"] for row in rows if row.get("visitor_id")}
    visitor_seq_map: Dict[str, int] = {}
    visit_seq_by_event: Dict[str, int] = {}
    visitor_in_counts: Dict[str, int] = defaultdict(int)

    if visitor_ids:
        if database.table_exists(Visitor._meta.table_name):
            for vrow in (
                Visitor.select(Visitor.visitor_id, Visitor.visitor_seq)
                .where(Visitor.visitor_id.in_(list(visitor_ids)))
                .dicts()
            ):
                visitor_seq_map[vrow["visitor_id"]] = int(vrow["visitor_seq"])

        seq_counters: Dict[str, int] = defaultdict(int)
        for ev_row in (
            Event.select(Event.event_id, Event.visitor_id, Event.direction)
            .where(
                Event.workflow.in_(ids),
                Event.occurred_at >= float(start),
                Event.occurred_at < float(end),
                Event.visitor_id.in_(list(visitor_ids)),
            )
            .order_by(Event.occurred_at.asc(), Event.event_id.asc())
            .dicts()
        ):
            vid = ev_row["visitor_id"]
            if ev_row["direction"] == "in":
                visitor_in_counts[vid] += 1
                seq_counters[vid] += 1
                visit_seq_by_event[ev_row["event_id"]] = seq_counters[vid]
            else:
                # For 'out' events, associate the latest visit sequence (at least 1).
                visit_seq_by_event[ev_row["event_id"]] = max(1, seq_counters[vid])

    items = []
    for row in rows:
        bbox = parse_crossing_bbox(row.get("crop_bbox"))
        has_frame = bool(row.get("frame_path"))
        has_crop = bool(row.get("crop_path") or has_frame)
        vid = row.get("visitor_id")
        items.append({
            "event_id": row["event_id"],
            "workflow_id": row["workflow"],
            "source_id": row["source_id"],
            "node_id": row["node_id"],
            "gate_id": row["gate_id"],
            "gate_name": row["gate_name"],
            "direction": row["direction"],
            "occurred_at": row["occurred_at"],
            "track_id": row["track_id"],
            "has_crop": has_crop,
            "has_frame": has_frame,
            "bbox": bbox,
            "visitor_id": vid,
            "visitor_seq": visitor_seq_map.get(vid) if vid else None,
            "dedup_status": row.get("dedup_status"),
            "dedup_similarity": row.get("dedup_similarity"),
            "visit_seq": visit_seq_by_event.get(row["event_id"]) if vid else None,
            "visitor_in_count": visitor_in_counts.get(vid, 0) if vid else None,
        })
    return items, total


def _sweep_stale_crop_files(cutoff: float, *, base_dir: Optional[str] = None) -> None:
    root = _crop_root(base_dir)
    if not root.exists():
        return
    try:
        resolved_root = root.resolve()
        for entry in list(resolved_root.iterdir()):
            if entry.is_dir():
                for child in list(entry.iterdir()):
                    if not child.is_file():
                        continue
                    try:
                        if child.stat().st_mtime < cutoff:
                            child.unlink()
                    except OSError:
                        pass
                try:
                    entry.rmdir()
                except OSError:
                    pass
            elif entry.is_file():
                try:
                    if entry.stat().st_mtime < cutoff:
                        entry.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def purge_expired_dedup_embeddings(
    *,
    now: Optional[float] = None,
    embedding_retention_days: Optional[int] = None,
) -> int:
    """Purge expired ReID visitor embeddings and stale pending_embedding payloads."""
    from app.core.database_models import (
        PeopleCrossingEvent as Event,
        PeopleFlowVisitorEmbedding as Embedding,
    )
    from app.core.people_flow_dedup_config import get_people_flow_dedup_config

    now_ts = time.time() if now is None else float(now)
    if embedding_retention_days is None:
        retention = get_people_flow_dedup_config().embedding_retention_days
    else:
        retention = max(1, int(embedding_retention_days))

    dt_now = datetime.fromtimestamp(now_ts, REPORT_TIMEZONE)
    today_start = int(datetime.combine(dt_now.date(), datetime.min.time(), REPORT_TIMEZONE).timestamp())
    grace_days = 1 if (now_ts - today_start) < HOUR_SECONDS else 0
    cutoff_day_start = today_start - (max(1, retention) - 1 + grace_days) * 24 * HOUR_SECONDS

    removed_embeddings = 0
    database = Event._meta.database
    if database.table_exists(Embedding._meta.table_name):
        removed_embeddings = int(
            Embedding.delete()
            .where(Embedding.day_start < cutoff_day_start)
            .execute()
        )
    if database.table_exists(Event._meta.table_name):
        stale_cutoff = now_ts - 24 * HOUR_SECONDS
        (
            Event.update(
                pending_embedding=None,
                pending_embedding_contract=None,
            )
            .where(
                Event.pending_embedding.is_null(False)
                & (Event.occurred_at < stale_cutoff)
            )
            .execute()
        )
    return removed_embeddings


def cleanup_expired_crossings(
    retention_days: int,
    *,
    now: Optional[float] = None,
    batch_size: int = 2000,
    crop_base_dir: Optional[str] = None,
    embedding_retention_days: Optional[int] = None,
) -> int:
    """Purge expired raw crossing details, visitor embeddings, and crop images while preserving rollups."""
    from app.core.database_models import (
        PeopleCrossingEvent as Event,
        PeopleFlowVisitor as Visitor,
    )

    now_ts = time.time() if now is None else float(now)
    # Always run biometric embedding TTL purge even if event detail retention is disabled.
    try:
        purge_expired_dedup_embeddings(
            now=now_ts,
            embedding_retention_days=embedding_retention_days,
        )
    except Exception as exc:
        logger.debug("清理过期客流去重特征向量失败: %s", exc)

    days = int(retention_days or 0)
    if days <= 0:
        return 0
    database = Event._meta.database
    if not database.table_exists(Event._meta.table_name):
        return 0

    # Align down to a full hour boundary so partial-hour boundary queries remain intact.
    cutoff = float(math.floor((now_ts - days * 86400.0) / HOUR_SECONDS) * HOUR_SECONDS)
    limit = max(1, int(batch_size))
    removed = 0
    while True:
        crop_paths: List[str] = []
        frame_paths: List[str] = []
        with database.atomic():
            rows = list(
                Event.select(Event.event_id, Event.crop_path, Event.frame_path)
                .where(Event.occurred_at < cutoff)
                .limit(limit)
            )
            if not rows:
                break
            ids = [row.event_id for row in rows]
            crop_paths = [row.crop_path for row in rows if row.crop_path]
            frame_paths = [row.frame_path for row in rows if row.frame_path]
            deleted = Event.delete().where(Event.event_id.in_(ids)).execute()
            removed += int(deleted)
        for crop_path in crop_paths:
            remove_crossing_crop(crop_path, base_dir=crop_base_dir)
        if frame_paths:
            unique_frames = set(frame_paths)
            still_referenced = {
                row.frame_path
                for row in Event.select(Event.frame_path)
                .where(Event.frame_path.in_(list(unique_frames)))
            }
            for frame_path in unique_frames - still_referenced:
                remove_crossing_crop(frame_path, base_dir=crop_base_dir)
        if len(ids) < limit:
            break
    if database.table_exists(Visitor._meta.table_name):
        Visitor.delete().where(Visitor.day_start < int(cutoff)).execute()
    _sweep_stale_crop_files(cutoff, base_dir=crop_base_dir)
    return removed


class PeopleCrossingWriter:
    """Non-blocking background batch writer with reconnect-safe exponential backoff."""

    _BACKOFF_SECONDS = (0.2, 0.5, 1.0, 2.0, 5.0)

    def __init__(
        self,
        workflow_id: int,
        source_id: int,
        *,
        max_queue_size: int = 10000,
        max_pending_frames: int = 32,
        batch_size: int = 200,
        flush_interval: float = 0.2,
        writer_fn: Optional[Callable[[int, int, str, List[dict]], object]] = None,
        backoff_seconds: Optional[Tuple[float, ...]] = None,
    ) -> None:
        self.workflow_id = int(workflow_id)
        self.source_id = int(source_id)
        self.max_queue_size = max(1, int(max_queue_size))
        self.max_pending_frames = max(1, int(max_pending_frames))
        self.batch_size = max(1, int(batch_size))
        self.flush_interval = max(0.01, float(flush_interval))
        self._writer_fn = writer_fn or persist_crossings
        self._backoff = tuple(backoff_seconds) if backoff_seconds is not None else self._BACKOFF_SECONDS

        self._cond = threading.Condition()
        self._queue: deque = deque()  # items: (node_id, event_dict)
        self._pending_frame_refs: deque = deque()
        self._in_flight: int = 0
        self._flush_requested = False
        self._stop_requested = False
        self._thread: Optional[threading.Thread] = None

        self._persisted_events = 0
        self._failed_batches = 0
        self._dropped_events = 0
        self._last_drop_log_at = 0.0
        self._dedup_enabled_cached = False
        self._dedup_enabled_checked_at = 0.0

    def _is_dedup_enabled(self) -> bool:
        now = time.monotonic()
        if (now - self._dedup_enabled_checked_at) < 5.0:
            return self._dedup_enabled_cached
        self._dedup_enabled_checked_at = now
        try:
            from app.core.people_flow_dedup_config import get_people_flow_dedup_config

            self._dedup_enabled_cached = bool(get_people_flow_dedup_config().enabled)
        except Exception:
            self._dedup_enabled_cached = False
        return self._dedup_enabled_cached

    def _ensure_started_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_requested = False
        self._thread = threading.Thread(
            target=self._run,
            name=f"workflow-{self.workflow_id}-people-count-writer",
            daemon=True,
        )
        self._thread.start()

    def _track_frame_ref_locked(self, frame_ref: Optional[dict]) -> None:
        if not isinstance(frame_ref, dict) or frame_ref.get("bgr") is None or frame_ref.get("_tracked"):
            return
        frame_ref["_tracked"] = True
        while self._pending_frame_refs and self._pending_frame_refs[0].get("bgr") is None:
            self._pending_frame_refs.popleft()
        while len(self._pending_frame_refs) >= self.max_pending_frames:
            oldest = self._pending_frame_refs.popleft()
            oldest["bgr"] = None
        self._pending_frame_refs.append(frame_ref)

    def enqueue(self, node_id: str, events: Iterable[dict]) -> int:
        items = [dict(event) for event in (events or [])]
        if not items:
            return 0
        dropped_now = 0
        with self._cond:
            if self._stop_requested:
                logger.warning(
                    "[Workflow-%s] 客流写入器已停止，跳过入队 %d 条穿越事件",
                    self.workflow_id,
                    len(items),
                )
                return 0
            for item in items:
                self._track_frame_ref_locked(item.get("_frame_ref"))
                if len(self._queue) >= self.max_queue_size:
                    self._queue.popleft()
                    self._dropped_events += 1
                    dropped_now += 1
                self._queue.append((node_id, item))
            self._ensure_started_locked()
            self._cond.notify_all()
        if dropped_now:
            now = time.monotonic()
            if now - self._last_drop_log_at >= 10.0:
                self._last_drop_log_at = now
                logger.warning(
                    "[Workflow-%s] 客流异步写入队列已满(%d)，累计丢弃 %d 条最旧事件",
                    self.workflow_id,
                    self.max_queue_size,
                    self._dropped_events,
                )
        return len(items)

    def stats(self) -> Dict[str, int]:
        with self._cond:
            return {
                "queued_events": len(self._queue) + self._in_flight,
                "persisted_events": self._persisted_events,
                "failed_batches": self._failed_batches,
                "dropped_events": self._dropped_events,
            }

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            self._flush_requested = True
            self._cond.notify_all()
            while self._queue or self._in_flight > 0:
                if self._thread is None or not self._thread.is_alive():
                    self._flush_requested = False
                    return not self._queue and self._in_flight == 0
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=min(remaining, 0.1))
            self._flush_requested = False
            return True

    def stop(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            self._stop_requested = True
            self._cond.notify_all()
            thread = self._thread
        if thread is None:
            return True
        remaining = max(0.0, deadline - time.monotonic())
        thread.join(timeout=remaining)
        with self._cond:
            drained = not self._queue and self._in_flight == 0
        return drained and not thread.is_alive()

    def _take_batch_locked(self) -> List[Tuple[str, dict]]:
        batch: List[Tuple[str, dict]] = []
        while self._queue and len(batch) < self.batch_size:
            batch.append(self._queue.popleft())
        self._in_flight = len(batch)
        return batch

    def _materialize_crops(self, node_events: List[dict]) -> None:
        dedup_enabled = self._is_dedup_enabled()
        encode_fp16 = None
        if dedup_enabled:
            try:
                from app.core.people_flow_dedup import encode_embedding_fp16
                encode_fp16 = encode_embedding_fp16
            except Exception:
                encode_fp16 = None

        for event in node_events:
            raw_embedding = event.pop("_reid_embedding", None)
            raw_contract = event.pop("_reid_model_contract", None)
            if dedup_enabled:
                event.setdefault("dedup_status", "pending")
                if raw_embedding is not None and raw_contract and encode_fp16 is not None:
                    encoded = encode_fp16(raw_embedding)
                    if encoded is not None:
                        event["pending_embedding"] = encoded
                        event["pending_embedding_contract"] = str(raw_contract)

            frame_ref = event.pop("_frame_ref", None)
            if isinstance(frame_ref, dict) and not event.get("frame_path"):
                existing_path = frame_ref.get("frame_path")
                if existing_path:
                    event["frame_path"] = existing_path
                else:
                    frame_bgr = frame_ref.get("bgr")
                    frame_ref["bgr"] = None
                    if frame_bgr is not None:
                        try:
                            rel_path = save_crossing_frame(
                                frame_bgr,
                                frame_ref.get("frame_key") or event.get("event_id", ""),
                                frame_ref.get("occurred_at") or event.get("occurred_at"),
                            )
                            if rel_path:
                                frame_ref["frame_path"] = rel_path
                                event["frame_path"] = rel_path
                        except Exception as exc:
                            logger.debug(
                                "[Workflow-%s] 保存客流穿越原帧大图异常(event_id=%s): %s",
                                self.workflow_id,
                                event.get("event_id"),
                                exc,
                            )

            crop_bgr = event.pop("_crop_bgr", None)
            if crop_bgr is None or event.get("crop_path"):
                continue
            try:
                rel_path = save_crossing_crop(
                    crop_bgr,
                    event.get("event_id", ""),
                    event.get("occurred_at"),
                )
                if rel_path:
                    event["crop_path"] = rel_path
            except Exception as exc:
                logger.debug(
                    "[Workflow-%s] 保存客流穿越抓拍小图异常(event_id=%s): %s",
                    self.workflow_id,
                    event.get("event_id"),
                    exc,
                )

    def _write_batch_with_retry(self, batch: List[Tuple[str, dict]]) -> bool:
        grouped: Dict[str, List[dict]] = defaultdict(list)
        for node_id, event in batch:
            grouped[node_id].append(event)

        pending_nodes = list(grouped.items())
        attempt = 0
        while pending_nodes:
            node_id, node_events = pending_nodes[0]
            self._materialize_crops(node_events)
            try:
                self._writer_fn(self.workflow_id, self.source_id, node_id, node_events)
                pending_nodes.pop(0)
                attempt = 0
                with self._cond:
                    self._persisted_events += len(node_events)
                    self._in_flight = max(0, self._in_flight - len(node_events))
            except Exception as exc:
                with self._cond:
                    self._failed_batches += 1
                    stopping = self._stop_requested
                # Release possibly broken PostgreSQL connection so next retry reconnects cleanly.
                try:
                    from app.core.database_models import close_database_connection
                    close_database_connection()
                except Exception:
                    pass
                delay = self._backoff[min(attempt, len(self._backoff) - 1)]
                attempt += 1
                logger.warning(
                    "[Workflow-%s] 客流穿越事件异步落库失败(node=%s, count=%d, attempt=%d): %s; %.1fs 后重试",
                    self.workflow_id,
                    node_id,
                    len(node_events),
                    attempt,
                    exc,
                    delay,
                )
                if stopping and attempt >= 3:
                    # On shutdown, put unwritten items back so stats reflect undrained events.
                    with self._cond:
                        for remaining_node, remaining_events in reversed(pending_nodes):
                            for ev in reversed(remaining_events):
                                self._queue.appendleft((remaining_node, ev))
                        self._in_flight = 0
                        self._cond.notify_all()
                    return False
                with self._cond:
                    self._cond.wait(timeout=delay)
        with self._cond:
            self._in_flight = 0
            self._cond.notify_all()
        return True

    def _run(self) -> None:
        try:
            while True:
                with self._cond:
                    while not self._queue and not self._stop_requested:
                        self._cond.wait(timeout=self.flush_interval)
                    if not self._queue and self._stop_requested:
                        break
                    # Brief coalesce window when queue is small and neither flush nor stop is pending.
                    if not self._stop_requested and not self._flush_requested and len(self._queue) < self.batch_size:
                        self._cond.wait(timeout=self.flush_interval)
                    batch = self._take_batch_locked()
                if not batch:
                    continue
                ok = self._write_batch_with_retry(batch)
                if not ok:
                    break
        finally:
            try:
                from app.core.database_models import close_database_connection
                close_database_connection()
            except Exception:
                pass
            with self._cond:
                self._cond.notify_all()
