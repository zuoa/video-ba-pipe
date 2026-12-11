"""Video source type normalization, V4L2 device validation, and source config helpers."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, Optional

VIDEO_SOURCE_TYPES = ("rtsp", "v4l2", "http_flv", "hls", "file")

_SOURCE_TYPE_ALIASES = {
    "rtsp": "rtsp",
    "rtsps": "rtsp",
    "v4l2": "v4l2",
    "local_device": "v4l2",
    "local-device": "v4l2",
    "device": "v4l2",
    "hdmi": "v4l2",
    "hdmi_in": "v4l2",
    "hdmi-in": "v4l2",
    "mipi": "v4l2",
    "mipi_csi": "v4l2",
    "mipi-csi": "v4l2",
    "usb": "v4l2",
    "uvc": "v4l2",
    "http_flv": "http_flv",
    "http-flv": "http_flv",
    "flv": "http_flv",
    "hls": "hls",
    "m3u8": "hls",
    "file": "file",
}

V4L2_CAPTURE_BACKENDS = ("auto", "v4l2_mmap", "ffmpeg_v4l2")
V4L2_INPUT_PIXEL_FORMATS = (
    "auto",
    "nv12",
    "nv21",
    "yuyv",
    "uyvy",
    "bgr24",
    "rgb24",
    "nv16",
    "nv24",
    "yuv420p",
    "mjpeg",
)

_V4L2_PIXEL_FORMAT_ALIASES = {
    "": "auto",
    "auto": "auto",
    "nv12": "nv12",
    "nv21": "nv21",
    "yuyv": "yuyv",
    "yuyv422": "yuyv",
    "yuy2": "yuyv",
    "uyvy": "uyvy",
    "uyvy422": "uyvy",
    "bgr": "bgr24",
    "bgr3": "bgr24",
    "bgr24": "bgr24",
    "rgb": "rgb24",
    "rgb3": "rgb24",
    "rgb24": "rgb24",
    "nv16": "nv16",
    "nv24": "nv24",
    "yu12": "yuv420p",
    "i420": "yuv420p",
    "yuv420": "yuv420p",
    "yuv420p": "yuv420p",
    "mjpg": "mjpeg",
    "mjpeg": "mjpeg",
    "jpeg": "mjpeg",
}

_V4L2_DEVICE_PATH_RE = re.compile(
    r"^/dev/(?:video[0-9A-Za-z_-]+|v4l/by-(?:path|id)/[0-9A-Za-z._:@+-]+)$"
)


def normalize_video_source_type(
    source_type: Any,
    *,
    allow_none: bool = False,
) -> Optional[str]:
    raw = str(source_type or "").strip().lower()
    if not raw:
        if allow_none:
            return None
        raise ValueError("source_type 不能为空")
    resolved = _SOURCE_TYPE_ALIASES.get(raw)
    if resolved is None:
        raise ValueError(
            f"不支持的视频源类型: {source_type}（支持: {', '.join(VIDEO_SOURCE_TYPES)}）"
        )
    return resolved


def is_v4l2_device_path(path: Any) -> bool:
    text = str(path or "").strip()
    return bool(text and (text.startswith("/dev/video") or text.startswith("/dev/v4l/")))


def validate_v4l2_device_path(path: Any) -> str:
    text = str(path or "").strip()
    if not text:
        raise ValueError("本地视频设备路径不能为空")
    if ".." in text or "\x00" in text:
        raise ValueError("本地视频设备路径不合法")
    if not _V4L2_DEVICE_PATH_RE.fullmatch(text):
        raise ValueError(
            "本地视频设备路径格式无效，仅支持 /dev/video* 或 /dev/v4l/by-path/*、/dev/v4l/by-id/*"
        )
    return text


def canonicalize_v4l2_device_path(path: Any) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    try:
        return os.path.realpath(text)
    except OSError:
        return text


def infer_video_source_type(
    source_url: Any,
    explicit_type: Any = None,
) -> str:
    normalized = normalize_video_source_type(explicit_type, allow_none=True)
    if normalized is not None:
        return normalized

    url = str(source_url or "").strip()
    url_lower = url.lower()
    if is_v4l2_device_path(url):
        return "v4l2"
    if url_lower.startswith(("rtsp://", "rtsps://")):
        return "rtsp"
    if url_lower.endswith((".m3u8", ".m3u")):
        return "hls"
    if url_lower.startswith(("http://", "https://")):
        return "http_flv"
    return "file"


def get_effective_source_type(source: Any) -> str:
    if isinstance(source, str):
        return infer_video_source_type(source)
    explicit = getattr(source, "source_type", None)
    url = getattr(source, "source_url", "")
    # Legacy rows migrated with default='rtsp' might hold a non-rtsp URL if not yet backfilled.
    if explicit and str(explicit).strip().lower() == "rtsp" and url:
        inferred = infer_video_source_type(url)
        if inferred != "rtsp":
            return inferred
    return infer_video_source_type(url, explicit)


def is_v4l2_source(source_or_url: Any, source_type: Any = None) -> bool:
    if source_type is not None:
        return infer_video_source_type(
            getattr(source_or_url, "source_url", source_or_url),
            source_type,
        ) == "v4l2"
    return get_effective_source_type(source_or_url) == "v4l2"


def supports_webrtc_preview(source_or_url: Any, source_type: Any = None) -> bool:
    return not is_v4l2_source(source_or_url, source_type=source_type)


def parse_source_config_json(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_optional_positive_int(
    value: Any,
    field_name: str,
    *,
    min_value: int = 1,
    max_value: int = 16384,
) -> Optional[int]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 必须是整数")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须是整数") from exc
    if parsed < min_value or parsed > max_value:
        raise ValueError(f"{field_name} 必须在 {min_value}~{max_value} 之间")
    return parsed


def normalize_source_config(
    source_type: str,
    raw_config: Any,
) -> Dict[str, Any]:
    resolved_type = normalize_video_source_type(source_type)
    if raw_config is None or raw_config == "":
        data: Dict[str, Any] = {}
    elif isinstance(raw_config, str):
        try:
            parsed = json.loads(raw_config)
        except ValueError as exc:
            raise ValueError("source_config 必须是合法的 JSON 对象") from exc
        if not isinstance(parsed, dict):
            raise ValueError("source_config 必须是 JSON 对象")
        data = parsed
    elif isinstance(raw_config, dict):
        data = dict(raw_config)
    else:
        raise ValueError("source_config 必须是 JSON 对象")

    if resolved_type != "v4l2":
        return {}

    pixel_format_raw = str(data.get("pixel_format") or "auto").strip().lower()
    pixel_format = _V4L2_PIXEL_FORMAT_ALIASES.get(pixel_format_raw)
    if pixel_format is None:
        raise ValueError(
            f"不支持的 V4L2 输入像素格式: {data.get('pixel_format')}"
        )

    backend = str(data.get("capture_backend") or "auto").strip().lower()
    if backend not in V4L2_CAPTURE_BACKENDS:
        raise ValueError(
            f"不支持的采集后端: {backend}（支持: {', '.join(V4L2_CAPTURE_BACKENDS)}）"
        )

    sync_dv_timings_raw = data.get("sync_dv_timings", True)
    if not isinstance(sync_dv_timings_raw, bool):
        raise ValueError("sync_dv_timings 必须是布尔值")

    buffer_count = _parse_optional_positive_int(
        data.get("buffer_count", 4),
        "buffer_count",
        min_value=2,
        max_value=8,
    )
    capture_width = _parse_optional_positive_int(
        data.get("capture_width"),
        "capture_width",
        min_value=64,
        max_value=7680,
    )
    capture_height = _parse_optional_positive_int(
        data.get("capture_height"),
        "capture_height",
        min_value=64,
        max_value=4320,
    )
    capture_fps = _parse_optional_positive_int(
        data.get("capture_fps"),
        "capture_fps",
        min_value=1,
        max_value=120,
    )

    normalized: Dict[str, Any] = {
        "pixel_format": pixel_format,
        "capture_backend": backend,
        "sync_dv_timings": sync_dv_timings_raw,
        "buffer_count": buffer_count or 4,
    }
    if capture_width is not None:
        normalized["capture_width"] = capture_width
    if capture_height is not None:
        normalized["capture_height"] = capture_height
    if capture_fps is not None:
        normalized["capture_fps"] = capture_fps
    return normalized


def serialize_source_config(source_type: str, raw_config: Any) -> str:
    normalized = normalize_source_config(source_type, raw_config)
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True)
