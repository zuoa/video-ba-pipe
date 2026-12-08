"""
脚本算法插件 - 执行用户自定义Python脚本
"""
import inspect
import traceback
import time
import uuid
import numpy as np

from app import logger
from app.config import VIDEO_FRAME_PIXEL_FORMAT, WORKFLOW_FRAME_LOGS_ENABLED
from app.core.algorithm import BaseAlgorithm
from app.core.cv2_compat import cv2, require_cv2
from app.core.frame_utils import (
    detect_frame_pixel_format,
    frame_to_bgr,
    frame_to_rgb,
    infer_frame_dimensions,
    rgb_to_frame_format,
)
from app.core.script_loader import get_script_loader, ScriptLoadError
from app.core.resource_limiter import get_script_executor
from app.core.hook_manager import get_hook_manager
from app.core.model_resolver import get_model_resolver


class ScriptAlgorithm(BaseAlgorithm):
    """
    脚本算法插件

    通过执行用户自定义的Python脚本来实现检测逻辑
    """

    # 类属性，避免实例化时就需要配置
    name = "script_executor"

    @staticmethod
    def _summarize_models(config) -> str:
        """压缩输出模型配置，避免日志过长。"""
        models = config.get('models')
        if isinstance(models, list):
            summary = []
            for idx, item in enumerate(models):
                if not isinstance(item, dict):
                    summary.append(f"#{idx}:type={type(item).__name__}")
                    continue
                summary.append(
                    f"#{idx}:id={item.get('model_id')},"
                    f"type={item.get('_model_type') or item.get('model_type')},"
                    f"framework={item.get('_model_framework') or item.get('framework')},"
                    f"path={item.get('_model_path') or item.get('path')}"
                )
            return "; ".join(summary) if summary else "[]"

        if isinstance(models, dict):
            summary = []
            for role, item in models.items():
                if isinstance(item, dict):
                    summary.append(
                        f"{role}:name={item.get('name')},"
                        f"type={item.get('model_type')},"
                        f"path={item.get('path')}"
                    )
                else:
                    summary.append(f"{role}:{item}")
            return "; ".join(summary) if summary else "{}"

        model_id = config.get('model_id')
        if model_id is not None:
            return f"model_id={model_id}"
        return "none"

    @staticmethod
    def _metadata_summary(metadata) -> str:
        """压缩 metadata，优先输出与推理诊断相关的信息。"""
        if not isinstance(metadata, dict):
            return str(metadata)

        keys = [
            'error',
            'model_path',
            'model_type',
            'framework',
            'total_detections',
            'detections_before_roi',
            'roi_filtered_count',
            'inference_time_ms',
            'confidence_threshold'
        ]
        parts = []
        for key in keys:
            if key in metadata:
                parts.append(f"{key}={metadata.get(key)}")

        if not parts:
            parts.append(f"keys={sorted(metadata.keys())}")
        return ", ".join(parts)

    def load_model(self):
        """
        加载脚本（不是模型）
        """
        self.script_path = self.config.get('script_path')
        self.entry_function = self.config.get('entry_function', 'process')
        self.timeout = self.config.get('runtime_timeout', 30)
        self.memory_limit = self.config.get('memory_limit_mb', 512)
        self._empty_detection_count = 0
        self._last_empty_detection_log_at = 0.0
        self.script_loader_key = f"{self.config.get('id', 'algo')}:{uuid.uuid4().hex}"

        # 如果没有 script_path，跳过加载（插件管理器扫描时可能没有完整配置）
        if not self.script_path:
            logger.debug(f"[{self.name}] 未指定 script_path，跳过脚本加载")
            return

        logger.info(
            f"[{self.name}] 加载脚本: path={self.script_path}, "
            f"source_id={self.config.get('source_id')}, "
            f"timeout={self.timeout}s, memory_limit={self.memory_limit}MB, "
            f"models={self._summarize_models(self.config)}"
        )

        # 加载脚本模块
        loader = None
        script_loaded = False
        try:
            loader = get_script_loader()
            self.script_module, metadata = loader.load(
                self.script_path,
                isolate_key=self.script_loader_key,
            )
            script_loaded = True
            self.script_metadata = metadata

            logger.info(f"[{self.name}] 脚本加载成功: {metadata.get('name', 'unknown')} v{metadata.get('version', '1.0')}")

            # 解析模型引用（将 name 转换为 path）
            resolver = get_model_resolver()
            resolved_config = resolver.resolve_models(self.config)
            self.resolved_config = resolved_config
            logger.info(
                f"[{self.name}] 模型解析完成: source_id={resolved_config.get('source_id')}, "
                f"models={self._summarize_models(resolved_config)}"
            )

            # 如果脚本有init函数，调用它（传递解析后的config）
            if hasattr(self.script_module, 'init'):
                logger.info(f"[{self.name}] 调用脚本的 init() 函数...")
                self.script_state = self.script_module.init(resolved_config)
                logger.info(
                    f"[{self.name}] 脚本 init() 完成: "
                    f"state_keys={sorted(self.script_state.keys()) if isinstance(self.script_state, dict) else type(self.script_state).__name__}"
                )
            else:
                self.script_state = None

        except ScriptLoadError as e:
            logger.error(f"[{self.name}] 脚本加载失败: {e}")
            raise
        except Exception as e:
            if loader is not None and script_loaded:
                try:
                    loader.unload(
                        self.script_path,
                        isolate_key=self.script_loader_key,
                    )
                except Exception as unload_error:
                    logger.warning(
                        f"[{self.name}] 初始化失败后回收脚本模块失败: {unload_error}",
                        exc_info=True,
                    )
            logger.error(
                f"[{self.name}] 脚本初始化异常: script_path={self.script_path}, "
                f"source_id={self.config.get('source_id')}, "
                f"models={self._summarize_models(self.config)}, error={e}"
            )
            logger.error(traceback.format_exc())
            raise ScriptLoadError(f"脚本初始化异常: {e}") from e

        # 获取处理函数
        if not hasattr(self.script_module, self.entry_function):
            raise ScriptLoadError(f"脚本缺少必需的函数: {self.entry_function}")

        self.process_func = getattr(self.script_module, self.entry_function)
        self._process_param_names = tuple(inspect.signature(self.process_func).parameters.keys())
        self._process_param_set = frozenset(self._process_param_names)

        # 获取执行器
        self.executor = get_script_executor(timeout=self.timeout, memory_limit_mb=self.memory_limit)

        # 获取Hook管理器
        self.hook_manager = get_hook_manager()

        # 算法ID（从config获取，用于Hook）
        self.algorithm_id = self.config.get('id')

    def process(
        self,
        frame: np.ndarray,
        roi_regions: list = None,
        upstream_results: dict = None,
        frame_timestamp=None,
        frame_monotonic=None,
        shared_frame_view=None,
        shm_frame_ref=None,
    ) -> dict:
        """
        处理帧（执行脚本）

        Args:
            frame: 主链路像素格式的视频帧；默认是 NV12，也支持 RGB 直调入口
            roi_regions: ROI热区配置
            upstream_results: 上游节点的执行结果

        Returns:
            检测结果字典
        """
        # 检查脚本是否已加载
        if not hasattr(self, 'process_func') or self.process_func is None:
            logger.error(f"[{self.name}] 脚本未正确加载，请检查 script_path 配置")
            return {'detections': [], 'metadata': {'sample_status': 'failed'}}

        input_pixel_format = detect_frame_pixel_format(
            frame,
            pixel_format=self.config.get('pixel_format', VIDEO_FRAME_PIXEL_FORMAT),
        )
        frame_width, frame_height = infer_frame_dimensions(frame, pixel_format=input_pixel_format)
        frame_for_script = frame
        frame_rgb = None
        frame_bgr = None
        frame_modified_by_hook = False

        def _resolve_frame_rgb():
            nonlocal frame_rgb
            if frame_rgb is not None:
                return frame_rgb
            if shared_frame_view is not None and not frame_modified_by_hook:
                frame_rgb = shared_frame_view.get_rgb()
                return frame_rgb
            frame_rgb = frame_to_rgb(
                frame_for_script,
                pixel_format=input_pixel_format,
                width=frame_width,
                height=frame_height,
            )
            return frame_rgb

        def _resolve_frame_bgr():
            nonlocal frame_bgr
            if frame_bgr is not None:
                return frame_bgr
            if shared_frame_view is not None and not frame_modified_by_hook:
                frame_bgr = shared_frame_view.get_bgr()
                return frame_bgr
            if frame_rgb is not None:
                require_cv2()
                frame_bgr = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2BGR)
                return frame_bgr
            frame_bgr = frame_to_bgr(
                frame_for_script,
                pixel_format=input_pixel_format,
                width=frame_width,
                height=frame_height,
            )
            return frame_bgr

        # 1. 执行pre_detect Hooks（Hook 边界仍使用 RGB，主链路保持 NV12）
        if self.algorithm_id:
            if self.hook_manager.has_hooks_for_algorithm(self.algorithm_id, 'pre_detect'):
                rgb_input = _resolve_frame_rgb()
                modified_frame_rgb, should_skip = self.hook_manager.execute_pre_detect_hooks(
                    self.algorithm_id,
                    rgb_input.copy(),
                    self.config.get('source_id', 0),
                )

                if should_skip:
                    logger.info(f"[{self.name}] pre_detect Hook要求跳过处理")
                    return {'detections': [], 'metadata': {'sample_status': 'skipped'}}

                frame_rgb = modified_frame_rgb
                frame_bgr = None
                frame_modified_by_hook = True
                frame_for_script = rgb_to_frame_format(modified_frame_rgb, input_pixel_format)

        # 2. 执行脚本
        try:
            param_names = getattr(self, '_process_param_names', None)
            param_set = getattr(self, '_process_param_set', None)
            if param_names is None or param_set is None:
                param_names = tuple(inspect.signature(self.process_func).parameters.keys())
                param_set = frozenset(param_names)
                self._process_param_names = param_names
                self._process_param_set = param_set

            all_args = {
                'frame': frame_for_script,
                'config': self.config,
                'roi_regions': roi_regions,
                'state': self.script_state,
                'upstream_results': upstream_results,
                'frame_width': frame_width,
                'frame_height': frame_height,
                'pixel_format': input_pixel_format,
                'frame_timestamp': frame_timestamp,
                'frame_monotonic': frame_monotonic,
            }
            if 'frame_rgb' in param_set:
                all_args['frame_rgb'] = _resolve_frame_rgb()
            if 'frame_bgr' in param_set:
                all_args['frame_bgr'] = _resolve_frame_bgr()
            if 'shm_frame_ref' in param_set:
                all_args['shm_frame_ref'] = None if frame_modified_by_hook else shm_frame_ref
            if 'shared_frame_view' in param_set:
                all_args['shared_frame_view'] = None if frame_modified_by_hook else shared_frame_view
            script_args = {}
            for param_name in param_names:
                if param_name in all_args:
                    script_args[param_name] = all_args[param_name]

            logger.debug(f"[{self.name}] 调用脚本函数参数: {list(script_args.keys())}")

            # 执行（带资源限制）
            result, exec_time_ms, success, error = self.executor.execute(
                self.process_func,
                **script_args
            )

            if not success:
                logger.error(
                    f"[{self.name}] 脚本执行失败: script_path={self.script_path}, "
                    f"source_id={self.config.get('source_id')}, frame_shape={getattr(frame_for_script, 'shape', None)}, "
                    f"roi_count={len(roi_regions or [])}, upstream={list((upstream_results or {}).keys())}, "
                    f"models={self._summarize_models(getattr(self, 'resolved_config', self.config))}, error={error}"
                )
                return {'detections': [], 'metadata': {'sample_status': 'failed'}}

            logger.debug(f"[{self.name}] 脚本执行成功，耗时 {exec_time_ms:.2f}ms")

            # 3. 验证返回结果格式
            if not isinstance(result, dict):
                logger.warning(
                    f"[{self.name}] 脚本返回格式错误，应为dict: "
                    f"script_path={self.script_path}, source_id={self.config.get('source_id')}, "
                    f"result_type={type(result).__name__}, result={repr(result)[:400]}"
                )
                return {'detections': [], 'metadata': {'sample_status': 'failed'}}

            if 'detections' not in result:
                logger.warning(
                    f"[{self.name}] 脚本返回结果缺少 'detections' 字段: "
                    f"script_path={self.script_path}, source_id={self.config.get('source_id')}, "
                    f"keys={sorted(result.keys())}"
                )
                return {'detections': [], 'metadata': {'sample_status': 'failed'}}

            detections = result.get('detections', [])
            metadata = result.get('metadata', {})
            if isinstance(metadata, dict) and metadata.get('rknn_scheduled') and metadata.get('overloaded'):
                return result

            # 4. 执行post_detect Hooks（无 hook 时不触发整帧转 RGB）
            if self.algorithm_id and self.hook_manager.has_hooks_for_algorithm(self.algorithm_id, 'post_detect'):
                hook_rgb = _resolve_frame_rgb()
                filtered_detections, should_skip = self.hook_manager.execute_post_detect_hooks(
                    self.algorithm_id, detections, hook_rgb, self.config.get('source_id', 0)
                )

                if should_skip:
                    logger.info(f"[{self.name}] post_detect Hook要求跳过结果")
                    return {'detections': [], 'metadata': {'sample_status': 'skipped'}}

                detections = filtered_detections

            if detections:
                if WORKFLOW_FRAME_LOGS_ENABLED:
                    logger.info(
                        f"[{self.name}] 推理完成: detections={len(detections)}, "
                        f"exec_time_ms={exec_time_ms:.2f}, "
                        f"script_path={self.script_path}, "
                        f"source_id={self.config.get('source_id')}, "
                        f"metadata={self._metadata_summary(metadata)}"
                    )
            else:
                self._empty_detection_count += 1
                now = time.time()
                should_log_empty = (
                    self._empty_detection_count <= 3 or
                    now - self._last_empty_detection_log_at >= 30
                )
                if should_log_empty:
                    self._last_empty_detection_log_at = now
                    logger.warning(
                        f"[{self.name}] 推理完成但未检测到目标: empty_count={self._empty_detection_count}, "
                        f"script_path={self.script_path}, source_id={self.config.get('source_id')}, "
                        f"frame_shape={getattr(frame_for_script, 'shape', None)}, roi_count={len(roi_regions or [])}, "
                        f"models={self._summarize_models(getattr(self, 'resolved_config', self.config))}, "
                        f"metadata={self._metadata_summary(metadata)}"
                    )

            # 5. 返回结果
            return {
                'detections': detections,
                'metadata': metadata,
                'exec_time_ms': exec_time_ms
            }

        except Exception as e:
            logger.error(
                f"[{self.name}] 处理过程异常: script_path={self.script_path}, "
                f"source_id={self.config.get('source_id')}, frame_shape={getattr(frame_for_script, 'shape', None)}, "
                f"roi_count={len(roi_regions or [])}, upstream={list((upstream_results or {}).keys())}, "
                f"models={self._summarize_models(getattr(self, 'resolved_config', self.config))}, error={e}"
            )
            logger.error(traceback.format_exc())
            return {'detections': [], 'metadata': {'sample_status': 'failed'}}

    def cleanup(self):
        """清理资源"""
        if hasattr(self, 'script_module') and hasattr(self.script_module, 'cleanup'):
            try:
                self.script_module.cleanup(self.script_state)
                logger.info(f"[{self.name}] 脚本cleanup函数已调用")
            except Exception as e:
                logger.error(f"[{self.name}] 脚本cleanup失败: {e}")

        # 卸载脚本
        if hasattr(self, 'script_path'):
            loader = get_script_loader()
            loader.unload(self.script_path, isolate_key=getattr(self, 'script_loader_key', None))
