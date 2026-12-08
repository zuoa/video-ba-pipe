"""数据库持久化的视频解码策略配置。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from app import logger
from app.config import ANALYSIS_TARGET_FPS, DECODE_KEYFRAMES_ONLY
from app.core.database_models import SystemSetting


VIDEO_DECODE_SETTING_KEY = "video_decode_config"
VIDEO_DECODE_CONFIG_REFRESH_SECONDS = 5.0
VIDEO_ANALYSIS_SAMPLE_SECONDS = 5.0
VIDEO_ANALYSIS_STATUS_PREFIX = "VIDEO_ANALYSIS_STATUS:"


@dataclass(frozen=True)
class VideoDecodeConfig:
    decode_keyframes_only: bool = DECODE_KEYFRAMES_ONLY
    # None inherits the deployment default. Zero follows each source's cap.
    analysis_target_fps: Optional[int] = None

    def analysis_fps_for_source(self, source_fps: int) -> int:
        source_fps = max(1, int(source_fps))
        if self.analysis_target_fps == 0:
            return source_fps
        target = self.analysis_target_fps or max(1, ANALYSIS_TARGET_FPS)
        return min(source_fps, target)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_video_decode_config(
    data: Optional[Dict[str, Any]],
) -> VideoDecodeConfig:
    data = data if isinstance(data, dict) else {}
    value = data.get("decode_keyframes_only", DECODE_KEYFRAMES_ONLY)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            value = True
        elif normalized in {"false", "0", "no", "off", ""}:
            value = False
        else:
            value = DECODE_KEYFRAMES_ONLY
    fps = data.get("analysis_target_fps")
    if type(fps) is not int or fps < 0:
        fps = None
    return VideoDecodeConfig(decode_keyframes_only=bool(value), analysis_target_fps=fps)


def load_video_decode_config(
    *,
    log_failure: bool = True,
) -> Tuple[VideoDecodeConfig, str, bool]:
    """返回配置、来源（database/environment）以及数据库是否可用。"""
    fallback = VideoDecodeConfig()
    try:
        record = SystemSetting.get_or_none(
            SystemSetting.key == VIDEO_DECODE_SETTING_KEY
        )
        if not record or not record.value:
            return fallback, "environment", True
        return normalize_video_decode_config(json.loads(record.value)), "database", True
    except Exception as exc:
        if log_failure:
            logger.warning(f"读取视频解码配置失败，使用环境变量默认值: {exc}")
        return fallback, "environment", False


def get_video_decode_config() -> VideoDecodeConfig:
    config, _source, _database_available = load_video_decode_config()
    return config


def save_video_decode_config(
    data: Optional[Dict[str, Any]],
    updated_by: str = "system",
) -> VideoDecodeConfig:
    if not isinstance(data, dict):
        raise ValueError("配置必须是 JSON 对象")
    value = data.get("decode_keyframes_only")
    if not isinstance(value, bool):
        raise ValueError("仅解码关键帧必须是布尔值")
    fps = data.get("analysis_target_fps")
    if fps is not None and (type(fps) is not int or fps < 0):
        raise ValueError("分析帧率上限必须是非负整数或 null")

    record, _ = SystemSetting.get_or_create(
        key=VIDEO_DECODE_SETTING_KEY,
        defaults={
            "value": "",
            "description": "视频解码策略配置",
            "updated_at": datetime.now(),
            "updated_by": updated_by,
        },
    )
    # Clients from older releases save only the keyframe policy.
    if "analysis_target_fps" not in data:
        try:
            fps = normalize_video_decode_config(json.loads(record.value or "{}")).analysis_target_fps
        except (TypeError, ValueError):
            fps = None
    config = VideoDecodeConfig(decode_keyframes_only=value, analysis_target_fps=fps)
    record.value = json.dumps(
        {key: value for key, value in config.to_dict().items() if value is not None},
        ensure_ascii=False,
    )
    record.description = "视频解码策略配置"
    record.updated_at = datetime.now()
    record.updated_by = updated_by
    record.save()
    return config
