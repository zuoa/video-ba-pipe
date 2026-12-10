"""
Reusable YOLO inference backends.

The goal is to keep script templates thin and move backend-specific logic here.
Current backends:
- ultralytics.YOLO
- RKNNLite
- ONNX Runtime
"""

import copy
import json
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from app import logger

try:
    from app.config import SHARED_INFERENCE_ENABLED, SHARED_RKNN_ENABLED
except ImportError:  # pragma: no cover - standalone adapter tests/templates
    SHARED_INFERENCE_ENABLED = False
    SHARED_RKNN_ENABLED = False

_SHARED_INFERENCE_CLIENT_MODE = (
    SHARED_INFERENCE_ENABLED
    and os.getenv("SHARED_INFERENCE_WORKER", "false").lower()
    not in ("true", "1", "yes", "on")
)
_SHARED_RKNN_CLIENT_MODE = _SHARED_INFERENCE_CLIENT_MODE and SHARED_RKNN_ENABLED

# Both runtimes are loaded only when their local backend is actually created.
# In particular, importing this adapter in an RKNN-only source host must not
# import Ultralytics -> PyTorch -> CUDA and retain their allocator state.
YOLO = None
ULTRALYTICS_IMPORT_ERROR = None
_ULTRALYTICS_IMPORT_ATTEMPTED = False
RKNNLite = None
RKNNLITE_IMPORT_ERROR = None
_RKNNLITE_IMPORT_ATTEMPTED = False
_RKNNLITE_IMPORT_LOCK = threading.Lock()


def _load_ultralytics():
    global YOLO, ULTRALYTICS_IMPORT_ERROR, _ULTRALYTICS_IMPORT_ATTEMPTED
    if YOLO is not None:
        return YOLO
    if _SHARED_INFERENCE_CLIENT_MODE:
        return None
    if _ULTRALYTICS_IMPORT_ATTEMPTED:
        return None
    _ULTRALYTICS_IMPORT_ATTEMPTED = True
    try:
        from ultralytics import YOLO as loaded_yolo
        YOLO = loaded_yolo
    except Exception as exc:
        ULTRALYTICS_IMPORT_ERROR = exc
    return YOLO


def _load_rknnlite():
    global RKNNLite, RKNNLITE_IMPORT_ERROR, _RKNNLITE_IMPORT_ATTEMPTED
    with _RKNNLITE_IMPORT_LOCK:
        if RKNNLite is not None or _RKNNLITE_IMPORT_ATTEMPTED:
            return RKNNLite
        _RKNNLITE_IMPORT_ATTEMPTED = True
        try:
            from rknnlite.api import RKNNLite as loaded_rknnlite
            RKNNLite = loaded_rknnlite
        except Exception as exc:
            RKNNLITE_IMPORT_ERROR = exc
        return RKNNLite

# ONNX Runtime performs device discovery during import.  Shared Ultralytics
# workers never use it, so importing it eagerly both delays model readiness and
# emits irrelevant /sys/class/drm warnings on NVIDIA-only containers.
ort = None
ONNXRUNTIME_IMPORT_ERROR = None


def _load_onnxruntime():
    global ort, ONNXRUNTIME_IMPORT_ERROR
    if ort is not None:
        return ort
    if ONNXRUNTIME_IMPORT_ERROR is not None:
        return None
    try:
        import onnxruntime as loaded_ort
        ort = loaded_ort
    except Exception as exc:
        ONNXRUNTIME_IMPORT_ERROR = exc
    return ort


def parse_classes(model_info: Dict[str, Any]) -> Dict[int, str]:
    classes = {}
    for key, value in (model_info.get("classes") or {}).items():
        try:
            classes[int(key)] = str(value)
        except Exception:
            continue
    return classes


def parse_input_shape(shape_value: Any) -> Tuple[int, int]:
    """Return ``(width, height)`` from common NCHW/NHWC metadata shapes."""
    if not shape_value:
        return 0, 0

    def _dimensions_to_size(dimensions: List[int]) -> Tuple[int, int]:
        if len(dimensions) < 2:
            return 0, 0
        if len(dimensions) >= 4 and dimensions[-1] in (1, 3, 4):
            return dimensions[-2], dimensions[-3]
        return dimensions[-1], dimensions[-2]

    if isinstance(shape_value, str):
        normalized = shape_value.lower().replace("[", "").replace("]", "").replace(" ", "")
        if "x" in normalized:
            parts = normalized.split("x")
            if len(parts) >= 2 and all(part.isdigit() for part in parts):
                return _dimensions_to_size([int(part) for part in parts])
        parts = normalized.split(",")
        if len(parts) >= 2 and all(part.isdigit() for part in parts):
            return _dimensions_to_size([int(part) for part in parts])

    if isinstance(shape_value, (list, tuple)) and len(shape_value) >= 2:
        try:
            return _dimensions_to_size([int(value) for value in shape_value])
        except Exception:
            return 0, 0

    return 0, 0


def _parse_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes", "on"):
            return True
        if normalized in ("false", "0", "no", "off"):
            return False
    raise ValueError(f"无法解析布尔配置值: {value!r}")


def _bounded_float(config: Dict[str, Any], key: str, default: float) -> float:
    raw_value = config.get(key, default)
    try:
        value = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 必须是数字，当前值: {raw_value!r}") from exc
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{key} 必须在 0 到 1 之间，当前值: {value}")
    return value


def _rgb_frame_to_bgr(frame: np.ndarray) -> np.ndarray:
    """Convert pipeline RGB frames to the BGR layout Ultralytics expects.

    YOLO.predict() treats numpy images as OpenCV BGR and converts them to RGB
    internally. This pipeline (ring buffer, algorithm test, workflow) feeds RGB.
    Passing RGB through that conversion would send BGR into the model and drop
    recall compared with a local script that uses cv2.imread().
    """
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
        return frame
    return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)


def normalize_backend_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and normalize the configuration shared by all YOLO backends."""
    if not isinstance(config, dict):
        raise ValueError("检测器配置必须是对象")

    normalized = dict(config)
    backend_aliases = {
        "auto": "auto",
        "ultralytics": "ultralytics",
        "onnx": "onnxruntime",
        "onnxruntime": "onnxruntime",
        "rknn": "rknn",
        "rknnlite": "rknn",
    }
    requested_backend = str(normalized.get("backend") or "auto").strip().lower()
    if requested_backend not in backend_aliases:
        supported = ", ".join(sorted(backend_aliases))
        raise ValueError(f"不支持的推理后端: {requested_backend}；可选值: {supported}")
    normalized["backend"] = backend_aliases[requested_backend]
    normalized["confidence"] = _bounded_float(normalized, "confidence", 0.6)
    normalized["nms_iou"] = _bounded_float(normalized, "nms_iou", 0.7)
    normalized["class_filter"] = _parse_int_list(normalized.get("class_filter"))

    inference_mode_aliases = {
        "letterbox": "letterbox",
        "standard": "letterbox",
        "sahi": "sahi",
        "slice": "sahi",
        "sliced": "sahi",
    }
    requested_inference_mode = str(
        normalized.get("inference_mode") or "letterbox"
    ).strip().lower()
    if requested_inference_mode not in inference_mode_aliases:
        supported = ", ".join(sorted(inference_mode_aliases))
        raise ValueError(
            f"不支持的推理模式: {requested_inference_mode}；可选值: {supported}"
        )
    normalized["inference_mode"] = inference_mode_aliases[requested_inference_mode]

    for key in ("input_width", "input_height"):
        raw_value = normalized.get(key)
        if raw_value in (None, ""):
            continue
        try:
            value = int(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} 必须是正整数，当前值: {raw_value!r}") from exc
        if value <= 0:
            raise ValueError(f"{key} 必须是正整数，当前值: {value}")
        normalized[key] = value

    for key in ("sahi_slice_width", "sahi_slice_height"):
        raw_value = normalized.get(key)
        if raw_value in (None, ""):
            continue
        try:
            value = int(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} 必须是正整数，当前值: {raw_value!r}") from exc
        if value <= 0:
            raise ValueError(f"{key} 必须是正整数，当前值: {value}")
        normalized[key] = value

    for key in ("sahi_overlap_width_ratio", "sahi_overlap_height_ratio"):
        normalized[key] = _bounded_float(normalized, key, 0.2)
        if normalized[key] >= 1.0:
            raise ValueError(f"{key} 必须小于 1，当前值: {normalized[key]}")

    normalized["sahi_merge_threshold"] = _bounded_float(
        normalized, "sahi_merge_threshold", 0.5
    )
    merge_metric = str(
        normalized.get("sahi_merge_metric") or "ios"
    ).strip().lower()
    if merge_metric not in ("ios", "iou"):
        raise ValueError(
            f"sahi_merge_metric 仅支持 ios 或 iou，当前值: {merge_metric}"
        )
    normalized["sahi_merge_metric"] = merge_metric
    normalized["sahi_include_full_frame"] = _parse_bool(
        normalized.get("sahi_include_full_frame"), False
    )
    normalized["sahi_parallel"] = _parse_bool(normalized.get("sahi_parallel"), False)
    normalized["sahi_focus_regions"] = _sahi_focus_regions(normalized.get("sahi_focus_regions"))
    raw_max_slices = normalized.get("sahi_max_slices", 64)
    try:
        max_slices = int(raw_max_slices)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"sahi_max_slices 必须是正整数，当前值: {raw_max_slices!r}"
        ) from exc
    if max_slices <= 0:
        raise ValueError(f"sahi_max_slices 必须是正整数，当前值: {max_slices}")
    normalized["sahi_max_slices"] = max_slices

    for key in ("rknn_input_format", "onnx_input_format"):
        value = str(normalized.get(key) or "rgb").strip().lower()
        if value not in ("rgb", "bgr"):
            raise ValueError(f"{key} 仅支持 rgb 或 bgr，当前值: {value}")
        normalized[key] = value

    rknn_encoding = str(normalized.get("rknn_input_encoding") or "runtime").strip().lower()
    if rknn_encoding not in ("runtime", "fp16_0_1"):
        raise ValueError("rknn_input_encoding 仅支持 runtime 或 fp16_0_1")
    normalized["rknn_input_encoding"] = rknn_encoding

    layout = str(normalized.get("onnx_input_layout") or "auto").strip().lower()
    if layout not in ("auto", "nchw", "nhwc"):
        raise ValueError(f"onnx_input_layout 仅支持 auto、nchw 或 nhwc，当前值: {layout}")
    normalized["onnx_input_layout"] = layout

    dtype = str(normalized.get("onnx_input_dtype") or "auto").strip().lower()
    if dtype not in ("auto", "float32", "uint8"):
        raise ValueError(f"onnx_input_dtype 仅支持 auto、float32 或 uint8，当前值: {dtype}")
    normalized["onnx_input_dtype"] = dtype
    normalized["onnx_normalize"] = _parse_bool(normalized.get("onnx_normalize"), True)
    return normalized


def select_backend(model_path: str, model_info: Dict[str, Any], config: Dict[str, Any]) -> str:
    requested = (config.get("backend") or "auto").lower()
    if requested in ("ultralytics", "rknn", "onnxruntime"):
        return requested

    framework = (model_info.get("framework") or "").lower()
    ext = os.path.splitext(model_path)[1].lower()
    if ext == ".rknn" or "rknn" in framework:
        return "rknn"
    if ext == ".onnx" or framework == "onnx":
        return "onnxruntime"
    return "ultralytics"


def _resolve_rknn_core_mask(config: Dict[str, Any]):
    runtime_class = _load_rknnlite()
    if runtime_class is None:
        return None

    mapping = {
        "auto": getattr(runtime_class, "NPU_CORE_AUTO", None),
        "core_0": getattr(runtime_class, "NPU_CORE_0", None),
        "core_1": getattr(runtime_class, "NPU_CORE_1", None),
        "core_2": getattr(runtime_class, "NPU_CORE_2", None),
    }
    return mapping.get((config.get("rknn_core_mask") or "auto").lower())


def _letterbox(frame: np.ndarray, target_w: int, target_h: int) -> Tuple[np.ndarray, float, int, int]:
    src_h, src_w = frame.shape[:2]
    scale = min(target_w / src_w, target_h / src_h)
    resized_w = int(round(src_w * scale))
    resized_h = int(round(src_h * scale))
    resized = cv2.resize(frame, (resized_w, resized_h), interpolation=cv2.INTER_LINEAR)

    canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
    pad_x = (target_w - resized_w) // 2
    pad_y = (target_h - resized_h) // 2
    canvas[pad_y:pad_y + resized_h, pad_x:pad_x + resized_w] = resized
    return canvas, scale, pad_x, pad_y


def _clip_box(x1: float, y1: float, x2: float, y2: float, width: int, height: int):
    x1 = max(0.0, min(x1, float(width - 1)))
    y1 = max(0.0, min(y1, float(height - 1)))
    x2 = max(0.0, min(x2, float(width - 1)))
    y2 = max(0.0, min(y2, float(height - 1)))
    return x1, y1, x2, y2


def _sigmoid(value: np.ndarray) -> np.ndarray:
    clipped = np.clip(value, -60.0, 60.0)
    return 1.0 / (1.0 + np.exp(-clipped))


def _safe_json_loads(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except Exception:
        return None


def _parse_int_list(value: Any) -> List[int]:
    parsed = _safe_json_loads(value)
    if parsed is not None:
        value = parsed

    if isinstance(value, (list, tuple)):
        result = []
        for item in value:
            try:
                result.append(int(item))
            except Exception:
                continue
        return result

    if isinstance(value, str):
        result = []
        for item in value.split(","):
            item = item.strip()
            if not item:
                continue
            try:
                result.append(int(item))
            except Exception:
                continue
        return result

    return []


def _parse_anchors(value: Any) -> List[List[List[float]]]:
    parsed = _safe_json_loads(value)
    if parsed is not None:
        value = parsed

    if not isinstance(value, (list, tuple)):
        return []

    branches = []
    for branch in value:
        if not isinstance(branch, (list, tuple)) or not branch:
            continue

        normalized_branch = []
        if isinstance(branch[0], (int, float, str)):
            flat_values = []
            for item in branch:
                try:
                    flat_values.append(float(item))
                except Exception:
                    continue
            for idx in range(0, len(flat_values) - 1, 2):
                normalized_branch.append([flat_values[idx], flat_values[idx + 1]])
        else:
            for anchor in branch:
                if not isinstance(anchor, (list, tuple)) or len(anchor) < 2:
                    continue
                try:
                    normalized_branch.append([float(anchor[0]), float(anchor[1])])
                except Exception:
                    continue

        if normalized_branch:
            branches.append(normalized_branch)

    return branches


def _describe_output_shapes(outputs: List[Any]) -> List[List[int]]:
    return [list(np.asarray(output).shape) for output in (outputs or [])]


def _squeeze_output_array(output: Any) -> np.ndarray:
    arr = np.asarray(output)
    while arr.ndim > 2 and arr.shape[0] == 1:
        arr = arr[0]
    return arr


def _looks_like_spatial_head_output(output: Any) -> bool:
    arr = _squeeze_output_array(output)
    if arr.ndim < 3:
        return False
    if arr.ndim >= 4:
        return True
    if arr.shape[1] > 1 and arr.shape[2] > 1:
        return True
    return sum(dim > 4 for dim in arr.shape) >= 2


def _guess_class_count(classes: Dict[int, str], config: Dict[str, Any]) -> int:
    configured = config.get("postprocess_num_classes")
    if configured not in (None, ""):
        try:
            return max(0, int(configured))
        except Exception:
            pass
    if classes:
        return max(classes.keys()) + 1
    return 0


def _decode_box(
    raw_box: np.ndarray,
    input_w: int,
    input_h: int,
    scale: float,
    pad_x: int,
    pad_y: int,
    frame_w: int,
    frame_h: int,
    bbox_format: str = "auto"
) -> List[float]:
    box = np.asarray(raw_box, dtype=np.float32).reshape(-1)[:4]

    if np.max(np.abs(box)) <= 1.5:
        box = box.copy()
        box[0] *= input_w
        box[1] *= input_h
        box[2] *= input_w
        box[3] *= input_h

    use_xyxy = bbox_format == "xyxy"
    if bbox_format == "auto":
        use_xyxy = bool(box[2] > box[0] and box[3] > box[1])

    if use_xyxy:
        x1, y1, x2, y2 = box.tolist()
    else:
        cx, cy, w, h = box.tolist()
        x1 = cx - w / 2.0
        y1 = cy - h / 2.0
        x2 = cx + w / 2.0
        y2 = cy + h / 2.0

    x1 = (x1 - pad_x) / scale
    y1 = (y1 - pad_y) / scale
    x2 = (x2 - pad_x) / scale
    y2 = (y2 - pad_y) / scale
    x1, y1, x2, y2 = _clip_box(x1, y1, x2, y2, frame_w, frame_h)
    return [x1, y1, x2, y2]


def _flatten_output(output: Any) -> np.ndarray:
    arr = np.asarray(output)
    if arr.size == 0:
        return np.empty((0, 0), dtype=np.float32)

    arr = _squeeze_output_array(arr)

    if arr.ndim == 1:
        if arr.size % 6 == 0:
            return arr.reshape(-1, 6)
        return np.empty((0, 0), dtype=np.float32)

    if arr.ndim == 2:
        if arr.shape[0] == 1 and arr.shape[1] >= 5:
            return arr
        # 当一维明显是属性维（如单类检测常见的 5x8400），应转置成 NxA。
        if 1 < arr.shape[0] < 6 and arr.shape[1] >= 6:
            arr_t = arr.T
            if arr_t.shape[1] >= 5:
                return arr_t
            return np.empty((0, 0), dtype=np.float32)
        if arr.shape[1] < 6 and arr.shape[0] >= 6:
            arr_t = arr.T
            if arr_t.shape[1] >= 5:
                return arr_t
        # Prefer the orientation whose last dimension looks like attributes,
        # so common CxN exports such as (84, 8400) become (8400, 84).
        if arr.shape[1] >= 6 and arr.shape[1] <= arr.shape[0]:
            return arr
        if arr.shape[0] >= 6:
            arr_t = arr.T
            if arr_t.shape[1] >= 6:
                return arr_t
        return np.empty((0, 0), dtype=np.float32)

    if _looks_like_spatial_head_output(arr):
        return np.empty((0, 0), dtype=np.float32)

    last_dim = arr.shape[-1]
    if last_dim >= 6:
        return arr.reshape(-1, last_dim)
    return np.empty((0, 0), dtype=np.float32)


def _normalize_score_value(value: float) -> float:
    score = float(value)
    if score < 0.0 or score > 1.0:
        score = float(_sigmoid(np.asarray([score], dtype=np.float32))[0])
    return score


def _normalize_score_array(values: np.ndarray) -> np.ndarray:
    scores = np.asarray(values, dtype=np.float32)
    if scores.size == 0:
        return scores
    if float(np.min(scores)) < 0.0 or float(np.max(scores)) > 1.0:
        scores = _sigmoid(scores)
    return scores


def _dense_candidate_indices(rows, class_count, score_mode, confidence_threshold):
    """Skip rows whose scores cannot meet the threshold before creating Python objects."""
    columns = rows.shape[1]
    if columns < 5:
        return range(len(rows))
    class_only = score_mode == "class_only" or (
        score_mode == "auto" and columns > 6 and columns == 4 + class_count
    )
    if class_only:
        scores = rows[:, 4:]
        upper_bound = scores.max(axis=1).astype(np.float64)
        in_range = (scores.min(axis=1) >= 0.0) & (upper_bound <= 1.0)
    else:
        # Objectness times class confidence cannot exceed objectness. Flat
        # exports use that same column as their final confidence.
        upper_bound = rows[:, 4].astype(np.float64)
        in_range = (upper_bound >= 0.0) & (upper_bound <= 1.0)
        in_range &= np.isfinite(rows[:, 5:]).all(axis=1)
    return np.flatnonzero(~(in_range & (upper_bound < confidence_threshold)))


def _collect_row_items_from_dense_outputs(
    outputs: List[Any], class_count: int, score_mode: str, confidence_threshold: float
) -> Tuple[List[Dict[str, Any]], bool]:
    row_items = []
    has_rows = False
    for output_idx, output in enumerate(outputs or []):
        rows = np.asarray(_flatten_output(output), dtype=np.float32)
        if rows.size == 0:
            continue
        has_rows = True
        for row_idx in _dense_candidate_indices(rows, class_count, score_mode, confidence_threshold):
            row_items.append({
                "row": rows[row_idx],
                "output_index": output_idx,
                "row_index": row_idx,
            })
    return row_items, has_rows


def _extract_confidence_and_class(
    row: np.ndarray,
    class_count: int,
    score_mode: str
) -> Optional[Tuple[float, int]]:
    if row.size < 5:
        return None

    if score_mode == "flat":
        if row.size < 6:
            return None
        return _normalize_score_value(row[4]), int(round(row[5]))

    if score_mode == "class_only":
        class_scores = _normalize_score_array(row[4:])
        if class_scores.size == 0:
            return None
        cls = int(np.argmax(class_scores))
        return float(class_scores[cls]), cls

    if score_mode == "objectness_class":
        objectness = _normalize_score_value(row[4])
        class_scores = _normalize_score_array(row[5:])
        if class_scores.size == 0:
            return objectness, 0
        cls = int(np.argmax(class_scores))
        class_conf = float(class_scores[cls])
        conf = objectness * class_conf
        return conf, cls

    if row.size == 5:
        return _normalize_score_value(row[4]), 0

    if row.size == 6:
        return _normalize_score_value(row[4]), int(round(row[5]))

    if class_count > 0:
        if row.size == 4 + class_count:
            return _extract_confidence_and_class(row, class_count, "class_only")
        if row.size == 5 + class_count:
            return _extract_confidence_and_class(row, class_count, "objectness_class")

    if row.size > 6 and abs(row[5] - round(row[5])) < 1e-3 and row[4] <= 1.0:
        return float(row[4]), int(round(row[5]))

    return _extract_confidence_and_class(row, class_count, "objectness_class")


def _build_detections_from_rows(
    row_items: List[Dict[str, Any]],
    classes: Dict[int, str],
    config: Dict[str, Any],
    frame_shape: Tuple[int, int, int],
    input_width: int,
    input_height: int,
    scale: float,
    pad_x: int,
    pad_y: int,
    class_count: int,
    bbox_format: str = "auto",
    score_mode: str = "auto"
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    confidence_threshold = float(config.get("confidence", 0.6))
    class_filter = set(config.get("class_filter", []) or [])
    frame_h, frame_w = frame_shape[:2]

    candidates = []
    for item in row_items:
        row = np.asarray(item["row"], dtype=np.float32).reshape(-1)
        if row.size < 5:
            continue

        score_result = _extract_confidence_and_class(row, class_count, score_mode)
        if score_result is None:
            continue
        conf, cls = score_result

        if conf < confidence_threshold:
            continue
        if class_filter and cls not in class_filter:
            continue

        decoded_box = _decode_box(
            row[:4],
            input_width,
            input_height,
            scale,
            pad_x,
            pad_y,
            frame_w,
            frame_h,
            bbox_format=bbox_format,
        )
        label = classes.get(cls, f"class_{cls}")
        candidates.append({
            "box": decoded_box,
            "label": label,
            "label_name": config.get("label_name", label),
            "class": cls,
            "confidence": float(conf),
            "_output_index": int(item.get("output_index", 0)),
            "_row_index": int(item.get("row_index", 0)),
            "_branch_index": int(item.get("branch_index", -1)),
        })

    if not candidates:
        return [], []

    nms_boxes = []
    nms_scores = []
    for det in candidates:
        x1, y1, x2, y2 = det["box"]
        nms_boxes.append([x1, y1, max(1.0, x2 - x1), max(1.0, y2 - y1)])
        nms_scores.append(float(det["confidence"]))

    indices = cv2.dnn.NMSBoxes(
        bboxes=nms_boxes,
        scores=nms_scores,
        score_threshold=confidence_threshold,
        nms_threshold=float(config.get("nms_iou", 0.7)),
    )
    if len(indices) == 0:
        return [], []

    if isinstance(indices, np.ndarray):
        indices = indices.flatten().tolist()
    else:
        indices = [int(item[0]) if isinstance(item, (list, tuple, np.ndarray)) else int(item) for item in indices]

    detections = []
    details = []
    for idx in indices:
        det = candidates[int(idx)]
        detections.append({
            "box": det["box"],
            "label": det["label"],
            "label_name": det["label_name"],
            "class": det["class"],
            "confidence": float(det["confidence"]),
        })
        details.append({
            "box": [float(v) for v in det["box"]],
            "confidence": float(det["confidence"]),
            "class": int(det["class"]),
            "class_name": det["label"],
            "output_index": int(det["_output_index"]),
            "row_index": int(det["_row_index"]),
            "branch_index": int(det["_branch_index"]),
        })

    return detections, details


class YoloOutputAdapter:
    """根据模型输出 signature 选择合适的后处理路径。"""

    def __init__(
        self,
        model_info: Dict[str, Any],
        config: Dict[str, Any],
        classes: Dict[int, str],
        input_width: int,
        input_height: int
    ):
        self.model_info = model_info
        self.config = config
        self.classes = classes
        self.input_width = input_width
        self.input_height = input_height
        self.adapter_config = (
            _safe_json_loads(config.get("model_postprocess"))
            or _safe_json_loads(model_info.get("model_postprocess"))
            or _safe_json_loads(model_info.get("postprocess"))
            or {}
        )
        if not isinstance(self.adapter_config, dict):
            self.adapter_config = {}

        self.profile = str(self._get_option("postprocess_profile", "profile", default="auto")).lower()
        self.layout = str(self._get_option("postprocess_layout", "layout", default="auto")).lower()
        self.bbox_format = str(self._get_option("postprocess_bbox_format", "bbox_format", default="auto")).lower()
        self.score_mode = str(self._get_option("postprocess_score_mode", "score_mode", default="auto")).lower()
        self.apply_sigmoid = self._get_option("postprocess_apply_sigmoid", "apply_sigmoid", default="auto")
        self.strides = _parse_int_list(self._get_option("postprocess_strides", "strides"))
        self.anchors = _parse_anchors(self._get_option("postprocess_anchors", "anchors"))
        try:
            self.anchor_count = int(self._get_option("postprocess_anchor_count", "anchor_count", default=0) or 0)
        except Exception:
            self.anchor_count = 0
        try:
            self.reg_max = int(self._get_option("postprocess_reg_max", "reg_max", default=0) or 0)
        except Exception:
            self.reg_max = 0
        self.class_count = _guess_class_count(classes, config)
        self._warnings_emitted = set()

    def update_input_size(self, input_width: int, input_height: int):
        self.input_width = input_width
        self.input_height = input_height

    def parse(
        self,
        outputs: List[Any],
        frame_shape: Tuple[int, int, int],
        input_width: int,
        input_height: int,
        scale: float,
        pad_x: int,
        pad_y: int
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
        self.update_input_size(input_width, input_height)

        output_shapes = _describe_output_shapes(outputs)
        resolved_profile, warning = self._resolve_profile(outputs)
        metadata = {
            "postprocess_profile": resolved_profile,
            "postprocess_layout": self.layout,
            "postprocess_output_shapes": output_shapes,
        }
        if warning:
            metadata["postprocess_warning"] = warning

        row_items: List[Dict[str, Any]] = []
        has_dense_rows = False
        bbox_format = self.bbox_format
        score_mode = self.score_mode
        confidence_threshold = float(self.config.get("confidence", 0.6))

        if resolved_profile == "dense":
            row_items, has_dense_rows = _collect_row_items_from_dense_outputs(
                outputs, self.class_count, score_mode, confidence_threshold
            )
        elif resolved_profile == "head_decoded":
            row_items, has_dense_rows = self._collect_decoded_head_rows(
                outputs, confidence_threshold=confidence_threshold
            )
        elif resolved_profile == "head_anchor_based":
            row_items, has_dense_rows = self._collect_anchor_based_rows(
                outputs, confidence_threshold=confidence_threshold
            )
            bbox_format = "xywh"
            score_mode = "objectness_class"
        elif resolved_profile == "head_dfl":
            row_items, has_dense_rows = self._collect_dfl_head_rows(
                outputs, confidence_threshold=confidence_threshold
            )
            bbox_format = "xyxy"
            score_mode = "class_only"
        else:
            return [], [], metadata

        if not row_items and not has_dense_rows and warning is None:
            metadata["postprocess_warning"] = (
                "模型输出未能匹配当前后处理适配配置，请根据 output shape 调整 profile/layout/anchors/strides。"
            )

        detections, details = _build_detections_from_rows(
            row_items=row_items,
            classes=self.classes,
            config=self.config,
            frame_shape=frame_shape,
            input_width=input_width,
            input_height=input_height,
            scale=scale,
            pad_x=pad_x,
            pad_y=pad_y,
            class_count=self.class_count,
            bbox_format=bbox_format,
            score_mode=score_mode,
        )
        return detections, details, metadata

    def _resolve_profile(self, outputs: List[Any]) -> Tuple[str, Optional[str]]:
        if self.profile in ("dense", "head_decoded", "head_anchor_based", "head_dfl"):
            return self.profile, None

        if any(_looks_like_spatial_head_output(output) for output in (outputs or [])):
            if self.anchors:
                return "head_anchor_based", None

            if self._can_resolve_dfl_profile(outputs):
                return "head_dfl", None

            for output_idx, output in enumerate(outputs or []):
                if self._normalize_decoded_head(output, output_idx, allow_multi_anchor=False) is not None:
                    return "head_decoded", None

            warning = (
                "检测到多分支/raw head 输出，但缺少可用的模型级后处理配置。"
                "请为该模型设置 postprocess_profile 或 model_postprocess。"
            )
            self._warn_once(warning)
            return "unsupported", warning

        return "dense", None

    @staticmethod
    def _logit_pre_filter_threshold(confidence_threshold: Optional[float]) -> Optional[float]:
        """Return a conservative raw-logit lower bound for sigmoid(x) >= confidence_threshold."""
        if confidence_threshold is None:
            return None
        conf = float(confidence_threshold)
        if not np.isfinite(conf) or conf <= 0.0:
            return None
        if conf >= 1.0:
            # sigmoid(x) in float32 saturates to 1.0 around x >= 16.0
            return 15.0
        return float(np.log(conf / (1.0 - conf))) - 1e-4

    def _collect_decoded_head_rows(
        self,
        outputs: List[Any],
        confidence_threshold: Optional[float] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        row_items = []
        matched_any = False
        conf = float(confidence_threshold) if confidence_threshold is not None else 0.0
        for output_idx, output in enumerate(outputs or []):
            rows = self._normalize_decoded_head(output, output_idx)
            if rows is None or rows.size == 0:
                continue
            matched_any = True
            rows_f32 = np.asarray(rows, dtype=np.float32)
            if conf > 0.0:
                indices = _dense_candidate_indices(rows_f32, self.class_count, self.score_mode, conf)
            else:
                indices = range(rows_f32.shape[0])
            for row_idx in indices:
                row_items.append({
                    "row": rows_f32[row_idx].reshape(-1),
                    "output_index": output_idx,
                    "row_index": int(row_idx),
                    "branch_index": output_idx,
                })
        return row_items, matched_any

    def _collect_anchor_based_rows(
        self,
        outputs: List[Any],
        confidence_threshold: Optional[float] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        row_items = []
        matched_any = False
        apply_sigmoid = self._should_apply_sigmoid(default=True)
        logit_threshold = self._logit_pre_filter_threshold(confidence_threshold) if apply_sigmoid else None
        raw_prob_threshold = (
            float(confidence_threshold) - 1e-6
            if (not apply_sigmoid and confidence_threshold is not None and 0.0 < float(confidence_threshold) <= 1.0)
            else None
        )

        for output_idx, output in enumerate(outputs or []):
            normalized = self._normalize_anchor_head(output, output_idx)
            if normalized is None:
                continue
            matched_any = True

            head, stride, branch_anchors = normalized
            head_f32 = head.astype(np.float32, copy=False)
            anchor_count, grid_h, grid_w, attr_count = head_f32.shape

            # Pre-filter cells before sigmoid, meshgrid, and box decoding.
            # Because sigmoid(obj) * sigmoid(cls) <= min(sigmoid(obj), sigmoid(cls)),
            # filtering both objectness and max class logit by logit_threshold is exact.
            mask: Optional[np.ndarray] = None
            if attr_count >= 5:
                if logit_threshold is not None:
                    mask = head_f32[..., 4] >= logit_threshold
                    if attr_count > 5 and np.any(mask):
                        mask &= np.max(head_f32[..., 5:], axis=-1) >= logit_threshold
                elif raw_prob_threshold is not None:
                    obj_raw = head_f32[..., 4]
                    if float(np.min(obj_raw)) >= 0.0 and float(np.max(obj_raw)) <= 1.0:
                        mask = obj_raw >= raw_prob_threshold

            if mask is not None:
                aa, yy, xx = np.nonzero(mask)
                if aa.size == 0:
                    continue
                sel = head_f32[aa, yy, xx]
                if apply_sigmoid:
                    sel = _sigmoid(sel)
                anchors = np.asarray(branch_anchors, dtype=np.float32)
                sel_anchors = anchors[aa]
                decoded = np.empty_like(sel)
                decoded[:, 0] = (sel[:, 0] * 2.0 - 0.5 + xx.astype(np.float32)) * stride
                decoded[:, 1] = (sel[:, 1] * 2.0 - 0.5 + yy.astype(np.float32)) * stride
                decoded[:, 2] = (sel[:, 2] * 2.0) ** 2 * sel_anchors[:, 0]
                decoded[:, 3] = (sel[:, 3] * 2.0) ** 2 * sel_anchors[:, 1]
                decoded[:, 4:] = sel[:, 4:]
                flat_indices = (aa * grid_h + yy) * grid_w + xx
                for idx in range(decoded.shape[0]):
                    row_items.append({
                        "row": decoded[idx],
                        "output_index": output_idx,
                        "row_index": int(flat_indices[idx]),
                        "branch_index": output_idx,
                    })
                continue

            preds = _sigmoid(head_f32) if apply_sigmoid else head_f32
            grid_y, grid_x = np.meshgrid(
                np.arange(grid_h, dtype=np.float32),
                np.arange(grid_w, dtype=np.float32),
                indexing="ij",
            )
            grid_x = grid_x[None, :, :, None]
            grid_y = grid_y[None, :, :, None]
            anchors = np.asarray(branch_anchors, dtype=np.float32).reshape(anchor_count, 1, 1, 2)

            decoded = np.empty_like(preds)
            decoded[..., 0] = (preds[..., 0] * 2.0 - 0.5 + grid_x[..., 0]) * stride
            decoded[..., 1] = (preds[..., 1] * 2.0 - 0.5 + grid_y[..., 0]) * stride
            decoded[..., 2] = (preds[..., 2] * 2.0) ** 2 * anchors[..., 0]
            decoded[..., 3] = (preds[..., 3] * 2.0) ** 2 * anchors[..., 1]
            decoded[..., 4:] = preds[..., 4:]

            rows = decoded.reshape(-1, attr_count)
            for row_idx, row in enumerate(rows):
                row_items.append({
                    "row": np.asarray(row, dtype=np.float32).reshape(-1),
                    "output_index": output_idx,
                    "row_index": row_idx,
                    "branch_index": output_idx,
                })

        if not matched_any:
            warning = (
                "anchor-based 后处理未能匹配输出 shape，请检查 model_postprocess 中的 anchors/strides/layout。"
            )
            self._warn_once(warning)
        return row_items, matched_any

    def _collect_dfl_head_rows(
        self,
        outputs: List[Any],
        confidence_threshold: Optional[float] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        row_items = []
        matched_any = False
        apply_sigmoid = self._should_apply_sigmoid(default=True)
        logit_threshold = self._logit_pre_filter_threshold(confidence_threshold) if apply_sigmoid else None
        raw_prob_threshold = (
            float(confidence_threshold) - 1e-6
            if (not apply_sigmoid and confidence_threshold is not None and 0.0 < float(confidence_threshold) <= 1.0)
            else None
        )

        for group in self._group_spatial_outputs(outputs):
            box_item = self._select_dfl_box_item(group)
            cls_item = self._select_dfl_class_item(group, box_item)
            if box_item is None or cls_item is None:
                continue

            box_cf = box_item["channels_first"]
            cls_cf = cls_item["channels_first"]
            obj_item = self._select_dfl_objectness_item(group, box_item, cls_item)
            reg_max = self._resolve_reg_max(box_cf.shape[0])
            if reg_max <= 1 or box_cf.shape[0] != reg_max * 4:
                continue

            grid_h, grid_w = int(box_cf.shape[1]), int(box_cf.shape[2])
            stride = self._resolve_spatial_stride(grid_h, grid_w, box_item["output_index"])
            if stride <= 0:
                continue
            matched_any = True

            cls_f32 = cls_cf.astype(np.float32, copy=False)
            obj_f32 = obj_item["channels_first"].astype(np.float32, copy=False) if obj_item is not None else None

            # Pre-filter spatial cells in logit/score space BEFORE running DFL softmax or meshgrid.
            mask: Optional[np.ndarray] = None
            if logit_threshold is not None:
                mask = np.max(cls_f32, axis=0) >= logit_threshold
                if obj_f32 is not None and np.any(mask):
                    mask &= obj_f32[0] >= logit_threshold
            elif raw_prob_threshold is not None and obj_f32 is None:
                if float(np.min(cls_f32)) >= 0.0 and float(np.max(cls_f32)) <= 1.0:
                    mask = np.max(cls_f32, axis=0) >= raw_prob_threshold

            bins = np.arange(reg_max, dtype=np.float32)
            out_idx = int(box_item["output_index"])

            if mask is not None:
                ys, xs = np.nonzero(mask)
                if ys.size == 0:
                    continue
                # Gather only K surviving spatial cells: (4*reg_max, K) -> (K, 4, reg_max)
                box_sel = box_cf[:, ys, xs].astype(np.float32, copy=False).reshape(4, reg_max, -1)
                box_logits = np.transpose(box_sel, (2, 0, 1))
                box_logits = box_logits - np.max(box_logits, axis=-1, keepdims=True)
                box_probs = np.exp(box_logits)
                box_probs = box_probs / np.clip(np.sum(box_probs, axis=-1, keepdims=True), 1e-9, None)
                distances = np.sum(box_probs * bins, axis=-1) * stride  # (K, 4)

                cls_sel = cls_f32[:, ys, xs]  # (C, K)
                if apply_sigmoid:
                    cls_sel = _sigmoid(cls_sel)
                if obj_f32 is not None:
                    obj_sel = obj_f32[:, ys, xs]
                    if apply_sigmoid:
                        obj_sel = _sigmoid(obj_sel)
                    cls_sel = cls_sel * obj_sel
                cls_sel = np.ascontiguousarray(cls_sel.T, dtype=np.float32)  # (K, C)

                center_x = (xs.astype(np.float32) + 0.5) * stride
                center_y = (ys.astype(np.float32) + 0.5) * stride
                k = ys.size
                rows_mat = np.empty((k, 4 + cls_sel.shape[1]), dtype=np.float32)
                rows_mat[:, 0] = center_x - distances[:, 0]
                rows_mat[:, 1] = center_y - distances[:, 1]
                rows_mat[:, 2] = center_x + distances[:, 2]
                rows_mat[:, 3] = center_y + distances[:, 3]
                rows_mat[:, 4:] = cls_sel

                flat_indices = ys * grid_w + xs
                for idx in range(k):
                    row_items.append({
                        "row": rows_mat[idx],
                        "output_index": out_idx,
                        "row_index": int(flat_indices[idx]),
                        "branch_index": out_idx,
                    })
                continue

            box_logits = box_cf.astype(np.float32, copy=False).reshape(4, reg_max, grid_h, grid_w)
            box_logits = np.transpose(box_logits, (2, 3, 0, 1))
            box_logits = box_logits - np.max(box_logits, axis=-1, keepdims=True)
            box_probs = np.exp(box_logits)
            box_probs = box_probs / np.clip(np.sum(box_probs, axis=-1, keepdims=True), 1e-9, None)
            distances = np.sum(box_probs * bins, axis=-1) * stride

            cls_scores = _sigmoid(cls_f32) if apply_sigmoid else cls_f32
            cls_scores = np.transpose(cls_scores, (1, 2, 0))
            if obj_f32 is not None:
                objectness = _sigmoid(obj_f32) if apply_sigmoid else obj_f32
                cls_scores = cls_scores * np.transpose(objectness, (1, 2, 0))

            grid_y, grid_x = np.meshgrid(
                np.arange(grid_h, dtype=np.float32),
                np.arange(grid_w, dtype=np.float32),
                indexing="ij",
            )
            center_x = (grid_x + 0.5) * stride
            center_y = (grid_y + 0.5) * stride

            rows_mat = np.empty((grid_h * grid_w, 4 + cls_scores.shape[-1]), dtype=np.float32)
            rows_mat[:, 0] = (center_x - distances[..., 0]).reshape(-1)
            rows_mat[:, 1] = (center_y - distances[..., 1]).reshape(-1)
            rows_mat[:, 2] = (center_x + distances[..., 2]).reshape(-1)
            rows_mat[:, 3] = (center_y + distances[..., 3]).reshape(-1)
            rows_mat[:, 4:] = cls_scores.reshape(-1, cls_scores.shape[-1])

            for row_idx in range(rows_mat.shape[0]):
                row_items.append({
                    "row": rows_mat[row_idx],
                    "output_index": out_idx,
                    "row_index": row_idx,
                    "branch_index": out_idx,
                })

        if not matched_any:
            warning = (
                "DFL/head-split 后处理未能匹配输出 shape，请检查 model_postprocess 中的 reg_max/strides/layout。"
            )
            self._warn_once(warning)
        return row_items, matched_any

    def _normalize_decoded_head(
        self,
        output: Any,
        output_idx: int,
        allow_multi_anchor: bool = True
    ) -> Optional[np.ndarray]:
        arr = _squeeze_output_array(output)
        if arr.size == 0:
            return None

        if arr.ndim == 2 and arr.shape[1] >= 6:
            return arr.astype(np.float32, copy=False)

        if arr.ndim == 3:
            if self.layout in ("auto", "channels_last") and arr.shape[-1] >= 6:
                return arr.reshape(-1, arr.shape[-1]).astype(np.float32, copy=False)

            if self.layout in ("auto", "channels_first"):
                attr_count, anchor_count = self._guess_attr_count(arr.shape[0], output_idx)
                if attr_count >= 6 and anchor_count > 0:
                    if not allow_multi_anchor and anchor_count > 1:
                        return None
                    reshaped = arr.reshape(anchor_count, attr_count, arr.shape[1], arr.shape[2])
                    reshaped = np.transpose(reshaped, (0, 2, 3, 1))
                    return reshaped.reshape(-1, attr_count).astype(np.float32, copy=False)

        if arr.ndim == 4 and arr.shape[-1] >= 6:
            if self.layout in ("auto", "anchors_first") and arr.shape[0] in self._candidate_anchor_counts(output_idx):
                return arr.reshape(-1, arr.shape[-1]).astype(np.float32, copy=False)
            if self.layout in ("auto", "anchors_last") and arr.shape[2] in self._candidate_anchor_counts(output_idx):
                return arr.reshape(-1, arr.shape[-1]).astype(np.float32, copy=False)
            if self.layout == "auto":
                return arr.reshape(-1, arr.shape[-1]).astype(np.float32, copy=False)

        return None

    def _normalize_anchor_head(
        self,
        output: Any,
        output_idx: int
    ) -> Optional[Tuple[np.ndarray, float, List[List[float]]]]:
        arr = _squeeze_output_array(output)
        if arr.size == 0:
            return None

        branch_anchors = self.anchors[output_idx] if output_idx < len(self.anchors) else []
        anchor_count = len(branch_anchors) or self.anchor_count
        if anchor_count <= 0:
            return None

        head = None
        if arr.ndim == 3:
            channel_dim, grid_h, grid_w = arr.shape
            if channel_dim % anchor_count != 0:
                return None
            attr_count = channel_dim // anchor_count
            if attr_count < 5:
                return None
            head = arr.reshape(anchor_count, attr_count, grid_h, grid_w)
            head = np.transpose(head, (0, 2, 3, 1))
        elif arr.ndim == 4 and arr.shape[-1] >= 5:
            if arr.shape[0] == anchor_count:
                head = arr
            elif arr.shape[2] == anchor_count:
                head = np.transpose(arr, (2, 0, 1, 3))

        if head is None or not branch_anchors:
            return None

        stride = 0.0
        if output_idx < len(self.strides):
            stride = float(self.strides[output_idx])
        elif len(self.strides) == 1:
            stride = float(self.strides[0])
        else:
            grid_h = head.shape[1]
            grid_w = head.shape[2]
            stride_h = self.input_height / float(grid_h) if grid_h > 0 else 0.0
            stride_w = self.input_width / float(grid_w) if grid_w > 0 else 0.0
            if stride_h > 0 and stride_w > 0 and abs(stride_h - stride_w) <= 1.0:
                stride = (stride_h + stride_w) / 2.0

        if stride <= 0:
            return None

        return head.astype(np.float32, copy=False), stride, branch_anchors

    def _normalize_spatial_output(self, output: Any) -> Optional[np.ndarray]:
        arr = _squeeze_output_array(output)
        if arr.size == 0 or arr.ndim != 3:
            return None

        if self.layout == "channels_first":
            if arr.shape[1] <= 1 or arr.shape[2] <= 1:
                return None
            return arr.astype(np.float32, copy=False)

        if self.layout == "channels_last":
            if arr.shape[0] <= 1 or arr.shape[1] <= 1:
                return None
            return np.transpose(arr, (2, 0, 1)).astype(np.float32, copy=False)

        first_is_channel = arr.shape[0] < arr.shape[1] and arr.shape[0] < arr.shape[2]
        last_is_channel = arr.shape[2] < arr.shape[0] and arr.shape[2] < arr.shape[1]

        if first_is_channel and arr.shape[1] > 1 and arr.shape[2] > 1:
            return arr.astype(np.float32, copy=False)
        if last_is_channel and arr.shape[0] > 1 and arr.shape[1] > 1:
            return np.transpose(arr, (2, 0, 1)).astype(np.float32, copy=False)
        return None

    def _group_spatial_outputs(self, outputs: List[Any]) -> List[List[Dict[str, Any]]]:
        groups: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
        for output_idx, output in enumerate(outputs or []):
            normalized = self._normalize_spatial_output(output)
            if normalized is None:
                continue
            key = (int(normalized.shape[1]), int(normalized.shape[2]))
            groups.setdefault(key, []).append({
                "output_index": output_idx,
                "channels_first": normalized,
                "channel_count": int(normalized.shape[0]),
            })
        return list(groups.values())

    def _resolve_reg_max(self, channel_count: int) -> int:
        if self.reg_max > 1:
            return self.reg_max if channel_count == self.reg_max * 4 else 0
        if channel_count % 4 == 0:
            inferred = channel_count // 4
            if inferred > 1:
                return inferred
        return 0

    def _select_dfl_box_item(self, group: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        candidates = []
        for item in group:
            reg_max = self._resolve_reg_max(item["channel_count"])
            if reg_max > 1:
                is_exact_reg = 1 if (self.reg_max > 1 and reg_max == self.reg_max) else 0
                is_not_cls = 1 if (self.class_count <= 0 or item["channel_count"] != self.class_count) else 0
                candidates.append((is_exact_reg, is_not_cls, reg_max, item))
        if not candidates:
            return None
        candidates.sort(key=lambda entry: (entry[0], entry[1], entry[2]), reverse=True)
        return candidates[0][3]

    def _select_dfl_class_item(
        self,
        group: List[Dict[str, Any]],
        box_item: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        candidates = []
        for item in group:
            if box_item is not None and item["output_index"] == box_item["output_index"]:
                continue
            if item["channel_count"] <= 0:
                continue
            candidates.append(item)

        if not candidates:
            return None

        if self.class_count > 0:
            exact = [item for item in candidates if item["channel_count"] == self.class_count]
            if exact:
                return exact[0]

        non_objectness = [item for item in candidates if item["channel_count"] > 1]
        if non_objectness:
            non_objectness.sort(key=lambda item: item["channel_count"], reverse=True)
            return non_objectness[0]
        return None

    def _select_dfl_objectness_item(
        self,
        group: List[Dict[str, Any]],
        box_item: Optional[Dict[str, Any]],
        cls_item: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        for item in group:
            if box_item is not None and item["output_index"] == box_item["output_index"]:
                continue
            if cls_item is not None and item["output_index"] == cls_item["output_index"]:
                continue
            if item["channel_count"] == 1:
                return item
        return None

    def _resolve_spatial_stride(self, grid_h: int, grid_w: int, output_idx: int) -> float:
        if output_idx < len(self.strides):
            return float(self.strides[output_idx])
        if len(self.strides) == 1:
            return float(self.strides[0])

        stride_h = self.input_height / float(grid_h) if grid_h > 0 else 0.0
        stride_w = self.input_width / float(grid_w) if grid_w > 0 else 0.0
        if stride_h > 0 and stride_w > 0 and abs(stride_h - stride_w) <= 1.0:
            return (stride_h + stride_w) / 2.0
        return 0.0

    def _can_resolve_dfl_profile(self, outputs: List[Any]) -> bool:
        for group in self._group_spatial_outputs(outputs):
            box_item = self._select_dfl_box_item(group)
            cls_item = self._select_dfl_class_item(group, box_item)
            if box_item is None or cls_item is None:
                continue
            reg_max = self._resolve_reg_max(box_item["channel_count"])
            if reg_max <= 1:
                continue
            stride = self._resolve_spatial_stride(
                box_item["channels_first"].shape[1],
                box_item["channels_first"].shape[2],
                box_item["output_index"],
            )
            if stride > 0:
                return True
        return False

    def _guess_attr_count(self, channel_dim: int, output_idx: int) -> Tuple[int, int]:
        expected_counts = []
        if self.class_count > 0:
            expected_counts.extend([4 + self.class_count, 5 + self.class_count])

        candidate_anchor_counts = self._candidate_anchor_counts(output_idx)
        for anchor_count in candidate_anchor_counts:
            if anchor_count <= 0:
                continue
            for attr_count in expected_counts:
                if attr_count >= 6 and channel_dim == anchor_count * attr_count:
                    return attr_count, anchor_count

        if self.class_count <= 0 and channel_dim >= 6:
            return channel_dim, 1

        for anchor_count in candidate_anchor_counts:
            if anchor_count <= 0:
                continue
            if channel_dim % anchor_count != 0:
                continue
            attr_count = channel_dim // anchor_count
            if attr_count >= 6:
                return attr_count, anchor_count

        return 0, 0

    def _candidate_anchor_counts(self, output_idx: int) -> List[int]:
        candidates = []
        if output_idx < len(self.anchors):
            candidates.append(len(self.anchors[output_idx]))
        if self.anchor_count > 0:
            candidates.append(self.anchor_count)
        candidates.extend([1, 3])

        deduped = []
        for item in candidates:
            if item > 0 and item not in deduped:
                deduped.append(item)
        return deduped

    def _should_apply_sigmoid(self, default: bool) -> bool:
        value = self.apply_sigmoid
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in ("true", "1", "yes", "on"):
                return True
            if normalized in ("false", "0", "no", "off"):
                return False
        return default

    def _get_option(self, *keys: str, default: Any = None) -> Any:
        for key in keys:
            value = self.config.get(key)
            if value not in (None, ""):
                return value

        for key in keys:
            value = self.adapter_config.get(key)
            if value not in (None, ""):
                return value

        for key in keys:
            value = self.model_info.get(key)
            if value not in (None, ""):
                return value

        return default

    def _warn_once(self, message: str):
        if message in self._warnings_emitted:
            return
        self._warnings_emitted.add(message)
        logger.warning(f"[YoloOutputAdapter] {message}")


class BaseYoloBackend:
    def __init__(self, model_path: str, model_info: Dict[str, Any], config: Dict[str, Any]):
        self.model_path = model_path
        self.model_info = model_info
        self.config = config
        self.model = None
        self.classes = parse_classes(model_info)
        metadata_w, metadata_h = parse_input_shape(model_info.get("input_shape"))
        input_w = int(config.get("input_width") or metadata_w or 640)
        input_h = int(config.get("input_height") or metadata_h or 640)
        self.input_width = input_w
        self.input_height = input_h
        self.output_adapter = YoloOutputAdapter(
            model_info=model_info,
            config=config,
            classes=self.classes,
            input_width=self.input_width,
            input_height=self.input_height,
        )

    @property
    def name(self) -> str:
        raise NotImplementedError

    def infer(self, frame: np.ndarray) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
        raise NotImplementedError

    def cleanup(self):
        if self.model is not None and hasattr(self.model, "close"):
            self.model.close()
        self.model = None


class UltralyticsBackend(BaseYoloBackend):
    @property
    def name(self) -> str:
        return "ultralytics"

    def __init__(self, model_path: str, model_info: Dict[str, Any], config: Dict[str, Any]):
        super().__init__(model_path, model_info, config)
        runtime_class = _load_ultralytics()
        if runtime_class is None:
            if _SHARED_INFERENCE_CLIENT_MODE:
                # 客户端进程按设计不本地加载 ultralytics;走到这里说明本应委托给
                # model worker 的节点错误地走了本地加载路径(多见于 create_backend
                # 的 shared 分支未命中),请检查 SHARED_INFERENCE_WORKER 配置。
                raise ImportError(
                    "当前进程为共享推理客户端，按设计不本地加载 ultralytics"
                    "（若此处被触发，请检查 SHARED_INFERENCE_WORKER / "
                    "create_backend 的 shared 分支是否生效）"
                )
            # 非客户端模式:已尝试本地 import ultralytics 但失败。透出真实异常,
            # 而不是笼统的"未安装"(曾掩盖 libcudnn.so.9 缺失这类环境问题)。
            raise ImportError(
                "加载 ultralytics 失败：已尝试本地 import 但抛出异常。"
                f"真实异常: {type(ULTRALYTICS_IMPORT_ERROR).__name__}"
                f": {ULTRALYTICS_IMPORT_ERROR}"
            ) from ULTRALYTICS_IMPORT_ERROR
        self.model = runtime_class(model_path)

    @staticmethod
    def _predict_kwargs(config: Dict[str, Any]) -> Dict[str, Any]:
        kwargs = {
            "save": False,
            "conf": float(config.get("confidence", 0.6)),
            "iou": float(config.get("nms_iou", 0.7)),
            "verbose": False,
        }
        class_filter = config.get("class_filter", [])
        if class_filter:
            kwargs["classes"] = class_filter
        return kwargs

    def _runtime_predict_kwargs(self, config: Dict[str, Any]) -> Dict[str, Any]:
        return {
            **self._predict_kwargs(config),
            "imgsz": [int(self.input_height), int(self.input_width)],
        }

    @staticmethod
    def _parse_result(result, config: Dict[str, Any]):
        detections = []
        details = []
        if result is not None:
            for det in result.boxes.data.tolist():
                x1, y1, x2, y2, conf, cls = det
                class_name = result.names[int(cls)]
                detections.append({
                    "box": (x1, y1, x2, y2),
                    "label": class_name,
                    "label_name": config.get("label_name") or class_name,
                    "class": int(cls),
                    "confidence": float(conf),
                })
                details.append({
                    "box": [float(x1), float(y1), float(x2), float(y2)],
                    "confidence": float(conf),
                    "class": int(cls),
                    "class_name": class_name,
                })

        return detections, details, {
            "inference_mode": "letterbox",
            "nms_iou": float(config.get("nms_iou", 0.7)),
        }

    def infer(self, frame: np.ndarray):
        results = self.model.predict(
            _rgb_frame_to_bgr(frame),
            **self._runtime_predict_kwargs(self.config),
        )
        result = results[0] if results and len(results) > 0 else None
        return self._parse_result(result, self.config)

    def infer_batch(self, frames: List[np.ndarray], configs: List[Dict[str, Any]]):
        if not frames:
            return []
        if len(frames) != len(configs):
            raise ValueError("frames/configs batch length mismatch")
        results = self.model.predict(
            [_rgb_frame_to_bgr(frame) for frame in frames],
            **self._runtime_predict_kwargs(configs[0]),
        )
        parsed = []
        for index, config in enumerate(configs):
            result = results[index] if results and index < len(results) else None
            parsed.append(self._parse_result(result, config))
        return parsed


class SharedInferenceBackend(BaseYoloBackend):
    """Lightweight proxy to the process-global shared model service."""

    backend_name = "shared"

    @property
    def name(self) -> str:
        return self.backend_name

    def __init__(self, model_path: str, model_info: Dict[str, Any], config: Dict[str, Any]):
        super().__init__(model_path, model_info, config)
        from app.core.shared_inference import SharedInferenceClient

        self.client = SharedInferenceClient(model_path, model_info, config)
        self.model = self.client
        self._overload_count = 0
        self._last_overload_log_at = float("-inf")

    def infer(self, frame: np.ndarray):
        from app.core.shared_inference import SharedInferenceOverloaded

        try:
            return self._infer_shared(frame)
        except SharedInferenceOverloaded as exc:
            return self._overloaded_result(exc)

    def _overloaded_result(self, error):
        self._overload_count += 1
        now = time.monotonic()
        if now - self._last_overload_log_at >= 10.0:
            logger.warning(f"共享推理调度已丢弃 {self._overload_count} 个分析帧: {error}")
            self._overload_count = 0
            self._last_overload_log_at = now
        return [], [], {
            "shared_inference": True,
            "overloaded": True,
            "inference_mode": "letterbox",
            "nms_iou": float(self.config.get("nms_iou", 0.7)),
            **({
                "rknn_scheduled": True,
                "execution_state": "skipped",
                "reason_code": str(error),
            } if error.rknn_scheduled else {}),
        }

    def _infer_shared(self, frame: np.ndarray):
        response = self.client.infer(frame, self.config)
        metadata = dict(response.get("metadata") or {})
        metadata["shared_inference"] = True
        metadata["model_key"] = self.client.model_key
        return response.get("detections") or [], response.get("details") or [], metadata

    def cleanup(self):
        if getattr(self, "client", None) is not None:
            self.client.close()
            self.client = None
        self.model = None


class SharedUltralyticsBackend(SharedInferenceBackend):
    backend_name = "ultralytics"


class SharedRKNNBackend(SharedInferenceBackend):
    backend_name = "rknn"

    def infer_slices(self, frame, boxes):
        from app.core.shared_inference import SharedInferenceOverloaded

        try:
            response = self.client.infer_slices(frame, self.config, boxes)
        except SharedInferenceOverloaded as exc:
            return [self._overloaded_result(exc)]
        if response is None:
            return None
        return [
            (item["detections"], item["details"], {**item["metadata"], "shared_inference": True})
            for item in response["slices"]
        ]

    def infer(self, frame: np.ndarray, *, shared_frame_view=None):
        if shared_frame_view is None:
            return super().infer(frame)
        from app.core.shared_inference import (
            SharedInferenceOverloaded,
            _client_request_config,
            live_inference_frame,
        )

        signature = json.dumps(_client_request_config(self.client.spec, self.config), sort_keys=True)
        key = ("shared_rknn", self.client.model_key, signature)
        started = time.perf_counter()

        def request_frame():
            try:
                return self._infer_shared(frame)
            except SharedInferenceOverloaded as exc:
                if not exc.rknn_scheduled:
                    raise
                # A discarded frame is shared with later callers of this
                # frame too, so a slow branch cannot enqueue it again.
                return self._overloaded_result(exc)

        try:
            result, hit = shared_frame_view.infer_once(key, request_frame)
        except SharedInferenceOverloaded as exc:
            return self._overloaded_result(exc)
        detections, details, metadata = copy.deepcopy(result)
        live_frame = live_inference_frame.get()
        if live_frame is not None and metadata.get("rknn_scheduled"):
            live_frame.skip_reason = metadata["reason_code"]
        metadata["rknn_cache_hit"] = hit
        if hit:
            for field in (
                "rknn_preprocess_ms", "rknn_lock_wait_ms", "rknn_native_ms",
                "rknn_postprocess_ms", "rknn_scheduler_wait_ms",
            ):
                metadata.pop(field, None)
            metadata["rknn_cache_wait_ms"] = (time.perf_counter() - started) * 1000
        return detections, details, metadata


def _sahi_axis_starts(total_size: int, slice_size: int, overlap_ratio: float) -> List[int]:
    """Return starts that cover an axis completely, including its far edge."""
    total_size = max(1, int(total_size))
    slice_size = max(1, int(slice_size))
    if slice_size >= total_size:
        return [0]

    stride = max(1, int(round(slice_size * (1.0 - float(overlap_ratio)))))
    last_start = total_size - slice_size
    starts = list(range(0, last_start + 1, stride))
    if starts[-1] != last_start:
        starts.append(last_start)
    return starts


def build_sahi_slice_boxes(
    frame_shape: Tuple[int, ...],
    slice_width: int,
    slice_height: int,
    overlap_width_ratio: float = 0.2,
    overlap_height_ratio: float = 0.2,
    max_slices: Optional[int] = None,
) -> List[List[int]]:
    """Build ``[x1, y1, x2, y2]`` windows for sliced YOLO inference."""
    frame_height, frame_width = int(frame_shape[0]), int(frame_shape[1])
    x_starts = _sahi_axis_starts(frame_width, slice_width, overlap_width_ratio)
    y_starts = _sahi_axis_starts(frame_height, slice_height, overlap_height_ratio)
    slice_count = len(x_starts) * len(y_starts)
    if max_slices is not None and slice_count > int(max_slices):
        raise ValueError(
            f"SAHI 切片数 {slice_count} 超过限制 {int(max_slices)}；"
            "请增大切片尺寸、减小重叠率或调整 sahi_max_slices"
        )
    return [
        [
            x_start,
            y_start,
            min(frame_width, x_start + int(slice_width)),
            min(frame_height, y_start + int(slice_height)),
        ]
        for y_start in y_starts
        for x_start in x_starts
    ]


def _sahi_focus_regions(raw_regions):
    if raw_regions is None or (isinstance(raw_regions, str) and not raw_regions.strip()):
        return []
    message = "sahi_focus_regions 必须是由 [x1, y1, x2, y2] 组成的列表，坐标为 0 到 1，最多 32 个区域"
    if isinstance(raw_regions, str):
        try:
            raw_regions = json.loads(raw_regions)
        except ValueError as exc:
            raise ValueError(message) from exc
    if not isinstance(raw_regions, list) or len(raw_regions) > 32:
        raise ValueError(message)
    for box in raw_regions:
        if (
            not isinstance(box, (list, tuple)) or len(box) != 4
            or any(type(value) not in (int, float) for value in box)
            or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
        ):
            raise ValueError(message)
    return raw_regions


def _sahi_focus_boxes(frame_shape, regions, width, height, overlap_x, overlap_y, limit):
    frame_height, frame_width = frame_shape[:2]
    boxes = {}
    for x1, y1, x2, y2 in regions:
        left, top = int(x1 * frame_width), int(y1 * frame_height)
        right, bottom = int(np.ceil(x2 * frame_width)), int(np.ceil(y2 * frame_height))
        for x, y, end_x, end_y in build_sahi_slice_boxes(
            (bottom - top, right - left), width, height, overlap_x, overlap_y,
        ):
            boxes[(left + x, top + y, left + end_x, top + end_y)] = None
            if len(boxes) >= limit:
                return []
    return [list(box) for box in boxes]


def _sahi_item_box(item: Dict[str, Any]) -> Optional[List[float]]:
    box = item.get("box") if isinstance(item, dict) else None
    if not isinstance(box, (list, tuple, np.ndarray)) or len(box) < 4:
        return None
    try:
        return [float(value) for value in box[:4]]
    except (TypeError, ValueError):
        return None


def _remap_sahi_items(
    items: Optional[List[Dict[str, Any]]],
    slice_box: List[int],
    slice_index: int,
    annotate_slice: bool = False,
) -> List[Dict[str, Any]]:
    offset_x, offset_y = float(slice_box[0]), float(slice_box[1])
    remapped = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        mapped_item = dict(item)
        box = _sahi_item_box(item)
        if box is not None:
            mapped_item["box"] = [
                box[0] + offset_x,
                box[1] + offset_y,
                box[2] + offset_x,
                box[3] + offset_y,
            ]
        if annotate_slice:
            mapped_item["sahi_slice_index"] = int(slice_index)
        remapped.append(mapped_item)
    return remapped


def _sahi_class_key(item: Dict[str, Any]) -> Any:
    class_id = item.get("class")
    if class_id is not None:
        return class_id
    return item.get("label") or item.get("label_name") or item.get("class_name")


def _sahi_match_score(box_a: List[float], box_b: List[float], metric: str) -> float:
    intersection_width = max(0.0, min(box_a[2], box_b[2]) - max(box_a[0], box_b[0]))
    intersection_height = max(0.0, min(box_a[3], box_b[3]) - max(box_a[1], box_b[1]))
    intersection = intersection_width * intersection_height
    if intersection <= 0.0:
        return 0.0

    area_a = max(0.0, box_a[2] - box_a[0]) * max(0.0, box_a[3] - box_a[1])
    area_b = max(0.0, box_b[2] - box_b[0]) * max(0.0, box_b[3] - box_b[1])
    if metric == "ios":
        denominator = min(area_a, area_b)
    else:
        denominator = area_a + area_b - intersection
    return intersection / denominator if denominator > 0.0 else 0.0


def merge_sahi_detections(
    detections: Optional[List[Dict[str, Any]]],
    details: Optional[List[Dict[str, Any]]],
    match_threshold: float = 0.5,
    match_metric: str = "ios",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Apply class-aware greedy suppression across overlapping slices."""
    detections = list(detections or [])
    details = list(details or [])
    # Pre-extract boxes, scores, and classes once per detection and partition by class.
    by_class: Dict[Any, List[Tuple[int, Tuple[float, float, float, float], float]]] = {}
    for index, item in enumerate(detections):
        box = _sahi_item_box(item)
        if box is None:
            continue
        score = float(item.get("confidence", 0.0) or 0.0)
        by_class.setdefault(_sahi_class_key(item), []).append((index, box, score))

    kept_entries: List[Tuple[float, int]] = []
    use_ios = match_metric == "ios"
    for entries in by_class.values():
        entries.sort(key=lambda entry: entry[2], reverse=True)
        n = len(entries)
        if n == 1:
            kept_entries.append((entries[0][2], entries[0][0]))
            continue
        boxes = np.array([e[1] for e in entries], dtype=np.float64)
        x1 = boxes[:, 0]
        y1 = boxes[:, 1]
        x2 = boxes[:, 2]
        y2 = boxes[:, 3]
        areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
        suppressed = np.zeros(n, dtype=np.bool_)
        for i in range(n):
            if suppressed[i]:
                continue
            kept_entries.append((entries[i][2], entries[i][0]))
            if i + 1 >= n:
                break
            rem = np.flatnonzero(~suppressed[i + 1 :]) + (i + 1)
            if rem.size == 0:
                break
            ix1 = np.maximum(x1[i], x1[rem])
            iy1 = np.maximum(y1[i], y1[rem])
            ix2 = np.minimum(x2[i], x2[rem])
            iy2 = np.minimum(y2[i], y2[rem])
            inter = np.maximum(0.0, ix2 - ix1) * np.maximum(0.0, iy2 - iy1)
            if use_ios:
                denom = np.minimum(areas[i], areas[rem])
            else:
                denom = areas[i] + areas[rem] - inter
            valid = denom > 0.0
            scores = np.zeros_like(inter)
            scores[valid] = inter[valid] / denom[valid]
            dup = (scores > 0.0) & (scores >= match_threshold)
            if np.any(dup):
                suppressed[rem[dup]] = True

    kept_entries.sort(key=lambda pair: (-pair[0], pair[1]))
    kept_indices = [index for _, index in kept_entries]
    merged_detections = [detections[index] for index in kept_indices]
    merged_details = [details[index] for index in kept_indices if index < len(details)]
    return merged_detections, merged_details


class SahiYoloBackend:
    """Backend decorator that adds slicing and cross-slice result merging."""

    def __init__(self, backend: BaseYoloBackend, config: Dict[str, Any]):
        self.backend = backend
        self.config = config
        self.model_path = backend.model_path
        self.model_info = backend.model_info
        self.model = backend.model
        self.classes = backend.classes
        self.input_width = backend.input_width
        self.input_height = backend.input_height
        self.output_adapter = backend.output_adapter

    @property
    def name(self) -> str:
        return self.backend.name

    def infer(self, frame: np.ndarray):
        slice_width = int(self.config.get("sahi_slice_width") or self.input_width)
        slice_height = int(self.config.get("sahi_slice_height") or self.input_height)
        overlap_width_ratio = float(self.config.get("sahi_overlap_width_ratio", 0.2))
        overlap_height_ratio = float(self.config.get("sahi_overlap_height_ratio", 0.2))
        max_slices = int(self.config.get("sahi_max_slices", 64))
        slice_boxes = build_sahi_slice_boxes(
            frame.shape,
            slice_width=slice_width,
            slice_height=slice_height,
            overlap_width_ratio=overlap_width_ratio,
            overlap_height_ratio=overlap_height_ratio,
            max_slices=max_slices,
        )

        baseline_slice_count = len(slice_boxes)
        full_frame_box = [0, 0, int(frame.shape[1]), int(frame.shape[0])]
        full_frame_requested = bool(self.config.get("sahi_include_full_frame", False))
        focus_boxes = _sahi_focus_boxes(
            frame.shape, self.config.get("sahi_focus_regions") or [],
            slice_width, slice_height, overlap_width_ratio, overlap_height_ratio,
            baseline_slice_count - 1 + int(full_frame_requested),
        )
        if focus_boxes:
            slice_boxes = focus_boxes
        full_frame_inference = bool(focus_boxes or full_frame_requested) and slice_boxes != [full_frame_box]
        inference_boxes = slice_boxes + ([full_frame_box] if full_frame_inference else [])
        parallel_results = None
        if (
            self.config.get("sahi_parallel") and len(inference_boxes) > 1
            and isinstance(self.backend, SharedRKNNBackend)
        ):
            parallel_results = self.backend.infer_slices(frame, inference_boxes)
        results = parallel_results if parallel_results is not None else (
            self.backend.infer(frame[y1:y2, x1:x2]) for x1, y1, x2, y2 in inference_boxes
        )

        aggregated_detections: List[Dict[str, Any]] = []
        aggregated_details: List[Dict[str, Any]] = []
        base_metadata: Dict[str, Any] = {}
        overloaded_slices = 0

        for slice_index, (slice_box, (detections, details, metadata)) in enumerate(
            zip(inference_boxes, results, strict=True)
        ):
            if (metadata or {}).get("execution_state") == "skipped":
                return [], [], metadata
            if not base_metadata and metadata:
                base_metadata = dict(metadata)
            if (metadata or {}).get("overloaded"):
                overloaded_slices += 1
            aggregated_detections.extend(
                _remap_sahi_items(detections, slice_box, slice_index)
            )
            aggregated_details.extend(
                _remap_sahi_items(
                    details,
                    slice_box,
                    slice_index if slice_index < len(slice_boxes) else -1,
                    annotate_slice=True,
                )
            )

        detections_before_merge = len(aggregated_detections)
        merged_detections, merged_details = merge_sahi_detections(
            aggregated_detections,
            aggregated_details,
            match_threshold=float(self.config.get("sahi_merge_threshold", 0.5)),
            match_metric=str(self.config.get("sahi_merge_metric") or "ios"),
        )
        return merged_detections, merged_details, {
            **base_metadata,
            "inference_mode": "sahi",
            "sahi_slice_width": slice_width,
            "sahi_slice_height": slice_height,
            "sahi_overlap_width_ratio": overlap_width_ratio,
            "sahi_overlap_height_ratio": overlap_height_ratio,
            "sahi_slice_count": len(slice_boxes),
            "sahi_inference_count": len(inference_boxes),
            "sahi_baseline_slice_count": baseline_slice_count,
            "sahi_focus_active": bool(focus_boxes),
            "sahi_parallel": parallel_results is not None,
            "sahi_slice_boxes": slice_boxes,
            "sahi_include_full_frame": full_frame_requested,
            "sahi_full_frame_inference": full_frame_inference,
            "sahi_merge_metric": str(self.config.get("sahi_merge_metric") or "ios"),
            "sahi_merge_threshold": float(self.config.get("sahi_merge_threshold", 0.5)),
            "sahi_detections_before_merge": detections_before_merge,
            "sahi_overloaded_slices": overloaded_slices,
        }

    def cleanup(self):
        backend = self.backend
        self.backend = None
        if backend is not None:
            backend.cleanup()
        self.model = None


def _apply_inference_mode(backend: BaseYoloBackend, config: Dict[str, Any]):
    if config.get("inference_mode") == "sahi":
        return SahiYoloBackend(backend, config)
    return backend


class _RKNNRuntimeEntry:
    def __init__(self, runtime, core_mask):
        self.runtime = runtime
        self.core_mask = core_mask
        self.references = 1
        self.inference_lock = threading.Lock()
        self.fp16_input_verified = {}


_RKNN_RUNTIME_POOL: Dict[Tuple[Any, ...], _RKNNRuntimeEntry] = {}
_RKNN_RUNTIME_POOL_LOCK = threading.RLock()
_RKNN_RUNTIME_POOL_PID = os.getpid()
_RKNN_NATIVE_THREAD_LOCK = threading.RLock()
_RKNN_NATIVE_LOCK_PATH = os.getenv(
    "RKNN_NATIVE_LOCK_PATH", "/tmp/video-ba-pipe-rknn-native.lock"
)
_RKNN_FP16_PIXEL_VALUES = (np.arange(256, dtype=np.float32) / 255.0).astype(np.float16)


@contextmanager
def _rknn_native_call_lock(core: Optional[str] = None):
    """Fence parallel access on pinned cores against all other RKNN calls."""
    if core is not None:
        import fcntl

        with open(_RKNN_NATIVE_LOCK_PATH, "a+b") as global_lock:
            fcntl.flock(global_lock, fcntl.LOCK_SH)
            with open(f"{_RKNN_NATIVE_LOCK_PATH}.{core}", "a+b") as core_lock:
                fcntl.flock(core_lock, fcntl.LOCK_EX)
                yield
        return

    with _RKNN_NATIVE_THREAD_LOCK:
        lock_file = None
        try:
            try:
                import fcntl
            except ImportError:  # pragma: no cover - RKNN deployments are Linux
                yield
                return

            lock_file = open(_RKNN_NATIVE_LOCK_PATH, "a+b")
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if lock_file is not None:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_file.close()


def _rknn_runtime_key(model_path: str, config: Dict[str, Any]) -> Tuple[Any, ...]:
    absolute_path = os.path.realpath(os.path.abspath(model_path))
    try:
        stat_result = os.stat(absolute_path)
        identity = (int(stat_result.st_size), int(stat_result.st_mtime_ns))
    except OSError:
        identity = (0, 0)
    core_mask = str(config.get("rknn_core_mask") or "auto").strip().lower()
    return absolute_path, identity, core_mask


def _ensure_rknn_pool_process() -> None:
    global _RKNN_RUNTIME_POOL, _RKNN_RUNTIME_POOL_PID
    current_pid = os.getpid()
    if current_pid != _RKNN_RUNTIME_POOL_PID:
        # A runtime created before fork must never be used by the child. Do not
        # call release() on the inherited native handle; just forget the copy.
        _RKNN_RUNTIME_POOL = {}
        _RKNN_RUNTIME_POOL_PID = current_pid


def _acquire_rknn_runtime(model_path: str, config: Dict[str, Any]):
    runtime_class = _load_rknnlite()
    if runtime_class is None:
        message = (
            "当前环境未安装 rknnlite.api，无法加载 .rknn 模型。"
            "请使用 RK3588 镜像；该镜像应内置版本匹配的 "
            "rknn-toolkit-lite2 与 /usr/lib/librknnrt.so。"
        )
        if RKNNLITE_IMPORT_ERROR is not None:
            raise ImportError(f"{message} 原始错误: {RKNNLITE_IMPORT_ERROR}") from RKNNLITE_IMPORT_ERROR
        raise ImportError(message)

    key = _rknn_runtime_key(model_path, config)
    with _RKNN_RUNTIME_POOL_LOCK:
        _ensure_rknn_pool_process()
        entry = _RKNN_RUNTIME_POOL.get(key)
        if entry is not None:
            entry.references += 1
            return key, entry

        runtime = runtime_class()
        with _rknn_native_call_lock():
            try:
                ret = runtime.load_rknn(model_path)
                if ret != 0:
                    raise RuntimeError(f"RKNNLite.load_rknn 失败，返回码: {ret}")
                core_mask = _resolve_rknn_core_mask(config)
                ret = (
                    runtime.init_runtime(core_mask=core_mask)
                    if core_mask is not None
                    else runtime.init_runtime()
                )
                if ret != 0:
                    raise RuntimeError(
                        f"RKNNLite.init_runtime 失败，返回码: {ret}。"
                        "请确认当前容器可访问 /dev/dri、/proc/device-tree/compatible，"
                        "且镜像内存在 /usr/lib/librknnrt.so"
                    )
            except Exception:
                if hasattr(runtime, "release"):
                    runtime.release()
                raise
        entry = _RKNNRuntimeEntry(runtime, core_mask)
        _RKNN_RUNTIME_POOL[key] = entry
        return key, entry


def _release_rknn_runtime(key, entry) -> None:
    with _RKNN_RUNTIME_POOL_LOCK:
        _ensure_rknn_pool_process()
        current = _RKNN_RUNTIME_POOL.get(key)
        if current is not entry:
            return
        entry.references = max(0, entry.references - 1)
        if entry.references > 0:
            return
        _RKNN_RUNTIME_POOL.pop(key, None)
        with entry.inference_lock:
            with _rknn_native_call_lock():
                if hasattr(entry.runtime, "release"):
                    entry.runtime.release()


def _reset_rknn_runtime_pool_for_tests() -> None:
    """Release all local runtimes; intended for isolated unit tests only."""
    with _RKNN_RUNTIME_POOL_LOCK:
        _ensure_rknn_pool_process()
        entries = list(_RKNN_RUNTIME_POOL.values())
        _RKNN_RUNTIME_POOL.clear()
        for entry in entries:
            with _rknn_native_call_lock():
                if hasattr(entry.runtime, "release"):
                    entry.runtime.release()


class RKNNBackend(BaseYoloBackend):
    @property
    def name(self) -> str:
        return "rknn"

    def __init__(self, model_path: str, model_info: Dict[str, Any], config: Dict[str, Any]):
        super().__init__(model_path, model_info, config)
        self.rknn_input_format = (config.get("rknn_input_format") or "rgb").lower()
        self.rknn_input_encoding = config.get("rknn_input_encoding") or "runtime"
        self._runtime_key = None
        self._runtime_entry = None
        self._runtime_key, self._runtime_entry = _acquire_rknn_runtime(model_path, config)
        self.model = self._runtime_entry.runtime

    def infer(self, frame: np.ndarray, *, shared_frame_view=None, parallel_core=None):
        entry = self._runtime_entry
        if entry is None:
            raise RuntimeError("RKNN backend 已关闭")
        if parallel_core is not None and (
            parallel_core != self._runtime_key[-1]
            or entry.core_mask is None
        ):
            raise RuntimeError("RKNN 并行请求需要绑定到已初始化的 NPU 核心")

        def run_model():
            preparing_at = time.perf_counter()
            image, scale, pad_x, pad_y = _letterbox(frame, self.input_width, self.input_height)
            if self.rknn_input_format == "bgr":
                image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
            image = np.expand_dims(np.ascontiguousarray(image), axis=0)
            packed = None
            if self.rknn_input_encoding == "fp16_0_1":
                if entry.fp16_input_verified.get(image.shape) is not False:
                    packed = self._pack_fp16(image)
            queued_at = time.perf_counter()
            input_encoding = "runtime"
            with entry.inference_lock:
                with _rknn_native_call_lock(parallel_core):
                    started_at = time.perf_counter()
                    if packed is not None:
                        verified = entry.fp16_input_verified.get(image.shape)
                        if verified is None:
                            verified = self._verify_fp16_input(image, packed)
                            entry.fp16_input_verified[image.shape] = verified
                            if not verified:
                                logger.warning("RKNN FP16 输入验证未通过，使用模型原生预处理: %s", self.model_path)
                        if verified:
                            outputs = self._infer_fp16(packed)
                            if outputs:
                                input_encoding = "fp16_0_1"
                            else:
                                entry.fp16_input_verified[image.shape] = False
                    if input_encoding == "runtime":
                        outputs = self.model.inference(inputs=[image])
                    finished_at = time.perf_counter()
            return outputs, scale, pad_x, pad_y, {
                "rknn_input_encoding": input_encoding,
                "rknn_preprocess_ms": (queued_at - preparing_at) * 1000,
                "rknn_lock_wait_ms": (started_at - queued_at) * 1000,
                "rknn_native_ms": (finished_at - started_at) * 1000,
            }

        timing = {"rknn_cache_hit": False}
        if shared_frame_view is None:
            result = run_model()
        else:
            cache_key = (
                self._runtime_key, self.input_width, self.input_height,
                self.rknn_input_format, self.rknn_input_encoding,
            )
            requested_at = time.perf_counter()
            result, hit = shared_frame_view.infer_once(cache_key, run_model)
            timing["rknn_cache_hit"] = hit
            if hit:
                timing["rknn_cache_wait_ms"] = (time.perf_counter() - requested_at) * 1000
        outputs, scale, pad_x, pad_y, native_timing = result
        timing["rknn_input_encoding"] = native_timing["rknn_input_encoding"]
        if not timing["rknn_cache_hit"]:
            timing.update(native_timing)

        post_started_at = time.perf_counter()
        detections, details, adapter_metadata = self.output_adapter.parse(
            outputs=outputs,
            frame_shape=frame.shape,
            input_width=self.input_width,
            input_height=self.input_height,
            scale=scale,
            pad_x=pad_x,
            pad_y=pad_y,
        )
        return detections, details, {
            "inference_mode": "letterbox",
            "input_size": {
                "width": int(self.input_width),
                "height": int(self.input_height),
            },
            "rknn_input_format": self.rknn_input_format,
            "nms_iou": float(self.config.get("nms_iou", 0.7)),
            "rknn_postprocess_ms": (time.perf_counter() - post_started_at) * 1000,
            **timing,
            **adapter_metadata,
        }

    def _infer_fp16(self, image: np.ndarray):
        return self.model.inference(
            inputs=[image], data_type="float16", inputs_pass_through=[1],
        )

    @staticmethod
    def _pack_fp16(image: np.ndarray) -> np.ndarray:
        # OpenCV's LUT kernel supports uint16. Use the FP16 bit patterns
        # directly to avoid an array of NumPy integer indices per frame.
        lut = _RKNN_FP16_PIXEL_VALUES.view(np.uint16)
        return cv2.LUT(image[0], lut).view(np.float16)[None]

    def _verify_fp16_input(self, image: np.ndarray, packed: np.ndarray) -> bool:
        try:
            runtime = self.model.rknn_runtime
            attr = runtime.get_tensor_attr(0)
            # RKNN_TENSOR_FLOAT16 and RKNN_TENSOR_NHWC in rknn_api.h.
            if attr.type != 1 or attr.fmt != 1 or tuple(attr.dims[:attr.n_dims]) != image.shape:
                return False
            ramp = np.arange(image.size, dtype=np.uint8).reshape(image.shape)
            for sample, converted in ((image, packed), (ramp, self._pack_fp16(ramp))):
                reference = self.model.inference(inputs=[sample])
                candidate = self._infer_fp16(converted)
                if not reference or not candidate or len(reference) != len(candidate):
                    return False
                if any(not np.array_equal(expected, actual) for expected, actual in zip(reference, candidate)):
                    return False
            return True
        except (AttributeError, TypeError, ValueError, RuntimeError):
            return False

    def cleanup(self):
        entry = self._runtime_entry
        key = self._runtime_key
        self._runtime_entry = None
        self._runtime_key = None
        self.model = None
        if entry is not None:
            _release_rknn_runtime(key, entry)


class ONNXRuntimeBackend(BaseYoloBackend):
    @property
    def name(self) -> str:
        return "onnxruntime"

    def __init__(self, model_path: str, model_info: Dict[str, Any], config: Dict[str, Any]):
        super().__init__(model_path, model_info, config)
        runtime = _load_onnxruntime()
        if runtime is None:
            detail = (
                f"。真实异常: {type(ONNXRUNTIME_IMPORT_ERROR).__name__}: "
                f"{ONNXRUNTIME_IMPORT_ERROR}"
                if ONNXRUNTIME_IMPORT_ERROR is not None
                else ""
            )
            raise ImportError(f"当前环境无法加载 onnxruntime{detail}")

        provider_name = config.get("onnx_provider") or config.get("onnx_execution_provider")
        providers = [provider_name] if provider_name else None
        sess_options = None
        if hasattr(runtime, "SessionOptions"):
            from app.core.runtime_threads import resolve_ort_thread_counts

            cpu_only = not provider_name or "CPU" in str(provider_name).upper()
            intra_threads, inter_threads = resolve_ort_thread_counts(
                config,
                cpu_only=cpu_only,
            )
            sess_options = runtime.SessionOptions()
            sess_options.intra_op_num_threads = intra_threads
            sess_options.inter_op_num_threads = inter_threads
            if hasattr(runtime, "ExecutionMode"):
                sess_options.execution_mode = runtime.ExecutionMode.ORT_SEQUENTIAL
            if hasattr(runtime, "GraphOptimizationLevel"):
                sess_options.graph_optimization_level = runtime.GraphOptimizationLevel.ORT_ENABLE_ALL
        if sess_options is not None:
            self.session = runtime.InferenceSession(
                model_path,
                sess_options=sess_options,
                providers=providers,
            )
        else:
            self.session = runtime.InferenceSession(model_path, providers=providers)
        self.model = self.session
        input_definition = self.session.get_inputs()[0]
        self.input_name = input_definition.name
        self.input_shape = input_definition.shape
        self.onnx_input_format = (config.get("onnx_input_format") or "rgb").lower()
        self.onnx_input_layout = self._resolve_input_layout(config.get("onnx_input_layout"))
        self.onnx_input_dtype = self._resolve_input_dtype(
            config.get("onnx_input_dtype"),
            getattr(input_definition, "type", None),
        )
        self.onnx_normalize = _parse_bool(config.get("onnx_normalize"), True)
        if self.onnx_input_dtype == "uint8":
            self.onnx_normalize = False
        self._logged_signature = False

        if isinstance(self.input_shape, (list, tuple)) and len(self.input_shape) >= 4:
            height_index, width_index = (2, 3) if self.onnx_input_layout == "nchw" else (1, 2)
            if isinstance(self.input_shape[height_index], int) and self.input_shape[height_index] > 0:
                self.input_height = int(self.input_shape[height_index])
            if isinstance(self.input_shape[width_index], int) and self.input_shape[width_index] > 0:
                self.input_width = int(self.input_shape[width_index])
        self.output_adapter.update_input_size(self.input_width, self.input_height)

    def _resolve_input_layout(self, requested_layout: Any) -> str:
        requested = str(requested_layout or "auto").strip().lower()
        if requested in ("nchw", "nhwc"):
            return requested
        if isinstance(self.input_shape, (list, tuple)) and len(self.input_shape) >= 4:
            channel_first = self.input_shape[1]
            channel_last = self.input_shape[-1]
            if isinstance(channel_first, int) and channel_first in (1, 3, 4):
                return "nchw"
            if isinstance(channel_last, int) and channel_last in (1, 3, 4):
                return "nhwc"
        return "nchw"

    @staticmethod
    def _resolve_input_dtype(requested_dtype: Any, runtime_type: Any) -> str:
        requested = str(requested_dtype or "auto").strip().lower()
        if requested in ("float32", "uint8"):
            return requested
        normalized_runtime_type = str(runtime_type or "").strip().lower()
        return "uint8" if "uint8" in normalized_runtime_type else "float32"

    def infer(self, frame: np.ndarray):
        image, scale, pad_x, pad_y = _letterbox(frame, self.input_width, self.input_height)
        if self.onnx_input_format == "bgr":
            image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)

        tensor_dtype = np.uint8 if self.onnx_input_dtype == "uint8" else np.float32
        tensor = image.astype(tensor_dtype)
        if self.onnx_normalize:
            tensor = tensor / 255.0

        if self.onnx_input_layout == "nchw":
            tensor = np.transpose(tensor, (2, 0, 1))
            tensor = np.expand_dims(np.ascontiguousarray(tensor), axis=0)
        else:
            tensor = np.expand_dims(np.ascontiguousarray(tensor), axis=0)

        outputs = self.session.run(None, {self.input_name: tensor})
        if not self._logged_signature:
            self._logged_signature = True
            logger.info(
                f"[ONNXRuntimeBackend] 首次推理: input_name={self.input_name}, "
                f"input_shape={self.input_shape}, tensor_shape={tensor.shape}, "
                f"providers={self.session.get_providers()}, "
                f"output_shapes={[np.asarray(out).shape for out in outputs]}"
            )
        detections, details, adapter_metadata = self.output_adapter.parse(
            outputs=outputs,
            frame_shape=frame.shape,
            input_width=self.input_width,
            input_height=self.input_height,
            scale=scale,
            pad_x=pad_x,
            pad_y=pad_y,
        )
        return detections, details, {
            "inference_mode": "letterbox",
            "input_size": {
                "width": int(self.input_width),
                "height": int(self.input_height),
            },
            "onnx_input_format": self.onnx_input_format,
            "onnx_input_layout": self.onnx_input_layout,
            "onnx_input_dtype": self.onnx_input_dtype,
            "onnx_normalize": self.onnx_normalize,
            "onnx_provider": self.session.get_providers()[0] if self.session.get_providers() else None,
            "nms_iou": float(self.config.get("nms_iou", 0.7)),
            **adapter_metadata,
        }

    def cleanup(self):
        self.session = None
        self.model = None


def create_backend(model_path: str, model_info: Dict[str, Any], config: Dict[str, Any]) -> BaseYoloBackend:
    if not str(model_path or "").strip():
        raise ValueError("模型路径不能为空")
    normalized_config = normalize_backend_config(config)
    backend_name = select_backend(model_path, model_info, normalized_config)
    if backend_name == "rknn":
        if _SHARED_RKNN_CLIENT_MODE and normalized_config.get("shared_inference_enabled", True):
            backend = SharedRKNNBackend(model_path, model_info, normalized_config)
        else:
            backend = RKNNBackend(model_path, model_info, normalized_config)
    elif backend_name == "onnxruntime":
        backend = ONNXRuntimeBackend(model_path, model_info, normalized_config)
    elif _SHARED_INFERENCE_CLIENT_MODE and normalized_config.get("shared_inference_enabled", True):
        backend = SharedUltralyticsBackend(model_path, model_info, normalized_config)
    else:
        backend = UltralyticsBackend(model_path, model_info, normalized_config)
    return _apply_inference_mode(backend, normalized_config)
