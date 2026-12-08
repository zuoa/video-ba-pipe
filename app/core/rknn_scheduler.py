"""Single-owner RKNN scheduling for the shared-inference service."""

from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import math
from multiprocessing import shared_memory
import os
import threading
import time

import numpy as np

from app import logger
from app.core.shared_inference import (
    RKNN_MAX_SLICE_REQUEST,
    _load_model_backend,
    _untrack_attached_shared_memory,
    model_key,
)


@dataclass
class _Model:
    spec: dict
    config: dict
    references: int = 0
    idle_since: float = 0
    backend: object = None
    start_error: str | None = None
    start_retry_at: float = math.inf
    core_backends: dict = field(default_factory=dict)

    def cached_start_error(self, now):
        return self.start_error if now < self.start_retry_at else None


@dataclass(eq=False)
class _Request:
    key: str
    payload: dict
    created_at: float
    deadline: float
    timestamp: float | None
    core: str | None = None
    event: threading.Event = field(default_factory=threading.Event)
    response: dict | None = None
    slice_boxes: tuple = ()
    slice_results: list = field(default_factory=list)
    next_slice: int = 0
    parent: "_Request | None" = None
    slice_index: int = -1

    def same_stage(self, other):
        return (
            self.key == other.key
            and self.payload.get("source_generation") == other.payload.get("source_generation")
        )


class RKNNModelScheduler:
    def __init__(self, queue_size, idle_seconds, *, parallel_cores=1):
        self.queue_size = queue_size
        self.idle_seconds = idle_seconds
        self.condition = threading.Condition()
        self.models = {}
        self.pending = OrderedDict()
        self.active = {}
        self.cores = tuple(f"core_{index}" for index in range(parallel_cores)) if parallel_cores > 1 else ()
        self.workers = ThreadPoolExecutor(
            max_workers=parallel_cores, thread_name_prefix="rknn-core",
        ) if self.cores else None
        self.last_camera = None
        self.counters = Counter()
        self.running = True
        self.thread = threading.Thread(target=self._run, name="rknn-scheduler", daemon=True)
        self.thread.start()

    def acquire(self, spec, config):
        key = model_key(spec)
        with self.condition:
            if not self.running:
                return {"ok": False, "error": "service_stopping"}
            model = self.models.setdefault(key, _Model(spec, config))
            error = model.cached_start_error(time.monotonic())
            if error is not None:
                return {"ok": False, "error": error}
            model.references += 1
        return {"ok": True, "model_key": key, "pid": os.getpid()}

    def release(self, key):
        with self.condition:
            model = self.models.get(key)
            if model is None:
                return {"ok": True, "released": False}
            model.references = max(0, model.references - 1)
            if not model.references:
                model.idle_since = time.monotonic()
            return {"ok": True, "released": True, "references": model.references}

    def _discard(self, job, reason):
        self.counters[reason] += 1
        job.response = {
            "ok": False,
            "overloaded": True,
            "rknn_scheduled": True,
            "error": f"rknn_{reason}",
        }
        job.event.set()
        return job.response

    def submit(self, key, request, timeout, startup_timeout):
        return self._submit(key, request, timeout, startup_timeout, ())

    def submit_slices(self, key, request, timeout, startup_timeout):
        boxes = request.get("slice_boxes")
        shape = request.get("shape")
        if (
            not isinstance(boxes, (list, tuple)) or not 2 <= len(boxes) <= RKNN_MAX_SLICE_REQUEST
            or not isinstance(shape, (list, tuple)) or len(shape) != 3
            or any(type(value) is not int or value <= 0 for value in shape)
        ):
            return {"ok": False, "error": "invalid_rknn_slice_request"}
        height, width, _ = shape
        for box in boxes:
            if (
                not isinstance(box, (list, tuple)) or len(box) != 4
                or any(type(value) is not int for value in box)
                or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)
            ):
                return {"ok": False, "error": "invalid_rknn_slice_box"}
        return self._submit(key, request, timeout, startup_timeout, tuple(boxes))

    def _submit(self, key, request, timeout, startup_timeout, slice_boxes):
        camera = request.get("source_id")
        timestamp = request.get("frame_timestamp")
        if camera is None or not isinstance(timestamp, (float, int)) or not math.isfinite(timestamp):
            camera = timestamp = None
        with self.condition:
            if not self.running:
                return {"ok": False, "error": "service_stopping"}
            model = self.models.get(key)
            if model is None:
                return {"ok": False, "error": "model_worker_unavailable"}
            if slice_boxes and (not self.cores or model.spec.get("backend") != "rknn"):
                return {"ok": False, "error": "rknn_slices_unsupported"}
            now = time.monotonic()
            error = model.cached_start_error(now)
            if error is not None:
                return {"ok": False, "error": error}
            budget = max(0.1, float(timeout))
            if model.backend is None and not any(
                item.backend is not None for item in model.core_backends.values()
            ):
                budget += max(0.1, float(startup_timeout))
            job = _Request(
                key, request, now, now + budget, timestamp,
                slice_boxes=slice_boxes, slice_results=[None] * len(slice_boxes),
            )
            jobs = self.pending.get(camera, [])
            if timestamp is not None:
                same_stage = [pending for pending in jobs if job.same_stage(pending)]
                # An older request arriving while a newer frame is in flight
                # should not displace it or the other variants still queued.
                candidates = same_stage + [
                    active for active, active_camera in self.active.items()
                    if active_camera == camera and job.same_stage(active)
                ]
                if any(item.timestamp is not None and item.timestamp > timestamp for item in candidates):
                    return self._discard(job, "superseded")
                for pending in same_stage:
                    if pending.timestamp is not None and pending.timestamp < timestamp:
                        jobs.remove(pending)
                        self._discard(pending, "superseded")
            if sum(pending.key == key for pending in jobs) >= self.queue_size:
                return self._discard(job, "queue_full")
            jobs.append(job)
            self.pending[camera] = jobs
            self.condition.notify()

        job.event.wait(max(0, job.deadline - time.monotonic()))
        with self.condition:
            if job.response is not None:
                return job.response
            self._remove_pending(camera, job)
            self.condition.notify_all()
            return self._discard(job, "expired")

    def _remove_pending(self, camera, job):
        jobs = self.pending.get(camera)
        if jobs is not None and job in jobs:
            jobs.remove(job)
            if not jobs:
                self.pending.pop(camera)

    def _next_request(self):
        occupied = {job.core for job in self.active}
        if None in occupied:
            return None
        if len(self.pending) > 1 and next(iter(self.pending)) == self.last_camera:
            self.pending.move_to_end(self.last_camera)
        for camera, jobs in self.pending.items():
            job = jobs[0]
            if job.slice_boxes and sum(
                active.parent is not None and active_camera == camera
                for active, active_camera in self.active.items()
            ) >= 2:
                continue
            model = self.models[job.key]
            backend_type = model.spec.get("backend")
            core_mask = (model.spec.get("backend_config") or {}).get("rknn_core_mask")
            cores = ()
            if backend_type in {"rknn", "person_attributes"} or model.spec.get("reid_runtime") == "rknn":
                if backend_type in {"reid_embedding", "person_attributes"} and core_mask in (None, "auto"):
                    core_mask = os.getenv("RKNN_CORE_MASK") or core_mask
                core_mask = str(core_mask or "auto").strip().lower()
                now = time.monotonic()
                cores = tuple(
                    core for core in self.cores
                    if core_mask in ("auto", core)
                    and (
                        core not in model.core_backends
                        or model.core_backends[core].cached_start_error(now) is None
                    )
                )
            core = None
            if cores:
                available = [core for core in cores if core not in occupied]
                if not available:
                    continue
                core = next((core for core in available if core in model.core_backends), available[0])
                if core not in model.core_backends:
                    spec = {
                        **model.spec,
                        "parallel_core": core,
                        "backend_config": {
                            **(model.spec.get("backend_config") or {}),
                            "rknn_core_mask": core,
                        },
                    }
                    config = {**model.config, "rknn_core_mask": core}
                    model.core_backends[core] = _Model(spec, config)
                model = model.core_backends[core]
            elif occupied:
                # Let non-parallel work reach the head of the queue.
                return None

            if job.slice_boxes:
                parent = job
                job = _Request(
                    parent.key, parent.payload, parent.created_at, parent.deadline, parent.timestamp,
                    parent=parent, slice_index=parent.next_slice,
                )
                parent.next_slice += 1
                if parent.next_slice == len(parent.slice_boxes):
                    self._remove_pending(camera, parent)
            else:
                self._remove_pending(camera, job)
            job.core = core
            if camera in self.pending:
                self.pending.move_to_end(camera)
            self.last_camera = camera
            self.active[job] = camera
            return model, job
        return None

    def _infer(self, model, job):
        started = time.monotonic()
        request = job.parent or job
        with self.condition:
            if request.response is not None:
                return request.response
            if started >= request.deadline:
                return self._discard(request, "expired")
        if model.backend is None:
            error = model.cached_start_error(started)
            if error is not None:
                return {"ok": False, "error": error}
            try:
                backend = _load_model_backend(model.spec, model.config)
            except Exception as exc:
                with self.condition:
                    model.start_error = f"{type(exc).__name__}: {exc}"
                    retry_seconds = model.spec.get("startup_retry_seconds")
                    if retry_seconds:
                        model.start_retry_at = time.monotonic() + retry_seconds
                raise
            with self.condition:
                model.backend = backend
                model.start_error = None
        backend = model.backend

        # Hold the condition through attach. After attach, the mapping is
        # valid even if a timed-out client unlinks its segment.
        with self.condition:
            if request.response is not None:
                return request.response
            if time.monotonic() >= request.deadline:
                return self._discard(request, "expired")
            segment = shared_memory.SharedMemory(name=job.payload["shm_name"])
            # Multiple slices may attach the same name. Keep each register/unregister pair ordered.
            _untrack_attached_shared_memory(segment)
        try:
            frame = np.ndarray(
                tuple(job.payload["shape"]), dtype=np.dtype(job.payload["dtype"]),
                buffer=segment.buf,
            )
            if job.parent is not None:
                x1, y1, x2, y2 = request.slice_boxes[job.slice_index]
                frame = frame[y1:y2, x1:x2]
            config = {**(model.spec.get("backend_config") or {}), **job.payload["config"]}
            backend.config = config
            if getattr(backend, "output_adapter", None) is not None:
                backend.output_adapter.config = config
            if job.core is not None and model.spec.get("backend") == "rknn":
                detections, details, metadata = backend.infer(frame, parallel_core=job.core)
            else:
                detections, details, metadata = backend.infer(frame)
            if job.core is not None:
                metadata["rknn_core"] = job.core
        finally:
            segment.close()
        return {
            "ok": True,
            "detections": detections,
            "details": details,
            "metadata": {
                **metadata,
                "batch_size": 1,
                "shared_backend": backend.name,
                "rknn_scheduler_wait_ms": (started - job.created_at) * 1000,
            },
        }

    def _run(self):
        while True:
            with self.condition:
                if not self.running and self.active:
                    self.condition.wait()
                    continue
                queued_models = {job.key for jobs in self.pending.values() for job in jobs}
                queued_models.update(job.key for job in self.active)
                now = time.monotonic()
                idle_models = [
                    self.models.pop(key) for key, model in list(self.models.items())
                    if not self.running or (
                        not model.references and key not in queued_models
                        and now - model.idle_since >= self.idle_seconds
                    )
                ]
                running = self.running
                dispatch = self._next_request() if self.pending else None
                if dispatch is None and running and not idle_models:
                    self.condition.wait(timeout=1)
                    continue
            for model in idle_models:
                for instance in (model, *model.core_backends.values()):
                    if instance.backend is not None:
                        try:
                            instance.backend.cleanup()
                        except Exception:
                            logger.exception("释放 RKNN 共享模型失败")
            if not running:
                if self.workers is not None:
                    self.workers.shutdown()
                return
            if dispatch is not None:
                if self.workers is None:
                    self._execute(*dispatch)
                else:
                    self.workers.submit(self._execute, *dispatch)

    def _execute(self, model, job):
        try:
            response = self._infer(model, job)
        except Exception as exc:
            response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        with self.condition:
            camera = self.active.pop(job)
            request = job.parent or job
            if request.response is None:
                if time.monotonic() >= request.deadline:
                    self._discard(request, "expired")
                else:
                    self.counters["completed" if response["ok"] else "failed"] += 1
                    if job.parent is not None and response["ok"]:
                        request.slice_results[job.slice_index] = response
                        if all(result is not None for result in request.slice_results):
                            self.counters["slice_frames_completed"] += 1
                            request.response = {"ok": True, "slices": request.slice_results}
                    else:
                        request.response = response
            if request.response is not None:
                self._remove_pending(camera, request)
                request.event.set()
            self.condition.notify_all()

    def stats(self):
        with self.condition:
            queued = Counter(job.key for jobs in self.pending.values() for job in jobs)
            models = [
                {
                    "model_key": key,
                    "model_id": model.spec.get("model_id"),
                    "model_path": model.spec["model_path"],
                    "pid": os.getpid(),
                    "backend": model.spec.get("backend"),
                    "device": "npu",
                    "ready": model.backend is not None or any(
                        item.backend is not None for item in model.core_backends.values()
                    ),
                    "ready_cores": [
                        core for core, item in model.core_backends.items() if item.backend is not None
                    ],
                    "core_start_errors": {
                        core: item.start_error for core, item in model.core_backends.items()
                        if item.start_error is not None
                    },
                    "alive": self.thread.is_alive(),
                    "start_error": model.start_error,
                    "references": model.references,
                    "queue_depth": queued[key],
                }
                for key, model in self.models.items()
            ]
            return {
                "pid": os.getpid(),
                "models": models,
                "queued": sum(queued.values()),
                "in_flight": len(self.active),
                "parallel_cores": self.cores,
                **dict(self.counters),
            }

    def close(self):
        with self.condition:
            self.running = False
            jobs = [job for group in self.pending.values() for job in group]
            self.pending.clear()
            jobs.extend(job.parent or job for job in self.active)
            for job in jobs:
                if job.response is None:
                    job.response = {"ok": False, "error": "service_stopping"}
                    job.event.set()
            self.condition.notify_all()
        self.thread.join(timeout=3)
