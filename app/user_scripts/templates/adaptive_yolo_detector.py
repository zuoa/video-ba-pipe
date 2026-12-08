"""
Adaptive YOLO detector.

Thin template around shared YOLO backends. Backend selection is based on model
metadata / suffix, with optional manual override.
"""

import time
from typing import Dict, Any, List, Tuple

import numpy as np

from app.config import WORKFLOW_FRAME_LOGS_ENABLED
from app.core.model_resolver import get_model_resolver
from app.user_scripts.common.result import build_result
from app.user_scripts.common.roi import (
    ROI_MODE_POST_FILTER,
    apply_roi,
    build_crop_plans,
    crop_frame,
    filter_items_by_regions,
    global_nms,
    normalize_roi_mode,
    remap_detections_to_full_frame,
    split_regions,
)
from app.user_scripts.common.yolo_backends import RKNNBackend, SharedRKNNBackend, create_backend


SCRIPT_METADATA = {
    "name": "自适应YOLO检测",
    "version": "v1.5",
    "description": "根据模型类型自动在 ultralytics / ONNX Runtime / RKNNLite 之间切换，并支持 letterbox / SAHI 推理与模型级后处理适配",
    "author": "system",
    "category": "detection",
    "tags": ["yolo", "adaptive", "rknn", "ultralytics", "single-model"],
    "config_schema": {
        "model_id": {
            "type": "model_select",
            "label": "检测模型",
            "required": True,
            "description": "选择 YOLO / RKNN 模型",
            "filters": {
                "model_type": ["YOLO", "ONNX", "RKNN"],
                "framework": ["ultralytics", "rknn", "rknnlite", "onnx"]
            }
        },
        "backend": {
            "type": "select",
            "label": "推理后端",
            "default": "auto",
            "options": [
                {"value": "auto", "label": "自动"},
                {"value": "ultralytics", "label": "Ultralytics"},
                {"value": "onnxruntime", "label": "ONNX Runtime"},
                {"value": "rknn", "label": "RKNNLite"}
            ],
            "description": "auto 会根据模型后缀和 framework 自动选择"
        },
        "class_filter": {
            "type": "int_list",
            "label": "类别过滤",
            "default": [],
            "description": "留空表示不过滤类别"
        },
        "confidence": {
            "type": "float",
            "label": "置信度阈值",
            "default": 0.6,
            "min": 0.0,
            "max": 1.0,
            "step": 0.05
        },
        "nms_iou": {
            "type": "float",
            "label": "NMS IOU",
            "default": 0.7,
            "min": 0.0,
            "max": 1.0,
            "step": 0.05,
            "description": "模型后处理 NMS 阈值，默认 0.7 与 Ultralytics 一致；值越小相邻目标越容易被合并。SAHI 跨切片融合使用独立阈值"
        },
        "inference_mode": {
            "type": "select",
            "label": "推理模式",
            "default": "letterbox",
            "options": [
                {"value": "letterbox", "label": "Letterbox（标准）"},
                {"value": "sahi", "label": "SAHI（切片推理）"}
            ],
            "description": "SAHI 适合高分辨率画面中的小目标；需将视频源解码分辨率调高，每个切片仍使用模型原有 letterbox 输入"
        },
        "sahi_slice_width": {
            "type": "int",
            "label": "SAHI切片宽度",
            "default": 640,
            "min": 32,
            "max": 4096,
            "visible_when": {"inference_mode": "sahi"},
            "description": "建议接近模型输入宽度"
        },
        "sahi_slice_height": {
            "type": "int",
            "label": "SAHI切片高度",
            "default": 640,
            "min": 32,
            "max": 4096,
            "visible_when": {"inference_mode": "sahi"},
            "description": "建议接近模型输入高度"
        },
        "sahi_overlap_width_ratio": {
            "type": "float",
            "label": "SAHI横向重叠率",
            "default": 0.2,
            "min": 0.0,
            "max": 0.9,
            "step": 0.05,
            "visible_when": {"inference_mode": "sahi"}
        },
        "sahi_overlap_height_ratio": {
            "type": "float",
            "label": "SAHI纵向重叠率",
            "default": 0.2,
            "min": 0.0,
            "max": 0.9,
            "step": 0.05,
            "visible_when": {"inference_mode": "sahi"}
        },
        "sahi_merge_metric": {
            "type": "select",
            "label": "SAHI融合度量",
            "default": "ios",
            "options": [
                {"value": "ios", "label": "IOS（较小框覆盖率）"},
                {"value": "iou", "label": "IOU"}
            ],
            "visible_when": {"inference_mode": "sahi"},
            "description": "IOS 对切片边界产生的局部重复框更敏感"
        },
        "sahi_merge_threshold": {
            "type": "float",
            "label": "SAHI融合阈值",
            "default": 0.5,
            "min": 0.0,
            "max": 1.0,
            "step": 0.05,
            "visible_when": {"inference_mode": "sahi"}
        },
        "sahi_include_full_frame": {
            "type": "boolean",
            "label": "补充整帧推理",
            "default": False,
            "visible_when": {"inference_mode": "sahi"},
            "description": "额外执行一次整帧推理，有利于保留大目标，但会增加耗时"
        },
        "sahi_parallel": {
            "type": "boolean",
            "label": "RKNN切片并行",
            "default": False,
            "visible_when": {"inference_mode": "sahi"},
            "description": "启用 RKNN 多核共享服务时，每帧共享一次图像并调度切片"
        },
        "sahi_focus_regions": {
            "type": "string",
            "label": "SAHI重点区域",
            "default": "",
            "visible_when": {"inference_mode": "sahi"},
            "description": "归一化矩形列表，例如 [[0,0.1,0.5,0.85]]。仅在可减少推理次数时执行整帧加重点区域切片，留空使用原切片策略"
        },
        "sahi_max_slices": {
            "type": "int",
            "label": "SAHI最大切片数",
            "default": 64,
            "min": 1,
            "max": 512,
            "visible_when": {"inference_mode": "sahi"},
            "description": "超过限制时拒绝推理，防止错误参数导致资源突增"
        },
        "roi_mode": {
            "type": "select",
            "label": "ROI应用模式",
            "default": "post_filter",
            "options": [
                {"value": "post_filter", "label": "后过滤"},
                {"value": "pre_mask", "label": "前掩码"},
                {"value": "crop_infer", "label": "裁剪推理"}
            ]
        },
        "roi_crop_strategy": {
            "type": "select",
            "label": "ROI裁剪策略",
            "default": "auto",
            "options": [
                {"value": "auto", "label": "自动"},
                {"value": "per_region", "label": "逐区域"},
                {"value": "union", "label": "合并外接框"}
            ],
            "description": "仅 crop_infer 使用；auto 会在小面积多ROI时合并为一次推理"
        },
        "roi_crop_padding": {
            "type": "int",
            "label": "ROI裁剪补边",
            "default": 24,
            "min": 0,
            "description": "仅 crop_infer 使用，避免边界目标被截断"
        },
        "roi_filter_metric": {
            "type": "select",
            "label": "ROI过滤判定",
            "default": "ioa",
            "options": [
                {"value": "ioa", "label": "覆盖率"},
                {"value": "center", "label": "中心点"},
                {"value": "bottom_center", "label": "底边中心"}
            ],
            "description": "crop_infer/post_filter 共用的 ROI 命中判定方式"
        },
        "roi_filter_threshold": {
            "type": "float",
            "label": "ROI覆盖率阈值",
            "default": 0.3,
            "min": 0.0,
            "max": 1.0,
            "step": 0.05,
            "description": "仅在 ROI过滤判定=覆盖率 时使用"
        },
        "input_width": {
            "type": "int",
            "label": "输入宽度",
            "default": 640,
            "description": "RKNN 模型输入宽度，auto 时会优先读取模型元数据"
        },
        "input_height": {
            "type": "int",
            "label": "输入高度",
            "default": 640,
            "description": "RKNN 模型输入高度，auto 时会优先读取模型元数据"
        },
        "rknn_input_format": {
            "type": "select",
            "label": "RKNN输入颜色",
            "default": "rgb",
            "options": [
                {"value": "rgb", "label": "RGB"},
                {"value": "bgr", "label": "BGR"}
            ],
            "description": "默认使用流水线原始 RGB 输入"
        },
        "rknn_input_encoding": {
            "type": "select",
            "label": "RKNN 输入编码",
            "default": "runtime",
            "options": [
                {"value": "runtime", "label": "模型默认"},
                {"value": "fp16_0_1", "label": "FP16 / 255"}
            ],
            "description": "用于输入为 FP16 且像素归一化为 0～1 的模型，验证失败时使用模型默认输入"
        },
        "rknn_core_mask": {
            "type": "select",
            "label": "NPU核心",
            "default": "auto",
            "options": [
                {"value": "auto", "label": "AUTO"},
                {"value": "core_0", "label": "CORE_0"},
                {"value": "core_1", "label": "CORE_1"},
                {"value": "core_2", "label": "CORE_2"}
            ],
            "description": "RKNNLite init_runtime 使用的 core_mask"
        },
        "onnx_input_format": {
            "type": "select",
            "label": "ONNX输入颜色",
            "default": "rgb",
            "options": [
                {"value": "rgb", "label": "RGB"},
                {"value": "bgr", "label": "BGR"}
            ],
            "description": "ONNX 输入图像颜色顺序"
        },
        "onnx_input_layout": {
            "type": "select",
            "label": "ONNX输入布局",
            "default": "auto",
            "options": [
                {"value": "auto", "label": "自动"},
                {"value": "nchw", "label": "NCHW"},
                {"value": "nhwc", "label": "NHWC"}
            ],
            "description": "auto 会从 ONNX 输入张量自动识别"
        },
        "onnx_input_dtype": {
            "type": "select",
            "label": "ONNX输入类型",
            "default": "auto",
            "options": [
                {"value": "auto", "label": "自动"},
                {"value": "float32", "label": "Float32"},
                {"value": "uint8", "label": "UInt8"}
            ],
            "description": "auto 会读取模型输入类型；UInt8 输入不执行 0-1 归一化"
        },
        "onnx_normalize": {
            "type": "boolean",
            "label": "ONNX归一化",
            "default": True,
            "description": "多数 YOLO ONNX 模型需要除以 255"
        },
        "onnx_provider": {
            "type": "string",
            "label": "ONNX Provider",
            "default": "",
            "description": "可选，例如 CPUExecutionProvider"
        },
        "postprocess_profile": {
            "type": "select",
            "label": "后处理适配",
            "default": "auto",
            "options": [
                {"value": "auto", "label": "自动"},
                {"value": "dense", "label": "Dense输出"},
                {"value": "head_decoded", "label": "多分支已解码Head"},
                {"value": "head_anchor_based", "label": "Anchor-based Head"},
                {"value": "head_dfl", "label": "DFL Split Head"}
            ],
            "description": "auto 会按输出 shape 选择；YOLOv8/RKNN 常见 split head 可选 head_dfl"
        },
        "model_postprocess": {
            "type": "string",
            "label": "模型后处理JSON",
            "default": "",
            "placeholder": "{\"layout\":\"channels_first\",\"strides\":[8,16,32],\"reg_max\":16}",
            "description": "按模型输出 shape 调整 layout/anchors/strides/reg_max/score_mode/bbox_format/apply_sigmoid"
        }
    },
    "performance": {
        "timeout": 15,
        "memory_limit_mb": 256,
        "gpu_required": False,
        "estimated_time_ms": 35
    },
    "dependencies": [
        "opencv-python>=4.5.0",
        "numpy>=1.19.0",
        "ultralytics>=8.0.0",
        "onnxruntime (optional on ONNX deployments)",
        "rknn-toolkit-lite2 (optional on RKNN deployments)"
    ]
}


def _resolve_roi_mode(config: dict, roi_regions: list) -> str:
    roi_mode = normalize_roi_mode(config.get("roi_mode"), default="")
    if roi_mode:
        return roi_mode
    if roi_regions:
        first_region_mode = normalize_roi_mode(roi_regions[0].get("mode"), default="")
        if first_region_mode:
            return first_region_mode
    return ROI_MODE_POST_FILTER


def _prepare_roi_regions(config: dict, roi_regions: list) -> list:
    if not roi_regions:
        return []

    default_mode = _resolve_roi_mode(config, roi_regions)
    prepared = []
    for region in roi_regions:
        normalized = dict(region)
        normalized["mode"] = normalize_roi_mode(region.get("mode"), default=default_mode)
        prepared.append(normalized)
    return prepared


def _apply_roi_filter(
    frame: np.ndarray,
    detections: List[Dict[str, Any]],
    detections_detail: List[Dict[str, Any]],
    roi_regions: list,
    config: dict,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    if not roi_regions:
        return detections, detections_detail

    metric = config.get("roi_filter_metric") or "ioa"
    threshold = float(config.get("roi_filter_threshold", 0.3))
    filtered_detections = filter_items_by_regions(
        detections,
        frame_shape=frame.shape,
        roi_regions=roi_regions,
        metric=metric,
        threshold=threshold,
    )
    filtered_details = filter_items_by_regions(
        detections_detail,
        frame_shape=frame.shape,
        roi_regions=roi_regions,
        metric=metric,
        threshold=threshold,
    )
    return filtered_detections, filtered_details


def _run_crop_infer(
    backend,
    frame: np.ndarray,
    crop_regions: list,
    config: dict,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    crop_strategy = config.get("roi_crop_strategy") or "auto"
    crop_padding = int(config.get("roi_crop_padding", 24) or 0)
    crop_plans = build_crop_plans(
        frame_shape=frame.shape,
        roi_regions=crop_regions,
        padding=crop_padding,
        strategy=crop_strategy,
    )

    aggregated_detections: List[Dict[str, Any]] = []
    aggregated_details: List[Dict[str, Any]] = []
    adapter_metadata: Dict[str, Any] = {}
    crop_boxes = []
    detections_before_merge = 0

    for crop_index, plan in enumerate(crop_plans):
        crop_box = plan["box"]
        crop_boxes.append(crop_box)
        cropped_frame = crop_frame(frame, crop_box)
        detections, details, backend_metadata = backend.infer(cropped_frame)
        if (backend_metadata or {}).get("overloaded"):
            return [], [], backend_metadata
        adapter_metadata = backend_metadata or adapter_metadata

        mapped_detections = remap_detections_to_full_frame(detections, crop_box)
        mapped_details = remap_detections_to_full_frame(details, crop_box)
        for item in mapped_details:
            item["crop_index"] = crop_index
        aggregated_detections.extend(mapped_detections)
        aggregated_details.extend(mapped_details)

    detections_before_merge = len(aggregated_detections)
    merged_detections, merged_details = global_nms(
        aggregated_detections,
        aggregated_details,
        score_threshold=float(config.get("confidence", 0.6)),
        nms_threshold=float(config.get("nms_iou", 0.7)),
    )
    merged_detections, merged_details = _apply_roi_filter(
        frame=frame,
        detections=merged_detections,
        detections_detail=merged_details,
        roi_regions=crop_regions,
        config=config,
    )

    crop_area = 0
    for crop_box in crop_boxes:
        crop_area += max(0, crop_box[2] - crop_box[0]) * max(0, crop_box[3] - crop_box[1])
    frame_area = max(1, frame.shape[0] * frame.shape[1])

    crop_metadata = {
        **adapter_metadata,
        "roi_crop_enabled": True,
        "roi_crop_strategy": crop_strategy,
        "roi_crop_padding": crop_padding,
        "roi_crop_count": len(crop_boxes),
        "roi_crop_boxes": crop_boxes,
        "roi_crop_area_ratio": float(crop_area) / float(frame_area),
        "detections_before_crop_roi_merge": detections_before_merge,
    }
    return merged_detections, merged_details, crop_metadata


def init(config: dict) -> Dict[str, Any]:
    from app import logger

    model_id = config.get("model_id")
    if not model_id:
        raise ValueError("缺少 model_id 配置，请在向导中选择一个模型")

    resolver = get_model_resolver()
    model_info = resolver._get_model_info(model_id)
    if not model_info:
        raise ValueError(f"无法解析模型信息: model_id={model_id}")

    model_path = model_info["path"]
    backend = create_backend(model_path, model_info, config)
    logger.info(
        f"[自适应YOLO检测] 初始化: model_id={model_id}, backend={backend.name}, "
        f"framework={model_info.get('framework')}, model_type={model_info.get('model_type')}, "
        f"model_path={model_path}, postprocess_profile={config.get('postprocess_profile', 'auto')}"
    )

    return {
        "backend": backend,
        "model_info": model_info,
        "model_path": model_path,
        "effective_config": backend.config,
    }


def process(
    frame: np.ndarray,
    config: dict,
    roi_regions: list = None,
    state: dict = None,
    frame_width: int = None,
    frame_height: int = None,
    pixel_format: str = 'nv12',
    shared_frame_view=None,
) -> dict:
    from app import logger
    from app.core.frame_utils import nv12_to_rgb

    start_time = time.time()
    if not state or "backend" not in state:
        return build_result([], metadata={
            "error": "模型尚未初始化",
            "error_code": "model_not_initialized",
        })

    frame_looks_rgb = (
        isinstance(frame, np.ndarray)
        and frame.ndim == 3
        and frame.shape[2] in (3, 4)
    )
    if pixel_format == 'nv12' and not frame_looks_rgb:
        try:
            if shared_frame_view is not None:
                frame = shared_frame_view.get_rgb()
            else:
                frame = nv12_to_rgb(frame, width=frame_width, height=frame_height)
        except Exception as exc:
            logger.error(f"[自适应YOLO检测] NV12 转 RGB 失败: {exc}", exc_info=True)
            return build_result([], metadata={
                "error": f"输入帧转换失败: {exc}",
                "error_code": "invalid_input_frame",
                "pixel_format": pixel_format,
            })

    if isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[2] == 4:
        frame = frame[:, :, :3]
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
        return build_result([], metadata={
            "error": (
                f"不支持的输入帧格式: shape={getattr(frame, 'shape', None)}, "
                f"pixel_format={pixel_format}"
            ),
            "error_code": "invalid_input_frame",
            "pixel_format": pixel_format,
        })

    backend = state["backend"]
    effective_config = state.get("effective_config") or getattr(backend, "config", config)
    roi_regions_effective = _prepare_roi_regions(effective_config, roi_regions)
    _, crop_infer_regions, post_filter_regions = split_regions(roi_regions_effective)
    roi_modes = sorted({region.get("mode", ROI_MODE_POST_FILTER) for region in roi_regions_effective}) if roi_regions_effective else []
    crop_infer_enabled = bool(crop_infer_regions) and backend.name == "rknn"
    crop_infer_fallback = bool(crop_infer_regions) and backend.name != "rknn"

    try:
        if crop_infer_enabled:
            detections, detections_detail, backend_metadata = _run_crop_infer(
                backend=backend,
                frame=frame,
                crop_regions=crop_infer_regions,
                config=effective_config,
            )
        else:
            frame_to_detect, _ = apply_roi(frame, [], roi_regions_effective)
            if shared_frame_view is not None and frame_to_detect is frame and isinstance(backend, (RKNNBackend, SharedRKNNBackend)):
                detections, detections_detail, backend_metadata = backend.infer(
                    frame_to_detect, shared_frame_view=shared_frame_view
                )
            else:
                detections, detections_detail, backend_metadata = backend.infer(frame_to_detect)
    except Exception as exc:
        logger.error(
            f"[自适应YOLO检测] 推理失败: backend={backend.name}, "
            f"model={state.get('model_path')}, error={exc}",
            exc_info=True,
        )
        return build_result([], metadata={
            "error": f"{backend.name} 推理失败: {exc}",
            "error_code": "inference_failed",
            "backend": backend.name,
            "model_path": state.get("model_path"),
        })

    detections_before_roi = len(detections)
    roi_filtered_count = 0
    filter_regions = list(post_filter_regions)
    if crop_infer_fallback:
        filter_regions = crop_infer_regions + filter_regions
    if filter_regions and detections:
        detections, detections_detail = _apply_roi_filter(
            frame=frame,
            detections=detections,
            detections_detail=detections_detail,
            roi_regions=filter_regions,
            config=effective_config,
        )
        roi_filtered_count = detections_before_roi - len(detections)

    processing_time = (time.time() - start_time) * 1000.0
    metadata = {
        "backend": backend.name,
        "model_path": state.get("model_path"),
        "model_type": state.get("model_info", {}).get("model_type"),
        "framework": state.get("model_info", {}).get("framework"),
        "total_detections": len(detections),
        "inference_time_ms": processing_time,
        "confidence_threshold": float(effective_config.get("confidence", 0.6)),
        "class_filter": effective_config.get("class_filter") or "all",
        "detections_detail": detections_detail,
        "image_size": {
            "height": frame.shape[0],
            "width": frame.shape[1],
        },
        **(backend_metadata or {}),
    }

    postprocess_warning = metadata.get("postprocess_warning")
    if postprocess_warning and metadata.get("postprocess_profile") == "unsupported":
        metadata["error"] = postprocess_warning
        metadata["error_code"] = "unsupported_model_output"
        logger.error(
            f"[自适应YOLO检测] 模型输出不兼容: backend={backend.name}, "
            f"model={state.get('model_path')}, detail={postprocess_warning}"
        )

    if roi_regions_effective:
        metadata["roi_enabled"] = True
        metadata["roi_mode"] = roi_modes[0] if len(roi_modes) == 1 else "mixed"
        metadata["roi_modes"] = roi_modes
        metadata["roi_regions_count"] = len(roi_regions_effective)
        metadata["roi_crop_requested"] = bool(crop_infer_regions)
        metadata["roi_crop_active"] = crop_infer_enabled
        metadata["roi_crop_backend_fallback"] = crop_infer_fallback
        metadata["roi_filter_metric"] = effective_config.get("roi_filter_metric") or "ioa"
        metadata["roi_filter_threshold"] = float(effective_config.get("roi_filter_threshold", 0.3))
        metadata["detections_before_roi"] = detections_before_roi
        metadata["roi_filtered_count"] = roi_filtered_count

    if WORKFLOW_FRAME_LOGS_ENABLED:
        logger.info(
            f"[自适应YOLO检测] 完成: backend={backend.name}, "
            f"detections={len(detections)}, time={processing_time:.2f}ms, "
            f"model={state.get('model_path')}"
        )
    return build_result(detections, metadata=metadata)


def cleanup(state: dict) -> None:
    backend = (state or {}).get("backend")
    if backend is not None and hasattr(backend, "cleanup"):
        backend.cleanup()
    if isinstance(state, dict):
        state.pop("backend", None)
