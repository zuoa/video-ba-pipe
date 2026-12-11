"""Worker-local algorithm test server, client, and lifecycle controller."""

from __future__ import annotations

import hmac
import json
import multiprocessing
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Tuple
from urllib.parse import urlsplit

import requests

from app import logger
from app.config import (
    ALGORITHM_TEST_MAX_IMAGE_BYTES,
    ALGORITHM_TEST_QUEUE_SIZE,
    ALGORITHM_TEST_TIMEOUT_SECONDS,
    ALGORITHM_TEST_WORKER_HOST,
    ALGORITHM_TEST_WORKER_PORT,
    ALGORITHM_TEST_WORKER_TOKEN,
    ALGORITHM_TEST_WORKER_URL,
    ANALYSIS_BUFFER_SECONDS,
    APP_DIR,
    VIDEO_FRAME_PIXEL_FORMAT,
)


_SOURCE_HEALTH_PATH = re.compile(r"^/v1/video-sources/([1-9][0-9]*)/health$")
# Workflow video replay can outlast a single inference, while the API still needs time to save results.
_WORKFLOW_TEST_TIMEOUT_SECONDS = max(
    1.0, float(os.getenv("WEB_REQUEST_TIMEOUT_SECONDS") or "1800") - 10,
)


def _test_job_timeout(job: Dict[str, Any], algorithm_timeout: float) -> float:
    if job.get("kind") == "workflow":
        return _WORKFLOW_TEST_TIMEOUT_SECONDS
    return algorithm_timeout


def _untrack_attached_shared_memory(buffer) -> None:
    """Prevent this observer process from unlinking worker-owned shared memory."""
    try:
        from multiprocessing import resource_tracker

        name = buffer.shm.name if os.name == "nt" else f"/{buffer.shm.name}"
        resource_tracker.unregister(name, "shared_memory")
    except Exception:
        # The tracker is an implementation detail and differs across Python
        # versions. Failure to unregister must not make a health probe fail.
        pass


def collect_source_health(source_id: int) -> Tuple[Dict[str, Any], int]:
    """Read a source's live ring-buffer health inside the worker container."""
    from app.core.database_models import VideoSource
    from app.core.ringbuffer import VideoRingBuffer

    try:
        source = VideoSource.get_by_id(source_id)
    except VideoSource.DoesNotExist:
        return {"success": False, "error": "视频源不存在"}, 404

    payload = {
        "success": True,
        "source_id": source.id,
        "name": source.name,
        "status": source.status,
        "enabled": source.enabled,
        "probed_at": time.time(),
    }
    buffer = None
    try:
        buffer = VideoRingBuffer(
            name=source.analysis_buffer_name,
            create=False,
            width=source.source_decode_width,
            height=source.source_decode_height,
            pixel_format=VIDEO_FRAME_PIXEL_FORMAT,
            fps=None,
            duration_seconds=ANALYSIS_BUFFER_SECONDS,
        )
        _untrack_attached_shared_memory(buffer)
        payload.update(buffer.get_health_status())
        payload["health_state"] = (
            "healthy" if payload.get("is_healthy") else "unhealthy"
        )
        return payload, 200
    except FileNotFoundError:
        # A missing buffer is expected while a source is stopped or still being
        # admitted. Only claim an actual fault for a source that says it is
        # already running (or is explicitly in ERROR).
        status = str(source.status or "UNKNOWN").upper()
        if status in {"STOPPED", "STARTING", "DRAINING"}:
            payload.update(
                {
                    "is_healthy": None,
                    "health_state": "inactive" if status == "STOPPED" else "pending",
                    "error": None,
                }
            )
        else:
            payload.update(
                {
                    "is_healthy": False,
                    "health_state": "unhealthy",
                    "error": "运行缓冲区不存在",
                }
            )
        return payload, 200
    except Exception as exc:
        logger.warning("读取视频源 %s 实时健康状态失败: %s", source_id, exc)
        payload.update(
            {
                "is_healthy": False,
                "health_state": "unavailable",
                "error": f"健康状态读取失败: {exc}",
            }
        )
        return payload, 200
    finally:
        if buffer is not None:
            buffer.close()


def _job_process_main(job: Dict[str, Any], result_queue) -> None:
    from app.core.algorithm_test_execution import (
        AlgorithmTestInputError,
        execute_algorithm_test_job,
    )
    from app.core.database_models import db

    try:
        db.connect(reuse_if_open=True)
        result_queue.put({"status": 200, "body": execute_algorithm_test_job(job)})
    except AlgorithmTestInputError as exc:
        result_queue.put(
            {"status": exc.status_code, "body": {"success": False, "error": str(exc)}}
        )
    except Exception as exc:
        logger.exception("Worker 算法测试执行失败")
        result_queue.put(
            {
                "status": 500,
                "body": {"success": False, "error": f"测试失败: {exc}"},
            }
        )
    finally:
        if not db.is_closed():
            db.close()


def _runtime_capabilities_process_main(result_queue) -> None:
    """Probe heavyweight runtimes without retaining them in the server."""
    try:
        from app.core.face_inference import runtime_capabilities
        from app.core.ocr_runtime import ocr_runtime_payload
        from app.version import get_app_version

        result_queue.put(
            {
                "status": 200,
                "body": {
                    "success": True,
                    "app_version": get_app_version(),
                    "face": runtime_capabilities(),
                    "ocr": ocr_runtime_payload(),
                },
            },
        )
    except Exception as exc:
        logger.exception("Worker 运行时能力探测失败")
        result_queue.put(
            {
                "status": 500,
                "body": {"success": False, "error": f"能力探测失败: {exc}"},
            }
        )


class AlgorithmTestJobRunner:
    """Admit a bounded number of requests and execute exactly one at a time."""

    def __init__(self, *, queue_size: int, timeout_seconds: float):
        self.timeout_seconds = float(timeout_seconds)
        self._capacity = threading.BoundedSemaphore(max(1, int(queue_size) + 1))
        self._execution_lock = threading.Lock()
        self._process_lock = threading.Lock()
        self._active_process = None
        self._capability_process = None
        self._runtime_capabilities_cache = None
        self._capability_lock = threading.Lock()
        self._closed = False
        self._mp_context = multiprocessing.get_context("spawn")

    def _stop_process(self, process) -> None:
        if process is None or not process.is_alive():
            return
        process.terminate()
        process.join(timeout=3)
        if process.is_alive():
            process.kill()
            process.join(timeout=2)

    def run(self, job: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
        if self._closed:
            return {"success": False, "error": "推理 Worker 正在关闭"}, 503
        if not self._capacity.acquire(blocking=False):
            return {
                "success": False,
                "error": "算法测试队列已满，请稍后重试",
            }, 429

        deadline = time.monotonic() + _test_job_timeout(job, self.timeout_seconds)
        acquired_execution = False
        result_queue = None
        process = None
        try:
            remaining = deadline - time.monotonic()
            acquired_execution = self._execution_lock.acquire(
                timeout=max(0.0, min(remaining, self.timeout_seconds))
            )
            if not acquired_execution:
                return {"success": False, "error": "算法测试等待超时"}, 504
            if self._closed:
                return {"success": False, "error": "推理 Worker 正在关闭"}, 503

            result_queue = self._mp_context.Queue(maxsize=1)
            process = self._mp_context.Process(
                target=_job_process_main,
                args=(job, result_queue),
                name="algorithm-test-job",
            )
            with self._process_lock:
                self._active_process = process
            process.start()

            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._stop_process(process)
                    return {"success": False, "error": "算法测试执行超时"}, 504
                try:
                    response = result_queue.get(timeout=min(0.2, remaining))
                    process.join(timeout=2)
                    if process.is_alive():
                        self._stop_process(process)
                    return response["body"], int(response["status"])
                except queue.Empty:
                    if not process.is_alive():
                        process.join(timeout=1)
                        return {
                            "success": False,
                            "error": f"算法测试进程异常退出，退出码: {process.exitcode}",
                        }, 500
        except Exception as exc:
            self._stop_process(process)
            logger.exception("Worker 算法测试调度失败")
            return {"success": False, "error": f"测试调度失败: {exc}"}, 500
        finally:
            with self._process_lock:
                if self._active_process is process:
                    self._active_process = None
            if result_queue is not None:
                result_queue.close()
                result_queue.join_thread()
            if acquired_execution:
                self._execution_lock.release()
            self._capacity.release()

    def close(self) -> None:
        self._closed = True
        with self._process_lock:
            process = self._active_process
            capability_process = self._capability_process
        self._stop_process(process)
        self._stop_process(capability_process)

    def runtime_capabilities(self) -> Tuple[Dict[str, Any], int]:
        """Return a cached probe produced by a disposable child process."""
        with self._capability_lock:
            if self._runtime_capabilities_cache is not None:
                return dict(self._runtime_capabilities_cache), 200
            if self._closed:
                return {"success": False, "error": "推理 Worker 正在关闭"}, 503

            result_queue = self._mp_context.Queue(maxsize=1)
            process = self._mp_context.Process(
                target=_runtime_capabilities_process_main,
                args=(result_queue,),
                name="runtime-capability-probe",
            )
            with self._process_lock:
                self._capability_process = process
            try:
                process.start()
                deadline = time.monotonic() + 60
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self._stop_process(process)
                        return {"success": False, "error": "运行时能力探测超时"}, 504
                    try:
                        response = result_queue.get(timeout=min(0.2, remaining))
                        break
                    except queue.Empty:
                        if not process.is_alive():
                            process.join(timeout=1)
                            return {
                                "success": False,
                                "error": (
                                    "运行时能力探测进程异常退出，退出码: "
                                    f"{process.exitcode}"
                                ),
                            }, 500
                process.join(timeout=2)
                if process.is_alive():
                    self._stop_process(process)
                body = response.get("body") or {}
                status = int(response.get("status") or 500)
                if (
                    status == 200
                    and isinstance(body.get("face"), dict)
                    and isinstance(body.get("ocr"), dict)
                ):
                    self._runtime_capabilities_cache = dict(body)
                return body, status
            except Exception as exc:
                self._stop_process(process)
                logger.exception("Worker 人脸运行时能力调度失败")
                return {"success": False, "error": f"能力探测失败: {exc}"}, 500
            finally:
                with self._process_lock:
                    if self._capability_process is process:
                        self._capability_process = None
                result_queue.close()
                result_queue.join_thread()


class _AlgorithmTestHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, runner: AlgorithmTestJobRunner):
        super().__init__(address, _AlgorithmTestRequestHandler)
        self.runner = runner


class _AlgorithmTestRequestHandler(BaseHTTPRequestHandler):
    server: _AlgorithmTestHttpServer

    def log_message(self, message: str, *args) -> None:
        logger.debug("Algorithm test service: " + message, *args)

    def _write_json(self, status: int, body: Dict[str, Any]) -> None:
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _authorized(self) -> bool:
        supplied = self.headers.get("X-Algorithm-Test-Token", "")
        return hmac.compare_digest(supplied, ALGORITHM_TEST_WORKER_TOKEN)

    def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
        if not self._authorized():
            self._write_json(401, {"success": False, "error": "内部鉴权失败"})
            return
        source_health_match = _SOURCE_HEALTH_PATH.fullmatch(self.path)
        if source_health_match:
            body, status = collect_source_health(int(source_health_match.group(1)))
            self._write_json(status, body)
            return
        if self.path == "/v1/capabilities/runtime":
            body, status = self.server.runner.runtime_capabilities()
            self._write_json(status, body)
            return
        if self.path == "/v1/metrics/accelerators":
            from app.core.system_metrics import collect_accelerator_metrics

            self._write_json(
                200,
                {
                    "success": True,
                    "data": collect_accelerator_metrics(),
                },
            )
            return
        if self.path == "/v1/video-sources/local-devices":
            from app.core.v4l2_device import discover_v4l2_devices

            self._write_json(
                200,
                {
                    "success": True,
                    "devices": discover_v4l2_devices(),
                },
            )
            return
        if self.path != "/health":
            self._write_json(404, {"success": False, "error": "接口不存在"})
            return
        from app.version import get_app_version

        self._write_json(
            200,
            {
                "success": True,
                "status": "ready",
                "app_version": get_app_version(),
            },
        )

    def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
        if not self._authorized():
            self._write_json(401, {"success": False, "error": "内部鉴权失败"})
            return
        if self.path == "/v1/video-sources/local-devices/probe":
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                content_length = 0
            if content_length <= 0 or content_length > 65536:
                self._write_json(400, {"success": False, "error": "请求内容无效"})
                return
            try:
                payload = json.loads(self.rfile.read(content_length))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._write_json(400, {"success": False, "error": "请求格式不正确"})
                return
            if not isinstance(payload, dict) or not payload.get("path"):
                self._write_json(400, {"success": False, "error": "缺少设备路径 path"})
                return
            from app.core.v4l2_device import probe_v4l2_device

            try:
                result = probe_v4l2_device(str(payload["path"]))
            except ValueError as exc:
                self._write_json(400, {"success": False, "error": str(exc)})
                return
            self._write_json(200 if result.get("success") else 400, result)
            return
        if self.path != "/v1/tests":
            self._write_json(404, {"success": False, "error": "接口不存在"})
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = 0
        max_payload_bytes = int(ALGORITHM_TEST_MAX_IMAGE_BYTES * 1.5) + 1024 * 1024
        if content_length <= 0:
            self._write_json(400, {"success": False, "error": "请求内容为空"})
            return
        if content_length > max_payload_bytes:
            self._write_json(413, {"success": False, "error": "测试图片过大"})
            return
        try:
            job = json.loads(self.rfile.read(content_length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._write_json(400, {"success": False, "error": "请求格式不正确"})
            return
        if not isinstance(job, dict):
            self._write_json(400, {"success": False, "error": "请求格式不正确"})
            return
        body, status = self.server.runner.run(job)
        self._write_json(status, body)


def run_algorithm_test_server() -> None:
    runner = AlgorithmTestJobRunner(
        queue_size=ALGORITHM_TEST_QUEUE_SIZE,
        timeout_seconds=ALGORITHM_TEST_TIMEOUT_SECONDS,
    )
    server = _AlgorithmTestHttpServer(
        (ALGORITHM_TEST_WORKER_HOST, ALGORITHM_TEST_WORKER_PORT), runner
    )

    def stop_server(*_args) -> None:
        runner.close()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop_server)
    signal.signal(signal.SIGTERM, stop_server)
    logger.info(
        "Worker 算法测试服务已启动: %s:%s queue=%s timeout=%ss",
        ALGORITHM_TEST_WORKER_HOST,
        ALGORITHM_TEST_WORKER_PORT,
        ALGORITHM_TEST_QUEUE_SIZE,
        ALGORITHM_TEST_TIMEOUT_SECONDS,
    )
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        runner.close()
        server.server_close()


def _worker_proxies(url: str) -> Dict[str, str] | None:
    host = urlsplit(url).hostname
    if host in {"worker", "localhost", "127.0.0.1", "::1"}:
        # Requests uses this entry when deciding whether to apply environment proxies.
        return {"no_proxy": host}
    return None


def submit_algorithm_test(job: Dict[str, Any]) -> Tuple[Dict[str, Any], int]:
    url = f"{ALGORITHM_TEST_WORKER_URL}/v1/tests"
    try:
        response = requests.post(
            url,
            json=job,
            headers={"X-Algorithm-Test-Token": ALGORITHM_TEST_WORKER_TOKEN},
            timeout=_test_job_timeout(job, ALGORITHM_TEST_TIMEOUT_SECONDS) + 5,
            proxies=_worker_proxies(url),
        )
    except requests.Timeout:
        return {"success": False, "error": "推理 Worker 响应超时"}, 504
    except requests.RequestException as exc:
        logger.warning("无法连接 Worker 算法测试服务: %s", exc)
        return {"success": False, "error": "推理 Worker 不可用"}, 503
    try:
        body = response.json()
    except ValueError:
        return {"success": False, "error": "推理 Worker 返回了无效响应"}, 502
    if not isinstance(body, dict):
        return {"success": False, "error": "推理 Worker 返回了无效响应"}, 502
    return body, response.status_code


_runtime_capability_cache_lock = threading.Lock()
_runtime_capability_cache: Tuple[float, Dict[str, Any], int] | None = None


def _fetch_worker_json(path: str, timeout: float) -> Tuple[Dict[str, Any], int]:
    url = f"{ALGORITHM_TEST_WORKER_URL}{path}"
    try:
        response = requests.get(
            url,
            headers={"X-Algorithm-Test-Token": ALGORITHM_TEST_WORKER_TOKEN},
            timeout=timeout,
            proxies=_worker_proxies(url),
        )
    except requests.Timeout:
        return {"success": False, "error": "推理 Worker 响应超时"}, 504
    except requests.RequestException as exc:
        logger.warning("无法连接 Worker 能力探测服务: %s", exc)
        return {"success": False, "error": "推理 Worker 不可用"}, 503
    try:
        body = response.json()
    except ValueError:
        return {"success": False, "error": "推理 Worker 返回了无效响应"}, 502
    if not isinstance(body, dict):
        return {"success": False, "error": "推理 Worker 返回了无效响应"}, 502
    return body, response.status_code


def fetch_runtime_capabilities() -> Tuple[Dict[str, Any], int]:
    """Query and briefly cache the worker's inference runtime capabilities."""
    global _runtime_capability_cache
    now = time.monotonic()
    with _runtime_capability_cache_lock:
        cached = _runtime_capability_cache
        if cached is not None and now - cached[0] <= (60 if cached[2] == 200 else 2):
            return dict(cached[1]), cached[2]

    body, status = _fetch_worker_json("/v1/capabilities/runtime", 65)
    with _runtime_capability_cache_lock:
        _runtime_capability_cache = (time.monotonic(), dict(body), status)
    return body, status


def fetch_worker_health() -> Tuple[Dict[str, Any], int]:
    """Fetch the worker version without starting a runtime capability probe."""
    return _fetch_worker_json("/health", 1)


def fetch_source_health(source_id: int) -> Tuple[Dict[str, Any], int]:
    """Request a fresh source health sample from the worker container."""
    return _fetch_worker_json(f"/v1/video-sources/{int(source_id)}/health", 3)


def fetch_face_runtime_capabilities() -> Tuple[Dict[str, Any], int]:
    body, status = fetch_runtime_capabilities()
    capabilities = body.get("face")
    if status == 200 and isinstance(capabilities, dict):
        return {
            "success": True,
            "app_version": body.get("app_version"),
            "capabilities": capabilities,
        }, 200
    return body, status


def fetch_ocr_runtime_capabilities() -> Tuple[Dict[str, Any], int]:
    body, status = fetch_runtime_capabilities()
    capabilities = body.get("ocr")
    if status == 200 and isinstance(capabilities, dict):
        return {
            "success": True,
            "app_version": body.get("app_version"),
            **capabilities,
        }, 200
    return body, status


def fetch_accelerator_metrics() -> Tuple[Dict[str, Any], int]:
    return _fetch_worker_json("/v1/metrics/accelerators", 5)


def fetch_local_video_devices() -> Tuple[Dict[str, Any], int]:
    """Discover local V4L2 video capture nodes via the privileged worker container."""
    body, status = _fetch_worker_json("/v1/video-sources/local-devices", 10)
    if status == 200:
        return body, status
    # Fallback for non-split local Linux deployments when worker HTTP service is absent.
    if status == 503 and sys.platform == "linux":
        from app.core.v4l2_device import discover_v4l2_devices

        return {"success": True, "devices": discover_v4l2_devices()}, 200
    return body, status


def probe_local_video_device(device_path: str) -> Tuple[Dict[str, Any], int]:
    """Probe one local V4L2 device node via the worker container."""
    url = f"{ALGORITHM_TEST_WORKER_URL}/v1/video-sources/local-devices/probe"
    try:
        response = requests.post(
            url,
            json={"path": device_path},
            headers={"X-Algorithm-Test-Token": ALGORITHM_TEST_WORKER_TOKEN},
            timeout=10,
            proxies=_worker_proxies(url),
        )
        try:
            body = response.json()
        except ValueError:
            return {"success": False, "error": "推理 Worker 返回了无效响应"}, 502
        if not isinstance(body, dict):
            return {"success": False, "error": "推理 Worker 返回了无效响应"}, 502
        return body, response.status_code
    except requests.Timeout:
        return {"success": False, "error": "本地设备探测超时"}, 504
    except requests.RequestException:
        if sys.platform == "linux":
            from app.core.v4l2_device import probe_v4l2_device

            try:
                result = probe_v4l2_device(device_path)
            except ValueError as exc:
                return {"success": False, "error": str(exc)}, 400
            return result, (200 if result.get("success") else 400)
        return {"success": False, "error": "推理 Worker 不可用，无法探测本地采集设备"}, 503


class AlgorithmTestServiceController:
    """Own the worker-container subprocess that serves interactive tests."""

    def __init__(self, environment: Dict[str, str] | None = None):
        self.process = None
        self.environment = dict(environment or os.environ)
        self._next_restart_at = 0.0

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self, timeout: float = 15.0) -> bool:
        if self.is_running:
            return True
        if time.monotonic() < self._next_restart_at:
            return False
        entry = os.path.join(APP_DIR, "algorithm_test_worker.py")
        self.process = subprocess.Popen(
            [sys.executable, "-u", entry],
            cwd=APP_DIR,
            env=self.environment,
        )
        deadline = time.monotonic() + timeout
        health_url = f"http://127.0.0.1:{ALGORITHM_TEST_WORKER_PORT}/health"
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.stop()
                self._next_restart_at = time.monotonic() + 30.0
                return False
            try:
                response = requests.get(
                    health_url,
                    headers={"X-Algorithm-Test-Token": ALGORITHM_TEST_WORKER_TOKEN},
                    timeout=1,
                    proxies=_worker_proxies(health_url),
                )
                if response.status_code == 200:
                    self._next_restart_at = 0.0
                    return True
            except requests.RequestException:
                time.sleep(0.1)
        self.stop()
        self._next_restart_at = time.monotonic() + 30.0
        return False

    def ensure_running(self) -> bool:
        return self.is_running or self.start(timeout=3.0)

    def replace_environment(self, environment: Dict[str, str]) -> bool:
        self.stop()
        self.environment = dict(environment)
        self._next_restart_at = 0.0
        return self.start()

    def stop(self) -> None:
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.process = None
