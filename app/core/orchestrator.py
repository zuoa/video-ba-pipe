import random
import re
import signal
import logging
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
import traceback
from collections import deque
from typing import Callable, Optional
from urllib.parse import urlsplit

from app import logger
from app.config import (
    APP_DIR,
    ANALYSIS_BUFFER_SECONDS,
    DECODE_KEYFRAMES_ONLY,
    VIDEO_DECODER_TYPE,
    VIDEO_FRAME_PIXEL_FORMAT,
    FFMPEG_SW_DECODER_THREADS,
    DECODER_OUTPUT_QUEUE_SIZE,
    RECORDING_BUFFER_DURATION,
    RECORDING_COMPRESSED_MAX_BYTES,
    RECORDING_FPS,
    RECORDING_JPEG_QUALITY,
    NO_FRAME_WARNING_THRESHOLD,
    NO_FRAME_CRITICAL_THRESHOLD,
    HIGH_ERROR_COUNT_THRESHOLD,
    HEALTH_MONITOR_ENABLED,
    SOURCE_ROTATION_CONFIG_REFRESH_SECONDS,
    SOURCE_ROTATION_DRAIN_GRACE_SECONDS,
    SOURCE_ROTATION_STARTUP_TIMEOUT_SECONDS,
    HW_DECODE_BUDGET_ENABLED,
    HW_DECODE_CMA_PER_INSTANCE_MB,
    HW_DECODE_CMA_RESERVE_MB,
    HW_DECODE_MIN_SLOTS,
    HW_DECODE_MAX_SLOTS,
    HW_DECODE_NV_GPU_INDEX,
    HW_DECODE_NV_INITIAL_SLOTS,
    HW_DECODE_NV_UTIL_THRESHOLD,
    HW_DECODE_NV_VRAM_PER_INSTANCE_MB,
    HW_DECODE_NV_VRAM_RESERVE_MB,
    HW_DECODE_SW_FALLBACK_ENABLED,
    HW_DECODE_SW_FALLBACK_MAX,
    HW_DECODE_UPGRADE_INTERVAL_SECONDS,
    SOURCE_RESTART_BACKOFF_MAX_SECONDS,
    SOURCE_MAX_CONCURRENT_STARTS,
    SHARED_INFERENCE_SOCKET_PATH,
)
from app.core.compressed_ringbuffer import CompressedVideoRingBuffer
from app.core.decoder.async_dec import SOFTWARE_DECODE_FALLBACK_EXIT_CODE
from app.core.database_models import (
    db,
    AlertReview,
    VideoSource,
    Workflow,
    Algorithm,
    MLModel,
    SourceHealthLog,
)
from app.core.hw_decode_budget import (
    HW_DECODER_TYPES,
    SW_FALLBACK_DECODER_TYPE,
    HwDecodeBudget,
    build_capacity_probe,
)
from app.core.inference_budget import (
    InferenceAdmissionController,
    OomCircuitBreaker,
    read_cgroup_oom_kill_count,
    read_process_memory_metrics,
)
from app.core.inference_resource_config import (
    INFERENCE_RESOURCE_CONFIG_REFRESH_SECONDS,
    InferenceResourceConfig,
    collect_portable_memory_status,
    detect_inference_capabilities,
    effective_inference_resource_config,
    load_inference_resource_config,
    publish_inference_resource_status,
)
from app.core.shared_inference import (
    SharedInferenceServiceController,
    request_service_stats,
)
from app.core.algorithm_test_service import AlgorithmTestServiceController
from app.core.people_flow_dedup import PeopleFlowDedupWorker
from app.core.license_service import runtime_entitlements
from app.core.ringbuffer import VideoRingBuffer
from app.core.recording_storage_config import (
    get_recording_storage_config,
)
from app.core.video_decode_config import (
    VIDEO_ANALYSIS_SAMPLE_SECONDS,
    VIDEO_ANALYSIS_STATUS_PREFIX,
    VIDEO_DECODE_CONFIG_REFRESH_SECONDS,
    VideoDecodeConfig,
    get_video_decode_config,
)
from app.core.workflow_runtime import (
    build_workflow_signature,
    extract_algorithm_ids,
    extract_source_id_from_workflow_data,
    get_node_type,
)
from app.core.source_rotation import (
    RoundRobinBatchSelector,
    get_source_rotation_config,
    normalize_source_rotation_config,
)
from app.core.source_start_request import (
    finish_source_start,
    pending_source_starts,
)
from app.core.source_stream_switch import (
    clear_deferred_stream_switch,
    get_matching_deferred_stream_switch,
)
from app.core.mediamtx_client import mediamtx_client
from app.core.video_probe import (
    VideoCodecProbeError,
    normalize_video_codec,
    probe_video_codec,
)
from app.core.video_source_types import (
    canonicalize_v4l2_device_path,
    get_effective_source_type,
    is_v4l2_source,
)


# 解码器失败分类模式表（匹配前统一转小写）
_DECODER_RESOURCE_PATTERNS = (
    'host1x channel open failed',
    'failed to get nvdec channel handle',
    'nvmmlite',
    'nvmedia:',
    'not enough memory or failing driver',
    'failed to allocate',
    'out of memory',
)
_DECODER_STREAM_PATTERNS = (
    '404 not found',
    'connection refused',
    'connection timed out',
    'server returned',
    'end of stream',
    '401 unauthorized',
    '403 forbidden',
    'no such file or directory',
    'input/output error',
)
# 崩溃类退出码：SIGILL/SIGABRT/SIGSEGV
_CRASH_EXIT_CODES = (-4, -6, -11)
# 存活超过该时长后的退出视为一次全新失败（退避计数清零）
_STABLE_UPTIME_RESET_SECONDS = 300.0
decoder_failure_logger = logging.getLogger('decoder_failure')


def classify_decoder_failure(exit_code, stderr_tail, uptime_seconds: float) -> str:
    """按退出码 + stderr 尾部 + 存活时长对解码器失败分类。

    返回: resource(硬解资源耗尽) / stream(上游流问题) / crash(原生崩溃) / clean(其余)
    """
    tail = '\n'.join(stderr_tail or ()).lower()
    if any(pattern in tail for pattern in _DECODER_RESOURCE_PATTERNS):
        return 'resource'
    if exit_code in _CRASH_EXIT_CODES:
        return 'crash'
    if any(pattern in tail for pattern in _DECODER_STREAM_PATTERNS):
        return 'stream'
    # 启动后很快干净退出：典型为上游流不存在/立即 EOF（如 RTSP 404）
    if exit_code == 0 and uptime_seconds < 60:
        return 'stream'
    return 'clean'


class OutputReader(threading.Thread):
    """持续读取子进程输出的线程"""
    def __init__(
        self,
        process,
        log_label,
        stream_type='stdout',
        on_line: Optional[Callable[[str], Optional[bool]]] = None,
        target_logger=None,
    ):
        super().__init__(daemon=True)
        self.process = process
        self.log_label = log_label
        self.stream_type = stream_type
        self.stream = getattr(process, stream_type)
        self.running = True
        self.on_line = on_line
        self.target_logger = target_logger or logger

    def run(self):
        """持续读取并输出日志"""
        try:
            for line in iter(self.stream.readline, ''):
                if not self.running:
                    break
                if line:
                    log_msg = line.rstrip('\n\r')
                    if self.on_line is not None:
                        try:
                            if self.on_line(log_msg):
                                continue
                        except Exception as exc:
                            logger.warning(f"[{self.log_label}] 处理子进程状态消息失败: {exc}")
                    if self.stream_type == 'stderr':
                        self.target_logger.error(f"[{self.log_label}] {log_msg}")
                    else:
                        self.target_logger.info(f"[{self.log_label}] {log_msg}")
        except Exception as e:
            if self.running:
                logger.warning(f"[{self.log_label}] 读取{self.stream_type}时出错: {e}")

    def stop(self):
        """停止读取线程"""
        self.running = False


class Orchestrator:
    def __init__(self):
        self.running_processes = {}
        self.workflow_hosts = {}
        self.buffers = {}
        self.recording_buffers = {}
        self.source_start_times = {}  # 记录视频源启动时间
        self.last_health_log_times = {}  # 记录上次健康日志时间
        self.workflow_host_signatures = {}
        self.draining_sources = {}
        self.rotation_selector = RoundRobinBatchSelector()
        self.rotation_config = normalize_source_rotation_config(
            get_source_rotation_config()
        )
        self.rotation_batch_ids = []
        self.rotation_phase = 'IDLE'
        self.rotation_batch_launch_at = None
        self.rotation_dwell_started_at = None
        self.rotation_source_launch_at = {}
        self.rotation_source_ready_at = {}
        self.rotation_startup_samples = deque(maxlen=256)
        self.rotation_drain_samples = deque(maxlen=256)
        self.rotation_licensed_source_ids = None
        self.last_rotation_config_refresh_at = 0.0
        self._rotation_was_enabled = self.rotation_config.enabled
        self.desired_source_ids = set()
        self.recording_config = get_recording_storage_config()
        self.last_recording_config_refresh_at = 0.0
        self.video_decode_config = get_video_decode_config()
        self.decode_keyframes_only = self.video_decode_config.decode_keyframes_only
        self.last_video_decode_config_refresh_at = 0.0
        self._analysis_rate_restarting_source = None
        # MediaMTX 路径周期同步节流时间戳
        self._last_mediamtx_sync_at = 0.0

        # 重启退避状态: source_id -> {'failures', 'fail_class', 'next_retry_at'}
        self.source_backoff = {}
        # 解码器 stderr 尾部缓冲: source_id -> deque（用于失败分类）
        self.source_stderr_tail = {}
        # 每个源实际使用的解码模式: 'hw' / 'sw' / 'native'
        self.source_decoder_mode = {}
        # 关键帧软解无输出的源: source_id -> 触发降级时的策略快照。
        # 源策略或解码器类型变化后必须重新试探，不能让旧降级状态覆盖新配置。
        self.software_full_frame_sources = {}
        # 被僵尸回收器代为 waitpid 的进程退出码: pid -> exit_code
        self.externally_reaped = {}
        self.last_upgrade_check_at = 0.0
        self.last_zombie_reap_at = 0.0
        self.last_inference_telemetry_at = 0.0
        self.last_inference_config_refresh_at = 0.0
        self.last_inference_status_publish_at = 0.0
        self.inference_reconcile_error = None
        self.workflow_start_block_log_times = {}
        self.oom_kill_count = read_cgroup_oom_kill_count()
        self.inference_capabilities = detect_inference_capabilities()
        (
            self.inference_config,
            self.inference_config_source,
            _inference_database_available,
        ) = load_inference_resource_config(initialize=True)
        self.effective_inference_config = effective_inference_resource_config(
            self.inference_config,
            self.inference_capabilities,
        )
        logger.info(
            "推理资源配置初始化: source=%s, shared=%s->%s, "
            "rknn_shared=%s->%s(cores=%s), "
            "gpu_scheduling=%s->%s, visible_nvidia_gpus=%s",
            self.inference_config_source,
            self.inference_config.shared_inference_enabled,
            self.effective_inference_config.shared_inference_enabled,
            self.inference_config.rknn_shared_enabled,
            self.effective_inference_config.rknn_shared_enabled,
            self.effective_inference_config.rknn_parallel_cores,
            self.inference_config.gpu_scheduling_enabled,
            self.effective_inference_config.gpu_scheduling_enabled,
            self.inference_capabilities.get("nvidia_gpu_count", 0),
        )
        self.oom_circuit = OomCircuitBreaker(
            enabled=self.effective_inference_config.oom_circuit_breaker_enabled,
            failure_threshold=self.effective_inference_config.oom_failure_threshold,
            open_seconds=self.effective_inference_config.oom_circuit_open_seconds,
            stable_reset_seconds=(
                self.effective_inference_config.oom_stable_reset_seconds
            ),
            backoff_cap_seconds=(
                self.effective_inference_config.oom_restart_backoff_max_seconds
            ),
        )
        self.inference_admission = InferenceAdmissionController(
            enabled=self.effective_inference_config.inference_admission_enabled,
            reserve_mb=self.effective_inference_config.system_reserve_mb,
            reserve_percent=self.effective_inference_config.system_reserve_percent,
            default_new_model_mb=(
                self.effective_inference_config.new_model_default_mb
            ),
            margin_percent=(
                self.effective_inference_config.model_memory_margin_percent
            ),
        )
        self.shared_inference_service = (
            self._build_shared_inference_controller(
                self.effective_inference_config
            )
            if self.effective_inference_config.shared_inference_enabled
            else None
        )
        self.algorithm_test_service = AlgorithmTestServiceController(
            environment=self._source_host_inference_environment()
        )
        self.people_flow_dedup_worker = PeopleFlowDedupWorker(
            shared_inference_enabled=self.effective_inference_config.shared_inference_enabled,
            rknn_shared_enabled=self.effective_inference_config.rknn_shared_enabled,
        )
        self.last_algorithm_test_service_check_at = 0.0
        # 硬解资源准入控制器（仅在使用硬解解码器时生效）；
        # 容量依据按解码器类型选择探针:NVDEC → NVML 利用率+型号查表,其余 → CMA
        self.hw_budget = HwDecodeBudget(
            enabled=HW_DECODE_BUDGET_ENABLED and VIDEO_DECODER_TYPE in HW_DECODER_TYPES,
            probe=build_capacity_probe(
                VIDEO_DECODER_TYPE,
                nv_gpu_index=HW_DECODE_NV_GPU_INDEX,
                nv_util_threshold=HW_DECODE_NV_UTIL_THRESHOLD,
                nv_vram_per_instance_mb=HW_DECODE_NV_VRAM_PER_INSTANCE_MB,
                nv_vram_reserve_mb=HW_DECODE_NV_VRAM_RESERVE_MB,
                nv_initial_slots=HW_DECODE_NV_INITIAL_SLOTS,
                cma_per_instance_mb=HW_DECODE_CMA_PER_INSTANCE_MB,
                cma_reserve_mb=HW_DECODE_CMA_RESERVE_MB,
            ),
            min_slots=HW_DECODE_MIN_SLOTS,
            max_slots=HW_DECODE_MAX_SLOTS,
            sw_fallback_enabled=HW_DECODE_SW_FALLBACK_ENABLED,
            sw_fallback_max=HW_DECODE_SW_FALLBACK_MAX,
        )

        db.connect(reuse_if_open=True)
        VideoSource.update(status='STOPPED', decoder_pid=None).execute()

        if self.shared_inference_service is not None:
            if self.shared_inference_service.start():
                logger.info("共享推理服务已启动")
            else:
                self.inference_reconcile_error = "shared_inference_start_failed"
                logger.error("共享推理服务启动失败；需要共享模型的工作流将保持等待")

        if self.algorithm_test_service.start():
            logger.info("Worker 算法测试服务已启动")
        else:
            logger.error("Worker 算法测试服务启动失败；页面测试请求将返回 503")

        # 健康监控配置
        self.health_check_enabled = HEALTH_MONITOR_ENABLED
        self.start_grace_period = 60  # 启动后60秒内不进行健康检查
        self.health_log_interval = 30  # 健康日志记录间隔（秒），避免日志泛滥

    @staticmethod
    def _build_shared_inference_controller(
        config: InferenceResourceConfig,
    ) -> SharedInferenceServiceController:
        return SharedInferenceServiceController(
            socket_path=SHARED_INFERENCE_SOCKET_PATH,
            queue_size=config.queue_size,
            batch_max_size=config.batch_max_size,
            batch_wait_ms=config.batch_wait_ms,
            request_timeout_seconds=config.request_timeout_seconds,
            idle_seconds=config.model_idle_seconds,
            rknn_shared_enabled=config.rknn_shared_enabled,
            rknn_parallel_cores=config.rknn_parallel_cores,
            gpu_scheduling_enabled=config.gpu_scheduling_enabled,
            gpu_allowed_devices=config.gpu_allowed_devices,
            gpu_memory_reserve_mb=config.gpu_memory_reserve_mb,
            gpu_new_model_default_mb=config.gpu_new_model_default_mb,
            gpu_model_memory_margin_percent=(
                config.gpu_model_memory_margin_percent
            ),
            gpu_oom_cooldown_seconds=config.gpu_oom_cooldown_seconds,
            gpu_nvml_stale_seconds=config.gpu_nvml_stale_seconds,
            gpu_failure_mode=config.gpu_failure_mode,
            oom_circuit_enabled=config.oom_circuit_breaker_enabled,
            oom_failure_threshold=config.oom_failure_threshold,
            oom_open_seconds=config.oom_circuit_open_seconds,
            oom_stable_reset_seconds=config.oom_stable_reset_seconds,
            oom_backoff_cap_seconds=config.oom_restart_backoff_max_seconds,
        )

    def _apply_inference_policy_values(
        self, config: InferenceResourceConfig
    ) -> None:
        self.oom_circuit.enabled = config.oom_circuit_breaker_enabled
        self.oom_circuit.failure_threshold = config.oom_failure_threshold
        self.oom_circuit.open_seconds = float(config.oom_circuit_open_seconds)
        self.oom_circuit.stable_reset_seconds = float(
            config.oom_stable_reset_seconds
        )
        self.oom_circuit.backoff_cap_seconds = float(
            config.oom_restart_backoff_max_seconds
        )

        self.inference_admission.enabled = config.inference_admission_enabled
        self.inference_admission.reserve_mb = float(config.system_reserve_mb)
        self.inference_admission.reserve_percent = float(
            config.system_reserve_percent
        )
        self.inference_admission.default_new_model_mb = float(
            config.new_model_default_mb
        )
        self.inference_admission.margin_percent = float(
            config.model_memory_margin_percent
        )

    def _rebuild_shared_inference_runtime(
        self, config: InferenceResourceConfig
    ) -> None:
        # Source hosts hold long-lived clients and import their backend mode at
        # process start. Stop them before replacing the router; decoders keep
        # running and the normal workflow loop recreates hosts with the new env.
        source_ids = list(self.workflow_hosts.keys())
        if source_ids:
            logger.warning(
                "推理服务配置变化，安全重建 %s 个 source host", len(source_ids)
            )
        for source_id in source_ids:
            self._stop_source_host(source_id)

        if self.shared_inference_service is not None:
            self.shared_inference_service.stop()
            self.shared_inference_service = None

        if not config.shared_inference_enabled:
            self.inference_reconcile_error = None
            logger.info("共享推理服务已按系统设置关闭")
            dedup_worker = getattr(self, "people_flow_dedup_worker", None)
            if dedup_worker is not None:
                dedup_worker.notify_inference_runtime_changed(config)
            self._restart_algorithm_test_service(config)
            return

        controller = self._build_shared_inference_controller(config)
        self.shared_inference_service = controller
        if controller.start():
            self.inference_reconcile_error = None
            logger.info("共享推理服务已按系统设置重建")
        else:
            self.inference_reconcile_error = "shared_inference_start_failed"
            logger.error("共享推理服务重建失败；工作流将等待服务恢复")
        dedup_worker = getattr(self, "people_flow_dedup_worker", None)
        if dedup_worker is not None:
            dedup_worker.notify_inference_runtime_changed(config)
        self._restart_algorithm_test_service(config)

    def _restart_algorithm_test_service(self, config: InferenceResourceConfig) -> None:
        if self.algorithm_test_service.replace_environment(
            self._source_host_inference_environment(config)
        ):
            logger.info("Worker 算法测试服务已同步推理配置")
        else:
            logger.error("Worker 算法测试服务同步推理配置失败")

    def _refresh_inference_resource_config(self, now: float) -> None:
        if (
            now - self.last_inference_config_refresh_at
            < INFERENCE_RESOURCE_CONFIG_REFRESH_SECONDS
        ):
            return
        self.last_inference_config_refresh_at = now
        configured, source, _database_available = load_inference_resource_config(
            initialize=True
        )
        capabilities = detect_inference_capabilities()
        effective = effective_inference_resource_config(configured, capabilities)
        previous_configured = self.inference_config
        previous_effective = self.effective_inference_config
        self.inference_config = configured
        self.inference_config_source = source
        self.inference_capabilities = capabilities
        self.effective_inference_config = effective

        if (
            configured == previous_configured
            and effective == previous_effective
            and self.inference_reconcile_error
            != "shared_oom_policy_update_failed"
        ):
            return

        self._apply_inference_policy_values(effective)
        logger.info(
            "推理资源配置已更新: source=%s revision=%s effective=%s",
            source,
            configured.revision,
            effective.to_dict(),
        )
        if effective.service_fingerprint != previous_effective.service_fingerprint:
            self._rebuild_shared_inference_runtime(effective)
        elif self.shared_inference_service is not None and (
            effective.oom_fingerprint != previous_effective.oom_fingerprint
            or self.inference_reconcile_error == "shared_oom_policy_update_failed"
        ):
            if self.shared_inference_service.update_oom_policy(
                enabled=effective.oom_circuit_breaker_enabled,
                failure_threshold=effective.oom_failure_threshold,
                open_seconds=effective.oom_circuit_open_seconds,
                stable_reset_seconds=effective.oom_stable_reset_seconds,
                backoff_cap_seconds=(
                    effective.oom_restart_backoff_max_seconds
                ),
            ):
                self.inference_reconcile_error = None
            else:
                self.inference_reconcile_error = "shared_oom_policy_update_failed"
                logger.error("共享模型 OOM 策略热更新失败")
        elif self.inference_reconcile_error == "shared_oom_policy_update_failed":
            self.inference_reconcile_error = None

    def _source_host_inference_environment(
        self, config: InferenceResourceConfig | None = None
    ) -> dict:
        from app.core.runtime_threads import apply_worker_thread_defaults

        config = config or self.effective_inference_config
        environment = os.environ.copy()
        apply_worker_thread_defaults(environment)
        environment.update({
            "SHARED_INFERENCE_ENABLED": (
                "true" if config.shared_inference_enabled else "false"
            ),
            "SHARED_RKNN_ENABLED": (
                "true" if config.rknn_shared_enabled else "false"
            ),
            "SHARED_RKNN_PARALLEL_CORES": str(config.rknn_parallel_cores),
            "SHARED_INFERENCE_SOCKET_PATH": SHARED_INFERENCE_SOCKET_PATH,
            "SHARED_INFERENCE_REQUEST_TIMEOUT_SECONDS": str(
                config.request_timeout_seconds
            ),
        })
        return environment

    @staticmethod
    def _sample_percentile(samples, percentile: float) -> float:
        values = sorted(float(value) for value in samples)
        if not values:
            return 0.0
        index = max(
            0,
            min(
                len(values) - 1,
                int(len(values) * percentile + 0.999999) - 1,
            ),
        )
        return round(values[index], 1)

    def _rotation_runtime_status(self) -> dict:
        candidate_ids = (
            self._rotation_candidate_ids()
            if self.rotation_config.enabled
            else []
        )
        selected_ids = set(self.rotation_batch_ids)
        ready_ids = set(self.rotation_source_ready_at) & selected_ids
        decoder_ids = set(self.running_processes)
        queued_ids = selected_ids - decoder_ids
        starting_ids = (selected_ids & decoder_ids) - ready_ids
        decoder_modes = {'hw': 0, 'sw': 0, 'native': 0}
        for source_id in decoder_ids:
            mode = self.source_decoder_mode.get(source_id, 'native')
            decoder_modes[mode] = decoder_modes.get(mode, 0) + 1
        decoder_limit = self._rotation_effective_decoder_limit()
        effective_concurrency = min(
            decoder_limit,
            len(candidate_ids),
        ) if self.rotation_config.enabled else len(decoder_ids)
        return {
            'enabled': self.rotation_config.enabled,
            'phase': self.rotation_phase,
            'licensed_candidates': len(candidate_ids),
            'queued': len(queued_ids),
            'starting': len(starting_ids),
            'running': len(ready_ids),
            'draining': len(self.draining_sources),
            'active_decoders': len(decoder_ids),
            'effective_concurrency': effective_concurrency,
            'strict_decoder_limit': (
                decoder_limit
                if self.rotation_config.enabled
                else None
            ),
            'capacity_waiting': (
                len(queued_ids)
                if self.rotation_config.enabled
                and len(decoder_ids) >= decoder_limit
                else 0
            ),
            'decoder_modes': decoder_modes,
            'startup_p50_seconds': self._sample_percentile(
                self.rotation_startup_samples, 0.5
            ),
            'startup_p95_seconds': self._sample_percentile(
                self.rotation_startup_samples, 0.95
            ),
            'drain_p95_seconds': self._sample_percentile(
                self.rotation_drain_samples, 0.95
            ),
        }

    def _publish_inference_resource_status(self, now: float) -> None:
        if now - self.last_inference_status_publish_at < 5.0:
            return
        self.last_inference_status_publish_at = now
        service_running = bool(
            self.shared_inference_service is not None
            and self.shared_inference_service.is_running
        )
        stats = (
            self._collect_inference_service_stats()
            if service_running
            else {"ok": False, "models": [], "model_count": 0}
        )
        models = [
            {
                "model_id": item.get("model_id"),
                "pid": item.get("pid"),
                "alive": item.get("alive"),
                "ready": item.get("ready"),
                "device": item.get("device"),
                "gpu_index": item.get("gpu_index"),
                "gpu_uuid": item.get("gpu_uuid"),
                "gpu_name": item.get("gpu_name"),
                "reserved_gpu_mb": item.get("reserved_gpu_mb"),
                "actual_gpu_mb": item.get("actual_gpu_mb"),
                "gpu_retry_count": item.get("gpu_retry_count"),
                "startup_time_ms": item.get("startup_time_ms"),
                "pss_mb": item.get("pss_mb"),
                "rss_mb": item.get("rss_mb"),
                "references": item.get("references"),
                "queue_depth": item.get("queue_depth"),
                "oom_failures": item.get("oom_failures"),
            }
            for item in stats.get("models", [])
        ]
        status = {
            "platform": self.inference_capabilities.get("platform"),
            "capabilities": self.inference_capabilities,
            "config_source": self.inference_config_source,
            "applied_config_revision": self.inference_config.revision,
            "effective_config": self.effective_inference_config.to_dict(),
            "service_running": service_running,
            "service_pid": (
                self.shared_inference_service.process.pid
                if service_running and self.shared_inference_service.process
                else None
            ),
            "model_count": len(models),
            "models": models,
            "rknn_scheduler": stats.get("rknn_scheduler") or {},
            "gpu_scheduler": stats.get("gpu_scheduler") or {},
            "gpus": stats.get("gpus") or [],
            "source_host_count": len(self.workflow_hosts),
            "video_analysis": [
                sample
                for host in self.workflow_hosts.values()
                if (sample := host.get("video_analysis"))
                and now - sample["sampled_at"] <= 3 * VIDEO_ANALYSIS_SAMPLE_SECONDS
            ],
            "source_rotation": self._rotation_runtime_status(),
            "memory": collect_portable_memory_status(),
            "reconcile_error": self.inference_reconcile_error,
        }
        try:
            publish_inference_resource_status(status)
        except Exception as exc:
            logger.warning(f"发布推理资源运行状态失败: {exc}")

    def _stop_process(self, process_info: dict, wait_timeout: float = 3.0):
        if not process_info:
            return

        process = process_info.get('process')
        stdout_reader = process_info.get('stdout_reader')
        stderr_reader = process_info.get('stderr_reader')

        if stdout_reader:
            stdout_reader.stop()
        if stderr_reader:
            stderr_reader.stop()

        if process is None:
            return

        # 已被僵尸回收器 waitpid 过的进程不能再 wait，只需关闭管道
        already_reaped = process.pid in self.externally_reaped

        if not already_reaped and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=wait_timeout)
            except subprocess.TimeoutExpired:
                logger.warning(
                    f"子进程 PID {process.pid} 未在 {wait_timeout}s 内退出，执行 kill"
                )
                process.kill()
                process.wait(timeout=1)

        try:
            process.communicate(timeout=1)
        except Exception:
            pass

        if stdout_reader:
            stdout_reader.join(timeout=1)
        if stderr_reader:
            stderr_reader.join(timeout=1)

    def _get_process_exit_code(self, process):
        """获取子进程退出码；优先使用僵尸回收器已记录的真实退出码。"""
        if process is None:
            return None
        if process.pid in self.externally_reaped:
            return self.externally_reaped[process.pid]
        return process.poll()

    def _reap_zombie_children(self):
        """回收已成为僵尸的子进程（Linux /proc 实现，其他平台 no-op）。

        被跟踪的 Popen 子进程若先被本回收器 waitpid，真实退出码存入
        self.externally_reaped，退出检测走 _get_process_exit_code。
        """
        if os.name != 'posix' or not os.path.isdir('/proc'):
            return
        my_pid = os.getpid()
        tracked_pids = {
            info['process'].pid
            for info in list(self.running_processes.values()) + list(self.workflow_hosts.values())
            if info.get('process') is not None
        }
        try:
            entries = os.listdir('/proc')
        except OSError:
            return
        for entry in entries:
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                with open(f'/proc/{pid}/stat', 'rb') as f:
                    data = f.read()
                rparen = data.rfind(b')')
                fields = data[rparen + 2:].split()
                state = fields[0]
                ppid = int(fields[1])
            except (OSError, ValueError, IndexError):
                continue
            if state != b'Z' or ppid != my_pid:
                continue
            try:
                waited_pid, status = os.waitpid(pid, os.WNOHANG)
            except (ChildProcessError, OSError):
                continue
            if waited_pid != pid:
                continue
            exit_code = os.waitstatus_to_exitcode(status)
            if pid in tracked_pids:
                self.externally_reaped[pid] = exit_code
                logger.warning(f"回收被跟踪的僵尸子进程 PID {pid} (退出码:{exit_code})")
            else:
                logger.warning(f"回收孤儿僵尸进程 PID {pid} (退出码:{exit_code})")

    @staticmethod
    def _compute_backoff_seconds(fail_class: str, failures: int) -> float:
        """按失败类别计算指数退避（带 ±20% 抖动）。"""
        if fail_class == 'stream':
            base, cap = 30.0, float(SOURCE_RESTART_BACKOFF_MAX_SECONDS)
        elif fail_class == 'resource':
            base, cap = 15.0, float(SOURCE_RESTART_BACKOFF_MAX_SECONDS)
        else:  # crash / clean
            base, cap = 5.0, min(120.0, float(SOURCE_RESTART_BACKOFF_MAX_SECONDS))
        backoff = min(base * (2 ** max(0, failures - 1)), cap)
        return backoff * random.uniform(0.8, 1.2)

    def _schedule_source_retry(self, source: VideoSource, fail_class: str,
                               exit_code=None, detail=None,
                               record_hw_failure: bool = True):
        """把源置入 ERROR + 退避状态，由 manage_sources 到期后重启。

        record_hw_failure: 是否为真实观察到的硬解资源失败（进程退出分类）。
        准入阶段的"槽位不足"不是硬件失败，不应触发预算器降档。
        """
        state = self.source_backoff.setdefault(
            source.id, {'failures': 0, 'fail_class': fail_class, 'next_retry_at': 0.0}
        )
        if state['fail_class'] != fail_class:
            state['failures'] = 0
            state['fail_class'] = fail_class
        state['failures'] += 1

        # 硬解场景下连续原生崩溃往往源于 NVDEC 资源耗尽，升级为 resource 类
        if (
            fail_class == 'crash'
            and state['failures'] >= 3
            and VIDEO_DECODER_TYPE in HW_DECODER_TYPES
        ):
            fail_class = state['fail_class'] = 'resource'

        if fail_class == 'resource' and self.hw_budget.enabled and record_hw_failure:
            self.hw_budget.record_resource_failure(source.id)

        backoff = self._compute_backoff_seconds(fail_class, state['failures'])
        state['next_retry_at'] = time.monotonic() + backoff

        source.status = 'ERROR'
        source.decoder_pid = None
        self._save_source(source, f'保存视频源退避状态:{source.id}')
        self._log_health_event(
            source=source,
            event_type='resource_wait' if fail_class == 'resource' else 'restart_backoff',
            details={
                'fail_class': fail_class,
                'failures': state['failures'],
                'backoff_seconds': round(backoff, 1),
                'exit_code': exit_code,
                'detail': detail,
            },
            severity='error',
        )
        logger.warning(
            f"视频源 {source.id} 进入 {fail_class} 类退避 "
            f"(第 {state['failures']} 次，{backoff:.0f}s 后重试)"
        )

    @staticmethod
    def _extract_source_id(workflow: Workflow):
        return extract_source_id_from_workflow_data(workflow.data_dict)

    def _switch_source_to_full_frame_software_decode(
        self,
        source: VideoSource,
        uptime_seconds: float,
    ) -> None:
        """记住单源全帧软解降级，清除退避并释放旧进程等待立即重启。"""
        process_info = self.running_processes.get(source.id, {})
        decoder_type = process_info.get('decoder_type', SW_FALLBACK_DECODER_TYPE)
        self.software_full_frame_sources[source.id] = (
            self._software_full_frame_fallback_marker(source, decoder_type)
        )
        self.source_backoff.pop(source.id, None)
        logger.warning(
            f"视频源 {source.id} 关键帧软解无输出，"
            "将立即以全帧软解重启"
        )
        self._log_health_event(
            source=source,
            event_type='software_decode_fallback',
            details={
                'from': 'keyframes_only',
                'to': 'all_frames',
                'uptime_seconds': round(uptime_seconds, 1),
            },
            severity='warning',
        )
        self._stop_source(source)

    def _build_active_workflow_groups(self):
        groups = {}
        for workflow in Workflow.select().where(
            (Workflow.is_active == True) & (Workflow.is_template == False)
        ):
            source_id = self._extract_source_id(workflow)
            if source_id is None:
                logger.warning(f"工作流 {workflow.id} 没有合法视频源节点，跳过 host 分组")
                continue
            groups.setdefault(source_id, []).append(workflow)

        for workflows in groups.values():
            workflows.sort(key=lambda item: item.id)

        return groups

    @staticmethod
    def _model_ids_from_algorithm_config(config) -> tuple:
        model_ids = []
        if not isinstance(config, dict):
            return ()

        def add(value):
            if value in (None, ''):
                return
            try:
                model_ids.append(int(value))
            except (TypeError, ValueError):
                return

        add(config.get('model_id'))
        ocr_config = config.get('ocr_config')
        if isinstance(ocr_config, dict):
            add(ocr_config.get('detection_model_id'))
            add(ocr_config.get('recognition_model_id'))
        cascade_config = config.get('cascade_config')
        if isinstance(cascade_config, dict):
            candidates = cascade_config.get('nodes') or cascade_config.get('stages') or []
            for stage in candidates:
                if isinstance(stage, dict):
                    if stage.get('type') not in (None, 'detector'):
                        continue
                    add(stage.get('model_id'))
        models = config.get('models')
        if isinstance(models, list):
            for item in models:
                if isinstance(item, dict):
                    add(item.get('model_id'))
        elif isinstance(models, dict):
            for item in models.values():
                if isinstance(item, dict):
                    add(item.get('model_id') or item.get('id'))
        return tuple(model_ids)

    @classmethod
    def _model_occurrences_from_algorithm_config(cls, config) -> tuple:
        """Return model occurrences with per-stage inference overrides."""
        if not isinstance(config, dict):
            return ()
        cascade_config = config.get('cascade_config')
        if isinstance(cascade_config, dict):
            occurrences = []
            candidates = cascade_config.get('nodes') or cascade_config.get('stages') or []
            for stage in candidates:
                if not isinstance(stage, dict):
                    continue
                if stage.get('type') not in (None, 'detector'):
                    continue
                try:
                    model_id = int(stage.get('model_id'))
                except (TypeError, ValueError):
                    continue
                occurrences.append((model_id, dict(stage.get('inference') or {})))
            return tuple(occurrences)
        return tuple(
            (model_id, None)
            for model_id in cls._model_ids_from_algorithm_config(config)
        )

    @staticmethod
    def _algorithm_id_from_node(node) -> Optional[int]:
        if not isinstance(node, dict):
            return None
        data = node.get('data') if isinstance(node.get('data'), dict) else {}
        for key in ('dataId', 'data_id', 'algorithmId', 'algorithm_id'):
            value = node.get(key)
            if value in (None, ''):
                value = data.get(key)
            if value in (None, ''):
                continue
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
        return None

    def _model_uses_shared_inference(
        self,
        algorithm,
        config,
        model_id: int,
        inference_config=None,
    ) -> bool:
        if self.shared_inference_service is None:
            return False
        ext_config = getattr(algorithm, 'ext_config', {}) or {}
        algorithm_type = ext_config.get('algorithm_type') or 'script'
        capabilities = getattr(self, 'inference_capabilities', {}) or {}
        effective_config = getattr(self, 'effective_inference_config', None)
        rknn_shared_enabled = (
            bool(effective_config.rknn_shared_enabled)
            if effective_config is not None
            else bool(capabilities.get('rknn_shared'))
        )
        if algorithm_type == 'ocr':
            try:
                model = MLModel.get_by_id(int(model_id))
            except Exception:
                model = None
            if model is not None:
                framework = str(model.framework or '').lower()
                extension = os.path.splitext(str(model.file_path or ''))[1].lower()
                if extension == '.rknn' or 'rknn' in framework:
                    return bool(capabilities.get('rknn_shared')) and rknn_shared_enabled
            return bool(capabilities.get(
                'shared_ocr',
                capabilities.get('shared_ultralytics', True),
            ))
        normalized_script = str(algorithm.script_path or '').replace('\\', '/').lstrip('./')
        # Only scripts known to call create_backend are share-compatible. Direct
        # ultralytics.YOLO user scripts remain local and are budgeted per host.
        if algorithm_type == 'cascade':
            if not isinstance(inference_config, dict):
                return False
            config = inference_config
        elif normalized_script != 'templates/adaptive_yolo_detector.py':
            return False
        backend_aliases = {
            'onnx': 'onnxruntime',
            'rknnlite': 'rknn',
        }
        backend = str(config.get('backend') or 'auto').strip().lower()
        backend = backend_aliases.get(backend, backend)
        if backend == 'onnxruntime':
            return False
        try:
            model = MLModel.get_by_id(int(model_id))
        except MLModel.DoesNotExist:
            return False
        framework = str(model.framework or '').lower()
        extension = os.path.splitext(str(model.file_path or ''))[1].lower()
        if backend == 'auto':
            if extension == '.rknn' or 'rknn' in framework:
                backend = 'rknn'
            elif extension == '.onnx' or framework == 'onnx':
                backend = 'onnxruntime'
            else:
                backend = 'ultralytics'
        if backend == 'rknn':
            return bool(capabilities.get('rknn_shared')) and rknn_shared_enabled
        if backend == 'ultralytics':
            return bool(capabilities.get('shared_ultralytics', True))
        return False

    def _workflow_model_requirements(self, workflows) -> tuple:
        shared_model_ids = set()
        local_model_ids = []
        for workflow in workflows:
            for node in workflow.data_dict.get('nodes', []):
                if get_node_type(node) != 'algorithm':
                    continue
                algorithm_id = self._algorithm_id_from_node(node)
                if algorithm_id is None:
                    continue
                try:
                    algorithm = Algorithm.get_by_id(algorithm_id)
                except Algorithm.DoesNotExist:
                    continue
                # Match WorkflowExecutor: algorithm config first, then node config
                # overrides it. This is the effective model selection at runtime.
                effective_config = dict(algorithm.config_dict)
                ext_config = getattr(algorithm, 'ext_config', {}) or {}
                algorithm_type = ext_config.get('algorithm_type') or 'script'
                if algorithm_type in ('vl', 'ocr', 'cascade'):
                    effective_config.update(ext_config)
                node_config = node.get('config')
                if isinstance(node_config, dict):
                    effective_config.update(node_config)
                model_occurrences = self._model_occurrences_from_algorithm_config(effective_config)
                ocr_recognition_id = self._ocr_recognition_model_id(effective_config)
                for model_id, inference_config in model_occurrences:
                    uses_shared = self._model_uses_shared_inference(
                        algorithm,
                        effective_config,
                        model_id,
                        inference_config=inference_config,
                    )
                    # det+rec share one Paddle worker; only the detection id is billed.
                    if uses_shared and ocr_recognition_id == model_id:
                        continue
                    if uses_shared:
                        shared_model_ids.add(model_id)
                    else:
                        local_model_ids.append(model_id)
        return shared_model_ids, tuple(local_model_ids)

    @staticmethod
    def _ocr_recognition_model_id(config) -> Optional[int]:
        if not isinstance(config, dict):
            return None
        ocr_config = config.get('ocr_config')
        if not isinstance(ocr_config, dict):
            return None
        try:
            return int(ocr_config.get('recognition_model_id'))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _confirmed_shared_model_ids(stats) -> set:
        confirmed = set()
        for item in (stats or {}).get('models') or []:
            if not item.get('ready'):
                continue
            for key in ('model_id', 'recognition_model_id'):
                value = item.get(key)
                if value is None:
                    continue
                try:
                    confirmed.add(int(value))
                except (TypeError, ValueError):
                    continue
        return confirmed

    def _collect_inference_service_stats(self, *, log_snapshot: bool = False):
        if self.shared_inference_service is None:
            return {'ok': False, 'models': []}
        stats = request_service_stats()
        if not stats.get('ok'):
            return stats
        for model in stats.get('models', []):
            model_id = model.get('model_id')
            if model_id is not None:
                self.inference_admission.update_observed_model_pss(
                    model_id, model.get('pss_mb')
                )
        if log_snapshot:
            logger.info(
                "共享推理资源: model_count=%s models=%s",
                stats.get('model_count', 0),
                [
                    {
                        'model_id': item.get('model_id'),
                        'pid': item.get('pid'),
                        'device': item.get('device'),
                        'gpu_index': item.get('gpu_index'),
                        'gpu_uuid': item.get('gpu_uuid'),
                        'actual_gpu_mb': item.get('actual_gpu_mb'),
                        'reserved_gpu_mb': item.get('reserved_gpu_mb'),
                        'startup_time_ms': (
                            round(item['startup_time_ms'], 1)
                            if item.get('startup_time_ms') is not None
                            else None
                        ),
                        'pss_mb': round(item['pss_mb'], 1) if item.get('pss_mb') else None,
                        'references': item.get('references'),
                        'queue_depth': item.get('queue_depth'),
                    }
                    for item in stats.get('models', [])
                ],
            )
        return stats

    def _refresh_inference_telemetry(self, now: float) -> None:
        if self.shared_inference_service is None:
            return
        if now - self.last_inference_telemetry_at < 30.0:
            return
        self.last_inference_telemetry_at = now
        self._collect_inference_service_stats(log_snapshot=True)
        host_metrics = []
        for source_id, process_info in self.workflow_hosts.items():
            process = process_info.get('process')
            if process is None or process.poll() is not None:
                continue
            metrics = read_process_memory_metrics(process.pid)
            if metrics:
                host_metrics.append({'source_id': source_id, **metrics})
        logger.info(
            "Source host 资源: count=%s pss_total_mb=%.1f rss_total_mb=%.1f "
            "swap_total_mb=%.1f top_pss=%s",
            len(host_metrics),
            sum(item['pss_mb'] for item in host_metrics),
            sum(item['rss_mb'] for item in host_metrics),
            sum(item['swap_mb'] for item in host_metrics),
            sorted(host_metrics, key=lambda item: item['pss_mb'], reverse=True)[:5],
        )

    def _log_workflow_start_blocked(self, source_id: int, reason: str, detail: str) -> None:
        key = (int(source_id), reason)
        now = time.monotonic()
        if now - self.workflow_start_block_log_times.get(key, 0.0) < 30.0:
            return
        self.workflow_start_block_log_times[key] = now
        logger.warning(
            f"Source host {source_id} 暂缓启动: reason={reason}, {detail}"
        )

    def _workflow_start_allowed(self, source_id: int, workflows) -> tuple:
        allowed, reason, retry_at = self.oom_circuit.can_start(source_id)
        if not allowed:
            remaining = max(0.0, retry_at - time.monotonic())
            self._log_workflow_start_blocked(
                source_id, reason, f"retry_in={remaining:.0f}s"
            )
            return False, set(), ()

        if self.shared_inference_service is not None:
            if not self.shared_inference_service.ensure_running():
                self.inference_reconcile_error = "shared_inference_start_failed"
                self._log_workflow_start_blocked(
                    source_id, 'shared_inference_unavailable', 'service restart failed'
                )
                return False, set(), ()
            if self.inference_reconcile_error == "shared_inference_start_failed":
                self.inference_reconcile_error = None

        shared_model_ids, local_model_ids = self._workflow_model_requirements(workflows)
        stats = self._collect_inference_service_stats()
        service_model_ids = self._confirmed_shared_model_ids(stats)
        decision = self.inference_admission.evaluate(
            source_id,
            shared_model_ids,
            local_model_ids=local_model_ids,
            service_model_ids=service_model_ids,
        )
        if not decision.allowed:
            self._log_workflow_start_blocked(
                source_id,
                'inference_admission_rejected',
                f"decision={decision.reason}, available={decision.available_mb:.0f}MB, "
                f"reserve={decision.reserve_mb:.0f}MB, "
                f"estimated_increment={decision.estimated_increment_mb:.0f}MB, "
                f"new_shared_models={list(decision.new_model_ids)}, "
                f"local_models={list(decision.local_model_ids)}",
            )
            return False, shared_model_ids, local_model_ids
        return True, shared_model_ids, local_model_ids

    def _check_source_health(self, source: VideoSource):
        """
        检查单个视频源的健康状态

        Args:
            source: 视频源对象

        Returns:
            bool: True 表示健康，False 表示需要重启
        """
        if source.id not in self.buffers:
            return True

        # 检查是否在启动宽限期内
        if source.id in self.source_start_times:
            time_since_start = time.time() - self.source_start_times[source.id]
            if time_since_start < self.start_grace_period:
                # 在宽限期内，跳过健康检查
                return True

        buffer = self.buffers[source.id]
        health_status = buffer.get_health_status()

        time_since_last_frame = health_status['time_since_last_frame']
        error_count = health_status['consecutive_errors']
        frame_count = health_status['frame_count']

        need_reboot = False

        # 启动宽限期结束后仍从未写入帧，说明解码链路没有真正就绪。
        if frame_count == 0:
            last_log_time = self.last_health_log_times.get(source.id, 0)
            if time.time() - last_log_time >= self.health_log_interval:
                details = {
                    'frame_count': 0,
                    'grace_period_seconds': self.start_grace_period,
                    'decoder_type': self.running_processes.get(
                        source.id, {}
                    ).get('decoder_type', VIDEO_DECODER_TYPE),
                }
                logger.error(
                    "视频源 %s (%s) 启动宽限期结束后仍未解码出首帧",
                    source.id,
                    source.name,
                )
                self._log_decoder_failure(
                    source,
                    'no_initial_frame',
                    **details,
                    stderr_tail=list(
                        getattr(self, 'source_stderr_tail', {}).get(source.id, ())
                    ),
                )
                self._log_health_event(
                    source,
                    'no_initial_frame',
                    details,
                    severity='error',
                )
                self.last_health_log_times[source.id] = time.time()
            return False

        # 检查1: 长时间无帧
        if time_since_last_frame > NO_FRAME_CRITICAL_THRESHOLD:
            # 检查日志记录频率
            last_log_time = self.last_health_log_times.get(source.id, 0)
            if time.time() - last_log_time >= self.health_log_interval:
                logger.critical(
                    f"🚨 视频源 {source.id} ({source.name}) "
                    f"已 {time_since_last_frame:.1f} 秒未出帧，判定为异常"
                )
                self._log_health_event(
                    source=source,
                    event_type='no_frame_critical',
                    details={
                        'no_frame_duration': time_since_last_frame,
                        'last_write_time': health_status['last_write_time']
                    },
                    severity='critical'
                )
                self._log_decoder_failure(
                    source,
                    'no_frame_critical',
                    no_frame_duration=time_since_last_frame,
                    last_write_time=health_status['last_write_time'],
                    decoder_type=self.running_processes.get(
                        source.id, {}
                    ).get('decoder_type', VIDEO_DECODER_TYPE),
                    stderr_tail=list(
                        getattr(self, 'source_stderr_tail', {}).get(source.id, ())
                    ),
                )
                self.last_health_log_times[source.id] = time.time()
            need_reboot = True

        # 检查2: 即将超时警告
        elif time_since_last_frame > NO_FRAME_WARNING_THRESHOLD:
            # 检查日志记录频率
            last_log_time = self.last_health_log_times.get(source.id, 0)
            if time.time() - last_log_time >= self.health_log_interval:
                logger.warning(
                    f"⚠️  视频源 {source.id} ({source.name}) "
                    f"已 {time_since_last_frame:.1f} 秒未出帧"
                )
                self._log_health_event(
                    source=source,
                    event_type='no_frame_warning',
                    details={
                        'no_frame_duration': time_since_last_frame
                    },
                    severity='warning'
                )
                self.last_health_log_times[source.id] = time.time()

        # 检查3: 连续错误计数
        if error_count > HIGH_ERROR_COUNT_THRESHOLD:
            logger.warning(
                f"⚠️  视频源 {source.id} ({source.name}) "
                f"连续错误次数: {error_count}"
            )
            self._log_health_event(
                source=source,
                event_type='high_error_rate',
                details={
                    'error_count': error_count
                },
                severity='warning'
            )

        return not need_reboot

    def _log_health_event(self, source, event_type, details, severity='info'):
        """
        记录健康事件

        Args:
            source: 视频源对象
            event_type: 事件类型
            details: 事件详情（字典）
            severity: 严重级别：info, warning, critical, error
        """
        import json
        from datetime import datetime

        logger.info(
            f"健康事件 [{event_type}] - 视频源 {source.id} ({source.name}): {details}"
        )

        # 记录到数据库
        try:
            SourceHealthLog.create(
                source=source,
                event_type=event_type,
                details=json.dumps(details),
                severity=severity,
                created_at=datetime.now()
            )
        except Exception as e:
            logger.error(f"记录健康事件到数据库失败: {e}")

    @staticmethod
    def _redact_decoder_failure_text(source: VideoSource, value) -> str:
        text = str(value or '')
        source_urls = {str(getattr(source, 'source_url', '') or '')}
        try:
            marker = get_matching_deferred_stream_switch(source)
        except Exception:
            marker = None
        if marker:
            source_urls.add(str(marker.get('active_url') or ''))
        for source_url in source_urls:
            if source_url:
                text = text.replace(source_url, '<redacted-source-url>')
        text = re.sub(
            r'((?:rtsp|rtsps|http|https)://)([^\s/@:]+):([^\s/@]+)@',
            r'\1\2:<redacted>@',
            text,
            flags=re.IGNORECASE,
        )
        return text

    @classmethod
    def _sanitize_decoder_failure_value(cls, source: VideoSource, value):
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, dict):
            return {
                str(key): cls._sanitize_decoder_failure_value(source, item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [
                cls._sanitize_decoder_failure_value(source, item)
                for item in value
            ]
        return cls._redact_decoder_failure_text(source, value)

    def _log_decoder_failure(self, source: VideoSource, phase: str, **details):
        """Write one structured record to logs/decoder_failures.log."""
        safe_details = {
            key: self._sanitize_decoder_failure_value(source, value)
            for key, value in details.items()
        }
        record = {
            'source_id': source.id,
            'source_name': source.name,
            'source_code': source.source_code,
            'phase': phase,
            **safe_details,
        }
        decoder_failure_logger.error(json.dumps(record, ensure_ascii=False))

    def _save_source(self, source: VideoSource, operation_name: str):
        source.save()

    def _refresh_rotation_config(self, now: float):
        if (
            now - self.last_rotation_config_refresh_at
            < SOURCE_ROTATION_CONFIG_REFRESH_SECONDS
        ):
            return

        previous = self.rotation_config
        self.rotation_config = normalize_source_rotation_config(
            get_source_rotation_config()
        )
        self.last_rotation_config_refresh_at = now
        if previous != self.rotation_config:
            logger.info(
                f"视频轮转配置已更新: {previous.to_dict()} -> "
                f"{self.rotation_config.to_dict()}"
            )

    def _rotation_candidate_ids(self):
        workflow_source_ids = set(self._build_active_workflow_groups().keys())
        if not workflow_source_ids:
            return []
        licensed_source_ids = self.rotation_licensed_source_ids
        return [
            source.id
            for source in VideoSource.select().where(VideoSource.enabled == True)
            if source.id in workflow_source_ids
            and (
                licensed_source_ids is None
                or source.id in licensed_source_ids
            )
        ]

    def _select_rotation_batch(self, candidate_ids):
        selectable_ids = [
            source_id
            for source_id in candidate_ids
            if source_id not in self.rotation_batch_ids
            if source_id not in self.draining_sources
        ]
        open_slots = max(
            0,
            min(self._rotation_effective_decoder_limit(), len(candidate_ids))
            - len(self.rotation_batch_ids),
        )
        if open_slots == 0:
            self._sync_rotation_phase()
            return []
        due_ids = list(dict.fromkeys(
            review.video_source_id for review in
            AlertReview.select(AlertReview.video_source)
            .where((AlertReview.status.in_(['pending', 'running']))
                   & (AlertReview.due_at <= datetime.now())
                   & (AlertReview.video_source.in_(selectable_ids)))
            .order_by(AlertReview.due_at)
        )) if selectable_ids and db.table_exists(AlertReview._meta.table_name) else []
        selected = due_ids[:open_slots]
        if len(selected) < open_slots:
            selected += self.rotation_selector.select(
                [source_id for source_id in selectable_ids if source_id not in selected],
                open_slots - len(selected),
            )
        for source_id in selected:
            self.rotation_batch_ids.append(source_id)
        self._sync_rotation_phase()
        if selected:
            logger.info(f"视频轮转补充检测槽: {selected}")
        return selected

    def _sync_rotation_phase(self):
        if not self.rotation_batch_ids:
            self.rotation_phase = 'IDLE'
            self.rotation_batch_launch_at = None
            self.rotation_dwell_started_at = None
            return

        ready_times = [
            self.rotation_source_ready_at.get(source_id)
            for source_id in self.rotation_batch_ids
            if self.rotation_source_ready_at.get(source_id) is not None
        ]
        self.rotation_phase = (
            'RUNNING'
            if len(ready_times) == len(self.rotation_batch_ids)
            else 'STARTING'
        )
        launch_times = [
            self.rotation_source_launch_at.get(source_id)
            for source_id in self.rotation_batch_ids
            if self.rotation_source_launch_at.get(source_id) is not None
        ]
        self.rotation_batch_launch_at = min(launch_times) if launch_times else None
        self.rotation_dwell_started_at = min(ready_times) if ready_times else None

    def _remove_rotation_source(self, source_id: int):
        self.rotation_batch_ids = [
            candidate_id
            for candidate_id in self.rotation_batch_ids
            if candidate_id != source_id
        ]
        self.rotation_source_launch_at.pop(source_id, None)
        self.rotation_source_ready_at.pop(source_id, None)

    def _source_host_ready(self, source_id: int) -> bool:
        process_info = self.workflow_hosts.get(source_id)
        if not process_info:
            return False
        process = process_info.get('process')
        ready_event = process_info.get('ready_event')
        return bool(
            process is not None
            and process.poll() is None
            and ready_event is not None
            and ready_event.is_set()
        )

    def _mark_ready_sources_running(self, now: Optional[float] = None):
        now = time.monotonic() if now is None else now
        for source_id in self.rotation_batch_ids:
            if not self._source_host_ready(source_id):
                continue
            if source_id not in self.rotation_source_ready_at:
                self.rotation_source_ready_at[source_id] = now
                launch_at = self.rotation_source_launch_at.get(source_id)
                if launch_at is not None:
                    self.rotation_startup_samples.append(max(0.0, now - launch_at))
                logger.info(
                    f"视频轮转源已就绪并独立开始驻留计时: source={source_id}, "
                    f"持续 {self.rotation_config.dwell_seconds}s"
                )
            # 轮转批次已确认首帧和工作流就绪，不再沿用解码进程启动时的宽限期。
            # 否则默认 30 秒的批次会始终落在 60 秒宽限期内，完全跳过健康检查。
            self.source_start_times.pop(source_id, None)
            try:
                source = VideoSource.get_by_id(source_id)
            except VideoSource.DoesNotExist:
                continue
            if source.status == 'STARTING':
                source.status = 'RUNNING'
                self._save_source(source, f'保存视频源检测就绪状态:{source_id}')

    def _mark_rotation_batch_starting(
        self,
        source_id: int,
        *,
        now: Optional[float] = None,
        restart_deadline: bool = False,
    ):
        """将当前批次恢复为启动态，且避免崩溃重试无限延长截止时间。"""
        if not self.rotation_config.enabled or source_id not in self.rotation_batch_ids:
            return

        was_running = source_id in self.rotation_source_ready_at
        self.rotation_source_ready_at.pop(source_id, None)
        try:
            source = VideoSource.get_by_id(source_id)
            if getattr(source, 'status', None) == 'RUNNING':
                source.status = 'STARTING'
                self._save_source(source, f'保存视频源重新就绪状态:{source_id}')
        except VideoSource.DoesNotExist:
            pass
        if restart_deadline or was_running or source_id not in self.rotation_source_launch_at:
            self.rotation_source_launch_at[source_id] = (
                time.monotonic() if now is None else now
            )
        self._sync_rotation_phase()

    def _begin_rotation_drain(self, source: VideoSource, reason: str):
        if source.id in self.draining_sources:
            return

        logger.info(f"视频源 {source.id} 进入排空状态: {reason}")
        process_info = self.workflow_hosts.pop(source.id, None)
        self.workflow_host_signatures.pop(source.id, None)
        self.inference_admission.release(source.id)
        if process_info is not None:
            process = process_info.get('process')
            if process is not None and process.poll() is None:
                process.terminate()

        source.status = 'DRAINING'
        self._save_source(source, f'保存视频源排空状态:{source.id}')
        self.draining_sources[source.id] = {
            'host_info': process_info,
            'started_at': time.monotonic(),
            'deadline': time.monotonic()
            + float(self.recording_config.post_alert_seconds)
            + float(SOURCE_ROTATION_DRAIN_GRACE_SECONDS),
            'reason': reason,
        }

        # 尚未启动工作流宿主时没有待完成的录像，可以直接释放。
        if process_info is None:
            self._finalize_source_stop(source)
            self.draining_sources.pop(source.id, None)

    def _poll_draining_sources(self):
        now = time.monotonic()
        for source_id, drain_info in list(self.draining_sources.items()):
            host_info = drain_info.get('host_info')
            host_process = host_info.get('process') if host_info else None
            finished = host_process is None or host_process.poll() is not None
            timed_out = now >= drain_info['deadline']
            if not finished and not timed_out:
                continue

            try:
                source = VideoSource.get_by_id(source_id)
            except VideoSource.DoesNotExist:
                if host_info:
                    self._stop_process(host_info, wait_timeout=0.1)
                self._release_source_runtime(source_id)
                del self.draining_sources[source_id]
                continue

            if timed_out and not finished:
                logger.warning(f"视频源 {source_id} 排空超时，强制停止")
                self._log_health_event(
                    source,
                    'rotation_drain_timeout',
                    {'reason': drain_info.get('reason')},
                    severity='warning',
                )
            if host_info:
                self._stop_process(host_info, wait_timeout=0.1)
            self._finalize_source_stop(source)
            started_at = drain_info.get('started_at')
            if started_at is not None:
                self.rotation_drain_samples.append(max(0.0, now - started_at))
            del self.draining_sources[source_id]

    def _update_rotation_schedule(self, now: float):
        self._refresh_rotation_config(now)
        # Expire stranded inspections, so a dead source cannot pin a decoder slot.
        if db.table_exists(AlertReview._meta.table_name):
            expired = (AlertReview.select().where(
                ((AlertReview.status == 'pending') &
                 (AlertReview.due_at < datetime.now() - timedelta(minutes=30))) |
                ((AlertReview.status == 'running') &
                 (AlertReview.started_at < datetime.now() - timedelta(hours=2)))
            ).limit(100))
            for review in expired:
                review.status = 'failed'
                review.completed_at = datetime.now()
                review.error = '复核等待视频源或有效检测结果超时'
                review.save(only=[AlertReview.status, AlertReview.completed_at, AlertReview.error])
        config = self.rotation_config

        if not config.enabled:
            if self._rotation_was_enabled:
                logger.info("视频轮转已关闭，恢复全部启用视频源常驻运行")
                self.rotation_selector.reset()
                self.rotation_batch_ids = []
                self.rotation_phase = 'IDLE'
                self.rotation_batch_launch_at = None
                self.rotation_dwell_started_at = None
                self.rotation_source_launch_at.clear()
                self.rotation_source_ready_at.clear()
            self._rotation_was_enabled = False
            return {
                source.id
                for source in VideoSource.select().where(VideoSource.enabled == True)
            }

        self._rotation_was_enabled = True
        candidate_ids = self._rotation_candidate_ids()
        candidate_set = set(candidate_ids)

        removed_ids = [
            source_id
            for source_id in self.rotation_batch_ids
            if source_id not in candidate_set
        ]
        for source_id in removed_ids:
            try:
                self._begin_rotation_drain(
                    VideoSource.get_by_id(source_id),
                    '视频源已禁用或已无活动工作流',
                )
            except VideoSource.DoesNotExist:
                pass
        for source_id in removed_ids:
            self._remove_rotation_source(source_id)

        self._mark_ready_sources_running(now)

        # 宿主丢失只重置该源的驻留计时，不再冻结同批其他健康源。
        for source_id in list(self.rotation_batch_ids):
            if (
                source_id in self.rotation_source_ready_at
                and not self._source_host_ready(source_id)
            ):
                self._mark_rotation_batch_starting(source_id, now=now)

        # 配置降低并发时，优先保留已就绪且已运行最久的槽。
        effective_decoder_limit = self._rotation_effective_decoder_limit()
        target_size = min(effective_decoder_limit, len(candidate_ids))
        if len(self.rotation_batch_ids) > target_size:
            selection_order = {
                source_id: index
                for index, source_id in enumerate(self.rotation_batch_ids)
            }
            retention_order = sorted(
                self.rotation_batch_ids,
                key=lambda source_id: (
                    source_id not in self.rotation_source_ready_at,
                    self.rotation_source_ready_at.get(source_id, float('inf')),
                    selection_order[source_id],
                ),
            )
            retained_ids = set(retention_order[:target_size])
            overflow_ids = [
                source_id
                for source_id in self.rotation_batch_ids
                if source_id not in retained_ids
            ]
            for source_id in overflow_ids:
                try:
                    self._begin_rotation_drain(
                        VideoSource.get_by_id(source_id),
                        '轮转并发配置降低',
                    )
                except VideoSource.DoesNotExist:
                    pass
                self._remove_rotation_source(source_id)

        # 只有真正获得解码资源并发起启动的源才计算启动超时；排队时间不计入。
        failed_ids = [
            source_id
            for source_id in self.rotation_batch_ids
            if source_id not in self.rotation_source_ready_at
            and self.rotation_source_launch_at.get(source_id) is not None
            and now - self.rotation_source_launch_at[source_id]
            >= SOURCE_ROTATION_STARTUP_TIMEOUT_SECONDS
        ]
        for source_id in failed_ids:
            try:
                self._begin_rotation_drain(
                    VideoSource.get_by_id(source_id),
                    '轮转源启动超时',
                )
            except VideoSource.DoesNotExist:
                pass
            self._remove_rotation_source(source_id)

        # 每个槽独立驻留，慢流或重启中的流不影响其他槽按时轮转。
        if len(candidate_ids) > effective_decoder_limit:
            protected_ids = set(review.video_source_id for review in
                AlertReview.select(AlertReview.video_source)
                .where((AlertReview.status.in_(['pending', 'running']))
                       & (AlertReview.due_at <= datetime.now())
                       & (AlertReview.video_source.in_(self.rotation_batch_ids)))) if self.rotation_batch_ids and db.table_exists(AlertReview._meta.table_name) else set()
            expired_ids = [
                source_id
                for source_id in self.rotation_batch_ids
                if source_id not in protected_ids
                if self.rotation_source_ready_at.get(source_id) is not None
                and now - self.rotation_source_ready_at[source_id]
                >= config.dwell_seconds
            ]
            for source_id in expired_ids:
                try:
                    self._begin_rotation_drain(
                        VideoSource.get_by_id(source_id),
                        '轮转检测时段结束',
                    )
                except VideoSource.DoesNotExist:
                    pass
                self._remove_rotation_source(source_id)

        self._select_rotation_batch(candidate_ids)
        self._sync_rotation_phase()
        return set(self.rotation_batch_ids)

    @staticmethod
    def _analysis_stream_url(
        source: VideoSource,
        source_url: Optional[str] = None,
    ) -> str:
        """Use the shared relay only for source schemes it can pull correctly."""
        effective_url = str(source_url or source.source_url or '')
        if urlsplit(effective_url).scheme.lower() not in {'rtsp', 'rtsps'}:
            return effective_url
        return (
            mediamtx_client.rtsp_read_url(source.source_code)
            or effective_url
        )

    @staticmethod
    def _effective_source_input(source: VideoSource) -> tuple[str, str, bool]:
        marker = get_matching_deferred_stream_switch(source)
        if marker is None:
            return (
                source.source_url,
                normalize_video_codec(
                    getattr(source, 'source_codec', 'unknown'),
                    allow_unknown=True,
                ),
                True,
            )
        return (
            marker['active_url'],
            normalize_video_codec(
                marker.get('active_codec'),
                allow_unknown=True,
            ),
            False,
        )

    @staticmethod
    def _sync_source_relay_path(source: VideoSource, source_url: str) -> None:
        if urlsplit(str(source_url or '')).scheme.lower() not in {'rtsp', 'rtsps'}:
            return
        try:
            mediamtx_client.register_path(source.source_code, source_url)
        except Exception as exc:
            logger.warning(
                '[Orchestrator] MediaMTX 路径同步失败 source=%s: %s',
                source.source_code,
                exc,
            )

    def _activate_deferred_stream_switch(
        self,
        source: VideoSource,
        reason: str,
    ) -> bool:
        marker = get_matching_deferred_stream_switch(source)
        if marker is None:
            return False
        clear_deferred_stream_switch(source.id)
        self._sync_source_relay_path(source, source.source_url)
        logger.info(
            '视频源 ID %s 当前流失效，启用待切换的新地址（原因: %s）',
            source.id,
            reason,
        )
        self._log_health_event(
            source,
            'deferred_stream_switch_activated',
            {'reason': reason},
            severity='warning',
        )
        return True

    def _start_source(self, source: VideoSource, starting: bool = False):
        print(f"  -> 正在启动视频源 ID {source.id}: {source.name}")

        input_source_url, cached_codec, persist_detected_codec = (
            self._effective_source_input(source)
        )
        is_v4l2 = is_v4l2_source(
            input_source_url,
            getattr(source, 'source_type', None),
        )
        v4l2_device_real_path = None
        if is_v4l2:
            v4l2_device_real_path = canonicalize_v4l2_device_path(input_source_url)
            conflicting_id = next(
                (
                    other_id
                    for other_id, info in self.running_processes.items()
                    if other_id != source.id
                    and info.get('v4l2_device_real_path') == v4l2_device_real_path
                ),
                None,
            )
            if conflicting_id is not None:
                error_detail = (
                    f"本地采集设备 {input_source_url} 已被视频源 {conflicting_id} 占用"
                )
                logger.warning("视频源 %s 启动失败: %s", source.id, error_detail)
                self._log_decoder_failure(
                    source,
                    'v4l2_busy',
                    error=error_detail,
                    decoder_type='v4l2',
                )
                self._schedule_source_retry(
                    source,
                    'resource',
                    detail=error_detail,
                    record_hw_failure=False,
                )
                return False
            stream_url = input_source_url
            input_format = 'raw'
            decoder_type = 'v4l2'
            decoder_mode = 'v4l2'
            self.source_decoder_mode[source.id] = decoder_mode
            decode_keyframes_only = False
        else:
            self._sync_source_relay_path(source, input_source_url)
            stream_url = self._analysis_stream_url(source, input_source_url)
            try:
                input_format = self._resolve_source_codec(
                    source,
                    stream_url=stream_url,
                    cached_codec=cached_codec,
                    persist_detected_codec=persist_detected_codec,
                )
                if (
                    VIDEO_DECODER_TYPE in {'jetson_gst', 'jetson', 'nvv4l2'}
                    and input_format not in {'h264', 'h265'}
                ):
                    raise VideoCodecProbeError(
                        f"Jetson hardware decoding does not support {input_format}"
                    )
            except (VideoCodecProbeError, ValueError) as exc:
                # 编码探测失败属于上游流问题，走 stream 类指数退避
                error_detail = self._redact_decoder_failure_text(source, exc)
                logger.error(f"视频源 {source.id} 编码探测失败: {error_detail}")
                self._log_decoder_failure(
                    source,
                    'codec_probe',
                    error=error_detail,
                    decoder_type=VIDEO_DECODER_TYPE,
                )
                if not persist_detected_codec:
                    self._activate_deferred_stream_switch(
                        source,
                        '当前地址编码探测失败',
                    )
                self._schedule_source_retry(source, 'stream', detail=error_detail)
                return False

            # 硬解资源准入:拿不到槽位时自动软解兜底或进入 resource 等待
            decoder_type = VIDEO_DECODER_TYPE
            decoder_mode = 'native'
            if VIDEO_DECODER_TYPE in HW_DECODER_TYPES and self.hw_budget.enabled:
                if self.hw_budget.try_acquire(source.id):
                    decoder_mode = 'hw'
                elif self.hw_budget.should_fallback_sw() and self.hw_budget.mark_sw_fallback(source.id):
                    decoder_type = SW_FALLBACK_DECODER_TYPE
                    decoder_mode = 'sw'
                    logger.warning(
                        f"视频源 {source.id} 硬解槽位不足，回退软解 "
                        f"({self.hw_budget.get_stats()})"
                    )
                    self._log_health_event(
                        source=source,
                        event_type='sw_fallback',
                        details=self.hw_budget.get_stats(),
                        severity='warning',
                    )
                else:
                    logger.warning(f"视频源 {source.id} 硬解槽位不足且软解兜底不可用，等待资源")
                    self._log_decoder_failure(
                        source,
                        'decoder_admission',
                        error='硬解槽位不足且软解兜底不可用',
                        decoder_type=VIDEO_DECODER_TYPE,
                        budget=self.hw_budget.get_stats(),
                    )
                    self._schedule_source_retry(
                        source, 'resource', detail='硬解槽位不足',
                        record_hw_failure=False,
                    )
                    return False
            self.source_decoder_mode[source.id] = decoder_mode

            decode_keyframes_only = self._configured_decode_keyframes_only(source)
            full_frame_fallback = self._use_software_full_frame_fallback(
                source,
                decoder_type,
            )
            if full_frame_fallback:
                decode_keyframes_only = False
                logger.warning(f"视频源 {source.id} 使用单源全帧软解降级模式")

        analysis_fps = self._analysis_fps_for_source(source)
        analysis_buffer = VideoRingBuffer(
            name=source.analysis_buffer_name,
            create=True,
            width=source.source_decode_width,
            height=source.source_decode_height,
            pixel_format=VIDEO_FRAME_PIXEL_FORMAT,
            fps=analysis_fps,
            duration_seconds=ANALYSIS_BUFFER_SECONDS
        )
        self.buffers[source.id] = analysis_buffer

        logger.debug(
            f"创建分析RingBuffer: fps={analysis_fps}, duration={ANALYSIS_BUFFER_SECONDS}s, "
            f"capacity={analysis_buffer.capacity}帧, frame_shape={analysis_buffer.frame_shape}, "
            f"pixel_format={analysis_buffer.pixel_format}"
        )

        if self.recording_config.recording_enabled:
            recording_buffer_duration = max(
                RECORDING_BUFFER_DURATION,
                self.recording_config.pre_alert_seconds
                + self.recording_config.post_alert_seconds
                + 2,
            )
            recording_buffer = CompressedVideoRingBuffer(
                name=source.recording_buffer_name,
                create=True,
                width=source.source_decode_width,
                height=source.source_decode_height,
                pixel_format=VIDEO_FRAME_PIXEL_FORMAT,
                fps=self.recording_config.recording_fps,
                duration_seconds=recording_buffer_duration,
                max_frame_bytes=RECORDING_COMPRESSED_MAX_BYTES,
                jpeg_quality=RECORDING_JPEG_QUALITY,
            )
            self.recording_buffers[source.id] = recording_buffer
            logger.debug(
                f"创建录制CompressedRingBuffer: fps={self.recording_config.recording_fps}, "
                f"duration={recording_buffer_duration}s, "
                f"capacity={recording_buffer.capacity}帧, frame_shape={recording_buffer.frame_shape}, "
                f"pixel_format={recording_buffer.pixel_format}"
            )

        # 启动解码器进程
        decoder_args = self._build_decoder_args(
            source,
            stream_url=stream_url,
            analysis_fps=analysis_fps,
            input_format=input_format,
            decoder_type=decoder_type,
            decode_keyframes_only=decode_keyframes_only,
            recording_enabled=self.recording_config.recording_enabled,
            recording_fps=self.recording_config.recording_fps,
        )
        logger.debug(' '.join(decoder_args))
        from app.core.runtime_threads import apply_worker_thread_defaults

        decoder_env = os.environ.copy()
        apply_worker_thread_defaults(decoder_env)
        decoder_p = subprocess.Popen(
            decoder_args,
            cwd=APP_DIR,
            env=decoder_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            bufsize=1,
        )

        # 接管解码进程输出：Python 日志在子进程内已直接写入 decoder.log，
        # 这里主要捕获原生层输出（glibc/GStreamer/NVMEDIA 的崩溃信息等）
        decoder_logger = logging.getLogger('decoder')
        log_label = f"Decoder-{source.id}"
        stderr_tail = self.source_stderr_tail.setdefault(source.id, deque(maxlen=100))
        stderr_tail.clear()
        stdout_reader = OutputReader(
            decoder_p, log_label, 'stdout', target_logger=decoder_logger
        )
        stderr_reader = OutputReader(
            decoder_p, log_label, 'stderr', target_logger=decoder_logger,
            on_line=lambda line, tail=stderr_tail: tail.append(line),
        )
        stdout_reader.start()
        stderr_reader.start()

        # Register the process before persisting state so the outer failure
        # guard can terminate it if the database write itself fails.
        self.running_processes[source.id] = {
            'process': decoder_p,
            'decoder': decoder_p,
            'decoder_type': decoder_type,
            'v4l2_device_real_path': v4l2_device_real_path,
            'stdout_reader': stdout_reader,
            'stderr_reader': stderr_reader,
            'source_config_signature': self._runtime_source_config_signature(
                source,
                source_url=input_source_url,
                source_codec=input_format,
            ),
        }

        source.status = 'STARTING' if starting else 'RUNNING'
        source.decoder_pid = decoder_p.pid
        self._save_source(source, f'保存视频源启动状态:{source.id}')

        # 记录启动时间（用于健康检查宽限期）
        self.source_start_times[source.id] = time.time()
        logger.debug(f"视频源 {source.id} 已记录启动时间，宽限期 {self.start_grace_period} 秒")
        return True

    def _attempt_source_start(
        self,
        source: VideoSource,
        *,
        starting: bool,
        trigger: str,
    ) -> bool:
        """Start one decoder without allowing an unexpected exception to kill the loop."""
        try:
            return self._start_source(source, starting=starting)
        except Exception as exc:
            stack = traceback.format_exc()
            error_detail = self._redact_decoder_failure_text(source, exc)
            logger.error(
                "视频源 %s 解码启动发生未处理异常: %s",
                source.id,
                error_detail,
            )
            self._log_decoder_failure(
                source,
                'decoder_start',
                trigger=trigger,
                error=error_detail,
                traceback=stack,
                decoder_type=VIDEO_DECODER_TYPE,
            )
            self._release_source_runtime(source.id)
            self._schedule_source_retry(
                source,
                'clean',
                detail=f'解码启动异常: {error_detail}',
            )
            return False

    def _resolve_source_codec(
        self,
        source: VideoSource,
        *,
        stream_url: Optional[str] = None,
        cached_codec: Optional[str] = None,
        persist_detected_codec: bool = True,
    ) -> str:
        normalized_cached_codec = normalize_video_codec(
            cached_codec
            if cached_codec is not None
            else getattr(source, 'source_codec', 'unknown'),
            allow_unknown=True,
        )
        try:
            detected_codec = probe_video_codec(stream_url or source.source_url)
        except VideoCodecProbeError:
            if normalized_cached_codec != 'unknown':
                logger.warning(
                    f"视频源 {source.id} 编码重新探测失败，"
                    f"使用上次结果: {normalized_cached_codec}"
                )
                return normalized_cached_codec
            raise

        if persist_detected_codec and detected_codec != normalized_cached_codec:
            source.source_codec = detected_codec
            self._save_source(source, f'保存视频源编码探测结果:{source.id}')
        logger.info(f"视频源 {source.id} 编码格式: {detected_codec}")
        return detected_codec

    def _configured_decode_keyframes_only(self, source: VideoSource) -> bool:
        source_override = getattr(source, 'decode_keyframes_only', None)
        return (
            bool(getattr(self, 'decode_keyframes_only', DECODE_KEYFRAMES_ONLY))
            if source_override is None
            else bool(source_override)
        )

    def _software_full_frame_fallback_marker(
        self,
        source: VideoSource,
        decoder_type: str,
    ) -> dict:
        """Return the exact policy/mode snapshot that justified a fallback."""
        return {
            'source_url': source.source_url,
            'source_override': getattr(source, 'decode_keyframes_only', None),
            'effective_keyframes_only': self._configured_decode_keyframes_only(source),
            'decoder_type': decoder_type,
        }

    def _use_software_full_frame_fallback(
        self,
        source: VideoSource,
        decoder_type: str,
    ) -> bool:
        """Use a fallback only while its source policy and software mode are unchanged."""
        marker = self.software_full_frame_sources.get(source.id)
        if marker is None:
            return False

        expected_marker = self._software_full_frame_fallback_marker(
            source,
            decoder_type,
        )
        fallback_active = (
            decoder_type in {'ffmpeg_sw', 'ffmpeg'}
            and expected_marker['effective_keyframes_only']
            and marker == expected_marker
        )
        if not fallback_active:
            self.software_full_frame_sources.pop(source.id, None)
        return fallback_active

    @staticmethod
    def _source_config_signature(source: VideoSource):
        """Return the decoder-affecting source configuration snapshot."""
        effective_type = get_effective_source_type(source)
        return (
            source.source_code,
            source.source_url,
            int(source.source_decode_width),
            int(source.source_decode_height),
            int(source.source_fps),
            'raw'
            if effective_type == 'v4l2'
            else normalize_video_codec(
                getattr(source, 'source_codec', 'unknown'),
                allow_unknown=True,
            ),
            getattr(source, 'decode_keyframes_only', None),
            effective_type,
            str(getattr(source, 'source_config_json', None) or '{}'),
        )

    def _source_config_requires_reload(self, source: VideoSource) -> bool:
        process_info = self.running_processes.get(source.id)
        if process_info is None:
            return True
        process_signature = process_info.get('source_config_signature')
        current_signature = self._runtime_source_config_signature(source)
        if process_signature == current_signature:
            return False
        if process_signature and process_signature[-1] != current_signature[-1]:
            return True

        marker = get_matching_deferred_stream_switch(source)
        if marker is None or not process_signature:
            return True
        deferred_signature = list(current_signature)
        deferred_signature[1] = marker['active_url']
        # The active URL may have been probed after the marker was created.
        # Its runtime codec belongs to the old stream and must not trigger a
        # reload merely because the pending URL reset the DB codec to unknown.
        deferred_signature[5] = process_signature[5]
        return process_signature != tuple(deferred_signature)

    def _runtime_source_config_signature(
        self,
        source: VideoSource,
        *,
        source_url: Optional[str] = None,
        source_codec: Optional[str] = None,
    ):
        signature = list((
            *self._source_config_signature(source),
            self._configured_decode_keyframes_only(source),
            self._analysis_fps_for_source(source),
        ))
        if source_url is not None:
            signature[1] = source_url
        if source_codec is not None:
            signature[5] = (
                'raw'
                if str(source_codec).strip().lower() == 'raw'
                else normalize_video_codec(
                    source_codec,
                    allow_unknown=True,
                )
            )
        return tuple(signature)

    def _analysis_fps_for_source(self, source: VideoSource) -> int:
        config = getattr(self, 'video_decode_config', None) or VideoDecodeConfig()
        return config.analysis_fps_for_source(source.source_fps)

    def _clear_completed_analysis_restart(self):
        source_id = getattr(self, '_analysis_rate_restarting_source', None)
        if source_id is None:
            return
        buffer = self.buffers.get(source_id)
        if (
            source_id not in self.desired_source_ids
            or source_id in self.source_backoff
            or (buffer is not None and buffer.get_stats()['count'] > 0)
        ):
            self._analysis_rate_restarting_source = None

    @staticmethod
    def _build_decoder_args(
        source: VideoSource,
        *,
        stream_url: Optional[str] = None,
        analysis_fps: int,
        input_format: str,
        decoder_type: str = None,
        decode_keyframes_only: Optional[bool] = None,
        software_decode_keyframes_only: Optional[bool] = None,
        recording_enabled: bool = False,
        recording_fps: int = RECORDING_FPS,
    ):
        # Keep one-release compatibility for callers using the old software-only name.
        if software_decode_keyframes_only is not None:
            decode_keyframes_only = software_decode_keyframes_only
        if decode_keyframes_only is None:
            decode_keyframes_only = DECODE_KEYFRAMES_ONLY
        decoder_entry = os.path.join(APP_DIR, 'decoder_worker.py')
        effective_url = stream_url or source.source_url
        effective_type = get_effective_source_type(source)
        args = [
            sys.executable, '-u', decoder_entry,
            '--url', effective_url,
            '--source-id', str(source.id),
            '--decoder-type', decoder_type or ('v4l2' if effective_type == 'v4l2' else VIDEO_DECODER_TYPE),
            '--input-format', input_format,
            '--decoder-threads', str(FFMPEG_SW_DECODER_THREADS),
            '--decoder-output-queue-size', str(DECODER_OUTPUT_QUEUE_SIZE),
            '--decode-keyframes-only', 'true' if decode_keyframes_only else 'false',
            '--sample-mode', 'fps',
            '--analysis-fps', str(analysis_fps),
            '--recording-enabled', 'true' if recording_enabled else 'false',
            '--recording-fps', str(recording_fps),
            '--width', str(source.source_decode_width),
            '--height', str(source.source_decode_height),
            '--output-format', VIDEO_FRAME_PIXEL_FORMAT,
        ]
        if effective_type == 'v4l2':
            args.extend([
                '--stream-type', 'v4l2',
                '--source-config-json', str(getattr(source, 'source_config_json', None) or '{}'),
            ])
        return args

    def _release_source_runtime(self, source_id: int):
        if source_id in self.running_processes:
            process_info = self.running_processes[source_id]
            self._stop_process(process_info, wait_timeout=5.0)
            process = process_info.get('process')
            if process is not None:
                self.externally_reaped.pop(process.pid, None)
            del self.running_processes[source_id]

        if source_id in self.buffers:
            self.buffers[source_id].close()
            self.buffers[source_id].unlink()
            del self.buffers[source_id]

        if source_id in self.recording_buffers:
            self.recording_buffers[source_id].close()
            self.recording_buffers[source_id].unlink()
            del self.recording_buffers[source_id]

        self.hw_budget.release(source_id)
        self.source_decoder_mode.pop(source_id, None)
        self.source_stderr_tail.pop(source_id, None)
        self.source_start_times.pop(source_id, None)
        self.last_health_log_times.pop(source_id, None)

    def _finalize_source_stop(self, source: VideoSource):
        self._release_source_runtime(source.id)
        source.status = 'STOPPED'
        source.decoder_pid = None
        self._save_source(source, f'保存视频源停止状态:{source.id}')

    def _stop_source(self, source: VideoSource):
        print(f"  -> 正在停止视频源 ID {source.id}: {source.name}")

        self._stop_source_host(source.id)

        self._finalize_source_stop(source)

    def _rotation_has_decoder_capacity(self) -> bool:
        return (
            not self.rotation_config.enabled
            or len(self.running_processes)
            < self._rotation_effective_decoder_limit()
        )

    def _rotation_effective_decoder_limit(self) -> int:
        requested = max(1, int(self.rotation_config.batch_size))
        hw_budget = getattr(self, 'hw_budget', None)
        if hw_budget is None or not getattr(hw_budget, 'enabled', False):
            return requested

        hardware_slots = max(0, int(getattr(hw_budget, 'effective_slots', 0)))
        software_slots = 0
        if getattr(hw_budget, 'sw_fallback_enabled', False):
            configured_fallback = max(
                0,
                int(getattr(hw_budget, 'sw_fallback_max', 0)),
            )
            software_slots = configured_fallback or requested
        return max(1, min(requested, hardware_slots + software_slots))

    def _maybe_sync_mediamtx_paths(self, now: float):
        """周期性（约 60s）把 DB 中所有启用视频源同步到 MediaMTX，保证其重启后状态自愈。

        - MediaMTX 未启用/不可达时为 no-op。
        - 注册的是按需拉流路径(sourceOnDemand)，本身不触发拉流。
        """
        if now - self._last_mediamtx_sync_at < 60.0:
            return
        self._last_mediamtx_sync_at = now
        if not mediamtx_client.enabled or not mediamtx_client.is_available():
            return
        try:
            desired = {}
            sources = VideoSource.select().where(
                (VideoSource.enabled == True)
                & (VideoSource.source_code.is_null(False))
            )
            for source in sources:
                if not source.source_code:
                    continue
                source_url, _, _ = self._effective_source_input(source)
                if is_v4l2_source(source_url, getattr(source, 'source_type', None)):
                    continue
                desired[source.source_code] = source_url
        except Exception as exc:
            logger.warning(f"[Orchestrator] 读取视频源列表用于 MediaMTX 同步失败: {exc}")
            return

        # 注册/更新
        for code, url in desired.items():
            mediamtx_client.register_path(code, url)
        # 清理 DB 中已不存在的路径
        try:
            existing = set(mediamtx_client.list_path_names())
        except Exception:
            existing = set()
        for code in existing - set(desired.keys()):
            # 跳过 MediaMTX 内置/兜底路径
            if code in ('all_others', 'all', 'any', 'oproxy'):
                continue
            mediamtx_client.unregister_path(code)

    def _prioritize_rotation_source(self, source: VideoSource) -> None:
        """Move a manually requested source into the active rotation set."""
        if not self.rotation_config.enabled:
            return
        if source.id in self.rotation_batch_ids:
            self.desired_source_ids.add(source.id)
            return

        target_size = min(
            self._rotation_effective_decoder_limit(),
            len(self._rotation_candidate_ids()),
        )
        if len(self.rotation_batch_ids) >= target_size and self.rotation_batch_ids:
            # Prefer replacing the source that has already dwelled the longest.
            victim_id = min(
                self.rotation_batch_ids,
                key=lambda source_id: self.rotation_source_ready_at.get(
                    source_id, float('inf')
                ),
            )
            try:
                self._begin_rotation_drain(
                    VideoSource.get_by_id(victim_id),
                    f'手动优先启动视频源 {source.id}',
                )
            except VideoSource.DoesNotExist:
                pass
            self._remove_rotation_source(victim_id)
            self.desired_source_ids.discard(victim_id)

        self.rotation_batch_ids.append(source.id)
        self.desired_source_ids.add(source.id)
        self._sync_rotation_phase()

    def _process_manual_source_starts(self, licensed_source_ids) -> None:
        """Run durable manual requests before the normal throttled start queue."""
        for request in pending_source_starts():
            source_id = int(request.get('source_id') or 0)
            try:
                source = VideoSource.get_by_id(source_id)
            except VideoSource.DoesNotExist:
                finish_source_start(request, 'failed', '视频源不存在')
                continue

            if not source.enabled:
                finish_source_start(request, 'failed', '视频源未启用')
                continue
            if licensed_source_ids is not None and source.id not in licensed_source_ids:
                finish_source_start(
                    request,
                    'failed',
                    '视频源没有活动工作流或不在当前授权运行范围',
                )
                continue

            self._prioritize_rotation_source(source)
            if source.id not in self.desired_source_ids:
                finish_source_start(
                    request,
                    'failed',
                    '视频源当前不在可运行集合',
                )
                continue

            if source.status in {'STARTING', 'RUNNING'}:
                finish_source_start(request, 'started')
                continue
            if source.status == 'DRAINING' or not self._rotation_has_decoder_capacity():
                # Keep the request pending; it remains first in line after drain.
                continue
            if source.status == 'ERROR':
                self.source_backoff.pop(source.id, None)
                self._stop_source(source)
                source = VideoSource.get_by_id(source.id)
            if source.status != 'STOPPED':
                finish_source_start(
                    request,
                    'failed',
                    f'视频源当前状态不允许启动: {source.status}',
                )
                continue

            started = self._attempt_source_start(
                source,
                starting=self.rotation_config.enabled,
                trigger='manual',
            )
            if started:
                finish_source_start(request, 'started')
                self._log_health_event(
                    source,
                    'manual_start',
                    {
                        'request_id': request.get('request_id'),
                        'requested_by': request.get('requested_by'),
                    },
                )
            else:
                finish_source_start(
                    request,
                    'failed',
                    '解码器启动失败，请查看 decoder_failures.log 和视频源健康日志',
                )

    def manage_sources(self):
        self._poll_draining_sources()
        now = time.monotonic()
        self._refresh_recording_config(now)
        self._refresh_video_decode_config(now)
        self._maybe_sync_mediamtx_paths(now)
        self.license_entitlements = runtime_entitlements()
        licensed_source_ids = self.license_entitlements['source_ids']
        self.rotation_licensed_source_ids = licensed_source_ids
        self.desired_source_ids = self._update_rotation_schedule(now)
        if licensed_source_ids is not None:
            self.desired_source_ids &= licensed_source_ids

        # 手动请求优先于普通启动队列，并且不占用每轮自动启动数量。
        self._process_manual_source_starts(licensed_source_ids)

        # 启动限流:每个周期最多启动 SOURCE_MAX_CONCURRENT_STARTS 个源，
        # 防止批量启动时 ffprobe/硬解通道惊群
        started_this_tick = 0
        # 显式排序保证启动队列稳定；大批 STOPPED 源每轮只能启动少量时，
        # 不能依赖数据库未承诺的默认返回顺序，否则可能出现个别源长期排不到。
        stopped_sources = (
            VideoSource.select()
            .where(VideoSource.status == 'STOPPED')
            .order_by(VideoSource.id)
        )
        for source in stopped_sources:
            if started_this_tick >= SOURCE_MAX_CONCURRENT_STARTS:
                break
            if not self._rotation_has_decoder_capacity():
                # DRAINING 源仍保留解码器以完成告警后录；严格模式下等待其释放，
                # 不通过额外软解制造切批峰值。
                break
            if source.id not in self.desired_source_ids:
                continue
            if source.id in self.draining_sources:
                continue
            if self.rotation_config.enabled:
                self.rotation_source_launch_at.setdefault(source.id, now)
            if self._attempt_source_start(
                source,
                starting=self.rotation_config.enabled,
                trigger='scheduler',
            ):
                started_this_tick += 1

        self._clear_completed_analysis_restart()
        for source in VideoSource.select().where(
            VideoSource.status.in_(['STARTING', 'RUNNING'])
        ):
            if source.id in self.desired_source_ids:
                if self._source_config_requires_reload(source):
                    buffer = self.buffers.get(source.id)
                    changing_rate = (
                        buffer is not None and buffer.fps != self._analysis_fps_for_source(source)
                    )
                    if changing_rate and getattr(self, '_analysis_rate_restarting_source', None) is not None:
                        continue
                    logger.info(
                        '视频源 ID %s 运行配置已变化，正在重启接流解码进程',
                        source.id,
                    )
                    self._stop_source(source)
                    if changing_rate:
                        self._analysis_rate_restarting_source = source.id
                continue
            if self.rotation_config.enabled:
                self._begin_rotation_drain(source, '不在当前轮转批次')
            else:
                logger.info(f"视频源 ID {source.id} 被禁用，正在停止...")
                self._stop_source(source)

        # ERROR 状态的源:退避到期后回到 STOPPED 走正常启动流程
        error_sources = VideoSource.select().where(VideoSource.status == 'ERROR')
        for source in error_sources:
            if source.id not in self.desired_source_ids:
                self.source_backoff.pop(source.id, None)
                self._stop_source(source)
                continue
            retry_at = self.source_backoff.get(source.id, {}).get('next_retry_at', 0.0)
            if time.monotonic() < retry_at:
                continue  # 退避中
            logger.info(f"尝试重启异常视频源 {source.id}")
            self._stop_source(source)
            source.status = 'STOPPED'
            source.decoder_pid = None
            self._save_source(source, f'保存视频源异常恢复状态:{source.id}')

        # 健康检查
        running_sources = VideoSource.select().where(
            VideoSource.status.in_(['STARTING', 'RUNNING'])
        )
        for source in running_sources:
            if source.id in self.running_processes:
                need_reboot = False
                reboot_class = 'clean'
                exit_code = None

                # 检查1: 进程是否退出
                exit_code = self._get_process_exit_code(
                    self.running_processes[source.id]['process']
                )
                if exit_code is not None:
                    uptime = time.time() - self.source_start_times.get(
                        source.id, time.time()
                    )
                    if exit_code == SOFTWARE_DECODE_FALLBACK_EXIT_CODE:
                        self._switch_source_to_full_frame_software_decode(
                            source,
                            uptime,
                        )
                        continue
                    stderr_tail = list(self.source_stderr_tail.get(source.id, ()))
                    safe_stderr_tail = [
                        self._redact_decoder_failure_text(source, line)
                        for line in stderr_tail
                    ]
                    reboot_class = classify_decoder_failure(
                        exit_code, stderr_tail, uptime
                    )
                    logger.warning(
                        f"🚨 视频源 ID {source.id} 的解码器进程已退出 "
                        f"(退出码:{exit_code}, 分类:{reboot_class}, 存活:{uptime:.0f}s)，准备自动重启"
                    )
                    self._log_decoder_failure(
                        source,
                        'decoder_process_exit',
                        exit_code=exit_code,
                        fail_class=reboot_class,
                        uptime_seconds=round(uptime, 1),
                        decoder_type=self.running_processes[source.id].get(
                            'decoder_type', VIDEO_DECODER_TYPE
                        ),
                        stderr_tail=safe_stderr_tail,
                    )
                    self._log_health_event(
                        source=source,
                        event_type='process_exit',
                        details={
                            'exit_code': exit_code,
                            'fail_class': reboot_class,
                            'uptime_seconds': round(uptime, 1),
                            'stderr_tail': safe_stderr_tail[-20:],
                        },
                        severity='error'
                    )
                    # 长时间稳定运行后的退出视为一次全新失败，退避计数清零
                    if uptime > _STABLE_UPTIME_RESET_SECONDS:
                        self.source_backoff.pop(source.id, None)
                    if reboot_class == 'stream' or (
                        reboot_class == 'clean' and exit_code == 0
                    ):
                        self._activate_deferred_stream_switch(
                            source,
                            f'解码进程退出（{reboot_class}, code={exit_code}）',
                        )
                    need_reboot = True

                # 检查2: 健康状态检查（仅在启用且进程正常运行时）
                elif self.health_check_enabled and source.status == 'RUNNING':
                    is_healthy = self._check_source_health(source)

                    # 重新获取 source，因为 _check_source_health 可能修改了状态
                    source = VideoSource.get_by_id(source.id)

                    if not is_healthy or source.status == 'ERROR':
                        self._activate_deferred_stream_switch(
                            source,
                            '视频流健康检查失败',
                        )
                        need_reboot = True

                if need_reboot:
                    # 清理旧进程和资源，进入 ERROR + 退避状态
                    self._stop_source(source)
                    self._schedule_source_retry(
                        source, reboot_class, exit_code=exit_code
                    )
                    logger.debug(
                        f"✅ 视频源 ID {source.id} 已标记为ERROR，"
                        f"退避到期后自动重启"
                    )

        # 周期性维护:僵尸回收 + 硬解升档 + sw→hw 升级
        self._periodic_maintenance(now)

    def _periodic_maintenance(self, now: float):
        """僵尸回收与硬解预算维护（升档试探、软解源升级回硬解）。"""
        if now - self.last_zombie_reap_at >= 10.0:
            self.last_zombie_reap_at = now
            try:
                self._reap_zombie_children()
            except Exception as exc:
                logger.warning(f"僵尸子进程回收失败: {exc}")

        if not self.hw_budget.enabled:
            return
        if now - self.last_upgrade_check_at < HW_DECODE_UPGRADE_INTERVAL_SECONDS:
            return
        self.last_upgrade_check_at = now

        self.hw_budget.record_stable_success()

        # 软解兜底源:硬解槽位空闲时逐路升级回硬解（每轮最多一路，防抖动）
        sw_source_ids = [
            source_id
            for source_id, mode in self.source_decoder_mode.items()
            if mode == 'sw' and source_id in self.running_processes
        ]
        for source_id in sw_source_ids:
            if source_id not in self.desired_source_ids:
                continue
            if not self.hw_budget.try_acquire(source_id):
                continue
            try:
                source = VideoSource.get_by_id(source_id)
            except VideoSource.DoesNotExist:
                continue
            logger.info(f"视频源 {source_id} 硬解槽位可用，从软解升级为硬解")
            self._log_health_event(
                source=source,
                event_type='hw_upgrade',
                details={'from': SW_FALLBACK_DECODER_TYPE, 'to': VIDEO_DECODER_TYPE},
                severity='info',
            )
            self._stop_source(source)
            source.status = 'STOPPED'
            source.decoder_pid = None
            self._save_source(source, f'保存视频源硬解升级状态:{source.id}')
            break

    def _refresh_recording_config(self, now: float) -> None:
        if now - self.last_recording_config_refresh_at < 5.0:
            return
        self.last_recording_config_refresh_at = now
        updated = get_recording_storage_config()
        previous = self.recording_config
        if updated == previous:
            return

        self.recording_config = updated
        runtime_changed = (
            previous.recording_enabled,
            previous.pre_alert_seconds,
            previous.post_alert_seconds,
            previous.recording_fps,
            previous.stop_recording_percent,
        ) != (
            updated.recording_enabled,
            updated.pre_alert_seconds,
            updated.post_alert_seconds,
            updated.recording_fps,
            updated.stop_recording_percent,
        )
        logger.info(f"录像与存储配置已热更新: {updated.to_dict()}")
        if not runtime_changed:
            return

        # 录制缓冲区尺寸和 decoder/source-host 参数在进程创建时确定，
        # 因此配置变化时逐路安全重建；下一管理周期会按启动限流恢复。
        sources = list(VideoSource.select().where(
            VideoSource.status.in_(['STARTING', 'RUNNING', 'ERROR'])
        ))
        for source in sources:
            self._stop_source(source)

    def _refresh_video_decode_config(self, now: float) -> None:
        if (
            now - self.last_video_decode_config_refresh_at
            < VIDEO_DECODE_CONFIG_REFRESH_SECONDS
        ):
            return
        self.last_video_decode_config_refresh_at = now
        updated = get_video_decode_config()
        if updated == self.video_decode_config:
            return

        self.video_decode_config = updated
        self.decode_keyframes_only = updated.decode_keyframes_only
        logger.info(
            "视频解码配置已更新: decode_keyframes_only=%s, analysis_target_fps=%s",
            self.decode_keyframes_only,
            updated.analysis_target_fps,
        )
    
    def _start_source_host(
        self,
        source_id: int,
        workflows,
        shared_model_ids=None,
        local_model_ids=(),
    ):
        try:
            source = VideoSource.get_by_id(source_id)
        except VideoSource.DoesNotExist:
            logger.error(f"视频源 {source_id} 不存在，无法启动 source host")
            return False

        if source.status not in ('STARTING', 'RUNNING'):
            logger.warning(f"视频源 {source.name} (状态: {source.status}) 未运行，跳过启动 source host")
            return False

        logger.info(
            f"  -> 正在启动视频源宿主进程 Source={source_id}, "
            f"workflows={[workflow.id for workflow in workflows]}"
        )

        workflow_entry = os.path.join(APP_DIR, 'source_workflow_host.py')
        workflow_args = [
            sys.executable, '-u', workflow_entry,
            '--source-id', str(source_id)
        ]
        logger.debug(f"启动命令: {' '.join(workflow_args)}")

        try:
            workflow_p = subprocess.Popen(
                workflow_args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                bufsize=1,
                cwd=APP_DIR,
                env=self._source_host_inference_environment(),
            )

            ready_event = threading.Event()

            def handle_stdout_line(line: str):
                if line.startswith(VIDEO_ANALYSIS_STATUS_PREFIX):
                    status = json.loads(line[len(VIDEO_ANALYSIS_STATUS_PREFIX):])
                    host = self.workflow_hosts.get(source_id)
                    if host and host['process'] is workflow_p:
                        status['sampled_at'] = time.monotonic()
                        host['video_analysis'] = status
                    return True
                if line.strip() == f"SOURCE_HOST_READY:{source_id}":
                    ready_event.set()
                    self.inference_admission.mark_source_ready(source_id)
                    logger.info(f"Source host {source_id} 已完成检测就绪")

            # 启动输出读取线程
            log_label = f"SourceHost-{source_id}"
            stdout_reader = OutputReader(
                workflow_p,
                log_label,
                'stdout',
                on_line=handle_stdout_line,
            )
            stderr_reader = OutputReader(workflow_p, log_label, 'stderr')

            self.workflow_hosts[source_id] = {
                'process': workflow_p,
                'source_id': source_id,
                'workflow_ids': [workflow.id for workflow in workflows],
                'stdout_reader': stdout_reader,
                'stderr_reader': stderr_reader,
                'ready_event': ready_event,
                'oom_kill_count_at_start': read_cgroup_oom_kill_count(),
                'shared_model_ids': set(shared_model_ids or ()),
                'local_model_ids': tuple(local_model_ids or ()),
            }
            self.workflow_host_signatures[source_id] = build_workflow_signature(workflows)
            stdout_reader.start()
            stderr_reader.start()

            logger.debug(
                f"Source host {source_id} 已启动，PID: {workflow_p.pid}, "
                f"signature={self.workflow_host_signatures[source_id]}"
            )
            self.inference_admission.commit(
                source_id,
                shared_model_ids or (),
                local_model_ids=local_model_ids or (),
            )
            return True

        except Exception as e:
            logger.error(f"启动 Source host {source_id} 时发生异常: {e}", exc_info=True)
            return False

    def _stop_source_host(self, source_id: int):
        if source_id not in self.workflow_hosts:
            return

        logger.info(f"  -> 正在停止视频源宿主进程 Source={source_id}")
        process_info = self.workflow_hosts[source_id]
        host_wait_timeout = max(
            35.0,
            float(self.recording_config.post_alert_seconds) + 10.0,
        )
        self._stop_process(process_info, wait_timeout=host_wait_timeout)
        process = process_info.get('process')
        if process is not None:
            self.externally_reaped.pop(process.pid, None)
        del self.workflow_hosts[source_id]
        self.workflow_host_signatures.pop(source_id, None)
        self.inference_admission.release(source_id)
    
    def manage_workflows(self):
        active_groups = self._build_active_workflow_groups()
        entitlements = getattr(self, 'license_entitlements', None) or runtime_entitlements()
        licensed_algorithm_ids = entitlements['algorithm_ids']
        if licensed_algorithm_ids is not None:
            active_groups = {
                source_id: [
                    workflow
                    for workflow in workflows
                    if set(extract_algorithm_ids(workflow.data_dict)).issubset(
                        licensed_algorithm_ids
                    )
                ]
                for source_id, workflows in active_groups.items()
            }
            active_groups = {
                source_id: workflows
                for source_id, workflows in active_groups.items()
                if workflows
            }
        active_groups = {
            source_id: workflows
            for source_id, workflows in active_groups.items()
            if source_id in self.desired_source_ids
        }

        # source host 消费解码器创建的分析帧环形缓冲区，因此必须等
        # manage_sources() 将源推进到 STARTING/RUNNING 后再启动。这里要在
        # 推理准入之前过滤：否则大规模部署中，每个 STOPPED 源每轮都会执行
        # 模型/数据库查询和共享推理 stats RPC，最后才被 _start_source_host()
        # 拒绝，导致整个编排主循环长时间阻塞。
        #
        # 这不会把源从解码调度中移除。STOPPED 仍由 manage_sources() 管理，
        # 解码器启动后的下一轮会自动进入这里。
        runnable_source_ids = {
            source.id
            for source in VideoSource.select(VideoSource.id).where(
                VideoSource.status.in_(['STARTING', 'RUNNING'])
            )
        }
        active_groups = {
            source_id: workflows
            for source_id, workflows in active_groups.items()
            if source_id in runnable_source_ids
        }
        logger.debug(
            f"检测到 {sum(len(workflows) for workflows in active_groups.values())} 个激活工作流，"
            f"分布在 {len(active_groups)} 个视频源"
        )

        for source_id, workflows in active_groups.items():
            signature = build_workflow_signature(workflows)
            running_info = self.workflow_hosts.get(source_id)

            if running_info is None:
                allowed, shared_model_ids, local_model_ids = self._workflow_start_allowed(
                    source_id, workflows
                )
                if not allowed:
                    continue
                self._mark_rotation_batch_starting(source_id)
                self._start_source_host(
                    source_id,
                    workflows,
                    shared_model_ids=shared_model_ids,
                    local_model_ids=local_model_ids,
                )
                continue

            running_signature = self.workflow_host_signatures.get(source_id)
            if running_signature != signature:
                allowed, shared_model_ids, local_model_ids = self._workflow_start_allowed(
                    source_id, workflows
                )
                if not allowed:
                    continue
                logger.info(
                    f"🔄 Source {source_id} 的工作流集合已变更 "
                    f"({running_signature} -> {signature})，重启 source host"
                )
                self._stop_source_host(source_id)
                self._start_source_host(
                    source_id,
                    workflows,
                    shared_model_ids=shared_model_ids,
                    local_model_ids=local_model_ids,
                )
                self._mark_rotation_batch_starting(
                    source_id,
                    restart_deadline=True,
                )

        for source_id in list(self.workflow_hosts.keys()):
            if source_id not in active_groups:
                logger.info(f"Source {source_id} 已无激活工作流，停止 source host")
                self._stop_source_host(source_id)

        for source_id in list(self.workflow_hosts.keys()):
            process_info = self.workflow_hosts[source_id]
            exit_code = self._get_process_exit_code(process_info['process'])
            if exit_code is not None:
                current_oom_count = read_cgroup_oom_kill_count()
                oom_exit = (
                    exit_code == -signal.SIGKILL
                    and current_oom_count > process_info.get(
                        'oom_kill_count_at_start', current_oom_count
                    )
                )
                if oom_exit:
                    state = self.oom_circuit.record_oom(source_id)
                    logger.error(
                        f"Source host {source_id} 被 OOM killer 终止；"
                        f"failures={state.failures}, "
                        f"retry_at={state.next_retry_at:.1f}, "
                        f"circuit_open_until={state.circuit_open_until:.1f}"
                    )
                    try:
                        source = VideoSource.get_by_id(source_id)
                        self._log_health_event(
                            source,
                            'workflow_oom_circuit_open'
                            if state.circuit_open_until
                            else 'workflow_oom_backoff',
                            {
                                'exit_code': exit_code,
                                'oom_kill_count': current_oom_count,
                                'failures': state.failures,
                                'retry_at_monotonic': state.next_retry_at,
                                'circuit_open_until_monotonic': state.circuit_open_until,
                            },
                            severity='critical',
                        )
                    except VideoSource.DoesNotExist:
                        pass
                else:
                    logger.warning(
                        f"🚨 Source host {source_id} 的进程已退出 "
                        f"(退出码:{exit_code})，准备自动重启"
                    )
                try:
                    stdout, stderr = process_info['process'].communicate(timeout=1)
                    if stderr:
                        logger.error(f"Source host {source_id} 错误输出: {stderr}")
                except Exception:
                    pass

                self.externally_reaped.pop(process_info['process'].pid, None)
                del self.workflow_hosts[source_id]
                self.workflow_host_signatures.pop(source_id, None)
                self.inference_admission.release(source_id)
                self.oom_kill_count = max(self.oom_kill_count, current_oom_count)
                self._mark_rotation_batch_starting(source_id)
                logger.info(
                    f"✅ Source host {source_id} 已清理进程记录，"
                    f"{'等待 OOM 熔断器放行' if oom_exit else '将在下一轮管理循环中自动重启'}"
                )

    def run(self):
        print("🚀 编排器启动，开始动态管理视频源和工作流...")
        self.people_flow_dedup_worker.start()
        while True:
            now = time.monotonic()
            if now - self.last_algorithm_test_service_check_at >= 5.0:
                self.last_algorithm_test_service_check_at = now
                if not self.algorithm_test_service.ensure_running():
                    logger.error("Worker 算法测试服务重启失败")
            self._refresh_inference_resource_config(now)
            self.manage_sources()
            self.manage_workflows()
            self._refresh_inference_telemetry(now)
            self._publish_inference_resource_status(now)
            time.sleep(1)

    def stop(self):
        print("\n优雅地关闭所有正在运行的工作流和视频源...")
        for source_id in list(self.workflow_hosts.keys()):
            self._stop_source_host(source_id)

        for source_id, drain_info in list(self.draining_sources.items()):
            host_info = drain_info.get('host_info')
            if host_info:
                self._stop_process(host_info, wait_timeout=1.0)
            self.draining_sources.pop(source_id, None)

        for source in VideoSource.select().where(
            VideoSource.status.in_(['STARTING', 'RUNNING', 'DRAINING', 'ERROR'])
        ):
            self._stop_source(source)

        if getattr(self, 'people_flow_dedup_worker', None) is not None:
            self.people_flow_dedup_worker.stop()

        if self.shared_inference_service is not None:
            self.shared_inference_service.stop()

        self.algorithm_test_service.stop()
        
        db.close()
        print("所有工作流和视频源已停止。")


if __name__ == "__main__":
    orch = Orchestrator()
    signal.signal(signal.SIGINT, lambda s, f: orch.stop() or exit(0))
    signal.signal(signal.SIGTERM, lambda s, f: orch.stop() or exit(0))
    orch.run()
