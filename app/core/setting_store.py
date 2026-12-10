"""Shared coercion helpers and SystemSetting JSON persistence utilities."""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any, Dict, Optional

from app.core.database_models import SystemSetting

_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off", ""})


def coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_STRINGS:
            return True
        if normalized in _FALSE_STRINGS:
            return False
    return default if value is None else bool(value)


def coerce_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return min(maximum, max(minimum, parsed))


def coerce_float(
    value: Any,
    default: float,
    minimum: float,
    maximum: float,
    *,
    ndigits: Optional[int] = None,
) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if not math.isfinite(parsed):
        parsed = default
    clamped = min(maximum, max(minimum, parsed))
    return round(clamped, ndigits) if ndigits is not None else clamped


def load_json_setting(key: str) -> Optional[Dict[str, Any]]:
    record = SystemSetting.get_or_none(SystemSetting.key == key)
    if record and record.value:
        data = json.loads(record.value)
        if isinstance(data, dict):
            return data
    return None


def upsert_json_setting(
    key: str,
    payload: Dict[str, Any],
    *,
    description: str,
    updated_by: str = "system",
) -> None:
    now = datetime.now()
    serialized = json.dumps(payload, ensure_ascii=False)
    record, _ = SystemSetting.get_or_create(
        key=key,
        defaults={
            "value": serialized,
            "description": description,
            "updated_at": now,
            "updated_by": updated_by,
        },
    )
    record.value = serialized
    record.description = description
    record.updated_at = now
    record.updated_by = updated_by
    record.save()
