from __future__ import annotations

import threading
from concurrent.futures import Future
from typing import Optional, Tuple

import numpy as np

from app.core.cv2_compat import cv2, require_cv2


def normalize_pixel_format(pixel_format: Optional[str]) -> str:
    normalized = str(pixel_format or "nv12").strip().lower()
    aliases = {
        "rgb": "rgb24",
        "bgr": "bgr24",
        "nv21": "nv21",
        "nv12": "nv12",
        "yuv420": "yuv420p",
        "i420": "yuv420p",
    }
    return aliases.get(normalized, normalized)


def detect_frame_pixel_format(frame: np.ndarray, pixel_format: Optional[str] = None) -> str:
    """基于数组形状解析实际帧格式；3通道帧优先按 RGB/BGR 处理。"""
    declared = normalize_pixel_format(pixel_format)
    frame = np.asarray(frame)

    if frame.ndim == 3:
        if frame.shape[2] != 3:
            raise ValueError(f"Unsupported 3D frame shape: {frame.shape}")
        return declared if declared in {"rgb24", "bgr24"} else "rgb24"

    if frame.ndim == 2:
        return declared

    raise ValueError(f"Unsupported frame shape: {frame.shape}")


def get_frame_size_bytes(width: int, height: int, pixel_format: str) -> int:
    pixel_format = normalize_pixel_format(pixel_format)
    width = int(width)
    height = int(height)

    if pixel_format in {"nv12", "nv21", "yuv420p"}:
        return width * height * 3 // 2
    if pixel_format in {"rgb24", "bgr24"}:
        return width * height * 3
    raise ValueError(f"Unsupported pixel format: {pixel_format}")


def get_storage_shape(width: int, height: int, pixel_format: str) -> Tuple[int, ...]:
    pixel_format = normalize_pixel_format(pixel_format)
    width = int(width)
    height = int(height)

    if pixel_format in {"nv12", "nv21", "yuv420p"}:
        return (height * 3 // 2, width)
    if pixel_format in {"rgb24", "bgr24"}:
        return (height, width, 3)
    raise ValueError(f"Unsupported pixel format: {pixel_format}")


def infer_frame_dimensions(
    frame: np.ndarray,
    pixel_format: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> Tuple[int, int]:
    if width is not None and height is not None:
        return int(width), int(height)

    frame = np.asarray(frame)
    pixel_format = normalize_pixel_format(pixel_format)

    if pixel_format in {"rgb24", "bgr24"}:
        if frame.ndim < 2:
            raise ValueError(f"Cannot infer dimensions from frame with shape {frame.shape}")
        return int(frame.shape[1]), int(frame.shape[0])

    if pixel_format in {"nv12", "nv21", "yuv420p"}:
        if frame.ndim != 2:
            raise ValueError(f"{pixel_format} frame must be a 2D array, got {frame.shape}")
        rows, cols = frame.shape
        if rows * 2 % 3 != 0:
            raise ValueError(f"Cannot infer {pixel_format} height from frame shape {frame.shape}")
        return int(cols), int(rows * 2 // 3)

    raise ValueError(f"Unsupported pixel format: {pixel_format}")


def reshape_frame(
    frame_data: np.ndarray | bytes | bytearray | memoryview,
    width: int,
    height: int,
    pixel_format: str,
) -> np.ndarray:
    pixel_format = normalize_pixel_format(pixel_format)
    expected_size = get_frame_size_bytes(width, height, pixel_format)
    storage_shape = get_storage_shape(width, height, pixel_format)
    frame_array = np.frombuffer(frame_data, dtype=np.uint8)

    if frame_array.size != expected_size:
        raise ValueError(
            f"Frame size {frame_array.size} does not match expected {expected_size} "
            f"for {pixel_format} {width}x{height}"
        )

    return frame_array.reshape(storage_shape)


def ensure_frame_array(
    frame: np.ndarray | bytes | bytearray | memoryview,
    width: int,
    height: int,
    pixel_format: str,
) -> np.ndarray:
    if isinstance(frame, np.ndarray):
        frame_array = np.ascontiguousarray(frame, dtype=np.uint8)
        expected_shape = get_storage_shape(width, height, pixel_format)
        expected_size = get_frame_size_bytes(width, height, pixel_format)
        if frame_array.shape != expected_shape and frame_array.size != expected_size:
            raise ValueError(
                f"Frame shape {frame_array.shape} does not match expected {expected_shape} "
                f"for {normalize_pixel_format(pixel_format)} {width}x{height}"
            )
        if frame_array.shape != expected_shape:
            frame_array = frame_array.reshape(expected_shape)
        return frame_array

    return reshape_frame(frame, width, height, pixel_format)


def _bgr_to_yuv_i420(frame_bgr: np.ndarray) -> np.ndarray:
    require_cv2()
    return cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2YUV_I420)


def _i420_to_nv12(yuv_i420: np.ndarray, height: int, width: int) -> np.ndarray:
    flat = yuv_i420.reshape(-1)
    y_size = width * height
    uv_plane_size = y_size // 4
    nv12 = np.empty((height * 3 // 2, width), dtype=np.uint8)
    nv12[:height, :] = flat[:y_size].reshape((height, width))
    uv_view = nv12[height:, :]
    uv_view[:, 0::2] = flat[y_size:y_size + uv_plane_size].reshape((height // 2, width // 2))
    uv_view[:, 1::2] = flat[y_size + uv_plane_size:].reshape((height // 2, width // 2))
    return nv12


def bgr_to_nv12(frame_bgr: np.ndarray) -> np.ndarray:
    require_cv2()
    height, width = frame_bgr.shape[:2]
    if height % 2 != 0 or width % 2 != 0:
        raise ValueError(f"NV12 requires even dimensions, got {width}x{height}")
    return _i420_to_nv12(_bgr_to_yuv_i420(frame_bgr), height, width)


def rgb_to_nv12(frame_rgb: np.ndarray) -> np.ndarray:
    require_cv2()
    height, width = frame_rgb.shape[:2]
    if height % 2 != 0 or width % 2 != 0:
        raise ValueError(f"NV12 requires even dimensions, got {width}x{height}")
    yuv_i420 = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2YUV_I420)
    return _i420_to_nv12(yuv_i420, height, width)


def bgr_to_yuv420p(frame_bgr: np.ndarray) -> np.ndarray:
    require_cv2()
    height, width = frame_bgr.shape[:2]
    if height % 2 != 0 or width % 2 != 0:
        raise ValueError(f"YUV420P requires even dimensions, got {width}x{height}")
    yuv_i420 = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2YUV_I420)
    return yuv_i420.reshape((height * 3 // 2, width))


def rgb_to_yuv420p(frame_rgb: np.ndarray) -> np.ndarray:
    require_cv2()
    frame_bgr = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
    return bgr_to_yuv420p(frame_bgr)


def nv12_to_bgr(
    frame_nv12: np.ndarray | bytes | bytearray | memoryview,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> np.ndarray:
    require_cv2()
    if isinstance(frame_nv12, np.ndarray):
        if width is None or height is None:
            width, height = infer_frame_dimensions(frame_nv12, pixel_format="nv12")
        frame_nv12 = ensure_frame_array(frame_nv12, width, height, "nv12")
    else:
        if width is None or height is None:
            raise ValueError("width and height are required for NV12 byte buffers")
        frame_nv12 = reshape_frame(frame_nv12, width, height, "nv12")

    return cv2.cvtColor(frame_nv12, cv2.COLOR_YUV2BGR_NV12)


def nv12_to_rgb(
    frame_nv12: np.ndarray | bytes | bytearray | memoryview,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> np.ndarray:
    require_cv2()
    if isinstance(frame_nv12, np.ndarray):
        if width is None or height is None:
            width, height = infer_frame_dimensions(frame_nv12, pixel_format="nv12")
        frame_nv12 = ensure_frame_array(frame_nv12, width, height, "nv12")
    else:
        if width is None or height is None:
            raise ValueError("width and height are required for NV12 byte buffers")
        frame_nv12 = reshape_frame(frame_nv12, width, height, "nv12")

    return cv2.cvtColor(frame_nv12, cv2.COLOR_YUV2RGB_NV12)


def yuv420p_to_bgr(
    frame_yuv420p: np.ndarray | bytes | bytearray | memoryview,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> np.ndarray:
    require_cv2()
    if isinstance(frame_yuv420p, np.ndarray):
        if width is None or height is None:
            width, height = infer_frame_dimensions(frame_yuv420p, pixel_format="yuv420p")
        frame_yuv420p = ensure_frame_array(frame_yuv420p, width, height, "yuv420p")
    else:
        if width is None or height is None:
            raise ValueError("width and height are required for YUV420P byte buffers")
        frame_yuv420p = reshape_frame(frame_yuv420p, width, height, "yuv420p")

    return cv2.cvtColor(frame_yuv420p, cv2.COLOR_YUV2BGR_I420)


def yuv420p_to_rgb(
    frame_yuv420p: np.ndarray | bytes | bytearray | memoryview,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> np.ndarray:
    require_cv2()
    if isinstance(frame_yuv420p, np.ndarray):
        if width is None or height is None:
            width, height = infer_frame_dimensions(frame_yuv420p, pixel_format="yuv420p")
        frame_yuv420p = ensure_frame_array(frame_yuv420p, width, height, "yuv420p")
    else:
        if width is None or height is None:
            raise ValueError("width and height are required for YUV420P byte buffers")
        frame_yuv420p = reshape_frame(frame_yuv420p, width, height, "yuv420p")

    return cv2.cvtColor(frame_yuv420p, cv2.COLOR_YUV2RGB_I420)


def frame_to_bgr(
    frame: np.ndarray | bytes | bytearray | memoryview,
    pixel_format: str,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> np.ndarray:
    pixel_format = normalize_pixel_format(pixel_format)

    if pixel_format == "nv12":
        return nv12_to_bgr(frame, width=width, height=height)
    if pixel_format == "yuv420p":
        return yuv420p_to_bgr(frame, width=width, height=height)
    if pixel_format == "rgb24":
        require_cv2()
        if isinstance(frame, np.ndarray):
            if width is None or height is None:
                width, height = infer_frame_dimensions(frame, pixel_format="rgb24")
            frame = ensure_frame_array(frame, width, height, "rgb24")
        elif width is None or height is None:
            raise ValueError("width and height are required for RGB byte buffers")
        else:
            frame = reshape_frame(frame, width, height, "rgb24")
        return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
    if pixel_format == "bgr24":
        if isinstance(frame, np.ndarray):
            if width is None or height is None:
                width, height = infer_frame_dimensions(frame, pixel_format="bgr24")
            return ensure_frame_array(frame, width, height, "bgr24")
        if width is None or height is None:
            raise ValueError("width and height are required for BGR byte buffers")
        return reshape_frame(frame, width, height, "bgr24")

    raise ValueError(f"Unsupported pixel format: {pixel_format}")


def frame_to_rgb(
    frame: np.ndarray | bytes | bytearray | memoryview,
    pixel_format: str,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> np.ndarray:
    pixel_format = normalize_pixel_format(pixel_format)

    if pixel_format == "nv12":
        return nv12_to_rgb(frame, width=width, height=height)
    if pixel_format == "yuv420p":
        return yuv420p_to_rgb(frame, width=width, height=height)
    if pixel_format == "rgb24":
        if isinstance(frame, np.ndarray):
            if width is None or height is None:
                width, height = infer_frame_dimensions(frame, pixel_format="rgb24")
            return ensure_frame_array(frame, width, height, "rgb24")
        if width is None or height is None:
            raise ValueError("width and height are required for RGB byte buffers")
        return reshape_frame(frame, width, height, "rgb24")
    if pixel_format == "bgr24":
        require_cv2()
        frame_bgr = frame_to_bgr(frame, pixel_format="bgr24", width=width, height=height)
        return cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)

    raise ValueError(f"Unsupported pixel format: {pixel_format}")


def rgb_to_frame_format(frame_rgb: np.ndarray, pixel_format: str) -> np.ndarray:
    pixel_format = normalize_pixel_format(pixel_format)

    if pixel_format == "rgb24":
        return np.ascontiguousarray(frame_rgb, dtype=np.uint8)
    if pixel_format == "bgr24":
        require_cv2()
        return cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
    if pixel_format == "nv12":
        return rgb_to_nv12(frame_rgb)
    if pixel_format == "yuv420p":
        return rgb_to_yuv420p(frame_rgb)

    raise ValueError(f"Unsupported pixel format: {pixel_format}")


def nv12_crop_to_rgb(
    frame_nv12: np.ndarray,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> Optional[np.ndarray]:
    """Convert only an aligned NV12 sub-rectangle to RGB, avoiding full-frame color conversion."""
    require_cv2()
    if width is None or height is None:
        width, height = infer_frame_dimensions(frame_nv12, pixel_format="nv12")
    frame_nv12 = ensure_frame_array(frame_nv12, width, height, "nv12")

    ix1 = max(0, min(int(x1), width))
    iy1 = max(0, min(int(y1), height))
    ix2 = max(0, min(int(x2), width))
    iy2 = max(0, min(int(y2), height))
    if ix2 <= ix1 or iy2 <= iy1:
        return None

    # Align sub-rectangle to even coordinates required by NV12 4:2:0 subsampling
    ax1 = ix1 & ~1
    ay1 = iy1 & ~1
    ax2 = min(width, (ix2 + 1) & ~1)
    ay2 = min(height, (iy2 + 1) & ~1)
    if ax2 <= ax1 or ay2 <= ay1:
        return None

    sub_w = ax2 - ax1
    sub_h = ay2 - ay1
    y_plane = frame_nv12[ay1:ay2, ax1:ax2]
    uv_plane = frame_nv12[height + (ay1 // 2):height + (ay2 // 2), ax1:ax2]
    sub_nv12 = np.empty((sub_h * 3 // 2, sub_w), dtype=np.uint8)
    sub_nv12[:sub_h, :] = y_plane
    sub_nv12[sub_h:, :] = uv_plane
    sub_rgb = cv2.cvtColor(sub_nv12, cv2.COLOR_YUV2RGB_NV12)
    return sub_rgb[(iy1 - ay1):(iy2 - ay1), (ix1 - ax1):(ix2 - ax1)]


class SharedFrameView:
    """Thread-safe frame conversions and inference results shared by source workflows."""

    __slots__ = (
        "frame",
        "pixel_format",
        "width",
        "height",
        "_lock",
        "_rgb",
        "_bgr",
        "_inference_results",
    )

    def __init__(
        self,
        frame: np.ndarray,
        pixel_format: str = "nv12",
        width: Optional[int] = None,
        height: Optional[int] = None,
    ):
        self.frame = frame
        self.pixel_format = detect_frame_pixel_format(frame, pixel_format=pixel_format)
        if width is None or height is None:
            width, height = infer_frame_dimensions(frame, pixel_format=self.pixel_format)
        self.width = int(width)
        self.height = int(height)
        self._lock = threading.Lock()
        self._rgb: Optional[np.ndarray] = None
        self._bgr: Optional[np.ndarray] = None
        self._inference_results = {}

    def infer_once(self, key, compute):
        """Run inference once for this frame and model input, even with concurrent callers."""
        with self._lock:
            result = self._inference_results.get(key)
            if result is None:
                result = Future()
                self._inference_results[key] = result
                owner = True
            else:
                owner = False

        if not owner:
            return result.result(), True

        try:
            value = compute()
        except BaseException as exc:
            with self._lock:
                del self._inference_results[key]
            result.set_exception(exc)
            raise
        result.set_result(value)
        return value, False

    def get_rgb(self) -> np.ndarray:
        rgb = self._rgb
        if rgb is not None:
            return rgb
        with self._lock:
            if self._rgb is not None:
                return self._rgb
            converted = frame_to_rgb(
                self.frame,
                pixel_format=self.pixel_format,
                width=self.width,
                height=self.height,
            )
            converted.setflags(write=False)
            self._rgb = converted
            return converted

    def get_bgr(self) -> np.ndarray:
        bgr = self._bgr
        if bgr is not None:
            return bgr
        with self._lock:
            if self._bgr is not None:
                return self._bgr
            if self._rgb is not None:
                require_cv2()
                converted = cv2.cvtColor(self._rgb, cv2.COLOR_RGB2BGR)
            else:
                converted = frame_to_bgr(
                    self.frame,
                    pixel_format=self.pixel_format,
                    width=self.width,
                    height=self.height,
                )
            converted.setflags(write=False)
            self._bgr = converted
            return converted
