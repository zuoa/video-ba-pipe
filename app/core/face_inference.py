"""Portable face detection and embedding runtime.

The business contract is deliberately backend-neutral. Detection artifacts may
emit SCRFD multi-scale tensors, a combined ``N x 15`` face tensor, or separate
boxes/scores/landmarks tensors declared in artifact metadata.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import platform
import tempfile
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from app.core.runtime_threads import resolve_ort_thread_counts


class FaceInferenceError(RuntimeError):
    pass


_RUNNER_PLUGINS = {}
_RUNNER_PLUGIN_LOCK = threading.RLock()
_RUNNER_PLUGIN_ERRORS = []
_RUNNER_PLUGINS_LOADED = False
_BUILTIN_ARTIFACT_RUNTIMES = {
    'onnxruntime', 'onnxruntime-cuda', 'onnxruntime-cann',
    'onnxruntime-openvino', 'onnxruntime-coreml', 'onnxruntime-dml',
    'tensorrt', 'rknn', 'torchscript',
}

ONNX_PROVIDER_BY_RUNTIME: Dict[str, List[str]] = {
    'onnxruntime': ['CPUExecutionProvider'],
    'onnxruntime-cuda': ['CUDAExecutionProvider', 'CPUExecutionProvider'],
    'onnxruntime-cann': ['CANNExecutionProvider', 'CPUExecutionProvider'],
    'onnxruntime-openvino': ['OpenVINOExecutionProvider', 'CPUExecutionProvider'],
    'onnxruntime-coreml': ['CoreMLExecutionProvider', 'CPUExecutionProvider'],
    'onnxruntime-dml': ['DmlExecutionProvider', 'CPUExecutionProvider'],
    'tensorrt': ['TensorrtExecutionProvider', 'CUDAExecutionProvider', 'CPUExecutionProvider'],
}

_ONNX_RUNTIME_BY_PROVIDER: Dict[str, str] = {
    'CPUExecutionProvider': 'onnxruntime',
    'CUDAExecutionProvider': 'onnxruntime-cuda',
    'CANNExecutionProvider': 'onnxruntime-cann',
    'OpenVINOExecutionProvider': 'onnxruntime-openvino',
    'CoreMLExecutionProvider': 'onnxruntime-coreml',
    'DmlExecutionProvider': 'onnxruntime-dml',
    'TensorrtExecutionProvider': 'tensorrt',
}

_DEVICE_BY_ONNX_PROVIDER: Dict[str, str] = {
    'TensorrtExecutionProvider': 'cuda:0',
    'CUDAExecutionProvider': 'cuda:0',
    'CANNExecutionProvider': 'npu',
    'OpenVINOExecutionProvider': 'openvino',
    'CoreMLExecutionProvider': 'coreml',
    'DmlExecutionProvider': 'dml',
    'CPUExecutionProvider': 'cpu',
}

ONNX_PORTABLE_RUNTIMES = frozenset({
    'onnxruntime',
    'onnxruntime-cuda',
    'onnxruntime-cann',
    'onnxruntime-openvino',
    'onnxruntime-coreml',
    'onnxruntime-dml',
    'tensorrt',
})


def register_face_runner(runtime: str, factory, *, extensions=()):
    """Register a deployment-specific runner without changing business code."""
    name = str(runtime or '').strip().lower()
    if not name or not name.replace('-', '').replace('_', '').isalnum():
        raise ValueError('推理插件名称无效')
    if not callable(factory):
        raise TypeError('推理插件 factory 必须可调用')
    normalized_extensions = {
        value if str(value).startswith('.') else f'.{value}'
        for value in (extensions or ())
    }
    with _RUNNER_PLUGIN_LOCK:
        _RUNNER_PLUGINS[name] = (factory, {
            str(value).lower() for value in normalized_extensions
        })


register_inference_runner = register_face_runner


def _load_runner_plugins():
    global _RUNNER_PLUGINS_LOADED
    with _RUNNER_PLUGIN_LOCK:
        if _RUNNER_PLUGINS_LOADED:
            return list(_RUNNER_PLUGIN_ERRORS)
        modules = []
        for env_key in ('FACE_INFERENCE_PLUGIN_MODULES', 'REID_INFERENCE_PLUGIN_MODULES'):
            for value in os.getenv(env_key, '').split(','):
                module_name = value.strip()
                if module_name and module_name not in modules:
                    modules.append(module_name)
        for module_name in modules:
            try:
                importlib.import_module(module_name)
            except Exception as exc:
                _RUNNER_PLUGIN_ERRORS.append(f'{module_name}: {exc}')
        _RUNNER_PLUGINS_LOADED = True
        return list(_RUNNER_PLUGIN_ERRORS)


def supported_face_runtimes():
    """Return artifact runtime names accepted for model uploads."""
    errors = _load_runner_plugins()
    with _RUNNER_PLUGIN_LOCK:
        runtimes = _BUILTIN_ARTIFACT_RUNTIMES | set(_RUNNER_PLUGINS)
    return sorted(runtimes), errors


def _host_available_face_backends(capabilities: Dict[str, Any]) -> List[str]:
    """Return execution backends that the current host can actually start."""
    available = set()
    providers = set(capabilities.get('onnx_providers') or [])
    for provider_name, runtime_name in _ONNX_RUNTIME_BY_PROVIDER.items():
        if provider_name in providers:
            available.add(runtime_name)
    if capabilities.get('tensorrt_native_available'):
        available.add('tensorrt')
    if capabilities.get('is_rockchip') and capabilities.get('rknn_available'):
        available.add('rknn')
    if capabilities.get('torch_available') or capabilities.get('torch_cuda_available'):
        available.add('torchscript')
    _load_runner_plugins()
    with _RUNNER_PLUGIN_LOCK:
        available.update(_RUNNER_PLUGINS)
    return sorted(available)


def available_face_runtimes(
    capabilities: Optional[Dict[str, Any]] = None,
):
    """Return host-runnable backends, separate from uploadable artifact types."""
    if capabilities is None:
        capabilities = runtime_capabilities()
    runtimes = (
        capabilities.get('available_runtimes')
        or _host_available_face_backends(capabilities)
    )
    return list(runtimes), list(capabilities.get('plugin_errors') or [])


def face_runtime_extensions(runtime: str):
    name = str(runtime or '').strip().lower()
    builtin = {
        'onnxruntime': {'.onnx'},
        'onnxruntime-cuda': {'.onnx'},
        'onnxruntime-cann': {'.onnx'},
        'onnxruntime-openvino': {'.onnx'},
        'onnxruntime-coreml': {'.onnx'},
        'onnxruntime-dml': {'.onnx'},
        'tensorrt': {'.onnx', '.engine', '.plan'},
        'rknn': {'.rknn'},
        'torchscript': {'.pt', '.pth'},
    }
    if name in builtin:
        return builtin[name]
    _load_runner_plugins()
    with _RUNNER_PLUGIN_LOCK:
        registered = _RUNNER_PLUGINS.get(name)
    return set(registered[1]) if registered else set()


def _l2_normalize(vector) -> np.ndarray:
    value = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(value))
    if not np.isfinite(norm) or norm <= 1e-12:
        raise FaceInferenceError('特征模型返回了无效向量')
    return np.ascontiguousarray(value / norm, dtype=np.float32)


def _parse_shape(value: Any, default: Tuple[int, int]) -> Tuple[int, int]:
    if isinstance(value, str):
        parts = value.lower().replace(' ', '').split('x')
        if len(parts) == 2 and all(part.isdigit() for part in parts):
            return int(parts[0]), int(parts[1])
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return int(value[-1]), int(value[-2])
    return default


def _scrfd_matrix(value: np.ndarray, columns: int, label: str) -> np.ndarray:
    array = np.asarray(value)
    if array.ndim == 0:
        raise FaceInferenceError(f'SCRFD {label}输出维度无效')
    if array.ndim > 1 and array.shape[-1] == columns:
        return array.reshape(-1, columns).astype(np.float32, copy=False)
    if columns == 1:
        return array.reshape(-1, 1).astype(np.float32, copy=False)
    raise FaceInferenceError(f'SCRFD {label}输出应为 N×{columns}')


@lru_cache(maxsize=64)
def _scrfd_anchor_centers(height: int, width: int, stride: int, anchors: int) -> np.ndarray:
    centers = np.stack(
        np.mgrid[:height, :width][::-1], axis=-1,
    ).astype(np.float32)
    centers = (centers * float(stride)).reshape(-1, 2)
    if anchors > 1:
        centers = np.repeat(centers, anchors, axis=0)
    centers.setflags(write=False)
    return centers


def _decode_scrfd_outputs(
    arrays: Sequence[np.ndarray],
    input_width: int,
    input_height: int,
    confidence: Optional[float] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    output_count = len(arrays)
    if output_count == 9:
        strides = (8, 16, 32)
        anchors = 2
    elif output_count == 15:
        strides = (8, 16, 32, 64, 128)
        anchors = 1
    elif output_count in {6, 10}:
        raise FaceInferenceError('SCRFD 检测模型没有五点关键点输出')
    else:
        raise FaceInferenceError('SCRFD 检测模型应提供 9 或 15 个多尺度输出')

    feature_map_count = len(strides)
    decoded_boxes = []
    decoded_scores = []
    decoded_landmarks = []
    conf_thresh = float(confidence) if confidence is not None else None
    for index, stride in enumerate(strides):
        scores = np.asarray(arrays[index])
        if scores.ndim > 1 and scores.shape[-1] > 1:
            scores = scores.reshape(-1, scores.shape[-1])[:, -1]
        else:
            scores = _scrfd_matrix(scores, 1, '分数').reshape(-1)
        raw_boxes = _scrfd_matrix(
            arrays[index + feature_map_count], 4, '边框',
        )
        raw_landmarks = _scrfd_matrix(
            arrays[index + feature_map_count * 2], 10, '关键点',
        )
        height = input_height // stride
        width = input_width // stride
        expected = height * width * anchors
        if not (
            len(scores) == expected
            and len(raw_boxes) == expected
            and len(raw_landmarks) == expected
        ):
            raise FaceInferenceError(
                f'SCRFD stride={stride} 输出数量与 {input_width}x{input_height} 输入不匹配'
            )

        if conf_thresh is not None:
            sel = np.flatnonzero(np.isfinite(scores) & (scores >= conf_thresh))
            if sel.size == 0:
                continue
            centers = _scrfd_anchor_centers(height, width, stride, anchors)[sel]
            boxes = raw_boxes[sel] * float(stride)
            landmarks = raw_landmarks[sel] * float(stride)
            sel_scores = scores[sel].astype(np.float32, copy=False)
        else:
            centers = _scrfd_anchor_centers(height, width, stride, anchors)
            boxes = raw_boxes * float(stride)
            landmarks = raw_landmarks * float(stride)
            sel_scores = scores.astype(np.float32, copy=False)

        level_boxes = np.stack((
            centers[:, 0] - boxes[:, 0],
            centers[:, 1] - boxes[:, 1],
            centers[:, 0] + boxes[:, 2],
            centers[:, 1] + boxes[:, 3],
        ), axis=-1)
        level_landmarks = np.empty_like(landmarks, dtype=np.float32)
        level_landmarks[:, 0::2] = centers[:, 0:1] + landmarks[:, 0::2]
        level_landmarks[:, 1::2] = centers[:, 1:2] + landmarks[:, 1::2]
        decoded_boxes.append(level_boxes)
        decoded_scores.append(sel_scores)
        decoded_landmarks.append(level_landmarks)
    if not decoded_boxes:
        return (
            np.empty((0, 4), dtype=np.float32),
            np.empty((0,), dtype=np.float32),
            np.empty((0, 10), dtype=np.float32),
        )
    return (
        np.concatenate(decoded_boxes, axis=0),
        np.concatenate(decoded_scores, axis=0),
        np.concatenate(decoded_landmarks, axis=0),
    )


def _letterbox(image: np.ndarray, width: int, height: int):
    source_h, source_w = image.shape[:2]
    scale = min(width / source_w, height / source_h)
    resized_w = max(1, int(round(source_w * scale)))
    resized_h = max(1, int(round(source_h * scale)))
    resized = cv2.resize(image, (resized_w, resized_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    pad_x = (width - resized_w) // 2
    pad_y = (height - resized_h) // 2
    canvas[pad_y:pad_y + resized_h, pad_x:pad_x + resized_w] = resized
    return canvas, scale, pad_x, pad_y


def _nms(boxes: np.ndarray, scores: np.ndarray, threshold: float) -> List[int]:
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes.T
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        index = int(order[0])
        keep.append(index)
        if order.size == 1:
            break
        remaining = order[1:]
        xx1 = np.maximum(x1[index], x1[remaining])
        yy1 = np.maximum(y1[index], y1[remaining])
        xx2 = np.minimum(x2[index], x2[remaining])
        yy2 = np.minimum(y2[index], y2[remaining])
        intersection = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        union = areas[index] + areas[remaining] - intersection
        iou = np.divide(intersection, union, out=np.zeros_like(intersection), where=union > 0)
        order = remaining[iou <= threshold]
    return keep


class ModelRunner:
    runtime = 'base'

    def infer(self, tensor: np.ndarray) -> List[np.ndarray]:
        raise NotImplementedError

    def close(self):
        return None


class OnnxRunner(ModelRunner):
    runtime = 'onnxruntime'

    def __init__(self, path: str, metadata: Dict[str, Any]):
        try:
            import onnxruntime as ort
        except Exception as exc:
            raise FaceInferenceError(f'ONNX Runtime 不可用: {exc}') from exc
        requested = metadata.get('providers')
        if not requested:
            requested = _preferred_onnx_providers(ort.get_available_providers())
        requested_list = list(requested)
        cpu_only = all(str(p) == 'CPUExecutionProvider' for p in requested_list)
        session_kwargs: Dict[str, Any] = {'providers': requested_list}
        if hasattr(ort, 'SessionOptions'):
            sess_options = ort.SessionOptions()
            intra, inter = resolve_ort_thread_counts(metadata, cpu_only=cpu_only)
            sess_options.intra_op_num_threads = intra
            sess_options.inter_op_num_threads = inter
            if hasattr(ort, 'ExecutionMode'):
                sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            if hasattr(ort, 'GraphOptimizationLevel'):
                sess_options.graph_optimization_level = (
                    ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                )
            session_kwargs['sess_options'] = sess_options
        self.session = ort.InferenceSession(path, **session_kwargs)
        self.input_name = metadata.get('input_name') or self.session.get_inputs()[0].name
        self.providers = list(self.session.get_providers())
        self.device = next(
            (
                _DEVICE_BY_ONNX_PROVIDER[provider]
                for provider in self.providers
                if provider in _DEVICE_BY_ONNX_PROVIDER
            ),
            'cpu',
        )

    def infer(self, tensor: np.ndarray) -> List[np.ndarray]:
        return [np.asarray(item) for item in self.session.run(None, {self.input_name: tensor})]

    def close(self):
        self.session = None


class NativeTensorRtRunner(ModelRunner):
    """Native TensorRT runner backed by torch.cuda buffers (no pycuda needed).

    Supports both pre-built ``.engine``/``.plan`` files and portable ``.onnx``
    models compiled once and cached atomically on disk per GPU/TensorRT version.
    """

    runtime = 'tensorrt'

    def __init__(self, path: str, metadata: Dict[str, Any]):
        try:
            import tensorrt as trt
        except Exception as exc:
            raise FaceInferenceError(f'TensorRT 不可用: {exc}') from exc
        try:
            import torch
        except Exception as exc:
            raise FaceInferenceError(f'PyTorch CUDA 不可用（Native TensorRT 依赖）: {exc}') from exc
        if not torch.cuda.is_available():
            raise FaceInferenceError('当前环境 CUDA 不可用，无法启动 TensorRT')

        self.trt = trt
        self.torch = torch
        self.device = 'cuda:0'
        self._lock = threading.RLock()
        self._trt_logger = trt.Logger(trt.Logger.WARNING)
        self._runtime = trt.Runtime(self._trt_logger)
        self.engine = self._load_or_build_engine(path, metadata)
        self.context = self.engine.create_execution_context()
        if self.context is None:
            raise FaceInferenceError('TensorRT 创建执行上下文失败')

        self.input_names: List[str] = []
        self.output_names: List[str] = []
        for idx in range(int(self.engine.num_io_tensors)):
            name = self.engine.get_tensor_name(idx)
            mode = self.engine.get_tensor_mode(name)
            if mode == trt.TensorIOMode.INPUT:
                self.input_names.append(name)
            else:
                self.output_names.append(name)
        if not self.input_names or not self.output_names:
            raise FaceInferenceError('TensorRT 引擎缺少输入或输出张量')
        self.input_name = metadata.get('input_name') or self.input_names[0]
        self._engine_input_shape = tuple(int(d) for d in self.engine.get_tensor_shape(self.input_name))
        self._has_dynamic_input = any(d < 0 for d in self._engine_input_shape)
        self._stream = (
            torch.cuda.Stream(device=self.device)
            if hasattr(torch.cuda, 'Stream')
            else torch.cuda.current_stream()
        )

    @staticmethod
    def _resolve_cache_dir(path: str) -> str:
        override = (os.getenv('TENSORRT_CACHE_DIR') or '').strip()
        candidates = [
            override,
            os.path.join(os.path.dirname(os.path.abspath(path)), '.trt_cache'),
            os.path.join(tempfile.gettempdir(), 'video_ba_pipe_trt_cache'),
        ]
        for directory in candidates:
            if not directory:
                continue
            try:
                os.makedirs(directory, exist_ok=True)
                return directory
            except OSError:
                continue
        return tempfile.gettempdir()

    @staticmethod
    def _resolve_spatial_dims(metadata: Dict[str, Any]) -> Tuple[int, int]:
        height = metadata.get('input_height')
        width = metadata.get('input_width')
        if height and width:
            return int(height), int(width)
        size = str(metadata.get('input_size') or '').lower().replace(' ', '')
        if 'x' in size:
            parts = size.split('x', 1)
            if all(part.isdigit() for part in parts):
                return int(parts[0]), int(parts[1])
        w, h = _parse_shape(metadata.get('input_shape'), (320, 320))
        return int(h), int(w)

    def _cache_key(
        self,
        path: str,
        metadata: Dict[str, Any],
        fp16: bool,
        max_batch: int,
        opt_batch: int,
        opt_level: int,
    ) -> str:
        artifact_sha = str(metadata.get('artifact_sha256') or '').lower()
        if not artifact_sha:
            digest = hashlib.sha256()
            with open(path, 'rb') as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(chunk)
            artifact_sha = digest.hexdigest()
        gpu_name = ''
        compute_cap = ''
        try:
            gpu_name = str(self.torch.cuda.get_device_name(0))
            major, minor = self.torch.cuda.get_device_capability(0)
            compute_cap = f'{major}.{minor}'
        except Exception:
            pass
        payload = json.dumps({
            'sha256': artifact_sha,
            'trt': getattr(self.trt, '__version__', 'unknown'),
            'gpu': gpu_name,
            'cc': compute_cap,
            'fp16': bool(fp16),
            'opt_level': int(opt_level),
            'max_batch': int(max_batch),
            'opt_batch': int(opt_batch),
            'input_size': metadata.get('input_size'),
            'input_shape': metadata.get('input_shape'),
        }, sort_keys=True)
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]

    def _load_or_build_engine(self, path: str, metadata: Dict[str, Any]):
        trt = self.trt
        lower_path = path.lower()
        if lower_path.endswith(('.engine', '.plan')):
            with open(path, 'rb') as handle:
                plan_bytes = handle.read()
            engine = self._runtime.deserialize_cuda_engine(plan_bytes)
            if engine is None:
                raise FaceInferenceError(f'无法反序列化 TensorRT 引擎: {path}')
            return engine

        fp16_env = os.getenv('TENSORRT_FP16', 'true').strip().lower() not in ('0', 'false', 'no')
        want_fp16 = bool(metadata.get('fp16', True)) and fp16_env
        opt_level = min(
            5,
            max(
                0,
                int(
                    metadata.get('trt_builder_opt_level')
                    if metadata.get('trt_builder_opt_level') is not None
                    else os.getenv('TENSORRT_BUILDER_OPT_LEVEL', '1')
                ),
            ),
        )
        max_batch = max(1, int(metadata.get('batch_size') or 16))
        opt_batch = min(max_batch, max(1, int(metadata.get('trt_opt_batch_size') or min(4, max_batch))))

        cache_dir = self._resolve_cache_dir(path)
        stem = os.path.splitext(os.path.basename(path))[0]
        cache_key = self._cache_key(path, metadata, want_fp16, max_batch, opt_batch, opt_level)
        cache_path = os.path.join(cache_dir, f'{stem}.{cache_key}.engine')

        if os.path.isfile(cache_path):
            try:
                with open(cache_path, 'rb') as handle:
                    cached_bytes = handle.read()
                engine = self._runtime.deserialize_cuda_engine(cached_bytes)
                if engine is not None:
                    return engine
            except Exception:
                pass
            try:
                os.unlink(cache_path)
            except OSError:
                pass

        builder = trt.Builder(self._trt_logger)
        network_flags = 1 << int(trt.NetworkDefinitionCreationFlag.EXPLICIT_BATCH)
        network = builder.create_network(network_flags)
        parser = trt.OnnxParser(network, self._trt_logger)
        if not parser.parse_from_file(path):
            errors = [str(parser.get_error(i)) for i in range(int(parser.num_errors))]
            raise FaceInferenceError(f'TensorRT 解析 ONNX 失败: {"; ".join(errors)}')

        config = builder.create_builder_config()
        workspace_mb = max(
            64,
            int(metadata.get('trt_workspace_mb') or os.getenv('TENSORRT_WORKSPACE_MB') or 256),
        )
        if hasattr(config, 'set_memory_pool_limit') and hasattr(trt, 'MemoryPoolType'):
            config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, workspace_mb * 1024 * 1024)
        if hasattr(config, 'builder_optimization_level'):
            config.builder_optimization_level = opt_level
        if hasattr(config, 'avg_timing_iterations'):
            config.avg_timing_iterations = 1
        if want_fp16 and getattr(builder, 'platform_has_fast_fp16', False):
            config.set_flag(trt.BuilderFlag.FP16)

        has_dynamic = False
        profile = None
        default_h, default_w = self._resolve_spatial_dims(metadata)
        for idx in range(int(network.num_inputs)):
            inp = network.get_input(idx)
            dims = [int(d) for d in inp.shape]
            if any(d < 0 for d in dims):
                if profile is None:
                    profile = builder.create_optimization_profile()
                has_dynamic = True
                min_dims = list(dims)
                opt_dims = list(dims)
                max_dims = list(dims)
                if dims[0] < 0:
                    min_dims[0] = 1
                    opt_dims[0] = opt_batch
                    max_dims[0] = max_batch
                for dim_idx in range(1, len(dims)):
                    if dims[dim_idx] < 0:
                        fallback = default_h if dim_idx == len(dims) - 2 else default_w
                        min_dims[dim_idx] = fallback
                        opt_dims[dim_idx] = fallback
                        max_dims[dim_idx] = fallback
                profile.set_shape(inp.name, tuple(min_dims), tuple(opt_dims), tuple(max_dims))
        if has_dynamic and profile is not None:
            config.add_optimization_profile(profile)

        serialized = builder.build_serialized_network(network, config)
        if serialized is None:
            raise FaceInferenceError(f'TensorRT 构建序列化引擎失败: {path}')
        plan_bytes = bytes(serialized)

        tmp_path = f'{cache_path}.tmp.{os.getpid()}.{threading.get_ident()}'
        try:
            with open(tmp_path, 'wb') as handle:
                handle.write(plan_bytes)
            os.replace(tmp_path, cache_path)
        except OSError:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass

        engine = self._runtime.deserialize_cuda_engine(plan_bytes)
        if engine is None:
            raise FaceInferenceError('TensorRT 反序列化新建引擎失败')
        return engine

    def _trt_dtype_to_torch(self, dtype):
        trt = self.trt
        torch = self.torch
        mapping = {
            trt.DataType.FLOAT: torch.float32,
            trt.DataType.HALF: torch.float16,
            trt.DataType.INT32: torch.int32,
            trt.DataType.INT8: torch.int8,
            trt.DataType.UINT8: torch.uint8,
            trt.DataType.BOOL: torch.bool,
        }
        if hasattr(trt.DataType, 'INT64'):
            mapping[trt.DataType.INT64] = torch.int64
        return mapping.get(dtype, torch.float32)

    def _trt_dtype_to_numpy(self, dtype):
        if hasattr(self.trt, 'nptype'):
            try:
                return self.trt.nptype(dtype)
            except Exception:
                pass
        trt = self.trt
        mapping = {
            trt.DataType.FLOAT: np.float32,
            trt.DataType.HALF: np.float16,
            trt.DataType.INT32: np.int32,
            trt.DataType.INT8: np.int8,
            trt.DataType.UINT8: np.uint8,
            trt.DataType.BOOL: np.bool_,
        }
        if hasattr(trt.DataType, 'INT64'):
            mapping[trt.DataType.INT64] = np.int64
        return mapping.get(dtype, np.float32)

    def infer(self, tensor: np.ndarray) -> List[np.ndarray]:
        with self._lock:
            arr = np.ascontiguousarray(tensor)
            actual_batch = int(arr.shape[0]) if arr.ndim > 0 else 1
            padded = False
            if (
                not self._has_dynamic_input
                and len(self._engine_input_shape) >= 1
                and self._engine_input_shape[0] > 0
                and actual_batch < self._engine_input_shape[0]
            ):
                pad_count = self._engine_input_shape[0] - actual_batch
                pad_tail = np.repeat(arr[-1:], pad_count, axis=0)
                arr = np.ascontiguousarray(np.concatenate([arr, pad_tail], axis=0))
                padded = True

            input_shape = arr.shape
            if self._has_dynamic_input:
                if not self.context.set_input_shape(self.input_name, input_shape):
                    raise FaceInferenceError(
                        f'TensorRT 拒绝输入 {self.input_name} 的形状 {input_shape}'
                    )
            elif input_shape != self._engine_input_shape:
                raise FaceInferenceError(
                    f'TensorRT 输入 {self.input_name} 的形状不匹配: '
                    f'期望 {self._engine_input_shape}，实际 {input_shape}'
                )

            expected_np_dtype = self._trt_dtype_to_numpy(
                self.engine.get_tensor_dtype(self.input_name)
            )
            if arr.dtype != expected_np_dtype:
                arr = np.ascontiguousarray(arr.astype(expected_np_dtype, copy=False))

            stream = self._stream or self.torch.cuda.current_stream()
            stream_ctx = (
                self.torch.cuda.stream(stream)
                if hasattr(self.torch.cuda, 'stream')
                else None
            )
            if stream_ctx is not None:
                stream_ctx.__enter__()
            try:
                input_gpu = self.torch.from_numpy(arr).to(device=self.device).contiguous()
                self.context.set_tensor_address(self.input_name, int(input_gpu.data_ptr()))

                output_tensors = []
                for name in self.output_names:
                    out_shape = tuple(int(d) for d in self.context.get_tensor_shape(name))
                    out_dtype = self._trt_dtype_to_torch(self.engine.get_tensor_dtype(name))
                    out_gpu = self.torch.empty(out_shape, dtype=out_dtype, device=self.device)
                    self.context.set_tensor_address(name, int(out_gpu.data_ptr()))
                    output_tensors.append(out_gpu)

                ok = self.context.execute_async_v3(stream_handle=int(stream.cuda_stream))
                if not ok:
                    raise FaceInferenceError('TensorRT 推理执行失败')
                stream.synchronize()
            finally:
                if stream_ctx is not None:
                    stream_ctx.__exit__(None, None, None)

            results = []
            for out_gpu in output_tensors:
                host = out_gpu.detach().cpu().numpy()
                if padded and host.ndim > 0 and host.shape[0] >= actual_batch:
                    host = np.ascontiguousarray(host[:actual_batch])
                results.append(host)
            return results

    def close(self):
        with self._lock:
            self.context = None
            self.engine = None
            self._runtime = None


class RknnRunner(ModelRunner):
    runtime = 'rknn'

    def __init__(self, path: str, metadata: Dict[str, Any], *, parallel_core: str | None = None):
        from app.user_scripts.common.yolo_backends import _rknn_native_call_lock

        try:
            from rknnlite.api import RKNNLite
        except Exception as exc:
            raise FaceInferenceError(f'RKNNLite 不可用: {exc}') from exc
        self.device = 'npu'
        self._native_lock = _rknn_native_call_lock
        if parallel_core is not None and parallel_core not in ('core_0', 'core_1', 'core_2'):
            raise FaceInferenceError('RKNN 并行调用需要指定单个 NPU 核心')
        self._parallel_core = parallel_core
        core_mask = str(
            parallel_core or metadata.get('core_mask') or os.getenv('RKNN_CORE_MASK') or 'auto'
        ).strip().lower()
        mask_map = {
            'auto': RKNNLite.NPU_CORE_AUTO,
            'core_0': RKNNLite.NPU_CORE_0,
            'core_1': RKNNLite.NPU_CORE_1,
            'core_2': RKNNLite.NPU_CORE_2,
        }
        for key, attr in (
            ('core_0_1', 'NPU_CORE_0_1'),
            ('core_0_1_2', 'NPU_CORE_0_1_2'),
            ('all', 'NPU_CORE_ALL'),
        ):
            if hasattr(RKNNLite, attr):
                mask_map[key] = getattr(RKNNLite, attr)
        with self._native_lock():
            self.model = RKNNLite()
            try:
                result = self.model.load_rknn(path)
                if result != 0:
                    raise FaceInferenceError(f'RKNN 模型加载失败: code={result}')
                result = self.model.init_runtime(core_mask=mask_map.get(core_mask, RKNNLite.NPU_CORE_AUTO))
                if result != 0:
                    raise FaceInferenceError(f'RKNN runtime 初始化失败: code={result}')
            except Exception:
                self.model.release()
                raise

    def infer(self, tensor: np.ndarray) -> List[np.ndarray]:
        with self._native_lock(self._parallel_core):
            return [np.asarray(item) for item in self.model.inference(inputs=[tensor])]

    def close(self):
        with self._native_lock():
            if self.model is not None:
                self.model.release()
                self.model = None


class TorchScriptRunner(ModelRunner):
    runtime = 'torchscript'

    def __init__(self, path: str, metadata: Dict[str, Any]):
        try:
            import torch
        except Exception as exc:
            raise FaceInferenceError(f'PyTorch 不可用: {exc}') from exc
        requested = str(metadata.get('device') or 'auto').lower()
        if requested == 'auto':
            if torch.cuda.is_available():
                self.device = 'cuda'
            elif hasattr(torch.backends, 'mps') and torch.backends.mps.is_available():
                self.device = 'mps'
            else:
                self.device = 'cpu'
        else:
            self.device = requested
        self.torch = torch
        self.model = torch.jit.load(path, map_location=self.device).eval()

    def infer(self, tensor: np.ndarray) -> List[np.ndarray]:
        value = self.torch.from_numpy(tensor).to(self.device)
        with self.torch.inference_mode():
            outputs = self.model(value)
        if not isinstance(outputs, (list, tuple)):
            outputs = [outputs]
        return [item.detach().float().cpu().numpy() for item in outputs]

    def close(self):
        self.model = None


def _preferred_onnx_providers(available: Iterable[str]) -> List[str]:
    available_set = set(available)
    preferred = [
        'TensorrtExecutionProvider',
        'CUDAExecutionProvider',
        'CANNExecutionProvider',
        'OpenVINOExecutionProvider',
        'CoreMLExecutionProvider',
        'DmlExecutionProvider',
        'CPUExecutionProvider',
    ]
    selected = [provider for provider in preferred if provider in available_set]
    return selected or list(available)


def _ort_has_provider(provider_name: str) -> bool:
    try:
        import onnxruntime as ort
        return provider_name in set(ort.get_available_providers())
    except Exception:
        return False


def create_runner(path: str, runtime: str, metadata: Optional[Dict[str, Any]] = None) -> ModelRunner:
    runtime_name = str(runtime or '').lower()
    metadata = dict(metadata or {})
    _load_runner_plugins()
    with _RUNNER_PLUGIN_LOCK:
        plugin = _RUNNER_PLUGINS.get(runtime_name)
    if plugin is not None:
        return plugin[0](path, metadata)
    if runtime_name == 'tensorrt':
        trt_mode = str(metadata.get('tensorrt_backend') or '').strip().lower()
        is_serialized_engine = str(path or '').lower().endswith(('.engine', '.plan'))
        if (
            is_serialized_engine
            or trt_mode == 'native'
            or (trt_mode != 'onnxruntime' and not _ort_has_provider('TensorrtExecutionProvider'))
        ):
            return NativeTensorRtRunner(path, metadata)
        if 'providers' not in metadata:
            metadata['providers'] = list(ONNX_PROVIDER_BY_RUNTIME['tensorrt'])
        return OnnxRunner(path, metadata)
    if runtime_name == 'onnx':
        runtime_name = 'onnxruntime'
    if runtime_name in ONNX_PROVIDER_BY_RUNTIME:
        if 'providers' not in metadata:
            metadata['providers'] = list(ONNX_PROVIDER_BY_RUNTIME[runtime_name])
        return OnnxRunner(path, metadata)
    if runtime_name in {'rknn', 'rknnlite'}:
        return RknnRunner(path, metadata)
    if runtime_name in {'torch', 'torchscript', 'pytorch'}:
        return TorchScriptRunner(path, metadata)
    raise FaceInferenceError(f'不支持的推理后端: {runtime}')


def _verified_artifact(bundle, artifact, role: str, selected_backend: str):
    path = str(artifact.file_path or '')
    if not path or not os.path.isfile(path):
        raise FaceInferenceError(f'{role} 模型制品文件不存在')
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    expected = str(artifact.artifact_sha256 or '').lower()
    if expected and digest.hexdigest() != expected:
        raise FaceInferenceError(f'{role} 模型制品 SHA-256 校验失败')

    preprocess = dict(bundle.preprocess or {})
    metadata = {}
    common = preprocess.get('common')
    if isinstance(common, dict):
        metadata.update(common)
    role_config = preprocess.get(role)
    if isinstance(role_config, dict):
        metadata.update(role_config)
    # A flat object is also accepted for simple bundles.
    if not any(key in preprocess for key in ('common', 'detection', 'embedding')):
        metadata.update(preprocess)
    metadata.update(dict(artifact.metadata or {}))
    metadata.setdefault('artifact_sha256', digest.hexdigest())
    if 'providers' not in metadata and selected_backend in ONNX_PROVIDER_BY_RUNTIME:
        if selected_backend != 'tensorrt' or _ort_has_provider('TensorrtExecutionProvider'):
            metadata['providers'] = list(ONNX_PROVIDER_BY_RUNTIME[selected_backend])
    return type('VerifiedFaceArtifact', (), {
        'file_path': path,
        'runtime': selected_backend,
        'metadata': metadata,
    })()


@dataclass(frozen=True)
class FaceCandidate:
    box: Tuple[float, float, float, float]
    confidence: float
    landmarks: Tuple[Tuple[float, float], ...]


class FaceDetector:
    def __init__(self, artifact):
        self.metadata = dict(artifact.metadata)
        self.runner = create_runner(artifact.file_path, artifact.runtime, self.metadata)
        self.input_width, self.input_height = _parse_shape(
            self.metadata.get('input_shape'), (320, 320)
        )
        self.input_layout = str(self.metadata.get('input_layout') or 'nchw').lower()
        self.input_dtype = str(self.metadata.get('input_dtype') or 'float32').lower()
        self.color = str(self.metadata.get('color') or 'rgb').lower()
        self.mean = np.asarray(self.metadata.get('mean', [127.5, 127.5, 127.5]), dtype=np.float32)
        self.std = np.asarray(self.metadata.get('std', [128.0, 128.0, 128.0]), dtype=np.float32)

    def _tensor(self, frame_rgb: np.ndarray):
        image, scale, pad_x, pad_y = _letterbox(
            frame_rgb, self.input_width, self.input_height
        )
        if self.color == 'bgr':
            image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
        if self.input_dtype == 'uint8':
            tensor = image.astype(np.uint8)
        else:
            tensor = (image.astype(np.float32) - self.mean) / self.std
        if self.input_layout == 'nchw':
            tensor = np.transpose(tensor, (2, 0, 1))
        return np.expand_dims(np.ascontiguousarray(tensor), 0), scale, pad_x, pad_y

    def detect(self, frame_rgb: np.ndarray, confidence: float = 0.6, nms_iou: float = 0.4):
        tensor, scale, pad_x, pad_y = self._tensor(frame_rgb)
        outputs = self.runner.infer(tensor)
        boxes, scores, landmarks = self._parse_outputs(outputs, confidence=confidence)
        scores = scores.reshape(-1)
        boxes = boxes.reshape(-1, 4)
        landmarks = landmarks.reshape(-1, 5, 2)
        count = min(len(boxes), len(scores), len(landmarks))
        boxes, scores, landmarks = boxes[:count], scores[:count], landmarks[:count]
        selected = np.isfinite(scores) & (scores >= float(confidence))
        boxes, scores, landmarks = boxes[selected], scores[selected], landmarks[selected]
        if not bool(self.metadata.get('coordinates_are_absolute', True)):
            boxes[:, [0, 2]] *= self.input_width
            boxes[:, [1, 3]] *= self.input_height
            landmarks[:, :, 0] *= self.input_width
            landmarks[:, :, 1] *= self.input_height
        boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad_x) / scale
        boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad_y) / scale
        landmarks[:, :, 0] = (landmarks[:, :, 0] - pad_x) / scale
        landmarks[:, :, 1] = (landmarks[:, :, 1] - pad_y) / scale
        height, width = frame_rgb.shape[:2]
        boxes[:, [0, 2]] = np.clip(boxes[:, [0, 2]], 0, width - 1)
        boxes[:, [1, 3]] = np.clip(boxes[:, [1, 3]], 0, height - 1)
        keep = _nms(boxes, scores, float(nms_iou))
        return [
            FaceCandidate(
                box=tuple(float(v) for v in boxes[index]),
                confidence=float(scores[index]),
                landmarks=tuple(tuple(float(v) for v in point) for point in landmarks[index]),
            )
            for index in keep
        ]

    def _parse_outputs(self, outputs: Sequence[np.ndarray], confidence: Optional[float] = None):
        output_format = str(self.metadata.get('output_format') or 'auto').lower()
        arrays = []
        for value in outputs:
            array = np.asarray(value)
            if array.ndim > 0 and array.shape[0] == 1:
                array = array[0]
            arrays.append(array)
        if output_format in {'combined', 'auto'}:
            combined = next(
                (
                    value.reshape(-1, value.shape[-1])
                    for value in arrays
                    if value.ndim >= 1 and value.shape[-1] >= 15
                ),
                None,
            )
            if combined is not None:
                return combined[:, :4], combined[:, 4], combined[:, 5:15]
        if output_format in {'scrfd', 'auto'}:
            try:
                return _decode_scrfd_outputs(
                    arrays, self.input_width, self.input_height, confidence=confidence,
                )
            except FaceInferenceError:
                if output_format == 'scrfd':
                    raise
        indexes = self.metadata.get('output_indexes') or {'boxes': 0, 'scores': 1, 'landmarks': 2}
        try:
            boxes = arrays[int(indexes['boxes'])]
            scores = arrays[int(indexes['scores'])]
            landmarks = arrays[int(indexes['landmarks'])]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise FaceInferenceError('检测模型输出与人脸模型契约不匹配') from exc
        if scores.ndim > 1 and scores.shape[-1] > 1:
            scores = scores[..., -1]
        return boxes, scores, landmarks

    def close(self):
        self.runner.close()


_ARCFACE_REFERENCE = np.asarray([
    [38.2946, 51.6963],
    [73.5318, 51.5014],
    [56.0252, 71.7366],
    [41.5493, 92.3655],
    [70.7299, 92.2041],
], dtype=np.float32)


def align_face(frame_rgb: np.ndarray, landmarks: Sequence[Sequence[float]]) -> np.ndarray:
    source = np.asarray(landmarks, dtype=np.float32).reshape(5, 2)
    transform, _ = cv2.estimateAffinePartial2D(source, _ARCFACE_REFERENCE, method=cv2.LMEDS)
    if transform is None:
        raise FaceInferenceError('人脸五点对齐失败')
    return cv2.warpAffine(frame_rgb, transform, (112, 112), borderValue=0)


def _embedding_batch_policy(metadata: Dict[str, Any]) -> Tuple[Optional[int], bool]:
    """Return (batch limit, requires exact batch shape).

    A missing declaration defaults to one because fixed-batch RKNN and edge
    ONNX artifacts are common. Dynamic batching must be declared explicitly.
    """
    dynamic_tokens = {'dynamic', 'auto', '-1', '0', 'none'}
    for key in ('batch_size', 'input_batch_size'):
        raw = metadata.get(key)
        if raw is None:
            continue
        if str(raw).strip().lower() in dynamic_tokens:
            return None, False
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            return parsed, True

    shape = metadata.get('input_shape')
    first_dimension = None
    if isinstance(shape, str):
        parts = shape.lower().replace(' ', '').split('x')
        if len(parts) >= 4:
            first_dimension = parts[0]
    elif isinstance(shape, (list, tuple)) and len(shape) >= 4:
        first_dimension = shape[0]
    if first_dimension is not None:
        if str(first_dimension).strip().lower() in dynamic_tokens:
            return None, False
        try:
            parsed = int(first_dimension)
        except (TypeError, ValueError):
            parsed = 0
        if parsed > 0:
            return parsed, True

    try:
        maximum = int(metadata.get('max_batch_size') or 0)
    except (TypeError, ValueError):
        maximum = 0
    if maximum > 0:
        return maximum, False
    dynamic_batch = metadata.get('dynamic_batch')
    if dynamic_batch is True or str(dynamic_batch).strip().lower() in {
        'true', '1', 'yes', 'on'
    }:
        return None, False
    return 1, True


class FaceEmbedder:
    def __init__(self, artifact):
        self.metadata = dict(artifact.metadata)
        self.runner = create_runner(artifact.file_path, artifact.runtime, self.metadata)
        self.input_layout = str(self.metadata.get('input_layout') or 'nchw').lower()
        self.input_dtype = str(self.metadata.get('input_dtype') or 'float32').lower()
        self.color = str(self.metadata.get('color') or 'rgb').lower()
        self.mean = np.asarray(self.metadata.get('mean', [127.5, 127.5, 127.5]), dtype=np.float32)
        self.std = np.asarray(self.metadata.get('std', [127.5, 127.5, 127.5]), dtype=np.float32)
        self.batch_size, self.fixed_batch = _embedding_batch_policy(self.metadata)

    def embed_aligned(self, aligned_faces: Sequence[np.ndarray]) -> List[np.ndarray]:
        if not aligned_faces:
            return []
        tensors = []
        for face in aligned_faces:
            image = cv2.resize(face, (112, 112), interpolation=cv2.INTER_LINEAR)
            if self.color == 'bgr':
                image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
            if self.input_dtype == 'uint8':
                tensor = image.astype(np.uint8)
            else:
                tensor = (image.astype(np.float32) - self.mean) / self.std
            if self.input_layout == 'nchw':
                tensor = np.transpose(tensor, (2, 0, 1))
            tensors.append(np.ascontiguousarray(tensor))
        embeddings = []
        batch_limit = self.batch_size or len(tensors)
        for offset in range(0, len(tensors), batch_limit):
            chunk = list(tensors[offset:offset + batch_limit])
            actual_count = len(chunk)
            inference_tensors = list(chunk)
            if self.fixed_batch and self.batch_size and actual_count < self.batch_size:
                inference_tensors.extend(
                    [chunk[-1]] * (self.batch_size - actual_count)
                )
            outputs = self.runner.infer(np.stack(inference_tensors))
            if not outputs:
                raise FaceInferenceError('特征模型没有输出')
            try:
                matrix = np.asarray(outputs[0]).reshape(len(inference_tensors), -1)
            except ValueError as exc:
                raise FaceInferenceError('特征模型输出批大小与输入契约不匹配') from exc
            embeddings.extend(
                _l2_normalize(row) for row in matrix[:actual_count]
            )
        return embeddings

    def close(self):
        self.runner.close()


def assess_face_quality(frame_rgb: np.ndarray, candidate: FaceCandidate, min_face_size: int = 80):
    x1, y1, x2, y2 = [int(round(value)) for value in candidate.box]
    width, height = max(0, x2 - x1), max(0, y2 - y1)
    if min(width, height) < int(min_face_size):
        return {'accepted': False, 'reason': 'face_too_small', 'score': 0.0}
    crop = frame_rgb[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
    if crop.size == 0:
        return {'accepted': False, 'reason': 'invalid_crop', 'score': 0.0}
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    brightness = float(gray.mean())
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    brightness_score = max(0.0, 1.0 - abs(brightness - 127.5) / 127.5)
    blur_score = min(1.0, blur / 100.0)
    score = 0.45 * brightness_score + 0.55 * blur_score
    if brightness < 35 or brightness > 225:
        return {'accepted': False, 'reason': 'exposure', 'score': score, 'brightness': brightness, 'blur': blur}
    if blur < 25:
        return {'accepted': False, 'reason': 'blur', 'score': score, 'brightness': brightness, 'blur': blur}
    return {'accepted': True, 'reason': 'ok', 'score': score, 'brightness': brightness, 'blur': blur}


def runtime_capabilities() -> Dict[str, Any]:
    machine = platform.machine().lower()
    is_rockchip = False
    is_jetson = False
    try:
        with open('/proc/device-tree/compatible', 'rb') as handle:
            compatible = handle.read().replace(b'\x00', b' ').decode('utf-8', errors='ignore').lower()
        is_rockchip = 'rockchip' in compatible
        is_jetson = 'nvidia' in compatible or 'tegra' in compatible
    except OSError:
        compatible = ''
    onnx_providers = []
    try:
        import onnxruntime as ort
        onnx_providers = ort.get_available_providers()
    except Exception:
        pass
    rknn_available = False
    try:
        import rknnlite.api  # noqa: F401
        rknn_available = True
    except Exception:
        pass
    torch_available = False
    torch_cuda = False
    try:
        import torch
        torch_available = True
        torch_cuda = bool(torch.cuda.is_available())
    except Exception:
        pass
    tensorrt_native_available = False
    if torch_cuda:
        try:
            import tensorrt as trt
            tensorrt_native_available = hasattr(trt, 'Builder') and hasattr(trt, 'Runtime')
        except Exception:
            pass
    plugin_runtimes, plugin_errors = supported_face_runtimes()
    capabilities = {
        'machine': machine,
        'system': platform.system(),
        'compatible': compatible,
        'is_rockchip': is_rockchip,
        'is_jetson': is_jetson,
        'onnx_providers': onnx_providers,
        'rknn_available': rknn_available,
        'torch_available': torch_available,
        'torch_cuda_available': torch_cuda,
        'tensorrt_native_available': tensorrt_native_available,
        'supported_runtimes': plugin_runtimes,
        'plugin_errors': plugin_errors,
    }
    available = _host_available_face_backends(capabilities)
    custom_plugins = sorted(rt for rt in available if rt not in _BUILTIN_ARTIFACT_RUNTIMES)
    preferred = next((backend for backend in (
        'rknn' if is_rockchip else None,
        'onnxruntime-cann',
        'tensorrt' if is_jetson else None,
        'tensorrt',
        'onnxruntime-cuda',
        'onnxruntime-openvino',
        'onnxruntime-coreml',
        'onnxruntime-dml',
        *custom_plugins,
        'onnxruntime',
        'torchscript',
        *available,
    ) if backend and backend in available), None)
    capabilities['available_runtimes'] = available
    capabilities['preferred_backend'] = preferred
    return capabilities


def select_bundle_artifacts(
    bundle,
    requested_backend: str = 'auto',
    capabilities: Optional[Dict[str, Any]] = None,
):
    from app.core.face_settings import get_face_recognition_config

    system_config = get_face_recognition_config()
    if (
        system_config.require_commercial_models
        and not bool(getattr(bundle, 'commercial_use_allowed', False))
    ):
        raise FaceInferenceError('当前部署禁止加载未声明可商用的人脸模型包')
    if capabilities is None:
        capabilities = runtime_capabilities()
    requested = str(requested_backend or 'auto').strip().lower()
    if requested == 'auto':
        requested = system_config.inference_backend
    requested = {
        'onnx': 'onnxruntime',
        'rknnlite': 'rknn',
        'torch': 'torchscript',
    }.get(requested, requested)
    artifacts = [item for item in bundle.artifacts if item.enabled]
    available_backends = set(
        capabilities.get('available_runtimes')
        or _host_available_face_backends(capabilities)
    )

    if requested == 'auto':
        custom_plugins = sorted(rt for rt in available_backends if rt not in _BUILTIN_ARTIFACT_RUNTIMES)
        runtime_order = [
            capabilities.get('preferred_backend'),
            'rknn',
            'onnxruntime-cann',
            'tensorrt',
            'onnxruntime-cuda',
            'onnxruntime-openvino',
            'onnxruntime-coreml',
            'onnxruntime-dml',
            *custom_plugins,
            'onnxruntime',
            'torchscript',
            *sorted(available_backends),
        ]
        runtime_order = [
            runtime for runtime in runtime_order
            if runtime and runtime in available_backends
        ]
    else:
        if requested not in available_backends:
            raise FaceInferenceError(f'当前主机未提供人脸推理后端: {requested}')
        runtime_order = [requested]
    runtime_order = list(dict.fromkeys(runtime_order))

    machine = capabilities['machine']
    architecture_aliases = {
        'x86_64': {'x86_64', 'amd64'},
        'amd64': {'x86_64', 'amd64'},
        'aarch64': {'aarch64', 'arm64'},
        'arm64': {'aarch64', 'arm64'},
    }
    valid_architectures = architecture_aliases.get(machine, {machine}) | {'any', 'all', '*'}

    def artifact_score(artifact, runtime_name):
        architecture = str(artifact.architecture or 'any').lower()
        if architecture not in valid_architectures:
            return -1
        device = str(artifact.device or 'any').lower()
        generic = {'any', 'all', '*'}
        builtin_runtimes = _BUILTIN_ARTIFACT_RUNTIMES | {'onnx'}
        if runtime_name not in builtin_runtimes:
            return (
                (4 if architecture not in {'any', 'all', '*'} else 0)
                + (2 if device not in generic else 0)
            )
        if runtime_name == 'rknn':
            wanted = {'rk3588', 'rockchip', 'npu'}
        elif runtime_name == 'onnxruntime-cann':
            wanted = {'npu', 'ascend', 'cann'}
        elif runtime_name == 'onnxruntime-openvino':
            wanted = {'npu', 'openvino', 'intel', 'gpu', 'cpu'}
        elif runtime_name == 'onnxruntime-coreml':
            wanted = {'npu', 'ane', 'coreml', 'apple', 'mps', 'gpu'}
        elif runtime_name == 'onnxruntime-dml':
            wanted = {'dml', 'directml', 'gpu', 'npu'}
        elif capabilities['is_jetson'] and runtime_name in {
            'tensorrt', 'torchscript', 'onnxruntime-cuda'
        }:
            wanted = {'jetson', 'orin', 'orin-nx', 'cuda', 'gpu'}
        elif runtime_name == 'torchscript':
            wanted = (
                {'cuda', 'nvidia', 'gpu'}
                if capabilities.get('torch_cuda_available')
                else {'cpu'}
            )
        elif runtime_name in {'tensorrt', 'onnxruntime-cuda'}:
            wanted = {'cuda', 'nvidia', 'gpu'}
        else:
            wanted = {'cpu'}
        if device not in wanted | generic:
            return -1
        score = (
            (4 if architecture not in {'any', 'all', '*'} else 0)
            + (2 if device not in generic else 0)
        )
        if str(artifact.runtime).lower() == runtime_name:
            score += 8
        return score

    for runtime_name in runtime_order:
        stored_runtimes = (
            (runtime_name, 'onnxruntime')
            if runtime_name in ONNX_PORTABLE_RUNTIMES and runtime_name != 'onnxruntime'
            else (runtime_name,)
        )
        selected = {}
        for role in ('detection', 'embedding'):
            candidates = [
                (artifact_score(item, runtime_name), item)
                for item in artifacts
                if item.role == role and str(item.runtime).lower() in stored_runtimes
            ]
            candidates = [
                item
                for score, item in sorted(
                    candidates, key=lambda pair: pair[0], reverse=True
                )
                if score >= 0
            ]
            if candidates:
                selected[role] = candidates[0]
        if len(selected) == 2:
            return runtime_name, selected, capabilities

    raise FaceInferenceError(
        '模型包缺少当前平台可用的检测/特征制品组合: '
        + ', '.join(runtime_order)
    )


def verify_bundle_artifacts(
    bundle,
    requested_backend: str = 'auto',
    capabilities: Optional[Dict[str, Any]] = None,
):
    """Validate selected artifact availability and integrity without loading models."""
    backend, artifacts, capabilities = select_bundle_artifacts(
        bundle, requested_backend, capabilities
    )
    for role in ('detection', 'embedding'):
        _verified_artifact(bundle, artifacts[role], role, backend)
    return backend, artifacts, capabilities


class FacePipeline:
    def __init__(self, bundle, backend: str = 'auto'):
        started = time.monotonic()
        self.backend, artifacts, self.capabilities = select_bundle_artifacts(bundle, backend)
        detector_artifact = _verified_artifact(
            bundle, artifacts['detection'], 'detection', self.backend
        )
        embedding_artifact = _verified_artifact(
            bundle, artifacts['embedding'], 'embedding', self.backend
        )
        self.detector = FaceDetector(detector_artifact)
        try:
            self.embedder = FaceEmbedder(embedding_artifact)
        except Exception:
            self.detector.close()
            raise
        self.contract_id = bundle.contract_id
        self.artifact_hash = hashlib.sha256(
            json.dumps(
                {role: item.artifact_sha256 for role, item in artifacts.items()},
                sort_keys=True,
            ).encode('utf-8')
        ).hexdigest()
        self.startup_time_ms = (time.monotonic() - started) * 1000.0

    def warmup(self):
        frame = np.zeros((320, 320, 3), dtype=np.uint8)
        self.detector.detect(frame)
        self.embedder.embed_aligned([np.zeros((112, 112, 3), dtype=np.uint8)])

    def close(self):
        self.detector.close()
        self.embedder.close()


class FaceWorkerBackend:
    """Adapter used by the existing bounded shared-inference worker."""

    name = 'face_pipeline'

    def __init__(self, bundle, backend: str = 'auto', config: Optional[Dict[str, Any]] = None):
        self.pipeline = FacePipeline(bundle, backend)
        self.config = dict(config or {})
        self.model = self.pipeline
        self.device = (
            getattr(getattr(self.pipeline.embedder, 'runner', None), 'device', None)
            or getattr(getattr(self.pipeline.detector, 'runner', None), 'device', None)
            or self.pipeline.backend
        )

    def infer(self, frame: np.ndarray):
        started = time.monotonic()
        confidence = float(self.config.get('face_detection_confidence', 0.6))
        nms_iou = float(self.config.get('face_nms_iou', 0.4))
        minimum = int(self.config.get('min_face_size', 80))
        candidates = self.pipeline.detector.detect(frame, confidence, nms_iou)
        details = []
        aligned = []
        aligned_indexes = []
        for candidate in candidates:
            quality = assess_face_quality(frame, candidate, minimum)
            detail = {
                'box': list(candidate.box),
                'confidence': candidate.confidence,
                'landmarks': [list(point) for point in candidate.landmarks],
                'quality': quality,
            }
            details.append(detail)
            if quality.get('accepted'):
                aligned.append(align_face(frame, candidate.landmarks))
                aligned_indexes.append(len(details) - 1)
        embeddings = self.pipeline.embedder.embed_aligned(aligned)
        for index, embedding in zip(aligned_indexes, embeddings):
            details[index]['embedding'] = embedding.tolist()
        detections = [
            {
                'box': item['box'],
                'confidence': item['confidence'],
                'label': 'face',
                'landmarks': item['landmarks'],
                'attributes': {
                    'quality': item['quality'],
                    **({'embedding': item['embedding']} if item.get('embedding') is not None else {}),
                },
            }
            for item in details
        ]
        return detections, details, {
            'backend': self.pipeline.backend,
            'model_contract': self.pipeline.contract_id,
            'artifact_hash': self.pipeline.artifact_hash,
            'face_count': len(detections),
            'qualified_face_count': len(embeddings),
            'inference_time_ms': (time.monotonic() - started) * 1000.0,
        }

    def infer_batch(self, frames: List[np.ndarray], configs: List[Dict[str, Any]]):
        results = []
        for frame, config in zip(frames, configs):
            self.config = dict(config or {})
            results.append(self.infer(frame))
        return results

    def cleanup(self):
        self.pipeline.close()
        self.model = None


class SharedFaceBackend:
    """Client-side proxy; pixels travel through existing POSIX shared memory."""

    name = 'face_pipeline'

    def __init__(self, bundle, backend: str, config: Dict[str, Any]):
        from app.core.shared_inference import (
            SharedInferenceClient,
            build_face_model_spec,
        )

        self.config = dict(config or {})
        self.spec = build_face_model_spec(bundle, backend)
        self.client = SharedInferenceClient(spec=self.spec, config=self.config)
        self.model = self.client

    def infer(self, frame: np.ndarray):
        response = self.client.infer(frame, self.config)
        return (
            response.get('detections') or [],
            response.get('details') or [],
            response.get('metadata') or {},
        )

    def cleanup(self):
        if self.client is not None:
            self.client.close()
            self.client = None
        self.model = None


def create_face_backend(bundle, backend: str = 'auto', config: Optional[Dict[str, Any]] = None):
    shared = os.getenv('SHARED_INFERENCE_ENABLED', 'false').lower() in {
        'true', '1', 'yes', 'on'
    }
    in_worker = os.getenv('SHARED_INFERENCE_WORKER', 'false').lower() in {
        'true', '1', 'yes', 'on'
    }
    if shared and not in_worker:
        selected_backend, _artifacts, _caps = select_bundle_artifacts(bundle, backend)
        if selected_backend == 'rknn':
            from app.core.shared_inference import shared_rknn_client_enabled

            if not shared_rknn_client_enabled():
                return FaceWorkerBackend(bundle, backend, dict(config or {}))
        return SharedFaceBackend(bundle, backend, dict(config or {}))
    return FaceWorkerBackend(bundle, backend, dict(config or {}))
