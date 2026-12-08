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
    core_backends: dict = field(default_factory=dict)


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
            if model.start_error is not None:
                return {"ok": False, "error": model.start_error}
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
            if model.start_error is not None:
                return {"ok": False, "error": model.start_error}
            now = time.monotonic()
            budget = max(0.1, float(timeout))
            if model.backend is None and not any(
                item.backend is not None for item in model.core_backends.values()
            ):
                budget += max(0.1, float(startup_timeout))
            job = _Request(key, request, now, now + budget, timestamp)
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
            jobs = self.pending.get(camera)
            if jobs is not None and job in jobs:
                jobs.remove(job)
                if not jobs:
                    self.pending.pop(camera)
            return self._discard(job, "expired")

    def _next_request(self):
        occupied = {job.core for job in self.active}
        if None in occupied:
            return None
        if len(self.pending) > 1 and next(iter(self.pending)) == self.last_camera:
            self.pending.move_to_end(self.last_camera)
        for camera, jobs in self.pending.items():
            job = jobs[0]
            model = self.models[job.key]
            backend_type = model.spec.get("backend")
            core_mask = (model.spec.get("backend_config") or {}).get("rknn_core_mask")
            cores = ()
            if backend_type == "rknn" or model.spec.get("reid_runtime") == "rknn":
                if backend_type == "reid_embedding" and core_mask in (None, "auto"):
                    core_mask = os.getenv("RKNN_CORE_MASK") or core_mask
                core_mask = str(core_mask or "auto").strip().lower()
                cores = tuple(
                    core for core in self.cores
                    if core_mask in ("auto", core)
                    and (core not in model.core_backends or model.core_backends[core].start_error is None)
                )
            if cores:
                available = [core for core in cores if core not in occupied]
                if not available:
                    continue
                job.core = next((core for core in available if core in model.core_backends), available[0])
                if job.core not in model.core_backends:
                    spec = {
                        **model.spec,
                        "parallel_core": job.core,
                        "backend_config": {
                            **(model.spec.get("backend_config") or {}),
                            "rknn_core_mask": job.core,
                        },
                    }
                    config = {**model.config, "rknn_core_mask": job.core}
                    model.core_backends[job.core] = _Model(spec, config)
                model = model.core_backends[job.core]
            elif occupied:
                # Let non-parallel work reach the head of the queue.
                return None

            self.pending.pop(camera)
            jobs.pop(0)
            if jobs:
                self.pending[camera] = jobs
            self.last_camera = camera
            self.active[job] = camera
            return model, job
        return None

    def _infer(self, model, job):
        started = time.monotonic()
        with self.condition:
            if job.response is not None:
                return job.response
            if started >= job.deadline:
                return self._discard(job, "expired")
        if model.backend is None:
            if model.start_error is not None:
                return {"ok": False, "error": model.start_error}
            try:
                backend = _load_model_backend(model.spec, model.config)
            except Exception as exc:
                with self.condition:
                    model.start_error = f"{type(exc).__name__}: {exc}"
                raise
            with self.condition:
                model.backend = backend
        backend = model.backend

        # Hold the condition through attach. After attach, the mapping is
        # valid even if a timed-out client unlinks its segment.
        with self.condition:
            if job.response is not None:
                return job.response
            if time.monotonic() >= job.deadline:
                return self._discard(job, "expired")
            segment = shared_memory.SharedMemory(name=job.payload["shm_name"])
        try:
            _untrack_attached_shared_memory(segment)
            frame = np.ndarray(
                tuple(job.payload["shape"]), dtype=np.dtype(job.payload["dtype"]),
                buffer=segment.buf,
            )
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
            self.active.pop(job)
            if job.response is None:
                if time.monotonic() >= job.deadline:
                    self._discard(job, "expired")
                else:
                    self.counters["completed" if response["ok"] else "failed"] += 1
                    job.response = response
                    job.event.set()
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
            jobs.extend(self.active)
            for job in jobs:
                if job.response is None:
                    job.response = {"ok": False, "error": "service_stopping"}
                    job.event.set()
            self.condition.notify_all()
        self.thread.join(timeout=3)
