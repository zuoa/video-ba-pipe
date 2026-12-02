"""数据库持久化的客流 ReID 去重配置、运行状态与重算请求。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
import math
import time
from typing import Any, Dict, Optional, Tuple

from app import logger
from app.core.database_models import SystemSetting
from app.core.reid_inference import SUPPORTED_REID_RUNTIMES


PEOPLE_FLOW_DEDUP_CONFIG_KEY = "people_flow_dedup_config"
PEOPLE_FLOW_DEDUP_STATUS_KEY = "people_flow_dedup_status"
PEOPLE_FLOW_DEDUP_RECOMPUTE_KEY = "people_flow_dedup_recompute_request"

MIN_SIMILARITY_THRESHOLD = 0.30
MAX_SIMILARITY_THRESHOLD = 0.98
DEFAULT_SAME_CAMERA_THRESHOLD = 0.72
DEFAULT_CROSS_CAMERA_THRESHOLD = 0.65
MIN_CROP_HEIGHT = 24
MAX_CROP_HEIGHT = 256
DEFAULT_MIN_CROP_HEIGHT = 48
MIN_CROSS_CAMERA_SECONDS = 0.0
MAX_CROSS_CAMERA_SECONDS = 60.0
DEFAULT_MIN_CROSS_CAMERA_SECONDS = 2.0
MIN_EMBEDDING_RETENTION_DAYS = 1
MAX_EMBEDDING_RETENTION_DAYS = 7
DEFAULT_EMBEDDING_RETENTION_DAYS = 1
VALID_DEDUP_BACKENDS = ("auto",) + tuple(SUPPORTED_REID_RUNTIMES)


@dataclass(frozen=True)
class PeopleFlowDedupConfig:
    enabled: bool = False
    model_bundle_id: Optional[int] = None
    reid_backend: str = "auto"
    same_camera_threshold: float = DEFAULT_SAME_CAMERA_THRESHOLD
    cross_camera_threshold: float = DEFAULT_CROSS_CAMERA_THRESHOLD
    min_crop_height: int = DEFAULT_MIN_CROP_HEIGHT
    min_cross_camera_seconds: float = DEFAULT_MIN_CROSS_CAMERA_SECONDS
    embedding_retention_days: int = DEFAULT_EMBEDDING_RETENTION_DAYS

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _safe_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off", ""}:
            return False
    if value is None:
        return default
    return bool(value)


def _safe_optional_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else None


def _safe_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return min(maximum, max(minimum, parsed))


def _safe_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if not math.isfinite(parsed):
        parsed = default
    return round(min(maximum, max(minimum, parsed)), 4)


def normalize_people_flow_dedup_config(
    data: Optional[Dict[str, Any]],
) -> PeopleFlowDedupConfig:
    defaults = PeopleFlowDedupConfig()
    raw = data if isinstance(data, dict) else {}

    backend = str(raw.get("reid_backend") or defaults.reid_backend).strip().lower()
    if backend not in VALID_DEDUP_BACKENDS:
        backend = defaults.reid_backend

    same_thresh = _safe_float(
        raw.get("same_camera_threshold"),
        defaults.same_camera_threshold,
        MIN_SIMILARITY_THRESHOLD,
        MAX_SIMILARITY_THRESHOLD,
    )
    cross_thresh = _safe_float(
        raw.get("cross_camera_threshold"),
        defaults.cross_camera_threshold,
        MIN_SIMILARITY_THRESHOLD,
        MAX_SIMILARITY_THRESHOLD,
    )
    if cross_thresh > same_thresh:
        cross_thresh = same_thresh

    return PeopleFlowDedupConfig(
        enabled=_safe_bool(raw.get("enabled"), defaults.enabled),
        model_bundle_id=_safe_optional_int(raw.get("model_bundle_id"), defaults.model_bundle_id),
        reid_backend=backend,
        same_camera_threshold=same_thresh,
        cross_camera_threshold=cross_thresh,
        min_crop_height=_safe_int(
            raw.get("min_crop_height"),
            defaults.min_crop_height,
            MIN_CROP_HEIGHT,
            MAX_CROP_HEIGHT,
        ),
        min_cross_camera_seconds=_safe_float(
            raw.get("min_cross_camera_seconds"),
            defaults.min_cross_camera_seconds,
            MIN_CROSS_CAMERA_SECONDS,
            MAX_CROSS_CAMERA_SECONDS,
        ),
        embedding_retention_days=_safe_int(
            raw.get("embedding_retention_days"),
            defaults.embedding_retention_days,
            MIN_EMBEDDING_RETENTION_DAYS,
            MAX_EMBEDDING_RETENTION_DAYS,
        ),
    )


def validate_people_flow_dedup_payload(
    payload: Dict[str, Any],
    base: Optional[PeopleFlowDedupConfig] = None,
) -> Tuple[Optional[PeopleFlowDedupConfig], Optional[str]]:
    if not isinstance(payload, dict):
        return None, "去重配置必须为对象"

    current = base or get_people_flow_dedup_config()
    merged = current.to_dict()

    if "enabled" in payload:
        if not isinstance(payload["enabled"], bool):
            return None, "enabled 必须为布尔值"
        merged["enabled"] = payload["enabled"]

    if "model_bundle_id" in payload:
        val = payload["model_bundle_id"]
        if val is None or val == "":
            merged["model_bundle_id"] = None
        else:
            try:
                parsed_id = int(val)
                if parsed_id <= 0:
                    raise ValueError()
            except (TypeError, ValueError):
                return None, "model_bundle_id 必须为正整数或 null"
            merged["model_bundle_id"] = parsed_id

    if "reid_backend" in payload:
        backend = str(payload["reid_backend"] or "").strip().lower()
        if backend not in VALID_DEDUP_BACKENDS:
            return None, f"不支持的推理后端: {backend}"
        merged["reid_backend"] = backend

    for field_name, label in (
        ("same_camera_threshold", "同机位阈值"),
        ("cross_camera_threshold", "跨机位阈值"),
    ):
        if field_name in payload:
            try:
                value = float(payload[field_name])
            except (TypeError, ValueError):
                return None, f"{label}必须为数字"
            if not math.isfinite(value) or not (MIN_SIMILARITY_THRESHOLD <= value <= MAX_SIMILARITY_THRESHOLD):
                return None, f"{label}必须在 {MIN_SIMILARITY_THRESHOLD} 至 {MAX_SIMILARITY_THRESHOLD} 之间"
            merged[field_name] = round(value, 4)

    if merged["cross_camera_threshold"] > merged["same_camera_threshold"]:
        return None, "跨机位阈值不能大于同机位阈值"

    if "min_crop_height" in payload:
        try:
            height = int(payload["min_crop_height"])
        except (TypeError, ValueError):
            return None, "最小行人框高度必须为整数"
        if not (MIN_CROP_HEIGHT <= height <= MAX_CROP_HEIGHT):
            return None, f"最小行人框高度必须在 {MIN_CROP_HEIGHT} 至 {MAX_CROP_HEIGHT} 像素之间"
        merged["min_crop_height"] = height

    if "min_cross_camera_seconds" in payload:
        try:
            seconds = float(payload["min_cross_camera_seconds"])
        except (TypeError, ValueError):
            return None, "跨机位最小通行间隔必须为数字"
        if not math.isfinite(seconds) or not (MIN_CROSS_CAMERA_SECONDS <= seconds <= MAX_CROSS_CAMERA_SECONDS):
            return None, f"跨机位最小通行间隔必须在 {MIN_CROSS_CAMERA_SECONDS:g} 至 {MAX_CROSS_CAMERA_SECONDS:g} 秒之间"
        merged["min_cross_camera_seconds"] = round(seconds, 2)

    if "embedding_retention_days" in payload:
        try:
            days = int(payload["embedding_retention_days"])
        except (TypeError, ValueError):
            return None, "特征向量留存天数必须为整数"
        if not (MIN_EMBEDDING_RETENTION_DAYS <= days <= MAX_EMBEDDING_RETENTION_DAYS):
            return None, f"特征向量留存天数必须在 {MIN_EMBEDDING_RETENTION_DAYS} 至 {MAX_EMBEDDING_RETENTION_DAYS} 天之间"
        merged["embedding_retention_days"] = days

    return normalize_people_flow_dedup_config(merged), None


def _upsert_system_setting(key: str, payload: Dict[str, Any], description: str, updated_by: str) -> None:
    now = datetime.now()
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    SystemSetting.insert(
        key=key,
        value=serialized,
        description=description,
        updated_at=now,
        updated_by=updated_by or "system",
    ).on_conflict(
        conflict_target=[SystemSetting.key],
        update={
            SystemSetting.value: serialized,
            SystemSetting.updated_at: now,
            SystemSetting.updated_by: updated_by or "system",
        },
    ).execute()


def _read_system_json(key: str) -> Optional[Dict[str, Any]]:
    database = SystemSetting._meta.database
    if not database.table_exists(SystemSetting._meta.table_name):
        return None
    record = SystemSetting.get_or_none(SystemSetting.key == key)
    if record is None or not record.value:
        return None
    try:
        parsed = json.loads(record.value)
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None


def get_people_flow_dedup_config() -> PeopleFlowDedupConfig:
    try:
        data = _read_system_json(PEOPLE_FLOW_DEDUP_CONFIG_KEY)
        return normalize_people_flow_dedup_config(data)
    except Exception as exc:
        logger.debug("读取客流去重配置失败，使用默认值: %s", exc)
        return PeopleFlowDedupConfig()


def save_people_flow_dedup_config(
    config: PeopleFlowDedupConfig,
    *,
    updated_by: str = "admin",
) -> PeopleFlowDedupConfig:
    normalized = normalize_people_flow_dedup_config(config.to_dict())
    _upsert_system_setting(
        PEOPLE_FLOW_DEDUP_CONFIG_KEY,
        normalized.to_dict(),
        "客流 ReID 去重配置",
        updated_by,
    )
    return normalized


def publish_people_flow_dedup_status(status: Dict[str, Any]) -> None:
    payload = dict(status or {})
    payload["updated_at"] = time.time()
    try:
        database = SystemSetting._meta.database
        if not database.table_exists(SystemSetting._meta.table_name):
            return
        _upsert_system_setting(
            PEOPLE_FLOW_DEDUP_STATUS_KEY,
            payload,
            "客流 ReID 去重工作线程运行状态",
            "worker",
        )
    except Exception as exc:
        logger.debug("发布客流去重运行状态失败: %s", exc)


def get_people_flow_dedup_status(*, stale_seconds: float = 30.0) -> Dict[str, Any]:
    raw = None
    try:
        raw = _read_system_json(PEOPLE_FLOW_DEDUP_STATUS_KEY)
    except Exception as exc:
        logger.debug("读取客流去重运行状态失败: %s", exc)
    updated_at = float(raw.get("updated_at") or 0.0) if raw else 0.0
    alive = bool(raw and updated_at > 0 and (time.time() - updated_at) <= stale_seconds)
    return {
        "worker_alive": alive,
        "active_bundle_id": raw.get("active_bundle_id") if raw else None,
        "active_bundle_name": raw.get("active_bundle_name") if raw else None,
        "active_model_contract": raw.get("active_model_contract") if raw else None,
        "active_backend": raw.get("active_backend") if raw else None,
        "pending_count": int(raw.get("pending_count") or 0) if raw else 0,
        "recomputing_date": raw.get("recomputing_date") if raw else None,
        "last_error": raw.get("last_error") if raw else None,
        "updated_at": updated_at or None,
    }


def publish_dedup_recompute_signal(day_key: str, *, requested_by: str = "admin") -> Dict[str, Any]:
    payload = {
        "day_key": str(day_key),
        "requested_at": time.time(),
        "requested_by": requested_by or "admin",
    }
    _upsert_system_setting(
        PEOPLE_FLOW_DEDUP_RECOMPUTE_KEY,
        payload,
        "客流去重重算触发信号",
        requested_by or "admin",
    )
    return payload


def read_dedup_recompute_signal() -> Optional[Dict[str, Any]]:
    try:
        return _read_system_json(PEOPLE_FLOW_DEDUP_RECOMPUTE_KEY)
    except Exception:
        return None
