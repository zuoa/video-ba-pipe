"""
按视频源聚合的工作流宿主进程。

一个 source 只启动一个 host，host 读取一次最新帧并在进程内依次驱动该 source
下所有激活工作流，避免为每个工作流重复起进程和重复读取 ring buffer。
"""
import argparse
import json
import contextlib
import os
import signal
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import resource_tracker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.runtime_threads import (
    apply_worker_thread_defaults,
    configure_opencv_threads,
)

# Must run before importing numpy/cv2/torch so OpenBLAS/OpenMP/OpenCV do not
# spawn N-core spin-waiting thread pools inside every source host process.
apply_worker_thread_defaults()

from app import logger
from app.config import (
    ANALYSIS_BUFFER_SECONDS,
    RESOURCE_PROFILING_ENABLED,
    SOURCE_HOST_WORKFLOW_NODE_WORKERS,
    VIDEO_FRAME_PIXEL_FORMAT,
    WORKFLOW_ZERO_COPY_FRAMES,
    SOURCE_ROTATION_STARTUP_TIMEOUT_SECONDS,
    DETECTION_SNAPSHOT_SAVE_PATH,
)
from app.core.database_models import (
    VideoSource,
    Workflow,
    close_database_connection,
    db,
)
from app.core.frame_utils import SharedFrameView
from app.core.ringbuffer import VideoRingBuffer
from app.core.video_decode_config import VIDEO_ANALYSIS_SAMPLE_SECONDS, VIDEO_ANALYSIS_STATUS_PREFIX
from app.core.workflow_debug_log import (
    close_workflow_debug_handle,
    flush_workflow_debug,
    install_workflow_debug_log_handler,
    is_workflow_debugging,
    workflow_debug_context,
)
from app.core.workflow_executor import WorkflowExecutor
from app.core.workflow_runtime import extract_source_id_from_workflow_data


WORKFLOW_RETRY_INTERVAL_SECONDS = 30
WORKFLOW_MAX_CONSECUTIVE_ERRORS = 10
BUFFER_CONNECT_MAX_RETRIES = 10
BUFFER_CONNECT_RETRY_INTERVAL_SECONDS = 1.0
RUNNER_CLEANUP_WAIT_TIMEOUT_SECONDS = 5.0
FRAME_POLL_INTERVAL_SECONDS = 0.01


class WorkflowRunner:
    def __init__(
        self,
        workflow,
        executor: WorkflowExecutor,
        node_executor=None,
        max_consecutive_errors: int = WORKFLOW_MAX_CONSECUTIVE_ERRORS,
        source_code: str = None,
    ):
        self.workflow = workflow
        self.workflow_id = workflow.id
        self.executor = executor
        self.node_executor = node_executor
        self.max_consecutive_errors = max_consecutive_errors
        self.source_code = source_code
        self._condition = threading.Condition()
        self._pending_frame = None
        self._pending_timestamp = None
        self._pending_frame_view = None
        self._pending_shm_ref = None
        self._failure = None
        self._running = True
        self._consecutive_errors = 0
        self._completed_frames = 0
        self._fps_sample_at = time.monotonic()
        self._latency_samples = deque(maxlen=256) if RESOURCE_PROFILING_ENABLED else None
        self._thread = threading.Thread(
            target=self._run,
            name=f"workflow-runner-{self.workflow_id}",
            daemon=True,
        )

    def start(self):
        self._thread.start()

    def submit_frame(
        self,
        frame_nv12,
        frame_timestamp: float,
        shared_frame_view=None,
        shm_frame_ref=None,
    ):
        with self._condition:
            if not self._running:
                return
            self._pending_frame = frame_nv12
            self._pending_timestamp = frame_timestamp
            self._pending_frame_view = shared_frame_view
            self._pending_shm_ref = shm_frame_ref
            self._condition.notify()

    def pop_failure(self):
        with self._condition:
            failure = self._failure
            self._failure = None
            return failure

    def sample_analysis(self, now: float) -> dict:
        with self._condition:
            fps = self._completed_frames / max(now - self._fps_sample_at, 0.001)
            self._fps_sample_at = now
            self._completed_frames = 0
            sample = {'id': self.workflow_id, 'name': self.workflow.name, 'fps': round(fps, 2)}
            if self._latency_samples is not None:
                sample['latency_samples_ms'] = list(self._latency_samples)
                self._latency_samples.clear()
        return sample

    def stop(self):
        with self._condition:
            self._running = False
            self._pending_frame = None
            self._pending_timestamp = None
            self._pending_frame_view = None
            self._pending_shm_ref = None
            self._condition.notify_all()
        self.executor.stop()

    def join(self, timeout=None):
        self._thread.join(timeout=timeout)

    def is_alive(self):
        return self._thread.is_alive()

    def cleanup(self, stop_first: bool = True, wait_timeout: float = RUNNER_CLEANUP_WAIT_TIMEOUT_SECONDS):
        if stop_first:
            self.stop()

        self.join(timeout=wait_timeout)
        if self.is_alive():
            logger.warning(
                f"[SourceHost:{self.workflow_id}] runner 在线程未退出时跳过 cleanup，"
                f"避免与正在执行的工作流竞争资源"
            )
            return False

        self.executor.cleanup()
        close_workflow_debug_handle(self.workflow_id)
        return True

    def _run(self):
        while True:
            with self._condition:
                while self._running and self._pending_frame is None:
                    self._condition.wait(timeout=1.0)

                if not self._running:
                    return

                frame_nv12 = self._pending_frame
                frame_timestamp = self._pending_timestamp
                frame_view = self._pending_frame_view
                shm_ref = self._pending_shm_ref
                self._pending_frame = None
                self._pending_timestamp = None
                self._pending_frame_view = None
                self._pending_shm_ref = None

            debug_active = is_workflow_debugging(self.workflow_id)
            debug_cm = (
                workflow_debug_context(self.workflow_id, frame_ts=frame_timestamp)
                if debug_active
                else contextlib.nullcontext()
            )
            with debug_cm:
                try:
                    started_at = time.perf_counter()
                    completed = self.executor.run_once(
                        frame_nv12,
                        frame_timestamp,
                        executor=self.node_executor,
                        source_code=self.source_code,
                        shared_frame_view=frame_view,
                        shm_frame_ref=shm_ref,
                    )
                    if completed is not False:
                        with self._condition:
                            self._completed_frames += 1
                            if self._latency_samples is not None:
                                self._latency_samples.append((
                                    round((time.perf_counter() - started_at) * 1000, 2),
                                    round((time.time() - frame_timestamp) * 1000, 2),
                                ))
                    self._consecutive_errors = 0
                except Exception as exc:
                    self._consecutive_errors += 1
                    logger.warning(
                        f"[SourceHost:{self.workflow_id}] 单帧执行失败 "
                        f"({self._consecutive_errors}/{self.max_consecutive_errors}): {exc}",
                        exc_info=(type(exc), exc, exc.__traceback__),
                    )
                    if self._consecutive_errors < self.max_consecutive_errors:
                        continue

                    with self._condition:
                        self._failure = exc
                        self._running = False
                    self.executor.stop()
                    return
                finally:
                    if debug_active:
                        flush_workflow_debug(self.workflow_id)
                    # Peewee stores one connection per thread. Runner threads live
                    # for the lifetime of a workflow, so leaving an on-demand
                    # connection attached here eventually exhausts PostgreSQL as
                    # more workflows reach a database-backed node.
                    if not db.is_closed():
                        close_database_connection(db)


class SourceWorkflowHost:
    def __init__(self, source_id: int):
        self.source_id = int(source_id)
        self.running = True
        try:
            self.source = VideoSource.get_by_id(self.source_id)
        finally:
            close_database_connection(db)
        self.buffer = None
        self.runners = {}
        self.workflows = {}
        self.failed_workflows = {}
        self.ready_announced = False
        self.last_frame_timestamp = None
        self._poll_interval_seconds = FRAME_POLL_INTERVAL_SECONDS
        self._analysis_report_at = time.monotonic()
        self.node_executor = None
        if SOURCE_HOST_WORKFLOW_NODE_WORKERS > 0:
            self.node_executor = ThreadPoolExecutor(
                max_workers=SOURCE_HOST_WORKFLOW_NODE_WORKERS,
                thread_name_prefix=f"source-{self.source_id}-node",
            )

    def _load_workflows(self):
        workflows = []
        try:
            for workflow in Workflow.select().where(
                (Workflow.is_active == True) & (Workflow.is_template == False)
            ):
                workflow_data = workflow.data_dict
                if extract_source_id_from_workflow_data(workflow_data) != self.source_id:
                    continue
                workflows.append(workflow)
        finally:
            close_database_connection(db)

        return workflows

    def _schedule_workflow_retry(self, workflow, error, delay_seconds=WORKFLOW_RETRY_INTERVAL_SECONDS):
        workflow_id = workflow.id
        self.failed_workflows[workflow_id] = {
            'workflow': workflow,
            'next_retry_at': time.time() + delay_seconds,
            'last_error': str(error),
        }
        logger.warning(
            f"[SourceHost:{self.source_id}] 工作流 {workflow_id} 已隔离，"
            f"{delay_seconds}s 后重试，原因: {error}"
        )

    def _activate_workflow(self, workflow):
        workflow_id = workflow.id
        debug_active = is_workflow_debugging(workflow_id)
        debug_cm = (
            workflow_debug_context(workflow_id)
            if debug_active
            else contextlib.nullcontext()
        )
        with debug_cm:
            try:
                executor = WorkflowExecutor(workflow_id)
            except Exception as exc:
                self._schedule_workflow_retry(workflow, exc)
                return False
            finally:
                if debug_active:
                    flush_workflow_debug(workflow_id)
                close_database_connection(db)

        runner = WorkflowRunner(
            workflow,
            executor,
            node_executor=self.node_executor,
            source_code=self.source.source_code,
        )
        runner.start()
        self.runners[workflow_id] = runner
        self.failed_workflows.pop(workflow_id, None)
        logger.info(f"[SourceHost:{self.source_id}] 工作流 {workflow_id} 已加载")
        return True

    def _retry_failed_workflows(self):
        if not self.failed_workflows:
            return

        now = time.time()
        for workflow_id, failed_info in list(self.failed_workflows.items()):
            if failed_info['next_retry_at'] > now:
                continue

            workflow = failed_info['workflow']
            logger.info(
                f"[SourceHost:{self.source_id}] 重试加载工作流 {workflow_id}，"
                f"上次错误: {failed_info['last_error']}"
            )
            self._activate_workflow(workflow)

    def _setup_buffer(self):
        last_error = None
        for attempt in range(1, BUFFER_CONNECT_MAX_RETRIES + 1):
            try:
                self.buffer = VideoRingBuffer(
                    name=self.source.analysis_buffer_name,
                    create=False,
                    width=self.source.source_decode_width,
                    height=self.source.source_decode_height,
                    pixel_format=VIDEO_FRAME_PIXEL_FORMAT,
                    fps=None,
                    duration_seconds=ANALYSIS_BUFFER_SECONDS,
                )
                break
            except FileNotFoundError as exc:
                last_error = exc
                if attempt < BUFFER_CONNECT_MAX_RETRIES:
                    logger.warning(
                        f"[SourceHost:{self.source_id}] 尝试 {attempt}/{BUFFER_CONNECT_MAX_RETRIES}: "
                        f"分析缓冲区 /{self.source.analysis_buffer_name} 尚未就绪，"
                        f"等待 {BUFFER_CONNECT_RETRY_INTERVAL_SECONDS} 秒后重试..."
                    )
                    time.sleep(BUFFER_CONNECT_RETRY_INTERVAL_SECONDS)
                else:
                    logger.error(
                        f"[SourceHost:{self.source_id}] 无法连接分析缓冲区 "
                        f"/{self.source.analysis_buffer_name}"
                    )
                    raise

        if self.buffer is None and last_error is not None:
            raise last_error

        shm_name = self.source.analysis_buffer_name if os.name == 'nt' else f"/{self.source.analysis_buffer_name}"
        resource_tracker.unregister(shm_name, 'shared_memory')
        self._poll_interval_seconds = min(FRAME_POLL_INTERVAL_SECONDS, 0.25 / self.buffer.fps)

    def _setup_executors(self):
        workflows = self._load_workflows()
        if not workflows:
            logger.warning(
                f"[SourceHost:{self.source_id}] 当前没有激活工作流，宿主进程将退出"
            )
            self.running = False
            return

        self.workflows = {workflow.id: workflow for workflow in workflows}
        for workflow in workflows:
            self._activate_workflow(workflow)

        logger.info(
            f"[SourceHost:{self.source_id}] 已加载 {len(self.runners)} 个工作流, "
            f"失败 {len(self.failed_workflows)} 个: active={sorted(self.runners.keys())}, "
            f"failed={sorted(self.failed_workflows.keys())}"
        )

    def _collect_runner_failures(self):
        for workflow_id, runner in list(self.runners.items()):
            failure = runner.pop_failure()
            if failure is None:
                continue

            logger.error(
                f"[SourceHost:{self.source_id}] 工作流 {workflow_id} 后台执行失败: {failure}",
                exc_info=(type(failure), failure, failure.__traceback__),
            )
            workflow = self.workflows.get(workflow_id)
            runner.cleanup(stop_first=False)
            del self.runners[workflow_id]
            if workflow is not None:
                self._schedule_workflow_retry(workflow, failure)

    def setup(self):
        install_workflow_debug_log_handler()
        self._setup_buffer()
        self._wait_for_first_frame()
        self._setup_executors()
        self._announce_ready_if_runnable()

    def _announce_ready_if_runnable(self):
        if self.ready_announced or not self.running or not self.runners:
            return False
        print(f"SOURCE_HOST_READY:{self.source_id}", flush=True)
        self.ready_announced = True
        return True

    def _wait_for_first_frame(self):
        deadline = time.monotonic() + SOURCE_ROTATION_STARTUP_TIMEOUT_SECONDS
        while self.running and time.monotonic() < deadline:
            if self.buffer.peek_with_timestamp(-1) is not None:
                return
            time.sleep(0.05)
        if not self.running:
            raise RuntimeError("source host 在检测就绪前收到停止信号")
        raise TimeoutError(
            f"视频源 {self.source_id} 在 {SOURCE_ROTATION_STARTUP_TIMEOUT_SECONDS}s 内没有首帧"
        )

    def _report_analysis_fps(self):
        now = time.monotonic()
        if now - self._analysis_report_at < VIDEO_ANALYSIS_SAMPLE_SECONDS:
            return
        self._analysis_report_at = now
        payload = {
            'source_id': self.source_id,
            'source_name': self.source.name,
            'target_fps': self.buffer.fps,
            'buffer_bytes': self.buffer.total_size,
            'workflows': [
                runner.sample_analysis(now) for runner in self.runners.values()
            ],
        }
        print(VIDEO_ANALYSIS_STATUS_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)

    def run(self):
        if not self.running:
            return

        logger.info(
            f"[SourceHost:{self.source_id}] 宿主进程启动，"
            f"source={self.source.name}, workflows={sorted(self.runners.keys())}"
        )

        while self.running:
            try:
                self._retry_failed_workflows()
                self._collect_runner_failures()
                self._announce_ready_if_runnable()
                self._report_analysis_fps()

                if not self.runners:
                    if self.failed_workflows:
                        time.sleep(1.0)
                        continue
                    logger.warning(f"[SourceHost:{self.source_id}] 无可运行工作流，宿主进程退出")
                    break

                peek_result = self.buffer.peek_if_newer_with_timestamp(
                    self.last_frame_timestamp,
                    -1,
                    copy=not WORKFLOW_ZERO_COPY_FRAMES,
                )
                if peek_result is None:
                    time.sleep(self._poll_interval_seconds)
                    continue

                frame_nv12, frame_timestamp = peek_result
                self.last_frame_timestamp = frame_timestamp
                frame_view = SharedFrameView(
                    frame_nv12,
                    pixel_format=self.buffer.pixel_format,
                    width=self.buffer.width,
                    height=self.buffer.height,
                )

                for workflow_id, runner in list(self.runners.items()):
                    if not self.running:
                        break
                    runner.submit_frame(
                        frame_nv12,
                        frame_timestamp,
                        shared_frame_view=frame_view,
                    )

            except KeyboardInterrupt:
                logger.info(f"[SourceHost:{self.source_id}] 收到中断信号，准备退出")
                break
            except Exception as exc:
                logger.error(
                    f"[SourceHost:{self.source_id}] 主循环异常: {exc}",
                    exc_info=True,
                )
                self.running = False
                break

    def cleanup(self):
        # 先同时停止全部 runner，避免清理第一个工作流时其他工作流继续产生告警。
        for runner in self.runners.values():
            runner.stop()
        for runner in self.runners.values():
            runner.join(timeout=RUNNER_CLEANUP_WAIT_TIMEOUT_SECONDS)
        for runner in self.runners.values():
            if not runner.is_alive():
                runner.executor.begin_drain()

        for workflow_id, runner in list(self.runners.items()):
            try:
                runner.cleanup(stop_first=False)
            except Exception as exc:
                logger.error(
                    f"[SourceHost:{self.source_id}] 清理工作流 {workflow_id} 失败: {exc}",
                    exc_info=True,
                )

        self.runners.clear()
        self.failed_workflows.clear()
        self.workflows.clear()

        if self.buffer is not None:
            try:
                self.buffer.close()
            except Exception as exc:
                logger.error(
                    f"[SourceHost:{self.source_id}] 关闭分析缓冲区失败: {exc}",
                    exc_info=True,
                )
            self.buffer = None

        if self.node_executor is not None:
            try:
                self.node_executor.shutdown(wait=False, cancel_futures=True)
            except Exception as exc:
                logger.error(
                    f"[SourceHost:{self.source_id}] 关闭节点并行线程池失败: {exc}",
                    exc_info=True,
                )
            self.node_executor = None

        # 源 host 停止后删除「最新检测帧」快照，让前端干净地回退到原始快照。
        try:
            code = self.source.source_code
            safe_code = "".join(c for c in str(code) if c not in ('/', '\\', '\x00')).strip()
            if safe_code:
                snap = os.path.join(DETECTION_SNAPSHOT_SAVE_PATH, f"{safe_code}.jpg")
                if os.path.exists(snap):
                    os.remove(snap)
        except Exception as exc:
            logger.debug(f"[SourceHost:{self.source_id}] 清理检测帧快照失败（忽略）: {exc}")

    def signal_handler(self, signum, frame):
        logger.info(f"[SourceHost:{self.source_id}] 收到信号 {signum}，准备停止")
        self.running = False


def main(args):
    configure_opencv_threads()
    host = SourceWorkflowHost(args.source_id)
    signal.signal(signal.SIGINT, host.signal_handler)
    signal.signal(signal.SIGTERM, host.signal_handler)

    try:
        host.setup()
        host.run()
    finally:
        try:
            host.cleanup()
        finally:
            close_database_connection(db)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-id', required=True, type=int, help='视频源 ID')
    main(parser.parse_args())
