"""Object tracker workflow adapter.

Consumes upstream detections, assigns stable track_id values, then optionally
filters by a built-in event (loiter / stay / region cross).
"""

from collections import deque
import math
import time
from typing import Any, Dict, List, Optional, Sequence
import uuid

import numpy as np

from app.user_scripts.common.counting_gates import (
    EVENT_LINE_COUNT,
    apply_line_count,
    line_settings,
    matches_counting_label,
)
from app.user_scripts.common.result import build_result, collect_upstream_detections
from app.user_scripts.common.track_events import apply_event, init_event_state
from app.user_scripts.common.tracker import create_tracker

SCRIPT_METADATA = {
    "name": "目标追踪",
    "version": "v2.0",
    "description": "为上游检测框分配跨帧 track_id，支持 IoU、ByteTrack 与多架构行人 ReID，并可判定徘徊、停留或按方向穿越热区。",
    "author": "system",
    "category": "tracking",
    "requires_fresh_upstream_detections": True,
    "tags": ["tracking", "iou", "bytetrack", "botsort", "reid", "identity", "loiter", "stay", "crossing"],
    "config_schema": {
        "backend": {
            "type": "select",
            "label": "跟踪后端",
            "required": True,
            "default": "iou",
            "options": [
                {"value": "iou", "label": "贪心 IoU（静止/慢动）"},
                {"value": "bytetrack", "label": "ByteTrack（移动/遮挡）"},
                {"value": "botsort_reid", "label": "BoT-SORT ReID（行人遮挡/再进入）"},
            ],
            "description": "IoU 适合慢速目标。ByteTrack 按预测位置续轨。BoT-SORT ReID 还可用行人外观找回遮挡或离场前的 ID。",
        },
        "reid_model_bundle_id": {
            "type": "reid_model_select",
            "label": "ReID 模型包",
            "required": False,
            "min": 1,
            "visible_when": {"backend": "botsort_reid"},
            "description": "留空使用系统默认 ReID 模型。模型不可用时自动降级为运动跟踪。",
        },
        "reid_backend": {
            "type": "select",
            "label": "ReID 推理后端",
            "default": "auto",
            "options": [
                {"value": "auto", "label": "自动选择"},
                {"value": "onnxruntime", "label": "ONNX Runtime CPU"},
                {"value": "onnxruntime-cuda", "label": "ONNX Runtime CUDA"},
                {"value": "tensorrt", "label": "TensorRT EP"},
                {"value": "torchscript", "label": "TorchScript"},
                {"value": "rknn", "label": "RKNNLite"},
            ],
            "visible_when": {"backend": "botsort_reid"},
            "description": "自动选择会使用当前设备和模型支持的推理后端。",
        },
        "reid_memory_seconds": {
            "type": "float",
            "label": "离场重识别窗口（秒）",
            "default": 300,
            "min": 5,
            "max": 3600,
            "step": 5,
            "visible_when": {"backend": "botsort_reid"},
            "description": "轨迹失效后保留行人外观的时长，期间可为再次出现的行人恢复原 ID。",
        },
        "appearance_threshold": {
            "type": "float",
            "label": "外观相似度阈值",
            "min": 0.0,
            "max": 1.0,
            "step": 0.01,
            "visible_when": {"backend": "botsort_reid"},
            "description": "外观匹配所需的最低相似度。调高会收紧匹配，留空使用模型包的阈值。",
        },
        "reid_min_box_height": {
            "type": "int",
            "label": "最小行人框高度 (px)",
            "default": 48,
            "min": 16,
            "max": 512,
            "visible_when": {"backend": "botsort_reid"},
            "description": "达到此高度的行人框才提取外观特征，更小的框仍可按位置跟踪。",
        },
        "camera_motion_compensation": {
            "type": "boolean",
            "label": "相机运动补偿",
            "default": False,
            "visible_when": {"backend": "botsort_reid"},
            "description": "固定机位默认关闭；机架抖动或少量转动时可启用，镜头突变会重置运动状态",
        },
        "event": {
            "type": "select",
            "label": "输出事件",
            "required": True,
            "default": "none",
            "options": [
                {"value": "none", "label": "全部轨迹（只赋 ID）"},
                {"value": "loiter", "label": "徘徊（区域内待够久）"},
                {"value": "stay", "label": "停留（原地待够久）"},
                {"value": "region_cross", "label": "穿越热区（按方向）"},
                {"value": "line_count", "label": "人流统计"},
            ],
            "description": "查看连续轨迹时选“全部轨迹”。选择事件后只输出符合事件条件的目标，穿越热区或人流统计需在工作流中绘制区域或计数线。",
        },
        "max_misses": {
            "type": "int",
            "label": "丢失保留次数",
            "min": 1,
            "max": 300,
            "step": 1,
            "description": "连续未匹配达到此次数时结束当前轨迹。按检测更新次数计，留空时 IoU 为 3，ByteTrack 和 BoT-SORT ReID 为 30。保留期间只有匹配成功才输出轨迹点。",
        },
        "min_hits": {
            "type": "int",
            "label": "确认命中次数",
            "default": 1,
            "min": 1,
            "max": 20,
            "step": 1,
            "description": "同一轨迹累计匹配到几次检测才输出。调高可过滤短暂误检，也会让短轨迹更晚出现。",
        },
        "label_filter": {
            "type": "string",
            "label": "类别过滤",
            "default": "",
            "placeholder": "car,motorcycle",
            "description": "留空表示全部；多个类别用逗号分隔",
        },
        "max_tracks": {
            "type": "int",
            "label": "最大轨迹数",
            "default": 256,
            "min": 1,
            "max": 2048,
            "step": 1,
            "description": "同一时刻最多保留的轨迹数，包含等待重新匹配的轨迹。",
        },
        "history_size": {
            "type": "int",
            "label": "短轨迹点数",
            "default": 32,
            "min": 1,
            "max": 256,
            "step": 1,
            "description": "每个 ID 最多保留的历史框中心点数。每次检测匹配只新增一个点，实际点数取决于检测频率和 ID 是否连续。",
        },
        "match_iou": {
            "type": "float",
            "label": "关联 IoU",
            "default": 0.3,
            "min": 0.05,
            "max": 0.95,
            "step": 0.05,
            "visible_when": {"backend": "iou"},
            "description": "同类框 IoU 达到该值才视为同一目标",
        },
        "track_high_thresh": {
            "type": "float",
            "label": "高分关联阈值",
            "default": 0.5,
            "min": 0.05,
            "max": 1.0,
            "step": 0.05,
            "visible_when": {"backend": ["bytetrack", "botsort_reid"]},
            "description": "达到此置信度的框优先与已有轨迹匹配。介于低分阈值与此值之间的框只用于续接已确认的轨迹。",
        },
        "track_low_thresh": {
            "type": "float",
            "label": "低分续轨阈值",
            "default": 0.1,
            "min": 0.0,
            "max": 0.9,
            "step": 0.05,
            "visible_when": {"backend": ["bytetrack", "botsort_reid"]},
            "description": "低分续轨可使用的最低置信度。上游检测置信度若设得更高，这里只能收到上游已保留的框。",
        },
        "new_track_thresh": {
            "type": "float",
            "label": "开新轨迹最低分",
            "default": 0.6,
            "min": 0.05,
            "max": 1.0,
            "step": 0.05,
            "visible_when": {"backend": ["bytetrack", "botsort_reid"]},
            "description": "未匹配的检测框同时达到高分阈值和此值才分配新 ID。调低可更早建立轨迹，也可能给误检分配 ID。",
        },
        "match_thresh": {
            "type": "float",
            "label": "关联代价阈值",
            "default": 0.8,
            "min": 0.1,
            "max": 0.95,
            "step": 0.05,
            "visible_when": {"backend": ["bytetrack", "botsort_reid"]},
            "description": "高分框与已确认轨迹的关联代价上限，调大更宽松。ByteTrack 设为 0.8 时所需的框重叠 IoU 约为 0.2，低分框固定要求 IoU 至少为 0.5。",
        },
        "proximity_threshold": {
            "type": "float",
            "label": "空间邻近 IoU 门控",
            "default": 0.2,
            "min": 0.05,
            "max": 0.9,
            "step": 0.05,
            "visible_when": {"backend": "botsort_reid"},
            "description": "活跃轨迹第一阶段关联所需的最低 IoU",
        },
        "appearance_reject_threshold": {
            "type": "float",
            "label": "交叉外观拒识阈值",
            "min": 0.0,
            "max": 1.0,
            "step": 0.01,
            "visible_when": {"backend": "botsort_reid"},
            "description": "留空自动取（外观相似度阈值 - 0.20）；高 IoU 重叠且相似度低于该值时拒绝匹配防止换 ID",
        },
        "feature_ema_alpha": {
            "type": "float",
            "label": "特征平滑系数 (EMA)",
            "default": 0.9,
            "min": 0.5,
            "max": 0.99,
            "step": 0.01,
            "visible_when": {"backend": "botsort_reid"},
            "description": "越大越稳定，越小对姿态/光照变化适应更快",
        },
        "feature_gallery_size": {
            "type": "int",
            "label": "单轨迹特征库容量",
            "default": 8,
            "min": 1,
            "max": 32,
            "step": 1,
            "visible_when": {"backend": "botsort_reid"},
            "description": "保留高质量多视角外观特征数，用于遮挡恢复与离场再入匹配",
        },
        "max_center_dist_ratio": {
            "type": "float",
            "label": "低帧率续轨中心距（框高倍数）",
            "min": 0.0,
            "max": 10.0,
            "step": 0.1,
            "description": "框重叠不足时允许按中心距离续轨，单位为两框平均高度。ByteTrack 仅用于高分框。调大更容易串 ID，0 关闭。留空时普通跟踪为 0，人流统计为 1.5。",
        },
        "min_dwell_seconds": {
            "type": "float",
            "label": "最短时长（秒）",
            "default": 8,
            "min": 0.5,
            "max": 600,
            "step": 0.5,
            "visible_when": {"event": ["loiter", "stay"]},
            "description": "徘徊/停留要持续出现多久才输出，可在工作流节点上覆盖",
        },
        "min_displace_px": {
            "type": "int",
            "label": "最小位移（像素）",
            "default": 0,
            "min": 0,
            "max": 4000,
            "step": 1,
            "visible_when": {"event": ["loiter", "stay"]},
            "description": "轨迹活动半径低于该值不算。徘徊可用来排除站着不动；0 表示不限制",
        },
        "max_displace_px": {
            "type": "int",
            "label": "最大位移（像素）",
            "min": 0,
            "max": 4000,
            "step": 1,
            "visible_when": {"event": ["loiter", "stay"]},
            "description": "轨迹活动半径超过该值不算。停留建议 48；徘徊留空表示不限制",
        },
        "disappear_seconds": {
            "type": "float",
            "label": "消失后遗忘（秒）",
            "default": 3,
            "min": 0.1,
            "max": 120,
            "step": 0.1,
            "visible_when": {"event": ["loiter", "stay", "region_cross", "line_count"]},
            "description": "按秒计算的事件观测间隔上限。超过后重新开始停留计时或穿越判定。人流统计的整路采样间隔超过此值时也会重置跟踪。",
        },
        "cross_mode": {
            "type": "select",
            "label": "穿越方式",
            "default": "enter",
            "options": [
                {"value": "enter", "label": "进入热区"},
                {"value": "exit", "label": "离开热区"},
                {"value": "cross", "label": "进入或离开"},
            ],
            "visible_when": {"event": "region_cross"},
            "description": "在工作流的目标追踪节点中绘制 ROI。",
        },
        "cross_direction": {
            "type": "select",
            "label": "穿越方向",
            "default": "any",
            "options": [
                {"value": "any", "label": "任意方向"},
                {"value": "left_to_right", "label": "从左到右"},
                {"value": "right_to_left", "label": "从右到左"},
                {"value": "top_to_bottom", "label": "从上到下"},
                {"value": "bottom_to_top", "label": "从下到上"},
            ],
            "visible_when": {"event": "region_cross"},
            "description": "按画面坐标筛选穿越的移动方向。",
        },
        "counting_labels": {
            "type": "string",
            "label": "统计目标类别",
            "default": "person",
            "description": "留空统计所有类别。多个类别用英文逗号分隔。",
            "visible_when": {"event": "line_count"},
        },
        "anchor": {
            "type": "select",
            "label": "轨迹参考锚点",
            "default": "bottom_center",
            "options": [
                {"value": "bottom_center", "label": "脚底中心（默认）"},
                {"value": "center", "label": "目标框中心"},
                {"value": "top_center", "label": "顶部中心"},
                {"value": "custom", "label": "自定义垂直比例"},
            ],
            "description": "平视场景用脚底中心，俯拍或人头检测建议用框中心",
            "visible_when": {"event": "line_count"},
        },
        "anchor_y_ratio": {
            "type": "float",
            "label": "锚点垂直比例",
            "default": 0.85,
            "min": 0,
            "max": 1,
            "step": 0.05,
            "required": True,
            "description": "0 为框顶，0.5 为中心，1 为框底",
            "visible_when": {"event": "line_count", "anchor": "custom"},
        },
        "line_buffer_mode": {
            "type": "select",
            "label": "缓冲带模式",
            "default": "pixels",
            "options": [
                {"value": "pixels", "label": "固定像素"},
                {"value": "height_ratio", "label": "按目标框高度比例（抗透视）"},
                {"value": "frame_ratio", "label": "按画面短边比例（跨分辨率）"},
            ],
            "visible_when": {"event": "line_count"},
            "description": "选择计数线缓冲带的距离单位。固定像素便于按画面标定，按框高或画面短边可随目标大小或分辨率缩放。",
        },
        "line_buffer_px": {
            "type": "int",
            "label": "计数线缓冲距离（像素）",
            "default": 8,
            "min": 1,
            "max": 200,
            "required": True,
            "description": "目标到达缓冲带另一侧后确认穿越",
            "visible_when": {"event": "line_count", "line_buffer_mode": "pixels"},
        },
        "line_buffer_ratio": {
            "type": "float",
            "label": "计数线缓冲比例",
            "default": 0.15,
            "min": 0.01,
            "max": 1,
            "step": 0.01,
            "required": True,
            "description": "相对目标高度或画面短边的比例，推荐 0.10～0.25",
            "visible_when": {"event": "line_count", "line_buffer_mode": ["height_ratio", "frame_ratio"]},
        },
        "reentry_cooldown_seconds": {
            "type": "float",
            "label": "同门往返冷却（秒）",
            "default": 0,
            "min": 0,
            "max": 300,
            "step": 0.5,
            "description": "冷却期内同一轨迹只计一次。设为 0 可停用冷却。",
            "visible_when": {"event": "line_count"},
        },
        "max_step_height_ratio": {
            "type": "float",
            "label": "异常瞬移保护倍距",
            "default": 5,
            "min": 0,
            "max": 50,
            "step": 0.5,
            "description": "相邻两次观测的位移超过目标框高度的指定倍数时，从新位置重画轨迹并重新判断穿越。设为 0 可停用保护。",
            "visible_when": {"event": "line_count"},
        },
    },
    "performance": {
        "timeout": 5,
        "memory_limit_mb": 128,
        "gpu_required": False,
        "estimated_time_ms": 5,
    },
    "dependencies": [
        "numpy>=1.19.0",
    ],
}


def _parse_label_filter(value: Any) -> List[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    if not text:
        return []
    if text.startswith("["):
        import json

        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [part.strip() for part in text.split(",") if part.strip()]


def _optional_number(config: dict, key: str, cast):
    value = config.get(key)
    if value is None or value == "":
        return None
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def _tracker_kwargs(config: dict) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {
        "label_filter": _parse_label_filter(config.get("label_filter")) or None,
    }
    for key, cast in (
        ("max_misses", int),
        ("min_hits", int),
        ("max_tracks", int),
        ("history_size", int),
        ("match_iou", float),
        ("track_high_thresh", float),
        ("track_low_thresh", float),
        ("new_track_thresh", float),
        ("match_thresh", float),
        ("appearance_threshold", float),
        ("appearance_reject_threshold", float),
        ("proximity_threshold", float),
        ("reid_memory_seconds", float),
        ("feature_ema_alpha", float),
        ("feature_gallery_size", int),
        ("occlusion_iou_thresh", float),
        ("feature_update_min_conf", float),
        ("max_center_dist_ratio", float),
    ):
        value = _optional_number(config, key, cast)
        if value is not None:
            kwargs[key] = value
    return kwargs


_REID_RETRY_BACKOFF_SECONDS = (5.0, 15.0, 30.0, 60.0)


def _init_reid_backend(config: dict):
    """Attempt to initialize the ReID backend for a botsort_reid node."""
    bundle_raw = config.get("reid_model_bundle_id")
    use_default = bundle_raw in (None, "")
    try:
        from app.core.database_models import ReIdModelBundle
        from app.core.reid_defaults import DEFAULT_REID_CONTRACT_ID
        from app.core.reid_inference import create_reid_backend

        if use_default:
            bundle = ReIdModelBundle.get_or_none(ReIdModelBundle.contract_id == DEFAULT_REID_CONTRACT_ID)
            if bundle is None:
                return None, "runtime_unavailable:default_reid_model_not_installed", None, None
        else:
            bundle = ReIdModelBundle.get_by_id(int(bundle_raw))
        if not getattr(bundle, "enabled", True):
            return None, "runtime_unavailable:ValueError:reid_bundle_disabled", None, None
        reid_backend = create_reid_backend(
            bundle,
            str(config.get("reid_backend") or "auto"),
            config,
            require_validated=bundle.contract_id == DEFAULT_REID_CONTRACT_ID,
        )
        return (
            reid_backend,
            None,
            bundle.contract_id,
            float(bundle.default_similarity_threshold),
        )
    except Exception as exc:
        return None, f"runtime_unavailable:{type(exc).__name__}:{exc}", None, None


def _identity_key(config: dict, frame_width: Optional[int], frame_height: Optional[int]):
    return (
        config.get("source_id"),
        int(frame_width or 0),
        int(frame_height or 0),
    )


def _estimate_camera_motion(frame_rgb: np.ndarray, state: dict):
    """Estimate background camera motion (2x3 affine via masked LK optical flow, fallback phaseCorrelate)."""
    from app.core.cv2_compat import cv2

    foreground_boxes = state.pop("_foreground_boxes", None)
    if frame_rgb is None or getattr(frame_rgb, "ndim", 0) != 3:
        return (0.0, 0.0), False
    height, width = frame_rgb.shape[:2]
    target_width = min(320, width)
    scale = target_width / max(1, width)
    target_height = max(1, int(round(height * scale)))
    small = cv2.resize(frame_rgb, (target_width, target_height), interpolation=cv2.INTER_AREA)
    gray_u8 = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    gray_f32 = gray_u8.astype(np.float32)
    previous_f32 = state.get("camera_motion_frame")
    previous_u8 = state.get("camera_motion_frame_u8")
    state["camera_motion_frame"] = gray_f32
    state["camera_motion_frame_u8"] = gray_u8
    if previous_f32 is None or previous_f32.shape != gray_f32.shape:
        return (0.0, 0.0), False

    # Try masked sparse Lucas-Kanade affine estimation first when OpenCV supports it.
    if (
        previous_u8 is not None
        and previous_u8.shape == gray_u8.shape
        and hasattr(cv2, "goodFeaturesToTrack")
        and hasattr(cv2, "calcOpticalFlowPyrLK")
        and hasattr(cv2, "estimateAffinePartial2D")
    ):
        try:
            mask = np.full(gray_u8.shape, 255, dtype=np.uint8)
            for box in foreground_boxes or ():
                if not isinstance(box, (list, tuple)) or len(box) < 4:
                    continue
                x1 = max(0, int(math.floor(float(box[0]) * scale)))
                y1 = max(0, int(math.floor(float(box[1]) * scale)))
                x2 = min(target_width, int(math.ceil(float(box[2]) * scale)))
                y2 = min(target_height, int(math.ceil(float(box[3]) * scale)))
                if x2 > x1 and y2 > y1:
                    mask[y1:y2, x1:x2] = 0
            pts_prev = cv2.goodFeaturesToTrack(
                previous_u8, maxCorners=160, qualityLevel=0.01, minDistance=8, mask=mask
            )
            if pts_prev is not None and len(pts_prev) >= 12:
                pts_next, status, _ = cv2.calcOpticalFlowPyrLK(previous_u8, gray_u8, pts_prev, None)
                if pts_next is not None and status is not None:
                    valid = status.reshape(-1) == 1
                    p0 = pts_prev[valid].reshape(-1, 2)
                    p1 = pts_next[valid].reshape(-1, 2)
                    if len(p0) >= 12:
                        affine, inliers = cv2.estimateAffinePartial2D(
                            p0, p1, method=cv2.RANSAC, ransacReprojThreshold=3.0
                        )
                        if affine is not None and inliers is not None and np.all(np.isfinite(affine)):
                            inlier_ratio = float(np.sum(inliers)) / max(1, len(p0))
                            dx_small = float(affine[0, 2])
                            dy_small = float(affine[1, 2])
                            if (
                                inlier_ratio < 0.25
                                or abs(dx_small) > target_width * 0.25
                                or abs(dy_small) > target_height * 0.25
                            ):
                                return (0.0, 0.0), True
                            full_affine = affine.astype(np.float64, copy=True)
                            full_affine[0, 2] /= scale
                            full_affine[1, 2] /= scale
                            return full_affine, False
        except Exception:
            pass

    (dx, dy), response = cv2.phaseCorrelate(previous_f32, gray_f32)
    scene_cut = (
        not np.isfinite(dx) or not np.isfinite(dy) or response < 0.05
        or abs(dx) > target_width * 0.25 or abs(dy) > target_height * 0.25
    )
    if scene_cut:
        return (0.0, 0.0), True
    return (float(dx / scale), float(dy / scale)), False


def init(config: dict) -> Dict[str, Any]:
    counting = config.get("event") == EVENT_LINE_COUNT
    counting_settings = line_settings(config, allow_empty_gates=True) if counting else None
    backend = str(config.get("backend") or ("bytetrack" if counting else "iou"))
    kwargs = _tracker_kwargs(config)
    if counting and counting_settings is not None:
        kwargs["label_filter"] = list(counting_settings.labels)
        kwargs.setdefault("max_center_dist_ratio", counting_settings.max_center_dist_ratio)
    reid_backend = None
    reid_error = None
    reid_contract = None
    reid_retry_count = 0
    reid_next_retry_ts = 0.0
    if backend.strip().lower() in {"botsort_reid", "botsort", "reid"}:
        reid_backend, reid_error, reid_contract, default_thresh = _init_reid_backend(config)
        if default_thresh is not None and "appearance_threshold" not in kwargs:
            kwargs["appearance_threshold"] = default_thresh
        if reid_backend is None:
            reid_next_retry_ts = time.monotonic() + _REID_RETRY_BACKOFF_SECONDS[0]
    tracker = create_tracker(backend, **kwargs)
    return {
        "tracker": tracker,
        "backend": tracker.backend,
        "identity_key": None,
        "event": init_event_state(config),
        "reid_backend": reid_backend,
        "reid_error": reid_error,
        "reid_contract": reid_contract,
        "reid_retry_count": reid_retry_count,
        "reid_next_retry_ts": reid_next_retry_ts,
        "tracking_session_id": uuid.uuid4().hex,
        "camera_motion_frame": None,
        "camera_motion_frame_u8": None,
        "line_settings": counting_settings,
    }


def process(
    frame: np.ndarray,
    config: dict,
    roi_regions: Optional[List[dict]] = None,
    state: Optional[dict] = None,
    upstream_results: Optional[dict] = None,
    frame_width: Optional[int] = None,
    frame_height: Optional[int] = None,
    frame_timestamp: Optional[float] = None,
    frame_monotonic: Optional[float] = None,
    pixel_format: str = "nv12",
    frame_rgb: Optional[np.ndarray] = None,
) -> dict:
    if not isinstance(state, dict):
        return build_result([], metadata={"error": "tracker_state_missing"})
    if "tracker" not in state:
        state.update(init(config))

    height = int(frame_height or 0)
    width = int(frame_width or 0)
    if (height <= 0 or width <= 0) and frame is not None and getattr(frame, "ndim", 0) == 3 and frame.shape[-1] in (3, 4):
        height, width = frame.shape[:2]
    counting = config.get("event") == EVENT_LINE_COUNT
    if counting and (
        frame_timestamp is None or not math.isfinite(frame_timestamp) or width <= 0 or height <= 0
    ):
        return build_result([], metadata={"error": "invalid_counting_sample"})

    clock_ts = (
        float(frame_monotonic)
        if isinstance(frame_monotonic, (int, float)) and math.isfinite(frame_monotonic)
        else frame_timestamp
    )

    identity_key = _identity_key(config, width, height)
    if state.get("identity_key") not in (None, identity_key):
        state["tracker"].reset()
        state["event"] = init_event_state(config)
        state["tracking_session_id"] = uuid.uuid4().hex
        state["camera_motion_frame"] = None
        state.pop("last_count_timestamp", None)
        state.pop("last_count_clock", None)
    state["identity_key"] = identity_key
    if "event" not in state or not isinstance(state.get("event"), dict):
        state["event"] = init_event_state(config)

    detections = collect_upstream_detections(upstream_results)
    sample_interval = None
    settings = None
    if counting:
        settings = state.get("line_settings") or line_settings(config, allow_empty_gates=True)
        if not settings.gates:
            return build_result([], metadata={"execution_state": "skipped", "reason_code": "counting_gates_missing"})
        if not upstream_results:
            return build_result([], metadata={"execution_state": "skipped", "reason": "upstream_unavailable"})
        previous_clock = state.get("last_count_clock")
        if previous_clock is None:
            previous_clock = state.get("last_count_timestamp")
        if previous_clock is not None:
            sample_interval = clock_ts - previous_clock
            if sample_interval == 0:
                return build_result([], metadata={"execution_state": "skipped", "reason": "duplicate_sample"})
            if sample_interval < 0 or sample_interval > settings.gap:
                state["tracker"].reset()
                if sample_interval > settings.gap:
                    state["event"]["gap_resets"] = (
                        state["event"].get("gap_resets", 0) + len(state["event"]["tracks"])
                    )
                state["event"]["tracks"].clear()
                state["camera_motion_frame"] = None
                state["tracking_session_id"] = uuid.uuid4().hex
        detections = [det for det in detections if matches_counting_label(det, settings.labels)]
    backend = state.get("backend") or getattr(state["tracker"], "backend", "iou")
    degraded_reason = None
    scene_cut = False
    reid_candidates_count = 0
    reid_extracted_count = 0
    reid_crop_rejected = 0
    reid_crop_rejected_reasons: Dict[str, int] = {}
    reid_inference_ms: Optional[float] = None
    if backend == "botsort_reid":
        reid_backend = state.get("reid_backend")
        degraded_reason = state.get("reid_error")
        retry_at = state.get("reid_next_retry_ts")
        if (
            reid_backend is None
            and retry_at is not None
            and time.monotonic() >= retry_at
        ):
            new_backend, new_error, new_contract, default_thresh = _init_reid_backend(config)
            if new_backend is not None:
                state["reid_backend"] = new_backend
                state["reid_error"] = None
                state["reid_contract"] = new_contract
                state["reid_retry_count"] = 0
                state["reid_next_retry_ts"] = 0.0
                if (
                    default_thresh is not None
                    and _optional_number(config, "appearance_threshold", float) is None
                    and hasattr(state["tracker"], "appearance_threshold")
                ):
                    state["tracker"].appearance_threshold = float(default_thresh)
                reid_backend = new_backend
                degraded_reason = None
            else:
                retry_count = int(state.get("reid_retry_count", 0)) + 1
                backoff_idx = min(retry_count, len(_REID_RETRY_BACKOFF_SECONDS) - 1)
                state["reid_retry_count"] = retry_count
                state["reid_next_retry_ts"] = time.monotonic() + _REID_RETRY_BACKOFF_SECONDS[backoff_idx]
                state["reid_error"] = new_error or degraded_reason
                degraded_reason = state["reid_error"]

        raw_high = getattr(state["tracker"], "track_high_thresh", 0.5)
        high_thresh = (
            float(raw_high)
            if isinstance(raw_high, (int, float)) and math.isfinite(raw_high)
            else 0.5
        )
        tracker_labels = getattr(state["tracker"], "label_filter", None)
        allowed_labels = (
            {str(item).strip().lower() for item in tracker_labels if str(item).strip()}
            if isinstance(tracker_labels, (list, tuple, set)) and tracker_labels
            else {"person"}
        )
        candidates = []
        for index, det in enumerate(detections):
            if not isinstance(det.get("box") or det.get("bbox"), (list, tuple)):
                continue
            score = float(det.get("confidence", det.get("score", 1.0)) or 0.0)
            if score < high_thresh:
                continue
            if counting and settings is not None:
                if not matches_counting_label(det, settings.labels):
                    continue
            else:
                label_val = str(det.get("label") or det.get("label_name") or "").strip().lower()
                if allowed_labels and label_val not in allowed_labels:
                    continue
            candidates.append((index, det))
        reid_candidates_count = len(candidates)

        if reid_backend is not None and candidates:
            try:
                inference_frame = frame_rgb if frame_rgb is not None else frame
                t_start = time.monotonic()
                response = reid_backend.infer(
                    inference_frame,
                    [(det.get("box") or det.get("bbox")) for _, det in candidates],
                )
                elapsed_ms = (time.monotonic() - t_start) * 1000.0
                resp_meta = response.get("metadata") or {}
                reid_inference_ms = float(resp_meta.get("inference_time_ms") or elapsed_ms)
                by_candidate = {
                    int(item["index"]): item.get("embedding")
                    for item in response.get("details") or []
                    if item.get("embedding") is not None
                }
                rejected_by_candidate = {
                    int(item["index"]): item.get("reason") or "crop_not_eligible"
                    for item in resp_meta.get("rejected") or []
                    if item.get("index") is not None
                }
                reid_extracted_count = len(by_candidate)
                reid_crop_rejected = len(rejected_by_candidate)
                for reason_key in rejected_by_candidate.values():
                    reid_crop_rejected_reasons[reason_key] = reid_crop_rejected_reasons.get(reason_key, 0) + 1
                for candidate_index, (detection_index, _det) in enumerate(candidates):
                    detections[detection_index] = dict(detections[detection_index])
                    if candidate_index in by_candidate:
                        detections[detection_index]["_reid_embedding"] = by_candidate[candidate_index]
                    elif candidate_index in rejected_by_candidate:
                        detections[detection_index]["_reid_rejected_reason"] = rejected_by_candidate[candidate_index]
                state["reid_contract"] = resp_meta.get("model_contract") or state.get("reid_contract")
                degraded_reason = None
            except Exception as exc:
                try:
                    from app.core.shared_inference import SharedInferenceOverloaded
                    reason = "queue_overloaded" if isinstance(exc, SharedInferenceOverloaded) else "runtime_unavailable"
                except Exception:
                    reason = "runtime_unavailable"
                degraded_reason = f"{reason}:{type(exc).__name__}"
        elif reid_backend is None:
            degraded_reason = degraded_reason or "runtime_unavailable"
        camera_motion = (0.0, 0.0)
        if bool(config.get("camera_motion_compensation", False)):
            state["_foreground_boxes"] = [
                (det.get("box") or det.get("bbox"))
                for det in detections
                if isinstance(det.get("box") or det.get("bbox"), (list, tuple))
            ]
            camera_motion, scene_cut = _estimate_camera_motion(
                frame_rgb if frame_rgb is not None else frame, state
            )
            state.pop("_foreground_boxes", None)
            if scene_cut and hasattr(state["tracker"], "handle_scene_cut"):
                state["tracker"].handle_scene_cut(clock_ts or 0.0)
                state["event"]["tracks"].clear()
        tracks = state["tracker"].update(
            detections, timestamp=clock_ts, degraded_reason=degraded_reason,
            camera_motion=camera_motion,
        )
    else:
        tracks = state["tracker"].update(detections, timestamp=clock_ts)
    tracked = [track.to_detection(backend) for track in tracks]
    reid_telemetry = None
    if backend == "botsort_reid":
        for detection in tracked:
            attributes = dict(detection.get("attributes") or {})
            attributes["reid_model_contract"] = state.get("reid_contract")
            detection["attributes"] = attributes
        raw_metrics = (
            state["tracker"].last_frame_metrics()
            if hasattr(state["tracker"], "last_frame_metrics")
            else None
        )
        tracker_metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
        reid_telemetry = {
            **tracker_metrics,
            "reid_candidates": reid_candidates_count,
            "reid_extracted": reid_extracted_count,
            "reid_crop_rejected": reid_crop_rejected,
            "reid_crop_rejected_reasons": reid_crop_rejected_reasons,
            "reid_inference_ms": round(reid_inference_ms, 2) if reid_inference_ms is not None else None,
            "scene_cut": bool(scene_cut),
        }
    if counting:
        box_histories = {}
        for track in tracks:
            raw_hist = getattr(track, "box_history", None)
            if isinstance(raw_hist, (list, tuple, deque)):
                box_histories[track.track_id] = list(raw_hist)
        emitted = apply_line_count(
            tracked,
            state=state["event"],
            settings=settings,
            timestamp=frame_timestamp,
            clock_timestamp=clock_ts,
            width=width,
            height=height,
            track_box_histories=box_histories,
        )
        state["last_count_timestamp"] = frame_timestamp
        state["last_count_clock"] = clock_ts
        crossing_events_payload = []
        tracker_obj = state.get("tracker")
        reid_contract = state.get("reid_contract")
        for det in emitted:
            ev_item = {
                **{key: det["attributes"][key] for key in (
                    "event_id", "gate_id", "gate_name", "direction", "occurred_at",
                )},
                "track_id": det["track_id"],
                "tracking_session_id": state["tracking_session_id"],
                "_frame_overlay": det.pop("_frame_overlay"),
            }
            if (
                backend == "botsort_reid"
                and reid_contract
                and hasattr(tracker_obj, "get_track_appearance")
            ):
                appearance = tracker_obj.get_track_appearance(det["track_id"])
                if appearance is not None and not appearance.provisional and appearance.ema is not None:
                    ev_item["_reid_embedding"] = appearance.ema.copy()
                    ev_item["_reid_model_contract"] = reid_contract
            crossing_events_payload.append(ev_item)
        event_meta = {
            "event": EVENT_LINE_COUNT,
            "event_count": len(emitted),
            "sample_interval_seconds": sample_interval,
            "gap_resets": state["event"].get("gap_resets", 0),
            "scene_cut": scene_cut,
            "crossing_events": crossing_events_payload,
        }
    else:
        emitted, event_meta = apply_event(
            tracked, config=config, state=state["event"], timestamp=frame_timestamp,
            roi_regions=roi_regions, frame_width=width, frame_height=height,
            reset_on_observation_gap=True,
        )
    metadata_payload = {
        "backend": backend,
        "tracking_session_id": state.get("tracking_session_id"),
        "reid_model_contract": state.get("reid_contract"),
        "reid_degraded_reason": degraded_reason,
        "camera_motion_compensation": bool(config.get("camera_motion_compensation", False)),
        "track_count": len(tracks),
        **event_meta,
        "upstream_count": len(detections),
    }
    if reid_telemetry is not None:
        metadata_payload["reid_telemetry"] = reid_telemetry
    return build_result(
        emitted,
        metadata=metadata_payload,
    )


def cleanup(state: Optional[dict] = None) -> None:
    if not state:
        return
    if state.get("tracker") is not None:
        state["tracker"].reset()
    if state.get("reid_backend") is not None:
        state["reid_backend"].cleanup()
        state["reid_backend"] = None
    state["event"] = init_event_state({})
